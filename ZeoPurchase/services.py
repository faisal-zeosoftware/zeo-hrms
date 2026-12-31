"""ZEO Purchase (v1.78.0) – prices, approvals, RFQ comparison, receipts through Inventory, bills through Accounting with the three-way
match, supplier returns, supplier performance."""
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import Bill, Order, OrderLine, PurchaseSettings, Quote, Receipt, Request, Return, Rfq, SupplierPrice

log = logging.getLogger(__name__)
D0 = Decimal('0')


class PurchaseError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def _feature(key):
    try:
        from zeo.appkit import features
        return features.on(app(), key)
    except Exception:   # noqa: BLE001
        return False


def must(cond, message, field=None):
    if not cond:
        raise PurchaseError(message, field)


def n(x):
    """a quantity or price as people write it: 70, 45.8 (not 70.0000)"""
    return f'{Decimal(x or 0).normalize():f}'


def r2(x):
    """money rounded to the company currency's decimals (v1.106.13: 3 for KWD, OMR, BHD – it was always 2)"""
    from zeo.money import rmoney
    return rmoney(x)


def settings():
    return one_warehouse(PurchaseSettings.get())


def one_warehouse(st):
    """v1.106.6 the only warehouse of the company is the default of the set-up (it was left empty – each order asked for it, a receipt or a
    delivery stopped with "Choose the warehouse"). Several warehouses: the set-up still says which one."""
    if st.default_warehouse_id is not None:
        return st
    try:
        from django.apps import apps as _ap
        W = _ap.get_model('ZeoInventory', 'Warehouse')
        with transaction.atomic():   # a missing table must not break the caller's transaction
            ids = list(W.objects.filter(is_active=True, is_transit=False, kind='internal').values_list('pk', flat=True)[:2])
    except Exception:   # noqa: BLE001 – Inventory not installed / not in this company
        return st
    if len(ids) == 1:
        type(st).objects.filter(pk=st.pk, default_warehouse__isnull=True).update(default_warehouse_id=ids[0])
        st.default_warehouse_id = ids[0]
    return st


def app():
    from .app import app as a
    return a


def ledger_amounts(res):
    """v1.101.2 the net, VAT and total of a document made in Accounting (the bill showed 0.00 net and VAT)"""
    total = Decimal(str(res['total']))
    if res.get('net') is not None:
        return Decimal(str(res['net'])), Decimal(str(res.get('vat') or 0)), total
    return total, Decimal('0'), total


def call(label, name, **kw):
    from zeo.appkit.engine import REGISTRY, AppError
    a = REGISTRY.get(label)
    if a is None or name not in a.hooks:
        return None
    try:
        return a.hooks[name](**kw)
    except AppError as e:
        raise PurchaseError(e.message, e.field)
    except Exception as e:   # the other app's own error – its message on the screen
        if hasattr(e, 'message'):
            raise PurchaseError(e.message, getattr(e, 'field', None))
        raise


def active(key, label):
    from zeo.appkit.engine import REGISTRY
    try:
        from ZeoApps.services import is_active
        return label in REGISTRY and is_active(key)
    except Exception:   # noqa: BLE001
        return False


def ledger_on():
    return active('accounting', 'ZeoLedger')


def inventory_on():
    return active('inventory', 'ZeoInventory')


# ------------------------------------------------------------------ v1.89.0 (#192) where the supplier bills are entered
def made_in():
    m = getattr(settings(), 'bills_in', 'ledger') or 'ledger'
    if m == 'ledger' and not ledger_on():   # v1.106.13 (H12) Purchase used alone: the bill is kept in Purchase until Accounting is on
        return 'export'
    return m


def must_billing():
    m = made_in()
    if m == 'ledger':
        must(ledger_on(), 'Switch on the Accounting app to enter supplier bills from Purchase (or choose where bills are entered in the Purchase set-up).')
    elif m == 'connected':
        from ZeoAccounting.trade_billing import connected_ok
        must(connected_ok(), 'Supplier bills go to the connected accounting – connect Odoo or Zoho Books in Accounting integration › Settings.')


def local_lines(lines):
    """the lines with net, VAT % and VAT (no Accounting document) → (lines, net, vat)"""
    out, net, vat = [], D0, D0
    for x in lines:
        q, pr, dc = Decimal(str(x.get('qty') or 0)), Decimal(str(x.get('price') or 0)), Decimal(str(x.get('discount') or 0))
        rate = vat_rate(x.get('tax_code'))
        n_ = r2(q * pr * (1 - dc / 100))   # v1.106.13 half-up as the order (half-even before: 0.125 → 0.12 on the bill, 0.13 on the order)
        v_ = r2(n_ * rate / 100)
        out.append({'product_id': x.get('product_id'), 'description': x.get('description') or '', 'qty': str(q), 'price': str(pr), 'discount': str(dc),
                    'tax_code': x.get('tax_code') or '', 'vat_rate': str(rate), 'net': str(n_), 'vat': str(v_), 'account_code': x.get('account_code') or ''})
        net += n_
        vat += v_
    return out, net, vat


def grni():
    """the goods-received-not-invoiced account of Inventory: a stock item's bill clears what the receipt put there"""
    try:
        from ZeoInventory import services as IS
        return str(IS.account('grni') or '2150')
    except Exception:   # noqa: BLE001
        return '2150'


def periodic():
    """v1.105.3 Inventory keeps periodic accounting (no stock journals; the closing stock JV at the month end)"""
    if not inventory_on():
        return False
    try:
        from ZeoInventory import services as IS
        return IS.settings().accounting_mode == 'periodic'
    except Exception:   # noqa: BLE001
        return False


def stock_account():
    """v1.105.3 the account of a stock item on a supplier bill or debit note: goods received not invoiced (perpetual – the receipt
    credited it) or Purchases (periodic – the receipt makes no journal, the closing stock JV adjusts the stock). Before, periodic bills
    went to GRNI too: it was never cleared and the purchases never reached the profit and loss."""
    if periodic():
        try:
            from ZeoInventory import services as IS
            return str(IS.account('purchases') or '5100')
        except Exception:   # noqa: BLE001
            return '5100'
    return grni()


def stock_line(ln):
    return bool(ln.product_id and ln.product.track_stock and not ln.is_service and inventory_on())


# ------------------------------------------------------------------ prices
def best_price(supplier, product, qty, on=None):
    """the supplier's price list: the lowest price valid at the date for the quantity; else the item's last purchase price / cost. v1.83.3.5 the
    prices of an active agreement come first"""
    on = on or timezone.localdate()
    sp = SupplierPrice.objects.filter(is_active=True, product=product, min_qty__lte=qty).filter(Q(date_from__isnull=True) | Q(date_from__lte=on)).filter(
        Q(date_to__isnull=True) | Q(date_to__gte=on)).filter(Q(agreement__isnull=True) | Q(agreement__status='active', agreement__date_from__lte=on))
    sp = sp.filter(Q(agreement__isnull=True) | Q(agreement__date_to__isnull=True) | Q(agreement__date_to__gte=on))
    if supplier is not None:
        ag = sp.filter(supplier=supplier, agreement__isnull=False).order_by('-min_qty', 'price').first()
        if ag is not None:
            return ag.price, ag
        mine = sp.filter(supplier=supplier, agreement__isnull=True).order_by('price').first()
        if mine is not None:
            return mine.price, mine
    return Decimal(product.purchase_price or product.cost_price or 0), None


def to_order_currency(price, cur, o):
    """v1.106.9 (bulk test gap 5): a default price (the supplier's price list in its currency, else the item's purchase price / cost in the
    company currency) in the currency of the order. A US-dollar order took the item's AED price as dollars: stock cost and the average
    cost went up 3.67 times."""
    price = Decimal(price or 0)
    oc = (getattr(o, 'currency', '') or '').upper()
    try:
        from ZeoLedger import services as LS
        base = LS.base_currency()
    except Exception:   # noqa: BLE001 – Accounting not installed: no rates to convert with
        return price
    src = (cur or '').upper() or base
    oc = oc or base
    if not price or src == oc:
        return price
    on = getattr(o, 'date', None) or timezone.localdate()
    try:
        return (price * LS.fx(src, on) / LS.fx(oc, on)).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
    except LS.LedgerError as ex:
        # v1.106.11 (1.106.10 bulk test N1): no rate of the order's currency on the order date – a message, not a server error (500)
        from zeo.appkit.engine import AppError
        raise AppError(f'{ex.message} Or type the price of the line in {oc}.', field='price')


def price_source(sp, product):
    """v1.83.3.5 where the price of a line came from"""
    if sp is None:
        return 'Last purchase price of the item' if product.purchase_price else 'Cost of the item'
    extra = []
    if sp.min_qty and sp.min_qty > 1:
        extra.append(f'from {n(sp.min_qty)}')
    if sp.moq:
        extra.append(f'MOQ {n(sp.moq)}')
    if sp.multiple:
        extra.append(f'multiples of {n(sp.multiple)}')
    tail = f' ({", ".join(extra)})' if extra else ''
    if sp.agreement_id:
        return f'Agreement {sp.agreement.number}: {Decimal(sp.price):,.2f}{tail}'
    return f'Price list of the supplier: {Decimal(sp.price):,.2f}{tail}'


def check_quantity(ln):
    """v1.83.3.5 the supplier's minimum order quantity and multiples"""
    if not (ln.product_id and ln.order.supplier_id):
        return
    _, sp = best_price(ln.order.supplier, ln.product, ln.qty, ln.order.date)
    if sp is None:
        sp = SupplierPrice.objects.filter(is_active=True, supplier=ln.order.supplier, product=ln.product).order_by('min_qty').first()
    if sp is None:
        return
    q = Decimal(ln.qty)
    must(not sp.moq or q >= sp.moq, f'{ln.product}: {ln.order.supplier} takes orders of at least {n(sp.moq)}.', 'qty')
    if sp.multiple:
        must((q / Decimal(sp.multiple)) == (q / Decimal(sp.multiple)).to_integral_value(), f'{ln.product}: {ln.order.supplier} sells in multiples of {n(sp.multiple)}.', 'qty')


def cheapest_supplier(product, qty, on=None):
    on = on or timezone.localdate()
    return SupplierPrice.objects.filter(is_active=True, product=product, min_qty__lte=qty).filter(Q(date_from__isnull=True) | Q(date_from__lte=on)).filter(
        Q(date_to__isnull=True) | Q(date_to__gte=on)).order_by('price', 'lead_days').first()



KNOWN_TAX = ('SR', 'ZR', 'EX', 'OS', 'SR-P', 'ZR-P', 'EX-P', 'RC', 'IM', 'BL', 'DZ')


def tax_known(code):
    """v1.106.13 (QA 4/16) a VAT code that does not exist ("XX9") was saved on a line with 0 VAT – it must be one of Accounting › Tax codes"""
    if not code:
        return True
    try:
        from ZeoLedger.models import Tax
        if Tax.objects.exists():
            if Tax.objects.filter(code=code).exists():
                return True
            try:
                return tax_of(code) is not None
            except NameError:
                return False
    except Exception:   # noqa: BLE001 – without Accounting: the standard codes
        pass
    return code in KNOWN_TAX


def vat_rate(code):
    if not code:
        return D0
    try:
        from ZeoLedger.models import Tax
        t = Tax.objects.filter(code=code).first() or tax_of(code)   # v1.106.9 a UAE-style code (SR-P) in a company of another country
        if t is not None:
            return Decimal(t.rate) if t.treatment in ('SR', 'BL') else D0
    except Exception:   # noqa: BLE001
        pass
    return Decimal(5) if code in ('SR', 'SR-P') else D0


def tax_of(code, use='purchase'):
    """v1.106.9 the company's active tax code of the treatment a UAE-style code names (SR-P → its standard-rated purchase code: SA-SRP 15 %,
    IN-GST18-P …). The Purchase lines, the subcontract orders of Sales and Manufacturing and the rebates said 'SR-P' – only the UAE pack has
    that code, so in Saudi Arabia, Oman, Bahrain and India the bill was refused ("no active standard-rated VAT code") and the order took 5 %."""
    from ZeoLedger.models import Tax
    tr = str(code or '').upper().split('-')[0]
    if tr not in ('SR', 'ZR', 'EX', 'OS', 'RC', 'IM'):
        return None
    return Tax.objects.filter(use=use, treatment=tr, is_active=True).order_by('id').first()


def default_tax_code():
    """v1.106.9 the company's own standard-rated purchase code (the UAE pack: SR-P)"""
    try:
        from ZeoLedger.models import Tax
        if Tax.objects.filter(code='SR-P', is_active=True).exists():
            return 'SR-P'
        t = tax_of('SR-P')
        return t.code if t is not None else 'SR-P'
    except Exception:   # noqa: BLE001
        return 'SR-P'


