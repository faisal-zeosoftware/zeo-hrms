"""v1.107.10 QA 19 – regression tests for the bugs found when 1.107.9 was installed fresh and used by hand, screen by screen
(a new company set up with the setup guide, employees entered one by one, self-service requests, approvals, payroll, WPS,
a leaver, a customer invoice and receipt).

Run on a TEST database and a TEST company (never a live one; everything is rolled back):
    ZEO_TEST_SCHEMA=<schema> python manage.py shell < tests/qa19_manual_test.py

B-01  "Send sign-in links" (setup step 12) said "4 sign-in links sent" while a new company's e-mails are off – none was sent.
B-02  "Send a test e-mail" said "Test e-mail sent" and the step passed while the company's e-mails were off.
P-01  Days before the company started recording attendance were absences: the trial payroll took 7 days' pay off the first employee.
G-01  Before Go live, Recalculate of the trial payroll run was refused (409 "Finish the setup first").
N-02  A branch code changed after the branch was made (Head Office → SHJ) kept the old code in the HR document numbers (ZEO-LEA-0001).
P-02  An employee saw (and the mobile app announced) the payslip of a run still "Calculated – to be checked" (payslips without
      approval levels are approved when calculated).
L-01  Going live credited leave from the joining dates and closed 2024 / 2025 with encashment requests in money (AED 15,300 waiting
      for approval in a company of five).
A-01  A customer invoice line took a purchase tax (IM Imported goods 5 %): saved and postable with VAT 0.00.
Frontend (checked in the browser, see the test register): N-01 retry of 429 answers, UI-01 quick-create in the manager list,
P-03 the month of a new payroll run.
"""
import datetime as dt
import inspect
import os
from decimal import Decimal
from unittest import mock

from django.apps import apps
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA') or os.environ.get('SCHEMA') or 'qa1'
R = []


