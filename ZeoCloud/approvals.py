"""v1.105.6 ZEO Cloud – the console's approval of new databases (lead check), the trial rules and the test copies.

* Approval (console › Settings › "New databases need the console's approval"): a sign-up makes the login and the account (waiting for
  approval) but no company; its details go by e-mail to the enquiry address. A new company, a new database or a copy asked by an owner
  is a request too. The console approves (it is made, the customer is told) or refuses.
* Trial: one company (database) per trial account, only the apps chosen at the start, no new database and no copy.
* A copy of a licensed company or database is a test copy: neutralized (no e-mail, WhatsApp / SMS, mailbox, outside AI, connections,
  online stores, payment links, push) and it works 14 days, then it is read-only.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

log = logging.getLogger(__name__)
COPY_KEY = 'zeo:cloud:testcopy:{}'


def _S():
    from . import services
    return services


def tr(text, *a):
    return _S().tr(text, *a)


def today():
    from zeo.tz import today as t
    return t()


def conf():
    from .models import CloudSettings
    return CloudSettings.get()


def approval_on():
    try:
        return bool(conf().approval_required)
    except Exception:   # noqa: BLE001 – before the migration
        return False


def enquiry_to(c=None):
    c = c or conf()
    raw = c.enquiry_email or getattr(settings, 'ZEO_CLOUD_ADMIN_EMAIL', '') or ''
    return [x.strip() for x in raw.replace(';', ',').split(',') if '@' in x]


def _send(to, subject, body):
    if not to:
        return False
    try:
        from django.core.mail import send_mail
        send_mail(subject[:200], body, None, list(to), fail_silently=False)
        return True
    except Exception:   # noqa: BLE001
        log.exception('cloud mail')
        return False


def _console_url():
    base = (getattr(settings, 'ZEO_APP_URL', '') or '').rstrip('/')
    return f'{base}/control/approvals' if base else 'the ZEO control console'


def _apps_text(keys):
    T = _S().APP_TITLES
    return ', '.join(T.get(k, k) for k in keys or []) or '–'


# ------------------------------------------------------------------ requests
def make_request(acc, kind, payload, user=None, contact=None):
    """a request waiting for the console; the enquiry address gets its details, the customer that it was received"""
    from .models import CreationRequest
    r = CreationRequest.objects.create(account=acc, kind=kind, payload=payload or {}, contact=contact or {},
                                       requested_by=user if getattr(user, 'pk', None) else None)
    _S().event(acc, 'request', f'{r.get_kind_display()} asked – waiting for the console\'s approval', user, request=r.pk)
    c = r.contact or {}
    p = r.payload or {}
    lines = [f'{r.get_kind_display()} – waiting for your approval', '',
             f'Account: {acc.name} (plan {acc.plan.name}, {acc.get_state_display()})',
             f'Owner: {acc.owner_name or "–"} <{acc.owner_email}>',
             f'Contact: {c.get("name") or acc.contact_name or "–"}, {c.get("phone") or acc.contact_phone or "–"}',
             f'Country: {c.get("country") or acc.country or "–"}', f'IP: {c.get("ip") or "–"}', '']
    if p.get('name'):
        lines.append(f'Company: {p["name"]}')
    if p.get('industry'):
        try:
            from UserManagement.models import company as _C
            ind = str(dict(_C.INDUSTRY_CHOICES).get(p['industry'], p['industry']))
        except Exception:   # noqa: BLE001
            ind = p['industry']
        lines.append(f'Industry: {ind}')
    if p.get('apps'):
        lines.append(f'Apps: {_apps_text(p["apps"])}')
    if p.get('label'):
        lines.append(f'Database: {p["label"]}')
    if p.get('source_name'):
        lines.append(f'Copy of: {p["source_name"]}')
    lines += ['', f'Approve or refuse it in {_console_url()} › Approvals (request {r.pk}).']
    _send(enquiry_to(), f'ZEO – {r.get_kind_display()}: {acc.name} ({acc.owner_email})', '\n'.join(lines))
    if conf().tell_customer and acc.owner_email:
        _send([acc.owner_email], tr('ZEO – we received your request'),
              tr('Dear {0},\n\nThank you for choosing ZEO. We received your request ({1}) and will check and activate it shortly. You will get an '
                 'e-mail as soon as it is ready.\n\nAdept Business Solution\nwww.adept-sol.com · info@adept-sol.com · +971 55 890 9733',
                 acc.owner_name or acc.contact_name or acc.owner_email, r.get_kind_display()))
    return r


def pending(acc, kind=None):
    from .models import CreationRequest
    qs = CreationRequest.objects.filter(account=acc, status='pending')
    return qs.filter(kind=kind) if kind else qs


def approve(r, by=None, note=''):
    """make what was asked; returns the request (job set)"""
    S = _S()
    from .models import AppLicence
    if r.status != 'pending':
        raise S.LimitError(tr('This request is {0} already.', r.get_status_display().lower()))
    acc = r.account
    p = r.payload or {}
    user = r.requested_by or acc.owner
    job = ''
    if r.kind == 'signup':
        d = today()
        acc.state, acc.trial_ends = 'trial', d + timedelta(days=14)   # the trial starts when it is approved
        acc.save(update_fields=['state', 'trial_ends'])
        AppLicence.objects.filter(account=acc, trial=True).update(valid_until=acc.trial_ends)
        job, schema = S.start_company(acc, p.get('name') or acc.name, p.get('industry') or 'OTH', p.get('apps') or [], acc.owner,
                                      country_id=p.get('country_id'), signup=True, sample=p.get('sample') or '')
        r.result = schema
    elif r.kind == 'company':
        ok, extra, msg = S.check_company_add(acc, admin=True)
        if not ok:
            raise S.LimitError(msg)
        job, schema = S.start_company(acc, p.get('name'), p.get('industry') or 'OTH', p.get('apps') or [], user, extra=extra,
                                      country_id=p.get('country_id'), db=p.get('db') or '', sample=p.get('sample') or '')
        r.result = schema
    elif r.kind == 'database':
        from . import owndb
        job = owndb.start_create_db(acc, by=user, label=p.get('label') or 'New database')
    elif r.kind == 'duplicate_db':
        from . import owndb
        job = owndb.start_duplicate_db(acc, p['key'], p.get('label') or 'Copy', by=user, neutralize=True, suffix=p.get('suffix') or '')
    elif r.kind == 'duplicate_company':
        from UserManagement.models import company
        from ZeoApps.duplicate import start
        src = company.objects.get(pk=p['source_id'])
        job, schema = start(src, p['name'], True, user)
        r.result = schema
    r.status, r.decided_by, r.decided_at, r.note, r.job = 'approved', by if getattr(by, 'pk', None) else None, timezone.now(), (note or '')[:300], job or ''
    r.save()
    S.event(acc, 'request', f'{r.get_kind_display()} approved' + (f' – {note}' if note else ''), by, request=r.pk)
    if conf().tell_customer and acc.owner_email:
        _send([acc.owner_email], tr('ZEO – your request is approved'),
              tr('Dear {0},\n\nYour request ({1}) is approved and is being made now – it takes a few minutes. Sign in to ZEO with {2}.\n\n'
                 'Adept Business Solution\nwww.adept-sol.com · info@adept-sol.com · +971 55 890 9733',
                 acc.owner_name or acc.owner_email, r.get_kind_display(), acc.owner_email))
    return r


def reject(r, by=None, note=''):
    S = _S()
    if r.status != 'pending':
        raise S.LimitError(tr('This request is {0} already.', r.get_status_display().lower()))
    r.status, r.decided_by, r.decided_at, r.note = 'rejected', by if getattr(by, 'pk', None) else None, timezone.now(), (note or '')[:300]
    r.save()
    acc = r.account
    if r.kind == 'signup' and acc.state == 'pending':
        acc.state = 'cancelled'
        acc.save(update_fields=['state'])
    S.event(acc, 'request', f'{r.get_kind_display()} refused' + (f' – {note}' if note else ''), by, request=r.pk)
    if conf().tell_customer and acc.owner_email:
        _send([acc.owner_email], tr('ZEO – about your request'),
              tr('Dear {0},\n\nWe could not approve your request ({1}){2}. Please contact us: info@adept-sol.com · +971 55 890 9733.\n\n'
                 'Adept Business Solution', acc.owner_name or acc.owner_email, r.get_kind_display(), f': {note}' if note else ''))
    return r


def refresh(r):
    """an approved request: Made / Failed once its job ended (the job states live in the cache for a day; an older one counts as made
    when what it made exists)"""
    if r.status != 'approved' or not r.job:
        return r
    st = {}
    try:
        if r.kind in ('signup', 'company'):
            st = _S().job_status(r.job) or {}
        elif r.kind == 'duplicate_company':
            from ZeoApps.duplicate import status
            st = status(r.job) or {}
        elif r.kind == 'database':
            from .owndb import db_job_status
            st = db_job_status(r.job) or {}
        elif r.kind == 'duplicate_db':
            from .owndb import dup_status
            st = dup_status(r.job) or {}
    except Exception:   # noqa: BLE001
        st = {}
    state = st.get('state')
    if not st and r.result:
        from UserManagement.models import company
        state = 'done' if company.objects.filter(schema_name=r.result).exists() else None
    if state in ('done', 'failed'):
        r.status = state
        if state == 'failed':
            r.note = ((r.note + ' – ') if r.note else '') + str(st.get('error') or '')[:200]
        r.save(update_fields=['status', 'note'])
    return r


def request_json(r):
    a = r.account
    return {'id': r.pk, 'kind': r.kind, 'kind_label': r.get_kind_display(), 'status': r.status, 'status_label': r.get_status_display(),
            'account': {'id': a.pk, 'name': a.name, 'owner_email': a.owner_email, 'owner_name': a.owner_name, 'plan': a.plan.name, 'state': a.state},
            'payload': r.payload, 'apps': _apps_text((r.payload or {}).get('apps')), 'contact': r.contact, 'note': r.note, 'job': r.job, 'result': r.result,
            'requested_by': getattr(r.requested_by, 'email', '') if r.requested_by_id else '', 'decided_by': getattr(r.decided_by, 'email', '') if r.decided_by_id else '',
            'decided_at': r.decided_at.isoformat() if r.decided_at else None, 'created_at': r.created_at.isoformat()}


# ------------------------------------------------------------------ trial rules
TRIAL_ONE = 'During the free trial one company (database) can be created. Buy the subscription to add more companies.'
TRIAL_DB = 'During the free trial no other database can be created. Buy the subscription to add databases.'
TRIAL_COPY = 'A trial company or database cannot be copied. Buy the subscription to make test copies.'
TRIAL_APPS = 'During the free trial only the apps chosen at the start can be used. Buy the subscription (or ask Adept) to add {0}.'


def is_trial(acc):
    return acc is not None and acc.state in ('trial', 'pending')


def trial_apps(acc):
    """the apps of the trial: those chosen at the sign-up (its licences) and HR"""
    return {'hrms', 'documents'} | set(acc.apps.filter(licensed=True).values_list('app', flat=True))


# ------------------------------------------------------------------ test copies of a licensed company / database
def mark_test_copy(schema, source, days=None, user_id=None):
    """in the copy: neutralized, works `days` days, then read-only"""
    from django_tenants.utils import schema_context
    days = int(days or conf().copy_trial_days or 14)
    until = today() + timedelta(days=days)
    with schema_context(schema):
        from ZeoApps.duplicate import neutralize_company
        from ZeoApps.models import CompanyOption
        neutralize_company(user_id)
        neutralize_more()
        CompanyOption.objects.update_or_create(key='test_copy', defaults={'value': {'until': until.isoformat(), 'days': days, 'of': source, 'by': user_id}})
    cache.delete(COPY_KEY.format(schema))
    return until


def neutralize_more():
    """what a test copy must not do besides e-mail and outside AI (Odoo's neutralized database): WhatsApp / SMS, push, chat webhooks,
    connections to other systems and the ASP, online stores, the payment link"""
    for label, model, upd in (('Chatter', 'MessagingSettings', {'enabled': False}), ('Chatter', 'PushSettings', {'enabled': False}),
                              ('ZeoConnect', 'Connection', {'active': False}), ('ZeoSales', 'WebStore', {'is_active': False}),
                              ('ZeoSales', 'SalesSettings', {'payment_link': ''})):
        try:
            from django.apps import apps
            M = apps.get_model(label, model)
            names = {f.name for f in M._meta.fields}
            u = {k: v for k, v in upd.items() if k in names}
            if u:
                M.objects.update(**u)
        except Exception:   # noqa: BLE001 – an app not installed
            pass
    try:
        from django.apps import apps
        M = apps.get_model('Chatter', 'ChatWebhook')
        if 'active' in {f.name for f in M._meta.fields}:
            M.objects.update(active=False)
    except Exception:   # noqa: BLE001
        pass


def test_copy(schema):
    """{'until': date, 'days_left', 'expired'} for a test copy, else None (cached 5 minutes)"""
    k = COPY_KEY.format(schema)
    v = cache.get(k)
    if v is None:
        v = {}
        try:
            from django_tenants.utils import schema_context
            with schema_context(schema):
                from ZeoApps.models import CompanyOption
                o = CompanyOption.objects.filter(key='test_copy').first()
                if o is not None and (o.value or {}).get('until'):
                    v = dict(o.value)
        except Exception:   # noqa: BLE001
            v = {}
        cache.set(k, v, 300)
    if not v:
        return None
    from datetime import date
    until = date.fromisoformat(v['until'])
    d = today()
    return {'until': until, 'days_left': max((until - d).days, 0), 'expired': d > until, 'of': v.get('of', '')}


def copy_banner(schema):
    t = test_copy(schema)
    if t is None:
        return None
    if t['expired']:
        return {'kind': 'readonly', 'text': tr('Test copy of {0} – it ended on {1} and is read-only now. Test copies do not send e-mails or messages.',
                                               t['of'] or 'a company', t['until'].strftime('%d/%m/%Y'))}
    return {'kind': 'trial', 'text': tr('Test copy of {0} – works until {1} ({2} days left). It sends no e-mails, WhatsApp or SMS; outside AI, '
                                        'connections and online stores are off.', t['of'] or 'a company', t['until'].strftime('%d/%m/%Y'), t['days_left'])}
