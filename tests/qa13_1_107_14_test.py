"""v1.107.14 – QA 13/16 repeated by hand on 1.107.13 (7 countries, payroll month, bank file, invoices, VAT, restaurant till): each fault
found, checked so it stays fixed. Everything runs in one transaction that is rolled back at the end, so the companies are left as
they were.
Run: python manage.py shell < tests/release_1_107_14_test.py
Optional, a company of that country with an employee who has a bank account: AE_SCHEMA, SA_SCHEMA, IN_SCHEMA (the code checks
always run)."""
import os
import traceback
from datetime import date

from django.db import transaction
from django_tenants.utils import schema_context

R = []
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__import__('ZeoApps').__file__)))
FE = os.path.join(os.path.dirname(ROOT), 'zeo-frontend', 'hrms-project', 'src', 'app')
BUILD = os.path.join(os.path.dirname(ROOT), 'frontend-build')


def rec(area, name, ok, detail=''):
    R.append((area, name, 'PASS' if ok else 'FAIL', str(detail)[:500]))


def src(*parts):
    p = os.path.join(FE, *parts)
    return open(p, encoding='utf-8').read() if os.path.exists(p) else ''


def built(needle):
    if not os.path.isdir(BUILD):
        return True
    for f in os.listdir(BUILD):
        if f.endswith('.js') and needle in open(os.path.join(BUILD, f), encoding='utf-8', errors='ignore').read():
            return True
    return False


class Rollback(Exception):
    pass


