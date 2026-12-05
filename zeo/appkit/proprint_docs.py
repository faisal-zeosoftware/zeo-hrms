"""v1.101.3 The printed documents of the apps in the print templates (zeo.appkit.proprint).

trade(reg, obj)        Sales quotation / order / tax invoice, Purchase RFQ / order, Accounting invoice / bill / credit / debit note
stock(obj)             Inventory delivery note, goods received note, transfer and the other stock documents
production(o)          Manufacturing production order
claim(c)               Job Costing progress claim (payment application)
pdf(kind, obj, theme)  the PDF bytes of one of them in a design"""
from decimal import Decimal

from . import proprint as PP
from .proprint import day, money, qty

D0 = Decimal('0')


def _words(v, cur):
    try:
        from PayrollPlus.services import WORD_CURRENCIES, amount_words
        if v is None or (cur or '').upper() not in WORD_CURRENCIES:   # v1.106.13 (QA 11) every currency ZEO can write, not AED only
            return ''
        en = amount_words(v, 'en', cur)
        try:   # v1.106.16 (QA 11) an Arabic or bilingual print has the amount in Arabic words too
            from . import proprint as _PP
            if _PP.PRINT_LANG.get('') in ('ar', 'both'):
                return en + '\n' + amount_words(v, 'ar', cur)
        except Exception:   # noqa: BLE001
            pass
        return en
    except Exception:   # noqa: BLE001
        return ''


def _trn(p):
    for f in ('trn', 'tax_id', 'vat_number', 'tax_number'):
        v = getattr(p, f, '') if p is not None else ''
        if v:
            return f'TRN {v}'
    return ''


def _partner(obj):
    for f in ('partner', 'supplier', 'customer'):
        if getattr(obj, f + '_id', None):
            return getattr(obj, f)
    return None


def _real(v):
    return bool(v) and str(v).strip() not in ('-', '–', '—', 'None')


def _addr(p):
    return [x for x in (getattr(p, 'address', '') or '').splitlines() if _real(x)] + ([p.city] if _real(getattr(p, 'city', '')) else [])


def _unit(r):
    if getattr(r, 'uom_id', None):
        return r.uom.code
    pr = getattr(r, 'product', None) if getattr(r, 'product_id', None) else None
    u = getattr(pr, 'uom', None) if pr is not None and getattr(pr, 'uom_id', None) else None
    return getattr(u, 'code', '') or ''


def _code(pr):
    return getattr(pr, 'number', '') or getattr(pr, 'code', '') or ''


def _currency(obj):
    try:
        from ZeoLedger.services import base_currency
        return (getattr(obj, 'currency', '') or base_currency() or 'AED').upper()
    except Exception:   # noqa: BLE001
        return (getattr(obj, 'currency', '') or 'AED').upper()


def _profile():
    try:
        from ZeoCRM.pdf import _profile as p
        return p()
    except Exception:   # noqa: BLE001
        return None


SHOWN = {'draft': 'Draft', 'paid': 'Paid', 'part_paid': 'Partly paid', 'cancelled': 'Cancelled', 'void': 'Void', 'reversed': 'Reversed',
         'approved': 'Approved', 'certified': 'Certified', 'invoiced': 'Invoiced', 'closed': 'Closed', 'done': 'Done', 'released': 'Released',
         'in_progress': 'In progress', 'sent': 'Sent'}


def _status(obj):
    """the badge: only a status the reader needs (a posted invoice shows none)"""
    return SHOWN.get(getattr(obj, 'status', ''), '')


