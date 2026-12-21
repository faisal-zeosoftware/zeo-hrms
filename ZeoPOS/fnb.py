"""ZEO POS phase 3 (v1.96.0) – food and beverage: the floor plan and table status, dine-in / takeaway / delivery, covers and courses,
modifiers and combos, kitchen tickets routed to the stations (printer or screen) with bump and cooking times, split / merge / transfer
of bills and tables, service charge, recipes that take the ingredients out of stock (the Manufacturing BOM), wastage, drivers,
QR self-ordering at the table."""
import secrets
from decimal import Decimal
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from zeo.appkit.engine import today

D0 = Decimal(0)


def recipe_of(product):
    """[(ingredient id, qty per one)] of a menu item that is not stocked itself: its default, active Manufacturing BOM"""
    if product is None or getattr(product, 'track_stock', False):
        return []
    out = []
    try:
        from ZeoMfg.models import Bom
        b = Bom.objects.filter(product=product, is_active=True, is_default=True).order_by('id').first()
        if b and b.qty:
            out = [(ln.component_id, ln.qty / b.qty * (1 + Decimal(ln.scrap or 0) / 100)) for ln in b.lines.all()]
    except Exception:   # noqa: BLE001
        out = []
    return out


def station_for(product, store):
    """the first station of an item (kept for the reports); stations_for gives every station the item goes to"""
    xs = stations_for(product, store)
    return xs[0] if xs else None


def stations_for(product, store):
    """v1.98.0 category-wise KOT and KDS: every station whose categories hold the item's category (else the stations without categories),
    and the expo / pass stations that get every item"""
    from django.db.models import Q
    from .models import Station
    act = Station.objects.filter(store=store, is_active=True).order_by('code')
    own = []
    if product is not None:
        pc = list(product.pos_categories.values_list('pk', flat=True))   # v1.98.0 POS categories as well as the item category
        q = Q(pos_categories__in=pc) if pc else Q(pk__in=[])
        if product.category_id:
            q |= Q(categories=product.category_id)
        own = list(act.filter(all_items=False).filter(q).distinct())
    if not own:
        own = list(act.filter(all_items=False, categories__isnull=True, pos_categories__isnull=True))
    if not own and product is None:
        own = list(act.filter(all_items=False)[:1])
    out, seen = [], set()
    for st in own + list(act.filter(all_items=True)):
        if st.pk not in seen:
            seen.add(st.pk)
            out.append(st)
    return out


def _tline(ln, qty=None):
    p = ln.product if ln.product_id else None
    return {'line': ln.pk, 'name': ln.name, 'name_ar': (p.arabic_name if p else '') or '', 'qty': float(qty if qty is not None else ln.qty),
            'mods': [m.get('name') for m in ln.modifiers or [] if isinstance(m, dict)],
            'mods_default': [m.get('name') for m in ln.modifiers or [] if isinstance(m, dict) and m.get('default')],
            'note': ln.note, 'seat': ln.seat, 'cat': (p.category.name if p and p.category_id else ''), 'course': ln.course or 1}


@transaction.atomic
def send_to_kitchen(sale, course=None, at=None):
    """the lines not yet sent go to their stations (category-wise), one ticket per station and course. v1.107.2 `at`: the time the order
    was taken (a paid sale sent after payment) – a sale rung up earlier (offline, synced later) gets its ticket at its own time, served"""
    from .models import KitchenTicket
    groups = {}
    for ln in sale.lines.select_related('product').filter(kitchen_status=''):
        if course is not None and ln.course and ln.course != course:
            continue
        sts = stations_for(ln.product, sale.store)
        for st in sts:
            groups.setdefault((st.pk, ln.course or 1), (st, []))[1].append(ln)
        if sts:
            ln.kitchen_status = 'sent'
            ln.save(update_fields=['kitchen_status'])
    made = []
    now = timezone.now()
    past = bool(at and at < now - timedelta(hours=2))   # v1.107.2 an order of hours ago is not put on the kitchen screen now
    if past:
        now = at
    for (sid, crs), (st, lines) in groups.items():
        made.append(KitchenTicket.objects.create(sale=sale, station=st, course=crs, sent_at=now, lines=[_tline(ln) for ln in lines],
                                                 status='new' if st.screen and not past else 'served',
                                                 **({'ready_at': now + timedelta(minutes=st.target_minutes or 12)} if past else {}),
                                                 fire_at=sale.scheduled_at - timedelta(minutes=st.target_minutes or 0) if sale.scheduled_at else None))
    if sale.table_id and made:
        sale.table.status = 'ordered'
        sale.table.save(update_fields=['status'])
    return made