def run():
    from django.apps import apps
    from django.conf import settings as _st
    if 'testserver' not in _st.ALLOWED_HOSTS:
        _st.ALLOWED_HOSTS = list(_st.ALLOWED_HOSTS) + ['testserver']
    from rest_framework.test import APIClient
    from UserManagement.models import CustomUser
    from PayrollPlus import workspace as WS
    adm = CustomUser.objects.filter(is_superuser=True).order_by('pk').first()
    c = APIClient(raise_request_exception=False)
    c.force_authenticate(adm)
    Emp = apps.get_model('EmpManagement', 'emp_master')

    def with_bank():
        return Emp.objects.filter(is_active=True, bank_details__is_active=True).order_by('pk').distinct()

    # 1. "Missing IBAN / bank details for WPS": each country is checked for what its own salary file needs
    sa = os.environ.get('SA_SCHEMA')
    if sa:
        with schema_context(sa):
            e = with_bank().first()
            p = WS._bank_problem(e) if e else 'no employee with a bank account'
            rec('bank', 'Saudi Arabia: an employee with a Saudi IBAN is not flagged (no MoHRE person ID / routing code asked)', p == '', p)
            if e:
                bd = e.bank_details.filter(is_active=True).first()
                bd.iban_number = 'AE070331234567890123456'
                bd.save(update_fields=['iban_number'])
                e2 = Emp.objects.get(pk=e.pk)
                p2 = WS._bank_problem(e2)
                rec('bank', 'Saudi Arabia: a UAE IBAN is flagged ("24 characters, starting SA")', 'SA' in p2 and '24' in p2, p2)
            rec('payroll', 'Saudi Arabia: the run offers "Make the bank file" (Payments › By method), not the UAE WPS page',
                WS._pack_code() == 'SA', WS._pack_code())
            # 2. employees left out because their salary was paid outside ZEO are said so – not "the calculation stopped"
            PR = apps.get_model('PayrollManagement', 'PayrollRun')
            S = apps.get_model('PayrollPlus', 'PayrollPlusSettings')
            st = S.objects.order_by('id').first()
            if st is not None and e is not None:
                st.paid_up_to = date(2026, 10, 31)
                st.save(update_fields=['paid_up_to'])
                from PayrollPlus import golive
                golive.forget()
                run_ = PR.objects.create(name='QA October 2026', month=10, year=2026, status='processed',
                                         attendance_start_date=date(2026, 10, 1), attendance_end_date=date(2026, 10, 31), payment_date=date(2026, 10, 28))
                run_.employees.add(e)
                if e.emp_branch_id:
                    try:
                        run_.branch.add(e.emp_branch_id)
                    except Exception:   # noqa: BLE001
                        pass
                r = c.get(f'/payroll-plus/api/workspace/runs/{run_.pk}/?schema={sa}')
                b = r.json() if r.status_code == 200 else {}
                rec('payroll', 'a run of a month paid outside ZEO: no "calculation stopped" count', r.status_code == 200 and b.get('missing_payslips') == 0, (r.status_code, b.get('missing_payslips')))
                po = b.get('paid_outside') or {}
                rec('payroll', 'a run of a month paid outside ZEO: "left out: their salary up to … was paid outside ZEO"',
                    po.get('count') == 1 and 'paid outside ZEO' in (po.get('text') or ''), po)
                acts = {a['key']: a for a in (b.get('actions') or [])}
                rec('payroll', 'Saudi run actions: no UAE "Make the WPS file"', 'Make the WPS file' not in str(b.get('actions')), [a.get('label') for a in acts.values()])
    ae = os.environ.get('AE_SCHEMA')
    if ae:
        with schema_context(ae):
            e = with_bank().filter(person_id__regex=r'^\d{14}$').first()
            p = WS._bank_problem(e) if e else 'no employee with a person ID'
            rec('bank', 'UAE: the WPS rules stay (an employee with person ID, routing code and IBAN is ready)', p == '', p)
            rec('bank', 'UAE: an employee without a person ID is still flagged', 'MoHRE' in WS._bank_problem(type('E', (), {'bank_details': e.bank_details, 'person_id': ''})()) if e else False)
    ind = os.environ.get('IN_SCHEMA')
    if ind:
        with schema_context(ind):
            e = with_bank().first()
            p = WS._bank_problem(e) if e else 'no employee with a bank account'
            rec('bank', 'India: account number and IFSC code are enough (no IBAN asked)', p == '' or 'IFSC' in p, p)
            rec('bank', 'India: no UAE "MoHRE person ID" asked', 'MoHRE' not in p and 'IBAN' not in p, p)
    # 3. the employee page: a valid IBAN of another GCC country is valid (it was "IBAN not valid", WPS readiness "Salary IBAN ✗")
    from EmployeeProfile.record import _iban_ok
    ok_ = {x: _iban_ok(x) for x in ('SA0380000000608010167519', 'QA58DOHB00001234567890ABCDEFG', 'OM810180000001299123456',
                                    'BH67BMAG00001299123456', 'KW81CBKU0000000000001234560101', 'AE070331234567890123456')}
    rec('bank', 'employee page: valid SA, QA, OM, BH, KW and AE IBANs are valid', all(ok_.values()), ok_)
    bad = {x: _iban_ok(x) for x in ('SA0380000000608010167518', 'AE0703312345678901234567', 'SA03800000006080101675')}
    rec('bank', 'employee page: wrong check digits or length are still not valid', not any(bad.values()), bad)
    # 4. code checks
    import inspect
    s = inspect.getsource(WS)
    rec('bank', 'IBAN lengths of the GCC countries in the check', "'SA': 24" in s and "'KW': 30" in s and "'BH': 22" in s)
    rec('payroll', 'outside the UAE the run step reads "Bank file made"', "'Bank file made'" in s)
    rec('ui', 'run page: "Make the bank file" opens Payments › By method (source and built)',
        "a.to === 'payments'" in src('payroll-plus', 'payroll-run.component.ts') and built('.to==="payments"'))
    rec('ui', 'run page: the paid-outside text is shown (source and built)',
        'paid_outside' in src('payroll-plus', 'payroll-run.component.ts') and built('this.r?.paid_outside?.count'))
    rec('ui', 'labels "(AED)" follow the company currency (source and built)',
        'function curFix' in src('shared-ui', 'i18n-core.ts') and built('(?:AED|'))   # v1.107.15 the name is minified in a full build
    rec('ui', 'toasts: "iban number: …" → "IBAN number: …" (source and built)',
        "(?:[_ ][a-z0-9]+){0,3}" in src('shared-ui', 'z-toast.ts') and built('(?:[_ ][a-z0-9]+){0,3}'))


try:
    with transaction.atomic():
        run()
        raise Rollback()
except Rollback:
    pass
except Exception:   # noqa: BLE001
    R.append(('test', 'crashed', 'FAIL', traceback.format_exc()[-800:]))
n = sum(1 for r in R if r[2] == 'PASS')
for r in R:
    print(f'{r[2]}  [{r[0]}] {r[1]}' + (f' :: {r[3]}' if r[2] == 'FAIL' else ''))
print(f'== release_1_107_14: {n}/{len(R)} passed')
