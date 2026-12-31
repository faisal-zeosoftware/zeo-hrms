"""The kit engine: App definition, rights, errors, request parsing, numbering, history, notifications and the
generic register API. An app module builds one App(...) and calls app.urls() in its urls.py."""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.apps import apps as djapps
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, connection, models as M, transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.urls import path
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

log = logging.getLogger(__name__)
REGISTRY = {}          # app label → App (every kit app imported in this process)
OPTION_PROVIDERS = {}  # 'property.units' → (app label, fn() → (qs, label fn, search fields))


# ------------------------------------------------------------------ errors and rights
class AppError(Exception):
    def __init__(self, message, field=None, status=400, data=None):
        super().__init__(message)
        self.message, self.field, self.status, self.data = message, field, status, data


class Denied(Exception):
    def __init__(self, message='You do not have permission to do this.'):
        self.message = message


def need(cond, message):
    if not cond:
        raise Denied(message)


def ctx(request):
    try:
        from AccessControl.access import ctx as c
        return c(request)
    except Exception:
        return None


def store_staff(request):
    """v1.106.13 (QA 13) an Inventory storekeeper or manager: the warehouse receives a purchase order and delivers a sales order
    (before, only the purchase manager / accounts payable could receive and the sales manager / billing could deliver)."""
    c = ctx(request)
    return bool(c and ({'inv_storekeeper', 'inv_manager'} & set(getattr(c, 'codes', None) or ())))


class CompanyMember(BasePermission):
    message = 'You do not have access to this company.'

    def has_permission(self, request, view):
        u = request.user
        if not u or not u.is_authenticated:
            self.message = 'Please log in.'
            return False
        sch = connection.schema_name if connection.schema_name != 'public' else request.GET.get('schema')
        if not sch or sch == 'public':
            self.message = 'Choose a company.'
            return False
        return bool(u.is_superuser or u.tenants.filter(schema_name=sch).exists())


# ------------------------------------------------------------------ v1.22.0 branches (Settings › Branch permissions)
def branch_ids(request):
    """The branches the user works in: None = every branch (company administrator); a list otherwise
    (Settings › Branch permissions, or the employee's own branch)."""
    if request is None:
        return None
    c = ctx(request)
    if c is None:
        return None
    if c.admin:   # v1.73.0 (one branch filter): an administrator who narrowed the top-bar branches sees those branches
        return list(c.pick) if getattr(c, 'pick', None) else None
    # v1.105.1 a back-office login with no branch row and no employee record works in every branch its rights allow (as Settings ›
    # Branch permissions says, and as the HR screens did): before, the apps' screens showed it only the records without a branch
    return None if c.branches is None else list(c.branches)


def branch_narrowed(request):
    """v1.106.9 (test 11, F4) an administrator ticked some branches in the top bar: a filter – the figures of those branches only (a
    record without a branch is in no branch). A branch user's own branches are an access rule: they keep the shared records."""
    c = ctx(request) if request is not None else None
    return bool(c is not None and c.admin and getattr(c, 'pick', None))


def ids_link(kind, objs, extra=''):
    """v1.106.16 (QA 12) the link of a dashboard card that opens exactly the records it counts: 'r/<kind>?ids=1,2,3' (a queryset, model
    objects, dicts with an 'id' or plain ids; at most 1,000; none: ids=0 – the list is empty, as the card)"""
    if hasattr(objs, 'values_list'):
        ids = list(objs.values_list('pk', flat=True)[:1000])
    else:
        ids = [(o.get('id') if isinstance(o, dict) else getattr(o, 'pk', o)) for o in list(objs)[:1000]]
    ids = [str(int(x)) for x in ids if str(x).lstrip('-').isdigit()] or ['0']
    return f"r/{kind}?ids={','.join(ids)}" + (f'&{extra}' if extra else '')


def has_branch(model):
    try:
        f = model._meta.get_field('branch')
        return f.related_model.__name__ == 'brnch_mstr'
    except Exception:
        return False


_BLINK = {}
_BLINK_SKIP = ('OrganisationManager', 'EmpManagement', 'UserManagement', 'ZeoMasters')
# v1.106.16 (QA 12, B15-02): records whose branch is the branch of an OPTIONAL link – the order a scrap report, an inspection or a credit
# request is for, the job a garage message is about … branch_link follows required links only, so these were in every branch: a user
# limited to one branch saw the scrap, inspections, non-conformances, RFQs, supplier quotes, netting and garage messages of every branch.
# A record whose link is empty stays shared (as a record without a branch). Company-wide records (fiscal years, periods, budget
# versions, VAT / CT returns, opening batches) are deliberately not here.
OPTIONAL_BRANCH_LINKS = {
    'ZeoInventory.TraceEvent': 'doc__branch', 'ZeoInventory.Container': 'last_doc__branch',
    'ZeoLedger.Netting': 'receipt__branch', 'ZeoLedger.AssetReval': 'entry__branch',
    'ZeoSales.CreditRequest': 'order__branch', 'ZeoSales.Warranty': 'order__branch',
    'ZeoPurchase.Rfq': 'request__branch', 'ZeoPurchase.Quote': 'rfq__request__branch', 'ZeoPurchase.EInvoiceIn': 'order__branch',
    'ZeoMfg.ScrapReport': 'order__branch', 'ZeoMfg.Inspection': 'order__branch', 'ZeoMfg.Nonconformance': 'inspection__order__branch',
    'ZeoMfg.RetainedSample': 'order__branch', 'ZeoMfg.ActivityUse': 'order__branch', 'ZeoMfg.QualityAlert': 'order__branch',
    'ZeoMfg.PlanSlot': 'order__branch',
    'ZeoGarage.Reminder': 'appointment__branch', 'ZeoGarage.Message': 'job__branch', 'ZeoGarage.Technician': 'bay__branch',
    'ZeoGarage.LoanOut': 'job__branch', 'ZeoGarage.TyreStorage': 'job__branch',
}


def branch_link(model, depth=2):
    """v1.105.1 a record without a branch of its own belongs to the branch of the record it cannot exist without (an invoice of a
    sales order, a line of a stock document, a sale of a POS register of a store): the path to that branch ('order__branch'),
    following required links only, up to two steps; None when there is none. Before, such registers showed every branch."""
    key = (model, depth)
    if key in _BLINK:
        return _BLINK[key]
    out = None
    if getattr(model, 'BRANCH_LINK', None):   # v1.106.16 (QA 12) a model that names its path to a branch over an optional link
        out = model.BRANCH_LINK
    elif has_branch(model):
        out = 'branch'
    elif depth > 0:
        for f in model._meta.concrete_fields:
            rm = getattr(f, 'related_model', None)
            if isinstance(f, (M.ForeignKey, M.OneToOneField)) and not f.null and rm is not None and rm is not model \
                    and rm._meta.app_label not in _BLINK_SKIP:
                sub = branch_link(rm, depth - 1)
                if sub:
                    out = f'{f.name}__{sub}'
                    break
    if out is None:
        out = OPTIONAL_BRANCH_LINKS.get(model._meta.label)   # v1.106.16 (B15-02)
    _BLINK[key] = out
    return out


def branch_of(obj):
    """v1.105.1 the branch id of a record by branch_link (its own, or its parent's)"""
    path = branch_link(type(obj))
    if not path:
        return None
    cur = obj
    for part in path.split('__')[:-1]:
        cur = getattr(cur, part, None)
        if cur is None:
            return None
    return getattr(cur, 'branch_id', None)


# ------------------------------------------------------------------ v1.105.1 reports and dashboards of a branch user
import contextvars as _cv   # noqa: E402
SCOPE_BRANCHES = _cv.ContextVar('zeo_scope_branches', default=None)
# v1.106.9 (test 11, F4): True while a report / dashboard runs for branches PICKED by a user who sees every branch – then a record
# without a branch belongs to no branch (before, it was counted in every branch and the branches added up to more than the company)
SCOPE_STRICT = _cv.ContextVar('zeo_scope_strict', default=False)
# v1.106.13 (QA 12, B12-06): the models a report read under its branch scope – none means the branches did not change the report
SCOPE_USED = _cv.ContextVar('zeo_scope_used', default=None)
NOT_BY_BRANCH = 'The branch filter does not apply to this report – it shows the whole company.'
_SCOPED_LABELS = set()
# v1.106.9 set-up records (accounts, journals, warehouses, stores …) stay shared by every branch even in a strict run – a branch's
# figures still need the company's chart of accounts and its warehouses / stores without a branch to be looked up
SHARED_MASTERS = {
    'ZeoLedger': {'GLAccount', 'CostCentre', 'Journal', 'Budget', 'BudgetLine', 'AccountDimRule', 'Recurring', 'BankRule', 'Signatory', 'ChequeBook',
                  'EclMatrix', 'BankChannel', 'BankExchange', 'Schedule'},
    'ZeoInventory': {'Warehouse', 'Bin', 'PutawayRule', 'OperationType', 'ReorderRule', 'CountPlan'},
    'ZeoSales': {'PriceAgreement', 'AgreementLine'},
    'ZeoPurchase': {'SupplierAgreement', 'ApprovalRule', 'VmiAgreement'},
    'ZeoPOS': {'Store', 'Register', 'StoreItem', 'Floor', 'Table', 'Station', 'Driver', 'ShelfPrice'},
    'ZeoAssets': {'Location', 'Team', 'MaintenancePlan', 'Part'},
    'ZeoCRM': {'Contact', 'Listing', 'Territory', 'CustomerProfile', 'CustomerSite', 'Segment'},
    'ZeoMasters': {'Account', 'Location'},
}


def is_shared_master(model):
    return model.__name__ in SHARED_MASTERS.get(model._meta.app_label, ())


def _lock_own_rows_only():
    """v1.107.2 (QA 17, K-01): a record locked for a change (select_for_update) whose query has an OPTIONAL join – the branch scope
    through an optional link (1.106.16, OPTIONAL_BRANCH_LINKS / BRANCH_LINK) or a nullable select_related – failed in PostgreSQL
    ("FOR UPDATE cannot be applied to the nullable side of an outer join") and the edit answered 500 (meter, BOM operation, routing
    operation, operation step, job-costing budget line). Such a lock now locks the record's own row (FOR UPDATE OF its table), which
    is what every caller means; a lock that names its tables (of=…) is left as it is."""
    from django.db.models.sql.compiler import SQLCompiler
    from django.db.models.sql.constants import LOUTER
    if getattr(SQLCompiler, '_zeo_lock_own', False):
        return
    orig = SQLCompiler.as_sql

    def as_sql(self, *a, **k):
        q = self.query
        if q.select_for_update and not q.select_for_update_of:
            orig_setup = self.pre_sql_setup

            def setup(*sa, **sk):
                out = orig_setup(*sa, **sk)
                if any(getattr(j, 'join_type', None) == LOUTER for j in q.alias_map.values()):
                    q.select_for_update_of = ('self',)
                return out
            self.pre_sql_setup = setup
        return orig(self, *a, **k)
    SQLCompiler.as_sql = as_sql
    SQLCompiler._zeo_lock_own = True


_lock_own_rows_only()


def install_branch_scope(label):
    """While a report or a dashboard of an app runs for a user limited to some branches (SCOPE_BRANCHES set), every query of the app's
    records keeps to those branches (and the records shared by every branch) – the reports were written for the whole company and
    most of them did not filter by branch. Outside a report nothing changes."""
    if label in _SCOPED_LABELS:
        return
    _SCOPED_LABELS.add(label)
    from django.apps import apps as _apps
    import types
    try:
        cfg = _apps.get_app_config(label)
    except LookupError:
        return
    for model in cfg.get_models():
        path = branch_link(model)
        if not path:
            continue
        for mgr in model._meta.managers:
            orig = mgr.get_queryset

            def get_queryset(self, _orig=orig, _model=model, _path=path):
                qs = _orig()
                b = SCOPE_BRANCHES.get()
                if b is not None:
                    qs = qs.filter(branch_q(_model, b, _path))
                    used = SCOPE_USED.get()
                    if used is not None and not is_shared_master(_model):
                        used.add(_model.__name__)
                return qs
            mgr.get_queryset = types.MethodType(get_queryset, mgr)


def unscoped(fn):
    """v1.106.9 fn run without the report's branch scope – for reports of whole accounts (a bank account belongs to one branch, or to
    "No branch", and its balance is the account's balance, not the lines of the branch that happened to use it)"""
    def run_(*a, **k):
        tok = SCOPE_BRANCHES.set(None)
        tok2 = SCOPE_STRICT.set(False)
        try:
            return fn(*a, **k)
        finally:
            SCOPE_STRICT.reset(tok2)
            SCOPE_BRANCHES.reset(tok)
    run_.__name__ = getattr(fn, '__name__', 'report')
    return run_


_RUN_BRANCHY = frozenset(('branches', 'branch_strict', 'no_branch', 'employees', 'all_employees', 'loc_q', 'locations'))
_TRACK = {}


def _tracking(cls):
    """v1.106.13 the run's class that notes a read of its branch attributes in SCOPE_USED"""
    t = _TRACK.get(cls)
    if t is None:
        def __getattribute__(self, n):
            if n in _RUN_BRANCHY:
                u = SCOPE_USED.get()
                if u is not None:
                    u.add('run.' + n)
            return object.__getattribute__(self, n)
        t = _TRACK[cls] = type(cls.__name__, (cls,), {'__getattribute__': __getattribute__, '__module__': cls.__module__})
    return t


def tr_(text):
    try:
        from Translations.i18n import tr as _t
        return _t(text)
    except Exception:   # noqa: BLE001
        return text


def scoped(fn, branches_of, strict_of=None):
    """fn(x) run with SCOPE_BRANCHES = branches_of(x) (None: every branch – nothing changes); v1.106.9 strict_of(x): the branches were
    picked by a user who sees every branch – records without a branch are left out (see SCOPE_STRICT)"""
    def run_(x, *a, **k):
        b = branches_of(x)
        if b is None:
            return fn(x, *a, **k)
        tok = SCOPE_BRANCHES.set(list(b))
        tok2 = SCOPE_STRICT.set(bool(strict_of(x)) if strict_of else False)
        used = set()
        tok3 = SCOPE_USED.set(used)
        cls = x.__class__
        try:   # a report that applies the branches itself (run.branches, run.employees …) is by branch too
            x.__class__ = _tracking(cls)
        except TypeError:
            cls = None
        try:
            res = fn(x, *a, **k)
        finally:
            if cls is not None:
                x.__class__ = cls
            SCOPE_USED.reset(tok3)
            SCOPE_STRICT.reset(tok2)
            SCOPE_BRANCHES.reset(tok)
        # v1.106.13 (QA 12, B12-06): a report that read no record of a branch (price lists, units, set-up, company-wide figures) shows the
        # same rows whatever branch is picked – it now says so, instead of looking like the branch's figures
        if not used and isinstance(res, tuple) and len(res) >= 2:
            extra = dict(res[2]) if len(res) > 2 and isinstance(res[2], dict) else {}
            extra['notes'] = [tr_(NOT_BY_BRANCH)] + list(extra.get('notes') or [])
            extra['by_branch'] = False
            res = (res[0], res[1], extra) + tuple(res[3:])
        return res
    run_.__name__ = getattr(fn, '__name__', 'report')
    run_.__wrapped__ = fn
    return run_


def in_locations(qs, request):
    """v1.105.1 Settings › Organisation › Location-level control on the apps' screens too (before, only the HR screens): a user with
    User location access sees the records of their locations (no-op when the control is off)"""
    if request is None:
        return qs
    try:
        from OrgStructure.location import filter_qs
        return filter_qs(request, qs, qs.model)
    except Exception:   # noqa: BLE001
        return qs


def location_save_ok(request, model, creating):
    try:
        from OrgStructure.location import save_ok
        data = getattr(request, 'data', None)
        ok, msg = save_ok(request, model, data if isinstance(data, dict) else {}, 'add' if creating else 'change')
        return ok, msg
    except Exception:   # noqa: BLE001
        return True, ''


