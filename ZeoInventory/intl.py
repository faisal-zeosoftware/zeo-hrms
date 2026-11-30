"""v1.96.0 international warehouse options (#245): wave, batch and zone picking; cross-docking; RFID (SGTIN-96 tags read by a reader);
demand forecasting into the reorder levels."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from . import services as S
from .models import Bin, PickWave, RfidTag, StockDoc, StockMove

D0 = Decimal(0)


def _must(c, msg, field=None):
    if not c:
        raise S.InvError(msg, field)


def _bin_path(b):
    return (b.zone or '', b.aisle or '', b.rack or '', b.shelf or '', b.code or '') if b is not None else ('~',)


def _where(product, wh):
    """the bins holding the item, fullest first"""
    from django.db.models import Sum
    rows = (StockMove.objects.filter(product=product, warehouse=wh).exclude(bin=None).values('bin').annotate(q=Sum('qty')).filter(q__gt=0).order_by('-q'))
    bins = {b.pk: b for b in Bin.objects.filter(pk__in=[r['bin'] for r in rows])}
    return [(bins[r['bin']], Decimal(r['q'])) for r in rows if r['bin'] in bins]


@transaction.atomic
def make_wave(docs, kind='batch', user=None):
    """one pick list for several draft deliveries of a warehouse: batch adds the same item up (one walk), zone splits the walk by zone, wave keeps each
    order apart in release order; the rows follow the bin path (zone, aisle, rack, shelf)"""
    docs = list(docs)
    _must(docs, 'Choose the deliveries to pick.')
    whs = {d.warehouse_id for d in docs}
    _must(len(whs) == 1, 'The deliveries of one warehouse are picked together.')
    _must(all(d.kind == 'delivery' and d.status == 'draft' for d in docs), 'Only draft deliveries are picked.')
    wh = docs[0].warehouse
    need = defaultdict(lambda: D0)
    by_order = []
    for d in docs:
        for ln in d.lines.select_related('product'):
            need[ln.product_id] += Decimal(ln.qty)
            by_order.append((d, ln))
    rows = []
    if kind == 'wave':
        for d, ln in by_order:
            left = Decimal(ln.qty)
            for b, q in _where(ln.product, wh):
                if left <= 0:
                    break
                take = min(q, left)
                rows.append({'order': d.number or str(d.pk), 'item': str(ln.product), 'product': ln.product_id, 'qty': float(take), 'bin': b.code, 'zone': b.zone or '',
                             'path': list(_bin_path(b))})
                left -= take
            if left > 0:
                rows.append({'order': d.number or str(d.pk), 'item': str(ln.product), 'product': ln.product_id, 'qty': float(left), 'bin': '', 'zone': '', 'path': ['~'],
                             'short': True})
    else:
        from ZeoMasters.models import Product
        prods = {p.pk: p for p in Product.objects.filter(pk__in=list(need))}
        for pid, q_need in need.items():
            left = q_need
            for b, q in _where(prods[pid], wh):
                if left <= 0:
                    break
                take = min(q, left)
                rows.append({'item': str(prods[pid]), 'product': pid, 'qty': float(take), 'bin': b.code, 'zone': b.zone or '', 'path': list(_bin_path(b))})
                left -= take
            if left > 0:
                rows.append({'item': str(prods[pid]), 'product': pid, 'qty': float(left), 'bin': '', 'zone': '', 'path': ['~'], 'short': True})
    rows.sort(key=lambda r: (r['zone'] if kind == 'zone' else '', r['path'], r.get('order', '')))
    w = PickWave.objects.create(warehouse=wh, kind=kind, lines=rows, picker=user, number=_next())
    w.docs.set(docs)
    return w


def _next():
    from .app import app
    return app.next_number('wave', 'WV')


def zones(w):
    out = defaultdict(list)
    for r in w.lines:
        out[r.get('zone') or '(no zone)'].append(r)
    return dict(out)


@transaction.atomic
def confirm_wave(w, user=None, post=True):
    """picked: the bins of the pick list go on the delivery lines (split by bin) and the deliveries are posted"""
    _must(w.status == 'open', 'This wave is picked already.')
    _must(not any(r.get('short') for r in w.lines), 'Some items are short – put them in stock or take those deliveries out of the wave.')
    from .models import StockDocLine
    for d in w.docs.all():
        for ln in list(d.lines.all()):
            if ln.bin_id:
                continue
            left = Decimal(ln.qty)
            first = True
            for b, q in _where(ln.product, d.warehouse):
                if left <= 0:
                    break
                take = min(q, left)
                if first:
                    ln.qty, ln.bin = take, b
                    ln.save(update_fields=['qty', 'bin'])
                    first = False
                else:
                    StockDocLine.objects.create(doc=d, product=ln.product, qty=take, bin=b, lot=ln.lot, serial=ln.serial, uom=ln.uom)
                left -= take
        if post:
            S.post(d, user)
    w.status = 'done' if post else 'picked'
    w.save(update_fields=['status'])
    return w


# ------------------------------------------------------------------ cross-docking
def crossdock_matches(receipt):
    """the waiting (draft) deliveries of the warehouse that the received items can go to straight away"""
    out = []
    for ln in receipt.lines.select_related('product'):
        left = Decimal(ln.qty)
        for d in StockDoc.objects.filter(kind='delivery', status='draft', warehouse=receipt.warehouse, lines__product=ln.product).distinct().order_by('date', 'id'):
            want = sum((Decimal(x.qty) for x in d.lines.filter(product=ln.product)), D0)
            if left <= 0 or want <= 0:
                continue
            take = min(want, left)
            out.append({'delivery': d, 'product': ln.product, 'qty': take})
            left -= take
    return out


@transaction.atomic
def crossdock(receipt, dock_bin, user=None):
    """the received items for waiting deliveries go to the dock bin (no put-away) and those deliveries are picked from there"""
    _must(receipt.status == 'posted', 'Post the receipt first.')
    _must(dock_bin is not None and dock_bin.warehouse_id == receipt.warehouse_id, 'Choose a dock bin of the warehouse.')
    m = crossdock_matches(receipt)
    _must(m, 'No waiting delivery needs these items.')
    tr = StockDoc.objects.create(kind='transfer', date=timezone.localdate(), warehouse=receipt.warehouse, to_warehouse=receipt.warehouse,
                                 reference=f'Cross-dock {receipt.number}', origin_app='inventory', origin_ref=receipt.number)
    from .models import StockDocLine
    rec_bin = {ln.product_id: ln.bin_id for ln in receipt.lines.all()}
    for x in m:
        StockDocLine.objects.create(doc=tr, product=x['product'], qty=x['qty'], bin_id=rec_bin.get(x['product'].pk), to_bin=dock_bin)
    S.post(tr, user)
    for x in m:
        x['delivery'].lines.filter(product=x['product'], bin=None).update(bin=dock_bin)
    return tr, m


# ------------------------------------------------------------------ RFID
SGTIN_PART = {0: (40, 12, 4, 1), 1: (37, 11, 7, 2), 2: (34, 10, 10, 3), 3: (30, 9, 14, 4), 4: (27, 8, 17, 5), 5: (24, 7, 20, 6), 6: (20, 6, 24, 7)}


def decode_sgtin96(epc_hex):
    """an SGTIN-96 EPC (header 0x30) → (company prefix, item reference, serial, GTIN-14) – GS1 EPC Tag Data Standard"""
    v = int(epc_hex, 16)
    bits = f'{v:096b}'
    _must(bits[:8] == '00110000', 'Not an SGTIN-96 tag.')
    part = int(bits[11:14], 2)
    cp_bits, cp_digits, ir_bits, ir_digits = SGTIN_PART[part]
    cp = str(int(bits[14:14 + cp_bits], 2)).zfill(cp_digits)
    ir = str(int(bits[14 + cp_bits:14 + cp_bits + ir_bits], 2)).zfill(ir_digits)
    serial = str(int(bits[58:], 2))
    body = ir[0] + cp + ir[1:]
    s = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(body)))
    gtin = body + str((10 - s % 10) % 10)
    return cp, ir, serial, gtin


def encode_sgtin96(gtin14, serial, partition=5, filter_=1):
    cp_bits, cp_digits, ir_bits, ir_digits = SGTIN_PART[partition]
    g = gtin14[:13]
    cp, ir = g[1:1 + cp_digits], g[0] + g[1 + cp_digits:]
    bits = '00110000' + f'{filter_:03b}' + f'{partition:03b}' + f'{int(cp):0{cp_bits}b}' + f'{int(ir):0{ir_bits}b}' + f'{int(serial):038b}'
    return f'{int(bits, 2):024X}'


def _product_by_gtin(gtin):
    from ZeoMasters.models import Product
    for f in ('barcode', 'gtin', 'code'):
        if f in {x.name for x in Product._meta.get_fields()}:
            p = Product.objects.filter(**{f: gtin}).first() or Product.objects.filter(**{f: gtin.lstrip('0')}).first()
            if p:
                return p
    return None


@transaction.atomic
def read_tags(epcs, reader, warehouse, bin_=None):
    """a reader's read: each tag known (or made from its SGTIN) is seen at the reader's place; → known, new, unknown"""
    now = timezone.now()
    known, new, unknown = [], [], []
    for e in {str(x).strip().upper() for x in epcs if str(x).strip()}:
        t = RfidTag.objects.filter(epc=e).first()
        if t is None:
            try:
                _, _, serial, gtin = decode_sgtin96(e)
            except Exception:   # noqa: BLE001
                unknown.append(e)
                continue
            p = _product_by_gtin(gtin)
            if p is None:
                unknown.append(e)
                continue
            t = RfidTag.objects.create(epc=e, product=p, serial=serial)
            new.append(t)
        else:
            known.append(t)
        t.warehouse, t.bin, t.last_seen, t.last_reader = warehouse, bin_ or t.bin, now, str(reader)[:60]
        t.save(update_fields=['warehouse', 'bin', 'last_seen', 'last_reader'])
    return known, new, unknown


def rfid_count(warehouse, since=None):
    """items counted by RFID tags seen in the warehouse since a moment, against the stock on hand"""
    since = since or timezone.now() - timedelta(hours=24)
    seen = defaultdict(int)
    for t in RfidTag.objects.filter(warehouse=warehouse, last_seen__gte=since).exclude(product=None):
        seen[t.product_id] += 1
    from ZeoMasters.models import Product
    out = []
    for p in Product.objects.filter(pk__in=list(seen)):
        oh = S.on_hand(p, warehouse)
        out.append({'item': str(p), 'tags_seen': seen[p.pk], 'on_hand': float(oh), 'difference': float(Decimal(seen[p.pk]) - Decimal(oh))})
    return out


# ------------------------------------------------------------------ demand forecasting into the reorder levels
def monthly_demand(product, warehouse, months=24, on=None):
    from django.db.models import Sum
    on = on or timezone.localdate()
    first = on.replace(day=1)
    out = []
    for k in range(months, 0, -1):
        y, m = first.year, first.month - k
        while m <= 0:
            m += 12
            y -= 1
        d0 = first.replace(year=y, month=m)
        d1 = (d0 + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        q = StockMove.objects.filter(product=product, warehouse=warehouse, date__gte=d0, date__lte=d1, qty__lt=0,
                                     doc__kind__in=('delivery', 'consumption')).aggregate(s=Sum('qty'))['s'] or D0
        out.append((d0, -Decimal(q)))
    return out


def forecast(history, ahead=3, alpha=0.4, beta=0.2):
    """Holt's linear smoothing with the seasonal index of the month when two years are there → the next months"""
    vals = [float(q) for _, q in history]
    _must(len(vals) >= 3, 'At least three months of history are needed.')
    level, trend = vals[0], vals[1] - vals[0]
    for v in vals[1:]:
        prev = level
        level = alpha * v + (1 - alpha) * (level + trend)
        trend = beta * (level - prev) + (1 - beta) * trend
    idx = [1.0] * 12
    if len(vals) >= 24:
        avg = sum(vals) / len(vals)
        for mth in range(12):
            xs = [vals[i] for i in range(len(vals)) if i % 12 == mth]
            idx[mth] = (sum(xs) / len(xs) / avg) if avg else 1.0
    return [max(0.0, (level + trend * k) * idx[(len(vals) + k - 1) % 12]) for k in range(1, ahead + 1)]


def forecast_reorder(product, warehouse, lead_days=14, service_z=1.65, history=None):
    """the reorder point from the forecast: demand over the lead time + safety stock (z × σ of the monthly demand over the lead time)"""
    import math
    hist = history if history is not None else monthly_demand(product, warehouse)
    fc = forecast(hist, 3)
    daily = fc[0] / 30.0
    vals = [float(q) for _, q in hist]
    mean = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)) if len(vals) > 1 else 0.0
    safety = service_z * sd * math.sqrt(lead_days / 30.0)
    rop = daily * lead_days + safety
    return {'forecast': [round(x, 2) for x in fc], 'daily': round(daily, 3), 'safety_stock': round(safety, 2), 'reorder_point': round(rop, 2),
            'max_level': round(rop + fc[0], 2)}
