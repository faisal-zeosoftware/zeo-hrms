"""v1.104.0 UAE e-invoicing through Adepxa, the Adept ASP Connector (source system "Custom product").
v1.107.10 the full Adepxa 1.8 document: every buyer, line and document field the UAE e-invoice (PINT AE) uses is taken from ZEO's masters.

ZEO sends each posted tax invoice / credit note as one JSON document (POST /api/v1/documents, Authorization: Bearer <API key>); Adepxa
checks it against the UAE rules (the mandatory fields, PINT AE, the company's own field rules), builds the PINT AE XML and sends it through
the company's accredited service provider. ZEO never builds or signs the XML for this route. The answer's status and UUID go onto the
invoice (e-invoice status); the outbox reads the status back (GET /api/v1/documents/<source_ref>) until accepted / delivered / rejected.

* source_ref: "<company>:<document>:<id>" – the same for every send of one invoice: sending it again is never sent twice by Adepxa, and
  an invalid one is checked again with the corrected data.
* invalid (HTTP 400): the outbox line stops with Adepxa's message – correct the invoice data and send it again; a sent invoice is never
  changed, a credit note is issued.
* v1.107.10 what is sent, and where it comes from in ZEO:
    buyer   business partner (the company of a contact): name, legal name, name in Arabic, TRN (or the bill-to TRN of the invoice), TIN /
            Peppol id (e-invoice address and scheme), building no. + street, city, postal code, emirate (emirate / state, else the
            invoice's place of supply), country code, e-mail, phone; trade licence no. + registration authority (company) or Emirates ID /
            passport (individual); an individual without TRN or licence is a consumer (B2C – Adepxa leaves it out of e-invoicing);
            "e-invoices sent by: E-mail / Portal / Not sent" = not on e-invoicing yet (Adepxa uses the MoF's predefined address)
    lines   item: code, name, name in Arabic, goods / service, HS code, GTIN barcode, unit; VAT category from the tax's treatment in
            Accounting (SR → S, ZR → Z, EX → E, OS → O, RC → AE) or from its code; exemption reason code and reverse-charge goods type
            (connection settings); the item's "HS code" field is sent as the service accounting code of a service item; a negative line (discount, advance deducted) goes as a document discount with its reason
    document  payment means (connection setting), payment terms, date of supply, the original invoice of a credit note and its reason
            code: the code written in the reason (e.g. "DL8.61.1.D goods returned"), else words in the reason (return → D, cancel → A,
            price / discount → C, error / wrong VAT → E, volume → VD), else the connection's default; Export when the buyer is outside
            the UAE, with the sales order's Incoterm (else the connection's default); the payment term and the customer's tags for Adepxa's field rules (source fields)
* Statuses: held (waiting for approval in Adepxa) and queued show as Sent; excluded (B2C) clears the e-invoice status. Accounting
  documents also keep Adepxa's message (einv_message).
"""
import re
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.db import connection

from .connectors import Base, ConnectorError

DEFAULT_URL = 'https://einvoice.adept-sol.com'
# v1.107.10 ZEO keeps the emirate as its ISO code (AZ, DU, SH …); Adepxa takes AUH, DXB, SHJ …
EMIRATES = {'abu dhabi': 'AUH', 'abudhabi': 'AUH', 'auh': 'AUH', 'az': 'AUH', 'dubai': 'DXB', 'dxb': 'DXB', 'du': 'DXB',
            'sharjah': 'SHJ', 'shj': 'SHJ', 'sh': 'SHJ', 'ajman': 'AJM', 'ajm': 'AJM', 'aj': 'AJM',
            'umm al quwain': 'UAQ', 'umm al-quwain': 'UAQ', 'uaq': 'UAQ', 'uq': 'UAQ',
            'ras al khaimah': 'RAK', 'ras al-khaimah': 'RAK', 'rak': 'RAK', 'rk': 'RAK', 'fujairah': 'FUJ', 'fuj': 'FUJ', 'fu': 'FUJ'}
