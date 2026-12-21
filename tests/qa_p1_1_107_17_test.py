"""v1.107.17 – the Priority 1 blocks of the ZEO Books final QA list (1 build, 4 calculations, 5 data, 6 security) on 1.107.16:
each fault found, checked so it stays fixed. Every API call runs in a transaction that is rolled back, so the company is left as
it was – except the optional "users at the same moment" check, which saves job openings from 8 threads and deletes them after.
Run: ZEO_TEST_SCHEMA=<a company with employees, leave types, a loan type and payroll runs> python manage.py shell < tests/qa_p1_1_107_17_test.py
Optional: ZEO_TEST_USER=<username of an administrator of that company> (default: the first administrator found)
          ZEO_TEST_CONCURRENT=1 (8 job openings saved at the same moment – commits, then deletes them; use a test company)"""
import json
import os
import threading
import traceback

from django.apps import apps
from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.test import Client
from django_tenants.utils import schema_context

S = os.environ.get('ZEO_TEST_SCHEMA', '')
ok = bad = 0


def check(name, cond, extra=''):
    global ok, bad
    if cond:
        ok += 1
        print('  ok  ', name)
    else:
        bad += 1
        print('  FAIL', name, ' –', str(extra)[:400])


class Rollback(Exception):
    pass


# ---------------------------------------------------------------- code
import inspect
from zeo import module_helpers as MH
check('save_numbered and ServerSetFields in zeo.module_helpers', hasattr(MH, 'save_numbered') and hasattr(MH, 'ServerSetFields'))
src = open(os.path.join(os.getcwd(), 'RecruitmentManagement', 'models.py'), encoding='utf-8').read()
check('job opening, manpower requisition and offer numbered by save_numbered', src.count('save_numbered(self,') == 3)
from LearningManagement import models as LM
check('courses and sessions use the shared save_numbered', 'from zeo.module_helpers import save_numbered' in inspect.getsource(LM._save_numbered))
from calendars.serializer import LeaveRequestSerializer
from PayrollManagement.serializer import LoanApplicationSerializer, AdvanceSalaryRequestSerializer
_SSF = getattr(MH, 'ServerSetFields', None)
for ser in (LeaveRequestSerializer, LoanApplicationSerializer, AdvanceSalaryRequestSerializer):
    check(f'{ser.__name__}: status set by the server', _SSF is not None and issubclass(ser, _SSF) and 'status' in getattr(ser, 'server_set_on_create', ()))
check('new loan: EMI and balance worked out by the server', {'emi_amount', 'remaining_balance'} <= set(getattr(LoanApplicationSerializer, 'server_set_on_create', ())))
from PayrollManagement.views import PayrollRunViewSet
check('payroll run: delete refused when approved or paid', 'destroy' in PayrollRunViewSet.__dict__ and "('approved', 'paid')" in inspect.getsource(PayrollRunViewSet.destroy))
from ExpenseManagement import services as XS
check('expense: department checked (check_department)', hasattr(XS, 'check_department') and 'check_department' in inspect.getsource(XS.prepare_expense))
ar = json.load(open(os.path.join(os.getcwd(), 'i18n', 'packs', 'ar.json'), encoding='utf-8'))['terms']
for t in ('Choose a department of this company.',
          'The status changes by approving, rejecting, pausing or closing the request – not by editing it.',
          'This payroll run is {0} – it cannot be deleted. Undo the approval first (only a run that is not paid yet).'):
    check(f'Arabic: {t[:60]}', bool(ar.get(t)))


# ---------------------------------------------------------------- the company
def admin_user():
    from UserManagement.models import CustomUser
    u = os.environ.get('ZEO_TEST_USER')
    if u:
        return CustomUser.objects.get(username=u)
    from ZeoCloud.companyadmin import is_admin
    for x in CustomUser.objects.filter(tenants__schema_name=S, is_active=True).order_by('pk'):
        if is_admin(x.pk, S):
            return x
    return None


def call(tok, method, url, data=None, lang='en'):
    r = getattr(Client(), method)(f'{url}?schema={S}', data=json.dumps(data or {}, default=str), content_type='application/json',
                                  HTTP_AUTHORIZATION=tok, HTTP_X_LANGUAGE=lang)
    try:
        body = json.loads(r.content or b'{}')
    except ValueError:
        body = {'raw': r.content[:200]}
    return r.status_code, body


def rolled_back(fn):
    out = {}
    try:
        with transaction.atomic():
            out['v'] = fn()
            raise Rollback()
    except Rollback:
        pass
    except Exception:   # noqa: BLE001
        out['v'] = ('error', traceback.format_exc()[-500:])
    return out.get('v')


if not S:
    print('  (set ZEO_TEST_SCHEMA to run the checks on a company)')
