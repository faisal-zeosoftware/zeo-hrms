"""ZEO Sales (v1.77.0) – pricing, credit control, confirmation, deliveries through Inventory, invoices through Accounting, returns,
commissions."""
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from collections import defaultdict   # v1.105.3

from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from .models import Commission, Delivery, DiscountRule, Invoice, Order, OrderLine, Return, SalesSettings

log = logging.getLogger(__name__)
D0 = Decimal('0')


class SalesError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(cond, message, field=None):
    if not cond:
        raise SalesError(message, field)


def r2(x):
    """money rounded to the company currency's decimals (v1.106.13: 3 for KWD, OMR, BHD – it was always 2)"""
    from zeo.money import rmoney
    return rmoney(x)


def settings():
    return one_warehouse(SalesSettings.get())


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


def call(label, name, **kw):
    from zeo.appkit.engine import REGISTRY, AppError
    a = REGISTRY.get(label)
    if a is None or name not in a.hooks:
        return None
    try:
        return a.hooks[name](**kw)
    except AppError as e:
        raise SalesError(e.message, e.field)
    except Exception as e:   # the other app's own error (InvError, LedgerError …) – its message on the screen
        if hasattr(e, 'message'):
            raise SalesError(e.message, getattr(e, 'field', None))
        raise


def ledger_on():
    from zeo.appkit.engine import REGISTRY
    try:
        from ZeoApps.services import is_active
        return 'ZeoLedger' in REGISTRY and is_active('accounting')
    except Exception:   # noqa: BLE001
        return False


# ------------------------------------------------------------------ v1.89.0 (#196) Sold to / Bill to / Ship to
def third_party():
    try:
        return _feature('third_party')
    except Exception:   # noqa: BLE001
        return False


def _ship_text(o):
    return (o.ship_to_address or '') if hasattr(o, 'ship_to_address') else ''


def fill_addresses(o):
    """the Bill to (another company only with the feature on) and Ship to of a quotation / order, and their copies as issued;
    the ship-to emirate is the place of supply when none was chosen"""
    from ZeoMasters import addresses as AD
    p = o.partner
    if p is None:
        return o
    if not third_party() or not o.bill_to_id:
        o.bill_to = p if not third_party() else AD.bill_to_default(p)
    bt = o.bill_to
    fam = {bt.pk, bt.parent_id}
    if o.bill_to_addr_id and o.bill_to_addr.partner_id not in fam:
        must(False, f'That invoice address is not one of {bt}.', 'bill_to_addr')
    if not o.bill_to_addr_id:
        o.bill_to_addr = AD.default_address(bt, 'invoice')
    sn = AD.snapshot(bt, o.bill_to_addr)
    o.bill_to_name, o.bill_to_address, o.bill_to_trn = sn['name'][:200], sn['address'], sn['trn'][:40]
    once = (o.ship_to_once or '').strip()
    if once and o.save_ship_to:   # a one-off address the user ticked "save"
        o.ship_to_addr = AD.save_one_off(p, once)
        o.ship_to_once, o.save_ship_to = '', False
        once = ''
    if o.ship_to_addr_id and o.ship_to_addr.partner_id not in {p.pk, p.parent_id}:
        must(False, f'That ship-to address is not one of {p}.', 'ship_to_addr')
    if once:
        o.ship_to_address = once
    else:
        if not o.ship_to_addr_id:
            o.ship_to_addr = AD.default_address(p, 'delivery')
        ss = AD.snapshot(p, o.ship_to_addr)
        o.ship_to_address = (ss['name'] + '\n' + ss['address']).strip() if ss['name'] != o.bill_to_name or o.ship_to_addr_id else ss['address']
        o.ship_to_city, o.ship_to_emirate = (ss['city'] or '')[:80], ss['emirate'] or ''
    if o.ship_to_emirate and not o.emirate:   # the place of supply of goods = where they are delivered
        o.emirate = o.ship_to_emirate
    return o


def doc_party(o):
    """(partner billed, the addresses as issued) of an invoice / credit note of the order"""
    st = settings()
    owes = o.bill_to_id if (third_party() and o.bill_to_id and st.bill_to_owes == 'bill_to') else o.partner_id
    ad = {'bill_to_name': o.bill_to_name, 'bill_to_address': o.bill_to_address, 'bill_to_trn': o.bill_to_trn, 'ship_to_address': o.ship_to_address,
          'sold_to_name': str(o.partner) if (o.bill_to_id and o.bill_to_id != o.partner_id) else ''}
    if not o.bill_to_name:   # an order made before 1.89.0
        fill_addresses(o)
        o.save()
        return doc_party(o)
    return owes, ad


# ------------------------------------------------------------------ v1.89.0 (#192) where the invoices are made
def made_in():
    m = getattr(settings(), 'invoices_in', 'ledger') or 'ledger'
    # v1.106.13 (H12) Sales used alone (no Accounting app): the default "ZEO Accounting" stopped every invoice with "Switch on the
    # Accounting app". ZEO Sales makes the tax invoice itself (as the "ZEO Sales & Purchase" choice) until Accounting is switched on.
    if m == 'ledger' and not ledger_on():
        return 'export'
    return m


def must_invoicing():
    m = made_in()
    if m == 'ledger':
        must(ledger_on(), 'Switch on the Accounting app to invoice from Sales (or choose where invoices are made in the Sales set-up).')
    elif m == 'connected':
        from ZeoAccounting.trade_billing import connected_ok
        must(connected_ok(), 'Invoices are made in the connected accounting – connect Odoo or Zoho Books in Accounting integration › Settings.')


def _proj_dims(lines, project_id):
    if project_id:
        try:
            from ZeoProjects.erp_links import with_dims
            with_dims(lines, project_id)
        except ImportError:
            pass
    return lines


def make_doc(**kw):
    """the invoice / credit note of Sales: in ZEO Accounting (as before), or a ZEO tax invoice whose journal goes to the connected accounting
    (Odoo / Zoho Books gives the number) or to the Excel / CSV export → {id, number, total, status, made_in}"""
    m = made_in()
    if m == 'ledger':
        return {**call('ZeoLedger', 'make_doc', **kw), 'made_in': 'ledger'}
    from datetime import timedelta
    from ZeoMasters.models import PaymentTerm
    from ZeoMasters.terms import schedule, term_for
    from .models import TaxInvoice, TaxInvoiceLine
    kind = 'credit' if kw.get('kind') == 'credit' else 'invoice'
    on = kw.get('date') or timezone.localdate()
    from ZeoMasters.models import Partner
    p = Partner.objects.get(pk=kw['partner_id'])
    term = PaymentTerm.objects.filter(pk=kw.get('payment_term_id')).first() if kw.get('payment_term_id') else term_for(p, True)
    orig = TaxInvoice.objects.filter(pk=kw.get('original_id')).first() if kw.get('original_id') else None
    ti = TaxInvoice.objects.create(kind=kind, made_in=m, partner=p, date=on, currency=kw.get('currency') or settings().currency, emirate=kw.get('emirate') or '',
                                   reference=(kw.get('reference') or '')[:60], branch_id=kw.get('branch_id'), payment_term=term, original=orig,
                                   order=Order.objects.filter(number=str(kw.get('source_ref') or '').split(',')[0].strip()).first() if kw.get('source_ref') else None,
                                   created_by=kw.get('user') if getattr(kw.get('user'), 'pk', None) else None)
    ad = kw.get('addresses') or ({k: getattr(orig, k) for k in ('sold_to_name', 'bill_to_name', 'bill_to_address', 'bill_to_trn', 'ship_to_address')} if orig else {})
    for k, v in ad.items():
        if hasattr(ti, k) and v is not None:
            setattr(ti, k, v)
    net = vat = D0
    for x in kw.get('lines') or []:
        q, pr, dc = Decimal(str(x.get('qty') or 0)), Decimal(str(x.get('price') or 0)), Decimal(str(x.get('discount') or 0))
        rate = vat_rate(x.get('tax_code'))
        n_ = r2(q * pr * (1 - dc / 100))
        v_ = r2(n_ * rate / 100)
        TaxInvoiceLine.objects.create(invoice=ti, product_id=x.get('product_id'), description=(x.get('description') or '')[:255], qty=q, price=pr, discount=dc,
                                      tax_code=x.get('tax_code') or '', vat_rate=rate, net=n_, vat=v_, account_code=x.get('account_code') or '')
        net += n_
        vat += v_
    ti.net, ti.vat, ti.total = r2(net), r2(vat), r2(net + vat)
    rows = schedule(term, on, ti.total, delivery=kw.get('delivery_date'), order_date=None) if kind == 'invoice' else []
    ti.due_date = rows[0]['due'] if rows else on + timedelta(days=0)
    if m == 'export':   # ZEO's own tax invoice numbering – the only series of the company
        from ZeoMasters.docnumbers import free   # v1.106.5 a number no other app (Accounting, Projects billing) issued already
        ti.number = free(lambda: app().next_number('tax_credit' if kind == 'credit' else 'tax_invoice', 'CN' if kind == 'credit' else 'INV', on=ti.date))
    else:   # the connected accounting gives the number when the invoice reaches it
        ti.number, ti.sync_status = f'ZEO-{ti.pk}', 'sending'
    ti.save()
    from ZeoAccounting.trade_billing import make_journal
    make_journal('sal_invoice', ti.pk, connected=(m == 'connected'), user=kw.get('user'))
    return {'id': ti.pk, 'number': ti.number, 'total': ti.total, 'status': 'issued', 'made_in': m}


def inventory_on():
    from zeo.appkit.engine import REGISTRY
    try:
        from ZeoApps.services import is_active
        return 'ZeoInventory' in REGISTRY and is_active('inventory')
    except Exception:   # noqa: BLE001
        return False


# ------------------------------------------------------------------ prices
def list_price(order, product, qty):
    """the price book of the order (or of the customer, or the default one), else the item's list price (kept for the other apps)"""
    pb = order.price_book or getattr(order.partner, 'price_book', None)
    if pb is None:
        from ZeoMasters.models import PriceBook
        pb = PriceBook.objects.filter(is_default=True, is_active=True).first()
    if pb is not None and pb.is_active and (not pb.valid_from or pb.valid_from <= order.date) and (not pb.valid_to or pb.valid_to >= order.date):
        try:
            p = pb.price_of(product, qty)
            if p is not None:
                return Decimal(str(p))
        except Exception:   # noqa: BLE001
            pass
    return Decimal(product.sale_price or 0)


def best_rule(order, product, qty):
    """the rule with the lowest priority number that applies (item, category, every item; customer; quantity; dates)"""
    try:   # v1.101.2 price rules apply only while Settings › Features › Price rules is on (the pack's example rule stays unused)
        from zeo.appkit import features as _FT

        from .app import app as _app
        if not _FT.on(_app, 'price_rules'):
            return None
    except ImportError:
        pass
    on = order.date
    qs = DiscountRule.objects.filter(is_active=True, min_qty__lte=qty).filter(Q(date_from__isnull=True) | Q(date_from__lte=on)).filter(
        Q(date_to__isnull=True) | Q(date_to__gte=on)).filter(Q(partner__isnull=True) | Q(partner=order.partner))
    qs = qs.filter(Q(product=product) | Q(product__isnull=True, category=product.category_id) | Q(product__isnull=True, category__isnull=True))
    return qs.order_by('priority', '-min_qty').first()


def price_line(ln):
    """fills the price, discount and VAT of a line (the user's own price or discount is kept). v1.83.3.1 the price priority: a price agreement
    → a promotion (price rule) → the customer's price book → the general price book → the item's list price; where it came from is on the line"""
    o = ln.order
    p = ln.product
    if p is None and not ln.customer_code and (getattr(ln, 'row_type', 'item') or 'item') == 'item' and ln.description:
        # v1.106.13 (H8) a line typed without an item (labour, testing, a fee) is never delivered from stock: it is invoiced as
        # ordered – the job's order (from a Job Costing estimate) said "Nothing to invoice – deliver first" for its labour
        ln.is_service = True
    if p is None and ln.customer_code:   # v1.83.3.1 entered by the customer's own item code
        ci = customer_item(o.partner_id, code=ln.customer_code)
        if ci is not None:
            ln.product = p = ci.product
            ln.description = ln.description or ci.description or p.name
    if p is not None:
        if not ln.description:
            ln.description = p.name
        if not ln.uom_id and p.uom_id:   # v1.106.6 the item's unit, as on a purchase line
            ln.uom_id = p.uom_id
        if not ln.customer_code:
            ci = customer_item(o.partner_id, product_id=p.pk)
            if ci is not None:
                ln.customer_code = ci.code
        ln.is_service = p.kind in ('service', 'non_stock') or not p.track_stock
        if not ln.unit_cost:
            uc = call('ZeoInventory', 'unit_cost', product_id=p.pk, warehouse_id=o.warehouse_id) if inventory_on() and p.track_stock else None
            # v1.107.2 (QA suggestion): no stock cost yet (nothing received) gave cost 0 and a 100 % margin – the item's cost price,
            # else its last purchase price, is the estimate until the stock has a cost
            ln.unit_cost = Decimal(str(uc)) if uc else Decimal(p.cost_price or getattr(p, 'purchase_price', None) or 0)
            if ln.uom_id and inventory_on():   # v1.86.0 (#222) the cost of one of the row's unit
                try:
                    from ZeoInventory.services import unit_factor
                    ln.unit_cost = ln.unit_cost * unit_factor(p, ln.uom)
                except Exception:   # noqa: BLE001 – no conversion: the stock unit's cost
                    pass
        if not ln.price and ln.blanket_line_id and not getattr(ln, 'foc', ''):   # a call-off: the blanket order's price
            bl = ln.blanket_line
            ln.price, ln.discount, ln.agreement_id = bl.price, bl.discount, bl.agreement_id
            ln.price_source = f'Blanket order {bl.order.number}'
        if not ln.price and not getattr(ln, 'foc', ''):   # v1.105.4 a free-of-charge line keeps no price
            ag = agreement_price(o, p, ln.qty, ln.unit_cost)
            if ag is not None:
                ln.price, ln.agreement, ln.price_source = ag['price'], ag['agreement'], ag['why']
                if ag['discount']:
                    ln.discount = ag['discount']
            else:
                ln.price, ln.price_source = book_price(o, p, ln.qty)
                ln.agreement = None
                if not ln.discount and not ln.rule_id:
                    r = best_rule(o, p, ln.qty)
                    if r is not None:
                        ln.rule = r
                        if r.kind == 'percent':
                            ln.discount = r.value
                            ln.price_source = f'Promotion {r.name}: {num(r.value)} % on the ' + ln.price_source[0].lower() + ln.price_source[1:]
                        elif r.kind == 'price':
                            ln.price = r.value
                            ln.price_source = f'Promotion {r.name}: price {r.value:,.2f}'
        if not ln.tax_code:
            ln.tax_code = default_tax(p)
    elif not ln.tax_code and (getattr(ln, 'row_type', 'item') or 'item') == 'item':
        # v1.106.17 (K8): a line typed without an item (installation labour, a fee, a service from a scanned PO) had no VAT code – 0 VAT on
        # the invoice; standard rate as for an item without its own tax (change it on the line for zero-rated / exempt supplies)
        ln.tax_code = 'SR'
    if getattr(ln, 'foc', ''):   # v1.105.4 bonus goods / a sample: free of charge
        ln.price, ln.discount, ln.rule = Decimal(0), Decimal(0), None
        ln.price_source = 'Free of charge – ' + ('bonus goods' if ln.foc == 'bonus' else 'sample / gift')
    ln.net = r2(Decimal(ln.qty) * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))
    ln.vat = r2(ln.net * vat_rate(ln.tax_code) / 100)
    return ln


def book_price(order, product, qty):
    """v1.83.3.1 the price book price with where it came from: the order's or customer's book, the general (default) book, the list price"""
    from ZeoMasters.models import PriceBook
    cust = getattr(order.partner, 'price_book', None)
    for pb, whose in ((order.price_book, 'customer' if cust is not None and order.price_book_id == cust.pk else 'order'), (cust, 'customer'),
                      (PriceBook.objects.filter(is_default=True, is_active=True).first(), 'general')):
        if pb is None or not pb.is_active or (pb.valid_from and pb.valid_from > order.date) or (pb.valid_to and pb.valid_to < order.date):
            continue
        try:
            pr = pb.price_of(product, qty)
        except Exception:   # noqa: BLE001
            pr = None
        if pr is not None:
            label = {'order': 'price book', 'customer': "customer's price book", 'general': 'general price book'}[whose]
            return Decimal(str(pr)), f'{label[0].upper()}{label[1:]} {pb.name}'
    return Decimal(product.sale_price or 0), 'List price of the item'


