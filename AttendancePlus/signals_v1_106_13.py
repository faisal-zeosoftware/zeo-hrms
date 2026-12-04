"""v1.106.13 (QA 7/16 – integrations): device punches kept because no employee had their PIN (UnmatchedPunch) are saved as soon as
the PIN mapping (Employee machine mapping) or the employee with that code exists. After the transaction commits; never stops the save."""
import logging

from django.db import connection, transaction

log = logging.getLogger(__name__)


def _later(pins):
    pins = [str(p).strip() for p in pins if str(p or '').strip()]
    if not pins or getattr(connection, 'schema_name', 'public') in ('', 'public') or 'template' in getattr(connection, 'schema_name', ''):
        return

    def run():
        try:
            from . import models as M
            if not M.UnmatchedPunch.objects.filter(saved_at__isnull=True, pin__in=pins).exists():
                return
            from .services import replay_unmatched
            replay_unmatched(pins=pins)
        except Exception:   # noqa: BLE001 – not migrated yet, or a punch that fails: it stays kept and is tried again
            log.exception('unmatched punches not saved')
    transaction.on_commit(run)


def mapping_saved(sender, instance, **kw):
    _later([getattr(instance, 'machine_code', '')])


def employee_saved(sender, instance, created=False, **kw):
    code = getattr(instance, 'emp_code', '') or ''
    if code:
        _later([code])
