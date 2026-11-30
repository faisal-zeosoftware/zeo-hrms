"""v1.96.0 international manufacturing options.
  #260 APS optimiser (sequence by set-up family and due date, swaps that cut the changeovers without making orders later), DDMRP buffers (zones,
       net flow position, replenishment), kanban loops, multi-plant supply planning (distribution requirements between warehouses)
  #261 MES / IoT machine data (signals → stops, output and OEE), PLM item revisions with drawings, engineer to order jobs (configure to order: Sales CPQ)
  #262 electronic batch records with Part 11 e-signatures (password, meaning, hash chain), RoHS / REACH compliance of an item through its bill,
       activity-based costing
"""
import hashlib
import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from . import services as S
from .models import (ActivityPool, ActivityUse, BatchEntry, BatchRecord, Bom, DdmrpBuffer, Downtime, EtoJob, ItemRevision, KanbanLoop, KanbanSignal, MachineSignal,
                     ProductionOrder, SubstanceDeclaration)

must, r2, D0 = S.must, S.r2, S.D0


# ------------------------------------------------------------------ (#260) APS optimiser
def _family(o):
    """the set-up family of an order: the item's category (orders of one family follow each other without a changeover)"""
    return getattr(o.product, 'category_id', None) or o.product_id


def sequence(orders, changeover_min=30):
    """the order sequence for a work centre: earliest due date, then neighbours swapped when it saves a changeover and makes no order late
    → (sequence, changeovers before, changeovers after, late orders)"""
    seq = sorted(orders, key=lambda o: (o.due_date or timezone.localdate() + timedelta(days=3650), o.pk))

    def changes(s):
        return sum(1 for a, b in zip(s, s[1:]) if _family(a) != _family(b))

    def late(s):
        t = timezone.localdate()
        out = []
        for o in s:
            days = max(1, int((sum((Decimal(op.planned_min) for op in o.operations.all()), D0) + changeover_min) / 60 / 8) + 1)
            t = t + timedelta(days=days)
            if o.due_date and t > o.due_date:
                out.append(o)
        return out
    before, late0 = changes(seq), len(late(seq))
    improved = True
    while improved:
        improved = False
        for i in range(len(seq) - 2):
            a, b, c = seq[i], seq[i + 1], seq[i + 2]
            if _family(a) == _family(c) != _family(b):
                cand = seq[:i + 1] + [c, b] + seq[i + 3:]
                if changes(cand) < changes(seq) and len(late(cand)) <= late0:
                    seq, improved = cand, True
    return seq, before, changes(seq), late(seq)


# ------------------------------------------------------------------ (#260) DDMRP
def adu_of(buf, days=90):
    if buf.adu:
        return Decimal(buf.adu)
    from ZeoInventory.models import StockMove
    since = timezone.localdate() - timedelta(days=days)
    q = StockMove.objects.filter(product=buf.product, qty__lt=0, date__gte=since, doc__kind__in=('delivery', 'consumption'))
    if buf.warehouse_id:
        q = q.filter(warehouse=buf.warehouse)
    return -(q.aggregate(s=Sum('qty'))['s'] or D0) / days


def zones(buf, save=True):
    """red = ADU × DLT × LT factor (base) + base × variability (safety); yellow = ADU × DLT; green = the largest of ADU × DLT × LT factor, the MOQ and
    ADU × the order cycle"""
    adu, dlt = adu_of(buf), Decimal(buf.dlt)
    base = adu * dlt * Decimal(buf.lt_factor)
    red = base + base * Decimal(buf.var_factor)
    yellow = adu * dlt
    green = max(base, Decimal(buf.moq), adu * Decimal(buf.order_cycle))
    z = {'adu': float(r2(adu)), 'red': float(r2(red)), 'yellow': float(r2(yellow)), 'green': float(r2(green)), 'top_red': float(r2(red)),
         'top_yellow': float(r2(red + yellow)), 'top_green': float(r2(red + yellow + green))}
    if save:
        buf.zones = z
        buf.save(update_fields=['zones'])
    return z


