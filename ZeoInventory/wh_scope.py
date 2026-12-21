"""v1.107.10 (QA 6/16 on 1.107.9): warehouse rights in the Inventory reports and dashboard.

A storekeeper limited to some warehouses (Inventory › Warehouses › users) saw only the stock documents of those warehouses, but the
Inventory reports – valuation, stock ledger, movement, ageing, ABC, projected stock, reorder, slow movers, requisitions – showed the
stock, quantities and values of every warehouse. While a report of the Inventory app runs for such a user, the stock records keep to
the warehouses the user may work in (the rule of the stock documents list, app.doc_scope)."""
import contextvars as _cv
import types as _types

from django.db.models import Q

WAREHOUSES = _cv.ContextVar('zeo_inv_warehouses', default=None)
_PATCHED = set()

# model name → the paths to its warehouse (a record matches when any path is one of the user's warehouses)
PATHS = {
    'StockDoc': ('warehouse', 'to_warehouse'), 'StockDocLine': ('doc__warehouse', 'doc__to_warehouse'),
    'StockMove': ('warehouse',), 'StockValue': ('warehouse',), 'CostLayer': ('move__warehouse',),
    'CostApplication': ('out_move__warehouse',), 'Reservation': ('warehouse',), 'ReorderRule': ('warehouse',),
    'CountPlan': ('warehouse',), 'Requisition': ('warehouse',), 'RequisitionLine': ('requisition__warehouse',),
    'Bin': ('warehouse',), 'Container': ('warehouse',), 'PickWave': ('warehouse',), 'ReceiptCheck': ('warehouse',),
    'RfidTag': ('warehouse',), 'CustomerUsage': ('warehouse',), 'CustomerUsageLine': ('usage__warehouse',),
}


def limited(request):
    """the ids of the warehouses the user may work in, or None (every warehouse) – as app.doc_scope"""
    if request is None:
        return None
    try:
        from .app import app
        from . import services as S
        if app.is_admin(request) or app.any(request, 'inv_manager', 'inv_accountant', 'inv_viewer'):
            return None
        return S.allowed_warehouses(request.user)
    except Exception:   # noqa: BLE001
        return None


def _install():
    from django.apps import apps
    for name, paths in PATHS.items():
        try:
            model = apps.get_model('ZeoInventory', name)
        except LookupError:
            continue
        if model in _PATCHED:
            continue
        _PATCHED.add(model)
        for mgr in model._meta.managers:
            orig = mgr.get_queryset

            def get_queryset(self, _orig=orig, _paths=paths):
                qs = _orig()
                ids = WAREHOUSES.get()
                if ids is not None:
                    q = Q(pk__in=[])
                    for p in _paths:
                        q |= Q(**{f'{p}_id__in' if '__' not in p else f'{p}__in': ids})
                    qs = qs.filter(q)
                return qs
            mgr.get_queryset = _types.MethodType(get_queryset, mgr)


def scoped(fn, request_of=lambda run: getattr(run, 'request', None)):
    """fn(run) with the stock records limited to the user's warehouses (when warehouse rights limit the user)"""
    def run_(run, *args, **kw):
        ids = limited(request_of(run)) if WAREHOUSES.get() is None else None
        if ids is None:
            return fn(run, *args, **kw)
        _install()
        tok = WAREHOUSES.set(list(ids))
        try:
            return fn(run, *args, **kw)
        finally:
            WAREHOUSES.reset(tok)
    run_.__name__ = getattr(fn, '__name__', 'report')
    try:
        run_.__dict__.update(getattr(fn, '__dict__', {}) or {})
    except Exception:   # noqa: BLE001
        pass
    return run_
