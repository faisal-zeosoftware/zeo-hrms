# v1.67.9 (screens) item 19: dates shown dd/mm/yyyy (date-times dd/mm/yyyy HH:MM)
"""AttendancePlus engine (v1.12.0): rules, shift resolution, punch → work day, the daily result and
the one overtime path.

Public functions
    tz()                               tenant time zone
    rule_for(employee)                 most specific active AttendanceRule (or defaults)
    shift_info(employee, day, rule)    planned shift (ShiftPlanner resolver when installed, else calendars)
    work_date_for(employee, ts, rule)  the day a punch belongs to (cross-midnight shifts)
    add_punch(...)                     store a punch (idempotent) and recompute the day
    recompute_day(employee, day)       compute + store AttendanceDay, calendars Attendance, overtime, calendar
    recompute_from_attendance(att)     the hook calendars.Attendance.save() uses (single OT path)
    day_summary(employee, start, end)  totals for payroll / ESS
"""
import logging
import threading
from datetime import date as date_cls, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import connection, transaction
from django.utils import timezone

from . import models as M
from Translations.i18n import msg as tmsg, tr  # v1.15.0 language packs: messages in the user's language

log = logging.getLogger(__name__)
_local = threading.local()
_tz_cache = {}


# ----------------------------------------------------------------------------- basics
import contextvars as _cv
import functools as _ft
_EMP_ZONE = _cv.ContextVar('zeo_att_emp_zone', default=None)   # v1.73.16 the zone of the employee being worked out


def tz():
    """v1.73.16: the zone of the employee being worked out (their branch: Branch details › Time zone),
    else the company's (company time zone, else its country), else Asia/Dubai – before, always the company's country"""
    z = _EMP_ZONE.get()
    if z is not None:
        return z
    try:   # remembered for 5 minutes in zeo/tz.py (a change of the company's zone shows without a restart)
        from zeo.tz import company_zone_name, zone as _z
        return _z(company_zone_name(getattr(connection, 'schema_name', 'public'))) or ZoneInfo('Asia/Dubai')
    except Exception:
        return ZoneInfo('Asia/Dubai')


def in_employee_zone(fn):
    """v1.73.16: run fn (whose first argument is the employee or its id) in that employee's branch zone"""
    @_ft.wraps(fn)
    def wrap(employee, *a, **k):
        if _EMP_ZONE.get() is not None:
            return fn(employee, *a, **k)
        tok = None
        try:
            from zeo.tz import employee_zone_name, zone as _z
            e = employee if hasattr(employee, 'emp_branch_id_id') else __import__('EmpManagement.models', fromlist=['emp_master']).emp_master.objects.filter(pk=getattr(employee, 'pk', employee)).only('id', 'emp_branch_id').first()
            tok = _EMP_ZONE.set(_z(employee_zone_name(e)) if e is not None else None)
        except Exception:
            tok = None
        try:
            return fn(employee, *a, **k)
        finally:
            if tok is not None:
                _EMP_ZONE.reset(tok)
    return wrap


def now():
    return timezone.now()


def local(dt):
    return dt.astimezone(tz()) if dt else None


def today():
    return local(now()).date()


def aware(day, t):
    return datetime.combine(day, t).replace(tzinfo=tz())


def as_aware(dt):
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return dt.replace(tzinfo=tz())
    return dt


def minutes(td):
    return int(round(td.total_seconds() / 60)) if td else 0


def emp(employee_or_id):
    from EmpManagement.models import emp_master
    if isinstance(employee_or_id, emp_master):
        return employee_or_id
    return emp_master.objects.select_related('emp_branch_id').get(pk=employee_or_id)


# ----------------------------------------------------------------------------- rules
SCOPE_RANK = {'employee': 5, 'category': 4, 'department': 3, 'branch': 2, 'company': 1}


def rule_for(employee, on=None):
    """Most specific active rule: employee > category > department > branch > company, then priority.
    v1.67.12 (effective, item 64): the rule as in force on `on` (the attendance day; default the rule day / today)."""
    best, best_key = None, None
    # v1.16.0 (D15): the active rules are read once per payroll run (PayrollManagement.perf); outside a run as before
    try:
        from PayrollManagement.perf import memo
    except Exception:
        def memo(key, factory):
            return factory()
    for r in memo(('attendance_rules',), lambda: list(M.AttendanceRule.objects.filter(is_active=True))):
        ok = (r.scope == 'company'
              or (r.scope == 'branch' and r.branch_id == employee.emp_branch_id_id)
              or (r.scope == 'department' and r.department_id == employee.emp_dept_id_id)
              or (r.scope == 'category' and r.category_id == employee.emp_ctgry_id_id)
              or (r.scope == 'employee' and r.employee_id == employee.id))
        if not ok:
            continue
        key = (SCOPE_RANK.get(r.scope, 0), r.priority, -r.id)
        if best_key is None or key > best_key:
            best, best_key = r, key
    if best is not None:
        try:
            from PayrollPlus.effective import as_of
            best = as_of('attendance_rule', best, on)
        except ImportError:
            pass
    return best or M.AttendanceRule(name='Default rules', id=None)


def method_allowed(rule, method):
    allowed = rule.allowed_methods or []
    return not allowed or method in allowed or method in ('correction', 'manual', 'import')


# ----------------------------------------------------------------------------- shifts
def _resolver():
    try:
        from ShiftPlanner import resolver   # built by the shift planner app (v1.12.0)
        return resolver
    except Exception:
        return None


def _calendars_shift(employee, day):
    """Fallback shift: ShiftOverride > EmployeeShiftSchedule pattern > Attendance.shift."""
    from calendars.models import ShiftOverride, EmployeeShiftSchedule, Attendance
    from django.db.models import Q
    ov = ShiftOverride.objects.filter(employee=employee, date=day).select_related('override_shift').first()
    if ov and ov.override_shift_id:
        return ov.override_shift
    try:
        for s in EmployeeShiftSchedule.objects.filter(start_date__lte=day).filter(
                Q(end_date__gte=day) | Q(end_date__isnull=True)).order_by('-start_date'):
            if s.get_assigned_employees().filter(id=employee.id).exists():
                sh = s.get_shift_for_date(day, employee)
                if sh is not None:
                    return sh
                return 'OFF' if s.shift_pattern_id else None
    except Exception:
        log.debug('shift schedule lookup failed', exc_info=True)
    att = Attendance.objects.filter(employee=employee, date=day).select_related('shift').first()
    if att and att.shift_id:
        return att.shift
    return None


