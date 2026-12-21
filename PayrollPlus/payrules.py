"""v1.79.8 (#209) – payroll rule options: whole-month salary with a cut-off for inputs only, and the pay date's month.

* options(structure)            -> {'salary_period': 'month' | 'window', 'pay_next_month': bool}
* periods(run, branch, ps)      -> (salary_from, salary_to, salary_days, inputs_from, inputs_to)
      'window' (before 1.79.8): salary and inputs on the cut-off window (as get_payroll_dates_and_days always did);
      'month': salary, pro-rata and WPS on the calendar month; leave / overtime / absence / late from the cut-off window.
* pay_date(run, ps)             -> the payment date of a run from the rule's pay day (same or next month), or None
"""
from calendar import monthrange
from datetime import date

from django.apps import apps


def _opt_model():
    return apps.get_model('PayrollPlus', 'PayRuleOption')


def options(structure):
    out = {'salary_period': 'window', 'pay_next_month': False, **OT_DEFAULTS}
    if structure is None or not getattr(structure, 'pk', None):
        return out
    sid = getattr(structure, '_v16712_base_pk', None) or structure.pk   # a dated version keeps the rule's own options
    try:
        o = _opt_model().objects.filter(structure_id=sid).first()
    except Exception:   # noqa: BLE001 – table not there yet (before migrate)
        o = None
    if o:
        out.update(salary_period=o.salary_period, pay_next_month=o.pay_next_month)
        out.update(ot_basis=o.ot_basis or 'basic', ot_hours_basis=o.ot_hours_basis or 'planned',
                   ot_components=[c for c in (o.ot_components or '').split(',') if c.strip()],
                   ot_fixed_days=float(o.ot_fixed_days or 30), ot_hours_per_day=float(o.ot_hours_per_day or 8))
    return out


# v1.107.2 (F-07/F-20): overtime rate basis of a payroll rule
OT_DEFAULTS = {'ot_basis': 'basic', 'ot_components': [], 'ot_hours_basis': 'planned', 'ot_fixed_days': 30.0, 'ot_hours_per_day': 8.0}


def save_overtime(structure_id, data):
    """data: any of ot_basis, ot_components (list or comma text of component codes), ot_hours_basis, ot_fixed_days,
    ot_hours_per_day → the saved option row; ValueError with a message for a wrong value"""
    from decimal import Decimal, InvalidOperation
    M = _opt_model()
    o, _ = M.objects.get_or_create(structure_id=structure_id)
    if 'ot_basis' in data:
        if data['ot_basis'] not in ('basic', 'selected'):
            raise ValueError('Choose basic salary only or basic + chosen components.')
        o.ot_basis = data['ot_basis']
    if 'ot_components' in data:
        v = data['ot_components']
        codes = v if isinstance(v, (list, tuple)) else str(v or '').split(',')
        codes = [str(c).strip() for c in codes if str(c).strip()]
        SC = apps.get_model('PayrollManagement', 'SalaryComponent')
        known = set(SC.objects.filter(code__in=codes).values_list('code', flat=True))
        bad = [c for c in codes if c not in known]
        if bad:
            raise ValueError('Unknown component code(s): ' + ', '.join(bad))
        o.ot_components = ','.join(dict.fromkeys(codes))[:500]
    if 'ot_hours_basis' in data:
        if data['ot_hours_basis'] not in ('planned', 'fixed'):
            raise ValueError('Choose the planned hours of the month or fixed days × hours.')
        o.ot_hours_basis = data['ot_hours_basis']
    for k, lo, hi in (('ot_fixed_days', 1, 31), ('ot_hours_per_day', 1, 24)):
        if k in data and data[k] not in ('', None):
            try:
                d = Decimal(str(data[k]))
            except InvalidOperation:
                raise ValueError(f'{k}: give a number.')
            if not (lo <= d <= hi):
                raise ValueError(f'{k}: between {lo} and {hi}.')
            setattr(o, k, d)
    if o.ot_basis == 'selected' and not o.ot_components:
        raise ValueError('Choose at least one component to add to the basic salary, or use basic salary only.')
    o.save()
    return o


def save_options(structure_id, salary_period=None, pay_next_month=None):
    M = _opt_model()
    o, _ = M.objects.get_or_create(structure_id=structure_id)
    if salary_period in ('month', 'window'):
        o.salary_period = salary_period
    if pay_next_month is not None:
        o.pay_next_month = bool(pay_next_month)
    o.save()
    return o


def periods(run, branch=None, structure=None):
    from PayrollManagement.signals import get_payroll_dates_and_days
    a, b, n = get_payroll_dates_and_days(run, branch=branch, structure=structure)
    if structure is None or getattr(structure, 'attendance_cycle_type', 'MONTH') != 'CUSTOM' or options(structure)['salary_period'] != 'month':
        return a, b, n, a, b
    ma, mb, mn = get_payroll_dates_and_days(run, branch=branch, structure=structure, whole_month=True)
    return ma, mb, mn, a, b


def pay_date(run, structure):
    if structure is None or not getattr(structure, 'payday', None):
        return None
    y, m = int(run.year), int(run.month)
    if options(structure)['pay_next_month']:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return date(y, m, min(int(structure.payday), monthrange(y, m)[1]))


