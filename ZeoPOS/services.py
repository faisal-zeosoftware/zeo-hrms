"""ZEO POS services: prices and VAT, the sale (idempotent by the register's unique id), returns, gift cards and store credit, shifts and
the cash count, the Z report and its postings in Accounting, stock in Inventory, alerts, the offline catalogue and the sync of the
registers and the store hub (phase 2), the commission run to Payroll."""
import logging
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from zeo.appkit.engine import REGISTRY, linked, today

from .models import (CashMove, Cashier, GiftCard, GiftCardMove, PayMethod, POSEvent, POSSettings, Reason, Register, Sale, SaleLine, SalePayment, Shift,
                     Station, Store, StoreItem, SyncBatch)

log = logging.getLogger(__name__)
D0 = Decimal(0)
CENT = Decimal('0.01')
UAE_NOTES = ('1000', '500', '200', '100', '50', '20', '10', '5')
UAE_COINS = ('1', '0.5', '0.25')
APP = 'ZeoPOS'


class POSError(Exception):
    def __init__(self, message, field=None, data=None):
        super().__init__(message)
        self.message, self.field, self.data = message, field, data


def must(cond, message, field=None, data=None):
    if not cond:
        raise POSError(message, field, data)


def r2(x):
    return Decimal(str(x or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def dec(x):
    try:
        return Decimal(str(x if x not in (None, '') else 0))
    except Exception:   # noqa: BLE001
        raise POSError(f'"{x}" is not a number.')


def settings():
    return POSSettings.get()


def app():
    return REGISTRY[APP]


def audit(kind, text, user=None, obj_id=0):
    """the POS audit log: voids, drawer opened without a sale, price changes, approvals, refunds, blocked registers"""
    POSEvent.objects.create(model=f'audit.{kind}'[:30], object_id=obj_id or 0, text=text[:2000], user=user)
    if kind in ('void', 'no_sale', 'void_line'):
        try:   # v1.99.0 an alert the moment a till goes over its limit in the shift
            from .phase6 import live_alert
            live_alert(kind, obj_id)
        except Exception:   # noqa: BLE001
            log.exception('POS: live alert')


def _hook(label, name, **kw):
    """call another app and keep its error message (the app kit's call() hides it)"""
    a = app()
    if not linked(a, label):
        return None
    fn = REGISTRY[label].hooks.get(name)
    if fn is None:
        return None
    with transaction.atomic():
        return fn(**kw)


# ------------------------------------------------------------------ prices and VAT
def _default_tax():
    from ZeoMasters.models import TaxCode
    from zeo import reqcache
    return reqcache.get('pos-tax', 'default', lambda: TaxCode.objects.filter(is_default=True, is_active=True).first(), models=('ZeoMasters.TaxCode',))


def tax_of(product):
    """(TaxCode or None, rate %) of an item – Masters' sales tax code"""
    t = product.tax if product and product.tax_id else None
    if t is None or not t.is_active:
        return None, D0
    return t, (t.rate if t.kind in ('vat', 'gst') else D0)


def treatment(line):
    """the VAT treatment Accounting uses for the line"""
    vt = getattr(line.sale, 'vat_treatment', '') if getattr(line, 'sale_id', None) else ''
    if vt == 'export':
        return 'ZR'
    if vt == 'dz':
        return 'OS'
    if line.tax_id is None or (line.tax and line.tax.kind == 'none'):
        return 'OS'
    return 'SR' if (line.tax_rate or 0) > 0 else 'ZR'


def _book_price(pb, product, qty):
    if pb is None or not pb.is_active:
        return None
    if pb.kind == 'markup':
        return r2(product.sale_price * (1 + pb.percent / 100))
    it = pb.items.filter(product=product, min_qty__lte=max(Decimal(1), dec(qty))).order_by('-min_qty').first()
    return it.price if it else None


def inclusive(register=None, st=None):
    """v1.98.0 are the prices on this register with VAT? the register's own choice, else POS settings"""
    if register is not None and getattr(register, 'price_mode', ''):
        return register.price_mode == 'incl'
    return (st or settings()).prices_include_vat


def tax_for(product, register=None):
    """the item's VAT code; an item without one takes the register's default VAT (v1.98.0)"""
    t, rate = tax_of(product)
    if t is None and product is not None and register is not None and register.default_tax_id and register.default_tax.is_active:
        dt = register.default_tax
        return dt, (dt.rate if dt.kind in ('vat', 'gst') else D0)
    if t is None and product is not None and (product.tax_id is None):   # v1.107.10 else the company's default tax code, as a new item and a
        dt = _default_tax()                                                # Sales order line take it: the same item was 5 % on a sales order, 0 % at the till
        if dt is not None:
            return dt, (dt.rate if dt.kind in ('vat', 'gst') else D0)
    return t, rate


def store_price(product, store, qty=1, on=None, customer=None, book=None, register=None):
    """the shelf price of an item in a store: the store's markdown, the order type's price list, the customer's price list (v1.98.0),
    the store's price list, else the list price"""
    on = on or today()
    si = StoreItem.objects.filter(store=store, product=product).first() if store else None
    if si and si.markdown_price is not None and (si.markdown_until is None or si.markdown_until >= on):
        return si.markdown_price
    for pb in (book, customer.price_book if customer is not None and customer.price_book_id else None,
               register.price_book if register is not None and register.price_book_id else None, store.price_book if store and store.price_book_id else None):
        x = _book_price(pb, product, qty)
        if x is not None:
            return x
    return list_price_on_till(product, register)


def list_price_on_till(product, register=None):
    """v1.106.9 (bulk test gap 20): the item's list price as the till shows prices. The list price is without VAT unless the item's tax code
    says "prices include tax" (as Sales reads it); a till with VAT-inclusive shelf prices took it as gross, so the same item sold 5 % cheaper
    at the till than on a sales order. Price lists, markdowns and the order type's prices are shelf prices and are not changed."""
    price = product.sale_price or D0
    t, rate = tax_for(product, register)
    if not price or not rate:
        return price
    item_incl, till_incl = bool(getattr(t, 'inclusive', False)), inclusive(register)
    if till_incl and not item_incl:
        return (Decimal(price) * (100 + rate) / 100).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
    if item_incl and not till_incl:
        return (Decimal(price) * 100 / (100 + rate)).quantize(Decimal('0.0001'))
    return price


def split_vat(gross, rate, inclusive=True):
    """(net, vat) of a line amount; with prices that include VAT the VAT is taken out of the price"""
    gross, rate = r2(gross), Decimal(rate or 0)
    if not rate:
        return gross, D0
    if inclusive:
        net = r2(gross * 100 / (100 + rate))
        return net, gross - net
    vat = r2(gross * rate / 100)
    return gross, vat


def scale_barcode(code, prefixes='21,22'):
    """EAN-13 with the weight or the price inside: 2P IIIII VVVVV C → (item digits, kind, value) or None"""
    code = (code or '').strip()
    if len(code) != 13 or not code.isdigit():
        return None
    pre = [p.strip() for p in (prefixes or '').split(',') if p.strip()]
    if code[:2] not in pre:
        return None
    s = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(code[:12]))
    if (10 - s % 10) % 10 != int(code[12]):
        return None
    item, val = code[2:7], int(code[7:12])
    return item, ('price' if code[:2] == pre[-1] and len(pre) > 1 else 'weight'), Decimal(val) / (100 if code[:2] == pre[-1] and len(pre) > 1 else 1000)


def find_item(code, store=None, register=None):
    """an item by barcode (the item's or a unit's), SKU or number; a scale barcode gives the weight or the price"""
    from ZeoMasters.models import Product
    code = (code or '').strip()
    must(code, 'Scan or type the barcode.', 'code')
    from .phase6 import find_gs1
    g = find_gs1(code, store)   # v1.99.0 a GS1 barcode: the item with its lot, expiry, serial or weight
    if g:
        return g
    sc = scale_barcode(code, register.scale_prefix if register else '21,22')
    if sc:
        item, kind, val = sc
        p = Product.objects.filter(Q(code=item) | Q(barcode__startswith=code[:7]) | Q(number=item), is_active=True).first()
        if p:
            price = store_price(p, store)
            qty = val if kind == 'weight' else (r2(val / price) if price else Decimal(1))
            return {'product': p, 'qty': qty, 'uom': None, 'factor': Decimal(1), 'scale': kind, 'value': val}
    p = Product.objects.filter(barcode=code, is_active=True).first() or Product.objects.filter(Q(code__iexact=code) | Q(number__iexact=code), is_active=True).first()
    if p:
        return {'product': p, 'qty': Decimal(1), 'uom': None, 'factor': Decimal(1)}
    try:
        from ZeoInventory.models import ItemUnit
        u = ItemUnit.objects.filter(barcode=code, is_active=True).select_related('product', 'uom').first()
        if u and u.product.is_active:
            return {'product': u.product, 'qty': Decimal(1), 'uom': u.uom, 'factor': u.factor}
    except Exception:   # noqa: BLE001
        pass
    return None


def tracking(product):
    try:
        from ZeoInventory.models import ItemSetting
        s = ItemSetting.objects.filter(product=product).first()
        return s.tracking if s else 'none'
    except Exception:   # noqa: BLE001
        return 'none'


def on_hand(product, store):
    if not (store and store.warehouse_id):
        return None
    try:
        r = _hook('ZeoInventory', 'on_hand', product_id=product.pk, warehouse_id=store.warehouse_id)
        return r['on_hand'] if r else None
    except Exception:   # noqa: BLE001
        return None


def unit_cost(product, store):
    try:
        v = _hook('ZeoInventory', 'unit_cost', product_id=product.pk, warehouse_id=store.warehouse_id if store else None)
        return r2(v) if v is not None else r2(product.cost_price)
    except Exception:   # noqa: BLE001
        return r2(product.cost_price)


# ------------------------------------------------------------------ cashiers, PIN, approvals
def limit_of(c):
    st = settings()
    if c.discount_limit is not None:
        return c.discount_limit
    return {'manager': Decimal(100), 'supervisor': st.supervisor_discount}.get(c.role, st.cashier_discount)


def check_pin(cashier, pin):
    must(cashier and cashier.is_active, 'This cashier is not active.')
    must(cashier.failed_pins < 5, 'Five wrong PINs – a manager resets the PIN in POS › Cashiers.')
    if not cashier.pin_ok(pin):
        cashier.failed_pins += 1
        cashier.save(update_fields=['failed_pins'])
        audit('pin', f'Wrong PIN for {cashier.name} ({cashier.failed_pins}).', cashier.user)
        raise POSError('Wrong PIN.', 'pin')
    if cashier.failed_pins:
        cashier.failed_pins = 0
        cashier.save(update_fields=['failed_pins'])
    return cashier


def approver(pin, need_role=('supervisor', 'manager'), store=None):
    """the supervisor or manager whose PIN approves an override"""
    must(pin, 'A supervisor or manager PIN is needed.', 'approval_pin')
    for c in Cashier.objects.filter(is_active=True, role__in=need_role):
        if store and c.stores.exists() and not c.stores.filter(pk=store.pk).exists():
            continue
        if c.pin_ok(pin):
            return c
    raise POSError('That PIN does not approve this.', 'approval_pin')


# ------------------------------------------------------------------ numbers
def next_receipt(register):
    with transaction.atomic():
        r = Register.objects.select_for_update().get(pk=register.pk)
        r.last_no += 1
        r.save(update_fields=['last_no'])
    return f'{r.prefix}-{r.last_no:06d}'


# ------------------------------------------------------------------ shifts
def open_shift(register, cashier, opening_float=0, user=None, on=None):
    must(not register.blocked, f'Register {register} is blocked: {register.blocked_reason or "ask the manager"}.')
    must(register.is_active, 'This register is not active.')
    must(not cashier.stores.exists() or cashier.stores.filter(pk=register.store_id).exists(), f'{cashier} does not work in {register.store}.')
    op = Shift.objects.filter(register=register, status='open').first()
    must(op is None, f'Shift {op} is open on this register – close it first.' if op else '')
    now = on or timezone.now()
    s = Shift.objects.create(register=register, store=register.store, cashier=cashier, business_date=business_day(now), opened_at=now,
                             opening_float=r2(opening_float), blind=settings().blind_close)
    s.number = app().next_number('shift', 'SH', on=getattr(s, 'date', None))
    s.save(update_fields=['number'])
    if s.opening_float:
        CashMove.objects.create(shift=s, kind='float', amount=s.opening_float, at=now, user=user, note='Opening float')
    _punch(cashier, now, 'in')
    return s


def _punch(cashier, at, kind):
    if not (settings().punch_attendance and cashier.employee_id):
        return
    try:
        from AttendancePlus import engine as AE
        AE.add_punch(cashier.employee, ts=at, kind=kind, source='web', note='ZEO POS shift', check=False)
    except Exception:   # noqa: BLE001
        log.exception('POS: attendance punch failed')


def cash_move(shift, kind, amount, reason=None, note='', user=None, approved=None, account='', client_uuid=''):
    must(shift.status == 'open', 'The shift is closed.')
    must(kind in ('in', 'out', 'drop'), 'Choose paid in, paid out or a safe drop.')
    amt = r2(amount)
    must(amt > 0, 'Enter the amount.', 'amount')
    if client_uuid:
        dup = CashMove.objects.filter(client_uuid=client_uuid).first()
        if dup:
            return dup
    if kind in ('in', 'out'):
        must(reason is not None, 'Choose the reason.', 'reason')
    if kind == 'out':
        must(amt <= expected_cash(shift), f'Only {expected_cash(shift):,.2f} is in the drawer.', 'amount')
    m = CashMove.objects.create(shift=shift, kind=kind, amount=amt, reason=reason, note=note[:200], at=timezone.now(), user=user, approved_by=approved,
                                account=account, client_uuid=client_uuid)
    audit('cash', f'{m.get_kind_display()} {amt:,.2f} on {shift} ({reason or note}).', user, shift.pk)
    return m


def method_totals(shift):
    out = {}
    for p in SalePayment.objects.filter(sale__shift=shift, sale__status__in=('done', 'layaway', 'order')).select_related('method'):
        k = p.method.code
        x = out.setdefault(k, {'code': k, 'name': p.method.name, 'kind': p.method.kind, 'amount': D0, 'tips': D0, 'count': 0})
        x['amount'] += p.amount
        x['tips'] += p.tip
        x['count'] += 1
    return out


def expected_cash(shift):
    cash = sum((x['amount'] for x in method_totals(shift).values() if x['kind'] == 'cash'), D0)
    mv = shift.moves.all()
    ins = sum((m.amount for m in mv if m.kind in ('in', 'float', 'collect')), D0)
    outs = sum((m.amount for m in mv if m.kind in ('out', 'drop', 'deposit')), D0)
    return r2(cash + ins - outs)


def shift_report(shift):
    """the X report (any time) and the Z report (at the close)"""
    sales = Sale.objects.filter(shift=shift)
    done = sales.filter(status__in=('done', 'layaway', 'order'))
    s_ = done.filter(kind='sale')
    rt = done.filter(kind='return')
    agg = lambda q, f: q.aggregate(v=Sum(f))['v'] or D0   # noqa: E731
    gross = agg(s_, 'total')
    refunds = -agg(rt, 'total')
    disc = agg(s_, 'discount')
    vat = agg(done, 'vat')
    net = agg(done, 'subtotal')
    vat_rates = {}
    for ln in SaleLine.objects.filter(sale__in=done):
        k = f'{ln.tax_rate.normalize():f}%'
        v = vat_rates.setdefault(k, {'rate': k, 'net': D0, 'vat': D0})
        v['net'] += ln.net
        v['vat'] += ln.vat
    mt = method_totals(shift)
    mv = list(shift.moves.all())
    rep = {'shift': shift.number, 'register': str(shift.register), 'store': str(shift.store), 'cashier': str(shift.cashier),
           'opened': timezone.localtime(shift.opened_at).strftime('%d/%m/%Y %H:%M'),
           'closed': timezone.localtime(shift.closed_at).strftime('%d/%m/%Y %H:%M') if shift.closed_at else '',
           'sales_count': s_.count(), 'returns_count': rt.count(), 'gross_sales': gross, 'refunds': refunds, 'discounts': disc,
           'net_sales': net, 'vat': vat, 'total': gross - refunds, 'tips': agg(done, 'tip'),
           'average_bill': r2(gross / s_.count()) if s_.count() else D0,
           'items_per_bill': r2((SaleLine.objects.filter(sale__in=s_).aggregate(v=Sum('qty'))['v'] or 0) / s_.count()) if s_.count() else D0,
           'voids': sales.filter(status='void').count(), 'parked': sales.filter(status='parked').count(),
           'no_sales': POSEvent.objects.filter(model='audit.no_sale', object_id=shift.pk).count(),
           'methods': [dict(v, amount=r2(v['amount']), tips=r2(v['tips'])) for v in mt.values()],
           'vat_rates': [dict(v, net=r2(v['net']), vat=r2(v['vat'])) for v in vat_rates.values()],
           'float': shift.opening_float, 'paid_in': sum((m.amount for m in mv if m.kind == 'in'), D0),
           'paid_out': sum((m.amount for m in mv if m.kind == 'out'), D0), 'drops': sum((m.amount for m in mv if m.kind == 'drop'), D0),
           'expected_cash': expected_cash(shift), 'counted_cash': shift.counted_cash, 'over_short': shift.over_short,
           'z_no': shift.z_no, 'status': shift.get_status_display(), 'invoice': shift.invoice_ref}
    return _plain(rep)


def _plain(x):
    """Decimals as numbers, all the way down (the report is kept as JSON on the shift)"""
    if isinstance(x, Decimal):
        return float(x)
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    return x


def count_total(count):
    t = D0
    for k, n in (count or {}).items():
        try:
            t += Decimal(str(k)) * int(n or 0)
        except Exception:   # noqa: BLE001
            raise POSError(f'"{k}: {n}" is not a note or coin count.', 'count')
    return r2(t)


def close_shift(shift, count=None, counted=None, other=None, user=None, offline=False, note='', pin=None, cashier=None, manager=False, at=None):
    """the Z close: the cash is counted (by notes and coins or as one amount), over / short is worked out; the postings follow"""
    must(shift.status == 'open', 'This shift is closed already.')
    waiting = Sale.objects.filter(shift=shift, status='parked').count()
    must(not waiting, f'{waiting} parked bill(s) on this shift – finish or void them first.')
    # v1.106.13 (QA 13) a close without a count was taken as 0.00 counted: the float and the whole cash takings went to cash short
    # (661.50 a shift in a demo – Cash in hand below zero). The cash is counted – by notes and coins or as one amount (0 when it is 0)
    must(offline or any(int(v or 0) for v in (count or {}).values()) or (counted is not None and str(counted).strip() != ''),
         'Count the cash in the drawer – by notes and coins, or the amount counted (0.00 only when the drawer is empty).', 'counted')
    with transaction.atomic():
        shift.count = {str(k): int(v or 0) for k, v in (count or {}).items() if int(v or 0)}
        shift.counted_cash = count_total(shift.count) if shift.count else r2(counted)
        shift.expected_cash = expected_cash(shift)
        shift.over_short = shift.counted_cash - shift.expected_cash
        if not offline:   # v1.99.0 above the over / short allowed, a manager closes
            from .phase6 import check_close
            check_close(shift, shift.counted_cash, shift.expected_cash, pin, cashier, manager)
        shift.other_counts = {k: float(r2(v)) for k, v in (other or {}).items()}
        shift.closed_at = at if (at and offline) else timezone.now()   # v1.101.0 an offline register's own closing time
        shift.status = 'closed'
        shift.closed_offline = offline
        shift.note = note[:500]
        last = Shift.objects.filter(register=shift.register, z_no__isnull=False).order_by('-z_no').values_list('z_no', flat=True).first() or 0
        shift.z_no = last + 1
        shift.save()
        shift.totals = shift_report(shift)
        shift.save(update_fields=['totals'])
    if shift.over_short:
        audit('over_short', f'{shift}: counted {shift.counted_cash:,.2f}, expected {shift.expected_cash:,.2f} – {"over" if shift.over_short > 0 else "short"} '
              f'{abs(shift.over_short):,.2f}.', user, shift.pk)
    _punch(shift.cashier, shift.closed_at, 'out')
    alerts(shift)
    return shift


def alerts(shift):
    st = settings()
    out = []
    sales = Sale.objects.filter(shift=shift)
    v = sales.filter(status='void').count()
    if st.alert_voids and v > st.alert_voids:
        out.append(f'{v} voids')
    refunds = -(sales.filter(kind='return', status='done').aggregate(v=Sum('total'))['v'] or D0)
    if st.alert_refunds and refunds > st.alert_refunds:
        out.append(f'refunds {refunds:,.2f}')
    gross = sales.filter(kind='sale', status='done').aggregate(v=Sum('total'))['v'] or D0
    disc = sales.filter(kind='sale', status='done').aggregate(v=Sum('discount'))['v'] or D0
    if st.alert_discount_pct and gross and disc / (gross + disc) * 100 > st.alert_discount_pct:
        out.append(f'discounts {disc / (gross + disc) * 100:.1f} % of sales')
    if out:
        text = f'POS alert – {shift} ({shift.cashier}, {shift.register}): ' + ', '.join(out) + '.'
        audit('alert', text, None, shift.pk)
        try:
            a = app()
            a.tell(a.users_with_role('pos_manager'), 'POS alert', text, 'shift', shift.pk, str(shift), a.page + f'r/shift/{shift.pk}', summary=text[:200])
        except Exception:   # noqa: BLE001
            log.exception('POS: alert not sent')
    try:   # v1.99.0 kept in POS › Alerts and emailed
        from .phase6 import shift_alerts
        shift_alerts(shift, out)
    except Exception:   # noqa: BLE001
        log.exception('POS: alerts not kept')
    return out


# ------------------------------------------------------------------ the sale
def _line(sale, x, store, cashier, st, approve_pin=None):
    from ZeoMasters.models import UOM, Product
    p = Product.objects.filter(pk=x.get('product')).first() if x.get('product') else None
    is_gc = bool(x.get('giftcard'))
    must(p is not None or is_gc or x.get('name'), 'A line has no item.')
    if p is not None:
        must(p.is_active and p.is_sold, f'{p.name} is not for sale.')
        must(p.kind not in NOT_AT_TILL, f'{p.name} is a {p.get_kind_display().lower()} – it is not sold at the till.')   # v1.106.6
    # v1.106.13 (QA 4/16) a quantity of 0 typed on the till sold 1 (0 or 1 = 1) – only a line without a quantity is 1
    qty = dec(x['qty']) if x.get('qty') not in (None, '') else Decimal(1)
    must(qty != 0, f'{x.get("name") or p}: the quantity is 0.')
    cust = sale.customer if sale.customer_id else None
    book = sale.order_type.price_book if sale.order_type_id and sale.order_type.price_book_id else None
    reg = sale.register if sale.register_id else None
    incl = inclusive(reg, st)
    list_price = r2(store_price(p, store, abs(qty), customer=cust, book=book, register=reg)) if p else r2(x.get('price'))
    price = r2(x['price']) if x.get('price') not in (None, '') else list_price
    changed = p is not None and price != list_price and not x.get('scale') and not sale.sales_order   # a Sales order's prices were agreed already
    if changed and any(isinstance(a, dict) and a.get('repair') for a in x.get('answers') or []) and p.pk == settings().repair_item_id:
        changed = False   # v1.99.0 a repair's deposit or charge: the price is the repair's, agreed with the customer
    t, rate = tax_for(p, reg) if p else (None, D0)
    if is_gc:
        t, rate = None, D0
    if sale.vat_treatment and rate:   # v1.98.0 export / designated zone: no VAT; a shelf price with VAT is sold at its price before VAT
        if incl:
            k = 1 + rate / 100
            list_price, price = r2(list_price / k), r2(price / k)
        rate = D0
    ln = SaleLine(sale=sale, product=p, name=(x.get('name') or (p.name if p else 'Gift card'))[:200], barcode=(x.get('barcode') or (p.barcode if p else ''))[:40],
                  qty=qty, list_price=list_price, price=price, tax=t, tax_rate=rate, lot=(x.get('lot') or '')[:40], serial=(x.get('serial') or '')[:60],
                  expiry=x.get('expiry') or None, price_changed=changed, is_giftcard=is_gc, note=(x.get('note') or '')[:200],
                  modifiers=x.get('modifiers') or [], course=int(x.get('course') or 0), seat=int(x.get('seat') or 0),
                  kitchen_status='sent' if x.get('sent') else '', answers=[a for a in x.get('answers') or [] if isinstance(a, dict)][:10])
    if x.get('uom'):
        ln.uom = UOM.objects.filter(pk=x['uom']).first()
        ln.factor = dec(x.get('factor') or 1)
    if x.get('salesperson'):
        ln.salesperson = Cashier.objects.filter(pk=x['salesperson']).first()
    mod_extra = sum((dec(m.get('price')) for m in ln.modifiers if isinstance(m, dict)), D0)
    gross = r2((price + mod_extra) * qty)
    pct = dec(x.get('discount_pct'))
    amt = r2(x.get('discount')) if x.get('discount') not in (None, '') else r2(gross * pct / 100)
    must(abs(amt) <= abs(gross), f'{ln.name}: the discount is more than the line.')
    if amt:
        ln.reason = Reason.objects.filter(pk=x.get('reason')).first() if x.get('reason') else None
        must(ln.reason is not None or x.get('promo'), f'{ln.name}: choose the reason of the discount.', 'reason')
        ln.discount_pct = r2(amt / gross * 100) if gross else D0
    ln.discount = amt
    ln.promo = (x.get('promo') or '')[:60]
    if ln.promo:
        from .growth import promo_ok
        must(promo_ok(ln.promo), f'Promotion {ln.promo} is not active.', 'promo')
    # the approvals: a discount above the cashier's limit, a price change, a price below the minimum
    lim = limit_of(cashier)
    needs = []
    if amt and ln.discount_pct > lim and not ln.promo:
        needs.append(f'{ln.name}: {ln.discount_pct:.1f} % discount (your limit {lim:.0f} %)')
    if changed and cashier.role == 'cashier':
        needs.append(f'{ln.name}: price changed from {list_price:,.2f} to {price:,.2f}')
    if p is not None and p.min_price and price < p.min_price and qty > 0:
        needs.append(f'{ln.name}: below the minimum price {p.min_price:,.2f}')
    if p is not None and not is_gc and qty > 0 and not price and not mod_extra and not ln.promo and cashier.role == 'cashier':
        # v1.107.10 (QA 1 by hand, B1079-14): an item without a sales price was sold at 0.00 with no question (the stock left free);
        # like a price change, a cashier needs a supervisor – or enters the price
        needs.append(f'{ln.name}: no sales price (0.00)')
    if needs:
        if x.get('approved_by'):
            ln.approved_by = Cashier.objects.filter(pk=x['approved_by'], role__in=('supervisor', 'manager')).first()
        if ln.approved_by is None:
            if approve_pin is None:
                raise POSError('Approval needed: ' + '; '.join(needs) + '.', 'approval_pin', {'approval': needs})
            ln.approved_by = approver(approve_pin, store=store)
    net, vat = split_vat(gross - amt, rate, inclusive(sale.register if sale.register_id else None, st))
    ln.net, ln.vat, ln.total = net, vat, net + vat
    if p is not None and p.track_stock:
        ln.cost = r2(unit_cost(p, store) * qty * ln.factor)
    trk = tracking(p) if p is not None else 'none'
    if trk == 'serial' and qty > 0:
        must(ln.serial, f'{ln.name}: scan the serial number.', 'serial')
    if trk in ('lot', 'lot_expiry', 'expiry') and qty > 0 and not ln.lot:
        ln.lot = ''   # Inventory takes the lot by its removal strategy (FEFO) when the till does not say
    return ln


def _customer(sale, x):
    from ZeoMasters.models import Partner
    if x.get('customer'):
        sale.customer = Partner.objects.filter(pk=x['customer']).first()
    if sale.customer:
        sale.customer_name = sale.customer_name or sale.customer.name
        sale.customer_phone = sale.customer_phone or sale.customer.mobile or sale.customer.phone
        sale.customer_trn = sale.customer_trn or sale.customer.tax_id


def quick_customer(name, phone, user=None, email='', trn=''):
    """find a customer by phone, else add one (shared with CRM and Sales)"""
    from ZeoMasters.models import Partner
    ph = ''.join(c for c in (phone or '') if c.isdigit() or c == '+')
    must(ph or name, 'Enter the phone number or the name.', 'phone')
    if ph:
        tail = ph[-9:]
        p = Partner.objects.filter(Q(mobile__endswith=tail) | Q(phone__endswith=tail)).exclude(status='archived').first()
        if p:
            return p, False
    must(name, 'Enter the name of the new customer.', 'name')
    p = Partner(name=name[:200], first_name=name.split(' ')[0][:80], mobile=ph[:30], email=(email or '')[:254], tax_id=(trn or '')[:40], kind='individual')
    try:
        from ZeoMasters import services as MS
        if hasattr(MS, 'next_number'):
            p.number = MS.next_number('partner', 'BP')
    except Exception:   # noqa: BLE001
        pass
    for f in ('is_customer',):
        if hasattr(p, f):
            setattr(p, f, True)
    p.save()
    try:
        roles = p.roles_text.split(',') if p.roles_text else []
        if 'customer' not in roles:
            p.roles_text = ','.join([r for r in roles if r] + ['customer'])
            p.save(update_fields=['roles_text'])
    except Exception:   # noqa: BLE001
        pass
    return p, True


def walkin(store):
    from ZeoMasters.models import Partner
    if store.default_customer_id:
        return store.default_customer
    st = settings()
    if st.walkin_customer_id:
        return st.walkin_customer
    p = Partner.objects.filter(name='Walk-in customer (POS)').first() or Partner.objects.create(name='Walk-in customer (POS)', kind='individual',
                                                                                              roles_text='customer', first_name='Walk-in')
    st.walkin_customer = p
    st.save(update_fields=['walkin_customer'])
    return p


def _credit_ok(customer, amount, approve_pin, store):
    must(customer is not None, 'Choose the customer of the credit sale.', 'customer')
    must(customer.status == 'active', f'{customer} is {customer.status}.')
    must(not customer.credit_hold, f'{customer} is on credit hold: {customer.credit_hold_reason or "ask finance"}.')
    limit = customer.temp_credit_limit or customer.credit_limit
    must(limit, f'{customer} has no credit limit – Sales › credit control.')
    bal = D0
    try:
        r = _hook('ZeoLedger', 'partner_balance', partner_id=customer.pk)
        if r:
            bal = Decimal(str(r.get('open') if isinstance(r, dict) else r or 0))
    except Exception:   # noqa: BLE001
        bal = customer.balance_receivable or D0
    if bal + amount > limit:
        mode = 'warn'
        try:
            from ZeoMasters.models import MasterSettings
            mode = MasterSettings.get().credit_control
        except Exception:   # noqa: BLE001
            pass
        msg = f'{customer}: {bal:,.2f} open + {amount:,.2f} is over the credit limit {limit:,.2f}.'
        if mode == 'block':
            if approve_pin is None:
                raise POSError(msg + ' A manager approves it.', 'approval_pin', {'approval': [msg]})
            approver(approve_pin, ('manager',), store)
    overdue = customer.balance_overdue or D0
    must(not (overdue > 0 and approve_pin is None and False), '')
    return True


@transaction.atomic
def save_sale(data, register, cashier, user=None, offline=False):
    """a sale, return or exchange from the till – saved once per unique id (a repeated upload gives the saved sale back)"""
    uid = str(data.get('uuid') or data.get('client_uuid') or '').strip()
    must(uid, 'The sale has no unique id.')
    old = Sale.objects.filter(client_uuid=uid).first()
    if old is not None:
        if old.status == 'parked' or (old.status == 'layaway' and data.get('status', 'done') != old.status):
            return _finish_parked(old, data, register, cashier, user)   # v1.98.0 a parked bill saved again (more items, items taken off) is updated
        old._duplicate = True
        return old
    st = settings()
    store = register.store
    must(not register.blocked, f'Register {register} is blocked.')
    shift = Shift.objects.filter(register=register, status='open').first()
    status = data.get('status') or 'done'
    must(status in ('done', 'parked', 'layaway', 'order'), 'Unknown sale status.')
    must(shift is not None or offline or status == 'parked', 'Open the shift first.')
    if shift is None and offline:
        shift = Shift.objects.filter(register=register).order_by('-opened_at').first()
    at = data.get('at')
    at = timezone.datetime.fromisoformat(at.replace('Z', '+00:00')) if isinstance(at, str) and at else timezone.now()
    if timezone.is_naive(at):
        at = timezone.make_aware(at)
    sale = Sale(client_uuid=uid[:40], register=register, store=store, shift=shift, cashier=cashier, at=at, business_date=business_day(at, st),
                kind='return' if data.get('kind') == 'return' else 'sale', status=status, offline=offline,
                customer_name=(data.get('customer_name') or '')[:120], customer_phone=(data.get('customer_phone') or '')[:30],
                customer_trn=(data.get('customer_trn') or '')[:20], note=(data.get('note') or '')[:250], gift_receipt=bool(data.get('gift_receipt')),
                order_kind=data.get('order_kind') or '', deliver_on=data.get('deliver_on') or None, deliver_to=(data.get('deliver_to') or '')[:250],
                service=data.get('service') or '', covers=int(data.get('covers') or 0), source=(data.get('source') or 'till')[:12],
                source_ref=(data.get('source_ref') or '')[:60], car=(data.get('car') or '')[:40], go_code=(data.get('go_code') or '')[:12])
    if offline:
        sale.uploaded_at = timezone.now()
    if data.get('salesperson'):
        sale.salesperson = Cashier.objects.filter(pk=data['salesperson']).first()
    if data.get('from_store'):
        sale.from_store = Store.objects.filter(pk=data['from_store']).first()
        must(not offline, 'Selling from another store needs the internet.')
    if data.get('table'):
        from .models import Table
        sale.table = Table.objects.filter(pk=data['table']).first()
    _customer(sale, data)
    _sale_extras(sale, data, st, cashier, offline, status)
    if sale.kind == 'return':
        sale.original = Sale.objects.filter(Q(number=data.get('original')) | Q(client_uuid=data.get('original')), kind='sale').first() if data.get('original') else None
    # the register numbers its receipts itself (its own series, so offline receipts never clash); the server checks and follows its counter
    num = (data.get('number') or '').strip()
    if num:
        must(num.startswith(register.prefix + '-'), f'Receipt {num} is not from register {register}.')
        if Sale.objects.filter(number=num, register=register).exists():
            old_num, num = num, next_receipt(register)
            audit('sync', f'Receipt {old_num} of {register} was used already – saved as {num}.', user, register.pk)
        else:
            try:
                n = int(num.rsplit('-', 1)[1])
                Register.objects.filter(pk=register.pk, last_no__lt=n).update(last_no=n)
            except (ValueError, IndexError):
                pass
    sale.number = num or next_receipt(register)
    if data.get('approved_by'):
        sale.approved_by = Cashier.objects.filter(pk=data['approved_by'], role__in=('supervisor', 'manager'), is_active=True).first()
        if sale.approved_by:
            audit('approval', f'{sale.number}: approved by {sale.approved_by}' + (' on the register while offline' if offline else '') + '.', user, register.pk)
    sale.save()
    pin = data.get('approval_pin')
    lines = data.get('lines') or []
    must(lines, 'The bill has no items.')
    made = []
    if sale.vat_treatment and cashier.role == 'cashier' and not offline and sale.approved_by is None:
        if pin is None:
            raise POSError(f'Approval needed: {sale.get_vat_treatment_display()}.', 'approval_pin', {'approval': [sale.get_vat_treatment_display()]})
        sale.approved_by = approver(pin, store=store)
        audit('approval', f'{sale.number}: {sale.get_vat_treatment_display()} approved by {sale.approved_by}.', user, register.pk)
    for x in lines:
        if sale.kind == 'return':
            x = dict(x, qty=-abs(dec(x['qty']) if x.get('qty') not in (None, '') else Decimal(1)))   # v1.106.13 a 0 is not a 1
        if sale.source in ('qr', 'web') and x.get('product'):
            from ZeoMasters.models import Product
            from .more import item_available
            ok, why = item_available(store, Product.objects.filter(pk=x['product']).first())
            must(ok, why, 'lines')
        ln = _line(sale, x, store, cashier, st, pin)
        if sale.kind == 'return':
            _check_return_line(sale, ln, x, cashier, pin, offline)
        ln.save()
        made.append(ln)
    from . import phase6 as P6
    P6.after_lines(sale, lines, made)
    _totals(sale, made)
    _service_charge(sale, st)
    if sale.discount and st.discount_needs_customer and sale.kind == 'sale' and not offline:
        must(sale.customer_id or sale.customer_phone, 'A discount needs the customer (POS settings).', 'customer')
    if sale.kind == 'return' and sale.total:
        _check_refund_limit(sale, cashier, pin, offline)
    if status == 'parked':
        _drive(sale)
        sale.save()
        return sale
    if status == 'done':
        P6.apply_rounding(sale, data.get('payments') or [], st)
    _payments(sale, data.get('payments') or [], cashier, pin, offline)
    # invoice type: a VAT-registered customer above the limit gets a full tax invoice (FTA)
    if sale.customer_trn and (abs(sale.total) > st.full_invoice_above or data.get('full_invoice')):
        sale.invoice_type = 'full'
        must(sale.customer_name, 'A tax invoice needs the customer name.', 'customer_name')
    elif data.get('full_invoice'):
        sale.invoice_type = 'full'
    _drive(sale)
    sale.save()
    if status == 'done':
        _complete(sale, user)
        _free_table(sale)
        if sale.sales_order:
            from .more import close_order
            close_order(sale, user)
    elif status in ('layaway', 'order'):
        must(sale.paid > 0 or status == 'order', 'Take the deposit of the layaway.', 'payments')
        _deposit_note(sale)
    if sale.kind == 'sale' and sale.status == 'done':
        for ln in made:
            if ln.is_giftcard:
                _issue_card(sale, ln, (next((x for x in lines if x.get('giftcard') and (x.get('name') or 'Gift card')[:200] == ln.name), {}) or {}).get('giftcard'))
    return sale


def business_day(at, st=None):
    """v1.98.0 the business day of a moment: before the day's start time (e.g. 05:00) it is still the day before"""
    st = st or settings()
    loc = timezone.localtime(at)
    if st.day_starts_at and loc.time() < st.day_starts_at:
        return (loc - timedelta(days=1)).date()
    return loc.date()


def _call_no(store, day):
    """short order numbers 1–99 a day per store, to call out"""
    last = Sale.objects.filter(store=store, business_date=day, call_no__isnull=False).order_by('-id').values_list('call_no', flat=True).first()
    return (last % 99) + 1 if last else 1


def _sale_extras(sale, data, st, cashier, offline, status):
    """v1.98.0 order type, VAT treatment, tags, prompts, brand, scheduled time, Sales order, short number – and the settings' checks"""
    from .models import Brand, OrderType
    if data.get('order_type'):
        sale.order_type = OrderType.objects.filter(pk=data['order_type'], is_active=True).first()
        if sale.order_type and sale.order_type.service and not sale.service:
            sale.service = sale.order_type.service
    vt = data['vat_treatment'] if 'vat_treatment' in data else (sale.register.vat_treatment if sale.register_id else '')
    vt = vt or ''
    must(vt in ('', 'export', 'dz'), 'Unknown VAT treatment.')
    sale.vat_treatment = vt
    tags = [str(x)[:30] for x in data.get('tags') or [] if str(x).strip()][:10]
    sale.tags = tags
    sale.answers = [a for a in data.get('answers') or [] if isinstance(a, dict)][:30]
    if sale.answers:
        from .more import check_answers
        check_answers(data)
    if data.get('brand'):
        sale.brand = Brand.objects.filter(pk=data['brand']).first()
    if data.get('scheduled_at'):
        sat = timezone.datetime.fromisoformat(str(data['scheduled_at']).replace('Z', '+00:00'))
        sale.scheduled_at = timezone.make_aware(sat) if timezone.is_naive(sat) else sat
    sale.sales_order = (data.get('sales_order') or '')[:30]
    if offline:
        return
    if sale.kind == 'sale' and status == 'done' and st.tag_required and st.order_tags and not tags and sale.source in ('', 'till'):
        raise POSError('Choose the order tag (POS settings).', 'tags')
    if st.salesperson_required and sale.kind == 'sale' and sale.salesperson_id is None and sale.source in ('', 'till') and status == 'done':
        raise POSError('Choose the salesperson (POS settings).', 'salesperson')
    if sale.service == 'dine_in' and st.dinein_needs_table and sale.source in ('', 'till'):
        must(data.get('table'), 'Dine-in needs the table (POS settings).', 'table')
        must(int(data.get('covers') or 0) > 0, 'Dine-in needs the number of guests (POS settings).', 'covers')
    if st.short_numbers and sale.kind == 'sale':
        sale.call_no = _call_no(sale.store, sale.business_date)


def _finish_parked(sale, data, register, cashier, user):
    """recall: a parked bill is finished (lines may have changed) or a layaway is paid off"""
    st = settings()
    pin = data.get('approval_pin')
    if sale.status == 'parked':
        from . import fnb as F
        before = F.sent_snapshot(sale)   # v1.98.0 items taken off after they went to the kitchen get a CANCEL KOT
        sale.lines.all().delete()
        made = []
        for x in data.get('lines') or []:
            ln = _line(sale, x, sale.store, cashier, st, pin)
            ln.save()
            made.append(ln)
        must(made, 'The bill has no items.')
        from . import phase6 as P6
        P6.after_lines(sale, data.get('lines') or [], made)
        if before:
            F.cancel_to_kitchen(sale, before, F.sent_snapshot(sale))
        _totals(sale, made)
        _service_charge(sale, st)
        _customer(sale, data)
        sale.cashier = cashier
        sale.shift = Shift.objects.filter(register=register, status='open').first() or sale.shift
        sale.status = data.get('status') or 'done'
        if sale.status == 'parked':
            sale.save()
            return sale
    if (data.get('status') or 'done') == 'done' and not sale.paid:
        from . import phase6 as P6
        P6.apply_rounding(sale, data.get('payments') or [], st)
    _payments(sale, data.get('payments') or [], cashier, pin, False, add=True)
    sale.status = data.get('status') or 'done'
    if sale.status == 'done':
        must(sale.paid >= sale.total, f'{sale.total - sale.paid:,.2f} is still to pay.', 'payments')
    if data.get('car'):
        sale.car = str(data['car'])[:40]
    _drive(sale)
    sale.save()
    if sale.status == 'done':
        _complete(sale, user)
        _free_table(sale)
    return sale


def _free_table(sale):
    """v1.107.4 a dine-in bill paid: its table is free again when no other bill is open on it (before, the table stayed
    "Seated" / "Ordered" on the floor plan for the rest of the day – the till has no button to free it)"""
    if not sale.table_id or sale.kind != 'sale':
        return
    if Sale.objects.filter(table_id=sale.table_id, status='parked').exclude(pk=sale.pk).exists():
        return
    from .models import Table
    Table.objects.filter(pk=sale.table_id).update(status='free', seated_at=None)


def _service_charge(sale, st=None):
    st = st or settings()
    sale.service_charge = D0
    on = sale.order_type.service_charge if sale.order_type_id else sale.service == 'dine_in'
    if on and st.service_charge_pct and sale.kind == 'sale':
        sale.service_charge = r2(sale.subtotal * st.service_charge_pct / 100)
        sale.total += sale.service_charge


def _totals(sale, lines):
    sale.subtotal = sum((ln.net for ln in lines), D0)
    sale.vat = sum((ln.vat for ln in lines), D0)
    sale.total = sum((ln.total for ln in lines), D0)
    sale.discount = sum((ln.discount for ln in lines), D0)
    sale.cost = sum((ln.cost for ln in lines), D0)


def _check_return_line(sale, ln, x, cashier, pin, offline):
    st = settings()
    org = sale.original
    if org is None:
        if x.get('no_receipt'):
            return   # a return without the receipt is approved below with the refund
        raise POSError('Find the receipt of the return (or mark it as a return without receipt).', 'original')
    must(org.status == 'done', f'Receipt {org.number} is {org.get_status_display().lower()}.')
    days = (sale.business_date - org.business_date).days
    if days > st.return_days and pin is None:
        raise POSError(f'Receipt {org.number} is {days} days old (returns within {st.return_days} days) – a supervisor approves.', 'approval_pin',
                       {'approval': [f'{days} days old']})
    if days > st.return_days:
        approver(pin, store=sale.store)
    ol = org.lines.filter(pk=x.get('original_line')).first() if x.get('original_line') else org.lines.filter(product=ln.product).first()
    must(ol is not None, f'{ln.name} is not on receipt {org.number}.')
    back = -(SaleLine.objects.filter(original_line=ol, sale__status='done').aggregate(v=Sum('qty'))['v'] or D0)
    must(abs(ln.qty) <= ol.qty - back, f'{ln.name}: {ol.qty - back:g} can be returned ({back:g} returned already).', 'qty')
    ln.original_line = ol
    # the refund is the price paid: the original price, its discount share and VAT
    share = abs(ln.qty) / ol.qty
    ln.price, ln.list_price, ln.tax, ln.tax_rate = ol.price, ol.list_price, ol.tax, ol.tax_rate
    # v1.101.2 the total is the share of what was paid (39.00 for 1 of 2 at 39.00 – not net and VAT rounded apart, 39.01); the VAT its share,
    # the net the rest; the last pieces returned take what is left, so a receipt returned in parts refunds exactly what was paid
    if abs(ln.qty) == ol.qty - back:
        prev = SaleLine.objects.filter(original_line=ol, sale__status='done').aggregate(t=Sum('total'), v=Sum('vat'), d=Sum('discount'), c=Sum('cost'))
        ln.total = -(ol.total + (prev['t'] or D0))
        ln.vat = -(ol.vat + (prev['v'] or D0))
        ln.discount = -(ol.discount + (prev['d'] or D0))
        ln.cost = -(ol.cost + (prev['c'] or D0))
    else:
        ln.total, ln.vat = -r2(ol.total * share), -r2(ol.vat * share)
        ln.discount = -r2(ol.discount * share)
        ln.cost = -r2(ol.cost * share)
    ln.net = ln.total - ln.vat
    ln.lot, ln.serial = ol.lot, ol.serial
    ln.reason = Reason.objects.filter(pk=x.get('reason')).first() if x.get('reason') else ln.reason
    must(ln.reason is not None, f'{ln.name}: choose the reason of the return.', 'reason')
    ln.restock = ln.reason.restock if ln.reason else True
    ln.approved_by = None


def _check_refund_limit(sale, cashier, pin, offline):
    st = settings()
    refund = -sale.total
    nr = sale.original is None
    if offline and refund > st.offline_refund_limit:
        raise POSError(f'Refunds above {st.offline_refund_limit:,.2f} wait for the internet.', 'payments')
    if cashier.role == 'cashier' and (nr or refund > st.offline_refund_limit) and sale.approved_by is None:
        if pin is None:
            raise POSError(('A return without receipt' if nr else f'A refund of {refund:,.2f}') + ' needs a supervisor.', 'approval_pin',
                           {'approval': ['refund']})
        sale.approved_by = approver(pin, store=sale.store)


def _fx(method, amount_foreign):
    rate = method.rate
    if not rate:
        try:
            from ZeoLedger import services as LS
            rate = LS.fx(method.currency, today())
        except Exception:   # noqa: BLE001
            rate = D0
    must(rate, f'No rate for {method.currency} today – enter it in POS › Payment methods.')
    return Decimal(str(rate)), r2(dec(amount_foreign) * Decimal(str(rate)))


def _payments(sale, pays, cashier, pin, offline, add=False):
    """the payments: cash (with change in AED), foreign cash at the day's rate, card, split, tips, gift cards, store credit, credit sale"""
    if not add:
        sale.payments.all().delete()
    total_due = sale.total - (sale.paid if add else D0)
    got, tips, change = D0, D0, D0
    for x in pays:
        _mk = str(x.get('method') or '').strip()   # v1.106.9 (flow test): a method by its code ("cash") was a server error 500
        m = (PayMethod.objects.filter(pk=int(_mk)).first() if _mk.isdigit() else None) or (PayMethod.objects.filter(code__iexact=_mk).first() if _mk else None)
        must(m is not None and m.is_active, 'Choose the payment method.', 'payments')
        if offline:
            must(m.offline_ok and m.kind not in ('credit', 'giftcard', 'points', 'link', 'bnpl'), f'{m.name} waits for the internet.')
        p = SalePayment(sale=sale, method=m, tip=r2(x.get('tip')) if m.allows_tip else D0, reference=(x.get('reference') or '')[:60])
        # v1.107.2 (QA 4/16) a tip of -5 was saved: 5 off the tips account and the drawer
        must(p.tip >= 0, f'{m.name}: the tip cannot be below 0.', 'payments')
        if m.kind == 'foreign':
            p.currency = m.currency
            p.foreign_amount = r2(x.get('foreign_amount') or x.get('amount'))
            p.rate, p.amount = _fx(m, p.foreign_amount)
        else:
            p.amount = r2(x.get('amount'))
        # v1.106.13 (QA 4/16) a sale paid card 51.09 + cash -10.00: the card was charged 10 more and the drawer paid it out – a refund is a return
        must(sale.kind != 'sale' or p.amount >= 0, f'{m.name}: a payment of a sale cannot be below 0 – a refund is a return.', 'payments')
        if m.needs_reference and sale.kind == 'sale' and p.amount > 0:
            must(p.reference, f'{m.name}: enter the approval or reference number.', 'reference')
        if m.kind in ('giftcard', 'storecredit'):
            p.card = _use_card(sale, m, x.get('card') or x.get('reference'), p.amount)
        if m.kind == 'credit':
            _credit_ok(sale.customer, p.amount, pin, sale.store)
        if m.kind == 'points' and sale.kind == 'sale':
            from .growth import POINT_VALUE, member_of, redeem
            pts = int((p.amount / POINT_VALUE).to_integral_value())
            p.amount = redeem(member_of(sale.customer), pts, sale)
            p.reference = f'{pts} points'
        if m.kind == 'staff':
            must(sale.customer and sale.customer.employee_id, 'A staff meal or staff account needs the employee as the customer.', 'customer')
        if sale.kind == 'return':
            p.amount = -abs(p.amount)
        got += p.amount
        tips += p.tip
        p.save()
    if sale.kind == 'return':
        must(r2(got) == r2(sale.total) or not pays and sale.total == 0, f'Refund {abs(sale.total):,.2f} (entered {abs(got):,.2f}).', 'payments')
        _refund_methods(sale)
    else:
        if sale.status == 'done':
            must(got >= total_due, f'{total_due - got:,.2f} is still to pay.', 'payments')
            over = got - total_due
            if over > 0:
                cash = [p for p in sale.payments.all() if p.method.gives_change or p.method.kind in ('cash', 'foreign')]
                must(cash, f'Only cash gives change – the card payments are {over:,.2f} more than the bill.', 'payments')
                change = over
                c = cash[-1]
                c.amount -= over   # the change comes out of the cash taken: the drawer keeps the bill amount
                c.save(update_fields=['amount'])
    sale.paid = (sale.paid if add else D0) + got - change
    sale.change = change
    sale.tip = (sale.tip if add else D0) + tips   # the tip is on top of the amount paid for the bill (posted to the tips account)


def _refund_methods(sale):
    """the refund goes back to the original method (setting); the cashier may give store credit instead"""
    st = settings()
    if not (st.refund_to_original and sale.original_id):
        return
    org = {p.method.kind for p in sale.original.payments.select_related('method')}
    for p in sale.payments.select_related('method'):
        if p.method.kind in ('storecredit',):
            continue
        if p.method.kind == 'cash' and org and 'cash' not in org and not org <= {'foreign'}:
            raise POSError(f'Receipt {sale.original.number} was paid by {", ".join(sorted(org))} – refund it the same way or as store credit.', 'payments')


def _card(code, kind):
    c = GiftCard.objects.select_for_update().filter(code=(code or '').strip().upper()).first()
    must(c is not None, f'{"Gift card" if kind == "gift" else "Store credit"} {code} is not known.', 'card')
    return c


def _use_card(sale, method, code, amount):
    kind = 'gift' if method.kind == 'giftcard' else 'credit'
    if sale.kind == 'return' and kind == 'credit':
        # a refund as store credit: a new store credit card (or the customer's) is loaded
        c = GiftCard.objects.filter(code=(code or '').strip().upper()).first() if code else None
        if c is None:
            c = GiftCard.objects.create(code=new_card_code('SC'), kind='credit', customer=sale.customer, sale=sale)
        c.balance += abs(amount)
        c.initial += abs(amount)
        c.status = 'active'
        c.save()
        GiftCardMove.objects.create(card=c, sale=sale, amount=abs(amount), note=f'Refund {sale.number}')
        return c
    c = _card(code, kind)
    must(c.kind == kind, f'{c.code} is a {c.get_kind_display().lower()}.')
    must(c.status == 'active', f'{c.code} is {c.get_status_display().lower()}.')
    must(c.expires is None or c.expires >= today(), f'{c.code} expired on {c.expires:%d/%m/%Y}.' if c.expires else '')
    must(c.balance >= amount, f'{c.code} has {c.balance:,.2f} left.', 'payments')
    c.balance -= amount
    c.status = 'used' if c.balance == 0 else 'active'
    c.save()
    GiftCardMove.objects.create(card=c, sale=sale, amount=-amount, note=f'Paid {sale.number}')
    return c


def new_card_code(prefix='GC'):
    while True:
        c = f'{prefix}{uuid.uuid4().int % 10 ** 10:010d}'
        if not GiftCard.objects.filter(code=c).exists():
            return c


def _issue_card(sale, ln, code=None):
    if isinstance(code, dict):   # v1.98.0 wallet top-up: {wallet: true, card: code or ''}
        return _top_up(sale, ln, code)
    code = (code if isinstance(code, str) and code.strip() and code is not True else new_card_code('GC')).strip().upper()
    old = GiftCard.objects.filter(code=code).first()
    if old is not None and ln.note.startswith('Top up'):
        return _top_up(sale, ln, {'card': code})
    must(old is None, f'Gift card {code} is in use already.')
    c = GiftCard.objects.create(code=code, kind='gift', customer=sale.customer, initial=ln.total, balance=ln.total, sale=sale,
                                expires=today() + timedelta(days=365))
    GiftCardMove.objects.create(card=c, sale=sale, amount=ln.total, note=f'Sold {sale.number}')
    ln.note = f'Card {c.code}'
    ln.save(update_fields=['note'])
    return c


def _top_up(sale, ln, x):
    """v1.98.0 the customer pays to load the wallet (store credit) or a gift card; the money is a liability until spent"""
    code = (x.get('card') or '').strip().upper()
    c = GiftCard.objects.select_for_update().filter(code=code).first() if code else None
    if c is None and x.get('wallet'):
        must(sale.customer_id, 'Choose the customer of the wallet.', 'customer')
        c = GiftCard.objects.select_for_update().filter(customer=sale.customer, kind='credit').exclude(status='blocked').order_by('pk').first()
        if c is None:
            c = GiftCard.objects.create(code=new_card_code('SC'), kind='credit', customer=sale.customer, initial=D0, balance=D0, sale=sale)
    must(c is not None, f'Card {code} was not found.')
    must(c.status != 'blocked', f'Card {c.code} is blocked.')
    c.status = 'active'
    if c.expires and c.expires < today():
        c.expires = today() + timedelta(days=365)
    c.balance += ln.total
    c.save()
    GiftCardMove.objects.create(card=c, sale=sale, amount=ln.total, note=f'Top up {sale.number}')
    ln.note = f'Top up {c.code}'
    ln.save(update_fields=['note'])
    return c


def _deposit_note(sale):
    audit('layaway', f'{sale.get_status_display()} {sale.number}: deposit {sale.paid:,.2f} of {sale.total:,.2f}.', None, sale.pk)


def _complete(sale, user=None):
    """a finished sale: stock out of the store (or back in for a return); a credit sale or a tax invoice to a company gets its own invoice"""
    post_stock(sale, user)
    if settings().kitchen_after_payment and sale.kind == 'sale' and sale.lines.filter(kitchen_status='').exists():
        try:   # v1.98.0 quick service: the order goes to the kitchen once it is paid
            from . import fnb as F
            F.send_to_kitchen(sale, at=getattr(sale, 'at', None))
        except Exception:   # noqa: BLE001
            log.exception('POS: %s not sent to the kitchen', sale.number)
    if any(p.method.kind == 'credit' for p in sale.payments.select_related('method')):
        own_invoice(sale, user)
    try:
        from .growth import earn
        earn(sale)
    except Exception:   # noqa: BLE001
        log.exception('POS: loyalty points not given for %s', sale.number)
    from .phase6 import on_complete
    on_complete(sale, user)   # v1.99.0 warranties, tickets, the next-visit coupon, Scan & Go, repairs


def _drive(sale):
    """v1.99.0 drive-through: ordered (parked, to the pay window) → paid (to the pickup window) → served"""
    if sale.service != 'drive' or sale.kind != 'sale':
        return
    from .phase6 import drive_mark
    if not (sale.drive_times or {}).get('order'):
        drive_mark(sale, 'order')
    if sale.status == 'parked' and sale.drive_stage in ('', 'order'):
        drive_mark(sale, 'pay')
    elif sale.status == 'done' and sale.drive_stage in ('', 'order', 'pay'):
        drive_mark(sale, 'pickup')


def _has_stock_lines(sale):
    """v1.107.2 the sale has a line Inventory should take out of stock"""
    if sale.order_kind in ('ship',) or not (sale.from_store or sale.store).warehouse_id:
        return False
    from .fnb import recipe_of
    for ln in sale.lines.select_related('product'):
        if not ln.product_id or ln.is_giftcard or (sale.kind == 'return' and not ln.restock):
            continue
        if ln.product.track_stock or recipe_of(ln.product) or any(isinstance(m, dict) and m.get('product') for m in ln.modifiers or []):
            return True
    return False


def post_stock(sale, user=None):
    if sale.stock_ref or sale.order_kind in ('ship',):
        return None
    store = sale.from_store or sale.store
    if not store.warehouse_id:
        return None
    rows = {}
    for ln in sale.lines.select_related('product'):
        if not ln.product_id or ln.is_giftcard:
            continue
        from .fnb import recipe_of
        if not ln.product.track_stock and not recipe_of(ln.product) and not any(isinstance(m, dict) and m.get('product') for m in ln.modifiers or []):
            continue
        if sale.kind == 'return' and not ln.restock:
            continue
        for pid, q in _components(ln):
            k = (pid, ln.lot, ln.serial)
            rows[k] = rows.get(k, D0) + abs(q)
    if not rows:
        return None
    kind = 'return_in' if sale.kind == 'return' else 'delivery'
    lines = [{'product_id': pid, 'qty': float(q), 'lot': lot, 'serial': ser} for (pid, lot, ser), q in rows.items()]
    src = None   # v1.105.3 a return comes back at the cost the sale took (before: at the current cost – not the sale's with FIFO, LIFO, lots)
    if kind == 'return_in' and sale.original_id and sale.original.stock_ref:
        try:
            from ZeoInventory.models import StockDoc
            src = StockDoc.objects.filter(number=sale.original.stock_ref.split(',')[0].strip(), kind='delivery').values_list('pk', flat=True).first()
        except Exception:   # noqa: BLE001 – Inventory not installed
            src = None
    try:
        r = _hook('ZeoInventory', 'post_doc', kind=kind, warehouse_id=store.warehouse_id, lines=lines, date=sale.business_date, return_of_id=src,
                  partner_id=(sale.customer or walkin(sale.store)).pk, reference=sale.number, origin_app='ZeoPOS', origin_ref=sale.number, user=user,
                  reason_code='')
    except Exception as e:   # noqa: BLE001
        msg = getattr(e, 'message', None) or str(e)
        audit('stock', f'{sale.number}: stock not posted – {msg}', user, sale.pk)
        Sale.objects.filter(pk=sale.pk).update(stock_ref='')
        return None
    if r:
        Sale.objects.filter(pk=sale.pk).update(stock_ref=r['number'][:60])
        sale.stock_ref = r['number']
    return r


def _components(ln):
    """a kit takes its components (Inventory kits) and a recipe item its ingredients (phase 3, Manufacturing BOM)"""
    qty = ln.qty * (ln.factor or 1)
    try:
        from ZeoInventory.models import KitComponent
        kit = list(KitComponent.objects.filter(kit_id=ln.product_id))
        if kit:
            return [(k.component_id, qty * k.qty) for k in kit]
    except Exception:   # noqa: BLE001
        pass
    from .fnb import recipe_of
    rec = recipe_of(ln.product)
    if rec:
        out = [(pid, qty * q) for pid, q in rec]
        for m in ln.modifiers or []:
            if isinstance(m, dict) and m.get('product'):
                out.append((int(m['product']), qty * dec(m.get('qty') or 1)))
        return out
    out = [(ln.product_id, qty)]
    for m in ln.modifiers or []:
        if isinstance(m, dict) and m.get('product'):
            out.append((int(m['product']), qty * dec(m.get('qty') or 1)))
    return out


def own_invoice(sale, user=None):
    """a credit sale (and a full tax invoice to a company on request) is an invoice of its own to the customer in Accounting"""
    if sale.ledger_doc_id:
        return None
    lines = [{'product_id': ln.product_id, 'description': ln.name, 'qty': float(abs(ln.qty)), 'price': float(r2(ln.net / abs(ln.qty))) if ln.qty else 0,
              'tax_code': treatment(ln)} for ln in sale.lines.all()]
    r = _hook('ZeoLedger', 'make_doc', kind='credit' if sale.kind == 'return' else 'invoice', partner_id=sale.customer_id, date=sale.business_date, lines=lines,
              reference=sale.number, emirate=sale.store.emirate, branch_id=sale.store.branch_id, source='pos', source_ref=sale.number, user=user,
              original_id=sale.original.ledger_doc_id if sale.original_id else None)
    if r:
        Sale.objects.filter(pk=sale.pk).update(ledger_doc_id=r['id'], ledger_ref=r['number'][:60])
        sale.ledger_doc_id, sale.ledger_ref = r['id'], r['number']
        # the part paid now (a deposit or a split with cash) is received against the invoice
        for p in sale.payments.select_related('method').exclude(method__kind='credit'):
            j = _journal_of(p.method, sale.store)
            if j and p.amount > 0:
                _hook('ZeoLedger', 'receive', partner_id=sale.customer_id, doc_id=r['id'], journal_id=j.pk, amount=float(p.amount), date=sale.business_date,
                      method='card' if p.method.kind == 'card' else 'cash', user=user)
    return r


@transaction.atomic
def void_sale(sale, reason, cashier, pin=None, user=None):
    """a parked or layaway bill is voided before it is finished; a finished sale is returned, never voided"""
    must(sale.status in ('parked', 'layaway', 'order'), f'{sale.number} is finished – make a return instead.')
    must(reason is not None, 'Choose the reason of the void.', 'reason')
    if settings().void_needs_customer:
        must(sale.customer_id or sale.customer_phone, 'A void needs the customer (POS settings).', 'customer')
    if cashier.role == 'cashier':
        sale.approved_by = approver(pin, store=sale.store)
    if sale.status in ('layaway', 'order') and sale.paid:
        must(False, f'{sale.number} has a deposit of {sale.paid:,.2f} – refund it with a return first.')
    if sale.status == 'parked':
        from . import fnb as F
        before = F.sent_snapshot(sale)
        if before:
            F.cancel_to_kitchen(sale, before)   # v1.98.0 the kitchen stops cooking a voided order
    sale.status, sale.void_reason = 'void', reason
    sale.save(update_fields=['status', 'void_reason', 'approved_by'])
    audit('void', f'Void {sale.number} {sale.total:,.2f} by {cashier} ({reason}).', user, sale.shift_id or 0)
    return sale


def no_sale(shift, cashier, reason=None, user=None):
    must(shift.status == 'open', 'The shift is closed.')
    audit('no_sale', f'Drawer opened without a sale by {cashier}' + (f' ({reason})' if reason else '') + '.', user, shift.pk)


def void_line_log(shift, cashier, name, amount, user=None):
    """a line taken off the bill before payment (logged – the alerts count them)"""
    audit('void_line', f'{cashier} took off {name} ({dec(amount):,.2f}).', user, shift.pk if shift else 0)


# ------------------------------------------------------------------ postings in Accounting (Z)
def _journal_of(method, store):
    if method.kind == 'cash' and store.cash_journal_id:
        return store.cash_journal
    return method.journal


@transaction.atomic
def post_shift(shift, user=None):
    """the shift in Accounting, once: one summarised tax invoice to the walk-in customer for the sales (by VAT treatment and income account,
    in the emirate of the store) and one credit note for the returns; the takings go into each payment method's clearing account against the
    invoice, the refunds out of it against the credit note; cash over / short, paid in and out and the safe drops. Credit sales have their
    own invoices already and are left out. The Z report ties to it: invoice − credit note = the takings by method."""
    shift = Shift.objects.select_for_update().get(pk=shift.pk)
    must(shift.status == 'closed', 'Close the shift (Z) first.' if shift.status == 'open' else 'This shift is posted already.')
    must(linked(app(), 'ZeoLedger'), 'Accounting is not linked – the shift stays closed until it is.')
    if PayMethod.objects.filter(journal__isnull=True, kind__in=('cash', 'foreign', 'card', 'giftcard', 'storecredit', 'bnpl', 'link', 'points')).exists():
        ensure_accounts()   # v1.101.2 Accounting switched on after POS: its clearing accounts are made now, not only at POS activation
    from ZeoLedger import services as LS
    from ZeoLedger.models import Document, DocumentLine, GLAccount, Journal, Tax
    st = settings()
    store = shift.store
    cust = walkin(store)
    done = Sale.objects.filter(shift=shift, status='done')
    for s in done.filter(stock_ref=''):
        post_stock(s, user)
    # v1.107.2 (Retail test): a sale Inventory refused (no stock on its date, negative stock not allowed) was posted to Accounting all the same –
    # the revenue without its cost of goods sold, and only the POS audit log said so. The shift waits until the stock is there.
    missing = [s for s in done.filter(stock_ref='') if _has_stock_lines(s)]
    if missing:
        why = POSEvent.objects.filter(model='audit.stock', object_id=missing[0].pk).order_by('-pk').values_list('text', flat=True).first() or ''
        raise POSError(f'{len(missing)} receipt(s) of this shift are not taken out of stock yet' + (f' – {why.split(" – ", 1)[-1]}' if why else '') +
                       ' Receive the stock (or allow negative stock in the warehouse), press "Post Stock Again", then post the shift.')
    sales = done.filter(ledger_doc_id__isnull=True)
    posting = []

    def summary(qs, sign):
        groups, extra = {}, []
        gc = tips = svc = rnd = D0
        for s in qs:
            tips += s.tip
            svc += s.service_charge
            rnd += s.rounding
            for ln in s.lines.select_related('product', 'tax'):
                if ln.is_giftcard:
                    gc += ln.total
                    continue
                acc = (ln.product.income_account if ln.product_id else '') or ''
                if acc and not GLAccount.objects.filter(code=acc).exists():
                    acc = ''
                k = (treatment(ln), acc)
                n0, v0 = groups.get(k, (D0, D0))
                groups[k] = (n0 + ln.net, v0 + ln.vat)
        # v1.107.3 each line carries the VAT of its receipts: before, VAT was worked out again on the shift's summed net and the
        # VAT return differed by a few fils from the VAT printed on the receipts (Al Waha test: 157.17 posted, 157.16 on the receipts)
        lines = [{'description': f'POS {"sales" if sign > 0 else "returns"} {shift.number} – {tr}', 'qty': 1, 'price': float(r2(net * sign)), 'tax_code': tr,
                  'account_code': acc or None, 'vat': float(r2(vat * sign))} for (tr, acc), (net, vat) in sorted(groups.items()) if net]
        if gc:
            extra.append({'description': f'Gift cards sold {shift.number}', 'qty': 1, 'price': float(gc * sign), 'tax_code': 'OS',
                          'account_code': _acc(st.giftcard_account, 'Gift cards (liability)')})
        if tips:
            extra.append({'description': f'Tips {shift.number}', 'qty': 1, 'price': float(tips * sign), 'tax_code': 'OS', 'account_code': _acc(st.tips_account, 'Tips payable')})
        if rnd:   # v1.99.0 cash rounding
            extra.append({'description': f'Cash rounding {shift.number}', 'qty': 1, 'price': float(rnd * sign), 'tax_code': 'OS',
                          'account_code': _acc(st.rounding_account, 'Cash rounding', 'expense')})
        if svc:
            extra.append({'description': f'Service charge {shift.number}', 'qty': 1, 'price': float(svc * sign), 'tax_code': 'SR',
                          'account_code': _acc(st.service_charge_account, 'Service charge income', 'revenue')})
        return lines + extra

    def make(kind, lines, takings, original=None):
        r = _hook('ZeoLedger', 'make_doc', kind=kind, partner_id=cust.pk, date=shift.business_date, lines=lines, reference=shift.number, emirate=store.emirate,
                  branch_id=store.branch_id, source='pos', source_ref=shift.number, user=user, post=False, original_id=original.pk if original else None)
        must(r, 'Accounting did not make the shift document.')
        doc = Document.objects.get(pk=r['id'])
        diff = r2(takings - doc.total)
        if diff and abs(diff) <= Decimal('5'):
            # each receipt's VAT is rounded on the receipt; the difference to the summary's VAT is the receipts' rounding
            DocumentLine.objects.create(doc=doc, description=f'Receipt rounding {shift.number}', qty=1, price=diff, account=LS.account('rounding'),
                                        tax=Tax.objects.filter(code='OS').first())
            LS.calc_doc(doc)
        if original is not None:
            doc.original = None   # the credit note is settled by the refunds below, not against the invoice (paid by the takings)
            doc.save(update_fields=['original'])
        if not doc.number:   # v1.106.6 the shift summary has its own series (POSI- / POSC-): it took the next INV- / CN- number of the customer
            # invoices, so the tax-invoice series had gaps a reader could not explain; each receipt is the simplified tax invoice
            from ZeoMasters.docnumbers import free
            pre = 'POSI' if kind == 'invoice' else 'POSC'
            doc.number = free(lambda: LS.next_number(pre, on=getattr(doc, 'date', None)))
            doc.save(update_fields=['number'])
        LS.post_doc(doc, user)
        doc.refresh_from_db()
        posting.append({'what': 'invoice' if kind == 'invoice' else 'credit note', 'number': doc.number, 'amount': float(doc.total)})
        return doc

    def by_method(qs):
        out = {}
        for p in SalePayment.objects.filter(sale__in=qs).select_related('method'):
            out[p.method_id] = out.get(p.method_id, D0) + p.amount + p.tip
        return out
    s_qs, r_qs = sales.filter(kind='sale'), sales.filter(kind='return')
    inv = note = None
    if s_qs.exists():
        pm = by_method(s_qs)
        inv = make('invoice', summary(s_qs, 1), sum(pm.values(), D0))
        for mid, amt in pm.items():
            if amt <= 0:
                continue
            m = PayMethod.objects.get(pk=mid)
            j = _journal_of(m, store)
            must(j is not None, f'Payment method {m.name} has no clearing account in Accounting – POS › Payment methods.')
            rr = _hook('ZeoLedger', 'receive', partner_id=cust.pk, doc_id=inv.pk, journal_id=j.pk, amount=float(amt), date=shift.business_date,
                       method='card' if m.kind in ('card', 'bnpl', 'link') else 'cash', user=user)
            posting.append({'what': f'takings {m.code}', 'number': rr['number'] if rr else '', 'amount': float(amt)})
    if r_qs.exists():
        pm = by_method(r_qs)
        note = make('credit', summary(r_qs, -1), -sum(pm.values(), D0), original=inv)
        gj = Journal.objects.filter(kind='outbox', is_active=True).first() or Journal.objects.filter(kind='general', is_active=True).first()
        rec = LS.account('receivable')
        for mid, amt in pm.items():
            if amt >= 0:
                continue
            m = PayMethod.objects.get(pk=mid)
            j = _journal_of(m, store)
            must(j is not None and j.account_id, f'Payment method {m.name} has no clearing account in Accounting – POS › Payment methods.')
            e = LS.make_entry(gj, shift.business_date, [{'account': rec, 'debit': -amt, 'partner': cust, 'doc': note, 'description': f'Refunds {m.name} {shift.number}'},
                                                        {'account': j.account, 'credit': -amt, 'description': f'Refunds {m.name} {shift.number}'}],
                              narration=f'POS refunds {shift.number}', reference=shift.number, source='outbox', source_ref=f'pos:{shift.number}:{m.code}',
                              partner=cust, user=user)
            posting.append({'what': f'refunds {m.code}', 'number': e.number, 'amount': float(amt)})
        note.balance = D0
        note.status = 'paid'
        note.save(update_fields=['balance', 'status'])
    # cash over / short, paid in and out, safe drops
    cash_j = store.cash_journal or (PayMethod.objects.filter(kind='cash', is_active=True).exclude(journal=None).first() or PayMethod()).journal

    def cash_entry(what, amount_in, account_code, text, ref):
        dr, cr = (amount_in, D0) if amount_in > 0 else (D0, -amount_in)
        jr = _hook('ZeoLedger', 'journal', date=shift.business_date, lines=[{'bank': True, 'debit': float(dr), 'credit': float(cr), 'description': text},
                                                                           {'account_code': account_code, 'debit': float(cr), 'credit': float(dr), 'description': text}],
                   narration=f'POS {text} {shift.number}', reference=shift.number, source_ref=f'pos:{shift.number}:{ref}', branch_id=store.branch_id, user=user,
                   bank_journal_id=cash_j.pk)
        posting.append({'what': what, 'number': jr['number'] if jr else '', 'amount': float(amount_in)})
    if cash_j:
        if shift.over_short:
            cash_entry('over / short', shift.over_short, _acc(st.over_short_account, 'Cash over / short', 'expense'), 'cash over / short', 'os')
        for m in shift.moves.filter(kind__in=('in', 'out')).select_related('reason'):
            cash_entry(m.get_kind_display().lower(), m.amount if m.kind == 'in' else -m.amount, m.account or _acc(st.over_short_account, 'Cash over / short', 'expense'),
                       f'{m.get_kind_display().lower()}: {m.reason or m.note}', f'm{m.pk}')
        drops = shift.moves.filter(kind='drop').aggregate(v=Sum('amount'))['v'] or D0
        if drops and store.safe_journal_id and store.safe_journal_id != cash_j.pk and store.safe_journal.account_id:
            cash_entry('safe drops', -drops, store.safe_journal.account.code, 'safe drops', 'drop')
    shift.invoice_ref = ' / '.join(x.number for x in (inv, note) if x)
    shift.posting = posting
    shift.status = 'posted'
    shift.posted_at = timezone.now()
    shift.totals = shift_report(shift)
    shift.save()
    audit('post', f'{shift} posted: ' + '; '.join(f'{x["what"]} {x["number"]} {x["amount"]:,.2f}' for x in posting), user, shift.pk)
    return shift


def _acc(code, name, kind='liability'):
    """the account code, made in the chart from its neighbour the first time (as Accounting does for its own roles)"""
    from ZeoLedger.models import GLAccount
    if GLAccount.objects.filter(code=code).exists():
        return code
    from ZeoLedger import services as LS
    grp = {'liability': 'current_liability', 'expense': 'expense', 'revenue': 'revenue'}.get(kind, kind)
    near = GLAccount.objects.filter(code__startswith=code[:2], is_heading=False).order_by('code').first()
    if near is not None:
        LS._make_role_account(code, name, near.group)
    else:
        GLAccount.objects.create(code=code, name=name, group=grp if grp in dict(GLAccount._meta.get_field('group').choices) else 'expense')
    return code


def ensure_accounts():
    """POS set-up in Accounting: card clearing, gift card and store credit liabilities, as bank-type journals the receipts go into"""
    from ZeoLedger.models import GLAccount, Journal
    st = settings()
    made = []

    def jr(code, name, acc_code, acc_name, kind='liability'):
        _acc(acc_code, acc_name, kind)
        acc = GLAccount.objects.get(code=acc_code)
        j = Journal.objects.filter(code=code).first()
        if j is None:
            j = Journal.objects.create(code=code, name=name, kind='bank', account=acc, account_kind='gateway' if code == 'POSCRD' else '')
            made.append(code)
        return j
    card = jr('POSCRD', 'POS card sales clearing', '1160', 'Card sales clearing (POS)', 'current_asset')
    gift = jr('POSGC', 'POS gift cards', st.giftcard_account, 'Gift cards (liability)')
    credit = jr('POSSC', 'POS store credit', st.storecredit_account, 'Store credit (liability)')
    points = jr('POSLP', 'POS loyalty points redeemed', '6160', 'Loyalty points redeemed (marketing)', 'expense')
    cash = Journal.objects.filter(kind='cash', is_active=True).order_by('id').first()
    for m in PayMethod.objects.filter(journal__isnull=True):
        m.journal = {'cash': cash, 'foreign': cash, 'card': card, 'giftcard': gift, 'storecredit': credit, 'bnpl': card, 'link': card, 'points': points}.get(m.kind)
        if m.journal:
            m.save(update_fields=['journal'])
    return made


# ------------------------------------------------------------------ the offline catalogue and the sync (light offline, phase 1; register and hub, phase 2)
# v1.106.6 items that are not sold at a till: Property rent / fees / utility charges, subscriptions and asset models (the till listed them)
NOT_AT_TILL = ('charge', 'fee', 'asset_model')


def catalogue(store, since=None, register=None):
    """everything a register needs to sell offline: items with their barcodes, store prices, VAT, categories, customers, PINs (hashed),
    payment methods, reasons, receipt texts"""
    from ZeoMasters.models import Partner, Product, ProductCategory
    st = settings()
    items = []
    qs = Product.objects.filter(is_active=True, is_sold=True).exclude(kind__in=NOT_AT_TILL).select_related('tax', 'category', 'uom')
    units = {}
    try:
        from ZeoInventory.models import ItemUnit
        for u in ItemUnit.objects.filter(is_active=True).exclude(barcode='').select_related('uom'):
            units.setdefault(u.product_id, []).append({'barcode': u.barcode, 'uom': u.uom_id, 'uom_code': u.uom.code, 'factor': float(u.factor)})
    except Exception:   # noqa: BLE001
        pass
    track = {}
    try:
        from ZeoInventory.models import ItemSetting
        track = dict(ItemSetting.objects.exclude(tracking='none').values_list('product_id', 'tracking'))
    except Exception:   # noqa: BLE001
        pass
    pics = item_pictures()
    from .more import pos_cats_of_items
    pcats = pos_cats_of_items()
    for p in qs:   # v1.107.10 the VAT and the price as the register sells them (its own default VAT and price mode) – the till showed
        t, rate = tax_for(p, register)   # a price / VAT the posting did not use
        items.append({'id': p.pk, 'number': p.number, 'code': p.code, 'name': p.name, 'name_ar': p.arabic_name, 'barcode': p.barcode,
                      'price': float(store_price(p, store, register=register)), 'list': float(p.sale_price), 'min_price': float(p.min_price) if p.min_price else None,
                      'vat': float(rate), 'tax': t.code if t else '', 'category': p.category_id, 'uom': p.uom.code if p.uom_id else '',
                      'stock': p.track_stock, 'tracking': track.get(p.pk, 'none'), 'units': units.get(p.pk, []), 'kind': p.kind, 'img': pics.get(p.pk, ''),
                      'pos_cats': pcats.get(p.pk, [])})
    cats = [{'id': c.pk, 'name': c.name, 'parent': c.parent_id} for c in ProductCategory.objects.filter(is_active=True)]
    custs = [{'id': c.pk, 'name': c.name, 'name_ar': c.arabic_name, 'phone': c.mobile or c.phone, 'trn': c.tax_id}
             for c in Partner.objects.filter(status='active').filter(Q(roles_text__icontains='customer') | Q(mobile__gt='')).order_by('-id')[:5000]]
    cashiers = [{'id': c.pk, 'name': c.name, 'role': c.role, 'pin': c.pin_hash, 'badge': c.badge_hash, 'training': c.training, 'limit': float(limit_of(c)), 'layout': c.layout, 'theme': c.theme,
                 'language': c.language} for c in Cashier.objects.filter(is_active=True) if not c.stores.exists() or c.stores.filter(pk=store.pk).exists()]
    methods = [{'id': m.pk, 'code': m.code, 'name': m.name, 'name_ar': m.name_ar, 'kind': m.kind, 'currency': m.currency, 'rate': float(m.rate),
                'change': m.gives_change or m.kind == 'cash', 'tip': m.allows_tip, 'ref': m.needs_reference, 'offline': m.offline_ok, 'drawer': m.opens_drawer,
                'kiosk': m.kiosk}
               for m in PayMethod.objects.filter(is_active=True) if not m.stores.exists() or m.stores.filter(pk=store.pk).exists()]
    reasons = [{'id': r.pk, 'code': r.code, 'name': r.name, 'name_ar': r.name_ar, 'kind': r.kind} for r in Reason.objects.filter(is_active=True)]
    from .models import ModifierGroup, Promotion
    mods = [{'id': g.pk, 'name': g.name, 'name_ar': g.name_ar, 'required': g.required, 'min': g.min_choose, 'max': g.max_choose, 'options': g.options or [],
             'products': list(g.products.values_list('id', flat=True))} for g in ModifierGroup.objects.filter(is_active=True).prefetch_related('products')]
    promos = [{'code': p.code, 'name': p.name, 'kind': p.kind, 'value': float(p.value), 'products': list(p.products.values_list('id', flat=True)),
               'categories': list(p.categories.values_list('id', flat=True)), 'start': p.start.isoformat() if p.start else None,
               'end': p.end.isoformat() if p.end else None} for p in Promotion.objects.filter(is_active=True, next_order=False, kind__in=('percent', 'amount', 'price'), coupon='',
                                                                                             members_only=False, tier__isnull=True)]
    company = company_info(logo=st.receipt_logo)
    from .models import OrderType
    from . import more as M
    otypes = [{'id': o.pk, 'code': o.code, 'name': o.name, 'name_ar': o.name_ar, 'service': o.service, 'charge': o.service_charge, 'customer': o.needs_customer,
               'slots': o.slots, 'slot_minutes': o.slot_minutes, 'default': o.is_default,
               'prices': {str(k): float(v) for k, v in _type_prices(o, store, qs).items()} if o.price_book_id else {}}
              for o in OrderType.objects.filter(is_active=True).filter(Q(stores=store) | Q(stores__isnull=True)).distinct()]
    phase5 = {'pos_categories': M.pos_categories(), 'order_types': otypes, 'sold_out': M.sold_out_ids(store), 'schedules': M.schedules(store), 'prompts': M.prompts(), 'brands': M.brands(store),
              'variants': M.variant_grid(), 'menu_info': M.menu_info()}
    printers = sorted({a.strip() for a in list(Register.objects.filter(store=store, is_active=True, printer='escpos').values_list('printer_address', flat=True))
                       + list(Register.objects.filter(store=store, is_active=True, label_route='escpos').values_list('label_printer', flat=True))
                       + list(Station.objects.filter(store=store, is_active=True, printer_route='escpos').values_list('printer_address', flat=True)) if a and a.strip()})
    out = {'at': timezone.now().isoformat(), 'modifiers': mods, 'promotions': promos, 'printers': printers, 'store': {'id': store.pk, 'code': store.code, 'name': store.name, 'name_ar': store.name_ar, 'address': store.address,
                                                          'address_ar': store.address_ar, 'phone': store.phone, 'trn': store.trn or company['trn'], 'emirate': store.emirate,
                                                          'mode': store.mode, 'hub_url': store.hub_url},
            'company': company, 'items': items, 'categories': cats, 'customers': custs, **phase5, 'cashiers': cashiers, 'methods': methods, 'reasons': reasons,
            'settings': {'currency': st.currency, 'inclusive': st.prices_include_vat, 'receipt_language': st.receipt_language, 'footer': st.receipt_footer,
                         'footer_ar': st.receipt_footer_ar, 'full_above': float(st.full_invoice_above), 'cashier_discount': float(st.cashier_discount),
                         'supervisor_discount': float(st.supervisor_discount), 'return_days': st.return_days, 'receipt_barcode': st.receipt_barcode, 'sync_minutes': st.sync_minutes,
                         'offline_hours': st.offline_hours, 'offline_stop_hours': st.offline_stop_hours, 'offline_refund_limit': float(st.offline_refund_limit),
                         'blind': st.blind_close, 'service_charge': float(st.service_charge_pct), 'notes': UAE_NOTES, 'coins': UAE_COINS,
                         # v1.98.0
                         'quick_cash': st.quick_cash or [50, 100, 200, 500], 'tip_percents': st.tip_percents or [10, 15, 20], 'idle_minutes': st.idle_minutes,
                         'order_tags': st.order_tags or [], 'tag_required': st.tag_required, 'discount_needs_customer': st.discount_needs_customer,
                         'void_needs_customer': st.void_needs_customer, 'dinein_needs_table': st.dinein_needs_table, 'kitchen_after_payment': st.kitchen_after_payment,
                         'salesperson_required': st.salesperson_required, 'drawer_limit': float(st.drawer_limit), 'short_numbers': st.short_numbers,
                         'day_starts_at': st.day_starts_at.strftime('%H:%M') if st.day_starts_at else '', 'eod_count_required': st.eod_count_required,
                         'eod_print': st.eod_print, 'kot_language': st.kot_language}}
    from .phase6 import extend_catalogue
    return extend_catalogue(out, store, st)   # v1.99.0


def register_prices(register):
    """v1.98.0 the register's own price list: item → price (the till uses them instead of the store's)"""
    if not register.price_book_id:
        return {}
    from ZeoMasters.models import Product
    out = {}
    md = set(StoreItem.objects.filter(store=register.store, markdown_price__isnull=False).values_list('product_id', flat=True))
    for p in Product.objects.filter(is_active=True, is_sold=True).exclude(kind__in=NOT_AT_TILL):
        if p.pk in md:
            continue   # a markdown beats every price list
        x = _book_price(register.price_book, p, 1)
        if x is not None:
            out[str(p.pk)] = float(x)
    return out


def _type_prices(o, store, qs):
    out = {}
    for p in qs:
        x = _book_price(o.price_book, p, 1)
        if x is not None:
            out[p.pk] = x
    return out


def _thumb(data_uri_or_path, width, gray=False):
    """a small picture as a data URI (JPEG / PNG), for the offline catalogue and the receipt logo"""
    import base64
    import io
    from PIL import Image
    if data_uri_or_path.startswith('data:'):
        raw = base64.b64decode(data_uri_or_path.split(',', 1)[1])
        im = Image.open(io.BytesIO(raw))
    else:
        im = Image.open(data_uri_or_path)
    im.thumbnail((width, width * 4))
    buf = io.BytesIO()
    if gray:
        bg = Image.new('RGBA', im.size, (255, 255, 255, 255))
        bg.paste(im.convert('RGBA'), mask=im.convert('RGBA'))
        bg.convert('L').save(buf, 'PNG', optimize=True)
        return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
    im.convert('RGB').save(buf, 'JPEG', quality=70, optimize=True)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()


def item_pictures(width=120):
    """v1.98.0 the items' pictures (the first image attached to the item in Items), kept small – cached until the file changes"""
    from django.core.cache import cache
    out = {}
    try:
        from ZeoMasters.models import MasterFile
        files = MasterFile.objects.filter(model__in=('product', 'item'), name__iregex=r'\.(png|jpe?g|webp)$').order_by('object_id', 'pk')
    except Exception:   # noqa: BLE001
        return out
    for f in files:
        if f.object_id in out:
            continue
        key = f'zeo-pos-pic-{f.pk}-{f.size}-{width}'
        x = cache.get(key)
        if x is None:
            try:
                x = _thumb(f.file.path, width)
            except Exception:   # noqa: BLE001
                x = ''
            cache.set(key, x, 30 * 86400)
        if x:
            out[f.object_id] = x
    return out


def company_info(branch=None, logo=False):
    """the company on the receipt: the same details as every ZEO print (Print templates › branding, company profile), TRN from Accounting"""
    out = {'name': '', 'name_ar': '', 'trn': '', 'address': '', 'logo': ''}
    try:
        from PrintTemplates.contexts import company_ctx
        c = company_ctx(branch)
        out.update({'name': c.get('name') or '', 'name_ar': c.get('name_ar') or '', 'trn': c.get('trn') or '', 'address': c.get('address') or ''})
        if logo and c.get('logo'):
            try:   # v1.98.0 the logo on the receipt, black and white, at the paper's width
                out['logo'] = _thumb(c['logo'], 300, gray=True)
            except Exception:   # noqa: BLE001
                log.exception('POS: logo')
    except Exception:   # noqa: BLE001
        log.exception('POS: company details')
    if not out['trn']:
        try:
            from ZeoLedger.models import LedgerSettings
            out['trn'] = LedgerSettings.get().trn or ''
        except Exception:   # noqa: BLE001
            pass
    if not out['name']:
        try:
            from django.db import connection
            from django_tenants.utils import get_tenant_model
            t = get_tenant_model().objects.filter(schema_name=connection.schema_name).first()
            out['name'] = getattr(t, 'name', '') or ''
        except Exception:   # noqa: BLE001
            pass
    return out


def upload(register, sales, user=None, via_hub=False, moves=None, closes=None):
    """the queue of a register (or of the store hub for its registers): oldest first, each sale saved once by its unique id"""
    b = SyncBatch.objects.create(register=register, store=register.store if register else None, via_hub=via_hub, received=len(sales or []))
    results = []
    for x in sorted(sales or [], key=lambda s: s.get('at') or ''):
        try:
            reg = register
            if via_hub and x.get('register'):
                reg = Register.objects.filter(pk=x['register'], store=register.store).first() or register
            cash = Cashier.objects.filter(pk=x.get('cashier')).first()
            must(cash is not None, 'The sale has no cashier.')
            with transaction.atomic():
                s = save_sale(dict(x), reg, cash, user, offline=True)
            dup = getattr(s, '_duplicate', False)
            b.duplicates += 1 if dup else 0
            b.saved += 0 if dup else 1
            results.append({'uuid': x.get('uuid'), 'ok': True, 'number': s.number, 'duplicate': dup})
        except POSError as e:
            b.failed += 1
            b.errors.append({'uuid': x.get('uuid'), 'number': x.get('number'), 'error': e.message})
            results.append({'uuid': x.get('uuid'), 'ok': False, 'error': e.message})
            _park_failed(x, register, e.message, user)
        except IntegrityError as e:
            b.duplicates += 1
            results.append({'uuid': x.get('uuid'), 'ok': True, 'duplicate': True, 'note': str(e)[:80]})
    for m in moves or []:
        try:
            sh = Shift.objects.filter(register=register, status='open').first()
            if sh:
                cash_move(sh, m.get('kind'), m.get('amount'), Reason.objects.filter(pk=m.get('reason')).first(), m.get('note') or '', user,
                          client_uuid=m.get('uuid') or '')
        except POSError as e:
            b.errors.append({'uuid': m.get('uuid'), 'error': e.message})
    b.save()
    if register:
        register.last_sync = timezone.now()
        register.last_seen = register.last_sync
        register.waiting = 0
        register.save(update_fields=['last_sync', 'last_seen', 'waiting'])
    return {'batch': b.pk, 'saved': b.saved, 'duplicates': b.duplicates, 'failed': b.failed, 'results': results}


def _park_failed(x, register, error, user):
    """a sale from the register that cannot be saved as sold (e.g. an item made inactive meanwhile) is kept for the manager – never lost"""
    audit('sync', f'Register {register}: sale {x.get("number") or x.get("uuid")} not saved – {error}. Kept in the batch for the manager.', user,
          register.pk if register else 0)


# ------------------------------------------------------------------ store stock: requests, counts, receiving, labels
def replenish_lines(store):
    """items below the store's reorder level (Store items; else Inventory's reorder rule of the warehouse)"""
    out = []
    for si in StoreItem.objects.filter(store=store, min_qty__gt=0).select_related('product'):
        oh = on_hand(si.product, store)
        if oh is not None and Decimal(str(oh)) < si.min_qty:
            out.append({'product': si.product_id, 'name': si.product.name, 'on_hand': float(oh), 'min': float(si.min_qty),
                        'qty': float((si.max_qty or si.min_qty * 2) - Decimal(str(oh)))})
    return out


def label_rows(store, products, qty=None, lots=None):
    """v1.98.0 shelf and product labels: name in English and Arabic, the store price with VAT, unit, barcode, shelf, lot and expiry, copies"""
    from math import ceil
    qty, lots = qty or {}, lots or {}
    shelf = {si.product_id: si.shelf for si in StoreItem.objects.filter(store=store, product__in=[p.pk for p in products])} if store else {}
    out = []
    for p in products:
        price = store_price(p, store)
        t, rate = tax_for(p)
        base = {'product': p.pk, 'name': p.name, 'name_ar': p.arabic_name, 'barcode': p.barcode or '', 'code': p.number or p.code or '', 'price': float(price),
                'vat': float(rate), 'unit': p.uom.code if p.uom_id else '', 'shelf': shelf.get(p.pk, ''), 'lot': '', 'expiry': ''}
        for lot in lots.get(p.pk) or [None]:
            row = dict(base)
            if lot:
                row.update({'lot': lot.get('lot') or '', 'expiry': lot.get('expiry') or ''})
            n = (lot or {}).get('qty') if lot else qty.get(p.pk)
            row['copies'] = max(1, min(999, int(ceil(float(n))))) if n else 1
            out.append(row)
    return out


def labels_for(store, items=None, doc=None, changed=False):
    """the labels to print: the items chosen (id or id:copies), a goods receipt (one label per unit received, with its lot and expiry) or
    the items whose price changed since their last shelf label in this store"""
    from ZeoMasters.models import Product
    qty, lots, ids = {}, {}, []
    for x in (items or '').split(','):
        a, _, n = x.strip().partition(':')
        if a.isdigit():
            ids.append(int(a))
            if n:
                qty[int(a)] = dec(n)
    if doc:
        try:
            from ZeoInventory.models import StockDoc
        except ImportError:
            raise POSError('Labels from a goods receipt need the Inventory app.')
        d = StockDoc.objects.filter(number__iexact=str(doc).strip()).first() or (StockDoc.objects.filter(pk=int(doc)).first() if str(doc).strip().isdigit() else None)
        must(d is not None, f'The goods receipt {doc} was not found.')
        for ln in d.lines.select_related('product'):
            if ln.product_id not in ids:
                ids.append(ln.product_id)
            n = ln.base_qty or ln.qty
            if ln.lot or ln.expiry:
                lots.setdefault(ln.product_id, []).append({'lot': ln.lot, 'expiry': ln.expiry.isoformat() if ln.expiry else '', 'qty': float(n)})
            else:
                qty[ln.product_id] = qty.get(ln.product_id, D0) + dec(n)
    if changed:
        printed = {si.product_id: si for si in StoreItem.objects.filter(store=store)}
        for p in Product.objects.filter(is_active=True, is_sold=True).exclude(kind__in=NOT_AT_TILL).only('pk', 'updated_at'):
            si = printed.get(p.pk)
            if si is None or si.label_printed is None:
                if si is not None and si.markdown_price is not None and p.pk not in ids:
                    ids.append(p.pk)   # a markdown never labelled
                continue
            if p.updated_at and p.updated_at > si.label_printed and p.pk not in ids:
                ids.append(p.pk)
    order = {pk: i for i, pk in enumerate(ids)}
    ps = sorted(Product.objects.filter(pk__in=ids).select_related('uom'), key=lambda p: order.get(p.pk, 0))
    return label_rows(store, ps, qty, lots)


def labels_printed(store, products):
    now = timezone.now()
    for pk in {int(x) for x in products or [] if str(x).isdigit()}:
        StoreItem.objects.update_or_create(store=store, product_id=pk, defaults={'label_printed': now})


def ean13_check(d12):
    s = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(d12))
    return str((10 - s % 10) % 10)


