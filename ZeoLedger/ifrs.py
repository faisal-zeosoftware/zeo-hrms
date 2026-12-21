"""v1.83.1.4 – opening balances of an old system (a segmented chart such as 6100-DXB-SAL split into the natural account and its dimensions),
leases as lessee (IFRS 16), expected credit loss of trade receivables (IFRS 9 simplified approach – a provision matrix), parallel books
(IFRS and local), balance confirmations and the statements pack."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Sum

from . import dims as DM
from . import services as S
from .models import EclMatrix, Entry, GLAccount, Lease, OpeningBatch

D0 = Decimal(0)
must, r2 = S.must, S.r2


def _gj():
    from .closing import general_journal
    return general_journal()


def month_end(d):
    from .closing import month_end as me
    return me(d)


# ------------------------------------------------------------------ opening balances from an old (segmented) chart
def split_code(batch, code):
    """'6100-DXB-SAL' → ('6100', {'BR': 'DXB', 'DEPT': 'SAL'}) by the batch's segments; the account through the old → new map"""
    segs = [x.strip().upper() for x in (batch.segments or 'ACCOUNT').split() if x.strip()]
    parts = [p.strip() for p in str(code).split(batch.separator or '-')] if batch.separator else [str(code).strip()]
    acc, dims = None, {}
    for i, seg in enumerate(segs):
        if i >= len(parts) or not parts[i]:
            continue
        if seg == 'ACCOUNT':
            acc = parts[i]
        else:
            dims[seg] = parts[i]
    old = acc or ''
    mp = {str(x.get('old') or '').strip(): str(x.get('new') or '').strip() for x in (batch.account_map or []) if str(x.get('old') or '').strip()}
    if str(code).strip() in mp:   # the whole old code mapped (an old account such as OLD-CAP that is not segmented)
        return mp[str(code).strip()], {}
    return mp.get(old, old), dims


def _foreign_currency_of(a):
    """v1.105.4 the foreign currency an account is kept in: its own, or that of the bank / cash journal on it"""
    from .models import Journal
    cur = (a.currency or '').upper()
    if not cur:
        cur = (Journal.objects.filter(account=a, kind__in=('bank', 'cash')).exclude(currency='').values_list('currency', flat=True).first() or '').upper()
    return cur if cur and cur != S.base_currency() else ''


def opening_lines(batch):
    """the lines and the problems of the batch (an unknown account or dimension value, a control account)"""
    out, problems = [], []
    tps = {t.code for t in DM.types()}
    missing_dims = {}
    for i, r in enumerate(batch.rows or [], start=1):
        code = str(r.get('code') or '').strip()
        if not code:
            continue
        dr, cr = r2(Decimal(str(r.get('debit') or 0))), r2(Decimal(str(r.get('credit') or 0)))
        if not dr and not cr:
            continue
        acc_code, dims = split_code(batch, code)
        a = GLAccount.objects.filter(code=acc_code).first()
        if a is None:
            problems.append(f'Row {i} ({code}): account {acc_code} is not in the chart of accounts – add it or map it.')
            continue
        if a.control in ('receivable', 'payable'):
            problems.append(f'Row {i} ({code}): {a} keeps open items – enter its opening balance as opening invoices / bills of each partner.')
            continue
        for k, v in dims.items():
            t = DM.type_of(k) if k in tps else None
            if t is None:
                # v1.107.2 (G15): said once for the batch, with what to do (it was repeated on every row, with no hint)
                if k not in missing_dims:
                    missing_dims[k] = i
                continue
            elif DM.find_value(t, v) is None:
                problems.append(f'Row {i} ({code}): {k} "{v}" is not a value of this dimension.')
        if dr and cr:
            dr, cr = (r2(dr - cr), D0) if dr > cr else (D0, r2(cr - dr))
        # v1.105.4 an account kept in a foreign currency (a bank in EUR, an account with a currency) opens with its balance in that currency too
        # (before: in AED only – the first revaluation took the whole balance for an exchange difference)
        cur = str(r.get('currency') or '').strip().upper()
        fcur = _foreign_currency_of(a)
        if fcur and not cur:
            cur = fcur
        amt_c = r.get('amount_currency')
        x = {'row': i, 'old': code, 'account': a, 'dims': dims, 'debit': dr, 'credit': cr, 'description': (r.get('name') or code)[:255]}
        if cur and cur != S.base_currency():
            if amt_c in (None, ''):
                problems.append(f'Row {i} ({code}): {a} is kept in {cur} – enter its balance in {cur} too.')
                continue
            if fcur and cur != fcur:
                problems.append(f'Row {i} ({code}): {a} is kept in {fcur}, not {cur}.')
                continue
            v = r2(abs(Decimal(str(amt_c))))
            x['currency'], x['amount_currency'] = cur, (v if dr else -v)
        out.append(x)
    for k, first in missing_dims.items():
        have = ', '.join(sorted(tps)) or 'none yet'
        problems.insert(0, f'The old account codes have a segment "{k}" (first on row {first}), but "{k}" is not a dimension. '
                           f'Add a dimension with the code {k} (Accounting › Dimensions) and its values, or take {k} out of the '
                           f'segments of this batch so the accounts are read without it. Dimensions now: {have}.')
    return out, problems


