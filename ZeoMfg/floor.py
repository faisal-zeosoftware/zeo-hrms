"""v1.97.0 Manufacturing – what was still missing for a complete app:

  orders      – split an order, merge orders, finish with a backorder (what was issued and not used moves with it), the lot / serial
                numbers of what is made (by the set-up's rule, or entered)
  work centres – time off (shutdowns, maintenance) and the public holidays of HR, capacity per item (units per cycle, set-up, clean-up),
                the OEE target, reliability of the machines (MTBF / MTTR from the breakdowns)
  subcontract – components sent to the subcontractor (transfer to its location) or bought straight to it (dropship purchase order),
                then used there
  quality     – quality control points: inspections started on their own at the receipt, at release for each operation and for the output,
                how often (every time, every n-th, random %, every n days); a blocking check stops the operation / the closing until it
                has passed; quality alerts with a team and stages
  shop floor  – operators sign in with a PIN; the steps of an operation (read, check, measure, photo, note, component lot) are done
                and recorded; a failed check raises a quality alert; the operation is finished only when its required steps are done
  allocation  – which open order gets the stock of each component (by due date) and what is short
  planning    – resource planning: roles, people and equipment, shifts from sales orders (services sold), project needs and production
                operations; automatic assignment by role, leave, other shifts and the weekly hours; publish; planned against attendance
                and timesheets."""
import random
from collections import defaultdict
from datetime import datetime as DT, time as TM, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation

from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.db import transaction
from django.utils import timezone

from . import services as S
from .models import (Downtime, Inspection, InspectionPlan, Machine, MaterialLine, Movement, OperationLine, OperationStep, PlanNeed, PlanResource, PlanRole,
                     PlanService, PlanSlot, ProductionOrder, QualityAlert, ShopOperator, StepResult, TimeLog, WorkCentreCapacity, WorkCentreTimeOff)

must, r2, r4, D0, n = S.must, S.r2, S.r4, S.D0, S.n
OPEN = ('released', 'in_progress')


def _inv(name):
    try:
        from django.apps import apps
        return apps.get_model('ZeoInventory', name)
    except LookupError:
        return None


def tracking(product):
    if not S.inventory_on():
        return 'none'
    try:
        from ZeoInventory import services as IS
        return IS.tracking_of(product)
    except Exception:   # noqa: BLE001
        return 'none'


# ------------------------------------------------------------------ lot / serial numbers of what is made
def next_lot(o):
    st = S.settings()
    if st.lot_rule == 'manual':
        return ''
    if st.lot_rule == 'date':
        base = f'{(o.product.code or o.product.number or "LOT")[:14]}-{S.today():%y%m%d}'
        LR = _inv('LotRecord')
        k = 1
        while LR is not None and LR.objects.filter(product=o.product, lot=f'{base}-{k:02d}').exists():
            k += 1
        return f'{base}-{k:02d}'
    return o.number


def output_rows(o, q, lot='', serials=None, expiry=None):
    """the stock rows of the output: one row with the lot, or one row of 1 per serial number"""
    tr = tracking(o.product)
    row = {'product_id': o.product_id, 'qty': q, 'unit_cost': o.unit_cost}
    if tr == 'serial':
        sn = [str(x).strip() for x in (serials or []) if str(x).strip()]
        must(q == int(q), f'{o.product} is tracked by serial number – report whole units.', 'qty')
        must(len(sn) == int(q), f'{o.product} is tracked by serial number – enter {int(q)} serial number(s), one per line.', 'serials')
        must(len(set(sn)) == len(sn), 'A serial number is entered twice.', 'serials')
        LR = _inv('LotRecord')
        if LR is not None:
            dup = list(LR.objects.filter(product=o.product, serial__in=sn).values_list('serial', flat=True)[:5])
            must(not dup, f'The serial number(s) {", ".join(dup)} exist already.', 'serials')
        return [dict(row, qty=Decimal(1), serial=s) for s in sn], '', sn
    if tr == 'lot':
        lot = (lot or o.lot or next_lot(o)).strip()
        must(lot, f'{o.product} is tracked by lot – enter the lot made.', 'lot')
        days = S.settings().lot_days
        exp = expiry or o.lot_expiry or ((S.today() + timedelta(days=int(days))) if days else None)
        r = dict(row, lot=lot[:40])
        if exp:
            r['expiry'] = exp
        return [r], lot[:40], []
    return [row], (lot or '').strip()[:40], []


def note_output(o, lot, serials):
    """after the output: the lot / serial numbers on the order, the made date on the lot record"""
    upd = []
    if lot and lot != o.lot:
        o.lot = lot
        upd.append('lot')
    if serials:
        o.serials = list(o.serials or []) + list(serials)
        upd.append('serials')
    if upd:
        o.save(update_fields=upd)
    LR = _inv('LotRecord')
    if LR is not None and (lot or serials):
        q = LR.objects.filter(product=o.product, mfg_date__isnull=True)
        (q.filter(lot=lot) if lot else q.filter(serial__in=serials)).update(mfg_date=S.today())


# ------------------------------------------------------------------ split, merge, backorder
def _untouched(o):
    return (Decimal(o.done_qty) == 0 and Decimal(o.scrap_qty) == 0 and not o.materials.filter(issued__gt=0).exists()
            and not TimeLog.objects.filter(order=o).exists() and not o.operations.filter(actual_min__gt=0).exists())


def _copy(o, qty, **kw):
    f = dict(product=o.product, bom=o.bom, qty=qty, warehouse=o.warehouse, start_date=o.start_date, due_date=o.due_date, branch=o.branch, source=o.source,
             source_ref=o.source_ref, project=o.project, note=o.note, created_by=o.created_by, kind=o.kind)
    f.update(kw)
    x = ProductionOrder.objects.create(**f)
    return x


def _drop_auto_checks(o):
    Inspection.objects.filter(order=o, trigger__in=('operation', 'output'), result='open').delete()


def _rerelease(o, user):
    _drop_auto_checks(o)
    o.status = 'draft'
    o.save(update_fields=['status'])
    S.release(o, user)


@transaction.atomic
def split(o, qtys, user=None):
    """an order not started yet into several: the quantities given are new orders, the order keeps what is left"""
    must(o.status in ('draft', 'released'), 'Only a draft or released order is split.')
    must(_untouched(o), 'Nothing must be issued, reported or made on the order to split it.')
    try:   # v1.106.9 a quantity that is not a number ("ten", "4O") was a server error – now the message below
        toks = [t for x in qtys for t in str(x).replace(',', ' ').split()]   # v1.106.10 commas or spaces between the quantities
        qs = [Decimal(t) for t in toks if t not in ('', '0')]
    except (ArithmeticError, ValueError):
        qs = []
    must(qs and all(x.is_finite() and x > 0 for x in qs), 'Enter the quantities of the new orders as numbers (e.g. 40, 30).', 'qtys')
    must(sum(qs, D0) < Decimal(o.qty), f'The new orders take less than the {n(o.qty)} of the order.', 'qtys')
    was = o.status
    made = []
    for q in qs:
        x = _copy(o, q, split_from=o)
        if was == 'released':
            S.release(x, user)
        made.append(x)
    o.qty = Decimal(o.qty) - sum(qs, D0)
    o.save(update_fields=['qty'])
    if was == 'released':
        _rerelease(o, user)
    return made


