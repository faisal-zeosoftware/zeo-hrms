"""v1.89.0 (#198) – payment terms: the due dates and amounts of a document.

Before 1.89.0 the due date used only "days" – "End of month + days", "Advance", "Post-dated cheques" and "number of payments" were
ignored. `schedule()` reads the term's lines (a split term) or, for a term without lines, its kind / days / number of payments:
    net       n payments of 1/n, every `days` days after the invoice (1 payment: invoice + days)
    eom       end of the invoice month + days
    advance   1 payment: the order / invoice date; 2 payments: 50 % advance, 50 % on delivery (as the seed "50% advance, 50% on delivery")
    cheques   n cheques of 1/n: invoice + days/n, + 2·days/n … (e.g. 4 cheques over 90 days)
Each instalment: {'seq', 'due' (date), 'pct', 'amount', 'label'}. The early-payment discount: (until, amount) or (None, 0).
"""
from calendar import monthrange
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal('0.01')


def _eom(d):
    return date(d.year, d.month, monthrange(d.year, d.month)[1])


def _base(basis, doc_date, delivery=None, order_date=None):
    if basis == 'eom':
        return _eom(doc_date)
    if basis == 'delivery':
        return delivery or doc_date
    if basis == 'advance':
        return min(order_date or doc_date, doc_date)
    return doc_date


def lines_of(term):
    """[(pct, basis, days, label)] of a term"""
    if term is None:
        return [(Decimal(100), 'invoice', 30, '')]
    ls = list(term.lines.all()) if term.pk else []
    if ls:
        return [(Decimal(l.percent), l.basis, int(l.days), l.label) for l in ls]
    n = max(int(term.instalments or 1), 1)
    days = int(term.days or 0)
    if term.kind == 'eom':
        return [(Decimal(100), 'eom', days, '')]
    if term.kind == 'advance':
        if n >= 2:
            return [(Decimal(50), 'advance', 0, 'Advance'), (Decimal(50), 'delivery', 0, 'On delivery')]
        return [(Decimal(100), 'advance', 0, 'Advance')]
    if term.kind == 'cheques':
        step = max(days // n, 1) if days else 30
        return [(Decimal(100) / n, 'invoice', step * (i + 1), f'Cheque {i + 1}') for i in range(n)]
    if n > 1:   # net, several payments: every `days` days
        return [(Decimal(100) / n, 'invoice', days * (i + 1), f'Payment {i + 1}') for i in range(n)]
    return [(Decimal(100), 'invoice', days, '')]


def schedule(term, doc_date, total, delivery=None, order_date=None):
    total = Decimal(total or 0)
    rows, given = [], Decimal(0)
    ls = lines_of(term)
    pct_sum = sum(p for p, *_ in ls) or Decimal(100)
    for i, (pct, basis, days, label) in enumerate(ls):
        if i == len(ls) - 1:
            amt = total - given   # the last instalment takes the rounding
        else:
            amt = (total * pct / pct_sum).quantize(CENT, ROUND_HALF_UP)
            given += amt
        due = _base(basis, doc_date, delivery, order_date) + timedelta(days=days)
        rows.append({'seq': i + 1, 'due': due, 'pct': float(round(pct * 100 / pct_sum, 4)), 'amount': amt, 'label': label})
    return rows


def discount(term, doc_date, total):
    """the early-payment discount: (pay by, amount) – or (None, 0)"""
    if term is None or not term.discount_pct or not term.discount_days:
        return None, Decimal(0)
    return doc_date + timedelta(days=int(term.discount_days)), (Decimal(total or 0) * Decimal(term.discount_pct) / 100).quantize(CENT, ROUND_HALF_UP)


def as_json(rows):
    return [{**r, 'due': r['due'].isoformat(), 'amount': str(r['amount'])} for r in rows]


def from_json(rows):
    out = []
    for r in rows or []:
        try:
            out.append({**r, 'due': date.fromisoformat(str(r['due'])[:10]), 'amount': Decimal(str(r['amount']))})
        except (KeyError, ValueError):
            continue
    return out


def open_instalments(sched, total, balance):
    """what is still open of each instalment: the paid part (total − balance) settles the earliest instalments first"""
    rows = from_json(sched) if sched and isinstance(sched[0].get('due'), str) else (sched or [])
    paid = Decimal(total or 0) - Decimal(balance or 0)
    out = []
    for r in rows:
        take = min(max(paid, Decimal(0)), r['amount'])
        paid -= take
        left = r['amount'] - take
        if left > Decimal('0.005'):
            out.append({**r, 'open': left})
    return out


def text(term, lang='en'):
    if term is None:
        return ''
    if lang == 'ar' and term.text_ar:
        return term.text_ar
    return term.text or term.name


def term_for(partner, sale=True):
    """the partner's term: customer term for sales, supplier term (else the customer term) for purchases"""
    if partner is None:
        return None
    if not sale and getattr(partner, 'supplier_term_id', None):
        return partner.supplier_term
    return getattr(partner, 'payment_term', None)
