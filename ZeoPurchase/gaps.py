"""v1.105.4 Purchase: advances to suppliers against an order (paid in Accounting on account, set against the bills), e-invoices received
(UBL / PINT AE from the ASP or a file → supplier by TRN, purchase order, the bill), suppliers answering an RFQ by a link, chasing late
orders, and the letter of credit of an import order."""
import logging
import xml.etree.ElementTree as ET
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from . import services as S
from .models import Bill, EInvoiceIn, Order, SupplierAdvance
from Translations.i18n import msg as _msg   # v1.106.16 (QA 11) e-mails in English and Arabic

log = logging.getLogger(__name__)
D0 = Decimal('0')
must, r2 = S.must, S.r2
PAGE = '/main-sidebar/zeo-purchase/'


def today():
    try:
        from zeo.tz import today as _t
        return _t()
    except Exception:   # noqa: BLE001
        return timezone.localdate()


def _ledger():
    from ZeoLedger import services as LS
    from ZeoLedger.models import Document, Journal, Payment
    return LS, Document, Journal, Payment


# ------------------------------------------------------------------ advances to suppliers
def advance_left(o):
    """what the order still allows as an advance: its total less the advances asked / paid (not cancelled)"""
    used = SupplierAdvance.objects.filter(order=o).exclude(status='cancelled').aggregate(s=Sum('amount'))['s'] or D0
    return r2(Decimal(o.total) - Decimal(used))


def request_advance(o, amount=None, percent=None, note='', user=None, on=None):
    must(o.status in ('approved', 'sent', 'part_received'), 'An advance is paid on an approved order.')
    if percent not in (None, ''):
        percent = Decimal(str(percent))
        must(D0 < percent <= 100, 'The percentage is 0 to 100.', 'percent')
        amount = r2(Decimal(o.total) * percent / 100)
    amount = r2(amount or 0)
    must(amount > 0, 'Enter the amount or the percentage.', 'amount')
    left = advance_left(o)
    must(amount <= left, f'At most {left:,.2f} – the order total less the advances already asked.', 'amount')
    a = SupplierAdvance.objects.create(number=S.app().next_number('advance', 'SADV', on=on or today()), order=o, date=on or today(), amount=amount, percent=percent or None,
                                       note=(note or '')[:255], created_by=user if getattr(user, 'is_authenticated', False) else None)
    try:
        S.app().tell(S.app().users_with_role('pur_manager'), f'Advance to approve: {a.number}', f'{o.supplier} – {amount:,.2f} on {o.number}. {note}',
                     'advance', a.pk, a.number, PAGE + f'r/advance/{a.pk}', summary=f'Approve the advance {a.number}')
    except Exception:   # noqa: BLE001
        log.exception('advance tell')
    return a


def approve_advance(a, user=None):
    must(a.status == 'requested', 'Only a requested advance is approved.')
    a.status, a.approved_by = 'approved', user if getattr(user, 'is_authenticated', False) else None
    a.save(update_fields=['status', 'approved_by'])
    try:
        S.app().tell(S.app().users_with_role('pur_ap'), f'Advance to pay: {a.number}', f'{a.order.supplier} – {a.amount:,.2f} on {a.order.number}.',
                     'advance', a.pk, a.number, PAGE + f'r/advance/{a.pk}', summary=f'Pay the advance {a.number}')
    except Exception:   # noqa: BLE001
        pass
    return a


