"""1.107.14 – QA 1 repeated by hand on 1.107.13 (README-UPDATE 264). Everything is rolled back.

    ZEO_TEST_SCHEMA=<company> python manage.py shell < tests/release_1_107_14_test.py

B10713-01 index.html has no inline script (the site's Content-Security-Policy blocks it): zeoErrText is built into the app (shared-ui/z-err-text.ts).
B10713-02 tests/release_1_107_10_test.py accepts nginx without a per-company connection limit (1.107.12 took it out).
B10713-03 setup_zeo prints the approval chains after the apps are set up (a new company's "No approval" default comes with them).
B10713-04 Setup guide › Users names HR / payroll users made as self-service logins who see only their own branch, and lists them.
B10713-05 Segregation of duties counts the self-service logins that have payroll rights.
B10713-06 A new employee's backfill closes the leave years before ZEO without encashment requests.
B10713-07 "Calculate from the joining date": a new employee is credited from the joining month.
"""
import os
import re
import datetime as dt
from django.db import transaction
from django.apps import apps
from django_tenants.utils import schema_context

S = os.environ.get('ZEO_TEST_SCHEMA', 'alnoortradingllc')
R = []


def check(name, ok, info=''):
    R.append((name, bool(ok)))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  -> {info}'))


class Rollback(Exception):
    pass


root = os.path.dirname(os.getcwd())