def _sent_key(ln):
    return (ln.product_id, ln.name, tuple(sorted(str(m.get('name')) for m in ln.modifiers or [] if isinstance(m, dict))), ln.note or '', ln.seat or 0)


def sent_snapshot(sale):
    """the lines already in the kitchen before a parked bill is saved again"""
    snap = {}
    for ln in sale.lines.select_related('product').filter(kitchen_status='sent'):
        k = _sent_key(ln)
        x = snap.setdefault(k, {'qty': 0.0, 'line': ln, 'course': ln.course or 1})
        x['qty'] += float(ln.qty)
    return snap


@transaction.atomic
def cancel_to_kitchen(sale, before, after=None):
    """v1.98.0 a CANCEL KOT to the stations of the items taken off (or reduced) after they went to the kitchen"""
    from .models import KitchenTicket
    after = after if after is not None else {}
    groups = {}
    for k, x in before.items():
        gone = x['qty'] - (after.get(k, {}).get('qty') or 0.0)
        if gone <= 0.0001:
            continue
        ln = x['line']
        for st in stations_for(ln.product if ln.product_id else None, sale.store):
            groups.setdefault((st.pk, x['course']), (st, []))[1].append(_tline(ln, -gone))
    now = timezone.now()
    made = [KitchenTicket.objects.create(sale=sale, station=st, course=crs, sent_at=now, lines=lines, kind='cancel', status='new' if st.screen else 'served')
            for (sid, crs), (st, lines) in groups.items()]
    return made


def ticket_print_data(t):
    from .services import settings
    s = t.sale
    st = settings()
    lines = list(t.lines or [])
    if st.kot_sort == 'category':
        lines.sort(key=lambda x: (x.get('cat') or '', x.get('name') or ''))
    elif st.kot_sort == 'course':
        lines.sort(key=lambda x: x.get('course') or 1)
    if not st.kot_default_mods:
        lines = [dict(x, mods=[m for m in x.get('mods') or [] if m not in (x.get('mods_default') or [])]) for x in lines]
    return {'language': st.kot_language, 'call_no': s.call_no, 'brand': str(s.brand) if s.brand_id else '', 'tags': s.tags or [],
            'scheduled': timezone.localtime(s.scheduled_at).strftime('%H:%M') if s.scheduled_at else '', 'id': t.pk, 'kind': t.kind, 'station': t.station.name, 'station_code': t.station.code, 'route': t.station.printer_route,
            'address': t.station.printer_address, 'paper': t.station.paper_mm, 'copies': t.station.copies, 'course': t.course,
            'number': s.number, 'table': str(s.table) if s.table_id else '', 'service': s.get_service_display() if hasattr(s, 'get_service_display') else '',
            'covers': getattr(s, 'covers', 0) or 0, 'waiter': str(s.cashier) if s.cashier_id else '', 'at': timezone.localtime(t.sent_at).strftime('%d-%m-%Y %H:%M'),
            'lines': lines, 'note': getattr(s, 'note', '') or ''}


@transaction.atomic
def claim_kots(store, device=''):
    """v1.98.0 the KOTs still to print for the stations with a printer; claimed at once so two devices never print the same ticket"""
    from .models import KitchenTicket
    qs = (KitchenTicket.objects.select_for_update(skip_locked=True, of=('self',)).select_related('sale', 'sale__table', 'sale__cashier', 'station')
          .filter(station__store=store, printed_at__isnull=True, print_tries__lt=5).exclude(station__printer_route='')
          .filter(Q(fire_at__isnull=True) | Q(fire_at__lte=timezone.now()))
          .filter(sent_at__gte=timezone.now() - timedelta(hours=12)).order_by('sent_at', 'pk')[:30])
    out = []
    now = timezone.now()
    for t in qs:
        t.printed_at, t.print_tries = now, t.print_tries + 1
        t.save(update_fields=['printed_at', 'print_tries'])
        out.append(ticket_print_data(t))
    return out


