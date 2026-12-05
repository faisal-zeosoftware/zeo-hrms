"""v1.96.0 Manufacturing gaps, part 2: (#249) operation types and 1 / 2-step picking and put-away, (#252) routing details and bills by variant,
(#253) quality – inspection plans, non-conformances with CAPA (serious ones in ZEO HSE), retained samples, (#255) yield control – loss categories,
tolerance hold and review, SPC, yield by lot, catch weight, (#256) planning – statistical forecast, material-aware scheduling, what-if versions,
forecast accuracy, (#257) industry packs."""
import math
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.apps import apps as dj
from django.db import transaction
from django.utils import timezone

from . import services as S
from .models import (Bom, Inspection, InspectionPlan, LossCategory, LossRecord, MaterialLine, Movement, Nonconformance, OperationLine, PlanVersion,
                     ProductionOrder, RetainedSample, YieldReason)

must, r2, r4, D0 = S.must, S.r2, S.r4, S.D0


# ------------------------------------------------------------------ (#252) bills by variant
def _inv(name):
    try:
        return dj.get_model('ZeoInventory', name)
    except LookupError:
        return None


def variant_codes(product):
    """{ATTRIBUTE CODE: VALUE CODE} of a variant item; {} for an ordinary item"""
    V, AV = _inv('Variant'), _inv('AttributeValue')
    if V is None or product is None:
        return {}
    v = V.objects.filter(product=product).first()
    if v is None:
        return {}
    ids = [int(x) for x in (v.key or '').split('-') if x.isdigit()]
    out = {}
    for av in AV.objects.filter(pk__in=ids).select_related('attribute'):
        out[(av.attribute.code or av.attribute.name).upper()] = (av.code or av.value).upper()
    return out


def template_of(product):
    V = _inv('Variant')
    v = V.objects.filter(product=product).select_related('template__product').first() if V is not None and product is not None else None
    return v.template.product if v is not None else None


def variant_like(component, codes):
    """the variant of a component (a template item) with the same values for the attributes they share"""
    VT, V = _inv('VariantTemplate'), _inv('Variant')
    if VT is None or not codes:
        return component
    t = VT.objects.filter(product=component).first()
    if t is None:
        return component
    for v in V.objects.filter(template=t, is_active=True).select_related('product'):
        mine = variant_codes(v.product)
        if mine and all(codes.get(k) == val for k, val in mine.items() if k in codes):
            return v.product
    return component


def line_applies(ln, codes):
    """a line 'only for the variants with COLOUR=RED' / 'SIZE=L,XL'"""
    rule = (getattr(ln, 'only_if', '') or '').strip()
    if not rule:
        return True
    if not codes:
        return False
    for part in rule.replace(';', ' ').split():
        if '=' not in part:
            continue
        k, vals = part.split('=', 1)
        if codes.get(k.strip().upper()) not in [x.strip().upper() for x in vals.split(',')]:
            return False
    return True


# ------------------------------------------------------------------ (#252) routing details
def copy_routing(o):
    """the queue and move times, crew, overlap, parallel steps and the alternative work centre of the bill's operations onto the order"""
    if o.bom_id is None:
        return
    for op in o.operations.all():
        b = S.bom_ops(o.bom).filter(seq=op.seq, name=op.name).first()
        if b is None:
            continue
        op.queue_min, op.move_min, op.crew_size, op.overlap_pct, op.parallel, op.alt_work_centre_id = (b.queue_min, b.move_min, b.crew_size, b.overlap_pct,
                                                                                                       b.parallel, b.alt_work_centre_id)
        op.save(update_fields=['queue_min', 'move_min', 'crew_size', 'overlap_pct', 'parallel', 'alt_work_centre'])


def lead_minutes(o):
    """the order's elapsed minutes on the routing: queue + run + move, overlapping and parallel steps shortening it"""
    t, prev_start, prev_len, prev = D0, D0, D0, None
    for op in o.operations.all().order_by('seq', 'id'):
        run_ = Decimal(op.planned_min)
        length = Decimal(op.queue_min or 0) + run_ + Decimal(op.move_min or 0)
        if op.parallel and prev is not None:
            start = prev_start
        else:
            start = prev_start + prev_len * Decimal(getattr(prev, 'overlap_pct', 100) or 100) / 100 if prev is not None else D0
        t = max(t, start + length)
        prev_start, prev_len, prev = start, length, op
    return r2(t)


