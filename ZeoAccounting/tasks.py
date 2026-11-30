"""Celery: every company – retry failed postings (hourly) and the month-end provisions (on the 1st)."""
from ZeoCloud.lifecycle import off_schemas as _zeo_off   # v1.67.1 (companies)
from celery import shared_task
from django_tenants.utils import get_tenant_model, schema_context


def _each(fn, off=None):
    out = {}
    for t in get_tenant_model().objects.exclude(schema_name__in=(off or _zeo_off)()):
        with schema_context(t.schema_name):
            try:
                out[t.schema_name] = fn()
            except Exception as ex:   # noqa: BLE001 – one company never stops the others
                out[t.schema_name] = f'error: {ex}'
    return out


@shared_task
def hourly():
    from .services import retry_failed

    def one():
        n = retry_failed()
        try:   # v1.101.2 (#231) the bank host-to-host channels: new statements and payment status files
            from ZeoLedger.h2h import fetch_all
            fetch_all()
        except Exception:   # noqa: BLE001 – a company without Accounting or a bank that cannot be reached
            pass
        return n
    return _each(one)


@shared_task
def month_start():
    from .services import month_end_provisions
    from ZeoApps.scheduling import payroll_off   # v1.67.3 (apps) the payroll provisions: companies with Payroll only
    return _each(lambda: getattr(month_end_provisions(), 'number', None), payroll_off)
