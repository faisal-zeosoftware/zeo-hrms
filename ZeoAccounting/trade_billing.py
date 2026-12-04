"""v1.89.0 (#192) – Sales and Purchase without ZEO Accounting ("Invoices are made in" / "Supplier bills are entered in").

  connected   the tax invoice / credit note (Sales) or the supplier bill (Purchase) is sent to Odoo / Zoho Books as a document – there it
              gets its number, VAT and e-invoicing; ZEO keeps the number it was given (the Sales "tax invoice" shows it)
  export      ZEO Sales prints the tax invoice with its own numbering and VAT; the journal of each document waits in
              Accounting integration › Journals for the Excel / CSV export (or a pull by another application)
One journal per document (the same path as the Projects invoices – projects_billing.py):
  invoice      Dr customer receivable / Cr sales income (per line, the line's account or the mapped one) / Cr VAT output
  credit note  the same, the other way
  bill         Dr purchases / GRNI (per line) / Dr VAT input / Cr supplier payable
  debit note   the same, the other way
"""
import logging
from decimal import Decimal

from django.db import transaction

from . import services as S
from .models import JournalBatch

log = logging.getLogger(__name__)

TRADE_ACCOUNTS = [   # (key, label, side, default account, group)
    ('receivable', 'Customer receivable (Sales)', 'debit', '1200', 'Sales and Purchase – balances'),
    ('vat_output', 'VAT output (Sales tax invoices)', 'credit', '2210', 'Sales and Purchase – balances'),
    ('income', 'Sales income (lines without an account)', 'credit', '4000', 'Sales and Purchase – income and costs'),
    ('payable', 'Supplier payable (Purchase)', 'credit', '2100', 'Sales and Purchase – balances'),
    ('vat_input', 'VAT input (supplier bills)', 'debit', '1350', 'Sales and Purchase – balances'),
    ('purchases', 'Purchases (lines without an account)', 'debit', '5100', 'Sales and Purchase – income and costs'),
    # v1.106.13 (H14) the payments recorded on a ZEO tax invoice / supplier bill (Record payment)
    ('bank', 'Bank (payments recorded in Sales / Purchase)', 'debit', '1010', 'Sales and Purchase – balances'),
]
DEFAULT = {k: a for k, _, _, a, _ in TRADE_ACCOUNTS}
SOURCES = ('sal_invoice', 'pur_bill', 'sal_payment', 'pur_payment')
CENT = Decimal('0.01')


def q2(v):
    return Decimal(v or 0).quantize(CENT, rounding='ROUND_HALF_UP')


class TradeBuilder(S.Builder):
    def acct(self, key):
        a, lvl = self.accts.find('trade', key, 'debit', None, None, None, '')
        if not a:
            a, lvl = self.accts.find('trade', key, 'credit', None, None, None, DEFAULT.get(key, ''))
        return a, lvl

    def put(self, key, label, amount, side, account=None, group=None, partner=None, tags=None):
        a, lvl = (account, None) if account else self.acct(key)
        role = {'receivable': 'receivable', 'payable': 'payable', 'vat_output': 'vat_output', 'vat_input': 'vat_input'}.get(key, 'income_other')
        if a and q2(amount):
            self.extra.setdefault('doc', {}).setdefault('roles', {})[a] = role
        self.add(a, label, amount, side, cost=True, level=lvl, group=group or key, partner=partner if key in ('receivable', 'payable') else None,
                 tags=tags or None)   # v1.93.0 (#165) {"project": id} – the project dimension in ZEO Accounting


def _rate(doc, v):
    return q2(Decimal(v or 0))   # amounts are in the company currency (the order's currency is the company's for these modes)


