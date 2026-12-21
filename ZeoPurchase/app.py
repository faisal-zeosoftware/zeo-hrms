"""ZEO Purchase on the app kit (v1.78.0): purchase requests (also from Inventory's reorder list), requests for quotation with the
comparison, purchase orders with approval by amount, receipts through Inventory (partial, backorders), supplier bills through Accounting
with the three-way match, supplier returns with debit notes, supplier price lists and supplier performance."""
from decimal import Decimal

from django.db.models import F, Q

from zeo.appkit.engine import Act, App, AppError, Reg, d, in_branches, line_map, store_staff, today
from zeo.appkit.engine import ids_link   # v1.106.16 (QA 12) cards open exactly what they count

from . import services as S
from .models import ROLES, Bill, Order, OrderLine, PurchaseEvent, PurchaseFile, PurchaseSequence, PurchaseSettings, Quote, Receipt, Request, Return, Rfq, SupplierPrice
from .packs import PACKS

PAGE = '/main-sidebar/zeo-purchase/'

app = App(
    label='ZeoPurchase', slug='zeo-purchase', title='Purchase', settings_model=PurchaseSettings, sequence_model=PurchaseSequence, event_model=PurchaseEvent,
    file_model=PurchaseFile, roles=ROLES, role_prefix='pur_', manager_role='pur_manager', packs=PACKS,
    pack_labels={k: v['label'] for k, v in PACKS.items()}, pack_descriptions={k: v['description'] for k, v in PACKS.items()},
    industry_from_company={'RET': 'trading', 'TRD': 'trading', 'MFG': 'trading', 'CON': 'projects'}, pack_models={},
    links=(('ZeoInventory', 'Inventory', 'Receipts and supplier returns move the stock; the reorder list becomes a purchase request.'),
           ('ZeoLedger', 'Accounting', 'Supplier bills and debit notes are made in Accounting from the order (three-way match).')),
    page=PAGE,
)
app.settings_fields = ('currency', 'bill_policy', 'qty_tolerance', 'price_tolerance', 'over_receipt', 'approve_amount', 'approve_amount_2', 'rfq_min_quotes', 'request_approval',
                       'default_warehouse', 'bills_in',   # v1.89.0 (#192)
                       'project_budget_check')   # v1.93.0 (#165)


def settings_check(s, request):
    """v1.89.0 (#192) where bills are entered changes only when no bill of this year was entered elsewhere"""
    from zeo.appkit.engine import AppError, today as _today
    old = PurchaseSettings.objects.filter(pk=s.pk).first()
    if old is None or old.bills_in == s.bills_in:
        return
    other = Bill.objects.filter(date__year=_today().year).exclude(made_in=s.bills_in)
    if other.exists():
        raise AppError(f'{other.count()} supplier bill(s) of this year were entered elsewhere – change this at the start of a year.', 'bills_in')
    if s.bills_in == 'connected':
        from ZeoAccounting.trade_billing import connected_ok
        if not connected_ok():
            raise AppError('Connect Odoo or Zoho Books first (Accounting integration › Settings).', 'bills_in')


app.settings_check = settings_check

MGR = ('pur_manager',)
BUY = ('pur_manager', 'pur_buyer')
REQ = ('pur_manager', 'pur_buyer', 'pur_requester')
AP = ('pur_manager', 'pur_ap')
VIEW = ('pur_buyer', 'pur_requester', 'pur_ap', 'pur_viewer')
ALL = ('pur_manager', 'pur_buyer', 'pur_requester', 'pur_ap', 'pur_viewer')
# v1.107.10 (1.107.9 manual test, finding 1): an Inventory storekeeper / manager may press Receive (v1.106.13) but could not open the
# order ("Not found") – the orders that are or were to be received are now visible to them, read-only apart from Receive
STORE_SEES = ('approved', 'sent', 'part_received', 'received', 'billed', 'closed')


def store_only(request):
    """v1.107.14 (QA 6/16 on 1.107.13) a user who sees purchase orders only as store staff (no purchase role, no rights on orders): they
    receive the goods, they do not get the prices, totals, bills or the printed order"""
    try:
        return bool(store_staff(request) and not app.is_admin(request) and not app.any(request, *ALL)
                    and not app.regs['order'].model_right(request, 'view'))
    except Exception:   # noqa: BLE001
        return False


def store_q(request, path):
    """v1.107.14 (QA 6/16 on 1.107.13) store staff see the orders of the warehouses of their warehouse rights only (Inventory ›
    Warehouses › users; managers, accountants and viewers of Inventory: all) – before, a storekeeper with no warehouse opened every
    order to receive with its prices"""
    from ZeoInventory.wh_scope import limited
    ids = limited(request)
    return Q() if ids is None else Q(**{f'{path}_id__in': list(ids)})


PRICE_FIELDS = ('net', 'vat', 'total', 'billed', 'approved_total', 'retention_pct', 'retention_held', 'retention_released', 'advance_paid')
LINE_PRICE_FIELDS = ('price', 'discount', 'tax_code', 'account_code', 'net', 'vat')
OPEN_PO = ('approved', 'sent', 'part_received', 'received')


def run(fn):
    try:
        return fn()
    except S.PurchaseError as e:
        raise AppError(e.message, e.field)


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols], 'rows': rows}


def money(x):
    return float(x or 0)


def finance(request):
    """the second approval level: the finance manager of Accounting (or the company administrator)"""
    from zeo.appkit.engine import REGISTRY
    led = REGISTRY.get('ZeoLedger')
    return bool(led and led.has(request, 'gl_manager')) or app.is_admin(request)


try:
    from ZeoInventory.models import Warehouse as _Wh
    app.option('warehouses', lambda: _Wh.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), _Wh)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoMasters.models import PaymentTerm as _PT, Product as _Product, UOM as _UOM
    app.option('units', lambda: _UOM.objects.filter(is_active=True), lambda x: f'{x.code} – {x.name}', ('code', 'name'), _UOM)   # v1.93.1: the line's unit picker was empty
    app.option('items', lambda: _Product.objects.filter(is_active=True, is_purchased=True), lambda x: f'{x.number} {x.name}' + (f' · {x.code}' if x.code and x.code != x.number else ''), ('number', 'name', 'code', 'barcode'), _Product)   # v1.107.2 (G14)
    app.option('payment-terms', lambda: _PT.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), _PT)
except Exception:   # noqa: BLE001
    pass
app.option('orders', lambda: Order.objects.exclude(status__in=('draft', 'cancelled')), lambda x: f'{x.number} {x.supplier}', ('number', 'supplier_ref', 'supplier__name'), Order)
app.option('open-orders', lambda: Order.objects.filter(status__in=OPEN_PO), lambda x: f'{x.number} {x.supplier}', ('number', 'supplier__name'), Order)
# v1.106.6 a supplier return: an order with goods received – billed and closed ones too (the picker took the open orders only)
app.option('returnable-orders', lambda: Order.objects.filter(status__in=('part_received', 'received', 'billed', 'closed')), lambda x: f'{x.number} {x.supplier}',
           ('number', 'supplier__name'))
app.option('quotes', lambda: Quote.objects.select_related('supplier', 'rfq'), lambda x: f'{x.rfq} – {x.supplier} ({x.total:,.2f})', ('supplier__name', 'reference'), Quote)
app.provide('purchase.orders', lambda: Order.objects.all(), lambda x: f'{x.number} {x.supplier}', ('number', 'supplier_ref'))


# ------------------------------------------------------------------ requests
def req_defaults(o, request):
    if not o.date:
        o.date = today()
    if not o.requested_by_id:
        o.requested_by = request.user
    if not o.warehouse_id and S.settings().default_warehouse_id:
        o.warehouse_id = S.settings().default_warehouse_id


def _rows(o, field, label):
    """v1.101.2 a table field holds rows (a list of {…}); another shape is a message – it was saved and the record could not open"""
    v = getattr(o, field)
    if v in (None, '', {}):
        setattr(o, field, [])
        return
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        raise AppError(f'Give the {label} as rows.', field)


def req_check(o, request, old):
    _rows(o, 'lines', 'lines')
    if old is not None and old.status not in ('draft', 'submitted'):
        raise AppError('An approved request is not changed.')
    for x in o.lines or []:
        if not x.get('product'):
            raise AppError('Choose the item on every line.', 'lines')
        try:
            q = Decimal(str(x.get('qty') or 0))
        except Exception:   # noqa: BLE001
            raise AppError('Enter the quantity of every line.', 'lines')
        if q <= 0:
            raise AppError('Enter the quantity of every line.', 'lines')


def req_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('request', 'PR', on=o)
    o.save()
    return o


def a_req_submit(o, request, f):
    if not o.lines:
        raise AppError('Add the items.', 'lines')
    if not S.settings().request_approval:   # v1.88.0 (#203): approval off (a new company) – a submitted request is approved at once
        o.status, o.approved_by = 'approved', request.user
        o.save(update_fields=['status', 'approved_by'])
        app.event('request', o.pk, 'Approved (no approval needed)', request.user)
        return {'message': 'Approved – order it or ask suppliers for quotes.'}
    o.status = 'submitted'
    o.save(update_fields=['status'])
    return {'message': 'Sent to the buyer for approval.'}


def a_req_approve(o, request, f):
    try:   # v1.99.0 the job budget (Notify: warned here; Block: refused)
        warn = S.call('ZeoJobCost', 'request_check', request_obj=o) if S._job_costing() else None
    except S.PurchaseError as e:
        raise AppError(e.message, e.field)
    o.status, o.approved_by = 'approved', request.user
    o.save(update_fields=['status', 'approved_by'])
    app.event('request', o.pk, 'Approved', request.user)
    return {'message': 'Approved – order it or ask suppliers for quotes.' + (' Over the job budget: ' + ' '.join(warn) if warn else '')}


def a_req_reject(o, request, f):
    o.status = 'rejected'
    o.note = (o.note + '\n' if o.note else '') + f'Rejected: {f.s("note")}'
    o.save(update_fields=['status', 'note'])
    return {'message': 'Rejected.'}


def a_req_order(o, request, f):
    sup = None
    if f.has('supplier') and f.s('supplier'):   # v1.106.13 (H2) the supplier of the items without a supplier price or a preferred supplier
        from ZeoMasters.models import Partner
        sup = Partner.objects.filter(pk=f.i('supplier')).first()
        if sup is None:
            raise AppError('Choose the supplier.', 'supplier')
    made = run(lambda: S.order_from_request(o, request.user, supplier=sup))
    return {'message': 'Purchase order(s) made: ' + ', '.join(f'{x.supplier} ({x.total:,.2f})' for x in made) + ' – submit them for approval.',
            'open': f'r/order/{made[0].pk}' if len(made) == 1 else None}


def a_req_rfq(o, request, f):
    rfq = run(lambda: S.request_to_rfq(o, user=request.user))
    return {'message': f'Request for quotation {rfq.number} to {rfq.suppliers.count()} supplier(s).', 'open': f'r/rfq/{rfq.pk}'}


def a_reorder(o, request, f):
    req = run(lambda: S.from_reorder(request.user))
    return {'message': f'Purchase request {req.number} with {len(req.lines)} item(s) from the reorder list of Inventory.', 'open': f'r/request/{req.pk}'}


# ------------------------------------------------------------------ RFQs and quotes
def rfq_defaults(o, request):
    if not o.date:
        o.date = today()


def rfq_check(o, request, old):
    _rows(o, 'lines', 'lines')
    for x in o.lines:
        try:
            int(x.get('product')); Decimal(str(x.get('qty') or 0))
        except (TypeError, ValueError, ArithmeticError):
            raise AppError('Choose the item and the quantity on every line.', 'lines')
    if old is not None and old.status in ('awarded', 'cancelled'):
        raise AppError('This RFQ is closed.')


def rfq_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('rfq', 'RFQ', on=o)
    o.save()
    return o


def rfq_extra(o, request):
    rows, tot = S.compare(o)
    out = {'tables': []}
    if o.quotes.exists():
        names = [str(q.supplier) for q in o.quotes.select_related('supplier')]
        out['tables'].append(tbl('Comparison', [('item', 'Item', 'text'), ('qty', 'Quantity', 'number')] + [(n, n, 'number') for n in names] + [('best', 'Best price', 'text')], rows))
        out['tables'].append(tbl('Quotes', [('supplier', 'Supplier', 'text'), ('total', 'Total', 'number'), ('lead_days', 'Delivery (days)', 'number'), ('valid_until', 'Valid until', 'text')],
                                 [dict(t, valid_until=d(t['valid_until'])) for t in tot]))
    return out


def a_rfq_send(o, request, f):
    if not o.lines:
        raise AppError('Add the items.', 'lines')
    if not o.suppliers.exists():
        raise AppError('Choose the suppliers.', 'suppliers')
    o.status = 'sent'
    o.save(update_fields=['status'])
    app.event('rfq', o.pk, 'Sent to ' + ', '.join(str(s) for s in o.suppliers.all()), request.user)
    return {'message': f'Marked as sent to {o.suppliers.count()} supplier(s) – print it or e-mail it from the record, then enter their quotes.'}


def a_rfq_award(o, request, f):
    q = o.quotes.filter(pk=f.i('quote')).first() if f.i('quote') else o.quotes.order_by('total').first()
    if q is None:
        raise AppError('Enter the supplier quotes first.')
    po = run(lambda: S.award(o, q, request.user))
    return {'message': f'Awarded to {q.supplier}: purchase order draft of {po.total:,.2f}.', 'open': f'r/order/{po.pk}'}


def quote_defaults(o, request):
    if o.rfq_id and not o.prices:
        o.prices = [{'product': x['product'], 'price': ''} for x in o.rfq.lines or []]


def quote_check(o, request, old):
    if o.rfq.status in ('awarded', 'cancelled'):
        raise AppError('This RFQ is closed.')
    if o.supplier_id and o.rfq.quotes.filter(supplier_id=o.supplier_id).exclude(pk=o.pk).exists():
        raise AppError('This supplier has a quote on the RFQ already.', 'supplier')


def quote_saver(o, request, creating, old):
    o.save()
    S.quote_total(o)
    if o.rfq.status == 'sent':
        o.rfq.status = 'compared'
        o.rfq.save(update_fields=['status'])
    return o


# ------------------------------------------------------------------ orders
def order_defaults(o, request):
    st = S.settings()
    if not o.date:
        o.date = today()
    if not o.warehouse_id and st.default_warehouse_id:
        o.warehouse_id = st.default_warehouse_id
    if o.supplier_id:
        p = o.supplier
        if not o.payment_term_id:   # v1.89.0 (#198) the supplier term (else the customer term)
            from ZeoMasters import terms as _T
            o.payment_term_id = getattr(_T.term_for(p, sale=False), 'pk', None)
        if not o.currency and p.currency and p.currency.upper() != st.currency.upper():
            o.currency = p.currency.upper()
        if not o.currency and S.ledger_on():   # v1.83.2.4 the partner's currency kept in Accounting
            rule = S.call('ZeoLedger', 'partner_currency', partner_id=o.supplier_id)
            if rule and rule['currency'] != st.currency.upper():
                o.currency = rule['currency']
    o.buyer = o.buyer or request.user
    o.created_by = o.created_by or request.user