@transaction.atomic
def merge(target, others, user=None):
    """orders of the same item (bill, warehouse) not started yet into one: the quantities add up, the others are cancelled"""
    others = [x for x in others if x.pk != target.pk]
    must(others, 'Choose the orders to merge into this one.', 'orders')
    for x in [target] + others:
        must(x.status in ('draft', 'released'), f'{x}: only draft or released orders are merged.')
        must(_untouched(x), f'{x}: nothing must be issued, reported or made on it.')
        must(x.product_id == target.product_id and x.kind == target.kind, f'{x} makes another item.')
        must(x.warehouse_id == target.warehouse_id or not x.warehouse_id or not target.warehouse_id, f'{x} is for another warehouse.')
        must(not x.bom_id or not target.bom_id or x.bom_id == target.bom_id, f'{x} uses another bill of materials.')
    was = target.status
    target.qty = Decimal(target.qty) + sum((Decimal(x.qty) for x in others), D0)
    dues = [x.due_date for x in [target] + others if x.due_date]
    starts = [x.start_date for x in [target] + others if x.start_date]
    target.due_date = min(dues) if dues else None
    target.start_date = min(starts) if starts else None
    refs = [r for r in [target.source_ref] + [x.source_ref for x in others] if r]
    target.source_ref = ', '.join(dict.fromkeys(refs))[:60]
    target.save(update_fields=['qty', 'due_date', 'start_date', 'source_ref'])
    for x in others:
        x.status, x.merged_into = 'cancelled', target
        x.note = (f'Merged into {target.number or target.pk}. ' + (x.note or ''))[:2000]
        x.save(update_fields=['status', 'merged_into', 'note'])
        _drop_auto_checks(x)
        x.operations.all().delete()
        x.materials.all().delete()
    if was == 'released':
        _rerelease(target, user)
    return target


@transaction.atomic
def backorder(o, user=None):
    """finish the order with what was made (and scrapped); a new order for the rest. What was issued for the rest and not used moves to it
    (with its cost – no stock movement)."""
    must(o.status in OPEN, 'Only an order in progress gets a backorder.')
    must(o.kind == 'standard', 'Backorders are for production orders.')
    lost = sum((Decimal(x.qty) for x in o.losses.all()), D0)
    used = Decimal(o.done_qty) + Decimal(o.scrap_qty) + lost
    must(used > 0, 'Report what was made first.')
    rest = Decimal(o.qty) - used
    must(rest > 0, 'Nothing is left to make.')
    old_qty = Decimal(o.qty)
    b = _copy(o, rest, backorder_of=o, start_date=S.today())
    S.release(b, user)
    moved = D0
    share = used / old_qty
    for m in o.materials.select_related('component'):
        need = r4(Decimal(m.planned) * share)
        extra = Decimal(m.issued) - need
        if extra <= 0 or not Decimal(m.issued):
            continue
        v = r2(Decimal(m.value) * extra / Decimal(m.issued))
        to = b.materials.filter(component=m.component).first() or MaterialLine.objects.create(order=b, component=m.component, planned=0)
        to.issued += extra
        to.value += v
        to.save(update_fields=['issued', 'value'])
        m.issued -= extra
        m.value -= v
        m.planned = need
        m.save(update_fields=['issued', 'value', 'planned'])
        moved += v
    for m in o.materials.filter(issued__lte=0):
        m.planned = r4(Decimal(m.planned) * share)
        m.save(update_fields=['planned'])
    if moved:
        o.material_cost -= moved
        b.material_cost += moved
        b.status = 'in_progress'
        b.save(update_fields=['material_cost', 'status'])
        Movement.objects.create(order=b, kind='issue', date=S.today(), value=moved, note=f'Issued on {o.number} and not used there (backorder)', created_by=user)
        Movement.objects.create(order=o, kind='return', date=S.today(), value=moved, note=f'To the backorder {b.number}', created_by=user)
    o.qty = used
    o.status = 'done'
    o.save(update_fields=['qty', 'status', 'material_cost'])
    for op in o.operations.filter(done=False):
        op.done = True
        op.save(update_fields=['done'])
    from . import gaps2 as G2
    G2.check_yield(o)
    return b


# ------------------------------------------------------------------ work centres: capacity per item, time off, public holidays
def apply_capacity(o):
    """at release: the minutes of each operation from the work centre's capacity for the item, plus its clean-up"""
    caps = {c.work_centre_id: c for c in WorkCentreCapacity.objects.filter(product=o.product)}
    bops = {(b.seq, b.name): b for b in S.bom_ops(o.bom)} if o.bom_id else {}
    for op in o.operations.select_related('work_centre'):
        c = caps.get(op.work_centre_id)
        b = bops.get((op.seq, op.name))
        if c is not None and Decimal(c.cycle_min) > 0:
            cycles = (Decimal(o.qty) / max(Decimal(c.units_per_cycle), Decimal('0.0001'))).to_integral_value(rounding=ROUND_CEILING)
            mins = Decimal(c.setup_min) + Decimal(c.cleanup_min) + cycles * Decimal(c.cycle_min)
        else:
            clean = Decimal(b.cleanup_min) if (b is not None and b.cleanup_min is not None) else Decimal(op.work_centre.cleanup_min or 0)
            mins = Decimal(op.planned_min) + clean
        if mins != Decimal(op.planned_min):
            op.planned_min = r2(mins)
            op.save(update_fields=['planned_min'])


def holidays(a, b):
    """the public holidays (HR holiday calendar) between two dates"""
    out = set()
    try:
        from django.apps import apps
        H = apps.get_model('calendars', 'holiday')
    except LookupError:
        return out
    try:
        for h in H.objects.filter(start_date__lte=b, end_date__gte=a, restricted=False):
            d = max(h.start_date, a)
            while d <= min(h.end_date, b):
                out.add(d)
                d += timedelta(days=1)
    except Exception:   # noqa: BLE001 – no HR tables
        pass
    return out


_holidays = holidays


def off_periods(wc, a, b, with_holidays=True):
    """[(start, end)] the work centre is closed between two moments"""
    out = [(x.start, x.end) for x in WorkCentreTimeOff.objects.filter(work_centre=wc, start__lt=b, end__gt=a)]
    if wc.use_holidays and with_holidays:
        for d in holidays(timezone.localtime(a).date(), timezone.localtime(b).date()):
            s = timezone.make_aware(DT.combine(d, TM.min))
            out.append((s, s + timedelta(days=1)))
    return sorted(out)


