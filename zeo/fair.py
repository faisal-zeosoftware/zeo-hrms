"""v1.107.2 (QA 10/16 – cloud) a fair share of the server between companies.

One server (ZEO Cloud: many customers; on premise: several companies of one group) shares three things. Before 1.107.2 one
company could take all of each:

1. The background threads of the web server that work out long reports and exports (DataTools/request_jobs.get_in_background).
   Every long report started a thread of its own – twenty users of one company opening a two-year ledger started twenty threads in
   the processes that answer every other company too. Now each server process runs at most ZEO_JOB_THREADS of them (default 2) and
   at most ZEO_JOBS_PER_COMPANY of one company (default 1) while others wait; the others wait in line, company by company in turn
   (round robin), so the next company's report starts before the first company's tenth. When no other company waits, a company may
   use the idle threads too, one always kept free for the next company (a single company's reports are not held back for nothing).
   The threads run at a lower priority (ZEO_JOB_NICE, default 10): they use the idle processor time and give way to the requests. A report that waits shows "Preparing the report…" as before.

2. The Celery queue "bulk" (payroll runs, imports, exports, workbooks, payslip e-mails). It was first come, first served: one
   company's 2,000 payslip e-mails or five payroll runs held every other company's import behind them. Now a company runs at most
   ZEO_BULK_PER_COMPANY bulk jobs at once (default: half the worker's processes, at least 1); a job above that share is set
   aside in the company's own waiting list (Redis) and sent again when one of the company's jobs ends. On by default on ZEO Cloud
   (ZEO_CLOUD), off on premise (one customer – its jobs may use every worker); ZEO_FAIR=on / off decides otherwise – so other companies' jobs
   reach the free workers at once. A waiting list is also picked up every minute (beat: zeo.fair.kick), so a worker that died never
   leaves a company waiting.

3. Requests: zeo.throttles.ZeoCompanyThrottle – ZEO_RATE_COMPANY requests a minute per company (default 6000 = 100 a second,
   all its users together). deploy/nginx-zeo.conf limits the same before the request reaches ZEO.

Redis down: no limits (everything runs at once, as before) – fairness never stops work.
"""
import collections
import logging
import os
import threading
import time
import uuid

log = logging.getLogger(__name__)


def _int(name, default):
    try:
        return max(1, int(os.environ.get(name, '') or default))
    except ValueError:
        return default


JOB_THREADS = _int('ZEO_JOB_THREADS', 2)
JOBS_PER_COMPANY = _int('ZEO_JOBS_PER_COMPANY', 1)
SLOT_TTL = 120   # seconds a running bulk job's slot lives without a heartbeat (a dead worker frees it after this)
HOST = __import__('socket').gethostname()


# ------------------------------------------------------------------ 1. background threads of the web server
_cv = threading.Condition()
_waiting = collections.OrderedDict()   # schema -> deque of (fn, args, name)
_running = collections.Counter()
_total = [0]


def run_thread(schema, fn, args=(), name='zeo-job', touch=None):
    """Run fn(*args) in a background thread of this process, in turn with the other companies (see 1. above).
    touch(): called every 30 s while the job waits (its heartbeat – a waiting job is not "stalled")."""
    with _cv:
        _waiting.setdefault(schema or 'public', collections.deque()).append((fn, args, name, touch))
        _start()
        if _waiting and not _ticker[0]:
            _ticker[0] = True
            threading.Thread(target=_tick, name='zeo-fair-tick', daemon=True).start()


_ticker = [False]


def _tick():
    while True:
        time.sleep(30)
        with _cv:
            touches = [t for q in _waiting.values() for (_f, _a, _n, t) in q if t]
            if not _waiting:
                _ticker[0] = False
                return
        for t in touches:
            try:
                t()
            except Exception:   # noqa: BLE001
                pass


def _next():
    for s in list(_waiting):   # a company under its share, in turn
        q = _waiting[s]
        if q and _running[s] < JOBS_PER_COMPANY:
            return _pop(s)
    # nobody under its share waits: a company may use idle threads beyond its share, one thread always kept for another company
    if _total[0] < JOB_THREADS - 1:
        for s in list(_waiting):
            if _waiting[s]:
                return _pop(s)
    return None


def _pop(s):
    q = _waiting[s]
    item = q.popleft()
    _waiting.move_to_end(s)   # the next company first next time
    if not q:
        del _waiting[s]
    return s, item


def _start():
    while _total[0] < JOB_THREADS:
        n = _next()
        if n is None:
            return
        s, (fn, args, name, _touch) = n
        _running[s] += 1
        _total[0] += 1
        threading.Thread(target=_run, args=(s, fn, args), name=name, daemon=True).start()


JOB_NICE = int(os.environ.get('ZEO_JOB_NICE', '10') or 0)


def _run(s, fn, args):
    if JOB_NICE:   # a long report gives way to the requests of every company (Linux: the priority of this thread only)
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), JOB_NICE)
        except Exception:   # noqa: BLE001 – not Linux / not allowed: as before
            pass
    try:
        fn(*args)
    except Exception:   # noqa: BLE001 – the job records its own failure
        log.exception('background job of %s', s)
    finally:
        with _cv:
            _running[s] -= 1
            if _running[s] <= 0:
                del _running[s]
            _total[0] -= 1
            _start()


def thread_state():
    """for System health: threads running and waiting in this process"""
    with _cv:
        return {'running': _total[0], 'limit': JOB_THREADS, 'per_company': JOBS_PER_COMPANY,
                'waiting': sum(len(q) for q in _waiting.values()), 'companies_waiting': len(_waiting)}