def order_check(o, request, old):
    if old is not None and old.status not in ('draft',):
        raise AppError('A submitted order is not changed – send it back to draft (Reject) or cancel what is left.')
    if o.supplier_id and getattr(o.supplier, 'status', 'active') == 'blocked':
        raise AppError(f'{o.supplier} is blocked: {o.supplier.blocked_reason or "see the partner"}.', 'supplier')
    if o.ship_to_kind == 'site' and not (o.ship_to_site or '').strip():   # v1.89.0 (#196) drop-ship
        raise AppError('Enter the site address the supplier delivers to.', 'ship_to_site')
    if o.pay_to_id and o.pay_to_id == o.supplier_id:
        o.pay_to = None
    if o.supplier_id and S.ledger_on():   # v1.83.2.4 the currencies the partner deals in (Accounting › Customers' and suppliers' currencies)
        pb = S.call('ZeoLedger', 'currency_check', partner_id=o.supplier_id, currency=o.currency or '')
        if pb:
            raise AppError(pb, 'currency')


def order_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('order', 'PO', on=o)
    o.save()
    S.totals(o)
    return o


def order_extra(o, request):
    out = {'totals': {'subtotal': money(o.net), 'tax': money(o.vat), 'total': money(o.total), 'currency': o.currency or S.settings().currency,
                      'net': money(o.net), 'vat': money(o.vat), 'billed': money(o.billed)}}
    warn = []
    if o.status == 'draft':
        need = S.levels_needed(o)
        if need:
            warn.append('Needs approval: ' + ', '.join(S.level_label(x) for x in need) + '.')
    if o.approval_note and o.status == 'approval':
        warn.insert(0, o.approval_note)
    late = o.expected_date and o.expected_date < today() and o.status in ('approved', 'sent', 'part_received')
    if late:
        warn.append(f'Late: expected on {d(o.expected_date)}.')
    out['warnings'] = warn
    so = store_only(request)   # v1.107.14 store staff: no prices, values or bills
    rows = [{'item': ln.description, 'ordered': float(ln.qty), 'received': float(ln.received), 'billed': float(ln.billed_qty), 'returned': float(ln.returned),
             'to_receive': float(max(Decimal(0), ln.qty - ln.received)), 'price': float(ln.price)} for ln in o.lines.all()]
    if so:
        for x in rows:
            x.pop('price', None)
    out['tables'] = [tbl('Receive and bill', [('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('received', 'Received', 'number'), ('billed', 'Billed', 'number'),
                                              ('returned', 'Returned', 'number'), ('to_receive', 'To receive', 'number')]
                          + ([] if so else [('price', 'Order price', 'number')]), rows)]
    rc = [{'date': d(x.date), 'number': x.stock_number or '(services)', 'note': x.delivery_note, 'value': money(x.value), 'on_time': 'Yes' if x.on_time else 'Late',
           '_to_number': f'/main-sidebar/zeo-inventory/r/doc/{x.stock_doc_id}' if x.stock_doc_id else ''} for x in o.receipts.all()]   # v1.107.10 open it
    bl = [{'date': d(x.date), 'number': x.doc_number, 'ref': x.supplier_ref, 'kind': x.get_kind_display(), 'total': money(x.total),
           '_to_number': f'/main-sidebar/zeo-ledger/r/doc/{x.doc_id}' if x.doc_id and x.made_in == 'ledger' else ''} for x in o.bills.all()]
    if so:
        bl = []
        for x in rc:
            x.pop('value', None)
    if rc:
        out['tables'].append(tbl('Receipts', [('date', 'Date', 'text'), ('number', 'Receipt', 'text'), ('note', 'Delivery note', 'text')]
                                 + ([] if so else [('value', 'Value', 'number')]) + [('on_time', 'On time', 'text')], rc))
    if bl:
        out['tables'].append(tbl('Bills', [('date', 'Date', 'text'), ('number', 'Bill', 'text'), ('ref', 'Supplier invoice', 'text'), ('kind', 'Kind', 'text'), ('total', 'Total', 'number')], bl))
    last = None if so else o.bills.filter(kind='bill').first()
    if last and last.match:
        out['tables'].append(tbl('Three-way match (last bill)', [('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('received', 'Received', 'number'),
                                                                 ('bill_qty', 'Billed', 'number'), ('order_price', 'Order price', 'number'), ('bill_price', 'Bill price', 'number'),
                                                                 ('ok', 'Match', 'text')],
                                 [dict(m, ok='Yes' if m.get('qty_ok') and m.get('price_ok') else 'No') for m in last.match]))
    if so:
        out.pop('totals', None)   # v1.107.14 store staff: no totals
    return out


def a_submit(o, request, f):
    run(lambda: S.submit(o, request.user))
    app.event('order', o.pk, f'Submitted: {o.get_status_display()}', request.user)
    if o.status == 'approval':
        return {'message': f'{o.number}: {o.approval_note} – sent for approval.'}
    st = app.settings()
    # v1.106.9 (bulk test gap 36): approvals start off (#203) – say so, instead of "below the approval amount" for any amount
    if not st.approval_matrix and st.approve_amount is None:
        return {'message': f'{o.number} approved – no approval amount is set, so every order is approved at once. Set one on Purchase › Settings.'}
    return {'message': f'{o.number} approved (below the approval amount).'}


def a_approve(o, request, f):
    roles = set()
    if app.any(request, *MGR):
        roles.add('pur_manager')
    if finance(request):
        roles.add('finance')
    run(lambda: S.approve(o, request.user, roles))
    app.event('order', o.pk, f'Approved ({o.approvals[-1]["level"]}) {f.s("note")}', request.user)
    return {'message': 'Approved.' if o.status == 'approved' else f'Approved – {o.approval_note.lower()}.'}


def a_reject(o, request, f):
    o.status, o.approvals, o.approval_note = 'draft', [], f'Sent back: {f.s("note")}'[:255]
    o.save(update_fields=['status', 'approvals', 'approval_note'])
    app.event('order', o.pk, f'Sent back to draft: {f.s("note")}', request.user)
    return {'message': 'Back to draft.'}


def a_send(o, request, f):
    o.status = 'sent'
    o.save(update_fields=['status'])
    app.event('order', o.pk, 'Sent to the supplier', request.user)
    return {'message': f'{o.number} marked as sent – print it or e-mail it from the record.'}


# v1.106.6 the line tables of the actions: the order's lines with what is left – the user types the quantity now (and lot / serial numbers)
# instead of a {line id: qty} text that the screen could not take
def _num(x):
    return float(Decimal(str(x or 0)))


def receive_rows(o):
    out = []
    for ln in o.lines.all():
        left = max(Decimal(0), Decimal(ln.qty) - ln.received - S.pending(ln))
        out.append({'line': ln.pk, 'item': ln.description, 'ordered': _num(ln.qty), 'received': _num(ln.received), 'left': _num(left), 'qty': _num(left),
                    'lot': '', 'serials': ''})
    return out


def bill_rows(o):
    pol = S.policy(o)
    out = []
    for ln in o.lines.all():
        can = (Decimal(ln.qty) if (pol == 'ordered' or ln.is_service) else ln.received) - ln.billed_qty - (ln.returned if pol != 'ordered' else 0)
        out.append({'line': ln.pk, 'item': ln.description, 'billable': _num(max(Decimal(0), can)), 'qty': _num(max(Decimal(0), can)), 'price': _num(ln.price)})
    return out


def release_rows(o):
    return [{'line': ln.pk, 'item': ln.description, 'ordered': _num(ln.qty), 'qty': 0} for ln in o.lines.all()]


RECEIVE_COLS = [('item', 'Item', 'ro'), ('ordered', 'Ordered', 'ro'), ('received', 'Received', 'ro'), ('left', 'Left', 'ro'), ('qty', 'Quantity now', 'number'),
                ('lot', 'Lot (empty: numbered by Inventory)', 'text'), ('serials', 'Serial numbers (comma separated)', 'text')]
BILL_COLS = [('item', 'Item', 'ro'), ('billable', 'Not billed', 'ro'), ('qty', 'Quantity billed', 'number'), ('price', 'Price billed', 'number')]


def _picked(m, k):
    if m is not None and not m:
        raise AppError('Enter the quantity now on at least one line.', k)
    return m


def receive_input(f):
    """v1.106.6 the quantities, lots and serial numbers of Receive – from the line table or from the separate maps (the API)"""
    qtys = _picked(line_map(f, 'qtys'), 'qtys')
    # v1.106.7 the lot and serial columns come only from the line table (a list of rows); a {line id: quantity} map of the API holds the
    # quantities alone – read as serial numbers, "70" became one serial number and the receipt was refused
    table = isinstance(f.j('qtys') if f.has('qtys') else None, list)
    lots = line_map(f, 'lots') if f.has('lots') else (line_map(f, 'qtys', 'lot') if table else None)
    serials = line_map(f, 'serials', listed=True) if f.has('serials') else (line_map(f, 'qtys', 'serials', listed=True) if table else None)
    return qtys, lots, serials


def a_receive(o, request, f):
    qtys, lots, serials = receive_input(f)
    rc = run(lambda: S.receive(o, qtys or None, f.dt('date'), request.user, f.s('delivery_note'), serials=serials, lots=lots))   # v1.105.3
    return {'message': f'Received{" – " + rc.stock_number if rc.stock_number else ""}; order {o.get_status_display().lower()}.'}


def a_bill(o, request, f):
    force = f.b('force') and app.any(request, *MGR)
    if f.b('force') and not force:
        raise AppError('Only the purchase manager accepts a bill that does not match.')
    lines = f.j('lines') if f.has('lines') else None
    if isinstance(lines, list):   # v1.106.6 the line table: the lines with a quantity
        lines = [{'line': x['line'], 'qty': str(x.get('qty')), 'price': str(x.get('price') or '')} for x in lines
                 if isinstance(x, dict) and x.get('line') and Decimal(str(x.get('qty') or 0)) > 0]
        if not lines and f.j('lines'):
            raise AppError('Enter the quantity billed on at least one line.', 'lines')
    b = run(lambda: S.bill(o, f.s('supplier_ref'), lines or None, f.dt('date'), request.user, force))
    return {'message': f'Bill {b.doc_number} of {b.total:,.2f} made in Accounting (supplier invoice {b.supplier_ref}).'}


def return_rows(o):
    """v1.107.10 (manual QA on 1.107.9) the lines that can go back, by item name – the quantity starts at 0"""
    return [{'line': ln.pk, 'item': ln.description, 'received': _num(ln.received), 'returned': _num(ln.returned), 'qty': 0}
            for ln in o.lines.all() if ln.received > ln.returned]


RETURN_COLS = [('item', 'Item', 'ro'), ('received', 'Received', 'ro'), ('returned', 'Returned', 'ro'), ('qty', 'Quantity to return', 'number')]


def a_return(o, request, f):
    # v1.107.10 (manual QA on 1.107.9): the return was drafted with everything received and its lines showed order-line ids without
    # the item – the user had to know that "2" is the steel pipe, and Done right away sent back all the goods. The quantities to return
    # are now entered by item here; the API without lines keeps the old draft (everything received).
    lines = f.j('lines') if f.has('lines') else None
    names = {ln.pk: ln for ln in o.lines.all()}
    if isinstance(lines, list):
        rows = []
        for x in lines:
            if not isinstance(x, dict):
                continue
            try:
                q, ln = Decimal(str(x.get('qty') or 0)), names.get(int(x.get('line')))
            except (TypeError, ValueError, ArithmeticError):
                raise AppError('Enter the quantities to return as numbers.', 'lines')
            if ln is None or q <= 0:
                continue
            if q > ln.received - ln.returned:
                raise AppError(f'{ln.description}: {_num(q)} is more than received and not yet returned ({_num(ln.received - ln.returned)}).', 'lines')
            rows.append({'line': ln.pk, 'item': ln.description, 'qty': str(q)})
        if not rows:
            raise AppError('Enter the quantity to return on at least one line.', 'lines')
        msg = 'Return drafted – check it and press Done.'
    else:
        rows = [{'line': ln.pk, 'item': ln.description, 'qty': str(ln.received - ln.returned)} for ln in names.values() if ln.received > ln.returned]
        msg = 'Return drafted with everything received – change the quantities and press Done.'
    rt = Return.objects.create(order=o, date=today(), reason=f.s('note'), lines=rows)
    return {'message': msg, 'open': f'r/return/{rt.pk}'}


def a_copy(o, request, f):
    n = Order.objects.create(supplier=o.supplier, pay_to=o.pay_to, ship_to_kind=o.ship_to_kind, ship_to_site=o.ship_to_site,   # v1.89.0 (#196)
                             date=today(), branch=o.branch, warehouse=o.warehouse, payment_term=o.payment_term, currency=o.currency,
                             bill_policy=o.bill_policy, notes=o.notes, terms=o.terms, buyer=request.user, created_by=request.user, number=app.next_number('order', 'PO'))
    for ln in o.lines.all():
        OrderLine.objects.create(order=n, product=ln.product, description=ln.description, qty=ln.qty, price=ln.price, discount=ln.discount, tax_code=ln.tax_code,
                                 net=ln.net, vat=ln.vat, is_service=ln.is_service, account_code=ln.account_code)
    S.totals(n)
    return {'message': f'Copied as {n.number}.', 'open': f'r/order/{n.pk}'}


def a_cancel(o, request, f):
    if o.receipts.exists() or o.bills.exists():
        o.status, msg = 'closed', 'Closed: what is left is not received or billed.'
    else:
        o.status, msg = 'cancelled', 'Cancelled.'
    o.save(update_fields=['status'])
    app.event('order', o.pk, f'{msg} {f.s("note")}', request.user)
    return {'message': msg}


def line_defaults(o, request):
    if o.order_id:
        S.price_line(o)


def line_check(o, request, old):
    if o.order.status != 'draft':
        raise AppError('A submitted order is not changed.')
    if not o.product_id and not o.description:
        raise AppError('Choose the item or describe the line.', 'product')
    if o.qty is None or Decimal(o.qty) <= 0:
        raise AppError('Enter the quantity.', 'qty')
    if old is not None and (old.qty != o.qty or old.product_id != o.product_id) and old.price == o.price:
        o.price = 0
    if o.tax_code and not S.tax_known(o.tax_code):
        raise AppError(f'VAT code "{o.tax_code}" does not exist – choose one of Accounting › Tax codes.', 'tax_code')
    S.price_line(o)


def line_saver(o, request, creating, old):
    o.save()
    S.totals(o.order)
    return o


def ret_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('A done return is not changed.')
    if not o.date:
        o.date = today()
    if o.order_id:   # v1.106.6 the lines of the order: everything received and not returned when none are given; each line named by its item
        names = {ln.pk: ln for ln in o.order.lines.all()}
        rows = [x for x in (o.lines or []) if isinstance(x, dict) and (x.get('line') not in (None, '') or x.get('qty') not in (None, ''))]
        if not rows:
            rows = [{'line': ln.pk, 'qty': str(ln.received - ln.returned)} for ln in names.values() if ln.received > ln.returned]
        for x in rows:
            try:
                ln = names.get(int(x.get('line')))
            except (TypeError, ValueError):
                ln = None
            if ln is None:
                raise AppError(f'Line {x.get("line")} is not a line of order {o.order.number or "(not confirmed yet)"}.', 'lines')   # v1.106.10 fix: a draft order read "order ." 
            x['item'] = ln.description
        o.lines = rows


def a_ret_done(o, request, f):
    run(lambda: S.do_return(o, request.user))
    return {'message': f'Return {o.number} done' + (f'; stock out by {o.stock_number}' if o.stock_number else '') + (f'; debit note {o.debit_number}' if o.debit_number else '') + '.'}


R = app.reg
try:   # v1.93.0 (#165) the project of an order / document
    from ProjectManagement.models import Project as _Pj
    app.option('projects', lambda: _Pj.objects.filter(is_active=True).exclude(status__in=('completed', 'cancelled', 'closed')), lambda x: x.title, ('title',), _Pj)
except Exception:   # noqa: BLE001
    pass
R(Reg('request', Request, 'Purchase request', 'Purchase requests', 'Purchase', cols=('number', 'date', 'needed_by', 'requested_by', 'department', 'source', 'status'),
      form=('date', 'needed_by', 'department', 'warehouse', 'branch', 'lines', 'note'), manage=MGR, view=VIEW, create=REQ, own=(('requested_by', 'user'),), own_edit=True,
      search=('number', 'department'), filters=('status', 'source', 'warehouse'), title='number', subtitle='department', defaults=req_defaults, check=req_check, saver=req_saver,
      edit_when=lambda o: o.status in ('draft', 'submitted'), deletable=True, info=('approved_by',),
      tables={'lines': [('product', 'Item', 'opt', 'items'), ('qty', 'Quantity', 'decimal'), ('note', 'Note', 'text')]},
      actions=[Act('submit', 'Submit', a_req_submit, lambda o, r: o.status == 'draft' and app.any(r, *REQ), style='primary'),
               Act('approve', 'Approve', a_req_approve, lambda o, r: o.status in ('draft', 'submitted') and app.any(r, *BUY), style='primary'),
               Act('reject', 'Reject', a_req_reject, lambda o, r: o.status == 'submitted' and app.any(r, *BUY), style='danger', fields=(('note', 'Why', 'text', True),)),
               Act('order', 'Make purchase orders', a_req_order, lambda o, r: o.status == 'approved' and app.any(r, *BUY), style='primary',
                   confirm='One purchase order per supplier: the cheapest supplier price of each item, or the preferred supplier of the item.',
                   fields=(('supplier', 'Supplier of the items without a supplier price or preferred supplier', 'opt:doc-parties', False),)),
               Act('rfq', 'Ask suppliers for quotes', a_req_rfq, lambda o, r: o.status == 'approved' and app.any(r, *BUY)),
               Act('reorder', 'New request from the reorder list', a_reorder, lambda o, r: app.any(r, *BUY) and S.inventory_on())],
      help='What a department needs: approved by the buyer, then ordered from the best supplier or sent for quotes. The reorder list of Inventory makes one too.'))
R(Reg('rfq', Rfq, 'Request for quotation', 'Requests for quotation', 'Purchase', cols=('number', 'date', 'reply_by', 'request', 'awarded_to', 'status'),
      form=('date', 'reply_by', 'suppliers', 'lines', 'note'), manage=MGR, view=VIEW, create=BUY, search=('number',), filters=('status',), title='number',
      defaults=rfq_defaults, check=rfq_check, saver=rfq_saver, extra=rfq_extra, edit_when=lambda o: o.status in ('draft', 'sent', 'compared'), deletable=True, pdf='Request for quotation',
      tables={'lines': [('product', 'Item', 'opt', 'items'), ('qty', 'Quantity', 'decimal')]}, children=(('Supplier quotes', 'quote', 'rfq'),),
      actions=[Act('send', 'Mark as sent', a_rfq_send, lambda o, r: o.status == 'draft' and app.any(r, *BUY)),
               Act('award', 'Award', a_rfq_award, lambda o, r: o.status in ('sent', 'compared') and app.any(r, *BUY), style='primary',
                   fields=(('quote', 'Quote (empty: the lowest total)', 'opt:quotes', False),))],
      help='The same items to several suppliers; enter their prices and compare line by line; award to make the purchase order.'))
R(Reg('quote', Quote, 'Supplier quote', 'Supplier quotes', 'Purchase', cols=('rfq', 'supplier', 'reference', 'total', 'lead_days', 'valid_until'),
      form=('rfq', 'supplier', 'reference', 'prices', 'currency', 'lead_days', 'valid_until', 'note'), manage=MGR, view=VIEW, create=BUY, child_of='rfq',
      search=('supplier__name', 'reference'), filters=(), title='supplier', subtitle='rfq', defaults=quote_defaults, check=quote_check, saver=quote_saver, deletable=True,
      edit_when=lambda o: o.rfq.status not in ('awarded', 'cancelled'), info=('total',),
      tables={'prices': [('product', 'Item', 'opt', 'items'), ('price', 'Unit price', 'decimal')]}))
R(Reg('order', Order, 'Purchase order', 'Purchase orders', 'Purchase',
      cols=('number', 'date', 'supplier', 'supplier_ref', 'expected_date', 'total', 'billed', 'status'),
      form=('supplier', 'pay_to', 'date', 'expected_date', 'supplier_ref', 'ship_to_kind', 'warehouse', 'ship_to_site', 'payment_term', 'currency', 'bill_policy', 'branch',
            'project', 'notes', 'terms'),   # v1.89.0 (#196) Ordered from / Bill from – Pay to / Ship to; Bill to = the branch
      manage=MGR, view=VIEW, create=BUY, own=(('buyer', 'user'), ('created_by', 'user')), own_edit=True,
      public=lambda r: (Q(status__in=STORE_SEES) & store_q(r, 'warehouse')) if store_staff(r) else Q(pk__in=[]),   # v1.107.10 the storekeeper opens the orders to receive (v1.107.14 of their warehouses)
      restricted=PRICE_FIELDS, can_restricted=lambda r, o=None: not store_only(r),   # v1.107.14 no prices for store staff
      search=('number', 'supplier_ref', 'supplier__name'), filters=('status', 'supplier', 'warehouse', 'branch'),
      title='number', subtitle='supplier', defaults=order_defaults, check=order_check, saver=order_saver, extra=order_extra, deletable=True, pdf='Purchase order',
      edit_when=lambda o: o.status == 'draft', info=('billed', 'approval_note', 'rfq', 'request'),
      children=(('Lines', 'line', 'order'), ('Supplier returns', 'return', 'order')),
      actions=[Act('submit', 'Submit', a_submit, lambda o, r: o.status == 'draft' and app.any(r, *BUY), style='primary',
                   confirm='Orders above the approval amount go to the purchase manager (and the finance manager above the second amount).'),
               Act('approve', 'Approve', a_approve, lambda o, r: o.status == 'approval' and (app.any(r, *MGR) or finance(r)), style='primary', fields=(('note', 'Note', 'text', False),)),
               Act('reject', 'Send back', a_reject, lambda o, r: o.status in ('approval', 'approved') and not o.receipts.exists() and app.any(r, *MGR), style='danger',
                   fields=(('note', 'Why', 'text', True),)),
               Act('send', 'Mark as sent', a_send, lambda o, r: o.status == 'approved' and app.any(r, *BUY)),
               Act('receive', 'Receive', a_receive, lambda o, r: o.status in ('approved', 'sent', 'part_received') and (app.any(r, *AP) or store_staff(r)), style='primary',
                   fields=(('date', 'Receipt date (empty: today)', 'date', False), ('delivery_note', "Supplier's delivery note", 'text', False),
                           ('qtys', 'Lines to receive', 'json', False)), tables={'qtys': (RECEIVE_COLS, receive_rows)}),
               Act('bill', 'Enter the bill', a_bill, lambda o, r: o.status in OPEN_PO and app.any(r, *AP),
                   fields=(('supplier_ref', "Supplier's invoice number", 'text', True), ('date', 'Bill date (empty: today)', 'date', False),
                           ('lines', 'Lines to bill', 'json', False),
                           ('force', 'Accept although it does not match (purchase manager)', 'bool', False)), tables={'lines': (BILL_COLS, bill_rows)}),
               Act('return', 'Return to the supplier', a_return, lambda o, r: o.status in ('part_received', 'received', 'billed', 'closed') and app.any(r, *AP),
                   fields=(('note', 'Reason', 'text', False), ('lines', 'Lines to return', 'json', False)),
                   tables={'lines': (RETURN_COLS, return_rows)}, shown=lambda r: S._feature('returns')),   # v1.106.6 not while Supplier returns is off
               Act('copy', 'Copy', a_copy, lambda o, r: app.any(r, *BUY)),
               Act('cancel', 'Cancel / close', a_cancel, lambda o, r: o.status in ('draft', 'approval', 'approved', 'sent', 'part_received', 'received') and app.any(r, *MGR),
                   style='danger', fields=(('note', 'Why', 'text', False),))],
      help='Approved by amount; received in full or in part (Inventory); the supplier bill is checked against what was ordered and received before it goes to Accounting.'))
R(Reg('line', OrderLine, 'Line', 'Lines', 'Purchase', cols=('product', 'description', 'qty', 'uom', 'price', 'discount', 'tax_code', 'net', 'vat', 'received', 'billed_qty', 'returned'),
      form=('order', 'row_type', 'product', 'description', 'qty', 'uom', 'price', 'discount', 'tax_code', 'account_code', 'optional', 'project', 'cost_category_id', 'work_package_id'), manage=MGR, view=VIEW, create=BUY, child_of='order',
      public=lambda r: (Q(order__status__in=STORE_SEES) & store_q(r, 'order__warehouse')) if store_staff(r) else Q(pk__in=[]),   # v1.107.10 the lines of an order to receive
      restricted=LINE_PRICE_FIELDS, can_restricted=lambda r, o=None: not store_only(r),   # v1.107.14 no prices for store staff
      links={'cost_category_id': 'jobcosting.categories', 'work_package_id': 'jobcosting.packages'},   # v1.94.0 Job Costing
      search=('description', 'product__name'), filters=(), title='description', defaults=line_defaults, check=line_check, saver=line_saver,
      edit_when=lambda o: o.order.status == 'draft', files=False, deletable=True, info=('net', 'vat', 'received', 'billed_qty', 'returned', 'is_service')))
R(Reg('return', Return, 'Supplier return', 'Supplier returns', 'Purchase', cols=('number', 'date', 'order', 'reason', 'total', 'stock_number', 'debit_number', 'status'),
      form=('order', 'date', 'reason', 'lines', 'debit_note'), manage=MGR, view=VIEW, create=AP, search=('number', 'order__number', 'reason'), filters=('status',),
      title='number', subtitle='order', check=ret_check, edit_when=lambda o: o.status == 'draft', info=('stock_number', 'debit_number', 'total'),
      tables={'lines': [('item', 'Item', 'ro'), ('line', 'Order line', 'int'), ('qty', 'Quantity', 'decimal')]},
      actions=[Act('done', 'Done', a_ret_done, lambda o, r: o.status == 'draft' and app.any(r, *AP), style='primary',
                   confirm='The stock goes out (Inventory) and a debit note is made against the bill (Accounting).')],
      help='Goods sent back to the supplier: out of stock and a debit note.'))
app.regs['return'].field_options = {'order': 'returnable-orders'}   # v1.106.6
app.regs['order'].pdf_restricted = True   # v1.107.14 store staff do not print the order with its prices
R(Reg('receipt', Receipt, 'Receipt', 'Receipts', 'Purchase', cols=('order', 'date', 'stock_number', 'delivery_note', 'value', 'on_time'), form=(), manage=MGR, view=ALL,
      public=lambda r: store_q(r, 'order__warehouse') if store_staff(r) else Q(pk__in=[]),   # v1.107.10 the storekeeper sees the receipts made (v1.107.14 of their warehouses)
      restricted=('value',), can_restricted=lambda r, o=None: not store_only(r),   # v1.107.14 no values for store staff
      create='none', search=('order__number', 'stock_number', 'delivery_note'), filters=('on_time',), title='stock_number', files=False))
def bill_paid(o, request, f):   # v1.92.0
    run(lambda: S.record_bill_paid(o, f.s('amount') or None, f.dt('date'), request.user))
    o.refresh_from_db()
    return {'message': f'{o.doc_number or o.supplier_ref}: {o.paid:,.2f} paid' + (' – fully paid.' if o.paid_on else f' – {o.total - o.paid:,.2f} still due.')}


R(Reg('bill', Bill, 'Supplier bill', 'Supplier bills', 'Purchase', cols=('order', 'kind', 'date', 'supplier_ref', 'doc_number', 'net', 'vat', 'total', 'paid', 'paid_on', 'made_in', 'journal'),
      form=(), manage=MGR, view=ALL, create='none',
      search=('order__number', 'doc_number', 'supplier_ref'), filters=('kind', 'made_in'), title='doc_number', files=False,
      actions=[Act('paid', 'Record payment', bill_paid, lambda o, r: o.made_in == 'export' and o.kind == 'bill' and not o.paid_on and app.any(r, *AP),
                   fields=(('amount', 'Amount (empty: all that is due)', 'decimal', False), ('date', 'Paid on (empty: today)', 'date', False)))]))
R(Reg('supplier_price', SupplierPrice, 'Supplier price', 'Supplier prices', 'Setup',
      cols=('supplier', 'product', 'supplier_code', 'min_qty', 'price', 'currency', 'lead_days', 'date_from', 'date_to', 'is_active'),
      form=('supplier', 'product', 'supplier_code', 'min_qty', 'price', 'currency', 'lead_days', 'date_from', 'date_to', 'is_active'), manage=MGR, view=ALL,
      search=('supplier__name', 'product__name', 'supplier_code'), filters=('supplier', 'is_active'), title='product', subtitle='supplier', deletable=True, files=False,
      help="Each supplier's price for an item, from a quantity, with the lead time – the lowest valid price is proposed on the order. Awarded quotes update it."))
try:   # the shared payment terms of Masters (also on Sales, CRM and Accounting)
    from ZeoMasters.models import PaymentTerm as _PT2, PaymentTermLine as _PTL
    R(Reg('payment_term', _PT2, 'Payment term', 'Payment terms', 'Setup', cols=('code', 'name', 'kind', 'days', 'instalments', 'is_default', 'is_active'),
          form=('code', 'name', 'kind', 'days', 'instalments', 'use', 'discount_pct', 'discount_days', 'text', 'text_ar', 'is_default', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active', 'use'), title='name',
          deletable=True, files=False, children=(('Instalments', 'term_line', 'term'),),
          help='Due dates of the supplier bills: net days, end of month + days, advance, post-dated cheques or split instalments; an early-payment discount (shared with Sales, CRM and Accounting).'))
    R(Reg('term_line', _PTL, 'Instalment', 'Instalments', 'Setup', cols=('sequence', 'percent', 'basis', 'days', 'label'), form=('term', 'sequence', 'percent', 'basis', 'days', 'label'),
          manage=MGR, view=ALL, search=('label',), filters=(), title='label', child_of='payment_term', deletable=True, files=False,
          help='A split term: e.g. 30 % advance, 40 % on delivery, 30 % 60 days after the invoice. Empty = the kind, days and number of payments of the term.'))   # v1.89.0 (#198)

except Exception:   # noqa: BLE001
    pass


# ------------------------------------------------------------------ dashboard, my work
def dashboard(request):
    t = today()
    if store_only(request):
        # v1.107.14 (QA 6/16 on 1.107.13) store staff (since 1.107.10 in Purchase to receive): the orders of their warehouses to receive –
        # not the purchases of the month, the suppliers' spend or order totals
        qs = in_branches(Order.objects.filter(store_q(request, 'warehouse')), request)
        to_receive = qs.filter(status__in=('approved', 'sent', 'part_received'))
        late = to_receive.filter(expected_date__lt=t)
        return {'cards': [{'label': 'Orders to receive', 'value': to_receive.count(), 'link': 'r/order?status=approved'},
                          {'label': 'Late deliveries', 'value': late.count(), 'tone': 'bad' if late.exists() else 'ok'}],
                'lists': [{'title': 'To receive', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.supplier}',
                                                                             'sub': f'expected {d(o.expected_date)}' if o.expected_date else ''}
                                                                            for o in to_receive.select_related('supplier').order_by('expected_date', 'pk')[:10]]}]}
    qs = in_branches(Order.objects.all(), request)
    month = qs.filter(date__gte=t.replace(day=1)).exclude(status__in=('draft', 'cancelled'))
    approval = qs.filter(status='approval')
    to_receive = qs.filter(status__in=('approved', 'sent', 'part_received'))
    late = to_receive.filter(expected_date__lt=t)
    to_bill = [o for o in qs.filter(status__in=OPEN_PO) if o.lines.filter(billed_qty__lt=F('received')).exists()]
    reqs = Request.objects.filter(status__in=('submitted', 'approved'))
    cur = S.settings().currency
    by_sup = {}
    for o in month.select_related('supplier'):
        k = str(o.supplier)
        by_sup[k] = by_sup.get(k, 0) + float(o.net)
    return {'cards': [{'label': f'Purchases this month ({cur})', 'value': f'{sum(float(o.net) for o in month):,.2f}'},
                      {'label': 'Requests to handle', 'value': reqs.count(), 'link': 'r/request?status=submitted,approved'},   # v1.106.16 (QA 12) the approved ones are counted too
                      {'label': 'Waiting for approval', 'value': approval.count(), 'tone': 'bad' if approval.exists() else 'ok', 'link': 'r/order?status=approval'},
                      {'label': 'Orders to receive', 'value': to_receive.count(), 'link': 'r/order?status=approved'},
                      {'label': 'Late deliveries', 'value': late.count(), 'tone': 'bad' if late.exists() else 'ok'},
                      {'label': 'Received, not billed', 'value': len(to_bill), 'tone': 'bad' if to_bill else 'ok'}],
            'bars': [{'title': 'Purchases this month by supplier', 'items': [{'label': k, 'value': round(v, 2)} for k, v in sorted(by_sup.items(), key=lambda x: -x[1])[:10]]}],
            'lists': [{'title': 'To receive', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.supplier}', 'sub': f'expected {d(o.expected_date)}' if o.expected_date else '',
                                                                         'badge': f'{o.total:,.2f}'} for o in to_receive.select_related('supplier').order_by('expected_date', 'pk')[:10]]},
                      {'title': 'Waiting for approval', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.supplier}', 'sub': o.approval_note[:80], 'badge': f'{o.total:,.2f}'}
                                                                                   for o in approval.select_related('supplier')[:10]]}]}


