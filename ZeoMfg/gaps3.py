"""v1.106.5 the Manufacturing gaps found on 1.106.4 (30 Nov 2026):
* return the unused components to stock (from work in progress, at the cost they were issued at, with their lots / serial numbers);
* stop an order that has materials or time but no output – everything back, the order cancelled, nothing left in work in progress;
* undo an output reported by mistake – the made items back into work in progress at their stock cost;
* actual cost – at closing, the normal variance of the output still in stock goes into its stock value (FIFO / average items)."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from . import services as S
from .models import Movement
from .services import D0, call, inventory_on, ledger_on, must, r2, r4

STOCK_PLACES = Decimal('0.0001')


def _wh_op(o, code):
    """the warehouse's operation type of Manufacturing (Make the operation types), when it has one"""
    try:
        from ZeoInventory.models import OperationType
        if o.warehouse_id and OperationType.objects.filter(warehouse_id=o.warehouse_id, code=f'{o.warehouse.code}-{code}').exists():
            return f'{o.warehouse.code}-{code}'
    except Exception:   # noqa: BLE001
        pass
    return ''


def _post(kind, o, lines, on, user, reason, op=''):
    return call('ZeoInventory', 'post_doc', kind=kind, warehouse_id=o.warehouse_id, lines=lines, date=on, reference=o.number,
                origin_app='manufacturing', origin_ref=o.number, user=user, reason_code=reason, operation_code=op,
                project_id=getattr(o, 'project_id', None)) or {}


def _tracking(product):
    from . import floor as FL
    return FL.tracking(product)


def held_in_wip(o, m):
    """{(lot, serial): qty} of a component still in work in progress for the order: issued less returned (Inventory moves of the order)"""
    from ZeoInventory.models import StockMove
    qs = StockMove.objects.filter(product_id=m.component_id, doc__origin_app='manufacturing', doc__origin_ref=o.number,
                                  doc__reason__code__in=('MFG-ISSUE', 'MFG-OUTPUT'), doc__status='posted')
    out = {}
    for r in qs.values('lot', 'serial').annotate(q=Sum('qty')):
        q = -Decimal(r['q'] or 0)   # issued = negative moves, returned = positive
        if q > 0:
            out[(r['lot'] or '', r['serial'] or '')] = q
    return out


def unused(o, m, finished=None):
    """what of a component is not needed: when the order is finished (done, or `finished`), the issued less what the quantity made and
    scrapped needed; while it is still being made, only what was issued above the plan"""
    issued, planned = Decimal(m.issued), Decimal(m.planned)
    fin = (o.status == 'done') if finished is None else finished
    if fin and Decimal(o.qty) > 0:
        need = r4(planned * (Decimal(o.done_qty) + Decimal(o.scrap_qty)) / Decimal(o.qty))
    else:
        need = planned
    return max(D0, issued - need)


def return_rows(o):
    """the table of Return components: planned, issued, what can come back (everything issued) and the quantity proposed (what is not
    needed: when the order is done, what the output did not use; while it is being made, what was issued above the plan)"""
    out = []
    for i, m in enumerate(o.materials.select_related('component', 'component__uom').order_by('id')):
        row = {'line': m.pk, 'item': f'{m.component}' + (f' ({m.component.uom.code})' if getattr(m.component, 'uom', None) else ''),
               'ordered': m.planned, 'done': m.issued, 'left': m.issued, 'start': unused(o, m)}
        if i == 0:
            row['heads'] = ['Planned', 'Issued', 'Can come back', 'Return now']
        out.append(row)
    return out