@transaction.atomic
def post_opening(batch, user=None):
    must(batch.status == 'draft', 'Only a draft is posted.')
    lines_, problems = opening_lines(batch)
    must(lines_, 'Paste the rows of the old trial balance (code, name, debit, credit).')
    must(not problems, ' '.join(problems[:8]) + (f' … and {len(problems) - 8} more.' if len(problems) > 8 else ''))
    dr = sum((x['debit'] for x in lines_), D0)
    cr = sum((x['credit'] for x in lines_), D0)
    ls = [{'account': x['account'], 'debit': x['debit'], 'credit': x['credit'], 'dims': x['dims'], 'description': x['description'],
           **({'currency': x['currency'], 'amount_currency': x['amount_currency']} if x.get('currency') else {})} for x in lines_]
    if r2(dr - cr):   # an old trial balance that does not balance: the difference to opening balance equity, shown on the entry
        ls.append({'account': S.account('opening'), 'debit': r2(cr - dr) if cr > dr else D0, 'credit': r2(dr - cr) if dr > cr else D0,
                   'description': 'Difference of the old trial balance'})
    from .models import Journal
    j = Journal.objects.filter(kind='opening').first() or _gj()
    batch.number = batch.number or S.next_number('OPN', on=getattr(batch, 'date', None))
    e = S.make_entry(j, batch.date, ls, narration=f'Opening balances {batch.number}' + (f' from {batch.source}' if batch.source else ''), reference=batch.number,
                     source='opening', user=user, manager=True)
    batch.entry, batch.status = e, 'posted'
    batch.save()
    return batch


# ------------------------------------------------------------------ leases (IFRS 16, lessee)
def _mrate(lease):
    return Decimal(lease.rate) / 100 / 12


def present_value(lease):
    """the lease liability at the commencement: the payments discounted at the monthly rate (in advance: the first is not discounted)"""
    i = _mrate(lease)
    n = int(lease.months)
    p = Decimal(lease.payment)
    if not i:
        return r2(p * n)
    pv = D0
    for t in range(n):
        k = t if lease.timing == 'advance' else t + 1
        pv += p / ((1 + i) ** k)
    return r2(pv)


def lease_schedule(lease):
    """[{month (month end), opening, interest, payment, closing, depreciation}] – interest on the balance outstanding during the month; the last
    month takes the rounding so the liability ends at 0 and the right-of-use asset is fully depreciated"""
    i = _mrate(lease)
    n = int(lease.months)
    p = Decimal(lease.payment)
    bal = Decimal(lease.liability) if lease.liability else present_value(lease)
    rou = r2(bal + Decimal(lease.direct_costs or 0))
    dep_each = r2(rou / n)
    out = []
    dep_done = D0
    for t in range(n):
        me = month_end(S.add_months(date(lease.start.year, lease.start.month, 1), t))
        opening = bal
        if lease.timing == 'advance':
            pay = p
            base = opening - pay
            interest = r2(base * i)
            closing = r2(base + interest)
        else:
            interest = r2(opening * i)
            pay = p
            closing = r2(opening + interest - pay)
        if t == n - 1:   # the rounding of the whole term in the last month
            interest = r2(interest - closing) if lease.timing == 'arrears' else r2(interest - closing)
            closing = D0
        dep = dep_each if t < n - 1 else r2(rou - dep_done)
        dep_done += dep
        out.append({'month': me, 'opening': r2(opening), 'interest': interest, 'payment': r2(pay), 'closing': closing, 'depreciation': dep})
        bal = closing
    return out


