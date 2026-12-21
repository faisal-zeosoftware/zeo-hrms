"""ZEO Job Costing phase 5 (v1.98.0) – building blocks: retainers, pass-through charges, resource deployment, cost accruals, quantity formula
templates, bookings of shared resources and funding sources; agency labour matched to the site hours; the manpower plan by trade; Property
service-charge works against the building's service-charge budget."""
import ast
import calendar
import operator
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum

from zeo.appkit.engine import Act, AppError, Reg, add_months, today

from . import phase2 as P2
from . import reports as RP
from . import services as S
from .app import ACC, ALL, EST, JOB_EXTRA, MGR, SITE, R, app, money, run, tbl
from .models import (AgencyInvoice, Booking, CostAccrual, CostCategory, CrewMember, Deployment, EstimateLine, FormulaTemplate, FundingDraw, FundingSource,
                     JobCostSettings, JobProfile, ManpowerPlan, PassThrough, Retainer, RetainerPeriod, SiteSheetLine)

D0 = Decimal(0)
dec, r2, must, JobError = S.dec, S.r2, S.must, S.JobError
on = S.features_on


def _call(hook, **kw):
    from zeo.appkit.engine import call
    return call(app, 'ZeoLedger', hook, **kw)


def _tax(use='sale'):
    return S.tax_code(use, 'SR')[0]   # v1.100.0 the company's own standard code (its country and rate)


def _ensure(code, name, group, ar=''):
    try:
        from ZeoLedger.closing import ensure_account
        ensure_account(code, name, group, ar)
    except Exception:   # noqa: BLE001
        pass


def month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


# ====================================================================== retainers
def periods_due(rt, upto=None):
    """the periods of the retainer that have started and are not invoiced"""
    upto = upto or today()
    step = 1 if rt.period == 'monthly' else 3
    out, a = [], rt.start
    done = set(rt.periods.values_list('period_from', flat=True))
    while a <= upto and (rt.end is None or a <= rt.end):
        b = add_months(a, step) - timedelta(days=1)
        if a not in done:
            out.append((a, b))
        a = add_months(a, step)
    return out


def hours_in(job, a, b):
    """hours booked to the job in the period: approved timesheets and site sheets"""
    h = D0
    TS, TX = S._M('ProjectManagement.TimeSheet'), S._M('ProjectControl.TimesheetExtra')
    if TS is not None and TX is not None:
        ids = list(TS.objects.filter(project_id=job.project_id, date__gte=a, date__lte=b).values_list('pk', flat=True))
        h += dec(TX.objects.filter(timesheet_id__in=ids, approval_status='approved').aggregate(s=Sum('hours'))['s'])
    agg = SiteSheetLine.objects.filter(sheet__job=job, sheet__status='approved', sheet__date__gte=a, sheet__date__lte=b).aggregate(n=Sum('normal_hours'), o=Sum('ot_hours'))
    return h + dec(agg['n']) + dec(agg['o'])


@transaction.atomic
def invoice_retainer(rt, user=None):
    must(rt.status == 'active', 'Activate the retainer first.')
    must(rt.job.partner_id, 'The job has no customer.')
    P2.ensure_accounts('revenue_account')
    s = JobCostSettings.get()
    made = []
    for a, b in periods_due(rt):
        hrs = hours_in(rt.job, a, b)
        over = max(D0, hrs - dec(rt.hours_included)) if dec(rt.hours_included) else D0
        lines = [{'description': f'{rt.title} – {a:%d/%m/%Y} to {b:%d/%m/%Y}', 'qty': 1, 'price': str(rt.amount), 'tax_code': _tax(), 'account_code': s.revenue_account}]
        if over and dec(rt.overage_rate):
            lines.append({'description': f'Hours above the {rt.hours_included} included', 'qty': str(over), 'price': str(rt.overage_rate), 'tax_code': _tax(),
                          'account_code': s.revenue_account})
        amt = r2(dec(rt.amount) + over * dec(rt.overage_rate))
        res = _call('make_doc', kind='invoice', partner_id=rt.job.partner_id, date=min(b, today()), reference=rt.number, source='jobcosting', source_ref=rt.number,
                    branch_id=rt.job.branch_id, user=user, lines=lines)
        must(res is not None, 'Accounting is not active (or the link to it is off).')
        made.append(RetainerPeriod.objects.create(retainer=rt, period_from=a, period_to=b, hours=hrs, overage_hours=over, amount=amt, doc_id=res['id'],
                                                  doc_number=res['number']))
    if made:
        S.rebuild(rt.job)
    return made


def _retainer_rows(job):
    rows = []
    ps = list(RetainerPeriod.objects.filter(retainer__job=job).select_related('retainer'))
    # v1.106.11 the revenue on the invoice's date: a period billed before it ends (the invoice takes today) was entered on the period's
    # last day – a day still to come (the job's revenue, its cost report and the dashboards counted it ahead)
    Doc = S._M('ZeoLedger.Document')
    dates = dict(Doc.objects.filter(pk__in=[p.doc_id for p in ps if p.doc_id]).values_list('pk', 'date')) if Doc is not None else {}
    for p in ps:
        rows.append(dict(kind='revenue', date=min(p.period_to, dates.get(p.doc_id) or p.period_to), category=None, package_id=None, source_app='jobcosting', source_model='retainer', source_id=p.pk, source_line=None,
                         document=p.doc_number, partner=str(job.partner or '')[:150], description=f'{p.retainer.title} {p.period_from:%m/%Y}'[:255], qty=Decimal(1),
                         amount=r2(p.amount)))
    return rows


S.EXTRA_SOURCES.append(_retainer_rows)


def rt_saver(o, request, creating, old):
    if creating:
        o.number = o.number or app.next_number('retainer', 'RET')
    o.save()
    return o


def a_rt_invoice(o, request, f):
    made = run(lambda: invoice_retainer(o, request.user))
    return {'message': f'{len(made)} period(s) invoiced: ' + ', '.join(p.doc_number for p in made) if made else 'No period due.'}


