"""ZEO Sales on the app kit (v1.77.0): quotations and sales orders (also from CRM), prices from the price books and the price rules, credit
control and approvals, deliveries through Inventory (partial, backorders), invoices and down payments through Accounting, returns, sales
teams and commissions."""
from decimal import Decimal

from django.db.models import F, Q, Sum

from zeo.appkit.engine import Act, App, AppError, Reg, d, in_branches, line_map, store_staff, today

from . import services as S
from .models import ROLES, Commission, Delivery, DiscountRule, Invoice, Order, OrderLine, Return, SalesEvent, SalesFile, SalesSequence, SalesSettings, Team
from .models import CommissionPlan, CommissionStatement, CustomerSalesperson, Salesperson, SalesTarget   # v1.89.0 (#199)
from .models import CreditRequest   # v1.89.0 (#197)
from .models import TaxInvoice, TaxInvoiceLine   # v1.89.0 (#192)
from . import credit as CR
from . import commission as CM
from .packs import PACKS

PAGE = '/main-sidebar/zeo-sales/'

app = App(
    label='ZeoSales', slug='zeo-sales', title='Sales', settings_model=SalesSettings, sequence_model=SalesSequence, event_model=SalesEvent,
    file_model=SalesFile, roles=ROLES, role_prefix='sal_', manager_role='sal_manager', packs=PACKS,
    pack_labels={k: v['label'] for k, v in PACKS.items()}, pack_descriptions={k: v['description'] for k, v in PACKS.items()},
    industry_from_company={'RET': 'trading', 'TRD': 'trading', 'MFG': 'trading'}, pack_models={'team': (Team, 'name'), 'rule': (DiscountRule, 'name')},
    links=(('ZeoInventory', 'Inventory', 'Deliveries and returns move the stock (delivery and customer return documents).'),
           ('ZeoLedger', 'Accounting', 'Invoices, down payments and credit notes are made in Accounting; credit control reads the customer balance.'),
           ('ZeoCRM', 'CRM', 'A CRM quotation or sales order becomes a Sales order.')),
    page=PAGE,
)
app.settings_fields = ('currency', 'invoice_policy', 'credit_control', 'overdue_days', 'quote_days', 'approve_discount', 'approve_amount', 'default_warehouse',
                       'commission_on', 'min_margin', 'allow_merge_quotes', 'allow_combine_delivery',
                       'credit_level2_pct', 'credit_level2_amount', 'credit_pdc_reduces', 'credit_auto_hold_days', 'credit_limit_approval',   # v1.89.0 (#197)
                       'approve_longer_term',   # v1.89.0 (#198)
                       'invoices_in',   # v1.89.0 (#192)
                       'bill_to_owes')   # v1.89.0 (#196)


def settings_check(s, request):
    """v1.89.0 (#192) one numbering series per company: where invoices are made changes only when no invoice of this year was made elsewhere"""
    old = SalesSettings.objects.filter(pk=s.pk).first()
    if old is None or old.invoices_in == s.invoices_in:
        return
    y = today().year
    other = Invoice.objects.filter(date__year=y).exclude(made_in=s.invoices_in)
    if other.exists():
        raise AppError(f'{other.count()} invoice(s) of {y} were made in {dict(SalesSettings._meta.get_field("invoices_in").choices).get(old.invoices_in)} – '
                       'change where invoices are made at the start of a year, so the company keeps one numbering series.', 'invoices_in')
    if s.invoices_in == 'connected':
        from ZeoAccounting.trade_billing import connected_ok
        if not connected_ok():
            raise AppError('Connect Odoo or Zoho Books first (Accounting integration › Settings).', 'invoices_in')


app.settings_check = settings_check   # v1.82.0 the two switches of combining documents

MGR = ('sal_manager',)
USERS = ('sal_manager', 'sal_user')
BILL = ('sal_manager', 'sal_billing')
VIEW = ('sal_user', 'sal_billing', 'sal_viewer')
ALL = ('sal_manager', 'sal_user', 'sal_billing', 'sal_viewer')


def run(fn):
    try:
        return fn()
    except S.SalesError as e:
        raise AppError(e.message, e.field)


def _doc_link(x):
    """v1.107.10 the page of the invoice made from an order (the Accounting document, or the ZEO Sales tax invoice) – opened from the order"""
    if not x.doc_id:
        return ''
    return {'ledger': f'/main-sidebar/zeo-ledger/r/doc/{x.doc_id}', 'export': f'/main-sidebar/zeo-sales/r/tax_invoice/{x.doc_id}'}.get(x.made_in, '')


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols], 'rows': rows}


def money(x):
    return float(x or 0)


