"""v1.49.0 – month-end provisions on the 1st and paused loans that resume (CELERY_BEAT: 'payrollplus-provisions', 'payrollplus-loans')."""
from ZeoApps.scheduling import payroll_off as _zeo_off   # v1.67.1 (companies); v1.67.3 (apps) also the companies without Payroll
import logging

from celery import shared_task
from django_tenants.utils import get_tenant_model, schema_context

log = logging.getLogger(__name__)


def _each(fn, table, schema=None):
    out = {}
    schemas = [schema] if schema else list(get_tenant_model().objects.exclude(schema_name__in=_zeo_off()).values_list('schema_name', flat=True))
    for sch in schemas:
        try:
            with schema_context(sch):
                from django.db import connection
                if table not in connection.introspection.table_names():
                    continue
                out[sch] = fn()
        except Exception as exc:
            log.exception('payroll plus job failed for %s', sch)
            out[sch] = f'error: {exc}'
    return out


@shared_task
def month_end_provisions(schema=None):
    """v1.106.12 fix (QA 15): beat ran this on the 1st in Asia/Kolkata (20:50 UTC on the last day) – 23:50 on the LAST day in
    Saudi Arabia, Qatar, Kuwait and Bahrain, so those companies provisioned the month before and the month just ended came a month
    late. It now runs every day and each company makes the run of the month just ended on its own 1st (company time zone), or on
    a later day up to the 5th when the 1st was missed (server off)."""
    from .models import ProvisionRun
    from .provisions import last_month_end, make_run, month_end, _zt_today

    def one():
        t = _zt_today()
        if t.day == 1 or (t.day <= 5 and not ProvisionRun.objects.filter(month=month_end(last_month_end(t))).exists()):
            return str(make_run().month)
        return 'not due'
    return _each(one, 'PayrollPlus_provisionrun', schema)


@shared_task
def resume_loans(schema=None):
    from .loans import resume_due
    return _each(resume_due, 'PayrollPlus_loanevent', schema)


@shared_task(name='PayrollPlus.tasks.calculate_run_task', acks_late=False)
@__import__('zeo.fair', fromlist=['fair_task']).fair_task(0)   # v1.107.2 (QA 10/16 – cloud) the company's share of the bulk workers
def calculate_run_task(schema, run_id, token, who=''):
    """v1.75.1 a payroll run calculated in the background (PayrollPlus/run_background.py)."""
    from .run_background import run_job
    run_job(schema, run_id, token, who)
    return run_id