R(Reg('retainer', Retainer, 'Retainer', 'Retainers', 'Building blocks', cols=('number', 'job', 'title', 'amount', 'period', 'start', 'end', 'hours_included', 'status'),
      form=('job', 'title', 'amount', 'period', 'start', 'end', 'hours_included', 'overage_rate', 'status'), manage=ACC, view=ALL, create=ACC, search=('number', 'title', 'job__number'),
      filters=('status', 'period', 'job'), title='number', subtitle='title', saver=rt_saver, children=(('Periods', 'rtperiod', 'retainer'),),
      actions=[Act('invoice', 'Invoice the periods due', a_rt_invoice, lambda o, r: o.status == 'active' and app.any(r, *ACC), style='primary',
                   confirm='A tax invoice for each period started and not invoiced: the fee, and the hours above the included hours at their rate.')],
      help='A fixed fee billed every month or quarter for a job (maintenance, consultancy, a site team on call) with the hours it includes and the '
           'rate of the hours above them.'))
R(Reg('rtperiod', RetainerPeriod, 'Retainer period', 'Retainer periods', 'Building blocks', cols=('period_from', 'period_to', 'hours', 'overage_hours', 'amount', 'doc_number'),
      form=(), manage=ACC, view=ALL, create='none', child_of='retainer', search=(), filters=(), title='period_from', files=False))


# ====================================================================== pass-through charges
def pt_saver(o, request, creating, old):
    if o.status == 'billed' and not creating:
        raise AppError('A billed charge is not changed.')
    if o.entry_id:
        if o.entry.job_id != o.job_id:
            raise AppError('Choose a cost entry of this job.', 'entry')
        o.cost = o.entry.amount
        o.description = o.description or o.entry.description[:255]
        if PassThrough.objects.filter(entry_id=o.entry_id).exclude(pk=o.pk).exists():
            raise AppError('This cost is passed through already.', 'entry')
    elif not o.description:
        raise AppError('Describe the charge (or choose the cost entry).', 'description')
    o.price = r2(dec(o.cost) * (1 + dec(o.markup_pct) / 100))
    o.save()
    return o


@transaction.atomic
def bill_pass_through(job, user=None):
    items = list(job.pass_throughs.filter(status='to_bill'))
    must(items, 'Nothing to bill.')
    must(job.partner_id, 'The job has no customer.')
    P2.ensure_accounts('revenue_account')
    s = JobCostSettings.get()
    lines = [{'description': f'{x.description} (recharged)'[:200], 'qty': 1, 'price': str(x.price), 'tax_code': _tax(), 'account_code': s.revenue_account} for x in items]
    res = _call('make_doc', kind='invoice', partner_id=job.partner_id, date=today(), reference=f'{job.number} recharges', source='jobcosting', source_ref=job.number,
                branch_id=job.branch_id, user=user, lines=lines)
    must(res is not None, 'Accounting is not active (or the link to it is off).')
    for x in items:
        x.status, x.doc_id, x.doc_number = 'billed', res['id'], res['number']
        x.save(update_fields=['status', 'doc_id', 'doc_number'])
    S.rebuild(job)
    return res, sum((dec(x.price) for x in items), D0)


def _pt_rows(job):
    rows = []
    for x in job.pass_throughs.all():
        if not x.entry_id and dec(x.cost):   # a typed cost (not already a job cost entry) is job cost too
            rows.append(dict(kind='actual', date=today() if x.status == 'to_bill' else today(), category=S.default_category('overhead'), package_id=None,
                             source_app='jobcosting', source_model='passthrough_cost', source_id=x.pk, source_line=None, document=x.doc_number, partner='',
                             description=x.description[:255], qty=Decimal(1), amount=r2(x.cost)))
        if x.status == 'billed':
            rows.append(dict(kind='revenue', date=today(), category=None, package_id=None, source_app='jobcosting', source_model='passthrough', source_id=x.pk,
                             source_line=None, document=x.doc_number, partner=str(job.partner or '')[:150], description=f'Recharge: {x.description}'[:255],
                             qty=Decimal(1), amount=r2(x.price)))
    return rows


S.EXTRA_SOURCES.append(_pt_rows)


def a_job_pt(o, request, f):
    res, total = run(lambda: bill_pass_through(o, request.user))
    return {'message': f'Invoice {res["number"]}: {money(total)} of pass-through charges.'}


R(Reg('passthrough', PassThrough, 'Pass-through charge', 'Pass-through charges', 'Building blocks', cols=('job', 'description', 'cost', 'markup_pct', 'price', 'status', 'doc_number'),
      form=('job', 'entry', 'description', 'cost', 'markup_pct'), manage=ACC, view=ALL, create=ACC, search=('description', 'job__number'), filters=('status', 'job'),
      title='description', subtitle='job', saver=pt_saver, deletable=True, edit_when=lambda o: o.status == 'to_bill',
      help='A cost of the job billed on to the customer at cost or with a markup – permits, utility connections, third-party tests. Choose the job '
           'cost entry (or type the cost); "Bill pass-through charges" on the job invoices all those to bill.'))
app.option('cost-entries', lambda: S._M('ZeoJobCost.JobCostEntry').objects.filter(kind='actual'), lambda x: f'{x.job.number} {x.document} {x.description} {x.amount:,.2f}',
           ('document', 'description'), S._M('ZeoJobCost.JobCostEntry'))


# ====================================================================== resource deployment
def dep_check(o, request, old):
    if o.date_to < o.date_from:
        raise AppError('The end is before the start.', 'date_to')
    if o.kind == 'employee' and not o.employee_id:
        raise AppError('Choose the employee.', 'employee')
    if o.kind == 'equipment' and not (o.resource or o.asset_id):
        raise AppError('Name the equipment.', 'resource')
    qs = Deployment.objects.filter(date_from__lte=o.date_to, date_to__gte=o.date_from).exclude(pk=o.pk)
    qs = qs.filter(employee=o.employee) if o.kind == 'employee' else (qs.filter(asset_id=o.asset_id) if o.asset_id else qs.filter(resource__iexact=o.resource))
    other = qs.select_related('job').first()
    if other is not None:
        raise AppError(f'Already deployed on {other.job.number} from {other.date_from:%d/%m/%Y} to {other.date_to:%d/%m/%Y}.', 'date_from')