def net_flow(buf):
    """net flow position = on hand + on order − qualified demand (sales orders due today and the spikes); the colour and what to order"""
    z = zones(buf, save=False)
    from ZeoInventory import services as IS
    oh = Decimal(IS.on_hand(buf.product, buf.warehouse)) if buf.warehouse_id else Decimal(IS.on_hand(buf.product))
    on_order = D0
    if S.purchase_on():
        from django.apps import apps as dj
        POL = dj.get_model('ZeoPurchase', 'OrderLine')
        on_order += sum((Decimal(l.qty) - Decimal(l.received) for l in POL.objects.filter(product=buf.product, order__status__in=('approved', 'sent', 'part_received'))), D0)
    on_order += sum((Decimal(o.qty) - Decimal(o.done_qty) for o in ProductionOrder.objects.filter(product=buf.product, status__in=('draft', 'released', 'in_progress'))), D0)
    demand = D0
    try:
        from ZeoSales.models import OrderLine as SOL
        spike = Decimal(z['top_red']) / 2
        for l in SOL.objects.filter(product=buf.product, order__status__in=('confirmed', 'part_delivered')):
            left = Decimal(l.qty) - Decimal(l.delivered)
            due = getattr(l.order, 'delivery_date', None) or l.order.date
            if left > 0 and (due <= timezone.localdate() or left >= spike):
                demand += left
    except Exception:   # noqa: BLE001
        pass
    nfp = oh + on_order - demand
    colour = 'red' if nfp <= Decimal(z['top_red']) else ('yellow' if nfp <= Decimal(z['top_yellow']) else ('green' if nfp <= Decimal(z['top_green']) else 'over'))
    order = max(D0, Decimal(z['top_green']) - nfp) if colour in ('red', 'yellow') else D0
    return {'on_hand': float(oh), 'on_order': float(on_order), 'demand': float(demand), 'net_flow': float(r2(nfp)), 'colour': colour, 'order': float(r2(order)),
            'priority': float(r2(nfp * 100 / Decimal(z['top_green']))) if z['top_green'] else None, **z}


# ------------------------------------------------------------------ (#260) kanban
@transaction.atomic
def kanban_signal(loop, cards=1, user=None):
    """empty cards: a production order, a purchase order or a transfer for the cards' quantity"""
    must(loop.is_active, 'The loop is switched off.')
    must(loop.empty + cards <= loop.cards, f'Only {loop.cards - loop.empty} card(s) of the loop are full.')
    qty = Decimal(loop.container_qty) * cards
    doc = ''
    if loop.source == 'make':
        o = ProductionOrder.objects.create(product=loop.product, bom=S.default_bom(loop.product), qty=qty, warehouse=loop.warehouse or S.settings().default_warehouse,
                                           source='kanban', created_by=user)
        S.release(o, user)
        doc = o.number
    elif loop.source == 'buy':
        must(loop.supplier_id, 'Name the supplier of the loop.', 'supplier')
        from ZeoPurchase.models import Order, OrderLine
        from ZeoPurchase import services as PS
        po = Order.objects.create(supplier=loop.supplier, date=timezone.localdate(), warehouse=loop.warehouse, supplier_ref='Kanban')
        ln = OrderLine(order=po, product=loop.product, description=str(loop.product), qty=qty)
        PS.price_line(ln)
        ln.save()
        PS.totals(po)
        doc = po.number or f'PO {po.pk}'
    else:
        must(loop.from_warehouse_id and loop.warehouse_id, 'Name both warehouses of the loop.')
        res = S.call('ZeoInventory', 'post_doc', kind='transfer', warehouse_id=loop.from_warehouse_id, to_warehouse_id=loop.warehouse_id, reference='Kanban',
                     lines=[{'product_id': loop.product_id, 'qty': qty}], origin_app='manufacturing', origin_ref='kanban', user=user, date=S.today()) or {}
        doc = res.get('number', '')
    loop.empty += cards
    loop.save(update_fields=['empty'])
    return KanbanSignal.objects.create(loop=loop, qty=qty, document=doc)


def kanban_filled(sig):
    must(sig.status == 'open', 'This card is back already.')
    sig.status = 'filled'
    sig.save(update_fields=['status'])
    lp = sig.loop
    lp.empty = max(0, lp.empty - int(Decimal(sig.qty) / Decimal(lp.container_qty)))
    lp.save(update_fields=['empty'])
    return lp


