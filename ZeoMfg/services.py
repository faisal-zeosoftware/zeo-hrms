"""ZEO Manufacturing (v1.79.0) – cost roll-up, release, issue and backflush, operation time, output, scrap, close with the variance,
planning (make and buy), orders from Sales.

Money flow (perpetual inventory): materials out of stock to work in progress (Inventory, reason MFG-ISSUE → WIP 1450); operation time
absorbs labour, machine and overhead (Accounting: Dr WIP, Cr absorbed); output into stock at the planned cost (Inventory, reason
MFG-OUTPUT → from WIP); closing moves what is left in WIP for the order to the production variance (Accounting)."""
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from .models import Bom, MaterialLine, MfgSettings, Movement, OperationLine, Plan, ProductionOrder

log = logging.getLogger(__name__)
D0 = Decimal('0')
REASONS = (('MFG-ISSUE', 'Production – materials issued', 'consumption', 'wip'), ('MFG-OUTPUT', 'Production – output to stock', 'adjustment', 'wip'),
           ('MFG-SCRAP', 'Production – scrap', 'scrap', 'prod_scrap'))


class MfgError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(cond, message, field=None):
    if not cond:
        raise MfgError(message, field)


def r2(x):
    return Decimal(x or 0).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def r4(x):
    return Decimal(x or 0).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)


def n(x):
    return f'{Decimal(x or 0).normalize():f}'


def settings():
    return MfgSettings.get()


def app():
    from .app import app as a
    return a


def today():
    """v1.101.0 the company's / person's day (zeo.tz) – in a background job too, not the server's UTC day"""
    try:
        from zeo.tz import today as _t
        return _t()
    except Exception:   # noqa: BLE001
        return timezone.localdate()


def call(label, name, **kw):
    from zeo.appkit.engine import REGISTRY, AppError
    a = REGISTRY.get(label)
    if a is None or name not in a.hooks:
        return None
    try:
        return a.hooks[name](**kw)
    except AppError as e:
        raise MfgError(e.message, e.field)
    except Exception as e:   # noqa: BLE001 – the other app's own error on the screen
        if hasattr(e, 'message'):
            raise MfgError(e.message, getattr(e, 'field', None))
        raise


def active(key, label):
    from zeo.appkit.engine import REGISTRY
    try:
        from ZeoApps.services import is_active
        return label in REGISTRY and is_active(key)
    except Exception:   # noqa: BLE001
        return False


def inventory_on():
    return active('inventory', 'ZeoInventory')


def ledger_on():
    return active('accounting', 'ZeoLedger')


def purchase_on():
    return active('purchase', 'ZeoPurchase')


# ------------------------------------------------------------------ set-up
def ensure_setup():
    """the Inventory reasons that send production moves to work in progress; the Accounting accounts of absorption and variance"""
    if inventory_on():
        from ZeoInventory.models import Reason
        for code, name, kind, role in REASONS:
            Reason.objects.get_or_create(code=code, defaults={'name': name, 'kind': kind, 'account_role': role})
    if ledger_on():
        from ZeoLedger.models import GLAccount
        st = settings()
        for code, name in ((st.absorb_account, 'Production labour and overhead absorbed'), (st.variance_account, 'Production variances')):
            if code:
                GLAccount.objects.get_or_create(code=code, defaults={'name': name, 'group': 'cost_of_sales'})


def default_bom(product, on=None):
    """the default approved bill valid on the day (v1.83.4.1: draft versions of engineering changes and bills out of their dates are skipped)"""
    from django.db.models import Q
    on = on or today()
    return (Bom.objects.filter(product=product, is_active=True, status='approved').filter(Q(valid_from__isnull=True) | Q(valid_from__lte=on))
            .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=on)).order_by('-is_default', '-id').first())


def bom_ops(bom):
    """v1.106.5 the operations of a bill: its own, else those of its routing (shared by several bills)"""
    from .models import BomOperation
    if bom is None:
        return BomOperation.objects.none()
    own = bom.operations.all()
    if bom.routing_id and not own.exists():
        return BomOperation.objects.filter(routing_id=bom.routing_id)
    return own


def bom_yield(bom):
    """v1.83.4.1: the expected yield of a batch – the batch yield × the yield of each step (rolled throughput yield)"""
    y = Decimal(bom.yield_pct or 100) / 100
    for op in bom_ops(bom):
        y *= Decimal(op.yield_pct or 100) / 100
    return y if y > 0 else Decimal(1)


def rty(bom):
    y = Decimal(1)
    for op in bom_ops(bom):
        y *= Decimal(op.yield_pct or 100) / 100
    return y


def unit_cost(product, warehouse=None):
    """what a component costs now: Inventory's average / standard, else the item cost; a made component: its rolled-up cost"""
    if inventory_on():
        try:
            c = call('ZeoInventory', 'unit_cost', product_id=product.pk, warehouse_id=getattr(warehouse, 'pk', warehouse))
            if c:
                return Decimal(str(c))
        except MfgError:
            pass
    b = default_bom(product)
    if b is not None and b.unit_cost:
        return Decimal(b.unit_cost)
    # v1.107.4 a new item has no cost price yet, only its standard cost or the last purchase price of the item master: the bill was
    # rolled up with materials at 0.00 (crate 40 l: 3.26 instead of 14.42) and the output went into stock at that cost
    return Decimal(product.cost_price or getattr(product, 'standard_cost', None) or getattr(product, 'purchase_price', None) or 0)


def op_cost(op, minutes, machine=None):
    """labour + machine, overhead of the minutes; a machine with its own rate replaces the work centre's machine rate (v1.83.4.1)"""
    wc = op.work_centre
    eff = Decimal(wc.efficiency or 100) / 100 or Decimal(1)
    hours = Decimal(minutes) / 60 / eff
    m = machine if machine is not None else getattr(op, 'machine', None)
    mrate = Decimal(m.rate) if m is not None and m.rate else Decimal(wc.machine_rate)
    crew = Decimal(getattr(op, 'crew_size', 1) or 1)   # v1.96.0 (#252) the crew: labour × the people on the operation
    return r2(hours * (Decimal(wc.labour_rate) * crew + mrate)), r2(hours * Decimal(wc.overhead_rate))


def rollup(bom, depth=0, save=True):
    """cost of one good unit: components (with scrap; a made or phantom component rolls up its own bill first) and the operations of one
    batch, over the expected good output (batch × yield); v1.83.4.1: waste disposal adds, by-products are credited (fixed value or NRV) and
    the joint cost is split between the main product and the co-products (sales value, weight, fixed % or standard cost)"""
    must(depth < 8, 'The bill of materials refers to itself (a component is made from the item it makes).')
    per = Decimal(bom.qty) or Decimal(1)
    mat, lab, ovh = batch_cost(bom, depth)
    good = per * bom_yield(bom)
    sp = split(bom, mat + lab + ovh, good)
    share = sp['main_share']
    unit = r4(sp['main_cost'] / good)
    if save:   # v1.107.2 (QA 12/16) not from a report: the Co-products report rewrote the cost of every bill (and its outputs) when opened
        try:
            from DashboardManagement.fixed_order import active as _report_open
            save = not _report_open()
        except ImportError:
            pass
    if depth == 0 and save:
        Bom.objects.filter(pk=bom.pk).update(unit_cost=unit)
        for x in sp['rows']:
            if x.get('id'):
                from .models import BomOutput
                BomOutput.objects.filter(pk=x['id']).update(unit_cost=x['unit_cost'])
    return {'materials': r2(mat * share / good), 'labour': r2(lab * share / good), 'overhead': r2(ovh * share / good), 'unit': unit}


def batch_cost(bom, depth=0):
    """materials, labour and machine, overhead of one batch (a made or phantom component at its rolled-up cost)"""
    per = Decimal(bom.qty) or Decimal(1)
    mat = D0
    for ln in bom.lines.select_related('component'):
        sub = default_bom(ln.component)
        made = sub is not None and (sub.kind == 'phantom' or not (inventory_on() and _has_stock_cost(ln.component)))
        c = rollup(sub, depth + 1)['unit'] if made else unit_cost(ln.component)
        mat += Decimal(ln.qty) * (1 + Decimal(ln.scrap) / 100) * c
    lab = ovh = D0
    for op in bom_ops(bom).select_related('work_centre', 'machine'):
        a, b = op_cost(op, Decimal(op.setup_min) + Decimal(op.run_min) * per)
        lab += a
        ovh += b
    return mat, lab, ovh


def _price(product, given=None):
    if given is not None:
        return Decimal(given)
    for f in ('sale_price', 'sales_price', 'price', 'list_price'):
        v = getattr(product, f, None)
        if v:
            return Decimal(v)
    return D0


def split(bom, total, good=None):
    """v1.83.4.1: the batch cost after waste and by-products, split between the main product and the co-products"""
    per = Decimal(bom.qty) or Decimal(1)
    good = good if good is not None else per * bom_yield(bom)
    outs = list(bom.outputs.select_related('product'))
    waste = sum((Decimal(o.qty) * Decimal(o.value) for o in outs if o.kind == 'waste'), D0)
    rows = []
    credit = D0
    for o in outs:
        if o.kind == 'by':
            v = Decimal(o.value) if o.by_method == 'fixed' else _price(o.product, o.price) - Decimal(o.cost_to_sell)
            v = max(D0, v)
            credit += Decimal(o.qty) * v
            rows.append({'id': o.pk, 'kind': 'By-product', 'item': str(o.product or o.name), 'qty': Decimal(o.qty), 'basis': v, 'share': None,
                         'cost': r2(Decimal(o.qty) * v), 'unit_cost': r4(v)})
        elif o.kind == 'waste':
            rows.append({'id': o.pk, 'kind': 'Waste', 'item': o.name or str(o.product or ''), 'qty': Decimal(o.qty), 'basis': Decimal(o.value), 'share': None,
                         'cost': r2(Decimal(o.qty) * Decimal(o.value)), 'unit_cost': D0})
    warning = ''
    if credit > Decimal(total) + waste:   # v1.107.2 (QA 4/16) by-products worth more than the batch made the main product's cost negative
        warning = (f'The by-products ({r2(credit):,.2f}) are worth more than the batch costs ({r2(Decimal(total) + waste):,.2f}) – the credit is '
                   f'limited to the cost, the main product costs 0; check the by-product values.')
        credit = Decimal(total) + waste
    joint = Decimal(total) + waste - credit
    cos = [o for o in outs if o.kind == 'co']
    if not cos:
        return {'joint': r2(joint), 'main_share': Decimal(1) if total else Decimal(1), 'main_cost': joint, 'rows': rows, 'waste': r2(waste), 'credit': r2(credit),
                'warning': warning}
    m = bom.cost_split

    def basis(product, qty, price=None, weight=D0, share=D0):
        if m == 'value':
            return Decimal(qty) * _price(product, price)
        if m == 'weight':
            return Decimal(qty) * Decimal(weight)
        if m == 'fixed':
            return Decimal(share)
        return Decimal(qty) * Decimal(product.cost_price or 0) if product is not None else D0
    mb = basis(bom.product, good, None, bom.main_weight, bom.main_share)
    bases = [(o, basis(o.product, o.qty, o.price, o.weight, o.share)) for o in cos]
    tot = mb + sum((b for _, b in bases), D0)
    must(tot > 0, 'The co-product split has no basis – enter the sales prices, weights, shares or standard costs.')
    main_share = mb / tot
    for o, b in bases:
        c = r2(joint * b / tot)
        rows.append({'id': o.pk, 'kind': 'Co-product', 'item': str(o.product), 'qty': Decimal(o.qty), 'basis': r2(b), 'share': r2(b / tot * 100), 'cost': c,
                     'unit_cost': r4(c / Decimal(o.qty)) if o.qty else D0})
    return {'joint': r2(joint), 'main_share': main_share, 'main_cost': joint * main_share, 'main_basis': r2(mb), 'rows': rows, 'waste': r2(waste), 'credit': r2(credit),
            'warning': warning}