@in_employee_zone
def shift_info(employee, day, rule=None, book=None):
    """{'shift_id','name','start','end','break_minutes','off','night_shift','grace_in','grace_out',
    'min_hours','max_hours','half_day_hours','ot_after_minutes','source'} or None (no shift planned).
    v1.16.0 (D15): `book` = a ShiftPlanner resolver.Book covering the day (book.get == shift_for) – callers that look at many
    days pass one instead of the resolver building a new book for every day."""
    rule = rule or rule_for(employee, day)   # v1.67.12 (effective)
    res = _resolver()
    if res is not None:
        try:
            d = book.get(employee, day) if book is not None else res.shift_for(employee, day)
        except Exception:
            log.warning('ShiftPlanner resolver failed – using calendars shifts', exc_info=True)
            d = 'fallback'
        if d != 'fallback':
            if not d:
                return _rule_default(rule, day)
            if d.get('off'):
                return {'off': True, 'source': d.get('source', 'planner'), 'shift_id': d.get('shift_id'), 'name': str(d.get('shift') or 'Off')}
            start, end = as_aware(d.get('start')), as_aware(d.get('end'))
            if start and end and end <= start:
                end += timedelta(days=1)
            return {
                'off': False, 'source': d.get('source', 'planner'), 'shift_id': d.get('shift_id'),
                'name': str(getattr(d.get('shift'), 'name', d.get('shift')) or ''), 'start': start, 'end': end,
                'break_minutes': int(d.get('break_minutes') or 0),
                'night_shift': bool(d.get('night_shift')),
                # shift-level values win when set (0 / empty = use the attendance rule)
                'grace_in': d.get('grace_in_minutes') or None, 'grace_out': d.get('grace_out_minutes') or None,
                'min_hours': d.get('min_hours') or None, 'max_hours': d.get('max_hours') or None,
                'half_day_hours': d.get('half_day_hours') or None, 'ot_after_minutes': d.get('ot_after_minutes') or None,
                # v1.61.0 split shift: the parts; the time between them is unpaid
                'segments': [(as_aware(a), as_aware(b)) for a, b in (d.get('segments') or [])],
                'split_gap_minutes': int(d.get('split_gap_minutes') or 0),
            }
    sh = _calendars_shift(employee, day)
    if sh == 'OFF':
        return {'off': True, 'source': 'pattern', 'shift_id': None, 'name': 'Off'}
    if sh is None or not sh.start_time or not sh.end_time:
        if sh is not None and not sh.start_time:
            return {'off': True, 'source': 'shift', 'shift_id': sh.id, 'name': sh.name}
        return _rule_default(rule, day)
    start = aware(day, sh.start_time)
    end = aware(day, sh.end_time)
    if end <= start:
        end += timedelta(days=1)
    return {'off': False, 'source': 'calendars', 'shift_id': sh.id, 'name': sh.name, 'start': start, 'end': end,
            'break_minutes': minutes(sh.break_duration) if sh.break_duration else 0, 'night_shift': False,
            'grace_in': None, 'grace_out': None, 'min_hours': None, 'max_hours': None, 'half_day_hours': None,
            'ot_after_minutes': None}


def _rule_default(rule, day):
    if rule.default_start and rule.default_end:
        start, end = aware(day, rule.default_start), aware(day, rule.default_end)
        if end <= start:
            end += timedelta(days=1)
        return {'off': False, 'source': 'rule', 'shift_id': None, 'name': 'Rule hours', 'start': start, 'end': end,
                'break_minutes': 0, 'night_shift': False, 'grace_in': None, 'grace_out': None, 'min_hours': None,
                'max_hours': None, 'half_day_hours': None, 'ot_after_minutes': None}
    return None


def is_off_day(employee, day, shift=None):
    """(kind, label): kind in ('holiday', 'weekly_off', None)."""
    from calendars.utils import get_employee_weekend_days, get_employee_holidays
    try:
        if day in get_employee_holidays(employee, day, day):
            return 'holiday', 'Public holiday'
    except Exception:
        pass
    if shift and shift.get('off'):
        return 'weekly_off', 'Off day (shift plan)'
    # v1.18.0: a shift planned on the day in a published roster / a day change is a working day, also on a Saturday or Sunday
    # (hospital rosters rotate the rest days) – the weekend calendar made every rostered weekend shift "weekend overtime"
    # v1.62.6 (item 22): a shift of the employee's shift pattern is a working day too (order roster > override > pattern > weekend
    # calendar, as leave and payroll count it) – before, the weekend calendar won over a pattern shift
    if shift and not shift.get('off') and shift.get('source') in ('roster', 'override', 'schedule'):
        return None, ''
    res = _resolver()
    if res is not None and shift is None:
        try:
            if res.off_day(employee, day):
                return 'weekly_off', 'Off day (shift plan)'
        except Exception:
            pass
    try:
        # v1.62.6 (item 22): the weekend of the day by the one rule (calendars/workdays.py: employee > designation > category >
        # department > branch). Before: the first assignment naming the employee / branch / department – category ignored.
        if day.strftime('%A') in get_employee_weekend_days(employee, day):
            return 'weekly_off', 'Weekend'
    except Exception:
        pass
    return None, ''


def leave_on(employee, day):
    from calendars.models import employee_leave_request
    # v1.62.4 (item 81): short leave in hours is not a day of leave (it covers late / early minutes – short_leave_minutes)
    return employee_leave_request.objects.filter(employee=employee, status='approved', start_date__lte=day,
                                                 end_date__gte=day).exclude(leave_type__unit='hours').select_related('leave_type').first()


def short_leave_minutes(employee, day):
    """v1.62.4 (item 81): {'any' | 'first_half' | 'second_half': minutes} of approved paid short leave (leave type counted in hours)
    on the day. First half = arriving late, second half = leaving early, none given = either. Unpaid hourly types cover nothing
    (the time is not worked: the late / early rules apply as usual)."""
    from calendars.models import employee_leave_request
    out = {}
    for r in employee_leave_request.objects.filter(employee=employee, status='approved', start_date__lte=day, end_date__gte=day,
                                                   leave_type__unit='hours').exclude(leave_type__type='unpaid'):
        k = r.half_day_period if r.half_day_period in ('first_half', 'second_half') else 'any'
        out[k] = out.get(k, 0) + int(round(float(r.approved_days or r.applied_days or r.number_of_days or 0) * 60))
    try:   # v1.65.0 (item 94): the paid nursing break after maternity leave (law: at most 1 hour a day for 6 months) covers late / early
        from LeavePolicy.leave_rules import nursing_minutes
        _nm = nursing_minutes(employee, day)
        if _nm:
            out['any'] = out.get('any', 0) + _nm
    except Exception:
        pass
    adj = getattr(SHORT_LEAVE_ADJUST, 'fn', None)   # v1.62.11 (item 260): the day as it would be with a short leave saved / cancelled
    if adj is not None:
        out = adj(employee, day, out)
    return out


SHORT_LEAVE_ADJUST = threading.local()   # v1.62.11 (item 260): LeavePolicy/paid_period sets .fn while it works out a pay difference


# ----------------------------------------------------------------------------- punch → day
MAX_SHIFT_HOURS = 12   # v1.62.6 (item 24): the longest shift without a shift plan when the rule sets no maximum hours


@in_employee_zone
def work_date_for(employee, ts, rule=None):
    rule = rule or rule_for(employee)
    lt = local(ts)
    d = lt.date()
    if rule.cross_midnight == 'calendar':
        return d
    prev = d - timedelta(days=1)
    sp = shift_info(employee, prev, rule)
    if sp and not sp.get('off') and sp.get('end') and sp['end'].date() > prev:
        # yesterday's shift runs past midnight: punches until 6 h after its end belong to it,
        # unless today's own shift has (nearly) started
        # v1.67.0 (item 25b): the 6 h after the shift end and the 2 h before today's own shift are settings of the rule
        # (Attendance rules › Night and cross-midnight; defaults 6 and 2 = today's behaviour)
        from . import v167 as _V167
        _x = _V167.rule_extras(rule)
        _after = timedelta(hours=float(_x['after_night_hours']))
        _before = timedelta(hours=float(_x['before_next_hours']))
        st = shift_info(employee, d, rule)
        today_start = st.get('start') if st and not st.get('off') else None
        if ts <= sp['end'] + _after and (today_start is None or ts < today_start - _before):
            return prev
        # v1.67.0 (item 25c): back-to-back shifts (e.g. 24-hour 08:00–08:00 every day) – with the rule's "match the out punch to the
        # open shift first", a punch near the end of yesterday's shift closes yesterday's open 'in' even when today's shift starts at
        # the same time (before: it became today's 'in' → yesterday a missing punch). The next punch is today's 'in'.
        if _x['back_to_back'] and today_start is not None and ts <= sp['end'] + _after:
            last = M.Punch.objects.filter(employee_id=employee.id, is_void=False, work_date=prev).order_by('-ts').first()
            if last and last.resolved_kind in ('in', 'break_in', 'lunch_in') and last.ts < ts \
                    and ts - last.ts <= (sp['end'] - sp['start']) + _after and ts >= sp['end'] - _before:
                return prev
    elif lt.hour < (rule.day_change_hour or 0):
        last = M.Punch.objects.filter(employee_id=employee.id, is_void=False, work_date=prev).order_by('-ts').first()
        if last and last.resolved_kind in ('in', 'break_in', 'lunch_in') and ts - last.ts < timedelta(hours=16):
            return prev
    else:
        # v1.62.6 (item 24): without a shift past midnight, a punch after the day-change hour (22:00 in, 06:00 out) made two missing
        # punches. Now it closes yesterday's open 'in' when it is within the maximum shift length (the rule's maximum hours, else
        # MAX_SHIFT_HOURS) – unless today's own shift has (nearly) started. A next-morning 'in' after a forgotten 'out' is longer.
        last = M.Punch.objects.filter(employee_id=employee.id, is_void=False, work_date=prev).order_by('-ts').first()
        if last and last.resolved_kind in ('in', 'break_in', 'lunch_in') and last.ts < ts:
            max_len = timedelta(hours=float(rule.max_hours or 0) or MAX_SHIFT_HOURS)
            if ts - last.ts <= max_len:
                st = shift_info(employee, d, rule)
                today_start = st.get('start') if st and not st.get('off') else None
                if today_start is None or ts < today_start - timedelta(hours=2):
                    return prev
    return d