def branch_q(model, branches, path='branch', strict=None):
    """Rows of these branches plus rows without a branch (shared by every branch).
    v1.106.9 strict (default: the running report / dashboard's rule): only rows of these branches – a branch id of 0 means "No branch"
    (the rows without a branch); set-up records (SHARED_MASTERS) stay shared."""
    if strict is None:
        strict = SCOPE_STRICT.get()
    if strict and not (model is not None and is_shared_master(model)):
        ids = [b for b in branches if b]
        q = Q(**{f'{path}__in': ids}) if ids else Q(pk__in=[])
        if 0 in branches:
            q |= Q(**{f'{path}__isnull': True})
        return q
    return Q(**{f'{path}__in': branches}) | Q(**{f'{path}__isnull': True})


def in_branches(qs, request, path='branch'):
    """Limit any queryset of a model with a branch to the user's branches (admins: everything).
    On a dashboard (request._zeo_dash_branch) also the Branch picked on the dashboard."""
    model = qs.model
    if path == 'branch' and not has_branch(model):
        path = branch_link(model)   # v1.105.1 the branch of the record it belongs to
        if not path:
            return qs
    pick = getattr(request, '_zeo_dash_branch', None) if request is not None else None
    if pick:
        # v1.38.0: a branch picked on the dashboard showed that branch plus the shared rows (no branch); v1.106.9 (test 11, F3/F4) only
        # that branch – a record without a branch is counted under no branch, so the branches add up to the company
        qs = qs.filter(branch_q(model, [pick], path, strict=True))
    b = branch_ids(request)
    if b is None:
        return qs
    return qs.filter(branch_q(model, b, path))


def safe_date(v):
    """v1.106.11 a date from the address (?from=, ?to=): None when it is empty, not a date or a day that does not exist (2026-13-01 was a
    server error on the dashboards and the lists)"""
    try:
        return parse_date(str(v or '')[:10])
    except ValueError:
        return None


def dash_period(request):
    """(from, to) of a dashboard: ?from=&to= (default: this month)."""
    t = today()
    q = getattr(request, 'query_params', {}) or {}
    frm = safe_date(q.get('from')) or t.replace(day=1)
    to = safe_date(q.get('to')) or (add_months(t.replace(day=1), 1) - timedelta(days=1))
    return (frm, to) if frm <= to else (to, frm)


# integer links to records of another kit app → (app label, model) whose branch is copied
_INT_LINKS = {'property_unit_id': ('ZeoProperty', 'Unit'), 'property_building_id': ('ZeoProperty', 'Building'),
              'unit_id': ('ZeoProperty', 'Unit'), 'crm_contact_id': ('ZeoCRM', 'Contact'), 'crm_opportunity_id': ('ZeoCRM', 'Opportunity')}


def derive_branch(obj):
    """Copy the branch from the record this one belongs to (unit → building, lease → unit, work order → location …).
    The model may list the fields to look at in BRANCH_FROM; otherwise every foreign key in order."""
    names = getattr(type(obj), 'BRANCH_FROM', None)
    fields = []
    for f in obj._meta.fields:
        if f.name == 'branch':
            continue
        if isinstance(f, M.ForeignKey) and has_branch(f.related_model):
            fields.append(f.name)
        elif f.name in _INT_LINKS:
            fields.append(f.name)
    if names:
        fields = [n for n in names if n in fields] + [n for n in fields if n not in names]
    for n in fields:
        try:
            if n in _INT_LINKS and not isinstance(obj._meta.get_field(n), M.ForeignKey):
                pk = getattr(obj, n)
                if not pk:
                    continue
                lbl, mdl = _INT_LINKS[n]
                if not djapps.is_installed(lbl):
                    continue
                Mdl = djapps.get_model(lbl, mdl)
                b = Mdl.objects.filter(pk=pk).values_list('branch_id', flat=True).first()
            else:
                rel = getattr(obj, n, None)
                b = getattr(rel, 'branch_id', None) if rel is not None else None
            if b:
                return b
        except Exception:
            continue
    return None


_SIGNALLED = set()


def _branch_signal(model):
    """Records made by links, portals and packs (not through a form) still get the branch of their parent record."""
    if model in _SIGNALLED:
        return
    from django.db.models.signals import pre_save

    def fill(sender, instance, raw=False, **kw):
        if raw or instance.branch_id:
            return
        try:
            instance.branch_id = derive_branch(instance)
        except Exception:
            pass
    pre_save.connect(fill, sender=model, weak=False, dispatch_uid=f'zeo-branch-{model._meta.label}')
    _SIGNALLED.add(model)


def now():
    return timezone.now()


def company_tz():
    """v1.67.19: the time zone of the company's country (Settings › Company), else the Projects setting, else Asia/Dubai."""
    try:
        from django.db import connection
        from UserManagement.models import company
        c = company.objects.select_related('country').filter(schema_name=connection.schema_name).first()
        tz = getattr(getattr(c, 'country', None), 'timezone', None)
        if tz:
            return tz
    except Exception:
        pass
    tz = 'Asia/Dubai'
    try:
        from ZeoProjects.models import ProjectsSettings
        tz = ProjectsSettings.get().timezone or tz
    except Exception:
        pass
    return tz


def today():
    try:
        from zoneinfo import ZoneInfo
        return timezone.now().astimezone(ZoneInfo(company_tz())).date()
    except Exception:
        return _zt_today()


def local(dt):
    try:
        from zoneinfo import ZoneInfo
        return dt.astimezone(ZoneInfo(company_tz()))
    except Exception:
        return dt


def when_text(dt):
    """v1.107.14 (QA): a date-time for people – dd/mm/yyyy hh:mm in the company's time zone (a lead's to-do read
    "Contact … before 2026-12-19T20:51:44.345963+00:00")."""
    if dt is None:
        return ''
    if not hasattr(dt, 'hour'):
        return dt.strftime('%d/%m/%Y') if hasattr(dt, 'strftime') else str(dt)
    return local(dt).strftime('%d/%m/%Y %H:%M')


def add_months(d, n):
    import calendar
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def emp_name(e):
    if e is None:
        return ''
    return ' '.join(x for x in (e.emp_first_name, e.emp_last_name) if x and str(x).strip()) or e.emp_code


def user_name(u):
    if u is None:
        return ''
    try:
        from EmpManagement.models import emp_master
        e = emp_master.objects.filter(users=u).first()
        if e:
            return emp_name(e)
    except Exception:
        pass
    return (u.get_full_name() if hasattr(u, 'get_full_name') else '') or u.username


def d(v):
    if v is None:
        return None
    return v.isoformat() if hasattr(v, 'isoformat') else v


def num(v):
    return float(v) if v is not None else None