# ------------------------------------------------------------------ 2. the Celery queue "bulk"
def bulk_on():
    """ZEO_FAIR=on / off; by default on for ZEO Cloud (many customers), off on premise (one customer: its jobs may use every worker)"""
    v = (os.environ.get('ZEO_FAIR', '') or '').lower()
    if v:
        return v not in ('off', '0', 'false', 'no')
    try:
        from django.conf import settings
        return bool(getattr(settings, 'ZEO_CLOUD', False))
    except Exception:   # noqa: BLE001
        return False


def _redis():
    try:
        from django_redis import get_redis_connection
        r = get_redis_connection('default')
        r.ping()
        return r
    except Exception:   # noqa: BLE001 – no Redis: no limits
        return None


def bulk_share():
    """a company's share of the bulk worker: ZEO_BULK_PER_COMPANY, by default half the worker's processes (at least 1) – a share as
    big as the worker would give one company every process again"""
    v = os.environ.get('ZEO_BULK_PER_COMPANY', '')
    if v:
        try:
            return max(1, int(v))
        except ValueError:
            pass
    n = 0
    try:
        from celery import current_app
        n = int(current_app.conf.worker_concurrency or 0)
    except Exception:   # noqa: BLE001
        n = 0
    return max(1, (n or os.cpu_count() or 2) // 2)


def _slots(r, schema):
    """the live slots of the company (a slot = a running bulk job with a heartbeat)"""
    return [k for k in r.scan_iter(f'zeo:fair:slot:{schema}:*', count=200)]


def _take(r, schema):
    """a slot for one more job of the company, or None when it has its share (atomic with a short lock)"""
    lock = r.lock(f'zeo:fair:lock:{schema}', timeout=5, blocking_timeout=5)
    if not lock.acquire():
        return None
    try:
        if len(_slots(r, schema)) >= bulk_share():
            return None
        key = f'zeo:fair:slot:{schema}:{HOST}:{uuid.uuid4().hex}'   # the host: a restarted worker frees the slots of its dead run
        r.set(key, 1, ex=SLOT_TTL)
        return key
    finally:
        try:
            lock.release()
        except Exception:   # noqa: BLE001
            pass


class _Beat(threading.Thread):
    def __init__(self, r, key):
        super().__init__(daemon=True)
        self.r, self.key, self.stop = r, key, threading.Event()

    def run(self):
        while not self.stop.wait(SLOT_TTL / 3):
            try:
                self.r.expire(self.key, SLOT_TTL)
            except Exception:   # noqa: BLE001
                pass


def fair_task(pos, name='schema'):
    """Decorator for a Celery task of the queue "bulk": pos / name = where its company (schema) argument is.
    Above the company's share the call is set aside in its waiting list and sent again later (see 2. above)."""
    def deco(fn):
        import functools

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            schema = kwargs.get(name) if name in kwargs else (args[pos] if len(args) > pos else None)
            r = _redis() if schema and bulk_on() else None
            if r is None:
                return fn(*args, **kwargs)
            key = _take(r, schema)
            if key is None:
                import json
                r.rpush(f'zeo:fair:wait:{schema}', json.dumps({'task': f'{fn.__module__}.{fn.__name__}', 'args': list(args), 'kwargs': kwargs}))
                r.sadd('zeo:fair:companies', schema)
                return None
            beat = _Beat(r, key)
            beat.start()
            try:
                return fn(*args, **kwargs)
            finally:
                beat.stop.set()
                try:
                    r.delete(key)
                except Exception:   # noqa: BLE001
                    pass
                release(schema, r)
        return wrapper
    return deco


def release(schema, r=None):
    """send the company's waiting jobs again while it has free slots"""
    r = r or _redis()
    if r is None:
        return 0
    import json
    from celery import current_app
    n = 0
    free = bulk_share() - len(_slots(r, schema))
    while free > 0:
        raw = r.lpop(f'zeo:fair:wait:{schema}')
        if raw is None:
            r.srem('zeo:fair:companies', schema)
            break
        try:
            j = json.loads(raw)
            current_app.send_task(j['task'], args=j.get('args') or [], kwargs=j.get('kwargs') or {})
            n += 1
            free -= 1
        except Exception:   # noqa: BLE001 – put it back, try at the next kick
            r.lpush(f'zeo:fair:wait:{schema}', raw)
            log.exception('fair release of %s', schema)
            break
    return n


def kick():
    """every minute (beat): the waiting lists of companies with a free slot are sent again (a worker that died, a lost release)"""
    r = _redis()
    if r is None:
        return 0
    n = 0
    for s in list(r.smembers('zeo:fair:companies')):
        s = s.decode() if isinstance(s, bytes) else s
        n += release(s, r)
    return n


def worker_started(**_kw):
    """Celery worker_ready: the slots held by a worker of this host that died (killed, out of memory, server restart) are freed at
    once – not SLOT_TTL later – and the companies' waiting jobs are sent again"""
    r = _redis()
    if r is None:
        return 0
    n = 0
    for k in r.scan_iter(f'zeo:fair:slot:*:{HOST}:*', count=500):
        r.delete(k)
        n += 1
    kick()
    if n:
        log.warning('fair share: %s slot(s) of a stopped worker on %s freed', n, HOST)
    return n


def bulk_state():
    """for System health: bulk jobs running and waiting per company"""
    r = _redis()
    if r is None:
        return {'redis': False}
    out = {}
    for s in r.smembers('zeo:fair:companies'):
        s = s.decode() if isinstance(s, bytes) else s
        out[s] = {'running': len(_slots(r, s)), 'waiting': r.llen(f'zeo:fair:wait:{s}')}
    return {'redis': True, 'per_company': bulk_share(), 'companies': out}
