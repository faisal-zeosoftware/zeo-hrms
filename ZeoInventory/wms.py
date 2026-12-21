"""v1.105.3 warehouse: pallets and containers (LPN / SSCC-18), the receipt route (one, two or three steps), the quality check on
receipt without Manufacturing, projected stock and available to promise by date, warnings of lots close to expiry, slow-moving and
dead stock, and customer consignment usage (delivered from the consignment warehouse and invoiced)."""
import datetime
import logging
import math
from collections import defaultdict
from decimal import Decimal

from django.apps import apps
from django.db import transaction
from django.db.models import Max, Min, Q, Sum
from django.utils import timezone

log = logging.getLogger(__name__)
Z = Decimal('0')
PAGE = '/main-sidebar/zeo-inventory/'


def _S():
    from . import services
    return services


def _M():
    from . import models
    return models


def _app():
    from .app import app
    return app


def must(cond, message, field=None):
    if not cond:
        raise _S().InvError(message, field)


def _num(v):
    return Decimal(str(v or 0))


def _f(v):
    return float(Decimal(v or 0))


def _doc_number(kind):
    from .app import PREFIX
    return _app().next_number(f'doc_{kind}', PREFIX.get(kind, 'STK'))


def _new_doc(kind, wh, user=None, **kw):
    M = _M()
    return M.StockDoc.objects.create(number=_doc_number(kind), kind=kind, date=_S().today(), document_date=_S().today(), warehouse=wh,
                                     branch_id=wh.branch_id, origin_app='inventory', created_by=user if getattr(user, 'is_authenticated', False) else None, **kw)


# ------------------------------------------------------------------ bins of the receipt route
def _bin(wh, kind, code, name):
    M = _M()
    b = M.Bin.objects.filter(warehouse=wh, kind=kind, is_active=True).order_by('code').first()
    if b is None:
        b, _ = M.Bin.objects.get_or_create(warehouse=wh, code=code, defaults={'kind': kind, 'name': name})
        if b.kind != kind or not b.is_active:
            b.kind, b.is_active = kind, True
            b.save(update_fields=['kind', 'is_active'])
    return b


def input_bin(wh):
    return _bin(wh, 'receiving', 'INPUT', 'Input – received, to put away')


def qc_bin(wh):
    return _bin(wh, 'quarantine', 'QC', 'Quality check – held until passed')


def damaged_bin(wh):
    return _bin(wh, 'damaged', 'DMG', 'Damaged / rejected goods')


def storage_bin(wh, product=None, not_bin=None):
    """where goods go when put away: the put-away rule, else the first storage (or picking) bin"""
    M = _M()
    if product is not None:
        b = _S().putaway(product, wh)
        if b is not None and b.pk != getattr(not_bin, 'pk', not_bin) and b.kind not in ('receiving', 'quarantine', 'damaged'):
            return b
    qs = M.Bin.objects.filter(warehouse=wh, is_active=True, kind__in=('storage', 'picking')).order_by('kind', 'code')
    if not_bin is not None:
        qs = qs.exclude(pk=getattr(not_bin, 'pk', not_bin))
    b = qs.filter(kind='storage').first() or qs.first()
    if b is None:
        b, _ = M.Bin.objects.get_or_create(warehouse=wh, code='STOCK', defaults={'kind': 'storage', 'name': 'Stock'})
    return b


def checked_by_purchase(doc):
    """v1.105.4 a receipt Purchase made after its own quality check (Purchase › receiving in steps): not checked a second time here"""
    if doc is None or getattr(doc, 'origin_app', '') != 'purchase':
        return False
    try:
        from ZeoPurchase import services as PS
        return (PS.settings().receive_steps or '1') != '1'
    except Exception:   # noqa: BLE001
        return False


def needs_check(product, wh, doc=None):
    if checked_by_purchase(doc):
        return False
    ist = _S().item_setting(product)
    return bool(ist is not None and ist.inspect_receipt) or getattr(wh, 'receipt_steps', '1') == '3'


def route_bin(doc, ln):
    """the bin a receipt line without one goes to: the quality bin (to check), the input bin (two or three steps), else None"""
    wh = doc.warehouse
    if getattr(wh, 'kind', 'internal') != 'internal' or checked_by_purchase(doc):   # v1.105.4 Purchase's own steps did the check / put-away
        return None
    if needs_check(ln.product, wh, doc):
        return qc_bin(wh)
    if getattr(wh, 'receipt_steps', '1') in ('2', '3'):
        return input_bin(wh)
    return None


def make_putaway(wh, rows, ref, user=None, post=False, origin=''):
    """a transfer inside the warehouse from where the goods wait to where they are kept: posted at once, or a draft for the storekeeper"""
    M = _M()
    rows = [r for r in rows if _num(r['qty']) > 0]
    if not rows:
        return None
    tr = _new_doc('transfer', wh, user, to_warehouse=wh, reference=ref[:80], origin_ref=origin[:60])
    for r in rows:
        to = storage_bin(wh, r['product'], not_bin=r.get('bin'))
        M.StockDocLine.objects.create(doc=tr, product=r['product'], qty=_num(r['qty']), lot=r.get('lot') or '', serial=r.get('serial') or '',
                                      expiry=r.get('expiry'), bin=r.get('bin'), to_bin=to, container=r.get('container'), note='Put-away')
    if post:
        _S().post(tr, user)
    return tr


def _set_lot(product, lot, serial, status, only_from=None):
    LR = _M().LotRecord
    if not (lot or serial):
        return 0
    qs = LR.objects.filter(product=product, lot=lot or '', serial=serial or '')
    if only_from:
        qs = qs.filter(status__in=only_from)
    return qs.update(status=status)


def receipt_route(doc, user=None):
    """after a goods receipt: a quality check for each line to check (its lot held in quarantine), a put-away for the rest (two / three steps)"""
    M = _M()
    wh = doc.warehouse
    if getattr(wh, 'kind', 'internal') != 'internal' or checked_by_purchase(doc):
        return
    st = _S()
    inb = M.Bin.objects.filter(warehouse=wh, kind='receiving', is_active=True)
    to_put, made = [], []
    for ln in doc.lines.select_related('product', 'bin'):
        q = _num(ln.base_qty)
        if q <= 0:
            continue
        if needs_check(ln.product, wh, doc):
            ist = st.item_setting(ln.product)
            pct = Decimal(ist.sample_percent if ist is not None and ist.sample_percent else 100)
            sample = min(q, Decimal(max(1, math.ceil(q * pct / 100))))
            checks = [{'check': x.strip(), 'result': ''} for x in ((ist.check_list if ist is not None else '') or '').splitlines() if x.strip()]
            c = M.ReceiptCheck.objects.create(number=_app().next_number('qcheck', 'QC'), doc=doc, line=ln, product=ln.product, warehouse=wh, bin=ln.bin,
                                              lot=ln.lot, serial=ln.serial, expiry=ln.expiry, container=ln.container, qty=q, sample_qty=sample, checklist=checks)
            _set_lot(ln.product, ln.lot, ln.serial, 'quarantine', only_from=('available',))
            made.append(c)
        elif getattr(wh, 'receipt_steps', '1') in ('2', '3') and ln.bin_id and inb.filter(pk=ln.bin_id).exists():
            to_put.append({'product': ln.product, 'qty': q, 'lot': ln.lot, 'serial': ln.serial, 'expiry': ln.expiry, 'bin': ln.bin, 'container': ln.container})
    if to_put:
        make_putaway(wh, to_put, f'Put-away {doc.number}', user, origin=doc.number)
    if made:
        _tell_checks(made)


