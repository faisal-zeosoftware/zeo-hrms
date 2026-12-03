"""Scheduled jobs of the workflow engine. Add to CELERY_BEAT_SCHEDULE in zeo/settings.py:

    'zeoflow-run-due': {'task': 'ZeoFlow.tasks.run_due', 'schedule': crontab(minute='*/15')},

Without Celery: `python manage.py run_workflows` every 15 minutes from cron. Each job runs once per company."""
from ZeoCloud.lifecycle import off_schemas as _zeo_off   # v1.67.1 (companies)
import logging

from celery import shared_task
from django_tenants.utils import get_tenant_model, schema_context

log = logging.getLogger(__name__)


def each(fn, schema=None):
    out = {}
    schemas = [schema] if schema else list(get_tenant_model().objects.exclude(schema_name__in=_zeo_off()).values_list('schema_name', flat=True))
    for sch in schemas:
        try:
            with schema_context(sch):
                from django.db import connection
                names = connection.introspection.table_names()
                if 'ZeoFlow_workflow' not in names and 'zeoflow_workflow' not in names:
                    continue
                # v1.106.9 (H6): the job runs in the company's time zone – a rule "daily at 08:00" ran at 08:00 UTC (12:00 Dubai),
                # the day / week / month of a schedule and the times in the run log were UTC as well
                from zeo import tz as ZT
                tok = None
                try:
                    tok = ZT.activate(ZT.company_zone_name(sch))
                except Exception:
                    tok = None
                try:
                    out[sch] = fn()
                finally:
                    try:
                        ZT.deactivate(tok)
                    except Exception:
                        pass
        except Exception as exc:
            log.exception('workflow job failed for %s', sch)
            out[sch] = f'error: {exc}'
    return out


@shared_task
def run_due(schema=None):
    from .engine import run_due as run
    return each(run, schema)
