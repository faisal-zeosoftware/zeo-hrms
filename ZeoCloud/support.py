"""v1.106.17 – ZEO Books support tickets.

A ZEO Books customer raises a support ticket from Help & support inside its own company. The ticket is made in the Projects
app of the support company (Adept's own ZEO company, Admin console › Settings › Support tickets) as an ordinary ticket of the
customer: SLA, assignment, work logs, replies. The customer follows it and replies from Help & support.

Who may raise tickets (all set in the Admin console):
  * the service is switched on and a support company is chosen;
  * cloud: the company belongs to an account that is active on a plan that includes support (or a trial, when trials may),
    and its renewal date is not more than the grace days in the past – or the account is set to "Always allow"; "Block" stops it;
  * Enterprise (own servers): the licence is valid (or in its grace period) and not blocked; the tickets go to Adept's server
    over HTTPS (ZEO_SUPPORT_URL), signed with a key made from the licence – no other password is needed;
  * inside the company: its administrators, and (when the console allows only them) the users they choose.
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import time
import urllib.request

from django.conf import settings as djs
from django.core.files.base import ContentFile
from django.db import connection
from django_tenants.utils import schema_context

from zeo.tz import today as _today

log = logging.getLogger(__name__)

APPS = [('general', 'General / other'), ('login', 'Sign-in and users'), ('accounting', 'Accounting'), ('sales', 'Sales'), ('purchase', 'Purchase'),
        ('inventory', 'Inventory'), ('pos', 'POS'), ('manufacturing', 'Manufacturing'), ('crm', 'CRM'), ('projects', 'Projects & Support'),
        ('jobcosting', 'Job Costing'), ('property', 'Property'), ('maintenance', 'Maintenance'), ('assets', 'Assets'), ('garage', 'Garage'),
        ('hse', 'HSE'), ('hrms', 'HR'), ('payroll', 'Payroll'), ('mobile', 'Mobile app'), ('reports', 'Reports and dashboards'),
        ('billing', 'Subscription and billing')]
PRIORITIES = [('low', 'Low'), ('medium', 'Medium'), ('high', 'High'), ('critical', 'Critical – the system cannot be used')]
MAX_FILES, MAX_FILE_MB = 5, 10


class SupportError(Exception):
    def __init__(self, message, status=400, field=''):
        super().__init__(message)
        self.status, self.field = status, field


def conf():
    from .models import CloudSettings
    return CloudSettings.get()


def current_schema():
    s = getattr(connection, 'schema_name', 'public')
    return s if s and s != 'public' else None


def remote_url():
    return str(getattr(djs, 'ZEO_SUPPORT_URL', '') or '').rstrip('/')


def _contact(c):
    return {'email': c.support_email or 'info@adept-sol.com', 'phone': c.support_phone or ''}


# ------------------------------------------------------------------ who may raise tickets
def account_entitlement(acc, c=None, today=None):
    """(allowed, code, text) for a ZEO Cloud account."""
    c = c or conf()
    today = today or _today()
    if acc.support == 'block':
        return False, 'blocked', 'Support tickets are switched off for your account. Please contact us.'
    if acc.support == 'allow':
        return True, 'override', ''
    if acc.state in ('pending', 'suspended', 'cancelled'):
        return False, acc.state, {'pending': 'Your subscription is waiting for approval.',
                                  'suspended': 'Your subscription is suspended.',
                                  'cancelled': 'Your subscription is cancelled.'}[acc.state]
    if acc.state == 'trial':
        if not c.support_trial:
            return False, 'trial', 'Support tickets start with a paid subscription. During the trial, contact us by e-mail or phone.'
        if acc.trial_ends and acc.trial_ends < today:
            return False, 'trial_ended', f'Your free trial ended on {acc.trial_ends:%d/%m/%Y}.'
        return True, 'trial', ''
    if not acc.plan.support_included:
        return False, 'plan', f'Your plan ({acc.plan.name}) does not include support tickets.'
    if acc.renews_on and acc.renews_on + dt.timedelta(days=c.support_grace_days or 0) < today:
        return False, 'lapsed', f'Your subscription was due for renewal on {acc.renews_on:%d/%m/%Y}.'
    return True, 'active', ''


def licence_entitlement(il, c=None, today=None):
    """(allowed, code, text) for an Enterprise licence issued by Adept (Adept's server side)."""
    c = c or conf()
    today = today or _today()
    if il.support == 'block':
        return False, 'blocked', 'Support tickets are switched off for your licence. Please contact us.'
    if il.support == 'allow':
        return True, 'override', ''
    grace = int(getattr(djs, 'ZEO_LICENCE_GRACE_DAYS', 15) or 15)
    if il.valid_until + dt.timedelta(days=grace) < today:
        return False, 'lapsed', f'Your licence ended on {il.valid_until:%d/%m/%Y}.'
    return True, 'active', ''


def entitlement(schema=None):
    """What Help & support shows: may this company raise tickets, and if not why."""
    schema = schema or current_schema()
    c = conf()
    out = {'allowed': False, 'kind': 'none', 'code': '', 'reason': '', 'subscriber': '', 'plan': '', 'contact': _contact(c),
           'admins_only': c.support_admins_only, 'apps': [{'value': k, 'label': v} for k, v in APPS],
           'priorities': [{'value': k, 'label': v} for k, v in PRIORITIES]}
    try:
        from ZeoLicence import licence as L
        enterprise = L.edition_on()
    except Exception:   # noqa: BLE001
        enterprise = False
    if enterprise:
        st = L.current()
        out['kind'] = 'enterprise'
        out['subscriber'] = (st.get('licence') or {}).get('client', '')
        if not remote_url():
            out.update(code='off', reason='Support tickets are not set up on this server (ZEO_SUPPORT_URL). Please contact us by e-mail or phone.')
        elif st['status'] in ('valid', 'expiring', 'grace'):
            out.update(allowed=True, code='active')
        else:
            out.update(code='licence', reason='Support tickets need a valid ZEO Books licence.')
        return out
    out['kind'] = 'cloud'
    if not c.support_enabled or not c.support_schema:
        out.update(code='off', reason='Support tickets are not open yet. Please contact us by e-mail or phone.')
        return out
    if schema and schema == c.support_schema:
        out.update(code='support_company', reason='This is the support company – its tickets are in the Projects app.')
        return out
    from .services import link_of_schema
    link = link_of_schema(schema) if schema else None
    if link is None:
        out.update(code='no_account', reason='This company has no ZEO Books subscription.')
        return out
    acc = link.account
    ok, code, text = account_entitlement(acc, c)
    out.update(allowed=ok, code=code, reason=text, subscriber=acc.name, plan=acc.plan.name)
    return out


def is_admin(user, schema=None):
    from . import companyadmin
    return companyadmin.is_admin(user, schema or current_schema())


def may_raise(user, schema=None):
    schema = schema or current_schema()
    if is_admin(user, schema):
        return True
    c = conf()
    if not c.support_admins_only:
        return True
    from .models import SupportUser
    return SupportUser.objects.filter(company__schema_name=schema, user=user).exists()


def company_name(schema=None):
    from UserManagement.models import company
    co = company.objects.filter(schema_name=schema or current_schema()).first()
    return co.name if co else (schema or '')


# ------------------------------------------------------------------ the subscriber's customer and contact in the support company
class Subscriber:
    """An account (cloud) or an issued licence (Enterprise) – the support company's customer it maps to."""

    def __init__(self, obj, kind):
        self.obj, self.kind = obj, kind
        if kind == 'account':
            self.name, self.email, self.phone, self.trn, self.country = obj.name, obj.owner_email, obj.contact_phone, obj.trn, obj.country
            self.sla = obj.plan.support_sla
            self.code = f'ZEO-A{obj.pk}'
        else:
            self.name, self.email, self.phone, self.trn, self.country = obj.client, '', '', '', ''
            self.sla = ''
            self.code = f'ZEO-E{obj.pk}'

    def customer(self):
        """Run inside the support schema."""
        from ZeoProjects.models import Customer, SLAPolicy
        cid = self.obj.support_customer_id
        cust = Customer.objects.filter(pk=cid).first() if cid else None
        if cust is None:
            cust = Customer.objects.filter(code=self.code).first()
            if cust is None:
                cust = Customer.objects.create(code=self.code, name=(self.name or self.code)[:200], email=self.email or '', phone=(self.phone or '')[:40],
                                               trn=(self.trn or '')[:30], country=(self.country or '')[:100] or 'United Arab Emirates',
                                               notes='ZEO Books subscriber – made by Help & support (v1.106.17).')
            type(self.obj).objects.filter(pk=self.obj.pk).update(support_customer_id=cust.pk)
            self.obj.support_customer_id = cust.pk
        if self.sla:
            p = SLAPolicy.objects.filter(name__iexact=self.sla, is_active=True).first()
            if p is not None and cust.default_sla_id != p.pk:
                Customer.objects.filter(pk=cust.pk).update(default_sla=p)
                cust.default_sla = p
        return cust


def _contact_of(cust, email, name):
    from ZeoProjects.models import Contact
    ct = Contact.objects.filter(customer=cust, email__iexact=email).first() if email else None
    if ct is None:
        ct = Contact.objects.create(customer=cust, name=(name or email or 'User')[:150], email=email or '')
    return ct


def _support_schema():
    c = conf()
    if not c.support_schema:
        raise SupportError('Support tickets are not set up.', 503)
    return c.support_schema


def _app_label(app):
    return dict(APPS).get(app, app or 'General / other')


def _ticket_json(t):
    from ZeoProjects import rows as RW
    r = RW.ticket_detail(t, staff=False, show_internal=False)
    keep = ('id', 'number', 'subject', 'stage', 'stage_label', 'priority', 'priority_label', 'created_at', 'updated_at', 'description',
            'resolution_note', 'messages', 'files', 'events', 'response_due', 'resolution_due', 'sla_policy', 'response_target', 'resolution_target')
    out = {k: r.get(k) for k in keep if k in r}
    out['contact'] = t.contact.name if t.contact_id else ''
    from ZeoProjects import services as PS
    out['assigned_to'] = PS.emp_name(t.assigned_to) if t.assigned_to_id else ''
    out['open'] = t.stage not in ('resolved', 'closed', 'cancelled')
    return out


def _row_json(t):
    return {'id': t.pk, 'number': t.number, 'subject': t.subject, 'stage': t.stage, 'stage_label': t.get_stage_display(),
            'priority': t.priority, 'priority_label': t.get_priority_display(), 'contact': t.contact.name if t.contact_id else '',
            'created_at': t.created_at.isoformat() if t.created_at else None, 'updated_at': t.updated_at.isoformat() if getattr(t, 'updated_at', None) else None,
            'open': t.stage not in ('resolved', 'closed', 'cancelled')}


# ------------------------------------------------------------------ the operations (run on Adept's server)
def op_create(sub, *, email, name, subject, description, priority='medium', app='general', page='', version='', company='', files=()):
    subject = (subject or '').strip()
    if not subject:
        raise SupportError('Write a subject.', field='subject')
    if not (description or '').strip():
        raise SupportError('Describe the problem.', field='description')
    if priority not in dict(PRIORITIES):
        priority = 'medium'
    if len(files) > MAX_FILES:
        raise SupportError(f'At most {MAX_FILES} files.', field='files')
    for f in files:
        if getattr(f, 'size', 0) > MAX_FILE_MB * 1024 * 1024:
            raise SupportError(f'{f.name} is larger than {MAX_FILE_MB} MB.', field='files')
    from ZeoProjects import services as PS
    head = ' · '.join(x for x in (f'App: {_app_label(app)}', f'Company: {company}' if company else '', f'User: {name} <{email}>',
                                  f'ZEO Books {version}' if version else '', f'Screen: {page[:200]}' if page else '') if x)
    with schema_context(_support_schema()):
        cust = sub.customer()
        ct = _contact_of(cust, email, name)
        try:
            t = PS.create_ticket(subject=f'{subject[:230]}', description=f'{head}\n\n{description.strip()}', channel='portal', customer=cust, contact=ct,
                                 priority=priority, files=list(files), requester_email=email or '', requester_name=name or '')
        except PS.ProjectsError as e:
            raise SupportError(str(e)) from e
        return _ticket_json(t)


def _tickets(cust, email, all_tickets):
    from ZeoProjects.models import Ticket
    qs = Ticket.objects.filter(customer=cust).select_related('contact', 'assigned_to')
    if not all_tickets:
        qs = qs.filter(contact__email__iexact=email) if email else qs.none()
    return qs


def op_list(sub, *, email, all_tickets=False, state=''):
    with schema_context(_support_schema()):
        cust = sub.customer()
        qs = _tickets(cust, email, all_tickets)
        if state == 'open':
            qs = qs.exclude(stage__in=('resolved', 'closed', 'cancelled'))
        elif state == 'closed':
            qs = qs.filter(stage__in=('resolved', 'closed', 'cancelled'))
        return [_row_json(t) for t in qs.order_by('-created_at', '-pk')[:300]]


def _one(sub, pk, email, all_tickets):
    cust = sub.customer()
    t = _tickets(cust, email, all_tickets).filter(pk=pk).first()
    if t is None:
        raise SupportError('Ticket not found.', 404)
    return t


def op_detail(sub, pk, *, email, all_tickets=False):
    with schema_context(_support_schema()):
        return _ticket_json(_one(sub, pk, email, all_tickets))


def op_reply(sub, pk, *, email, name, body, all_tickets=False, files=()):
    from ZeoProjects import services as PS
    if len(files) > MAX_FILES:
        raise SupportError(f'At most {MAX_FILES} files.', field='files')
    with schema_context(_support_schema()):
        t = _one(sub, pk, email, all_tickets)
        if t.stage in ('closed', 'cancelled'):
            raise SupportError('This ticket is closed – raise a new ticket.', 409)
        ct = _contact_of(t.customer, email, name)
        try:
            PS.add_message(t, body, contact=ct, via='portal', files=list(files), author_name=name or email)
        except PS.ProjectsError as e:
            raise SupportError(str(e), field='body') from e
        t.refresh_from_db()
        return _ticket_json(t)


# ------------------------------------------------------------------ Enterprise: signed requests to Adept's server
def _sign(key, ts, body):
    return hmac.new(key, f'{ts}.{body}'.encode(), hashlib.sha256).hexdigest()


def _licence_key(text):
    return hashlib.sha256((text or '').strip().encode()).digest()


def _files_out(files):
    return [{'name': f.name, 'data': base64.b64encode(f.read()).decode()} for f in files]


def files_in(items):
    out = []
    for x in (items or [])[:MAX_FILES]:
        raw = base64.b64decode(x.get('data') or '')
        if len(raw) > MAX_FILE_MB * 1024 * 1024:
            raise SupportError(f'{x.get("name")} is larger than {MAX_FILE_MB} MB.', field='files')
        cf = ContentFile(raw, name=str(x.get('name') or 'file')[:200])
        # v1.107.2 (security test on 1.107.1): the files of an Enterprise installation's ticket came in as base64 and were saved on
        # Adept's server without the upload check every screen has (programs, web pages, a type that is not what its name says)
        from zeo import uploadguard
        try:
            uploadguard.check(cf, 'files')
        except uploadguard.Refused as e:
            raise SupportError(str(e), field='files') from e
        cf.seek(0)
        out.append(cf)
    return out


def remote_call(op, payload, files=()):
    """Client side (Enterprise): send the operation to Adept's server."""
    from ZeoLicence import licence as L
    from ZeoLicence.models import LicenceFile
    st = L.current(fresh=True)
    lic = st.get('licence') or {}
    text = ''
    for f in LicenceFile.objects.all()[:10]:
        try:
            if L.check_text(f.text).get('licence_id') == lic.get('licence_id'):
                text = f.text
                break
        except Exception:   # noqa: BLE001
            continue
    if not text:
        raise SupportError('Support tickets need a valid ZEO Books licence.', 403)
    body = json.dumps({'op': op, 'licence_id': lic.get('licence_id'), 'installation_id': L.installation_id(),   # v1.107.2 the ID alone (status shows ID/machine)
                       'payload': payload, 'files': _files_out(files)})
    ts = str(int(time.time()))
    req = urllib.request.Request(remote_url() + '/cloud/api/support/remote/', data=body.encode(), method='POST',
                                 headers={'Content-Type': 'application/json', 'X-ZEO-Time': ts, 'X-ZEO-Sign': _sign(_licence_key(text), ts, body)})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:   # noqa: S310 – the address is the server setting
            return json.loads(r.read().decode() or '{}')
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode()).get('detail')
        except Exception:   # noqa: BLE001
            detail = ''
        raise SupportError(detail or f'Adept\'s support server answered {e.code}.', e.code if e.code < 500 else 502) from e
    except Exception as e:   # noqa: BLE001
        log.warning('support remote: %s', e)
        c = conf()
        raise SupportError(f'Adept\'s support server cannot be reached from this server. Please e-mail {c.support_email or "info@adept-sol.com"}'
                           + (f' or call {c.support_phone}' if c.support_phone else '') + '.', 502) from e


