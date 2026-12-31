"""
UAE leave rules engine (v1.10.0): which policy an employee has, checks on a leave request, pay slabs,
the leave ledger, monthly accrual and the leave-year end.

UAE Federal Decree-Law 33 of 2021 (Labour Law) and Cabinet Resolution 1 of 2022 – the defaults in setup.py:
* Annual leave 30 days a year; nothing in the first 6 months, then 2 days a month until 1 year of service.
  Unused leave may be carried forward (half by default) and is paid at the end of service on basic wage.
* Sick leave 90 days a year after probation: 15 days full pay, 30 days half pay, 45 days unpaid; medical report.
* Maternity 60 days: 45 full pay, 15 half pay (+45 unpaid days for complications).
* Parental leave 5 working days within 6 months of the birth (both parents).
* Bereavement 5 days (spouse), 3 days (parent, child, sibling, grandchild, grandparent).
* Study leave 10 working days a year after 2 years of service.
* Hajj (unpaid, up to 30 days, once in service) and unpaid leave by agreement.
Every number is a policy line setting, so a company can give more than the law.
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import copy
import logging
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from Translations.i18n import tr  # v1.15.0 language packs: messages in the user's language

log = logging.getLogger(__name__)

import threading as _threading
_run = _threading.local()   # v1.26.0: per-run look-ups of the monthly accrual (see run_accrual)
M = apps.get_model
ACTIVE_STATUSES = ('pending', 'approved')
TAG = 'Leave rules'      # remark on attendance-calendar days written by the engine


def _models():
    from .models import EmployeeLeavePolicy, LeaveLedger, LeavePolicy, LeavePolicyLine
    return LeavePolicy, LeavePolicyLine, EmployeeLeavePolicy, LeaveLedger


def _lr():
    from . import leave_rules   # v1.65.0 (items 82–97)
    return leave_rules


def _eff():
    """v1.67.12 (effective, item 64): dated versions of the leave policy / leave type (PayrollPlus.effective), or None."""
    try:
        from PayrollPlus import effective
        return effective
    except Exception:   # pragma: no cover – PayrollPlus not installed
        return None


def dated_policy(p, on=None):
    """v1.67.12 (effective, item 64): the policy (and its lines) as in force on `on` (default: the rule day – the accrual month, the
    leave start, else today); the policy itself when it has no dated versions."""
    E = _eff()
    return E.as_of('leave_policy', p, on) if (E is not None and p is not None) else p


def dated_type(lt, on=None):
    """v1.67.12 (effective, item 64): the leave type (and its pay rules) as in force on `on`."""
    E = _eff()
    return E.as_of('leave_type', lt, on) if (E is not None and lt is not None) else lt


def policy_lines(p):
    """v1.67.12 (effective): the lines of the policy – of its dated version when `p` came from dated_policy()."""
    E = _eff()
    return E.children(p, 'lines') if E is not None else list(p.lines.all())


# ------------------------------------------------------------------ policy lookup
def managed_type_ids():
    """Leave types handled by an active policy (the old accrual / reset jobs skip them).
    v1.62.1: with the branch copies of those types (see twin_type) – the policy line covers them too."""
    _, Line, _, _ = _models()
    try:
        ids = set(Line.objects.filter(policy__active=True).values_list('leave_type_id', flat=True))
    except Exception:        # table not migrated yet
        return set()
    try:
        by_id, _, _ = _type_index()
        codes = {(by_id[j][0], by_id[j][1]) for j in ids if j in by_id and by_id[j][0] is not None and by_id[j][1]}
        names = {(by_id[j][0], by_id[j][2]) for j in ids if j in by_id and by_id[j][0] is not None and by_id[j][2]}
        for i, (b, c, n) in by_id.items():
            if i in ids or b is None:
                continue
            if any(cb != b and cc == c for cb, cc in codes) or any(nb != b and nn == n for nb, nn in names):
                ids.add(i)
    except Exception:
        log.exception('branch copies of the managed leave types')
    return ids


# ------------------------------------------------------------------ v1.62.1 branch copies of a leave type
# A company with several branches can have a copy of a leave type per branch ("Annual Leave" AL-GDI of the head office and
# "Annual Leave" AL-GDI of the Dubai branch – OrganisationManager/branch_setup.py copies them for a new branch). Policy
# lines name one leave type id, so before 1.62.1 the employees of the other branch earned their monthly leave on the head-office
# type they cannot request, and their requests on their own branch's type had no policy rule at all (no balance check,
# notice, first-year rule, pay slabs). A line now covers the copies of its type in the other branches: an employee gets the
# line on the copy of their own branch, unless the policy has a line of its own for that copy.
_req = _threading.local()   # v1.106.13 the leave-type index for one request (see _type_index)


def _forget_types(*args, **kwargs):
    _req.types = None


def _connect_type_signals():
    """the request scope starts empty, and a saved / deleted leave type is read again at once"""
    from django.core.signals import request_started
    from django.db.models.signals import post_save, post_delete
    request_started.connect(_forget_types, dispatch_uid='zeo_leave_types_request')
    lt = M('calendars', 'leave_type')
    post_save.connect(_forget_types, sender=lt, dispatch_uid='zeo_leave_types_save')
    post_delete.connect(_forget_types, sender=lt, dispatch_uid='zeo_leave_types_delete')


def _type_index():
    """({id: (branch_id, code, name)}, {(branch_id, code): id}, {(branch_id, name): id}) – code and name lower case.
    v1.106.13 read once per request and company (at most 5 s old, for Celery): it was read again for every policy line of every
    employee – the leave reports ran a query per line (989 of 1,362 queries of "Unpaid leave" for 15 employees)."""
    cached = getattr(_run, 'types', None)
    if cached is not None:
        return cached
    import time as _t
    from django.db import connection as _c
    hit = getattr(_req, 'types', None)
    if hit is not None and hit[0] == getattr(_c, 'schema_name', '') and _t.monotonic() - hit[1] < 5:
        return hit[2]
    v = _type_index_read()
    _req.types = (getattr(_c, 'schema_name', ''), _t.monotonic(), v)
    return v


def _type_index_read():
    by_id, by_code, by_name = {}, {}, {}
    for i, b, c, n in M('calendars', 'leave_type').objects.values_list('id', 'branch_id', 'code', 'name').order_by('id'):
        c, n = (c or '').strip().lower(), (n or '').strip().lower()
        by_id[i] = (b, c, n)
        if c:
            by_code.setdefault((b, c), i)
        if n:
            by_name.setdefault((b, n), i)
    return by_id, by_code, by_name


def twin_type(lt_id, branch_id):
    """The copy of leave type `lt_id` in branch `branch_id` (same code, else same name), or None – also when the type is
    company-wide or already of that branch."""
    by_id, by_code, by_name = _type_index()
    me = by_id.get(lt_id)
    if not me or me[0] is None or branch_id is None or me[0] == branch_id:
        return None
    return by_code.get((branch_id, me[1])) or by_name.get((branch_id, me[2]))


def emp_lines(emp, p, lines=None):
    """The policy lines as they apply to this employee: a line whose leave type belongs to another branch is given on the
    copy of the employee's branch (a copy of the line object with that leave_type_id, never saved; `_twin_of` = the line's
    own type); it is left out when the policy has a line of its own for that copy. Lines without a copy stay as they are."""
    allp = policy_lines(p)   # v1.67.12 (effective): the lines of the dated version
    own = {l.leave_type_id for l in allp}
    out = []
    for l in (allp if lines is None else lines):
        tw = twin_type(l.leave_type_id, getattr(emp, 'emp_branch_id_id', None))
        if tw is None:
            out.append(l)
        elif tw not in own:
            c = copy.copy(l)
            c._twin_of = l.leave_type_id
            c.leave_type_id = tw
            out.append(c)
    return out


def _run_maps():
    """v1.26.0 – policies, overrides and lines read once for a whole accrual run (policy_for ran 2–3 queries and
    p.lines.all() one more for every employee: 1,001 lines took ~29 s to preview and ~90 s to credit)."""
    Policy, _, EmpPolicy, _ = _models()
    pols = list(Policy.objects.filter(active=True).prefetch_related('lines').order_by('id'))
    by_id = {p.pk: p for p in pols}
    over = {}
    for o in EmpPolicy.objects.filter(policy__active=True).select_related('policy'):
        over.setdefault(o.employee_id, by_id.get(o.policy_id, o.policy))
    by_cat = {}
    for p in pols:
        for c in (p.category_ids or []):
            by_cat.setdefault(c, p)
    default = next((p for p in pols if p.is_default), None)
    return {'over': over, 'by_cat': by_cat, 'default': default}


def policy_for(emp):
    Policy, _, EmpPolicy, _ = _models()
    if emp is None:
        return None
    return dated_policy(_policy_for(emp))   # v1.67.12 (effective, item 64): as in force on the rule day


def _policy_for(emp):
    Policy, _, EmpPolicy, _ = _models()
    maps = getattr(_run, 'maps', None)
    if maps is not None:
        return maps['over'].get(emp.pk) or (maps['by_cat'].get(emp.emp_ctgry_id_id) if emp.emp_ctgry_id_id else None) or maps['default']
    o = EmpPolicy.objects.filter(employee_id=emp.pk, policy__active=True).select_related('policy').first()
    if o:
        return o.policy
    cat = emp.emp_ctgry_id_id
    if cat:
        for p in Policy.objects.filter(active=True):
            if cat in (p.category_ids or []):
                return p
    return Policy.objects.filter(active=True, is_default=True).first()


def line_for(emp, leave_type_id):
    p = policy_for(emp)
    if p is None:
        return None
    line = next((l for l in policy_lines(p) if l.leave_type_id == leave_type_id), None)   # v1.67.12 (effective): the dated lines
    if line is None:   # v1.62.1: the employee's branch copy of a type the policy has
        line = next((l for l in emp_lines(emp, p) if l.leave_type_id == leave_type_id), None)
    return line


def no_running_balance(emp, leave_type_id):
    """v1.67.19: the employee's policy line of the type earns nothing (Per event / No balance) – the type has no running balance;
    the days taken only count against the limits per request / year. The balance screens show "–" instead of a negative number."""
    try:
        line = line_for(emp, leave_type_id)
        return bool(line is not None and getattr(line, 'accrual', '') in ('per_event', 'none'))
    except Exception:   # noqa: BLE001
        return False


def months_of_service(emp, on):
    j = emp.emp_joined_date
    if not j or on < j:
        return 0
    m = (on.year - j.year) * 12 + (on.month - j.month)
    # v1.62.4 (item 66): the last day of a short month completes the month for a joiner on the 29th–31st (joined 31/03: 6 months
    # on 30/09) – before, 30/09 gave 5 and 31/10 gave 7, so the 6-month point (12-day first-year lump) was never reached
    import calendar as _cal
    if on.day < min(j.day, _cal.monthrange(on.year, on.month)[1]):
        m -= 1
    return max(m, 0)


def months_completed(emp, on):
    """v1.107.2 (QA): months of service completed by the END of day `on` (a month end of the accrual). months_of_service counts
    whole months up to the START of `on`, so a joiner on the 1st reached 6 months one month late: joined 01/01/2025 got the 12-day
    first-year credit on 31/07 instead of 30/06 and 2 days instead of 2.5 for January 2026 (joined 31/03 already reached 6 on 30/09)."""
    j = emp.emp_joined_date
    if not j or on < j:
        return 0
    return months_of_service(emp, on + timedelta(days=1))


def leave_year(policy, d, emp=None):
    if emp is not None and getattr(policy, 'year_basis', 'month') == 'joining' and getattr(emp, 'emp_joined_date', None):
        return joining_year(emp.emp_joined_date, d)   # v1.73.8 – the employee's own leave year from the joining date
    start_month = getattr(policy, 'leave_year_start', 1) or 1
    y = d.year if d.month >= start_month else d.year - 1
    start = date(y, start_month, 1)
    end = date(y + 1, start_month, 1) - timedelta(days=1)
    return start, end


def _anniv(j, y):
    try:
        return j.replace(year=y)
    except ValueError:   # joined on 29 February
        return date(y, 3, 1)


def joining_year(j, d):
    """v1.73.8 – the leave year running from the joining date's day and month that holds d."""
    s = _anniv(j, d.year)
    if s > d:
        s = _anniv(j, d.year - 1)
    return s, _anniv(j, s.year + 1) - timedelta(days=1)


