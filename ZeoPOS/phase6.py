"""ZEO POS 1.99.0 – phase 6: the customer display and the pole display, warranties at the till, repairs, event tickets, Scan & Go, drive-through,
alerts and reports by email, cash rounding, the closing limit, GS1 barcodes, next-visit coupons, joined tables, tips after payment, electronic
shelf labels and the cash machine. Each part works only when its feature is switched on in POS › Setup › Features."""
import hashlib
import logging
import re
import secrets
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from .models import (DisplaySlide, GoBasket, PosAlert, Promotion, Register, RepairOrder, Sale, SaleLine, Shift, ShelfPrice, Store, Ticket, TicketEvent,
                     Voucher, WarrantyPlan)
from .services import D0, POSError, app, audit, dec, linked, must, r2, settings, store_price
from Translations.i18n import msg as _msg   # v1.106.16 (QA 11) e-mails in English and Arabic

log = logging.getLogger(__name__)


def feature(key):
    try:
        from zeo.appkit import features as FT
        return FT.on(app(), key)
    except Exception:   # noqa: BLE001
        return True


# ------------------------------------------------------------------ customer display
def _dkey(register_id):
    return f'zeo-pos-display:{connection.schema_name}:{register_id}'


def display_link(register):
    """the key of the register's separate customer screen (a tablet or TV opens /pos-display/<company>/<key>)"""
    if not register.display_token:
        register.display_token = secrets.token_urlsafe(18)
        register.save(update_fields=['display_token'])
    return register.display_token


def display_hash(token):
    return hashlib.sha256((token or '').encode()).hexdigest()


def display_push(register, state):
    """what the till shows the customer now (bill, payment, change, thank you) – kept 4 hours for the screen to read"""
    v = int(timezone.now().timestamp() * 1000)
    cache.set(_dkey(register.pk), {'v': v, 'state': state if isinstance(state, dict) else {}}, 4 * 3600)
    return v


def slides(store):
    from .models import POSFile as MasterFile   # the files attached to the slide in POS
    from .services import _thumb
    on = timezone.localdate()
    out = []
    qs = DisplaySlide.objects.filter(is_active=True).filter(Q(stores=store) | Q(stores__isnull=True)).filter(
        Q(start__isnull=True) | Q(start__lte=on)).filter(Q(end__isnull=True) | Q(end__gte=on)).distinct()
    for s in qs:
        img = ''
        for f in MasterFile.objects.filter(model='displayslide', object_id=s.pk, name__iregex=r'\.(png|jpe?g|webp)$').order_by('-pk')[:5]:   # the newest picture
            key = f'zeo-pos-slide-{connection.schema_name}-{f.pk}-{f.size}'
            img = cache.get(key)
            if img is None:
                try:
                    img = _thumb(f.file.path, 1280)
                except Exception:   # noqa: BLE001  (the file is not there: the next one)
                    img = ''
                cache.set(key, img, 30 * 86400 if img else 300)
            if img:
                break
        out.append({'title': s.title, 'title_ar': s.title_ar, 'seconds': max(3, s.seconds), 'img': img})
    return out


def display_config(register):
    st = settings()
    from .services import company_info
    c = company_info(logo=True)
    return {'store': register.store.name, 'store_ar': register.store.name_ar, 'company': c.get('name'), 'logo': c.get('logo') or '',
            'lang': register.display_lang, 'currency': st.currency, 'welcome': st.display_welcome, 'welcome_ar': st.display_welcome_ar,
            'thanks': st.display_thanks, 'thanks_ar': st.display_thanks_ar, 'slides': slides(register.store), 'drive': False,
            'hub': register.store.hub_url if register.store.hub_url else ''}


def display_state(token, since=0):
    """the separate customer screen reads the register's display by the key: the config once, then only when the bill changed"""
    r = Register.objects.filter(display_token=token, is_active=True).select_related('store').first() if token and len(token) >= 16 else None
    if r is None:
        from django.http import Http404
        raise Http404
    x = cache.get(_dkey(r.pk)) or {'v': 0, 'state': {}}
    out = {'v': x['v'], 'state': x['state'] if x['v'] != int(since or 0) else None}
    if not int(since or 0):
        out['config'] = display_config(r)
    return out


# ------------------------------------------------------------------ catalogue additions (tills and the store hub)
def extend_catalogue(out, store, st):
    try:
        out.update(catalogue_extra(store, st))
        out['settings'].update(settings_extra(st))
    except Exception:   # noqa: BLE001
        log.exception('POS: phase 6 catalogue')
    return out


def _poles(store):
    return sorted({r.pole_port.strip() for r in Register.objects.filter(store=store, is_active=True, pole_route='hub') if r.pole_port.strip()})