# ------------------------------------------------------------------ (#260) multi-plant supply planning
def drp(product, plants, central, horizon_days=30):
    """distribution requirements: each plant's (warehouse) need over the horizon against its stock → transfers from the central warehouse while it has stock"""
    from ZeoInventory import services as IS
    from ZeoInventory.intl import monthly_demand
    out = []
    central_left = Decimal(IS.on_hand(product, central))
    for wh in plants:
        hist = monthly_demand(product, wh, 3)
        daily = sum((q for _, q in hist), D0) / 90
        need = daily * horizon_days
        oh = Decimal(IS.on_hand(product, wh))
        short = max(D0, need - oh)
        send = min(short, central_left)
        central_left -= send
        out.append({'warehouse': str(wh), 'daily': float(r2(daily)), 'need': float(r2(need)), 'on_hand': float(oh), 'transfer': float(r2(send)),
                    'still_short': float(r2(short - send))})
    return out


# ------------------------------------------------------------------ (#261) MES / IoT
@transaction.atomic
def ingest(machine, rows):
    """signals [{at, state, count, reject, code}] → stored; a stop longer than a minute becomes an unplanned downtime; → (signals, downtimes)"""
    from django.utils.dateparse import parse_datetime
    n, stops = 0, 0
    for r in rows or []:
        at = parse_datetime(str(r.get('at'))) if r.get('at') else timezone.now()
        must(at is not None, 'Each signal needs its time (ISO 8601).')
        if timezone.is_naive(at):
            at = timezone.make_aware(at)
        st_ = str(r.get('state') or 'run')
        must(st_ in ('run', 'idle', 'down', 'setup'), f'Unknown state {st_}.')
        prev = MachineSignal.objects.filter(machine=machine, at__lt=at).order_by('-at').first()
        MachineSignal.objects.create(machine=machine, at=at, state=st_, count=Decimal(str(r.get('count') or 0)), reject=Decimal(str(r.get('reject') or 0)),
                                     code=str(r.get('code') or '')[:30])
        n += 1
        if prev is not None and prev.state in ('down', 'setup') and st_ != prev.state and (at - prev.at).total_seconds() >= 60:
            Downtime.objects.create(machine=machine, start=prev.at, end=at, reason='breakdown' if prev.state == 'down' else 'setup', planned=False,
                                    note=f'From the machine data {prev.code}'.strip()[:200])
            stops += 1
    return n, stops


def signal_oee(machine, d0, d1):
    """availability, performance and quality from the machine's own signals"""
    sigs = list(MachineSignal.objects.filter(machine=machine, at__date__gte=d0, at__date__lte=d1).order_by('at'))
    run_s = down_s = 0.0
    good = rej = D0
    for a, b in zip(sigs, sigs[1:]):
        dur = (b.at - a.at).total_seconds()
        if a.state == 'run':
            run_s += dur
        elif a.state in ('down', 'setup'):
            down_s += dur
    for s_ in sigs:
        good += Decimal(s_.count) - Decimal(s_.reject)
        rej += Decimal(s_.reject)
    av = run_s / (run_s + down_s) if run_s + down_s else None
    ideal = float(machine.ideal_per_hour or 0) * run_s / 3600
    pf = min(1.0, float(good + rej) / ideal) if ideal else None
    q = float(good / (good + rej)) if good + rej else None
    o = av * pf * q if None not in (av, pf, q) else None
    pc = (lambda v: round(v * 100, 2) if v is not None else None)
    return {'run_min': round(run_s / 60, 1), 'stopped_min': round(down_s / 60, 1), 'good': float(good), 'rejected': float(rej), 'availability': pc(av),
            'performance': pc(pf), 'quality': pc(q), 'oee': pc(o)}


# ------------------------------------------------------------------ (#261) PLM revisions, engineer to order
@transaction.atomic
def release_revision(rev, user=None):
    must(rev.status in ('draft', 'review'), 'Only a revision in design or review is released.')
    ItemRevision.objects.filter(product=rev.product, status='released').exclude(pk=rev.pk).update(status='obsolete')
    rev.status, rev.released_by, rev.released_at = 'released', user, timezone.now()
    rev.save(update_fields=['status', 'released_by', 'released_at'])
    if rev.bom_id:
        Bom.objects.filter(product=rev.product, is_default=True).exclude(pk=rev.bom_id).update(is_default=False)
        Bom.objects.filter(pk=rev.bom_id).update(is_default=True, status='approved')
    return rev