# ------------------------------------------------------------------ counting days
def _weekend_days(emp, day=None):
    # v1.62.6 (item 22): the one weekend rule (calendars/workdays.py – most specific assignment wins, category counted)
    from calendars.workdays import weekend_names
    return {n.lower() for n in weekend_names(emp, day)}


def _holidays(emp):
    from calendars.utils import get_employee_holiday_calendar
    h = get_employee_holiday_calendar(emp)
    if not h:
        return set()
    out = set()
    for x in h.holiday_list.all():
        s = x.start_date
        e = getattr(x, 'end_date', None) or s
        while s <= e:
            out.add(s)
            s += timedelta(days=1)
    return out


def _shift_days(emp, a, b):
    """v1.12.0: working days from the shift planner (published roster > shift change > shift pattern); days without
    shift information fall back to the weekend calendar + holidays inside the planner.
    v1.62.6 (item 22): always the one resolver calendars/workdays.py (also without the shift planner: weekend calendar with
    the most specific assignment, then public holidays) – never None."""
    from calendars.workdays import working_days as _wd
    return set(_wd(emp, a, b))


def leave_days(emp, start, end, mode, half=False):
    """Days a leave counts: every calendar day, or working days only (no weekends / public holidays / roster days off)."""
    if half:
        return 0.5
    if mode != 'working':
        return float((end - start).days + 1)
    sd = _shift_days(emp, start, end)
    if sd is not None:
        return float(len(sd))
    wk, hol = _weekend_days(emp), _holidays(emp)
    n, d = 0, start
    while d <= end:
        if d.strftime('%A').lower() not in wk and d not in hol:
            n += 1
        d += timedelta(days=1)
    return float(n)


def count_mode(req):
    """Policy's way of counting days for this request, or None (then the leave type's own setting applies)."""
    try:
        line = line_for(req.employee, req.leave_type_id)
    except Exception:
        return None
    return line.count_days if line else None


# ------------------------------------------------------------------ balances
def balance_row(emp_id, lt_id):
    B = M('calendars', 'emp_leave_balance')
    b, _ = B.objects.get_or_create(employee_id=emp_id, leave_type_id=lt_id, defaults={'balance': 0, 'openings': 0})
    if b.balance is None:
        b.balance = 0
        b.save(update_fields=['balance'])
    return b


def post(emp_id, lt_id, d, kind, days, ref=None, note='', user_id=None, move_balance=False):
    """One ledger line; optionally move the balance too (accrual, opening, encashment – the leave request moves its own)."""
    _, _, _, Ledger = _models()
    row = Ledger.objects.create(employee_id=emp_id, leave_type_id=lt_id, date=d, kind=kind, days=round(float(days), 2),
                          ref_model=ref._meta.label if ref is not None else '', ref_id=ref.pk if ref is not None else None,
                          note=note[:255], created_by_id=user_id)
    if move_balance:
        b = balance_row(emp_id, lt_id)
        b.balance = round(float(b.balance or 0) + float(days), 2)
        b._lp_ledger = True   # v1.62.4 (item 79): the ledger line is written – the balance guard (signals.py) adds nothing
        b.save(update_fields=['balance', 'updated_at'])
    return row


def balance_as_of(emp_id, lt_id, d):
    _, _, _, Ledger = _models()
    return round(Ledger.objects.filter(employee_id=emp_id, leave_type_id=lt_id, date__lte=d).aggregate(s=Sum('days'))['s'] or 0, 2)


def _days_of(r):
    return float(r.approved_days or r.applied_days or r.number_of_days or 0) if r.status == 'approved' else float(r.applied_days or r.number_of_days or 0)


def used_in(emp_id, lt_id, start, end, exclude_id=None, statuses=ACTIVE_STATUSES):
    LR = M('calendars', 'employee_leave_request')
    qs = LR.objects.filter(employee_id=emp_id, leave_type_id=lt_id, status__in=statuses, start_date__gte=start, start_date__lte=end)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return round(sum(_days_of(r) for r in qs), 2)


# ------------------------------------------------------------------ checks on a request
def leave_type_problems(req):
    """Rules set on the leave type itself (Leave types screen), for every leave type with or without a policy."""
    out, emp, lt = [], req.employee, req.leave_type
    if lt.valid_from and req.start_date < lt.valid_from:
        out.append(f'{lt.name} can be taken from {lt.valid_from:%d/%m/%Y}.')
    if lt.valid_to and req.end_date > lt.valid_to:
        out.append(f'{lt.name} can be taken until {lt.valid_to:%d/%m/%Y}.')
    crit = list(M('calendars', 'applicablity_critirea').objects.filter(leave_type=lt).prefetch_related('branch', 'department', 'designation', 'role'))
    if crit:
        def fits(c):
            if c.gender and c.gender != 'B' and (emp.emp_gender or '') != c.gender:
                return False
            for rel, val in ((c.branch, emp.emp_branch_id_id), (c.department, emp.emp_dept_id_id),
                             (c.designation, emp.emp_desgntn_id_id), (c.role, emp.emp_ctgry_id_id)):
                ids = {x.pk for x in rel.all()}
                if ids and val not in ids:
                    return False
            return True
        if not any(fits(c) for c in crit):
            out.append(f'{lt.name} does not apply to {emp.emp_first_name} (see the leave type\'s applicability: gender, branch, department, designation, category).')
    else:   # v1.67.5 (bugs) L5: the gender rule of the type (policy line, or maternity = women) also without a policy line for the employee
        from calendars.utils import leave_gender
        g = leave_gender(lt)
        if g and (emp.emp_gender or '').upper()[:1] != g:
            out.append(tr('{0} is only for {1} employees.', lt.name, tr('female') if g == "F" else tr('male')))
    return out


def validate_request(req):
    """Raise ValidationError with every rule the request breaks. Runs when a request is created or its dates / type change.
    v1.67.12 (effective, item 64): the policy and leave type as in force on the leave's first day."""
    with _rules_day(getattr(req, 'start_date', None)):
        return _validate_request(req)


def _validate_request(req):
    errors = []
    emp, lt = req.employee, dated_type(req.leave_type)
    if req.end_date < req.start_date:
        raise ValidationError(tr('The end date is before the start date.'))
    LR = M('calendars', 'employee_leave_request')
    clash = LR.objects.filter(employee=emp, status__in=ACTIVE_STATUSES, start_date__lte=req.end_date, end_date__gte=req.start_date)
    if req.pk:
        clash = clash.exclude(pk=req.pk)
    c = clash.select_related('leave_type').first()
    if c:
        errors.append(tr('{0} already has {1} {2} from {3:%d/%m/%Y} to {4:%d/%m/%Y} ({5}).', emp.emp_first_name, c.leave_type.name, c.document_number or "", c.start_date, c.end_date, c.status))
    errors += leave_type_problems(req)
    try:   # v1.51.0 blackout periods that block leave
        from .conflicts import blackout_errors
        errors += blackout_errors(req)
    except Exception:
        pass
    errors += request_day_problems(req)   # v1.62.4 (items 71, 77, 81): last working day, no working day, short leave in hours
    line = line_for(emp, lt.pk)
    try:   # v1.65.0 (items 82, 91, 92, 97): birth date and window, HR-confirmed eligibility, document above N days, notice period
        _d = float(req.applied_days or 0) if is_hourly(lt) else float(req.calculate_leave_days())
        errors += _lr().request_problems(req, line, _d)
    except ValidationError:
        raise
    except Exception:
        log.exception('v1.65.0 leave rules')
    if line is None:
        if errors:
            raise ValidationError(errors)
        return
    policy = line.policy
    today = _zt_today()
    hourly = is_hourly(lt)   # v1.62.4 (item 81): a type counted in hours – the request's hours, not days
    days = float(req.applied_days or 0) if hourly else leave_days(emp, req.start_date, req.end_date, line.count_days, bool(req.dis_half_day))
    _sp = None if hourly else _lr().special_days(emp, lt, line, req.start_date, req.end_date, bool(req.dis_half_day))
    if _sp is not None:   # v1.65.0 (items 86, 87): sandwich rule / calendar days except public holidays
        days = float(len(_sp))
    if line.gender != 'B' and (emp.emp_gender or '') != line.gender:
        _gm = tr('{0} is only for {1} employees.', lt.name, tr('female') if line.gender == "F" else tr('male'))   # v1.67.5 (bugs): the word translated too
        if _gm not in errors:   # v1.67.5 (bugs): not twice when the type's own rule said it already
            errors.append(_gm)
    svc = months_of_service(emp, req.start_date)
    if line.min_service_months and svc < line.min_service_months:
        errors.append(tr('{0} needs {1} months of service; {2} will have {3} on {4:%d/%m/%Y}.', lt.name, line.min_service_months, emp.emp_first_name, svc, req.start_date))
    if line.first_year_uae and svc < 6:
        # v1.107.10 (manual entry QA) "will have 1 months" – one month in the singular, and the day it is counted on
        errors.append(tr('{0} can be taken after 6 months of service (UAE Labour Law); {1} will have 1 month on {2:%d/%m/%Y}.', lt.name, emp.emp_first_name, req.start_date) if svc == 1
                      else tr('{0} can be taken after 6 months of service (UAE Labour Law); {1} will have {2} months on {3:%d/%m/%Y}.', lt.name, emp.emp_first_name, svc, req.start_date))
    conf = emp.emp_date_of_confirmation
    if line.after_probation and conf and req.start_date < conf:
        errors.append(tr('{0} is available after probation ({1:%d/%m/%Y}). During probation use unpaid leave.', lt.name, conf))
    # v1.18.0: the notice period is for the employee's own requests; HR entering leave on the employee's behalf (emergency
    # leave, leave taken before it was recorded) was refused with "must be requested 14 days in advance"
    by_hr = bool(getattr(req, 'created_by_id', None)) and req.created_by_id != getattr(emp, 'users_id', None)
    # v1.62.4 (item 70): the notice applies when the start date is moved too – editing the dates of a request made in time
    # (or of an old one) to start sooner skipped the check, which ran on new requests only
    was_start = LR.objects.filter(pk=req.pk).values_list('start_date', flat=True).first() if req.pk else None
    fresh = req.pk is None or was_start is None or was_start != req.start_date
    if fresh and _lr().is_extension(req) and _lr().settings().extension_skips_notice:
        fresh = False   # v1.65.0 (item 84): an extension of an approved leave is asked while away – no notice
    if line.notice_days and fresh and not by_hr and (req.start_date - today).days < line.notice_days:
        if req.start_date < today:   # v1.86.1 (BUG-008): leave already taken – say so (the "from" date read as the system date)
            errors.append(tr('{0} from {1:%d/%m/%Y} is in the past: an employee asks for {0} {2} days in advance (the earliest start today is {3:%d/%m/%Y}). '
                             'Leave already taken is recorded by HR.', lt.name, req.start_date, line.notice_days, today + timedelta(days=line.notice_days)))
        else:
            errors.append(tr('{0} must be requested {1} days in advance (from {2:%d/%m/%Y}).', lt.name, line.notice_days, today + timedelta(days=line.notice_days)))
    if line.max_per_request and days > line.max_per_request:
        errors.append(tr('{0} is at most {1:g} days per request; this request is {2:g} days.', lt.name, line.max_per_request, days))
    try:   # v1.73.8 – more rules (window, in a row, gap, how often, not next to, who, restricted holidays)
        from . import more as _more
        errors += _more.request_problems(req, line, days, by_hr=by_hr, today=today)
    except Exception:
        log.exception('v1.73.8 more leave rules')
    y0, y1 = leave_year(policy, req.start_date, emp)
    if line.max_per_year and not _lr().skip_year_limit(req):   # v1.65.0 (item 82): with the birth rule the days are per birth
        used = used_in(emp.pk, lt.pk, y0, y1, exclude_id=req.pk)
        if used + days > line.max_per_year:
            errors.append(tr('{0} is at most {1:g} days a leave year; {2:g} already taken or requested, {3:g} left.', lt.name, line.max_per_year, used, max(line.max_per_year - used, 0)))
    if line.max_times_in_service:
        n = LR.objects.filter(employee=emp, leave_type=lt, status__in=ACTIVE_STATUSES).exclude(pk=req.pk).count()
        if n >= line.max_times_in_service:
            errors.append(tr('{0} can be taken {1} time(s) in service; already taken.', lt.name, line.max_times_in_service))
    if _lr().document_needed(req, line, days) and not req.lv_document:   # v1.65.0 (item 92): only above N days when the type says so
        errors.append(tr('{0} needs a supporting document (e.g. medical report, certificate) – attach it to the request.', lt.name))
    if line.accrual in ('monthly', 'yearly', 'earned') and lt.type != 'unpaid' and (line.allow_negative or lt.negative):
        errors += negative_limit_problems(emp, lt, req, days, hourly, line)   # v1.67.12 (effective, item 62): the limit below zero, when set
    _lop = False
    try:
        from . import more as _more
        _lop = _more.exceed_lop(line) and not hourly
    except Exception:
        pass
    if line.accrual in ('monthly', 'yearly', 'earned') and lt.type != 'unpaid' and not (line.allow_negative or lt.negative) and not _lop:
        bal = float(balance_row(emp.pk, lt.pk).balance or 0)
        if req.start_date and req.start_date < today:   # v1.106.9 (bulk test gap 10): leave in the past – only what was earned by then
            bal = min(bal, balance_on(emp.pk, lt.pk, req.start_date))
        if _lr().allow_projected(lt) and not hourly:   # v1.65.0 (item 88): the days earned before the leave starts count
            bal = round(bal + _lr().projected_extra(emp, line, req.start_date), 2)
        pending = used_in(emp.pk, lt.pk, date(1900, 1, 1), date(2999, 12, 31), exclude_id=req.pk, statuses=('pending',))
        if hourly and days > bal - pending + 1e-9:   # v1.62.4 (item 81): the balance of an hourly type is in hours
            errors.append(tr('Not enough {0}: {1:g} hours left (balance {2:g} hours, {3:g} hours waiting for approval), this request {4:g} hours.',
                             lt.name, max(bal - pending, 0), bal, pending, days))
        elif days > bal - pending + 1e-9:
            errors.append(tr('Not enough {0}: balance {1:g} days', lt.name, bal) + (tr(' (projected to {0:%d/%m/%Y})', req.start_date) if _lr().allow_projected(lt) else '') + (tr(', {0:g} days waiting for approval', pending) if pending else '') + tr(', this request {0:g} days.', days))
    if errors:
        raise ValidationError(errors)