def trim_window(wc, w, with_holidays=True):
    """the working window of a day less the time off: None when closed all day, else its longest free part"""
    if w is None:
        return None
    parts = [w]
    for s, e in off_periods(wc, w[0], w[1], with_holidays):
        nxt = []
        for a, b in parts:
            if e <= a or s >= b:
                nxt.append((a, b))
                continue
            if s > a:
                nxt.append((a, s))
            if e < b:
                nxt.append((e, b))
        parts = nxt
    parts = [p for p in parts if p[1] > p[0]]
    if not parts:
        return None
    return max(parts, key=lambda p: p[1] - p[0])


def _cut(w, offs):
    """the longest free part of a working window w after the closed periods offs (None: closed all day)"""
    parts = [w]
    for s, e in offs:
        if e <= w[0] or s >= w[1]:
            continue
        nxt = []
        for a, b in parts:
            if e <= a or s >= b:
                nxt.append((a, b))
                continue
            if s > a:
                nxt.append((a, s))
            if e < b:
                nxt.append((e, b))
        parts = nxt
    parts = [p for p in parts if p[1] > p[0]]
    if not parts:
        return None
    return max(parts, key=lambda p: p[1] - p[0])


def off_hours(wc, d1, d2, holidays=True, memo=None):
    """working hours lost to time off (and the public holidays) between two dates.
    v1.106.9: the time off and the holidays are read once for the period (they were read, with the settings, for every day: the
    Work centre calendar and Capacity planning reports took 10–22 s over six months) – the same result as trim_window day by day"""
    lost = D0
    if d2 < d1:
        return lost
    a = timezone.make_aware(DT.combine(d1, TM.min))
    b = timezone.make_aware(DT.combine(d2 + timedelta(days=2), TM.min))   # a 3-shift day runs into the next one
    if memo is not None and memo.get('span') and memo['span'][0] <= d1 and d2 <= memo['span'][1]:   # v1.106.16 (QA 10/16) the time off and the holidays read once for the report's span
        to = memo.setdefault('timeoff', {})
        if wc.pk not in to:
            to[wc.pk] = [(x.start, x.end) for x in WorkCentreTimeOff.objects.filter(work_centre=wc)]
        offs = [(s_, e_) for s_, e_ in to[wc.pk] if s_ < b and e_ > a]
        if 'holidays' not in memo:
            memo['holidays'] = _holidays(memo['span'][0], memo['span'][1] + timedelta(days=1))
        hols = {d for d in memo['holidays'] if d1 <= d <= d2 + timedelta(days=1)}
    else:
        offs = [(x.start, x.end) for x in WorkCentreTimeOff.objects.filter(work_centre=wc, start__lt=b, end__gt=a)]
        hols = None
    if wc.use_holidays and holidays:
        for d in (hols if hols is not None else _holidays(d1, d2 + timedelta(days=1))):
            s = timezone.make_aware(DT.combine(d, TM.min))
            offs.append((s, s + timedelta(days=1)))
    offs.sort()
    st = S.settings()
    d = d1
    while d <= d2:
        w = S._work_window_raw(wc, d, st)
        if w is not None:
            t = _cut(w, offs)
            full = Decimal((w[1] - w[0]).total_seconds()) / 3600
            free = Decimal((t[1] - t[0]).total_seconds()) / 3600 if t else D0
            lost += full - free
        d += timedelta(days=1)
    return r2(lost)


def reliability(machine, d1, d2):
    """MTBF (operating hours between breakdowns) and MTTR (hours to repair) from the breakdowns of the period"""
    bd = list(Downtime.objects.filter(machine=machine, reason='breakdown', start__date__gte=d1, start__date__lte=d2))
    rep = sum((Decimal(x.minutes) for x in bd), D0) / 60
    run = sum((Decimal(x.run_min) for x in TimeLog.objects.filter(machine=machine, date__gte=d1, date__lte=d2)), D0) / 60
    if not run:   # no time logs: the machine's hours of the working days less the stops
        days = sum(1 for i in range((d2 - d1).days + 1) if (d1 + timedelta(days=i)).isoweekday() <= (machine.work_centre.days_per_week or 5))
        run = max(D0, Decimal(machine.hours_per_day) * days - sum((Decimal(x.minutes) for x in Downtime.objects.filter(machine=machine, start__date__gte=d1,
                                                                                                                       start__date__lte=d2)), D0) / 60)
    k = len(bd)
    return {'breakdowns': k, 'operating_hours': float(r2(run)), 'repair_hours': float(r2(rep)),
            'mtbf': float(r2(run / k)) if k else None, 'mttr': float(r2(rep / k)) if k else None,
            'availability': float(r2(run * 100 / (run + rep))) if run + rep else None}


def oee_state(machine, d1, d2):
    o = S.oee(machine, d1, d2)
    t = Decimal(machine.work_centre.oee_target or 0)
    o['target'] = float(t) if t else None
    o['below_target'] = bool(t and o['oee'] is not None and Decimal(str(o['oee'])) < t)
    return o


# ------------------------------------------------------------------ subcontracting: components to the subcontractor, dropship, used there
def sub_warehouse(partner):
    W = _inv('Warehouse')
    must(W is not None and S.inventory_on(), 'Switch on Inventory to send components to a subcontractor.')
    wh = W.objects.filter(code=f'SC{partner.pk}').first()
    if wh is None:
        wh = W.objects.create(code=f'SC{partner.pk}', name=f'At subcontractor {partner.name}'[:120], partner=partner, allow_negative=False)
    return wh


def _sub_partner(o):
    op = o.operations.exclude(subcontractor=None).select_related('subcontractor').first()
    must(op is not None, 'The order has no subcontracted operation.')
    return op.subcontractor


def to_send(o):
    """(material line, quantity) still to give to the subcontractor"""
    out = []
    for m in o.materials.select_related('component'):
        q = Decimal(m.planned) - Decimal(m.issued) - Decimal(m.sent)
        if q > 0 and m.component.track_stock:
            out.append((m, q))
    return out


@transaction.atomic
def resupply(o, user=None):
    """the components the subcontractor needs: transferred from the order's warehouse to the subcontractor's location"""
    must(o.status in OPEN, 'Release the order first.')
    sup = _sub_partner(o)
    wh = sub_warehouse(sup)
    rows = to_send(o)
    must(rows, 'Nothing left to send to the subcontractor.')
    must(o.warehouse_id, 'Choose the warehouse of the order.', 'warehouse')
    res = S.call('ZeoInventory', 'post_doc', kind='transfer', warehouse_id=o.warehouse_id, to_warehouse_id=wh.pk,
                 lines=[{'product_id': m.component_id, 'qty': q} for m, q in rows], date=S.today(), reference=o.number, origin_app='manufacturing',
                 origin_ref=o.number, user=user) or {}
    for m, q in rows:
        m.sent += q
        m.save(update_fields=['sent'])
    o.sub_warehouse = wh
    o.save(update_fields=['sub_warehouse'])
    return res.get('number', ''), sup, rows


