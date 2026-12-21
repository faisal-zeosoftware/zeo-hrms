"""v1.105.2 – Field access: hide a field, or show it read only, for chosen users or roles (Settings › Field access).

A rule names a screen's model and one of its fields, the users and / or the roles (permission groups) it is for, and the mode:
    hide   the value is not sent to them (record, list row, export, report built from the screen's API), the field is left out of
           their forms, list columns and filters, and a value they send for it is ignored
    read   they see the value but cannot change it: the field is left out of their forms; a changed value they send is refused
           with the field's name ("… cannot be changed by you")
Company administrators (and the system administrator) always see and change everything. The rules are kept per company in
ZeoApps.CompanyOption 'field_access' – no table, no migration.

Where the rules are applied (every app):
  * the app kit (Accounting, Sales, Purchase, Inventory, Manufacturing, Job Costing, POS, Garage, CRM, Property, Maintenance,
    Assets, HSE, People, HR operations …): zeo/appkit/engine.py ser / detail / assign and views.py reg_meta / export;
  * the REST screens (HR, Payroll, Leave, Attendance, Learning, Performance, Shift planner, Projects, Documents …): every
    ModelSerializer (to_representation / to_internal_value), installed with the response filter (AccessControl.respfilter);
  * any other answer of a screen whose model has rules: the record rows of the answer (respfilter.apply).
"""
import logging
import threading
import time
import uuid

from django.db import connection

log = logging.getLogger(__name__)
KEY = 'field_access'
MODES = ('hide', 'read')
NEVER = {'id', 'pk'}   # a record is always known by its id
_cache = {}
_lock = threading.Lock()
TTL = 30


# ---------------------------------------------------------------------- the rules of the open company
def _schema():
    s = getattr(connection, 'schema_name', 'public')
    return s if s and s != 'public' else None


def load():
    """[rule] of the open company (cached 30 s; forget() after a change)."""
    sch = _schema()
    if not sch:
        return []
    now = time.time()
    c = _cache.get(sch)
    ver = _version(sch)
    if c and c[0] > now and c[3] == ver:
        return c[1]
    with _lock:
        try:
            from ZeoApps.models import CompanyOption
            o = CompanyOption.objects.filter(key=KEY).first()
            rules = list((o.value or {}).get('rules') or []) if o else []
        except Exception:   # noqa: BLE001 – a company without the table yet
            rules = []
        idx = {}
        for r in rules:
            if r.get('model') and r.get('field') and r.get('mode') in MODES and r.get('active', True):
                idx.setdefault(_norm(r['model']), []).append(r)
        _cache[sch] = (now + TTL, rules, idx, ver)
        return rules


def _index():
    load()
    c = _cache.get(_schema())
    return c[2] if c else {}


def _version(sch):
    """v1.106.13 the rules' version shared by every server process (the Django cache – Redis in production): with several gunicorn
    workers a rule added or removed was seen by the other workers only after 30 s – a removed rule still hid the field, and the same
    rule could be added twice"""
    try:
        from django.core.cache import cache
        return cache.get(f'zeo:field_access:{sch}') or 0
    except Exception:   # noqa: BLE001
        return 0


def forget():
    sch = _schema()
    _cache.pop(sch, None)
    try:
        from django.core.cache import cache
        cache.set(f'zeo:field_access:{sch}', time.time_ns(), None)
    except Exception:   # noqa: BLE001
        pass


def save(rules, user=None):
    from ZeoApps.models import CompanyOption
    CompanyOption.objects.update_or_create(key=KEY, defaults={'value': {'rules': rules}})
    forget()


def get_model(label):
    """The model of 'App.Model' in any letter case (None when there is none)."""
    from django.apps import apps
    want = str(label or '').strip().lower()
    for m in apps.get_models():
        if m._meta.label.lower() == want:
            return m
    return None


def _norm(label):
    """'app.model' (lower case) of the concrete model: a proxy screen shares its model's rules."""
    m = get_model(label)
    return model_key(m) if m is not None else str(label).lower()


def model_key(model):
    return model._meta.concrete_model._meta.label.lower()