def jsonable(o):
    if isinstance(o, dict):
        return {k: jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return o


# ------------------------------------------------------------------ request data
class In:
    def __init__(self, request):
        data = request.data
        try:
            self.d = data.dict() if hasattr(data, 'dict') else dict(data)
        except Exception:
            self.d = {}
        self.files = request.FILES

    def has(self, k):
        return k in self.d

    def s(self, k, default=''):
        v = self.d.get(k, default)
        return '' if v is None else str(v).strip()

    def i(self, k, required=False, label=None):
        v = self.d.get(k)
        if v in (None, '', 'null'):
            if required:
                raise AppError(f'{label or k.replace("_", " ").capitalize()} is required.', k)
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            raise AppError(f'{label or k} must be a whole number.', k)

    def n(self, k, default=None):
        v = self.d.get(k)
        if v in (None, '', 'null'):
            return default
        try:
            return Decimal(str(v))
        except (InvalidOperation, ValueError):
            raise AppError(f'{k.replace("_", " ").capitalize()} must be a number.', k)

    def b(self, k):
        v = self.d.get(k)
        return v is True or str(v).lower() in ('1', 'true', 'yes', 'on')

    def dt(self, k, required=False, label=None):
        v = self.d.get(k)
        if v in (None, '', 'null'):
            if required:
                raise AppError(f'{label or k.replace("_", " ").capitalize()} is required.', k)
            return None
        try:
            r = parse_date(str(v)[:10])
        except ValueError:   # v1.101.2 a date that does not exist (30/02): a message, not a server error
            r = None
        if r is None:
            raise AppError(f'{label or k} is not a valid date.', k)
        return r

    def dtm(self, k, required=False, label=None):
        v = self.d.get(k)
        if v in (None, '', 'null'):
            if required:
                raise AppError(f'{label or k} is required.', k)
            return None
        try:
            r = parse_datetime(str(v))
        except ValueError:   # v1.101.2
            r = None
        if r is None:
            try:
                dd = parse_date(str(v)[:10])
            except ValueError:
                dd = None
            if dd is None:
                raise AppError(f'{label or k} is not a valid date and time.', k)
            r = datetime.combine(dd, datetime.min.time())
        if timezone.is_naive(r):
            from zoneinfo import ZoneInfo
            r = r.replace(tzinfo=ZoneInfo(company_tz()))
        return r

    def j(self, k):
        v = self.d.get(k)
        if isinstance(v, str):
            try:
                return json.loads(v) if v.strip() else None
            except ValueError:
                raise AppError(f'{k} is not valid.', k)
        return v

    def ids(self, k):
        v = self.j(k) if isinstance(self.d.get(k), str) else self.d.get(k)
        if isinstance(v, (int, str)) and str(v).isdigit():
            v = [v]
        return [int(x) for x in (v or []) if str(x).isdigit()]

    def choice(self, k, choices, default=None):
        v = self.s(k)
        if not v:
            return default
        key = next((c for c in dict(choices) if str(c) == v), None)   # v1.105.4 a number choice comes as text
        if key is None:   # v1.106.9 a number choice sent as a number of another spelling (0.5 for 0.50, 0.0 for 0)
            from decimal import Decimal, InvalidOperation
            try:
                dv = Decimal(v)
                key = next((c for c in dict(choices) if isinstance(c, (int, float, Decimal)) and not isinstance(c, bool)
                            and Decimal(str(c)) == dv), None)
            except (InvalidOperation, ValueError):
                key = None
        if key is None:   # v1.107.10 (local 50-user test on 1.107.9) a code in another case ("Sh" for SH) or the label itself ("Sharjah",
            # "Our warehouse") – imports and API callers send what the user sees; refused before although a pick in the list gives the same
            lv = v.strip().lower()
            key = next((c for c in dict(choices) if str(c).lower() == lv), None)
            if key is None:
                hits = [c for c, lab in choices if str(lab).strip().lower() == lv]
                key = hits[0] if len(hits) == 1 else None
        if key is None:
            raise AppError(f'"{v}" is not a valid {k.replace("_", " ")}.', k)
        return key

    def emp(self, k):
        pk = self.i(k)
        if pk is None:
            return None
        from EmpManagement.models import emp_master
        e = emp_master.objects.filter(pk=pk).first()
        if e is None:
            raise AppError('Choose an existing employee.', k)
        return e

    def obj(self, k, model, required=False, label=None):
        pk = self.i(k, required, label)
        if pk is None:
            return None
        x = model.objects.filter(pk=pk).first()
        if x is None:
            raise AppError(f'{label or k.replace("_", " ").capitalize()} not found.', k)
        return x

    def filelist(self, k='files'):
        try:
            return self.files.getlist(k)
        except Exception:
            return []


def bad(msg, code=status.HTTP_400_BAD_REQUEST, field=None, data=None):
    body = {'detail': msg}
    if field:
        body[field] = [msg]
    if data:
        body.update(data)
    return Response(body, status=code)


def _db_column(text, pattern):
    """v1.106.9 a database column as words: "product_id" -> "Product", "valid_from" -> "Valid from" """
    import re as _re
    name = text
    if pattern:
        m = _re.search(pattern, text)
        if not m:
            return ''
        name = m.group(1)
    name = _re.sub(r'_id$', '', name).replace('_', ' ').strip()
    return name[:1].upper() + name[1:] if name else ''


def _dup_values(app, kind, cols, vals):
    """v1.106.13 (QA 2/16) "Employee “7” exists already": a link in a unique key said the record's database number – now its name"""
    try:
        r = app.regs.get(kind) if app is not None and kind else None
        parts = [v.strip() for v in vals.split(',')]
        if r is None or len(parts) != len(cols):
            return vals
        by_col = {f.column: f for f in r.model._meta.concrete_fields}
        out = []
        for c, v in zip(cols, parts):
            f = by_col.get(c)
            if f is not None and f.is_relation and v.isdigit():
                o = f.related_model._default_manager.filter(pk=int(v)).first()
                if o is not None and f.related_model.__name__ == 'emp_master':
                    v = f'{emp_name(o)} ({o.emp_code})'
                else:
                    v = str(o) if o is not None else v
            out.append(v)
        return ', '.join(out)
    except Exception:   # noqa: BLE001
        return vals


def _db_field(col):
    return col.lower().replace(' ', '_') if col else None


def _run_again_on_deadlock(fn, self, request, *a, **k):
    """v1.107.2 (50-user test): two saves taking the same document counters (next_number) or rows in another order made
    PostgreSQL stop one of them ("deadlock detected") – the user got Internal Server Error. The save and the action each run in
    one transaction, which PostgreSQL rolled back completely, so the request is simply run again (up to 3 times), as the user
    would press Save again. Not inside an outer transaction (nothing to run again then)."""
    import random
    import time as _t
    from django.db import OperationalError, connection
    for attempt in range(4):
        try:
            return fn(self, request, *a, **k)
        except OperationalError as e:
            txt = str(e).lower()
            if attempt == 3 or connection.in_atomic_block or not ('deadlock detected' in txt or 'could not serialize' in txt):
                raise
            log.warning('deadlock – the request runs again (%s %s, attempt %s)', request.method, request.path, attempt + 2)
            _t.sleep(0.15 + random.random() * 0.35 * (attempt + 1))


def guard(fn):
    def wrapper(self, request, *a, **k):
        try:
            if getattr(self, 'needs_activation', True) and self.app is not None and not self.app.activated():
                raise AppError(f'{self.app.title} is not activated yet. A manager or administrator activates it and chooses its industry.',
                               status=409, data={'activated': False})
            return _run_again_on_deadlock(fn, self, request, *a, **k)
        except AppError as e:
            return bad(e.message, e.status, e.field, e.data)
        except Denied as e:
            return bad(e.message, status.HTTP_403_FORBIDDEN)
        except Http404:
            return bad('Not found.', status.HTTP_404_NOT_FOUND)
        except IntegrityError as e:
            log.warning('integrity: %s', e)
            if 'check constraint' in str(e).lower():   # v1.67.19 (field check): a value out of range is no duplicate
                return bad('A value is outside what is allowed (for example a number below 0).')
            if 'not-null' in str(e).lower() or 'null value' in str(e).lower():
                col = _db_column(str(e), r'column "([^"]+)"')   # v1.106.9 which value (a bulk upload row said only "A required value is missing")
                return bad(f'A required value is missing: {col}.' if col else 'A required value is missing.', field=_db_field(col))
            dup = re.search(r'Key \(([^)]+)\)=\(([^)]*)\) already exists', str(e))   # v1.106.9 which value is taken
            if dup:
                raw = [c.strip() for c in dup.group(1).split(',')]
                cols = [_db_column(c, None) for c in raw]
                vals = _dup_values(getattr(self, 'app', None), k.get('kind'), raw, dup.group(2))
                return bad(f'{" + ".join(cols)} “{vals[:80]}” exists already – use another value, or change the record that has it.')
            return bad('A record with the same code / number already exists, or the record is still in use.')
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


# ------------------------------------------------------------------ links to other kit apps
_TABLES = {}


def tables():
    sch = getattr(connection, 'schema_name', 'public')
    hit = _TABLES.get(sch)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    try:
        names = {t.lower() for t in connection.introspection.table_names()}
    except Exception:
        names = set()
    _TABLES[sch] = (time.time(), names)
    return names


def forget_tables():
    _TABLES.clear()


def other_app(label):
    """The other kit app when it is installed, migrated and activated in this company, else None."""
    a = REGISTRY.get(label)
    if a is None or not djapps.is_installed(label) and label not in {c.label for c in djapps.get_app_configs()}:
        return None
    if a.settings_model._meta.db_table.lower() not in tables():
        return None
    return a if a.activated() else None


def linked(app, label):
    """Is the link from `app` to the app `label` on (installed, activated, not switched off here)?"""
    if other_app(label) is None:
        return False
    try:
        return label not in (app.settings().links_off or [])
    except Exception:
        return False


def provider(name):
    p = OPTION_PROVIDERS.get(name)
    if p is None or other_app(p[0]) is None:
        return None
    return p[1]()


def link_options(name, q='', ids=None, limit=500, request=None):
    got = provider(name)
    if not got:
        return []
    qs, lbl, search = got
    qs = in_branches(qs, request)   # v1.22.0
    if ids:
        qs = qs.model.objects.filter(pk__in=ids)
    elif q:
        cond = Q()
        for s_ in search:
            cond |= Q(**{s_ + '__icontains': q})
        qs = qs.filter(cond)
    return [{'id': x.pk, 'label': lbl(x)} for x in qs[:limit]]


def link_label(name, pk):
    if not pk:
        return ''
    got = provider(name)
    if not got:
        return f'#{pk}'
    x = got[0].model.objects.filter(pk=pk).first()
    return got[1](x) if x else f'#{pk} (removed)'


def link_exists(name, pk):
    got = provider(name)
    return bool(got and got[0].model.objects.filter(pk=pk).exists())


import threading as _threading
_LAST = _threading.local()


def call(app, label, name, *a, **kw):
    """Ask the other app `label` to do `name` – only when the link from `app` is on. Returns None when it is not."""
    if not linked(app, label):
        return None
    fn = REGISTRY[label].hooks.get(name)
    if fn is None:
        return None
    _LAST.error = ''
    try:
        with transaction.atomic():
            return fn(*a, **kw)
    except AppError:
        raise
    except Exception as e:
        log.exception('%s → %s.%s failed', app.label, label, name)
        _LAST.error = str(getattr(e, 'message', '') or e)[:400]   # v1.106.5 the reason, for the caller's message
        return None


def last_error():
    """v1.106.5 why the last call() to another app failed on this thread ('' when it did not, or when the link was off)"""
    return getattr(_LAST, 'error', '')


def safe(fn):
    """A link must never stop the record being saved (here or in the other app)."""
    def wrap(*a, **kw):
        try:
            with transaction.atomic():
                return fn(*a, **kw)
        except (AppError, Denied):
            raise
        except Exception:
            log.exception('link %s failed', fn.__name__)
            return None
    wrap.__name__ = fn.__name__
    return wrap


# ------------------------------------------------------------------ the App
class App:
    def __init__(self, *, label, slug, title, settings_model, sequence_model, event_model, file_model, roles, role_prefix,
                 manager_role, packs, pack_labels, pack_descriptions, industry_from_company, pack_models, prefixes=None,
                 links=(), page=None):
        self.label, self.slug, self.title = label, slug, title
        self.settings_model, self.sequence_model, self.event_model, self.file_model = settings_model, sequence_model, event_model, file_model
        self.roles, self.role_prefix, self.manager_role = roles, role_prefix, manager_role
        self.packs, self.pack_labels, self.pack_descriptions = packs, pack_labels, pack_descriptions
        self.industry_from_company, self.pack_models = industry_from_company, pack_models
        self.prefixes = prefixes or {}
        self.links = links                      # [(label, title, what it does)]
        self.page = page or f'/main-sidebar/{slug}/'
        self.regs = {}
        self.options = {}                       # name → (qs fn, label fn, search fields)
        self.model_options = {}                 # model class name → option name
        self.dashboard = None                   # fn(request) → dict
        self.my_work = None                     # fn(request) → list of {title, rows}
        self.settings_fields = ()               # app-specific settings a manager may change
        self.daily = None                       # fn() → dict, run by the kit's daily command
        self.hooks = {}                         # name → fn: what other kit apps may ask this app to do
        REGISTRY[label] = self

    # settings / activation
    def settings(self):
        return self.settings_model.get()

    def activated(self):
        # v1.106.13 once per request (asked 13 times in an ordinary request); a save of the settings asks again
        from zeo import reqcache
        m = self.settings_model
        try:
            return reqcache.get('app-active', 'kit:' + m._meta.label, lambda: m.objects.filter(activated_at__isnull=False).exists(),
                                models=(m._meta.label,))
        except Exception:
            return False

    # rights
    def code(self, role):
        return role if role.startswith(self.role_prefix) else self.role_prefix + role

    def is_admin(self, request):
        c = ctx(request)
        return bool(c and c.admin)

    def has(self, request, role):
        if _ROLES_PASS.get():   # v1.106.9 (gap 37): asking "would the state allow it?" for a refused action
            return True
        c = ctx(request)
        return bool(c and (c.admin or self.code(role) in c.codes))

    def any(self, request, *roles):
        return any(self.has(request, r) for r in roles)

    def is_manager(self, request):
        return self.has(request, self.manager_role)

    def my_emp(self, request):
        c = ctx(request)
        return c.emp if c else None

    def rights(self, request):
        r = {k: self.has(request, k) for k, _ in self.roles}
        r.update({'admin': self.is_admin(request), 'manager': self.is_manager(request),
                  'any_role': any(r.values()), 'user_id': request.user.pk, 'employee_id': getattr(self.my_emp(request), 'pk', None)})
        return r

    def users_with_role(self, role, strict=True, fallback=True):
        """v1.73.2 strict (now the default – tasks, reminders and escalations by role too): only the users of the app's own role groups (groups whose rights are all of this app, e.g. "CRM – Sales agent").
        The catch-all groups ("Company administrators", the standard "HR Manager") hold every right of every app – work that is handed
        out by role (the CRM round robin of new leads and deals) must not go to HR or finance staff. When the company has no such
        group, the old answer is kept."""
        from django.contrib.auth.models import Group
        from tenant_users.tenants.models import UserTenantPermissions
        groups = Group.objects.filter(permissions__codename=self.code(role), permissions__content_type__app_label=self.label)
        if strict:
            # catch-all groups: rights in more than 3 other apps ("Company administrators", "HR Manager" with every right) – a role group
            # that also has a few rights elsewhere (view employees, the calendar) still counts as the app's own.
            from django.db.models import Count, Q as _Q
            other = Group.objects.annotate(n=Count('permissions__content_type__app_label', distinct=True,
                                                   filter=~_Q(permissions__content_type__app_label=self.label))).filter(n__gt=3).values('pk')
            own = groups.exclude(pk__in=other).distinct()
            got = [u.profile for u in _company_perms().filter(groups__in=own).select_related('profile').distinct() if u.profile and u.profile.is_active]
            if got or not fallback:   # fallback=False: [] when the company has no group of its own for the role
                return got
        out = [u.profile for u in _company_perms().filter(groups__in=groups).select_related('profile').distinct()
               if u.profile and u.profile.is_active]
        if not out:
            from ZeoCloud.companyadmin import admin_q   # v1.67.7 (admin) administrators of THIS company (was the shared flag)
            out = [u.profile for u in _company_perms().filter(admin_q()).select_related('profile')
                   if u.profile and u.profile.is_active]
        return out

    # numbering, history, files
    def next_number(self, kind, default_prefix, on=None):
        """v1.106.13 `on` = the document's date: with "Restart numbering every financial year" (ZeoApps.yearly) the counter is the
        financial year's own and the year is in the number (INV-2026-00001)."""
        import datetime as _dt
        if on is not None and not isinstance(on, (_dt.date, str)):   # v1.106.16 a record: numbered by its own date
            on = _doc_date(on)
        try:
            from ZeoApps import yearly
            if yearly.applies(self.label, kind) and yearly.is_on():
                return self._yearly_number(kind, default_prefix, on)
        except Exception:
            import logging
            logging.getLogger(__name__).exception('yearly numbering %s %s', self.label, kind)
        try:   # v1.67.6 (setup) item 4: the series of Settings › Document numbering, when the company has one
            from ZeoApps.numbering import LABEL_KEY, take
            if self.label in LABEL_KEY:
                num = take(LABEL_KEY[self.label], kind)
                if num:
                    return num
        except Exception:
            pass
        with transaction.atomic():
            seq, _ = self.sequence_model.objects.select_for_update().get_or_create(kind=kind)
            seq.last += 1
            seq.save()
        prefix = self.prefixes.get(kind, default_prefix)
        return f'{prefix}-{seq.last:05d}'

    def _yearly_number(self, kind, default_prefix, on):
        from ZeoApps import yearly
        prefix = self.prefixes.get(kind, default_prefix)
        try:   # the prefix of the company's series in Settings › Document numbering, when it has one
            from ZeoApps.numbering import LABEL_KEY, SERIES, code, main_branch
            from django.apps import apps as _apps
            key = LABEL_KEY.get(self.label)
            if key in SERIES and kind in {k for k, _, _ in SERIES[key]}:
                # v1.106.16 (QA 13 on 1.106.15) a location with its own series (Location numbering) keeps it: with the yearly numbering of
                # a new company the Sharjah purchase order was PO-2026-00001 instead of SHJ-PO-00001 – the location's series was skipped
                try:
                    from OrgStructure.location import override_number
                    mb = main_branch()
                    own = override_number(code(key, kind), getattr(mb, 'pk', mb))
                    if own:
                        return own
                except Exception:
                    pass
                row = _apps.get_model('OrganisationManager.DocumentNumbering').objects.filter(branch_id=main_branch(), type=code(key, kind)).first()
                if row is not None and row.automatic_numbering and (row.prefix or '').strip():
                    prefix = row.prefix.strip().rstrip('-/')
        except Exception:
            pass
        with transaction.atomic():
            key = yearly.seq_kind(kind, on)
            legacy = yearly.legacy_seq_kind(kind, on)
            if legacy != key and not self.sequence_model.objects.filter(kind=key).exists() \
                    and self.sequence_model.objects.filter(kind=legacy).exists():
                key = legacy   # v1.106.16 a long series already counting under its 1.106.15 key keeps that counter (no restart, no repeat)
            seq, _ = self.sequence_model.objects.select_for_update().get_or_create(kind=key)
            seq.last += 1
            seq.save()
        return yearly.number(prefix, seq.last, on)

    def event(self, model, obj_id, text, user=None):
        self.event_model.objects.create(model=model, object_id=obj_id, text=text[:4000], user=user if (user and user.is_authenticated) else None)

    def history(self, model, obj_id):
        # v1.107.14 (QA 10/16 retest): each user's name once – user_name() reads the employee, which was one query for every line
        # (up to 200 on each record opened or saved; most lines are by the same few people)
        names = {}

        def by(u):
            k = getattr(u, 'pk', None)
            if k not in names:
                names[k] = user_name(u)
            return names[k]
        return [{'text': e.text, 'by': by(e.user), 'at': d(e.at)} for e in self.event_model.objects.filter(model=model, object_id=obj_id).select_related('user')[:200]]

    def files(self, model, obj_id):
        names = {}   # v1.107.14 each uploader's name once (as history)

        def by(u):
            k = getattr(u, 'pk', None)
            if k not in names:
                names[k] = user_name(u)
            return names[k]
        return [{'id': f.pk, 'name': f.name, 'size': f.size, 'note': f.note, 'portal': f.portal, 'by': by(f.uploaded_by), 'at': d(f.uploaded_at)}
                for f in self.file_model.objects.filter(model=model, object_id=obj_id).select_related('uploaded_by')]

    def term(self, key, default):
        try:
            return (self.settings().terms or {}).get(key) or default
        except Exception:
            return default

    # notifications (e-mail through the company's mail settings + My To-do)
    def send_mail(self, to, subject, body):
        to = [x for x in dict.fromkeys(t.strip() for t in (to or []) if t and '@' in t)]
        if not to:
            return False
        try:
            from django.conf import settings as dj
            from django.core.mail import EmailMessage, get_connection
            conn, sender = None, dj.DEFAULT_FROM_EMAIL
            try:
                from EmpManagement.models import EmailConfiguration
                cfg = EmailConfiguration.objects.filter(is_active=True).first()
                if cfg and cfg.email_host_user:
                    conn = get_connection(host=cfg.email_host, port=cfg.email_port, username=cfg.email_host_user,
                                          password=cfg.email_host_password, use_tls=cfg.email_use_tls, fail_silently=False)
                    sender = cfg.email_host_user
            except Exception:
                conn = None
            try:   # v1.106.16 (QA 11) every e-mail of the apps in English and in the company's other language (Arabic)
                from Translations.i18n import bilingual
                subject, body = bilingual(subject, subject=True), bilingual(body)
            except Exception:   # noqa: BLE001
                pass
            EmailMessage(subject=str(subject)[:200], body=str(body), from_email=sender, to=to, connection=conn).send(fail_silently=False)
            return True
        except Exception:
            log.exception('%s e-mail failed', self.label)
            return False

    def todo(self, user, summary, model, obj_id, label, page, note=''):
        if user is None:
            return
        try:
            from Chatter.models import Activity
            key = f'{self.label}.{model}'
            if Activity.objects.filter(model=key, object_id=str(obj_id), assigned_to=user, summary=summary[:255], state='open').exists():
                return
            Activity.objects.create(model=key, object_id=str(obj_id), record_label=label[:255], page=page[:255], activity_type='todo',
                                    summary=summary[:255], note=note, due_date=today(), assigned_to=user)
        except Exception:
            log.exception('to-do failed')

    def close_todos(self, model, obj_id, startswith=None):
        try:
            from Chatter.models import Activity
            qs = Activity.objects.filter(model=f'{self.label}.{model}', object_id=str(obj_id), state='open')
            if startswith:
                qs = qs.filter(summary__startswith=startswith)
            qs.update(state='done', done_at=now())
        except Exception:
            log.exception('to-do close failed')

    def tell(self, users, subject, text, model, obj_id, label, page, summary=None):
        seen = set()
        for u in users:
            if u is None or u.pk in seen:
                continue
            seen.add(u.pk)
            self.send_mail([u.email], subject, text)
            if summary:
                self.todo(u, summary, model, obj_id, label, page, text)

    def tell_emp(self, e, subject, text, model, obj_id, label, page, summary=None):
        if e is None:
            return
        self.send_mail([e.emp_company_email or e.emp_personal_email or (getattr(e.users, 'email', '') if e.users_id else '')], subject, text)
        if summary and e.users_id:
            self.todo(e.users, summary, model, obj_id, label, page, text)

    # registers
    def reg(self, r):
        r.app = self
        r.cols, r.form, r.info, r.filters = tuple(r.cols), tuple(r.form), tuple(r.info), tuple(r.filters)
        try:                                   # v1.22.0: the record panel uses the register's own rights
            from Chatter.views import register_scope
            register_scope(r.model, lambda request, qs, r=r: qs.filter(pk__in=r.scope(request).values('pk')))
        except Exception:
            pass
        if has_branch(r.model):                # v1.22.0: every register with a branch shows, takes and filters it
            _branch_signal(r.model)
            if 'branch' not in r.cols:
                r.cols = tuple(r.cols) + ('branch',)
            if 'branch' not in r.form and 'branch' not in r.readonly:
                r.form = tuple(r.form) + ('branch',)
            if 'branch' not in r.filters:
                r.filters = tuple(r.filters) + ('branch',)
        self.regs[r.kind] = r
        self.model_options.setdefault(r.model.__name__, r.kind)
        return r

    def provide(self, name, qs_fn, label_fn, search):
        """Offer a list of records to the other kit apps (e.g. 'property.units'); they see it only while linked."""
        OPTION_PROVIDERS[name] = (self.label, lambda: (qs_fn(), label_fn, search))

    def option(self, name, qs_fn, label_fn, search, model=None):
        self.options[name] = (qs_fn, label_fn, search)
        if model is not None:
            self.model_options[model.__name__] = name

    # packs
    def install(self, code, user=None, primary=False):
        from .packs import install
        return install(self, code, user, primary)

    def urls(self):
        from . import views as V
        a = self
        for r in self.regs.values():   # v1.106.9 a form set again after the register was made (Property buildings, owners, parties,
            if has_branch(r.model) and 'branch' not in r.form and 'branch' not in (r.readonly or ()):   # commissions …) had lost its
                r.form = tuple(r.form) + ('branch',)   # Branch field: a company with several branches could not give them a branch
        return [
            path('api/app/', V.AppInfoView.as_view(app=a)),
            path('api/features/', V.FeaturesView.as_view(app=a)),   # v1.75.0 Settings › Features
            path('api/activate/', V.ActivateView.as_view(app=a)),
            path('api/pack/', V.PackView.as_view(app=a)),
            path('api/pack/review/', V.ReviewView.as_view(app=a)),
            path('api/links/', V.LinksView.as_view(app=a)),
            path('api/dashboard/', V.DashboardView.as_view(app=a)),
            path('api/my/', V.MyWorkView.as_view(app=a)),
            path('api/registers/', V.RegistersView.as_view(app=a)),
            path('api/options/<str:name>/', V.OptionsView.as_view(app=a)),
            path('api/files/<int:pk>/', V.FileView.as_view(app=a)),
            path('api/r/<str:kind>/', V.RegisterListView.as_view(app=a)),
            path('api/r/<str:kind>/export/', V.RegisterExportView.as_view(app=a)),
            path('api/r/<str:kind>/preview/', V.RegisterPreviewView.as_view(app=a)),   # v1.106.9 gap 26
            path('api/r/<str:kind>/<int:pk>/', V.RegisterDetailView.as_view(app=a)),
            path('api/r/<str:kind>/<int:pk>/do/<str:action>/', V.RegisterActionView.as_view(app=a)),
            path('api/r/<str:kind>/<int:pk>/files/', V.RegisterFileView.as_view(app=a)),
            path('api/r/<str:kind>/bulk/', V.RegisterBulkView.as_view(app=a)),                     # v1.45.0 mass actions
            path('api/r/<str:kind>/<int:pk>/duplicate/', V.RegisterDuplicateView.as_view(app=a)),  # v1.45.0 Duplicate
        ] + self._doc_urls()

    def _doc_urls(self):
        """v1.86.0 (#222) the row bar of documents with rows and – for apps that ask for it – the printed document"""
        from . import docrows as DR
        out = [path('api/rows/<str:kind>/<int:pk>/', DR.rows_view_class().as_view(app=self))]
        if getattr(self, 'doc_pdf', False):
            out.append(path('api/r/<str:kind>/<int:pk>/pdf/', DR.pdf_view_class().as_view(app=self)))
        return out


def company_industry():
    """(company master code, its label) of the current company."""
    try:
        from UserManagement.models import company
        t = company.objects.filter(schema_name=connection.schema_name).first()
        if t is None:
            return '', ''
        code = t.industry_type or ''
        return code, (t.get_industry_type_display() if code else '')
    except Exception:
        return '', ''


# ------------------------------------------------------------------ registers
class Act:
    """A workflow action. v1.82.0: many=True – an action on several selected rows of the list that runs ONCE with all of them
    (run(objs, request, f): merge quotations, deliver or invoice together); shown=fn(request) – offered at all (a set-up switch);
    rows=fn(obj) – the starting rows of a "qtylines" field (ordered / done / left / quantity now per line).
    v1.106.6 tables={field: (columns, rows_fn)}: a "json" field of the action shown as a line table that starts with the record's lines –
    columns [(key, label, type[, options])], type 'ro' shown only; rows_fn(obj) → [{line, …}]; the user only fills the open columns (no
    rows added or removed); a third item True: the field is left off when the record has no rows for it. The action reads it with line_map(f, field, key) – {line id: value}."""
    def __init__(self, name, label, run, allowed=None, fields=(), style='', confirm='', many=False, shown=None, rows=None, tables=None, long=False):
        self.name, self.label, self.run, self.allowed, self.fields, self.style, self.confirm = name, label, run, allowed, fields, style, confirm
        self.long = long   # v1.107.2 (QA 10/16) can take minutes on a large company: done in the background (DataTools.request_jobs.post_in_background)
        self.many, self.shown, self.rows = many, shown, rows
        self.tables = dict(tables or {})

    def field_meta(self, n, t, obj):
        """v1.106.6 what the screen needs to show a field of the action for this record"""
        if t == 'qtylines' and self.rows:
            return {'rows': jsonable(self.rows(obj))}
        tb = self.tables.get(n)
        if not tb:
            return {}
        cols, fn = tb[0], (tb[1] if len(tb) > 1 else None)
        out = {'columns': [dict({'key': c[0], 'label': c[1], 'type': c[2]}, **({'options': c[3]} if len(c) > 3 else {})) for c in cols]}
        if fn is not None:
            out['rows'], out['fixed'] = jsonable(fn(obj)), True
        return out

    def optional_table(self, n):
        """v1.106.6 a line table left off the dialog when the record has no line for it (serial numbers: no serial-numbered item)"""
        tb = self.tables.get(n)
        return bool(tb and len(tb) > 2 and tb[2])

    def offered(self, request):
        try:
            return self.shown is None or bool(self.shown(request))
        except Exception:   # noqa: BLE001
            return False


def line_map(f, k, key='qty', listed=False):
    """v1.106.6 {line id: value} from an action's line table [{line, <key>: …}] (the screen) or a {line id: value} map (the API);
    empty and zero values are left out. listed=True: the value is a list (serial numbers typed as "A1, A2" or one per line)."""
    import re
    v = f.j(k) if f.has(k) else None
    if v in (None, '', [], {}):
        return None
    if isinstance(v, dict):
        pairs = v.items()
    elif isinstance(v, list):
        pairs = [(x.get('line'), x.get(key)) for x in v if isinstance(x, dict) and x.get('line') not in (None, '')]
    else:
        raise AppError('Give the values line by line.', k)
    out = {}
    for ln, val in pairs:
        if listed:
            if isinstance(val, str):
                val = [x.strip() for x in re.split(r'[,;\n]+', val) if x.strip()]
            val = [str(x).strip() for x in (val or []) if str(x).strip()]
            if val:
                out[str(ln)] = val
        elif val not in (None, '') and str(val).strip() not in ('', '0', '0.0', '0.00'):
            out[str(ln)] = val.strip() if isinstance(val, str) else val
    return out


def st(*s):
    return lambda o, *_: o.status in s


class Reg:
    """One register: model, list columns, form fields, who manages / views, what a normal user sees, workflow actions."""

    def __init__(self, kind, model, label, plural, group, *, cols, form, number=None, manage=(), view=(), create='manage', own=(),
                 public=None, restricted=(), search=('number',), filters=('status',), edit_when=None, actions=(), children=(), extra=None,
                 saver=None, check=None, child_of=None, title='number', subtitle='', help='', defaults=None, files=True, links=None,
                 can_restricted=None, review=False, ordering=None, scope_fn=None, readonly=(), deletable=False, export_extra=(), own_edit=False, info=(),
                 tables=None, pdf=None):
        self.tables = tables or {}               # v1.40.0: JSON fields edited as tables – {field: [(key, label, type[, options]), ...]}
        self.pdf = pdf                           # v1.40.0: name of the printed document (the app serves r/<kind>/<id>/pdf/)
        self.kind, self.model, self.label, self.plural, self.group = kind, model, label, plural, group
        self.cols, self.form, self.number, self.manage, self.view, self.create, self.own = cols, form, number, manage, view, create, own
        self.public, self.restricted, self.search, self.filters = public, restricted, search, filters
        self.edit_when, self.actions, self.children, self.extra = edit_when, list(actions), children, extra
        self.saver, self.check, self.child_of, self.title, self.subtitle = saver, check, child_of, title, subtitle
        self.help, self.defaults, self.files, self.links = help, defaults, files, links or {}
        self.can_restricted, self.review, self.ordering, self.scope_fn, self.readonly = can_restricted, review, ordering, scope_fn, readonly
        self.deletable, self.export_extra, self.own_edit = deletable, export_extra, own_edit
        self.info = info                         # read-only fields shown on the record (set by workflow)
        self.app = None
        # v1.67.27 dynamic fields (CRM industry fields): defined by the company, stored in one JSON field of the record
        self.dyn = None                          # fn(request) → [field definition dicts] (see dyn_meta)
        self.dyn_store = 'extra'                 # JSON field that holds the values {code: value}
        self.dyn_prepare = None                  # fn(obj, request, creating): set what the fields depend on (industry) before the check
        self.dyn_required = None                 # fn(obj, df) → True when the field must be filled on this record
        self.choices_fn = {}                     # {field: fn() → [(value, label)]} text fields offered as a pick list

    def manages(self, request):
        return self.app.is_admin(request) or self.app.any(request, *self.manage)

    def model_right(self, request, verb):
        """v1.105.1 the screen's own right ticked in Settings › Permission groups (view / add / change / delete of this record type, e.g.
        "Sales order – view"): before, only the app's roles counted and these ticks did nothing (an empty list)."""
        c = ctx(request)
        if not c or c.admin:
            return bool(c and c.admin)
        m = self.model._meta
        return f'{m.app_label}.{verb}_{m.model_name}' in (getattr(c, 'qcodes', None) or ())

    def views_all(self, request):
        return self.manages(request) or self.app.any(request, *self.view) or self.model_right(request, 'view')

    def can_create(self, request):
        return self.create == 'all' or self.manages(request) or (self.create not in ('manage', 'all', 'none') and self.app.any(request, *self.create)) \
            or (self.create != 'none' and self.model_right(request, 'add'))

    def can_delete(self, request, obj=None):
        """v1.105.1 the register allows deleting and the user manages it or has its delete right
        v1.107.21 (P2 round 1): or – for a line of a parent record – the user may change that parent (see parent_lets)"""
        return bool(getattr(self, 'deletable', False)) and (self.manages(request) or self.model_right(request, 'delete')
                                                            or (obj is not None and self.parent_lets(obj, request)))

    def parent_lets(self, obj, request):
        """v1.107.21 (P2 round 1): a buyer who raised a purchase order (and may change it while it is a draft) could add lines to it but
        not change or remove them ("You cannot change this record") – after a manager sent it back he could not correct it. A line
        follows its parent: whoever may change the parent, and may add lines to it, may change and remove its lines."""
        fk = getattr(self, 'child_of', None)
        if not fk or self.create == 'none':
            return False
        try:
            parent = getattr(obj, fk, None)
        except Exception:   # noqa: BLE001
            return False
        if parent is None:
            return False
        pr = next((x for x in self.app.regs.values() if x.model is type(parent) and not getattr(x, 'child_of', None)), None)
        return bool(pr is not None and pr is not self and pr.can_edit(parent, request))

    def can_open(self, request):
        if getattr(self.app, 'features', None):   # v1.75.0 a screen of a feature switched off is not shown
            from . import features as FT
            if self.kind in FT.hidden_regs(self.app):
                return False
        return self.views_all(request) or self.can_create(request) or bool(self.own) or self.public is not None

    def scope(self, request):
        qs = self.model.objects.all()
        if self.ordering:
            qs = qs.order_by(*self.ordering)
        if self.scope_fn:
            qs = self.scope_fn(qs, request)
        qs = in_branches(qs, request)          # v1.22.0: only the user's branches (and records shared by every branch)
        qs = in_locations(qs, request)         # v1.105.1 and, with location-level control, only the user's locations
        if self.views_all(request):
            return qs
        me = self.app.my_emp(request)
        q = Q(pk__in=[])
        for field, typ in self.own:
            if typ == 'user':
                q |= Q(**{field: request.user})
            elif me is not None:
                q |= Q(**{field: me})
        if self.public is not None:
            q |= self.public(request)
        return qs.filter(q)

    def is_own(self, obj, request):
        me = self.app.my_emp(request)
        for field, typ in self.own:
            v = getattr(obj, field + '_id', None)
            if (typ == 'user' and v == request.user.pk) or (typ == 'emp' and me is not None and v == me.pk):
                return True
        return False

    def can_edit(self, obj, request):
        if self.edit_when and not self.edit_when(obj):
            return False
        if waiting_approval(obj):   # v1.107.2 (QA 8/16): not while it waits for an approval
            return False
        return self.manages(request) or self.model_right(request, 'change') or (self.is_own(obj, request) and (self.create == 'all' or self.own_edit)) \
            or self.parent_lets(obj, request)   # v1.107.21 a line follows its parent

    def show_restricted(self, request, obj=None):
        return self.manages(request) if self.can_restricted is None else self.can_restricted(request, obj)

    def link_off(self, name):
        if getattr(self.app, 'features', None):   # v1.75.0 a field of a feature switched off (Settings › Features)
            from . import features as FT
            if name in FT.hidden_fields(self.app, self.kind):
                return True
        if name not in self.links:
            return False
        p = OPTION_PROVIDERS.get(self.links[name])
        return p is None or not linked(self.app, p[0])


def field_of(model, name):
    return model._meta.get_field(name)


# ------------------------------------------------------------------ v1.67.27 dynamic fields
# A definition: {'code', 'label', 'type' (text | textarea | number | money | date | choice | yesno), 'choices': [..], 'required',
# 'section', 'list' (list column), 'filter' (list filter), 'help', 'unit', 'when': [{'field': 'industry', 'in': ['it']}, ...]}.
# "when": the field belongs to the records where one of the conditions holds (empty = every record). Form name: x_<code>.
DYN_TYPES = {'text': 'text', 'textarea': 'textarea', 'number': 'decimal', 'money': 'decimal', 'date': 'date', 'choice': 'choice', 'yesno': 'bool3'}
DYN = 'x_'


def dyn_defs(r, request=None):
    """The dynamic fields of a register (once per request)."""
    if not getattr(r, 'dyn', None):
        return []
    cache = getattr(request, '_zeo_dyn', None) if request is not None else None
    if cache is not None and r.kind in cache:
        return cache[r.kind]
    try:
        out = [x for x in (r.dyn(request) or []) if x.get('code')]
    except Exception:   # noqa: BLE001 – a broken definition never stops the screen
        log.exception('dynamic fields of %s', r.kind)
        out = []
    if request is not None:
        try:
            if cache is None:
                cache = {}
                setattr(request, '_zeo_dyn', cache)
            cache[r.kind] = out
        except Exception:   # noqa: BLE001
            pass
    return out


def dyn_map(r, request=None):
    return {DYN + x['code']: x for x in dyn_defs(r, request)}


def dyn_meta(df):
    t = DYN_TYPES.get(df.get('type') or 'text', 'text')
    label = df.get('label') or df['code']
    if df.get('unit'):
        label = f'{label} ({df["unit"]})'
    m = {'name': DYN + df['code'], 'label': label, 'type': t, 'help': df.get('help') or '', 'restricted': False,
         'required': bool(df.get('required')), 'readonly': False, 'dyn': True, 'section': df.get('section') or '', 'when': df.get('when') or []}
    if t == 'choice':   # v1.83.1 a choice may be a (value, label) pair – e.g. a dimension value code with its name
        m['choices'] = [{'value': c[0], 'label': c[1]} if isinstance(c, (list, tuple)) else {'value': c, 'label': c} for c in (df.get('choices') or [])]
    if df.get('type') == 'money':
        m['money'] = True
    if t == 'text':
        m['max'] = 300
    return m


def dyn_raw(r, obj):
    v = getattr(obj, r.dyn_store, None)
    return v if isinstance(v, dict) else {}


def dyn_value(df, raw, name):
    """The value to store for what the form sent (None = empty)."""
    t = df.get('type') or 'text'
    label = df.get('label') or df['code']
    if t == 'yesno':
        if raw in (None, ''):
            return None
        return raw is True or str(raw).lower() in ('1', 'true', 'yes', 'on')
    if raw is None or (isinstance(raw, str) and raw.strip() == ''):
        return None
    if t in ('number', 'money'):
        try:
            n = Decimal(str(raw).replace(',', ''))
        except (InvalidOperation, ValueError):
            raise AppError(f'{label}: enter a number.', name)
        if not n.is_finite() or abs(n) >= 10 ** 15:   # v1.106.11 "NaN", "Infinity" or 1e30 were stored (NaN is not valid JSON)
            raise AppError(f'{label}: enter a number below 1,000,000,000,000,000.', name)
        if n < 0:   # v1.106.11 industry fields are quantities and amounts (racks, users, weight, built-up area, monthly charge): -1 was stored
            raise AppError(f'{label} cannot be below 0.', name)
        return int(n) if n == n.to_integral_value() else float(n)
    if t == 'date':
        try:
            dd = parse_date(str(raw)[:10])
        except ValueError:   # v1.106.11 a date of the right shape that does not exist (2026-13-01, 2026-02-31) was a server error
            dd = None
        if dd is None:
            raise AppError(f'{label}: enter a date that exists (YYYY-MM-DD).', name)
        return dd.isoformat()
    s = str(raw).strip()
    if t == 'choice':
        ch = [str(c[0] if isinstance(c, (list, tuple)) else c) for c in (df.get('choices') or [])]
        if ch and s not in ch:
            raise AppError(f'"{s}" is not a valid {label.lower()}.', name)
        return s
    return s[:4000 if t == 'textarea' else 300]


def dyn_applies(obj, df):
    """True when the field belongs to this record (its "when" conditions; none = every record)."""
    conds = df.get('when') or []
    if not conds:
        return True
    for c in conds:
        f = c.get('field')
        v = getattr(obj, f + '_id', None) if hasattr(obj, f + '_id') else getattr(obj, f, None)
        if v not in (None, '') and str(v) in {str(x) for x in (c.get('in') or [])}:
            return True
    return False


def dyn_is_required(r, obj, df):
    if r.dyn_required is not None:
        return bool(r.dyn_required(obj, df))
    return bool(df.get('required')) and dyn_applies(obj, df)


def dyn_prune(r, obj, request):
    """Values of fields that do not belong to the record (another industry) are not kept."""
    vals = dyn_raw(r, obj)
    if not vals:
        return
    by = {x['code']: x for x in dyn_defs(r, request)}
    keep = {k: v for k, v in vals.items() if k not in by or dyn_applies(obj, by[k])}
    # v1.67.31 (screen test): values the user typed in THIS save are never dropped without a word. The form shows a field when the
    # chosen industry OR pipeline matches; the record then takes the pipeline's industry (e.g. industry "Construction" with the
    # "Bids" pipeline of Oil and gas) and the construction values were silently not kept.
    data = getattr(request, 'data', None) or {}

    def shown(df):   # the form showed the field for what the user chose (same test as the form's zaWhen)
        conds = df.get('when') or []
        return not conds or any(str(data.get(c.get('field'), '') or '') in {str(x) for x in (c.get('in') or [])} for c in conds)
    lost = [k for k in vals if k not in keep and vals[k] not in (None, '', [], False) and data.get(DYN + k) not in (None, '', [], False)
            and k in by and shown(by[k])]
    if lost:
        names = ', '.join((by[k].get('label') or k) for k in lost[:6]) + ('…' if len(lost) > 6 else '')
        ind = getattr(obj, 'industry', '') or ''
        try:
            ind = dict((r.choices_fn or {}).get('industry', lambda: [])()).get(ind, ind) if ind else ''
        except Exception:   # noqa: BLE001
            pass
        raise AppError(f'These fields do not belong to this record and would not be kept: {names}. '
                       + ((f'With this pipeline the record is for {ind}. ' if getattr(obj, 'pipeline_id', None) else f'The record is for {ind}. ') if ind else '')
                       + 'Choose the pipeline / industry they belong to, or clear them.', DYN + lost[0])
    if keep != vals:
        setattr(obj, r.dyn_store, keep)


def dyn_validate(r, obj, request):
    if not getattr(r, 'dyn', None):
        return
    vals = dyn_raw(r, obj)
    for df in dyn_defs(r, request):
        if dyn_is_required(r, obj, df) and vals.get(df['code']) in (None, ''):
            raise AppError(f'{df.get("label") or df["code"]} is required.', DYN + df['code'])


def dyn_missing(r, obj, request, test):
    """Labels of the fields `test(df)` asks for that are still empty (stage rules)."""
    vals = dyn_raw(r, obj)
    return [df.get('label') or df['code'] for df in dyn_defs(r, request) if test(df) and vals.get(df['code']) in (None, '')]


def dyn_show(df, v):
    if v in (None, ''):
        return ''
    t = df.get('type')
    if t == 'yesno':
        return 'Yes' if v else 'No'
    if t in ('number', 'money'):
        try:
            from zeo.money import fmt   # v1.106.16 the company's decimals
            return fmt(v) if t == 'money' else (f'{v:,}' if isinstance(v, int) else f'{float(v):,.2f}'.rstrip('0').rstrip('.'))
        except Exception:   # noqa: BLE001
            return str(v)
    if t == 'date':
        try:
            dd = parse_date(str(v))
            return dd.strftime('%d/%m/%Y') if dd else str(v)
        except Exception:   # noqa: BLE001
            return str(v)
    return str(v)


def choices_of(r, name, request=None):
    fn = (getattr(r, 'choices_fn', None) or {}).get(name)
    if fn is None:
        return None
    cache = getattr(request, '_zeo_ch', None) if request is not None else None
    key = f'{r.kind}.{name}'
    if cache is not None and key in cache:
        return cache[key]
    try:
        out = [(str(a), str(b)) for a, b in (fn() or [])]
    except Exception:   # noqa: BLE001
        log.exception('choices of %s', key)
        out = []
    if request is not None:
        try:
            if cache is None:
                cache = {}
                setattr(request, '_zeo_ch', cache)
            cache[key] = out
        except Exception:   # noqa: BLE001
            pass
    return out


def ftype(f):
    if isinstance(f, M.ManyToManyField):
        return 'm2m'
    if isinstance(f, M.ForeignKey):
        return 'fk'
    if f.choices:
        return 'choice'
    if isinstance(f, M.BooleanField):
        return 'bool3' if f.null else 'bool'
    if isinstance(f, M.TextField):
        return 'textarea'
    if isinstance(f, M.DecimalField):
        return 'decimal'
    if isinstance(f, (M.IntegerField, M.PositiveSmallIntegerField, M.PositiveIntegerField)):
        return 'int'
    if isinstance(f, M.DateTimeField):
        return 'datetime'
    if isinstance(f, M.DateField):
        return 'date'
    if isinstance(f, M.JSONField):
        return 'json'
    return 'text'


_ACRONYMS = {'vat': 'VAT', 'trn': 'TRN', 'wps': 'WPS', 'iban': 'IBAN', 'lpo': 'LPO', 'grn': 'GRN', 'grni': 'GRNI', 'uom': 'UoM'}


# v1.107.15 (manual test) labels shown in place of a model field's own name, where renaming the field would need a migration:
# the VAT return showed "Due  77.50" – read as a date
LABEL_OVERRIDES = {('ZeoLedger.VatReturn', 'due'): 'VAT payable'}


def label_of(f):
    over = LABEL_OVERRIDES.get((getattr(getattr(f, 'model', None), '_meta', None) and f.model._meta.label, f.name))
    if over:
        return over
    v = str(f.verbose_name)
    # v1.107.2 (G23): a field named "vat" read "Vat" on the lists and in every export – the usual abbreviations in capitals
    v = ' '.join(_ACRONYMS.get(w.lower(), w) for w in v.split(' '))
    return v[:1].upper() + v[1:]


def opt_label(app, model_name, obj):
    if obj is None:
        return ''
    k = app.model_options.get(model_name)
    if k and k in app.options:
        return app.options[k][1](obj)
    if model_name == 'emp_master':
        return f'{emp_name(obj)} ({obj.emp_code})'
    if model_name == 'brnch_mstr':
        return obj.branch_name
    if model_name in ('CustomUser', 'User'):
        return user_name(obj)
    for a in ('number', 'code', 'name', 'title'):
        if getattr(obj, a, None):
            return str(getattr(obj, a))
    return str(obj)


# v1.106.9 (bulk test gap 32): fields the record's own check always demands although the column may be empty – the form now marks them *
# (fields that are needed only with another choice – "an account or a contact" – are not listed: a * would mislead)
MUST = {
    'zeo-assets': {'audit_line': ('card',), 'capital_cost': ('card',), 'reservation': ('card',), 'work_order': ('card',), 'stock_move': ('to_location',)},
    'zeo-crm': {'campaign_send': ('campaign',), 'contract': ('account',), 'customer_profile': ('account',), 'customer_site': ('account',)},
    'zeo-garage': {'inspection': ('job',), 'job': ('vehicle',), 'line': ('job',), 'reminder': ('vehicle',), 'time': ('job',), 'tyres': ('vehicle',)},
    'zeo-hr': {'functional_review': ('sheet',)},
    'zeo-job-costing': {'backcharge': ('subcontract',), 'sline': ('subcontract',), 'subcert': ('subcontract',), 'taskqty': ('task_id',)},
    'zeo-manufacturing': {'bomoutput': ('product',), 'downtime': ('machine',), 'ebr': ('order',), 'planres': ('employee',), 'reading': ('machine',)},
    'zeo-masters': {'partner_address': ('address',)},
    'zeo-people': {'claim': ('enrolment',), 'key_result': ('objective',)},
    'zeo-pos': {'table': ('floor',)},
    'zeo-property': {'agreement': ('owner',), 'portal_request': ('party', 'text'), 'purchase_order': ('vendor',), 'reading': ('meter',),
                     'recurring': ('party',), 'statement': ('owner',)},
}


# v1.106.9 (gap 32): fields needed only with another choice – the rule is shown under the field instead of a *
HINTS = {
    ('zeo-assets', 'plan', 'card'): 'Needed unless a category is chosen.',
    ('zeo-assets', 'plan', 'category'): 'Needed unless an asset is chosen.',
    ('zeo-crm', 'complaint', 'account'): 'Choose the account or a contact.',
    ('zeo-crm', 'complaint', 'contact'): 'Choose the account or a contact.',
    ('zeo-hr', 'pro', 'employee'): 'Needed unless the service is for the company.',
    ('zeo-maintenance', 'inspection', 'location'): 'Choose the unit or the location.',
    ('zeo-maintenance', 'inspection', 'unit'): 'Choose the unit or the location.',
    ('zeo-people', 'sign_request', 'employee'): "Needed unless the outside signer's name and e-mail are given.",
    ('zeo-property', 'portal_request', 'party'): 'The tenant / buyer or the owner who asks.',
    ('zeo-job-costing', 'sheetline', 'employee'): 'Needed unless the manpower supplier of an agency worker is chosen.',
}


_NOTE_LEAD = __import__('re').compile(r'^\s*v\d+\.\d+(?:\.\d+)*(?:\s*\([^)]*\))?\s*(?:[:–-]\s*)?')
_NOTE_PAREN = __import__('re').compile(r'\s*\(v\d+\.\d+(?:\.\d+)*\)')


def clean_note(text):
    """v1.106.9: the developers' version notes are not shown on the screens – a leading "v1.22.0: …" and a "(v1.97.0)"; a version named
    inside a sentence is left as it is"""
    t = str(text or '')
    if 'v1.' not in t and 'v2.' not in t:
        return t
    c = _NOTE_PAREN.sub('', _NOTE_LEAD.sub('', t)).strip()
    return c[:1].upper() + c[1:] if c != t.strip() and c[:1].islower() else c


def _help(r, name, text=''):
    try:
        h = HINTS.get((r.app.slug, r.kind, name))
    except Exception:   # noqa: BLE001
        h = None
    t = clean_note(text)
    return (t + ' ' + h).strip() if h and h not in t else t


def must_fill(r, name):
    try:
        if name == getattr(r, 'child_of', None):   # the parent of a child form comes from the page it is opened on
            return False
        return name in MUST.get(r.app.slug, {}).get(r.kind, ()) or name in (getattr(r, 'must', ()) or ())
    except Exception:   # noqa: BLE001
        return False


def form_defaults(r, metas):
    """v1.106.13 (user request 3 Dec) the NEW form of a company with ONE branch / ONE warehouse: that one is filled in (the form only –
    not the list filters, where it would hide the records without a branch)"""
    for m in metas:
        if m.get('type') != 'fk' or 'default' in m or m.get('readonly'):
            continue
        if m.get('name') in _NOT_THE_ONLY_ONE:   # v1.107.14 a second, optional warehouse / branch is not "the" one
            continue
        try:
            f = field_of(r.model, m['name'])
            one = _only_one(f.related_model) if getattr(f, 'related_model', None) else None
        except Exception:   # noqa: BLE001 – never stop a form
            one = None
        if one is not None:
            m['default'] = one
    return metas


# v1.107.14 fields that name ANOTHER warehouse or branch than the record's own: the only warehouse of the company is not filled in
# there. A new sales order of a company with one warehouse came with "Consignment stock at the customer" = that warehouse, so every
# delivery became a transfer to the same warehouse and was refused ("Transfer to another warehouse (or name the bin …)"); a new
# transfer came with "To warehouse" = "From warehouse".
_NOT_THE_ONLY_ONE = frozenset({'consignment_warehouse', 'to_warehouse', 'sub_warehouse', 'host_branch', 'visa_location'})


def _only_one(model):
    """v1.106.13 the id of the only active branch or warehouse of the company (None when there are none or several) – a new form
    asked for Branch and Warehouse although the company had one of each"""
    if model.__name__ not in ('brnch_mstr', 'Warehouse'):
        return None
    qs = model.objects.all()
    names = {x.name for x in model._meta.get_fields()}
    for flag in ('is_active', 'active'):
        if flag in names:
            qs = qs.filter(**{flag: True})
            break
    ids = list(qs.values_list('pk', flat=True)[:2])
    return ids[0] if len(ids) == 1 else None


_OPEN = {}


def open_url(r, model):
    """v1.107.10 the address of the page of a record of this model: a register of the same app first, else of another kit app ('' if none)"""
    key = (r.app.label, model)
    if key not in _OPEN:
        hit = ''
        for app in [r.app] + [a for a in REGISTRY.values() if a is not r.app]:
            k = next((k for k, x in app.regs.items() if x.model is model and not getattr(x, 'child_of', None)), None) \
                or next((k for k, x in app.regs.items() if x.model is model), None)
            if k:
                hit = f'/main-sidebar/{app.slug}/r/{k}/'
                break
        _OPEN[key] = hit
    return _OPEN[key]


def _child_open(cr, fk, parent):
    """v1.107.10 can a row be added under this parent? A line of a posted stock document showed "+ Add", the form was filled and then
    refused ("The document is posted – lines cannot change"): a child whose own rule (edit_when) locks it with its parent is not offered"""
    if not cr.edit_when or getattr(cr, 'child_of', None) != fk:
        return True
    try:
        return bool(cr.edit_when(cr.model(**{fk: parent})))
    except Exception:   # noqa: BLE001 – a rule that needs more than the parent: offered as before (the save still checks)
        return True


def fmeta(r, name):
    f = field_of(r.model, name)
    if name in r.links:
        return {'name': name, 'label': label_of(f), 'type': 'fk', 'options': 'link:' + r.links[name], 'help': _help(r, name, f.help_text),
                'restricted': False, 'required': must_fill(r, name), 'link': OPTION_PROVIDERS.get(r.links[name], ('',))[0]}
    t = ftype(f)
    m = {'name': name, 'label': label_of(f), 'type': t, 'help': _help(r, name, f.help_text), 'restricted': name in r.restricted}
    if t in ('fk', 'm2m'):
        rm = f.related_model.__name__
        m['options'] = 'employees' if rm == 'emp_master' else ('users' if rm in ('CustomUser', 'User') else
                                                              ('branches' if rm == 'brnch_mstr' else r.app.model_options.get(rm, '')))
        fo = getattr(r, 'field_options', None)   # v1.106.6 a register's own list for a picker (a supplier return: the received and billed orders)
        if fo and name in fo:
            m['options'] = fo[name]
        if t == 'fk':   # v1.107.10 the record page opens the linked record (customer, opportunity, warehouse …) – it was plain text
            u = open_url(r, f.related_model)
            if u:
                m['open'] = u
    if t == 'choice':
        m['choices'] = [{'value': k, 'label': str(v)} for k, v in f.choices if k != '']
    m['required'] = bool(not f.blank and t not in ('bool', 'bool3', 'json', 'm2m') and f.default is M.NOT_PROVIDED) or must_fill(r, name)
    if m['required'] and name in (getattr(r, 'filled', ()) or ()) and not must_fill(r, name):   # v1.107.10 the register's check fills it
        m['required'] = False
    m['readonly'] = name in r.readonly
    if getattr(f, 'max_length', None) and t not in ('fk', 'm2m', 'choice', 'json'):   # v1.67.19 (field check): the form stops at the length
        m['max'] = f.max_length
    # v1.58.0: the model default fills a new form (a checkbox that defaults to on was shown off and saved off)
    if t in ('bool', 'choice', 'decimal', 'int') and f.default is not M.NOT_PROVIDED and not callable(f.default) and f.default not in (None, ''):
        m['default'] = str(f.default) if t == 'decimal' else f.default
    if t == 'json' and name in getattr(r, 'tables', {}):   # v1.40.0 table editor: columns = [(key, label, type[, options])]
        # v1.67.8 (fixes) item 7: options may be worked out per request (a callable – e.g. the active apps' partner roles); a 5th
        # item is every option, so a stored value outside the list keeps its label (the screen offers it on that row)
        m['columns'] = [{'key': c[0], 'label': c[1], 'type': c[2], 'options': (c[3]() if callable(c[3]) else c[3]) if len(c) > 3 else None,
                         **({'all_options': c[4]} if len(c) > 4 else {})} for c in r.tables[name]
                        if not (len(c) > 2 and c[2] == 'hidden')]   # v1.107.10 (QA 12) a key the rows keep and the screen does not show (an order line's id)
    ch = choices_of(r, name)   # v1.67.27: a text field offered as a pick list worked out per company (CRM industry)
    if ch is not None:
        m['type'] = 'choice'
        m['choices'] = [{'value': a, 'label': b} for a, b in ch]
        m.pop('max', None)
    return m


def value(r, obj, name, hide=False):
    f = field_of(r.model, name)
    if name in r.links:
        pk = getattr(obj, name)
        return pk, (link_label(r.links[name], pk) if pk else '')
    t = ftype(f)
    if hide and name in (hide if isinstance(hide, (set, frozenset)) else r.restricted):   # v1.105.2 a set: the fields hidden from this user
        return None, '(restricted)'
    if t == 'm2m':
        xs = list(getattr(obj, name).all()) if obj.pk else []
        return [x.pk for x in xs], ', '.join(opt_label(r.app, f.related_model.__name__, x) for x in xs)
    if t == 'fk':
        x = getattr(obj, name)
        return (x.pk if x else None), opt_label(r.app, f.related_model.__name__, x)
    v = getattr(obj, name)
    if t == 'choice':
        return v, str(dict(f.choices).get(v, v or ''))
    if isinstance(f, M.FileField):   # v1.101.0 a file field: its link and name (an empty one crashed the record page)
        if not v:
            return None, ''
        try:
            url = v.url
        except Exception:   # noqa: BLE001
            url = ''
        return url or v.name, str(v.name).rsplit('/', 1)[-1]
    if isinstance(v, Decimal):
        return float(v), None
    if isinstance(v, (date, datetime)):
        return v.isoformat(), None
    return v, None


def _reader_arabic():
    try:
        from Translations.i18n import current_lang
        return str(current_lang() or '').startswith('ar')
    except Exception:
        return False


def tr_cell(value):
    """v1.67.8 (fixes) item 14: a stored English word / list shown in the reader's language – "Asset Management", "Yes",
    "Customer, Supplier" (each item), "3 record(s)". Unknown text stays as it is."""
    if not isinstance(value, str) or not value:
        return value
    try:
        from Translations.i18n import current_lang, tr
        lang = current_lang()
        if not lang or str(lang).startswith('en'):
            return value
        t = tr(value, lang=lang)
        if t != value:
            return t
        if ', ' in value:
            parts = value.split(', ')
            out = [tr(x, lang=lang) for x in parts]
            if out != parts:
                return ('، ' if str(lang).startswith('ar') else ', ').join(out)
        import re
        m = re.fullmatch(r'(\d+) record\(s\)', value)
        if m:
            return tr('{0} record(s)', m.group(1), lang=lang)
    except Exception:   # noqa: BLE001
        pass
    return value


def fa_sets(r, request):
    """v1.105.2 Settings › Field access: (hidden, read-only) fields of this register for this user.
    v1.107.2 (QA 10/16) worked out once per request and model – it was worked out again for each row of a list (a third of the time
    of a list of 25 rows)."""
    base = getattr(request, '_request', request)
    memo = getattr(base, '_zeo_fa_sets', None) if base is not None else None
    if memo is not None and r.model in memo:
        return memo[r.model]
    try:
        from AccessControl.fieldaccess import for_model
        out = for_model(r.model, request)
    except Exception:   # noqa: BLE001
        out = frozenset(), frozenset()
    if base is not None:
        try:
            if memo is None:
                memo = base._zeo_fa_sets = {}
            memo[r.model] = out
        except Exception:   # noqa: BLE001
            pass
    return out


def hidden_set(r, request, obj=None):
    """The fields whose values this user does not get: the register's restricted fields (not a manager) and the Field access rules."""
    fa = fa_sets(r, request)[0]
    base = set(r.restricted) if (r.restricted and not r.show_restricted(request, obj)) else set()
    return frozenset(base | set(fa))


def ser(r, obj, request, cols=None):
    hide = hidden_set(r, request, obj)
    listing = cols is None   # a list row (the record form passes its fields and keeps the stored values)
    out = {'id': obj.pk, 'kind': r.kind}
    dm = dyn_map(r, request) if getattr(r, 'dyn', None) else {}
    if cols is None and dm:   # v1.67.27: the dynamic fields shown as list columns
        cols = tuple(r.cols) + tuple(n for n, x in dm.items() if x.get('list'))
    for n in cols or r.cols:
        if n.startswith(DYN):   # v1.67.27 dynamic field
            df = dm.get(n)
            if df is not None:   # the screen formats the value by its type (number, date, yes / no)
                out[n] = dyn_raw(r, obj).get(df['code'])
            continue
        if r.link_off(n):
            continue
        v, lbl = value(r, obj, n, hide)
        ch = choices_of(r, n, request) if getattr(r, 'choices_fn', None) else None
        if ch is not None:
            lbl = dict(ch).get(str(v or ''))
            if lbl is None:   # v1.106.16 a value no longer offered (an industry switched off) shows its name, not its code
                lf = (getattr(r, 'cell_label', None) or {}).get(n)
                lbl = (lf(v) if lf and v else None) or v or ''
        if n in getattr(r, 'translate_cols', ()):   # v1.67.8 (fixes) item 14: stored English app names / roles in the reader's language
            v = tr_cell(v)
        out[n] = v
        if lbl is not None:
            out[n + '_label'] = lbl
    t, tl = value(r, obj, r.title)
    out['_title'] = str(tl if tl else (t if t is not None else obj.pk))
    if r.subtitle:
        sv, sl = value(r, obj, r.subtitle, hide)
        out['_subtitle'] = sl if sl is not None else (str(sv) if sv is not None else '')
    else:
        out['_subtitle'] = ''
    lc = getattr(r, 'local_cols', None)   # v1.83.1.4: {field: its Arabic field} – the Arabic name shown to Arabic readers when it is filled
    if lc and listing and _reader_arabic():
        for n, alt in lc.items():
            av = getattr(obj, alt, '') or ''
            if av and n in out:
                out[n] = av
            if av and n == r.subtitle:
                out['_subtitle'] = av
    if hasattr(obj, 'status') and 'status' not in out:
        out['status'] = obj.status
    if hasattr(obj, 'get_status_display'):
        out['status_label'] = obj.get_status_display()
    if hasattr(obj, 'review_status'):
        out['review_status'] = obj.review_status
        out['pack'] = getattr(obj, 'pack', '')
    return out


def stamp(r, obj):
    """v1.106.16 (QA 2/16) a fingerprint of what the form of the record can change: the form sends it back with a change, and a record
    changed after it was opened (in another tab, by another user) answers 409 instead of being saved over without a word"""
    import hashlib
    vals = []
    for n in r.form:
        try:
            f = field_of(r.model, n)
        except Exception:   # noqa: BLE001
            continue
        try:
            if getattr(f, 'many_to_many', False):
                v = sorted(getattr(obj, n).values_list('pk', flat=True)) if obj.pk else []
            else:
                v = getattr(obj, getattr(f, 'attname', n), None)
        except Exception:   # noqa: BLE001
            v = None
        vals.append((n, str(v)))
    if getattr(r, 'dyn', None):
        vals.append(('_dyn', json.dumps(getattr(obj, r.dyn_store, None), sort_keys=True, default=str)))
    return hashlib.sha1(json.dumps(vals, default=str).encode()).hexdigest()[:16]


def check_stamp(r, obj, request):
    data = getattr(request, 'data', None) or {}
    seen = data.get('_stamp') if hasattr(data, 'get') else None
    if not seen or str(data.get('force_overwrite', '')).lower() in ('1', 'true', 'yes'):
        return
    if str(seen) != stamp(r, obj):
        raise AppError('This record was changed (in another tab or by another user) after you opened it. Reload to see the changes, '
                       'or save yours over them.', status=409, data={'code': 'changed'})


def detail(r, obj, request):
    out = ser(r, obj, request, tuple(dict.fromkeys(r.cols + r.form + r.info)) + tuple(dyn_map(r, request)))
    try:
        out['_stamp'] = stamp(r, obj)
    except Exception:   # noqa: BLE001
        pass
    _fh = hidden_set(r, request, obj)   # v1.107.15 also the register's restricted fields (store staff saw "NaN" for Billed, Advances Paid)
    out['info'] = [fmeta(r, n) for n in r.info if not r.link_off(n) and n not in _fh]
    out['can_edit'] = r.can_edit(obj, request)
    if r.pdf and not (getattr(r, 'pdf_restricted', False) and r.restricted and not r.show_restricted(request, obj)):   # v1.40.0 printed document
        out['pdf'] = r.pdf   # v1.107.15 not offered to a user the printed document is refused to (store staff on sales / purchase orders)
    try:   # v1.67.6 (setup) item 6: printed with the company's design (Settings › Print templates)
        from PrintTemplates.appdocs import print_doc_for   # v1.67.7 (admin): only when the user may print it
        dt = print_doc_for(type(obj), request)
        if dt:
            out['print_doc'] = dt
    except Exception:
        pass
    if r.tables:   # v1.40.0 table fields shown as tables on the record page (option labels resolved)
        out['tables'] = []
        for n, cols in r.tables.items():
            rows = getattr(obj, n, None) or []
            if not isinstance(rows, list) or not rows:
                continue
            shown = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                rr = dict(row)
                for c in cols:
                    if c[2] == 'text' and c[0] in (getattr(r, 'translate_tables', {}) or {}).get(n, ()):   # v1.67.8 (fixes) item 14
                        rr[c[0]] = tr_cell(row.get(c[0]))
                    if c[2] == 'opt' and len(c) > 3 and row.get(c[0]):
                        o = r.app.options.get(c[3])
                        try:
                            x = o[0]().filter(pk=row[c[0]]).first() if o else None
                            rr[c[0] + '_label'] = o[1](x) if x is not None else str(row[c[0]])
                        except Exception:
                            rr[c[0] + '_label'] = str(row[c[0]])
                shown.append(rr)
            out['tables'].append({'name': n, 'label': label_of(field_of(r.model, n)), 'columns': fmeta(r, n)['columns'], 'rows': shown})
    out['actions'] = [{'name': a.name, 'label': a.label, 'style': a.style, 'confirm': a.confirm,
                       'fields': [x for x in (dict({'name': n, 'label': l, 'type': t, 'required': req}, **a.field_meta(n, t, obj)) for n, l, t, req in a.fields)
                                  if not (x.get('fixed') and not x.get('rows') and a.optional_table(x['name']))]}
                      for a in r.actions if not getattr(a, 'many', False) and a.offered(request) and action_ok(r, a, obj, request)]
    out['children'] = []
    hid = set()
    if getattr(r.app, 'features', None):   # v1.106.6 a panel of a feature that is off is not shown (a manager saw "Supplier returns" with returns off)
        from . import features as FT
        hid = FT.hidden_regs(r.app)
    for label, ck, fk in r.children:
        cr = r.app.regs[ck]
        if ck in hid or (not cr.can_open(request) and not r.manages(request)):
            continue
        from . import docrows as DR
        if DR.has_rows(cr.model):   # v1.86.0 (#222) document rows: every row in its place, sections, optional rows, margins
            out['children'].append(dict({'label': label, 'kind': ck, 'fk': fk}, **DR.child_payload(r, cr, fk, obj, request, ser)))
            continue
        qs = cr.model.objects.filter(**{fk: obj})
        if not r.manages(request):
            qs = qs.filter(pk__in=cr.scope(request).values('pk'))
        elif cr.scope_fn:
            # v1.107.2 (security test on 1.107.1): a manager of the parent saw every child row, also those the child screen's own rule
            # hides – the components and quantities of a secret formula went to production managers who are not named on it
            qs = cr.scope_fn(qs, request)
        _ch = hidden_set(cr, request, obj)   # v1.107.15 columns this user may not see are left out (store staff saw "NaN" for prices)
        out['children'].append({'label': label, 'kind': ck, 'fk': fk, 'cols': [fmeta(cr, c) for c in cr.cols if not cr.link_off(c) and c not in _ch],
                                'rows': [ser(cr, x, request) for x in qs[:300]], 'count': qs.count(),   # v1.79.3 the screen loads the rest ("Show more")
                                'can_add': (cr.can_create(request) or r.can_edit(obj, request)) and cr.create != 'none' and _child_open(cr, fk, obj)})
    out['history'] = r.app.history(r.kind, obj.pk)
    out['files'] = r.app.files(r.kind, obj.pk) if r.files else []
    out['restricted_hidden'] = (not r.show_restricted(request, obj) and bool(r.restricted)) or bool(_fh)
    if r.extra:
        ex = r.extra(obj, request) or {}
        # v1.106.9 (sweep) the record's own information never takes the place of a form field's stored value: the form is filled from
        # this answer – an Item's costing method showed "FIFO – first in, first out" and Save refused it as "not a valid costing method",
        # its tags came back as text. Such information goes under <field>_info.
        for k_ in [k for k in ex if k in r.form and k in out]:
            ex[k_ + '_info'] = ex.pop(k_)
        out.update(ex)
    return jsonable(out)


import re as _re
_NONNEG = _re.compile(r'(cost|rate|charge|price|fee|deposit|rent|budget|estimate|hours|qty|quantity|area|capacity|duration|salary|wage|discount|target|number of|users|companies|branches|weeks|percent|limit|stock|reorder|bedroom|bathroom|parking|valuation|commission|tariff|amount|paid|residual|score|minimum|action level|based on|share|%)', _re.I)
_SIGNED = _re.compile(r'(adjust|stock_move|journal|credit_note|credit note|reversal|variance|difference|balance|change|delta|correction|offset|temperature|latitude|longitude|growth|margin|profit)', _re.I)



def _time_of(v, label, n):
    """a time typed on a form: 09:30, 9.30, 9:30:00, 930, 9, 9am, 2:30 pm (v1.104.1)"""
    import re as _re
    from datetime import time as _tm
    v = (v or '').strip().lower().replace('.', ':')
    if not v:
        return None
    m = _re.fullmatch(r'(\d{1,2})(?::?(\d{2}))?(?::(\d{2}))?\s*(am|pm)?', v)
    if m:
        h, mi, se, ap = int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0), m.group(4)
        if ap == 'pm' and h < 12:
            h += 12
        if ap == 'am' and h == 12:
            h = 0
        if h < 24 and mi < 60 and se < 60:
            return _tm(h, mi, se)
    raise AppError(f'{label}: give the time as HH:MM, e.g. 09:30 or 14:00.', n)