def build_sal_invoice(pk, user=None):
    from ZeoSales.models import TaxInvoice
    d = TaxInvoice.objects.select_related('partner').filter(pk=pk).first()
    if d is None:
        raise S.Refused(f'Sales tax invoice #{pk} not found.', 404)
    if d.status == 'cancelled':
        raise S.Refused(f'{d.number} is cancelled.')
    credit = d.kind == 'credit'
    cust = d.partner
    ref = d.number or f'SAL-{d.pk}'
    b = TradeBuilder('sal_invoice', d.pk, f'{d.get_kind_display()} {ref} – {cust.name}'[:200], d.date, ref)
    b.put('receivable', f'{cust.name} – {ref}', d.total, 'credit' if credit else 'debit', partner=cust.pk)
    rates = {}
    pj = getattr(d.order, 'project_id', None) if d.order_id else None
    for ln in d.lines.filter(row_type='item', optional=False).order_by('sequence', 'id'):
        label = (ln.description or ref)[:200]
        b.put('income', label, ln.net, 'debit' if credit else 'credit', account=ln.account_code or None, group=f'line-{ln.pk}',
              tags={'project': pj} if pj else None)
        rates[label] = float(ln.vat_rate)
    b.put('vat_output', f'VAT – {ref}', d.vat, 'debit' if credit else 'credit')
    b.extra = {'sal_id': d.pk, 'doc': {**b.extra.get('doc', {}), 'kind': 'credit_note' if credit else 'invoice', 'number': ref, 'date': str(d.date),
                                       'due': str(d.due_date or d.date), 'party': cust.name, 'description': f'{d.get_kind_display()} {ref}',
                                       'amount': float(d.net), 'vat': float(d.vat), 'total': float(d.total), 'customer_trn': getattr(cust, 'tax_id', '') or '',
                                       'line_rates': rates}}
    return b.save(user)


def build_pur_bill(pk, user=None):
    from ZeoPurchase.models import Bill
    bl = Bill.objects.select_related('order', 'order__supplier').filter(pk=pk).first()
    if bl is None:
        raise S.Refused(f'Purchase bill #{pk} not found.', 404)
    debit = bl.kind == 'debit'
    sup = bl.order.pay_to or bl.order.supplier   # v1.89.0 (#196) bill from / pay to
    ref = bl.supplier_ref or bl.doc_number or f'PB-{bl.pk}'
    b = TradeBuilder('pur_bill', bl.pk, f'{bl.get_kind_display()} {ref} – {sup.name}'[:200], bl.date, ref)
    rates = {}
    pj = getattr(bl.order, 'project_id', None)
    for i, x in enumerate(bl.doc_lines or []):
        label = (x.get('description') or ref)[:200]
        b.put('purchases', label, Decimal(str(x.get('net') or 0)), 'credit' if debit else 'debit', account=x.get('account_code') or None, group=f'line-{i}',
              tags={'project': pj} if pj else None)
        rates[label] = float(x.get('vat_rate') or 0)
    b.put('vat_input', f'VAT – {ref}', bl.vat, 'credit' if debit else 'debit')
    b.put('payable', f'{sup.name} – {ref}', abs(bl.total), 'debit' if debit else 'credit', partner=sup.pk)
    b.extra = {'pur_id': bl.pk, 'doc': {**b.extra.get('doc', {}), 'kind': 'debit' if debit else 'bill', 'number': ref, 'invoice_no': bl.supplier_ref, 'date': str(bl.date),
                                        'due': str(bl.date), 'party': sup.name, 'description': f'Supplier bill {ref}', 'amount': float(bl.net),
                                        'vat': float(bl.vat), 'total': float(abs(bl.total)), 'line_rates': rates}}
    return b.save(user)


def payment_journal(kind, doc, amount, on, user=None):
    """v1.106.13 (H14) Record payment on a ZEO tax invoice (sal_payment: Dr bank / Cr receivable) or a supplier bill kept in Purchase
    (pur_payment: Dr payable / Cr bank). Before, only the invoice / bill had a journal: when ZEO Accounting was switched on later and the
    waiting journals were posted, a paid invoice stayed owed in the books (Trade receivables 5,250 too high)."""
    amt = q2(amount)
    if not amt:
        return None
    if kind == 'sal_payment':
        party, ref = doc.partner, doc.number or f'SAL-{doc.pk}'
    else:
        party, ref = doc.order.pay_to or doc.order.supplier, doc.supplier_ref or doc.doc_number or f'PB-{doc.pk}'
    n = JournalBatch.objects.filter(source=kind, source_id__startswith=f'{doc.pk}-').count() + 1
    b = TradeBuilder(kind, f'{doc.pk}-{n}', f'Payment {ref} – {party.name}'[:200], on, f'{ref}-P{n}')
    if kind == 'sal_payment':
        b.put('bank', f'{ref} paid', amt, 'debit')
        b.put('receivable', f'{party.name} – {ref}', amt, 'credit', partner=party.pk)
    else:
        b.put('payable', f'{party.name} – {ref}', amt, 'debit', partner=party.pk)
        b.put('bank', f'{ref} paid', amt, 'credit')
    b.extra = {'doc': {**b.extra.get('doc', {}), 'kind': 'payment', 'number': f'{ref}-P{n}', 'date': str(on), 'party': party.name, 'amount': float(amt),
                       'bills': [{'bill': ref, 'amount': float(amt)}]}}
    try:
        return b.save(user)
    except S.Refused as ex:
        log.info('%s %s not built: %s', kind, doc.pk, ex.message)
        return None


