"""v1.96.0 Manufacturing gaps: (#248) variances by type each on its own account, (#250) subcontracting, (#251) rework and disassembly orders,
(#254) scrap with its reason and decision, (#258) running hours and energy, (#259) secret formulas.

Variances at closing (what is left in work in progress for the order, split so that the parts add up to it):
  scrap       – the standard cost of the units scrapped
  price       – materials issued at their actual cost against the standard price when released
  mix         – substitutes used instead of the components of the formula (at standard price)
  usage       – the rest of the materials against the standard for what was made and scrapped
  labour      – labour and machine absorbed against the standard for what was made and scrapped (efficiency)
  overhead    – overhead absorbed against the standard
  subcontract – the subcontractors' bills against the standard subcontract cost
  yield       – what is left (yield against the standard and rounding)."""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from . import services as S
from .models import (Bom, MachineReading, MaterialLine, Movement, OperationLine, ProductionOrder, ScrapReason, ScrapReport, SecretView, TimeLog,
                     VARIANCE_TYPES)

must, r2, r4, D0 = S.must, S.r2, S.r4, S.D0


# ------------------------------------------------------------------ (#248) standards at release, variances at closing
def freeze_standards(o):
    """the standard cost of one unit when released (materials, labour, overhead, subcontract) and each component's standard price"""
    if o.kind != 'standard' or o.bom_id is None:
        return
    ru = S.rollup(o.bom)
    sub = sum((Decimal(op.subcontract_cost or 0) for op in S.bom_ops(o.bom)), D0)
    o.std_material, o.std_labour, o.std_overhead, o.std_subcontract = ru['materials'], ru['labour'], ru['overhead'], r2(sub)
    o.unit_cost = r4(Decimal(ru['unit']) + sub)
    for m in o.materials.select_related('component'):
        m.std_price = S.unit_cost(m.component, o.warehouse)
        m.save(update_fields=['std_price'])
    for op in o.operations.all():
        bop = S.bom_ops(o.bom).filter(seq=op.seq, name=op.name).first()
        if bop is not None and bop.subcontractor_id:
            op.subcontractor_id, op.subcontract_cost = bop.subcontractor_id, bop.subcontract_cost
            op.save(update_fields=['subcontractor', 'subcontract_cost'])


def split_variance(o, total):
    """{type: amount} adding up to the order's variance"""
    made, scr = Decimal(o.done_qty), Decimal(o.scrap_qty)
    units = made + scr
    std_unit = Decimal(o.std_material) + Decimal(o.std_labour) + Decimal(o.std_overhead) + Decimal(o.std_subcontract)
    if not std_unit:   # an order released before 1.96.0, rework or disassembly: one variance
        return {'yield': r2(total)} if total else {}
    out = {}
    out['scrap'] = r2(scr * std_unit)
    price = mix = D0
    for m in o.materials.all():
        stdp = Decimal(m.std_price or 0)
        if not stdp:
            continue
        price += Decimal(m.value) - Decimal(m.issued) * stdp
        if m.substitute_for_id:
            mix += Decimal(m.issued) * stdp
    out['price'] = r2(price)
    out['mix'] = r2(mix)
    mat_total = Decimal(o.material_cost) - Decimal(o.std_material) * units
    out['usage'] = r2(mat_total - out['price'] - out['mix'])
    out['labour'] = r2(Decimal(o.labour_cost) - Decimal(o.std_labour) * units)
    out['overhead'] = r2(Decimal(o.overhead_cost) - Decimal(o.std_overhead) * units)
    out['subcontract'] = r2(Decimal(o.subcontract_cost) - Decimal(o.std_subcontract) * units)
    out['yield'] = r2(Decimal(total) - sum(out.values(), D0))
    return {k: v for k, v in out.items() if v}


def variance_lines(o, parts):
    """journal lines Dr / Cr each variance account against work in progress"""
    from ZeoLedger.models import GLAccount
    st = S.settings()
    base = GLAccount.objects.get(code=st.variance_account)
    accs = st.variance_accounts or {}
    lines, total = [], D0
    labels = dict(VARIANCE_TYPES)
    by_acc = {}   # the types on the same account are one line (net), named by their types
    for k, v in parts.items():
        a = GLAccount.objects.filter(code=str(accs.get(k) or '').strip()).first() if accs.get(k) else None
        a = a or base
        x = by_acc.setdefault(a.pk, {'account': a, 'amount': D0, 'types': []})
        x['amount'] += v
        x['types'].append(labels.get(k, k).lower())
        total += v
    for x in by_acc.values():
        v = x['amount']
        if v:
            lines.append({'account': x['account'], 'debit': v if v > 0 else 0, 'credit': -v if v < 0 else 0,
                          'description': f'{o.number} variance: ' + ', '.join(x['types'])[:200]})
    wipa = S._wip_account()
    lines.append({'account': wipa, 'debit': -total if total < 0 else 0, 'credit': total if total > 0 else 0, 'description': f'{o.number} work in progress'})
    return lines