def _tell_checks(made):
    app = _app()
    seen = set()
    for role in ('inv_storekeeper', 'inv_manager'):
        try:
            users = app.users_with_role(role)
        except Exception:   # noqa: BLE001
            users = []
        for u in users:
            if u.pk in seen:
                continue
            seen.add(u.pk)
            for c in made:
                app.todo(u, f'Quality check {c.number}: {c.product}', 'qcheck', c.pk, f'{c.number} {c.product}', PAGE + f'r/qcheck/{c.pk}')


@transaction.atomic
def pass_check(chk, accepted, rejected=Z, results=None, reject_to='', note='', user=None):
    """the result of the check: what passed goes to stock (put away), what failed is returned to the supplier, moved to the damaged bin
    or scrapped"""
    M = _M()
    chk = M.ReceiptCheck.objects.select_for_update().get(pk=chk.pk)
    must(chk.status == 'pending', f'{chk.number} is checked already ({chk.get_status_display().lower()}).')
    accepted, rejected = _num(accepted), _num(rejected)
    must(accepted >= 0 and rejected >= 0, 'The quantities cannot be negative.')
    must(accepted + rejected == chk.qty, f'Passed and failed together must be the {chk.qty.normalize():f} received.', 'accepted')
    if rejected:
        must(reject_to in ('return', 'damaged', 'scrap'), 'Say what is done with the failed goods.', 'reject_to')
    wh, receipt = chk.warehouse, chk.doc
    if results:
        res = dict(results) if not isinstance(results, dict) else results
        chk.checklist = [{'check': x.get('check'), 'result': res.get(x.get('check'), x.get('result', ''))} for x in (chk.checklist or [])] or \
            [{'check': k, 'result': v} for k, v in res.items()]
    _set_lot(chk.product, chk.lot, chk.serial, 'available', only_from=('quarantine',))
    row = {'product': chk.product, 'lot': chk.lot, 'serial': chk.serial, 'expiry': chk.expiry, 'bin': chk.bin, 'container': chk.container}
    if accepted:
        three = getattr(wh, 'receipt_steps', '1') == '3'
        chk.putaway_doc = make_putaway(wh, [{**row, 'qty': accepted}], f'Put-away {receipt.number} (passed {chk.number})', user,
                                       post=not three, origin=receipt.number)
    if rejected:
        if reject_to == 'damaged':
            d = make_putaway(wh, [{**row, 'qty': rejected}], f'Failed {chk.number}', user, post=False, origin=receipt.number)
            d.lines.update(to_bin=damaged_bin(wh), note='Failed the quality check')
            _S().post(d, user)
        elif reject_to == 'scrap':
            d = _new_doc('scrap', wh, user, reference=f'Failed {chk.number} ({receipt.number})'[:80], origin_ref=receipt.number)
            M.StockDocLine.objects.create(doc=d, product=chk.product, qty=rejected, lot=chk.lot, serial=chk.serial, bin=chk.bin, container=chk.container,
                                          note='Failed the quality check')
            _S().post(d, user)
        else:
            d = _new_doc('return_out', wh, user, partner=receipt.partner, return_of=receipt, reference=f'Failed {chk.number} ({receipt.number})'[:80],
                         origin_ref=receipt.number)
            M.StockDocLine.objects.create(doc=d, product=chk.product, qty=rejected, lot=chk.lot, serial=chk.serial, bin=chk.bin, container=chk.container,
                                          note='Failed the quality check')
            _S().post(d, user)
        chk.reject_doc = d
    chk.accepted, chk.rejected, chk.reject_to = accepted, rejected, reject_to if rejected else ''
    chk.status = 'passed' if not rejected else ('failed' if not accepted else 'partial')
    chk.note = note or chk.note
    chk.checked_by = user if getattr(user, 'is_authenticated', False) else None
    chk.checked_at = timezone.now()
    chk.save()
    try:
        _app().close_todos('qcheck', chk.pk)
    except Exception:   # noqa: BLE001
        pass
    return chk


# ------------------------------------------------------------------ pallets and containers
def gs1_check(digits):
    total = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(digits)))
    return str((10 - total % 10) % 10)


def new_number():
    """SSCC-18 (extension 0, the GS1 company prefix, a serial, the check digit) when the prefix is set, else an LPN number"""
    C = _M().Container
    pref = ''.join(ch for ch in (_S().settings().sscc_prefix or '') if ch.isdigit())
    if pref and 6 <= len(pref) <= 11:
        n = C.objects.filter(number__startswith='0' + pref, number__regex=r'^\d{18}$').count() + 1
        while True:
            body = '0' + pref + str(n).zfill(16 - len(pref))
            num = body + gs1_check(body)
            if not C.objects.filter(number=num).exists():
                return num
            n += 1
    return _app().next_number('container', 'LPN')


def contents(c):
    """what the pallet holds: [{product, lot, serial, warehouse, bin, qty, expiry}]"""
    M = _M()
    rows = []
    for r in (M.StockMove.objects.filter(container=c).values('product_id', 'lot', 'serial', 'warehouse_id', 'bin_id')
              .annotate(q=Sum('qty'), exp=Min('expiry')).order_by('product_id', 'lot')):
        if Decimal(r['q'] or 0) > 0:
            rows.append(r)
    return rows


def refresh(c):
    """where the pallet is and what state it is in, from its movements"""
    M = _M()
    rows = contents(c)
    last = M.StockMove.objects.filter(container=c).select_related('doc').order_by('-seq').first()
    if last is None:
        return c
    c.last_doc = last.doc
    if rows:
        inn = M.StockMove.objects.filter(container=c, qty__gt=0).order_by('-seq').first()
        c.warehouse_id, c.bin_id = rows[0]['warehouse_id'], rows[0]['bin_id']
        if inn is not None and any(r['warehouse_id'] == inn.warehouse_id for r in rows):
            c.warehouse_id, c.bin_id = inn.warehouse_id, inn.bin_id
        c.status = 'stored'
    else:
        if last.kind in ('delivery', 'dropship_out'):
            c.status, c.partner = 'shipped', last.doc.partner if last.doc_id else c.partner
        else:
            c.status = 'empty'
    c.save(update_fields=['warehouse', 'bin', 'status', 'partner', 'last_doc'])
    return c


def in_container(ln):
    """the pallet a transferred line arrives in: the one named, none when taken out, else the pallet it left in (moved whole)"""
    if getattr(ln, 'to_container_id', None):
        return ln.to_container
    if getattr(ln, 'unpack', False):
        return None
    return getattr(ln, 'container', None)