# ------------------------------------------------------------------ (#249) operation types, picking and put-away
MFG_OPS = (('MFG-PICK', 'Production – pick to the line', 'transfer'), ('MFG-ISS', 'Production – components used', 'consumption'),
           ('MFG-OUT', 'Production – output', 'adjustment'), ('MFG-PUT', 'Production – put-away', 'transfer'), ('MFG-SCR', 'Production – scrap', 'scrap'),
           ('MFG-RET', 'Production – unused components back', 'adjustment'), ('MFG-DIS', 'Production – disassembly', 'consumption'),
           ('MFG-SUB', 'Production – to the subcontractor', 'transfer'))


def ensure_operation_types(user=None):
    """the operation types of manufacturing in each warehouse (made once, with their number prefixes)"""
    OT, W = _inv('OperationType'), _inv('Warehouse')
    if OT is None:
        return 0
    n = 0
    for w in W.objects.filter(is_active=True):
        for code, name, kind in MFG_OPS:
            pre = f'{w.code}-{code}'[:20]
            if not OT.objects.filter(warehouse=w, code=pre).exists():
                OT.objects.create(warehouse=w, name=name, kind=kind, code=pre, sequence=90)
                n += 1
    return n


def _bin(wh, code):
    B = _inv('Bin')
    if B is None or not code or wh is None:
        return None
    return B.objects.filter(warehouse=wh, code=code).first()


@transaction.atomic
def pick(o, user=None):
    """2-step picking: the components still to use go from the store to the production line bin (a transfer); they are used from there"""
    st = S.settings()
    must(st.pick_steps == '2', 'Picking to the line is not switched on (Manufacturing set-up › Components).')
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    line = _bin(o.warehouse, st.line_bin)
    must(line is not None, f'The production line bin {st.line_bin or "(none)"} is not in {o.warehouse}.')
    rows = []
    for m in o.materials.select_related('component'):
        q = Decimal(m.planned) - Decimal(m.picked)
        if q > 0 and m.component.track_stock:
            rows.append((m, q))
    must(rows, 'Everything is picked.')
    res = S.call('ZeoInventory', 'post_doc', kind='transfer', warehouse_id=o.warehouse_id, to_warehouse_id=o.warehouse_id, reference=o.number,
                 lines=[{'product_id': m.component_id, 'qty': q, 'to_bin_id': line.pk} for m, q in rows], origin_app='manufacturing', origin_ref=o.number, date=S.today(),
                 user=user, operation_code=f'{o.warehouse.code}-MFG-PICK') or {}
    for m, q in rows:
        m.picked += q
        m.save(update_fields=['picked'])
    o.picked = True
    o.save(update_fields=['picked'])
    Movement.objects.create(order=o, kind='issue', date=S.today(), qty=sum((q for _, q in rows), D0), value=0, document=res.get('number', ''),
                            note='Picked to the line (not used yet)', created_by=user)
    return res.get('number', ''), rows


def pick_list(o, user=None):
    """what to pick: item (or only its code for a secret formula), quantity, bin"""
    from . import gaps as G
    codes_only = o.bom_id and o.bom.secret and o.bom.secret_codes and not G.can_see(o.bom, user)
    return [{'item': (m.component.code or m.component.number) if codes_only else str(m.component), 'qty': float(Decimal(m.planned) - Decimal(m.picked)),
             'unit': m.component.uom.code if m.component.uom_id else ''} for m in o.materials.select_related('component', 'component__uom')
            if Decimal(m.planned) > Decimal(m.picked)]


@transaction.atomic
def put_away(o, qty=None, bin_code='', user=None):
    """2-step output: what was made waits in the receiving bin; put away moves it to its bin in the store"""
    st = S.settings()
    q = Decimal(str(qty)) if qty not in (None, '') else Decimal(o.to_put_away)
    must(q > 0 and q <= Decimal(o.to_put_away) + Decimal('0.0001'), f'At most {S.n(o.to_put_away)} is waiting to be put away.', 'qty')
    src = _bin(o.warehouse, st.output_bin)
    dst = _bin(o.warehouse, bin_code) if bin_code else None
    must(bin_code == '' or dst is not None, f'Bin {bin_code} is not in {o.warehouse}.', 'bin')
    res = S.call('ZeoInventory', 'post_doc', kind='transfer', warehouse_id=o.warehouse_id, to_warehouse_id=o.warehouse_id, reference=o.number,
                 lines=[{'product_id': o.product_id, 'qty': q, 'bin_id': getattr(src, 'pk', None), 'to_bin_id': getattr(dst, 'pk', None)}], origin_app='manufacturing',
                 origin_ref=o.number, user=user, operation_code=f'{o.warehouse.code}-MFG-PUT', date=S.today()) or {}
    o.to_put_away -= q
    o.save(update_fields=['to_put_away'])
    return res.get('number', '')