try:
    from ZeoInventory.models import Warehouse as _Wh
    app.option('warehouses', lambda: _Wh.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), _Wh)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoMasters.models import PaymentTerm as _PT, PriceBook as _PB, Product as _Product, ProductCategory as _Cat, UOM as _UOM
    app.option('units', lambda: _UOM.objects.filter(is_active=True), lambda x: f'{x.code} – {x.name}', ('code', 'name'), _UOM)   # v1.93.1: the line's unit picker was empty
    app.option('items', lambda: _Product.objects.filter(is_active=True, is_sold=True), lambda x: f'{x.number} {x.name}' + (f' · {x.code}' if x.code and x.code != x.number else ''), ('number', 'name', 'code', 'barcode'), _Product)   # v1.107.2 (G14)
    app.option('price-books', lambda: _PB.objects.filter(is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'), _PB)
    app.option('payment-terms', lambda: _PT.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), _PT)
    app.option('categories', lambda: _Cat.objects.all(), lambda x: x.name, ('name', 'code'), _Cat)
except Exception:   # noqa: BLE001
    pass
try:
    from EmpManagement.models import emp_master as _E
    app.option('employees', lambda: _E.objects.filter(is_active=True), lambda x: f'{x.emp_code} {x.emp_first_name} {x.emp_last_name or ""}'.strip(),
               ('emp_code', 'emp_first_name', 'emp_last_name'), _E)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoCRM.models import Quotation as _CQ, SalesOrder as _CS
    app.option('crm-quotes', lambda: _CQ.objects.filter(status__in=('accepted', 'sent', 'approved')), lambda x: f'{x.number} {x.account or ""}', ('number',), _CQ)
    app.option('crm-orders', lambda: _CS.objects.exclude(status__in=('cancelled', 'closed')), lambda x: f'{x.number} {x.account or ""}', ('number',), _CS)
except Exception:   # noqa: BLE001
    pass
try:   # v1.93.0 (#165) the project of an order / document
    from ProjectManagement.models import Project as _Pj
    app.option('projects', lambda: _Pj.objects.filter(is_active=True).exclude(status__in=('completed', 'cancelled', 'closed')), lambda x: x.title, ('title',), _Pj)
except Exception:   # noqa: BLE001
    pass
app.option('teams', lambda: Team.objects.filter(is_active=True), lambda x: x.name, ('name',), Team)
app.option('sellers', lambda: Salesperson.objects.filter(is_active=True), lambda x: x.name, ('name',))   # v1.95.0 (#237) the shares table
app.option('orders', lambda: Order.objects.exclude(status__in=('quote', 'sent', 'lost', 'cancelled')), lambda x: f'{x.number} {x.partner}', ('number', 'reference', 'partner__name'), Order)
app.provide('sales.orders', lambda: Order.objects.all(), lambda x: f'{x.number or x.quote_number} {x.partner}', ('number', 'quote_number'))


# ------------------------------------------------------------------ orders
def order_defaults(o, request):
    st = S.settings()
    if not o.date:
        o.date = today()
    if not o.valid_until:
        from datetime import timedelta
        o.valid_until = o.date + timedelta(days=st.quote_days or 30)
    if not o.warehouse_id and st.default_warehouse_id:
        o.warehouse_id = st.default_warehouse_id
    if not o.warehouse_id:   # v1.106.9: the branch's own warehouse
        o.warehouse_id = S.branch_warehouse(o.branch_id)
    if o.partner_id:
        p = o.partner
        if not o.payment_term_id and p.payment_term_id:
            o.payment_term_id = p.payment_term_id
        if not o.price_book_id and p.price_book_id:
            o.price_book_id = p.price_book_id
        if not o.currency and p.currency and p.currency.upper() != st.currency.upper():
            o.currency = p.currency.upper()
        if not o.currency and S.ledger_on():   # v1.83.2.4 the partner's currency kept in Accounting
            rule = S.call('ZeoLedger', 'partner_currency', partner_id=o.partner_id)
            if rule and rule['currency'] != st.currency.upper():
                o.currency = rule['currency']
    if not o.seller_id and o.partner_id:   # v1.89.0 (#199) the customer's default salesperson
        o.seller = CM.default_seller(o.partner_id)
    if o.seller_id and o.seller.kind == 'employee' and not o.salesperson_id:
        o.salesperson_id = o.seller.employee_id
    if not o.salesperson_id and not o.seller_id:
        e = app.my_emp(request)
        if e is not None:
            o.salesperson = e
    o.created_by = o.created_by or request.user


def order_check(o, request, old):
    if old is not None and old.status not in ('quote', 'sent', 'approval', 'hold'):
        raise AppError('A confirmed order is not changed – cancel what is left, or return.')
    if o.partner_id and getattr(o.partner, 'status', 'active') == 'blocked':
        raise AppError(f'{o.partner} is blocked: {o.partner.blocked_reason or "see the partner"}.', 'partner')
    if o.date and o.valid_until and o.valid_until < o.date:   # v1.106.13 (QA 4/16) a quotation that ended before it was made
        raise AppError('Valid until is before the date of the quotation.', 'valid_until')
    if o.partner_id:   # v1.89.0 (#196) Bill to / Ship to and their copies
        if old is not None and old.partner_id != o.partner_id:   # another customer: its own addresses
            o.bill_to = o.bill_to_addr = o.ship_to_addr = None
        run(lambda: S.fill_addresses(o))
    if getattr(o, 'shares', None):   # v1.95.0 (#237) up to 4 more salespeople with their %
        from . import commission as CM
        run(lambda: CM.check_shares(o))
    if o.partner_id and S.ledger_on():   # v1.83.2.4 the currencies the partner deals in (Accounting › Customers' and suppliers' currencies)
        pb = S.call('ZeoLedger', 'currency_check', partner_id=o.partner_id, currency=o.currency or '')
        if pb:
            raise AppError(pb, 'currency')


def order_saver(o, request, creating, old):
    if not o.quote_number:
        o.quote_number = app.next_number('quote', 'SQ', on=o.date)   # v1.106.16 (K2) numbered by the document date
    o.save()
    S.totals(o)
    return o


def order_extra(o, request):
    out = {'totals': {'subtotal': money(o.net), 'tax': money(o.vat), 'currency': o.currency or S.settings().currency,   # v1.78.0 the keys of the Totals card
                      'net': money(o.net), 'vat': money(o.vat), 'total': money(o.total), 'cost': money(o.cost), 'margin': money(o.margin),
                      'margin_pct': round(float(o.margin / o.net * 100), 1) if o.net else None, 'invoiced': money(o.invoiced)}}
    warn = []
    if o.status in ('quote', 'sent', 'approval', 'hold'):
        warn += S.credit_problems(o) if S.settings().credit_control != 'off' else []
        mm = S.settings().min_margin
        if mm is not None and o.net and o.margin / o.net * 100 < mm:
            warn.append(f'Margin {o.margin / o.net * 100:.1f} % is below {mm:g} %.')
    if o.hold_reason:
        warn.insert(0, o.hold_reason)
    out['warnings'] = warn
    rows = [{'item': ln.description, 'ordered': float(ln.qty), 'delivered': float(ln.delivered), 'invoiced': float(ln.invoiced_qty), 'returned': float(ln.returned),
             'backorder': float(max(Decimal(0), ln.qty - ln.delivered))} for ln in o.lines.all()]
    if o.merged_into_id:
        warn.insert(0, f'Merged into quotation {o.merged_into.quote_number} – work on that one.')
    out['tables'] = []
    src = list(o.merged_from.all())
    if src:   # v1.82.0 the quotations merged into this one
        out['tables'].append(tbl('Merged quotations', [('number', 'Quotation', 'text'), ('date', 'Date', 'text'), ('reference', 'Customer PO', 'text'), ('total', 'Total', 'number')],
                                 [{'number': x.quote_number, 'date': d(x.date), 'reference': x.reference, 'total': money(x.total)} for x in src]))
    out['tables'] += [tbl('Fulfilment', [('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('delivered', 'Delivered', 'number'), ('invoiced', 'Invoiced', 'number'),
                                        ('returned', 'Returned', 'number'), ('backorder', 'To deliver', 'number')], rows)]
    dv = [{'date': d(x.date), 'number': x.stock_number or '(services)', 'value': money(x.value), 'invoice': x.invoice_number,
           '_to_number': f'/main-sidebar/zeo-inventory/r/doc/{x.stock_doc_id}' if x.stock_doc_id else ''} for x in o.deliveries.all()]
    iv = [{'date': d(x.date), 'number': x.doc_number, 'kind': x.get_kind_display(), 'total': money(x.total), '_to_number': _doc_link(x)} for x in o.invoices.all()]
    if dv:
        out['tables'].append(tbl('Deliveries', [('date', 'Date', 'text'), ('number', 'Delivery', 'text'), ('value', 'Cost of goods', 'number'), ('invoice', 'Invoiced on', 'text')], dv))
    if iv:
        out['tables'].append(tbl('Invoices', [('date', 'Date', 'text'), ('number', 'Invoice', 'text'), ('kind', 'Kind', 'text'), ('total', 'Total', 'number')], iv))
    return out


def a_send(o, request, f):
    o.status = 'sent'
    o.save(update_fields=['status'])
    app.event('order', o.pk, 'Quotation sent', request.user)
    S.crm_sync(o, request.user)   # v1.106.5 the CRM opportunity moves to its proposal stage
    return {'message': f'Quotation {o.quote_number} marked as sent – print it or e-mail it from the record.'}


def a_make_project(o, request, f):   # v1.93.0 (#165)
    from ZeoProjects import erp_links as EL
    try:
        p = EL.make_project(o, request.user)
    except EL.LinkError as e:
        raise AppError(e.message)
    app.event('order', o.pk, f'Project made: {p.title}', request.user)
    if not _feature_on('projects'):   # v1.106.5 the order's Project field shows from now on
        try:
            from zeo.appkit import features as FT
            FT.save(app, {'projects': True}, request.user)
        except Exception:   # noqa: BLE001
            pass
    return {'message': f'Project "{p.title}" made – contract value {o.net:,.2f}.'}


def _projects_app():
    try:
        from ZeoApps.services import is_active
        return is_active('projects')
    except Exception:   # noqa: BLE001
        return False


def _crm_app():   # v1.106.5
    try:
        from ZeoApps.services import is_active
        return is_active('crm')
    except Exception:   # noqa: BLE001
        return False


def a_confirm(o, request, f):
    mgr = app.any(request, *MGR)
    run(lambda: S.confirm(o, request.user, manager=mgr, reason=f.s('credit_reason')))
    app.event('order', o.pk, f'Status: {o.get_status_display()}' + (f' – {o.hold_reason}' if o.hold_reason else ''), request.user)
    if o.status == 'credit':   # v1.89.0 (#197)
        return {'message': f'{o.hold_reason} – the approvers were told.'}
    if o.status == 'approval':
        return {'message': f'{o.hold_reason} – sent to the sales manager.'}
    if o.status == 'hold':
        return {'message': f'On credit hold: {o.hold_reason}'}
    return {'message': f'Confirmed as sales order {o.number}.' + (f' Note: {o.hold_reason}' if o.hold_reason else '')}


def a_release(o, request, f):
    o.status = 'quote' if o.status == 'approval' else o.status
    run(lambda: S.confirm(o, request.user, manager=True, release=True))
    app.event('order', o.pk, f'Approved / released by the sales manager: {f.s("note")}', request.user)
    return {'message': f'Released: sales order {o.number}.'}


def _qtys(f):
    q = f.j('qtys') if f.has('qtys') else None
    if isinstance(q, list):   # [{line, qty}] as well as {line id: qty}
        q = {str(x.get('line')): x.get('qty') for x in q if isinstance(x, dict)}
    if isinstance(q, dict) and not any(Decimal(str(v or 0)) > 0 for v in q.values()):
        raise AppError('Enter the quantity now on at least one line.', 'qtys')
    return q or None


# v1.106.6 the line tables of the actions (the screen could not take a {line id: qty} text)
def _lf(x):   # (not _f: the name of the feature list further down)
    return float(Decimal(str(x or 0)))


def serial_rows(o):
    return [{'line': ln.pk, 'item': ln.description, 'left': _lf(max(Decimal(0), Decimal(ln.qty) - ln.delivered - S.pending(ln))), 'serials': ''}
            for ln in o.lines.filter(optional=False, is_service=False).select_related('product') if ln.product_id and S._tracked_by_serial(ln.product)]


def dv_serial_rows(dv):
    lines = {ln.pk: ln for ln in dv.order.lines.select_related('product')}
    return [{'line': int(x['line']), 'item': lines[int(x['line'])].description, 'qty': _lf(x['qty']), 'serials': ''} for x in dv.lines or []
            if int(x['line']) in lines and lines[int(x['line'])].product_id and S._tracked_by_serial(lines[int(x['line'])].product)]


def pack_rows(dv):
    names = dict(dv.order.lines.values_list('pk', 'description'))
    packed = {}
    for pk_ in dv.packages.all():
        for x in pk_.lines or []:
            packed[int(x['line'])] = packed.get(int(x['line']), Decimal(0)) + Decimal(str(x['qty']))
    out = []
    for x in dv.lines or []:
        q, p_ = Decimal(str(x['qty'])), packed.get(int(x['line']), Decimal(0))
        out.append({'line': int(x['line']), 'item': names.get(int(x['line']), ''), 'shipped': _lf(q), 'packed': _lf(p_), 'qty': _lf(max(Decimal(0), q - p_))})
    return out


def calloff_rows(o):
    return [{'line': ln.pk, 'item': ln.description, 'ordered': _lf(ln.qty), 'qty': 0} for ln in o.lines.filter(optional=False)]


def consumed_rows(o):
    return [{'line': ln.pk, 'item': ln.description, 'at_customer': _lf(ln.delivered - ln.used - ln.returned), 'qty': 0}
            for ln in o.lines.filter(optional=False) if ln.delivered - ln.used - ln.returned > 0]


SERIAL_COLS = [('item', 'Item', 'ro'), ('left', 'To deliver', 'ro'), ('serials', 'Serial numbers (comma separated)', 'text')]
DV_SERIAL_COLS = [('item', 'Item', 'ro'), ('qty', 'Quantity', 'ro'), ('serials', 'Serial numbers (comma separated)', 'text')]


def _serials(f):
    return line_map(f, 'serials', 'serials', listed=True)


def a_deliver(o, request, f):
    qtys = _qtys(f)
    dv = run(lambda: S.deliver(o, qtys, f.dt('date'), request.user, _serials(f)))
    return {'message': f'Delivered{" – " + dv.stock_number if dv.stock_number else ""}; order {o.get_status_display().lower()}.'}


def a_invoice(o, request, f):
    pct = f.s('down_percent')
    qtys = None if pct else _qtys(f)
    inv = run(lambda: S.invoice(o, f.dt('date'), request.user, Decimal(pct) if pct else None, qtys=qtys))
    return {'message': f'{"Down payment invoice" if inv.kind == "down" else "Invoice"} {inv.doc_number} of {inv.total:,.2f} made in Accounting.'}


# v1.82.0 combining documents: actions on the rows selected in the list (run once with all of them)
def _feature_on(key):
    from zeo.appkit import features as FT
    return FT.on(app, key)


def _combining():
    """the feature (Settings › Features) is on – its two switches count only then"""
    return _feature_on('combining')


def a_merge(objs, request, f):
    n = run(lambda: S.merge_quotes(objs, request.user))
    for o in objs:
        app.event('order', o.pk, f'Merged into quotation {n.quote_number}', request.user)
    app.event('order', n.pk, 'Made by merging ' + ', '.join(o.quote_number for o in objs), request.user)
    return {'message': f'{len(objs)} quotations merged into quotation {n.quote_number} ({n.total:,.2f}).', 'open': f'r/order/{n.pk}'}


def a_deliver_together(objs, request, f):
    dvs = run(lambda: S.deliver_together(objs, f.dt('date'), request.user))
    for dv in dvs:
        app.event('order', dv.order_id, f'Delivered together on {dv.stock_number or "one delivery"}', request.user)
    return {'message': f'{len(dvs)} orders delivered on one delivery note{" " + dvs[0].stock_number if dvs[0].stock_number else ""}.'}


def a_invoice_together(objs, request, f):
    invs = run(lambda: S.invoice_together(objs, f.dt('date'), request.user))
    return {'message': f'One invoice {invs[0].doc_number} of {sum(i.total for i in invs):,.2f} for ' + ', '.join(i.order.number for i in invs) + '.'}


def a_invoice_deliveries(objs, request, f):
    invs = run(lambda: S.invoice_deliveries(objs, f.dt('date'), request.user))
    return {'message': f'One invoice {invs[0].doc_number} of {sum(i.total for i in invs):,.2f} for {len(objs)} deliveries (' + ', '.join(i.order.number for i in invs) + ').'}


def a_credit(o, request, f):
    res = run(lambda: S.credit_note(o, f.n('amount') or 0, f.s('reason'), f.dt('date'), request.user))
    app.event('order', o.pk, f'Credit note {res["number"]} {Decimal(str(res["total"])):,.2f} – {f.s("reason")}', request.user)
    return {'message': f'Credit note {res["number"]} of {Decimal(str(res["total"])):,.2f} made.'}


def a_cancel(o, request, f):
    # v1.106.6 goods delivered and not invoiced: closing dropped them from "To invoice" without a word
    open_ = [(ln, ln.delivered - ln.invoiced_qty - ln.returned) for ln in o.lines.filter(optional=False) if ln.delivered - ln.invoiced_qty - ln.returned > 0]
    if open_ and not f.b('uninvoiced'):
        raise AppError('Delivered and not invoiced: ' + '; '.join(f'{ln.description} {S.num(q)}' for ln, q in open_[:5])
                       + ' – invoice them first, or tick "Close although delivered goods are not invoiced".', 'uninvoiced')
    if open_:
        app.event('order', o.pk, 'Closed with delivered goods not invoiced: ' + '; '.join(f'{ln.description} {S.num(q)}' for ln, q in open_), request.user)
    if o.deliveries.exists() or o.invoices.exists():
        o.status = 'closed'
        msg = 'Closed: what is left is not delivered or invoiced.'
    else:
        o.status = 'cancelled'
        msg = 'Cancelled.'
    o.save(update_fields=['status'])
    app.event('order', o.pk, f'{msg} {f.s("note")}', request.user)
    S.crm_sync(o, request.user)   # v1.106.5
    return {'message': msg}


def a_lost(o, request, f):
    o.status, o.lost_reason = 'lost', f.s('note')[:120]
    o.save(update_fields=['status', 'lost_reason'])
    S.crm_sync(o, request.user, f.s('note'))   # v1.106.5 the CRM opportunity is lost too
    return {'message': 'Quotation lost.'}


def a_copy(o, request, f):
    n = Order.objects.create(partner=o.partner, date=today(), salesperson=o.salesperson, team=o.team, branch=o.branch, warehouse=o.warehouse, price_book=o.price_book,
                             payment_term=o.payment_term, currency=o.currency, emirate=o.emirate, notes=o.notes, terms=o.terms, created_by=request.user,
                             quote_number=app.next_number('quote', 'SQ'))
    for ln in o.lines.all():
        OrderLine.objects.create(order=n, product=ln.product, description=ln.description, qty=ln.qty, price=ln.price, discount=ln.discount, tax_code=ln.tax_code,
                                 net=ln.net, vat=ln.vat, unit_cost=ln.unit_cost, is_service=ln.is_service)
    S.totals(n)
    return {'message': f'Copied as quotation {n.quote_number}.', 'open': f'r/order/{n.pk}'}


def _qn(x):
    x = Decimal(x or 0)
    return int(x) if x == int(x) else float(x)


def return_rows(o):
    """v1.107.10 (manual QA on 1.107.9) the lines that can come back, by item name – the quantity starts at 0"""
    return [{'line': ln.pk, 'item': ln.description, 'delivered': _qn(ln.delivered), 'returned': _qn(ln.returned), 'qty': 0}
            for ln in o.lines.all() if ln.delivered > ln.returned]


RETURN_COLS = [('item', 'Item', 'ro'), ('delivered', 'Delivered', 'ro'), ('returned', 'Returned', 'ro'), ('qty', 'Quantity coming back', 'number')]


def a_return(o, request, f):
    # v1.107.10 (manual QA on 1.107.9): the return was drafted with everything delivered and its lines showed order-line ids without the
    # item – Done right away took back all the goods and credited the whole order. The quantities are now entered by item here; the API
    # without lines keeps the old draft (everything delivered).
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
                raise AppError('Enter the quantities coming back as numbers.', 'lines')
            if ln is None or q <= 0:
                continue
            if q > ln.delivered - ln.returned:
                raise AppError(f'{ln.description}: {_qn(q)} is more than delivered and not yet returned ({_qn(ln.delivered - ln.returned)}).', 'lines')
            rows.append({'line': ln.pk, 'item': ln.description, 'qty': str(q)})
        if not rows:
            raise AppError('Enter the quantity coming back on at least one line.', 'lines')
        msg = 'Return drafted – check it and press Done.'
    else:
        rows = [{'line': ln.pk, 'item': ln.description, 'qty': str(ln.delivered - ln.returned)} for ln in names.values() if ln.delivered > ln.returned]
        msg = 'Return drafted with everything delivered – change the quantities and press Done.'
    rt = Return.objects.create(order=o, date=today(), reason=f.s('note'), lines=rows)
    return {'message': msg, 'open': f'r/return/{rt.pk}'}


def a_from_crm(o, request, f):
    """on the register: a CRM order or quotation → a Sales order (action of any order, as the kit has no register-level action)"""
    from ZeoCRM.models import Quotation as CQ, SalesOrder as CS
    co = CS.objects.filter(pk=f.i('crm_order')).first() if f.i('crm_order') else None
    cq = CQ.objects.filter(pk=f.i('crm_quote')).first() if f.i('crm_quote') else None
    n = run(lambda: S.from_crm(co, cq, request.user))
    return {'message': f'Quotation {n.quote_number} made from CRM {getattr(co or cq, "number", "")}.', 'open': f'r/order/{n.pk}'}


def line_defaults(o, request):
    if o.order_id:
        S.price_line(o)


def line_check(o, request, old):
    if o.order.status not in ('quote', 'sent', 'approval', 'hold'):
        raise AppError('A confirmed order is not changed.')
    if not o.product_id and not o.description:
        raise AppError('Choose the item or describe the line.', 'product')
    # v1.106.17 (QA 4/16): an item row needs a quantity above 0, as in Purchase – a free item is quantity 1 at price 0 or 100 % discount
    if getattr(o, 'row_type', 'item') == 'item' and (o.qty is None or Decimal(str(o.qty)) <= 0):
        raise AppError('Enter the quantity.', 'qty')
    if old is not None and (old.qty != o.qty or old.product_id != o.product_id):
        if old.price == o.price:
            o.price = 0
        if old.discount == o.discount and o.rule_id:
            o.discount, o.rule = 0, None
    if o.tax_code and not S.tax_known(o.tax_code):
        raise AppError(f'VAT code "{o.tax_code}" does not exist – choose one of Accounting › Tax codes.', 'tax_code')
    S.price_line(o)


def line_saver(o, request, creating, old):
    o.save()
    S.totals(o.order)
    return o


def _qty_text(q):
    t = format(Decimal(q), 'f')
    return t.rstrip('0').rstrip('.') if '.' in t else t


def ret_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('A done return is not changed.')
    if not o.date:
        o.date = today()
    if o.order_id:   # v1.106.6 the lines of the order: everything delivered and not returned when none are given; each line named by its item
        names = {ln.pk: ln for ln in o.order.lines.all()}
        rows = [x for x in (o.lines or []) if isinstance(x, dict) and (x.get('line') not in (None, '') or x.get('qty') not in (None, ''))]
        if not rows:
            rows = [{'line': ln.pk, 'qty': _qty_text(ln.delivered - ln.returned)} for ln in names.values() if ln.delivered > ln.returned]
        for x in rows:
            if x.get('line') in (None, ''):   # v1.107.10 a row added by hand has no order line (the lines come from the order)
                raise AppError('The lines come from the order – remove the empty row (set a quantity of 0 for an item not returned).', 'lines')
            try:
                ln = names.get(int(x.get('line')))
            except (TypeError, ValueError):
                ln = None
            try:   # v1.107.10 (QA 12) "40" not "40.0000"
                x['qty'] = _qty_text(Decimal(str(x.get('qty')).replace(',', '').strip()))
            except Exception:   # noqa: BLE001 – not a number: the return's own check says so
                pass
            if ln is None:
                raise AppError(f'Line {x.get("line")} is not a line of order {o.order.number or "(not confirmed yet)"}.', 'lines')   # v1.106.10 fix: a draft order read "order ." 
            x['item'] = ln.description
        o.lines = rows


def a_ret_done(o, request, f):
    run(lambda: S.do_return(o, request.user))
    return {'message': f'Return {o.number} done' + (f'; stock back by {o.stock_number}' if o.stock_number else '') + (f'; credit note {o.credit_number}' if o.credit_number else '') + '.'}


def comm_pay(o, request, f):
    o.status = 'paid'
    o.save(update_fields=['status'])
    return {'message': 'Marked as paid out.'}


# v1.89.0 (#199) statements
def st_make(o, request, f):
    from datetime import date as _d
    m = _d.fromisoformat(str(f.s('month') or today().isoformat())[:7] + '-01')
    made = CM.make_statements(m, request.user, only=o if isinstance(o, (list, tuple)) else None)
    return {'message': f'{len(made)} statement(s) for {m:%m/%Y}.'}


def st_approve(o, request, f):
    CM.approve(o, request.user)
    return {'message': 'Approved – ' + ('a supplier bill ' + o.bill_number + ' is in Accounting.' if o.bill_number else
                                       'payroll pays it with the next payslip (component formula: sales_commission_amount).' if o.salesperson.kind == 'employee' else 'pay the agent.')}


def st_paid(o, request, f):
    CM.mark_paid(o)
    return {'message': 'Marked as paid.'}


def st_recalc(o, request, f):
    CM.recalc(o)
    return {'message': 'Worked out again.'}


def own_orders(qs, request):
    """v1.89.0 (#199) a salesperson who sees only own customers: their customers' orders and their own"""
    v = CM.visible_partner_ids(request.user)
    if v is None:
        # v1.106.9 (bulk test gap 19): a login with only the Salesperson role (no sales manager, billing or viewer role) saw every
        # order of every salesperson. It now sees the orders it made or is the salesperson of; managers, billing and viewers
        # still see all, and "sees only own customers" on the salesperson keeps working as before.
        try:
            if request is not None and app.any(request, 'sal_user') and not app.any(request, 'sal_manager', 'sal_billing', 'sal_viewer') \
                    and not app.is_admin(request):
                me = app.my_emp(request)
                q = Q(created_by=request.user)
                if me is not None:
                    q |= Q(salesperson=me)
                return qs.filter(q)
        except Exception:   # noqa: BLE001
            pass
        return qs
    ids, sp = v
    return qs.filter(Q(partner_id__in=ids) | Q(seller=sp))


# v1.107.14 (manual test on 1.107.13): an Inventory storekeeper / manager may press Deliver (v1.106.13) but could not open the sales
# order ("No pages available for your rights" / "Not found") – the same gap 1.107.13 closed for purchase receipts. The orders that
# are or were to be delivered are now visible to them, read-only apart from Deliver; their lines and the deliveries too.
STORE_SEES = ('confirmed', 'part_delivered', 'delivered', 'invoiced', 'closed')


def store_only(request):
    """v1.107.14 (joined with QA 6/16 on 1.107.13, as Purchase) a user who sees sales orders only as store staff (no sales role, no rights
    on orders): they deliver the goods, they do not get the prices, totals, margins, invoices or the printed order"""
    try:
        return bool(store_staff(request) and not app.is_admin(request) and not app.any(request, *ALL)
                    and not app.regs['order'].model_right(request, 'view'))
    except Exception:   # noqa: BLE001
        return False


def store_q(request, path):
    """v1.107.14 store staff see the orders of the warehouses of their warehouse rights only (Inventory › Warehouses › users; managers,
    accountants and viewers of Inventory: all) – the rule QA 6/16 set for the purchase orders to receive"""
    from ZeoInventory.wh_scope import limited
    ids = limited(request)
    return Q() if ids is None else Q(**{f'{path}_id__in': list(ids)})


PRICE_FIELDS = ('net', 'vat', 'total', 'cost', 'margin', 'invoiced', 'down_payment', 'retention_pct', 'retention_held', 'retention_released',
                'cash_discount_pct', 'split_pct',
                'hold_reason')   # v1.107.15 the credit-hold reason names the customer's overdue amount: the order page shows it without amounts
LINE_PRICE_FIELDS = ('price', 'discount', 'tax_code', 'net', 'vat', 'unit_cost')


R = app.reg
QUOTE_ST = ('quote', 'sent', 'approval', 'hold', 'credit')
R(Reg('order', Order, 'Quotation / order', 'Quotations and orders', 'Sales',
      cols=('number', 'quote_number', 'date', 'partner', 'seller', 'reference', 'total', 'margin', 'invoiced', 'delivery_date', 'status'),
      scope_fn=own_orders,
      form=('partner', 'bill_to', 'bill_to_addr', 'ship_to_addr', 'ship_to_once', 'save_ship_to', 'date', 'valid_until', 'delivery_date', 'seller', 'split_seller', 'split_pct', 'shares', 'salesperson', 'team', 'reference', 'warehouse', 'price_book', 'payment_term', 'currency', 'emirate',
            'invoice_policy', 'branch', 'project', 'notes', 'terms'),
      manage=MGR, view=VIEW, create=USERS, own=(('salesperson', 'emp'), ('created_by', 'user')), own_edit=True,
      public=lambda r: (Q(status__in=STORE_SEES) & store_q(r, 'warehouse')) if store_staff(r) else Q(pk__in=[]),   # v1.107.14 the storekeeper opens the orders to deliver (of their warehouses)
      restricted=PRICE_FIELDS, can_restricted=lambda r, o=None: not store_only(r),   # v1.107.14 no prices for store staff (as Purchase)
      search=('number', 'quote_number', 'reference', 'partner__name'), filters=('status', 'partner', 'salesperson', 'team', 'warehouse', 'branch'),
      title='number', subtitle='partner', defaults=order_defaults, check=order_check, saver=order_saver, extra=order_extra, deletable=True, pdf='Quotation', tables={'shares': [('seller', 'Salesperson', 'opt', 'sellers'), ('pct', 'Share %', 'decimal')]},
      edit_when=lambda o: o.status in QUOTE_ST,
      info=('bill_to_name', 'bill_to_address', 'bill_to_trn', 'ship_to_address', 'cost', 'margin', 'invoiced', 'down_payment', 'hold_reason', 'approved_by', 'confirmed_at', 'crm_quote', 'crm_order', 'lost_reason', 'merged_into'),
      children=(('Lines', 'line', 'order'), ('Returns', 'return', 'order')),
      actions=[Act('send', 'Mark as sent', a_send, lambda o, r: o.status == 'quote' and app.any(r, *USERS)),
               Act('confirm', 'Confirm', a_confirm, lambda o, r: o.status in ('quote', 'sent') and app.any(r, *USERS), style='primary',
                   confirm='The quotation becomes a sales order (credit checked; a big discount or amount goes to the sales manager).',
                   fields=(('credit_reason', 'Reason, if credit approval is needed', 'text', False),)),
               Act('release', 'Approve / release', a_release, lambda o, r: o.status in ('approval', 'hold') and app.any(r, *MGR), style='primary', fields=(('note', 'Note', 'text', False),)),
               Act('deliver', 'Deliver', a_deliver, lambda o, r: o.status in ('confirmed', 'part_delivered') and (app.any(r, *BILL) or store_staff(r)), style='primary',
                   fields=(('date', 'Delivery date (empty: today)', 'date', False), ('qtys', 'Lines to deliver', 'qtylines', False),
                           ('serials', 'Serial numbers (serial-numbered items)', 'json', False)), rows=S.deliver_rows, tables={'serials': (SERIAL_COLS, serial_rows, True)}),
               Act('invoice', 'Invoice', a_invoice, lambda o, r: o.status in ('confirmed', 'part_delivered', 'delivered') and app.any(r, *BILL),
                   fields=(('date', 'Invoice date (empty: today)', 'date', False), ('qtys', 'Lines to invoice', 'qtylines', False),
                           ('down_percent', 'Down payment % (instead of the lines)', 'decimal', False)), rows=S.invoice_rows),
               Act('merge', 'Merge into one order', a_merge, lambda o, r: app.any(r, *USERS), many=True, shown=lambda r: _combining() and S.settings().allow_merge_quotes,
                   confirm='The selected quotations of one customer become one new quotation with all their lines; they are marked "merged".'),
               Act('deliver_together', 'Deliver together', a_deliver_together, lambda o, r: app.any(r, *BILL), many=True,
                   shown=lambda r: _combining() and S.settings().allow_combine_delivery, fields=(('date', 'Delivery date (empty: today)', 'date', False),),
                   confirm='Everything left on the selected orders (one customer, one warehouse) goes on one delivery note.'),
               Act('invoice_together', 'One invoice for the selected orders', a_invoice_together, lambda o, r: app.any(r, *BILL), many=True,
                   fields=(('date', 'Invoice date (empty: today)', 'date', False),),
                   confirm='One invoice in Accounting for everything that can be invoiced on the selected orders of one customer.'),
               Act('return', 'Return', a_return, lambda o, r: o.status in ('part_delivered', 'delivered', 'invoiced', 'closed') and app.any(r, *BILL), fields=(('note', 'Reason', 'text', False), ('lines', 'Lines coming back', 'json', False)),
                   tables={'lines': (RETURN_COLS, return_rows)}, shown=lambda r: _feature_on('returns')),   # v1.82.0 fix: no Return button while Customer returns (Settings › Features) is off
               Act('copy', 'Copy', a_copy, lambda o, r: app.any(r, *USERS)),
               Act('make_project', 'Make project', a_make_project, lambda o, r: not o.project_id and o.status not in ('quote', 'sent', 'approval', 'cancelled', 'lost')
                   and app.any(r, *MGR), shown=lambda r: _feature_on('projects') or _projects_app(),   # v1.106.5 also whenever the Projects app is on
                   confirm='A project is made from the order: the contract value is the order before VAT, the cost budget its planned cost, its milestones the '
                           "order's milestones. Purchase, production and stock made for the order carry the project."),   # v1.93.0 (#165)
               Act('crm', 'Make an order from CRM', a_from_crm, lambda o, r: _crm_app() and not o.crm_order_id and not o.crm_quote_id and app.any(r, *USERS),   # v1.106.5 not on an order that came from CRM
                   fields=(('crm_order', 'CRM sales order', 'opt:crm-orders', False), ('crm_quote', 'CRM quotation', 'opt:crm-quotes', False))),
               Act('lost', 'Lost', a_lost, lambda o, r: o.status in ('quote', 'sent') and app.any(r, *USERS), style='danger', fields=(('note', 'Why', 'text', True),)),
               Act('credit', 'Credit note', a_credit, lambda o, r: o.invoices.filter(kind__in=('invoice', 'milestone', 'recurring')).exists() and app.any(r, *BILL),
                   fields=(('amount', 'Amount before VAT', 'decimal', True), ('reason', 'Reason (price adjustment, allowance, claim …)', 'text', True),
                           ('date', 'Date (empty: today)', 'date', False)),
                   confirm='A credit note against the last invoice of the order, without goods coming back (goods back: a customer return).'),   # v1.106.6
               Act('cancel', 'Cancel / close', a_cancel, lambda o, r: o.status in ('quote', 'sent', 'approval', 'hold', 'confirmed', 'part_delivered', 'delivered') and app.any(r, *MGR),
                   style='danger', fields=(('note', 'Why', 'text', False), ('uninvoiced', 'Close although delivered goods are not invoiced', 'bool', False)))],
      help='A quotation becomes the sales order when it is confirmed; deliver (Inventory) and invoice (Accounting) all of it or part; returns give the stock back and a credit note.'))
R(Reg('line', OrderLine, 'Line', 'Lines', 'Sales', cols=('product', 'description', 'qty', 'uom', 'price', 'discount', 'tax_code', 'net', 'vat', 'delivered', 'invoiced_qty', 'returned', 'origin'),
      form=('order', 'row_type', 'product', 'description', 'qty', 'uom', 'price', 'discount', 'tax_code', 'optional'), manage=MGR, view=VIEW, create=USERS, child_of='order', search=('description', 'product__name'),
      public=lambda r: (Q(order__status__in=STORE_SEES) & store_q(r, 'order__warehouse')) if store_staff(r) else Q(pk__in=[]),   # v1.107.14 the lines of an order to deliver
      restricted=LINE_PRICE_FIELDS, can_restricted=lambda r, o=None: not store_only(r),   # v1.107.14 no prices for store staff
      filters=(), title='description', defaults=line_defaults, check=line_check, saver=line_saver, edit_when=lambda o: o.order.status in QUOTE_ST, files=False, deletable=True,
      info=('rule', 'net', 'vat', 'unit_cost', 'delivered', 'invoiced_qty', 'returned', 'origin')))
R(Reg('return', Return, 'Customer return', 'Customer returns', 'Sales', cols=('number', 'date', 'order', 'reason', 'total', 'stock_number', 'credit_number', 'status'),
      form=('order', 'date', 'reason', 'lines', 'refund', 'restock'), manage=MGR, view=VIEW, create=BILL, search=('number', 'order__number', 'reason'), filters=('status',),
      title='number', subtitle='order', check=ret_check, edit_when=lambda o: o.status == 'draft', info=('stock_number', 'credit_number', 'total'),
      tables={'lines': [('item', 'Item', 'ro'), ('line', 'Order line', 'hidden'), ('qty', 'Quantity', 'decimal')]},   # v1.107.10 the line's id not shown or typed
      actions=[Act('done', 'Done', a_ret_done, lambda o, r: o.status == 'draft' and app.any(r, *BILL), style='primary',
                   confirm='The stock comes back (Inventory) and a credit note is made (Accounting).')],
      help='Goods the customer sends back: back to stock and a credit note against the invoice.'))
R(Reg('delivery', Delivery, 'Delivery', 'Deliveries', 'Sales', cols=('order', 'date', 'stock_number', 'value', 'invoice_number'), form=(), manage=MGR, view=ALL, create='none',
      public=lambda r: store_q(r, 'order__warehouse') if store_staff(r) else Q(pk__in=[]),   # v1.107.14 the storekeeper sees the deliveries made (of their warehouses)
      restricted=('value',), can_restricted=lambda r, o=None: not store_only(r),   # v1.107.14 no cost of goods for store staff
      search=('order__number', 'stock_number', 'invoice_number'), filters=(), title='stock_number', files=False,
      actions=[Act('invoice_deliveries', 'One invoice for the selected deliveries', a_invoice_deliveries, lambda o, r: app.any(r, *BILL), many=True,
                   fields=(('date', 'Invoice date (empty: today)', 'date', False),),
                   confirm='One invoice in Accounting for exactly what the selected deliveries of one customer delivered.')],
      help='Every delivery of an order. Select deliveries of one customer that are not invoiced yet → One invoice for the selected deliveries.'))
def ti_send(o, request, f):   # v1.92.0
    st = run(lambda: S.send_again(o, request.user))
    o.refresh_from_db()
    if st != 'posted':
        raise AppError(f'Not in the accounting app yet ({st}) – see Accounting integration › Journals for the reason; it is also retried every hour.')
    return {'message': f'Sent – number {o.number} in the accounting app.'}


def ti_paid(o, request, f):
    run(lambda: S.record_paid(o, f.s('amount') or None, f.dt('date'), request.user))
    o.refresh_from_db()
    return {'message': f'{o.number}: {o.paid:,.2f} paid' + (' – fully paid.' if o.paid_on else f' – {o.total - o.paid:,.2f} still due.')}


R(Reg('tax_invoice', TaxInvoice, 'Tax invoice (ZEO Sales)', 'Tax invoices (ZEO Sales)', 'Sales',
      cols=('number', 'kind', 'partner', 'date', 'due_date', 'net', 'vat', 'total', 'paid', 'paid_on', 'made_in', 'sync_status', 'journal', 'status'), form=(), manage=MGR, view=ALL,
      actions=[Act('send', 'Send again', ti_send, lambda o, r: o.made_in == 'connected' and o.sync_status in ('failed', 'sending', '') and app.any(r, *BILL), style='primary'),
               Act('paid', 'Record payment', ti_paid, lambda o, r: o.made_in == 'export' and o.kind == 'invoice' and o.status == 'issued' and not o.paid_on and app.any(r, *BILL),
                   fields=(('amount', 'Amount (empty: all that is due)', 'decimal', False), ('date', 'Paid on (empty: today)', 'date', False)))],
      create='none', search=('number', 'partner__name', 'reference'), filters=('kind', 'made_in', 'sync_status', 'partner'), title='number', subtitle='partner', files=True,
      edit_when=lambda o: False,   # v1.92.0 read-only once issued
      pdf='Tax invoice', info=('order', 'original', 'reference', 'emirate', 'payment_term', 'currency'), children=(('Lines', 'tax_invoice_line', 'invoice'),),
      help='Made by ZEO Sales when invoices are not made in ZEO Accounting (Sales set-up › Invoices are made in): printed with ZEO\'s numbering (export) '
           'or sent to Odoo / Zoho Books, which gives the number (connected). Its journal is in Accounting integration › Journals.'))
R(Reg('tax_invoice_line', TaxInvoiceLine, 'Line', 'Lines', 'Sales', cols=('product', 'description', 'qty', 'price', 'discount', 'tax_code', 'vat_rate', 'net', 'vat', 'account_code'),
      form=(), manage=MGR, view=ALL, create='none', child_of='tax_invoice', title='description', files=False, filters=(), search=('description',),
      edit_when=lambda o: False))   # v1.92.0 an issued tax invoice is never changed – a credit note corrects it
R(Reg('invoice', Invoice, 'Sales invoice', 'Sales invoices', 'Sales', cols=('order', 'kind', 'date', 'doc_number', 'total', 'made_in'), form=(), manage=MGR, view=ALL, create='none',
      search=('order__number', 'doc_number'), filters=('kind',), title='doc_number', files=False))
R(Reg('commission', Commission, 'Commission', 'Commissions', 'Sales', cols=('seller', 'kind', 'order', 'date', 'base', 'percent', 'amount', 'status', 'statement', 'note'), form=(),
      manage=MGR, view=('sal_viewer',), own=(('salesperson', 'emp'),), create='none', search=('order__number', 'note'), filters=('status', 'seller', 'kind'), title='order', files=False,
      actions=[Act('pay', 'Paid out', comm_pay, lambda o, r: o.status == 'earned' and app.any(r, *MGR))],
      help='Commission per invoice line by the commission plans; shared and team leader lines; a credit note takes it back; earned when invoiced or when paid (set-up).'))
# v1.89.0 (#199) salespeople, customers' salespeople, plans, targets, statements
R(Reg('salesperson', Salesperson, 'Salesperson / agent', 'Salespeople and agents', 'Setup', cols=('name', 'kind', 'employee', 'partner', 'team', 'territory', 'split_with', 'split_pct', 'own_only', 'is_active'),
      form=('kind', 'employee', 'partner', 'name', 'team', 'territory', 'split_with', 'split_pct', 'own_only', 'is_active'), manage=MGR, view=ALL,
      search=('name', 'employee__emp_first_name', 'partner__name', 'territory'), filters=('kind', 'team', 'is_active'), title='name', deletable=True, files=False,
      children=(('Customers', 'customer_sp', 'salesperson'), ('Targets', 'target', 'salesperson')),
      actions=[Act('statements', 'Make the commission statements', st_make, lambda o, r: app.any(r, *MGR), many=True, style='primary',
                   fields=(('month', 'Month', 'date', True),))],
      help='An employee (paid with payroll) or an external agent (a business partner, paid by a supplier bill); the share with another salesperson (60 / 40).'))
R(Reg('customer_sp', CustomerSalesperson, 'Customer salesperson', 'Customers\' salespeople', 'Setup', cols=('partner', 'salesperson', 'territory'),
      form=('partner', 'salesperson', 'territory'), manage=MGR, view=ALL, search=('partner__name',), filters=('salesperson',), title='partner', child_of='salesperson',
      deletable=True, files=False, help='The default salesperson of a customer – new quotations take it.'))
def commission_plan_check(o, request, old):
    """v1.106.13 (QA 4/16) saved before: a slab of text ("abc" – the commission of every invoice then failed), slabs out of order (the
    calculation reads them from the lowest up), a last slab with an upper limit (sales above it earned nothing), a % above 100"""
    for f_, lab in (('percent', 'Commission %'), ('leader_pct', 'Team leader share'), ('target_bonus_pct', 'Target bonus %'), ('min_margin_pct', 'Minimum margin %')):
        v = getattr(o, f_, None)
        if v is not None and not (Decimal(0) <= Decimal(v) <= 100):
            raise AppError(f'{lab}: 0 to 100.', f_)
    rows = o.slabs or []
    if not isinstance(rows, list):
        raise AppError('Slabs: a list of [up to, %], e.g. [[100000, 2], [null, 3]].', 'slabs')
    last = None
    for i, r in enumerate(rows):
        if not isinstance(r, (list, tuple)) or len(r) != 2:
            raise AppError(f'Slab {i + 1}: give [up to, %], e.g. [100000, 2].', 'slabs')
        up, pct = r
        try:
            pct_ = Decimal(str(pct))
            up_ = None if up in (None, '') else Decimal(str(up))
        except Exception:   # noqa: BLE001
            raise AppError(f'Slab {i + 1}: the amount and the % are numbers.', 'slabs')
        if not (Decimal(0) <= pct_ <= 100):
            raise AppError(f'Slab {i + 1}: the % is 0 to 100.', 'slabs')
        if up_ is None and i != len(rows) - 1:
            raise AppError(f'Slab {i + 1}: only the last slab has no upper limit.', 'slabs')
        if up_ is not None and (up_ <= 0 or (last is not None and up_ <= last)):
            raise AppError(f'Slab {i + 1}: the upper limits go up from slab to slab.', 'slabs')
        last = up_ if up_ is not None else last
    if rows and rows[-1][0] not in (None, ''):
        raise AppError('Slabs: leave the upper limit of the last slab empty – sales above it would earn nothing.', 'slabs')
    for i, t in enumerate(getattr(o, 'tiers', None) or []):
        a, b = (t.get('from'), t.get('rate')) if isinstance(t, dict) else (tuple(t) + (None, None))[:2] if isinstance(t, (list, tuple)) else (None, None)
        try:
            Decimal(str(a)), Decimal(str(b))
        except Exception:   # noqa: BLE001
            raise AppError(f'Achievement tier {i + 1}: give [from %, rate %] as numbers.', 'tiers')


R(Reg('commission_plan', CommissionPlan, 'Commission plan', 'Commission plans', 'Setup',
      cols=('name', 'salesperson', 'team', 'category', 'product', 'basis', 'percent', 'per_unit', 'leader_pct', 'target_bonus_pct', 'cap', 'is_active'),
      form=('name', 'salesperson', 'team', 'category', 'product', 'basis', 'percent', 'slabs', 'per_unit', 'leader_pct', 'target_bonus_pct', 'tiers', 'accelerator', 'cap',
            'discount_above', 'discount_penalty', 'clawback_days', 'no_commission_after_days', 'min_margin_pct', 'below_min_price', 'is_active'), check=commission_plan_check, manage=MGR, view=ALL, search=('name',), filters=('basis', 'team', 'is_active'), title='name', deletable=True, files=False,
      help='Per item, category, salesperson or team (the most specific wins): % of sales or of the margin, slabs on the month\'s sales, an amount per unit, a team leader share, '
           'a bonus when the target is reached; none when paid late or below the minimum price / margin. '
           'On the month (statement): the rate of the achievement tier reached on all the sales, an accelerator above the target, a cap a month; less commission for '
           'discounts above a %; taken back when an invoice is not paid after N days.'))
R(Reg('target', SalesTarget, 'Sales target', 'Sales targets', 'Setup', cols=('salesperson', 'team', 'month', 'amount'), form=('salesperson', 'team', 'month', 'amount'),
      manage=MGR, view=ALL, search=('salesperson__name',), filters=('salesperson', 'team'), title='salesperson', subtitle='month', deletable=True, files=False,
      help='The net sales target of a salesperson or a team for a month (the first day of the month).'))
R(Reg('comm_statement', CommissionStatement, 'Commission statement', 'Commission statements', 'Sales',
      cols=('number', 'salesperson', 'month', 'sales', 'target', 'bonus', 'tier_extra', 'accelerator', 'capped', 'total', 'status', 'bill_number', 'accrual_entry', 'paid_on'),
      form=(), manage=MGR, view=('sal_viewer',), create='none',
      search=('number', 'salesperson__name'), filters=('status', 'salesperson'), title='number', subtitle='salesperson', files=False, children=(('Lines', 'commission', 'statement'),),
      actions=[Act('approve', 'Approve', st_approve, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary',
                   confirm='Approved: an employee\'s commission goes to the next payslip; an agent gets a supplier bill.'),
               Act('recalc', 'Work out again', st_recalc, lambda o, r: o.status == 'draft' and app.any(r, *MGR)),
               Act('paid', 'Mark as paid', st_paid, lambda o, r: o.status == 'approved' and o.salesperson.kind == 'agent' and app.any(r, *MGR))],
      help='The commission of a salesperson for a month (with the target bonus): draft → approved → paid (payroll for employees, a supplier bill for agents).'))
# v1.89.0 (#197) credit approvals
def cr_approve(o, request, f):
    run(lambda: CR.approve(o, request.user, f.s('note')))
    return {'message': f'Approved {o.number}' + (f' – order {o.order.number} confirmed.' if o.kind == 'order' and o.order.number else '.')}


def cr_reject(o, request, f):
    run(lambda: CR.reject(o, request.user, f.s('note')))
    return {'message': f'Rejected {o.number}.'}


def cr_defaults(o, request):
    o.kind = 'limit'
    o.requested_by = o.requested_by or request.user


def cr_check(o, request, old):
    if o.pk is None:
        o.kind, o.status = 'limit', 'pending'
        o.requested_by = request.user
        if not o.number:
            o.number = app.next_number('credit', 'CR', on=o)
    if o.kind == 'limit':
        if o.requested_limit is None and o.temp_limit is None and o.review_date is None and o.grace_days is None:
            raise AppError('Enter the new credit limit, a temporary limit, the review date or the grace days.', 'requested_limit')
        if o.temp_limit is not None and not o.temp_until:
            raise AppError('Until when is the temporary limit?', 'temp_until')
        p = o.partner
        o.limit = p.credit_limit
        o.level = 2


def cr_saver(o, request, creating, old):
    o.save()
    if creating and o.kind == 'limit':
        CR._tell(o, f'Credit limit request {o.number} – {o.partner}', f'{o.partner}: new limit {o.requested_limit or "–"}, temporary {o.temp_limit or "–"} '
                 f'until {o.temp_until or "–"}. {o.reason}', CR.approvers(2))
    return o


R(Reg('credit', CreditRequest, 'Credit approval', 'Credit approvals', 'Sales',
      cols=('number', 'kind', 'partner', 'order', 'stage', 'exposure', 'limit', 'over_amount', 'over_pct', 'overdue_days', 'level', 'status', 'requested_by', 'decided_by'),
      form=('partner', 'requested_limit', 'temp_limit', 'temp_until', 'review_date', 'grace_days', 'reason'), manage=('sal_manager', 'sal_credit'),
      view=('sal_manager', 'sal_credit', 'sal_user', 'sal_billing', 'sal_viewer'), create=('sal_manager', 'sal_credit', 'sal_user'),
      search=('number', 'partner__name', 'order__number'), filters=('status', 'kind', 'level', 'partner'), title='number', subtitle='partner', files=True,
      defaults=cr_defaults, check=cr_check, saver=cr_saver, edit_when=lambda o: o.status == 'pending' and o.kind == 'limit',
      info=('problems', 'decided_at', 'note'),
      actions=[Act('approve', 'Approve', cr_approve, lambda o, r: CR.can_decide(o, r), style='primary', fields=(('note', 'Note', 'text', False),),
                   confirm='Approved once: the order goes on for this amount; a credit limit request changes the customer\'s limit.'),
               Act('reject', 'Reject', cr_reject, lambda o, r: CR.can_decide(o, r), style='danger', fields=(('note', 'Why', 'text', True),))],
      help='Orders over the credit limit or beyond the credit days wait here for the sales manager – or the credit controller above the set-up % / '
           'amount; new credit limits (temporary limit, review date, grace days) are asked here and approved by the credit controller.'))
R(Reg('team', Team, 'Sales team', 'Sales teams', 'Setup', cols=('name', 'leader', 'commission', 'is_active'), form=('name', 'leader', 'members', 'commission', 'is_active'),
      manage=MGR, view=ALL, search=('name',), filters=('is_active',), title='name', help='Salespeople in teams with the commission % of the team.'))
try:   # the shared price books of Masters (also on the CRM menu)
    from ZeoMasters.models import PaymentTerm as _PT2, PaymentTermLine as _PTL, PriceBook as _PB2, PriceBookItem as _PBI
    R(Reg('price_book', _PB2, 'Price book', 'Price books', 'Setup', cols=('code', 'name', 'currency', 'kind', 'percent', 'valid_from', 'valid_to', 'is_default', 'is_active'),
          form=('code', 'name', 'currency', 'kind', 'percent', 'valid_from', 'valid_to', 'is_default', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'),
          filters=('kind', 'is_active'), title='name', deletable=True, files=False, children=(('Prices', 'price_item', 'price_book'),),
          help='Price lists by customer group: fixed prices per item (with quantity breaks) or a % on the list price. Shared with CRM.'))
    R(Reg('price_item', _PBI, 'Price', 'Prices', 'Setup', cols=('price_book', 'product', 'min_qty', 'price'), form=('price_book', 'product', 'min_qty', 'price'),
          manage=MGR, view=ALL, search=('product__name', 'price_book__name'), filters=('price_book',), title='product', subtitle='price_book', child_of='price_book',
          deletable=True, files=False))
    R(Reg('payment_term', _PT2, 'Payment term', 'Payment terms', 'Setup', cols=('code', 'name', 'kind', 'days', 'instalments', 'is_default', 'is_active'),
          form=('code', 'name', 'kind', 'days', 'instalments', 'use', 'discount_pct', 'discount_days', 'text', 'text_ar', 'is_default', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active', 'use'), title='name',
          deletable=True, files=False, children=(('Instalments', 'term_line', 'term'),),
          help='Due dates of the invoices: net days, end of month + days, advance, post-dated cheques or split instalments; an early-payment discount (shared with CRM and Accounting).'))
    R(Reg('term_line', _PTL, 'Instalment', 'Instalments', 'Setup', cols=('sequence', 'percent', 'basis', 'days', 'label'), form=('term', 'sequence', 'percent', 'basis', 'days', 'label'),
          manage=MGR, view=ALL, search=('label',), filters=(), title='label', child_of='payment_term', deletable=True, files=False,
          help='A split term: e.g. 30 % advance, 40 % on delivery, 30 % 60 days after the invoice. Empty = the kind, days and number of payments of the term.'))   # v1.89.0 (#198)

except Exception:   # noqa: BLE001
    pass
R(Reg('rule', DiscountRule, 'Price rule', 'Price rules and promotions', 'Setup',
      cols=('name', 'kind', 'product', 'category', 'partner', 'min_qty', 'value', 'free_qty', 'date_from', 'date_to', 'priority', 'is_active'),
      form=('name', 'kind', 'product', 'category', 'partner', 'min_qty', 'value', 'free_qty', 'date_from', 'date_to', 'priority', 'is_active'), manage=MGR, view=ALL,
      search=('name',), filters=('kind', 'is_active'), title='name',
      help='Discounts and special prices by item, category or every item; for a customer; from a quantity; between dates. The lowest priority number wins.'))


# ------------------------------------------------------------------ dashboard, my work
def _target_bars(t):
    """v1.89.0 (#199) the target achievement of the month (salespeople with a target)"""
    try:
        rows = [x for x in CM.achievement(t.replace(day=1)) if x['target']]
    except Exception:   # noqa: BLE001
        return []
    if not rows:
        return []
    return [{'title': 'Target achieved this month (%)', 'items': [{'label': x['salesperson'], 'value': x['pct'] or 0} for x in sorted(rows, key=lambda x: -(x['pct'] or 0))]}]


def dashboard(request):
    t = today()
    # v1.107.10 (QA 6/16 on 1.107.9) the orders the Orders list shows the user: a salesperson's own (own_orders), in their branches – the
    # cards showed the branch's sales and quotations while the card's link opened an empty list
    qs = in_branches(own_orders(Order.objects.all(), request), request)
    # v1.107.14 (QA 12) the orders dated in this month (the order date, as the P&L, the sales reports and the returns below): an order
    # entered today with a November date counted as this month's sales (3,630.00 shown, 1,150.00 in the P&L of December)
    month = qs.filter(date__gte=t.replace(day=1), date__lte=t, status__in=('confirmed', 'part_delivered', 'delivered', 'invoiced', 'closed'))
    quotes = qs.filter(status__in=('quote', 'sent'))
    to_deliver = qs.filter(status__in=('confirmed', 'part_delivered'))
    to_invoice = [o for o in qs.filter(status__in=('part_delivered', 'delivered', 'confirmed')) if o.lines.filter(invoiced_qty__lt=F('delivered')).exists() or (S.policy(o) == 'ordered' and o.invoiced < o.total)]
    approval = qs.filter(status__in=('approval', 'hold'))
    cur = S.settings().currency
    by_sp = {}
    for o in month.select_related('salesperson'):
        k = str(o.salesperson or '–')
        by_sp[k] = by_sp.get(k, 0) + float(o.net)
    # v1.106.9 (test 11, F6): this month's returns (credit notes) are deducted, as in the P&L and the sales reports
    back_net = back_cost = 0.0
    for r in Return.objects.filter(status='done', date__gte=t.replace(day=1), date__lte=t, order__in=qs).select_related('order__salesperson'):
        lines = {ln.pk: ln for ln in r.order.lines.all()}
        for x in r.lines or []:
            ln = lines.get(int(x.get('line') or 0))
            q = float(x.get('qty') or 0)
            if ln is None or not ln.qty or not q:
                continue
            v = float(ln.net) / float(ln.qty) * q if r.refund else 0.0
            back_net += v
            back_cost += float(ln.unit_cost) * q if r.restock else 0.0
            k = str(r.order.salesperson or '–')
            by_sp[k] = by_sp.get(k, 0) - v
    sales_m = sum(float(o.net) for o in month) - back_net
    margin_m = sum(float(o.margin) for o in month) - back_net + back_cost
    return {'cards': [{'label': f'Sales this month ({cur})', 'value': f'{sales_m:,.2f}', 'hint': 'after returns' if back_net else None},
                      {'label': 'Open quotations', 'value': quotes.count(), 'link': 'r/order?status=quote,sent'},   # v1.106.16 (QA 12) the sent ones are counted too
                      {'label': f'Quotations value ({cur})', 'value': f'{sum(float(o.net) for o in quotes):,.2f}'},
                      {'label': 'Orders to deliver', 'value': to_deliver.count(), 'link': 'r/order?status=confirmed'},
                      {'label': 'To invoice', 'value': len(to_invoice), 'tone': 'bad' if to_invoice else 'ok'},
                      {'label': 'Waiting for approval / on hold', 'value': approval.count(), 'tone': 'bad' if approval.exists() else 'ok', 'link': 'r/order?status=approval'},
                      {'label': f'Margin this month ({cur})', 'value': f'{margin_m:,.2f}'}],
            'bars': [{'title': 'Sales this month by salesperson', 'items': [{'label': k, 'value': round(v, 2)} for k, v in sorted(by_sp.items(), key=lambda x: -x[1])]}]
                    + _target_bars(t),
            'lists': [{'title': 'To deliver', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.partner}', 'sub': f'promised {d(o.delivery_date)}' if o.delivery_date else '', 'badge': f'{o.total:,.2f}'}
                                                                        for o in to_deliver.select_related('partner').order_by('delivery_date', 'pk')[:10]]},
                      {'title': 'Waiting for approval / on hold', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.quote_number} {o.partner}', 'sub': o.hold_reason[:80], 'badge': f'{o.total:,.2f}'}
                                                                                           for o in approval.select_related('partner')[:10]]}]}