# ---------------------------------------------------------------------- who the request is
def _who(request):
    """(user id, {group ids of the open company}, exempt) – cached on the request."""
    w = getattr(request, '_zeo_fa_who', None)
    if w is not None:
        return w
    u = getattr(request, 'user', None)
    if not getattr(u, 'is_authenticated', False):
        w = (None, set(), True)
    elif getattr(u, 'is_superuser', False):
        w = (u.pk, set(), True)
    else:
        exempt, groups = False, set()
        try:
            from tenant_users.tenants.models import UserTenantPermissions
            utp = UserTenantPermissions.objects.filter(profile=u).first()
            if utp is not None:
                exempt = bool(utp.is_superuser)
                groups = set(utp.groups.values_list('pk', flat=True))
            try:
                from ZeoApps.groupscope import foreign_ids
                groups -= foreign_ids()
            except Exception:   # noqa: BLE001
                pass
            if not exempt:
                from .access import ctx
                exempt = bool(ctx(request).admin)
        except Exception:   # noqa: BLE001
            log.exception('field access: who')
        w = (u.pk, groups, exempt)
    try:
        request._zeo_fa_who = w
    except Exception:   # noqa: BLE001
        pass
    return w


def _applies(rule, uid, groups):
    if uid in (rule.get('users') or []):
        return True
    return bool(groups & set(rule.get('groups') or []))


def for_model(model, request):
    """(hidden field names, read-only field names) for this user on this model; two empty sets when none apply."""
    if request is None or model is None or not _schema():
        return frozenset(), frozenset()
    try:
        rules = _index().get(model_key(model))
    except Exception:   # noqa: BLE001
        return frozenset(), frozenset()
    if not rules:
        return frozenset(), frozenset()
    uid, groups, exempt = _who(request)
    if exempt or uid is None:
        return frozenset(), frozenset()
    hide, read = set(), set()
    for r in rules:
        if _applies(r, uid, groups):
            (hide if r['mode'] == 'hide' else read).add(r['field'])
    hide -= NEVER
    read -= NEVER | hide
    return frozenset(hide), frozenset(read)


def any_rules():
    try:
        return bool(_index())
    except Exception:   # noqa: BLE001
        return False


def keys_of(name):
    """The names a field travels under in an answer: employee, employee_id, employee_label, employee_name, employee_display."""
    base = name[:-3] if name.endswith('_id') else name
    return {name, base, base + '_id', base + '_label', base + '_name', base + '_display', 'get_' + base + '_display'}


# ---------------------------------------------------------------------- the REST screens: every ModelSerializer
class FieldLocked(Exception):
    pass


def _request_of(serializer):
    ctx = getattr(serializer, 'context', None) or {}
    r = ctx.get('request')
    return getattr(r, '_request', r)


def install():
    """Wrap ModelSerializer.to_representation and to_internal_value (once)."""
    from rest_framework import serializers as S
    if getattr(S.ModelSerializer, '_zeo_fieldaccess', False):
        return
    orig_rep = S.ModelSerializer.to_representation
    orig_int = S.ModelSerializer.to_internal_value

    def to_representation(self, instance):
        data = orig_rep(self, instance)
        try:
            model = getattr(getattr(self, 'Meta', None), 'model', None)
            if model is not None and any_rules():
                hide, _read = for_model(model, _request_of(self))
                if hide and isinstance(data, dict):
                    for n in hide:
                        for k in keys_of(n):
                            data.pop(k, None)
        except Exception:   # noqa: BLE001
            log.exception('field access: answer')
        return data

    def to_internal_value(self, data):
        try:
            model = getattr(getattr(self, 'Meta', None), 'model', None)
            if model is not None and any_rules() and hasattr(data, 'keys'):
                hide, read = for_model(model, _request_of(self))
                if hide or read:
                    data = _guard_input(self, model, data, hide, read)
        except S.ValidationError:
            raise
        except Exception:   # noqa: BLE001
            log.exception('field access: input')
        return orig_int(self, data)

    S.ModelSerializer.to_representation = to_representation
    S.ModelSerializer.to_internal_value = to_internal_value
    S.ModelSerializer._zeo_fieldaccess = True


def _same(old, new):
    if old in (None, '') and new in (None, ''):
        return True
    if hasattr(old, 'pk'):
        old = old.pk
    if hasattr(old, 'all') and callable(old.all):   # many to many: the same set of ids
        try:
            return sorted(str(x.pk) for x in old.all()) == sorted(str(getattr(x, 'pk', x)) for x in (new or []))
        except Exception:   # noqa: BLE001
            return False
    if isinstance(old, bool) or isinstance(new, bool):
        return str(old).lower() in ('true', '1') if str(new).lower() in ('true', '1') else str(old).lower() in ('false', '0', 'none', '')
    try:
        return abs(float(old) - float(new)) < 1e-9
    except (TypeError, ValueError):
        pass
    if hasattr(old, 'isoformat'):
        old = old.isoformat()
    o, n = str(old).replace(" ", "T"), str(new).replace(" ", "T")
    return o == n or (len(n) >= 10 and (o.startswith(n) or n.startswith(o)))