# ------------------------------------------------------------------ Sales, Purchase, Accounting
def trade(reg, obj):
    from .docrows import layout, rows_child, rows_of
    title = reg.pdf
    if title == 'Quotation' and getattr(obj, 'status', '') not in ('quote', 'sent', 'approval', ''):
        title = 'Sales order'
    kind = getattr(obj, 'kind', '')
    if title == 'Tax invoice' and kind and kind != 'invoice':
        title = {'credit': 'Credit note', 'debit': 'Debit note', 'bill': 'Bill'}.get(kind, obj.get_kind_display())
    cur = _currency(obj)
    purchase = hasattr(obj, 'ship_to_kind') or title in ('Bill', 'Debit note', 'Request for quotation')
    who = getattr(obj, 'partner', None) if getattr(obj, 'partner_id', None) else getattr(obj, 'supplier', None) if getattr(obj, 'supplier_id', None) else None
    number = getattr(obj, 'number', '') or getattr(obj, 'quote_number', '') or ''
    prof = _profile()
    pt = obj.payment_term.name if getattr(obj, 'payment_term_id', None) else ''
    # the strip
    if title == 'Quotation':
        meta = [('Quote date', day(obj.date)), ('Valid until', day(getattr(obj, 'valid_until', None))), ('Payment term', pt), ('Customer ref.', getattr(obj, 'reference', ''))]
        hl = ('Quote total', money(getattr(obj, 'total', 0), cur))
    elif hasattr(obj, 'ship_to_kind'):
        meta = [('Order date', day(obj.date)), ('Expected delivery', day(getattr(obj, 'expected_date', None))), ('Payment term', pt),
                ('Reference', getattr(obj, 'supplier_ref', ''))]
        hl = ('Order total', money(getattr(obj, 'total', 0), cur))
    elif title == 'Sales order':
        meta = [('Order date', day(obj.date)), ('Payment term', pt), ('Customer ref.', getattr(obj, 'reference', ''))]
        hl = ('Order total', money(getattr(obj, 'total', 0), cur))
    elif getattr(obj, 'total', None) is None:   # v1.101.3 a document without prices (a delivery, a return)
        meta = [('Date', day(getattr(obj, 'date', None))), ('Reference', getattr(obj, 'reference', '') or getattr(obj, 'supplier_ref', '')),
                ('Order', str(getattr(obj, 'order', '') or ''))]
        hl = None
    else:
        meta = [('Invoice date' if not purchase else 'Date', day(obj.date)), ('Due date', day(getattr(obj, 'due_date', None))), ('Payment term', pt),
                ('Reference', getattr(obj, 'reference', '') or getattr(obj, 'supplier_ref', ''))]
        bal = getattr(obj, 'balance', None)
        hl = ('Balance due', money(bal if bal is not None and getattr(obj, 'status', '') != 'draft' else obj.total, cur))
    # who
    if hasattr(obj, 'ship_to_kind'):
        wh = obj.warehouse if getattr(obj, 'warehouse_id', None) else None
        parties = [('Supplier', [str(who or '')] + _addr(who) + [_trn(who)]),
                   ('Deliver to', [obj.ship_to_site] if obj.ship_to_kind == 'site' and getattr(obj, 'ship_to_site', '') else
                    [getattr(wh, 'name', '') or str(wh or ''), getattr(wh, 'address', '') or getattr(prof, 'letterhead_header', '')])]
    elif purchase:
        parties = [('Bill from', [str(who or '')] + _addr(who) + [_trn(who)])]
    else:
        bill = [getattr(obj, 'bill_to_name', '') or str(who or '')] + ([v for v in (getattr(obj, 'bill_to_address', '') or '').splitlines() if _real(v)] or _addr(who)) + \
            [f'TRN {obj.bill_to_trn}' if getattr(obj, 'bill_to_trn', '') else _trn(who)]
        parties = [('Bill to', bill)]
        if getattr(obj, 'ship_to_address', ''):
            parties.append(('Ship to', [bill[0]] + [v for v in obj.ship_to_address.splitlines() if _real(v)]))
    # the rows
    found = rows_child(reg)
    rows = rows_of(reg.app.regs[found[1]].model, obj) if found else []
    disc = any(getattr(r, 'discount', 0) for r in rows)
    vat_col = any(hasattr(r, 'vat') for r in rows[:1])
    priced = any(hasattr(r, 'price') and hasattr(r, 'net') for r in rows[:1])   # v1.101.3 a delivery / return has quantities only
    if priced:
        head = ['#', 'Item and description', 'Qty', 'Unit', 'Rate'] + (['Disc %'] if disc else []) + (['VAT %'] if vat_col else []) + ['Amount']
        widths = [7, 70, 14, 12, 20] + ([12] if disc else []) + ([13] if vat_col else []) + [24]
    else:
        head, widths = ['#', 'Item and description', 'Qty', 'Unit'], [8, 120, 22, 20]
    try:
        lay, _o, _l = layout(rows)
    except Exception:   # noqa: BLE001
        lay = []
    info = {x['id']: x for x in lay}
    out, n, sec, optional = [], 0, None, []

    def close():
        if sec is not None and sec.pk in info and priced:
            out.append({'kind': 'subtotal', 'cells': [f'Subtotal – {sec.description}', money(info[sec.pk]['subtotal'])]})
    for r in rows:
        if r.row_type == 'item' and getattr(r, 'optional', False):
            optional.append(r)
            continue
        if r.row_type == 'section':
            close()
            sec = r
            out.append({'kind': 'section', 'cells': [r.description]})
            continue
        if r.row_type in ('note', 'text'):
            out.append({'kind': 'note', 'cells': [r.text if r.row_type == 'text' and getattr(r, 'text', '') else r.description]})
            continue
        n += 1
        pr = r.product if getattr(r, 'product_id', None) else None
        name = str(pr.name) if pr is not None else (r.description or '')
        sub = ' · '.join(x for x in (_code(pr) if pr is not None else '', r.description if r.description and pr is not None and r.description != pr.name else '') if x)
        hide = sec is not None and getattr(sec, 'hide_prices', False)
        if not priced:
            out.append({'kind': 'item', 'cells': [str(n), (name, sub), qty(r.qty), _unit(r)]})
            continue
        net = Decimal(str(r.net or 0))
        rate_pct = (Decimal(str(getattr(r, 'vat', 0) or 0)) / net * 100) if vat_col and net else D0
        cells = [str(n), (name, sub), qty(r.qty), _unit(r), '' if hide else money(r.price)]
        if disc:
            cells.append(qty(r.discount) if getattr(r, 'discount', 0) else '')
        if vat_col:
            cells.append(f'{rate_pct:.0f} %' if rate_pct else '0 %')
        cells.append('' if hide else money(r.net))
        out.append({'kind': 'item', 'cells': cells})
    close()
    if not out and isinstance(getattr(obj, 'lines', None), list):   # a request for quotation keeps its lines as a list
        from ZeoMasters.models import Product
        names = dict(Product.objects.filter(pk__in=[x.get('product') for x in obj.lines if x.get('product')]).values_list('pk', 'name'))
        head, widths = ['#', 'Item and description', 'Qty'], [8, 140, 30]
        out = [{'kind': 'item', 'cells': [str(i), (names.get(x.get('product'), x.get('description') or ''), ''), qty(x.get('qty'))]} for i, x in enumerate(obj.lines, 1)]
    right = set(range(2, len(head))) - {3}
    blocks = [{'kind': 'table', 'head': head, 'widths': widths, 'right': right, 'center': {3} if len(head) > 3 else set(), 'rows': out}]
    if optional:
        blocks.append({'kind': 'table', 'title': 'Optional – not included in the total', 'head': ['Item and description', 'Qty', 'Rate', 'Amount'],
                       'widths': [110, 20, 24, 26], 'right': {1, 2, 3},
                       'rows': [[(r.description or str(getattr(r, 'product', '')), ''), qty(r.qty), money(r.price), money(r.net)] for r in optional]})
    # totals
    totals = []
    if getattr(obj, 'net', None) is not None:
        totals.append(('Subtotal', money(obj.net), ''))
    if getattr(obj, 'vat', None) is not None:
        totals.append(('VAT', money(obj.vat), ''))
    if getattr(obj, 'total', None) is not None:
        totals.append(('Total', money(obj.total, cur), 'grand'))
    bal = getattr(obj, 'balance', None)
    if bal is not None and getattr(obj, 'status', '') not in ('draft', '') and getattr(obj, 'total', None) is not None and bal != obj.total:
        totals += [('Paid', money(Decimal(str(obj.total)) - Decimal(str(bal))), ''), ('Balance due', money(bal, cur), 'due')]
    side = [('Amount in words', _words(getattr(obj, 'total', None), cur))]
    if not purchase and priced and getattr(obj, 'total', None) is not None and title in ('Quotation', 'Sales order', 'Tax invoice', 'Debit note'):
        side.append(('Bank details', PP.bank_text(prof, cur)))   # v1.101.3 only on what the customer pays
    notes = [('Notes', getattr(obj, 'notes', '')), ('Terms and conditions', getattr(obj, 'terms', ''))]
    sig = ['Authorised signature', 'Accepted by' if title == 'Quotation' else 'Accepted by the supplier' if hasattr(obj, 'ship_to_kind') or title == 'Request for quotation'
           else 'Checked by' if purchase else 'Received by']
    status = '' if title == 'Quotation' else _status(obj)
    return dict(title=title, number=number, status=status, meta=meta, highlight=hl, parties=parties, blocks=blocks, totals=totals, side=side,
                notes=notes, signatures=sig)


