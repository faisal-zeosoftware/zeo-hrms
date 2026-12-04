"""v1.104.0 UAE e-invoicing through the Adept ASP Connector (Adept Custom API Kit 1.3.0, source system "Custom product").

ZEO sends each posted tax invoice / credit note as one JSON document (POST /api/v1/documents, Authorization: Bearer <API key>); the
connector checks it against the UAE rules (the mandatory fields, PINT AE), builds the PINT AE XML and sends it through the company's
accredited service provider. ZEO never builds or signs the XML for this route. The answer's status and UUID go onto the invoice
(e-invoice status); the outbox reads the status back (GET /api/v1/documents/<source_ref>) until accepted / delivered / rejected.

* source_ref: "<company>:<document>:<id>" – the same for every send of one invoice: sending it again is never sent twice by the
  connector, and an invalid one is checked again with the corrected data.
* invalid (HTTP 400): the outbox line stops with the connector's message – correct the invoice data and send it again; a sent invoice
  is never changed, a credit note is issued.
* Tax category from the line's tax code: VAT 5 % → S, zero-rated → Z, exempt → E, out of scope → O, reverse charge → AE.
* The credit note reason code (DL8.61.1.A – E, VD) is a setting of the connection, chosen by the company.
"""
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.db import connection

from .connectors import Base, ConnectorError

DEFAULT_URL = 'https://einvoice.adept-sol.com'
EMIRATES = {'abu dhabi': 'AUH', 'abudhabi': 'AUH', 'auh': 'AUH', 'dubai': 'DXB', 'dxb': 'DXB', 'sharjah': 'SHJ', 'shj': 'SHJ', 'ajman': 'AJM', 'ajm': 'AJM',
            'umm al quwain': 'UAQ', 'umm al-quwain': 'UAQ', 'uaq': 'UAQ', 'ras al khaimah': 'RAK', 'ras al-khaimah': 'RAK', 'rak': 'RAK',
            'fujairah': 'FUJ', 'fuj': 'FUJ'}
UNITS = {'pcs': 'C62', 'pc': 'C62', 'piece': 'C62', 'pieces': 'C62', 'each': 'C62', 'ea': 'C62', 'unit': 'C62', 'units': 'C62', 'nos': 'C62', 'no': 'C62',
         'kg': 'KGM', 'kgs': 'KGM', 'g': 'GRM', 'hour': 'HUR', 'hours': 'HUR', 'hr': 'HUR', 'hrs': 'HUR', 'h': 'HUR', 'day': 'DAY', 'days': 'DAY',
         'month': 'MON', 'months': 'MON', 'year': 'ANN', 'years': 'ANN', 'm': 'MTR', 'metre': 'MTR', 'meter': 'MTR', 'm2': 'MTK', 'sqm': 'MTK',
         'm3': 'MTQ', 'l': 'LTR', 'ltr': 'LTR', 'litre': 'LTR', 'liter': 'LTR', 'box': 'XBX', 'carton': 'XCT', 'set': 'SET', 'lot': 'LO', 'trip': 'C62'}
FINAL = ('accepted', 'delivered', 'rejected', 'failed', 'excluded')
# the connector's statuses → the invoice's e-invoice status (Not sent / Ready / Sent / Accepted / Rejected)
EINV = {'received': 'sent', 'queued': 'sent', 'sending': 'sent', 'submitted': 'sent', 'accepted': 'accepted', 'delivered': 'accepted',
        'invalid': 'rejected', 'rejected': 'rejected', 'failed': 'rejected', 'excluded': ''}


def _d(v, places='0.01'):
    return str(Decimal(str(v or 0)).quantize(Decimal(places), rounding=ROUND_HALF_UP))


def tax_category(code, rate):
    c = (code or '').upper()
    if 'RC' in c or 'REVERSE' in c:
        return 'AE'
    if 'EX' in c:
        return 'E'
    if 'OOS' in c or 'OUT' in c or c in ('OS', 'O', 'NS', 'DZ'):   # DZ: designated zone, outside the scope
        return 'O'
    if rate and float(rate) > 0:
        return 'S'
    return 'Z'