# ------------------------------------------------------------------ (#255) yield control
def expected_yield(o):
    return S.bom_yield(o.bom) * 100 if o.bom_id else Decimal(100)


def actual_yield(o):
    lost = sum((Decimal(x.qty) for x in o.losses.all()), D0)
    started = Decimal(o.done_qty) + Decimal(o.scrap_qty) + lost
    return r2(Decimal(o.done_qty) * 100 / started) if started else None


def check_yield(o):
    """below the expected yield less the tolerance the order is held for review"""
    if o.bom_id is None or not o.bom.yield_tolerance or o.kind != 'standard':
        return None
    a = actual_yield(o)
    if a is None:
        return None
    floor = expected_yield(o) - Decimal(o.bom.yield_tolerance)
    if a < floor and not o.yield_hold and not o.yield_reason_id:
        o.yield_hold = True
        o.save(update_fields=['yield_hold'])
    return a


@transaction.atomic
def record_loss(o, category, qty, note='', on=None):
    must(category is not None, 'Choose the loss category.', 'category')
    q = Decimal(str(qty or 0))
    must(q > 0, 'Enter the quantity lost.', 'qty')
    LossRecord.objects.create(order=o, category=category, qty=q, date=on or S.today(), note=note[:120])
    check_yield(o)


def review_yield(o, reason, note, user=None):
    must(reason is not None, 'Choose the reason for the yield.', 'reason')
    o.yield_hold, o.yield_reason, o.yield_note = False, reason, (note or '')[:200]
    o.save(update_fields=['yield_hold', 'yield_reason', 'yield_note'])
    return o


def spc(product, last=25):
    """batch yields of the item's closed orders with the mean and the control limits (± 3 standard deviations) – points outside are flagged"""
    ys = []
    for o in ProductionOrder.objects.filter(product=product, status__in=('done', 'closed'), kind='standard').order_by('-id')[:last]:
        a = actual_yield(o)
        if a is not None:
            ys.append((o, a))
    ys.reverse()
    if not ys:
        return {'points': [], 'mean': None, 'ucl': None, 'lcl': None}
    vals = [float(a) for _, a in ys]
    mean = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)) if len(vals) > 1 else 0.0
    ucl, lcl = mean + 3 * sd, mean - 3 * sd
    return {'points': [{'order': o.number, 'yield': float(a), 'out': float(a) > ucl + 1e-9 or float(a) < lcl - 1e-9} for o, a in ys],
            'mean': round(mean, 2), 'sd': round(sd, 3), 'ucl': round(ucl, 2), 'lcl': round(lcl, 2)}


def yield_by_lot(product):
    """the average yield of the batches by the lot of their main component (the biggest by value)"""
    agg = defaultdict(list)
    # v1.105.2 only the batches with a lot on a component (the others are never counted) – 13,000 batches without lots took 21 s
    for o in ProductionOrder.objects.filter(product=product, status__in=('done', 'closed'), materials__lot__gt='').distinct():
        main = o.materials.exclude(lot='').order_by('-value').first()
        if main is None:
            continue
        a = actual_yield(o)
        if a is not None:
            agg[(str(main.component), main.lot)].append(a)
    return [{'component': k[0], 'lot': k[1], 'batches': len(v), 'yield': r2(sum(v, D0) / len(v))} for k, v in sorted(agg.items())]


# ------------------------------------------------------------------ (#253) quality
def plan_for(product, stage):
    qs = InspectionPlan.objects.filter(is_active=True, stage=stage)
    return qs.filter(product=product).first() or (qs.filter(product__isnull=True, category_id=product.category_id).first() if getattr(product, 'category_id', None) else None)


def sample_size(plan, qty):
    q = Decimal(qty or 0)
    if plan.sampling == 'all':
        return q
    if plan.sampling == 'pct':
        return max(Decimal(1), (q * Decimal(plan.sample) / 100).to_integral_value())
    return min(q, Decimal(plan.sample)) if q else Decimal(plan.sample)


