"""v1.106.18 (QA 7/16 – resilience): handing work to the background worker (Celery) when Redis, its broker, is down.

Before: an approval with an escalation time (leave, general request, advance, loan, air ticket, asset), a payslip e-mail or the air
ticket accrual waited ~20 seconds for Redis and then failed with "Retry limit exceeded while trying to reconnect to the Celery result
store" – the person saw a server error after a long wait. Now the broker is checked in 1 second (remembered for 30 seconds); when it is
down the call does not wait: the work runs in a thread of this server when that is safe (fallback), else it is left to the periodic
sweeps (escalations are also checked every 15 minutes) and the problem is logged."""
import logging
import socket
import threading
import time
from urllib.parse import urlparse

log = logging.getLogger(__name__)
_state = {'at': 0.0, 'up': True}


def broker_up():
    now = time.monotonic()
    if now - _state['at'] < 30:
        return _state['up']
    up = True
    try:
        from django.conf import settings
        u = urlparse(getattr(settings, 'CELERY_BROKER_URL', '') or '')
        if u.scheme.startswith('redis') and u.hostname:
            with socket.create_connection((u.hostname, u.port or 6379), timeout=1):
                pass
    except OSError:
        up = False
    _state.update(at=now, up=up)
    return up


def enqueue(task, args=(), countdown=None, fallback=None, what=''):
    """True when the worker got it. fallback: a function run in a thread now when the worker cannot be reached."""
    if broker_up():
        try:
            kw = {'retry': False, 'ignore_result': True}
            if countdown:
                kw['countdown'] = countdown
            task.apply_async(tuple(args), **kw)
            return True
        except Exception as ex:   # noqa: BLE001
            _state.update(at=time.monotonic(), up=False)
            log.warning('background worker not reached for %s: %s', what or getattr(task, 'name', task), str(ex)[:200])
    else:
        log.warning('background worker (Redis) down – %s %s', what or getattr(task, 'name', task), 'run here' if fallback else 'left to the periodic jobs')
    if fallback is not None:
        def run():
            from django.db import close_old_connections
            close_old_connections()
            try:
                fallback()
            except Exception:   # noqa: BLE001
                log.exception('fallback of %s', what or task)
            finally:
                close_old_connections()
        threading.Thread(target=run, daemon=True, name=f'zeo-fallback-{what or "task"}'[:40]).start()
    return False
