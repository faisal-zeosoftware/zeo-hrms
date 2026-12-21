"""v1.107.2 (QA 17, L-06) – Adept remote support on a client's own server, only with the client's consent, and logged.

Before 1.107.2 there was no way for Adept to work on an Enterprise server that the client controlled: either Adept had no access,
or someone created a login for Adept by hand – with no end date and nothing written down.

    the client's server administrator     grant  (Settings → Licence → Adept support, or manage.py zeo_support_access grant)
                                          → a one-time password for the sign-in "adept-support", valid for 1–72 hours
    Adept                                 signs in with it; every sign-in is written down (time, address)
    at the end time, or when ended        the sign-in is switched off and its password removed (the job runs every 15 minutes,
                                          and a sign-in after the end time is refused at once)

The sign-in does not count against the user limit of the licence. Nothing is sent to Adept by ZEO: the administrator passes the
password to Adept the way they choose (phone, e-mail).
"""
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

log = logging.getLogger(__name__)
USERNAME = 'adept-support'
MAX_HOURS = 72


class SupportAccessError(Exception):
    pass


def email():
    return str(getattr(settings, 'ZEO_ADEPT_SUPPORT_EMAIL', '') or 'adept-support@invalid.local')


def support_user():
    from UserManagement.models import CustomUser
    return CustomUser.objects.filter(username=USERNAME).first()


def is_support(user):
    return bool(user is not None and getattr(user, 'username', '') == USERNAME)


def _name(u):
    return ((u.get_full_name() if hasattr(u, 'get_full_name') else '') or getattr(u, 'username', '') or 'command line')[:150] if u else 'command line'


def _add(acc, what, ip=''):
    row = {'at': timezone.now().isoformat(timespec='seconds'), 'what': what[:300]}
    if ip:
        row['ip'] = ip
    acc.log = list(acc.log or []) + [row]
    acc.save(update_fields=['log'])
    log.warning('Adept support access %s: %s %s', acc.pk, what, ip)


def current():
    from .models import SupportAccess
    return SupportAccess.objects.filter(state='open').order_by('-id').first()


def grant(by, hours, reason):
    """open access for `hours`; returns (SupportAccess, one-time password)"""
    from UserManagement.models import CustomUser
    from .models import SupportAccess
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        raise SupportAccessError('Give the number of hours (1–72).')
    reason = str(reason or '').strip()
    if not 1 <= hours <= MAX_HOURS:
        raise SupportAccessError('Give the number of hours (1–72).')
    if len(reason) < 5:
        raise SupportAccessError('Write why Adept needs access (the ticket number or the problem).')
    pw = secrets.token_urlsafe(18)
    with transaction.atomic():
        for old in SupportAccess.objects.select_for_update().filter(state='open'):
            old.state, old.ended_at, old.ended_by_name = 'ended', timezone.now(), _name(by)
            old.save(update_fields=['state', 'ended_at', 'ended_by_name'])
            _add(old, 'ended – replaced by a new grant')
        u = support_user()
        if u is None:
            u = CustomUser.objects.create_superuser(USERNAME, email(), pw)   # every company, as a system administrator
        u.set_password(pw)
        u.is_active = True
        u.save()
        acc = SupportAccess.objects.create(user=u, reason=reason[:300], granted_by=by if getattr(by, 'pk', None) else None,
                                           granted_by_name=_name(by), until=timezone.now() + timedelta(hours=hours))
        _add(acc, f'granted by {_name(by)} for {hours} hour(s): {reason[:200]}')
    return acc, pw


def _close(u):
    if u is None:
        return
    u.is_active = False
    u.set_unusable_password()
    u.save()


def end(by=None, state='ended', note=''):
    """end every open access now (state 'expired' when the time ran out)"""
    from .models import SupportAccess
    n = 0
    with transaction.atomic():
        for acc in SupportAccess.objects.select_for_update().filter(state='open'):
            acc.state, acc.ended_at, acc.ended_by_name = state, timezone.now(), (_name(by) if state == 'ended' else 'end time reached')
            acc.save(update_fields=['state', 'ended_at', 'ended_by_name'])
            _add(acc, note or (f'ended by {_name(by)}' if state == 'ended' else 'end time reached – sign-in switched off'))
            n += 1
        _close(support_user())
    return n


def expire_due():
    """the job: close access whose time ran out (and a support sign-in left on without an open grant)"""
    from .models import SupportAccess
    n = 0
    if SupportAccess.objects.filter(state='open', until__lte=timezone.now()).exists():
        n = end(state='expired')
    u = support_user()
    if u is not None and u.is_active and not SupportAccess.objects.filter(state='open', until__gt=timezone.now()).exists():
        _close(u)
    return n


def on_login(user, request=None):
    """called at each sign-in of the support account: refused after the end time, otherwise written down"""
    if not is_support(user):
        return
    from rest_framework.exceptions import ValidationError
    acc = current()
    if acc is None or acc.until <= timezone.now():
        expire_due()
        from Translations.i18n import tr
        raise ValidationError({'detail': tr('Adept support access to this server has ended. Ask the server administrator to grant it again.')})
    ip = ''
    try:
        from ZeoCloud.security import client_ip
        ip = client_ip(request) if request is not None else ''
    except Exception:   # noqa: BLE001
        pass
    _add(acc, 'signed in', ip)


def as_json(acc):
    return {'id': acc.id, 'reason': acc.reason, 'granted_by': acc.granted_by_name, 'granted_at': acc.granted_at.isoformat(),
            'until': acc.until.isoformat(), 'state': acc.state, 'ended_at': acc.ended_at.isoformat() if acc.ended_at else None,
            'ended_by': acc.ended_by_name, 'log': acc.log or []}