def _num_ok(fld, n, v, kind=''):
    """v1.67.19 (field check): a number below 0 in a 0-or-more field (or outside the field's own limits) is said in words –
    it reached the database and came back as "A record with the same code / number already exists"."""
    if v is None:
        return
    if v < 0 and isinstance(fld, (M.PositiveIntegerField, M.PositiveSmallIntegerField, M.PositiveBigIntegerField)):
        raise AppError(f'{label_of(fld)}: enter 0 or more.', n)
    if v < 0 and _NONNEG.search(f'{n} {label_of(fld)}') and not _SIGNED.search(f'{n} {label_of(fld)} {kind}'):
        # v1.73.19 (item 289): a cost, rate, charge, price, fee, deposit, budget, hours or quantity below 0 (e.g. Work order › Estimated cost
        # -5, Handover › Charge for damage -5) was saved; adjustments, variances, balances and differences may still be negative
        raise AppError(f'{label_of(fld)}: enter 0 or more.', n)
    lab_ = str(label_of(fld))
    if v > 100 and ('discount' in f'{n} {lab_}'.lower() or 'retention' in n or 'late_fee' in n) and ('%' in lab_ or n.endswith(('_pct', '_percent'))):
        # v1.106.13 (QA 4/16): a discount of 101 % was saved – the line went below 0 (net -0.10, VAT -0.01)
        # v1.107.2 (QA 4/16): a retention of 150 % (or a limit of 150 % of the contract) was saved – every claim, invoice or bill went below 0
        raise AppError(f'{lab_}: enter 0 to 100.', n)
    from django.core.exceptions import ValidationError as _VE
    for val in fld.validators:
        try:
            val(v)
        except _VE as e:
            raise AppError(f'{label_of(fld)}: {" ".join(e.messages)}', n)
        except Exception:   # noqa: BLE001 – a validator for another value type
            pass


