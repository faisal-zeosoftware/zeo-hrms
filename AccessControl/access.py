"""
Central company / branch / role access control for every DRF view.

Installed once at start-up (AccessControl.apps.ready):

* ZeoAccess is added in front of each view's own permission classes:
    - login is required (except the login / OTP / password-reset endpoints);
    - the company in ?schema= must be one of the user's companies;
    - writes need the group permission add_/change_/delete_<model>, except
      self-service records (requests that belong to the user's own employee);
    - when a branch-restricted user creates or changes a record, its branch /
      employee must be in one of the user's branches.
* filter_queryset is wrapped so every list, detail, update and delete only
  sees rows the user may see:
    - company admin (superuser / company superuser): everything;
    - user holding view_<model>: only rows of the branches assigned in
      "User branch access" (no assignment -> own branch for ESS, none otherwise);
    - user without view_<model> (ESS): own rows, rows where they are the
      approver / delegate / user, and their team's leave and attendance rows.
      Reference data (leave types, departments ...) stays readable;
      company-wide confidential tables (payroll runs, groups, permissions)
      are hidden.

A view can opt out with `zeo_access = False` (permission) or
`zeo_scope = False` (row filter) when it applies equivalent rules itself.
"""
import logging
from django.db import connection
from django.db.models import Q, ForeignKey, OneToOneField, ManyToManyField
from rest_framework import permissions
from Translations.i18n import tr  # v1.15.0 language packs: messages in the user's language

logger = logging.getLogger(__name__)

PUBLIC_PATHS = (
    '/users/token/', '/users/2fa/login/', '/users/sso/discover/', '/users/sso/start/', '/users/sso/oidc/', '/users/sso/saml/',
    '/users/sso/exchange/', '/users/sso/device/', '/scim/',   # v1.54.0 single sign-on (before a login exists), SCIM (its own token)
    '/users/validate-credentials/', '/users/verify-otp/', '/users/send-otp/',
    '/users/send-reset-otp/', '/users/verify-reset-otp/', '/users/reset-password/',
    '/users/ess-send-reset-otp/', '/users/ess-verify-reset-otp/', '/users/ess-reset-password/',
    '/users/sign-in-link/',   # v1.56.0 choose the password from the e-mail link (setup guide)
    '/users/activate/', '/users/first-check/',   # v1.62.0 activation without e-mail, the default password's extra check
    '/cloud/api/signup/', '/cloud/api/jobs/',   # v1.23.0 ZEO Cloud sign-up (before a login exists)
    '/cloud/api/refer/', '/cloud/api/partners/apply/',   # v1.107.0 become a referrer, apply as a partner (before a login exists)
    '/mobile/api/info/', '/mobile/api/unlock/', '/mobile/api/crash/',   # v1.107.2 crash reports from the app
    '/zeo-apps/dms/s/',   # v1.70.1 Document Center: an external share link (its own token, expiry and revoke)
    '/zeo-apps/dms/p/', '/zeo-apps/dms/sign/',   # v1.73.9 Document Center: the upload link and the signing link (their own token and expiry)
    '/licence/api/enterprise-request/',   # v1.28.0 Enterprise request (sign-up page, before a login exists)   # v1.25.0 mobile app: server check, fingerprint unlock
    '/licence/api/remote/activate/',   # v1.107.2 (QA 17) Adept's licence server: online activation from Enterprise servers (no login there)
)
# APIViews without a model that show company-wide data: back-office users only
BACKOFFICE_VIEWS = {
    'ESSUserListView', 'UpdateESSUserView', 'save_notification_settings', 'ApplyOpeningsAPIView',
    'EmployeeAttendanceSummaryAPIView', 'MonthwiseAccrualSimulationView', 'LeaveResetPreviewAPIView',
    'SIFDataView', 'BenefitLiabilityAPIView', 'NoEssUerListView', 'TenantUserListView',
    'GroupPermTenantUserListView', 'ImmediateRejectAPIView',
}
# v1.106.13 (security test) the HR app(s) whose rights a back-office page needs (any right of one of them)
BACKOFFICE_APPS = {
    'ESSUserListView': ('EmpManagement',), 'UpdateESSUserView': ('EmpManagement',),
    'ApplyOpeningsAPIView': ('calendars', 'LeavePolicy'), 'MonthwiseAccrualSimulationView': ('calendars', 'LeavePolicy'),
    'LeaveResetPreviewAPIView': ('calendars', 'LeavePolicy'), 'ImmediateRejectAPIView': ('calendars', 'LeavePolicy'),
    'EmployeeAttendanceSummaryAPIView': ('calendars', 'AttendancePlus'),
    'SIFDataView': ('PayrollManagement', 'PayrollPlus', 'PayrollExtras'), 'BenefitLiabilityAPIView': ('PayrollManagement', 'PayrollPlus', 'PayrollExtras'),
}
# company-wide confidential tables with no employee / user link
CONFIDENTIAL = {'payrollrun', 'group', 'permission', 'usertenantpermissions', 'userbranchaccess'}
# v1.56.1 set-up and HR-only tables a login without the add right never creates itself (model-name words)
SELF_ADD_DENY = ('workflow', 'level', 'notif', 'escalation', 'rule', 'template', 'policy', 'setting', 'access', 'approval', 'allocation',
                 'permission', 'overtime', 'monthlyattendance', 'balance', 'payslip', 'salary', 'transaction', 'opening', 'accrual', 'recheck')
# v1.62.0 own requests whose model name contains one of the words above
SELF_ADD_ALLOW = {'advancesalaryrequest'}
# v1.73.1 (ESS test B1) attendance results are made by punches and approved corrections – a login without the HR right could
# POST / PATCH / DELETE its own attendance row (calendars/api/attendance/) and turn an absent day into a present day with overtime
SELF_RECORD_DENY = {'attendance', 'attendanceday', 'attendancelog', 'punch', 'sessionattendance', 'monthlyattendancesummary'}
# employee-linked tables a reporting manager may read for their team
TEAM_KEYWORDS = ('leave', 'attendance', 'shift', 'overtime', 'latein', 'lateinearly', 'timesheet', 'rejoin', 'task')
EMP_FIELD_PRIORITY = ('employee', 'emp_id', 'emp', 'employee_id', 'emp_master', 'requested_employee')
BRANCH_FIELD_PRIORITY = ('branch', 'emp_branch_id', 'branch_id', 'brnch', 'work_location')
# audit columns (created_by ...) do not make a row personal
AUDIT_WORDS = ('created', 'updated', 'modified', 'deleted', 'changed')
VERBS = {'list': 'view', 'retrieve': 'view', 'create': 'add', 'update': 'change',
         'partial_update': 'change', 'destroy': 'delete', 'metadata': 'view'}

_cache = {}


def _models():
    from EmpManagement.models import emp_master
    from OrganisationManager.models import brnch_mstr
    from UserManagement.models import CustomUser, company
    return emp_master, brnch_mstr, CustomUser, company


def _pick(fields, priority):
    names = {f.name: f for f in fields}
    for p in priority:
        if p in names:
            return names[p]
    return fields[0] if fields else None


