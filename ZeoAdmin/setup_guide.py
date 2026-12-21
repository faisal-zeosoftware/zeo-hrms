"""v1.56.0 – setup guide: a new company from the first screen to the first payroll in 14 steps and one optional step.

Each step reads what the company already has (most of the setup lives in its own screens), shows the main settings with
the country pack's defaults, saves them on Next and lists what is missing in plain words with a link to fix it.
Checks of level 'block' stop Next (and go-live); 'warn' are listed and can be accepted at go-live with a note.
Re-running a step adds what is missing and never deletes data.
"""
from zeo.tz import today as _zt_today, local as _zt_local   # v1.73.16 the user's / company's day, not the server's UTC day
import datetime
import logging
from decimal import Decimal

from django.apps import apps
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from Translations.i18n import tr

log = logging.getLogger(__name__)
M = apps.get_model
MS = '/main-sidebar/'


class GuideError(Exception):
    def __init__(self, msg, problems=None, status=400):
        super().__init__(msg)
        self.problems = problems or {}
        self.status = status


def has(label):
    try:
        M(label)
        return True
    except LookupError:
        return False


def chk(key, ok, text, link=None, level='block'):
    return {'key': key, 'ok': bool(ok), 'level': level, 'text': tr(text) if isinstance(text, str) else text, 'link': link}


def field(key, label, value, kind='text', options=None, help='', readonly=False, purple=False):
    return {'key': key, 'label': tr(label), 'value': value, 'type': kind, 'options': [{'value': v, 'label': tr(l)} for v, l in (options or [])],
            'help': tr(help) if help else '', 'readonly': readonly, 'new': purple}


def link(label, path):
    return {'label': tr(label), 'link': MS + path}


def iso(d):
    return d.isoformat() if d else None


def _date(v):
    if not v:
        return None
    if isinstance(v, datetime.date):
        return v
    try:
        return datetime.date.fromisoformat(str(v)[:10])
    except ValueError:
        raise GuideError(tr('Enter a valid date (YYYY-MM-DD).'))


def _int(v, lo, hi, label):
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise GuideError(tr('{0}: enter a whole number.', tr(label)))
    if not lo <= n <= hi:
        raise GuideError(tr('{0}: enter a number from {1} to {2}.', tr(label), lo, hi))
    return n


def company():
    C = M('UserManagement', 'company')
    return C.objects.filter(schema_name=connection.schema_name).first()


def pack():
    try:
        from CountryPack.services import current_pack
        return current_pack()
    except Exception:
        return {'pack': 'GEN', 'country_name': '', 'currency': {'code': ''}}


def is_ae():
    return pack().get('pack') == 'AE'


def active_apps():
    try:
        from ZeoApps import services as S
        return S.active_keys()
    except Exception:
        return ['hrms', 'payroll']


def payroll_on():
    return 'payroll' in active_apps()


def branches():
    return list(M('OrganisationManager', 'brnch_mstr').objects.order_by('id'))


def categories():
    C = M('OrganisationManager', 'ctgry_master')
    return list(C.objects.filter(Q(ctgry_is_active=True) | Q(ctgry_is_active__isnull=True)).order_by('ctgry_title'))


import threading as _threading
_ME = _threading.local()


def set_user(u):
    """v1.80.4 (#213) the signed-in user of the request (the step "Your employee record")"""
    _ME.u = u


def cur_user():
    return getattr(_ME, 'u', None)


def my_record(user):
    """the active employee linked to the user (None when there is none)"""
    if user is None or not getattr(user, 'pk', None):
        return None
    return employees().filter(users_id=user.pk).order_by('id').first()


def admins_linked():
    """an administrator of the company is linked to an active employee"""
    try:
        from tenant_users.permissions.models import UserTenantPermissions as UTP
        ids = list(UTP.objects.filter(is_superuser=True).values_list('profile_id', flat=True))
    except Exception:   # noqa: BLE001
        return True
    return employees().filter(users_id__in=ids).exists()


def me_linked():
    u = cur_user()
    return my_record(u) is not None if u is not None and getattr(u, 'pk', None) else admins_linked()


def _uname(u):
    """(first, last) of a user – the full name split, else the sign-in name"""
    full = ''
    try:
        full = (u.get_full_name() or '').strip()
    except Exception:   # noqa: BLE001
        pass
    full = full or ' '.join(x for x in (getattr(u, 'first_name', ''), getattr(u, 'last_name', '')) if x).strip() or (u.username or '').split('@')[0]
    a, _, b = full.partition(' ')
    return a, b


def _me_state():
    u = cur_user()
    if u is None or not getattr(u, 'pk', None):
        return None
    me = my_record(u)
    out = {'user': ' '.join(_uname(u)).strip() or u.username, 'email': u.email or '',
           'linked': {'id': me.pk, 'code': me.emp_code, 'name': f'{me.emp_first_name or ""} {me.emp_last_name or ""}'.strip()} if me else None}
    if me:
        return out
    em = (u.email or '').strip().lower()
    cands = []
    for e in employees().filter(users__isnull=True).order_by('emp_code', 'pk')[:500]:
        mail = (e.emp_personal_email or e.emp_company_email or '').strip().lower()
        cands.append({'id': e.pk, 'code': e.emp_code, 'name': f'{e.emp_first_name or ""} {e.emp_last_name or ""}'.strip(), 'email': mail, 'match': bool(em) and mail == em})
    cands.sort(key=lambda c: not c['match'])
    # v1.107.10: when no row can be picked, say why (before: the button was greyed out without a word)
    pick_note = ''
    if not cands:
        taken = employees().filter(users__isnull=False).count()
        if taken:
            pick_note = tr('Every employee already has a login of their own ({0}). If one of them is you, unlink that login in '
                           'Settings › Users or on your employee page (Login › Unlink) and your row can be picked here; '
                           'otherwise create your employee record.', taken)
        else:
            pick_note = tr('There are no employees yet – import the employees first, or create your employee record.')
    opts = {}
    for key, label, field_ in (('branch', 'OrganisationManager.brnch_mstr', 'branch_name'), ('department', 'OrganisationManager.dept_master', 'dept_name'),
                               ('designation', 'OrganisationManager.desgntn_master', 'desgntn_job_title'), ('category', 'OrganisationManager.ctgry_master', 'ctgry_title')):
        try:
            opts[key] = [{'id': r[0], 'name': r[1]} for r in M(*label.split('.')).objects.order_by(field_).values_list('id', field_)[:500]]
        except Exception:   # noqa: BLE001
            opts[key] = []
    first_ = lambda k: opts[k][0]['id'] if len(opts[k]) == 1 else None   # noqa: E731 – one choice is chosen already
    code = ''
    try:
        from EmployeeProfile.services import auto_code_enabled, preview_code
        b = first_('branch')
        if auto_code_enabled(b):
            code = preview_code(b) or ''
    except Exception:   # noqa: BLE001
        pass
    from zeo.tz import today as _t
    out.update({'candidates': cands, 'pick_note': pick_note, 'options': opts,
                'prefill': {'first': _uname(u)[0], 'last': _uname(u)[1], 'email': u.email or '', 'joined': _t().isoformat(), 'code': code,
                            'branch': first_('branch'), 'department': first_('department'), 'designation': first_('designation'), 'category': first_('category')}})
    return out


def act_link_me(v, user, base_url=''):
    """the administrator picks their own row (after an upload) – the row is linked to their user; no second login"""
    E = M('EmpManagement', 'emp_master')
    if my_record(user) is not None:
        raise GuideError(tr('Your user is already linked to an employee record.'))
    e = employees().filter(pk=v.get('me_employee') or 0).first()
    if e is None:
        raise GuideError(tr('Choose your row in the employees.'), problems={'me_employee': tr('Required.')})
    if e.users_id and e.users_id != user.pk:
        raise GuideError(tr('This employee already has a login of their own – choose your own row.'))
    E.objects.filter(pk=e.pk).update(users=user)
    return tr('Your user is linked to the employee {0}.', f'{e.emp_code} {e.emp_first_name or ""}'.strip())


def act_create_me(v, user, base_url=''):
    """the administrator's own employee record, linked to their user (no second login)"""
    import datetime as _dt
    E = M('EmpManagement', 'emp_master')
    if my_record(user) is not None:
        raise GuideError(tr('Your user is already linked to an employee record.'))
    probs = {}
    first = str(v.get('me_first') or '').strip()
    if not first:
        probs['me_first'] = tr('Required.')
    try:
        joined = _dt.date.fromisoformat(str(v.get('me_joined') or '')[:10])
    except ValueError:
        joined = None
        probs['me_joined'] = tr('Required.')
    refs = {}
    for key, label in (('branch', 'OrganisationManager.brnch_mstr'), ('department', 'OrganisationManager.dept_master'),
                       ('designation', 'OrganisationManager.desgntn_master'), ('category', 'OrganisationManager.ctgry_master')):
        refs[key] = M(*label.split('.')).objects.filter(pk=v.get('me_' + key) or 0).first()
        if refs[key] is None:
            probs['me_' + key] = tr('Required.')
    code = str(v.get('me_code') or '').strip()
    if not code and refs.get('branch') is not None:
        try:
            from EmployeeProfile.services import auto_code_enabled, allocate_code
            if auto_code_enabled(refs['branch'].pk):
                code = allocate_code(refs['branch'].pk) or ''
        except Exception:   # noqa: BLE001
            log.exception('setup guide: employee code')
    if not code:
        probs['me_code'] = tr('Required.')
    elif E.objects.filter(emp_code__iexact=code).exists():
        probs['me_code'] = tr('Already used.')
    if probs:
        raise GuideError(tr('Fill in the marked fields.'), problems=probs)
    email = str(v.get('me_email') or user.email or '').strip()
    with transaction.atomic():
        e = E(emp_code=code[:50], emp_first_name=first[:100], emp_last_name=str(v.get('me_last') or '').strip()[:100], emp_joined_date=joined,
              emp_personal_email=email or None, emp_branch_id=refs['branch'], emp_dept_id=refs['department'], emp_desgntn_id=refs['designation'],
              emp_ctgry_id=refs['category'], users=user, is_active=True)
        e.save(authenticated_user=user)
    return tr('Your employee record {0} is made and linked to your user.', code)


def employees():
    E = M('EmpManagement', 'emp_master')
    return E.objects.filter(Q(is_active=True) | Q(is_active__isnull=True))


def no_manager_count():
    """v1.107.10: employees without a manager, counted the same way in step 10 (approvals) and step 11 (employees) – one
    employee without a manager is the head of the company, so only the others are a gap (before: step 10 counted the head too)."""
    E = employees()
    return max(0, E.filter(emp_reporting_manager__isnull=True, emp_reports_to__isnull=True).count() - 1) if E.exists() else 0


def feat(key):
    """v1.75.1 Settings › Features of HRMS: is the feature on (a company made before 1.75.1 has every feature on)"""
    try:
        from ZeoApps.hrfeatures import on
        return on(key)
    except Exception:   # noqa: BLE001
        return True


STEP_FEATURE = {'shifts': 'shifts'}   # v1.75.1 a step of a feature that is off is not needed (shown as "Not used")


def step_needed(key):
    f = STEP_FEATURE.get(key)
    return not f or feat(f)


def guide():
    return M('ZeoAdmin', 'SetupGuide').get()


def profile():
    if not has('OrgStructure.CompanyProfile'):
        return None
    P = M('OrgStructure', 'CompanyProfile')
    return P.objects.order_by('id').first() or P.objects.create()


def pp_settings():
    return M('PayrollPlus', 'PayrollPlusSettings').get() if has('PayrollPlus.PayrollPlusSettings') else None


def company_paystructure(create=False):
    """The pay structure that applies to the whole company (no branch, department, category or designation)."""
    PS = M('PayrollManagement', 'PayStructure')
    for p in PS.objects.order_by('id'):
        if not p.branch.exists() and not p.department.exists() and not p.category.exists() and not p.designation.exists():
            return p
    if create:
        return PS.objects.create(salary_calculation_type='FIXED_DAYS', fixed_working_days=30, attendance_cycle_type='MONTH', payday=28,
                                 working_days=['MON', 'TUE', 'WED', 'THU', 'FRI'], payroll_start_month=_zt_today().replace(day=1))
    return PS.objects.order_by('id').first()


# ====================================================================== steps
BIG_DAYS = 60   # v1.107.10 (QA): step 11 names the employees with more annual leave than this (joining-date balances)

STEPS = [
    # key, number, title, stage, can skip, optional
    ('start', 1, 'Country, industry, apps', 'Company', False, False),
    ('company', 2, 'Legal and HR policies', 'Company', False, False),
    ('branches', 3, 'Branches and locations', 'Company', False, False),
    ('numbering', 4, 'Document numbers', 'Company', True, False),
    ('organisation', 5, 'Departments, grades', 'Company', False, False),
    ('time', 6, 'Calendar and attendance', 'Time and leave', False, False),
    ('shifts', 7, 'Shifts and rosters', 'Time and leave', True, False),
    ('leave', 8, 'Leave types and policies', 'Time and leave', False, False),
    ('payroll', 9, 'Components and bank file', 'Pay and approvals', False, False),
    ('approvals', 10, 'Chains and controls', 'Pay and approvals', False, False),
    ('employees', 11, 'Import and go-live data', 'People and go-live', False, False),
    ('users', 12, 'Roles and logins', 'People and go-live', False, False),
    ('modules', 13, 'Optional modules', 'People and go-live', True, True),
    ('communication', 14, 'Letters, policies, e-mail', 'People and go-live', True, False),
    ('golive', 15, 'Readiness check', 'People and go-live', False, False),
]
NAMES = {'start': 'Start', 'company': 'Company', 'branches': 'Branches', 'numbering': 'Numbering', 'organisation': 'Organisation',
         'time': 'Time', 'shifts': 'Shifts', 'leave': 'Leave', 'payroll': 'Payroll', 'approvals': 'Approvals', 'employees': 'Employees',
         'users': 'Users', 'modules': 'More modules', 'communication': 'Communication', 'golive': 'Go live'}
KEYS = [s[0] for s in STEPS]
BY_KEY = {s[0]: s for s in STEPS}


# ---------------------------------------------------------------------- 1 start
def s_start():
    c = company()
    p = pack()
    act = active_apps()
    try:
        from ZeoApps import services as S
        apps_rows = [{'key': a[0], 'title': tr(a[2]), 'active': a[0] in act, 'installed': S.installed(a[0])} for a in S.APPS]
        ind_code, ind_label = S.company_industry()
        industries = S.company_industries()
    except Exception:
        apps_rows, ind_code, ind_label, industries = [], '', '', []
    fy = profile().fiscal_year_start_month if profile() else 1
    months = [(i, datetime.date(2026, i, 1).strftime('%B')) for i in range(1, 13)]
    return {
        'fills': ['Country pack: captions, ID fields, rules, holidays', 'Industry templates for leave, shifts and HSE', 'Apps activated with the industry'],
        'fields': [
            field('country', 'Country', p.get('country_name') or getattr(c, 'country', ''), readonly=True, help='Set when the company was made – Settings › Country settings.'),
            field('industry', 'Industry', ind_code, 'select', [(i.get('code') if isinstance(i, dict) else i[0], i.get('label') if isinstance(i, dict) else i[1]) for i in industries] if industries else [(ind_code, ind_label or ind_code)]),
            field('currency', 'Currency', (p.get('currency') or {}).get('code') or getattr(c, 'currency', ''), readonly=True),
            field('leave_year', 'Leave year starts', fy or 1, 'select', months),
            field('languages', 'Languages', 'English and Arabic', readonly=True, help='Each user chooses English or Arabic.'),
            field('hr_features', 'HR features to start with', 'standard', 'select', _feature_presets(),
                  help='A new company starts with the standard features only – no approval set-up, no shifts, no advanced payroll. '
                       'Choose a preset to switch on more now, or switch features on one by one later in HR settings › HR features.'),
        ],
        'features': _feature_rows(),
        'apps': apps_rows,
        'links': [link('Apps', 'settings/apps'), link('Country settings', 'settings/country-settings'), link('HR features', 'settings/hr-features')],
        'actions': [{'key': 'country_defaults', 'label': tr('Apply the country defaults'), 'help': tr('Adds missing document types, leave types, statutory schemes and the weekend. Safe to run again.')}],
        'checks': [
            chk('country', p.get('pack') and (p.get('pack') != 'GEN' or getattr(c, 'country', None)), 'Choose the country of the company.', MS + 'settings/country-settings'),
            chk('apps', any(a in act for a in ('hrms', 'payroll', 'projects', 'crm', 'property', 'maintenance', 'assets', 'hse')), 'Switch on at least one app.', MS + 'settings/apps'),
            chk('payroll_app', 'payroll' in act, 'Payroll is not switched on – the payroll steps are shown for information.', MS + 'settings/apps', 'warn'),
        ],
    }


