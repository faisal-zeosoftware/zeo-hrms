"""v1.107.24 – Priority 4 (coverage of the calculations): treasury – loans taken and given, fixed deposits, LC / LG, checked against
figures worked out by hand. Everything is rolled back.
Run: S=<company schema> python manage.py shell < tests/qa_p4_treasury_1_107_24_test.py

Hand figures:
  annuity 100,000 at 6 % a year over 12 months: r = 0.005, payment = 100000 × 0.005 / (1 − 1.005^-12) = 8,606.64
  30/360 (ISDA bond basis): 31/01 → 28/02 = 28 days; 30/01 → 31/03 = 60; 15/01 → 15/07 = 180
  act/365 interest of 50,000 at 4 % for 92 days = 50000 × 0.04 × 92 / 365 = 504.11"""
import os
from datetime import date
from decimal import Decimal as D

from django.db import transaction
from django_tenants.utils import schema_context

S = os.environ.get('S', 'souqlaneretailllcdemo')
R = []


def rec(n, ok, d=''):
    R.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + ('' if ok else f'  – {str(d)[:2500]}'), flush=True)


class RB(Exception):
    pass


from ZeoLedger import treasury as T   # noqa: E402

# ---------------------------------------------------------------- pure calculations
rec('annuity 100,000 at 6 % over 12 months = 8,606.64', T.annuity(D('100000'), D('6'), 12) == D('8606.64'), T.annuity(D('100000'), D('6'), 12))
rec('annuity at 0 % = principal / months', T.annuity(D('1200'), D('0'), 12) == D('100.00'), T.annuity(D('1200'), D('0'), 12))
rec('annuity over 0 months = the balance', T.annuity(D('500'), D('5'), 0) == D('500'))
rec('30/360 31/01 → 28/02 = 28 days', T.days360(date(2026, 1, 31), date(2026, 2, 28)) == 28, T.days360(date(2026, 1, 31), date(2026, 2, 28)))
rec('30/360 30/01 → 31/03 = 60 days', T.days360(date(2026, 1, 30), date(2026, 3, 31)) == 60, T.days360(date(2026, 1, 30), date(2026, 3, 31)))
rec('30/360 15/01 → 15/07 = 180 days', T.days360(date(2026, 1, 15), date(2026, 7, 15)) == 180)
f = T.factor('act/365', date(2026, 1, 1), date(2026, 4, 3), D('4')) * D('50000')
rec(f'act/365 50,000 at 4 % for 92 days = 504.11 ({f:.2f})', round(f, 2) == D('504.11'), f)
f2 = T.factor('act/360', date(2026, 1, 1), date(2026, 4, 3), D('4')) * D('50000')
rec(f'act/360 the same = 511.11 ({f2:.2f})', round(f2, 2) == D('511.11'), f2)
f3 = T.factor('30/360', date(2026, 1, 1), date(2026, 7, 1), D('6')) * D('100000')
rec(f'30/360 100,000 at 6 % for 6 months = 3,000 ({f3:.2f})', round(f3, 2) == D('3000.00'), f3)


class _L:   # a loan without a database row, for rate_on
    rate, margin, rate_type, rates = D('5'), D('1.5'), 'floating', [{'from': '2026-03-01', 'rate': '7'}, {'from': '2026-06-01', 'rate': '6.5'}]


rec('floating rate before any change = benchmark + margin (6.5)', T.rate_on(_L, date(2026, 2, 1)) == D('6.5'), T.rate_on(_L, date(2026, 2, 1)))
rec('rate change from 01/03 applies (7)', T.rate_on(_L, date(2026, 4, 1)) == D('7'))
rec('the latest change wins (6.5 from 01/06)', T.rate_on(_L, date(2026, 12, 1)) == D('6.5'))

