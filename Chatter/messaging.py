"""v1.51.0 – WhatsApp / SMS through the company's own gateway (optional, off by default) and the company's own Firebase
project for push notifications.

Nothing is sent until an administrator switches it on in Settings → WhatsApp / SMS and enters the account of the
company's provider: Twilio, the WhatsApp Business Cloud API (Meta), or any HTTP gateway. Tokens and keys are kept
encrypted (Fernet, key derived from SECRET_KEY or ZEO_MESSAGING_KEY). Every message is logged (MessageLog).

send_event(user_id, kind, title, body, schema) is called by the mobile push signals (approval waiting, decision,
payslip ready) and by the HR helpdesk; it never raises and sends after the transaction commits, in a thread.
"""
import base64
import hashlib
import json
import logging
import re
import threading

from datetime import timedelta

import requests
from django.conf import settings as dj
from django.db import connection, transaction
from django.utils import timezone

log = logging.getLogger(__name__)
EVENTS = (('approval', 'Approvals waiting for me'), ('decision', 'Decisions on my requests'), ('payslip', 'Payslip ready'),
          ('helpdesk', 'Answers from the HR helpdesk'), ('notification', 'Every other notification'))
TIMEOUT = 20
EVENT_APP = {'payslip': 'payroll', 'helpdesk': 'hrms'}   # v1.67.19 (apps): listed only with that app


def events_on():
    try:
        from ZeoApps.services import active_keys
        act = active_keys()
    except Exception:   # noqa: BLE001
        return list(EVENTS)
    return [(k, v) for k, v in EVENTS if EVENT_APP.get(k) in (None, *act)]


# ------------------------------------------------------------------ secrets
def _fernet():
    from cryptography.fernet import Fernet
    seed = getattr(dj, 'ZEO_MESSAGING_KEY', '') or dj.SECRET_KEY
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('zeo-messaging:' + seed).encode()).digest()))


def put_secret(value):
    return _fernet().encrypt(value.encode()).decode() if value else ''


def get_secret(token):
    if not token:
        return ''
    try:
        return _fernet().decrypt(token.encode()).decode()
    except Exception:
        return ''


# ------------------------------------------------------------------ settings
def settings():
    from .models import MessagingSettings
    return MessagingSettings.objects.order_by('id').first() or MessagingSettings.objects.create(events=['approval', 'decision', 'payslip', 'helpdesk'])


def settings_json(s):
    return {'enabled': s.enabled, 'provider': s.provider, 'channel': s.channel, 'account_id': s.account_id, 'sender': s.sender,
            'has_secret': bool(s.secret), 'secret_last4': s.secret_last4, 'url': s.url, 'template': s.template, 'template_lang': s.template_lang,
            'country_code': s.country_code, 'events': s.events or [], 'last_test_at': s.last_test_at, 'last_test_result': s.last_test_result,
            'providers': [{'value': k, 'label': v} for k, v in s.PROVIDERS], 'all_events': [{'value': k, 'label': v} for k, v in events_on()]}


def problems(s):
    if not s.enabled:
        return ''
    if s.provider == 'twilio' and not (s.account_id and s.sender and s.secret):
        return 'Twilio needs the account SID, the auth token and the sender number.'
    if s.provider == 'whatsapp_cloud' and not (s.account_id and s.secret):
        return 'The WhatsApp Cloud API needs the phone number ID and the access token.'
    if s.provider == 'http' and not re.match(r'^https?://', s.url or ''):
        return 'Give the gateway URL (https://…).'
    if s.provider == 'http':   # v1.106.13 (QA 7/16) not the server's metadata address (nor, on ZEO Cloud, its own network)
        from zeo.outbound import check_url
        return check_url(s.url)
    return ''


def normalise(number, cc='971'):
    """+9715xxxxxxxx from '050 123 4567', '00971…', '+971…'."""
    n = re.sub(r'[^\d+]', '', str(number or ''))
    if not n:
        return ''
    if n.startswith('00'):
        n = '+' + n[2:]
    if n.startswith('+'):
        return n if len(n) >= 9 else ''
    if n.startswith('0'):
        n = n[1:]
    return f'+{cc}{n}' if cc and len(n) >= 7 else ''


def employee_phone(emp, cc):
    return normalise(getattr(emp, 'emp_mobile_number_1', '') or getattr(emp, 'emp_mobile_number_2', ''), cc)


