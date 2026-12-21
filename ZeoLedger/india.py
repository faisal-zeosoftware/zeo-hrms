"""v1.97.0 (#235) India accounting: GST and TDS / TCS.

  * GST: within the state the tax is CGST + SGST (half each), between states IGST – by the place of supply (the state code: the first two digits of a
    GSTIN). Rates of GST 2.0 (from 22 September 2025): 5 %, 18 % and 40 % (plus 0 / 0.25 / 3 % special rates).
  * Returns from the posted lines: GSTR-1 (B2B, B2C large, B2C small, exports, credit / debit notes, HSN summary) and GSTR-3B (3.1 outward supplies and
    reverse charge, 4 input tax credit).
  * E-invoice: the JSON of the e-invoice schema (INV-01) that the Invoice Registration Portal (IRP) registers; e-invoicing applies above an aggregate
    turnover of ₹5 crore (Notification 10/2023 – Central Tax); the IRP returns the IRN and the signed QR code.
  * TDS on suppliers' bills under section 393 of the Income-tax Act 2025 (from tax year 2026-27): contractors 1 % / 2 %, professional fees 10 %,
    technical services 2 %, rent 10 % / 2 %, commission 2 %, interest 10 %, purchase of goods 0.1 % (above ₹50 lakh); TCS on invoices at the rate set.
"""
import hashlib
import re
from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from . import services as S
from .models import Document, EntryLine, GLAccount, Tax

D0 = Decimal(0)
r2 = S.r2
STATES = {'01': 'Jammu and Kashmir', '02': 'Himachal Pradesh', '03': 'Punjab', '04': 'Chandigarh', '05': 'Uttarakhand', '06': 'Haryana', '07': 'Delhi',
          '08': 'Rajasthan', '09': 'Uttar Pradesh', '10': 'Bihar', '11': 'Sikkim', '12': 'Arunachal Pradesh', '13': 'Nagaland', '14': 'Manipur', '15': 'Mizoram',
          '16': 'Tripura', '17': 'Meghalaya', '18': 'Assam', '19': 'West Bengal', '20': 'Jharkhand', '21': 'Odisha', '22': 'Chhattisgarh', '23': 'Madhya Pradesh',
          '24': 'Gujarat', '26': 'Dadra and Nagar Haveli and Daman and Diu', '27': 'Maharashtra', '29': 'Karnataka', '30': 'Goa', '31': 'Lakshadweep',
          '32': 'Kerala', '33': 'Tamil Nadu', '34': 'Puducherry', '35': 'Andaman and Nicobar Islands', '36': 'Telangana', '37': 'Andhra Pradesh', '38': 'Ladakh',
          '97': 'Other territory', '96': 'Other country'}
TDS_RATES = {'393-T6i-1': Decimal(1), '393-T6i-2': Decimal(2), '393-T6iii-10': Decimal(10), '393-T6iii-2': Decimal(2), '393-T2ii-10': Decimal(10),
             '393-T2ii-2': Decimal(2), '393-T1ii-2': Decimal(2), '393-T5ii-10': Decimal(10), '393-T8ii-0.1': Decimal('0.1')}
B2CL_LIMIT = Decimal(100000)   # GSTR-1 table 5: inter-state B2C invoices above ₹1 lakh


def _gstin(p):
    # v1.107.2 (QA 13) only a GSTIN (15 characters: state code, PAN, entity, Z, check) – a partner's other tax number ("WHOLESALE VENDOR 6",
    # a UAE TRN) went into the e-invoice as the buyer's GSTIN and its first two letters as the state
    g = re.sub(r'\s', '', (getattr(p, 'tax_id', '') or getattr(p, 'trn', '') or '')).upper()
    return g if re.fullmatch(r'\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]', g) else ''


def _hsn(product):
    """v1.107.2 the HSN / SAC of an item: its HS code (Masters › Items › HS code) – the e-invoice and GSTR-1 looked for a field that items
    do not have and fell back to the tax's default only (every Indian invoice line "no HSN / SAC code")"""
    return (getattr(product, 'hsn_code', '') or getattr(product, 'hsn', '') or re.sub(r'\D', '', getattr(product, 'hs_code', '') or '')[:8] or '')


