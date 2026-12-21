"""v1.96.0 (#244) online stores: WooCommerce (REST API v3, consumer key / secret) and Shopify (Admin API, access token).

pull_orders(store) – the store's new orders as ZEO sales orders (the items by SKU = item code / number / barcode; the buyer as a customer; shipping
as a shipping line; confirmed when the store says so); each store order once. push_stock(store) – ZEO's available stock (and prices) to the store's
products with the same SKU. The HTTP calls go through _http so they can be replaced in tests; keys are kept encrypted."""
import json
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64encode
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from AISettings.service import decrypt_key, encrypt_key

from .models import Order, OrderLine, WebOrderLink, WebStore


class StoreError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(c, msg, field=None):
    if not c:
        raise StoreError(msg, field)


def set_keys(store, key='', secret=''):
    if key:
        store.key_enc = encrypt_key(key.strip())
    if secret:
        store.secret_enc = encrypt_key(secret.strip())


def _keys(store):
    k, s = decrypt_key(store.key_enc), decrypt_key(store.secret_enc)
    must(k is not None and s is not None, 'The keys cannot be read any more (the server\'s secret changed) – enter them again.')
    return k or '', s or ''


def _base(store):
    u = (store.url or '').strip().rstrip('/')
    if not u.startswith(('http://', 'https://')):
        u = 'https://' + u
    return u