def negative_limit(lt, line=None):
    """v1.67.12 (effective, item 62): how far below zero the balance of this leave type may go (None = no limit, as before) – the
    leave type rule (Leave › Setup › Leave rules) of the type or of its head-office copy.
    v1.87.0 (#201): the policy line holds it ("At most below zero"); the type rule only until the old settings are moved."""
    try:
        from . import more as _m
        v = _m.of(line).get('negative_limit') if line is not None else None
        if v is not None:
            return max(float(v), 0.0)
    except Exception:   # noqa: BLE001
        pass
    try:
        r = _lr().rule_for(lt)
        v = getattr(r, 'negative_limit', None) if r is not None else None
        return None if v is None else max(float(v), 0.0)
    except Exception:
        return None


def negative_limit_problems(emp, lt, req, days, hourly=False, line=None):
    lim = negative_limit(lt, line)
    if lim is None:
        return []
    bal = float(balance_row(emp.pk, lt.pk).balance or 0)
    pending = used_in(emp.pk, lt.pk, date(1900, 1, 1), date(2999, 12, 31), exclude_id=req.pk, statuses=('pending',))
    after = round(bal - pending - days, 2)
    if after < -lim - 1e-9:
        unit = tr('hours') if hourly else tr('days')
        return [tr('{0} may go at most {1:g} {2} below zero: balance {3:g}, waiting for approval {4:g}, this request {5:g} – the balance would be {6:g}.',
                   lt.name, lim, unit, bal, pending, days, after)]
    return []


# ------------------------------------------------------------------ v1.62.4 leave request checks (items 71, 77, 81)
SHORT_LEAVE_MAX_HOURS = 8.0
SHORT_LEAVE_MIN_HOURS = 0.5   # v1.73.1 (ESS test B15) the request form says minimum 0.5


def is_hourly(lt):
    """v1.62.4 (item 81): a leave type counted in hours (Short Leave (hours)): its balance, request and ledger are hours."""
    return getattr(lt, 'unit', 'days') == 'hours'


def request_day_problems(req):
    """v1.62.4: rules on the days of a request, for every leave type (with or without a policy line).
    * item 71 – no leave after the employee's last working day (resignation / termination not rejected): the days after it are
      not employment days (the final settlement pays the unused balance instead); before, such leave was approved and the
      settlement gave back only leave that started after the last day.
    * item 77 – a request with no working day in it (a half day / days on a weekend or public holiday) was accepted with 0 days.
    * item 81 – short leave in hours: one day, a working day, more than 0 and at most 8 hours."""
    out, emp, lt = [], req.employee, req.leave_type
    lwd = exit_date(emp, approved_only=True)
    if lwd and req.end_date > lwd:
        out.append(tr("{0}'s last working day is {1:%d/%m/%Y}: leave cannot go past it (unused leave is paid in the final settlement).",
                      emp.emp_first_name, lwd))
    if is_hourly(lt):
        hrs = float(req.applied_days or 0)
        if req.start_date != req.end_date:
            out.append(tr('Short leave in hours is for one day: the start and end dates must be the same.'))
        elif hrs < SHORT_LEAVE_MIN_HOURS or hrs > SHORT_LEAVE_MAX_HOURS:   # v1.73.1 (ESS test B15): 0.25 h was accepted
            out.append(tr('Give the hours of the short leave: at least {0:g} and at most {1:g}.', SHORT_LEAVE_MIN_HOURS, SHORT_LEAVE_MAX_HOURS))
        elif not scheduled_days(emp, req.start_date, req.start_date):
            out.append(tr('{0:%d/%m/%Y} is not a working day: short leave is taken on a working day.', req.start_date))
        return out
    if req.dis_half_day and not scheduled_days(emp, req.start_date, req.start_date):   # half a day off on a day off: nothing to take
        out.append(tr('{0:%d/%m/%Y} is not a working day (weekend / public holiday): a half day is taken on a working day.', req.start_date))
        return out
    try:
        n = float(req.calculate_leave_days())   # the days the request takes, counted as the model counts them
    except Exception:
        n = None
    if n is not None and n > 0 and not scheduled_days(emp, req.start_date, req.end_date):
        # v1.73.1 (ESS test B4) a policy that counts calendar days took a Saturday–Sunday leave as 2 days although nothing is
        # taken off work – a request made only of days off is refused whatever the counting
        n = 0
    if n is not None and n <= 0:
        out.append(tr('There is no working day from {0:%d/%m/%Y} to {1:%d/%m/%Y} (weekend / public holiday): the request would take 0 days.',
                      req.start_date, req.end_date))
    return out


# ------------------------------------------------------------------ pay slabs → attendance calendar → payroll
def slabs_for(emp, lt):
    line = line_for(emp, lt.pk)
    if line and line.pay_slabs:
        return [(float(d), float(p)) for d, p in line.pay_slabs]
    lt = dated_type(lt)   # v1.67.12 (effective, item 64): the type's pay rules as in force on the rule day
    if getattr(lt, 'enable_leave_pay_rule', False):
        E = _eff()
        rules = E.children(lt, 'pay_rules', lambda: lt.pay_rules.all()) if E is not None else list(lt.pay_rules.all())
        return [(float(r.days), float(r.pay_percentage)) for r in sorted(rules, key=lambda r: (r.sequence, r.pk or 0))]
    return []


# v1.62.2 (item 49): sick / maternity pay steps from all approved days of the leave year in date order, split at the year end
def _req_days(req, line=None):
    """The days of a request that count (working days only when the policy / leave type counts working days)."""
    emp, lt = req.employee, req.leave_type
    _sp = _lr().special_days(emp, lt, line, req.start_date, req.end_date, bool(req.dis_half_day))
    if _sp is not None:   # v1.65.0 (items 86, 87)
        return _sp
    if line:
        mode = line.count_days
        skip_wk = skip_hol = mode == 'working'
    else:
        # v1.106.15 fix (QA 15 retest, holidays): without a policy line the leave type's two switches decide, as the leave screen
        # counts (employee_leave_request.calculate_leave_days). Before, "include holiday" was ignored: weekends off + holidays on
        # paid 2 of 4 days, weekends on + holidays off paid 7 of 5.
        skip_wk, skip_hol = not lt.include_weekend, not lt.include_holiday
    if skip_wk and skip_hol:
        mode = 'working'
    wk = _weekend_days(emp) if skip_wk else set()
    hol = _holidays(emp) if (skip_wk or skip_hol) else set()
    sd = _shift_days(emp, req.start_date, req.end_date) if skip_wk else None
    days = []
    d = req.start_date
    while d <= req.end_date:
        if skip_wk and skip_hol:
            ok = d in sd if sd is not None else (d.strftime('%A').lower() not in wk and d not in hol)
        elif skip_wk:   # weekends off, holidays counted
            ok = (d in sd or d in hol) if sd is not None else d.strftime('%A').lower() not in wk
        elif skip_hol:  # every day but public holidays
            ok = d not in hol
        else:
            ok = True
        if ok:
            days.append(d)
        d += timedelta(days=1)
    return days


def _year_of(policy, d, emp=None):
    return leave_year(policy, d, emp) if policy else (date(d.year, 1, 1), date(d.year, 12, 31))


def year_split(emp, lt, y0, y1, extra=None):
    """v1.62.2 (item 49): {(request id, day): (paid fraction, unit)} for every approved day of this leave type in the leave year
    y0–y1, the pay slabs given in date order over ALL approved days of the year – before, each request counted only the
    requests that started before it when it was approved (out-of-order approvals, cancellations and requests crossing the
    leave year gave the wrong steps). `extra` = a request not approved yet (preview / being approved) counted with the others."""
    line = line_for(emp, lt.pk)
    slabs = slabs_for(emp, lt)
    LR = M('calendars', 'employee_leave_request')
    reqs = {r.pk: r for r in LR.objects.filter(employee=emp, leave_type=lt, status='approved', start_date__lte=y1, end_date__gte=y0)}
    if extra is not None:
        reqs[extra.pk] = extra
    items = []
    for r in reqs.values():
        unit = 0.5 if r.dis_half_day else 1.0
        for d in approved_and_rest(r, _req_days(r, line))[0]:   # v1.62.4 (item 67): days not approved take no pay step
            if y0 <= d <= y1:
                items.append((d, r.pk or 0, unit))
    items.sort()
    out, used = {}, 0.0
    for d, pk, unit in items:
        if lt.type == 'unpaid':
            pct = 0.0
        elif not slabs:
            pct = 100.0
        else:
            pct, edge = 0.0, 0.0
            for n, p in slabs:
                edge += n
                if used < edge:
                    pct = p
                    break
        out[(pk, d)] = (pct / 100.0, unit)
        used += unit
    return out