def place_of_supply(doc):
    if doc.place_of_supply:
        return doc.place_of_supply
    g = _gstin(doc.partner)
    return g[:2] if len(g) >= 2 and g[:2].isdigit() else ''


def intra_state(doc):
    st = S.settings()
    pos = place_of_supply(doc)
    return bool(st.gst_state) and (pos == '' or pos == st.gst_state)


def gst_split(doc, t, amount, cgst_account):
    """[(account, amount, head)]: CGST + SGST within the state (the odd paisa on CGST), IGST between states.
    v1.106.13: without the company's GST state (Settings › Accounting) the code says it – IN-GST18 within the state, IN-IGST18 between states"""
    intra = intra_state(doc) if S.settings().gst_state else 'IGST' not in (getattr(t, 'code', '') or '').upper()
    if intra:
        half = r2(amount / 2)
        return [(cgst_account, amount - half, 'CGST'), (t.sgst_account or cgst_account, half, 'SGST')]
    return [(t.igst_account or cgst_account, amount, 'IGST')]


def _acc(key, default_role):
    codes = S.settings().tds_accounts or {}
    a = GLAccount.objects.filter(code=codes.get(key, '')).first() if codes.get(key) else None
    if a is None:
        try:
            a = S.account(default_role)
        except Exception:   # noqa: BLE001
            a = None
    return a


def withholding(doc, rate, sale, side):
    """(lines, signed change of the control account in the company currency): TDS deducted from a bill, TCS added to an invoice"""
    rate = Decimal(rate or 1)
    out, wh = [], D0
    if not sale and doc.tds_section:
        pct = TDS_RATES.get(doc.tds_section, D0)
        base = Decimal(doc.net)
        if doc.tds_section == '393-T8ii-0.1':   # purchase of goods: only above ₹50 lakh a year from the supplier
            before = sum((Decimal(x.net) for x in Document.objects.filter(partner=doc.partner, kind='bill', status__in=('posted', 'part_paid', 'paid'),
                                                                                date__year=doc.date.year).exclude(pk=doc.pk)), D0)
            base = max(D0, before + base - Decimal(5_000_000)) - max(D0, before - Decimal(5_000_000))
        tds = r2(base * pct / 100)
        if tds:
            acc = _acc('tds', 'vat_out')
            S.must(acc is not None, 'Name the TDS payable account (Accounting › Setup › TDS / TCS accounts: "tds").')
            dr, cr = side(r2(tds * rate), False)
            out.append({'account': acc, 'debit': dr, 'credit': cr, 'partner': doc.partner, 'description': f'TDS {doc.get_tds_section_display()} – {doc.partner}'[:255]})
            doc.tds_amount = tds
            wh = -r2(tds * rate)
    if sale and doc.tcs_rate:
        tcs = r2(Decimal(doc.total) * Decimal(doc.tcs_rate) / 100)
        if tcs:
            acc = _acc('tcs', 'vat_out')
            S.must(acc is not None, 'Name the TCS payable account (TDS / TCS accounts: "tcs").')
            dr, cr = side(r2(tcs * rate), False)
            out.append({'account': acc, 'debit': dr, 'credit': cr, 'partner': doc.partner, 'description': f'TCS {doc.tcs_rate:g} % – {doc.partner}'[:255]})
            doc.tcs_amount = tcs
            wh = r2(tcs * rate)
    return out, wh


# ------------------------------------------------------------------ returns
def _docs(d0, d1, sale=True):
    kinds = ('invoice', 'credit') if sale else ('bill', 'debit')
    return Document.objects.filter(kind__in=kinds, date__gte=d0, date__lte=d1).exclude(status__in=('draft', 'cancelled')).select_related('partner')