def _feature_presets():
    try:
        from ZeoApps.hrfeatures import PRESETS
        return [('standard', 'Standard features only')] + [(k, v[0]) for k, v in PRESETS.items()]
    except Exception:   # noqa: BLE001
        return [('standard', 'Standard features only')]


def _feature_rows():
    try:
        from ZeoApps.hrfeatures import listing
        return [{'key': f['key'], 'title': tr(f['label']), 'group': tr(f['group']), 'on': f['on'], 'help': tr(f['help'])} for f in listing()['features']]
    except Exception:   # noqa: BLE001
        return []


def save_start(v, user):
    if v.get('hr_features') and v['hr_features'] != 'standard':   # v1.75.1 a preset switches its features on (nothing is switched off)
        try:
            from ZeoApps.hrfeatures import PRESETS, save as _fsave
            if v['hr_features'] in PRESETS:
                _fsave({k: True for k in PRESETS[v['hr_features']][1]}, user)
        except Exception:
            log.exception('setup guide: HR features preset')
    try:
        from ZeoApps import services as S
        code, _ = S.company_industry()
        if v.get('industry') and v['industry'] != code:
            c = company()
            c.industry_type = v['industry']
            c.save(update_fields=['industry_type'])
    except Exception:
        log.exception('setup guide: industry')
    if v.get('leave_year') and profile() is not None:
        p = profile()
        p.fiscal_year_start_month = _int(v['leave_year'], 1, 12, 'Leave year starts')
        p.save()


def act_country_defaults(v, user):
    from CountryPack.services import apply_defaults
    res = apply_defaults(user)
    added = res.get('added', []) if isinstance(res, dict) else []
    return tr('{0} items added; existing setup kept.', len(added))


# ---------------------------------------------------------------------- 2 company
CONTRACTS = [('unlimited', 'Unlimited'), ('limited', 'Limited (fixed term)')]


def s_company():
    c = company()
    p = profile()
    g = guide()
    pol = g.policies or {}
    brs = branches()
    prob_days = next((b.probation_period_days for b in brs if b.probation_period_days), None) or 180
    ps = company_paystructure()
    salary_days = (ps.fixed_working_days if ps and ps.salary_calculation_type == 'FIXED_DAYS' else 0) if ps else 30
    cp = None
    try:
        from CountryPack.services import company_rule_set
        cp = company_rule_set()
    except Exception:
        pass
    notice_default = ((cp or {}).get('notice_period') or {}).get('min_days', 30) if isinstance((cp or {}).get('notice_period'), dict) else 30
    return {
        'fills': ['Logo, stamp and signatory on the company profile', 'Probation and notice defaults of the country', 'Expiry list for licence and card'],
        'fields': [
            field('legal_name', 'Legal name', (p.legal_name if p else '') or getattr(c, 'name', '')),
            field('licence_no', 'Trade licence', p.licence_no if p else ''),
            field('licence_expiry', 'Licence expiry', iso(p.licence_expiry) if p else None, 'date'),
            field('employer_unique_id', 'MOHRE / WPS employer ID' if is_ae() else 'Employer ID (bank file)', getattr(c, 'employer_unique_id', '') or ''),
            *([field('bank_routing_code', 'Bank routing code of the salary account (9 digits)', getattr(c, 'bank_routing_code', '') or '',
                     help='The WPS file names the bank that pays the salaries by this code (on the bank letter).')] if is_ae() else []),   # v1.106.9 gap 12
            field('tax_id', 'TRN' if is_ae() else 'Tax number', p.tax_id if p else ''),
            field('probation_months', 'Probation', round(prob_days / 30), 'select', [(0, 'No probation'), (1, '1 month')] + [(m, tr('{0} months', m)) for m in range(2, 7)], purple=True,
                  help='Applied to every branch; an employment type can have its own.'),
            field('notice_days', 'Notice period (days)', pol.get('notice_days', notice_default), 'number', purple=True, help='The default notice of a resignation.'),
            field('contract_type', 'Contract type', pol.get('contract_type', 'unlimited'), 'select', CONTRACTS, purple=True,
                  help='The default MOHRE contract type of a new employee.' if is_ae() else 'The default contract type of a new employee.'),
            field('salary_days', 'Salary days per month', salary_days or 0, 'select', [(30, '30 days (fixed)'), (0, 'Calendar days of the month')], purple=True,
                  help='The daily rate: monthly salary ÷ these days.'),
        ],
        'links': [link('Company profile', 'org-structure'), link('Company', 'settings/location-master')],
        'checks': [
            chk('legal_name', (p and p.legal_name) or getattr(c, 'name', ''), 'Enter the legal name.'),
            chk('licence', p and p.licence_no, 'Enter the trade licence number.', level='warn'),
            # v1.107.2 (QA 13) India has no wage protection file: the employer ID is a warning there, not a block of go-live (an
            # Indian company could not go live without a 13-digit "employer ID" its bank file never uses)
            chk('wps_id', not payroll_on() or getattr(c, 'employer_unique_id', ''), 'Enter the WPS employer ID – the bank file needs it.' if is_ae() else 'Enter the employer ID of the bank file.',
                level='warn' if pack().get('pack') == 'IN' else 'block'),
            chk('wps_routing', not payroll_on() or not is_ae() or _routing_ok(c), 'Enter the bank routing code of the salary account – the WPS file needs it.'),   # v1.106.9 gap 12
            chk('policies', pol.get('notice_days') is not None and pol.get('contract_type'), 'Set the probation, notice period and salary days, then save.'),
        ],
    }


def _routing_ok(c):
    """v1.106.9 (bulk test gap 12): the employer's bank routing code for the WPS file – the company's, or every branch's own (Payroll controls).
    The guide passed Payroll ("All 5 checks passed") while the WPS file had 000000000."""
    rc = (getattr(c, 'bank_routing_code', '') or '').strip()
    if rc and rc.strip('0'):
        return True
    try:
        if has('PayrollPlus.BranchWPS'):
            own = {x.branch_id for x in M('PayrollPlus', 'BranchWPS').objects.all() if (getattr(x, 'bank_routing_code', '') or '').strip('0 ')}
            branches = set(M('OrganisationManager', 'brnch_mstr').objects.values_list('pk', flat=True))
            return bool(branches) and branches <= own
    except Exception:   # noqa: BLE001
        pass
    return False


def save_company(v, user):
    c = company()
    p = profile()
    if 'legal_name' in v and p is not None:
        p.legal_name = (v.get('legal_name') or '').strip()[:200]
    if p is not None:
        for k in ('licence_no', 'tax_id'):
            if k in v:
                setattr(p, k, (v.get(k) or '').strip()[:60])
        if 'licence_expiry' in v:
            p.licence_expiry = _date(v.get('licence_expiry'))
        if is_ae() and p.tax_id and (not p.tax_id.isdigit() or len(p.tax_id) != 15):
            raise GuideError(tr('TRN must be 15 digits.'), {'tax_id': 'Invalid.'})
        p.save()
    if 'bank_routing_code' in v and hasattr(c, 'bank_routing_code'):   # v1.106.9 (bulk test gap 12)
        rc = (v.get('bank_routing_code') or '').strip()
        if rc and (not rc.isdigit() or len(rc) != 9):
            raise GuideError(tr('The bank routing code has 9 digits.'), {'bank_routing_code': 'Invalid.'})
        c.bank_routing_code = rc
        c.save(update_fields=['bank_routing_code'])
    if 'employer_unique_id' in v:
        eid = (v.get('employer_unique_id') or '').strip()
        if eid and is_ae() and (not eid.isdigit() or len(eid) != 13):
            raise GuideError(tr('The WPS employer ID has 13 digits.'), {'employer_unique_id': 'Invalid.'})
        if len(eid) > 13:   # v1.107.2 (QA 13) say which field – a longer ID gave "A text is longer than its field allows"
            raise GuideError(tr('The employer ID of the bank file has at most 13 characters.'), {'employer_unique_id': tr('At most 13 characters.')})
        c.employer_unique_id = eid
        c.save(update_fields=['employer_unique_id'])
    g = guide()
    pol = dict(g.policies or {})
    if 'notice_days' in v:
        pol['notice_days'] = _int(v['notice_days'], 0, 365, 'Notice period (days)')
    if 'contract_type' in v:
        if v['contract_type'] not in dict(CONTRACTS):
            raise GuideError(tr('Choose the contract type.'))
        pol['contract_type'] = v['contract_type']
    if 'probation_months' in v:
        m = _int(v['probation_months'], 0, 6, 'Probation')
        pol['probation_months'] = m
        M('OrganisationManager', 'brnch_mstr').objects.update(probation_period_days=m * 30)
    if 'salary_days' in v:
        d = _int(v['salary_days'], 0, 31, 'Salary days per month')
        pol['salary_days'] = d
        ps = company_paystructure(create=True)
        if d:
            ps.salary_calculation_type, ps.fixed_working_days = 'FIXED_DAYS', d
        else:
            ps.salary_calculation_type = 'CALENDAR_DAYS'
        ps.save()
    g.policies = pol
    g.save(update_fields=['policies', 'updated_at'])
    try:   # v1.105.4: the head office takes the new licence, TRN and the rest of the company (only empty fields)
        from ZeoApps.branchinherit import inherit
        with transaction.atomic():
            inherit(user)
    except Exception:   # noqa: BLE001
        pass


# ---------------------------------------------------------------------- 3 branches
def s_branches():
    BW = {x.branch_id: x for x in M('PayrollPlus', 'BranchWPS').objects.all()} if has('PayrollPlus.BranchWPS') else {}
    L = M('OrgStructure', 'Location') if has('OrgStructure.Location') else None
    c = company()
    rows, missing_state, missing_wps = [], [], []
    for b in branches():
        locs = list(L.objects.filter(Q(branch_id=b.pk) | Q(branch_ids__contains=[b.pk])).values_list('name', 'geofence_radius_m')) if L else []
        w = BW.get(b.pk)
        eid = (w.employer_unique_id if w and w.employer_unique_id else '') or getattr(c, 'employer_unique_id', '')
        rows.append([b.branch_name, str(b.br_state_id or '') if b.br_state_id_id else '', eid or '', ', '.join(f'{n} ({r or 0} m)' for n, r in locs) or '–'])
        if not b.br_state_id_id:
            missing_state.append(b.branch_name)
        if not eid:
            missing_wps.append(b.branch_name)
    return {
        'fills': ['Head office from the company', 'GPS geofence radius for each location', 'Bank routing from the company bank'],
        'tables': [{'title': tr('Branches'), 'columns': [tr('Branch'), tr('Emirate') if is_ae() else tr('State'), tr('WPS employer ID') if is_ae() else tr('Employer ID'), tr('Locations')],
                    'rows': rows, 'add': MS + 'settings/branch-master'}],
        'links': [link('Branches', 'settings/branch-master'), link('Locations', 'org-structure'), link('WPS per branch', 'salary-options/payroll-controls')],
        'template': 'branches',
        'checks': [
            chk('branch', rows, 'Add at least one branch.', MS + 'settings/branch-master'),
            chk('state', not missing_state, tr('Give every branch its emirate: {0}.', ', '.join(missing_state)) if is_ae() else tr('Give every branch its state: {0}.', ', '.join(missing_state)), MS + 'settings/branch-master', 'warn'),
            chk('wps', not payroll_on() or not missing_wps or pack().get('pack') == 'IN', tr('WPS employer ID missing: {0}.', ', '.join(missing_wps)), MS + 'salary-options/payroll-controls', 'warn' if not is_ae() else 'block'),   # v1.107.2 no WPS in India
        ],
    }


# ---------------------------------------------------------------------- 4 numbering
def s_numbering():
    from . import numbering as N
    P = N.active() or M('ZeoAdmin', 'NumberingPattern').get()
    labels = N.type_labels()
    codes = {t: (P.codes or {}).get(t) or c for t, c in N.SUGGESTED.items()}
    EC = M('EmployeeProfile', 'EmployeeCodeSetting') if has('EmployeeProfile.EmployeeCodeSetting') else None
    ec = EC.objects.filter(branch_id__isnull=True).first() if EC else None
    emp_pattern = (f'{ec.prefix}{{SEQ:{ec.padding}}}' if ec else 'E{SEQ:4}')
    try:
        prev = N.preview(P.pattern, codes)
    except Exception:
        prev = []
    problems = N.validate(P.pattern, codes)
    return {
        'fills': ['A suggested code for each of the 28 document types', 'The same pattern on every branch and location', 'The employee code pattern'],
        'fields': [
            field('pattern', 'Pattern', P.pattern, purple=True, help='Tokens: {TYPE} code · {BRANCH} branch code · {LOC} location code · {YYYY} / {YY} year · {MM} month · {SEQ:n} counter of n digits.'),
            field('scope', 'Counter', P.scope, 'select', M('ZeoAdmin', 'NumberingPattern').SCOPE, purple=True),
            field('restart', 'Restart', P.restart, 'select', M('ZeoAdmin', 'NumberingPattern').RESTART, purple=True),
            field('employee_code', 'Employee code', emp_pattern, purple=True, help='E{SEQ:4} for the company, or a prefix per branch in Employee code numbering.'),
            field('active', 'Use this pattern for every document type', bool(P.active), 'check', purple=True,
                  help='Numbers already issued are kept. Switched off, the prefix rows of Document numbering work again.'),
        ],
        'codes': [{'area': tr(a), 'types': [{'type': t, 'label': tr(labels.get(t, t)), 'code': codes.get(t, '')} for t in ts]} for a, ts in N.AREAS],
        'preview': prev + ([ (f"{ec.prefix}{'1'.zfill(ec.padding)}") ] if ec else ['E0001']),
        'links': [link('Document numbering', 'settings/document-numbering'), link('Employee code numbering', 'employee-master-tools/code-numbering')],
        'template': 'numbering',
        'checks': [
            chk('pattern', not problems, ' '.join(problems) or 'Pattern is fine.'),
            # v1.107.10 (manual test) the preview showed LV-HO-2026-00001 while leave and loans kept their old prefixes
            # (AUH-LEA-0001, ZEO-LOA-0001): the pattern is used only once "Use this pattern for every document type" is ticked
            chk('active', bool(P.active), 'This pattern is in use for every document type.' if P.active else
                'Not in use yet – documents keep the prefixes of Document numbering until "Use this pattern for every document type" is ticked.',
                None, 'warn'),
            chk('employee_code', ec is not None and ec.enabled, 'Set the employee code pattern before the employee import.', MS + 'employee-master-tools/code-numbering', 'warn'),
        ],
    }