def paid_split(req):
    """[(day, paid fraction of the day, unit)] for an approved request: unpaid types 0 %, pay slabs by the days taken this leave year.
    v1.62.2 (item 49): the steps come from all approved days of the leave year in date order (year_split), and a request
    crossing the leave-year end is split at the boundary (the days of the new year start the new year's steps)."""
    emp, lt = req.employee, req.leave_type
    if is_hourly(lt):   # v1.62.4 (item 81): short leave in hours is not a leave day (AttendancePlus covers its late / early minutes)
        return []
    line = line_for(emp, lt.pk)
    days, rest = approved_and_rest(req, _req_days(req, line))   # v1.62.4 (item 67)
    unit = 0.5 if req.dis_half_day else 1.0
    tail = [(d, 0.0, unit) for d in rest]   # v1.62.4 (item 67): days the approver did not approve – unpaid
    from .occasions import apply_pay as _gp   # v1.87.0 (#202): days from a grant paid / unpaid other than the leave type
    if lt.type == 'unpaid':
        return _gp(req, [(d, 0.0, unit) for d in days]) + tail
    slabs = slabs_for(emp, lt)
    if not slabs:
        return _gp(req, [(d, 1.0, unit) for d in days]) + tail
    policy = line.policy if line else None
    out, years = [], {}
    for d in days:
        y = _year_of(policy, d, emp)
        if y not in years:
            years[y] = year_split(emp, lt, y[0], y[1], extra=req)
        paid, u = years[y].get((req.pk or 0, d), (1.0, unit))
        out.append((d, paid, u))
    return _gp(req, out) + tail


def approved_and_rest(req, days):
    """v1.62.4 (item 67): (days approved, days not approved) of a request, in date order. The approver may approve fewer days
    than asked (Leave approvals › approved days): the balance and the leave ledger take the approved days, so the first approved
    days of the request are leave and the rest of its days are written to the attendance calendar as unpaid (100 % unpaid) –
    before, all days were leave with full pay (5 days paid for 3 taken from the balance)."""
    if req.status != 'approved' or is_hourly(getattr(req, 'leave_type', None)):
        return list(days), []
    ok = float(req.approved_days or 0)
    asked = float(req.applied_days or req.number_of_days or 0)
    if ok <= 0 and req.approved_days is not None and asked > 0:
        try:   # v1.73.8 – no balance left and the type takes the days over the balance as unpaid: all days unpaid
            from .more import lop_of
            if lop_of(req):
                return [], list(days)
        except Exception:
            pass
    if ok <= 0 or ok >= asked - 1e-9:
        return list(days), []
    unit = 0.5 if req.dis_half_day else 1.0
    keep, n = [], 0.0
    for d in days:
        if n + unit > ok + 1e-9:
            break
        keep.append(d)
        n += unit
    return keep, list(days)[len(keep):]


def resync_year(req, user_id=None):
    """v1.62.2 (item 49): after a request with pay slabs is approved or cancelled, the other approved requests of the same
    leave type in the same leave year(s) are written again into the attendance calendar – their steps may have moved."""
    emp, lt = req.employee, req.leave_type
    if lt.type == 'unpaid' or not slabs_for(emp, lt):
        return 0
    line = line_for(emp, lt.pk)
    policy = line.policy if line else None
    a, b = _year_of(policy, req.start_date, emp), _year_of(policy, req.end_date, emp)
    LR = M('calendars', 'employee_leave_request')
    n = 0
    for r in LR.objects.filter(employee=emp, leave_type=lt, status='approved', start_date__lte=b[1], end_date__gte=a[0]).exclude(pk=req.pk):
        sync_calendar(r, approved=True)
        n += 1
    return n


def sync_calendar(req, approved=True):
    """Write the leave days into the attendance calendar with their unpaid part, so payroll deducts them."""
    AC = M('calendars', 'AttendanceCalendar')
    if not approved:
        AC.objects.filter(employee=req.employee, date__range=(req.start_date, req.end_date), is_manual=False,
                          remarks__startswith=TAG, leave_type=req.leave_type).delete()
        return []
    out = []
    for d, paid, unit in paid_split(req):
        if AC.objects.filter(employee=req.employee, date=d, is_manual=True).exists():
            continue
        unpaid = round(unit * (1 - paid), 2)
        AC.objects.update_or_create(employee=req.employee, date=d, defaults={
            'status': 'Leave', 'leave_type': req.leave_type, 'is_half_day': unit < 1, 'half_day_period': req.half_day_period,
            'unpaid_fraction': Decimal(str(unpaid)), 'remarks': f'{TAG}: {req.document_number} – {int(paid * 100)}% pay'})
        out.append((d, paid))
    return out


# ------------------------------------------------------------------ accrual and leave-year end
def _only(qs):
    """v1.107.2: a run for some employees only (backfill_employee) – every other employee is left alone."""
    ids = getattr(_run, 'only', None)
    return qs.filter(pk__in=ids) if ids is not None else qs


def _active_employees():
    return _only(M('EmpManagement', 'emp_master').objects.filter(is_active=True).select_related('emp_ctgry_id'))


def exit_date(emp, approved_only=False):
    """Last working day from the employee's resignation / termination (not rejected), if any.
    v1.73.1 (ESS test B5) approved_only: only an approved resignation / termination (the leave request check) – a resignation the
    employee had only sent, and nobody had approved, already refused every leave after its last working day."""
    exits = None if approved_only else getattr(_run, 'exits', None)
    if exits is not None:
        lwd = exits.get(emp.pk)
    else:
        try:
            R = M('EmpManagement', 'EmployeeResignation')
            qs = R.objects.filter(employee=emp).exclude(status__iexact='rejected').exclude(status__iexact='cancelled')
            if approved_only:
                qs = qs.filter(status__iexact='approved')
            r = qs.order_by('-last_working_date').first()
            lwd = r.last_working_date if r else None
        except Exception:
            return None
    # v1.62.4 (item 72): a resignation of an earlier employment (last working day before the current joining date – re-hired)
    # does not end this employment; before, a re-hired employee earned nothing (0 instead of 2.5 a month)
    if lwd and emp.emp_joined_date and lwd < emp.emp_joined_date:
        return None
    return lwd


def _accrual_employees(m_start):
    """Active employees, plus those who left during the month (their last month is prorated)."""
    E = M('EmpManagement', 'emp_master')
    ids = set(E.objects.filter(is_active=True).values_list('pk', flat=True))
    try:
        R = M('EmpManagement', 'EmployeeResignation')
        ids |= set(R.objects.filter(last_working_date__gte=m_start).exclude(status__iexact='rejected').values_list('employee_id', flat=True))
    except Exception:
        pass
    return _only(E.objects.filter(pk__in=ids).select_related('emp_ctgry_id'))


def unpaid_days(emp, a, b):
    """Calendar days of approved leave of unpaid leave types between a and b."""
    LR = M('calendars', 'employee_leave_request')
    n = 0.0
    for r in LR.objects.filter(employee=emp, status='approved', leave_type__type='unpaid', start_date__lte=b, end_date__gte=a):
        s, e = max(r.start_date, a), min(r.end_date, b)
        n += 0.5 if r.dis_half_day else (e - s).days + 1
    return n


# ------------------------------------------------------------------ v1.12.0 days by length of service
def service_year(emp, on):
    """1 in the first year of service, 2 in the second, …"""
    return months_of_service(emp, on) // 12 + 1


def steps_of(line):
    """The line's service steps, cleaned and sorted: [(from_year, days, carry_forward_max or None)]."""
    out = []
    for s in (getattr(line, 'service_steps', None) or []):
        try:
            y, d = int(s.get('from_year')), float(s.get('days'))
        except (TypeError, ValueError, AttributeError):
            continue
        cf = s.get('carry_forward_max')
        cf = None if cf in (None, '') else float(cf)
        if y >= 2 and d >= 0:
            out.append((y, d, cf))
    return sorted(out)


def step_on(line, emp, on):
    """(days a year, the step (from_year, days, cf) or None) for the employee's service year on `on`."""
    yr = service_year(emp, on) if emp is not None and emp.emp_joined_date else 1
    hit = None
    for st in steps_of(line):
        if st[0] <= yr:
            hit = st
    return (hit[1], hit) if hit else (float(line.days_per_year or 0), None)


def days_a_year(line, emp, on):
    return step_on(line, emp, on)[0]


def blended_days(line, emp, a, b):
    """Days a year averaged over a..b, so a month (or leave year) in which the employee moves to the next step
    is earned part at the old rate and part at the new one. Returns (days a year, explanation)."""
    if not steps_of(line) or b < a:
        return float(line.days_per_year or 0), ''
    n, tot, seen, d = 0, 0.0, [], a
    while d <= b:
        v, st = step_on(line, emp, d)
        tot += v
        n += 1
        if not seen or seen[-1][0] != v:
            seen.append((v, d, st))
        d += timedelta(days=1)
    avg = tot / n
    if len(seen) == 1:
        v, _, st = seen[0]
        return avg, (f'service year {service_year(emp, b)}: {v:g} days a year' if st else '')
    parts = [f'{v:g} days a year from {d0:%d/%m}' for v, d0, _ in seen]
    return avg, 'next service step: ' + ', '.join(parts)


# ------------------------------------------------------------------ v1.12.0 days worked
def scheduled_days(emp, a, b):
    """Working days between a and b by the shift planner, else the employee's weekend and holiday calendars."""
    sd = _shift_days(emp, a, b)
    if sd is not None:
        return sorted(sd)
    wk, hol = _weekend_days(emp), _holidays(emp)
    out, d = [], a
    while d <= b:
        if d.strftime('%A').lower() not in wk and d not in hol:
            out.append(d)
        d += timedelta(days=1)
    return out


def worked_days(line, emp, a, b):
    """(days worked, scheduled working days) between a and b: scheduled = no weekends / public holidays.
    Worked = days with a check-in (or Present in the attendance calendar) + paid leave days when the line says so."""
    sched = scheduled_days(emp, a, b)
    if not sched:
        return 0.0, 0.0
    S = set(sched)
    if getattr(line, 'worked_source', 'punch') == 'calendar':
        AC = M('calendars', 'AttendanceCalendar')
        got = {x: 1.0 for x in AC.objects.filter(employee=emp, date__range=(a, b), status='Present').values_list('date', flat=True) if x in S}
    else:
        A = M('calendars', 'Attendance')
        got = {x: 1.0 for x in A.objects.filter(employee=emp, date__range=(a, b), check_in_time__isnull=False).values_list('date', flat=True) if x in S}
    if getattr(line, 'worked_paid_leave', True):
        AC = M('calendars', 'AttendanceCalendar')
        cal_leave = {r.date: r for r in AC.objects.filter(employee=emp, date__range=(a, b), status='Leave')}
        LR = M('calendars', 'employee_leave_request')
        for r in LR.objects.filter(employee=emp, status='approved', start_date__lte=b, end_date__gte=a).select_related('leave_type'):
            x = max(r.start_date, a)
            while x <= min(r.end_date, b):
                if x in S:
                    unit = 0.5 if r.dis_half_day else 1.0
                    row = cal_leave.get(x)
                    if row is not None:
                        paid = max(unit - float(row.unpaid_fraction or 0), 0.0)
                    else:
                        paid = 0.0 if getattr(r.leave_type, 'type', '') == 'unpaid' else unit
                    got[x] = min(got.get(x, 0.0) + paid, 1.0)
                x += timedelta(days=1)
    return float(sum(got.values())), float(len(sched))