def remote_serve(raw_body, ts, sign):
    """Adept's server side: check the signature of an Enterprise request and run it."""
    from ZeoLicence.models import IssuedLicence
    try:
        d = json.loads(raw_body.decode() if isinstance(raw_body, bytes) else raw_body)
    except Exception as e:   # noqa: BLE001
        raise SupportError('Bad request.') from e
    il = IssuedLicence.objects.filter(licence_id=str(d.get('licence_id') or ''), installation_id=str(d.get('installation_id') or '')).first()
    if il is None:
        raise SupportError('Unknown licence.', 403)
    try:
        if abs(time.time() - int(ts)) > 600:
            raise SupportError('The request is too old – check the server clock.', 403)
    except (TypeError, ValueError) as e:
        raise SupportError('Bad request.', 403) from e
    body = raw_body.decode() if isinstance(raw_body, bytes) else raw_body
    if not hmac.compare_digest(_sign(_licence_key(il.text), ts, body), str(sign or '')):
        raise SupportError('The request is not signed by this licence.', 403)
    c = conf()
    if not c.support_enabled or not c.support_schema:
        raise SupportError('Support tickets are not open yet.', 503)
    ok, code, text = licence_entitlement(il, c)
    if not ok:
        raise SupportError(text, 403)
    sub = Subscriber(il, 'licence')
    p = d.get('payload') or {}
    op = d.get('op')
    email, name, all_t = p.get('email') or '', p.get('name') or '', bool(p.get('all'))
    if op == 'create':
        return op_create(sub, email=email, name=name, subject=p.get('subject'), description=p.get('description'), priority=p.get('priority') or 'medium',
                         app=p.get('app') or 'general', page=p.get('page') or '', version=p.get('version') or '', company=p.get('company') or '',
                         files=files_in(d.get('files')))
    if op == 'list':
        return {'tickets': op_list(sub, email=email, all_tickets=all_t, state=p.get('state') or '')}
    if op == 'detail':
        return op_detail(sub, int(p.get('id') or 0), email=email, all_tickets=all_t)
    if op == 'reply':
        return op_reply(sub, int(p.get('id') or 0), email=email, name=name, body=p.get('body') or '', all_tickets=all_t, files=files_in(d.get('files')))
    raise SupportError('Unknown operation.')