def my_work(request):
    out = []
    if app.any(request, *BUY):
        out.append({'title': 'Requests to approve or order', 'kind': 'request', 'rows': [{'id': r.pk, 'title': f'{r.number} {r.department}', 'badge': r.get_status_display()}
                                                                                       for r in Request.objects.filter(status__in=('submitted', 'approved'))[:30]]})
    if app.any(request, *MGR) or finance(request):
        out.append({'title': 'Orders to approve', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.supplier}', 'sub': o.approval_note[:80], 'badge': f'{o.total:,.2f}'}
                                                                          for o in Order.objects.filter(status='approval')[:30]]})
    mine = Request.objects.filter(requested_by=request.user).exclude(status__in=('ordered', 'cancelled'))[:30]
    if mine:
        out.append({'title': 'My purchase requests', 'kind': 'request', 'rows': [{'id': r.pk, 'title': r.number, 'badge': r.get_status_display()} for r in mine]})
    return out


app.dashboard, app.my_work, app.daily = dashboard, my_work, S.daily

from ZeoMasters.extensions import attach as _attach_partners  # noqa: E402
_attach_partners(app)
# v1.106.5 the suppliers: not the people of a company (its contacts) – an invoice went to the contact person when picked by mistake
def _doc_parties():
    from ZeoMasters.app import active_partners
    return active_partners().exclude(kind='individual', parent__kind='company')