def item_tax_code(product):
    """v1.107.10 (QA 4/16) the purchase code of the item's own VAT treatment; '' = the standard code (default_tax_code). An exempt or
    zero-rated item was bought with 5 % input VAT; an out-of-scope item takes the company's out-of-scope purchase code, else exempt (0 %)."""
    try:
        from ZeoMasters.items import vat_treatment
        tr = vat_treatment(product)
        if tr == 'SR':
            return ''
        t = tax_of(tr) or (tax_of('EX') if tr == 'OS' else None)
        return t.code if t is not None else ''
    except Exception:   # noqa: BLE001
        return ''


def price_line(ln):
    o = ln.order
    p = ln.product
    if p is None and (getattr(ln, 'row_type', 'item') or 'item') == 'item' and ln.description:
        # v1.106.13 (H8) a line typed without an item (a subcontract, a charge) is never in stock: it is billed as ordered – it
        # said "Nothing to bill – receive first" and asked for a goods receipt of a service
        ln.is_service = True
    if p is not None:
        if not ln.description:
            ln.description = p.name
        if not ln.uom_id and p.uom_id:   # v1.106.6 the item's unit (the line was left without one – the receipt then took the base unit silently)
            ln.uom_id = p.uom_id
        ln.is_service = p.kind in ('service', 'non_stock') or not p.track_stock
        if not ln.tax_code and (_feature('reverse_charge') or _import_codes_on()):   # v1.83.3.6; v1.106.9 gap 16 – also whenever the books have IM / RC
            ln.tax_code = import_tax(o, ln)
        if not ln.price and ln.blanket_line_id:   # v1.83.3.5 a release: the blanket order's price
            ln.price, ln.agreement_id = ln.blanket_line.price, ln.blanket_line.agreement_id
            ln.price_source = f'Blanket order {ln.blanket_line.order.number}'
        if not ln.price:
            ln.price, sp = best_price(o.supplier, p, ln.qty, o.date)
            ln.price = to_order_currency(ln.price, (getattr(sp, 'currency', '') or '') if sp is not None else '', o)   # v1.106.9 gap 5
            ln.price_source = price_source(sp, p)
            ln.agreement_id = sp.agreement_id if sp is not None else None
    if not ln.tax_code and p is not None:
        ln.tax_code = item_tax_code(p)   # v1.107.10 the item's own tax (Exempt → EX-P, Zero-rated → ZR-P) – it was always 5 %
    if not ln.tax_code:
        ln.tax_code = default_tax_code()   # v1.106.9 the company's code (was always the UAE 'SR-P')
    ln.net = r2(Decimal(ln.qty) * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))
    ln.vat = r2(ln.net * vat_rate(ln.tax_code) / 100)
    return ln


def totals(o):
    net = vat = D0
    for ln in o.lines.all():
        net += ln.net
        vat += ln.vat
    o.net, o.vat, o.total = r2(net), r2(vat), r2(net + vat)
    o.save(update_fields=['net', 'vat', 'total'])
    return o


# ------------------------------------------------------------------ requests and RFQs
def request_to_rfq(req, suppliers=(), user=None):
    must(req.status == 'approved', 'Approve the request first.')
    rfq = Rfq.objects.create(number=app().next_number('rfq', 'RFQ', on=timezone.localdate()), date=timezone.localdate(), request=req, lines=[{'product': x['product'], 'qty': x['qty']} for x in req.lines or []],
                             reply_by=timezone.localdate() + timedelta(days=7))
    if suppliers:
        rfq.suppliers.set(suppliers)
    else:   # the suppliers who have a price for the items
        from ZeoMasters.models import Product
        ids = set(SupplierPrice.objects.filter(product_id__in=[x['product'] for x in rfq.lines]).values_list('supplier_id', flat=True))
        ids |= {p.preferred_supplier_id for p in Product.objects.filter(pk__in=[x['product'] for x in rfq.lines]) if p.preferred_supplier_id}
        rfq.suppliers.set(list(ids))
    return rfq


def compare(rfq):
    """per line: each supplier's price and the best; per supplier: total, lead time"""
    from ZeoMasters.models import Product
    lines = [x for x in rfq.lines if isinstance(x, dict) and x.get('product')] if isinstance(rfq.lines, list) else []   # v1.101.2 rows only
    names = {p.pk: str(p) for p in Product.objects.filter(pk__in=[x['product'] for x in lines])}
    rows = []
    for i, x in enumerate(lines):
        row = {'item': names.get(int(x['product']), x['product']), 'qty': float(x['qty'])}
        best = None
        for q in rfq.quotes.select_related('supplier'):
            prices = q.prices or []
            pr = Decimal(str(prices[i]['price'])) if i < len(prices) and prices[i].get('price') not in (None, '') else None
            row[str(q.supplier)] = float(pr) if pr is not None else None
            if pr is not None and (best is None or pr < best[0]):
                best = (pr, str(q.supplier))
        row['best'] = best[1] if best else ''
        rows.append(row)
    totals_ = [{'supplier': str(q.supplier), 'total': float(q.total), 'lead_days': q.lead_days, 'valid_until': q.valid_until} for q in rfq.quotes.select_related('supplier')]
    return rows, sorted(totals_, key=lambda t: t['total'])


def quote_total(q):
    tot = D0
    for i, x in enumerate(q.rfq.lines or []):
        prices = q.prices or []
        if i < len(prices) and prices[i].get('price') not in (None, ''):
            tot += Decimal(str(prices[i]['price'])) * Decimal(str(x['qty']))
    q.total = r2(tot)
    q.save(update_fields=['total'])
    return q


@transaction.atomic
def award(rfq, quote, user=None):
    """the purchase order to the chosen supplier at the quoted prices; the supplier's price list remembers them"""
    must(rfq.status in ('sent', 'compared', 'draft'), 'This RFQ is closed.')
    from ZeoMasters.models import Product
    o = Order.objects.create(supplier=quote.supplier, date=timezone.localdate(), supplier_ref=quote.reference, rfq=rfq, request=rfq.request, currency=quote.currency,
                             expected_date=timezone.localdate() + timedelta(days=quote.lead_days or 0), warehouse_id=getattr(rfq.request, 'warehouse_id', None) or settings().default_warehouse_id,
                             created_by=user)
    for i, x in enumerate(rfq.lines or []):
        price = Decimal(str((quote.prices or [])[i]['price'])) if i < len(quote.prices or []) else D0
        p = Product.objects.get(pk=int(x['product']))
        ln = OrderLine(order=o, product=p, qty=Decimal(str(x['qty'])), price=price)
        price_line(ln)
        ln.save()
        SupplierPrice.objects.update_or_create(supplier=quote.supplier, product=p, min_qty=0, defaults={'price': price, 'lead_days': quote.lead_days, 'currency': quote.currency})
    totals(o)
    rfq.status, rfq.awarded_to = 'awarded', quote.supplier
    rfq.save(update_fields=['status', 'awarded_to'])
    if rfq.request_id:
        Request.objects.filter(pk=rfq.request_id).update(status='ordered')
    return o


# ------------------------------------------------------------------ approval
def matrix_rules(o):
    """v1.83.3.5 the approval rules that apply to the order (amount, branch, department, item category, order type), by level"""
    from .models import ApprovalRule
    cats = set(o.lines.exclude(product__category__isnull=True).values_list('product__category_id', flat=True))
    out = []
    for r in ApprovalRule.objects.filter(is_active=True).order_by('level', 'min_amount', 'id'):
        if o.total < r.min_amount or (r.max_amount is not None and o.total > r.max_amount):
            continue
        if r.branch_id and r.branch_id != o.branch_id:
            continue
        if r.department and r.department.strip().lower() != (o.department or '').strip().lower():
            continue
        if r.category_id and r.category_id not in cats:
            continue
        if r.kind and r.kind != o.kind:
            continue
        out.append(r)
    return out


def levels_needed(o):
    st = settings()
    if st.approval_matrix:   # v1.83.3.5 level by level from the approval matrix (one approval per level)
        seen, out = set(), []
        for r in matrix_rules(o):
            key = f'rule:{r.pk}'
            if r.level in seen:
                continue
            seen.add(r.level)
            out.append(key)
        return out + _group_level(o)
    out = []
    if st.approve_amount is not None and o.total > st.approve_amount:
        out.append('pur_manager')
    if st.approve_amount_2 is not None and o.total > st.approve_amount_2:
        out.append('finance')
    return out + _group_level(o)


def _group_level(o):
    """v1.106.0 a group approval rule (Group view › Group approvals): above its amount the group approves last"""
    try:
        from django.db import connection
        from ZeoGroup.erp import rule_for
        return ['group'] if rule_for(connection.schema_name, o.total) is not None else []
    except Exception:   # noqa: BLE001 – no group tables / no group
        return []


@transaction.atomic
def submit(o, user=None):
    must(o.status == 'draft', 'Only a draft is submitted.')
    must(o.lines.exists(), 'Add the lines.')
    totals(o)
    st = settings()
    if st.rfq_min_quotes and st.approve_amount is not None and o.total > st.approve_amount:
        n = o.rfq.quotes.count() if o.rfq_id else 0
        must(n >= st.rfq_min_quotes, f'Orders above {st.approve_amount:,.2f} need {st.rfq_min_quotes} supplier quotes (request for quotation) – {n} received.')
    over = _budget_check(o)   # v1.83.1.3 budget control of Accounting (warn: noted on the order; block: refused)
    if not o.number:
        o.number = app().next_number('order', 'PO', on=o)
    if settings().approved_suppliers_only:   # v1.83.3.5 supplier onboarding
        must_supplier_ok(o.supplier)
    if o.kind == 'release':
        check_release(o)
    need = levels_needed(o)
    if o.version > 1 and o.total <= o.approved_total:   # v1.83.3.5 an amendment within the approved amount needs no new approval
        need = []
    o.status = 'approval' if need else 'approved'
    o.approval_note = ('Needs: ' + ', '.join(level_label(x) for x in need)) if need else ''
    if not need:
        o.approved_total = o.total
    if over:
        o.approval_note = (o.approval_note + ' ' if o.approval_note else '') + 'Over budget: ' + ' '.join(over)
        o.approval_note = o.approval_note[:255]
    o.save()
    if o.status == 'approval':
        notify_approvers(o)   # v1.106.9 (M2): the approvers were not told an order was waiting
    return o


def notify_approvers(o):
    """v1.106.9 (M2): a bell notice (and an e-mail) to everyone who may approve the order's next level."""
    try:
        done = {a['level'] for a in o.approvals or [] if a.get('version', 1) == o.version}
        left = [x for x in levels_needed(o) if x not in done]
        if not left or left[0] == 'group':
            return 0
        from tenant_users.permissions.models import UserTenantPermissions
        from ZeoGroup.services import drf_request
        from ZeoFlow.models import FlowNotification
        from . import app as PA
        n = 0
        from AccessControl.access import company_perms   # v1.106.13 the users of THIS company (the rights table is shared): every
        # login of the server was tried (735 on the test server, 1 s each – Submit timed out) and another company's administrators were told
        for p in company_perms().filter(profile__is_active=True).select_related('profile')[:500]:
            u = p.profile
            if u.pk in (getattr(o, 'created_by_id', None), getattr(o, 'buyer_id', None)) and not self_approval_allowed():
                continue
            roles = set()
            if p.is_superuser:   # v1.106.13 a system administrator has every right – their rights are not read (a login in many companies: 1 s each)
                roles = {'pur_manager', 'finance'}
            else:
                req = drf_request(u)
                try:
                    if PA.app.any(req, *PA.MGR):
                        roles.add('pur_manager')
                    if PA.finance(req):
                        roles.add('finance')
                except Exception:   # noqa: BLE001
                    pass
            if not may_approve(left[0], u, roles):
                continue
            title = f'Approval needed: purchase order {o.number}'
            msg = f'{o.supplier} · {o.total:,.2f} {o.currency or ""} is waiting for {level_label(left[0])}.'
            link = f'/main-sidebar/zeo-purchase/r/order/{o.pk}'
            FlowNotification.objects.create(recipient=u, title=title[:200], message=msg[:2000], link=link, model='ZeoPurchase.order', object_id=str(o.pk))
            if u.email:
                from django.conf import settings as S
                from django.core.mail import send_mail
                send_mail(title, msg + '\n\n' + (getattr(S, 'ZEO_APP_URL', '') or '').rstrip('/') + link, None, [u.email], fail_silently=True)
            n += 1
        return n
    except Exception:   # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('purchase approval notice')
        return 0


def _job_costing():
    """v1.94.0 Job Costing is active and one of the order's lines (or the order) is for a job"""
    try:
        from zeo.appkit.engine import other_app
        return other_app('ZeoJobCost') is not None
    except Exception:   # noqa: BLE001
        return False


def _for_a_job(o):
    """v1.101.0 the order (or one of its lines) is for a project that has a job in Job Costing"""
    pids = {getattr(o, 'project_id', None)}
    try:
        pids |= {x for x in o.lines.values_list('project_id', flat=True)}
    except Exception:   # noqa: BLE001 – lines without a project field
        pass
    for pid in [x for x in pids if x]:
        try:
            if call('ZeoJobCost', 'job_of_project', pid=pid) is not None:
                return True
        except Exception:   # noqa: BLE001
            return True   # not sure: Job Costing decides, as before
    return False


