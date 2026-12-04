"""v1.96.0 international sales options (#246): configure-price-quote (CPQ), loyalty points, gift cards, marketplaces (Amazon Selling Partner API,
other marketplaces by their order file). The full POS is a separate app (not in this release)."""
import csv
import io
import json
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models import Configurator, GiftCard, GiftCardUse, LoyaltyAccount, LoyaltyEntry, LoyaltyProgram, Order, OrderLine, WebOrderLink

D0 = Decimal(0)


class SalesIntlError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(c, msg, field=None):
    if not c:
        raise SalesIntlError(msg, field)


def r2(x):
    """v1.106.13 half-up and the company currency's decimals, as the rest of Sales (half-even before)"""
    from zeo.money import rmoney
    return rmoney(x)


def _line(order, **kw):
    """a line priced like any other (its own price kept; the net and the VAT worked out)"""
    from . import services as S
    ln = OrderLine(order=order, **kw)
    S.price_line(ln)
    ln.save()
    return ln


# ------------------------------------------------------------------ configure, price, quote
def check_config(cfg, picks):
    """the choices against the options and the rules → (price, [problems], description, sku parts)"""
    problems, price, desc, skus = [], Decimal(cfg.base_price), [], []
    opts = {o['code']: o for o in cfg.options or []}
    for code, o in opts.items():
        v = picks.get(code)
        if v in (None, ''):
            if o.get('required'):
                problems.append(f'Choose {o.get("label") or code}.')
            continue
        ch = next((c for c in o.get('choices') or [] if str(c['code']) == str(v)), None)
        if ch is None:
            problems.append(f'{o.get("label") or code}: {v} is not a choice.')
            continue
        price += Decimal(str(ch.get('price') or 0))
        desc.append(f'{o.get("label") or code}: {ch.get("label") or ch["code"]}')
        skus.append(str(ch.get('sku') or ch['code']))
    for k in picks:
        if k not in opts:
            problems.append(f'{k} is not an option of {cfg}.')
    for r in cfg.rules or []:
        cond = r.get('if') or {}
        if not all(str(picks.get(k)) == str(v) for k, v in cond.items()):
            continue
        when = ', '.join(f'{k} = {v}' for k, v in cond.items())
        for k, allowed in (r.get('requires') or {}).items():
            if str(picks.get(k)) not in [str(a) for a in allowed]:
                problems.append(f'With {when}, {k} must be {" or ".join(map(str, allowed))}.')
        for k, banned in (r.get('excludes') or {}).items():
            if str(picks.get(k)) in [str(a) for a in banned]:
                problems.append(f'{k} = {picks.get(k)} is not possible with {when}.')
        for k, add in (r.get('price') or {}).items() if isinstance(r.get('price'), dict) else []:
            price += Decimal(str(add))
    return r2(price), problems, '; '.join(desc), skus


@transaction.atomic
def add_configured(order, cfg, picks, qty=1):
    """a configured line on a quotation: the price of the choices, the configuration in the description (and its bill of materials when made to order)"""
    must(order.status in ('draft', 'quote'), 'Configured lines go on a quotation or a draft order.')
    price, problems, desc, skus = check_config(cfg, picks)
    must(not problems, ' '.join(problems), 'config')
    ln = _line(order, product=cfg.product, description=f'{cfg.product} – {desc}'[:255], qty=Decimal(str(qty)), price=price,
                                  price_source=f'Configured: {json.dumps(picks, sort_keys=True)}'[:200])
    bom = None
    if cfg.make_bom:
        bom = cto_bom(cfg, picks)
    from . import services as S
    S.totals(order)
    return ln, bom


def cto_bom(cfg, picks):
    """configure to order: the bill of materials of the configuration – the components named by the SKUs of the choices"""
    try:
        from ZeoMfg.models import Bom, BomLine
    except Exception:   # noqa: BLE001
        return None
    from ZeoMasters.models import Product
    _, _, _, skus = check_config(cfg, picks)
    code = f'CTO-{cfg.pk}-' + '-'.join(skus)
    b = Bom.objects.filter(code=code[:30]).first()
    if b is not None:
        return b
    b = Bom.objects.create(product=cfg.product, qty=1, code=code[:30], version='CTO', is_default=False, note=f'Configured: {json.dumps(picks, sort_keys=True)}'[:255])
    for o in cfg.options or []:
        ch = next((c for c in o.get('choices') or [] if str(c['code']) == str(picks.get(o['code']))), None)
        if ch and ch.get('sku'):
            p = Product.objects.filter(code=ch['sku']).first()
            if p is not None:
                BomLine.objects.create(bom=b, component=p, qty=Decimal(str(ch.get('qty') or 1)))
    return b


# ------------------------------------------------------------------ loyalty
def program():
    return LoyaltyProgram.objects.filter(is_active=True).order_by('id').first()