# ------------------------------------------------------------------ deliveries and returns of an order (lines kept as [{line, qty}])
def order_moves(reg, obj):
    o = obj.order
    lm = None
    for rel in ('lines',):
        try:
            lm = {ln.pk: ln for ln in getattr(o, rel).all()}
        except Exception:   # noqa: BLE001
            lm = {}
    p = _partner(o)
    is_return = type(obj).__name__ == 'Return'
    purchase = hasattr(o, 'ship_to_kind')
    title = ('Return to supplier' if purchase else 'Customer return note') if is_return else ('Goods received note' if purchase else 'Delivery note')
    rows, total = [], D0
    for i, x in enumerate(obj.lines or [], 1):
        ln = lm.get(x.get('line'))
        pr = getattr(ln, 'product', None) if ln is not None and getattr(ln, 'product_id', None) else None
        name = (pr.name if pr is not None else getattr(ln, 'description', '')) or ''
        q = Decimal(str(x.get('qty') or 0))
        total += q
        rows.append([str(i), (name, _code(pr) if pr is not None else ''), _unit(ln) if ln is not None else '', qty(getattr(ln, 'qty', '')) if ln is not None else '', qty(q)])
    wh = getattr(o, 'warehouse', None) if getattr(o, 'warehouse_id', None) else None
    whl = [getattr(wh, 'name', '') or str(wh or ''), getattr(wh, 'address', '') or '']
    them = [str(p or '')] + ([v for v in (getattr(o, 'ship_to_address', '') or '').splitlines() if _real(v)] or _addr(p)) + [_trn(p)]
    if purchase:
        parties = [('Supplier', them), ('Received at' if not is_return else 'From', whl)]
    else:
        parties = [('Deliver to' if not is_return else 'Returned by', them), ('From' if not is_return else 'Received at', whl)]
    meta = [('Date', day(getattr(obj, 'date', None))), ('Order', str(getattr(o, 'number', '') or getattr(o, 'quote_number', '') or o)),
            ('Customer ref.' if not purchase else 'Supplier ref.', getattr(o, 'reference', '') or getattr(o, 'supplier_ref', '')),
            ('Carrier', str(getattr(obj, 'carrier', '') or '') if getattr(obj, 'carrier_id', None) else '')]
    notes = [(lab, getattr(obj, f, '')) for f, lab in (('reason', 'Reason'), ('note', 'Notes'), ('notes', 'Notes')) if getattr(obj, f, '')][:2]
    return dict(title=title, number=getattr(obj, 'number', ''), status=_status(obj), meta=meta, highlight=('Total quantity', qty(total)), parties=parties,
                blocks=[{'kind': 'table', 'head': ['#', 'Item and description', 'Unit', 'Ordered', 'This ' + ('return' if is_return else 'delivery' if not purchase else 'receipt')],
                         'widths': [8, 100, 16, 22, 26], 'right': {3, 4}, 'center': {2}, 'rows': rows}],
                totals=[('Total quantity', qty(total), 'sub')], notes=notes,
                signatures=['Store keeper', 'Delivered by', 'Received by'] if not is_return else ['Received by', 'Store keeper', 'Checked by'])


