"""v1.107.2 (QA 12/16) – every report and dashboard shows its rows in a fixed order.

A report that read its records without an order of its own (or with an order that two records can share: the same date, the same
name) showed them in the order PostgreSQL keeps them on disk. That order changes after an update, a VACUUM FULL, a restore or a move
to another server: the same report, the same rows, in another order (found in the QA 12/16 test that put every table's rows in another
physical order: Assets, Documents and expiry, Leave balance, Overtime, Approvals queue, Delivery route list …).

While a report or a dashboard is being made (fixed_order(), and FixedOrderMiddleware for the dashboard addresses), every query of
records gets its record id as the last order: a query without an order is read by id, a query with an order keeps it and takes the
id after it for records that share a place. The order the report asked for never changes; only ties are settled. Queries that group
or count (GROUP BY), DISTINCT ON, unions and DISTINCT queries of a few columns are left as they are.
"""
import contextlib
import contextvars

_ON = contextvars.ContextVar('zeo_fixed_order', default=False)
_installed = False

DASH_PATHS = ('/dashboard/api/', '/insights/api/')


def active():
    return _ON.get()


@contextlib.contextmanager
def fixed_order():
    token = _ON.set(True)
    try:
        yield
    finally:
        _ON.reset(token)


def _settle(qs):
    """give the query of qs the record id as its last order (in place, before it is read)"""
    try:
        q = qs.query
        if q.combinator or q.group_by is not None or q.distinct_fields or q.extra_order_by:
            return
        from django.db.models.query import ModelIterable
        if q.distinct and qs._iterable_class is not ModelIterable:
            return   # DISTINCT of a few columns: an order by id would need the id among them
        meta = q.get_meta()
        if meta is None or meta.pk is None:
            return
        order = list(q.order_by)
        if not order and q.default_ordering and meta.ordering:
            order = list(meta.ordering)
        if any(isinstance(o, str) and o == '?' for o in order):
            return
        names = {o.lstrip('-') for o in order if isinstance(o, str)}
        if names & {'pk', 'id', meta.pk.name, meta.pk.attname}:
            return
        q.clear_ordering(force=True)
        q.add_ordering(*order, 'pk')
    except Exception:   # noqa: BLE001 – a report is never refused for its order
        return


def install():
    """patch QuerySet once: while fixed_order() is on, a query of records is settled before it is read"""
    global _installed
    if _installed:
        return
    from django.db.models.query import QuerySet
    orig_fetch, orig_iter = QuerySet._fetch_all, QuerySet.iterator

    def _fetch_all(self):
        if self._result_cache is None and _ON.get():
            _settle(self)
        return orig_fetch(self)

    def iterator(self, *a, **k):
        if _ON.get():
            _settle(self)
        return orig_iter(self, *a, **k)

    QuerySet._fetch_all = _fetch_all
    QuerySet.iterator = iterator
    _installed = True


def _dash_path(path):
    p = path or ''
    return p.startswith(DASH_PATHS) or '/api/dashboard/' in p


class FixedOrderMiddleware:
    """the dashboards (every app's /api/dashboard/, the CEO, overview, home, self-service, team and employee dashboards, Insights)
    and the reports read their records in a fixed order"""

    def __init__(self, get_response):
        install()
        self.get_response = get_response

    def __call__(self, request):
        if request.method == 'GET' and _dash_path(request.path):
            with fixed_order():
                return self.get_response(request)
        return self.get_response(request)