def resolve_kinds(punches):
    """Fill resolved_kind: explicit kinds are kept; 'auto' alternates in / out (ignoring break punches)."""
    state = 'out'
    for p in punches:
        if p.kind == 'auto':
            p.resolved_kind = 'in' if state == 'out' else 'out'
        else:
            p.resolved_kind = p.kind
        if p.resolved_kind == 'in':
            state = 'in'
        elif p.resolved_kind == 'out':
            state = 'out'
    return punches


def next_kind(employee_id, day):
    """What an 'auto' punch will be now: in or out."""
    ps = resolve_kinds(list(M.Punch.objects.filter(employee_id=employee_id, work_date=day, is_void=False).order_by('ts')))
    state = 'out'
    for p in ps:
        if p.resolved_kind in ('in', 'out'):
            state = p.resolved_kind
    return 'out' if state == 'in' else 'in'


def _round(dt, rule, is_in):
    step = rule.rounding_minutes or 0
    if not dt or step <= 1 or rule.rounding_mode == 'none':
        return dt
    lt = local(dt)
    base = lt.replace(second=0, microsecond=0)
    m = base.hour * 60 + base.minute
    down = m - m % step
    up = down if (m % step == 0 and lt.second == 0) else down + step
    mode = rule.rounding_mode
    if mode == 'nearest':
        target = down if (m - down) < step / 2 else up
    elif mode == 'strict':
        target = up if is_in else down
    else:
        target = down if is_in else up
    return base.replace(hour=0, minute=0) + timedelta(minutes=target)


def _night_settings():
    """v1.62.6 (item 24): the company's night rules (AttendancePlus.v149.night_settings), read once per payroll run."""
    try:
        from . import v149
        try:
            from PayrollManagement.perf import memo
        except Exception:
            def memo(key, factory):
                return factory()
        return memo(('attendance_night_rules',), v149.night_settings)
    except Exception:
        return {'window_from_law': False, 'non_shift_only': False, 'law_window': ''}


def night_window(rule):
    """v1.62.6 (item 24): (start, end) counted as night. A rule that still has the old standard window 22:00–06:00 counts the law's
    window of the company country when the company setting says so (UAE: 22:00–04:00, Decree-Law 33/2021 Art. 19(3) – sources
    in v149.NIGHT_LAW); a window the company changed is always kept."""
    ns, ne = rule.night_start or time(22, 0), rule.night_end or time(6, 0)
    st = _night_settings()
    if st.get('window_from_law') and st.get('law_window') and (ns.strftime('%H:%M'), ne.strftime('%H:%M')) == ('22:00', '06:00'):
        a, b = st['law_window'].split('–')
        return time(*map(int, a.split(':'))), time(*map(int, b.split(':')))
    return ns, ne


def shift_worker_on(working_shift):
    """v1.62.6 (item 24): works on shifts that day – the planned shift is a night shift or runs past midnight. A day shift (also one
    from a roster – many companies roster their office day shift) or the rule's default hours is not shift work here (legal adviser
    to confirm this reading of Art. 19(3) "workers working based on shifts")."""
    ws = working_shift or {}
    if not ws or ws.get('source') == 'rule':
        return False
    return bool(ws.get('night_shift')) or bool(
        ws.get('start') and ws.get('end') and local(ws['end']).date() > local(ws['start']).date())


def _night_minutes(intervals, rule):
    total = 0
    n_start, n_end = night_window(rule)   # v1.62.6 (item 24): the law's window where it applies
    for a, b in intervals:
        la, lb = local(a), local(b)
        d = la.date() - timedelta(days=1)
        while d <= lb.date():
            ns = aware(d, n_start)
            ne = aware(d, n_end)
            if ne <= ns:
                ne += timedelta(days=1)
            lo, hi = max(la, ns), min(lb, ne)
            if hi > lo:
                total += minutes(hi - lo)
            d += timedelta(days=1)
    return total


# v1.107.2 (QA): a company that keeps no attendance (Setup guide › Calendar and attendance, "We do not record attendance") – the nightly
# job marked every working day without a punch "absent", and the attendance screens, reports and final settlement showed them
RECORDED_KEY = 'attendance_recorded'


def attendance_recorded():
    """False when the company said it does not record attendance; True otherwise (also when never chosen – the rules decide)."""
    try:
        from django.apps import apps as _apps
        r = _apps.get_model('ZeoApps', 'CompanyOption').objects.filter(key=RECORDED_KEY).first()
        return not (r and (r.value or {}).get('recorded') is False)
    except Exception:   # noqa: BLE001
        return True


def set_attendance_recorded(on, user=None):
    """Saves the choice and re-checks the days it changes (in the background when the job queue is up): when switched off, the
    absent days become "present (no punch needed)"; when switched on again, those days are checked against the punches."""
    from django.apps import apps as _apps
    from django.db import connection, transaction
    from django.utils import timezone
    on = bool(on)
    if attendance_recorded() == on and _apps.get_model('ZeoApps', 'CompanyOption').objects.filter(key=RECORDED_KEY).exists():
        return 0
    _apps.get_model('ZeoApps', 'CompanyOption').objects.update_or_create(
        key=RECORDED_KEY, defaults={'value': {'recorded': on, 'at': timezone.now().isoformat(), 'by': getattr(user, 'email', '') or ''}})
    _since_cache.clear()   # v1.107.10
    schema = connection.schema_name

    def go():
        try:
            from .tasks import recheck_absences
            recheck_absences.delay(schema)
        except Exception:   # no job queue: do it now
            recheck_absences_now()
    transaction.on_commit(go)
    return 1


def recheck_absences_now():
    """Recomputes the days whose status depends on the choice above: absent days, and days marked present because no punch was needed."""
    from django.db.models import Q
    n = 0
    qs = M.AttendanceDay.objects.filter(Q(status__in=('absent', 'half_day')) | Q(flags__no_punch_exempt=True)).values_list('employee_id', 'date')
    for emp_id, day in list(qs):
        try:
            recompute_day(emp_id, day, sync_calendar=False)
            n += 1
        except Exception:   # noqa: BLE001 – one day never stops the others
            log.exception('attendance re-check of employee %s on %s', emp_id, day)
    return n


