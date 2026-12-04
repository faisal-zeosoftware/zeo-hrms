"""v1.106.5 approved CRM commissions are paid by payroll – the same formula variable as Sales commission (`sales_commission_amount`):
before, "Paid" on a CRM commission was only a typed reference and nothing reached the payslip.

The payslip of the month pays the employee's approved CRM commissions dated up to the end of the payroll month and marks them paid
(paid with: the payslip / run); a deleted or rejected payslip gives them back (approved again)."""
from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.db.models import Sum


def _approved(employee_id, end_date=None):
    from .models import Commission
    qs = Commission.objects.filter(agent_id=employee_id, status='approved')
    if end_date:
        qs = qs.filter(date__lte=end_date)
    return qs


def crm_commission_amount(employee, start_date=None, end_date=None):
    emp_id = getattr(employee, 'pk', employee)
    try:
        return Decimal(_approved(emp_id, end_date).aggregate(s=Sum('amount'))['s'] or 0).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
    except Exception:   # noqa: BLE001 – CRM not in this company
        return Decimal('0.00')


def mark_paid_by_payslip(payslip):
    run = getattr(payslip, 'payroll_run', None)
    end = date(run.year, run.month, monthrange(run.year, run.month)[1]) if run else None
    ref = f'Payroll {run.month:02d}/{run.year} – payslip {payslip.pk}' if run else f'Payslip {payslip.pk}'
    return _approved(payslip.employee_id, end).update(status='paid', paid_ref=f'PRUN-{payslip.payroll_run_id}|{ref}'[:60])


def give_back_payslip(payslip):
    from .models import Commission
    if not getattr(payslip, 'payroll_run_id', None):
        return 0
    return Commission.objects.filter(agent_id=payslip.employee_id, status='paid', paid_ref__startswith=f'PRUN-{payslip.payroll_run_id}|').update(status='approved', paid_ref='')