# ------------------------------------------------------------------ Inventory
STOCK_TITLES = {'delivery': 'Delivery note', 'receipt': 'Goods received note', 'transfer': 'Stock transfer', 'return_in': 'Customer return note',
                'return_out': 'Return to supplier', 'scrap': 'Scrap note', 'adjustment': 'Stock adjustment', 'count': 'Stock count sheet',
                'consumption': 'Internal issue note', 'opening': 'Opening stock'}


def stock(o):
    title = STOCK_TITLES.get(o.kind, o.get_kind_display() if o.kind else 'Stock document')
    wh = o.warehouse if o.warehouse_id else None
    p = o.partner if o.partner_id else None
    lines = list(o.lines.select_related('product', 'uom'))
    valued = o.kind in ('receipt', 'opening', 'adjustment', 'return_out')
    head = ['#', 'Item and description', 'Unit', 'Qty'] + (['Unit cost', 'Value'] if valued else ['Lot / serial', 'Checked'])
    widths = [8, 88, 14, 18] + ([22, 26] if valued else [28, 20])
    rows, tq, tv = [], D0, D0
    for i, ln in enumerate(lines, 1):
        lot = getattr(ln, 'lot', '') or getattr(getattr(ln, 'lot_ref', None), 'name', '') or ''
        q = Decimal(str(ln.qty or 0))
        tq += q
        cells = [str(i), (ln.product.name, _code(ln.product)), _unit(ln), qty(q)]
        if valued:
            v = Decimal(str(ln.cost_amount if ln.cost_amount is not None else (q * Decimal(str(ln.unit_cost or 0)))))
            tv += v
            cells += [money(ln.unit_cost), money(v)]
        else:
            cells += [lot, '☐' if False else '']
        rows.append(cells)
    whl = [getattr(wh, 'name', '') or str(wh or ''), getattr(wh, 'address', '') or '']
    if o.kind in ('receipt', 'return_in'):
        parties = [('Supplier' if o.kind == 'receipt' else 'Customer', [str(p or '')] + _addr(p) + [_trn(p)]), ('Received at', whl)]
    elif o.kind == 'transfer':
        to = o.to_warehouse if o.to_warehouse_id else None
        parties = [('From', whl), ('Deliver to', [getattr(to, 'name', '') or str(to or ''), getattr(to, 'address', '') or ''])]
    else:
        parties = [('Deliver to', [str(p or '')] + _addr(p)), ('From', whl)] if p else [('From', whl)]
    meta = [('Date', day(o.date)), ('Reference', o.reference), ('Warehouse', getattr(wh, 'code', '') or str(wh or '')),
            ('Items', str(len(lines)))]
    totals = [('Total quantity', qty(tq), 'sub')] + ([('Total value', money(tv, _currency(o)), 'grand')] if valued else [])
    sig = ['Store keeper', 'Delivered by', 'Received by'] if o.kind in ('delivery', 'transfer', 'return_out') else ['Received by', 'Store keeper', 'Checked by']
    return dict(title=title, number=o.number, status=_status(o), meta=meta, highlight=('Total quantity', qty(tq)), parties=parties,
                blocks=[{'kind': 'table', 'head': head, 'widths': widths, 'right': {3} | ({4, 5} if valued else set()), 'center': {2}, 'rows': rows}],
                totals=totals, notes=[('Notes', o.note), ('Charged to', getattr(o, 'charge_to', ''))], signatures=sig)