def _budget_check(o):
    """v1.83.1.3 the order against the control budget of Accounting – nothing when Accounting is not installed or the control is off;
    v1.93.0 (#165) and against the cost budget of its project"""
    out = []
    try:
        from ZeoLedger import group as G, services as LS
    except Exception:   # noqa: BLE001
        G = None
    if G is not None:
        try:
            out = list(G.check_po(o) or [])
        except LS.LedgerError as ex:
            must(False, ex.message)
    # v1.94.0 the job budget by work package and category – v1.101.0 only for an order of a project that has a job (with Job Costing
    # switched on, the orders of other projects lost their project budget check)
    jc = call('ZeoJobCost', 'budget_check', order=o) if _job_costing() and _for_a_job(o) else None
    if jc is not None:
        return out + list(jc)
    if getattr(o, 'project_id', None):
        try:
            from ZeoProjects import erp_links as EL
        except ImportError:
            return out
        try:
            m = EL.budget_check(o, settings().project_budget_check)
        except EL.LinkError as ex:
            must(False, ex.message.replace(' A manager can approve it anyway.', ' Raise the project budget or change the order.'))
            m = ''
        if m:
            out.append(m)
    return out


@transaction.atomic
def approve(o, user, roles):
    """roles: what the user is ({'pur_manager', 'finance'}); each level once, in order"""
    must(o.status == 'approval', 'Nothing to approve.')
    done = {a['level'] for a in o.approvals or [] if a.get('version', 1) == o.version}
    left = [x for x in levels_needed(o) if x not in done]
    must(left, 'Already approved.')
    lvl = left[0]
    must(may_approve(lvl, user, roles), f'This order waits for {level_label(lvl)}.')
    why = sod_problem(o, user)   # v1.106.9 (M1)
    must(not why, why)
    o.approvals = list(o.approvals or []) + [{'level': lvl, 'by': getattr(user, 'username', ''), 'by_id': getattr(user, 'pk', None),
                                              'at': timezone.now().isoformat(), 'version': o.version}]
    if len(left) == 1:
        o.status, o.approval_note = 'approved', ''
        o.approved_total = o.total
    else:
        o.approval_note = 'Needs: ' + ', '.join(level_label(x) for x in left[1:])
    o.save()
    if o.status == 'approval':
        notify_approvers(o)   # v1.106.9 (M2): the next level's approvers
    return o


# ------------------------------------------------------------------ receipts
def policy(o):
    return o.bill_policy or settings().bill_policy


@transaction.atomic
def receive(o, qtys=None, on=None, user=None, delivery_note='', asn=None, serials=None, lots=None):
    must(o.status in ('approved', 'sent', 'part_received'), 'Only an approved order is received.')
    on = on or timezone.localdate()
    # v1.106.13 (H3) goods cannot arrive before they were ordered – a receipt of 2 Dec was taken on the order of 3 Dec (stock and GRNI
    # dated before the order), as the returns of 1.106.11
    must(not o.date or on >= o.date, f'A receipt cannot be dated before its order ({o.date:%d/%m/%Y}).', 'date')
    st = settings()
    if asn is not None:   # v1.83.3.6 the quantities of the supplier's shipping notice
        must(asn.order_id == o.pk and asn.status == 'expected', 'This shipping notice is not expected on the order.')
        qtys = {str(x['line']): x['qty'] for x in asn.lines or []}
        delivery_note = delivery_note or asn.number
    lines, picked = [], []
    for ln in o.lines.select_related('product'):
        pend = pending(ln)
        left = Decimal(ln.qty) - ln.received - pend
        q = Decimal(str((qtys or {}).get(str(ln.pk)) or 0)) if qtys else left   # v1.93.1: a line not in the quantities is not received (it came in whole)
        if q <= 0:
            continue
        limit = Decimal(ln.qty) * (1 + Decimal(st.over_receipt or 0) / 100) - ln.received - pend
        must(q <= limit + Decimal('0.0001'), f'{ln.description}: at most {n(limit)} more can be received ({n(st.over_receipt)} % over the order).')
        picked.append((ln, q))
        if ln.product_id and ln.product.track_stock and not ln.is_service:
            price = Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100)
            # v1.105.3 serial numbers and lots received (a serial item could not be received from an order; a lot item without a lot
            # gets the next lot number in Inventory)
            sn = [str(x).strip() for x in ((serials or {}).get(str(ln.pk)) or []) if str(x).strip()]
            if sn:
                must(len(sn) == q and len(set(sn)) == len(sn), f'{ln.description}: enter the {n(q)} serial numbers received.', 'serials')
                lines += [{'product_id': ln.product_id, 'qty': 1, 'unit_cost': price, 'uom_id': ln.uom_id, 'serial': x} for x in sn]
            else:
                lines.append({'product_id': ln.product_id, 'qty': q, 'unit_cost': price, 'uom_id': ln.uom_id, 'lot': str((lots or {}).get(str(ln.pk)) or '').strip()})
    must(picked, 'Nothing left to receive.')
    if (st.receive_steps or '1') != '1':   # v1.83.3.6 received for the quality check: the stock comes in with what is accepted
        rc = Receipt.objects.create(order=o, date=on, delivery_note=delivery_note, lines=[{'line': ln.pk, 'qty': str(q)} for ln, q in picked], status='quality',
                                    on_time=not o.expected_date or on <= o.expected_date, created_by=user, asn=asn)
        if asn is not None:
            asn.status = 'received'
            asn.save(update_fields=['status'])
        return rc
    doc = None
    if lines and inventory_on():
        wh = o.warehouse_id or st.default_warehouse_id
        must(wh, 'Choose the warehouse of the order (or the default warehouse in the Purchase set-up).', 'warehouse')
        doc = call('ZeoInventory', 'post_doc', kind='receipt', warehouse_id=wh, lines=lines, date=on, partner_id=o.supplier_id,
                   reference=delivery_note or o.supplier_ref or o.number, origin_app='purchase', origin_ref=o.number, user=user,
                   currency=o.currency or '')   # v1.101.2 the order prices are in the order currency
    rc = Receipt.objects.create(order=o, date=on, stock_doc_id=(doc or {}).get('id'), stock_number=(doc or {}).get('number', ''), delivery_note=delivery_note,
                                lines=[{'line': ln.pk, 'qty': str(q)} for ln, q in picked], value=Decimal(str((doc or {}).get('value') or 0)),
                                on_time=not o.expected_date or on <= o.expected_date, created_by=user, asn=asn)
    if asn is not None:
        asn.status = 'received'
        asn.save(update_fields=['status'])
    for ln, q in picked:
        ln.received += q
        ln.save(update_fields=['received'])
    if doc:
        _special_reserve(o, picked, user)   # v1.95.0 (#236)
        _receipt_checks(o, [(ln, q) for ln, q in picked], rc, user)   # v1.97.0
    _status(o)
    return rc


def _receipt_checks(o, picked, rc, user=None):
    """v1.97.0 the receipt inspections of Manufacturing's quality control points for the goods that came in"""
    items = [(ln.product_id, q, '') for ln, q in picked if q and ln.product_id and ln.product.track_stock and not ln.is_service]
    if items:
        call('ZeoMfg', 'receipt_checks', items=items, reference=f'{o.number} {rc.stock_number or ""}'.strip()[:60], user=user)


def _special_reserve(o, picked, user=None):
    """v1.95.0 (#236) goods bought for a sales order (special order) are reserved to it as they come in"""
    wh = o.warehouse_id or settings().default_warehouse_id
    for ln, q in picked:
        if getattr(ln, 'for_sale_line', None) and q and ln.product_id and ln.product.track_stock:
            call('ZeoSales', 'special_received', sale_line_id=ln.for_sale_line, qty=q, warehouse_id=wh, user=user)


def _status(o):
    ls = list(o.lines.all())
    if o.status in ('cancelled', 'closed', 'draft', 'approval'):
        return o
    all_rec = all(ln.received >= ln.qty for ln in ls)
    any_rec = any(ln.received > 0 for ln in ls)
    all_bill = all(ln.billed_qty >= ln.qty for ln in ls)
    o.status = 'billed' if all_bill and all_rec else ('received' if all_rec else ('part_received' if any_rec else o.status))
    o.save(update_fields=['status'])
    return o


# ------------------------------------------------------------------ bills: the three-way match
def match(o, lines):
    """lines [{line, qty, price}] of the supplier's invoice against the order (price) and the receipts (quantity); tolerances from the set-up"""
    st = settings()
    out, problems = [], []
    pol = policy(o)
    for x in lines:
        ln = o.lines.get(pk=int(x['line']))
        q = Decimal(str(x['qty']))
        pr = Decimal(str(x.get('price') if x.get('price') not in (None, '') else ln.price))
        can = (Decimal(ln.qty) if (pol == 'ordered' or ln.is_service) else ln.received) - ln.billed_qty - (ln.returned if pol != 'ordered' else 0)
        qlim = can * (1 + Decimal(st.qty_tolerance or 0) / 100)
        plim = Decimal(ln.price) * (1 + Decimal(st.price_tolerance or 0) / 100)
        row = {'line': ln.pk, 'item': ln.description, 'ordered': float(ln.qty), 'received': float(ln.received), 'billed_before': float(ln.billed_qty),
               'bill_qty': float(q), 'order_price': float(ln.price), 'bill_price': float(pr), 'qty_ok': q <= qlim + Decimal('0.0001'), 'price_ok': pr <= plim + Decimal('0.000001')}
        if not row['qty_ok']:
            problems.append(f'{ln.description}: {n(q)} billed, {n(can)} received and not billed yet' + (f' (+{n(st.qty_tolerance)} % tolerance)' if st.qty_tolerance else '') + '.')
        if not row['price_ok']:
            problems.append(f'{ln.description}: price {pr:,.2f} above the order {Decimal(ln.price):,.2f}' + (f' (+{n(st.price_tolerance)} % tolerance)' if st.price_tolerance else '') + '.')
        out.append(row)
    return out, problems


@transaction.atomic
def _proj_dims(lines, o):
    """v1.93.0 (#165) the project dimension on the bill lines of a project's order – not on the goods-received clearing line (the receipt has
    no project: the stock is the project's cost when it is issued to it)"""
    if getattr(o, 'project_id', None):
        try:
            from ZeoProjects.erp_links import dims_for
            d = dims_for(o.project_id)
        except ImportError:
            d = {}
        if d:
            g = stock_account()
            for x in lines:
                if x.get('account_code') != g:
                    x['dims'] = {**d, **(x.get('dims') or {})}
    return lines


def _receipt_rate(o, ln):
    """v1.101.2 the rate the receipts of an order line were valued at (weighted by the quantity received)"""
    from django.apps import apps
    SD = apps.get_model('ZeoInventory', 'StockDoc')
    qty = val = D0
    for rc in o.receipts.exclude(stock_doc_id=None):
        q = sum((Decimal(str(x.get('accepted', x.get('qty')) or 0)) for x in (rc.inspection or rc.lines or []) if str(x.get('line')) == str(ln.pk)), D0)
        if not q:
            continue
        d = SD.objects.filter(pk=rc.stock_doc_id).first()
        qty += q
        val += q * Decimal(d.rate if d is not None and d.rate else 1)
    return val / qty if qty else None


def _bill_fx(o, lines, doc_id, on, user):
    """v1.101.2 a bill in another currency than the company's clears the goods-received-not-invoiced account at the bill's rate; the receipt
    put the goods there at the receipt's rate. The difference is a realised exchange difference – before, it stayed on GRNI for ever
    (and the GRNI tie-out never agreed for a foreign supplier)."""
    from django.apps import apps
    from ZeoLedger import services as LS
    doc = apps.get_model('ZeoLedger', 'Document').objects.filter(pk=doc_id).first()
    if doc is None or not o.currency or not doc.rate or Decimal(doc.rate) == 1 or periodic():   # v1.105.3 periodic: purchases at the bill's rate
        return None
    diff = D0
    for x in lines:
        ln = o.lines.get(pk=int(x['line']))
        if not stock_line(ln):
            continue
        q = min(Decimal(str(x['qty'])), max(ln.received - ln.billed_qty, D0))   # what was received before this bill (and not billed)
        rr = _receipt_rate(o, ln)
        if q <= 0 or rr is None:
            continue
        amt = q * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100)
        diff += r2(amt * Decimal(doc.rate)) - r2(amt * rr)
    diff = r2(diff)
    if not diff:
        return None
    g = LS.GLAccount.objects.filter(code=grni()).first()
    if g is None:
        return None
    loss = diff > 0   # the bill is worth more dirhams than the receipt: a loss
    ls = [{'account': g, 'debit': D0 if loss else -diff, 'credit': diff if loss else D0, 'partner': doc.partner, 'description': f'{o.number} receipt → bill {doc.number}'},
          {'account': LS.account('fx_loss' if loss else 'fx_gain'), 'debit': diff if loss else D0, 'credit': D0 if loss else -diff,
           'description': f'Exchange difference between the receipt and the bill ({o.currency})'}]
    j = LS.Journal.objects.filter(kind='fx').first() or LS.Journal.objects.filter(kind='general').first()
    return LS.make_entry(j, on, ls, narration=f'Exchange difference receipt → bill {o.number} / {doc.number}', reference=doc.number, source='purchase',
                         source_ref=f'billfx:{doc.pk}', partner=doc.partner, user=user, manager=True)