_since_cache = {}


def recording_since():
    """v1.107.10 (QA 19, P-01): the company day from which a working day without a punch can be absent – the day the company chose
    "We record attendance" (setup step 6 / HR features). None when it was never chosen (companies made before 1.107.2: as before)."""
    import time as _t
    from django.db import connection
    key = connection.schema_name
    hit = _since_cache.get(key)
    if hit and hit[0] > _t.time():
        return hit[1]
    since = None
    try:
        from django.apps import apps as _apps
        from django.utils.dateparse import parse_datetime
        o = _apps.get_model('ZeoApps', 'CompanyOption').objects.filter(key=RECORDED_KEY).first()
        v = (o.value or {}) if o else {}
        if v.get('recorded') is not False and v.get('at'):
            at = parse_datetime(str(v['at']))
            if at is not None:
                from zeo.tz import company_zone_name, zone
                from django.utils import timezone as djtz
                since = djtz.localtime(at, zone(company_zone_name(key))).date()
        # v1.107.14 (H5): punches imported for months before that day prove attendance was recorded then – a company that goes
        # live after the months it imports (backlog, migration) had no absences at all. From the first punch ZEO holds, a working
        # day without a punch is absent again; a company with no punch before go-live (QA 19) keeps its go-live day.
        if since is not None:
            from django.db.models import Min
            first = M.Punch.objects.filter(is_void=False).aggregate(d=Min('work_date'))['d']
            if first is not None and first < since:
                since = first
    except Exception:   # noqa: BLE001
        since = None
    _since_cache[key] = (_t.time() + 60, since)
    return since


def _absence_exempt(employee, rule, day=None):
    if not rule.mark_absent_if_no_punch:
        return True
    if not attendance_recorded():
        return True
    # v1.107.10 (QA 19, P-01): before the company recorded attendance in ZEO nobody could punch – a new company that went live on
    # 13 December had every working day of 1–11 December marked absent for its first employee, and the trial payroll took 7 days
    # of pay (AED 5,833) off him. Those days are not absences.
    since = recording_since() if day is not None else None
    if since and day < since:
        return True
    if rule.exempt_manual_source and (employee.attendance_source or 'manual') == 'manual':
        return True
    if employee.emp_ctgry_id_id and employee.emp_ctgry_id_id in [int(x) for x in (rule.exempt_category_ids or []) if str(x).isdigit()]:
        return True
    if employee.id in [int(x) for x in (rule.exempt_employee_ids or []) if str(x).isdigit()]:
        return True
    return False


@in_employee_zone
def _legacy_punches(employee, day):
    """No punches in AttendancePlus: use the calendars Attendance row (manual entry / old import)."""
    from calendars.models import Attendance
    att = Attendance.objects.filter(employee=employee, date=day).first()
    out = []
    if att and att.check_in_time:
        tin = aware(day, att.check_in_time)
        out.append(M.Punch(employee_id=employee.id, ts=tin, kind='in', resolved_kind='in', source='manual', work_date=day))
        if att.check_out_time:
            tout = aware(day, att.check_out_time)
            if tout <= tin:
                tout += timedelta(days=1)
            out.append(M.Punch(employee_id=employee.id, ts=tout, kind='out', resolved_kind='out', source='manual', work_date=day))
    return out


def _dec(v, default=0):
    try:
        return Decimal(str(v)) if v not in (None, '') else Decimal(str(default))
    except Exception:
        return Decimal(str(default))