def _has_stock_cost(product):
    try:
        from ZeoInventory.models import StockValue
        return StockValue.objects.filter(product=product).exists()
    except Exception:   # noqa: BLE001
        return False


def explode_lines(bom, qty, depth=0, codes=None):
    """the components for a good quantity: scaled from the batch, up by scrap and the expected yield; a phantom component is replaced by its
    own components (v1.83.4.1) – [(component, quantity, bill line)]"""
    must(depth < 8, 'The bill of materials refers to itself (a component is made from the item it makes).')
    per = Decimal(bom.qty) or Decimal(1)
    f = Decimal(qty) / per / bom_yield(bom)
    out = []
    from . import gaps2 as G2
    for ln in bom.lines.select_related('component'):
        if codes is not None and not G2.line_applies(ln, codes):   # v1.96.0 (#252) a line only for some variants
            continue
        q = Decimal(ln.qty) * (1 + Decimal(ln.scrap) / 100) * f
        comp = G2.variant_like(ln.component, codes) if codes and getattr(ln, 'match_variant', False) else ln.component
        sub = default_bom(comp)
        if sub is not None and sub.kind == 'phantom':
            out += explode_lines(sub, q, depth + 1, codes)
        else:
            out.append((comp, r4(q), ln))
    return out


def explode(bom, qty):
    mats = [(c, q) for c, q, _ in explode_lines(bom, qty)]
    started = Decimal(qty) / bom_yield(bom)
    ops = [(op, r2(Decimal(op.setup_min) + Decimal(op.run_min) * started)) for op in bom_ops(bom).select_related('work_centre', 'machine', 'tool')]
    return mats, ops


# ------------------------------------------------------------------ orders
def shortages(o):
    """components not available in the warehouse for what is still to issue"""
    if not inventory_on() or not o.warehouse_id:
        return []
    from ZeoInventory import services as IS
    out = []
    for m in o.materials.select_related('component'):
        need = Decimal(m.planned) - Decimal(m.issued)
        if need <= 0 or not m.component.track_stock:
            continue
        av = Decimal(IS.available(m.component, o.warehouse))
        if av < need:
            out.append({'item': str(m.component), 'needed': float(need), 'available': float(av), 'short': float(need - av)})
    return out


@transaction.atomic
def release(o, user=None):
    must(o.status == 'draft', 'Only a draft order is released.')
    if o.kind in ('rework', 'disassembly'):   # v1.96.0 (#251)
        from . import gaps as G
        st = settings()
        o.warehouse = o.warehouse or st.default_warehouse
        ensure_setup()
        G.release_special(o)
        if not o.number:
            o.number = app().next_number('order_' + o.kind, 'RW' if o.kind == 'rework' else 'DA', on=getattr(o, 'date', None))
        o.start_date = o.start_date or today()
        o.due_date = o.due_date or o.start_date + timedelta(days=1)
        o.status = 'released'
        o.save()
        return o
    from . import gaps2 as G2
    if o.bom_id is None:
        o.bom = default_bom(o.product)
        if o.bom is None and G2.template_of(o.product) is not None:   # v1.96.0 (#252) a variant is made by the bill of its template
            o.bom = default_bom(G2.template_of(o.product))
    codes = G2.variant_codes(o.product) or None
    must(o.bom is not None, f'{o.product} has no bill of materials – add one in Manufacturing › Bills of materials.', 'bom')
    must(Decimal(o.qty) > 0, 'Enter the quantity to make.', 'qty')
    # v1.106.9 (flow test): a bill without components or operations made the product at no cost and issued nothing
    must(o.bom.lines.exists() or o.bom.operations.exists(), f'{o.bom} has no components – add them in Manufacturing › Bills of materials.', 'bom')
    st = settings()
    o.warehouse = o.warehouse or st.default_warehouse
    if not o.warehouse_id and inventory_on():   # v1.106.9 (flow test): the one warehouse of the order's branch (or of the company)
        from django.apps import apps as _apps
        _act = _apps.get_model('ZeoInventory', 'Warehouse').objects.filter(is_active=True)
        _mine = list(_act.filter(branch_id=o.branch_id).values_list('pk', flat=True)[:2]) if getattr(o, 'branch_id', None) else []
        _all = list(_act.values_list('pk', flat=True)[:2])
        o.warehouse_id = _mine[0] if len(_mine) == 1 else (_all[0] if len(_all) == 1 else None)
    must(o.warehouse_id or not inventory_on(), 'Choose the warehouse (or the default warehouse in the Manufacturing set-up).', 'warehouse')
    ensure_setup()
    o.materials.all().delete()
    o.operations.all().delete()
    must(o.bom.status == 'approved', f'{o.bom} is a draft of an engineering change – apply the change first.', 'bom')
    mats, ops = explode(o.bom, o.qty)
    for comp, q, ln in explode_lines(o.bom, o.qty, codes=codes):
        MaterialLine.objects.create(order=o, component=comp, planned=q, potency=ln.potency)
    for op, mins in ops:
        if op.tool_id:
            t = op.tool
            must(t.status == 'available', f'The tool {t} is {t.get_status_display().lower()}.')
            need = int((Decimal(o.qty) / bom_yield(o.bom) * Decimal(op.tool_cycles)).to_integral_value())
            must(not t.life_cycles or t.used_cycles + need <= t.life_cycles,
                 f'The tool {t} has {t.life_cycles - t.used_cycles} cycles of life left – the order needs {need}.')
        OperationLine.objects.create(order=o, seq=op.seq, name=op.name, work_centre=op.work_centre, planned_min=mins, code=op.code, machine=op.machine,
                                     tool=op.tool, tool_cycles=op.tool_cycles)
    G2.copy_routing(o)   # v1.96.0 (#252) queue / move times, crew, overlap, parallel steps, the alternative work centre
    from . import floor as FL   # v1.97.0 the operation minutes from the work centre's capacity for the item, clean-up
    FL.apply_capacity(o)
    substitute(o)
    o.unit_cost = rollup(o.bom)['unit']
    from . import gaps as G   # v1.96.0 (#248, #250) the standard cost by element and the subcontracted operations
    G.freeze_standards(o)
    if not o.number:
        o.number = app().next_number('order', 'MO', on=getattr(o, 'date', None))
    o.start_date = o.start_date or today()
    if not o.due_date:
        days = sum((Decimal(m) for _, m in ops), D0) / 60 / 8
        o.due_date = o.start_date + timedelta(days=int(days) + 1)
    o.status = 'released'
    o.save()
    if not _has_auto_checks(o):
        FL.on_release(o, user)   # v1.97.0 quality control points of the operations and the output
    return o


def _has_auto_checks(o):
    from .models import Inspection
    return Inspection.objects.filter(order=o, trigger__in=('operation', 'output')).exists()


def substitute(o):
    """v1.83.4.1: a component short in the warehouse is replaced by its substitutes in priority order (for the quantity short)"""
    from .models import BomSubstitute
    if not inventory_on() or not o.warehouse_id or not features_on('substitutes'):
        return []
    from ZeoInventory import services as IS
    done = []
    for m in list(o.materials.select_related('component')):
        if not m.component.track_stock:
            continue
        short = Decimal(m.planned) - Decimal(IS.available(m.component, o.warehouse))
        if short <= 0:
            continue
        subs = BomSubstitute.objects.filter(line__bom=o.bom, line__component=m.component).select_related('product')
        for sb in subs:
            if short <= 0:
                break
            av = Decimal(IS.available(sb.product, o.warehouse)) if sb.product.track_stock else short * Decimal(sb.ratio)
            take = min(short, r4(av / Decimal(sb.ratio))) if sb.ratio else D0
            if take <= 0:
                continue
            m.planned = r4(Decimal(m.planned) - take)
            m.save(update_fields=['planned'])
            MaterialLine.objects.create(order=o, component=sb.product, planned=r4(take * Decimal(sb.ratio)), substitute_for=m.component,
                                        note=f'Substitute for {n(take)} of {m.component}')
            done.append((m.component, sb.product, take))
            short -= take
    return done


def features_on(key):
    try:
        from zeo.appkit import features
        return features.on(app(), key)
    except Exception:   # noqa: BLE001
        return False


@transaction.atomic
def adjust_potency(o, material_id, actual):
    """v1.83.4.1: the lot has another potency – the quantity is scaled so the active content stays as planned (standard ÷ actual)"""
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    m = o.materials.filter(pk=material_id).first()
    must(m is not None, 'Choose the component.', 'material')
    must(Decimal(m.potency) > 0, f'{m.component} is not measured by potency in the bill.', 'material')
    a = Decimal(str(actual or 0))
    must(0 < a <= 100, 'Enter the potency of the lot (above 0, at most 100 %).', 'potency')
    base = Decimal(m.planned) * (Decimal(m.actual_potency) or Decimal(m.potency)) / Decimal(m.potency)
    m.planned = r4(base * Decimal(m.potency) / a)
    m.actual_potency = a
    m.save(update_fields=['planned', 'actual_potency'])
    return m


def _inv_doc(kind, o, lines, on, user, reason):
    return call('ZeoInventory', 'post_doc', kind=kind, warehouse_id=o.warehouse_id, lines=lines, date=on, reference=o.number,
                origin_app='manufacturing', origin_ref=o.number, user=user, reason_code=reason,
                project_id=getattr(o, 'project_id', None)) or {}   # v1.93.0 (#165) the project dimension on the journals


