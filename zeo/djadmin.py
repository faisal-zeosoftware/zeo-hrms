"""v1.107.2 (security test on 1.107.1) – the Django admin (/admin/) behind the same sign-in rules as ZEO.

Found: /admin/?schema=public signed a system administrator in with the password alone – no e-mail code on a new device, no
authenticator, wrong passwords not counted (7 wrong, then the right one, was let in), no sign-in row (so no "Sign out everywhere",
no idle sign-out, no sign-in alert) – and that browser session also read the whole ZEO API (DRF SessionAuthentication).

Now:
* /admin/ answers only from the addresses in ZEO_DJANGO_ADMIN_IPS (default: the server itself, 127.0.0.1 and ::1 – open it
  through an SSH tunnel); "any" opens it as before, "off" closes it. Others get 404 (nothing to probe).
* A wrong password on its sign-in counts like a wrong ZEO sign-in (the account locks after the company's number of tries, and the
  address limit of zeo.signin_guard counts it); a locked account cannot sign in there either.
* The API no longer accepts the Django session (settings: SessionAuthentication only with ZEO_API_SESSION_AUTH=true).
"""
import ipaddress
import os

from django.http import HttpResponse, HttpResponseNotFound


def _nets():
    raw = (os.environ.get('ZEO_DJANGO_ADMIN_IPS') or '127.0.0.1,::1').strip()
    if raw.lower() in ('any', '*', 'all'):
        return 'any'
    if raw.lower() in ('off', 'none', 'no', 'false'):
        return []
    out = []
    for part in raw.replace(';', ',').split(','):
        p = part.strip()
        if not p:
            continue
        try:
            out.append(ipaddress.ip_network(p, strict=False))
        except ValueError:
            continue
    return out


def _ip(request):
    try:
        from ZeoCloud.netguard import client_ip
        return client_ip(request) or request.META.get('REMOTE_ADDR', '')
    except Exception:   # noqa: BLE001
        return request.META.get('REMOTE_ADDR', '')


def ip_ok(request):
    nets = _nets()
    if nets == 'any':
        return True
    try:
        ip = ipaddress.ip_address(_ip(request))
    except ValueError:
        return False
    return any(ip in n for n in nets)


class DjangoAdminGuard:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith('/admin/'):
            return self.get_response(request)
        if not ip_ok(request):
            return HttpResponseNotFound('<h1>Not Found</h1>')
        login = request.path.startswith('/admin/login') and request.method == 'POST'
        user = None
        if login:
            from django.contrib.auth import get_user_model
            from django.db.models import Q
            from zeo.signin_guard import blocked
            name = (request.POST.get('username') or '').strip()
            user = get_user_model().objects.filter(Q(username__iexact=name) | Q(email__iexact=name)).first() if name else None
            if blocked(request) is not None:
                return HttpResponse('Too many wrong sign-ins from your network – try again later.', status=429, content_type='text/plain; charset=utf-8')
            if user is not None:
                from ZeoCloud import security as S
                if S.locked(user):
                    return HttpResponse('Too many wrong tries – this account is locked for a while.', status=403, content_type='text/plain; charset=utf-8')
        response = self.get_response(request)
        if login:
            ok = response.status_code in (301, 302) and getattr(request, 'user', None) is not None and request.user.is_authenticated
            from zeo.signin_guard import failed
            if not ok:
                failed(request)
                if user is not None:
                    try:
                        from ZeoCloud import security as S
                        S.fail(user)
                    except Exception:   # noqa: BLE001
                        pass
            elif user is not None:
                try:
                    from ZeoCloud import security as S
                    S.login_ok(user)
                    S.event('django_admin_signin', user=user, ip=_ip(request), detail='Signed in to the Django admin (/admin/).', notify=False)
                except Exception:   # noqa: BLE001
                    pass
        return response