def assign(r, obj, f, request, creating):
    hide = not r.show_restricted(request, obj)
    fa_hide, fa_read = fa_sets(r, request)   # v1.105.2 Settings › Field access
    m2m = {}
    for n in r.form:
        if n not in f.d or (hide and n in r.restricted) or n in r.readonly or n in fa_hide:
            continue
        if n in fa_read:
            if not creating:
                try:
                    from AccessControl.fieldaccess import _same
                    cur = getattr(obj, n)
                    if not _same(cur, f.d.get(n)):
                        raise AppError(f'{label_of(field_of(r.model, n))} cannot be changed by you.', n)
                except AppError:
                    raise
                except Exception:   # noqa: BLE001
                    pass
            continue
        fld = field_of(r.model, n)
        if not creating and r.child_of == n:
            continue
        if n in r.links:
            if not r.link_off(n):
                pk = f.i(n)
                if pk and not link_exists(r.links[n], pk):
                    raise AppError('Choose an existing record.', n)
                setattr(obj, n, pk)
            continue
        t = ftype(fld)
        if t == 'fk':
            setattr(obj, n, f.obj(n, fld.related_model, False, label_of(fld)))
        elif t == 'm2m':
            m2m[n] = f.ids(n)
        elif t == 'choice':
            v = f.s(n)
            if v:   # v1.105.4 (wizard check): a number choice (receipt paper 80 / 58 mm …) came as text and was refused – "80" ≠ 80
                try:   # v1.106.9 the same check as the settings: 0.5 is the choice 0.50
                    v = f.choice(n, fld.choices)
                except AppError:
                    raise AppError(f'"{v}" is not a valid {label_of(fld).lower()}.', n)
            setattr(obj, n, v if v not in ('', None) else (fld.default if fld.default is not M.NOT_PROVIDED else ''))
        elif t == 'bool':
            setattr(obj, n, f.b(n))
        elif t == 'bool3':
            setattr(obj, n, None if f.d.get(n) in (None, '') else f.b(n))
        elif t == 'int':
            v = f.i(n)
            _num_ok(fld, n, v, r.kind)
            setattr(obj, n, v if v is not None else (fld.default if fld.default is not M.NOT_PROVIDED else None))
        elif t == 'decimal':
            v = f.n(n)
            _num_ok(fld, n, v, r.kind)
            setattr(obj, n, v if v is not None else (fld.default if fld.default is not M.NOT_PROVIDED else None))
        elif t == 'date':
            setattr(obj, n, f.dt(n))
        elif t == 'datetime':
            setattr(obj, n, f.dtm(n))
        elif t == 'json':
            v = f.j(n)
            if v is not None and len((getattr(r, 'tables', None) or {}).get(n) or ()) > 1 and (not isinstance(v, list) or any(not isinstance(x, dict) for x in v)):   # one-column tables keep plain values
                raise AppError(f'{label_of(fld)}: give the rows of the table.', n)   # v1.104.0 (checklist): a table holds rows
            if isinstance(v, list) and n in (getattr(r, 'tables', None) or {}):   # v1.104.0 (checklist): a list column holds a chosen record
                for c in r.tables[n]:
                    if len(c) > 2 and c[2] == 'opt':
                        for row in v:
                            x = row.get(c[0]) if isinstance(row, dict) else None
                            if x not in (None, '') and not str(x).strip().isdigit():
                                # v1.106.11 (field check): a row that names its record (a package of an industry pack: "Major service") is
                                # matched to it by its name or code – those packages could not be saved unchanged
                                hit = _opt_by_text(r, c[3] if len(c) > 3 else '', x)
                                if hit is None:
                                    raise AppError(f'{c[1]}: choose one from the list ("{str(x)[:40]}" is not one of them).', n)
                                row[c[0]] = hit
                    elif len(c) > 2 and c[2] in ('int', 'number', 'decimal', 'money', 'percent'):
                        for row in v:
                            x = row.get(c[0]) if isinstance(row, dict) else None
                            if x in (None, '') or isinstance(x, (int, float)):
                                continue
                            try:
                                Decimal(str(x).replace(',', '').strip())
                            except Exception:   # noqa: BLE001
                                raise AppError(f'{c[1]} must be a number ("{str(x)[:40]}").', n)
            setattr(obj, n, v if v is not None else (fld.default() if callable(fld.default) else {}))
        elif isinstance(fld, M.TimeField):   # v1.104.1 (checklist): 09:30, 9.30, 930, 9am, 2:30 pm – otherwise a clear message
            setattr(obj, n, _time_of(f.s(n), label_of(fld), n))
        else:
            setattr(obj, n, _text_of(fld, n, f.s(n), getattr(obj, n, None)))
    if getattr(r, 'dyn', None):   # v1.67.27 dynamic fields: only those the form sent change
        vals = dict(dyn_raw(r, obj))
        for name, df in dyn_map(r, request).items():
            if name in f.d:
                v = dyn_value(df, f.d.get(name), name)
                if v is None:
                    vals.pop(df['code'], None)
                else:
                    vals[df['code']] = v
        setattr(obj, r.dyn_store, vals)
    return m2m