def _return_diff(o, picked, stock_value, doc_id, on, user):
    """v1.101.2 goods sent back leave the stock at their cost (the moving average); the debit note takes them off GRNI at the order price.
    The difference is a price variance – before, it stayed on GRNI (the GRNI tie-out never agreed after a return)."""
    from django.apps import apps
    from ZeoLedger import services as LS
    if periodic():   # v1.105.3 periodic: the stock leaving makes no journal – the debit note takes the purchase back
        return None
    d = apps.get_model('ZeoLedger', 'Document').objects.filter(pk=doc_id).first()
    rate = Decimal(d.rate) if d is not None and d.rate else Decimal(1)
    noted = sum((r2(q * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100) * rate) for ln, q in picked if stock_line(ln)), D0)
    diff = r2(abs(stock_value) - noted)   # + : more left GRNI's debit side (the stock out) than the note credited
    if not diff:
        return None
    g = LS.GLAccount.objects.filter(code=grni()).first()
    v = LS.GLAccount.objects.filter(code=(settings().variance_account or '5840')).first()
    if g is None or v is None:
        return None
    ls = [{'account': g, 'debit': D0 if diff > 0 else -diff, 'credit': diff if diff > 0 else D0, 'partner': d.partner if d else None,
           'description': f'{o.number} return: stock cost against the order price'},
          {'account': v, 'debit': diff if diff > 0 else D0, 'credit': D0 if diff > 0 else -diff, 'description': f'Price variance on the return of {o.number}'}]
    j = LS.Journal.objects.filter(kind='general').first()
    return LS.make_entry(j, on, ls, narration=f'Return to supplier {o.number}: cost against the order price', reference=d.number if d else o.number,
                         source='purchase', source_ref=f'retdiff:{doc_id}', user=user, manager=True)


def bill(o, supplier_ref, lines=None, on=None, user=None, force=False):
    """the supplier's bill in Accounting from the order: by default everything received (or ordered) and not billed, at the order price"""
    must(o.status in ('approved', 'sent', 'part_received', 'received'), 'Only an approved order is billed.')
    must_billing()   # v1.89.0 (#192)
    must(supplier_ref, "Enter the supplier's invoice number.", 'supplier_ref')
    dup = duplicate_bill(o.supplier_id, supplier_ref)   # v1.83.3.6 the same supplier invoice twice
    must(not dup, f'{o.supplier} invoice {supplier_ref} is entered already ({dup}).', 'supplier_ref')
    on = on or timezone.localdate()
    pol = policy(o)
    if not lines:
        lines = []
        for ln in o.lines.all():
            can = (Decimal(ln.qty) if (pol == 'ordered' or ln.is_service) else ln.received) - ln.billed_qty - (ln.returned if pol != 'ordered' else 0)
            if can > 0:
                lines.append({'line': ln.pk, 'qty': str(can), 'price': str(ln.price)})
    must(lines, 'Nothing to bill – receive first (the order is billed by what was received).' if pol == 'received' else 'Everything is billed.')
    rows, problems = match(o, lines)
    must(not problems or force, 'The bill does not match the order and the receipts: ' + ' '.join(problems))
    dl = []
    var_total = D0
    goods = D0
    for x in lines:
        ln = o.lines.get(pk=int(x['line']))
        bp = Decimal(str(x.get('price') or ln.price))
        q = Decimal(str(x['qty']))
        disc = 1 - Decimal(ln.discount or 0) / 100
        goods += r2(q * bp * disc)
        if stock_line(ln) and bp != Decimal(ln.price) and not periodic():   # v1.83.3.6 GRNI cleared at the order price; the difference to the price variance account
            dl.append({'product_id': ln.product_id, 'uom_id': ln.uom_id, 'description': ln.description, 'qty': x['qty'], 'price': ln.price, 'discount': ln.discount,
                       'tax_code': ln.tax_code, 'account_code': grni()})
            var = r2(q * (bp - Decimal(ln.price)) * disc)
            var_total += var
            dl.append({'description': f'Price variance – {ln.description} ({bp:,.2f} billed, {Decimal(ln.price):,.2f} ordered)', 'qty': 1 if var > 0 else -1, 'price': abs(var),
                       'tax_code': ln.tax_code, 'account_code': settings().variance_account or '5840'})
            continue
        dl.append({'product_id': ln.product_id, 'uom_id': ln.uom_id, 'description': ln.description, 'qty': x['qty'], 'price': bp, 'discount': ln.discount,
                   'tax_code': ln.tax_code, 'account_code': ln.account_code or (stock_account() if stock_line(ln) else '')})
    held = D0
    if o.retention_pct:   # v1.83.3.6 a retention held from the bill (outside VAT) on the retentions payable account
        held = r2(goods * Decimal(o.retention_pct) / 100)
        dl.append({'description': f'Retention {n(o.retention_pct)} % held – order {o.number}', 'qty': -1, 'price': held, 'tax_code': 'OS',
                   'account_code': retention_account()})
    _proj_dims(dl, o)   # v1.93.0 (#165)
    m = made_in()
    if m == 'ledger':
        res = call('ZeoLedger', 'make_doc', kind='bill', partner_id=o.pay_to_id or o.supplier_id, date=on,   # v1.89.0 (#196) Bill from / pay to
                   currency=o.currency, reference=o.number, supplier_ref=supplier_ref,
                   branch_id=o.branch_id, source='purchase', source_ref=o.number, user=user, lines=dl,
                   payment_term_id=o.payment_term_id,   # v1.89.0 (#198) the order's term; "on receipt" counts from the last receipt
                   delivery_date=max((r.date for r in o.receipts.all()), default=None))
        net_, vat_, total_ = ledger_amounts(res)   # v1.101.2
        b = Bill.objects.create(order=o, kind='bill', date=on, supplier_ref=supplier_ref, doc_id=res['id'], doc_number=res['number'], total=total_,
                                net=net_, vat=vat_, lines=lines, match=rows, retention=held, variance=var_total)
        _bill_fx(o, lines, res['id'], on, user)   # v1.101.2 the exchange difference between the receipt and the bill
    else:   # v1.89.0 (#192) the bill is entered in the connected accounting / the journal goes to the export
        dls, net_, vat_ = local_lines(dl)
        b = Bill.objects.create(order=o, kind='bill', date=on, supplier_ref=supplier_ref, total=net_ + vat_, net=net_, vat=vat_, lines=lines, match=rows,
                                made_in=m, doc_lines=dls, doc_number=supplier_ref[:30], retention=held, variance=var_total)
        from ZeoAccounting.trade_billing import make_journal
        make_journal('pur_bill', b.pk, connected=(m == 'connected'), user=user)
    if held:
        o.retention_held += held
        o.save(update_fields=['retention_held'])
    for x in lines:
        ln = o.lines.get(pk=int(x['line']))
        ln.billed_qty += Decimal(str(x['qty']))
        ln.save(update_fields=['billed_qty'])
    o.billed += b.total
    o.save(update_fields=['billed'])
    _status(o)
    if o.department.startswith('Production '):   # v1.96.0 (#250) a subcontractor's bill: its net is the production order's subcontract cost
        try:
            call('ZeoMfg', 'subcontract_billed', po_number=o.number, amount=goods, on=on, user=user, reference=supplier_ref)
        except Exception:   # noqa: BLE001 – Manufacturing not installed
            pass
    if o.advance_paid:   # v1.105.4 the advances paid on the order set against the bill
        from . import gaps as G
        G.apply_advances(o, user)
    return b


def receipt_groups(o, picked):
    """v1.105.3 {stock document of a receipt (None: not found): [(order line, quantity)]} – what goes back is taken from the newest
    receipts first, after what earlier returns took"""
    from collections import defaultdict
    recs = []
    for rc in o.receipts.exclude(stock_doc_id=None).order_by('-date', '-id'):
        q = defaultdict(lambda: D0)
        for x in rc.lines or []:
            try:
                q[int(x['line'])] += Decimal(str(x.get('qty') or 0))
            except (KeyError, TypeError, ValueError):
                pass
        recs.append((rc.stock_doc_id, q))
    groups = {}
    for ln, want in picked:
        skip, need = Decimal(ln.returned or 0), Decimal(want)
        for rid, qs in recs:
            have = qs.get(ln.pk, D0)
            used = min(have, skip)
            have, skip = have - used, skip - used
            t = min(have, need)
            if t > 0:
                groups.setdefault(rid, []).append((ln, t))
                need -= t
            if need <= 0:
                break
        if need > 0:
            groups.setdefault(None, []).append((ln, need))
    return groups


def _doc_warehouse(doc_id):
    if not doc_id:
        return None
    from django.apps import apps
    return apps.get_model('ZeoInventory', 'StockDoc').objects.filter(pk=doc_id).values_list('warehouse_id', flat=True).first()


@transaction.atomic
def do_return(rt, user=None):
    must(rt.status == 'draft', 'This return is done already.')
    o = rt.order
    # v1.106.11 goods cannot go back to the supplier before they were ordered and billed (a debit note dated before its bill)
    bl_ = o.bills.filter(kind='bill').order_by('-date').first()
    floor = max([d_ for d_ in (o.date, bl_.date if bl_ else None) if d_])
    must(rt.date and rt.date >= floor, f'A return cannot be dated before its {"bill" if bl_ and bl_.date > o.date else "order"} ({floor:%d/%m/%Y}).', 'date')
    stock, debit, picked = [], [], []
    for x in rt.lines or []:
        ln = o.lines.filter(pk=int(x['line'])).select_related('product').first()
        q = Decimal(str(x.get('qty') or 0))
        if ln is None or q <= 0:
            continue
        must(q <= ln.received - ln.returned, f'{ln.description}: at most {n(ln.received - ln.returned)} can be returned.')
        picked.append((ln, q))
        if ln.product_id and ln.product.track_stock and not ln.is_service:
            stock.append(ln)
        debit.append({'product_id': ln.product_id, 'uom_id': ln.uom_id, 'description': f'Return: {ln.description}', 'qty': q, 'price': ln.price, 'discount': ln.discount, 'tax_code': ln.tax_code,
                      'account_code': stock_account() if stock_line(ln) else ''})
    must(picked, 'Enter the quantities returned.')
    doc = None
    if stock and inventory_on():
        # v1.105.3 the goods go back against the receipt they came in on: from its lots and at its cost (before: the removal strategy chose
        # the lot and FIFO / LIFO took the oldest / newest stock, not the stock of the receipt returned)
        wh = o.warehouse_id or settings().default_warehouse_id
        nums, val = [], D0
        for rid, rows in receipt_groups(o, [(ln, q) for ln, q in picked if ln in stock]).items():
            d_ = call('ZeoInventory', 'post_doc', kind='return_out', warehouse_id=_doc_warehouse(rid) or wh, return_of_id=rid, date=rt.date, partner_id=o.supplier_id,
                      reference=o.number, origin_app='purchase', origin_ref=rt.number or o.number, user=user,
                      lines=[{'product_id': ln.product_id, 'qty': q, 'uom_id': ln.uom_id} for ln, q in rows])
            nums.append((d_ or {}).get('number', ''))
            val += Decimal(str((d_ or {}).get('value') or 0))
        doc = {'number': ', '.join(x for x in nums if x)[:30], 'value': val}
        rt.stock_number = doc['number']
    billed_any = any(ln.billed_qty > 0 for ln, _ in picked)
    if rt.debit_note and billed_any and made_in() != 'ledger':   # v1.89.0 (#192)
        dls, net_, vat_ = local_lines(debit)
        Bill.objects.create(order=o, kind='debit', date=rt.date, supplier_ref=f'RET-{rt.pk}', total=-(net_ + vat_), net=net_, vat=vat_, made_in=made_in(),
                            doc_lines=dls, doc_number=f'RET-{rt.pk}')
        bl = o.bills.filter(kind='debit').order_by('-id').first()
        from ZeoAccounting.trade_billing import make_journal
        make_journal('pur_bill', bl.pk, connected=(made_in() == 'connected'), user=user)
        rt.debit_number, rt.total = bl.doc_number, net_ + vat_
        o.billed -= net_ + vat_
        o.save(update_fields=['billed'])
    elif rt.debit_note and ledger_on() and billed_any:
        orig = o.bills.filter(kind='bill').order_by('-date', '-id').first()
        _proj_dims(debit, o)   # v1.93.0 (#165)
        res = call('ZeoLedger', 'make_doc', kind='debit', partner_id=o.pay_to_id or o.supplier_id, date=rt.date, currency=o.currency, reference=o.number,
                   supplier_ref=f'RET-{rt.pk}', source='purchase', source_ref=rt.number or o.number, original_id=orig.doc_id if orig else None, user=user, lines=debit)
        rt.debit_number, rt.total = res['number'], Decimal(str(res['total']))
        net_, vat_, total_ = ledger_amounts(res)   # v1.101.2 the same signs as a debit note made without Accounting
        Bill.objects.create(order=o, kind='debit', date=rt.date, supplier_ref=f'RET-{rt.pk}', doc_id=res['id'], doc_number=res['number'], total=-total_,
                            net=net_, vat=vat_)
        if stock and inventory_on() and doc:
            _return_diff(o, picked, Decimal(str(doc.get('value') or 0)), res['id'], rt.date, user)   # v1.101.2
        o.billed -= Decimal(str(res['total']))
        o.save(update_fields=['billed'])
    for ln, q in picked:
        ln.returned += q
        if rt.debit_note and billed_any:
            ln.billed_qty = max(D0, ln.billed_qty - q)
        ln.save(update_fields=['returned', 'billed_qty'])
    rt.status = 'done'
    if not rt.number:
        rt.number = app().next_number('return', 'PRT', on=rt)
    rt.save()
    return rt