def tax_of(code, use='sale'):
    """v1.106.16 (QA 13 on 1.106.15) the company's active tax code of the treatment a UAE-style code names (SR → KSA-SR 15 %, IN-GST18 …),
    as Purchase does (v1.106.9). Since 1.106.14 a line's VAT code must exist: every sales order line of a Saudi, Omani, Bahraini or Indian
    company was refused ("VAT code "SR" does not exist") – the line takes SR by default – and before that it was taxed at 5 % (the UAE rate)"""
    from ZeoLedger.models import Tax
    tr = str(code or '').upper().split('-')[0]
    if tr not in ('SR', 'ZR', 'EX', 'OS', 'RC', 'IM'):
        return None
    return Tax.objects.filter(use=use, treatment=tr, is_active=True).order_by('id').first()


def _own(code):
    """the company's own code for a UAE-style code (SR → KSA-SR), or the code itself"""
    try:
        from ZeoLedger.models import Tax
        if not code or not Tax.objects.exists() or Tax.objects.filter(code=code).exists():
            return code
        t = tax_of(code)
        return t.code if t is not None else code
    except Exception:   # noqa: BLE001
        return code


def default_tax(product):
    # v1.107.10 (QA 4/16) the item's own tax decides (Exempt → EX, Out of scope → OS, Zero-rated → ZR): an item with Sales tax "Exempt" and no
    # e-invoice category was invoiced with 5 % VAT
    try:
        from ZeoMasters.items import vat_treatment
        return _own(vat_treatment(product))
    except Exception:   # noqa: BLE001
        return _own('SR')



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
            # v1.106.16 a line's treatment code (SR, ZR, EX, OS – what an item without its own code gets) is the company's own sales code
            # of that treatment: India IN-GST18, Oman … – it called tax_of, which Sales does not have, so every such line was refused
            return sale_tax_of(code) is not None
    except Exception:   # noqa: BLE001 – without Accounting: the standard codes
        pass
    return code in KNOWN_TAX


def sale_tax_of(code):
    """v1.106.16 the company's active sales tax code of the treatment a UAE-style code names (SR → IN-GST18, SA-SR …), as Purchase's tax_of"""
    from ZeoLedger.models import Tax
    tr = str(code or '').upper().split('-')[0]
    if tr not in ('SR', 'ZR', 'EX', 'OS'):
        return None
    return Tax.objects.filter(use='sale', treatment=tr, is_active=True).order_by('id').first()


def vat_rate(code):
    if not code:
        return D0
    try:
        from ZeoLedger.models import Tax
        t = Tax.objects.filter(code=code).first() or tax_of(code)   # v1.106.16 SR in a Saudi company: KSA-SR 15 % (was 5 %)
        if t is not None:
            return Decimal(t.rate) if t.treatment in ('SR', 'BL') else D0
    except Exception:   # noqa: BLE001
        pass
    return Decimal(5) if code == 'SR' else D0


def totals(o):
    net = vat = cost = D0
    for ln in o.lines.filter(optional=False):   # v1.83.3.1 optional lines are not in the total
        net += ln.net
        vat += ln.vat
        cost += r2(Decimal(ln.qty) * Decimal(ln.unit_cost or 0))
    o.net, o.vat, o.total, o.cost = r2(net), r2(vat), r2(net + vat), r2(cost)
    o.margin = r2(o.net - o.cost)
    o.save(update_fields=['net', 'vat', 'total', 'cost', 'margin'])
    return o


# ------------------------------------------------------------------ credit control
def credit_problems(o):
    """v1.89.0 (#197) ZeoSales/credit.py: blocked / on hold, over the (temporary) limit, beyond the credit days + grace days"""
    from . import credit as CR
    c = CR.check(o)
    return c['hard'] + c['problems']


def term_days(term):
    """v1.89.0 (#198) how long a term gives: the last due date of a 100 split from a fixed date (end of month counts)"""
    if term is None:
        return 0
    from datetime import date as _d
    from ZeoMasters.terms import schedule
    base = _d(2025, 1, 1)
    rows = schedule(term, base, 100, delivery=base, order_date=base)
    return max(((r['due'] - base).days for r in rows), default=0)


def _head_office_credit(p, o, st):
    """v1.79.6 a branch (a company under another company): the head office's hold and its credit limit for the head office and all its branches together"""
    cp = getattr(p, 'commercial_partner', p)
    if cp.pk == p.pk:
        fam = [p.pk] + list(type(p).objects.filter(parent_id=p.pk).values_list('pk', flat=True))
        if len(fam) == 1:
            return []
    else:
        fam = [cp.pk] + list(type(p).objects.filter(parent_id=cp.pk).values_list('pk', flat=True))
    out = []
    if cp.pk != p.pk and getattr(cp, 'credit_hold', False):
        out.append(f'Its head office {cp} is on credit hold: {cp.credit_hold_reason or "see the partner"}.')
    if cp.credit_limit is None or cp.credit_limit <= 0:
        return out
    if ledger_on():
        open_ = sum((Decimal(str(call('ZeoLedger', 'partner_balance', partner_id=x, sale=True)['open'])) for x in fam), D0)
    else:
        open_ = sum((Decimal(x or 0) for x in type(p).objects.filter(pk__in=fam).values_list('balance_receivable', flat=True)), D0)
    others = Order.objects.filter(partner_id__in=fam, status__in=('confirmed', 'part_delivered', 'delivered', 'hold')).exclude(pk=o.pk).exclude(kind='blanket')
    exposure = open_ + sum((x.total - x.invoiced for x in others), D0) + o.total
    if exposure > cp.credit_limit:
        out.append(f'Over the credit limit of the head office {cp} and its branches: {exposure:,.2f} owed and ordered against {cp.credit_limit:,.2f}.')
    return out


def needs_approval(o):
    st = settings()
    why = []
    if st.approve_discount is not None and o.lines.filter(optional=False, discount__gt=st.approve_discount).exists():
        why.append(f'a discount above {num(st.approve_discount)} %')
    if st.approve_amount is not None and o.total > st.approve_amount:
        why.append(f'more than {st.approve_amount:,.2f}')
    if st.approve_margin is not None and o.net and o.margin / o.net * 100 < st.approve_margin:   # v1.83.3.1
        why.append(f'a margin of {o.margin / o.net * 100:.1f} % (below {num(st.approve_margin)} %)')
    for ln in o.lines.filter(optional=False).select_related('product'):
        mp = getattr(ln.product, 'min_price', None) if ln.product_id else None
        if mp and ln.qty and (ln.net / ln.qty) < mp:
            why.append(f'{ln.product} below its minimum price {mp:,.2f}')
    if getattr(st, 'approve_longer_term', True) and o.payment_term_id:   # v1.89.0 (#198) a longer term than the customer's
        from ZeoMasters.terms import term_for
        base = term_for(o.partner, True)
        if base is not None and base.pk != o.payment_term_id and term_days(o.payment_term) > term_days(base):
            why.append(f'payment term {o.payment_term} is longer than the customer\'s {base}')
    return why


# ------------------------------------------------------------------ the order
@transaction.atomic
def confirm(o, user=None, manager=False, release=False, reason=''):
    must(o.status in ('quote', 'sent', 'approval', 'hold', 'credit'), 'Only a quotation can be confirmed.')
    must(o.lines.filter(optional=False).exists(), 'Add the lines.' if not o.lines.exists() else 'Every line is optional – add the ones the customer takes.')
    for ln in o.lines.filter(optional=False):   # v1.106.6 a line without a price was confirmed and delivered, then refused at the invoice ("Add the lines.")
        if not Decimal(ln.price or 0) and not getattr(ln, 'foc', '') and not getattr(ln, 'is_shipping', False):
            raise SalesError(f'{ln.description}: enter the price, or mark the line free of charge.', 'lines')
    if o.kind == 'calloff':
        check_calloff(o)
    fill_addresses(o)   # v1.89.0 (#196) the addresses as confirmed
    totals(o)
    why = needs_approval(o)
    if why and not manager and o.status != 'approval':
        o.status = 'approval'
        o.hold_reason = ('Needs the sales manager: ' + ', '.join(why))[:255]
        o.save(update_fields=['status', 'hold_reason'])
        return o
    if why and not manager:
        raise SalesError('Waiting for the sales manager: ' + ', '.join(why) + '.')
    probs = []
    if release:   # the sales manager's release / an approved credit request: the problems stay as a note
        probs = credit_problems(o)
        if probs:   # v1.89.0 (#197) the release is the one-time credit approval: the delivery and the invoice go on
            from . import credit as CR
            from .models import CreditRequest
            if not CreditRequest.objects.filter(order=o, kind='order', status='approved').exists():
                CR.record_release(o, user)
    else:   # v1.89.0 (#197) off / warn / approval / block
        from . import credit as CR
        c = CR.check(o)
        mode = settings().credit_control
        if c['hard'] and mode in ('block', 'approval'):
            o.status, o.hold_reason = 'hold', ' '.join(c['hard'])[:255]
            o.save(update_fields=['status', 'hold_reason'])
            return o
        go, note = CR.gate(o, 'confirm', user, reason)
        if not go:
            if isinstance(note, str):   # block
                o.status, o.hold_reason = 'hold', note[:255]
            else:   # approval: the request
                o.status, o.hold_reason = 'credit', f'Waiting for credit approval ({note.number}): {note.problems}'[:255]
            o.save(update_fields=['status', 'hold_reason'])
            return o
        probs = c['hard'] + ([note] if note else [])
    if not o.number:
        pre = (o.order_type.prefix or o.order_type.code) if o.order_type_id else ''
        o.number = app().next_number(f'order-{pre}', pre, on=o) if pre else app().next_number('order', 'SO', on=o)
    dropped = [ln.description for ln in o.lines.filter(optional=True)]
    if dropped:   # v1.83.3.1 the optional lines the customer did not take
        o.lines.filter(optional=True).delete()
        app().event('order', o.pk, 'Optional lines not taken: ' + ', '.join(dropped)[:400], user)
    # v1.107.2 (50-user test): with several credit warnings taken over (limit, overdue, a note) the joined text passed the 255
    # characters of the field – the order could not be confirmed at all ("A text is longer than its field allows")
    o.status, o.hold_reason, o.confirmed_at = 'confirmed', (' '.join(str(p_) for p_ in probs) if probs else '')[:255], timezone.now()
    if manager and why:
        o.approved_by = user
    o.save()
    if settings().reserve_on_confirm and o.kind != 'blanket' and inventory_on() and _wh(o):   # v1.83.3.2
        reserve(o, user)
    if o.crm_order_id is None and o.crm_quote_id:
        try:
            from ZeoCRM.models import Quotation
            Quotation.objects.filter(pk=o.crm_quote_id).update(status='accepted')
        except Exception:   # noqa: BLE001
            pass
    crm_sync(o, user)   # v1.106.5 the CRM order is confirmed, the opportunity won
    if o.kind != 'blanket':   # v1.97.0 the services sold that need people: open shifts in Manufacturing › Resource planning
        try:
            call('ZeoMfg', 'plan_sales', sales_order_id=o.pk, user=user)
        except Exception:   # noqa: BLE001 – planning is a help: the order is confirmed anyway
            pass
    try:   # v1.106.0 a customer that is a group company: the purchase order in that company
        from ZeoGroup.ic import after_confirm
        after_confirm(o, user)
    except Exception:   # noqa: BLE001
        pass
    return o


def policy(o):
    return o.invoice_policy or settings().invoice_policy


@transaction.atomic
def deliver(o, qtys=None, on=None, user=None, serials=None):
    """an Inventory delivery for the lines (all still to deliver, or {line id: qty}); services are delivered without stock. v1.83.3.2 in two or three
    steps (set-up) the delivery is only picked here and leaves the stock when it is shipped"""
    dv = pick(o, qtys, on, user)
    if steps() == '1':
        ship(dv, on, user, serials=serials)
    return dv


def _status(o):
    ls = list(o.lines.all())
    # v1.107.4 a service line invoiced in full is done too: an order of services invoiced on what was ordered (no delivery) stayed
    # "Confirmed" for ever after its invoice – it now becomes "Invoiced"
    all_del = all(ln.delivered >= ln.qty or (ln.is_service and ln.invoiced_qty >= ln.qty) for ln in ls)
    any_del = any(ln.delivered > 0 for ln in ls)
    all_inv = all(ln.invoiced_qty >= ln.qty for ln in ls)
    if o.status in ('cancelled', 'closed', 'quote', 'sent', 'approval', 'hold', 'lost', 'merged'):
        return o
    o.status = 'invoiced' if all_inv and all_del else ('delivered' if all_del else ('part_delivered' if any_del else 'confirmed'))
    o.save(update_fields=['status'])
    crm_sync(o)   # v1.106.5
    return o


# ------------------------------------------------------------------ v1.106.5 CRM follows the Sales order
# Before, CRM never heard of the Sales order made from its order / quotation: the CRM order stayed "Confirmed" with no invoice number and a
# won deal had to be closed by hand. Now the order's progress, invoices and deliveries go back to the CRM order, and a quotation made from
# a CRM opportunity wins it when confirmed and loses it when lost.
CRM_STATUS = {'confirmed': 'confirmed', 'part_delivered': 'progress', 'delivered': 'delivered', 'invoiced': 'invoiced', 'closed': 'closed',
              'cancelled': 'cancelled'}


def crm_sync(o, user=None, lost_note=''):
    try:
        if o.crm_order_id and o.status in CRM_STATUS:
            invs = ', '.join(x for x in o.invoices.exclude(kind='credit').values_list('doc_number', flat=True) if x)
            dels = ', '.join(str(x) for x in o.deliveries.values_list('number', flat=True) if x) if hasattr(o, 'deliveries') else ''
            call('ZeoCRM', 'order_update', sales_order_id=o.crm_order_id, status=CRM_STATUS[o.status], invoice_ref=invs[-60:], delivery_ref=dels[-60:],
                 user=user)
        if o.crm_opportunity_id:
            if o.status in ('confirmed', 'part_delivered', 'delivered', 'invoiced', 'closed'):
                call('ZeoCRM', 'opportunity_result', opportunity_id=o.crm_opportunity_id, result='won', value=o.net, ref=o.number or o.quote_number, user=user)
            elif o.status == 'lost':
                call('ZeoCRM', 'opportunity_result', opportunity_id=o.crm_opportunity_id, result='lost', note=lost_note or o.lost_reason,
                     ref=o.quote_number, user=user)
            elif o.status in ('sent',):
                call('ZeoCRM', 'opportunity_result', opportunity_id=o.crm_opportunity_id, result='proposal', ref=o.quote_number, user=user)
    except Exception:   # noqa: BLE001 – CRM not installed / not active: Sales works alone
        log.exception('CRM sync of order %s', getattr(o, 'pk', None))
    return o


def invoiceable(ln, pol):
    """what this line can be invoiced now: ordered (invoice first, and services) or delivered (deliver first), less invoiced (and returned)"""
    if pol == 'ordered' or ln.is_service:
        q = Decimal(ln.qty) - ln.invoiced_qty - (D0 if pol == 'ordered' else ln.returned)
    else:
        q = ln.delivered - ln.invoiced_qty - ln.returned
    if consigned(ln.order) and not ln.is_service:   # v1.83.3.2 consignment: what the customer used
        q = ln.used - ln.invoiced_qty
    return max(D0, q)


def invoice_picks(o, qtys=None):
    """[(line, qty)] to invoice: everything that can be (no qtys) or the chosen {line id: qty} – more than can be invoiced is refused"""
    pol = policy(o)
    out = []
    for ln in o.lines.select_related('product'):
        left = invoiceable(ln, pol)
        if qtys:
            q = Decimal(str(qtys.get(str(ln.pk)) or 0))
            if q <= 0:
                continue
            if q > left:
                why = (f'{ln.description}: only {qn(left)} can be invoiced now – {qn(ln.delivered)} delivered, {qn(ln.invoiced_qty)} invoiced'
                       + (f', {qn(ln.returned)} returned' if ln.returned else '') + ' (the order is invoiced on what was delivered).') if pol == 'delivered' and not ln.is_service else \
                    f'{ln.description}: only {qn(left)} can be invoiced – {qn(ln.qty)} ordered, {qn(ln.invoiced_qty)} invoiced.'
                raise SalesError(why)
        else:
            q = left
            if q <= 0:
                continue
        out.append((ln, q))
    return out


def _line_amounts(ln, q):
    net = r2(Decimal(q) * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))
    return net, r2(net * vat_rate(ln.tax_code) / 100)