def start_inspection(plan, product, qty, order=None, lot='', reference='', user=None):
    return Inspection.objects.create(plan=plan, product=product, order=order, lot=lot, reference=reference, qty=Decimal(str(qty)), sample=sample_size(plan, qty),
                                     inspector=user, date=S.today(), number=S.app().next_number('inspection', 'QI', on=S.today()))


def _lot_status(product, lot, status):
    LR = _inv('LotRecord')
    if LR is None or not lot:
        return
    LR.objects.filter(product=product, lot=lot).update(status=status)


@transaction.atomic
def record_results(ins, results, user=None):
    """each characteristic against its limits → pass / fail; a failed lot is held (quarantine) and a non-conformance opened"""
    must(ins.result == 'open', 'The inspection is recorded already.')
    by = {str(x.get('name')): x for x in results or []}
    bad = []
    out = []
    for c in ins.plan.characteristics or []:
        nm = str(c.get('name'))
        r = by.get(nm, {})
        if c.get('kind') == 'check':
            ok = bool(r.get('ok'))
            out.append({'name': nm, 'ok': ok})
        else:
            must(r.get('value') not in (None, ''), f'Enter the value of {nm}.', 'results')
            v = Decimal(str(r['value']))
            lo = Decimal(str(c['min'])) if c.get('min') not in (None, '') else None
            hi = Decimal(str(c['max'])) if c.get('max') not in (None, '') else None
            ok = (lo is None or v >= lo) and (hi is None or v <= hi)
            out.append({'name': nm, 'value': float(v), 'ok': ok, 'min': c.get('min'), 'max': c.get('max'), 'unit': c.get('unit', '')})
        if not ok:
            bad.append(nm)
    ins.results = out
    ins.result = 'fail' if bad else 'pass'
    ins.inspector = ins.inspector or user
    ins.save(update_fields=['results', 'result', 'inspector'])
    ncr = None
    if bad:
        if ins.plan.hold_on_fail:
            _lot_status(ins.product, ins.lot, 'quarantine')
        ncr = Nonconformance.objects.create(date=S.today(), source='inspection', inspection=ins, order=ins.order, product=ins.product, lot=ins.lot,
                                            description=f'{ins.plan}: out of limits – ' + ', '.join(bad), created_by=user, number=S.app().next_number('ncr', 'NCR'))
    elif ins.lot:
        _lot_status(ins.product, ins.lot, 'available')
    return ins, ncr


def to_hse(ncr, user=None):
    """a serious non-conformance recorded in ZEO HSE as an incident (when HSE is installed)"""
    try:
        Inc = dj.get_model('ZeoHSE', 'Incident')
    except LookupError:
        return ''
    num = f'Q-{ncr.number}'[:30]
    if not Inc.objects.filter(number=num).exists():
        Inc.objects.create(number=num, title=f'Quality non-conformance {ncr.number} – {ncr.product or ""}'[:255], description=ncr.description,
                           occurred_at=timezone.now(), reported_by=user, location='Production', actual_severity=3 if ncr.severity == 'critical' else 2,
                           potential_severity=4 if ncr.severity == 'critical' else 3, investigation_required=True)
    ncr.hse_ref = num
    ncr.save(update_fields=['hse_ref'])
    return num


def ncr_progress(ncr):
    acts = ncr.actions or []
    if ncr.status != 'closed':
        ncr.status = 'capa' if acts else 'open'
    return ncr


def close_ncr(ncr):
    must(ncr.root_cause.strip(), 'Write the root cause first.', 'root_cause')
    must(ncr.disposition, 'Choose the disposition.', 'disposition')
    left = [a for a in (ncr.actions or []) if not a.get('done')]
    must(not left, f'{len(left)} action(s) are not done yet.', 'actions')
    ncr.status = 'closed'
    ncr.save(update_fields=['status'])
    return ncr


def samples_due(on=None):
    on = on or S.today()
    return RetainedSample.objects.filter(status='kept', keep_until__lt=on)