@transaction.atomic
def issue(o, qtys=None, on=None, user=None, note=''):
    """materials out of stock to work in progress: by line {material id: qty} or everything still to issue"""
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    on = on or today()
    picked, track = [], {}
    for m in o.materials.select_related('component'):
        left = Decimal(m.planned) - Decimal(m.issued)
        x = qtys.get(str(m.pk), 0) if qtys else left
        if isinstance(x, dict):   # v1.101.2 {qty, lot, serials} – the lot or the serial numbers issued
            track[m.pk] = {'lot': str(x.get('lot') or '').strip(), 'serials': [str(v).strip() for v in (x.get('serials') or []) if str(v).strip()]}
            x = x.get('qty') or len(track[m.pk]['serials']) or 0
        q = Decimal(str(x))
        if q <= 0:
            continue
        picked.append((m, q))
    must(picked, 'Nothing left to issue.')
    return _issue(o, picked, on, user, note or 'Issued', track)


def stock_serials(product, warehouse, n):
    """v1.101.2 the serial numbers of the item in stock in the warehouse, the oldest first (the components issued when none are named)"""
    from django.db.models import Min, Sum as _S
    from ZeoInventory.models import StockMove
    rows = StockMove.objects.filter(product=product, warehouse=warehouse).exclude(serial='').values('serial').annotate(q=_S('qty'), d=Min('date')).filter(q__gt=0).order_by('d', 'serial')
    return [r['serial'] for r in rows[:int(n)]]


def _stock_lines(o, m, q, tr):
    """the Inventory lines of one material: a serial-numbered component one line per serial number (named, or the oldest in stock)"""
    if not m.component.track_stock:
        return []
    try:
        from ZeoInventory.services import tracking_of
        kind = tracking_of(m.component)
    except Exception:   # noqa: BLE001
        kind = 'none'
    tr = tr or {}
    if kind == 'serial':
        sns = tr.get('serials') or (stock_serials(m.component, o.warehouse, q) if o.warehouse_id and q == q.to_integral_value() else [])
        must(len(sns) == q, f'{m.component}: {int(q) if q == q.to_integral_value() else q} serial number(s) to issue – '
                            + (f'{len(sns)} named.' if tr.get('serials') else f'only {len(sns)} in stock in {o.warehouse}.'), 'qtys')
        return [{'product_id': m.component_id, 'qty': Decimal(1), 'serial': sn} for sn in sns]
    return [dict({'product_id': m.component_id, 'qty': q}, **({'lot': tr['lot']} if tr.get('lot') else {}))]


def _issue(o, picked, on, user, note, track=None):
    per = [(m, q, _stock_lines(o, m, q, (track or {}).get(m.pk))) for m, q in picked]
    stock = [ln for _, _, lns in per for ln in lns]
    st_ = settings()
    if st_.pick_steps == '2' and st_.line_bin and o.picked:   # v1.96.0 (#249) used from the production line bin they were picked to
        from . import gaps2 as G2
        lb = G2._bin(o.warehouse, st_.line_bin)
        for x in stock:
            x['bin_id'] = getattr(lb, 'pk', None)
    val, docno = D0, ''
    if stock and inventory_on():
        res = _inv_doc('consumption', o, stock, on, user, 'MFG-ISSUE')
        vals = list(res.get('lines') or [])
        val, docno = Decimal(str(res.get('value') or 0)), res.get('number', '')
        i = 0
        for m, q, lns in per:   # v1.101.2 a material may have several Inventory lines (one per serial number)
            for _ in lns:
                m.value += Decimal(str(vals[i])) if i < len(vals) else D0
                i += 1
    for m, q in picked:
        if not (m.component.track_stock and inventory_on()):
            v = r2(q * unit_cost(m.component))
            m.value += v
            val += v
        m.issued += q
        m.save(update_fields=['issued', 'value'])
    o.material_cost += abs(val)
    o.status = 'in_progress'
    o.save(update_fields=['material_cost', 'status'])
    Movement.objects.create(order=o, kind='issue', date=on, qty=sum((q for _, q in picked), D0), value=abs(val), document=docno, note=note, created_by=user)
    return abs(val)


def _pdims(lines, o):
    """v1.93.0 (#165) the project dimension on journal lines of a production order made for a project"""
    if getattr(o, 'project_id', None):
        try:
            from ZeoProjects.erp_links import with_dims
            with_dims(lines, o.project_id)
        except ImportError:
            pass
    return lines


def _absorb(o, amount, on, user, note, account=''):
    """Dr work in progress, Cr labour and overhead absorbed – in Accounting (v1.83.4.1: the work centre's own account when it has one)"""
    if not amount or not ledger_on():
        return ''
    from ZeoLedger import services as LS
    from ZeoLedger.models import GLAccount, Journal
    ensure_setup()
    st = settings()
    wip = _wip_account()
    absorbed = GLAccount.objects.filter(code=account).first() if account else None
    must(not account or absorbed is not None, f'The absorption account {account} of the work centre is missing in the chart of accounts.')
    absorbed = absorbed or GLAccount.objects.get(code=st.absorb_account)
    j = Journal.objects.filter(code='GJ').first() or Journal.objects.first()
    lines = [{'account': wip, 'debit': amount if amount > 0 else 0, 'credit': -amount if amount < 0 else 0},
             {'account': absorbed, 'debit': -amount if amount < 0 else 0, 'credit': amount if amount > 0 else 0}]
    _pdims(lines[:1], o)   # v1.93.0 (#165) the WIP line carries the project
    e = LS.make_entry(j, on, lines, narration=f'{o.number} {note}'[:255], reference=o.number, source='outbox', source_ref=f'mfg:{o.number}', user=user)
    return e.number


def _inv_periodic():
    """v1.105.3 Inventory keeps periodic accounting"""
    if not inventory_on():
        return False
    try:
        from ZeoInventory import services as IS
        return IS.settings().accounting_mode == 'periodic'
    except Exception:   # noqa: BLE001
        return False


def _clear_wip_periodic(o, on, user):
    """v1.105.3 periodic inventory: what the order's journals left in work in progress → change in inventory (Dr change, Cr WIP)"""
    from django.db.models import Sum
    from ZeoLedger import services as LS
    from ZeoLedger.models import EntryLine, GLAccount, Journal
    ensure_setup()
    wip = _wip_account()
    agg = EntryLine.objects.filter(account=wip, entry__source_ref=f'mfg:{o.number}').exclude(entry__status__in=('cancelled', 'draft')).aggregate(
        d=Sum('debit'), c=Sum('credit'))
    left = r2(Decimal(agg['d'] or 0) - Decimal(agg['c'] or 0))
    if not left:
        return ''
    from ZeoInventory import services as IS
    chg = GLAccount.objects.filter(code=str(IS.account('inventory_change') or '5110')).first()
    must(chg is not None, 'The change in inventory account is missing in the chart of accounts.')
    j = Journal.objects.filter(code='GJ').first() or Journal.objects.first()
    lines = [{'account': chg, 'debit': left if left > 0 else 0, 'credit': -left if left < 0 else 0, 'description': f'{o.number} conversion cost now in stock'},
             {'account': wip, 'debit': -left if left < 0 else 0, 'credit': left if left > 0 else 0, 'description': f'{o.number} work in progress cleared'}]
    _pdims(lines[1:], o)
    return LS.make_entry(j, on, lines, narration=f'{o.number} closed (periodic inventory)', reference=o.number, source='outbox', source_ref=f'mfg:{o.number}',
                         user=user).number


def _wip_account():
    from ZeoLedger.models import GLAccount
    code = '1450'
    if inventory_on():
        try:
            from ZeoInventory import services as IS
            code = str(IS.account('wip') or '1450')
        except Exception:   # noqa: BLE001
            pass
    a = GLAccount.objects.filter(code=code).first()
    must(a is not None, f'The work in progress account {code} is missing in the chart of accounts.')
    return a


def qualified(wc, employee_id, on=None):
    from django.db.models import Q
    from .models import OperatorSkill
    on = on or today()
    return OperatorSkill.objects.filter(work_centre=wc, employee_id=employee_id).exclude(level='trainee').filter(Q(valid_until__isnull=True) | Q(valid_until__gte=on)).exists()


@transaction.atomic
def report_time(o, op_id=None, minutes=None, on=None, user=None, done=True, machine_id=None, operator_id=None, good=None, reject=None, down=None, log=None):
    """operation time: the planned minutes when none are given; labour, machine and overhead absorbed into the order;
    v1.83.4.1: on a machine by an operator (qualified at the work centre when it asks), with the stop minutes and good / rejected units (OEE)"""
    from .models import Machine, TimeLog
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    on = on or today()
    ops = o.operations.filter(pk=op_id) if op_id else o.operations.filter(done=False)
    must(ops.exists(), 'No operation left to report.')
    total = D0
    by_acc = {}
    mach = Machine.objects.filter(pk=machine_id).first() if machine_id else None
    for op in ops.select_related('work_centre', 'machine'):
        wc = op.work_centre
        if wc.require_qualified and features_on('operators'):
            must(operator_id, f'{wc} takes qualified operators only – choose the operator.', 'operator')
            must(qualified(wc, operator_id, on), f'The operator is not qualified at {wc} (or the qualification has ended).', 'operator')
        m = mach or op.machine
        must(m is None or m.work_centre_id == wc.pk, f'{m} is not a machine of {wc}.', 'machine')
        mins = Decimal(str(minutes)) if minutes not in (None, '') else Decimal(op.planned_min) - Decimal(op.actual_min)
        if mins <= 0 and not done:
            continue
        if done and not op.done:   # v1.97.0 the required steps done and the blocking checks passed
            from . import floor as FL
            FL.check_finish(op)
        lab, ovh = op_cost(op, mins, m)
        if log is not None:   # v1.93.0 (#166) clocked off: the clock-on log is the time log
            log.machine, log.run_min, log.down_min = m, mins, Decimal(str(down or 0))
            log.good_qty, log.reject_qty = Decimal(str(good or 0)), Decimal(str(reject or 0))
            log.save()
        elif m is not None or operator_id or good not in (None, '') or reject not in (None, '') or down not in (None, ''):
            log_ = TimeLog.objects.create(order=o, operation=op, machine=m, operator_id=operator_id or None, date=on, run_min=mins, down_min=Decimal(str(down or 0)),
                                          good_qty=Decimal(str(good or 0)), reject_qty=Decimal(str(reject or 0)))
            try:
                from . import labour as LB
                LB.price_log(log_)
            except Exception:   # noqa: BLE001 – HR not installed: no payroll cost
                pass
        if m is not None and op.machine_id != m.pk:
            op.machine = m
        acc = wc.absorb_account or ''
        by_acc[acc] = by_acc.get(acc, D0) + lab + ovh
        op.actual_min += mins
        op.cost += lab + ovh
        op.done = op.done or done
        op.save(update_fields=['actual_min', 'cost', 'done', 'machine'])
        o.labour_cost += lab
        o.overhead_cost += ovh
        total += lab + ovh
        Movement.objects.create(order=o, kind='time', date=on, qty=mins, value=lab + ovh, note=f'{op.seq} {op.name} – {op.work_centre.code}', created_by=user)
    docs = [_absorb(o, amt, on, user, 'labour and overhead', acc) for acc, amt in by_acc.items()]
    doc = ', '.join(x for x in docs if x)[:40]
    if doc:
        Movement.objects.filter(order=o, kind='time', document='').update(document=doc)
    o.status = 'in_progress'
    o.save(update_fields=['labour_cost', 'overhead_cost', 'status'])
    return total