@transaction.atomic
def pay_advance(a, journal_id=None, method='transfer', reference='', user=None, on=None):
    """the payment in Accounting to the supplier on account (Dr supplier balance / Cr bank); set against the order's bills, now or when they come"""
    must(a.status == 'approved', 'The advance is paid once approved.' if a.status == 'requested' else 'This advance is paid already.')
    o = a.order
    on = on or today()
    if S.ledger_on() and S.made_in() == 'ledger':
        LS, Document, Journal, Payment = _ledger()
        j = Journal.objects.filter(pk=journal_id).first() if journal_id else Journal.objects.filter(kind='cash' if method == 'cash' else 'bank', is_active=True).order_by('id').first()
        must(j is not None and j.kind in ('cash', 'bank'), 'Choose the bank or cash account it is paid from.', 'journal')
        p = Payment.objects.create(kind='payment', partner_id=o.pay_to_id or o.supplier_id, date=on, journal=j, method=method if method in ('cash', 'cheque', 'transfer', 'card') else 'transfer',
                                   amount=a.amount, currency=o.currency or '', branch_id=o.branch_id, reference=f'Advance {a.number} – {o.number}'[:80], created_by=user)
        try:
            LS.post_payment(p, user)
        except Exception as e:   # noqa: BLE001
            raise S.PurchaseError(getattr(e, 'message', str(e)))
        p.refresh_from_db()
        a.payment, a.journal_id = p.number, j.pk
    a.method, a.reference, a.date, a.status = method or 'transfer', (reference or '')[:60], on, 'paid'
    a.save()
    o.advance_paid = r2(Decimal(o.advance_paid or 0) + a.amount)
    o.save(update_fields=['advance_paid'])
    S.app().event('order', o.pk, f'Advance {a.number} paid: {a.amount:,.2f}' + (f' ({a.payment})' if a.payment else ''), user)
    apply_advances(o, user)
    return a


def apply_advances(o, user=None):
    """the paid advances of the order set against its open bills (Dr supplier balance on the bill / Cr supplier balance on account)"""
    done = D0
    advs = list(SupplierAdvance.objects.filter(order=o, status='paid').order_by('id'))
    if not advs:
        return D0
    bills = list(o.bills.filter(kind='bill').order_by('date', 'id'))
    for b in bills:
        for a in advs:
            left = r2(Decimal(a.amount) - Decimal(a.applied))
            if left <= 0:
                continue
            if b.made_in == 'ledger' and b.doc_id and S.ledger_on():
                LS, Document, Journal, Payment = _ledger()
                doc = Document.objects.filter(pk=b.doc_id).first()
                p = Payment.objects.filter(number=a.payment, kind='payment').first() if a.payment else None
                if doc is None or doc.status not in ('posted', 'part_paid') or p is None:
                    continue
                amt = min(left, Decimal(doc.balance), Decimal(p.unallocated))
                if amt <= 0:
                    continue
                ctl = LS.account('payable')
                gj = Journal.objects.filter(kind='general', is_active=True).order_by('id').first()
                LS.make_entry(gj, today(), [
                    {'account': ctl, 'debit': amt, 'credit': D0, 'partner': doc.partner, 'doc': doc, 'description': f'{doc.number} – advance {a.number}'},
                    {'account': ctl, 'debit': D0, 'credit': amt, 'partner': doc.partner, 'description': f'Advance {a.number} ({a.payment}) set against {doc.number}'}],
                    narration=f'Advance {a.number} against {doc.number}', reference=doc.number, source='payment', source_ref=f'purchase:{o.number}',
                    partner=doc.partner, user=user)
                doc.balance = r2(Decimal(doc.balance) - amt)
                doc.status = 'paid' if doc.balance <= Decimal('0.005') else 'part_paid'
                doc.save(update_fields=['balance', 'status'])
                p.unallocated = r2(Decimal(p.unallocated) - amt)
                p.save(update_fields=['unallocated'])
            else:   # the bill is in the connected accounting / the export: noted as paid by the advance
                amt = min(left, r2(Decimal(b.total) - Decimal(b.paid)))
                if amt <= 0:
                    continue
                b.paid = r2(Decimal(b.paid) + amt)
                b.paid_on = today() if b.paid >= b.total else None
                b.save(update_fields=['paid', 'paid_on'])
            a.applied = r2(Decimal(a.applied) + amt)
            if a.applied >= a.amount:
                a.status = 'applied'
            a.save(update_fields=['applied', 'status'])
            S.app().event('order', o.pk, f'Advance {a.number}: {amt:,.2f} set against the bill {b.doc_number or b.supplier_ref}', user)
            done += amt
    return done


def cancel_advance(a, user=None):
    must(a.status in ('requested', 'approved'), 'A paid advance is not cancelled – ask the supplier for a refund (a receipt in Accounting).')
    a.status = 'cancelled'
    a.save(update_fields=['status'])
    return a


# ------------------------------------------------------------------ e-invoices received (UBL 2.1 / PINT AE)
NS = {'cbc': 'urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2', 'cac': 'urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2'}


def _t(el, path):
    x = el.find(path, NS) if el is not None else None
    return (x.text or '').strip() if x is not None and x.text else ''