@transaction.atomic
def own_barcodes(product_ids, user=None):
    """v1.98.0 in-store EAN-13 barcodes (prefix 20–29, for use inside the company) for the items that have none"""
    from ZeoMasters.models import Product
    st = settings()
    pre = (st.own_barcode_prefix or '29').strip()
    must(pre.isdigit() and len(pre) in (2, 3) and pre[0] == '2', 'In-store barcodes start with 20–29 (POS settings).')
    scale = {x.strip() for r in Register.objects.all() for x in (r.scale_prefix or '').split(',') if x.strip()}
    must(not any(pre.startswith(x) or x.startswith(pre) for x in scale), f'The in-store prefix {pre} is also a scale prefix – choose another in POS settings.')
    width = 12 - len(pre)
    used = set(Product.objects.select_for_update().filter(barcode__startswith=pre).values_list('barcode', flat=True))
    nxt = max([int(b[len(pre):12]) for b in used if len(b) == 13 and b.isdigit()] or [0]) + 1
    out = {}
    for p in Product.objects.filter(pk__in=[int(x) for x in product_ids or [] if str(x).isdigit()]).order_by('pk'):
        if p.barcode:
            continue
        while True:
            d12 = pre + str(nxt).zfill(width)
            nxt += 1
            code = d12 + ean13_check(d12)
            if code not in used and not Product.objects.filter(barcode=code).exists():
                break
        must(len(d12) == 12, 'No in-store barcodes left with this prefix.')
        p.barcode = code
        p.save(update_fields=['barcode'])
        used.add(code)
        out[p.pk] = code
    if out:
        audit('barcodes', f'In-store barcodes made for {len(out)} items.', user, 0)
    return out