def emp_path(model):
    """ORM path from model to emp_master ('' for emp_master itself, None if unlinked)."""
    key = ('emp', model)
    if key in _cache:
        return _cache[key]
    Emp, _, _, _ = _models()
    path = None
    if model is Emp:
        path = ''
    else:
        direct = [f for f in model._meta.get_fields() if isinstance(f, (ForeignKey, OneToOneField)) and f.related_model is Emp]
        f = _pick(direct, EMP_FIELD_PRIORITY)
        if f:
            path = f.name
        else:  # one hop: payslip component -> payslip -> employee
            for f in model._meta.get_fields():
                if isinstance(f, (ForeignKey, OneToOneField)) and f.related_model not in (None, model) and f.related_model._meta.app_label != 'UserManagement':
                    inner = [g for g in f.related_model._meta.get_fields() if isinstance(g, (ForeignKey, OneToOneField)) and g.related_model is Emp]
                    g = _pick(inner, EMP_FIELD_PRIORITY)
                    if g:
                        path = f'{f.name}__{g.name}'
                        break
    _cache[key] = path
    return path


def user_fields(model):
    key = ('user', model)
    if key not in _cache:
        _, _, User, _ = _models()
        _cache[key] = [f.name for f in model._meta.get_fields()
                       if isinstance(f, (ForeignKey, OneToOneField, ManyToManyField)) and f.related_model is User
                       and not f.auto_created and not any(k in f.name for k in AUDIT_WORDS)]
    return _cache[key]


# v1.107.10 (QA 1 by hand, B1079-07): the requests an approver may read – the approval screens of some requests (asset requests)
# read the request list itself, and a reporting manager without the view right saw "Nothing is waiting for your approval" next to
# "Waiting for Me 1". A request is readable by the users its approval rows name (approver, delegate), whatever their rights.
APPROVER_REQUEST_WORDS = ('request', 'application', 'resignation', 'requisition')


def approver_paths(model):
    """['approvals__approver', …] – the paths from a request to the users its approval rows name (none for other models)"""
    key = ('approver', model)
    if key not in _cache:
        out = []
        name = model._meta.model_name
        if any(w in name for w in APPROVER_REQUEST_WORDS):
            for rel in model._meta.related_objects:
                if rel.one_to_many and 'approv' in rel.related_model._meta.model_name:
                    out += [f'{rel.get_accessor_name()}__{f}' for f in user_fields(rel.related_model) if f != 'acted_by']
        _cache[key] = out
    return _cache[key]


def branch_path(model):
    """(path, is_m2m) from model to brnch_mstr, or (None, False)."""
    key = ('branch', model)
    if key in _cache:
        return _cache[key]
    Emp, Branch, _, _ = _models()
    res = (None, False)
    direct = [f for f in model._meta.get_fields()
              if isinstance(f, (ForeignKey, OneToOneField, ManyToManyField)) and f.related_model is Branch and not f.auto_created]
    f = _pick(direct, BRANCH_FIELD_PRIORITY)
    if model is Branch:
        res = ('id', False)
    elif f:
        res = (f.name, isinstance(f, ManyToManyField))
    else:
        ep = emp_path(model)
        if ep:
            res = (f'{ep}__emp_branch_id', False)
        elif ep == '':
            res = ('emp_branch_id', False)
    _cache[key] = res
    return res


def request_schema(request):
    """Company schema the request works on: the active one, or ?schema= for /users/ endpoints."""
    if connection.schema_name != 'public':
        return connection.schema_name
    s = request.GET.get('schema') if hasattr(request, 'GET') else None
    return s if s and s != 'public' else None


# v1.106.9 rights cache: (schema, user id) → (read at, version, tenant superuser, codes, qualified codes)
import time
import threading as _thr
_RIGHTS = {}
_RIGHTS_VERSION = [0]
_RIGHTS_TTL = 60.0
_RIGHTS_LOCK = _thr.Lock()


def _shared_version():
    """the rights version shared by every server process (the Django cache – Redis in production)"""
    try:
        from django.core.cache import cache
        return cache.get('zeo:rights_version') or 0
    except Exception:   # noqa: BLE001
        return 0


def _rights_cached(schema, uid):
    if not uid:
        return None
    v = _RIGHTS.get((schema, uid))
    if v is None or time.monotonic() - v[0] > _RIGHTS_TTL:
        return None
    _RIGHTS_VERSION[0] = _shared_version()
    if v[1] != _RIGHTS_VERSION[0]:
        return None
    return v[2], set(v[3]), set(v[4])


def forget_rights(*_a, **_k):
    """any change to groups, permissions or a user's groups: every cached right is read again"""
    with _RIGHTS_LOCK:
        _RIGHTS.clear()
        try:
            from django.core.cache import cache
            try:
                _RIGHTS_VERSION[0] = cache.incr('zeo:rights_version')
            except ValueError:   # not set yet
                cache.set('zeo:rights_version', 1, None)
                _RIGHTS_VERSION[0] = 1
        except Exception:   # noqa: BLE001
            _RIGHTS_VERSION[0] += 1


def _connect_rights_signals():
    from django.db.models.signals import m2m_changed, post_save, post_delete
    from django.contrib.auth.models import Group, Permission
    try:
        from tenant_users.tenants.models import UserTenantPermissions as _UTP
        m2m_changed.connect(forget_rights, sender=_UTP.groups.through, dispatch_uid='zeo_rights_utp_groups')
        post_save.connect(forget_rights, sender=_UTP, dispatch_uid='zeo_rights_utp_save')
        post_delete.connect(forget_rights, sender=_UTP, dispatch_uid='zeo_rights_utp_del')
        if hasattr(_UTP, 'user_permissions'):
            m2m_changed.connect(forget_rights, sender=_UTP.user_permissions.through, dispatch_uid='zeo_rights_utp_perms')
    except Exception:   # noqa: BLE001
        pass
    m2m_changed.connect(forget_rights, sender=Group.permissions.through, dispatch_uid='zeo_rights_group_perms')
    for m in (Group, Permission):
        post_save.connect(forget_rights, sender=m, dispatch_uid=f'zeo_rights_save_{m.__name__}')
        post_delete.connect(forget_rights, sender=m, dispatch_uid=f'zeo_rights_del_{m.__name__}')