def _dep_rows(job):
    rows = []
    t = today()
    for x in job.deployments.all():
        end = min(x.date_to, t)
        if end < x.date_from or not dec(x.daily_cost):
            continue
        # one row a month (cost so far)
        a = x.date_from
        while a <= end:
            b = min(month_end(a), end)
            days = (b - a).days + 1
            rows.append(dict(kind='actual', date=b, category=S.default_category('equipment' if x.kind == 'equipment' else 'labour'), package_id=x.package_id,
                             source_app='jobcosting', source_model='deployment', source_id=x.pk, source_line=int(a.strftime('%Y%m')),
                             document=f'DEP {x.pk}', partner=S._emp(x.employee) if x.employee_id else x.resource[:150],
                             description=f'{x.resource or "Deployed"}: {days} day(s) × {dec(x.daily_cost):,.2f}'[:255], qty=Decimal(days), amount=r2(days * dec(x.daily_cost))))
            a = b + timedelta(days=1)
    return rows


S.EXTRA_SOURCES.append(_dep_rows)


def _dims(job):
    try:
        from ZeoProjects.erp_links import dims_for
        return dims_for(job.project_id) or {}
    except Exception:   # noqa: BLE001
        return {}


# v1.106.5 deployment charges reach the general ledger (before, only the job cost ledger had them: the job and the books never agreed)
def post_deployments(job=None, user=None, deployment=None):
    """for each deployment: the cost so far by month against what was posted; the difference is journalled (debit the category's cost account
    with the job's project, credit the recovery account). Returns the number of journals."""
    from .models import JobCostSettings
    st = JobCostSettings.get()
    if not st.deployment_journal:
        return 0
    rec_acct = (st.recovery_account or '5990').strip()
    _ensure(rec_acct, 'Recovery of internal plant and staff charges', 'cost_of_sales', 'استرداد تكاليف المعدات والموظفين الداخلية')
    qs = Deployment.objects.filter(daily_cost__gt=0).select_related('job')
    if job is not None:
        qs = qs.filter(job=job)
    if deployment is not None:   # v1.106.9 the button on a deployment posts that one (it passed the deployment as the job and failed)
        qs = qs.filter(pk=deployment.pk)
    n = 0
    for x in qs:
        want = {}
        for r in _dep_rows(x.job):
            if r['source_id'] == x.pk:
                want[str(r['source_line'])] = want.get(str(r['source_line']), D0) + dec(r['amount'])
        done = {k: dec(v) for k, v in (x.posted or {}).items()}
        cat = S.default_category('equipment' if x.kind == 'equipment' else 'labour')
        acct = S.category_account(cat) or ('5400' if x.kind == 'equipment' else '5200')
        _ensure(acct, getattr(cat, 'name', '') or 'Job cost', 'cost_of_sales')
        dm = _dims(x.job)
        changed = False
        for month in sorted(set(want) | set(done)):
            diff = r2(want.get(month, D0) - done.get(month, D0))
            if not diff:
                continue
            y, m_ = int(month[:4]), int(month[4:])
            on_ = min(month_end(date(y, m_, 1)), today())
            who = x.resource or (S._emp(x.employee) if x.employee_id else '') or 'deployment'
            what = f'{x.job.number} {who} {m_:02d}/{y}'[:200]
            dr = {'account_code': acct, 'debit': str(max(diff, D0)), 'credit': str(max(-diff, D0)), 'description': f'{what} – deployment charge'}
            if dm:
                dr['dims'] = dm
            cr = {'account_code': rec_acct, 'debit': str(max(-diff, D0)), 'credit': str(max(diff, D0)), 'description': f'{what} – recovered'}
            res = _call('journal', date=on_, lines=[dr, cr], narration=f'Deployment charge {what}', reference=f'DEP {x.pk}',
                        source_ref=f'DEP-{x.pk}-{month}', branch_id=x.job.branch_id, user=user)
            must(res is not None, 'Accounting is not active (or the link to it is off) – the deployment charges cannot be posted.')
            done[month] = want.get(month, D0)
            changed = True
            n += 1
        if changed:
            x.posted = {k: str(v) for k, v in done.items() if v}
            x.save(update_fields=['posted'])
    return n


def a_post_deployments(o, request, f):
    n = run(lambda: post_deployments(user=request.user, deployment=o))
    return {'message': f'{n} journal(s) posted for the deployments.' if n else 'The deployment charges are up to date in Accounting.'}


S.DAILY_EXTRA.append(lambda: post_deployments())


def dep_saver(o, request, creating, old):
    o.save()
    S.rebuild(o.job)
    return o


R(Reg('deployment', Deployment, 'Deployment', 'Resource deployment', 'Building blocks', cols=('job', 'kind', 'employee', 'resource', 'package', 'date_from', 'date_to', 'daily_cost'),
      form=('job', 'kind', 'employee', 'resource', 'asset_id', 'package', 'date_from', 'date_to', 'daily_cost', 'note'), manage=MGR, view=ALL, create=MGR,
      search=('resource', 'employee__emp_first_name', 'job__number'), filters=('kind', 'job'), title='resource', subtitle='job', check=dep_check, saver=dep_saver,
      deletable=True, files=False, links={'asset_id': 'jobcosting.assets'},
      actions=[Act('post_charges', 'Post the charges to Accounting', a_post_deployments, lambda o, r: app.any(r, *ACC),
                   confirm='The cost so far is journalled month by month (job cost with the project against the recovery account); only differences are posted again.')],
      help='People and equipment deployed on a job for a period at a daily cost; the cost so far is job cost; one resource is never on two jobs at once.'))
try:
    from ZeoAssets.models import Asset as _AS
    app.provide('jobcosting.assets', lambda: _AS.objects.all(), lambda x: str(x), ('name',))
except Exception:   # noqa: BLE001
    pass


# ====================================================================== cost accruals
@transaction.atomic
def post_accrual(a, user=None):
    must(a.status == 'draft', 'Only a draft accrual is posted.')
    acct = S.category_account(a.category) or '5150'
    _ensure('2200', 'Accrued expenses', 'current_liability', 'مصروفات مستحقة')
    _ensure(acct, a.category.name, 'cost_of_sales')
    res = _call('journal', date=a.date, lines=[{'account_code': acct, 'debit': str(a.amount), 'credit': '0', 'description': f'{a.job.number} {a.description}'},
                                               {'account_code': '2200', 'debit': '0', 'credit': str(a.amount), 'description': f'{a.job.number} accrued'}],
                narration=f'Accrued cost {a.job.number}: {a.description}', reference=a.number, source_ref=a.number, branch_id=a.job.branch_id, user=user)
    must(res is not None, 'Accounting is not active (or the link to it is off).')
    a.status, a.entry_number = 'posted', res['number']
    a.save(update_fields=['status', 'entry_number'])
    S.rebuild(a.job)
    return res