@transaction.atomic
def produce(o, qty, scrap=0, on=None, user=None, weight=None, lot='', serials=None, expiry=None):
    """output into stock at the planned cost; with backflush the materials of the quantity (made and scrapped) are taken first"""
    must(o.status in ('released', 'in_progress'), 'Release the order first.')
    must(o.kind != 'disassembly', 'A disassembly reports the components taken back (Take apart).')
    on = on or today()
    q, sc = Decimal(str(qty or 0)), Decimal(str(scrap or 0))
    must(q > 0 or sc > 0, 'Enter the quantity made (or scrapped).', 'qty')
    st = settings()
    limit = Decimal(o.qty) * (1 + Decimal(st.over_production or 0) / 100) - Decimal(o.done_qty) - Decimal(o.scrap_qty)
    must(q + sc <= limit + Decimal('0.0001'), f'At most {n(limit)} more can be reported ({n(st.over_production)} % over the order).', 'qty')
    if st.backflush:   # what the reported quantity should have used so far, less what was issued already
        reached = (Decimal(o.done_qty) + Decimal(o.scrap_qty) + q + sc) / Decimal(o.qty)
        picked = []
        for m in o.materials.select_related('component'):
            due = r4(Decimal(m.planned) * reached) - Decimal(m.issued)
            if due > 0:
                picked.append((m, due))
        if picked:
            _issue(o, picked, on, user, 'Backflush')
    val = D0
    docno = ''
    if q > 0:
        val = r2(q * Decimal(o.unit_cost))
        made_lot, made_sn = '', []
        if inventory_on() and o.product.track_stock:
            from . import floor as FL   # v1.97.0 the lot / serial numbers of what is made
            rows, made_lot, made_sn = FL.output_rows(o, q, lot, serials, expiry)
            if st.output_steps == '2' and st.output_bin:   # v1.96.0 (#249) into the receiving bin, put away later
                from . import gaps2 as G2
                ob = G2._bin(o.warehouse, st.output_bin)
                for row in rows:
                    row['bin_id'] = getattr(ob, 'pk', None)
                o.to_put_away += q
            res = _inv_doc('adjustment', o, rows, on, user, 'MFG-OUTPUT')
            val, docno = Decimal(str(res.get('value') or val)), res.get('number', '')
        o.done_qty += q
        if weight not in (None, ''):   # v1.96.0 (#255) catch weight: the real weight of what was made
            o.output_weight += Decimal(str(weight))
        o.output_value += val
        Movement.objects.create(order=o, kind='output', date=on, qty=q, value=val, document=docno, created_by=user,
                                note=(f'Lot {made_lot}' if made_lot else (f'Serial {", ".join(made_sn[:6])}' + (' …' if len(made_sn) > 6 else '') if made_sn else '')))
    _tool_cycles(o, q + sc)
    if sc > 0:
        o.scrap_qty += sc
        Movement.objects.create(order=o, kind='scrap', date=on, qty=sc, note='Scrapped in production (its cost stays in the order and goes to the variance)', created_by=user)
    lost = sum((Decimal(x.qty) for x in o.losses.all()), D0)   # v1.96.0 (#255) the process losses recorded count as used up
    o.status = 'done' if Decimal(o.done_qty) + Decimal(o.scrap_qty) + lost >= Decimal(o.qty) else 'in_progress'
    o.save(update_fields=['done_qty', 'scrap_qty', 'output_value', 'status', 'to_put_away', 'output_weight'])
    if q > 0 and (made_lot or made_sn):
        from . import floor as FL
        FL.note_output(o, made_lot, made_sn)
        from .models import Inspection   # the final inspection checks the lot made
        Inspection.objects.filter(order=o, trigger='output', lot='', result='open').update(lot=made_lot or o.number)
    if o.status == 'done':
        from . import gaps2 as G2
        G2.check_yield(o)   # v1.96.0 (#255) below the tolerance → held for review
    return val


def _tool_cycles(o, units):
    """v1.83.4.1: the tools of the operations count the cycles of the units made and scrapped"""
    from .models import Tool
    for op in o.operations.exclude(tool=None):
        c = int((Decimal(units) * Decimal(op.tool_cycles)).to_integral_value())
        if c:
            Tool.objects.filter(pk=op.tool_id).update(used_cycles=models_F('used_cycles') + c)


def models_F(name):
    from django.db.models import F
    return F(name)


def tool_state(t):
    """life used %, cycles to the next maintenance, warning"""
    used = Decimal(t.used_cycles)
    pct = r2(used * 100 / t.life_cycles) if t.life_cycles else None
    nxt = (t.maintained_at + t.maintain_every - t.used_cycles) if t.maintain_every else None
    warn = []
    if pct is not None and pct >= Decimal(settings().tool_warn_pct or 90):
        warn.append(f'{pct} % of its life used')
    if nxt is not None and nxt <= 0:
        warn.append('maintenance due')
    return {'life_pct': pct, 'left': (t.life_cycles - t.used_cycles) if t.life_cycles else None, 'next_maintenance': nxt, 'warning': '; '.join(warn)}


def wip(o):
    return r2(Decimal(o.material_cost) + Decimal(o.labour_cost) + Decimal(o.overhead_cost) + Decimal(getattr(o, 'subcontract_cost', 0) or 0) - Decimal(o.output_value))


@transaction.atomic
def close(o, on=None, user=None, return_unused=False):
    """what is left in work in progress for the order goes to the production variance (Dr variance, Cr WIP – or the other way);
    v1.106.5: the unused components may come back to stock first; with the actual-cost switch the normal variance of the output still in
    stock goes into its stock value"""
    must(o.status in ('done', 'in_progress'), 'Only a done order (or one in progress) is closed.')
    must(Decimal(o.done_qty) > 0 or Decimal(o.scrap_qty) > 0, 'Report the output first (an order with nothing made is stopped instead).')
    from . import floor as FL   # v1.97.0 the final quality check stops the closing until it has passed
    bl = FL.blocking_open(o)
    must(not bl, f'The quality check {", ".join(x.number for x in bl[:3])} of the output must pass first.')
    on = on or today()
    from . import gaps3 as G3
    if return_unused and any(G3.unused(o, m, True) > 0 for m in o.materials.all()):
        G3.return_materials(o, None, on, user, finished=True, note='Unused components back to stock at closing')
        o.refresh_from_db()
    v = wip(o)
    from . import gaps as G   # v1.96.0 (#248) the variance by type, each on its own account
    parts = G.split_variance(o, v)
    to_stock, stock_doc = D0, ''
    if not _inv_periodic() and ledger_on():
        to_stock, stock_doc, parts = G3.variance_to_stock(o, v, parts, on, user)
    doc = ''
    if _inv_periodic() and ledger_on():
        # v1.105.3 periodic inventory: the materials and the output made no journals (the closing stock JV values the stock), so the
        # variance is not booked from work in progress – only what the order's own journals put there (labour, overhead, energy) leaves
        # it, to the change in inventory the closing stock JV also uses. Before: the variance was booked against WIP that held nothing
        # of the materials, and WIP kept the difference for ever.
        doc = _clear_wip_periodic(o, on, user)
    elif v - to_stock and ledger_on():
        from ZeoLedger import services as LS
        from ZeoLedger.models import Journal
        ensure_setup()
        j = Journal.objects.filter(code='GJ').first() or Journal.objects.first()
        lines = G.variance_lines(o, parts)
        _pdims(lines, o)
        doc = LS.make_entry(j, on, lines, narration=f'{o.number} production variance', reference=o.number, source='outbox', source_ref=f'mfg:{o.number}', user=user).number
    o.variance = r2(v - to_stock)   # v1.106.5 what went to the variance accounts (the rest is in the stock value)
    o.variances = {k: float(x) for k, x in parts.items()}
    o.status = 'closed'
    o.save(update_fields=['variance', 'variances', 'status'])
    from .models import VARIANCE_TYPES
    lab = dict(VARIANCE_TYPES)
    Movement.objects.create(order=o, kind='close', date=on, value=v, document=doc or stock_doc, created_by=user,
                            note=((f'Into the stock value {to_stock:,.2f} ({stock_doc}); ' if to_stock else '')
                                  + 'Production variance: ' + '; '.join(f'{lab.get(k, k).lower()} {x:,.2f}' for k, x in parts.items()))[:200])
    return v


def cost_table(o):
    planned = r2(Decimal(o.unit_cost) * (Decimal(o.done_qty) or Decimal(o.qty)))
    actual = r2(Decimal(o.material_cost) + Decimal(o.labour_cost) + Decimal(o.overhead_cost) + Decimal(getattr(o, 'subcontract_cost', 0) or 0))
    return {'materials': float(o.material_cost), 'labour': float(o.labour_cost), 'overhead': float(o.overhead_cost), 'actual': float(actual),
            'planned_for_output': float(planned), 'to_stock': float(o.output_value), 'in_wip': float(wip(o)), 'variance': float(o.variance)}