def _dec(v):
    try:
        d = Decimal(str(v).strip().replace(',', '')) if str(v or '').strip() else D0
    except InvalidOperation:
        return D0
    return d if d.is_finite() else D0   # v1.107.2 (QA 7/16) "NaN" / "Infinity" in an e-invoice were kept as numbers


def parse_ubl(xml):
    """the parts of a UBL invoice / credit note we need"""
    try:
        root = ET.fromstring((xml or '').strip().encode('utf-8'))
    except ET.ParseError as e:
        raise S.PurchaseError(f'Not a readable e-invoice (XML): {e}.', 'xml')
    tag = root.tag.split('}')[-1]
    must(tag in ('Invoice', 'CreditNote'), f'Not a UBL invoice or credit note ({tag}).', 'xml')
    sup = root.find('cac:AccountingSupplierParty/cac:Party', NS)
    trn = _t(sup, 'cac:PartyTaxScheme/cbc:CompanyID') or _t(sup, 'cbc:EndpointID')
    name = _t(sup, 'cac:PartyLegalEntity/cbc:RegistrationName') or _t(sup, 'cac:PartyName/cbc:Name')
    lines = []
    for ln in root.findall('cac:InvoiceLine', NS) + root.findall('cac:CreditNoteLine', NS):
        qty = _dec(_t(ln, 'cbc:InvoicedQuantity') or _t(ln, 'cbc:CreditedQuantity'))
        lines.append({'name': _t(ln, 'cac:Item/cbc:Name'), 'code': _t(ln, 'cac:Item/cac:SellersItemIdentification/cbc:ID') or _t(ln, 'cac:Item/cac:BuyersItemIdentification/cbc:ID'),
                      'qty': str(qty), 'price': str(_dec(_t(ln, 'cac:Price/cbc:PriceAmount'))), 'net': str(_dec(_t(ln, 'cbc:LineExtensionAmount'))),
                      'vat_pct': str(_dec(_t(ln, 'cac:Item/cac:ClassifiedTaxCategory/cbc:Percent'))), 'order_line': _t(ln, 'cac:OrderLineReference/cbc:LineID')})
    mt = root.find('cac:LegalMonetaryTotal', NS)
    net = _dec(_t(mt, 'cbc:TaxExclusiveAmount') or _t(mt, 'cbc:LineExtensionAmount'))
    vat = sum((_dec(x.text) for x in root.findall('cac:TaxTotal/cbc:TaxAmount', NS)), D0)
    total = _dec(_t(mt, 'cbc:TaxInclusiveAmount') or _t(mt, 'cbc:PayableAmount')) or net + vat
    issue = _t(root, 'cbc:IssueDate')
    from datetime import date
    try:
        d = date.fromisoformat(issue) if issue else None
    except ValueError:
        d = None
    return {'kind': 'credit' if tag == 'CreditNote' else 'invoice', 'invoice_no': _t(root, 'cbc:ID'), 'uuid': _t(root, 'cbc:UUID'), 'date': d,
            'currency': _t(root, 'cbc:DocumentCurrencyCode'), 'supplier_trn': trn, 'supplier_name': name,
            'order_ref': _t(root, 'cac:OrderReference/cbc:ID'), 'net': r2(net), 'vat': r2(vat), 'total': r2(total), 'lines': lines}


def _norm_trn(v):
    return ''.join(c for c in (v or '') if c.isdigit())


def find_supplier(trn, name=''):
    from ZeoMasters.models import Partner
    t = _norm_trn(trn)
    if t:
        for p in Partner.objects.exclude(tax_id='').only('pk', 'tax_id'):
            if _norm_trn(p.tax_id) == t:
                return Partner.objects.get(pk=p.pk)
    if name:
        return Partner.objects.filter(name__iexact=name.strip()).first()
    return None


