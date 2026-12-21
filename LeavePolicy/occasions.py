"""v1.87.0 (#202) – leave grants by occasion.

An occasion gives days of a leave type to the employees it reaches, on its day:
  birthday            the date of birth, every year
  wedding             the marriage date (an employee date field, e.g. "Marriage date") – once, on the date itself
  work_anniversary    the joining date, every year from the first anniversary
  perfect_attendance  the first day after a month / quarter without an absent or late day
  event               one date for everyone it reaches (National Day, the company's anniversary …)
  custom_date         any employee date field (a field of the employee master or an employee custom date field), every year
Options: days (half days too), paid / unpaid (default: as the leave type), who (categories, departments, branches), use within
(the month of the occasion or N days – the rest lapses), once a year, credited at once or after HR approves, notify the employee.

A grant (LeaveGrant) is one occasion for one employee on one date (never twice: unique). An approved grant is a ledger line
"Leave grant" that adds the days to the balance. A leave of that type approved later takes the days of the open grants first
(LeaveGrantUse, earliest expiry first); a grant paid / unpaid other than its leave type sets the pay of those days in the attendance
calendar, so payroll pays or deducts them (engine.paid_split). What is left when the window ends lapses (ledger line "Lapsed").
The daily job (ZeoAdmin.tasks.daily) looks at the last 7 days, so a day the server was down is caught up; "Run now" previews first.
"""
import logging
from calendar import monthrange
from datetime import date, datetime, timedelta

from django.apps import apps
from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from Translations.i18n import tr

log = logging.getLogger(__name__)
M = apps.get_model
CATCH_UP_DAYS = 7
DATE_FIELDS = {'dob': ('emp_date_of_birth', 'Date of birth'), 'joined': ('emp_joined_date', 'Joining date'),
               'confirmed': ('emp_date_of_confirmation', 'Confirmation date')}


def _models():
    return M('LeavePolicy', 'LeaveOccasion'), M('LeavePolicy', 'LeaveGrant'), M('LeavePolicy', 'LeaveGrantUse')


def date_fields():
    """the date fields an occasion can read: the employee master's and the employee custom fields of type date"""
    out = [{'key': k, 'label': tr(v[1])} for k, v in DATE_FIELDS.items()]
    try:
        for f in M('EmpManagement', 'Emp_CustomField').objects.filter(data_type='date').order_by('emp_custom_field'):
            out.append({'key': 'custom:' + f.emp_custom_field, 'label': f.emp_custom_field})
    except LookupError:
        pass
    return out


def _parse(v):
    if not v:
        return None
    if isinstance(v, date):
        return v
    s = str(v).strip()[:10]
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def emp_date(emp, key, custom=None):
    if not key:
        return None
    if key.startswith('custom:'):
        name = key[7:]
        if custom is not None:
            return _parse(custom.get((emp.pk, name)))
        v = M('EmpManagement', 'Emp_CustomFieldValue').objects.filter(emp_master_id=emp.pk, emp_custom_field=name).values_list('field_value', flat=True).first()
        return _parse(v)
    f = DATE_FIELDS.get(key, (key,))[0]
    return getattr(emp, f, None)


def _same_day(src, d):
    """src's day of the year falls on d (29 Feb → 28 Feb in other years)"""
    if src is None:
        return False
    day = src.day
    if src.month == 2 and src.day == 29 and monthrange(d.year, 2)[1] == 28:
        day = 28
    return src.month == d.month and day == d.day


def occasion_date(occ, emp, d, custom=None):
    """the occasion's date for this employee when it falls on d, else None"""
    k = occ.kind
    if k == 'event':
        return d if occ.event_date == d else None
    if k == 'birthday':
        src = emp.emp_date_of_birth
        return d if _same_day(src, d) and src.year < d.year else None
    if k == 'work_anniversary':
        src = emp.emp_joined_date
        return d if _same_day(src, d) and src.year < d.year else None
    if k == 'wedding':
        src = emp_date(emp, occ.date_field or 'custom:Marriage date', custom)
        if occ.repeat == 'yearly':
            return d if _same_day(src, d) and src.year <= d.year else None
        return d if src == d else None
    if k == 'custom_date':
        src = emp_date(emp, occ.date_field, custom)
        if occ.repeat == 'once':
            return d if src == d else None
        return d if _same_day(src, d) and src.year < d.year else None
    if k == 'perfect_attendance':
        if occ.period == 'quarter':
            if not (d.day == 1 and d.month in (1, 4, 7, 10)):
                return None
        elif d.day != 1:
            return None
        return d if perfect(emp, *period_before(occ, d)) else None
    return None


