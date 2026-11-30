"""v1.102.0 – ZEO Connect listens to the documents of every app (specs.SPECS): saved → maybe queued for another system;
about to be saved → refused when it continues in another system (hand-off)."""
import logging

from django.apps import apps
from django.db.models.signals import post_save, pre_save

log = logging.getLogger(__name__)


def _saved(sender, instance, created=False, raw=False, **kw):
    if raw:
        return
    from . import services as S
    try:
        S.on_saved(instance, created)
    except Exception:   # noqa: BLE001 – an integration never stops the document being saved
        log.exception('zeo connect: queue %s', sender)


def _saving(sender, instance, raw=False, **kw):
    if raw:
        return
    from . import services as S
    S.check_lock(instance)


def connect():
    from . import services as S
    from . import specs as SP
    S.build_down()
    seen = set()
    for s in SP.SPECS:
        m = s.model
        if m is None or m in seen:
            continue
        seen.add(m)
        post_save.connect(_saved, sender=m, weak=False, dispatch_uid=f'zeoconnect-saved-{m._meta.label}')
        if any(x.lock_states for x in SP.by_model(m)):
            pre_save.connect(_saving, sender=m, weak=False, dispatch_uid=f'zeoconnect-lock-{m._meta.label}')
    for lbl in S.DOWN:
        try:
            m = apps.get_model(*lbl.split('.'))
        except LookupError:
            continue
        pre_save.connect(_saving, sender=m, weak=False, dispatch_uid=f'zeoconnect-lock-{lbl}')