def save_numbering(v, user):
    from . import numbering as N
    P = M('ZeoAdmin', 'NumberingPattern').get()
    pattern = (v.get('pattern') or P.pattern or '').strip()
    codes = dict(P.codes or {})
    for t, c in (v.get('codes') or {}).items():
        if t in N.SUGGESTED:
            codes[t] = (c or '').strip().upper()
    full = {t: codes.get(t) or c for t, c in N.SUGGESTED.items()}
    problems = N.validate(pattern, full)
    if problems:
        raise GuideError(' '.join(problems), {'pattern': problems[0]})
    if v.get('scope') in dict(P.SCOPE):
        P.scope = v['scope']
    if v.get('restart') in dict(P.RESTART):
        P.restart = v['restart']
    P.pattern, P.codes = pattern, full
    if 'active' in v:
        on = str(v['active']).lower() in ('1', 'true', 'yes', 'on')
        if on and not P.active:
            P.applied_at, P.applied_by_id = timezone.now(), getattr(user, 'pk', None)
        P.active = on
    P.save()
    ep = (v.get('employee_code') or '').strip()
    if ep and has('EmployeeProfile.EmployeeCodeSetting'):
        import re
        m = re.fullmatch(r'([A-Za-z0-9\-_/]*)\{SEQ:(\d)\}', ep)
        if not m:
            raise GuideError(tr('Employee code: a prefix and {SEQ:n}, e.g. E{SEQ:4}.'), {'employee_code': 'Invalid.'})
        EC = M('EmployeeProfile', 'EmployeeCodeSetting')
        row = EC.objects.filter(branch_id__isnull=True).first() or EC(branch_id=None, next_number=1)
        row.prefix, row.padding, row.enabled, row.updated_by_id = m.group(1), int(m.group(2)), True, getattr(user, 'pk', None)
        E = M('EmpManagement', 'emp_master')
        # the next free number after the codes already used with this prefix
        n = row.next_number or 1
        while E.objects.filter(emp_code__iexact=row.format(n)).exists():
            n += 1
        row.next_number = n
        row.save()


# ---------------------------------------------------------------------- 5 organisation
def s_organisation():
    D, G, C = M('OrganisationManager', 'dept_master'), M('OrganisationManager', 'desgntn_master'), M('OrganisationManager', 'ctgry_master')
    rows = [[tr('Departments'), D.objects.count()], [tr('Designations'), G.objects.count()], [tr('Categories'), C.objects.count()]]
    for lbl, model in (('Grades', 'Grade'), ('Employment types', 'EmploymentType'), ('Cost centres', 'CostCenter'), ('Locations', 'Location')):
        if has(f'OrgStructure.{model}'):
            rows.append([tr(lbl), M('OrgStructure', model).objects.count()])
    dup = []
    for model, f in ((D, 'dept_name'), (G, 'desgntn_job_title'), (C, 'ctgry_title')):
        names = [((x or '').strip().lower()) for x in model.objects.values_list(f, flat=True)]
        dup += sorted({n for n in names if n and names.count(n) > 1})
    return {
        'fills': ['Standard lists ready to load', 'Office and Labour categories', 'Import template for each list'],
        'tables': [{'title': tr('Lists'), 'columns': [tr('List'), tr('Count')], 'rows': rows}],
        'actions': [{'key': 'load_org', 'label': tr('Load the standard lists'), 'help': tr('Adds the standard departments, designations, categories, grades and employment types that are missing.')}],
        'links': [link('Departments', 'sub-sidebar/department-master'), link('Designations', 'sub-sidebar/designation-master'),
                  link('Categories', 'sub-sidebar/category-master'), link('Grades, cost centres, employment types', 'org-structure')],
        'checks': [
            chk('dept', D.objects.exists(), 'Add at least one department.', MS + 'sub-sidebar/department-master'),
            chk('desg', G.objects.exists(), 'Add at least one designation.', MS + 'sub-sidebar/designation-master'),
            chk('cat', C.objects.exists(), 'Add at least one category (e.g. Office, Labour).', MS + 'sub-sidebar/category-master'),
            chk('dup', not dup, tr('Names used twice: {0}.', ', '.join(dup[:8])), None, 'warn'),
        ],
    }


def act_load_org(v, user):
    out = []
    try:
        from OrgStructure.seed import load_standard
        with transaction.atomic():
            r = load_standard(overwrite=False)
        out.append(str(r if not isinstance(r, dict) else sum(x if isinstance(x, int) else len(x) if isinstance(x, (list, tuple)) else 0 for x in r.values())))
    except Exception:
        log.exception('setup guide: org standard lists')
    B = branches()
    D, G, C = M('OrganisationManager', 'dept_master'), M('OrganisationManager', 'desgntn_master'), M('OrganisationManager', 'ctgry_master')
    added = 0
    for model, f, code_f, names in ((D, 'dept_name', 'dept_code', ['Administration', 'Human Resources', 'Finance', 'Operations', 'Sales', 'IT']),
                                    (G, 'desgntn_job_title', 'desgntn_code', ['Manager', 'Supervisor', 'Officer', 'Assistant', 'Driver', 'Labourer']),
                                    (C, 'ctgry_title', 'ctgry_code', ['Office', 'Labour'])):
        if model.objects.exists():
            # v1.105.4: only a list that is still empty gets these – next to the standard lists of the company they made
            # near-duplicates ("IT" beside "Information Technology", "Office" beside "Office Staff" with no leave policy)
            continue
        for n in names:
            if not model.objects.filter(**{f'{f}__iexact': n}).exists():
                kw = {f: n, code_f: n[:3].upper() + str(model.objects.count() + 1)}
                try:
                    with transaction.atomic():
                        obj = model.objects.create(**kw)
                        br = next((x for x in model._meta.get_fields() if x.name == 'branch'), None)
                        if br is not None and br.many_to_many and B:
                            obj.branch.set(B)
                except Exception:
                    log.exception('setup guide: list %s', n)
                    continue
                added += 1
    # v1.105.4: the button also promised grades and employment types – none were added
    try:
        from OrgStructure import seed as OS
        with transaction.atomic():
            added += len(OS.load_employment_types())
        Gr = M('OrgStructure', 'Grade')
        if not Gr.objects.exists():
            try:
                from ZeoApps.branchinherit import company_row
                cur = getattr(getattr(company_row(), 'currency', None), 'currency_code', '') or 'AED'
            except Exception:   # noqa: BLE001
                cur = 'AED'
            with transaction.atomic():
                for lvl, (code, name) in enumerate((('G1', 'Entry level'), ('G2', 'Staff'), ('G3', 'Senior staff'), ('G4', 'Supervisor / lead'), ('G5', 'Manager')), 1):
                    Gr.objects.create(code=code, name=name, level=lvl, currency=cur[:3], created_by_id=getattr(user, 'pk', None))
                    added += 1
    except Exception:   # noqa: BLE001
        log.exception('setup guide: grades and employment types')
    return tr('Standard lists loaded: {0} added; existing entries kept.', added)


# ---------------------------------------------------------------------- 6 time
EID_WORDS = ('eid', 'arafat', 'arafah', 'hijri', 'islamic new year', 'prophet', 'mawlid', 'isra', 'ramadan', 'عيد')


def eid_holidays(year):
    H = M('calendars', 'holiday')
    return [h for h in H.objects.filter(start_date__year=year).order_by('start_date')
            if any(w in (h.description or '').lower() for w in EID_WORDS)]


def eid_coming(today=None):
    """v1.107.14 (QA): the Eid holidays still to come in the next twelve months (this year's and next year's). A company set up in
    December was asked to confirm the Eids of the year that had passed, and the coming year's dates were never offered."""
    today = today or _zt_today()
    return [h for h in eid_holidays(today.year) + eid_holidays(today.year + 1)
            if h.end_date and h.end_date >= today and h.start_date <= today + datetime.timedelta(days=366)]


def eid_confirmed(g, years):
    return set(x for y in years for x in (g.eid or {}).get(str(y), {}).get('confirmed', []))