@transaction.atomic
def reverse_accrual(a, user=None, on_=None):
    must(a.status == 'posted', 'Only a posted accrual is reversed.')
    acct = S.category_account(a.category) or '5150'
    res = _call('journal', date=on_ or a.reverse_on, lines=[{'account_code': '2200', 'debit': str(a.amount), 'credit': '0', 'description': f'{a.job.number} reversal'},
                                                            {'account_code': acct, 'debit': '0', 'credit': str(a.amount), 'description': f'{a.job.number} {a.description} reversed'}],
                narration=f'Reversal of {a.entry_number}', reference=a.number, source_ref=a.number, branch_id=a.job.branch_id, user=user)
    a.status, a.reversal_number = 'reversed', res['number'] if res else ''
    a.save(update_fields=['status', 'reversal_number'])
    S.rebuild(a.job)
    return res


def reverse_due(on_=None):
    on_ = on_ or today()
    n = 0
    for a in CostAccrual.objects.filter(status='posted', reverse_on__lte=on_):
        reverse_accrual(a, None, a.reverse_on)
        n += 1
    return n


S.DAILY_EXTRA.append(lambda: reverse_due())


def _accrual_rows(job):
    rows = []
    for a in job.accruals.filter(status__in=('posted', 'reversed')):
        rows.append(dict(kind='accrual', date=a.date, category=a.category, package_id=a.package_id, source_app='jobcosting', source_model='accrual', source_id=a.pk,
                         source_line=None, document=a.entry_number or a.number, partner='', description=a.description[:255], qty=Decimal(1), amount=r2(a.amount)))
        if a.status == 'reversed':
            rows.append(dict(kind='accrual', date=a.reverse_on, category=a.category, package_id=a.package_id, source_app='jobcosting', source_model='accrual_rev',
                             source_id=a.pk, source_line=None, document=a.reversal_number or a.number, partner='', description=f'Reversed: {a.description}'[:255],
                             qty=Decimal(1), amount=-r2(a.amount)))
    return rows


S.EXTRA_SOURCES.append(_accrual_rows)


def acc_saver(o, request, creating, old):
    if creating:
        o.number = o.number or app.next_number('accrual', 'ACR')
    if o.reverse_on and o.reverse_on < o.date:
        raise AppError('The reversal date is before the accrual date.', 'reverse_on')
    o.save()
    return o


R(Reg('accrual', CostAccrual, 'Cost accrual', 'Cost accruals', 'Building blocks', cols=('number', 'job', 'date', 'category', 'description', 'amount', 'reverse_on', 'status', 'entry_number'),
      form=('job', 'date', 'category', 'package', 'description', 'amount', 'reverse_on'), manage=ACC, view=ALL, create=ACC, search=('number', 'description', 'job__number'),
      filters=('status', 'job'), title='number', subtitle='description', saver=acc_saver, edit_when=lambda o: o.status == 'draft',
      defaults=lambda o, r: (o.date or setattr(o, 'date', month_end(today()))) and None,
      actions=[Act('post', 'Post', lambda o, r, f: {'message': f'Journal {run(lambda: post_accrual(o, r.user))["number"]} posted.'},
                   lambda o, r: o.status == 'draft' and app.any(r, *ACC), style='primary', confirm='Dr the category cost account, Cr accrued expenses (2200).'),
               Act('reverse', 'Reverse now', lambda o, r, f: (run(lambda: reverse_accrual(o, r.user, today())), {'message': 'Reversed.'})[1],
                   lambda o, r: o.status == 'posted' and app.any(r, *ACC), style='danger')],
      help='A cost of work done but not billed yet (a month-end accrual): job cost and a journal now, reversed on its date (every night) when the bill comes.'))


# ====================================================================== quantity formula templates
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def evaluate(expr, values):
    """a quantity from a formula with + − × ÷ ( ), numbers and the variables (no names, calls or anything else)"""
    expr = expr.replace('×', '*').replace('÷', '/').replace('−', '-')
    tree = ast.parse(expr, mode='eval')

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return Decimal(str(n.value))
        if isinstance(n, ast.Name):
            if n.id not in values:
                raise JobError(f'Enter {n.id}.')
            return dec(values[n.id])
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Div) and not b:
                raise JobError('Division by zero in the formula.')
            return _OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        raise JobError('Only numbers, the variables, + − × ÷ and brackets are allowed in a formula.')
    return ev(tree)


def ft_check(o, request, old):
    try:   # v1.101.2 text that is not a formula: a message (it was a server error)
        names = {n.id for n in ast.walk(ast.parse((o.expression or '').replace('×', '*').replace('÷', '/').replace('−', '-'), mode='eval')) if isinstance(n, ast.Name)}
    except (SyntaxError, ValueError):
        raise AppError('This is not a valid formula – use numbers, variables in capitals, + − × ÷ and brackets, e.g. 2*(L+W)*H-O.', 'expression')
    try:
        evaluate(o.expression, {k: 1 for k in names})
    except JobError as e:
        raise AppError(e.message, 'expression')
    if not o.variables:
        o.variables = [{'code': k, 'label': k} for k in sorted(names)]


def a_ft_apply(o, request, f):
    """the quantity of an estimate line from this formula"""
    ln = EstimateLine.objects.filter(pk=f.i('line', True, 'Estimate line')).select_related('estimate').first()
    if ln is None:
        raise AppError('Choose the estimate line.', 'line')
    import json as _j
    vals = f.s('values')
    try:
        vals = _j.loads(vals) if isinstance(vals, str) and vals.strip() else (vals or {})
        # v1.106.10 fix (field check): a number or a list that is valid JSON ("12", "[1]") was a server error
        if not isinstance(vals, dict):
            raise ValueError
    except ValueError:
        raise AppError('Values as {"L": 12, "W": 8, "H": 3}.', 'values')
    q = run(lambda: evaluate(o.expression, {str(k).upper(): v for k, v in vals.items()}))
    if not q.is_finite() or abs(q) >= Decimal('1e12'):   # v1.106.10 fix: "NaN" / "Infinity" / a huge value could not be saved
        raise AppError('The formula gives no usable quantity with these values.', 'values')
    ln.qty = q.quantize(Decimal('0.0001'))
    ln.nos = ln.length = ln.width = ln.height = ln.kgm = None   # the formula replaces the measurement
    ln.measure = {'formula': o.code, 'values': vals}
    ln.unit = o.unit or ln.unit
    ln.save(update_fields=['qty', 'measure', 'unit', 'nos', 'length', 'width', 'height', 'kgm'])
    S.recalc(ln.estimate)
    return {'message': f'{ln.description}: {ln.qty} {ln.unit} ({o.code}).'}