# ------------------------------------------------------------------ from Sales, planning
@transaction.atomic
def from_sales(sales_order, user=None):
    """a production order for each line of a confirmed Sales order whose item has a bill of materials (what is not in stock)"""
    made = []
    for ln in sales_order.lines.select_related('product'):
        if not ln.product_id or default_bom(ln.product) is None:
            continue
        need = Decimal(ln.qty) - Decimal(ln.delivered)
        if inventory_on() and ln.product.track_stock and sales_order.warehouse_id:
            from ZeoInventory import services as IS
            need -= max(D0, Decimal(IS.available(ln.product, sales_order.warehouse)))
        open_qty = sum((Decimal(x.qty) - Decimal(x.done_qty) for x in ProductionOrder.objects.filter(source='sales', source_ref=sales_order.number, product=ln.product)
                        .exclude(status__in=('cancelled', 'closed'))), D0)
        need -= open_qty
        if need > 0:
            o = ProductionOrder.objects.create(product=ln.product, bom=default_bom(ln.product), qty=need, warehouse=sales_order.warehouse or settings().default_warehouse,
                                               due_date=sales_order.delivery_date, branch=sales_order.branch, source='sales', source_ref=sales_order.number, created_by=user,
                                               number=app().next_number('order', 'MO'), project_id=sales_order.project_id)   # v1.93.0 (#165)
            made.append(o)
    must(made, f'Nothing to make for {sales_order.number}: no line with a bill of materials short of stock.')
    return made


def plan(user=None, horizon_days=None):
    """demand: confirmed Sales orders not delivered (made items) up to the horizon + the made items below their reorder point;
    supply: on hand + open production orders → what to make; then the components of what to make against their stock → what to buy"""
    from collections import defaultdict
    st = settings()
    hz = today() + timedelta(days=horizon_days or st.plan_days or 30)
    demand = defaultdict(lambda: D0)
    why = defaultdict(list)
    try:
        from ZeoSales.models import OrderLine
        for ln in OrderLine.items.filter(order__status__in=('confirmed', 'part_delivered')).select_related('product', 'order'):
            if ln.product_id and (ln.order.delivery_date is None or ln.order.delivery_date <= hz) and default_bom(ln.product) is not None:
                left = Decimal(ln.qty) - Decimal(ln.delivered)
                if left > 0:
                    demand[ln.product_id] += left
                    why[ln.product_id].append(ln.order.number)
    except Exception:   # noqa: BLE001 – Sales not installed
        pass
    rules = {}
    if inventory_on():
        from ZeoInventory.models import ReorderRule
        for r in ReorderRule.objects.filter(is_active=True).select_related('product'):
            if default_bom(r.product) is not None:
                rules[r.product_id] = r
    from ZeoMasters.models import Product
    rows = []
    stock = {}

    def onhand(p):
        if p.pk not in stock:
            if inventory_on() and p.track_stock:
                from ZeoInventory import services as IS
                stock[p.pk] = Decimal(IS.on_hand(p))
            else:
                stock[p.pk] = D0
        return stock[p.pk]

    comp_need = defaultdict(lambda: D0)
    comp_why = defaultdict(list)
    for pid in set(demand) | set(rules):
        p = Product.objects.get(pk=pid)
        open_mo = sum((Decimal(x.qty) - Decimal(x.done_qty) - Decimal(x.scrap_qty) for x in ProductionOrder.objects.filter(product=p, status__in=('draft', 'released', 'in_progress'))), D0)
        target = demand[pid]
        r = rules.get(pid)
        if r is not None:
            target += Decimal(r.max_qty or r.min_qty or 0) if onhand(p) + open_mo - demand[pid] <= Decimal(r.min_qty) else D0
        make = r4(target - onhand(p) - open_mo)
        if make <= 0:
            continue
        b = default_bom(p)
        rows.append({'kind': 'make', 'item_id': p.pk, 'item': str(p), 'qty': float(make), 'on_hand': float(onhand(p)), 'open_orders': float(open_mo),
                     'for': ', '.join(why[pid][:5]) or 'reorder point', 'bom_id': b.pk})
        for comp, q in explode(b, make)[0]:
            comp_need[comp.pk] += q
            comp_why[comp.pk].append(str(p))
    for cid, q in comp_need.items():
        c = Product.objects.get(pk=cid)
        if default_bom(c) is not None:
            continue   # a made component: planned on the next run (one level per run keeps it readable)
        reserved = sum((Decimal(m.planned) - Decimal(m.issued) for m in MaterialLine.objects.filter(component=c, order__status__in=('released', 'in_progress'))), D0)
        buy = r4(q + reserved - onhand(c))
        if buy > 0:
            rows.append({'kind': 'buy', 'item_id': c.pk, 'item': str(c), 'qty': float(buy), 'on_hand': float(onhand(c)), 'open_orders': float(reserved),
                         'for': ', '.join(sorted(set(comp_why[cid]))[:5])})
    p_ = Plan.objects.create(number=app().next_number('plan', 'MRP'), date=today(), horizon=hz, rows=rows, created_by=user)
    return p_


@transaction.atomic
def apply_plan(p, user=None):
    must(p.status == 'draft', 'The orders of this run are made already.')
    from ZeoMasters.models import Product
    made, req = [], None
    for x in p.rows or []:
        if x['kind'] == 'make':
            o = ProductionOrder.objects.create(product_id=x['item_id'], bom_id=x.get('bom_id'), qty=Decimal(str(x['qty'])), warehouse=settings().default_warehouse,
                                               source='planning', source_ref=p.number, created_by=user, number=app().next_number('order', 'MO'))
            made.append(o)
    buys = [x for x in p.rows or [] if x['kind'] == 'buy']
    if buys and purchase_on():
        from ZeoPurchase.models import Request
        from ZeoPurchase.app import app as pa
        req = Request.objects.create(number=pa.next_number('request', 'PR', on=today()), date=today(), requested_by=user, source='planning', status='approved',
                                     department='Production', warehouse=settings().default_warehouse,
                                     lines=[{'product': x['item_id'], 'qty': str(x['qty']), 'note': f'Planning {p.number}: {x["for"]}'} for x in buys])
    p.status = 'done'
    p.save(update_fields=['status'])
    return made, req, buys


# ------------------------------------------------------------------ v1.83.4.1 engineering changes, machines, OEE
@transaction.atomic
def _clone(obj, **over):
    """a copy of a row with every field (v1.106.5: the copies of 1.83 – 1.97 named the fields one by one and lost those added later –
    the variant rules, process losses, routing details, subcontractor, instructions and clean-up); `over` by column name (bom_id=…)"""
    data = {f.attname: getattr(obj, f.attname) for f in obj._meta.concrete_fields if not f.primary_key}
    data.update(over)
    return type(obj).objects.create(**data)


def copy_bom_parts(b, nb):
    """the components (with their substitutes), the operations (with their steps) and the outputs of one bill into another"""
    for ln in b.lines.all():
        nl = _clone(ln, bom_id=nb.pk)
        for sb in ln.substitutes.all():
            _clone(sb, line_id=nl.pk)
    for op in b.operations.all():
        no = _clone(op, bom_id=nb.pk, routing_id=None)
        for stp in op.steps.all():
            _clone(stp, operation_id=no.pk)
    for x in b.outputs.all():
        _clone(x, bom_id=nb.pk)


def eco_prepare(e, user=None):
    """a new draft version of the bill to change (copied with its components, substitutes, operations and outputs)"""
    from .models import BomLine, BomOperation, BomOutput, BomSubstitute
    must(e.status == 'draft', 'The new version is prepared on a draft change.')
    must(e.new_bom_id is None, f'The new version is {e.new_bom} already.')
    b = e.bom
    nb = Bom.objects.create(product=b.product, qty=b.qty, version=f'{e.number}', is_default=False, is_active=True, note=b.note, code=app().next_number('bom', 'BOM'),
                            kind=b.kind, status='draft', yield_pct=b.yield_pct, cost_split=b.cost_split, main_share=b.main_share, main_weight=b.main_weight,
                            routing=b.routing, yield_tolerance=b.yield_tolerance, secret=b.secret, secret_codes=b.secret_codes)
    nb.secret_users.set(b.secret_users.all())
    copy_bom_parts(b, nb)
    e.new_bom = nb
    e.save(update_fields=['new_bom'])
    return nb


def eco_compare(e):
    """what the change does: component quantities old against new, and the cost per unit"""
    if e.new_bom_id is None:
        return []
    old = {ln.component_id: (str(ln.component), Decimal(ln.qty)) for ln in e.bom.lines.select_related('component')}
    new = {ln.component_id: (str(ln.component), Decimal(ln.qty)) for ln in e.new_bom.lines.select_related('component')}
    rows = []
    for k in list(old) + [k for k in new if k not in old]:
        a = old.get(k, (None, D0))
        b = new.get(k, (None, D0))
        if a[1] != b[1]:
            rows.append({'item': a[0] or b[0], 'old': float(a[1]), 'new': float(b[1]), 'change': 'Added' if k not in old else 'Removed' if k not in new else 'Quantity'})
    return rows


@transaction.atomic
def eco_apply(e, user=None):
    """the new version becomes the approved default from the effective date; the old version ends the day before"""
    must(e.status == 'approved', 'Approve the change first.')
    must(e.new_bom_id, 'Prepare the new version first.')
    on = e.effective or today()
    nb = e.new_bom
    must(nb.lines.exists(), 'The new version has no components.')
    nb.status = 'approved'
    nb.is_default = True
    nb.valid_from = on
    nb.save(update_fields=['status', 'is_default', 'valid_from'])
    old = e.bom
    old.valid_to = on - timedelta(days=1)
    if on <= today():
        old.is_default = False
    old.save(update_fields=['valid_to', 'is_default'])
    Bom.objects.filter(product=nb.product, is_default=True).exclude(pk__in=(nb.pk, old.pk)).update(is_default=False)
    try:
        rollup(nb)
    except MfgError:
        pass
    e.status = 'applied'
    e.applied_at = timezone.now()
    e.save(update_fields=['status', 'applied_at'])
    return nb


def maintenance_blocks(machine):
    """open work orders of the machine's asset in ZEO Maintenance become planned downtime (from the work order to its fix due date)"""
    from .models import Downtime
    must(machine.maint_asset, 'Enter the maintenance asset of the machine.', 'maint_asset')
    if not active('maintenance', 'ZeoMaintenance'):
        raise MfgError('Switch on ZEO Maintenance to read its work orders.')
    from ZeoMaintenance.models import WorkOrder
    made = 0
    for w in WorkOrder.objects.filter(asset__code=machine.maint_asset).exclude(status__in=('done', 'closed', 'cancelled')):
        if Downtime.objects.filter(machine=machine, source_ref=w.number).exists():
            continue
        start = w.created_at
        end = w.resolve_due or (start + timedelta(hours=8))
        Downtime.objects.create(machine=machine, start=start, end=end, reason='maintenance' if w.source == 'preventive' else 'breakdown',
                                planned=w.source == 'preventive', source_ref=w.number, note=w.title[:200])
        made += 1
    return made