def account_of(partner, prog=None):
    prog = prog or program()
    must(prog is not None, 'Set up a loyalty programme first.')
    a, _ = LoyaltyAccount.objects.get_or_create(program=prog, partner=partner)
    return a


@transaction.atomic
def earn(order, on=None):
    """points for what the customer spent on the order (once per order)"""
    a = account_of(order.partner)
    ref = order.number or f'SO{order.pk}'
    if a.entries.filter(kind='earn', reference=ref).exists():
        return D0
    spent = Decimal(order.total or 0) - sum((-Decimal(l.net) for l in order.lines.filter(net__lt=0)), D0)
    pts = (Decimal(spent) * Decimal(a.program.points_per_unit)).quantize(Decimal('1'))
    if pts > 0:
        LoyaltyEntry.objects.create(account=a, date=on or timezone.localdate(), kind='earn', points=pts, reference=ref)
        a.points += pts
        a.save(update_fields=['points'])
    return pts


@transaction.atomic
def redeem(order, points):
    """points taken off the order as a discount line"""
    a = account_of(order.partner)
    pts = Decimal(str(points))
    must(pts >= a.program.min_redeem, f'At least {a.program.min_redeem} points are redeemed.', 'points')
    must(pts <= a.points, f'{order.partner} has {a.points:g} points.', 'points')
    value = r2(pts * Decimal(a.program.value_per_point))
    must(value <= Decimal(order.total or 0), 'The points are worth more than the order.', 'points')
    _line(order, description=f'Loyalty points redeemed ({pts:g})', qty=1, price=-value, is_service=True, price_source='loyalty')
    LoyaltyEntry.objects.create(account=a, date=timezone.localdate(), kind='redeem', points=-pts, reference=order.number or f'SO{order.pk}')
    a.points -= pts
    a.save(update_fields=['points'])
    from . import services as S
    S.totals(order)
    return value


def expire_points(on=None):
    """points earned more than the programme's months ago and not used are taken off (first earned, first used)"""
    on = on or timezone.localdate()
    n = 0
    for a in LoyaltyAccount.objects.select_related('program').filter(points__gt=0):
        m = a.program.expiry_months
        if not m:
            continue
        cut = on - timedelta(days=int(m * 30.44))
        old = sum((e.points for e in a.entries.filter(kind='earn', date__lt=cut)), D0)
        used = -sum((e.points for e in a.entries.filter(kind__in=('redeem', 'expire'))), D0)
        lapse = min(a.points, max(D0, old - used))
        if lapse > 0:
            LoyaltyEntry.objects.create(account=a, date=on, kind='expire', points=-lapse, reference='expired')
            a.points -= lapse
            a.save(update_fields=['points'])
            n += 1
    return n


# ------------------------------------------------------------------ gift cards
def issue_card(code, amount, partner=None, months=12, currency=''):
    must(code and not GiftCard.objects.filter(code=code).exists(), 'Give the card a new code.', 'code')
    a = Decimal(str(amount))
    must(a > 0, 'Enter the value of the card.', 'amount')
    on = timezone.localdate()
    return GiftCard.objects.create(code=code, initial=a, balance=a, partner=partner, issued_on=on, expires_on=on + timedelta(days=int(months * 30.44)) if months else None,
                                   currency=currency)


@transaction.atomic
def use_card(order, code, amount=None):
    c = GiftCard.objects.select_for_update().filter(code=code).first()
    must(c is not None, 'No gift card with this code.', 'code')
    must(c.status == 'active', f'The card is {c.get_status_display().lower()}.', 'code')
    if c.expires_on and c.expires_on < timezone.localdate():
        c.status = 'expired'
        c.save(update_fields=['status'])
        must(False, 'The card has expired.', 'code')
    a = min(Decimal(c.balance), Decimal(str(amount)) if amount not in (None, '') else Decimal(order.total or 0))
    must(a > 0, 'Nothing to take from the card.', 'amount')
    _line(order, description=f'Gift card {c.code}', qty=1, price=-a, is_service=True, price_source='gift card')
    GiftCardUse.objects.create(card=c, date=timezone.localdate(), amount=a, reference=order.number or f'SO{order.pk}')
    c.balance -= a
    if c.balance <= 0:
        c.status = 'used'
    c.save(update_fields=['balance', 'status'])
    from . import services as S
    S.totals(order)
    return a, c


# ------------------------------------------------------------------ marketplaces
LWA = 'https://api.amazon.com/auth/o2/token'
SPAPI = {'eu': 'https://sellingpartnerapi-eu.amazon.com', 'na': 'https://sellingpartnerapi-na.amazon.com', 'fe': 'https://sellingpartnerapi-fe.amazon.com'}