def period_before(occ, d):
    end = d - timedelta(days=1)
    if occ.period == 'quarter':
        m0 = ((end.month - 1) // 3) * 3 + 1
        return date(end.year, m0, 1), end
    return date(end.year, end.month, 1), end


def perfect(emp, a, b):
    """no absent day and no late check-in from a to b, and attendance recorded (a month nobody marked is not "perfect")"""
    if emp.emp_joined_date and emp.emp_joined_date > a:
        return False
    try:
        D = M('AttendancePlus', 'AttendanceDay')
        days = D.objects.filter(employee_id=emp.pk, date__range=(a, b))
        if days.exists():
            if days.filter(status='absent').exists() or days.filter(is_late=True, penalty_waived=False).exists():
                return False
            return days.filter(status__in=('present', 'half_day')).exists()
    except LookupError:
        pass
    AC = M('calendars', 'AttendanceCalendar')
    cal = AC.objects.filter(employee_id=emp.pk, date__range=(a, b))
    if not cal.exists() or cal.filter(status='Absent').exists():
        return False
    return cal.filter(status='Present').exists()


def reaches(occ, emp):
    if occ.category_ids and emp.emp_ctgry_id_id not in occ.category_ids:
        return False
    if occ.department_ids and emp.emp_dept_id_id not in occ.department_ids:
        return False
    if occ.branch_ids and emp.emp_branch_id_id not in occ.branch_ids:
        return False
    return True


def expiry(occ, d):
    if occ.within == 'month':
        return date(d.year, d.month, monthrange(d.year, d.month)[1])
    if occ.within == 'days' and occ.within_days:
        return d + timedelta(days=int(occ.within_days))
    return None


def pay_label(pay):
    return {'paid': tr('Paid'), 'unpaid': tr('Unpaid')}.get(pay, tr('As the leave type'))


def _custom_values(occs, emp_ids):
    names = {o.date_field[7:] for o in occs if (o.date_field or '').startswith('custom:')}
    if any(o.kind == 'wedding' and not o.date_field for o in occs):
        names.add('Marriage date')
    if not names:
        return {}
    V = M('EmpManagement', 'Emp_CustomFieldValue')
    return {(r['emp_master_id'], r['emp_custom_field']): r['field_value']
            for r in V.objects.filter(emp_custom_field__in=names, emp_master_id__in=emp_ids).values('emp_master_id', 'emp_custom_field', 'field_value')}


def due(day_from, day_to, occasion=None):
    """[(occasion, employee, occasion date)] not granted yet, from day_from to day_to"""
    Occ, Grant, _ = _models()
    occs = [occasion] if occasion is not None else list(Occ.objects.filter(active=True))
    if not occs:
        return []
    E = M('EmpManagement', 'emp_master')
    emps = list(E.objects.filter(is_active=True))
    custom = _custom_values(occs, [e.pk for e in emps])
    have = set(Grant.objects.filter(occasion__in=occs, occasion_date__range=(day_from, day_to)).values_list('occasion_id', 'employee_id', 'occasion_date'))
    out = []
    d = day_from
    while d <= day_to:
        for occ in occs:
            if occ.starts_on and d < occ.starts_on:
                continue
            for e in emps:
                if not reaches(occ, e) or (occ.pk, e.pk, d) in have:
                    continue
                od = occasion_date(occ, e, d, custom)
                if od is None:
                    continue
                if occ.once_a_year and Grant.objects.filter(occasion=occ, employee_id=e.pk, occasion_date__year=od.year).exclude(status='rejected').exists():
                    continue
                out.append((occ, e, od))
        d += timedelta(days=1)
    return out


def _name(e):
    return ('%s %s' % (e.emp_first_name or '', e.emp_last_name or '')).strip()


def give(occ, emp, od, user_id=None, approve=None):
    """make the grant of one occasion for one employee; an approved grant credits the balance at once"""
    _, Grant, _ = _models()
    needs = occ.needs_approval if (occ is not None and approve is None) else not approve
    try:
        with transaction.atomic():
            g = Grant.objects.create(occasion=occ, employee_id=emp.pk, leave_type_id=occ.leave_type_id, days=occ.days, pay=occ.pay,
                                     occasion_date=od, status='pending' if needs else 'approved', expires_on=expiry(occ, od),
                                     reason=tr('{0} {1:%d/%m/%Y}', occ.name, od), created_by_id=user_id)
            if not needs:
                _credit(g, user_id)
    except IntegrityError:
        return None
    if occ.notify:
        _notify(g, emp)
    return g


def _credit(g, user_id=None):
    from . import engine
    row = engine.post(g.employee_id, g.leave_type_id, g.occasion_date, 'grant', float(g.days), note=g.reason[:255], user_id=user_id, move_balance=True)
    g.ledger_id = getattr(row, 'pk', None)
    g.status = 'approved'
    g.decided_by_id = g.decided_by_id or user_id
    g.decided_at = g.decided_at or timezone.now()
    g.save()


def manual(emp_ids, lt_id, days, on, reason, pay='type', within_days=None, user_id=None):
    """HR's grant ("Add days" on the leave balance / Leave grants) – with the same paid / unpaid choice"""
    _, Grant, _ = _models()
    E = M('EmpManagement', 'emp_master')
    out = []
    for e in E.objects.filter(pk__in=emp_ids):
        with transaction.atomic():
            g = Grant.objects.create(occasion=None, employee_id=e.pk, leave_type_id=lt_id, days=days, pay=pay if pay in ('paid', 'unpaid') else 'type',
                                     occasion_date=on, status='approved', reason=(reason or tr('Leave grant'))[:255], created_by_id=user_id,
                                     expires_on=on + timedelta(days=int(within_days)) if within_days else None)
            if days > 0:
                _credit(g, user_id)
            else:   # taking days back: a plain ledger line (no use, no pay)
                from . import engine
                row = engine.post(e.pk, lt_id, on, 'grant', float(days), note=g.reason, user_id=user_id, move_balance=True)
                Grant.objects.filter(pk=g.pk).update(ledger_id=getattr(row, 'pk', None), used=0)
        out.append(g.pk)
    return out


def decide(g, ok, user_id=None, note=''):
    if g.status != 'pending':
        return g
    g.decided_by_id, g.decided_at = user_id, timezone.now()
    if ok:
        _credit(g, user_id)
    else:
        g.status = 'rejected'
        if note:
            g.reason = (g.reason + ' – ' + note)[:255]
        g.save()
    try:
        emp = M('EmpManagement', 'emp_master').objects.get(pk=g.employee_id)
        if g.occasion is None or g.occasion.notify:
            _notify(g, emp)
    except Exception:   # noqa: BLE001
        pass
    return g


def _notify(g, emp):
    try:
        from zeo.module_helpers import notify
        lt = M('calendars', 'leave_type').objects.filter(pk=g.leave_type_id).first()
        name = lt.name if lt else ''
        if g.status == 'approved':
            msg = tr('{0:g} day(s) of {1} were added to your leave balance: {2}.', g.days, name, g.reason)
            if g.expires_on:
                msg += ' ' + tr('Use them by {0:%d/%m/%Y} – the rest lapses.', g.expires_on)
        elif g.status == 'pending':
            msg = tr('{0:g} day(s) of {1} for {2} – waiting for HR approval.', g.days, name, g.reason)
        else:
            msg = tr('The {0:g} day(s) of {1} for {2} were not approved.', g.days, name, g.reason)
        notify(employee=emp, title=tr('Leave grant'), message=msg, notification_type='leave')
    except Exception:   # noqa: BLE001
        log.exception('grant notice %s', g.pk)


def run(day_from, day_to, user_id=None, preview=False, occasion=None):
    rows = due(day_from, day_to, occasion)
    out = []
    for occ, e, od in rows:
        r = {'occasion': occ.name, 'occasion_id': occ.pk, 'employee_id': e.pk, 'employee': _name(e), 'code': e.emp_code, 'date': od,
             'days': occ.days, 'pay': pay_label(occ.pay), 'status': tr('Waiting for approval') if occ.needs_approval else tr('Credited')}
        if not preview:
            g = give(occ, e, od, user_id)
            if g is None:
                continue
            r['grant_id'] = g.pk
        out.append(r)
    if not preview:
        r_l = lapse(day_to)
        return {'rows': out, 'lapsed': r_l}
    return {'rows': out}


def daily():
    from zeo.tz import today
    t = today()
    r = run(t - timedelta(days=CATCH_UP_DAYS - 1), t)
    return {'granted': len(r['rows']), 'lapsed': r['lapsed']}


def lapse(on):
    """the days left of grants whose window ended before `on` lapse (ledger line "Lapsed")"""
    from . import engine
    _, Grant, _ = _models()
    n = 0
    for g in Grant.objects.filter(status='approved', expires_on__lt=on, days__gt=0):
        left = round(float(g.days) - float(g.used) - float(g.lapsed), 2)
        if left <= 0:
            continue
        with transaction.atomic():
            engine.post(g.employee_id, g.leave_type_id, g.expires_on + timedelta(days=1), 'lapsed', -left, note=tr('{0} – not used by {1:%d/%m/%Y}', g.reason, g.expires_on)[:255],
                        move_balance=True)
            Grant.objects.filter(pk=g.pk).update(lapsed=F('lapsed') + left)
        n += 1
    return n


# ------------------------------------------------------------------ the days of a leave taken from the grants
def allocate(req, days):
    """an approved leave of the type takes the days of the employee's open grants first (earliest expiry first)"""
    _, Grant, Use = _models()
    if not days or Use.objects.filter(request_id=req.pk).exists():
        return []
    open_ = Grant.objects.filter(employee_id=req.employee_id, leave_type_id=req.leave_type_id, status='approved', days__gt=0,
                                 occasion_date__lte=req.end_date).filter(Q(expires_on__isnull=True) | Q(expires_on__gte=req.start_date)) \
        .order_by(F('expires_on').asc(nulls_last=True), 'occasion_date', 'id')
    left, out = float(days), []
    for g in open_:
        free = round(float(g.days) - float(g.used) - float(g.lapsed), 2)
        if free <= 0:
            continue
        take = min(free, left)
        Use.objects.create(grant=g, request_id=req.pk, days=take)
        Grant.objects.filter(pk=g.pk).update(used=F('used') + take)
        out.append((g, take))
        left = round(left - take, 2)
        if left <= 0:
            break
    return out


def release(req):
    _, Grant, Use = _models()
    for u in Use.objects.filter(request_id=req.pk).select_related('grant'):
        Grant.objects.filter(pk=u.grant_id).update(used=F('used') - u.days)
        u.delete()


def pay_override(req):
    """[(days, paid fraction)] of the request's first days that come from grants paid / unpaid other than the leave type"""
    _, _, Use = _models()
    out = []
    for u in Use.objects.filter(request_id=req.pk).select_related('grant').order_by('id'):
        p = u.grant.pay
        if p in ('paid', 'unpaid'):
            out.append((float(u.days), 1.0 if p == 'paid' else 0.0))
        else:
            out.append((float(u.days), None))
    return out


def apply_pay(req, rows):
    """engine.paid_split rows [(day, paid, unit)] of the days taken from the balance (not the days the approver left out), in date
    order: the first days come from the grants; a grant paid / unpaid other than its leave type sets the pay of its days"""
    try:
        ov = pay_override(req)
    except Exception:   # noqa: BLE001
        return rows
    if not any(p is not None for _, p in ov):
        return rows
    blocks = [[n, p] for n, p in ov if n > 0]
    out = []
    for d, paid, unit in rows:
        if blocks:
            n, p = blocks[0]
            if p is not None:
                paid = p
            blocks[0][0] = round(n - unit, 2)
            if blocks[0][0] <= 1e-9:
                blocks.pop(0)
        out.append((d, paid, unit))
    return out


def statement(emp_id, lt_id=None):
    """grants of an employee for the leave statement / payslip note"""
    _, Grant, _ = _models()
    qs = Grant.objects.filter(employee_id=emp_id).exclude(status='rejected')
    if lt_id:
        qs = qs.filter(leave_type_id=lt_id)
    return [{'date': g.occasion_date, 'reason': g.reason, 'days': g.days, 'pay': pay_label(g.pay), 'used': g.used, 'lapsed': g.lapsed,
             'expires_on': g.expires_on, 'status': g.status} for g in qs.order_by('-occasion_date', '-pk')[:200]]