@transaction.atomic
def receive_einvoice(xml, source='upload', ei=None):
    """read the e-invoice, find the supplier (TRN) and the purchase order (its reference, else the only open order), check it"""
    d = parse_ubl(xml)
    ei = ei or EInvoiceIn(xml=xml, source=source)
    for k in ('kind', 'invoice_no', 'uuid', 'date', 'currency', 'supplier_trn', 'supplier_name', 'order_ref', 'net', 'vat', 'total', 'lines'):
        setattr(ei, k, d[k])
    ei.xml, ei.source = xml, source or ei.source
    ei.supplier = find_supplier(d['supplier_trn'], d['supplier_name'])
    if not ei.number:
        ei.number = S.app().next_number('einvoice', 'EIN', on=getattr(ei, 'date', None))
    ei.save()
    dup = EInvoiceIn.objects.filter(supplier=ei.supplier, invoice_no=ei.invoice_no).exclude(pk=ei.pk).exclude(status__in=('rejected',)) if ei.supplier_id and ei.invoice_no else None
    if (dup is not None and dup.exists()) or (ei.supplier_id and ei.invoice_no and S.duplicate_bill(ei.supplier_id, ei.invoice_no)):
        ei.status, ei.problems = 'duplicate', [f'{ei.supplier} invoice {ei.invoice_no} is received / entered already.']
        ei.save(update_fields=['status', 'problems'])
        return ei
    match_order(ei)
    bad = [str(n) for n, x in enumerate(ei.lines or [], 1) if _dec(x.get('qty')) <= 0]   # v1.107.2 (QA 7/16) a quantity that cannot be read
    if bad:
        ei.problems = list(ei.problems or []) + [f'Line {", ".join(bad)}: the quantity cannot be read (0) – check the e-invoice with the supplier.']
        ei.save(update_fields=['problems'])
    return ei


def match_order(ei, order=None):
    """the purchase order and its lines: by the order reference of the e-invoice, else the supplier's only open order; lines by item code / name"""
    probs = []
    if ei.supplier_id is None:
        probs.append(f'No supplier has the TRN {ei.supplier_trn or "(none in the e-invoice)"} – add the TRN to the supplier.')
    o = order
    if o is None and ei.supplier_id:
        qs = Order.objects.filter(Q(supplier=ei.supplier) | Q(pay_to=ei.supplier), status__in=('approved', 'sent', 'part_received', 'received'))
        o = qs.filter(number__iexact=ei.order_ref).first() if ei.order_ref else None
        if o is None and qs.count() == 1:
            o = qs.first()
    if o is None:
        probs.append(f'No open purchase order {ei.order_ref or ""} of the supplier – choose the order.'.replace('  ', ' '))
    ei.order = o
    if o is not None:
        olines = list(o.lines.select_related('product'))
        used = set()
        for x in ei.lines:
            ln = None
            if x.get('order_line'):
                ln = next((l for l in olines if str(l.pk) == str(x['order_line']) or str(l.sequence) == str(x['order_line'])), None)
            if ln is None and x.get('code'):
                c = x['code'].strip().lower()
                ln = next((l for l in olines if l.pk not in used and l.product_id and c in {str(getattr(l.product, f, '') or '').lower() for f in ('code', 'number', 'barcode')}), None)
            if ln is None and x.get('name'):
                nm = x['name'].strip().lower()
                ln = next((l for l in olines if l.pk not in used and ((l.description or '').strip().lower() == nm or (l.product_id and l.product.name.strip().lower() == nm))), None)
            if ln is None:
                ln = next((l for l in olines if l.pk not in used), None) if len(olines) == len(ei.lines) else None
            x['order_line'] = ln.pk if ln else ''
            if ln is None:
                probs.append(f'"{x.get("name")}" is not a line of {o.number}.')
                continue
            used.add(ln.pk)
            pol = S.policy(o)
            can = (Decimal(ln.qty) if (pol == 'ordered' or ln.is_service) else ln.received) - ln.billed_qty - (ln.returned if pol != 'ordered' else 0)
            if Decimal(x['qty']) > can:
                probs.append(f'{ln.description}: {Decimal(x["qty"]).normalize():f} billed, {can.normalize():f} can be billed (received and not billed).')
            st = S.settings()
            if Decimal(ln.price) and abs(Decimal(x['price']) - Decimal(ln.price)) / Decimal(ln.price) * 100 > Decimal(st.price_tolerance or 0):
                probs.append(f'{ln.description}: price {Decimal(x["price"]):,.2f} against {Decimal(ln.price):,.2f} ordered.')
        if (ei.currency or '').upper() and (o.currency or S.settings().currency or '').upper() != (ei.currency or '').upper():
            probs.append(f'The e-invoice is in {ei.currency}, the order in {o.currency or S.settings().currency}.')
    ei.problems = probs
    ei.status = 'matched' if o is not None and ei.supplier_id and not probs else ('new' if ei.status not in ('entered', 'rejected', 'duplicate') else ei.status)
    ei.save()
    return ei


