"""v1.96.0 international purchase options (#247): punch-out catalogues (cXML 1.2 PunchOutSetupRequest / PunchOutOrderMessage), vendor-managed
inventory, EDI with suppliers and customers (ANSI X12 850 / 855 / 856 / 810 and UN/EDIFACT ORDERS / INVOIC)."""
import json
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal
from xml.sax.saxutils import escape as x

from django.db import transaction
from django.utils import timezone

from .models import EdiMessage, EdiPartner, Order, OrderLine, PunchoutCatalog, VmiAgreement

D0 = Decimal(0)


class PurIntlError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(c, msg, field=None):
    if not c:
        raise PurIntlError(msg, field)


def _http_xml(url, body, timeout=30):
    """(status, text) – replaced in tests"""
    # v1.101.2 an address that is not a web address is a message (it ended "Open the catalogue" in a server error)
    must(str(url or '').lower().startswith(('http://', 'https://')), f'"{url}" is not a web address (https://…) – correct the catalogue address.', 'url')
    req = urllib.request.Request(url, data=body.encode(), method='POST', headers={'Content-Type': 'text/xml; charset=UTF-8'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.code, ''
    except urllib.error.URLError as e:
        raise PurIntlError(f'The supplier could not be reached: {e.reason}')
    except (ValueError, OSError) as e:   # v1.101.2 a timeout, a reset connection
        raise PurIntlError(f'The supplier could not be reached: {e}')


def _secret(cat):
    from AISettings.service import decrypt_key
    return decrypt_key(cat.secret_enc) if cat.secret_enc else ''


# ------------------------------------------------------------------ punch-out
def setup_request(cat, user, return_url, cookie=None):
    """the cXML PunchOutSetupRequest: who we are, the shared secret, where the cart comes back"""
    cookie = cookie or uuid.uuid4().hex
    now = timezone.now().strftime('%Y-%m-%dT%H:%M:%S%z')
    email = getattr(user, 'email', '') or ''
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE cXML SYSTEM "http://xml.cxml.org/schemas/cXML/1.2.014/cXML.dtd">'
           f'<cXML payloadID="{uuid.uuid4().hex}@zeo" timestamp="{now}"><Header>'
           f'<From><Credential domain="{x(cat.from_domain)}"><Identity>{x(cat.from_identity)}</Identity></Credential></From>'
           f'<To><Credential domain="{x(cat.from_domain)}"><Identity>{x(cat.to_identity or "")}</Identity></Credential></To>'
           f'<Sender><Credential domain="{x(cat.from_domain)}"><Identity>{x(cat.from_identity)}</Identity><SharedSecret>{x(_secret(cat))}</SharedSecret></Credential>'
           f'<UserAgent>ZEO Books</UserAgent></Sender></Header><Request><PunchOutSetupRequest operation="create">'
           f'<BuyerCookie>{cookie}</BuyerCookie><Extrinsic name="UserEmail">{x(email)}</Extrinsic>'
           f'<BrowserFormPost><URL>{x(return_url)}</URL></BrowserFormPost></PunchOutSetupRequest></Request></cXML>')
    return cookie, xml


def start(cat, user, return_url):
    """→ (buyer cookie, the supplier's start page)"""
    must(cat.is_active, f'{cat} is switched off.')
    cookie, xml = setup_request(cat, user, return_url)
    st, text = _http_xml(cat.url, xml)
    must(st == 200 and text, f'The supplier answered {st}.')
    try:
        root = ET.fromstring(text.split('?>', 1)[-1] if text.startswith('<?xml') else text)
    except ET.ParseError:   # v1.101.2 not cXML (a web page, an error page)
        raise PurIntlError('The supplier did not answer in cXML – check the catalogue address.')
    status = root.find('.//Status')
    must(status is None or status.get('code') in ('200', '201'), f'Punch-out refused: {status.get("code") if status is not None else ""} {status.get("text") if status is not None else ""}')
    url = root.findtext('.//StartPage/URL')
    must(url, 'The supplier sent no start page.')
    oc = dict(cat.open_cookies or {})
    oc[cookie] = getattr(user, 'pk', None)
    cat.open_cookies = dict(list(oc.items())[-50:])
    cat.save(update_fields=['open_cookies'])
    return cookie, url


def returned_cart(cat, cxml):
    """the cart the supplier's page posts back: only for a session we opened (its buyer cookie), once.
    v1.107.2 (QA 7/16): the session is closed only when the order is made – a cart with a line that could not be read (quantity "abc",
    price 1e30, an empty cart) closed it first, so the cart was lost and the buyer had to start again; the catalogue row is locked so
    the same cart posted twice at once makes one order"""
    try:
        root = ET.fromstring(_strip_doctype(cxml))
    except ET.ParseError:   # v1.101.2 text that is not cXML: a message (it was a server error)
        raise PurIntlError('This is not a cXML cart (PunchOutOrderMessage).', 'cxml')
    cookie = (root.findtext('.//BuyerCookie') or '').strip()
    _cart_lines(root)   # every line readable before anything is changed
    from django.contrib.auth import get_user_model
    with transaction.atomic():
        cat = type(cat).objects.select_for_update().get(pk=cat.pk)
        oc = dict(cat.open_cookies or {})
        must(cookie and cookie in oc, 'This cart is not from a punch-out session we opened.')
        user = get_user_model().objects.filter(pk=oc.pop(cookie)).first()
        out = cart_to_po(cat, cxml, user)
        cat.open_cookies = oc
        cat.save(update_fields=['open_cookies'])
    return out


_MAX = Decimal('999999999')


def _cart_lines(root):
    """v1.107.2 (QA 7/16) the lines of a cart, checked: a quantity above 0, a price of 0 or more, both plain numbers of a sensible size
    (a negative quantity made a negative order line; NaN, 1e30 or "abc" ended in "The cart could not be read")"""
    from decimal import InvalidOperation
    items = root.findall('.//ItemIn')
    must(items, 'The cart is empty.')
    out = []
    for n, it in enumerate(items, 1):
        part = (it.findtext('ItemID/SupplierPartID') or '').strip()
        desc = (it.findtext('ItemDetail/Description') or part).strip()
        try:
            price = Decimal((it.findtext('ItemDetail/UnitPrice/Money') or '0').strip() or 0)
            qty = Decimal((it.get('quantity') or '1').strip())
        except (InvalidOperation, ValueError):
            raise PurIntlError(f'Line {n} ({part or desc}): the quantity and the price are numbers.')
        must(qty.is_finite() and price.is_finite(), f'Line {n} ({part or desc}): the quantity and the price are numbers.')
        must(0 < qty <= _MAX, f'Line {n} ({part or desc}): the quantity is more than 0.')
        must(0 <= price <= _MAX, f'Line {n} ({part or desc}): the price is 0 or more and below 1,000,000,000.')
        out.append((part, desc, qty, price))
    return out


def _strip_doctype(text):
    t = text.strip()
    if t.startswith('<?xml'):
        t = t.split('?>', 1)[1]
    if '<!DOCTYPE' in t:
        a = t.index('<!DOCTYPE')
        t = t[:a] + t[t.index('>', a) + 1:]
    return t


@transaction.atomic
def cart_to_po(cat, cxml, user=None, warehouse=None):
    """the PunchOutOrderMessage of the supplier's cart → a draft purchase order (items by the supplier part id / item code)"""
    from ZeoMasters.models import Product
    try:
        root = ET.fromstring(_strip_doctype(cxml))
    except ET.ParseError:   # v1.101.2 text that is not cXML: a message (it was a server error)
        raise PurIntlError('This is not a cXML cart (PunchOutOrderMessage).', 'cxml')
    lines = _cart_lines(root)   # v1.107.2 checked lines
    o = Order.objects.create(supplier=cat.supplier, date=timezone.localdate(), buyer=user, warehouse=warehouse, supplier_ref=f'Punch-out {cat.name}'[:60])
    unknown = []
    for part, desc, qty, price in lines:
        p = Product.objects.filter(code=part).first() or Product.objects.filter(number=part).first() or Product.objects.filter(barcode=part).first()
        if p is None:
            unknown.append(part)
        OrderLine.objects.create(order=o, product=p, description=desc[:255], qty=qty, price=price, price_source=f'Punch-out {cat.name}'[:200])
    from . import services as S
    S.totals(o)
    return o, unknown


# ------------------------------------------------------------------ vendor-managed inventory
def vmi_view(ag):
    """what the supplier sees: each item's stock, open orders, min / max and the quantity to send"""
    from ZeoInventory import services as IS
    from ZeoMasters.models import Product
    out = []
    for it in ag.items or []:
        p = Product.objects.filter(pk=it.get('product')).first()
        if p is None:
            continue
        oh = Decimal(IS.on_hand(p, ag.warehouse))
        on_order = sum((Decimal(l.qty) - Decimal(l.received) for l in OrderLine.objects.filter(product=p, order__supplier=ag.supplier,
                                                                                               order__status__in=('draft', 'approval', 'approved', 'sent', 'part_received'))), D0)
        mn, mx = Decimal(str(it.get('min') or 0)), Decimal(str(it.get('max') or 0))
        send = mx - oh - on_order if oh + on_order < mn else D0
        out.append({'product': p, 'item': str(p), 'on_hand': oh, 'on_order': on_order, 'min': mn, 'max': mx, 'to_send': max(D0, send)})
    return out


@transaction.atomic
def vmi_propose(ag, user=None, qtys=None):
    """the supplier's replenishment (its quantities or what the min / max gives) as a purchase order – approved at once when the agreement says so"""
    rows = [r for r in vmi_view(ag) if (Decimal(str((qtys or {}).get(str(r['product'].pk), r['to_send']))) > 0)]
    must(rows, 'Nothing is below its minimum.')
    o = Order.objects.create(supplier=ag.supplier, date=timezone.localdate(), warehouse=ag.warehouse, supplier_ref='VMI replenishment', buyer=user)
    for r in rows:
        q = Decimal(str((qtys or {}).get(str(r['product'].pk), r['to_send'])))
        ln = OrderLine(order=o, product=r['product'], description=str(r['product']), qty=q)
        from . import services as S
        S.price_line(ln)
        ln.save()
    S.totals(o)
    if ag.auto_approve:
        Order.objects.filter(pk=o.pk).update(status='approved')
        o.refresh_from_db()
    ag.last_proposal = timezone.now()
    ag.save(update_fields=['last_proposal'])
    return o


# ------------------------------------------------------------------ EDI
def _next(ep):
    EdiPartner.objects.filter(pk=ep.pk).update(control=ep.control + 1)
    ep.control += 1
    return ep.control


def x12_850(po, ep):
    """an ANSI X12 850 purchase order (ISA / GS / ST … SE / GE / IEA, * elements, ~ segments)"""
    n = _next(ep)
    now = datetime.now()
    segs = [f'ST*850*{n:04d}', f'BEG*00*SA*{po.number}**{po.date:%Y%m%d}', f'REF*VR*{ep.their_id}', f'DTM*002*{(po.expected_date or po.date):%Y%m%d}']
    k = 0
    for ln in po.lines.select_related('product'):
        if ln.product_id is None and not ln.description:
            continue
        k += 1
        code = ln.product.code if ln.product_id else ''
        segs.append(f'PO1*{k}*{Decimal(ln.qty):g}*EA*{Decimal(ln.price):.4f}**VP*{code}')
        segs.append(f'PID*F****{(ln.description or code)[:80].replace("*", " ").replace("~", " ")}')
    segs.append(f'CTT*{k}')
    segs.append(f'SE*{len(segs) + 1}*{n:04d}')
    isa = (f'ISA*00*          *00*          *{ep.qualifier}*{ep.our_id:<15}*{ep.qualifier}*{ep.their_id:<15}*{now:%y%m%d}*{now:%H%M}*U*00401*{n:09d}*0*P*>')
    body = [isa, f'GS*PO*{ep.our_id}*{ep.their_id}*{now:%Y%m%d}*{now:%H%M}*{n}*X*004010'] + segs + [f'GE*1*{n}', f'IEA*1*{n:09d}']
    text = '~\n'.join(body) + '~'
    EdiMessage.objects.create(partner=ep, direction='out', kind='850', control=str(n), reference=po.number, content=text)
    return text


def _x12_segments(text):
    t = text.strip()
    must(t.startswith('ISA'), 'Not an X12 interchange.')
    el = t[3]
    seg_t = t[105] if len(t) > 105 else '~'
    return [s.strip().split(el) for s in t.split(seg_t) if s.strip()], el


def x12_in(ep, text, user=None):
    """the message processed in one transaction; a refused one is still logged (as an error)"""
    try:
        with transaction.atomic():
            return _x12_in(ep, text, user)
    except PurIntlError as e:
        segs, _ = _x12_segments(text)
        st = next((s_ for s_ in segs if s_[0] == 'ST'), ['ST', '?'])
        EdiMessage.objects.create(partner=ep, direction='in', kind=st[1] if len(st) > 1 else '?', content=text, status='error', note=e.message[:255])
        raise


def _x12_in(ep, text, user=None):
    """an X12 message from the partner: 855 (PO acknowledgement), 856 (ship notice), 810 (invoice → bill in Purchase), 850 (a customer's order → sales order)"""
    segs, _ = _x12_segments(text)
    st = next((s for s in segs if s[0] == 'ST'), None)
    must(st, 'No ST segment.')
    kind = st[1]
    note, ref = '', ''
    try:
        if kind == '855':
            bak = next(s for s in segs if s[0] == 'BAK')
            ref = bak[3]
            po = Order.objects.filter(number=ref, supplier=ep.partner).first()
            must(po is not None, f'No purchase order {ref} of {ep.partner}.')
            po.supplier_ack = timezone.now()
            dtm = next((s for s in segs if s[0] == 'DTM' and s[1] in ('067', '002')), None)
            if dtm:
                po.supplier_promise = datetime.strptime(dtm[2], '%Y%m%d').date()
            po.supplier_note = f'EDI 855: {"accepted" if bak[2] in ("AC", "AD") else "changed / rejected (" + bak[2] + ")"}'
            po.save(update_fields=['supplier_ack', 'supplier_promise', 'supplier_note'])
            note = po.supplier_note
        elif kind == '856':
            prf = next((s for s in segs if s[0] == 'PRF'), None)
            ref = prf[1] if prf else ''
            po = Order.objects.filter(number=ref, supplier=ep.partner).first()
            must(po is not None, f'No purchase order {ref} of {ep.partner}.')
            lines = [s for s in segs if s[0] == 'SN1']
            po.supplier_note = f'EDI 856: shipped {sum(Decimal(s[2]) for s in lines):g} units in {len(lines)} line(s)'[:255]
            po.save(update_fields=['supplier_note'])
            note = po.supplier_note
        elif kind == '810':
            big = next(s for s in segs if s[0] == 'BIG')
            ref = big[2]
            po = Order.objects.filter(number=big[4] if len(big) > 4 else '', supplier=ep.partner).first()
            amt = next((Decimal(s[1]) / 100 for s in segs if s[0] == 'TDS'), D0)
            from ZeoMasters.models import PortalUpload
            pu = PortalUpload.objects.create(partner=ep.partner, order_number=(big[4] if len(big) > 4 else '')[:30], reference=ref[:60],
                                             date=datetime.strptime(big[1], '%Y%m%d').date(), amount=amt, note='EDI 810')
            note = f'Invoice {ref} for {amt:,.2f} received – enter it as a bill (Purchase › Supplier invoices)'
            ref = ref or str(pu.pk)
        elif kind == '850':
            beg = next(s for s in segs if s[0] == 'BEG')
            ref = beg[3]
            from ZeoMasters.models import Product
            from ZeoSales.models import Order as SO, OrderLine as SOL
            so = SO.objects.create(partner=ep.partner, date=timezone.localdate(), reference=f'EDI PO {ref}'[:60])
            for s in segs:
                if s[0] == 'PO1':
                    code = s[7] if len(s) > 7 else ''
                    p = Product.objects.filter(code=code).first()
                    SOL.objects.create(order=so, product=p, description=code, qty=Decimal(s[2]), price=Decimal(s[4] or 0))
            from ZeoSales import services as SS
            SS.totals(so)
            note = f'Sales order (quotation) {so.pk} from the customer\'s PO {ref}'
        else:
            must(False, f'Message {kind} is not read.')
        EdiMessage.objects.create(partner=ep, direction='in', kind=kind, control=st[2] if len(st) > 2 else '', reference=ref, content=text, note=note[:255])
        return kind, note
    except PurIntlError:
        raise


def edifact_orders(po, ep):
    """a UN/EDIFACT D.96A ORDERS message (UNB … UNZ, + elements, ' segments)"""
    n = _next(ep)
    now = datetime.now()
    segs = [f"UNH+{n}+ORDERS:D:96A:UN", f"BGM+220+{po.number}+9", f"DTM+137:{po.date:%Y%m%d}:102", f"NAD+BY+{ep.our_id}::91", f"NAD+SU+{ep.their_id}::92"]
    k = 0
    for ln in po.lines.select_related('product'):
        if ln.product_id is None:
            continue
        k += 1
        segs += [f"LIN+{k}++{ln.product.code}:SA", f"QTY+21:{Decimal(ln.qty):g}", f"PRI+AAA:{Decimal(ln.price):.4f}"]
    segs += ["UNS+S", f"CNT+2:{k}", f"UNT+{len(segs) + 3}+{n}"]
    text = f"UNA:+.? 'UNB+UNOC:3+{ep.our_id}+{ep.their_id}+{now:%y%m%d}:{now:%H%M}+{n}'" + "'".join(segs) + f"'UNZ+1+{n}'"
    EdiMessage.objects.create(partner=ep, direction='out', kind='ORDERS', control=str(n), reference=po.number, content=text)
    return text


def edifact_in(ep, text):
    """ORDRSP (order response) and INVOIC (invoice) of a supplier"""
    t = text.strip()
    if t.startswith('UNA'):
        t = t[9:]
    segs = [s.split('+') for s in t.split("'") if s.strip()]
    unh = next((s for s in segs if s[0] == 'UNH'), None)
    must(unh, 'No UNH segment.')
    kind = unh[2].split(':')[0]
    bgm = next((s for s in segs if s[0] == 'BGM'), None)
    ref = bgm[2] if bgm and len(bgm) > 2 else ''
    note = ''
    if kind == 'ORDRSP':
        po = Order.objects.filter(number=ref, supplier=ep.partner).first()
        must(po is not None, f'No purchase order {ref} of {ep.partner}.')
        po.supplier_ack = timezone.now()
        po.supplier_note = 'EDIFACT ORDRSP: ' + ('accepted' if bgm and len(bgm) > 3 and bgm[3] in ('29', '9') else 'changed')
        po.save(update_fields=['supplier_ack', 'supplier_note'])
        note = po.supplier_note
    elif kind == 'INVOIC':
        moa = next((s for s in segs if s[0] == 'MOA' and s[1].startswith('77:')), None)
        note = f'Invoice {ref} for {Decimal(moa[1].split(":")[1]) if moa else 0:,.2f} received'
    else:
        must(False, f'Message {kind} is not read.')
    EdiMessage.objects.create(partner=ep, direction='in', kind=kind, control=unh[1], reference=ref, content=text, note=note[:255])
    return kind, note