@transaction.atomic
def dropship(o, supplier, user=None):
    """the components bought from a supplier and delivered straight to the subcontractor: a purchase order to the subcontractor's location"""
    must(o.status in OPEN, 'Release the order first.')
    must(S.purchase_on(), 'Switch on the Purchase app to buy the components.')
    sup = _sub_partner(o)
    wh = sub_warehouse(sup)
    rows = to_send(o)
    must(rows, 'Nothing left to send to the subcontractor.')
    from django.apps import apps
    PO = apps.get_model('ZeoPurchase', 'Order')
    POL = apps.get_model('ZeoPurchase', 'OrderLine')
    from ZeoPurchase import services as PS
    from ZeoPurchase.app import app as papp
    po = PO.objects.create(supplier=supplier, date=S.today(), expected_date=o.start_date or o.due_date, warehouse=wh, status='draft', created_by=user,
                           notes=f'Deliver to the subcontractor {sup.name} for production order {o.number}', number=papp.next_number('order', 'PO'),
                           project_id=o.project_id)
    for m, q in rows:
        ln = POL(order=po, product=m.component, description=str(m.component)[:255], qty=q, price=m.component.cost_price or 0)
        PS.price_line(ln)
        ln.save()
        m.sent += q
        m.save(update_fields=['sent'])
    PS.totals(po)
    o.sub_warehouse = wh
    o.save(update_fields=['sub_warehouse'])
    return po


@transaction.atomic
def use_at_sub(o, user=None):
    """the components the subcontractor used: issued to work in progress from its location (what is there, up to what the order needs)"""
    must(o.status in OPEN, 'Release the order first.')
    must(o.sub_warehouse_id, 'Send the components to the subcontractor first.')
    from ZeoInventory import services as IS
    picked = []
    for m in o.materials.select_related('component'):
        need = Decimal(m.planned) - Decimal(m.issued)
        if need <= 0:
            continue
        have = Decimal(IS.on_hand(m.component, o.sub_warehouse)) if m.component.track_stock else need
        q = min(need, have)
        if q > 0:
            picked.append((m, q))
    must(picked, 'The subcontractor has none of the components left (send them or receive the dropship first).')
    keep = o.warehouse_id
    o.warehouse_id = o.sub_warehouse_id   # the consumption is posted from the subcontractor's location
    try:
        v = S._issue(o, picked, S.today(), user, 'Used at the subcontractor')
    finally:
        o.warehouse_id = keep
    ProductionOrder.objects.filter(pk=o.pk).update(warehouse_id=keep)
    return v, picked


# ------------------------------------------------------------------ allocation
def allocation(warehouse=None):
    """the open orders by due date take the stock of their components first come first served → rows with what is allocated and short"""
    rows = []
    free = {}
    qs = ProductionOrder.objects.filter(status__in=OPEN + ('draft',)).select_related('product', 'warehouse').order_by('due_date', 'number', 'id')
    if warehouse is not None:
        qs = qs.filter(warehouse=warehouse)
    from ZeoInventory import services as IS
    for o in qs:
        for m in o.materials.select_related('component'):
            need = Decimal(m.planned) - Decimal(m.issued)
            if need <= 0:
                continue
            k = (m.component_id, o.warehouse_id)
            if k not in free:
                free[k] = Decimal(IS.available(m.component, o.warehouse)) if (m.component.track_stock and o.warehouse_id) else need * 1000
            got = max(D0, min(need, free[k]))
            free[k] -= got
            rows.append({'order': o.number or f'Draft {o.pk}', 'due': o.due_date, 'item': str(o.product), 'component': str(m.component),
                         'warehouse': o.warehouse.code if o.warehouse_id else '', 'needed': need, 'allocated': got, 'short': need - got, 'status': o.get_status_display(),
                         'order_id': o.pk})
    return rows


# ------------------------------------------------------------------ quality control points
def _plans(stage, product, op=None):
    qs = InspectionPlan.objects.filter(is_active=True, auto=True, stage=stage)
    out = []
    for p in qs:
        if p.product_id and p.product_id != product.pk:
            continue
        if not p.product_id and p.category_id and p.category_id != getattr(product, 'category_id', None):
            continue
        if stage == 'process' and op is not None:
            if p.operation_code and p.operation_code != (op.code or ''):
                continue
            if p.work_centre_id and p.work_centre_id != op.work_centre_id:
                continue
        out.append(p)
    return out


def _due(p):
    """counts the time and says whether the plan checks this one (every / n-th / random % / every n days)"""
    p.counter += 1
    k = max(1, int(p.freq_n or 1))
    if p.frequency == 'nth':
        go = (p.counter - 1) % k == 0   # the 1st, the (n+1)-th, the (2n+1)-th …
    elif p.frequency == 'random':
        go = random.random() * 100 < min(k, 100)
    elif p.frequency == 'days':
        go = p.last_on is None or (S.today() - p.last_on).days >= k
    else:
        go = True
    if go:
        p.last_on = S.today()
    p.save(update_fields=['counter', 'last_on'])
    return go


def auto_inspect(stage, product, qty, order=None, operation=None, lot='', reference='', trigger='manual', user=None):
    from . import gaps2 as G2
    made = []
    for p in _plans(stage, product, operation):
        if not _due(p):
            continue
        ins = G2.start_inspection(p, product, qty, order=order, lot=lot, reference=reference, user=user)
        ins.operation, ins.trigger, ins.blocking = operation, trigger, bool(p.blocking)
        ins.save(update_fields=['operation', 'trigger', 'blocking'])
        if p.blocking and lot and stage == 'receipt':
            G2._lot_status(product, lot, 'quarantine')
        made.append(ins)
    return made


def on_release(o, user=None):
    """inspections of the order: one per operation with a plan at it (in process) and the final one"""
    if o.kind != 'standard':
        return []
    made = []
    for op in o.operations.select_related('work_centre'):
        made += auto_inspect('process', o.product, o.qty, order=o, operation=op, lot='', reference=f'{o.number} {op.seq} {op.name}'[:60], trigger='operation', user=user)
    made += auto_inspect('final', o.product, o.qty, order=o, lot='', reference=o.number, trigger='output', user=user)
    return made


def h_receipt(*, items, reference='', user=None):
    """(hook for Purchase) received goods: the receipt inspections of their plans – [(product id, qty, lot)]"""
    from ZeoMasters.models import Product
    out = []
    for pid, q, lot in items:
        p = Product.objects.filter(pk=pid).first()
        if p is not None:
            out += auto_inspect('receipt', p, q, lot=lot or '', reference=reference, trigger='receipt', user=user)
    return [x.number for x in out]


def blocking_open(o, op=None):
    """the blocking inspections not passed of an operation (op) or of the order's output (op None)"""
    if not S.settings().qc_block:
        return []
    qs = Inspection.objects.filter(order=o, blocking=True).exclude(result='pass')
    qs = qs.filter(operation=op) if op is not None else qs.filter(operation__isnull=True)
    return list(qs)


