"""v1.94.0 (#229) interest / late fees on overdue customer invoices.

Set-up: the rate (% of the overdue amount per month, counted by day as days / 30), the days after the due date before it starts, the smallest fee
and the tax code on the fee (empty: no VAT). A late-fee invoice names the invoice it charges (source late_fee, source_ref the invoice id), so the next
charge counts only the days since the last one – an invoice is never charged twice for the same days."""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction

from . import services as S
from .models import Document

must, r2 = S.must, S.r2
D0 = Decimal(0)
SOURCE = 'late_fee'


def _st():
    return S.settings()


def last_charged(doc):
    x = Document.objects.filter(source=SOURCE, source_ref=str(doc.pk)).exclude(status='cancelled').order_by('-date').first()
    return x.date if x else None


def fee_for(doc, on):
    """(days charged, fee) for one invoice on a date"""
    st = _st()
    rate = Decimal(st.late_fee_rate or 0)
    if not rate or doc.kind != 'invoice' or doc.status not in ('posted', 'part_paid') or not (doc.balance or 0) > 0 or not doc.due_date:
        return 0, D0
    start = doc.due_date + timedelta(days=int(st.late_fee_grace or 0))
    last = last_charged(doc)
    if last and last > start:
        start = last
    days = (on - start).days
    if days <= 0:
        return 0, D0
    fee = r2(Decimal(doc.balance) * rate / 100 * days / 30)
    if fee < Decimal(st.late_fee_min or 0):
        return days, D0
    return days, fee


def overdue(on, partner=None):
    qs = Document.objects.filter(kind='invoice', status__in=('posted', 'part_paid'), balance__gt=0, due_date__lt=on).exclude(source=SOURCE)
    if partner:
        qs = qs.filter(partner=partner)
    out = []
    for d in qs.select_related('partner').order_by('partner__name', 'due_date'):
        days, fee = fee_for(d, on)
        if days > 0:
            out.append({'doc': d, 'days': days, 'overdue_days': (on - d.due_date).days, 'fee': fee, 'last': last_charged(d)})
    return out


@transaction.atomic
def charge(docs, on, user=None):
    """a late-fee invoice for each invoice with a fee due on the date → the invoices made"""
    from .app import h_make_doc
    must(Decimal(_st().late_fee_rate or 0) > 0, 'Set the late fee rate first (Accounting set-up › Late fees).')
    acc = S.account('late_fee')
    made = []
    for d in docs:
        days, fee = fee_for(d, on)
        if not fee:
            continue
        ln = {'description': f'Late payment charge on {d.number}: {days} days on {d.balance:,.2f} at {_st().late_fee_rate}% a month',
              'qty': 1, 'price': fee, 'account_code': acc.code}
        if _st().late_fee_tax:
            ln['tax_code'] = _st().late_fee_tax
        else:
            ln['tax_code'] = 'OS'
        made.append(h_make_doc(kind='invoice', partner_id=d.partner_id, date=on, lines=[ln], currency=d.currency or '', reference=d.number or '',
                               branch_id=d.branch_id, source=SOURCE, source_ref=d.pk, user=user))
    return made
