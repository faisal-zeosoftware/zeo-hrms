"""v1.45.0 – read the reply mailbox of every company (replies to the messages sent from records). In CELERY_BEAT_SCHEDULE:
    'chatter-replies': {'task': 'Chatter.tasks.check_reply_mailboxes', 'schedule': crontab(minute='*/5')},"""
from ZeoCloud.lifecycle import off_schemas as _zeo_off   # v1.67.1 (companies)
import logging

from celery import shared_task
from django_tenants.utils import get_tenant_model, schema_context

log = logging.getLogger(__name__)


@shared_task
def check_reply_mailboxes(schema=None):
    out = {}
    schemas = [schema] if schema else list(get_tenant_model().objects.exclude(schema_name__in=_zeo_off()).values_list('schema_name', flat=True))
    for sch in schemas:
        try:
            with schema_context(sch):
                from django.db import connection
                if 'Chatter_mailsettings' not in connection.introspection.table_names():
                    continue
                from .collab import check_mailbox
                out[sch] = check_mailbox()
        except Exception as exc:
            log.exception('reply mailbox failed for %s', sch)
            out[sch] = f'error: {exc}'
    return out


@shared_task
def send_reminders(schema=None):
    """v1.46.0 – record reminders due today → inbox and bell (CELERY_BEAT: 'chatter-reminders', every hour)."""
    out = {}
    schemas = [schema] if schema else list(get_tenant_model().objects.exclude(schema_name__in=_zeo_off()).values_list('schema_name', flat=True))
    for sch in schemas:
        try:
            with schema_context(sch):
                from django.db import connection
                if 'Chatter_activity' not in connection.introspection.table_names():
                    continue
                from .collab import send_reminders as run
                out[sch] = run()
        except Exception as exc:
            log.exception('reminders failed for %s', sch)
            out[sch] = f'error: {exc}'
    return out


@shared_task
def retry_messages(schema=None):
    """v1.106.13 (QA 7/16) – WhatsApp / SMS messages the gateway did not take (down, busy) are sent again after 1, 5, 30 minutes,
    2 and 6 hours; messages left "queued" by a restart are sent. In CELERY_BEAT_SCHEDULE: 'chatter-messages' every 5 minutes."""
    out = {}
    schemas = [schema] if schema else list(get_tenant_model().objects.exclude(schema_name__in=_zeo_off()).values_list('schema_name', flat=True))
    for sch in schemas:
        try:
            with schema_context(sch):
                from django.db import connection
                if 'Chatter_messagelog' not in connection.introspection.table_names():
                    continue
                from .messaging import retry_due
                out[sch] = retry_due()
        except Exception as exc:   # noqa: BLE001 – one company never stops the others
            log.exception('message retries failed for %s', sch)
            out[sch] = f'error: {exc}'
    return out