def by_type_rows(d0, d1):
    """the variances of the orders closed in a period by type"""
    rows = []
    for o in ProductionOrder.objects.filter(status='closed', movements__kind='close', movements__date__gte=d0, movements__date__lte=d1).distinct():
        r = {'order': o.number, 'item': str(o.product), 'made': float(o.done_qty), 'scrapped': float(o.scrap_qty), 'total': float(o.variance)}
        for k, _ in VARIANCE_TYPES:
            r[k] = float((o.variances or {}).get(k, 0) or 0)
        rows.append(r)
    return rows


# ------------------------------------------------------------------ (#250) subcontracting
@transaction.atomic
def subcontract_po(o, user=None):
    """a purchase order (services) to each subcontractor of the order's subcontracted operations, for the quantity × the cost per unit,
    charged to work in progress; billing it adds to the order's subcontract cost"""
    from django.apps import apps
    from django.utils import timezone
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    must(S.purchase_on(), 'Switch on the Purchase app to order from subcontractors.')
    ops = list(o.operations.exclude(subcontractor=None).filter(po_number=''))
    must(ops, 'No subcontracted operation without its purchase order.')
    PO = apps.get_model('ZeoPurchase', 'Order')
    POL = apps.get_model('ZeoPurchase', 'OrderLine')
    from ZeoPurchase.app import app as papp
    from ZeoPurchase import services as PS
    wip_code = S._wip_account().code if S.ledger_on() else ''
    made = []
    for sup in {op.subcontractor_id for op in ops}:
        mine = [op for op in ops if op.subcontractor_id == sup]
        po = PO.objects.create(supplier_id=sup, date=timezone.localdate(), expected_date=o.due_date, warehouse=o.warehouse, status='draft',
                               notes=f'Subcontract work for production order {o.number} ({o.product}, {S.n(o.qty)})', created_by=user,
                               number=papp.next_number('order', 'PO'), project_id=o.project_id, department=f'Production {o.number}'[:120])
        for op in mine:
            q = Decimal(o.qty)
            POL.objects.create(order=po, description=f'{op.seq} {op.name} – {o.number}'[:255], qty=q, price=op.subcontract_cost, tax_code='SR-P',
                               net=r2(q * Decimal(op.subcontract_cost)), vat=r2(q * Decimal(op.subcontract_cost) * Decimal('0.05')), is_service=True,
                               account_code=wip_code)
            op.po_number = po.number
            op.save(update_fields=['po_number'])
        PS.totals(po)
        made.append(po)
    return made


def h_subcontract_billed(*, po_number, amount, on=None, user=None, reference=''):
    """(hook for Purchase) a subcontractor's bill on a subcontract purchase order: its net goes into the production order's cost (the bill is
    already Dr work in progress in Accounting)"""
    ops = list(OperationLine.objects.filter(po_number=po_number).select_related('order'))
    if not ops:
        return None
    o = ops[0].order
    amt = r2(Decimal(str(amount)))
    o.subcontract_cost += amt
    o.save(update_fields=['subcontract_cost'])
    Movement.objects.create(order=o, kind='subcontract', date=on or S.today(), value=amt, document=reference[:40], note=f'Subcontractor bill on {po_number}', created_by=user)
    return o.number


# ------------------------------------------------------------------ (#251) rework and disassembly
@transaction.atomic
def make_rework(product, qty, user=None, source=None, warehouse=None, bom=None, note=''):
    """a rework order: the item itself is issued, reworked (the rework bill's extra materials and operations) and comes back into stock"""
    must(Decimal(str(qty)) > 0, 'Enter the quantity to rework.', 'qty')
    o = ProductionOrder.objects.create(product=product, qty=Decimal(str(qty)), kind='rework', bom=bom, warehouse=warehouse or S.settings().default_warehouse,
                                       rework_of=source, source='rework', source_ref=getattr(source, 'number', '') or '', note=note[:2000], created_by=user)
    return o


