"""v1.83.1.3 an approved disposal of Asset Management (HR → Assets) is posted in the books when "Fixed assets in the books" is on"""
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

log = logging.getLogger(__name__)


@receiver(post_save, sender='AssetPlus.AssetDisposal', dispatch_uid='zeoledger_asset_disposal')
def asset_disposal(sender, instance, raw=False, **kw):
    if raw or instance.status != 'approved':
        return
    pk = instance.pk

    def run():
        from . import group as G
        try:
            if G.asset_gl_on():
                d = sender.objects.get(pk=pk)
                G.post_disposal(d)
        except Exception:   # noqa: BLE001 – the disposal stays approved; the journal can be posted again from Accounting
            log.exception('disposal journal %s', pk)
    transaction.on_commit(run)