def check(ref, name, ok, detail=''):
    R.append((ref, name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


def blocked(ref, name, why):
    R.append((ref, name, 'BLOCKED', str(why)[:300]))


class _Rollback(Exception):
    pass


M = apps.get_model
LOCMEM = 'django.core.mail.backends.locmem.EmailBackend'


def mail_off(on=False):
    from zeo import mailguard
    O = M('ZeoApps', 'CompanyOption')
    O.objects.update_or_create(key='company_email', defaults={'value': {'on': on}})
    mailguard.forget()


def an_employee():
    E = M('EmpManagement', 'emp_master')
    e = E.objects.filter(is_active=True).order_by('pk').first()
    if e is None:
        raise RuntimeError('the test company has no employee')
    return e


def a_user(name):
    U = __import__('django.contrib.auth', fromlist=['get_user_model']).get_user_model()
    u = U.objects.filter(username=name).first()
    if u is None:
        u = U.objects.create_user(username=name, email=f'{name}@qa19.test', password='Qa19-Test-2026!x')
    return u


# ---------------------------------------------------------------- B-01 sign-in links are essential mail
with schema_context(SCHEMA):
    try:
        from django.core import mail
        with override_settings(ZEO_REAL_EMAIL_BACKEND=LOCMEM):
            with transaction.atomic():
                mail_off(False)
                from zeo.mailguard import is_mail_off
                off = is_mail_off()
                from ZeoAdmin import invites
                u = a_user('qa19_invitee')
                mail.outbox = []
                sent = invites.send(u, an_employee(), None, 'https://hr.example.test')
                got = [m for m in mail.outbox if '/set-password?t=' in m.body]   # to the employee's or the user's address
                check('B-01', 'sign-in link is sent while the company e-mails are off', off and bool(sent) and len(got) == 1
                      and '/set-password?t=' in got[0].body, (off, sent, len(got)))
                raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('B-01', 'sign-in link is sent while the company e-mails are off', False, repr(e))
    finally:
        __import__('zeo.mailguard', fromlist=['forget']).forget()

# ---------------------------------------------------------------- B-02 the test e-mail says when e-mail is off
with schema_context(SCHEMA):
    try:
        from django.core import mail
        from ZeoAdmin import setup_guide as SG
        with override_settings(ZEO_REAL_EMAIL_BACKEND=LOCMEM):
            with transaction.atomic():
                mail_off(False)
                mail.outbox = []
                # 1.107.12 (README-UPDATE 262.2): the test e-mail tests the mail server – it goes as essential mail while the company's
                # e-mails are off, and the answer says they are off (QA 1's fix kept; it was refused in this team's 1.107.10)
                try:
                    msg = SG.act_test_mail({'test_to': 'hr@qa19.test'}, a_user('qa19_hr'))
                except SG.GuideError as g:
                    msg = 'refused: ' + str(g)
                check('B-02', 'test e-mail sent while e-mails are off, and the answer says they are off', 'switched off' in msg and len(mail.outbox) == 1, (msg, len(mail.outbox)))
                mail_off(True)
                mail.outbox = []
                try:
                    SG.act_test_mail({'test_to': 'hr@qa19.test'}, a_user('qa19_hr'))
                    err = ''
                except SG.GuideError as g:
                    err = str(g)
                check('B-02', 'test e-mail sent once e-mails are on', not err and len(mail.outbox) == 1, (err, len(mail.outbox)))
                raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('B-02', 'test e-mail and the e-mail switch', False, repr(e))
    finally:
        __import__('zeo.mailguard', fromlist=['forget']).forget()

# ---------------------------------------------------------------- P-01 no absence before attendance was recorded
with schema_context(SCHEMA):
    try:
        from AttendancePlus import engine as AE
        with transaction.atomic():
            O = M('ZeoApps', 'CompanyOption')
            at = timezone.now() - dt.timedelta(days=2)
            O.objects.update_or_create(key=AE.RECORDED_KEY, defaults={'value': {'recorded': True, 'at': at.isoformat(), 'by': 'qa19'}})
            AE._since_cache.clear()
            since = AE.recording_since()
            rule = mock.Mock(mark_absent_if_no_punch=True, exempt_manual_source=False, exempt_category_ids=[], exempt_employee_ids=[])
            emp = an_employee()
            with mock.patch.object(AE, 'attendance_recorded', return_value=True):
                before = AE._absence_exempt(emp, rule, since - dt.timedelta(days=5))
                after = AE._absence_exempt(emp, rule, since + dt.timedelta(days=1))
            check('P-01', 'a day before "We record attendance" is not an absence; a day after can be', before is True and after is not True,
                  (since, before, after))
            raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('P-01', 'absence only from the day attendance is recorded', False, repr(e))
    finally:
        try:
            AE._since_cache.clear()
        except Exception:   # noqa: BLE001
            pass

# ---------------------------------------------------------------- G-01 Recalculate of the trial run before Go live
with schema_context(SCHEMA):
    try:
        from ZeoAdmin import setup_gate as G
        PR = M('PayrollManagement', 'PayrollRun')
        with transaction.atomic():
            r1 = PR.objects.create(name='QA19 trial', month=12, year=2026, status='processed', payment_date=dt.date(2026, 12, 28))
            r2 = PR.objects.create(name='QA19 approved', month=11, year=2026, status='approved', payment_date=dt.date(2026, 11, 28))
            rq = lambda path: mock.Mock(method='POST', path=path, body=b'{}')   # noqa: E731
            with mock.patch.object(G, 'state', return_value={'open': [('golive', None)]}):
                ok1 = G.trial_allowed(rq(f'/payroll-plus/api/workspace/runs/{r1.pk}/recalculate/'))
                ok2 = G.trial_allowed(rq(f'/payroll-plus/api/workspace/runs/{r2.pk}/recalculate/'))
            with mock.patch.object(G, 'state', return_value={'open': [('company', None), ('golive', None)]}):
                ok3 = G.trial_allowed(rq(f'/payroll-plus/api/workspace/runs/{r1.pk}/recalculate/'))
            check('G-01', 'before Go live the trial run can be calculated again; an approved run or an earlier step cannot',
                  ok1 is True and ok2 is False and ok3 is False, (ok1, ok2, ok3))
            raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('G-01', 'Recalculate of the trial run', False, repr(e))

# ---------------------------------------------------------------- N-02 branch code change moves the unused prefixes
with schema_context(SCHEMA):
    try:
        from OrganisationManager.signals import DocumentNumbering as DN, brnch_mstr as BR
        with transaction.atomic():
            b = BR.objects.create(branch_name='QA19 Provisional', branch_code='PRV')
            rows = list(DN.objects.filter(branch_id=b))
            if not rows:
                blocked('N-02', 'branch code change moves the document prefixes', 'a new branch got no HR document numbering')
                raise _Rollback
            used = rows[0]
            used.current_number = 3
            used.save(update_fields=['current_number'])
            b.branch_code = 'SHQ'
            b.save()
            after = {d.pk: d.prefix for d in DN.objects.filter(branch_id=b)}
            moved = [p for k, p in after.items() if k != used.pk]
            check('N-02', 'unused prefixes follow the new branch code; a used counter keeps its prefix',
                  moved and all(p.startswith('SHQ-') for p in moved) and after[used.pk].startswith('PRV-'),
                  (len(moved), sorted(set(p.split('-')[0] for p in moved)), after[used.pk]))
            raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('N-02', 'branch code change moves the document prefixes', False, repr(e))

# ---------------------------------------------------------------- P-02 payslips visible only for an approved run
with schema_context(SCHEMA):
    try:
        from SelfService import services as SS
        from ZeoMobile import signals as MS
        PR, PS = M('PayrollManagement', 'PayrollRun'), M('PayrollManagement', 'Payslip')
        with transaction.atomic():
            emp = an_employee()
            if not emp.users_id:
                emp.users = a_user('qa19_employee')
                emp.save(update_fields=['users'])
            run = PR.objects.create(name='QA19 run', month=10, year=2026, status='processed', payment_date=dt.date(2026, 10, 28))
            pushed = []
            with mock.patch.object(MS, '_push', side_effect=lambda *a, **k: pushed.append(a)):
                slip = PS.objects.create(payroll_run=run, employee=emp, total_working_days=30, days_worked=30)
                PS.objects.filter(pk=slip.pk).update(status='Approved')
                slip.refresh_from_db()
                slip._zeo_old_status = 'pending'
                MS.payslip_saved(PS, slip, False)
                seen_before = SS.my_payslips(emp).filter(pk=slip.pk).exists()
                pushed_before = len(pushed)
                run.status = 'approved'
                run.save()
                seen_after = SS.my_payslips(emp).filter(pk=slip.pk).exists()
                pushed_after = len(pushed)
            check('P-02', 'payslip of a run to be checked is hidden from the employee; shown once the run is approved',
                  not seen_before and seen_after, (seen_before, seen_after))
            check('P-02', 'mobile "payslip ready" only when the run is approved', pushed_before == 0 and pushed_after == 1,
                  (pushed_before, pushed_after))
            from AskZeo import scope as AZ
            check('P-02', 'Ask ZEO and the payslip API use the same rule',
                  'released_q' in inspect.getsource(AZ) and 'released_q' in inspect.getsource(__import__('PayrollManagement.views', fromlist=['x'])),
                  '')
            raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('P-02', 'payslips visible only for an approved run', False, repr(e))

# ---------------------------------------------------------------- L-01 no encashment for the made-up years
with schema_context(SCHEMA):
    try:
        from LeavePolicy import engine as LE
        from LeavePolicy import leave_rules as LR
        _, Line, _, _ = LE._models()
        line = Line.objects.filter(accrual__in=('monthly', 'yearly')).order_by('pk').first()
        if line is None:
            blocked('L-01', 'go-live catch-up raises no encashment', 'the test company has no accruing leave line')
        else:
            line.excess_action, line.carry_forward_max = 'encash', Decimal('5')
            emp = an_employee()
            with mock.patch.object(LE, 'balance_on', return_value=20.0), mock.patch.object(LE, 'cf_limit', return_value=5.0), \
                    mock.patch.object(LE, 'encash_room', return_value=None):
                normal = LE.close_line(emp, line, dt.date(2025, 12, 31), preview=True)
                with LE.catching_up():
                    past = LE.close_line(emp, line, dt.date(2025, 12, 31), preview=True)
            check('L-01', 'a year closed on the 1st is encashed as the policy says; one closed by the go-live catch-up is not',
                  normal and normal['action'] == 'encash' and normal['encash'] == 15 and past and past['action'] == 'lapse' and past['encash'] == 0,
                  (normal and (normal['action'], normal['encash']), past and (past['action'], past['encash'])))
            check('L-01', 'the catch-up runs its accruals and year ends inside catching_up()', inspect.getsource(LR.catch_up).count('catching_up') >= 2, '')
    except Exception as e:   # noqa: BLE001
        check('L-01', 'go-live catch-up raises no encashment', False, repr(e))

# ---------------------------------------------------------------- A-01 tax of the right side on invoice lines
with schema_context(SCHEMA):
    try:
        from ZeoLedger.models import Document, DocumentLine, Tax
        from ZeoLedger import services as S
        from ZeoLedger import app as LA
        from zeo.appkit.engine import AppError
        sale_tax, buy_tax = Tax.objects.filter(use='sale', rate__gt=0).first(), Tax.objects.filter(use='purchase', rate__gt=0).first()
        Partner = Document._meta.get_field('partner').related_model
        if not (sale_tax and buy_tax):
            blocked('A-01', 'sales document refuses a purchase tax', 'no VAT codes in the test company (accounting not set up)')
        else:
            with transaction.atomic():
                p = Partner.objects.create(name='QA19 Customer LLC')
                d = Document.objects.create(kind='invoice', partner=p, date=timezone.localdate())
                bad = DocumentLine(doc=d, description='QA19 service', qty=1, price=Decimal('100'), tax=buy_tax)
                try:
                    LA.dline_check(bad, None, None)
                    refused = ''
                except AppError as e:
                    refused = str(e)
                check('A-01', 'a purchase tax on a customer invoice line is refused with the reason', 'purchase tax' in refused, refused)
                good = DocumentLine(doc=d, description='QA19 service', qty=1, price=Decimal('100'), tax=sale_tax)
                LA.dline_check(good, None, None)
                good.save()
                DocumentLine.objects.create(doc=d, description='QA19 old line', qty=1, price=Decimal('50'), tax=buy_tax, account=good.account)
                try:
                    S.post_doc(d, a_user('qa19_acc'))
                    post_err = ''
                except S.LedgerError as e:
                    post_err = str(getattr(e, 'message', e))
                check('A-01', 'a document holding a line with a purchase tax is not posted', 'purchase tax' in post_err, post_err)
                b = Document.objects.create(kind='bill', partner=p, date=timezone.localdate())
                try:
                    LA.dline_check(DocumentLine(doc=b, description='QA19 goods', qty=1, price=Decimal('100'), tax=sale_tax), None, None)
                    r2 = ''
                except AppError as e:
                    r2 = str(e)
                check('A-01', 'a sales tax on a supplier bill line is refused', 'sales tax' in r2, r2)
                raise _Rollback
    except _Rollback:
        pass
    except Exception as e:   # noqa: BLE001
        check('A-01', 'tax of the right side on document lines', False, repr(e))

n_fail = sum(1 for r in R if r[2] == 'FAIL')
n_block = sum(1 for r in R if r[2] == 'BLOCKED')
for r in R:
    print(' | '.join(str(x) for x in r))
print(f'{len(R) - n_fail - n_block} passed, {n_fail} failed, {n_block} blocked of {len(R)}')
