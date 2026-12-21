"""v1.107.14 QA 20 – regression tests for the bugs found when 1.107.13 was installed fresh and used by hand again.

Run on a TEST database and a TEST company (never a live one; everything is rolled back):
    ZEO_TEST_SCHEMA=<schema> python manage.py shell < tests/qa20_retest_test.py

C-01  The error-text helper of 1.107.10 (B10) was an inline <script> in index.html. The Content-Security-Policy of
      deploy/nginx-zeo.conf (script-src 'self') blocks it: every page logged a CSP violation and refusals still said
      "Enter all required fields!". It is now a module (shared-ui/z-err-text.ts) installed by main.ts.
L-02  A final settlement said "No opening leave balance: the leave earned from 01/06/2025 to 30/11/2025 is not in the balance"
      although the 12-day row of 30/11/2025 ("6 months of service: 2 days × 6 months") holds exactly that leave.
"""
import datetime as dt
import os
import re

from django.apps import apps
from django.db import transaction
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA') or os.environ.get('SCHEMA') or 'qa1'
R = []


def check(ref, name, ok, detail=''):
    R.append((ref, name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


def blocked(ref, name, why):
    R.append((ref, name, 'BLOCKED', str(why)[:300]))


class _Rollback(Exception):
    pass


# ---------------------------------------------------------------- C-01 no inline script in the page
root = os.path.dirname(os.getcwd())
inline = re.compile(r'<script(?![^>]*\bsrc=)[^>]*>\s*\S', re.I)
for rel in ('zeo-frontend/hrms-project/src/index.html', 'frontend-build/index.html'):
    p = os.path.join(root, rel)
    if not os.path.exists(p):
        blocked('C-01', f'{rel} has no inline script', 'file not next to zeo-hrms')
        continue
    html = open(p, encoding='utf-8').read()
    check('C-01', f'{rel} has no inline script (the CSP script-src \'self\' would block it)', not inline.search(html),
          (inline.search(html).group(0)[:80] if inline.search(html) else ''))
main = os.path.join(root, 'zeo-frontend/hrms-project/src/main.ts')
if os.path.exists(main):
    src = open(main, encoding='utf-8').read()
    check('C-01', 'main.ts installs window.zeoErrText', 'installErrText()' in src, '')
conf = os.path.join(root, 'deploy', 'nginx-zeo.conf')
if os.path.exists(conf):
    check('C-01', "the shipped CSP still allows only the page's own scripts", "script-src 'self';" in open(conf).read(), '')

# ---------------------------------------------------------------- L-02 the 6-month lump is no missing opening balance
with schema_context(SCHEMA):
    try:
        from PayrollPlus.services import opening_balance_missing
        E = apps.get_model('EmpManagement', 'emp_master')
        LT = apps.get_model('calendars', 'leave_type')
        LL = apps.get_model('LeavePolicy', 'LeaveLedger')
        AL = LT.objects.filter(name__icontains='annual').order_by('pk').first()
        emp = E.objects.filter(is_active=True).order_by('pk').first()
        if AL is None or emp is None:
            blocked('L-02', 'opening balance check', 'no annual leave type or no employee in the test company')
        else:
            with transaction.atomic():
                j = dt.date(2025, 6, 1)
                E.objects.filter(pk=emp.pk).update(emp_joined_date=j)
                emp.refresh_from_db()
                LL.objects.filter(employee_id=emp.pk, leave_type_id=AL.pk).delete()
                lwd = dt.date(2027, 1, 17)
                none = opening_balance_missing(emp, AL, lwd)
                LL.objects.create(employee_id=emp.pk, leave_type_id=AL.pk, date=dt.date(2025, 11, 30), kind='accrual', days=12,
                                  note='2025-11 · 6 months of service: 2 days × 6 months')
                LL.objects.create(employee_id=emp.pk, leave_type_id=AL.pk, date=dt.date(2025, 12, 31), kind='accrual', days=2, note='2025-12')
                lump = opening_balance_missing(emp, AL, lwd)
                LL.objects.filter(employee_id=emp.pk, leave_type_id=AL.pk).delete()
                LL.objects.create(employee_id=emp.pk, leave_type_id=AL.pk, date=dt.date(2026, 6, 30), kind='accrual', days=2.5, note='2026-06')
                late = opening_balance_missing(emp, AL, lwd)
                short = opening_balance_missing(emp, AL, dt.date(2025, 10, 31))
                check('L-02', 'no annual leave rows at all: the settlement asks for the opening balance', bool(none), none[:80])
                check('L-02', 'first row is the 6-month lump: no "opening balance missing"', lump == '', lump[:120])
                check('L-02', 'first row a year after joining: still asks for the opening balance', bool(late), late[:80])
                check('L-02', 'less than 6 months of service: never asks', short == '', short[:80])
                raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('L-02', 'opening balance check', False, repr(e))

n_fail = sum(1 for r in R if r[2] == 'FAIL')
n_block = sum(1 for r in R if r[2] == 'BLOCKED')
for r in R:
    print(' | '.join(str(x) for x in r))
print(f'{len(R) - n_fail - n_block} passed, {n_fail} failed, {n_block} blocked of {len(R)}')