def oee(machine, d1, d2):
    """availability (run ÷ run + stopped), performance (good + rejected ÷ the ideal output of the run time), quality (good ÷ good + rejected)"""
    from .models import Downtime, TimeLog
    logs = TimeLog.objects.filter(machine=machine, date__gte=d1, date__lte=d2)
    run = sum((Decimal(x.run_min) for x in logs), D0)
    down = sum((Decimal(x.down_min) for x in logs), D0)
    for dt in Downtime.objects.filter(machine=machine, planned=False, start__date__gte=d1, start__date__lte=d2):
        down += Decimal(dt.minutes)
    good = sum((Decimal(x.good_qty) for x in logs), D0)
    rej = sum((Decimal(x.reject_qty) for x in logs), D0)
    a = run / (run + down) if run + down else None
    ideal = Decimal(machine.ideal_per_hour) * run / 60
    p = min(Decimal(1), (good + rej) / ideal) if ideal else None
    q = good / (good + rej) if good + rej else None
    o = a * p * q if None not in (a, p, q) else None
    pc = (lambda v: float(r2(v * 100)) if v is not None else None)
    return {'run': float(run), 'down': float(down), 'good': float(good), 'rejected': float(rej), 'availability': pc(a), 'performance': pc(p), 'quality': pc(q), 'oee': pc(o)}


def capacity(wc, d1, d2, memo=None):
    """hours available at a work centre between two dates: working days (days per week) × hours × shifts, less the machine stops;
    memo: see labour.capacity (v1.106.11)"""
    from .models import Downtime
    days = 0
    d = d1
    while d <= d2:
        if d.isoweekday() <= (wc.days_per_week or 5) or (wc.days_per_week or 5) >= 7:
            days += 1
        d += timedelta(days=1)
    hrs = wc.capacity_hours(days)
    people = False
    if features_on('people'):   # v1.93.0 (#166) less the qualified operators' leave, holidays and weekends (HR)
        try:
            from . import labour as LB
            rows = LB.capacity(wc, d1, d2, memo)
            if any(x['operators'] for x in rows):
                hrs = sum((x['available'] for x in rows), D0)
                people = True
        except Exception:   # noqa: BLE001
            pass
    if memo is not None:   # v1.106.16 (QA 10/16) the machine stops of the work centre read once for the report (was every week)
        dn = memo.setdefault('down', {})
        if wc.pk not in dn:
            dn[wc.pk] = [(timezone.localtime(x.start).date(), Decimal(x.minutes)) for x in Downtime.objects.filter(machine__work_centre=wc)]
        stops = sum((m for day, m in dn[wc.pk] if d1 <= day <= d2), D0) / 60
    else:
        stops = sum((Decimal(x.minutes) for x in Downtime.objects.filter(machine__work_centre=wc, start__date__gte=d1, start__date__lte=d2)), D0) / 60
    from . import floor as FL   # v1.97.0 less the time off and the public holidays
    hrs = max(D0, Decimal(hrs) - FL.off_hours(wc, d1, d2, holidays=not people, memo=memo))   # the operators' capacity has the holidays out already
    return r2(hrs), r2(stops)


def where_used(product):
    from .models import BomLine
    out = []
    for ln in BomLine.objects.filter(component=product).select_related('bom__product'):
        out.append({'bom': ln.bom.code, 'item': str(ln.bom.product), 'qty': float(ln.qty), 'per': float(ln.bom.qty), 'version': ln.bom.version,
                    'status': ln.bom.get_status_display(), 'default': 'Yes' if ln.bom.is_default else ''})
    return out


def tree(bom, qty=None, depth=0, out=None):
    """the multi-level bill: every level with the quantity for the batch (phantoms marked)"""
    out = [] if out is None else out
    must(depth < 8, 'The bill of materials refers to itself.')
    qty = Decimal(bom.qty) if qty is None else Decimal(qty)
    f = qty / (Decimal(bom.qty) or Decimal(1))
    for ln in bom.lines.select_related('component'):
        q = r4(Decimal(ln.qty) * (1 + Decimal(ln.scrap) / 100) * f)
        sub = default_bom(ln.component)
        out.append({'level': depth + 1, 'item': ('· ' * depth) + str(ln.component), 'qty': float(q), 'type': 'Phantom' if sub is not None and sub.kind == 'phantom' else
                    'Made' if sub is not None else 'Bought', 'unit_cost': float(unit_cost(ln.component)) if sub is None else float(rollup(sub, depth + 1)['unit'])})
        if sub is not None:
            tree(sub, q, depth + 1, out)
    return out


def daily():
    return {}


# ================================================================== v1.83.4.2 planning: MRP, MPS, forecasts, capacity, finite schedule, CTP
def _month(d):
    return d.replace(day=1)


def _add_months(d, k):
    y, m = d.year + (d.month - 1 + k) // 12, (d.month - 1 + k) % 12 + 1
    return d.replace(year=y, month=m, day=1)


def item_policy(product):
    """the item's planning policy (ItemPlan) or the defaults: make when it has a bill, else buy; the item's lead time"""
    from .models import ItemPlan
    ip = ItemPlan.objects.filter(product=product).first()
    b = default_bom(product)
    if ip is None:
        ip = ItemPlan(product=product, make_or_buy='make' if b is not None else 'buy', lead_days=int(getattr(product, 'lead_time_days', 0) or 0))
    if not ip.lead_days:
        if ip.make_or_buy == 'make' and b is not None:
            mins = sum((Decimal(op.setup_min) + Decimal(op.run_min) * Decimal(b.qty) for op in bom_ops(b)), D0)
            ip.lead_days = max(1, int((mins / 60 / 8).to_integral_value(rounding='ROUND_CEILING')))
        else:
            ip.lead_days = int(getattr(product, 'lead_time_days', 0) or 0)
    return ip


def lot_size(ip, net, balance, unit, later=D0):
    """the quantity of a planned order for a net requirement: lot for lot, fixed, EOQ, period order quantity, up to the maximum; then the
    minimum and the multiple"""
    import math
    q = net
    if ip.lot_rule == 'fixed' and ip.fixed_qty:
        q = Decimal(math.ceil(net / Decimal(ip.fixed_qty))) * Decimal(ip.fixed_qty)
    elif ip.lot_rule == 'eoq':
        q = max(net, eoq(ip, unit))
    elif ip.lot_rule == 'poq':
        q = net + max(D0, later)
    elif ip.lot_rule == 'min_max' and ip.max_qty:
        q = max(net, Decimal(ip.max_qty) - balance)
    if ip.min_qty and q < ip.min_qty:
        q = Decimal(ip.min_qty)
    if ip.multiple and Decimal(ip.multiple) > 0:
        q = Decimal(math.ceil(q / Decimal(ip.multiple))) * Decimal(ip.multiple)
    return r4(q)


def eoq(ip, unit):
    """√(2 × demand a year × cost of an order ÷ holding cost of a unit a year)"""
    from .models import Forecast
    d = Decimal(ip.annual_demand or 0)
    if not d:
        t = today()
        d = sum((Decimal(f.qty) for f in Forecast.objects.filter(product=ip.product, month__gte=_month(t), month__lt=_add_months(t, 12))), D0)
    h = Decimal(unit or 0) * Decimal(ip.holding_pct or 0) / 100
    if d <= 0 or h <= 0 or not ip.order_cost or Decimal(ip.order_cost) <= 0:   # v1.106.9 a negative forecast or cost: no EOQ (the screen crashed)
        return D0
    return r4((2 * d * Decimal(ip.order_cost) / h).sqrt())


def low_level_codes(items):
    """the deepest level each item is used at (0 = end item); components of a phantom count at the phantom's level"""
    lv = {p: 0 for p in items}
    boms = {}
    for _ in range(10):
        changed = False
        for p in list(lv):
            if p not in boms:
                from ZeoMasters.models import Product
                b = default_bom(Product.objects.get(pk=p))
                boms[p] = [c.pk for c, _q, _l in explode_lines(b, b.qty)] if b is not None and b.kind != 'phantom' else []
            for c in boms[p]:
                if lv.get(c, -1) < lv[p] + 1:
                    lv[c] = lv[p] + 1
                    changed = True
        if not changed:
            break
    return lv


def _sales_lines(hz):
    try:
        from ZeoSales.models import OrderLine
    except Exception:   # noqa: BLE001
        return []
    qs = OrderLine.objects.filter(order__status__in=('confirmed', 'part_delivered')).exclude(product=None).select_related('order', 'product')
    out = []
    for ln in qs:
        if getattr(ln, 'optional', False) or getattr(ln.order, 'kind', '') == 'blanket':
            continue
        left = Decimal(ln.qty) - Decimal(ln.delivered)
        d = ln.order.delivery_date or ln.order.date
        if left > 0 and d <= hz:
            out.append((ln.product_id, max(d, today()), left, ln.order.number, d))
    return out


def _consume(forecasts, sales, mode, days):
    """forecast by (item, month) less the sales orders that consume it"""
    left = {k: Decimal(v) for k, v in forecasts.items()}
    if mode == 'none':
        return left
    for pid, _d, q, _ref, d0 in sales:
        months = [_month(d0)]
        if mode in ('backward', 'both'):
            months.append(_month(d0 - timedelta(days=days)))
        if mode == 'both':
            months.append(_month(d0 + timedelta(days=days)))
        for m in dict.fromkeys(months):
            k = (pid, m)
            if k in left and q > 0:
                take = min(left[k], q)
                left[k] -= take
                q -= take
    return left