@in_employee_zone
def compute(employee, day, rule=None, at=None):
    """The daily result as a dict (not saved)."""
    rule = rule or rule_for(employee, day)   # v1.67.12 (effective): the rule of that day
    at = at or now()
    sh = shift_info(employee, day, rule)
    off_kind, off_label = is_off_day(employee, day, sh)
    # v1.67.0 (item 25a): on a day of a Ramadan period the shift has its Ramadan times or ends earlier by the reduction (UAE private
    # sector: 2 h a day, Decree-Law 33/2021 Art. 17(4) / Cabinet Resolution 1/2022 Art. 15(2) – sources in v167.RAMADAN_LAW); the rule's
    # minimum hours and daily overtime threshold are lowered by the same hours (a copy of the rule – the rule object is shared)
    from . import v167 as _V167
    sh, rule, _ramadan = _V167.apply_ramadan(employee, day, sh, rule, aware, minutes)
    lv = leave_on(employee, day)
    punches = list(M.Punch.objects.filter(employee_id=employee.id, work_date=day, is_void=False).order_by('ts'))
    resolve_kinds(punches)
    legacy = False
    if not punches:
        punches = _legacy_punches(employee, day)
        legacy = bool(punches)

    working_shift = sh if sh and not sh.get('off') else None
    r = {
        'employee_id': employee.id, 'date': day, 'branch_id': employee.emp_branch_id_id,
        'shift_id': (sh or {}).get('shift_id'), 'shift_name': (sh or {}).get('name', '') or '',
        'shift_start': working_shift and working_shift.get('start'), 'shift_end': working_shift and working_shift.get('end'),
        'rule_id': rule.id, 'first_in': None, 'last_out': None, 'worked_minutes': 0, 'break_minutes': 0,
        'late_minutes': 0, 'early_minutes': 0, 'ot_minutes': 0, 'ot_type': '', 'ot_rate': Decimal('1'),
        'night_minutes': 0, 'status': 'not_marked', 'is_late': False, 'is_early': False, 'is_night_shift': False,
        'missing_punch': False, 'over_max_hours': False, 'punch_count': len(punches),
        'sources': sorted({p.source for p in punches}), 'flags': {},
    }
    flags = r['flags']
    if _ramadan:
        flags['ramadan'] = _ramadan   # v1.67.0 (item 25a)
    if legacy:
        flags['from_attendance_row'] = True
    if employee.emp_joined_date and day < employee.emp_joined_date:
        flags['before_joining'] = True
        return r

    # ---- intervals from punches
    ins = [p for p in punches if p.resolved_kind == 'in']
    outs = [p for p in punches if p.resolved_kind == 'out']
    first_in = ins[0].ts if ins else None
    last_out = None
    if first_in:
        later = [p for p in outs if p.ts > first_in]
        last_out = later[-1].ts if later else None
    open_in = bool(first_in) and (not last_out or (ins and ins[-1].ts > last_out))
    first_in_r = _round(first_in, rule, True)
    last_out_r = _round(last_out, rule, False)
    r['first_in'], r['last_out'] = first_in, last_out

    intervals, breaks, taken_break = [], 0, False
    cur = None
    brk_start = None
    for p in punches:
        k = p.resolved_kind
        t = p.ts
        if p is (ins[0] if ins else None):
            t = first_in_r
        if last_out is not None and p.ts == last_out and k == 'out':
            t = last_out_r
        if k == 'in':
            if cur is None:
                cur = t
        elif k == 'out':
            if cur is not None and t > cur:
                intervals.append((cur, t))
            elif cur is None and intervals and t > intervals[-1][1]:
                intervals[-1] = (intervals[-1][0], t)   # a second clock-out without a clock-in: the later one counts
            cur = None
        elif k in ('break_out', 'lunch_out'):
            brk_start = t
        elif k in ('break_in', 'lunch_in'):
            if brk_start is not None and t > brk_start:
                breaks += minutes(t - brk_start)
                taken_break = True
            brk_start = None
    # gaps between an out and the next in count as time away (break)
    gaps = 0
    for (a1, b1), (a2, b2) in zip(intervals, intervals[1:]):
        if a2 > b1:
            gaps += minutes(a2 - b1)
    gross = sum(minutes(b - a) for a, b in intervals)
    split_gap = int((working_shift or {}).get('split_gap_minutes') or 0)
    shift_break = ((working_shift or {}).get('break_minutes') or 0) - split_gap or rule.break_minutes or 0
    if (working_shift or {}).get('ramadan_break'):   # v1.67.22 (pending C7): the Ramadan break (also 0) – not the rule's break
        shift_break = int(working_shift.get('break_minutes') or 0)
    if split_gap:   # v1.62.0 split shift: the gap between the parts is the break – the rule's break was deducted on top (8 h → 7 h)
        shift_break = max(0, ((working_shift or {}).get('break_minutes') or 0) - split_gap)
    deduct = 0
    if taken_break:
        deduct = max(0, breaks - shift_break) if rule.break_paid else breaks
    elif gross and rule.auto_deduct_break and not rule.break_paid and gaps == 0 \
            and Decimal(gross) / 60 >= _dec(rule.auto_deduct_after_hours):
        deduct = shift_break
        flags['auto_break'] = shift_break
    r['break_minutes'] = (breaks if taken_break else (deduct if 'auto_break' in flags else 0)) + gaps
    worked = max(0, gross - deduct)
    segs = (working_shift or {}).get('segments') or []
    if len(segs) >= 2 and intervals:   # v1.61.0 split shift: time present between the parts is not working time
        windows = [(a[1], b[0]) for a, b in zip(segs, segs[1:])]
        inside = sum(max(0, minutes(min(b, wb) - max(a, wa))) for a, b in intervals for wa, wb in windows if min(b, wb) > max(a, wa))
        if inside:
            worked = max(0, worked - inside)
            r['break_minutes'] += inside
            flags['split_gap_minutes'] = inside

    # ---- max hours
    max_h = _dec((working_shift or {}).get('max_hours') or rule.max_hours)
    if max_h > 0 and worked > max_h * 60:
        r['over_max_hours'] = True
        if rule.max_hours_action == 'cap':
            flags['capped_from'] = worked
            worked = int(max_h * 60)
    r['worked_minutes'] = worked

    # ---- night
    r['night_minutes'] = _night_minutes(intervals, rule)
    r['is_night_shift'] = bool((working_shift or {}).get('night_shift')) or (
        r['night_minutes'] >= (rule.night_min_minutes or 0) and r['night_minutes'] > 0)
    # v1.62.6 (item 24): the night overtime rate only for workers not on shifts when the company setting says so (UAE default,
    # Art. 19(3): "The workers working based on shifts shall be excluded from this clause.")
    night_rate = r['is_night_shift']
    if night_rate and _night_settings().get('non_shift_only') and shift_worker_on(working_shift):
        night_rate = False
        flags['night_rate_not_for_shift'] = True

    # ---- base status
    if lv and not lv.dis_half_day:
        r['status'] = 'leave'
        flags['leave_type'] = getattr(lv.leave_type, 'name', '')
    elif off_kind:
        r['status'] = off_kind
        flags['off'] = off_label
    is_workday = r['status'] == 'not_marked'
    half_leave = bool(lv and lv.dis_half_day)
    if half_leave:
        flags['half_day_leave'] = getattr(lv.leave_type, 'name', '')

    shift_end_for_missing = (working_shift or {}).get('end') or aware(day, time(23, 59))
    if first_in and open_in:
        if at > shift_end_for_missing + timedelta(hours=float(rule.missing_punch_after_hours or 0)):
            r['missing_punch'] = True
    if first_in and not last_out and not r['missing_punch']:
        flags['in_progress'] = True

    if is_workday:
        if not punches:
            if day < today() or (day == today() and working_shift and at > working_shift['end']):
                if _absence_exempt(employee, rule, day):
                    r['status'] = 'present'
                    flags['no_punch_exempt'] = True
                else:
                    r['status'] = 'half_day' if half_leave else 'absent'
            else:
                r['status'] = 'not_marked'
        elif r['missing_punch']:
            r['status'] = 'missing_punch'
        else:
            r['status'] = 'present'

    # ---- late / early (working day with a shift)
    if is_workday and working_shift and first_in:
        g_in = working_shift.get('grace_in')
        g_in = rule.grace_in_minutes if g_in is None else int(g_in)
        start = working_shift['start']
        if half_leave and lv.half_day_period == 'first_half':
            start = start + (working_shift['end'] - start) / 2
        if first_in_r > start + timedelta(minutes=g_in):
            base = start if rule.late_from == 'shift_start' else start + timedelta(minutes=g_in)
            r['late_minutes'] = minutes(first_in_r - base)
            r['is_late'] = r['late_minutes'] > 0
        if last_out:
            g_out = working_shift.get('grace_out')
            g_out = rule.grace_out_minutes if g_out is None else int(g_out)
            end = working_shift['end']
            if half_leave and lv.half_day_period == 'second_half':
                end = working_shift['start'] + (end - working_shift['start']) / 2
            if last_out_r < end - timedelta(minutes=g_out):
                r['early_minutes'] = minutes(end - last_out_r)
                r['is_early'] = True
        if len(segs) >= 2:   # v1.61.0 split shift: late back after the gap, early out before it
            g_in2 = working_shift.get('grace_in')
            g_in2 = rule.grace_in_minutes if g_in2 is None else int(g_in2)
            g_out2 = working_shift.get('grace_out')
            g_out2 = rule.grace_out_minutes if g_out2 is None else int(g_out2)
            missed = 0
            for (s1, e1), (s2, e2) in zip(segs, segs[1:]):
                outs_gap = [p.ts for p in punches if p.resolved_kind == 'out' and s1 < p.ts <= s2]
                ins_back = [p.ts for p in punches if p.resolved_kind == 'in' and e1 <= p.ts < e2]
                if outs_gap and min(outs_gap) < e1 - timedelta(minutes=g_out2):
                    r['early_minutes'] += minutes(e1 - min(outs_gap))
                    r['is_early'] = True
                if ins_back and min(ins_back) > s2 + timedelta(minutes=g_in2):
                    base = s2 if rule.late_from == 'shift_start' else s2 + timedelta(minutes=g_in2)
                    r['late_minutes'] += minutes(min(ins_back) - base)
                    r['is_late'] = True
                if not any(min(b, e2) > max(a, s2) for a, b in intervals) and (not last_out or last_out < s2):
                    missed += 1
            if missed:
                flags['missed_parts'] = missed
        _sl = short_leave_minutes(employee, day)   # v1.62.4 (item 81): approved short leave covers the late / early minutes
        if _sl:
            late_cover = min(r['late_minutes'], _sl.get('first_half', 0) + _sl.get('any', 0))
            r['late_minutes'] -= late_cover
            left_any = max(_sl.get('any', 0) - max(late_cover - _sl.get('first_half', 0), 0), 0)
            r['early_minutes'] -= min(r['early_minutes'], _sl.get('second_half', 0) + left_any)
            r['is_late'], r['is_early'] = r['late_minutes'] > 0, r['early_minutes'] > 0
            flags['short_leave_minutes'] = sum(_sl.values())
        if r['status'] == 'present':
            worst = None
            if rule.late_tolerance_minutes and r['late_minutes'] > rule.late_tolerance_minutes and rule.late_beyond_action != 'none':
                worst = rule.late_beyond_action
                flags['late_beyond_tolerance'] = True
            if rule.early_tolerance_minutes and r['early_minutes'] > rule.early_tolerance_minutes and rule.early_beyond_action != 'none':
                flags['early_beyond_tolerance'] = True
                if worst != 'absent':
                    worst = rule.early_beyond_action
            if worst:
                r['status'] = worst

    # ---- minimum hours (complete days only)
    if is_workday and r['status'] == 'present' and first_in and last_out and not half_leave:
        full = _dec((working_shift or {}).get('min_hours') or rule.min_hours_full_day)
        half = _dec((working_shift or {}).get('half_day_hours') or rule.min_hours_half_day)
        paid = worked + int(flags.get('short_leave_minutes') or 0)   # v1.62.4 (item 81): short leave hours count as paid time
        if full > 0 and paid < full * 60:
            if half > 0 and paid < half * 60:
                r['status'] = 'absent'
            else:
                r['status'] = 'half_day'
            flags['below_min_hours'] = True
    elif is_workday and half_leave and r['status'] == 'present':
        r['status'] = 'half_day'

    # v1.67.0 (item 25d): a shift from a rest day / public holiday into a working day (or back) – with the rule's "Rest-day and
    # holiday hours by the calendar date" the hours count on the calendar date they fall on: only the hours on the rest day / holiday
    # are rest-day / holiday overtime (before, and with "by the shift start date": the whole shift took the start date's kind)
    _split = None
    if _V167.rule_extras(rule)['rest_day_hours_by'] == 'calendar' and intervals and worked and r['status'] != 'leave':
        by = _V167.minutes_by_date(intervals, local, minutes)
        if len(by) > 1:
            kinds = {}
            for dd in by:
                if dd == day:
                    kinds[dd] = r['status'] if r['status'] in ('holiday', 'weekly_off') else None
                else:
                    kinds[dd] = is_off_day(employee, dd, shift_info(employee, dd, rule))[0]
            if len({bool(k) for k in kinds.values()}) > 1:
                off_m = sum(m for dd, m in by.items() if kinds[dd])
                _split = {'by_date': {dd.isoformat(): m for dd, m in sorted(by.items())}, 'off_minutes': off_m,
                          'work_minutes': sum(by.values()) - off_m,
                          'kinds': {dd.isoformat(): (k or 'working') for dd, k in sorted(kinds.items())},
                          'off_type': 'HOLIDAY' if 'holiday' in kinds.values() else 'WEEKEND'}
                flags['hours_by_calendar'] = _split

    # ---- overtime
    r.update(_overtime(employee, rule, r, working_shift, worked, is_workday, half_leave, night_rate, _split))   # v1.62.6 (item 24)
    return r


