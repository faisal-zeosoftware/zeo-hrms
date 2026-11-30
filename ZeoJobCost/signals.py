"""v1.94.0 the job cost ledger follows the documents: when a document of a job is saved in another app, that job's ledger rows are made
again after the transaction (once per job and transaction). No other app imports Job Costing – it listens to their saves."""
import logging
import threading

from django.apps import apps as djapps
from django.db import connection, transaction
from django.db.models.signals import post_delete, post_save

log = logging.getLogger(__name__)
_TL = threading.local()


def _pending():
    p = getattr(_TL, 'p', None)
    if p is None:
        p = _TL.p = set()
    return p


def _flush():
    p = set(_pending())
    _pending().clear()
    if not p:
        return
    try:
        from . import services as S
        if not S.active():
            return
        for pid in p:
            try:
                S.rebuild_project(pid)
            except Exception:   # noqa: BLE001
                log.exception('job costing rebuild of project %s', pid)
    except Exception:   # noqa: BLE001
        log.exception('job costing rebuild')


def touch(pid):
    if not pid:
        return
    if getattr(connection, 'schema_name', 'public') == 'public':
        return
    _pending().add(int(pid))
    conn = transaction.get_connection()
    queued = any(getattr(x, '__len__', None) and len(x) > 1 and x[1] is _flush for x in getattr(conn, 'run_on_commit', []) or [])
    if not queued:   # (a rolled-back transaction drops its callback: the project waits for the next commit, never lost)
        transaction.on_commit(_flush)


def _pid_po(o):
    out = {getattr(o, 'project_id', None)}
    try:
        out |= set(o.lines.exclude(project_id=None).values_list('project_id', flat=True))
    except Exception:   # noqa: BLE001
        pass
    return out


def _on(model_label, fn):
    try:
        m = djapps.get_model(*model_label.split('.'))
    except LookupError:
        return

    def handler(sender, instance, raw=False, **kw):
        if raw:
            return
        try:
            for pid in fn(instance) or ():
                touch(pid)
        except Exception:   # noqa: BLE001
            log.exception('job costing signal %s', model_label)
    post_save.connect(handler, sender=m, weak=False, dispatch_uid=f'jc-{model_label}')
    post_delete.connect(handler, sender=m, weak=False, dispatch_uid=f'jc-del-{model_label}')


def _ts(x):
    TS = djapps.get_model('ProjectManagement', 'TimeSheet')
    t = TS.objects.filter(pk=x.timesheet_id).values_list('project_id', flat=True).first()
    return [t]


def connect():
    _on('ZeoPurchase.Order', _pid_po)
    _on('ZeoPurchase.OrderLine', lambda x: [getattr(x, 'project_id', None), getattr(x.order, 'project_id', None)])
    _on('ZeoPurchase.Bill', lambda x: _pid_po(x.order))
    _on('ZeoInventory.StockDoc', lambda x: [x.project_id])
    _on('ZeoMfg.ProductionOrder', lambda x: [x.project_id])
    _on('ZeoSales.Order', lambda x: [x.project_id])
    _on('ZeoSales.OrderLine', lambda x: [x.order.project_id])
    _on('ProjectManagement.TimeSheet', lambda x: [x.project_id])
    _on('ProjectControl.TimesheetExtra', _ts)
    _on('ZeoProjects.ProjectExpense', lambda x: [x.project_id])