# ------------------------------------------------------------------ steps of an operation (worksheet)
def bom_op(op):
    o = op.order
    if not o.bom_id:
        return None
    return S.bom_ops(o.bom).filter(seq=op.seq, name=op.name).first()


def steps_of(op):
    b = bom_op(op)
    return list(b.steps.select_related('component').all()) if b is not None else []


def results_of(op):
    last = {}
    for r in StepResult.objects.filter(operation=op).order_by('id'):
        last[r.step_id] = r
    return last


def step_photo_count(res):
    from .models import MfgFile
    return MfgFile.objects.filter(model='stepresult', object_id=res.pk).count() if res is not None else 0


def missing_steps(op):
    """the required steps of the operation not done (or failed)"""
    res = results_of(op)
    out = []
    for s in steps_of(op):
        r = res.get(s.pk)
        if not s.required:
            continue
        if r is None or not r.ok or (s.kind == 'photo' and not step_photo_count(r)):
            out.append(s)
    return out


def check_finish(op):
    """an operation is finished only when its required steps are done and its blocking inspections have passed"""
    if not S.settings().qc_block:
        return
    miss = missing_steps(op)
    must(not miss, f'{op.seq} {op.name}: do the step(s) first – ' + '; '.join(f'{s.seq} {s.title}' for s in miss[:5]) + '.', 'steps')
    ins = blocking_open(op.order, op)
    must(not ins, f'{op.seq} {op.name}: the quality check {", ".join(x.number for x in ins[:3])} must pass first.', 'inspection')


def evaluate(step, value=None, ok=None, text=''):
    """(ok, value) of a step from what was entered"""
    if step.kind == 'measure':
        must(value not in (None, ''), f'{step.title}: enter the value.', 'value')
        v = Decimal(str(value))
        good = (step.min_value is None or v >= step.min_value) and (step.max_value is None or v <= step.max_value)
        return good, v
    if step.kind == 'check':
        must(ok is not None, f'{step.title}: pass or fail?', 'ok')
        return bool(ok), None
    if step.kind in ('text', 'lot'):
        must(str(text or '').strip(), f'{step.title}: enter the {"lot / serial" if step.kind == "lot" else "note"}.', 'text')
        return True, None
    return True, None   # instruction (confirmed), photo (the photo is added to the result)


@transaction.atomic
def record_step(op, step, value=None, ok=None, text='', operator=None, user=None):
    must(op.order.status in OPEN, 'The order is not in progress.')
    must(not op.done, f'{op.seq} {op.name} is finished.')
    b = bom_op(op)
    must(b is not None and step.operation_id == b.pk, 'This step is not of the operation.')
    good, v = evaluate(step, value, ok, text)
    if step.kind == 'lot' and step.component_id:
        LR = _inv('LotRecord')
        t = str(text).strip()
        if LR is not None and LR.objects.filter(product=step.component).exists():
            must(LR.objects.filter(product=step.component, lot=t).exists() or LR.objects.filter(product=step.component, serial=t).exists(),
                 f'{step.component}: no lot or serial number {t}.', 'text')
    r = StepResult.objects.create(operation=op, step=step, value=v, text=str(text or '')[:200], ok=good, operator=operator)
    alert = None
    if not good and step.alert_on_fail:
        alert = raise_alert(f'{step.title} failed on {op.order.number} {op.seq} {op.name}'[:160], order=op.order, operation=op,
                            description=(f'Measured {n(v)} {step.unit} – limits {n(step.min_value) if step.min_value is not None else "–"} to '
                                         f'{n(step.max_value) if step.max_value is not None else "–"}.' if step.kind == 'measure' else (text or 'Check failed.')),
                            raised_by=str(operator or user or ''), user=user, priority='high')
    return r, alert


# ------------------------------------------------------------------ quality alerts
def raise_alert(title, order=None, operation=None, product=None, inspection=None, lot='', description='', raised_by='', user=None, team=None, priority='normal'):
    from .models import QualityTeam
    if team is None and inspection is not None and inspection.plan.team_id:
        team = inspection.plan.team
    team = team or QualityTeam.objects.filter(is_active=True).first()
    a = QualityAlert.objects.create(number=S.app().next_number('qalert', 'QA'), title=title[:160], date=S.today(), order=order, operation=operation,
                                    work_centre=getattr(operation, 'work_centre', None), product=product or getattr(order, 'product', None), inspection=inspection,
                                    lot=lot or getattr(order, 'lot', '') or '', team=team, priority=priority, description=description, raised_by=raised_by[:120],
                                    responsible=(team.members.first() if team is not None else None))
    _tell_team(a)
    return a


def tell(user, title, body, page, model, oid):
    """a notice in the user's inbox and bell (Chatter); nothing when Chatter is not there – in a savepoint, so a failure leaves the work done"""
    try:
        with transaction.atomic():
            from Chatter.collab import _bell
            from Chatter.models import InboxItem
            InboxItem.objects.create(user=user, kind='assigned', model=model, object_id=str(oid), record_label=title[:255], page=page, title=title[:255],
                                     body=body[:4000], from_name='Manufacturing')
            _bell(user, title, body[:300], page, model, oid)
        return True
    except Exception:   # noqa: BLE001
        return False


def _tell_team(a):
    """the team members get a notice of the new alert"""
    if a.team_id is None:
        return 0
    page = f'/main-sidebar/zeo-manufacturing/r/qalert/{a.pk}'
    return sum(1 for u in a.team.members.all() if tell(u, f'Quality alert {a.number}', a.title, page, 'qalert', a.pk))


NEXT_STAGE = {'new': 'confirmed', 'confirmed': 'in_progress', 'in_progress': 'solved', 'solved': 'closed'}


def advance(a, user=None):
    must(a.stage in NEXT_STAGE, 'The alert is closed.')
    nxt = NEXT_STAGE[a.stage]
    if nxt == 'solved':
        must((a.root_cause or '').strip() and (a.corrective or '').strip(), 'Enter the root cause and the corrective action first.', 'root_cause')
    a.stage = nxt
    if nxt == 'closed':
        a.closed_on = S.today()
    a.save(update_fields=['stage', 'closed_on'])
    return a


# ------------------------------------------------------------------ shop floor sign-in
SALT = 'zeo-mfg-shopfloor'


def set_pin(sop, pin):
    pin = str(pin or '').strip()
    must(pin.isdigit() and 4 <= len(pin) <= 8, 'The PIN is 4 to 8 digits.', 'pin')
    sop.pin_hash, sop.wrong, sop.locked = make_password(pin), 0, False
    sop.save(update_fields=['pin_hash', 'wrong', 'locked'])