def month_fraction(line, emp, m_start, m_end, left=None):
    """(part of the month earned, explanation) by the line's prorate method: none / calendar days / fixed days / days worked."""
    joined = emp.emp_joined_date
    a = max(m_start, joined) if joined else m_start
    b = min(m_end, left) if left else m_end
    if b < a:
        return 0.0, 'not employed this month'
    if line.prorate == 'none':
        return 1.0, ''
    if line.prorate == 'worked':
        worked, total = worked_days(line, emp, a, b)
        if a > m_start or b < m_end:      # joined / left this month: out of the whole month's working days
            total = float(len(scheduled_days(emp, m_start, m_end)))
        if not total:
            return 1.0, ''
        frac = max(min(worked / total, 1.0), 0.0)
        if frac >= 1:
            return 1.0, ''
        src = 'check-ins' if getattr(line, 'worked_source', 'punch') != 'calendar' else 'attendance calendar'
        return frac, f'worked {worked:g} of {total:g} working days ({src}' + (', paid leave counted' if getattr(line, 'worked_paid_leave', True) else '') + ')'
    # v1.65.0 (item 89): the company setting makes unpaid leave (and, wider, absent days) reduce annual leave earned
    unpaid = unpaid_days(emp, a, b) if (line.prorate_unpaid or _lr().reduce_unpaid(line)) else 0.0
    unpaid += _lr().absent_days(emp, a, b, line)
    if line.prorate == 'fixed':
        base = float(line.prorate_fixed_days or 30)
        first = a.day - 1 if a > m_start else 0
        last = min(b.day, base) if b < m_end else base
        worked, total = max(last - first, 0), base
    else:
        worked, total = float((b - a).days + 1), float((m_end - m_start).days + 1)
    frac = max(min((worked - unpaid) / total, 1.0), 0.0)
    if frac >= 1:
        return 1.0, ''
    parts = []
    if a > m_start:
        parts.append(f'joined {a:%d/%m}')
    if b < m_end:
        parts.append(f'left {b:%d/%m}')
    if unpaid:
        parts.append(f'{unpaid:g} unpaid days')   # v1.65.0 (item 89): absent days counted here too when the company counts them
    return frac, f'{", ".join(parts)}: {worked - unpaid:g} of {total:g} days' + (' (fixed-day month)' if line.prorate == 'fixed' else ' (calendar days)')


def year_fraction(line, y0, y1, joined):
    """Part of the leave year from `joined` to the end, by the prorate method (days worked: calendar days, as yearly leave is given up front)."""
    if line.prorate == 'none' or not joined or joined <= y0:
        return 1.0
    if line.prorate == 'fixed':
        base = float(line.prorate_fixed_days or 30)
        months_after = (y1.year - joined.year) * 12 + (y1.month - joined.month)
        return min((months_after * base + max(base - (joined.day - 1), 0)) / (12 * base), 1.0)
    return ((y1 - joined).days + 1) / ((y1 - y0).days + 1)


def _month_days(rate, frac, m_end, y0):
    """v1.62.4 (item 76): days of a monthly accrual, rounded so that the months of a leave year add up to the yearly days
    (22 a year: 1.83, 1.84, 1.83 … = 22.00; before every month was rounded on its own: 12 × 1.83 = 21.96, 26 → 26.04).
    A full month gets round(rate × k / 12) − round(rate × (k − 1) / 12), k = the month's place in the leave year;
    a part month (joined / left / unpaid days) its own amount, rounded."""
    if frac >= 1 and y0 is not None:
        k = (m_end.year - y0.year) * 12 + (m_end.month - y0.month) + 1
        if 1 <= k <= 12:
            return round(round(rate * k / 12, 2) - round(rate * (k - 1) / 12, 2), 2)
    return round(rate / 12 * frac, 2)


def monthly_amount(line, emp, m_start, m_end, left=None, y0=None, projected=False):
    """v1.62.4 (items 69, 76) – (days earned in the month m_start..m_end, explanation) of a monthly policy line; None when the
    employee is not eligible yet (minimum service). Used by the monthly accrual and by "to earn by year end" (item 74).
    `projected`: a month not over yet – days worked are not known, so a full month (part month only for joining / leaving)."""
    svc = months_completed(emp, m_end)
    if projected and line.prorate == 'worked':
        line = copy.copy(line)
        line.prorate = 'calendar'
    if line.first_year_uae:
        if svc < 6:
            return 0.0, ''
        if svc == 6:
            return 12.0, '6 months of service: 2 days × 6 months'   # 2 days for each of the first 6 months, once completed
        if svc <= 12:
            # months 7–12 of the first year: 2 days a month (24 days in year one) – v1.62.4 (item 69): by the line's prorate
            # method like any other month (left on the 3rd: 0.2, unpaid days when the line counts them); before always 2.0
            frac, why = month_fraction(line, emp, m_start, m_end, left)
            return round(2.0 * frac, 2), why
    elif line.min_service_months and svc < line.min_service_months:
        return None
    frac, why = month_fraction(line, emp, m_start, m_end, left)
    rate, step = blended_days(line, emp, m_start, m_end)
    return _month_days(rate, frac, m_end, y0), ' · '.join(x for x in (step, why) if x)


FIRST_YEAR_KINDS = ('accrual', 'opening', 'adjustment')