# ------------------------------------------------------------------ providers
BACKOFF = [60, 300, 1800, 7200, 21600]   # v1.106.13 (QA 7/16) seconds before the next try of a failed message
QUEUED_STALE = 2                         # minutes after which a message still "queued" counts as interrupted


def deliver(s, to, text):
    """(ok, result text)."""
    ok, res, _again = deliver_once(s, to, text)
    return ok, res


def deliver_once(s, to, text):
    """v1.106.13 (ok, result text, try again?) – the gateway could not be reached, was busy (429) or failed (5xx): try again;
    it refused the message (4xx: wrong number, token, template): do not."""
    from zeo.outbound import answer_text, check_url, why
    if s.provider == 'http':
        bad = check_url(s.url)
        if bad:
            return False, bad[:255], False
    try:
        ok, res = _deliver(s, to, text)
    except requests.RequestException as e:
        return False, f'not sent: {why(e, TIMEOUT)}'[:255], True
    if ok:
        return True, res, False
    code = int(res.split(' ', 1)[0]) if res[:3].isdigit() else 0
    return False, res, code in (0, 408, 425, 429) or code >= 500


def _deliver(s, to, text):
    from zeo.outbound import answer_text
    secret = get_secret(s.secret)
    if s.provider == 'twilio':
        frm, dst = s.sender, to
        if s.channel == 'whatsapp':
            frm, dst = ('whatsapp:' + frm if not frm.startswith('whatsapp:') else frm), 'whatsapp:' + to
        r = requests.post(f'https://api.twilio.com/2010-04-01/Accounts/{s.account_id}/Messages.json', data={'From': frm, 'To': dst, 'Body': text},
                          auth=(s.account_id, secret), timeout=TIMEOUT)
        ok = r.status_code in (200, 201)
        return ok, ('sent ' + (r.json().get('sid', '') if ok else '')) if ok else f'{r.status_code} {answer_text(r, 150)}'
    if s.provider == 'whatsapp_cloud':
        body = {'messaging_product': 'whatsapp', 'to': to.lstrip('+')}
        if s.template:
            body.update(type='template', template={'name': s.template, 'language': {'code': s.template_lang or 'en'},
                                                   'components': [{'type': 'body', 'parameters': [{'type': 'text', 'text': text[:1000]}]}]})
        else:
            body.update(type='text', text={'body': text[:4000]})
        r = requests.post(f'https://graph.facebook.com/v20.0/{s.account_id}/messages', json=body, headers={'Authorization': f'Bearer {secret}'}, timeout=TIMEOUT)
        ok = r.status_code in (200, 201)
        return ok, 'sent' if ok else f'{r.status_code} {answer_text(r, 150)}'
    # any HTTP gateway: POST JSON {to, text, channel, sender}
    headers = {'Content-Type': 'application/json'}
    if secret:
        headers['Authorization'] = f'Bearer {secret}'
    from zeo.outbound import url_problem   # v1.106.12 fix (QA 15)
    if url_problem(s.url, 'The gateway address'):
        return False, url_problem(s.url, 'The gateway address')
    r = requests.post(s.url, data=json.dumps({'to': to, 'text': text, 'channel': s.channel, 'sender': s.sender}), headers=headers, timeout=TIMEOUT, allow_redirects=False)
    ok = 200 <= r.status_code < 300
    return ok, f'sent ({r.status_code})' if ok else f'{r.status_code} {answer_text(r, 150)}'


def _run(schema, log_id):
    from django.db import close_old_connections
    close_old_connections()
    try:
        from django_tenants.utils import schema_context
        with schema_context(schema or 'public'):
            send_one(log_id)
    except Exception:
        log.exception('message deliver')
    finally:
        close_old_connections()


def send_one(log_id):
    """sends one logged message (in the current company) – the first try or a later one"""
    from .models import MessageLog
    m = MessageLog.objects.filter(pk=log_id).first()
    if m is None or m.status == 'sent':
        return m
    s = settings()
    try:
        ok, res, again = deliver_once(s, m.to, m.text)
    except Exception as e:   # noqa: BLE001
        ok, res, again = False, str(e)[:200], False
    m.tries = (m.tries or 0) + 1
    m.status, m.result = ('sent' if ok else 'failed'), res[:255]
    # v1.106.13 (QA 7/16) the next try of a gateway that was down or busy (the job "chatter-messages", every 5 minutes)
    m.next_try = (timezone.now() + timedelta(seconds=BACKOFF[m.tries - 1])) if (not ok and again and m.tries <= len(BACKOFF)) else None
    if m.next_try:
        m.result = (res[:200] + f' – tried again at {timezone.localtime(m.next_try):%H:%M}')[:255]
    m.save(update_fields=['status', 'result', 'tries', 'next_try'])
    return m