@transaction.atomic
def return_materials(o, qtys=None, on=None, user=None, finished=None, note=''):
    """components back from work in progress to stock: {material id: qty, or {qty, lot, serials}}, or every unused quantity.
    Each comes back at the cost it was issued at (the material line's value per unit issued): Dr stock, Cr work in progress."""
    must(o.status in ('released', 'in_progress', 'done'), 'Components are returned while the order is open (before it is closed).')
    on = on or S.today()
    rows, per = [], []
    for m in o.materials.select_related('component').order_by('id'):
        x = (qtys or {}).get(str(m.pk), (qtys or {}).get(m.pk)) if qtys else unused(o, m, finished)
        lot, sns = '', []
        if isinstance(x, dict):
            lot, sns = str(x.get('lot') or '').strip(), [str(v).strip() for v in (x.get('serials') or []) if str(v).strip()]
            x = x.get('qty') or len(sns) or 0
        q = r4(Decimal(str(x or 0)))
        if q <= 0:
            continue
        must(q <= Decimal(m.issued) + Decimal('0.00005'), f'{m.component}: {q.normalize():f} to return – only {Decimal(m.issued).normalize():f} was issued to the order.', 'qtys')
        unit = (Decimal(m.value) / Decimal(m.issued)) if Decimal(m.issued) else S.unit_cost(m.component, o.warehouse)
        lines = []
        if m.component.track_stock and inventory_on():
            tr = _tracking(m.component)
            held = held_in_wip(o, m)
            if tr == 'serial':
                must(q == q.to_integral_value(), f'{m.component} is tracked by serial number – return whole units.', 'qtys')
                have = [sn for (lt, sn), h in held.items() if sn]
                sns = sns or have[-int(q):]
                must(len(sns) == int(q), f'{m.component}: name the {int(q)} serial number(s) to return.', 'qtys')
                bad = [sn for sn in sns if sn not in have]
                must(not bad, f'{m.component}: {", ".join(bad[:5])} not issued to this order.', 'qtys')
                lines = [{'product_id': m.component_id, 'qty': Decimal(1), 'serial': sn, 'unit_cost': unit} for sn in sns]
            elif tr == 'lot':
                left = q
                lots = [(lt, h) for (lt, sn), h in held.items() if lt]
                if lot:
                    lots = [(lt, h) for lt, h in lots if lt == lot]
                    must(lots, f'{m.component}: lot {lot} was not issued to this order.', 'qtys')
                for lt, h in reversed(lots):   # the last lots issued come back first
                    take = min(h, left)
                    if take > 0:
                        lines.append({'product_id': m.component_id, 'qty': take, 'lot': lt, 'unit_cost': unit})
                        left -= take
                must(left <= Decimal('0.00005'), f'{m.component}: {left.normalize():f} more than the lots issued to this order.', 'qtys')
            else:
                lines = [{'product_id': m.component_id, 'qty': q, 'unit_cost': unit}]
        rows += lines
        per.append((m, q, unit, len(lines)))
    must(per, 'Nothing to return – every component issued is needed for this order.')
    val, docno, vals = D0, '', []
    if rows:
        res = _post('adjustment', o, rows, on, user, 'MFG-OUTPUT', _wh_op(o, 'MFG-RET'))
        docno, vals = res.get('number', ''), [Decimal(str(v)) for v in (res.get('lines') or [])]
    i = 0
    total_q = D0
    for m, q, unit, nl in per:
        if nl:
            v = sum(vals[i:i + nl], D0) if vals else r2(q * unit)
            i += nl
        else:
            v = r2(q * unit)
        v = min(abs(v), Decimal(m.value)) if Decimal(m.issued) == q else abs(v)
        m.issued -= q
        m.value -= v
        if m.issued <= 0:
            m.value = D0
        m.save(update_fields=['issued', 'value'])
        val += v
        total_q += q
    o.material_cost -= val
    o.save(update_fields=['material_cost'])
    Movement.objects.create(order=o, kind='return', date=on, qty=total_q, value=val, document=docno, created_by=user,
                            note=(note or 'Unused components back to stock')[:200])
    return val, docno


def _order_entries(o):
    """the order's own journals in Accounting (time, overhead, energy, activity costs) – not the stock documents' and not the variance"""
    from ZeoLedger.models import Entry
    return Entry.objects.filter(source_ref=f'mfg:{o.number}').exclude(status__in=('cancelled', 'draft')).exclude(narration__icontains='production variance') \
        .exclude(narration__icontains='stopped')


