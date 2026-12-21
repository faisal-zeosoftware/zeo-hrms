"""v1.23.0 – ZEO Cloud API: sign-up, the owner's subscription and security, creating companies, the Adept control console.

    public   GET  /cloud/api/signup/plans/                 plans and apps for the sign-up page
             POST /cloud/api/signup/                       new owner + account (14-day trial) + first company → {job}
             GET  /cloud/api/jobs/<job>/                   progress of a company being made
    users    GET  /cloud/api/status/?schema=               banner, plan and app licences of the open company
             GET  /cloud/api/accounts/<id>/subscription/   owner: plan, limits, usage, apps, extra companies, invoices
             POST /cloud/api/accounts/<id>/companies/      owner: create a company within the plan → {job} (v1.26.0: {db})
             GET|POST /cloud/api/accounts/<id>/databases/  v1.26.0 owner: own databases; add one {label}
             POST /cloud/api/accounts/<id>/databases/<key>/ v1.26.0 {action: duplicate | default | rename | remove}
             GET|POST /cloud/api/accounts/<id>/moves/      v1.26.0 owner: move a company between own databases
             GET  /cloud/api/db-jobs/<job>/                v1.26.0 progress of a database copy
             POST /cloud/api/accounts/<id>/request/        owner: request an upgrade / app / more employees
             GET|PUT /cloud/api/accounts/<id>/security/    owner: only company e-mails
             POST /cloud/api/notices/seen/
    Adept    /cloud/api/console/…                          customers, plans, app licences, invoices, actions, history
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import json
import logging
import re
from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjValidationError
from django.db.models import Q
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services as S
from .models import APP_KEYS, AccessNotice, Account, AccountCompany, AccountEvent, AppLicence, Invoice, Plan, PlatformAdmin

log = logging.getLogger(__name__)
tr = S.tr


def _d(v):
    if not v:
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _iso(d):
    return d.isoformat() if d else None


def _num(v):
    return float(v) if v is not None else None


LIMIT_LABELS = {'max_employees': 'Employees', 'max_users': 'Users', 'storage_gb': 'Storage (GB)', 'grace_days': 'Grace days',
                'extra_companies': 'Extra companies'}


def _whole(d, key, default=None, label='', low=0):
    """v1.106.13 (QA 11) a whole number of the console's form, or a 400 message (a word gave a server error)"""
    v = d.get(key)
    if v in (None, ''):
        return default
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        n = None
    if n is None or n < low:
        from rest_framework.exceptions import ValidationError
        raise ValidationError({'detail': tr('{0}: enter a whole number of {1} or more.', tr(label or key), low), key: tr('Enter a whole number.')})
    return n


def plan_json(p):
    return {'id': p.id, 'code': p.code, 'name': p.name, 'included_companies': p.included_companies, 'max_companies': p.max_companies,
            'extra_companies': p.extra_companies, 'max_employees': p.max_employees, 'max_users': p.max_users, 'storage_gb': p.storage_gb,
            'group_features': p.group_features, 'hosting': p.hosting, 'hosting_label': p.get_hosting_display(),
            'price_year': _num(p.price_year), 'extra_company_price': _num(p.extra_company_price), 'app_price': _num(p.app_price), 'active': p.active,
            'database_price': _num(p.database_price),
            'support_included': p.support_included, 'support_sla': p.support_sla}   # v1.106.17


# v1.67.3 (apps) HR is an app of its own (free) – a company can be made without it; `needs` = what the app brings with it
SIGNUP_KEYS = ['hrms', 'documents'] + APP_KEYS   # v1.105.6 Documents (free)
APPS_INFO = [   # v1.79.5 (ZEO Books): ERP first, then Operations, then HR and payroll; v1.105.6: Industry apps (Property, Garage, HSE) together
    ('accounting', 'Accounting', 'General ledger, invoices and bills, receipts and payments, bank, VAT 201, corporate tax'),
    ('sales', 'Sales', 'Quotations, sales orders, deliveries, invoices, returns and commissions'),
    ('purchase', 'Purchase', 'Requests, quotations, purchase orders, receipts and supplier bills'),
    ('inventory', 'Inventory', 'Warehouses, stock documents, costing, landed cost and stock journals'),
    ('manufacturing', 'Manufacturing', 'Bills of materials, production orders, work centres, costs and planning'),
    ('pos', 'POS', 'The till, shifts and Z reports, receipts, returns, restaurant tables and kitchen, loyalty'),
    ('jobcosting', 'Job Costing', 'Estimates, jobs, budgets, job cost, progress billing, retention'),
    ('projects', 'Projects', 'Projects, tasks, timesheets, tickets with SLA, AMC'),
    ('crm', 'CRM', 'Contacts, pipelines, opportunities, activities'),
    ('maintenance', 'Maintenance', 'Work orders, inspections, preventive plans'),
    ('assets', 'Asset Management', 'Asset register, QR labels, check-out, physical counts, depreciation'),
    ('documents', 'Documents', 'Folders, versions, approvals, expiry, correspondence, e-signature (included in every plan)'),
    ('property', 'Property', 'Buildings, units, leases, billing, cheques'),
    ('garage', 'Garage', 'Vehicles, appointments, job cards, inspection, estimates, technicians, parts, insurance'),
    ('hse', 'HSE', 'Risk, permits, incidents, inspections, audits'),
    ('hrms', 'HR', 'Leave, attendance, documents, letters, self service, expenses and talent (included in every plan)'),
    ('payroll', 'Payroll', 'Salaries, payslips, WPS, gratuity, loans and final settlement'),
]
APP_GROUP_LABELS = {'business': 'Business apps', 'industry': 'Industry apps', 'hr': 'HR and payroll'}


def app_group(key):
    from .models import INDUSTRY_APPS
    return 'industry' if key in INDUSTRY_APPS else ('hr' if key in ('hrms', 'payroll', 'people') else 'business')


def _odoo_on():
    from .odoo import configured
    return configured()


def _support_state(acc):
    """v1.106.17 may the account raise ZEO Books support tickets now, and why not"""
    from . import support as SP
    ok, code, text = SP.account_entitlement(acc)
    return {'allowed': ok, 'code': code, 'reason': tr(text) if text else ''}


def account_json(acc, full=False, user=None):
    st = S.status_of(acc)
    out = {'id': acc.id, 'name': acc.name, 'owner_email': acc.owner_email, 'owner_name': acc.owner_name, 'owner_id': acc.owner_id, 'plan': plan_json(acc.plan),
           'contact_name': acc.contact_name, 'contact_phone': acc.contact_phone, 'country': acc.country,   # v1.67.2 (signup)
           'status': st['status'], 'read_only': st['read_only'], 'days_left': st['days_left'], 'until': st['until'],
           'state': acc.state, 'trial_ends': _iso(acc.trial_ends), 'renews_on': _iso(acc.renews_on), 'grace_days': acc.grace_days,
           'hosting': acc.hosting, 'hosting_label': acc.get_hosting_display(), 'created_at': acc.created_at.isoformat(),
           # v1.107.2 (QA 11/16) the life-cycle: read-only → suspended → the day the data is deleted; the app names
           'stage': st.get('stage', ''), 'locked': st.get('locked', False), 'delete_on': st.get('delete_on'),
           'read_only_until': st.get('read_only_until'), 'data_deleted': st.get('data_deleted'), 'app_titles': S.APP_TITLES}
    if full:
        labels = _db_labels(acc)
        out.update(trn=acc.trn, country=acc.country, notes=acc.notes, allowed_email_domain=acc.allowed_email_domain,
                   trial_companies=acc.trial_companies, trial_one=S._trial_one(acc),   # v1.105.7
                   support=acc.support, support_state=_support_state(acc),   # v1.106.17
                   extra_companies=acc.extra_companies, max_employees=acc.max_employees, max_users=acc.max_users, storage_gb=acc.storage_gb,
                   default_db=acc.db_alias, databases=databases_json(acc),
                   limits=S.limits(acc), usage=S.usage(acc), apps=S.apps_for(acc),
                   app_prices={l.app: float(l.price) for l in acc.apps.all() if l.price is not None},   # v1.106.16 (console QA) the price saved on Apps was never shown, and saving the row again wiped it
                   companies=[{'id': l.company_id, 'name': l.company.name, 'schema_name': l.company.schema_name, 'extra': l.extra,
                               'archived': l.archived, 'inactive': _life_state(l.company.schema_name) == 'inactive',   # v1.67.1 (companies)
                               'where': 'Own database' if l.db_alias else 'Shared cloud', 'db_alias': l.db_alias,   # v1.106.16 (console QA) these two were inside the comment above
                               'db_label': labels.get(l.db_alias, l.db_alias),
                               'apps': _apps_of(l.company.schema_name)} for l in S.company_links(acc, include_archived=True)],
                   invoices=[invoice_json(i) for i in acc.invoices.all()[:50]],
                   odoo=_odoo_on(),   # v1.28.0 invoices can go to Adept's Odoo
                   database=_account_db(acc),
                   history=[{'at': e.at.isoformat(), 'kind': e.kind, 'text': e.text, 'by': e.by.username if e.by else ''}
                            for e in acc.events.select_related('by')[:100]])
    return out


def _life_state(schema):
    from .lifecycle import state_of   # v1.67.1 (companies)
    return state_of(schema)


def _account_db(acc):
    """v1.24.0: the own database of the account, if any (v1.26.0: the default one)."""
    from . import owndb
    dbs = owndb.databases_of(acc)
    srv = dbs[0] if dbs else None
    return {'key': srv.key, 'name': srv.name, 'state': srv.state, 'note': srv.note[:300]} if srv else None


def _db_labels(acc):
    from .models import DatabaseServer
    return {d.key: (d.label if d.label and d.label != acc.name else d.name) for d in DatabaseServer.objects.filter(account=acc)}


def databases_json(acc, size=False):
    """v1.26.0: the own databases of an account with their companies, the default one first."""
    from . import owndb
    from . import lifecycle as L
    links = list(AccountCompany.objects.select_related('company').filter(account=acc).exclude(db_alias='')
                 .exclude(company__zeo_life__state='deleted'))   # v1.67.1 (companies) deleted companies are hidden
    out = []
    for d in owndb.databases_of(acc):
        j = server_json(d, size=size)
        j.update(default=d.key == acc.db_alias, copying=owndb.dup_running(d.key),
                 title=d.label if d.label and d.label != acc.name else d.name,
                 company_list=[{'id': l.company_id, 'name': l.company.name, 'archived': l.archived, 'moving': l.moving,
                                'inactive': L.state_of(l.company.schema_name) == 'inactive'}   # v1.67.1 (companies)
                               for l in links if l.db_alias == d.key],
                 inactive=bool(getattr(d, 'inactive', False)))
        out.append(j)
    return out


def _apps_of(schema):
    from django_tenants.utils import schema_context
    try:
        with schema_context(schema):
            from ZeoApps.services import APPS, is_active
            return [a[0] for a in APPS if is_active(a[0])]
    except Exception:
        return []


def invoice_json(i):
    return {'id': i.id, 'number': i.number, 'issued_on': _iso(i.issued_on), 'period_from': _iso(i.period_from), 'period_to': _iso(i.period_to),
            'amount': _num(i.amount), 'currency': i.currency, 'state': i.state, 'paid_on': _iso(i.paid_on), 'odoo_ref': i.odoo_ref, 'note': i.note,
            'odoo_state': i.odoo_state, 'pay_url': i.pay_url if i.state == 'unpaid' else '', 'in_odoo': bool(i.odoo_id)}