from ZeoMasters.app import partner_label as _pl   # noqa: E402
from ZeoMasters.models import Partner as _PartnerM   # noqa: E402
app.option('doc-parties', _doc_parties, _pl, ('name', 'number', 'mobile', 'email', 'tax_id', 'id_number'), _PartnerM)


def _suppliers():
    """v1.107.2 (test finding 6d): the supplier list of a purchase document showed every partner, customers too – now the suppliers and
    the partners with no role yet (a new supplier becomes one with its first order)"""
    from django.db.models import Q as _Q
    return _doc_parties().filter(_Q(roles_text='') | _Q(roles_text__icontains='supplier') | _Q(roles_text__icontains='vendor'))


app.option('suppliers', _suppliers, _pl, ('name', 'number', 'mobile', 'email', 'tax_id', 'id_number'))
for _k in ('order', 'quote', 'supplier_price', 'suppagreement', 'vmi', 'punchout'):
    if _k in app.regs:
        app.regs[_k].field_options = dict(getattr(app.regs[_k], 'field_options', None) or {}, supplier='suppliers')

from zeo.appkit.features import Feature as _F   # noqa: E402

app.features = [
    _F('projects', 'Purchase for projects', 'Projects', "A purchase order for a project: checked against the project's cost budget (Settings); its bill lines carry the project "
       'dimension in Accounting.', fields={'order': ('project',)}, settings=('project_budget_check',),
       in_use=lambda: Order.objects.filter(project__isnull=False).count()),   # v1.93.0 (#165)
    _F('requests', 'Purchase requests', 'Procurement', 'Departments ask for items; the buyer approves and orders them (also from the reorder list of Inventory).', regs=('request',),
       fields={'order': ('request',)}, in_use=lambda: Request.objects.count()),
    _F('rfq', 'Requests for quotation', 'Procurement', 'The same items to several suppliers, their quotes compared line by line, the best awarded.', regs=('rfq', 'quote'),
       fields={'order': ('rfq',)}, settings=('rfq_min_quotes',), in_use=lambda: Rfq.objects.count()),
    _F('approvals', 'Order approvals by amount', 'Control', 'Orders above an amount wait for the purchase manager, above a second amount also for the finance manager.',
       settings=('approve_amount', 'approve_amount_2'), in_use=lambda: int(S.settings().approve_amount is not None)),
    _F('match', 'Three-way match tolerances', 'Control', 'Bills may differ from the order price and the received quantity within a %.',
       settings=('qty_tolerance', 'price_tolerance', 'over_receipt'), in_use=lambda: 0),
    _F('supplier_prices', 'Supplier price lists', 'Pricing', "Each supplier's prices by quantity with lead times; the best price proposed.", regs=('supplier_price',),
       in_use=lambda: SupplierPrice.objects.count()),
    _F('returns', 'Supplier returns', 'Receiving', 'Goods back to the supplier with a debit note.', regs=('return',), in_use=lambda: Return.objects.count()),
    _F('multi_currency', 'Purchases in foreign currencies', 'Billing', 'Orders and bills in USD, EUR … at the rate of Accounting.', fields={'order': ('currency',), 'quote': ('currency',)},
       in_use=lambda: Order.objects.exclude(currency='').count()),
]
app.presets = {
    'trading': ('Trading', ('supplier_prices', 'returns', 'multi_currency')),
    'controlled': ('Controlled procurement', ('requests', 'rfq', 'approvals', 'match', 'supplier_prices', 'returns')),
    'all': ('Everything', tuple(f.key for f in app.features)),
}

app.doc_pdf = True   # v1.86.0 (#222) the printed documents (quotation, purchase order, tax invoice …) – api/r/<kind>/<id>/pdf/



# ------------------------------------------------------------------ v1.83.3.5 order types, the approval matrix, amendments with versions, blanket orders with releases,
# recurring orders, supplier onboarding with documents, supplier agreements (commitment, price protection, MOQ and multiples, rebates), sealed tenders
from zeo.appkit.engine import today as _today   # noqa: E402

from .models import ApprovalRule, OrderVersion, SupplierAgreement, SupplierDocument, SupplierProfile, Tender, TenderBid   # noqa: E402

app.option('agreements', lambda: SupplierAgreement.objects.exclude(status='cancelled'), lambda x: str(x), ('number', 'name'), SupplierAgreement)
app.option('tender-bids', lambda: TenderBid.objects.select_related('supplier', 'tender'), lambda x: f'{x.tender.number} – {x.supplier}', ('supplier__name',), TenderBid)
try:
    from ZeoMasters.models import ProductCategory as _Cat
    app.option('categories', lambda: _Cat.objects.all(), lambda x: x.name, ('name', 'code'), _Cat)
except Exception:   # noqa: BLE001
    pass
app.settings_fields = tuple(app.settings_fields) + ('approval_matrix', 'approved_suppliers_only', 'required_documents', 'rebate_account')

ro = app.regs['order']
_ocheck0, _oextra0 = ro.check, ro.extra


def order_check5(o, request, old):
    if old is None or old.status == 'draft':
        if o.kind == 'release' and not o.blanket_id:
            raise AppError('A release needs its blanket order.', 'blanket')
        if o.blanket_id and (o.kind != 'release' or o.blanket.kind != 'blanket'):
            raise AppError('Only a release has a blanket order (and it must be a blanket order).', 'blanket')
        if o.recur_every and not o.recur_next:
            o.recur_next = S._next(o.date or _today(), o.recur_every)
    _ocheck0(o, request, old)


