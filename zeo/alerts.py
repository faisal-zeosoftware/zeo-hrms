"""v1.106.12 fix (QA 15 – live server): errors and failed health checks reach a person.

Until now an error was only written to the console log (journalctl) and the health checks were only seen when an administrator
opened Settings › System health. Three things here:

* ``ThrottledMailHandler`` – a logging handler: an ERROR (with its traceback) is e-mailed to ZEO_ALERT_EMAILS, the same error at
  most once in 30 minutes (no flood when a job fails for every company).
* ``health_alert()`` – the beat job ``zeoadmin-health-alert`` (every 30 minutes): database, cache, workers, scheduler, scheduled
  jobs, storage and backups; what is red is e-mailed, the same problem at most every 6 hours, and "back to normal" once.
* ``health_view`` – ``/health/`` for an uptime monitor or a load balancer: 200 {"status": "ok"} or 503 {"status": "fail"} with
  the names of the failing parts only (no versions, paths or data). No login.

Settings (.env): ZEO_ALERT_EMAILS=ops@yourcompany.com,it@yourcompany.com (empty: no e-mails, the log only).
"""
import hashlib
import logging
import time

from django.conf import settings

log = logging.getLogger(__name__)


def recipients():
    raw = getattr(settings, 'ZEO_ALERT_EMAILS', '') or ''
    return [x.strip() for x in raw.replace(';', ',').split(',') if '@' in x]


def _once(key, seconds):
    """True the first time in `seconds` (cache); True too when the cache cannot be reached (better twice than never)"""
    try:
        from django.core.cache import cache
        return bool(cache.add('zeo:alert:' + hashlib.md5(key.encode()).hexdigest(), 1, seconds))
    except Exception:   # noqa: BLE001
        return True


def _send(subject, body):
    to = recipients()
    if not to:
        return 0
    try:
        from django.core.mail import EmailMessage
        host = (getattr(settings, 'ZEO_APP_URL', '') or '').split('//')[-1].strip('/') or 'ZEO'
        # the server's own alert: never stopped by a company being a test copy (neutralized), never changes the request's schema
        from django.core.mail import get_connection
        conn = get_connection(backend=settings.ZEO_REAL_EMAIL_BACKEND, fail_silently=True)
        EmailMessage(f'[ZEO {host}] {subject}'[:200], body, settings.DEFAULT_FROM_EMAIL, to, connection=conn).send(fail_silently=True)
        return len(to)
    except Exception:   # noqa: BLE001 – an alert never breaks what it reports on
        return 0


class ThrottledMailHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self._busy = False

    def emit(self, record):
        if self._busy or record.name.startswith('zeo.alerts'):
            return
        self._busy = True
        try:
            msg = record.getMessage()
            where = f'{record.name}:{record.lineno}'
            ref = ''
            try:   # v1.106.16 (QA 16/16 item 12) every error: its bug reference and a line in the error register (zeo/monitor.py)
                from . import monitor
                ref, ewhere, ekind, emsg = monitor.ref_for_record(record)
                monitor.record_error(ref, ewhere, ekind, emsg)
            except Exception:   # noqa: BLE001
                pass
            if not recipients():
                return
            if not _once(f'log:{ref or where}:{"" if ref else msg[:120]}', 1800):
                return
            text = self.format(record) if self.formatter else msg
            if record.exc_info and not self.formatter:
                import traceback
                text += '\n\n' + ''.join(traceback.format_exception(*record.exc_info))[-6000:]
            schema = ''
            try:
                from django.db import connection
                schema = getattr(connection, 'schema_name', '')
            except Exception:   # noqa: BLE001
                pass
            _send(f'Error {ref}: {msg[:80]}' if ref else f'Error: {msg[:90]}', (f'Bug reference {ref} – put it on the ticket; the daily error report '
                  f'counts it.\n' if ref else '') + f'{record.levelname} in {where}' + (f' (company {schema})' if schema else '') + f'\n\n{text}')
        except Exception:   # noqa: BLE001
            pass
        finally:
            self._busy = False


CHECKS = ('check_db', 'check_cache', 'check_celery', 'check_beat', 'check_jobs', 'check_storage', 'check_backup')


def health_alert():
    from django.db import connection
    from ZeoAdmin import health as H
    connection.set_schema_to_public()
    bad, fine = [], []
    for fn in CHECKS:
        try:
            c = getattr(H, fn)()
        except Exception as e:   # noqa: BLE001
            c = {'key': fn, 'label': fn, 'state': 'bad', 'text': str(e)[:200], 'detail': ''}
        (bad if c.get('state') == 'bad' else fine).append(c)
    sent = 0
    for c in bad:
        if _once(f'health:{c["key"]}:{c.get("text", "")[:60]}', 6 * 3600):
            try:
                from django.core.cache import cache
                cache.set(f'zeo:alert:open:{c["key"]}', 1, 30 * 86400)
            except Exception:   # noqa: BLE001
                pass
            sent += bool(_send(f'{c["label"]}: {c["text"]}', f'{c["label"]}: {c["text"]}\n{c.get("detail") or ""}\n\nSettings › System health shows all the checks.'))
    for c in fine:   # back to normal: once
        try:
            from django.core.cache import cache
            if cache.get(f'zeo:alert:open:{c["key"]}'):
                cache.delete(f'zeo:alert:open:{c["key"]}')
                sent += bool(_send(f'{c["label"]}: back to normal', f'{c["label"]}: {c.get("text") or "OK"}'))
        except Exception:   # noqa: BLE001
            pass
    return {'bad': [c['key'] for c in bad], 'mails': sent}


def health_view(request):
    from django.http import JsonResponse
    from django.db import connection
    failing = []
    try:
        connection.set_schema_to_public()
        with connection.cursor() as cur:
            cur.execute('select 1')
    except Exception:   # noqa: BLE001
        failing.append('database')
    try:
        from django.core.cache import cache
        cache.set('zeo:health:ping', 1, 30)
        if cache.get('zeo:health:ping') != 1:
            failing.append('cache')
    except Exception:   # noqa: BLE001
        failing.append('cache')
    r = JsonResponse({'status': 'fail' if failing else 'ok', 'failing': failing, 'time': int(time.time())}, status=503 if failing else 200)
    r['Cache-Control'] = 'no-store'
    return r