def lease_check(lease):
    must(lease.months and lease.months > 0, 'Enter the lease term.', 'months')
    must(lease.payment and lease.payment > 0, 'Enter the payment.', 'payment')
    must(lease.rate is not None and lease.rate >= 0, 'Enter the borrowing rate.', 'rate')
    must(lease.rou_account.type == 'asset' and lease.acc_account.type == 'asset', 'The right-of-use accounts are asset accounts.', 'rou_account')
    must(lease.liability_account.type == 'liability', f'{lease.liability_account} is not a liability account.', 'liability_account')
    must(lease.interest_account.type == 'expense' and lease.depreciation_account.type == 'expense', 'Interest and depreciation go to expense accounts.',
         'interest_account')
    # v1.106.13 (QA 13) Vehicles as the accumulated depreciation, Trade payables (a supplier account, posted without the supplier) as the
    # clearing account: the right-of-use accounts are not fixed assets of another kind, and no account is a customer / supplier control
    must(lease.rou_account.group not in ('cash', 'bank', 'receivable', 'inventory') and lease.acc_account.group not in ('cash', 'bank', 'receivable', 'inventory'),
         'The right-of-use asset and its accumulated depreciation are non-current asset accounts (not cash, bank, receivables or stock).', 'rou_account')
    for f_ in ('rou_account', 'acc_account', 'interest_account', 'depreciation_account', 'clearing_account'):
        a = getattr(lease, f_, None)
        must(a is None or not (a.control or '').strip(), f'{a} is a customer, supplier or bank control account – choose another account.', f_)


@transaction.atomic
def start_lease(lease, user=None):
    """Dr right-of-use asset / Cr lease liability (and the initial direct costs from the clearing account, when any)"""
    must(lease.status == 'draft', 'The lease is already started.')
    lease_check(lease)
    lease.liability = present_value(lease)
    lease.number = lease.number or S.next_number('LSE', on=getattr(lease, 'date', None))
    rou = r2(lease.liability + Decimal(lease.direct_costs or 0))
    ls = [{'account': lease.rou_account, 'debit': rou, 'branch': lease.branch, 'dims': dict(lease.dims or {})},
          {'account': lease.liability_account, 'credit': lease.liability, 'partner': lease.lessor, 'branch': lease.branch}]
    if lease.direct_costs:
        must(lease.clearing_account_id, 'Choose the account the initial direct costs were paid from.', 'clearing_account')
        ls.append({'account': lease.clearing_account, 'credit': r2(lease.direct_costs), 'branch': lease.branch})
    for x in ls:
        x['description'] = f'{lease.number} {lease.name} – commencement'
    e = S.make_entry(_gj(), lease.start, ls, narration=f'Lease {lease.number} {lease.name} – right of use and liability', reference=lease.number,
                     source='schedule', source_ref=f'LSE{lease.pk}', partner=lease.lessor, branch=lease.branch, user=user, manager=True)
    lease.start_entry, lease.status = e, 'active'
    lease.save()
    return lease


@transaction.atomic
def post_lease(lease, upto, user=None):
    """each month ending on or before the date, not posted yet: Dr interest / Cr liability; Dr depreciation / Cr accumulated; and the payment
    Dr liability / Cr clearing when the lease pays from an account (else the lessor's bill is posted to the liability)"""
    must(lease.status == 'active', 'Start the lease first.')
    done = {x['month'] for x in (lease.posted or [])}
    made = []
    for row in lease_schedule(lease):
        me = row['month']
        if me > upto or me.isoformat() in done:
            continue
        ls = [{'account': lease.interest_account, 'debit': row['interest'], 'dims': dict(lease.dims or {})},
              {'account': lease.liability_account, 'credit': row['interest'], 'partner': lease.lessor},
              {'account': lease.depreciation_account, 'debit': row['depreciation'], 'dims': dict(lease.dims or {})},
              {'account': lease.acc_account, 'credit': row['depreciation']}]
        if lease.clearing_account_id:
            ls += [{'account': lease.liability_account, 'debit': row['payment'], 'partner': lease.lessor},
                   {'account': lease.clearing_account, 'credit': row['payment']}]
        for x in ls:
            x['description'] = f'{lease.number} {lease.name} – {me:%b %Y}'
            x['branch'] = lease.branch
        e = S.make_entry(_gj(), me, ls, narration=f'Lease {lease.number} – {me:%b %Y}', reference=lease.number, source='schedule', source_ref=f'LSE{lease.pk}',
                         partner=lease.lessor, branch=lease.branch, user=user, manager=True)
        lease.posted = list(lease.posted or []) + [{'month': me.isoformat(), 'interest': str(row['interest']), 'depreciation': str(row['depreciation']),
                                                    'payment': str(row['payment']), 'entry': e.number}]
        made.append(e)
    if len(lease.posted or []) >= int(lease.months):
        lease.status = 'ended'
    lease.save()
    return made


def lease_split(lease, on):
    """the liability at the date (from the schedule) and how much of it is due within 12 months (current) – for the balance sheet"""
    sch = lease_schedule(lease)
    bal = lease.liability
    for row in sch:
        if row['month'] <= on:
            bal = row['closing']
    nxt = [r for r in sch if on < r['month'] <= S.add_months(on, 12)]
    principal_12 = r2(sum((r['payment'] - r['interest'] for r in nxt), D0))
    current = min(max(principal_12, D0), bal)
    return {'liability': r2(bal), 'current': r2(current), 'non_current': r2(bal - current)}


