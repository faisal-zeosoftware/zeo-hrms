"""v1.106.12 fix (QA 15 – security): addresses a company types in (webhooks, chat webhooks, SMS / WhatsApp gateways, calendar
imports, API connectors) are checked before ZEO calls them.

Before, any http(s) address was called – also 127.0.0.1, the server's own network and 169.254.169.254 (the cloud metadata
service, which hands out the server's keys). On ZEO Cloud a company administrator could make the server call its own internal
services and read the first part of the answer in the delivery log (server-side request forgery).

* Never allowed: link-local addresses (169.254.x.x, fe80::, the cloud metadata service), 0.0.0.0 and multicast, user names or
  passwords in the address.
* The server itself and the private network (127.x, 10.x, 172.16–31.x, 192.168.x, fc00::/7): allowed on a company's own server
  (an Odoo or a gateway in the office network is normal), refused on ZEO Cloud. ZEO_ALLOW_PRIVATE_URLS=true / false in .env
  decides it explicitly.
* The address is checked again right before each call (a name that pointed outside when it was saved can point inside later)
  and redirects are not followed.

v1.106.14 merge: QA 7/16 (APIs and integrations) made the same check in this module – one rule now. check_url(url) is the
check in plain, translated words; why(ex) the reason of a failed call ("the connection was refused …" – was the urllib3 text);
answer_text(r) the other system's answer in a line (not a Python dict or an HTML page). ZEO_ALLOW_PRIVATE_URL (QA 7) is read as
ZEO_ALLOW_PRIVATE_URLS.
"""
import ipaddress
import re
import socket
from urllib.parse import urlparse

from django.conf import settings


def private_allowed():
    v = getattr(settings, 'ZEO_ALLOW_PRIVATE_URLS', None)
    if v is None or v == '':
        import os
        v = os.environ.get('ZEO_ALLOW_PRIVATE_URL', '')   # QA 7/16's name
    if v is None or v == '':
        return not getattr(settings, 'ZEO_CLOUD', False)
    return str(v).strip().lower() in ('1', 'true', 'yes', 'on')


def loopback_allowed():
    """v1.106.16: the server itself only when ZEO_ALLOW_PRIVATE_URLS is set to true (not when it is left empty)"""
    v = getattr(settings, 'ZEO_ALLOW_PRIVATE_URLS', None)
    if v is None or v == '':
        import os
        v = os.environ.get('ZEO_ALLOW_PRIVATE_URL', '')
    return str(v or '').strip().lower() in ('1', 'true', 'yes', 'on')


