"""v1.102.0 – the ZEO documents of every app that can go to another system (and be read by it through API v1).

Each document is turned into one neutral form – the "ZEO document" – that every connector reads and that API v1 returns:

    {"zeo": {"company", "doc", "app", "id", "number"}, "type": "purchase_order", "number", "date", "status", "currency",
     "partner": {"id", "number", "name", "tax_id", "email", "phone", "address", "city", "country", "role"},
     "warehouse": {"id", "code", "name"},
     "lines": [{"item": {"id", "number", "code", "name", "barcode", "uom", "kind"}, "description", "qty", "price", "discount",
                "tax_code", "tax_rate", "net", "vat", "account"}],
     "net", "vat", "total", "fields": {what is special to the document}}

Spec(...) says where the parts are on the model. `lock_states` are the states ZEO may not reach after a hand-off (the document
continues in the other system); `downstream` are the documents that may not be made in ZEO from a handed-off one (a receipt or bill
of a purchase order handed to Odoo); `apply` is what the status read back changes on the ZEO document."""
from datetime import date, datetime
from decimal import Decimal

from django.apps import apps
from django.db import connection

ANY = '*'   # a trigger: every save (masters, employees)


def _get(obj, path, default=None):
    cur = obj
    for p in path.split('.'):
        if cur is None:
            return default
        try:
            cur = getattr(cur, p)
        except Exception:   # noqa: BLE001
            return default
        if callable(cur) and not hasattr(cur, '_meta'):
            try:
                cur = cur()
            except Exception:   # noqa: BLE001
                return default
    return default if cur is None else cur