def eto_cost(job):
    """budget against the actual: engineering hours, the purchase orders and the production orders of the job"""
    eng = r2(Decimal(job.engineering_hours) * Decimal(job.engineering_rate))
    mos = ProductionOrder.objects.filter(source='eto', source_ref=job.number)
    made = sum((Decimal(o.material_cost) + Decimal(o.labour_cost) + Decimal(o.overhead_cost) + Decimal(getattr(o, 'subcontract_cost', 0) or 0) for o in mos), D0)
    bought = D0
    if S.purchase_on():
        from django.apps import apps as dj
        PO = dj.get_model('ZeoPurchase', 'Order')
        bought = sum((Decimal(p.total) for p in PO.objects.filter(supplier_ref=f'ETO {job.number}').exclude(status='cancelled')), D0)
    actual = eng + made + bought
    return {'engineering': float(eng), 'production': float(r2(made)), 'purchases': float(r2(bought)), 'actual': float(r2(actual)), 'budget': float(job.budget),
            'left': float(r2(Decimal(job.budget) - actual))}


@transaction.atomic
def eto_advance(job, user=None):
    """engineering → buying (the design bill must exist) → production (the production order of the design) → delivered"""
    if job.stage == 'engineering':
        must(job.bom_id, 'The design bill of materials is needed first.', 'bom')
        job.stage = 'procurement'
    elif job.stage == 'procurement':
        o = ProductionOrder.objects.create(product=job.product or job.bom.product, bom=job.bom, qty=job.bom.qty or 1, warehouse=S.settings().default_warehouse,
                                           due_date=job.due_date, source='eto', source_ref=job.number, created_by=user)
        S.release(o, user)
        job.stage = 'production'
    elif job.stage == 'production':
        open_ = ProductionOrder.objects.filter(source='eto', source_ref=job.number).exclude(status__in=('done', 'closed', 'cancelled')).count()
        must(open_ == 0, 'The production orders of the job are not finished.')
        job.stage = 'delivered'
    else:
        must(False, 'The job is delivered.')
    job.save(update_fields=['stage'])
    return job


# ------------------------------------------------------------------ (#262) electronic batch record, Part 11 e-signatures
def _entry_hash(prev, record_id, step, value, meaning, user_id, at):
    return hashlib.sha256(json.dumps([prev, record_id, step, value, meaning, user_id, at.isoformat()]).encode()).hexdigest()


def open_record(order, steps=None):
    br, _ = BatchRecord.objects.get_or_create(order=order, defaults={'steps': steps or [{'step': i + 1, 'instruction': op.name, 'verify': False}
                                                                                         for i, op in enumerate(order.operations.all().order_by('seq'))]})
    return br


@transaction.atomic
def sign(record, step, user, password, meaning, value=''):
    """an electronic signature: the signer's password again (two components with the user name), the meaning, the time; linked to the entry before"""
    must(record.status in ('open', 'review'), 'The batch record is closed.')
    must(user is not None and user.check_password(password or ''), 'The password is not right – the signature is not recorded.', 'password')
    must(meaning in ('performed', 'verified', 'reviewed', 'approved'), 'Choose the meaning of the signature.', 'meaning')
    st_ = next((s_ for s_ in record.steps or [] if int(s_.get('step')) == int(step)), None)
    must(st_ is not None or meaning in ('reviewed', 'approved'), f'Step {step} is not in the record.', 'step')
    if meaning == 'verified':
        done_by = record.entries.filter(step=step, meaning='performed').values_list('user_id', flat=True)
        must(done_by.exists(), 'The step is performed before it is verified.')
        must(user.pk not in list(done_by), 'The person who performed the step does not verify it.')
    if meaning in ('reviewed', 'approved'):
        need = [int(s_['step']) for s_ in record.steps or []]
        done = set(record.entries.filter(meaning='performed').values_list('step', flat=True))
        must(set(need) <= done, 'Every step is performed before the QA review.')
        ver = [int(s_['step']) for s_ in record.steps or [] if s_.get('verify')]
        vdone = set(record.entries.filter(meaning='verified').values_list('step', flat=True))
        must(set(ver) <= vdone, 'The steps to verify are verified before the QA review.')
    last = record.entries.order_by('-id').first()
    prev = last.hash if last else ''
    at = timezone.now()
    h = _entry_hash(prev, record.pk, int(step), str(value), meaning, user.pk, at)
    e = BatchEntry.objects.create(record=record, step=int(step), value=str(value)[:200], meaning=meaning, user=user,
                                  signed_name=(user.get_full_name() or user.get_username())[:150], at=at, prev_hash=prev, hash=h)
    if meaning == 'approved':
        record.status = 'released'
        record.save(update_fields=['status'])
    elif meaning == 'reviewed':
        record.status = 'review'
        record.save(update_fields=['status'])
    return e