# ------------------------------------------------------------------ Manufacturing
def production(o):
    pr = o.product
    unit = getattr(getattr(pr, 'uom', None), 'code', '') if getattr(pr, 'uom_id', None) else ''
    wh = o.warehouse if o.warehouse_id else None
    mats = list(o.materials.select_related('component', 'component__uom'))
    ops = list(o.operations.select_related('work_centre', 'machine'))
    blocks = []
    if mats:
        blocks.append({'kind': 'table', 'title': 'Components to issue', 'head': ['#', 'Component', 'Unit', 'Planned', 'Issued', 'Lot'],
                       'widths': [8, 84, 14, 22, 22, 30], 'right': {3, 4}, 'center': {2},
                       'rows': [[str(i), (m.component.name, _code(m.component)), getattr(m.component.uom, 'code', '') if m.component.uom_id else '',
                                 qty(m.planned), qty(m.issued) if m.issued else '', m.lot or ''] for i, m in enumerate(mats, 1)]})
    if ops:
        blocks.append({'kind': 'table', 'title': 'Operations', 'head': ['Step', 'Operation', 'Work centre', 'Machine', 'Planned min', 'Actual min', 'Done'],
                       'widths': [11, 64, 26, 24, 19, 19, 13], 'right': {4, 5}, 'center': {0, 6},
                       'rows': [[str(op.seq), (op.name, ''), str(op.work_centre.code), str(op.machine or ''), qty(op.planned_min),
                                 qty(op.actual_min) if op.actual_min else '', '✓' if op.done else ''] for op in ops]})
    cur = _currency(o)
    costs = [('Material', o.material_cost), ('Labour and machine', o.labour_cost), ('Overhead', o.overhead_cost),
             ('Subcontract', getattr(o, 'subcontract_cost', 0)), ('Energy', getattr(o, 'energy_cost', 0))]
    totals = [(k, money(v), '') for k, v in costs if v]
    if totals:
        tot = sum(Decimal(str(v or 0)) for _, v in costs)
        totals.append(('Total', money(tot, cur), 'grand'))
        done = Decimal(str(o.done_qty or 0)) or Decimal(str(o.qty or 0))
        if done:
            totals.append(('Unit cost', money(tot / done, cur), 'due'))
    side = [('Output', f'Made {qty(o.done_qty)} of {qty(o.qty)} {unit}' + (f', scrapped {qty(o.scrap_qty)}' if o.scrap_qty else '') if o.done_qty else ''),
            ('Notes', getattr(o, 'note', ''))]
    return dict(title='Production order', number=o.number, status=_status(o),
                meta=[('Start', day(o.start_date)), ('Due', day(o.due_date)), ('Bill of materials', str(o.bom or '')), ('Warehouse', getattr(wh, 'code', '') or '')],
                highlight=('Quantity', f'{qty(o.qty)} {unit}'.strip()),
                parties=[('Item to make', [pr.name, _code(pr), getattr(o, 'lot', '') and f'Lot {o.lot}']),
                         ('Production', [getattr(wh, 'name', '') or '', o.source_ref and f'For {o.source_ref}', str(o.project) if o.project_id else ''])],
                blocks=blocks, totals=totals, side=side, signatures=['Planned by', 'Production', 'Quality'])