# ------------------------------------------------------------------ permissions

def _sample(d):
    """v1.106.5 the sample data chosen on the form: 'simple' | 'heavy' | '' (none)"""
    from DataTools.demo_jobs import sample_level
    return sample_level((d or {}).get('sample_data') or (d or {}).get('sample'))

class Base(APIView):
    permission_classes = [IsAuthenticated]

    def account(self, request, pk, owner=True):
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return None, Response({'detail': tr('Not found.')}, status=404)
        if S.is_platform_admin(request.user):
            return acc, None
        if owner and acc.owner_id != request.user.pk:
            return None, Response({'detail': tr('Only the account owner can do this.')}, status=403)
        if not owner and not request.user.tenants.filter(cloud__account=acc).exists() and acc.owner_id != request.user.pk:
            return None, Response({'detail': tr('Not found.')}, status=404)
        return acc, None


class ConsoleLogMixin:
    """v1.107.0 the console log: every change made in the console – who, what, when (passwords and files left out).
    v1.107.2 (QA 11/16) a mixin, so the console pages that are not ConsoleBase views (Deleted companies › Restore, Enterprise
    requests and licences) are logged too."""
    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        return console_log(request, response)


class ConsoleLogged:
    """v1.107.2 (QA 5/16 – history in the console): a console screen that does not stand on ConsoleBase (licences, deleted
    companies) writes the same console log line – before, issuing / revoking a licence and restoring a deleted company were missing."""
    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        return console_log(request, response)


def console_log(request, response):
    """v1.107.0 the console log line of a change (POST / PUT / PATCH / DELETE): who, what, when – passwords and files left out."""
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and getattr(request, 'user', None) is not None and request.user.is_authenticated \
            and S.is_platform_admin(request.user):   # v1.107.2 (QA 11/16) only the console's own administrators are logged
        try:
            from .models import ConsoleLog
            data = request.data if isinstance(getattr(request, 'data', None), dict) else {}
            safe = {k: (v if isinstance(v, (str, int, float, bool, type(None), list, dict)) else str(v))
                    for k, v in data.items() if not re.search(r'pass|secret|token|key$|iban|payout|logo', str(k), re.I)}
            summ = ' · '.join(f'{k}={str(v)[:40]}' for k, v in list(safe.items())[:6])
            ConsoleLog.objects.create(user=request.user, email=getattr(request.user, 'email', '')[:254], method=request.method,
                                      path=request.path[:300], status=getattr(response, 'status_code', 0) or 0, summary=summ[:500],
                                      data=json.loads(json.dumps(safe, default=str)))
        except Exception:   # noqa: BLE001 – the change itself stands
            log.exception('console log')
    return response


class ConsoleBase(ConsoleLogMixin, APIView):
    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not S.is_platform_admin(request.user):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied(tr('The control console is for Adept staff only.'))


# ------------------------------------------------------------------ company list (UserManagement.MyCompaniesView adds this)
def my_companies_extra(request, res):
    u = request.user
    res['cloud'] = S.cloud_on()
    if not res['cloud']:   # a customer's own server: the list stays as in 1.22.3
        res.update(platform_admin=False, accounts=[], notices=[])
        return res
    res['platform_admin'] = S.is_platform_admin(u)
    links = {l.company_id: l for l in AccountCompany.objects.select_related('account', 'account__plan')
             .filter(company_id__in=[c['id'] for c in res['companies']])}
    accounts = {}
    keep = []
    for c in res['companies']:
        l = links.get(c['id'])
        if l is None:
            c['account'] = None
            keep.append(c)
            continue
        acc = l.account
        st = S.status_of(acc)
        if st['blocked'] and not res['platform_admin']:
            continue   # cancelled: sign-in to its companies is closed
        own = acc.owner_id == u.pk
        c['account'] = acc.id
        c['extra'] = l.extra
        c['where'] = ('Own database' if l.db_alias else 'Shared cloud') if own or res['platform_admin'] else ''
        c['read_only'] = st['read_only']
        c['moving'] = l.moving   # v1.24.0
        keep.append(c)
        if acc.id not in accounts:
            ok, extra, msg = S.check_company_add(acc) if own else (False, False, '')
            accounts[acc.id] = {'id': acc.id, 'name': acc.name, 'role': 'owner' if own else 'member', 'plan': acc.plan.name,
                                'plan_code': acc.plan.code, 'status': st['status'], 'read_only': st['read_only'], 'days_left': st['days_left'],
                                'group_features': acc.plan.group_features, 'can_create': bool(own and ok), 'next_is_extra': bool(extra),
                                'create_note': msg, 'banner': S.banner_of(acc, owner=own),
                                'databases': _db_choices(acc) if own else []}   # v1.26.0
    res['companies'] = keep
    # own account first, then by name
    res['accounts'] = sorted(accounts.values(), key=lambda a: (a['role'] != 'owner', a['name'].lower()))
    owned = Account.objects.filter(owner=u).exclude(state='cancelled')
    for acc in owned:   # an owner whose account has no company yet still sees it
        if acc.id not in accounts:
            ok, extra, msg = S.check_company_add(acc)
            res['accounts'].insert(0, {'id': acc.id, 'name': acc.name, 'role': 'owner', 'plan': acc.plan.name, 'plan_code': acc.plan.code,
                                       'status': S.status_of(acc)['status'], 'read_only': False, 'days_left': None,
                                       'group_features': acc.plan.group_features, 'can_create': ok, 'next_is_extra': extra, 'create_note': msg,
                                       'banner': S.banner_of(acc, owner=True), 'databases': _db_choices(acc)})
    try:   # v1.107.0: a login of an approved partner sees the partner portal link
        from .models import Partner
        res['partner'] = Partner.objects.filter(users=u, state='approved').exists()
    except Exception:
        res['partner'] = False
    if S.cloud_on() and not u.is_superuser:
        res['can_create'] = False   # in ZEO Cloud a company is created in an account (owner) or by Adept
    if not (res.get('user') or {}).get('name'):   # logins have no name field: the owner name of the account
        own = Account.objects.filter(owner=u).exclude(owner_name='').first()
        if own:
            res['user']['name'] = own.owner_name
    res['notices'] = [{'id': n.id, 'text': n.text, 'at': n.at.isoformat()} for n in AccessNotice.objects.filter(user=u, seen=False)[:5]]


def _db_choices(acc):
    """v1.26.0: the ready own databases for the database picker on Create company (default first)."""
    from .models import DatabaseServer
    if acc.plan.hosting != 'own' and not S.trial_db(acc) and not DatabaseServer.objects.filter(account=acc, state='ready').exists():
        return []   # v1.106.16 a shared plan with databases made in its trial also chooses (the main database stays one of the choices)
    from . import owndb
    labels = _db_labels(acc)
    return [{'key': d.key, 'label': labels.get(d.key, d.name), 'default': d.key == acc.db_alias} for d in owndb.databases_of(acc) if d.state == 'ready']


def duplicate_check(u, src):
    """None = go on; a Response = refused."""
    if src is None or not S.cloud_on():
        return None
    link = AccountCompany.objects.select_related('account', 'account__plan').filter(company=src).first()
    if link is None:
        return None
    acc = link.account
    if acc.owner_id != u.pk and not S.is_platform_admin(u):
        return Response({'detail': tr('Only the account owner can duplicate a company.')}, status=403)
    if acc.state in ('trial', 'pending') and not S.is_platform_admin(u):   # v1.105.6: no copy during the trial
        from .approvals import TRIAL_COPY
        return Response({'detail': tr(TRIAL_COPY)}, status=409)
    ok, extra, msg = S.check_company_add(acc)
    if not ok:
        return Response({'detail': msg}, status=409)
    return None


def duplicate_request(u, src, name):
    """v1.105.6: None = copy now; a Response = sent to the console for approval"""
    if src is None or not S.cloud_on() or S.is_platform_admin(u):
        return None
    from . import approvals as AP
    link = AccountCompany.objects.select_related('account').filter(company=src).first()
    if link is None or not AP.approval_on():
        return None
    r = AP.make_request(link.account, 'duplicate_company', {'source_id': src.pk, 'source_name': src.name, 'name': name}, u)
    return Response({'pending': True, 'request': r.pk, 'message': tr('Your request is sent to Adept for approval. You will get an e-mail when the copy is ready.')}, status=202)


class NoticesSeenView(Base):
    def post(self, request):
        AccessNotice.objects.filter(user=request.user, seen=False).update(seen=True)
        return Response({'ok': True})


# ------------------------------------------------------------------ sign-up (public)
class SignupPlansView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        S.ensure_plans()
        from UserManagement.models import company as C
        return Response({'plans': [plan_json(p) for p in Plan.objects.filter(active=True)],
                         'apps': [{'key': k, 'title': t, 'description': d, 'needs': _needs(k), 'group': app_group(k),
                                   'group_label': APP_GROUP_LABELS[app_group(k)]} for k, t, d in APPS_INFO],
                         'core': _core_text(),   # v1.67.3 (apps)
                         'industries': [{'code': k, 'label': str(v)} for k, v in C.INDUSTRY_CHOICES],
                         'trial_days': 14, 'cloud': S.cloud_on(),
                         # v1.67.2 (signup): the country list (country master), UAE first by default; where to get help
                         'countries': _countries(), 'default_country': getattr(S.default_country(), 'pk', None),
                         'support_email': getattr(settings, 'ZEO_CLOUD_ADMIN_EMAIL', '') or '',
                         'support_phone': getattr(settings, 'ZEO_CLOUD_SUPPORT_PHONE', '') or '',
                         'expected': S.expected_seconds(), **_signup_rules()})


def _signup_rules():
    """v1.107.2 (QA 11/16) the terms and privacy links and whether the e-mail is confirmed with a code"""
    try:
        from .signupguard import conf
        c = conf()
        return {'terms_url': c.terms_url, 'privacy_url': c.privacy_url, 'verify_email': c.signup_verify_email}
    except Exception:   # noqa: BLE001
        return {'terms_url': '', 'privacy_url': '', 'verify_email': False}


def _needs(key):
    """v1.67.3 (apps) the apps an app needs (titles) – the sign-up and the console show them before the company is made."""
    try:
        from ZeoApps.services import BY_KEY, requires
        return [{'key': d, 'title': BY_KEY[d][2]} for d in requires(key)]
    except Exception:
        return []


def _core_text():
    try:
        from ZeoApps.services import CORE_TEXT
        return tr(CORE_TEXT)
    except Exception:
        return ''


def _countries():
    """v1.67.2 (signup) the active countries of the country master: id, name, code."""
    from Core.models import cntry_mstr
    return [{'id': c.pk, 'name': c.country_name, 'code': (c.country_code or '').upper()}
            for c in cntry_mstr.objects.filter(is_active=True).order_by('country_name')]


EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


