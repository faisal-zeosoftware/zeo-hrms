"""v1.107.15 QA 21 – regression tests for the bugs found when the merged 1.107.14 was installed fresh and used by hand again
(Al Noor Technical Services: setup guide, five employees, December payroll, salary advance, loan, final settlement, invoice).

Run on a TEST database and a TEST company (never a live one; everything is rolled back):
    ZEO_TEST_SCHEMA=<schema> python manage.py shell < tests/qa21_retest_test.py
A-01 needs a payroll run in that company whose payslip recovers a salary advance (else it is BLOCKED); the other checks run
in any company with employees.

A-01  A salary advance that was recovered in payroll but never paid out was not flagged: the run's exception
      "Loans deducted but not paid out" covered loans only, and the payroll journal credited "salary advances receivable"
      with no debit (the account showed -2,995.00 after the first run).
A-02  No screen could pay out an advance: the API (POST /payroll-plus/api/lending/advances/<id>/payout/, with its journal)
      existed but only loans had a "Pay out" button. Advance requests now have one.
S-01  Setup guide step 9 asks how a joiner or leaver is paid for a part month; only the payroll run used the answer. The
      final settlement – which pays the last month itself and leaves the leaver out of the run – kept a part month ÷ 30:
      a leaver on 18/01 got 8,000 × 18 ÷ 30 = 4,800.00 instead of 8,000 × 18 ÷ 31 = 4,645.16 ("share of the calendar month").
W-01  Go live said "5 employees paid through WPS have no MOHRE person ID (14 digits) – the WPS file leaves them out" when
      each had an ID that was not 14 digits (e.g. 1000234567890N) – the WPS file put them in as typed. Missing and
      badly formed IDs are now two checks, and the second names the employees.
"""
import os

from django.apps import apps
from django.contrib.auth import get_user_model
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


root = os.path.dirname(os.getcwd())


def src(rel):
    p = os.path.join(root, rel)
    return open(p, encoding='utf-8').read() if os.path.exists(p) else None


# ---------------------------------------------------------------- A-02 the advance list has "Pay out"
html = src('zeo-frontend/hrms-project/src/app/advance-salary-request/advance-salary-request.component.html')
forms = src('zeo-frontend/hrms-project/src/app/shared-ui/z-request-forms.ts')
if html is None or forms is None:
    blocked('A-02', 'advance requests offer Pay out', 'frontend source not next to zeo-hrms')
else:
    check('A-02', 'the advance request list has a Pay out button', 'data-adv-payout' in html and "lnAct('payout', r)" in html)
    check('A-02', 'it posts to the advance payout API', '/payroll-plus/api/lending/advances/${id}/payout/' in forms)
build = os.path.join(root, 'frontend-build')
if os.path.isdir(build):
    found = any('adv-payout' in open(os.path.join(build, f), encoding='utf-8', errors='ignore').read()
                for f in os.listdir(build) if f.startswith('main-') and f.endswith('.js'))
    check('A-02', 'the built frontend has the Pay out button', found)

U = get_user_model()
admin = U.objects.filter(is_superuser=True, is_active=True).order_by('pk').first()