# v1.106.16 (QA 2/16, field rules): text fields kept what was typed without a check – a value longer than the column was cut off
# without a word (an import or an API call lost the end of an address), and an e-mail "not-an-email" or a phone "abc" were saved.
# The screen already stops at the length; the server now says what is wrong, field by field.
_PHONE_NAME = re.compile(r'(^|_)(phone|mobile|tel|telephone|fax|whatsapp)(_|$)')
_TRN_NAME = re.compile(r'(^|_)(trn|vat_trn|tax_registration(_no|_number)?)$')
_IBAN_NAME = re.compile(r'(^|_)iban$')
_EID_NAME = re.compile(r'(^|_)(emirates_id|eid)(_no|_number)?$')
_MAILS_NAME = re.compile(r'(^|_)e?mails?(_to|_cc|_bcc)?$|^(cc|bcc)$')   # a text field of one or more e-mail addresses
_TAXID_NAME = re.compile(r'(^|_)(tax_id|tax_no|tax_number|vat_no|vat_number)$')


def _text_of(fld, n, v, old=None):
    lab = label_of(fld)
    mx = getattr(fld, 'max_length', None)
    if mx and len(v) > mx:
        raise AppError(f'{lab} can have at most {mx} characters ({len(v)} given).', n)
    if not v or v == (old or ''):   # a value saved before these checks stays as it is (other fields of the record can still be changed)
        return v
    if isinstance(fld, M.EmailField):
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError
        try:
            validate_email(v)
        except ValidationError:
            raise AppError(f'{lab}: enter a valid e-mail address (for example name@company.com).', n)
    elif isinstance(fld, M.CharField) and not fld.choices:
        if _MAILS_NAME.search(n) and '{' not in v:   # "a@x.com, b@y.com" – every address checked
            from django.core.validators import validate_email
            from django.core.exceptions import ValidationError
            for a in [x for x in re.split(r'[,;\s]+', v) if x]:
                try:
                    validate_email(a)
                except ValidationError:
                    raise AppError(f'{lab}: "{a[:60]}" is not a valid e-mail address (separate several with commas).', n)
        elif _TAXID_NAME.search(n):   # any country's tax number: letters, digits, spaces, - / . – and at least one digit
            if not re.fullmatch(r'[A-Za-z0-9 ./-]+', v) or not re.search(r'\d', v):
                raise AppError(f'{lab}: enter the tax number with its digits (letters, digits, spaces and - / . only).', n)
        elif _PHONE_NAME.search(n):   # the same rule and words as the employee's mobile number
            if not re.fullmatch(r'[+]?[\d\s().\-/]{5,}(\s*(x|ext\.?)\s*\d{1,6})?', v, re.I) or len(re.sub(r'\D', '', v)) < 5:
                raise AppError(f'{lab}: enter a valid phone number (digits, spaces, + and -).', n)
        elif _TRN_NAME.search(n):
            x = re.sub(r'[\s-]', '', v)   # a foreign tax number (GB123456789) is kept; a name or a short number is not
            if not re.search(r'\d', x) or (x.isdigit() and len(x) != 15):
                raise AppError(f'{lab}: a UAE TRN has 15 digits (a foreign tax number may have letters).', n)
        elif _IBAN_NAME.search(n) or _EID_NAME.search(n):   # the same checks as the employee page (IBAN by the company's country,
            from EmployeeProfile.validators import clean_iban_any as clean_iban, clean_emirates_id   # any country (a supplier abroad); Emirates ID with its check digit)
            try:
                v = (clean_iban if _IBAN_NAME.search(n) else clean_emirates_id)(v) or v
            except ValueError as e:
                raise AppError(f'{lab}: {e}', n)
    return v