class SignupView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if not S.cloud_on():
            return Response({'detail': tr('Sign-up is not available on this server.')}, status=404)
        ip = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR', '')).split(',')[0].strip()
        k = f'zeo:signup:{ip}'
        n = cache.get(k, 0)
        if n >= 5:
            return Response({'detail': tr('Too many sign-ups from this address. Try again in an hour.')}, status=429)
        d = request.data
        errs = {}
        company = ' '.join(str(d.get('company') or '').split())[:100]
        name = ' '.join(str(d.get('name') or '').split())[:150]
        email = str(d.get('email') or '').strip().lower()
        pw = str(d.get('password') or '')
        apps = [a for a in (d.get('apps') or []) if a in SIGNUP_KEYS]   # v1.67.3 (apps) HR can be chosen (or left out)
        plan = Plan.objects.filter(code=str(d.get('plan') or ''), active=True).first()
        if len(company) < 2:
            errs['company'] = tr('Enter the company name.')
        if not name:
            errs['name'] = tr('Enter your name.')
        if not EMAIL.match(email):
            errs['email'] = tr('Enter a valid e-mail address.')
        if plan is None:
            errs['plan'] = tr('Choose a plan.')
        if not apps:
            errs['apps'] = tr('Select at least one app.')
        # v1.67.2 (signup): contact person, contact number (UAE +971 or international) and country (country master, UAE by default)
        from Core.models import cntry_mstr
        from EmployeeProfile.validators import clean_contact_phone
        contact = ' '.join(str(d.get('contact_name') or '').split())[:150]
        country = None
        if d.get('country') not in (None, ''):
            try:
                country = cntry_mstr.objects.filter(pk=int(d.get('country')), is_active=True).first()
            except (TypeError, ValueError):
                country = None
            if country is None:
                errs['country'] = tr('Choose the country.')
        country = country or S.default_country()
        if len(contact) < 2:
            errs['contact_name'] = tr('Enter the contact person name.')
        phone = ''
        if not str(d.get('contact_phone') or '').strip():
            errs['contact_phone'] = tr('Enter the contact number.')
        else:
            try:
                phone = clean_contact_phone(d.get('contact_phone'), 'Contact number', (getattr(country, 'country_code', '') or 'AE'))
            except ValueError as e:
                errs['contact_phone'] = str(e)
        from UserManagement.models import CustomUser, company as C
        if email and CustomUser.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists():
            errs['email'] = tr('This e-mail already has a ZEO login. Sign in and create the company from your company list.')
        # v1.67.1 (companies): no server-wide name check for a new account – names are unique within one account only
        try:
            validate_password(pw)
        except DjValidationError as e:
            errs['password'] = ' '.join(str(m) for m in e.messages)
        # v1.107.2 (QA 11/16): a robot's hidden field, the terms and privacy policy, throw-away e-mail addresses, the e-mail confirmed
        from . import signupguard as SG
        sg = SG.conf()
        if str(d.get('website') or '').strip():
            return Response({'detail': tr('The sign-up could not be accepted.')}, status=400)
        if str(d.get('accept_terms') or '').lower() not in ('1', 'true', 'yes', 'on'):
            errs['accept_terms'] = tr('Accept the terms of service and the privacy policy to continue.')
        if sg.signup_block_disposable and 'email' not in errs and SG.disposable(email):
            errs['email'] = tr('Use a mailbox you keep – throw-away e-mail addresses are not accepted.')
        if errs:
            return Response({'detail': next(iter(errs.values())), 'errors': errs}, status=400)
        verified = False
        if sg.signup_verify_email:
            code = str(d.get('code') or '').strip()
            if not code:
                kc = f'zeo:signup:send:{ip}'
                if cache.get(kc, 0) >= 10:
                    return Response({'detail': tr('Too many sign-ups from this address. Try again in an hour.')}, status=429)
                cache.set(kc, cache.get(kc, 0) + 1, 3600)
                try:
                    sent = SG.send_code(email, company)
                except Exception:   # noqa: BLE001 – the mail server refused it
                    log.exception('sign-up code')
                    return Response({'detail': tr('The code could not be e-mailed. Check the address or try again in a few minutes.'),
                                     'errors': {'email': tr('The code could not be e-mailed.')}}, status=400)
                if not sent:
                    return Response({'detail': tr('A code was already sent 3 times this hour. Use the last code, or try again later.')}, status=429)
                return Response({'verify': True, 'email': email, 'minutes': SG.CODE_MIN,
                                 'message': tr('We sent a 6-digit code to {0}. Enter it to start the trial.', email)})
            why = SG.check_code(email, code)
            if why:
                return Response({'detail': tr(why), 'errors': {'code': tr(why)}}, status=400)
            verified = True
        cache.set(k, n + 1, 3600)
        user = CustomUser.objects.create_user(username=email, password=pw, email=email)
        acc = S.create_account(company, email, plan, by=None, owner=user, apps=apps, country=getattr(country, 'country_name', '') or 'United Arab Emirates')
        acc.owner_name = name
        acc.contact_name, acc.contact_phone = contact, phone   # v1.67.2 (signup)
        acc.console_flags = dict(acc.console_flags or {}, terms_accepted={   # v1.107.2 what was accepted, when and from where
            'at': timezone.now().isoformat(), 'ip': ip, 'terms_url': sg.terms_url, 'privacy_url': sg.privacy_url},
            email_verified=timezone.now().isoformat() if verified else None)
        acc.save(update_fields=['owner_name', 'contact_name', 'contact_phone', 'console_flags'])
        S.event(acc, 'account', f'Sign-up – contact {contact}, {phone}, {acc.country}', None)
        src = ''
        try:   # v1.107.0 Refer & Earn / Partner Program: the code of the link (?ref=) or typed on the form; a registered partner deal wins
            from . import programs
            src = programs.attach(acc, str(d.get('ref') or d.get('code') or '')[:30])
        except Exception:   # noqa: BLE001 – the sign-up goes on; Adept can link the referrer or partner in the console
            log.exception('referral code')
        try:   # v1.107.0 alert to Adept
            from . import alerts
            alerts.send('signup', f'New sign-up – {company}', f'Company: {company}\nPlan: {plan.name}\nApps: {", ".join(apps)}\n'
                        f'Owner: {name} <{email}>\nContact: {contact}, {phone}\nCountry: {acc.country}'
                        + (f'\nSource: {acc.partner.name if acc.partner_id else acc.referrer.name} ({acc.ref_code})' if src else '')
                        + '\n\nControl console › Customers.')
        except Exception:   # noqa: BLE001
            log.exception('sign-up alert')
        from . import approvals as AP
        if AP.approval_on():   # v1.105.6: the console approves first (lead check) – the login and the account wait, no company yet
            acc.state, acc.trial_ends = 'pending', None
            acc.save(update_fields=['state', 'trial_ends'])
            ind = str(d.get('industry') or 'OTH')[:10]
            r = AP.make_request(acc, 'signup', {'name': company, 'industry': ind, 'apps': apps, 'country_id': getattr(country, 'pk', None),
                                                'plan': plan.code, 'sample': _sample(d)}, user,
                                contact={'name': contact, 'phone': phone, 'email': email, 'country': acc.country, 'ip': ip,
                                         'agent': request.META.get('HTTP_USER_AGENT', '')[:200]})
            return Response({'pending': True, 'request': r.pk, 'account': acc.id, 'username': user.username,
                             'message': tr('We will check your request and activate your company shortly. '
                                           'You will get an e-mail as soon as it is ready.')}, status=202)
        job, schema = S.start_company(acc, company, str(d.get('industry') or 'OTH')[:10], apps, user,
                                      country_id=getattr(country, 'pk', None), signup=True, sample=_sample(d))   # v1.67.2 (signup) country, currency, pack
        return Response({'job': job, 'schema': schema, 'account': acc.id, 'username': user.username, 'expected': S.expected_seconds()}, status=202)


class JobView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, job):
        st = S.job_status(job)
        if not st:
            return Response({'detail': tr('Not found.')}, status=404)
        return Response({k: st.get(k) for k in ('state', 'step', 'step_no', 'steps', 'name', 'schema', 'company_id', 'error', 'failed',
                                                 'percent', 'detail', 'stages', 'elapsed', 'remaining',   # v1.62.1 progress
                                                 # v1.67.2 (signup): translatable texts, the usual seconds, stopped / slow / overdue, a retry
                                                 'step_t', 'step_p', 'detail_t', 'detail_p', 'started', 'expected', 'stalled', 'slow',
                                                 'overdue', 'retried', 'template_note')})


class JobRetryView(APIView):
    """v1.67.2 (signup) POST /cloud/api/jobs/<job>/retry/ – make the company of a sign-up again when its job failed or
    stopped (no beat for 90 s: the server was restarted). Only while the account has no company yet; at most 3 times."""
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, job):
        st = S.job_status(job)
        if not st or not st.get('signup') or not st.get('account'):
            return Response({'detail': tr('Not found.')}, status=404)
        if st.get('retried'):
            return Response({'job': st['retried'], 'schema': (S.job_status(st['retried']) or {}).get('schema')}, status=202)
        if st.get('state') == 'done':
            return Response({'detail': tr('The company is ready – sign in.')}, status=409)
        if st.get('state') == 'running' and not st.get('stalled'):
            return Response({'detail': tr('The company is still being created.')}, status=409)
        acc = Account.objects.filter(pk=st['account']).select_related('owner').first()
        if acc is None or acc.owner is None:
            return Response({'detail': tr('Not found.')}, status=404)
        if AccountCompany.objects.filter(account=acc).exists():
            return Response({'detail': tr('The company was created but not finished. Contact Adept and give the reference {0}.', job)}, status=409)
        k = f'zeo:signup:retry:{acc.pk}'
        n = cache.get(k, 0)
        if n >= 3:
            return Response({'detail': tr('It could not be created after 3 tries. Contact Adept and give the reference {0}.', job)}, status=429)
        cache.set(k, n + 1, 60 * 60 * 24)
        from django.db import connection
        from django_tenants.utils import schema_exists
        from UserManagement.models import company as C
        old = st.get('schema') or ''
        connection.set_schema_to_public()
        if old:   # a copy whose web process stopped may still run in PostgreSQL (and commit later): stop it first
            with connection.cursor() as cur:
                cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() "
                            "AND query ILIKE %s AND query LIKE %s", ['%clone_schema(%', f"%'{old}'%"])
        if old and schema_exists(old) and not C.objects.filter(schema_name=old).exists():   # left by this job, never registered
            with connection.cursor() as cur:
                cur.execute(f'DROP SCHEMA "{old}" CASCADE')
        req = st.get('req') or {}
        new, schema = S.start_company(acc, st.get('name') or acc.name, req.get('industry') or 'OTH', req.get('apps') or [], acc.owner,
                                      country_id=req.get('country_id'), signup=True, sample=req.get('sample') or '')
        S._job(job, retried=new, state='failed', error=st.get('error') or tr('The job stopped.'))
        S.event(acc, 'company', f'Sign-up company tried again (job {job} → {new})', None)
        return Response({'job': new, 'schema': schema}, status=202)


