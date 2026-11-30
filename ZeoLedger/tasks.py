"""v1.105.5 – the UAE Central Bank's exchange rates imported every working day for each company that asks for it (Accounting set-up:
"import the UAE Central Bank rates every working day"). In zeo/settings.py CELERY_BEAT_SCHEDULE:
    'zeoledger-cbuae-rates': {'task': 'ZeoLedger.tasks.cbuae_rates', 'schedule': crontab(hour=20, minute=20, day_of_week='mon-fri')},
(CELERY_TIMEZONE is Asia/Kolkata: 20:20 there is 18:50 in the UAE, after the bank's 18:00 rates are out.) The morning daily job of the apps
also fills any working day still missing."""
import logging

from celery import shared_task
from django_tenants.utils import get_tenant_model, schema_context

from ZeoCloud.lifecycle import off_schemas as _zeo_off

log = logging.getLogger(__name__)


@shared_task
def cbuae_rates():
    import importlib
    from zeo.appkit.engine import REGISTRY
    importlib.import_module('ZeoLedger.app')
    out = {}
    for t in get_tenant_model().objects.exclude(schema_name__in=_zeo_off()):
        with schema_context(t.schema_name):
            try:
                if REGISTRY['ZeoLedger'].activated():
                    from .fximport import run_daily
                    r = run_daily()
                    if r:
                        out[t.schema_name] = r
            except Exception:   # noqa: BLE001 – one company never stops the others
                log.exception('cbuae rates %s', t.schema_name)
    return out