# ------------------------------------------------------------------ commission (Payroll)
def commission_lines(month):
    start = month.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    out = {}
    for ln in SaleLine.objects.filter(sale__status='done', sale__business_date__gte=start, sale__business_date__lt=end).select_related('sale', 'salesperson',
                                                                                                                                       'sale__salesperson', 'sale__cashier'):
        sp = ln.salesperson or ln.sale.salesperson or ln.sale.cashier
        if sp is None or not sp.commission_pct or not sp.employee_id:
            continue
        x = out.setdefault(sp.pk, {'cashier': sp.pk, 'employee': sp.employee_id, 'name': sp.name, 'sales': D0, 'pct': sp.commission_pct, 'amount': D0})
        x['sales'] += ln.net
    for x in out.values():
        x['amount'] = r2(x['sales'] * x['pct'] / 100)
        x.update({k: float(v) for k, v in x.items() if isinstance(v, Decimal)})
    return list(out.values())


def send_commission(run, user=None):
    must(run.status == 'approved', 'Approve the commission first.')
    try:
        from PayrollExtras import services as PX
    except ImportError:
        raise POSError('Payroll is not installed – the commission cannot be sent.')
    code = (settings().commission_component or 'ZCOMM').strip().upper()
    try:
        PX.send_amounts(run.month, {(int(x['employee']), code): Decimal(str(x['amount'])) for x in run.lines if x.get('amount')}, user)
    except PX.Refused as e:
        raise POSError(e.message)
    run.status, run.sent_at = 'sent', timezone.now()
    run.save()
    return run


