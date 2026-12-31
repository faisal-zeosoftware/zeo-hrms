"""v1.73.19 (item 10) – did every scheduled job run? Celery beat sends the jobs of settings.CELERY_BEAT_SCHEDULE to the workers; until
now only the beat itself left a heartbeat, so a job that failed every night (or a task name that no longer exists) went unnoticed.
Every run of a scheduled job is recorded here (start, end, seconds, ok / the error) in the cache, and Settings › System health ›
"Scheduled jobs" lists the jobs that failed, never ran or are late for their own schedule.
"""
import logging
import time

from django.conf import settings

log = logging.getLogger(__name__)
KEY = 'zeo:jobs:runs:' + __import__('hashlib').md5(str(getattr(settings, 'BASE_DIR', '')).encode()).hexdigest()[:8]   # one server's jobs (a shared Redis)
KEEP = 40 * 24 * 3600


def scheduled():
    """{task name: (entry name, schedule)} of the beat schedule"""
    out = {}
    for name, e in (getattr(settings, 'CELERY_BEAT_SCHEDULE', {}) or {}).items():
        if e.get('task'):
            out[e['task']] = (name, e.get('schedule'))
    return out


def runs():
    try:
        from django.core.cache import cache
        return dict(cache.get(KEY) or {})
    except Exception:   # noqa: BLE001
        return {}


def _save(task, **kw):
    try:
        from django.core.cache import cache
        d = dict(cache.get(KEY) or {})
        row = dict(d.get(task) or {})
        row.update(kw)
        d[task] = row
        cache.set(KEY, d, KEEP)
    except Exception:   # noqa: BLE001
        log.debug('job watch not saved', exc_info=True)


_started = {}


class _ErrorCatcher(logging.Handler):
    """v1.106.12 fix (QA 15): the daily jobs run each company on its own and write a company's error to the log – the job itself
    then ended "ok", so a company whose job failed every night (a wrong recurring entry, a broken reminder) showed nothing in
    System health. The errors logged while a scheduled job runs are counted and the last one kept."""
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.count, self.last, self.transient = 0, '', 0

    def emit(self, record):
        self.count += 1
        if record.exc_info and is_transient(record.exc_info[1]):   # v1.107.2 (QA 17, J-01)
            self.transient += 1
        try:
            self.last = (record.getMessage() + (f' – {record.exc_info[0].__name__}: {record.exc_info[1]}' if record.exc_info else ''))[:300]
        except Exception:   # noqa: BLE001
            self.last = 'error'


_catchers = {}


def on_prerun(sender=None, task_id=None, task=None, **kw):
    name = getattr(task, 'name', None) or getattr(sender, 'name', None)
    if name in scheduled():
        _started[task_id] = time.time()
        h = _ErrorCatcher()
        logging.getLogger().addHandler(h)
        _catchers[task_id] = h
        _save(name, started=time.time(), running=True)


def on_postrun(sender=None, task_id=None, task=None, state=None, retval=None, **kw):
    name = getattr(task, 'name', None) or getattr(sender, 'name', None)
    if name not in scheduled():
        return
    t0 = _started.pop(task_id, None)
    h = _catchers.pop(task_id, None)
    if h is not None:
        logging.getLogger().removeHandler(h)
    ok = state in (None, 'SUCCESS')
    row = {'ended': time.time(), 'running': False, 'secs': round(time.time() - t0, 1) if t0 else None, 'ok': ok,
           'errors': h.count if h else 0, 'last_error': h.last if h else ''}
    if ok:
        row.update(last_ok=time.time(), error='')
    _save(name, **row)


def on_failure(sender=None, task_id=None, exception=None, **kw):
    name = getattr(sender, 'name', None)
    if name in scheduled():
        _save(name, ok=False, failed=time.time(), error=f'{type(exception).__name__}: {exception}'[:300], running=False)


