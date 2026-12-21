"""v1.107.2 (F16) – the overtime hourly rate as each company wants it (Payroll › Payroll controls › Overtime hourly rate).

Formula variables (also shown in the formula writer):
  ot_hourly_rate      the pay of one normal hour, by the company's method
  ot_rate_base_pay    the monthly pay the rate is worked out from (basic, or basic + fixed allowances)
  ot_rate_hours       the hours the monthly pay is divided by
  ot_amount           ot_hourly_rate × ot_weighted_hours (rate-weighted approved overtime: 1.25 / 1.5 … from the overtime policies)

The standard Overtime component pays  ot_hourly_rate * ot_weighted_hours. A company with its own rule can still write any
formula on the component; the variables stay available.
"""
import calendar
import logging
from decimal import Decimal, ROUND_HALF_UP

log = logging.getLogger(__name__)
NEW_FORMULA = 'ot_hourly_rate * ot_weighted_hours'
OLD_FORMULAS = ('basic_salary / standard_hours * ot_weighted_hours',)

METHODS = {
    '': 'The payroll rule decides (Payroll rules › Overtime rate from) – by default basic ÷ the planned hours of the month, as before',   # v1.107.9
    'days30': 'Pay ÷ 30 days ÷ daily hours – MOHRE guidance (e.g. 6,000 ÷ 30 ÷ 8 = 25.00)',
    'year365': 'Pay × 12 ÷ 365 days ÷ daily hours (e.g. 6,000 × 12 ÷ 365 ÷ 8 = 24.66)',
    'month_days': 'Pay ÷ calendar days of the month ÷ daily hours (31-day months give a lower rate)',
    'working_days': 'Pay ÷ working days of the month (no weekends or public holidays) ÷ daily hours',
    'shift': 'Pay ÷ planned shift hours of the month (160 when no shift is planned)',
    'fixed': 'Pay ÷ a fixed number of hours a month (e.g. 208 or 240)',
}


def _d(v):
    try:
        return Decimal(str(v or 0))
    except Exception:   # noqa: BLE001
        return Decimal('0')


def settings():
    try:
        from .models import PayrollPlusSettings
        return PayrollPlusSettings.get()
    except Exception:   # noqa: BLE001 – table not migrated yet: the MOHRE rule
        log.debug('overtime rate settings', exc_info=True)
        return None


def company_method():
    """v1.107.9: the method the company chose in Payroll controls – '' while nobody has chosen one (the payroll rule decides)."""
    return getattr(settings(), 'ot_rate_method', '') or ''


def rule_explicit(o):
    """v1.107.9: the payroll rule has an overtime basis of its own (1.107.8: basic + chosen components, or fixed days × hours) –
    it wins over the company method, being the more specific of the two."""
    return bool(o) and (o.get('ot_basis') == 'selected' or o.get('ot_hours_basis') == 'fixed')


def hours_for(method, s, v, end_date):
    """The hours the monthly pay is divided by."""
    if not method:   # v1.107.9 not chosen: the planned hours of the month, as before
        return _d(v.get('standard_hours'))
    daily = _d(getattr(s, 'ot_daily_hours', 8)) or Decimal('8')
    if method == 'year365':
        return Decimal('365') / Decimal('12') * daily
    if method == 'month_days' and end_date:
        return Decimal(calendar.monthrange(end_date.year, end_date.month)[1]) * daily
    if method == 'working_days':
        wd = _d(v.get('scheduled_working_days'))
        return (wd or Decimal('26')) * daily
    if method == 'shift':
        return _d(v.get('standard_hours')) or Decimal('160')
    if method == 'fixed':
        return _d(getattr(s, 'ot_month_hours', 240)) or Decimal('240')
    return Decimal('30') * daily


def base_pay(base, v, fixed_earnings):
    b = _d(v.get('basic_salary'))
    if base == 'gross':
        b += _d(fixed_earnings)
    return b


def add_variables(v, end_date=None, fixed_earnings=Decimal('0')):
    """Adds ot_hourly_rate, ot_rate_base_pay, ot_rate_hours and ot_amount to the formula variables v."""
    s = settings()
    method = getattr(s, 'ot_rate_method', '') or ''
    pay = base_pay(getattr(s, 'ot_rate_base', 'basic') or 'basic', v, fixed_earnings)
    hrs = hours_for(method, s, v, end_date)
    rate = (pay / hrs).quantize(Decimal('0.0001'), ROUND_HALF_UP) if hrs else Decimal('0')
    v['ot_rate_base_pay'] = pay
    v['ot_rate_hours'] = hrs.quantize(Decimal('0.01'), ROUND_HALF_UP)
    v['ot_hourly_rate'] = rate
    v['ot_amount'] = (rate * _d(v.get('ot_weighted_hours'))).quantize(Decimal('0.01'), ROUND_HALF_UP)
    return v


def adopt_formula():
    """The company's Overtime component(s) still on the old fixed formula (basic ÷ planned hours) move to the company rate –
    a formula the company wrote itself is left alone. Returns the names changed."""
    from django.apps import apps
    SC = apps.get_model('PayrollManagement', 'SalaryComponent')
    done = []
    for c in SC.objects.filter(payroll_category='overtime'):
        f = ' '.join((c.formula or '').split())
        if f in OLD_FORMULAS:
            c.formula = NEW_FORMULA
            c.save(update_fields=['formula'])
            done.append(c.name)
    return done


def example(s=None):
    """A worked example for the controls screen: AED 6,000, a 30-day month with 22 working days."""
    s = s or settings()
    method = getattr(s, 'ot_rate_method', '') or ''
    v = {'basic_salary': Decimal('6000'), 'scheduled_working_days': Decimal('22'), 'standard_hours': Decimal('176')}
    import datetime as _dt
    hrs = hours_for(method, s, v, _dt.date(2026, 6, 30))
    return f'{(Decimal("6000") / hrs).quantize(Decimal("0.01"), ROUND_HALF_UP):,.2f}'