@transaction.atomic
def _post_invoice(groups, on, user, deliveries=(), summary=None, kind='invoice', summary_net=None):
    """ONE Accounting invoice for [(order, [(line, qty)])] – several orders of one customer show the order number on each line; each
    order keeps its own share (Invoice row, invoiced quantities, status, commission). v1.103.0 summary: one line with this description
    (one per VAT code) instead of the order's lines; kind: 'progress' for a part (a % or an amount) of the quotation"""
    o0 = groups[0][0]
    multi = len(groups) > 1
    lines, shares, held = [], [], []
    for o, picked in groups:
        sh = goods = D0
        ship_acc = settings().shipping_account
        by_code = {}
        for ln, q in picked:
            if summary is not None:
                n_, v_ = _line_amounts(ln, q)
                by_code[ln.tax_code or ''] = by_code.get(ln.tax_code or '', D0) + n_
                sh += n_ + v_
                goods += n_
                continue
            lines.append({'product_id': ln.product_id, 'uom_id': ln.uom_id, 'description': f'{o.number} – {ln.description}' if multi else ln.description, 'qty': q, 'price': ln.price,
                          'discount': ln.discount, 'tax_code': ln.tax_code, **({'account_code': ship_acc} if ln.is_shipping and ship_acc else {})})
            n_, v_ = _line_amounts(ln, q)
            sh += n_ + v_
            goods += n_
        if summary is not None and summary_net:   # v1.103.0 the exact share of the quotation (not the sum of the rounded lines)
            by_code = {k: r2(v) for k, v in summary_net.items()}
            goods = sum(by_code.values(), D0)
        for code, n_ in by_code.items():   # v1.103.0 one line
            lines.append({'description': summary + (f' ({code})' if len(by_code) > 1 and code else ''), 'qty': 1, 'price': n_, 'tax_code': code})
        if o.down_payment:   # the down payment is deducted on the final invoice
            lines.append({'description': f'Less down payment – order {o.number}', 'qty': -1, 'price': o.down_payment, 'tax_code': 'SR', 'account_code': '2400'})
            sh -= r2(o.down_payment) + r2(o.down_payment * vat_rate('SR') / 100)
        rl, held_ = retention_line(o, goods)   # v1.83.3.3 the retention held (out of scope of VAT)
        if rl:
            lines.append(rl)
            sh -= held_
        held.append(held_)
        shares.append(sh)
    numbers = ', '.join(o.number for o, _ in groups)
    ref = (o0.reference or o0.number) if not multi else numbers
    who, ad = doc_party(o0)   # v1.89.0 (#196)
    if o0.project_id and len({o.project_id for o, _ in groups}) == 1:   # v1.93.0 (#165) the project dimension on the invoice lines
        _proj_dims(lines, o0.project_id)
    res = make_doc(kind='invoice', partner_id=who, date=on, currency=o0.currency, reference=ref[:60], emirate=o0.emirate, addresses=ad,
               branch_id=o0.branch_id, source='sales', source_ref=numbers[:60], user=user, lines=lines,
               payment_term_id=o0.payment_term_id,   # v1.89.0 (#198) the order's term; "on delivery" counts from the last delivery
               delivery_date=max((d.date for d in o0.deliveries.all()), default=None))
    total = Decimal(str(res['total']))
    if multi:   # rounding of the document goes to the last order
        shares[-1] = total - sum(shares[:-1], D0)
    else:
        shares = [total]
    out = []
    for (o, picked), sh, hd in zip(groups, shares, held):
        inv = Invoice.objects.create(order=o, kind=kind, date=on, doc_id=res['id'], doc_number=res['number'], total=sh,
                                     lines=[{'line': ln.pk, 'qty': str(q)} for ln, q in picked], made_in=res.get('made_in', 'ledger'), retention=hd)
        if hd:
            o.retention_held += hd
            o.save(update_fields=['retention_held'])
        for ln, q in picked:
            ln.invoiced_qty += q
            ln.save(update_fields=['invoiced_qty'])
        o.down_payment = D0
        o.invoiced += sh
        o.save(update_fields=['invoiced', 'down_payment'])
        _status(o)
        commission_for(o, inv)
        _mark_deliveries(o, res['number'])
        out.append(inv)
    for dv in deliveries:
        if not dv.invoice_number:
            dv.invoice_number = res['number']
            dv.save(update_fields=['invoice_number'])
    try:   # v1.106.0 an invoice to a group company: the supplier bill in that company
        from ZeoGroup.ic import after_invoices
        after_invoices(out, user)
    except Exception:   # noqa: BLE001
        pass
    return out


def _mark_deliveries(o, number):
    """deliveries of an order whose goods are now all invoiced show the invoice"""
    if all(ln.invoiced_qty + ln.returned >= ln.delivered for ln in o.lines.all()):
        o.deliveries.filter(invoice_number='').update(invoice_number=number)


@transaction.atomic
def invoice(o, on=None, user=None, down_percent=None, qtys=None):
    """the Accounting invoice: by the invoicing policy (delivered or ordered, less what was invoiced) – all of it or the chosen lines and
    quantities (v1.82.0); a down payment as a % of the order"""
    must(o.status in ('confirmed', 'part_delivered', 'delivered'), 'Only a confirmed order is invoiced.')
    must_invoicing()   # v1.89.0 (#192)
    from . import credit as CR
    CR.gate(o, 'invoice', user)   # v1.89.0 (#197) checked again at the invoice
    must(o.kind != 'blanket', 'A blanket order is not invoiced – make a call-off.')
    must(not (o.hold_id and o.hold.blocks in ('both', 'invoice')), f'On hold ({o.hold}) – release the hold first.' if o.hold_id else '')
    on = on or timezone.localdate()
    if down_percent:
        amt = r2(o.net * Decimal(str(down_percent)) / 100)
        must(amt > 0, 'The down payment is 0.')
        who, ad = doc_party(o)   # v1.89.0 (#196)
        res = make_doc(kind='invoice', partner_id=who, addresses=ad, date=on, currency=o.currency, reference=o.reference or o.number, emirate=o.emirate,
                   branch_id=o.branch_id, source='sales', source_ref=o.number, user=user,
                   lines=[{'description': f'Down payment {num(down_percent)} % – order {o.number}', 'qty': 1, 'price': amt, 'tax_code': 'SR', 'account_code': '2400'}])
        inv = Invoice.objects.create(order=o, kind='down', date=on, doc_id=res['id'], doc_number=res['number'], total=Decimal(str(res['total'])),
                                     made_in=res.get('made_in', 'ledger'))
        o.down_payment += amt
        o.invoiced += inv.total
        o.save(update_fields=['down_payment', 'invoiced'])
        return inv
    must(o.billing != 'milestone', 'This order is invoiced by its milestones.')
    must(o.billing != 'recurring', 'This order is invoiced every period (recurring).')
    picked = invoice_picks(o, qtys)
    must(picked, ('Nothing to invoice – deliver first (the order is invoiced by what was delivered).' if policy(o) == 'delivered' else 'Everything is invoiced.')
         if not qtys else 'Enter the quantity to invoice now on at least one line.')
    return _post_invoice([(o, picked)], on, user)[0]


# ------------------------------------------------------------------ v1.82.0 combining documents
def combined_in_use():
    """merged quotations and delivery notes shared by several orders (the feature stays on while they exist)"""
    from django.db.models import Count
    shared = Delivery.objects.exclude(stock_doc_id=None).values('stock_doc_id').annotate(n=Count('order', distinct=True)).filter(n__gt=1).count()
    return Order.objects.filter(status='merged').count() + shared


def qn(x):
    """a quantity as people write it: 6, 2.5 (not 6.0000)"""
    x = Decimal(x or 0)
    return f'{x.quantize(Decimal(1)) if x == x.to_integral() else x.normalize():,}'


def _feature(key):
    from zeo.appkit import features as FT
    return FT.on(app(), key)


def _one(objs, key, what, label):
    vals = {}
    for o in objs:
        vals.setdefault(key(o), []).append(o)
    if len(vals) > 1:
        raise SalesError(f'{what}: ' + '; '.join(f'{label(k, v)}' for k, v in vals.items()) + '.')


def _customers(objs):
    _one(objs, lambda o: o.partner_id, 'Only documents of one customer can be combined – the selection has',
         lambda k, v: f'{v[0].partner} ({", ".join(x.number or x.quote_number for x in v)})')


@transaction.atomic
def merge_quotes(quotes, user=None):
    """#186 several quotations of one customer → one new quotation with all their lines (each line keeps the quotation it came from);
    the originals are "merged" with the link to the new one"""
    must(_feature('combining') and settings().allow_merge_quotes, 'Merging quotations is switched off in the Sales set-up.')
    qs = sorted(quotes, key=lambda o: (o.date, o.pk))
    must(len(qs) >= 2, 'Select two or more quotations to merge.')
    for o in qs:
        must(o.status in ('quote', 'sent'), f'{o.quote_number} is {o.get_status_display().lower()} – only open quotations are merged.')
    _customers(qs)
    _one(qs, lambda o: (o.currency or '').upper(), 'The quotations are in different currencies', lambda k, v: f'{k or settings().currency}: {", ".join(x.quote_number for x in v)}')
    f = qs[0]
    refs = []
    for o in qs:
        if o.reference and o.reference not in refs:
            refs.append(o.reference)
    dds = [o.delivery_date for o in qs if o.delivery_date]
    vus = [o.valid_until for o in qs if o.valid_until]
    n = Order.objects.create(partner=f.partner, date=timezone.localdate(), valid_until=max(vus) if vus else None, delivery_date=min(dds) if dds else None,
                             salesperson=f.salesperson, team=f.team, branch=f.branch, warehouse=f.warehouse, price_book=f.price_book, payment_term=f.payment_term,
                             currency=f.currency, emirate=f.emirate, invoice_policy=f.invoice_policy, reference=', '.join(refs)[:60],
                             notes='\n'.join(x for x in dict.fromkeys(o.notes for o in qs if o.notes)), terms=f.terms, created_by=user, status='quote',
                             quote_number=app().next_number('quote', 'SQ'))
    for o in qs:
        for ln in o.lines.all():
            OrderLine.objects.create(order=n, product=ln.product, description=ln.description, qty=ln.qty, price=ln.price, discount=ln.discount, rule=ln.rule,
                                     tax_code=ln.tax_code, net=ln.net, vat=ln.vat, unit_cost=ln.unit_cost, is_service=ln.is_service, origin=o)
        o.status, o.merged_into = 'merged', n
        o.save(update_fields=['status', 'merged_into'])
    totals(n)
    return n


def _wh(o):
    return o.warehouse_id or settings().default_warehouse_id or branch_warehouse(getattr(o, 'branch_id', None))


def consigned(o):
    """v1.107.14 the order sends its goods to a consignment warehouse at the customer – not when that "warehouse" is the order's own
    (1.107.13 filled the company's only warehouse in there on every new order)"""
    return bool(o.consignment_warehouse_id) and o.consignment_warehouse_id != _wh(o)


def branch_warehouse(branch_id):
    """v1.106.9 (flow test): the one active warehouse of the order's branch (or the company's only warehouse) – an order made from a CRM
    opportunity had no warehouse and could not be delivered ("Choose the warehouse of the order") when Sales has no default warehouse"""
    try:
        from django.apps import apps as _apps
        W = _apps.get_model('ZeoInventory', 'Warehouse')
    except LookupError:
        return None
    act = W.objects.filter(is_active=True)
    if branch_id:
        mine = list(act.filter(branch_id=branch_id).values_list('pk', flat=True)[:2])
        if len(mine) == 1:
            return mine[0]
    every = list(act.values_list('pk', flat=True)[:2])
    return every[0] if len(every) == 1 else None


@transaction.atomic
def deliver_together(orders, on=None, user=None):
    """#187 several orders of one customer and one warehouse → ONE Inventory delivery note; each line still counts against its own order"""
    must(_feature('combining') and settings().allow_combine_delivery, 'Delivering several orders together is switched off in the Sales set-up.')
    os_ = sorted(orders, key=lambda o: o.pk)
    must(len(os_) >= 2, 'Select two or more orders to deliver together.')
    for o in os_:
        must(o.status in ('confirmed', 'part_delivered'), f'{o.number or o.quote_number} is {o.get_status_display().lower()} – only confirmed orders are delivered.')
    _customers(os_)
    from . import credit as CR
    for o in os_:   # v1.89.0 (#197)
        must(o.kind != 'blanket', f'{o.number} is a blanket order – make a call-off.')
        must(not (o.hold_id and o.hold.blocks in ('both', 'delivery')), f'{o.number} is on hold ({o.hold}) – release the hold first.' if o.hold_id else '')
        CR.gate(o, 'deliver', user)
    from ZeoInventory.models import Warehouse
    _one(os_, _wh, 'One delivery note leaves one warehouse – the orders are in',
         lambda k, v: f'{Warehouse.objects.filter(pk=k).first() or "no warehouse"} ({", ".join(x.number for x in v)})')
    on = on or timezone.localdate()
    stock, per, owners = [], [], []
    for o in os_:
        picked = []
        for ln in o.lines.filter(optional=False).select_related('product'):
            q = Decimal(ln.qty) - ln.delivered - pending(ln)
            if q <= 0:
                continue
            picked.append((ln, q))
            if ln.product_id and ln.product.track_stock and not ln.is_service:
                stock.append({'product_id': ln.product_id, 'qty': q, 'uom_id': ln.uom_id})
                owners.append(ln.pk)
        must(picked, f'{o.number}: nothing left to deliver.')
        per.append((o, picked))
    doc = None
    if stock and inventory_on():
        wh = _wh(os_[0])
        must(wh, 'Choose the warehouse of the orders (or the default warehouse in the Sales set-up).', 'warehouse')
        nums = ', '.join(o.number for o in os_)
        doc = call('ZeoInventory', 'post_doc', kind='delivery', ship_to=_ship_text(os_[0]), warehouse_id=wh, lines=stock, date=on, partner_id=os_[0].partner_id, reference=nums[:60],
                   origin_app='sales', origin_ref=nums[:60], user=user,
                   project_id=os_[0].project_id if len({x.project_id for x in os_}) == 1 else None)   # v1.93.0 (#165)
    value = Decimal(str((doc or {}).get('value') or 0))
    costs = [sum((Decimal(q) * Decimal(ln.unit_cost or 0) for ln, q in picked if not ln.is_service), D0) for _, picked in per]
    allc = sum(costs, D0)
    out = []
    for k, (o, picked) in enumerate(per):
        share = r2(value * costs[k] / allc) if allc else D0
        if k == len(per) - 1:
            share = value - sum((x.value for x in out), D0)
        dv = Delivery.objects.create(order=o, date=on, ship_to=_ship_text(o), stock_doc_id=(doc or {}).get('id'), stock_number=(doc or {}).get('number', ''),
                                     lines=[{'line': ln.pk, 'qty': str(q)} for ln, q in picked], value=share, created_by=user,
                                     number=app().next_number('delivery', 'DN', on=on), status='shipped')   # v1.106.16 (K2) numbered by the document date
        actual = _shipped_cost(owners, doc)   # v1.107.10 the cost of the goods that left
        for ln, q in picked:
            _actual_cost(ln, q, actual)
            ln.delivered += q
            ln.save(update_fields=['delivered', 'unit_cost'])
            _use_reservation(o, ln, q)
        if actual:
            totals(o)
        _status(o)
        out.append(dv)
    return out


def _invoice_group_checks(os_):
    _customers(os_)
    from . import credit as CR
    for o in os_:   # v1.89.0 (#197)
        CR.gate(o, 'invoice')
    _one(os_, lambda o: (o.currency or '').upper(), 'One invoice has one currency – the orders are in', lambda k, v: f'{k or settings().currency} ({", ".join(x.number for x in v)})')
    _one(os_, lambda o: o.emirate or '', 'One tax invoice has one place of supply – the orders are for', lambda k, v: f'{k or "no emirate"} ({", ".join(x.number for x in v)})')
    _one(os_, lambda o: o.branch_id, 'One invoice belongs to one branch – the orders are of', lambda k, v: f'{v[0].branch or "no branch"} ({", ".join(x.number for x in v)})')


@transaction.atomic
def invoice_together(orders, on=None, user=None):
    """#188 several orders of one customer → ONE Accounting invoice (each line shows its order number); each order shows as invoiced"""
    must_invoicing()   # v1.89.0 (#192)
    os_ = sorted(orders, key=lambda o: o.pk)
    must(len(os_) >= 2, 'Select two or more orders for one invoice.')
    for o in os_:
        must(o.status in ('confirmed', 'part_delivered', 'delivered'), f'{o.number or o.quote_number} is {o.get_status_display().lower()} – only confirmed orders are invoiced.')
    _invoice_group_checks(os_)
    groups = []
    for o in os_:
        picked = invoice_picks(o)
        must(picked, f'{o.number}: nothing to invoice' + (' – deliver first.' if policy(o) == 'delivered' else '.'))
        groups.append((o, picked))
    return _post_invoice(groups, on or timezone.localdate(), user)