def repacks(ln):
    """a move inside one bin that only packs into or takes out of a pallet"""
    return bool(getattr(ln, 'to_container_id', None) or (getattr(ln, 'unpack', False) and getattr(ln, 'container_id', None)))


def check_containers(doc, lines):
    """a line taken from a pallet cannot take more than the pallet holds (of that item and lot)"""
    if doc.kind in ('receipt', 'opening', 'return_in', 'dropship', 'count'):
        return
    M = _M()
    need = defaultdict(Decimal)
    for ln in lines:
        if not getattr(ln, 'container_id', None):
            continue
        if doc.kind == 'adjustment' and _num(ln.base_qty) > 0:
            continue
        need[(ln.container_id, ln.product_id, ln.lot or '', ln.serial or '')] += abs(_num(ln.base_qty))
    for (cid, pid, lot, ser), q in need.items():
        qs = M.StockMove.objects.filter(container_id=cid, product_id=pid, warehouse=doc.warehouse)
        if lot:
            qs = qs.filter(lot=lot)
        if ser:
            qs = qs.filter(serial=ser)
        have = Decimal(qs.aggregate(s=Sum('qty'))['s'] or 0)
        if q > have:
            c = M.Container.objects.get(pk=cid)
            p = next(x.product for x in lines if x.product_id == pid)
            raise _S().InvError(f'{c.number} holds {have.normalize():f} of {p}{" lot " + lot if lot else ""} in {doc.warehouse.code} – '
                                f'{q.normalize():f} asked.')
    check_held(doc, lines)


def check_held(doc, lines):
    """goods waiting for the quality check (quarantine bin) or damaged cannot leave by a line that names no bin"""
    if doc.kind not in ('delivery', 'consumption', 'transfer', 'return_out', 'scrap') and not (doc.kind == 'adjustment'):
        return
    M = _M()
    need = defaultdict(Decimal)
    for ln in lines:
        if ln.bin_id or (doc.kind == 'adjustment' and _num(ln.base_qty) > 0):
            continue
        need[(ln.product_id, ln.lot or '')] += abs(_num(ln.base_qty))
    for (pid, lot), q in need.items():
        qs = M.StockMove.objects.filter(product_id=pid, warehouse=doc.warehouse, date__lte=doc.date)
        if lot:
            qs = qs.filter(lot=lot)
        held = Decimal(qs.filter(bin__kind__in=('quarantine', 'damaged')).aggregate(s=Sum('qty'))['s'] or 0)
        if held <= 0:
            continue
        free = Decimal(qs.aggregate(s=Sum('qty'))['s'] or 0) - held
        if q > free:
            p = next(x.product for x in lines if x.product_id == pid)
            raise _S().InvError(f'Not enough {p}{" lot " + lot if lot else ""} free in {doc.warehouse.code}: {free.normalize():f} free, '
                                f'{q.normalize():f} needed – {held.normalize():f} wait for the quality check or are damaged.')


def after_post(doc, moves, user=None):
    for cid in {m.container_id for m in moves if m.container_id}:
        refresh(_M().Container.objects.get(pk=cid))
    if doc.kind == 'receipt':
        receipt_route(doc, user)


def new_container(kind='pallet', wh=None, bin_=None, reference='', user=None, number=''):
    C = _M().Container
    num = (number or '').strip() or new_number()
    must(not C.objects.filter(number=num).exists(), f'{num} is used already.', 'number')
    return C.objects.create(number=num, kind=kind or 'pallet', warehouse=wh, bin=bin_, reference=(reference or '')[:80],
                            created_by=user if getattr(user, 'is_authenticated', False) else None)


@transaction.atomic
def pack(c, product, qty, lot='', bin_=None, user=None):
    """loose stock of the warehouse put on the pallet (a move inside the bin)"""
    M = _M()
    must(c.status in ('open', 'stored', 'empty'), f'{c.number} is {c.get_status_display().lower()}.')
    wh = c.warehouse
    must(wh is not None, 'Say the warehouse of the pallet first.', 'warehouse')
    b = bin_ or c.bin   # where the loose stock is
    to = c.bin or b       # where the pallet stands
    tr = _new_doc('transfer', wh, user, to_warehouse=wh, reference=f'Pack {c.number}', origin_ref=c.number)
    M.StockDocLine.objects.create(doc=tr, product=product, qty=_num(qty), lot=lot or '', bin=b, to_bin=to, to_container=c, note=f'Packed on {c.number}')
    _S().post(tr, user)
    return tr


@transaction.atomic
def move(c, to_wh, to_bin=None, user=None, two_step=False):
    """the whole pallet to another bin or warehouse: one transfer with every line on it"""
    M = _M()
    rows = contents(c)
    must(rows, f'{c.number} is empty.')
    wh = M.Warehouse.objects.get(pk=rows[0]['warehouse_id'])
    must(to_wh is not None, 'Choose where the pallet goes.', 'warehouse')
    if to_wh.pk == wh.pk:
        must(to_bin is not None and to_bin.pk != rows[0]['bin_id'], 'Name the bin the pallet goes to.', 'bin')
    tr = _new_doc('transfer', wh, user, to_warehouse=to_wh, reference=f'Move {c.number}', origin_ref=c.number, two_step=bool(two_step))
    P = apps.get_model('ZeoMasters', 'Product')
    for r in rows:
        M.StockDocLine.objects.create(doc=tr, product=P.objects.get(pk=r['product_id']), qty=Decimal(r['q']), lot=r['lot'], serial=r['serial'],
                                      expiry=r['exp'], bin_id=r['bin_id'], to_bin=to_bin, container=c, note=f'Pallet {c.number}')
    _S().post(tr, user)
    return tr


@transaction.atomic
def unpack(c, user=None):
    """everything on the pallet back to loose stock in the same bin; the pallet is empty"""
    M = _M()
    rows = contents(c)
    must(rows, f'{c.number} is empty.')
    wh = M.Warehouse.objects.get(pk=rows[0]['warehouse_id'])
    tr = _new_doc('transfer', wh, user, to_warehouse=wh, reference=f'Unpack {c.number}', origin_ref=c.number)
    P = apps.get_model('ZeoMasters', 'Product')
    for r in rows:
        M.StockDocLine.objects.create(doc=tr, product=P.objects.get(pk=r['product_id']), qty=Decimal(r['q']), lot=r['lot'], serial=r['serial'],
                                      expiry=r['exp'], bin_id=r['bin_id'], to_bin_id=r['bin_id'], container=c, unpack=True, note=f'Out of {c.number}')
    _S().post(tr, user)
    return tr