@transaction.atomic
def make_disassembly(product, qty, user=None, warehouse=None, bom=None):
    must(Decimal(str(qty)) > 0, 'Enter the quantity to take apart.', 'qty')
    b = bom or S.default_bom(product)
    must(b is not None, f'{product} has no bill of materials to take it apart by.', 'bom')
    return ProductionOrder.objects.create(product=product, qty=Decimal(str(qty)), kind='disassembly', bom=b, warehouse=warehouse or S.settings().default_warehouse,
                                          source='disassembly', created_by=user)


def release_special(o):
    """materials and operations of a rework / disassembly order"""
    o.materials.all().delete()
    o.operations.all().delete()
    if o.kind == 'rework':
        MaterialLine.objects.create(order=o, component=o.product, planned=o.qty, note='The item to rework', std_price=S.unit_cost(o.product, o.warehouse))
        if o.bom_id:   # the rework bill: its extra materials and operations
            for comp, q, ln in S.explode_lines(o.bom, o.qty):
                if comp.pk != o.product_id:
                    MaterialLine.objects.create(order=o, component=comp, planned=q, std_price=S.unit_cost(comp, o.warehouse))
            for op, mins in S.explode(o.bom, o.qty)[1]:
                OperationLine.objects.create(order=o, seq=op.seq, name=op.name, work_centre=op.work_centre, planned_min=mins, code=op.code, machine=op.machine)
        o.unit_cost = S.unit_cost(o.product, o.warehouse)
    else:   # disassembly: the item is issued, its components come out
        if o.bom_id is None:   # v1.106.9 an order keyed on the screen without its bill crashed on Release
            o.bom = S.default_bom(o.product)
        S.must(o.bom is not None, f'{o.product} has no bill of materials to take it apart by – choose one on the order.', 'bom')
        MaterialLine.objects.create(order=o, component=o.product, planned=o.qty, note='The item taken apart', std_price=S.unit_cost(o.product, o.warehouse))
        for op, mins in S.explode(o.bom, o.qty)[1]:
            OperationLine.objects.create(order=o, seq=op.seq, name=f'Take apart – {op.name}', work_centre=op.work_centre, planned_min=r2(mins / 2), code=op.code)
        o.unit_cost = S.unit_cost(o.product, o.warehouse)


def disassembly_outputs(o, qty):
    """the components a disassembly gives back for a quantity, with the share of the cost (by their standard cost)"""
    per = Decimal(o.bom.qty) or Decimal(1)
    f = Decimal(qty) / per
    rows = []
    for ln in o.bom.lines.select_related('component'):
        q = r4(Decimal(ln.qty) * f)
        rows.append({'product': ln.component, 'qty': q, 'std': r4(q * S.unit_cost(ln.component, o.warehouse))})
    return rows


@transaction.atomic
def disassemble(o, qty, on=None, user=None):
    """report a disassembly: the item is issued (if not yet), the components come into stock sharing the cost issued for the quantity"""
    must(o.kind == 'disassembly', 'This is not a disassembly order.')
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    on = on or S.today()
    q = Decimal(str(qty or 0))
    must(q > 0, 'Enter the quantity taken apart.', 'qty')
    must(Decimal(o.done_qty) + q <= Decimal(o.qty) + Decimal('0.0001'), f'At most {S.n(Decimal(o.qty) - Decimal(o.done_qty))} more can be taken apart.', 'qty')
    m = o.materials.first()
    due = q - max(D0, Decimal(m.issued) - Decimal(o.done_qty))
    if due > 0:
        S._issue(o, [(m, due)], on, user, 'Item to take apart')
    m.refresh_from_db()
    cost = r2(Decimal(m.value) * q / Decimal(m.issued)) if m.issued else D0
    rows = disassembly_outputs(o, q)
    tot_std = sum((r['std'] for r in rows), D0) or Decimal(1)
    lines, val = [], D0
    for r in rows:
        share = r2(cost * r['std'] / tot_std)
        uc = (share / r['qty']) if r['qty'] else D0
        if r['product'].track_stock:
            lines.append({'product_id': r['product'].pk, 'qty': r['qty'], 'unit_cost': r4(uc)})
        val += share
    docno = ''
    if lines and S.inventory_on():
        res = S._inv_doc('adjustment', o, lines, on, user, 'MFG-OUTPUT')
        docno = res.get('number', '')
        val = Decimal(str(res.get('value') or val))
    o.done_qty += q
    o.output_value += val
    o.status = 'done' if Decimal(o.done_qty) >= Decimal(o.qty) else 'in_progress'
    o.save(update_fields=['done_qty', 'output_value', 'status'])
    Movement.objects.create(order=o, kind='output', date=on, qty=q, value=val, document=docno, note='Components back into stock', created_by=user)
    return rows