with schema_context(SCHEMA):
    # ------------------------------------------------------------ A-01 an advance recovered but not paid out is flagged
    try:
        from rest_framework.test import APIRequestFactory, force_authenticate
        from PayrollPlus import workspace as WS
        PS = apps.get_model('PayrollManagement', 'Payslip') if any(m.__name__ == 'Payslip' for m in apps.get_app_config('PayrollManagement').get_models()) else None
        AS = apps.get_model('PayrollManagement', 'AdvanceSalaryRequest')
        AT = apps.get_model('PayrollPlus', 'AdvanceTerms')
        hit = None
        if PS is not None:
            for ps in PS.objects.select_related('employee').order_by('-pk')[:400]:
                if any(pc.component.payroll_category == 'advance_salary' and (pc.amount or 0) > 0 for pc in ps.components.all()):
                    adv = AS.objects.filter(employee_id=ps.employee_id, status__in=('Approved', 'Paused', 'Deducted')).order_by('pk').first()
                    run_id = getattr(ps, 'payroll_run_id', None) or getattr(ps, 'run_id', None)
                    if adv is not None and run_id:
                        hit = (run_id, adv)
                        break
        if hit is None or admin is None:
            blocked('A-01', 'advance deducted but not paid out is flagged', 'no payroll run that recovers a salary advance in this company')
        else:
            run_id, adv = hit

            def flagged():
                rq = APIRequestFactory().get(f'/payroll-plus/api/workspace/runs/{run_id}/?schema={SCHEMA}')
                force_authenticate(rq, user=admin)
                resp = WS.WorkspaceRunView.as_view()(rq, pk=run_id)
                ex = [e for e in resp.data.get('exceptions', []) if e['key'] == 'loan_unpaid']
                return resp.status_code, ex[0] if ex else None

            with transaction.atomic():
                t = AT.objects.filter(advance_id=adv.pk).first() or AT(advance_id=adv.pk)
                t.payout = {}
                t.save()
                code, ex = flagged()
                hit_adv = bool(ex) and any((adv.document_number or str(adv.pk)) in (i.get('detail') or '') for i in ex['items'])
                check('A-01', 'not paid out: the run lists the advance under "deducted but not paid out"', code == 200 and hit_adv,
                      (code, ex and [i.get('detail') for i in ex['items']]))
                check('A-01', 'the exception is named for loans and advances', bool(ex) and 'advance' in ex['title'].lower(), ex and ex['title'])
                t.payout = {'date': '2026-12-20', 'ref': 'QA21'}
                t.save()
                code, ex = flagged()
                still = bool(ex) and any((adv.document_number or str(adv.pk)) in (i.get('detail') or '') for i in ex['items'])
                check('A-01', 'paid out: the advance is no longer listed', code == 200 and not still, ex and [i.get('detail') for i in ex['items']])
                raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('A-01', 'advance not paid out', False, repr(e))

    # ------------------------------------------------------------ S-01 one part-month answer for run and settlement
    try:
        from PayrollPlus import eos_settings as ES
        from PayrollPlus.models import PayrollPlusSettings
        from ZeoAdmin import setup_guide as SG
        with transaction.atomic():
            ES.save_settings({'salary_daily': 'd30'}, admin)
            SG.save_payroll({'part_month': 'share'}, admin)
            check('S-01', 'step 9 "share of the calendar month": the settlement pays a part month ÷ the days of that month',
                  ES.settings()['salary_daily'] == 'cycle', ES.settings()['salary_daily'])
            check('S-01', 'step 9 still sets the payroll rule', PayrollPlusSettings.get().part_month == 'share', PayrollPlusSettings.get().part_month)
            SG.save_payroll({'part_month': 'days'}, admin)
            check('S-01', 'step 9 "days employed": the settlement pays a part month ÷ 30', ES.settings()['salary_daily'] == 'd30',
                  ES.settings()['salary_daily'])
            total, rows = ES.salary_rows(8000, __import__('datetime').date(2027, 1, 1), __import__('datetime').date(2027, 1, 18), 1, 'cycle')
            check('S-01', 'a leaver on 18/01 with "share": 8,000 × 18 ÷ 31 = 4,645.16', f'{total:.2f}' == '4645.16', f'{total:.2f}')
            raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('S-01', 'part month of the settlement', False, repr(e))

    # ------------------------------------------------------------ W-01 a person ID that is not 14 digits is no missing ID
    try:
        from ZeoAdmin import setup_guide as SG
        E = apps.get_model('EmpManagement', 'emp_master')
        BD = apps.get_model('EmpManagement', 'EmployeeBankDetail')
        emp = E.objects.filter(is_active=True, bank_details__is_active=True).order_by('pk').first()
        if emp is None:
            blocked('W-01', 'MOHRE person ID checks', 'no active employee with a bank account in this company')
        else:
            with transaction.atomic():
                E.objects.filter(pk=emp.pk).update(person_id='1000234567890N')
                d = SG.s_employees()
                c = {x['key']: x for x in d['checks']}
                miss, bad = c.get('person_id'), c.get('person_id_format')
                check('W-01', '"1000234567890N" is not counted as a missing ID', miss is not None and d['counts']['no_person_id'] == sum(
                    1 for x in E.objects.filter(bank_details__is_active=True).distinct().values_list('person_id', flat=True) if not (x or '').strip()),
                      d['counts'])
                check('W-01', 'it is its own warning naming the employee', bad is not None and not bad['ok'] and emp.emp_code in bad['text'],
                      bad and bad['text'])
                E.objects.filter(pk=emp.pk).update(person_id='')
                d = SG.s_employees()
                c = {x['key']: x for x in d['checks']}
                check('W-01', 'an empty ID is still "no MOHRE person ID"', not c['person_id']['ok'], c['person_id']['text'])
                raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('W-01', 'MOHRE person ID checks', False, repr(e))

n_fail = sum(1 for r in R if r[2] == 'FAIL')
n_block = sum(1 for r in R if r[2] == 'BLOCKED')
for r in R:
    print(' | '.join(str(x) for x in r))
print(f'{len(R) - n_fail - n_block} passed, {n_fail} failed, {n_block} blocked of {len(R)}')
