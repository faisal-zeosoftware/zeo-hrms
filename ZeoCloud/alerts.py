"""v1.107.0 console alerts to Adept and the record of failed jobs.

Alerts (each can be switched off in the console's Settings): a new sign-up, a failed sign-up or company creation, trials ending in 3
days, invoices due in 3 days or overdue. They go to the console's alert address, else the enquiry address, else ZEO_CLOUD_ADMIN_EMAIL."""
import logging

from django.db import connection

log = logging.getLogger(__name__)

KINDS = {'signup': 'New sign-up', 'job_failed': 'A sign-up or company creation failed', 'trial_ending': 'Trials ending in 3 days',
         'invoice_due': 'Invoices due in 3 days or overdue'}


def to():
    from .approvals import conf, enquiry_to
    c = conf()
    raw = (getattr(c, 'alert_email', '') or '').strip()
    if raw:
        return [x.strip() for x in raw.replace(';', ',').split(',') if '@' in x]
    return enquiry_to(c)


def on(kind):
    try:
        from .approvals import conf
        return bool((getattr(conf(), 'alerts', None) or {}).get(kind, True))
    except Exception:   # noqa: BLE001
        return False


def send(kind, subject, body):
    """one e-mail to Adept (never raises); returns True when sent"""
    if not on(kind):
        return False
    try:
        from .approvals import _send
        return _send(to(), f'[ZEO Cloud] {subject}', body)
    except Exception:   # noqa: BLE001
        log.exception('console alert %s', kind)
        return False


def job_failed(kind, error, *, job='', account=None, name='', schema='', step='', req=None, user=None):
    """keep the failed sign-up / company creation for the console (Failed jobs) and tell Adept"""
    try:
        connection.set_schema_to_public()
        from .models import FailedJob
        safe = {k: v for k, v in (req or {}).items() if k not in ('password', 'logo', 'token') and not hasattr(v, 'read')}
        f = FailedJob.objects.create(job=job or '', kind=kind, account=account, name=(name or '')[:200], schema=(schema or '')[:63],
                                     step=(step or '')[:120], error=str(error)[:4000], req=_jsonable(safe),
                                     user=user if getattr(user, 'pk', None) else None)
    except Exception:   # noqa: BLE001
        log.exception('record failed job')
        f = None
    who = getattr(account, 'name', '') or name
    send('job_failed', f'Failed: {kind} – {who}', f'{KINDS["job_failed"]}.\n\nWhat: {kind}\nCustomer: {who}\nCompany: {name}\nStep: {step}\n'
         f'Error: {str(error)[:1500]}\n\nOpen the control console › Failed jobs to retry it.')
    return f


def _jsonable(d):
    import json
    try:
        return json.loads(json.dumps(d, default=str))
    except Exception:   # noqa: BLE001
        return {}


def daily(today):
    """the daily alerts to Adept: trials ending in 3 days, invoices due in 3 days or overdue (once a day, one e-mail each)"""
    from datetime import timedelta
    from .models import Account, Invoice
    sent = 0
    soon = today + timedelta(days=3)
    if on('trial_ending'):
        accs = list(Account.objects.filter(state='trial', trial_ends__gte=today, trial_ends__lte=soon).order_by('trial_ends'))
        if accs:
            lines = [f'- {a.name} ({a.owner_email}, {a.contact_phone}) – trial ends {a.trial_ends}, plan {a.plan.name}' for a in accs]
            sent += send('trial_ending', f'{len(accs)} trial(s) ending in 3 days', 'Trials ending:\n' + '\n'.join(lines)
                         + '\n\nControl console › Trials: extend, change the plan or e-mail the owner.')
    if on('invoice_due'):
        invs = list(Invoice.objects.filter(state='unpaid').select_related('account').order_by('issued_on'))
        due = [i for i in invs if (i.period_from or i.issued_on) <= soon]
        if due:
            lines = [f'- {i.account.name}: invoice {i.number}, {i.amount} {i.currency}, from {i.period_from or i.issued_on}' for i in due]
            sent += send('invoice_due', f'{len(due)} invoice(s) due or overdue', 'Unpaid invoices due in 3 days or overdue:\n' + '\n'.join(lines))
    return sent