def _guard_input(ser, model, data, hide, read):
    """A hidden field's value is dropped; a read-only field's value may come back unchanged (a whole form sent again), a
    changed one is refused with its name."""
    from rest_framework import serializers as S
    try:
        d = data.copy() if hasattr(data, 'copy') else dict(data)
    except Exception:   # noqa: BLE001
        d = dict(data)
    inst = getattr(ser, 'instance', None)
    errs = {}
    for k in list(d.keys()):
        name = _field_name(model, k)
        if name is None:
            continue
        if name in hide:
            d.pop(k, None)
        elif name in read:
            if inst is not None and not isinstance(inst, (list, tuple)) and _same(getattr(inst, name if hasattr(inst, name) else k, None), d.get(k)):
                d.pop(k, None)   # sent back as it was
                continue
            errs[k] = [_tr('{0} cannot be changed by you.', _label(model, name))]
    if errs:
        raise S.ValidationError(errs)
    if hide or read:   # a whole form sent without the hidden / read-only fields keeps their values
        try:
            if inst is not None:
                ser.partial = True
        except Exception:   # noqa: BLE001
            pass
    return d


def _field_name(model, key):
    for k in (key, key[:-3] if key.endswith('_id') else None):
        if not k:
            continue
        try:
            return model._meta.get_field(k).name
        except Exception:   # noqa: BLE001
            continue
    return None


def _label(model, name):
    try:
        v = str(model._meta.get_field(name).verbose_name)
        return v[:1].upper() + v[1:]
    except Exception:   # noqa: BLE001
        return name


def _tr(t, *a):
    try:
        from Translations.i18n import tr
        return tr(t, *a)
    except Exception:   # noqa: BLE001
        return t.format(*a) if a else t


# ---------------------------------------------------------------------- any other answer of a screen with rules
def filter_answer(request, view, data):
    """The record rows of an answer (the answer itself, its results / rows / data / items / record) lose the hidden fields."""
    if not any_rules():
        return data
    from .access import view_model
    model = view_model(view)
    if model is None:
        return data
    hide, _read = for_model(model, request)
    if not hide:
        return data
    keys = set()
    for n in hide:
        keys |= keys_of(n)

    def strip(row):
        if isinstance(row, dict) and ('id' in row or 'pk' in row):
            for k in keys:
                row.pop(k, None)

    def walk(x, depth=0):
        if depth > 2:
            return
        if isinstance(x, list):
            for y in x:
                strip(y)
        elif isinstance(x, dict):
            strip(x)
            for k in ('results', 'rows', 'data', 'items', 'record', 'records'):
                if isinstance(x.get(k), (list, dict)):
                    walk(x[k], depth + 1)
    walk(data)
    return data


# ---------------------------------------------------------------------- Settings › Field access: the screens and fields to choose from
def catalogue():
    """[{key, app, screen, model, fields: [{name, label, required}]}] – every screen of every active app (app kit registers and
    the REST screens), one entry per model."""
    from django.urls import get_resolver
    get_resolver().url_patterns
    out, seen = [], set()
    try:
        from zeo.appkit.engine import REGISTRY, fmeta
        from ZeoApps.services import is_active, app_of
    except Exception:   # noqa: BLE001
        REGISTRY = {}
    for label, app in REGISTRY.items():
        key = app_of(label)
        try:
            if key and not is_active(key):
                continue
        except Exception:   # noqa: BLE001
            pass
        for kind, r in app.regs.items():
            mk = model_key(r.model)
            if mk in seen:
                continue
            fields = []
            for n in dict.fromkeys(tuple(r.form) + tuple(r.cols)):
                try:
                    fm = fmeta(r, n)
                except Exception:   # noqa: BLE001
                    continue
                fields.append({'name': n, 'label': str(fm['label']), 'required': bool(fm.get('required')), 'title': n == r.title})
            if not fields:
                continue
            seen.add(mk)
            out.append({'key': mk, 'app': str(app.title), 'screen': str(r.plural), 'model': mk, 'fields': fields})
    for mk, title, app in _rest_models():
        if mk in seen:
            continue
        seen.add(mk)
        m = get_model(mk)
        if m is None:
            continue
        fields = []
        for f in m._meta.fields + m._meta.many_to_many:
            if f.primary_key or f.name in ('created_at', 'updated_at', 'created_by', 'updated_by'):
                continue
            lab = nice_label(str(f.verbose_name))
            fields.append({'name': f.name, 'label': lab,
                           'required': not (getattr(f, 'blank', True) or f.has_default() or getattr(f, 'null', False)), 'title': False})
        if fields:
            out.append({'key': mk, 'app': app, 'screen': title, 'model': mk, 'fields': fields})
    out.sort(key=lambda x: (x['app'], x['screen']))
    return out