def _heads(doc, due=False):
    """{IGST, CGST, SGST} posted for a document (company currency): output tax of an invoice; the input tax credit of a bill, or (due=True) the
    reverse-charge tax due on it"""
    h = defaultdict(lambda: D0)
    if doc.entry_id:
        qs = EntryLine.objects.filter(entry_id=doc.entry_id).exclude(gst_head='')
        if not doc.sale:
            qs = qs.filter(description__startswith='VAT reverse charge (due)') if due else qs.exclude(description__startswith='VAT reverse charge (due)')
        for r in qs.values('gst_head').annotate(d=Sum('debit'), c=Sum('credit')):
            v = (r['c'] or D0) - (r['d'] or D0)
            h[r['gst_head']] += v if (doc.sale or due) else -v
    return h


def _rates(doc):
    out = defaultdict(lambda: D0)
    for ln in doc.lines.select_related('tax'):
        if ln.tax_id and ln.tax.gst:
            out[ln.tax.rate] += Decimal(ln.net)
    return out


def gstr1(d0, d1):
    """the GSTR-1 tables from the posted invoices and notes"""
    st = S.settings()
    b2b, b2cl, b2cs, exp, cdnr, hsn = [], [], defaultdict(lambda: {'taxable': D0, 'igst': D0, 'cgst': D0, 'sgst': D0}), [], [], defaultdict(lambda: {'qty': D0, 'taxable': D0, 'tax': D0})
    for d in _docs(d0, d1):
        g = _gstin(d.partner)
        h = _heads(d)
        pos = place_of_supply(d) or st.gst_state
        sign = -1 if d.kind == 'credit' else 1
        exported = any(ln.tax_id and ln.tax.export for ln in d.lines.select_related('tax'))
        for ln in d.lines.select_related('tax', 'product'):
            code = (_hsn(ln.product) or (ln.tax.hsn if ln.tax_id else '') or '')
            k = (code, ln.tax.rate if ln.tax_id else D0)
            hsn[k]['qty'] += Decimal(ln.qty) * sign
            hsn[k]['taxable'] += Decimal(ln.net) * sign
            hsn[k]['tax'] += Decimal(ln.vat) * sign
        row = {'gstin': g, 'party': str(d.partner), 'number': d.number, 'date': d.date.isoformat(), 'value': float(d.total), 'pos': pos,
               'taxable': float(d.net), 'igst': float(h['IGST']), 'cgst': float(h['CGST']), 'sgst': float(h['SGST'])}
        if d.kind == 'credit':
            if g:
                cdnr.append(dict(row, note_type='C', original=d.original.number if d.original_id else ''))
            continue
        if exported:
            exp.append(row)
        elif g:
            b2b.append(row)
        elif pos != st.gst_state and Decimal(d.total) > B2CL_LIMIT:
            b2cl.append(row)
        else:
            for rate, net in _rates(d).items():
                v = b2cs[(pos, rate)]
                v['taxable'] += net
            v = b2cs[(pos, max(_rates(d) or {D0: 0}))]
            v['igst'] += h['IGST']; v['cgst'] += h['CGST']; v['sgst'] += h['SGST']
    return {'b2b': b2b, 'b2cl': b2cl, 'exp': exp, 'cdnr': cdnr,
            'b2cs': [{'pos': k[0], 'rate': float(k[1]), 'taxable': float(r2(v['taxable'])), 'igst': float(r2(v['igst'])), 'cgst': float(r2(v['cgst'])),
                      'sgst': float(r2(v['sgst']))} for k, v in sorted(b2cs.items())],
            'hsn': [{'hsn': k[0], 'rate': float(k[1]), 'qty': float(v['qty']), 'taxable': float(r2(v['taxable'])), 'tax': float(r2(v['tax']))} for k, v in sorted(hsn.items())]}


