"""v1.106.16 QA 16/16 – ZEO Cloud plan limits on a real install: users, companies and employees of an account on the Standard plan
(5 users, 1 company, 50 employees). Runs in one transaction that is rolled back.

    ZEO_TEST_SCHEMA=<company schema> ZEO_TEST_SCHEMA2=<another company schema> python manage.py shell < tests/qa16_limits_test.py
"""
import os
import traceback

from django.db import transaction
from django.test import override_settings

A = os.environ.get('ZEO_TEST_SCHEMA', 'qa1')
B = os.environ.get('ZEO_TEST_SCHEMA2', 'qa2')
R = []


def rec(name, ok, detail=''):
    R.append((name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


class Rollback(Exception):
    pass


try:
    with override_settings(ZEO_CLOUD=True), transaction.atomic():
        from django.core.cache import cache
        from UserManagement.models import CustomUser, company as Company
        from ZeoCloud import services as CS
        from ZeoCloud.models import Account, AccountCompany, Plan
        CS.ensure_plans() if hasattr(CS, 'ensure_plans') else None
        plan = Plan.objects.filter(code='standard').first()
        if plan is None:
            plan = Plan.objects.create(code='standard', name='Standard', order=1, included_companies=1, max_companies=1, extra_companies=False,
                                       max_employees=50, max_users=5)
        acc = Account.objects.create(name='QA limits account', owner_email='owner@qa.test', plan=plan, state='active')
        ca = Company.objects.get(schema_name=A)
        AccountCompany.objects.filter(company=ca).delete()
        AccountCompany.objects.create(company=ca, account=acc)
        cache.clear()
        lim = acc.limit('max_users')
        rec('plan user limit read', lim == plan.max_users, lim)
        # fill the account up to its user limit, then one more
        have = CS.users_of(acc).count()
        made = []
        for i in range(max(0, lim - have)):
            u = CustomUser.objects.create_user(username=f'qa_lim_{i}', email=f'qa_lim_{i}@qa.test', password='x-Qa-2026-long')
            u.tenants.add(ca)
            made.append(u)
        rec('users up to the limit can be added', CS.users_of(acc).count() == lim, f'{CS.users_of(acc).count()} of {lim}')
        extra = CustomUser.objects.create_user(username='qa_lim_extra', email='qa_lim_extra@qa.test', password='x-Qa-2026-long')
        try:
            with transaction.atomic():
                extra.tenants.add(ca)
            rec('one user more is refused', False, 'was added')
        except Exception as ex:   # noqa: BLE001
            rec('one user more is refused', 'limit' in str(ex).lower(), ex)
        ess = CustomUser.objects.create_user(username='qa_lim_ess', email='qa_lim_ess@qa.test', password='x-Qa-2026-long')
        ess.is_ess = True
        ess.save()
        try:
            with transaction.atomic():
                ess.tenants.add(ca)
            rec('a self-service employee login does not count', True)
        except Exception as ex:   # noqa: BLE001
            rec('a self-service employee login does not count', False, ex)
        # companies
        ok, extra_co, msg = CS.check_company_add(acc)
        rec('one company more than the plan is refused', ok is False, msg)
        plan.max_companies, plan.extra_companies, plan.included_companies = 3, True, 1
        plan.save()
        cache.clear()
        ok, extra_co, msg = CS.check_company_add(acc)
        rec('a plan with extra companies allows one more as an extra company', ok and extra_co, msg)
        # employees
        try:
            from EmpManagement.models import emp_master
            from django_tenants.utils import schema_context
            with schema_context(A):
                n = emp_master.objects.count()
            acc.max_employees = n
            acc.save()
            cache.clear()
            try:
                CS.check_employee_add(A)
                rec('employee limit: one more employee is refused', False, f'allowed with {n} of {n}')
            except CS.LimitError as ex:
                rec('employee limit: one more employee is refused', True, ex)
            try:   # through the employee master itself
                with transaction.atomic(), schema_context(A):
                    from OrganisationManager.models import brnch_mstr
                    from datetime import date
                    emp_master.objects.create(emp_code='QALIM1', emp_first_name='Limit', emp_last_name='Test', emp_branch_id=brnch_mstr.objects.first(),
                                              emp_joined_date=date.today())
                rec('employee limit: the employee master refuses it too', False, 'saved')
            except Exception as ex:   # noqa: BLE001
                rec('employee limit: the employee master refuses it too', 'limit' in str(ex).lower(), str(ex)[:200])
        except Exception:   # noqa: BLE001
            rec('employee limit: one more employee is refused', False, traceback.format_exc()[-300:])
        raise Rollback()
except Rollback:
    pass
except Exception:
    rec('script crashed', False, traceback.format_exc()[-900:])

for r in R:
    print(' | '.join(r))
print('FAIL:', sum(1 for r in R if r[1] == 'FAIL'), 'of', len(R))
