"""v1.95.0 the fully loaded labour rate and the payroll true-up.

Loaded rate of an employee for a month = (gross pay of the month's payslips, else the fixed pay of the employee as Projects costs it
+ the month's accruals of gratuity, leave salary and air ticket (PayrollPlus) + the employee costs of the month (visa, insurance, medical …
spread over the months they cover)) ÷ the working hours of the month (Projects' hours per day × working days).

True-up of a month: the approved payroll allocated to the jobs by the employee's approved timesheet hours (the same split as PayrollPlus
cost allocation by timesheet) replaces the provisional cost (hours × loaded rate); the difference is the labour variance of the job.
Payroll is only read – nothing is written into the payroll tables."""
import calendar
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.apps import apps as djapps
from django.db import transaction

D0 = Decimal(0)


def _M(app, name):
    try:
        return djapps.get_model(app, name)
    except LookupError:
        return None


def dec(x):
    try:
        return Decimal(str(x if x not in (None, '') else 0))
    except Exception:   # noqa: BLE001
        return D0


def month_bounds(d):
    a = d.replace(day=1)
    return a, a.replace(day=calendar.monthrange(a.year, a.month)[1])


def hours_in_month(d):
    """working hours of the month: Projects' hours per day × the weekdays (Saturday and Sunday off)"""
    try:
        from ProjectControl.models import CostRateSetting
        hpd = dec(CostRateSetting.get().hours_per_day) or Decimal(8)
    except Exception:   # noqa: BLE001
        hpd = Decimal(8)
    a, b = month_bounds(d)
    days = sum(1 for i in range(b.day) if date(a.year, a.month, i + 1).weekday() < 5)
    return hpd * days


def gross_of_month(emp_id, d):
    PS = _M('PayrollManagement', 'Payslip')
    if PS is None:
        return None
    qs = PS.objects.filter(employee_id=emp_id, payroll_run__month=d.month, payroll_run__year=d.year,
                           payroll_run__status__in=('processed', 'approved', 'paid')).exclude(status__iexact='rejected')
    if not qs.exists():
        return None
    return sum((dec(p.gross_salary) for p in qs), D0)


def fixed_pay(emp, d=None):
    """the monthly fixed pay as Projects costs it (salary per hour × the month's hours), when there is no payslip yet"""
    try:
        from ProjectControl import services as PC
        return dec(PC.monthly_fixed_pay(emp.pk, d, PC._models()[4].get()))
    except Exception:   # noqa: BLE001
        pass
    return D0


def accruals_of_month(emp_id, d):
    """gratuity, leave salary and air ticket accrued for the month (PayrollPlus accrual entries of its payslip)"""
    AE = _M('PayrollPlus', 'AccrualEntry')
    if AE is None:
        return D0
    a, _ = month_bounds(d)
    return sum((dec(x) for x in AE.objects.filter(employee_id=emp_id, kind='accrual', month=a).values_list('amount', flat=True)), D0)


def other_costs_of_month(emp_id, d):
    from .models import EmployeeCostItem
    a, b = month_bounds(d)
    out = D0
    for c in EmployeeCostItem.objects.filter(employee_id=emp_id, date_from__lte=b, date_to__gte=a):
        out += dec(c.amount) / c.months
    return out


def loaded_cost(emp, d):
    """{'gross', 'accruals', 'other', 'total', 'hours', 'rate'} of the employee for the month of d"""
    g = gross_of_month(emp.pk, d)
    if g is None:
        g = fixed_pay(emp, d)
    acc = accruals_of_month(emp.pk, d)
    oth = other_costs_of_month(emp.pk, d)
    hrs = hours_in_month(d)
    tot = g + acc + oth
    return {'gross': g, 'accruals': acc, 'other': oth, 'total': tot, 'hours': hrs, 'rate': (tot / hrs).quantize(Decimal('0.0001')) if hrs else D0}


_RATE = {}
TIMESHEETS_COUNT = [lambda: True]   # v1.97.0 false when the labour cost comes from the daily site sheets
HOURS_EXTRA = []                    # v1.97.0 fn(first day, last day) → [(employee id, project id, hours)]


def loaded_rate(emp, d):
    if emp is None:
        return D0
    k = (emp.pk, d.year, d.month)
    if k not in _RATE:
        _RATE[k] = loaded_cost(emp, d)['rate']
    return _RATE[k]


def forget():
    _RATE.clear()


@transaction.atomic
def true_up(month, user=None):
    """the approved payroll of the month to the jobs by approved timesheet hours (one PayrollTrueUp per job and employee)"""
    from . import services as S
    from .models import JobProfile, PayrollTrueUp
    forget()
    a, b = month_bounds(month)
    hours = defaultdict(lambda: defaultdict(lambda: D0))   # emp → project → hours
    allh = defaultdict(lambda: D0)
    if TIMESHEETS_COUNT[0]():
        TS, TX = _M('ProjectManagement', 'TimeSheet'), _M('ProjectControl', 'TimesheetExtra')
        if TS is None or TX is None:
            raise S.JobError('Projects timesheets are not installed.')
        ok = set(TX.objects.filter(approval_status='approved').values_list('timesheet_id', flat=True))
        tx = {x.timesheet_id: x for x in TX.objects.filter(timesheet_id__in=ok)}
        for t in TS.objects.filter(date__gte=a, date__lte=b, pk__in=ok):
            h = dec(tx[t.pk].hours)
            hours[t.employee_id][t.project_id] += h
            allh[t.employee_id] += h
    for fn in HOURS_EXTRA:   # v1.97.0 the hours of the approved daily site sheets
        for eid, pid, h in fn(a, b):
            hours[eid][pid] += h
            allh[eid] += h
    jobs = {j.project_id: j for j in JobProfile.objects.filter(project_id__in={p for e in hours.values() for p in e})}
    EMP = _M('EmpManagement', 'emp_master')
    n = 0
    for eid, by in hours.items():
        emp = EMP.objects.get(pk=eid)
        gross = gross_of_month(eid, a)
        S.must(gross is not None, f'No approved payroll for {emp.emp_code} in {a:%m/%Y} – run and approve the payroll first.')
        lc = loaded_cost(emp, a)
        actual_month = gross + lc['accruals'] + lc['other']
        cap = max(allh[eid], lc['hours'])   # hours beyond the month's working hours: the whole cost goes to the jobs by their share
        for pid, h in by.items():
            job = jobs.get(pid)
            if job is None:
                continue
            share = h / cap if cap else D0
            act = S.r2(actual_month * share)
            prov = S.r2(h * lc['rate'])
            PayrollTrueUp.objects.update_or_create(job=job, employee_id=eid, month=a, defaults={'hours': h, 'provisional': prov, 'actual': act,
                                                                                               'variance': act - prov})
            n += 1
    for j in jobs.values():
        S.rebuild(j)
    return n