# ------------------------------------------------------------------ (#256) planning
def _monthly(product, months, on):
    """sales (deliveries) of the item per month, oldest first"""
    from django.db.models import Sum
    M = _inv('StockMove')
    first = date(on.year, on.month, 1)
    out = []
    for k in range(months, 0, -1):
        y, m = first.year, first.month - k
        while m <= 0:
            m += 12
            y -= 1
        d0 = date(y, m, 1)
        d1 = date(y + (m // 12), m % 12 + 1, 1) - timedelta(days=1)
        q = D0
        if M is not None:
            q = -(M.objects.filter(product=product, date__gte=d0, date__lte=d1, doc__kind='delivery').aggregate(s=Sum('qty'))['s'] or D0)
        out.append((d0, Decimal(q)))
    return out


def stat_forecast(product, history=None, months_ahead=3, on=None, season=12):
    """the next months from the history: level and trend (Holt's double smoothing) times the seasonal index of the month when two years of
    history are there; the planner approves the result into Forecasts"""
    on = on or S.today()
    hist = history if history is not None else _monthly(product, 24, on)
    vals = [float(q) for _, q in hist]
    must(len(vals) >= 3, 'At least three months of history are needed.')
    a, b = 0.4, 0.2
    level, trend = vals[0], (vals[1] - vals[0])
    for v in vals[1:]:
        prev = level
        level = a * v + (1 - a) * (level + trend)
        trend = b * (level - prev) + (1 - b) * trend
    idx = [1.0] * 12
    if len(vals) >= 2 * season:
        avg = sum(vals) / len(vals)
        for mth in range(12):
            xs = [vals[i] for i in range(len(vals)) if i % 12 == mth]
            idx[mth] = (sum(xs) / len(xs) / avg) if avg and xs else 1.0
    out = []
    last = hist[-1][0] if hist else date(on.year, on.month, 1)
    for k in range(1, months_ahead + 1):
        y, m = last.year, last.month + k
        while m > 12:
            m -= 12
            y += 1
        pos = (len(vals) + k - 1) % 12
        q = max(0.0, (level + trend * k) * idx[pos])
        out.append({'month': date(y, m, 1), 'qty': r2(Decimal(str(q)))})
    return out


@transaction.atomic
def approve_forecast(product, rows, user=None, note='Statistical forecast'):
    from .models import Forecast
    n = 0
    for r in rows:
        Forecast.objects.update_or_create(product=product, month=r['month'], defaults={'qty': r['qty'], 'note': note[:120]})
        n += 1
    return n


def forecast_accuracy(d0, d1):
    """per item and month: forecast against actual sales, the error and MAPE / bias"""
    from .models import Forecast
    rows = []
    agg = defaultdict(lambda: {'fc': D0, 'act': D0, 'abs': D0, 'n': 0})
    for f in Forecast.objects.filter(month__gte=d0, month__lte=d1).select_related('product'):
        act = dict(_monthly(f.product, 1, date(f.month.year + (f.month.month // 12), f.month.month % 12 + 1, 1))).get(f.month, D0)
        err = Decimal(f.qty) - act
        rows.append({'item': str(f.product), 'month': f.month.strftime('%m/%Y'), 'forecast': float(f.qty), 'actual': float(act), 'error': float(err),
                     'error_pct': float(r2(abs(err) * 100 / act)) if act else None})
        a = agg[str(f.product)]
        a['fc'] += Decimal(f.qty)
        a['act'] += act
        a['abs'] += abs(err)
        a['n'] += 1
    summary = [{'item': k, 'months': v['n'], 'forecast': float(v['fc']), 'actual': float(v['act']), 'mape': float(r2(v['abs'] * 100 / v['act'])) if v['act'] else None,
                'bias': float(r2((v['fc'] - v['act']) * 100 / v['act'])) if v['act'] else None} for k, v in sorted(agg.items())]
    return rows, summary


def material_ready(o):
    """the earliest day all the components of an order are there: available now, else the expected date of the open purchase orders"""
    day = S.today()
    for m in o.materials.select_related('component'):
        need = Decimal(m.planned) - Decimal(m.issued)
        if need <= 0 or not m.component.track_stock:
            continue
        av = D0
        if S.inventory_on() and o.warehouse_id:
            from ZeoInventory import services as IS
            av = Decimal(IS.available(m.component, o.warehouse))
        if av >= need:
            continue
        POL = dj.get_model('ZeoPurchase', 'OrderLine') if S.purchase_on() else None
        when = None
        if POL is not None:
            for pl in POL.objects.filter(product=m.component, order__status__in=('approved', 'sent', 'part_received')).select_related('order').order_by('order__expected_date'):
                av += Decimal(pl.qty) - pl.received
                if av >= need:
                    when = pl.order.expected_date or pl.order.date
                    break
        if when is None:
            return None   # not covered: the planner sees the order as waiting for material
        day = max(day, when)
    return day


@transaction.atomic
def schedule_material_aware(user=None):
    """finite scheduling that starts each order no earlier than the day its components are there, with queue / move times, overlapping and
    parallel steps, the crew and the alternative work centre when it is free sooner"""
    from datetime import datetime as DT, time as TM
    st = S.settings()
    t0 = timezone.make_aware(DT.combine(S.today(), TM(hour=min(23, st.day_start or 8))))
    free, late, waiting = {}, [], []
    k = 0
    cache = S.WindowCache()   # v1.106.11 the calendars read once, not for every day of every operation
    for o in ProductionOrder.objects.filter(status__in=('released', 'in_progress')).order_by('due_date', 'number'):
        ready = material_ready(o)
        if ready is None:
            waiting.append(o)
            continue
        t = max(t0, timezone.make_aware(DT.combine(ready, TM(hour=min(23, st.day_start or 8)))))
        prev_s = prev_e = None
        prev_overlap = Decimal(100)
        for op in o.operations.filter(done=False).select_related('work_centre', 'alt_work_centre').order_by('seq', 'id'):
            mins = max(D0, Decimal(op.planned_min) - Decimal(op.actual_min))
            if op.parallel and prev_s is not None:
                earliest = prev_s
            elif prev_s is not None:
                earliest = prev_s + (prev_e - prev_s) * float(prev_overlap / 100)
            else:
                earliest = t
            earliest += timedelta(minutes=float(op.queue_min or 0))
            best = None
            for wc in [x for x in (op.work_centre, op.alt_work_centre) if x is not None]:
                a = max(earliest, free.get(wc.pk, t0))
                s, e = S._place(wc, a, mins, cache) if mins > 0 else (a, a)
                if best is None or e < best[2]:
                    best = (wc, s, e)
            wc, s, e = best
            if wc.pk != op.work_centre_id:
                op.work_centre = wc
            op.sched_start, op.sched_end = s, e
            op.save(update_fields=['sched_start', 'sched_end', 'work_centre'])
            free[wc.pk] = e
            prev_s, prev_e, prev_overlap = s, e + timedelta(minutes=float(op.move_min or 0)), Decimal(op.overlap_pct or 100)
            t = max(t, prev_e)
            k += 1
        if o.due_date and t.date() > o.due_date:
            late.append((o, t))
    return k, late, waiting


def version_from_run(run_, name, user=None):
    rows = [{'product': p.product_id, 'item': str(p.product), 'kind': p.kind, 'qty': float(p.qty), 'due': p.due.isoformat() if p.due else ''}
            for p in run_.proposals.select_related('product')] if hasattr(run_, 'proposals') else []
    return PlanVersion.objects.create(run=run_, name=name, rows=rows, created_by=user)


def compare_version(v):
    """the what-if version against the live planned orders of its run: per item and kind, live and what-if quantities and the difference"""
    live = defaultdict(lambda: D0)
    for p in v.run.proposals.select_related('product'):
        live[(str(p.product), p.kind)] += Decimal(p.qty)
    what = defaultdict(lambda: D0)
    for r in v.rows or []:
        what[(r.get('item') or str(r.get('product')), r.get('kind'))] += Decimal(str(r.get('qty') or 0))
    keys = sorted(set(live) | set(what))
    return [{'item': k[0], 'kind': k[1], 'live': float(live[k]), 'what_if': float(what[k]), 'difference': float(what[k] - live[k])} for k in keys]


# ------------------------------------------------------------------ (#257) industry packs
from .packs import INDUSTRY   # noqa: E402  (the data lives with the packs)


@transaction.atomic
def install_pack(key):
    """an industry pack: scrap reasons, loss categories and inspection plans of the industry (what exists is kept)"""
    from .models import ScrapReason
    p = INDUSTRY.get(key)
    must(p is not None, 'Choose an industry pack.', 'pack')
    n = 0
    for code, name, cat in p['reasons']:
        _, made = ScrapReason.objects.get_or_create(code=code, defaults={'name': name, 'category': cat})
        n += made
    for code, name, pct in p['losses']:
        _, made = LossCategory.objects.get_or_create(code=code, defaults={'name': name, 'expected_pct': Decimal(str(pct))})
        n += made
    for code, name, stage, chars in p['plans']:
        _, made = InspectionPlan.objects.get_or_create(code=code, defaults={'name': name, 'stage': stage, 'characteristics': chars, 'sampling': 'fixed', 'sample': 3})
        n += made
    return n
