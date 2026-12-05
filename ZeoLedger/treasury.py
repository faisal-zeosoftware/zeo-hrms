"""v1.83.2.2 treasury (#157): loans taken and given with EMI schedules – equal instalments (annuity), equal principal, flat rate, interest only
(bullet), step-up / step-down and the bank's own schedule; fixed or floating rates (benchmark + margin) with day counts 30/360, actual/365 and
actual/360; grace months; drawdown with the arrangement fee spread by the effective interest method (IFRS 9) or straight line; the instalments
posted (or the month-end interest accrued and reversed); prepayment (shorter tenor or lower instalment), rate changes, restructuring and
settlement regenerate the schedule; current and non-current parts; the maturity analysis and the tie of the schedules to the general ledger.
Fixed deposits placed, accrued monthly and matured; facilities with their use; letters of credit and guarantee with cash margin and commission."""
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from . import services as S
from .models import Facility, FixedDeposit, LcLg, Loan

D0 = Decimal(0)
must, r2 = S.must, S.r2


def _role(role, code, name, group, ar):
    from .closing import role_account
    return role_account(role, code, name, group, ar)


def default_accounts(direction='taken'):
    if direction == 'given':
        return {'loan_account': _role('loans_given', '1340', 'Loans given', 'current_asset', 'قروض ممنوحة'),
                'interest_account': _role('interest_income', '4940', 'Interest income', 'other_income', 'إيرادات الفوائد'),
                'accrued_account': _role('interest_receivable', '1360', 'Interest receivable', 'current_asset', 'فوائد مستحقة القبض'),
                'fee_account': _role('loan_fees_given', '2410', 'Loan fees received in advance', 'current_liability', 'رسوم قروض مقبوضة مقدماً')}
    return {'loan_account': _role('bank_loans', '2700', 'Bank loans', 'non_current_liability', 'قروض بنكية'),
            'interest_account': _role('finance_cost', '6900', 'Finance cost (interest)', 'finance_cost', 'تكاليف التمويل (الفوائد)'),
            'accrued_account': _role('interest_payable', '2205', 'Interest payable', 'current_liability', 'فوائد مستحقة الدفع'),
            'fee_account': _role('loan_fees', '2705', 'Loan arrangement fees (deferred)', 'non_current_liability', 'رسوم ترتيب القروض (مؤجلة)')}


def _gj():
    from .closing import general_journal
    return general_journal()


# ------------------------------------------------------------------ rates and day counts
def rate_on(loan, d):
    """the yearly rate % on a date: the latest rate change up to the date, else the loan's rate (+ margin when floating)"""
    base = Decimal(loan.rate) + (Decimal(loan.margin) if loan.rate_type == 'floating' else D0)
    best = None
    for x in loan.rates or []:
        f = date.fromisoformat(str(x['from']))
        if f <= d and (best is None or f >= best[0]):
            best = (f, Decimal(str(x['rate'])))
    return best[1] if best else base


def days360(d1, d2):
    """30/360 bond basis (ISDA): a 31st start counts as the 30th; a 31st end counts as the 30th only when the start is the 30th or 31st"""
    a = min(d1.day, 30)
    b = 30 if (d2.day == 31 and a == 30) else d2.day
    return (d2.year - d1.year) * 360 + (d2.month - d1.month) * 30 + (b - a)


def factor(day_count, d1, d2, annual):
    """the interest of 1 for the period at the yearly rate % – 30/360: whole months are 1/12 of the year"""
    a = Decimal(annual) / 100
    if day_count == 'act/365':
        return a * (d2 - d1).days / 365
    if day_count == 'act/360':
        return a * (d2 - d1).days / 360
    return a * days360(d1, d2) / 360


def annuity(balance, annual, n):
    r = Decimal(annual) / 1200
    if n <= 0:
        return balance
    if not r:
        return r2(balance / n)
    return r2(balance * r / (1 - (1 + r) ** -n))


