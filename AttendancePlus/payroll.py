"""Payroll formula variables from the AttendancePlus daily results (v1.12.0).
Called by PayrollManagement.signals.get_formula_variables; names documented in PayrollManagement.formula.VARIABLES."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Q, Sum, Count

from . import engine as E
from . import models as M

D0 = Decimal('0')


def _d(v, q='0.01'):
    return Decimal(str(v or 0)).quantize(Decimal(q))


def standard_hours(employee, start, end):
    """Planned hours from the shifts (net of unpaid break); working days without a shift use the rule's
    default hours or 8 h. Returns (hours, days_with_shift) – hours None when nothing could be planned."""
    from calendars.utils import get_employee_weekend_days, get_employee_holidays
    from PayrollManagement.perf import memo, active
    rule = E.rule_for(employee)
    try:
        from PayrollManagement.perf import employee_weekend_days, employee_holidays   # v1.16.0 (D15): one read per run
        wk = set(memo(('weekend_days', employee.pk), lambda: employee_weekend_days(employee)))
        hol = set(memo(('holidays', employee.pk, start, end), lambda: employee_holidays(employee, start, end)))
    except Exception:
        wk, hol = set(), set()
    # v1.16.0 (D15): one shift book for the whole period – the resolver built a new one for every day (~10 queries a day);
    # inside a payroll run one book serves every employee. book.get(employee, day) == resolver.shift_for(employee, day).
    book = None
    if E._resolver() is not None:
        try:
            from ShiftPlanner.resolver import Book
            book = memo(('shift_book', start, end), lambda: Book(start, end)) if active() else Book(start, end, [employee.pk])
        except Exception:
            book = None
    from PayrollManagement.perf import working_day_plan   # v1.62.6 (item 22)
    _wdp = working_day_plan(employee, start, end)
    total, shift_days, d = 0, 0, start
    any_shift = False
    from . import v167 as _V167   # v1.67.22 (pending C7): Ramadan days count their shorter hours (and the Ramadan break)
    ramadan_days = 0
    ramadan_cut = 0   # minutes less on the Ramadan days without a shift
    while d <= end:
        sh = E.shift_info(employee, d, rule, book=book)
        _rule_d = rule
        _rm = None
        try:
            sh, _rule_d, _rm = _V167.apply_ramadan(employee, d, sh, rule, E.aware, E.minutes)
        except Exception:   # noqa: BLE001 – planned hours without Ramadan rather than none
            _rm = None
        if sh and sh.get('off'):
            d += timedelta(days=1)
            continue
        # v1.107.19 (QA P1 r5): the rule's default hours are no planned shift – on a weekend day they are off, as attendance
        # (engine.is_off_day) counts them; before, every Saturday/Sunday of an employee without a shift plan counted 8 planned hours
        # (31 × 8 = 248 h in January), which lowered the overtime hourly rate (basic ÷ planned hours) below the law's minimum
        if d in hol or ((not sh or sh.get('source') == 'rule') and _wdp.day(employee, d).off):   # v1.62.6 (item 22): the one weekend rule (category counted), per day
            d += timedelta(days=1)
            continue
        if sh and sh.get('start') and sh.get('end'):
            any_shift = True
            shift_days += 1
            m = E.minutes(sh['end'] - sh['start'])
            if not rule.break_paid:
                m -= (int(sh.get('break_minutes') or 0) if sh.get('ramadan_break') else (sh.get('break_minutes') or rule.break_minutes or 0))
            total += max(0, m)
        else:
            cut = 0
            if _rm:
                try:
                    _r2 = _V167.ramadan_for(employee, d)
                    cut = int(_r2['reduce_minutes']) if _r2 else 0
                except Exception:   # noqa: BLE001
                    cut = 0
            total += max(60, 8 * 60 - cut)   # v1.67.22 (pending C7): a day without a shift is 8 h less the Ramadan reduction
            ramadan_cut += min(cut, 7 * 60)
        if _rm:
            ramadan_days += 1
        d += timedelta(days=1)
    _LAST_RAMADAN_DAYS[employee.pk] = (ramadan_days, ramadan_cut)
    return (_d(Decimal(total) / 60) if any_shift else None), shift_days


_LAST_RAMADAN_DAYS = {}   # v1.67.22 (pending C7): Ramadan days of the last standard_hours() per employee (formula variable)


def variables(employee, start, end, overtime_ids=None):
    from calendars.models import EmployeeOvertime
    qs = M.AttendanceDay.objects.filter(employee_id=employee.id, date__range=(start, end))
    a = qs.aggregate(
        late_count=Count('id', filter=Q(is_late=True, penalty_waived=False)),
        late_minutes=Sum('late_minutes', filter=Q(penalty_waived=False)),
        early_count=Count('id', filter=Q(is_early=True, penalty_waived=False)),
        early_minutes=Sum('early_minutes', filter=Q(penalty_waived=False)),
        absent_days=Count('id', filter=Q(status='absent')),
        missing_punch_days=Count('id', filter=Q(status='missing_punch')),
        half_day_count=Count('id', filter=Q(status='half_day')),
        break_minutes=Sum('break_minutes'),
        worked=Sum('worked_minutes'),
    )
    out = {
        'late_count': _d(a['late_count'], '1'), 'late_minutes': _d(a['late_minutes'], '1'),
        'early_count': _d(a['early_count'], '1'), 'early_minutes': _d(a['early_minutes'], '1'),
        'absent_days': _d(a['absent_days'], '1'), 'missing_punch_days': _d(a['missing_punch_days'], '1'),
        'half_day_count': _d(a['half_day_count'], '1'), 'break_minutes': _d(a['break_minutes'], '1'),
        'net_worked_hours': _d(Decimal(a['worked'] or 0) / 60),
    }
    pen = D0
    for f in qs.exclude(flags={}).values_list('flags', flat=True):
        pen += Decimal(str((f or {}).get('late_penalty') or 0)) + Decimal(str((f or {}).get('early_penalty') or 0))
    out['late_penalty_days'] = _d(pen)

    # rate-weighted approved OT (rate of the day's result, else the OT policy / rule rate)
    rates = {d: r for d, r in qs.values_list('date', 'ot_rate')}
    splits = {d: f for d, f in qs.filter(flags__has_key='night_ot_minutes').values_list('date', 'flags')}   # v1.62.11 (item 255)
    rows = EmployeeOvertime.objects.filter(employee=employee, date__range=(start, end))
    paid = rows.filter(pk__in=overtime_ids) if overtime_ids is not None else rows.filter(Q(approved=True) | Q(source='MANUAL'))
    rule = E.rule_for(employee)
    w = {'NORMAL': D0, 'WEEKEND': D0, 'HOLIDAY': D0}
    # v1.67.0 (item 25d): the rest-day / holiday row of a working day (shift running into a rest day) has its own rate
    rdx = {d: f.get('rest_day_ot') or {} for d, f in qs.filter(flags__has_key='rest_day_ot').values_list('date', 'flags')}
    for o in paid:
        t = o.ot_type or 'NORMAL'
        rate = rates.get(o.date)
        if o.date in rdx and t == rdx[o.date].get('type') and o.source != 'MANUAL' and rdx[o.date].get('rate'):
            rate = Decimal(str(rdx[o.date]['rate']))
        if not rate or rate == 1 or t == 'NIGHT':   # v1.107.19: a "Night OT" entry always at the night rate (not the day's normal rate)
            rate = E._ot_rate(employee, rule, t)
        if o.date in splits and o.source != 'MANUAL' and t == 'NORMAL':   # v1.62.11 (item 255): night part at the night rate only
            w[t] = w.get(t, D0) + E.weighted_ot(o.hours, rate, splits[o.date])
            continue
        w[t] = w.get(t, D0) + Decimal(str(o.hours)) * Decimal(str(rate))
    # v1.107.2: kept to 4 decimals – rounded to 2, 3.5 h × 1.25 = 4.375 became 4.38 and the overtime was paid 0.03–0.10 too much
    # or too little (the amount is rounded once, on the payslip)
    out['normal_ot_weighted_hours'] = _d(w['NORMAL'], '0.0001')
    out['weekend_ot_weighted_hours'] = _d(w['WEEKEND'], '0.0001')
    out['holiday_ot_weighted_hours'] = _d(w['HOLIDAY'], '0.0001')
    out['ot_weighted_hours'] = _d(sum(w.values()), '0.0001')
    out['ot_pending_hours'] = _d(rows.filter(approved=False).exclude(source='MANUAL').aggregate(s=Sum('hours'))['s'])

    hrs, days = standard_hours(employee, start, end)
    out['scheduled_shift_days'] = _d(days, '1')
    _rd, _rcut = _LAST_RAMADAN_DAYS.get(employee.pk, (0, 0))
    out['ramadan_days'] = _d(_rd, '1')   # v1.67.22 (pending C7)
    if hrs is None and _rcut:   # no shift planned: the 160 h of the month less the Ramadan reduction of its working days
        hrs = _d(Decimal(160) - Decimal(_rcut) / 60)
    if hrs is not None:
        out['standard_hours'] = hrs
    return out