def _http(method, url, headers, body=None, timeout=30):
    """(status, json) – replaced in tests"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={**headers, 'Content-Type': 'application/json', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or 'null')
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or 'null')
        except Exception:   # noqa: BLE001
            return e.code, None
    except urllib.error.URLError as e:
        raise StoreError(f'The store could not be reached: {e.reason}')
    except (ValueError, OSError) as e:   # v1.101.2 an address the request cannot use, a timeout
        raise StoreError(f'The store could not be reached: {e}')


def call(store, method, path, body=None, params=None):
    k, s = _keys(store)
    if store.platform == 'woocommerce':
        url = f'{_base(store)}/wp-json/wc/v3/{path}'
        hdr = {'Authorization': 'Basic ' + b64encode(f'{k}:{s}'.encode()).decode()}
    else:
        url = f'{_base(store)}/admin/api/2024-01/{path}.json'
        hdr = {'X-Shopify-Access-Token': s or k}
    if params:
        url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
    st, js = _http(method, url, hdr, body)
    must(st < 400, f'{store.get_platform_display()} answered {st}: ' + (str((js or {}).get('message') or (js or {}).get('errors') or '')[:200] if isinstance(js, dict) else ''))
    return js


def test(store):
    if store.platform in ('amazon', 'marketplace'):   # v1.96.0 (#246)
        from . import intl as I
        return 'Amazon sign-in works' if store.platform == 'amazon' and I._amazon_token(store) else 'Order files are imported'
    js = call(store, 'GET', 'system_status' if store.platform == 'woocommerce' else 'shop')
    return (js or {}).get('environment', {}).get('site_url') if store.platform == 'woocommerce' else (js or {}).get('shop', {}).get('name')


# ------------------------------------------------------------------ orders in
def _item(sku, name=''):
    from django.db.models import Q
    from ZeoMasters.models import Product
    sku = (sku or '').strip()
    if sku:
        p = Product.objects.filter(Q(code__iexact=sku) | Q(number__iexact=sku) | Q(barcode=sku)).filter(is_active=True).first()
        if p is not None:
            return p
    return None


def _buyer(store, b):
    from ZeoMasters.models import Partner
    from ZeoMasters.partners import next_number, save_partner, set_roles
    email = (b.get('email') or '').strip().lower()
    if store.customer_id and not email:
        return store.customer
    p = Partner.objects.filter(email__iexact=email).exclude(status='archived').first() if email else None
    if p is None:
        if store.customer_id:
            return store.customer
        name = ' '.join(x for x in (b.get('first_name'), b.get('last_name')) if x).strip() or b.get('company') or email or 'Online customer'
        p = Partner(number=next_number(), kind='individual', name=name[:200], email=email[:254], phone=str(b.get('phone') or '')[:30],
                    address=', '.join(x for x in (b.get('address_1') or b.get('address1'), b.get('address_2') or b.get('address2')) if x)[:255] if hasattr(Partner, 'address') else '',
                    city=str(b.get('city') or '')[:80] if hasattr(Partner, 'city') else '')
        set_roles(p, ['customer'])
        save_partner(p)
    return p


def _normal(store, x):
    """a store order as {id, number, date, buyer, lines: [{sku, name, qty, price}], shipping, paid, note}"""
    if store.platform in ('amazon', 'marketplace'):   # v1.96.0 (#246) normalised already
        return x
    if store.platform == 'woocommerce':
        return {'id': str(x['id']), 'number': str(x.get('number') or x['id']), 'date': (x.get('date_created') or '')[:10], 'buyer': {**(x.get('billing') or {})},
                'ship': x.get('shipping') or {}, 'lines': [{'sku': l.get('sku') or '', 'name': l.get('name') or '', 'qty': l.get('quantity') or 1,
                                                            'price': l.get('price') if l.get('price') not in (None, '') else (Decimal(str(l.get('subtotal') or 0)) / max(1, int(l.get('quantity') or 1)))}
                                                           for l in x.get('line_items') or []],
                'shipping': sum(Decimal(str(s.get('total') or 0)) for s in x.get('shipping_lines') or []), 'paid': x.get('status') in ('processing', 'completed'),
                'note': x.get('customer_note') or '', 'currency': x.get('currency') or ''}
    c = x.get('customer') or {}
    return {'id': str(x['id']), 'number': str(x.get('name') or x.get('order_number') or x['id']), 'date': (x.get('created_at') or '')[:10],
            'buyer': {'email': x.get('email') or c.get('email'), 'first_name': c.get('first_name'), 'last_name': c.get('last_name'), 'phone': x.get('phone') or c.get('phone'),
                      **{k: v for k, v in (x.get('billing_address') or {}).items() if k in ('address1', 'address2', 'city', 'company')}},
            'ship': x.get('shipping_address') or {}, 'lines': [{'sku': l.get('sku') or '', 'name': l.get('name') or l.get('title') or '', 'qty': l.get('quantity') or 1,
                                                                 'price': l.get('price') or 0} for l in x.get('line_items') or []],
            'shipping': sum(Decimal(str(s.get('price') or 0)) for s in x.get('shipping_lines') or []), 'paid': x.get('financial_status') in ('paid', 'partially_paid'),
            'note': x.get('note') or '', 'currency': x.get('currency') or ''}


PAGES = 40   # v1.107.2 at most 40 pages a run (2,000 WooCommerce / 10,000 Shopify orders); the rest the next run


def _changed(x):
    """the time the store last changed the order (WooCommerce date_modified, Shopify updated_at) – text, compared as text"""
    return str(x.get('date_modified') or x.get('updated_at') or x.get('date_created') or x.get('created_at') or '')[:19]


def fetch_orders(store, since=None):
    """v1.107.2 (QA 7/16) every page of the orders changed since the last run. Before: one page of 50 orders "created after" the last run,
    and the run time became the new start – after a day the store was not reached (or a sale with 120 orders) 70 orders were never
    brought in; an order paid after the run (pending → processing) was created before it and was never brought in either.
    Returns (orders, complete): complete is False when the page limit stopped the reading."""
    if store.platform == 'amazon':   # v1.96.0 (#246) Amazon Selling Partner API
        from . import intl as I
        return I.amazon_orders(store), True
    if store.platform == 'marketplace':
        return [], True
    since = since if since is not None else store.last_order_sync
    out = []
    if store.platform == 'woocommerce':
        p = {'per_page': 100, 'orderby': 'date', 'order': 'asc', 'status': 'processing,completed,on-hold'}
        if since:
            p['modified_after'] = since.isoformat()
        for page in range(1, PAGES + 1):
            rows = call(store, 'GET', 'orders', params={**p, 'page': page}) or []
            must(isinstance(rows, list), 'WooCommerce did not send a list of orders.')
            out += rows
            if len(rows) < p['per_page']:
                return out, True
        return out, False
    p = {'status': 'any', 'limit': 250}   # since_id: by id, ascending
    if since:
        p['updated_at_min'] = since.isoformat()
    last = 0
    for _ in range(PAGES):
        rows = (call(store, 'GET', 'orders', params={**p, 'since_id': last}) or {}).get('orders', [])
        out += rows
        if len(rows) < p['limit']:
            return out, True
        last = max(int(r.get('id') or 0) for r in rows)
    return out, False


def _num(v, what, line):
    """v1.107.2 a number of a store order line, or a message naming the line"""
    from decimal import InvalidOperation
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        d = None
    if d is None or not d.is_finite() or d < 0 or (what == 'quantity' and d == 0):
        raise StoreError(f'line {line.get("sku") or line.get("name") or ""}: the {what} "{v}" is not a number ZEO can use.')
    return d


@transaction.atomic
def bring_order(store, x, user=None):
    """one store order as a sales order (once); its lines by SKU – an unknown SKU comes in as a text line to be fixed"""
    from . import services as S
    n = _normal(store, x)
    if WebOrderLink.objects.filter(store=store, remote_id=n['id']).exists():
        return None, 'already in'
    cust = _buyer(store, n['buyer'])
    o = Order(partner=cust, date=timezone.localdate(), reference=f'{store.name} #{n["number"]}'[:60], warehouse=store.warehouse,
              notes=('Online order. ' + (n['note'] or ''))[:2000], price_book=store.price_book)
    if n['currency'] and n['currency'].upper() != (S.settings().currency or 'AED').upper():
        o.currency = n['currency'].upper()
    o.save()
    unknown = []
    for l in n['lines']:
        p = _item(l['sku'], l['name'])
        ln = OrderLine(order=o, product=p, description=(l['name'] or l['sku'])[:255], qty=_num(l['qty'], 'quantity', l), price=_num(l['price'] or 0, 'price', l))
        if p is None:
            unknown.append(l['sku'] or l['name'])
        else:
            pr = ln.price
            S.price_line(ln)
            ln.price = pr   # the price the buyer paid in the store
        ln.save()
    if n['shipping']:
        OrderLine.objects.create(order=o, description='Shipping', qty=1, price=Decimal(str(n['shipping'])), is_shipping=True) if hasattr(OrderLine, 'is_shipping') else None
    S.totals(o)
    WebOrderLink.objects.create(store=store, remote_id=n['id'], remote_number=n['number'], order=o)
    msg = 'quotation'
    if store.confirm_orders and not unknown:
        try:
            S.confirm(o, user, manager=True)
            msg = 'confirmed'
        except Exception as e:   # noqa: BLE001
            msg = 'not confirmed: ' + getattr(e, 'message', str(e))
    if unknown:
        msg += ' – items not found by SKU: ' + ', '.join(unknown)[:150]
    return o, msg


def pull_orders(store, user=None):
    """v1.107.2 (QA 7/16) one order that cannot be read (a quantity "two", a line without a price …) no longer stops the run: it is
    noted and tried again next time, the orders after it come in (before, the run stopped at it with a server error – every later
    order of the store waited behind it for ever). The next run starts at the earliest order not brought in (10 minutes back for
    orders the store saves late); orders already in ZEO are skipped by their store id."""
    import datetime as _dt
    must(store.is_active, f'{store} is switched off.')
    started = timezone.now()
    orders, complete = fetch_orders(store)
    made, notes, failed = [], [], []
    for x in orders:
        try:
            o, msg = bring_order(store, x, user)
        except StoreError as e:
            o, msg = None, None
            failed.append(x); notes.append(f'#{(x or {}).get("number") or (x or {}).get("name") or (x or {}).get("id")}: {e.message}')
        except Exception as e:   # noqa: BLE001
            import logging
            logging.getLogger('zeo.webstore').exception('store order %s of %s', (x or {}).get('id'), store.pk)
            o, msg = None, None
            failed.append(x); notes.append(f'#{(x or {}).get("number") or (x or {}).get("name") or (x or {}).get("id")}: cannot be read ({type(e).__name__}) – tried again next time')
        if o is not None:
            made.append(o)
            notes.append(f'{o.reference}: {msg}')
    cursor = started - _dt.timedelta(minutes=10)
    if not complete and orders:   # the page limit: go on from the last order read
        last = max(_changed(x) for x in orders)
        try:
            cursor = min(cursor, timezone.make_aware(_dt.datetime.fromisoformat(last)) if 'T' in last else cursor)
        except ValueError:
            pass
    for x in failed:
        try:
            t = _dt.datetime.fromisoformat(_changed(x))
            t = timezone.make_aware(t) if timezone.is_naive(t) else t
            cursor = min(cursor, t - _dt.timedelta(seconds=1))
        except ValueError:
            pass
    store.last_order_sync = cursor
    head = f'{len(made)} order(s) brought in' + (f', {len(failed)} not (tried again next time)' if failed else '')
    store.last_result = (head + ('; ' + '; '.join(notes) if notes else ''))[:255]
    store.save(update_fields=['last_order_sync', 'last_result'])
    return made, notes


# ------------------------------------------------------------------ stock and prices out
def _available(p, store):
    from . import services as S
    if not S.inventory_on():
        return None
    r = S.call('ZeoInventory', 'on_hand', product_id=p.pk, warehouse_id=store.warehouse_id) or {}
    return int(Decimal(str(r.get('available', r.get('qty', 0)) or 0)))


def _price(p, store):
    from . import services as S
    ln = OrderLine(order=Order(price_book=store.price_book, date=timezone.localdate()), product=p, qty=1)
    try:
        S.price_line(ln)
        return Decimal(ln.price or p.sale_price or 0)
    except Exception:   # noqa: BLE001
        return Decimal(p.sale_price or 0)


def remote_products(store):
    if store.platform == 'woocommerce':
        out, page = [], 1
        while page < 40:
            rows = call(store, 'GET', 'products', params={'per_page': 100, 'page': page}) or []
            out += [{'id': r['id'], 'sku': r.get('sku') or '', 'variation': None} for r in rows]
            if len(rows) < 100:
                break
            page += 1
        return out
    out, last = [], 0
    for _ in range(PAGES):   # v1.107.2 (QA 7/16) every page – only the first 250 products had their stock sent
        prods = (call(store, 'GET', 'products', params={'limit': 250, 'since_id': last}) or {}).get('products', [])
        for pr in prods:
            for v in pr.get('variants', []):
                out.append({'id': pr['id'], 'sku': v.get('sku') or '', 'variation': v['id'], 'inventory_item_id': v.get('inventory_item_id')})
        if len(prods) < 250:
            break
        last = max(int(pr.get('id') or 0) for pr in prods)
    return out


def push_stock(store):
    must(store.is_active, f'{store} is switched off.')
    must(store.push_stock or store.push_prices, 'Nothing is set to be sent (stock or prices).')
    done, missing = 0, 0
    loc = None
    for r in remote_products(store):
        p = _item(r['sku'])
        if p is None:
            missing += 1
            continue
        qty = _available(p, store) if store.push_stock else None
        price = _price(p, store) if store.push_prices else None
        if store.platform == 'woocommerce':
            body = {}
            if qty is not None:
                body.update({'manage_stock': True, 'stock_quantity': max(0, qty)})
            if price is not None:
                body['regular_price'] = f'{price:.2f}'
            if body:
                call(store, 'PUT', f'products/{r["id"]}', body)
                done += 1
        else:
            if price is not None:
                call(store, 'PUT', f'variants/{r["variation"]}', {'variant': {'id': r['variation'], 'price': f'{price:.2f}'}})
            if qty is not None and r.get('inventory_item_id'):
                if loc is None:
                    loc = ((call(store, 'GET', 'locations') or {}).get('locations') or [{}])[0].get('id')
                call(store, 'POST', 'inventory_levels/set', {'location_id': loc, 'inventory_item_id': r['inventory_item_id'], 'available': max(0, qty)})
            done += 1
    store.last_stock_sync = timezone.now()
    store.last_result = f'{done} product(s) updated in the store' + (f'; {missing} with a SKU not in ZEO' if missing else '')
    store.save(update_fields=['last_stock_sync', 'last_result'])
    return done, missing


def sync_all():
    """the scheduled run: every active store – orders in, stock out"""
    n = 0
    for st in WebStore.objects.filter(is_active=True):
        try:
            pull_orders(st)
            if st.push_stock or st.push_prices:
                push_stock(st)
            n += 1
        except StoreError as e:
            st.last_result = e.message[:255]
            st.save(update_fields=['last_result'])
        except Exception as e:   # noqa: BLE001  v1.107.2 one store's error no longer stops the others
            import logging
            logging.getLogger('zeo.webstore').exception('store sync %s', st.pk)
            st.last_result = f'The run stopped: {type(e).__name__} – see the server log.'[:255]
            st.save(update_fields=['last_result'])
    return n