# ------------------------------------------------------------------ the open company: banner and licences
class StatusView(Base):
    def get(self, request):
        schema = request.GET.get('schema') or ''
        u = request.user
        link = S.link_of_schema(schema)
        out = {'cloud': S.cloud_on(), 'linked': False, 'platform_admin': S.is_platform_admin(u)}
        try:   # v1.28.0 Enterprise licence of this server (own installation with ZEO_EDITION=enterprise)
            from ZeoLicence import licence as LIC
            if LIC.edition_on():
                lst = LIC.current()
                out['licence'] = {'status': lst['status'], 'admin': bool(u.is_superuser), 'read_only': lst['read_only']}
                if u.is_superuser:   # v1.107.2 (QA 17, L-05) a newer ZEO version announced by Adept – shown to server administrators
                    from ZeoLicence.online import newer_version
                    out['licence']['update'] = newer_version()
                if lst['message'] and lst['status'] in ('expiring', 'grace', 'expired', 'evaluation', 'missing', 'not_yet'):
                    out['banner'] = {'kind': 'readonly' if lst['read_only'] else ('grace' if lst['status'] == 'grace' else 'trial'),
                                     'text': lst['message']}
                out['read_only'] = lst['read_only']
        except Exception:
            pass
        m = S.maintenance_notice()   # v1.107.2 (QA 11/16) a new version being rolled out – every user sees the notice
        if m:
            out['maintenance'] = m
        if link is None or not u.tenants.filter(schema_name=schema).exists() and not out['platform_admin']:
            return Response(out)
        acc = link.account
        own = acc.owner_id == u.pk
        st = S.status_of(acc)
        out.update(linked=True, owner=own, account={'id': acc.id, 'name': acc.name, 'plan': acc.plan.name, 'plan_code': acc.plan.code,
                                                    'group_features': acc.plan.group_features},
                   status=st['status'], read_only=st['read_only'], days_left=st['days_left'], until=st['until'],
                   banner=S.banner_of(acc, owner=own) or (S.db_banner(link.db_alias) if link.db_alias else None),   # v1.26.0
                   apps=S.apps_for(acc, schema), extra=link.extra)
        if link.db_alias and not out['read_only']:
            dst = S.db_status_of_key(link.db_alias)
            if dst and dst.get('read_only'):
                out['read_only'] = True
        try:   # v1.105.6: a test copy of a licensed company – its banner; read-only after its 14 days
            from .approvals import copy_banner, test_copy
            tc = test_copy(schema)
            if tc is not None:
                out['test_copy'] = {'until': tc['until'].isoformat(), 'days_left': tc['days_left'], 'expired': tc['expired'], 'of': tc['of']}
                out['banner'] = copy_banner(schema)
                if tc['expired']:
                    out['read_only'] = True
        except Exception:
            log.exception('test copy status')
        return Response(out)