def emirate(*vals):
    for v in vals:
        k = str(v or '').strip().lower()
        if k in EMIRATES:
            return EMIRATES[k]
        for name, code in EMIRATES.items():
            if len(name) > 3 and name in k:
                return code
    return None


class AdeptAsp(Base):
    label = 'Adept ASP Connector'
    supports = ('sales_invoice', 'credit_note')

    def __init__(self, conn):
        super().__init__(conn)
        self.url = (conn.url or DEFAULT_URL).rstrip('/')

    def h(self):
        key = self.secret()
        if not key:
            raise ConnectorError('Enter the API key the Adept ASP Connector gave for this company.', retry=False)
        return {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}

    def test(self):
        r = self.http('GET', self.url + '/api/v1/ping', self.h())
        who = ''
        if isinstance(r, dict):
            who = r.get('name') or r.get('company') or r.get('client') or ''
            if r.get('trn'):
                who = f"{who} (TRN {r['trn']})".strip()
        return 'Connected' + (f' – {who}' if who else '')

    # -- the record behind the neutral document (for the fields the e-invoice needs beyond it)
    @staticmethod
    def _record(doc):
        from .specs import BY_KEY
        sp = BY_KEY.get((doc.get('zeo') or {}).get('doc'))
        m = sp.model if sp is not None else None
        return m.objects.filter(pk=(doc.get('zeo') or {}).get('id')).first() if m is not None else None

    def source_ref(self, doc):
        z = doc.get('zeo') or {}
        return f"{z.get('company') or connection.schema_name}:{z.get('doc')}:{z.get('id')}"

    def payload(self, doc):
        rec = self._record(doc)
        p = doc.get('partner') or {}
        partner = getattr(rec, 'partner', None) if rec is not None else None
        trn = (doc.get('fields') or {}).get('trn') or p.get('tax_id') or ''
        buyer = {'name': p.get('name') or str(partner or ''), 'trn': trn or None,
                 'street': (getattr(partner, 'street', '') or p.get('address') or '').strip() or None,
                 'city': (getattr(partner, 'city', '') or p.get('city') or '').strip() or None,
                 'country': (p.get('country') or getattr(partner, 'country_code', '') or 'AE')[:2].upper() or 'AE',
                 'email': p.get('email') or None, 'phone': p.get('phone') or None}
        if buyer['country'] == 'AE':
            buyer['emirate'] = emirate(getattr(partner, 'state', ''), buyer['city'], buyer['street'])
        else:
            buyer['emirate'] = (getattr(partner, 'state', '') or '').strip() or None
        lines = []
        i = 0
        for ln in doc.get('lines') or []:
            it = ln.get('item') or {}
            qty0 = Decimal(str(ln.get('qty') or 0))
            net0 = Decimal(str(ln.get('net') or 0))
            if not qty0 and not net0:   # v1.106.13 (QA 7/16) a note / section line (no quantity, no amount) is not an invoice line:
                continue                 # it was sent as quantity 1 at its unit price, so the e-invoice did not add up to the invoice
            i += 1
            qty = qty0 or Decimal(1)
            price = Decimal(str(ln.get('price') or 0)) if qty0 else Decimal(0)
            if not price and ln.get('net'):
                price = Decimal(str(ln['net'])) / qty
            disc = qty * price * Decimal(str(ln.get('discount') or 0)) / 100
            uom = str(it.get('uom') or '').strip()
            row = {'line_id': str(i), 'item_code': it.get('code') or it.get('number') or None, 'name': (ln.get('description') or it.get('name') or 'Item')[:250],
                   'item_type': 'service' if it.get('service') else ('goods' if it else None), 'quantity': _d(qty, '0.001'),
                   'unit_price': _d(price, '0.0001'), 'discount_amount': _d(disc), 'tax_category': tax_category(ln.get('tax_code'), ln.get('tax_rate')),
                   'tax_percent': _d(ln.get('tax_rate') or 0)}
            code = UNITS.get(uom.lower()) if uom else 'C62'
            if code:
                row['unit_code'] = code
            else:
                row['unit'] = uom   # mapped in the connector
            lines.append(row)
        if not lines:
            raise ConnectorError('The invoice has no lines to send.', retry=False)
        out = {'source_ref': self.source_ref(doc), 'doc_type': 'credit_note' if doc.get('type') == 'credit_note' else 'invoice',
               'number': doc.get('number'), 'issue_date': str(doc.get('date') or '')[:10], 'currency': doc.get('currency') or 'AED',
               'buyer': buyer, 'lines': lines, 'expected_total': _d(doc.get('total')), 'expected_vat': _d(doc.get('vat'))}
        due = (doc.get('fields') or {}).get('due_date')
        if due:
            out['due_date'] = str(due)[:10]
        rate = getattr(rec, 'rate', None) if rec is not None else None
        if out['currency'] != 'AED' and rate:
            out['fx_rate_aed'] = _d(rate, '0.000001')
        ref = (doc.get('fields') or {}).get('reference') or (doc.get('fields') or {}).get('order')
        if ref:
            out['order_reference'] = str(ref)[:60]
        if out['doc_type'] == 'credit_note':
            orig = getattr(rec, 'original', None) if rec is not None else None
            if orig is None:
                raise ConnectorError('A credit note is sent with its original invoice – choose the original invoice on the credit note.', retry=False)
            out['original_invoice'] = {'number': orig.number, 'issue_date': str(getattr(orig, 'date', '') or '')[:10] or None}
            code = self.opt.get('credit_reason_code')
            if code:
                out['credit_reason_code'] = code
            reason = getattr(rec, 'reason', '') or getattr(rec, 'notes', '') or ''
            if reason:
                out['credit_reason'] = str(reason)[:200]
        return out, rec

    def _mark(self, rec, status, uuid=''):
        if rec is None or not hasattr(rec, 'einv_status'):
            return
        upd = ['einv_status']
        rec.einv_status = EINV.get(status, rec.einv_status)
        if uuid and hasattr(rec, 'einv_uuid'):
            rec.einv_uuid, upd = str(uuid)[:40], upd + ['einv_uuid']
        rec.save(update_fields=upd)

    def push(self, doc, link, rule):
        self.must(doc.get('type'))
        body, rec = self.payload(doc)
        try:
            r = self.http('POST', self.url + '/api/v1/documents', self.h(), json=body)
        except ConnectorError as e:
            # v1.106.13 (QA 7/16) the connector refuses invalid data with HTTP 400 too: the invoice is marked rejected and the reasons are
            # listed in words (was "Adept ASP Connector 400: {'status': 'invalid', 'errors': [...]}" and the invoice still "Ready")
            if not e.retry and ' 400: ' in e.message:
                self._mark(rec, 'invalid')
                raise ConnectorError('The e-invoice was refused: ' + e.message.split(' 400: ', 1)[1][:400]
                                     + ' – correct the invoice data (or the customer) and send it again.', retry=False)
            raise
        st = str((r or {}).get('status') or '')
        if st == 'invalid':   # the connector answered 200 but the data is wrong
            self._mark(rec, st)
            raise ConnectorError('The e-invoice was refused: ' + '; '.join(str(e) for e in (r.get('errors') or []))[:400]
                                 + ' – correct the invoice data (or the customer) and send it again.', retry=False)
        self._mark(rec, st, r.get('uuid') or '')
        return str(r.get('id') or body['source_ref']), f"{st} {r.get('uuid') or r.get('asp_reference') or ''}".strip()

    def status(self, link):
        from urllib.parse import quote
        rec = None
        try:
            from .specs import BY_KEY
            sp = BY_KEY.get(link.doc)
            if sp is not None and sp.model is not None:
                rec = sp.model.objects.filter(pk=link.object_id).first()
        except Exception:   # noqa: BLE001
            rec = None
        ref = f'{connection.schema_name}:{link.doc}:{link.object_id}'
        r = self.http('GET', self.url + '/api/v1/documents/' + quote(ref, safe=''), self.h())
        st = str((r or {}).get('status') or '')
        self._mark(rec, st, r.get('uuid') or '')
        # v1.106.9 a final e-invoice status ends the read-back (before: '' every time, so an accepted or rejected e-invoice was read
        # again at every run of the outbox job for ever, and new e-invoices waited behind them)
        return (f'einvoice_{st}' if st in FINAL else ''), {'einvoice': st, 'asp_reference': r.get('asp_reference'), 'uuid': r.get('uuid'),
                                                            'error': r.get('error'), 'final': st in FINAL}