def sign_in(operator_id=None, pin='', badge=''):
    """an operator signs in on the tablet with the PIN (or the badge) → a token for the shop floor screens (12 hours)"""
    if badge:
        sop = ShopOperator.objects.filter(badge=str(badge).strip(), is_active=True).select_related('employee').first()
        must(sop is not None, 'Badge not known.', 'badge')
    else:
        sop = ShopOperator.objects.filter(pk=operator_id, is_active=True).select_related('employee').first()
        must(sop is not None, 'Choose the operator.', 'operator')
        must(not sop.locked, f'{sop} is locked after wrong PINs – the production manager sets a new PIN.', 'pin')
        must(sop.pin_hash, f'{sop} has no PIN yet – the production manager sets it (Shop floor operators).', 'pin')
        if not check_password(str(pin or ''), sop.pin_hash):
            sop.wrong += 1
            sop.locked = sop.wrong >= max(1, S.settings().pin_tries or 5)
            sop.save(update_fields=['wrong', 'locked'])
            must(False, 'Wrong PIN.' + (' The operator is locked.' if sop.locked else ''), 'pin')
    sop.wrong, sop.last_in = 0, timezone.now()
    sop.save(update_fields=['wrong', 'last_in'])
    return signing.dumps({'s': sop.pk, 'e': sop.employee_id}, salt=SALT), sop


def operator_of(token):
    must(token, 'Sign in with your PIN.', 'token')
    try:
        d = signing.loads(token, salt=SALT, max_age=12 * 3600)
    except signing.BadSignature:
        must(False, 'Signed out – sign in with your PIN again.', 'token')
    sop = ShopOperator.objects.filter(pk=d.get('s'), employee_id=d.get('e'), is_active=True, locked=False).select_related('employee').first()
    must(sop is not None, 'Signed out – sign in with your PIN again.', 'token')
    return sop


def queue(wc):
    """the open operations of a work centre: running first, then by the schedule and the due date"""
    ops = (OperationLine.objects.filter(order__status__in=OPEN, done=False).filter(work_centre=wc)
           .select_related('order__product', 'machine').order_by('sched_start', 'order__due_date', 'order__number', 'seq'))
    out = []
    running = {lg.operation_id: lg for lg in TimeLog.objects.filter(operation__in=[o.pk for o in ops], started_at__isnull=False, ended_at__isnull=True)
               .select_related('operator')}
    for op in ops:
        prev = op.order.operations.filter(seq__lt=op.seq, done=False, parallel=False).exists() if not op.parallel else False
        lg = running.get(op.pk)
        out.append({'id': op.pk, 'order': op.order.number, 'order_id': op.order_id, 'item': str(op.order.product), 'qty': float(op.order.qty),
                    'done_qty': float(op.order.done_qty), 'seq': op.seq, 'name': op.name, 'planned_min': float(op.planned_min), 'actual_min': float(op.actual_min),
                    'start': op.sched_start.isoformat() if op.sched_start else None, 'due': op.order.due_date.isoformat() if op.order.due_date else None,
                    'machine': str(op.machine) if op.machine_id else '', 'waiting': prev,
                    'running': ({'log': lg.pk, 'since': lg.started_at.isoformat(), 'operator': f'{lg.operator.emp_first_name} {lg.operator.emp_last_name or ""}'.strip()}
                                if lg else None)})
    out.sort(key=lambda x: (x['running'] is None, x['waiting']))
    return out


def op_detail(op, sop=None):
    o = op.order
    res = results_of(op)
    from .models import MfgFile
    b = bom_op(op)
    files = [{'id': f.pk, 'name': f.name} for f in MfgFile.objects.filter(model='bomop', object_id=b.pk)] if b is not None else []
    steps = []
    for s in steps_of(op):
        r = res.get(s.pk)
        steps.append({'id': s.pk, 'seq': s.seq, 'kind': s.kind, 'title': s.title, 'text': s.text, 'min': float(s.min_value) if s.min_value is not None else None,
                      'max': float(s.max_value) if s.max_value is not None else None, 'unit': s.unit, 'required': s.required,
                      'component': str(s.component) if s.component_id else '',
                      'result': ({'id': r.pk, 'ok': r.ok, 'value': float(r.value) if r.value is not None else None, 'text': r.text,
                                  'photos': step_photo_count(r), 'at': r.at.isoformat()} if r else None)})
    lg = TimeLog.objects.filter(operation=op, started_at__isnull=False, ended_at__isnull=True).select_related('operator').first()
    ins = [{'id': x.pk, 'number': x.number, 'plan': str(x.plan), 'result': x.result, 'blocking': x.blocking} for x in Inspection.objects.filter(operation=op)]
    last = not o.operations.filter(done=False).exclude(pk=op.pk).exists()
    return {'id': op.pk, 'order': o.number, 'order_id': o.pk, 'item': str(o.product), 'qty': float(o.qty), 'done_qty': float(o.done_qty),
            'scrap_qty': float(o.scrap_qty), 'seq': op.seq, 'name': op.name, 'work_centre': str(op.work_centre), 'machine': str(op.machine) if op.machine_id else '',
            'planned_min': float(op.planned_min), 'actual_min': float(op.actual_min), 'done': op.done,
            'instructions': (b.instructions if b is not None else '') or '', 'files': files, 'steps': steps, 'inspections': ins,
            'components': [{'item': str(m.component), 'planned': float(m.planned), 'issued': float(m.issued)} for m in o.materials.select_related('component')],
            'running': ({'log': lg.pk, 'since': lg.started_at.isoformat(), 'operator': f'{lg.operator.emp_first_name} {lg.operator.emp_last_name or ""}'.strip(),
                         'mine': bool(sop and lg.operator_id == sop.employee_id)} if lg else None),
            'last': last, 'tracking': tracking(o.product), 'lot': o.lot or (next_lot(o) if tracking(o.product) == 'lot' else ''),
            'lot_manual': S.settings().lot_rule == 'manual', 'missing': [f'{s.seq} {s.title}' for s in missing_steps(op)],
            'blocked_by': [x.number for x in blocking_open(o, op)]}


@transaction.atomic
def floor_start(op, sop, machine_id=None, user=None):
    from . import labour as LB
    return LB.clock_on(op.order, op.pk, sop.employee_id, machine_id=machine_id, user=user)


@transaction.atomic
def floor_stop(op, sop, good=0, reject=0, down=0, finish=False, produce=None, scrap=None, lot='', serials=None, user=None):
    """pause (the time so far is reported) or finish the operation; on the last operation the output can be reported with it"""
    from . import labour as LB
    lg = TimeLog.objects.filter(operation=op, started_at__isnull=False, ended_at__isnull=True).first()
    must(lg is not None, 'The operation is not started.')
    if finish:
        check_finish(op)
    LB.clock_off(lg, good=good or 0, reject=reject or 0, down=down or 0, done=finish, user=user)
    made = None
    if finish and (produce not in (None, '', 0, '0') or scrap not in (None, '', 0, '0')):
        o = ProductionOrder.objects.get(pk=op.order_id)
        made = S.produce(o, produce or 0, scrap or 0, None, user, lot=lot, serials=serials)
    return lg, made


