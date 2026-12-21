"""v1.52.0 – background jobs of ZEO administration (CELERY_BEAT_SCHEDULE):
    'zeoadmin-schedules'  every 15 minutes – scheduled reports that are due
    'zeoadmin-webhooks'   every 5 minutes  – failed webhook deliveries to try again
    'zeoadmin-heartbeat'  every 5 minutes  – the scheduler's heartbeat (Health checks)
    'zeoadmin-daily'      every day 00:20  – out-of-office periods starting today hand over the waiting approvals; old sign-in sessions pruned; data retention (v1.53.0)
"""
from ZeoCloud.lifecycle import off_schemas as _zeo_off   # v1.67.1 (companies)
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
            log.exception('%s failed for %s', fn.__name__, sch)
            out[sch] = f'error: {exc}'
    return out


@shared_task
def run_schedules(schema=None):
    from .schedules import due
    return _each(due, 'ZeoAdmin_reportschedule', schema)


@shared_task
def retry_webhooks(schema=None):
    from .webhooks import retry_due
    return _each(retry_due, 'ZeoAdmin_webhookdelivery', schema)


@shared_task
def heartbeat():
    from .health import heartbeat as beat
    beat()
    return 'ok'


@shared_task
def error_report():
    """v1.106.16 (QA 16/16 item 12): yesterday's errors (bug references) and slow requests e-mailed to ZEO_ALERT_EMAILS (zeo/monitor.py)"""
    from zeo.monitor import daily_report
    r = daily_report()
    r.pop('text', None)
    return r


@shared_task
def health_alert():
    """v1.106.12 fix (QA 15): red health checks e-mailed to ZEO_ALERT_EMAILS (zeo/alerts.py)"""
    from zeo.alerts import health_alert as run
    return run()


@shared_task
def daily(schema=None):
    from .delegation import daily as ooo
    out = _each(ooo, 'ZeoAdmin_outofoffice', schema)
    from .privacy import daily as retention   # v1.53.0 anonymise employees who left N years ago (when automatic)
    out['retention'] = _each(retention, 'ZeoAdmin_retentionpolicy', schema)
    from .setup_guide import eid_reminder   # v1.56.0 Eid dates to confirm (moon sighting)
    def _eid():   # v1.67.3 (apps) Eid holidays are for HR (leave, attendance, payroll) – not for a company without HR
        from ZeoApps.services import is_active
        return eid_reminder() if is_active('hrms') else 'no HR'
    out['eid'] = _each(_eid, 'ZeoAdmin_setupguide', schema)
    def _occ():   # v1.87.0 (#202) leave grants by occasion (the last 7 days, so a missed day is caught up) and the lapse of unused days
        from LeavePolicy.occasions import daily as occ_daily
        return occ_daily()
    out['leave_occasions'] = _each(_occ, 'LeavePolicy_leaveoccasion', schema)
    if schema is None:   # v1.54.0 Active Directory: new users, groups and disabled accounts every night
        try:
            from ZeoCloud.directory import nightly
            out['directory'] = nightly()
        except Exception:
            log.exception('directory sync')
    if schema is None:   # sign-in sessions older than any token they could have issued (refresh tokens live 14 days)
        try:
            from datetime import timedelta
            from django.utils import timezone
            from ZeoCloud.models import LoginSession
            out['sessions_pruned'] = LoginSession.objects.filter(created_at__lt=timezone.now() - timedelta(days=30)).delete()[0]
        except Exception:
            log.exception('session prune')
    return out


@shared_task
def history_nightly(schema=None):
    """v1.62.0 log and history cleaning of the companies that switched the nightly job on; the shared staging / temporary files."""
    from .history import clean_server_files, nightly
    out = _each(nightly, 'ZeoAdmin_historypolicy', schema)

    def _compact():   # v1.105.7 the tables of archives deleted for good are compacted at night (space back to the disk)
        from .archive import compact, settings_row
        return compact() if settings_row().compact_nightly else 0
    out['archive_compact'] = _each(_compact, 'ZeoAdmin_archivebatch', schema)
    if schema is None:
        try:
            out['server_files'] = clean_server_files()
        except Exception:
            log.exception('server files')
    return out


@shared_task(ignore_result=True)
def fair_kick():
    """v1.107.2 (QA 10/16 – cloud) every minute: bulk jobs a company had set aside are sent again when it has a free slot
    (zeo/fair.py – also after a worker died while it held a slot)."""
    from zeo import fair
    return fair.kick()


try:   # v1.107.2 a restarted worker frees the fair-share slots of its stopped run (zeo/fair.py)
    from celery.signals import worker_ready as _worker_ready
    from zeo.fair import worker_started as _fair_worker_started
    _worker_ready.connect(_fair_worker_started, weak=False)
except Exception:   # noqa: BLE001
    pass
