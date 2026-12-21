"""1.107.10 – checks of the fixes from the manual-entry QA of 1.107.9 (everything is rolled back):

    ZEO_TEST_SCHEMA=<company that went live with "Calculate from the joining date"> python manage.py shell < tests/release_1_107_10_test.py

B1079-04 Go live with "Calculate from the joining date": the catch-up closes the leave years before ZEO without encashment requests
         (the days above the carry-forward limit leave the balance with a note); a year that ends after Go live still asks for its
         encashment as the policy says.
B1079-03 The setup guide's test e-mail goes while the company's e-mails are switched off, and the step says that the others wait;
         a neutralized test copy says that nothing was sent.
B1079-01 deploy/nginx-zeo.conf: at least 64 requests of one company at the same moment (one sign-in opens about 20 at once).
B1079-02 setup_zeo prints what each request kind really is (approval_defaults.summary).
B1079-05 An expense receipt (/media/) opens for the employee of the expense and HR, not for another employee.
B1079-06 Setup guide › Approvals has "Expense reports": the choice sets the approval roles of the expense policies.
B1079-07 A request is readable by the users its approval rows name; the employee master is not widened.
B1079-09 The rejection reasons are listed for any user of the company; adding one still needs the right.
B1079-10 The setup guide's Users step names the HR users who see only their own branch.
B1079-12 An employee sees a payslip only when its payroll run is approved or paid.
B1079-13 A final settlement posted before it is paid is dated the earlier of the last working day and today.
B1079-14 POS: a cashier cannot sell an item at 0.00 without a supervisor.
"""
import os
import re
from datetime import date, timedelta

from django.db import transaction
from django_tenants.utils import schema_context

S = os.environ.get('ZEO_TEST_SCHEMA') or 'alnoortradingllc'
R = []


def check(name, ok, info=''):
    R.append((name, bool(ok), str(info)[:300]))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  -> {str(info)[:300]}'))


class Rollback(Exception):
    pass


with schema_context(S):
    try:
        with transaction.atomic():
            from django.apps import apps
            from django.utils import timezone
            from LeavePolicy import engine
            from LeavePolicy.leave_rules import catch_up, leave_start_mode, set_leave_start_mode
            from LeavePolicy.models import LeaveLedger
            LE = apps.get_model('PayrollManagement', 'LeaveEncashment')
            G = apps.get_model('ZeoAdmin', 'SetupGuide').get()
            B = apps.get_model('calendars', 'emp_leave_balance')
            # the company as it was just before Go live: no leave credited, no encashment requests
            LeaveLedger.objects.all().delete()
            LE.objects.all().delete()
            B.objects.update(balance=0)
            set_leave_start_mode('joining')
            G.live_at = timezone.now()
            G.save(update_fields=['live_at'])
            live = engine.zeo_live_date()
            check('B1079-04a the live date is read in the company time', live == date.today() or abs((live - date.today()).days) <= 1, live)
            cu = catch_up()
            check('B1079-04b the catch-up credited the months since the earliest joining date', len(cu['months']) >= 12, cu['months'][:3])
            n = LE.objects.count()
            check('B1079-04c no encashment request for a leave year that ended before Go live', n == 0,
                  list(LE.objects.values_list('employee__emp_code', 'encashment_days', 'remarks')[:5]))
            notes = list(LeaveLedger.objects.filter(kind='lapsed', note__startswith='Leave year before ZEO').values_list('days', flat=True))
            check('B1079-04d the days above the carry-forward limit of those years left the balance with the note', len(notes) > 0, notes[:5])
            # every balance equals its ledger (nothing kept for an encashment that is never made)
            check('B1079-04e every leave balance equals the sum of its ledger lines', not engine.ledger_mismatches(), engine.ledger_mismatches()[:5])
            # a year end after Go live: the policy's encashment still happens
            G.live_at = timezone.now() - timedelta(days=3 * 366)
            G.save(update_fields=['live_at'])
            LeaveLedger.objects.all().delete()
            LE.objects.all().delete()
            B.objects.update(balance=0)
            catch_up()
            check('B1079-04f with Go live three years ago those year ends are ZEO years: the policy asks for the encashment again',
                  LE.objects.filter(remarks__startswith='Leave year end').exists() or not LeaveLedger.objects.filter(kind='lapsed').exists(),
                  list(LeaveLedger.objects.filter(kind='lapsed').values_list('note', flat=True)[:3]))
            raise Rollback()
    except Rollback:
        pass