BUILD = {'sal_invoice': build_sal_invoice, 'pur_bill': build_pur_bill}


def doc_kind(batch):
    """documents for the connected accounting: an invoice / credit note, a bill (a debit note goes as a journal voucher)"""
    doc = (batch.rules or {}).get('doc') or {}
    if batch.source == 'sal_invoice':
        return doc.get('kind') or 'invoice'
    if batch.source == 'pur_bill':
        return 'debit_note' if doc.get('kind') == 'debit' else 'bill'   # v1.93.0 a debit note = a vendor refund / credit (the other team's 1.82.1)
    return None


def _write_back(batch):
    """the number the connected accounting gave (Sales) and the journal number on the ZEO document"""
    try:
        if batch.source == 'sal_invoice':
            from ZeoSales.models import TaxInvoice, Invoice
            d = TaxInvoice.objects.filter(pk=int(batch.source_id)).first()
            if d is None:
                return
            upd = {'journal': batch.number or '', 'sync_status': {'posted': 'synced', 'exported': 'exported', 'failed': 'failed'}.get(batch.status, batch.status)[:12]}
            if d.made_in == 'connected' and batch.status == 'posted' and batch.external_ref:
                upd['number'] = batch.external_ref[:40]
                Invoice.objects.filter(made_in='connected', doc_id=d.pk).update(doc_number=batch.external_ref[:30])
            TaxInvoice.objects.filter(pk=d.pk).update(**upd)
        elif batch.source == 'pur_bill':
            from ZeoPurchase.models import Bill
            Bill.objects.filter(pk=int(batch.source_id)).update(journal=batch.number or '')
    except Exception:   # noqa: BLE001 – never block the posting
        log.exception('trade write back %s', batch.pk)


def make_journal(source, pk, connected, user=None):
    """build the journal; when the document is made in the connected accounting, send it now (a failure stays on the journal, retried hourly)"""
    try:
        b = BUILD[source](int(pk), user)
    except S.Refused as ex:
        log.info('%s %s not built: %s', source, pk, ex.message)
        return None
    _write_back(b)
    if connected and b.status == 'ready':
        pk_ = b.pk
        transaction.on_commit(lambda: _post(pk_))
    return b


def _post(pk):
    b = JournalBatch.objects.filter(pk=pk).first()
    if b is None:
        return
    try:
        S.post(b)
    except S.Refused as ex:
        log.info('trade journal %s not posted: %s', pk, ex.message)
    _write_back(JournalBatch.objects.get(pk=pk))


def connected_ok():
    """the connected accounting is Odoo or Zoho Books (Accounting integration › Settings)"""
    try:
        return S.settings().connector in ('odoo', 'zoho')
    except Exception:   # noqa: BLE001
        return False


def resend(source, pk, user=None):
    """v1.92.0 Send again: the journal of a document for the connected accounting is posted now; returns the journal's status
    (the document's number comes back on it when it is posted)"""
    from .models import JournalBatch
    b = JournalBatch.objects.filter(source=source, source_id=str(pk)).order_by('-pk').first()
    if b is None:
        b = make_journal(source, pk, connected=False, user=user)
        if b is None:
            return 'not built'
    if b.status not in ('posted', 'exported'):
        _post(b.pk)
    b = JournalBatch.objects.get(pk=b.pk)
    return b.status