def catalogue_extra(store, st):
    from .models import POSFile as MasterFile   # the picture attached to the POS category
    from .services import _thumb
    pics = {}
    for f in MasterFile.objects.filter(model='poscategory', name__iregex=r'\.(png|jpe?g|webp)$').order_by('object_id', '-pk'):   # the newest picture
        if pics.get(f.object_id):
            continue
        key = f'zeo-pos-catpic-{connection.schema_name}-{f.pk}-{f.size}'
        x = cache.get(key)
        if x is None:
            try:
                x = _thumb(f.file.path, 160)
            except Exception:   # noqa: BLE001
                x = ''
            cache.set(key, x, 30 * 86400 if x else 300)
        if x:
            pics[f.object_id] = x
    plans = [{'product': p.product_id, 'months': p.months, 'categories': list(p.categories.values_list('id', flat=True)), 'min': float(p.min_price),
              'max': float(p.max_price), 'terms': p.terms} for p in WarrantyPlan.objects.filter(is_active=True).prefetch_related('categories')]
    try:
        from ZeoSales.models import ItemWarranty
        item_warranty = {w.product_id: w.months for w in ItemWarranty.objects.all()}
    except Exception:   # noqa: BLE001
        item_warranty = {}
    now = timezone.now()
    events = [{'id': e.pk, 'name': e.name, 'name_ar': e.name_ar, 'product': e.product_id, 'at': e.starts_at.isoformat(), 'place': e.place,
               'left': (e.capacity - e.sold) if e.capacity else None}
              for e in TicketEvent.objects.filter(is_active=True, starts_at__gte=now - timedelta(hours=6)).filter(Q(store=store) | Q(store__isnull=True))[:100]]
    return {'cat_pictures': {str(k): v for k, v in pics.items()}, 'warranty_plans': plans, 'repair_item': st.repair_item_id, 'item_warranty': {str(k): v for k, v in item_warranty.items()},
            'events': events, 'poles': _poles(store),
            'displays': sorted(display_hash(t) for t in Register.objects.filter(store=store, is_active=True, display_mode='device').exclude(display_token='')
                               .values_list('display_token', flat=True))}


def settings_extra(st):
    return {'cash_rounding': float(st.cash_rounding), 'rounding_all': st.rounding_all, 'close_max_diff': float(st.close_max_diff), 'gs1': st.gs1,
            'quick_notes': st.quick_notes or [], 'tip_after_payment': st.tip_after_payment, 'display_welcome': st.display_welcome,
            'display_welcome_ar': st.display_welcome_ar, 'display_thanks': st.display_thanks, 'display_thanks_ar': st.display_thanks_ar}


