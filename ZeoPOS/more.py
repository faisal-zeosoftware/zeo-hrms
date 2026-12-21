"""ZEO POS phase 5 (v1.98.0) – the gaps against LS Central, Foodics and Odoo POS:
retail – self-checkout kiosk, the store handheld (counts and receiving), the register's own button pages, prompts during a sale (infocodes),
the size / colour grid, forecast reorder; restaurant – sold out, menus by time of day, reservations and the waitlist, several brands from one
kitchen, hold and fire by course, scheduled orders, QR order and pay; Odoo – Sales orders at the till, customers' invoices paid at the till,
customer price lists, the scale on the counter, the tax invoice asked for from the receipt's QR code, the wallet top-up."""
import logging
from datetime import datetime, timedelta
from decimal import Decimal

from django.core import signing
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from zeo.appkit.engine import today

from .models import (Brand, CashMove, InvoiceRequest, MenuSchedule, PayMethod, Prompt, QuickKeyPage, Reservation, Sale, SaleLine, Shift, Store,
                     StoreItem, Table)
from .services import (D0, POSError, _hook, audit, dec, must, on_hand, own_invoice, r2, settings, store_price, tax_for, tax_of)

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ sold out
def set_sold_out(store, product_id, sold_out, user=None):
    si, _ = StoreItem.objects.get_or_create(store=store, product_id=int(product_id))
    si.sold_out, si.sold_out_at = bool(sold_out), timezone.now() if sold_out else None
    si.save(update_fields=['sold_out', 'sold_out_at'])
    audit('sold_out', f'{si.product} {"sold out" if sold_out else "back on sale"} in {store}.', user, 0)
    return si


def sold_out_ids(store):
    return list(StoreItem.objects.filter(store=store, sold_out=True).values_list('product_id', flat=True))


# ------------------------------------------------------------------ menus by time of day
def closed_sets(store, at=None):
    """(item categories, POS categories) whose menu is not on now – a category under a schedule is sold only inside one of its windows"""
    at = timezone.localtime(at or timezone.now())
    wd, tm = at.weekday(), at.time()
    sch = list(MenuSchedule.objects.filter(is_active=True).filter(Q(store=store) | Q(store__isnull=True)).prefetch_related('categories', 'pos_categories'))
    ruled, open_, pruled, popen = set(), set(), set(), set()
    for s in sch:
        cats = {c.pk for c in s.categories.all()}
        pcs = {c.pk for c in s.pos_categories.all()}
        ruled |= cats
        pruled |= pcs
        day_ok = not s.days or wd in [int(d) for d in s.days]
        t_ok = (s.time_from <= tm < s.time_to) if s.time_from <= s.time_to else (tm >= s.time_from or tm < s.time_to)
        if day_ok and t_ok:
            open_ |= cats
            popen |= pcs
    return sorted(ruled - open_), sorted(pruled - popen)


def closed_categories(store, at=None):
    return closed_sets(store, at)[0]


def item_available(store, product, at=None):
    if product is None:
        return True, ''
    if StoreItem.objects.filter(store=store, product=product, sold_out=True).exists():
        return False, f'{product.name} is sold out.'
    cats, pcats = closed_sets(store, at)
    if (product.category_id and product.category_id in cats) or (pcats and product.pos_categories.filter(pk__in=pcats).exists()):
        return False, f'{product.name} is not on the menu at this time.'
    return True, ''


def schedules(store):
    return [{'id': s.pk, 'name': s.name, 'name_ar': s.name_ar, 'days': s.days, 'from': s.time_from.strftime('%H:%M'), 'to': s.time_to.strftime('%H:%M'),
             'categories': [c.pk for c in s.categories.all()], 'pos_categories': [c.pk for c in s.pos_categories.all()]}
            for s in MenuSchedule.objects.filter(is_active=True).filter(Q(store=store) | Q(store__isnull=True)).prefetch_related('categories', 'pos_categories')]