# ------------------------------------------------------------------ (#254) scrap with a reason and a decision
def scrap_cost(sr):
    return r2(Decimal(sr.qty) * (Decimal(sr.order.unit_cost) if sr.order_id and sr.order.unit_cost else S.unit_cost(sr.product)))


@transaction.atomic
def report_scrap(order, qty, reason, user=None, operator=None, machine=None, note='', in_stock=False, product=None, on=None):
    """scrap reported with its reason: on an order it counts as the order's scrap (its cost goes to the scrap variance); the decision follows"""
    q = Decimal(str(qty or 0))
    must(q > 0, 'Enter the quantity scrapped.', 'qty')
    must(reason is not None, 'Choose the reason.', 'reason')
    if order is not None and not in_stock:
        S.produce(order, 0, q, on, user)
    sr = ScrapReport.objects.create(order=order, product=product or order.product, qty=q, date=on or S.today(), reason=reason, operator=operator, machine=machine,
                                    in_stock=in_stock, note=note[:200], created_by=user, number=S.app().next_number('scrap', 'SCR'))
    sr.cost = scrap_cost(sr)
    sr.save(update_fields=['cost'])
    return sr


@transaction.atomic
def decide(sr, decision, user=None, target=None, value=None, supplier=None):
    """what is done with the scrap: written off, into a scrap item at its realisable value, a rework order, back to the supplier, re-graded"""
    must(sr.status == 'open', 'The decision is taken already.')
    must(decision in dict(__import__('ZeoMfg.models', fromlist=['SCRAP_DECISIONS']).SCRAP_DECISIONS), 'Choose the decision.', 'decision')
    sr.decision = decision
    on = S.today()
    wh = sr.order.warehouse_id if sr.order_id else S.settings().default_warehouse_id
    if sr.in_stock and S.inventory_on() and decision != 'rework':   # scrapped from the warehouse: out of stock first
        S.call('ZeoInventory', 'post_doc', kind='scrap', warehouse_id=wh, lines=[{'product_id': sr.product_id, 'qty': sr.qty}], date=on, reference=sr.number,
               origin_app='manufacturing', origin_ref=sr.number, user=user, reason_code='MFG-SCRAP')
    if decision in ('scrap_item', 'regrade'):
        must(target is not None, 'Choose the scrap / lower-grade item it goes into.', 'target')
        v = Decimal(str(value if value not in (None, '') else (target.sale_price or 0)))
        sr.target, sr.target_value = target, v
        sr.recovered = r2(Decimal(sr.qty) * v)
        if S.inventory_on() and target.track_stock:
            S.call('ZeoInventory', 'post_doc', kind='adjustment', warehouse_id=wh, lines=[{'product_id': target.pk, 'qty': sr.qty, 'unit_cost': v}], date=on,
                   reference=sr.number, origin_app='manufacturing', origin_ref=sr.number, user=user, reason_code='MFG-OUTPUT')
        sr.result = f'{S.n(sr.qty)} into {target} at {v:,.2f} = {sr.recovered:,.2f} recovered'
    elif decision == 'rework':
        ro = make_rework(sr.product, sr.qty, user, source=sr.order, warehouse=None)
        sr.result = f'Rework order made (draft {ro.pk})'
    elif decision == 'return':
        must(supplier is not None, 'Choose the supplier it goes back to.', 'supplier')
        sr.supplier = supplier
        sr.recovered = sr.cost
        sr.result = f'To return to {supplier} – make the return / debit note in Purchase'
    else:
        sr.result = f'Written off ({sr.cost:,.2f})'
    sr.status = 'done'
    sr.save()
    return sr