def install():
    from celery.signals import task_failure, task_postrun, task_prerun
    task_prerun.connect(on_prerun, weak=False, dispatch_uid='zeo_jobwatch_pre')
    task_postrun.connect(on_postrun, weak=False, dispatch_uid='zeo_jobwatch_post')
    task_failure.connect(on_failure, weak=False, dispatch_uid='zeo_jobwatch_fail')


def every_seconds(schedule):
    """How often a crontab / timedelta schedule runs (the longest gap), in seconds."""
    from datetime import timedelta
    if isinstance(schedule, timedelta):
        return schedule.total_seconds()
    if isinstance(schedule, (int, float)):
        return float(schedule)
    try:
        mins, hours = schedule.minute, schedule.hour
        dom, dow, moy = schedule.day_of_month, schedule.day_of_week, schedule.month_of_year
        if len(moy) < 12:
            return 366 * 86400
        if len(dom) < 31:
            return 31 * 86400
        if len(dow) < 7:
            return 7 * 86400
        if len(hours) < 24:
            hs = sorted(hours)
            gaps = [b - a for a, b in zip(hs, hs[1:])] + [24 - hs[-1] + hs[0]]
            return max(gaps) * 3600
        ms = sorted(mins)
        gaps = [b - a for a, b in zip(ms, ms[1:])] + [60 - ms[-1] + ms[0]]
        return max(gaps) * 60
    except Exception:   # noqa: BLE001
        return 86400


_REGISTERED = {}


def status(now=None):
    """[{job, task, every, last_run, last_ok, secs, state: ok | failed | late | never | missing, error}] – missing = the task is not
    registered (a typo or a removed app)."""
    now = now or time.time()
    registered = _REGISTERED.get('set')
    if registered is None:   # v1.107.23 (P3 speed) once per server process – the health page asked twice, 2.2 s each time
        try:
            from zeo.celery import app
            app.loader.import_default_modules()   # the web server has not imported the apps' tasks modules
            registered = set(app.tasks.keys())
            _REGISTERED['set'] = registered
        except Exception:   # noqa: BLE001
            registered = None
    d = runs()
    out = []
    for task, (name, sch) in sorted(scheduled().items(), key=lambda x: x[1][0]):
        every = every_seconds(sch)
        r = d.get(task) or {}
        last = r.get('ended') or r.get('failed') or r.get('started')
        if registered is not None and task not in registered:
            st = 'missing'
        elif r.get('ok') is False:
            st = 'failed'
        elif r.get('errors'):   # v1.106.12 fix: ran, but a company's part failed (see the log)
            st = 'errors'
        elif not last:
            st = 'never'
        elif now - last > every * 2 + 900:
            st = 'late'
        else:
            st = 'ok'
        out.append({'job': name, 'task': task, 'every': every, 'last_run': last, 'last_ok': r.get('last_ok'), 'secs': r.get('secs'),
                    'running': bool(r.get('running')), 'state': st,
                    'error': r.get('error') or (f"{r.get('errors')} error(s) in the log, the last: {r.get('last_error')}" if st == 'errors' else '')})
    return out


# ------------------------------------------------------------------ v1.106.12 fix (QA 15): a scheduled job runs once in its slot
def slot_key(task_name, now=None):
    """the key of this run's slot: the hour of an hourly job, the day of a daily or weekly one, the month of a monthly one; None for
    jobs every few minutes (they are safe to run again)"""
    ent = scheduled().get(task_name)
    if not ent:
        return None, 0
    every = every_seconds(ent[1])
    if every < 3600:
        return None, 0
    t = time.gmtime(now or time.time())
    if every < 86400:
        slot = time.strftime('%Y%m%d%H', t)
    elif every <= 7 * 86400:
        slot = time.strftime('%Y%m%d', t)
    else:
        slot = time.strftime('%Y%m', t)
    return f'{KEY}:slot:{task_name}:{slot}', int(min(every, 32 * 86400))


# ------------------------------------------------------------------ v1.107.2 (QA 17, J-01): a job that fails for a passing reason runs again
class TransientJobError(Exception):
    """a company's part of a scheduled job failed because the database or Redis could not be reached – the job runs again"""