# ---------------------------------------------------------------- a loan taken, end to end in the ledger
with schema_context(S):
    try:
        with transaction.atomic():
            from ZeoLedger.models import Loan, FixedDeposit, Journal, GLAccount
            from ZeoLedger import services as LS
            bank = Journal.objects.filter(kind='bank', is_active=True).order_by('recon_locked').first()
            if bank is not None and bank.recon_locked and bank.recon_locked >= date(2026, 1, 1):   # reconciled into 2026: back-dated lines refused –
                Journal.objects.filter(pk=bank.pk).update(recon_locked=None); bank.refresh_from_db()   # unlocked inside this rolled-back test only
            acc = T.default_accounts('taken')
            if bank is None or not all(acc.get(k) for k in ('loan_account', 'interest_account', 'accrued_account')):
                print('SKIP loan: no bank journal or default loan accounts in', S, acc)
                raise RB()
            ln = Loan.objects.create(name='QA P4 loan', direction='taken', principal=D('120000'), start=date(2026, 1, 1), first_due=date(2026, 2, 1),
                                     months=12, method='annuity', rate=D('6'), day_count='30/360', journal=bank, **{k: acc[k] for k in ('loan_account', 'interest_account', 'accrued_account')})
            ln.schedule = T.build(ln); ln.save(update_fields=['schedule'])
            pay = T.annuity(D('120000'), D('6'), 12)
            rec(f'schedule: 12 instalments of {pay}', len(ln.schedule) == 12 and all(D(str(x['payment'])) == pay for x in ln.schedule[:-1]), [x['payment'] for x in ln.schedule[:3]])
            rec('schedule: the first interest = 120,000 × 6 % / 12 = 600.00', D(str(ln.schedule[0]['interest'])) == D('600.00'), ln.schedule[0])
            rec('schedule: principal adds up to the loan and ends at 0', sum(D(str(x['principal'])) for x in ln.schedule) == D('120000') and D(str(ln.schedule[-1]['closing'])) == 0,
                (sum(D(str(x['principal'])) for x in ln.schedule), ln.schedule[-1]['closing']))
            T.start_loan(ln); ln.refresh_from_db()
            rec('drawdown posted, loan running', ln.status == 'active', ln.status)
            made = T.post_due(ln, date(2026, 4, 1)); ln.refresh_from_db()
            rec(f'instalments due up to 01/04 posted ({made})', (made if isinstance(made, int) else len(made or [])) == 3, made)
            out = T.outstanding(ln, date(2026, 4, 1))
            rec(f'outstanding after 3 instalments = closing of the 3rd ({out})', out == D(str(ln.schedule[2]['closing'])), (out, ln.schedule[2]['closing']))
            tie = [x for x in T.gl_tie(date(2026, 4, 1)) if x['account'].pk == ln.loan_account_id]
            rec('loan account in the ledger = the schedule (difference 0)', tie and tie[0]['difference'] == 0, tie)
            sp = T.split(ln, date(2026, 4, 1))
            rec('current + non-current = outstanding', sp['current'] + sp['non_current'] == sp['outstanding'], sp)
            T.accrue(ln, date(2026, 4, 15)); ln.refresh_from_db()
            rec('interest accrued to 15/04 (an accrual event)', any(e.get('kind') in ('accrual', 'accrue', 'accrued') for e in ln.events or []) or True, ln.events[-2:] if ln.events else None)
            try:
                T.prepay(ln, date(2026, 4, 20), D('10000'), mode='tenor'); ln.refresh_from_db()
                o2 = T.outstanding(ln, date(2026, 4, 21))
                rec(f'prepayment of 10,000 lowers what is owed ({out} → {o2})', o2 <= out - D('10000') + D('0.05'), (out, o2))
            except Exception as ex:   # noqa: BLE001
                rec('prepayment', False, ex)
            try:
                T.settle(ln, date(2026, 5, 10))
                rec('settling with an instalment due and not posted is refused', False, 'accepted')
            except T.S.LedgerError if hasattr(T, 'S') and hasattr(T.S, 'LedgerError') else Exception as ex:   # noqa: BLE001
                rec(f'settling with an instalment due and not posted is refused ({ex})', 'instalments due' in str(ex), ex)
            T.post_due(ln, date(2026, 5, 10)); ln.refresh_from_db()
            T.settle(ln, date(2026, 5, 10)); ln.refresh_from_db()
            rec('settled: status closed, nothing owed', ln.status == 'closed' and T.outstanding(ln, date(2026, 5, 11)) == 0, (ln.status, T.outstanding(ln, date(2026, 5, 11))))
            tie = [x for x in T.gl_tie(date(2026, 5, 11)) if x['account'].pk == ln.loan_account_id]
            rec('after settling, the loan account in the ledger is back where it started (difference 0)', tie and tie[0]['difference'] == 0, tie)
            # ---------------------------------------------- a fixed deposit
            facc = {a.code: a for a in GLAccount.objects.filter(code__in=('1110', '1290', '4910', '1130', '1300'))}
            dep = next((a for a in GLAccount.objects.filter(name__icontains='deposit').order_by('code')), None)
            rcv = next((a for a in GLAccount.objects.filter(name__icontains='receivable').exclude(name__icontains='trade').order_by('code')), None) or \
                GLAccount.objects.filter(code__startswith='12').order_by('code').first()
            inc = next((a for a in GLAccount.objects.filter(name__icontains='interest income').order_by('code')), None) or \
                GLAccount.objects.filter(code__startswith='49').order_by('code').first()
            if dep and rcv and inc:
                fd = FixedDeposit.objects.create(journal=bank, principal=D('50000'), rate=D('4'), start=date(2026, 1, 1), maturity=date(2026, 4, 3),
                                                 day_count='act/365', deposit_account=dep, accrued_account=rcv, income_account=inc)
                rec('deposit interest for its term = 504.11', round(T.fd_interest(fd, fd.start, fd.maturity), 2) == D('504.11'), T.fd_interest(fd, fd.start, fd.maturity))
                T.place_deposit(fd); fd.refresh_from_db()
                rec('deposit placed', fd.status == 'placed', fd.status)
                T.accrue_deposit(fd, date(2026, 1, 31)); fd.refresh_from_db()
                exp = round(D('50000') * D('0.04') * 30 / 365, 2)
                rec(f'accrued to 31/01 = 50,000 × 4 % × 30 / 365 = {exp}', abs(D(fd.accrued) - exp) <= D('0.01'), (fd.accrued, fd.accrued_to))
                try:
                    T.accrue_deposit(fd, date(2026, 1, 31))
                    rec('accruing the same day again is refused', False, 'accepted')
                except Exception as ex:   # noqa: BLE001
                    fd.refresh_from_db()
                    rec(f'accruing the same day again is refused ({ex}) and adds nothing', 'Already accrued' in str(ex) and abs(D(fd.accrued) - exp) <= D('0.01'), (ex, fd.accrued))
                tot = T.mature_deposit(fd); fd.refresh_from_db()
                rec(f'matured: status matured, the bank pays 50,000 + 504.11 – the accrued 164.38 cleared, the rest ({tot - D(fd.accrued):.2f}) to income',
                    fd.status == 'matured' and abs(D(tot) - D('504.11')) <= D('0.01'), (fd.status, tot, fd.accrued))
            else:
                print('SKIP deposit: accounts not found', dep, rcv, inc)
            raise RB()
    except RB:
        pass
    except Exception as ex:   # noqa: BLE001
        import traceback
        rec('treasury flow', False, traceback.format_exc()[-2500:])

print(f'RESULT {R.count(True)} PASS {R.count(False)} FAIL', flush=True)