def order_extra5(o, request):
    out = _oextra0(o, request)
    if o.kind == 'blanket':
        rows = [{'item': x['item'], 'ordered': float(x['ordered']), 'released': float(x['released']), 'left': float(x['left']), 'price': float(x['price'])} for x in S.blanket_rows(o)]
        out['tables'].insert(0, tbl('Releases', [('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('released', 'Released', 'number'),
                                                 ('left', 'Still to release', 'number'), ('price', 'Price', 'number')], rows))
    vs = [{'version': v.version, 'at': d(v.at), 'by': str(v.by or ''), 'reason': v.reason, 'total': money(v.total)} for v in o.versions.all()]
    if vs:
        out['tables'].append(tbl('Versions', [('version', 'Version', 'number'), ('at', 'Changed', 'text'), ('by', 'By', 'text'), ('reason', 'Reason', 'text'),
                                              ('total', 'Total then', 'number')], vs))
        ch = S.compare_versions(o)
        if ch:
            out['tables'].append(tbl('Changes since the last version', [('item', 'Item', 'text'), ('was_qty', 'Quantity was', 'text'), ('now_qty', 'Quantity now', 'text'),
                                                                         ('was_price', 'Price was', 'text'), ('now_price', 'Price now', 'text')], ch))
    if S.settings().approved_suppliers_only and o.status == 'draft' and o.supplier_id:
        out['warnings'] += S.supplier_problems(o.supplier)
    return out


def a_amend(o, request, f):
    run(lambda: S.amend(o, f.s('reason'), request.user))
    app.event('order', o.pk, f'Amended – version {o.version}: {o.amend_reason}', request.user)
    return {'message': f'Version {o.version} – change it and submit it again (within the approved {o.approved_total:,.2f} it is approved at once).'}


def a_release(o, request, f):
    n_ = run(lambda: S.release(o, line_map(f, 'qtys') or {}, f.dt('date'), request.user, f.dt('expected')))
    app.event('order', o.pk, f'Release {n_.number}', request.user)
    return {'message': f'Release {n_.number} approved ({n_.total:,.2f}).', 'open': f'r/order/{n_.pk}'}


ro.check, ro.extra = order_check5, order_extra5
ro.form = tuple(ro.form[:1]) + ('kind', 'department', 'blanket', 'blanket_until', 'incoterm') + tuple(ro.form[1:]) + ('recur_every', 'recur_next', 'recur_until')
ro.cols = tuple(ro.cols[:1]) + ('kind', 'version') + tuple(ro.cols[1:])
ro.info = tuple(ro.info) + ('version', 'approved_total', 'amend_reason', 'recur_of', 'tender')
ro.filters = tuple(ro.filters) + ('kind',)
ro.actions = list(ro.actions) + [
    Act('amend', 'Amend', a_amend, lambda o, r: o.status in ('approved', 'sent', 'part_received') and app.any(r, *BUY), fields=(('reason', 'Why', 'text', True),),
        confirm='The order as it is now is kept as a version; it goes back to draft as the next version.'),
    Act('release', 'Release', a_release, lambda o, r: o.kind == 'blanket' and o.status in ('approved', 'sent', 'part_received') and app.any(r, *BUY), style='primary',
        fields=(('qtys', 'Quantities to release', 'json', True), ('date', 'Date (empty: today)', 'date', False), ('expected', 'Expected delivery', 'date', False)),
        tables={'qtys': ([('item', 'Item', 'ro'), ('ordered', 'Blanket quantity', 'ro'), ('qty', 'Release now', 'number')], release_rows)})]
rl = app.regs['line']
_lcheck0 = rl.check


def line_check5(o, request, old):
    if o.order_id and o.order.kind == 'release' and not o.blanket_line_id and o.product_id and o.order.blanket_id:
        o.blanket_line = o.order.blanket.lines.filter(product=o.product_id).first()
        if o.blanket_line is None:
            raise AppError(f'{o.product} is not on the blanket order {o.order.blanket.number}.', 'product')
    if old is not None and o.order.version > 1 and Decimal(o.qty) < old.received:
        raise AppError(f'{old.received} are received already.', 'qty')
    _lcheck0(o, request, old)
    try:
        S.check_quantity(o)
    except S.PurchaseError as e:
        raise AppError(e.message, e.field)


rl.check = line_check5
rl.cols = tuple(rl.cols) + ('price_source',)
rl.info = tuple(rl.info) + ('price_source', 'agreement', 'blanket_line')
_submit0 = S.submit


def _submit_checked(o, user=None):
    S.check_price_protection(o)
    return _submit0(o, user)


S.submit = _submit_checked


# ---- the approval matrix
R(Reg('approvalrule', ApprovalRule, 'Approval rule', 'Approval matrix', 'Setup', cols=('level', 'name', 'min_amount', 'max_amount', 'branch', 'department', 'category', 'kind',
                                                                                    'approver_role', 'approver', 'is_active'),
      form=('name', 'level', 'min_amount', 'max_amount', 'branch', 'department', 'category', 'kind', 'approver_role', 'approver', 'is_active'), manage=MGR, view=ALL,
      search=('name', 'department'), filters=('level', 'is_active'), title='name', deletable=True, files=False,
      help='Who approves an order, level by level: by its total, branch, department, item category and order type. Switch it on in the Purchase set-up.'))


# ---- supplier onboarding
def sp_extra(o, request):
    pb = S.supplier_problems(o.partner)
    names = dict(SupplierDocument._meta.get_field('kind').choices)
    rows = []
    for k in S.required_docs():
        dd = o.documents.filter(kind=k).order_by('-expiry').first()
        rows.append({'document': names.get(k, k), 'number': dd.number if dd else '', 'expiry': d(dd.expiry) if dd and dd.expiry else '',
                     'state': 'Missing' if dd is None else ('Expired' if dd.expiry and dd.expiry < _today() else ('Checked' if dd.checked else 'Not checked'))})
    return {'warnings': [x for x in pb if 'not an approved supplier' not in x] + ([o.blocked_reason] if o.blocked_reason else []),
            'tables': [tbl('Required documents', [('document', 'Document', 'text'), ('number', 'Number', 'text'), ('expiry', 'Expiry', 'text'), ('state', 'State', 'text')], rows)]}


def a_sp_check(o, request, f):
    o.status = 'onboarding'
    o.save(update_fields=['status'])
    return {'message': 'Being checked.'}


def a_sp_approve(o, request, f):
    run(lambda: S.approve_supplier(o, request.user))
    app.event('supplierprofile', o.pk, 'Approved', request.user)
    return {'message': f'{o.partner} is an approved supplier.'}


def a_sp_block(o, request, f):
    o.status, o.blocked_reason = 'blocked', f.s('note')[:200]
    o.save(update_fields=['status', 'blocked_reason'])
    return {'message': 'Blocked – no new orders.'}


R(Reg('supplierprofile', SupplierProfile, 'Supplier onboarding', 'Supplier onboarding', 'Purchase', cols=('partner', 'category', 'status', 'approved_at'),
      form=('partner', 'category', 'notes'), manage=MGR, view=ALL, create=BUY, search=('partner__name', 'category'), filters=('status',), title='partner', extra=sp_extra,
      info=('approved_by', 'approved_at', 'blocked_reason'), children=(('Documents', 'supplierdoc', 'profile'),),
      actions=[Act('check', 'Start the check', a_sp_check, lambda o, r: o.status == 'prospect' and app.any(r, *BUY)),
               Act('approve', 'Approve', a_sp_approve, lambda o, r: o.status in ('prospect', 'onboarding', 'blocked') and app.any(r, *MGR), style='primary'),
               Act('block', 'Block', a_sp_block, lambda o, r: o.status != 'blocked' and app.any(r, *MGR), style='danger', fields=(('note', 'Why', 'text', True),))],
      help="A new supplier's documents (trade licence, VAT certificate …) with their expiry, checked and approved before orders; blocked when a required document expires."))
R(Reg('supplierdoc', SupplierDocument, 'Supplier document', 'Supplier documents', 'Purchase', cols=('profile', 'kind', 'number', 'issued', 'expiry', 'checked'),
      form=('profile', 'kind', 'number', 'issued', 'expiry', 'checked'), manage=MGR, view=ALL, create=BUY, child_of='profile', search=('number', 'profile__partner__name'),
      filters=('kind', 'checked'), title='kind', subtitle='profile', deletable=True, help='Attach the scan to the record.'))


# ---- supplier agreements
def sa_extra(o, request):
    u = S.agreement_use(o)
    fig = [{'what': 'Ordered under the agreement (net)', 'value': money(u['net'])}]
    if o.commitment_amount:
        fig += [{'what': 'Committed amount', 'value': money(o.commitment_amount)}, {'what': 'Amount left', 'value': money(u['left'])},
                {'what': 'Commitment used %', 'value': u['pct']}]
    out = {'tables': [tbl('Commitment and use', [('what', 'What', 'text'), ('value', 'Value', 'number')], fig)]}
    if o.rebate_tiers:
        r = S.rebate_due(o, min(o.date_to or _today(), _today()))
        out['tables'].append(tbl('Volume rebate', [('what', 'What', 'text'), ('value', 'Value', 'number')],
                                 [{'what': 'Bought in the period (net)', 'value': money(r['volume'])}, {'what': 'Rebate %', 'value': float(r['percent'])},
                                  {'what': 'Rebate earned', 'value': money(r['rebate'])}, {'what': 'Claimed', 'value': money(o.rebate_claimed)}, {'what': 'Due', 'value': money(r['due'])}]))
    return out


def a_sa_approve(o, request, f):
    run(lambda: S.approve_agreement(o))
    return {'message': f'Agreement {o.number} active – its prices come first on the orders to {o.supplier}.'}


def a_sa_rebate(o, request, f):
    res = run(lambda: S.claim_rebate(o, f.dt('date') or _today(), request.user))
    return {'message': f'Debit note {res["number"]} of {Decimal(str(res["total"])):,.2f}.' if res else 'No rebate due.'}


R(Reg('suppagreement', SupplierAgreement, 'Supplier agreement', 'Supplier agreements', 'Purchase',
      cols=('number', 'name', 'supplier', 'date_from', 'date_to', 'commitment_amount', 'price_protection', 'rebate_claimed', 'status'),
      form=('name', 'supplier', 'date_from', 'date_to', 'commitment_amount', 'price_protection', 'rebate_tiers', 'branch'), manage=MGR, view=ALL, create=BUY,
      search=('number', 'name', 'supplier__name'), filters=('status', 'supplier'), title='name', subtitle='number', extra=sa_extra, edit_when=lambda o: o.status == 'draft',
      tables={'rebate_tiers': [('from', 'From purchases of', 'decimal'), ('percent', 'Rebate %', 'decimal')]},
      actions=[Act('approve', 'Approve', a_sa_approve, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary'),
               Act('rebate', 'Claim the rebate', a_sa_rebate, lambda o, r: o.status in ('active', 'expired') and bool(o.rebate_tiers) and app.any(r, *MGR),
                   fields=(('date', 'Up to (empty: today)', 'date', False),), confirm='A debit note is made in Accounting for the rebate earned and not yet claimed.'),
               Act('cancel', 'Cancel', lambda o, r, f: (setattr(o, 'status', 'cancelled'), o.save(update_fields=['status']), {'message': 'Cancelled.'})[-1],
                   lambda o, r: o.status in ('draft', 'active') and app.any(r, *MGR), style='danger')],
      help='Prices agreed with a supplier (add them in Supplier prices with the agreement): they come first on the orders with their source; a commitment and what was '
           'ordered against it; prices fixed for the term; a volume rebate claimed by a debit note.'))
rsp = app.regs['supplier_price']
rsp.cols = tuple(rsp.cols) + ('moq', 'multiple', 'agreement')
rsp.form = tuple(rsp.form) + ('moq', 'multiple', 'agreement')


# ---- sealed tenders
def tender_extra(o, request):
    out = {'tables': [], 'warnings': []}
    if o.status == 'open':
        out['warnings'].append(f'{o.bids.count()} sealed bid(s) – the prices stay sealed until the tender is opened after {o.closing:%d/%m/%Y}.')
        out['tables'].append(tbl('Bids', [('supplier', 'Supplier', 'text'), ('received', 'Received', 'text')],
                                 [{'supplier': str(b.supplier), 'received': d(b.received_at)} for b in o.bids.all()]))
    else:
        out['tables'].append(tbl('Bids and scores', [('supplier', 'Supplier', 'text'), ('total', 'Total', 'number'), ('lead', 'Delivery (days)', 'number'),
                                                     ('score', 'Score', 'number')],
                                 [{'supplier': str(b.supplier), 'total': money(b.total), 'lead': b.lead_days, 'score': float(b.score or 0)}
                                  for b in o.bids.order_by('-score')]))
    return out


def tender_rows(t):
    from ZeoMasters.models import Product
    names = dict(Product.objects.filter(pk__in=[x.get('product') for x in t.lines or [] if x.get('product')]).values_list('pk', 'name'))
    return [{'line': i + 1, 'item': names.get(x.get('product')) or x.get('description') or f'Line {i + 1}', 'qty': _num(x.get('qty')), 'price': None}
            for i, x in enumerate(t.lines or [])]


def criteria_rows(t):
    return [{'line': i + 1, 'name': c.get('name'), 'weight': _num(c.get('weight')), 'score': None} for i, c in enumerate(t.criteria or [])]


def a_t_bid(o, request, f):
    from ZeoMasters.models import Partner
    sup = Partner.objects.filter(pk=f.i('supplier')).first()
    if sup is None:
        raise AppError('Choose the supplier.', 'supplier')
    if o.suppliers.exists() and not o.suppliers.filter(pk=sup.pk).exists():
        raise AppError(f'{sup} is not invited to this tender.', 'supplier')
    b, _ = TenderBid.objects.get_or_create(tender=o, supplier=sup)
    prices = f.j('prices') if f.has('prices') else []
    if prices and isinstance(prices[0], dict):   # v1.106.6 the line table – a price per tender line, in their order
        prices = [x.get('price') for x in sorted(prices, key=lambda x: int(x.get('line') or 0))]
        if any(p in (None, '') for p in prices):
            raise AppError('Enter a price on each line.', 'prices')
    run(lambda: S.seal_bid(b, prices, f.i('lead_days')))
    return {'message': f'Bid of {sup} received and sealed.'}


def a_t_open(o, request, f):
    run(lambda: S.open_tender(o, request.user))
    app.event('tender', o.pk, 'Opened', request.user)
    return {'message': 'Opened – the bids are scored.'}


def a_t_score(o, request, f):
    b = TenderBid.objects.filter(tender=o, supplier_id=f.i('supplier')).first()
    if b is None:
        raise AppError('No bid from this supplier.', 'supplier')
    sc = f.j('scores') if f.has('scores') else {}
    if isinstance(sc, list):   # v1.106.6 the criteria table: {criterion: score}
        sc = {x['name']: x.get('score') for x in sc if isinstance(x, dict) and x.get('name') and x.get('score') not in (None, '')}
    for k_, v_ in (sc or {}).items():
        if not (0 <= Decimal(str(v_)) <= 10):
            raise AppError(f'{k_}: score 0 to 10.', 'scores')
    b.scores = sc
    b.save(update_fields=['scores'])
    run(lambda: S.score_tender(o))
    b.refresh_from_db()
    return {'message': f'{b.supplier}: score {b.score}.'}


def a_t_award(o, request, f):
    b = TenderBid.objects.filter(tender=o, supplier_id=f.i('supplier')).first() if f.i('supplier') else o.bids.order_by('-score').first()
    if b is None:
        raise AppError('No bid.', 'supplier')
    po = run(lambda: S.award_tender(o, b, request.user))
    return {'message': f'Awarded to {b.supplier}: draft order {po.number or po.pk}.', 'open': f'r/order/{po.pk}'}


def tender_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('tender', 'TND', on=o)
    o.save()
    return o


def tender_check(o, request, old):
    tot = Decimal(o.price_weight or 0) + sum((Decimal(str(c.get('weight') or 0)) for c in o.criteria or []), Decimal(0))
    if tot != 100:
        raise AppError(f'The weights add up to {tot} – they must make 100.', 'criteria')


R(Reg('tender', Tender, 'Tender', 'Sealed tenders', 'Purchase', cols=('number', 'title', 'closing', 'status', 'awarded_to'),
      form=('title', 'closing', 'lines', 'suppliers', 'price_weight', 'criteria'), manage=MGR, view=ALL, create=BUY, search=('number', 'title'), filters=('status',),
      title='title', subtitle='number', saver=tender_saver, check=tender_check, extra=tender_extra, edit_when=lambda o: o.status == 'open' and not o.bids.exists(),
      tables={'lines': [('product', 'Item id', 'int'), ('qty', 'Quantity', 'decimal')], 'criteria': [('name', 'Criterion', 'text'), ('weight', 'Weight %', 'decimal')]},
      actions=[Act('bid', 'Enter a sealed bid', a_t_bid, lambda o, r: o.status == 'open' and app.any(r, *BUY),
                   fields=(('supplier', 'Supplier', 'opt:partners', True), ('prices', 'Prices', 'json', True), ('lead_days', 'Delivery (days)', 'int', False)),
                   tables={'prices': ([('item', 'Item', 'ro'), ('qty', 'Quantity', 'ro'), ('price', 'Unit price', 'number')], tender_rows)}),
               Act('open', 'Open the bids', a_t_open, lambda o, r: o.status == 'open' and app.any(r, *MGR), style='primary',
                   confirm='The sealed bids are opened and scored – they cannot be changed afterwards.'),
               Act('score', 'Score a bid', a_t_score, lambda o, r: o.status == 'opened' and app.any(r, *BUY),
                   fields=(('supplier', 'Supplier', 'opt:partners', True), ('scores', 'Scores', 'json', True)),
                   tables={'scores': ([('name', 'Criterion', 'ro'), ('weight', 'Weight %', 'ro'), ('score', 'Score (0–10)', 'number')], criteria_rows)}),
               Act('award', 'Award', a_t_award, lambda o, r: o.status == 'opened' and app.any(r, *MGR), style='primary',
                   fields=(('supplier', 'Supplier (empty: the best score)', 'opt:partners', False),))],
      help='Bids are sealed (encrypted) until the tender is opened after its closing date, then scored: the price (lowest total = full weight) and the other criteria.'))

app.features += [
    _F('order_types', 'Order types', 'Procurement', 'Standard, blanket (with releases), services and import orders; the department and Incoterm on the order.',
       fields={'order': ('kind', 'department', 'incoterm', 'blanket', 'blanket_until')}, in_use=lambda: Order.objects.exclude(kind='standard').count()),
    _F('approval_matrix', 'Approval matrix', 'Control', 'Approvals level by level by amount, branch, department, item category and order type – a role or a person.',
       regs=('approvalrule',), settings=('approval_matrix',), in_use=lambda: ApprovalRule.objects.count()),
    _F('amendments', 'Amendments with versions', 'Control', 'An approved order amended keeps its earlier versions and their changes; within the approved amount no new approval.',
       fields={'order': ('version', 'approved_total', 'amend_reason')}, in_use=lambda: OrderVersion.objects.count()),
    _F('recurring', 'Recurring orders', 'Procurement', 'An order repeated every week, month or quarter until a date – each copy submitted for approval.',
       fields={'order': ('recur_every', 'recur_next', 'recur_until', 'recur_of')}, in_use=lambda: Order.objects.exclude(recur_every='').count()),
    _F('onboarding', 'Supplier onboarding', 'Suppliers', 'Suppliers checked and approved with their documents and expiry dates; orders only from approved suppliers.',
       regs=('supplierprofile', 'supplierdoc'), settings=('approved_suppliers_only', 'required_documents'), in_use=lambda: SupplierProfile.objects.count()),
    _F('agreements', 'Supplier agreements', 'Pricing', 'Agreed prices first on the orders with their source, MOQ and multiples, commitment and use, price protection, volume rebates.',
       regs=('suppagreement',), fields={'line': ('price_source', 'agreement'), 'supplier_price': ('moq', 'multiple', 'agreement')}, settings=('rebate_account',),
       in_use=lambda: SupplierAgreement.objects.count()),
    _F('tenders', 'Sealed tenders', 'Procurement', 'Bids sealed until the closing date, opened and scored on price and criteria, the best awarded.', regs=('tender',),
       fields={'order': ('tender',)}, in_use=lambda: Tender.objects.count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# ------------------------------------------------------------------ v1.83.3.6 receiving in steps with the quality check, shipping notices, import shipments with
# customs and landed costs, duplicate invoices, holds and disputes, retentions, price variances, payment runs with the bank file, reverse charge, spend
from django.http import HttpResponse as _Http   # noqa: E402

from .models import Asn, PaymentRun, Shipment   # noqa: E402

app.option('asns', lambda: Asn.objects.filter(status='expected'), lambda x: str(x), ('number', 'order__number'), Asn)
app.option('shipments', lambda: Shipment.objects.exclude(status='received'), lambda x: f'{x.number} {x.bl_awb}', ('number', 'bl_awb', 'container'), Shipment)
try:
    from ZeoLedger.models import Journal as _J
    app.option('bank-journals', lambda: _J.objects.filter(kind__in=('bank', 'cash'), is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'), _J)
except Exception:   # noqa: BLE001
    pass
app.settings_fields = tuple(app.settings_fields) + ('receive_steps', 'variance_account', 'retention_account')


def a_receive2(o, request, f):
    qtys, lots, serials = receive_input(f)   # v1.106.6 the line table; the lots and serial numbers were dropped here
    asn = Asn.objects.filter(pk=f.i('asn')).first() if f.i('asn') else None
    rc = run(lambda: S.receive(o, None if asn else (qtys or None), f.dt('date'), request.user, f.s('delivery_note'), asn, serials=serials, lots=lots))
    if rc.status == 'quality':
        return {'message': 'Received for the quality check – accept it to bring it into stock.', 'open': f'r/receipt/{rc.pk}'}
    return {'message': f'Received{" – " + rc.stock_number if rc.stock_number else ""}; order {o.get_status_display().lower()}.'}


def a_release_ret(o, request, f):
    b = run(lambda: S.release_retention(o, f.s('amount') or None, f.dt('date'), request.user, f.s('supplier_ref')))
    return {'message': f'Retention released: bill {b.doc_number} of {b.total:,.2f}.'}


ro = app.regs['order']
for a_ in ro.actions:
    if a_.name == 'receive':
        a_.run = a_receive2
        a_.fields = tuple(a_.fields) + (('asn', "The supplier's shipping notice", 'opt:asns', False),)
ro.form = tuple(ro.form) + ('retention_pct', 'shipment')
ro.info = tuple(ro.info) + ('retention_held', 'retention_released')
ro.children = tuple(ro.children) + (('Shipping notices', 'asn', 'order'),)
ro.actions = list(ro.actions) + [Act('release_retention', 'Release the retention', a_release_ret, lambda o, r: o.retention_held > o.retention_released and app.any(r, *AP),
                                     fields=(('amount', 'Amount (empty: all that is held)', 'decimal', False), ('supplier_ref', "Supplier's invoice number", 'text', False),
                                             ('date', 'Date (empty: today)', 'date', False)))]


# ---- receipts: the quality check and the put-away
def rc_extra(o, request):
    if not o.inspection:
        return {'tables': [tbl('Items', [('item', 'Item', 'text'), ('qty', 'Received', 'number')],
                               [{'item': o.order.lines.filter(pk=int(x['line'])).values_list('description', flat=True).first() or '', 'qty': float(Decimal(str(x['qty'])))}
                                for x in o.lines or []])]}
    return {'tables': [tbl('Quality check', [('item', 'Item', 'text'), ('received', 'Received', 'number'), ('accepted', 'Accepted', 'number'), ('rejected', 'Rejected', 'number'),
                                             ('reason', 'Reason', 'text')],
                           [{'item': x['item'], 'received': float(x['received']), 'accepted': float(x['accepted']), 'rejected': float(x['rejected']), 'reason': x.get('reason', '')}
                            for x in o.inspection])]}


def quality_rows(rc):
    names = dict(rc.order.lines.values_list('pk', 'description'))
    return [{'line': int(x['line']), 'item': names.get(int(x['line']), ''), 'received': _num(x['qty']), 'accepted': _num(x['qty']), 'reason': ''} for x in rc.lines or []]


def a_rc_quality(o, request, f):
    acc = f.j('accepted') if f.has('accepted') else None
    if isinstance(acc, list):   # v1.106.6 the line table: accepted (0 too) and why rejected
        rs = {str(x['line']): x.get('reason') or '' for x in acc if isinstance(x, dict) and x.get('line')}
        acc = {str(x['line']): x.get('accepted') if x.get('accepted') not in (None, '') else x.get('received') for x in acc if isinstance(x, dict) and x.get('line')}
    else:
        rs = f.j('reasons') if f.has('reasons') else None
    run(lambda: S.quality(o, acc, rs, request.user))
    rej = sum((Decimal(x['rejected']) for x in o.inspection), Decimal(0))
    return {'message': 'Accepted into stock' + (f' – {o.stock_number}' if o.stock_number else '') + (f'; {S.n(rej)} rejected' if rej else '') + '.'}


def a_rc_putaway(o, request, f):
    run(lambda: S.put_away(o, f.s('location')))
    return {'message': f'Put away to {o.location}.'}


rr = app.regs['receipt']
rr.cols = tuple(rr.cols) + ('status', 'location')
rr.filters = tuple(rr.filters) + ('status',)
rr.extra = rc_extra
rr.actions = list(rr.actions) + [
    Act('quality', 'Quality check', a_rc_quality, lambda o, r: o.status == 'quality' and app.any(r, *AP), style='primary',
        fields=(('accepted', 'Quality check by line', 'json', False),),
        tables={'accepted': ([('item', 'Item', 'ro'), ('received', 'Received', 'ro'), ('accepted', 'Accepted', 'number'), ('reason', 'Why rejected', 'text')], quality_rows)}),
    Act('putaway', 'Put away', a_rc_putaway, lambda o, r: o.status == 'putaway' and app.any(r, *AP), fields=(('location', 'Where (bin, rack …)', 'text', True),))]


# ---- bills: holds and disputes
def a_b_hold(o, request, f):
    run(lambda: S.hold_bill(o, f.s('reason'), str(f.s('disputed')).lower() in ('true', '1', 'yes')))
    return {'message': f'{o.get_status_display()} – left out of the payment runs.'}


def a_b_release(o, request, f):
    run(lambda: S.release_bill(o))
    return {'message': 'Released – it can be paid.'}


rb = app.regs['bill']
rb.cols = tuple(rb.cols) + ('variance', 'retention', 'status')
rb.filters = tuple(rb.filters) + ('status',)
rb.info = ('hold_reason',)
rb.actions = list(rb.actions) + [
    Act('hold', 'Hold / dispute', a_b_hold, lambda o, r: o.kind == 'bill' and o.status == 'open' and app.any(r, *AP), style='danger',
        fields=(('reason', 'Reason', 'text', True), ('disputed', 'Disputed with the supplier', 'bool', False))),
    Act('release', 'Release', a_b_release, lambda o, r: o.status in ('hold', 'disputed') and app.any(r, *MGR), style='primary')]


# ---- shipping notices
def asn_check(o, request, old):
    if o.order_id and not [x for x in o.lines or [] if isinstance(x, dict) and x.get('line') not in (None, '')]:   # v1.106.6 everything still to come
        o.lines = [{'line': ln.pk, 'qty': str(max(Decimal(0), Decimal(ln.qty) - ln.received - S.pending(ln)))} for ln in o.order.lines.all()
                   if Decimal(ln.qty) - ln.received - S.pending(ln) > 0]
    for x in o.lines or []:
        ln = o.order.lines.filter(pk=int(x.get('line') or 0)).first()
        if ln is None:
            raise AppError(f'Line {x.get("line")} is not on the order.', 'lines')
        x['item'] = ln.description   # v1.106.6 named by its item


R(Reg('asn', Asn, 'Shipping notice', 'Shipping notices', 'Purchase', cols=('order', 'number', 'ship_date', 'eta', 'carrier', 'tracking', 'status'),
      form=('order', 'number', 'ship_date', 'eta', 'carrier', 'tracking', 'lines'), manage=MGR, view=ALL, create=AP, child_of='order', search=('number', 'order__number', 'tracking'),
      filters=('status',), title='number', subtitle='order', check=asn_check, deletable=True, edit_when=lambda o: o.status == 'expected',
      tables={'lines': [('item', 'Item', 'ro'), ('line', 'Order line', 'int'), ('qty', 'Quantity', 'decimal')]},
      help="The supplier's advance shipping notice: what is coming, when and how. Receiving from it fills the quantities."))


# ---- import shipments
def sh_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('shipment', 'SHP', on=o)
    o.save()
    return o


def sh_extra(o, request):
    rows = [{'order': x.number, 'supplier': str(x.supplier), 'total': money(x.total), 'status': x.get_status_display()} for x in o.orders.all()]
    out = {'tables': [tbl('Purchase orders', [('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('total', 'Total', 'number'), ('status', 'Status', 'text')], rows)],
           'warnings': []}
    if o.eta and o.eta < _today() and o.status in ('booked', 'transit'):
        out['warnings'].append(f'Late: expected on {o.eta:%d/%m/%Y}.')
    est = [x for x in o.estimates if isinstance(x, dict)] if isinstance(o.estimates, list) else []   # v1.101.2 rows only (an old record could hold text)
    if est:
        out['tables'].append(tbl('Landed cost estimate', [('charge', 'Charge', 'text'), ('amount', 'Amount', 'number'), ('basis', 'Split by', 'text')],
                                 [{'charge': x.get('charge'), 'amount': float(Decimal(str(x.get('amount') or 0))), 'basis': x.get('basis') or 'value'} for x in est]))
    return out


def _sh_status(st, label):
    def fn(o, request, f):
        if st == 'cleared':
            o.declaration = f.s('declaration') or o.declaration
            for k in ('customs_value', 'duty', 'import_vat'):
                if f.s(k):
                    setattr(o, k, f.n(k))   # v1.104.0 (checklist) not a number: a message
        o.status = st
        o.save()
        return {'message': label}
    return fn


def a_sh_receive(o, request, f):
    run(lambda: S.receive_shipment(o, f.dt('date'), request.user))
    return {'message': 'Received' + (f' – landed cost estimate {o.estimate_doc} posted on the receipts.' if o.estimate_doc else '.')}


def a_sh_actual(o, request, f):
    ch = [x for x in (f.j('charges') if f.has('charges') else []) or [] if isinstance(x, dict) and any(x.get(k) not in (None, '') for k in ('charge', 'amount', 'invoice'))]
    lc = run(lambda: S.actual_costs(o, ch, f.dt('date'), request.user))
    return {'message': f'The bills are entered; the actual landed cost {lc.number} ({lc.total:,.2f}) settles the estimate.'}


R(Reg('shipment', Shipment, 'Import shipment', 'Import shipments', 'Purchase',
      cols=('number', 'mode', 'bl_awb', 'container', 'etd', 'eta', 'declaration', 'status'),
      form=('mode', 'bl_awb', 'container', 'vessel', 'port_of_loading', 'port_of_discharge', 'etd', 'eta', 'estimates', 'notes'), manage=MGR, view=ALL, create=BUY,
      search=('number', 'bl_awb', 'container', 'declaration'), filters=('status', 'mode'), title='number', subtitle='bl_awb', saver=sh_saver, extra=sh_extra,
      check=lambda o, request, old: _rows(o, 'estimates', 'landed cost estimates'),
      info=('declaration', 'customs_value', 'duty', 'import_vat', 'estimate_doc', 'actual_doc'),
      tables={'estimates': [('charge', 'Charge (freight, insurance, duty, clearing …)', 'text'), ('amount', 'Amount', 'decimal'), ('basis', 'Split by (value, quantity, weight)', 'text')]},
      actions=[Act('transit', 'In transit', _sh_status('transit', 'In transit.'), lambda o, r: o.status == 'booked' and app.any(r, *BUY)),
               Act('arrived', 'Arrived', _sh_status('arrived', 'Arrived.'), lambda o, r: o.status in ('booked', 'transit') and app.any(r, *BUY)),
               Act('cleared', 'Cleared customs', _sh_status('cleared', 'Cleared.'), lambda o, r: o.status in ('arrived', 'transit') and app.any(r, *BUY),
                   fields=(('declaration', 'Customs declaration no.', 'text', True), ('customs_value', 'Customs value (CIF, AED)', 'decimal', False), ('duty', 'Customs duty', 'decimal', False),
                           ('import_vat', 'Import VAT', 'decimal', False))),
               Act('receive', 'Receive the shipment', a_sh_receive, lambda o, r: o.status in ('arrived', 'cleared') and app.any(r, *AP), style='primary',
                   fields=(('date', 'Date (empty: today)', 'date', False),), confirm='Its orders are received and the landed cost estimate is posted on the receipts.'),
               Act('actual', 'Actual costs', a_sh_actual, lambda o, r: o.status == 'received' and not o.actual_doc and app.any(r, *AP),
                   fields=(('charges', 'Bills', 'json', True), ('date', 'Date (empty: today)', 'date', False)),
                   tables={'charges': ([('charge', 'Charge (freight, insurance, duty, clearing …)', 'text'), ('amount', 'Amount', 'number'),
                                        ('partner', 'Supplier', 'opt', 'partners'), ('invoice', "Supplier's invoice no.", 'text'),
                                        ('basis', 'Split by', 'choice', 'value=Value|quantity=Quantity|weight=Weight')],)})],
      help='Several purchase orders in one container or waybill: tracked to the warehouse, cleared through customs, the landed cost estimated at receipt and settled by the actual bills.'))


# ---- payment runs
def run_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('payrun', 'PRN', on=o)
    o.save()
    if creating or (old is not None and (old.due_by != o.due_by or old.supplier_id != o.supplier_id)):
        S.propose_run(o)
    else:
        o.total = sum((Decimal(x['amount']) for x in o.items or [] if x.get('pay')), Decimal(0))
        o.save(update_fields=['total'])
    return o


def run_extra(o, request):
    rows = [{'number': x['number'], 'supplier': x['supplier'], 'ref': x.get('ref') or '', 'due': x['due'], 'amount': float(Decimal(x['amount'])), 'iban': x.get('iban') or 'No IBAN',
             'pay': 'Yes' if x.get('pay') else 'No'} for x in o.items or []]
    out = {'tables': [tbl('Bills', [('number', 'Bill', 'text'), ('supplier', 'Supplier', 'text'), ('ref', 'Supplier invoice', 'text'), ('due', 'Due', 'text'),
                                    ('amount', 'To pay', 'number'), ('iban', 'IBAN', 'text'), ('pay', 'Pay', 'text')], rows)]}
    if o.payments:
        out['tables'].append(tbl('Payments', [('supplier', 'Supplier', 'text'), ('payment', 'Payment', 'text'), ('amount', 'Amount', 'number')],
                                 [{'supplier': x['supplier'], 'payment': x['payment'], 'amount': float(Decimal(x['amount']))} for x in o.payments]))
    return out


def a_pr_skip(o, request, f):
    keep = {str(x) for x in (f.j('docs') if f.has('docs') else [])}
    for x in o.items or []:
        if str(x['number']) in keep or str(x['doc']) in keep:
            x['pay'] = False
    o.total = sum((Decimal(x['amount']) for x in o.items or [] if x.get('pay')), Decimal(0))
    o.save(update_fields=['items', 'total'])
    return {'message': f'Left out – the run is {o.total:,.2f}.'}


def a_pr_refresh(o, request, f):
    S.propose_run(o)
    return {'message': f'{len(o.items)} bill(s) due – {o.total:,.2f}.'}


def a_pr_approve(o, request, f):
    o.journal_id = f.i('journal') or o.journal_id
    run(lambda: S.approve_run(o, request.user))
    return {'message': 'Approved – pay it and send the bank file.'}


def a_pr_pay(o, request, f):
    made = run(lambda: S.pay_run(o, request.user))
    return {'message': f'{len(made)} payment(s) posted.'}


def a_pr_file(o, request, f):
    name, data, mime = run(lambda: S.bank_file(o, f.s('layout')))
    r = _Http(data, content_type=mime)
    r['Content-Disposition'] = f'attachment; filename="{name}"'
    return r


def _h2h_of(o):
    try:
        from ZeoLedger.models import BankChannel
        return BankChannel.objects.filter(journal_id=o.journal_id, protocol='sftp', enabled=True).first()
    except Exception:   # noqa: BLE001
        return None


def a_pr_h2h(o, request, f):   # v1.101.2 (#231)
    from ZeoLedger import h2h as H
    ch = _h2h_of(o)
    if ch is None:
        raise AppError('The paying bank account has no host-to-host channel switched on (Accounting › Bank connections).')
    try:
        ex = H.send_payment_file(ch, o, request.user)
    except H.H2HError as e:
        raise AppError(e.message, e.field)
    app.event('payrun', o.pk, f'Bank file {ex.file_name} sent to the bank (host-to-host)', request.user)
    return {'message': f'{ex.file_name} is on the bank\'s server.'}


def a_pr_status(o, request, f):   # v1.94.0 (#226)
    up = f.files.get('file') if f.files else None
    if not up:
        raise AppError('Choose the status file from the bank.', 'file')
    n = run(lambda: S.bank_status(o, up.read(), request.user))
    return {'message': f'{n} payment(s) updated from the bank status file.'}


def _supplier_layouts():
    try:
        from PayrollPlus import layouts as L
        return '|'.join(f"{x['code']}={x['name']}" for x in L.all_layouts() if x.get('source') == 'suppliers')
    except Exception:   # noqa: BLE001
        return 'supplier_csv=Supplier payments – bulk transfer CSV'


class _LayoutAct(Act):
    """v1.94.0 (#226) the layouts are the company's own (Payroll › File layouts) – the choice is made when the form is asked for"""
    @property
    def fields(self):
        names = '|'.join(x.replace('|', '/') for x in _supplier_layouts().split('|') if x)
        return (('layout', 'Layout of the bank', f'choice:=The last one used for this bank account|{names}', False),)

    @fields.setter
    def fields(self, v):
        pass


R(Reg('payrun', PaymentRun, 'Payment run', 'Payment runs', 'Purchase', cols=('number', 'date', 'due_by', 'supplier', 'total', 'status'), form=('date', 'due_by', 'supplier'),
      manage=MGR, view=('pur_ap', 'pur_viewer'), create=AP, search=('number',), filters=('status',), title='number', saver=run_saver, extra=run_extra,
      edit_when=lambda o: o.status == 'draft', files=False,
      actions=[Act('refresh', 'Find the bills due again', a_pr_refresh, lambda o, r: o.status == 'draft' and app.any(r, *AP)),
               Act('skip', 'Leave bills out', a_pr_skip, lambda o, r: o.status == 'draft' and app.any(r, *AP), fields=(('docs', 'Bills ["BILL-…"]', 'json', True),)),
               Act('approve', 'Approve', a_pr_approve, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary',
                   fields=(('journal', 'Paid from', 'opt:bank-journals', True),)),
               Act('pay', 'Pay', a_pr_pay, lambda o, r: o.status == 'approved' and app.any(r, *AP), style='primary',
                   confirm='One payment per supplier is posted in Accounting from the bank account, allocated to its bills.'),
               _LayoutAct('file', 'Bank file', a_pr_file, lambda o, r: o.status in ('approved', 'paid')),
               Act('bank_status', 'Bank status file', a_pr_status, lambda o, r: o.status in ('approved', 'paid') and app.any(r, *AP),
                   fields=(('file', 'Status file from the bank (CSV / Excel)', 'file', True),)),   # v1.94.0 (#226)
               Act('h2h_send', 'Send to the bank (host-to-host)', a_pr_h2h, lambda o, r: o.status in ('approved', 'paid') and app.any(r, *AP) and _h2h_of(o) is not None,
                   style='primary', confirm="The bank file goes to the bank's server now – the bank pays it. A file is never sent twice.")],   # v1.101.2 (#231)
      help='The supplier bills due by a date paid together: held and disputed bills are left out; one payment per supplier; the bank file for the bulk transfer.'))

# ------------------------------------------------------------------ v1.95.0 (#240) purchase types and their templates
from .models import PurchaseType   # noqa: E402

TEMPLATE_FIELDS = ('prefix', 'kind', 'warehouse_id', 'buyer_id', 'payment_term_id', 'incoterm', 'delivery_terms', 'warranty_terms', 'penalty_terms',
                   'inspection_terms', 'notes', 'lines')


def pt_check(o, request, old):
    o.code = (o.code or '').strip().upper()
    if not o.code:
        raise AppError('Enter the code.', 'code')
    for x in o.lines or []:
        if not (x.get('product') or x.get('description')):
            raise AppError('Each template line needs an item or a description.', 'lines')
    if old is not None and any(getattr(old, k) != getattr(o, k) for k in TEMPLATE_FIELDS):   # the version before is kept
        snap = {k: (getattr(old, k) if not k.endswith('_id') else getattr(old, k)) for k in TEMPLATE_FIELDS}
        snap['version'], snap['changed_at'], snap['changed_by'] = old.version, today().isoformat(), str(request.user)
        o.history = list(old.history or []) + [snap]
        o.version = (old.version or 1) + 1


def pt_extra(o, request):
    rows = [{'version': x.get('version'), 'changed_at': x.get('changed_at', ''), 'changed_by': x.get('changed_by', ''), 'prefix': x.get('prefix') or '',
             'lines': len(x.get('lines') or [])} for x in reversed(o.history or [])]
    used = o.orders.count()
    return {'totals': {'version': o.version, 'orders': used},
            'tables': [tbl('Earlier versions', [('version', 'Version', 'number'), ('changed_at', 'Changed on', 'text'), ('changed_by', 'By', 'text'),
                                                ('prefix', 'Prefix', 'text'), ('lines', 'Template lines', 'number')], rows)]}


R(Reg('potype', PurchaseType, 'Purchase type', 'Purchase types and templates', 'Setup', cols=('code', 'name', 'kind', 'prefix', 'version', 'is_active'),
      form=('code', 'name', 'arabic_name', 'prefix', 'kind', 'warehouse', 'buyer', 'payment_term', 'incoterm', 'delivery_terms', 'warranty_terms', 'penalty_terms',
            'inspection_terms', 'notes', 'lines', 'is_active'),
      manage=MGR, view=VIEW, search=('code', 'name'), filters=('kind', 'is_active'), title='code', subtitle='name', check=pt_check, extra=pt_extra, files=False,
      info=('version',), tables={'lines': [('product', 'Item', 'opt', 'items'), ('description', 'Description', 'text'), ('qty', 'Quantity', 'decimal')]},
      help='Each type of purchase order with its template: the number prefix, warehouse, buyer, payment term, Incoterm, the delivery, warranty, penalty and '
           'inspection terms and preset lines. A new order of the type starts from it; each change of the template keeps the version before, and the order '
           'notes the version it was made from.'))

ro = app.regs['order']
ro.form = tuple(ro.form[:1]) + ('po_type',) + tuple(ro.form[1:])
ro.filters = tuple(ro.filters) + ('po_type',)
ro.info = tuple(ro.info) + ('po_type_version',)
_po_defaults0, _po_saver0 = ro.defaults, ro.saver


def po_defaults2(o, request):
    t = o.po_type if o.po_type_id else None
    if t is not None and not o.pk:   # the purchase type's template
        o.kind = t.kind if o.kind in ('', 'standard') else o.kind
        o.warehouse_id = o.warehouse_id or t.warehouse_id
        o.buyer_id = o.buyer_id or t.buyer_id
        o.payment_term_id = o.payment_term_id or t.payment_term_id
        o.incoterm = o.incoterm or t.incoterm
        o.notes = o.notes or t.notes
        o.terms = o.terms or t.terms_text()
        o.po_type_version = t.version
    _po_defaults0(o, request)


def po_saver2(o, request, creating, old):
    t = o.po_type if o.po_type_id else None
    if creating and t is not None and not o.number:
        o.number = app.next_number(f'order-{t.code}', t.prefix or t.code, on=o)
    o = _po_saver0(o, request, creating, old)
    if creating and t is not None and t.lines and not o.lines.exists():
        from ZeoMasters.models import Product
        for x in t.lines:
            p = Product.objects.filter(pk=x.get('product')).first() if str(x.get('product') or '').isdigit() else None
            if p is None and not x.get('description'):
                continue
            ln = OrderLine(order=o, product=p, description=x.get('description') or '', qty=Decimal(str(x.get('qty') or 1)))
            S.price_line(ln)
            ln.save()
        S.totals(o)
    return o


ro.defaults, ro.saver = po_defaults2, po_saver2
app.option('purchase-types', lambda: PurchaseType.objects.filter(is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'), PurchaseType)

app.features += [
    _F('po_types', 'Purchase types and templates', 'Procurement', 'Types of purchase orders with their number prefix and template: warehouse, buyer, payment term, '
       'Incoterm, delivery, warranty, penalty and inspection terms and preset lines; versions kept.', regs=('potype',), fields={'order': ('po_type', 'po_type_version')},
       in_use=lambda: PurchaseType.objects.count()),
    _F('receive_steps', 'Receiving in steps', 'Receiving', 'Receive, then the quality check (accepted into stock, rejected noted), then the put-away.',
       settings=('receive_steps',), in_use=lambda: Receipt.objects.exclude(status='done').count() + int(S.settings().receive_steps != '1')),
    _F('asn', 'Shipping notices', 'Receiving', "The supplier's advance shipping notices; receiving from one fills the quantities.", regs=('asn',), in_use=lambda: Asn.objects.count()),
    _F('shipments', 'Import shipments', 'Imports', 'Containers and waybills with several orders, customs clearance, the landed cost estimated at receipt and settled by the bills.',
       regs=('shipment',), fields={'order': ('shipment',)}, in_use=lambda: Shipment.objects.count()),
    _F('bill_control', 'Bill holds, disputes and price variances', 'Billing', 'The same supplier invoice refused twice; bills on hold or disputed left out of payment runs; '
       'GRNI cleared at the order price and the difference to the price variance account.', fields={'bill': ('status', 'hold_reason', 'variance')},
       settings=('variance_account',), in_use=lambda: Bill.objects.exclude(status='open').count()),
    _F('retentions', 'Retentions', 'Billing', 'A % held from each bill on the retentions payable account and released later.',
       fields={'order': ('retention_pct', 'retention_held', 'retention_released'), 'bill': ('retention',)}, settings=('retention_account',),
       in_use=lambda: Order.objects.filter(retention_pct__gt=0).count()),
    _F('payment_runs', 'Payment runs', 'Money', 'The bills due paid together from a bank account with one payment per supplier and the bank file.', regs=('payrun',),
       in_use=lambda: PaymentRun.objects.count()),
    _F('reverse_charge', 'Reverse charge on imports', 'Billing', 'Lines from a supplier outside the UAE get the reverse charge: RC for services, IM for goods.', in_use=lambda: 0),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# ------------------------------------------------------------------ v1.95.0 (#238, #239) Print as… and E-mail with a template
from ZeoMasters import docout as _DO   # noqa: E402
_DO.add_actions(app, 'order', 'pur_order', BUY)
_DO.add_actions(app, 'rfq', 'pur_rfq', BUY)


# ------------------------------------------------------------------ v1.96.0 (#241) invoices sent through the supplier portal; the supplier's confirmation
from ZeoMasters.models import PortalUpload   # noqa: E402


def a_pu_enter(o, request, f):
    po = Order.objects.filter(number=o.order_number, supplier=o.partner).first()
    if po is None:
        raise AppError(f'Purchase order {o.order_number} is not there any more.')
    b = run(lambda: S.bill(po, o.reference, None, on=o.date, user=request.user))
    o.status, o.answer = 'entered', f'Bill entered on {po.number}'
    o.save(update_fields=['status', 'answer'])
    app.event('order', po.pk, f'Bill {o.reference} entered from the supplier portal', request.user)
    return {'message': f'Bill {o.reference} entered on {po.number} ({getattr(b, "total", "")}).', 'open': f'r/order/{po.pk}'}


def a_pu_reject(o, request, f):
    o.status, o.answer = 'rejected', (f.s('answer') or 'Rejected')[:255]
    o.save(update_fields=['status', 'answer'])
    return {'message': 'Rejected – the supplier sees the answer in the portal.'}


def a_pu_file(o, request, f):
    from django.http import FileResponse
    if not o.file:
        raise AppError('No file was sent with this invoice.')
    return FileResponse(o.file.open('rb'), as_attachment=True, filename=o.file.name.rsplit('/', 1)[-1])


def pu_extra(o, request):
    po = Order.objects.filter(number=o.order_number, supplier=o.partner).first()
    if po is None:
        return {'warnings': [f'Purchase order {o.order_number} is not found.']}
    rows, problems = S.match(po, [{'line': ln.pk, 'qty': str(max(Decimal(0), (ln.received if S.policy(po) != 'ordered' else ln.qty) - ln.billed_qty)), 'price': str(ln.price)}
                                  for ln in po.lines.all() if ((ln.received if S.policy(po) != 'ordered' else ln.qty) - ln.billed_qty) > 0]) if po.lines.exists() else ([], [])
    return {'totals': {'order_total': money(po.total), 'billed_so_far': money(po.billed), 'invoice_total': money(o.amount)},
            'warnings': problems + ([f'The invoice total {o.amount:,.2f} is not what is still to bill on the order.'] if not rows else [])}


R(Reg('portal_invoice', PortalUpload, 'Invoice from the supplier portal', 'Invoices from the supplier portal', 'Purchase',
      cols=('partner', 'order_number', 'reference', 'date', 'amount', 'status', 'created_at'), form=(), manage=AP, view=VIEW, create='none',
      search=('reference', 'order_number', 'partner__name'), filters=('status', 'partner'), title='reference', subtitle='partner', extra=pu_extra,
      info=('note', 'answer'), files=False,
      actions=[Act('file', 'The invoice (PDF)', a_pu_file, lambda o, r: bool(o.file)),
               Act('enter', 'Enter the bill', a_pu_enter, lambda o, r: o.status == 'new' and app.any(r, *AP), style='primary',
                   confirm='The bill is entered on the purchase order with the three-way match (ordered, received, billed).'),
               Act('reject', 'Reject', a_pu_reject, lambda o, r: o.status == 'new' and app.any(r, *AP), style='danger',
                   fields=(('answer', 'Answer to the supplier', 'text', True),))],
      help='Invoices suppliers sent through the supplier portal with the PDF: entered as the bill of the purchase order (three-way match) or rejected with '
           'an answer the supplier sees.'))
ro = app.regs['order']
ro.info = tuple(ro.info) + ('supplier_ack', 'supplier_promise', 'supplier_note')


# ------------------------------------------------------------------ v1.96.0 international options (#247): punch-out, vendor-managed inventory, EDI
from . import intl as PI   # noqa: E402
from .models import EdiMessage, EdiPartner, PunchoutCatalog, VmiAgreement   # noqa: E402


def _prun(fn):
    try:
        return fn()
    except PI.PurIntlError as e:
        raise AppError(e.message, e.field)


def a_po_start(o, request, f):
    from django.conf import settings as dj_settings
    ret = (getattr(dj_settings, 'ZEO_APP_URL', '') or '').rstrip('/') + f'/zeo-purchase/api/punchout/return/{o.pk}/'
    cookie, url = _prun(lambda: PI.start(o, request.user, ret))
    return {'message': f'Open the supplier\'s catalogue: {url} – the cart comes back as a draft purchase order.', 'open_url': url}


def a_po_cart(o, request, f):
    po, unknown = _prun(lambda: PI.cart_to_po(o, f.s('cxml'), request.user))
    return {'message': f'Draft purchase order with {po.lines.count()} line(s) from the cart' + (f'; not found by code: {", ".join(unknown)}' if unknown else '.'),
            'open': f'r/order/{po.pk}'}


def a_po_secret(o, request, f):
    from AISettings.service import encrypt_key
    o.secret_enc = encrypt_key(f.s('secret'))
    o.save(update_fields=['secret_enc'])
    return {'message': 'The shared secret is saved (encrypted).'}


def punchout_check(o, request, old):
    # v1.101.2 the catalogue address is a web address
    if o.url and not o.url.lower().startswith(('http://', 'https://')):
        raise AppError('The catalogue address is a web address (https://…).', 'url')


R(Reg('punchout', PunchoutCatalog, 'Punch-out catalogue', 'Punch-out catalogues', 'Setup', cols=('name', 'supplier', 'url', 'is_active'), check=punchout_check,
      form=('name', 'supplier', 'url', 'from_domain', 'from_identity', 'to_identity', 'is_active'), manage=MGR, view=ALL, search=('name', 'supplier__name'),
      filters=('is_active',), title='name', subtitle='supplier', files=False,
      actions=[Act('secret', 'Shared secret', a_po_secret, lambda o, r: app.any(r, *MGR), fields=(('secret', 'Shared secret', 'password', True),)),
               Act('start', 'Open the catalogue', a_po_start, lambda o, r: o.is_active and app.any(r, *BUY), style='primary'),
               Act('cart', 'Bring the cart', a_po_cart, lambda o, r: o.is_active and app.any(r, *BUY), fields=(('cxml', 'The cart (cXML PunchOutOrderMessage)', 'textarea', True),))],
      help='Shop in the supplier\'s own web catalogue (cXML punch-out): the cart comes back as a draft purchase order with the supplier\'s prices.'))


def vmi_extra(o, request):
    rows = [{'item': r['item'], 'on_hand': float(r['on_hand']), 'on_order': float(r['on_order']), 'min': float(r['min']), 'max': float(r['max']), 'to_send': float(r['to_send'])}
            for r in PI.vmi_view(o)]
    return {'tables': [tbl('Stock of the agreement', [('item', 'Item', 'text'), ('on_hand', 'On hand', 'number'), ('on_order', 'On order', 'number'),
                                                       ('min', 'Minimum', 'number'), ('max', 'Maximum', 'number'), ('to_send', 'To send', 'number')], rows)]}


def a_vmi(o, request, f):
    po = _prun(lambda: PI.vmi_propose(o, request.user))
    return {'message': f'Replenishment purchase order ({po.get_status_display().lower()}) with {po.lines.count()} line(s).', 'open': f'r/order/{po.pk}'}


R(Reg('vmi', VmiAgreement, 'Vendor-managed stock', 'Vendor-managed inventory', 'Setup', cols=('supplier', 'warehouse', 'auto_approve', 'last_proposal', 'is_active'),
      form=('supplier', 'warehouse', 'items', 'auto_approve', 'is_active'), manage=MGR, view=ALL, search=('supplier__name',), filters=('is_active',), title='supplier',
      subtitle='warehouse', extra=vmi_extra, files=False,
      actions=[Act('propose', 'Replenish now', a_vmi, lambda o, r: o.is_active and app.any(r, *BUY), style='primary')],
      help='The supplier keeps our stock of its items between a minimum and a maximum: it sees the stock in the trade portal and sends its replenishment, '
           'which becomes a purchase order (approved at once when the agreement says so).'))


def a_edi_send(o, request, f):
    ep = EdiPartner.objects.filter(partner=o.supplier, is_active=True).first()
    if ep is None:
        raise AppError(f'{o.supplier} has no EDI set-up (Purchase › Setup › EDI partners).')
    text = PI.x12_850(o, ep) if ep.standard == 'x12' else PI.edifact_orders(o, ep)
    import base64 as _b
    return {'message': f'EDI {"850" if ep.standard == "x12" else "ORDERS"} made for {o.number}.',
            'download': {'name': f'{o.number}.edi', 'mime': 'application/edi-x12' if ep.standard == 'x12' else 'application/edifact', 'data': _b.b64encode(text.encode()).decode()}}


def a_edi_in(o, request, f):
    text = f.s('message')
    kind, note = _prun(lambda: PI.x12_in(o, text, request.user) if o.standard == 'x12' else PI.edifact_in(o, text))
    return {'message': f'{kind}: {note}'}


_rpo = app.regs['order']
_rpo.actions = list(_rpo.actions) + [Act('edi', 'EDI order (850 / ORDERS)', a_edi_send, lambda o, r: o.status in ('approved', 'sent') and app.any(r, *BUY)
                                         and EdiPartner.objects.filter(partner=o.supplier, is_active=True).exists())]
R(Reg('edipartner', EdiPartner, 'EDI partner', 'EDI partners', 'Setup', cols=('partner', 'standard', 'our_id', 'their_id', 'control', 'is_active'),
      form=('partner', 'standard', 'our_id', 'their_id', 'qualifier', 'is_active'), manage=MGR, view=ALL, search=('partner__name', 'their_id'), filters=('standard', 'is_active'),
      title='partner', files=False, children=(('Messages', 'edimsg', 'partner'),),
      actions=[Act('read', 'Read a message', a_edi_in, lambda o, r: app.any(r, *BUY), style='primary',
                   fields=(('message', 'The message (X12 855 / 856 / 810 / 850 or EDIFACT ORDRSP / INVOIC)', 'textarea', True),))],
      help='Suppliers and customers who trade by EDI: purchase orders go out as X12 850 or EDIFACT ORDERS; acknowledgements, ship notices and invoices come in, '
           'and a customer\'s 850 becomes a sales quotation.'))
R(Reg('edimsg', EdiMessage, 'EDI message', 'EDI messages', 'Setup', cols=('created_at', 'partner', 'direction', 'kind', 'reference', 'status', 'note'), form=(),
      manage=MGR, view=ALL, create='none', child_of='partner', search=('reference', 'kind'), filters=('direction', 'kind', 'status'), title='kind', files=False))
app.features += [
    _F('punchout', 'Punch-out catalogues', 'Buying', 'Shop in the supplier\'s web catalogue (cXML); the cart comes back as a purchase order.', regs=('punchout',),
       in_use=lambda: PunchoutCatalog.objects.count()),
    _F('vmi', 'Vendor-managed inventory', 'Buying', 'The supplier keeps our stock between a minimum and a maximum through the trade portal.', regs=('vmi',),
       in_use=lambda: VmiAgreement.objects.count()),
    _F('edi', 'EDI (X12 / EDIFACT)', 'Buying', 'Orders, acknowledgements, ship notices and invoices by EDI with suppliers and customers.', regs=('edipartner', 'edimsg'),
       in_use=lambda: EdiPartner.objects.count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# ------------------------------------------------------------------ v1.101.2 a simple start (keep this block last)
# A new company sees purchase orders, receipts, bills and payment terms. Bill-from / pay-to another company, drop-ship to a site, the billing
# rule per order, split payment terms and invoices from the supplier portal are features (Settings › Features); a company that already uses
# one keeps it.
from django.db.models import F as _Fx   # noqa: E402

from zeo.appkit.features import Feature as _F2, counts as _counts   # noqa: E402

app.features += [
    _F2('pay_to', 'Bill from / pay to another company', 'Billing', 'The bill comes from, and is paid to, a company other than the supplier '
        '(a distributor, a factoring company).', fields={'order': ('pay_to',)},
        in_use=_counts(lambda: Order.objects.exclude(pay_to__isnull=True).exclude(pay_to=_Fx('supplier')).count())),
    _F2('drop_ship', 'Deliver to a site', 'Receiving', 'The supplier delivers to a site or to the customer instead of our warehouse.',
        fields={'order': ('ship_to_kind', 'ship_to_site')}, in_use=_counts(lambda: Order.objects.exclude(ship_to_kind='warehouse').count())),
    _F2('bill_rule', 'Billing rule per order', 'Billing', 'Choose on each order whether what is ordered or what is received is billed. '
        'Off: the rule of Settings for every order.', fields={'order': ('bill_policy',)}, in_use=_counts(lambda: Order.objects.exclude(bill_policy='').count())),
    _F2('split_terms', 'Split payment terms and early-payment discount', 'Billing', 'A term in instalments and a discount when paid early. '
        'Off: a term is a number of days.', regs=('term_line',), fields={'payment_term': ('instalments', 'discount_pct', 'discount_days')},
        in_use=_counts(lambda: _PT.objects.filter(discount_pct__gt=0).count(), lambda: Order.objects.filter(payment_term__instalments__gt=1).count())),
    _F2('supplier_portal', 'Invoices from the supplier portal', 'Billing', 'Suppliers upload their invoices in the portal; the buyer checks and turns them '
        'into bills.', regs=('portal_invoice',), in_use=_counts(PortalUpload)),
]
app.features += [   # v1.106.17 (QA 3/16 – scan → Document Center → bill → approval)
    _F2('invoice_approval', "Bills wait for their invoice's approval", 'Control', 'A supplier invoice in the folder of its bill in the Document Center '
        '(scanned with Document Capture, or added there) sent for approval holds the bill: no payment run or payment in Accounting until the '
        'approver approves it, then the bill is released. Returned or rejected: it stays held with the reason.', in_use=lambda: 0),
]
DC_HOLD = 'Document Center: '


def _invoice_approval(bill_id, event, doc, note=''):
    """v1.106.17 the bill follows the approval of its invoice in the Document Center (feature invoice_approval)"""
    from zeo.appkit.features import state as _fstate
    if not _fstate(app).get('invoice_approval'):
        return
    b = Bill.objects.filter(pk=bill_id).first()
    if b is None or b.kind != 'bill':
        return
    ours = b.status == 'hold' and (b.hold_reason or '').startswith(DC_HOLD)
    if event == 'submitted':
        if (b.status == 'open' and not (b.total and b.paid and b.paid >= b.total)) or ours:
            b.status, b.hold_reason = 'hold', f'{DC_HOLD}waiting for the approval of {doc.number}'[:200]
            b.save(update_fields=['status', 'hold_reason'])
            app.event('bill', b.pk, f'Held – invoice {doc.number} sent for approval in the Document Center', None)
    elif event == 'approved':
        if ours:
            S.release_bill(b)
            app.event('bill', b.pk, f'Released – invoice {doc.number} approved in the Document Center', None)
    elif event in ('returned', 'rejected') and ours:
        b.hold_reason = f'{DC_HOLD}{doc.number} {event} – {note}'[:200]
        b.save(update_fields=['hold_reason'])
        app.event('bill', b.pk, f'Still held – invoice {doc.number} {event}: {note}', None)


try:
    from ZeoDocs.approval_hooks import on_approval as _on_approval
    _on_approval('k:purchase:bill', _invoice_approval)
except ImportError:   # noqa: BLE001 – without the Document Center
    pass

for _f in app.features:
    if _f.key == 'requests':
        _f.settings = tuple(_f.settings) + ('request_approval',)
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

# ------------------------------------------------------------------ v1.105.3 guided workflows (the status moved only by typing it in the form)
from zeo.appkit.flows import step as _st, steps as _steps   # noqa: E402
_steps(app, 'asn', [
    _st('cancel', 'Cancel', 'cancelled', ('expected',), style='danger'),
])


from . import app3  # noqa: E402,F401  v1.105.4 advances, e-invoices received, RFQ links, chasing, letters of credit, WhatsApp


# v1.106.6 a supplier bill made in Accounting follows its payments there (paid / fully paid on)
from django.db import transaction as _tx   # noqa: E402
from django.db.models.signals import post_save as _post_save   # noqa: E402


def _ledger_doc_saved(sender, instance, update_fields=None, **kw):
    if update_fields is not None and not ({'balance', 'status'} & set(update_fields)):
        return
    if getattr(instance, 'kind', '') not in ('bill', 'debit'):
        return
    try:
        with _tx.atomic():
            S.bill_paid_from(instance)
    except Exception:   # noqa: BLE001 – Purchase not in this company: nothing to follow
        pass


_post_save.connect(_ledger_doc_saved, sender='ZeoLedger.Document', dispatch_uid='zeo_purchase_bill_paid')
