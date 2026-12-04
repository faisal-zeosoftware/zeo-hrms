"""v1.106.13 (QA 7/16 – resilience): the database cannot be reached.

Before, SchemaMiddleware answered 400 {"error": "connection to server at \\"127.0.0.1\\", port 5432 failed: Connection refused …"} – a
client error (integrations and devices that stop on 4xx gave up; the address of the database was shown), and the screens of the
public apps gave the HTML "Server Error (500)". Now every call answers 503 with Retry-After and a clear message: nothing was saved,
try again in a minute. ZKTeco devices get a plain-text 503 and send their punches again later."""
import logging

from django.db import InterfaceError, OperationalError
from django.http import HttpResponse, JsonResponse

log = logging.getLogger(__name__)
DOWN = (OperationalError, InterfaceError)


def is_down(exc):
    """an error of the connection (not of a query: a missing table is a ProgrammingError, not this)"""
    if not isinstance(exc, DOWN):
        return False
    t = str(exc).lower()
    return isinstance(exc, InterfaceError) or any(w in t for w in (
        'could not connect', 'connection refused', 'connection to server', 'server closed the connection', 'terminating connection',
        'the database system is', 'no route to host', 'timeout expired', 'could not translate host', 'connection already closed',
        'too many connections', 'remaining connection slots', 'ssl syscall', 'server terminated', 'connection reset'))


def down_response(request):
    try:
        from Translations.i18n import tr
    except Exception:   # noqa: BLE001
        def tr(s, *a):
            return s
    msg = tr('ZEO cannot reach its database right now – nothing was saved. Try again in a minute; if it keeps happening, tell the server administrator.')
    if request.path.startswith('/iclock/'):
        r = HttpResponse('Server busy – send again later', content_type='text/plain', status=503)
    else:
        r = JsonResponse({'detail': msg, 'error': msg, 'code': 'database_unavailable'}, status=503)
    r['Retry-After'] = '60'
    return r


class DatabaseDownMiddleware:
    """first in MIDDLEWARE: any request that meets a lost database connection gets the 503 above"""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            return self.get_response(request)
        except DOWN as exc:
            if not is_down(exc):
                raise
            log.error('database unavailable: %s', str(exc).splitlines()[0][:200])
            try:
                from django.db import close_old_connections
                close_old_connections()
            except Exception:   # noqa: BLE001
                pass
            return down_response(request)

    def process_exception(self, request, exc):
        if is_down(exc):
            log.error('database unavailable: %s', str(exc).splitlines()[0][:200])
            return down_response(request)
        return None


# v1.106.14 merge: QA 10/16 (performance and recovery) made the same guard – its names
def is_db_down(exc):
    return is_down(exc)


def db_down_response(request=None):
    class _R:   # down_response reads only the path
        path = getattr(request, 'path', '') or ''
    return down_response(request or _R())