def _ot_rate(employee, rule, ot_type, night=False):
    # v1.107.19 (QA P1 r5): an overtime entry of the type "Night OT" (22:00–04:00, Art. 19) is paid at the night rate – before it
    # fell through to the normal rate (1.25 instead of at least 1.50)
    if ot_type == 'NIGHT':
        if rule.ot_rate_night:
            return Decimal(str(rule.ot_rate_night))
        try:
            from PayrollManagement.utils import get_ot_rate
            v = get_ot_rate(employee, 'NIGHT')
            if v:
                return Decimal(str(v))
        except Exception:
            pass
        try:
            from .v149 import default_rate
            return default_rate('NORMAL', True)
        except Exception:
            return Decimal('1.50')
    val ={'NORMAL': rule.ot_rate_normal, 'WEEKEND': rule.ot_rate_weekend, 'HOLIDAY': rule.ot_rate_holiday}.get(ot_type)
    if night and ot_type == 'NORMAL' and rule.ot_rate_night:
        val = rule.ot_rate_night
    if val:
        return Decimal(str(val))
    try:
        from PayrollManagement.utils import get_ot_rate
        v = get_ot_rate(employee, ot_type)
        if v:
            return Decimal(str(v))
    except Exception:
        pass
    try:   # v1.49.0: the overtime law of the company country (was always the UAE rates)
        from .v149 import default_rate
        return default_rate(ot_type, night)
    except Exception:
        return {'NORMAL': Decimal('1.25'), 'WEEKEND': Decimal('1.50'), 'HOLIDAY': Decimal('1.50')}[ot_type]


def _overtime(employee, rule, r, working_shift, worked, is_workday, half_leave, night_rate=None, split=None):
    out = {'ot_minutes': 0, 'ot_type': '', 'ot_rate': Decimal('1')}
    r['flags'].pop('rest_day_ot', None)   # v1.67.0 (item 25d)
    if not (employee.emp_ot_applicable and rule.ot_enabled) or not worked or r['status'] in ('leave',):
        return out
    if r['status'] in ('holiday', 'weekly_off'):
        ot_type = 'HOLIDAY' if r['status'] == 'holiday' else 'WEEKEND'
        extra = worked
        if split:   # v1.67.0 (item 25d): only the hours on the rest day / holiday – the hours on the working day are not overtime
            extra = max(0, worked - int(split['work_minutes']))
    else:
        if not r['last_out'] or r['status'] in ('missing_punch', 'absent') or half_leave:
            return out
        ot_type = 'NORMAL'
        if rule.ot_basis == 'shift' and working_shift:
            sched = minutes(working_shift['end'] - working_shift['start'])
            if not rule.break_paid:
                sched -= (int(working_shift.get('break_minutes') or 0) if working_shift.get('ramadan_break')   # v1.67.22 (pending C7)
                          else (working_shift.get('break_minutes') or rule.break_minutes or 0))
            else:   # v1.61.0 the time between the parts of a split shift is never paid
                sched -= int(working_shift.get('split_gap_minutes') or 0)
            extra = worked - sched
        else:
            extra = worked - int(_dec(rule.ot_daily_threshold_hours, 8) * 60)
        after = working_shift.get('ot_after_minutes') if working_shift else None
        after = rule.ot_after_minutes if after is None else int(after)
        extra -= after
    if extra < (rule.ot_min_minutes or 0):
        extra = 0
    cap = _dec(rule.ot_max_hours_per_day)
    if cap > 0:
        extra = min(extra, int(cap * 60))
    extra = max(0, int(extra))
    night = r.get('is_night_shift') if night_rate is None else night_rate
    out.update(ot_minutes=extra, ot_type=ot_type if extra else '',
               ot_rate=_ot_rate(employee, rule, ot_type, night)   # v1.62.6 (item 24)
               if extra else Decimal('1'))
    # v1.62.11 (item 255): the night rate only for the overtime hours inside the night window (UAE 22:00–04:00), the normal overtime
    # rate for the rest – 20:00–06:00 all overtime: 6 h × night rate + 4 h × normal rate (before: 10 h × night rate). The overtime
    # hours count as night hours first, up to the night minutes worked that day (22:00–08:00 with 2 h overtime: 2 h at the night rate,
    # as 1.62.6). Kept in the day's flags (night_ot_minutes / night_ot_rate / day_ot_rate); ot_rate is the blended rate (2 decimals,
    # shown on screens) and weighted_ot() gives the exact weighted hours.
    r['flags'].pop('night_ot_minutes', None)
    r['flags'].pop('night_ot_rate', None)
    r['flags'].pop('day_ot_rate', None)
    if extra and night and ot_type == 'NORMAL':
        night_ot = min(extra, int(r.get('night_minutes') or 0))
        day_rate = _ot_rate(employee, rule, ot_type, False)
        if 0 < night_ot < extra and day_rate != out['ot_rate']:
            nr = out['ot_rate']
            r['flags'].update(night_ot_minutes=night_ot, night_ot_rate=str(nr), day_ot_rate=str(day_rate))
            out['ot_rate'] = ((nr * night_ot + day_rate * (extra - night_ot)) / extra).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
    # v1.67.0 (item 25d): a working day's shift running into a rest day / holiday – the hours on that calendar date are rest-day /
    # holiday overtime (a second overtime row of the day, flags rest_day_ot); the normal overtime of the day is what is left above them
    if split and ot_type == 'NORMAL' and split.get('off_minutes'):
        rd = int(split['off_minutes'])
        if rd >= (rule.ot_min_minutes or 0):
            t2 = split.get('off_type') or 'WEEKEND'
            r['flags']['rest_day_ot'] = {'type': t2, 'minutes': rd, 'rate': str(_ot_rate(employee, rule, t2, False))}
            if out['ot_minutes']:
                left = max(0, out['ot_minutes'] - rd)
                out.update(ot_minutes=left, ot_type=ot_type if left else '', ot_rate=out['ot_rate'] if left else Decimal('1'))
    return out