def _step_base(balance, annual, n, step):
    """the first instalment of a step-up / step-down loan: every 12 instalments the instalment changes by step %, the last one clears the loan"""
    r = Decimal(annual) / 1200
    g = 1 + Decimal(step) / 100

    def left(base):
        b = balance
        for k in range(n):
            b = b * (1 + r) - base * g ** (k // 12)
        return b
    lo, hi = D0, balance * 2
    for _ in range(80):
        mid = (lo + hi) / 2
        if left(mid) > 0:
            lo = mid
        else:
            hi = mid
    return r2(hi)


def due_dates(loan):
    if loan.method == 'custom':
        return [date.fromisoformat(str(x['date'])) for x in loan.custom or []]
    return [S.add_months(loan.first_due, i) for i in range(int(loan.months))]


def _rows(loan, bal, prev, dues, grace_left, start_no=1, keep_payment=None):
    """the instalments from a balance: dues are the remaining due dates; keep_payment: the instalment stays (a prepayment that shortens the tenor)"""
    rows = []
    n = len(dues)
    m = max(1, n - grace_left)
    pmt, pmt_rate = keep_payment, None
    p0, k0 = None, 0
    g = 1 + Decimal(loan.step_pct or 0) / 100
    custom = loan.custom or []
    for i, due in enumerate(dues):
        if bal <= 0:
            break
        ann = rate_on(loan, prev)
        intr = r2(bal * factor(loan.day_count, prev, due, ann))
        last = i == n - 1
        if loan.method == 'flat':   # the interest of the whole tenor on the original amount, in equal parts (the last takes the rounding)
            tot_flat = r2(Decimal(loan.principal) * ann * len(due_dates(loan)) / 1200)
            each = r2(tot_flat / len(due_dates(loan)))
            intr = r2(tot_flat - each * (len(due_dates(loan)) - 1)) if start_no + i == len(due_dates(loan)) else each
        if i < grace_left:
            princ = D0
        elif loan.method == 'custom':
            princ = r2(Decimal(str(custom[start_no - 1 + i]['principal']))) if start_no - 1 + i < len(custom) else bal
        elif loan.method == 'bullet':
            princ = bal if last else D0
        elif loan.method in ('equal_principal', 'flat'):
            if p0 is None:
                p0 = r2(bal / (n - i))
            princ = p0
        elif loan.method == 'step':
            k = i - grace_left
            if pmt is None or pmt_rate != ann:
                pmt, pmt_rate, k0 = _step_base(bal, ann, n - i, loan.step_pct), ann, k
            princ = r2(r2(pmt * g ** ((k - k0) // 12)) - intr)
        else:   # annuity: the instalment is worked out again when the rate changes (the tenor stays)
            if pmt is None or (pmt_rate is not None and pmt_rate != ann and keep_payment is None):
                pmt, pmt_rate = annuity(bal, ann, n - i), ann
            elif pmt_rate is None:
                pmt_rate = ann
            princ = r2(pmt - intr)
        if last or princ >= bal:
            princ = bal
        princ = max(D0, princ)
        rows.append({'no': start_no + i, 'date': due.isoformat(), 'opening': str(r2(bal)), 'principal': str(princ), 'interest': str(intr),
                     'payment': str(r2(princ + intr)), 'closing': str(r2(bal - princ)), 'rate': str(ann), 'entry': None})
        bal = r2(bal - princ)
        prev = due
    if keep_payment is not None and bal > 0:   # the old instalment did not clear it within the dates: one more instalment at the end
        due = S.add_months(prev, 1)
        intr = r2(bal * factor(loan.day_count, prev, due, rate_on(loan, prev)))
        rows.append({'no': start_no + len(rows), 'date': due.isoformat(), 'opening': str(bal), 'principal': str(bal), 'interest': str(intr),
                     'payment': str(r2(bal + intr)), 'closing': '0.00', 'rate': str(rate_on(loan, prev)), 'entry': None})
    return rows


def build(loan):
    """the whole schedule from the drawdown"""
    must(loan.principal and loan.principal > 0, 'Enter the amount of the loan.', 'principal')
    dues = due_dates(loan)
    must(dues, 'Enter the tenor (or the bank\'s schedule).', 'months')
    must(dues[0] > loan.start, 'The first instalment is after the drawdown.', 'first_due')
    if loan.method == 'custom':
        tot = r2(sum((Decimal(str(x['principal'])) for x in loan.custom), D0))
        must(tot == r2(loan.principal), f'The bank\'s schedule repays {tot:,.2f}, the loan is {loan.principal:,.2f}.', 'custom')
    must(loan.grace_months < len(dues), 'The grace months are less than the tenor.', 'grace_months')
    return _rows(loan, r2(loan.principal), loan.start, dues, int(loan.grace_months))


def _f(x, k):
    return Decimal(str(x[k]))


def outstanding(loan, on):
    """the principal still owed on a date (from the schedule and the events)"""
    if loan.status == 'draft' or on < loan.start:
        return D0
    bal = r2(loan.principal)
    for x in loan.schedule or []:
        if date.fromisoformat(x['date']) <= on:
            bal = _f(x, 'closing')
    nxt = [x for x in loan.schedule or [] if date.fromisoformat(x['date']) > on]
    if nxt:
        return _f(nxt[0], 'opening')
    return bal if loan.status != 'closed' else D0


def split(loan, on):
    out = outstanding(loan, on)
    cur = r2(sum((_f(x, 'principal') for x in loan.schedule or [] if on < date.fromisoformat(x['date']) <= S.add_months(on, 12)), D0))
    cur = min(cur, out)
    return {'outstanding': out, 'current': cur, 'non_current': r2(out - cur)}


# ------------------------------------------------------------------ effective interest (arrangement fee)
def _years(loan, d1, d2):
    """the time between two dates in years by the loan's day count (30/360: whole months are twelfths)"""
    if loan.day_count == '30/360':
        return Decimal(days360(d1, d2)) / 360
    return Decimal((d2 - d1).days) / (360 if loan.day_count == 'act/360' else 365)


def _eir(loan):
    """the yearly effective rate: the instalments discounted to the net amount received (principal − fee)"""
    net = Decimal(loan.principal) - Decimal(loan.fee)
    flows = [(date.fromisoformat(x['date']), _f(x, 'payment')) for x in loan.schedule]

    def pv(e):
        return sum((p / (1 + e) ** _years(loan, loan.start, d) for d, p in flows), D0)
    lo, hi = Decimal('-0.5'), Decimal('2')
    for _ in range(90):
        mid = (lo + hi) / 2
        if pv(mid) > net:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def fee_spread(loan):
    """the fee taken to interest at each instalment: effective interest − contractual interest (or the fee / number of instalments)"""
    rows = loan.schedule or []
    fee = r2(loan.fee or 0)
    if not fee or not rows:
        return [D0] * len(rows)
    if loan.fee_method == 'straight':
        each = r2(fee / len(rows))
        out = [each] * len(rows)
        out[-1] = r2(fee - each * (len(rows) - 1))
        return out
    e = _eir(loan)
    loan.eir = r2(e * 100 * 10000) / 10000
    carrying, prev, out = Decimal(loan.principal) - fee, loan.start, []
    for x in rows:
        d = date.fromisoformat(x['date'])
        ie = r2(carrying * ((1 + e) ** _years(loan, prev, d) - 1))
        out.append(r2(ie - _f(x, 'interest')))
        carrying = carrying + ie - _f(x, 'payment')
        prev = d
    out[-1] = r2(fee - sum(out[:-1], D0))
    return out


# ------------------------------------------------------------------ posting
def _taken(loan):
    return loan.direction == 'taken'


@transaction.atomic
def start_loan(loan, user=None, manager=False):
    """the drawdown: the bank receives the loan less the fee (taken) or pays it out (given); the schedule is fixed"""
    must(loan.status == 'draft', 'The loan is already running.')
    must(not loan.fee or loan.fee_account_id, 'Choose the account the fee is deferred on.', 'fee_account')
    loan.schedule = build(loan)
    fee = r2(loan.fee or 0)
    P = r2(loan.principal)
    if _taken(loan):
        ls = [{'account': loan.journal.account, 'debit': r2(P - fee), 'description': f'Loan {loan.name} drawdown'},
              {'account': loan.loan_account, 'credit': P, 'partner': loan.partner, 'description': f'Loan {loan.name}'}]
        if fee:
            ls.append({'account': loan.fee_account, 'debit': fee, 'description': f'Loan {loan.name} arrangement fee'})
    else:
        ls = [{'account': loan.loan_account, 'debit': P, 'partner': loan.partner, 'description': f'Loan {loan.name}'},
              {'account': loan.journal.account, 'credit': r2(P - fee), 'description': f'Loan {loan.name} paid out'}]
        if fee:
            ls.append({'account': loan.fee_account, 'credit': fee, 'description': f'Loan {loan.name} fee received'})
    loan.number = loan.number or S.next_number('LN', on=getattr(loan, 'date', None))
    e = S.make_entry(loan.journal, loan.start, ls, narration=f'Loan {loan.number} {loan.name} – drawdown', reference=loan.number, source='treasury',
                     source_ref=f'LN{loan.pk}', partner=loan.partner, branch=loan.branch, user=user, manager=manager)
    spread = fee_spread(loan)
    for x, s in zip(loan.schedule, spread):
        x['fee'] = str(s)
    loan.events = [{'date': loan.start.isoformat(), 'kind': 'drawdown', 'amount': str(P), 'entry': e.number}]
    loan.status = 'active'
    loan.save()
    return e


def _post_row(loan, x, user, manager=False):
    d = date.fromisoformat(x['date'])
    princ, intr, pay = _f(x, 'principal'), _f(x, 'interest'), _f(x, 'payment')
    fee = Decimal(str(x.get('fee') or 0))
    if _taken(loan):
        ls = [{'account': loan.loan_account, 'debit': princ, 'partner': loan.partner, 'description': f'Instalment {x["no"]} principal'},
              {'account': loan.interest_account, 'debit': intr, 'description': f'Instalment {x["no"]} interest'},
              {'account': loan.journal.account, 'credit': pay, 'description': f'Loan {loan.number} instalment {x["no"]}'}]
        if fee:
            ls += [{'account': loan.interest_account, 'debit': fee, 'description': f'Arrangement fee spread {x["no"]}'},
                   {'account': loan.fee_account, 'credit': fee, 'description': f'Arrangement fee spread {x["no"]}'}]
    else:
        ls = [{'account': loan.journal.account, 'debit': pay, 'description': f'Loan {loan.number} instalment {x["no"]}'},
              {'account': loan.loan_account, 'credit': princ, 'partner': loan.partner, 'description': f'Instalment {x["no"]} principal'},
              {'account': loan.interest_account, 'credit': intr, 'description': f'Instalment {x["no"]} interest'}]
        if fee:
            ls += [{'account': loan.fee_account, 'debit': fee, 'description': f'Fee spread {x["no"]}'},
                   {'account': loan.interest_account, 'credit': fee, 'description': f'Fee spread {x["no"]}'}]
    e = S.make_entry(loan.journal, d, ls, narration=f'Loan {loan.number} – instalment {x["no"]} of {len(loan.schedule)}', reference=loan.number,
                     source='treasury', source_ref=f'LN{loan.pk}', partner=loan.partner, branch=loan.branch, user=user, manager=manager)
    x['entry'] = e.number
    return e


@transaction.atomic
def post_due(loan, upto, user=None, manager=False):
    """every instalment due up to the date posted: principal off the loan, interest (and the fee spread) to interest, the payment from the bank"""
    must(loan.status == 'active', 'Start the loan first.')
    made = []
    for x in loan.schedule:
        if not x.get('entry') and date.fromisoformat(x['date']) <= upto:
            made.append(_post_row(loan, x, user, manager=manager))
    if loan.schedule and all(x.get('entry') for x in loan.schedule):
        loan.status = 'closed'
    loan.save(update_fields=['schedule', 'status'])
    return made


def _last_posted(loan):
    done = [x for x in loan.schedule if x.get('entry')]
    return (date.fromisoformat(done[-1]['date']), _f(done[-1], 'closing')) if done else (loan.start, r2(loan.principal))


@transaction.atomic
def accrue(loan, on, user=None, manager=False):
    """the interest from the last instalment to the month end, reversed the next day (the instalment then takes the whole interest)"""
    must(loan.status == 'active', 'Start the loan first.')
    last, bal = _last_posted(loan)
    must(last < on, 'Nothing to accrue – an instalment is posted on or after that date.')
    must(not any(not x.get('entry') and date.fromisoformat(x['date']) <= on for x in loan.schedule), 'Post the instalments due first.')
    amt = r2(bal * factor(loan.day_count, last, on, rate_on(loan, last)))
    must(amt > 0, 'No interest to accrue.')
    ls = ([{'account': loan.interest_account, 'debit': amt}, {'account': loan.accrued_account, 'credit': amt}] if _taken(loan) else
          [{'account': loan.accrued_account, 'debit': amt}, {'account': loan.interest_account, 'credit': amt}])
    for x in ls:
        x['description'] = f'Interest {last:%d/%m/%Y}–{on:%d/%m/%Y} on {bal:,.2f}'
    e = S.make_entry(_gj(), on, ls, narration=f'Loan {loan.number} – interest accrued to {on:%d/%m/%Y}', reference=loan.number, source='treasury',
                     source_ref=f'LN{loan.pk}', branch=loan.branch, user=user, manager=manager)
    S.reverse_entry(e, on + timedelta(days=1), user, f'Reversal of the interest accrued at {on:%d/%m/%Y}')
    loan.events = list(loan.events or []) + [{'date': on.isoformat(), 'kind': 'accrual', 'amount': str(amt), 'entry': e.number}]
    loan.save(update_fields=['events'])
    return e, amt


def _regenerate(loan, frm, bal, keep_payment=None, months=None):
    """the instalments not yet posted worked out again from a date and a balance"""
    done = [x for x in loan.schedule if x.get('entry')]
    rest = [date.fromisoformat(x['date']) for x in loan.schedule if not x.get('entry')]
    if months is not None:
        start = rest[0] if rest else S.add_months(frm, 1)
        rest = [S.add_months(start, i) for i in range(int(months))]
    if loan.method == 'custom' and months is not None:
        must(False, 'A loan on the bank\'s own schedule is restructured by changing the schedule.')
    new = _rows(loan, bal, frm, rest, 0, start_no=len(done) + 1, keep_payment=keep_payment) if bal > 0 else []
    loan.schedule = done + new
    spread_rest = D0
    if loan.fee:
        spent = sum((Decimal(str(x.get('fee') or 0)) for x in done), D0)
        left = r2(Decimal(loan.fee) - spent)
        if new and left:
            each = r2(left / len(new))
            for i, x in enumerate(new):
                x['fee'] = str(each if i < len(new) - 1 else r2(left - each * (len(new) - 1)))
        spread_rest = left if not new else D0
    return spread_rest


@transaction.atomic
def prepay(loan, on, amount, mode='tenor', penalty=D0, user=None, manager=False):
    """part of the loan repaid early: the interest since the last instalment, the principal and any penalty; the schedule continues from the new
    balance – the same instalment over fewer months ('tenor') or a lower instalment over the same months ('emi')"""
    must(loan.status == 'active', 'Start the loan first.')
    must(not any(not x.get('entry') and date.fromisoformat(x['date']) <= on for x in loan.schedule), 'Post the instalments due up to that date first.')
    last, bal = _last_posted(loan)
    amount = r2(Decimal(str(amount)))
    must(0 < amount <= bal, f'At most {bal:,.2f} is outstanding.', 'amount')
    intr = r2(bal * factor(loan.day_count, last, on, rate_on(loan, last))) if on > last else D0
    penalty = r2(Decimal(str(penalty or 0)))
    nxt = next((x for x in loan.schedule if not x.get('entry')), None)
    keep = _f(nxt, 'payment') if (mode == 'tenor' and nxt) else None
    new_bal = r2(bal - amount)
    if _taken(loan):
        ls = [{'account': loan.loan_account, 'debit': amount, 'partner': loan.partner, 'description': 'Prepayment'},
              {'account': loan.interest_account, 'debit': intr, 'description': f'Interest {last:%d/%m/%Y}–{on:%d/%m/%Y}'},
              {'account': loan.journal.account, 'credit': r2(amount + intr + penalty), 'description': f'Loan {loan.number} prepayment'}]
        if penalty:
            from .banking import charges_account
            ls.append({'account': charges_account(), 'debit': penalty, 'description': 'Prepayment fee'})
    else:
        ls = [{'account': loan.journal.account, 'debit': r2(amount + intr + penalty), 'description': f'Loan {loan.number} prepayment'},
              {'account': loan.loan_account, 'credit': amount, 'partner': loan.partner, 'description': 'Prepayment'},
              {'account': loan.interest_account, 'credit': r2(intr + penalty), 'description': f'Interest {last:%d/%m/%Y}–{on:%d/%m/%Y}'}]
    e = S.make_entry(loan.journal, on, ls, narration=f'Loan {loan.number} – prepayment {amount:,.2f}', reference=loan.number, source='treasury',
                     source_ref=f'LN{loan.pk}', partner=loan.partner, branch=loan.branch, user=user, manager=manager)
    # the prepayment is a posted row of its own so the schedule shows it; the rest starts from the prepayment date
    done = [x for x in loan.schedule if x.get('entry')]
    marker = {'no': len(done) + 1, 'date': on.isoformat(), 'opening': str(bal), 'principal': str(amount), 'interest': str(intr), 'payment': str(r2(amount + intr)),
              'closing': str(new_bal), 'rate': str(rate_on(loan, last)), 'entry': e.number, 'kind': 'prepayment', 'fee': '0'}
    rest_dates = [x for x in loan.schedule if not x.get('entry')]
    loan.schedule = done + [marker] + rest_dates
    left_fee = _regenerate(loan, on, new_bal, keep_payment=keep)
    loan.events = list(loan.events or []) + [{'date': on.isoformat(), 'kind': 'prepayment', 'amount': str(amount), 'mode': mode, 'entry': e.number}]
    if new_bal <= 0:
        _close(loan, on, left_fee, user, manager=manager)
    loan.save()
    return e


def _close(loan, on, left_fee, user, manager=False):
    if left_fee:
        ls = ([{'account': loan.interest_account, 'debit': left_fee}, {'account': loan.fee_account, 'credit': left_fee}] if _taken(loan) else
              [{'account': loan.fee_account, 'debit': left_fee}, {'account': loan.interest_account, 'credit': left_fee}])
        S.make_entry(_gj(), on, ls, narration=f'Loan {loan.number} – rest of the arrangement fee at settlement', reference=loan.number, source='treasury',
                     source_ref=f'LN{loan.pk}', branch=loan.branch, user=user, manager=manager)
    loan.status = 'closed'


@transaction.atomic
def settle(loan, on, penalty=D0, user=None, manager=False):
    last, bal = _last_posted(loan)
    return prepay(loan, on, bal, 'tenor', penalty, user, manager=manager)


@transaction.atomic
def change_rate(loan, frm, new_rate, user=None):
    """a new yearly rate (benchmark + margin for a floating loan) from a date: the instalments after it are worked out again (same tenor)"""
    must(loan.status == 'active', 'Start the loan first.')
    rate = Decimal(str(new_rate)) + (Decimal(loan.margin) if loan.rate_type == 'floating' else D0)
    loan.rates = [x for x in (loan.rates or []) if date.fromisoformat(str(x['from'])) != frm] + [{'from': frm.isoformat(), 'rate': str(rate)}]
    last, bal = _last_posted(loan)
    _regenerate(loan, last, bal)
    loan.events = list(loan.events or []) + [{'date': frm.isoformat(), 'kind': 'rate', 'amount': str(rate)}]
    loan.save()
    return rate


@transaction.atomic
def restructure(loan, on, months, rate=None, user=None):
    """the rest of the loan spread over a new number of instalments (and a new rate)"""
    must(loan.status == 'active', 'Start the loan first.')
    must(months and months > 0, 'Enter the new number of instalments.', 'months')
    if rate is not None:
        loan.rates = list(loan.rates or []) + [{'from': on.isoformat(), 'rate': str(rate)}]
    last, bal = _last_posted(loan)
    _regenerate(loan, last, bal, months=months)
    loan.events = list(loan.events or []) + [{'date': on.isoformat(), 'kind': 'restructuring', 'amount': str(months)}]
    loan.save()
    return loan


def gl_tie(on):
    """the loans' outstanding principal by loan account against the general ledger"""
    out = {}
    for ln in Loan.objects.exclude(status='draft').select_related('loan_account'):
        k = ln.loan_account
        sign = -1 if _taken(ln) else 1
        out.setdefault(k, D0)
        out[k] += outstanding(ln, on) * sign
    rows = []
    for a, sched in out.items():
        gl = S.balance(a, on)
        rows.append({'account': a, 'schedules': r2(sched), 'gl': gl, 'difference': r2(gl - sched)})
    return rows


# ------------------------------------------------------------------ fixed deposits
@transaction.atomic
def place_deposit(fd, user=None, manager=False):
    must(fd.status == 'draft', 'The deposit is already placed.')
    must(fd.maturity > fd.start, 'The maturity is after the start.', 'maturity')
    fd.number = fd.number or S.next_number('FD', on=getattr(fd, 'date', None))
    e = S.make_entry(fd.journal, fd.start, [{'account': fd.deposit_account, 'debit': r2(fd.principal), 'description': f'Fixed deposit {fd.reference}'},
                                            {'account': fd.journal.account, 'credit': r2(fd.principal), 'description': f'Fixed deposit {fd.reference}'}],
                     narration=f'Fixed deposit {fd.number} placed', reference=fd.reference, source='treasury', source_ref=f'FD{fd.pk}', user=user, manager=manager)
    fd.entries = [e.number]
    fd.status, fd.accrued_to = 'placed', fd.start
    fd.save()
    return e


def fd_interest(fd, d1, d2):
    return r2(Decimal(fd.principal) * factor(fd.day_count, d1, d2, fd.rate))


@transaction.atomic
def accrue_deposit(fd, on, user=None, manager=False):
    """the interest earned from the last accrual to the date (Dr interest receivable / Cr interest income)"""
    must(fd.status == 'placed', 'Place the deposit first.')
    on = min(on, fd.maturity)
    must(on > fd.accrued_to, 'Already accrued to that date.')
    amt = fd_interest(fd, fd.start, on) - fd.accrued
    if amt:
        e = S.make_entry(_gj(), on, [{'account': fd.accrued_account, 'debit': amt}, {'account': fd.income_account, 'credit': amt}],
                         narration=f'Fixed deposit {fd.number} interest to {on:%d/%m/%Y}', reference=fd.reference, source='treasury', source_ref=f'FD{fd.pk}', user=user, manager=manager)
        fd.entries = list(fd.entries or []) + [e.number]
    fd.accrued, fd.accrued_to = r2(fd.accrued + amt), on
    fd.save()
    return amt


def _company_today():
    """v1.106.9 the company's day (its time zone)"""
    try:
        from AttendancePlus.engine import today
        return today()
    except Exception:   # noqa: BLE001
        from django.utils.timezone import localdate
        return localdate()


@transaction.atomic
def mature_deposit(fd, user=None, renew=False, manager=False):
    """at maturity the bank pays the principal and the interest: the accrued interest cleared, the rest to income"""
    must(fd.status == 'placed', 'Place the deposit first.')
    must(fd.maturity <= _company_today(), f'The deposit matures on {fd.maturity:%d/%m/%Y}: it is matured on or after that day '
         '(the bank pays then – the entry was dated a day still to come).')   # v1.106.9
    total = fd_interest(fd, fd.start, fd.maturity)
    rest = r2(total - fd.accrued)
    ls = [{'account': fd.journal.account, 'debit': r2(fd.principal + total), 'description': f'Fixed deposit {fd.reference} matured'},
          {'account': fd.deposit_account, 'credit': r2(fd.principal)}, {'account': fd.accrued_account, 'credit': fd.accrued}, {'account': fd.income_account, 'credit': rest}]
    e = S.make_entry(fd.journal, fd.maturity, ls, narration=f'Fixed deposit {fd.number} matured – interest {total:,.2f}', reference=fd.reference,
                     source='treasury', source_ref=f'FD{fd.pk}', user=user, manager=manager)
    fd.entries = list(fd.entries or []) + [e.number]
    fd.status = 'matured'
    fd.save()
    return total


# ------------------------------------------------------------------ facilities and letters of credit / guarantee
def facility_use(f, on):
    """what is used of a facility: its loans outstanding, open LC / LG and the overdraft used"""
    loans = r2(sum((outstanding(x, on) for x in f.loans.exclude(status='draft')), D0))
    lclg = r2(sum((x.amount * (S.fx(x.currency, on) if x.currency else 1) for x in f.lclgs.filter(status='open', issued__lte=on)), D0))
    od = D0
    if f.journal_id and f.journal.account_id:
        b = S.balance(f.journal.account, on)
        od = r2(-b) if b < 0 else D0
    used = r2(loans + lclg + od)
    return {'loans': loans, 'lclg': lclg, 'overdraft': od, 'used': used, 'available': r2(f.limit - used)}


def _margin_account(x):
    return x.margin_account or _role('lc_margin', '1315', 'Margin deposits (LC / LG)', 'current_asset', 'تأمينات نقدية (اعتمادات وضمانات)')


@transaction.atomic
def issue_lclg(x, user=None, manager=False):
    """the bank issues the LC / LG: the cash margin blocked from the bank account and the commission charged"""
    must(x.status == 'draft', 'Already issued.')
    must(x.expiry > x.issued, 'The expiry is after the issue date.', 'expiry')
    if x.facility_id:
        u = facility_use(x.facility, x.issued)
        must(u['available'] >= x.amount, f'The facility {x.facility} has {u["available"]:,.2f} available, the {x.get_kind_display().lower()} is {x.amount:,.2f}.')
    rate = S.fx(x.currency, x.issued) if x.currency else Decimal(1)
    margin = r2(x.amount * rate * Decimal(x.margin_pct) / 100)
    ls = []
    if margin:
        ls += [{'account': _margin_account(x), 'debit': margin, 'description': f'{x} margin {x.margin_pct}%'},
               {'account': x.journal.account, 'credit': margin, 'description': f'{x} margin'}]
    if x.commission:
        from .banking import charges_account
        ls += [{'account': charges_account(), 'debit': r2(x.commission), 'description': f'{x} commission'},
               {'account': x.journal.account, 'credit': r2(x.commission), 'description': f'{x} commission'}]
    if ls:
        e = S.make_entry(x.journal, x.issued, ls, narration=f'{x} issued', reference=x.number, source='treasury', source_ref=f'LC{x.pk}', partner=x.partner, user=user, manager=manager)
        x.entries = [e.number]
    x.status = 'open'
    x.save()
    return x


@transaction.atomic
def release_lclg(x, on, status='released', user=None, manager=False):
    """the LC is used or the LG released / expired: the cash margin comes back to the bank account"""
    must(x.status == 'open', 'Only an open LC / LG is closed.')
    rate = S.fx(x.currency, x.issued) if x.currency else Decimal(1)
    margin = r2(x.amount * rate * Decimal(x.margin_pct) / 100)
    if margin:
        e = S.make_entry(x.journal, on, [{'account': x.journal.account, 'debit': margin, 'description': f'{x} margin back'},
                                         {'account': _margin_account(x), 'credit': margin, 'description': f'{x} margin back'}],
                         narration=f'{x} {dict(LcLg._meta.get_field("status").choices)[status].lower()}', reference=x.number, source='treasury', source_ref=f'LC{x.pk}',
                         partner=x.partner, user=user, manager=manager)
        x.entries = list(x.entries or []) + [e.number]
    x.status = status
    x.save()
    return x


def daily(on=None):
    """nightly: instalments due posted, deposits accrued at month end – only for loans and deposits switched to automatic (none by default)"""
    return 0