R(Reg('formula', FormulaTemplate, 'Quantity formula', 'Quantity formulas', 'Building blocks', cols=('code', 'name', 'expression', 'unit', 'is_active'),
      form=('code', 'name', 'expression', 'variables', 'unit', 'is_active'), manage=EST, view=ALL, create=EST, search=('code', 'name'), filters=('is_active',), title='code',
      subtitle='name', check=ft_check, deletable=True, files=False,
      actions=[Act('apply', 'Quantity of an estimate line', a_ft_apply, lambda o, r: o.is_active and app.any(r, *EST), style='primary',
                   fields=(('line', 'Estimate line', 'int', True), ('values', 'Values, e.g. {"L": 12, "W": 8, "H": 3}', 'text', True)))],
      help='Quantity formulas for estimate lines – wall paint 2×(L+W)×H − O, concrete L×W×D, pipe runs … – variables in capitals; only numbers, '
           '+ − × ÷ and brackets.'))


# ====================================================================== bookings
def bk_check(o, request, old):
    if o.end <= o.start:   # v1.107.15 an end equal to the start was called "before the start"
        raise AppError('The end must be later than the start.', 'end')
    if o.status != 'cancelled':
        other = Booking.objects.filter(resource__iexact=o.resource, start__lt=o.end, end__gt=o.start).exclude(status='cancelled').exclude(pk=o.pk).select_related('job').first()
        if other is not None:
            raise AppError(f'{o.resource} is booked for {other.job.number} from {other.start:%d/%m %H:%M} to {other.end:%d/%m %H:%M}.', 'start')