def gstr3b(d0, d1):
    """GSTR-3B: 3.1 (a) taxable outward supplies, (b) zero rated, (c) nil / exempt, (d) inward supplies under reverse charge; 4 (A) ITC available, (D) not
    available (blocked) and the net ITC; the tax payable by head"""
    t = {k: {'taxable': D0, 'igst': D0, 'cgst': D0, 'sgst': D0} for k in ('3.1a', '3.1b', '3.1c', '3.1d', '4A5', '4A3', '4D', '4C')}
    for d in _docs(d0, d1, True):
        sign = -1 if d.kind == 'credit' else 1
        h = _heads(d)
        for ln in d.lines.select_related('tax'):
            tr = ln.tax.treatment if ln.tax_id else 'SR'
            k = '3.1b' if tr == 'ZR' else ('3.1c' if tr in ('EX', 'OS') else '3.1a')
            t[k]['taxable'] += Decimal(ln.net) * sign
        for head in ('IGST', 'CGST', 'SGST'):
            t['3.1a'][head.lower()] += h[head]
    for d in _docs(d0, d1, False):
        sign = -1 if d.kind == 'debit' else 1
        h = _heads(d)
        rc = any(ln.tax_id and ln.tax.treatment in ('RC', 'IM') for ln in d.lines.select_related('tax'))
        blocked = any(ln.tax_id and ln.tax.treatment == 'BL' for ln in d.lines.select_related('tax'))
        key = '4D' if blocked else ('4A3' if rc else '4A5')
        t[key]['taxable'] += Decimal(d.net) * sign
        for head in ('IGST', 'CGST', 'SGST'):
            t[key][head.lower()] += h[head]
        if rc:
            t['3.1d']['taxable'] += Decimal(d.net) * sign
            hd = _heads(d, due=True)
            for head in ('IGST', 'CGST', 'SGST'):
                t['3.1d'][head.lower()] += hd[head]
    for head in ('igst', 'cgst', 'sgst'):
        t['4C'][head] = t['4A5'][head] + t['4A3'][head]
    payable = {head: r2(t['3.1a'][head] + t['3.1d'][head] - t['4C'][head]) for head in ('igst', 'cgst', 'sgst')}
    for k in t:
        for f in t[k]:
            t[k][f] = r2(t[k][f])
    return t, payable


# ------------------------------------------------------------------ e-invoice (INV-01) and IRN
def irn_of(gstin, fy, doc_type, number):
    """the IRN the portal computes: SHA-256 of the supplier GSTIN, the financial year, the document type and number"""
    return hashlib.sha256(f'{gstin}{fy}{doc_type}{number}'.upper().encode()).hexdigest()


def fy_of(d):
    y = d.year if d.month >= 4 else d.year - 1
    return f'{y}-{str(y + 1)[-2:]}'


def _pin(*texts):
    import re
    for t in texts:
        m = re.search(r'(?<!\d)([1-9]\d{5})(?!\d)', str(t or ''))
        if m:
            return m.group(1)
    return ''


def _seller():
    """v1.107.2 the company's legal name and address (the company master: address lines, city, PIN code)"""
    from django.db import connection
    t = getattr(connection, 'tenant', None)
    try:   # the company of the schema (the connection's tenant is not always the company: jobs, schema_context)
        from UserManagement.models import company as _C
        t = _C.objects.filter(schema_name=connection.schema_name).first() or t
    except Exception:   # noqa: BLE001
        pass
    a1, a2, city = (getattr(t, 'address_line1', '') or ''), (getattr(t, 'address_line2', '') or ''), (getattr(t, 'city', '') or '')
    return {'name': (getattr(t, 'name', '') or '').strip(), 'addr1': a1 or city, 'addr2': a2, 'loc': city or a1, 'pin': _pin(getattr(t, 'pincode', ''), a2, a1)}


def _buyer(p):
    lines = [x.strip() for x in str(getattr(p, 'address', '') or '').replace(',', '\n').splitlines() if x.strip()]
    city = (getattr(p, 'city', '') or '').strip()
    return {'addr1': (lines[0] if lines else city), 'addr2': ', '.join(lines[1:3]), 'loc': city or (lines[-1] if lines else ''),
            'pin': _pin(getattr(p, 'address', ''), city)}


def _addr(a):
    out = {'Addr1': (a.get('addr1') or '')[:100], 'Loc': (a.get('loc') or '')[:50]}
    if a.get('addr2'):
        out['Addr2'] = a['addr2'][:100]
    if a.get('pin'):
        out['Pin'] = int(a['pin'])
    return out


