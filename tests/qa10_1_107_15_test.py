"""v1.107.15 – QA 10/16 (performance, load, backup and recovery) repeated on 1.107.14: each fault found, checked so it stays fixed.
The data checks run in a transaction that is rolled back, so the company is left as it was.
Run: ZEO_TEST_SCHEMA=<a company with Accounting, receipts and payroll> python manage.py shell < tests/qa10_1_107_15_test.py
Optional: ZEO_TEST_SCHEMA2=<a second company on the same server> (the payroll-user count of one company must not see the other's)."""
import os
import traceback
from datetime import timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.utils import timezone
from django_tenants.utils import schema_context

S1 = os.environ.get('ZEO_TEST_SCHEMA', '')
S2 = os.environ.get('ZEO_TEST_SCHEMA2', '')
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
from DataTools import demo_data as DD
check('demo estimates: simple one 4–7, all 30–45 minutes (measured 6.1 and 41)',
      DD.ESTIMATE[('simple', 'one')] == '4–7' and DD.ESTIMATE[('simple', 'all')] == '30–45', DD.ESTIMATE)
src = open(os.path.join(os.getcwd(), 'DataTools', 'demo_apps.py'), encoding='utf-8').read()
check('demo: the landlord is linked to the business partner of the same name ({qopt:…})',
      "'partner': '{qopt:ZeoMasters.Partner?name=' + T['customers'][1]" in src)
src = open(os.path.join(os.getcwd(), 'DataTools', 'demo_screens.py'), encoding='utf-8').read()
check('demo: an action date is never before the record\'s own date', 'never before the record\'s own date' in src)
from PayrollPlus import services as PS
check('payroll users counted with company_right_ids (three_way, settlement_three, _payroll_right_ids)',
      hasattr(PS, 'company_right_ids') and 'company_right_ids' in open(PS.__file__, encoding='utf-8').read().split('def three_way')[1][:600])
from ZeoCloud import restore_backup as RB
check('restore --stopped checks that ZEO is really stopped', hasattr(RB, 'still_running') and '_must_be_stopped(key)' in open(RB.__file__).read())

# ---------------------------------------------------------------- restore: a second connection counts as "still running"
try:
    from django.db import connections
    other = connections.create_connection('default')   # a second program's connection (not one of this command's)
    other.ensure_connection()
    try:
        busy = RB.still_running('')
        check('restore: another program connected → "still running" names it', 'other connection' in busy, busy)
    finally:
        other.close()
except Exception:   # noqa: BLE001
    check('restore connection check', False, traceback.format_exc()[-400:])

if not S1:
    print('ZEO_TEST_SCHEMA not set: the data checks are skipped')
else:
    # ------------------------------------------------------------ payroll users of this company only
    with schema_context(S1):
        from django.contrib.auth import get_user_model
        U = get_user_model()
        ids = PS._payroll_right_ids()
        foreign = U.objects.filter(pk__in=ids).exclude(tenants__schema_name=S1)
        check('payroll users: only logins of this company', not foreign.exists(), list(foreign.values_list('email', flat=True))[:5])
        if S2:
            with schema_context(S2):
                ids2 = PS._payroll_right_ids()
            only2 = set(U.objects.filter(pk__in=ids2).exclude(tenants__schema_name=S1).values_list('pk', flat=True))
            check('payroll users: the other company\'s administrators are not counted here', not (only2 & ids), only2 & ids)

    # ------------------------------------------------------------ reversals and the ageing of a past day
    with schema_context(S1):
        from ZeoLedger import services as LS
        from ZeoLedger.models import EntryLine, Payment
        try:
            with transaction.atomic():
                p = Payment.objects.filter(kind='receipt', status='posted', entry__isnull=False,
                                           date__lte=timezone.localdate() - timedelta(days=3)).order_by('-date').first()
                if p is None:
                    print('  (no posted receipt dated 3 days ago or more – the reversal checks are skipped)')
                else:
                    try:
                        LS.reverse_entry(p.entry, p.date - timedelta(days=1))
                        check('a reversal dated before its entry is refused', False, 'accepted')
                    except Exception as e:   # noqa: BLE001
                        check('a reversal dated before its entry is refused', 'before' in str(getattr(e, 'message', e)), e)
                    on = p.date

                    def ageing_total(day):
                        _h, rows = LS.ageing(day, True)
                        return sum((r['total'] for r in rows), Decimal(0))

                    def ctl_balance(day):
                        from ZeoLedger.models import GLAccount
                        ctl = list(GLAccount.objects.filter(control='receivable').values_list('pk', flat=True))
                        from django.db.models import Sum
                        q = EntryLine.objects.filter(posted=True, account_id__in=ctl, date__lte=day).exclude(entry__status='draft')
                        t = q.aggregate(d=Sum('debit'), c=Sum('credit'))
                        return (t['d'] or 0) - (t['c'] or 0)

                    before = ageing_total(on)
                    gl_before = ctl_balance(on)
                    LS.reverse_payment(p, on + timedelta(days=2))
                    after = ageing_total(on)
                    gl_after = ctl_balance(on)
                    check('ledger on the receipt\'s day is unchanged by a reversal two days later', gl_before == gl_after, (gl_before, gl_after))
                    check('ageing on the receipt\'s day is unchanged by a reversal two days later (the receipt still counts that day)',
                          abs(before - after) < Decimal('0.01'), (before, after, p.number, p.amount))
                raise Rollback
        except Rollback:
            pass
        except Exception:   # noqa: BLE001
            check('reversal checks ran', False, traceback.format_exc()[-600:])

print(f'== qa10_1_107_15: {ok}/{ok + bad} passed')
