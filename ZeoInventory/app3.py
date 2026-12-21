"""v1.105.3 Inventory: pallets and containers (LPN / SSCC), the receipt route (1, 2 or 3 steps), quality check on receipt,
projected stock / available to promise, near-expiry warnings, slow-moving and dead stock, customer consignment usage."""
from decimal import Decimal

from zeo.appkit.engine import Act, AppError, Reg, today
from zeo.appkit.features import Feature as _F, counts as _counts

from . import services as S
from . import wms as W
from .app import ALL, MGR, PAGE, STORE, VIEW, app, tbl
from .models import Bin, Container, CustomerUsage, CustomerUsageLine, ItemSetting, ReceiptCheck, StockDoc, Warehouse

R = app.reg
ACCT_STORE = ('inv_manager', 'inv_storekeeper', 'inv_accountant')


def _run(fn):
    try:
        return fn()
    except S.InvError as e:
        raise AppError(e.message, e.field)


def _must(cond, msg, field=None):
    if not cond:
        raise AppError(msg, field)


def _bin_of(wh, code, field='bin'):
    if not code:
        return None
    b = Bin.objects.filter(warehouse=wh, code=code.strip(), is_active=True).first()
    _must(b is not None, f'No bin {code} in {wh.code}.', field)
    return b


def _q(v):
    return f'{Decimal(v or 0).normalize():f}'


# ------------------------------------------------------------------ forms of the existing registers
def _add(kind, attr, names, after=None):
    r = app.regs[kind]
    cur = list(getattr(r, attr))
    for n in names:
        if n in cur:
            continue
        if after and after in cur:
            cur.insert(cur.index(after) + 1, n)
            after = n
        else:
            cur.append(n)
    setattr(r, attr, tuple(cur))


_add('line', 'form', ('container', 'to_container', 'unpack'), after='to_bin')
_add('line', 'cols', ('container',), after='to_bin')
_add('warehouse', 'form', ('kind', 'partner', 'receipt_steps'), after='address')
_add('warehouse', 'cols', ('kind', 'receipt_steps'))
_add('item', 'form', ('inspect_receipt', 'sample_percent', 'check_list'), after='min_life_days')
app.settings_fields = tuple(app.settings_fields) + ('expiry_warn_days', 'slow_days', 'dead_days', 'sscc_prefix')
app.option('containers', lambda: Container.objects.exclude(status__in=('shipped',)), lambda x: f'{x.number} {x.get_kind_display()}'
           + (f' – {x.warehouse.code}' if x.warehouse_id else ''), ('number', 'reference'), Container)
# v1.106.9 (sweep) without the model: registered with it, this list became the picker of EVERY warehouse field of Inventory (bins,
# reorder rules, count plans, reservations, operation types, put-away rules …) – only customer consignment warehouses were offered
app.option('consignment-warehouses', lambda: Warehouse.objects.filter(kind='customer', is_active=True), lambda x: str(x), ('code', 'name'))

_old_wh_saver = app.regs['warehouse'].saver


def wh_saver(o, request, creating, old):
    if o.kind == 'customer':
        _must(o.partner_id, 'Choose the customer whose site this consignment warehouse is.', 'partner')
        o.receipt_steps = '1'
    return _old_wh_saver(o, request, creating, old) if _old_wh_saver else (o.save() or o)


app.regs['warehouse'].saver = wh_saver


# ------------------------------------------------------------------ the scan of a pallet number on a document
_rdoc = app.regs['doc']
_scan = next(a for a in _rdoc.actions if a.name == 'scan')
_scan_fn = _scan.run


def a_scan(o, request, f):
    r = _run(lambda: W.scan_into(o, f.s('code'))) if o.status == 'draft' else None
    if r is not None:
        c, n = r
        return {'message': f'Pallet {c.number}: {n} line(s) added with what it holds.'}
    return _scan_fn(o, request, f)


_scan.run = a_scan


def doc_extra3(o, request):
    out = {}
    if o.kind == 'receipt' and o.status == 'posted':
        rows = [{'number': c.number, 'item': str(c.product), 'lot': c.lot or c.serial, 'qty': float(c.qty), 'sample': float(c.sample_qty),
                 'status': c.get_status_display(), '_url': f'{PAGE}r/qcheck/{c.pk}'} for c in o.checks.select_related('product')]
        if rows:
            out['tables'] = [tbl('Quality checks', [('number', 'Check', 'text'), ('item', 'Item', 'text'), ('lot', 'Lot', 'text'), ('qty', 'Received', 'number'),
                                                    ('sample', 'Sample', 'number'), ('status', 'Status', 'text')], rows)]
        pa = StockDoc.objects.filter(kind='transfer', origin_ref=o.number, reference__startswith='Put-away')
        if pa.exists():
            out.setdefault('tables', []).append(tbl('Put-away', [('number', 'Transfer', 'text'), ('status', 'Status', 'text')],
                                                    [{'number': d.number, 'status': d.get_status_display(), '_url': f'{PAGE}r/doc/{d.pk}'} for d in pa]))
    return out


