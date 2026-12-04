"""v1.52.0 – API keys of the company for integrations (Power BI, a website, another system).

Header:  Authorization: Api-Key zeo_<prefix>_<secret>     (or X-API-Key: zeo_…), and ?schema=<company> as for every API call.
The key acts as the user it was made for – that user's rights and branches apply – read only (GET) or read / write.
Only the hash of the key is stored; the key is shown once when it is made. Optional: allowed IP addresses, expiry date.
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import hashlib
import secrets

from django.db import connection
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication

SAFE = ('GET', 'HEAD', 'OPTIONS')


# v1.106.13 (QA 7/16 – APIs): a key that acts as an administrator listed every API key and could make new keys and webhooks – the
# keys, webhooks, integrations and messaging settings are kept for people signed in to ZEO
KEY_FREE_PATHS = ('/zeo-admin/api/api-keys/', '/zeo-admin/api/webhooks/', '/zeo-connect/api/', '/chatter/api/messaging/',
                  '/chatter/api/chat-webhooks/', '/accounting/api/settings/', '/accounting/api/branch-connections/')


def parse_ips(value):
    """v1.106.13 (allowed addresses of a key, list or text): (['94.200.1.5', '10.0.0.0/24'], ['not-an-ip']) – before, any text was kept
    and the key then worked from nowhere ("not-an-ip", "300.1.1.1"), and a network such as 10.0.0.0/24 never matched"""
    import ipaddress
    import re
    items = value if isinstance(value, list) else re.split(r'[\s,;]+', str(value or ''))
    good, bad = [], []
    for x in items:
        x = str(x or '').strip()
        if not x:
            continue
        try:
            n = ipaddress.ip_network(x, strict=False)
            good.append(str(n.network_address) if n.num_addresses == 1 else str(n))
        except ValueError:
            bad.append(x)
    return good, bad


def ip_allowed(ip, allowed):
    import ipaddress
    try:
        a = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return False
    if getattr(a, 'ipv4_mapped', None):
        a = a.ipv4_mapped
    for x in allowed or []:
        try:
            if a in ipaddress.ip_network(str(x).strip(), strict=False):
                return True
        except ValueError:
            continue
    return False


def make_key():
    prefix = secrets.token_hex(4)
    return prefix, f'zeo_{prefix}_{secrets.token_urlsafe(32)}'


def hash_key(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def client_ip(request):
    """v1.61.0: the address the proxy saw (last X-Forwarded-For entry), not the first one the caller can type."""
    from ZeoCloud.netguard import client_ip as _ip
    return _ip(request)


class ApiKeyAuthentication(BaseAuthentication):
    keyword = 'Api-Key'

    def _raw(self, request):
        h = request.META.get('HTTP_AUTHORIZATION', '')
        if h.startswith(self.keyword + ' '):
            return h[len(self.keyword) + 1:].strip()
        return request.META.get('HTTP_X_API_KEY', '').strip() or None

    def authenticate(self, request):
        raw = self._raw(request)
        if not raw:
            return None
        if getattr(connection, 'schema_name', 'public') in ('', 'public'):
            raise exceptions.AuthenticationFailed('Give the company: ?schema=<company>.')
        from .models import ApiKey
        k = ApiKey.objects.select_related('user').filter(key_hash=hash_key(raw), active=True).first()
        if k is None:
            raise exceptions.AuthenticationFailed('API key not valid.')
        if k.expires_at and k.expires_at < _zt_today():
            raise exceptions.AuthenticationFailed('API key expired.')
        if k.v1_only and not request.path.startswith('/api/v1/'):   # v1.61.0
            raise exceptions.AuthenticationFailed('This API key is for /api/v1/ only.')
        ip = client_ip(request)
        if k.allowed_ips and not ip_allowed(ip, k.allowed_ips):   # v1.106.13: networks (10.0.0.0/24) too, not only exact addresses
            raise exceptions.AuthenticationFailed(f'API key not allowed from {ip}.')
        if any(request.path.startswith(p) for p in KEY_FREE_PATHS):   # v1.106.13 (QA 7/16)
            raise exceptions.PermissionDenied('API keys, webhooks and integration settings are changed after signing in to ZEO, not with an API key.')
        if k.read_only and request.method not in SAFE:
            raise exceptions.PermissionDenied('This API key is read only.')
        if not k.user.is_active:
            raise exceptions.AuthenticationFailed('The user of this API key is not active.')
        from django.db.models import F
        ApiKey.objects.filter(pk=k.pk).update(last_used=timezone.now(), last_ip=ip[:60], uses=F('uses') + 1)   # v1.106.13 no lost counts
        request._zeo_api_key = k.pk
        return (k.user, {'api_key': k.pk})

    def authenticate_header(self, request):
        return self.keyword