def first_year_due(emp, line, m_end, left=None):
    """v1.67.12 (effective, item 61): days the first-year rule gives from the joining date up to the month ending `m_end`
    (12 when 6 months are completed, then 2 a month by the line's prorate method, up to 12 months of service)."""
    j = emp.emp_joined_date
    if not j:
        return 0.0
    total, ms = 0.0, j.replace(day=1)
    while ms <= m_end:
        me = (ms.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if months_completed(emp, me) > 12:
            break
        if not (left and left < ms):
            got = monthly_amount(line, emp, ms, me, left, None)
            if got:
                total += got[0]
        ms = me + timedelta(days=1)
    return round(total, 2)


def first_year_true_up(emp, line, m_start, m_end, left, normal):
    """v1.67.12 (effective, item 61): (days, note) for the month when what was credited in the first year so far differs from what
    the rule gives from the (corrected) joining date – a month the accrual skipped for the employee (the 12-day credit at 6 months
    lost), or a joining date corrected after credits were made. Credited = earned / opening / adjustment lines of the leave type from
    the joining month to the month before. None = nothing to correct (the month's normal amount)."""
    _, _, _, Ledger = _models()
    j = emp.emp_joined_date
    types = [line.leave_type_id] + ([line._twin_of] if getattr(line, '_twin_of', None) else [])
    credited = round(float(Ledger.objects.filter(employee_id=emp.pk, leave_type_id__in=types, kind__in=FIRST_YEAR_KINDS,
                                                 date__gte=j.replace(day=1), date__lt=m_start).aggregate(s=Sum('days'))['s'] or 0), 2)
    due = first_year_due(emp, line, m_end, left)
    amt = round(due - credited, 2)
    if abs(amt - normal) < 0.005:
        return None
    return amt, tr('first-year rule recomputed from the joining date {0:%d/%m/%Y}: {1:g} days due to {2:%d/%m/%Y}, {3:g} credited before', j, due, m_end, credited)


def to_earn_by_year_end(emp, line, today=None, ye=None):
    """v1.62.4 (item 74): days of a monthly line still to be credited up to the leave-year end `ye` – each month not credited
    yet (last month while the accrual has not run, this month and the months after), with the first-year rule, joining /
    leaving and the rounding of the accrual. Before: days a year × (months to the year end, this month not counted) / 12
    (2.5 on 2 November instead of 5; 2.5 instead of 14 for a joiner reaching 6 months in November)."""
    if line.accrual != 'monthly':
        return 0.0
    today = today or _zt_today()
    p = line.policy
    y0, y1 = leave_year(p, today, emp)
    ye = ye or y1
    j = emp.emp_joined_date
    if not j:
        return 0.0
    if line.gender != 'B' and (emp.emp_gender or '') != line.gender:
        return 0.0
    left = exit_date(emp)
    _, _, _, Ledger = _models()
    types = [line.leave_type_id] + ([line._twin_of] if getattr(line, '_twin_of', None) else [])
    notes = list(Ledger.objects.filter(employee_id=emp.pk, leave_type_id__in=types, kind__in=('accrual', 'reset'),
                                       date__gte=y0 - timedelta(days=31), date__lte=ye + timedelta(days=31)).values_list('note', flat=True))
    done = {n[:7] for n in notes if n}
    m_start = max((today.replace(day=1) - timedelta(days=1)).replace(day=1), y0)   # last month (if not credited yet) onwards
    total = 0.0
    while m_start <= ye:
        m_end = (m_start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if f'{m_end:%Y-%m}' not in done and j <= m_end and not (left and left < m_start):
            got = monthly_amount(line, emp, m_start, m_end, left, y0, projected=m_end >= today)
            if got:
                total += got[0]
        m_start = m_end + timedelta(days=1)
    return round(total, 2)


def run_accrual(on=None, user_id=None, preview=False, only_yearly=False):
    """Credit the leave earned for the month that ends on/before `on` (default: last month). Safe to run again.
    v1.26.0: look-ups are read once per run and no field-by-field history is written (one summary note instead).
    v1.107.14 (QA) only_yearly: only the yearly grants (sick leave …) of the month of `on` – see grant_yearly_now."""
    _run.only_yearly = bool(only_yearly)
    _run.maps = _run_maps()
    _run.types = _type_index()   # v1.62.1 branch copies of the leave types, read once for the run
    try:
        R = M('EmpManagement', 'EmployeeResignation')
        ex = {}
        for eid, lwd in R.objects.exclude(status__iexact='rejected').exclude(status__iexact='cancelled').exclude(last_working_date__isnull=True) \
                .values_list('employee_id', 'last_working_date'):
            if eid not in ex or lwd > ex[eid]:
                ex[eid] = lwd
        _run.exits = ex
    except Exception:
        _run.exits = None
    try:
        from Chatter.tracking import paused
    except Exception:   # pragma: no cover
        from contextlib import nullcontext as paused
    try:
        with paused():
            res = _run_accrual(on, user_id, preview)
    finally:
        _run.maps = None
        _run.exits = None
        _run.types = None
        _run.only_yearly = False
    if not preview and res.get('count') and not only_yearly:
        try:
            from Chatter.models import Message
            Message.objects.create(model='LeavePolicy.leavepolicy', object_id='accrual', author_id=user_id,
                                   body=f"Monthly accrual {res['month']}: {res['count']} balance line(s) credited.")
        except Exception:
            pass
    return res


def _run_accrual(on=None, user_id=None, preview=False):
    on = on or (_zt_today().replace(day=1) - timedelta(days=1))
    m_end = (on.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    with _rules_day(m_end):   # v1.67.12 (effective, item 64): the policy lines as in force in the accrual month
        return _run_accrual_month(on, user_id, preview)


def _run_accrual_month(on=None, user_id=None, preview=False):
    _, Line, _, Ledger = _models()
    m_end = (on.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    m_start = m_end.replace(day=1)
    tag = f'{m_end:%Y-%m}'
    rows = []
    # v1.26.0: what was credited already, read once (was two EXISTS queries per employee and line)
    done_tag = set(Ledger.objects.filter(kind__in=('accrual', 'reset'), note__startswith=tag).values_list('employee_id', 'leave_type_id'))
    near = defaultdict(list)
    for eid, lt, d in Ledger.objects.filter(kind__in=('accrual', 'reset'), date__gte=m_end - timedelta(days=740), date__lte=m_end + timedelta(days=370)) \
            .values_list('employee_id', 'leave_type_id', 'date'):
        near[(eid, lt)].append(d)
    # v1.67.15 a company going live during the leave year loads the balance left of a yearly type (sick leave …) as an opening
    # balance dated in that year – that is the year's grant: the first accrual gave the full year again on top (sick 90 + 90)
    opened = defaultdict(list)
    for eid, lt, d in Ledger.objects.filter(kind='opening', date__gte=m_end - timedelta(days=370), date__lte=m_end + timedelta(days=370)) \
            .values_list('employee_id', 'leave_type_id', 'date'):
        opened[(eid, lt)].append(d)
    for emp in _accrual_employees(m_start):
        p = policy_for(emp)
        if p is None or not emp.emp_joined_date or emp.emp_joined_date > m_end:
            continue
        left = exit_date(emp)
        if left and left < m_start:
            continue
        y0, y1 = leave_year(p, m_end, emp)
        _lines = emp_lines(emp, p)
        only_yearly = getattr(_run, 'only_yearly', False)
        try:   # v1.73.8 – the service anniversary credit (more.anniversary) in the month of the anniversary
            from . import more as _more
            if not only_yearly:
                rows += _more.run_anniversary(emp, [l for l in _lines if not (l.gender != 'B' and (emp.emp_gender or '') != l.gender)], m_start, m_end, user_id, preview)
        except Exception:
            log.exception('v1.73.8 anniversary credit for %s', emp.pk)
        for line in _lines:   # v1.62.1: on the employee's branch copy of the leave type
            if line.accrual not in ('monthly', 'yearly') or (only_yearly and line.accrual != 'yearly'):
                continue
            if line.gender != 'B' and (emp.emp_gender or '') != line.gender:
                continue
            was = getattr(line, '_twin_of', None)   # credited on the line's own type before 1.62.1 – never twice for a month
            done = (emp.pk, line.leave_type_id) in done_tag or (was is not None and (emp.pk, was) in done_tag)
            if done:
                continue
            svc = months_completed(emp, m_end)
            amt, kind, note = 0.0, 'accrual', tag
            grant_on = m_start
            if line.accrual == 'monthly':
                got = monthly_amount(line, emp, m_start, m_end, left, y0)   # v1.62.4 (items 69, 76)
                if got is None:
                    continue
                amt, why = got
                if why:
                    note = f'{tag} · {why}'
                if line.first_year_uae and 6 <= svc <= 12:   # v1.67.12 (effective, item 61): the first year recomputed from the joining date
                    fy = first_year_true_up(emp, line, m_start, m_end, left, amt)
                    if fy is not None:
                        amt, note = fy[0], f'{tag} · {fy[1]}'
            else:   # yearly: the year's entitlement once per leave year, in the first month the employee is eligible
                if line.min_service_months and svc < line.min_service_months:
                    continue
                conf = emp.emp_date_of_confirmation
                if line.after_probation and conf and conf > m_end:
                    continue
                # v1.65.0 (item 96): a grant of an earlier employment (before the re-hire date = joining date) does not count
                if any(y0 <= d <= y1 and d >= emp.emp_joined_date.replace(day=1) for d in list(near.get((emp.pk, line.leave_type_id), []))
                       + list(near.get((emp.pk, was), []) if was is not None else [])):
                    continue
                if m_start <= y0 <= m_end:     # close last leave year first if nobody did (carry-forward limit, encash / lapse)
                    closed = close_line(emp, line, y0 - timedelta(days=1), user_id=user_id, preview=preview)
                    if closed:
                        rows.append(dict(closed, kind='year_end', days=-closed['lapsed'] if closed['lapsed'] else 0,
                                         note=f'{tag} · leave year {y0 - timedelta(days=1):%Y} closed: {closed["carry_forward"]:g} carried'))
                if any(y0 <= d <= y1 for d in list(opened.get((emp.pk, line.leave_type_id), [])) + list(opened.get((emp.pk, was), []) if was is not None else [])):
                    continue   # v1.67.15 the opening balance of this leave year is its grant (the last year is closed above all the same)
                # v1.107.14 (QA): never the grant of a leave year that is closed already. On the 1st the year end runs before the accrual of
                # the month just ended: a company that went live in December got the 2026 sick leave (90) on 1 January after 2026 was
                # closed, the days never lapsed and sick leave was 180 from 1 February.
                if Ledger.objects.filter(employee_id=emp.pk, leave_type_id__in=[x for x in (line.leave_type_id, was) if x is not None],
                                         kind='carry_forward', date=y1).exists():
                    continue
                if only_yearly:
                    grant_on = yearly_grant_date(emp, line, y0, m_start)
                full, step = blended_days(line, emp, y0, y1)
                full = round(full, 2)
                _unit = 'hours' if M('calendars', 'leave_type').objects.filter(pk=line.leave_type_id, unit='hours').exists() else 'days'   # v1.67.19
                amt, kind, note = full, 'accrual', f'{tag} · {full:g} {_unit} for the leave year' + (f' ({step})' if step else '')
                joined = emp.emp_joined_date
                if joined and joined > y0 and not line.min_service_months and not line.after_probation and line.prorate != 'none':
                    amt = round(full * year_fraction(line, y0, y1, joined), 2)   # joined during this leave year
                    how = line.get_prorate_display().lower() if line.prorate != 'worked' else 'calendar days'
                    note = f'{tag} · {amt:g} of {full:g} days (joined {joined:%d/%m/%Y}, {how})'
            if line.accrual == 'monthly' and getattr(p, 'year_basis', 'month') == 'joining' and m_start <= y0 <= m_end and y0 > emp.emp_joined_date:
                closed = close_line(emp, line, y0 - timedelta(days=1), user_id=user_id, preview=preview)   # v1.73.8 – own leave year ended
                if closed:
                    rows.append(dict(closed, kind='year_end', days=-closed['lapsed'] if closed['lapsed'] else 0,
                                     note=f'{tag} · leave year to {y0 - timedelta(days=1):%d/%m/%Y} closed: {closed["carry_forward"]:g} carried'))
            try:   # v1.73.8 – the balance cap
                from . import more as _more
                amt, _why = _more.capped(line, emp.pk, amt)
                if _why:
                    note = f'{note} · {_why}'
            except Exception:
                pass
            amt = round(amt, 2)
            if not amt:
                continue
            rows.append({'employee_id': emp.pk, 'employee': f'{emp.emp_first_name} ({emp.emp_code})', 'leave_type_id': line.leave_type_id,
                         'kind': kind, 'days': amt, 'note': note})
            if not preview:
                with transaction.atomic():
                    post(emp.pk, line.leave_type_id, grant_on if line.accrual == 'yearly' else m_end, kind, amt, note=note, user_id=user_id, move_balance=True)
                    try:
                        M('calendars', 'leave_accrual_transaction').objects.create(employee_id=emp.pk, leave_type_id=line.leave_type_id,
                                                                                  accrual_date=m_end, amount=Decimal(str(amt)), year=m_end.year)
                    except Exception:
                        pass
    if getattr(_run, 'only_yearly', False):   # v1.107.14 (QA) the yearly grants only – the month's other jobs run on the 1st
        return {'month': tag, 'lines': rows, 'count': len(rows), 'preview': preview, 'already': len(done_tag)}
    rows += expire_carry_forward(m_end, user_id=user_id, preview=preview)
    try:
        from .compoff import expire as comp_expire
        rows += comp_expire(m_end, user_id=user_id, preview=preview)
    except Exception:
        log.exception('compensatory off expiry failed')
    # v1.107.10 (Bug07_12 #2): a month credited before showed an empty list and "Nothing to do" – the screen now says it was done already
    return {'month': tag, 'lines': rows, 'count': len(rows), 'preview': preview, 'already': len(done_tag)}


def _carried(emp_id, lt_id, ye):
    _, _, _, Ledger = _models()
    x = Ledger.objects.filter(employee_id=emp_id, leave_type_id=lt_id, kind='carry_forward', date=ye).first()
    if not x:
        return None
    import re
    m = re.match(r'([0-9.]+) days carried', x.note or '')
    return float(m.group(1)) if m else None


def expire_carry_forward(m_end, user_id=None, preview=False):
    """Carried-forward days not used within the policy line's expiry months lapse at the end of that month."""
    _, _, _, Ledger = _models()
    out = []
    for emp in _active_employees():
        p = policy_for(emp)
        if p is None:
            continue
        y0, _ = leave_year(p, m_end, emp)
        for line in [l for l in emp_lines(emp, p) if (l.carry_forward_expiry_months or 0) > 0]:   # v1.26.0: prefetched; v1.62.1 branch copies
            exp = (y0.replace(day=1) + timedelta(days=31 * line.carry_forward_expiry_months)).replace(day=1) - timedelta(days=1)
            if exp != m_end:
                continue
            note = f'{m_end:%Y-%m} · carry-forward expired'
            if Ledger.objects.filter(employee_id=emp.pk, leave_type_id=line.leave_type_id, kind='lapsed', note__startswith=note).exists():
                continue
            cf = _carried(emp.pk, line.leave_type_id, y0 - timedelta(days=1))
            if not cf:
                continue
            used = -float(Ledger.objects.filter(employee_id=emp.pk, leave_type_id=line.leave_type_id, kind__in=('taken', 'cancelled', 'encashed'),
                                                date__range=(y0, m_end)).aggregate(s=Sum('days'))['s'] or 0)
            bal = float(balance_row(emp.pk, line.leave_type_id).balance or 0)
            lapse = round(min(max(cf - max(used, 0), 0), max(bal, 0)), 2)
            if lapse <= 0:
                continue
            out.append({'employee_id': emp.pk, 'employee': f'{emp.emp_first_name} ({emp.emp_code})', 'leave_type_id': line.leave_type_id,
                        'kind': 'lapsed', 'days': -lapse, 'note': f'{note}: {cf:g} carried, {max(used, 0) + 0.0:g} used by {m_end:%d/%m/%Y}'})
            if not preview:
                post(emp.pk, line.leave_type_id, m_end, 'lapsed', -lapse, note=out[-1]['note'], user_id=user_id, move_balance=True)
    return out


def cf_limit(line, emp=None, on=None):
    """Days that may be carried: the service step's limit, else the line's limit; empty = all for monthly-earned leave,
    none for leave given yearly."""
    if emp is not None and on is not None:
        _, st = step_on(line, emp, on)
        if st and st[2] is not None:
            return float(st[2])
    if line.carry_forward_max is not None:
        return float(line.carry_forward_max)
    return None if line.accrual == 'monthly' else 0.0


def balance_on(emp_id, lt_id, d):
    """v1.62.2 (item 58): the balance at the end of day d – today's balance less every ledger movement dated after d (leave of
    the new year taken, cancelled or earned, adjustments). The year end was closed on today's balance: run after the new year
    had started, the January accrual was carried / lapsed / encashed and the leave already taken in January was not."""
    _, _, _, Ledger = _models()
    now = float(balance_row(emp_id, lt_id).balance or 0)
    after = float(Ledger.objects.filter(employee_id=emp_id, leave_type_id=lt_id, date__gt=d).aggregate(s=Sum('days'))['s'] or 0)
    return round(now - after, 2)


def ledger_mismatches(employee_ids=None):
    """v1.62.4 (item 79): balances that differ from the sum of their ledger lines – [(employee id, leave type id, balance,
    ledger sum)]. Should be empty: every balance change writes a ledger line (engine.post, leave requests, the balance guard
    in signals.py). Shown by `manage.py run_leave_jobs --check`."""
    _, _, _, Ledger = _models()
    B = M('calendars', 'emp_leave_balance')
    qs = B.objects.all()
    led = Ledger.objects.all()
    if employee_ids is not None:
        qs, led = qs.filter(employee_id__in=employee_ids), led.filter(employee_id__in=employee_ids)
    sums = {(e, t): float(s or 0) for e, t, s in led.values('employee_id', 'leave_type_id').annotate(s=Sum('days')).values_list('employee_id', 'leave_type_id', 's')}
    out = []
    for e, t, b in qs.values_list('employee_id', 'leave_type_id', 'balance'):
        s = sums.pop((e, t), 0.0)
        if abs(float(b or 0) - s) >= 0.005:
            out.append((e, t, round(float(b or 0), 2), round(s, 2)))
    for (e, t), s in sums.items():     # ledger lines without a balance row
        if abs(s) >= 0.005:
            out.append((e, t, None, round(s, 2)))
    return out


def yearly_grant_date(emp, line, y0, m_start):
    """v1.107.15 (retest of 1.107.14): the date of a yearly grant made by grant_yearly_now – the first month of the running leave year in which
    the employee was eligible (the start of the leave year, the joining month, the end of the minimum service, the confirmation), not the
    month of go-live / of today. Dated in the month of go-live (1 December), the 90 days of sick leave were not there for a sick leave
    on an earlier day of the year ("Not enough Sick Leave: balance 0 days") and the accrual of an earlier month then found the year's grant
    made and gave nothing."""
    try:
        from .leave_rules import add_months
        e = max(y0, emp.emp_joined_date or y0)
        if line.min_service_months and emp.emp_joined_date:
            e = max(e, add_months(emp.emp_joined_date, int(line.min_service_months)))
        conf = emp.emp_date_of_confirmation
        if line.after_probation and conf:
            e = max(e, conf)
        e = e.replace(day=1)
        return e if e < m_start else m_start
    except Exception:   # noqa: BLE001
        log.exception('yearly grant date')
        return m_start


def grant_yearly_now(today=None, user_id=None, preview=False):
    """v1.107.14 (QA): the yearly entitlements (sick leave 90 days a year …) of the leave year that is running, as soon as an employee is
    eligible – every day, and at go-live. Before, the grant came with the accrual of the month that had ended, on the 1st of the next
    month: nobody could take sick leave in January until 1 February, and a company going live with imported balances (which hold the
    annual leave only) had no sick leave until the month after go-live. Never twice in a leave year; not before go-live (a company that is
    still being set up gets nothing made up); a company made before the setup guide counts as live."""
    today = today or _zt_today()
    try:
        g = apps.get_model('ZeoAdmin', 'SetupGuide').objects.order_by('id').first()
        if g is not None and not g.live_at:
            return {'month': f'{today:%Y-%m}', 'lines': [], 'count': 0, 'preview': preview, 'already': 0}
    except Exception:   # noqa: BLE001 – no setup guide: as a live company
        pass
    return run_accrual(today, user_id=user_id, preview=preview, only_yearly=True)


def zeo_live_date():
    """v1.107.10 (QA 1 by hand): the day the company went live in ZEO (Setup guide › Go live), in the company's time; None when
    the guide was never finished (a company made before the guide keeps the rules as they were)."""
    try:
        g = apps.get_model('ZeoAdmin', 'SetupGuide').objects.order_by('id').first()
        if g is None or not g.live_at:
            return None
        from zeo.tz import local as _local
        v = _local(g.live_at)
        return v.date() if hasattr(v, 'date') else v
    except Exception:   # noqa: BLE001
        return None


_CATCH_UP = _threading.local()


class catching_up:
    """v1.107.10 (QA19-L01): around the year ends closed by the go-live catch-up (leave_rules.catch_up)."""
    def __enter__(self):
        self.prev = getattr(_CATCH_UP, 'on', False); _CATCH_UP.on = True
    def __exit__(self, *a):
        _CATCH_UP.on = self.prev


def close_line(emp, line, ye, user_id=None, preview=False):
    """Close one leave type of one employee at the leave-year end `ye`. None when already closed."""
    _, _, _, Ledger = _models()
    # v1.107.10 (QA): a leave year that ended before the employee joined was "closed" too – "0 days carried forward" lines from 2021 for
    # an employee who joined in 2025, in the ledger and the leave explanation
    if emp.emp_joined_date and emp.emp_joined_date > ye:
        return None
    if Ledger.objects.filter(employee_id=emp.pk, leave_type_id=line.leave_type_id, kind='carry_forward', date=ye).exists():
        return None
    live = zeo_live_date()
    # v1.107.12 (four teams' rules in one): a year end is "before ZEO" when it is before the go-live day of the setup guide, when it
    # ended while salaries were paid outside ZEO ("Salary paid up to"), or – during the catch-up – while the company is not live yet
    # (the made-up history of "Calculate from the joining date"). The year-end job of a company not live yet keeps the policy.
    before_zeo = bool(live and ye < live)
    if not before_zeo:   # v1.107.10 (manual test): or a year that ended while salaries were paid outside ZEO (Setup guide › Employees,
        try:             # "Salary paid up to") – it was settled by the earlier system
            from PayrollPlus.golive import paid_up_to
            upto = paid_up_to(emp.pk)
            before_zeo = bool(upto and ye <= upto)
        except Exception:   # noqa: BLE001 – no payroll: as before
            before_zeo = False
    bal = balance_on(emp.pk, line.leave_type_id, ye)   # v1.62.2 (item 58): the balance on the year-end date, not today's
    lim = cf_limit(line, emp, ye)
    carry = bal if lim is None or bal <= 0 else min(bal, lim)
    excess = round(max(bal - carry, 0), 2)
    action = line.excess_action if excess > 0 else 'none'
    # v1.107.10 (QA 1 by hand): a leave year that ended before the company went live in ZEO (the catch-up of "Calculate from the
    # joining date" closes 2023, 2024 and 2025 at Go live) was encashed – or not – in the old system. ZEO made real encashment
    # requests for those years (AED 20,166.67 waiting for approval in a 6-person test company, paid with the next payroll once
    # approved). The days above the carry-forward limit of such a year leave the balance with a note and nothing is requested.
    if action == 'encash' and before_zeo:
        action = 'before_zeo'
    # v1.62.4 (item 68): encash only what the policy lets be encashed (encashable, at most the encash limit a leave year less what
    # is encashed / waiting already); the rest lapses. Before, the whole excess went into one encashment request that the
    # approval refused (over the limit) – the days were neither encashed nor lapsed (27.5 days stuck above the limit).
    # v1.107.10 (QA19-L01): a leave year closed by the go-live catch-up (made-up history: the months before ZEO credited from the
    # joining date, no leave taken recorded) raised encashment requests in money – AED 15,300 waiting for approval in a company
    # of five on the day it went live, for 2024 and 2025, at today's basic salary. Those days are not encashed: they lapse with a
    # note, and HR adds an adjustment where an employee is really owed them.
    # v1.107.12: only while no go-live day is known – with one, the go-live day decides, and a year that ended after Go live (a catch-up
    # after the server was down at a year end) is a ZEO year whose encashment the policy asks for (QA 1, B1079-04f)
    if action == 'encash' and getattr(_CATCH_UP, 'on', False) and live is None:
        action, before_zeo = 'before_zeo', True
    enc_days = excess if action == 'encash' else 0
    if action == 'encash':
        room = encash_room(emp, line)
        if room is not None:
            enc_days = round(min(excess, max(room, 0)), 2)
    over = round(excess - enc_days, 2) if action == 'encash' else 0
    row = {'employee_id': emp.pk, 'employee': f'{emp.emp_first_name} ({emp.emp_code})', 'leave_type_id': line.leave_type_id,
           'balance': bal, 'carry_forward': round(carry if action != 'keep' else bal, 2), 'excess': excess, 'action': action,
           'lapsed': excess if action == 'lapse' else over, 'encash': enc_days, 'before_zeo': before_zeo}
    if action == 'encash' and enc_days <= 0:   # v1.67.19: nothing may be encashed – the preview said "Send for encashment"
        row['action'] = 'lapse'
    if action == 'before_zeo':
        row.update(action='lapse', lapsed=excess, encash=0)
    if preview:
        return row
    post(emp.pk, line.leave_type_id, ye, 'carry_forward', 0, note=f'{row["carry_forward"]:g} days carried forward', user_id=user_id)
    if action == 'before_zeo':
        post(emp.pk, line.leave_type_id, ye, 'lapsed', -excess, user_id=user_id, move_balance=True,
             note=(f'Leave year before ZEO (live from {live:%d/%m/%Y})' if live else 'Leave year before ZEO')
                  + ': above the carry-forward limit, not encashed in ZEO – any encashment was made outside ZEO (add an adjustment if owed)')
    elif action == 'lapse':
        post(emp.pk, line.leave_type_id, ye, 'lapsed', -excess, note='Above the carry-forward limit', user_id=user_id, move_balance=True)
    elif action == 'encash':
        if enc_days > 0:
            enc = encashment_request(emp, line.leave_type_id, enc_days, remarks=f'Leave year end {ye:%d/%m/%Y}: above the carry-forward limit')
            row['encashment_id'] = enc.pk if enc else None
        if over > 0:   # v1.62.4 (item 68)
            post(emp.pk, line.leave_type_id, ye, 'lapsed', -over, user_id=user_id, move_balance=True,
                 note=f'Above the carry-forward limit and the encashment limit ({enc_days:g} of {excess:g} days encashed)')
    return row


def encash_room(emp, line):
    """v1.62.4 (item 68): days that may still be encashed this leave year by the policy line (None = no limit): 0 when the line
    is not encashable; else the encash limit less the encashments approved this leave year and those waiting – the same count as
    check_encashment, which approves or refuses the request."""
    if not line.encashable:
        return 0.0
    if not line.encash_max_per_year:
        return None
    LE = M('PayrollManagement', 'LeaveEncashment')
    y0, y1 = leave_year(line.policy, _zt_today(), emp)
    qs = LE.objects.filter(employee=emp, leave_type_id=line.leave_type_id)
    done = sum(float(x.encashment_days or 0) for x in qs.filter(status__in=('approved', 'processed'), approved_at__date__gte=y0, approved_at__date__lte=y1))
    done += sum(float(x.encashment_days or 0) for x in qs.filter(status__in=('draft', 'pending')))
    return round(float(line.encash_max_per_year) - done, 2)


def run_year_end(year_end=None, user_id=None, preview=False, policy_ids=None):
    """Leave-year end: days above the carry-forward limit are kept (flagged), sent for encashment or lapse, per policy line."""
    with _rules_day(year_end):   # v1.67.12 (effective, item 64): the policy as in force at the year end
        return _run_year_end(year_end, user_id, preview, policy_ids)


def _rules_day(d):
    """v1.67.12 (effective): rules_on(d) unless an outer caller (payroll run, end of service) fixed the rule day already."""
    from contextlib import nullcontext
    try:
        from CountryPack.services import rules_on, rule_date_set
    except ImportError:
        return nullcontext()
    if d is None or rule_date_set():
        return nullcontext()
    return rules_on(d)


def _run_year_end(year_end=None, user_id=None, preview=False, policy_ids=None):
    rows = []
    for emp in _active_employees():
        p = policy_for(emp)
        if p is None or (policy_ids is not None and p.pk not in policy_ids):
            continue
        if getattr(p, 'year_basis', 'month') == 'joining':
            continue   # v1.73.8 – each employee's own leave year is closed by the monthly accrual run in the month of the joining date
        ye = year_end or (leave_year(p, _zt_today())[0] - timedelta(days=1))
        for line in emp_lines(emp, p, [l for l in policy_lines(p) if l.accrual in ('monthly', 'yearly')]):   # v1.62.1 branch copies; v1.67.12 dated lines
            if not (line.gender == 'B' or (emp.emp_gender or '') == line.gender):
                continue
            row = close_line(emp, line, ye, user_id=user_id, preview=preview)
            if row:
                rows.append(row)
    return {'year_end': (year_end.isoformat() if year_end else None), 'lines': rows, 'preview': preview}


# ------------------------------------------------------------------ encashment
def basic_of(emp):
    try:
        from PayrollManagement.basic import base_of   # v1.73.7: the categories ticked for encashment (default: Basic)
        return float(base_of(emp, 'encashment'))
    except Exception:
        return 0.0


def encashment_request(emp, lt_id, days, remarks=''):
    LE = M('PayrollManagement', 'LeaveEncashment')
    basic = basic_of(emp)
    bal = float(balance_row(emp.pk, lt_id).balance or 0)
    return LE.objects.create(employee=emp, leave_type_id=lt_id, leave_balance=Decimal(str(bal)), encashment_days=Decimal(str(round(days, 2))),
                             basic_salary=Decimal(str(basic)), total_salary=Decimal(str(basic)), fixed_days=Decimal('30'),
                             formula_used='basic_salary / 30 * encashment_days',
                             # v1.107.20: basic × days ÷ 30 rounded half up, as the payslip – float rounding took 300.125 to 300.12
                             encashment_amount=(Decimal(str(basic)) * Decimal(str(round(days, 2))) / Decimal('30')).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP'),
                             status='pending', remarks=remarks)


def check_encashment(enc):
    """Errors that stop an encashment from being approved."""
    errs = []
    emp, lt_id, days = enc.employee, enc.leave_type_id, float(enc.encashment_days or 0)
    if days <= 0:
        errs.append(tr('Days to encash must be more than 0.'))
    bal = float(balance_row(emp.pk, lt_id).balance or 0)
    if days > bal + 1e-9:
        errs.append(tr('Only {0:g} days in the balance.', bal))
    else:   # v1.18.0: two open requests could each pass the balance check and encash the same days twice
        LE = M('PayrollManagement', 'LeaveEncashment')
        others = LE.objects.filter(employee=emp, leave_type_id=lt_id, status__in=('draft', 'pending'))
        if enc.pk:
            others = others.exclude(pk=enc.pk)
        open_days = sum(float(x.encashment_days or 0) for x in others)
        if open_days and days + open_days > bal + 1e-9:
            errs.append(tr('{0:g} days are already in another encashment request waiting for approval; only {1:g} days are left to encash.',
                           open_days, max(bal - open_days, 0)))
    # v1.107.2 (QA 14): an employee without a salary had the days taken from the balance for AED 0.00
    if days > 0 and not float(getattr(enc, 'encashment_amount', 0) or 0) and not basic_of(emp) and not float(getattr(enc, 'basic_salary', 0) or 0):
        errs.append(tr('The employee has no salary for encashment (Basic, or the components ticked for encashment) – the days would be paid as 0.00.'))
    line = line_for(emp, lt_id)
    if line is not None:
        if not line.encashable:
            errs.append(tr('The policy {0} does not allow encashing this leave type.', line.policy.name))
        if line.encash_max_per_year:
            LE = M('PayrollManagement', 'LeaveEncashment')
            y0, y1 = leave_year(line.policy, _zt_today(), emp)
            done = sum(float(x.encashment_days) for x in LE.objects.filter(employee=emp, leave_type_id=lt_id, status__in=('approved', 'processed'),
                                                                          approved_at__date__gte=y0, approved_at__date__lte=y1).exclude(pk=enc.pk))
            # v1.18.0: requests still waiting for approval count too (two open requests could each stay under the limit)
            waiting = LE.objects.filter(employee=emp, leave_type_id=lt_id, status__in=('draft', 'pending'))
            done += sum(float(x.encashment_days) for x in (waiting.exclude(pk=enc.pk) if enc.pk else waiting))
            if done + days > line.encash_max_per_year:
                errs.append(tr('At most {0:g} days can be encashed a leave year; {1:g} already encashed.', line.encash_max_per_year, done))
    return errs


# ------------------------------------------------------------------ v1.62.4 end of service: the leave balance on the last working day
def accrual_to(emp, lt_id, lwd):
    """v1.62.4 (item 75): (days, [notes]) of the monthly accrual not credited yet up to the last working day – the months after the
    last month credited, the month of the last day prorated to it (the accrual run's own calculation, preview only: nothing is
    written). Before, the end of service used today's balance: the part month to the last day (1.61 days) was missing."""
    p = policy_for(emp)
    if p is None or not lwd:
        return 0.0, []
    line = next((l for l in emp_lines(emp, p) if l.leave_type_id == lt_id), None)
    if line is None or line.accrual != 'monthly':
        return 0.0, []
    _, _, _, Ledger = _models()
    ids = [lt_id] + ([line._twin_of] if getattr(line, '_twin_of', None) else [])
    last = Ledger.objects.filter(employee_id=emp.pk, leave_type_id__in=ids, kind__in=('accrual', 'reset')).order_by('-date') \
        .values_list('date', flat=True).first()
    m = (last.replace(day=28) + timedelta(days=4)).replace(day=1) if last else lwd.replace(day=1)
    if not last:
        # v1.107.14 (QA): imported opening balances and no accrual yet – the months from the opening on (the monthly job credits the month
        # of go-live on the 1st after it). Before, only the month of the last working day was counted: a leaver who resigned in December
        # was paid 1.45 days for January and nothing for December (2.5 days).
        op = Ledger.objects.filter(employee_id=emp.pk, leave_type_id__in=ids, kind='opening').order_by('-date').values_list('date', flat=True).first()
        if op:
            live = zeo_live_date()
            m = min(m, max(op, live or op).replace(day=1))
    if emp.emp_joined_date and m < emp.emp_joined_date.replace(day=1):
        m = emp.emp_joined_date.replace(day=1)
    stop = lwd.replace(day=1)
    if (stop.year - m.year) * 12 + stop.month - m.month > 12:   # at most the last 13 months
        m = date(stop.year - 1, stop.month, 1)
    total, notes = 0.0, []
    while m <= stop:
        m_end = (m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        res = run_accrual(on=m_end, preview=True)
        for r in res.get('lines', []):
            if r.get('employee_id') == emp.pk and r.get('leave_type_id') == lt_id and r.get('kind') == 'accrual':
                total += float(r.get('days') or 0)
                notes.append(f"{r.get('note') or m_end.strftime('%Y-%m')}: {float(r.get('days') or 0):g}")
        m = m_end + timedelta(days=1)
    return round(total, 2), notes


def balance_at_exit(emp, lt_id, lwd):
    """v1.62.4 (items 71, 75): the leave balance on the last working day, as the end of service pays (or recovers) it.
    = today's balance
      − accruals / lapses / resets dated after the last day (nothing is earned or lapses after the employment ends)
      + the approved leave days after the last day that were taken from the balance (leave starting after it, and the part
        after it of leave crossing it – before, only leave that started after the last day was given back)
      + the accrual not credited yet up to the last day (accrual_to).
    The result may be negative (leave taken in advance): the settlement recovers it."""
    _, _, _, Ledger = _models()
    now = float(balance_row(emp.pk, lt_id).balance or 0)
    later = float(Ledger.objects.filter(employee_id=emp.pk, leave_type_id=lt_id, date__gt=lwd, kind__in=('accrual', 'reset', 'lapsed'))
                  .aggregate(s=Sum('days'))['s'] or 0)
    LR = M('calendars', 'employee_leave_request')
    line = line_for(emp, lt_id)
    back, back_rows = 0.0, []
    for r in LR.objects.filter(employee=emp, leave_type_id=lt_id, status='approved', end_date__gt=lwd).select_related('leave_type', 'employee'):
        unit = 0.5 if r.dis_half_day else 1.0
        taken = approved_and_rest(r, _req_days(r, line))[0]
        n = min(sum(unit for d in taken if d > lwd), float(r.approved_days or r.number_of_days or 0))
        if n > 0:
            back += n
            back_rows.append((r.document_number, round(n, 2)))
    due, notes = accrual_to(emp, lt_id, lwd)
    u6, u6_note = _lr().under_6m_days(emp, line, lwd)   # v1.65.0 (item 90): company setting, to be confirmed (default nothing)
    return {'today': round(now, 2), 'after_last_day': round(-later, 2), 'given_back': round(back, 2), 'given_back_rows': back_rows,
            'accrual_due': due, 'accrual_notes': notes, 'under_6m': u6, 'under_6m_note': u6_note, 'balance': round(now - later + back + due + u6, 2)}


def backfill_employee(emp_id, today=None, user_id=None):
    """v1.107.2 (QA suggestion): a new employee had 0 days of every leave type until the night job (01:10) – now the months the
    company has already credited to the others are credited to this employee at once (from the joining month), with the leave
    years in between closed (carry-forward limit, lapse, encashment). Months the company never credited (before ZEO, covered by
    the opening balances) are not made up. Safe to run again: a month already credited to the employee is skipped."""
    import re
    from .models import LeaveLedger, LeavePolicy
    from zeo.tz import today as _zt_today
    E = M('EmpManagement', 'emp_master')
    emp = E.objects.filter(pk=emp_id).first()
    if emp is None or not emp.emp_joined_date:
        return {'months': [], 'count': 0}
    today = today or _zt_today()
    last = today.replace(day=1) - timedelta(days=1)
    tags = set()
    for n in LeaveLedger.objects.filter(kind='accrual', date__gte=emp.emp_joined_date.replace(day=1), date__lte=last) \
            .exclude(employee_id=emp.pk).values_list('note', flat=True):
        m = re.match(r'^(\d{4})-(\d{2})', n or '')
        if m:
            tags.add((int(m.group(1)), int(m.group(2))))
    # v1.107.14 (QA 1 again, B10713-07): "Calculate from the joining date" – the months from the employee's joining month too, not only
    # the months already credited to the others. An employee added after the choice (the company's first catch-up ran when only the
    # administrator, joined 2024, was there) started in 2024: Ahmed, joined 02/2023, and Maria, joined 09/2022, lost every month before
    # it, and the final settlement said "No opening leave balance". At most FIRST_CATCH_UP months back, as the company catch-up.
    try:
        from .leave_rules import leave_start_mode, FIRST_CATCH_UP, add_months
        if leave_start_mode() == 'joining' and tags:
            floor = add_months(last.replace(day=1), -(FIRST_CATCH_UP - 1))
            m = max(emp.emp_joined_date.replace(day=1), floor)
            first_tag = min(tags)
            while (m.year, m.month) < first_tag:
                tags.add((m.year, m.month))
                m = add_months(m, 1)
    except Exception:   # noqa: BLE001
        log.exception('backfill from the joining date')
    months, cnt = [], 0
    _run.only = [emp.pk]
    # v1.107.14 (QA 1 again, B10713-06): an employee added after "Calculate from the joining date" and before Go live had the leave
    # years before ZEO closed with REAL encashment requests (Sara 5 days for 2025, Maria 2.5 + 12.5 days for 2024 and 2025) – the
    # company catch-up was guarded (catching_up, v1.107.10 QA19-L01 / B1079-04) but this per-employee path was not
    _cu = catching_up()
    _cu.__enter__()
    try:
        for y, mo in sorted(tags):
            m_end = (date(y, mo, 28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            res = run_accrual(m_end, user_id=user_id)
            months.append(res['month'])
            cnt += res['count']
            nxt = m_end + timedelta(days=1)
            if nxt <= today:
                ids = list(LeavePolicy.objects.filter(active=True, leave_year_start=nxt.month).values_list('pk', flat=True))
                if ids:
                    cnt += len(run_year_end(m_end, user_id=user_id, policy_ids=ids)['lines'])
    finally:
        _run.only = None
        _cu.__exit__(None, None, None)
    return {'months': months, 'count': cnt}