UNITS = {'pcs': 'C62', 'pc': 'C62', 'piece': 'C62', 'pieces': 'C62', 'each': 'C62', 'ea': 'C62', 'unit': 'C62', 'units': 'C62', 'nos': 'C62', 'no': 'C62',
         'kg': 'KGM', 'kgs': 'KGM', 'g': 'GRM', 'hour': 'HUR', 'hours': 'HUR', 'hr': 'HUR', 'hrs': 'HUR', 'h': 'HUR', 'day': 'DAY', 'days': 'DAY',
         'month': 'MON', 'months': 'MON', 'year': 'ANN', 'years': 'ANN', 'm': 'MTR', 'metre': 'MTR', 'meter': 'MTR', 'm2': 'MTK', 'sqm': 'MTK',
         'm3': 'MTQ', 'l': 'LTR', 'ltr': 'LTR', 'litre': 'LTR', 'liter': 'LTR', 'box': 'XBX', 'carton': 'XCT', 'set': 'SET', 'lot': 'LO', 'trip': 'C62'}
FINAL = ('accepted', 'delivered', 'rejected', 'failed', 'excluded')
# Adepxa's statuses → the invoice's e-invoice status (Not sent / Ready / Sent / Accepted / Rejected)
EINV = {'received': 'sent', 'queued': 'sent', 'held': 'sent', 'sending': 'sent', 'submitted': 'sent', 'accepted': 'accepted', 'delivered': 'accepted',
        'invalid': 'rejected', 'rejected': 'rejected', 'failed': 'rejected', 'excluded': ''}
EINV_TEXT = {'held': 'Waiting for approval in Adepxa', 'queued': 'Queued in Adepxa', 'submitted': 'Sent to the service provider',
             'accepted': 'Accepted', 'delivered': 'Delivered to the buyer', 'excluded': 'Consumer (B2C) – outside UAE e-invoicing'}
TREATMENT_CAT = {'SR': 'S', 'ZR': 'Z', 'EX': 'E', 'OS': 'O', 'RC': 'AE', 'IM': 'AE'}
CREDIT_CODES = ('DL8.61.1.A', 'DL8.61.1.B', 'DL8.61.1.C', 'DL8.61.1.D', 'DL8.61.1.E', 'VD')
CREDIT_WORDS = (('VD', ('volume',)), ('DL8.61.1.D', ('return', 'damaged')),
                ('DL8.61.1.A', ('cancel', 'not supplied')),
                ('DL8.61.1.E', ('error', 'wrong vat', 'wrong tax', 'mistake')),
                ('DL8.61.1.B', ('treatment', 'nature of supply', 'zero rated', 'exempt')),
                ('DL8.61.1.C', ('price', 'discount', 'rebate', 'adjust', 'consideration')))
ID_TYPES = {'emirates id': 'EID', 'eid': 'EID', 'emirates_id': 'EID', 'passport': 'PAS', 'pas': 'PAS'}


def _d(v, places='0.01'):
    return str(Decimal(str(v or 0)).quantize(Decimal(places), rounding=ROUND_HALF_UP))


def _s(v):
    return str(v or '').strip()


_TREAT = {}


def _treatment(code):
    """the treatment of a tax code in Accounting (SR, ZR, EX, OS, RC …); '' when there is no such tax or no Accounting app"""
    if not code:
        return ''
    key = (getattr(connection, 'schema_name', ''), code)
    if key not in _TREAT:
        t = ''
        try:
            Tax = apps.get_model('ZeoLedger', 'Tax')
            t = Tax.objects.filter(code=code).values_list('treatment', flat=True).first() or ''
        except Exception:   # noqa: BLE001 – Accounting not installed: the code decides
            t = ''
        _TREAT[key] = t
    return _TREAT[key]


def tax_category(code, rate):
    """v1.107.10 the treatment of the tax in Accounting first (SR / ZR / EX / OS / RC), then the words of the code"""
    t = _treatment(code)
    if t in TREATMENT_CAT:
        return TREATMENT_CAT[t]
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


def credit_code(reason, default=''):
    """the UAE credit note reason (BTAE-03): a code written in the reason, else its words, else the connection's default"""
    r = _s(reason)
    up = r.upper()
    for c in CREDIT_CODES:
        if re.search(r'(^|[^A-Z0-9.])' + re.escape(c) + r'($|[^A-Z0-9])', up):
            return c
    low = r.lower()
    for code, words in CREDIT_WORDS:
        if any(w in low for w in words):
            return code
    return default or ''


def _gtin(v):
    v = _s(v)
    return v if v.isdigit() and len(v) in (8, 12, 13, 14) else None