class Ctx:
    """Per-request facts about the user (computed once)."""

    def __init__(self, request, schema):
        from django_tenants.utils import schema_context
        with schema_context(schema or 'public'):
            self._load(request, schema)

    def model_right(self, verb, model):
        """v1.105.1 view / add / change / delete of this model, with its app: several apps have a model of the same name (Sales and
        Purchase "order", POS and HR "shift", Accounting and HR "document") – the right of one is not the right of the other"""
        m = model._meta
        return f'{m.app_label}.{verb}_{m.model_name}' in self.qcodes

    def _load(self, request, schema):
        from tenant_users.tenants.models import UserTenantPermissions
        from OrganisationManager.models import UserBranchAccess
        Emp, _, _, _ = _models()
        self.user = u = request.user
        self.tenant_schema = schema or 'public'
        self.admin = bool(u.is_superuser)
        self.codes = set()
        self.qcodes = set()   # v1.105.1 the same rights with their app ('ZeoSales.view_order'): Sales and Purchase both have an "order"
        # v1.106.9 the rights of a user in a company are read once a minute, not on every request (a company administrator has some
        # 5,000 permission codes: about 0.2 s of every API call); any change to groups, their permissions or a user's groups clears it
        hit = _rights_cached(self.tenant_schema, getattr(u, 'pk', None)) if self.tenant_schema != 'public' else None
        if hit is not None:
            su, self.codes, self.qcodes = hit
            self.admin = self.admin or su
        else:
            utp = UserTenantPermissions.objects.filter(profile=u).first() if self.tenant_schema != 'public' else None
            if utp:
                self.admin = self.admin or bool(utp.is_superuser)
                # v1.106.10 (merged from the 1.106.9 sweep) the codes read as values in one query – building every group, right and content
                # type as objects took most of the time of a call for a login with many roles
                from django.contrib.auth.models import Permission
                gids = list(utp.groups.values_list('id', flat=True))
                if gids:
                    for code, label in Permission.objects.filter(group__id__in=gids).values_list('codename', 'content_type__app_label').distinct():
                        self.codes.add(code)
                        self.qcodes.add(f'{label}.{code}')
            if self.tenant_schema != 'public' and getattr(u, 'pk', None):
                _RIGHTS[(self.tenant_schema, u.pk)] = (time.monotonic(), _shared_version(), bool(utp and utp.is_superuser), frozenset(self.codes), frozenset(self.qcodes))
                self.codes, self.qcodes = set(self.codes), set(self.qcodes)
        self.emp = Emp.objects.filter(users=u).first() if self.tenant_schema != 'public' else None
        self.backoffice = self.admin or bool(self.codes)
        self.branches = None
        _every = False
        if not self.admin and self.tenant_schema != 'public':   # v1.67.6 (setup) item 12: the "Company administrators" group = every branch
            try:
                from ZeoApps.adminbranches import every_branch
                _every = every_branch(u)
            except Exception:
                _every = False
        if not self.admin and not _every and self.tenant_schema != 'public':
            ids = list(UserBranchAccess.objects.filter(user=u).values_list('branch__id', flat=True))
            ids = [i for i in ids if i]
            if not ids and self.emp and self.emp.emp_branch_id_id:
                ids = [self.emp.emp_branch_id_id]
            # v1.67.19: no branch row and no linked employee = every branch the rights allow (as Settings › Users says:
            # "Users without a row here see every branch their rights allow"); before, such a back-office user saw nothing
            self.branches = None if (not ids and not self.emp and self.backoffice) else ids
        # v1.62.0 ui: ONE branch filter for every list and report – the branches ticked in the top bar come with each call
        # (X-Branch-Ids, only when the user narrowed the choice). For reading only, and only inside the user's own branches:
        # the selection can narrow, never widen (ids outside the allowed ones are dropped; nothing left = the header is ignored).
        self.pick = None
        try:
            raw = request.META.get('HTTP_X_BRANCH_IDS', '') if self.tenant_schema != 'public' else ''
            if raw and getattr(request, 'method', 'GET') in permissions.SAFE_METHODS:
                ids = [int(x) for x in str(raw).split(',') if x.strip().isdigit()][:200]
                if self.branches is not None:
                    ids = [i for i in ids if i in self.branches]
                else:
                    from OrganisationManager.models import brnch_mstr
                    ids = list(brnch_mstr.objects.filter(id__in=ids).values_list('id', flat=True))
                if ids:
                    self.pick = ids
                    self.branches = ids
        except Exception:
            self.pick = None


def staff_only(request):
    """v1.107.2 (QA 7/16) settings data an employee login must not read (every user's e-mail address, the WPS employer IDs): an
    administrator, a staff user, or a self-service user given a template / settings right"""
    c = ctx(request)
    if c.admin or not getattr(request.user, 'is_ess', False):
        return True
    return any(('template' in q.lower() or 'setting' in q.lower()) for q in (c.qcodes or ()))


def ctx(request):
    schema = request_schema(request) or 'public'
    c = getattr(request, '_zeo_ctx', None)
    if c is None or c.tenant_schema != schema:
        c = Ctx(request, schema)
        request._zeo_ctx = c
    return c


def view_model(view):
    qs = getattr(view, 'queryset', None)
    if qs is not None:
        return qs.model
    sc = getattr(view, 'serializer_class', None)
    meta = getattr(sc, 'Meta', None)
    return getattr(meta, 'model', None)


def verb_for(request, view):
    action = getattr(view, 'action', None)
    if action in VERBS:
        return VERBS[action]
    if request.method in permissions.SAFE_METHODS:
        return 'view'
    return {'POST': 'add', 'DELETE': 'delete'}.get(request.method, 'change') if not action else 'change'


def _values(v):
    if isinstance(v, (list, tuple)):
        return [x for x in v if x not in (None, '')]
    if v in (None, ''):
        return []
    if isinstance(v, str) and ',' in v:
        return [x.strip() for x in v.split(',') if x.strip()]
    return [v]


def _data(request):
    d = request.data
    try:
        if hasattr(d, 'lists'):
            # v1.106.9 (rights test H6): form-data keeps every value of a repeated key. QueryDict.dict() kept only the LAST one, so
            # "branch=<other>&branch=<own>" passed the branch check while the serializer saved both branches (many-to-many fields).
            return {k: (v if len(v) > 1 else (v[0] if v else None)) for k, v in d.lists()}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


class CompanyGate(permissions.BasePermission):
    """v1.105.1 a signed-in login asks a company it is not a user of (?schema=): refused, also on the views that check their rights
    themselves (zeo_access = False) – some of them answered another company's settings and lists to any signed-in login."""
    message = 'You do not have access to this company.'

    def has_permission(self, request, view):
        user = getattr(request, 'user', None)
        if not user or not getattr(user, 'is_authenticated', False) or getattr(user, 'is_superuser', False) or not hasattr(user, 'tenants'):
            return True
        schema = request_schema(request)
        if schema and not user.tenants.filter(schema_name=schema).exists():
            self.message = tr('You do not have access to this company.')
            return False
        return True


# v1.106.13 (security test): tables that hold rights – changed only with their own right, never one's own row (ZeoAccess)
RIGHTS_MODELS = {'permissions.usertenantpermissions', 'auth.group', 'auth.permission', 'zeocloud.platformadmin', 'zeocloud.companyaccess',
                 'zeocloud.companyadmin', 'zeogroup.grouprole', 'organisationmanager.userbranchaccess', 'orgstructure.userlocationaccess',
                 'zeoledger.postingright', 'zeoadmin.accessgrant', 'zeoadmin.securityright', 'askzeo.agentpermission', 'zeodocs.docgrant'}


def is_rights_model(model):
    try:
        return f'{model._meta.app_label.lower()}.{model._meta.model_name}' in RIGHTS_MODELS   # label_lower keeps the app's capitals
    except Exception:
        return False


def _names_self(request, model, user):
    """the request gives rights to the signed-in login itself (a user / profile field of the posted data is the login)"""
    data = _data(request)
    for f in set(user_fields(model)) | {'profile', 'user'}:
        if any(str(v) == str(user.pk) for v in _values(data.get(f))):
            return True
    return False


STD_ACTIONS = {'create', 'update', 'partial_update', 'destroy', 'list', 'retrieve', 'metadata', None}
# v1.106.16 list-level actions an employee uses on its own records (each checks the employee itself)
SELF_SERVICE_LIST_ACTIONS = {'check_in', 'check_out', 'punch', 'enroll_face', 'recheck_location', 'create_eos_by_employee', 'generate',
                             'check', 'read_receipt', 'submit'}


