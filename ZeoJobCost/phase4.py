"""ZEO Job Costing phase 4 (v1.97.0) – labour on site: labour rates (normal, overtime, night, rest day, public holiday), crews and daily site
sheets filled from the site kiosk punches (Attendance), approved overtime to the job at its rate, idle and standby time, the crew check
(HSE induction and competencies), camp and transport costs spread over the jobs by man-days, a developer's job cost spread over the units
it builds with the cost of sale on handover, and landlord works run as small jobs – capitalised or recharged to the owner or the tenant."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from zeo.appkit.engine import Act, AppError, Reg, today

from . import labour as LB
from . import phase2 as P2
from . import reports as RP
from . import services as S
from .app import ACC, ALL, JOB_EXTRA, MGR, SITE, R, app, money, run, tbl
from .models import (CostCategory, Crew, CrewMember, JobCostSettings, JobProfile, LabourRate, SharedCostLine, SharedCostRun, SiteSheet, SiteSheetLine,
                     UnitAllocation)

D0 = Decimal(0)
dec, r2, must, JobError = S.dec, S.r2, S.must, S.JobError
on = S.features_on

P2.JOB_ACCOUNTS.update({
    'investment_property': ('1550', 'Investment property', 'non_current_asset', 'عقارات استثمارية'),
    'capitalised': ('5990', 'Job costs capitalised', 'cost_of_sales', 'تكاليف مشاريع مرسملة'),
    'under_development': ('1560', 'Property under development', 'non_current_asset', 'عقارات قيد التطوير'),
    'cost_of_units': ('5510', 'Cost of properties sold', 'cost_of_sales', 'تكلفة العقارات المباعة'),
})


def _ensure(*codes):
    try:
        from ZeoLedger.closing import ensure_account
    except Exception:   # noqa: BLE001
        return
    for k in codes:
        code, name, group, ar = P2.JOB_ACCOUNTS[k]
        ensure_account(code, name, group, ar)


def _journal(**kw):
    from zeo.appkit.engine import call
    return call(app, 'ZeoLedger', 'journal', **kw)


def sheets_mode():
    return on('site_sheets') and JobCostSettings.get().labour_source == 'site_sheets'


# ====================================================================== labour rates
MULT = {'normal': 'ot_mult', 'night': 'night_mult', 'weekend': 'weekend_mult', 'holiday': 'holiday_mult'}


def rate_of(emp, trade, d):
    """(normal hourly cost, LabourRate or None): the employee's rate, else the trade's, else the fully loaded rate of the month (else Projects')"""
    lr = None
    if on('labour_rates'):
        lr = (LabourRate.objects.filter(employee=emp, is_active=True).first() if emp is not None else None) or \
             (LabourRate.objects.filter(employee=None, trade__iexact=trade, is_active=True).first() if trade else None) or \
             LabourRate.objects.filter(employee=None, trade='', is_active=True).first()
    if lr is not None and lr.normal_rate:
        return dec(lr.normal_rate), lr
    base = D0
    if emp is not None:
        base = dec(LB.loaded_rate(emp, d)) if on('loaded_labour') else D0
        if not base:
            try:
                from ProjectControl import services as PC
                base = dec(PC.salary_hour_rate(emp.pk, PC._models()[4].get()))
            except Exception:   # noqa: BLE001
                base = D0
    return base, lr


def mult_of(lr, ot_type):
    if lr is None:
        return {'normal': Decimal('1.25'), 'night': Decimal('1.50'), 'weekend': Decimal('1.50'), 'holiday': Decimal('1.50')}.get(ot_type, Decimal('1.25'))
    return dec(getattr(lr, MULT.get(ot_type, 'ot_mult')))


def _emp_branch_scope(qs, request):
    """v1.107.10 (QA 6/16 on 1.107.9): the employee's branch decides (these costs and rates have no branch of their own – a user of one
    branch saw those of every branch); rows without an employee (a trade's rate) stay shared"""
    from django.db.models import Q as _Q
    from zeo.appkit.engine import branch_ids as _bids
    b = _bids(request)
    if b is None:
        return qs
    return qs.filter(_Q(employee__emp_branch_id__in=b) | _Q(employee__isnull=True) | _Q(employee__emp_branch_id__isnull=True))


R(Reg('labourrate', LabourRate, 'Labour rate', 'Labour rates', 'Labour', scope_fn=_emp_branch_scope, cols=('employee', 'trade', 'normal_rate', 'ot_mult', 'night_mult', 'weekend_mult', 'holiday_mult', 'is_active'),
      form=('employee', 'trade', 'normal_rate', 'ot_mult', 'night_mult', 'weekend_mult', 'holiday_mult', 'is_active'), manage=ACC, view=('jc_manager', 'jc_accounts'),
      create=ACC, search=('trade', 'employee__emp_first_name', 'employee__emp_code'), filters=('is_active',), title='trade', deletable=True, files=False,
      help='The hourly cost of an employee or a trade on site; empty normal rate = the fully loaded rate of the month. Overtime × follows the UAE '
           'Labour Law minimums by default (1.25; 1.5 at night, on the rest day and public holidays) – set your own.'))


# ====================================================================== crews, the crew check, daily site sheets
def crew_problems(emp, crew, on_=None):
    """why the worker may not be on the site sheet: the site induction and the competencies the crew needs (HSE), valid on the day"""
    if emp is None or not on('hse_links'):
        return []
    C, T = S._M('ZeoHSE.Competency'), S._M('ZeoHSE.CompetencyType')
    if C is None:
        return []
    on_ = on_ or today()
    need = [x for x in ([JobCostSettings.get().induction_code] + list((crew.competencies if crew else []) or [])) if x]
    out = []
    for code in need:
        if not T.objects.filter(code=code, is_active=True).exists():
            continue   # a competency the company does not track
        ok = C.objects.filter(employee=emp, ctype__code=code, assessed_competent=True, issued_on__lte=on_).exclude(expires_on__lt=on_).exists()
        if not ok:
            out.append(f'{S._emp(emp)}: no valid {T.objects.get(code=code).name}')
    return out


def member_saver(o, request, creating, old):
    p = crew_problems(o.employee, o.crew)
    if p:
        raise AppError('Crew check – ' + '; '.join(p), 'employee')
    if o.package_id and o.package.job_id != o.crew.job_id:
        raise AppError('Choose a work package of this job.', 'package')
    o.save()
    return o


def line_cost(ln):
    sh = ln.sheet
    trade = ''
    if ln.employee_id and sh.crew_id:
        trade = sh.crew.members.filter(employee_id=ln.employee_id).values_list('trade', flat=True).first() or ''
    base, lr = rate_of(ln.employee, trade, sh.date)
    if ln.agency_partner_id and not ln.employee_id:
        base = dec(ln.rate) or base
    ln.rate = r2(base) if not (ln.agency_partner_id and dec(ln.rate)) else ln.rate
    ln.cost = r2(dec(ln.normal_hours) * base + dec(ln.ot_hours) * base * mult_of(lr, ln.ot_type) + dec(ln.idle_hours) * base)
    return ln


def sheet_totals(sh):
    agg = sh.lines.aggregate(n=Sum('normal_hours'), o=Sum('ot_hours'), i=Sum('idle_hours'), c=Sum('cost'))
    sh.hours = dec(agg['n']) + dec(agg['o']) + dec(agg['i'])
    sh.cost = r2(agg['c'] or 0)
    sh.save(update_fields=['hours', 'cost'])


def sline_saver(o, request, creating, old):
    if o.sheet.status != 'draft':
        raise AppError('An approved site sheet is not changed.')
    if o.package_id and o.package.job_id != o.sheet.job_id:
        raise AppError('Choose a work package of this job.', 'package')
    if not o.employee_id and not o.agency_partner_id:
        raise AppError('Choose the employee (or the manpower supplier of an agency worker).', 'employee')
    p = crew_problems(o.employee, o.sheet.crew, o.sheet.date)
    if p:
        raise AppError('Crew check – ' + '; '.join(p), 'employee')
    if dec(o.normal_hours) + dec(o.ot_hours) + dec(o.idle_hours) > 24:
        raise AppError('More than 24 hours in a day.', 'normal_hours')
    line_cost(o)
    o.save()
    sheet_totals(o.sheet)
    return o


def sheet_saver(o, request, creating, old):
    if o.crew_id and o.crew.job_id != o.job_id:
        raise AppError('Choose a crew of this job.', 'crew')
    if creating:
        if SiteSheet.objects.filter(job=o.job, crew=o.crew, date=o.date).exists():
            raise AppError('This crew has a site sheet for the day already.', 'date')
        o.number = o.number or app.next_number('sitesheet', 'SS')
    o.save()
    return o


OT_KIND = {'NORMAL': 'normal', 'WEEKEND': 'weekend', 'HOLIDAY': 'holiday'}


@transaction.atomic
def fill_from_punches(sh):
    """the crew's attendance of the day (the site kiosk punches, Attendance): worked hours less overtime are normal hours on the member's work
    package, overtime (not rejected) at its kind; somebody who punched at the crew's kiosk but is not in the crew is on site without a package
    (idle)"""
    must(sh.status == 'draft', 'Only a draft site sheet is filled.')
    AD, PU, OD = S._M('AttendancePlus.AttendanceDay'), S._M('AttendancePlus.Punch'), S._M('AttendancePlus.OvertimeDecision')
    must(AD is not None, 'Attendance is not installed.')
    crew = sh.crew
    members = {m.employee_id: m for m in (crew.members.all() if crew else [])}
    ids = set(members)
    if crew and crew.kiosk_id and PU is not None:
        ids |= set(PU.objects.filter(kiosk_id=crew.kiosk_id, work_date=sh.date, is_void=False).values_list('employee_id', flat=True))
    EMP = S._M('EmpManagement.emp_master')
    n, skipped = 0, []
    for eid in ids:
        day = AD.objects.filter(employee_id=eid, date=sh.date).first()
        if day is None or not day.worked_minutes:
            continue
        emp = EMP.objects.filter(pk=eid).first()
        p = crew_problems(emp, crew, sh.date)
        if p:
            skipped += p
            continue
        ot = Decimal(day.ot_minutes or 0) / 60
        if ot and OD is not None and OD.objects.filter(employee_id=eid, date=sh.date, status='rejected').exists():
            ot = D0
        normal = Decimal(max(0, (day.worked_minutes or 0) - (day.ot_minutes or 0))) / 60
        m = members.get(eid)
        pkg = (m.package_id if m else None) or (crew.package_id if crew and m else None)
        kind = 'night' if day.is_night_shift and OT_KIND.get((day.ot_type or '').upper(), 'normal') == 'normal' else OT_KIND.get((day.ot_type or '').upper(), 'normal')
        ln = SiteSheetLine.objects.filter(sheet=sh, employee_id=eid, source='punch').first() or SiteSheetLine(sheet=sh, employee=emp, source='punch')
        ln.package_id = pkg
        ln.normal_hours, ln.ot_hours, ln.ot_type, ln.idle_hours = (normal.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP'), ot.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP'), kind, D0) if pkg else \
            (D0, D0, kind, (normal + ot).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP'))
        line_cost(ln)
        ln.save()
        n += 1
    sheet_totals(sh)
    return n, skipped


def a_sheet_fill(o, request, f):
    n, skipped = run(lambda: fill_from_punches(o))
    return {'message': f'{n} worker(s) from the site punches.' + (f' Not put on the sheet – {"; ".join(skipped)}.' if skipped else '')}


def a_sheet_approve(o, request, f):
    if not o.lines.exists():
        raise AppError('The site sheet has no lines.')
    for ln in o.lines.all():
        line_cost(ln)
        ln.save(update_fields=['rate', 'cost'])
    sheet_totals(o)
    o.status, o.approved_by = 'approved', request.user
    o.save(update_fields=['status', 'approved_by'])
    S.rebuild(o.job)
    return {'message': f'{o.number} approved – {money(o.cost)} labour cost on the job.'}


def a_sheet_reopen(o, request, f):
    o.status = 'draft'
    o.save(update_fields=['status'])
    S.rebuild(o.job)
    return {'message': f'{o.number} back to draft – its cost is off the job until approved again.'}


def _sheet_rows(job):
    """approved site sheets: hours on a work package are labour cost (provisional at the loaded rate until the payroll true-up), hours without a
    package and idle hours go to Idle and standby; agency workers are subcontract labour"""
    rows = []
    if not on('site_sheets'):
        return rows
    lab = S.default_category('labour')
    idle = CostCategory.objects.filter(code='OH-IDLE').first() or S.default_category('overhead')
    agency = CostCategory.objects.filter(code='LAB-AGY').first() or S.default_category('subcontract') or lab
    loaded = on('loaded_labour')
    trued = set()
    if loaded:
        from .models import PayrollTrueUp
        trued = {(x.employee_id, x.month) for x in PayrollTrueUp.objects.filter(job=job)}
    for ln in SiteSheetLine.objects.filter(sheet__job=job, sheet__status='approved').select_related('sheet', 'employee', 'agency_partner'):
        sh = ln.sheet
        if ln.employee_id and (ln.employee_id, sh.date.replace(day=1)) in trued:
            continue   # replaced by the payroll true-up rows
        who = S._emp(ln.employee) if ln.employee_id else f'{ln.worker_name} ({ln.agency_partner})'[:150]
        base = dec(ln.rate)
        work = dec(ln.cost) - r2(dec(ln.idle_hours) * base) if (ln.package_id and dec(ln.normal_hours) + dec(ln.ot_hours)) else D0
        idle_amt = dec(ln.cost) - work
        kind = 'provisional' if (loaded and ln.employee_id) else 'actual'
        cat = agency if not ln.employee_id else lab
        if work:
            rows.append(dict(kind=kind, date=sh.date, category=cat, package_id=ln.package_id, source_app='jobcosting', source_model='sitesheet', source_id=sh.pk,
                             source_line=ln.pk, document=sh.number, partner=who, description=f'{dec(ln.normal_hours)} h + {dec(ln.ot_hours)} h {ln.get_ot_type_display().lower()}',
                             qty=dec(ln.normal_hours) + dec(ln.ot_hours), amount=r2(work)))
        if idle_amt:
            rows.append(dict(kind=kind, date=sh.date, category=idle, package_id=None, source_app='jobcosting', source_model='sitesheet_idle', source_id=sh.pk,
                             source_line=ln.pk, document=sh.number, partner=who, description='Idle / standby (no work package)',
                             qty=dec(ln.idle_hours) or (dec(ln.normal_hours) + dec(ln.ot_hours)), amount=r2(idle_amt)))
    return rows


S.EXTRA_SOURCES.append(_sheet_rows)

# with the daily site sheets as the labour source, the timesheets are not costed (nothing counted twice)
_ts_rows = S._timesheet_rows


def _timesheet_rows_or_none(job):
    return [] if sheets_mode() else _ts_rows(job)


S.SOURCES[S.SOURCES.index(_ts_rows)] = _timesheet_rows_or_none
LB.TIMESHEETS_COUNT[0] = lambda: not sheets_mode()


def _sheet_hours(a, b):
    if not sheets_mode():
        return []
    out = []
    for ln in SiteSheetLine.objects.filter(sheet__status='approved', sheet__date__gte=a, sheet__date__lte=b).exclude(employee=None).select_related('sheet__job'):
        h = dec(ln.normal_hours) + dec(ln.ot_hours) + dec(ln.idle_hours)
        if h:
            out.append((ln.employee_id, ln.sheet.job.project_id, h))
    return out


LB.HOURS_EXTRA.append(_sheet_hours)

R(Reg('crew', Crew, 'Crew', 'Crews', 'Labour', cols=('job', 'name', 'foreman', 'package', 'kiosk_id', 'is_active'),
      form=('job', 'name', 'foreman', 'package', 'kiosk_id', 'competencies', 'is_active'), manage=('jc_manager', 'jc_site'), view=ALL, create=('jc_manager', 'jc_site'),
      search=('name', 'job__number'), filters=('job', 'is_active'), title='name', subtitle='job', children=(('Members', 'crewmember', 'crew'), ('Site sheets', 'sitesheet', 'crew')),
      links={'kiosk_id': 'jobcosting.kiosks'},
      help="A crew of the job with its foreman, the site kiosk its people punch at and the competencies they need (checked with the site induction)."))
R(Reg('crewmember', CrewMember, 'Crew member', 'Crew members', 'Labour', cols=('employee', 'trade', 'package', 'date_from', 'date_to'),
      form=('crew', 'employee', 'trade', 'package', 'date_from', 'date_to'), manage=('jc_manager', 'jc_site'), view=ALL, create=('jc_manager', 'jc_site'),
      child_of='crew', search=('employee__emp_first_name', 'employee__emp_code'), filters=(), title='employee', saver=member_saver, deletable=True, files=False))
R(Reg('sitesheet', SiteSheet, 'Site sheet', 'Daily site sheets', 'Labour', cols=('number', 'date', 'job', 'crew', 'hours', 'cost', 'status'),
      form=('job', 'crew', 'date', 'note'), manage=('jc_manager', 'jc_site'), view=ALL, create=('jc_manager', 'jc_site'), search=('number', 'job__number', 'crew__name'),
      filters=('status', 'job', 'crew'), title='number', subtitle='date', saver=sheet_saver, edit_when=lambda o: o.status == 'draft', info=('hours', 'cost', 'approved_by'),
      defaults=lambda o, r: o.date or setattr(o, 'date', today()), children=(('Lines', 'sheetline', 'sheet'),),
      actions=[Act('fill', 'Fill from the site punches', a_sheet_fill, lambda o, r: o.status == 'draft' and app.any(r, *MGR, 'jc_site'), style='primary'),
               Act('approve', 'Approve', a_sheet_approve, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary',
                   confirm='The hours become job cost at their rates: overtime at its multiplier, hours without a work package as idle time.'),
               Act('reopen', 'Back to draft', a_sheet_reopen, lambda o, r: o.status == 'approved' and app.any(r, *MGR))],
      help='The daily site sheet of a crew: who worked on which work package, normal hours, overtime and idle time – filled from the site kiosk '
           'punches; the foreman only assigns each person to a work package.'))
R(Reg('sheetline', SiteSheetLine, 'Site sheet line', 'Site sheet lines', 'Labour',
      cols=('employee', 'worker_name', 'package', 'normal_hours', 'ot_hours', 'ot_type', 'idle_hours', 'rate', 'cost', 'source'),
      form=('sheet', 'employee', 'package', 'normal_hours', 'ot_hours', 'ot_type', 'idle_hours', 'agency_partner', 'worker_name', 'rate'),
      manage=('jc_manager', 'jc_site'), view=ALL, create=('jc_manager', 'jc_site'), child_of='sheet', search=('employee__emp_first_name', 'worker_name'), filters=(),
      title='employee', saver=sline_saver, deletable=True, files=False, edit_when=lambda o: o.sheet.status == 'draft'))
try:
    from AttendancePlus.models import Kiosk as _K
    app.provide('jobcosting.kiosks', lambda: _K.objects.filter(is_active=True), lambda x: x.name, ('name',))
except Exception:   # noqa: BLE001
    pass


# ====================================================================== camp and transport by man-days
def month_cost(account, month):
    EL = S._M('ZeoLedger.EntryLine')
    if EL is None or not account:
        return D0
    a = month.replace(day=1)
    b = LB.month_bounds(a)[1]
    agg = EL.objects.filter(posted=True, account__code=account, entry__date__gte=a, entry__date__lte=b).aggregate(d=Sum('debit'), c=Sum('credit'))
    return dec(agg['d']) - dec(agg['c'])


def man_days(a, b):
    """{job id: man-days on site} – a person on a site sheet of a job on a day is one man-day (shared by jobs when on several the same day)"""
    per = defaultdict(set)   # (emp or worker, date) → jobs
    for ln in SiteSheetLine.objects.filter(sheet__status='approved', sheet__date__gte=a, sheet__date__lte=b).select_related('sheet'):
        who = ln.employee_id or f'agency:{ln.agency_partner_id}:{ln.worker_name}'
        per[(who, ln.sheet.date)].add(ln.sheet.job_id)
    out = defaultdict(lambda: D0)
    for jobs in per.values():
        for j in jobs:
            out[j] += Decimal(1) / len(jobs)
    return out


@transaction.atomic
def spread(run_, user=None):
    must(run_.status == 'draft', 'The run is posted already.')
    a = run_.month.replace(day=1)
    b = LB.month_bounds(a)[1]
    if run_.account and not dec(run_.amount):
        run_.amount = r2(month_cost(run_.account, a))
    must(dec(run_.amount) > 0, 'Nothing to spread – enter the amount, or the GL account with cost in the month.', 'amount')
    md = man_days(a, b)
    total = sum(md.values(), D0)
    must(total > 0, 'No approved site sheets in the month – nothing to spread by.')
    run_.lines.all().delete()
    left, n = dec(run_.amount), 0
    items = sorted(md.items())
    for i, (jid, d) in enumerate(items):
        amt = r2(dec(run_.amount) * d / total) if i + 1 < len(items) else left
        left -= amt
        SharedCostLine.objects.create(run=run_, job_id=jid, man_days=d.quantize(Decimal('0.0001')), amount=amt)
        n += 1
    run_.man_days = total.quantize(Decimal('0.0001'))
    run_.status = 'posted'
    run_.category = run_.category or CostCategory.objects.filter(code='OH-CAMP' if run_.kind == 'camp' else 'OH-TRN').first() or S.default_category('overhead')
    run_.save()
    for jid, _ in items:
        S.rebuild(JobProfile.objects.get(pk=jid))
    return n


def _shared_rows(job):
    rows = []
    for ln in SharedCostLine.objects.filter(job=job, run__status='posted').select_related('run', 'run__category'):
        r_ = ln.run
        rows.append(dict(kind='actual', date=LB.month_bounds(r_.month)[1], category=r_.category or S.default_category('overhead'), package_id=None, source_app='jobcosting',
                         source_model='shared', source_id=ln.pk, source_line=None, document=r_.number, partner='',
                         description=f'{r_.get_kind_display()} {r_.month:%m/%Y}: {ln.man_days} of {r_.man_days} man-days'[:255], qty=dec(ln.man_days), amount=r2(ln.amount)))
    return rows


S.EXTRA_SOURCES.append(_shared_rows)


def run_saver(o, request, creating, old):
    if creating:
        o.number = o.number or app.next_number('shared', 'SCR')
    o.month = o.month.replace(day=1)
    o.save()
    return o


def a_spread(o, request, f):
    n = run(lambda: spread(o, request.user))
    return {'message': f'{money(o.amount)} spread over {n} job(s) by {o.man_days} man-days.'}


def a_unspread(o, request, f):
    jobs = list(o.lines.values_list('job_id', flat=True))
    o.lines.all().delete()
    o.status = 'draft'
    o.save(update_fields=['status'])
    for jid in jobs:
        S.rebuild(JobProfile.objects.get(pk=jid))
    return {'message': 'Taken back from the jobs.'}


R(Reg('shared', SharedCostRun, 'Shared site cost', 'Camp and transport', 'Labour', cols=('number', 'month', 'kind', 'account', 'amount', 'man_days', 'status'),
      form=('month', 'kind', 'account', 'amount', 'category'), manage=ACC, view=('jc_manager', 'jc_accounts'), create=ACC, search=('number',), filters=('kind', 'status'),
      title='number', subtitle='month', saver=run_saver, edit_when=lambda o: o.status == 'draft', children=(('Jobs', 'sharedline', 'run'),),
      actions=[Act('spread', 'Spread over the jobs', a_spread, lambda o, r: o.status == 'draft' and app.any(r, *ACC), style='primary',
                   confirm="The month's cost goes to the jobs by the man-days of their approved site sheets."),
               Act('unspread', 'Take back', a_unspread, lambda o, r: o.status == 'posted' and app.any(r, *ACC), style='danger')],
      help="Camp rent, buses, fuel … of a month spread over the jobs by man-days on site (approved daily site sheets). The cost stays in its "
           "GL account; the jobs carry their share."))
R(Reg('sharedline', SharedCostLine, 'Job share', 'Job shares', 'Labour', cols=('job', 'man_days', 'amount'), form=(), manage=ACC, view=('jc_manager', 'jc_accounts'),
      create='none', child_of='run', search=('job__number',), filters=(), title='job', files=False))


# ====================================================================== job cost to units (developer)
def _units_of(job):
    U = S._M('ZeoProperty.Unit')
    if U is None or not (job.property_building_id or job.property_unit_id):
        return []
    qs = U.objects.filter(pk=job.property_unit_id) if job.property_unit_id else U.objects.filter(building_id=job.property_building_id, parent=None)
    return list(qs)


@transaction.atomic
def allocate_units(job, basis='area'):
    units = _units_of(job)
    must(units, 'The job has no Property building or unit.')
    SC = S._M('ZeoProperty.SaleContract')
    cost = dec(S.figures(job)['cost'])
    w = {}
    for u in units:
        sale = SC.objects.filter(unit=u).exclude(status__in=('draft', 'cancelled')).order_by('-id').first() if SC else None
        if basis == 'area':
            w[u.pk] = dec(u.built_up_area or u.area)
        elif basis == 'value':
            w[u.pk] = dec(sale.price if sale else u.price)
        else:
            w[u.pk] = Decimal(1)
    tw = sum(w.values(), D0)
    must(tw > 0, f'The units have no {"area" if basis == "area" else "value"} – choose another basis.')
    left = cost
    for i, u in enumerate(units):
        sale = SC.objects.filter(unit=u).exclude(status__in=('draft', 'cancelled')).order_by('-id').first() if SC else None
        amt = r2(cost * w[u.pk] / tw) if i + 1 < len(units) else left
        left -= amt
        ua, _ = UnitAllocation.objects.get_or_create(job=job, unit_id=u.pk)
        if ua.cos_entry:
            continue   # its cost of sale is posted: kept as it was
        ua.unit_label, ua.basis, ua.weight = u.label[:80], basis, w[u.pk]
        ua.share_pct = (w[u.pk] * 100 / tw).quantize(Decimal('0.0001'))
        ua.amount, ua.sale_id = amt, sale.pk if sale else None
        ua.save()
    return len(units), cost


@transaction.atomic
def cost_of_sale(job, user=None):
    """for each sold unit handed over: Dr cost of properties sold, Cr property under development – its allocated cost"""
    SC = S._M('ZeoProperty.SaleContract')
    n, total = 0, D0
    _ensure('under_development', 'cost_of_units')
    for ua in job.unit_allocations.filter(cos_entry=''):
        sale = SC.objects.filter(pk=ua.sale_id).first() if (SC and ua.sale_id) else None
        if sale is None or not sale.handed_over_on or not dec(ua.amount):
            continue
        res = _journal(date=sale.handed_over_on, lines=[{'account_code': '5510', 'debit': str(ua.amount), 'credit': '0', 'description': f'Cost of {ua.unit_label} ({job.number})'},
                                                        {'account_code': '1560', 'debit': '0', 'credit': str(ua.amount), 'description': f'{ua.unit_label} handed over'}],
                       narration=f'Cost of sale {ua.unit_label} – {job.number}', reference=job.number, source_ref=job.number, branch_id=job.branch_id, user=user)
        must(res is not None, 'Accounting is not active (or the link to it is off).')
        ua.cos_entry = res['number']
        ua.save(update_fields=['cos_entry'])
        n += 1
        total += dec(ua.amount)
    return n, total


def a_units(o, request, f):
    basis = (f.s('basis') or 'area').strip().lower()
    if basis not in ('area', 'value', 'equal'):   # v1.106.8 fix (field check): free text was saved as the basis ("A text is longer …")
        raise AppError('Basis: area, value or equal.', 'basis')
    n, cost = run(lambda: allocate_units(o, basis))
    return {'message': f'Job cost {money(cost)} spread over {n} unit(s).'}


def a_cos(o, request, f):
    n, total = run(lambda: cost_of_sale(o, request.user))
    return {'message': f'Cost of sale posted for {n} handed-over unit(s): {money(total)}.'}


R(Reg('unitalloc', UnitAllocation, 'Unit cost', 'Job cost by unit', 'Property', cols=('job', 'unit_label', 'basis', 'weight', 'share_pct', 'amount', 'sale_id', 'cos_entry'),
      form=(), manage=ACC, view=ALL, create='none', search=('unit_label', 'job__number'), filters=('job', 'basis'), title='unit_label', subtitle='job', files=False,
      help="A developer's job cost (land, construction, design) spread over the units it builds by area, sale value or equally; on handover of a sold "
           'unit its cost becomes cost of sale.'))


# ====================================================================== landlord works as small jobs
@transaction.atomic
def landlord_settle(job, user=None):
    """the cost of a landlord job: capitalised (Dr investment property, Cr job costs capitalised), or a Property billing record to the owner
    (owner statement) or to the tenant – with the markup"""
    must(job.landlord_mode, 'Choose how the landlord works are settled (capitalised or recharged).', 'landlord_mode')
    must(job.close_date is None or job.status != 'closed', 'The job is closed.')
    cost = dec(S.figures(job)['cost'])
    done = dec(job.entries.filter(source_model='landlord').aggregate(s=Sum('qty'))['s'])   # the cost settled before (qty keeps it; amount has the markup)
    amt = r2(cost - done)
    must(amt > 0, 'Nothing new to settle.')
    from .models import JobCostEntry
    if job.landlord_mode == 'capitalise':
        _ensure('investment_property', 'capitalised')
        res = _journal(date=today(), lines=[{'account_code': '1550', 'debit': str(amt), 'credit': '0', 'description': f'{job.number} {job.title} capitalised'},
                                            {'account_code': '5990', 'debit': '0', 'credit': str(amt), 'description': f'{job.number} job cost capitalised'}],
                       narration=f'Landlord works capitalised – {job.number}', reference=job.number, source_ref=job.number, branch_id=job.branch_id, user=user)
        must(res is not None, 'Accounting is not active (or the link to it is off).')
        doc = res['number']
    else:
        PB = S._M('ZeoProperty.Bill')
        must(PB is not None, 'Property is not installed.')
        from ZeoProperty import app as PA
        U, B, L = S._M('ZeoProperty.Unit'), S._M('ZeoProperty.Building'), S._M('ZeoProperty.Lease')
        unit = U.objects.filter(pk=job.property_unit_id).first() if job.property_unit_id else None
        price = r2(amt * (1 + dec(job.recharge_markup_pct) / 100))
        if job.landlord_mode == 'owner':
            owner = (unit.owner if unit else None) or (B.objects.filter(pk=job.property_building_id).values_list('owner', flat=True).first() and
                                                       B.objects.get(pk=job.property_building_id).owner)
            must(owner is not None, 'The unit / building has no owner in Property.')
            b = PA.make_bill(owner=owner, unit=unit, ch=PA.charge('maintenance'), amount=price, due=today(), desc=f'{job.number} {job.title}', source='maintenance')
        else:
            lease = L.objects.filter(pk=job.lease_id).first() if job.lease_id else None
            must(lease is not None, 'Choose the lease of the tenant.', 'lease_id')
            b = PA.make_bill(party=lease.party, unit=lease.unit, lease=lease, ch=PA.charge('maintenance'), amount=price, due=today(), desc=f'{job.number} {job.title}',
                             source='maintenance')
        doc = b.number
    # the job's cost is settled: a revenue row (recharge) or a contra row (capitalised) shows it on the job
    JobCostEntry.objects.create(job=job, date=today(), kind='revenue' if job.landlord_mode != 'capitalise' else 'accrual', category=None, source_app='jobcosting',
                                source_model='landlord', document=doc, description=f'Landlord works – {job.get_landlord_mode_display()}', auto=False, qty=amt,
                                amount=amt if job.landlord_mode == 'capitalise' else r2(amt * (1 + dec(job.recharge_markup_pct) / 100)))
    app.event('job', job.pk, f'Landlord works settled: {doc} ({amt:,.2f})', user)
    return doc, amt


def a_landlord(o, request, f):
    doc, amt = run(lambda: landlord_settle(o, request.user))
    return {'message': f'{money(amt)} {o.get_landlord_mode_display().lower()} – {doc}.'}


app.regs['job'].form = tuple(app.regs['job'].form) + ('landlord_mode', 'lease_id', 'recharge_markup_pct')
app.regs['job'].links = dict(app.regs['job'].links or {}, lease_id='property.leases')
app.regs['job'].children = tuple(app.regs['job'].children) + (('Crews', 'crew', 'job'), ('Site sheets', 'sitesheet', 'job'), ('Unit costs', 'unitalloc', 'job'))
app.regs['job'].actions += [
    Act('units', 'Job cost to units', a_units, lambda o, r: bool(o.property_building_id or o.property_unit_id) and app.any(r, *ACC),
        fields=(('basis', 'Basis', (('area', 'Area'), ('value', 'Sale value'), ('equal', 'Equally')), False),), shown=lambda r: on('unit_costing')),   # v1.106.8 fix: a pick list
    Act('cos', 'Cost of sale of handed-over units', a_cos, lambda o, r: o.unit_allocations.exists() and app.any(r, *ACC), shown=lambda r: on('unit_costing'),
        confirm='Dr cost of properties sold, Cr property under development – the allocated cost of each sold unit handed over.'),
    Act('landlord', 'Settle landlord works', a_landlord, lambda o, r: bool(o.landlord_mode) and app.any(r, *ACC), shown=lambda r: on('landlord_works'),
        confirm='Capitalised: a journal to investment property. Recharged: a Property billing record to the owner (owner statement) or the tenant.'),
]


# ====================================================================== the job page, reports
def job_extra_p4(o, request):
    out = {'tables': []}
    if on('site_sheets') and o.site_sheets.exists():
        ap = SiteSheetLine.objects.filter(sheet__job=o, sheet__status='approved')
        agg = ap.aggregate(n=Sum('normal_hours'), ot=Sum('ot_hours'), i=Sum('idle_hours'), c=Sum('cost'))
        idle_np = dec(ap.filter(package=None).aggregate(s=Sum('normal_hours'))['s']) + dec(ap.filter(package=None).aggregate(s=Sum('ot_hours'))['s'])
        md = sum(man_days(date(2000, 1, 1), date(2100, 1, 1)).get(o.pk, D0) for _ in [0])
        out['tables'].append(tbl('Labour on site', [('normal', 'Normal hours', 'number'), ('ot', 'Overtime hours', 'number'), ('idle', 'Idle / standby hours', 'number'),
                                                    ('md', 'Man-days', 'number'), ('cost', 'Labour cost', 'number')],
                                 [{'normal': dec(agg['n']), 'ot': dec(agg['ot']), 'idle': dec(agg['i']) + idle_np, 'md': md, 'cost': dec(agg['c'])}]))
    if on('unit_costing') and o.unit_allocations.exists():
        out['tables'].append(tbl('Cost by unit', [('unit', 'Unit', 'text'), ('share', 'Share %', 'number'), ('amount', 'Cost', 'number'), ('cos', 'Cost of sale', 'text')],
                                 [{'unit': x.unit_label, 'share': x.share_pct, 'amount': x.amount, 'cos': x.cos_entry} for x in o.unit_allocations.all()]))
    return out


JOB_EXTRA.append(job_extra_p4)


def p4_reports(a, page):
    codes = [a.code(r) for r, _ in a.roles]
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def f(x):
        return float(x or 0)

    def site_labour(run_):
        rows = []
        for ln in SiteSheetLine.objects.filter(sheet__status='approved', sheet__date__gte=run_.date_from, sheet__date__lte=run_.date_to) \
                .select_related('sheet__job', 'employee', 'package', 'agency_partner'):
            rows.append({'date': ln.sheet.date.strftime('%d/%m/%Y'), 'job': ln.sheet.job.number,
                         'who': S._emp(ln.employee) if ln.employee_id else f'{ln.worker_name} ({ln.agency_partner})', 'package': ln.package.code if ln.package_id else 'IDLE',
                         'normal': f(ln.normal_hours), 'ot': f(ln.ot_hours), 'ot_type': ln.get_ot_type_display() if dec(ln.ot_hours) else '', 'idle': f(ln.idle_hours),
                         'rate': f(ln.rate), 'cost': f(ln.cost)})
        return ([('date', 'Date', 'text'), ('job', 'Job', 'text'), ('who', 'Worker', 'text'), ('package', 'Work package', 'text'), ('normal', 'Normal h', 'number'),
                 ('ot', 'Overtime h', 'number'), ('ot_type', 'Overtime kind', 'text'), ('idle', 'Idle h', 'number'), ('rate', 'Hourly cost', 'number'),
                 ('cost', 'Cost', 'number')], rows, {'no_totals': ('rate',), 'filters': ['job', 'package']})

    def shared(run_):
        rows = [{'month': ln.run.month.strftime('%m/%Y'), 'kind': ln.run.get_kind_display(), 'job': ln.job.number, 'man_days': f(ln.man_days), 'amount': f(ln.amount)}
                for ln in SharedCostLine.objects.filter(run__status='posted', run__month__gte=run_.date_from.replace(day=1), run__month__lte=run_.date_to)
                .select_related('run', 'job')]
        return ([('month', 'Month', 'text'), ('kind', 'Cost', 'text'), ('job', 'Job', 'text'), ('man_days', 'Man-days', 'number'), ('amount', 'Share', 'number')],
                rows, {'filters': ['job', 'kind']})

    def units(run_):
        rows = [{'job': x.job.number, 'unit': x.unit_label, 'basis': x.get_basis_display(), 'share': f(x.share_pct), 'amount': f(x.amount), 'cos': x.cos_entry}
                for x in UnitAllocation.objects.select_related('job')]
        return ([('job', 'Job', 'text'), ('unit', 'Unit', 'text'), ('basis', 'Basis', 'text'), ('share', 'Share %', 'number'), ('amount', 'Cost', 'number'),
                 ('cos', 'Cost of sale journal', 'text')], rows, {'no_totals': ('share',)})

    return {'jc-site-labour': ('Site labour', 'Job Costing', 'Hours by worker, job and work package from the approved site sheets: normal, overtime by kind, idle; cost.',
                               site_labour, 'month', codes),
            'jc-shared': ('Camp and transport by job', 'Job Costing', "Each month's camp, transport and other site costs spread over the jobs by man-days.",
                          shared, 'month', acc),
            'jc-units': ('Job cost by unit', 'Job Costing', "A developer's job cost by unit and the cost of sale of the units handed over.", units, None, acc)}


RP.EXTRA.append(p4_reports)

app.settings_fields = tuple(app.settings_fields) + ('labour_source', 'induction_code')
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features += [
    _F('labour_rates', 'Labour rates', 'Labour', 'Hourly cost per employee or trade with the overtime, night, rest-day and public holiday multipliers.',
       regs=('labourrate',), in_use=lambda: LabourRate.objects.count()),
    _F('site_sheets', 'Crews and daily site sheets', 'Labour', 'Crews, daily site sheets filled from the site kiosk punches, approved overtime to the job, idle and '
       'standby time; the crew check (HSE induction and competencies); the sheets can be the labour source instead of timesheets.',
       regs=('crew', 'crewmember', 'sitesheet', 'sheetline'), settings=('labour_source', 'induction_code'), in_use=lambda: SiteSheet.objects.count()),
    _F('shared_costs', 'Camp and transport allocation', 'Labour', 'Camp rent, buses and fuel of a month spread over the jobs by man-days on site.',
       regs=('shared', 'sharedline'), needs=('site_sheets',), in_use=lambda: SharedCostRun.objects.count()),
    _F('unit_costing', 'Job cost to units (developer)', 'Property', "A developer's job cost spread over its units by area, value or equally; the cost of sale on "
       'handover.', regs=('unitalloc',), needs=('property_links',), in_use=lambda: UnitAllocation.objects.count()),
    _F('landlord_works', 'Landlord works', 'Property', 'Refurbishments, fit-outs before leasing and big repairs as small jobs on the building or unit – capitalised, '
       'or recharged to the owner (owner statement) or the tenant.', fields={'job': ('landlord_mode', 'lease_id', 'recharge_markup_pct')}, needs=('property_links',),
       in_use=lambda: JobProfile.objects.exclude(landlord_mode='').count()),
]
