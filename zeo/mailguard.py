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


def secure_flags(port, use_tls=None, use_ssl=None):
    """v1.107.10 (Bug07_12 #10) (use_tls, use_ssl) for one mail server: never both (Django refuses "mutually exclusive"); port 465 is
    SSL from the first byte, 587 / 25 / 2525 STARTTLS. An explicit choice that fits the port is kept."""
    try:
        port = int(port or 0)
    except (TypeError, ValueError):
        port = 0
    tls, ssl = bool(use_tls), bool(use_ssl)
    if port == 465:
        return False, True
    if ssl and tls:
        return True, False
    if ssl and port in (587, 25, 2525):
        return True, False
    return tls, ssl


def company_config():
    """v1.107.10 (Bug07_12 #8) the company's own mail server (Settings › E-mail configuration) when it is complete and active, else None"""
    schema = getattr(connection, 'schema_name', 'public')
    if not schema or schema == 'public':
        return None
    try:
        from EmpManagement.models import EmailConfiguration
        cfg = EmailConfiguration.objects.filter(is_active=True).exclude(email_host_user='').exclude(email_host_user=None).first()
    except Exception:   # noqa: BLE001 – a schema without the table
        return None
    if cfg is None or not cfg.email_host or not cfg.email_host_password:
        return None
    return cfg


_company_server = company_config   # v1.107.13 one helper (the setup guide asks for it by this name)


class GuardedBackend(BaseEmailBackend):
    """v1.107.10 (Bug07_12 #8–#10) two kinds of connection, each with only its own settings:
    company – get_connection(host=…) of a screen, or (when the company has its own active mail server) every e-mail of the company that
              is not a sign-in / password / invitation e-mail; host, port, user, password, TLS / SSL and the sender are the company's –
              nothing of the default server (its SSL / TLS flags, its From address) is taken over;
    default – the server of the .env (ZEO_EMAIL_*) for the platform's own e-mails and companies without their own server."""

    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently)
        real = getattr(settings, 'ZEO_REAL_EMAIL_BACKEND', None) or 'django.core.mail.backends.smtp.EmailBackend'
        self.sender = None
        smtp = 'django.core.mail.backends.smtp.EmailBackend'
        cfg = None
        forced = os.environ.get('ZEO_EMAIL_BACKEND', '')   # an explicit backend (tests: locmem) is obeyed as it is
        if not kwargs.get('host') and not is_essential() and not forced.endswith(('locmem.EmailBackend', 'console.EmailBackend', 'filebased.EmailBackend', 'dummy.EmailBackend')):
            cfg = company_config()
        elif not kwargs.get('host') and not forced and real.endswith('console.EmailBackend'):
            # v1.107.13 (1.107.12 manual QA kept): sign-in links, password links and invitations on a server without its own
            # mailbox (no ZEO_EMAIL_USER) were only printed in the server log – the company's working server sends them
            cfg = company_config()
        if cfg is not None:   # the company's own server, chosen here for e-mails sent without a connection
            kwargs.update(host=cfg.email_host, port=cfg.email_port, username=cfg.email_host_user, password=cfg.email_host_password,
                          use_tls=cfg.email_use_tls)
        if kwargs.get('host'):
            # v1.62.1: the company's own server is always used through SMTP (the console fallback swallowed its mail); an explicit
            # ZEO_EMAIL_BACKEND (tests: locmem) is still obeyed
            if real.endswith('console.EmailBackend') and not forced:
                real = smtp
            tls, ssl = secure_flags(kwargs.get('port'), kwargs.get('use_tls'), kwargs.get('use_ssl'))
            kwargs['use_tls'], kwargs['use_ssl'] = tls, ssl
            kwargs.setdefault('timeout', getattr(settings, 'EMAIL_TIMEOUT', 20) or 20)
            # never the default server's certificate files
            kwargs.setdefault('ssl_keyfile', None)
            kwargs.setdefault('ssl_certfile', None)
            self.sender = kwargs.get('username') or None
            if not real.endswith('smtp.EmailBackend'):   # locmem / file backends take no server settings
                kwargs = {}
        self.real = get_connection(backend=real, fail_silently=fail_silently, **kwargs)

    def _own_sender(self, msgs):
        """a message left with the default From address goes out from the company's own account (its server refuses another sender)"""
        if not self.sender:
            return
        default = (getattr(settings, 'DEFAULT_FROM_EMAIL', '') or '').strip().lower()
        for m in msgs:
            f = (getattr(m, 'from_email', '') or '').strip().lower()
            if not f or f == default or (getattr(settings, 'EMAIL_HOST_USER', '') and f == str(settings.EMAIL_HOST_USER).lower()):
                m.from_email = self.sender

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
        self._own_sender(msgs)   # v1.107.10 (Bug07_12 #9)
        try:
            n = self.real.send_messages(msgs)
        except Exception as e:
            record_failure(msgs, e)
            raise
        if msgs and n == 0 and self.fail_silently:   # the backend swallowed the error (fail_silently=True)
            record_failure(msgs, 'the mail server did not accept the e-mail')
        return n


FAIL_KEY = 'mail_failures'   # v1.106.13 (QA 8/16 "failed sends are handled")


def explain(err):
    """v1.107.10 (QA 11 as a user) the mail server's answer in plain words – the list showed Python's text of the error,
    e.g. {'x@y.com': (550, b'5.1.1 No such mailbox')}"""
    import smtplib

    def _t(v):
        return v.decode('utf-8', 'replace') if isinstance(v, (bytes, bytearray)) else str(v)
    try:
        if isinstance(err, smtplib.SMTPRecipientsRefused):
            return '; '.join(f'{to}: {c} {_t(m)}' for to, (c, m) in (err.recipients or {}).items()) or str(err)
        if isinstance(err, smtplib.SMTPResponseException):
            return f'{err.smtp_code} {_t(err.smtp_error)}'
    except Exception:   # noqa: BLE001
        pass
    return str(err) or type(err).__name__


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
                              'to': [str(x) for x in (getattr(m, 'to', None) or [])][:10], 'error': explain(err)[:300]})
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
                                                    message=f'The mail server refused an e-mail ("{str(getattr(msgs[0], "subject", "") or "")[:80]}"): {explain(err)[:200]}. '
                                                            'Check Settings › E-mail configuration – the failed e-mails are listed there.')
    except Exception:
        log.exception('could not record a failed e-mail of %s', schema)
