"""v1.106.13 QA 16/16 scenario tests on a real install – year-end, period locks, multi-currency and numbering by financial year. Everything runs in one transaction that is
rolled back at the end, so the company is left as it was. Run: SCHEMA=<company schema> python manage.py shell < tests/qa16_year_end_currency_numbering_test.py"""
import os
import traceback
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('SCHEMA') or os.environ.get('ZEO_TEST_SCHEMA') or 'qa1'   # v1.106.15 QA retest: also ZEO_TEST_SCHEMA, as the other suites
R = []


def rec(area, name, ok, detail=''):
    R.append((area, name, 'PASS' if ok else 'FAIL', str(detail)[:700]))


class Rollback(Exception):
    pass


with schema_context(SCHEMA):
    from ZeoLedger import services as S
    from ZeoLedger.models import (Allocation, Document, DocumentLine, Entry, EntryLine, FiscalYear, FxRate, GLAccount, Journal, LedgerSettings,
                                  Payment, Period, Tax)
    from ZeoMasters.models import Partner
    from django.db.models import Sum
    try:
        with transaction.atomic():
            from ZeoApps import yearly
            yearly.set_on(True)   # a company that issued numbers before 1.106.15 has it off; the checks below need it on (rolled back)
            st = S.settings()
            st.lock_date = None
            st.prior_year_posting = False
            st.save()
            Journal.objects.update(recon_locked=None)
            from ZeoApps import yearly as _yearly
            _yearly.set_on(True)   # v1.106.15 QA retest: a company that already issued numbers starts with the option off (by design)   # v1.106.15 QA retest: a company with reconciled banks (sample data) – rolled back at the end
            base = S.base_currency()
            rec('setup', 'company currency', True, base)
            gen = Journal.objects.filter(kind='general').first()
            sale_j = S.journal_of('sale') if hasattr(S, 'journal_of') else Journal.objects.filter(kind='sale').first()
            bank = Journal.objects.filter(kind='bank', account__isnull=False).filter(currency__in=['', base]).first()
            if bank is not None and getattr(bank, 'recon_locked', None):   # a bank reconciled already (sample data): the checks post in the past (rolled back)
                Journal.objects.filter(pk=bank.pk).update(recon_locked=None)
                bank.refresh_from_db()
            cash_acc = bank.account
            exp = GLAccount.objects.filter(type='expense').first()
            inc = GLAccount.objects.filter(type='income').first()
            # a fresh, old year so nothing else is in it
            Y = 2019
            d1 = date(Y, 3, 10)

            # ---------------------------------------------------- year-end and period work
            e1 = S.make_entry(gen, d1, [{'account': exp, 'debit': Decimal('1000')}, {'account': cash_acc, 'credit': Decimal('1000')}],
                              narration='QA expense', manager=True)
            e2 = S.make_entry(gen, date(Y, 6, 1), [{'account': cash_acc, 'debit': Decimal('2500')}, {'account': inc, 'credit': Decimal('2500')}],
                              narration='QA income', manager=True)
            y = S.fiscal_year_of(d1)
            rec('year-end', 'financial year made from the date', y is not None and y.start <= d1 <= y.end, f'{y} {y.start}..{y.end}')
            rec('year-end', '12 periods', y.periods.count() == 12, y.periods.count())
            # numbering of two entries
            rec('numbering', 'entries numbered', bool(e1.number and e2.number) and e1.number != e2.number, f'{e1.number}, {e2.number}')

            # period lock: lock March, post into it -> refused
            p3 = y.periods.get(number=3) if y.start.month == 1 else y.periods.filter(start__lte=d1, end__gte=d1).first()
            p3.status = 'locked'
            p3.save()
            try:
                S.make_entry(gen, d1, [{'account': exp, 'debit': Decimal('5')}, {'account': cash_acc, 'credit': Decimal('5')}], manager=True)
                rec('periods', 'post into a locked period refused (even finance manager)', False, 'was accepted')
            except S.LedgerError as ex:
                rec('periods', 'post into a locked period refused (even finance manager)', True, ex)
            p3.status = 'open'
            p3.save()
            # closed period: a normal user refused, the manager allowed
            p3.status = 'closed'
            p3.save()
            try:
                S.make_entry(gen, d1, [{'account': exp, 'debit': Decimal('5')}, {'account': cash_acc, 'credit': Decimal('5')}], manager=False)
                rec('periods', 'post into a closed period refused for a normal user', False, 'was accepted')
            except S.LedgerError as ex:
                rec('periods', 'post into a closed period refused for a normal user', True, ex)
            p3.status = 'open'
            p3.save()
            # company lock date
            st.lock_date = date(Y, 4, 30)
            st.save()
            try:
                S.make_entry(gen, date(Y, 4, 15), [{'account': exp, 'debit': Decimal('5')}, {'account': cash_acc, 'credit': Decimal('5')}], manager=True)
                rec('periods', 'back-dated entry before the lock date refused', False, 'was accepted')
            except S.LedgerError as ex:
                rec('periods', 'back-dated entry before the lock date refused', True, ex)
            # an invoice (another module) before the lock date
            cust = Partner.objects.first() or Partner.objects.create(name='QA Customer LLC', kind='company')
            st.lock_date = None
            st.save()

            # close the year
            pl_before = S.profit_and_loss(y.start, y.end)
            ce = S.close_year(y)
            y.refresh_from_db()
            rec('year-end', 'year closed', y.status == 'closed', y.status)
            inc_exp_left = EntryLine.objects.filter(entry__status='posted', date__gte=y.start, date__lte=y.end,
                                                    account__type__in=('income', 'expense')).aggregate(d=Sum('debit'), c=Sum('credit'))
            left = (inc_exp_left['d'] or 0) - (inc_exp_left['c'] or 0)
            rec('year-end', 'income and expense of the year cleared to zero', S.r2(left) == 0, f'left {left}')
            ret = S.account('retained')
            ret_bal = EntryLine.objects.filter(entry__status='posted', account=ret, entry=ce).aggregate(c=Sum('credit'), d=Sum('debit'))
            rec('year-end', 'net result (1,500 profit) moved to retained earnings', S.r2((ret_bal['c'] or 0) - (ret_bal['d'] or 0)) == Decimal('1500.00'), ret_bal)
            ny = FiscalYear.objects.filter(start=y.end + timedelta(days=1)).first()
            rec('year-end', 'next year opened', ny is not None and ny.status == 'open', ny)
            # opening balances carried forward: balance sheet on first day of next year == balance sheet on year end
            bs_end = S.balance(cash_acc, date_to=y.end)
            bs_next = S.balance(cash_acc, date_to=y.end + timedelta(days=1))
            rec('year-end', 'balance-sheet balances carried into the next year', bs_end == bs_next, f'{bs_end} / {bs_next}')
            # back-dated entry into the closed year refused
            try:
                S.make_entry(gen, date(Y, 7, 1), [{'account': exp, 'debit': Decimal('5')}, {'account': cash_acc, 'credit': Decimal('5')}], manager=True)
                rec('year-end', 'entry into a closed year refused', False, 'was accepted')
            except S.LedgerError as ex:
                rec('year-end', 'entry into a closed year refused', True, ex)
            # prior-year posting switched on: late entry rolls forward to retained earnings
            st.prior_year_posting = True
            st.save()
            late = S.make_entry(gen, date(Y, 7, 1), [{'account': exp, 'debit': Decimal('100')}, {'account': cash_acc, 'credit': Decimal('100')}],
                                manager=True, prior_year=True)
            adj = S.roll_forward(late)
            rec('year-end', 'late entry into a closed year adjusted to retained earnings', adj is not None, getattr(adj, 'number', None))
            st.prior_year_posting = False
            st.save()
            # reopen and close again
            n = S.reopen_year(y)
            y.refresh_from_db()
            rec('year-end', 'reopen the year reverses the closing', y.status == 'open' and n >= 1, f'{n} reversed')
            S.close_year(y)
            y.refresh_from_db()
            rec('year-end', 'close again', y.status == 'closed')

            # numbering reset at the year change (Accounting entries / invoices)
            a = S.make_entry(gen, date(Y + 1, 12, 31) if ny.end >= date(Y + 1, 12, 31) else ny.end,
                             [{'account': exp, 'debit': Decimal('1')}, {'account': cash_acc, 'credit': Decimal('1')}], manager=True)
            nyy = S.fiscal_year_of(ny.end + timedelta(days=1))
            b = S.make_entry(gen, nyy.start, [{'account': exp, 'debit': Decimal('1')}, {'account': cash_acc, 'credit': Decimal('1')}], manager=True)
            import re
            na = int(re.findall(r'(\d+)$', a.number)[0]) if a.number and re.findall(r'(\d+)$', a.number) else None
            nb = int(re.findall(r'(\d+)$', b.number)[0]) if b.number and re.findall(r'(\d+)$', b.number) else None
            rec('numbering', 'journal numbering restarts in a new financial year', nb == 1 and a.number.split('-')[1] != b.number.split('-')[1],
                f'last of {ny.name}: {a.number}; first of {nyy.name}: {b.number}')

            # ---------------------------------------------------- multi-currency end to end
            cur = 'USD' if base != 'USD' else 'EUR'
            di, dp = date(2025, 5, 5), date(2025, 6, 20)
            FxRate.objects.create(currency=cur, date=di, rate=Decimal('3.6725'), rate_type='spot')
            FxRate.objects.create(currency=cur, date=dp, rate=Decimal('3.7000'), rate_type='spot')
            vat = Tax.objects.filter(rate=5, use='sale').order_by('pk').first()   # v1.107.15 (QA 21) a customer invoice takes a sales code (1.107.14 refuses BL / IM / SR-P)
            doc = Document.objects.create(kind='invoice', partner=cust, date=di, currency=cur, journal=sale_j)
            DocumentLine.objects.create(doc=doc, description='QA service', qty=1, price=Decimal('1000'), tax=vat, account=inc)
            S.post_doc(doc)
            doc.refresh_from_db()
            exp_total = Decimal('1050.00') if vat else Decimal('1000.00')
            rec('currency', 'foreign invoice posted at the invoice-date rate', doc.rate == Decimal('3.6725') and doc.total == exp_total,
                f'{doc.number} {doc.total} {cur} rate {doc.rate} base {doc.total_base}')
            ent = doc.entry
            dr = ent.lines.aggregate(d=Sum('debit'), c=Sum('credit'))
            rec('currency', 'invoice entry balanced in company currency', dr['d'] == dr['c'], dr)
            p = Payment.objects.create(kind='receipt', partner=cust, date=dp, journal=bank, amount=doc.total, currency=cur)
            Allocation.objects.create(payment=p, doc=doc, amount=doc.total)
            S.post_payment(p)
            p.refresh_from_db()
            doc.refresh_from_db()
            al = p.allocations.first()
            expected_gain = S.r2(doc.total * Decimal('3.7000')) - S.r2(doc.total * Decimal('3.6725'))
            rec('currency', 'payment at a different rate closes the invoice', doc.balance == 0, f'balance {doc.balance}')
            rec('currency', 'realised exchange gain booked', S.r2(abs(al.fx_diff)) == expected_gain, f'fx_diff {al.fx_diff}, expected {expected_gain}')
            fxacc = [ln for ln in p.entry.lines.select_related('account') if ln.account.type in ('income', 'expense')]
            rec('currency', 'gain posted to an income / expense (exchange) account', bool(fxacc), [(l.account.code, l.account.name, l.debit, l.credit) for l in fxacc])
            pe = p.entry.lines.aggregate(d=Sum('debit'), c=Sum('credit'))
            rec('currency', 'receipt entry balanced', pe['d'] == pe['c'], pe)
            # receivable of this customer back to 0 in the company currency
            rcv = EntryLine.objects.filter(entry__status='posted', partner=cust, doc=doc).aggregate(d=Sum('debit'), c=Sum('credit'))
            rcv_all = EntryLine.objects.filter(entry__in=[doc.entry, p.entry], account=S.account('receivable')).aggregate(d=Sum('debit'), c=Sum('credit'))
            rec('currency', 'receivable cleared in company currency', S.r2((rcv_all['d'] or 0) - (rcv_all['c'] or 0)) == 0, rcv_all)
            tb = S.trial_balance(date(2025, 1, 1), date(2025, 12, 31))
            rec('currency', 'trial balance runs in company currency', tb is not None, type(tb).__name__)
            # a currency with no rate -> clear message
            try:
                d2 = Document.objects.create(kind='invoice', partner=cust, date=di, currency='JPY', journal=sale_j)
                DocumentLine.objects.create(doc=d2, description='x', qty=1, price=1, account=inc)
                S.post_doc(d2)
                rec('currency', 'currency without a rate refused with a message', False, 'posted')
            except S.LedgerError as ex:
                rec('currency', 'currency without a rate refused with a message', True, ex)
            rec('numbering', 'invoice number carries the year of its date', '-2025-' in (doc.number or ''), doc.number)
            rec('numbering', 'receipt number carries the year of its date', '-2025-' in (p.number or ''), p.number)
            # option off (an existing company): running numbers as before
            from ZeoApps import yearly
            yearly.set_on(False)
            o1 = S.make_entry(gen, date(2025, 3, 1), [{'account': exp, 'debit': Decimal('1')}, {'account': cash_acc, 'credit': Decimal('1')}], manager=True)
            rec('numbering', 'option off: running numbers without the year', o1.number.count('-') == 1, o1.number)
            yearly.set_on(True)
            raise Rollback()
    except Rollback:
        pass
    except Exception:
        rec('script', 'crashed', False, traceback.format_exc()[-600:])

import json
print('@@RESULTS@@' + json.dumps(R))