def pos_categories():
    from .models import PosCategory
    return [{'id': c.pk, 'code': c.code, 'name': c.name, 'name_ar': c.name_ar, 'parent': c.parent_id, 'color': c.color, 'seq': c.sequence}
            for c in PosCategory.objects.filter(is_active=True)]


def pos_cats_of_items():
    """item → its POS categories"""
    from .models import PosCategory
    out = {}
    for pid, cid in PosCategory.products.through.objects.filter(poscategory__is_active=True).values_list('product_id', 'poscategory_id'):
        out.setdefault(pid, []).append(cid)
    return out


def menu_info():
    from .models import MenuInfo
    return {str(m.product_id): {'kcal': m.calories, 'allergens': m.allergens, 'desc': m.description, 'desc_ar': m.description_ar, 'spicy': m.spicy,
                                'veg': m.vegetarian} for m in MenuInfo.objects.all()}


# ------------------------------------------------------------------ the register's button pages, prompts, brands, variants (in the catalogue)
def quick_pages(register):
    out = []
    for pg in QuickKeyPage.objects.filter(is_active=True).filter(Q(store=register.store) | Q(store__isnull=True)).prefetch_related('registers'):
        regs = [r.pk for r in pg.registers.all()]
        if regs and register.pk not in regs:
            continue
        out.append({'id': pg.pk, 'name': pg.name, 'name_ar': pg.name_ar,
                    'keys': [k for k in pg.keys or [] if isinstance(k, dict) and k.get('product')]})
    return out


def prompts():
    return [{'id': p.pk, 'code': p.code, 'question': p.question, 'question_ar': p.question_ar, 'kind': p.kind, 'choices': p.choices or [], 'when': p.when,
             'categories': [c.pk for c in p.categories.all()], 'pos_categories': [c.pk for c in p.pos_categories.all()], 'products': [x.pk for x in p.products.all()],
             'required': p.required, 'min_age': p.min_age}
            for p in Prompt.objects.filter(is_active=True).prefetch_related('categories', 'pos_categories', 'products')]


def brands(store):
    return [{'id': b.pk, 'code': b.code, 'name': b.name, 'name_ar': b.name_ar, 'categories': [c.pk for c in b.categories.all()],
             'pos_categories': [c.pk for c in b.pos_categories.all()], 'footer': b.receipt_footer}
            for b in Brand.objects.filter(is_active=True).filter(Q(stores=store) | Q(stores__isnull=True)).distinct().prefetch_related('categories', 'pos_categories')]


def variant_grid():
    """the size / colour grids of the variant items (Inventory): template → axes with their values, and value ids → variant item"""
    try:
        from ZeoInventory.models import VariantTemplate
    except ImportError:
        return {}
    out = {}
    for t in VariantTemplate.objects.prefetch_related('axes__attribute', 'axes__values', 'variants'):
        axes = [{'name': a.attribute.name, 'values': [{'id': v.pk, 'name': v.value, 'code': v.code} for v in a.values.filter(is_active=True).order_by('sequence', 'value')]}
                for a in t.axes.all().order_by('sequence')]
        cells = {v.key: v.product_id for v in t.variants.all() if v.is_active}
        if axes and cells:
            out[str(t.product_id)] = {'axes': axes, 'cells': cells}
    return out


def check_answers(sale_data):
    """the required prompts were answered; an age check needs the date of birth and the age"""
    ps = {p.pk: p for p in Prompt.objects.filter(is_active=True)}
    for a in sale_data.get('answers') or []:
        p = ps.get(int(a.get('prompt') or 0))
        if p is None:
            continue
        if p.required and str(a.get('answer') or '').strip() == '':
            raise POSError(f'Answer the question: {p.question}', 'answers')
        if p.kind == 'age' and a.get('answer'):
            try:
                dob = datetime.strptime(str(a['answer'])[:10], '%Y-%m-%d').date()
            except ValueError:
                raise POSError('The date of birth is not a date (YYYY-MM-DD).', 'answers')
            t = today()
            age = t.year - dob.year - ((t.month, t.day) < (dob.month, dob.day))
            must(age >= p.min_age, f'The customer is {age} – this item is sold from {p.min_age}.', 'answers')