REST_APPS = {'EmpManagement': 'HR', 'calendars': 'Leave and attendance', 'LeavePolicy': 'Leave', 'AttendancePlus': 'Attendance',
             'PayrollManagement': 'Payroll', 'PayrollPlus': 'Payroll', 'ShiftPlanner': 'Shift planner', 'HRActions': 'HR actions',
             'ExpenseManagement': 'Expenses', 'PerformanceManagement': 'Performance', 'RecruitmentManagement': 'Recruitment',
             'LearningManagement': 'Learning', 'LearningPlus': 'Learning', 'SelfService': 'Self-service', 'EmployeeProfile': 'HR',
             'ProjectManagement': 'Projects', 'ProjectControl': 'Projects', 'ZeoProjects': 'Projects', 'OrganisationManager': 'Company',
             'ZeoDocs': 'Documents', 'ZeoFlow': 'Workflows'}


# v1.107.10 (QA 6/16 on 1.107.9) Settings › Field access listed the HR screens by their table names ("Emp_masters", "Emp_ documentss",
# "Employee_leave_requests") and fields as "Emp Mobile Number 1", "Emp Relegion": the names a user knows instead
SCREEN_NAMES = {'EmpManagement.emp_master': 'Employees', 'EmpManagement.emp_family': 'Employee family', 'EmpManagement.emp_documents':
                'Employee documents', 'EmpManagement.emp_qualification': 'Employee qualifications', 'EmpManagement.emp_job_history':
                'Employee job history', 'calendars.employee_leave_request': 'Leave requests', 'calendars.emp_leave_balance': 'Leave balances'}
_WORDS = {'emp': 'Employee', 'lv': 'Leave', 'relegion': 'religion', 'permenent': 'permanent', 'desgntn': 'designation', 'ctgry': 'category',
          'dept': 'department', 'brnch': 'branch', 'mstr': '', 'ot': 'overtime', 'latin': 'late in', 'applicablity': 'applicability',
          'critireas': 'criteria', 'lang': 'language', 'fam': 'family', 'exp': 'expiry'}


def _words(t, drop_emp=False):
    import re as _re
    parts = [w for w in _re.split(r'[\s_]+', str(t or '').strip()) if w]
    out = []
    for i, w in enumerate(parts):
        lw = w.lower()
        if drop_emp and i == 0 and lw == 'emp' and len(parts) > 1:
            continue
        if lw == 'id' and i == len(parts) - 1 and len(parts) > 1:
            continue
        out.append(_WORDS.get(lw, w) if lw in _WORDS else w)
    t = ' '.join(x for x in out if x)
    t = _re.sub(r'(\w*[bcdfgklmnprtvz]s)s\b', r'\1', t)      # "documentss" → "documents" (not "address")
    t = _re.sub(r'([bcdfghjklmnpqrstvwxz])ys\b', r'\1ies', t)  # "Historys", "Policys" → "Histories", "Policies" (not "holidays")
    t = t.replace('Employee Employee', 'Employee')
    return t[:1].upper() + t[1:].lower() if t else t


def nice_screen(model):
    mk = model_key(model)
    names = {k.lower(): v for k, v in SCREEN_NAMES.items()}
    if mk in names:
        return names[mk]
    return _words(str(model._meta.verbose_name_plural))


def nice_label(label):
    return _words(label, drop_emp=True)