DATE_PAIRS = (('start', 'end'), ('start_date', 'end_date'), ('date_from', 'date_to'), ('period_from', 'period_to'),
              ('valid_from', 'valid_to'), ('from_date', 'to_date'), ('starts_on', 'ends_on'), ('start_on', 'end_on'),
              ('period_start', 'period_end'), ('date_start', 'date_end'), ('start_at', 'end_at'), ('publish_from', 'publish_to'), ('listed_from', 'listed_to'), ('show_from', 'show_to'))   # v1.73.19 (item 289): CRM › Sales targets saved "To" before "From"


# v1.106.11 (4-way test of 1.106.10, wrong values field by field): amounts, weights, rates and factors that cannot be below zero took
# -1 (a unit of measure with the factor -1 turned every quantity round); (app, register) → fields at least 0, or above 0
NOT_NEGATIVE = {
    ('ZeoCRM', 'opportunity'): ('value',), ('ZeoCRM', 'contract'): ('value',), ('ZeoCRM', 'assignment_rule'): ('min_value',),
    ('ZeoInventory', 'container'): ('weight',), ('ZeoMasters', 'item'): ('weight_kg',),
    ('ZeoJobCost', 'contract'): ('value',), ('ZeoJobCost', 'job'): ('contract_value',), ('ZeoJobCost', 'taskqty'): ('weight',),
    ('ZeoJobCost', 'cashplan'): ('inflow', 'outflow'), ('ZeoJobCost', 'labourrate'): ('ot_mult', 'night_mult', 'weekend_mult', 'holiday_mult'),
    ('ZeoLedger', 'journal'): ('overdraft_limit', 'float_amount'), ('ZeoMfg', 'workcentre'): ('cleanup_min',),
    ('ZeoSales', 'commission_plan'): ('cap',), ('ZeoSales', 'carrier'): ('free_above',), ('ZeoSales', 'loyalty'): ('points_per_unit', 'value_per_point'),
    ('ZeoSales', 'giftcard'): ('initial',),
}
ABOVE_ZERO = {('ZeoCRM', 'uom'): ('factor',), ('ZeoMasters', 'uom'): ('factor',)}


UPPER_LIMITS = {   # v1.107.2 the largest sensible value of a field (app label, register kind) → {field: largest}
    ('ZeoProperty', 'emirate_rule'): {'years_before_increase': 10, 'terms_notice_days': 365, 'eviction_notice_months': 24,
                                      'cap_percent': 100, 'transfer_fee_percent': 100},
}


def _limits(r, obj):
    key = (getattr(r.app, 'label', ''), r.kind)
    for names, strict in ((NOT_NEGATIVE.get(key, ()), False), (ABOVE_ZERO.get(key, ()), True)):
        for n in names:
            if n not in r.form:
                continue
            v = getattr(obj, n, None)
            try:
                bad = v is not None and v != '' and (Decimal(str(v)) <= 0 if strict else Decimal(str(v)) < 0)
            except (InvalidOperation, ValueError):
                bad = False
            if bad:
                lab = label_of(field_of(r.model, n))
                raise AppError(f'{lab} must be more than 0.' if strict else f'{lab} cannot be below 0.', n)
    # v1.107.2 (50-user test): a count of years or days took any number – the UAE rules by emirate were saved with "no increase in
    # the first 2026 years" (a year typed into a years field), and every rent increase at renewal was then refused. Upper limits:
    for n, hi in UPPER_LIMITS.get(key, {}).items():
        if n not in r.form:
            continue
        v = getattr(obj, n, None)
        try:
            bad = v not in (None, '') and Decimal(str(v)) > hi
        except (InvalidOperation, ValueError):
            bad = False
        if bad:
            raise AppError(f'{label_of(field_of(r.model, n))} cannot be more than {hi}.', n)
    # v1.106.11 a colour (proposal design main / accent / cover colour, tag, work centre … colour) took any text, and the proposal PDF
    # then failed ("xxxxxxx" is no colour); a short text field named …colour / …color takes #rgb, #rrggbb or #rrggbbaa (or empty)
    for n in r.form:
        if not (n.endswith('colour') or n.endswith('color')):
            continue
        try:
            fld = r.model._meta.get_field(n)
        except Exception:   # noqa: BLE001
            continue
        if not isinstance(fld, M.CharField) or fld.choices or (fld.max_length or 99) > 9:
            continue
        v = (getattr(obj, n, '') or '').strip()
        if v and not _COLOUR.fullmatch(v):
            raise AppError(f'{label_of(fld)}: enter a colour such as #0f8b8d.', n)