def url_problem(url, what='The address'):
    """'' when ZEO may call the address, else the reason (a sentence for the person who typed it)"""
    try:
        u = urlparse((url or '').strip())
    except ValueError:
        return f'{what} is not a valid web address.'
    if u.scheme not in ('https', 'http') or not u.hostname:
        return f'{what} must start with https:// (or http://).'
    if u.username or u.password:
        return f'{what} must not hold a user name or password.'
    try:
        port = u.port or (443 if u.scheme == 'https' else 80)
    except ValueError:
        return f'{what} has a port that is not valid.'
    try:
        infos = socket.getaddrinfo(u.hostname, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return ''   # not found now: the call itself fails and says so (a name can be added to DNS later)
    allow = private_allowed()
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if getattr(ip, 'ipv4_mapped', None):
            ip = ip.ipv4_mapped
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified or (ip.version == 4 and str(ip).startswith('0.')):
            return f'{what} points to an address ZEO never calls ({ip}).'
        if ip.is_loopback and not loopback_allowed():
            # v1.106.16 (security test on 1.106.15): "allowed on a company's own server" let a company administrator point a
            # webhook or a Developer script at the server ITSELF (127.0.0.1, or a name that resolves to it) – on a server that
            # holds several client companies, one client then called the server's own services. The office network stays
            # allowed on an own server; the server itself only when the server administrator sets ZEO_ALLOW_PRIVATE_URLS=true.
            return f'{what} points to this server itself ({ip}), which is not allowed here.'
        if (ip.is_private or ip.is_loopback or ip.is_reserved) and not allow:
            return f'{what} points to this server or a private network ({ip}), which is not allowed here.'
    return ''


class Refused(ValueError):   # v1.106.14 a ValueError too (zeo.netsafe.UnsafeURL is this class)
    pass


def check(url, what='The address'):
    p = url_problem(url, what)
    if p:
        raise Refused(p)
    return url

def _tr(s, *a):
    try:
        from Translations.i18n import tr
        return tr(s, *a)
    except Exception:   # noqa: BLE001
        return s.format(*a) if a else s


def check_url(url, resolve=True):   # noqa: ARG001 – QA 7/16's name: the same check, the message translated
    """'' when ZEO may call the address, else the message to show (translated)"""
    return url_problem(url, _tr('The address'))


def why(ex, seconds=None):
    """a requests / socket exception in plain words"""
    try:   # v1.106.17 the limit the call really had (a screen caps it at what is left of its 15 s budget)
        from zeo.callbudget import last_timeout
        if last_timeout():
            seconds = int(round(last_timeout())) or 1
    except Exception:   # noqa: BLE001
        pass
    import requests
    name = type(ex).__name__
    text = str(ex)
    if isinstance(ex, requests.exceptions.SSLError) or 'CERTIFICATE_VERIFY_FAILED' in text or 'SSLError' in text:
        return _tr('its security certificate is not valid (https) – check the address or renew the certificate there')
    if isinstance(ex, (requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, requests.exceptions.Timeout, socket.timeout)) \
            or 'timed out' in text.lower():
        return _tr('no answer within {0} seconds – it may be busy or down', seconds) if seconds else _tr('no answer in time – it may be busy or down')
    if 'Name or service not known' in text or 'getaddrinfo failed' in text or 'NameResolutionError' in text or 'nodename nor servname' in text \
            or 'Temporary failure in name resolution' in text:
        # v1.107.2 (QA 17, O-01): on a server without internet every outside name fails like this – say so, not only "spelling"
        return _tr('the address cannot be found – check the spelling of the address and that this server can reach the internet (DNS)')
    if 'Network is unreachable' in text or 'Errno 101' in text or 'No route to host' in text or 'Errno 113' in text:
        return _tr('this server has no connection to the internet (network unreachable) – ask your IT team, or use this function offline')
    if 'Connection refused' in text or 'Errno 111' in text or 'ConnectionRefused' in text:
        return _tr('the connection was refused – the system is down, or the address or port is wrong')
    if isinstance(ex, requests.exceptions.TooManyRedirects):
        return _tr('the address sends ZEO from page to page (too many redirects) – check the address')
    if isinstance(ex, (requests.exceptions.ConnectionError, ConnectionError)) or 'Connection reset' in text or 'RemoteDisconnected' in text:
        return _tr('the connection was lost – the system or the network is down')
    if isinstance(ex, (requests.exceptions.InvalidURL, requests.exceptions.MissingSchema, requests.exceptions.InvalidSchema)):
        return _tr('the address is not valid')
    return _tr('the call failed ({0})', name)


def answer_text(r, limit=300):
    """the other system's answer (a requests Response) in one line"""
    try:
        d = r.json()
    except ValueError:
        d = None
    if isinstance(d, dict):
        e = d.get('error')
        if isinstance(e, dict):
            e = e.get('message') or e.get('code')
        errs = d.get('errors')
        if isinstance(errs, list) and errs:
            parts = [str(x.get('message') or x.get('detail') or x) if isinstance(x, dict) else str(x) for x in errs[:8]]
            msg = '; '.join(parts)
            head = d.get('message') or d.get('detail') or (e if isinstance(e, str) else '')
            return (f'{head}: {msg}' if head else msg)[:limit]
        m = d.get('message') or e or d.get('detail') or d.get('error_description')
        if m:
            return str(m)[:limit]
        import json   # v1.106.16 (QA 7/16 again) the answer as JSON – it was a Python dict ("{'ok': False, …}")
        return json.dumps(d, ensure_ascii=False, default=str)[:limit]
    if isinstance(d, list):
        return '; '.join(str(x) for x in d[:8])[:limit]
    text = r.text or ''
    if '<html' in text.lower() or '<!doctype' in text.lower():
        t = re.search(r'<title[^>]*>(.*?)</title>', text, re.I | re.S)
        h = re.search(r'<h1[^>]*>(.*?)</h1>', text, re.I | re.S)
        words = re.sub(r'<[^>]+>', ' ', (t or h).group(1)).strip() if (t or h) else ''
        words = re.sub(r'\s+', ' ', words) or re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', text)).strip()[:80]
        return _tr('a web page instead of data: {0}', words)[:limit] if words else _tr('a web page instead of data')
    return re.sub(r'\s+', ' ', text).strip()[:limit]