def _booking_rows(job):
    rows = []
    for b in job.bookings.filter(status='used'):
        hrs = Decimal((b.end - b.start).total_seconds()) / 3600
        if dec(b.hourly_cost):
            rows.append(dict(kind='actual', date=b.start.date(), category=b.category or S.default_category('equipment'), package_id=None, source_app='jobcosting',
                             source_model='booking', source_id=b.pk, source_line=None, document=f'BK {b.pk}', partner=b.resource[:150],
                             description=f'{b.resource} {hrs:.2f} h'[:255], qty=hrs.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP'), amount=r2(hrs * dec(b.hourly_cost))))
    return rows


S.EXTRA_SOURCES.append(_booking_rows)


def a_bk_used(o, request, f):
    # v1.106.16 (QA after 1.106.15) a booking of a crane until 09/03/2027 was marked used in December: its 2,600 hours to come were job
    # cost at once (dated on its first day) – the job showed 102 million of cost on 4 million of contracts. Used once the time is over
    from django.utils import timezone as _tz
    if o.end and o.end > _tz.now():
        raise AppError(f'The booking runs until {_tz.localtime(o.end):%d/%m/%Y %H:%M} – mark it used when it is over (its hours become job cost), '
                       f'or change its end to the time it was really used.', 'end')
    o.status = 'used'
    o.save(update_fields=['status'])
    S.rebuild(o.job)
    return {'message': 'Used – its cost is on the job.'}


def a_bk_cancel(o, request, f):
    o.status = 'cancelled'
    o.save(update_fields=['status'])
    return {'message': 'Cancelled – the time is free again.'}


R(Reg('booking', Booking, 'Booking', 'Bookings', 'Building blocks', cols=('resource', 'job', 'start', 'end', 'hourly_cost', 'status'),
      form=('job', 'resource', 'start', 'end', 'hourly_cost', 'category', 'note'), manage=('jc_manager', 'jc_site'), view=ALL, create=('jc_manager', 'jc_site'),
      search=('resource', 'job__number'), filters=('status', 'job'), title='resource', subtitle='job', check=bk_check, edit_when=lambda o: o.status == 'booked',
      actions=[Act('used', 'Used', a_bk_used, lambda o, r: o.status == 'booked', style='primary'),
               Act('cancel', 'Cancel', a_bk_cancel, lambda o, r: o.status == 'booked', style='danger')],
      help='A shared resource – tower crane, hoist, concrete pump, meeting room, vehicle – booked for a job; overlapping bookings are refused; a used '
           'booking is job cost at its hourly cost.'))


# ====================================================================== funding sources
def funding(job):
    committed = dec(job.funding.aggregate(s=Sum('committed'))['s'])
    drawn = dec(FundingDraw.objects.filter(source__job=job).aggregate(s=Sum('amount'))['s'])
    eac = dec(S.figures(job)['eac'])
    return {'committed': committed, 'drawn': drawn, 'available': committed - drawn, 'eac': eac, 'gap': max(D0, eac - committed)}


R(Reg('funding', FundingSource, 'Funding source', 'Funding sources', 'Building blocks', cols=('job', 'name', 'kind', 'committed'),
      form=('job', 'name', 'kind', 'committed', 'note'), manage=ACC, view=ALL, create=ACC, search=('name', 'job__number'), filters=('kind', 'job'), title='name', subtitle='job',
      children=(('Draws', 'fdraw', 'source'),), deletable=True,
      help='Where the money of a job comes from – owner equity, a project loan, a grant, the customer – committed and drawn, against the cost at completion.'))
R(Reg('fdraw', FundingDraw, 'Draw', 'Draws', 'Building blocks', cols=('date', 'amount', 'reference'), form=('source', 'date', 'amount', 'reference'), manage=ACC, view=ALL,
      create=ACC, child_of='source', search=('reference',), filters=(), title='date', deletable=True, files=False))


# ====================================================================== agency labour
def match_agency(inv):
    """the hours and cost of the supplier's workers on the approved site sheets of the month"""
    a = inv.month.replace(day=1)
    b = month_end(a)
    qs = SiteSheetLine.objects.filter(agency_partner=inv.partner, sheet__status='approved', sheet__date__gte=a, sheet__date__lte=b)
    agg = qs.aggregate(n=Sum('normal_hours'), o=Sum('ot_hours'), i=Sum('idle_hours'), c=Sum('cost'))
    inv.hours_on_sheets = dec(agg['n']) + dec(agg['o']) + dec(agg['i'])
    inv.cost_on_sheets = r2(agg['c'] or 0)
    inv.difference = r2(dec(inv.amount) - inv.cost_on_sheets)
    tol = dec(JobCostSettings.get().agency_tolerance_pct)
    ok = dec(inv.hours_billed) <= inv.hours_on_sheets and abs(inv.difference) <= r2(inv.cost_on_sheets * tol / 100)
    inv.status = 'matched' if ok else 'disputed'
    inv.save()
    return inv


@transaction.atomic
def bill_agency(inv, user=None):
    must(inv.status == 'matched', 'Only a matched invoice is billed – the hours or the amount differ from the site sheets.')
    lab = CostCategory.objects.filter(code='LAB-AGY').first() or S.default_category('labour')
    acct = S.category_account(lab) or '5120'
    _ensure(acct, 'Agency labour', 'cost_of_sales')
    res = _call('make_doc', kind='bill', partner_id=inv.partner_id, date=today(), reference=inv.number, supplier_ref=inv.supplier_ref or inv.number, source='jobcosting',
                source_ref=inv.number, user=user,
                lines=[{'description': f'Manpower {inv.month:%m/%Y}: {inv.hours_billed} h', 'qty': 1, 'price': str(inv.amount), 'tax_code': _tax('purchase'), 'account_code': acct}])
    must(res is not None, 'Accounting is not active (or the link to it is off).')
    inv.status, inv.doc_id, inv.doc_number = 'billed', res['id'], res['number']
    inv.save(update_fields=['status', 'doc_id', 'doc_number'])
    return res


def ag_saver(o, request, creating, old):
    if creating:
        o.number = o.number or app.next_number('agency', 'AGY')
    o.month = o.month.replace(day=1)
    o.save()
    match_agency(o)
    return o


R(Reg('agency', AgencyInvoice, 'Agency invoice', 'Agency labour', 'Labour',
      cols=('number', 'partner', 'month', 'hours_billed', 'hours_on_sheets', 'amount', 'cost_on_sheets', 'difference', 'status', 'doc_number'),
      form=('partner', 'month', 'supplier_ref', 'hours_billed', 'amount'), manage=ACC, view=('jc_manager', 'jc_accounts'), create=ACC, search=('number', 'supplier_ref', 'partner__name'),
      filters=('status', 'partner'), title='number', subtitle='partner', saver=ag_saver, edit_when=lambda o: o.status in ('draft', 'disputed'),
      info=('hours_on_sheets', 'cost_on_sheets', 'difference'),
      actions=[Act('match', 'Match with the site sheets', lambda o, r, f: {'message': f'{match_agency(o).get_status_display()}: {o.hours_on_sheets} h on the sheets, '
                                                                               f'difference {money(o.difference)}.'}, lambda o, r: o.status in ('draft', 'disputed')),
               Act('bill', 'Make the bill', lambda o, r, f: {'message': f'Bill {run(lambda: bill_agency(o, r.user))["number"]} made.'},
                   lambda o, r: o.status == 'matched' and app.any(r, *ACC), style='primary')],
      help="A manpower supplier's invoice for a month matched to its workers' hours on the approved site sheets; the bill is made only when the hours "
           'are not more than on the sheets and the amount is within the tolerance.'))


# ====================================================================== manpower plan
def monday(d):
    return d - timedelta(days=d.weekday())


@transaction.atomic
def plan_from_budget(job):
    """labour budget ÷ the hourly cost ÷ the week's hours → headcount, spread evenly over the weeks of the job (one row per trade of its crews,
    else 'General')"""
    must(job.start_date and job.end_date, 'Enter the start and planned completion of the job.')
    s = JobCostSettings.get()
    hpw = dec(s.hours_per_week) or Decimal(48)
    lab = sum((v for (wp, c), v in S.revised_budget(job).items() if c and CostCategory.objects.filter(pk=c, cost_type__kind='labour').exists()), D0)
    must(lab > 0, 'The job has no labour budget.')
    rate = dec(s.plan_hourly_cost) or Decimal(20)
    hours = lab / rate
    weeks = []
    w = monday(job.start_date)
    while w <= job.end_date:
        weeks.append(w)
        w += timedelta(days=7)
    trades = sorted({x for x in CrewMember.objects.filter(crew__job=job).values_list('trade', flat=True) if x}) or ['General']
    job.manpower.all().delete()
    per = hours / len(weeks) / hpw / len(trades)
    for w in weeks:
        for t in trades:
            ManpowerPlan.objects.create(job=job, trade=t, week=w, planned=per.quantize(Decimal('0.1')))
    return len(weeks), (hours / hpw / len(weeks)).quantize(Decimal('0.1'))


def actual_heads(job, week, trade):
    """people of the trade on the job's approved site sheets in the week (distinct), and assigned to its crews"""
    tr = {m.employee_id: (m.trade or 'General') for m in CrewMember.objects.filter(crew__job=job)}
    present = {ln.employee_id for ln in SiteSheetLine.objects.filter(sheet__job=job, sheet__status='approved', sheet__date__gte=week,
                                                                     sheet__date__lte=week + timedelta(days=6)).exclude(employee=None)
               if tr.get(ln.employee_id, 'General') == trade}
    assigned = sum(1 for e, t in tr.items() if t == trade)
    return len(present), assigned


def a_plan(o, request, f):
    n, heads = run(lambda: plan_from_budget(o))
    return {'message': f'Manpower plan: {n} week(s), about {heads} people a week.'}


R(Reg('manpower', ManpowerPlan, 'Manpower plan line', 'Manpower plan', 'Labour', cols=('job', 'week', 'trade', 'planned'), form=('job', 'trade', 'week', 'planned'),
      manage=MGR, view=ALL, create=MGR, search=('trade', 'job__number'), filters=('job', 'trade'), title='trade', subtitle='week', deletable=True, files=False,
      help='The headcount a job plans by trade and week (from its labour budget, or typed) against the people assigned to its crews and present on its site sheets.'))


# ====================================================================== Property service-charge works
def sc_budget_of(job):
    SB = S._M('ZeoProperty.ServiceChargeBudget')
    return SB.objects.filter(pk=job.service_charge_budget_id).first() if (SB is not None and job.service_charge_budget_id) else None


@transaction.atomic
def post_service_charge(job, user=None):
    """the job's cost (not posted before) added to the actual of its line in the building's service-charge budget"""
    b = sc_budget_of(job)
    must(b is not None, 'Choose the service-charge budget of the building.', 'service_charge_budget_id')
    must(job.service_charge_line, 'Choose the budget line (category).', 'service_charge_line')
    cost = dec(S.figures(job)['cost'])
    done = dec(job.service_charge_posted)
    amt = r2(cost - done)
    must(amt != 0, 'Nothing new to post.')
    lines = list(b.lines or [])
    hit = False
    for ln in lines:
        if str(ln.get('category', '')).strip().lower() == job.service_charge_line.strip().lower():
            ln['actual'] = float(dec(ln.get('actual')) + amt)
            ln.setdefault('jobs', [])
            if job.number not in ln['jobs']:
                ln['jobs'].append(job.number)
            hit = True
    must(hit, f'The budget has no line "{job.service_charge_line}".', 'service_charge_line')
    type(b).objects.filter(pk=b.pk).update(lines=lines, actual_total=sum((dec(x.get('actual')) for x in lines), D0))
    JobProfile.objects.filter(pk=job.pk).update(service_charge_posted=done + amt)
    app.event('job', job.pk, f'{amt:,.2f} posted to the service-charge budget {b.number} ({job.service_charge_line})', user)
    return amt, b


def a_sc(o, request, f):
    amt, b = run(lambda: post_service_charge(o, request.user))
    return {'message': f'{money(amt)} added to "{o.service_charge_line}" of {b.number}.'}


try:
    from ZeoProperty.models import ServiceChargeBudget as _SB
    app.provide('jobcosting.sc_budgets', lambda: _SB.objects.select_related('building'), lambda x: f'{x.number} {x.building} {x.year}', ('number',))
except Exception:   # noqa: BLE001
    pass


# ====================================================================== job page, menu links, reports
app.regs['job'].form = tuple(app.regs['job'].form) + ('service_charge_budget_id', 'service_charge_line')
app.regs['job'].links = dict(app.regs['job'].links or {}, service_charge_budget_id='jobcosting.sc_budgets')
app.regs['job'].children = tuple(app.regs['job'].children) + (('Retainers', 'retainer', 'job'), ('Pass-through charges', 'passthrough', 'job'),
                                                                ('Deployment', 'deployment', 'job'), ('Accruals', 'accrual', 'job'), ('Bookings', 'booking', 'job'),
                                                                ('Funding', 'funding', 'job'), ('Manpower plan', 'manpower', 'job'))
app.regs['job'].actions += [
    Act('passthrough', 'Bill pass-through charges', a_job_pt, lambda o, r: o.pass_throughs.filter(status='to_bill').exists() and app.any(r, *ACC),
        shown=lambda r: on('pass_through'), confirm='One tax invoice for every pass-through charge still to bill.'),
    Act('plan', 'Manpower plan from the budget', a_plan, lambda o, r: app.any(r, *MGR), shown=lambda r: on('manpower_plan')),
    Act('service_charge', 'Post to the service-charge budget', a_sc, lambda o, r: bool(o.service_charge_budget_id) and app.any(r, *ACC),
        shown=lambda r: on('service_charge_works')),
]


def job_extra_p5(o, request):
    out = {'tables': [], 'warnings': []}
    if on('funding') and o.funding.exists():
        x = funding(o)
        out['tables'].append(tbl('Funding', [('committed', 'Committed', 'number'), ('drawn', 'Drawn', 'number'), ('available', 'Still to draw', 'number'),
                                             ('eac', 'Cost at completion', 'number'), ('gap', 'Not funded', 'number')], [x]))
        if x['gap'] > 0:
            out['warnings'].append(f'Funding gap {money(x["gap"])}: the cost at completion is more than the funding committed.')
    if on('manpower_plan') and o.manpower.exists():
        w = monday(today())
        rows = []
        for t in sorted(set(o.manpower.values_list('trade', flat=True))):
            p = o.manpower.filter(trade=t, week=w).first()
            pres, ass = actual_heads(o, w, t)
            rows.append({'trade': t, 'planned': dec(p.planned) if p else D0, 'assigned': ass, 'present': pres})
        out['tables'].append(tbl('Manpower this week', [('trade', 'Trade', 'text'), ('planned', 'Planned', 'number'), ('assigned', 'Assigned to crews', 'number'),
                                                        ('present', 'On site sheets', 'number')], rows))
    if on('service_charge_works') and o.service_charge_budget_id:
        b = sc_budget_of(o)
        if b is not None:
            ln = next((x for x in (b.lines or []) if str(x.get('category', '')).lower() == (o.service_charge_line or '').lower()), {})
            out['tables'].append(tbl('Service-charge budget', [('budget', f'{b.number} – {o.service_charge_line}', 'number'), ('actual', 'Actual', 'number'),
                                                               ('job', 'This job', 'number'), ('left', 'Left', 'number')],
                                     [{'budget': dec(ln.get('budget')), 'actual': dec(ln.get('actual')), 'job': dec(S.figures(o)['cost']),
                                       'left': dec(ln.get('budget')) - dec(ln.get('actual'))}]))
    if not out['warnings']:
        out.pop('warnings')
    return out


JOB_EXTRA.append(job_extra_p5)


def p5_reports(a, page):
    codes = [a.code(r) for r, _ in a.roles]
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def f(x):
        return float(x or 0)

    def manpower(run_):
        rows = []
        for p in ManpowerPlan.objects.filter(week__gte=monday(run_.date_from), week__lte=run_.date_to).select_related('job'):
            pres, ass = actual_heads(p.job, p.week, p.trade)
            rows.append({'job': p.job.number, 'week': p.week.strftime('%d/%m/%Y'), 'trade': p.trade, 'planned': f(p.planned), 'assigned': ass, 'present': pres,
                         'short': f(max(D0, dec(p.planned) - pres))})
        return ([('job', 'Job', 'text'), ('week', 'Week', 'text'), ('trade', 'Trade', 'text'), ('planned', 'Planned', 'number'), ('assigned', 'Assigned', 'number'),
                 ('present', 'Present', 'number'), ('short', 'Short', 'number')], rows, {'filters': ['job', 'trade']})

    def deployments(run_):
        rows = [{'resource': S._emp(x.employee) if x.employee_id else x.resource, 'kind': x.get_kind_display(), 'job': x.job.number, 'from': x.date_from.strftime('%d/%m/%Y'),
                 'to': x.date_to.strftime('%d/%m/%Y'), 'days': (x.date_to - x.date_from).days + 1, 'daily': f(x.daily_cost),
                 'cost': f(((min(x.date_to, today()) - x.date_from).days + 1) * dec(x.daily_cost)) if x.date_from <= today() else 0}
                for x in Deployment.objects.filter(date_to__gte=run_.date_from, date_from__lte=run_.date_to).select_related('job', 'employee')]
        return ([('resource', 'Resource', 'text'), ('kind', 'Kind', 'text'), ('job', 'Job', 'text'), ('from', 'From', 'text'), ('to', 'To', 'text'), ('days', 'Days', 'number'),
                 ('daily', 'Daily cost', 'number'), ('cost', 'Cost so far', 'number')], rows, {'no_totals': ('daily', 'days')})

    def fund(run_):
        rows = []
        for j in JobProfile.objects.exclude(status='closed').filter(funding__isnull=False).distinct():
            x = funding(j)
            rows.append({'job': f'{j.number} {j.title}', **{k: f(v) for k, v in x.items()}})
        return ([('job', 'Job', 'text'), ('committed', 'Committed', 'number'), ('drawn', 'Drawn', 'number'), ('available', 'Still to draw', 'number'),
                 ('eac', 'Cost at completion', 'number'), ('gap', 'Not funded', 'number')], rows)

    def agency(run_):
        rows = [{'number': x.number, 'supplier': str(x.partner), 'month': x.month.strftime('%m/%Y'), 'billed_h': f(x.hours_billed), 'sheet_h': f(x.hours_on_sheets),
                 'amount': f(x.amount), 'cost': f(x.cost_on_sheets), 'diff': f(x.difference), 'status': x.get_status_display()}
                for x in AgencyInvoice.objects.select_related('partner')]
        return ([('number', 'Invoice', 'text'), ('supplier', 'Manpower supplier', 'text'), ('month', 'Month', 'text'), ('billed_h', 'Hours billed', 'number'),
                 ('sheet_h', 'Hours on sheets', 'number'), ('amount', 'Amount', 'number'), ('cost', 'Cost on sheets', 'number'), ('diff', 'Difference', 'number'),
                 ('status', 'Status', 'text')], rows)

    return {'jc-manpower': ('Manpower plan against actual', 'Job Costing', 'Planned headcount by trade and week against the people assigned and present.',
                            manpower, 'month', codes),
            'jc-deployment': ('Resource deployment', 'Job Costing', 'People and equipment on the jobs with their days and cost so far.', deployments, 'month', codes),
            'jc-funding': ('Job funding', 'Job Costing', 'Funding committed and drawn against the cost at completion; the gap.', fund, None, acc),
            'jc-agency': ('Agency labour matching', 'Job Costing', "Manpower suppliers' invoices against the hours on the site sheets.", agency, None, acc)}


RP.EXTRA.append(p5_reports)

app.settings_fields = tuple(app.settings_fields) + ('agency_tolerance_pct', 'hours_per_week', 'plan_hourly_cost')
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features += [
    _F('retainers', 'Retainers', 'Building blocks', 'A fixed fee billed every month or quarter with the hours it includes and the rate of the hours above.',
       regs=('retainer', 'rtperiod'), in_use=lambda: Retainer.objects.count()),
    _F('pass_through', 'Pass-through charges', 'Building blocks', 'Costs of the job billed on to the customer at cost or with a markup.', regs=('passthrough',),
       in_use=lambda: PassThrough.objects.count()),
    _F('deployment', 'Resource deployment', 'Building blocks', 'People and equipment deployed on jobs for a period at a daily cost; never on two jobs at once.',
       regs=('deployment',), in_use=lambda: Deployment.objects.count()),
    _F('accruals', 'Cost accruals', 'Building blocks', 'Costs of work done but not billed yet: job cost and a journal now, reversed on their date.',
       regs=('accrual',), in_use=lambda: CostAccrual.objects.count()),
    _F('formulas', 'Quantity formulas', 'Building blocks', 'Formula templates (2×(L+W)×H …) that give the quantity of estimate lines.', regs=('formula',),
       in_use=lambda: FormulaTemplate.objects.count()),
    _F('bookings', 'Bookings', 'Building blocks', 'Shared resources booked for jobs without double booking; a used booking is job cost.', regs=('booking',),
       in_use=lambda: Booking.objects.count()),
    _F('funding', 'Funding sources', 'Building blocks', 'Equity, loans, grants and customer payments committed and drawn against the cost at completion.',
       regs=('funding', 'fdraw'), in_use=lambda: FundingSource.objects.count()),
    _F('agency_labour', 'Agency labour', 'Labour', "Agency workers on the site sheets; the manpower supplier's invoice matched to their hours before the bill.",
       regs=('agency',), needs=('site_sheets',), settings=('agency_tolerance_pct',), in_use=lambda: AgencyInvoice.objects.count()),
    _F('manpower_plan', 'Manpower plan', 'Labour', 'Headcount by trade and week from the labour budget, against the people assigned and present.',
       regs=('manpower',), needs=('site_sheets',), settings=('hours_per_week', 'plan_hourly_cost'), in_use=lambda: ManpowerPlan.objects.count()),
    _F('service_charge_works', 'Service-charge works', 'Property', "Building-wide works as jobs reported against the building's service-charge budget.",
       fields={'job': ('service_charge_budget_id', 'service_charge_line')}, needs=('property_links',),
       in_use=lambda: JobProfile.objects.exclude(service_charge_budget_id=None).count()),
]