def my_work(request):
    out = []
    me = app.my_emp(request)
    if me is not None:
        out.append({'title': 'My open quotations', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.quote_number} {o.partner}', 'badge': f'{o.total:,.2f}'}
                                                                           for o in Order.objects.filter(salesperson=me, status__in=('quote', 'sent'))[:30]]})
    if app.any(request, *MGR):
        out.append({'title': 'To approve', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.quote_number} {o.partner}', 'sub': o.hold_reason[:80]}
                                                                   for o in Order.objects.filter(status__in=('approval', 'hold'))[:30]]})
    return out


app.dashboard, app.my_work, app.daily = dashboard, my_work, S.daily

from ZeoMasters.extensions import attach as _attach_partners  # noqa: E402
_attach_partners(app)
# v1.106.5 the customers: not the people of a company (its contacts) – an invoice went to the contact person when picked by mistake
def _doc_parties():
    from ZeoMasters.app import active_partners
    return active_partners().exclude(kind='individual', parent__kind='company')


from ZeoMasters.app import partner_label as _pl   # noqa: E402
from ZeoMasters.models import Partner as _PartnerM   # noqa: E402
app.option('doc-parties', _doc_parties, _pl, ('name', 'number', 'mobile', 'email', 'tax_id', 'id_number'), _PartnerM)

