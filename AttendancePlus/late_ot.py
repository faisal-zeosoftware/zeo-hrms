"""1.107.7 (F-32, Gridline MEP test): overtime of a month whose payroll is already made.

Before, HR got "The payroll of this month is already made for the employee – enter the overtime in the next month." and could
not record the overtime on its real day (a later day falsifies the register; the same day was refused). Now – as for a leave on a
paid period (LeavePolicy.paid_period) – HR / payroll are asked "Add to <first open month> salary": the overtime is saved on its
own day and its pay is written as one arrear line of the overtime component, taken by the next payroll.
Pay = hours × the rule's rate for the kind of day × the overtime hourly rate of the employee's payroll rule (overtime basis).
"""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps

from Translations.i18n import tr

Q2 = Decimal('0.01')


def M(app, model):
    return apps.get_model(app, model)


def closed_payslip(employee, day):
    """The employee's payslip of a processed / approved / paid (not off-cycle) run whose period covers `day`, else None."""
    from LeavePolicy.paid_period import closed_periods
    rows = closed_periods(employee, day, day)
    return rows[0] if rows else None


def any_payslip(employee, day):
    P = M('PayrollManagement', 'Payslip')
    return P.objects.filter(employee_id=employee.pk, payroll_run__year=day.year, payroll_run__month=day.month).exists()


def hourly_rate(employee, start, end):
    """The overtime hourly rate of the employee's payroll rule (same rule as the payslip formula variable ot_hourly_rate)."""
    from PayrollManagement.signals import structure_for
    from PayrollPlus.payrules import options
    from PayrollManagement.basic import basic_from_rows
    ESS = M('PayrollManagement', 'EmployeeSalaryStructure')
    rows = list(ESS.objects.filter(employee=employee, is_active=True).select_related('component'))
    amt = Decimal(str(basic_from_rows(rows) or 0))
    o = options(structure_for(employee))
    from PayrollPlus import ot_rate as OTR
    if not OTR.rule_explicit(o) and OTR.company_method():   # v1.107.9: the company method of Payroll controls, as on the payslip
        from PayrollManagement.basic import basic_rows
        from AttendancePlus.payroll import standard_hours
        bids = {id(b) for b in basic_rows(rows)}
        fixed = sum((Decimal(str(r.amount)) for r in rows if r.amount is not None and id(r) not in bids and r.component.component_type == 'addition'
                     and r.component.component_value_type == 'fixed' and r.component.payroll_category != 'overtime'), Decimal('0'))
        hrs, days = standard_hours(employee, start, end)
        v = {'basic_salary': amt, 'standard_hours': Decimal(str(hrs or 0)), 'scheduled_working_days': Decimal(str(days or 0))}
        return OTR.add_variables(v, end, fixed)['ot_hourly_rate']
    if o.get('ot_basis') == 'selected':
        for r in rows:
            if r.component.code in (o.get('ot_components') or []) and r.component.code != 'BAS':
                amt += Decimal(str(r.amount or 0))
    if o.get('ot_hours_basis') == 'fixed':
        hrs = Decimal(str(o.get('ot_fixed_days') or 30)) * Decimal(str(o.get('ot_hours_per_day') or 8))
    else:
        from AttendancePlus.payroll import standard_hours
        hrs = Decimal(str(standard_hours(employee, start, end)[0] or 0))
    return (amt / hrs) if hrs else Decimal('0')


def amount(employee, day, ot_type, hours, start, end):
    from . import engine as E
    rule = E.rule_for(employee, on=day)
    rate = E._ot_rate(employee, rule, ot_type) if rule is not None else Decimal('1.25')
    return (Decimal(str(hours)) * Decimal(str(rate)) * hourly_rate(employee, start, end)).quantize(Q2, ROUND_HALF_UP)


def ot_component(employee):
    SC = M('PayrollManagement', 'SalaryComponent')
    c = SC.objects.filter(code='OT', branch=employee.emp_branch_id).first() or SC.objects.filter(code='OT').first()
    return c


def ask(employee, day, info_payslip, hours, ot_type):
    """The 409 body (same shape as the leave one, so the screens show the same choice)."""
    from LeavePolicy.paid_period import KEY, CHOICE, _month, _next_month
    run = info_payslip['run']
    nxt = _next_month(run, employee.pk)
    amt = amount(employee, day, ot_type, hours, info_payslip['start'], info_payslip['end'])
    return {
        'code': 'period_paid', 'title': tr('Salary already processed'),
        'detail': tr('{0} salary is already processed for {1:%d/%m/%Y}. Add to {2} salary records the overtime on its day and pays it ({3}) with the {2} salary.',
                     _month(run), day, nxt, f'{amt:,.2f}'),
        'confirm': {'key': KEY, 'value': CHOICE, 'label': tr('Add to {0} salary', nxt)}, 'cancel_label': tr('Cancel'),
    }


def write_arrear(o, info_payslip, user_id=None):
    """The arrear line of the saved overtime row `o` (paid by the next payroll)."""
    from PayrollPlus.models import ArrearLine
    emp = o.employee
    run, p = info_payslip['run'], info_payslip['payslip']
    amt = amount(emp, o.date, o.ot_type or 'NORMAL', o.hours, info_payslip['start'], info_payslip['end'])
    c = ot_component(emp)
    if c is None or not amt:
        return None
    return ArrearLine.objects.create(employee_id=emp.pk, component_id=c.pk, month=date(run.year, run.month, 1), source_payslip_id=p.pk,
                                     old_amount=Decimal('0'), new_amount=amt, amount=amt, effective_from=info_payslip['end'] + timedelta(days=1),
                                     created_by_id=user_id,
                                     note=f'Overtime on a paid payroll period {o.date:%d/%m/%Y}: {Decimal(str(o.hours)):g} h {o.ot_type or "NORMAL"}'[:200])
