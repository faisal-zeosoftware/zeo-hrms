"""ZEO POS phase 4 (v1.97.0) – growth: the promotions engine (% or amount off, fixed price, buy X get Y, mix and match, bundles, bill
discount, happy hour, coupons, members only), loyalty (tiers, points with expiry, vouchers, birthday offers, purchase history at the
till), e-receipts, feedback, several stores (push items, prices and promotions to stores or groups, combined reports), the franchise
royalty and the outside providers (switched off until each provider's interface is confirmed)."""
from datetime import timedelta
from decimal import ROUND_FLOOR, Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from zeo.appkit.engine import today

D0 = Decimal(0)
CENT = Decimal('0.01')


def r2(x):
    from .services import r2 as _r2
    return _r2(x)


def _valid(p, store, at, member, coupon):
    loc = timezone.localtime(at)
    if p.start and loc.date() < p.start or p.end and loc.date() > p.end:
        return False
    if p.days and str(loc.isoweekday()) not in p.days.replace(' ', '').split(','):
        return False
    if p.time_from and p.time_to and not (p.time_from <= loc.time() <= p.time_to):
        return False
    if p.max_uses and p.used >= p.max_uses:
        return False
    if p.stores.exists() or p.groups.exists():
        if not (p.stores.filter(pk=store.pk).exists() or p.groups.filter(stores=store).exists()):
            return False
    if p.members_only and member is None:
        return False
    if p.tier_id and (member is None or member.tier_id != p.tier_id):
        return False
    if p.kind == 'coupon' or p.coupon:
        return bool(coupon) and coupon.strip().upper() == (p.coupon or p.code).upper()
    return True


def _applies(p, product_id, cat_id, cache):
    k = p.pk
    if k not in cache:
        cache[k] = (set(p.products.values_list('id', flat=True)), set(p.categories.values_list('id', flat=True)))
    prods, cats = cache[k]
    if not prods and not cats:
        return True
    return product_id in prods or (cat_id and cat_id in cats)