# ------------------------------------------------------------------ owner
class SubscriptionView(Base):
    def get(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        out = account_json(acc, full=True)
        out['banner'] = S.banner_of(acc, owner=True)
        out['next_company'] = dict(zip(('ok', 'extra', 'note'), S.check_company_add(acc)))
        out.pop('notes', None)
        out.pop('app_prices', None)   # v1.106.16 Adept's own price list stays in the console
        return Response(out)


class AccountCompanyCreateView(Base):
    def post(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        admin = S.is_platform_admin(request.user)
        ok, extra, msg = S.check_company_add(acc, admin=admin)
        if not ok:
            return Response({'detail': msg}, status=409)
        d = request.data
        name = ' '.join(str(d.get('name') or '').split())[:100]
        if len(name) < 2:
            return Response({'detail': tr('Enter the company name.')}, status=400)
        from .lifecycle import name_clash   # v1.67.1 (companies) unique within the account / its owner only
        if name_clash(name, user=request.user if acc.owner_id == request.user.pk else None, account=acc) is not None:
            return Response({'detail': tr('A company with this name exists already.')}, status=400)
        apps = [a for a in (d.get('apps') or []) if a in SIGNUP_KEYS]   # v1.67.3 (apps) HR can be chosen (or left out)
        if not apps:
            return Response({'detail': tr('Select at least one app.')}, status=400)
        for a in apps:   # only licensed apps with a free place
            ok2, m2 = S.can_activate(acc, a, None)
            if not ok2:
                return Response({'detail': m2}, status=409)
        if extra and not S.is_platform_admin(request.user) and acc.extra_companies < len([l for l in S.company_links(acc) if l.extra]) + 1:
            acc.extra_companies = len([l for l in S.company_links(acc) if l.extra]) + 1   # the owner accepted the extra charge
            acc.save(update_fields=['extra_companies'])
            S.event(acc, 'extra', f'Extra company accepted by the owner – {name}', request.user)
        db, bad = _pick_db(acc, d.get('db'))
        if bad:
            return bad
        from . import approvals as AP
        if AP.approval_on() and not admin:   # v1.105.6: the console approves every new company
            if AP.pending(acc, 'company').filter(payload__name__iexact=name).exists():
                return Response({'detail': tr('This company is already waiting for approval.')}, status=409)
            r = AP.make_request(acc, 'company', {'name': name, 'industry': str(d.get('industry') or 'OTH')[:10], 'apps': apps,
                                                 'country_id': d.get('country'), 'db': db, 'sample': _sample(d)}, request.user)
            return Response({'pending': True, 'request': r.pk, 'message': tr('Your request is sent to Adept for approval. You will get an e-mail when the company is ready.')}, status=202)
        job, schema = S.start_company(acc, name, str(d.get('industry') or 'OTH')[:10], apps, request.user, extra=extra, country_id=d.get('country'), db=db,
                                      sample=_sample(d))
        return Response({'job': job, 'schema': schema, 'extra': extra, 'db': db or acc.db_alias}, status=202)


def _pick_db(acc, key):
    """v1.26.0: ('', None) = the default database; (key, None) = one of the account's ready databases; (_, Response) refused."""
    key = str(key or '').strip()
    if not key:
        return '', None
    from .models import DatabaseServer
    if not DatabaseServer.objects.filter(account=acc, key=key, state='ready').exists():
        return '', Response({'detail': tr('Choose one of the account\'s databases.')}, status=400)
    return key, None


# ------------------------------------------------------------------ v1.26.0 the owner's databases
def _can_dup(acc, src_key):
    n = len(S.company_links(acc))
    k = AccountCompany.objects.filter(account=acc, db_alias=src_key, archived=False).count()
    cap = S.limits(acc)['companies_cap']
    if cap is not None and n + k > cap:
        return tr('The copy adds {0} companies and your plan allows {1} (now {2}).', k, cap, n)
    return ''


class AccountDatabasesView(Base):
    """GET – the account's own databases; POST {label} – one more, empty database (Premium, within the plan)."""
    def get(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        ok, msg = S.check_database_add(acc)
        return Response({'databases': databases_json(acc, size=True), 'default': acc.db_alias, 'can_add': ok, 'add_note': msg,
                         'premium': acc.plan.hosting == 'own' or S.trial_db(acc), 'trial_db': S.trial_db(acc) and acc.plan.hosting != 'own',   # v1.106.16
                         'trial_days': S.DB_TRIAL_DAYS, 'currency': 'AED',
                         'database_price': _num(acc.plan.database_price), 'admin': S.is_platform_admin(request.user)})

    def post(self, request, pk):
        from . import owndb
        acc, err = self.account(request, pk)
        if err:
            return err
        ok, msg = S.check_database_add(acc)
        if not ok:
            return Response({'detail': msg}, status=409)
        label = ' '.join(str(request.data.get('label') or '').split())[:120]
        if len(label) < 2:
            return Response({'detail': tr('Give the database a name, for example Test or Group 2.')}, status=400)
        from . import approvals as AP
        if AP.approval_on() and not S.is_platform_admin(request.user):   # v1.105.6
            r = AP.make_request(acc, 'database', {'label': label}, request.user)
            return Response({'pending': True, 'request': r.pk, 'message': tr('Your request is sent to Adept for approval. You will get an e-mail when the database is ready.')}, status=202)
        if request.data.get('background'):   # v1.62.1: in the background – the screen polls db-jobs/<job>/ for the %
            try:
                job = owndb.start_create_db(acc, by=request.user, label=label)
            except owndb.MoveError as e:
                return Response({'detail': tr(str(e))}, status=409)
            return Response({'job': job}, status=202)
        try:
            srv = owndb.create_own_db(acc, by=request.user, new=True, label=label)
        except Exception as e:
            log.exception('new database')
            return Response({'detail': tr('The database could not be created: {0}', str(e)[:200])}, status=500)
        cache.delete(f'zeo:cloud:usage:{acc.pk}')
        return Response({'database': server_json(srv), 'databases': databases_json(acc)}, status=201)


class AccountDatabaseView(Base):
    """POST {action}: duplicate {label, suffix, neutralize} → {job}; default; rename {label}; remove (empty, not default).
    v1.67.1 (companies): inactive / active (not the default one); delete {confirm: the database name} – a backup of the whole
    database (downloaded), every company in it deleted, the database dropped after 30 days (restore: Adept).
    Adept only: paid {until, price} – the extra database is paid until a date; extend – 14 more trial days."""
    def post(self, request, pk, key):
        from . import owndb
        from .models import DatabaseServer
        acc, err = self.account(request, pk)
        if err:
            return err
        srv = DatabaseServer.objects.filter(account=acc, key=key).exclude(state='retired').first()
        if srv is None:
            return Response({'detail': tr('Not found.')}, status=404)
        a = request.data.get('action')
        label = ' '.join(str(request.data.get('label') or '').split())[:120]
        try:
            if a == 'duplicate':
                admin = S.is_platform_admin(request.user)
                if acc.state in ('trial', 'pending') and not admin:   # v1.105.6: no copy during the trial
                    from .approvals import TRIAL_COPY
                    return Response({'detail': tr(TRIAL_COPY)}, status=409)
                ok, msg = S.check_database_add(acc)
                if not ok:
                    return Response({'detail': msg}, status=409)
                m = _can_dup(acc, key)
                if m:
                    return Response({'detail': m}, status=409)
                lab = label or f'Copy of {srv.label or srv.name}'
                from . import approvals as AP
                if AP.approval_on() and not admin:
                    r = AP.make_request(acc, 'duplicate_db', {'key': key, 'label': lab, 'source_name': srv.label or srv.name,
                                                              'suffix': str(request.data.get('suffix') or '')}, request.user)
                    return Response({'pending': True, 'request': r.pk, 'message': tr('Your request is sent to Adept for approval. You will get an e-mail when the copy is ready.')}, status=202)
                # v1.105.6: a copy is always a neutralized test copy (14 days, then read-only)
                job = owndb.start_duplicate_db(acc, key, lab, by=request.user, neutralize=True, suffix=str(request.data.get('suffix') or ''))
                return Response({'job': job, 'test_copy_days': AP.conf().copy_trial_days}, status=202)
            if a == 'default':
                owndb.set_default_db(acc, key, by=request.user)
            elif a == 'rename':
                if len(label) < 2:
                    return Response({'detail': tr('Enter a name.')}, status=400)
                srv.label = label
                srv.save(update_fields=['label'])
            elif a == 'remove':
                owndb.remove_db(acc, key, by=request.user)
                cache.delete(f'zeo:cloud:usage:{acc.pk}')
            elif a in ('inactive', 'active', 'delete'):   # v1.67.1 (companies)
                from . import lifecycle as L
                try:
                    if a == 'delete':
                        r = L.delete_database(acc, key, request.user, request.data.get('confirm'))
                        return Response({'databases': databases_json(acc), 'default': Account.objects.get(pk=acc.pk).db_alias, 'deleted': True,
                                         'companies': r['companies'], 'file_name': r['file_name'],
                                         'download': f'/cloud/api/deleted-backups/{r["token"]}/' if r['token'] else '',
                                         'detail': (tr('The database {0} was deleted with its company. Its backup is downloading; the server keeps a copy too.', L.db_title(r['server']))
                                                    if len(r['companies']) == 1 else   # v1.106.16 (console QA) not "1 companies"
                                                    tr('The database {0} was deleted with {1} companies. Its backup is downloading; the server keeps a copy too.',
                                                       L.db_title(r['server']), len(r['companies'])))})
                    L.set_db_active(acc, key, a == 'active', by=request.user)
                except L.LifeError as e:
                    body = {'detail': e.message}
                    if e.extra.get('field'):
                        body[e.extra['field']] = [e.message]
                    return Response(body, status=e.status)
            elif a in ('paid', 'extend', 'price'):   # v1.26.0 the subscription of an extra database (Adept)
                if not S.is_platform_admin(request.user):
                    return Response({'detail': tr('Only Adept can change the subscription of a database – use Request upgrade.')}, status=403)
                if not srv.extra:
                    return Response({'detail': tr('This database is included in Premium.')}, status=409)
                if a == 'paid':
                    until = _d(request.data.get('until'))
                    if not until:
                        return Response({'detail': tr('Enter the date it is paid until.')}, status=400)
                    srv.paid_until = until
                    S.event(acc, 'database', f'Database {srv.label or srv.name} paid until {until}', request.user)
                elif a == 'extend':
                    base = max(srv.trial_ends or _zt_today(), _zt_today())
                    srv.trial_ends = base + timedelta(days=S.DB_TRIAL_DAYS)
                    S.event(acc, 'database', f'Database {srv.label or srv.name}: trial extended to {srv.trial_ends}', request.user)
                if 'price' in request.data:
                    v = request.data.get('price')
                    srv.price = None if v in (None, '') else v
                srv.save(update_fields=['paid_until', 'trial_ends', 'price'])
                owndb.forget_db(key)
            else:
                return Response({'detail': tr('Unknown action.')}, status=400)
        except owndb.MoveError as e:
            return Response({'detail': tr(str(e))}, status=409)
        return Response({'databases': databases_json(acc), 'default': Account.objects.get(pk=acc.pk).db_alias})


DB_JOB_FIELDS = ('state', 'step', 'source', 'target', 'label', 'companies', 'error', 'failed',
                 # v1.62.1 the progress (<z-job-progress>): %, what is being done now, the steps, time taken / left
                 'kind', 'key', 'name', 'percent', 'step_t', 'step_p', 'step_no', 'steps', 'detail', 'detail_t', 'detail_p',
                 'stages', 'started', 'ended', 'elapsed', 'remaining')


class DbJobView(Base):
    """GET – progress of a database job: a copy of a database, or (v1.62.1) a new database (owner of the account or Adept)."""
    def get(self, request, job):
        from . import owndb
        from ZeoApps.job_progress import with_elapsed
        st = owndb.dup_status(job) or owndb.db_job_status(job)
        if not st:
            return Response({'detail': tr('Not found.')}, status=404)
        acc, err = self.account(request, st.get('account') or 0)
        if err:
            return err
        st = with_elapsed(st)
        out = {k: st.get(k) for k in DB_JOB_FIELDS}
        out['companies'] = [{k: v for k, v in c.items() if k != 'size'} for c in (st.get('companies') or [])]
        if not out.get('kind'):
            out['kind'] = 'duplicate'
        return Response(out)


class AccountMovesView(Base):
    """GET – recent moves of the account; POST {company, db} – the owner moves a company between the account's own
    databases (to or from the shared cloud stays a plan change, done by Adept)."""
    def get(self, request, pk):
        from .models import MoveJob
        acc, err = self.account(request, pk)
        if err:
            return err
        return Response([move_json(j) for j in MoveJob.objects.filter(account=acc).select_related('company', 'created_by')[:30]])

    def post(self, request, pk):
        from . import owndb
        acc, err = self.account(request, pk)
        if err:
            return err
        link = AccountCompany.objects.select_related('company').filter(account=acc, company_id=request.data.get('company')).first()
        if link is None:
            return Response({'detail': tr('Not found.')}, status=404)
        db, bad = _pick_db(acc, request.data.get('db'))
        if bad:
            return bad
        if not db:
            return Response({'detail': tr('Choose the database.')}, status=400)
        if not link.db_alias:
            return Response({'detail': tr('This company is in the shared cloud – Adept moves it with the plan change.')}, status=409)
        try:
            job = owndb.start_move(link.company, db, by=request.user, account=acc)
        except owndb.MoveError as e:
            return Response({'detail': tr(str(e))}, status=409)
        S.event(acc, 'move', f'Move started – {link.company.name} to {db}', request.user, job=job.id)
        return Response(move_json(job), status=202)


class RequestView(Base):
    def post(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        text = str(request.data.get('text') or '').strip()[:400]
        what = str(request.data.get('what') or 'upgrade')[:40]
        if not text:
            return Response({'detail': tr('Write what you need.')}, status=400)
        S.event(acc, 'request', f'Request ({what}): {text}', request.user)
        if 'enterprise' in what.lower():   # v1.28.0: Enterprise is always through Adept – listed in console → Enterprise
            try:
                from ZeoLicence.models import EnterpriseRequest
                EnterpriseRequest.objects.create(company=acc.name, name=acc.owner_name or acc.owner_email, email=acc.owner_email,
                                                 country=acc.country, message=text, account=acc)
            except Exception:
                pass
        to = getattr(settings, 'ZEO_CLOUD_ADMIN_EMAIL', '') or ''
        if to:
            from django.core.mail import send_mail
            send_mail(f'ZEO Cloud request – {acc.name}', f'{acc.name} ({acc.owner_email}) asks: {what}\n\n{text}', None, [to], fail_silently=True)
        return Response({'ok': True})


class AccountExportView(Base):
    """v1.107.2 (QA 11/16) Account › Export all data (the owner; Adept): GET the files made (7 days) and whether one is being made;
    POST makes a new export of every company of the account (.zeoc – can be installed on the customer's own server)."""
    def get(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        from . import accountexport as AE
        return Response(AE.state(acc))

    def post(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        from . import accountexport as AE
        if not AE.start(acc, request.user):
            return Response(dict(AE.state(acc), detail=tr('An export is already being made.')), status=409)
        S.event(acc, 'export', 'Export of all data started', request.user)
        return Response(dict(AE.state(acc), detail=tr('The export is being made – each company becomes one file. This page shows them when they are ready.')), status=202)


class AccountExportFileView(APIView):
    """v1.107.2 GET /cloud/api/exports/<token>/ – one export file, for the account owner or Adept (7 days)"""
    permission_classes = [IsAuthenticated]

    def get(self, request, token):
        from django.http import FileResponse
        from . import accountexport as AE
        path, name, acc = AE.file_of(token)
        if path is None or not (acc.owner_id == request.user.pk or S.is_platform_admin(request.user)):
            return Response({'detail': tr('This download link has expired.')}, status=404)
        S.event(acc, 'export', f'Export file downloaded – {name}', request.user)
        return FileResponse(open(path, 'rb'), as_attachment=True, filename=name, content_type='application/octet-stream')


class SecurityView(Base):
    def get(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        return Response({'allowed_email_domain': acc.allowed_email_domain})

    def put(self, request, pk):
        acc, err = self.account(request, pk)
        if err:
            return err
        dom = str(request.data.get('allowed_email_domain') or '').strip().lower().lstrip('@')
        if dom and not S.VALID_DOMAIN.match(dom):
            return Response({'detail': tr('Enter a domain like sahragroup.ae.')}, status=400)
        if dom != acc.allowed_email_domain:
            S.event(acc, 'security', f'Only company e-mails: {"@" + dom if dom else "any e-mail"}', request.user)
        acc.allowed_email_domain = dom
        acc.save(update_fields=['allowed_email_domain'])
        return Response({'allowed_email_domain': dom})


# ------------------------------------------------------------------ Adept console
class ConsoleMeView(Base):
    def get(self, request):
        return Response({'platform_admin': S.is_platform_admin(request.user), 'cloud': S.cloud_on()})


class ConsoleCustomersView(ConsoleBase):
    def get(self, request):
        qs = Account.objects.select_related('plan').order_by('name')
        q = (request.GET.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(owner_email__icontains=q) | Q(companies__company__name__icontains=q)
                           | Q(contact_name__icontains=q) | Q(contact_phone__icontains=q)).distinct()   # v1.67.2 (signup)
        if request.GET.get('plan'):
            qs = qs.filter(plan__code=request.GET['plan'])
        rows = []
        for acc in qs[:500]:
            j = account_json(acc)
            j['usage'] = S.usage(acc)
            j['limits'] = S.limits(acc)
            rows.append(j)
        st = request.GET.get('status')
        if st:
            rows = [r for r in rows if r['status'] == st]
        if request.GET.get('renewal') == '30':
            soon = (_zt_today() + timedelta(days=30)).isoformat()
            rows = [r for r in rows if (r['renews_on'] or r['trial_ends'] or '9999') <= soon]
        counts = {}
        for r in rows:
            counts[r['status']] = counts.get(r['status'], 0) + 1
        return Response({'customers': rows, 'counts': counts, 'total': len(rows)})

    def post(self, request):
        d = request.data
        plan = Plan.objects.filter(code=str(d.get('plan') or '')).first()
        name = ' '.join(str(d.get('name') or '').split())
        email = str(d.get('owner_email') or '').strip().lower()
        if not name or plan is None or not EMAIL.match(email):
            return Response({'detail': tr('Enter the legal name, a valid owner e-mail and the plan.')}, status=400)
        bad = console_check(d, creating=True)   # v1.106.16 (console QA) checked before the owner's login is made (a refused account left a login behind)
        if bad:
            return Response({'detail': bad[1], 'errors': {bad[0]: bad[1]}}, status=400)
        from UserManagement.models import CustomUser
        owner = CustomUser.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).first()
        invited = False
        if owner is None:
            import secrets
            owner = CustomUser.objects.create_user(username=email, password=secrets.token_urlsafe(16), email=email, must_change_password=True)
            invited = True
        start = _d(d.get('start')) if d.get('start_mode') == 'paid' else None
        acc = S.create_account(name, email, plan, by=request.user, owner=owner, trial_days=_whole(d, 'trial_days', 14, 'Trial days', 1), trn=d.get('trn') or '',
                               country=d.get('country') or 'United Arab Emirates', apps=d.get('apps') or [],
                               limits={k: d.get(k) for k in ('max_employees', 'max_users', 'storage_gb')}, start=start)
        if d.get('owner_name'):
            acc.owner_name = str(d['owner_name'])[:150]
            acc.save(update_fields=['owner_name'])
        out = {'account': account_json(acc, full=True), 'invited': invited}
        comp = d.get('company') or {}
        if comp.get('name'):
            job, schema = S.start_company(acc, comp['name'], comp.get('industry') or 'OTH', d.get('apps') or [], request.user, grant_creator=False,
                                          sample=_sample(comp) or _sample(d))
            out.update(job=job, schema=schema)
        if invited:
            _invite(owner, acc)
        return Response(out, status=201)



# v1.106.16 (console QA) the console's account fields checked before anything is saved: numbers, the e-mail domain, the TRN, the plan
_CONSOLE_NUM = {'max_employees': 'Employees', 'max_users': 'Users', 'storage_gb': 'Storage (GB)', 'grace_days': 'Grace period (days)',
                'extra_companies': 'Extra companies paid'}


def console_check(d, creating=False):
    """None when the values are fine, else (field, message)."""
    import re as _re
    if 'name' in d and not ' '.join(str(d.get('name') or '').split()):
        return 'name', tr('Enter the legal name.')
    for f, lab in _CONSOLE_NUM.items():
        v = d.get(f)
        if v in (None, ''):
            continue
        try:
            n = int(str(v).strip())
            if str(n) != str(v).strip().lstrip('+') or n < 0:
                raise ValueError
        except (TypeError, ValueError):
            return f, tr('{0}: enter a whole number, 0 or more.', tr(lab))
        if n > 1000000:
            return f, tr('{0}: the number is too large.', tr(lab))
    dom = str(d.get('allowed_email_domain') or '').strip().lstrip('@').lower()
    if dom and not _re.fullmatch(r'(?=.{3,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', dom):
        return 'allowed_email_domain', tr('Only company e-mails: enter a domain such as company.ae.')
    trn = _re.sub(r'[\s-]', '', str(d.get('trn') or ''))
    if trn and (not _re.fullmatch(r'[A-Za-z0-9./]+', trn) or not _re.search(r'\d', trn) or (trn.isdigit() and len(trn) != 15)):
        return 'trn', tr('TRN: a UAE TRN has 15 digits (a foreign tax number may have letters).')
    if 'plan' in d:
        p = Plan.objects.filter(code=str(d.get('plan') or '')).first()
        if p is not None and p.hosting == 'enterprise':
            return 'plan', tr('Enterprise runs on the client\'s own servers – it is not a ZEO Cloud plan. Issue a licence in Console › Enterprise.')
    if creating and d.get('start_mode') == 'paid':
        s = _d(d.get('start'))
        if s is None:
            return 'start', tr('Renews on: enter the renewal date of the paid account.')
        if s < _zt_today():
            return 'start', tr('Renews on: the date is in the past.')
    return None

def _invite(user, acc):
    """E-mail the new owner how to set a password (the reset-password flow of the sign-in page)."""
    try:
        from django.core.mail import send_mail
        send_mail(tr('Your ZEO account {0}', acc.name),
                  tr('Adept created the ZEO account {0} for you. Open ZEO, choose "Forgot password" and enter {1} to set your password.', acc.name, user.email),
                  None, [user.email], fail_silently=True)
    except Exception:
        log.exception('invite')


class ConsoleCustomerView(ConsoleBase):
    FIELDS = ('name', 'trn', 'country', 'notes', 'grace_days', 'extra_companies', 'max_employees', 'max_users', 'storage_gb', 'allowed_email_domain',
              'contact_name', 'contact_phone',   # v1.67.2 (signup)
              'trial_companies',   # v1.105.7 several companies during the trial: '' console default / many / one
              'support')   # v1.106.17 support tickets: '' follow the plan / allow / block

    def get(self, request, pk):
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        return Response(account_json(acc, full=True))

    def patch(self, request, pk):
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        d = request.data
        changes = []
        bad = console_check(d)   # v1.106.16 (console QA) numbers, domain, TRN and plan checked with a plain message
        if bad:
            return Response({'detail': bad[1], 'errors': {bad[0]: bad[1]}}, status=400)
        if d.get('contact_phone'):   # v1.67.2 (signup) the same check as the sign-up
            from EmployeeProfile.validators import clean_contact_phone
            from Core.models import cntry_mstr
            cc = getattr(cntry_mstr.objects.filter(country_name__iexact=d.get('country') or acc.country).first(), 'country_code', '') or 'AE'
            try:
                d = dict(d.items())
                d['contact_phone'] = clean_contact_phone(d['contact_phone'], 'Contact number', cc)
            except ValueError as e:
                return Response({'detail': str(e), 'errors': {'contact_phone': str(e)}}, status=400)
        for f in self.FIELDS:
            if f in d:
                v = d[f]
                if f in ('max_employees', 'max_users', 'storage_gb'):
                    v = _whole(d, f, None, LIMIT_LABELS[f])
                elif f in ('grace_days', 'extra_companies'):
                    v = _whole(d, f, 0, LIMIT_LABELS[f])
                if getattr(acc, f) != v:
                    changes.append(f'{f}: {getattr(acc, f)} → {v}')
                    setattr(acc, f, v)
        for f in ('renews_on', 'trial_ends'):
            if f in d:
                v = _d(d[f])
                if getattr(acc, f) != v:
                    changes.append(f'{f}: {getattr(acc, f)} → {v}')
                    setattr(acc, f, v)
        if 'plan' in d:   # same hosting only – a change between shared and own database goes through Change plan (moves)
            p = Plan.objects.filter(code=d['plan']).first()
            if p and p.id != acc.plan_id:
                if p.hosting != acc.plan.hosting and acc.companies.exists():
                    return Response({'detail': tr('This plan change moves companies between the shared cloud and an own database – use Change plan.')}, status=409)
                n = len(S.company_links(acc))
                if p.max_companies is not None and n > p.max_companies:
                    return Response({'detail': tr('Blocked: the account has {0} companies and {1} allows {2}.', n, p.name, p.max_companies)}, status=409)
                changes.append(f'plan: {acc.plan.name} → {p.name}')
                acc.plan, acc.hosting = p, p.hosting
        acc.save()
        if changes:
            S.event(acc, 'change', '; '.join(changes)[:500], request.user)
        cache.delete(f'zeo:cloud:usage:{acc.pk}')
        return Response(account_json(acc, full=True))


class ConsoleActionView(ConsoleBase):
    def post(self, request, pk):
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        a = request.data.get('action')
        if a == 'suspend':
            acc.state = 'suspended'
            text = 'Suspended (read-only)'
        elif a == 'reactivate':
            was_trial = acc.state == 'trial'
            acc.state = 'active'
            if not acc.renews_on or acc.renews_on < _zt_today():
                acc.renews_on = _zt_today() + timedelta(days=_whole(request.data, 'days', 30, 'Days', 1))
            text = f'Reactivated until {acc.renews_on}'
            # v1.107.10 (QA 11 as a user) an ended trial shows only Reactivate: its trial apps become the paid ones, as with Activate –
            # left as trials they stopped on the old trial day although the account was active
            if was_trial and acc.apps.filter(trial=True).update(trial=False, valid_until=None):
                text += '; trial apps now part of the subscription'
        elif a == 'cancel':
            acc.state = 'cancelled'
            keep = S.life_days()['cancelled']   # v1.107.2 (QA 11/16) the stated days, then the data is deleted by the daily job
            acc.console_flags = dict(acc.console_flags or {}, cancelled_on=_zt_today().isoformat())
            text = f'Cancelled – data kept {keep} days (until {_zt_today() + timedelta(days=keep)}), then deleted'
        elif a == 'extend':
            to = _d(request.data.get('until'))
            if acc.state == 'trial':
                acc.trial_ends = to or (acc.trial_ends or _zt_today()) + timedelta(days=_whole(request.data, 'days', 14, 'Days', 1))
                text = f'Trial extended to {acc.trial_ends}'
            else:
                acc.renews_on = to or (acc.renews_on or _zt_today()) + timedelta(days=_whole(request.data, 'days', 30, 'Days', 1))
                text = f'Renewal extended to {acc.renews_on}'
        elif a == 'activate':   # trial → active without an invoice (Adept's decision)
            acc.state = 'active'
            acc.renews_on = _d(request.data.get('until')) or _zt_today() + timedelta(days=365)
            acc.apps.filter(trial=True).update(trial=False, valid_until=None)
            text = f'Activated until {acc.renews_on}'
        else:
            return Response({'detail': tr('Unknown action.')}, status=400)
        if a in ('reactivate', 'activate'):   # v1.107.2 (QA 11/16) reactivation restores what the end of the subscription deleted
            flags = dict(acc.console_flags or {})
            back = []
            if flags.get('data_deleted'):
                from .lifecycle import restore_account_data
                back = restore_account_data(acc, by=request.user)
            for k in ('cancelled_on', 'data_deleted', 'deleted_companies'):
                flags.pop(k, None)
            acc.console_flags = flags
            if back:
                text += f'; companies restored: {", ".join(back)}'
        acc.save()
        S.event(acc, a, text, request.user)
        for l in S.company_links(acc, include_archived=True):
            S.forget(l.company.schema_name)
        return Response(account_json(acc, full=True))


class ConsoleAppsView(ConsoleBase):
    def put(self, request, pk):
        acc = Account.objects.filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        d = request.data
        app = d.get('app')
        if app not in APP_KEYS:
            return Response({'detail': tr('Unknown app.')}, status=400)
        # v1.106.16 (console QA) whole numbers and a price of 0 or more, with a plain message (a letter answered 500)
        for f, lab in (('companies', 'Companies'), ('users', 'Users')):
            v = d.get(f)
            if v not in (None, '') and not (str(v).strip().isdigit() and int(str(v).strip()) >= 1):
                return Response({'detail': tr('{0}: enter a whole number, 1 or more (empty = no limit).', tr(lab)), 'errors': {f: 'number'}}, status=400)
        if d.get('price') not in (None, ''):
            try:
                if float(d['price']) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                return Response({'detail': tr('Price: enter an amount, 0 or more.'), 'errors': {'price': 'number'}}, status=400)
        if d.get('valid_until') not in (None, '') and _d(d.get('valid_until')) is None:
            return Response({'detail': tr('Valid until: enter a date.'), 'errors': {'valid_until': 'date'}}, status=400)
        lic = AppLicence.objects.filter(account=acc, app=app).first() or AppLicence(account=acc, app=app)
        lic.licensed = bool(d.get('licensed', True))
        lic.trial = bool(d.get('trial', False))
        lic.companies = _whole(d, 'companies', None, 'Companies', 1)
        lic.users = _whole(d, 'users', None, 'Users', 1)
        lic.valid_until = _d(d.get('valid_until'))
        if lic.trial and not lic.valid_until:
            lic.valid_until = _zt_today() + timedelta(days=_whole(d, 'trial_days', 30, 'Trial days', 1))
        lic.price = d.get('price') if d.get('price') not in (None, '') else None
        if lic.price is not None:   # v1.106.13 (QA 11) a word in the price gave a server error
            from decimal import Decimal, InvalidOperation
            try:
                lic.price = Decimal(str(lic.price).replace(',', '').strip())
                bad = lic.price < 0 or not lic.price.is_finite()
            except (InvalidOperation, ValueError):
                bad = True
            if bad:
                return Response({'detail': tr('Price: enter an amount of 0 or more.'), 'price': tr('Enter an amount.')}, status=400)
        lic.save()
        S.event(acc, 'app', f'{S.APP_TITLES.get(app, app)}: ' + ('not licensed' if not lic.licensed else
                ('trial until ' + str(lic.valid_until) if lic.trial else 'licensed') + (f', {lic.companies} companies' if lic.companies else ', all companies')
                + (f', {lic.users} users' if lic.users else '')), request.user)
        cache.delete_many([f'zeo:cloud:lic:{acc.pk}:{app}'])
        return Response(account_json(acc, full=True))


class ConsoleInvoicesView(ConsoleBase):
    def post(self, request, pk):
        acc = Account.objects.filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        d = request.data
        num = str(d.get('number') or '').strip()
        if not num and d.get('to_odoo'):   # v1.28.0 made in Odoo: Odoo gives the number; ZEO keeps its own reference
            num = f'ZEO-{acc.pk}-{acc.invoices.count() + 1:03d}'
        if not num:
            return Response({'detail': tr('Enter the invoice number (from Odoo).')}, status=400)
        # v1.106.16 (console QA) amount, currency, period and a number used twice checked with a plain message
        def no(field, text):
            return Response({'detail': text, 'errors': {field: text}}, status=400)
        try:
            from decimal import Decimal, InvalidOperation
            amount = Decimal(str(d.get('amount') if d.get('amount') not in (None, '') else '0'))
            if amount < 0 or amount > Decimal('9999999999'):
                raise InvalidOperation
        except (InvalidOperation, ValueError, TypeError):
            return no('amount', tr('Amount: enter an amount, 0 or more.'))
        cur = str(d.get('currency') or 'AED').strip().upper()
        if not re.fullmatch(r'[A-Z]{3}', cur):
            return no('currency', tr('Currency: enter the 3-letter code, e.g. AED.'))
        p_from, p_to = _d(d.get('period_from')), _d(d.get('period_to'))
        if d.get('period_from') and p_from is None or d.get('period_to') and p_to is None:
            return no('period_to', tr('Period: enter the dates.'))
        if p_from and p_to and p_to < p_from:
            return no('period_to', tr('Period to: the end is before the start.'))
        if Invoice.objects.filter(number__iexact=num[:40]).exists():
            return no('number', tr('Invoice {0} is already in the console.', num[:40]))
        inv = Invoice.objects.create(account=acc, number=num[:40], amount=amount, currency=cur,
                                     period_from=p_from, period_to=p_to, odoo_ref=str(d.get('odoo_ref') or '')[:60],
                                     note=str(d.get('note') or '')[:255])
        S.event(acc, 'invoice', f'Invoice {inv.number} added ({inv.amount} {inv.currency})', request.user)
        if d.get('paid'):
            S.mark_paid(inv, request.user)
        elif d.get('to_odoo'):   # v1.28.0 straight to Odoo (posted, payment link for the owner)
            from . import odoo
            try:
                odoo.push_invoice(inv, request.user)
            except odoo.OdooError as e:
                return Response(dict(account_json(Account.objects.get(pk=acc.pk), full=True), warning=str(e)), status=201)
        return Response(account_json(Account.objects.get(pk=acc.pk), full=True), status=201)


class ConsoleInvoiceOdooView(ConsoleBase):
    """v1.28.0 – POST {action: push | sync}: send the invoice to Adept's Odoo (posted, with the online payment link) or
    read its payment state from there (paid in Odoo → paid here)."""
    def post(self, request, pk):
        from . import odoo
        inv = Invoice.objects.select_related('account', 'account__plan').filter(pk=pk).first()
        if inv is None:
            return Response({'detail': tr('Not found.')}, status=404)
        try:
            if request.data.get('action') == 'push':
                odoo.push_invoice(inv, request.user)
            else:
                odoo.sync_invoice(inv, request.user)
        except odoo.OdooError as e:
            return Response({'detail': str(e)}, status=400)
        return Response(account_json(Account.objects.get(pk=inv.account_id), full=True))


class ConsoleInvoicePaidView(ConsoleBase):
    def post(self, request, pk):
        inv = Invoice.objects.select_related('account').filter(pk=pk).first()
        if inv is None:
            return Response({'detail': tr('Not found.')}, status=404)
        acc = S.mark_paid(inv, request.user)
        for l in S.company_links(acc, include_archived=True):
            S.forget(l.company.schema_name)
        return Response(account_json(Account.objects.get(pk=acc.pk), full=True))


class ConsoleCompaniesView(ConsoleBase):
    """POST {name, industry, apps} – Adept creates a company for the account; POST {link: company_id} – link an existing one."""
    def post(self, request, pk):
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        d = request.data
        if d.get('link'):
            from UserManagement.models import company as C
            comp = C.objects.filter(pk=d['link']).first()
            if comp is None or AccountCompany.objects.filter(company=comp).exists():
                return Response({'detail': tr('This company is already in an account.')}, status=409)
            ok, extra, msg = S.check_company_add(acc)
            AccountCompany.objects.create(company=comp, account=acc, extra=extra)
            if acc.owner:
                S.grant_admin(acc.owner, comp)
            S.forget(comp.schema_name)
            S.event(acc, 'company', f'Existing company linked – {comp.name}', request.user)
            return Response(account_json(acc, full=True))
        if d.get('archive') is not None:
            l = AccountCompany.objects.filter(account=acc, company_id=d.get('company')).first()
            if l is None:
                return Response({'detail': tr('Not found.')}, status=404)
            l.archived = bool(d['archive'])
            l.save(update_fields=['archived'])
            S.event(acc, 'company', f'{"Archived" if l.archived else "Restored"} – {l.company.name}', request.user)
            try:   # v1.67.1 (companies): aligned – an archived company is also inactive (closed, hidden); restored = active
                from . import lifecycle as L
                if L.state_of(l.company.schema_name) != 'deleted':
                    L.set_active(l.company, not l.archived, request.user, via='archived in the console' if l.archived else 'restored in the console')
            except Exception:
                log.exception('archive → inactive')
            return Response(account_json(acc, full=True))
        ok, extra, msg = S.check_company_add(acc, admin=True)   # v1.105.6: Adept may add a company to a trial
        if not ok:
            return Response({'detail': msg}, status=409)
        name = ' '.join(str(d.get('name') or '').split())[:100]
        if len(name) < 2:
            return Response({'detail': tr('Enter the company name.')}, status=400)
        from .lifecycle import name_clash   # v1.67.1 (companies) unique within the account
        if name_clash(name, account=acc) is not None:
            return Response({'detail': tr('A company with this name exists already.')}, status=400)
        db, bad = _pick_db(acc, d.get('db'))
        if bad:
            return bad
        job, schema = S.start_company(acc, name, d.get('industry') or 'OTH', d.get('apps') or [], request.user, extra=extra, grant_creator=False, db=db,
                                      sample=_sample(d))
        return Response({'job': job, 'schema': schema, 'extra': extra}, status=202)


class ConsoleUnlinkedView(ConsoleBase):
    def get(self, request):
        from UserManagement.models import company as C
        qs = C.objects.exclude(schema_name__in=('public', S.TEMPLATE)).exclude(cloud__isnull=False).order_by('name')
        return Response([{'id': c.id, 'name': c.name, 'schema_name': c.schema_name} for c in qs[:500]])


class ConsolePlansView(ConsoleBase):
    def get(self, request):
        S.ensure_plans()
        return Response({'plans': [plan_json(p) for p in Plan.objects.all()]})

    def put(self, request):
        d = request.data
        p = Plan.objects.filter(code=d.get('code')).first()
        if p is None:
            return Response({'detail': tr('Not found.')}, status=404)
        # v1.106.16 (console QA) whole numbers / amounts of 0 or more, at least 1 included company and not more than the cap – a plain message
        labels = {'included_companies': ('Included companies', 1, True), 'max_companies': ('Company cap', 1, True), 'max_employees': ('Employees', 0, True),
                  'max_users': ('Users', 0, True), 'storage_gb': ('Storage GB', 0, True), 'price_year': ('Price / year', 0, False),
                  'extra_company_price': ('Extra company', 0, False), 'app_price': ('App / company', 0, False), 'database_price': ('Extra database / year', 0, False)}
        vals = {}
        for f, (lab, low, whole) in labels.items():
            if f not in d or d[f] in ('', None):
                continue
            try:
                from decimal import Decimal
                x = Decimal(str(d[f]).strip())
                if x < low or (whole and x != int(x)) or x > 10 ** 9:
                    raise ValueError
                vals[f] = int(x) if whole else x
            except Exception:   # noqa: BLE001
                need = (tr('a whole number, {0} or more', low) if whole else tr('an amount, 0 or more'))
                return Response({'detail': tr('{0}: enter {1}.', tr(lab), need), 'errors': {f: need}}, status=400)
        if 'included_companies' in d and d['included_companies'] in ('', None):
            return Response({'detail': tr('Included companies: enter a whole number, 1 or more.')}, status=400)
        inc = vals.get('included_companies', p.included_companies)
        cap = vals['max_companies'] if 'max_companies' in vals else (None if 'max_companies' in d else p.max_companies)
        if cap is not None and inc is not None and inc > cap:
            return Response({'detail': tr('Included companies ({0}) cannot be more than the company cap ({1}).', inc, cap)}, status=400)
        if 'name' in d and not str(d.get('name') or '').strip():
            return Response({'detail': tr('Enter the plan name.')}, status=400)
        for f in ('name', 'included_companies', 'max_companies', 'max_employees', 'max_users', 'storage_gb', 'price_year', 'extra_company_price', 'app_price', 'database_price'):
            if f in d:
                v = vals.get(f, d[f]) if f != 'name' else str(d[f]).strip()[:60]
                setattr(p, f, None if v in ('', None) else v)
        for f in ('extra_companies', 'group_features', 'active', 'support_included'):   # v1.106.17 support_included
            if f in d:
                setattr(p, f, bool(d[f]))
        if 'support_sla' in d:   # v1.106.17 SLA policy name in the support company
            p.support_sla = str(d.get('support_sla') or '').strip()[:100]
        p.save()
        return Response({'plans': [plan_json(x) for x in Plan.objects.all()]})


# ------------------------------------------------------------------ v1.24.0 own databases and the Move tool (console)
def move_json(j):
    return {'id': j.id, 'schema': j.schema, 'company': j.company.name if j.company else j.schema, 'company_id': j.company_id,
            'source': j.source, 'target': j.target, 'from': 'Own database' if j.source else 'Shared cloud', 'to': 'Own database' if j.target else 'Shared cloud',
            'from_label': _srv_label(j.source), 'to_label': _srv_label(j.target),
            'state': j.state, 'step': j.step, 'tables': j.tables, 'rows': j.rows, 'old_copy': j.old_copy,
            'keep_until': _iso(j.keep_until), 'error': j.error, 'log': j.log,
            'started_at': j.started_at.isoformat() if j.started_at else None,
            'finished_at': j.finished_at.isoformat() if j.finished_at else None,
            'by': j.created_by.username if j.created_by else '', 'can_back': j.state == 'done' and bool(j.company_id) and _still_there(j),
            **_move_progress(j)}


def _still_there(j):
    """v1.106.16 (console QA) Move back only on the company's last move: a company moved again since would be sent to a place it left two moves ago."""
    now = AccountCompany.objects.filter(company_id=j.company_id).values_list('db_alias', flat=True).first()
    return (now or '') == (j.target or '')


def _move_progress(j):
    """v1.62.1: the % and steps of a move (kept in the cache by owndb.run_move) for <z-job-progress>."""
    from . import owndb
    p = owndb.move_progress(j.id) or {}
    out = {k: p.get(k) for k in ('percent', 'step_t', 'step_p', 'detail', 'detail_t', 'detail_p', 'stages', 'elapsed', 'remaining')
           if p.get(k) is not None}
    if j.state in ('done', 'rolled_back'):
        out['percent'] = 100
    out.setdefault('percent', 0)
    if j.state == 'waiting':
        out.setdefault('step_t', 'Waiting')
    return out


def _srv_label(key):
    if not key:
        return ''
    from .models import DatabaseServer
    d = DatabaseServer.objects.filter(key=key).select_related('account').first()
    if d is None:
        return key
    return d.label if d.label and (not d.account or d.label != d.account.name) else d.name


def _db_size(srv):
    from . import owndb
    try:
        with owndb.conn(srv.key).cursor() as cur:
            cur.execute('SELECT pg_database_size(current_database())')
            return round(cur.fetchone()[0] / 1024 / 1024, 1)
    except Exception:
        return None


def server_json(srv, size=False):
    return {'key': srv.key, 'name': srv.name, 'label': srv.label, 'host': srv.host or '(main server)', 'state': srv.state,
            'account': srv.account.name if srv.account else '', 'account_id': srv.account_id, 'note': srv.note[:300],
            'companies': AccountCompany.objects.filter(db_alias=srv.key).count(), 'created_at': srv.created_at.isoformat(),
            'size_mb': _db_size(srv) if size and srv.state == 'ready' else None,
            # v1.26.0 the subscription of the database: included with Premium, or an extra one (trial / paid until)
            'extra': srv.extra, 'trial_ends': _iso(srv.trial_ends), 'paid_until': _iso(srv.paid_until),
            'price': S.db_price(srv) if srv.extra else None, 'sub': S.db_status(srv)}


class ConsoleDatabasesView(ConsoleBase):
    def get(self, request):
        from .models import DatabaseServer
        from django.db import connections
        main = connections['control'].settings_dict['NAME']
        with connections['control'].cursor() as cur:
            cur.execute('SELECT pg_database_size(current_database())')
            main_mb = round(cur.fetchone()[0] / 1024 / 1024, 1)
        # v1.106.16 (console QA) every company in the main database – the companies without an account live there too (they were not counted)
        from UserManagement.models import company as _Co
        elsewhere = AccountCompany.objects.exclude(db_alias='').values('company_id')
        shared = _Co.objects.exclude(schema_name='public').exclude(schema_name__startswith='zeo_template').exclude(pk__in=elsewhere).count()
        return Response({'main': {'name': main, 'size_mb': main_mb, 'companies': shared},
                         'databases': [server_json(s, size=True) for s in DatabaseServer.objects.select_related('account')]})


class ConsoleMovesView(ConsoleBase):
    """GET – moves of the account; POST {company, to: 'own'|'shared'} – move one company."""
    def get(self, request, pk):
        from .models import MoveJob
        return Response([move_json(j) for j in MoveJob.objects.filter(account_id=pk).select_related('company', 'created_by')[:50]])

    def post(self, request, pk):
        from . import owndb
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        link = AccountCompany.objects.select_related('company').filter(account=acc, company_id=request.data.get('company')).first()
        if link is None:
            return Response({'detail': tr('Not found.')}, status=404)
        to = request.data.get('to')
        try:
            if to == 'own':
                if acc.plan.hosting != 'own':
                    return Response({'detail': tr('Own databases are part of Premium – change the plan first.')}, status=409)
                db, bad = _pick_db(acc, request.data.get('db'))   # v1.26.0: one of several own databases
                if bad:
                    return bad
                target = db or owndb.create_own_db(acc, by=request.user).key
            elif to == 'shared':
                target = ''
            else:
                return Response({'detail': tr('Choose where the company goes.')}, status=400)
            job = owndb.start_move(link.company, target, by=request.user, account=acc)
        except owndb.MoveError as e:
            return Response({'detail': tr(str(e))}, status=409)
        S.event(acc, 'move', f'Move started – {link.company.name} to {target or "the shared cloud"}', request.user, job=job.id)
        return Response(move_json(job), status=202)


class ConsoleImportView(ConsoleBase):
    """v1.106.18 – POST (multipart: file, to = shared / own / <own database key>, schema, name, check) – bring a company exported
    from an on-premise ZEO server (zeo_export_company) into this customer's account. check=1: what would happen, nothing changed.
    Otherwise the import runs in the background: 202 {job}; GET api/console/imports/<job>/ for its progress."""
    def post(self, request, pk):
        import os
        import tempfile
        from . import onprem
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        up = request.FILES.get('file')
        if up is None:
            return Response({'detail': tr('Choose the export file (.zeoc) made with zeo_export_company on the on-premise server.')}, status=400)
        folder = os.path.join(getattr(settings, 'ZEO_IMPORT_DIR', '') or tempfile.gettempdir(), 'zeo-imports')
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd, path = tempfile.mkstemp(suffix='.zeoc', dir=folder)
        with os.fdopen(fd, 'wb') as fh:
            for chunk in up.chunks():
                fh.write(chunk)
        to = str(request.data.get('to') or 'shared')
        schema = str(request.data.get('schema') or '').strip() or None
        name = ' '.join(str(request.data.get('name') or '').split())[:100] or None
        check = str(request.data.get('check') or '') in ('1', 'true', 'yes')
        if check:
            try:
                return Response(onprem.check_export(path, acc))
            except onprem.ImportError_ as e:
                return Response({'detail': tr(str(e))}, status=400)
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        if to == 'own' and acc.plan.hosting != 'own':
            os.remove(path)
            return Response({'detail': tr('Own databases are part of Premium – change the plan first.')}, status=409)
        job = onprem.start_import(path, acc, to=to, schema=schema, name=name, by=request.user)
        S.event(acc, 'company', 'Import of an on-premise company started', request.user, job=job)
        return Response({'job': job}, status=202)


class ConsoleImportJobView(ConsoleBase):
    def get(self, request, job):
        from . import onprem
        st = onprem.job_status(job)
        if st is None:
            return Response({'detail': tr('Not found.')}, status=404)
        return Response(st)


class ConsoleMoveView(ConsoleBase):
    """GET – one move (progress); POST {back: true} – roll it back (the company returns with its current data)."""
    def get(self, request, pk):
        from .models import MoveJob
        j = MoveJob.objects.select_related('company', 'created_by').filter(pk=pk).first()
        if j is None:
            return Response({'detail': tr('Not found.')}, status=404)
        return Response(move_json(j))

    def post(self, request, pk):
        from . import owndb
        from .models import MoveJob
        j = MoveJob.objects.select_related('company', 'account').filter(pk=pk).first()
        if j is None:
            return Response({'detail': tr('Not found.')}, status=404)
        try:
            new = owndb.move_back(j, by=request.user)
        except owndb.MoveError as e:
            return Response({'detail': tr(str(e))}, status=409)
        if j.account:
            S.event(j.account, 'move', f'Move rolled back – {j.schema}', request.user, job=new.id)
        return Response(move_json(new), status=202)


def plan_overuse(acc, plan):
    """v1.106.17: what the account uses above the plan's users, employees and storage (an account's own limit stays as it is)"""
    u = S.usage(acc, fresh=True)
    out = []
    for key, used, label in (('max_users', u['users'], 'users'), ('max_employees', u['employees'], 'employees'), ('storage_gb', u['storage_gb'], 'GB of storage')):
        lim = getattr(acc, key) if getattr(acc, key) is not None else getattr(plan, key)
        if lim is not None and used > lim:
            out.append(tr('{0} {1} – the plan allows {2}', used, tr(label), lim))
    # v1.107.2 (QA 11/16) companies above the plan's included ones become extra companies (charged) – said before the change
    n = len(S.company_links(acc))
    inc = plan.included_companies or 0
    if plan.extra_companies and n > inc and (plan.max_companies is None or n <= plan.max_companies):
        out.append(tr('{0} companies – {1} included, {2} become extra companies (charged per company)', n, inc, n - inc))
    # apps licensed for more companies than the plan's ones are kept; the licences are not changed by a plan change
    return out


class ConsoleChangePlanView(ConsoleBase):
    """POST {plan} – any plan change; to or from Premium moves every company (own database ↔ shared cloud)."""
    def post(self, request, pk):
        from . import owndb
        acc = Account.objects.select_related('plan').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        p = Plan.objects.filter(code=request.data.get('plan')).first()
        if p is None:
            return Response({'detail': tr('Choose a plan.')}, status=400)
        if p.hosting == 'enterprise':
            return Response({'detail': tr('Enterprise runs on its own servers – Adept sets it up; it is not a plan change here.')}, status=409)
        links = S.company_links(acc)
        if p.max_companies is not None and len(links) > p.max_companies:
            # v1.107.2 (QA 11/16) the way out, and that nothing is lost
            n_over = len(links) - p.max_companies
            return Response({'detail': tr('Blocked: the account has {0} companies and {1} allows {2}. Nothing is changed or lost: archive {3} of them first '
                                          '(Companies › Archive – their data is kept and they can be brought back), then change the plan.',
                                          len(links), p.name, p.max_companies, n_over), 'archive': n_over}, status=409)
        from .models import MoveJob
        if MoveJob.objects.filter(account=acc, state__in=('waiting', 'running')).exists():
            return Response({'detail': tr('A move is still running for this account.')}, status=409)
        over = plan_overuse(acc, p)   # v1.106.17 (QA 11/16): a plan below what the account uses – said and confirmed, not silent
        if over and str(request.data.get('confirm_over') or '').lower() not in ('1', 'true', 'yes'):
            return Response({'detail': tr('{0} allows less than {1} uses now: {2}. New users and employees will be refused until the account is within the plan. Change the plan anyway?',
                                          p.name, acc.name, '; '.join(over)),
                             'over': over, 'confirm_over': True}, status=409)
        old = acc.plan
        inc = p.included_companies or 0   # v1.107.2 (QA 11/16) the companies above the new plan's included ones are its extra companies
        if p.extra_companies and len(links) > inc:
            for i, l in enumerate(sorted(links, key=lambda x: x.added_at)):
                if l.extra != (i >= inc):
                    l.extra = i >= inc
                    l.save(update_fields=['extra'])
            acc.extra_companies = max(acc.extra_companies, len(links) - inc)
        where = [bool(l.db_alias) for l in links]
        to_own = p.hosting == 'own' and (not acc.db_alias or not all(where))
        from_own = p.hosting != 'own' and (any(where) or acc.hosting == 'own')
        acc.plan = p
        if not (to_own or from_own):
            acc.hosting = 'own' if acc.db_alias else p.hosting
        acc.save()
        moving = []
        try:
            if to_own or from_own:
                moving = owndb.change_hosting(acc, to_own, by=request.user)
        except Exception as e:
            acc.plan = old
            acc.save(update_fields=['plan'])
            return Response({'detail': tr('The own database could not be created: {0}', str(e)[:200])}, status=500)
        S.event(acc, 'plan', f'Plan {old.name} → {p.name}' + (f'; {len(moving)} companies moving to ' + ('the own database' if to_own else 'the shared cloud') if moving else '')
                + (f'; over the plan: {"; ".join(over)}' if over else ''), request.user)
        cache.delete(f'zeo:cloud:usage:{acc.pk}')
        out = account_json(acc, full=True)
        out['moving'] = moving
        return Response(out)


# ------------------------------------------------------------------ v1.67.26 (pending item 1.62.12, item 237) custom domain (public)
class DomainCompanyView(APIView):
    """GET ?host=hr.acme.ae – the company whose verified own address this is (the sign-in page opens it straight away)."""
    permission_classes = [AllowAny]
    authentication_classes = []
    zeo_access = False
    zeo_scope = False

    def get(self, request):
        from ZeoAdmin.customdomain import company_for_host
        return Response(company_for_host(request.query_params.get('host', '')) or {})