_old_doc_extra = _rdoc.extra


def _doc_extra(o, request):
    base = _old_doc_extra(o, request) if _old_doc_extra else {}
    more = doc_extra3(o, request)
    if more.get('tables'):
        base = dict(base or {})
        base['tables'] = list(base.get('tables') or []) + more['tables']
    return base


_rdoc.extra = _doc_extra


# ------------------------------------------------------------------ pallets and containers
def cont_defaults(o, request):
    o.kind = o.kind or 'pallet'


def cont_saver(o, request, creating, old):
    if not o.number:
        o.number = _run(W.new_number)
    if Container.objects.filter(number=o.number).exclude(pk=o.pk).exists():
        raise AppError(f'{o.number} is used already.', 'number')
    if o.bin_id and o.warehouse_id and o.bin.warehouse_id != o.warehouse_id:
        raise AppError('The bin is not in that warehouse.', 'bin')
    if creating and request is not None and getattr(request.user, 'is_authenticated', False):
        o.created_by = request.user
    o.save()
    return o


def cont_extra(o, request):
    from ZeoMasters.models import Product
    rows = W.contents(o)
    names = {p.pk: str(p) for p in Product.objects.filter(pk__in={r['product_id'] for r in rows})}
    bins = {b.pk: b.code for b in Bin.objects.filter(pk__in={r['bin_id'] for r in rows if r['bin_id']})}
    whs = {w.pk: w.code for w in Warehouse.objects.filter(pk__in={r['warehouse_id'] for r in rows})}
    t = [{'item': names.get(r['product_id'], ''), 'lot': r['serial'] or r['lot'], 'expiry': r['exp'].strftime('%d/%m/%Y') if r['exp'] else '',
          'qty': float(r['q']), 'warehouse': whs.get(r['warehouse_id'], ''), 'bin': bins.get(r['bin_id'], '')} for r in rows]
    hist = [{'number': m.doc.number if m.doc_id else '', 'date': m.date.strftime('%d/%m/%Y'), 'kind': m.kind, 'item': str(m.product), 'qty': float(m.qty),
             '_url': f'{PAGE}r/doc/{m.doc_id}' if m.doc_id else ''} for m in o.moves.select_related('doc', 'product').order_by('-seq', '-pk')[:100]]
    return {'tables': [tbl('On the pallet', [('item', 'Item', 'text'), ('lot', 'Lot / serial', 'text'), ('expiry', 'Expiry', 'text'), ('qty', 'Quantity', 'number'),
                                              ('warehouse', 'Warehouse', 'text'), ('bin', 'Bin', 'text')], t),
                       tbl('Movements', [('number', 'Document', 'text'), ('date', 'Date', 'text'), ('kind', 'Movement', 'text'), ('item', 'Item', 'text'),
                                         ('qty', 'Quantity', 'number')], hist)],
            'label_url': f'/zeo-inventory/api/labels/?kind=container&ids={o.pk}'}


def a_pack(o, request, f):
    from ZeoMasters.models import Product
    p = f.obj('product', Product, True, 'Item')
    if f.has('warehouse') and f.s('warehouse') and o.warehouse_id is None:
        o.warehouse = f.obj('warehouse', Warehouse, True, 'Warehouse')
        o.save(update_fields=['warehouse'])
    _must(o.warehouse_id, 'Choose the warehouse of the pallet.', 'warehouse')
    b = _bin_of(o.warehouse, f.s('bin')) or o.bin
    tr = _run(lambda: W.pack(o, p, f.n('qty', None) or 0, f.s('lot'), b, request.user))
    app.event('container', o.pk, f'Packed {p} × {_q(f.n("qty"))} ({tr.number})', request.user)
    return {'message': f'{p} × {_q(f.n("qty"))} on {o.number} ({tr.number}).'}


def a_move(o, request, f):
    to = f.obj('warehouse', Warehouse, False, 'Warehouse') if f.s('warehouse') else o.warehouse
    _must(to is not None, 'Choose where the pallet goes.', 'warehouse')
    b = _bin_of(to, f.s('bin'))
    tr = _run(lambda: W.move(o, to, b, request.user, two_step=f.s('two_step') == 'yes'))
    app.event('container', o.pk, f'Moved to {to.code}{" " + b.code if b else ""} ({tr.number})', request.user)
    return {'message': f'{o.number} moved to {to.code}{" / " + b.code if b else ""} with {tr.lines.count()} line(s) ({tr.number}).'}