def weighted_ot(hours, day_rate, flags=None):
    """v1.62.11 (item 255): overtime hours × their rate for one day – a day whose overtime is partly in the night window
    (flags night_ot_minutes) pays the night part at the night rate and the rest at the normal overtime rate."""
    h = Decimal(str(hours or 0))
    f = flags or {}
    if f.get('night_ot_minutes') and f.get('night_ot_rate') and f.get('day_ot_rate'):
        nh = min(h, Decimal(int(f['night_ot_minutes'])) / Decimal(60))
        return nh * Decimal(str(f['night_ot_rate'])) + (h - nh) * Decimal(str(f['day_ot_rate']))
    return h * Decimal(str(day_rate or 1))


# ----------------------------------------------------------------------------- persist
def _guard():
    return getattr(_local, 'busy', 0)


class _busy:
    def __enter__(self):
        _local.busy = getattr(_local, 'busy', 0) + 1

    def __exit__(self, *a):
        _local.busy -= 1


def recompute_day(employee, day, rule=None, at=None, sync_calendar=True):
    employee = emp(employee)
    rule = rule or rule_for(employee, day)   # v1.67.12 (effective): the rule of that day
    with _busy():
        r = compute(employee, day, rule, at)
        old = M.AttendanceDay.objects.filter(employee_id=employee.id, date=day).first()
        fields = {k: v for k, v in r.items() if k not in ('employee_id', 'date')}
        if old:
            fields['penalty_waived'] = old.penalty_waived
            fields['notified_missing_at'] = old.notified_missing_at if r['missing_punch'] else None
            if old.flags.get('late_penalty'):
                fields['flags']['late_penalty'] = old.flags['late_penalty']
            fields['period_ot_minutes'] = old.period_ot_minutes
        rec, _ = M.AttendanceDay.objects.update_or_create(employee_id=employee.id, date=day, defaults=fields)
        _sync_attendance_row(employee, day, r)
        _period_ot(employee, day, rule)
        rec.refresh_from_db()
        _write_overtime(employee, rec, rule)
        if sync_calendar and day <= today() and r['status'] != 'not_marked':
            try:
                from calendars.utils import sync_attendance_calendar
                sync_attendance_calendar(employee, day, day)
            except Exception:
                log.warning('attendance calendar sync failed', exc_info=True)
    return rec


def _sync_attendance_row(employee, day, r):
    """Keep calendars.Attendance (used by the existing screens, payroll worked_hours) in line."""
    from calendars.models import Attendance
    if r['flags'].get('from_attendance_row'):
        return
    att = Attendance.objects.filter(employee=employee, date=day).first()
    if not r['first_in']:
        return
    tin = local(r['first_in']).time().replace(microsecond=0)
    tout = local(r['last_out']).time().replace(microsecond=0) if r['last_out'] else None
    if att is None:
        att = Attendance(employee=employee, date=day)
    att.check_in_time = tin
    att.check_out_time = tout
    if r['shift_id'] and not att.shift_id:
        from calendars.models import Shift
        att.shift = Shift.objects.filter(pk=r['shift_id']).first()
    if not tout:
        att.total_hours = None
    att.save()


def _period_ot(employee, day, rule):
    """Weekly / monthly thresholds: hours worked above the threshold that are not already daily OT
    are placed on the last worked day of the week / month."""
    wk = _dec(rule.ot_weekly_threshold_hours)
    mo = _dec(rule.ot_monthly_threshold_hours)
    try:   # legacy OvertimeRule WEEKLY / MONTHLY thresholds when the rule has none
        from calendars.models import OvertimeRule
        if not wk:
            x = OvertimeRule.objects.filter(is_active=True, rule_type='WEEKLY', policy__is_active=True, policy__ot_type='NORMAL').first()
            wk = Decimal(x.threshold_hours.total_seconds() / 3600) if x else wk
        if not mo:
            x = OvertimeRule.objects.filter(is_active=True, rule_type='MONTHLY', policy__is_active=True, policy__ot_type='NORMAL').first()
            mo = Decimal(x.threshold_hours.total_seconds() / 3600) if x else mo
    except Exception:
        pass
    if not (employee.emp_ot_applicable and rule.ot_enabled) or (not wk and not mo):
        if M.AttendanceDay.objects.filter(employee_id=employee.id, period_ot_minutes__gt=0, date__year=day.year, date__month=day.month).exists():
            M.AttendanceDay.objects.filter(employee_id=employee.id, date__year=day.year, date__month=day.month).update(period_ot_minutes=0)
        return
    if wk:   # the weekly threshold is used when set, otherwise the monthly one
        a = day - timedelta(days=day.weekday())
        b, thr = a + timedelta(days=6), wk
    else:
        a = day.replace(day=1)
        b, thr = (a + timedelta(days=32)).replace(day=1) - timedelta(days=1), mo
    days = list(M.AttendanceDay.objects.filter(employee_id=employee.id, date__range=(a, b)).order_by('date'))
    normal = [d for d in days if d.status in ('present', 'half_day') and d.worked_minutes]
    before = {d.pk: d.period_ot_minutes for d in days}
    for d in days:
        d.period_ot_minutes = 0
    total = sum(d.worked_minutes for d in normal)
    daily = sum(d.ot_minutes for d in normal)
    extra = int(total - thr * 60 - daily)
    if extra > 0 and normal:
        normal[-1].period_ot_minutes = extra
    for d in days:
        if d.period_ot_minutes != before[d.pk]:
            d.save(update_fields=['period_ot_minutes'])
            if d.date != day:
                _write_overtime(employee, d, rule)


def _write_overtime(employee, rec, rule):
    """The ONE place attendance overtime rows are written: one row per employee / day / OT type.
    Approval is kept unless the hours went up; with "needs approval" off the row is approved at once.
    Manual OT rows are never touched."""
    from calendars.models import EmployeeOvertime
    total = (rec.ot_minutes or 0) + (rec.period_ot_minutes or 0)
    ot_type = rec.ot_type or ('NORMAL' if total else '')
    rows = EmployeeOvertime.objects.filter(employee=employee, date=rec.date).exclude(source='MANUAL')
    # v1.67.0 (item 25d): the rest-day / holiday hours of a shift running into a rest day are a second row of the day
    extra = (rec.flags or {}).get('rest_day_ot') if isinstance(rec.flags, dict) else None
    if extra and extra.get('minutes') and extra.get('type') and extra['type'] != ot_type:
        rows.exclude(ot_type__in=[ot_type, extra['type']] if total else [extra['type']]).delete()
        _write_ot_row(employee, rec.date, extra['type'], int(extra['minutes']), rule)
        if not total:
            return
    else:
        extra = None
    if not total:
        rows.delete()
        return
    if extra is None:
        rows.exclude(ot_type=ot_type).delete()
    _write_ot_row(employee, rec.date, ot_type, total, rule)