def _form_post(url, data, timeout=30):
    """(status, json) of a form POST (the Login with Amazon token endpoint) – replaced in tests"""
    import urllib.error
    import urllib.parse
    import urllib.request
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method='POST',
                                 headers={'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or 'null')
    except urllib.error.HTTPError as e:
        return e.code, None
    except urllib.error.URLError as e:
        raise SalesIntlError(f'Amazon could not be reached: {e.reason}')


def _amazon_token(store):
    """Login with Amazon: the refresh token (secret) and the app's client id:secret (key) → an access token"""
    from . import webstore as W
    k, s = W._keys(store)
    cid, _, csec = (k or '').partition(':')
    must(cid and csec and s, 'Enter the app\'s "client id:client secret" as the key and the refresh token as the secret.')
    st, js = _form_post(LWA, {'grant_type': 'refresh_token', 'refresh_token': s, 'client_id': cid, 'client_secret': csec})
    must(st == 200 and js and js.get('access_token'), f'Amazon sign-in refused ({st}).')
    return js['access_token']


def amazon_orders(store):
    from . import webstore as W
    tok = _amazon_token(store)
    base = SPAPI.get((store.url or 'eu').strip().lower(), SPAPI['eu'])
    after = (store.last_order_sync or timezone.now() - timedelta(days=7)).strftime('%Y-%m-%dT%H:%M:%SZ')
    st, js = W._http('GET', f'{base}/orders/v0/orders?MarketplaceIds={store.marketplace_id}&CreatedAfter={after}', {'x-amz-access-token': tok})
    must(st == 200, f'Amazon answered {st}.')
    out = []
    for o in ((js or {}).get('payload') or {}).get('Orders') or []:
        st2, it = W._http('GET', f'{base}/orders/v0/orders/{o["AmazonOrderId"]}/orderItems', {'x-amz-access-token': tok})
        items = ((it or {}).get('payload') or {}).get('OrderItems') or []
        out.append({'id': o['AmazonOrderId'], 'number': o['AmazonOrderId'], 'date': (o.get('PurchaseDate') or '')[:10],
                    'buyer': {'email': (o.get('BuyerInfo') or {}).get('BuyerEmail') or '', 'first_name': 'Amazon', 'last_name': 'customer'},
                    'ship': o.get('ShippingAddress') or {}, 'currency': (o.get('OrderTotal') or {}).get('CurrencyCode') or '',
                    'lines': [{'sku': i.get('SellerSKU') or '', 'name': i.get('Title') or '', 'qty': int(i.get('QuantityOrdered') or 1),
                               'price': Decimal(str((i.get('ItemPrice') or {}).get('Amount') or 0)) / max(1, int(i.get('QuantityOrdered') or 1))} for i in items],
                    'shipping': sum((Decimal(str((i.get('ShippingPrice') or {}).get('Amount') or 0)) for i in items), D0), 'paid': o.get('OrderStatus') in ('Unshipped', 'Shipped'),
                    'note': ''})
    return out


def parse_order_file(text):
    """an order export (CSV with order id, date, sku, item, qty, price, buyer e-mail, currency – or a JSON list of orders) → normalised orders"""
    text = text.strip()
    if text.startswith('['):
        return json.loads(text)
    rows = list(csv.DictReader(io.StringIO(text)))
    must(rows, 'The file has no rows.')

    def g(r, *names):
        for n in names:
            for k in r:
                if k and k.strip().lower().replace(' ', '_') == n:
                    return (r[k] or '').strip()
        return ''
    orders = {}
    for r in rows:
        oid = g(r, 'order_id', 'order_number', 'order', 'id')
        must(oid, 'Each row needs the order id.')
        o = orders.setdefault(oid, {'id': oid, 'number': oid, 'date': g(r, 'date', 'order_date')[:10], 'buyer': {'email': g(r, 'email', 'buyer_email'),
                                    'first_name': g(r, 'buyer', 'customer', 'name') or 'Marketplace', 'last_name': 'customer'}, 'ship': {}, 'currency': g(r, 'currency'),
                                    'lines': [], 'shipping': D0, 'paid': True, 'note': ''})
        o['lines'].append({'sku': g(r, 'sku', 'partner_sku', 'seller_sku'), 'name': g(r, 'item', 'title', 'product'), 'qty': int(Decimal(g(r, 'qty', 'quantity') or '1')),
                           'price': Decimal(g(r, 'price', 'unit_price') or '0')})
    return list(orders.values())


def bring_marketplace(store, orders, user=None):
    """the orders of a marketplace as sales orders, once each (the same way as the online stores)"""
    from . import webstore as W
    made, notes = [], []
    for x in orders:
        o, msg = W.bring_order(store, x, user)
        if o is not None:
            made.append(o)
            notes.append(f'{o.reference}: {msg}')
    store.last_order_sync = timezone.now()
    store.last_result = (f'{len(made)} order(s) brought in' + ('; ' + '; '.join(notes) if notes else ''))[:255]
    store.save(update_fields=['last_order_sync', 'last_result'])
    return made, notes