def a_unpack(o, request, f):
    tr = _run(lambda: W.unpack(o, request.user))
    app.event('container', o.pk, f'Unpacked ({tr.number})', request.user)
    return {'message': f'{o.number} unpacked – {tr.lines.count()} line(s) back to loose stock ({tr.number}).'}


def a_ship(o, request, f):
    from ZeoMasters.models import Partner
    p = f.obj('partner', Partner, True, 'Customer')
    dn = _run(lambda: W.ship(o, p, request.user, f.s('reference')))
    app.event('container', o.pk, f'Delivery {dn.number} to {p}', request.user)
    return {'message': f'Delivery {dn.number} made with what {o.number} holds – post it when it leaves.', 'open': f'r/doc/{dn.pk}'}


R(Reg('container', Container, 'Pallet / container', 'Pallets and containers', 'Stock',
      cols=('number', 'kind', 'status', 'warehouse', 'bin', 'partner', 'reference', 'created_at'),
      form=('number', 'kind', 'warehouse', 'bin', 'reference', 'weight', 'note'), manage=STORE, view=ALL,
      search=('number', 'reference'), filters=('kind', 'status', 'warehouse'), title='number', subtitle='kind',
      defaults=cont_defaults, saver=cont_saver, extra=cont_extra, files=False, deletable=True,
      info=('status', 'partner', 'last_doc', 'created_by', 'created_at'),
      actions=[Act('pack', 'Put stock on it', a_pack, lambda o, r: o.status in ('open', 'stored', 'empty') and app.any(r, *STORE),
                   fields=(('product', 'Item', 'opt:items', True), ('qty', 'Quantity', 'number', True), ('lot', 'Lot', 'text', False),
                           ('warehouse', 'Warehouse (a new pallet)', 'opt:warehouses', False), ('bin', 'Bin (code)', 'text', False))),
               Act('move', 'Move the pallet', a_move, lambda o, r: o.status == 'stored' and app.any(r, *STORE), style='primary',
                   fields=(('warehouse', 'To warehouse', 'opt:warehouses', False), ('bin', 'To bin (code)', 'text', False),
                           ('two_step', 'Two steps (ship, then receive)', 'choice:no=No|yes=Yes', False))),
               Act('ship', 'Deliver the pallet', a_ship, lambda o, r: o.status == 'stored' and app.any(r, *STORE),
                   fields=(('partner', 'Customer', 'opt:partners', True), ('reference', 'Reference', 'text', False))),
               Act('unpack', 'Unpack', a_unpack, lambda o, r: o.status == 'stored' and app.any(r, *STORE), confirm='Everything back to loose stock?')],
      help='A pallet, carton or container with its own number (LPN, or SSCC-18 with the GS1 company prefix of Settings): received into, moved, '
           'delivered and unpacked whole. Scan its number on a document to add what it holds.'))


# ------------------------------------------------------------------ quality check on receipt
def qc_extra(o, request):
    rows = [{'check': x.get('check', ''), 'result': x.get('result', '')} for x in (o.checklist or [])]
    out = {'tables': [tbl('Checklist', [('check', 'Check', 'text'), ('result', 'Result', 'text')], rows)]} if rows else {}
    if o.status == 'pending':
        out['warnings'] = [f'Held in {o.bin.code if o.bin_id else "the receiving bin"} – not picked until checked. Sample: {_q(o.sample_qty)} of {_q(o.qty)}.']
    return out


def a_result(o, request, f):
    raw = f.s('results') or ''
    res = {}
    for line in raw.splitlines():
        if ':' in line:
            k, v = line.split(':', 1)
            res[k.strip()] = v.strip()
    acc = f.n('accepted', None)
    rej = f.n('rejected', None)
    if acc is None and rej is None:
        acc, rej = o.qty, Decimal(0)
    elif acc is None:
        acc = o.qty - Decimal(rej)
    elif rej is None:
        rej = o.qty - Decimal(acc)
    c = _run(lambda: W.pass_check(o, acc, rej, res, f.s('reject_to'), f.s('note'), request.user))
    app.event('qcheck', o.pk, f'{c.get_status_display()}: passed {_q(c.accepted)}, failed {_q(c.rejected)}' + (f' ({c.get_reject_to_display()})' if c.reject_to else ''),
              request.user)
    msg = f'{c.number} {c.get_status_display().lower()}: {_q(c.accepted)} passed'
    if c.putaway_doc_id:
        msg += f' – {c.putaway_doc.number} ' + ('put away' if c.putaway_doc.status == 'posted' else 'to put away (draft)')
    if c.rejected:
        msg += f'; {_q(c.rejected)} failed – {c.get_reject_to_display().lower()} ({c.reject_doc.number})'
    return {'message': msg + '.'}