# ------------------------------------------------------------------ B10713-01 inline script
idx = os.path.join(root, 'zeo-frontend', 'hrms-project', 'src', 'index.html')
if os.path.exists(idx):
    html = open(idx).read()
    inline = [m for m in re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', html, re.S) if m.strip()]
    # v1.107.14 (merged): QA 20's version was kept – zeoErrText is built into the app (shared-ui/z-err-text.ts, loaded by main.ts),
    # not a separate assets/zeo-err.js (README-UPDATE 264.2)
    js = os.path.join(root, 'zeo-frontend', 'hrms-project', 'src', 'app', 'shared-ui', 'z-err-text.ts')
    mts = os.path.join(root, 'zeo-frontend', 'hrms-project', 'src', 'main.ts')
    check('B10713-01a index.html has no inline script (blocked by script-src \'self\')', not inline, [x[:60] for x in inline])
    check('B10713-01b shared-ui/z-err-text.ts defines window.zeoErrText and main.ts loads it',
          os.path.exists(js) and 'zeoErrText' in open(js).read() and 'z-err-text' in open(mts).read())
else:
    print('SKIP B10713-01 (zeo-frontend not next to zeo-hrms)')

# ------------------------------------------------------------------ B10713-02 the 1.107.10 test's nginx rule
t10 = os.path.join(os.getcwd(), 'tests', 'release_1_107_10_test.py')
conf = os.path.join(root, 'deploy', 'nginx-zeo.conf')
if os.path.exists(conf):
    has = re.search(r'^\s*limit_conn\s+zeo_company_conn\s+(\d+);', open(conf).read(), re.M)
    check('B10713-02 nginx: no per-company limit, or 64 or more, and the 1.107.10 test accepts it',
          (has is None or int(has.group(1)) >= 64) and 'm is None or int(m.group(1)) >= 64' in open(t10).read())
else:
    print('SKIP B10713-02 (deploy/ not next to zeo-hrms)')

# ------------------------------------------------------------------ B10713-03 setup_zeo order
src = open(os.path.join(os.getcwd(), 'UserManagement', 'management', 'commands', 'setup_zeo.py')).read()
i_apps, i_sum = src.find("Apps active: "), src.find("'Approval chains: '")
check('B10713-03 setup_zeo prints the approval chains after the apps are set up', 0 < i_apps < i_sum, (i_apps, i_sum))

with schema_context(S):
    from tenant_users.permissions.models import UserTenantPermissions as UTP
    from django.contrib.auth import get_user_model
    from django.db import connection
    U = get_user_model()
    members = U.objects.filter(is_active=True, tenants__schema_name=connection.schema_name)
    # -------------------------------------------------------------- B10713-04 / 05
    try:
        with transaction.atomic():
            ess_rights = [p for p in UTP.objects.filter(profile__in=members, profile__is_ess=True, profile__is_superuser=False)
                          .select_related('profile') if p.groups.filter(permissions__isnull=False).exists()]
            Emp = apps.get_model('EmpManagement', 'emp_master')
            ess_rights = [p for p in ess_rights if Emp.objects.filter(users=p.profile).exists()]
            B = apps.get_model('OrganisationManager', 'brnch_mstr')
            if ess_rights and B.objects.count() > 1:
                apps.get_model('OrganisationManager', 'UserBranchAccess').objects.filter(
                    user__in=[p.profile for p in ess_rights]).delete()
                from ZeoAdmin import setup_guide as G
                d = G.s_users()
                txt = next((c['text'] for c in d['checks'] if c['key'] == 'branches'), '')
                e0 = Emp.objects.filter(users=ess_rights[0].profile).first()
                check('B10713-04a the "own branch only" warning names a self-service login with HR rights',
                      e0.emp_first_name in txt, txt[:160])
                rows = d['tables'][0]['rows']
                check('B10713-04b the Users table lists it with its group', any(e0.emp_first_name in r[0] and r[1] != '–' for r in rows), rows)
            else:
                print('SKIP B10713-04 (no self-service login with rights, or one branch)')
            pay = set(UTP.objects.filter(profile__in=members, groups__permissions__codename='change_payrollrun')
                      .values_list('profile_id', flat=True))
            from PayrollPlus.services import _payroll_users
            check('B10713-05 every member with payroll-run rights counts for segregation of duties', _payroll_users() >= len(pay),
                  (_payroll_users(), len(pay)))
            raise Rollback()
    except Rollback:
        pass

    # -------------------------------------------------------------- B10713-06 / 07
    try:
        with transaction.atomic():
            from EmpManagement.models import emp_master
            from LeavePolicy import engine
            from LeavePolicy.models import LeaveLedger
            from LeavePolicy import leave_rules
            LE = apps.get_model('PayrollManagement', 'LeaveEncashment')
            src_e = emp_master.objects.filter(emp_joined_date__isnull=False).order_by('emp_code').first()
            if src_e is None or not LeaveLedger.objects.filter(kind='accrual').exists():
                print('SKIP B10713-06/07 (no employee or no leave credited yet)')
                raise Rollback()
            apps.get_model('ZeoApps', 'CompanyOption').objects.update_or_create(
                key=leave_rules.START_KEY, defaults={'value': {'mode': 'joining'}})
            apps.get_model('ZeoAdmin', 'SetupGuide').objects.update(live_at=None)   # before Go live
            first_credit = LeaveLedger.objects.filter(kind='accrual').order_by('date').values_list('date', flat=True).first()
            joined = leave_rules.add_months(first_credit.replace(day=1), -16)
            e = emp_master.objects.get(pk=src_e.pk)
            e.pk = e.id = None
            e.emp_code, e.users, e.emp_first_name, e.emp_last_name = 'QA10713', None, 'QA', 'Backfill'
            for f in ('person_id', 'emp_personal_email', 'emp_company_email', 'emp_mobile_number_1'):
                if hasattr(e, f):
                    setattr(e, f, None)
            e.emp_joined_date = joined
            n0 = LE.objects.count()
            e.save()
            engine.backfill_employee(e.pk)
            acc = LeaveLedger.objects.filter(employee_id=e.pk, kind='accrual').order_by('date').values_list('date', flat=True).first()
            # v1.107.15 (B10714-03): at most FIRST_CATCH_UP months back – an employee joined earlier starts at the limit
            from zeo.tz import today as _zt_today
            lim = leave_rules.add_months(_zt_today().replace(day=1), -leave_rules.FIRST_CATCH_UP)
            want = max(joined.replace(day=1), lim)
            check('B10713-07 "from the joining date": a new employee is credited from the joining month (at most 5 years back)',
                  acc is not None and (acc.year, acc.month) == (want.year, want.month), (acc, want))
            check('B10713-06 the backfill before Go live makes no encashment request', LE.objects.count() == n0, LE.objects.count() - n0)
            raise Rollback()
    except Rollback:
        pass

fails = [r for r in R if not r[1]]
print(f'{len(R) - len(fails)} / {len(R)} checks passed')