@transaction.atomic
def enter_bill(ei, user=None, force=False):
    """the supplier bill of the order from the e-invoice: its lines, quantities and prices (the three-way match decides, as for a typed bill)"""
    must(ei.status in ('new', 'matched'), f'{ei.number} is {ei.get_status_display().lower()}.')
    must(ei.kind == 'invoice', 'A credit note received is entered as a supplier return / debit note on the order.')
    must(ei.order_id and ei.supplier_id, 'Match the supplier and the purchase order first.')
    must(force or not ei.problems, 'Check first: ' + ' '.join(ei.problems))
    lines = [{'line': int(x['order_line']), 'qty': str(x['qty']), 'price': str(x['price'])} for x in ei.lines if x.get('order_line')]
    must(lines, 'No line of the e-invoice is a line of the order.')
    b = S.bill(ei.order, ei.invoice_no, lines, on=ei.date or today(), user=user, force=force)
    if r2(Decimal(b.total)) != r2(Decimal(ei.total)) and not force:
        raise S.PurchaseError(f'The bill comes to {Decimal(b.total):,.2f}, the e-invoice to {Decimal(ei.total):,.2f} – check the VAT codes of the order.')
    ei.bill, ei.status, ei.answer = b, 'entered', f'Bill {b.doc_number or b.supplier_ref} entered'
    ei.save(update_fields=['bill', 'status', 'answer'])
    S.app().event('order', ei.order_id, f'Bill {ei.invoice_no} entered from the e-invoice {ei.number}', user)
    return b


def reject_einvoice(ei, answer=''):
    must(ei.status not in ('entered',), 'The bill is entered – a credit note from the supplier undoes it.')
    ei.status, ei.answer = 'rejected', (answer or 'Rejected')[:255]
    ei.save(update_fields=['status', 'answer'])
    return ei


# ------------------------------------------------------------------ suppliers answering an RFQ by its link
def rfq_lines(rfq):
    return [x for x in rfq.lines or [] if isinstance(x, dict) and x.get('product')]


@transaction.atomic
def portal_quote(rfq, supplier, data):
    from datetime import date
    from .models import Quote
    from zeo.appkit.engine import AppError
    if rfq.status not in ('sent', 'compared') or (rfq.reply_by and rfq.reply_by < today()):
        raise AppError('This request for quotation is closed.')
    prices, any_ = [], False
    for i, x in enumerate(rfq_lines(rfq)):
        v = (data.get(f'p{i}') or '').strip()
        if v:
            p = _dec(v)
            if p < 0:
                raise AppError('A price cannot be negative.')
            prices.append({'product': x['product'], 'price': str(p)})
            any_ = True
        else:
            prices.append({'product': x['product'], 'price': ''})
    if not any_:
        raise AppError('Enter at least one price.')
    vu = (data.get('valid_until') or '').strip()
    try:
        vu = date.fromisoformat(vu) if vu else None
    except ValueError:
        raise AppError('Valid until as YYYY-MM-DD.')
    try:
        lead = int((data.get('lead_days') or '0').strip() or 0)
    except ValueError:
        raise AppError('Delivery in days is a number.')
    q = rfq.quotes.filter(supplier=supplier).first() or Quote(rfq=rfq, supplier=supplier)
    q.prices, q.reference, q.lead_days, q.valid_until = prices, (data.get('reference') or '')[:60], max(0, lead), vu
    q.currency = (data.get('currency') or getattr(supplier, 'currency', '') or '').strip().upper()[:3]
    q.note, q.from_portal, q.submitted_at = (data.get('note') or '')[:255], True, timezone.now()
    q.save()
    S.quote_total(q)
    if rfq.status == 'sent':
        rfq.status = 'compared'
        rfq.save(update_fields=['status'])
    try:
        S.app().event('rfq', rfq.pk, f'Quote of {supplier} received online: {q.total:,.2f} {q.currency}', None)
        S.app().tell(S.app().users_with_role('pur_buyer') + S.app().users_with_role('pur_manager'), f'Quote received: {rfq.number}',
                     f'{supplier} answered {rfq.number} online – {q.total:,.2f} {q.currency}.', 'rfq', rfq.pk, rfq.number, PAGE + f'r/rfq/{rfq.pk}',
                     summary=f'Compare the quotes of {rfq.number}')
    except Exception:   # noqa: BLE001
        log.exception('quote tell')
    return q


