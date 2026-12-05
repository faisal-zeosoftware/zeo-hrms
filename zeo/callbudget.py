"""v1.106.17 (QA 7/16 – "every external call has a timeout; a slow partner never freezes the screen").

Before: a REST / Odoo / Zoho / e-invoicing / gateway call made while a person waited on a screen could take its full limit – 60 seconds
per call, several calls for one journal – and the Odoo XML-RPC calls (Integrations, Accounting, ZEO Cloud) had no limit at all. Four
people pressing "Test" on a slow partner held all four server workers: everybody else's screens waited 52 seconds.

Now:
* While a screen waits (a web request), all calls to other systems share one budget: ZEO_CALL_BUDGET seconds (default 15) in total.
  A partner that is slower gets "no answer within … seconds" and the work goes on in the background where it can (outbox, journals,
  webhooks, messages are retried with their full limits). Background work (Celery, the send-after-save threads) keeps its own limits.
* XML-RPC (Odoo) calls have a limit too: ZEO_XMLRPC_TIMEOUT seconds (default 60) – capped by the budget on a screen.
* Code that must wait longer on a screen on purpose (Ask ZEO waiting for the AI) runs inside `long_call()`.
Installed once from zeo.dbguard (first middleware): requests, urllib.request.urlopen and xmlrpc.client follow it.
"""
import contextlib
import os
import threading
import time

_L = threading.local()


def budget_seconds():
    try:
        return max(2.0, float(os.environ.get('ZEO_CALL_BUDGET', '15')))
    except ValueError:
        return 15.0


def begin():
    _L.deadline = time.monotonic() + budget_seconds()
    _L.free = 0


def end():
    _L.deadline = None


@contextlib.contextmanager
def long_call():
    """a call that may take its own limit although a screen waits (the AI answer)"""
    _L.free = getattr(_L, 'free', 0) + 1
    try:
        yield
    finally:
        _L.free -= 1


def remaining():
    d = getattr(_L, 'deadline', None)
    if d is None or getattr(_L, 'free', 0):
        return None
    return d - time.monotonic()


def cap(timeout, default=60.0):
    """the timeout to use now: the call's own (or default) – on a screen at most what is left of the budget (0.5 s at least: the call then
    fails at once with a timeout, which every caller already reports as "no answer")"""
    rem = remaining()
    if isinstance(timeout, tuple):
        if rem is None:
            return timeout
        return tuple(max(0.5, min(t if t else rem, rem)) for t in timeout)
    t = float(timeout) if timeout else float(default)
    if rem is not None:
        t = max(0.5, min(t, rem))
    _L.last = t
    return t


def last_timeout():
    """the limit the last call of this thread had (for the message "no answer within … seconds")"""
    return getattr(_L, 'last', None)


_installed = False


def install():
    global _installed
    if _installed:
        return
    _installed = True
    import requests.sessions
    import urllib.request
    import xmlrpc.client

    orig = requests.sessions.Session.request

    def request(self, method, url, *a, **kw):
        kw['timeout'] = cap(kw.get('timeout'), 60.0)
        return orig(self, method, url, *a, **kw)
    requests.sessions.Session.request = request

    o_urlopen = urllib.request.urlopen

    def urlopen(url, data=None, timeout=None, *a, **kw):
        return o_urlopen(url, data, cap(timeout, 60.0), *a, **kw)
    urllib.request.urlopen = urlopen

    def _xml_timeout():
        try:
            t = float(os.environ.get('ZEO_XMLRPC_TIMEOUT', '60'))
        except ValueError:
            t = 60.0
        return cap(t, t)

    o_mc = xmlrpc.client.Transport.make_connection

    def make_connection(self, host):
        conn = o_mc(self, host)
        conn.timeout = _xml_timeout()   # used by http.client when it connects and reads (it had none: a hung Odoo hung ZEO)
        return conn
    xmlrpc.client.Transport.make_connection = make_connection

    o_smc = xmlrpc.client.SafeTransport.make_connection

    def safe_make_connection(self, host):
        conn = o_smc(self, host)
        conn.timeout = _xml_timeout()
        return conn
    xmlrpc.client.SafeTransport.make_connection = safe_make_connection