# ------------------------------------------------------------------ from Inventory
@transaction.atomic
def from_reorder(user=None):
    """Inventory's reorder list (items to buy) → one approved purchase request"""
    must(inventory_on(), 'Switch on Inventory to use its reorder list.')
    from ZeoInventory import services as IS
    rows = [x for x in IS.suggestions() if x.get('source') != 'transfer' and x.get('order_qty')]
    must(rows, 'Nothing is below its reorder point.')
    req = Request.objects.create(number=app().next_number('request', 'PR', on=timezone.localdate()), date=timezone.localdate(), requested_by=user, source='reorder', status='approved',
                                 lines=[{'product': x.get('item_id'), 'qty': str(x['order_qty']), 'note': f'Reorder ({x.get("warehouse", "")})'} for x in rows])
    return req


@transaction.atomic
def order_from_request(req, user=None, supplier=None):
    """an approved request → purchase orders grouped by the cheapest supplier of each item (its price list) or the item's preferred supplier.
    v1.106.13 (H2) the buyer may name the supplier: it takes the items that have no supplier price and no preferred supplier – before,
    the order stopped and the buyer had to edit each item first"""
    must(req.status == 'approved', 'Approve the request first.')
    from ZeoMasters.models import Product
    by_sup = {}
    for x in req.lines or []:
        p = Product.objects.get(pk=int(x['product']))
        q = Decimal(str(x['qty']))
        sp = cheapest_supplier(p, q)
        sup = sp.supplier if sp else (p.preferred_supplier or supplier)
        must(sup is not None, f'{p}: no supplier – choose the supplier here, add its price in Purchase › Supplier prices or the preferred supplier on the item.')
        by_sup.setdefault(sup.pk, (sup, []))[1].append((p, q))
    made = []
    for sup, items in by_sup.values():
        o = Order.objects.create(supplier=sup, date=timezone.localdate(), request=req, warehouse=req.warehouse or settings().default_warehouse, branch=req.branch, created_by=user)
        for p, q in items:
            ln = OrderLine(order=o, product=p, qty=q)
            price_line(ln)
            ln.save()
        totals(o)
        made.append(o)
    req.status = 'ordered'
    req.save(update_fields=['status'])
    return made


def supplier_performance(date_from, date_to):
    from collections import defaultdict
    agg = defaultdict(lambda: {'orders': set(), 'receipts': 0, 'on_time': 0, 'days': [], 'spend': D0, 'returned': D0})
    for r in Receipt.objects.filter(date__gte=date_from, date__lte=date_to).select_related('order__supplier'):
        a = agg[r.order.supplier_id]
        a['name'] = str(r.order.supplier)
        a['orders'].add(r.order_id)
        a['receipts'] += 1
        a['on_time'] += 1 if r.on_time else 0
        a['days'].append((r.date - r.order.date).days)
    for o in Order.objects.filter(date__gte=date_from, date__lte=date_to).exclude(status__in=('draft', 'cancelled')).select_related('supplier'):
        a = agg[o.supplier_id]
        a['name'] = str(o.supplier)
        a['spend'] += o.net
    for rt in Return.objects.filter(date__gte=date_from, date__lte=date_to, status='done').select_related('order__supplier'):
        agg[rt.order.supplier_id]['returned'] += rt.total
    return [{'supplier': v.get('name', ''), 'spend': float(v['spend']), 'receipts': v['receipts'], 'on_time_pct': round(v['on_time'] * 100 / v['receipts'], 1) if v['receipts'] else None,
             'avg_lead_days': round(sum(v['days']) / len(v['days']), 1) if v['days'] else None, 'returned': float(v['returned'])} for v in agg.values()]


def bill_paid_from(doc):
    """v1.106.6 a supplier bill made in Accounting shows what Accounting paid of it (paid / fully paid on stayed 0 and empty – only a bill
    kept outside ZEO Accounting had them, by Record payment)"""
    if doc is None or doc.kind not in ('bill', 'debit') or doc.status in ('draft', 'cancelled'):
        return 0
    paid = r2(max(D0, Decimal(doc.total or 0) - Decimal(doc.balance or 0)))
    n_ = 0
    for b in Bill.objects.filter(doc_id=doc.pk, made_in='ledger'):
        if b.paid != paid or bool(b.paid_on) != (doc.balance <= Decimal('0.005')):
            b.paid = paid
            b.paid_on = (b.paid_on or timezone.localdate()) if doc.balance <= Decimal('0.005') else None
            b.save(update_fields=['paid', 'paid_on'])
            n_ += 1
    return n_


def sync_bills_paid():
    """v1.106.6 every open bill made in Accounting brought up to date (the daily run; bills paid before this version)"""
    from django.apps import apps as _ap
    try:
        Doc = _ap.get_model('ZeoLedger', 'Document')
    except LookupError:
        return 0
    ids = list(Bill.objects.filter(made_in='ledger', paid_on__isnull=True).exclude(doc_id=None).values_list('doc_id', flat=True))
    return sum(bill_paid_from(d) for d in Doc.objects.filter(pk__in=ids))


def daily():
    from django.utils import timezone as _tz
    out = {}
    try:
        out['bills_paid'] = sync_bills_paid()
    except Exception:   # noqa: BLE001
        log.exception('purchase bills paid')
    try:
        out['repeat_orders'] = len(repeat_orders(_tz.localdate()))
        out['suppliers_blocked'] = block_expired(_tz.localdate())
    except Exception:   # noqa: BLE001
        log.exception('purchase daily')
    from . import gaps as G   # v1.105.4 late orders chased
    out.update(G.daily())
    return out



# ------------------------------------------------------------------ v1.83.3.5 the approval matrix
def _rule(key):
    from .models import ApprovalRule
    return ApprovalRule.objects.filter(pk=int(key.split(':')[1])).first() if key.startswith('rule:') else None


def level_label(key):
    if key == 'group':   # v1.106.0
        return 'the group (Group view › Group approvals)'
    if key == 'pur_manager':
        return 'the purchase manager'
    if key == 'finance':
        return 'the finance manager'
    r = _rule(key)
    if r is None:
        return key
    who = str(r.approver) if r.approver_id else ('the purchase manager' if r.approver_role == 'pur_manager' else 'the finance manager' if r.approver_role == 'finance' else 'the approver')
    return f'{who} (level {r.level}: {r.name})'


def self_approval_allowed():
    """v1.106.9 (M1): Settings › Apps option "purchase_self_approval" ({"on": true}) lets the person who raised an order, or who
    approved an earlier level of it, approve it (small companies with one manager). Off by default."""
    try:
        from ZeoApps.models import CompanyOption
        o = CompanyOption.objects.filter(key='purchase_self_approval').first()
        return bool(o and (o.value or {}).get('on'))
    except Exception:   # noqa: BLE001
        return False


def sod_problem(o, user):
    """v1.106.9 (M1): segregation of duties – the buyer who raised the order cannot approve it, and one person approves one level."""
    if user is None or self_approval_allowed():
        return ''
    uid = getattr(user, 'pk', None)
    if uid and uid in (getattr(o, 'created_by_id', None), getattr(o, 'buyer_id', None)):
        return 'You raised this order – another approver must approve it.'
    if any(a.get('by_id') == uid or (a.get('by') and a.get('by') == getattr(user, 'username', None))
           for a in (o.approvals or []) if a.get('version', 1) == o.version):
        return 'You approved an earlier level of this order – the next level needs another approver.'
    return ''


def may_approve(key, user, roles):
    if key == 'group':   # v1.106.0 the group's owner / administrator / Group finance head
        from django.db import connection
        from ZeoGroup.erp import may_group_approve
        return may_group_approve(user, connection.schema_name)
    if key in ('pur_manager', 'finance'):
        return key in roles
    r = _rule(key)
    if r is None:
        return False
    if r.approver_id:
        return getattr(user, 'pk', None) == r.approver_id
    return (r.approver_role or 'pur_manager') in roles


# ------------------------------------------------------------------ v1.83.3.5 supplier onboarding
def required_docs():
    return [x.strip() for x in (settings().required_documents or '').split(',') if x.strip()]


def supplier_problems(partner, on=None):
    """what stops ordering from the supplier: not approved, a required document missing or expired"""
    from .models import SupplierProfile
    on = on or timezone.localdate()
    pr = SupplierProfile.objects.filter(partner=partner).first()
    out = []
    if pr is None or pr.status != 'approved':
        out.append(f'{partner} is not an approved supplier' + (f' ({pr.get_status_display().lower()})' if pr else '') + '.')
    if pr is not None:
        names = dict(pr.documents.model._meta.get_field('kind').choices)
        for k in required_docs():
            d = pr.documents.filter(kind=k).order_by('-expiry').first()
            if d is None:
                out.append(f'{names.get(k, k)} is missing.')
            elif d.expiry and d.expiry < on:
                out.append(f'{names.get(k, k)} expired on {d.expiry:%d/%m/%Y}.')
    return out


def must_supplier_ok(partner):
    pb = supplier_problems(partner)
    must(not pb, 'Not ordered: ' + ' '.join(pb))


@transaction.atomic
def approve_supplier(pr, user=None):
    must(pr.status in ('prospect', 'onboarding', 'blocked'), 'Already approved.')
    pr.status = 'approved'   # checked as approved, then the documents
    probs = [x for x in supplier_problems(pr.partner) if 'not an approved supplier' not in x]
    must(not probs, 'Not approved: ' + ' '.join(probs))
    must(all(d.checked for d in pr.documents.filter(kind__in=required_docs())), 'Check the required documents against their originals first.')
    pr.approved_by, pr.approved_at, pr.blocked_reason = user, timezone.now(), ''
    pr.save()
    return pr


def block_expired(on=None):
    """the daily run: an approved supplier whose required document has expired is blocked"""
    from .models import SupplierProfile
    on = on or timezone.localdate()
    n_ = 0
    for pr in SupplierProfile.objects.filter(status='approved'):
        probs = [x for x in supplier_problems(pr.partner, on) if 'expired' in x or 'missing' in x]
        if probs:
            pr.status, pr.blocked_reason = 'blocked', ' '.join(probs)[:200]
            pr.save(update_fields=['status', 'blocked_reason'])
            n_ += 1
    return n_


def expiring_documents(on, days=30):
    from .models import SupplierDocument
    return SupplierDocument.objects.filter(expiry__isnull=False, expiry__lte=on + timedelta(days=days)).select_related('profile__partner').order_by('expiry', 'pk')


# ------------------------------------------------------------------ v1.83.3.5 supplier agreements
def approve_agreement(ag):
    must(ag.status == 'draft', 'Only a draft agreement is approved.')
    must(ag.prices.exists(), 'Add the agreed prices (Supplier prices with the agreement).')
    if not ag.number:
        ag.number = app().next_number('agreement', 'SA', on=ag)
    ag.status = 'active'
    ag.save(update_fields=['number', 'status'])
    return ag


def agreement_use(ag):
    from django.db.models import Sum as _S
    q = OrderLine.objects.filter(agreement=ag).exclude(order__status__in=('draft', 'cancelled')).exclude(order__kind='blanket').aggregate(n=_S('net'))
    used = r2(q['n'] or 0)
    left = r2(Decimal(ag.commitment_amount) - used) if ag.commitment_amount else None
    return {'net': used, 'left': left, 'pct': round(float(used / ag.commitment_amount * 100), 1) if ag.commitment_amount else None}


def check_price_protection(o):
    """an order line above the agreed price of an agreement with price protection is refused"""
    for ln in o.lines.filter(agreement__isnull=False, agreement__price_protection=True).select_related('agreement', 'product'):
        sp = SupplierPrice.objects.filter(agreement=ln.agreement, product=ln.product, min_qty__lte=ln.qty).order_by('-min_qty').first()
        must(sp is None or Decimal(ln.price) <= Decimal(sp.price), f'{ln.product}: {Decimal(ln.price):,.2f} is above the price {Decimal(sp.price):,.2f} fixed by agreement {ln.agreement.number}.' if sp else '')