def describe(structure, year, month):
    """'November 2026: salary 01/11–30/11 · leave and overtime 26/10–25/11 · paid 28/11/2026' – for the screens."""
    class _R:   # a run-like object
        pass
    r = _R(); r.year, r.month = year, month
    sa, sb, _n, ia, ib = periods(r, structure=structure)
    pd = pay_date(r, structure)
    f = lambda d: d.strftime('%d/%m/%Y')   # noqa: E731
    return {'salary_from': f(sa), 'salary_to': f(sb), 'inputs_from': f(ia), 'inputs_to': f(ib), 'pay_date': f(pd) if pd else '',
            'whole_month': (sa, sb) != (ia, ib) or options(structure)['salary_period'] == 'month'}


# ------------------------------------------------------------------ v1.80.2 (#217) the working week comes from the weekend calendar
DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


class _Who:
    """an employee-like object for the weekend calendar lookup of a rule: its first branch / category"""
    pk = None
    emp_desgntn_id_id = None
    emp_dept_id_id = None

    def __init__(self, branch_id=None, category_id=None):
        self.emp_branch_id_id, self.emp_ctgry_id_id = branch_id, category_id


def _first(structure, rel):
    try:
        return getattr(structure, rel).values_list('pk', flat=True).first() if structure is not None and getattr(structure, 'pk', None) else None
    except Exception:   # noqa: BLE001
        return None


def weekend_off(branch=None, structure=None, on=None):
    """{'Saturday', 'Sunday'} – the days off of the weekend calendar for the rule's branch / category (the branch given wins)"""
    try:
        from calendars.workdays import WeekendRules, model_days, _d
        bid = getattr(branch, 'pk', branch) or _first(structure, 'branch')
        try:   # once per payroll run (PayrollManagement.perf memo)
            from PayrollManagement.perf import active, memo
            rules = memo(('wd_weekend_rules',), WeekendRules) if active() else WeekendRules()
        except ImportError:   # pragma: no cover
            rules = WeekendRules()
        m, _l, _a = rules.pick(_Who(bid, _first(structure, 'category')), _d(on) if on else None)
        return set(model_days(m, None))
    except Exception:   # noqa: BLE001
        return set()


def work_week(branch=None, structure=None, on=None):
    """['MON', …] the working days of the week: from the weekend calendar; the rule's own list only when no calendar is set"""
    off = weekend_off(branch, structure, on)
    if off:
        return [d[:3].upper() for d in DAYS if d not in off]
    own = list(getattr(structure, 'working_days', None) or [])
    return [str(x)[:3].upper() for x in own] or ['MON', 'TUE', 'WED', 'THU', 'FRI']


# ------------------------------------------------------------------ v1.80.2 (#217) pay frequency of a rule = its pay calendar
FREQS = ('monthly', 'weekly', 'biweekly', 'semimonthly')


def frequency(structure):
    """{'frequency': 'monthly' | …, 'first_start', 'pay_days_after', 'calendar_id'}"""
    out = {'frequency': 'monthly', 'first_start': None, 'pay_days_after': 3, 'calendar_id': None}
    o = _opt_model().objects.filter(structure_id=structure.pk).first() if getattr(structure, 'pk', None) else None
    cid = getattr(o, 'pay_calendar_id', None)
    if cid:
        c = apps.get_model('PayrollPlus', 'PayCalendar').objects.filter(pk=cid, active=True).first()
        if c is not None:
            out.update(frequency=c.frequency, first_start=c.first_start.isoformat() if c.first_start else None, pay_days_after=c.pay_days_after, calendar_id=c.pk)
    return out


def save_frequency(structure, freq, first_start=None, pay_days_after=None, name=''):
    """monthly: the rule's pay calendar (if any) is switched off; else the calendar is made / changed for the rule's categories"""
    from Translations.i18n import tr
    PC = apps.get_model('PayrollPlus', 'PayCalendar')
    o, _ = _opt_model().objects.get_or_create(structure_id=structure.pk)
    if freq in (None, '', 'monthly'):
        if o.pay_calendar_id:
            PC.objects.filter(pk=o.pay_calendar_id).update(active=False)
            o.pay_calendar_id = None
            o.save()
        return None
    if freq not in FREQS:
        raise ValueError(tr('Choose monthly, weekly, every two weeks or twice a month.'))
    cats = list(structure.category.values_list('pk', flat=True))
    if not cats:
        raise ValueError(tr('A payroll rule paid weekly, every two weeks or twice a month needs its employee categories.'))
    from datetime import date as _date
    try:
        fs = _date.fromisoformat(str(first_start)[:10]) if first_start else None
    except ValueError:
        raise ValueError(tr('Give the first day of the first period as a date.'))
    if fs is None:
        from zeo.tz import today
        fs = today().replace(day=1)
    pda = int(pay_days_after) if str(pay_days_after or '').isdigit() else 3
    c = PC.objects.filter(pk=o.pay_calendar_id).first() if o.pay_calendar_id else None
    if c is None:
        c = PC(name=(name or tr('Payroll rule #{0}', structure.pk))[:80])
    c.frequency, c.first_start, c.pay_days_after, c.category_ids, c.active = freq, fs, pda, cats, True
    c.save()
    st = apps.get_model('PayrollPlus', 'PayrollPlusSettings').get()   # choosing it on a rule switches the frequency on (Payroll controls)
    f = {'weekly': 'pay_weekly', 'biweekly': 'pay_biweekly', 'semimonthly': 'pay_semimonthly'}[freq]
    if not getattr(st, f):
        setattr(st, f, True)
        st.save()
    o.pay_calendar_id = c.pk
    o.save()
    return c