# ------------------------------------------------------------------ reports
def sales_report(start, end, store=None, group='day'):
    # v1.106.16 (QA 10/16): grouped in the database. Before, every sale line was read as an object with its sale, cashier, store and
    # category and added up here – two years of a three-store retailer (257,000 lines) took 41–52 s per report; the same rows now.
    from django.db.models import CharField, Count, F, Sum, Value
    from django.db.models.functions import Coalesce, Concat, ExtractHour
    qs = SaleLine.objects.filter(sale__status='done', sale__business_date__gte=start, sale__business_date__lte=end)
    if store:
        qs = qs.filter(sale__store=store)
    key = {'day': F('sale__business_date'),
           'hour': ExtractHour('sale__at', tzinfo=timezone.get_current_timezone()),
           'store': Concat('sale__store__code', Value(' '), 'sale__store__name', output_field=CharField()),   # str(Store)
           'cashier': Coalesce('sale__cashier__name', Value('–'), output_field=CharField()),                 # str(cashier or '–')
           'item': F('name'),
           'category': Coalesce('product__category__name', Value('–'), output_field=CharField())}[group]
    agg = (qs.order_by().values(k=key)
           .annotate(bills=Count('sale_id', distinct=True), q=Sum('qty'), n=Sum('net'), v=Sum('vat'), t=Sum('total'), c=Sum('cost'), d=Sum('discount')))
    rows = []
    for a in agg:
        k = a['k']
        k = k.isoformat() if group == 'day' else (f'{int(k):02d}:00' if group == 'hour' else k)
        rows.append({'key': k, 'bills': a['bills'], 'qty': a['q'] or D0, 'net': a['n'] or D0, 'vat': a['v'] or D0, 'total': a['t'] or D0,
                     'cost': a['c'] or D0, 'discount': a['d'] or D0})
    out = []
    for r in sorted(rows, key=lambda r: r['key']):
        n = r['bills']
        out.append({'key': r['key'], 'bills': n, 'qty': float(r['qty']), 'net': float(r2(r['net'])), 'vat': float(r2(r['vat'])), 'total': float(r2(r['total'])),
                    'discount': float(r2(r['discount'])), 'margin': float(r2(r['net'] - r['cost'])),
                    'margin_pct': round(float((r['net'] - r['cost']) / r['net'] * 100), 1) if r['net'] else None,
                    'average_bill': float(r2(r['total'] / n)) if n else 0})
    return out