def rebate_due(ag, upto):
    end = min(ag.date_to or upto, upto)
    net = D0
    for b in Bill.objects.filter(order__supplier=ag.supplier, date__gte=ag.date_from, date__lte=end):
        doc = _doc(b.doc_id)
        if doc is not None:
            net += doc.net * (-1 if b.kind == 'debit' else 1)
    net = r2(net)
    pct = D0
    for t in sorted(ag.rebate_tiers or [], key=lambda x: Decimal(str(x.get('from') or 0))):
        if net >= Decimal(str(t.get('from') or 0)):
            pct = Decimal(str(t.get('percent') or 0))
    return {'volume': net, 'percent': pct, 'rebate': r2(net * pct / 100), 'due': r2(net * pct / 100 - ag.rebate_claimed)}


def _doc(doc_id):
    from django.apps import apps
    return apps.get_model('ZeoLedger', 'Document').objects.filter(pk=doc_id).first() if doc_id else None


@transaction.atomic
def claim_rebate(ag, upto, user=None):
    must(ag.status in ('active', 'expired'), 'Only an approved agreement earns a rebate.')
    must(ledger_on(), 'Switch on the Accounting app to claim the rebate.')
    r = rebate_due(ag, upto)
    if r['due'] <= 0:
        return None
    res = call('ZeoLedger', 'make_doc', kind='debit', partner_id=ag.supplier_id, date=upto, reference=ag.number, supplier_ref=f'REB-{ag.number}-{upto:%Y%m%d}',
               source='purchase', source_ref=ag.number, branch_id=ag.branch_id, user=user,
               lines=[{'description': f'Volume rebate {n(r["percent"])} % on {r["volume"]:,.2f} – agreement {ag.number} to {upto:%d/%m/%Y}', 'qty': 1, 'price': r['due'],
                       'tax_code': default_tax_code(), 'account_code': settings().rebate_account or '5100'}])
    ag.rebate_claimed += r['due']
    ag.save(update_fields=['rebate_claimed'])
    return res


# ------------------------------------------------------------------ v1.83.3.5 amendments with versions
def snapshot(o):
    return {'supplier': str(o.supplier), 'date': o.date.isoformat(), 'expected_date': o.expected_date.isoformat() if o.expected_date else None, 'net': str(o.net),
            'vat': str(o.vat), 'total': str(o.total), 'terms': o.terms,
            'lines': [{'id': ln.pk, 'item': ln.description, 'qty': str(ln.qty), 'price': str(ln.price), 'discount': str(ln.discount), 'net': str(ln.net)} for ln in o.lines.all()]}


@transaction.atomic
def amend(o, reason, user=None):
    """an approved order changed: the version as it was is kept, the order goes back to draft as the next version; within the approved amount
    it is approved again at once when submitted"""
    from .models import OrderVersion
    must(o.status in ('approved', 'sent', 'part_received'), 'Only an approved order is amended (a draft is just changed).')
    must((reason or '').strip(), 'Enter why the order is amended.', 'reason')
    OrderVersion.objects.create(order=o, version=o.version, by=user, reason=reason[:200], total=o.total, snapshot=snapshot(o))
    o.version += 1
    o.status, o.amend_reason, o.approval_note = 'draft', reason[:200], ''
    o.save(update_fields=['version', 'status', 'amend_reason', 'approval_note'])
    return o


def compare_versions(o):
    """the lines of the last kept version against the order now: [{item, was_qty, now_qty, was_price, now_price}]"""
    v = o.versions.order_by('-version').first()
    if v is None:
        return []
    was = {x['id']: x for x in v.snapshot.get('lines', [])}
    out = []
    for ln in o.lines.all():
        w = was.pop(ln.pk, None)
        if w is None or Decimal(w['qty']) != ln.qty or Decimal(w['price']) != ln.price:
            out.append({'item': ln.description, 'was_qty': w['qty'] if w else '', 'now_qty': str(ln.qty), 'was_price': w['price'] if w else '', 'now_price': str(ln.price)})
    for w in was.values():
        out.append({'item': w['item'], 'was_qty': w['qty'], 'now_qty': '0', 'was_price': w['price'], 'now_price': ''})
    return out


# ------------------------------------------------------------------ v1.83.3.5 blanket orders and releases
def released(bl, exclude_order=None):
    qs = OrderLine.objects.filter(blanket_line=bl).exclude(order__status='cancelled')
    if exclude_order is not None:
        qs = qs.exclude(order=exclude_order)
    return Decimal(qs.aggregate(s=Sum('qty'))['s'] or 0)


def check_release(o):
    b = o.blanket
    must(b is not None and b.kind == 'blanket', 'A release needs its blanket order.', 'blanket')
    must(b.status in ('approved', 'sent', 'part_received', 'received'), f'The blanket order {b.number} is not approved.')
    must(not b.blanket_until or o.date <= b.blanket_until, f'The blanket order {b.number} ended on {b.blanket_until:%d/%m/%Y}.' if b.blanket_until else '')
    for ln in o.lines.all():
        must(ln.blanket_line_id and ln.blanket_line.order_id == b.pk, f'{ln.description}: not on the blanket order {b.number}.')
        left = Decimal(ln.blanket_line.qty) - released(ln.blanket_line, o)
        must(Decimal(ln.qty) <= left, f'{ln.description}: only {n(left)} left on the blanket order {b.number}.')


@transaction.atomic
def release(b, qtys, on=None, user=None, expected=None):
    must(b.kind == 'blanket', 'Only a blanket order has releases.')
    on = on or timezone.localdate()
    o = Order.objects.create(kind='release', blanket=b, supplier=b.supplier, date=on, expected_date=expected, branch=b.branch, warehouse=b.warehouse, payment_term=b.payment_term,
                             currency=b.currency, department=b.department, incoterm=b.incoterm, terms=b.terms, created_by=user)
    k = 0
    for bl in b.lines.all():
        q = Decimal(str((qtys or {}).get(str(bl.pk), 0) or 0))
        if q <= 0:
            continue
        ln = OrderLine(order=o, product=bl.product, description=bl.description, qty=q, blanket_line=bl, tax_code=bl.tax_code, account_code=bl.account_code)
        price_line(ln)
        ln.save()
        k += 1
    must(k, 'Enter the quantities to release.')
    totals(o)
    check_release(o)
    o.approved_total = o.total   # the blanket was approved: its releases are too
    o.save(update_fields=['approved_total'])
    o.number = app().next_number('order', 'PO', on=o)
    o.status = 'approved'
    o.save(update_fields=['number', 'status'])
    return o


def blanket_rows(b):
    return [{'item': bl.description, 'ordered': bl.qty, 'released': released(bl), 'left': Decimal(bl.qty) - released(bl), 'price': bl.price} for bl in b.lines.all()]


# ------------------------------------------------------------------ v1.83.3.5 recurring purchase orders
def _add_months(d, k):
    import calendar
    m = d.month - 1 + k
    y = d.year + m // 12
    m = m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def _next(d, every):
    return d + timedelta(days=7) if every == 'week' else _add_months(d, {'month': 1, 'quarter': 3}[every])


@transaction.atomic
def repeat_orders(on, user=None):
    """the recurring orders whose next date has come: a copy as a draft with the same lines, submitted for approval"""
    made = []
    for o in Order.objects.filter(recur_next__isnull=False, recur_next__lte=on).exclude(recur_every='').exclude(status__in=('draft', 'cancelled')):
        while o.recur_next and o.recur_next <= on and (not o.recur_until or o.recur_next <= o.recur_until):
            c = Order.objects.create(supplier=o.supplier, date=o.recur_next, expected_date=o.recur_next + ((o.expected_date - o.date) if o.expected_date else timedelta(0)),
                                     branch=o.branch, warehouse=o.warehouse, payment_term=o.payment_term, currency=o.currency, department=o.department, terms=o.terms,
                                     notes=o.notes, kind=o.kind if o.kind != 'blanket' else 'standard', recur_of=o, created_by=user)
            for ln in o.lines.all():
                OrderLine.objects.create(order=c, product=ln.product, description=ln.description, qty=ln.qty, price=ln.price, discount=ln.discount, tax_code=ln.tax_code,
                                         net=ln.net, vat=ln.vat, is_service=ln.is_service, account_code=ln.account_code, price_source=f'Repeat of {o.number}')
            totals(c)
            submit(c, user)
            made.append(c)
            o.recur_next = _next(o.recur_next, o.recur_every)
            o.save(update_fields=['recur_next'])
    return made


# ------------------------------------------------------------------ v1.83.3.5 sealed tenders
def _fernet():
    import base64
    import hashlib
    from cryptography.fernet import Fernet
    from django.conf import settings as dj
    key = base64.urlsafe_b64encode(hashlib.sha256(('zeo-tender:' + dj.SECRET_KEY).encode()).digest())
    return Fernet(key)


def seal_bid(bid, prices, lead_days=None):
    """the bid kept encrypted until the tender is opened – nobody sees its prices before"""
    import json
    t = bid.tender
    must(t.status == 'open', 'The tender is not open for bids.')
    must(timezone.localdate() <= t.closing, f'Bids closed on {t.closing:%d/%m/%Y}.')
    must(len(prices or []) == len(t.lines or []), f'Enter a price for each of the {len(t.lines or [])} lines.')
    bid.sealed = _fernet().encrypt(json.dumps({'prices': [str(Decimal(str(x))) for x in prices], 'lead_days': lead_days}).encode()).decode()
    bid.prices, bid.total, bid.lead_days = [], None, None
    bid.save()
    return bid


@transaction.atomic
def open_tender(t, user=None, on=None):
    import json
    on = on or timezone.localdate()
    must(t.status == 'open', 'The tender is opened already.')
    must(on > t.closing, f'The tender opens after the closing date ({t.closing:%d/%m/%Y}).')
    f = _fernet()
    for b in t.bids.all():
        d = json.loads(f.decrypt(b.sealed.encode()).decode()) if b.sealed else {'prices': [], 'lead_days': None}
        b.prices = d['prices']
        b.lead_days = d.get('lead_days')
        b.total = r2(sum((Decimal(p) * Decimal(str(x['qty'])) for p, x in zip(b.prices, t.lines or [])), D0))
        b.save()
    t.status, t.opened_by, t.opened_at = 'opened', user, timezone.now()
    t.save(update_fields=['status', 'opened_by', 'opened_at'])
    score_tender(t)
    return t


def score_tender(t):
    """price score = lowest total / bid total × the price weight; each criterion = its score (0–10) / 10 × its weight"""
    bids = [b for b in t.bids.all() if b.total]
    if not bids:
        return []
    low = min(b.total for b in bids)
    for b in bids:
        sc = r2(Decimal(low) / Decimal(b.total) * Decimal(t.price_weight))
        for c in t.criteria or []:
            v = Decimal(str((b.scores or {}).get(c['name'], 0) or 0))
            must(D0 <= v <= 10, f'{b.supplier}: the score of {c["name"]} is from 0 to 10.')
            sc += r2(v / 10 * Decimal(str(c['weight'])))
        b.score = r2(sc)
        b.save(update_fields=['score'])
    return sorted(bids, key=lambda x: -x.score)


@transaction.atomic
def award_tender(t, bid, user=None):
    from ZeoMasters.models import Product
    must(t.status == 'opened', 'Open the tender first.')
    o = Order.objects.create(supplier=bid.supplier, date=timezone.localdate(), tender=t, created_by=user, warehouse_id=settings().default_warehouse_id,
                             expected_date=timezone.localdate() + timedelta(days=bid.lead_days or 0))
    for p_, x in zip(bid.prices, t.lines or []):
        ln = OrderLine(order=o, product=Product.objects.get(pk=int(x['product'])), qty=Decimal(str(x['qty'])), price=Decimal(p_), price_source=f'Tender {t.number}')
        price_line(ln)
        ln.save()
    totals(o)
    t.status, t.awarded_to = 'awarded', bid.supplier
    t.save(update_fields=['status', 'awarded_to'])
    return o



# ------------------------------------------------------------------ v1.83.3.6 receiving in steps: the quality check and the put-away
def pending(ln):
    q = D0
    for rc in Receipt.objects.filter(order_id=ln.order_id, status='quality'):
        for x in rc.lines or []:
            if int(x['line']) == ln.pk:
                q += Decimal(str(x['qty']))
    return q


