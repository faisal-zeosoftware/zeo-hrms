"""v1.107.12 (1.107.10 fixes of five QA teams, one rule) – the payslips an employee may see.

Before, an employee saw every payslip whose own status was "Approved". With the payslip approval set to "No approval" (the
default of a new company) every payslip is approved as it is calculated, so the employee saw the month's payslip – and could
download its PDF, read it in Ask ZEO or get the phone notice – while the payroll run was still "Calculated – to be checked",
including the go-live trial payroll. Now the run must be approved or paid too. A payslip without a run (final settlement,
older off-cycle payslips) is unchanged, and a paid payslip is always shown. Payroll users still see every payslip.
"""
from django.db.models import Q

RELEASED = ('Approved', 'approved', 'paid', 'Paid')
RUN_RELEASED = ('approved', 'paid', 'Approved', 'Paid')


def released_q(prefix=''):
    """Q for the payslips an employee may see; prefix e.g. 'payslip__' when filtering a related model."""
    return ((Q(**{f'{prefix}status__in': RELEASED})
             & (Q(**{f'{prefix}payroll_run__isnull': True}) | Q(**{f'{prefix}payroll_run__status__in': RUN_RELEASED})))
            | Q(**{f'{prefix}status__in': ('paid', 'Paid')}))   # a paid payslip always (runs settled outside the steps keep their history)


def released(qs):
    """Payslip queryset → only the payslips released to the employee."""
    return qs.filter(released_q())


def run_released(run):
    """True when the payroll run (or None – no run) lets its payslips reach the employees."""
    return run is None or str(getattr(run, 'status', '') or '').lower() in ('approved', 'paid')