# ------------------------------------------------------------------ resource planning
def _aware(d, h):
    return timezone.make_aware(DT.combine(d, TM(hour=int(h) % 24, minute=int((Decimal(h) % 1) * 60))))


def _days(a, b, weekdays=5):
    d = a
    while d <= b:
        if d.isoweekday() <= weekdays or weekdays >= 7:
            yield d
        d += timedelta(days=1)


def _make_slots(role, hours, a, b, **kw):
    """the hours spread over the working days from a to b in shifts of at most 8 hours, from the day start"""
    st = S.settings()
    left = Decimal(hours)
    days = list(_days(a, max(a, b)))
    must(days, 'No working day between the dates.')
    per = max(Decimal(1), min(Decimal(8), (left / len(days)).quantize(Decimal('0.25'), rounding=ROUND_CEILING)))
    out = []
    for d in days:
        if left <= 0:
            break
        h = min(per, left)
        s = _aware(d, st.day_start or 8)
        out.append(PlanSlot.objects.create(role=role, start=s, end=s + timedelta(hours=float(h)), hours=h, **kw))
        left -= h
    while left > 0:   # more hours than the days take: on after the last day
        d = days[-1] + timedelta(days=1)
        while d.isoweekday() > 5:
            d += timedelta(days=1)
        days.append(d)
        h = min(Decimal(8), left)
        s = _aware(d, st.day_start or 8)
        out.append(PlanSlot.objects.create(role=role, start=s, end=s + timedelta(hours=float(h)), hours=h, **kw))
        left -= h
    return out


@transaction.atomic
def from_sales(so, user=None):
    """a confirmed sales order: open shifts for the services sold (hours of a role per unit) from its delivery date"""
    made = []
    a = getattr(so, 'delivery_date', None) or getattr(so, 'expected_date', None) or S.today()
    a = max(a, S.today())
    for ln in so.lines.select_related('product'):
        if not ln.product_id:
            continue
        for ps in PlanService.objects.filter(product=ln.product).select_related('role'):
            if PlanSlot.objects.filter(source='sales', sales_ref=so.number, role=ps.role).exists():
                continue
            hrs = r2(Decimal(ln.qty) * Decimal(ps.hours_per_unit))
            if hrs > 0:
                made += _make_slots(ps.role, hrs, a, a + timedelta(days=int((hrs / 8).to_integral_value(rounding=ROUND_CEILING)) + 2), source='sales',
                                    sales_ref=so.number, project_id=getattr(so, 'project_id', None), note=f'{so.number} {ln.product}'[:160])
    return made


@transaction.atomic
def from_need(need, user=None):
    """a project need: the hours not planned yet as open shifts between its dates"""
    left = Decimal(need.hours) - Decimal(need.planned)
    must(left > 0, 'The hours of this need are planned.')
    made = _make_slots(need.role, left, max(need.date_from, S.today()), need.date_to, source='project', project=need.project, need=need,
                       note=(need.note or (need.project.title if need.project_id else ''))[:160])
    need.planned = Decimal(need.planned) + sum((Decimal(x.hours) for x in made), D0)
    need.save(update_fields=['planned'])
    return made


@transaction.atomic
def from_production(o, user=None):
    """the operations of an order at work centres with a role: open shifts at their scheduled times (or from the order's start)"""
    roles = {r.work_centre_id: r for r in PlanRole.objects.filter(is_active=True).exclude(work_centre=None)}
    made = []
    t = _aware(o.start_date or S.today(), S.settings().day_start or 8)
    for op in o.operations.filter(done=False).order_by('seq'):
        r = roles.get(op.work_centre_id)
        mins = Decimal(op.planned_min) - Decimal(op.actual_min)
        if r is None or mins <= 0 or PlanSlot.objects.filter(order=o, role=r, note__startswith=f'{op.seq} ').exists():
            continue
        # v1.106.11 an operation of hundreds of millions of minutes (a mistyped quantity) overflowed the shift's hours: a clear message
        S.must(mins / 60 < Decimal('1000000'), f'Operation {op.seq} {op.name} needs {r2(mins / 60):,} hours – check the quantity of {o.number} '
               f'and the minutes of the operation before planning people.', 'quantity')
        s = op.sched_start or t
        e = op.sched_end or (s + timedelta(minutes=float(mins)))
        made.append(PlanSlot.objects.create(role=r, start=s, end=e, hours=r2(mins / 60), source='production', order=o, project=o.project,
                                            note=f'{op.seq} {op.name} – {o.number}'[:160]))
        t = e
    return made


def _hours(s):
    return Decimal(str(s.hours or 0)) or r2(Decimal((s.end - s.start).total_seconds()) / 3600)


def _week(d):
    return d - timedelta(days=d.weekday())


def busy(res, s, e, skip=None):
    q = PlanSlot.objects.filter(resource=res, start__lt=e, end__gt=s)
    if skip is not None:
        q = q.exclude(pk=skip)
    return q.exists()


def week_load(res, d):
    w = _week(d)
    a, b = _aware(w, 0), _aware(w + timedelta(days=7), 0)
    return sum((_hours(x) for x in PlanSlot.objects.filter(resource=res, start__gte=a, start__lt=b)), D0)


def week_cap(res):
    return Decimal(res.week_hours or 0) or Decimal(S.settings().plan_week_hours or 48)


def resource_free(res, s, e, hours, skip=None):
    """'' when the resource can take the shift, else why not"""
    d = timezone.localtime(s).date()
    if res.kind == 'employee' and res.employee_id:
        try:
            from . import labour as LB
            if LB.on_leave(res.employee, d):
                return f'{res} is on leave on {d:%d/%m/%Y}'
        except Exception:   # noqa: BLE001
            pass
    if busy(res, s, e, skip):
        return f'{res} has another shift then'
    if week_load(res, d) + Decimal(hours) > week_cap(res):
        return f'{res} would work more than {n(week_cap(res))} hours that week'
    return ''


def check_slot(sl):
    must(sl.end > sl.start, 'The shift must end after it starts – enter an end time later than the start time.', 'end')   # v1.107.15 said what is right, not what is wrong
    if not sl.hours:
        sl.hours = r2(Decimal((sl.end - sl.start).total_seconds()) / 3600)
    if sl.resource_id:
        r = sl.resource
        if sl.role_id and r.roles.exists():
            must(r.roles.filter(pk=sl.role_id).exists(), f'{r} does not take the role {sl.role}.', 'resource')
        why = resource_free(r, sl.start, sl.end, sl.hours, skip=sl.pk)
        must(not why, why + '.', 'resource')