@transaction.atomic
def quality(rc, accepted=None, reasons=None, user=None):
    """the quality check: what is accepted comes into stock (Inventory receipt) and counts as received; what is rejected is noted (to go back)"""
    must(rc.status == 'quality', 'This receipt is not waiting for the quality check.')
    o = rc.order
    stock, ins = [], []
    for x in rc.lines or []:
        ln = o.lines.select_related('product').get(pk=int(x['line']))
        rec = Decimal(str(x['qty']))
        acc = Decimal(str((accepted or {}).get(str(ln.pk), rec)))
        must(D0 <= acc <= rec, f'{ln.description}: accept 0 to {n(rec)}.')
        ins.append({'line': ln.pk, 'item': ln.description, 'received': str(rec), 'accepted': str(acc), 'rejected': str(rec - acc),
                    'reason': ((reasons or {}).get(str(ln.pk)) or '')[:120]})
        if acc and ln.product_id and ln.product.track_stock and not ln.is_service:
            stock.append({'product_id': ln.product_id, 'qty': acc, 'unit_cost': Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100)})
        ln.received += acc
        ln.save(update_fields=['received'])
    doc = None
    if stock and inventory_on():
        wh = o.warehouse_id or settings().default_warehouse_id
        must(wh, 'Choose the warehouse of the order (or the default warehouse in the Purchase set-up).', 'warehouse')
        doc = call('ZeoInventory', 'post_doc', kind='receipt', warehouse_id=wh, lines=stock, date=rc.date, partner_id=o.supplier_id,
                   reference=rc.delivery_note or o.supplier_ref or o.number, origin_app='purchase', origin_ref=o.number, user=user,
                   currency=o.currency or '')
    if doc:   # v1.95.0 (#236) what was accepted of a special order is reserved to the sales order
        _special_reserve(o, [(o.lines.select_related('product').get(pk=int(x['line'])), Decimal(x['accepted'])) for x in ins], user)
    rc.inspection = ins
    rc.stock_doc_id, rc.stock_number = (doc or {}).get('id'), (doc or {}).get('number', '')
    if doc:   # v1.97.0
        _receipt_checks(o, [(o.lines.select_related('product').get(pk=int(x['line'])), Decimal(x['accepted'])) for x in ins], rc, user)
    rc.value = Decimal(str((doc or {}).get('value') or 0))
    rc.status = 'putaway' if (settings().receive_steps or '1') == '3' else 'done'
    rc.save()
    _status(o)
    return rc


def put_away(rc, location):
    must(rc.status == 'putaway', 'This receipt is not waiting to be put away.')
    must((location or '').strip(), 'Enter where it was put away.', 'location')
    rc.location, rc.status = location.strip()[:60], 'done'
    rc.save(update_fields=['location', 'status'])
    return rc


def retention_account():
    """v1.107.21 (P2 round 1): the retentions payable account, made in the chart the first time (only the Contracting chart has 2120 –
    elsewhere the retention held from a bill fell back to the expense account and no liability was shown)"""
    code = (settings().retention_account or '').strip() or '2120'
    try:
        from ZeoLedger.closing import ensure_account
        ensure_account(code, 'Retention payable', 'current_liability', 'محتجزات دائنة')
    except Exception:   # noqa: BLE001 – ZEO Accounting not installed
        pass
    return code


# ------------------------------------------------------------------ v1.83.3.6 duplicate supplier invoices, holds and disputes, retentions released
def duplicate_bill(supplier_id, ref):
    ref = (ref or '').strip()
    if not ref:
        return ''
    try:   # v1.106.13 (QA 5/16): one user at a time per supplier and number – two bills of the same number at the same instant
        from zeo.appkit.engine import xact_lock
        xact_lock('ledger-supplier-ref', 'bill', supplier_id, ref.upper())   # the same key as Accounting's own check
    except Exception:
        pass
    b = Bill.objects.filter(order__supplier_id=supplier_id, kind='bill', supplier_ref__iexact=ref).first()
    if b is not None:
        return f'{b.doc_number} on {b.order.number}'
    try:
        from django.apps import apps
        d = apps.get_model('ZeoLedger', 'Document').objects.filter(partner_id=supplier_id, kind='bill', supplier_ref__iexact=ref).exclude(status__in=('draft', 'cancelled')).first()
        if d is not None:
            return d.number
    except LookupError:
        pass
    return ''


def hold_bill(b, reason, disputed=False):
    must(b.kind == 'bill', 'Only a bill is held.')
    must((reason or '').strip(), 'Enter the reason.', 'reason')
    b.status, b.hold_reason = ('disputed' if disputed else 'hold'), reason.strip()[:200]
    b.save(update_fields=['status', 'hold_reason'])
    return b


def release_bill(b):
    must(b.status in ('hold', 'disputed'), 'The bill is not held.')
    b.status, b.hold_reason = 'open', ''
    b.save(update_fields=['status', 'hold_reason'])
    return b


@transaction.atomic
def release_retention(o, amount=None, on=None, user=None, supplier_ref=''):
    must(ledger_on(), 'Switch on the Accounting app to enter supplier bills from Purchase.')
    left = r2(o.retention_held - o.retention_released)
    must(left > 0, 'No retention is held on this order.')
    amt = r2(Decimal(str(amount))) if amount not in (None, '') else left
    must(0 < amt <= left, f'At most {left:,.2f} is held.')
    on = on or timezone.localdate()
    ref = supplier_ref or f'RET-{o.number}-{Bill.objects.filter(order=o, supplier_ref__startswith=f"RET-{o.number}").count() + 1}'
    res = call('ZeoLedger', 'make_doc', kind='bill', partner_id=o.supplier_id, date=on, currency=o.currency, reference=o.number, supplier_ref=ref, branch_id=o.branch_id,
               source='purchase', source_ref=o.number, user=user,
               lines=[{'description': f'Retention released – order {o.number}', 'qty': 1, 'price': amt, 'tax_code': 'OS', 'account_code': retention_account()}])
    net_, vat_, total_ = ledger_amounts(res)   # v1.101.2
    b = Bill.objects.create(order=o, kind='bill', date=on, supplier_ref=ref, doc_id=res['id'], doc_number=res['number'], total=total_, net=net_, vat=vat_)
    o.retention_released += amt
    o.save(update_fields=['retention_released'])
    return b


# ------------------------------------------------------------------ v1.83.3.6 reverse charge on imports
def _import_codes_on():
    """v1.106.9 (bulk test gap 16): a VAT-registered company whose books have the import (IM) and reverse charge (RC) codes. Bills of suppliers in
    China and India took standard-rated 5 % input VAT (box 9) unless the "reverse charge" feature had been switched on."""
    try:
        from ZeoLedger import services as LS
        from ZeoLedger.models import Tax
        return bool(LS.settings().vat_registered) and Tax.objects.filter(code__in=('IM', 'RC'), is_active=True).count() == 2
    except Exception:   # noqa: BLE001
        return False


def import_tax(o, ln):
    """a supplier outside the UAE: imported services are reverse-charged (RC) and imported goods are declared at customs (IM) – Decree-Law 8/2017 Art. 48"""
    try:   # v1.106.9 gap 16: the country by its name too
        from ZeoMasters.accounting import country_code_of
        cc = country_code_of(o.supplier) if o.supplier_id else ''
    except Exception:   # noqa: BLE001
        cc = (getattr(o.supplier, 'country_code', '') or '').upper()
    # v1.106.16 (QA 13 on 1.106.15) "outside the UAE" was "outside the company's country": an Indian company's purchase from an Indian
    # supplier took IM (imported goods) – a code its books do not have, so since 1.106.14 every such line was refused
    home = 'AE'
    try:
        from ZeoLedger import services as LS
        home = (getattr(LS.settings(), 'tax_country', '') or 'AE').upper()
    except Exception:   # noqa: BLE001
        pass
    if not cc or cc == home:
        return ''
    code = 'RC' if ln.is_service else 'IM'
    try:
        from ZeoLedger.models import Tax
        if not Tax.objects.filter(code=code, is_active=True).exists():
            t = tax_of(code)
            return t.code if t is not None else ''
    except Exception:   # noqa: BLE001
        pass
    return code


# ------------------------------------------------------------------ v1.83.3.6 import shipments and landed costs
def shipment_receipts(sh):
    return list(Receipt.objects.filter(order__shipment=sh, stock_doc_id__isnull=False).values_list('stock_doc_id', flat=True))


@transaction.atomic
def receive_shipment(sh, on=None, user=None):
    """the shipment's orders received (what is left) and its landed cost estimate posted on their receipts (Inventory)"""
    must(sh.status in ('arrived', 'cleared', 'transit', 'booked'), 'The shipment is received already.')
    orders = list(sh.orders.filter(status__in=('approved', 'sent', 'part_received')))
    must(orders, 'Add the purchase orders of the shipment.')
    on = on or timezone.localdate()
    for o in orders:
        receive(o, None, on, user, delivery_note=sh.bl_awb or sh.number)
    sh.status = 'received'
    sh.save(update_fields=['status'])
    if sh.estimates and inventory_on():
        sh.estimate_doc = _landed(sh, 'estimate', sh.estimates, on, user).number
        sh.save(update_fields=['estimate_doc'])
    return sh


def _landed(sh, kind, charges, on, user=None, estimate=None):
    from django.apps import apps
    LC = apps.get_model('ZeoInventory', 'LandedCost')
    LCh = apps.get_model('ZeoInventory', 'LandedCharge')
    from ZeoInventory import services as IS
    from ZeoInventory.app import app as iapp
    rec = shipment_receipts(sh)
    must(rec, 'No posted goods receipts on the shipment yet.')
    lc = LC.objects.create(number=iapp.next_number('landed', 'LC', on=on), date=on, shipment=f'{sh.number} {sh.bl_awb} {sh.container}'.strip()[:120], receipts=rec, kind=kind,
                           estimate=estimate)
    for x in charges:
        LCh.objects.create(landed=lc, charge=x.get('charge') or 'other', amount=Decimal(str(x.get('amount') or 0)), basis=x.get('basis') or 'value',
                           partner_id=x.get('partner') or None, invoice=(x.get('invoice') or '')[:60])
    try:
        IS.post_landed(lc, user)
    except IS.InvError as e:
        raise PurchaseError(e.message, getattr(e, 'field', None))
    return lc


@transaction.atomic
def actual_costs(sh, charges, on=None, user=None):
    """the forwarder's, the clearing agent's and customs' bills: each a supplier bill to the landed cost clearing account, then the actual landed cost
    (Inventory) settling the estimate – the difference goes to the stock"""
    from django.apps import apps
    must(sh.status == 'received', 'Receive the shipment first.')
    must(charges, 'Enter the actual charges.')
    on = on or timezone.localdate()
    from ZeoInventory import services as IS
    acc = str(IS.account('landed_clearing') or '2160')
    for x in charges:
        must(x.get('partner') and x.get('invoice') and Decimal(str(x.get('amount') or 0)) > 0, 'Each charge needs its supplier, invoice number and amount.')
        dup = duplicate_bill(int(x['partner']), x['invoice'])
        must(not dup, f'Invoice {x["invoice"]} is entered already ({dup}).')
        call('ZeoLedger', 'make_doc', kind='bill', partner_id=int(x['partner']), date=on, reference=sh.number, supplier_ref=x['invoice'], source='purchase', source_ref=sh.number,
             user=user, lines=[{'description': f'{x.get("charge", "other").title()} – shipment {sh.number} {sh.bl_awb}', 'qty': 1, 'price': Decimal(str(x['amount'])),
                                'tax_code': x.get('tax_code') or default_tax_code(), 'account_code': acc}])
    LC = apps.get_model('ZeoInventory', 'LandedCost')
    est = LC.objects.filter(number=sh.estimate_doc, status='posted').first() if sh.estimate_doc else None
    lc = _landed(sh, 'actual', charges, on, user, estimate=est)
    sh.actual_doc = lc.number
    sh.save(update_fields=['actual_doc'])
    return lc


# ------------------------------------------------------------------ v1.83.3.6 payment runs and the bank file
def _iban(partner):
    try:
        b = partner.banks.order_by('-is_default', 'id').first()
        return (b.iban or b.account_no or '', b.swift or '', b.bank or '') if b else ('', '', '')
    except Exception:   # noqa: BLE001
        return ('', '', '')


def propose_run(run_):
    """the bills due by the date, not held or disputed, oldest first"""
    from django.apps import apps
    Doc = apps.get_model('ZeoLedger', 'Document')
    held = set(Bill.objects.filter(status__in=('hold', 'disputed')).values_list('doc_id', flat=True))
    items = []
    qs = Doc.objects.filter(kind='bill', status__in=('posted', 'part_paid'), balance__gt=0, due_date__lte=run_.due_by)
    if run_.supplier_id:
        qs = qs.filter(partner_id=run_.supplier_id)
    for d in qs.select_related('partner').order_by('due_date', 'id'):
        if d.pk in held:
            continue
        iban, swift, bank = _iban(d.partner)
        items.append({'doc': d.pk, 'number': d.number, 'supplier_id': d.partner_id, 'supplier': str(d.partner), 'ref': d.supplier_ref, 'due': d.due_date.isoformat(),
                      'currency': d.currency or '', 'amount': str(d.balance), 'iban': iban, 'swift': swift, 'bank': bank, 'pay': True})
    run_.items = items
    run_.total = r2(sum((Decimal(x['amount']) for x in items if x['pay']), D0))
    run_.save(update_fields=['items', 'total'])
    return run_


