"""
v1.18.0 – payroll controls, leave-encashment approval steps and the final settlement.
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import calendar
import logging
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.db import transaction
from django.utils import timezone

from Translations.i18n import tr

log = logging.getLogger(__name__)
M = apps.get_model
ZERO = Decimal('0.00')
WAGE_CATEGORIES = ('basic', 'hra', 'housing_allowance', 'transport_allowance', 'food_allowance', 'telephone_allowance', 'medical_allowance',
                   'education_allowance', 'travel_allowance', 'other_allowance')
NOT_WAGE_CODES = ('ATK', 'PC', 'GTY')


class Refused(Exception):
    def __init__(self, message, status=400, problems=None):
        super().__init__(message)
        self.message, self.status, self.problems = message, status, problems


def q2(x):
    return Decimal(str(x or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def settings():
    return M('PayrollPlus', 'PayrollPlusSettings').get()


def user_name(uid):
    U = M('UserManagement', 'CustomUser')
    u = U.objects.filter(pk=uid).first() if uid else None
    if u is None:
        return ''
    E = M('EmpManagement', 'emp_master')
    e = E.objects.filter(users=u).first()
    return f'{e.emp_first_name} {e.emp_last_name or ""}'.strip() + f' ({u.username})' if e else u.username


# ------------------------------------------------------------------ payroll run controls
def month_end(y, m):
    return date(y, m, calendar.monthrange(y, m)[1])


def run_warnings(run):
    """Checks shown on the payroll run: late payment (WPS), payment before the attendance cut-off, who prepared it."""
    out = []
    s = settings()
    pay = run.payment_date
    if pay:
        due_by = month_end(run.year, run.month) + timedelta(days=s.wps_late_days)
        if pay > due_by:
            out.append({'level': 'error', 'code': 'wps_late',
                        'text': tr('Payment date {0:%d/%m/%Y} is more than {1} days after the end of the salary month – the salary would be late under the Wage '
                                   'Protection System (due by {2:%d/%m/%Y}).', pay, s.wps_late_days, due_by)})
        end = run.attendance_end_date or month_end(run.year, run.month)
        if run.attendance_end_date and pay < run.attendance_end_date:
            out.append({'level': 'warning', 'code': 'pay_before_cutoff',
                        'text': tr('Payment date {0:%d/%m/%Y} is before the attendance cut-off {1:%d/%m/%Y}.', pay, end)})
        if run.attendance_end_date and run.attendance_end_date < month_end(run.year, run.month):
            out.append({'level': 'info', 'code': 'cutoff',
                        'text': tr('Current-month salary with a cut-off: attendance, leave and overtime from {0:%d/%m/%Y} to {1:%d/%m/%Y} are in this run; '
                                   'anything after {1:%d/%m/%Y} is paid or deducted in the next run.', run.attendance_start_date, run.attendance_end_date)})
    else:
        out.append({'level': 'warning', 'code': 'no_payment_date', 'text': tr('No payment date – enter it to check the Wage Protection System deadline.')})
    return out


def control_for(run):
    RC = M('PayrollPlus', 'RunControl')
    return RC.objects.filter(run_id=run.pk).first()


def run_control_row(run):
    c = control_for(run)
    return {'prepared_by': user_name(c.prepared_by_id) if c else '', 'prepared_at': c.prepared_at if c else None,
            'approved_by': user_name(c.approved_by_id) if c else '', 'approved_at': c.approved_at if c else None,
            'paid_by': user_name(c.paid_by_id) if c else '', 'paid_at': c.paid_at if c else None,
            'warnings': run_warnings(run)}


def record_prepared(run, user):
    RC = M('PayrollPlus', 'RunControl')
    RC.objects.get_or_create(run_id=run.pk, defaults={'prepared_by_id': getattr(user, 'pk', None)})


def _payroll_users():
    """The users who could prepare / approve / pay a payroll run in this company (v1.73.4 counting, used by the hint since v1.26.0)."""
    try:
        from django.db import connection
        U = M('UserManagement', 'CustomUser')
        ids = set(U.objects.filter(is_active=True, is_ess=False, tenants__schema_name=connection.schema_name).values_list('pk', flat=True))
        ids |= _payroll_right_ids()   # v1.107.14 (QA): an employee login (ESS) given payroll rights – a finance manager – counts too
        if len(ids) <= 1:
            # v1.73.4: employees with payroll rights (e.g. the payslip approvers of Payroll approval levels, or users who already
            # prepared / approved / paid a run) count too – the hint said "only one user" in a company with three payroll users
            try:
                ids |= set(M('PayrollManagement', 'PayslipCommonWorkflow').objects.filter(approver__is_active=True)
                           .exclude(approver_id=None).values_list('approver_id', flat=True))
            except Exception:   # noqa: BLE001
                pass
            for c in M('PayrollPlus', 'RunControl').objects.values_list('prepared_by_id', 'approved_by_id', 'paid_by_id')[:500]:
                ids |= {x for x in c if x}
        n = len(ids)
    except Exception:
        n = 2
    return n


def company_right_ids(codes, ess=True):
    """v1.107.15 (QA 10/16 retest on 1.107.14) the active logins of THE OPEN COMPANY that are its administrator or hold one of `codes`
    through a group of this company. The rights rows (permissions_usertenantpermissions) and the groups are shared by every company
    of the server: counted without this, every login on the server whose OWN company's "Company administrators" group can run payroll
    counted as a payroll user here – on a server with several companies the three-person rule applied in each of them, and the 14
    demo companies could not release one salary payment ("You approved this payroll run – somebody else must release the payment").
    Scoped as the rest of ZEO: the company's logins (and invited ones), its administrators (admin_q, not the shared flag), and no
    group of another company (groupscope.foreign_ids)."""
    try:
        from django.contrib.auth.models import Group
        from django.db import connection
        from django.db.models import Q
        UTP = M('permissions', 'UserTenantPermissions')
        sch = connection.schema_name
        try:
            from ZeoApps.groupscope import foreign_ids
            fx = foreign_ids()
        except Exception:   # noqa: BLE001
            fx = set()
        try:
            from ZeoCloud.companyadmin import admin_q
            aq = admin_q()
        except Exception:   # noqa: BLE001
            aq = Q(is_superuser=True)
        groups = Group.objects.filter(permissions__codename__in=codes).exclude(pk__in=fx)
        qs = UTP.objects.filter(profile__is_active=True, profile__tenants__schema_name=sch).filter(aq | Q(groups__in=groups))
        if not ess:
            qs = qs.filter(profile__is_ess=False)
        ids = set(qs.values_list('profile_id', flat=True).distinct())
        try:   # invited logins (ZeoCloud CompanyAccess): their administrator flag and groups for this company
            from ZeoCloud.rights import _rows
            U = M('UserManagement', 'CustomUser')
            for (uid, s), (adm, names) in _rows().items():
                if s == sch and (adm or Group.objects.filter(name__in=names, permissions__codename__in=codes).exists()):
                    if U.objects.filter(pk=uid, is_active=True).filter(**({} if ess else {'is_ess': False})).exists():
                        ids.add(uid)
        except Exception:   # noqa: BLE001
            pass
        return ids
    except Exception:   # noqa: BLE001
        return set()


def _payroll_right_ids(ess=True):
    """v1.107.14 (QA): the active users of this company whose permission groups may process or approve a payroll run. The count above
    took only users without an employee login: a finance manager who signs in as an employee and was given the Payroll Manager group
    was not counted, so "the preparer cannot approve" never applied and the administrator approved the run he prepared.
    v1.107.15: of this company only (company_right_ids)."""
    return company_right_ids(('change_payrollrun', 'approve_payrollrun'), ess=ess)


def _settlement_approvers(exclude=None):
    """v1.107.15 (QA): the active users who may approve a final settlement (approve right or administrator), `exclude` left out.
    v1.107.16 of the open company only (company_right_ids) – the rights rows are shared by every company of the server."""
    try:
        ids = company_right_ids(('approve_exitsettlement',))
        return ids - {exclude} if exclude is not None else ids
    except Exception:   # noqa: BLE001
        return {0}   # unknown: as if somebody else may approve (the stricter rule)


def settlement_three():
    """v1.107.14 (manual test on 1.107.13): HR submits, Finance checks, management approves – three different people only when three
    people may do those steps. With two payroll users (HR prepared, the accountant checked) nobody could approve: the settlement stayed
    "Waiting for the approval" for ever. With two, the one who checked may approve; the one who prepared never approves, and the
    approver does not release the payment. v1.107.15: the people of this company only (company_right_ids)."""
    return len(company_right_ids(('validate_exitsettlement', 'approve_exitsettlement'))) > 2


def sod_on():
    """v1.106.7 Segregation of duties applies when somebody else can do the other step. A company with one payroll user could not
    approve or pay its first run at all (the approve button was hidden and the switch is under Advanced payroll, off for a new company)."""
    return bool(settings().segregation) and _payroll_users() > 1


def _sod_hint():
    """v1.26.0 – a new company often has one administrator only: say how to go on instead of a dead end."""
    n = _payroll_users()
    if n <= 1:
        return ' ' + tr('This company has only one user: add a second user with payroll approval rights (Settings → Users), '
                        'or switch off "Segregation of duties" in Payroll → Setup → Payroll controls.')
    return ' ' + tr('Ask another user with payroll approval rights, or switch off "Segregation of duties" in Payroll → Setup → Payroll controls.')


def _sample_loading():
    """v1.106.9 sample data is being added to this company (Settings › sample data): it makes no logins, so the administrator who
    prepares the sample runs also approves them – segregation of duties refused every sample payroll approval."""
    try:
        v = M('ZeoApps', 'CompanyOption').objects.filter(key='sample').values_list('value', flat=True).first()
        return isinstance(v, dict) and v.get('state') == 'running'
    except Exception:   # noqa: BLE001
        return False


def check_run_status_change(run, new_status, user):
    """Segregation of duties: the user who prepared the run may not approve it or mark it paid. Raises Refused."""
    if new_status == 'approved':   # v1.37.0 AI payroll auditor gate (audit required / critical findings open)
        try:
            from ZeoAI.payroll_audit import gate
            state, msg = gate(run)
            if state != 'ok':
                raise Refused(tr(msg), status=409)
        except ImportError:
            pass
    if not sod_on() or user is None or _sample_loading():
        return
    c = control_for(run)
    if c and c.prepared_by_id and c.prepared_by_id == user.pk and new_status in ('approved', 'paid'):
        raise Refused(tr('You prepared this payroll run – somebody else must {0} it (segregation of duties).',
                         tr('approve') if new_status == 'approved' else tr('release the payment of')) + _sod_hint(), status=403)
    if new_status == 'paid' and c and c.approved_by_id and c.approved_by_id == user.pk and three_way():
        raise Refused(tr('You approved this payroll run – somebody else must release the payment (segregation of duties).'), status=403)


def settlement_step_refused(st, action, user):
    """'' when `user` may do `action` (validate / approve / pay) on the final settlement `st`, else the reason – the screen
    (leavers.rights) and the server (act) ask this one rule.
    v1.106.7: a company with one payroll user does every step itself. Three or more people who may check or approve: each step by a
    different person. v1.107.14 (two QA rounds on 1.107.13, joined): with two such people HR submitted, Finance checked and nobody could
    approve – now the one who checked may approve, the one who prepared never approves, and the approver does not release the payment."""
    if user is None or _payroll_users() <= 1:
        return ''
    done_by = {st.submitted_by_id, st.validated_by_id, st.approved_by_id} - {None}
    if action == 'approve' and not settlement_three():
        done_by = {st.submitted_by_id} - {None}
        # v1.107.15 (QA): the checker may approve – but the Payroll Manager group checks and pays and has no approve right, so with an
        # administrator who prepared and a payroll manager who checked nobody could approve ("Waiting for the approval" for ever). When
        # nobody but the preparer may approve, the preparer approves – after somebody else checked it.
        if (user.pk == st.submitted_by_id and st.validated_by_id and st.validated_by_id != user.pk
                and not _settlement_approvers(exclude=user.pk)):
            done_by = set()
    if action in ('validate', 'approve') and user.pk in done_by:
        return tr('Each step must be done by a different person.')
    if action == 'pay' and user.pk == st.approved_by_id:
        return tr('The approver may not release the payment (segregation of duties).')
    return ''


def three_way():
    """v1.106.9 (bulk test gap 14): the approver may not also release the payment only when a third payroll user exists. With two payroll
    users a run could never be paid (preparer, approver and payer had to be three people) – the preparer still neither approves nor pays."""
    # v1.107.14 (QA): employee logins with payroll rights count too (see _payroll_right_ids)
    # v1.107.15 (QA 10/16 retest): the payroll users of this company – it counted every login of the server (company_right_ids)
    return len(_payroll_right_ids()) > 2


def record_status_change(run, new_status, user, payment_ref=''):
    RC = M('PayrollPlus', 'RunControl')
    c, _ = RC.objects.get_or_create(run_id=run.pk)
    now = timezone.now()
    if new_status == 'approved':
        c.approved_by_id, c.approved_at = user.pk, now
    elif new_status == 'paid':
        c.paid_by_id, c.paid_at = user.pk, now
        if payment_ref:
            c.payment_ref = payment_ref[:60]
    elif new_status == 'processed':
        c.approved_by_id, c.approved_at = None, None
    c.save()


def check_payslip_approver(payslip, user):
    """The preparer of the run may not approve its payslips."""
    if not sod_on() or user is None:
        return
    c = control_for(payslip.payroll_run) if payslip and payslip.payroll_run_id else None
    if c and c.prepared_by_id and c.prepared_by_id == user.pk:
        # v1.67.5 (bugs) P2: correct behaviour (the approver is the user recorded as the preparer of the run), but the
        # message now says who prepared which run and when, and how to go on (another approver, or the setting)
        run = payslip.payroll_run
        when = timezone.localtime(c.prepared_at).strftime('%d/%m/%Y') if c.prepared_at else ''
        raise Refused(tr('You ({0}) prepared the payroll run "{1}" on {2}, so you cannot approve its payslips (segregation of duties).',
                         user_name(c.prepared_by_id), run.name or f'{run.month:02d}/{run.year}', when) + _sod_hint(), status=403)


# ------------------------------------------------------------------ leave encashment steps
STEP_ORDER = ('hr', 'finance', 'management')


def encashment_steps(e_id):
    S = M('PayrollPlus', 'EncashmentStep')
    return {s.step: s for s in S.objects.filter(encashment_id=e_id)}


def encashment_steps_row(e_id):
    st = encashment_steps(e_id)
    chain = settings().encashment_chain
    out = []
    for k, label in M('PayrollPlus', 'EncashmentStep').STEPS:
        s = st.get(k)
        out.append({'step': k, 'label': label, 'done': bool(s), 'by': s.user_name if s else '', 'at': s.at if s else None, 'note': s.note if s else ''})
    nxt = next((k for k in STEP_ORDER if k not in st), None)
    return {'chain': chain, 'steps': out, 'next': nxt if chain else None}


def can_step(codes, admin, step):
    if admin:
        return True
    if step == 'hr':
        return bool({'change_leaveencashment', 'add_leaveencashment'} & codes)
    if step == 'finance':
        return 'finance_check_leaveencashment' in codes
    return 'approve_leaveencashment_final' in codes


def do_step(e, step, user, codes, admin, note=''):
    """Record HR / Finance step; the management step is the final approval (done by LeavePolicy's approve)."""
    S = M('PayrollPlus', 'EncashmentStep')
    st = encashment_steps(e.pk)
    if e.status not in ('draft', 'pending'):
        raise Refused(tr('This encashment is already {0}.', e.get_status_display().lower()))
    want = next((k for k in STEP_ORDER if k not in st), None)
    if step != want:
        raise Refused(tr('Next step: {0}.', dict(S.STEPS).get(want, want)))
    if not can_step(codes, admin, step):
        raise Refused(tr('You may not do this step.'), status=403)
    if any(s.user_id == user.pk for s in st.values()):
        raise Refused(tr('Each step must be done by a different person.'), status=403)
    S.objects.create(encashment_id=e.pk, step=step, user_id=user.pk, user_name=user_name(user.pk)[:150], note=(note or '')[:255])


def check_final_encashment(e, user, codes, admin):
    """Before LeavePolicy approves an encashment: with the chain on, HR and Finance must have done their steps and the approver
    holds the management right and is a third person."""
    if not settings().encashment_chain:
        return
    st = encashment_steps(e.pk)
    missing = [dict(M('PayrollPlus', 'EncashmentStep').STEPS)[k] for k in ('hr', 'finance') if k not in st]
    if missing:
        raise Refused(tr('Not yet: {0}.', ', '.join(missing)))
    if not can_step(codes, admin, 'management'):
        raise Refused(tr('Only management can give the final approval of a leave encashment.'), status=403)
    if any(s.user_id == user.pk for s in st.values()):
        raise Refused(tr('Each step must be done by a different person.'), status=403)


def record_final_encashment(e, user, note=''):
    S = M('PayrollPlus', 'EncashmentStep')
    if settings().encashment_chain:
        S.objects.get_or_create(encashment_id=e.pk, step='management', defaults={'user_id': user.pk, 'user_name': user_name(user.pk)[:150],
                                                                                  'note': (note or '')[:255]})


# ------------------------------------------------------------------ final settlement
def wage_component(c):
    """v1.67.19: a component that is part of the monthly wage – a fixed allowance, or a recurring allowance worked out by a
    formula (e.g. 'Education allowance = basic × 10 %') and paid on every payslip. Before, formula allowances were left out of
    the final salary, notice pay and leave salary on gross although the monthly payslip pays them."""
    if c.component_type != 'addition' or (c.code or '') in NOT_WAGE_CODES or c.payroll_category not in WAGE_CATEGORIES:
        return False
    if c.component_value_type == 'fixed':
        return True
    return bool((c.formula or '').strip()) and bool(c.show_in_payslip)


def _wage(emp):
    ESS = M('PayrollManagement', 'EmployeeSalaryStructure')
    basic, wage = ZERO, ZERO
    parts = []
    for r in ESS.objects.filter(employee=emp, is_active=True).select_related('component'):
        c = r.component
        if not wage_component(c):
            continue
        amt = q2(r.amount)
        if c.payroll_category == 'basic':
            basic += amt
        wage += amt
        parts.append(f'{c.name} {amt:,.2f}')
    return basic, wage, parts


def _last_paid_to(emp):
    """(salary paid to, inputs paid to) from the payroll runs of the employee. A run pays the fixed salary of its whole month;
    with a cut-off the attendance / leave / overtime inputs are taken only to the run's attendance end (the rest goes to the next run)."""
    PS = M('PayrollManagement', 'Payslip')
    sal, inp = None, None
    for ps in PS.objects.filter(employee=emp).exclude(payroll_run__status='pending').select_related('payroll_run'):
        r = ps.payroll_run
        me = month_end(r.year, r.month)
        end = r.attendance_end_date or me
        sal = me if sal is None or me > sal else sal
        inp = end if inp is None or end > inp else inp
    return sal, inp


def _paid_after_lwd(emp, lwd):
    """v1.107.15 the payslips that pay salary for days after the last working day: [(run, payslip, days, amount)].
    A run processed before the exit was approved pays its whole month – the settlement said "payroll paid the salary to 31/01"
    and the days after the last working day were neither stopped nor recovered."""
    PS = M('PayrollManagement', 'Payslip')
    out = []
    for ps in PS.objects.filter(employee=emp).exclude(payroll_run__status='pending').select_related('payroll_run'):
        r = ps.payroll_run
        if month_end(r.year, r.month) <= lwd:
            continue
        m0 = date(r.year, r.month, 1)
        due = Decimal('0') if m0 > lwd else Decimal((lwd - m0).days + 1) - _unpaid_between(emp, m0, lwd)
        worked = Decimal(str(ps.days_worked or 0))
        extra = worked - max(due, Decimal('0'))
        if extra > 0 and ps.total_working_days:
            out.append((r, ps, extra, Decimal(str(ps.gross_salary or 0)) * extra / Decimal(str(ps.total_working_days))))
    return out


def _unpaid_between(emp, a, b):
    """Unpaid days between a and b: unpaid leave (attendance calendar) + days absent without leave."""
    if not a or not b or b < a:
        return Decimal('0')
    AC = M('calendars', 'AttendanceCalendar')
    from django.db.models import Sum
    v = Decimal(str(AC.objects.filter(employee=emp, date__range=(a, b)).aggregate(t=Sum('unpaid_fraction'))['t'] or 0))
    try:
        M('AttendancePlus', 'AttendanceDay')
        # v1.62.2 (item 52): an absent day is in the attendance calendar too (Absent, unpaid 1 – the nightly job writes it), so
        # it was counted twice (83 days instead of 41). Only absent days the calendar does not have yet are added.
        in_cal = set(AC.objects.filter(employee=emp, date__range=(a, b)).values_list('date', flat=True))
        from AttendancePlus.engine import tracked_absent_days   # v1.107.2: not when the company keeps no attendance
        v += tracked_absent_days(emp.pk, a, b, exclude_dates=in_cal)
    except (LookupError, ImportError):
        pass
    return v


def _salary_for(wage, a, b):
    """Fixed salary from a to b on the 30-day basis: a full calendar month is one month's wage, a part month wage ÷ 30 × days."""
    total, days, d = Decimal('0'), 0, a
    while d <= b:
        me = month_end(d.year, d.month)
        stop = min(me, b)
        n = (stop - d).days + 1
        if d.day == 1 and stop == me:
            total += wage
            days += 30
        else:
            n = min(n, 30)
            total += wage / 30 * n
            days += n
        d = stop + timedelta(days=1)
    return total, days


def _annual_type(emp=None):
    """The annual leave type of the employee. v1.62.4 (item 65): the copy of the employee's branch (same code / name, the one the
    policy and the requests use) – before, the first 'annual' type of the company (head office) was read for everybody: GD-0048
    (Dubai branch) was paid 10 days from the head-office type instead of the 30 days of the branch's Annual Leave."""
    LT = M('calendars', 'leave_type')
    base = LT.objects.filter(leave_category__in=__import__('LeavePolicy.categories', fromlist=['x']).keys_like('annual')).order_by('id').first()
    if base is None or emp is None:
        return base
    try:
        from LeavePolicy import engine
        tw = engine.twin_type(base.pk, getattr(emp, 'emp_branch_id_id', None))
    except Exception:
        tw = None
    return (LT.objects.filter(pk=tw).first() if tw else None) or base



# ------------------------------------------------------------------ v1.62.0 EOS – items of the leaver's statement
def person(uid):
    """Name of a login without the user name (the statement says "added by Layla Farouk")."""
    U = M('UserManagement', 'CustomUser')
    u = U.objects.filter(pk=uid).first() if uid else None
    if u is None:
        return ''
    e = M('EmpManagement', 'emp_master').objects.filter(users=u).first()
    return f'{e.emp_first_name} {e.emp_last_name or ""}'.strip() if e else (u.get_full_name() if hasattr(u, 'get_full_name') and u.get_full_name() else u.username)


def _add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:   # 29 February
        return d.replace(year=d.year + n, day=28)


def _gratuity_rows_on(on=None):
    """v1.67.12 (effective, item 64): the active gratuity bands in force on `on` (the last working day)."""
    try:
        from .effective import gratuity_rows
        return gratuity_rows(on)
    except ImportError:
        return list(M('OrganisationManager', 'GratuityTable').objects.filter(is_active=True).order_by('minimum_value'))


def _gratuity_steps(eos, res, basic, daily_mode=None):
    """(basis, [steps]) – years × days × basic ÷ 30 per slab of the gratuity table (or the UAE law), and the cap.
    v1.62.11 (EOS settings): daily_mode 'basic_365' – the daily wage is basic × 12 ÷ 365."""
    if daily_mode == 'basic_365':
        return _gratuity_steps_365(eos, res, basic)
    try:
        years = Decimal(str(eos.years_of_service or 0))
        days_total = Decimal(str(eos.gratuity_days or 0))
        daily = basic / 30
        GT = M('OrganisationManager', 'GratuityTable')
        _rows = _gratuity_rows_on(getattr(res, 'last_working_date', None))   # v1.67.12 (effective): the table of the last working day
        try:   # v1.67.24 (pending C8): a "0–1 year: 0 days" band is the minimum service (Art. 51), read as the calculation reads it
            from EmpManagement.utils import normalize_gratuity_rules
            _ok, _rows = normalize_gratuity_rules(_rows, years)
        except Exception:   # noqa: BLE001
            pass
        rules = [(Decimal(str(r.minimum_value)), Decimal(str(r.maximum_value)) if r.maximum_value else None,
                  Decimal(str(r.termination_days if res.termination_type in ('termination', 'retirement', 'death_or_disablement') else r.resignation_days)))
                 for r in _rows]
        if not rules:
            rules = [(Decimal(0), Decimal(5), Decimal(21)), (Decimal(5), None, Decimal(30))]
        steps, got = [], Decimal(0)
        steps.append(tr('Eligible service {0} years (unpaid days taken off)', q2(years)))
        for lo, hi, per in rules:
            if years <= lo or not per:
                continue
            yrs = (min(years, hi) if hi else years) - lo
            if yrs <= 0:
                continue
            got += yrs * per
            steps.append(tr('{0} years × {1} days = {2} days', q2(yrs), f'{per:g}', q2(yrs * per)))
        if abs(got - days_total) > Decimal('0.05'):   # another rule set (country pack) – show its total only
            steps = steps[:1]
        capped = days_total * daily > Decimal(str(eos.gratuity_amount or 0)) + Decimal('1')
        steps.append(tr('{0} days × basic {1:,.2f} ÷ 30 = {2:,.2f}', q2(days_total), basic, q2(days_total * daily) if capped else q2(eos.gratuity_amount)))
        cap = basic * 24
        if capped:
            steps.append(tr('Capped at 2 years’ pay: {0:,.2f}', q2(eos.gratuity_amount)))
        else:
            steps.append(tr('Cap 2 years’ basic {0:,.2f} – not reached', q2(cap)))
        basis = tr('{0} years × days × basic {1:,.2f} ÷ 30 (UAE Labour Law Art. 51)', q2(years), basic)
        return basis, steps
    except Exception:
        log.debug('gratuity steps', exc_info=True)
        return '', None


def _gratuity_steps_365(eos, res, basic):
    """v1.62.11 (EOS settings): the gratuity steps when the daily wage is basic × 12 ÷ 365 (the company's setting)."""
    try:
        years = Decimal(str(eos.years_of_service or 0))
        days_total = Decimal(str(eos.gratuity_days or 0))
        daily = basic * 12 / 365
        steps = [tr('Eligible service {0} years (unpaid days taken off)', q2(years)), tr('{0} gratuity days', q2(days_total))]
        capped = days_total * daily > Decimal(str(eos.gratuity_amount or 0)) + Decimal('1')
        steps.append(tr('{0} days × basic {1:,.2f} × 12 ÷ 365 ({2} a day) = {3:,.2f}', q2(days_total), basic, f'{daily:.4f}',
                        q2(days_total * daily) if capped else q2(eos.gratuity_amount)))
        steps.append(tr('Capped at 2 years’ pay: {0:,.2f}', q2(eos.gratuity_amount)) if capped else tr('Cap 2 years’ basic {0:,.2f} – not reached', q2(basic * 24)))
        return tr('{0} years × days × basic {1:,.2f} × 12 ÷ 365 (UAE Labour Law Art. 51)', q2(years), basic), steps
    except Exception:
        log.debug('gratuity steps', exc_info=True)
        return '', None


NAT_COUNTRY = {'FILIPINO': 'Philippines', 'EMIRATI': 'United Arab Emirates', 'BRITISH': 'United Kingdom', 'DUTCH': 'Netherlands', 'SWISS': 'Switzerland',
               'FRENCH': 'France', 'GREEK': 'Greece', 'THAI': 'Thailand', 'CHINESE': 'China', 'SUDANESE': 'Sudan', 'SENEGALESE': 'Senegal'}


def _home_countries(emp):
    """Country of the employee for the air ticket policy: the country on the employee, else the one of the nationality."""
    ids = set()
    if emp.emp_country_id_id:
        ids.add(emp.emp_country_id_id)
    nat = str(getattr(getattr(emp, 'emp_nationality', None), 'N_name', '') or '').strip().upper()
    if nat:
        C = M('Core', 'cntry_mstr')
        name = NAT_COUNTRY.get(nat)
        qs = C.objects.filter(country_name__iexact=name) if name else C.objects.filter(country_name__istartswith=nat[:4])
        ids.update(qs.values_list('id', flat=True)[:3])
    return ids


def ticket_policy(emp, on=None):
    """The active air ticket policy of the employee (country, then department / designation / category / branch if the policy limits them).
    v1.67.12 (effective, item 64): as in force on `on` (default: the rule day) – amount, frequency, class, kind."""
    p = _ticket_policy(emp)
    if p is None:
        return None
    try:
        from .effective import as_of
        return as_of('air_ticket_policy', p, on)
    except ImportError:
        return p


def _ticket_policy(emp):
    P = M('PayrollManagement', 'AirTicketPolicy')
    best = None
    try:   # v1.66.0 (item 123): "most specific wins" / "refuse" – the policy that wins for the employee (default 'first': as below)
        from . import air_policy as _AP
        if _AP.settings()['overlap'] != 'first':
            return _AP.policy_for(emp)
    except ImportError:
        pass
    for p in P.objects.filter(is_active=True, country_id__in=_home_countries(emp)).prefetch_related('rules').order_by('id'):
        ok = True
        for rel, val in (('eligible_departments', emp.emp_dept_id_id), ('eligible_designations', emp.emp_desgntn_id_id),
                         ('eligible_categories', emp.emp_ctgry_id_id), ('branch', emp.emp_branch_id_id)):
            ids = set(getattr(p, rel).values_list('id', flat=True))
            if ids and val not in ids:
                ok = False
                break
        if ok:
            best = p
            break
    return best


def _air_tickets(emp, lwd, res, add, info):
    """1. approved allocations not used yet (remaining amount, no approved / processed ticket request, not expired);
    2. the ticket earned on exit by the policy: one ticket every N years of service – when the last completed cycle has no allocation it is
       due now (the open allocation of that cycle is paid in 1., never both)."""
    A = M('PayrollManagement', 'AirTicketAllocation')
    R = M('PayrollManagement', 'AirTicketRequest')
    allocs = list(A.objects.filter(employee=emp, is_active=True).exclude(status='REJECTED').select_related('policy').order_by('allocated_date', 'id'))
    # v1.62.3 (item 106): one open entitlement per policy is paid, not every unused allocation (two allocations of one cycle were
    # both paid – 4,400 for one ticket of 2,200). Per policy: the allocations after the last one used (ticket / cash taken or
    # nothing left) are the open cycle – the newest of them is paid; an older unused one belongs to an earlier cycle (the policy
    # has no carry-forward) and is shown, not paid. When the ticket earned on exit (2. below) is due, it is that cycle's
    # entitlement and no older allocation of the policy is paid on top.
    from . import air_policy as _AP   # v1.66.0 (items 120, 121, 261)
    open_by_policy = {}
    for a in allocs:
        used = R.objects.filter(allocation=a, status__in=('APPROVED', 'PROCESSED')).exists()
        if used and _AP.is_partial(a.policy_id):   # v1.66.0 (item 120): partial use – what the family did not use is still owed
            used = _AP.partial_taken(a)
        left = Decimal(str(a.remaining_amount if a.remaining_amount is not None else a.amount or 0))
        if used or left <= 0:
            open_by_policy[a.policy_id] = []   # a later cycle starts after a used allocation
            continue
        if a.status != 'APPROVED':
            continue
        if a.expiry_date and a.expiry_date < lwd:
            continue
        open_by_policy.setdefault(a.policy_id, []).append((a, left))
    due_policy = [None]

    def _pay_open():
        first = True
        for pid, lst in open_by_policy.items():
            pr = _AP.policy_rules(pid)
            # decision 261: "carry forward at exit" pays every unused earlier cycle, not only the latest (default: the latest)
            pay = [] if pid == due_policy[0] and not pr['exit_carry_forward'] else (lst if pr['exit_carry_forward'] else lst[-1:])
            for a, left in lst:
                basis = tr('{0}, allocated {1:%d/%m/%Y}', a.policy.name if a.policy_id else tr('allocation'), a.allocated_date)
                if (a, left) in pay and a.policy.allowance_type == 'TICKET' and not pr['ticket_only_cash_at_exit']:   # decision 261
                    info(f'ticket_only_{a.pk}', tr('Air ticket allocation not paid – the ticket-only policy is not paid in cash at exit'), basis, 'ticket')
                elif (a, left) in pay:
                    add('air_ticket' if first else f'air_ticket_{a.pk}', tr('Air ticket allowance – approved allocation not used'), 'earning',
                        left, basis + (tr(' – earlier cycle carried forward') if pr['exit_carry_forward'] and (a, left) != lst[-1] else ''), 'ticket')
                    first = False
                else:
                    info(f'ticket_skip_{a.pk}', tr('Air ticket allocation not paid – one open entitlement of the policy is paid'), basis, 'ticket')
    buf = []   # the lines of 2. come after the open allocations, as before
    _air_ticket_due(emp, lwd, allocs, lambda *a, **k: buf.append((add, a, k)), lambda *a, **k: buf.append((info, a, k)), due_policy)
    _pay_open()
    for f, a, k in buf:
        f(*a, **k)
    _v1660_accrued_at_exit(emp, lwd, add, info)   # v1.66.0 (item 121)


def _v1660_accrued_at_exit(emp, lwd, add, info):
    """v1.66.0 (item 121): a policy with monthly accrual – the value accrued in the running cycle up to the last working day (pro-rata,
    unpaid days left out) is paid at exit; a ticket-only policy that is not paid in cash at exit (decision 261) shows it only."""
    from . import air_policy as _AP
    p = ticket_policy(emp, lwd)   # v1.67.12 (effective)
    if p is None or not emp.emp_joined_date or _AP.policy_rules(p.pk)['accrual'] != 'monthly':
        return
    amt, lines = _AP.accrued(emp, p, lwd)
    if amt <= 0:
        return
    label = tr('Air ticket accrued to the last working day (pro-rata)')
    if p.allowance_type == 'TICKET' and not _AP.policy_rules(p.pk)['ticket_only_cash_at_exit']:
        info('ticket_accrued_only', tr('{0} – not paid: the ticket-only policy is not paid in cash at exit', label), tr('{0:,.2f}', amt), 'ticket')
        return
    add('air_ticket_accrued', label, 'earning', amt, tr('{0}: monthly accrual of the ticket value', p.name), 'ticket', lines)


def _air_ticket_due(emp, lwd, allocs, add, info, due_policy):
    """v1.62.3 (item 106): part 2 of _air_tickets (unchanged) – the ticket earned on exit; notes the policy when it is paid."""
    p = ticket_policy(emp, lwd)   # v1.67.12 (effective): the policy as in force on the last working day
    if p is None or not emp.emp_joined_date:
        return
    freq = int(p.frequency_years or 1) or 1
    need = min([r.required_service_years for r in p.rules.all()] or [freq])
    from EmpManagement.utils import service_years
    yrs = service_years(emp.emp_joined_date, lwd)
    cycles = int(yrs // freq)
    nxt = _add_years(emp.emp_joined_date, (cycles + 1) * freq)
    if cycles < 1 or yrs < need:
        info('ticket_next', tr('Air ticket not earned yet'), tr('{0}: one ticket every {1} years – the first is due on {2:%d/%m/%Y}', p.name, freq,
                                                                  _add_years(emp.emp_joined_date, max(freq, need))), 'ticket')
        return
    start, end = _add_years(emp.emp_joined_date, (cycles - 1) * freq), _add_years(emp.emp_joined_date, cycles * freq)
    covered = [a for a in allocs if a.policy_id == p.pk and a.allocated_date and a.allocated_date >= start]
    if covered:
        info('ticket_cycle', tr('Air ticket of the cycle to {0:%d/%m/%Y} already allocated', end),
             tr('{0}: allocation of {1:%d/%m/%Y} – not paid again', p.name, covered[-1].allocated_date), 'ticket')
        return
    cash = p.allowance_type in ('CASH', 'BOTH') or any(r.rule_type == 'ENCASHMENT' for r in p.rules.all())
    try:   # v1.66.0 (decision 261): a ticket-only policy that is not paid in cash at exit – shown, not paid
        from . import air_policy as _AP
        if not cash and not _AP.policy_rules(p.pk)['ticket_only_cash_at_exit']:
            info('ticket_only_due', tr('Air ticket earned on exit not paid – the ticket-only policy is not paid in cash at exit'),
                 tr('{0}: one ticket every {1} years; the ticket earned on {2:%d/%m/%Y} was not given', p.name, freq, end), 'ticket')
            return
    except ImportError:
        pass
    due_policy[0] = p.pk   # v1.62.3 (item 106)
    add('air_ticket_due', tr('Air ticket earned on exit ({0} – {1})', start.year, end.year), 'earning', p.amount,
        tr('{0}: one ticket every {1} years; the ticket earned on {2:%d/%m/%Y} was not given{3}', p.name, freq, end,
           '' if cash else tr(' (ticket policy – paid in cash at exit)')), 'ticket',
        [tr('Service {0} years ÷ {1} = {2} completed cycles', q2(yrs), freq, cycles), tr('Cycle {0:%d/%m/%Y} – {1:%d/%m/%Y}: no allocation', start, end),
         tr('Policy amount {0:,.2f}', q2(p.amount))])


def asset_items(emp_id, st=None, since=None):
    """Every company asset the employee holds or returned at exit: HR assets (allocations), shared-asset custody, Asset Management
    cards held by the employee – with returned / not returned and HR's decision in the settlement."""
    out, seen = [], set()
    dec = (st.asset_decisions if st is not None else {}) or {}
    AL = M('OrganisationManager', 'AssetAllocation')
    try:
        Prof = M('AssetPlus', 'AssetProfile')
    except LookupError:
        Prof = None
    qs = AL.objects.filter(employee_id=emp_id).select_related('asset', 'asset__asset_type').order_by('assigned_date', 'id')
    for a in qs:
        if a.returned_date and since and a.returned_date < since:
            continue
        key = f'om_{a.asset_id}'
        if not a.returned_date:
            seen.add(a.asset_id)
        code = ''
        if Prof is not None:
            p = Prof.objects.filter(asset_id=a.asset_id).first()
            code = getattr(p, 'asset_code', '') or ''
        lost = False
        if Prof is not None and a.returned_date:
            lost = Prof.objects.filter(asset_id=a.asset_id, extra_status='lost').exists()
        d = dec.get(key) or {}
        out.append({'key': key, 'asset_id': a.asset_id, 'allocation_id': a.pk, 'name': a.asset.name, 'code': code or (a.asset.serial_number or ''),
                    'serial': a.asset.serial_number or '', 'type': str(a.asset.asset_type) if getattr(a.asset, 'asset_type_id', None) else '',
                    'since': a.assigned_date, 'returned_on': a.returned_date, 'condition': a.get_return_condition_display() if a.return_condition else '',
                    'state': 'lost' if lost else ('returned' if a.returned_date else 'not_returned'), 'source': 'hr',
                    'decision': d.get('decision', ''), 'amount': d.get('amount') or 0, 'note': d.get('note', ''), 'by': d.get('by', ''), 'at': d.get('at')})
    try:
        SA = M('AssetPlus', 'SharedAllocation')
        for s_ in SA.objects.filter(custodian_employee_id=emp_id, returned_date__isnull=True):
            a = M('OrganisationManager', 'Asset').objects.filter(pk=s_.asset_id).first()
            key = f'om_{s_.asset_id}'
            d = dec.get(key) or {}
            out.append({'key': key, 'asset_id': s_.asset_id, 'name': (a.name if a else '') + ' – ' + tr('custody of a shared asset'), 'code': getattr(a, 'serial_number', '') or '',
                        'since': s_.assigned_date, 'returned_on': None, 'state': 'not_returned', 'source': 'custody', 'decision': d.get('decision', ''),
                        'amount': d.get('amount') or 0, 'note': d.get('note', ''), 'by': d.get('by', ''), 'at': d.get('at')})
    except LookupError:
        pass
    try:   # Asset Management (app kit): cards held by the employee that are not an HR asset already listed
        Card = M('ZeoAssets', 'AssetCard')
        for c in Card.objects.filter(holder_employee_id=emp_id, hr_asset__isnull=True):   # cards of an HR asset follow the HR allocation above
            key = f'zc_{c.pk}'
            d = dec.get(key) or {}
            out.append({'key': key, 'asset_id': None, 'card_id': c.pk, 'name': getattr(c, 'name', '') or str(c), 'code': getattr(c, 'code', '') or getattr(c, 'number', '') or '',
                        'since': None, 'returned_on': None, 'state': 'not_returned', 'source': 'asset_management', 'decision': d.get('decision', ''),
                        'amount': d.get('amount') or 0, 'note': d.get('note', ''), 'by': d.get('by', ''), 'at': d.get('at')})
    except LookupError:
        pass
    return out


def _decided_assets(st, emp, lines, add):
    """Recovery lines HR recorded for assets not returned, and a block line for Asset Management cards still held (no decision)."""
    dec = st.asset_decisions or {}
    names = {}
    try:
        for i in asset_items(emp.pk, st):
            names[i['key']] = i
    except Exception:
        log.debug('asset items', exc_info=True)
    for key, d in dec.items():
        if (d or {}).get('decision') == 'recover' and d.get('amount'):
            it = names.get(key) or {}
            add(f'asset_{key}', tr('Asset not returned – {0}', it.get('name') or d.get('asset') or key), 'deduction', d['amount'],
                (d.get('note') or tr('recovery decided by HR')), 'assets', by=d.get('by', ''))
    open_cards = [i for i in names.values() if i['source'] == 'asset_management' and i['state'] == 'not_returned' and not i['decision']]
    if open_cards and not any(l['kind'] == 'block' for l in lines):
        lines.append({'key': 'clearance', 'label': tr('Asset clearance not complete – {0}', '; '.join(i['name'] for i in open_cards[:3])), 'kind': 'block',
                      'amount': 0, 'basis': '', 'section': 'assets'})

def _overtime_due(emp, a, b, add, info):
    """v1.62.2 (item 56): overtime after the last payroll in the final settlement, worked out as payroll does it – the variables of
    get_formula_variables (approved / HR-entered OT hours, OT policy rates, rate-weighted hours) for the days a–b and the formula of
    the employee's overtime component(s) (evaluate_formula). Before, the settlement used its own fixed formula (basic ÷ 30 ÷ 8 ×
    1.25 / 1.5, approved OT only), which differed from the payslip. Without an overtime component payroll pays no overtime – the
    hours are shown for HR to decide."""
    if not a or not b or b < a:
        return
    OT = M('calendars', 'EmployeeOvertime')
    from django.db.models import Q as _Q
    rows = OT.objects.filter(_Q(approved=True) | _Q(source='MANUAL'), employee=emp, date__range=(a, b))
    hours = sum((Decimal(str(o.hours or 0)) for o in rows), Decimal('0'))
    if not hours:
        return
    ESS = M('PayrollManagement', 'EmployeeSalaryStructure')
    comps = [s_.component for s_ in ESS.objects.filter(employee=emp, is_active=True, component__payroll_category='overtime')
             .exclude(component__formula__isnull=True).exclude(component__formula='').select_related('component')]
    if not comps:
        info('overtime_hours', tr('Overtime after the last payroll: {0} h – no overtime component in the salary (payroll pays none)', q2(hours)),
             '', 'overtime')
        return
    from PayrollManagement.signals import get_formula_variables
    from PayrollManagement.utils import evaluate_formula
    v = get_formula_variables(emp, a, b)
    for c in comps:
        amt = Decimal(str(evaluate_formula(c.formula, dict(v), emp, c) or 0))
        add('overtime' if len(comps) == 1 else f'overtime_{c.pk}', tr('Overtime after the last payroll {0:%d/%m/%Y} – {1:%d/%m/%Y} ({2} h)', a, b, q2(hours)),
            'earning', amt, tr('{0}: {1} (as in payroll)', c.name, c.formula), 'overtime')


def _stat_on_salary(emp, lines, add, wage, start, lwd):
    """v1.106.7 the employee's share of the statutory schemes (GPSSA / ADPF pension, ILOE …) on the final salary, as the payslip deducts it:
    a UAE national's last salary in the settlement had no pension deduction (the monthly payslip deducted 11 %). Only the schemes whose
    component is in the employee's salary, for the part of the month paid (salary due ÷ monthly wage)."""
    sal = next((l for l in lines if l['key'] == 'salary' and l['kind'] == 'earning'), None)
    if not sal or not wage:
        return
    try:
        from . import statutory as _STAT
        v = _STAT.variables(emp, on=start)
        ESS = M('PayrollManagement', 'EmployeeSalaryStructure')
        formulas = [f or '' for f in ESS.objects.filter(employee=emp, is_active=True, component__component_type='deduction')
                    .values_list('component__formula', flat=True)]
        names = {sc.code: sc.name for sc in M('PayrollPlus', 'StatutoryScheme').objects.all()}
    except Exception:   # noqa: BLE001
        log.debug('statutory on the final salary', exc_info=True)
        return
    frac = min(Decimal('1'), Decimal(str(sal['amount'])) / Decimal(str(wage)))
    for k, monthly in v.items():
        if not (k.startswith('stat_') and k.endswith('_emp')) or not monthly:
            continue
        code = k[5:-4]
        if not any(k in f for f in formulas):
            continue
        add(f'stat_{code}', tr('{0} – employee share on the final salary', names.get(code) or code.upper()), 'deduction', Decimal(str(monthly)) * frac,
            tr('{0:,.2f} a month × {1:.4f} of the month paid ({2:%d/%m/%Y} – {3:%d/%m/%Y})', Decimal(str(monthly)), frac, start, lwd), 'salary')



def opening_balance_missing(emp, AL, lwd):
    """v1.67.19: the leave earned before ZEO's first entry is not in the balance – the message for the settlement, or ''.
    v1.107.14 (QA20-L02): moved out of compute() so it can be tested; the 6-month lump is no missing opening balance."""
    try:
        LL = M('LeavePolicy', 'LeaveLedger')
        _ll = LL.objects.filter(employee_id=emp.pk, leave_type_id=AL.pk)
        _first_row = _ll.order_by('date', 'id').values('date', 'kind', 'days').first()
        _first = _first_row and _first_row['date']
        _j = emp.emp_joined_date
        # v1.107.14 (QA20-L02): the first credit of a UAE policy comes at 6 months of service as one lump ("6 months of service:
        # 2 days × 6 months", Art. 29) – made by the monthly run or by the go-live catch-up from the joining date. That row covers
        # the months since joining, so it is no missing opening balance (a leaver of 1 y 7 m was told to enter the leave of
        # 01/06/2025 – 30/11/2025, which the 12-day row of 30/11/2025 already holds)
        if (_first_row and _j and _first_row['kind'] == 'accrual' and (_first - _j).days <= 214
                and Decimal(str(_first_row['days'] or 0)) >= 10):
            _first = _j
        # v1.106.7 not for less than 6 months of service: no annual leave is earned before (Art. 29) – a new hire was told to enter
        # an opening balance that cannot exist
        # v1.107.14 (manual test on 1.107.13, joined with QA20-L02): with the UAE first-year rule of the policy (nothing in the first
        # 6 months) the first credit comes about 6 months after joining – a leaver who joined on 01/03/2024 was told that the leave
        # of 01/03/2024 – 31/08/2024 was missing
        _gap = 31
        try:
            from LeavePolicy import engine as _eng
            _ln = _eng.line_for(emp, AL.pk)
            if _ln is not None and getattr(_ln, 'first_year_uae', False):
                _gap = 214
        except Exception:   # noqa: BLE001
            pass
        if not _ll.filter(kind='opening').exists() and _j and (_first is None or (_first - _j).days > _gap) and (lwd - _j).days >= 183:
            return tr('No opening leave balance: the leave earned from {0:%d/%m/%Y} to {1} is not in the balance – enter the opening '
                      'balance (Leave › Opening balances) or the balance on this settlement before it is paid.',
                      _j, f'{_first:%d/%m/%Y}' if _first else tr('today'))
    except Exception:
        log.debug('opening balance check', exc_info=True)
    return ''

def compute(st, user=None):
    """(Re)calculate every component of the settlement from the current records. Draft only."""
    E = M('EmpManagement', 'emp_master')
    EOS = M('EmpManagement', 'EndOfService')
    eos = EOS.objects.select_related('resignation__employee').get(pk=st.eos_id)
    res = eos.resignation
    emp = res.employee
    from . import eos_settings as _ES   # v1.62.11 (EOS settings): the company's end-of-service rules + HR's entries on the draft
    _es = _ES.begin(st)
    _eo = _ES.eos_opts(_es)
    try:   # the end of service figures (service, unpaid days, gratuity, notice, air ticket) from the current records
        from EmpManagement.utils import calculate_settlement
        calculate_settlement(eos, _eo)   # v1.62.11 (EOS settings): service days, gratuity daily wage, unpaid types / override
        eos.refresh_from_db()
    except Exception:
        log.exception('end of service recalculation failed')
    _ES.after_eos(_es, _eo)   # v1.62.11 (EOS settings)
    lwd = res.last_working_date
    basic, wage, wage_parts = _wage(emp)
    daily_wage, daily_basic = wage / 30, basic / 30
    lines = []

    def add(key, label, kind, amount, basis='', section='', calc=None, **extra):   # v1.62.0 EOS: section + the calculation steps
        amount = q2(amount)
        if amount:
            ln = {'key': key, 'label': label, 'kind': kind, 'amount': float(amount), 'basis': basis, 'section': section or key.split('_')[0]}
            if calc:
                ln['calc'] = calc
            ln.update(extra)
            lines.append(ln)

    def info(key, label, basis='', section=''):   # v1.62.0 EOS
        lines.append({'key': key, 'label': label, 'kind': 'info', 'amount': 0, 'basis': basis, 'section': section or key.split('_')[0]})
    eoc = (st.exit_reason or '') == 'end_of_contract'   # v1.62.0 EOS

    # 1. salary due – from the day after the month paid by the last payroll to the last working day; unpaid days from the day
    #    after the last payroll's attendance cut-off (those after the cut-off were not yet deducted)
    paid_to, inputs_to = _last_paid_to(emp)
    start = (paid_to + timedelta(days=1)) if paid_to else (max(emp.emp_joined_date, lwd.replace(day=1)) if emp.emp_joined_date else lwd.replace(day=1))
    _derived = start
    start = _ES.salary_start(_es, start)   # v1.62.11 (EOS settings): "Unpaid salary from" entered on the draft
    st.salary_from, st.salary_to = start, lwd
    _sal = _ES.final_salary(_es, emp, wage, start, lwd) if start <= lwd and _ES.salary_custom(_es) else None
    if _sal is not None:   # v1.62.11 (EOS settings): month by month, payroll cycle, part month rule, components left out
        add('salary', tr('Salary due {0:%d/%m/%Y} – {1:%d/%m/%Y}', start, lwd), 'earning', _sal['total'], _sal['basis'], 'salary', _sal['calc'],
            breakup=_sal['rows'], excluded=_sal['excluded'], salary_wage=float(_sal['wage']))
    elif start <= lwd:
        amount, days = _salary_for(wage, start, lwd)
        add('salary', tr('Salary due {0:%d/%m/%Y} – {1:%d/%m/%Y}', start, lwd), 'earning', amount,
            tr('{0} days on the 30-day basis × wage {1:,.2f} ÷ 30 ({2})', days, wage, ', '.join(wage_parts)),
            breakup=_ES.salary_rows(wage, start, lwd)[1])   # v1.62.11 (EOS settings): one line per month (same amount)
    elif paid_to:
        add('salary', tr('Salary already paid by payroll to {0:%d/%m/%Y}', paid_to), 'earning', 0, '')
        info('salary_paid', tr('Salary to the last working day paid by payroll'), tr('payroll paid the salary to {0:%d/%m/%Y}', paid_to), 'salary')   # v1.62.0 EOS
    ua = (inputs_to + timedelta(days=1)) if inputs_to else start
    if start < _derived and start < ua:   # v1.62.11 (EOS settings): salary paid from an earlier date – its unpaid days too
        ua = start
    unpaid = _unpaid_between(emp, ua, lwd)
    if unpaid:
        _uw = _sal['wage'] if _sal is not None else wage   # v1.62.11 (EOS settings): the wage of the final salary (exclusions)
        add('unpaid', tr('Unpaid leave / absence {0:%d/%m/%Y} – {1:%d/%m/%Y} ({2} days)', ua, lwd, q2(unpaid)), 'deduction', _uw / 30 * unpaid,
            tr('wage {0:,.2f} ÷ 30 × days', _uw))
    if paid_to and paid_to > lwd:   # v1.107.15 salary paid (or about to be paid) by payroll for days after the last working day
        for _r, _ps, _days, _amt in _paid_after_lwd(emp, lwd):
            _mn = date(_r.year, _r.month, 1).strftime('%B %Y')
            if _r.status == 'paid':
                add(f'salary_over_{_r.pk}', tr('Salary paid by payroll after the last working day – {0} ({1} days)', _mn, q2(_days)), 'deduction', _amt,
                    tr('gross {0:,.2f} ÷ {1} days × {2} days after {3:%d/%m/%Y}', _ps.gross_salary, _ps.total_working_days, q2(_days), lwd), 'salary')
            else:
                info(f'salary_rerun_{_r.pk}', tr('The {0} payroll pays salary after the last working day', _mn),
                     tr('{0} days ({1:,.2f}) – process that payroll again before paying it, so the payslip stops at {2:%d/%m/%Y}', q2(_days), q2(_amt), lwd), 'salary')
    _stat_on_salary(emp, lines, add, wage, start, lwd)   # v1.106.7
    # 2. notice period
    notice = int(res.notice_period or 0)
    # v1.106.9 (flow test): the day the notice is given counts – 30 days' notice given on 1 December ends on 30 December (was 1 day short)
    served = (lwd - res.resigned_on).days + 1 if res.resigned_on else 0
    unserved = max(notice - max(served, 0), 0)
    if eoc:   # v1.62.0 EOS: the fixed-term contract ends on its date – no notice is owed by either side
        unserved = 0
        info('notice_eoc', tr('End of contract – no notice pay or notice deduction'), tr('the contract ended on {0:%d/%m/%Y}', lwd), 'notice')
    if unserved:
        if res.termination_type in ('termination', 'retirement', 'death_or_disablement'):
            add('notice', tr('Pay in lieu of notice ({0} days not served)', unserved), 'earning', daily_wage * unserved,
                tr('wage {0:,.2f} ÷ 30 × {1} days (Art. 43)', wage, unserved))
        elif not st.notice_waived:
            add('notice_short', tr('Notice period not served ({0} days)', unserved), 'deduction', daily_wage * unserved,
                tr('wage {0:,.2f} ÷ 30 × {1} days (Art. 43) – HR can waive it', wage, unserved))
    # 3. unused annual leave – basic ÷ 30 per day (termination settlement)
    AL = _annual_type(emp)   # v1.62.4 (item 65): the employee's branch type
    leave_days = Decimal('0')
    lb = None
    if AL is not None:
        try:
            from LeavePolicy import engine
            # v1.62.4 (items 71, 75): the balance on the last working day (accrual to that day, leave after it given back – also the
            # part after it of leave crossing it); before: today's balance + leave starting after the last day, never below 0
            lb = engine.balance_at_exit(emp, AL.pk, lwd)
            leave_days = Decimal(str(lb['balance']))
        except Exception:
            log.exception('leave balance on the last working day')
            B = M('calendars', 'emp_leave_balance')
            leave_days = Decimal(str(B.objects.filter(employee=emp, leave_type=AL).values_list('balance', flat=True).first() or 0))
    calc = []
    if lb is not None:   # v1.62.4 (items 71, 75): how the balance on the last day is made up
        calc.append(tr('balance today {0} days', lb['today']))
        if lb['after_last_day']:
            calc.append(tr('{0} days earned / lapsed after the last working day left out', lb['after_last_day']))
        if lb['given_back']:
            calc.append(tr('+ {0} days of approved leave after the last working day given back ({1})', lb['given_back'],
                           ', '.join(f'{d} {n:g}' for d, n in lb['given_back_rows'])))
        if lb['accrual_due']:
            calc.append(tr('+ {0} days earned to the last working day, not credited yet', lb['accrual_due']))
        if lb.get('under_6m'):   # v1.65.0 (item 90): company setting for less than 6 months of service (to be confirmed)
            calc.append(tr('+ {0} days: {1}', lb['under_6m'], lb.get('under_6m_note') or ''))
        calc.append(tr('balance on {0:%d/%m/%Y}: {1} days', lwd, q2(leave_days)))
    if AL is not None:   # v1.67.19: no opening balance – the leave earned before ZEO's first entry is not in the balance
        _msg = opening_balance_missing(emp, AL, lwd)
        if _msg:
            calc.insert(0, _msg)
            info('leave_opening', tr('Opening leave balance missing – check the unused leave days'), _msg, 'leave')
    if _ES.leave_lines(_es, basic, wage, leave_days, calc, emp, AL, lwd, add):   # v1.62.11 (EOS settings): basic / gross, rate, HR's balance
        pass
    elif leave_days > 0:
        add('leave', tr('Unused annual leave {0} days', q2(leave_days)), 'earning', daily_basic * leave_days, tr('basic {0:,.2f} ÷ 30 × days', basic), 'leave',
            calc + [tr('{0:,.2f} ÷ 30 = {1} a day (not rounded)', basic, f'{daily_basic:.4f}'), tr('{0} × {1} days = {2:,.2f}', f'{daily_basic:.4f}', q2(leave_days), q2(daily_basic * leave_days))])   # v1.62.0 EOS; v1.107.24 (P4) the day rate shown as used – "128.33 × 28.61 = 3,671.62" did not multiply out
    elif leave_days < 0:   # v1.62.4 (item 75): leave taken in advance (negative balance) is recovered – it was shown as 0
        add('leave_negative', tr('Annual leave taken in advance {0} days', q2(-leave_days)), 'deduction', daily_basic * -leave_days,
            tr('basic {0:,.2f} ÷ 30 × days', basic), 'leave',
            calc + [tr('{0:,.2f} ÷ 30 = {1} a day (not rounded)', basic, f'{daily_basic:.4f}'), tr('{0} × {1} days = {2:,.2f}', f'{daily_basic:.4f}', q2(-leave_days), q2(daily_basic * -leave_days))])
    LE = M('PayrollManagement', 'LeaveEncashment')
    for e in LE.objects.filter(employee=emp, status='approved', payroll_run__isnull=True):
        add(f'encash_{e.pk}', tr('Leave encashment approved, not paid yet ({0} days)', e.encashment_days), 'earning', e.encashment_amount, tr('approved encashment'))
    # v1.107.2 (QA): days sent for encashment (year end) and not approved yet are still in the leave balance paid above – the request is
    # closed with the settlement, else an approval later would pay them a second time
    _wait = list(LE.objects.filter(employee=emp, status__in=('draft', 'pending')).values_list('pk', 'encashment_days'))
    if _wait:
        info('encash_waiting', tr('{0} days waiting for encashment are paid in the unused leave above – the request is closed when this settlement is paid',
                                  q2(sum(Decimal(str(d or 0)) for _p, d in _wait))),
             ', '.join(f'#{_p}' for _p, _d in _wait), 'leave')
    # 4. end-of-service gratuity
    try:   # v1.62.11 (item 229): a DIFC DEWS branch – gratuity only for the service before DEWS; an ADPF national – no gratuity (ADPF)
        from .branch_schemes import exit_gratuity as _v16211_eg
        _v16211_done = _v16211_eg(emp, lwd, basic, start, add, info, lines)
    except Exception:
        log.exception('DEWS / ADPF gratuity of the final settlement')
        _v16211_done = False
    if not _v16211_done:
        try:   # v1.70.0 (items 142 – 148): a branch of another country (SA, KW, BH, OM, QA, IN) – the gratuity by that country's law
            from .country170 import exit_gratuity as _v170_eg
            _v16211_done = _v170_eg(emp, lwd, res.termination_type, add, info, eos.leave_days_without_pay or 0)
        except Exception:
            log.exception('country gratuity of the final settlement (1.70.0)')
    if _v16211_done:
        pass
    elif eos.gratuity_amount:
        gb, gcalc = _gratuity_steps(eos, res, basic, _es['s'].get('gratuity_daily'))   # v1.62.0 EOS: the calculation shown step by step; v1.62.11 (EOS settings) daily wage
        add('gratuity', tr('End-of-service gratuity ({0} days)', q2(eos.gratuity_days)), 'earning', eos.gratuity_amount,
            gb or tr('basic {0:,.2f} ÷ 30; 21 days a year for the first 5 years, 30 after; capped at 2 years’ basic', basic), 'gratuity', gcalc)
    else:
        try:
            from PayrollManagement.signals import is_uae_national
            if is_uae_national(emp):
                lines.append({'key': 'gratuity', 'label': tr('No gratuity – UAE national (GPSSA pension)'), 'kind': 'info', 'amount': 0, 'basis': ''})
            elif (lwd - emp.emp_joined_date).days < 365:
                lines.append({'key': 'gratuity', 'label': tr('No gratuity – less than one year of service'), 'kind': 'info', 'amount': 0, 'basis': ''})
        except Exception:
            pass
    _ES.gratuity_adjustment(_es, add)   # v1.62.11 (EOS settings): HR's gratuity adjustment – its own line
    # 5. outstanding earnings: overtime after the last payroll, expenses, air ticket
    _overtime_due(emp, ua, lwd, add, info)   # v1.62.2 (item 56): the payroll's own overtime calculation
    try:
        ER = M('ExpenseManagement', 'ExpenseReport')
        for r in ER.objects.filter(employee_id=emp.pk, status='approved', payroll_run_id__isnull=True):
            add(f'expense_{r.pk}', tr('Expense report {0} to reimburse', r.number), 'earning', getattr(r, 'amount_to_reimburse', 0) or 0, '')
    except LookupError:
        pass
    _air_tickets(emp, lwd, res, *_ES.air_sinks(_es, add, info))   # v1.62.0 EOS: open allocation + the ticket earned on exit by the policy (never both); v1.62.11 (EOS settings) shown only when HR enters it
    _ES.air_ticket_hr(_es, add, info)   # v1.62.11 (EOS settings): the air ticket entered by HR (amount, sector, class, travellers)
    try:   # v1.62.7 (item 18): accrued components (accrue now – pay later): the balance + the days after the last payroll
        from .accruals import exit_lines as _v1627_exit
        _v1627_exit(st, emp, start, lwd, add, info, ua)
    except Exception:
        log.exception('accrued components of the final settlement')
    try:   # v1.67.15 (C10): salary still held (Payroll › Hold / release salary) is paid with the settlement
        from .payctl import exit_lines as _v16715_held
        _v16715_held(emp.pk, add)
    except Exception:
        log.exception('held salary of the final settlement')
    # 6. deductions: loans, salary advances, approved asset recoveries (never the asset value without an approved decision)
    LA = M('PayrollManagement', 'LoanApplication')
    for l in LA.objects.filter(employee=emp, status__in=('Approved', 'Disbursed', 'In Progress', 'Paused')):
        from .loans import balance as _loan_balance   # v1.62.3 (item 107): amount − repaid, not the saved balance (wrong after an edit)
        _bal = _loan_balance(l)
        if _bal:   # v1.62.0 EOS: each loan with its own basis
            paid = q2(Decimal(str(l.amount_requested or 0)) - _bal)
            add(f'loan_{l.pk}', tr('Loan {0} – outstanding balance', l.document_number or l.pk), 'deduction', _bal,
                tr('loan {0:,.2f}, repaid {1:,.2f}', q2(l.amount_requested), paid), 'loan')
    AS = M('PayrollManagement', 'AdvanceSalaryRequest')
    for a in AS.objects.filter(employee=emp, status__iexact='approved'):
        left = a.requested_amount
        try:   # v1.67.11 (loans, item 115): an advance repaid in instalments – only what is not deducted yet
            from .lending import advance_left as _v16711_left
            left = _v16711_left(a)
        except ImportError:
            pass
        if left:
            add(f'advance_{a.pk}', tr('Salary advance {0} – not yet deducted', a.document_number or a.pk), 'deduction', left,
                tr('approved advance, not deducted by payroll'), 'advance')   # v1.62.0 EOS
    try:   # v1.63.0 (item 28): the balance of each open recovery schedule (or an information line: written off at exit)
        from .recoveries import exit_lines as _v1630_rec_exit
        _v1630_rec_exit(emp, add, info)
    except Exception:
        log.exception('recovery schedules of the final settlement')
    try:
        from AssetPlus import services as AP
        c = AP.clearance(emp.pk)
        due = Decimal(str(c.get('recovery_due') or 0))
        if due:
            add('assets', tr('Asset recovery approved by management'), 'deduction', due, tr('approved damage / loss decisions'))
        open_items = [i for i in (c.get('items') or []) if i.get('kind') != 'recovery']   # the recovery is deducted here
        dec = st.asset_decisions or {}   # v1.62.0 EOS: an asset HR decided on in the settlement (recover / waive / returned) no longer blocks
        open_items = [i for i in open_items if not (i.get('asset_id') and (dec.get(f"om_{i['asset_id']}") or {}).get('decision'))]
        if open_items and not c.get('waived'):
            lines.append({'key': 'clearance', 'label': tr('Asset clearance not complete – {0}', '; '.join(i.get('text', '') for i in open_items[:3])),
                          'kind': 'block', 'amount': 0, 'basis': ''})
    except Exception:
        log.debug('asset clearance not available', exc_info=True)
    _decided_assets(st, emp, lines, add)   # v1.62.0 EOS: recovery amounts HR recorded for assets not returned
    for o in (st.other_lines or []):        # v1.62.0 EOS: HR's own lines are kept on every recalculation
        kind = 'deduction' if o.get('kind') == 'deduction' else 'earning'
        add(f"other_{o.get('id')}", o.get('label') or tr('Other'), kind, o.get('amount') or 0, o.get('note') or '', 'other',
            by=o.get('by') or '', at=o.get('at'), manual=True, **({'account': o['account']} if o.get('account') else {}))   # v1.62.11 (EOS settings): own account
    try:   # v1.67.11 (loans, item 116): loans / advances / recoveries recovered in the company's order up to the recovery limit
        from .lending import settlement_cap as _v16711_cap
        _v16711_cap(lines)
    except ImportError:
        pass
    earn = sum((Decimal(str(l['amount'])) for l in lines if l['kind'] == 'earning'), Decimal('0'))
    ded = sum((Decimal(str(l['amount'])) for l in lines if l['kind'] == 'deduction'), Decimal('0'))
    st.lines = lines
    st.total_earnings, st.total_deductions, st.net = q2(earn), q2(ded), q2(earn - ded)
    st.calc_date = _zt_today()
    st.joined = emp.emp_joined_date
    st.last_working_date = lwd
    st.exit_type = res.get_termination_type_display() if hasattr(res, 'get_termination_type_display') else (res.termination_type or '')
    st.service_days = int(eos.total_service_days or 0)
    st.unpaid_days = q2(eos.leave_days_without_pay or 0)
    st.basic, st.wage = q2(basic), q2(wage)
    st.due_date = lwd + timedelta(days=settings().settlement_due_days)
    try:   # v1.70.0 (item 151): the law of the branch's country (Saudi Arabia 1 / 2 weeks, India 2 working days) when it is earlier
        from .country170 import settlement_due as _v170_due
        _d170 = _v170_due(emp, lwd, res.termination_type, settings().settlement_due_days)
        if _d170 is not None and _d170 < st.due_date:
            st.due_date = _d170
    except Exception:
        log.exception('country settlement due date (1.70.0)')
    st.save()
    return st


def start(eos, user, exit_reason=None):
    S = M('PayrollPlus', 'ExitSettlement')
    st = S.objects.filter(eos_id=eos.pk).first()
    new = st is None
    if st is None:
        st = S(eos_id=eos.pk, employee_id=eos.resignation.employee_id, calc_date=_zt_today(), last_working_date=eos.resignation.last_working_date,
               created_by_id=getattr(user, 'pk', None))
        if exit_reason:   # v1.62.0 EOS
            st.exit_reason = exit_reason
        st.history = [{'action': 'calculated', 'by_id': getattr(user, 'pk', None), 'by': person(getattr(user, 'pk', None)),
                       'at': timezone.now().isoformat(), 'note': ''}]
    if st.status == 'draft':
        compute(st, user)
    return st


def log_step(st, action, user, note=''):
    """v1.62.0 EOS – one line of the settlement history. The time of the latest step is kept in last_action_at (so a business date set
    on it later – data loads – is what the history shows); the previous line takes its time when the next step comes."""
    h = list(st.history or [])
    if h:
        h[-1]['at'] = (st.last_action_at or st.created_at or timezone.now()).isoformat()
    now = timezone.now()
    h.append({'action': action, 'by_id': getattr(user, 'pk', None), 'by': person(getattr(user, 'pk', None)), 'at': now.isoformat(), 'note': (note or '')[:500]})
    st.history = h[-60:]
    st.last_action_at = now


FLOW = {'submit': ('draft', 'submitted'), 'validate': ('submitted', 'validated'), 'approve': ('validated', 'approved'), 'pay': ('approved', 'paid'),
        'return': (None, 'draft'), 'cancel': ('draft', 'cancelled')}


def act(st, action, user, codes, admin, data=None):
    """v1.107.15 (QA 5/16, two users at once): the step works on the settlement locked and read again, so two people pressing Check,
    Approve or Mark as paid at the same moment do it once – the second is told the settlement's new status. Before, both were told
    "ok", the step's name was overwritten by the second person and paying ran the closing (loans, encashments, accruals) twice."""
    with transaction.atomic():
        locked = type(st).objects.select_for_update().get(pk=st.pk)
        return _act(locked, action, user, codes, admin, data)


def _act(st, action, user, codes, admin, data=None):
    data = data or {}
    if action == 'reject':   # v1.62.0 EOS: "Reject back to HR" with a reason = return
        action = 'return'
        if not data.get('note') and data.get('reason'):
            data = {**data, 'note': data.get('reason')}
    if action == 'reset' or (action == 'cancel' and st.status != 'draft'):   # v1.62.11 (EOS settings): reset to draft, cancel with the journal
        from . import eos_settings as _ES
        return _ES.workflow(st, action, user, codes, admin, data)
    if action not in FLOW:
        raise Refused(tr('Unknown action.'))
    frm, to = FLOW[action]
    if action == 'return':
        if st.status not in ('submitted', 'validated'):
            raise Refused(tr('Only a settlement waiting for Finance or management can be sent back.'))
        if not (admin or {'validate_exitsettlement', 'approve_exitsettlement'} & codes):
            raise Refused(tr('You may not send this settlement back.'), status=403)
        if not (data.get('note') or '').strip():
            raise Refused(tr('Say why the settlement is sent back.'), problems={'note': 'Required.'})
    elif st.status != frm:
        raise Refused(tr('This settlement is {0}.', st.get_status_display().lower()), status=409)
    need = {'submit': {'add_exitsettlement', 'change_exitsettlement'}, 'validate': {'validate_exitsettlement'},
            'approve': {'approve_exitsettlement'}, 'pay': {'pay_exitsettlement'}, 'cancel': {'change_exitsettlement'}}.get(action)
    if need and not admin and not (need & codes):
        raise Refused(tr('You may not do this step.'), status=403)
    why = settlement_step_refused(st, action, user)
    if why:
        raise Refused(why, status=403)
    now = timezone.now()
    with transaction.atomic():
        if action == 'submit':
            compute(st, user)
            if any(l['kind'] == 'block' for l in st.lines):
                raise Refused(tr('Complete the asset clearance first: every company asset must be returned (or the clearance waived).'))
            st.submitted_by_id, st.submitted_at = user.pk, now
        elif action == 'validate':
            st.validated_by_id, st.validated_at = user.pk, now
        elif action == 'approve':
            st.approved_by_id, st.approved_at = user.pk, now
        elif action == 'pay':
            ref = (data.get('payment_ref') or '').strip()
            if not ref:
                raise Refused(tr('Enter the payment reference (bank transfer / WPS).'), problems={'payment_ref': 'Required.'})
            on = data.get('paid_on')
            st.paid_on = date.fromisoformat(str(on)[:10]) if on else _zt_today()
            st.payment_ref, st.paid_by_id, st.paid_at = ref[:60], user.pk, now
            _close_eos(st, user)
        elif action == 'return':
            st.submitted_by_id = st.validated_by_id = st.approved_by_id = None
            st.submitted_at = st.validated_at = st.approved_at = None
            st.notes = (st.notes + '\n' if st.notes else '') + f'{_zt_today():%d/%m/%Y} sent back by {user_name(user.pk)}: {data.get("note")}'
        if action in ('submit', 'validate', 'approve', 'pay') and data.get('note'):
            st.notes = (st.notes + '\n' if st.notes else '') + f'{_zt_today():%d/%m/%Y} {action} – {user_name(user.pk)}: {data.get("note")}'
        hn = data.get('note') or ''
        if action == 'pay':
            hn = (tr('Paid on {0:%d/%m/%Y}, reference {1}', st.paid_on, st.payment_ref) + (' – ' + hn if hn else ''))
            _cn = closed_note(getattr(st, '_v1623_closed', None) or {})   # v1.62.3 (items 104, 125)
            if _cn:
                hn = hn + ' – ' + _cn
        log_step(st, action, user, hn)   # v1.62.0 EOS
        st.status = to
        st.save()
    return st


def _close_eos(st, user):
    EOS = M('EmpManagement', 'EndOfService')
    eos = EOS.objects.filter(pk=st.eos_id).first()
    if eos is None:
        return
    _waive_decided(st, user)   # v1.62.0 EOS
    if any(l['key'] == 'assets' for l in st.lines):
        try:   # the approved asset recovery is deducted in this settlement
            from AssetPlus.services import settle_in_final_settlement
            settle_in_final_settlement(st.employee_id, user)
        except ImportError:
            pass
    for s in ('processed', 'paid'):
        if eos.status != s:
            eos.status = s
            eos.save()     # AssetPlus refuses this while assets are outstanding (exit clearance)
    LE = M('PayrollManagement', 'LeaveEncashment')
    for l in st.lines:
        # v1.107.10 (manual QA on 1.107.9): "encash_waiting" (v1.107.2, the days waiting for encashment) also starts with "encash_" – int('waiting')
        # failed and a settlement with days waiting for encashment could not be marked paid ("A value … is not valid")
        k_ = str(l.get('key') or '')
        if k_.startswith('encash_') and k_.split('_')[1].isdigit():
            LE.objects.filter(pk=int(k_.split('_')[1])).update(status='processed', processed_at=timezone.now())
    if any(l['key'] == 'encash_waiting' for l in st.lines):   # v1.107.2: paid in the leave days of this settlement
        LE.objects.filter(employee_id=st.employee_id, status__in=('draft', 'pending')).update(status='cancelled')
    st._v1623_closed = close_recovered(st, user)        # v1.62.3 (item 104)
    try:   # v1.62.7 (item 18): the accrued balance paid with the settlement goes to 0
        from .accruals import exit_paid as _v1627_paid
        _v1627_paid(st, user)
    except Exception:
        log.exception('accrued components of the paid settlement')
    try:   # v1.67.15 (C10): the held salary paid with the settlement is released (no payroll run pays it again)
        from .payctl import exit_paid as _v16715_held_paid
        _v16715_held_paid(st, user)
    except Exception:
        log.exception('held salary of the paid settlement')
    st._v1623_closed.update(make_leaver_inactive(st))   # v1.62.3 (item 125)


# v1.62.3 (item 104): a paid final settlement closes what it recovered. Before, the loan deducted in the settlement stayed Approved with
# its balance (GD-0010 loan GDI-LOA-0006: 3,000 deducted, still open – the next payroll or settlement could take it again), the salary
# advances stayed Approved and the air ticket allocations stayed open. Now: each loan line is recorded as a repayment outside payroll
# (LoanRepayment without payslip + loan event "Settled at exit"), balance 0, Closed; running loans already at 0 are closed too; each
# advance line → Deducted; every open air ticket allocation of the employee is closed (is_active off, expiry = last working day –
# the ticket amount itself is decided by the settlement's air ticket lines). A paid settlement cannot be undone (no action goes back
# from Paid), so there is no reverse path.
def close_recovered(st, user=None):
    from . import loans as L
    LA, LR = M('PayrollManagement', 'LoanApplication'), M('PayrollManagement', 'LoanRepayment')
    AS, ALC = M('PayrollManagement', 'AdvanceSalaryRequest'), M('PayrollManagement', 'AirTicketAllocation')
    when = st.paid_on or _zt_today()
    note = tr('Final settlement {0}', st.number or st.pk)
    out = {'loans': [], 'advances': [], 'allocations': []}

    def _close(loan, amt):
        bal = L.balance(loan)
        amt = min(q2(amt), bal)
        if amt > 0:
            LR.objects.create(loan=loan, payslip=None, amount_paid=amt, remaining_balance=bal - amt)
        left = bal - amt
        loan.remaining_balance = left if left > 0 else Decimal('0')
        fields = ['remaining_balance']
        if left <= 0:
            loan.status = 'Closed'
            fields.append('status')
        loan.save(update_fields=fields)
        L._event(loan, 'exit', user, amount=amt, balance_after=loan.remaining_balance, note=note[:255], date=when)
        out['loans'].append(loan.document_number or str(loan.pk))

    seen = set()
    for ln in (st.lines or []):
        key = str(ln.get('key') or '')
        if ln.get('kind') != 'deduction' or '_' not in key or not key.split('_', 1)[1].isdigit():
            continue
        pk = int(key.split('_', 1)[1])
        if key.startswith('loan_'):
            loan = LA.objects.filter(pk=pk, employee_id=st.employee_id, status__in=L.ACTIVE).first()
            if loan is not None:
                seen.add(loan.pk)
                _close(loan, Decimal(str(ln.get('amount') or 0)))
        elif key.startswith('advance_'):
            a = AS.objects.filter(pk=pk, employee_id=st.employee_id, status__iexact='approved').first()
            if a is not None:
                a.status = 'Deducted'
                a.save(update_fields=['status'])
                out['advances'].append(a.document_number or str(a.pk))
    for loan in LA.objects.filter(employee_id=st.employee_id, status__in=L.ACTIVE).exclude(pk__in=seen):
        if L.balance(loan) <= 0:   # nothing left to pay – a running loan with no balance is closed with the exit
            _close(loan, Decimal('0'))
    try:   # v1.67.11 (loans, item 116): what the recovery limit left owed – advance receivable, loan history line
        from .lending import settlement_closed as _v16711_closed
        _v16711_closed(st, user)
    except Exception:
        log.exception('settlement receivables of %s', st.pk)
    try:   # v1.63.0 (item 28): recovery schedules – the balance deducted in the settlement, or written off at exit
        from .recoveries import close_exit as _v1630_rec_close
        out['recoveries'] = _v1630_rec_close(st, user)
    except Exception:
        log.exception('recovery schedules closed by settlement %s', st.pk)
    lwd = st.last_working_date or when
    for a in ALC.objects.filter(employee_id=st.employee_id, is_active=True):
        a.is_active = False
        fields = ['is_active']
        if not a.expiry_date or a.expiry_date > lwd:
            a.expiry_date = lwd
            fields.append('expiry_date')
        a.save(update_fields=fields)
        out['allocations'].append(a.pk)
    return out


# v1.62.3 (item 125, user decision 1 Nov): a leaver whose final settlement is paid becomes inactive – out of payroll, attendance and
# the default lists, the login switched off (a login also used in other companies only loses this company, as on "Make inactive");
# the records and the history are kept. Before, GD-0010 and GD-0048 stayed active after their paid settlements.
def make_leaver_inactive(st):
    E = M('EmpManagement', 'emp_master')
    emp = E.objects.filter(pk=st.employee_id).select_related('users').first()
    out = {'inactive': False, 'login': ''}
    if emp is None:
        return out
    if emp.is_active is not False or emp.emp_status is not False:
        emp.is_active, emp.emp_status = False, False
        emp.save(update_fields=['is_active', 'emp_status', 'updated_at'])
        out['inactive'] = True
    if emp.users_id and emp.users.is_active:
        from ZeoCloud.sharedrows import deactivate_login_here
        out['login'] = deactivate_login_here(emp.users) or ''
    return out


def closed_note(done):
    """v1.62.3 (items 104, 125) – the line of the settlement history that says what the payment closed."""
    parts = []
    if done.get('loans'):
        parts.append(tr('loans closed: {0}', ', '.join(done['loans'])))
    if done.get('advances'):
        parts.append(tr('advances deducted: {0}', ', '.join(done['advances'])))
    if done.get('recoveries'):   # v1.63.0 (item 28)
        parts.append(tr('recoveries closed: {0}', ', '.join(done['recoveries'])))
    if done.get('allocations'):
        parts.append(tr('air ticket allocations closed: {0}', len(done['allocations'])))
    if done.get('inactive') or done.get('login'):
        parts.append(tr('employee made inactive') + (' – ' + tr('login switched off') if done.get('login') else ''))
    return '; '.join(parts)


def _waive_decided(st, user):
    """v1.62.0 EOS – assets HR decided on in the settlement (recovered / written off): the exit clearance of AssetPlus is released with
    that reason, so closing the end of service is not refused for them."""
    dec = {k: d for k, d in (st.asset_decisions or {}).items() if (d or {}).get('decision') in ('recover', 'waive')}
    if not dec:
        return
    try:
        from AssetPlus import services as AP
        from AssetPlus.models import ClearanceWaiver
        c = AP.clearance(st.employee_id)
        if not c.get('blocked'):
            return
        txt = '; '.join(f"{d.get('asset') or k}: {tr('recovered {0:,.2f}', q2(d.get('amount'))) if d.get('decision') == 'recover' else tr('written off')}"
                        for k, d in dec.items())
        ClearanceWaiver.objects.create(employee_id=st.employee_id, reason=(tr('Final settlement {0}', st.number or st.pk) + ' – ' + txt)[:500],
                                       waived_by_id=getattr(user, 'pk', None))
    except Exception:
        log.exception('clearance waiver for the settlement failed')


def _eligible_years(st):
    """Eligible service in years (calendar years, unpaid days taken off) as the gratuity uses it."""
    try:
        y = M('EmpManagement', 'EndOfService').objects.filter(pk=st.eos_id).values_list('years_of_service', flat=True).first()
        if y is not None:
            return round(float(y), 2)
    except Exception:
        pass
    return round(st.service_days / 365, 2) if st.service_days else 0


def settlement_row(st, full=False):
    E = M('EmpManagement', 'emp_master')
    e = E.objects.filter(pk=st.employee_id).select_related('emp_dept_id', 'emp_desgntn_id').first()
    today = _zt_today()
    row = {'id': st.pk, 'number': st.number, 'eos_id': st.eos_id, 'employee_id': st.employee_id, 'employee': f'{e.emp_first_name} {e.emp_last_name or ""}'.strip() if e else '',
           'employee_code': e.emp_code if e else '', 'department': str(e.emp_dept_id) if e and e.emp_dept_id_id else '',
           'designation': str(e.emp_desgntn_id) if e and e.emp_desgntn_id_id else '', 'joined': st.joined, 'last_working_date': st.last_working_date,
           'exit_type': st.exit_type, 'service_days': st.service_days, 'service_years': _eligible_years(st),
           'unpaid_days': float(st.unpaid_days), 'basic': float(st.basic), 'wage': float(st.wage), 'total_earnings': float(st.total_earnings),
           'total_deductions': float(st.total_deductions), 'net': float(st.net), 'status': st.status, 'status_label': st.get_status_display(),
           'due_date': st.due_date, 'overdue': bool(st.due_date and st.status not in ('paid', 'cancelled') and today > st.due_date),
           'days_to_due': (st.due_date - today).days if st.due_date else None, 'paid_on': st.paid_on, 'payment_ref': st.payment_ref,
           'calc_date': st.calc_date, 'notice_waived': st.notice_waived}
    if full:
        row.update({'lines': localize_lines(st.lines),   # v1.62.0 EOS: in the reader's language 'salary_from': st.salary_from, 'salary_to': st.salary_to, 'notes': st.notes,
                    'trail': [{'step': tr('Calculated by HR'), 'by': user_name(st.submitted_by_id), 'at': st.submitted_at},
                              {'step': tr('Validated by Finance'), 'by': user_name(st.validated_by_id), 'at': st.validated_at},
                              {'step': tr('Approved by management'), 'by': user_name(st.approved_by_id), 'at': st.approved_at},
                              {'step': tr('Paid'), 'by': user_name(st.paid_by_id), 'at': st.paid_at}]})
        # v1.62.0 EOS – the statement of the Leavers workspace
        row.update({'exit_reason': st.exit_reason, 'other_lines': st.other_lines or [], 'asset_decisions': st.asset_decisions or {},
                    'history': history_rows(st), 'blocked': any(l.get('kind') == 'block' for l in (st.lines or [])),
                    'net_words': amount_words(st.net), 'currency': _company_cur()})
        from . import eos_settings as _ES   # v1.62.11 (EOS settings): HR's entries, rules used, journal, accounting date, net recoverable
        row.update(_ES.row_extra(st))
    return row


_PATTERNS = None


def _patterns():
    """(regex, plain template) of every statement text made by tr() in this module and leavers.py (stored in English)."""
    global _PATTERNS
    if _PATTERNS is None:
        import os
        import re
        here = os.path.dirname(os.path.abspath(__file__))
        src = ''.join(open(os.path.join(here, f), encoding='utf-8').read() for f in ('services.py', 'leavers.py', 'accruals.py', 'branch_schemes.py', 'eos_settings.py', 'payctl.py', 'country170.py'))   # v1.70.0: + country170.py   # v1.67.15 (C10): + payctl.py (held salary lines); v1.62.7 (item 18): + accruals.py; v1.62.11 (item 229): + branch_schemes.py; v1.62.11 (EOS settings): + eos_settings.py
        out = []
        for m in re.finditer(r"tr\(\s*'((?:[^'\\]|\\.)*)'", src):
            t = m.group(1)
            if '{' not in t or len(re.sub(r'\{[^}]*\}', '', t)) < 6:
                continue
            plain = re.sub(r'\{(\d+):[^}]*\}', r'{\1}', t)
            rx = '^' + re.sub(r'\\\{(\d+)\\\}', r'(?P<g\1>.+?)', re.escape(plain)) + '$'
            # v1.67.8 (fixes) item 3: a placeholder at the very end may be empty ("… was not given{3}" with {3} = '') –
            # before, such a text never matched its own template and fell to a shorter one without Arabic
            rx = re.sub(r'\(\?P<(g\d+)>\.\+\?\)\$$', r'(?P<\1>.*?)$', rx)
            try:
                out.append((re.compile(rx, re.S), plain, t))
            except re.error:
                pass
        out.sort(key=lambda x: -len(x[1]))
        _PATTERNS = out
    return _PATTERNS


def localize(text, lang=None):
    """v1.62.0 EOS – a statement text stored in English (lines are kept as text) in the reader's language: the template it was made
    from is found again and translated with the same values. Unknown texts stay as they are."""
    try:
        from Translations.i18n import current_lang
        lang = lang or current_lang()
    except Exception:
        return text
    if not text or not isinstance(text, str) or not lang or str(lang).startswith('en'):
        return text
    t = tr(text, lang=lang)
    if t != text:
        return t
    for rx, plain, orig in _patterns():
        m = rx.match(text)
        if m:
            vals = m.groupdict()
            args = [_ar_list(localize(vals.get(f'g{i}', ''), lang), lang) for i in range(len(vals))]
            try:
                out = tr(plain, *args, lang=lang)
                if out == plain.format(*args) and orig != plain:
                    # v1.67.8 (fixes) item 3: the Arabic term is kept under the template WITH its formats ({2:%d/%m/%Y});
                    # the values here are already text, so the formats are taken off the translated template
                    import re as _re
                    from Translations.i18n import _lookup
                    tpl = _lookup(orig, lang)
                    if tpl != orig:
                        out = _re.sub(r'\{(\d+):[^}]*\}', r'{\1}', tpl).format(*args)
                return out
            except Exception:
                return text
    return text


def _ar_list(text, lang):
    """v1.67.8 (fixes) item 3: a list of salary components with amounts ("Basic 6,000.00, Housing Allowance 2,000.00") in Arabic:
    the component names translated (the company's own Arabic name, else the usual Arabic name) and the Arabic comma "،"."""
    import re
    if not text or not str(lang or '').startswith('ar') or not isinstance(text, str):
        return text
    items = text.split(', ')
    rx = re.compile(r'^(?P<n>[^\d،]*?[A-Za-z][^\d،]*?) (?P<a>-?[\d,]+\.\d{2})$')
    if not items or not all(rx.match(x) for x in items):
        return text
    names = {}
    try:
        from Translations.services import value_map
        names = value_map('PayrollManagement.SalaryComponent', 'ar') or {}
    except Exception:
        pass
    out = []
    for x in items:
        mm = rx.match(x)
        n = mm.group('n').strip()
        a = names.get(n) or ''
        if not a:
            try:
                from Translations.payslip_bi import COMPONENTS
                low = n.lower()
                a = next((ar_ for pat, ar_ in COMPONENTS if re.search(pat, low)), '')
            except Exception:
                a = ''
        out.append(f"{a or n} {mm.group('a')}")
    return '، '.join(out)


def localize_lines(lines):
    out = []
    for l in lines or []:
        x = dict(l)
        for k in ('label', 'basis'):
            if x.get(k):
                x[k] = localize(x[k])
        if x.get('calc'):
            x['calc'] = [localize(c) for c in x['calc']]
        if x.get('breakup'):   # v1.62.11 (EOS settings): the salary breakup, one line per month
            x['breakup'] = [{**r, 'label': localize(r.get('label') or '')} for r in x['breakup']]
        out.append(x)
    return out


HISTORY_LABEL = {'calculated': 'End of service calculated', 'recalculated': 'Calculated again', 'submit': 'Submitted to Finance',
                 'validate': 'Checked by Finance', 'approve': 'Approved', 'pay': 'Paid', 'return': 'Sent back to HR', 'cancel': 'Cancelled',
                 'line_added': 'Line added', 'line_removed': 'Line removed', 'asset': 'Asset decision', 'notice_waived': 'Notice waived',
                 'reset': 'Reset to draft', 'inputs': 'Entries changed', 'deleted': 'Draft deleted'}   # v1.62.11 (EOS settings)


def history_rows(st):
    """v1.62.0 EOS – the steps of the settlement, oldest first (made from the step fields for settlements of earlier versions)."""
    h = list(st.history or [])
    if not h:
        h = [{'action': 'calculated', 'by': person(st.created_by_id), 'at': st.created_at}]
        for a, uid, at in (('submit', st.submitted_by_id, st.submitted_at), ('validate', st.validated_by_id, st.validated_at),
                           ('approve', st.approved_by_id, st.approved_at), ('pay', st.paid_by_id, st.paid_at)):
            if at:
                h.append({'action': a, 'by': person(uid), 'at': at, 'note': (tr('Paid on {0:%d/%m/%Y}, reference {1}', st.paid_on, st.payment_ref)
                                                                             if a == 'pay' and st.paid_on else '')})
        return [{**x, 'label': tr(HISTORY_LABEL.get(x['action'], x['action']))} for x in h]
    out = []
    for i, x in enumerate(h):
        at = x.get('at')
        if i == len(h) - 1:
            at = st.last_action_at or (st.created_at if i == 0 else at)
        out.append({'action': x.get('action'), 'label': tr(HISTORY_LABEL.get(x.get('action'), x.get('action') or '')), 'by': x.get('by', ''),
                    'at': at, 'note': x.get('note', '')})
    from datetime import datetime as _dt
    def _t(v):
        try:
            return v if isinstance(v, _dt) else _dt.fromisoformat(str(v))
        except (TypeError, ValueError):
            return None
    for i in range(len(out) - 2, -1, -1):   # a step dated later than the next one (records made before their business date was set)
        a, b = _t(out[i]['at']), _t(out[i + 1]['at'])
        if a and b and a > b:
            out[i]['at'] = out[i + 1]['at']
    return out


# ------------------------------------------------------------------ v1.62.0 EOS – amount in words (AED / dirham, fils)
_ONES = ['', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen',
         'sixteen', 'seventeen', 'eighteen', 'nineteen']
_TENS = ['', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety']


def _en(n):
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ('-' + _ONES[n % 10] if n % 10 else '')
    if n < 1000:
        return _ONES[n // 100] + ' hundred' + (' and ' + _en(n % 100) if n % 100 else '')
    for div, word in ((10 ** 9, 'billion'), (10 ** 6, 'million'), (1000, 'thousand')):
        if n >= div:
            rest = n % div
            return _en(n // div) + ' ' + word + ((' and ' if rest < 100 else ' ') + _en(rest) if rest else '')
    return str(n)


_AR_ONES = ['', 'واحد', 'اثنان', 'ثلاثة', 'أربعة', 'خمسة', 'ستة', 'سبعة', 'ثمانية', 'تسعة', 'عشرة', 'أحد عشر', 'اثنا عشر', 'ثلاثة عشر', 'أربعة عشر',
            'خمسة عشر', 'ستة عشر', 'سبعة عشر', 'ثمانية عشر', 'تسعة عشر']
_AR_TENS = ['', '', 'عشرون', 'ثلاثون', 'أربعون', 'خمسون', 'ستون', 'سبعون', 'ثمانون', 'تسعون']
_AR_HUNDREDS = ['', 'مائة', 'مائتان', 'ثلاثمائة', 'أربعمائة', 'خمسمائة', 'ستمائة', 'سبعمائة', 'ثمانمائة', 'تسعمائة']


def _ar999(n):
    parts = []
    if n >= 100:
        parts.append(_AR_HUNDREDS[n // 100])
        n %= 100
    if n:
        if n < 20:
            parts.append(_AR_ONES[n])
        else:
            parts.append((_AR_ONES[n % 10] + ' و' if n % 10 else '') + _AR_TENS[n // 10])
    return ' و'.join(parts)


def _ar(n):
    if n == 0:
        return 'صفر'
    out = []
    for div, one, two, few, many in ((10 ** 6, 'مليون', 'مليونان', 'ملايين', 'مليون'), (1000, 'ألف', 'ألفان', 'آلاف', 'ألف')):
        if n >= div:
            k, n = n // div, n % div
            if k == 1:
                out.append(one)
            elif k == 2:
                out.append(two)
            elif 3 <= k <= 10:
                out.append(_ar999(k) + ' ' + few)
            else:
                out.append(_ar999(k) + ' ' + many)
    if n:
        out.append(_ar999(n))
    return ' و'.join(out)


def _company_cur():
    try:
        from CountryPack.services import company_currency_code
        return company_currency_code() or 'AED'
    except Exception:   # noqa: BLE001
        return 'AED'


# v1.106.13 (QA 11) the words of each currency: (one, many, fraction, parts in one, Arabic unit, Arabic fraction) – a Saudi final settlement,
# a Kuwaiti bank letter or an Indian invoice said "dirhams and fils"
WORD_CURRENCIES = {
    'AED': ('dirham', 'dirhams', 'fils', 100, 'درهم', 'فلس'), 'SAR': ('riyal', 'riyals', 'halalas', 100, 'ريال', 'هللة'),
    'QAR': ('riyal', 'riyals', 'dirhams', 100, 'ريال', 'درهم'), 'OMR': ('rial', 'rials', 'baisa', 1000, 'ريال', 'بيسة'),
    'KWD': ('dinar', 'dinars', 'fils', 1000, 'دينار', 'فلس'), 'BHD': ('dinar', 'dinars', 'fils', 1000, 'دينار', 'فلس'),
    'INR': ('rupee', 'rupees', 'paise', 100, 'روبية', 'بيسة'), 'USD': ('dollar', 'dollars', 'cents', 100, 'دولار', 'سنت'),
    'EUR': ('euro', 'euros', 'cents', 100, 'يورو', 'سنت'), 'GBP': ('pound', 'pounds', 'pence', 100, 'جنيه', 'بنس'),
}


def amount_words(v, lang=None, currency=None):
    """'Twenty-four thousand eight hundred and twelve dirhams and 23 fils' (Arabic when the reader's language is Arabic).
    v1.106.13: in the currency given, else the company's (riyals and halalas in Saudi Arabia, dinars and fils – 3 decimals – in Kuwait …)."""
    try:
        from Translations.i18n import current_lang
        lang = lang or current_lang()
    except Exception:
        lang = lang or 'en'
    cur = (currency or '').upper()
    if not cur:
        try:
            from CountryPack.services import company_currency_code
            cur = company_currency_code() or 'AED'
        except Exception:   # noqa: BLE001
            cur = 'AED'
    one, many, frac, parts, ar_unit, ar_frac = WORD_CURRENCIES.get(cur, WORD_CURRENCIES['AED'] if cur == 'AED' else (cur, cur, 'cents', 100, cur, ''))
    v = Decimal(str(v or 0)).quantize(Decimal('0.001') if parts == 1000 else Decimal('0.01'), rounding=ROUND_HALF_UP)
    neg = v < 0
    v = abs(v)
    whole = int(v)
    sub = int(((v - whole) * parts).to_integral_value(rounding=ROUND_HALF_UP))
    if str(lang).startswith('ar'):
        t = _ar(whole) + ' ' + ar_unit + (f' و{_ar(sub)} {ar_frac}' if sub and ar_frac else '') + ' فقط لا غير'
        return ('سالب ' if neg else '') + t
    t = (_en(whole) or 'zero') + (f' {one}' if whole == 1 else f' {many}') + (f' and {sub} {frac}' if sub else '') + ' only'
    t = ('minus ' if neg else '') + t
    return t[:1].upper() + t[1:]