# ------------------------------------------------------------------ forecast reorder
def forecast(store, days=None):
    """suggested order per item: sales per day over the last days × (days until the goods arrive + days of cover) − stock on hand"""
    st = settings()
    days = int(days or st.forecast_days or 28)
    since = today() - timedelta(days=days)
    sold = (SaleLine.objects.filter(sale__store=store, sale__status='done', sale__business_date__gt=since, product__isnull=False)
            .values('product', 'product__name', 'product__number').annotate(q=Sum('qty')))
    lead = {si.product_id: si.lead_days for si in StoreItem.objects.filter(store=store, lead_days__isnull=False)}
    rows = []
    for x in sold:
        per_day = dec(x['q']) / days
        if per_day <= 0:
            continue
        ld = lead.get(x['product']) or st.lead_days
        need = per_day * (ld + st.cover_days)
        from ZeoMasters.models import Product
        oh = on_hand(Product.objects.get(pk=x['product']), store)
        oh = dec(oh) if oh is not None else D0
        sug = need - oh
        rows.append({'product': x['product'], 'item': x['product__name'], 'code': x['product__number'], 'sold': float(x['q']), 'per_day': float(round(per_day, 2)),
                     'lead_days': ld, 'cover_days': st.cover_days, 'on_hand': float(oh), 'days_left': float(round(oh / per_day, 1)) if per_day else None,
                     'suggested': float(max(D0, sug).quantize(Decimal('1'), rounding='ROUND_CEILING'))})
    rows.sort(key=lambda r: (r['days_left'] if r['days_left'] is not None else 9999))
    return rows


# ------------------------------------------------------------------ reservations and the waitlist
def _rnum():
    from .services import app
    try:
        return app().next_number('reservation', 'RSV')
    except Exception:   # noqa: BLE001
        return f'RSV-{timezone.now():%y%m%d%H%M%S}'


def book(store, data, user=None):
    kind = data.get('kind') or 'booking'
    must((data.get('name') or '').strip(), 'Enter the name of the guest.', 'name')
    party = int(data.get('party') or 2)
    must(party > 0, 'Enter the number of guests.', 'party')
    at = None
    if kind == 'booking':
        must(data.get('at'), 'Enter the date and time of the booking.', 'at')
        at = datetime.fromisoformat(str(data['at']).replace('Z', ''))
        if timezone.is_naive(at):
            at = timezone.make_aware(at)
        must(at > timezone.now() - timedelta(hours=1), 'The booking is in the past.', 'at')
    table = Table.objects.filter(pk=data.get('table')).first() if data.get('table') else None
    if table is not None and at is not None:
        mins = int(data.get('minutes') or 90)
        clash = Reservation.objects.filter(table=table, kind='booking', status__in=('booked', 'notified'),
                                           at__lt=at + timedelta(minutes=mins), at__gt=at - timedelta(minutes=mins)).first()
        must(clash is None, f'Table {table.code} is booked at {timezone.localtime(clash.at):%H:%M} ({clash.name}).' if clash else '', 'table')
    r = Reservation.objects.create(number=_rnum(), store=store, kind=kind, name=data['name'].strip()[:80], phone=(data.get('phone') or '')[:30], party=party, at=at,
                                   minutes=int(data.get('minutes') or 90), table=table, status='booked' if kind == 'booking' else 'waiting',
                                   quoted_minutes=int(data.get('quoted_minutes') or 0), note=(data.get('note') or '')[:200])
    audit('reservation', f'{r.get_kind_display()} {r.number}: {r.name}, {r.party} guests.', user, 0)
    return r