def rfq_links(rfq, request=None):
    from ZeoMasters import doclinks as DL
    return [(s, DL.link('purchase.rfq', rfq, request, partner_id=s.pk, path='rfq')) for s in rfq.suppliers.all()]


def send_rfq(rfq, channel='email', request=None, user=None):
    """each supplier gets its own link to answer (e-mail, or WhatsApp – the gateway, else the click-to-chat links)"""
    from ZeoMasters import doclinks as DL
    from ZeoMasters.docout import _company
    must(rfq.status in ('draft', 'sent', 'compared'), 'This RFQ is closed.')
    must(rfq.suppliers.exists(), 'Add the suppliers first.', 'suppliers')
    out = []
    for s, url in rfq_links(rfq, request):
        text = _msg(('Dear {0}, please quote for our request {1} by {2}: {3}\n{4}' if rfq.reply_by else 'Dear {0}, please quote for our request {1}: {3}\n{4}'),
                    getattr(s, 'contact_name', '') or s, rfq.number, f'{rfq.reply_by:%d/%m/%Y}' if rfq.reply_by else '', url, _company())   # v1.106.16 (QA 11)
        if channel == 'whatsapp':
            from Translations.i18n import bilingual as _bi
            sent, wa, why = DL.send_whatsapp(DL.phone_of(s), _bi(text)) if DL.phone_of(s) else (False, '', 'no mobile number')
            out.append({'supplier': str(s), 'sent': sent, 'link': url, 'whatsapp': wa, 'why': why})
        else:
            ok = S.app().send_mail([getattr(s, 'email', '')], _msg('Request for quotation {0} – {1}', rfq.number, _company()), text) if getattr(s, 'email', '') else False
            out.append({'supplier': str(s), 'sent': bool(ok), 'link': url, 'why': '' if ok else 'no e-mail address / the mail failed'})
    if rfq.status == 'draft':
        rfq.status = 'sent'
        rfq.save(update_fields=['status'])
    S.app().event('rfq', rfq.pk, f'Links sent ({channel}) to ' + ', '.join(x['supplier'] for x in out), user)
    return out


# ------------------------------------------------------------------ late orders
def late_lines(on=None):
    """lines of approved / sent orders still to receive after their expected date (or the date the supplier promised)"""
    on = on or today()
    out = []
    for o in Order.objects.filter(status__in=('approved', 'sent', 'part_received')).select_related('supplier'):
        due = o.supplier_promise or o.expected_date
        if not due or due >= on:
            continue
        for ln in o.lines.all():
            left = Decimal(ln.qty) - Decimal(ln.received)
            if left > 0 and not ln.is_service:
                out.append({'order_id': o.pk, 'order': o.number, 'supplier': str(o.supplier), 'item': ln.description, 'ordered': float(ln.qty), 'received': float(ln.received),
                            'left': float(left), 'expected': o.expected_date, 'promised': o.supplier_promise, 'days_late': (on - due).days, 'chased': o.chased_on,
                            'times': o.chase_count, 'value': float(r2(left * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100)))})
    return sorted(out, key=lambda r: -r['days_late'])