def pareto(d0, d1):
    """scrap by reason: quantity, cost of poor quality, recovered, net – biggest first with the cumulative %"""
    rows = {}
    for sr in ScrapReport.objects.filter(date__gte=d0, date__lte=d1).select_related('reason'):
        r = rows.setdefault(sr.reason_id, {'reason': str(sr.reason), 'category': sr.reason.get_category_display(), 'reports': 0, 'qty': D0, 'cost': D0, 'recovered': D0})
        r['reports'] += 1
        r['qty'] += Decimal(sr.qty)
        r['cost'] += Decimal(sr.cost)
        r['recovered'] += Decimal(sr.recovered)
    out = sorted(rows.values(), key=lambda x: -(x['cost'] - x['recovered']))
    tot = sum((x['cost'] - x['recovered'] for x in out), D0) or Decimal(1)
    cum = D0
    for x in out:
        x['net'] = x['cost'] - x['recovered']
        cum += x['net']
        x['cum_pct'] = r2(cum * 100 / tot)
    return out


# ------------------------------------------------------------------ (#258) running hours and energy
def reading_check(rd):
    prev = MachineReading.objects.filter(machine=rd.machine, date__lte=rd.date).exclude(pk=rd.pk or 0).order_by('-date', '-id').first()
    if prev is not None:
        must(Decimal(rd.hours) >= Decimal(prev.hours), f'The hours meter cannot go back (it was {prev.hours} on {prev.date:%d/%m/%Y}).', 'hours')
        must(Decimal(rd.kwh) >= Decimal(prev.kwh), f'The energy meter cannot go back (it was {prev.kwh} on {prev.date:%d/%m/%Y}).', 'kwh')


def machine_state(m):
    last = m.readings.order_by('-date', '-id').first()
    hours = Decimal(last.hours) if last else D0
    due = (Decimal(m.serviced_at_hours) + Decimal(m.service_every_hours) - hours) if m.service_every_hours else None
    return {'hours': hours, 'kwh': Decimal(last.kwh) if last else D0, 'service_in': due, 'service_due': due is not None and due <= 0}


@transaction.atomic
def energy_period(m, d0, d1, user=None):
    """the energy a machine used between two readings, its cost spread over the orders by their running minutes on it (the cost goes into
    the orders – Dr work in progress, Cr energy absorbed)"""
    st = S.settings()
    a = m.readings.filter(date__lte=d0).order_by('-date', '-id').first()
    b = m.readings.filter(date__lte=d1).order_by('-date', '-id').first()
    must(a is not None and b is not None and b.pk != a.pk, 'Two meter readings are needed (at the start and the end).')
    kwh = Decimal(b.kwh) - Decimal(a.kwh)
    cost = r2(kwh * Decimal(st.energy_rate or 0))
    must(cost > 0, 'No energy used, or no energy cost per kWh in the set-up.')
    logs = TimeLog.objects.filter(machine=m, date__gt=a.date, date__lte=b.date, order__status__in=('released', 'in_progress', 'done'))
    by = {}
    for lg in logs:
        by[lg.order_id] = by.get(lg.order_id, D0) + Decimal(lg.run_min)
    tot = sum(by.values(), D0)
    must(tot > 0, f'No order ran on {m} between the readings.')
    out = []
    for oid, mins in by.items():
        o = ProductionOrder.objects.get(pk=oid)
        part = r2(cost * mins / tot)
        o.energy_cost += part
        o.overhead_cost += part
        o.save(update_fields=['energy_cost', 'overhead_cost'])
        S._absorb(o, part, b.date, user, f'energy of {m.code}')
        Movement.objects.create(order=o, kind='energy', date=b.date, qty=mins, value=part, note=f'{m.code}: {kwh} kWh between {a.date:%d/%m} and {b.date:%d/%m}', created_by=user)
        out.append((o.number, part))
    return kwh, cost, out


# ------------------------------------------------------------------ (#259) secret formulas
def can_see(bom, user):
    """who may see a secret formula: the people named, superusers"""
    if bom is None or not bom.secret:
        return True
    if user is None:
        return False
    if getattr(user, 'is_superuser', False):
        return True
    return bom.secret_users.filter(pk=user.pk).exists()


def log_view(bom, user, what):
    if bom is not None and bom.secret and user is not None:
        SecretView.objects.create(bom=bom, user=user, what=what[:60])


def hidden_boms(user):
    """the secret formulas this user may not see"""
    ids = list(Bom.objects.filter(secret=True).values_list('pk', flat=True))
    if not ids or getattr(user, 'is_superuser', False):
        return []
    mine = set(Bom.objects.filter(pk__in=ids, secret_users=user).values_list('pk', flat=True)) if user is not None else set()
    return [i for i in ids if i not in mine]