R(Reg('qcheck', ReceiptCheck, 'Quality check', 'Quality checks (receipts)', 'Stock',
      cols=('number', 'doc', 'product', 'lot', 'qty', 'sample_qty', 'accepted', 'rejected', 'status', 'created_at'),
      form=('note',), manage=STORE, view=VIEW, create='none', search=('number', 'product__name', 'lot', 'doc__number'),
      filters=('status', 'warehouse', 'reject_to'), title='number', subtitle='product', extra=qc_extra,
      info=('doc', 'warehouse', 'bin', 'container', 'expiry', 'reject_to', 'putaway_doc', 'reject_doc', 'checked_by', 'checked_at'),
      edit_when=lambda o: o.status == 'pending',
      actions=[Act('result', 'Record the result', a_result, lambda o, r: o.status == 'pending' and app.any(r, *STORE), style='primary',
                   fields=(('accepted', 'Passed', 'number', False), ('rejected', 'Failed', 'number', False),
                           ('reject_to', 'Failed goods', 'choice:return=Return to the supplier|damaged=To the damaged bin|scrap=Scrap', False),
                           ('results', 'Checklist results (check: result, one a line)', 'textarea', False), ('note', 'Note', 'text', False)))],
      help='Goods received for an item with "quality check on receipt" (or into a three-step warehouse) wait in the quality bin – a lot in quarantine – '
           'until the result: what passed is put away, what failed is returned, moved to the damaged bin or scrapped.'))


# ------------------------------------------------------------------ customer consignment usage
def cu_defaults(o, request):
    o.date = o.date or today()


def cu_check(o, request, old):
    if o.warehouse_id:
        _must(o.warehouse.kind == 'customer', f'{o.warehouse} is not a consignment warehouse at a customer.', 'warehouse')
        if o.warehouse.partner_id and not o.partner_id:
            o.partner_id = o.warehouse.partner_id
        _must(not o.warehouse.partner_id or o.warehouse.partner_id == o.partner_id, f'{o.warehouse} holds the stock of {o.warehouse.partner}.', 'partner')


def cu_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('cusage', 'CU', on=getattr(o, 'date', None))
    o.save()
    return o


def cu_extra(o, request):
    from ZeoMasters.models import Product
    rows = W.customer_stock(o.warehouse) if o.warehouse_id else []
    names = {p.pk: str(p) for p in Product.objects.filter(pk__in={r['product_id'] for r in rows})}
    return {'tables': [tbl('Our stock at the customer', [('item', 'Item', 'text'), ('lot', 'Lot', 'text'), ('qty', 'Quantity', 'number')],
                           [{'item': names.get(r['product_id'], ''), 'lot': r['lot'], 'qty': float(r['q'])} for r in rows])]}


def a_cu_count(o, request, f):
    n = _run(lambda: W.usage_from_count(o, f.s('count')))
    return {'message': f'{n} line(s) of usage from the count.'}


def a_cu_post(o, request, f):
    u = _run(lambda: W.post_usage(o, request.user))
    app.event('cusage', o.pk, f'Posted: delivery {u.delivery.number}, invoice {u.invoice_number}', request.user)
    return {'message': f'{u.number}: delivery {u.delivery.number} from {u.warehouse.code}, invoice {u.invoice_number} ({u.total:,.2f} before VAT).'}


def cul_defaults(o, request):
    if o.usage_id and o.product_id and o.price is None:
        o.price = W.consign_price(o.usage.partner, o.product, o.usage.date)


def cul_check(o, request, old):
    _must(o.usage.status == 'draft', 'The usage is posted.')
    _must(Decimal(o.qty or 0) > 0, 'Enter the quantity used.', 'qty')
    if o.price is None and o.product_id:
        o.price = W.consign_price(o.usage.partner, o.product, o.usage.date)


