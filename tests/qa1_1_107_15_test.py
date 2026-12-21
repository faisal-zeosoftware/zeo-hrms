"""1.107.15 – QA 1 repeated by hand on 1.107.14 (README-UPDATE 265). Everything is rolled back.

    ZEO_TEST_SCHEMA=<company> python manage.py shell < tests/qa1_1_107_15_test.py

B10714-01 "Calculate from the joining date" goes back at most 5 years: setup guide step 11 names the employees who joined before
          the limit (their leave before it is not calculated) until the leave earned before it is in their balance; the help says so.
B10714-02 tests/qa13_1_107_14_test.py looks in the built app for the currency fix by its code, not by a function name the minifier changes.
B10714-03 tests/qa1_1_107_14_test.py B10713-07 expects the 5-year limit for an employee who joined before it.
"""
import os
import datetime as dt
from django.db import transaction
from django.apps import apps
from django_tenants.utils import schema_context

S = os.environ.get('ZEO_TEST_SCHEMA', 'alnoortradingllc')
R = []
HERE = os.path.join(os.getcwd(), 'tests')   # run from zeo-hrms (manage.py shell has no __file__ of its own)


def check(name, ok, info=''):
    R.append((name, bool(ok)))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  -> {info}'))


class Rollback(Exception):
    pass


def leave_old(sg):
    return next((c for c in sg.s_employees()['checks'] if c['key'] == 'leave_old'), None)


with schema_context(S):
    from ZeoAdmin import setup_guide as SG
    from LeavePolicy import leave_rules, engine
    from zeo.tz import today as _zt_today
    # ------------------------------------------------------------------ B10714-01
    try:
        with transaction.atomic():
            from EmpManagement.models import emp_master
            from LeavePolicy.models import LeaveLedger
            src_e = emp_master.objects.filter(emp_joined_date__isnull=False).order_by('emp_code').first()
            if src_e is None:
                print('SKIP B10714-01 (no employee)')
                raise Rollback()
            apps.get_model('ZeoApps', 'CompanyOption').objects.update_or_create(
                key=leave_rules.START_KEY, defaults={'value': {'mode': 'joining'}})
            apps.get_model('ZeoAdmin', 'SetupGuide').objects.update(live_at=None)
            floor = leave_rules.add_months(_zt_today().replace(day=1), -leave_rules.FIRST_CATCH_UP)
            # the employees already there who joined before the limit and have no opening / adjustment line
            done_ = set(LeaveLedger.objects.filter(kind__in=('opening', 'adjustment')).values_list('employee_id', flat=True))
            before = [x for x in emp_master.objects.filter(emp_joined_date__lt=floor).values_list('pk', flat=True) if x not in done_]
            c0 = leave_old(SG)
            check('B10714-01a the check is in step 11', c0 is not None)
            check('B10714-01b no warning while nobody joined before the limit', c0 is not None and (c0['ok'] == (not before)), (c0, before))

            def clone(code, joined):
                e = emp_master.objects.get(pk=src_e.pk)
                e.pk = e.id = None
                e.emp_code, e.users, e.emp_first_name, e.emp_last_name = code, None, 'QA', code
                for f in ('person_id', 'emp_personal_email', 'emp_company_email', 'emp_mobile_number_1'):
                    if hasattr(e, f):
                        setattr(e, f, None)
                e.emp_joined_date = joined
                e.save()
                engine.backfill_employee(e.pk)
                return e

            old = clone('QA107151', dt.date(floor.year - 2, 3, 1))
            new = clone('QA107152', leave_rules.add_months(floor, 1))
            acc = LeaveLedger.objects.filter(employee_id=old.pk, kind='accrual').order_by('date').values_list('date', flat=True).first()
            check('B10714-01c the long-serving employee is credited from the limit (5 years), not the joining month',
                  acc is not None and (acc.year, acc.month) == (floor.year, floor.month), (acc, floor))
            c = leave_old(SG)
            check('B10714-01d step 11 warns about the employee who joined before the limit', c is not None and not c['ok'] and c['level'] == 'warn', c)
            check('B10714-01e the warning names the employee, the joining date and the month the calculation starts',
                  c is not None and 'QA107151' in c['text'] and f'{old.emp_joined_date:%d/%m/%Y}' in c['text'] and f'{floor:%m/%Y}' in c['text'], c)
            check('B10714-01f an employee who joined after the limit is not named', c is not None and 'QA107152' not in c['text'], c)
            lt = LeaveLedger.objects.filter(employee_id=old.pk, kind='accrual').values_list('leave_type_id', flat=True).first()
            engine.post(old.pk, lt, _zt_today(), 'adjustment', 30, note='QA leave earned before the limit')
            c2 = leave_old(SG)
            check('B10714-01g once the leave before the limit is added (adjustment), the employee is no longer named',
                  c2 is not None and 'QA107151' not in (c2['text'] or ''), c2)
            apps.get_model('ZeoApps', 'CompanyOption').objects.update_or_create(
                key=leave_rules.START_KEY, defaults={'value': {'mode': 'import'}})
            c3 = leave_old(SG)
            check('B10714-01h no such warning when the balances are imported', c3 is not None and c3['ok'], c3)
            raise Rollback()
    except Rollback:
        pass
    import inspect
    s = inspect.getsource(SG.s_employees)
    check('B10714-01i the help of "How leave balances start" says "at most the last 5 years"', 'at most the last 5 years' in s)

# ------------------------------------------------------------------ B10714-02 / 03
t13 = open(os.path.join(HERE, 'qa13_1_107_14_test.py'), encoding='utf-8').read()
check('B10714-02 the QA 13 check finds the currency fix in the built app by its code', "built('function zCurFix')" not in t13 and "(?:AED|" in t13)
t1 = open(os.path.join(HERE, 'qa1_1_107_14_test.py'), encoding='utf-8').read()
check('B10714-03 the B10713-07 check expects the 5-year limit', 'FIRST_CATCH_UP' in t1)

print(f'{sum(1 for _, ok in R if ok)} / {len(R)} checks passed')