# ------------------------------------------------------------------ expected credit loss (IFRS 9)
BANDS = [('current', 'Not yet due', None, 0), ('1-30', '1–30 days', 1, 30), ('31-60', '31–60 days', 31, 60), ('61-90', '61–90 days', 61, 90),
         ('91-120', '91–120 days', 91, 120), ('120+', 'Over 120 days', 121, None)]


def band_of(days):
    for key, _, lo, hi in BANDS:
        if lo is None and days <= 0:
            return key
        if lo is not None and days >= lo and (hi is None or days <= hi):
            return key
    return 'current'


def ecl_calc(m, on):
    """{band: (open receivables, rate %, expected loss)}, total, the allowance balance now and the adjustment"""
    rates = {str(x.get('band')): Decimal(str(x.get('rate') or 0)) for x in (m.rates or [])}
    by = defaultdict(lambda: D0)
    for p in S.open_items(on, sale=True, include_pdc=False):
        for it in p['items']:
            if it['open'] <= 0:
                continue   # a credit note or a receipt on account is not a loss exposure here
            by[band_of(it['days'])] += it['open']
    rows = []
    total = D0
    for key, label, _, _ in BANDS:
        amt = r2(by[key])
        rate = rates.get(key, D0)
        loss = r2(amt * rate / 100)
        total += loss
        rows.append({'band': key, 'label': label, 'open': amt, 'rate': rate, 'loss': loss})
    allowance = -S.balance(m.allowance_account, on)
    return rows, r2(total), r2(allowance), r2(total - allowance)


@transaction.atomic
def ecl_post(m, on, user=None):
    rows, total, allowance, adj = ecl_calc(m, on)
    must(adj, f'The loss allowance is already {allowance:,.2f} – nothing to post.')
    ls = [{'account': m.expense_account, 'debit': adj if adj > 0 else D0, 'credit': -adj if adj < 0 else D0, 'description': f'Expected credit loss {m.code}'},
          {'account': m.allowance_account, 'credit': adj if adj > 0 else D0, 'debit': -adj if adj < 0 else D0, 'description': f'Loss allowance {m.code}'}]
    e = S.make_entry(_gj(), on, ls, narration=f'Expected credit loss {m.code} at {on:%d/%m/%Y}: allowance {allowance:,.2f} → {total:,.2f}', reference=m.code,
                     source='schedule', source_ref=f'ECL{m.pk}', user=user, manager=True)
    m.last_run = on
    m.save(update_fields=['last_run'])
    return e


# ------------------------------------------------------------------ parallel books
def book_lines(qs, book):
    """the lines of a book: every-book entries plus that book's own (ifrs / local); empty: everything"""
    if book in ('ifrs', 'local'):
        return qs.exclude(entry__book='local' if book == 'ifrs' else 'ifrs')
    return qs


def book_tb(on, book, date_from=None):
    qs = book_lines(S.lines(None, on), book)
    out = {}
    for r in qs.values('account__code', 'account__name', 'account__type').annotate(d=Sum('debit'), c=Sum('credit')).order_by('account__code'):
        amt = r2((r['d'] or 0) - (r['c'] or 0))
        if amt:
            out[r['account__code']] = (r['account__name'], r['account__type'], amt)
    return out


# ------------------------------------------------------------------ balance confirmations
def confirmations(on, sale=True, minimum=D0, branch=None):   # v1.105.3 branch: one branch or several
    """per partner: the balance on the date from the open items, with the confirmation text (English / Arabic)"""
    st = S.settings()
    out = []
    from django.db import connection
    from .group import company_name
    cname = company_name(connection.schema_name)
    for p in S.open_items(on, sale=sale, include_pdc=False, branch=branch):
        bal = p['outstanding']
        if abs(bal) < minimum or not bal:
            continue
        side = ('you owe us' if bal > 0 else 'we owe you') if sale else ('we owe you' if bal > 0 else 'you owe us')
        side_ar = ('مستحق لنا عليكم' if bal > 0 else 'مستحق لكم علينا') if sale else ('مستحق لكم علينا' if bal > 0 else 'مستحق لنا عليكم')
        out.append({'partner': p['partner'], 'balance': r2(bal), 'currency': p['currency'], 'items': len(p['items']),
                    'text': f'According to the books of {cname}, at {on:%d/%m/%Y} {side} {abs(bal):,.2f} {p["currency"]}. Please confirm this balance '
                            f'to our auditors, or send the details of any difference.',
                    'text_ar': f'وفقاً لدفاتر {cname}، في {on:%d/%m/%Y} {side_ar} مبلغ {abs(bal):,.2f} {p["currency"]}. يرجى تأكيد هذا الرصيد '
                               f'لمدققي حساباتنا أو إرسال تفاصيل أي فرق.'})
    return out