# ------------------------------------------------------------------ Job Costing
def claim(c):
    job = c.job
    cur = (getattr(job, 'currency', '') or _currency(c)).upper()
    p = c.partner if c.partner_id else job.partner if getattr(job, 'partner_id', None) else None
    prof = _profile()
    lines = list(c.lines.all().order_by('billing_line__sequence', 'id'))
    contract = Decimal(str(job.contract_value or 0)) + Decimal(str(getattr(job, 'variations', 0) or 0))
    rows = [[str(i), (ln.description, ''), money(ln.contract_value), f'{Decimal(str(ln.pct_to_date or 0)):.0f} %', money(ln.to_date), money(ln.previous),
             money(ln.this_period)] for i, ln in enumerate(lines, 1)]
    if rows:
        rows.append({'kind': 'subtotal', 'cells': ['Total this period', money(sum(Decimal(str(ln.this_period or 0)) for ln in lines))]})
    due = Decimal(str(c.net or 0)) + Decimal(str(c.vat or 0))
    totals = [('Gross value to date', money(c.gross_to_date), ''), ('Less previously claimed', money(-Decimal(str(c.previous or 0))), ''),
              ('This claim', money(c.this_claim), 'sub')]
    if c.retention:
        totals.append((f'Less retention {Decimal(str(job.retention_pct or 0)):.0f} %', money(-Decimal(str(c.retention))), ''))
    if c.advance_recovery:
        totals.append(('Less advance recovery', money(-Decimal(str(c.advance_recovery))), ''))
    if c.deductions:
        totals.append(('Less deductions', money(-Decimal(str(c.deductions))), ''))
    totals += [('Net before VAT', money(c.net), 'sub'), ('VAT', money(c.vat), ''), ('Amount due', money(due, cur), 'grand')]
    return dict(title='Progress claim', number=c.number, status=_status(c),
                meta=[('Work up to', day(c.period_to)), ('Certificate no.', c.cert_number), ('Job', job.number), ('Contract value', money(contract))],
                highlight=('Amount due', money(due, cur)),
                parties=[('Customer', [str(p or '')] + _addr(p) + [_trn(p)]),
                         ('Project', [job.title, job.number, f'Contract {money(job.contract_value)} + variations {money(getattr(job, "variations", 0))}']),
                         ('Certified by', [c.certified_by, c.cert_date and f'Certified on {day(c.cert_date)}'])],
                blocks=[{'kind': 'table', 'title': 'Bill of quantities – progress', 'head': ['#', 'Description', 'Contract value', '% to date', 'Value to date', 'Previous',
                                                                                            'This period'],
                         'widths': [7, 63, 23, 15, 23, 22, 23], 'right': {2, 3, 4, 5, 6}, 'rows': rows}],
                totals=totals, side=[('Amount in words', _words(due, cur)), ('Bank details', PP.bank_text(prof, cur))],
                notes=[('Notes', c.note)], signatures=['Prepared by', 'Certified by', 'Customer approval'])


def pdf(kind, obj, theme='professional', reg=None):
    d = {'trade': lambda: trade(reg, obj), 'stock': lambda: stock(obj), 'production': lambda: production(obj), 'claim': lambda: claim(obj)}[kind]()
    return PP.render(d, theme)