class ZeoAccess(permissions.BasePermission):
    message = 'You do not have permission to do this.'

    def has_permission(self, request, view):
        path = request.path
        if path.startswith(PUBLIC_PATHS):
            return True
        user = request.user
        if not user or not user.is_authenticated:
            self.message = tr('Please log in.')
            return False
        schema = request_schema(request)
        if schema and not user.is_superuser and not user.tenants.filter(schema_name=schema).exists():
            self.message = tr('You do not have access to this company.')
            return False
        model = view_model(view)
        Emp, Branch, User, Company = _models()
        if model is User and request.method not in permissions.SAFE_METHODS and not user.is_superuser:
            # nobody but a superuser can hand out superuser / staff rights or companies they do not administer
            data = _data(request)
            if any(str(v).lower() in ('true', '1', 'on', 'yes') for k in ('is_superuser', 'is_staff') for v in _values(data.get(k))):   # v1.106.9 every value of a repeated key
                self.message = tr('Only a system administrator can grant administrator rights.')
                return False
            if 'tenants' in data:
                from django_tenants.utils import schema_context
                from tenant_users.tenants.models import UserTenantPermissions
                for tid in _values(data.get('tenants')):
                    comp = Company.objects.filter(pk=tid).first() if str(tid).isdigit() else None
                    if comp is None:
                        continue
                    with schema_context(comp.schema_name):
                        ok = _zeo_is_admin(user)
                    if not ok or not user.tenants.filter(pk=comp.pk).exists():
                        self.message = tr('You can only add users to companies you administer.')
                        return False
        if model is Company:
            if request.method in permissions.SAFE_METHODS:
                return True
            if request.method == 'POST' and not getattr(view, 'detail', False):
                # v1.106.16: a ZEO Cloud account owner creates a company for the account with the full form (the view checks the
                # owner, the plan's company limit and the licences – UserManagement.views._cloud_account_check)
                return user.is_superuser or _cloud_account_owner(request, user)
            return True  # object check: admin of that company
        if not schema:
            return True
        c = ctx(request)
        if c.admin:
            return True
        if model is not None and is_rights_model(model) and request.method not in permissions.SAFE_METHODS:
            # v1.106.13 (security test): a login without rights could PATCH its OWN rights row (it names the login, so the "own
            # record" rule let it through) and put itself in "Company administrators" – or widen its own branches / locations /
            # posting rights. Rights are changed only with the right to manage them, and never one's own.
            _v = verb_for(request, view)
            if not c.model_right(_v, model):
                self.message = tr('Only a company administrator, or a user with the right to manage user rights, can change rights.')
                return False
            if _names_self(request, model, user):
                self.message = tr('You cannot change your own rights. Ask a company administrator.')
                return False
        if model is User and verb_for(request, view) in ('view', 'change'):
            return True  # rows / object check: own login only
        if model is None:
            if type(view).__name__ in BACKOFFICE_VIEWS and not c.backoffice:
                self.message = tr('This page is for HR users only.')
                return False
            _need = BACKOFFICE_APPS.get(type(view).__name__)
            if _need and not any(q.startswith(a + '.') for q in c.qcodes for a in _need):
                # v1.106.13 (security test): "back office" was any login with any right – a salesperson read the self-service
                # employees' full records (bank IBAN, date of birth, mobile), the attendance summary, and could switch logins
                # on or off and post leave openings. These pages now need a right of their own HR app.
                self.message = tr('This page is for HR users only.')
                return False
            return True
        name = model._meta.model_name
        verb = verb_for(request, view)
        if c.model_right(verb, model):   # v1.105.1 the right of THIS model's app (a POS "shift" right is not the HR shift right)
            # v1.107.2: a POST that only checks or previews (Check formula on Salary components, preview / validate actions) saves
            # nothing – it was refused for branch users as "a new record without a branch" (You can only work with records of
            # your own branches) when no sample employee was chosen
            _act = str(getattr(view, 'action', '') or '')
            _readonly_post = _act == 'formula_help' or _act.startswith(('check', 'preview', 'validate'))
            if verb in ('add', 'change') and not _readonly_post and not self._branch_ok(request, model, c, detail=bool(getattr(view, 'detail', False))):
                self.message = tr('You can only work with records of your own branches.')
                return False
            if verb in ('add', 'change') and not self._location_ok(request, model, verb, detail=bool(getattr(view, 'detail', False))):
                return False
            return True
        if verb == 'view':
            return True  # rows are limited by filter_queryset
        if model is Emp and getattr(view, 'action', None) in ('create', 'update', 'partial_update', 'destroy'):
            # v1.56.1 the employee master itself needs the HR right (a login without rights could add an employee, or change / delete
            # its own record); own details are changed through My profile, family / bank / documents through their own screens
            self.message = tr('Only HR users can add, change or delete employee records. Use My profile to ask for a change.')
            return False
        if name in SELF_RECORD_DENY and getattr(view, 'action', None) in ('create', 'update', 'partial_update', 'destroy'):
            # v1.73.1 (ESS test B1) own clock-in / out stays (its own actions); the record itself only with the HR right
            self.message = tr('Attendance comes from your punches. To change a day, use Request correction on My attendance.')
            return False
        _act = getattr(view, 'action', None)
        if (_act and _act not in STD_ACTIONS and not getattr(view, 'detail', False)
                and _act not in SELF_SERVICE_LIST_ACTIONS and _act not in set(getattr(view, 'self_service_actions', None) or ())):
            # v1.106.16 (security test on 1.106.15): a list-level action of a screen with employee records (bulk upload of
            # employees, salary structures, leave openings, bank details, documents; "trigger air-ticket allocation"; bulk
            # payslip confirm / approve; load sample workflows) fell through to the self-service rule below – a login with no
            # rights ran it. It now needs the screen's right; only the self-service actions (punch, clock in / out, own face,
            # location re-check, expense check, own end of service, submit for approval) stay open, with their own checks.
            self.message = tr('You do not have permission to {0} {1}.', verb, model._meta.verbose_name)
            return False
        ep = emp_path(model)
        if ep is not None or user_fields(model):
            if verb == 'add':
                # v1.56.1 release checklist (Part C): a login without the add right could create set-up rows that only name a user
                # (approval levels, workflows, notification lists, escalation rules, user branch access) and HR records of an
                # employee (overtime, attendance summaries, allocations). Self-service adds stay for the user's own requests.
                # v1.62.0 the word 'salary' also matched the advance salary request, so employees could not ask for an advance in self-service
                if name in CONFIDENTIAL or (any(w in name for w in SELF_ADD_DENY) and name not in SELF_ADD_ALLOW):
                    self.message = tr('You do not have permission to {0} {1}.', verb, model._meta.verbose_name)
                    return False
                if ep and not c.emp:
                    self.message = tr('Your login is not linked to an employee record, so you cannot raise requests.')
                    return False
                data = _data(request)
                others = [f for f in user_fields(model) if any(str(v) != str(user.pk) for v in _values(data.get(f)))]
                if not ep and others:
                    self.message = tr('You do not have permission to {0} {1}.', verb, model._meta.verbose_name)
                    return False
            if verb == 'add' and ep and c.emp:
                first = ep.split('__')[0]
                vals = _values(_data(request).get(first))
                if vals and '__' in ep:
                    # v1.62.0 one hop (goal / check-in → goal sheet → employee): the value is the id of the linked record, so compare
                    # its employee – the user's own, or a direct report's (manager check-ins) – not the id itself
                    try:
                        rel = model._meta.get_field(first).related_model
                        owners = set(rel._default_manager.filter(pk__in=[v for v in vals if str(v).isdigit()]).values_list(ep.split('__', 1)[1], flat=True))
                    except Exception:
                        owners = set()
                    team = {c.emp.id} | set(Emp.objects.filter(emp_reporting_manager=user).values_list('id', flat=True))
                    if not owners or not owners <= team:
                        self.message = tr('You can only raise requests for yourself.')
                        return False
                    return True
                if vals and any(str(v) not in (str(c.emp.id), str(c.emp.emp_code)) for v in vals):
                    self.message = tr('You can only raise requests for yourself.')
                    return False
            return True  # self-service: object rules below
        self.message = tr('You do not have permission to {0} {1}.', verb, model._meta.verbose_name)
        return False

    def has_object_permission(self, request, view, obj):
        if request.path.startswith(PUBLIC_PATHS):
            return True
        if request.method not in permissions.SAFE_METHODS and is_rights_model(type(obj)) and request_schema(request):
            # v1.106.13 (security test) one's own rights row / branch access / posting right is never changed by oneself
            _c = ctx(request)
            if not _c.admin and any(getattr(obj, f'{f}_id', None) == request.user.id for f in user_fields(type(obj)) + ['profile']
                                    if hasattr(obj, f'{f}_id')):
                self.message = tr('You cannot change your own rights. Ask a company administrator.')
                return False
        Emp, Branch, User, Company = _models()
        user = request.user
        if isinstance(obj, Company):
            if request.method in permissions.SAFE_METHODS or user.is_superuser:
                return True
            from django_tenants.utils import schema_context
            from tenant_users.tenants.models import UserTenantPermissions
            with schema_context(obj.schema_name):
                ok = _zeo_is_admin(user)
            ok = ok and user.tenants.filter(pk=obj.pk).exists()
            if not ok:
                self.message = tr('Only the company administrator can change company details.')
            return ok
        if not request_schema(request):
            return True
        c = ctx(request)
        from .approvals import check as approval_check
        msg = approval_check(request, view, obj, c)
        if msg:
            self.message = tr(msg)   # v1.73.19: in the reader's language
            return False
        if c.admin:
            return True
        model = type(obj)
        if isinstance(obj, User):
            if obj.id == user.id or f'{verb_for(request, view)}_customuser' in c.codes:
                return True
            self.message = tr('You can only change your own login.')
            return False
        verb = verb_for(request, view)
        if c.model_right(verb, model) or verb == 'view':
            return True
        if verb == 'delete':
            ep = emp_path(model)
            if ep is not None and c.emp:
                own = model.objects.filter(pk=obj.pk, **({ep: c.emp} if ep else {'users': c.user})).exists()
                if not own:
                    self.message = tr('You can only delete your own records.')
                return own
            uf = user_fields(model)
            return any(getattr(obj, f'{f}_id', None) == c.user.id for f in uf if hasattr(obj, f'{f}_id'))
        if verb == 'change':
            # v1.67.19 (access rights field check): without the change right a user could change ANY record they can see – a "view
            # only" group changed another employee's compensatory leave allocation. Without the right: only the user's own records
            # or rows that name the user (approver, delegate, owner …).
            ep = emp_path(model)
            uf = user_fields(model)
            if any(getattr(obj, f'{f}_id', None) == c.user.id for f in uf if hasattr(obj, f'{f}_id')):
                return True
            ml = getattr(view, 'manager_lookup', None)
            if ml and getattr(view, 'manager_may_change', False):
                # v1.107.2 (QA 14): the reporting manager rates the goals of their team (Goal → sheet → manager); the screen
                # itself decides which fields the manager may change at each stage
                if model.objects.filter(pk=obj.pk, **{ml: c.user.id}).exists():
                    return True
            if ep is not None and c.emp:   # (approvals go through the approval rows, which name the approver)
                if model.objects.filter(pk=obj.pk, **{f'{ep}__in' if ep else 'pk__in': [c.emp.id]}).exists():
                    return True
            if ep is not None or uf:
                self.message = tr('You do not have permission to {0} {1}.', verb, model._meta.verbose_name)
                return False
        return True

    def _location_ok(self, request, model, verb, detail=False):
        """v1.30.0 location level: the record's location / employee must be in the user's locations."""
        try:
            from OrgStructure.location import save_ok
            request._zeo_loc_detail = detail
            ok, msg = save_ok(request, model, _data(request), verb)
            if not ok:
                self.message = tr(msg)
            return ok
        except Exception:
            logger.exception('location check')
            return True

    @staticmethod
    def _branch_ok(request, model, c, detail=False):
        if c.branches is None:
            return True
        Emp, _, _, _ = _models()
        data = _data(request)
        allowed = {str(b) for b in c.branches}
        ep = emp_path(model)
        emp_ids = []
        if ep:
            first = ep.split('__')[0]
            vals = _values(data.get(first))
            emp_ids = [v for v in vals if str(v).isdigit()]
            if emp_ids and '__' in ep:
                # v1.62.0 one hop (goal → goal sheet → employee): the value is the linked record's id, not an employee id – a Dubai-only
                # user adding a goal to their own sheet was refused when the sheet id matched a Sharjah employee's id
                try:
                    rel = model._meta.get_field(first).related_model
                    emp_ids = [v for v in rel._default_manager.filter(pk__in=emp_ids).values_list(ep.split('__', 1)[1], flat=True) if v]
                except Exception:
                    pass
            if emp_ids and Emp.objects.filter(id__in=emp_ids).exclude(emp_branch_id__in=c.branches).exists():
                return False
        bp, _ = branch_path(model)
        if bp and '__' not in bp and bp != 'id':
            keys = [k for k in (bp, bp + '_id', 'branch', 'branch_id', 'branches', 'branch_ids') if k in data]   # v1.18.0: + branch_ids (Payroll run screen)
            vals = [v for k in keys for v in _values(data.get(k))]
            if vals and any(str(v) not in allowed for v in vals):
                return False
            # branch users must pick one of their branches when they CREATE a record. v1.18.0: not for an action on an existing
            # record (submit / approve / create opening … send no branch) – those were all refused for branch HR users; the
            # record itself is already limited to their branches by the row filter. Nor when the record names an employee
            # of their branches (HR entering a leave request for an employee: the branch comes from the employee)
            if not vals and request.method == 'POST' and not detail and not emp_ids:
                return False
        return True