class AdeptAsp(Base):
    label = 'Adepxa (UAE e-invoicing)'
    supports = ('sales_invoice', 'credit_note')

    def __init__(self, conn):
        super().__init__(conn)
        self.url = (conn.url or DEFAULT_URL).rstrip('/')

    def h(self):
        key = self.secret()
        if not key:
            raise ConnectorError('Enter the API key Adepxa gave for this company.', retry=False)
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

    @staticmethod
    def _product(it):
        """the item master record of a line (name in Arabic, HS code, barcode)"""
        pid = (it or {}).get('id')
        if not pid:
            return None
        try:
            return apps.get_model('ZeoMasters', 'Product').objects.filter(pk=pid).first()
        except Exception:   # noqa: BLE001
            return None

    def source_ref(self, doc):
        z = doc.get('zeo') or {}
        return f"{z.get('company') or connection.schema_name}:{z.get('doc')}:{z.get('id')}"

    # -- buyer -----------------------------------------------------------------------------------------------------------------
    def buyer(self, doc, rec):
        p = doc.get('partner') or {}
        partner = None
        if rec is not None:
            partner = getattr(rec, 'partner', None) or getattr(rec, 'party', None)
        if partner is not None and getattr(partner, 'commercial_partner', None) is not None:
            partner = partner.commercial_partner        # a contact of a company: the company is the buyer

        def g(k):
            return _s(getattr(partner, k, '')) if partner is not None else ''
        trn = re.sub(r'\D', '', _s((doc.get('fields') or {}).get('trn')) or g('tax_id') or g('trn') or _s(p.get('tax_id'))) or None
        country = (g('country_code') or _s(p.get('country')) or 'AE')[:2].upper()
        street = ' '.join(x for x in (g('building_no'), g('street')) if x) or (g('address') or _s(p.get('address'))).split('\n')[0].strip()
        city = g('city') or _s(p.get('city'))
        out = {'name': g('name') or _s(p.get('name')) or _s(partner), 'legal_name': g('legal_name'), 'name_ar': g('arabic_name'),
               'trn': trn, 'street': street, 'city': city, 'postal_code': g('postal_code'), 'country': country or 'AE',
               'email': g('email') or _s(p.get('email')), 'phone': g('mobile') or g('phone') or _s(p.get('phone')), 'vat_registered': bool(trn)}
        if out['country'] == 'AE':
            out['emirate'] = emirate(g('state'), getattr(rec, 'emirate', '') if rec is not None else '', city, street)
        else:
            out['emirate'] = g('state') or city      # outside the UAE the state / province (BT-54), else the city
        # e-invoice address: the Peppol participant id kept on the partner; otherwise the TIN = the first 10 digits of the TRN
        eid, scheme = re.sub(r'\s', '', g('einvoice_id')), g('einvoice_scheme') or '0235'
        if eid:
            out['peppol_id'] = eid if ':' in eid else f'{scheme}:{eid}'
            last = eid.split(':')[-1]
            if out['peppol_id'].startswith('0235:') and last.isdigit() and len(last) == 10:
                out['tin'] = last
        if not out.get('tin') and trn and len(trn) == 15:
            out['tin'] = trn[:10]
        # legal registration: trade licence of a company, Emirates ID / passport of an individual
        kind = g('kind') or ('company' if p.get('is_company') else 'individual')
        if g('licence_no'):
            out.update(legal_reg_id=g('licence_no'), legal_reg_type='TL', legal_reg_authority=g('registration_authority'))
        elif kind != 'company' and g('id_number'):
            t = ID_TYPES.get(g('id_type').lower(), '')
            if t:
                out.update(legal_reg_id=g('id_number'), legal_reg_type=t, legal_reg_authority=g('nationality') if t == 'PAS' else 'ICP')
        out['is_consumer'] = bool(kind != 'company' and not trn and not g('licence_no'))
        out['einvoice_onboarded'] = g('einvoice_channel') not in ('email', 'portal', 'none')
        return {k: v for k, v in out.items() if v not in ('', None) or k == 'trn'}, partner

    # -- lines -----------------------------------------------------------------------------------------------------------------
    def lines(self, doc):
        lines, allowances = [], []
        i = 0
        exempt_code = _s(self.opt.get('exemption_code'))
        goods_type = _s(self.opt.get('rcm_goods_type'))
        for ln in doc.get('lines') or []:
            it = ln.get('item') or {}
            qty0 = Decimal(str(ln.get('qty') or 0))
            net0 = Decimal(str(ln.get('net') or 0))
            if not qty0 and not net0:   # v1.106.13 (QA 7/16) a note / section line (no quantity, no amount) is not an invoice line
                continue
            cat = tax_category(ln.get('tax_code'), ln.get('tax_rate'))
            pct = '5.00' if cat == 'AE' and not Decimal(str(ln.get('tax_rate') or 0)) else _d(ln.get('tax_rate') or 0)
            qty = qty0 or Decimal(1)
            price = Decimal(str(ln.get('price') or 0)) if qty0 else Decimal(0)
            if not price and ln.get('net'):
                price = Decimal(str(ln['net'])) / qty
            if price < 0 or net0 < 0:
                # v1.107.10 a negative line (a discount, an advance deducted) is a document discount with its reason (IBR-033), not a line
                allowances.append({'charge': False, 'amount': _d(abs(net0) if net0 else abs(qty * price)),
                                   'reason': (_s(ln.get('description')) or _s(it.get('name')) or 'Discount')[:100], 'reason_code': '95',
                                   'tax_category': cat, 'tax_percent': pct})
                continue
            i += 1
            disc = qty * price * Decimal(str(ln.get('discount') or 0)) / 100
            uom = _s(it.get('uom'))
            prod = self._product(it)
            service = bool(it.get('service'))
            row = {'line_id': str(i), 'item_code': it.get('code') or it.get('number') or None,
                   'name': (_s(ln.get('description')) or _s(it.get('name')) or 'Item')[:250],
                   'item_type': 'service' if service else ('goods' if it else None), 'quantity': _d(qty, '0.001'),
                   'unit_price': _d(price, '0.0001'), 'discount_amount': _d(disc), 'tax_category': cat, 'tax_percent': pct,
                   'tax_code': _s(ln.get('tax_code')) or None}
            if ln.get('description') and it.get('name') and _s(ln['description']) != _s(it['name']):
                row['name'], row['description'] = _s(it['name'])[:250], _s(ln['description'])[:500]
            if prod is not None:
                if _s(getattr(prod, 'arabic_name', '')):
                    row['name_ar'] = _s(prod.arabic_name)[:250]
                code_no = re.sub(r'\D', '', _s(getattr(prod, 'hs_code', '')))
                if code_no:   # the item's "HS code" field: the customs HS code of goods, the service accounting code of a service
                    row['sac_code' if service else 'hs_code'] = code_no
                row['standard_id'] = _gtin(getattr(prod, 'barcode', ''))
            elif re.sub(r'\D', '', _s(it.get('hs_code'))):
                row['sac_code' if service else 'hs_code'] = re.sub(r'\D', '', it['hs_code'])
            if cat == 'E' and exempt_code:
                row['exemption_reason_code'] = exempt_code
            if cat == 'AE' and goods_type:
                row['goods_type'] = goods_type
            code = UNITS.get(uom.lower()) if uom else 'C62'
            if code:
                row['unit_code'] = code
            else:
                row['unit'] = uom   # mapped in Adepxa (unit mappings)
            lines.append({k: v for k, v in row.items() if v is not None})
        return lines, allowances

    # -- the document ----------------------------------------------------------------------------------------------------------
    def payload(self, doc):
        rec = self._record(doc)
        buyer, partner = self.buyer(doc, rec)
        lines, allowances = self.lines(doc)
        if not lines:
            raise ConnectorError('The invoice has no lines to send.', retry=False)
        fl = doc.get('fields') or {}
        out = {'source_ref': self.source_ref(doc), 'doc_type': 'credit_note' if doc.get('type') == 'credit_note' else 'invoice',
               'number': doc.get('number'), 'issue_date': str(doc.get('date') or '')[:10], 'currency': doc.get('currency') or 'AED',
               'buyer': buyer, 'lines': lines, 'expected_total': _d(doc.get('total')), 'expected_vat': _d(doc.get('vat'))}
        if allowances:
            out['allowances'] = allowances
        due = fl.get('due_date')
        if due:
            out['due_date'] = str(due)[:10]
        supply = fl.get('supply_date') or (getattr(rec, 'supply_date', None) if rec is not None else None)
        if supply:
            out['supply_date'] = str(supply)[:10]
        rate = getattr(rec, 'rate', None) if rec is not None else None
        if out['currency'] != 'AED' and rate:
            out['fx_rate_aed'] = _d(rate, '0.000001')
        ref = fl.get('reference') or fl.get('order')
        if ref:
            out['order_reference'] = str(ref)[:60]
        term = getattr(rec, 'payment_term', None) if rec is not None else None
        if term is not None:
            out['payment_terms'] = _s(getattr(term, 'name', term))[:200]
        notes = _s(getattr(rec, 'notes', '')) if rec is not None else ''
        if notes and out['doc_type'] != 'credit_note':
            out['note'] = notes[:1000]
        # payment means (UNCL4461, UAE list): the connection's choice; a credit transfer needs the company's IBAN in Adepxa
        out['payment_means_code'] = (_s(self.opt.get('payment_means')) or '30').split(' ')[0]
        flags = []
        if buyer.get('country') and buyer['country'] != 'AE' and not self.opt.get('no_auto_export'):
            flags.append('export')
        if self.opt.get('free_zone'):
            flags.append('free_zone')
        if flags:
            out['transaction_flags'] = flags
        if 'export' in flags:   # BTAE-22: the Incoterm of the sales order, else the connection's default
            order = getattr(rec, 'order', None) if rec is not None else None
            inco = _s(getattr(order, 'incoterm', '')) or _s(getattr(rec, 'incoterm', '') if rec is not None else '') or _s(self.opt.get('incoterms'))
            if inco:
                out['incoterms'] = inco.upper()[:3]
        # what Adepxa's field rules can test (source fields): the payment term and the customer's tags
        sf = {}
        if out.get('payment_terms'):
            sf['_TERMS'] = out['payment_terms'].upper()
        tags = getattr(partner, 'tags', None) if partner is not None else None
        if tags and isinstance(tags, (list, tuple)):
            sf['_CUSTOMER_GROUP'] = ','.join(str(t) for t in tags)[:200].upper()
        if sf:
            out['source_fields'] = sf
        if out['doc_type'] == 'credit_note':
            orig = getattr(rec, 'original', None) if rec is not None else None
            if orig is None:
                raise ConnectorError('A credit note is sent with its original invoice – choose the original invoice on the credit note.', retry=False)
            out['original_invoice'] = {'number': orig.number, 'issue_date': str(getattr(orig, 'date', '') or '')[:10] or None}
            reason = _s(getattr(rec, 'reason', '') if rec is not None else '') or notes or _s(fl.get('reason'))
            code = credit_code(reason, _s(self.opt.get('credit_reason_code')))
            if code:
                out['credit_reason_code'] = code
            if reason:
                out['credit_reason'] = reason[:200]
        return out, rec

    def _mark(self, rec, status, uuid='', message=None):
        if rec is None or not hasattr(rec, 'einv_status'):
            return
        upd = ['einv_status']
        rec.einv_status = EINV.get(status, rec.einv_status)
        if uuid and hasattr(rec, 'einv_uuid'):
            rec.einv_uuid, upd = str(uuid)[:40], upd + ['einv_uuid']
        if hasattr(rec, 'einv_message'):   # Accounting documents: Adepxa's message
            msg = message if message is not None else EINV_TEXT.get(status, '')
            rec.einv_message, upd = str(msg or '')[:255], upd + ['einv_message']
        rec.save(update_fields=upd)

    def push(self, doc, link, rule):
        self.must(doc.get('type'))
        body, rec = self.payload(doc)
        try:
            r = self.http('POST', self.url + '/api/v1/documents', self.h(), json=body)
        except ConnectorError as e:
            # v1.106.13 (QA 7/16) Adepxa refuses invalid data with HTTP 400 too: the invoice is marked rejected and the reasons are listed
            if not e.retry and ' 400: ' in e.message:
                why = e.message.split(' 400: ', 1)[1][:400]
                self._mark(rec, 'invalid', message=why)
                raise ConnectorError('The e-invoice was refused: ' + why + ' – correct the invoice data (or the customer) and send it again.', retry=False)
            raise
        st = str((r or {}).get('status') or '')
        if st == 'invalid':   # Adepxa answered 200 but the data is wrong
            why = '; '.join(str(e) for e in (r.get('errors') or []))[:400]
            self._mark(rec, st, message=why)
            raise ConnectorError('The e-invoice was refused: ' + why + ' – correct the invoice data (or the customer) and send it again.', retry=False)
        warn = '; '.join(str(w) for w in (r.get('warnings') or []))
        self._mark(rec, st, r.get('uuid') or '', message=(EINV_TEXT.get(st, '') + (f' – {warn}' if warn else '')) or None)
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
        err = r.get('error') or '; '.join(str(e) for e in (r.get('errors') or []))
        self._mark(rec, st, r.get('uuid') or '', message=(err if st in ('invalid', 'rejected', 'failed') else None))
        # v1.106.9 a final e-invoice status ends the read-back
        return (f'einvoice_{st}' if st in FINAL else ''), {'einvoice': st, 'asp_reference': r.get('asp_reference'), 'uuid': r.get('uuid'),
                                                            'error': err or None, 'final': st in FINAL}