def is_transient(exc):
    """the database, Redis or the network was briefly unavailable (a restart, a failover, a lock wait) – not a fault in the data"""
    if exc is None:
        return False
    try:
        from django.db import InterfaceError, OperationalError
        if isinstance(exc, (OperationalError, InterfaceError)):
            return True
    except Exception:   # noqa: BLE001
        pass
    try:
        from redis.exceptions import ConnectionError as RedisConn, TimeoutError as RedisTimeout
        if isinstance(exc, (RedisConn, RedisTimeout)):
            return True
    except Exception:   # noqa: BLE001
        pass
    try:
        from kombu.exceptions import OperationalError as KombuOp
        if isinstance(exc, KombuOp):
            return True
    except Exception:   # noqa: BLE001
        pass
    return isinstance(exc, (TransientJobError, ConnectionError, TimeoutError))


def _transient_types():
    out = [TransientJobError, ConnectionError, TimeoutError]
    for mod, names in (('django.db', ('OperationalError', 'InterfaceError')), ('redis.exceptions', ('ConnectionError', 'TimeoutError')),
                       ('kombu.exceptions', ('OperationalError',))):
        try:
            m = __import__(mod, fromlist=list(names))
            out += [getattr(m, n) for n in names]
        except Exception:   # noqa: BLE001
            pass
    return tuple(out)


try:
    from celery import Task as _CeleryTask
except Exception:   # noqa: BLE001
    _CeleryTask = object


class SlotTask(_CeleryTask):
    """Celery delivers a task at least once: after a worker restart, a lost acknowledgement or the Redis visibility timeout the
    same scheduled run comes again, and a daily job then sent its reminders, escalations and e-mails twice. A run sent by beat
    (header zeo_beat) that finds its slot already taken is skipped. A job started by hand (Run now, a shell) is never skipped.

    v1.107.2 (QA 17, J-01): retry on failure. Before, a job that failed because the database or Redis was briefly unavailable (a
    restart, a failover) ended FAILED and waited for its next slot – for a daily job, the next day: the leave accrual, the
    absences, the reminders of that day were never done. Now such a job – or a company's part of it that failed for that reason
    (the error is logged and the other companies go on) – runs again after 1, 2, 4 minutes (at most 3 times, then FAILED in System
    health as before). Its slot is given back when it fails, so the retry is not skipped as a second delivery. The jobs keep
    their own guards (what was sent or posted is marked), so the companies that had finished are not done twice."""
    autoretry_for = _transient_types()
    max_retries = 3
    retry_backoff = 60
    retry_backoff_max = 600
    retry_jitter = True

    def __call__(self, *args, **kwargs):
        beat = None
        try:
            req = self.request
            beat = getattr(req, 'zeo_beat', None) or ((getattr(req, 'headers', None) or {}).get('zeo_beat'))
        except Exception:   # noqa: BLE001
            beat = None
        if beat:
            key, ttl = slot_key(self.name)
            if key:
                try:
                    from django.core.cache import cache
                    if not cache.add(key, time.time(), ttl):
                        log.warning('scheduled job %s (%s) already ran in this slot – this delivery is skipped', self.name, beat)
                        return 'skipped: already ran in this slot'
                except Exception:   # noqa: BLE001 – without the cache the job runs as before
                    pass
        else:
            key = None
        try:
            out = super().__call__(*args, **kwargs)
            h = _catchers.get(getattr(self.request, 'id', None))
            if h is not None and h.transient and not getattr(self.request, 'called_directly', True):
                n = int(getattr(self.request, 'retries', 0) or 0)
                raise self.retry(exc=TransientJobError(f'{h.transient} company part(s) failed for a passing reason – {h.last}'),
                                 countdown=min(self.retry_backoff_max, self.retry_backoff * 2 ** n), max_retries=self.max_retries)
            return out
        except Exception:
            if key:
                try:
                    from django.core.cache import cache
                    cache.delete(key)
                except Exception:   # noqa: BLE001
                    pass
            raise