def approve_run(run_, user=None):
    must(run_.status == 'draft', 'Only a draft run is approved.')
    sel = [x for x in run_.items or [] if x.get('pay')]
    must(sel, 'Nothing to pay.')
    no = sorted({x['supplier'] for x in sel if not x.get('iban')})
    must(not no, 'No IBAN for: ' + ', '.join(no) + ' – add their bank in the partner or leave their bills out.')
    must(run_.journal_id, 'Choose the bank account it is paid from.', 'journal_id')
    run_.status, run_.approved_by = 'approved', user
    run_.save(update_fields=['status', 'approved_by', 'journal_id'])
    return run_


@transaction.atomic
def pay_run(run_, user=None):
    """one payment per supplier allocated to its bills (Accounting), the run paid"""
    must(run_.status == 'approved', 'Approve the run first.')
    by = {}
    for x in run_.items or []:
        if x.get('pay'):
            by.setdefault(x['supplier_id'], []).append(x)
    made = []
    for sid, xs in by.items():
        res = call('ZeoLedger', 'pay', partner_id=sid, docs=[{'doc_id': x['doc'], 'amount': x['amount']} for x in xs], journal_id=run_.journal_id, date=run_.date,
                   reference=run_.number, user=user)
        made.append({'supplier': xs[0]['supplier'], 'payment': res['number'], 'amount': str(sum((Decimal(x['amount']) for x in xs), D0))})
    run_.payments, run_.status = made, 'paid'
    run_.save(update_fields=['payments', 'status'])
    return made


def bank_file(run_, layout_code=''):
    """the bank's bulk payment file in the layout of the paying bank (Payroll › File layouts, source "Supplier payment run"; v1.94.0 #226):
    one row per supplier and currency → (file name, bytes, mime). The layout used is remembered for the bank account."""
    from django.apps import apps
    from PayrollPlus import layouts as L
    must(run_.status in ('approved', 'paid'), 'Approve the run first.')
    J = apps.get_model('ZeoLedger', 'Journal')
    j = J.objects.filter(pk=run_.journal_id).first()
    debit = (getattr(j, 'iban', '') or getattr(j, 'account_no', '') or getattr(j, 'code', '')) if j else ''
    mem = _layout_memory()
    code = layout_code or mem.get(str(run_.journal_id)) or 'supplier_csv'
    lay = L.get(code)
    must(lay is not None and lay.get('source') == 'suppliers', 'Choose a layout made for supplier payment runs (Payroll › File layouts, source "Supplier payment run").')
    by = {}
    for x in run_.items or []:
        if x.get('pay'):
            k = (x['supplier_id'], x.get('currency') or settings().currency)
            by.setdefault(k, []).append(x)
    details = []
    for i, ((sid, cur), xs) in enumerate(by.items(), 1):
        amt = sum((Decimal(x['amount']) for x in xs), D0)
        sup = apps.get_model('ZeoMasters', 'Partner').objects.filter(pk=sid).first()
        details.append({'seq': i, 'beneficiary': xs[0]['supplier'], 'name': xs[0]['supplier'], 'beneficiary_code': getattr(sup, 'number', '') or '',
                        'iban': xs[0].get('iban') or '', 'account': xs[0].get('iban') or '', 'swift': xs[0].get('swift') or '', 'amount': amt,
                        'currency': cur, 'bills': ' '.join(x.get('ref') or x['number'] for x in xs),
                        'payment_ref': (f'{run_.number} ' + ' '.join(x.get('ref') or x['number'] for x in xs))[:140]})
    from django.db import connection
    fctx = {'company_account': debit, 'bank': str(j) if j else '', 'count': len(details), 'total': sum((d['amount'] for d in details), D0),
            'value_date': run_.date, 'payment_date': run_.date, 'today': timezone.localdate(), 'now': timezone.now(), 'file_ref': run_.number,
            'run_name': run_.number, 'currency': settings().currency, 'company': getattr(connection, 'tenant', None) and str(connection.tenant) or ''}
    name, data, mime, _preview = L.render(lay, details, fctx)
    if run_.journal_id and mem.get(str(run_.journal_id)) != code:
        _layout_memory(str(run_.journal_id), code)
    return name, data, mime


def _layout_memory(key=None, code=None):
    """the layout last used per paying bank account (ZeoApps.CompanyOption 'pur_bank_layouts')"""
    from ZeoApps.models import CompanyOption
    o, _ = CompanyOption.objects.get_or_create(key='pur_bank_layouts', defaults={'value': {}})
    v = dict(o.value or {})
    if key is not None:
        v[key] = code
        o.value = v
        o.save(update_fields=['value'])
    return v


def bank_status(run_, content, user=None):
    """v1.94.0 (#226) the bank's status file back (CSV / Excel): a row per payment with the supplier, IBAN or reference and a status
    (paid / rejected / pending, with a reason) → kept on the run's lines; a rejected payment shows on the run for a new payment"""
    import csv
    import io
    rows = None
    if isinstance(content, bytes) and content[:2] == b'PK':
        from DocCapture.reader import sheet_rows
        rows = sheet_rows('status.xlsx', content)
    if rows is None:
        text = content.decode('utf-8-sig', 'replace') if isinstance(content, bytes) else content
        rows = list(csv.reader(io.StringIO(text)))
    must(rows and len(rows) > 1, 'The status file has no rows.')
    head = [str(c or '').strip().lower() for c in rows[0]]

    def col(*names):
        return next((i for i, h in enumerate(head) for n in names if n in h), None)
    c_key, c_iban, c_st, c_why = col('reference', 'details', 'beneficiary', 'name'), col('iban', 'account'), col('status', 'result'), col('reason', 'remark', 'error')
    must(c_st is not None, 'The status file needs a Status column.')
    items = list(run_.items or [])
    done = 0
    for r in rows[1:]:
        g = lambda i: str(r[i]).strip() if i is not None and i < len(r) else ''   # noqa: E731
        st = g(c_st).lower()
        st = 'rejected' if any(w in st for w in ('reject', 'fail', 'return')) else 'paid' if any(w in st for w in ('paid', 'success', 'processed', 'complete')) else 'pending'
        for x in items:
            if not x.get('pay'):
                continue
            if (g(c_iban) and g(c_iban).replace(' ', '') == (x.get('iban') or '').replace(' ', '')) or (g(c_key) and (x['supplier'] in g(c_key) or x['number'] in g(c_key))):
                x['bank_status'], x['bank_reason'] = st, g(c_why)[:200]
                done += 1
    run_.items = items
    run_.save(update_fields=['items'])
    return done


# ------------------------------------------------------------------ v1.83.3.6 spend, scorecard, GRNI against the ledger
def scorecard(date_from, date_to):
    """per supplier: on-time receipts %, accepted %, price variance %, disputes – and a score (40 on time, 40 quality, 20 price)"""
    from collections import defaultdict
    a = defaultdict(lambda: {'receipts': 0, 'on_time': 0, 'received': D0, 'accepted': D0, 'billed': D0, 'variance': D0, 'disputes': 0})
    names = {}
    for rc in Receipt.objects.filter(date__gte=date_from, date__lte=date_to).select_related('order__supplier'):
        x = a[rc.order.supplier_id]
        names[rc.order.supplier_id] = str(rc.order.supplier)
        x['receipts'] += 1
        x['on_time'] += 1 if rc.on_time else 0
        if rc.inspection:
            for i in rc.inspection:
                x['received'] += Decimal(str(i['received']))
                x['accepted'] += Decimal(str(i['accepted']))
    for b in Bill.objects.filter(kind='bill', date__gte=date_from, date__lte=date_to).select_related('order__supplier'):
        x = a[b.order.supplier_id]
        names[b.order.supplier_id] = str(b.order.supplier)
        x['billed'] += b.total
        x['variance'] += b.variance
        x['disputes'] += 1 if b.status == 'disputed' else 0
    out = []
    for sid, x in a.items():
        ot = (Decimal(x['on_time']) / x['receipts'] * 100) if x['receipts'] else None
        qa = (x['accepted'] / x['received'] * 100) if x['received'] else None
        pv = (x['variance'] / x['billed'] * 100) if x['billed'] else D0
        score = (ot if ot is not None else Decimal(100)) * Decimal('0.4') + (qa if qa is not None else Decimal(100)) * Decimal('0.4') + max(D0, 100 - abs(pv) * 10) * Decimal('0.2')
        out.append({'supplier': names.get(sid, ''), 'receipts': x['receipts'], 'on_time_pct': round(float(ot), 1) if ot is not None else None,
                    'accepted_pct': round(float(qa), 1) if qa is not None else None, 'variance_pct': round(float(pv), 2), 'disputes': x['disputes'],
                    'score': round(float(score), 1)})
    return sorted(out, key=lambda r: -r['score'])


def grni_tie(on):
    """the received-not-billed value of the order lines at the date (at the order price) against the GRNI account in the ledger"""
    from django.apps import apps
    rows = []
    tot = D0
    # v1.105.2 (13,000 orders): the receipts and bills read once and summed per order line – two queries per line took 111 s
    from collections import defaultdict
    lines = list(OrderLine.objects.filter(order__status__in=('approved', 'sent', 'part_received', 'received', 'billed', 'closed'),
                                          product__isnull=False, is_service=False, product__track_stock=True).select_related('order__supplier', 'product'))
    if not inventory_on():
        lines = []
    oids = {ln.order_id for ln in lines}
    rec_of, bil_of = defaultdict(lambda: D0), defaultdict(lambda: D0)
    if oids:
        for oid, ins, lns in Receipt.objects.filter(order_id__in=oids, date__lte=on).exclude(status='quality').values_list('order_id', 'inspection', 'lines').iterator(chunk_size=2000):
            for x in (ins or lns or []):
                try:
                    rec_of[(oid, int(x['line']))] += Decimal(str(x.get('accepted', x.get('qty'))))
                except (KeyError, TypeError, ValueError, ArithmeticError):
                    continue
        for oid, lns in Bill.objects.filter(order_id__in=oids, kind='bill', date__lte=on).values_list('order_id', 'lines').iterator(chunk_size=2000):
            for x in lns or []:
                try:
                    bil_of[(oid, int(x['line']))] += Decimal(str(x['qty']))
                except (KeyError, TypeError, ValueError, ArithmeticError):
                    continue
        # v1.106.9 (test 11, F9): goods sent back to the supplier leave "received"; a return with a debit note also leaves "billed" – a
        # return without a debit note yet is billed but no longer received, so it shows here as a negative line (the debit balance on GRNI)
        for oid, lns, dn in Return.objects.filter(order_id__in=oids, status='done', date__lte=on).values_list('order_id', 'lines', 'debit_note'):
            for x in lns or []:
                try:
                    q_ = Decimal(str(x['qty']))
                    k_ = (oid, int(x['line']))
                except (KeyError, TypeError, ValueError, ArithmeticError):
                    continue
                rec_of[k_] -= q_
                if dn:
                    bil_of[k_] -= q_
    for ln in lines:
        rec, bil = rec_of.get((ln.order_id, ln.pk), D0), bil_of.get((ln.order_id, ln.pk), D0)   # a receipt / bill of the line's own order
        q = rec - bil
        if q:
            v = r2(q * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))
            tot += v
            rows.append({'order': ln.order.number, 'supplier': str(ln.order.supplier), 'item': ln.description, 'received': rec, 'billed': bil, 'open': q, 'value': v})
    gl = D0
    try:
        Line = apps.get_model('ZeoLedger', 'EntryLine')
        a = Line.objects.filter(posted=True, account__code=grni(), date__lte=on).aggregate(d=Sum('debit'), c=Sum('credit'))
        gl = r2((a['c'] or 0) - (a['d'] or 0))
    except LookupError:
        pass
    return rows, {'orders': r2(tot), 'gl': gl, 'difference': r2(gl - tot)}


# ------------------------------------------------------------------ v1.92.0 a bill entered outside ZEO Accounting: record its payment
@transaction.atomic
def record_bill_paid(b, amount=None, on=None, user=None):
    must(b.made_in == 'export', 'Record the payment in the accounting the bill is in.' if b.made_in == 'connected' else 'Record the payment in ZEO Accounting.')
    must(b.kind == 'bill', 'Only a bill is paid.')
    must(b.status not in ('hold', 'disputed'), f'The bill is on hold – release it first ({b.hold_reason}).' if b.hold_reason else 'The bill is on hold – release it first.')   # v1.106.17 (K10)
    left = b.total - b.paid
    must(left > 0, 'This bill is paid already.')
    amt = Decimal(str(amount)) if amount not in (None, '') else left
    must(amt > 0, 'Give the amount paid.', 'amount')
    must(amt <= left, f'Only {left:,.2f} is still due.', 'amount')
    b.paid = r2(b.paid + amt)   # v1.106.13 the company currency's decimals
    b.paid_on = (on or timezone.localdate()) if b.paid >= b.total else None
    b.save(update_fields=['paid', 'paid_on'])
    try:   # v1.106.13 (H14) the payment's journal, next to the bill's
        from ZeoAccounting.trade_billing import payment_journal
        payment_journal('pur_payment', b, amt, on or timezone.localdate(), user)
    except Exception:   # noqa: BLE001
        log.exception('purchase payment journal %s', b.pk)
    return b