@transaction.atomic
def invoice_deliveries(deliveries, on=None, user=None):
    """#188 several deliveries (of one or more orders) of one customer → ONE invoice of exactly what they delivered"""
    must_invoicing()   # v1.89.0 (#192)
    dvs = sorted(deliveries, key=lambda x: (x.date, x.pk))
    must(dvs, 'Select the deliveries.')
    for dv in dvs:
        must(not dv.invoice_number, f'{dv.stock_number or dv} is invoiced already ({dv.invoice_number}).')
        must(dv.order.status in ('confirmed', 'part_delivered', 'delivered', 'invoiced'), f'{dv.order.number} is {dv.order.get_status_display().lower()}.')
    os_ = list({dv.order_id: dv.order for dv in dvs}.values())
    _invoice_group_checks(os_)
    want = {}
    for dv in dvs:
        for x in dv.lines or []:
            k = int(x['line'])
            want[k] = want.get(k, D0) + Decimal(str(x.get('qty') or 0))
    groups = []
    for o in sorted(os_, key=lambda o: o.pk):
        pol = policy(o)
        picked = []
        for ln in o.lines.select_related('product'):
            q = min(want.get(ln.pk, D0), invoiceable(ln, pol))
            if q > 0:
                picked.append((ln, q))
        if picked:
            groups.append((o, picked))
    must(groups, 'Everything these deliveries delivered is invoiced already.')
    return _post_invoice(groups, on or timezone.localdate(), user, deliveries=dvs)


def deliver_rows(o):
    """the line table of Deliver: ordered, delivered, left and the quantity now (everything left)"""
    return [{'line': ln.pk, 'item': ln.description, 'ordered': ln.qty, 'done': ln.delivered, 'left': max(D0, Decimal(ln.qty) - ln.delivered - pending(ln)),
             'qty': max(D0, Decimal(ln.qty) - ln.delivered - pending(ln)), 'service': ln.is_service} for ln in o.lines.filter(optional=False)]


def invoice_rows(o):
    pol = policy(o)
    return [{'line': ln.pk, 'item': ln.description, 'ordered': ln.qty, 'delivered': ln.delivered, 'done': ln.invoiced_qty, 'left': invoiceable(ln, pol),
             'qty': invoiceable(ln, pol), 'service': ln.is_service} for ln in o.lines.all()]


def return_groups(o, picked):
    """v1.105.3 {stock document of a delivery (None: not found): [(order line, quantity)]} – what comes back is taken from the newest
    deliveries first, after what earlier returns took back"""
    dels = []
    for dv in o.deliveries.exclude(stock_doc_id=None).order_by('-date', '-id'):
        if getattr(dv, 'consignment', False):
            continue
        q = defaultdict(lambda: D0)
        for x in dv.lines or []:
            try:
                q[int(x['line'])] += Decimal(str(x.get('qty') or 0))
            except (KeyError, TypeError, ValueError):
                pass
        dels.append((dv.stock_doc_id, q))
    groups = {}
    for ln, want in picked:
        skip, need = Decimal(ln.returned or 0), Decimal(want)
        for did, qs in dels:
            have = qs.get(ln.pk, D0)
            used = min(have, skip)
            have, skip = have - used, skip - used
            t = min(have, need)
            if t > 0:
                groups.setdefault(did, []).append((ln, t))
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
    """stock back (Inventory customer return) and a credit note (Accounting) for the quantities returned"""
    must(rt.status == 'draft', 'This return is done already.')
    o = rt.order
    # v1.106.11 (test item 11 on 1.106.10): goods cannot come back before they were sold – a return dated before its order or its invoice
    # made a credit note dated before the invoice it settles, and the ageing and statement of the months between did not tie to the books
    inv_ = o.invoices.filter(kind='invoice').order_by('-date').first()
    floor = max([d_ for d_ in (o.date, inv_.date if inv_ else None) if d_])
    must(rt.date and rt.date >= floor, f'A return cannot be dated before its {"invoice" if inv_ and inv_.date > o.date else "order"} ({floor:%d/%m/%Y}).', 'date')
    stock, credit = [], []
    picked = []
    for x in rt.lines or []:
        ln = o.lines.filter(pk=int(x['line'])).select_related('product').first()
        q = Decimal(str(x.get('qty') or 0))
        if ln is None or q <= 0:
            continue
        must(q <= ln.delivered - ln.returned, f'{ln.description}: at most {qn(ln.delivered - ln.returned)} can be returned.')
        picked.append((ln, q))
        if rt.restock and ln.product_id and ln.product.track_stock:
            stock.append(ln)
        credit.append({'product_id': ln.product_id, 'uom_id': ln.uom_id, 'description': f'Return: {ln.description}', 'qty': q, 'price': ln.price, 'discount': ln.discount, 'tax_code': ln.tax_code})
    must(picked, 'Enter the quantities returned.')
    if stock and inventory_on():
        # v1.105.3 the goods come back against the delivery they left on: at the cost they left with and into the same lots (before: at the
        # order's estimated cost – with FIFO, LIFO, lots and serial numbers not the delivery's cost – and a lot item was refused)
        wh = _wh(o)   # v1.106.9 the branch warehouse too
        nums = []
        for did, rows in return_groups(o, [(ln, q) for ln, q in picked if ln in stock]).items():
            doc = call('ZeoInventory', 'post_doc', kind='return_in', warehouse_id=_doc_warehouse(did) or wh, return_of_id=did, date=rt.date, partner_id=o.partner_id,
                       reference=o.number, origin_app='sales', origin_ref=rt.number or o.number, user=user, project_id=o.project_id,
                       lines=[{'product_id': ln.product_id, 'qty': q, 'unit_cost': ln.unit_cost, 'uom_id': ln.uom_id} for ln, q in rows])
            nums.append((doc or {}).get('number', ''))
        rt.stock_number = ', '.join(x for x in nums if x)[:30]
    if rt.refund and (ledger_on() if made_in() == 'ledger' else True):
        orig = o.invoices.filter(kind='invoice').order_by('-date', '-id').first()
        _proj_dims(credit, o.project_id)   # v1.93.0 (#165)
        who, ad = doc_party(o)   # v1.89.0 (#196) the credit note goes to whoever was invoiced
        res = make_doc(kind='credit', partner_id=who, addresses=ad, date=rt.date, currency=o.currency, reference=o.number, emirate=o.emirate,
                   branch_id=o.branch_id, source='sales', source_ref=rt.number or o.number, original_id=orig.doc_id if orig else None, user=user, lines=credit)
        rt.credit_number, rt.total = res['number'], Decimal(str(res['total']))
        cinv = Invoice.objects.create(order=o, kind='credit', date=rt.date, doc_id=res['id'], doc_number=res['number'], total=-Decimal(str(res['total'])),
                                      made_in=res.get('made_in', 'ledger'))
        o.invoiced -= Decimal(str(res['total']))
        o.save(update_fields=['invoiced'])
        from . import commission as CM   # v1.89.0 (#199 fix): the credit note takes the commission back
        CM.take_back(o, cinv, Decimal(str(res['total'])))
    for ln, q in picked:
        ln.returned += q
        if rt.refund:
            ln.invoiced_qty = max(D0, ln.invoiced_qty - q)
        ln.save(update_fields=['returned', 'invoiced_qty'])
    rt.status = 'done'
    if not rt.number:
        rt.number = app().next_number('return', 'SRT', on=rt)
    rt.save()
    return rt


# ------------------------------------------------------------------ commissions
def commission_for(o, inv):
    """v1.89.0 (#199): per line by the commission plans (ZeoSales/commission.py) – before: the team's % of the invoice"""
    from . import commission as CM
    return CM.commission_for(o, inv)


def update_commissions():
    from . import commission as CM
    return CM.update_commissions()


# ------------------------------------------------------------------ from CRM
@transaction.atomic
def from_crm(crm_order=None, crm_quote=None, user=None, confirm_it=False):
    """a CRM sales order (or accepted quotation) becomes a Sales order with its lines; the customer is the CRM account's business partner.
    v1.106.5: the customer's own reference only (the CRM number was written into "Customer PO"), the CRM opportunity and the salesperson
    come along, the history says where it came from, and confirm_it confirms it at once (the customer accepted it already in CRM)"""
    src = crm_order or crm_quote
    must(src is not None, 'Choose the CRM order or quotation.')
    acc = src.account
    partner = getattr(acc, 'partner', None) if acc else None
    must(partner is not None, f'{acc or "The CRM record"} has no business partner – open the account in CRM and link it.')
    exists = Order.objects.filter(crm_order=crm_order).first() if crm_order else Order.objects.filter(crm_quote=crm_quote).first()
    if exists:
        return exists
    sp = _salesperson_of(getattr(src, 'owner_id', None))
    o = Order.objects.create(partner=partner, date=timezone.localdate(), reference=(src.reference or '')[:60], currency=src.currency if src.currency != 'AED' else '',
                             payment_term=src.payment_term, price_book=src.price_book, notes=src.notes, terms=src.terms, branch=src.branch,
                             crm_order=crm_order, crm_quote=crm_quote, crm_opportunity_id=getattr(src, 'opportunity_id', None),
                             salesperson_id=getattr(src, 'owner_id', None), seller=sp,   # v1.106.8 fix the employee and the Salesperson record (was a server error)
                             status='quote', quote_number=app().next_number('quote', 'SQ'), created_by=user if getattr(user, 'pk', None) else None)
    for x in src.lines.all():
        ln = OrderLine(order=o, product=x.product, description=x.description, qty=x.qty, price=x.unit_price, discount=x.discount_pct,
                       tax_code='SR' if Decimal(x.tax_rate or 0) > 0 else 'ZR')
        price_line(ln)
        ln.save()
    totals(o)
    app().event('order', o.pk, f'Made from CRM {"sales order" if crm_order else "quotation"} {src.number}', user if getattr(user, 'pk', None) else None)
    if confirm_it:
        confirm(o, user)   # a credit hold or a sales-manager approval still stops it, as for any order
    return o


def _salesperson_of(emp_id):
    if not emp_id:
        return None
    try:
        from .models import Salesperson
        return Salesperson.objects.filter(kind='employee', employee_id=emp_id).order_by('pk').first()
    except Exception:   # noqa: BLE001
        return None


@transaction.atomic
def from_opportunity(opp, user=None):
    """v1.106.5 a Sales quotation for a CRM opportunity (CRM › Opportunity › Quotation in Sales): the account's business partner, the agent as
    salesperson; confirming it wins the opportunity, losing it loses it"""
    acc = opp.account
    partner = getattr(acc, 'partner', None) if acc else None
    if partner is None and opp.contact_id and opp.contact.partner_id:
        cp = opp.contact.partner
        partner = cp.parent if (cp.parent_id and cp.kind == 'individual') else cp
    must(partner is not None, f'{opp.number}: the account has no business partner – open the account in CRM and save it.')
    o = Order.objects.filter(crm_opportunity=opp, status__in=('quote', 'sent', 'approval', 'hold')).order_by('-pk').first()
    if o is not None:
        return o
    o = Order.objects.create(partner=partner, date=timezone.localdate(), crm_opportunity=opp, salesperson_id=opp.owner_id, seller=_salesperson_of(opp.owner_id),   # v1.106.8 fix was a server error
                             branch_id=opp.branch_id, notes='', status='quote', quote_number=app().next_number('quote', 'SQ'),
                             created_by=user if getattr(user, 'pk', None) else None)
    try:
        fill_addresses(o)
        o.save()
    except Exception:   # noqa: BLE001
        pass
    app().event('order', o.pk, f'Quotation for CRM opportunity {opp.number} – {opp.title}', user if getattr(user, 'pk', None) else None)
    return o


def daily():
    out = {'commissions': 0, 'expired': 0, 'credit': {}}
    try:   # v1.89.0 (#197) auto credit hold / release
        from . import credit as CR
        out['credit'] = CR.daily()
    except Exception:   # noqa: BLE001
        log.exception('credit')
    try:
        out['commissions'] = update_commissions()
    except Exception:   # noqa: BLE001
        log.exception('commissions')
    out['expired'] = Order.objects.filter(status__in=('quote', 'sent'), valid_until__lt=timezone.localdate()).update(status='lost', lost_reason='Expired')
    return out


# ------------------------------------------------------------------ v1.83.3.1 customer item codes
def num(x):
    """a quantity or % without trailing zeros: 100, 2.5"""
    v = Decimal(str(x or 0)).normalize()
    return f'{v:f}'


def customer_item(partner_id, code=None, product_id=None):
    from .models import CustomerItem
    if not partner_id:
        return None
    qs = CustomerItem.objects.filter(partner_id=partner_id).select_related('product')
    if code:
        return qs.filter(code__iexact=code.strip()).first()
    if product_id:
        return qs.filter(product_id=product_id).first()
    return None


# ------------------------------------------------------------------ v1.83.3.1 price agreements
DONE = ('confirmed', 'part_delivered', 'delivered', 'invoiced', 'closed')


def agreements_for(partner, on):
    """the active agreements of the customer valid on the date: its own first, then its groups' (partner tags)"""
    from .models import PriceAgreement
    qs = PriceAgreement.objects.filter(status='active', date_from__lte=on).filter(Q(date_to__isnull=True) | Q(date_to__gte=on))
    own = list(qs.filter(partner=partner).order_by('-date_from', '-id'))
    tags = [t.strip().lower() for t in (getattr(partner, 'tags', None) or []) if isinstance(t, str) and t.strip()]
    grp = [a for a in qs.filter(partner__isnull=True).exclude(customer_group='').order_by('-date_from', '-id') if a.customer_group.strip().lower() in tags]
    return own + grp


def agreement_price(order, product, qty, unit_cost=None):
    """the first agreement with a line for the item (or its category) and the quantity: {price, discount, agreement, why}"""
    base = settings().currency.upper()
    cur = (order.currency or base).upper()
    for ag in agreements_for(order.partner, order.date):
        if (ag.currency or base).upper() != cur:
            continue
        ls = ag.lines.filter(min_qty__lte=qty)
        ln = ls.filter(product=product).order_by('-min_qty').first() or (ls.filter(product__isnull=True, category_id=product.category_id).order_by('-min_qty').first()
                                                                         if product.category_id else None)
        if ln is None:
            continue
        frm = f' from {num(ln.min_qty)}' if ln.min_qty and ln.min_qty > 1 else ''
        whose = f' (group {ag.customer_group})' if not ag.partner_id else ''
        if ln.method == 'price':
            return {'price': Decimal(ln.value), 'discount': D0, 'agreement': ag, 'why': f'Agreement {ag.number}{whose}: contract price {ln.value:,.2f}{frm}'}
        if ln.method == 'discount':
            pr, src = book_price(order, product, qty)
            return {'price': pr, 'discount': Decimal(ln.value), 'agreement': ag, 'why': f'Agreement {ag.number}{whose}: {num(ln.value)} % on the {src[0].lower()}{src[1:]}{frm}'}
        uc = Decimal(unit_cost if unit_cost is not None else (product.cost_price or 0))
        pr = r2(uc * (1 + Decimal(ln.value) / 100))
        return {'price': pr, 'discount': D0, 'agreement': ag, 'why': f'Agreement {ag.number}{whose}: cost {uc:,.2f} + {num(ln.value)} %{frm}'}
    return None


def agreement_use(ag):
    """what was ordered under the agreement (confirmed orders and call-offs; blankets are counted by their call-offs)"""
    agg = OrderLine.objects.filter(agreement=ag, optional=False, order__status__in=DONE).exclude(order__kind='blanket').aggregate(q=Sum('qty'), n=Sum('net'))
    q, n = Decimal(agg['q'] or 0), r2(agg['n'] or 0)
    out = {'qty': q, 'net': n, 'qty_left': None, 'net_left': None, 'pct': None}
    if ag.commitment_qty:
        out['qty_left'] = Decimal(ag.commitment_qty) - q
        out['pct'] = round(float(q / ag.commitment_qty * 100), 1)
    if ag.commitment_amount:
        out['net_left'] = r2(Decimal(ag.commitment_amount) - n)
        out['pct'] = round(float(n / ag.commitment_amount * 100), 1)
    return out