def payment_mix(start, end, store=None):
    qs = SalePayment.objects.filter(sale__status='done', sale__business_date__gte=start, sale__business_date__lte=end)
    if store:
        qs = qs.filter(sale__store=store)
    out = {}
    for p in qs.select_related('method'):
        x = out.setdefault(p.method.name, D0)
        out[p.method.name] = x + p.amount
    return [{'method': k, 'amount': float(r2(v))} for k, v in sorted(out.items(), key=lambda kv: -kv[1])]


def stale_registers(hours=None):
    """registers that have not synced for the offline warning time (head office)"""
    h = hours or settings().offline_hours
    lim = timezone.now() - timedelta(hours=h)
    return Register.objects.filter(is_active=True, blocked=False).filter(Q(last_sync__lt=lim) | Q(last_sync__isnull=True, last_seen__lt=lim))


def daily():
    """the daily job: alerts for registers that have not synced, gift cards that expired"""
    n = 0
    for r in stale_registers():
        audit('stale', f'Register {r} has not synced since {timezone.localtime(r.last_sync or r.last_seen):%d/%m %H:%M} ({r.waiting} sales waiting).', None, r.pk)
        n += 1
    GiftCard.objects.filter(status='active', expires__lt=today()).update(status='expired')
    return n


# ------------------------------------------------------------------ v1.98.0 badges, the store's links, end of day
def _badge_hash(code):
    import hashlib
    return hashlib.sha256(f'zeo-badge:{(code or "").strip()}'.encode()).hexdigest()


