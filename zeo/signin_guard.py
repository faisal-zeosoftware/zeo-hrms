"""v1.107.2 (security test on 1.107.1) – wrong sign-ins per network address.

1.107.1 (QA 10/16) raised the sign-in limit per address from 20 to 120 a minute so that an office behind one address can sign in
together. The wrong passwords of one account still lock that account after 5 tries, but one address could now try a password on
120 different accounts a minute (password spraying) without any account being locked.

This counts only the WRONG sign-ins of an address (any account, known or not): after ZEO_SIGNIN_FAIL_LIMIT (default 30) in
ZEO_SIGNIN_FAIL_MINUTES (default 15) the address gets 429 on the password sign-in until the window is over. Right passwords are not
counted, so a whole office signing in at nine is never stopped. ZEO_THROTTLE=off switches it off with the other limits.
"""
import os

from django.core.cache import cache

PREFIX = 'zeo:signin-fail:'


def _on():
    return os.environ.get('ZEO_THROTTLE', 'on').strip().lower() not in ('off', '0', 'false')


def _limit():
    try:
        return max(5, int(os.environ.get('ZEO_SIGNIN_FAIL_LIMIT', '30')))
    except ValueError:
        return 30


def _minutes():
    try:
        return max(1, int(os.environ.get('ZEO_SIGNIN_FAIL_MINUTES', '15')))
    except ValueError:
        return 15


def _ip(request):
    try:
        from ZeoCloud.netguard import client_ip
        return client_ip(request) or request.META.get('REMOTE_ADDR', '')
    except Exception:   # noqa: BLE001
        return request.META.get('REMOTE_ADDR', '')


def blocked(request):
    """None, or the answer for an address with too many wrong sign-ins"""
    if not _on():
        return None
    ip = _ip(request)
    if not ip or (cache.get(PREFIX + ip) or 0) < _limit():
        return None
    from rest_framework.response import Response
    from Translations.i18n import tr
    m = _minutes()
    r = Response({'non_field_errors': [tr('Too many wrong sign-ins from your network – try again in {0} minutes.', m)],
                  'detail': tr('Too many wrong sign-ins from your network – try again in {0} minutes.', m)}, status=429)
    r['Retry-After'] = str(m * 60)
    return r


def failed(request):
    if not _on():
        return
    ip = _ip(request)
    if not ip:
        return
    k = PREFIX + ip
    try:
        if cache.add(k, 1, _minutes() * 60):
            return
        cache.incr(k)
    except Exception:   # noqa: BLE001 – a cache problem never stops a sign-in
        pass


def guarded(post):
    """wrap a sign-in view's post: refused while the address is blocked; a 400 / 401 answer (wrong e-mail or password) is counted"""
    from functools import wraps

    @wraps(post)
    def inner(self, request, *a, **kw):
        bad = blocked(request)
        if bad is not None:
            return bad
        try:
            resp = post(self, request, *a, **kw)
        except Exception as e:   # noqa: BLE001
            from rest_framework.exceptions import AuthenticationFailed, ValidationError
            if isinstance(e, (ValidationError, AuthenticationFailed)):
                failed(request)
            raise
        if getattr(resp, 'status_code', 200) in (400, 401):
            failed(request)
        return resp
    return inner