else:
    if 'testserver' not in settings.ALLOWED_HOSTS:
        settings.ALLOWED_HOSTS = list(settings.ALLOWED_HOSTS) + ['testserver']
    from rest_framework_simplejwt.tokens import RefreshToken
    adm = admin_user()
    check('an administrator of the company', adm is not None)
    TOK = 'Bearer ' + str(RefreshToken.for_user(adm).access_token) if adm else ''
    with schema_context(S):
        E = apps.get_model('EmpManagement', 'emp_master')
        emp = E.objects.exclude(emp_branch_id=None).order_by('pk').first()
        LT = apps.get_model('calendars', 'leave_type')
        lt = (LT.objects.filter(name__icontains='annual', branch_id=emp.emp_branch_id_id).first() or LT.objects.filter(name__icontains='annual').first()) if emp else None
        LN = apps.get_model('PayrollManagement', 'LoanType').objects.order_by('pk').first()

        # -- block 5: job openings numbered one save at a time (a number typed by the user is kept)
        def jobs():
            JO = apps.get_model('RecruitmentManagement', 'JobOpening')
            a = JO(title='QA 1.107.17 a'); a.save()
            b = JO(title='QA 1.107.17 b'); b.save()
            c = JO(title='QA 1.107.17 c', job_code='QA-TYPED-17'); c.save()
            return a.job_code, b.job_code, c.job_code
        try:
            v = rolled_back(jobs)
            check('job openings: two in a row get two numbers, a typed one is kept',
                  isinstance(v, tuple) and v[0] != v[1] and v[0].startswith('JOB-') and v[2] == 'QA-TYPED-17', v)
        except Exception:   # noqa: BLE001
            check('job openings numbered', False, traceback.format_exc()[-300:])

        # -- block 4: an expense with a department that does not exist
        if emp is not None:
            X = apps.get_model('ExpenseManagement', 'Expense')
            ex = X.objects.filter(employee_id=emp.pk).order_by('-pk').first() or X.objects.order_by('-pk').first()
            if ex is not None:
                base = {'employee_id': ex.employee_id, 'category': ex.category_id, 'date': str(ex.date), 'amount': str(ex.amount),
                        'currency': ex.currency, 'description': 'QA 1.107.17'}
                r1 = rolled_back(lambda: call(TOK, 'post', '/expense/api/expenses/', {**base, 'department_id': -1}))
                r2 = rolled_back(lambda: call(TOK, 'post', '/expense/api/expenses/', {**base, 'department_id': 999999}))
                r3 = rolled_back(lambda: call(TOK, 'post', '/expense/api/expenses/', base))
                r4 = rolled_back(lambda: call(TOK, 'post', '/expense/api/expenses/', {**base, 'department_id': -1}, 'ar'))
                check('expense: department −1 refused', r1[0] == 400 and 'department' in json.dumps(r1[1]).lower(), r1)
                check('expense: department 999999 refused', r2[0] == 400, r2)
                check("expense: without a department → the employee's", r3[0] in (200, 201), r3)
                check('expense: the message in Arabic', r4[0] == 400 and 'اختر قسماً' in json.dumps(r4[1], ensure_ascii=False), r4)
                r5 = rolled_back(lambda: call(TOK, 'post', '/expense/api/cost-centers/', {'name': 'QA 1.107.17', 'code': 'QA17', 'department_id': -1}))
                check('cost centre: department −1 refused', r5[0] == 400 and 'department' in json.dumps(r5[1]).lower(), r5)
            else:
                print('  (no expense to copy – expense checks skipped)')

        # -- blocks 4 / 6: requests sent "approved", client EMI / balance / days
        if emp is not None and lt is not None:
            def leave_approved():
                st, b = call(TOK, 'post', '/calendars/api/emp-leave-request/', {'employee': emp.pk, 'leave_type': lt.pk, 'start_date': '2027-03-01',
                                                                                 'end_date': '2027-03-02', 'reason': 'QA 1.107.17', 'status': 'approved',
                                                                                 'applied_days': -3, 'approved_days': 9})
                o = apps.get_model('calendars', 'employee_leave_request').objects.filter(pk=b.get('id')).first()
                ch = call(TOK, 'patch', f'/calendars/api/emp-leave-request/{o.pk}/', {'status': 'rejected' if o and o.status == 'approved' else 'approved'}) if o else None
                same = call(TOK, 'patch', f'/calendars/api/emp-leave-request/{o.pk}/', {'status': o.status, 'reason': 'QA same'}) if o else None
                return st, o and (o.status, o.applied_days, o.number_of_days, o.approved_days), ch, same
            v = rolled_back(leave_approved)
            c0 = rolled_back(lambda: call(TOK, 'post', '/calendars/api/emp-leave-request/', {'employee': emp.pk, 'leave_type': lt.pk, 'start_date': '2027-03-01',
                                                                                          'end_date': '2027-03-02', 'reason': 'QA 1.107.17'})[1].get('status'))
            check('leave sent "approved" → as without a status (' + str(c0) + ')', v and v[0] == 201 and v[1] and v[1][0] == c0, (v, c0))
            check('leave days from the dates (−3 sent), approved days not from the client', v and v[1] and v[1][1] == v[1][2] and v[1][1] > 0 and (not v[1][3] or v[1][3] == v[1][2]), v)
            check('leave: editing the status refused, sending it back unchanged fine', v and v[2] and v[2][0] == 400 and v[3] and v[3][0] == 200, v)
        # a control request without a status gives what the company's approval setup does (waiting, or approved at once when no
        # approval level applies); a request sent "Approved" must give the same, and an edit may not change the status
        if emp is not None and LN is not None:
            LB = {'employee': emp.pk, 'loan_type': LN.pk, 'amount_requested': '3000.00', 'repayment_period': 6, 'consent': True}
            c0 = rolled_back(lambda: call(TOK, 'post', '/payroll/api/loan-application/', LB))
            c0 = c0[1].get('status') if c0 and isinstance(c0[1], dict) else c0
            def loan():
                st, b = call(TOK, 'post', '/payroll/api/loan-application/', {**LB, 'status': 'Approved', 'remaining_balance': -5, 'emi_amount': 9999})
                other = 'Rejected' if b.get('status') == 'Approved' else 'Approved'
                ch = call(TOK, 'patch', f'/payroll/api/loan-application/{b["id"]}/', {'status': other}) if b.get('id') else None
                return st, b.get('status'), b.get('remaining_balance'), b.get('emi_amount'), ch and ch[0], c0
            v = rolled_back(loan)
            v = v if isinstance(v, tuple) and len(v) == 6 else (0, v, None, None, None, None)
            check('loan sent "Approved" with balance −5 / EMI 9,999 → as without a status, 3,000.00, 500.00',
                  v and v[0] == 201 and v[1] == v[5] and v[2:4] == ('3000.00', '500.00'), v)
            check('loan: editing the status refused', v and v[4] == 400, v)
        if emp is not None:
            AB = {'employee': emp.pk, 'requested_amount': '500.00', 'instalments': 1, 'reason': 'QA 1.107.17'}
            c0 = rolled_back(lambda: call(TOK, 'post', '/payroll/api/advance-salary-request/', AB))
            c0 = c0[1].get('status') if c0 and isinstance(c0[1], dict) else c0
            def adv():
                st, b = call(TOK, 'post', '/payroll/api/advance-salary-request/', {**AB, 'status': 'Approved'})
                return st, b.get('status'), c0
            v = rolled_back(adv)
            v = v if isinstance(v, tuple) and len(v) == 3 else (0, v, None)
            check('advance sent "Approved" → as without a status', v and v[0] == 201 and v[1] == v[2], v)

        # -- block 5: an approved / paid payroll run is not deleted; a processed one is (Recalculate)
        R = apps.get_model('PayrollManagement', 'PayrollRun'); P = apps.get_model('PayrollManagement', 'Payslip')
        run = R.objects.order_by('-pk').first()
        if run is not None:
            for st, want in (('paid', 409), ('approved', 409), ('processed', 204)):
                def d(st=st):
                    R.objects.filter(pk=run.pk).update(status=st)
                    n = P.objects.filter(payroll_run_id=run.pk).count()
                    c = call(TOK, 'delete', f'/payroll/api/PayrollRun/{run.pk}/')
                    return c[0], n, P.objects.filter(payroll_run_id=run.pk).count(), R.objects.filter(pk=run.pk).exists()
                v = rolled_back(d)
                if want == 409:
                    check(f'payroll run {st}: delete refused, payslips kept', v and v[0] == 409 and v[1] == v[2] and v[3], v)
                else:
                    check(f'payroll run {st}: deleted as before (Recalculate)', v and v[0] == 204 and not v[3], v)
            v = rolled_back(lambda: (R.objects.filter(pk=run.pk).update(status='paid'), call(TOK, 'delete', f'/payroll/api/PayrollRun/{run.pk}/', lang='ar'))[1])
            check('payroll run: the message in Arabic', v and v[0] == 409 and 'لا يمكن حذفه' in json.dumps(v[1], ensure_ascii=False), v)

    # -- block 5: 8 users adding a job opening at the same moment (commits; the records are deleted after)
    if os.environ.get('ZEO_TEST_CONCURRENT') == '1':
        bar = threading.Barrier(8); got, errs = [], []

        def one(i):
            close_old_connections()
            try:
                with schema_context(S):
                    JO = apps.get_model('RecruitmentManagement', 'JobOpening')
                    with transaction.atomic():
                        o = JO(title=f'QA 1.107.17 concurrent {i}')
                        bar.wait()
                        o.save()
                        with connection.cursor() as cur:
                            cur.execute('SELECT pg_sleep(0.3)')   # the first save is still open while the others try
                    got.append((o.pk, o.job_code))
            except Exception as e:   # noqa: BLE001
                errs.append(f'{type(e).__name__}: {e}'[:200])
            finally:
                connection.close()
        ts = [threading.Thread(target=one, args=(i,)) for i in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        check('8 job openings at the same moment: all saved, 8 different numbers', len(got) == 8 and len({c for _, c in got}) == 8 and not errs, (got, errs))
        with schema_context(S):
            apps.get_model('RecruitmentManagement', 'JobOpening').objects.filter(pk__in=[p for p, _ in got]).delete()

print(f'qa_p1_1_107_17: {ok} ok, {bad} FAIL')