def set_badge(cashier, code):
    code = (code or '').strip()
    must(len(code) >= 6, 'A badge code has at least 6 characters.', 'badge')
    h = _badge_hash(code)
    must(not Cashier.objects.filter(badge_hash=h).exclude(pk=cashier.pk).exists(), 'This badge belongs to another cashier.', 'badge')
    cashier.badge_hash = h
    cashier.save(update_fields=['badge_hash'])


def cashier_by_badge(code):
    must((code or '').strip(), 'Scan the badge.', 'badge')
    c = Cashier.objects.filter(badge_hash=_badge_hash(code), is_active=True).first()
    must(c is not None, 'This badge is not known – sign in with the PIN.', 'badge')
    return c


def store_token(store):
    """the key of the store's public links (online ordering page, pickup screen)"""
    import secrets
    if not store.order_token:
        store.order_token = secrets.token_urlsafe(18)
        store.save(update_fields=['order_token'])
    return store.order_token


def product_mix(store, day):
    rows = (SaleLine.objects.filter(sale__store=store, sale__business_date=day, sale__status='done').values('product__number', 'name')
            .annotate(qty=Sum('qty'), net=Sum('net'), total=Sum('total')).order_by('-total'))
    return [{'code': r['product__number'] or '', 'item': r['name'], 'qty': float(r['qty'] or 0), 'net': float(r['net'] or 0), 'total': float(r['total'] or 0)}
            for r in rows]