def retry_due():
    """v1.106.13 (QA 7/16): every 5 minutes – the failed messages whose time came, and those still "queued" after 2 minutes (the
    thread that sends right after the save did not run: the server was restarted). Returns how many were sent again."""
    from django.db.models import Q
    from .models import MessageLog
    s = settings()
    if not s.enabled:
        return 0
    now = timezone.now()
    due = Q(status='failed', next_try__isnull=False, next_try__lte=now) | Q(status='queued', at__lte=now - timedelta(minutes=QUEUED_STALE))
    n = 0
    for pk in MessageLog.objects.filter(due).exclude(to='').order_by('id').values_list('pk', flat=True)[:200]:
        try:
            send_one(pk)
        except Exception:   # noqa: BLE001
            log.exception('message retry')
        n += 1
    return n


def queue(to, text, kind='', user_id=None, employee_id=None, inline=False):
    from .models import MessageLog
    s = settings()
    m = MessageLog.objects.create(user_id=user_id, employee_id=employee_id, to=to, channel=s.channel, kind=kind[:20], text=text[:2000])
    schema = getattr(connection, 'schema_name', '') or ''
    if inline or getattr(dj, 'ZEO_MESSAGING_INLINE', False):
        _run(schema, m.pk)
        m.refresh_from_db()
        return m
    transaction.on_commit(lambda: threading.Thread(target=_run, args=(schema, m.pk), daemon=True).start())
    return m


def send_event(user_id, kind, title, body='', schema=''):
    """An event for a user – sent by WhatsApp / SMS when the company switched it on for this kind. Never raises."""
    cur = getattr(connection, 'schema_name', '') or ''
    if schema and schema != cur and schema != 'public':
        try:
            from django_tenants.utils import schema_context
            with schema_context(schema):
                return _send_event(user_id, kind, title, body)
        except Exception:
            log.exception('messaging event')
            return None
    if cur in ('', 'public'):
        return None
    return _send_event(user_id, kind, title, body)


def _send_event(user_id, kind, title, body=''):
    try:
        s = settings()
        if not s.enabled or problems(s) or kind not in (s.events or []):
            return None
        E = __import__('django.apps', fromlist=['apps']).apps.get_model('EmpManagement', 'emp_master')
        emp = E.objects.filter(users_id=user_id).first()
        if emp is None:
            return None
        to = employee_phone(emp, s.country_code)
        if not to:
            from .models import MessageLog
            MessageLog.objects.create(user_id=user_id, employee_id=emp.pk, to='', channel=s.channel, kind=kind[:20], text=f'{title} {body}'.strip()[:2000],
                                      status='skipped', result='no mobile number')
            return None
        company = ''
        try:
            company = getattr(connection.tenant, 'name', '') or ''
            if not company:   # v1.106.17: a request picks the company by schema – its tenant has no name
                from SelfService.letters import company_name as _cn
                company = _cn()
        except Exception:
            pass
        text = f'{company + ": " if company else ""}{title}' + (f'\n{body}' if body else '')
        return queue(to, text, kind, user_id, emp.pk)
    except Exception:
        log.exception('messaging event')
        return None


# ------------------------------------------------------------------ push settings of the company
def push_settings():
    from .models import PushSettings
    return PushSettings.objects.order_by('id').first()


def push_credentials():
    """The company's Firebase service account (dict) or None."""
    try:
        p = push_settings()
        if p is None or not p.enabled or not p.key:
            return None
        c = json.loads(get_secret(p.key) or '{}')
        return c if c.get('private_key') and c.get('client_email') and c.get('project_id') else None
    except Exception:
        return None


def push_allowed(kind):
    p = push_settings()
    if p is None:
        return True
    if not p.enabled:
        return False
    return not p.events or kind in p.events or kind not in dict(EVENTS)