_COLOUR = re.compile(r'#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})')


def validate(r, obj):
    _limits(r, obj)
    for n in r.form:
        if r.link_off(n) or n in r.links:
            continue
        fm = fmeta(r, n)
        if fm['required'] and fm['type'] != 'm2m':
            v = getattr(obj, n + '_id' if fm['type'] == 'fk' else n, None)
            if v in (None, ''):
                raise AppError(f'{fm["label"]} is required.', n)
    # v1.67.19 (field check): an end before its start was saved on every register (surveys, 360° reviews …)
    for a, b in DATE_PAIRS:
        if a in r.form and b in r.form:
            x, y = getattr(obj, a, None), getattr(obj, b, None)
            try:
                if x and y and y < x:
                    raise AppError(f'{label_of(field_of(r.model, b))} must be on or after {label_of(field_of(r.model, a)).lower()}.', b)
            except TypeError:
                pass


def _doc_date(obj):
    """v1.106.16 (yearly numbering): the date a new record is numbered by – its document / posting / order date, today without one."""
    import datetime as _dt
    for n in ('document_date', 'date', 'order_date', 'invoice_date', 'bill_date', 'posting_date', 'issue_date', 'request_date'):
        v = getattr(obj, n, None)
        if isinstance(v, _dt.date):
            return v
        if isinstance(v, str) and len(v) >= 10:
            try:
                return _dt.date.fromisoformat(v[:10])
            except ValueError:
                pass
    return None


def save(r, obj, f, request, creating):
    old = r.model.objects.get(pk=obj.pk) if obj.pk else None
    with transaction.atomic():
        if not creating and obj.pk:
            # v1.106.13 (QA 5/16 – two users at once): the record locked and read again; a change saved while someone else
            # posts / confirms it waits for them and is then refused (before: the edit of a draft could land on a posted document)
            fresh = r.model.objects.select_for_update().filter(pk=obj.pk).first()
            if fresh is None:
                raise AppError('This record was deleted meanwhile.', status=409)
            if r.edit_when and not r.edit_when(fresh):
                raise AppError('Someone else has just moved this record on – it can no longer be changed here. Refresh it.', status=409)
            # v1.107.10 (QA 5/16 – two users save the same form at the same moment): the form's stamp checked again on the record as
            # locked now. The check before the lock (views.patch) saw the same unchanged record for both users, both saves went through and
            # the second wrote the whole form back over the first user's change (the notes typed by one user lost). Now the second save
            # waits for the first and is refused like a save from a tab opened earlier ("changed … after you opened it", 409).
            if request is not None and hasattr(getattr(request, 'data', None), 'get') and request.data.get('_stamp'):
                check_stamp(r, fresh, request)
            # v1.106.16 (QA 5/16 E1): the fields this save does not send are taken from the record as saved now – two users who
            # change different fields of the same record at the same moment both keep their change (before: the second save wrote
            # back the first user's field with the value it had read before the first save)
            sent = set(getattr(f, 'd', {}) or {})
            for fld in r.model._meta.concrete_fields:
                if fld.primary_key or fld.name in sent or fld.attname in sent:
                    continue
                setattr(obj, fld.attname, getattr(fresh, fld.attname))
            old = fresh
        m2m = assign(r, obj, f, request, creating)
        if creating:
            if r.number and not (getattr(obj, 'number', '') and 'number' in r.form):   # v1.73.2: a code the user typed is kept
                obj.number = r.app.next_number(r.number[0], r.number[1], on=_doc_date(obj))   # v1.106.16 the year of the document's date
            if r.defaults:
                try:
                    r.defaults(obj, request)
                except ObjectDoesNotExist:
                    validate(r, obj)     # a required choice is missing: say which
                    raise
            if r.review and hasattr(obj, 'review_status'):
                obj.review_status = 'reviewed'   # made by the company itself
        if has_branch(r.model):                # v1.22.0
            if creating and not obj.branch_id:
                obj.branch_id = derive_branch(obj) or default_branch(request, strict=True)
                if not obj.branch_id and request is not None:
                    if must_choose_branch(r, request):
                        # v1.105.1 a user of several branches: the record is not put in the first of them without asking
                        raise AppError('Choose the branch.', 'branch')
                    obj.branch_id = default_branch(request)
            b = branch_ids(request)
            if b is not None and obj.branch_id and obj.branch_id not in b and (creating or obj.branch_id != getattr(old, 'branch_id', None)):
                raise AppError('Choose one of your branches.', 'branch', status=403)
        if request is not None:                # v1.105.1 location-level control: only the user's locations
            ok_, msg_ = location_save_ok(request, r.model, creating)
            if not ok_:
                raise AppError(msg_, status=403)
        if not has_branch(r.model) and branch_link(r.model):   # v1.105.1 a line / child record: its parent must be in one of the user's branches
            b = branch_ids(request)
            pb = branch_of(obj)
            if b is not None and pb and pb not in b:
                raise AppError('This belongs to a branch you do not work in.', status=403)
        validate(r, obj)
        if getattr(r, 'dyn', None):   # v1.67.27
            if r.dyn_prepare:
                r.dyn_prepare(obj, request, creating)
            dyn_prune(r, obj, request)
            dyn_validate(r, obj, request)
        plain_row = getattr(obj, 'row_type', 'item') != 'item'   # v1.86.0 (#222) a section, note or text row: no item checks
        if plain_row:
            from . import docrows as DR
            if r.edit_when and not r.edit_when(obj):
                raise AppError('The rows of this document are not changed any more.', status=409)
            DR.normalise(obj)
        if r.check and not plain_row:
            r.check(obj, request, old)
        if r.saver and not plain_row:
            res = r.saver(obj, request, creating, old)
            obj = res if isinstance(res, r.model) else obj
        else:
            obj.save()
        for n, ids in m2m.items():
            rel = field_of(r.model, n).related_model
            getattr(obj, n).set(rel.objects.filter(pk__in=ids))
        if creating:
            r.app.event(r.kind, obj.pk, f'Created by {user_name(request.user)}', request.user)
            for x in f.filelist('files'):
                r.app.file_model.objects.create(model=r.kind, object_id=obj.pk, file=x, name=x.name[:255], size=x.size or 0, uploaded_by=request.user)
        elif old is not None:
            changed = []
            for n in r.form:
                fld = field_of(r.model, n)
                if isinstance(fld, M.ManyToManyField):
                    continue
                if getattr(old, fld.attname) != getattr(obj, fld.attname):
                    changed.append(label_of(fld) + (' (restricted)' if n in r.restricted else ''))
            if getattr(r, 'dyn', None):   # v1.67.27 dynamic fields in the history, with the old and new value
                ov, nv = dyn_raw(r, old), dyn_raw(r, obj)
                for name, df in dyn_map(r, request).items():
                    a_, b_ = ov.get(df['code']), nv.get(df['code'])
                    if a_ != b_:
                        changed.append(f'{df.get("label") or df["code"]} ({dyn_show(df, a_) or "–"} → {dyn_show(df, b_) or "–"})')
            if changed:
                r.app.event(r.kind, obj.pk, 'Changed: ' + ', '.join(changed), request.user)
    return obj


def default_branch(request, strict=False):
    """New records: the user's only branch, or the branch of their employee record (None when it is open).
    strict (v1.105.1, the app screens): a user of several branches whose employee branch is not one of them gets None – they choose;
    otherwise (code that must have a branch) the first of their branches, as before."""
    b = branch_ids(request)
    if b and len(b) == 1:
        return b[0]
    c = ctx(request)
    e = getattr(c, 'emp', None) if c else None
    eb = getattr(e, 'emp_branch_id_id', None) if e is not None else None
    if eb and (b is None or eb in b):
        return eb
    if strict:
        return None
    return b[0] if b else None


def must_choose_branch(r, request):
    """v1.105.1 a new record of a user limited to several branches, with the Branch field on the form: they must choose one"""
    try:
        b = branch_ids(request)
    except Exception:   # noqa: BLE001
        return False
    return bool(b) and len(b) > 1 and 'branch' in tuple(r.form) and not r.link_off('branch')


import contextvars as _cv   # noqa: E402
_ROLES_PASS = _cv.ContextVar('zeo_roles_pass', default=False)


def refused_for_rights(a, obj, request):
    """v1.106.9 (bulk test gap 37): True when a refused action would be allowed with the roles of the app – the refusal is about the
    user's rights, not the record's state (a salesperson invoicing got '"Invoice" is not possible now.')"""
    if a.allowed is None:
        return True
    tok = _ROLES_PASS.set(True)
    try:
        return bool(a.allowed(obj, request))
    except Exception:   # noqa: BLE001
        return False
    finally:
        _ROLES_PASS.reset(tok)


# v1.107.15 / 1.107.16 (QA 6/16 on 1.107.14, the 50-user retest and the manual test of 1.107.14) the actions that print or send the
# document with its prices. On a register whose printed document is refused to a user who may not see its restricted fields
# (pdf_restricted: store staff on sales / purchase orders), these are refused too, and not offered – "Print as…", the commercial invoice,
# the pro-forma and the proposal printed every price the order page hides. Three teams' fixes joined: their action names, any print /
# design / mail action by its kind, and an action whose name or label says it prints, e-mails or makes a PDF.
PRICED_DOC_ACTIONS = frozenset({'print_as', 'pdf', 'email', 'whatsapp', 'edi', 'comm_invoice', 'proforma', 'proforma_make', 'proposal',
                                'proposal_pages', 'accept_link', 'print', 'send_pdf', 'voucher', 'preview', 'send', 'share', 'download', 'export'})
PRINT_ACT_CLASSES = frozenset({'PrintAs', 'PrintAct', 'DesignAct', 'MailAct', 'WhatsAppAct'})
PRINT_ACTIONS = PRICED_DOC_ACTIONS   # v1.107.16 the name one of the fixes used


def _prints(a):
    n, lab = str(getattr(a, 'name', '') or ''), str(getattr(a, 'label', '') or '')
    return (n in PRICED_DOC_ACTIONS or type(a).__name__ in PRINT_ACT_CLASSES or 'pdf' in n.lower() or '(PDF)' in lab
            or lab.lower().startswith(('print', 'e-mail', 'whatsapp')))


def priced_doc_refused(r, a, obj, request):
    if not getattr(r, 'pdf_restricted', False) or not r.restricted or not _prints(a):
        return False
    try:
        o = obj[0] if isinstance(obj, (list, tuple)) and obj else (None if isinstance(obj, (list, tuple)) else obj)
        return not r.show_restricted(request, o)
    except Exception:   # noqa: BLE001
        return True


prints_hidden = print_refused = priced_doc_refused   # v1.107.15 / 1.107.16 the names the other fixes used


def action_ok(r, a, obj, request):
    """An action with its own rule decides alone (state AND rights); without one only managers may run it."""
    if priced_doc_refused(r, a, obj, request):
        return False   # v1.107.15 no printed / sent prices for a user the register hides them from
    if not isinstance(obj, (list, tuple)) and getattr(a, 'name', '') not in SAFE_WHILE_WAITING and waiting_approval(obj):
        return False   # v1.107.2 (QA 8/16): a record waiting for an approval is not posted, confirmed or changed by an action
    return bool(a.allowed(obj, request)) if a.allowed is not None else r.manages(request)


# v1.107.2 (QA 8/16): a record sent for approval in ZEO Flow (Automation › Approval flows – a supplier bill, a payment, a stock
# adjustment, a custom record …) could still be changed and posted while it waited: the approval decided nothing. While a
# request is pending, the record cannot be changed, deleted or moved on by its actions; printing, previews and copies stay.
# Recall the request (My approvals › Cancel) to change it.
SAFE_WHILE_WAITING = {'preview', 'copy', 'duplicate', 'print', 'pdf', 'send', 'email', 'share', 'download', 'export', 'voucher'}


def waiting_approval(obj):
    """'' or the name of the approval flow the record waits for (kept on the object for the request)."""
    if obj is None or getattr(obj, 'pk', None) is None:
        return ''
    cached = getattr(obj, '_zeo_waiting', None)
    if cached is not None:
        return cached
    name = ''
    try:
        from ZeoFlow import registry as FR
        from ZeoFlow.models import ApprovalRequest
        q = ApprovalRequest.objects.filter(model=FR.model_key(type(obj)), object_id=str(obj.pk), status='pending').select_related('flow').first()
        name = q.flow.name if q else ''
    except Exception:   # noqa: BLE001 – ZEO Flow not installed / not migrated
        name = ''
    try:
        obj._zeo_waiting = name
    except Exception:   # noqa: BLE001
        pass
    return name


def need_not_waiting(obj, what='changed'):
    name = waiting_approval(obj)
    if name:
        raise AppError(f'This record is waiting for approval ("{name}") – it can be {what} after the decision. '
                       f'To change it now, recall it (My approvals › Cancel).', status=409)


def xact_lock(*parts):
    """v1.106.13 (QA 5/16): a PostgreSQL transaction lock on a key (released at commit / rollback) – a "does it exist already?"
    check that has no unique index behind it (a supplier's bill number, the stock of an item in a warehouse) is made by one user
    at a time; the second waits, then sees what the first saved. Nothing outside a transaction (autocommit) – no effect there."""
    import hashlib
    if not connection.in_atomic_block or connection.vendor != 'postgresql':
        return
    h = hashlib.blake2b('|'.join(str(p) for p in parts).encode('utf-8'), digest_size=8).digest()
    a_, b_ = int.from_bytes(h[:4], 'big', signed=True), int.from_bytes(h[4:], 'big', signed=True)
    with connection.cursor() as c:
        c.execute('SELECT pg_advisory_xact_lock(%s, %s)', [a_, b_])


def locked_again(r, obj, a, request):
    """v1.106.13 (QA 5/16 – two users at once): inside the action's transaction, the record locked and read again, and the action
    checked again on what is saved now – a second user who pressed the same button at the same moment waits for the first and is
    refused instead of posting / approving / delivering a second time."""
    fresh = r.model.objects.select_for_update().filter(pk=obj.pk).first()
    if fresh is None:
        raise AppError('This record was deleted meanwhile.', status=409)
    if not action_ok(r, a, fresh, request):
        st = getattr(fresh, 'status', None)
        disp = getattr(fresh, 'get_status_display', None)
        now = f' – it is {disp().lower()} now' if (st and callable(disp)) else ''
        raise AppError(f'"{a.label}" is not possible any more{now}: someone else has just changed this record. Refresh it.', status=409)
    return fresh


def run_action(r, obj, request, name, data):
    """Run a workflow action from code (used by links and portals); same checks as the API."""
    a = next((x for x in r.actions if x.name == name), None)
    if a is None:
        raise AppError('Unknown action.')
    if not action_ok(r, a, obj, request):
        raise AppError(f'"{a.label}" is not possible now.')
    with transaction.atomic():   # v1.106.13 locked and checked again (links / portals: two people at once)
        obj = locked_again(r, obj, a, request)
        return a.run(obj, request, data)



def _company_perms():   # v1.22.0: only the users of the open company (see AccessControl.access.company_perms)
    from AccessControl.access import company_perms
    return company_perms()


def _opt_by_text(r, opt, text):
    """v1.106.11 the record of a register's list whose name / code / number is the text (exactly, case ignored) – one only, else None"""
    o = r.app.options.get(opt) if opt else None
    if not o:
        return None
    try:
        qs = o[0]()
        flds = [f for f in (o[2] or ()) if '__' not in f]
        from django.db.models import Q
        q = Q()
        for f in flds:
            q |= Q(**{f'{f}__iexact': str(text).strip()})
        ids = list(qs.filter(q).values_list('pk', flat=True)[:2]) if flds else []
        return ids[0] if len(ids) == 1 else None
    except Exception:   # noqa: BLE001
        return None
