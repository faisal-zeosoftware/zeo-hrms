"""v1.106.13 – a look-up kept for one request (QA 10/16, performance).

Some small look-ups (a company option, an employee by id) were read from the database again for every row of a list or report:
the employee list read the payroll warning options 6 times per employee, the home dashboard the same employee once per pending
approval. get() keeps the answer for the rest of the request:

    from zeo import reqcache
    v = reqcache.get('company-option', key, lambda: read(key), models=('ZeoApps.CompanyOption',))

- per company (schema) and per thread; emptied when a request starts;
- emptied for a namespace when one of its models is saved or deleted, or its many-to-many links change (in this process – another
  process's request starts empty);
- at most `ttl` seconds old (5 s), for code that runs outside a request (Celery, commands).
"""
import threading
import time

from django.core.signals import request_finished, request_started

_local = threading.local()
_watched = set()


def clear(*args, **kwargs):
    _local.d = {}


def _start(*args, **kwargs):
    _local.d = {}
    _local.in_request = True


def _finish(*args, **kwargs):
    _local.in_request = False


request_started.connect(_start, dispatch_uid='zeo_reqcache_request')
request_finished.connect(_finish, dispatch_uid='zeo_reqcache_request_done')


def forget(ns):
    d = getattr(_local, 'd', None)
    if d:
        for k in [k for k in d if k[1] == ns]:
            d.pop(k, None)


def _watch(ns, models):
    from django.apps import apps
    from django.db.models.signals import post_save, post_delete, m2m_changed
    for label in models:
        if (ns, label) in _watched:
            continue
        model = apps.get_model(label)
        handler = (lambda n: (lambda *a, **k: forget(n)))(ns)
        post_save.connect(handler, sender=model, weak=False, dispatch_uid=f'zeo_reqcache_{ns}_{label}_save')
        post_delete.connect(handler, sender=model, weak=False, dispatch_uid=f'zeo_reqcache_{ns}_{label}_delete')
        for f in model._meta.many_to_many:   # links added / removed (an assignment's employees, branches …)
            m2m_changed.connect(handler, sender=f.remote_field.through, weak=False, dispatch_uid=f'zeo_reqcache_{ns}_{label}_{f.name}_m2m')
        _watched.add((ns, label))


def get(ns, key, fn, models=(), ttl=5.0, outside=True):
    """outside=False: kept inside a request only – in a Celery task, a command or a script every call reads again (v1.107.1: the settings
    row of an app, cached since QA 10, was up to 5 s old in a worker or a script after a change made through the screens)"""
    from django.db import connection
    if not outside and not getattr(_local, 'in_request', False):
        return fn()
    if models:
        _watch(ns, models)
    d = getattr(_local, 'd', None)
    if d is None:
        d = _local.d = {}
    k = (getattr(connection, 'schema_name', ''), ns, key)
    hit = d.get(k)
    now = time.monotonic()
    if hit is not None and now - hit[0] < ttl:
        return hit[1]
    v = fn()
    d[k] = (now, v)
    return v