from zeo.appkit.features import Feature as _F   # noqa: E402

app.features = [
    _F('projects', 'Projects linked to Sales', 'Projects', 'A confirmed order makes a project (contract value, cost budget, milestones); what is made for it – purchase, '
       'production, stock – carries the project and its dimension in Accounting; the project profitability report.', fields={'order': ('project',)},
       in_use=lambda: Order.objects.filter(project__isnull=False).count()),   # v1.93.0 (#165)
    _F('price_rules', 'Price rules and promotions', 'Pricing', 'Discounts and special prices by item, category, customer, quantity and dates; buy X get Y.', regs=('rule',),
       fields={'line': ('rule',)}, in_use=lambda: DiscountRule.objects.count()),
    _F('approvals', 'Discount and amount approvals', 'Control', 'Orders with a discount or an amount above the set-up limits wait for the sales manager.',
       settings=('approve_discount', 'approve_amount', 'min_margin'), in_use=lambda: int(S.settings().approve_discount is not None or S.settings().approve_amount is not None)),
    _F('credit', 'Credit control', 'Control', 'Warn, ask for credit approval or hold an order over the credit limit or beyond the credit days; '
       'credit limit requests; auto credit hold.', regs=('credit',),
       settings=('credit_control', 'overdue_days', 'credit_level2_pct', 'credit_level2_amount', 'credit_pdc_reduces', 'credit_auto_hold_days', 'credit_limit_approval'),
       in_use=lambda: int(S.settings().credit_control in ('block', 'approval')) + CreditRequest.objects.count()),   # v1.89.0 (#197)
    _F('returns', 'Customer returns', 'Fulfilment', 'Goods back to stock and a credit note.', regs=('return',), in_use=lambda: Return.objects.count()),
    _F('down_payments', 'Down payments', 'Billing', 'Advance invoices as a % of the order, deducted on the final invoice.', fields={'order': ('down_payment',)},
       in_use=lambda: Invoice.objects.filter(kind='down').count()),
    _F('combining', 'Merge quotations and deliver orders together', 'Fulfilment',
       'Merge several quotations of a customer into one order; deliver several orders of a customer and a warehouse on one delivery note.',
       settings=('allow_merge_quotes', 'allow_combine_delivery'), in_use=lambda: S.combined_in_use()),
    _F('commissions', 'Sales teams and commissions', 'People', 'Salespeople and agents, commission plans (slabs, margin, per unit, shares), targets and '
       'monthly statements paid by payroll or a supplier bill.',
       regs=('team', 'commission', 'salesperson', 'customer_sp', 'commission_plan', 'target', 'comm_statement'),   # v1.89.0 (#199)
       fields={'order': ('team', 'seller', 'split_seller', 'split_pct', 'shares')}, settings=('commission_on', 'commission_expense_account', 'commission_payable_account', 'accrue_commissions'), in_use=lambda: Commission.objects.count() + Salesperson.objects.count()),
    _F('multi_currency', 'Sales in foreign currencies', 'Billing', 'Orders and invoices in USD, EUR … at the rate of Accounting.', fields={'order': ('currency',)},
       in_use=lambda: Order.objects.exclude(currency='').count()),
    _F('third_party', 'Sold to and Bill to another company', 'Billing', 'The customer (Sold to) and the company that is invoiced (Bill to) can differ – '
       'e.g. a head office or a finance company pays; the invoice address chosen per order. Off: only Ship to is shown.',
       fields={'order': ('bill_to', 'bill_to_addr')}, settings=('bill_to_owes',),
       in_use=lambda: Order.objects.exclude(bill_to__isnull=True).exclude(bill_to=F('partner')).exclude(status__in=('cancelled', 'lost')).count()),   # v1.89.0 (#196)
    _F('crm', 'Orders from CRM', 'Pipeline', 'A CRM quotation or sales order becomes a Sales order with its lines.', fields={'order': ('crm_quote', 'crm_order')},
       in_use=lambda: Order.objects.filter(Q(crm_quote__isnull=False) | Q(crm_order__isnull=False)).count()),
]
app.presets = {
    'trading': ('Trading', ('price_rules', 'credit', 'returns', 'down_payments')),
    'distribution': ('Distribution with a sales team', ('price_rules', 'approvals', 'credit', 'returns', 'commissions', 'multi_currency')),
    'all': ('Everything', tuple(f.key for f in app.features)),
}

app.doc_pdf = True   # v1.86.0 (#222) the printed documents (quotation, purchase order, tax invoice …) – api/r/<kind>/<id>/pdf/


# ------------------------------------------------------------------ v1.83.3.1 order types and templates, blanket orders and call-offs, price agreements
# (priority and its explanation on the line, commitment and use, volume rebates, approval, renewal), customer item codes, optional lines, hold
# reasons and the hold list, margin approval, price history and margin simulation (#143, #145)
from datetime import timedelta as _td   # noqa: E402

from zeo.appkit import features as _feat   # noqa: E402

from .models import AgreementLine, CustomerItem, HoldReason, OrderType, PriceAgreement, PriceChange, RebateCredit   # noqa: E402