@transaction.atomic
def mrp(user=None, mode='regen', horizon_days=None):
    """material requirements planning: for each item, by its low-level code – gross requirements (sales orders, forecasts consumed by the
    orders outside the demand fence, the components of the orders and of the planned orders of the levels above, the safety stock) against
    the stock and the scheduled receipts (production orders, the master schedule, purchase orders and requests, firm planned orders) – planned
    orders by the lot size with what they are for, and the messages: expedite, reduce or cancel, start date passed, inside the fence"""
    from collections import defaultdict
    from ZeoMasters.models import Product
    from .models import Forecast, ItemPlan, MpsEntry, MrpMessage, MrpRun, Proposal
    st = settings()
    t = today()
    hz = t + timedelta(days=horizon_days or st.mrp_horizon or 90)
    last = MrpRun.objects.filter(status='done').order_by('-id').first()
    run_ = MrpRun.objects.create(number=app().next_number('mrp', 'MRP'), date=t, horizon=hz, mode=mode, created_by=user)
    demand = defaultdict(list)     # item → [(date, qty, ref)]
    receipts = defaultdict(list)   # item → [(date, qty, ref)]
    sales = _sales_lines(hz)
    for pid, d, q, ref, _d0 in sales:
        demand[pid].append((d, q, ref))
    mps_items = set(MpsEntry.objects.filter(date__gte=t, date__lte=hz).values_list('product_id', flat=True))
    fc = {(f.product_id, f.month): f.qty for f in Forecast.objects.filter(month__gte=_month(t), month__lte=hz)}
    for (pid, m), q in _consume(fc, sales, st.consumption, st.consumption_days).items():
        if q <= 0 or pid in mps_items:
            continue
        ip = ItemPlan.objects.filter(product_id=pid).first()
        d = max(m, t)
        if ip is not None and ip.demand_fence and d < t + timedelta(days=ip.demand_fence):
            continue   # inside the demand fence only the orders count
        demand[pid].append((d, Decimal(q), f'Forecast {m:%m/%Y}'))
    # supply and the components of the orders already made
    for o in ProductionOrder.objects.filter(status__in=('draft', 'released', 'in_progress')).select_related('product', 'bom'):
        left = Decimal(o.qty) - Decimal(o.done_qty) - Decimal(o.scrap_qty)
        if left > 0:
            receipts[o.product_id].append((o.due_date or t, left, o.number or 'draft order'))
        if o.status == 'draft':
            b = o.bom or default_bom(o.product)
            if b is not None:
                for c, q in explode(b, o.qty)[0]:
                    demand[c.pk].append((max(o.start_date or t, t), q, o.number or 'draft order'))
        else:
            for m in o.materials.all():
                q = Decimal(m.planned) - Decimal(m.issued)
                if q > 0:
                    demand[m.component_id].append((max(o.start_date or t, t), q, o.number))
    for e in MpsEntry.objects.filter(date__gte=t, date__lte=hz).select_related('product'):
        receipts[e.product_id].append((e.date, Decimal(e.qty), f'Master schedule {e.date:%d/%m/%Y}'))
        b = default_bom(e.product)
        if b is not None:
            ip = item_policy(e.product)
            for c, q in explode(b, e.qty)[0]:
                demand[c.pk].append((max(e.date - timedelta(days=ip.lead_days), t), q, f'Master schedule {e.product.number} {e.date:%d/%m/%Y}'))
    try:
        from ZeoPurchase.models import OrderLine as POL, Request
        for pl in POL.objects.filter(order__status__in=('approved', 'sent', 'part_received')).exclude(product=None).select_related('order'):
            q = Decimal(pl.qty) - Decimal(pl.received)
            if q > 0:
                receipts[pl.product_id].append((pl.order.expected_date or pl.order.date, q, pl.order.number))
        for rq in Request.objects.filter(status__in=('submitted', 'approved')):
            for x in rq.lines or []:
                try:
                    pid, q = int(x.get('product')), Decimal(str(x.get('qty') or 0))
                except (TypeError, ValueError):
                    continue
                if q > 0:
                    ip = item_policy(Product.objects.get(pk=pid))
                    receipts[pid].append((rq.date + timedelta(days=ip.lead_days), q, rq.number))
    except Exception:   # noqa: BLE001 – Purchase not installed
        pass
    # firm planned orders of the last run are kept (the planner's decisions)
    if last is not None:
        for p in last.proposals.filter(status='firm'):
            Proposal.objects.create(run=run_, product=p.product, kind=p.kind, qty=p.qty, need=p.need, start=p.start, due=p.due, level=p.level, pegging=p.pegging,
                                    inside_fence=p.inside_fence, status='firm')
            receipts[p.product_id].append((p.due, Decimal(p.qty), f'Firm planned order {p.product.number}'))
            if p.kind == 'make':
                b = default_bom(p.product)
                if b is not None:
                    for c, q in explode(b, p.qty)[0]:
                        demand[c.pk].append((max(p.start, t), q, f'Firm planned order {p.product.number}'))
    items = set(demand) | set(receipts) | set(ItemPlan.objects.values_list('product_id', flat=True))
    items |= set(Bom.objects.filter(is_active=True, status='approved').values_list('product_id', flat=True))
    lv = low_level_codes(items)
    items = set(lv)
    keep = None
    if mode == 'net' and last is not None:
        keep = _unchanged(last, items, lv)
        for p in last.proposals.filter(status='proposed', product_id__in=keep):
            Proposal.objects.create(run=run_, product=p.product, kind=p.kind, qty=p.qty, need=p.need, start=p.start, due=p.due, level=p.level, pegging=p.pegging,
                                    inside_fence=p.inside_fence)
    planned = 0
    for pid in sorted(items, key=lambda x: (lv[x], x)):
        p = Product.objects.get(pk=pid)
        if keep is not None and pid in keep:
            for x in run_.proposals.filter(product_id=pid, kind='make', status='proposed'):
                b = default_bom(p)
                if b is not None:
                    for c, q in explode(b, x.qty)[0]:
                        demand[c.pk].append((max(x.start, t), q, f'Planned order {p.number}'))
            continue
        b = default_bom(p)
        if b is not None and b.kind == 'phantom':
            continue
        planned += 1
        ip = item_policy(p)
        if p.pk not in demand and p.pk not in receipts and not ip.safety_stock:
            continue
        for x in _net(run_, p, ip, lv[pid], demand[pid], receipts[pid], t, hz):
            if x.kind == 'make':
                if b is None:
                    MrpMessage.objects.create(run=run_, product=p, kind='no_bom', text=f'{p} is planned to be made but has no bill of materials.', date=x.due)
                    continue
                for c, q in explode(b, x.qty)[0]:
                    demand[c.pk].append((max(x.start, t), q, f'Planned order {p.number} × {n(x.qty)}'))
    run_.items = planned
    run_.save(update_fields=['items'])
    _capacity_messages(run_)
    if last is not None:
        MrpRun.objects.filter(pk=last.pk).update(status='superseded')
    return run_


def _unchanged(last, items, lv):
    """net change: the items whose demand or supply did not change since the last run (and none of the items above them changed)"""
    from django.db.models import Q
    from .models import Forecast, ItemPlan, MpsEntry
    since = last.created_at
    ch = set(ItemPlan.objects.filter(updated_at__gt=since).values_list('product_id', flat=True))
    ch |= set(Forecast.objects.filter(updated_at__gt=since).values_list('product_id', flat=True))
    ch |= set(MpsEntry.objects.filter(updated_at__gt=since).values_list('product_id', flat=True))
    ch |= set(ProductionOrder.objects.filter(created_at__gt=since).values_list('product_id', flat=True))
    try:
        from ZeoSales.models import OrderLine
        ch |= set(OrderLine.objects.filter(Q(order__created_at__gt=since)).values_list('product_id', flat=True))
    except Exception:   # noqa: BLE001
        pass
    try:
        from ZeoPurchase.models import OrderLine as POL
        ch |= set(POL.objects.filter(order__created_at__gt=since).values_list('product_id', flat=True))
    except Exception:   # noqa: BLE001
        pass
    try:
        from ZeoInventory.models import StockMove
        ch |= set(StockMove.objects.filter(created_at__gt=since).values_list('product_id', flat=True))
    except Exception:   # noqa: BLE001
        pass
    # an item changes its components
    from ZeoMasters.models import Product
    todo = [x for x in ch if x in items]
    while todo:
        x = todo.pop()
        b = default_bom(Product.objects.get(pk=x))
        if b is None:
            continue
        for c, _q, _l in explode_lines(b, b.qty):
            if c.pk not in ch:
                ch.add(c.pk)
                todo.append(c.pk)
    return set(items) - ch


def _net(run_, p, ip, level, dem, rec, t, hz):
    """the time-phased netting of one item → its planned orders (and messages)"""
    from .models import MrpMessage, Proposal
    on_hand = D0
    if inventory_on() and p.track_stock:
        from ZeoInventory import services as IS
        on_hand = Decimal(IS.on_hand(p))
    ss = Decimal(ip.safety_stock or 0)
    unit = unit_cost(p)
    days = sorted({d for d, _q, _r in dem} | {t})
    rec = sorted(rec, key=lambda x: x[0])
    fut = list(rec)
    bal = on_hand
    out = []
    open_refs = []
    fence = t + timedelta(days=ip.planning_fence or 0)
    if ss and on_hand < ss:
        MrpMessage.objects.create(run=run_, product=p, kind='safety', date=t, text=f'{p.number} is below its safety stock of {n(ss)} ({n(on_hand)} on hand).')
    for d in days:
        while fut and fut[0][0] <= d:
            bal += fut.pop(0)[1]
        today_dem = [(q, r) for dd, q, r in dem if dd == d]
        for q, r in today_dem:
            bal -= q
            open_refs.append({'ref': r, 'qty': float(q), 'date': d.isoformat()})
        if bal >= ss:
            open_refs = []
            continue
        while bal < ss and fut:   # a later receipt pulled in
            rd, rq, rr = fut.pop(0)
            MrpMessage.objects.create(run=run_, product=p, kind='expedite', ref=rr, date=d,
                                      text=f'Expedite {rr} ({n(rq)} {p.number}) from {rd:%d/%m/%Y} to {d:%d/%m/%Y}.')
            bal += rq
        if bal >= ss:
            open_refs = []
            continue
        net = r4(ss - bal)
        later = D0
        if ip.lot_rule == 'poq':
            end = d + timedelta(days=ip.period_days or 7)
            later = sum((q for dd, q, _r in dem if d < dd < end), D0) - sum((q for dd, q, _r in fut if d < dd < end), D0)
        qty = lot_size(ip, net, bal, unit, later)
        start = d - timedelta(days=ip.lead_days or 0)
        if start < t:
            MrpMessage.objects.create(run=run_, product=p, kind='late', date=d,
                                      text=f'{p.number}: needed on {d:%d/%m/%Y} – it should have started on {start:%d/%m/%Y} ({ip.lead_days} days).')
            start = t
        inside = d < fence
        if inside:
            MrpMessage.objects.create(run=run_, product=p, kind='fence', date=d,
                                      text=f'{p.number}: {n(qty)} needed on {d:%d/%m/%Y} inside the planning fence – firm it or change the plan.')
        x = Proposal.objects.create(run=run_, product=p, kind=ip.make_or_buy, qty=qty, need=net, start=start, due=d, level=level, pegging=open_refs,
                                    inside_fence=inside)
        out.append(x)
        bal += qty
        open_refs = []
    # receipts not needed in the horizon
    for rd, rq, rr in fut:
        bal += rq
    excess = bal - ss
    for rd, rq, rr in reversed([x for x in rec if x in fut]):
        if excess <= 0:
            break
        if rr.startswith('Firm planned') or rr.startswith('Master schedule'):
            continue
        if excess >= rq:
            MrpMessage.objects.create(run=run_, product=p, kind='cancel', ref=rr, date=rd, text=f'Cancel {rr}: {n(rq)} {p.number} not needed up to {hz:%d/%m/%Y}.')
            excess -= rq
        else:
            MrpMessage.objects.create(run=run_, product=p, kind='cancel', ref=rr, date=rd,
                                      text=f'Reduce {rr} by {n(excess)} {p.number} (not needed up to {hz:%d/%m/%Y}).')
            excess = D0
    return out