def _agreement_customers(ag):
    from ZeoMasters.models import Partner
    if ag.partner_id:
        return [ag.partner]
    g = ag.customer_group.strip().lower()
    return [p for p in Partner.objects.exclude(tags=[]) if g in [str(t).strip().lower() for t in (p.tags or [])]]


def rebate_for(ag, partner, upto):
    """the volume of the customer in the agreement's period up to the date (net invoiced, less credited returns), the tier reached and the rebate"""
    end = min(ag.date_to or upto, upto)
    vol = D0
    for ln in OrderLine.objects.filter(order__partner=partner, order__status__in=DONE, order__date__gte=ag.date_from, order__date__lte=end, optional=False).exclude(order__kind='blanket'):
        if ln.qty and ln.invoiced_qty:
            vol += r2(ln.net * ln.invoiced_qty / ln.qty)
    pct = D0
    for t in sorted(ag.rebate_tiers or [], key=lambda x: Decimal(str(x.get('from') or 0))):
        if vol >= Decimal(str(t.get('from') or 0)):
            pct = Decimal(str(t.get('percent') or 0))
    return {'volume': r2(vol), 'percent': pct, 'rebate': r2(vol * pct / 100)}


def credited(ag, partner):
    from .models import RebateCredit
    return r2(RebateCredit.objects.filter(agreement=ag, partner=partner).aggregate(s=Sum('amount'))['s'] or 0)


@transaction.atomic
def settle_rebate(ag, upto, user=None):
    """a credit note in Accounting for the rebate earned and not yet credited, for each customer of the agreement"""
    from .models import RebateCredit
    must(ag.status in ('active', 'expired'), 'Only an approved agreement earns a rebate.')
    must(ag.rebate_tiers, 'The agreement has no volume rebate.')
    must(ledger_on(), 'Switch on the Accounting app to credit the rebate.')
    acc = settings().rebate_account or '4100'
    made = []
    for p in _agreement_customers(ag):
        r = rebate_for(ag, p, upto)
        due = r2(r['rebate'] - credited(ag, p))
        if due <= 0:
            continue
        last = Order.objects.filter(partner=p, status__in=DONE, branch__isnull=False).order_by('-date', '-id').first()   # the branch of its latest order
        res = call('ZeoLedger', 'make_doc', kind='credit', partner_id=p.pk, date=upto, currency=ag.currency or '', reference=ag.number, source='sales', source_ref=ag.number,
                   branch_id=ag.branch_id or (last.branch_id if last else None), user=user, lines=[{'description': f'Volume rebate {num(r["percent"])} % on {r["volume"]:,.2f} – agreement {ag.number} to {upto:%d/%m/%Y}', 'qty': 1, 'price': due,
                                      'tax_code': 'SR', 'account_code': acc}])
        RebateCredit.objects.create(agreement=ag, partner=p, date=upto, volume=r['volume'], percent=r['percent'], amount=due, doc_id=res['id'], doc_number=res['number'])
        made.append((p, due, res['number']))
    ag.rebate_settled = r2(RebateCredit.objects.filter(agreement=ag).aggregate(s=Sum('amount'))['s'] or 0)
    ag.save(update_fields=['rebate_settled'])
    return made


def approve_agreement(ag, user):
    must(ag.status in ('draft', 'approval'), 'Only a draft agreement is approved.')
    must(ag.partner_id or ag.customer_group.strip(), 'Choose the customer or the customer group.', 'partner')
    must(ag.lines.exists(), 'Add the prices of the agreement.')
    must(not ag.date_to or ag.date_to >= ag.date_from, 'The agreement ends before it starts.', 'date_to')
    if not ag.number:
        ag.number = app().next_number('agreement', 'PA', on=ag)
    ag.status, ag.approved_by = 'active', user
    ag.save()
    return ag


@transaction.atomic
def renew_agreement(ag, date_from, date_to, change_pct=None, user=None):
    """a new draft agreement from the day after (or the given dates) with the same lines – contract prices changed by a % when given"""
    from .models import AgreementLine, PriceAgreement
    must(date_from, 'Enter the new start date.', 'date_from')
    n = PriceAgreement.objects.create(name=ag.name, partner=ag.partner, customer_group=ag.customer_group, date_from=date_from, date_to=date_to, currency=ag.currency,
                                      commitment_qty=ag.commitment_qty, commitment_amount=ag.commitment_amount, rebate_tiers=ag.rebate_tiers, renewed_from=ag,
                                      notes=ag.notes, status='draft')
    for x in ag.lines.all():
        v = x.value
        if change_pct and x.method == 'price':
            v = r2(Decimal(v) * (1 + Decimal(str(change_pct)) / 100))
        AgreementLine.objects.create(agreement=n, product=x.product, category=x.category, method=x.method, value=v, min_qty=x.min_qty)
    return n


def expire_agreements(on):
    from .models import PriceAgreement
    return PriceAgreement.objects.filter(status='active', date_to__lt=on).update(status='expired')


# ------------------------------------------------------------------ v1.83.3.1 blanket orders and call-offs
def called_off(bl, exclude_order=None):
    qs = OrderLine.objects.filter(blanket_line=bl).exclude(order__status__in=('cancelled', 'lost'))
    if exclude_order is not None:
        qs = qs.exclude(order=exclude_order)
    return Decimal(qs.aggregate(s=Sum('qty'))['s'] or 0)


def check_calloff(o):
    b = o.blanket
    must(b is not None and b.kind == 'blanket', 'A call-off needs its blanket order.', 'blanket')
    must(b.status in ('confirmed', 'part_delivered', 'delivered'), f'The blanket order {b.number or b.quote_number} is not confirmed.')
    must(not b.blanket_until or o.date <= b.blanket_until, f'The blanket order {b.number} ended on {b.blanket_until:%d/%m/%Y}.' if b.blanket_until else '')
    for ln in o.lines.filter(optional=False):
        must(ln.blanket_line_id and ln.blanket_line.order_id == b.pk, f'{ln.description}: not on the blanket order {b.number}.')
        left = Decimal(ln.blanket_line.qty) - called_off(ln.blanket_line, exclude_order=o)
        must(Decimal(ln.qty) <= left, f'{ln.description}: only {num(left)} left on the blanket order {b.number}.')


@transaction.atomic
def call_off(b, qtys, on=None, user=None, delivery_date=None):
    """a call-off order from the blanket order at its prices, confirmed (credit checked)"""
    must(b.kind == 'blanket', 'Only a blanket order has call-offs.')
    on = on or timezone.localdate()
    o = Order.objects.create(kind='calloff', blanket=b, partner=b.partner, date=on, salesperson=b.salesperson, team=b.team, branch=b.branch, warehouse=b.warehouse,
                             price_book=b.price_book, payment_term=b.payment_term, currency=b.currency, emirate=b.emirate, reference=b.reference, order_type=b.order_type,
                             invoice_policy=b.invoice_policy, terms=b.terms, delivery_date=delivery_date, quote_number=app().next_number('quote', 'SQ'), created_by=user)
    n = 0
    for bl in b.lines.filter(optional=False):
        q = Decimal(str((qtys or {}).get(str(bl.pk), 0) or 0))
        if q <= 0:
            continue
        ln = OrderLine(order=o, product=bl.product, description=bl.description, customer_code=bl.customer_code, qty=q, blanket_line=bl, tax_code=bl.tax_code,
                       unit_cost=bl.unit_cost)
        price_line(ln)
        ln.save()
        n += 1
    must(n, 'Enter the quantities to call off.')
    check_calloff(o)
    totals(o)
    confirm(o, user, manager=True)
    return o


def blanket_rows(b):
    return [{'line': bl.pk, 'item': bl.description, 'ordered': bl.qty, 'called_off': called_off(bl), 'left': Decimal(bl.qty) - called_off(bl), 'price': bl.price}
            for bl in b.lines.filter(optional=False)]


# ------------------------------------------------------------------ v1.83.3.1 holds
def may_release(o, roles):
    """roles: the set of the user's Sales roles"""
    rb = o.hold.release_by if o.hold_id else 'manager'
    return 'sal_manager' in roles or (rb == 'billing' and 'sal_billing' in roles) or (rb == 'any' and roles & {'sal_user', 'sal_billing'})


def put_on_hold(o, reason, note='', user=None):
    must(o.status in ('confirmed', 'part_delivered', 'delivered'), 'Only a confirmed order is put on hold (a quotation is not delivered or invoiced).')
    must(reason is not None, 'Choose the reason.', 'reason')
    o.hold, o.hold_note, o.held_at, o.held_by = reason, (note or '')[:200], timezone.now(), user
    o.save(update_fields=['hold', 'hold_note', 'held_at', 'held_by'])
    return o


def release_hold(o, roles, user=None):
    must(o.hold_id, 'The order is not on hold.')
    must(may_release(o, roles), f'{o.hold} is released by {o.hold.get_release_by_display().lower()}.')
    o.hold, o.hold_note, o.held_at, o.held_by = None, '', None, None
    o.save(update_fields=['hold', 'hold_note', 'held_at', 'held_by'])
    return o


# ------------------------------------------------------------------ v1.83.3.1 price history
def _log_price(product_id, what, old, new):
    try:
        from zeo.appkit import features
        if not features.on(app(), 'price_history'):
            return
        from .models import PriceChange
        user = None
        try:
            from Chatter.tracking import current_request
            rq = current_request()
            user = rq.user if rq is not None and rq.user.is_authenticated else None
        except Exception:   # noqa: BLE001
            pass
        with transaction.atomic():
            PriceChange.objects.create(product_id=product_id, what=what, old=old, new=new, changed_by=user)
    except Exception:   # noqa: BLE001 – a company without the table yet (being migrated) logs nothing
        log.debug('price history', exc_info=True)


def _pre_product(sender, instance, raw=False, **kw):
    if raw or not instance.pk:
        return
    old = sender.objects.filter(pk=instance.pk).values('sale_price', 'cost_price').first()
    if old is None:
        return
    if Decimal(old['sale_price'] or 0) != Decimal(instance.sale_price or 0):
        _log_price(instance.pk, 'List price', old['sale_price'], instance.sale_price)
    if Decimal(old['cost_price'] or 0) != Decimal(instance.cost_price or 0):
        _log_price(instance.pk, 'Cost', old['cost_price'], instance.cost_price)


def _pre_book_item(sender, instance, raw=False, **kw):
    if raw:
        return
    old = sender.objects.filter(pk=instance.pk).values_list('price', flat=True).first() if instance.pk else None
    if old is None or Decimal(old) != Decimal(instance.price or 0):
        frm = f' from {num(instance.min_qty)}' if instance.min_qty and instance.min_qty > 1 else ''
        _log_price(instance.product_id, f'Price book {instance.price_book.code}{frm}'[:60], old, instance.price)


def install_price_history():
    from django.db.models.signals import pre_save
    from ZeoMasters.models import PriceBookItem, Product
    pre_save.connect(_pre_product, sender=Product, dispatch_uid='sales_price_history_product')
    pre_save.connect(_pre_book_item, sender=PriceBookItem, dispatch_uid='sales_price_history_book')


def margin_simulation(d_from, d_to, price_pct=0, cost_pct=0, category_id=None):
    """the sales of the period again with the prices and the costs changed by a %: sales, cost and margin before and after, per item"""
    pp, cp = Decimal(str(price_pct or 0)), Decimal(str(cost_pct or 0))
    qs = OrderLine.objects.filter(order__status__in=DONE, order__date__gte=d_from, order__date__lte=d_to, optional=False).exclude(order__kind='blanket').select_related('product')
    if category_id:
        qs = qs.filter(product__category_id=category_id)
    agg = {}
    for ln in qs:
        k = ln.product_id or ln.description
        a = agg.setdefault(k, {'item': str(ln.product or ln.description), 'qty': D0, 'net': D0, 'cost': D0})
        a['qty'] += ln.qty
        a['net'] += ln.net
        a['cost'] += r2(ln.qty * ln.unit_cost)
    rows = []
    for a in agg.values():
        net2, cost2 = r2(a['net'] * (1 + pp / 100)), r2(a['cost'] * (1 + cp / 100))
        m1, m2 = r2(a['net'] - a['cost']), r2(net2 - cost2)
        rows.append({**a, 'net': r2(a['net']), 'cost': r2(a['cost']), 'margin': m1, 'margin_pct': round(float(m1 / a['net'] * 100), 1) if a['net'] else None,
                     'net_new': net2, 'cost_new': cost2, 'margin_new': m2, 'margin_pct_new': round(float(m2 / net2 * 100), 1) if net2 else None, 'change': r2(m2 - m1)})
    return sorted(rows, key=lambda x: -x['net'])


# ------------------------------------------------------------------ v1.83.3.2 delivery schedules
def check_schedule(ln):
    """the schedule of a line adds up to its quantity"""
    if not ln.schedule:
        return
    tot = D0
    for x in ln.schedule:
        try:
            q = Decimal(str(x.get('qty') or 0))
            from datetime import date as _d
            _d.fromisoformat(str(x.get('date'))[:10])
        except Exception:   # noqa: BLE001
            raise SalesError('Each row of the schedule needs a date and a quantity.', 'schedule')
        must(q > 0, 'Each row of the schedule needs a quantity above 0.', 'schedule')
        tot += q
    must(tot == Decimal(ln.qty), f'The schedule adds up to {num(tot)}, the line is {num(ln.qty)}.', 'schedule')


def schedule_rows(ln):
    """[{date, qty, delivered, open}] – what was delivered is taken from the earliest dates first"""
    from datetime import date as _d
    done = Decimal(ln.delivered) + pending(ln)
    out = []
    for x in sorted(ln.schedule or [], key=lambda y: str(y.get('date'))):
        q = Decimal(str(x.get('qty') or 0))
        took = min(q, max(D0, done))
        done -= took
        out.append({'date': _d.fromisoformat(str(x['date'])[:10]), 'qty': q, 'delivered': took, 'open': q - took})
    return out


def due_qtys(o, upto):
    """{line id: qty} due up to the date and not delivered (lines without a schedule: everything left, when the order's date has come)"""
    out = {}
    for ln in o.lines.filter(optional=False):
        if ln.schedule:
            q = sum((r['open'] for r in schedule_rows(ln) if r['date'] <= upto), D0)
        else:
            q = Decimal(ln.qty) - ln.delivered - pending(ln) if (o.delivery_date or o.date) <= upto else D0
        if q > 0:
            out[str(ln.pk)] = q
    return out


# ------------------------------------------------------------------ v1.83.3.2 available to promise
def _inv_model(name):
    from django.apps import apps
    return apps.get_model('ZeoInventory', name)


def atp(product, warehouse_id, qty, on, exclude_order=None):
    """the date the quantity can be promised: free stock now (on hand − reservations − other confirmed orders not reserved), else the purchase
    order that covers it, else the supplier lead time → {date, free, why}"""
    from datetime import timedelta
    qty = Decimal(str(qty))
    if not (product.track_stock and inventory_on()):
        return {'date': on, 'free': None, 'why': 'Not a stock item'}
    hv = call('ZeoInventory', 'on_hand', product_id=product.pk, warehouse_id=warehouse_id) or {}
    free = Decimal(str(hv.get('available', 0)))
    others = OrderLine.objects.filter(product=product, optional=False, order__status__in=('confirmed', 'part_delivered')).exclude(order__kind='blanket')
    if warehouse_id:
        others = others.filter(Q(order__warehouse_id=warehouse_id) | Q(order__warehouse__isnull=True))
    if exclude_order is not None:
        others = others.exclude(order=exclude_order)
    for x in others:
        free -= max(D0, Decimal(x.qty) - x.delivered - x.reserved)
    if free >= qty:
        return {'date': on, 'free': free, 'why': 'In stock'}
    need = qty - max(free, D0)
    try:
        from django.apps import apps
        POL = apps.get_model('ZeoPurchase', 'OrderLine')
        pos = POL.objects.filter(product=product, order__status__in=('approved', 'sent', 'part_received')).select_related('order').order_by('order__expected_date', 'order__date')
        for pl in pos:
            q = Decimal(pl.qty) - pl.received
            if q <= 0:
                continue
            need -= q
            if need <= 0:
                d = max(pl.order.expected_date or on, on)
                return {'date': d, 'free': free, 'why': f'Purchase order {pl.order.number} expected {d:%d/%m/%Y}'}
    except LookupError:
        pass
    c = call('ZeoMfg', 'ctp', product_id=product.pk, qty=need, on=on)   # v1.83.4.2 a made item: its production order, else capable to promise
    if c and c.get('date'):
        return {'date': c['date'], 'free': free, 'why': c['why']}
    if product.lead_time_days:
        d = on + timedelta(days=product.lead_time_days)
        return {'date': d, 'free': free, 'why': f'Supplier lead time {product.lead_time_days} days'}
    return {'date': None, 'free': free, 'why': 'No stock or supply planned'}