def apply_promotions(lines, store, at=None, member=None, coupon=''):
    """lines [{product, qty, price, category}] → the same lines with {discount, promo} and the bill-level promotions; the best (priority)
    promotion wins on a line unless both stack"""
    from .models import Promotion
    at = at or timezone.now()
    promos = [p for p in Promotion.objects.filter(is_active=True, next_order=False).prefetch_related('stores', 'groups') if _valid(p, store, at, member, coupon)]   # v1.99.0 a next-visit coupon is not a discount today
    cache = {}
    out = [dict(x, discount=D0, promo='') for x in lines]
    for x in out:
        x['_gross'] = r2(Decimal(str(x['price'])) * Decimal(str(x['qty'])))
    for p in sorted(promos, key=lambda p: p.priority):
        idx = [i for i, x in enumerate(out) if _applies(p, x.get('product'), x.get('category'), cache) and Decimal(str(x['qty'])) > 0
               and (not out[i]['promo'] or p.stackable)]
        if not idx:
            continue
        if p.kind in ('percent', 'coupon') and p.value:
            for i in idx:
                out[i]['discount'] += r2(out[i]['_gross'] * p.value / 100)
                out[i]['promo'] = p.code
        elif p.kind == 'amount':
            for i in idx:
                out[i]['discount'] += min(out[i]['_gross'], r2(p.value * Decimal(str(out[i]['qty']))))
                out[i]['promo'] = p.code
        elif p.kind == 'price':
            for i in idx:
                d = out[i]['_gross'] - r2(p.value * Decimal(str(out[i]['qty'])))
                if d > 0:
                    out[i]['discount'] += d
                    out[i]['promo'] = p.code
        elif p.kind == 'bxgy' and p.buy_qty and p.get_qty:
            units = []
            for i in idx:
                units += [(Decimal(str(out[i]['price'])), i)] * int(Decimal(str(out[i]['qty'])))
            per = int(p.buy_qty + p.get_qty)
            free = (len(units) // per) * int(p.get_qty)
            for price, i in sorted(units)[:free]:   # the cheapest units are the free ones
                out[i]['discount'] += r2(price * p.get_pct / 100)
                out[i]['promo'] = p.code
        elif p.kind in ('mix', 'bundle') and p.buy_qty and p.value:
            units = []
            for i in idx:
                units += [(Decimal(str(out[i]['price'])), i)] * int(Decimal(str(out[i]['qty'])))
            n = int(p.buy_qty)
            sets = len(units) // n
            if sets:
                taken = sorted(units, reverse=True)[:sets * n]
                normal = sum((u[0] for u in taken), D0)
                save = normal - p.value * sets
                if save > 0:
                    for price, i in taken:
                        share = r2(save * price / normal)
                        out[i]['discount'] += share
                        out[i]['promo'] = p.code
    bill = []
    total = sum((x['_gross'] - x['discount'] for x in out), D0)
    for p in promos:
        if p.kind == 'bill' and total >= p.min_amount and p.value:
            amt = r2(total * p.value / 100)
            for x in out:
                share = r2(amt * (x['_gross'] - x['discount']) / total) if total else D0
                x['discount'] += share
                x['promo'] = x['promo'] or p.code
            bill.append({'code': p.code, 'name': p.name, 'amount': float(amt)})
            break
    if member and member.tier_id and member.tier.discount_pct:
        for x in out:
            if not x['promo']:
                x['discount'] += r2(x['_gross'] * member.tier.discount_pct / 100)
                x['promo'] = f'MEMBER-{member.tier.code}'
    for x in out:
        x['discount'] = float(min(x['discount'], x['_gross']))
        del x['_gross']
    return {'lines': out, 'bill': bill, 'applied': sorted({x['promo'] for x in out if x['promo']})}


def promo_ok(code):
    from .models import Promotion
    if not code:
        return True
    if code.startswith('MEMBER-'):
        return True
    return Promotion.objects.filter(code=code, is_active=True).exists()


# ------------------------------------------------------------------ loyalty
def member_of(customer):
    if customer is None:
        return None
    try:
        return customer.pos_member if customer.pos_member.is_active else None
    except Exception:   # noqa: BLE001
        return None


def tier_for(spend):
    from .models import LoyaltyTier
    return LoyaltyTier.objects.filter(is_active=True, from_spend__lte=spend).order_by('-from_spend').first()


@transaction.atomic
def earn(sale):
    """points on a finished sale (net of VAT); a return takes the points back; the tier follows the spend of the last 12 months"""
    from .models import PointsMove
    m = member_of(sale.customer)
    if m is None or sale.status != 'done' or PointsMove.objects.filter(sale=sale, kind__in=('earn',)).exists():
        return 0
    tier = m.tier or tier_for(m.spend_12m)
    rate = tier.points_per_aed if tier else Decimal(1)
    pts = int((sale.subtotal * rate).to_integral_value(rounding=ROUND_FLOOR)) if sale.subtotal > 0 else -int((-sale.subtotal * rate).to_integral_value(rounding=ROUND_FLOOR))
    if pts:
        PointsMove.objects.create(member=m, sale=sale, points=pts, kind='earn', expires=today() + timedelta(days=365))
        m.points += pts
    since = today() - timedelta(days=365)
    from .models import Sale
    m.spend_12m = Sale.objects.filter(customer=m.customer, status='done', business_date__gte=since).aggregate(v=Sum('subtotal'))['v'] or D0
    m.tier = tier_for(m.spend_12m) or m.tier
    m.save(update_fields=['points', 'spend_12m', 'tier'])
    sale.loyalty_earned = pts
    sale.save(update_fields=['loyalty_earned'])
    return pts


POINT_VALUE = Decimal('0.01')   # 100 points = 1 AED (POS › Loyalty tiers)


@transaction.atomic
def redeem(member, points, sale):
    from .models import PointsMove
    from .services import must
    must(member is not None, 'The customer is not a loyalty member.')
    member.refresh_from_db()
    must(points > 0 and member.points >= points, f'{member.points} points available.')
    PointsMove.objects.create(member=member, sale=sale, points=-points, kind='redeem')
    member.points -= points
    member.save(update_fields=['points'])
    sale.loyalty_used += points
    sale.save(update_fields=['loyalty_used'])
    return r2(Decimal(points) * POINT_VALUE)


def expire_points():
    from .models import LoyaltyMember, PointsMove
    n = 0
    for mv in PointsMove.objects.filter(kind__in=('earn', 'bonus'), expires__lt=today(), points__gt=0):
        if PointsMove.objects.filter(member=mv.member, kind='expire', note=f'#{mv.pk}').exists():
            continue
        used = -(PointsMove.objects.filter(member=mv.member, kind='redeem', at__gte=mv.at).aggregate(v=Sum('points'))['v'] or 0)
        left = max(0, mv.points - used)
        m = LoyaltyMember.objects.get(pk=mv.member_id)
        left = min(left, m.points)
        if left:
            PointsMove.objects.create(member=m, points=-left, kind='expire', note=f'#{mv.pk}')
            m.points -= left
            m.save(update_fields=['points'])
            n += 1
    return n


def birthday_offers():
    """members with a birthday today get the tier's birthday points and a voucher"""
    from .models import LoyaltyMember, PointsMove, Voucher
    t = today()
    n = 0
    for m in LoyaltyMember.objects.filter(is_active=True, birthday__month=t.month, birthday__day=t.day).select_related('tier'):
        if PointsMove.objects.filter(member=m, kind='bonus', note=f'birthday {t.year}').exists():
            continue
        pts = m.tier.birthday_points if m.tier_id else 0
        if pts:
            PointsMove.objects.create(member=m, points=pts, kind='bonus', note=f'birthday {t.year}', expires=t + timedelta(days=60))
            m.points += pts
            m.save(update_fields=['points'])
        Voucher.objects.get_or_create(code=f'BD{t:%y}{m.pk:06d}', defaults={'member': m, 'percent': 10, 'expires': t + timedelta(days=30), 'reason': 'birthday'})
        n += 1
    return n


def history(customer, limit=10):
    from .models import Sale
    return [{'number': s.number, 'date': s.business_date.isoformat(), 'store': s.store.code, 'total': float(s.total), 'items': s.lines.count()}
            for s in Sale.objects.filter(customer=customer, status='done').select_related('store').order_by('-at', '-pk')[:limit]]


def e_receipt_link(sale):
    """the WhatsApp link with the receipt text – opened by the cashier (the WhatsApp provider sends it by itself once confirmed)"""
    from urllib.parse import quote
    ph = ''.join(c for c in (sale.customer_phone or '') if c.isdigit())
    if not ph:
        return ''
    if ph.startswith('0'):
        ph = '971' + ph[1:]
    lines = '\n'.join(f'{ln.name} × {ln.qty.normalize():f} = {ln.total:,.2f}' for ln in sale.lines.all()[:25])
    text = f'Receipt {sale.number} – {sale.store.name}\n{lines}\nTotal {sale.total:,.2f} AED (VAT {sale.vat:,.2f})\nThank you!'
    return f'https://wa.me/{ph}?text={quote(text)}'


# ------------------------------------------------------------------ several stores
@transaction.atomic
def push_prices(stores, products, price=None, pct=None, until=None):
    """a price (or a % change) for items in stores or a group: kept as the store's markdown price"""
    from .models import StoreItem
    from .services import must, store_price
    must(price is not None or pct is not None, 'Enter the new price or the % change.')
    n = 0
    for s in stores:
        for p in products:
            si, _ = StoreItem.objects.get_or_create(store=s, product=p)
            base = store_price(p, s) if si.markdown_price is None else si.markdown_price
            si.markdown_price = r2(price) if price is not None else r2(base * (1 + Decimal(str(pct)) / 100))
            si.markdown_until = until
            si.save()
            n += 1
    return n


def combined(start, end, group=None):
    from .models import Sale, StoreGroup
    qs = Sale.objects.filter(status='done', business_date__gte=start, business_date__lte=end)
    if group:
        g = StoreGroup.objects.get(pk=group) if not isinstance(group, StoreGroup) else group
        qs = qs.filter(store__in=g.stores.all())
    rows = {}
    for s in qs.select_related('store'):
        r = rows.setdefault(s.store_id, {'store': str(s.store), 'bills': 0, 'net': D0, 'vat': D0, 'total': D0})
        r['bills'] += 1 if s.kind == 'sale' else 0
        r['net'] += s.subtotal
        r['vat'] += s.vat
        r['total'] += s.total
    return [{k: float(v) if isinstance(v, Decimal) else v for k, v in r.items()} for r in rows.values()]


@transaction.atomic
def royalty(group, month, user=None):
    from .models import Royalty, Sale
    from .services import _hook, app, must
    must(group.franchise and group.franchisee_id, f'{group} is not a franchise with a franchisee.')
    start = month.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    net = Sale.objects.filter(status='done', store__in=group.stores.all(), business_date__gte=start, business_date__lt=end).aggregate(v=Sum('subtotal'))['v'] or D0
    ry, _ = Royalty.objects.get_or_create(group=group, month=start, defaults={'number': app().next_number('royalty', 'RY')})
    must(ry.status == 'draft', f'{ry.number} is invoiced already.')
    ry.net_sales, ry.royalty, ry.marketing = net, r2(net * group.royalty_pct / 100), r2(net * group.marketing_pct / 100)
    lines = [x for x in ({'description': f'Royalty {group.royalty_pct}% of {net:,.2f} – {start:%m/%Y}', 'qty': 1, 'price': float(ry.royalty), 'tax_code': 'SR'},
                         {'description': f'Marketing fee {group.marketing_pct}% – {start:%m/%Y}', 'qty': 1, 'price': float(ry.marketing), 'tax_code': 'SR'}) if x['price']]
    if lines:
        r = _hook('ZeoLedger', 'make_doc', kind='invoice', partner_id=group.franchisee_id, date=end - timedelta(days=1), lines=lines, reference=ry.number,
                  source='pos', source_ref=ry.number, user=user)
        if r:
            ry.invoice_ref, ry.status = r['number'], 'invoiced'
    ry.save()
    return ry


# ------------------------------------------------------------------ outside providers
PROVIDERS = (('terminal', 'network-terminal', 'Card terminal (network)'), ('bnpl', 'tabby', 'Tabby'), ('bnpl', 'tamara', 'Tamara'),
             ('delivery', 'talabat', 'Talabat'), ('delivery', 'deliveroo', 'Deliveroo'), ('delivery', 'careem', 'Careem'), ('delivery', 'noon', 'Noon Food'),
             ('shop', 'shopify', 'Shopify'), ('shop', 'woocommerce', 'WooCommerce'), ('tourist', 'planet', 'Tourist VAT refund (Planet)'),
             ('message', 'whatsapp', 'WhatsApp Business'))


def seed_providers():
    from .models import Provider
    for kind, code, name in PROVIDERS:
        Provider.objects.get_or_create(code=code, defaults={'kind': kind, 'name': name, 'switched_on': False, 'confirmed': False,
                                                            'note': "Switched off: the provider's interface and the company's contract are confirmed before it is switched on."})


def provider_ready(code):
    from .models import Provider
    p = Provider.objects.filter(code=code).first()
    return bool(p and p.switched_on and p.confirmed and p.settings_ref)


def delivery_order(provider_code, payload, store, register, user=None):
    """an order from a delivery app (or the online shop) → a customer order at the store, with the app's own payment method; refused while
    the provider is not confirmed"""
    from .models import Cashier, Provider
    from .services import must, save_sale
    p = Provider.objects.filter(code=provider_code).first()
    must(p is not None and p.switched_on and p.confirmed, f'{provider_code} is switched off until its interface is confirmed.')
    must(p.pay_method_id, f'{p.name} has no payment method.')
    c = Cashier.objects.filter(user=user).first() if user else None
    must(c is not None, 'The user has no cashier record.')
    data = {'uuid': f'{provider_code}:{payload.get("id")}', 'source': provider_code[:12], 'source_ref': str(payload.get('id'))[:60], 'service': 'delivery',
            'customer_name': payload.get('customer', ''), 'customer_phone': payload.get('phone', ''), 'deliver_to': payload.get('address', ''),
            'lines': payload.get('lines') or [], 'payments': [{'method': p.pay_method_id, 'amount': payload.get('total')}]}
    return save_sale(data, register, c, user)
