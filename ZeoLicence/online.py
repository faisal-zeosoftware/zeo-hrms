"""v1.107.2 (QA 17, L-04 / L-05) – online activation, renewal and the new-version notice for Enterprise servers.

Before 1.107.2 a licence came only as a file (Settings → Licence → Upload), there was no online activation, and an on-premise
server never learned that a newer ZEO version was out.

  client (Enterprise)   Settings → Licence → Activate online, and once a day (ZeoLicence.tasks.online_check):
                        POST <ZEO_LICENCE_SERVER_URL>/licence/api/remote/activate/ {installation_id, machine, version}
  Adept's server        answers the newest licence Adept issued for THAT installation AND server (machine code) – a file that only
                        works on that server – and the newest ZEO version (ZEO_LATEST_VERSION, ZEO_LATEST_NOTES_URL in its .env).

The licence server is ZEO_LICENCE_SERVER_URL, else ZEO_SUPPORT_URL. A server without internet keeps working: the check fails with a
clear message, nothing else changes, and the licence file can still be uploaded (offline activation).
Only licences issued with the server code (1.107.2 or later) are given out online; the file is signed and tied to the server, so
it is useless anywhere else.
"""
import json
import logging
import os
import urllib.error
import urllib.request

from django.conf import settings
from django.utils import timezone

log = logging.getLogger(__name__)
TIMEOUT = 15


def server_url():
    return str(getattr(settings, 'ZEO_LICENCE_SERVER_URL', '') or getattr(settings, 'ZEO_SUPPORT_URL', '') or '').rstrip('/')


def this_version():
    try:
        with open(os.path.join(settings.BASE_DIR, 'VERSION'), encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return ''


def vkey(v):
    """'1.107.2' → (1, 107, 2); anything else sorts first"""
    out = []
    for part in str(v or '').strip().split('.'):
        digits = ''.join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def newer_version():
    """the newest version Adept announced when it is newer than this one, else ''"""
    from .models import Installation
    latest = Installation.current().latest_version
    return latest if latest and vkey(latest) > vkey(this_version()) else ''


# ------------------------------------------------------------------ Adept's server
def is_issuer():
    return bool(getattr(settings, 'ZEO_LICENCE_PRIVATE_KEY', ''))


def serve(data):
    """what Adept's server answers to an Enterprise server: its newest licence (for this installation and machine) and the newest
    version."""
    from zeo.tz import today
    from . import licence as L
    from .models import IssuedLicence
    inst, machine = L.split_server_code(data.get('installation_id'))
    machine = machine or str(data.get('machine') or '').strip().upper()
    out = {'latest_version': str(getattr(settings, 'ZEO_LATEST_VERSION', '') or ''),
           'latest_notes': str(getattr(settings, 'ZEO_LATEST_NOTES_URL', '') or ''), 'licence': ''}
    if not inst.startswith('ZEO-') or not machine:
        out['detail'] = 'Give the server code (ZEO-…/machine code) shown in Settings → Licence.'
        return out
    il = IssuedLicence.objects.filter(installation_id=inst, machine=machine, valid_until__gte=today()).order_by('-valid_until', '-id').first()
    if il is None:
        out['detail'] = ('Adept has not issued a licence for this server yet. Send the server code to Adept, or upload the licence file '
                         'Adept sent you.')
    else:
        out['licence'] = il.text
    return out


# ------------------------------------------------------------------ the client's server
class OnlineError(Exception):
    pass


def fetch():
    """ask Adept's server; OnlineError with a clear message when it cannot be reached"""
    from . import licence as L
    url = server_url()
    if not url:
        raise OnlineError('No licence server is set (ZEO_LICENCE_SERVER_URL in .env). Upload the licence file from Adept instead.')
    body = json.dumps({'installation_id': L.installation_id(), 'machine': L.machine_code(), 'version': this_version()}).encode()
    req = urllib.request.Request(url + '/licence/api/remote/activate/', data=body, method='POST', headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:   # noqa: S310 – the address is a server setting
            return json.loads(r.read().decode() or '{}')
    except urllib.error.HTTPError as e:
        raise OnlineError(f'Adept\'s licence server answered {e.code}. Try again later, or upload the licence file from Adept.') from e
    except Exception as e:   # noqa: BLE001 – no internet, DNS, firewall, timeout
        from zeo.outbound import why
        raise OnlineError(f'Adept\'s licence server cannot be reached from this server: {why(e, TIMEOUT)}. ZEO keeps working; '
                          f'upload the licence file from Adept instead (Settings → Licence).') from e


def check(user=None):
    """activate / renew online and note the newest version. {'ok', 'detail', 'licence_saved', 'latest_version', 'status'}"""
    from Translations.i18n import tr
    from . import licence as L
    from .models import Installation, LicenceFile
    from .signing import LicenceError
    inst = Installation.current()
    try:
        ans = fetch()
    except OnlineError as e:
        Installation.objects.filter(pk=inst.pk).update(online_checked_at=timezone.now(), online_error=str(e)[:300])
        return {'ok': False, 'detail': tr(str(e)), 'licence_saved': False}
    saved, detail = False, str(ans.get('detail') or '')
    text = str(ans.get('licence') or '')
    if text:
        try:
            p = L.check_text(text)
            cur = (L.current(fresh=True).get('licence') or {})
            if p.get('licence_id') != cur.get('licence_id') and str(p.get('valid_until')) >= str(cur.get('valid_until') or ''):
                LicenceFile.objects.create(text=text, licence_id=str(p.get('licence_id') or ''), client=str(p.get('client') or '')[:200],
                                           valid_until=L._parse_date(p.get('valid_until')), uploaded_by=user, machine=L.machine_code(), how='online')
                L.forget()
                saved = True
                detail = tr('Licence for {0} activated online – valid until {1}.', p.get('client'), p.get('valid_until'))
            else:
                detail = tr('The licence is up to date.')
        except LicenceError as e:
            detail = tr(str(e))
    Installation.objects.filter(pk=inst.pk).update(online_checked_at=timezone.now(), online_error='',
                                                   latest_version=str(ans.get('latest_version') or '')[:30],
                                                   latest_notes=str(ans.get('latest_notes') or '')[:300])
    st = L.current(fresh=True)
    return {'ok': True, 'detail': detail, 'licence_saved': saved, 'latest_version': newer_version(), 'status': st['status']}