# ------------------------------------------------------------------ one entry for the views: local (cloud) or remote (Enterprise)
def _cloud_subscriber(schema):
    from .services import link_of_schema
    link = link_of_schema(schema)
    if link is None:
        raise SupportError('This company has no ZEO Books subscription.', 403)
    return Subscriber(link.account, 'account')


def run(op, user, schema=None, **kw):
    """Check the company and the user, then do the operation here (cloud) or on Adept's server (Enterprise)."""
    schema = schema or current_schema()
    ent = entitlement(schema)
    if not ent['allowed']:
        raise SupportError(ent['reason'] or 'Support tickets are not available.', 403)
    if not may_raise(user, schema):
        raise SupportError('Only your company\'s administrators and the users they choose can contact ZEO support. Ask your administrator.', 403)
    email = (getattr(user, 'email', '') or '').strip()
    name = (user.get_full_name() if hasattr(user, 'get_full_name') else '') or getattr(user, 'username', '') or email
    all_t = is_admin(user, schema)
    files = kw.pop('files', ())
    if ent['kind'] == 'enterprise':
        payload = {'email': email, 'name': name, 'all': all_t, **kw}
        if op in ('create',):
            payload['company'] = company_name(schema)
        r = remote_call(op, payload, files)
        return r.get('tickets', r) if op == 'list' else r
    sub = _cloud_subscriber(schema)
    if op == 'create':
        return op_create(sub, email=email, name=name, company=company_name(schema), files=list(files), **kw)
    if op == 'list':
        return op_list(sub, email=email, all_tickets=all_t, state=kw.get('state') or '')
    if op == 'detail':
        return op_detail(sub, int(kw['id']), email=email, all_tickets=all_t)
    if op == 'reply':
        return op_reply(sub, int(kw['id']), email=email, name=name, body=kw.get('body') or '', all_tickets=all_t, files=list(files))
    raise SupportError('Unknown operation.')