# ------------------------------------------------------------------ cash rounding
def round_to(amount, step):
    step = dec(step)
    if not step:
        return dec(amount)
    return (dec(amount) / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step


def apply_rounding(sale, pays, st=None):
    """cash bills (or every bill) rounded to 0.05 / 0.25 / 0.50 / 1.00 – the difference goes to the rounding account when the shift is posted"""
    st = st or settings()
    if not st.cash_rounding or sale.rounding or not feature('rounding'):
        return D0
    from .models import PayMethod
    ids = [p.get('method') for p in pays or [] if p.get('method')]
    cash = PayMethod.objects.filter(pk__in=ids, kind='cash').exists()
    if not (st.rounding_all or (cash and len(ids) == len([i for i in ids if PayMethod.objects.filter(pk=i, kind='cash').exists()]))):
        return D0
    diff = r2(round_to(sale.total, st.cash_rounding) - sale.total)
    if diff:
        sale.rounding = diff
        sale.total += diff
    return diff


# ------------------------------------------------------------------ closing limit
def check_close(shift, counted, expected, approver_pin=None, cashier=None, manager=False):
    """above the over / short allowed, only a manager closes the shift (their PIN)"""
    st = settings()
    if not st.close_max_diff or not feature('cash_mgmt'):
        return None
    diff = r2(dec(counted) - dec(expected))
    if abs(diff) <= st.close_max_diff:
        return None
    if manager or (cashier is not None and cashier.role == 'manager'):
        return cashier
    if not approver_pin:
        raise POSError(f'The cash is {"over" if diff > 0 else "short"} by {abs(diff):,.2f} – more than the {st.close_max_diff:,.2f} allowed. '
                       'A manager closes the shift.', 'approval_pin', {'approval': ['close']})
    from .services import approver
    m = approver(approver_pin, need_role=('manager',), store=shift.store)
    audit('approval', f'{shift}: closed by {m} with {diff:,.2f} over / short (allowed {st.close_max_diff:,.2f}).', None, shift.pk)
    return m


# ------------------------------------------------------------------ GS1 barcodes
_GS1_FIXED = {'00': 18, '01': 14, '02': 14, '11': 6, '12': 6, '13': 6, '15': 6, '16': 6, '17': 6, '20': 2}
_GS1_VAR = {'10': 20, '21': 20, '22': 20, '30': 8, '37': 8, '240': 30, '241': 30, '250': 30, '400': 30}


def gs1_parse(code):
    """a GS1 barcode (GS1-128 / DataMatrix, with or without brackets): GTIN, lot, serial, expiry, net weight (kg) – None when it is not one"""
    s = (code or '').strip().replace(']C1', '').replace(']d2', '').replace(']Q3', '')
    if '(' in s:
        parts = dict(re.findall(r'\((\d{2,4})\)([^(]*)', s))
    else:
        if not (s[:2] in ('01', '02') and len(s) >= 16):
            return None
        parts, i = {}, 0
        while i < len(s):
            if s[i] == '\x1d':
                i += 1
                continue
            ai = s[i:i + 2]
            if ai in _GS1_FIXED:
                parts[ai] = s[i + 2:i + 2 + _GS1_FIXED[ai]]
                i += 2 + _GS1_FIXED[ai]
            elif ai == '31' or ai == '32' or ai == '39':
                ai4 = s[i:i + 4]
                parts[ai4] = s[i + 4:i + 10] if ai != '39' else s[i + 4:].split('\x1d')[0]
                i += 10 if ai != '39' else 4 + len(parts[ai4]) + 1
            else:
                ai3 = s[i:i + 3]
                key = ai3 if ai3 in _GS1_VAR else ai
                if key not in _GS1_VAR:
                    break
                rest = s[i + len(key):]
                val = rest.split('\x1d')[0][:_GS1_VAR[key]]
                parts[key] = val
                i += len(key) + len(val)
    gtin = parts.get('01') or parts.get('02')
    if not gtin:
        return None
    out = {'gtin': gtin, 'lot': parts.get('10', ''), 'serial': parts.get('21', ''), 'expiry': None, 'weight': None}
    exp = parts.get('17') or parts.get('15')
    if exp and len(exp) == 6 and exp.isdigit():
        y, m, d = 2000 + int(exp[:2]), int(exp[2:4]), int(exp[4:6])
        try:
            if d == 0:
                nxt = date(y + (m // 12), m % 12 + 1, 1)
                out['expiry'] = nxt - timedelta(days=1)
            else:
                out['expiry'] = date(y, m, d)
        except ValueError:
            pass
    for k, v in parts.items():
        if len(k) == 4 and k.startswith('310') and v.isdigit():
            out['weight'] = Decimal(v) / (10 ** int(k[3]))
    return out


def gtin_candidates(gtin):
    g = (gtin or '').lstrip()
    out = [g]
    if len(g) == 14 and g.startswith('0'):
        out.append(g[1:])
        if g.startswith('00'):
            out.append(g[2:])
    return out


def find_gs1(code, store=None):
    from ZeoMasters.models import Product
    if not settings().gs1:
        return None
    g = gs1_parse(code)
    if not g:
        return None
    p = Product.objects.filter(barcode__in=gtin_candidates(g['gtin']), is_active=True).first()
    if p is None:
        return None
    return {'product': p, 'qty': g['weight'] or Decimal(1), 'uom': None, 'factor': Decimal(1), 'lot': g['lot'], 'serial': g['serial'],
            'expiry': g['expiry'].isoformat() if g['expiry'] else None, 'scale': 'weight' if g['weight'] else None}


# ------------------------------------------------------------------ the lines of a sale (extended warranties, tickets)
def after_lines(sale, lines_data, made):
    """links made after the lines are saved: an extended warranty line to the serial-numbered line it covers; a ticket line to its event"""
    for x, ln in zip(lines_data, made):
        k = x.get('warranty_for')
        if k not in (None, '') and str(k).lstrip('-').isdigit() and 0 <= int(k) < len(made):
            must(WarrantyPlan.objects.filter(product_id=ln.product_id, is_active=True).exists(), f'{ln.name} is not an extended warranty.', 'lines')
            target = made[int(k)]
            must(target.serial, f'{ln.name}: the item it covers needs its serial number.', 'lines')
            ln.warranty_for = target
            ln.save(update_fields=['warranty_for'])
        if x.get('event') and sale.kind == 'return':   # a ticket given back: its event, so the ticket is voided
            ln.answers = list(ln.answers or []) + [{'event': int(x['event'])}]
            ln.save(update_fields=['answers'])
        elif x.get('event') and sale.kind == 'sale':
            e = TicketEvent.objects.select_for_update().filter(pk=x['event'], is_active=True).first()
            must(e is not None, 'The event is not on sale.', 'lines')
            must(ln.product_id == e.product_id, f'{ln.name} is not the ticket of {e.name}.', 'lines')
            q = int(abs(ln.qty))
            must(not e.capacity or e.sold + q <= e.capacity, f'{e.name}: only {max(0, e.capacity - e.sold)} ticket(s) left.', 'lines')
            ln.answers = list(ln.answers or []) + [{'event': e.pk}]
            ln.save(update_fields=['answers'])


def _event_of(ln):
    for a in ln.answers or []:
        if isinstance(a, dict) and a.get('event'):
            return a['event']
    return None


# ------------------------------------------------------------------ after a finished sale
def on_complete(sale, user=None):
    """warranties registered, tickets issued, the next-visit coupon, the Scan & Go basket paid, a repair collected"""
    for fn in (_warranties, _tickets, _next_coupon, _go_paid, _repair_paid):
        try:
            with transaction.atomic():
                fn(sale)
        except POSError:
            raise
        except Exception:   # noqa: BLE001
            log.exception('POS: %s after sale %s', fn.__name__, sale.number)


def _warranties(sale):
    if not linked(app(), 'ZeoSales') or not feature('warranty'):
        return
    from ZeoSales.models import ItemWarranty, Warranty
    from .services import walkin
    on = sale.business_date
    lines = list(sale.lines.select_related('product'))
    if sale.kind == 'return':
        for ln in lines:
            if ln.serial and ln.product_id:
                for w in Warranty.objects.filter(product_id=ln.product_id, serial=ln.serial, end__gte=on):
                    w.end = on
                    w.claims = list(w.claims or []) + [{'date': on.isoformat(), 'fault': 'Returned', 'action': f'Returned on {sale.number}'}]
                    w.save(update_fields=['end', 'claims'])
        return
    partner = sale.customer or walkin(sale.store)
    for ln in lines:
        if not (ln.serial and ln.product_id):
            continue
        iw = ItemWarranty.objects.filter(product_id=ln.product_id).first()
        extra = sum((WarrantyPlan.objects.get(product_id=x.product_id).months for x in lines if x.warranty_for_id == ln.pk
                     and WarrantyPlan.objects.filter(product_id=x.product_id).exists()), 0)
        months = (iw.months if iw else 0) + extra
        if not months:
            continue
        end = _add_months(on, months) - timedelta(days=1)
        Warranty.objects.create(product_id=ln.product_id, serial=ln.serial, partner=partner, start=on, end=end,
                                claims=[{'date': on.isoformat(), 'fault': '', 'action': f'Sold at the till – receipt {sale.number}'
                                         + (f' with {extra} months extended warranty' if extra else '')}])
        ln.warranty_until = end
        ln.save(update_fields=['warranty_until'])


def _add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    import calendar
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def warranty_lookup(serial):
    must((serial or '').strip(), 'Scan or type the serial number.', 'serial')
    if not linked(app(), 'ZeoSales'):
        raise POSError('Warranties are kept in Sales – activate Sales.')
    from ZeoSales.models import Warranty
    from ZeoSales.services import warranty_status
    w, text = warranty_status(serial)
    sold = SaleLine.objects.filter(serial__iexact=serial.strip(), sale__kind='sale', sale__status='done').select_related('sale').order_by('-sale__at').first()
    out = {'serial': serial.strip(), 'text': text, 'found': w is not None, 'sold_on': sold.sale.number if sold else None}
    if w is not None:
        out.update({'id': w.pk, 'item': str(w.product), 'customer': str(w.partner), 'start': w.start.isoformat(), 'end': w.end.isoformat(),
                    'valid': w.end >= timezone.localdate(), 'claims': [c for c in w.claims or [] if c.get('fault')]})
    out['repairs'] = [{'number': r.number, 'status': r.get_status_display(), 'at': r.received_at.date().isoformat()}
                      for r in RepairOrder.objects.filter(serial__iexact=serial.strip())[:10]]
    return out


def warranty_claim(serial, fault, action=''):
    from ZeoSales.models import Warranty
    from ZeoSales.services import add_claim
    w = Warranty.objects.filter(serial__iexact=(serial or '').strip()).order_by('-start').first()
    must(w is not None, 'Not sold by us (no warranty record).', 'serial')
    add_claim(w, fault, action)
    return warranty_lookup(serial)


def _tickets(sale):
    if not feature('tickets'):
        return
    st = settings()
    for ln in sale.lines.all():
        ev = _event_of(ln)
        if not ev:
            continue
        e = TicketEvent.objects.select_for_update().get(pk=ev)
        if sale.kind == 'return':
            n = int(abs(ln.qty))
            orig = sale.original
            for t in Ticket.objects.filter(event=e, sale=orig, status='valid')[:n] if orig else []:
                t.status = 'void'
                t.save(update_fields=['status'])
                e.sold = max(0, e.sold - 1)
            e.save(update_fields=['sold'])
            continue
        for _ in range(int(ln.qty)):
            Ticket.objects.create(code=f'{st.ticket_prefix}{secrets.token_hex(5).upper()}', event=e, sale=sale, holder=sale.customer_name[:120])
            e.sold += 1
        e.save(update_fields=['sold'])


def tickets_of(sale):
    return [{'code': t.code, 'event': t.event.name, 'event_ar': t.event.name_ar, 'at': timezone.localtime(t.event.starts_at).strftime('%d/%m/%Y %H:%M'),
             'place': t.event.place, 'status': t.status} for t in Ticket.objects.filter(sale=sale).select_related('event')]


def ticket_check(code, who=''):
    """at the door: a ticket's QR code – admitted once"""
    t = Ticket.objects.select_for_update().filter(code=(code or '').strip().upper()).select_related('event').first()
    must(t is not None, 'Not a ticket of ours.', 'code')
    must(t.status != 'void', f'{t.code} was refunded (voided).', 'code')
    must(t.status != 'used', f'{t.code} was used already at {timezone.localtime(t.used_at):%d/%m %H:%M} ({t.used_by}).', 'code')
    t.status, t.used_at, t.used_by = 'used', timezone.now(), (who or '')[:60]
    t.save(update_fields=['status', 'used_at', 'used_by'])
    return {'code': t.code, 'event': str(t.event), 'holder': t.holder, 'ok': True}


def _next_coupon(sale):
    """a promotion marked "next visit": a bill that qualifies gets a coupon printed on its receipt"""
    if sale.kind != 'sale' or not feature('promotions'):
        return
    on = sale.business_date
    for p in Promotion.objects.filter(is_active=True, next_order=True).filter(Q(stores=sale.store) | Q(stores__isnull=True)).filter(
            Q(start__isnull=True) | Q(start__lte=on)).filter(Q(end__isnull=True) | Q(end__gte=on)).distinct():
        if p.min_amount and sale.total < p.min_amount:
            continue
        if p.max_uses and p.used >= p.max_uses:
            continue
        member = None
        try:
            from .models import LoyaltyMember
            member = LoyaltyMember.objects.filter(customer_id=sale.customer_id).first() if sale.customer_id else None
        except Exception:   # noqa: BLE001
            member = None
        Voucher.objects.create(code=f'NX{secrets.token_hex(4).upper()}', member=member, amount=p.value if p.kind == 'amount' else D0,
                               percent=p.value if p.kind != 'amount' else D0, min_amount=D0, expires=on + timedelta(days=p.next_valid_days or 30),
                               reason=f'next visit {sale.number}'[:60])
        Promotion.objects.filter(pk=p.pk).update(used=p.used + 1)
        break


def coupons_of(sale):
    return [{'code': v.code, 'amount': float(v.amount), 'percent': float(v.percent), 'expires': v.expires.isoformat() if v.expires else None}
            for v in Voucher.objects.filter(reason=f'next visit {sale.number}'[:60])]


# ------------------------------------------------------------------ Scan & Go
def _code():
    alphabet = 'ACDEFGHJKLMNPQRTUVWXY34679'
    while True:
        c = ''.join(secrets.choice(alphabet) for _ in range(6))
        if not GoBasket.objects.filter(code=c).exists():
            return c


def _gross(p, store):
    from .services import inclusive, tax_for
    price = store_price(p, store)
    _, rate = tax_for(p)
    return price if inclusive() else r2(price * (1 + rate / 100))


def go_item(store, code):
    from .services import find_item
    must(store.scan_go and feature('scan_go'), 'Scan & Go is not open in this store.')
    x = find_gs1(code, store) or find_item(code, store)
    must(x is not None, 'Not found – please ask at the till.', 'code')
    p = x['product']
    gross = _gross(p, store)
    from .more import item_available
    ok, why = item_available(store, p)
    must(ok, why, 'code')
    return {'product': p.pk, 'name': p.name, 'name_ar': getattr(p, 'name_ar', '') or '', 'price': float(gross), 'qty': float(x['qty']),
            'weighed': bool(x.get('scale'))}


def go_basket(store, data):
    """the customer's basket priced again here (never the phone's prices) – a code to pay at the till or the kiosk"""
    from ZeoMasters.models import Product
    must(store.scan_go and feature('scan_go'), 'Scan & Go is not open in this store.')
    lines, total = [], D0
    for x in (data.get('lines') or [])[:80]:
        if not str(x.get('product') or '').isdigit():
            continue
        p = Product.objects.filter(pk=x['product'], is_active=True, is_sold=True).first()
        if p is None:
            continue
        qty = max(Decimal('0.001'), min(Decimal(99), dec(x.get('qty') or 1)))
        price = _gross(p, store)
        amt = r2(price * qty)
        lines.append({'product': p.pk, 'name': p.name, 'qty': float(qty), 'price': float(price), 'total': float(amt)})
        total += amt
    must(lines, 'Your basket is empty.')
    b = GoBasket.objects.create(code=_code(), store=store, lines=lines, total=total, name=(data.get('name') or '')[:80], phone=(data.get('phone') or '')[:30])
    return {'code': b.code, 'total': float(total), 'lines': lines}


def go_load(code, store):
    GoBasket.objects.filter(status='open', created_at__lt=timezone.now() - timedelta(hours=4)).update(status='expired')
    b = GoBasket.objects.filter(code=(code or '').strip().upper().replace('GO-', '')).first()
    must(b is not None, 'No Scan & Go basket with this code.', 'code')
    must(b.store_id == store.pk, f'This basket is for {b.store}.', 'code')
    must(b.status == 'open', f'Basket {b.code} is {b.get_status_display().lower()}.', 'code')
    return {'code': b.code, 'lines': b.lines, 'total': float(b.total), 'name': b.name, 'phone': b.phone}


def _go_paid(sale):
    if sale.go_code and sale.kind == 'sale':
        GoBasket.objects.filter(code=sale.go_code, status='open').update(status='paid', sale=sale)


# ------------------------------------------------------------------ repairs
def repair_save(data, store, user=None):
    must(feature('repairs'), 'Repairs are switched off (POS settings › Features).')
    r = RepairOrder.objects.filter(pk=data['id']).first() if data.get('id') else None
    new = r is None
    if new:
        st = settings()
        r = RepairOrder(store=store, promised_on=timezone.localdate() + timedelta(days=st.repair_days))
        r.number = app().next_number('repair', 'REP', on=getattr(r, 'date', None))
    for k in ('name', 'phone', 'item', 'serial', 'fault', 'accessories', 'technician', 'note'):
        if k in data:
            setattr(r, k, str(data.get(k) or '')[:RepairOrder._meta.get_field(k).max_length])
    for k in ('estimate', 'charge'):
        if k in data:
            setattr(r, k, r2(data.get(k)))
    if data.get('customer'):
        r.customer_id = int(data['customer'])
    if data.get('product'):
        r.product_id = int(data['product'])
    if 'approved' in data:
        r.approved = bool(data['approved'])
    if data.get('promised_on'):
        try:
            r.promised_on = date.fromisoformat(str(data['promised_on'])[:10])
        except ValueError:
            raise POSError('The ready-by date is not a date.', 'promised_on')
    must(r.name and r.phone, 'The customer name and mobile.', 'name')
    must(r.item, 'What is the item?', 'item')
    must(r.fault, 'What is the fault?', 'fault')
    if r.serial and linked(app(), 'ZeoSales'):
        try:
            w = warranty_lookup(r.serial)
            r.under_warranty = bool(w.get('valid'))
            r.warranty_note = (w.get('text') or '')[:120]
        except POSError:
            pass
    st_new = data.get('status')
    if st_new and st_new != r.status:
        must(st_new in dict(RepairOrder._meta.get_field('status').choices), 'Unknown status.')
        must(r.status not in ('collected', 'cancelled'), f'{r.number} is {r.get_status_display().lower()}.')
        r.log = list(r.log or []) + [{'at': timezone.now().isoformat(timespec='minutes'), 'status': st_new, 'by': str(user or '')[:60]}]
        r.status = st_new
    elif new:
        r.log = [{'at': timezone.now().isoformat(timespec='minutes'), 'status': 'received', 'by': str(user or '')[:60]}]
    r.save()
    return repair_dict(r)


def repair_dict(r):
    return {'id': r.pk, 'number': r.number, 'name': r.name, 'phone': r.phone, 'item': r.item, 'serial': r.serial, 'fault': r.fault, 'accessories': r.accessories,
            'under_warranty': r.under_warranty, 'warranty_note': r.warranty_note, 'estimate': float(r.estimate), 'approved': r.approved,
            'deposit': float(r.deposit), 'charge': float(r.charge), 'status': r.status, 'status_name': r.get_status_display(), 'technician': r.technician,
            'received': timezone.localtime(r.received_at).strftime('%d/%m/%Y %H:%M') if r.received_at else '',
            'promised_on': r.promised_on.isoformat() if r.promised_on else None, 'store': str(r.store), 'log': r.log or [],
            'due': float(max(D0, (r.charge or r.estimate) - r.deposit)) if not r.under_warranty else float(max(D0, r.charge - r.deposit))}


def repairs_open(store, q=''):
    qs = RepairOrder.objects.filter(store=store).exclude(status__in=('collected', 'cancelled'))
    if q:
        qs = RepairOrder.objects.filter(store=store).filter(Q(number__icontains=q) | Q(phone__icontains=q) | Q(serial__icontains=q) | Q(name__icontains=q))
    return [repair_dict(r) for r in qs[:60]]


def _repair_paid(sale):
    """a repair line on the bill: a deposit (answers repair/deposit) or the collection (answers repair/collect)"""
    if sale.kind != 'sale':
        return
    for ln in sale.lines.all():
        for a in ln.answers or []:
            if not (isinstance(a, dict) and a.get('repair')):
                continue
            r = RepairOrder.objects.select_for_update().filter(pk=a['repair']).first()
            if r is None:
                continue
            if a.get('kind') == 'deposit':
                r.deposit += ln.total
                r.log = list(r.log or []) + [{'at': timezone.now().isoformat(timespec='minutes'), 'status': r.status, 'by': f'deposit {ln.total} on {sale.number}'}]
            else:
                r.status, r.collected_at, r.sale = 'collected', timezone.now(), sale
                r.log = list(r.log or []) + [{'at': timezone.now().isoformat(timespec='minutes'), 'status': 'collected', 'by': f'paid on {sale.number}'}]
            r.save()


# ------------------------------------------------------------------ drive-through
DRIVE_NEXT = {'order': 'pay', 'pay': 'pickup', 'pickup': 'done'}


def drive_mark(sale, stage):
    t = dict(sale.drive_times or {})
    t[stage] = timezone.now().isoformat(timespec='seconds')
    sale.drive_stage, sale.drive_times = stage, t


def drive_queue(store):
    since = timezone.now() - timedelta(hours=6)
    out = []
    for s in Sale.objects.filter(store=store, service='drive', at__gte=since).exclude(drive_stage__in=('', 'done')).exclude(status='void').order_by('at'):
        first = (s.drive_times or {}).get('order') or s.at.isoformat()
        out.append({'id': s.pk, 'number': s.number, 'call_no': s.call_no, 'car': s.car, 'stage': s.drive_stage, 'stage_name': s.get_drive_stage_display(),
                    'total': float(s.total), 'paid': s.status == 'done', 'since': first, 'times': s.drive_times or {},
                    'items': [f'{float(ln.qty):g} × {ln.name}' for ln in s.lines.all()][:12]})
    return out


def drive_step(sale, stage=None):
    must(sale.service == 'drive', f'{sale.number} is not a drive-through order.')
    nxt = stage or DRIVE_NEXT.get(sale.drive_stage)
    must(nxt in DRIVE_NEXT.values(), 'This car is served already.')
    if nxt == 'done':
        must(sale.status == 'done', f'{sale.number} is not paid yet.')
    drive_mark(sale, nxt)
    sale.save(update_fields=['drive_stage', 'drive_times'])
    return {'id': sale.pk, 'stage': sale.drive_stage}


def drive_times(f, t, store=None):
    """the speed of service: average seconds from order to pay window, to pickup, to served"""
    qs = Sale.objects.filter(service='drive', business_date__gte=f, business_date__lte=t, drive_stage='done')
    if store:
        qs = qs.filter(store=store)
    rows = {}
    for s in qs.select_related('store'):
        tt = s.drive_times or {}
        try:
            o = timezone.datetime.fromisoformat(tt['order'])
            pa = timezone.datetime.fromisoformat(tt.get('pickup') or tt['done'])
            d = timezone.datetime.fromisoformat(tt['done'])
        except (KeyError, ValueError):
            continue
        r = rows.setdefault((s.store.code, s.business_date), {'store': s.store.code, 'date': s.business_date.isoformat(), 'cars': 0, 'to_pickup': 0, 'total': 0})
        r['cars'] += 1
        r['to_pickup'] += (pa - o).total_seconds()
        r['total'] += (d - o).total_seconds()
    return [dict(r, to_pickup=round(r['to_pickup'] / r['cars']), total=round(r['total'] / r['cars'])) for r in rows.values()]


# ------------------------------------------------------------------ joined tables
def link_tables(main, others):
    from .models import Table
    must(feature('restaurant'), 'Restaurant is switched off.')
    others = [t for t in Table.objects.filter(pk__in=[int(x) for x in others or []]) if t.pk != main.pk]
    must(others, 'Choose the tables to join.')
    for t in others:
        must(t.floor_id == main.floor_id, f'{t.code} is on another floor.')
        must(t.status in ('free', 'reserved') or t.linked_to_id == main.pk, f'{t.code} has guests – merge the bills instead.')
        t.linked_to, t.status = main, main.status if main.status != 'free' else 'seated'
        t.save(update_fields=['linked_to', 'status'])
    if main.status == 'free':
        main.status, main.seated_at = 'seated', timezone.now()
        main.save(update_fields=['status', 'seated_at'])
    return {'table': main.pk, 'joined': [t.pk for t in others], 'seats': main.seats + sum(t.seats for t in others)}


def unlink_tables(main):
    from .models import Table
    n = Table.objects.filter(linked_to=main).update(linked_to=None, status='dirty')
    return {'table': main.pk, 'released': n}


# ------------------------------------------------------------------ tip after payment
def tip_after(sale, amount, cashier):
    st = settings()
    must(st.tip_after_payment and feature('controls'), 'Tips after payment are switched off (POS settings).')
    must(sale.kind == 'sale' and sale.status == 'done', 'Only a paid bill takes a tip.')
    must(sale.shift_id and sale.shift.status == 'open', 'The shift of this bill is closed – the tip can no longer be added.')
    amount = r2(amount)
    must(amount > 0, 'The tip amount.', 'amount')
    must(amount <= max(sale.total, Decimal(1)), 'The tip is more than the bill.', 'amount')
    p = sale.payments.select_related('method').filter(method__allows_tip=True).exclude(method__kind='cash').first()
    must(p is not None, 'The bill was not paid by a method that takes tips (card).')
    p.tip += amount
    p.save(update_fields=['tip'])
    sale.tip += amount
    sale.save(update_fields=['tip'])
    audit('tip', f'{sale.number}: tip {amount:,.2f} added after payment by {cashier}.', None, sale.shift_id or 0)
    return {'number': sale.number, 'tip': float(sale.tip)}


# ------------------------------------------------------------------ alerts
LIMITS = {'void': ('alert_voids', 'voids'), 'no_sale': ('alert_nosales', 'drawer openings without a sale'), 'void_line': ('alert_lines', 'lines taken off')}


def live_alert(kind, shift_id):
    """the moment a till goes over a limit in a shift: one alert (in ZEO and by email)"""
    if kind not in LIMITS or not shift_id or not feature('alerts'):
        return None
    st = settings()
    field, words = LIMITS[kind]
    limit = getattr(st, field) or 0
    if not limit:
        return None
    from .models import POSEvent
    n = POSEvent.objects.filter(model=f'audit.{kind}', object_id=shift_id).count()
    if n != limit + 1:
        return None
    sh = Shift.objects.filter(pk=shift_id).select_related('store', 'register', 'cashier').first()
    if sh is None:
        return None
    return raise_alert(kind, f'{sh.register} – {sh.cashier}: {n} {words} in shift {sh.number} (limit {limit}).', sh)


def raise_alert(kind, text, shift=None):
    st = settings()
    a = PosAlert.objects.create(kind=kind, text=text[:300], shift=shift, store=shift.store if shift else None, register=shift.register if shift else None,
                                cashier=shift.cashier if shift else None)
    try:
        ap = app()
        ap.tell(ap.users_with_role('pos_manager'), 'POS alert', text, 'posalert', a.pk, text[:60], ap.page + f'r/posalert/{a.pk}', summary=text[:200])
    except Exception:   # noqa: BLE001
        log.exception('POS: alert not shown')
    to = [x.strip() for x in (st.alert_emails or '').replace(';', ',').split(',') if '@' in x]
    if to:
        try:
            if app().send_mail(to, _msg('POS alert – {0}', shift.store if shift else 'ZEO POS'), (_msg(text) if isinstance(text, str) and '{' not in text else text) + '\n\nZEO POS'):   # v1.106.16 (QA 11)
                a.emailed = ', '.join(to)[:250]
                a.save(update_fields=['emailed'])
        except Exception:   # noqa: BLE001
            log.exception('POS: alert email')
    return a


def shift_alerts(shift, found):
    """the alerts worked out when a shift closes (refunds, discounts, voids) – kept and emailed"""
    if not feature('alerts'):
        return
    kinds = {'voids': 'void', 'refunds': 'refund', 'discounts': 'discount'}
    for f in found or []:
        k = next((v for w, v in kinds.items() if w in f), 'void')
        if PosAlert.objects.filter(shift=shift, kind=k).exists():
            continue
        raise_alert(k, f'{shift.register} – {shift.cashier}: {f} in shift {shift.number}.', shift)
    if shift.over_short and settings().close_max_diff and abs(shift.over_short) > settings().close_max_diff:
        raise_alert('close', f'{shift.register} – {shift.cashier}: closed {abs(shift.over_short):,.2f} {"over" if shift.over_short > 0 else "short"} '
                              f'in shift {shift.number}.', shift)


# ------------------------------------------------------------------ reports by email
def report_period(freq, on):
    y = on - timedelta(days=1)
    if freq == 'daily':
        return y, y
    if freq == 'weekly' and on.weekday() == 0:
        return on - timedelta(days=7), y
    if freq == 'monthly' and on.day == 1:
        return y.replace(day=1), y
    return None


def report_text(f, t):
    from .models import SalePayment
    st = settings()
    cur = st.currency
    done = Sale.objects.filter(business_date__gte=f, business_date__lte=t, status='done')
    lines = [f'ZEO POS – sales {f:%d/%m/%Y}' + (f' to {t:%d/%m/%Y}' if t != f else ''), '']
    tot = done.aggregate(n=Count('id'), s=Sum('total'), v=Sum('vat'), d=Sum('discount'))
    lines.append(f'Bills {tot["n"] or 0}   Sales {cur} {(tot["s"] or D0):,.2f}   VAT {(tot["v"] or D0):,.2f}   Discounts {(tot["d"] or D0):,.2f}')
    lines += ['', 'By store']
    for r in done.values('store__code', 'store__name').annotate(n=Count('id'), s=Sum('total')).order_by('store__code'):
        lines.append(f'  {r["store__code"]:<8} {r["store__name"][:30]:<30} {r["n"]:>6} bills  {cur} {r["s"]:>14,.2f}')
    lines += ['', 'By payment method']
    for r in SalePayment.objects.filter(sale__in=done).values('method__name').annotate(s=Sum('amount')).order_by('-s'):
        lines.append(f'  {r["method__name"][:30]:<30} {cur} {r["s"]:>14,.2f}')
    lines += ['', 'Top items']
    for r in SaleLine.objects.filter(sale__in=done.filter(kind='sale')).values('name').annotate(q=Sum('qty'), s=Sum('total')).order_by('-s')[:10]:
        lines.append(f'  {r["name"][:40]:<40} {float(r["q"]):>8g}  {cur} {r["s"]:>12,.2f}')
    al = PosAlert.objects.filter(at__date__gte=f, at__date__lte=t).count()
    lines += ['', f'Alerts: {al}', f'Voids: {Sale.objects.filter(business_date__gte=f, business_date__lte=t, status="void").count()}']
    return '\n'.join(lines)


def send_reports(on=None):
    st = settings()
    on = on or timezone.localdate()
    if not st.report_freq or not st.report_emails or not feature('alerts'):
        return 0
    p = report_period(st.report_freq, on)
    if not p:
        return 0
    to = [x.strip() for x in st.report_emails.replace(';', ',').split(',') if '@' in x]
    if not to:
        return 0
    ok = app().send_mail(to, _msg('ZEO POS sales {0}', f'{p[0]:%d/%m/%Y}' + (f' – {p[1]:%d/%m/%Y}' if p[1] != p[0] else '')), report_text(*p))   # v1.106.16 (QA 11)
    audit('report', f'Sales report {p[0]} – {p[1]} emailed to {", ".join(to)}.' if ok else 'Sales report email failed.', None, 0)
    return len(to) if ok else 0


# ------------------------------------------------------------------ electronic shelf labels
def esl_link(store):
    if not store.esl_token:
        store.esl_token = secrets.token_urlsafe(24)
        store.save(update_fields=['esl_token'])
    return store.esl_token


def shelf_refresh(store):
    """the shelf price of every item sold in the store compared with the last one sent to the labels; changes are dated"""
    from ZeoMasters.models import Product
    from .services import inclusive, tax_for
    now = timezone.now()
    have = {s.product_id: s for s in ShelfPrice.objects.filter(store=store)}
    inc = inclusive()
    changed = 0
    for p in Product.objects.filter(is_active=True, is_sold=True).select_related('tax'):
        price = store_price(p, store)
        if not inc:
            _, rate = tax_for(p)
            price = r2(price * (1 + rate / 100))
        price = r2(price)
        s = have.get(p.pk)
        if s is None:
            ShelfPrice.objects.create(store=store, product=p, price=price, was=price, changed_at=now)
            changed += 1
        elif s.price != price:
            s.was, s.price, s.changed_at = s.price, price, now
            s.save(update_fields=['was', 'price', 'changed_at'])
            changed += 1
    return changed


def esl_feed(token, since=None):
    st = Store.objects.filter(esl_token=token, is_active=True).first() if token and len(token) >= 20 else None
    if st is None:
        from django.http import Http404
        raise Http404
    key = f'zeo-pos-esl-{connection.schema_name}-{st.pk}'
    if not cache.get(key):
        shelf_refresh(st)
        cache.set(key, 1, 60)
    qs = ShelfPrice.objects.filter(store=st).select_related('product')
    if since:
        try:
            s = timezone.datetime.fromisoformat(str(since).strip().replace(' ', '+').replace('Z', '+00:00'))   # a '+' in a link arrives as a space
            qs = qs.filter(changed_at__gt=s if timezone.is_aware(s) else timezone.make_aware(s))
        except ValueError:
            pass
    cur = settings().currency
    return {'store': st.code, 'currency': cur, 'at': timezone.now().isoformat(),   # to the microsecond: the next ?since= misses nothing and repeats nothing
            'items': [{'barcode': x.product.barcode or '', 'sku': x.product.code or x.product.number or '', 'name': x.product.name,
                       'name_ar': getattr(x.product, 'name_ar', '') or '', 'price': float(x.price), 'was': float(x.was) if x.was != x.price else None,
                       'changed_at': x.changed_at.isoformat()} for x in qs.order_by('changed_at', 'pk')[:5000]]}


# ------------------------------------------------------------------ cash machine
def cash_machine(register):
    """the till talks to the cash machine itself (on the shop network); it gets the address and the user here. The password is kept encrypted."""
    if register.cash_machine != 'cashdro' or not register.cash_machine_url or not feature('cash_machine'):
        return None
    pw = ''
    if register.cash_machine_secret:
        try:
            from Chatter.messaging import get_secret
            pw = get_secret(register.cash_machine_secret)
        except Exception:   # noqa: BLE001
            pw = ''
    return {'kind': 'cashdro', 'url': register.cash_machine_url.rstrip('/'), 'user': register.cash_machine_user, 'password': pw}


def keep_secret(register):
    v = register.cash_machine_secret or ''
    if v and not v.startswith('gAAAA'):
        from Chatter.messaging import put_secret
        register.cash_machine_secret = put_secret(v)


# ------------------------------------------------------------------ the daily job
def daily():
    out = {'reports': send_reports()}
    if feature('esl'):
        out['shelf_changes'] = sum(shelf_refresh(s) for s in Store.objects.filter(is_active=True).exclude(esl_token=''))
    out['baskets_expired'] = GoBasket.objects.filter(status='open', created_at__lt=timezone.now() - timedelta(hours=4)).update(status='expired')
    return out