def end_of_day(store, user=None, send=False, day=None):
    """the end of the business day: every shift closed, the stock count when the settings ask for one; the product mix and the day's totals,
    sent by email to the people in the settings"""
    st = settings()
    day = day or business_day(timezone.now(), st)
    checks = []
    open_ = list(Shift.objects.filter(store=store, status='open').values_list('number', flat=True))
    checks.append({'ok': not open_, 'text': 'Every shift is closed' if not open_ else f'Shifts still open: {", ".join(open_)}'})
    if st.eod_count_required:
        counted = False
        try:
            from ZeoInventory.models import StockDoc
            counted = bool(store.warehouse_id) and StockDoc.objects.filter(kind='count', warehouse_id=store.warehouse_id, date=day, status='posted').exists()
        except Exception:   # noqa: BLE001
            counted = False
        checks.append({'ok': counted, 'text': 'The stock count of the day is posted' if counted else 'The stock count of the day is not posted yet (POS settings)'})
    sales = Sale.objects.filter(store=store, business_date=day, status='done')
    agg = lambda q, f: q.aggregate(v=Sum(f))['v'] or D0   # noqa: E731
    totals = {'day': day.isoformat(), 'sales': float(agg(sales.filter(kind='sale'), 'total')), 'returns': float(agg(sales.filter(kind='return'), 'total')),
              'vat': float(agg(sales, 'vat')), 'receipts': sales.filter(kind='sale').count()}
    mix = product_mix(store, day)
    sent = ''
    if send:
        must(all(c['ok'] for c in checks), 'End of day: ' + '; '.join(c['text'] for c in checks if not c['ok']) + '.')
        to = [x.strip() for x in (st.eod_email or '').replace(';', ',').split(',') if '@' in x]
        if to:
            from django.core.mail import send_mail
            body = (f'End of day {day:%d-%m-%Y} – {store}\n\nSales {totals["sales"]:,.2f}  Returns {totals["returns"]:,.2f}  VAT {totals["vat"]:,.2f}  '
                    f'Receipts {totals["receipts"]}\n\nProduct mix\n' + '\n'.join(f'{m["qty"]:>8.2f}  {m["item"][:40]:<40} {m["total"]:>10,.2f}' for m in mix[:200]))
            try:
                send_mail(f'POS end of day {day:%d-%m-%Y} – {store}', body, None, to, fail_silently=False)
                sent = ', '.join(to)
            except Exception as e:   # noqa: BLE001
                log.exception('POS: end of day email')
                sent = f'not sent: {e}'
        audit('eod', f'End of day {day} of {store}' + (f' – emailed to {sent}' if sent else '') + '.', user, 0)
    return {'checks': checks, 'totals': totals, 'mix': mix, 'sent': sent, 'print': st.eod_print}