def _write_ot_row(employee, day, ot_type, total, rule):
    """One attendance overtime row (employee / day / type) – the body of _write_overtime before v1.67.0, unchanged."""
    from calendars.models import EmployeeOvertime
    hours = (Decimal(total) / Decimal(60)).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
    row = EmployeeOvertime.objects.filter(employee=employee, date=day, ot_type=ot_type).first()
    if row and row.source == 'MANUAL':
        return
    auto_ok = not rule.ot_needs_approval
    if row is None:
        EmployeeOvertime.objects.create(employee=employee, date=day, ot_type=ot_type, slab='OT', hours=hours,
                                        approved=auto_ok, source='ATTENDANCE')
        return
    changed = []
    if row.hours != hours:
        if hours > row.hours and not auto_ok:
            row.approved = False
            changed.append('approved')
        row.hours = hours
        changed.append('hours')
    if auto_ok and not row.approved:
        row.approved = True
        changed.append('approved')
    if changed:
        row.save(update_fields=list(set(changed)))


def recompute_from_attendance(attendance):
    """Hook for calendars.Attendance.save (manual entry, imports, old punch screens)."""
    if _guard():
        return
    try:
        recompute_day(attendance.employee, attendance.date)
    except Exception:
        log.exception('AttendancePlus recompute failed for attendance %s', attendance.pk)


# ----------------------------------------------------------------------------- punches
class PunchError(Exception):
    pass


@in_employee_zone   # v1.73.16 a device's local time and the punch's day in the employee's branch zone
def add_punch(employee, ts=None, kind='auto', source='web', *, device=None, kiosk=None, device_ref='', ip='',
              lat=None, lng=None, location='', photo=None, verified_by='', user_id=None, correction=None,
              note='', check=True, recompute=True):
    """Store a punch (idempotent on employee + time) and recompute its work day.
    Returns (punch, created)."""
    employee = emp(employee)
    ts = as_aware(ts) or now()
    ts = ts.replace(microsecond=0)
    rule = rule_for(employee)
    existing = M.Punch.objects.filter(employee_id=employee.id, ts=ts).first()
    if existing:
        return existing, False
    if check:
        if rule.min_minutes_between_punches and source not in ('device', 'import', 'correction'):
            last = M.Punch.objects.filter(employee_id=employee.id, is_void=False).order_by('-ts').first()
            if last and abs((ts - last.ts).total_seconds()) < rule.min_minutes_between_punches * 60 and kind in ('auto', last.kind):
                raise PunchError(tr('You punched less than {0} minute(s) ago. Wait a moment and try again.', rule.min_minutes_between_punches))
    day = work_date_for(employee, ts, rule)
    if kind == 'auto' and source not in ('device', 'import'):
        kind = next_kind(employee.id, day)
    with transaction.atomic():
        p = M.Punch.objects.create(employee_id=employee.id, ts=ts, kind=kind, source=source, work_date=day,
                                   device=device, kiosk=kiosk, device_ref=device_ref or '', ip=ip or '',
                                   lat=lat, lng=lng, location=location or '', photo=photo, verified_by=verified_by or '',
                                   created_by_id=user_id, correction=correction, note=note or '')
    ps = resolve_kinds(list(M.Punch.objects.filter(employee_id=employee.id, work_date=day, is_void=False).order_by('ts')))
    for x in ps:
        M.Punch.objects.filter(pk=x.pk).exclude(resolved_kind=x.resolved_kind).update(resolved_kind=x.resolved_kind)
    p.refresh_from_db()
    if recompute:
        recompute_day(employee, day, rule)
    return p, True


# ----------------------------------------------------------------------------- summaries
def day_summary(employee, start, end):
    from django.db.models import Sum, Count, Q
    qs = M.AttendanceDay.objects.filter(employee_id=employee.id, date__range=(start, end))
    a = qs.aggregate(
        late_count=Count('id', filter=Q(is_late=True)), late_minutes=Sum('late_minutes'),
        early_count=Count('id', filter=Q(is_early=True)), early_minutes=Sum('early_minutes'),
        absent_days=Count('id', filter=Q(status='absent')), missing=Count('id', filter=Q(status='missing_punch') | Q(missing_punch=True)),
        half=Count('id', filter=Q(status='half_day')), present=Count('id', filter=Q(status__in=('present', 'half_day', 'missing_punch'))),
        brk=Sum('break_minutes'), worked=Sum('worked_minutes'), night=Count('id', filter=Q(is_night_shift=True)),
        night_minutes=Sum('night_minutes'),
    )
    return {k: (v or 0) for k, v in a.items()}


def nightly(day=None):
    """Recompute yesterday (and flag missing punches) for every active employee of the current company."""
    from EmpManagement.models import emp_master
    day = day or (today() - timedelta(days=1))
    n = 0
    for e in emp_master.objects.filter(is_active=True).select_related('emp_branch_id'):
        try:
            recompute_day(e, day)
            n += 1
        except Exception:
            log.exception('nightly attendance failed for %s', e.pk)
    notify_missing_punches()
    return n


def notify_missing_punches():
    from EmpManagement.models import emp_master
    sent = 0
    for d in M.AttendanceDay.objects.filter(missing_punch=True, notified_missing_at__isnull=True, date__gte=today() - timedelta(days=7)):
        e = emp_master.objects.filter(pk=d.employee_id).select_related('users').first()
        if not e:
            continue
        try:
            from zeo.module_helpers import notify
            notify(employee=e, title=tmsg('Missing punch – please request a correction'),
                   message=tmsg('You have a clock-in without a clock-out on {0:%d/%m/%Y}. Open My attendance and request a correction.', d.date),
                   notification_type='attendance')
        except Exception:
            pass
        d.notified_missing_at = now()
        d.save(update_fields=['notified_missing_at'])
        sent += 1
    return sent


def refresh_missing(employee_ids=None):
    """Re-check open days so a missing punch shows up once the shift end + N hours has passed."""
    qs = M.AttendanceDay.objects.filter(flags__in_progress=True)
    if employee_ids is not None:
        qs = qs.filter(employee_id__in=employee_ids)
    from EmpManagement.models import emp_master as _E
    gone = set(qs.exclude(employee_id__in=_E.objects.values('pk')).values_list('employee_id', flat=True))
    if gone:   # v1.73.19 (item 10): open days of a deleted employee stopped the hourly job for the whole company (DoesNotExist)
        qs.filter(employee_id__in=gone).delete()
    for d in qs.exclude(employee_id__in=gone)[:500]:
        try:
            recompute_day(d.employee_id, d.date, sync_calendar=False)
        except Exception:   # noqa: BLE001 – one day never stops the others
            import logging
            logging.getLogger(__name__).exception('missing punch check of employee %s on %s', d.employee_id, d.date)


def as_date(v):
    if isinstance(v, date_cls):
        return v
    return datetime.strptime(str(v)[:10], '%Y-%m-%d').date()


def tracked_absent_days(employee_id, a, b, exclude_dates=()):
    """v1.107.2 (QA): absent days (no punch on a working day) count against pay and service only for an employee whose attendance is
    recorded – a punch (device, mobile, import) or an attendance row ever, or a source other than "manual". In a company that keeps
    no attendance, the nightly job marked every working day "absent" and the final settlement took them off the salary and the
    gratuity service (Ahmed, 06/12/2026: 2 days, AED 600 and 0.01 year), although the monthly payroll never deducts them."""
    if not attendance_recorded():
        return 0
    try:
        Emp = __import__('django.apps', fromlist=['apps']).apps.get_model('EmpManagement', 'emp_master')
        src = Emp.objects.filter(pk=employee_id).values_list('attendance_source', flat=True).first() or 'manual'
        if src == 'manual' and not M.Punch.objects.filter(employee_id=employee_id).exists():
            from calendars.models import Attendance
            if not Attendance.objects.filter(employee_id=employee_id, check_in_time__isnull=False).exists():
                return 0
    except Exception:   # noqa: BLE001
        pass
    ex = set(exclude_dates or ())
    return sum(1 for d in M.AttendanceDay.objects.filter(employee_id=employee_id, date__range=(a, b), status='absent').values_list('date', flat=True)
               if d not in ex)