@transaction.atomic
def repeat(sl):
    """a shift repeated every week for the number of weeks asked"""
    made = []
    for k in range(1, int(sl.repeat_weeks or 0) + 1):
        dt = timedelta(days=7 * k)
        if PlanSlot.objects.filter(role=sl.role, resource=sl.resource, start=sl.start + dt).exists():
            continue
        x = PlanSlot(resource=sl.resource, role=sl.role, start=sl.start + dt, end=sl.end + dt, hours=sl.hours, source=sl.source, sales_ref=sl.sales_ref,
                     project=sl.project, order=sl.order, note=sl.note)
        if x.resource_id and resource_free(x.resource, x.start, x.end, x.hours):
            x.resource = None   # cannot take it that week: an open shift
        x.save()
        made.append(x)
    return made


@transaction.atomic
def auto_assign(a, b):
    """the open shifts between two dates to the resources of the role: not on leave, without another shift, under their weekly hours –
    the least loaded first → (assigned, left open)"""
    done, left = [], []
    for sl in PlanSlot.objects.filter(resource__isnull=True, start__date__gte=a, start__date__lte=b).select_related('role').order_by('start'):
        cands = PlanResource.objects.filter(is_active=True)
        if sl.role_id:
            cands = cands.filter(roles=sl.role)
        best = None
        for r in cands:
            if resource_free(r, sl.start, sl.end, _hours(sl)):
                continue
            ld = week_load(r, timezone.localtime(sl.start).date())
            if best is None or ld < best[0]:
                best = (ld, r)
        if best is None:
            left.append(sl)
            continue
        sl.resource = best[1]
        sl.save(update_fields=['resource'])
        done.append(sl)
    return done, left


@transaction.atomic
def publish(a, b, user=None):
    """the draft shifts between two dates are published; the employees get a notice"""
    qs = list(PlanSlot.objects.filter(status='draft', start__date__gte=a, start__date__lte=b).select_related('resource__employee'))
    PlanSlot.objects.filter(pk__in=[x.pk for x in qs]).update(status='published')
    told = 0
    by = defaultdict(list)
    for x in qs:
        if x.resource_id and x.resource.employee_id:
            by[x.resource.employee].append(x)
    for emp, xs in by.items():
        u = getattr(emp, 'users', None)
        if u is not None and tell(u, 'Your planning', f'{len(xs)} shift(s) from {a:%d/%m} to {b:%d/%m} are published: '
                                  + '; '.join(f'{timezone.localtime(x.start):%a %d/%m %H:%M}–{timezone.localtime(x.end):%H:%M} {x.role or ""}' for x in xs[:8]),
                                  '/main-sidebar/zeo-manufacturing/planning', 'slot', xs[0].pk):
            told += 1
    return len(qs), told


@transaction.atomic
def copy_week(week_start, user=None):
    """the shifts of a week again the week after (open when the resource cannot take them)"""
    w = _week(week_start)
    a, b = _aware(w, 0), _aware(w + timedelta(days=7), 0)
    made = []
    for sl in PlanSlot.objects.filter(start__gte=a, start__lt=b):
        dt = timedelta(days=7)
        x = PlanSlot(resource=sl.resource, role=sl.role, start=sl.start + dt, end=sl.end + dt, hours=sl.hours, source=sl.source, sales_ref=sl.sales_ref,
                     project=sl.project, order=sl.order, note=sl.note)
        if x.resource_id and resource_free(x.resource, x.start, x.end, x.hours):
            x.resource = None
        x.save()
        made.append(x)
    return made


def gantt(a, b, group='resource'):
    """rows of bars for the planning screen, grouped by resource, role or project"""
    qs = PlanSlot.objects.filter(start__date__lte=b, end__date__gte=a).select_related('resource__employee', 'role', 'project', 'order')
    rows = defaultdict(list)
    names = {}
    for s in qs:
        if group == 'role':
            k, nm = (f'r{s.role_id}', str(s.role) if s.role_id else 'No role')
        elif group == 'project':
            k, nm = (f'p{s.project_id}', s.project.title if s.project_id else (s.sales_ref or (s.order.number if s.order_id else 'Other')))
        else:
            k, nm = (f'x{s.resource_id}', str(s.resource)) if s.resource_id else ('open', 'Open shifts')
        names[k] = nm
        rows[k].append({'id': s.pk, 'start': timezone.localtime(s.start).isoformat(), 'end': timezone.localtime(s.end).isoformat(), 'hours': float(_hours(s)),
                        'role': str(s.role) if s.role_id else '', 'colour': s.role.colour if s.role_id else '#94a3b8', 'resource': str(s.resource) if s.resource_id else '',
                        'resource_id': s.resource_id, 'open': not s.resource_id, 'status': s.status,
                        'label': (s.note or (str(s.role) if s.role_id else ''))[:60]})
    if group == 'resource':
        for r in PlanResource.objects.filter(is_active=True):
            names.setdefault(f'x{r.pk}', str(r))
            rows.setdefault(f'x{r.pk}', [])
    out = [{'key': k, 'name': names[k], 'bars': rows[k],
            'hours': float(sum((Decimal(str(x['hours'])) for x in rows[k]), D0))} for k in sorted(names, key=lambda k: (k != 'open', names[k]))]
    return out


def _att_hours(emp, a, b):
    try:
        from django.apps import apps
        A = apps.get_model('calendars', 'Attendance')
        t = D0
        for x in A.objects.filter(employee=emp, date__gte=a, date__lte=b).exclude(total_hours=None):
            t += Decimal(x.total_hours.total_seconds()) / 3600
        return r2(t)
    except Exception:   # noqa: BLE001
        return None


def _ts_hours(emp, a, b):
    try:
        from django.apps import apps
        T = apps.get_model('ProjectManagement', 'TimeSheet')
        t = D0
        for x in T.objects.filter(employee=emp, date__gte=a, date__lte=b):
            h, _, m = str(x.time_spent or '0:0').partition(':')
            t += Decimal(int(h or 0)) + Decimal(int(m or 0)) / 60
        return r2(t)
    except Exception:   # noqa: BLE001
        return None


def planned_vs_actual(a, b, employees=None):
    """per employee: hours planned, worked (attendance) and booked (timesheets) between two dates; v1.107.2 employees = the employee ids
    of the report's branches (None: every employee)"""
    rows = []
    qs = PlanResource.objects.filter(kind='employee').exclude(employee=None).select_related('employee')
    if employees is not None:
        qs = qs.filter(employee_id__in=employees)
    for r in qs.order_by('pk'):
        pl = sum((_hours(x) for x in PlanSlot.objects.filter(resource=r, start__date__gte=a, start__date__lte=b)), D0)
        att, ts = _att_hours(r.employee, a, b), _ts_hours(r.employee, a, b)
        if not pl and not att and not ts:
            continue
        rows.append({'employee': str(r), 'planned': float(r2(pl)), 'attendance': float(att) if att is not None else None, 'timesheets': float(ts) if ts is not None else None,
                     'difference': float(r2((att or D0) - pl)), 'pct': float(r2((att or D0) * 100 / pl)) if pl else None})
    return rows