def _abroad(p):
    c = str(getattr(p, 'country', '') or '').strip().lower()
    return bool(c) and c not in ('in', 'ind', 'india', 'bharat')


def _buyer_dtls(doc, p, g, st):
    """v1.107.2 (QA 13) the buyer: a buyer abroad is state 96 (other country) with PIN 999999 as the IRP asks; an unregistered Indian buyer
    takes the place of supply as its state (it was empty)"""
    if not g and _abroad(p):
        return dict({'Gstin': 'URP', 'LglNm': str(p), 'Pos': '96', 'Stcd': '96'}, **dict(_addr(_buyer(p)), Pin=999999))
    pos = place_of_supply(doc) or st.gst_state
    return dict({'Gstin': g or 'URP', 'LglNm': str(p), 'Pos': pos, 'Stcd': (g[:2] if g else pos)}, **_addr(_buyer(p)))


def einvoice_json(doc):
    st = S.settings()
    p = doc.partner
    g = _gstin(p)
    intra = intra_state(doc)
    items = []
    for i, ln in enumerate(doc.lines.select_related('tax', 'product'), 1):
        rate = Decimal(ln.tax.rate) if ln.tax_id else D0
        tax = Decimal(ln.vat)
        hsn = (_hsn(ln.product) or (ln.tax.hsn if ln.tax_id else '') or '')
        items.append({'SlNo': str(i), 'PrdDesc': (ln.description or str(ln.product or ''))[:300], 'IsServc': 'Y' if hsn.startswith('99') else 'N', 'HsnCd': hsn,
                      'Qty': float(ln.qty), 'Unit': 'NOS', 'UnitPrice': float(ln.price), 'TotAmt': float(r2(Decimal(ln.qty) * Decimal(ln.price))),
                      'Discount': float(r2(Decimal(ln.qty) * Decimal(ln.price) - Decimal(ln.net))), 'AssAmt': float(ln.net), 'GstRt': float(rate),
                      'IgstAmt': 0 if intra else float(tax), 'CgstAmt': float(tax - r2(tax / 2)) if intra else 0, 'SgstAmt': float(r2(tax / 2)) if intra else 0,
                      'TotItemVal': float(Decimal(ln.net) + tax)})
    vat = Decimal(doc.vat)
    exp = any(ln.tax_id and ln.tax.export for ln in doc.lines.select_related('tax')) or (not g and _abroad(p))
    return {'Version': '1.1', 'TranDtls': {'TaxSch': 'GST', 'SupTyp': ('EXPWP' if vat else 'EXPWOP') if exp else 'B2B',
                                           'RegRev': 'N'},
            'DocDtls': {'Typ': 'CRN' if doc.kind == 'credit' else 'INV', 'No': doc.number, 'Dt': doc.date.strftime('%d/%m/%Y')},
            # v1.107.2 (QA 13) the seller's legal name and the address of both parties, which the IRP requires (INV-01 v1.1): the
            # seller's name was always empty (S.company_name did not exist) and Addr1 / Loc / Pin were missing – the IRP refused every JSON
            'SellerDtls': dict({'Gstin': st.trn, 'LglNm': _seller()['name'], 'Stcd': st.gst_state}, **_addr(_seller())),
            'BuyerDtls': _buyer_dtls(doc, p, g, st),
            'ItemList': items,
            'ValDtls': {'AssVal': float(doc.net), 'IgstVal': 0 if intra else float(vat), 'CgstVal': float(vat - r2(vat / 2)) if intra else 0,
                        'SgstVal': float(r2(vat / 2)) if intra else 0, 'TotInvVal': float(doc.total)}}