def ship(c, partner, user=None, reference=''):
    """a draft delivery of the whole pallet to the customer"""
    M = _M()
    rows = contents(c)
    must(rows, f'{c.number} is empty.')
    must(partner is not None, 'Choose the customer.', 'partner')
    wh = M.Warehouse.objects.get(pk=rows[0]['warehouse_id'])
    dn = _new_doc('delivery', wh, user, partner=partner, reference=(reference or f'Pallet {c.number}')[:80], origin_ref=c.number)
    P = apps.get_model('ZeoMasters', 'Product')
    for r in rows:
        M.StockDocLine.objects.create(doc=dn, product=P.objects.get(pk=r['product_id']), qty=Decimal(r['q']), lot=r['lot'], serial=r['serial'],
                                      expiry=r['exp'], bin_id=r['bin_id'], container=c, note=f'Pallet {c.number}')
    return dn


def find(code):
    C = _M().Container
    code = (code or '').strip()
    if code.upper().startswith('ZEO:LPN:'):
        code = code[8:]
    if code.startswith('(00)'):
        code = code[4:]
    elif len(code) == 20 and code.startswith('00') and code.isdigit():
        code = code[2:]
    return C.objects.filter(number=code).first()


def scan_into(doc, code):
    """a scanned pallet number adds what the pallet holds (one line each, the pallet named); None when the code is not a pallet"""
    c = find(code)
    if c is None:
        return None
    M = _M()
    rows = [r for r in contents(c) if r['warehouse_id'] == doc.warehouse_id]
    must(rows, f'{c.number} holds nothing in {doc.warehouse.code}.')
    P = apps.get_model('ZeoMasters', 'Product')
    for r in rows:
        M.StockDocLine.objects.create(doc=doc, product=P.objects.get(pk=r['product_id']), qty=Decimal(r['q']), lot=r['lot'], serial=r['serial'],
                                      expiry=r['exp'], bin_id=r['bin_id'], container=c, note=f'Pallet {c.number}')
    return c, len(rows)


# ------------------------------------------------------------------ projected stock and available to promise by date
def _factor(product, uom_id):
    if not uom_id or uom_id == getattr(product, 'uom_id', None):
        return Decimal(1)
    try:
        U = apps.get_model('ZeoMasters', 'UOM')
        return Decimal(_S().unit_factor(product, U.objects.get(pk=uom_id)))
    except Exception:   # noqa: BLE001
        return Decimal(1)


def _installed(label):
    try:
        apps.get_app_config(label)
        return True
    except LookupError:
        return False


# v1.106.16 (QA 12, B15-04) projected stock of chosen branches: (branch ids, include "No branch") or None. The warehouse's branch decides;
# an order or document without a warehouse goes by its own branch. Set by the report (with the report's own branch scope off)
import contextvars as _cvars   # noqa: E402
BRANCH_RULE = _cvars.ContextVar('zeo_projection_branches', default=None)


def _brq(wh_path, own_path=None):
    rule = BRANCH_RULE.get()
    if rule is None:
        return Q()
    ids, nob = rule
    q = Q(**{f'{wh_path}__branch__in': ids})
    if own_path:
        q |= Q(**{f'{wh_path}__isnull': True, f'{own_path}__in': ids})
    if nob:
        q |= Q(**{f'{wh_path}__isnull': False, f'{wh_path}__branch__isnull': True})
        if own_path:
            q |= Q(**{f'{wh_path}__isnull': True, f'{own_path}__isnull': True})
    return q


def events(product, wh=None, on=None):
    """what will come in and go out, by date: open purchase orders, open sales orders, manufacturing orders, draft documents and
    reservations not for a sales order. [{date, kind, ref, qty}] (+ in, − out); undated or late ones on `on`"""
    S, M = _S(), _M()
    on = on or S.today()
    out = []
    so_refs = set()

    def add(d, kind, ref, q):
        if q:
            out.append({'date': max(d or on, on), 'late': bool(d and d < on), 'kind': kind, 'ref': ref, 'qty': Decimal(q)})

    if _installed('ZeoPurchase'):
        PL = apps.get_model('ZeoPurchase', 'OrderLine')
        qs = PL.objects.filter(product=product, order__status__in=('approved', 'sent', 'part_received')).filter(_brq('order__warehouse', 'order__branch')).select_related('order')
        if wh is not None:
            qs = qs.filter(Q(order__warehouse=wh) | Q(order__warehouse__isnull=True))
        for ln in qs:
            left = (Decimal(ln.qty or 0) - Decimal(ln.received or 0)) * _factor(product, ln.uom_id)
            if left > 0 and getattr(ln.order, 'ship_to_kind', 'warehouse') == 'warehouse':
                add(ln.order.expected_date or ln.order.date, 'Purchase order', ln.order.number, left)
    if _installed('ZeoSales'):
        SL = apps.get_model('ZeoSales', 'OrderLine')
        qs = SL.objects.filter(product=product, order__status__in=('confirmed', 'hold', 'credit', 'part_delivered')).filter(_brq('order__warehouse', 'order__branch')).select_related('order')
        if wh is not None:
            qs = qs.filter(Q(order__warehouse=wh) | Q(order__warehouse__isnull=True))
        for ln in qs:
            f = _factor(product, ln.uom_id)
            left = (Decimal(ln.qty or 0) - Decimal(ln.delivered or 0)) * f
            if left <= 0:
                continue
            so_refs.add(f'Sales order {ln.order.number}'[:80])
            sched = [x for x in (ln.schedule or []) if x.get('date') and x.get('qty')]
            if sched:
                for x in sorted(sched, key=lambda x: x['date']):
                    take = min(left, Decimal(str(x['qty'])) * f)
                    if take > 0:
                        add(datetime.date.fromisoformat(str(x['date'])[:10]), 'Sales order', ln.order.number, -take)
                        left -= take
            if left > 0:
                add(ln.order.delivery_date or ln.order.date, 'Sales order', ln.order.number, -left)
    if _installed('ZeoMfg'):
        PO = apps.get_model('ZeoMfg', 'ProductionOrder')
        ML = apps.get_model('ZeoMfg', 'MaterialLine')
        qs = PO.objects.filter(product=product, status__in=('released', 'in_progress')).filter(_brq('warehouse', 'branch'))
        if wh is not None:
            qs = qs.filter(Q(warehouse=wh) | Q(warehouse__isnull=True))
        for o in qs:
            add(o.due_date or o.start_date, 'Production order (made)', o.number, Decimal(o.qty or 0) - Decimal(o.done_qty or 0) - Decimal(o.scrap_qty or 0))
        qs = ML.objects.filter(component=product, order__status__in=('released', 'in_progress')).filter(_brq('order__warehouse', 'order__branch')).select_related('order')
        if wh is not None:
            qs = qs.filter(Q(order__warehouse=wh) | Q(order__warehouse__isnull=True))
        for m in qs:
            add(m.order.start_date or m.order.due_date, 'Production order (material)', m.order.number, -(Decimal(m.planned or 0) - Decimal(m.issued or 0)))
    dl = M.StockDocLine.objects.filter(product=product, doc__status='draft').filter(_brq('doc__warehouse', 'doc__branch')).select_related('doc')
    for ln in dl:
        d, k = ln.doc, ln.doc.kind
        q = Decimal(ln.base_qty or 0) or Decimal(ln.qty or 0) * Decimal(ln.factor or 1)
        if d.origin_app in ('purchase', 'sales', 'manufacturing', 'mfg'):
            continue   # counted from its order
        if k in ('receipt', 'return_in', 'opening') and (wh is None or d.warehouse_id == wh.pk):
            add(d.expected_date or d.date, f'Draft {d.get_kind_display().lower()}', d.number, abs(q))
        elif k in ('delivery', 'consumption', 'scrap', 'return_out') and (wh is None or d.warehouse_id == wh.pk):
            add(d.requested_date or d.date, f'Draft {d.get_kind_display().lower()}', d.number, -abs(q))
        elif k == 'transfer' and wh is not None and d.to_warehouse_id != d.warehouse_id:
            if d.to_warehouse_id == wh.pk:
                add(d.expected_date or d.date, 'Transfer in', d.number, abs(q))
            elif d.warehouse_id == wh.pk:
                add(d.date, 'Transfer out', d.number, -abs(q))
    if wh is not None:   # in transit to this warehouse (two-step transfers shipped, not received)
        for m in M.StockMove.objects.filter(product=product, kind='transfer_out', doc__two_step=True, doc__to_warehouse=wh,
                                            doc__transit_status__in=('transit', 'part')).select_related('doc'):
            left = _S().shipment_left(m.doc) if hasattr(_S(), 'shipment_left') else None
            q = abs(Decimal(m.qty))
            if isinstance(left, dict):
                q = Decimal(str(left.get(m.product_id, q)))
            add(m.doc.expected_date or m.doc.date, 'In transit', m.doc.number, q)
    rq = M.Reservation.objects.filter(product=product, status='active').exclude(reference__in=so_refs).filter(_brq('warehouse'))
    if wh is not None:
        rq = rq.filter(warehouse=wh)
    for r in rq:
        add(on, 'Reservation', f'{r.number} {r.reference}'.strip(), -Decimal(r.qty))
    return sorted(out, key=lambda x: (x['date'], -x['qty']))