# ------------------------------------------------------------------ v1.83.3.2 reservations


@transaction.atomic
def reserve(o, user=None):
    """the free stock reserved for the order's lines in Inventory (what is not free stays unreserved)"""
    must(o.status in ('confirmed', 'part_delivered'), 'Only a confirmed order reserves stock.')
    must(inventory_on(), 'Switch on the Inventory app to reserve stock.')
    wh = _wh(o)
    must(wh, 'Choose the warehouse of the order (or the default warehouse in the Sales set-up).', 'warehouse')
    Res = _inv_model('Reservation')
    done = []
    for ln in o.lines.filter(optional=False).select_related('product'):
        if not (ln.product_id and ln.product.track_stock and not ln.is_service):
            continue
        need = Decimal(ln.qty) - ln.delivered - pending(ln) - ln.reserved
        if need <= 0:
            continue
        free = Decimal(str((call('ZeoInventory', 'on_hand', product_id=ln.product_id, warehouse_id=wh) or {}).get('available', 0)))
        q = min(need, max(free, D0))
        if q <= 0:
            continue
        Res.objects.create(product_id=ln.product_id, warehouse_id=wh, qty=q, reference=f'Sales order {o.number}'[:80], until=o.delivery_date, created_by=user)
        ln.reserved += q
        ln.save(update_fields=['reserved'])
        done.append((ln, q))
    return done


def _use_reservation(o, ln, q):
    """a delivery uses the order's reservation of the item"""
    if ln.reserved <= 0:
        return
    take = min(Decimal(q), ln.reserved)
    left = take
    Res = _inv_model('Reservation')
    for r in Res.objects.filter(product_id=ln.product_id, reference=f'Sales order {o.number}'[:80], status='active').order_by('id'):
        if left <= 0:
            break
        t = min(left, r.qty)
        if t == r.qty:
            r.status = 'used'
        else:
            r.qty -= t
        r.save(update_fields=['qty', 'status'])
        left -= t
    ln.reserved -= take
    ln.save(update_fields=['reserved'])


def unreserve(o):
    Res = _inv_model('Reservation')
    n = Res.objects.filter(reference=f'Sales order {o.number}'[:80], status='active').update(status='released')
    o.lines.filter(reserved__gt=0).update(reserved=0)
    return n


# ------------------------------------------------------------------ v1.83.3.2 pick → pack → ship
def pending(ln):
    """picked or packed and not shipped yet"""
    q = D0
    for dv in Delivery.objects.filter(order_id=ln.order_id, status__in=('picking', 'packing', 'ready')):
        for x in dv.lines or []:
            if int(x['line']) == ln.pk:
                q += Decimal(str(x['qty']))
    return q


def steps():
    return settings().ship_steps or '1'


@transaction.atomic
def pick(o, qtys=None, on=None, user=None, carrier=None):
    """a delivery to pick (two or three steps): nothing leaves the stock until it is shipped"""
    must(o.status in ('confirmed', 'part_delivered'), 'Only a confirmed order is delivered.')
    must(o.kind != 'blanket', 'A blanket order is not delivered – make a call-off.')
    must(not (o.hold_id and o.hold.blocks in ('both', 'delivery')), f'On hold ({o.hold}) – release the hold first.' if o.hold_id else '')
    from . import credit as CR
    CR.gate(o, 'deliver', user)   # v1.89.0 (#197) checked again at the delivery
    on = on or timezone.localdate()
    must(not o.date or on >= o.date, f'A delivery cannot be dated before its order ({o.date:%d/%m/%Y}).', 'date')   # v1.106.13 (H3)
    picked = []
    for ln in o.lines.filter(optional=False):
        left = Decimal(ln.qty) - ln.delivered - pending(ln)
        q = Decimal(str((qtys or {}).get(str(ln.pk), 0) or 0)) if qtys else left
        if q <= 0:
            continue
        must(q <= left, f'{ln.description}: only {qn(left)} left to deliver – {qn(q)} is more than was ordered.')
        picked.append({'line': ln.pk, 'qty': str(q)})
    must(picked, 'Nothing left to deliver.')
    return Delivery.objects.create(order=o, date=on, ship_to=_ship_text(o), lines=picked, status='picking', number=app().next_number('delivery', 'DN', on=on), carrier=carrier or o.carrier,
                                   consignment=consigned(o), created_by=user)


def picked(dv):
    must(dv.status == 'picking', 'This delivery is not being picked.')
    dv.status = 'packing' if steps() == '3' else 'ready'
    dv.save(update_fields=['status'])
    return dv


def packed(dv):
    must(dv.status == 'packing', 'This delivery is not being packed.')
    dv.status = 'ready'
    dv.save(update_fields=['status'])
    return dv


def _tracked_by_serial(product):
    try:
        from ZeoInventory.services import tracking_of
        return tracking_of(product) == 'serial'
    except Exception:   # noqa: BLE001
        return False


@transaction.atomic
def ship(dv, on=None, user=None, tracking='', serials=None):
    """the goods leave: the Inventory delivery (or the transfer to the consignment stock at the customer) and the quantities delivered"""
    must(dv.status in ('ready', 'picking', 'packing'), 'This delivery is shipped already.' if dv.status in ('shipped', 'delivered') else 'This delivery is cancelled.')
    o = dv.order
    must(not (o.hold_id and o.hold.blocks in ('both', 'delivery')), f'On hold ({o.hold}) – release the hold first.' if o.hold_id else '')
    on = on or dv.date
    stock = []
    pairs = []
    for x in dv.lines or []:
        ln = o.lines.select_related('product').get(pk=int(x['line']))
        q = Decimal(str(x['qty']))
        pairs.append((ln, q))
        if ln.product_id and ln.product.track_stock and not ln.is_service:
            sn = [str(x).strip() for x in ((serials or {}).get(str(ln.pk)) or []) if str(x).strip()]
            if inventory_on() and _tracked_by_serial(ln.product):   # v1.83.3.4 one line per serial number
                must(len(sn) == q and len(set(sn)) == len(sn), f'{ln.description}: enter the {num(q)} serial numbers shipped.', 'serials')
                stock += [{'product_id': ln.product_id, 'qty': 1, 'serial': x, '_line': ln.pk} for x in sn]
            else:
                stock.append({'product_id': ln.product_id, 'qty': q, 'uom_id': ln.uom_id, '_line': ln.pk})
    owners = [x.pop('_line') for x in stock]
    doc = None
    if stock and inventory_on():
        wh = _wh(o)
        must(wh, 'Choose the warehouse of the order (or the default warehouse in the Sales set-up).', 'warehouse')
        if consigned(o):   # v1.107.14 the same warehouse is no consignment (orders saved by 1.107.13)
            doc = call('ZeoInventory', 'post_doc', kind='transfer', warehouse_id=wh, to_warehouse_id=o.consignment_warehouse_id, lines=stock, date=on,
                       partner_id=o.partner_id, reference=o.reference or o.number, origin_app='sales', origin_ref=dv.number or o.number, user=user)
        else:
            doc = call('ZeoInventory', 'post_doc', kind='delivery', ship_to=_ship_text(o), warehouse_id=wh, lines=stock, date=on, partner_id=o.partner_id, reference=o.reference or o.number,
                       origin_app='sales', origin_ref=dv.number or o.number, user=user, project_id=o.project_id)
    dv.status, dv.date = 'shipped', on
    dv.stock_doc_id, dv.stock_number = (doc or {}).get('id'), (doc or {}).get('number', '')
    dv.value = Decimal(str((doc or {}).get('value') or 0))
    dv.consignment = consigned(o)
    if tracking:
        dv.tracking_no = tracking[:60]
    dv.save()
    actual = _shipped_cost(owners, doc)
    for ln, q in pairs:
        # v1.107.10 (QA 12) the cost of the goods that left (the COGS booked), not the estimate taken when the order was entered – a
        # back-dated order took today's average cost and Sales by Item / Customer showed another cost than the P&L
        _actual_cost(ln, q, actual)
        ln.delivered += q
        ln.save(update_fields=['delivered', 'unit_cost'])
        _use_reservation(o, ln, q)
    if actual:
        totals(o)
    _status(o)
    if any(getattr(ln, 'foc', '') == 'sample' for ln, _ in pairs):   # v1.105.4 samples and gifts: their cost and the deemed supply
        from . import gaps as G
        G.after_ship(dv, pairs, user)
    try:   # v1.83.3.4 the serial numbers shipped with their warranty
        from zeo.appkit import features
        if features.on(app(), 'warranty'):
            register_warranties(dv)
    except SalesError:
        raise
    except Exception:   # noqa: BLE001
        log.exception('warranties')
    try:   # v1.106.5 the items with a warranty are the customer's equipment in Projects (a ticket for them: warranty, not chargeable)
        equipment_to_projects(dv, pairs, user)
    except Exception:   # noqa: BLE001
        log.exception('equipment in Projects')
    return dv


def _shipped_cost(owners, doc):
    """v1.107.10 {order line id: value of the stock that left for it} – `owners` is the order line of each stock line sent to Inventory"""
    vals = (doc or {}).get('lines') or []
    if not vals or len(vals) != len(owners):
        return {}
    out = {}
    for pk, v in zip(owners, vals):
        out[pk] = out.get(pk, D0) + Decimal(str(v))
    return out


def _actual_cost(ln, q, actual):
    """v1.107.10 the line's unit cost after q more were delivered: the delivered goods at what they cost (the COGS), the rest at the estimate"""
    if ln.pk not in actual or not q:
        return
    done = Decimal(ln.delivered or 0)
    ln.unit_cost = (Decimal(ln.unit_cost or 0) * done + actual[ln.pk]) / (done + q) if done else actual[ln.pk] / q


def equipment_to_projects(dv, pairs, user=None):
    from dateutil.relativedelta import relativedelta
    from .models import ItemWarranty
    try:
        from ZeoApps.services import is_active
        if not is_active('projects'):
            return 0
        from ZeoProjects.services import equipment_from_sale
    except Exception:   # noqa: BLE001
        return 0
    serials = {}
    if dv.stock_doc_id:
        try:
            for mv in _inv_model('StockMove').objects.filter(doc_id=dv.stock_doc_id).exclude(serial=''):
                serials.setdefault(mv.product_id, []).append(mv.serial)
        except LookupError:
            pass
    n = 0
    for ln, q in pairs:
        w = ItemWarranty.objects.filter(product_id=ln.product_id).first() if ln.product_id else None
        if w is None or not q:
            continue
        end = dv.date + relativedelta(months=w.months) - timedelta(days=1)
        sl = serials.get(ln.product_id) or []
        if sl:
            for sn in sl:
                n += bool(equipment_from_sale(dv.order.partner_id, ln.product, dv.date, end, serial=sn, order_number=dv.order.number, user=user))
        else:
            n += bool(equipment_from_sale(dv.order.partner_id, ln.product, dv.date, end, qty=float(q), order_number=dv.order.number, user=user))
    return n


def cancel_delivery(dv):
    must(dv.status in ('picking', 'packing', 'ready'), 'A shipped delivery is not cancelled – make a return.')
    dv.status = 'cancelled'
    dv.save(update_fields=['status'])
    return dv


def proof(dv, name, at=None, note=''):
    must(dv.status in ('shipped', 'delivered'), 'Ship the delivery first.')
    must(name, 'Enter who received the goods.', 'name')
    dv.status, dv.pod_name, dv.pod_at, dv.pod_note = 'delivered', name[:80], at or timezone.now(), (note or '')[:200]
    dv.save(update_fields=['status', 'pod_name', 'pod_at', 'pod_note'])
    return dv


# ------------------------------------------------------------------ v1.83.3.2 packages and SSCC
def sscc_check_digit(d17):
    """GS1 check digit: from the right, the digits weighted 3, 1, 3 … ; the digit that makes the sum a multiple of 10"""
    s = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(d17)))
    return str((10 - s % 10) % 10)


def next_sscc():
    st = settings()
    pre = (st.gs1_prefix or '').strip()
    must(pre.isdigit() and 7 <= len(pre) <= 10, 'Enter the GS1 company prefix (7 to 10 digits) in the Sales set-up.', 'gs1_prefix')
    width = 16 - len(pre)
    n = st.sscc_next or 1
    must(n < 10 ** width, 'The SSCC serials of the GS1 prefix are used up.')
    d17 = '0' + pre + str(n).zfill(width)
    type(st).objects.filter(pk=st.pk).update(sscc_next=n + 1)
    return d17 + sscc_check_digit(d17)


@transaction.atomic
def add_package(dv, kind='carton', weight=None, lines=None):
    from .models import Package
    must(dv.status in ('packing', 'ready', 'picking'), 'Packages are added before the delivery is shipped.')
    if not lines:   # one package with everything not packed yet
        packed_q = {}
        for pk_ in dv.packages.all():
            for x in pk_.lines or []:
                packed_q[int(x['line'])] = packed_q.get(int(x['line']), D0) + Decimal(str(x['qty']))
        lines = [{'line': int(x['line']), 'qty': str(Decimal(str(x['qty'])) - packed_q.get(int(x['line']), D0))} for x in dv.lines or []
                 if Decimal(str(x['qty'])) - packed_q.get(int(x['line']), D0) > 0]
    must(lines, 'Everything is packed.')
    if weight in (None, ''):
        w = D0
        for x in lines:
            ln = OrderLine.objects.select_related('product').get(pk=int(x['line']))
            w += Decimal(str(x['qty'])) * Decimal(getattr(ln.product, 'weight_kg', None) or 0)
        weight = w
    return Package.objects.create(delivery=dv, kind=kind or 'carton', sscc=next_sscc(), weight=Decimal(str(weight)), lines=lines)


# ------------------------------------------------------------------ v1.83.3.2 carriers and shipping charges
def shipping_charge(o, carrier):
    net = sum((ln.net for ln in o.lines.filter(optional=False, is_shipping=False)), D0)
    if carrier.free_above is not None and net >= carrier.free_above:
        return D0, f'free above {carrier.free_above:,.2f}'
    if carrier.method == 'weight':
        kg = sum((Decimal(ln.qty) * Decimal(getattr(ln.product, 'weight_kg', None) or 0) for ln in o.lines.filter(optional=False, is_shipping=False).select_related('product')), D0)
        amt, how = r2(kg * Decimal(carrier.rate)), f'{num(kg)} kg × {num(carrier.rate)}'
    elif carrier.method == 'percent':
        amt, how = r2(net * Decimal(carrier.rate) / 100), f'{num(carrier.rate)} % of {net:,.2f}'
    else:
        amt, how = r2(carrier.rate), 'fixed'
    if amt < carrier.minimum:
        amt, how = r2(carrier.minimum), f'minimum {carrier.minimum:,.2f}'
    return amt, how


@transaction.atomic
def add_shipping(o, carrier):
    must(o.status in ('quote', 'sent', 'approval', 'hold'), 'Shipping is added to a quotation.')
    must(carrier is not None, 'Choose the carrier.', 'carrier')
    amt, how = shipping_charge(o, carrier)
    o.lines.filter(is_shipping=True).delete()
    ln = OrderLine(order=o, description=f'Shipping – {carrier.name}', qty=1, price=amt, tax_code=carrier.tax_code or 'SR', is_service=True, is_shipping=True,
                   price_source=f'Carrier {carrier.name}: {how}'[:200])
    price_line(ln)
    ln.save()
    o.carrier = carrier
    o.save(update_fields=['carrier'])
    totals(o)
    return ln


def tracking_link(dv):
    if dv.carrier_id and dv.carrier.tracking_url and dv.tracking_no:
        return dv.carrier.tracking_url.replace('{0}', dv.tracking_no)
    return ''


# ------------------------------------------------------------------ v1.83.3.2 consignment stock at the customer
@transaction.atomic
def consumed(o, qtys, on=None, user=None):
    """the customer reports what it used of the consignment stock: it leaves the consignment warehouse (an Inventory delivery) and becomes invoiceable"""
    must(consigned(o), 'The order has no consignment stock at the customer.')
    on = on or timezone.localdate()
    stock, pairs = [], []
    for ln in o.lines.filter(optional=False).select_related('product'):
        q = Decimal(str((qtys or {}).get(str(ln.pk), 0) or 0))
        if q <= 0:
            continue
        left = ln.delivered - ln.used - ln.returned
        must(q <= left, f'{ln.description}: only {num(left)} at the customer.')
        pairs.append((ln, q))
        if ln.product_id and ln.product.track_stock and not ln.is_service:
            stock.append({'product_id': ln.product_id, 'qty': q})
    must(pairs, 'Enter the quantities used.')
    doc = None
    if stock and inventory_on():
        doc = call('ZeoInventory', 'post_doc', kind='delivery', warehouse_id=o.consignment_warehouse_id, lines=stock, date=on, partner_id=o.partner_id,
                   reference=o.reference or o.number, origin_app='sales', origin_ref=f'{o.number} used', user=user, project_id=o.project_id)
    for ln, q in pairs:
        ln.used += q
        ln.save(update_fields=['used'])
    return doc