@transaction.atomic
def stop(o, on=None, user=None, reason=''):
    """an order with materials or time but nothing made or scrapped: the components back to stock, the order's journals taken back,
    the order cancelled – nothing stays in work in progress"""
    must(o.status in ('released', 'in_progress'), 'Only an open order is stopped.')
    must(not Decimal(o.done_qty) and not Decimal(o.scrap_qty),
         'Something was made or scrapped on this order – undo the output first, or close the order.')
    must(not Decimal(o.subcontract_cost or 0), 'A subcontractor\'s bill is booked on this order – close the order instead (the bill stays in its cost).')
    must(not o.losses.exists(), 'Process losses are recorded on this order – close it instead.')
    on = on or S.today()
    back = D0
    if o.materials.filter(issued__gt=0).exists():
        back, _ = return_materials(o, {str(m.pk): (str(m.issued)) for m in o.materials.filter(issued__gt=0)} or None, on, user,
                                   note='Order stopped – the components back to stock')
        # a serial / lot component returns by what was issued
    taken = D0
    if ledger_on():
        from ZeoLedger import services as LS
        from ZeoLedger.models import Journal
        lines = []
        for e in _order_entries(o):
            for ln in e.lines.all():
                lines.append({'account': ln.account, 'debit': ln.credit, 'credit': ln.debit})
        if lines:
            wip = S._wip_account()
            taken = sum((Decimal(x['credit']) - Decimal(x['debit']) for x in lines if x['account'].pk == wip.pk), D0)
            S._pdims([x for x in lines if x['account'].pk == wip.pk], o)
            j = Journal.objects.filter(code='GJ').first() or Journal.objects.first()
            LS.make_entry(j, on, lines, narration=f'{o.number} stopped – time and overhead taken back', reference=o.number, source='outbox',
                          source_ref=f'mfg:{o.number}', user=user)
    took = r2(Decimal(o.labour_cost) + Decimal(o.overhead_cost) + Decimal(getattr(o, 'energy_cost', 0) or 0))
    o.labour_cost = o.overhead_cost = D0
    if hasattr(o, 'energy_cost'):
        o.energy_cost = D0
    o.status = 'cancelled'
    o.note = (((o.note or '') + '\n') if o.note else '') + f'Stopped on {on:%d/%m/%Y}' + (f': {reason}' if reason else '')
    o.save(update_fields=['labour_cost', 'overhead_cost', 'energy_cost', 'status', 'note'] if hasattr(o, 'energy_cost') else ['labour_cost', 'overhead_cost', 'status', 'note'])
    Movement.objects.create(order=o, kind='close', date=on, value=D0, created_by=user, note=f'Stopped – components {back:,.2f} back to stock, time {took:,.2f} taken back'[:200])
    return back, took


@transaction.atomic
def undo_output(o, qty, on=None, user=None, serials=None, lot=''):
    """a quantity reported as made by mistake: out of stock back into work in progress (at its stock cost) and off the order"""
    must(o.status in ('in_progress', 'done'), 'Output is undone on an open order (before it is closed).')
    must(o.kind == 'standard', 'Rework and disassembly orders are corrected with a new order.')
    q = r4(Decimal(str(qty or 0)))
    must(q > 0, 'Enter the quantity to take back.', 'qty')
    must(q <= Decimal(o.done_qty), f'Only {Decimal(o.done_qty).normalize():f} was reported as made.', 'qty')
    on = on or S.today()
    val, docno = r2(q * Decimal(o.unit_cost)), ''
    if inventory_on() and o.product.track_stock:
        tr = _tracking(o.product)
        st = S.settings()
        row = {'product_id': o.product_id, 'qty': q}
        rows = [row]
        if tr == 'serial':
            sns = [str(x).strip() for x in (serials or []) if str(x).strip()]
            must(q == q.to_integral_value() and len(sns) == int(q), f'{o.product} is tracked by serial number – name the {int(q)} serial number(s) to take back.', 'serials')
            rows = [{'product_id': o.product_id, 'qty': Decimal(1), 'serial': sn} for sn in sns]
        elif tr == 'lot':
            row['lot'] = (lot or o.lot or '').strip()
            must(row['lot'], f'{o.product} is tracked by lot – enter the lot to take back.', 'lot')
        from ZeoInventory import services as IS
        ob = None
        if st.output_steps == '2' and st.output_bin and Decimal(o.to_put_away) >= q:
            from . import gaps2 as G2
            ob = G2._bin(o.warehouse, st.output_bin)
            for r in rows:
                r['bin_id'] = getattr(ob, 'pk', None)
        for r in rows:
            have = IS.on_hand(o.product, o.warehouse, lot=r.get('lot') or None, serial=r.get('serial') or None, bin_=ob)
            must(have >= r['qty'], f'{o.product}{" lot " + r["lot"] if r.get("lot") else ""}{" " + r["serial"] if r.get("serial") else ""}: '
                                   f'only {have.normalize():f} in {o.warehouse} – it was moved, sold or used already.', 'qty')
        res = _post('consumption', o, rows, on, user, 'MFG-ISSUE', _wh_op(o, 'MFG-ISS'))
        out_val, docno = abs(Decimal(str(res.get('value') or val))), res.get('number', '')
        # an average-cost item leaves at the average, not at what the order put in: the difference goes back to the stock held, so the
        # undo takes out exactly the order's cost (else making it again left a variance)
        diff = r2(out_val - val)
        if diff and IS.method_of(o.product) == 'average' and IS.on_hand(o.product, o.warehouse) > 0:
            try:
                _post('adjustment', o, [{'product_id': o.product_id, 'qty': D0, 'adj_type': 'cost_in' if diff > 0 else 'cost_out', 'cost_amount': abs(diff)}],
                      on, user, 'MFG-OUTPUT')
            except Exception:   # noqa: BLE001 nothing held to carry it: the difference stays in the order (its variance)
                val = out_val
        else:
            val = out_val
        if ob is not None:
            o.to_put_away -= q
        if tr == 'serial':
            o.serials = [x for x in (o.serials or []) if x not in set(str(s).strip() for s in serials)]
    o.done_qty -= q
    o.output_value -= val
    if Decimal(o.done_qty) + Decimal(o.scrap_qty) < Decimal(o.qty):
        o.status = 'in_progress'
    o.save(update_fields=['done_qty', 'output_value', 'status', 'to_put_away', 'serials'])
    Movement.objects.create(order=o, kind='output', date=on, qty=-q, value=-val, document=docno, created_by=user,
                            note='Output undone – back into work in progress')
    return val, docno