# ------------------------------------------------------------------ the console's overview
def console_rows():
    """Every account and Enterprise licence with its support state and open tickets."""
    from .models import Account
    from ZeoLicence.models import IssuedLicence
    c = conf()
    today = _today()
    rows = []
    for a in Account.objects.select_related('plan').order_by('name'):
        ok, code, text = account_entitlement(a, c, today)
        rows.append({'kind': 'account', 'id': a.pk, 'name': a.name, 'plan': a.plan.name, 'state': a.state, 'support': a.support,
                     'allowed': ok, 'code': code, 'reason': text, 'customer_id': a.support_customer_id, 'open': 0, 'total': 0})
    for il in IssuedLicence.objects.order_by('client'):
        ok, code, text = licence_entitlement(il, c, today)
        rows.append({'kind': 'licence', 'id': il.pk, 'name': il.client, 'plan': 'Enterprise', 'state': f'until {il.valid_until:%d/%m/%Y}',
                     'support': il.support, 'allowed': ok, 'code': code, 'reason': text, 'customer_id': il.support_customer_id, 'open': 0, 'total': 0})
    if c.support_schema:
        try:
            from django.db.models import Count, Q
            with schema_context(c.support_schema):
                from ZeoProjects.models import Ticket
                ids = [r['customer_id'] for r in rows if r['customer_id']]
                agg = {x['customer_id']: x for x in Ticket.objects.filter(customer_id__in=ids).values('customer_id').annotate(
                    total=Count('id'), open=Count('id', filter=~Q(stage__in=('resolved', 'closed', 'cancelled'))))}
            for r in rows:
                a = agg.get(r['customer_id'])
                if a:
                    r['open'], r['total'] = a['open'], a['total']
        except Exception:   # noqa: BLE001
            log.exception('support counts')
    return rows