def s_time():
    year = _zt_today().year
    W = M('calendars', 'weekend_calendar')
    H = M('calendars', 'holiday')
    wk = W.objects.filter(year=year).first() or W.objects.order_by('-year').first()
    off = [d for d in ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday') if wk and getattr(wk, d) == 'leave'] if wk else []
    R = M('AttendancePlus', 'AttendanceRule') if has('AttendancePlus.AttendanceRule') else None
    rule = R.objects.filter(scope='company', is_active=True).order_by('priority').first() if R else None
    Dev = M('AttendancePlus', 'Device') if has('AttendancePlus.Device') else None
    g = guide()
    conf = eid_confirmed(g, (year, year + 1))
    eids = eid_coming()   # v1.107.14 (QA): the coming twelve months, not the calendar year (was eid_holidays(year))
    pend = [h for h in eids if h.pk not in conf]
    return {
        'fills': ['Holidays and weekend of the country', 'Moving holidays (Eid) marked to confirm', 'Late, early and overtime rules'],
        'fields': [
            # v1.107.2 (QA): a company without devices or attendance entry – every working day without a punch was "absent"
            field('recorded', 'Attendance', 'no' if not _att_recorded() else 'yes', 'select',
                  [('yes', 'We record attendance'), ('no', 'We do not record attendance')], purple=True,
                  help='Record (devices, the mobile app or HR entry): a working day without a punch is absent and unpaid. '
                       'Do not record: nobody is marked absent for a missing punch – only leave counts as absence.'),
            field('weekend', 'Weekend', ' and '.join(tr(d.title()) for d in off) or tr('Not set'), readonly=True, help='Settings › Weekend calendar.'),
            field('start', 'Working hours from', rule.default_start.strftime('%H:%M') if rule and rule.default_start else '09:00', 'time'),
            field('end', 'Working hours to', rule.default_end.strftime('%H:%M') if rule and rule.default_end else '18:00', 'time'),
            field('break', 'Break (minutes)', rule.break_minutes if rule else 60, 'number'),
            field('grace', 'Grace (minutes)', rule.grace_in_minutes if rule else 15, 'number'),
            field('ot_after', 'Overtime after (hours a day)', float(rule.ot_daily_threshold_hours or 8) if rule and rule.ot_daily_threshold_hours else 8, 'number',
                  help='Hours worked after the break (UAE: 8 a day).'),   # v1.106.9 (flow test): was 9 – 8.75 hours worked gave no overtime
            field('holidays', tr('Public holidays {0}', year), tr('{0} days loaded', H.objects.filter(start_date__year=year).count()), readonly=True),
        ],
        'eid': [{'id': h.pk, 'name': h.description, 'start': iso(h.start_date), 'end': iso(h.end_date), 'confirmed': h.pk in conf} for h in eids],
        'devices': Dev.objects.filter(is_active=True).count() if Dev else 0,
        'actions': [{'key': 'load_time', 'label': tr('Load the holidays and weekend of the country'), 'help': tr('This year and next; holidays already there are kept.')},
                    {'key': 'confirm_eid', 'label': tr('Confirm the Eid dates'), 'help': tr('The dates follow the moon sighting: change them if needed, then confirm. ZEO reminds you before each Eid.')}],
        'links': [link('Weekend calendar', 'settings/weekcalendar'), link('Holiday calendar', 'settings/holiday-calendar'),
                  link('Attendance rules', 'attendance-plus/rules'), link('Devices', 'attendance-plus/devices')],
        'matrix': True,
        'checks': [
            chk('weekend', off, 'Set the weekend.', MS + 'settings/weekcalendar'),
            chk('hours', rule is not None, 'Save the working hours (an attendance rule for the company is made).', MS + 'attendance-plus/rules'),
            chk('holidays', H.objects.filter(start_date__year=year).exists(), tr('Load the public holidays of {0}.', year), MS + 'settings/holiday-calendar'),
            chk('eid', not pend, tr('Confirm the dates of the coming Eid holidays: {0}.', ', '.join(h.description for h in pend[:4])), None, 'warn'),
        ] + _v1626_time_checks(),
    }


def _v1626_working_day_gaps():
    """v1.62.6 (item 22): active employees with no roster, shift pattern or weekend calendar (calendars/workdays.py decides nothing
    for them: every day counts as a working day)."""
    from datetime import timedelta
    from calendars.workdays import Plan
    today = _zt_today()
    p = Plan(today, today + timedelta(days=30))
    out = []
    for e in employees().order_by('emp_code'):
        if p.rules.pick(e, today)[0] is not None:
            continue
        if p.book is not None:
            if p.book.schedule_for(e, today) is not None:
                continue
            if any(k[0] == e.pk for k in p.book.entries) or any(k[0] == e.pk for k in p.book.overrides):
                continue
        out.append(e)
    return out


def _v1626_draft_rosters():
    """v1.62.6 (item 22): roster periods of next month that are not published yet (draft / sent / approved / sent back)."""
    if not has('ShiftPlanner.RosterPeriod'):
        return []
    import calendar as _c
    t = _zt_today()
    y, m = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
    a, b = t.replace(year=y, month=m, day=1), t.replace(year=y, month=m, day=_c.monthrange(y, m)[1])
    R = M('ShiftPlanner', 'RosterPeriod')
    return list(R.objects.filter(date_from__lte=b, date_to__gte=a).exclude(status='published').order_by('date_from'))


def _v1626_time_checks():
    """v1.62.6 (item 22): warnings – employees whose working days nothing decides, draft rosters of next month, employees whose
    holiday calendar was overwritten by a department / category weekend assignment (bug fixed 1 Nov 2026)."""
    out = []
    try:
        gaps = _v1626_working_day_gaps()
        out.append(chk('working_days', not gaps, tr('{0} employee(s) have no roster, shift pattern or weekend calendar – every day counts as a working day for them: {1}.',
                                                    len(gaps), ', '.join(e.emp_code for e in gaps[:8]) + (' …' if len(gaps) > 8 else '')),
                       MS + 'settings/weekcalendar', 'warn'))
    except Exception:
        log.exception('setup guide: working-day check')
    try:
        drafts = _v1626_draft_rosters()
        out.append(chk('draft_rosters', not drafts, tr('{0} roster(s) of next month are not published yet: {1}. Unpublished rosters do not count for attendance, leave or payroll.',
                                                       len(drafts), ', '.join(r.name for r in drafts[:5])), MS + 'shift-planner/rosters', 'warn'))
    except Exception:
        log.exception('setup guide: draft roster check')
    try:
        from calendars.holiday_repair import check as _hc
        bad = [r for r in _hc() if r['kind'] == 'bug']
        out.append(chk('holiday_overwritten', not bad, tr("{0} employee(s) have another calendar's public holidays (overwritten by a weekend assignment by department or category): {1}. Ask your ZEO support to run the holiday calendar repair.",
                                                          len(bad), ', '.join(r['code'] for r in bad[:8])), MS + 'settings/holiday-calendar', 'warn'))
    except Exception:
        log.exception('setup guide: holiday calendar check')
    return out


def _time(v, label):
    try:
        return datetime.time.fromisoformat(str(v)[:5])
    except ValueError:
        raise GuideError(tr('{0}: enter a time (HH:MM).', tr(label)))


def _att_recorded():
    try:
        from AttendancePlus.engine import attendance_recorded
        return attendance_recorded()
    except Exception:   # noqa: BLE001
        return True


def save_time(v, user):
    if not has('AttendancePlus.AttendanceRule'):
        return
    if v.get('recorded') in ('yes', 'no'):   # v1.107.2
        from AttendancePlus.engine import set_attendance_recorded
        set_attendance_recorded(v['recorded'] == 'yes', user)
    R = M('AttendancePlus', 'AttendanceRule')
    rule = R.objects.filter(scope='company', is_active=True).order_by('priority').first()
    if rule is None:
        rule = R(name='Company working hours', scope='company', is_active=True, priority=100)
    if v.get('start'):
        rule.default_start = _time(v['start'], 'Working hours from')
    if v.get('end'):
        rule.default_end = _time(v['end'], 'Working hours to')
    if 'break' in v:
        rule.break_minutes = _int(v['break'], 0, 240, 'Break (minutes)')
    if 'grace' in v:
        rule.grace_in_minutes = _int(v['grace'], 0, 120, 'Grace (minutes)')
    if v.get('ot_after') not in (None, ''):
        try:
            rule.ot_daily_threshold_hours = Decimal(str(v['ot_after']))
        except Exception:
            raise GuideError(tr('Overtime after: enter hours.'))
        rule.ot_enabled = True
        rule.ot_basis = 'daily'
    rule.save()


WEEKDAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']


def act_load_time(v, user):
    """The country's public holidays (this year and next) and, when the company has none, the weekend of the rule set –
    both assigned to every branch when nothing is assigned yet."""
    from CountryPack.holidays import seed_calendar
    year = _zt_today().year
    HC, AH = M('calendars', 'holiday_calendar'), M('calendars', 'assign_holiday')
    cal = HC.objects.filter(year=year).order_by('id').first() or HC.objects.create(calendar_title=tr('Public holidays {0}', year)[:100], year=year, created_by=user)
    added, _ = seed_calendar(cal, pack().get('pack') or 'GEN', year, user)
    # v1.106.9 (bulk test gap 29): the years before too, back to the first joining date (a company starting in 2024 / 2025 had no
    # holidays for those years – attendance and leave counted Eid as working days)
    try:
        first = M('EmpManagement', 'emp_master').objects.filter(emp_joined_date__isnull=False).order_by('emp_joined_date') \
            .values_list('emp_joined_date', flat=True).first()
        from CountryPack.holidays import ISLAMIC, confirm_known
        for y in range(max(first.year if first else year, min(ISLAMIC)), year):
            a_, _s = seed_calendar(cal, pack().get('pack') or 'GEN', y, user)
            added += a_
        confirm_known(pack().get('pack') or 'GEN', user)
    except Exception:   # noqa: BLE001
        log.exception('earlier years of holidays')
    brs = branches()
    if not AH.objects.exists() and brs:
        a = AH.objects.create(related_to='branch', holiday_model=cal, created_by=user)
        a.branch.set(brs)
    W, AW = M('calendars', 'weekend_calendar'), M('calendars', 'assign_weekend')
    made = False
    if not W.objects.exists():
        days = []
        try:
            from CountryPack.services import company_rule_set
            days = (company_rule_set() or {}).get('weekend_days') or []
        except Exception:
            days = []
        days = [d if isinstance(d, int) else WEEKDAYS.index(str(d).lower()) if str(d).lower() in WEEKDAYS else None for d in days] or [5, 6]
        kw = {d: ('leave' if i in days else 'fullday') for i, d in enumerate(WEEKDAYS)}
        w = W.objects.create(calendar_code='WEEKEND', description=tr('Weekend of the country'), year=year, created_by=user, **kw)
        if brs and not AW.objects.exists():
            a = AW.objects.create(related_to='branch', weekend_model=w, created_by=user)
            a.branch.set(brs)
        made = True
    return tr('{0} holidays added{1}.', len(added), tr(' and the weekend set') if made else '')


def act_confirm_eid(v, user):
    H = M('calendars', 'holiday')
    year = _zt_today().year
    ids = []
    for row in v.get('eid') or []:
        h = H.objects.filter(pk=row.get('id')).first()
        if h is None:
            continue
        s, e = _date(row.get('start')) or h.start_date, _date(row.get('end')) or h.end_date
        if e < s:
            raise GuideError(tr('{0}: the last day is before the first.', h.description))
        if (s, e) != (h.start_date, h.end_date):
            h.start_date, h.end_date = s, e
            h.save(update_fields=['start_date', 'end_date'])
        # v1.105.4: a confirmed date is no longer "(expected)" on the calendar, payslips and reminders
        from CountryPack.holidays import EXPECTED_SUFFIX, EXPECTED_NOTE
        upd = []
        plain = (h.description or '')[:-len(EXPECTED_SUFFIX)] if (h.description or '').endswith(EXPECTED_SUFFIX) else None
        if plain and not H.objects.filter(description=plain).exclude(pk=h.pk).exists():   # the name is unique
            h.description = plain
            upd.append('description')
        if hasattr(h, 'note') and (h.note or '') == EXPECTED_NOTE:
            h.note = ''
            upd.append('note')
        if upd:
            h.save(update_fields=upd)
        ids.append(h.pk)
    g = guide()
    eid = dict(g.eid or {})
    # v1.107.14 (QA): kept under each holiday's own year (the step now lists this year's and next year's coming Eids); the dates
    # confirmed before stay confirmed, and the reminders already sent are kept
    yrs = {}
    for h in H.objects.filter(pk__in=ids):
        yrs.setdefault(h.start_date.year, []).append(h.pk)
    for y, hs in yrs.items():
        old = dict(eid.get(str(y)) or {})
        old.update({'confirmed': sorted(set(old.get('confirmed', [])) | set(hs)), 'at': timezone.now().isoformat(), 'by': getattr(user, 'pk', None)})
        eid[str(y)] = old
    g.eid = eid
    g.save(update_fields=['eid', 'updated_at'])
    return tr('{0} Eid holidays confirmed for {1}.', len(ids), ', '.join(str(y) for y in sorted(yrs)) or year)


# ---------------------------------------------------------------------- 7 shifts
def s_shifts():
    if not feat('shifts'):   # v1.75.1 the shift planner is off: nothing to set up here
        return {'fills': ['Shift planner is off – everyone works the hours of step 6', 'Switch it on in HR settings › HR features when you work in shifts'],
                'not_used': True, 'info': [tr('The shift planner is switched off (HR settings › HR features › Shift planner). Everyone works the default hours set in step 6.')],
                'links': [link('HR features', 'settings/hr-features')], 'checks': []}
    S = M('calendars', 'Shift')
    rows = [[s.name, f"{s.start_time.strftime('%H:%M') if s.start_time else ''} – {s.end_time.strftime('%H:%M') if s.end_time else ''}",
             str(s.break_duration or '')] for s in S.objects.order_by('name', 'pk')[:30]]
    Sch = M('calendars', 'EmployeeShiftSchedule')
    sch = list(Sch.objects.order_by('-id')[:30])
    R = M('ShiftPlanner', 'RosterPeriod') if has('ShiftPlanner.RosterPeriod') else None
    return {
        'fills': ['Shift templates of the industry', 'Rotation applied to teams or a whole category', 'Skip when everyone works the default hours'],
        'tables': [{'title': tr('Shifts'), 'columns': [tr('Shift'), tr('Time'), tr('Break')], 'rows': rows, 'add': MS + 'shift-planner/patterns'},
                   {'title': tr('Rosters (shift schedules)'), 'columns': [tr('Schedule'), tr('Pattern'), tr('From'), tr('Applies to')],
                    'rows': [[x.schedule_name, str(x.shift_pattern or ''), iso(x.start_date),
                              ', '.join([c.ctgry_title for c in x.categories.all()] + [b.branch_name for b in x.branches.all()]) or tr('{0} employees', x.employee.count())] for x in sch]}],
        'links': [link('Shift master (rules)', 'shift-planner/shifts'), link('Shift patterns', 'shift-planner/patterns'),
                  link('Employee shifts', 'shift-planner/employee-shifts'), link('Shift rosters', 'shift-planner/rosters')],
        'matrix': True,
        'checks': [
            chk('rosters', not S.objects.exists() or sch or (R and R.objects.exists()), 'Shifts exist but no roster uses them – give each shift team or category a roster.', MS + 'shift-planner/employee-shifts', 'warn'),
        ],
    }


# ---------------------------------------------------------------------- 8 leave
def s_leave():
    LT = M('calendars', 'leave_type')
    P = M('LeavePolicy', 'LeavePolicy') if has('LeavePolicy.LeavePolicy') else None
    pols = list(P.objects.filter(active=True)) if P else []
    cats = categories()
    covered = set()
    default = any(p.is_default for p in pols)
    rows = []
    for p in pols:
        names = [c.ctgry_title for c in cats if c.pk in (p.category_ids or [])]
        covered.update(p.category_ids or [])
        annual = p.lines.filter(leave_type_id__in=LT.objects.filter(leave_category__in=__import__('LeavePolicy.categories', fromlist=['x']).keys_like('annual')).values('id')).first() if hasattr(p, 'lines') else None
        rows.append([p.name, ', '.join(names) or (tr('Every category') if p.is_default else '–'), f'{annual.days_per_year} {tr("days")}' if annual else '–'])
    missing = [c.ctgry_title for c in cats if c.pk not in covered] if not default else []
    # v1.107.2 (zeobooks test B6) a category with employees that no policy names silently gets the default policy: a new site
    # category ("Field and site staff") fell under the Office policy while the Labour policy named only "Field / Site Staff"
    by_default, dname = [], ''
    if default:
        from django.db.models import Count
        counts = dict(employees().filter(emp_ctgry_id__isnull=False).values_list('emp_ctgry_id').annotate(n=Count('pk')))
        dname = next((p.name for p in pols if p.is_default), '')
        by_default = [f'{c.ctgry_title} ({counts[c.pk]})' for c in cats if c.pk not in covered and counts.get(c.pk)]
    Bal = M('calendars', 'emp_leave_balance')
    return {
        # v1.106.13 (QA 13) DIFC and ADGM are UAE free zones – a Saudi, Indian or Qatari company was told about them
        'fills': ['Leave types per the Labour Law', 'Ready policies for 6 industries, DIFC and ADGM' if is_ae() else 'Ready policies for 6 industries',
                  'Encashment component in payroll'],
        'tables': [{'title': tr('Leave policies'), 'columns': [tr('Policy'), tr('Categories'), tr('Annual')], 'rows': rows, 'add': MS + 'leave-options/leave-policies'}],
        'fields': [field('types', 'Leave types', tr('{0} leave types', LT.objects.count()), readonly=True)],
        'actions': [{'key': 'load_leave', 'label': tr('Load the standard leave setup'), 'help': tr('Leave types and policies of the country; existing ones are kept.')}],
        'links': [link('Leave policies', 'leave-options/leave-policies'), link('Leave types', 'leave-options/leave-setup')],
        'matrix': True,
        'checks': [
            chk('types', LT.objects.exists(), 'Load the leave types.', MS + 'leave-options/leave-setup'),
            chk('policy', pols, 'Add a leave policy.', MS + 'leave-options/leave-policies'),
            chk('categories', not missing, tr('No leave policy for: {0}.', ', '.join(missing)), MS + 'leave-options/leave-policies'),
            chk('default_only', not by_default, tr('No policy names these categories, so their employees get the default policy {0}: {1} – add them to the right policy (e.g. Labour) or confirm.', dname if default else '', ', '.join(by_default)),
                MS + 'leave-options/leave-policies', 'warn'),
            chk('opening', Bal.objects.exists() or not employees().exists(), 'Choose how leave balances start (import or from the joining date) – step 11.', None, 'warn'),
        ] + _leave_one_home(),
    }


def _leave_one_home():
    """v1.87.0 (#201): employees no leave policy reaches, and old leave settings not yet moved to the policy lines"""
    try:
        from LeavePolicy import merge as MG
        np_ = MG.no_policy(5)
        mg = MG.status()
    except Exception:   # noqa: BLE001
        return []
    return [chk('employees_policy', not np_['count'],
                tr('{0} employee(s) have no leave policy (e.g. {1}) – give their category a policy or mark one policy as the default.', np_['count'], ', '.join(np_['names'])),
                MS + 'leave-options/leave-policies', 'warn'),
            chk('one_home', not mg['needed'], tr('{0} leave setting(s) are still kept in the old places – move them on Leave types.', mg['count']),
                MS + 'leave-options/leave-setup', 'warn')]


def act_load_leave(v, user):
    try:
        from LeavePolicy import setup as leave_setup
        res = leave_setup.load(user)
        n = len(res.get('created_leave_types', [])) + len(res.get('created_policies', []) if isinstance(res.get('created_policies'), list) else [])
        return tr('Standard leave setup loaded: {0} added; existing setup kept.', n)
    except Exception as e:
        log.exception('setup guide: leave setup')
        raise GuideError(tr('The standard leave setup could not be loaded: {0}', str(e)[:120]))


# ---------------------------------------------------------------------- 9 payroll
BANK_FILES = {'AE': 'UAE WPS (SIF)', 'SA': 'KSA Mudad / WPS', 'QA': 'Qatar WPS (SIF)', 'OM': 'Oman WPS', 'KW': 'Kuwait bank file', 'BH': 'Bahrain WPS', 'IN': 'NEFT / bank upload'}


def s_payroll():
    SC = M('PayrollManagement', 'SalaryComponent')
    SS = M('PayrollManagement', 'SalaryStructure')
    ps = company_paystructure()
    PS = M('PayrollManagement', 'PayStructure')
    cats = categories()
    has_company_ps = ps is not None and not ps.category.exists() and not ps.branch.exists()
    no_ps = [] if has_company_ps else [c.ctgry_title for c in cats if not PS.objects.filter(category=c).exists()]
    pk = pack().get('pack')
    s = pp_settings()
    stat = M('PayrollPlus', 'StatutoryScheme').objects.count() if has('PayrollPlus.StatutoryScheme') else 0
    c = company()
    E = employees()
    no_struct = E.exclude(pk__in=M('PayrollManagement', 'EmployeeSalaryStructure').objects.filter(is_active=True).values('employee_id')).count() if E.exists() else 0
    return {
        'fills': ['Components, formulas and statutory schemes of the country', tr('Bank file of the country: {0}', BANK_FILES.get(pk, 'bank upload')), 'Payslip layout'],
        'fields': [
            field('components', 'Salary components', ' · '.join(SC.objects.order_by('id').values_list('name', flat=True)[:6]) or tr('None yet'), readonly=True),
            field('structures', 'Salary templates', ' · '.join(SS.objects.order_by('id').values_list('name', flat=True)[:6]) or tr('None yet'), readonly=True),
            # v1.79.8 (#209): the cut-off day only for a custom cut-off; salary and WPS for the whole month; the pay date's month; the month in words
            field('cycle', 'Leave and overtime count', 'month' if not ps or ps.attendance_cycle_type == 'MONTH' else 'custom', 'select',
                  [('month', 'For the calendar month (1st – last day)'), ('custom', 'Up to a cut-off day')]),
            dict(field('cycle_end', 'Cut-off day', ps.cycle_end_day if ps and ps.cycle_end_day else 25, 'number',
                       help='Leave and overtime up to this day count in this month; after it, in next month\'s payslip.'), show_if={'key': 'cycle', 'value': 'custom'}),
            dict(field('salary_period', 'Salary and WPS', _sp(ps), 'select', [('month', 'The whole month (recommended)'), ('window', 'Only the cut-off period')],
                       help='The whole month: salary, joiners, leavers and the WPS file cover the 1st to the last day.'), show_if={'key': 'cycle', 'value': 'custom'}),
            field('payday', 'Pay date (day of the month)', ps.payday if ps and ps.payday else 28, 'number'),
            field('pay_next_month', 'Pay date in', 'next' if _pnm(ps) else 'same', 'select', [('same', 'The same month'), ('next', 'The next month')]),
            field('month_words', 'This month', _month_words(ps), readonly=True,
                  help='Each group with its own cut-off or pay date (office staff, labour …): Payroll › Setup › Payroll rules.'),
            field('bank_file', 'Bank file', BANK_FILES.get(pk, 'Bank upload'), readonly=True, purple=True),
            field('payslip_language', 'Payslip', s.payslip_language if s else 'reader', 'select', M('PayrollPlus', 'PayrollPlusSettings').PAYSLIP_LANG if s else []),
            # v1.107.5 (F-27): asked here – a joiner on the 10th of a 31-day month is paid 22/31 (share) or 22/30 (days employed)
            field('part_month', 'Joiners and leavers (part months)', getattr(s, 'part_month', 'share') if s else 'share', 'select',
                  [('share', 'Share of the calendar month (22 of 31 days)'), ('days', 'Days employed (22 of 30 days)')],
                  help='How a joiner or leaver is paid for a part month. Example: a joiner on 10 August works 22 days.'),
            field('statutory', 'Statutory schemes', tr('{0} schemes', stat), readonly=True),
            # v1.67.19: the payroll audit (fixed rules, no outside service) before a run is approved – off for a new company
            field('require_audit', 'Require the payroll audit before approval', _audit_required(), 'check',
                  help='The payroll auditor compares each payslip with last month, the contract and the attendance. When ticked, a run is '
                       'approved only after it was audited (Payroll › AI payroll auditor).'),
        ],
        'links': [link('Load defaults', 'salary-options/pay-structure?defaults=1'), link('Payroll rules', 'salary-options/pay-structure'), link('Salary components', 'salary-options/salary'),
                  link('Salary templates', 'salary-options/salary-structure'), link('Statutory schemes', 'salary-options/statutory-schemes'),
                  link('Payroll controls', 'salary-options/payroll-controls')],
        'matrix': True,
        'info_only': not payroll_on(),
        'checks': [] if not payroll_on() else [
            chk('components', SC.objects.exists(), 'Add the salary components (Basic, Housing, Transport …).', MS + 'salary-options/salary'),
            chk('paystructure', not no_ps, tr('No pay structure for: {0} – the default rules apply.', ', '.join(no_ps)), MS + 'salary-options/pay-structure', 'warn'),
            chk('employer', getattr(c, 'employer_unique_id', '') or pk not in ('AE', 'QA', 'OM', 'BH'), 'Enter the employer ID of the bank file (step 2).', None),
            chk('routing', pk != 'AE' or _routing_ok(c), 'Enter the bank routing code of the salary account (step 2) – the WPS file had 000000000.', None),   # v1.106.9 gap 12
            chk('salaries', no_struct == 0, tr('1 employee has no salary yet.') if no_struct == 1 else tr('{0} employees have no salary yet.', no_struct),
                MS + 'salary-options/employee-salary', 'warn'),   # v1.106.7 singular; the employees' salaries (it opened the salary templates)
            # v1.62.2 (item 41): the same contribution in a pension formula component and a statutory scheme
            chk('statutory_duplicate', not _v1622_dup(), tr('{0} takes the same contribution as the statutory scheme {1} – payroll deducts it once, '
                                                           'by the statutory scheme. Switch {0} off.', *(_v1622_dup() or ['', ''])[:2]),
                MS + 'salary-options/salary?switch_off=' + str((_v1622_dup() or ['', '', ''])[2]), 'warn'),   # v1.67.16 (item 14): Fix opens the switch-off
        ],
    }


def _v1622_dup():
    """v1.62.2 (item 41): [pension component name, statutory component name] of the first duplicate, or None."""
    try:
        from PayrollManagement.payroll_guards import duplicate_setup
        d = duplicate_setup()
        return [d[0][0].name, d[0][1].name, d[0][0].pk] if d else None
    except Exception:
        return None


def _audit_required():
    try:
        return bool(M('ZeoAI', 'AIAssistantSettings').get().require_audit)
    except Exception:   # noqa: BLE001
        return False


def _sp(ps):
    try:
        from PayrollPlus.payrules import options
        return options(ps)['salary_period'] if ps else 'month'
    except Exception:   # noqa: BLE001
        return 'window'


def _pnm(ps):
    try:
        from PayrollPlus.payrules import options
        return bool(ps and options(ps)['pay_next_month'])
    except Exception:   # noqa: BLE001
        return False


def _month_words(ps):
    """v1.79.8 (#209): 'November 2026: salary 01/11/2026 – 30/11/2026 · leave and overtime 26/10/2026 – 25/11/2026 · paid 28/11/2026'"""
    from zeo.tz import today
    d = today()
    if ps is None:
        return tr('{0}: salary and leave for the calendar month', tr(d.strftime('%B')) + d.strftime(' %Y'))
    try:
        from PayrollPlus.payrules import describe
        m = describe(ps, d.year, d.month)
    except Exception:   # noqa: BLE001
        return ''
    out = tr('{0}: salary {1} – {2} · leave and overtime {3} – {4}', tr(d.strftime('%B')) + d.strftime(' %Y'), m['salary_from'], m['salary_to'], m['inputs_from'], m['inputs_to'])
    return out + (' · ' + tr('paid {0}', m['pay_date']) if m.get('pay_date') else '')


def save_payroll(v, user):
    ps = company_paystructure(create=True)
    if v.get('cycle') == 'custom':
        if v.get('cycle_end') not in (None, ''):   # v1.79.8 (#209): the cut-off day itself (leave and overtime up to it)
            e = _int(v.get('cycle_end'), 1, 31, 'Cut-off day')
        else:   # an older form: "from day"
            e = (_int(v.get('cycle_start') or 26, 1, 31, 'Cut-off: from day') - 1) or 31
        ps.attendance_cycle_type, ps.cycle_end_day, ps.cycle_start_day = 'CUSTOM', e, (e % 31) + 1
    elif v.get('cycle') == 'month':
        ps.attendance_cycle_type = 'MONTH'
    if v.get('payday') not in (None, ''):
        ps.payday = _int(v['payday'], 1, 31, 'Pay date (day of the month)')
    ps.save()
    try:   # v1.79.8 (#209)
        from PayrollPlus.payrules import save_options
        save_options(ps.pk, salary_period=v.get('salary_period') if v.get('salary_period') in ('month', 'window') else None,
                     pay_next_month=None if v.get('pay_next_month') not in ('same', 'next') else v.get('pay_next_month') == 'next')
    except Exception:   # noqa: BLE001
        log.exception('payroll rule options')
    s = pp_settings()
    if s is not None and v.get('payslip_language') in ('reader', 'en', 'en_ar'):
        s.payslip_language = v['payslip_language']
        s.save(update_fields=['payslip_language', 'updated_at'])
    if s is not None and v.get('part_month') in ('share', 'days') and getattr(s, 'part_month', None) != v['part_month']:   # v1.107.5 (F-27)
        s.part_month = v['part_month']
        s.save(update_fields=['part_month', 'updated_at'])
    if v.get('part_month') in ('share', 'days'):   # v1.107.15 (QA 21) the final settlement pays a leaver's last month by the same answer
        try:
            from PayrollPlus.eos_settings import follow_part_month
            follow_part_month(v['part_month'], cur_user())
        except Exception:   # noqa: BLE001
            log.exception('setup guide: settlement part month')
    if 'require_audit' in v:   # v1.67.19
        try:
            a = M('ZeoAI', 'AIAssistantSettings').get()
            if a.require_audit != bool(v['require_audit']):
                a.require_audit = bool(v['require_audit'])
                a.save(update_fields=['require_audit', 'updated_at'])
        except Exception:   # noqa: BLE001
            log.exception('payroll audit setting')


# ---------------------------------------------------------------------- 10 approvals
APPROVAL_TYPES = [
    # v1.62.1 (tester 30-10 items 188-190): label, WORKFLOW model (None = levels only), LEVEL model, link of the setup screen.
    # Before, only a level table was read and for several types the wrong one (Loans read LoanCommonWorkflow, which the
    # Loans screen never writes; Leave / Late in read levels only, so a "Reporting manager" or "No approval" chain showed as
    # "No approval levels yet"), and Manpower requisitions linked to recruitment-options (= Job openings).
    ('Leave, encashment', 'calendars.LVApprovalWorkflow', 'calendars.LeaveApprovalLevels', 'leave-options/leave-approval-level'),
    ('Late in / early out', 'calendars.LatinEarlyApprovalWorkflow', 'calendars.LateinEarlyoutApprovalLevel', 'attendance-sidebar/latein-earlyout-approval-level'),
    ('Payroll run (payslips)', 'PayrollManagement.PayslipApprovalWorkflow', 'PayrollManagement.PayslipCommonWorkflow', 'salary-options/payroll-approval-level'),
    ('Loans', 'PayrollManagement.LoanApprovalWorkflow', 'PayrollManagement.LoanApprovalLevels', 'loan-sidebar/loan-approval-level'),
    ('Advance salary', 'PayrollManagement.AdvanceApprovalWorkflow', 'PayrollManagement.AdvanceCommonWorkflow', 'salary-options/advance-salary-approval-level'),
    ('Air tickets', 'PayrollManagement.AirticketApprovalWorkflow', 'PayrollManagement.AirticketWorkflow', 'air-ticket-options/airticket-approval-level'),
    ('General requests', 'EmpManagement.ApprovalWorkflow', 'EmpManagement.ApprovalLevel', 'general-sidebar/approval-level'),
    ('Document requests', 'EmpManagement.DocumentApprovalWorkflow', 'EmpManagement.DocumentApprovalLevel', 'general-sidebar/document-request-level'),
    ('Resignation, settlement', 'EmpManagement.ResignationApprovalWorkflow', 'EmpManagement.ResignationApprovalLevel', 'sub-sidebar/resignation-approval-level'),
    ('Asset requests', 'OrganisationManager.AssetApprovalWorkflow', 'OrganisationManager.AssetApprovalLevel', 'asset-options/asset-approval-level'),
    ('Manpower requisitions', None, 'RecruitmentManagement.RequisitionApprovalLevel', 'recruitment-options/approval-levels'),
]


def _approver(lv):
    v = getattr(lv, 'approver', None)
    if v is not None and hasattr(v, 'username'):
        try:   # by name ("Layla Farouk"), not the login (gdis_layla)
            from HRActions.names import user_obj_name
            return user_obj_name(v, with_code=False) or v.username
        except Exception:
            return v.get_full_name() or v.username
    v = getattr(lv, 'role', None)
    if v:
        return tr(str(v).replace('_', ' ').capitalize())
    return '–'


def _chain(wf, levels):
    """The approvers of one chain in words: [level 1, level 2, …]."""
    kind = getattr(wf, 'approval_type', None) if wf is not None else 'multi_approval'
    # v1.106.16 (QA 15): the standard request types carry a placeholder level ("Auto Level", nobody) – the step showed "Auto level" for a
    # chain set to the reporting manager
    levels = [x for x in levels if getattr(x, 'approver', None) is not None or str(getattr(x, 'role', '') or '').strip().lower() != 'auto level']
    if kind == 'no_approval':
        return [tr('No approval')]
    if kind == 'reporting_manager' and not levels:
        return [tr('Reporting manager')]
    return [_approver(x) for x in levels] or [tr('Reporting manager') if kind == 'reporting_manager' else tr('No levels yet')]


def approval_rows():
    """One row per request type: the first chain's approvers (levels 1-3), how many other chains there are (per type /
    branch) and whether anything is set up."""
    rows, missing = [], []
    try:   # v1.86.1 (BUG-001): the standard loan types and chains exist before the guide reads them (they were made only when the
        # Loan types list was first opened, so the guide said "No types yet" and changed after a visit to that screen)
        from PayrollManagement.views import ensure_loan_setup
        ensure_loan_setup(cur_user())
    except Exception:   # noqa: BLE001
        pass
    try:   # v1.106.13 (QA 14 ESS): the same for general, document and asset request types – the step said "No types yet", the
        # chain chosen for them had nothing to apply to, and the types made later (first visit of My requests) approved by nobody
        from SelfService.request_defaults import ensure_general_types, ensure_document_types, ensure_asset_types
        for _mk in (ensure_general_types, ensure_document_types, ensure_asset_types):
            _mk(cur_user())
    except Exception:   # noqa: BLE001
        log.exception('setup guide: standard request types')
    for label, wf_model, lv_model, path in APPROVAL_TYPES:
        if not has(lv_model) or (wf_model and not has(wf_model)):
            continue
        L = M(*lv_model.split('.'))
        order = 'level' if any(f.name == 'level' for f in L._meta.concrete_fields) else 'id'
        if wf_model:
            W = M(*wf_model.split('.'))
            fk = next((f.name for f in L._meta.concrete_fields if f.is_relation and f.related_model is W), None)
            wfs = list(W.objects.order_by('id')[:200])
            chains = []
            for w in wfs:
                lv = list(L.objects.filter(**{fk: w}).select_related('approver').order_by(order)[:5]) if fk else []
                c = _chain(w, lv)
                if c not in chains:
                    chains.append(c)
        else:
            lv = list(L.objects.select_related('approver').order_by(order)[:5])
            chains = [_chain(None, lv)] if lv else []
        types_none = False
        if not chains and wf_model:   # v1.67.19: a chain per type (loan, request, document, asset type) – no types yet: nothing to approve
            W_ = M(*wf_model.split('.'))
            tfk = next((f for f in W_._meta.concrete_fields if f.is_relation and f.name in ('request_type', 'loan_type', 'asset_type')), None)
            if tfk is not None and not tfk.related_model.objects.exists():
                types_none = True
        from .approval_defaults import no_approval_mode as _nam   # v1.88.0 (#203): nothing set up = approved as made
        first = chains[0] if chains else [tr('No types yet') if types_none else (tr('No approval') if _nam() else tr('Not set up'))]
        cells = (first + [''] * 3)[:3]
        if len(first) > 3:
            cells[2] = cells[2] + ' …'
        note = '' if len(chains) < 2 else tr('+ 1 other chain (per type or branch)') if len(chains) == 2 else \
            tr('+ {0} other chains (per type or branch)', len(chains) - 1)
        if types_none and not _nam():
            note = tr('Add a type first; "Set up the standard chains" then gives it the reporting manager.')
        rows.append({'cells': [tr(label)] + cells, 'link': MS + path, 'set': bool(chains) or types_none, 'note': note})
        if not chains and not types_none and not _nam():
            missing.append(tr(label))
    return rows, missing


def payslip_branch_gap():
    """1.107.6 (F-31): branches whose payslips are approved by nobody while another branch has payslip approval levels –
    e.g. a branch added after the levels were set up. Their payslips were approved as made ("Auto Approval")."""
    try:
        W = M('PayrollManagement', 'PayslipApprovalWorkflow')
        B = M('OrganisationManager', 'brnch_mstr')
        if not W.objects.exclude(approval_type='no_approval').exists():
            return []
        covered = set(W.objects.exclude(approval_type='no_approval').values_list('branch__id', flat=True))
        return [b.branch_name for b in B.objects.order_by('id') if b.pk not in covered]
    except Exception:   # noqa: BLE001
        return []


def s_approvals():
    rows, missing = approval_rows()
    s = pp_settings()
    try:
        from .approval_defaults import missing as _missing, no_approval_mode as _nam
        mode = _nam()
        refused = [] if mode else [(tr(k), v) for k, v in _missing()]   # v1.88.0 (#203): with no approval by default nothing is refused
    except Exception:
        refused, mode = [], False
    _gap = payslip_branch_gap()
    try:   # v1.56.1 the standard chains route requests to the reporting manager
        no_mgr = no_manager_count()   # v1.107.10: the same count as step 11
    except Exception:
        no_mgr = 0
    hier = feat('approvals')
    if not hier:   # v1.75.1 no approval set-up: requests are approved as they are made
        return {
            'fills': ['No approval set-up: requests are approved as they are made', 'Switch on the approval hierarchy when managers should approve',
                      'Payroll controls below still apply'],
            'not_used': True,
            'info': [tr('The approval hierarchy is off (HR settings › HR features). Leave, requests, late in / early out, resignations, loans, advances and air '
                        'tickets are approved as they are made. Switch it on to have the reporting manager approve, then add levels as needed.')],
            'approvals': rows,
            'fields': [
                field('segregation', 'Payroll: the preparer cannot approve', bool(s.segregation) if s else True, 'check'),
                field('settlement_due_days', 'Final settlement due (days)', s.settlement_due_days if s else 14, 'number'),
                field('wps_late_days', 'WPS deadline: warn if salary is paid after day … of the next month', s.wps_late_days if s else 15, 'number'),
            ],
            'actions': ([{'key': 'make_no_approval', 'label': tr('Make these No approval'),
                          'help': tr('{0} – they get "No approval" (approved as made); chains set up stay.', '; '.join(f'{k} ({", ".join(v)})' for k, v in refused))}]
                        if refused else []) + [{'key': 'standard_chains', 'label': tr('Switch on the approval hierarchy'),
                         'help': tr('Then choose who approves each request type (nothing changes by itself).') if mode else
                         tr('The reporting manager approves every request type from now on; add levels in the approval screens.')}],
            'links': [link('HR features', 'settings/hr-features'), link('Payroll controls', 'salary-options/payroll-controls')],
            'checks': [
                chk('no_chain', not refused, tr('Some request types have no set-up yet: {0} – use "Make these No approval" or open HR settings › HR features.',
                                                '; '.join(f'{k} ({", ".join(v)})' for k, v in refused)), None),
                chk('segregation', not payroll_on() or (s and s.segregation), 'Payroll approver is not the preparer: switch on the control.', MS + 'salary-options/payroll-controls', 'warn'),
                # v1.107.2 (QA suggestion): said only in the step's text – now also a warning that Go live lists and must be accepted
                chk('auto_approved', False, tr('No one approves requests: leave, loans, advances, air tickets and other requests are approved as they '
                                                      'are made, also for employees with a reporting manager. Switch on the approval hierarchy if managers should approve.'),
                    MS + 'settings/hr-features', 'warn'),
            ],
        }
    return {
        'fills': ['Suggested chains by company size', 'Delegation while an approver is on leave', 'Escalation days per request'],
        'approvals': rows,
        # v1.88.0 (#203): the chain of each request type is chosen here (nothing changes until it is chosen and applied)
        'fields': [
            field('segregation', 'Payroll: the preparer cannot approve', bool(s.segregation) if s else True, 'check'),
            field('settlement_due_days', 'Final settlement due (days)', s.settlement_due_days if s else 14, 'number'),
            field('wps_late_days', 'WPS deadline: warn if salary is paid after day … of the next month', s.wps_late_days if s else 15, 'number'),
        ] + _chain_fields(),
        'actions': ([{'key': 'make_no_approval', 'label': tr('Make these No approval'),
                      'help': tr('{0} – they get "No approval" (approved as made) and every new type or branch gets "No approval" too; chains set up stay.',
                                 '; '.join(f'{k} ({", ".join(v)})' for k, v in refused))}] if refused else []) + [
                    {'key': 'preview_chains', 'label': tr('Show what changes'),
                     'help': tr('Choose No approval or Reporting manager for a request type above, then see what changes – nothing is saved.')},
                    {'key': 'standard_chains', 'label': tr('Apply the chosen chains'),
                     'help': tr('Only the request types with a choice change; "Keep as it is" leaves the chains. Approval levels: open the screen of the type.')},
                    # v1.107.2: a new company starts with the reporting manager approving leave, loans, advances and air tickets – a
                    # small company (owner and a few staff) turns every approval off with one click
                    {'key': 'all_no_approval', 'label': tr('No Approval for Every Request'),
                     'help': tr('For a small company: every request is approved as it is made. You can choose approvers again later.')}],
        'links': [link('Payroll controls', 'salary-options/payroll-controls'), link('Out of office (delegation)', 'settings/out-of-office')],
        'checks': [
            chk('no_chain', not refused, tr('Requests are refused or sent to the reporting manager because these have no chain: {0} – use "Make these No approval".',
                                            '; '.join(f'{k} ({", ".join(v)})' for k, v in refused)), None),
            chk('chains', not missing, tr('No approval chain set up yet: {0}.', ', '.join(missing)), None, 'warn'),
            chk('payslip_branches', not _gap, tr('Payslips of {0} are approved by nobody – the payroll approval levels cover other branches only. Add the branch in Payroll › Approval Levels.', ', '.join(_gap)), MS + 'salary-options/payroll-approval-level', 'warn'),
            # v1.107.2: a request of an employee without a reporting manager goes to branch HR → company HR → administrator (not refused)
            chk('no_manager', not no_mgr, (tr('1 employee has no reporting manager – HR approves the requests until one is set.') if no_mgr == 1 else tr('{0} employees have no reporting manager – HR approves their requests until one is set.', no_mgr)),
                MS + 'sub-sidebar/employee-master', 'warn'),
            chk('segregation', not payroll_on() or (s and s.segregation), 'Payroll approver is not the preparer: switch on the control.', MS + 'salary-options/payroll-controls', 'warn'),
            # v1.107.10 (manual QA on 1.107.9): the control was ticked, yet the preparer approved his own run – it applies only when a second
            # user has payroll rights, which nothing said; the administrator thought the runs were checked by someone else
            chk('sod_one_user', not payroll_on() or not (s and s.segregation) or _payroll_users_n() > 1,
                tr('"The preparer cannot approve" is on but only one user has payroll rights, so it does not apply yet – give a second user '
                   'payroll approval rights (Settings › Users).'), MS + 'settings/user-master', 'warn'),
        ],
    }


def act_standard_chains(v, user):
    from .approval_defaults import ensure
    if not feat('approvals'):   # v1.75.1 the button of a company without approval set-up switches the hierarchy on
        from ZeoApps.hrfeatures import save as _fsave
        _fsave({'approvals': True}, user)
        from .approval_defaults import no_approval_mode as _nam
        if _nam():   # v1.88.0 (#203): nothing changes by itself – the user chooses the chain of each request type
            return tr('The approval hierarchy is on. Every request type is still "No approval": choose who approves each one below and apply it.')
        added = ensure(user=user)
        return tr('The approval hierarchy is on: the reporting manager approves every request type.') + (' ' + '; '.join(added) if added else '')
    # v1.88.0 (#203): only the request types the user chose change (before: the reporting manager for every type without a chain)
    from .approval_defaults import apply_choices
    ch = _chosen(v)
    if not ch:
        return tr('Choose No approval or Reporting manager for a request type first – nothing was changed.')
    done = apply_choices(ch, user)
    return tr('Chains changed: {0}.', '; '.join(done)) if done else tr('Nothing to change.')


def _chain_fields():
    """v1.88.0 (#203) one choice per request type (default: keep as it is) with what it is now"""
    from .approval_defaults import KIND_LABEL, all_choices, current
    out = []
    for i, (label, wf, _) in enumerate(all_choices()):   # v1.107.10 (B1079-06) expense reports too
        if not has(wf):
            continue
        cur = current(label)
        from .approval_defaults import no_approval_mode as _nam
        now = ', '.join(f'{tr(KIND_LABEL.get(k, k))} ({n})' for k, n in sorted(cur.items())) or (tr('No chain – approved as made') if _nam() else tr('No chain'))
        out.append(field(f'chain_{i}', tr(label), 'keep', 'select', [('keep', 'Keep as it is'), ('no_approval', 'No approval'),
                                                                     ('reporting_manager', 'Reporting manager')], help=tr('Now: {0}', now)))
    return out


def _chosen(v):
    from .approval_defaults import all_choices
    out = {}
    for i, (label, _, _) in enumerate(all_choices()):
        k = (v or {}).get(f'chain_{i}')
        if k in ('no_approval', 'reporting_manager'):
            out[label] = k
    return out


def act_preview_chains(v, user):
    from .approval_defaults import plan_choices
    rows = plan_choices(_chosen(v))
    if not rows:
        return tr('Nothing would change – choose No approval or Reporting manager for a request type.')
    return tr('Would change (not saved yet): {0}.', '; '.join(f'{tr(l)}: {a} → {b}' for l, a, b in rows))


def act_make_no_approval(v, user):
    from .approval_defaults import make_no_approval
    before, added = make_no_approval(user)
    return tr('"No approval" for: {0}. New types and branches get "No approval" from now on.', '; '.join(f'{tr(k)} ({", ".join(x)})' for k, x in before) or tr('nothing missing'))


def act_all_no_approval(v, user):
    """v1.107.2: every request type "No approval" (a small company) – types and branches made later too"""
    from .approval_defaults import all_choices, apply_choices, set_no_approval_mode
    set_no_approval_mode(user)
    apply_choices({l: 'no_approval' for l, _w, _e in all_choices()}, user)
    return tr('Every request is approved as it is made. Choose approvers here again when your company needs them.')


def save_approvals(v, user):
    ch = _chosen(v)   # v1.88.0 (#203): a chain chosen per request type and saved with the step is applied too
    if ch:
        from .approval_defaults import apply_choices
        apply_choices(ch, user)
    s = pp_settings()
    if s is None:
        return
    if 'segregation' in v:
        s.segregation = str(v['segregation']).lower() in ('1', 'true', 'yes', 'on')
    for k, label in (('settlement_due_days', 'Final settlement due (days)'), ('wps_late_days', 'Salary paid by (day of the next month)')):
        if v.get(k) not in (None, ''):
            setattr(s, k, _int(v[k], 0, 60, label))
    s.save()


# ---------------------------------------------------------------------- 11 employees
def s_employees():
    E = employees()
    n = E.count()
    no_cat = E.filter(emp_ctgry_id__isnull=True).count() if n else 0
    # v1.105.4: one employee without a manager is the head of the company – only the others are a gap
    no_mgr = no_manager_count() if n else 0   # v1.107.10: shared with step 10
    iban = 0
    try:
        BD = M('EmpManagement', 'EmployeeBankDetail')
        if n:
            if pack().get('pack') == 'IN':   # v1.107.2 (QA 13) India pays to an account number and IFSC – there is no IBAN
                have = BD.objects.filter(is_active=True).exclude(account_number='').values('employee_id')
            else:
                have = BD.objects.filter(is_active=True).exclude(iban_number__isnull=True).exclude(iban_number='').values('employee_id')
            iban = E.exclude(pk__in=have).count()
    except Exception:
        log.exception('setup guide: iban')
    # v1.106.13 (H6) the WPS file leaves out an employee paid by bank without the 14-digit MOHRE person ID – said only when the file was made
    no_pid = 0
    bad_pid = []
    try:
        if n and payroll_on() and is_ae():
            import re as _re
            paid_by_bank = E.filter(bank_details__is_active=True).distinct()
            _pids = list(paid_by_bank.values_list('emp_code', 'person_id'))
            no_pid = sum(1 for _c, x in _pids if not str(x or '').strip())   # v1.106.16 (K1) per employee: .distinct() on the ID alone counted all the empty IDs as one
            # v1.107.15 (QA 21) an ID that is there but not 14 digits (e.g. "1000234567890N") is put in the WPS file as typed – it was
            # counted as "no MOHRE person ID … the WPS file leaves them out", which was not so; it is now its own warning with the codes
            bad_pid = [c for c, x in _pids if str(x or '').strip() and not _re.fullmatch(r'\d{14}', str(x).strip())]
    except Exception:
        log.exception('setup guide: person id')
    s = pp_settings()
    G = M('PayrollPlus', 'GoLiveEmployee') if has('PayrollPlus.GoLiveEmployee') else None
    Bal = M('calendars', 'emp_leave_balance')
    try:
        _opening = M('LeavePolicy', 'LeaveLedger').objects.filter(kind='opening')
    except Exception:   # noqa: BLE001
        _opening = Bal.objects.exclude(balance=0)
    loans = M('PayrollManagement', 'LoanApplication').objects.filter(status__in=['approved', 'Approved', 'disbursed']).count()
    golive = s.paid_up_to if s else None
    # v1.107.2 (QA, agreed 06 Dec 2026): how leave balances start is a choice made once, before Go live – imported balances or ZEO
    # calculating from each joining date. A mix (some employees imported, the others calculated) gave back-dated credits to some only.
    from LeavePolicy.leave_rules import leave_start_mode
    lmode = leave_start_mode()
    no_open = []
    if lmode == 'import' and n:
        have = set(_opening.values_list('employee_id', flat=True))
        no_open = [f'{a} {b or ""}'.strip() for pk, a, b in E.values_list('pk', 'emp_first_name', 'emp_last_name') if pk not in have]
    big = []   # v1.107.10 (QA): joining-date balances above BIG_DAYS of annual leave (leave taken before ZEO is not known)
    if lmode in ('joining', 'import') and n:   # v1.107.14 (QA): imported balances too – a 90 typed for 9 was not named
        try:
            big = [f'{a} {b or ""} ({float(d):g})'.strip() for a, b, d in Bal.objects.filter(
                employee__in=E, leave_type__name__iregex=r'^annual', balance__gt=BIG_DAYS).order_by('-balance')
                .values_list('employee__emp_first_name', 'employee__emp_last_name', 'balance')]
        except Exception:   # noqa: BLE001
            big = []
    # v1.107.15 (QA 1 again on 1.107.14, B10714-01): "Calculate from the joining date" goes back at most FIRST_CATCH_UP months (5 years)
    # – an employee who joined 01/03/2019 was credited from 12/2021 only (42.5 days), with no word here: the help said "from the joining
    # date". The employees who joined before the limit are named, until the leave earned before it is in their balance.
    old, floor = [], None
    if lmode == 'joining' and n:
        try:
            from LeavePolicy.leave_rules import FIRST_CATCH_UP, add_months
            from zeo.tz import today as _zt_today
            floor = add_months(_zt_today().replace(day=1), -FIRST_CATCH_UP)
            done_ = set(M('LeavePolicy', 'LeaveLedger').objects.filter(kind__in=('opening', 'adjustment'))
                        .values_list('employee_id', flat=True))
            old = [f'{a} {b or ""} ({j:%d/%m/%Y})'.strip() for pk, a, b, j in E.filter(emp_joined_date__lt=floor).order_by('emp_joined_date')
                   .values_list('pk', 'emp_first_name', 'emp_last_name', 'emp_joined_date') if pk not in done_]
        except Exception:   # noqa: BLE001
            log.exception('setup guide: leave before the catch-up limit')
            old = []
    return {
        'fills': ['Employee codes from the numbering rule', 'Documents with expiry dates', 'Manager from the reporting line'],
        'counts': {'employees': n, 'no_category': no_cat, 'no_manager': no_mgr, 'no_iban': iban, 'no_person_id': no_pid},
        'fields': [
            field('paid_up_to', 'Salary paid up to', iso(golive), 'date', purple=True,
                  help='Months up to this date were paid outside ZEO: payroll runs for them leave everybody out. Empty = no salary paid before ZEO.'),
            # v1.67.19: balance rows are made for every employee (0 days) – an IMPORT is an opening entry in the leave ledger
            field('leave_start', 'How leave balances start', lmode or '', 'select',
                  [('', '– Choose –'), ('import', 'Import opening balances'), ('joining', 'Calculate from the joining date')], purple=True,
                  help='Import: the balances of the old system are imported (Leave balance › Adjust balances › Import); ZEO adds nothing before Go live and an '
                       'employee left out of the import starts at 0. Joining date: ZEO calculates every employee\'s leave from the joining '
                       'date, at most the last 5 years, as if no leave was taken before ZEO (right for new staff; for staff who took leave, import the balances or '
                       'correct them in Leave balances) – check the result before Go live; do not import balances too.'),
            field('balances', 'Opening leave balances', tr('Imported – {0} employees', _opening.values('employee_id').distinct().count()) if _opening.exists() else tr('Not imported'), readonly=True),
            field('golive_rows', 'Employee exceptions (paid up to, unpaid days, gratuity start)', tr('{0} employees', G.objects.count()) if G else '0', readonly=True, purple=True),
            field('loans', 'Open loans and advances', tr('Imported – {0} loans', loans) if loans else tr('None'), readonly=True),
        ],
        'links': [link('Employees (import)', 'sub-sidebar/employee-master'), link('Leave balances (import)', 'leave-options/leave-balance-list'),
                  link('Loans', 'salary-options/loans')],
        'template': 'golive',
        'me': _me_state(),   # v1.80.4 (#213) the administrator's own employee record
        'checks': [
            chk('me', me_linked(), 'Link your user to your employee record – create it or pick your row (step 11).', None,
                'warn' if getattr(cur_user(), 'is_superuser', False) else 'block'),   # v1.107.3 (F-04)
            chk('employees', n, 'Import the employees.', MS + 'sub-sidebar/employee-master'),
            chk('category', no_cat == 0, (tr('1 employee has no category.') if no_cat == 1 else tr('{0} employees have no category.', no_cat)), MS + 'sub-sidebar/employee-master'),
            chk('manager', no_mgr == 0, (tr('1 employee has no reporting manager.') if no_mgr == 1 else tr('{0} employees have no reporting manager.', no_mgr)), MS + 'sub-sidebar/employee-master', 'warn'),
            chk('iban', not payroll_on() or iban == 0, (tr('1 employee without IBAN.') if iban == 1 else tr('{0} employees without IBAN.', iban)) if pack().get('pack') != 'IN'
                else (tr('1 employee without a bank account.') if iban == 1 else tr('{0} employees without a bank account.', iban)),
                MS + 'sub-sidebar/employee-master', 'warn'),   # v1.106.7 singular
            chk('person_id', no_pid == 0, tr('1 employee paid through WPS has no MOHRE person ID (14 digits) – the WPS file leaves them out.') if no_pid == 1
                else tr('{0} employees paid through WPS have no MOHRE person ID (14 digits) – the WPS file leaves them out.', no_pid),
                MS + 'sub-sidebar/employee-master', 'warn'),   # v1.106.13 (H6)
            chk('person_id_format', not bad_pid, (tr('The MOHRE person ID of {0} is not 14 digits – check it on the labour card; the bank may refuse the WPS file.', ', '.join(bad_pid[:10]))
                if len(bad_pid) == 1 else tr('The MOHRE person IDs of {0} employees are not 14 digits ({1}) – check them on the labour card; the bank may refuse the WPS file.',
                                            len(bad_pid), ', '.join(bad_pid[:10]) + (' …' if len(bad_pid) > 10 else ''))),
                MS + 'sub-sidebar/employee-master', 'warn'),   # v1.107.15 (QA 21)
            chk('paid_up_to', not payroll_on() or (s and s.paid_up_to) or 'paid_none' in (guide().policies or {}),
                'Set "Salary paid up to" – or save it empty when no salary was paid before ZEO.', None, 'warn'),
            # v1.107.2: the choice is required (Go live cannot close without it)
            chk('leave_start', lmode or not n, 'Choose how leave balances start: import the opening balances, or calculate them from the joining date.'),
            chk('leave_no_opening', not no_open, (tr('{0} employees have no imported opening balance and start at 0: {1}.', len(no_open), ', '.join(no_open[:15]) + (' …' if len(no_open) > 15 else ''))
                                                  if no_open else ''), MS + 'leave-options/leave-balance-list', 'warn'),
            # v1.107.10 (QA): "joining date" assumes no leave was taken before ZEO – a supervisor with 6 years of service had 150 days of annual
            # leave, and his final settlement paid them (AED 28,096). The big balances are named so HR checks them before Go live.
            chk('leave_big', not big, (((tr('1 employee has more than {0} days of annual leave calculated from the joining date (leave taken before ZEO '
                                             'is not known) – check them in Leave balances: {1}.', BIG_DAYS, big[0]) if len(big) == 1   # v1.107.14 "1 employees have"
                                          else tr('{0} employees have more than {1} days of annual leave calculated from the joining date (leave taken before ZEO '
                                                  'is not known) – check them in Leave balances: {2}.', len(big), BIG_DAYS, ', '.join(big[:10]) + (' …' if len(big) > 10 else '')))
                                         if lmode == 'joining' else
                                         tr('{0} employees have more than {1} days of annual leave after the import – check the opening balances: {2}.',
                                            len(big), BIG_DAYS, ', '.join(big[:10]) + (' …' if len(big) > 10 else '')))
                                        if big else ''), MS + 'leave-options/leave-balance-list', 'warn'),
            chk('leave_old', not old, ((tr('1 employee joined before {0} – leave is calculated from {0} only (the last 5 years); add the leave earned '
                                          'before it in Leave balances: {1}.', f'{floor:%m/%Y}', old[0]) if len(old) == 1
                                       else tr('{0} employees joined before {1} – leave is calculated from {1} only (the last 5 years); add the leave '
                                               'earned before it in Leave balances: {2}.', len(old), f'{floor:%m/%Y}', ', '.join(old[:10]) + (' …' if len(old) > 10 else '')))
                                      if old else ''), MS + 'leave-options/leave-balance-list', 'warn'),
            chk('leave_mixed', not (lmode == 'joining' and _opening.exists()), tr('Leave balances are calculated from the joining date, but opening balances were '
                                                                                   'imported too – the imported days come on top. Remove the import or choose "Import opening balances".'),
                MS + 'leave-options/leave-balance-list', 'warn'),
        ],
    }


def save_employees(v, user):
    if v.get('leave_start') in ('import', 'joining'):   # v1.107.2
        from LeavePolicy.leave_rules import set_leave_start_mode
        set_leave_start_mode(v['leave_start'], user)
        # v1.107.10 "Calculate from the joining date" credits the earned leave at once (set_leave_start_mode runs the catch-up)
    s = pp_settings()
    if s is None:
        return
    if 'paid_up_to' in v:
        s.paid_up_to = _date(v.get('paid_up_to'))
        s.save(update_fields=['paid_up_to', 'updated_at'])
        g = guide()
        pol = dict(g.policies or {})
        pol['paid_none'] = s.paid_up_to is None
        g.policies = pol
        g.save(update_fields=['policies', 'updated_at'])
        try:
            from PayrollPlus.golive import forget
            forget()
        except ImportError:
            pass


# ---------------------------------------------------------------------- 12 users
def s_users():
    from django.contrib.auth import get_user_model
    U = get_user_model()
    c = company()
    users = U.objects.filter(tenants=c, is_active=True).distinct() if c else U.objects.none()
    try:   # v1.107.14 (B10713-04): and the self-service logins given HR / payroll rights later (Sara, HR manager, was not listed)
        from tenant_users.permissions.models import UserTenantPermissions as _UTP
        staff = users.filter(Q(is_ess=False) | Q(pk__in=_UTP.objects.filter(groups__isnull=False).values('profile_id'))).distinct()
    except Exception:   # noqa: BLE001
        staff = users.filter(is_ess=False)
    E = employees()
    linked = E.exclude(users__isnull=True).count()
    I = M('ZeoAdmin', 'SignInInvite')
    pending = I.objects.filter(used_at__isnull=True, expires_at__gt=timezone.now()).count()
    rows = []
    for u in staff.order_by('username', 'pk')[:30]:
        groups = ''
        try:   # v1.107.14 (B10713-04): the company's groups are on the user's company permissions (u.groups was always empty)
            from tenant_users.permissions.models import UserTenantPermissions as _UTP
            _p = _UTP.objects.filter(profile=u).first()
            groups = ', '.join(_p.groups.values_list('name', flat=True)[:3]) if _p else ''
        except Exception:   # noqa: BLE001
            groups = ', '.join(u.groups.values_list('name', flat=True)[:3]) if hasattr(u, 'groups') else ''
        _e = E.filter(users=u).first()
        _name = ' '.join(x for x in (getattr(_e, 'emp_first_name', ''), getattr(_e, 'emp_last_name', '')) if x) if _e else ''
        rows.append([_name or u.get_full_name() or u.username, groups or ('Administrator' if u.is_superuser else '–'), u.email or ''])
    no_login = E.filter(users__isnull=True).count()
    # v1.107.10 (B1079-10); v1.107.14 (B10713-04): every login of the company – an employee given a self-service login first and HR
    # or payroll rights later stays "self-service" and was never named (the check looks at the rights itself)
    one_branch = _own_branch_only(users)
    no_mail = E.filter(users__isnull=True).filter(Q(emp_personal_email__isnull=True) | Q(emp_personal_email=''), Q(emp_company_email__isnull=True) | Q(emp_company_email='')).count()
    return {
        'fills': ['Role groups of every active app', 'Manager rights from the reporting line', 'Mobile app QR code for employees'],
        'tables': [{'title': tr('Users'), 'columns': [tr('Person'), tr('Role'), tr('E-mail')], 'rows': rows, 'add': MS + 'settings/user-master'}],
        'counts': {'employees_with_login': linked, 'without_login': no_login, 'without_email': no_mail, 'invites_pending': pending},
        'actions': [{'key': 'invite', 'label': tr('Send sign-in links to employees without a login'),
                     'help': tr('Each employee gets an e-mail link to choose their own password (valid 7 days) – no default password.')}],
        'links': [link('Users', 'settings/user-master'), link('Permission groups', 'settings/user-grouping-master'), link('Sign-in security', 'settings/sign-in-security')],
        'checks': [
            chk('admin', staff.exists(), 'Add the HR and payroll users.', MS + 'settings/user-master'),
            chk('ess', no_login == 0 or pending, tr('{0} employees have no login yet – send the sign-in links.', no_login), None, 'warn'),
            # v1.107.15 (manual test) "1 employees have no e-mail" – the singular as on the IBAN line above
            chk('email', no_mail == 0, tr('1 employee has no e-mail – add one to send a link.') if no_mail == 1 else
                tr('{0} employees have no e-mail – add one to send them a link.', no_mail), MS + 'sub-sidebar/employee-master', 'warn'),
            chk('branches', not one_branch, tr('{0} see(s) only their own branch (their login is linked to an employee and has no branch '
                                               'access) – give them the branches they look after in Users & Rights › Branch Permissions, '
                                               'or payroll runs and requests of the other branches stay hidden from them.', ', '.join(one_branch)),
                MS + 'settings/branch-permissions', 'warn'),
        ],
    }


def _own_branch_only(staff):
    """v1.107.10 (QA 1 by hand, B1079-10): HR / payroll users (rights, not administrators) whose login is linked to an employee and has
    no branch access row see only the employee's branch – an HR manager of a company with a Dubai branch saw no payroll run.
    [names] when the company has more than one branch."""
    try:
        B = M('OrganisationManager', 'brnch_mstr')
        if B.objects.count() < 2:
            return []
        UBA = M('OrganisationManager', 'UserBranchAccess')
        from ZeoApps.adminbranches import every_branch
        from tenant_users.permissions.models import UserTenantPermissions as UTP
        out = []
        for u in staff.filter(is_superuser=False)[:200]:
            emp = employees().filter(users=u).first()
            if emp is None or UBA.objects.filter(user=u).exists() or every_branch(u):
                continue
            utp = UTP.objects.filter(profile=u).first()
            if utp is None or utp.is_superuser or not utp.groups.filter(permissions__isnull=False).exists():
                continue
            name = ' '.join(x for x in (emp.emp_first_name, emp.emp_last_name) if x) or u.get_full_name() or u.username
            out.append(name)
        return out
    except Exception:   # noqa: BLE001
        log.exception('setup guide: own-branch users')
        return []


def act_invite(v, user, base_url=''):
    from . import invites
    n, skipped = invites.invite_employees(user, base_url)
    # v1.107.15 (manual test) "1 employees without e-mail skipped" – singular and plural, and no "0 … skipped"
    sent = tr('1 sign-in link sent') if n == 1 else tr('{0} sign-in links sent', n)
    if not skipped:
        return sent + '.'
    return sent + '; ' + (tr('1 employee without e-mail skipped.') if skipped == 1 else tr('{0} employees without e-mail skipped.', skipped))


# ---------------------------------------------------------------------- 13 modules
MODULES = [
    ('expenses', 'Expenses', 'Categories, limits, mileage', 'expense-options', 'ExpenseManagement.ExpenseCategory'),
    ('loans', 'Loans and advances', 'Loan types, maximum, months', 'loan-sidebar/loan-type', 'PayrollManagement.LoanType'),
    ('air_ticket', 'Air ticket', 'Entitlement, class, frequency', 'air-ticket-options/air-ticket-policy', 'PayrollManagement.AirTicketPolicy'),
    ('assets', 'HR assets', 'Asset types and allocation', 'asset-options/asset-type', 'OrganisationManager.AssetType'),
    ('recruitment', 'Recruitment', 'Stages and offer letter', 'recruitment-options', 'RecruitmentManagement.JobOpening'),
    ('performance', 'Performance', 'Annual review cycle', 'performance-options', 'PerformanceManagement.AppraisalCycle'),
    ('training', 'Training', 'Course catalogue', 'learning-options', 'LearningManagement.Course'),
    ('benefits', 'Benefits and engagement', 'Insurance, surveys', 'zeo-people/home', 'ZeoPeople.BenefitPlan'),
    ('projects', 'Projects and timesheets', 'Projects, cost codes', 'project-options/project-stages', 'ProjectManagement.Project'),
]


def s_modules():
    on = set((guide().policies or {}).get('modules', []))
    rows = []
    for key, title, hint, path, model in MODULES:
        n = M(*model.split('.')).objects.count() if has(model) else 0
        rows.append({'key': key, 'title': tr(title), 'hint': tr(hint), 'link': MS + path, 'on': key in on, 'records': n})
    return {
        'fills': ['A quick setup for each module switched on', 'Standard expense categories and loan rules', 'Modules can be switched on later'],
        'modules': rows,
        'checks': [chk(f'mod_{r["key"]}', not r['on'] or r['records'], tr('{0}: open its setup – nothing is set up yet.', r['title']), r['link'], 'warn') for r in rows],
    }


def save_modules(v, user):
    keys = {m[0] for m in MODULES}
    sel = [k for k in (v.get('modules') or []) if k in keys]
    g = guide()
    pol = dict(g.policies or {})
    pol['modules'] = sel
    g.policies = pol
    g.save(update_fields=['policies', 'updated_at'])
    try:   # v1.75.1 a module switched on here switches its HR feature on (its menus appear)
        from ZeoApps.hrfeatures import save as _fsave
        fm = {'air_ticket': 'air_tickets', 'assets': 'hr_assets', 'recruitment': 'recruitment', 'performance': 'performance', 'training': 'learning'}
        on = {fm[k]: True for k in sel if k in fm}
        if on:
            _fsave(on, user)
    except Exception:
        log.exception('setup guide: module features')


# ---------------------------------------------------------------------- 14 communication
def _mail_off():   # v1.107.10 (QA 19, B-02)
    try:
        from zeo.mailguard import is_mail_off
        return is_mail_off()
    except Exception:   # noqa: BLE001
        return False


def s_communication():
    LT = M('SelfService', 'LetterTemplate') if has('SelfService.LetterTemplate') else None
    if LT is not None:   # v1.107.10 (QA): "ZEO fills in standard letter templates" – they were made only when HR letters was opened ("0 templates")
        try:
            from SelfService.letters import ensure_templates
            ensure_templates()
        except Exception:   # noqa: BLE001
            pass
    letters = list(LT.objects.filter(is_active=True)) if LT else []
    unsigned = [x.title for x in letters if not (x.signatory_name or '').strip()]
    p = profile()
    CP = M('OrganisationManager', 'CompanyPolicy')
    mail_ok = (guide().policies or {}).get('test_mail_ok')
    return {
        'fills': ['Standard letter templates in English and Arabic', 'Document expiry reminders', 'Accounting mapping when connected'],
        'fields': [
            field('letters', 'Letter templates', tr('{0} templates', len(letters)), readonly=True),
            field('signatory', 'Signatory on letters', (p.signatory_name if p else '') or '', help='Company profile; a template can have its own.'),
            field('policies', 'Policies', tr('{0} policies', CP.objects.count()), readonly=True),
            field('test_to', 'Send a test e-mail to', '', help='Checks Settings › E-mail configuration.'),
        ],
        'actions': [{'key': 'test_mail', 'label': tr('Send the test e-mail')}],
        'links': [link('HR letters', 'self-service/hr-letters'), link('Company policy', 'settings/company-policy'),
                  link('Announcements', 'general-sidebar/announcement-master'), link('E-mail configuration', 'settings/email-configuration'),
                  link('Document expiry e-mails', 'settings/doc-exp-emailtemplate')],
        'checks': [
            chk('mail', mail_ok and not _mail_off(), 'Send a test e-mail and check it arrives.' if not _mail_off() else
                'The e-mails of this company are switched off – switch them on in E-mail configuration, then send a test e-mail.',
                MS + 'settings/email-configuration', 'warn'),
            chk('signatory', (p and p.signatory_name) or (letters and not unsigned), 'Enter the signatory of the letters.', None, 'warn'),
        ],
    }


def save_communication(v, user):
    p = profile()
    if p is not None and 'signatory' in v:
        p.signatory_name = (v.get('signatory') or '').strip()[:120]
        p.save()


def act_test_mail(v, user):
    to = (v.get('test_to') or getattr(user, 'email', '') or '').strip()
    if '@' not in to:
        raise GuideError(tr('Enter an e-mail address.'))
    import os
    from django.conf import settings as dj
    from django.core.mail import send_mail
    from zeo.mailguard import _company_server, essential, is_mail_off, is_neutralized
    if is_neutralized():   # v1.107.10 (B1079-03b): a neutralized test copy sends nothing – it said "Test e-mail sent" all the same
        raise GuideError(tr('This company is a test copy with e-mails switched off for good (neutralized) – no e-mail was sent. Test the mail server in the live company.'))
    # v1.107.10 (manual QA on 1.107.9): with no mail server at all the test was printed in the server log and reported as
    # sent (and marked go-live ready)
    real = getattr(dj, 'ZEO_REAL_EMAIL_BACKEND', '') or ''
    if real.endswith('console.EmailBackend') and not os.environ.get('ZEO_EMAIL_BACKEND') and _company_server() is None:
        raise GuideError(tr('No mail server is set up – add one in Settings › E-mail configuration (tick Active), then send the test again.'))
    try:
        # v1.107.10 (QA 1 by hand): the test e-mail goes even while the company's e-mails are switched off (a new company starts so) –
        # it was held back by the switch and the step still said "Test e-mail sent"; the step tests the mail server, not the switch
        with essential():
            send_mail(tr('ZEO Books test e-mail'), tr('The e-mail of ZEO works. You can close this message.'), getattr(dj, 'DEFAULT_FROM_EMAIL', None), [to], fail_silently=False)
    except Exception as e:
        raise GuideError(tr('The e-mail could not be sent: {0}', str(e)[:160]))
    mark_test_mail_ok()
    if is_mail_off():   # v1.107.10 say that the other e-mails still wait for the switch
        return tr('Test e-mail sent to {0}. The other e-mails of the company are switched off – switch them on in Settings › E-mail configuration ("Send e-mails from this company") when you are ready.', to)
    return tr('Test e-mail sent to {0}.', to)


def _payroll_users_n():
    try:
        from PayrollPlus.services import _payroll_users
        return _payroll_users()
    except Exception:   # noqa: BLE001
        return 2


def mark_test_mail_ok():
    """v1.107.10 a test e-mail that went out (setup guide or Settings › E-mail configuration) clears the go-live warning"""
    g = guide()
    pol = dict(g.policies or {})
    pol['test_mail_ok'] = timezone.now().isoformat()
    g.policies = pol
    g.save(update_fields=['policies', 'updated_at'])


# ---------------------------------------------------------------------- 15 go live
GAPS = [   # 1.67.19: split shifts are supported (Shift master › parts – checked in the shift planner test)
       
        'Server set-up (SMTP, push notifications, backups, SSL, Celery) is done once by Adept.']


def s_golive():
    out, warn = [], []
    for key, no, title, stage, can_skip, optional in STEPS:
        if key == 'golive':
            continue
        try:
            st = STATE[key]()
        except Exception:
            log.exception('setup guide: step %s', key)
            continue
        for c in st.get('checks', []):
            if not c['ok']:
                c = dict(c, step=key, step_no=no)
                (out if c['level'] == 'block' and not (optional or BY_KEY[key][4] and step_status(key) == 'skipped') else warn).append(c)
    # v1.62.1 (user request 2 Nov): a new company under the required-setup rule goes live only when every step is completed
    # (or skipped where it can be) – otherwise HR transactions would stay closed after go-live
    g0 = guide()
    if getattr(g0, 'gate_on', False):
        from .setup_gate import step_ok
        for key, no, title, stage, can_skip, optional in STEPS:
            if key != 'golive' and step_needed(key) and not step_ok(((g0.steps or {}).get(key) or {}).get('status'), can_skip):
                out.append({'key': 'step_open', 'ok': False, 'level': 'block', 'step': key, 'step_no': no, 'link': None,
                            'text': tr('Not completed yet – open the step and choose Save and continue or Skip for now.') if can_skip
                            else tr('Not completed yet – open the step and choose Save and continue.')})
    s = pp_settings()
    PR = M('PayrollManagement', 'PayrollRun')
    trial = None
    if payroll_on():
        trial = PR.objects.exclude(status='pending').order_by('-year', '-month').first()
    g = guide()
    return {
        'fills': ['Every check with a link to the screen to fix it', 'Trial payroll sheet and bank-file preview', 'Home checklist for warnings'],
        'blocking': out, 'warnings': warn, 'accepted': g.accepted or {},
        'trial': {'id': trial.pk, 'name': trial.name, 'status': trial.status} if trial else None,
        'info': [tr(x) for x in GAPS],
        'live_at': _zt_local(g.live_at).isoformat() if g.live_at else None,
        'links': [link('Payroll runs', 'salary-options/pay-roll'), link('AI payroll auditor', 'zeo-ai/payroll-auditor'), link('Test company', 'settings/test-company')],
        'checks': [chk('trial', not payroll_on() or trial, 'Run a trial payroll for the first month and check it.', MS + 'salary-options/pay-roll', 'warn')],
    }


def go_live(v, user, force=False):
    st = s_golive()
    if st['blocking'] and not force:
        raise GuideError(tr('{0} items still block go-live.', len(st['blocking'])))
    notes = v.get('accept') or {}
    need = [w['key'] + '@' + w.get('step', 'golive') for w in st['warnings'] + [c for c in st['checks'] if not c['ok']]]
    if force and st['blocking']:   # v1.67.17 the user's decision: blocking items are kept as warnings too
        need += [c['key'] + '@' + c.get('step', 'golive') for c in st['blocking']]
        notes = dict(notes) if isinstance(notes, dict) else {}
        for c in st['blocking']:
            notes.setdefault(c['key'] + '@' + c.get('step', 'golive'), str(v.get('note') or tr('Marked completed by the user')))
    g = guide()
    acc = dict(g.accepted or {})
    for k in need:
        note = (notes.get(k) or '').strip() if isinstance(notes, dict) else ''
        if k not in acc and note:
            acc[k] = {'note': note[:300], 'by': getattr(user, 'pk', None), 'at': timezone.now().isoformat()}
    g.accepted = acc
    g.live_at, g.live_by_id = timezone.now(), getattr(user, 'pk', None)
    g.save()
    mark(g, 'golive', 'done', user)
    # v1.107.2 (G6): the leave earned before going live is credited now, from the earliest joining month (never twice); before,
    # nothing was credited until the scheduled job ran, and leave entered for the past months was refused for a balance of 0
    msg = tr('ZEO is live. Open warnings stay on the Home checklist.')
    try:
        from django.db import transaction as _tx
        from LeavePolicy.leave_rules import catch_up
        with _tx.atomic():
            cu = catch_up(user_id=getattr(user, 'pk', None))
        if cu.get('months'):
            msg += ' ' + tr('Leave earned before today was credited for {0} months.', len(cu['months']))
    except Exception:   # noqa: BLE001 – going live never fails on this
        import logging
        logging.getLogger(__name__).exception('leave catch-up at go-live')
    try:   # v1.107.14 (QA): the yearly entitlements (sick leave …) of the running leave year from the go-live day
        from django.db import transaction as _tx
        from LeavePolicy.engine import grant_yearly_now
        with _tx.atomic():
            grant_yearly_now(user_id=getattr(user, 'pk', None))
    except Exception:   # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('yearly leave grants at go-live')
    return msg


STATE = {'start': s_start, 'company': s_company, 'branches': s_branches, 'numbering': s_numbering, 'organisation': s_organisation,
         'time': s_time, 'shifts': s_shifts, 'leave': s_leave, 'payroll': s_payroll, 'approvals': s_approvals, 'employees': s_employees,
         'users': s_users, 'modules': s_modules, 'communication': s_communication, 'golive': s_golive}
SAVE = {'start': save_start, 'company': save_company, 'numbering': save_numbering, 'time': save_time, 'payroll': save_payroll,
        'approvals': save_approvals, 'employees': save_employees, 'modules': save_modules, 'communication': save_communication}
ACTIONS = {'all_no_approval': act_all_no_approval, 'standard_chains': act_standard_chains, 'preview_chains': act_preview_chains, 'make_no_approval': act_make_no_approval, 'country_defaults': act_country_defaults, 'load_org': act_load_org, 'load_time': act_load_time, 'confirm_eid': act_confirm_eid, 'load_leave': act_load_leave,
           'invite': act_invite, 'test_mail': act_test_mail, 'link_me': act_link_me, 'create_me': act_create_me}


# ====================================================================== progress
def step_status(key):
    return ((guide().steps or {}).get(key) or {}).get('status', '')


def mark(g, key, status, user):
    steps = dict(g.steps or {})
    steps[key] = {'status': status, 'at': timezone.now().isoformat(), 'by': getattr(user, 'pk', None)}
    g.steps = steps
    nxt = next((k for k in KEYS[KEYS.index(key) + 1:] if (steps.get(k) or {}).get('status') != 'done'), key)
    g.current = nxt
    g.save(update_fields=['steps', 'current', 'updated_at'])
    try:   # v1.62.1 the required-setup rule reads the steps again
        from .setup_gate import forget
        forget()
    except Exception:
        log.exception('setup gate: forget')


def overview(full=False):
    g = guide()
    rows = []
    for key, no, title, stage, can_skip, optional in STEPS:
        r = {'key': key, 'no': no, 'name': tr(NAMES[key]), 'title': tr(title), 'stage': tr(stage), 'can_skip': can_skip, 'optional': optional,
             'status': ((g.steps or {}).get(key) or {}).get('status', ''), 'not_used': not step_needed(key)}
        if r['not_used'] and not r['status']:   # v1.75.1 the step of a feature that is off counts as done ("Not used")
            r['status'] = 'skipped'
        if full:
            try:
                st = STATE[key]()
                cs = st.get('checks', [])
                r['open'] = sum(1 for c in cs if not c['ok'] and c['level'] == 'block')
                r['warnings'] = sum(1 for c in cs if not c['ok'] and c['level'] == 'warn')
                # v1.62.1 (user request 2 Nov) the Get started list shows the first blocking item under the step name
                r['first'] = next((c['text'] for c in cs if not c['ok'] and c['level'] == 'block'), '')
                if key == 'golive' and st.get('blocking'):
                    r['open'] = len(st['blocking'])
                    b = st['blocking'][0]
                    r['first'] = tr('Step {0}', b['step_no']) + ' · ' + b['text']
            except Exception:
                log.exception('setup guide: step %s', key)
        rows.append(r)
    done = sum(1 for r in rows if r['status'] == 'done')
    copied = None
    try:   # v1.62.1 (user request 2 Nov): the company was made with the setup of a branch of another company
        from ZeoApps.company_copy import copied_from
        c = copied_from()
        if c:
            copied = {'source': c.get('source') or '', 'branch': c.get('branch') or '', 'new_branch': c.get('new_branch') or ''}
    except Exception:
        copied = None
    return {'steps': rows, 'current': g.current or 'start', 'done': done, 'total': len(rows), 'live_at': _zt_local(g.live_at).isoformat() if g.live_at else None,
            'opened_at': g.opened_at.isoformat() if g.opened_at else None, 'copied_from': copied}


def step(key, user=None):
    if user is not None:
        set_user(user)
    if key not in STATE:
        raise GuideError(tr('Not found.'), status=404)
    key, no, title, stage, can_skip, optional = BY_KEY[key]
    st = STATE[key]()
    st.update({'key': key, 'no': no, 'name': tr(NAMES[key]), 'title': tr(title), 'stage': tr(stage), 'can_skip': can_skip, 'optional': optional,
               'status': step_status(key), 'fills': [tr(x) for x in st.get('fills', [])]})
    return st


def post(key, data, user, base_url=''):
    """{action: save | skip | <step action> | go_live, values: {...}} → (message, step state)."""
    if key not in STATE:
        raise GuideError(tr('Not found.'), status=404)
    set_user(user)
    action = data.get('action') or 'save'
    v = data.get('values') or {}
    g = guide()
    # v1.80.4 (#213): the administrator's own employee record is mandatory – step 11 cannot be completed, nor go-live forced, without it
    # v1.107.3 (F-04): not for a system administrator (the partner's support login has no employee record in the client company)
    if ((key == 'employees' and action in ('complete', 'next')) or (key == 'golive' and action in ('go_live', 'complete'))) and not me_linked() \
            and not getattr(user, 'is_superuser', False):
        raise GuideError(tr('Link your user to your employee record first (step 11 › Your employee record).'))
    msg = ''
    if action == 'skip':
        if not BY_KEY[key][4]:
            raise GuideError(tr('This step is needed before the first payroll and cannot be skipped.'))
        mark(g, key, 'skipped', user)
        return tr('Skipped – the step stays on the checklist.'), step(key)
    if action == 'go_live':
        if key != 'golive':
            raise GuideError(tr('Not found.'), status=404)
        return go_live(v, user), step(key)
    if action == 'complete':
        # v1.67.17 (user request 12 Nov): the user decides – any step can be marked completed, also with open checks; the open
        # checks stay as warnings (Home checklist after go-live) with the user's note
        if key == 'golive':
            return go_live(v, user, force=True), step(key)
        st0 = step(key)
        open_checks = [c for c in st0.get('checks', []) if not c['ok']]
        with transaction.atomic():
            if key in SAVE:
                try:
                    SAVE[key](v, user)
                except GuideError:
                    pass   # a value that cannot be saved does not stop the user's decision
            g = guide()
            if open_checks:
                acc = dict(g.accepted or {})
                note = str(v.get('note') or tr('Marked completed by the user')).strip()[:300]
                for c in open_checks:
                    acc.setdefault(f"{c['key']}@{key}", {'note': note, 'by': getattr(user, 'pk', None), 'at': timezone.now().isoformat()})
                g.accepted = acc
                g.save(update_fields=['accepted', 'updated_at'])
            mark(g, key, 'done', user)
        st = step(key)
        return (tr('Marked completed – {0} open check(s) kept as warnings.', len(open_checks)) if open_checks else tr('Marked completed.')), st
    if action in ACTIONS:
        fn = ACTIONS[action]
        if action == 'invite':   # one employee at a time: a login that cannot be made does not undo the others
            msg = fn(v, user, base_url)
        else:
            with transaction.atomic():
                msg = fn(v, user)
        return msg, step(key)
    if action not in ('save', 'next'):
        raise GuideError(tr('Not found.'), status=404)
    with transaction.atomic():
        if key in SAVE:
            SAVE[key](v, user)
    st = step(key)
    if action == 'next':
        blocking = [c for c in st.get('checks', []) if not c['ok'] and c['level'] == 'block']
        if blocking:
            raise GuideError(tr('Fix these before going on: {0}', ' · '.join(c['text'] for c in blocking)), {'checks': blocking})
        mark(g, key, 'done', user)
        st['status'] = 'done'
        msg = tr('Saved.')
    else:
        msg = tr('Saved.')
    return msg, st


def home_items():
    """After go-live: the open warnings for the Home checklist (empty before go-live)."""
    g = guide()
    if not g.live_at:
        return []
    st = s_golive()
    acc = g.accepted or {}
    items = [{'text': c['text'], 'link': c.get('link'), 'step': c.get('step')} for c in st['warnings'] if f"{c['key']}@{c['step']}" not in acc]
    return items[:12]


def eid_reminder():
    """Daily: an Eid holiday starting within 21 days whose dates were not confirmed this year → the company administrators
    are reminded once (dates follow the moon sighting)."""
    today = _zt_today()
    g = guide()
    conf = set((g.eid or {}).get(str(today.year), {}).get('confirmed', []))
    sent = set((g.eid or {}).get(str(today.year), {}).get('reminded', []))
    due = [h for h in eid_holidays(today.year) if h.pk not in conf and h.pk not in sent and today <= h.start_date <= today + datetime.timedelta(days=21)]
    if not due:
        return 0
    from django.contrib.auth import get_user_model
    from zeo.module_helpers import notify
    U = get_user_model()
    c = company()
    admins = U.objects.filter(tenants=c, is_active=True, is_ess=False).distinct() if c else U.objects.none()
    try:
        from AccessControl.access import _zeo_is_admin
        admins = [u for u in admins if u.is_superuser or _zeo_is_admin(u)]
    except Exception:
        admins = [u for u in admins if u.is_superuser]
    for u in admins:
        notify(user=u, title=tr('Confirm the Eid dates'),
               message=tr('{0} starts on {1} as expected – confirm or change the dates in Settings › Setup guide › Time.', due[0].description, due[0].start_date.isoformat()))
    eid = dict(g.eid or {})
    y = dict(eid.get(str(today.year), {}))
    y['reminded'] = sorted(sent | {h.pk for h in due})
    eid[str(today.year)] = y
    g.eid = eid
    g.save(update_fields=['eid', 'updated_at'])
    return len(due)