def consignment_rows(o):
    return [{'item': ln.description, 'sent': ln.delivered, 'used': ln.used, 'at_customer': ln.delivered - ln.used - ln.returned, 'invoiced': ln.invoiced_qty}
            for ln in o.lines.filter(optional=False, is_service=False)]


# ------------------------------------------------------------------ v1.83.3.2 counter / cash sales
@transaction.atomic
def cash_sale(o, journal_id, method='cash', on=None, user=None, manager=False):
    """a counter sale in one go: confirmed, handed over, invoiced and paid into the cash or bank journal"""
    must(o.status in ('quote', 'sent'), 'Only a quotation becomes a counter sale.')
    must(ledger_on(), 'Switch on the Accounting app for counter sales.')
    must(journal_id, 'Choose the cash or bank account.', 'journal')
    on = on or timezone.localdate()
    o.counter, o.invoice_policy = True, 'ordered'
    o.save(update_fields=['counter', 'invoice_policy'])
    confirm(o, user, manager=manager)
    must(o.status == 'confirmed', f'Not confirmed: {o.hold_reason}')
    if o.lines.filter(optional=False, is_service=False).exists():
        dv = pick(o, None, on, user)
        ship(dv, on, user)
    inv = invoice(o, on, user)
    pay = call('ZeoLedger', 'receive', partner_id=o.partner_id, doc_id=inv.doc_id, journal_id=journal_id, amount=inv.total, date=on, method=method, user=user)
    return inv, pay


# ------------------------------------------------------------------ v1.83.3.3 retentions
def _main_tax(o):
    t = o.lines.filter(optional=False, is_shipping=False).values_list('tax_code', flat=True).first()
    return t or 'SR'


def retention_account():
    """v1.107.21 (P2 round 1): the retentions account, made in the chart the first time. Only the Contracting chart has 1240 – in any
    other company the line found no account and fell back to Sales revenue: the 10 % held came off the revenue (27,000 instead of 30,000)
    and no retention receivable was shown until it was released."""
    code = (settings().retention_account or '').strip() or '1240'
    try:
        from ZeoLedger.closing import ensure_account
        ensure_account(code, 'Retention receivable', 'receivable', 'محتجزات مدينة')
    except Exception:   # noqa: BLE001 – ZEO Accounting not installed: the invoice is made elsewhere
        pass
    return code


def retention_line(o, net):
    """the retention held from an invoice: a negative line on the retention account, out of the scope of VAT (the VAT stays on the full value)"""
    pct = Decimal(o.retention_pct or 0)
    if not pct or net <= 0:
        return None, D0
    amt = r2(Decimal(net) * pct / 100)
    return {'description': f'Retention {num(pct)} % held – order {o.number}', 'qty': -1, 'price': amt, 'tax_code': 'OS',
            'account_code': retention_account()}, amt


def _invoice_doc(o, kind, lines, on, user, net=None):
    """the Accounting invoice with the retention held, its Sales record and the order's invoiced amount"""
    held = D0
    if net is not None:
        rl, held = retention_line(o, net)
        if rl:
            lines = list(lines) + [rl]
    lines = _proj_dims([dict(x) for x in lines], o.project_id)   # v1.93.0 (#165)
    who, ad = doc_party(o)   # v1.90.x the invoice goes to whoever is billed; ZEO Accounting or a ZEO tax invoice (#192)
    res = make_doc(kind='invoice', partner_id=who, addresses=ad, date=on, currency=o.currency, reference=o.reference or o.number, emirate=o.emirate,
               branch_id=o.branch_id, source='sales', source_ref=o.number, user=user, lines=lines)
    inv = Invoice.objects.create(order=o, kind=kind, date=on, doc_id=res['id'], doc_number=res['number'], total=Decimal(str(res['total'])), retention=held,
                                 made_in=res.get('made_in', 'ledger'))
    o.invoiced += inv.total
    o.retention_held += held
    o.save(update_fields=['invoiced', 'retention_held'])
    return inv


@transaction.atomic
def release_retention(o, amount=None, on=None, user=None):
    must_invoicing()   # v1.89.0 (#192)
    left = r2(o.retention_held - o.retention_released)
    must(left > 0, 'No retention is held on this order.')
    amt = r2(Decimal(str(amount))) if amount not in (None, '') else left
    must(0 < amt <= left, f'At most {left:,.2f} is held.')
    on = on or timezone.localdate()
    who, ad = doc_party(o)   # v1.90.x the invoice goes to whoever is billed; ZEO Accounting or a ZEO tax invoice (#192)
    res = make_doc(kind='invoice', partner_id=who, addresses=ad, date=on, currency=o.currency, reference=o.reference or o.number, emirate=o.emirate,
               branch_id=o.branch_id, source='sales', source_ref=o.number, user=user,
               lines=[{'description': f'Retention released – order {o.number}', 'qty': 1, 'price': amt, 'tax_code': 'OS', 'account_code': retention_account()}])
    inv = Invoice.objects.create(order=o, kind='retention', date=on, doc_id=res['id'], doc_number=res['number'], total=Decimal(str(res['total'])),
                                 made_in=res.get('made_in', 'ledger'))
    o.retention_released += amt
    o.invoiced += inv.total
    o.save(update_fields=['retention_released', 'invoiced'])
    return inv


# ------------------------------------------------------------------ v1.83.3.3 milestones
def milestone_amount(ms):
    o = ms.order
    return r2(ms.amount) if ms.amount is not None else r2(o.net * Decimal(ms.percent or 0) / 100)


def check_milestones(o):
    from .models import Milestone
    tot = sum((milestone_amount(m) for m in Milestone.objects.filter(order=o)), D0)
    must(tot <= o.net + Decimal('0.01'), f'The milestones add up to {tot:,.2f} – more than the order ({o.net:,.2f}).')
    return tot


@transaction.atomic
def invoice_milestone(ms, on=None, user=None):
    o = ms.order
    must(o.status in ('confirmed', 'part_delivered', 'delivered'), 'Only a confirmed order is invoiced.')
    must(ms.status != 'invoiced', 'This milestone is invoiced already.')
    must_invoicing()   # v1.89.0 (#192)
    must(not (o.hold_id and o.hold.blocks in ('both', 'invoice')), f'On hold ({o.hold}) – release the hold first.' if o.hold_id else '')
    amt = milestone_amount(ms)
    must(amt > 0, 'The milestone is 0.')
    on = on or timezone.localdate()
    inv = _invoice_doc(o, 'milestone', [{'description': f'{ms.name} – order {o.number}', 'qty': 1, 'price': amt, 'tax_code': _main_tax(o)}], on, user, net=amt)
    ms.status, ms.invoice = 'invoiced', inv
    ms.save(update_fields=['status', 'invoice'])
    if not o.milestones.exclude(status='invoiced').exists() and o.billing == 'milestone':
        o.lines.update(invoiced_qty=F('qty'))
        _status(o)
    return inv


# ------------------------------------------------------------------ v1.83.3.3 recurring invoices
def _add_months(d, n):
    import calendar
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def recurring_due(on):
    return Order.objects.filter(billing='recurring', status__in=('confirmed', 'part_delivered', 'delivered'), recur_next__isnull=False, recur_next__lte=on).exclude(recur_every='')


@transaction.atomic
def invoice_recurring(o, on=None, user=None):
    """the invoices of the periods that have come (each at its date) – the order's lines every month, quarter or year"""
    on = on or timezone.localdate()
    must(o.billing == 'recurring' and o.recur_every and o.recur_next, 'The order is not a recurring one.')
    made = []
    step = {'month': 1, 'quarter': 3, 'year': 12}[o.recur_every]
    while o.recur_next and o.recur_next <= on and (not o.recur_until or o.recur_next <= o.recur_until):
        nxt = _add_months(o.recur_next, step)
        per = f'{o.recur_next:%d/%m/%Y} – {nxt - timedelta(days=1):%d/%m/%Y}'
        lines = [{'product_id': ln.product_id, 'description': f'{ln.description} ({per})', 'qty': ln.qty, 'price': ln.price, 'discount': ln.discount, 'tax_code': ln.tax_code}
                 for ln in o.lines.filter(optional=False)]
        net = sum((ln.net for ln in o.lines.filter(optional=False)), D0)
        made.append(_invoice_doc(o, 'recurring', lines, o.recur_next, user, net=net))
        o.recur_next = nxt
        o.save(update_fields=['recur_next'])
    return made


def run_recurring(on, user=None):
    n = 0
    for o in recurring_due(on):
        try:
            n += len(invoice_recurring(o, on, user))
        except SalesError:
            log.exception('recurring %s', o.pk)
    return n


# ------------------------------------------------------------------ v1.83.3.3 cash discounts
def _ledger_doc(doc_id):
    from django.apps import apps
    return apps.get_model('ZeoLedger', 'Document').objects.filter(pk=doc_id).first()


@transaction.atomic
def cash_discount(inv, paid_on=None, user=None):
    """the discount for paying early: a credit note of the % on the invoice's value (VAT adjusted with it)"""
    o = inv.order
    pct = Decimal(o.cash_discount_pct or 0)
    must(pct > 0, 'The order has no cash discount.')
    must(inv.kind in ('invoice', 'milestone', 'recurring'), 'Only an invoice earns the cash discount.')
    must(not inv.discount_doc, f'The cash discount is given already ({inv.discount_doc}).')
    doc = _ledger_doc(inv.doc_id)
    must(doc is not None and doc.balance == 0 and doc.status == 'paid', 'The invoice is not paid in full.')
    paid_on = paid_on or timezone.localdate()
    last = inv.date + timedelta(days=o.cash_discount_days or 0)
    must(paid_on <= last, f'Paid on {paid_on:%d/%m/%Y} – the discount was for payment by {last:%d/%m/%Y}.')
    base = r2(doc.net + inv.retention)
    amt = r2(base * pct / 100)
    res = call('ZeoLedger', 'make_doc', kind='credit', partner_id=o.partner_id, date=paid_on, currency=o.currency, reference=inv.doc_number, emirate=o.emirate,
               branch_id=o.branch_id, source='sales', source_ref=o.number, original_id=inv.doc_id, user=user,
               lines=[{'description': f'Cash discount {num(pct)} % – invoice {inv.doc_number} paid {paid_on:%d/%m/%Y}', 'qty': 1, 'price': amt, 'tax_code': _main_tax(o),
                       'account_code': settings().discount_account or '4100'}])
    Invoice.objects.create(order=o, kind='credit', date=paid_on, doc_id=res['id'], doc_number=res['number'], total=-Decimal(str(res['total'])))
    inv.discount_doc = res['number']
    inv.save(update_fields=['discount_doc'])
    o.invoiced -= Decimal(str(res['total']))
    o.save(update_fields=['invoiced'])
    return res


@transaction.atomic
def credit_note(o, amount, reason, on=None, user=None):
    """v1.106.6 a credit note on an invoiced order without goods coming back (a price adjustment, an allowance, a short-shipment claim) –
    with Customer returns off there was no way to credit the customer from Sales"""
    must_invoicing()
    inv = o.invoices.filter(kind__in=('invoice', 'milestone', 'recurring')).order_by('-date', '-id').first()
    must(inv is not None, 'The order is not invoiced yet – a credit note goes against an invoice.')
    amt = r2(amount)
    must(amt > 0, 'Enter the amount (before VAT).', 'amount')
    must(reason, 'Give the reason.', 'reason')
    on = on or timezone.localdate()
    lines = [{'description': f'Credit – {reason}'[:255], 'qty': 1, 'price': amt, 'tax_code': _main_tax(o), 'account_code': settings().discount_account or '4100'}]
    _proj_dims(lines, o.project_id)
    _f = 1 + vat_rate(_main_tax(o)) / 100   # v1.107.14 the amount is typed before VAT: say the most that can be credited before VAT
    must(r2(amt * _f) <= r2(o.invoiced) + Decimal('0.01'),
         f'The most that can be credited is {r2(o.invoiced / _f):,.2f} before VAT ({o.invoiced:,.2f} invoiced on the order with VAT, '
         f'after earlier credit notes).', 'amount')
    who, ad = doc_party(o)
    res = make_doc(kind='credit', partner_id=who, addresses=ad, date=on, currency=o.currency, reference=inv.doc_number or o.number, emirate=o.emirate,
                   branch_id=o.branch_id, source='sales', source_ref=o.number, original_id=inv.doc_id, user=user, lines=lines)
    cinv = Invoice.objects.create(order=o, kind='credit', date=on, doc_id=res['id'], doc_number=res['number'], total=-Decimal(str(res['total'])),
                                  made_in=res.get('made_in', 'ledger'))
    o.invoiced -= Decimal(str(res['total']))
    o.save(update_fields=['invoiced'])
    from . import commission as CM
    CM.take_back(o, cinv, Decimal(str(res['total'])))
    return res


# ------------------------------------------------------------------ v1.83.3.3 dunning
def overdue_items(partner_id, on):
    from django.apps import apps
    Doc = apps.get_model('ZeoLedger', 'Document')
    out = []
    for x in Doc.objects.filter(partner_id=partner_id, kind='invoice', status__in=('posted', 'part_paid'), due_date__lt=on, balance__gt=0).order_by('due_date'):
        out.append({'number': x.number, 'date': x.date.isoformat(), 'due': x.due_date.isoformat(), 'days': (on - x.due_date).days, 'balance': str(x.balance),
                    'currency': x.currency or ''})
    return out


@transaction.atomic
def run_dunning(on, user=None, partner_ids=None):
    """a reminder letter for each customer with overdue invoices, at the level of its oldest one; the same level is not sent twice for the same
    overdue invoices; a level may put the customer on credit hold"""
    from django.apps import apps
    from .models import DunningLetter, DunningLevel
    Doc = apps.get_model('ZeoLedger', 'Document')
    levels = list(DunningLevel.objects.order_by('level'))
    must(levels, 'Add the dunning levels first.')
    # v1.107.2 (QA 10/16) .order_by() – the default order of documents made .distinct() return one row per invoice, not per customer:
    # a company with 16 customers and 4,445 overdue invoices ran the loop 4,445 times (each loading all the customer's invoices),
    # 73–200 s in the request. Now each customer once, and all their overdue invoices in one query.
    pids = partner_ids or list(Doc.objects.filter(kind='invoice', status__in=('posted', 'part_paid'), due_date__lt=on, balance__gt=0)
                               .order_by().values_list('partner_id', flat=True).distinct())
    pids = list(dict.fromkeys(pids))
    by_partner = {}
    for x in (Doc.objects.filter(partner_id__in=pids, kind='invoice', status__in=('posted', 'part_paid'), due_date__lt=on, balance__gt=0)
              .order_by('due_date', 'pk').only('number', 'date', 'due_date', 'balance', 'currency', 'partner_id')):
        by_partner.setdefault(x.partner_id, []).append({'number': x.number, 'date': x.date.isoformat(), 'due': x.due_date.isoformat(),
                                                         'days': (on - x.due_date).days, 'balance': str(x.balance), 'currency': x.currency or ''})
    made = []
    for pid in pids:
        items = by_partner.get(pid) or []
        if not items:
            continue
        days = max(x['days'] for x in items)
        lv = None
        for x in levels:
            if days >= x.days:
                lv = x
        if lv is None:
            continue
        oldest_due = min(x['due'] for x in items)
        if DunningLetter.objects.filter(partner_id=pid, level__level__gte=lv.level, date__gte=oldest_due).exists():
            continue
        tot = r2(sum((Decimal(x['balance']) for x in items), D0))
        lt = DunningLetter.objects.create(number=app().next_number('dunning', 'DL', on=on), partner_id=pid, date=on, level=lv, items=items, total=tot, days=days)
        if lv.hold:
            from ZeoMasters.models import Partner
            Partner.objects.filter(pk=pid).update(credit_hold=True, credit_hold_reason=f'Dunning {lt.number}: {tot:,.2f} overdue by {days} days')
        made.append(lt)
    return made


def letter_text(lt):
    return (lt.level.text or '').replace('{customer}', str(lt.partner)).replace('{total}', f'{lt.total:,.2f}').replace('{days}', str(lt.days))