def _held(product, wh):
    """on hand that can be promised: not in quarantine / damaged bins"""
    M = _M()
    qs = M.StockMove.objects.filter(product=product).exclude(bin__kind__in=('quarantine', 'damaged')).exclude(warehouse__kind='customer').filter(_brq('warehouse'))
    if wh is not None:
        qs = qs.filter(warehouse=wh)
    else:
        qs = qs.filter(warehouse__is_transit=False)
    return Decimal(qs.aggregate(s=Sum('qty'))['s'] or 0)


def projection(product, wh=None, on=None):
    """the running balance by date and the quantity available to promise at each date (what is free from then on: the lowest
    balance of that date and every later date)"""
    on = on or _S().today()
    bal = _held(product, wh)
    rows = [{'date': on, 'kind': 'On hand (free to use)', 'ref': '', 'in': None, 'out': None, 'balance': bal, 'late': False}]
    for e in events(product, wh, on):
        bal += e['qty']
        rows.append({'date': e['date'], 'kind': e['kind'], 'ref': e['ref'], 'in': e['qty'] if e['qty'] > 0 else None,
                     'out': -e['qty'] if e['qty'] < 0 else None, 'balance': bal, 'late': e['late']})
    low = None
    for r in reversed(rows):
        low = r['balance'] if low is None else min(low, r['balance'])
        r['atp'] = max(low, Z)
    return rows


def atp(product, wh=None, on=None, qty=None):
    """(available to promise at `on`, the first date `qty` can be promised or None)"""
    on = on or _S().today()
    rows = projection(product, wh)
    at = Z
    for r in rows:
        if r['date'] <= on:
            at = r['atp']
    first = None
    if qty is not None:
        for r in rows:
            if r['atp'] >= Decimal(qty):
                first = r['date']
                break
    return at, first


def projected_summary(warehouse=None, on=None, days=30, products=None):
    """per item: free on hand, coming in, going out, the projected balance, the lowest point and when it first runs short"""
    S, M = _S(), _M()
    on = on or S.today()
    until = on + datetime.timedelta(days=days)
    P = apps.get_model('ZeoMasters', 'Product')
    if products is None:
        ids = set(M.StockMove.objects.order_by().values_list('product_id', flat=True).distinct())
        if _installed('ZeoSales'):
            ids |= set(apps.get_model('ZeoSales', 'OrderLine').objects.filter(order__status__in=('confirmed', 'hold', 'credit', 'part_delivered'),
                                                                          product__isnull=False).values_list('product_id', flat=True))
        if _installed('ZeoPurchase'):
            ids |= set(apps.get_model('ZeoPurchase', 'OrderLine').objects.filter(order__status__in=('approved', 'sent', 'part_received'),
                                                                             product__isnull=False).values_list('product_id', flat=True))
        products = P.objects.filter(pk__in=ids)
    out = []
    for p in products.order_by('name') if hasattr(products, 'order_by') else products:
        if not (p.track_stock or p.kind in ('goods', 'spare_part', 'consumable')):
            continue
        rows = [r for r in projection(p, warehouse, on) if r['date'] <= until]
        start = rows[0]['balance']
        inn = sum((r['in'] or Z for r in rows[1:]), Z)
        outq = sum((r['out'] or Z for r in rows[1:]), Z)
        lowest = min(r['balance'] for r in rows)
        short = next((r['date'] for r in rows if r['balance'] < 0), None)
        if not (start or inn or outq):
            continue
        out.append({'item_id': p.pk, 'code': getattr(p, 'number', '') or getattr(p, 'code', ''), 'item': p.name, 'on_hand': _f(start), 'incoming': _f(inn),
                    'outgoing': _f(outq), 'projected': _f(start + inn - outq), 'lowest': _f(lowest), 'atp': _f(rows[0]['atp']), 'short_on': short})
    return out