def chase(o, user=None, on=None, force=False):
    """a reminder to the supplier (e-mail) and a to-do for the buyer; returns True when chased"""
    on = on or today()
    st = S.settings()
    due = o.supplier_promise or o.expected_date
    if not force:
        if not due or (on - due).days < (st.chase_after_days or 0):
            return False
        if o.chased_on and (on - o.chased_on).days < max(1, st.chase_every_days or 1):
            return False
    left = [(ln, Decimal(ln.qty) - Decimal(ln.received)) for ln in o.lines.all() if Decimal(ln.qty) > Decimal(ln.received) and not ln.is_service]
    if not left:
        return False
    from ZeoMasters.docout import _company
    lines = '\n'.join(f'- {ln.description}: {q.normalize():f} still to deliver' for ln, q in left)
    lines = '\n'.join(str(_msg('- {0}: {1} still to deliver', ln.description, f'{q.normalize():f}')) for ln, q in left)   # v1.106.16 (QA 11)
    text = _msg(('Dear {0},\n\nOur purchase order {1} was due on {2} (the date you promised) and is {3} day(s) late:\n{4}\n\n'
                 if o.supplier_promise else 'Dear {0},\n\nOur purchase order {1} was due on {2} and is {3} day(s) late:\n{4}\n\n')
                + 'Please confirm when it will be delivered.\n\n{5}',
                getattr(o.supplier, 'contact_name', '') or o.supplier, o.number, f'{due:%d/%m/%Y}', (on - due).days, lines, _company())
    if st.chase_supplier and getattr(o.supplier, 'email', ''):
        S.app().send_mail([o.supplier.email], _msg('Late delivery – purchase order {0}', o.number), text)   # v1.106.16 (QA 11)
    who = [o.buyer] if o.buyer_id else []
    who += [o.created_by] if o.created_by_id else []
    if not who:
        who = S.app().users_with_role('pur_buyer')
    for u in who:
        S.app().todo(u, f'Chase {o.supplier}: {o.number} is {(on - due).days} day(s) late', 'order', o.pk, o.number, PAGE + f'r/order/{o.pk}')
    o.chased_on, o.chase_count = on, (o.chase_count or 0) + 1
    o.save(update_fields=['chased_on', 'chase_count'])
    S.app().event('order', o.pk, f'Chased (reminder {o.chase_count}) – {(on - due).days} day(s) late', user)
    return True


def chase_late(on=None):
    n = 0
    for oid in {r['order_id'] for r in late_lines(on)}:
        try:
            n += 1 if chase(Order.objects.get(pk=oid), on=on) else 0
        except Exception:   # noqa: BLE001
            log.exception('chase')
    return n


# ------------------------------------------------------------------ letters of credit
def lc_used(lc, exclude=None):
    qs = Order.objects.filter(lc_id=lc.pk).exclude(status='cancelled')
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return r2(qs.aggregate(s=Sum('total'))['s'] or 0)


def lc_problems(o):
    """the order against its LC: an import LC, open, for this supplier, its currency, not expired before delivery, enough left"""
    if not o.lc_id:
        return []
    from ZeoLedger.models import LcLg
    lc = LcLg.objects.filter(pk=o.lc_id).first()
    if lc is None:
        return ['The letter of credit is not there any more.']
    out = []
    if lc.kind != 'lc':
        out.append(f'{lc} is a letter of guarantee, not a letter of credit.')
    if lc.status not in ('draft', 'open'):
        out.append(f'{lc} is {lc.get_status_display().lower()}.')
    if lc.partner_id and lc.partner_id not in (o.supplier_id, o.pay_to_id):
        out.append(f'{lc} is for {lc.partner}, not {o.supplier}.')
    cur = (o.currency or S.settings().currency or '').upper()
    if (lc.currency or '').upper() and (lc.currency or '').upper() != cur:
        out.append(f'{lc} is in {lc.currency}, the order in {cur}.')
    if lc.expiry and o.expected_date and lc.expiry < o.expected_date:
        out.append(f'{lc} expires on {lc.expiry:%d/%m/%Y}, before the delivery ({o.expected_date:%d/%m/%Y}).')
    left = r2(Decimal(lc.amount) - lc_used(lc, exclude=o))
    if Decimal(o.total) > left:
        out.append(f'{lc}: {left:,.2f} left, the order is {Decimal(o.total):,.2f}.')
    return out


def check_lc(o):
    st = S.settings()
    probs = lc_problems(o)
    if probs and st.lc_check == 'block':
        raise S.PurchaseError('Letter of credit: ' + ' '.join(probs), 'lc')
    return probs if st.lc_check != 'off' else []


def lc_rows(on=None):
    from ZeoLedger.models import LcLg
    on = on or today()
    out = []
    for lc in LcLg.objects.filter(kind='lc').select_related('partner'):
        orders = list(Order.objects.filter(lc_id=lc.pk).exclude(status='cancelled'))
        used = sum((Decimal(o.total) for o in orders), D0)
        billed = sum((Decimal(o.billed) for o in orders), D0)
        out.append({'lc': lc.number, 'beneficiary': str(lc.partner or ''), 'currency': lc.currency, 'amount': float(lc.amount), 'orders': ', '.join(o.number for o in orders),
                    'ordered': float(used), 'billed': float(billed), 'left': float(r2(Decimal(lc.amount) - used)), 'expiry': lc.expiry,
                    'days': (lc.expiry - on).days if lc.expiry else None, 'status': lc.get_status_display()})
    return out