def audit(record):
    """the hash chain of the record intact (no entry changed, removed or put in between)"""
    prev, bad = '', []
    for e in record.entries.order_by('id'):
        if e.prev_hash != prev or _entry_hash(prev, record.pk, e.step, e.value, e.meaning, e.user_id, e.at) != e.hash:
            bad.append(e.pk)
        prev = e.hash
    return not bad, bad


# ------------------------------------------------------------------ (#262) RoHS and REACH
ROHS_LIMITS = {'Pb': 1000, 'Hg': 1000, 'Cd': 100, 'CrVI': 1000, 'PBB': 1000, 'PBDE': 1000, 'DEHP': 1000, 'BBP': 1000, 'DBP': 1000, 'DIBP': 1000}
SVHC_LIMIT = 1000   # 0.1 % by weight of the article (REACH Art. 33)


def compliance(product, depth=0, seen=None):
    """the item's own declarations and those of its components (through the default bill): RoHS over the limits (homogeneous material, ppm) and SVHC above
    0.1 % – → {'rohs': [...], 'svhc': [...], 'ok': bool, 'missing': [items without a declaration]}"""
    seen = seen or set()
    out = {'rohs': [], 'svhc': [], 'missing': []}
    if product.pk in seen or depth > 8:
        return out
    seen.add(product.pk)
    decl = list(SubstanceDeclaration.objects.filter(product=product))
    for d_ in decl:
        if d_.rohs and Decimal(d_.ppm) > ROHS_LIMITS.get(d_.rohs, 1000):
            out['rohs'].append({'item': str(product), 'substance': d_.get_rohs_display(), 'ppm': float(d_.ppm), 'limit': ROHS_LIMITS.get(d_.rohs, 1000)})
        if d_.svhc and Decimal(d_.ppm) > SVHC_LIMIT:
            out['svhc'].append({'item': str(product), 'substance': d_.substance, 'cas': d_.cas, 'ppm': float(d_.ppm)})
    b = S.default_bom(product)
    if b is not None:
        for ln in b.lines.select_related('component'):
            sub = compliance(ln.component, depth + 1, seen)
            for k in out:
                out[k] += sub[k]
    elif not decl:
        out['missing'].append(str(product))
    out['ok'] = not out['rohs'] and not out['svhc']
    return out


# ------------------------------------------------------------------ (#262) activity-based costing
def pool_cost(pool, d0, d1):
    if pool.accounts and S.ledger_on():
        from ZeoLedger import services as LS
        from ZeoLedger.models import GLAccount
        tot = D0
        for code in [c.strip() for c in pool.accounts.split(',') if c.strip()]:
            a = GLAccount.objects.filter(code=code).first()
            if a is not None:
                tot += LS.balance(a, d1, d0)
        return tot
    return Decimal(pool.cost)


def rate(pool, d0, d1):
    used = ActivityUse.objects.filter(pool=pool, date__gte=d0, date__lte=d1).aggregate(s=Sum('qty'))['s'] or D0
    base = Decimal(pool.capacity) if pool.capacity else Decimal(used)
    return (pool_cost(pool, d0, d1) / base) if base else D0


@transaction.atomic
def allocate(d0, d1):
    """the cost of each activity pool shared by what each order and item used of its driver → {pool: (rate, allocated, unused capacity cost)}"""
    out = {}
    for pool in ActivityPool.objects.all():
        rt = rate(pool, d0, d1)
        tot = D0
        for u in ActivityUse.objects.filter(pool=pool, date__gte=d0, date__lte=d1):
            u.cost = r2(Decimal(u.qty) * rt)
            u.save(update_fields=['cost'])
            tot += u.cost
        out[pool.code] = (r2(rt), r2(tot), r2(pool_cost(pool, d0, d1) - tot))
    return out


def abc_by_item(d0, d1):
    agg = defaultdict(lambda: defaultdict(lambda: D0))
    for u in ActivityUse.objects.filter(date__gte=d0, date__lte=d1).select_related('pool', 'order__product', 'product'):
        item = str(u.product or (u.order.product if u.order_id else '—'))
        agg[item][u.pool.code] += Decimal(u.cost)
    return {k: dict(v) for k, v in agg.items()}