# ------------------------------------------------------------------ near expiry
def expiry_alerts(on=None):
    """once per lot: lots in stock within the warning days of their expiry (or past their own "alert from" date) are sent to the
    storekeepers and inventory managers – a mail with the list and a to-do per lot"""
    S, M = _S(), _M()
    st = S.settings()
    on = on or S.today()
    warn = int(st.expiry_warn_days or 0)
    if not warn:
        return 0
    qs = (M.LotRecord.objects.filter(alerted_on__isnull=True, status__in=('available', 'quarantine'), expiry__isnull=False)
          .filter(Q(expiry__lte=on + datetime.timedelta(days=warn)) | Q(alert_date__lte=on)).select_related('product'))
    rows = []
    for lr in qs:
        q = S.on_hand(lr.product, lot=lr.lot or None, serial=lr.serial or None)
        if q > 0:
            rows.append((lr, q))
    if not rows:
        return 0
    app = _app()
    users, seen = [], set()
    for role in ('inv_storekeeper', 'inv_manager'):
        try:
            for u in app.users_with_role(role):
                if u.pk not in seen:
                    seen.add(u.pk)
                    users.append(u)
        except Exception:   # noqa: BLE001
            log.exception('expiry users')
    lines = []
    for lr, q in sorted(rows, key=lambda x: x[0].expiry):
        days = (lr.expiry - on).days
        when = f'expired {-days} day(s) ago' if days < 0 else ('expires today' if days == 0 else f'expires in {days} day(s)')
        lines.append(f'{lr.product} – lot {lr.serial or lr.lot}: {q.normalize():f} in stock, {when} ({lr.expiry:%d/%m/%Y})')
    text = 'Lots in stock close to their expiry:\n\n' + '\n'.join(lines) + '\n\nInventory › Reports › Near-expiry stock.'
    app.send_mail([getattr(u, 'email', '') for u in users], f'{len(rows)} lot(s) close to expiry', text)
    for lr, q in rows:
        days = (lr.expiry - on).days
        for u in users:
            app.todo(u, f'Near expiry: {lr.product} lot {lr.serial or lr.lot} ({lr.expiry:%d/%m/%Y})', 'lot', lr.pk,
                     f'{lr.product} {lr.serial or lr.lot}', PAGE + f'r/lot/{lr.pk}', f'{q.normalize():f} in stock, {days} day(s) to expiry')
    M.LotRecord.objects.filter(pk__in=[lr.pk for lr, _ in rows]).update(alerted_on=on)
    return len(rows)