def _week(d):
    return d - timedelta(days=d.weekday())


def load_by_week(run_=None):
    """work centre → week → hours: the open operations of the orders (at their scheduled or start week) and the planned orders to make"""
    from collections import defaultdict
    out = defaultdict(lambda: defaultdict(lambda: D0))
    for op in OperationLine.objects.filter(order__status__in=('released', 'in_progress'), done=False).select_related('order', 'work_centre'):
        d = op.sched_start.date() if op.sched_start else max(op.order.start_date or today(), today())
        out[op.work_centre][_week(d)] += max(D0, Decimal(op.planned_min) - Decimal(op.actual_min)) / 60
    for o in ProductionOrder.objects.filter(status='draft').select_related('product', 'bom'):
        b = o.bom or default_bom(o.product)
        if b is not None:
            for op, mins in explode(b, o.qty)[1]:
                out[op.work_centre][_week(max(o.start_date or today(), today()))] += Decimal(mins) / 60
    if run_ is not None:
        for x in run_.proposals.filter(kind='make', status__in=('proposed', 'firm')).select_related('product'):
            b = default_bom(x.product)
            if b is not None:
                for op, mins in explode(b, x.qty)[1]:
                    out[op.work_centre][_week(x.start)] += Decimal(mins) / 60
    return out


def _capacity_messages(run_):
    from .models import MrpMessage
    for wc, weeks in load_by_week(run_).items():
        for wk, hrs in sorted(weeks.items()):
            cap, stops = capacity(wc, wk, wk + timedelta(days=6))
            free = cap - stops
            if hrs > free:
                MrpMessage.objects.create(run=run_, kind='capacity', date=wk, ref=wc.code,
                                          text=f'{wc}: {r2(hrs)} h of work in the week of {wk:%d/%m/%Y} – {r2(free)} h available.')


@transaction.atomic
def convert(proposals, user=None):
    """planned orders into orders: make → draft production orders; buy → one purchase request"""
    from ZeoMasters.models import Product
    made, buys = [], []
    for x in proposals:
        must(x.status in ('proposed', 'firm'), f'{x} is {x.get_status_display().lower()} already.')
        if x.kind == 'make':
            o = ProductionOrder.objects.create(product=x.product, bom=default_bom(x.product), qty=x.qty, warehouse=settings().default_warehouse, start_date=x.start,
                                               due_date=x.due, source='planning', source_ref=x.run.number, created_by=user, number=app().next_number('order', 'MO'))
            x.status, x.order_ref = 'done', o.number
            x.save(update_fields=['status', 'order_ref'])
            made.append(o)
        else:
            buys.append(x)
    req = None
    if buys:
        must(purchase_on(), 'Switch on Purchase to turn the items to buy into a purchase request.')
        from ZeoPurchase.models import Request
        from ZeoPurchase.app import app as pa
        req = Request.objects.create(number=pa.next_number('request', 'PR', on=today()), date=today(), requested_by=user, source='planning', status='approved',
                                     department='Production', warehouse=settings().default_warehouse,
                                     lines=[{'product': x.product_id, 'qty': str(x.qty), 'note': f'{x.run.number}: needed on {x.due:%d/%m/%Y}'} for x in buys])
        for x in buys:
            x.status, x.order_ref = 'done', req.number
            x.save(update_fields=['status', 'order_ref'])
    return made, req


# ------------------------------------------------------------------ finite schedule
class WindowCache:
    """v1.106.11 the settings, the time off and the public holidays read once for a stretch of days: finite scheduling looked at each
    day of each operation (up to 400) and read all three again every day – "Schedule with materials" took 10–22 s an order.
    The same windows as _work_window without it (the same trimming, floor._cut)."""
    SPAN = 90

    def __init__(self):
        self.st = settings()
        self._offs = {}

    def offs(self, wc, d):
        from datetime import datetime as DT, time as TM
        from . import floor as FL
        ent = self._offs.get(wc.pk)
        if ent is None or not (ent[0] < d <= ent[1]):
            lo, hi = d - timedelta(days=1), d + timedelta(days=self.SPAN)
            a = timezone.make_aware(DT.combine(lo, TM.min))
            b = timezone.make_aware(DT.combine(hi + timedelta(days=2), TM.min))
            lst = [(x.start, x.end) for x in FL.WorkCentreTimeOff.objects.filter(work_centre=wc, start__lt=b, end__gt=a)]
            if wc.use_holidays:
                for h in FL._holidays(lo, hi + timedelta(days=1)):
                    s0 = timezone.make_aware(DT.combine(h, TM.min))
                    lst.append((s0, s0 + timedelta(days=1)))
            ent = (lo, hi, sorted(lst))
            self._offs[wc.pk] = ent
        return ent[2]

    def window(self, wc, d):
        from . import floor as FL
        w = _work_window_raw(wc, d, self.st)
        return None if w is None else FL._cut(w, self.offs(wc, d))


def _work_window(wc, d, cache=None):
    """v1.97.0 the working window less the work centre's time off and the public holidays (None: closed that day);
    cache: a WindowCache when the caller looks at many days (v1.106.11)"""
    if cache is not None:
        return cache.window(wc, d)
    from . import floor as FL
    return FL.trim_window(wc, _work_window_raw(wc, d))


def _work_window_raw(wc, d, st=None):
    """the working hours of a day at a work centre: from the day start for hours × shifts (none on days off); st: the settings when
    the caller has them (v1.106.9 – read once for a period, not once a day)"""
    from datetime import datetime as DT, time as TM
    if d.isoweekday() > (wc.days_per_week or 5) and (wc.days_per_week or 5) < 7:
        return None
    st = st or settings()
    a = timezone.make_aware(DT.combine(d, TM(hour=min(23, st.day_start or 8))))
    return a, a + timedelta(hours=float(wc.capacity_hours(1)))


def _place(wc, start, minutes, cache=None):
    """put the minutes of work in the working windows from a moment → (start, end)"""
    cache = cache or WindowCache()
    left = Decimal(minutes)
    d = timezone.localtime(start).date()
    real = None
    end = start
    for _ in range(400):
        w = _work_window(wc, d, cache)
        if w is not None:
            a = max(w[0], start)
            if a < w[1]:
                avail = Decimal((w[1] - a).total_seconds()) / 60
                if real is None:
                    real = a
                take = min(avail, left)
                end = a + timedelta(minutes=float(take))
                left -= take
                if left <= 0:
                    return real, end
        d += timedelta(days=1)
    return real or start, end


@transaction.atomic
def schedule(user=None, start=None):
    """finite forward scheduling: the released orders by due date, each operation after the one before it and when its work centre is free,
    in the working hours of the work centre (hours × shifts, working days) → the start and end of each operation, the late orders"""
    from datetime import datetime as DT, time as TM
    st = settings()
    t0 = start or timezone.make_aware(DT.combine(today(), TM(hour=min(23, st.day_start or 8))))
    free = {}
    late = []
    k = 0
    cache = WindowCache()
    for o in ProductionOrder.objects.filter(status__in=('released', 'in_progress')).order_by('due_date', 'number'):
        t = max(t0, timezone.make_aware(DT.combine(o.start_date, TM(hour=min(23, st.day_start or 8))))) if o.start_date else t0
        for op in o.operations.filter(done=False).select_related('work_centre').order_by('seq', 'id'):
            mins = max(D0, Decimal(op.planned_min) - Decimal(op.actual_min))
            a = max(t, free.get(op.work_centre_id, t0))
            s, e = _place(op.work_centre, a, mins, cache) if mins > 0 else (a, a)
            op.sched_start, op.sched_end = s, e
            op.save(update_fields=['sched_start', 'sched_end'])
            free[op.work_centre_id] = e
            t = e
            k += 1
        if o.due_date and t.date() > o.due_date:
            late.append((o, t))
    return k, late


# ------------------------------------------------------------------ capable to promise (for Sales)
def ctp(product, qty, on=None):
    """when a made item can be delivered: an open production order that covers it, else when its components are there (stock, else their
    lead time) and its work centres have the hours free → {date, why} (None for an item without a bill)"""
    import math
    on = on or today()
    b = default_bom(product)
    if b is None:
        return None
    qty = Decimal(str(qty))
    for o in ProductionOrder.objects.filter(product=product, status__in=('draft', 'released', 'in_progress'), source__in=('', 'planning')).order_by('due_date'):
        left = Decimal(o.qty) - Decimal(o.done_qty) - Decimal(o.scrap_qty)
        if left >= qty:
            d = max(o.due_date or on, on)
            return {'date': d, 'why': f'Production order {o.number} due {d:%d/%m/%Y}'}
    ready = on
    short = []
    mats, ops = explode(b, qty)
    for c, q in mats:
        av = q
        if inventory_on() and c.track_stock:
            from ZeoInventory import services as IS
            wh = settings().default_warehouse
            av = Decimal(IS.available(c, wh)) if wh is not None else Decimal(IS.on_hand(c))
        if av < q:
            ip = item_policy(c)
            ready = max(ready, on + timedelta(days=ip.lead_days or 0))
            short.append(f'{c.number} in {ip.lead_days} days')
    need = {}
    for op, mins in ops:
        need[op.work_centre] = need.get(op.work_centre, D0) + Decimal(mins) / 60
    done = ready
    cache = WindowCache()
    for wc, hrs in need.items():
        backlog = sum((max(D0, Decimal(x.planned_min) - Decimal(x.actual_min)) for x in OperationLine.objects.filter(work_centre=wc, done=False,
                                                                                                                  order__status__in=('released', 'in_progress'))), D0) / 60
        per_day = wc.capacity_hours(1) or Decimal(8)
        days = int(math.ceil((backlog + hrs) / per_day))
        d = ready
        k = 0
        while k < days:
            if _work_window(wc, d, cache) is not None:
                k += 1
            if k < days:
                d += timedelta(days=1)
        done = max(done, d)
    why = 'Capable to promise: ' + (f'components {", ".join(short)}; ' if short else 'components in stock; ') + \
        ', '.join(f'{wc.code} {r2(h)} h' for wc, h in need.items()) + f' – made by {done:%d/%m/%Y}'
    return {'date': done, 'why': why}