def einvoice_problems(doc):
    st = S.settings()
    out = []
    if len(st.trn or '') != 15:
        out.append('The company GSTIN (15 characters) is missing (Accounting › Setup › tax registration number).')
    if not st.gst_state:
        out.append('The GST state of the business is missing (Accounting › Setup).')
    if not doc.number:
        out.append('Post the invoice first.')
    se = _seller()   # v1.107.2 the IRP needs the seller's name and address with its PIN code, and the buyer's address
    if not se['name'] or not se['addr1'] or not se['pin']:
        out.append('The company address with its 6-digit PIN code is missing (Settings › Company).')
    export = any(ln.tax_id and ln.tax.export for ln in doc.lines.select_related('tax'))
    if _gstin(doc.partner) and not export:
        b = _buyer(doc.partner)
        if not b['addr1'] or not b['pin']:
            out.append(f'The address of {doc.partner} with its 6-digit PIN code is missing (the business partner).')
    for ln in doc.lines.select_related('tax', 'product'):
        if not (_hsn(ln.product) or (ln.tax.hsn if ln.tax_id else '')):
            out.append(f'Line {ln.description or ln.product}: no HSN / SAC code.')
            break
    return out


def tds_register(d0, d1):
    rows = []
    for d in Document.objects.filter(kind='bill', date__gte=d0, date__lte=d1, tds_amount__gt=0).select_related('partner').order_by('date'):
        rows.append({'date': d.date.isoformat(), 'bill': d.number, 'supplier': str(d.partner), 'pan': (getattr(d.partner, 'pan', '') or _gstin(d.partner)[2:12]),
                     'section': d.get_tds_section_display(), 'amount': float(d.net), 'rate': float(TDS_RATES.get(d.tds_section, 0)), 'tds': float(d.tds_amount)})
    return rows


# ------------------------------------------------------------------ the India pack (GST codes and accounts)
def ensure_pack():
    """the GST accounts and codes (5 / 18 / 40 %, zero rated export, exempt, reverse charge) on a company without them"""
    acc = {}
    for code, name, grp, typ in (('1361', 'Input CGST', 'current_asset', 'asset'), ('1362', 'Input SGST', 'current_asset', 'asset'), ('1363', 'Input IGST', 'current_asset', 'asset'),
                                 ('2211', 'Output CGST', 'tax', 'liability'), ('2212', 'Output SGST', 'tax', 'liability'), ('2213', 'Output IGST', 'tax', 'liability'),
                                 ('2240', 'TDS payable', 'tax', 'liability'), ('2245', 'TCS payable', 'tax', 'liability')):
        a = GLAccount.objects.filter(code=code).first()
        if a is None:
            a = GLAccount.objects.create(code=code, name=name, group=grp, type=typ)
        acc[code] = a
    made = 0
    for rate in (5, 18, 40):
        for use, (c, s_, i) in (('sale', ('2211', '2212', '2213')), ('purchase', ('1361', '1362', '1363'))):
            code = f'GST{rate}{"S" if use == "sale" else "P"}'
            if not Tax.objects.filter(code=code).exists():
                Tax.objects.create(code=code, name=f'GST {rate} % – {"sales" if use == "sale" else "purchases"}', use=use, treatment='SR', rate=rate, gst=True,
                                   account=acc[c], sgst_account=acc[s_], igst_account=acc[i])
                made += 1
    for code, name, use, tr, extra in (('GST0EXP', 'Exports under LUT (zero rated)', 'sale', 'ZR', {'export': True}), ('GSTEX', 'Exempt / nil rated', 'sale', 'EX', {}),
                                       ('GST18RC', 'GST 18 % reverse charge (purchases)', 'purchase', 'RC', {})):
        if not Tax.objects.filter(code=code).exists():
            Tax.objects.create(code=code, name=name, use=use, treatment=tr, rate=18 if tr == 'RC' else 0, gst=True, account=acc['1363'] if use == 'purchase' else acc['2213'],
                               sgst_account=acc['1362'] if use == 'purchase' else acc['2212'], igst_account=acc['1363'] if use == 'purchase' else acc['2213'],
                               rc_account=acc['2213'] if tr == 'RC' else None, **extra)
            made += 1
    st = S.settings()
    if not st.tds_accounts:
        st.tds_accounts = {'tds': '2240', 'tcs': '2245'}
        st.save(update_fields=['tds_accounts'])
    return made