def near_expiry(days=None, on=None):
    """lots in stock expiring within `days` (default: the warning days) with value and what to do"""
    S, M = _S(), _M()
    on = on or S.today()
    days = int(days if days is not None else (S.settings().expiry_warn_days or 30))
    out = []
    for lr in (M.LotRecord.objects.filter(expiry__isnull=False, expiry__lte=on + datetime.timedelta(days=days))
               .exclude(status='recalled').select_related('product')):
        for r in (M.StockMove.objects.filter(product=lr.product, lot=lr.lot or '', serial=lr.serial or '').values('warehouse_id', 'warehouse__code')
                  .annotate(q=Sum('qty'), v=Sum('value'))):
            q = Decimal(r['q'] or 0)
            if q <= 0:
                continue
            d = (lr.expiry - on).days
            out.append({'id': lr.pk, 'item': str(lr.product), 'lot': lr.serial or lr.lot, 'warehouse': r['warehouse__code'], 'qty': _f(q),
                        'value': _f(r['v']), 'expiry': lr.expiry, 'days': d, 'status': lr.get_status_display(),
                        'warned': lr.alerted_on, 'action': 'Expired – scrap or return' if d < 0 else ('Sell first / promote' if d <= days // 2 else 'Watch')})
    return sorted(out, key=lambda r: (r['expiry'], r['item']))


# ------------------------------------------------------------------ slow-moving and dead stock
OUT_KINDS = ('delivery', 'consumption', 'dropship_out')


def slow_stock(on=None, warehouse=None, slow_days=None, dead_days=None):
    """items in stock by the date of their last issue (delivery or internal use): dead (no issue for `dead_days`), slow (no issue for
    `slow_days`), with value, the use of the last 90 days and the months of stock it covers"""
    S, M = _S(), _M()
    st = S.settings()
    on = on or S.today()
    slow_days, dead_days = int(slow_days or st.slow_days or 90), int(dead_days or st.dead_days or 180)
    base = M.StockMove.objects.filter(date__lte=on).exclude(warehouse__is_transit=True)
    if warehouse is not None:
        base = base.filter(warehouse=warehouse)
    held = base.values('product_id', 'product__name').annotate(q=Sum('qty'), v=Sum('value'), first=Min('date'))
    last_out = dict(base.filter(kind__in=OUT_KINDS).values('product_id').annotate(d=Max('date')).values_list('product_id', 'd'))
    last_in = dict(base.filter(qty__gt=0, kind__in=('receipt', 'opening', 'return_in', 'adjustment', 'count')).values('product_id')
                   .annotate(d=Max('date')).values_list('product_id', 'd'))
    since = on - datetime.timedelta(days=90)
    used = dict(base.filter(kind__in=OUT_KINDS, date__gt=since).values('product_id').annotate(s=Sum('qty')).values_list('product_id', 's'))
    out = []
    for r in held:
        q = Decimal(r['q'] or 0)
        if q <= 0:
            continue
        lo = last_out.get(r['product_id'])
        idle = (on - (lo or r['first'])).days
        u90 = -Decimal(used.get(r['product_id']) or 0)
        cover = float(q / (u90 / 3)) if u90 > 0 else None
        cls = 'Dead' if idle >= dead_days else ('Slow' if idle >= slow_days else 'Moving')
        if cls == 'Moving':
            continue
        out.append({'item_id': r['product_id'], 'item': r['product__name'], 'qty': _f(q), 'value': _f(r['v']), 'last_in': last_in.get(r['product_id']),
                    'last_out': lo, 'idle_days': idle, 'used_90': _f(u90), 'cover_months': round(cover, 1) if cover is not None else None, 'class': cls})
    return sorted(out, key=lambda x: (x['class'] != 'Dead', -x['value']))


# ------------------------------------------------------------------ customer consignment
def _active(key, label):
    try:
        from zeo.appkit.engine import REGISTRY
        from ZeoApps.services import is_active
        return label in REGISTRY and is_active(key)
    except Exception:   # noqa: BLE001
        return False


def _make_invoice(**kw):
    """the invoice in ZEO Sales (where Sales makes its invoices) or ZEO Accounting"""
    if _active('sales', 'ZeoSales'):
        from ZeoSales import services as SS
        try:
            return SS.make_doc(**kw)
        except SS.SalesError as e:
            raise _S().InvError(e.message, getattr(e, 'field', None))
    from zeo.appkit.engine import REGISTRY, AppError
    a = REGISTRY.get('ZeoLedger')
    must(a is not None and 'make_doc' in a.hooks and _active('accounting', 'ZeoLedger'),
         'Switch on Accounting (or Sales) to invoice the consignment usage.')
    try:
        return {**a.hooks['make_doc'](**kw), 'made_in': 'ledger'}
    except AppError as e:
        raise _S().InvError(e.message, e.field)


def consign_price(partner, product, on, qty=1):
    """the customer's price book (or the default one) when Sales is installed, else the item's list price"""
    try:
        from types import SimpleNamespace
        from ZeoSales import services as SS
        return Decimal(str(SS.list_price(SimpleNamespace(price_book=None, partner=partner, date=on), product, qty)))
    except Exception:   # noqa: BLE001
        return Decimal(str(getattr(product, 'sale_price', 0) or 0))


def sales_consignment_order(wh, product):
    """the open Sales order whose consignment stock at this warehouse still holds the item, or None"""
    try:
        from ZeoSales.models import OrderLine
    except Exception:   # noqa: BLE001
        return None
    from django.db.models import F as _F
    ln = (OrderLine.objects.filter(order__consignment_warehouse=wh, product=product, delivered__gt=_F('used'))
          .exclude(order__status__in=('cancelled', 'closed', 'lost')).select_related('order').first())
    return (ln.order.number or ln.order.quote_number) if ln is not None else None


def customer_stock(wh, product=None):
    """our stock at the customer: [{product_id, lot, qty}]"""
    M = _M()
    qs = M.StockMove.objects.filter(warehouse=wh)
    if product is not None:
        qs = qs.filter(product=product)
    return [r for r in qs.values('product_id', 'lot').annotate(q=Sum('qty')) if Decimal(r['q'] or 0) > 0]


def usage_from_count(u, text):
    """the customer counted what is left: used = our stock there − counted. Lines "CODE quantity" (item number, code or barcode)"""
    M = _M()
    must(u.status == 'draft', 'Only a draft usage can change.')
    P = apps.get_model('ZeoMasters', 'Product')
    n = 0
    for raw in (text or '').splitlines():
        parts = raw.replace(',', ' ').replace('\t', ' ').split()
        if len(parts) < 2:
            continue
        code, left = ' '.join(parts[:-1]), parts[-1]
        p = P.objects.filter(Q(number=code) | Q(code=code) | Q(barcode=code)).first()
        must(p is not None, f'No item {code}.')
        try:
            left = Decimal(left)
        except Exception:   # noqa: BLE001
            raise _S().InvError(f'{raw}: the quantity left is not a number.')
        have = _S().on_hand(p, u.warehouse)
        used = have - left
        must(used >= 0, f'{p}: {left.normalize():f} counted, only {have.normalize():f} sent – check the count.')
        u.lines.filter(product=p).delete()
        if used > 0:
            M.CustomerUsageLine.objects.create(usage=u, product=p, qty=used, price=consign_price(u.partner, p, u.date), note=f'Count: {left.normalize():f} left')
            n += 1
    return n


@transaction.atomic
def post_usage(u, user=None):
    """the delivery from the consignment warehouse (cost of sales) and the customer's invoice (revenue)"""
    M = _M()
    u = M.CustomerUsage.objects.select_for_update().get(pk=u.pk)
    must(u.status == 'draft', f'{u.number} is posted already.')
    wh = u.warehouse
    must(wh.kind == 'customer', f'{wh} is not a consignment warehouse at a customer (Warehouses › warehouse type).', 'warehouse')
    must(not wh.partner_id or wh.partner_id == u.partner_id, f'{wh} is the consignment stock of {wh.partner}.', 'partner')
    lines = [ln for ln in u.lines.select_related('product') if Decimal(ln.qty or 0) > 0]
    must(lines, 'Add what the customer used.')
    for ln in lines:   # v1.105.4 stock sent by a Sales consignment order is billed from that order (Customer used) – not twice
        so = sales_consignment_order(wh, ln.product)
        must(so is None, f'{ln.product} at {wh.code} was sent by the sales order {so} – record its use there (Customer used) so it is not invoiced twice.')
    dn = _new_doc('delivery', wh, user, partner=u.partner, reference=f'Consignment usage {u.number} {u.reference}'.strip()[:80], origin_ref=u.number)
    for ln in lines:
        M.StockDocLine.objects.create(doc=dn, product=ln.product, qty=ln.qty, lot=ln.lot or '', note=f'Used at the customer ({u.number})')
    _S().post(dn, user)
    inv_lines = [{'product_id': ln.product_id, 'description': str(ln.product), 'qty': ln.qty,
                  'price': ln.price if ln.price is not None else consign_price(u.partner, ln.product, u.date), 'discount': 0, 'tax_code': ln.tax_code or 'SR'}
                 for ln in lines]
    res = _make_invoice(kind='invoice', partner_id=u.partner_id, date=u.date, reference=(u.reference or u.number)[:60], branch_id=wh.branch_id,
                        source='inventory', source_ref=u.number, user=user, lines=inv_lines)
    u.delivery, u.invoice_number = dn, (res or {}).get('number', '')[:40]
    u.total = sum((Decimal(str(x['qty'])) * Decimal(str(x['price'])) for x in inv_lines), Z)
    u.status, u.posted_at = 'posted', timezone.now()
    u.posted_by = user if getattr(user, 'is_authenticated', False) else None
    u.save()
    return u


def customer_consignment(on=None):
    """per customer and item: sent, used (invoiced), returned, still at the customer with its value, the last usage"""
    S, M = _S(), _M()
    on = on or S.today()
    out = []
    for wh in M.Warehouse.objects.filter(kind='customer'):
        mv = M.StockMove.objects.filter(warehouse=wh, date__lte=on)
        agg = defaultdict(lambda: {'sent': Z, 'used': Z, 'back': Z, 'other': Z, 'value': Z, 'first': None})
        for r in mv.values('product_id', 'product__name', 'kind').annotate(q=Sum('qty'), v=Sum('value'), first=Min('date')):
            a = agg[(r['product_id'], r['product__name'])]
            q = Decimal(r['q'] or 0)
            if r['kind'] == 'transfer_in':
                a['sent'] += q
            elif r['kind'] == 'delivery':
                a['used'] -= q
            elif r['kind'] == 'transfer_out':
                a['back'] -= q
            else:
                a['other'] += q
            a['value'] += Decimal(r['v'] or 0)
            a['first'] = min(filter(None, (a['first'], r['first']))) if (a['first'] or r['first']) else None
        last = dict(M.CustomerUsage.objects.filter(warehouse=wh, status='posted').values('warehouse_id').annotate(d=Max('date')).values_list('warehouse_id', 'd'))
        for (pid, name), a in sorted(agg.items(), key=lambda kv: kv[0][1] or ''):
            left = a['sent'] - a['used'] - a['back'] + a['other']
            if not (left or a['sent']):
                continue
            out.append({'customer': str(wh.partner or ''), 'warehouse': wh.code, 'item': name, 'sent': _f(a['sent']), 'used': _f(a['used']),
                        'returned': _f(a['back']), 'at_customer': _f(left), 'value': _f(a['value']), 'since': a['first'], 'last_usage': last.get(wh.pk),
                        'days': (on - a['first']).days if a['first'] else None})
    return out


def reports(page, codes, acc):
    """the reports of v1.105.3 for Inventory › Reports"""
    S, M = _S(), _M()

    def _wh(run):
        wid = (getattr(run, 'params', None) or {}).get('warehouse') if hasattr(run, 'params') else None
        return M.Warehouse.objects.filter(pk=wid).first() if wid else None

    def projected(run):
        on = S.today()
        days = max(((run.date_to or on) - on).days, 30) if run.date_to else 30
        brs = getattr(run, 'branches', None)
        if brs is not None and _wh(run) is None:
            # v1.106.16 (QA 12, B15-04) the warehouse decides (an order without one: its own branch) – before, a draft receipt into a
            # Dubai warehouse made under another branch was in neither (coming in 217 for the company, 73 over the branches)
            from zeo.appkit.engine import SCOPE_BRANCHES as _SB
            nob = 0 in brs or not getattr(run, 'branch_strict', False)
            t1, t2 = BRANCH_RULE.set(([b for b in brs if b], nob)), _SB.set(None)
            try:
                rows = projected_summary(None, on, days)
            finally:
                _SB.reset(t2)
                BRANCH_RULE.reset(t1)
        else:
            rows = projected_summary(_wh(run), on, days)
        for r in rows:
            r.pop('item_id', None)
        return ([('code', 'Item code', 'text'), ('item', 'Item', 'text'), ('on_hand', 'Free on hand', 'number'), ('incoming', 'Coming in', 'number'),
                 ('outgoing', 'Going out', 'number'), ('projected', 'Projected', 'number'), ('lowest', 'Lowest point', 'number'),
                 ('atp', 'Available to promise now', 'number'), ('short_on', 'Runs short on', 'date')], rows,
                {'filters': ['item'], 'notes': [f'From today to {on + datetime.timedelta(days=days):%d/%m/%Y}: open purchase, sales and production orders, '
                                                'draft documents, goods in transit and reservations. Quarantine and damaged bins are not free to use.'],
                 'no_totals': ('lowest', 'atp')})

    def expiring(run):
        rows = near_expiry(None, S.today())
        for r in rows:
            r['_url'] = f'{page}r/lot/{r.pop("id")}'
        return ([('item', 'Item', 'text'), ('lot', 'Lot / serial', 'text'), ('warehouse', 'Warehouse', 'text'), ('qty', 'On hand', 'number'),
                 ('value', 'Value', 'number'), ('expiry', 'Expiry', 'date'), ('days', 'Days to expiry', 'number'), ('status', 'Status', 'text'),
                 ('warned', 'Warned on', 'date'), ('action', 'What to do', 'text')], rows,
                {'filters': ['item', 'warehouse', 'action'], 'no_totals': ('days',),
                 'notes': [f'Lots within {S.settings().expiry_warn_days or 30} days of their expiry (Settings › warn of expiry) and expired lots still held.']})

    def slow(run):
        st = S.settings()
        rows = slow_stock(run.date_to or S.today())
        for r in rows:
            r.pop('item_id', None)
        return ([('item', 'Item', 'text'), ('class', 'Class', 'text'), ('qty', 'On hand', 'number'), ('value', 'Value', 'number'),
                 ('last_in', 'Last received', 'date'), ('last_out', 'Last issued', 'date'), ('idle_days', 'Days without an issue', 'number'),
                 ('used_90', 'Used (90 days)', 'number'), ('cover_months', 'Months of cover', 'number')], rows,
                {'filters': ['class', 'item'], 'no_totals': ('idle_days', 'cover_months'),
                 'notes': [f'Slow: no delivery or internal use for {st.slow_days} days; dead: {st.dead_days} days (Settings).']})

    def containers(run):
        rows = []
        for c in M.Container.objects.exclude(status='empty').select_related('warehouse', 'bin', 'partner'):
            cont = contents(c)
            rows.append({'number': c.number, 'kind': c.get_kind_display(), 'status': c.get_status_display(), 'warehouse': c.warehouse.code if c.warehouse_id else '',
                         'bin': c.bin.code if c.bin_id else '', 'lines': len(cont), 'qty': _f(sum((Decimal(r['q']) for r in cont), Z)),
                         'partner': str(c.partner or ''), 'reference': c.reference, '_url': f'{page}r/container/{c.pk}'})
        return ([('number', 'LPN / SSCC', 'text'), ('kind', 'Kind', 'text'), ('status', 'Status', 'text'), ('warehouse', 'Warehouse', 'text'),
                 ('bin', 'Bin', 'text'), ('lines', 'Items', 'number'), ('qty', 'Quantity', 'number'), ('partner', 'Shipped to', 'text'),
                 ('reference', 'Reference', 'text')], rows, {'filters': ['status', 'warehouse', 'kind']})

    def checks(run):
        qs = M.ReceiptCheck.objects.select_related('doc', 'product', 'warehouse', 'doc__partner')
        if run.date_from:
            qs = qs.filter(created_at__date__gte=run.date_from)
        if run.date_to:
            qs = qs.filter(created_at__date__lte=run.date_to)
        rows = [{'number': c.number, 'receipt': c.doc.number, 'supplier': str(c.doc.partner or ''), 'item': str(c.product), 'lot': c.lot or c.serial,
                 'qty': _f(c.qty), 'accepted': _f(c.accepted), 'rejected': _f(c.rejected), 'status': c.get_status_display(),
                 'reject_to': c.get_reject_to_display() if c.reject_to else '', 'waiting': (S.today() - c.created_at.date()).days if c.status == 'pending' else None,
                 '_url': f'{page}r/qcheck/{c.pk}'} for c in qs]
        return ([('number', 'Check', 'text'), ('receipt', 'Goods receipt', 'text'), ('supplier', 'Supplier', 'text'), ('item', 'Item', 'text'),
                 ('lot', 'Lot', 'text'), ('qty', 'Received', 'number'), ('accepted', 'Passed', 'number'), ('rejected', 'Failed', 'number'),
                 ('status', 'Status', 'text'), ('reject_to', 'Failed goods', 'text'), ('waiting', 'Days waiting', 'number')], rows,
                {'filters': ['status', 'supplier', 'item'], 'no_totals': ('waiting',)})

    def cust(run):
        rows = customer_consignment(run.date_to or S.today())
        return ([('customer', 'Customer', 'text'), ('warehouse', 'Warehouse', 'text'), ('item', 'Item', 'text'), ('sent', 'Sent', 'number'),
                 ('used', 'Used (invoiced)', 'number'), ('returned', 'Brought back', 'number'), ('at_customer', 'At the customer', 'number'),
                 ('value', 'Value (cost)', 'number'), ('since', 'First sent', 'date'), ('last_usage', 'Last usage report', 'date'), ('days', 'Days', 'number')],
                rows, {'filters': ['customer', 'item'], 'no_totals': ('days',)})

    return {'inv-projected': ('Projected stock and available to promise', 'Inventory', 'Free stock, what comes in and goes out by date, the lowest point, '
                              'available to promise and when an item runs short.', projected, None, codes),
            'inv-expiring': ('Near-expiry stock', 'Inventory', 'Lots in stock close to or past their expiry, with value and what to do.', expiring, None, codes),
            'inv-slow': ('Slow-moving and dead stock', 'Inventory', 'Items in stock without a delivery or internal use for the slow or dead days, with value '
                         'and months of cover.', slow, 'month', codes),
            'inv-containers': ('Pallets and containers', 'Inventory', 'Every pallet / container in stock or shipped: where it is and what it holds.',
                               containers, None, codes),
            'inv-quality': ('Receipt quality checks', 'Inventory', 'Checks of received goods: passed, failed, what was done with the failed goods, '
                            'checks waiting.', checks, 'month', codes),
            'inv-customer-consignment': ('Stock at customers (consignment)', 'Inventory', 'Per customer: sent on consignment, used and invoiced, brought back, '
                                         'still at the customer.', cust, 'month', codes)}