def branch_filter(qs, model, branches):
    if branches is None:
        return qs
    bp, m2m = branch_path(model)
    if not bp:
        return qs
    if bp == 'id':
        return qs.filter(id__in=branches)
    cond = Q(**{f'{bp}__in': branches}) | Q(**{f'{bp}__isnull': True})
    qs = qs.filter(cond)
    return qs.distinct() if (m2m or '__' in bp) else qs


def _branch_or_mine(qs, model, branches, user):
    """v1.28.1: rows of the user's branches – and, for approval / delegation tables, the rows addressed to the user
    (approver, delegate, assignee) whatever branch the request came from: an HR manager of branch B who is the level-1
    approver of a request raised in branch A saw an empty approvals page (the row was scoped out by branch)."""
    if branches is None:
        return qs
    uf = user_fields(model)
    if not uf:
        return branch_filter(qs, model, branches)
    bp, m2m = branch_path(model)
    if not bp:
        return qs
    cond = Q(id__in=branches) if bp == 'id' else (Q(**{f'{bp}__in': branches}) | Q(**{f'{bp}__isnull': True}))
    for f in uf:
        cond |= Q(**{f: user})
    return qs.filter(cond).distinct()


def scope_queryset(request, view, qs):
    """Rows the user may see (rights and branches) – v1.62.0 ui: then narrowed to the branches ticked in the top bar."""
    qs = active_only(request, view, narrow_to_pick(request, _scope_queryset(request, view, qs)))
    if getattr(qs, 'model', None) is not None and qs.model._meta.label == 'EmpManagement.emp_master':
        qs = in_my_locations(qs, request=request)   # v1.106.9 employee lists built on this (org chart, directories) + locations
    return qs