def daily():
    out = {}
    try:
        out['late_chased'] = chase_late()
    except Exception:   # noqa: BLE001
        log.exception('chase late')
    return out


def reports(a, page):
    """v1.105.4 reports: late orders, advances, e-invoices received, letters of credit, online quotes"""
    codes = [a.code(r) for r, _ in a.roles]
    f = float

    def late(run):
        rows = late_lines(today())
        for r in rows:
            r['_url'] = f'{page}r/order/{r.pop("order_id")}'
        return ([('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('received', 'Received', 'number'),
                 ('left', 'Still to come', 'number'), ('value', 'Value', 'number'), ('expected', 'Expected', 'date'), ('promised', 'Promised', 'date'),
                 ('days_late', 'Days late', 'number'), ('chased', 'Last chased', 'date'), ('times', 'Times chased', 'number')], rows,
                {'filters': ['supplier', 'order'], 'no_totals': ('days_late', 'times')})

    def advances(run):
        rows = [{'number': x.number, 'date': x.date, 'order': x.order.number, 'supplier': str(x.order.supplier), 'amount': f(x.amount), 'applied': f(x.applied),
                 'open': f(x.amount - x.applied) if x.status in ('paid', 'applied') else 0, 'payment': x.payment, 'status': x.get_status_display(),
                 '_url': f'{page}r/advance/{x.pk}'} for x in SupplierAdvance.objects.exclude(status='cancelled').select_related('order__supplier')]
        return ([('number', 'Advance', 'text'), ('date', 'Date', 'date'), ('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('amount', 'Amount', 'number'),
                 ('applied', 'Set against bills', 'number'), ('open', 'Not yet set against a bill', 'number'), ('payment', 'Payment', 'text'), ('status', 'Status', 'text')],
                rows, {'filters': ['supplier', 'status']})

    def einv(run):
        rows = [{'number': x.number, 'date': x.date, 'supplier': str(x.supplier or x.supplier_name), 'trn': x.supplier_trn, 'invoice': x.invoice_no,
                 'order': x.order.number if x.order_id else x.order_ref, 'total': f(x.total), 'status': x.get_status_display(), 'problems': ' '.join(x.problems or [])[:200],
                 '_url': f'{page}r/einvoice/{x.pk}'} for x in EInvoiceIn.objects.select_related('supplier', 'order')]
        return ([('number', 'Received', 'text'), ('date', 'Date', 'date'), ('supplier', 'Supplier', 'text'), ('trn', 'TRN', 'text'), ('invoice', 'Invoice', 'text'),
                 ('order', 'Order', 'text'), ('total', 'Total', 'number'), ('status', 'Status', 'text'), ('problems', 'To check', 'text')], rows, {'filters': ['status', 'supplier']})

    def lcs(run):
        return ([('lc', 'Letter of credit', 'text'), ('beneficiary', 'Supplier', 'text'), ('currency', 'Currency', 'text'), ('amount', 'Amount', 'number'),
                 ('orders', 'Orders', 'text'), ('ordered', 'Ordered', 'number'), ('billed', 'Billed', 'number'), ('left', 'Left', 'number'), ('expiry', 'Expiry', 'date'),
                 ('days', 'Days to expiry', 'number'), ('status', 'Status', 'text')], lc_rows(run.date_to or today()), {'no_totals': ('days',)})

    return {'pur-late': ('Late orders', 'Purchase', 'Lines still to receive after the expected (or promised) date: days late and how often the supplier was chased.', late, None, codes),
            'pur-advances': ('Advances to suppliers', 'Purchase', 'Advances asked, paid and set against the bills; what is still open.', advances, None, codes),
            'pur-einvoices': ('E-invoices received', 'Purchase', 'Supplier e-invoices received: matched, entered, to check, rejected or duplicate.', einv, 'month', codes),
            'pur-lc': ('Letters of credit and their orders', 'Purchase', 'Each import LC: its amount, the orders on it, billed, left and the days to expiry.', lcs, None, codes)}