def reservation_list(store, day=None):
    day = day or today()
    qs = Reservation.objects.filter(store=store).filter(Q(kind='waitlist', status__in=('waiting', 'notified'), created_at__date__gte=day - timedelta(days=1))
                                                         | Q(kind='booking', at__date=day)).select_related('table')
    now = timezone.now()
    return [{'id': r.pk, 'number': r.number, 'kind': r.kind, 'name': r.name, 'phone': r.phone, 'party': r.party, 'status': r.status,
             'at': timezone.localtime(r.at).strftime('%H:%M') if r.at else '', 'table': r.table.code if r.table_id else '', 'table_id': r.table_id,
             'waited': int((now - r.created_at).total_seconds() // 60) if r.kind == 'waitlist' else None, 'quoted': r.quoted_minutes, 'note': r.note}
            for r in qs]


def reserved_soon(store, minutes=60):
    """table → the booking within the next hour (the floor plan shows it)"""
    now = timezone.now()
    return {r.table_id: {'name': r.name, 'party': r.party, 'at': timezone.localtime(r.at).strftime('%H:%M')}
            for r in Reservation.objects.filter(store=store, kind='booking', status__in=('booked', 'notified'), table__isnull=False,
                                                at__gte=now - timedelta(minutes=20), at__lte=now + timedelta(minutes=minutes))}


def seat(res, table=None, user=None):
    must(res.status in ('booked', 'waiting', 'notified'), f'{res.number} is {res.get_status_display().lower()}.')
    table = table or res.table
    must(table is not None, 'Choose the table.', 'table')
    must(table.status in ('free', 'reserved', 'dirty') or not table.bills.filter(status='parked').exists(), f'Table {table.code} is taken.', 'table')
    res.status, res.table, res.seated_at = 'seated', table, timezone.now()
    res.save(update_fields=['status', 'table', 'seated_at'])
    table.status = 'occupied' if 'occupied' in [c[0] for c in Table._meta.get_field('status').choices] else table.status
    table.save(update_fields=['status'])
    audit('reservation', f'{res.number} {res.name} seated at {table.code}.', user, 0)
    return res


def set_reservation_status(res, status, user=None):
    must(status in ('notified', 'no_show', 'cancelled', 'waiting', 'booked'), 'Unknown status.')
    res.status = status
    res.save(update_fields=['status'])
    audit('reservation', f'{res.number} {res.name}: {res.get_status_display()}.', user, 0)
    return res


# ------------------------------------------------------------------ scheduled orders and held courses
def fire_time(sale, station):
    """a scheduled order reaches the kitchen its cooking time before it is due"""
    if not sale.scheduled_at:
        return None
    return sale.scheduled_at - timedelta(minutes=station.target_minutes or 0)


# ------------------------------------------------------------------ Sales orders at the till
def open_orders(customer_id=None, q=''):
    try:
        from ZeoSales.models import Order
    except ImportError:
        raise POSError('Sales orders need the Sales app.')
    qs = Order.objects.filter(status__in=('quote', 'sent', 'confirmed'), invoiced=0).select_related('partner')
    if customer_id:
        qs = qs.filter(Q(partner_id=customer_id) | Q(bill_to_id=customer_id))
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(quote_number__icontains=q) | Q(partner__name__icontains=q) | Q(reference__icontains=q))
    used = set(Sale.objects.exclude(sales_order='').exclude(status='void').values_list('sales_order', flat=True))
    return [{'id': o.pk, 'number': o.number or o.quote_number, 'customer': o.partner.name, 'customer_id': o.partner_id, 'date': o.date.isoformat(),
             'status': o.get_status_display(), 'total': float(o.total), 'reference': o.reference}
            for o in qs.order_by('-date', '-pk')[:40] if (o.number or o.quote_number) not in used]


def order_lines(order_id, store, register=None):
    from ZeoSales.models import Order
    o = Order.objects.filter(pk=order_id).select_related('partner').first()
    must(o is not None, 'The Sales order was not found.')
    must(o.status in ('quote', 'sent', 'confirmed') and not o.invoiced, f'{o.number or o.quote_number} is {o.get_status_display().lower()} – it cannot be sold at the till.')
    num = o.number or o.quote_number
    must(not Sale.objects.filter(sales_order=num).exclude(status='void').exists(), f'{num} is on a till bill already.')
    lines = []
    for ln in o.lines.all().select_related('product'):
        if not getattr(ln, 'product_id', None) or getattr(ln, 'optional', False) and not getattr(ln, 'chosen', True):
            continue
        qty = getattr(ln, 'qty', None) or getattr(ln, 'quantity', None) or 1
        price = getattr(ln, 'price', None)
        if price is None:
            price = getattr(ln, 'unit_price', 0)
        disc = getattr(ln, 'discount_pct', None) or getattr(ln, 'discount', None) or 0
        t, rate = tax_for(ln.product)
        # the order's price is before VAT; the till's prices include VAT when the settings say so
        from .services import inclusive
        p = dec(price) * (1 + rate / 100) if inclusive(register) else dec(price)
        lines.append({'product': ln.product_id, 'name': ln.product.name, 'name_ar': ln.product.arabic_name, 'qty': float(qty), 'price': float(r2(p)),
                      'vat': float(rate), 'discount_pct': float(disc or 0)})
    must(lines, f'{num} has no items to sell.')
    return {'order': num, 'order_id': o.pk, 'customer': o.partner_id, 'customer_name': o.partner.name, 'lines': lines, 'total': float(o.total)}


def close_order(sale, user=None):
    """the order sold at the till: closed in Sales (the till's receipt is its tax invoice and the stock left the store)"""
    if not sale.sales_order:
        return
    try:
        from ZeoSales.models import Order
        o = Order.objects.filter(Q(number=sale.sales_order) | Q(quote_number=sale.sales_order)).first()
        if o is not None and o.status in ('quote', 'sent', 'confirmed'):
            o.status = 'closed'
            o.hold_reason = f'Sold at the POS – receipt {sale.number}'[:255]
            o.save(update_fields=['status', 'hold_reason'])
        audit('sales_order', f'{sale.sales_order} sold at the till – receipt {sale.number}.', user, sale.shift_id or 0)
    except Exception:   # noqa: BLE001
        log.exception('POS: Sales order %s not closed', sale.sales_order)


# ------------------------------------------------------------------ customers' invoices paid at the till
def open_invoices(customer_id):
    try:
        from ZeoLedger.models import Document
    except ImportError:
        raise POSError('Paying invoices at the till needs the Accounting app.')
    return [{'id': d.pk, 'number': d.number, 'date': d.date.isoformat() if getattr(d, 'date', None) else '', 'due': d.due_date.isoformat() if d.due_date else '',
             'total': float(getattr(d, 'total', 0) or 0), 'balance': float(d.balance), 'overdue': bool(d.due_date and d.due_date < today())}
            for d in Document.objects.filter(partner_id=customer_id, kind='invoice', status__in=('posted', 'part_paid'), balance__gt=0).order_by('due_date', 'date')]


@transaction.atomic
def collect(shift, cashier, customer_id, method, amount, docs=None, user=None):
    """the customer pays invoices at the till: receipts in Accounting (oldest first, or the invoices chosen); cash goes in the drawer's count"""
    must(shift.status == 'open', 'The shift is closed.')
    amount = r2(amount)
    must(amount > 0, 'Enter the amount.', 'amount')
    from .services import _journal_of
    j = _journal_of(method, shift.store)
    must(j is not None, f'{method} has no account in Accounting.', 'method')
    inv = open_invoices(customer_id)
    if docs:
        want = [int(d) for d in docs]
        inv = [x for x in inv if x['id'] in want]
    must(inv, 'The customer has no open invoices.')
    must(amount <= r2(sum(Decimal(str(x['balance'])) for x in inv)) + Decimal('0.01'), 'The amount is more than the invoices.', 'amount')
    left, done = amount, []
    for x in inv:
        if left <= 0:
            break
        part = min(left, r2(x['balance']))
        r = _hook('ZeoLedger', 'receive', partner_id=customer_id, doc_id=x['id'], journal_id=j.pk, amount=float(part), date=today(),
                  method='card' if method.kind == 'card' else 'cash', user=user)
        done.append({'invoice': x['number'], 'amount': float(part), 'receipt': (r or {}).get('number', '')})
        left -= part
    if method.kind == 'cash':
        CashMove.objects.create(shift=shift, kind='collect', amount=amount, note=('Invoices ' + ', '.join(d['invoice'] for d in done))[:200], at=timezone.now(),
                                user=user)
    audit('collect', f'{cashier} took {amount:,.2f} ({method}) for {", ".join(d["invoice"] for d in done)}.', user, shift.pk)
    return {'amount': float(amount), 'paid': done}


# ------------------------------------------------------------------ the tax invoice asked for from the receipt
def invoice_token(sale):
    return signing.dumps({'s': sale.pk}, salt='zeo-pos-invoice', compress=True)


def sale_of_token(token, days=90):
    try:
        x = signing.loads(token, salt='zeo-pos-invoice', max_age=days * 86400)
    except signing.BadSignature:
        raise POSError('This link is not valid or has expired.')
    s = Sale.objects.filter(pk=x.get('s')).first()
    must(s is not None and s.status == 'done' and s.kind == 'sale', 'The receipt was not found.')
    return s


@transaction.atomic
def request_invoice(sale, data):
    must((data.get('company') or '').strip(), 'Enter the company name.', 'company')
    trn = ''.join(c for c in (data.get('trn') or '') if c.isdigit())
    must(not trn or len(trn) == 15, 'A UAE TRN has 15 digits.', 'trn')
    r = InvoiceRequest.objects.create(sale=sale, company=data['company'].strip()[:150], trn=trn, address=(data.get('address') or '')[:250],
                                      email=(data.get('email') or '')[:254], phone=(data.get('phone') or '')[:30])
    if sale.ledger_doc_id:
        r.status, r.doc_ref = 'done', sale.ledger_ref
        r.save(update_fields=['status', 'doc_ref'])
        return r
    if sale.shift_id and sale.shift.status == 'posted':
        r.error = 'The shift is posted already – Accounting issues the tax invoice for this receipt.'
        r.save(update_fields=['error'])
        audit('invoice_request', f'Tax invoice asked for {sale.number} by {r.company} (shift posted – for Accounting).', None, sale.shift_id or 0)
        return r
    from ZeoMasters.models import Partner
    p = Partner.objects.filter(tax_id=trn).exclude(status='archived').first() if trn else None
    if p is None:
        p = Partner(name=r.company[:200], kind='company', tax_id=trn, email=r.email, phone=r.phone, street=r.address[:150])
        try:
            from ZeoMasters import services as MS
            if hasattr(MS, 'next_number'):
                p.number = MS.next_number('partner', 'BP')
        except Exception:   # noqa: BLE001
            pass
        p.save()
    sale.customer, sale.customer_name, sale.customer_trn = p, p.name, trn
    sale.save(update_fields=['customer', 'customer_name', 'customer_trn'])
    try:
        doc = own_invoice(sale)
        r.status, r.doc_ref = 'done', (doc or {}).get('number', '') or sale.ledger_ref
    except Exception as e:   # noqa: BLE001
        r.error = str(e)[:250]
    r.save(update_fields=['status', 'doc_ref', 'error'])
    audit('invoice_request', f'Tax invoice {r.doc_ref or "(failed)"} for {sale.number} to {r.company}.', None, sale.shift_id or 0)
    return r


# ------------------------------------------------------------------ QR order and pay (a payment link of the provider switched on)
def pay_link(sale, base_url=''):
    from .growth import provider_ready
    prov = None
    try:
        from .models import Provider
        prov = Provider.objects.filter(kind='paylink', switched_on=True).first()
    except Exception:   # noqa: BLE001
        prov = None
    if prov is None or not provider_ready(prov):
        raise POSError('Paying online is not switched on – pay at the counter (POS › Providers › payment link, with the provider\'s keys).')
    raise POSError(f'{prov.name}: the payment link is waiting for the provider\'s interface to be confirmed – pay at the counter.')



# ------------------------------------------------------------------ the store handheld (counts and receiving)
def incoming(store):
    """the two-step transfers on their way to the store's warehouse, with what is still to arrive per line"""
    if store is None or not store.warehouse_id:
        return []
    try:
        from ZeoInventory.models import StockDoc
        from ZeoInventory.services import shipment_left
    except ImportError:
        raise POSError('Receiving needs the Inventory app.')
    out = []
    for d in StockDoc.objects.filter(kind='transfer', two_step=True, status='posted', transit_status__in=('transit', 'partly'), to_warehouse_id=store.warehouse_id
                                     ).select_related('warehouse').order_by('date'):
        lines = []
        for r in shipment_left(d):
            if r['left'] <= 0:
                continue
            ln = d.lines.select_related('product').get(pk=r['line'])
            lines.append({'line': r['line'], 'product': ln.product_id, 'item': r['item'], 'barcode': ln.product.barcode, 'code': ln.product.number,
                          'lot': r['lot'], 'left': float(r['left'])})
        if lines:
            out.append({'id': d.pk, 'number': d.number, 'from': str(d.warehouse), 'date': d.date.isoformat(), 'lines': lines})
    return out


def receive(doc_id, qtys, user=None):
    from ZeoInventory.models import StockDoc
    from ZeoInventory import services as IS
    d = StockDoc.objects.filter(pk=doc_id).first()
    must(d is not None, 'The transfer was not found.')
    q = {int(k): Decimal(str(v)) for k, v in (qtys or {}).items() if str(k).isdigit() and dec(v) > 0}
    must(q, 'Scan what arrived.')
    try:
        a = IS.receive_transfer(d, q, user=user)
    except Exception as e:   # noqa: BLE001 – Inventory's message
        raise POSError(str(e))
    audit('receive', f'{d.number} received in the store ({len(q)} lines).', user, 0)
    return {'ok': True, 'number': getattr(a, 'number', '') if a is not None and not isinstance(a, dict) else (a or {}).get('number', '')}


def post_count(store, lines, user=None):
    """the counted quantities of the store's warehouse → a stock count posted in Inventory (the differences are adjusted there)"""
    must(store.warehouse_id, f'{store} has no warehouse.')
    rows = [{'product_id': int(x['product']), 'qty': 0, 'counted_qty': Decimal(str(x.get('counted') or 0))} for x in lines if str(x.get('product') or '').isdigit()]
    must(rows, 'Scan the items you counted.')
    r = _hook('ZeoInventory', 'post_doc', kind='count', warehouse_id=store.warehouse_id, lines=rows, reference=f'POS handheld count {store.code}',
              origin_app='pos', origin_ref=store.code, user=user)
    must(r, 'Inventory did not take the count.')
    audit('count', f'Stock count {r.get("number")} of {store} from the handheld ({len(rows)} items).', user, 0)
    return {'ok': True, 'number': r.get('number'), 'value': r.get('value')}



def brand_sales(start, end, store=None):
    qs = Sale.objects.filter(status='done', business_date__gte=start, business_date__lte=end, brand__isnull=False)
    if store:
        qs = qs.filter(store=store)
    return [{'brand': r['brand__name'], 'receipts': r['n'], 'sales': float(r['t'] or 0), 'vat': float(r['v'] or 0)}
            for r in qs.values('brand__name').annotate(n=Count('id'), t=Sum('total'), v=Sum('vat')).order_by('-t')]


def answers_report(start, end, store=None):
    """the answers to the prompts: question, answer, how many sales"""
    qs = Sale.objects.filter(business_date__gte=start, business_date__lte=end).exclude(answers=[])
    if store:
        qs = qs.filter(store=store)
    out = {}
    for s in qs.only('answers'):
        for a in s.answers or []:
            k = (a.get('question') or a.get('code') or '', str(a.get('answer') or '')[:60])
            out[k] = out.get(k, 0) + 1
    return [{'question': q, 'answer': a, 'sales': n} for (q, a), n in sorted(out.items(), key=lambda x: (-x[1]))]
