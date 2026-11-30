"""v1.105.0 – the journal of the demo screens: every record the screen fillers made through the screens' APIs (and every workflow step),
in the order they were made. demo_export turns it into an upload workbook (the same records made again through the same APIs, with the
links between them as references) and into the readable help workbooks. Off unless start() is called (the demo maker is not slowed)."""
import threading

_T = threading.local()


def start():
    _T.journal = []
    return _T.journal


def stop():
    j = getattr(_T, 'journal', None)
    _T.journal = None
    return j or []


def on():
    return getattr(_T, 'journal', None) is not None


def add(method, path, data, status, res, model=None, user=None, screen=''):
    j = getattr(_T, 'journal', None)
    if j is None or status >= 300 or method not in ('post', 'patch', 'put'):
        return
    rid = res.get('id') if isinstance(res, dict) else None
    j.append({'method': method, 'path': path, 'data': data, 'id': rid,
              'model': f'{model._meta.app_label}.{model.__name__}' if model is not None else '',
              'user': getattr(user, 'username', '') if user is not None else '', 'screen': screen})


def set_date(model, pk, day):
    """the business day of a record made earlier (the filler moves its created time): the @date of its row"""
    j = getattr(_T, 'journal', None)
    if not j:
        return
    lab = f'{model._meta.app_label}.{model.__name__}'
    for e in reversed(j):
        if e['id'] == pk and e['model'] == lab and e['path'].endswith('/'):
            e['date'] = str(day)
            return


def recording(job):
    """a decorator for the workbook jobs: with ZEO_DEMO_RECORD=<folder> the job's journal is written to
    <folder>/<schema>-<job>.json (the demo maker of the help workbooks); else the job runs as it is"""
    import functools
    import json
    import os

    def wrap(fn):
        @functools.wraps(fn)
        def run(row):
            folder = os.environ.get('ZEO_DEMO_RECORD')
            if not folder:
                return fn(row)
            from django.db import connection
            start()
            try:
                return fn(row)
            finally:
                j = stop()
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, f'{connection.schema_name}-{job}.json'), 'w') as fh:
                    json.dump(j, fh, default=str)
        return run
    return wrap