app.option('order-types', lambda: OrderType.objects.filter(is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'), OrderType)
app.option('hold-reasons', lambda: HoldReason.objects.filter(is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'), HoldReason)
app.option('agreements', lambda: PriceAgreement.objects.exclude(status='cancelled'), lambda x: str(x), ('number', 'name'), PriceAgreement)
app.settings_fields = tuple(app.settings_fields) + ('approve_margin', 'rebate_account')
S.install_price_history()


def _roles(request):
    return {r for r in ('sal_manager', 'sal_user', 'sal_billing') if app.any(request, r)}


_order_defaults0, _order_check0, _order_saver0, _order_extra0 = order_defaults, order_check, order_saver, order_extra
_line_check0 = line_check


def order_defaults2(o, request):
    t = o.order_type if o.order_type_id else None
    if t is not None and not o.pk:   # the order type's template
        o.kind = t.kind if o.kind in ('', 'standard') else o.kind
        o.invoice_policy = o.invoice_policy or t.invoice_policy
        o.warehouse_id = o.warehouse_id or t.warehouse_id
        o.payment_term_id = o.payment_term_id or t.payment_term_id
        o.price_book_id = o.price_book_id or t.price_book_id
        o.notes = o.notes or t.notes
        o.terms = o.terms or t.terms
        if t.valid_days and not o.valid_until:
            o.date = o.date or today()
            o.valid_until = o.date + _td(days=t.valid_days)
    _order_defaults0(o, request)


def order_check2(o, request, old):
    _order_check0(o, request, old)
    if o.kind == 'calloff' and not o.blanket_id:
        raise AppError('A call-off needs its blanket order.', 'blanket')
    if o.blanket_id and (o.blanket.kind != 'blanket' or o.kind != 'calloff'):
        raise AppError('Only a call-off has a blanket order (and it must be a blanket order).', 'blanket')
    if o.kind == 'blanket' and o.blanket_until and o.blanket_until < o.date:
        raise AppError('The call-offs end before the order date.', 'blanket_until')


def order_saver2(o, request, creating, old):
    o = _order_saver0(o, request, creating, old)
    t = o.order_type if o.order_type_id else None
    if creating and t is not None and t.lines and not o.lines.exists():
        from ZeoMasters.models import Product
        for x in t.lines:
            p = Product.objects.filter(pk=x.get('product')).first() if x.get('product') else None
            if p is None and not x.get('description'):
                continue
            ln = OrderLine(order=o, product=p, description=x.get('description') or '', qty=Decimal(str(x.get('qty') or 1)), optional=bool(x.get('optional')))
            S.price_line(ln)
            ln.save()
        S.totals(o)
    return o


def order_extra2(o, request):
    out = _order_extra0(o, request)
    if o.kind == 'blanket':
        rows = [{'item': x['item'], 'ordered': float(x['ordered']), 'called_off': float(x['called_off']), 'left': float(x['left']), 'price': money(x['price'])}
                for x in S.blanket_rows(o)]
        out['tables'].insert(0, tbl('Call-offs', [('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('called_off', 'Called off', 'number'),
                                                  ('left', 'Still to call off', 'number'), ('price', 'Price', 'number')], rows))
        co = [{'number': x.number or x.quote_number, 'date': d(x.date), 'status': x.get_status_display(), 'total': money(x.total)} for x in o.calloffs.all()]
        if co:
            out['tables'].insert(1, tbl('Call-off orders', [('number', 'Order', 'text'), ('date', 'Date', 'text'), ('status', 'Status', 'text'), ('total', 'Total', 'number')], co))
        if o.blanket_until and o.blanket_until < today():
            out['warnings'].append(f'The call-offs ended on {o.blanket_until:%d/%m/%Y}.')
    if o.hold_id:
        out['warnings'].insert(0, f'On hold: {o.hold}' + (f' – {o.hold_note}' if o.hold_note else '') + f' (stops {o.hold.get_blocks_display().lower()}).')
    opt = o.lines.filter(optional=True)
    if opt.exists():
        out['warnings'].append(f'{opt.count()} optional line(s) of {sum((x.net for x in opt), Decimal(0)):,.2f} are not in the total.')
    return out


def line_check2(o, request, old):
    if o.order_id and o.order.kind == 'calloff' and not o.blanket_line_id and o.product_id and o.order.blanket_id:
        o.blanket_line = o.order.blanket.lines.filter(product=o.product_id, optional=False).first()
        if o.blanket_line is None:
            raise AppError(f'{o.product} is not on the blanket order {o.order.blanket.number}.', 'product')
    if old is not None and (old.qty != o.qty or old.product_id != o.product_id) and old.discount == o.discount and o.agreement_id:
        o.discount, o.agreement = 0, None
    _line_check0(o, request, old)


def a_calloff(o, request, f):
    n = run(lambda: S.call_off(o, line_map(f, 'qtys') or {}, f.dt('date'), request.user, f.dt('delivery_date')))
    app.event('order', o.pk, f'Call-off {n.number or n.quote_number}', request.user)
    msg = f'Call-off {n.number} confirmed.' if n.status == 'confirmed' else f'Call-off {n.quote_number}: {n.get_status_display().lower()} – {n.hold_reason}'
    return {'message': msg, 'open': f'r/order/{n.pk}'}


def a_hold(o, request, f):
    rs = HoldReason.objects.filter(pk=f.i('reason')).first() if f.i('reason') else None
    run(lambda: S.put_on_hold(o, rs, f.s('note'), request.user))
    app.event('order', o.pk, f'On hold: {rs}' + (f' – {f.s("note")}' if f.s('note') else ''), request.user)
    return {'message': f'On hold: {rs}.'}


def a_unhold(o, request, f):
    was = str(o.hold)
    run(lambda: S.release_hold(o, _roles(request), request.user))
    app.event('order', o.pk, f'Hold released ({was}) {f.s("note")}'.strip(), request.user)
    return {'message': 'Hold released.'}


reg_order = app.regs['order']
reg_order.defaults, reg_order.check, reg_order.saver, reg_order.extra = order_defaults2, order_check2, order_saver2, order_extra2
reg_order.form = tuple(reg_order.form[:1]) + ('order_type', 'kind', 'blanket', 'blanket_until') + tuple(reg_order.form[1:])
reg_order.info = tuple(reg_order.info) + ('hold', 'hold_note', 'held_at', 'held_by')
reg_order.cols = tuple(reg_order.cols[:2]) + ('kind',) + tuple(reg_order.cols[2:])
reg_order.filters = tuple(reg_order.filters) + ('kind', 'order_type', 'hold')
reg_order.actions = list(reg_order.actions) + [
    Act('calloff', 'Call off', a_calloff, lambda o, r: o.kind == 'blanket' and o.status in ('confirmed', 'part_delivered', 'delivered') and app.any(r, *USERS), style='primary',
        fields=(('qtys', 'Quantities to call off', 'json', True), ('date', 'Order date (empty: today)', 'date', False),
                ('delivery_date', 'Delivery date', 'date', False)),
        tables={'qtys': ([('item', 'Item', 'ro'), ('ordered', 'Blanket quantity', 'ro'), ('qty', 'Call off now', 'number')], calloff_rows)}),
    Act('hold', 'Put on hold', a_hold, lambda o, r: not o.hold_id and o.kind != 'blanket' and o.status in ('confirmed', 'part_delivered', 'delivered') and app.any(r, *ALL[:3]),
        style='danger', fields=(('reason', 'Reason', 'opt:hold-reasons', True), ('note', 'Note', 'text', False))),
    Act('unhold', 'Release the hold', a_unhold, lambda o, r: bool(o.hold_id) and S.may_release(o, _roles(r)), style='primary', fields=(('note', 'Note', 'text', False),))]
reg_line = app.regs['line']
reg_line.check = line_check2
reg_line.form = tuple(reg_line.form[:2]) + ('customer_code',) + tuple(reg_line.form[2:]) + (() if 'optional' in reg_line.form else ('optional',))   # v1.93.1: 'optional' was listed twice
reg_line.cols = ('customer_code',) + tuple(reg_line.cols[:6]) + ('price_source', 'optional') + tuple(reg_line.cols[6:])
reg_line.info = tuple(reg_line.info) + ('price_source', 'agreement', 'blanket_line')


# ---- order types
def ot_check(o, request, old):
    o.code = (o.code or '').strip().upper()
    o.prefix = (o.prefix or '').strip().upper()
    if o.kind == 'calloff':
        raise AppError('Call-offs are made from a blanket order.', 'kind')


R(Reg('otype', OrderType, 'Order type', 'Order types and templates', 'Setup', cols=('code', 'name', 'kind', 'prefix', 'invoice_policy', 'valid_days', 'is_active'),
      form=('code', 'name', 'arabic_name', 'kind', 'prefix', 'invoice_policy', 'warehouse', 'payment_term', 'price_book', 'valid_days', 'notes', 'terms', 'lines', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('kind', 'is_active'), title='name', subtitle='code', check=ot_check, deletable=True, files=False,
      tables={'lines': [('product', 'Item id', 'int'), ('description', 'Description', 'text'), ('qty', 'Quantity', 'decimal'), ('optional', 'Optional', 'bool')]},
      help='A new quotation of the type starts with its number prefix, invoicing policy, warehouse, payment term, price book, validity, notes, terms and lines.'))


# ---- price agreements
def ag_check(o, request, old):
    if old is not None and old.status not in ('draft', 'approval'):
        raise AppError('An approved agreement is not changed – renew it with new prices.')
    if not o.partner_id and not o.customer_group.strip():
        raise AppError('Choose the customer or the customer group.', 'partner')
    if o.date_to and o.date_to < o.date_from:
        raise AppError('The agreement ends before it starts.', 'date_to')
    o.currency = (o.currency or '').upper()
    for t in o.rebate_tiers or []:
        try:
            Decimal(str(t.get('from'))), Decimal(str(t.get('percent')))
        except Exception:   # noqa: BLE001
            raise AppError('Each rebate tier needs "from" and "percent".', 'rebate_tiers')


def ag_extra(o, request):
    u = S.agreement_use(o)
    fig = [{'what': 'Ordered under the agreement (quantity)', 'value': float(u['qty'])}, {'what': 'Ordered under the agreement (net)', 'value': money(u['net'])}]
    if o.commitment_qty:
        fig += [{'what': 'Committed quantity', 'value': float(o.commitment_qty)}, {'what': 'Quantity left', 'value': float(u['qty_left'])}]
    if o.commitment_amount:
        fig += [{'what': 'Committed amount', 'value': money(o.commitment_amount)}, {'what': 'Amount left', 'value': money(u['net_left'])}]
    if u['pct'] is not None:
        fig.append({'what': 'Commitment used %', 'value': u['pct']})
    out = {'tables': [tbl('Commitment and use', [('what', 'What', 'text'), ('value', 'Value', 'number')], fig)], 'warnings': []}
    if o.rebate_tiers:
        on = min(o.date_to or today(), today())
        rows = []
        for p in S._agreement_customers(o):   # v1.101.2 the customers of the agreement (the merge check was called: every agreement with a rebate gave a server error)
            r = S.rebate_for(o, p, on)
            c = S.credited(o, p)
            rows.append({'customer': str(p), 'volume': money(r['volume']), 'percent': float(r['percent']), 'rebate': money(r['rebate']), 'credited': money(c),
                         'due': money(r['rebate'] - c)})
        out['tables'].append(tbl('Volume rebate', [('customer', 'Customer', 'text'), ('volume', 'Sales in the period', 'number'), ('percent', 'Rebate %', 'number'),
                                                   ('rebate', 'Rebate earned', 'number'), ('credited', 'Credited', 'number'), ('due', 'Due', 'number')], rows))
    if u['pct'] is not None and u['pct'] > 100:
        out['warnings'].append(f'The commitment is used {u["pct"]} %.')
    return out


def ag_saver(o, request, creating, old):
    o.save()
    return o


def a_ag_submit(o, request, f):
    o.status = 'approval'
    o.save(update_fields=['status'])
    return {'message': 'Sent to the sales manager.'}


def a_ag_approve(o, request, f):
    run(lambda: S.approve_agreement(o, request.user))
    app.event('agreement', o.pk, 'Approved', request.user)
    return {'message': f'Agreement {o.number} active – its prices come first on the orders.'}


def a_ag_renew(o, request, f):
    df = f.dt('date_from') or ((o.date_to + _td(days=1)) if o.date_to else None)
    n = run(lambda: S.renew_agreement(o, df, f.dt('date_to'), f.s('change_pct') or None, request.user))
    return {'message': f'Renewal drafted from {n.date_from:%d/%m/%Y} – check it and send it for approval.', 'open': f'r/agreement/{n.pk}'}


def a_ag_rebate(o, request, f):
    made = run(lambda: S.settle_rebate(o, f.dt('date') or today(), request.user))
    if not made:
        return {'message': 'No rebate due.'}
    return {'message': 'Credit notes: ' + ', '.join(f'{n} {p} {a:,.2f}' for p, a, n in made) + '.'}


def a_ag_cancel(o, request, f):
    o.status = 'cancelled'
    o.save(update_fields=['status'])
    return {'message': 'Cancelled – its prices no longer apply.'}


R(Reg('agreement', PriceAgreement, 'Price agreement', 'Price agreements', 'Sales',
      cols=('number', 'name', 'partner', 'customer_group', 'date_from', 'date_to', 'commitment_amount', 'rebate_settled', 'status'),
      form=('name', 'partner', 'customer_group', 'date_from', 'date_to', 'currency', 'commitment_qty', 'commitment_amount', 'rebate_tiers', 'notes'),
      manage=MGR, view=VIEW, create=USERS, search=('number', 'name', 'partner__name', 'customer_group'), filters=('status', 'partner'), title='name', subtitle='number',
      check=ag_check, saver=ag_saver, extra=ag_extra, edit_when=lambda o: o.status in ('draft', 'approval'), deletable=True,
      info=('number', 'rebate_settled', 'renewed_from', 'approved_by'), children=(('Prices', 'agline', 'agreement'), ('Rebates credited', 'rebate', 'agreement')),
      tables={'rebate_tiers': [('from', 'From sales of', 'decimal'), ('percent', 'Rebate %', 'decimal')]},
      actions=[Act('submit', 'Send for approval', a_ag_submit, lambda o, r: o.status == 'draft' and app.any(r, *USERS)),
               Act('approve', 'Approve', a_ag_approve, lambda o, r: o.status in ('draft', 'approval') and app.any(r, *MGR), style='primary'),
               Act('renew', 'Renew', a_ag_renew, lambda o, r: o.status in ('active', 'expired') and app.any(r, *USERS),
                   fields=(('date_from', 'From (empty: the day after it ends)', 'date', False), ('date_to', 'To', 'date', False),
                           ('change_pct', 'Contract prices changed by %', 'decimal', False))),
               Act('rebate', 'Credit the rebate', a_ag_rebate, lambda o, r: o.status in ('active', 'expired') and bool(o.rebate_tiers) and app.any(r, *MGR),
                   fields=(('date', 'Up to (empty: today)', 'date', False),), confirm='A credit note is made in Accounting for the rebate earned and not yet credited.'),
               Act('cancel', 'Cancel', a_ag_cancel, lambda o, r: o.status in ('draft', 'approval', 'active') and app.any(r, *MGR), style='danger')],
      help='Prices agreed with a customer or a customer group (partner tag) between dates: a contract price, a discount on the list price or cost plus, by quantity. '
           'They come first on the orders – before promotions and price books – and the line says where its price came from.'))


def agl_check(o, request, old):
    if o.agreement.status not in ('draft', 'approval'):
        raise AppError('An approved agreement is not changed – renew it with new prices.')
    if not o.product_id and not o.category_id:
        raise AppError('Choose the item or the category.', 'product')


R(Reg('agline', AgreementLine, 'Agreement price', 'Agreement prices', 'Sales', cols=('agreement', 'product', 'category', 'method', 'value', 'min_qty'),
      form=('agreement', 'product', 'category', 'method', 'value', 'min_qty'), manage=MGR, view=VIEW, create=USERS, child_of='agreement', search=('product__name',),
      filters=('method',), title='product', check=agl_check, deletable=True, files=False, edit_when=lambda o: o.agreement.status in ('draft', 'approval')))
R(Reg('rebate', RebateCredit, 'Rebate credited', 'Rebates credited', 'Sales', cols=('agreement', 'partner', 'date', 'volume', 'percent', 'amount', 'doc_number'), form=(),
      manage=MGR, view=VIEW, create='none', child_of='agreement', search=('doc_number', 'partner__name'), filters=('partner',), title='doc_number', files=False))


# ---- customer item codes, hold reasons, price history
def ci_check(o, request, old):
    o.code = (o.code or '').strip()
    if CustomerItem.objects.filter(partner=o.partner_id, code__iexact=o.code).exclude(pk=o.pk).exists():
        raise AppError(f'{o.partner} already has the code {o.code}.', 'code')


R(Reg('custitem', CustomerItem, "Customer's item code", "Customers' item codes", 'Setup', cols=('partner', 'code', 'description', 'product'),
      form=('partner', 'product', 'code', 'description'), manage=MGR, view=ALL, create=USERS, search=('code', 'description', 'product__name', 'partner__name'),
      filters=('partner',), title='code', subtitle='product', check=ci_check, deletable=True, files=False,
      help="The customer's own code and description of an item: shown on its order lines; a line can be entered by the code."))
R(Reg('holdreason', HoldReason, 'Hold reason', 'Hold reasons', 'Setup', cols=('code', 'name', 'blocks', 'release_by', 'is_active'),
      form=('code', 'name', 'blocks', 'release_by', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active',), title='name', files=False, deletable=True,
      help='Why an order is stopped (payment check, export licence, customer request …), what it stops and who releases it.'))
R(Reg('pricechange', PriceChange, 'Price change', 'Price changes', 'Setup', cols=('changed_at', 'product', 'what', 'old', 'new', 'changed_by'), form=(),
      manage=MGR, view=ALL, create='none', search=('product__name', 'what'), filters=('product',), title='product', files=False,
      help="Every change of an item's list price, cost or price-book price: who, when, from and to."))

app.features += [
    _F('order_types', 'Order types and templates', 'Documents', 'Order types with their number prefix and template: invoicing policy, warehouse, payment term, price book, '
       'validity, notes, terms and lines.', regs=('otype',), fields={'order': ('order_type',)}, in_use=lambda: OrderType.objects.count()),
    _F('blanket', 'Blanket orders and call-offs', 'Documents', 'A framework order for a year at agreed prices; call-offs deliver and invoice it bit by bit.',
       fields={'order': ('kind', 'blanket', 'blanket_until')}, in_use=lambda: Order.objects.filter(kind='blanket').count()),
    _F('agreements', 'Price agreements', 'Pricing', 'Prices agreed with a customer or a group: contract price, discount or cost plus, quantity breaks, commitment and use, '
       'volume rebates, approval and renewal. Priority: agreement → promotion → customer price book → general price book → list price, shown on the line.',
       regs=('agreement', 'agline', 'rebate'), fields={'line': ('price_source', 'agreement')}, settings=('rebate_account',), in_use=lambda: PriceAgreement.objects.count()),
    _F('customer_codes', "Customers' item codes", 'Documents', "The customer's own item codes and descriptions on its order lines; lines entered by them.",
       regs=('custitem',), fields={'line': ('customer_code',)}, in_use=lambda: CustomerItem.objects.count()),
    _F('optional_lines', 'Optional lines', 'Documents', 'Lines offered on a quotation outside its total; those not taken are dropped when it is confirmed.',
       fields={'line': ('optional',)}, in_use=lambda: OrderLine.objects.filter(optional=True).count()),
    _F('holds', 'Hold reasons and the hold list', 'Control', 'A confirmed order stopped for a reason (delivery, invoicing or both) until the right person releases it; '
       'Reports › Orders on hold.', regs=('holdreason',), fields={'order': ('hold', 'hold_note', 'held_at', 'held_by')}, in_use=lambda: Order.objects.filter(hold__isnull=False).count()),
    _F('price_history', 'Price history and margin simulation', 'Pricing', "Every change of a list price, cost or price-book price; Reports › Margin simulation.",
       regs=('pricechange',), in_use=lambda: PriceChange.objects.count()),
]
for _f in app.features:
    if _f.key == 'approvals':
        _f.settings = tuple(_f.settings) + ('approve_margin',)
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


_daily0 = app.daily


def daily2():
    out = _daily0()
    try:
        out['agreements_expired'] = S.expire_agreements(today())
    except Exception:   # noqa: BLE001
        S.log.exception('agreements')
    return out


app.daily = daily2


def my_work2(request, _mw=app.my_work):
    out = _mw(request)
    if app.any(request, *MGR):
        out.append({'title': 'Price agreements to approve', 'kind': 'agreement', 'rows': [{'id': x.pk, 'title': x.name, 'sub': str(x.partner or x.customer_group)}
                                                                                         for x in PriceAgreement.objects.filter(status='approval')[:30]]})
    held = Order.objects.filter(hold__isnull=False).select_related('partner', 'hold')
    if held.exists():
        out.append({'title': 'Orders on hold', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.partner}', 'sub': str(o.hold)} for o in held[:30]]})
    return out


app.my_work = my_work2


# ------------------------------------------------------------------ v1.83.3.2 fulfilment: delivery schedules, available to promise, reservations, pick → pack
# → ship with packages and SSCC, proof of delivery, carriers and shipping charges, export documents, consignment at the customer, counter sales
from django.http import HttpResponse as _Http   # noqa: E402

from .models import Carrier, Package   # noqa: E402

app.option('carriers', lambda: Carrier.objects.filter(is_active=True), lambda x: x.name, ('name',), Carrier)
try:
    from ZeoLedger.models import Journal as _J
    app.option('cash-journals', lambda: _J.objects.filter(kind__in=('cash', 'bank'), is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'), _J)
except Exception:   # noqa: BLE001
    pass
app.settings_fields = tuple(app.settings_fields) + ('ship_steps', 'reserve_on_confirm', 'gs1_prefix', 'sscc_next', 'shipping_account')

_order_extra1, _line_check1 = app.regs['order'].extra, app.regs['line'].check


def order_extra3(o, request):
    out = _order_extra1(o, request)
    t = today()
    if o.status in ('quote', 'sent', 'approval', 'hold', 'confirmed', 'part_delivered') and o.kind != 'blanket' and S.inventory_on() and _feat.on(app, 'atp'):
        rows = []
        for ln in o.lines.filter(optional=False).select_related('product'):
            if not (ln.product_id and ln.product.track_stock and not ln.is_service):
                continue
            left = Decimal(ln.qty) - ln.delivered - S.pending(ln) - ln.reserved
            if left <= 0:
                continue
            a = S.atp(ln.product, S._wh(o), left, max(o.date, t), exclude_order=o)
            rows.append({'item': ln.description, 'qty': float(left), 'free': float(a['free']) if a['free'] is not None else None, 'date': d(a['date']) if a['date'] else '–',
                         'why': a['why']})
        if rows:
            out['tables'].append(tbl('Available to promise', [('item', 'Item', 'text'), ('qty', 'To deliver', 'number'), ('free', 'Free stock', 'number'),
                                                              ('date', 'Can be delivered', 'text'), ('why', 'From', 'text')], rows))
    sch = []
    for ln in o.lines.exclude(schedule=[]):
        for r in S.schedule_rows(ln):
            sch.append({'item': ln.description, 'date': d(r['date']), 'qty': float(r['qty']), 'delivered': float(r['delivered']), 'open': float(r['open']),
                        'late': 'Late' if r['open'] > 0 and r['date'] < t and o.status not in QUOTE_ST else ''})
    if sch:
        out['tables'].append(tbl('Delivery schedule', [('item', 'Item', 'text'), ('date', 'Date', 'text'), ('qty', 'Quantity', 'number'), ('delivered', 'Delivered', 'number'),
                                                       ('open', 'Open', 'number'), ('late', '', 'text')], sch))
    if S.consigned(o):
        out['tables'].append(tbl('Consignment at the customer', [('item', 'Item', 'text'), ('sent', 'Sent', 'number'), ('used', 'Used', 'number'),
                                                                 ('at_customer', 'At the customer', 'number'), ('invoiced', 'Invoiced', 'number')],
                                 [{k: (float(v) if not isinstance(v, str) else v) for k, v in r.items()} for r in S.consignment_rows(o)]))
    res = [{'item': ln.description, 'reserved': float(ln.reserved)} for ln in o.lines.filter(reserved__gt=0)]
    if res:
        out['tables'].append(tbl('Stock reserved', [('item', 'Item', 'text'), ('reserved', 'Reserved', 'number')], res))
    return out


def line_check3(o, request, old):
    _line_check1(o, request, old)
    try:
        S.check_schedule(o)
    except S.SalesError as e:
        raise AppError(e.message, e.field)


def a_reserve(o, request, f):
    done = run(lambda: S.reserve(o, request.user))
    if not done:
        return {'message': 'Nothing reserved – no free stock (or everything is reserved).'}
    return {'message': 'Reserved: ' + ', '.join(f'{S.num(q)} {ln.description}' for ln, q in done) + '.'}


def a_unreserve(o, request, f):
    S.unreserve(o)
    return {'message': 'The reservations are released.'}


def a_shipping(o, request, f):
    c = Carrier.objects.filter(pk=f.i('carrier')).first() if f.i('carrier') else o.carrier
    ln = run(lambda: S.add_shipping(o, c))
    return {'message': f'Shipping {ln.price:,.2f} ({ln.price_source}).'}


def a_deliver_due(o, request, f):
    upto = f.dt('date') or today()
    q = S.due_qtys(o, upto)
    if not q:
        return {'message': f'Nothing due up to {upto:%d/%m/%Y}.'}
    dv = run(lambda: S.deliver(o, q, f.dt('date'), request.user))
    return {'message': f'{dv.number}: {dv.get_status_display().lower()} – what was due up to {upto:%d/%m/%Y}.', 'open': f'r/delivery/{dv.pk}'}


def a_consumed(o, request, f):
    run(lambda: S.consumed(o, line_map(f, 'qtys') or {}, f.dt('date'), request.user))
    return {'message': 'Usage recorded – it can be invoiced now.'}


def a_cash_sale(o, request, f):
    inv, pay = run(lambda: S.cash_sale(o, f.i('journal'), f.s('method') or 'cash', f.dt('date'), request.user, manager=app.any(request, *MGR)))
    return {'message': f'Counter sale: order {o.number}, invoice {inv.doc_number} {inv.total:,.2f}, receipt {pay["number"]}.'}


def a_comm_invoice(o, request, f):
    from .export_pdf import commercial_invoice
    r = _Http(commercial_invoice(o), content_type='application/pdf')
    r['Content-Disposition'] = f'attachment; filename="commercial-invoice-{o.number}.pdf"'
    return r


ro = app.regs['order']
ro.extra = order_extra3
ro.form = tuple(ro.form) + ('carrier', 'incoterm', 'port_of_loading', 'destination', 'consignment_warehouse')
ro.info = tuple(ro.info) + ('counter',)
CONF = ('confirmed', 'part_delivered')
ro.actions = list(ro.actions) + [
    Act('reserve', 'Reserve stock', a_reserve, lambda o, r: o.status in CONF and o.kind != 'blanket' and app.any(r, *ALL[:3])),
    Act('unreserve', 'Release the reservation', a_unreserve, lambda o, r: o.lines.filter(reserved__gt=0).exists() and app.any(r, *ALL[:3])),
    Act('shipping', 'Add shipping', a_shipping, lambda o, r: o.status in QUOTE_ST and app.any(r, *USERS), fields=(('carrier', 'Carrier (empty: the order\'s)', 'opt:carriers', False),)),
    Act('deliver_due', 'Deliver what is due', a_deliver_due, lambda o, r: o.status in CONF and o.lines.exclude(schedule=[]).exists() and app.any(r, *BILL),
        fields=(('date', 'Due up to (empty: today)', 'date', False),)),
    Act('consumed', 'Customer used', a_consumed, lambda o, r: S.consigned(o) and o.status in ('part_delivered', 'delivered', 'invoiced') and app.any(r, *BILL),
        fields=(('qtys', 'Quantities used', 'json', True), ('date', 'Date (empty: today)', 'date', False)),
        tables={'qtys': ([('item', 'Item', 'ro'), ('at_customer', 'At the customer', 'ro'), ('qty', 'Used', 'number')], consumed_rows)}),
    Act('cash_sale', 'Counter sale (paid now)', a_cash_sale, lambda o, r: o.status in ('quote', 'sent') and o.kind == 'standard' and app.any(r, *USERS), style='primary',
        fields=(('journal', 'Paid into', 'opt:cash-journals', True), ('method', 'How', 'choice:cash=Cash|card=Card|transfer=Bank transfer', False),
                ('date', 'Date (empty: today)', 'date', False)),
        confirm='Confirmed, handed over, invoiced and paid at once.'),
    # v1.107.15 (QA): not for store staff – the PDF shows the prices and totals hidden from them on the order (the printed order was refused)
    Act('comm_invoice', 'Commercial invoice (PDF)', a_comm_invoice, lambda o, r: o.status not in ('lost', 'cancelled') and bool(o.number) and not store_only(r))]
rl = app.regs['line']
rl.check = line_check3
rl.form = tuple(rl.form) + ('schedule',)
rl.info = tuple(rl.info) + ('reserved', 'used', 'is_shipping')
rl.tables = dict(getattr(rl, 'tables', None) or {}, schedule=[('date', 'Date', 'date'), ('qty', 'Quantity', 'decimal')])


# ---- deliveries: pick → pack → ship, packages, proof of delivery
def dv_extra(o, request):
    out = {'tables': [], 'warnings': []}
    lines = {ln.pk: ln for ln in o.order.lines.all()}
    out['tables'].append(tbl('Items', [('item', 'Item', 'text'), ('qty', 'Quantity', 'number')],
                             [{'item': lines[int(x['line'])].description if int(x['line']) in lines else x['line'], 'qty': float(Decimal(str(x['qty'])))} for x in o.lines or []]))
    pk = [{'sscc': k.sscc, 'kind': k.get_kind_display(), 'weight': float(k.weight)} for k in o.packages.all()]
    if pk:
        out['tables'].append(tbl('Packages', [('sscc', 'SSCC', 'text'), ('kind', 'Package', 'text'), ('weight', 'Gross weight (kg)', 'number')], pk))
    link = S.tracking_link(o)
    if link:
        out['tables'].append(tbl('Tracking', [('carrier', 'Carrier', 'text'), ('number', 'Tracking number', 'text'), ('link', 'Track the shipment', 'text')],
                                 [{'carrier': str(o.carrier), 'number': o.tracking_no, 'link': link}]))
    return out


def a_dv_picked(o, request, f):
    run(lambda: S.picked(o))
    return {'message': f'Picked – {o.get_status_display().lower()}.'}


def a_dv_pack(o, request, f):
    ls = f.j('lines') if f.has('lines') else None
    if isinstance(ls, list):   # v1.106.6 the line table: the lines with a quantity in this package
        ls = [{'line': int(x['line']), 'qty': str(x['qty'])} for x in ls if isinstance(x, dict) and x.get('line') and Decimal(str(x.get('qty') or 0)) > 0]
        if not ls:
            raise AppError('Enter the quantity in this package on at least one line.', 'lines')
    k = run(lambda: S.add_package(o, f.s('kind') or 'carton', f.s('weight') or None, ls or None))
    return {'message': f'Package {k.sscc} ({S.num(k.weight)} kg).'}


def a_dv_packed(o, request, f):
    run(lambda: S.packed(o))
    return {'message': 'Packed – ready to ship.'}


def a_dv_ship(o, request, f):
    if f.i('carrier'):
        o.carrier = Carrier.objects.filter(pk=f.i('carrier')).first()
    run(lambda: S.ship(o, f.dt('date'), request.user, f.s('tracking'), _serials(f)))
    return {'message': f'Shipped{" – " + o.stock_number if o.stock_number else ""}.'}


def a_dv_pod(o, request, f):
    run(lambda: S.proof(o, f.s('name'), None, f.s('note')))
    return {'message': f'Received by {o.pod_name}.'}


def a_dv_cancel(o, request, f):
    run(lambda: S.cancel_delivery(o))
    return {'message': 'Cancelled – the quantities can be delivered again.'}


def a_dv_packing(o, request, f):
    from .export_pdf import packing_list
    r = _Http(packing_list(o), content_type='application/pdf')
    r['Content-Disposition'] = f'attachment; filename="packing-list-{o.number or o.pk}.pdf"'
    return r


rd = app.regs['delivery']
rd.cols = ('number', 'order', 'date', 'status', 'carrier', 'tracking_no', 'stock_number', 'value', 'invoice_number', 'pod_name')
rd.filters = ('status', 'carrier')
rd.title = 'number'
rd.search = ('order__number', 'stock_number', 'number', 'tracking_no', 'invoice_number')
rd.info = ('ship_to', 'consignment', 'pod_at', 'pod_note')   # v1.92.0 ship to
rd.form = ('carrier', 'tracking_no')
rd.edit_when = lambda o: o.status not in ('cancelled',)
rd.extra = dv_extra
rd.children = (('Packages', 'package', 'delivery'),)
rd.actions = list(rd.actions) + [Act('picked', 'Picked', a_dv_picked, lambda o, r: o.status == 'picking' and app.any(r, *BILL), style='primary'),
              Act('pack', 'Add a package', a_dv_pack, lambda o, r: o.status in ('packing', 'ready') and app.any(r, *BILL),
                  fields=(('kind', 'Package', 'choice:carton=Carton|pallet=Pallet', False), ('weight', 'Gross weight kg (empty: from the items)', 'decimal', False),
                          ('lines', 'Contents', 'json', False)),
                  tables={'lines': ([('item', 'Item', 'ro'), ('shipped', 'On the delivery', 'ro'), ('packed', 'Packed', 'ro'), ('qty', 'In this package', 'number')], pack_rows)}),
              Act('packed', 'Packed', a_dv_packed, lambda o, r: o.status == 'packing' and app.any(r, *BILL), style='primary'),
              Act('ship', 'Ship', a_dv_ship, lambda o, r: o.status in ('ready', 'picking', 'packing') and app.any(r, *BILL), style='primary',
                  fields=(('date', 'Date (empty: the delivery date)', 'date', False), ('carrier', 'Carrier', 'opt:carriers', False), ('tracking', 'Tracking number', 'text', False),
                          ('serials', 'Serial numbers (serial-numbered items)', 'json', False)), tables={'serials': (DV_SERIAL_COLS, dv_serial_rows, True)}),
              Act('pod', 'Proof of delivery', a_dv_pod, lambda o, r: o.status == 'shipped' and app.any(r, *BILL),
                  fields=(('name', 'Received by', 'text', True), ('note', 'Remarks', 'text', False))),
              Act('packing', 'Packing list (PDF)', a_dv_packing, lambda o, r: o.status != 'cancelled'),
              Act('cancel', 'Cancel', a_dv_cancel, lambda o, r: o.status in ('picking', 'packing', 'ready') and app.any(r, *BILL), style='danger')]
rd.help = 'Each delivery of an order: picked, packed (packages with their SSCC) and shipped in the steps of the set-up, with the carrier, the tracking number and the proof of delivery. Select deliveries of one customer that are not invoiced yet → One invoice for the selected deliveries.'
R(Reg('package', Package, 'Package', 'Packages', 'Sales', cols=('delivery', 'sscc', 'kind', 'weight'), form=(), manage=MGR, view=ALL, create='none', child_of='delivery',
      search=('sscc', 'delivery__number'), filters=('kind',), title='sscc', files=False))


def car_check(o, request, old):
    if o.tracking_url and '{0}' not in o.tracking_url:
        raise AppError('Put {0} where the tracking number goes.', 'tracking_url')


R(Reg('carrier', Carrier, 'Carrier', 'Carriers', 'Setup', cols=('name', 'method', 'rate', 'minimum', 'free_above', 'tax_code', 'is_active'),
      form=('name', 'tracking_url', 'method', 'rate', 'minimum', 'free_above', 'tax_code', 'is_active'), manage=MGR, view=ALL, search=('name',), filters=('is_active',),
      title='name', check=car_check, deletable=True, files=False,
      help='Couriers and freight forwarders: the shipping charge (fixed, per kg or a % of the order, a minimum, free above an amount) and the tracking link.'))

app.features += [
    _F('schedules', 'Delivery schedules', 'Fulfilment', 'A line delivered on several dates; Deliver what is due; Reports › Delivery schedule (late lines).', fields={'line': ('schedule',)},
       in_use=lambda: OrderLine.objects.exclude(schedule=[]).count()),
    _F('atp', 'Available to promise', 'Fulfilment', 'On the order: the free stock, else the purchase order or the lead time that covers each line, and the date it can be delivered.',
       in_use=lambda: 0),
    _F('reservations', 'Stock reservations', 'Fulfilment', 'Free stock reserved in Inventory for a confirmed order (by hand or when it is confirmed), used by its deliveries.',
       settings=('reserve_on_confirm',), fields={'line': ('reserved',)}, in_use=lambda: OrderLine.objects.filter(reserved__gt=0).count()),
    _F('ship_steps', 'Pick, pack and ship', 'Fulfilment', 'Deliveries in two or three steps, packages and pallets with their SSCC, the packing list and the proof of delivery.',
       regs=('package',), settings=('ship_steps', 'gs1_prefix', 'sscc_next'), in_use=lambda: Package.objects.count() + int(S.settings().ship_steps != '1')),
    _F('carriers', 'Carriers and shipping charges', 'Fulfilment', 'Carriers with their charge and tracking link; Add shipping on a quotation; the tracking number on the delivery.',
       regs=('carrier',), fields={'order': ('carrier',)}, settings=('shipping_account',), in_use=lambda: Carrier.objects.count()),
    _F('export_docs', 'Export documents', 'Fulfilment', 'Incoterm, ports, the commercial invoice with HS codes, origin and weights, and the packing list.',
       fields={'order': ('incoterm', 'port_of_loading', 'destination')}, in_use=lambda: Order.objects.exclude(incoterm='').count()),
    _F('consignment', 'Consignment stock at the customer', 'Fulfilment', 'Goods sent to a consignment warehouse at the customer and invoiced when the customer uses them.',
       fields={'order': ('consignment_warehouse',), 'line': ('used',)}, in_use=lambda: Order.objects.filter(consignment_warehouse__isnull=False).count()),
    _F('counter', 'Counter sales', 'Billing', 'A quotation confirmed, handed over, invoiced and paid into the cash or bank account at once.', fields={'order': ('counter',)},
       in_use=lambda: Order.objects.filter(counter=True).count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# ------------------------------------------------------------------ v1.83.3.3 billing: milestones, retentions, recurring invoices, cash discounts, dunning,
# the pro-forma and the customer's online acceptance
from .models import DunningLetter, DunningLevel, Milestone   # noqa: E402

app.settings_fields = tuple(app.settings_fields) + ('retention_account', 'discount_account')
app.settings_fields = tuple(app.settings_fields) + ('commission_expense_account', 'commission_payable_account', 'accrue_commissions')   # v1.92.0
_order_extra3, _order_check3 = app.regs['order'].extra, app.regs['order'].check


def order_check4(o, request, old):
    _order_check3(o, request, old)
    if o.billing == 'recurring' and not o.recur_every:
        raise AppError('Choose how often it is invoiced.', 'recur_every')
    if o.billing == 'recurring' and not o.recur_next:
        o.recur_next = o.date
    if o.retention_pct and not (0 < o.retention_pct < 100):
        raise AppError('The retention is a % between 0 and 100.', 'retention_pct')


def order_extra4(o, request):
    out = _order_extra3(o, request)
    ms = [{'name': m.name, 'due': d(m.due_date) if m.due_date else '', 'amount': money(S.milestone_amount(m)), 'status': m.get_status_display(),
           'invoice': m.invoice.doc_number if m.invoice_id else ''} for m in o.milestones.all()]
    if ms:
        out['tables'].append(tbl('Milestones', [('name', 'Milestone', 'text'), ('due', 'Due', 'text'), ('amount', 'Amount (net)', 'number'), ('status', 'Status', 'text'),
                                                ('invoice', 'Invoice', 'text')], ms))
    if o.retention_held:
        out['tables'].append(tbl('Retention', [('what', 'What', 'text'), ('value', 'Amount', 'number')],
                                 [{'what': 'Held', 'value': money(o.retention_held)}, {'what': 'Released', 'value': money(o.retention_released)},
                                  {'what': 'Still held', 'value': money(o.retention_held - o.retention_released)}]))
    if o.accepted_by:
        out['warnings'].append(f'{"Accepted" if o.status not in ("lost",) else "Declined"} online by {o.accepted_by} on {o.accepted_at:%d/%m/%Y %H:%M}.')
    return out


def a_milestones_check(o):
    try:
        return S.check_milestones(o)
    except S.SalesError as e:
        raise AppError(e.message)


def a_release_retention(o, request, f):
    inv = run(lambda: S.release_retention(o, f.s('amount') or None, f.dt('date'), request.user))
    return {'message': f'Retention released: invoice {inv.doc_number} of {inv.total:,.2f}.'}


def a_recurring(o, request, f):
    made = run(lambda: S.invoice_recurring(o, f.dt('date') or today(), request.user))
    if not made:
        return {'message': f'Nothing due – the next invoice is on {o.recur_next:%d/%m/%Y}.' if o.recur_next else 'Nothing due.'}
    return {'message': 'Invoices: ' + ', '.join(f'{x.doc_number} ({x.date:%d/%m/%Y})' for x in made) + '.'}


def a_proforma(o, request, f):
    r = _Http(S.proforma_pdf(o), content_type='application/pdf')
    r['Content-Disposition'] = f'attachment; filename="proforma-{o.number or o.quote_number}.pdf"'
    return r


def a_accept_link(o, request, f):
    tok = run(lambda: S.acceptance_token(o))
    from django.db import connection
    url = request.build_absolute_uri(f'/zeo-sales/api/accept/{tok}/') + f'?schema={connection.schema_name}'
    if o.status == 'quote':
        o.status = 'sent'
        o.save(update_fields=['status'])
    app.event('order', o.pk, 'Acceptance link made', request.user)
    return {'message': f'Send this link to the customer to accept or decline the quotation online: {url}', 'link': url}


ro = app.regs['order']
ro.check, ro.extra = order_check4, order_extra4
ro.form = tuple(ro.form) + ('billing', 'retention_pct', 'recur_every', 'recur_next', 'recur_until', 'cash_discount_pct', 'cash_discount_days')
ro.info = tuple(ro.info) + ('retention_held', 'retention_released', 'accepted_by', 'accepted_at')
ro.children = tuple(ro.children) + (('Milestones', 'milestone', 'order'),)
ro.actions = list(ro.actions) + [
    Act('release_retention', 'Release the retention', a_release_retention, lambda o, r: o.retention_held > o.retention_released and app.any(r, *BILL),
        fields=(('amount', 'Amount (empty: all that is held)', 'decimal', False), ('date', 'Invoice date (empty: today)', 'date', False))),
    Act('recurring', 'Invoice the periods due', a_recurring, lambda o, r: o.billing == 'recurring' and o.status in CONF + ('delivered',) and app.any(r, *BILL),
        fields=(('date', 'Up to (empty: today)', 'date', False),)),
    Act('proforma', 'Pro-forma (PDF)', a_proforma, lambda o, r: o.status not in ('lost', 'cancelled') and not store_only(r)),   # v1.107.15 (QA) prices: not for store staff
    Act('accept_link', 'Acceptance link for the customer', a_accept_link, lambda o, r: o.status in ('quote', 'sent') and app.any(r, *USERS))]


def inv_cash_discount(o, request, f):
    res = run(lambda: S.cash_discount(o, f.dt('paid_on'), request.user))
    return {'message': f'Cash discount: credit note {res["number"]} of {Decimal(str(res["total"])):,.2f}.'}


ri = app.regs['invoice']
ri.cols = tuple(ri.cols) + ('retention', 'discount_doc')
ri.actions = list(ri.actions) + [Act('cash_discount', 'Cash discount', inv_cash_discount,
                                     lambda o, r: o.order.cash_discount_pct > 0 and not o.discount_doc and o.kind in ('invoice', 'milestone', 'recurring') and app.any(r, *BILL),
                                     fields=(('paid_on', 'Paid on (empty: today)', 'date', False),))]


def ms_check(o, request, old):
    if old is not None and old.status == 'invoiced':
        raise AppError('An invoiced milestone is not changed.')
    if o.percent is None and o.amount is None:
        raise AppError('Enter the % of the order or an amount.', 'percent')


def ms_saver(o, request, creating, old):
    o.save()
    a_milestones_check(o.order)
    return o


def a_ms_ready(o, request, f):
    o.status = 'ready'
    o.save(update_fields=['status'])
    return {'message': 'Reached – it can be invoiced.'}


def a_ms_invoice(o, request, f):
    inv = run(lambda: S.invoice_milestone(o, f.dt('date'), request.user))
    return {'message': f'Invoice {inv.doc_number} of {inv.total:,.2f}' + (f' (retention {inv.retention:,.2f} held)' if inv.retention else '') + '.'}


R(Reg('milestone', Milestone, 'Milestone', 'Milestones', 'Sales', cols=('order', 'name', 'percent', 'amount', 'due_date', 'status', 'invoice'),
      form=('order', 'name', 'percent', 'amount', 'due_date'), manage=MGR, view=VIEW, create=USERS, child_of='order', search=('name', 'order__number'),
      filters=('status',), title='name', subtitle='order', check=ms_check, saver=ms_saver, edit_when=lambda o: o.status != 'invoiced', deletable=True, files=False,
      actions=[Act('ready', 'Reached', a_ms_ready, lambda o, r: o.status == 'planned' and app.any(r, *ALL[:3])),
               Act('invoice', 'Invoice', a_ms_invoice, lambda o, r: o.status in ('planned', 'ready') and o.order.status in CONF + ('delivered',) and app.any(r, *BILL),
                   style='primary', fields=(('date', 'Invoice date (empty: today)', 'date', False),))],
      help='Billing by milestones: a % of the order or an amount, invoiced when it is reached (with the retention, if any).'))


def a_lv_run(o, request, f):
    made = run(lambda: S.run_dunning(f.dt('date') or today(), request.user))
    if not made:
        return {'message': 'No new reminders.'}
    return {'message': f'{len(made)} reminder(s): ' + ', '.join(f'{x.number} {x.partner}' for x in made[:10]) + '.'}


R(Reg('dunninglevel', DunningLevel, 'Dunning level', 'Dunning levels', 'Setup', cols=('level', 'name', 'days', 'hold'), form=('level', 'name', 'days', 'text', 'hold'),
      manage=MGR, view=ALL, search=('name',), filters=(), title='name', deletable=True, files=False,
      actions=[Act('run', 'Run dunning', a_lv_run, lambda o, r: app.any(r, *BILL), fields=(('date', 'Overdue at (empty: today)', 'date', False),),
                   confirm='A reminder for every customer with overdue invoices, at the level of its oldest one.', long=True)],
      help='Payment reminders: the level reached by the oldest overdue invoice, its letter, and whether it puts the customer on credit hold.'))


def a_lt_send(o, request, f):
    run(lambda: S.send_letter(o, request.user))
    return {'message': f'E-mailed to {o.sent_to}.'}


def a_lt_pdf(o, request, f):
    r = _Http(S.letter_pdf(o), content_type='application/pdf')
    r['Content-Disposition'] = f'attachment; filename="{o.number}.pdf"'
    return r


def lt_extra(o, request):
    return {'tables': [tbl('Overdue invoices', [('number', 'Invoice', 'text'), ('due', 'Due', 'text'), ('days', 'Days overdue', 'number'), ('balance', 'Open', 'number')],
                           [{'number': x['number'], 'due': x['due'], 'days': x['days'], 'balance': float(x['balance'])} for x in o.items or []])]}


R(Reg('dunning', DunningLetter, 'Payment reminder', 'Payment reminders', 'Sales', cols=('number', 'date', 'partner', 'level', 'total', 'days', 'sent_at'), form=(),
      manage=MGR, view=VIEW, create='none', search=('number', 'partner__name'), filters=('level', 'partner'), title='number', subtitle='partner', extra=lt_extra, files=False,
      actions=[Act('send', 'E-mail', a_lt_send, lambda o, r: app.any(r, *BILL)), Act('pdf', 'Letter (PDF)', a_lt_pdf, lambda o, r: True)]))

app.features += [
    _F('milestones', 'Billing by milestones', 'Billing', 'An order invoiced by milestones – a % or an amount – when each is reached.', regs=('milestone',),
       fields={'order': ('billing',)}, in_use=lambda: Milestone.objects.count()),
    _F('retentions', 'Retentions', 'Billing', 'A % held from each invoice on the retention account (the VAT on the full value) and released later.',
       fields={'order': ('retention_pct', 'retention_held', 'retention_released'), 'invoice': ('retention',)}, settings=('retention_account',),
       in_use=lambda: Order.objects.filter(retention_pct__gt=0).count()),
    _F('recurring', 'Recurring invoices', 'Billing', 'Subscriptions and contracts invoiced every month, quarter or year until a date.',
       fields={'order': ('recur_every', 'recur_next', 'recur_until')}, in_use=lambda: Order.objects.filter(billing='recurring').count()),
    _F('cash_discounts', 'Cash discounts', 'Billing', 'A % off for paying within some days: the credit note made from the paid invoice.',
       fields={'order': ('cash_discount_pct', 'cash_discount_days'), 'invoice': ('discount_doc',)}, settings=('discount_account',),
       in_use=lambda: Order.objects.filter(cash_discount_pct__gt=0).count()),
    _F('dunning', 'Dunning', 'Money', 'Payment reminders by level from the overdue invoices, e-mailed with the letter; a level can put the customer on credit hold.',
       regs=('dunninglevel', 'dunning'), in_use=lambda: DunningLetter.objects.count()),
    _F('acceptance', 'Online acceptance', 'Documents', 'A link the customer opens to accept (or decline) the quotation; accepting confirms it.',
       fields={'order': ('accepted_by', 'accepted_at')}, in_use=lambda: Order.objects.exclude(accepted_by='').count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

_daily2 = app.daily


def daily3():
    out = _daily2()
    try:
        out['recurring'] = S.run_recurring(today())
    except Exception:   # noqa: BLE001
        S.log.exception('recurring invoices')
    return out


app.daily = daily3


# ------------------------------------------------------------------ v1.83.3.4 commission plans and runs, order splits, warranties on serial numbers, drop ship
# through Purchase, KPIs
from .models import ItemWarranty, Warranty   # noqa: E402


def a_dropship_po(o, request, f):
    made = run(lambda: S.drop_ship_po(o, request.user))
    return {'message': 'Purchase orders: ' + ', '.join(f'{p.number} ({p.supplier})' for p in made) + ' – approve and send them in Purchase.'}


def a_dropshipped(o, request, f):
    doc = run(lambda: S.drop_shipped(o, f.dt('date'), request.user))
    return {'message': 'Delivered by the supplier' + (f' – {doc["number"]}' if doc else '') + '; the purchase order is received.'}


ro = app.regs['order']
ro.actions = list(ro.actions) + [
    Act('dropship', 'Drop ship: purchase orders', a_dropship_po, lambda o, r: o.status in CONF and o.lines.filter(drop_ship=True, po_number='').exists() and app.any(r, *USERS)),
    Act('dropshipped', 'Delivered by the supplier', a_dropshipped, lambda o, r: o.status in CONF and o.lines.filter(drop_ship=True).exclude(po_number='').exists() and app.any(r, *BILL),
        fields=(('date', 'Date (empty: today)', 'date', False),))]


def a_special_po(o, request, f):   # v1.95.0 (#236)
    made = run(lambda: S.special_order_po(o, request.user))
    return {'message': 'Purchase orders: ' + ', '.join(f'{p.number} ({p.supplier})' for p in made) + ' – what is received is reserved to this order.'}


ro.actions.append(Act('special', 'Special order: purchase orders', a_special_po,
                      lambda o, r: o.status in CONF and o.lines.filter(special_order=True, drop_ship=False, po_number='').exists() and app.any(r, *USERS)))
app.hooks.update({'special_received': S.h_special_received})
from ZeoMasters import docout as _DO   # noqa: E402  v1.95.0 (#238, #239) Print as… and E-mail with a template
_DO.add_actions(app, 'order', ('sales_quote', 'sales_order'), USERS, pick=lambda o: 'sales_quote' if o.status in ('quote', 'sent', 'approval', 'hold') else 'sales_order')
_DO.add_actions(app, 'tax_invoice', ('sales_invoice', 'sales_credit'), BILL, pick=lambda o: 'sales_credit' if o.kind != 'invoice' else 'sales_invoice')
rl = app.regs['line']
rl.form = tuple(rl.form) + ('drop_ship', 'special_order', 'supplier')
rl.cols = tuple(rl.cols) + ('supplier', 'po_number')
rl.info = tuple(rl.info) + ('po_number',)


def w_extra(o, request):
    _, msg = S.warranty_status(o.serial)
    out = {'warnings': [msg], 'tables': [tbl('Warranty', [('state', 'Status', 'text')], [{'state': msg}])]}
    if o.claims:
        out['tables'].append(tbl('Claims', [('date', 'Date', 'text'), ('fault', 'Fault', 'text'), ('action', 'Action', 'text')], o.claims))
    return out


def a_w_claim(o, request, f):
    run(lambda: S.add_claim(o, f.s('fault'), f.s('action'), f.dt('date')))
    return {'message': 'Claim recorded.'}


R(Reg('itemwarranty', ItemWarranty, 'Item warranty', 'Item warranties', 'Setup', cols=('product', 'months', 'terms'), form=('product', 'months', 'terms'),
      manage=MGR, view=ALL, search=('product__name',), filters=(), title='product', deletable=True, files=False,
      help='The warranty of an item: its serial numbers shipped get a warranty from the delivery date.'))
R(Reg('warranty', Warranty, 'Warranty', 'Warranties', 'Sales', cols=('serial', 'product', 'partner', 'start', 'end'), form=(), manage=MGR, view=ALL, create='none',
      search=('serial', 'product__name', 'partner__name'), filters=('product', 'partner'), title='serial', subtitle='product', extra=w_extra, files=False,
      actions=[Act('claim', 'Warranty claim', a_w_claim, lambda o, r: app.any(r, *ALL[:3]), fields=(('fault', 'Fault', 'text', True), ('action', 'Action taken', 'text', False),
                                                                                                  ('date', 'Date (empty: today)', 'date', False)))],
      help='Each serial number sold with its warranty; search by the serial number to see whether it is still under warranty.'))

app.features += [
    _F('warranty', 'Warranties on serial numbers', 'Fulfilment', 'Items with a warranty: each serial number shipped is registered with its end date; claims.',
       regs=('itemwarranty', 'warranty'), in_use=lambda: Warranty.objects.count()),
    _F('drop_ship', 'Drop ship', 'Fulfilment', 'Lines the supplier delivers straight to the customer: the purchase order made from the order, then delivered and received at once.',
       fields={'line': ('drop_ship', 'supplier', 'po_number')}, in_use=lambda: OrderLine.objects.filter(drop_ship=True).count()),
    _F('special_orders', 'Special orders', 'Fulfilment', 'Lines bought for this order: the purchase order is made from the sales order, the goods come into '
       'our warehouse and are reserved to the customer\'s order, then delivered as usual.', fields={'line': ('special_order', 'supplier', 'po_number')},
       in_use=lambda: OrderLine.objects.filter(special_order=True).count()),
    _F('kpis', 'Sales KPIs', 'Reports', 'On-time deliveries, quotations won, days to confirm, margin and average discount on the Sales home and Reports › Sales KPIs.',
       in_use=lambda: 0),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

_dash0 = app.dashboard


def dashboard2(request):
    out = _dash0(request)
    if _feat.on(app, 'kpis'):
        t = today()
        k = S.kpis(t - _td(days=90), t)
        out['cards'] += [{'label': 'On-time deliveries (90 days)', 'value': f'{k["on_time_pct"]} %' if k['on_time_pct'] is not None else '–'},
                         {'label': 'Quotations won (90 days)', 'value': f'{k["win_rate"]} %' if k['win_rate'] is not None else '–'},
                         {'label': 'Average discount (90 days)', 'value': f'{k["avg_discount"]} %' if k['avg_discount'] is not None else '–'}]
    return out


app.dashboard = dashboard2


# ------------------------------------------------------------------ v1.96.0 (#244) online stores (WooCommerce, Shopify)
from . import webstore as WS   # noqa: E402
from .models import WebStore, WebOrderLink   # noqa: E402


def _ws(fn):
    try:
        return fn()
    except WS.StoreError as e:
        raise AppError(e.message, e.field)


def ws_check(o, request, old):
    o.url = (o.url or '').strip()
    if not o.url:
        raise AppError('Enter the store address.', 'url')
    import re as _re
    if _re.search(r'[\s\x00-\x1f]', o.url) or '.' not in o.url:   # v1.101.2 not a web address (it ended Test / Orders / Stock in a server error)
        raise AppError('Enter the store address, e.g. https://shop.example.com.', 'url')


def a_ws_keys(o, request, f):
    WS.set_keys(o, f.s('key'), f.s('secret'))
    o.save(update_fields=['key_enc', 'secret_enc'])
    return {'message': 'The keys are saved (encrypted).'}


def a_ws_test(o, request, f):
    name = _ws(lambda: WS.test(o))
    return {'message': f'Connected to {name or o.url}.'}


def a_ws_orders(o, request, f):
    made, notes = _ws(lambda: WS.pull_orders(o, request.user))
    return {'message': f'{len(made)} order(s) brought in.' + (' ' + '; '.join(notes)[:400] if notes else '')}


def a_ws_stock(o, request, f):
    done, missing = _ws(lambda: WS.push_stock(o))
    return {'message': f'{done} product(s) updated in the store' + (f'; {missing} with a SKU not in ZEO.' if missing else '.')}


def ws_extra(o, request):
    rows = [{'number': x.remote_number, 'order': (x.order.number or x.order.quote_number) if x.order_id else '', 'at': d(x.created_at)} for x in o.orders.select_related('order')[:50]]
    return {'tables': [tbl('Orders brought in', [('number', 'Store order', 'text'), ('order', 'ZEO order', 'text'), ('at', 'On', 'text')], rows)],
            'warnings': ([] if o.key_enc else ['Enter the API keys (Keys).'])}


R(Reg('webstore', WebStore, 'Online store', 'Online stores', 'Setup', cols=('name', 'platform', 'url', 'last_order_sync', 'last_stock_sync', 'last_result', 'is_active'),
      form=('name', 'platform', 'url', 'customer', 'warehouse', 'price_book', 'confirm_orders', 'push_stock', 'push_prices', 'is_active'), manage=MGR, view=ALL,
      search=('name', 'url'), filters=('platform', 'is_active'), title='name', subtitle='platform', check=ws_check, extra=ws_extra, files=False,
      info=('last_order_sync', 'last_stock_sync', 'last_result'),
      actions=[Act('keys', 'Keys', a_ws_keys, lambda o, r: app.any(r, *MGR), fields=(('key', 'Consumer key (WooCommerce)', 'text', False),
                                                                                      ('secret', 'Consumer secret / Shopify access token', 'password', False))),
               Act('test', 'Test the connection', a_ws_test, lambda o, r: bool(o.key_enc or o.secret_enc)),
               Act('orders', 'Bring in the orders', a_ws_orders, lambda o, r: bool(o.key_enc or o.secret_enc) and o.is_active, style='primary'),
               Act('stock', 'Send stock and prices', a_ws_stock, lambda o, r: bool(o.key_enc or o.secret_enc) and o.is_active and (o.push_stock or o.push_prices))],
      help='A WooCommerce or Shopify store: its orders come in as sales orders (items by SKU = the item code, number or barcode; the buyer as a customer; '
           'shipping as a shipping line), each once; ZEO\'s available stock and prices go to the store\'s products with the same SKU. Once a day by '
           'itself, or any time with the buttons. The keys are kept encrypted.'))
app.features += [
    _F('web_stores', 'Online stores (WooCommerce, Shopify)', 'Channels', 'Orders of a WooCommerce or Shopify store come in as sales orders; stock and prices go out.',
       regs=('webstore',), in_use=lambda: WebStore.objects.count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
_daily_ws0 = app.daily


def daily_ws():
    if _daily_ws0:
        _daily_ws0()
    try:
        WS.sync_all()
    except Exception:   # noqa: BLE001
        pass


app.daily = daily_ws


# ------------------------------------------------------------------ v1.96.0 international options (#246): configure-price-quote, loyalty, gift cards, marketplaces
from . import intl as SI   # noqa: E402
from .models import Configurator, GiftCard, LoyaltyAccount, LoyaltyProgram   # noqa: E402


def _srun(fn):
    try:
        return fn()
    except SI.SalesIntlError as e:
        raise AppError(e.message, e.field)


app.option('configurators', lambda: Configurator.objects.filter(is_active=True), lambda x: str(x), ('name',), Configurator)


def a_configure(o, request, f):
    import json as _j
    cfg = f.obj('configurator', Configurator, True, 'Configurator')
    try:
        picks = _j.loads(f.s('choices') or '{}')
        if not isinstance(picks, dict):   # v1.106.10 fix (field check): "12" or a list is valid JSON but not choices
            raise ValueError
    except ValueError:
        raise AppError('The choices are {"OPTION": "CHOICE", …}.', 'choices')
    ln, bom = _srun(lambda: SI.add_configured(o, cfg, picks, f.s('qty') or 1))
    return {'message': f'Configured line added at {ln.price:,.2f}' + (f'; bill of materials {bom.code} made (configure to order).' if bom else '.')}


def a_points(o, request, f):
    v = _srun(lambda: SI.redeem(o, f.s('points')))
    return {'message': f'{f.s("points")} points redeemed: {v:,.2f} off.'}


def a_earn(o, request, f):
    pts = _srun(lambda: SI.earn(o))
    return {'message': f'{pts:g} points to {o.partner}.'}


def a_giftcard(o, request, f):
    a, c = _srun(lambda: SI.use_card(o, f.s('code'), f.s('amount') or None))
    return {'message': f'{a:,.2f} taken from gift card {c.code} – {c.balance:,.2f} left.'}


_ro_s = app.regs['order']
_ro_s.actions = list(_ro_s.actions) + [
    Act('configure', 'Add a configured item', a_configure, lambda o, r: o.status in ('draft', 'quote') and app.any(r, *USERS),
        fields=(('configurator', 'Configurator', 'opt:configurators', True), ('choices', 'Choices (JSON: {"CPU": "I7", "RAM": "16"})', 'textarea', True),
                ('qty', 'Quantity', 'decimal', False))),
    Act('points', 'Redeem loyalty points', a_points, lambda o, r: o.status in ('draft', 'quote') and app.any(r, *USERS) and LoyaltyProgram.objects.filter(is_active=True).exists(),
        fields=(('points', 'Points', 'decimal', True),)),
    Act('earn', 'Give loyalty points', a_earn, lambda o, r: o.status not in ('draft', 'quote', 'cancelled') and app.any(r, *BILL) and LoyaltyProgram.objects.filter(is_active=True).exists()),
    Act('giftcard', 'Pay with a gift card', a_giftcard, lambda o, r: o.status in ('draft', 'quote') and app.any(r, *USERS),
        fields=(('code', 'Card code', 'text', True), ('amount', 'Amount (empty: as much as the card has)', 'decimal', False)))]


def cfg_extra(o, request):
    rows = [{'option': op.get('label') or op['code'], 'choice': ch.get('label') or ch['code'], 'price': float(ch.get('price') or 0), 'sku': ch.get('sku', '')}
            for op in o.options or [] for ch in op.get('choices') or []]
    return {'tables': [tbl('Options and choices', [('option', 'Option', 'text'), ('choice', 'Choice', 'text'), ('price', 'Price adder', 'number'), ('sku', 'Component', 'text')], rows)]}


R(Reg('configurator', Configurator, 'Configurator', 'Configurators (CPQ)', 'Setup', cols=('name', 'product', 'base_price', 'make_bom', 'is_active'),
      form=('name', 'product', 'base_price', 'options', 'rules', 'make_bom', 'is_active'), manage=MGR, view=ALL, search=('name', 'product__name'), filters=('is_active',),
      title='name', subtitle='product', extra=cfg_extra, files=True,
      help='Configure, price, quote: the options of an item with their choices and price adders, rules that require or exclude choices; the quotation line carries the '
           'configuration, and (configure to order) its bill of materials is made from the components of the choices.'))
R(Reg('loyalty', LoyaltyProgram, 'Loyalty programme', 'Loyalty programmes', 'Setup', cols=('name', 'points_per_unit', 'value_per_point', 'min_redeem', 'expiry_months', 'is_active'),
      form=('name', 'points_per_unit', 'value_per_point', 'min_redeem', 'expiry_months', 'is_active'), manage=MGR, view=ALL, search=('name',), filters=('is_active',), title='name',
      files=False, help='Points for what customers spend, redeemed as a discount on later orders; unused points expire after the months set.'))
R(Reg('loyaltyacc', LoyaltyAccount, 'Loyalty account', 'Loyalty accounts', 'Sales', cols=('partner', 'program', 'card', 'points'), form=('program', 'partner', 'card'),
      manage=MGR, view=ALL, search=('partner__name', 'card'), filters=('program',), title='partner', files=False, info=('points',),
      help='Each customer\'s points: earned, redeemed, expired.'))


def gc_defaults(o, request):
    from zeo.appkit.engine import today as _t
    o.issued_on = o.issued_on or _t()
    if o.initial and not o.pk:
        o.balance = o.initial


R(Reg('giftcard', GiftCard, 'Gift card', 'Gift cards', 'Sales', cols=('code', 'partner', 'initial', 'balance', 'issued_on', 'expires_on', 'status'),
      form=('code', 'initial', 'partner', 'expires_on', 'currency', 'status'), manage=MGR, view=ALL, create=BILL, search=('code', 'partner__name'), filters=('status',),
      title='code', defaults=gc_defaults, info=('balance',), files=False,
      help='Gift cards sold (invoice the card to the gift card liability account) and used on orders as payment until the balance is used up or the card expires.'))


def a_mkt_file(o, request, f):
    orders = _srun(lambda: SI.parse_order_file(f.s('file')))
    made, notes = SI.bring_marketplace(o, orders, request.user)
    return {'message': f'{len(made)} order(s) brought in' + ('; ' + '; '.join(notes[:5]) if notes else '.')}


_rws = app.regs['webstore']
_rws.form = tuple(_rws.form) + ('marketplace_id',)
_rws.actions = list(_rws.actions) + [Act('order_file', 'Import an order file', a_mkt_file, lambda o, r: o.platform in ('marketplace', 'amazon') and app.any(r, *MGR),
                                         fields=(('file', 'The marketplace\'s order export (CSV or JSON)', 'textarea', True),))]
_rws.help = _rws.help + ' Amazon (Selling Partner API: the app\'s client id:secret and the refresh token) and other marketplaces by their order export file (v1.96.0).'
app.features += [
    _F('cpq', 'Configure, price, quote', 'Pricing', 'Configured items with options, price adders and rules; configure to order makes the bill of materials.',
       regs=('configurator',), in_use=lambda: Configurator.objects.count()),
    _F('loyalty', 'Loyalty points and gift cards', 'Customers', 'Points for what customers spend, redeemed as a discount; gift cards used as payment.',
       regs=('loyalty', 'loyaltyacc', 'giftcard'), in_use=lambda: LoyaltyAccount.objects.count() + GiftCard.objects.count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
_daily_si0 = app.daily


def daily_si():
    if _daily_si0:
        _daily_si0()
    try:
        SI.expire_points()
    except Exception:   # noqa: BLE001
        pass


app.daily = daily_si


# v1.101.3 the quotation printed as a proposal (Masters › Proposal designs)
from ZeoMasters.proposals import add_to_document as _proposal   # noqa: E402
from .models import QuotePage   # noqa: E402
_proposal(app, 'order', QuotePage, 'order', 'quotation', USERS)


# ------------------------------------------------------------------ v1.103.0 pro-forma invoices and converting a quotation to the invoice
from . import proforma as PF   # noqa: E402
from .models import ProForma   # noqa: E402

PF_OPEN = ('quote', 'sent', 'confirmed', 'part_delivered', 'delivered')
PF_FIELDS = (('bill', 'What to bill (empty: the whole quotation)', 'choice:full=The whole quotation (what is left)|percent=A percentage of the quotation|amount=An amount', False),
             ('percent', 'Percentage of the quotation (e.g. 50)', 'decimal', False),
             ('amount', 'Amount', 'decimal', False),
             ('amount_vat', 'The amount (empty: includes VAT)', 'choice:with=includes VAT|without=is before VAT (VAT is added)', False),
             ('lines_mode', 'Lines (empty: all the lines of the quotation)', 'choice:copy=All the lines of the quotation|one=One line with a description', False),
             ('description', 'Invoice description (one line – empty: "50% invoice against quotation SQ-…")', 'text', False))


def _pf_on():
    return _feature_on('proforma')


def _pf_args(f):
    b = f.s('bill') or 'full'
    return dict(bill=b, percent=f.n('percent', Decimal(0)), amount=f.n('amount', Decimal(0)),
                with_vat=(f.s('amount_vat') or 'with') != 'without', lines_mode=f.s('lines_mode') or 'copy', description=f.s('description'))


def a_pf_make(o, request, f):
    pf = run(lambda: PF.make(o, request.user, on=f.dt('date'), **_pf_args(f)))
    return {'message': f'Pro-forma invoice {pf.number} of {pf.total:,.2f} made.', 'open': f'r/proforma/{pf.pk}'}


def a_convert(o, request, f):
    inv = run(lambda: PF.invoice_part(o, request.user, f.dt('date'), **_pf_args(f)))
    o.refresh_from_db()
    left = o.total - o.invoiced
    return {'message': f'{"Part invoice" if inv.kind == "progress" else "Invoice"} {inv.doc_number} of {inv.total:,.2f} made'
            + (f' – {left:,.2f} of the quotation is left to invoice.' if inv.kind == 'progress' and left > 0 else '.')}


ro = app.regs['order']
ro.actions = list(ro.actions) + [
    Act('proforma_make', 'Pro-forma invoice', a_pf_make, lambda o, r: o.status in PF_OPEN and app.any(r, *USERS), shown=lambda r: _pf_on(),
        fields=(('date', 'Date (empty: today)', 'date', False),) + PF_FIELDS),
    Act('convert', 'Convert to invoice', a_convert, lambda o, r: o.status in PF_OPEN and app.any(r, *BILL), shown=lambda r: _pf_on(), style='primary',
        confirm='The tax invoice of the whole quotation, a percentage or an amount – with all its lines or one line. A quotation is confirmed first '
                '(it becomes the sales order). Part invoices never go over the quotation; the next invoice bills what is left.',
        fields=(('date', 'Invoice date (empty: today)', 'date', False),) + PF_FIELDS)]
for _a in ro.actions:   # the numbered pro-forma replaces the unnumbered one while the feature is on
    if _a.name == 'proforma':
        _a.label, _a.shown = 'Pro-forma (PDF)', (lambda r: not _pf_on())


def pf_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('Only a draft pro-forma is changed.')
    run(lambda: PF.check(o, request.user))
    if o.created_by_id is None and getattr(request.user, 'pk', None):
        o.created_by = request.user


def pf_convert(o, request, f):
    inv = run(lambda: PF.to_invoice(o, request.user, f.dt('date')))
    return {'message': f'{o.number} → tax invoice {inv.doc_number} of {inv.total:,.2f}.'}


def pf_send(o, request, f):
    o.status = 'sent'
    o.save(update_fields=['status'])
    app.event('order', o.order_id, f'Pro-forma {o.number} sent', request.user)
    return {'message': f'{o.number} marked as sent.'}


def pf_cancel(o, request, f):
    o.status = 'cancelled'
    o.save(update_fields=['status'])
    app.event('order', o.order_id, f'Pro-forma {o.number} cancelled' + (f' – {f.s("note")}' if f.s('note') else ''), request.user)
    return {'message': f'{o.number} cancelled.'}


def pf_pdf(o, request, f):
    r = _Http(PF.pdf(o), content_type='application/pdf')
    r['Content-Disposition'] = f'attachment; filename="proforma-{o.number}.pdf"'
    return r


R(Reg('proforma', ProForma, 'Pro-forma invoice', 'Pro-forma invoices', 'Sales',
      cols=('number', 'date', 'order', 'bill', 'percent', 'amount', 'lines_mode', 'net', 'vat', 'total', 'status', 'invoice_number'),
      form=('order', 'date', 'valid_until', 'bill', 'percent', 'amount', 'amount_with_vat', 'lines_mode', 'description', 'notes', 'lines'),
      readonly=('lines',), tables={'lines': [('description', 'Description', 'text'), ('qty', 'Qty', 'decimal'), ('price', 'Price', 'decimal'),
                                             ('discount', 'Disc. %', 'decimal'), ('tax_code', 'VAT', 'text'), ('net', 'Net', 'decimal'), ('vat', 'VAT amount', 'decimal')]},
      manage=MGR, view=VIEW, create=USERS, search=('number', 'order__number', 'order__quote_number', 'order__partner__name', 'description'),
      filters=('status', 'bill'), title='number', subtitle='order', check=pf_check, edit_when=lambda o: o.status == 'draft', deletable=False, files=True,
      info=('net', 'vat', 'total', 'invoice_number', 'created_by'),
      actions=[Act('convert', 'Convert to tax invoice', pf_convert, lambda o, r: o.status in ('draft', 'sent') and app.any(r, *BILL), style='primary',
                   confirm='The tax invoice is made with the same bill and lines (a quotation is confirmed first – it becomes the sales order).',
                   fields=(('date', 'Invoice date (empty: today)', 'date', False),)),
               Act('pdf', 'Print (PDF)', pf_pdf, lambda o, r: o.status != 'cancelled'),
               Act('send', 'Mark as sent', pf_send, lambda o, r: o.status == 'draft' and app.any(r, *USERS)),
               Act('cancel', 'Cancel', pf_cancel, lambda o, r: o.status in ('draft', 'sent') and app.any(r, *USERS), style='danger',
                   fields=(('note', 'Why', 'text', False),))],
      help='A numbered pro-forma of a quotation or order – the whole quotation, a percentage or an amount (with or without VAT), with all its lines '
           'or one line with a description. Not a tax invoice: Convert to tax invoice when it is paid or the order goes ahead.'))
app.features += [
    _F('proforma', 'Pro-forma invoices and part invoices', 'Billing',
       'Numbered pro-forma invoices between the quotation and the tax invoice; convert a quotation to the invoice – the whole of it, a percentage '
       'or an amount with or without VAT, with all its lines or one line with a description.',
       regs=('proforma',), in_use=lambda: ProForma.objects.count() + Invoice.objects.filter(kind='progress').count()),
]


# ------------------------------------------------------------------ v1.101.2 a simple start (keep this block last)
# A new company sees quotations and orders, deliveries, invoices and payment terms. Price books, split payment terms with early-payment
# discounts and the invoicing rule per order are features (Settings › Features); a company that already uses one keeps it.
from zeo.appkit.features import Feature as _F2, counts as _counts   # noqa: E402

for _f in app.features:   # the pack's example rule (volume discount) does not make the feature "in use"
    if _f.key == 'price_rules':
        _f.in_use = _counts(lambda: DiscountRule.objects.filter(pack='').count(), lambda: OrderLine.objects.filter(rule__isnull=False).count())
app.features += [
    _F2('price_books', 'Price books', 'Pricing', 'Price lists per customer group, currency or season, with quantity breaks; a % on the standard price. '
        "Off: the item's sales price.", regs=('price_book', 'price_item'), fields={'order': ('price_book',)}, in_use=_counts(_PB)),
    _F2('split_terms', 'Split payment terms and early-payment discount', 'Billing', 'A term in instalments (30 % advance, 70 % on delivery …) and a '
        'discount when paid early. Off: a term is a number of days.', regs=('term_line',), fields={'payment_term': ('instalments', 'discount_pct', 'discount_days')},
        in_use=_counts(lambda: _PT.objects.filter(discount_pct__gt=0).count(),
                       lambda: Order.objects.filter(payment_term__instalments__gt=1).count())),
    _F2('invoice_rule', 'Invoice rule per order', 'Billing', 'Choose on each order whether what is ordered or what is delivered is invoiced. '
        'Off: the rule of Settings for every order.', fields={'order': ('invoice_policy',)}, in_use=_counts(lambda: Order.objects.exclude(invoice_policy='').count())),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

# ------------------------------------------------------------------ v1.105.3 guided workflows (the status moved only by typing it in the form)
from zeo.appkit.flows import step as _st, steps as _steps   # noqa: E402
_steps(app, 'giftcard', [
    _st('block', 'Block', 'blocked', ('active',), style='danger'),
    _st('unblock', 'Unblock', 'active', ('blocked',)),
])


from . import app3  # noqa: E402,F401  v1.105.4 revisions, quotation reminders, free of charge / samples, WhatsApp and document links


# v1.107.14 (joined with QA 6/16 on 1.107.13) store staff deliver without prices: the order page keeps only what to deliver, the printed
# quotation / order is refused, and the Sales home shows them the orders to deliver – as Purchase does for the orders to receive
_order_extra_all = app.regs['order'].extra


import re as _re
_AMOUNT_PAREN = _re.compile(r'\s*\([^()]*\d[\d,]*\.\d{2}[^()]*\)')
_AMOUNT = _re.compile(r'\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2}')


def no_amounts(text):
    """v1.107.15 (QA 6/16 on 1.107.14) the amounts left out of a text shown to store staff: the credit-hold reason named the customer's
    overdue amount ("an invoice is 89 days overdue (grace 30 days; 2,580.90 overdue)")"""
    return _AMOUNT.sub('•••', _AMOUNT_PAREN.sub('', str(text))).strip() if text else text


def _order_extra_store(o, request):
    out = _order_extra_all(o, request)
    if store_only(request):
        out = {'tables': [t for t in (out.get('tables') or []) if isinstance(t, dict) and t.get('label') == 'Fulfilment'],
               'warnings': [no_amounts(w) for w in (out.get('warnings') or []) if 'argin' not in str(w)],
               'hold_reason': no_amounts(o.hold_reason), 'hold_reason_label': no_amounts(o.hold_reason),   # v1.107.15 the reason, not the amount
               'history': [dict(h, text=no_amounts(h.get('text'))) for h in app.history('order', o.pk)]}
    return out


app.regs['order'].extra = _order_extra_store
app.regs['order'].pdf_restricted = True
_dashboard_all = app.dashboard


def _dashboard_store(request):
    if not store_only(request):
        return _dashboard_all(request)
    t = today()
    qs = in_branches(Order.objects.filter(store_q(request, 'warehouse')), request)
    to_deliver = qs.filter(status__in=('confirmed', 'part_delivered'))
    late = to_deliver.filter(delivery_date__lt=t)
    return {'cards': [{'label': 'Orders to deliver', 'value': to_deliver.count(), 'link': 'r/order?status=confirmed'},
                      {'label': 'Late deliveries', 'value': late.count(), 'tone': 'bad' if late.exists() else 'ok'}],
            'lists': [{'title': 'To deliver', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.partner}',
                                                                         'sub': f'due {d(o.delivery_date)}' if o.delivery_date else ''}
                                                                        for o in to_deliver.select_related('partner').order_by('delivery_date', 'pk')[:10]]}]}


app.dashboard = _dashboard_store