def _rest_models():
    """(model label, screen title, app title) of the REST screens of the active apps."""
    from django.urls import get_resolver
    from ZeoApps.services import is_active, app_of
    out = {}

    def walk(patterns):
        for p in patterns:
            if hasattr(p, 'url_patterns'):
                walk(p.url_patterns)
                continue
            cb = getattr(p, 'callback', None)
            cls = getattr(cb, 'cls', None) or getattr(cb, 'view_class', None)
            if cls is None:
                continue
            m = None
            try:
                qs = getattr(cls, 'queryset', None)
                m = qs.model if qs is not None else getattr(getattr(getattr(cls, 'serializer_class', None), 'Meta', None), 'model', None)
            except Exception:   # noqa: BLE001
                m = None
            if m is None or m._meta.app_label not in REST_APPS:
                continue
            try:
                key = app_of(m)
                if key and not is_active(key):
                    continue
            except Exception:   # noqa: BLE001
                pass
            mk = model_key(m)
            if mk not in out:
                out[mk] = (mk, nice_screen(m), REST_APPS[m._meta.app_label])
    walk(get_resolver().url_patterns)
    return list(out.values())


def _now():
    from django.utils import timezone
    return timezone.now().isoformat(timespec='seconds')


def new_rule(d, user=None):
    """A rule from the screen's form (checked)."""
    model, field, mode = str(d.get('model') or ''), str(d.get('field') or ''), str(d.get('mode') or 'hide')
    m = get_model(model)
    if m is None:
        raise ValueError(_tr('Choose a screen.'))
    if _field_name(m, field) is None or field in NEVER:
        raise ValueError(_tr('Choose a field of the screen.'))
    if mode not in MODES:
        raise ValueError(_tr('Choose Hide or Read only.'))
    users = sorted({int(x) for x in (d.get('users') or []) if str(x).isdigit()})
    groups = sorted({int(x) for x in (d.get('groups') or []) if str(x).isdigit()})
    if not users and not groups:
        raise ValueError(_tr('Choose at least one user or role.'))
    return {'id': d.get('id') or uuid.uuid4().hex[:12], 'model': model_key(m), 'field': _field_name(m, field), 'mode': mode,
            'users': users, 'groups': groups, 'note': str(d.get('note') or '')[:200], 'active': bool(d.get('active', True)),
            'by': getattr(user, 'username', ''), 'at': _now()}


# ---------------------------------------------------------------------- v1.107.10 the employee in answers built by hand
# (QA 6/16 on 1.107.9) the employee page (employee-profile record: sections such as "contact" without an id), the employee directory and
# the report centre's employee reports sent a field hidden by Field access – nested in a section, or under a short name ("mobile").
EMP_ALIASES = {
    'emp_mobile_number_1': {'mobile', 'mobile_1', 'mobile_number', 'phone'}, 'emp_mobile_number_2': {'mobile_2', 'phone_2'},
    'emp_personal_email': {'personal_email'}, 'emp_company_email': {'company_email', 'work_email', 'email'},
    'emp_date_of_birth': {'dob', 'date_of_birth', 'birth_date', 'birthday', 'age'}, 'emp_gender': {'gender'},
    'emp_nationality': {'nationality'}, 'emp_marital_status': {'marital_status'}, 'emp_blood_group': {'blood_group'},
    'emp_relegion': {'religion'}, 'emp_father_name': {'father_name'}, 'emp_mother_name': {'mother_name'},
    'emp_permenent_address': {'permanent_address'}, 'emp_present_address': {'present_address'},
    'emp_profile_pic': {'photo', 'profile_pic', 'avatar'}, 'emp_city': {'city'},
}


def emp_hidden_keys(request):
    """the answer keys of the employee fields hidden from this user (empty: none)"""
    if not any_rules():
        return set()
    try:
        from EmpManagement.models import emp_master
        hide, _read = for_model(emp_master, request)
    except Exception:   # noqa: BLE001
        return set()
    keys = set()
    for n in hide or ():
        keys |= keys_of(n) | EMP_ALIASES.get(n, set())
        if n.startswith('emp_'):
            keys |= keys_of(n[4:])
    return keys - NEVER


def strip_emp(request, data, keys=None):
    """remove the hidden employee fields from an answer at any depth; a report's columns lose them too"""
    keys = emp_hidden_keys(request) if keys is None else keys
    if not keys:
        return data

    def walk(x, depth=0):
        if depth > 8:
            return
        if isinstance(x, dict):
            for k in [k for k in x if k in keys]:
                x.pop(k, None)
            if isinstance(x.get('columns'), list):
                x['columns'] = [c for c in x['columns'] if not (isinstance(c, dict) and c.get('key') in keys)]
            for v in x.values():
                walk(v, depth + 1)
        elif isinstance(x, list):
            for v in x:
                walk(v, depth + 1)
    walk(data)
    return data