def output_held(o, made):
    """how much of the order's output is still in stock: FIFO – its own cost layers not used yet (exact); average – what was made less
    everything of the item that left the warehouse since the first output (what left counts as this order's first: the cautious share)"""
    from ZeoInventory import services as IS
    from ZeoInventory.models import CostLayer, StockMove
    outs = StockMove.objects.filter(product_id=o.product_id, doc__origin_app='manufacturing', doc__origin_ref=o.number, qty__gt=0,
                                    doc__reason__code='MFG-OUTPUT')
    if IS.method_of(o.product) == 'fifo':
        left = CostLayer.objects.filter(move__in=outs).aggregate(s=Sum('qty_left'))['s'] or 0
        return min(made, max(D0, Decimal(left)))
    first = outs.order_by('date').values_list('date', flat=True).first()
    if first is None:
        return D0
    gone = -Decimal(StockMove.objects.filter(product_id=o.product_id, warehouse_id=o.warehouse_id, date__gte=first, qty__lt=0)
                    .exclude(doc__origin_app='manufacturing', doc__origin_ref=o.number).aggregate(s=Sum('qty'))['s'] or 0)
    have = max(D0, IS.on_hand(o.product, o.warehouse))
    return min(have, max(D0, made - gone))


def variance_to_stock(o, v, parts, on, user):
    """actual cost (set-up switch): the part of the normal variance (not the scrap variance) that belongs to the output still in stock
    goes into the item's stock value – Dr / Cr stock, Cr / Dr work in progress; returns (amount, document, parts left for the variance)"""
    st = S.settings()
    if not getattr(st, 'variance_to_stock', False) or not v or not inventory_on() or not o.product.track_stock or S._inv_periodic():
        return D0, '', parts
    from ZeoInventory import services as IS
    if IS.method_of(o.product) not in ('fifo', 'average'):
        return D0, '', parts
    made = Decimal(o.done_qty)
    if made <= 0:
        return D0, '', parts
    held = output_held(o, made)
    if held <= 0:
        return D0, '', parts
    ratio = held / made
    normal = {k: Decimal(x) for k, x in parts.items() if k != 'scrap'}
    amt = r2(sum(normal.values(), D0) * ratio)
    if not amt:
        return D0, '', parts
    line = {'product_id': o.product_id, 'qty': D0, 'adj_type': 'cost_in' if amt > 0 else 'cost_out', 'cost_amount': abs(amt)}
    if _tracking(o.product) == 'lot' and o.lot:
        line['lot'] = o.lot
    res = _post('adjustment', o, [line], on, user, 'MFG-OUTPUT')
    left = dict(parts)
    for k, x in normal.items():
        left[k] = r2(Decimal(x) - Decimal(x) * ratio)
    # the rounding difference stays with the largest part
    diff = r2(sum((Decimal(x) for x in parts.values()), D0) - amt - sum((Decimal(x) for x in left.values()), D0))
    if diff and left:
        k = max(left, key=lambda z: abs(Decimal(left[z])))
        left[k] = r2(Decimal(left[k]) + diff)
    return amt, res.get('number', ''), {k: x for k, x in left.items() if Decimal(x)}