def letter_pdf(lt):
    from .export_pdf import _doc
    head = [('Letter', lt.number), ('Date', f'{lt.date:%d/%m/%Y}'), ('Customer', str(lt.partner)), ('Level', str(lt.level))]
    rows = [[x['number'], x['date'], x['due'], x['days'], f'{Decimal(x["balance"]):,.2f}'] for x in lt.items]
    return _doc(f'Payment reminder – {lt.level.name}', head, ['Invoice', 'Date', 'Due', 'Days overdue', 'Open'], [36, 30, 30, 30, 36], rows,
                [['Total', '', '', '', f'{lt.total:,.2f}']], letter_text(lt).split('\n'))


def send_letter(lt, user=None):
    from django.core.mail import EmailMessage
    to = (lt.partner.email or '').strip()
    must(to, f'{lt.partner} has no e-mail address.')
    m = EmailMessage(f'Payment reminder {lt.number}', letter_text(lt), to=[to])
    m.attach(f'{lt.number}.pdf', letter_pdf(lt), 'application/pdf')
    m.send()
    lt.sent_to, lt.sent_at = to, timezone.now()
    lt.save(update_fields=['sent_to', 'sent_at'])
    return lt


# ------------------------------------------------------------------ v1.83.3.3 the customer's acceptance and the pro-forma
def acceptance_token(o):
    import secrets
    must(o.status in ('quote', 'sent'), 'Only a quotation is sent for acceptance.')
    if not o.accept_token:
        o.accept_token = secrets.token_urlsafe(24)
        o.save(update_fields=['accept_token'])
    return o.accept_token


@transaction.atomic
def accept_online(o, name, accept=True):
    must(o.status in ('quote', 'sent'), 'This quotation is not open any more.')
    must(not o.valid_until or o.valid_until >= timezone.localdate(), f'This quotation expired on {o.valid_until:%d/%m/%Y}.' if o.valid_until else '')
    must((name or '').strip(), 'Enter your name.', 'name')
    o.accepted_by, o.accepted_at = name.strip()[:120], timezone.now()
    o.save(update_fields=['accepted_by', 'accepted_at'])
    if not accept:
        o.status, o.lost_reason = 'lost', f'Declined online by {o.accepted_by}'[:120]
        o.save(update_fields=['status', 'lost_reason'])
        app().event('order', o.pk, f'Declined online by {o.accepted_by}', None)
        return o
    app().event('order', o.pk, f'Accepted online by {o.accepted_by}', None)
    confirm(o, None)
    return o


def proforma_pdf(o):
    from .export_pdf import _doc
    cur = o.currency or settings().currency
    head = [('Quotation / order', o.number or o.quote_number), ('Date', f'{o.date:%d/%m/%Y}'), ('Customer', str(o.partner)), ('Customer TRN', getattr(o.partner, 'tax_id', '')),
            ('Valid until', f'{o.valid_until:%d/%m/%Y}' if o.valid_until else ''), ('Currency', cur)]
    rows = [[ln.description, num(ln.qty), f'{ln.price:,.2f}', num(ln.discount), ln.tax_code, f'{ln.net:,.2f}', f'{ln.vat:,.2f}'] for ln in o.lines.filter(optional=False)]
    return _doc(f'Pro-forma invoice – {o.number or o.quote_number}', head, ['Description', 'Qty', 'Price', 'Disc. %', 'VAT', 'Net', 'VAT amount'],
                [62, 14, 24, 14, 14, 26, 24], rows, [['Total', '', '', '', '', f'{o.net:,.2f}', f'{o.vat:,.2f}'], ['Total with VAT', '', '', '', '', f'{o.total:,.2f}', '']],
                ['This pro-forma is not a tax invoice; the tax invoice follows when the goods or services are supplied.'])


# ------------------------------------------------------------------ v1.83.3.4 warranties
def register_warranties(dv):
    """the serial numbers of a shipped delivery with their warranty (items with a warranty period)"""
    from dateutil.relativedelta import relativedelta
    from .models import ItemWarranty, Warranty
    if not dv.stock_doc_id:
        return 0
    try:
        Move = _inv_model('StockMove')
    except LookupError:
        return 0
    n = 0
    for mv in Move.objects.filter(doc_id=dv.stock_doc_id).exclude(serial=''):
        w = ItemWarranty.objects.filter(product_id=mv.product_id).first()
        if w is None or Warranty.objects.filter(product_id=mv.product_id, serial=mv.serial, delivery=dv).exists():
            continue
        Warranty.objects.create(product_id=mv.product_id, serial=mv.serial, partner=dv.order.partner, order=dv.order, delivery=dv, start=dv.date,
                                end=dv.date + relativedelta(months=w.months) - timedelta(days=1))
        n += 1
    return n


def warranty_status(serial, on=None):
    from .models import Warranty
    on = on or timezone.localdate()
    w = Warranty.objects.filter(serial__iexact=(serial or '').strip()).select_related('product', 'partner').order_by('-start').first()
    if w is None:
        return None, 'Not sold by us (no warranty record).'
    if w.end >= on:
        return w, f'Under warranty until {w.end:%d/%m/%Y} ({(w.end - on).days} days left).'
    return w, f'The warranty ended on {w.end:%d/%m/%Y}.'


def add_claim(w, fault, action='', on=None):
    must(fault, 'Describe the fault.', 'fault')
    on = on or timezone.localdate()
    must(w.end >= on, f'The warranty ended on {w.end:%d/%m/%Y}.')
    w.claims = list(w.claims or []) + [{'date': on.isoformat(), 'fault': fault[:200], 'action': (action or '')[:200]}]
    w.save(update_fields=['claims'])
    return w


# ------------------------------------------------------------------ v1.83.3.4 drop ship through Purchase
@transaction.atomic
def drop_ship_po(o, user=None):
    """a purchase order to each drop-ship supplier for the drop-ship lines, delivered to the customer"""
    from django.apps import apps
    must(o.status in ('confirmed', 'part_delivered'), 'Only a confirmed order is drop-shipped.')
    PO = apps.get_model('ZeoPurchase', 'Order')
    POL = apps.get_model('ZeoPurchase', 'OrderLine')
    from ZeoPurchase.app import app as papp
    lines = list(o.lines.filter(drop_ship=True, po_number=''))
    must(lines, 'No drop-ship lines without a purchase order.')
    made = []
    for sup in {ln.supplier_id for ln in lines}:
        must(sup, 'Choose the drop-ship supplier of each line.', 'supplier')
        mine = [ln for ln in lines if ln.supplier_id == sup]
        p = o.partner
        po = PO.objects.create(supplier_id=sup, date=timezone.localdate(), expected_date=o.delivery_date, branch=o.branch, warehouse_id=_wh(o), currency='',
                               status='draft', notes=f'Drop ship – deliver to {p}: ' + ', '.join(x for x in (p.address, p.city) if x) + f' (our order {o.number}, their PO {o.reference})',
                               created_by=user, number=papp.next_number('order', 'PO'), project_id=o.project_id)   # v1.93.0 (#165)
        for ln in mine:
            pr = Decimal(ln.unit_cost or 0) or Decimal(getattr(ln.product, 'purchase_price', None) or getattr(ln.product, 'cost_price', 0) or 0)
            POL.objects.create(order=po, product=ln.product, description=ln.description, qty=ln.qty, price=pr, tax_code='SR-P',
                               net=r2(Decimal(ln.qty) * pr), vat=r2(Decimal(ln.qty) * pr * Decimal('0.05')))
            ln.po_number = po.number
            ln.save(update_fields=['po_number'])
        from ZeoPurchase import services as PS
        PS.totals(po)
        made.append(po)
    return made


@transaction.atomic
def special_order_po(o, user=None):
    """v1.95.0 (#236) special orders: a purchase order to each supplier for the lines bought for this order, delivered to our warehouse;
    what is received is reserved to the order (it is not sold to anybody else) and then delivered as usual"""
    from django.apps import apps
    must(o.status in ('confirmed', 'part_delivered'), 'Only a confirmed order is bought for.')
    must(inventory_on(), 'Switch on the Inventory app – the goods come into the warehouse and are reserved to the order.')
    wh = _wh(o)
    must(wh, 'Choose the warehouse of the order (or the default warehouse in the Sales set-up).', 'warehouse')
    PO = apps.get_model('ZeoPurchase', 'Order')
    POL = apps.get_model('ZeoPurchase', 'OrderLine')
    from ZeoPurchase.app import app as papp
    lines = [ln for ln in o.lines.filter(special_order=True, drop_ship=False, po_number='').select_related('product')]
    must(lines, 'No special-order lines without a purchase order.')
    for ln in lines:
        must(ln.supplier_id, f'{ln.description}: choose the supplier of the special order.', 'supplier')
        must(ln.product_id and ln.product.track_stock and not ln.is_service, f'{ln.description}: only a stocked item is bought for an order.')
    made = []
    for sup in {ln.supplier_id for ln in lines}:
        mine = [ln for ln in lines if ln.supplier_id == sup]
        po = PO.objects.create(supplier_id=sup, date=timezone.localdate(), expected_date=o.delivery_date, branch=o.branch, warehouse_id=wh, currency='',
                               status='draft', notes=f'Special order for {o.partner} – our sales order {o.number}' + (f' (their PO {o.reference})' if o.reference else ''),
                               created_by=user, number=papp.next_number('order', 'PO'), project_id=o.project_id)
        for ln in mine:
            pr = Decimal(ln.unit_cost or 0) or Decimal(getattr(ln.product, 'purchase_price', None) or getattr(ln.product, 'cost_price', 0) or 0)
            q = Decimal(ln.qty) - ln.delivered - ln.reserved
            POL.objects.create(order=po, product=ln.product, description=ln.description, qty=q, price=pr, tax_code='SR-P',
                               net=r2(q * pr), vat=r2(q * pr * Decimal('0.05')), for_sale_line=ln.pk, for_sale=o.number)
            ln.po_number = po.number
            ln.save(update_fields=['po_number'])
        from ZeoPurchase import services as PS
        PS.totals(po)
        made.append(po)
    return made


def h_special_received(*, sale_line_id, qty, warehouse_id, user=None):
    """(hook for Purchase) goods bought for a sales order came in: they are reserved to the order line (no more than it still needs)"""
    ln = OrderLine.objects.filter(pk=sale_line_id).select_related('order', 'product').first()
    if ln is None or ln.order.status not in ('confirmed', 'part_delivered'):
        return 0
    o = ln.order
    need = Decimal(ln.qty) - ln.delivered - ln.reserved
    q = min(Decimal(str(qty)), need)
    if q <= 0:
        return 0
    Res = _inv_model('Reservation')
    Res.objects.create(product_id=ln.product_id, warehouse_id=warehouse_id, qty=q, reference=f'Sales order {o.number}'[:80], until=o.delivery_date, created_by=user)
    ln.reserved += q
    ln.save(update_fields=['reserved'])
    return float(q)


@transaction.atomic
def drop_shipped(o, on=None, user=None):
    """the supplier delivered to the customer: an Inventory drop-ship document (in and out at the supplier's price), the order delivered and the
    purchase order received (so the supplier's bill matches it)"""
    from django.apps import apps
    POL = apps.get_model('ZeoPurchase', 'OrderLine')
    on = on or timezone.localdate()
    lines = [ln for ln in o.lines.filter(drop_ship=True).exclude(po_number='').select_related('product') if ln.delivered < ln.qty]
    must(lines, 'Nothing drop-shipped is left to deliver.')
    stock = []
    for ln in lines:
        pl = POL.objects.filter(order__number=ln.po_number, product=ln.product).first()
        must(pl is not None and pl.order.status in ('approved', 'sent', 'part_received'), f'Purchase order {ln.po_number} is not approved yet.')
        q = Decimal(ln.qty) - ln.delivered
        if ln.product.track_stock:
            stock.append({'product_id': ln.product_id, 'qty': q, 'unit_cost': pl.price})
        pl.received += q
        pl.save(update_fields=['received'])
        from ZeoPurchase import services as PS
        PS._status(pl.order)
        ln.delivered += q
        ln.save(update_fields=['delivered'])
    doc = None
    if stock and inventory_on():
        doc = call('ZeoInventory', 'post_doc', kind='dropship', warehouse_id=_wh(o), lines=stock, date=on, partner_id=o.partner_id, reference=o.reference or o.number,
                   origin_app='sales', origin_ref=o.number, user=user, project_id=o.project_id)
    Delivery.objects.create(order=o, date=on, ship_to=_ship_text(o), status='shipped', number=app().next_number('delivery', 'DN', on=on), stock_doc_id=(doc or {}).get('id'),
                            stock_number=(doc or {}).get('number', ''), lines=[{'line': ln.pk, 'qty': str(ln.qty)} for ln in lines], value=Decimal(str((doc or {}).get('value') or 0)),
                            created_by=user)
    _status(o)
    return doc


def _avg_discount(o):
    # v1.105.2 the lines read once (prefetched by kpis) – two queries an order made Sales KPIs take 77 s on 20,000 orders
    lns = [ln for ln in o.lines.all() if not ln.optional and not ln.is_shipping]
    gross = sum((Decimal(ln.qty) * Decimal(ln.price) for ln in lns), D0)
    if not gross:
        return D0
    disc = sum((Decimal(ln.qty) * Decimal(ln.price) * Decimal(ln.discount or 0) / 100 for ln in lns), D0)
    return (disc / gross * 100).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')


# ------------------------------------------------------------------ v1.83.3.4 KPIs
def kpis(d_from, d_to):
    dl = Delivery.objects.filter(date__gte=d_from, date__lte=d_to, status__in=('shipped', 'delivered')).select_related('order')
    on_time = [x for x in dl if x.order.delivery_date]
    ot = sum(1 for x in on_time if x.date <= x.order.delivery_date)
    qs = Order.objects.filter(date__gte=d_from, date__lte=d_to)
    won = qs.filter(status__in=DONE).count()
    lost = qs.filter(status__in=('lost', 'cancelled')).count()
    conf = qs.filter(status__in=DONE, confirmed_at__isnull=False)
    days = [((x.confirmed_at.date() - x.date).days) for x in conf]
    done = list(qs.filter(status__in=DONE).prefetch_related('lines'))   # v1.105.2 read once
    net = sum((x.net for x in done), D0)
    marg = sum((x.margin for x in done), D0)
    disc = [_avg_discount(x) for x in done]
    return {'on_time_pct': round(ot * 100 / len(on_time), 1) if on_time else None, 'deliveries': len(on_time), 'win_rate': round(won * 100 / (won + lost), 1) if won + lost else None,
            'won': won, 'lost': lost, 'days_to_confirm': round(sum(days) / len(days), 1) if days else None, 'net': r2(net), 'margin_pct': round(float(marg / net * 100), 1) if net else None,
            'avg_discount': round(float(sum(disc, D0) / len(disc)), 2) if disc else None, 'orders': won}


# ------------------------------------------------------------------ v1.92.0 ZEO tax invoices: send again, record payment
@transaction.atomic
def record_paid(ti, amount=None, on=None, user=None):
    """a ZEO tax invoice (export – no Accounting to see the payment): what the customer paid; fully paid → paid on"""
    must(ti.made_in == 'export', 'Record the payment in the accounting the invoice is in.' if ti.made_in == 'connected' else 'Record the payment in ZEO Accounting.')
    must(ti.kind == 'invoice' and ti.status == 'issued', 'Only an issued tax invoice is paid.')
    left = ti.total - ti.paid
    must(left > 0, 'This invoice is paid already.')
    amt = Decimal(str(amount)) if amount not in (None, '') else left
    must(amt > 0, 'Give the amount paid.', 'amount')
    must(amt <= left, f'Only {left:,.2f} is still due.', 'amount')
    ti.paid = r2(ti.paid + amt)
    ti.paid_on = (on or timezone.localdate()) if ti.paid >= ti.total else None
    ti.save(update_fields=['paid', 'paid_on'])
    try:   # v1.106.13 (H14) the payment's journal, next to the invoice's
        from ZeoAccounting.trade_billing import payment_journal
        payment_journal('sal_payment', ti, amt, on or timezone.localdate(), user)
    except Exception:   # noqa: BLE001
        log.exception('sales payment journal %s', ti.pk)
    return ti


def send_again(ti, user=None):
    """a tax invoice for the connected accounting that did not reach it: send its journal again now (it is also retried every hour)"""
    must(ti.made_in == 'connected', 'Only an invoice for the connected accounting is sent.')
    must(ti.sync_status in ('failed', 'sending', ''), 'It reached the accounting already.')
    from ZeoAccounting.trade_billing import resend
    return resend('sal_invoice', ti.pk, user)
