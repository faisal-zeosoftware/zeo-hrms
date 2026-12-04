"""v1.22.3 – one gate for every e-mail ZEO sends: a neutralized company (a duplicate made for testing) sends none.

settings.EMAIL_BACKEND = 'zeo.mailguard.GuardedBackend' and the real backend in settings.ZEO_REAL_EMAIL_BACKEND.
Every way ZEO sends mail – Django's send_mail, EmailMessage, get_connection(host=…) with the company's own SMTP
settings – goes through EMAIL_BACKEND, so the check here covers all of them.
"""
import contextlib
import os
import logging
import threading
import time

from django.conf import settings
from django.core.mail import get_connection
from django.core.mail.backends.base import BaseEmailBackend
from django.db import connection

log = logging.getLogger(__name__)
_cache = {}   # schema → (until, neutralized)


def is_neutralized(schema=None):
    schema = schema or getattr(connection, 'schema_name', 'public')
    if not schema or schema == 'public':
        return False
    hit = _cache.get(schema)
    if hit and hit[0] > time.time():
        return hit[1]
    value = False
    try:
        from ZeoApps.models import CompanyOption
        o = CompanyOption.objects.filter(key='neutralized').first()
        value = bool(o and (o.value or {}).get('on'))
    except Exception:
        value = False
    _cache[schema] = (time.time() + 60, value)
    return value


_off_cache = {}   # v1.79.5 schema → (until, e-mail switched off)


def is_mail_off(schema=None):
    """v1.79.5: Settings › E-mail configuration › "Send e-mails from this company" (CompanyOption 'company_email').
    A new company starts with it off; a company without the option (made before 1.79.5) keeps sending as before."""
    schema = schema or getattr(connection, 'schema_name', 'public')
    if not schema or schema == 'public':
        return False
    hit = _off_cache.get(schema)
    if hit and hit[0] > time.time():
        return hit[1]
    value = False
    try:
        from ZeoApps.models import CompanyOption
        o = CompanyOption.objects.filter(key='company_email').first()
        value = bool(o is not None and not (o.value or {}).get('on'))
    except Exception:
        value = False
    _off_cache[schema] = (time.time() + 30, value)
    return value


_local = threading.local()   # v1.62.0 workbook: no e-mail from this thread (the trial load of a data workbook)


@contextlib.contextmanager
def essential():
    """v1.79.5: sign-in, password, invitation and security e-mails go even when the company's e-mails are switched off"""
    old = getattr(_local, 'essential', False)
    _local.essential = True
    try:
        yield
    finally:
        _local.essential = old


def is_essential():
    return bool(getattr(_local, 'essential', False))


def essential_mail(fn):
    """decorator: the e-mails sent by fn are essential (sign-in, password, invitation, security)"""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        with essential():
            return fn(*a, **k)
    return run


@contextlib.contextmanager
def suppressed():
    old = getattr(_local, 'off', False)
    _local.off = True
    try:
        yield
    finally:
        _local.off = old


def is_suppressed():
    return bool(getattr(_local, 'off', False))


def forget(schema=None):
    if schema:
        _cache.pop(schema, None)
        _off_cache.pop(schema, None)
    else:
        _cache.clear()
        _off_cache.clear()


class GuardedBackend(BaseEmailBackend):
    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently)
        real = getattr(settings, 'ZEO_REAL_EMAIL_BACKEND', None) or 'django.core.mail.backends.smtp.EmailBackend'
        # v1.62.1 (user report 2 Nov: "Send message – nothing received"): a server without ZEO_EMAIL_USER falls back to the
        # console backend, which also swallowed the mail of a company that has its own SMTP in Settings › E-mail
        # configuration (get_connection(host=…)) – printed in the server log, reported as sent, never delivered.
        # The company's own server is now always used through SMTP; an explicit ZEO_EMAIL_BACKEND is still obeyed.
        if kwargs.get('host') and real.endswith('console.EmailBackend') and not os.environ.get('ZEO_EMAIL_BACKEND'):
            real = 'django.core.mail.backends.smtp.EmailBackend'
        self.real = get_connection(backend=real, fail_silently=fail_silently, **kwargs)

    def open(self):
        if is_suppressed() or is_neutralized():   # v1.62.0 workbook
            return False
        return self.real.open()

    def close(self):
        try:
            return self.real.close()
        except Exception:
            if not self.fail_silently:
                raise

    def send_messages(self, email_messages):
        msgs = list(email_messages or [])
        if msgs and is_suppressed():   # v1.62.0 workbook: a trial load sends nothing
            return len(msgs)
        if msgs and is_neutralized():
            log.info('neutralized company %s: %d e-mail(s) not sent', getattr(connection, 'schema_name', '?'), len(msgs))
            return len(msgs)
        if msgs and not is_essential() and is_mail_off():   # v1.79.5 the company's e-mails are switched off
            log.info('company %s has e-mails switched off: %d e-mail(s) not sent', getattr(connection, 'schema_name', '?'), len(msgs))
            return len(msgs)
        try:
            n = self.real.send_messages(msgs)
        except Exception as e:
            record_failure(msgs, e)
            raise
        if msgs and n == 0 and self.fail_silently:   # the backend swallowed the error (fail_silently=True)
            record_failure(msgs, 'the mail server did not accept the e-mail')
        return n


FAIL_KEY = 'mail_failures'   # v1.106.13 (QA 8/16 "failed sends are handled")


def record_failure(msgs, err):
    """v1.106.13 (QA 8/16): a refused e-mail was only written to the server log – the company never knew. The last 50 failures are
    kept (CompanyOption 'mail_failures', shown in Settings › E-mail configuration) and the administrators get one bell notice an hour
    while e-mails keep failing. Never raises: the caller still gets the original error (or the silent 0)."""
    schema = getattr(connection, 'schema_name', 'public')
    if not schema or schema == 'public':
        return
    try:
        from django.db import transaction
        from django.utils import timezone
        from datetime import datetime as _dt
        from ZeoApps.models import CompanyOption
        now = timezone.now()
        with transaction.atomic():
            o, _ = CompanyOption.objects.select_for_update().get_or_create(key=FAIL_KEY, defaults={'value': {}})
            v = dict(o.value or {})
            items = list(v.get('items') or [])
            for m in msgs[:20]:
                items.append({'at': now.isoformat(timespec='seconds'), 'subject': str(getattr(m, 'subject', '') or '')[:200],
                              'to': [str(x) for x in (getattr(m, 'to', None) or [])][:10], 'error': str(err)[:300]})
            v['items'] = items[-50:]
            v['count'] = int(v.get('count') or 0) + len(msgs)
            v['last'] = now.isoformat(timespec='seconds')
            last_note = v.get('notified')
            notify = not last_note or (now - _dt.fromisoformat(last_note)).total_seconds() >= 3600
            if notify:
                v['notified'] = now.isoformat(timespec='seconds')
            o.value = v
            o.save(update_fields=['value'])
            if notify:
                from ZeoFlow.approvals import _fallback_users
                from ZeoFlow.models import FlowNotification
                for u in _fallback_users():
                    FlowNotification.objects.create(recipient=u, title='E-mails are not being sent',
                                                    message=f'The mail server refused an e-mail ("{str(getattr(msgs[0], "subject", "") or "")[:80]}"): {str(err)[:200]}. '
                                                            'Check Settings › E-mail configuration – the failed e-mails are listed there.')
    except Exception:
        log.exception('could not record a failed e-mail of %s', schema)