def unclaim_kots(ids):
    """a KOT the device could not print goes back to the queue (another device or the next try prints it; the kitchen screen has it anyway)"""
    from .models import KitchenTicket
    return KitchenTicket.objects.filter(pk__in=[int(i) for i in ids or [] if str(i).isdigit()]).update(printed_at=None)


def bump(ticket, who=''):
    order = ['new', 'cooking', 'ready', 'served']
    i = order.index(ticket.status) if ticket.status in order else 3
    ticket.status = order[min(i + 1, 3)]
    if ticket.status == 'ready':
        ticket.ready_at = timezone.now()
    ticket.bumped_by = who[:60]
    ticket.save(update_fields=['status', 'ready_at', 'bumped_by'])
    return ticket


def kds(station):
    from .models import KitchenTicket
    now = timezone.now()
    out = []
    for t in (KitchenTicket.objects.filter(station=station, status__in=('new', 'cooking', 'ready')).filter(Q(fire_at__isnull=True) | Q(fire_at__lte=now))
              .select_related('sale', 'sale__table').order_by('sent_at')):
        mins = int((now - (t.fire_at or t.sent_at)).total_seconds() // 60)
        out.append({'id': t.pk, 'bill': t.sale.number, 'call_no': t.sale.call_no, 'tags': t.sale.tags or [], 'brand': str(t.sale.brand) if t.sale.brand_id else '',
                    'scheduled': timezone.localtime(t.sale.scheduled_at).strftime('%H:%M') if t.sale.scheduled_at else '', 'table': t.sale.table.code if t.sale.table_id else '', 'service': t.sale.get_service_display(),
                    'course': t.course, 'status': t.status, 'minutes': mins, 'late': mins > station.target_minutes and t.kind == 'order', 'lines': t.lines,
                    'kind': t.kind})
    return out


def board(store):
    """v1.98.0 the pickup screen for customers: order numbers being prepared and ready to collect (the last two hours)"""
    from .models import KitchenTicket
    since = timezone.now() - timedelta(hours=2)
    per = {}
    for t in KitchenTicket.objects.filter(station__store=store, sent_at__gte=since, kind='order').exclude(status='void').select_related('sale'):
        if t.sale.table_id or t.sale.status == 'void':
            continue
        x = per.setdefault(t.sale_id, {'no': t.sale.call_no or t.sale.number[-3:], 'states': set(), 'at': t.sent_at})
        x['states'].add(t.status)
    prep, ready = [], []
    for x in sorted(per.values(), key=lambda v: v['at']):
        if x['states'] <= {'served'}:
            continue
        (ready if x['states'] <= {'ready', 'served'} else prep).append(str(x['no']))
    return {'store': store.name, 'store_ar': store.name_ar, 'preparing': prep[-30:], 'ready': ready[-30:]}


def kitchen_times(start, end, store=None):
    from .models import KitchenTicket
    qs = KitchenTicket.objects.filter(sent_at__date__gte=start, sent_at__date__lte=end, ready_at__isnull=False, kind='order')
    if store:
        qs = qs.filter(station__store=store)
    rows = {}
    for t in qs.select_related('station'):
        r = rows.setdefault(t.station.name, {'station': t.station.name, 'tickets': 0, 'minutes': 0.0, 'late': 0, 'target': t.station.target_minutes})
        m = (t.ready_at - t.sent_at).total_seconds() / 60
        r['tickets'] += 1
        r['minutes'] += m
        r['late'] += 1 if m > t.station.target_minutes else 0
    for r in rows.values():
        r['average'] = round(r['minutes'] / r['tickets'], 1) if r['tickets'] else 0
        del r['minutes']
    return list(rows.values())


def table_turnover(start, end, store=None):
    from .models import Sale
    qs = Sale.objects.filter(status='done', service='dine_in', business_date__gte=start, business_date__lte=end, table__isnull=False)
    if store:
        qs = qs.filter(store=store)
    rows = {}
    for s in qs.select_related('table'):
        r = rows.setdefault(s.table.code, {'table': s.table.code, 'bills': 0, 'covers': 0, 'sales': 0.0})
        r['bills'] += 1
        r['covers'] += s.covers
        r['sales'] += float(s.total)
    for r in rows.values():
        r['per_cover'] = round(r['sales'] / r['covers'], 2) if r['covers'] else 0
        r['sales'] = round(r['sales'], 2)
    return sorted(rows.values(), key=lambda r: -r['bills'])


def menu_categories(store=None):
    """the item categories that go to a kitchen station (the menu)"""
    from .models import Station
    qs = Station.objects.filter(is_active=True)
    if store:
        qs = qs.filter(store=store)
    return set(qs.values_list('categories', flat=True)) - {None}


def menu_filter(store=None):
    """v1.98.0 (item categories, POS categories) of the menu; None when a station takes everything (no categories at all)"""
    from .models import Station
    qs = Station.objects.filter(is_active=True, all_items=False)
    if store:
        qs = qs.filter(store=store)
    if not qs.exists() or qs.filter(categories__isnull=True, pos_categories__isnull=True).exists():
        return None
    return set(qs.values_list('categories', flat=True)) - {None}, set(qs.values_list('pos_categories', flat=True)) - {None}


def menu_engineering(start, end, store=None):
    """popularity × margin: stars (popular, profitable), plough-horses (popular, low margin), puzzles (profitable, not popular), dogs"""
    from .services import sales_report
    rows = sales_report(start, end, store, group='item')
    menu = menu_categories(store)
    if menu:
        from ZeoMasters.models import Product
        names = set(Product.objects.filter(category__in=menu).values_list('name', flat=True))
        rows = [r for r in rows if r['key'] in names]
    if not rows:
        return []
    avg_qty = sum(r['qty'] for r in rows) / len(rows)
    avg_m = sum(r['margin'] for r in rows) / max(1, sum(r['qty'] for r in rows))
    for r in rows:
        unit_m = r['margin'] / r['qty'] if r['qty'] else 0
        pop = r['qty'] >= avg_qty * 0.7
        prof = unit_m >= avg_m
        r['class'] = 'Star' if pop and prof else 'Plough-horse' if pop else 'Puzzle' if prof else 'Dog'
        r['unit_margin'] = round(unit_m, 2)
    return rows


@transaction.atomic
def split_bill(sale, line_ids, register, cashier):
    """the chosen lines move to a new bill of the same table (split by item / seat)"""
    import uuid
    from .models import Sale
    from .services import _totals, must, next_receipt
    must(sale.status == 'parked', 'Only an open bill is split.')
    lines = list(sale.lines.filter(pk__in=line_ids))
    must(lines and len(lines) < sale.lines.count(), 'Choose some of the items, not all.')
    new = Sale.objects.create(client_uuid=str(uuid.uuid4()), register=register, store=sale.store, shift=sale.shift, cashier=cashier, at=timezone.now(),
                              business_date=sale.business_date, status='parked', service=sale.service, table=sale.table, covers=0, waiter=sale.waiter,
                              number=next_receipt(register))
    for ln in lines:
        ln.sale = new
        ln.save(update_fields=['sale'])
    for s in (sale, new):
        _totals(s, list(s.lines.all()))
        s.save()
    return new


@transaction.atomic
def split_even(sale, parts, register, cashier):
    """the bill split in N equal parts: N bills, each with the same lines at 1/N quantity"""
    import uuid
    from .models import Sale, SaleLine
    from .services import _totals, must, next_receipt, r2
    n = int(parts or 0)
    must(sale.status == 'parked' and 2 <= n <= 20, 'Split an open bill in 2 to 20 parts.')
    made = []
    src = list(sale.lines.all())
    for i in range(n - 1):
        new = Sale.objects.create(client_uuid=str(uuid.uuid4()), register=register, store=sale.store, shift=sale.shift, cashier=cashier, at=timezone.now(),
                                  business_date=sale.business_date, status='parked', service=sale.service, table=sale.table, waiter=sale.waiter, number=next_receipt(register))
        for ln in src:
            SaleLine.objects.create(sale=new, product=ln.product, name=ln.name, qty=ln.qty / n, price=ln.price, list_price=ln.list_price, tax=ln.tax, tax_rate=ln.tax_rate,
                                    net=r2(ln.net / n), vat=r2(ln.vat / n), total=r2(ln.net / n) + r2(ln.vat / n), discount=r2(ln.discount / n), cost=r2(ln.cost / n),
                                    modifiers=ln.modifiers, kitchen_status=ln.kitchen_status)
        _totals(new, list(new.lines.all()))
        new.save()
        made.append(new)
    for ln in src:   # the first bill keeps the rest (so the parts add up to the bill)
        part = list(SaleLine.objects.filter(sale__in=made, product=ln.product, name=ln.name))
        ln.qty = ln.qty - sum((p.qty for p in part), D0)
        ln.net = ln.net - sum((p.net for p in part), D0)
        ln.vat = ln.vat - sum((p.vat for p in part), D0)
        ln.total = ln.net + ln.vat
        ln.discount = ln.discount - sum((p.discount for p in part), D0)
        ln.cost = ln.cost - sum((p.cost for p in part), D0)
        ln.save()
    _totals(sale, list(sale.lines.all()))
    sale.save()
    return [sale] + made


@transaction.atomic
def merge_bills(target, others):
    from .services import _totals, must
    must(target.status == 'parked', 'Only open bills are merged.')
    for o in others:
        must(o.status == 'parked' and o.pk != target.pk, f'{o.number} is not an open bill.')
        o.lines.update(sale=target)
        target.covers += o.covers
        o.status = 'void'
        o.note = f'Merged into {target.number}'
        o.save(update_fields=['status', 'note'])
    _totals(target, list(target.lines.all()))
    target.save()
    return target


@transaction.atomic
def move_table(sale, table):
    from .services import must
    must(sale.status == 'parked', 'Only an open bill moves.')
    old = sale.table
    sale.table = table
    sale.save(update_fields=['table'])
    table.status, table.seated_at = old.status if old else 'seated', old.seated_at if old else timezone.now()
    table.save(update_fields=['status', 'seated_at'])
    if old and not old.bills.filter(status='parked').exists():
        old.status, old.seated_at = 'dirty', None
        old.save(update_fields=['status', 'seated_at'])
    return sale


def floor_plan(store):
    from .models import Floor
    now = timezone.now()
    out = []
    for f in Floor.objects.filter(store=store, is_active=True).prefetch_related('tables'):
        ts = []
        for t in f.tables.filter(is_active=True).select_related('linked_to'):
            b = t.bills.filter(status='parked').order_by('at')
            tot = sum((x.total for x in b), D0)
            ts.append({'id': t.pk, 'code': t.code, 'seats': t.seats, 'shape': t.shape, 'x': t.x, 'y': t.y, 'status': t.status, 'bills': [x.pk for x in b],
                       'total': float(tot), 'minutes': int((now - t.seated_at).total_seconds() // 60) if t.seated_at else 0,
                       'covers': sum(x.covers for x in b),
                       'linked_to': t.linked_to_id, 'linked_code': t.linked_to.code if t.linked_to_id else ''})   # v1.99.0 joined tables
        out.append({'id': f.pk, 'name': f.name, 'name_ar': f.name_ar, 'tables': ts})
    return out


def qr_token(table):
    if not table.qr_token:
        table.qr_token = secrets.token_urlsafe(16)[:32]
        table.save(update_fields=['qr_token'])
    return table.qr_token


@transaction.atomic
def post_wastage(w, user=None):
    from .services import _hook, must
    must(w.status == 'draft', 'This wastage is posted already.')
    must(w.store.warehouse_id, f'{w.store} has no warehouse.')
    lines = []
    for x in w.lines or []:
        from ZeoMasters.models import Product
        p = Product.objects.filter(pk=x.get('product')).first()
        if p is None:
            continue
        rec = recipe_of(p)
        if rec:
            lines += [{'product_id': pid, 'qty': float(Decimal(str(x.get('qty') or 0)) * q)} for pid, q in rec]
        else:
            lines.append({'product_id': p.pk, 'qty': float(x.get('qty') or 0)})
    must(lines, 'Add the items wasted.')
    try:
        r = _hook('ZeoInventory', 'post_doc', kind='scrap', warehouse_id=w.store.warehouse_id, lines=lines, date=w.date, reference=w.number, origin_app='ZeoPOS',
                  origin_ref=w.number, user=user)
    except Exception as e:   # noqa: BLE001 Inventory's own message (not enough stock, period closed …)
        from .services import POSError
        raise POSError(getattr(e, 'message', None) or str(e))
    w.status, w.stock_ref = 'posted', (r or {}).get('number', '')
    w.save(update_fields=['status', 'stock_ref'])
    return w
