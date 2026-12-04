"""v1.106.13 (QA 5/16 – data and transactions): an approval level is decided once.

The HR approval levels (leave, late-in / early-out, general requests, documents, resignations, assets, loans, advance salary, air
tickets, payslips) set "Approved" / "Rejected" and moved the request on without checking that the level was still pending. A second
click – or two approvers / delegates pressing Approve at the same moment – approved the level again and moved the request on a second
time (a later level skipped, the leave counted twice). Now the level is locked, read again and refused when it is no longer pending.
"""
import functools
import logging

from django.db import transaction
from rest_framework import status
from rest_framework.exceptions import APIException

log = logging.getLogger(__name__)


class AlreadyDecided(APIException, ValueError):
    """A ValueError (the views that catch ValueError answer 400 with its text) and a DRF error (409 everywhere else)."""
    status_code = status.HTTP_409_CONFLICT
    default_code = 'already_decided'

    def __init__(self, text):
        APIException.__init__(self, text)
        ValueError.__init__(self, text)

    def __str__(self):
        return str(self.detail)


def _guard(cls, name):
    orig = cls.__dict__.get(name)
    if orig is None or getattr(orig, '_decide_once', False):
        return
    pending = str(getattr(cls, 'PENDING', 'Pending')).lower()

    @functools.wraps(orig)
    def wrapper(self, *a, **k):
        if not self.pk:
            return orig(self, *a, **k)
        with transaction.atomic():
            now = type(self).objects.select_for_update().filter(pk=self.pk).values_list('status', flat=True).first()
            if now is not None and str(now).lower() != pending:
                try:
                    from Translations.i18n import tr
                except Exception:   # noqa: BLE001
                    def tr(x):
                        return x
                raise AlreadyDecided(tr('This approval was already decided ({status}) – refresh the list.').replace('{status}', str(now)))
            return orig(self, *a, **k)
    wrapper._decide_once = True
    setattr(cls, name, wrapper)


def install():
    from django.apps import apps
    n = 0
    for m in apps.get_models():
        if m._meta.proxy or not any(f.name == 'status' for f in m._meta.fields):
            continue
        if not (m.__name__.endswith('Approval') and any(f.name in ('approver', 'approver_id') for f in m._meta.fields)):
            continue
        for name in ('approve', 'reject'):
            if name in m.__dict__:
                _guard(m, name)
                n += 1
    log.debug('decide_once: %s approval methods guarded', n)