def plain(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if hasattr(v, '_meta'):
        return str(v)
    return v


def _f(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ------------------------------------------------------------------ the parts
def party(obj, role='customer'):
    """a customer / supplier / tenant / any party as one dict (ZeoMasters.Partner, ZeoProperty.Party, ZeoProjects.Customer …)"""
    if obj is None:
        return None
    lbl = obj._meta.label
    out = {'id': obj.pk, 'ref': ('p:%s' % obj.pk) if lbl == 'ZeoMasters.Partner' else f'{lbl}:{obj.pk}', 'role': role,
           'number': str(_get(obj, 'number') or _get(obj, 'code') or ''), 'name': str(_get(obj, 'name') or _get(obj, 'company_name') or obj),
           'tax_id': str(_get(obj, 'tax_id') or _get(obj, 'trn') or _get(obj, 'tax_number') or ''),
           'email': str(_get(obj, 'email') or ''), 'phone': str(_get(obj, 'mobile') or _get(obj, 'phone') or ''),
           'address': str(_get(obj, 'address') or ''), 'city': str(_get(obj, 'city') or ''),
           'country': str(_get(obj, 'country_code') or _get(obj, 'country') or ''), 'is_company': _get(obj, 'kind') == 'company' or _get(obj, 'party_type') == 'company'}
    if lbl == 'ZeoMasters.Partner':
        out['external_ids'] = obj.external_ids or {}
    return out


def item(p):
    if p is None:
        return None
    return {'id': p.pk, 'ref': f'i:{p.pk}', 'number': p.number or '', 'code': p.code or '', 'name': p.name, 'barcode': p.barcode or '',
            'uom': str(p.uom) if p.uom_id else '', 'kind': p.kind, 'service': p.kind in ('service', 'fee', 'charge'), 'tax_code': p.tax.code if p.tax_id else '',
            'sale_price': _f(p.sale_price), 'cost_price': _f(p.purchase_price or p.cost_price), 'hs_code': p.hs_code or ''}


def warehouse(w):
    return {'id': w.pk, 'ref': f'w:{w.pk}', 'code': w.code, 'name': w.name} if w is not None else None


_PRODUCTS = {}


def product(pid):
    if not pid:
        return None
    try:
        from ZeoMasters.models import Product
        return Product.objects.select_related('uom', 'tax').filter(pk=int(pid)).first()
    except (TypeError, ValueError):
        return None


def _tax_rate(code):
    if not code:
        return None
    try:
        from ZeoMasters.models import TaxCode
        t = TaxCode.objects.filter(code=code).first()
        return _f(t.rate) if t else None
    except Exception:   # noqa: BLE001
        return None


def line(*, prod=None, description='', qty=0, price=0, discount=0, tax_code='', tax_rate=None, net=None, vat=None, **more):
    q, pr, dc = _f(qty), _f(price), _f(discount)
    n = _f(net) if net is not None else round(q * pr * (1 - dc / 100), 2)
    out = {'item': item(prod), 'description': str(description or (prod.name if prod else '')), 'qty': q, 'price': pr, 'discount': dc,
           'tax_code': tax_code or (prod.tax.code if prod is not None and prod.tax_id else ''), 'net': n}
    out['tax_rate'] = _f(tax_rate) if tax_rate is not None else _tax_rate(out['tax_code'])
    if out['tax_rate'] is None and vat is not None and n:   # a code of the app's own (SR-P …): the rate from the line's VAT
        out['tax_rate'] = round(_f(vat) * 100 / n, 2)
    out['vat'] = _f(vat) if vat is not None else round(n * (out['tax_rate'] or 0) / 100, 2)
    out.update({k: plain(v) for k, v in more.items()})
    return out


def rel_lines(accessor, prod='product', description='description', qty='qty', price='price', discount='discount', tax='tax_code', net='net', vat='vat',
              rate=None, more=None, where=None):
    def build(obj):
        out = []
        qs = getattr(obj, accessor).all()
        if where:
            qs = qs.filter(**where)
        for ln in qs:
            if getattr(ln, 'row_type', 'item') not in (None, '', 'item', 'line', 'product'):
                continue   # section / note rows
            t = _get(ln, tax) if tax else ''
            out.append(line(prod=_get(ln, prod) if prod else None, description=_get(ln, description, '') if description else '', qty=_get(ln, qty, 0),
                            price=_get(ln, price, 0) if price else 0, discount=_get(ln, discount, 0) if discount else 0,
                            tax_code=(t.code if hasattr(t, 'code') else str(t or '')), tax_rate=_get(ln, rate) if rate else (_f(t.rate) if hasattr(t, 'rate') else None),
                            net=_get(ln, net) if net else None, vat=_get(ln, vat) if vat else None,
                            **{k: _get(ln, v) for k, v in (more or {}).items()}))
        return out
    return build


def json_lines(field, order_attr=None):
    """lines kept as JSON on the document: {product, qty, note}, {line (an order line), qty, price} or {description, qty, price}"""
    def build(obj):
        out = []
        parent = _get(obj, order_attr) if order_attr else None
        by_line = {ln.pk: ln for ln in parent.lines.select_related('product', 'product__tax', 'product__uom')} if parent is not None else {}
        for x in getattr(obj, field) or []:
            if not isinstance(x, dict):
                continue
            ol = by_line.get(int(x['line'])) if x.get('line') and str(x['line']).isdigit() else None
            if ol is not None:
                out.append(line(prod=ol.product, description=ol.description, qty=x.get('qty') or 0, price=x.get('price') if x.get('price') not in (None, '') else ol.price,
                                discount=ol.discount, tax_code=ol.tax_code, order_line=ol.pk))
            else:
                p = product(x.get('product') or x.get('product_id') or x.get('item_id'))
                out.append(line(prod=p, description=x.get('description') or x.get('note') or '', qty=x.get('qty') or 0, price=x.get('price') or x.get('unit_cost') or 0,
                                tax_code=x.get('tax_code') or ''))
        return out
    return build


# ------------------------------------------------------------------ the specs
class Spec:
    def __init__(self, key, app, label, model, type, *, number='number', date='date', partner=None, role='customer', lines=None, totals=('net', 'vat', 'total'),
                 currency='currency', warehouse=None, status='status', triggers=None, default=None, where=None, typer=None, downstream=(), lock_states=(),
                 apply=None, fields=None, branch='branch', number_fn=None, partner_fn=None, kit=None, create=None, note=''):
        self.key, self.app, self.label, self.model_label, self.type = key, app, label, model, type
        self.number, self.date, self.partner, self.role, self.lines, self.totals = number, date, partner, role, lines, totals
        self.currency, self.warehouse, self.status, self._triggers, self.default = currency, warehouse, status, triggers, default
        self.where, self.typer, self.downstream, self.lock_states, self.apply = where or {}, typer, downstream, lock_states, apply or {}
        self.fields, self.branch, self.number_fn, self.partner_fn, self.kit, self.create, self.note = fields or {}, branch, number_fn, partner_fn, kit, create, note

    @property
    def model(self):
        try:
            return apps.get_model(*self.model_label.split('.'))
        except LookupError:
            return None

    def triggers(self):
        """the states that may send it: [(value, label)]"""
        if self._triggers is not None:
            return list(self._triggers)
        m = self.model
        try:
            f = m._meta.get_field(self.status)
            return [(ANY, 'Every time it is saved')] + [(str(k), str(v)) for k, v in f.choices]
        except Exception:   # noqa: BLE001
            return [(ANY, 'Every time it is saved')]

    def matches(self, obj):
        for k, v in self.where.items():
            if callable(v):   # v1.105.2 a test of the record (a Property invoice is sent on its invoice date)
                if not v(obj):
                    return False
                continue
            cur = getattr(obj, k, None)
            if isinstance(v, (list, tuple, set)):
                if cur not in v:
                    return False
            elif cur != v:
                return False
        return True

    def db_filter(self, qs):
        """v1.106.9 the `where` of the spec as a database filter. A test of the record (a callable, v1.105.2) is not a field: it is
        applied through its `q` (a Q made when the query runs) when it has one, and is left to matches() otherwise – before, the callable
        went into .filter() and API v1 /erp/property.bill/ and "Send the earlier ones" of Property bills ended in a server error."""
        for k, v in self.where.items():
            if callable(v):
                qf = getattr(v, 'q', None)
                if qf is not None:
                    qs = qs.filter(qf())
                continue
            qs = qs.filter(**({f'{k}__in': v} if isinstance(v, (list, tuple, set)) else {k: v}))
        return qs

    def state_of(self, obj):
        return str(getattr(obj, self.status, '') or '') if self.status else ''

    def number_of(self, obj):
        if self.number_fn:
            return str(self.number_fn(obj) or obj.pk)
        return str(_get(obj, self.number) or obj.pk) if self.number else str(obj.pk)

    def doc_type(self, obj):
        return self.typer(obj) if self.typer else self.type

    def branch_id(self, obj):
        return getattr(obj, f'{self.branch}_id', None) if self.branch else None

    def build(self, obj):
        """the neutral ZEO document"""
        st = self.state_of(obj)
        out = {'zeo': {'company': getattr(connection, 'schema_name', ''), 'doc': self.key, 'app': self.app, 'id': obj.pk, 'number': self.number_of(obj)},
               'type': self.doc_type(obj), 'number': self.number_of(obj), 'date': plain(_get(obj, self.date)) if self.date else None, 'status': st}
        if self.currency:
            out['currency'] = str(_get(obj, self.currency) or '') or _company_currency()
        p = self.partner_fn(obj) if self.partner_fn else (_get(obj, self.partner) if self.partner else None)
        out['partner'] = party(p, self.role) if p is not None and hasattr(p, '_meta') else p
        if self.warehouse:
            out['warehouse'] = warehouse(_get(obj, self.warehouse))
        if self.lines:
            out['lines'] = self.lines(obj)
        if self.totals:
            n, v, t = (self.totals + (None, None, None))[:3]
            out['net'] = _f(_get(obj, n)) if n else round(sum(x['net'] for x in out.get('lines') or []), 2)
            out['vat'] = _f(_get(obj, v)) if v else round(sum(x['vat'] for x in out.get('lines') or []), 2)
            out['total'] = _f(_get(obj, t)) if t else round(out['net'] + out['vat'], 2)
        fl = {}
        for k, path in self.fields.items():
            val = path(obj) if callable(path) else _get(obj, path)
            fl[k] = plain(val) if not isinstance(val, (list, dict)) else val
        out['fields'] = fl
        return out


_CUR = {}


def _company_currency():
    s = getattr(connection, 'schema_name', '')
    if s not in _CUR:
        cur = 'AED'
        try:
            from ZeoLedger.models import LedgerSettings
            cur = getattr(LedgerSettings.objects.first(), 'currency', '') or cur
        except Exception:   # noqa: BLE001
            pass
        _CUR[s] = cur
    return _CUR[s]


def _pos_lines(shift):
    """the shift's sales by item (returns less) – one sales summary for the other system"""
    from django.db.models import Sum
    from ZeoPOS.models import SaleLine
    rows = (SaleLine.objects.filter(sale__shift=shift, sale__status='done').values('product', 'name', 'tax__code', 'tax_rate')
            .annotate(q=Sum('qty'), n=Sum('net'), v=Sum('vat')).order_by('name'))
    out = []
    for r in rows:
        q = _f(r['q'])
        out.append(line(prod=product(r['product']), description=r['name'], qty=q, price=round(_f(r['n']) / q, 4) if q else 0, tax_code=r['tax__code'] or '',
                        tax_rate=r['tax_rate'], net=r['n'], vat=r['v']))
    return out


def _pos_totals(shift):
    from django.db.models import Sum
    from ZeoPOS.models import SalePayment
    return [{'method': str(r['method__name'] or r['method__code'] or ''), 'amount': _f(r['a'])}
            for r in SalePayment.objects.filter(sale__shift=shift, sale__status='done').values('method__name', 'method__code').annotate(a=Sum('amount'))]


def _payslips(run):
    return [{'employee_code': p.employee.emp_code if p.employee_id else '', 'employee': str(p.employee) if p.employee_id else '', 'gross': _f(p.gross_salary),
             'deductions': _f(p.total_deductions), 'additions': _f(p.total_additions), 'net': _f(p.net_salary)}
            for p in run.payslips.select_related('employee')[:2000]]


def _journal_lines(e):
    return [{'account': ln.account.code if ln.account_id else '', 'account_name': ln.account.name if ln.account_id else '', 'description': ln.description or e.narration or '',
             'debit': _f(ln.debit), 'credit': _f(ln.credit), 'partner': party(ln.partner, 'partner') if ln.partner_id else None,
             'cost_centre': str(ln.cost_centre) if ln.cost_centre_id else '', 'tax_code': ln.tax.code if ln.tax_id else ''}
            for ln in e.lines.select_related('account', 'partner', 'cost_centre', 'tax')]


def _job_lines(job):
    return [line(prod=ln.product, description=ln.description or (str(ln.service) if ln.service_id else ''), qty=ln.qty, price=ln.price, discount=ln.discount,
                 tax_code=ln.tax_code, net=ln.net, vat=ln.vat, kind=ln.kind)
            for ln in job.lines.select_related('product', 'product__tax', 'service').exclude(status='declined')]


def _today():
    from zeo.appkit.engine import today
    return today()


def _prop_bill_lines(b):
    # v1.105.2 the VAT treatment of the billing record is the line's tax code (exempt residential rent went out as zero rated: no code, rate 0)
    return [line(description=b.description or (str(b.charge) if b.charge_id else 'Charge'), qty=1, price=b.amount, net=b.amount, vat=b.vat,
                 tax_code=getattr(b, 'vat_treatment', '') or '', tax_rate=round(_f(b.vat) * 100 / _f(b.amount), 2) if _f(b.amount) else 0,
                 period_from=b.period_from, period_to=b.period_to)]


def _mfg_lines(o):
    return [line(prod=m.component, qty=m.planned, description=m.note) for m in o.materials.select_related('component', 'component__tax')]


def _bill_dated(b):
    """a Property invoice goes out on its invoice date (v1.105.2)"""
    return not b.invoice_date or b.invoice_date <= _today()


def _bill_dated_q():
    from django.db.models import Q
    return Q(invoice_date__isnull=True) | Q(invoice_date__lte=_today())


_bill_dated.q = _bill_dated_q   # v1.106.9 the same test as a database filter (Spec.db_filter)


def _crm_partner(q):
    acc = _get(q, 'account')
    p = _get(acc, 'partner') if acc is not None else None
    return p if p is not None else (acc or _get(q, 'contact'))


SPECS = [
    # ---------------------------------------------------------------- masters (core)
    Spec('core.partner', 'core', 'Customer / supplier', 'ZeoMasters.Partner', 'partner', number='number', date=None, totals=None, currency='currency', branch=None,
         partner_fn=lambda p: p, role='partner', triggers=[(ANY, 'Every time it is saved'), ('active', 'Active')], default=ANY,
         fields={'roles': lambda p: sorted(set(list(p.roles or []) + (p.roles_text or '').replace(',', ' ').split())), 'credit_limit': 'credit_limit', 'payment_term': 'payment_term.name'}),
    Spec('core.item', 'core', 'Item', 'ZeoMasters.Product', 'item', number='number', date=None, totals=None, currency=None, status=None, branch=None,
         triggers=[(ANY, 'Every time it is saved')], default=ANY,
         fields={'item': lambda p: item(p), 'category': 'category.name', 'active': 'is_active', 'track_stock': 'track_stock'}),
    # ---------------------------------------------------------------- Purchase
    Spec('purchase.request', 'purchase', 'Purchase request', 'ZeoPurchase.Request', 'purchase_request', partner=None, lines=json_lines('lines'), totals=(None, None, None),
         currency=None, warehouse='warehouse', default='approved', downstream=(('ZeoPurchase.Order', 'request'), ('ZeoPurchase.Rfq', 'request')),
         lock_states=('ordered',), apply={'ordered': 'ordered', 'cancelled': 'cancelled'},
         fields={'needed_by': 'needed_by', 'department': 'department', 'requested_by': 'requested_by', 'note': 'note', 'source': 'source'}),
    Spec('purchase.order', 'purchase', 'Purchase order', 'ZeoPurchase.Order', 'purchase_order', partner='supplier', role='supplier', lines=rel_lines('lines'),
         warehouse='warehouse', default='approved', downstream=(('ZeoPurchase.Receipt', 'order'), ('ZeoPurchase.Bill', 'order'), ('ZeoPurchase.Return', 'order'), ('ZeoPurchase.Asn', 'order')),
         lock_states=('part_received', 'received', 'billed', 'closed', 'cancelled'), apply={'received': 'received', 'billed': 'billed', 'paid': 'closed', 'cancelled': 'cancelled'},
         fields={'expected_date': 'expected_date', 'supplier_ref': 'supplier_ref', 'payment_term': 'payment_term.name', 'request': 'request.number',
                 'incoterm': 'incoterm', 'kind': 'kind', 'notes': 'notes', 'project': 'project'}),
    Spec('purchase.receipt', 'purchase', 'Goods receipt', 'ZeoPurchase.Receipt', 'goods_receipt', number=None, number_fn=lambda r: r.stock_number or f'{r.order.number}/{r.pk}',
         partner='order.supplier', role='supplier', lines=json_lines('lines', 'order'), totals=(None, None, 'value'), currency='order.currency', branch=None,
         default='done', fields={'order': 'order.number', 'delivery_note': 'delivery_note', 'on_time': 'on_time', 'location': 'location'}),
    Spec('purchase.bill', 'purchase', 'Supplier bill', 'ZeoPurchase.Bill', 'purchase_bill', number=None, number_fn=lambda b: b.doc_number or b.supplier_ref or b.pk,
         partner='order.supplier', role='supplier', lines=json_lines('lines', 'order'), currency='order.currency', branch=None, default='open',
         typer=lambda b: 'purchase_debit' if b.kind == 'debit' else 'purchase_bill', apply={'paid': lambda b, d: _set_paid(b)},
         fields={'order': 'order.number', 'supplier_ref': 'supplier_ref', 'kind': 'kind'}),
    Spec('purchase.return', 'purchase', 'Supplier return', 'ZeoPurchase.Return', 'purchase_return', partner='order.supplier', role='supplier',
         lines=json_lines('lines', 'order'), totals=(None, None, 'total'), currency='order.currency', branch=None, default='done',
         fields={'order': 'order.number', 'reason': 'reason', 'debit_note': 'debit_number'}),
    # ---------------------------------------------------------------- Sales
    Spec('sales.quotation', 'sales', 'Sales quotation', 'ZeoSales.Order', 'sales_quotation', number_fn=lambda o: o.quote_number or o.number, partner='partner',
         lines=rel_lines('lines'), warehouse='warehouse', default='sent', where={'status': ('quote', 'sent', 'approval')},
         fields={'valid_until': 'valid_until', 'reference': 'reference', 'salesperson': 'seller', 'payment_term': 'payment_term.name', 'notes': 'notes'}),
    # v1.106.13 (QA 7/16) not the quotations: API v1 /erp/sales-order/ listed them as sales orders (number "1", status "quote")
    Spec('sales.order', 'sales', 'Sales order', 'ZeoSales.Order', 'sales_order', partner='partner', lines=rel_lines('lines'), warehouse='warehouse', default='confirmed',
         where={'status': ('confirmed', 'hold', 'credit', 'part_delivered', 'delivered', 'invoiced', 'closed', 'cancelled')},
         downstream=(('ZeoSales.Delivery', 'order'), ('ZeoSales.Invoice', 'order'), ('ZeoSales.TaxInvoice', 'order'), ('ZeoSales.Return', 'order')),
         lock_states=('part_delivered', 'delivered', 'invoiced', 'closed', 'cancelled'), apply={'delivered': 'delivered', 'invoiced': 'invoiced', 'paid': 'closed', 'cancelled': 'cancelled'},
         fields={'delivery_date': 'delivery_date', 'reference': 'reference', 'quote_number': 'quote_number', 'salesperson': 'seller',
                 'payment_term': 'payment_term.name', 'ship_to': 'ship_to_address', 'notes': 'notes'}),
    Spec('sales.delivery', 'sales', 'Delivery', 'ZeoSales.Delivery', 'delivery', number_fn=lambda d: d.number or d.stock_number or f'{d.order.number}/{d.pk}',
         partner='order.partner', lines=json_lines('lines', 'order'), totals=(None, None, 'value'), currency='order.currency', branch=None, default='shipped',
         fields={'order': 'order.number', 'carrier': 'carrier', 'tracking_no': 'tracking_no', 'ship_to': 'ship_to'}),
    Spec('sales.invoice', 'sales', 'Tax invoice / credit note', 'ZeoSales.TaxInvoice', 'sales_invoice', partner='partner',
         lines=rel_lines('lines', rate='vat_rate', more={'account': 'account_code'}), default='issued', typer=lambda i: 'credit_note' if i.kind == 'credit' else 'sales_invoice',
         apply={'paid': lambda i, d: _set_paid(i)}, fields={'due_date': 'due_date', 'order': 'order.number', 'original': 'original.number', 'reference': 'reference', 'trn': 'bill_to_trn'}),
    Spec('sales.return', 'sales', 'Customer return', 'ZeoSales.Return', 'sales_return', partner='order.partner', lines=json_lines('lines', 'order'), totals=(None, None, 'total'),
         currency='order.currency', branch=None, default='done', fields={'order': 'order.number', 'reason': 'reason', 'credit_note': 'credit_number'}),
    # ---------------------------------------------------------------- Inventory
    Spec('inventory.stock', 'inventory', 'Stock document', 'ZeoInventory.StockDoc', 'stock_document', partner='partner', role='partner',
         lines=rel_lines('lines', price='unit_cost', discount=None, tax=None, net='cost_amount', vat=None, more={'lot': 'lot', 'serial': 'serial', 'expiry': 'expiry'}),
         totals=(None, None, 'total_value'), warehouse='warehouse', default='posted',
         fields={'kind': 'kind', 'to_warehouse': lambda d: warehouse(d.to_warehouse), 'reference': 'reference', 'origin': 'origin_ref', 'note': 'note'}),
    # ---------------------------------------------------------------- Accounting
    Spec('accounting.journal', 'accounting', 'Journal entry', 'ZeoLedger.Entry', 'journal', partner='partner', role='partner', totals=(None, None, 'total'), default='posted',
         fields={'journal': 'journal.code', 'reference': 'reference', 'narration': 'narration', 'source': 'source', 'lines': _journal_lines}),
    Spec('accounting.document', 'accounting', 'Invoice / bill (Accounting)', 'ZeoLedger.Document', 'sales_invoice', partner='partner',
         lines=rel_lines('lines', tax='tax', more={'account': 'account.code'}), default='posted',
         typer=lambda d: {'invoice': 'sales_invoice', 'credit': 'credit_note', 'bill': 'purchase_bill', 'debit': 'purchase_debit'}.get(d.kind, 'sales_invoice'),
         fields={'kind': 'kind', 'due_date': 'due_date', 'supplier_ref': 'supplier_ref', 'reference': 'reference', 'balance': 'balance', 'trn': 'bill_to_trn'},
         # v1.106.9 hand-off: paid (or partly paid) in the other system shows on the ZEO invoice / bill, so open items, ageing and the
         # dashboard do not chase it (before: the status was read back but the document stayed "Posted" with its full balance)
         apply={'paid': lambda d, x: _ledger_paid(d, True), 'part_paid': lambda d, x: _ledger_paid(d, False)}),
    Spec('accounting.payment', 'accounting', 'Receipt / payment', 'ZeoLedger.Payment', 'payment', partner='partner', role='partner', totals=(None, None, 'amount'),
         default='posted', typer=lambda p: 'customer_payment' if p.kind == 'receipt' else ('supplier_payment' if p.kind == 'payment' else 'transfer'),
         fields={'kind': 'kind', 'method': 'method', 'journal': 'journal.code', 'reference': 'reference', 'cheque_no': 'cheque_no', 'cheque_date': 'cheque_date'}),
    # ---------------------------------------------------------------- Manufacturing
    Spec('manufacturing.production', 'manufacturing', 'Production order', 'ZeoMfg.ProductionOrder', 'production_order', date='start_date', currency=None,
         lines=_mfg_lines, totals=None, warehouse='warehouse', default='released', lock_states=('in_progress', 'done', 'closed'), apply={'done': 'done', 'cancelled': 'cancelled'},
         fields={'product': lambda o: item(o.product), 'qty': 'qty', 'bom': 'bom', 'due_date': 'due_date', 'source': 'source_ref', 'lot': 'lot'}),
    # ---------------------------------------------------------------- Garage
    Spec('garage.job', 'garage', 'Job card', 'ZeoGarage.Job', 'service_order', partner='customer', lines=_job_lines, currency=None, default='approved',
         lock_states=('in_progress', 'qc', 'ready', 'delivered'), apply={'done': 'ready', 'delivered': 'delivered', 'cancelled': 'cancelled'},
         fields={'vehicle': 'vehicle', 'odometer': 'odometer_in', 'concern': 'concern', 'promised': 'promised', 'insurer': 'insurer', 'claim_no': 'claim_no'}),
    # ---------------------------------------------------------------- POS
    Spec('pos.shift', 'pos', 'POS shift (sales summary)', 'ZeoPOS.Shift', 'sales_summary', date='business_date', currency=None, lines=_pos_lines, totals=None, branch=None,
         default='closed', triggers=[('closed', 'Closed'), ('posted', 'Posted')],
         fields={'store': 'store', 'register': 'register', 'cashier': 'cashier', 'z_no': 'z_no', 'payments': _pos_totals, 'over_short': 'over_short'}),
    # ---------------------------------------------------------------- CRM
    Spec('crm.opportunity', 'crm', 'Opportunity', 'ZeoCRM.Opportunity', 'opportunity', date=None, partner_fn=lambda o: _get(o, 'account.partner') or _get(o, 'account') or _get(o, 'contact'),
         totals=(None, None, 'value'), currency=None, default='won',
         fields={'title': 'title', 'contact': 'contact', 'stage': 'stage', 'pipeline': 'pipeline', 'expected_close': 'expected_close', 'owner': 'owner', 'source': 'source'}),
    Spec('crm.quotation', 'crm', 'CRM quotation', 'ZeoCRM.Quotation', 'sales_quotation', partner_fn=_crm_partner,
         lines=rel_lines('lines', price='unit_price', discount='discount_pct', tax='tax', net='net', vat='tax_amount'), totals=('subtotal', 'tax_total', 'total'), default='accepted',
         fields={'opportunity': 'opportunity.number', 'valid_until': 'valid_until', 'reference': 'reference', 'owner': 'owner'}),
    # ---------------------------------------------------------------- Property
    Spec('property.lease', 'property', 'Lease', 'ZeoProperty.Lease', 'lease', date='start', partner='party', role='tenant', totals=(None, None, 'annual_rent'), currency=None,
         default='active', fields={'unit': 'unit', 'start': 'start', 'end': 'end', 'annual_rent': 'annual_rent', 'deposit': 'deposit', 'payments': 'payments',
                                   'registration_ref': 'registration_ref'}),
    Spec('property.bill', 'property', 'Property bill', 'ZeoProperty.Bill', 'sales_invoice', date='invoice_date', partner='party', role='tenant', lines=_prop_bill_lines,
         totals=('amount', 'vat', 'total'), currency=None, default='issued', typer=lambda b: 'credit_note' if b.is_credit else 'sales_invoice',
         apply={'paid': lambda b, d: _set_paid(b, status='paid')}, fields={'unit': 'unit', 'lease': 'lease.number', 'due_date': 'due_date', 'charge': 'charge',
                                                                           'trn': 'party.trn', 'emirate': 'emirate', 'supply_date': 'period_from'},
         where={'vat_treatment': ('SR', 'ZR', 'EX'), '_dated': _bill_dated}),   # v1.105.2 supplies only: a security deposit or a government fee is not an e-invoice
    # ---------------------------------------------------------------- Maintenance, Assets
    Spec('maintenance.workorder', 'maintenance', 'Work order', 'ZeoMaintenance.WorkOrder', 'work_order', date='created_at', partner='vendor', role='supplier', totals=(None, None, 'estimate'),
         currency=None, default='assigned', lock_states=('done', 'closed'), apply={'done': 'done', 'cancelled': 'cancelled'},
         fields={'title': 'title', 'description': 'description', 'priority': 'priority', 'category': 'category', 'location': 'location', 'asset': 'asset', 'cost': 'cost'}),
    Spec('assets.asset', 'assets', 'Asset', 'ZeoAssets.AssetCard', 'asset', number='code', date='purchase_date', partner='supplier_partner', role='supplier',
         totals=(None, None, 'purchase_cost'), currency=None, default=ANY,
         fields={'name': 'name', 'category': 'category', 'serial_number': 'serial_number', 'location': 'location', 'book_value': 'book_value', 'accumulated': 'accumulated',
                 'life_months': 'life_months', 'method': 'method'}),
    # ---------------------------------------------------------------- Job Costing
    Spec('jobcosting.material_request', 'jobcosting', 'Material request (job)', 'ZeoJobCost.MaterialRequest', 'purchase_request', currency=None, branch=None,
         lines=rel_lines('lines', price=None, discount=None, tax=None, net=None, vat=None, description='note'), totals=None, warehouse='warehouse', default='approved',
         lock_states=('issued', 'ordered'), apply={'ordered': 'ordered', 'cancelled': 'rejected'}, fields={'job': 'job.number', 'package': 'package', 'needed_by': 'needed_by', 'note': 'note'}),
    Spec('jobcosting.job', 'jobcosting', 'Job (project)', 'ZeoJobCost.JobProfile', 'project', date='start_date', partner='partner', totals=(None, None, 'contract_value'),
         default='active', fields={'title': 'title', 'end_date': 'end_date', 'manager': 'manager', 'contract': 'contract', 'retention_pct': 'retention_pct'}),
    # ---------------------------------------------------------------- Projects, HR, Payroll, HSE
    Spec('projects.ticket', 'projects', 'Support ticket', 'ZeoProjects.Ticket', 'ticket', date='created_at', partner='customer', totals=None, currency=None, status='stage', branch=None,
         triggers=[(ANY, 'Every time it is saved')], default=ANY,
         fields={'subject': 'subject', 'description': 'description', 'priority': 'priority', 'category': 'category', 'assigned_to': 'assigned_to', 'contract': 'contract'}),
    Spec('hrms.employee', 'hrms', 'Employee', 'EmpManagement.emp_master', 'employee', number='emp_code', date='emp_joined_date', totals=None, currency=None, status=None,
         branch='emp_branch_id', triggers=[(ANY, 'Every time it is saved')], default=ANY,
         fields={'first_name': 'emp_first_name', 'last_name': 'emp_last_name', 'email': 'emp_company_email', 'mobile': 'emp_mobile_number_1', 'gender': 'emp_gender',
                 'branch': 'emp_branch_id', 'department': 'emp_dept_id', 'designation': 'emp_desgntn_id', 'active': 'is_active'}),
    Spec('payroll.run', 'payroll', 'Payroll run', 'PayrollManagement.PayrollRun', 'payroll', number='name', date='payment_date', totals=None, currency=None, default='approved',
         fields={'month': 'month', 'year': 'year', 'payslips': _payslips, 'branch': 'branch', 'department': 'department'}),
    Spec('hse.incident', 'hse', 'HSE incident', 'ZeoHSE.Incident', 'incident', date='occurred_at', totals=None, currency=None, branch=None, default='reported',
         fields={'title': 'title', 'description': 'description', 'category': 'category', 'site': 'site', 'severity': 'actual_severity', 'lost_days': 'lost_days'}),
]
BY_KEY = {s.key: s for s in SPECS}


def by_model(model):
    lbl = model._meta.label
    return [s for s in SPECS if s.model_label == lbl]


def _ledger_paid(doc, full):
    """v1.106.9 an Accounting invoice / bill handed off and paid in the other system: Paid (balance 0) or Partly paid.
    Only an open document changes; the receipt itself stays in the other system (its history says where it was paid)."""
    if doc.status not in ('posted', 'part_paid'):
        return
    if full:
        type(doc).objects.filter(pk=doc.pk).update(status='paid', balance=0)
    elif doc.status == 'posted':
        type(doc).objects.filter(pk=doc.pk).update(status='part_paid')


def _set_paid(obj, status=None):
    from django.utils import timezone
    vals = {}
    if hasattr(obj, 'paid') and hasattr(obj, 'total'):
        vals['paid'] = obj.total
    if hasattr(obj, 'paid_on'):
        vals['paid_on'] = timezone.localdate()
    if status:
        vals['status'] = status
    if vals:
        type(obj).objects.filter(pk=obj.pk).update(**vals)


def app_on(key):
    if key == 'core':
        return True
    try:
        from ZeoApps.services import active_keys
        return key in active_keys()
    except Exception:   # noqa: BLE001
        return True


def catalogue(only_active=True):
    out = []
    for s in SPECS:
        if s.model is None or (only_active and not app_on(s.app)):
            continue
        out.append({'key': s.key, 'app': s.app, 'label': s.label, 'type': s.type, 'triggers': [{'value': v, 'label': lb} for v, lb in s.triggers()],
                    'default': s.default or ANY, 'handoff': bool(s.downstream or s.lock_states), 'status_back': bool(s.apply),
                    'creatable': s.key in CREATABLE, 'path': s.key.replace('.', '-').replace('_', '-')})
    return out


def from_path(p):
    p = (p or '').strip('/').lower()
    for s in SPECS:
        if s.key.replace('.', '-').replace('_', '-') == p or s.key == p:
            return s
    return None


CREATABLE = ('core.partner', 'core.item', 'purchase.request', 'purchase.order', 'sales.quotation', 'maintenance.workorder')
