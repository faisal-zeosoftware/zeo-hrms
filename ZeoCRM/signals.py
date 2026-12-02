"""v1.106.5 payslips → approved CRM commissions of the employee paid with that payroll run (formula with sales_commission_amount)."""
import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

log = logging.getLogger(__name__)


@receiver(post_save, sender='PayrollManagement.Payslip')
def _mark_crm_commission_paid(sender, instance, created, **kwargs):
    if not created or not getattr(instance, 'payroll_run_id', None):
        return
    try:
        from django.apps import apps
        ESS = apps.get_model('PayrollManagement', 'EmployeeSalaryStructure')
        if not ESS.objects.filter(employee_id=instance.employee_id, is_active=True, component__component_value_type='variable',
                                  component__formula__icontains='sales_commission_amount').exists():
            return
        from .payroll import mark_paid_by_payslip
        mark_paid_by_payslip(instance)
    except Exception:   # noqa: BLE001
        log.exception('marking CRM commissions for payslip %s failed', getattr(instance, 'pk', None))