R(Reg('cusage', CustomerUsage, 'Consignment usage', 'Consignment usage (customers)', 'Stock',
      cols=('number', 'date', 'partner', 'warehouse', 'reference', 'total', 'invoice_number', 'status'),
      form=('partner', 'warehouse', 'date', 'reference', 'note'), manage=ACCT_STORE, view=VIEW,
      search=('number', 'reference', 'partner__name', 'invoice_number'), filters=('status', 'partner', 'warehouse'), title='number', subtitle='partner',
      defaults=cu_defaults, check=cu_check, saver=cu_saver, extra=cu_extra, edit_when=lambda o: o.status == 'draft',
      info=('delivery', 'invoice_number', 'total', 'posted_by', 'posted_at'), children=(('Items used', 'cusage_line', 'usage'),), deletable=True,
      actions=[Act('count', 'From the customer\'s count', a_cu_count, lambda o, r: o.status == 'draft' and app.any(r, *ACCT_STORE),
                   fields=(('count', 'What is left at the customer (item code and quantity, one a line)', 'textarea', True),)),
               Act('post', 'Post and invoice', a_cu_post, lambda o, r: o.status == 'draft' and app.any(r, *ACCT_STORE), style='primary',
                   confirm='Deliver from the consignment warehouse (cost of sales) and invoice the customer?')],
      help='Stock sent to a customer on consignment (a transfer to its consignment warehouse) is still ours. When the customer reports what it used '
           '– or counts what is left – the usage is delivered from that warehouse and invoiced.'))
R(Reg('cusage_line', CustomerUsageLine, 'Item used', 'Items used', 'Stock', cols=('product', 'qty', 'price', 'tax_code', 'lot', 'note'),
      form=('usage', 'product', 'qty', 'price', 'tax_code', 'lot', 'note'), manage=ACCT_STORE, view=VIEW, child_of='usage', title='product', filters=(), search=('product__name',),
      defaults=cul_defaults, check=cul_check, edit_when=lambda o: o.usage.status == 'draft', files=False, deletable=True))
app.regs['cusage'].field_options = {**(getattr(app.regs['cusage'], 'field_options', None) or {}), 'warehouse': 'consignment-warehouses'}   # v1.106.9


# ------------------------------------------------------------------ the daily run and the features
app.features += [
    _F('containers', 'Pallets and containers (LPN / SSCC)', 'Warehouse', 'Pallets, cartons and containers with their own number: received into, '
       'moved, delivered and unpacked whole; scan the number to add what one holds.', regs=('container',),
       fields={'line': ('container', 'to_container', 'unpack')}, settings=('sscc_prefix',), in_use=_counts(Container)),
    _F('receipt_route', 'Receipt route and quality check', 'Warehouse', 'Two steps (receive, put away) or three (receive, quality check, put away) '
       'per warehouse; a quality check on receipt per item – held in the quality bin until passed.', regs=('qcheck',),
       fields={'warehouse': ('receipt_steps',), 'item': ('inspect_receipt', 'sample_percent', 'check_list')},
       in_use=_counts(ReceiptCheck, lambda: Warehouse.objects.exclude(receipt_steps='1').count(), lambda: ItemSetting.objects.filter(inspect_receipt=True).count())),
    _F('customer_consignment', 'Consignment at customers', 'Stock control', 'Our stock kept at a customer: sent by a transfer to its consignment '
       'warehouse, delivered and invoiced when the customer reports what it used.', regs=('cusage', 'cusage_line'),
       fields={'warehouse': ('kind', 'partner')}, in_use=_counts(CustomerUsage, lambda: Warehouse.objects.filter(kind='customer').count())),
    _F('stock_alerts', 'Expiry warnings and slow stock', 'Stock control', 'The storekeepers are told once of lots close to their expiry; slow-moving '
       'and dead stock by the days without an issue.', standard=True, settings=('expiry_warn_days', 'slow_days', 'dead_days')),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# ------------------------------------------------------------------ v1.105.4 one path with Sales and Purchase
def h_on_hand3(*, product_id, warehouse_id=None):
    """Sales' available to promise: goods waiting for the quality check or damaged are not available"""
    from ZeoMasters.models import Product
    from django.db.models import Sum as _Sum
    from .models import StockMove
    p = Product.objects.get(pk=product_id)
    wh = Warehouse.objects.filter(pk=warehouse_id).first() if warehouse_id else None   # v1.106.16 (QA 12) a warehouse outside the branch the report is run for: the item's own figure, not a server error
    qs = StockMove.objects.filter(product=p, bin__kind__in=('quarantine', 'damaged'))
    if wh is not None:
        qs = qs.filter(warehouse=wh)
    held = Decimal(qs.aggregate(s=_Sum('qty'))['s'] or 0)
    avail = S.available(p, wh) if wh else S.on_hand(p)
    return {'on_hand': float(S.on_hand(p, wh)), 'available': float(avail - max(held, Decimal(0))), 'held': float(held)}


app.hooks['on_hand'] = h_on_hand3