# v1.62.1: inactive masters are left out of lists used for new choices (drop-downs); their own register screens send
# X-Include-Inactive: 1 and show them with the Active / Inactive filter. Existing records keep showing their (inactive) value.
ACTIVE_ONLY = {('OrganisationManager', 'dept_master'): 'dept_is_active', ('OrganisationManager', 'desgntn_master'): 'desgntn_is_active',
               ('OrganisationManager', 'ctgry_master'): 'ctgry_is_active', ('OrganisationManager', 'brnch_mstr'): 'br_is_active',
               # v1.67.9 (screens) item 17: document types and document request types (their own registers list them all)
               ('EmpManagement', 'document_type'): 'is_active', ('EmpManagement', 'docrequesttype'): 'is_active'}


def active_only(request, view, qs):
    try:
        model = getattr(qs, 'model', None)
        if model is None or getattr(request, 'method', 'GET') != 'GET' or getattr(view, 'action', 'list') not in ('list', None):
            return qs
        f = ACTIVE_ONLY.get((model._meta.app_label, model._meta.model_name))
        from DataTools import virtual_active as VA   # v1.67.9 (screens) item 17: masters whose flag is kept outside the table
        virtual = not f and VA.handles(model)
        if (not f and not virtual) or request.META.get('HTTP_X_INCLUDE_INACTIVE') == '1' or request.GET.get('include_inactive') == '1':
            return qs
        if getattr(view, 'kwargs', None) and any(k in view.kwargs for k in ('pk', 'id')):
            return qs   # one record (detail) – always
        if virtual:
            off = VA.inactive_ids(model)
            return qs.exclude(pk__in=off) if off else qs
        return qs.exclude(**{f: False})
    except Exception:
        return qs


def narrow_to_pick(request, qs):
    """v1.62.0 ui: a list read narrowed to the top-bar branch selection (X-Branch-Ids) – rows of other branches left out,
    company-wide rows (no branch) kept. The branch master itself stays whole (branch pickers)."""
    try:
        model = getattr(qs, 'model', None)
        if model is None or connection.schema_name == 'public' or getattr(request, 'method', 'GET') not in permissions.SAFE_METHODS:
            return qs
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return qs
        Emp, Branch, User, Company = _models()
        if model in (Branch, User, Company):
            return qs
        c = ctx(request)
        if not getattr(c, 'pick', None):
            return qs
        bp, _m2m = branch_path(model)
        if not bp:
            return qs
        return branch_filter(qs, model, c.pick)
    except Exception:
        return qs


def _scope_queryset(request, view, qs):
    model = getattr(qs, 'model', None)
    if model is None or getattr(view, 'zeo_scope', True) is False:
        return qs
    user = request.user
    if not user or not user.is_authenticated:
        return qs if request.path.startswith(PUBLIC_PATHS) else qs.none()
    Emp, Branch, User, Company = _models()
    if model is Company:
        return qs if user.is_superuser else qs.filter(id__in=user.tenants.values('id'))
    if model is User:
        if user.is_superuser:
            return qs
        schema = request_schema(request)
        if not schema or not user.tenants.filter(schema_name=schema).exists():
            return qs.filter(id=user.id)
        c = ctx(request)
        if c.admin or c.backoffice:
            return qs.filter(tenants__schema_name=schema).distinct()
        return qs.filter(id=user.id)
    if connection.schema_name == 'public' or model._meta.app_label in ('Core', 'tenants', 'contenttypes'):
        return qs
    c = ctx(request)
    if c.admin:
        return qs
    name = model._meta.model_name
    if c.model_right('view', model):
        return _branch_or_mine(qs, model, c.branches, user)
    if 'list' in (getattr(view, 'self_service_actions', None) or ()):
        return _branch_or_mine(qs, model, c.branches, user)  # the view declares the list open to all staff
    q = Q()
    linked = False
    ep = emp_path(model)
    if ep is not None:
        linked = True
        if ep == '':
            q |= Q(users=user)
        elif c.emp:
            q |= Q(**{ep: c.emp})
            if any(k in name for k in TEAM_KEYWORDS):
                q |= Q(**{f'{ep}__emp_reporting_manager': user})
    for f in user_fields(model):
        linked = True
        q |= Q(**{f: user})
    if linked:
        for ap in approver_paths(model):   # v1.107.10 (B1079-07) the requests addressed to the user for approval
            q |= Q(**{ap: user})
        return qs.filter(q).distinct() if q else qs.none()
    if name in CONFIDENTIAL:
        return qs.none()
    return branch_filter(qs, model, c.branches)  # reference data of the user's branches


_installed = False


def install():
    global _installed
    import os
    if _installed or os.environ.get('ZEO_ACCESS_OFF'):
        return
    from rest_framework.views import APIView
    from rest_framework.generics import GenericAPIView
    orig_gp = APIView.get_permissions
    orig_fq = GenericAPIView.filter_queryset

    def get_permissions(self):
        perms = orig_gp(self)
        if getattr(self, 'zeo_access', True) is False:
            return [CompanyGate()] + list(perms)   # v1.105.1 the view checks the rights itself – the company is still checked
        try:  # v1.13.0 employee self-service guard (HR-only fields, request status, payroll results)
            from .ess_guard import EssGuard
            return [ZeoAccess(), EssGuard()] + list(perms)
        except Exception:
            return [ZeoAccess()] + list(perms)

    def filter_queryset(self, queryset):
        qs = orig_fq(self, queryset)
        try:
            qs = scope_queryset(self.request, self, qs)
            try:   # v1.30.0 location level: the switcher's / the user's locations
                from OrgStructure.location import filter_qs
                model = getattr(qs, 'model', None)
                if model is not None and getattr(self, 'zeo_scope', True) is not False:
                    qs = filter_qs(self.request, qs, model)
            except Exception:
                logger.exception('location scope failed for %s', type(self).__name__)
            return qs
        except Exception:
            logger.exception('access scope failed for %s', type(self).__name__)
            try:
                return qs if ctx(self.request).admin else qs.none()
            except Exception:
                return qs.none()

    orig_ir = APIView.initialize_request

    def initialize_request(self, request, *args, **kwargs):
        # v1.106.13 (QA 5/16): the Django request keeps a link to its API request, so code that only sees the Django request
        # (the request kept for the location numbering, record tracking) can read the body the API already parsed (zeo_location)
        drf = orig_ir(self, request, *args, **kwargs)
        try:
            request._zeo_drf = drf
        except Exception:   # noqa: BLE001
            pass
        return drf

    APIView.get_permissions = get_permissions
    APIView.initialize_request = initialize_request
    GenericAPIView.filter_queryset = filter_queryset
    try:   # v1.62.0 hidden self-service fields left out of API answers; sensitive numbers masked
        from .respfilter import install as _rf
        _rf()
    except Exception:
        logger.exception('response filter install')
    _installed = True