# ------------------------------------------------------------------ B1079-03 test e-mail
with schema_context(S):
    try:
        with transaction.atomic():
            from django.core import mail
            from django.test.utils import override_settings
            from ZeoApps.models import CompanyOption
            from zeo import mailguard
            from ZeoAdmin.setup_guide import act_test_mail
            from UserManagement.models import CustomUser
            CompanyOption.objects.update_or_create(key='company_email', defaults={'value': {'on': False}})
            mailguard.forget(S)
            if mailguard.is_neutralized():   # a neutralized test copy: nothing is sent, and the step says so
                from ZeoAdmin.setup_guide import GuideError
                try:
                    act_test_mail({'test_to': 'qa@example.com'}, CustomUser.objects.filter(is_superuser=True).first())
                    said = 'sent'
                except GuideError as e:
                    said = str(e)
                check('B1079-03c a neutralized company does not report the test e-mail as sent', 'neutralized' in said, said)
                raise Rollback()
            with override_settings(ZEO_REAL_EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
                mail.outbox = []
                msg = act_test_mail({'test_to': 'qa@example.com'}, CustomUser.objects.filter(is_superuser=True).first())
                sent = [m for m in getattr(mail, 'outbox', []) if 'qa@example.com' in m.to]
            check('B1079-03a the test e-mail goes while the company e-mails are switched off', len(sent) == 1, (msg, len(getattr(mail, 'outbox', []))))
            check('B1079-03b the step says the other e-mails are switched off', 'switched off' in msg, msg)
            mailguard.forget(S)
            raise Rollback()
    except Rollback:
        pass

# ------------------------------------------------------------------ B1079-01 nginx
conf = os.path.join(os.path.dirname(os.getcwd()), 'deploy', 'nginx-zeo.conf')
if os.path.exists(conf):
    m = re.search(r'^\s*limit_conn\s+zeo_company_conn\s+(\d+);', open(conf).read(), re.M)
    # v1.107.14 (QA20): 1.107.12 merged another patch that removed the per-company connection limit altogether (262.x: "delete the
    # line limit_conn zeo_company_conn"), which also lets 64 requests through – the expectation is unchanged, the check now reads both
    check('B1079-01 nginx: one company may have 64 or more requests at the same moment', m is None or int(m.group(1)) >= 64,
          m.group(1) if m else 'no per-company connection limit')
else:
    print('SKIP B1079-01 (deploy/nginx-zeo.conf not next to zeo-hrms)')

# ------------------------------------------------------------------ B1079-02 / 06 / 07 / 09 / 10 / 12 / 13 / 14 / 05
with schema_context(S):
    try:
        with transaction.atomic():
            from django.apps import apps
            from ZeoAdmin import approval_defaults as AD
            # B1079-06
            EP = apps.get_model('ExpenseManagement', 'ExpensePolicy')
            if not EP.objects.exists():
                EP.objects.create(name='QA policy', is_default=True, approval_roles=['none'])
            EP.objects.update(approval_roles=['none'])
            AD.apply_choices({'Expense reports': 'reporting_manager'})
            check('B1079-06a "Reporting manager" for expense reports sets the policies', set(map(tuple, EP.objects.values_list('approval_roles', flat=True))) == {('reporting_manager',)},
                  list(EP.objects.values_list('approval_roles', flat=True)))
            check('B1079-06b the request kinds of the setup guide include expense reports', 'Expense reports' in [l for l, _w, _e in AD.all_choices()])
            from ZeoAdmin.setup_guide import _chain_fields
            check('B1079-06c step 10 shows a choice for expense reports', any('Expense reports' in str(f) for f in _chain_fields()))
            AD.apply_choices({'Expense reports': 'no_approval'})
            check('B1079-06d "No approval" sets ["none"]', set(map(tuple, EP.objects.values_list('approval_roles', flat=True))) == {('none',)})
            # B1079-02
            sm = AD.summary()
            check('B1079-02 setup_zeo summary names each request kind with its real kind', sm and all(': ' in x for x in sm), sm[:3])
            # B1079-07
            from AccessControl.access import approver_paths
            AR = apps.get_model('OrganisationManager', 'AssetRequest')
            Emp = apps.get_model('EmpManagement', 'emp_master')
            check('B1079-07a asset requests are readable by their approvers', any(x.endswith('__approver') for x in approver_paths(AR)), approver_paths(AR))
            check('B1079-07b the employee master is not widened by approval rows', approver_paths(Emp) == [], approver_paths(Emp))
            # B1079-09
            from calendars.permissions import LvRejectionReasonPermission

            class _U:
                is_authenticated, is_superuser, pk, id = True, False, -1, -1

            class _Rq:
                user = _U()

            class _V:
                action = 'list'
            perm = LvRejectionReasonPermission()
            ok_list = perm.has_permission(_Rq(), _V())
            _V.action = 'create'
            try:
                ok_add = perm.has_permission(_Rq(), _V())
            except Exception:
                ok_add = False
            check('B1079-09 any user lists the rejection reasons; adding one needs the right', ok_list and not ok_add, (ok_list, ok_add))
            # B1079-12
            from PayrollManagement.released import released_q
            PS = apps.get_model('PayrollManagement', 'Payslip')
            PR = apps.get_model('PayrollManagement', 'PayrollRun')
            p1 = PS.objects.filter(payroll_run__isnull=False, status__in=('Approved', 'approved')).select_related('payroll_run').first()
            if p1:
                PR.objects.filter(pk=p1.payroll_run_id).update(status='processed')
                hidden = not PS.objects.filter(released_q(), pk=p1.pk).exists()
                PR.objects.filter(pk=p1.payroll_run_id).update(status='approved')
                shown = PS.objects.filter(released_q(), pk=p1.pk).exists()
                from SelfService.services import my_payslips
                check('B1079-12 a payslip shows to the employee only when its run is approved', hidden and shown and my_payslips(p1.employee).filter(pk=p1.pk).exists(), (hidden, shown))
            else:
                print('SKIP B1079-12 (no approved payslip in this company)')
            # B1079-13
            import ZeoAccounting.services as ACS
            from zeo.tz import today as _today
            XS = apps.get_model('PayrollPlus', 'ExitSettlement')
            st_ = XS.objects.exclude(last_working_date__isnull=True).first()
            if st_:
                XS.objects.filter(pk=st_.pk).update(status='approved', paid_on=None, accounting_date=None,
                                                    last_working_date=_today() + timedelta(days=30))
                seen = {}

                class _Stop(Exception):
                    pass

                class _Cap:
                    def __init__(self, kind, pk, memo, d, *a, **k):
                        seen['date'] = d
                        raise _Stop()
                orig = ACS.Builder
                ACS.Builder = _Cap
                try:
                    ACS.build_settlement(st_.pk)
                except _Stop:
                    pass
                finally:
                    ACS.Builder = orig
                check('B1079-13 an approved, unpaid settlement with a later last day is dated today', seen.get('date') == _today(), seen)
            else:
                print('SKIP B1079-13 (no final settlement in this company)')
            # B1079-14
            try:
                from ZeoPOS import services as POSS
                from ZeoPOS.models import Cashier, Store, Sale
                store = Store.objects.first()
                prod = apps.get_model('ZeoMasters', 'Product').objects.filter(track_stock=True).first()
                if store and prod:
                    from UserManagement.models import CustomUser
                    cu = CustomUser.objects.exclude(pk__in=Cashier.objects.values('user_id')).first()
                    cs = Cashier.objects.create(user=cu, name='QA cashier', role='cashier')
                    sale = Sale(store=store)
                    msg = ''
                    try:
                        POSS._line(sale, {'product': prod.pk, 'qty': 1, 'price': 0}, store, cs, POSS.settings() if hasattr(POSS, 'settings') else None)
                    except Exception as e:   # noqa: BLE001
                        msg = str(e)
                    check('B1079-14 a cashier selling an item at 0.00 needs a supervisor', 'no sales price' in msg, msg)
                else:
                    print('SKIP B1079-14 (no POS store / stock item in this company)')
            except ImportError as e:
                print('SKIP B1079-14', e)
            raise Rollback()
    except Rollback:
        pass

# ------------------------------------------------------------------ B1079-05 expense receipt (registered file)
with schema_context(S):
    from ExpenseManagement.models import Expense
    from Chatter.views import MODEL_SCOPES
    check('B1079-05a the expense tables have their own record rule (receipts at /media/)', all(k in MODEL_SCOPES for k in (
        'ExpenseManagement.Expense', 'ExpenseManagement.ExpenseReport', 'ExpenseManagement.Trip', 'ExpenseManagement.ExpenseAdvance')))
    e = Expense.objects.exclude(receipt='').exclude(receipt__isnull=True).first()
    if e:
        from ZeoCloud.mediareg import record_ok
        Emp = apps.get_model('EmpManagement', 'emp_master')
        own = Emp.objects.filter(pk=e.employee_id).first()
        owner = own.users if own else None
        from AccessControl.access import ctx
        from ZeoCloud.mediareg import _Req
        other = next((x for x in Emp.objects.exclude(pk=e.employee_id).filter(users__isnull=False, users__is_superuser=False)
                      if not ctx(_Req(x.users)).codes and x.users_id != getattr(own, 'emp_reporting_manager_id', None)
                      and not apps.get_model('ExpenseManagement', 'ExpenseApproval').objects.filter(approver_user_id=x.users_id).exists()), None)
        # a self-service login without rights that is neither the employee's manager nor an expense approver
        ou = other.users if other else None
        check('B1079-05b the employee of the expense opens its receipt', owner is not None and record_ok(owner, S, 'ExpenseManagement.Expense', str(e.pk)), owner)
        if ou is not None and own:
            check('B1079-05c another employee does not', not record_ok(ou, S, 'ExpenseManagement.Expense', str(e.pk)), ou)
    else:
        print('SKIP B1079-05b/c (no expense with a receipt in this company)')

fails = [r for r in R if not r[1]]
print(f'{len(R) - len(fails)} / {len(R)} checks passed')