# ---------------------------------------------------------------------------
# v1.22.0 branch rights: helpers for views that query models directly
# (@action methods, APIViews, integer employee_id / branch_id columns)
# ---------------------------------------------------------------------------
BRANCH_DENIED = 'You can only work with your branches.'


def allowed_branches(request):
    """v1.22.0 branch rights: None = every branch (company admin / public schema), else the user's branch ids."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return []
    if not request_schema(request):
        return None if user.is_superuser else []
    return ctx(request).branches


def in_my_locations(qs, path='', request=None):
    """v1.106.9 (rights test, location sweep): narrow an employee queryset – or rows linked to an employee through `path` – to the
    locations of the requesting user (Settings › Organisation › location-level control with "users see only their locations",
    plus the header switcher). No-op when control is off, for administrators and for users without a location.

    The screens with their own employee lists filtered by branch only (emp_branch_id__in=c.branches): a user of location A1 saw the
    payroll workspace, attendance days, leave balances, kiosk PINs … of every location of the branch."""
    try:
        from OrgStructure import location as LOC
        if not LOC.enabled():
            return qs
        if request is None:
            request = LOC.current_request()
        if request is None:
            return qs
        locs = LOC.effective_locations(request)
        if locs is None:
            return qs
        key = f'{path}__in' if path else 'id__in'
        return qs.filter(**{key: LOC.loc_emp_ids(locs)})
    except Exception:
        logger.exception('location narrowing')
        return qs


def emp_ids_in_branches(branches):
    """v1.22.0 branch rights: emp_master ids of the given branches (queryset, usable in __in)."""
    Emp, _, _, _ = _models()
    return Emp.objects.filter(emp_branch_id__in=list(branches or [])).values('id')


HR_APP_LABELS = ('EmpManagement', 'OrganisationManager', 'calendars', 'PayrollManagement', 'UserManagement', 'EmployeeProfile', 'LeavePolicy',
                 'AttendancePlus', 'PayrollPlus', 'ShiftPlanner', 'ExpenseManagement', 'RecruitmentManagement', 'PerformanceManagement',
                 'LearningManagement', 'SelfService', 'ProjectManagement')
# v1.62.0: ZeoHR (HR operations) left out – its rights are app roles (HR operations manager / HR officer / PRO / viewer); with them in
# this list a PRO or an HR operations viewer counted as HR back office and saw every login of the company in Settings › Users


def hr_backoffice(request):
    """v1.56.1: company admin, or a user whose groups hold a right of the HR / payroll / projects core (not only app-kit roles)."""
    try:
        c = ctx(request)
    except Exception:
        return False
    if c is None or c.admin:
        return c is not None
    if not hasattr(request, '_zeo_hrbo'):
        from tenant_users.permissions.models import UserTenantPermissions
        from django.contrib.auth.models import Permission
        utp = UserTenantPermissions.objects.filter(profile=request.user).first()
        request._zeo_hrbo = bool(utp) and Permission.objects.filter(group__in=utp.groups.all(), content_type__app_label__in=HR_APP_LABELS).exists()
    return request._zeo_hrbo


def limit_by_branch(request, qs, branch_path=None, emp_field=None, include_null=False):
    """v1.22.0 branch rights: limit qs to the user's branches (no-op for admins).

    branch_path: ORM path to a brnch_mstr FK or an integer branch id column;
    emp_field:   ORM path to an emp_master FK or an integer employee id column;
    neither:     automatic path (branch_path(model)).
    """
    qs = _limit_by_location(request, qs)   # v1.31.1 location level (no-op while control is off)
    # v1.56.1 release checklist: a self-service login (no rights at all) fell back to its own branch here, so reports and exports
    # built on this helper (employee export, leave / attendance / document reports …) gave every employee of that branch.
    # Employee-linked rows: only the user's own.
    try:
        c = ctx(request) if request_schema(request) else None
    except Exception:
        c = None
    if c is not None and not c.backoffice:
        ep = emp_path(qs.model) if not emp_field else emp_field
        if ep is not None:
            if c.emp is None:
                return qs.none()
            return qs.filter(pk=c.emp.pk) if ep == '' else qs.filter(**{ep: c.emp.pk})
    branches = allowed_branches(request)
    if branches is None:
        return qs
    model = qs.model
    q = None
    if emp_field:
        fk = False
        if '__' not in emp_field:
            try:
                f = model._meta.get_field(emp_field)
                fk = isinstance(f, (ForeignKey, OneToOneField))
            except Exception:
                fk = False
        else:
            fk = True
        q = Q(**{f'{emp_field}__emp_branch_id__in': branches}) if fk else Q(**{f'{emp_field}__in': emp_ids_in_branches(branches)})
        if include_null:
            q |= Q(**{f'{emp_field}__isnull': True})
    else:
        bp = branch_path
        if not bp:
            bp, _ = globals()['branch_path'](model)
        if not bp:
            return qs
        q = Q(**{f'{bp}__in': branches})
        if include_null:
            q |= Q(**{f'{bp}__isnull': True})
    qs = qs.filter(q)
    return qs.distinct() if (emp_field and '__' in emp_field) or (branch_path and '__' in branch_path) else qs


def _limit_by_location(request, qs):
    try:
        from OrgStructure.location import filter_qs
        return filter_qs(request, qs, qs.model)
    except Exception:
        return qs


def check_branch(request, branch_id=None, employee_id=None, employee_code=None):
    """v1.22.0 branch rights: raise PermissionDenied when a branch / employee is outside the user's branches.

    Each argument may be a single value or a list; unknown employees are left to the view (404 / validation).
    """
    from rest_framework.exceptions import PermissionDenied
    branches = allowed_branches(request)
    if branches is None:
        return
    allowed = {str(b) for b in branches}
    Emp, _, _, _ = _models()
    msg = tr(BRANCH_DENIED)
    for b in _values(branch_id):
        if str(getattr(b, 'pk', b)) not in allowed:
            raise PermissionDenied(msg)
    ids = [str(getattr(e, 'pk', e)) for e in _values(employee_id)]
    ids = [i for i in ids if i.isdigit()]
    if ids and Emp.objects.filter(id__in=ids).exclude(emp_branch_id__in=branches).exists():
        raise PermissionDenied(msg)
    codes = [str(c) for c in _values(employee_code)]
    if codes and Emp.objects.filter(emp_code__in=codes).exclude(emp_branch_id__in=branches).exists():
        raise PermissionDenied(msg)


def branch_allows(request, branch_id=None, employee_id=None, employee_code=None):
    """v1.22.0 branch rights: boolean form of check_branch."""
    from rest_framework.exceptions import PermissionDenied
    try:
        check_branch(request, branch_id, employee_id, employee_code)
        return True
    except PermissionDenied:
        return False


class BranchReportMixin:
    """v1.22.0 branch rights: standard reports of branch-restricted users only hold their branches' rows and are
    written to a per-user file, so they neither read nor overwrite the company-wide standard report."""

    def _branches(self):
        req = getattr(self, 'request', None)
        return None if req is None else allowed_branches(req)

    def _std_name(self, base):
        return base if self._branches() is None else f'{base}_u{self.request.user.pk}'

    def _scoped(self, qs, path):
        return qs if self._branches() is None else limit_by_branch(self.request, qs, branch_path=path)

    STD_HOOKS = ('ensure_standard_report_exists', 'general_standard_report_exists', 'leave_standard_report_exists',
                 'attendance_standard_report_exists', 'lvbalance_standard_report_exists', 'lv_apprvl_std_report_exists')

    def initial(self, request, *args, **kwargs):
        """v1.107.23 (P3, speed of every screen): the standard report was rebuilt whenever the view was made – for every request, a save
        or a single record too, and before the user was known (always the company-wide file). The attendance report took 5.6 s and 7,700
        queries to open on a demo company. Now it is rebuilt when the list is opened, for this user's branches, at most once a minute
        (the "standard report" button rebuilds it at once, as before)."""
        super().initial(request, *args, **kwargs)
        if request.method == 'GET' and getattr(self, 'action', None) == 'list':
            fn = next((getattr(self, n) for n in self.STD_HOOKS if hasattr(self, n)), None)
            if fn is not None:
                from django.core.cache import cache
                from django.db import connection
                key = f'zeo:stdrep:{connection.schema_name}:{type(self).__name__}:{self._std_name("x")}'
                try:
                    fresh = cache.add(key, 1, 60)
                except Exception:   # noqa: BLE001 – no cache: rebuild as before
                    fresh = True
                if fresh:
                    fn()

    def _fast(self, qs):
        """v1.107.23 the rows of a standard report with their employee and its department, designation, category and branch (one query)"""
        try:
            names = {f.name for f in qs.model._meta.get_fields()}
            emp = next((n for n in ('employee', 'emp_id') if n in names), None)
            rel = [emp] + [f'{emp}__{x}' for x in ('emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id', 'emp_branch_id')] if emp else []
            if 'leave_request' in names:
                rel += ['leave_request', 'leave_request__employee', 'leave_request__employee__emp_dept_id', 'leave_request__leave_type']
            if qs.model.__name__ == 'emp_master':
                rel += ['emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id', 'emp_branch_id']
            return qs.select_related(*rel) if rel else qs
        except Exception:   # noqa: BLE001
            return qs

    def filter_queryset(self, queryset):
        """v1.67.17 (checklist 42 / 44): the saved report files of the list. A user without company-wide rights saw every row – the
        company-wide standard report (std_report, written for administrators) and the per-user files of other users – and could
        open their JSON (every employee's data). Now only an administrator (company-wide user) sees those; others see their own
        standard report file (…_u<own id>) and the saved (named) reports."""
        qs = super().filter_queryset(queryset)
        if self._branches() is None:
            return qs
        try:
            names = {f.name for f in qs.model._meta.get_fields()}
        except Exception:
            return qs
        if 'file_name' not in names:
            return qs
        from django.db.models import Q
        uid = self.request.user.pk
        return qs.exclude(file_name__regex=r'std_report$').exclude(Q(file_name__regex=r'_u[0-9]+$') & ~Q(file_name__endswith=f'_u{uid}'))


def run_in_branches(branches, run):
    """v1.22.0 branch rights: a payroll run belongs to the user's branches when its branches, picked employees and
    payslips are all inside them (None = company admin = always)."""
    if branches is None:
        return True
    if run is None:
        return False
    for rel, path in (('branch', 'id'), ('employees', 'emp_branch_id'), ('payslips', 'employee__emp_branch_id')):
        mgr = getattr(run, rel, None)
        if mgr is not None and mgr.exclude(**{f'{path}__in': branches}).exists():
            return False
    has_any = any(getattr(run, rel).exists() for rel in ('branch', 'employees', 'payslips') if getattr(run, rel, None) is not None)
    return has_any   # a run with no branch / employee / payslip at all is company-wide: admins only


def deny_branch():
    """v1.22.0 branch rights: refuse with the standard message (HTTP 403)."""
    from rest_framework.exceptions import PermissionDenied
    raise PermissionDenied(tr(BRANCH_DENIED))


def company_perms():
    """v1.22.0 – the rights rows (UserTenantPermissions) of the users of the open company.

    The rights table is shared by all companies, so `UserTenantPermissions.objects` holds every company's users: "users with
    role X" picked people of other companies, who then got to-dos, e-mails and notifications about this company's records.
    """
    from django.db import connection
    from tenant_users.tenants.models import UserTenantPermissions
    qs = UserTenantPermissions.objects.all()
    sch = getattr(connection, 'schema_name', 'public')
    if sch and sch != 'public':
        qs = qs.filter(profile__tenants__schema_name=sch).distinct()
    return qs


def _zeo_is_admin(user):
    """v1.26.0: company administrator in the open company – an invited login's rights for this company included."""
    try:
        from ZeoCloud.rights import is_admin
        return is_admin(user)
    except ImportError:
        from tenant_users.tenants.models import UserTenantPermissions
        return UserTenantPermissions.objects.filter(profile=user, is_superuser=True).exists()


def _cloud_account_owner(request, user):
    """v1.106.16 the POST names a ZEO Cloud account this login owns (ZEO Cloud on)"""
    try:
        from ZeoCloud.services import cloud_on
        if not cloud_on():
            return False
        acc = request.data.get('account') if hasattr(request, 'data') else None
        if acc in (None, '') or not str(acc).isdigit():
            return False
        from ZeoCloud.models import Account
        return Account.objects.filter(pk=int(acc), owner_id=user.pk).exists()
    except Exception:   # noqa: BLE001 – refused when it cannot be checked
        return False


def template_recipients(request, view):
    """v1.107.2 (security test on 1.107.1): the "From / To addresses" of the e-mail template screens (general request, resignation,
    asset, late-in / early-out). They gave every login – also one without any right – the personal and company e-mail of every
    employee (emp_master.objects.all(), no row rule). Now: None (refuse) unless the login may see or change the template screen;
    the employees are those of the login's branches."""
    from django.db.models import Q
    c = ctx(request)
    model = view_model(view)
    if not (c.admin or (model is not None and (c.model_right('view', model) or c.model_right('change', model)))):
        return None
    Emp, _, _, _ = _models()

    class _V:
        zeo_scope = True
    qs = scope_queryset(request, _V(), Emp.objects.all()) if not c.admin else Emp.objects.all()
    out = []
    for p, w in qs.filter(Q(emp_personal_email__gt='') | Q(emp_company_email__gt='')).values_list('emp_personal_email', 'emp_company_email'):
        for x in (p, w):
            if x:
                out.append(x)
    return out
