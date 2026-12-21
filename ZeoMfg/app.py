"""ZEO Manufacturing on the app kit (v1.79.0): bills of materials and operations on work centres, production orders (also from Sales
orders and from planning), issue and backflush through Inventory, operation time with labour and overhead absorbed, output into stock,
scrap, closing with the production variance in Accounting, planning of what to make and what to buy, cost roll-up."""
import re
from decimal import Decimal

from zeo.appkit.engine import Act, App, AppError, Reg, d, in_branches, today
from zeo.appkit.engine import ids_link   # v1.106.16 (QA 12) cards open exactly what they count

from . import services as S
from .models import (ROLES, Routing, Bom, BomLine, BomOperation, BomOutput, BomSubstitute, Downtime, EngineeringChange, Forecast, ItemPlan, Machine, MaterialLine, MfgEvent,
                     MfgFile, MfgSequence, MfgSettings, Movement, MpsEntry, MrpMessage, MrpRun, OperationLine, OperatorSkill, PieceRun, Plan, ProductionOrder, Proposal, TimeLog,
                     Tool, WorkCentre)
from .packs import PACKS

PAGE = '/main-sidebar/zeo-manufacturing/'

app = App(
    label='ZeoMfg', slug='zeo-manufacturing', title='Manufacturing', settings_model=MfgSettings, sequence_model=MfgSequence, event_model=MfgEvent,
    file_model=MfgFile, roles=ROLES, role_prefix='mfg_', manager_role='mfg_manager', packs=PACKS,
    pack_labels={k: v['label'] for k, v in PACKS.items()}, pack_descriptions={k: v['description'] for k, v in PACKS.items()},
    industry_from_company={'MFG': 'assembly', 'FNB': 'process'}, pack_models={'workcentre': (WorkCentre, 'code')},
    links=(('ZeoInventory', 'Inventory', 'Materials issued and the output move the stock through work in progress (production account sets).'),
           ('ZeoLedger', 'Accounting', 'Labour and overhead absorbed and the production variance are booked in the general ledger.'),
           ('ZeoSales', 'Sales', 'A confirmed Sales order becomes production orders for what is not in stock; planning reads the open orders.'),
           ('ZeoPurchase', 'Purchase', 'Planning turns the components to buy into a purchase request.')),
    page=PAGE,
)
app.settings_fields = ('default_warehouse', 'backflush', 'over_production', 'absorb_account', 'variance_account', 'plan_days', 'tool_warn_pct', 'consumption',
                      'consumption_days', 'mrp_horizon', 'day_start', 'piece_component')   # v1.93.0 (#166)

MGR = ('mfg_manager',)
PLAN = ('mfg_manager', 'mfg_planner')
FLOOR = ('mfg_manager', 'mfg_planner', 'mfg_operator')
VIEW = ('mfg_planner', 'mfg_operator', 'mfg_viewer')
ALL = ('mfg_manager', 'mfg_planner', 'mfg_operator', 'mfg_viewer')
OPEN = ('released', 'in_progress')


def run(fn):
    try:
        return fn()
    except S.MfgError as e:
        raise AppError(e.message, e.field)


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols], 'rows': rows}


def money(x):
    return float(x or 0)


try:
    from ZeoInventory.models import Warehouse as _Wh
    app.option('warehouses', lambda: _Wh.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), _Wh)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoMasters.models import UOM as _UOM   # v1.106.5 the unit of a component line
    app.option('units', lambda: _UOM.objects.filter(is_active=True), lambda x: f'{x.code} – {x.name}', ('code', 'name'), _UOM)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoMasters.models import Product as _Product
    app.option('items', lambda: _Product.objects.filter(is_active=True), lambda x: f'{x.number} {x.name}' + (f' · {x.code}' if x.code and x.code != x.number else ''), ('number', 'name', 'code', 'barcode'), _Product)   # v1.107.2 (G14)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoSales.models import Order as _SO
    app.option('sales-orders', lambda: _SO.objects.filter(status__in=('confirmed', 'part_delivered')), lambda x: f'{x.number} {x.partner}', ('number', 'partner__name'), _SO)
except Exception:   # noqa: BLE001
    pass
try:
    from EmpManagement.models import emp_master as _E
    app.option('employees', lambda: _E.objects.filter(is_active=True), lambda x: f'{x.emp_code} {x.emp_first_name} {x.emp_last_name or ""}'.strip(),
               ('emp_code', 'emp_first_name', 'emp_last_name'), _E)
except Exception:   # noqa: BLE001
    pass
try:   # v1.93.0 (#165) the project of an order / document
    from ProjectManagement.models import Project as _Pj
    app.option('projects', lambda: _Pj.objects.filter(is_active=True).exclude(status__in=('completed', 'cancelled', 'closed')), lambda x: x.title, ('title',), _Pj)
except Exception:   # noqa: BLE001
    pass
app.option('machines', lambda: Machine.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Machine)
app.option('tools', lambda: Tool.objects.exclude(status='retired'), lambda x: str(x), ('code', 'name'), Tool)
app.option('bom-lines', lambda: BomLine.objects.select_related('bom', 'component'), lambda x: f'{x.bom.code} – {x.component}', ('bom__code', 'component__name'), BomLine)
app.option('work-centres', lambda: WorkCentre.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), WorkCentre)
app.option('routings', lambda: Routing.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Routing)   # v1.106.5
app.option('boms', lambda: Bom.objects.filter(is_active=True).select_related('product'), lambda x: str(x), ('code', 'product__name'), Bom)
app.provide('manufacturing.orders', lambda: ProductionOrder.objects.all(), lambda x: f'{x.number} {x.product}', ('number',))


# ------------------------------------------------------------------ bills of materials
def _locked(bom):
    """v1.83.4.1: with engineering changes on, an approved bill used by production orders is changed only through an engineering change"""
    # v1.106.11 (1.106.10 bulk test N5): a bill with no components yet, or used only by draft / cancelled orders, is not locked –
    # a draft order on an empty bill made its first component impossible to add
    return (bom is not None and bom.pk and bom.status == 'approved' and app_features_on('eco') and bom.lines.exists()
            and ProductionOrder.objects.filter(bom=bom).exclude(status__in=('draft', 'cancelled')).exists())


def app_features_on(key):
    return S.features_on(key)


def bom_check(o, request, old):
    if Decimal(o.qty or 0) <= 0:
        raise AppError('Enter the quantity the bill makes.', 'qty')
    if old is not None and _locked(old):
        changed = [f for f in ('qty', 'product_id', 'yield_pct', 'kind', 'cost_split', 'main_share', 'main_weight') if getattr(old, f) != getattr(o, f)]
        if changed:
            raise AppError('This bill is used by production orders – change it with an engineering change (Engineering changes › New).')
    if not 0 < Decimal(o.yield_pct or 0) <= 100:
        raise AppError('The expected yield is above 0 and at most 100 %.', 'yield_pct')
    if old is not None and old.status == 'draft' and o.status == 'approved' and app_features_on('eco'):
        raise AppError('A draft version is approved by applying its engineering change.', 'status')


def bom_saver(o, request, creating, old):
    if not o.code:
        o.code = app.next_number('bom', 'BOM')
    o.save()
    if o.is_default:
        Bom.objects.filter(product=o.product, is_default=True).exclude(pk=o.pk).update(is_default=False)
    _roll(o)
    return o


def _roll(bom):
    """the stored cost per unit follows every change of the bill, its components and its operations"""
    try:
        bom.unit_cost = S.rollup(bom)['unit']
    except S.MfgError:
        pass


def routing_check(o, request, old):   # v1.106.5
    o.code = (o.code or '').strip().upper()
    if not o.code:
        raise AppError('Enter the code.', 'code')
    if Routing.objects.filter(code=o.code).exclude(pk=o.pk).exists():
        raise AppError(f'The routing {o.code} exists already.', 'code')


def routing_saver(o, request, creating, old):
    o.save()
    for b in o.boms.all():
        _roll(b)
        b.save(update_fields=['unit_cost'])
    return o


def routingop_saver(o, request, creating, old):
    """an operation of a routing: the bills that use the routing are costed again"""
    o.save()
    if o.routing_id:
        for b in o.routing.boms.all():
            _roll(b)
            b.save(update_fields=['unit_cost'])
    return o


def child_saver(o, request, creating, old):
    bom = o.bom if hasattr(o, 'bom') else o.line.bom
    if bom is None:   # v1.106.9 (gap 13): an operation of a shared routing – no bill to lock or roll up
        o.save()
        return o
    if _locked(bom):
        raise AppError('This bill is used by production orders – change it with an engineering change (Engineering changes › New).')
    o.save()
    _roll(bom)
    return o



def bom_extra(o, request):
    try:
        c = S.rollup(o)
    except S.MfgError as e:
        return {'warnings': [e.message]}
    rows = []
    for ln in o.lines.select_related('component'):
        uc = S.unit_cost(ln.component)
        q = Decimal(ln.qty) * (1 + Decimal(ln.scrap) / 100)
        rows.append({'item': str(ln.component), 'qty': float(ln.qty), 'scrap': float(ln.scrap), 'unit_cost': float(uc), 'cost': float(S.r2(q * uc))})
    ops = []
    for op in o.operations.select_related('work_centre'):
        mins = Decimal(op.setup_min) + Decimal(op.run_min) * Decimal(o.qty)
        a, b = S.op_cost(op, mins)
        ops.append({'step': op.seq, 'operation': op.name, 'work_centre': str(op.work_centre), 'minutes': float(mins), 'cost': float(a + b)})
    y = S.bom_yield(o)
    head = {k: float(v) for k, v in c.items()}
    head['unit'] = f'{c["unit"]:,.4f}'   # the cost of a unit to 4 decimals
    head.update({'rty': float(S.r2(S.rty(o) * 100)), 'yield': float(S.r2(y * 100)), 'good': float(S.r4(Decimal(o.qty) * y))})
    out = {'tables': [tbl('Cost per unit', [('materials', 'Materials', 'number'), ('labour', 'Labour and machine', 'number'), ('overhead', 'Overhead', 'number'),
                                            ('unit', 'Cost per unit', 'text'), ('rty', 'Rolled throughput yield %', 'number'), ('yield', 'Expected yield %', 'number'),
                                            ('good', 'Good units of a batch', 'number')], [head]),
                      tbl('Materials of one batch', [('item', 'Component', 'text'), ('qty', 'Quantity', 'number'), ('scrap', 'Scrap %', 'number'),
                                                     ('unit_cost', 'Unit cost', 'number'), ('cost', 'Cost', 'number')], rows)]}
    if o.outputs.exists():
        try:
            per = Decimal(o.qty) or Decimal(1)
            tot = sum(S.batch_cost(o), Decimal(0))
            sp = S.split(o, tot)
            rows2 = [{'kind': 'Main product', 'item': str(o.product), 'qty': float(S.r4(per * y)), 'share': float(S.r2(sp['main_share'] * 100)),
                      'cost': float(S.r2(sp['main_cost'])), 'unit_cost': f'{c["unit"]:,.4f}'}]
            rows2 += [{'kind': x['kind'], 'item': x['item'], 'qty': float(x['qty']), 'share': float(x['share']) if x['share'] is not None else None,
                       'cost': float(x['cost']), 'unit_cost': f'{x["unit_cost"]:,.4f}'} for x in sp['rows']]
            rows2.append({'kind': 'Joint cost to split', 'item': f'batch {float(S.r2(tot)):,.2f} + waste {float(sp["waste"]):,.2f} − by-products {float(sp["credit"]):,.2f}',
                          'qty': None, 'share': 100.0, 'cost': float(sp['joint']), 'unit_cost': None})
            out['tables'].append(tbl('Outputs of one batch', [('kind', 'Output', 'text'), ('item', 'Item', 'text'), ('qty', 'Quantity', 'number'), ('share', 'Share %', 'number'),
                                                              ('cost', 'Cost', 'number'), ('unit_cost', 'Cost per unit', 'text')], rows2))
            if sp.get('warning'):
                out.setdefault('warnings', []).append(sp['warning'])
        except S.MfgError as e:
            out.setdefault('warnings', []).append(e.message)
    if ops:
        out['tables'].append(tbl('Operations of one batch', [('step', 'Step', 'number'), ('operation', 'Operation', 'text'), ('work_centre', 'Work centre', 'text'),
                                                             ('minutes', 'Minutes', 'number'), ('cost', 'Cost', 'number')], ops))
    return out


def bomline_check(o, request, old):
    if o.component_id and o.component_id == o.bom.product_id:
        raise AppError('An item is not a component of itself.', 'component')
    if o.unit_id and o.component_id and o.unit_id != o.component.uom_id:   # v1.106.5 the quantity typed in another unit
        if Decimal(o.unit_qty or 0) <= 0:
            raise AppError(f'Enter the quantity in {o.unit.code}.', 'unit_qty')
        o.qty = Decimal(o.unit_qty) * _factor(o.component, o.unit)
    elif o.unit_id:
        o.unit_qty = o.qty
    if Decimal(o.qty or 0) <= 0:
        raise AppError('Enter the quantity.', 'qty')
    # v1.106.17 (QA 4/16): scrap is a % of the quantity – 100 % or more would mean more waste than the quantity used (a typing error)
    if not (0 <= Decimal(str(o.scrap or 0)) < 100):
        raise AppError('Scrap %: 0 to 99.99.', 'scrap')


def _factor(product, unit):
    """stock units of the component in one `unit` (the item's own units in Inventory, else the shared units of the same kind)"""
    try:
        from ZeoInventory import services as IS
        return Decimal(IS.unit_factor(product, unit))
    except ImportError:
        pass
    except Exception as e:   # noqa: BLE001 InvError: the unit cannot be turned into the stock unit
        raise AppError(getattr(e, 'message', str(e)), 'unit')
    st = product.uom
    if st is None or (unit.base_id or unit.pk) != (st.base_id or st.pk):
        raise AppError(f'{unit.code} cannot be turned into the stock unit of {product}.', 'unit')
    return Decimal(unit.factor if unit.base_id else 1) / Decimal(st.factor if st.base_id else 1)


def a_bom_copy(o, request, f):
    n = Bom.objects.create(product=o.product, qty=o.qty, version=f.s('version') or '', is_default=False, note=o.note, code=app.next_number('bom', 'BOM'),
                           kind=o.kind, yield_pct=o.yield_pct, cost_split=o.cost_split, main_share=o.main_share, main_weight=o.main_weight,
                           routing=o.routing, yield_tolerance=o.yield_tolerance, secret=o.secret, secret_codes=o.secret_codes)   # v1.106.5 every field
    n.secret_users.set(o.secret_users.all())
    S.copy_bom_parts(o, n)
    return {'message': f'Copied as {n.code} – change it and make it the default when it is ready.'}


def a_bom_rollup(o, request, f):
    c = run(lambda: S.rollup(o))
    return {'message': f'Cost per unit {c["unit"]:,.4f} (materials {c["materials"]:,.2f}, labour and machine {c["labour"]:,.2f}, overhead {c["overhead"]:,.2f}).'}


# ------------------------------------------------------------------ production orders
def mo_defaults(o, request):
    if not o.start_date:
        o.start_date = today()
    if o.product_id and not o.bom_id:
        o.bom = S.default_bom(o.product)
    if not o.warehouse_id and S.settings().default_warehouse_id:
        o.warehouse_id = S.settings().default_warehouse_id
    o.created_by = o.created_by or request.user


def mo_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('A released order is not changed – cancel it or close it.')
    if o.bom_id and o.product_id and o.bom.product_id != o.product_id:
        raise AppError('The bill of materials is of another item.', 'bom')
    if Decimal(o.qty or 0) <= 0:
        raise AppError('Enter the quantity to make.', 'qty')


def mo_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('order', 'MO', on=o)
    o.save()
    return o


def mo_extra(o, request):
    out = {'tables': []}
    warn = []
    if o.status in OPEN:
        sh = S.shortages(o)
        if sh:
            warn.append('Short of: ' + ', '.join(f'{x["item"]} {x["short"]:g}' for x in sh[:5]) + '.')
    if o.status == 'draft' and o.product_id and S.default_bom(o.product) is None:
        warn.append(f'{o.product} has no bill of materials.')
    for x in o.operations.exclude(tool=None).select_related('tool'):
        st = S.tool_state(x.tool)
        if st['warning']:
            warn.append(f'Tool {x.tool}: {st["warning"]}.')
    out['warnings'] = warn
    if o.status != 'draft':
        out['tables'].append(tbl('Materials', [('item', 'Component', 'text'), ('planned', 'Planned', 'number'), ('issued', 'Issued', 'number'), ('left', 'To issue', 'number'),
                                               ('value', 'Value issued', 'number')],
                                 [{'item': str(m.component) + (f' ({m.note})' if m.note else '') + (f' – lot potency {S.n(m.actual_potency)} %' if m.actual_potency else ''),
                                   'planned': float(m.planned), 'issued': float(m.issued), 'left': float(max(Decimal(0), m.planned - m.issued)),
                                   'value': money(m.value), '_id': m.pk} for m in o.materials.select_related('component')]))
        ops = [{'step': x.seq, 'operation': f'{x.code} {x.name}'.strip() + (f' – {x.machine.code}' if x.machine_id else '') + (f' – {x.tool.code}' if x.tool_id else ''),
                'work_centre': str(x.work_centre), 'planned': float(x.planned_min), 'actual': float(x.actual_min),
                'cost': money(x.cost), 'done': 'Yes' if x.done else ''} for x in o.operations.select_related('work_centre')]
        if ops:
            out['tables'].append(tbl('Operations', [('step', 'Step', 'number'), ('operation', 'Operation', 'text'), ('work_centre', 'Work centre', 'text'),
                                                    ('planned', 'Planned (min)', 'number'), ('actual', 'Actual (min)', 'number'), ('cost', 'Cost', 'number'), ('done', 'Done', 'text')], ops))
        c = S.cost_table(o)
        out['tables'].append(tbl('Cost', [('materials', 'Materials', 'number'), ('labour', 'Labour and machine', 'number'), ('overhead', 'Overhead', 'number'),
                                          ('actual', 'Actual cost', 'number'), ('to_stock', 'To stock', 'number'), ('in_wip', 'In work in progress', 'number'),
                                          ('variance', 'Variance', 'number')], [c]))
        mv = [{'date': d(x.date), 'what': x.get_kind_display(), 'qty': float(x.qty), 'value': money(x.value), 'document': x.document, 'note': x.note} for x in o.movements.all()[:50]]
        if mv:
            out['tables'].append(tbl('Shop floor', [('date', 'Date', 'text'), ('what', 'What', 'text'), ('qty', 'Quantity / minutes', 'number'), ('value', 'Value', 'number'),
                                                    ('document', 'Document', 'text'), ('note', 'Note', 'text')], mv))
    return out


def a_release(o, request, f):
    run(lambda: S.release(o, request.user))
    sh = S.shortages(o)
    app.event('order', o.pk, 'Released', request.user)
    subs = o.materials.exclude(substitute_for=None)
    return {'message': f'{o.number} released: {o.materials.count()} components, {o.operations.count()} operations, planned cost {o.unit_cost:,.2f} per unit.'
            + (' Substitutes: ' + ', '.join(f'{m.component} {S.n(m.planned)} for {m.substitute_for}' for m in subs) + '.' if subs else '')
            + (' Short of: ' + ', '.join(f'{x["item"]} {x["short"]:g}' for x in sh[:5]) + '.' if sh else '')}


def a_potency(o, request, f):
    m = run(lambda: S.adjust_potency(o, f.i('material'), f.s('potency')))
    return {'message': f'{m.component}: {S.n(m.planned)} for a lot of {S.n(m.actual_potency)} % (standard {S.n(m.potency)} %).'}


def issue_rows(o):
    """v1.106.6 the line table of Issue materials: each material with what is still to issue"""
    out = []
    for m in o.materials.select_related('component'):
        left = max(Decimal(0), Decimal(m.planned) - Decimal(m.issued))
        out.append({'line': m.pk, 'item': str(m.component), 'planned': float(m.planned), 'issued': float(m.issued), 'left': float(left), 'qty': float(left),
                    'lot': '', 'serials': ''})
    return out


def a_issue(o, request, f):
    qtys = f.j('qtys') if f.has('qtys') else None
    if isinstance(qtys, list):   # v1.106.6 the line table: {material id: {qty, lot, serials}}
        m_ = {}
        for x in qtys:
            if not isinstance(x, dict) or not x.get('line'):
                continue
            sn = [v.strip() for v in re.split(r'[,;\n]+', str(x.get('serials') or '')) if v.strip()]
            q = Decimal(str(x.get('qty') or 0))
            if q > 0 or sn:
                m_[str(x['line'])] = {'qty': str(q) if q > 0 else None, 'lot': str(x.get('lot') or '').strip(), 'serials': sn}
        if not m_:
            raise AppError('Enter the quantity now on at least one line.', 'qtys')
        qtys = m_
    v = run(lambda: S.issue(o, qtys or None, f.dt('date'), request.user))
    return {'message': f'Materials issued to work in progress: {v:,.2f}.'}


def a_clock_on(o, request, f):   # v1.93.0 (#166)
    from . import labour as LB
    lg = run(lambda: LB.clock_on(o, f.i('operation') or None, f.i('operator') or None, f.i('machine') or None, request.user))
    return {'message': f'{lg.operator} clocked on {lg.operation.seq} {lg.operation.name} at {timezone_local(lg.started_at)}.'}


def a_clock_off(o, request, f):
    from . import labour as LB
    lg = run(lambda: LB.clock_off(o, f.s('good') or 0, f.s('reject') or 0, f.s('down') or 0, done=f.b('done'), user=request.user))
    return {'message': f'Clocked off: {lg.run_min:,.0f} minutes, {lg.good_qty:,.2f} good; cost at the payroll rate {lg.labour_cost:,.2f}'
                       + (f', piece rate {lg.piece_amount:,.2f}' if lg.piece_amount else '') + '.'}


def timezone_local(dt):
    from django.utils import timezone
    return timezone.localtime(dt).strftime('%H:%M') if dt else ''


def a_wc_rates(o, request, f):
    from . import labour as LB
    r = LB.wc_payroll_rate(o)
    if r is None:
        raise AppError('No qualified operator of this work centre has a salary in payroll.')
    old = o.labour_rate
    o.labour_rate = r
    o.save(update_fields=['labour_rate'])
    return {'message': f'Labour rate from payroll: {r:,.2f} an hour (was {old:,.2f}) – the average of its qualified operators.'}


def a_piece_calc(o, request, f):
    from . import labour as LB
    x = run(lambda: LB.calc_piece(o.month, request.user))
    return {'message': f'{x}: {len(x.lines)} operator(s), {x.total:,.2f}.'}


def a_piece_approve(o, request, f):
    from . import labour as LB
    run(lambda: LB.approve_piece(o, request.user))
    return {'message': f'{o} approved – send it to payroll.'}


def a_piece_send(o, request, f):
    from . import labour as LB
    run(lambda: LB.send_piece(o, request.user))
    return {'message': f'{o}: {o.total:,.2f} sent to Payroll › Monthly inputs.'}


def piece_defaults(o, request=None):
    # v1.101.2 a defaults hook gets the record and the request (it took one argument: every new piece-rate run was a server error)
    if not getattr(o, 'month', None):
        o.month = today().replace(day=1)


def piece_saver(o, request, creating, old=None):   # v1.101.2 a saver gets the old record too (the screen could not save at all)
    o.month = (o.month or today()).replace(day=1)
    if creating:
        o.created_by = request.user
    o.save()
    if creating:
        from . import labour as LB
        LB.calc_piece(o.month, request.user)


def a_time(o, request, f):
    v = run(lambda: S.report_time(o, f.i('operation') or None, f.s('minutes') or None, f.dt('date'), request.user, machine_id=f.i('machine') or None,
                                  operator_id=f.i('operator') or None, good=f.s('good') or None, reject=f.s('reject') or None, down=f.s('down') or None))
    return {'message': f'Operation time reported: {v:,.2f} of labour, machine and overhead absorbed.'}


def a_produce(o, request, f):
    v = run(lambda: S.produce(o, f.s('qty') or 0, f.s('scrap') or 0, f.dt('date'), request.user))
    return {'message': f'Output reported: {S.n(o.done_qty)} of {S.n(o.qty)} made' + (f', {S.n(o.scrap_qty)} scrapped' if o.scrap_qty else '') + f'; {v:,.2f} to stock.'}


def a_close(o, request, f):
    run(lambda: S.close(o, f.dt('date'), request.user, return_unused=f.b('return_unused')))
    o.refresh_from_db()
    v = Decimal(o.variance)
    back = o.movements.filter(kind='return', note__icontains='at closing').first()
    stock = o.movements.filter(kind='close').order_by('-id').first()
    into = ''
    if stock and stock.note.startswith('Into the stock value'):
        into = ' ' + stock.note.split(';')[0] + '.'
    return {'message': f'{o.number} closed – production variance {v:,.2f} ' + ('(unfavourable).' if v > 0 else '(favourable).' if v < 0 else '(none).')
            + (f' Unused components back to stock: {back.value:,.2f} ({back.document}).' if back else '') + into}


def a_return(o, request, f):   # v1.106.5
    from . import gaps3 as G3
    qtys = f.j('qtys') if f.has('qtys') else None   # the table {material line: qty}; an API call may give {qty, lot, serials} on a line
    if not qtys and f.i('material'):
        qtys = {str(f.i('material')): f.s('qty') or '0'}
    if isinstance(qtys, list):   # v1.106.9 an API call with [{line, qty}] – the screen sends {line: qty}
        qtys = {str(x.get('line') or x.get('material') or x.get('id')): x.get('qty', x.get('start')) for x in qtys if isinstance(x, dict)}
    elif qtys is not None and not isinstance(qtys, dict):
        raise AppError('Give the quantities by component line.', 'qtys')
    if isinstance(qtys, dict):
        try:
            qtys = {k: x for k, x in qtys.items() if isinstance(x, dict) or float(x or 0) > 0}
        except (TypeError, ValueError):
            raise AppError('Enter each quantity as a number.', 'qtys')
    v, docno = run(lambda: G3.return_materials(o, qtys or None, f.dt('date'), request.user, finished=True if f.b('finished') else None))
    return {'message': f'Components back to stock from work in progress: {v:,.2f}' + (f' ({docno}).' if docno else '.')}


def a_stop(o, request, f):   # v1.106.5
    from . import gaps3 as G3
    back, took = run(lambda: G3.stop(o, f.dt('date'), request.user, f.s('reason')))
    return {'message': f'{o.number} stopped and cancelled – components {back:,.2f} back to stock, time and overhead {took:,.2f} taken back; '
                       'nothing is left in work in progress.'}


def a_undo_output(o, request, f):   # v1.106.5
    from . import gaps3 as G3
    sns = [x.strip() for x in (f.s('serials') or '').replace(',', '\n').splitlines() if x.strip()]
    v, docno = run(lambda: G3.undo_output(o, f.s('qty'), f.dt('date'), request.user, sns, f.s('lot')))
    return {'message': f'Output taken back into work in progress: {v:,.2f}' + (f' ({docno})' if docno else '') + '. Report the right quantity, '
                       'or return the components the output used.'}


def a_cancel(o, request, f):
    if o.movements.exists():
        raise AppError('Materials or time are reported on this order – Stop the order (everything back), or close it when something was made.')
    o.status = 'cancelled'
    o.save(update_fields=['status'])
    return {'message': 'Cancelled.'}


def a_from_sales(o, request, f):
    from ZeoSales.models import Order as SO
    so = SO.objects.filter(pk=f.i('sales_order')).first()
    if so is None:
        raise AppError('Choose the sales order.', 'sales_order')
    made = run(lambda: S.from_sales(so, request.user))
    return {'message': f'{len(made)} production order(s) for {so.number}: ' + ', '.join(f'{x.number} {x.product} × {S.n(x.qty)}' for x in made) + ' – release them.'}


def a_plan(o, request, f):
    p = run(lambda: S.plan(request.user))
    mk = sum(1 for x in p.rows if x['kind'] == 'make')
    by = sum(1 for x in p.rows if x['kind'] == 'buy')
    return {'message': f'Planning {p.number}: {mk} item(s) to make, {by} to buy – open it under Planning to make the orders.'}


def plan_extra(o, request):
    rows = [{'what': 'Make' if x['kind'] == 'make' else 'Buy', 'item': x['item'], 'qty': x['qty'], 'on_hand': x['on_hand'], 'open': x['open_orders'], 'for': x['for']}
            for x in o.rows or []]
    return {'tables': [tbl('Suggestions', [('what', 'What', 'text'), ('item', 'Item', 'text'), ('qty', 'Quantity', 'number'), ('on_hand', 'On hand', 'number'),
                                           ('open', 'Open orders / reserved', 'number'), ('for', 'For', 'text')], rows)]}


def a_apply(o, request, f):
    made, req, buys = run(lambda: S.apply_plan(o, request.user))
    msg = f'{len(made)} production order(s) made'
    if req is not None:
        msg += f'; purchase request {req.number} with {len(buys)} item(s)'
    elif buys:
        msg += f'; {len(buys)} item(s) to buy – switch on Purchase to make the request automatically'
    return {'message': msg + '.'}


R = app.reg
R(Reg('order', ProductionOrder, 'Production order', 'Production orders', 'Production',
      cols=('number', 'product', 'qty', 'done_qty', 'start_date', 'due_date', 'source_ref', 'status'),
      form=('product', 'bom', 'qty', 'warehouse', 'start_date', 'due_date', 'branch', 'project', 'note'), manage=MGR, view=VIEW, create=PLAN,
      search=('number', 'product__name', 'source_ref'), filters=('status', 'product', 'warehouse', 'source', 'branch'), title='number', subtitle='product',
      defaults=mo_defaults, check=mo_check, saver=mo_saver, extra=mo_extra, deletable=True, pdf='Production order', edit_when=lambda o: o.status == 'draft',
      info=('unit_cost', 'scrap_qty', 'source', 'source_ref', 'material_cost', 'labour_cost', 'overhead_cost', 'output_value', 'variance'),
      actions=[Act('release', 'Release', a_release, lambda o, r: o.status == 'draft' and app.any(r, *PLAN), style='primary',
                   confirm='The materials and the operations of the bill are copied to the order; the cost per unit is rolled up.'),
               Act('issue', 'Issue materials', a_issue, lambda o, r: o.status in OPEN and app.any(r, *FLOOR),
                   fields=(('date', 'Date (empty: today)', 'date', False), ('qtys', 'Materials to issue (serial numbers empty: the oldest in stock)', 'json', False)),
                   tables={'qtys': ([('item', 'Material', 'ro'), ('planned', 'Planned', 'ro'), ('issued', 'Issued', 'ro'), ('left', 'Left', 'ro'), ('qty', 'Quantity now', 'number'),
                                     ('lot', 'Lot', 'text'), ('serials', 'Serial numbers (comma separated)', 'text')], issue_rows)}),
               Act('time', 'Report time', a_time, lambda o, r: o.status in OPEN and o.operations.exists() and app.any(r, *FLOOR),
                   fields=(('operation', 'Operation id (empty: every open operation)', 'int', False), ('minutes', 'Minutes (empty: the planned minutes)', 'decimal', False),
                           ('date', 'Date (empty: today)', 'date', False), ('machine', 'Machine', 'opt:machines', False), ('operator', 'Operator', 'opt:employees', False),
                           ('good', 'Good units', 'decimal', False), ('reject', 'Rejected units', 'decimal', False), ('down', 'Stopped (minutes)', 'decimal', False))),
               Act('clock_on', 'Clock on', a_clock_on, lambda o, r: o.status in OPEN and o.operations.filter(done=False).exists() and app.any(r, *FLOOR),
                   shown=lambda r: S.features_on('people'),   # v1.93.0 (#166)
                   fields=(('operation', 'Operation id (empty: the first open one)', 'int', False), ('operator', 'Operator', 'opt:employees', True),
                           ('machine', 'Machine', 'opt:machines', False))),
               Act('potency', 'Lot potency', a_potency, lambda o, r: o.status in OPEN and o.materials.filter(potency__gt=0).exists() and app.any(r, *FLOOR)
                   and S.features_on('potency'),
                   fields=(('material', 'Material line id', 'int', True), ('potency', 'Potency of the lot %', 'decimal', True))),
               Act('produce', 'Report output', a_produce, lambda o, r: o.status in OPEN and app.any(r, *FLOOR), style='primary',
                   fields=(('qty', 'Quantity made', 'decimal', True), ('scrap', 'Quantity scrapped', 'decimal', False), ('date', 'Date (empty: today)', 'date', False))),
               Act('return', 'Return components', a_return, lambda o, r: o.status in OPEN + ('done',) and o.materials.filter(issued__gt=0).exists() and app.any(r, *FLOOR),
                   fields=(('date', 'Date (empty: today)', 'date', False), ('qtys', 'Components back to stock (proposed: what is not needed)', 'qtylines', False)),
                   rows=lambda o: __import__('ZeoMfg.gaps3', fromlist=['x']).return_rows(o)),   # v1.106.5
               Act('undo_output', 'Undo output', a_undo_output, lambda o, r: o.status in ('in_progress', 'done') and o.kind == 'standard' and o.done_qty > 0
                   and app.any(r, *MGR, 'mfg_planner'), style='danger',
                   fields=(('qty', 'Quantity to take back', 'decimal', True), ('date', 'Date (empty: today)', 'date', False), ('lot', 'Lot (empty: the order\'s)', 'text', False),
                           ('serials', 'Serial numbers (one per line; serial-numbered items)', 'textarea', False))),   # v1.106.5
               Act('stop', 'Stop the order', a_stop, lambda o, r: o.status in OPEN and not o.done_qty and not o.scrap_qty and o.movements.exists() and app.any(r, *PLAN),
                   style='danger', confirm='The components come back to stock, the time and overhead booked are taken back and the order is cancelled.',
                   fields=(('date', 'Date (empty: today)', 'date', False), ('reason', 'Why', 'text', False))),   # v1.106.5
               Act('close', 'Close', a_close, lambda o, r: o.status in ('done', 'in_progress') and (o.done_qty or o.scrap_qty) and app.any(r, *MGR), style='primary',
                   confirm='What is left in work in progress for this order goes to the production variance in Accounting.',
                   fields=(('date', 'Date (empty: today)', 'date', False), ('return_unused', 'Return the unused components to stock first', 'bool', False))),
               Act('from_sales', 'Orders for a sales order', a_from_sales, lambda o, r: app.any(r, *PLAN) and S.active('sales', 'ZeoSales'),
                   fields=(('sales_order', 'Sales order', 'opt:sales-orders', True),)),
               Act('plan', 'Run planning', a_plan, lambda o, r: app.any(r, *PLAN)),
               Act('mrp', 'Run MRP', lambda o, r, f: a_mrp(o, r, f), lambda o, r: app.any(r, *PLAN) and S.features_on('mrp'),
                   fields=(('mode', 'Run', 'choice:regen=Regenerative (every item)|net=Net change (items changed since the last run)', False),)),
               Act('schedule', 'Schedule the shop floor', lambda o, r, f: a_schedule(o, r, f), lambda o, r: app.any(r, *PLAN) and S.features_on('schedule')),
               Act('cancel', 'Cancel', a_cancel, lambda o, r: o.status in ('draft', 'released') and app.any(r, *PLAN), style='danger')],
      help='Release copies the bill; issue the materials (or let the output take them – backflush), report the time and the output; close moves what is left in work in progress to the variance.'))
R(Reg('bom', Bom, 'Bill of materials', 'Bills of materials', 'Production', cols=('code', 'product', 'qty', 'version', 'unit_cost', 'is_default', 'status', 'is_active'),
      form=('product', 'qty', 'version', 'is_default', 'is_active', 'kind', 'yield_pct', 'valid_from', 'valid_to', 'cost_split', 'main_share', 'main_weight', 'routing', 'note'),
      manage=MGR, view=ALL, create=PLAN, search=('code', 'product__name', 'version'),
      filters=('is_active', 'is_default', 'status', 'kind'), title='code', subtitle='product', check=bom_check, saver=bom_saver, extra=bom_extra, deletable=True,
      info=('unit_cost', 'status'), children=(('Components', 'bomline', 'bom'), ('Operations', 'bomop', 'bom'), ('Co-products, by-products and waste', 'bomoutput', 'bom'),
                                             ('Engineering changes', 'eco', 'bom')),
      actions=[Act('rollup', 'Roll up the cost', a_bom_rollup, lambda o, r: app.any(r, *PLAN)),
               Act('copy', 'New version', a_bom_copy, lambda o, r: app.any(r, *PLAN), fields=(('version', 'Version', 'text', False),))],
      help='What one batch of the item is made of (components with scrap %) and the operations on the work centres; the default bill is used by new orders.'))
R(Reg('bomline', BomLine, 'Component', 'Components', 'Production', cols=('component', 'qty', 'unit_qty', 'unit', 'scrap', 'potency', 'note'),
      form=('bom', 'component', 'qty', 'unit', 'unit_qty', 'scrap', 'potency', 'note'),
      manage=MGR, view=ALL, create=PLAN, child_of='bom', search=('component__name',), filters=(), title='component', check=bomline_check, saver=child_saver, files=False, deletable=True,
      children=(('Substitutes', 'bomsub', 'line'),)))
R(Reg('bomop', BomOperation, 'Operation', 'Operations', 'Production', cols=('seq', 'code', 'name', 'work_centre', 'machine', 'tool', 'setup_min', 'run_min', 'yield_pct'),
      form=('bom', 'seq', 'code', 'name', 'work_centre', 'machine', 'tool', 'tool_cycles', 'setup_min', 'run_min', 'yield_pct'), manage=MGR, view=ALL, create=PLAN,
      child_of='bom', search=('name', 'code'), filters=(), title='name', check=lambda o, r, old: bomop_check(o), saver=child_saver, files=False, deletable=True))
R(Reg('routing', Routing, 'Routing', 'Routings', 'Production', cols=('code', 'name', 'is_active'), form=('code', 'name', 'is_active', 'note'),
      manage=MGR, view=ALL, create=PLAN, search=('code', 'name'), filters=('is_active',), title='code', subtitle='name', check=routing_check, deletable=True,
      saver=routing_saver, children=(('Operations', 'routingop', 'routing'),),
      help='Operations shared by several bills of materials: a bill with no operations of its own uses the operations of its routing.'))   # v1.106.5
R(Reg('routingop', BomOperation, 'Operation', 'Operations', 'Production', cols=('seq', 'code', 'name', 'work_centre', 'machine', 'tool', 'setup_min', 'run_min', 'yield_pct'),
      form=('routing', 'seq', 'code', 'name', 'work_centre', 'machine', 'tool', 'tool_cycles', 'setup_min', 'run_min', 'yield_pct'), manage=MGR, view=ALL, create=PLAN,
      child_of='routing', search=('name', 'code'), filters=(), title='name', check=lambda o, r, old: bomop_check(o), saver=routingop_saver, files=False, deletable=True))
R(Reg('material', MaterialLine, 'Material', 'Materials', 'Production', cols=('order', 'component', 'planned', 'issued', 'value'), form=(), manage=MGR, view=ALL,
      create='none', search=('order__number', 'component__name'), filters=(), title='component', files=False))
R(Reg('movement', Movement, 'Shop floor entry', 'Shop floor', 'Production', cols=('date', 'order', 'kind', 'qty', 'value', 'document', 'note'), form=(), manage=MGR,
      view=ALL, create='none', search=('order__number', 'document'), filters=('kind',), title='document', files=False))
R(Reg('plan', Plan, 'Planning run', 'Planning', 'Production', cols=('number', 'date', 'horizon', 'status'), form=(), manage=MGR, view=ALL, create='none',
      search=('number',), filters=('status',), title='number', extra=plan_extra, files=False,
      actions=[Act('apply', 'Make the orders', a_apply, lambda o, r: o.status == 'draft' and app.any(r, *PLAN), style='primary',
                   confirm='Production orders for what to make; a purchase request for what to buy (Purchase).')],
      help='What to make and what to buy for the open sales orders and the reorder points – run it from a production order (Run planning).'))
R(Reg('workcentre', WorkCentre, 'Work centre', 'Work centres', 'Setup', cols=('code', 'name', 'hours_per_day', 'shifts', 'labour_rate', 'machine_rate', 'overhead_rate', 'efficiency', 'is_active'),
      form=('code', 'name', 'hours_per_day', 'shifts', 'days_per_week', 'labour_rate', 'machine_rate', 'overhead_rate', 'efficiency', 'absorb_account', 'warehouse',
            'require_qualified', 'rate_from_payroll', 'piece_rate', 'target_per_hour', 'incentive_rate', 'is_active'), manage=MGR, view=ALL,
      search=('code', 'name'), filters=('is_active',), title='name', deletable=True, extra=lambda o, r: wc_extra(o, r), check=lambda o, r, old: wc_check(o, r, old),
      children=(('Machines', 'machine', 'work_centre'), ('Qualified operators', 'operator', 'work_centre')),
      actions=[Act('payroll_rate', 'Labour rate from payroll', a_wc_rates, lambda o, r: app.any(r, *MGR), shown=lambda r: S.features_on('people'),
                   confirm="The labour rate becomes the average salary cost per hour of the work centre's qualified operators.")],   # v1.93.0 (#166)
      help='Where the operations are done: capacity and the cost per hour of labour, machine and overhead.'))
R(Reg('timelog', TimeLog, 'Time log', 'Time logs', 'Production', cols=('date', 'order', 'operation', 'operator', 'machine', 'started_at', 'ended_at', 'run_min',
                                                                      'good_qty', 'reject_qty', 'labour_cost', 'piece_amount'),
      form=(), manage=MGR, view=ALL, create='none', search=('order__number', 'operator__emp_first_name', 'operator__emp_code'), filters=('operator', 'machine'),
      title='order', files=False,
      actions=[Act('clock_off', 'Clock off', a_clock_off, lambda o, r: bool(o.started_at and not o.ended_at) and app.any(r, *FLOOR), style='primary',
                   fields=(('good', 'Good units', 'decimal', False), ('reject', 'Rejected units', 'decimal', False), ('down', 'Stopped (minutes)', 'decimal', False),
                           ('done', 'The operation is done', 'bool', False)))],
      help='Who worked on which operation and how long – clocked on and off, or reported – with the cost at the payroll rate and the piece-rate pay.'))   # v1.93.0 (#166)
R(Reg('piecerun', PieceRun, 'Piece-rate month', 'Piece-rate pay', 'Production', cols=('month', 'status', 'total', 'approved_at', 'sent_at'),
      form=('month', 'note'), manage=MGR, view=('mfg_manager',), create=MGR, search=('note',), filters=('status',), title='month', files=False,
      defaults=piece_defaults, saver=piece_saver, edit_when=lambda o: o.status == 'draft', deletable=True,
      tables={'lines': [('name', 'Operator', 'text'), ('units', 'Good units', 'decimal'), ('amount', 'Amount', 'decimal')]},
      info=('total', 'lines', 'approved_by'),
      actions=[Act('calc', 'Calculate again', a_piece_calc, lambda o, r: o.status == 'draft' and app.any(r, *MGR)),
               Act('approve', 'Approve', a_piece_approve, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary'),
               Act('send', 'Send to payroll', a_piece_send, lambda o, r: o.status == 'approved' and app.any(r, *MGR), style='primary',
                   confirm='One line per operator goes to Payroll › Monthly inputs of the month (the piece-rate component).')],
      help="The piece-rate and incentive pay of a month from the time logs: calculated, approved by the production manager, sent to payroll."))   # v1.93.0 (#166)


# ------------------------------------------------------------------ v1.83.4.1 masters: outputs, substitutes, machines, operators, tools, engineering changes
def bomop_check(o):
    if not o.bom_id and not getattr(o, 'routing_id', None):   # v1.106.9 (bulk test gap 13): was a server error 500 (bom is None)
        raise AppError('Choose the bill of materials of the operation.', 'bom')
    if not 0 < Decimal(o.yield_pct or 0) <= 100:
        raise AppError('The step yield is above 0 and at most 100 %.', 'yield_pct')
    if o.machine_id and o.work_centre_id and o.machine.work_centre_id != o.work_centre_id:
        raise AppError(f'{o.machine} is a machine of another work centre.', 'machine')


def _hours_check(hours, per, field):
    if not 0 < Decimal(hours or 0) <= 24:
        raise AppError(f'Hours a day: more than 0 and at most 24{per}.', field)


def wc_check(o, request, old):
    # v1.107.2 (QA 4/16) the figures of the cost and capacity sums: an efficiency of 0 % was read as 100 % and 1,000 % cut the labour cost
    # to a tenth; 0 or 25 hours a day, 8 days a week, 0 shifts or 4 shifts of 8 hours (32 hours in a day) were accepted
    if not 0 < Decimal(o.efficiency or 0) <= 200:
        raise AppError('Efficiency: more than 0 and at most 200 % (100 % = the standard times).', 'efficiency')
    _hours_check(o.hours_per_day, ' (one shift)', 'hours_per_day')
    if not 1 <= int(o.days_per_week or 0) <= 7:
        raise AppError('Days a week: 1 to 7.', 'days_per_week')
    if int(o.shifts or 0) < 1:
        raise AppError('Shifts: at least 1.', 'shifts')
    if Decimal(o.hours_per_day) * int(o.shifts) > 24:
        raise AppError(f'{o.shifts} shifts of {Decimal(o.hours_per_day).normalize():f} hours are more than 24 hours a day.', 'shifts')
    if o.absorb_account:
        try:
            from ZeoLedger.models import GLAccount
            if not GLAccount.objects.filter(code=o.absorb_account).exists():
                raise AppError(f'The account {o.absorb_account} is not in the chart of accounts.', 'absorb_account')
        except ImportError:
            pass


def wc_extra(o, request):
    t = today()
    d2 = t + __import__('datetime').timedelta(days=27)
    hrs, stops = S.capacity(o, t, d2)
    load = sum((float(x.planned_min - x.actual_min) for x in OperationLine.objects.filter(work_centre=o, done=False, order__status__in=OPEN)), 0.0) / 60
    return {'tables': [tbl('Capacity of the next 4 weeks', [('hours', 'Hours (days × hours × shifts)', 'number'), ('stops', 'Machine stops (hours)', 'number'),
                                                           ('available', 'Available', 'number'), ('load', 'Open load (hours)', 'number'), ('used', 'Load %', 'number')],
                           [{'hours': float(hrs), 'stops': float(stops), 'available': float(hrs - stops), 'load': round(load, 2),
                             'used': round(load * 100 / float(hrs - stops), 1) if hrs - stops else None}])]}


def output_check(o, request, old):
    if o.kind in ('co', 'by') and not o.product_id:
        raise AppError('Choose the item.', 'product')
    if o.kind == 'waste' and not (o.name or o.product_id):
        raise AppError('Describe the waste.', 'name')
    if o.product_id and o.product_id == o.bom.product_id:
        raise AppError('The main product is the item of the bill.', 'product')
    if Decimal(o.qty or 0) <= 0:
        raise AppError('Enter the quantity per batch.', 'qty')


def sub_check(o, request, old):
    if o.product_id == o.line.component_id:
        raise AppError('A component is not its own substitute.', 'product')
    if Decimal(o.ratio or 0) <= 0:
        raise AppError('Enter the quantity for one unit of the component.', 'ratio')


def machine_check(o, request, old):
    # v1.107.2 (QA 4/16) 25 hours a day and a negative ideal output (the OEE performance) were accepted
    _hours_check(o.hours_per_day, '', 'hours_per_day')
    if Decimal(o.ideal_per_hour or 0) < 0:
        raise AppError('Ideal output per hour: 0 or more.', 'ideal_per_hour')
    if Decimal(o.rate or 0) < 0:
        raise AppError('Rate per hour: 0 or more.', 'rate')


def machine_extra(o, request):
    t = today()
    x = S.oee(o, t.replace(day=1), t)
    return {'tables': [tbl('OEE this month', [('availability', 'Availability %', 'number'), ('performance', 'Performance %', 'number'), ('quality', 'Quality %', 'number'),
                                              ('oee', 'OEE %', 'number'), ('run', 'Run (min)', 'number'), ('down', 'Stopped (min)', 'number'), ('good', 'Good', 'number'),
                                              ('rejected', 'Rejected', 'number')], [x])]}


def a_maint(o, request, f):
    k = run(lambda: S.maintenance_blocks(o))
    return {'message': f'{k} maintenance block(s) from ZEO Maintenance for {o.maint_asset}.' if k else f'No open maintenance work order for {o.maint_asset}.'}


def downtime_check(o, request, old):
    if o.end <= o.start:
        raise AppError('The end must be after the start.', 'end')


def operator_check(o, request, old):
    if OperatorSkill.objects.filter(work_centre=o.work_centre, employee=o.employee).exclude(pk=o.pk).exists():
        raise AppError('The employee is on the work centre already.', 'employee')


def tool_extra(o, request):
    st = S.tool_state(o)
    return {'tables': [tbl('Life', [('used', 'Cycles used', 'number'), ('life', 'Life', 'number'), ('life_pct', 'Life used %', 'number'), ('left', 'Cycles left', 'number'),
                                    ('next', 'Next maintenance in (cycles)', 'number')],
                           [{'used': o.used_cycles, 'life': o.life_cycles or None, 'life_pct': float(st['life_pct']) if st['life_pct'] is not None else None,
                             'left': st['left'], 'next': st['next_maintenance']}])], 'warnings': [f'{o}: {st["warning"]}.'] if st['warning'] else []}


def a_tool_maint(o, request, f):
    o.maintained_at = o.used_cycles
    o.status = 'available'
    o.save(update_fields=['maintained_at', 'status'])
    return {'message': f'{o} maintained at {o.used_cycles} cycles – next at {o.used_cycles + o.maintain_every}.' if o.maintain_every else f'{o} maintained.'}


def eco_defaults(o, request):
    o.requested_by = o.requested_by or request.user


def eco_check(o, request, old):
    if old is not None and old.status not in ('draft',) and (old.bom_id != o.bom_id):
        raise AppError('The bill of a submitted change is not changed.', 'bom')


def eco_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('eco', 'ECO', on=o)
    o.save()
    return o


def eco_extra(o, request):
    out = {'tables': []}
    rows = S.eco_compare(o)
    if o.new_bom_id:
        try:
            a, b = S.rollup(o.bom)['unit'], S.rollup(o.new_bom)['unit']
            Bom.objects.filter(pk=o.bom_id).update(unit_cost=a)
        except S.MfgError:
            a = b = None
        out['tables'].append(tbl('Cost per unit', [('old', 'Now', 'text'), ('new', 'New version', 'text'), ('diff', 'Difference', 'text')],
                                 [{'old': f'{a:,.4f}' if a is not None else '', 'new': f'{b:,.4f}' if b is not None else '',
                                   'diff': f'{b - a:,.4f}' if a is not None and b is not None else ''}]))
        out['tables'].append(tbl('Components changed', [('item', 'Component', 'text'), ('old', 'Now', 'number'), ('new', 'New version', 'number'), ('change', 'Change', 'text')], rows))
    used = ProductionOrder.objects.filter(bom=o.bom, status__in=('draft', 'released', 'in_progress')).count()
    if used:
        out['warnings'] = [f'{used} open production order(s) use the bill now – they keep it; new orders take the new version from the effective date.']
    return out


def a_eco_prepare(o, request, f):
    nb = run(lambda: S.eco_prepare(o, request.user))
    return {'message': f'New version {nb.code} (draft) – change its components and operations, then submit the change.'}


def a_eco_submit(o, request, f):
    if o.new_bom_id is None:
        raise AppError('Prepare the new version first.')
    if not S.eco_compare(o) and not o.description:
        raise AppError('The new version is the same as the bill – change it or describe the change.')
    o.status = 'submitted'
    o.save(update_fields=['status'])
    app.event('eco', o.pk, 'Submitted', request.user)
    return {'message': f'{o.number} submitted for approval.'}


def a_eco_approve(o, request, f):
    from django.utils import timezone
    o.status, o.approved_by, o.approved_at = 'approved', request.user, timezone.now()
    o.save(update_fields=['status', 'approved_by', 'approved_at'])
    app.event('eco', o.pk, 'Approved', request.user)
    return {'message': f'{o.number} approved – apply it to make the new version the default.'}


def a_eco_reject(o, request, f):
    o.status = 'rejected'
    o.save(update_fields=['status'])
    if o.new_bom_id:
        Bom.objects.filter(pk=o.new_bom_id).update(is_active=False)
    app.event('eco', o.pk, 'Rejected: ' + (f.s('reason') or ''), request.user)
    return {'message': f'{o.number} rejected; the draft version is made inactive.'}


def a_eco_apply(o, request, f):
    nb = run(lambda: S.eco_apply(o, request.user))
    return {'message': f'{nb.code} is the default bill of {nb.product} from {d(nb.valid_from)} (cost per unit {nb.unit_cost:,.4f}); {o.bom.code} ends on {d(o.bom.valid_to)}.'}


R(Reg('bomoutput', BomOutput, 'Output', 'Co-products, by-products and waste', 'Production', cols=('kind', 'product', 'name', 'qty', 'share', 'value', 'unit_cost'),
      form=('bom', 'kind', 'product', 'name', 'qty', 'share', 'weight', 'price', 'by_method', 'value', 'cost_to_sell'), manage=MGR, view=ALL, create=PLAN, child_of='bom',
      search=('product__name', 'name'), filters=('kind',), title='product', check=output_check, saver=child_saver, files=False, deletable=True,
      help='Co-products share the joint cost of the batch (by the method of the bill); by-products are credited at a fixed value or their net realisable value; waste adds its disposal cost.'))
R(Reg('bomsub', BomSubstitute, 'Substitute', 'Substitutes', 'Production', cols=('product', 'ratio', 'priority', 'note'), form=('line', 'product', 'ratio', 'priority', 'note'),
      manage=MGR, view=ALL, create=PLAN, child_of='bomline', search=('product__name',), filters=(), title='product', check=sub_check, saver=child_saver, files=False, deletable=True,
      help='Used at release when the component is short in the warehouse – for the quantity short, in priority order.'))
R(Reg('machine', Machine, 'Machine', 'Machines', 'Setup', cols=('code', 'name', 'work_centre', 'hours_per_day', 'rate', 'ideal_per_hour', 'asset_code', 'is_active'),
      form=('code', 'name', 'work_centre', 'hours_per_day', 'rate', 'ideal_per_hour', 'asset_code', 'maint_asset', 'is_active'), manage=MGR, view=ALL, child_of='workcentre',
      search=('code', 'name', 'asset_code'), filters=('work_centre', 'is_active'), title='name', extra=machine_extra, deletable=True, check=machine_check,
      children=(('Downtime', 'downtime', 'machine'),),
      actions=[Act('maint', 'Maintenance blocks', a_maint, lambda o, r: bool(o.maint_asset) and app.any(r, *PLAN))],
      help='A machine of a work centre: its rate replaces the work centre\'s machine rate; the ideal output per hour gives the OEE performance.'))
R(Reg('downtime', Downtime, 'Downtime', 'Machine downtime', 'Setup', cols=('machine', 'start', 'end', 'reason', 'planned', 'source_ref'),
      form=('machine', 'start', 'end', 'reason', 'planned', 'note'), manage=MGR, view=ALL, create=FLOOR, child_of='machine', search=('machine__code', 'source_ref', 'note'),
      filters=('reason', 'planned', 'machine'), title='machine', check=downtime_check, files=False, deletable=True,
      help='Stops reduce the capacity of the work centre; unplanned stops lower the availability in the OEE.'))
R(Reg('operator', OperatorSkill, 'Qualified operator', 'Qualified operators', 'Setup', cols=('work_centre', 'employee', 'level', 'valid_until'),
      form=('work_centre', 'employee', 'level', 'valid_until', 'note'), manage=MGR, view=ALL, child_of='workcentre', search=('employee__emp_first_name', 'employee__emp_code'),
      filters=('work_centre', 'level'), title='employee', check=operator_check, files=False, deletable=True,
      help='At a work centre with "qualified operators only", time is reported by these employees (not trainees, not after the date).'))
R(Reg('tool', Tool, 'Tool', 'Tools and moulds', 'Setup', cols=('code', 'name', 'kind', 'work_centre', 'used_cycles', 'life_cycles', 'status'),
      form=('code', 'name', 'kind', 'work_centre', 'life_cycles', 'used_cycles', 'maintain_every', 'maintained_at', 'status', 'asset_code'), manage=MGR, view=ALL,
      search=('code', 'name'), filters=('kind', 'status'), title='name', extra=tool_extra, deletable=True,
      actions=[Act('maintained', 'Maintained', a_tool_maint, lambda o, r: app.any(r, *PLAN))],
      help='The cycles of the units made and scrapped count on the tool of each operation; release stops when the order needs more than its life left.'))
R(Reg('eco', EngineeringChange, 'Engineering change', 'Engineering changes', 'Production', cols=('number', 'bom', 'title', 'reason', 'effective', 'status'),
      form=('bom', 'title', 'reason', 'description', 'effective'), manage=MGR, view=ALL, create=PLAN, search=('number', 'title', 'bom__code'), filters=('status', 'reason'),
      title='number', subtitle='title', defaults=eco_defaults, check=eco_check, saver=eco_saver, extra=eco_extra, edit_when=lambda o: o.status == 'draft',
      info=('new_bom', 'requested_by', 'approved_by', 'approved_at', 'applied_at'),
      actions=[Act('prepare', 'Prepare the new version', a_eco_prepare, lambda o, r: o.status == 'draft' and not o.new_bom_id and app.any(r, *PLAN), style='primary'),
               Act('submit', 'Submit', a_eco_submit, lambda o, r: o.status == 'draft' and o.new_bom_id and app.any(r, *PLAN), style='primary'),
               Act('approve', 'Approve', a_eco_approve, lambda o, r: o.status == 'submitted' and app.any(r, *MGR), style='primary'),
               Act('reject', 'Reject', a_eco_reject, lambda o, r: o.status == 'submitted' and app.any(r, *MGR), style='danger', fields=(('reason', 'Reason', 'text', False),)),
               Act('apply', 'Apply', a_eco_apply, lambda o, r: o.status == 'approved' and app.any(r, *MGR), style='primary',
                   confirm='The new version becomes the default bill from the effective date; the old version ends the day before.')],
      help='Prepare a draft version of the bill, change it, submit; the manager approves; apply makes it the default from the effective date.'))


# ------------------------------------------------------------------ v1.83.4.2 planning: item policies, forecasts, master schedule, MRP, schedule
def a_mrp(o, request, f):
    mode = f.s('mode') or 'regen'
    r_ = run(lambda: S.mrp(request.user, 'net' if mode == 'net' else 'regen'))
    return {'message': f'{r_.number}: {r_.items} item(s) planned – {r_.proposals.filter(status="proposed").count()} planned order(s), '
                       f'{r_.messages.count()} message(s). Open it under Planning › MRP runs.'}


def a_schedule(o, request, f):
    k, late = run(lambda: S.schedule(request.user))
    return {'message': f'{k} operation(s) scheduled.' + (' Late: ' + ', '.join(f'{x.number} (ends {d(e.date())}, due {d(x.due_date)})' for x, e in late[:5]) + '.' if late else ' No order late.')}


def itemplan_check(o, request, old):
    if o.lot_rule == 'fixed' and not o.fixed_qty:
        raise AppError('Enter the fixed quantity.', 'fixed_qty')
    if o.lot_rule == 'min_max' and not o.max_qty:
        raise AppError('Enter the maximum.', 'max_qty')
    if o.lot_rule == 'eoq' and not o.order_cost:
        raise AppError('Enter the cost of one order.', 'order_cost')
    if o.max_qty and o.min_qty and o.max_qty < o.min_qty:
        raise AppError('The maximum is below the minimum.', 'max_qty')
    if o.make_or_buy == 'make' and S.default_bom(o.product) is None:
        raise AppError(f'{o.product} has no bill of materials – plan it to buy, or add its bill.', 'make_or_buy')


def itemplan_extra(o, request):
    ip = o
    u = S.unit_cost(o.product)
    e = S.eoq(ip, u) if ip.order_cost else None
    return {'tables': [tbl('Policy', [('lead', 'Lead time (days)', 'number'), ('eoq', 'Economic order quantity', 'number'), ('unit', 'Unit cost', 'number')],
                           [{'lead': S.item_policy(o.product).lead_days, 'eoq': float(e) if e else None, 'unit': float(u)}])]}


def forecast_check(o, request, old):
    if o.month and o.month.day != 1:
        o.month = o.month.replace(day=1)
    if Forecast.objects.filter(product=o.product, month=o.month).exclude(pk=o.pk).exists():
        raise AppError('The item has a forecast for this month already.', 'month')
    if Decimal(o.qty or 0) < 0:
        raise AppError('The quantity is not negative.', 'qty')


def mps_check(o, request, old):
    if S.default_bom(o.product) is None:
        raise AppError(f'{o.product} has no bill of materials – the master schedule is for made items.', 'product')
    if Decimal(o.qty or 0) <= 0:
        raise AppError('Enter the quantity.', 'qty')
    fence = S.today() + __import__('datetime').timedelta(days=S.item_policy(o.product).planning_fence or 0)
    if old is not None and old.firm and o.firm and old.date < fence and (old.qty != o.qty or old.date != o.date) and not app.any(request, *MGR):
        raise AppError('A firm entry inside the planning fence is changed only by the production manager – unfirm it first.')


def run_extra(o, request):
    props = [{'item': str(x.product), 'what': x.get_kind_display(), 'qty': float(x.qty), 'need': float(x.need), 'start': d(x.start), 'due': d(x.due),
              'for': ', '.join(f"{p['ref']}" for p in (x.pegging or [])[:4]), 'status': x.get_status_display(), 'fence': 'Yes' if x.inside_fence else '',
              '_url': f'{PAGE}r/proposal/{x.pk}'} for x in o.proposals.select_related('product')]
    msgs = [{'what': x.get_kind_display(), 'text': x.text, 'date': d(x.date)} for x in o.messages.all()]
    out = {'tables': [tbl('Planned orders', [('item', 'Item', 'text'), ('what', 'Make / buy', 'text'), ('qty', 'Quantity', 'number'), ('need', 'Net requirement', 'number'),
                                             ('start', 'Start / order by', 'text'), ('due', 'Needed on', 'text'), ('for', 'For', 'text'), ('status', 'Status', 'text'),
                                             ('fence', 'Inside the fence', 'text')], props)]}
    if msgs:
        out['tables'].append(tbl('Messages', [('what', 'Message', 'text'), ('text', 'What to do', 'text'), ('date', 'Date', 'text')], msgs))
    return out


def a_run_convert(o, request, f):
    which = f.s('which') or 'firm'
    qs = o.proposals.filter(status='firm') if which == 'firm' else o.proposals.filter(status__in=('proposed', 'firm'))
    if not qs.exists():
        raise AppError('No planned order to turn into orders – firm them first (or choose every planned order).')
    made, req = run(lambda: S.convert(list(qs.select_related('product', 'run')), request.user))
    return {'message': f'{len(made)} production order(s) made' + (f'; purchase request {req.number} with {len(req.lines)} item(s)' if req else '') + '.'}


def a_run_again(o, request, f):
    return a_mrp(o, request, f)


def a_prop_firm(o, request, f):
    if f.has('qty') and f.s('qty'):
        o.qty = f.n('qty')   # v1.104.0 (checklist) not a number: a message
    if f.dt('due'):
        o.due = f.dt('due')
    o.status = 'firm'
    o.save(update_fields=['status', 'qty', 'due'])
    return {'message': f'Firm: {o.get_kind_display().lower()} {S.n(o.qty)} {o.product} for {d(o.due)} – kept by the next runs.'}


def a_prop_ignore(o, request, f):
    o.status = 'ignored'
    o.save(update_fields=['status'])
    return {'message': 'Ignored.'}


def a_prop_convert(o, request, f):
    made, req = run(lambda: S.convert([o], request.user))
    return {'message': f'Production order {made[0].number} made (draft).' if made else f'Purchase request {req.number} made.'}


def prop_extra(o, request):
    return {'tables': [tbl('For (pegging)', [('ref', 'Demand', 'text'), ('qty', 'Quantity', 'number'), ('date', 'Date', 'text')],
                           [{'ref': p['ref'], 'qty': p['qty'], 'date': d(__import__('datetime').date.fromisoformat(p['date']))} for p in o.pegging or []])]}


R(Reg('itemplan', ItemPlan, 'Planning policy', 'Planning policies', 'Planning', cols=('product', 'make_or_buy', 'lot_rule', 'safety_stock', 'lead_days', 'planning_fence'),
      form=('product', 'make_or_buy', 'lot_rule', 'fixed_qty', 'min_qty', 'max_qty', 'multiple', 'period_days', 'order_cost', 'holding_pct', 'annual_demand',
            'safety_stock', 'lead_days', 'demand_fence', 'planning_fence'), manage=PLAN, view=ALL, search=('product__name', 'product__number'),
      filters=('make_or_buy', 'lot_rule'), title='product', check=itemplan_check, extra=itemplan_extra, deletable=True, files=False,
      help='How MRP plans the item: make or buy, the lot size, the safety stock, the lead time and the time fences (without a policy: lot for lot, made when it has a bill).'))
R(Reg('forecast', Forecast, 'Forecast', 'Forecasts', 'Planning', cols=('product', 'month', 'qty', 'note'), form=('product', 'month', 'qty', 'note'), manage=PLAN, view=ALL,
      search=('product__name', 'product__number'), filters=('product',), title='product', check=forecast_check, deletable=True, files=False,
      help='The expected sales of an item in a month; the sales orders consume it (Manufacturing set-up), so only the rest is planned.'))
R(Reg('mps', MpsEntry, 'Master schedule entry', 'Master production schedule', 'Planning', cols=('product', 'date', 'qty', 'firm', 'note'),
      form=('product', 'date', 'qty', 'firm', 'note'), manage=PLAN, view=ALL, search=('product__name', 'product__number'), filters=('product', 'firm'), title='product',
      check=mps_check, deletable=True, files=False,
      help='What will be made of an end item and when: MRP plans its components from it and uses it instead of the forecast.'))
R(Reg('mrprun', MrpRun, 'MRP run', 'MRP runs', 'Planning', cols=('number', 'date', 'horizon', 'mode', 'items', 'status'), form=(), manage=PLAN, view=ALL, create='none',
      search=('number',), filters=('status', 'mode'), title='number', extra=run_extra, files=False,
      actions=[Act('convert', 'Make the orders', a_run_convert, lambda o, r: o.status == 'done' and app.any(r, *PLAN), style='primary',
                   fields=(('which', 'Planned orders', 'choice:firm=The firm ones|all=Every planned order', False),),
                   confirm='Draft production orders for what to make; one purchase request for what to buy.'),
               Act('again', 'Run MRP again', a_run_again, lambda o, r: app.any(r, *PLAN),
                   fields=(('mode', 'Run', 'choice:regen=Regenerative (every item)|net=Net change (items changed since the last run)', False),))],
      help='Each run plans every item (or, net change, the items changed since the run before); firm planned orders are kept by the next runs.'))
R(Reg('proposal', Proposal, 'Planned order', 'Planned orders', 'Planning', cols=('run', 'product', 'kind', 'qty', 'start', 'due', 'inside_fence', 'status', 'order_ref'),
      form=(), manage=PLAN, view=ALL, create='none', search=('product__name', 'product__number', 'run__number', 'order_ref'),
      filters=('status', 'kind', 'run', 'inside_fence'), title='product', subtitle='run', extra=prop_extra, files=False, info=('need', 'level', 'order_ref'),
      actions=[Act('firm', 'Firm', a_prop_firm, lambda o, r: o.status == 'proposed' and app.any(r, *PLAN), style='primary',
                   fields=(('qty', 'Quantity (empty: as planned)', 'decimal', False), ('due', 'Needed on (empty: as planned)', 'date', False))),
               Act('convert', 'Make the order', a_prop_convert, lambda o, r: o.status in ('proposed', 'firm') and app.any(r, *PLAN)),
               Act('ignore', 'Ignore', a_prop_ignore, lambda o, r: o.status in ('proposed', 'firm') and app.any(r, *PLAN), style='danger')],
      help='The planner workbench: firm, change, ignore or turn the planned orders into production orders and purchase requests.'))
R(Reg('mrpmsg', MrpMessage, 'MRP message', 'MRP messages', 'Planning', cols=('run', 'kind', 'product', 'text', 'date'), form=(), manage=PLAN, view=ALL, create='none',
      search=('text', 'ref', 'product__name'), filters=('kind', 'run'), title='kind', files=False,
      help='What to act on: expedite, reduce or cancel orders, start dates passed, inside the planning fence, below safety stock, over capacity.'))


def h_ctp(*, product_id, qty, on=None):
    """for Sales (available to promise): the date a made item can be delivered, when the feature is on"""
    if not S.features_on('ctp'):
        return None
    from ZeoMasters.models import Product
    p = Product.objects.filter(pk=product_id).first()
    return S.ctp(p, qty, on) if p is not None else None


app.hooks.update({'ctp': h_ctp})


# ------------------------------------------------------------------ dashboard, my work
def dashboard(request):
    t = today()
    qs = in_branches(ProductionOrder.objects.all(), request)
    open_ = qs.filter(status__in=OPEN)
    late = open_.filter(due_date__lt=t)
    drafts = qs.filter(status='draft')
    done = qs.filter(status='done')
    month = qs.filter(status__in=('done', 'closed'), movements__kind='output', movements__date__gte=t.replace(day=1)).distinct()
    var = sum((float(o.variance) for o in qs.filter(status='closed', movements__kind='close', movements__date__gte=t.replace(day=1)).distinct()), 0.0)
    wip = sum((float(S.wip(o)) for o in open_), 0.0) + sum((float(S.wip(o)) for o in done), 0.0)
    load = {}
    # v1.107.2 (QA 12/16) the load of the open orders shown (a branch's orders in a branch view): it was every branch's orders' load
    for op in OperationLine.objects.filter(order__in=open_, done=False).select_related('work_centre'):
        k = op.work_centre.code
        load[k] = load.get(k, 0) + float(op.planned_min - op.actual_min) / 60
    cards = []
    from zeo.appkit.engine import branch_ids as _bids
    by_branch = bool(getattr(request, '_zeo_dash_branch', None)) or _bids(request) is not None
    # v1.107.2 (QA 12/16) the MRP run plans the whole company: its cards are left out of a branch view (each branch showed the company's
    # 3 messages: 9 for 3 branches)
    if S.features_on('mrp') and not by_branch:   # v1.83.4.2 the planner workbench
        lr = MrpRun.objects.filter(status='done').order_by('-id').first()
        if lr is not None:
            cards = [{'label': 'Planned orders to act on', 'value': lr.proposals.filter(status__in=('proposed', 'firm')).count(), 'link': f'r/proposal?run={lr.pk}'},
                     {'label': 'MRP messages', 'value': lr.messages.count(), 'link': f'r/mrpmsg?run={lr.pk}', 'tone': 'bad' if lr.messages.exists() else 'ok'}]
    return {'cards': cards + [{'label': 'Orders in production', 'value': open_.count(), 'link': ids_link('order', open_)},
                      {'label': 'To release', 'value': drafts.count(), 'link': 'r/order?status=draft'},
                      {'label': 'Late', 'value': late.count(), 'tone': 'bad' if late.exists() else 'ok'},
                      {'label': 'Done, to close', 'value': done.count(), 'link': 'r/order?status=done'},
                      {'label': 'Work in progress', 'value': f'{wip:,.2f}'},
                      {'label': 'Orders finished this month', 'value': month.count()},
                      {'label': 'Variance this month', 'value': f'{var:,.2f}', 'tone': 'bad' if var > 0 else 'ok'}],
            'bars': [{'title': 'Open hours by work centre', 'items': [{'label': k, 'value': round(v, 1)} for k, v in sorted(load.items(), key=lambda x: -x[1])]}],
            'lists': [{'title': 'In production', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.product}', 'sub': f'due {d(o.due_date)}' if o.due_date else '',
                                                                          'badge': f'{S.n(o.done_qty)} / {S.n(o.qty)}'} for o in open_.select_related('product').order_by('due_date', 'pk')[:10]]},
                      {'title': 'To release', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.product}', 'badge': S.n(o.qty)}
                                                                        for o in drafts.select_related('product')[:10]]}]}


def my_work(request):
    out = []
    if app.any(request, *FLOOR):
        out.append({'title': 'In production', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.product}', 'badge': f'{S.n(o.done_qty)} / {S.n(o.qty)}'}
                                                                       for o in ProductionOrder.objects.filter(status__in=OPEN).select_related('product')[:30]]})
    if app.any(request, *MGR):
        out.append({'title': 'Done – to close', 'kind': 'order', 'rows': [{'id': o.pk, 'title': f'{o.number} {o.product}'}
                                                                        for o in ProductionOrder.objects.filter(status='done').select_related('product')[:30]]})
    return out


app.dashboard, app.my_work, app.daily = dashboard, my_work, S.daily

from zeo.appkit.features import Feature as _F   # noqa: E402

app.features = [
    _F('people', 'People on the shop floor (HR and Payroll)', 'Work centres', "Capacity less the operators' leave, holidays and weekends; clock on and off; the labour rate "
       "from the operators' payroll cost and the under / over absorption; piece rate and production incentive sent to payroll after approval.",
       regs=('timelog', 'piecerun'), fields={'workcentre': ('rate_from_payroll', 'piece_rate', 'target_per_hour', 'incentive_rate')}, settings=('piece_component',),
       in_use=lambda: TimeLog.objects.exclude(started_at=None).count() + PieceRun.objects.count() + WorkCentre.objects.filter(rate_from_payroll=True).count()),   # v1.93.0 (#166)
    _F('projects', 'Production for projects', 'Projects', "A production order for a project: its material issues, absorbed labour and variance carry the project dimension "
       'in Accounting; its work in progress shows in the project profitability.', fields={'order': ('project',)},
       in_use=lambda: ProductionOrder.objects.filter(project__isnull=False).count()),   # v1.93.0 (#165)
    _F('routing', 'Operations and work centres', 'Production', 'Operations on work centres in the bills; operation time absorbs labour, machine and overhead into the order.',
       regs=('bomop', 'workcentre'), in_use=lambda: BomOperation.objects.count()),
    _F('planning', 'Planning (what to make, what to buy)', 'Planning', 'Suggestions from the open sales orders and the reorder points; production orders and a purchase request in one step.',
       regs=('plan',), settings=('plan_days',), in_use=lambda: Plan.objects.count()),
    _F('from_sales', 'Make to order', 'Planning', 'A confirmed Sales order becomes production orders for what is not in stock.', fields={'order': ('source_ref',)},
       in_use=lambda: ProductionOrder.objects.filter(source='sales').count()),
    _F('scrap', 'Scrap and over-production', 'Production', 'Report scrapped quantities and allow a % more than ordered.', settings=('over_production',),
       in_use=lambda: ProductionOrder.objects.filter(scrap_qty__gt=0).count()),
    _F('versions', 'Bill versions', 'Production', 'Several versions of a bill; one is the default.', fields={'bom': ('version', 'valid_from', 'valid_to')},
       in_use=lambda: Bom.objects.exclude(version='').count()),
    # v1.83.4.1
    _F('phantoms', 'Phantom bills', 'Engineering', 'A sub-assembly that is not stocked: its components go straight into the parent order.', fields={'bom': ('kind',)},
       in_use=lambda: Bom.objects.filter(kind='phantom').count()),
    _F('co_products', 'Co-products, by-products and waste', 'Engineering', 'Several outputs of one batch: the joint cost split (sales value, weight, fixed %, standard), by-products at a fixed value or NRV, waste with its disposal cost.',
       regs=('bomoutput',), fields={'bom': ('cost_split', 'main_share', 'main_weight')}, in_use=lambda: BomOutput.objects.count()),
    _F('yield', 'Yield', 'Engineering', 'Expected batch and step yield (rolled throughput yield); the components and the cost are for the good units.',
       fields={'bom': ('yield_pct',), 'bomop': ('yield_pct',)}, in_use=lambda: Bom.objects.exclude(yield_pct=100).count() + BomOperation.objects.exclude(yield_pct=100).count()),
    _F('substitutes', 'Substitute components', 'Engineering', 'Alternatives of a component, used at release when it is short.', regs=('bomsub',),
       in_use=lambda: BomSubstitute.objects.count()),
    _F('potency', 'Potency', 'Engineering', 'Components measured by potency: the quantity follows the potency of the lot.', fields={'bomline': ('potency',)},
       in_use=lambda: BomLine.objects.filter(potency__gt=0).count()),
    _F('machines', 'Machines, downtime and OEE', 'Work centres', 'Machines of the work centres with their rate, the fixed asset and the maintenance asset; downtime (also from ZEO Maintenance); OEE.',
       regs=('machine', 'downtime'), fields={'bomop': ('machine',)}, in_use=lambda: Machine.objects.count()),
    _F('operators', 'Qualified operators', 'Work centres', 'The employees qualified at each work centre; a work centre can take qualified operators only.',
       regs=('operator',), fields={'workcentre': ('require_qualified',)}, in_use=lambda: OperatorSkill.objects.count()),
    _F('tools', 'Tools and moulds', 'Work centres', 'Tools, moulds, dies and fixtures of the operations with their life and maintenance in cycles.', regs=('tool',),
       fields={'bomop': ('tool', 'tool_cycles')}, settings=('tool_warn_pct',), in_use=lambda: Tool.objects.count()),
    # v1.83.4.2
    _F('mrp', 'MRP (material requirements planning)', 'Planning', 'Planning policies (lot sizes, safety stock, lead times, time fences), forecasts consumed by the orders, MRP runs – regenerative or net change – with planned orders, pegging and messages, the planner workbench.',
       regs=('itemplan', 'forecast', 'mrprun', 'proposal', 'mrpmsg'), settings=('consumption', 'consumption_days', 'mrp_horizon'), in_use=lambda: MrpRun.objects.count()),
    _F('mps', 'Master production schedule', 'Planning', 'What will be made of the end items and when; MRP plans their components from it.', regs=('mps',),
       in_use=lambda: MpsEntry.objects.count()),
    _F('schedule', 'Finite scheduling', 'Planning', 'The operations of the released orders scheduled in the working hours of their work centres, one after the other, by due date; the late orders.',
       settings=('day_start',), in_use=lambda: OperationLine.objects.exclude(sched_start=None).count()),
    _F('ctp', 'Capable to promise for Sales', 'Planning', 'On a sales order, a made item not in stock gets the date its production order, or its components and the free hours of its work centres, allow.',
       in_use=lambda: 0),
    _F('eco', 'Engineering changes', 'Engineering', 'Bills used by production orders are changed through an engineering change: draft version, approval, effective date.',
       regs=('eco',), in_use=lambda: EngineeringChange.objects.count()),
]
app.presets = {
    'assembly': ('Assembly', ('routing', 'from_sales', 'scrap')),
    'process': ('Process (food, chemicals)', ('planning', 'scrap', 'versions')),
    'all': ('Everything', tuple(f.key for f in app.features)),
}


# ------------------------------------------------------------------ v1.96.0 Manufacturing gaps: variances by type (#248), subcontracting (#250), rework and
# disassembly (#251), scrap reasons and decisions (#254), running hours and energy (#258), secret formulas (#259)
from . import gaps as G   # noqa: E402
from .models import MachineReading, ScrapReason, ScrapReport, SecretView, VARIANCE_TYPES   # noqa: E402

app.settings_fields = tuple(app.settings_fields) + ('variance_accounts', 'energy_rate')
_ro = app.regs['order']
_ro.form = tuple(_ro.form[:1]) + ('kind',) + tuple(_ro.form[1:])
_ro.filters = tuple(_ro.filters) + ('kind',)
_ro.info = tuple(_ro.info) + ('std_material', 'std_labour', 'std_overhead', 'std_subcontract', 'subcontract_cost', 'energy_cost', 'rework_of')
_mo_extra0 = _ro.extra


def mo_extra2(o, request):
    out = _mo_extra0(o, request) or {}
    if o.variances:
        lab = dict(VARIANCE_TYPES)
        out.setdefault('tables', []).append(tbl('Variances by type', [('type', 'Variance', 'text'), ('amount', 'Amount (unfavourable +)', 'number')],
                                                [{'type': lab.get(k, k), 'amount': float(v)} for k, v in o.variances.items()]))
    subs = [{'step': x.seq, 'operation': x.name, 'subcontractor': str(x.subcontractor), 'cost': float(x.subcontract_cost), 'po': x.po_number}
            for x in o.operations.exclude(subcontractor=None).select_related('subcontractor')]
    if subs:
        out.setdefault('tables', []).append(tbl('Subcontracted operations', [('step', 'Step', 'number'), ('operation', 'Operation', 'text'), ('subcontractor', 'Subcontractor', 'text'),
                                                                            ('cost', 'Cost per unit', 'number'), ('po', 'Purchase order', 'text')], subs))
    if o.bom_id and o.bom.secret and not G.can_see(o.bom, request.user):   # the formula of a secret bill stays hidden
        for t in out.get('tables', []):
            if 'aterial' in str(t.get('label', '')):
                for r in t.get('rows', []):
                    for k in list(r):
                        if k not in ('item', 'component', 'qty', 'planned', 'issued'):
                            r.pop(k, None)
    return out


_ro.extra = mo_extra2


def a_subcontract(o, request, f):
    made = run(lambda: G.subcontract_po(o, request.user))
    return {'message': 'Subcontract purchase orders: ' + ', '.join(f'{p.number} ({p.supplier})' for p in made) + ' – approve them in Purchase; '
            'issue the components to send them, report the output when the work comes back.'}


def a_take_apart(o, request, f):
    rows = run(lambda: G.disassemble(o, f.s('qty'), f.dt('date'), request.user))
    return {'message': 'Back into stock: ' + ', '.join(f'{S.n(r["qty"])} {r["product"]}' for r in rows) + '.'}


def a_scrap(o, request, f):
    sr = run(lambda: G.report_scrap(o, f.s('qty'), f.obj('reason', ScrapReason, True, 'Reason'), request.user, operator=None,
                                    machine=f.obj('machine', Machine, False, 'Machine') if f.has('machine') else None, note=f.s('note')))
    return {'message': f'{sr.number}: {S.n(sr.qty)} scrapped ({sr.reason}) – cost {sr.cost:,.2f}; decide what is done with it.', 'open': f'r/scrap/{sr.pk}'}


def a_rework(o, request, f):
    ro = run(lambda: G.make_rework(o.product, f.s('qty'), request.user, source=o, warehouse=o.warehouse))
    return {'message': 'Rework order made – release it.', 'open': f'r/order/{ro.pk}'}


_ro.actions = list(_ro.actions) + [
    Act('subcontract', 'Subcontract: purchase orders', a_subcontract, lambda o, r: o.status in OPEN and o.operations.exclude(subcontractor=None).filter(po_number='').exists()
        and app.any(r, *PLAN)),
    Act('take_apart', 'Take apart', a_take_apart, lambda o, r: o.kind == 'disassembly' and o.status in OPEN and app.any(r, *FLOOR), style='primary',
        fields=(('qty', 'Quantity taken apart', 'decimal', True), ('date', 'Date (empty: today)', 'date', False))),
    Act('scrap_report', 'Report scrap', a_scrap, lambda o, r: o.status in OPEN and app.any(r, *FLOOR),
        fields=(('qty', 'Quantity scrapped', 'decimal', True), ('reason', 'Reason', 'opt:scrap-reasons', True), ('machine', 'Machine', 'opt:machines', False),
                ('note', 'Note', 'text', False))),
    Act('rework', 'Rework order', a_rework, lambda o, r: o.kind == 'standard' and o.status in ('in_progress', 'done', 'closed') and app.any(r, *PLAN),
        fields=(('qty', 'Quantity to rework', 'decimal', True),))]
for _a in _ro.actions:   # a disassembly reports what is taken apart, not output
    if _a.name == 'produce':
        _w0 = _a.allowed
        _a.allowed = (lambda w: (lambda o, r: o.kind != 'disassembly' and w(o, r)))(_w0)

# subcontracted operations on the bill
_bop = app.regs['bomop']
_bop.form = tuple(_bop.form) + ('subcontractor', 'subcontract_cost')
_bop.cols = tuple(_bop.cols) + ('subcontractor',)
app.hooks.update({'subcontract_billed': G.h_subcontract_billed})

# scrap with its reason and decision
app.option('scrap-reasons', lambda: ScrapReason.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), ScrapReason)


def _partners():
    from ZeoMasters.models import Partner
    return Partner.objects.exclude(status='archived')


app.option('partners', _partners, lambda x: str(x), ('name', 'number'))
R(Reg('scrapreason', ScrapReason, 'Scrap reason', 'Scrap reasons', 'Setup', cols=('code', 'name', 'category', 'is_active'), form=('code', 'name', 'category', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('category', 'is_active'), title='code', subtitle='name', files=False,
      help='Why things are scrapped (material, machine, method, operator, measurement) – the Pareto of the cost of poor quality reads them.'))


def sr_defaults(o, request):
    o.created_by = o.created_by or request.user
    if not o.date:
        o.date = today()
    if not o.number:
        o.number = app.next_number('scrap', 'SCR', on=o)


def sr_saver(o, request, creating, old):
    o.save()
    if not o.cost:
        o.cost = G.scrap_cost(o)
        o.save(update_fields=['cost'])
    return o


def a_decide(o, request, f):
    from ZeoMasters.models import Partner, Product
    tgt = Product.objects.filter(pk=f.i('target')).first() if f.has('target') and f.s('target') else None
    sup = Partner.objects.filter(pk=f.i('supplier')).first() if f.has('supplier') and f.s('supplier') else None
    run(lambda: G.decide(o, f.s('decision'), request.user, target=tgt, value=f.s('value') or None, supplier=sup))
    return {'message': o.result}


R(Reg('scrap', ScrapReport, 'Scrap report', 'Scrap', 'Production', cols=('number', 'date', 'order', 'product', 'qty', 'reason', 'decision', 'cost', 'recovered', 'status'),
      form=('order', 'product', 'qty', 'date', 'reason', 'operator', 'machine', 'in_stock', 'note'), manage=MGR, view=ALL, create=FLOOR,
      search=('number', 'product__name', 'order__number'), filters=('status', 'reason', 'decision'), title='number', subtitle='product',
      defaults=sr_defaults, saver=sr_saver, edit_when=lambda o: o.status == 'open', info=('cost', 'recovered', 'result', 'target', 'supplier'), files=True,
      actions=[Act('decide', 'Decide', a_decide, lambda o, r: o.status == 'open' and app.any(r, *PLAN), style='primary',
                   fields=(('decision', 'Decision', 'choice:write_off=Write off|scrap_item=Into a scrap item (realisable value)|rework=Rework order|'
                                                    'return=Return to the supplier|regrade=Re-grade to a lower item', True),
                           ('target', 'Scrap / lower-grade item', 'opt:items', False), ('value', 'Value per unit (empty: its sale price)', 'decimal', False),
                           ('supplier', 'Supplier (return)', 'opt:partners', False)))],
      help='Scrap with its reason, operator and machine; then the decision: written off, into a scrap item at its realisable value (sold through Sales), '
           'a rework order, back to the supplier, or re-graded to a lower item. Reports › Scrap by reason (Pareto, cost of poor quality).'))

# running hours and energy
_mc = app.regs['machine']
_mc.form = tuple(_mc.form) + ('service_every_hours', 'serviced_at_hours')
_mc.children = tuple(getattr(_mc, 'children', ()) or ()) + (('Meter readings', 'reading', 'machine'),)
_mc_extra0 = _mc.extra


def mc_extra2(o, request):
    out = (_mc_extra0(o, request) if _mc_extra0 else None) or {}
    st = G.machine_state(o)
    out.setdefault('totals', {}).update({'running_hours': float(st['hours']), 'energy_kwh': float(st['kwh'])})
    if st['service_in'] is not None:
        out['totals']['hours_to_service'] = float(st['service_in'])
    if st['service_due']:
        out.setdefault('warnings', []).append(f'Service due: {o.service_every_hours} running hours since the last service at {o.serviced_at_hours}.')
    return out


def a_energy(o, request, f):
    kwh, cost, rows = run(lambda: G.energy_period(o, f.dt('from'), f.dt('to'), request.user))
    return {'message': f'{kwh} kWh = {cost:,.2f} spread over ' + ', '.join(f'{n} {v:,.2f}' for n, v in rows) + '.'}


def a_serviced(o, request, f):
    st = G.machine_state(o)
    o.serviced_at_hours = st['hours']
    o.save(update_fields=['serviced_at_hours'])
    return {'message': f'Serviced at {st["hours"]} running hours.'}


_mc.extra = mc_extra2
_mc.actions = list(getattr(_mc, 'actions', []) or []) + [
    Act('energy', 'Energy into the orders', a_energy, lambda o, r: app.any(r, *MGR), fields=(('from', 'From (reading date)', 'date', True), ('to', 'To (reading date)', 'date', True))),
    Act('serviced', 'Serviced now', a_serviced, lambda o, r: bool(o.service_every_hours) and app.any(r, *MGR))]


def rd_check(o, request, old):
    run(lambda: G.reading_check(o))


R(Reg('reading', MachineReading, 'Meter reading', 'Meter readings', 'Setup', cols=('machine', 'date', 'hours', 'kwh', 'note'), form=('machine', 'date', 'hours', 'kwh', 'note'),
      manage=MGR, view=ALL, create=FLOOR, child_of='machine', search=('machine__code',), filters=('machine',), title='machine', check=rd_check, files=False, deletable=True,
      help='The running-hours and energy meters of a machine: the service is due every so many hours; the energy between two readings is spread over the orders that ran on it.'))

# secret formulas: the components, outputs, substitutes and operations of a secret bill only for the people named
_bom = app.regs['bom']
_bom.form = tuple(_bom.form) + ('secret', 'secret_users', 'secret_codes')
_bom_extra0 = _bom.extra


def bom_extra2(o, request):
    if not G.can_see(o, request.user):
        return {'warnings': ['A secret formula – only the people named see its components, quantities and cost.']}
    G.log_view(o, request.user, 'opened the bill')
    return _bom_extra0(o, request)


_bom.extra = bom_extra2


def _hide_secret(field):
    def fn(qs, request):
        hid = G.hidden_boms(getattr(request, 'user', None))
        return qs.exclude(**{field + '__in': hid}) if hid else qs
    return fn


for _k, _f in (('bomline', 'bom'), ('bomop', 'bom'), ('bomoutput', 'bom'), ('bomsub', 'line__bom')):
    _r = app.regs[_k]
    _old = _r.scope_fn
    _new = _hide_secret(_f)
    _r.scope_fn = (lambda a, b: (lambda qs, rq: b(a(qs, rq) if a else qs, rq)))(_old, _new)


# v1.107.2 (security test on 1.107.1): a production manager NOT named on a secret formula could add himself to the people named,
# switch "secret" off or add / change its lines – and then read the formula. Changes to a secret bill and to its components,
# operations, outputs, substitutes and engineering changes are for the people named only (and the system administrator).
SECRET_ONLY = 'A secret formula – only the people named on it can change it or its components.'


def _bom_of(kind, o):
    try:
        if kind == 'bom':
            return o
        if kind == 'bomsub':
            return o.line.bom if o.line_id else None
        return o.bom if getattr(o, 'bom_id', None) else None
    except Exception:   # noqa: BLE001
        return None


def _secret_guard(kind, check):
    def fn(o, request, old):
        u = getattr(request, 'user', None)
        for b in (_bom_of(kind, old) if old is not None else None, _bom_of(kind, o)):
            if b is not None and b.pk:
                cur = Bom.objects.filter(pk=b.pk).first()   # the stored bill: "secret" as it is now, not as sent
                if cur is not None and cur.secret and not G.can_see(cur, u):
                    raise AppError(SECRET_ONLY)
        if check:
            return check(o, request, old)
    return fn


for _k in ('bom', 'bomline', 'bomop', 'bomoutput', 'bomsub', 'eco'):
    if _k in app.regs:
        app.regs[_k].check = _secret_guard(_k, app.regs[_k].check)
R(Reg('secretview', SecretView, 'Secret formula opened', 'Secret formulas opened', 'Setup', cols=('at', 'bom', 'user', 'what'), form=(), manage=MGR, view=MGR, create='none',
      search=('bom__code',), filters=('bom',), title='bom', files=False, help='Every opening of a secret formula by the people allowed.'))

app.features += [
    _F('variance_types', 'Variances by type', 'Costing', 'At closing the production variance is split into material price, usage, mix, labour and machine '
       'efficiency, overhead, subcontract, scrap and yield – each on its own GL account (set-up).', settings=('variance_accounts',),
       in_use=lambda: ProductionOrder.objects.exclude(variances={}).count()),
    _F('subcontracting', 'Subcontracting', 'Production', 'Operations done by a subcontractor: the subcontract purchase order from the production order, '
       'its bill into the order cost.', fields={'bomop': ('subcontractor', 'subcontract_cost')}, in_use=lambda: BomOperation.objects.exclude(subcontractor=None).count()),
    _F('rework', 'Rework and disassembly orders', 'Production', 'Rework orders (from an order or a scrap decision) and disassembly orders that take an item '
       'back into its components with the cost shared.', fields={'order': ('kind', 'rework_of')}, in_use=lambda: ProductionOrder.objects.exclude(kind='standard').count()),
    _F('scrap_reasons', 'Scrap reasons and decisions', 'Quality', 'Scrap with its reason, operator and machine and a decision; the Pareto and the cost of poor quality.',
       regs=('scrapreason', 'scrap'), in_use=lambda: ScrapReport.objects.count()),
    _F('meters', 'Running hours and energy', 'Work centres', 'Running-hours and energy meters per machine; service due by hours; the energy cost into the orders.',
       regs=('reading',), fields={'machine': ('service_every_hours', 'serviced_at_hours')}, settings=('energy_rate',), in_use=lambda: MachineReading.objects.count()),
    _F('secret', 'Secret formulas', 'Engineering', 'A bill marked secret: only the people named see its components, quantities and cost; every opening is logged.',
       regs=('secretview',), fields={'bom': ('secret', 'secret_users', 'secret_codes')}, in_use=lambda: Bom.objects.filter(secret=True).count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

# ------------------------------------------------------------------ v1.96.0 part 2: steps (#249), routing and variants (#252), quality (#253), yield (#255),
# planning (#256), industry packs (#257)
from . import gaps2 as G2   # noqa: E402
from .models import Inspection, InspectionPlan, LossCategory, LossRecord, MrpRun as _MrpRun, Nonconformance, PlanVersion, RetainedSample, YieldReason   # noqa: E402

app.settings_fields = tuple(app.settings_fields) + ('pick_steps', 'output_steps', 'line_bin', 'output_bin')
_ro.info = tuple(_ro.info) + ('picked', 'to_put_away', 'output_weight', 'yield_hold', 'yield_reason', 'yield_note')
_bop.form = tuple(_bop.form) + ('queue_min', 'move_min', 'crew_size', 'overlap_pct', 'parallel', 'alt_work_centre')
_bln = app.regs['bomline']
_bln.form = tuple(_bln.form) + ('only_if', 'match_variant', 'loss_category')
_bom.form = tuple(_bom.form) + ('yield_tolerance',)
_mo_extra1 = _ro.extra


def mo_extra3(o, request):
    out = _mo_extra1(o, request) or {}
    a = G2.actual_yield(o)
    if a is not None:
        out.setdefault('totals', {}).update({'expected_yield_pct': float(G2.expected_yield(o)), 'actual_yield_pct': float(a)})
    if o.yield_hold:
        out.setdefault('warnings', []).append(f'Yield {a} % is below the tolerance of the bill – review it (reason) before closing.')
    if o.operations.exists():
        out.setdefault('totals', {})['lead_minutes'] = float(G2.lead_minutes(o))
    ls = [{'category': str(x.category), 'qty': float(x.qty), 'date': x.date.isoformat(), 'note': x.note} for x in o.losses.select_related('category')]
    if ls:
        out.setdefault('tables', []).append(tbl('Process losses', [('category', 'Loss', 'text'), ('qty', 'Quantity', 'number'), ('date', 'Date', 'date'), ('note', 'Note', 'text')], ls))
    if S.settings().pick_steps == '2' and o.status in OPEN:
        pl = G2.pick_list(o, request.user)
        if pl:
            out.setdefault('tables', []).append(tbl('To pick to the line', [('item', 'Item', 'text'), ('qty', 'Quantity', 'number'), ('unit', 'Unit', 'text')], pl))
    return out


_ro.extra = mo_extra3


def a_pick(o, request, f):
    no, rows = run(lambda: G2.pick(o, request.user))
    return {'message': f'{no}: {len(rows)} component(s) picked to the line bin {S.settings().line_bin}.'}


def a_put_away(o, request, f):
    no = run(lambda: G2.put_away(o, f.s('qty') or None, f.s('bin') or '', request.user))
    return {'message': f'{no}: put away – {S.n(o.to_put_away)} still waiting.'}


def a_loss(o, request, f):
    run(lambda: G2.record_loss(o, f.obj('category', LossCategory, True, 'Loss'), f.s('qty'), f.s('note')))
    return {'message': 'Loss recorded.' + (' The order is held: the yield is below the tolerance.' if o.yield_hold else '')}


def a_review_yield(o, request, f):
    run(lambda: G2.review_yield(o, f.obj('reason', YieldReason, True, 'Reason'), f.s('note'), request.user))
    return {'message': 'Yield reviewed – the order can be closed.'}


def a_inspect(o, request, f):
    plan = f.obj('plan', InspectionPlan, True, 'Inspection plan')
    ins = run(lambda: G2.start_inspection(plan, o.product, o.done_qty or o.qty, order=o, lot=f.s('lot') or o.number, reference=o.number, user=request.user))
    return {'message': f'{ins.number}: sample {S.n(ins.sample)} – record the results.', 'open': f'r/inspection/{ins.pk}'}


def a_measure(o, request, f):
    w = run(lambda: S.produce(o, f.s('qty') or 0, 0, f.dt('date'), request.user, weight=f.s('weight')))
    return {'message': f'Output reported: {S.n(o.done_qty)} made, weight {S.n(o.output_weight)} kg; {w:,.2f} to stock.'}


_ro.actions = list(_ro.actions) + [
    Act('pick', 'Pick to the line', a_pick, lambda o, r: o.status in OPEN and S.settings().pick_steps == '2' and app.any(r, *FLOOR)),
    Act('put_away', 'Put away', a_put_away, lambda o, r: o.to_put_away > 0 and app.any(r, *FLOOR),
        fields=(('qty', 'Quantity (empty: all waiting)', 'decimal', False), ('bin', 'To bin (code; empty: its put-away rule)', 'text', False))),
    Act('loss', 'Record a loss', a_loss, lambda o, r: o.status in OPEN + ('done',) and app.any(r, *FLOOR),
        fields=(('category', 'Loss', 'opt:loss-categories', True), ('qty', 'Quantity lost', 'decimal', True), ('note', 'Note', 'text', False))),
    Act('review_yield', 'Review the yield', a_review_yield, lambda o, r: o.yield_hold and app.any(r, *MGR), style='primary',
        fields=(('reason', 'Reason', 'opt:yield-reasons', True), ('note', 'Note', 'text', False))),
    Act('inspect', 'Inspect', a_inspect, lambda o, r: o.status in OPEN + ('done',) and app.any(r, *FLOOR),
        fields=(('plan', 'Inspection plan', 'opt:inspection-plans', True), ('lot', 'Lot (empty: the order number)', 'text', False))),
    Act('catch_weight', 'Report output with weight', a_measure, lambda o, r: o.status in OPEN and o.kind == 'standard' and app.any(r, *FLOOR),
        fields=(('qty', 'Quantity made', 'decimal', True), ('weight', 'Weight made (kg)', 'decimal', True), ('date', 'Date (empty: today)', 'date', False)))]
for _a in _ro.actions:   # an order held for its yield is reviewed before it is closed
    if _a.name == 'close':
        _w1 = _a.allowed
        _a.allowed = (lambda w: (lambda o, r: not o.yield_hold and w(o, r)))(_w1)

# yield control
app.option('loss-categories', lambda: LossCategory.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), LossCategory)
app.option('yield-reasons', lambda: YieldReason.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), YieldReason)
R(Reg('losscat', LossCategory, 'Loss category', 'Loss categories', 'Setup', cols=('code', 'name', 'expected_pct', 'is_active'), form=('code', 'name', 'expected_pct', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active',), title='code', subtitle='name', files=False,
      help='Process losses with their expected % (evaporation, trimming, spillage …) recorded on the batches.'))
R(Reg('yieldreason', YieldReason, 'Yield reason', 'Yield reasons', 'Setup', cols=('code', 'name', 'is_active'), form=('code', 'name', 'is_active'), manage=MGR, view=ALL,
      search=('code', 'name'), filters=('is_active',), title='code', subtitle='name', files=False, help='Why a batch yielded less than expected – given when its hold is reviewed.'))
R(Reg('loss', LossRecord, 'Process loss', 'Process losses', 'Production', cols=('order', 'category', 'qty', 'date', 'note'), form=(), manage=MGR, view=ALL, create='none',
      search=('order__number',), filters=('category',), title='order', files=False, help='The losses recorded on the batches (Production order › Record a loss).'))

# quality
app.option('inspection-plans', lambda: InspectionPlan.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), InspectionPlan)
R(Reg('qplan', InspectionPlan, 'Inspection plan', 'Inspection plans', 'Quality', cols=('code', 'name', 'stage', 'product', 'category', 'sampling', 'sample', 'is_active'),
      form=('code', 'name', 'stage', 'product', 'category', 'sampling', 'sample', 'characteristics', 'hold_on_fail', 'is_active'), manage=MGR, view=ALL,
      search=('code', 'name'), filters=('stage', 'is_active'), title='code', subtitle='name', files=True,
      help='What is checked at receipt, in process or at the end: the characteristics with their limits and the sampling. A failed lot is held (quarantine).'))


def ins_defaults(o, request):
    o.inspector = o.inspector or request.user
    o.date = o.date or today()
    if not o.number:
        o.number = app.next_number('inspection', 'QI', on=o)
    if o.plan_id and not o.sample:
        o.sample = G2.sample_size(o.plan, o.qty)


def a_results(o, request, f):
    import json
    try:
        res = json.loads(f.s('results') or '[]')
        # v1.106.8 fix (field check): a number or a plain word that is valid JSON ("1", "true") was a server error
        if not isinstance(res, list) or not all(isinstance(x, dict) for x in res):
            raise ValueError
    except ValueError:
        raise AppError('The results are not valid – [{"name": "Length", "value": 100.2}, {"name": "Finish", "ok": true}].', 'results')
    ins, ncr = run(lambda: G2.record_results(o, res, request.user))
    if ncr is not None:
        return {'message': f'Failed – {ncr.number} opened' + (' and the lot is held.' if o.plan.hold_on_fail and o.lot else '.'), 'open': f'r/ncr/{ncr.pk}'}
    return {'message': 'Passed.' + (' The lot is released.' if o.lot else '')}


def ins_extra(o, request):
    rows = [{'name': c.get('name'), 'limits': ' – '.join(str(c.get(k)) for k in ('min', 'max') if c.get(k) not in (None, '')) or ('check' if c.get('kind') == 'check' else ''),
             'unit': c.get('unit', '')} for c in (o.plan.characteristics or []) if isinstance(c, dict)]
    out = {'tables': [tbl('Characteristics', [('name', 'Characteristic', 'text'), ('limits', 'Limits', 'text'), ('unit', 'Unit', 'text')], rows)]}
    if o.results:
        out['tables'].append(tbl('Results', [('name', 'Characteristic', 'text'), ('value', 'Value', 'number'), ('ok', 'Within limits', 'text')],
                                 [{'name': r.get('name'), 'value': r.get('value'), 'ok': 'yes' if r.get('ok') else 'no'} for r in o.results]))
    return out


R(Reg('inspection', Inspection, 'Inspection', 'Inspections', 'Quality', cols=('number', 'date', 'plan', 'product', 'lot', 'qty', 'sample', 'result'),
      form=('plan', 'product', 'order', 'lot', 'reference', 'qty', 'note'), manage=MGR, view=ALL, create=FLOOR, search=('number', 'lot', 'product__name', 'reference'),
      filters=('result', 'plan'), title='number', subtitle='product', defaults=ins_defaults, edit_when=lambda o: o.result == 'open', info=('sample', 'results', 'inspector'),
      extra=ins_extra, files=True,
      actions=[Act('results', 'Record the results', a_results, lambda o, r: o.result == 'open' and app.any(r, *FLOOR), style='primary',
                   fields=(('results', 'Results (JSON: [{"name": "Length", "value": 100.2}, {"name": "Finish", "ok": true}])', 'textarea', True),))],
      help='An inspection of a lot by its plan: the sample, the results against the limits – pass releases the lot, fail holds it and opens a non-conformance.'))


def ncr_defaults(o, request):
    o.created_by = o.created_by or request.user
    o.date = o.date or today()
    if not o.number:
        o.number = app.next_number('ncr', 'NCR', on=o)


def ncr_saver(o, request, creating, old):
    G2.ncr_progress(o)
    o.save()
    if o.severity in ('major', 'critical') and not o.hse_ref:
        G2.to_hse(o, request.user)
    return o


def a_ncr_close(o, request, f):
    run(lambda: G2.close_ncr(o))
    return {'message': f'{o.number} closed.'}


def a_ncr_hse(o, request, f):
    ref = G2.to_hse(o, request.user)
    return {'message': f'Recorded in ZEO HSE as {ref}.' if ref else 'ZEO HSE is not installed.'}


R(Reg('ncr', Nonconformance, 'Non-conformance', 'Non-conformances', 'Quality', cols=('number', 'date', 'source', 'product', 'lot', 'severity', 'disposition', 'hse_ref', 'status'),
      form=('source', 'product', 'order', 'lot', 'severity', 'description', 'disposition', 'root_cause', 'actions'), manage=MGR, view=ALL, create=FLOOR,
      search=('number', 'lot', 'product__name'), filters=('status', 'severity', 'source'), title='number', subtitle='product', defaults=ncr_defaults, saver=ncr_saver,
      edit_when=lambda o: o.status != 'closed', info=('inspection', 'hse_ref', 'created_by'), files=True,
      actions=[Act('close', 'Close', a_ncr_close, lambda o, r: o.status != 'closed' and app.any(r, *MGR), style='primary'),
               Act('hse', 'Record in HSE', a_ncr_hse, lambda o, r: not o.hse_ref and app.any(r, *MGR))],
      help='A non-conformance with its disposition, root cause and corrective / preventive actions (CAPA). Major and critical ones are also recorded in ZEO HSE as incidents.'))


def rs_defaults(o, request):
    o.taken_on = o.taken_on or today()
    if not o.keep_until:
        from datetime import timedelta as _td
        o.keep_until = o.taken_on + _td(days=365)


R(Reg('sample', RetainedSample, 'Retained sample', 'Retained samples', 'Quality', cols=('product', 'lot', 'order', 'qty', 'location', 'taken_on', 'keep_until', 'status'),
      form=('product', 'order', 'lot', 'qty', 'location', 'taken_on', 'keep_until', 'status', 'note'), manage=MGR, view=ALL, create=FLOOR,
      search=('lot', 'product__name'), filters=('status',), title='lot', subtitle='product', defaults=rs_defaults, files=False, deletable=True,
      help='Samples of the batches kept for later checks until a date (Reports › Retained samples due).'))

# what-if versions of the plan, the statistical forecast
_rr = app.regs['mrprun']


def a_whatif(o, request, f):
    v = G2.version_from_run(o, f.s('name') or f'What-if of {o.number}', request.user)
    return {'message': f'What-if version {v.name} made – change its quantities and compare.', 'open': f'r/planversion/{v.pk}'}


_rr.actions = list(_rr.actions) + [Act('whatif', 'What-if copy', a_whatif, lambda o, r: app.any(r, *PLAN), fields=(('name', 'Name', 'text', False),))]


def pv_extra(o, request):
    rows = G2.compare_version(o)
    return {'tables': [tbl('What-if against the live plan', [('item', 'Item', 'text'), ('kind', 'Make / buy', 'text'), ('live', 'Live', 'number'),
                                                            ('what_if', 'What-if', 'number'), ('difference', 'Difference', 'number')], rows)]}


R(Reg('planversion', PlanVersion, 'What-if plan', 'What-if plans', 'Planning', cols=('name', 'run', 'created_by', 'created_at'), form=('name', 'rows', 'note'), manage=PLAN, view=ALL,
      create='none', search=('name',), filters=('run',), title='name', extra=pv_extra, files=False, deletable=True,
      help='A copy of the planned orders of an MRP run to change (quantities, dates) and compare with the live plan before acting.'))


def a_stat_forecast(o, request, f):
    rows = run(lambda: G2.stat_forecast(o.product, months_ahead=f.i('months') or 3))
    n_ = G2.approve_forecast(o.product, rows, request.user)
    return {'message': f'{n_} month(s) forecast for {o.product}: ' + ', '.join(f'{r["month"]:%m/%Y} {S.n(r["qty"])}' for r in rows) + '.'}


_rf = app.regs['forecast']
_rf.actions = list(getattr(_rf, 'actions', []) or []) + [
    Act('statistical', 'Statistical forecast for this item', a_stat_forecast, lambda o, r: app.any(r, *PLAN), fields=(('months', 'Months ahead (default 3)', 'int', False),),
        confirm='The next months from the sales history (level, trend and season) replace the forecast of those months.')]


def a_mat_schedule(o, request, f):
    k, late, waiting = run(lambda: G2.schedule_material_aware(request.user))
    return {'message': f'{k} operation(s) scheduled from the day their components are there.' + (f' Late: {", ".join(x.number for x, _ in late[:5])}.' if late else '')
            + (f' Waiting for material (not covered by stock or purchase orders): {", ".join(x.number for x in waiting[:5])}.' if waiting else '')}


def a_ops(o, request, f):
    n_ = G2.ensure_operation_types(request.user)
    return {'message': f'{n_} manufacturing operation type(s) made in the warehouses.'}


def a_pack(o, request, f):
    n_ = run(lambda: G2.install_pack(f.s('pack')))
    return {'message': f'{G2.INDUSTRY[f.s("pack")]["label"]}: {n_} reason(s), loss categories and inspection plans added.'}


_ro.actions = list(_ro.actions) + [
    Act('schedule_material', 'Schedule with materials', a_mat_schedule, lambda o, r: app.any(r, *PLAN) and S.features_on('schedule')),
    Act('operation_types', 'Make the operation types', a_ops, lambda o, r: app.any(r, *MGR) and S.inventory_on()),
    Act('industry_pack', 'Industry pack', a_pack, lambda o, r: app.any(r, *MGR),
        fields=(('pack', 'Industry', 'choice:' + '|'.join(f'{k}={v["label"]}' for k, v in G2.INDUSTRY.items()), True),))]

app.features += [
    _F('steps', 'Picking and put-away steps', 'Warehouse', 'Components picked to the production line bin before they are used, output into a receiving bin and '
       'put away; the manufacturing operation types in the warehouses.', settings=('pick_steps', 'output_steps', 'line_bin', 'output_bin'),
       in_use=lambda: ProductionOrder.objects.filter(picked=True).count()),
    _F('routing_plus', 'Routing details and bills by variant', 'Engineering', 'Queue and move times, crew, overlapping and parallel steps, an alternative work centre; '
       'one bill for every variant with lines only for some of them.', fields={'bomop': ('queue_min', 'move_min', 'crew_size', 'overlap_pct', 'parallel', 'alt_work_centre'),
                                                                            'bomline': ('only_if', 'match_variant')},
       in_use=lambda: BomOperation.objects.exclude(queue_min=0).count()),
    _F('quality', 'Quality management', 'Quality', 'Inspection plans, inspections that hold failed lots, non-conformances with CAPA (serious ones in HSE), retained samples.',
       regs=('qplan', 'inspection', 'ncr', 'sample'), in_use=lambda: Inspection.objects.count()),
    _F('yield', 'Yield control', 'Quality', 'Loss categories, a hold when a batch yields below the tolerance with a reviewed reason, SPC of the yields, yield by lot, catch weight.',
       regs=('losscat', 'yieldreason', 'loss'), fields={'bom': ('yield_tolerance',)}, in_use=lambda: LossRecord.objects.count()),
    _F('planning_plus', 'Advanced planning', 'Planning', 'A statistical forecast from the sales history, scheduling from the day the materials are there, what-if plans '
       'and the forecast accuracy.', regs=('planversion',), in_use=lambda: PlanVersion.objects.count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
# ------------------------------------------------------------------ v1.96.0 international options (#260 – #262)
from datetime import timedelta   # noqa: E402

from django.utils import timezone   # noqa: E402

from . import intl as MI   # noqa: E402
from .models import (ActivityPool, ActivityUse, BatchEntry, BatchRecord, DdmrpBuffer, EtoJob, ItemRevision, KanbanLoop, KanbanSignal, MachineSignal,   # noqa: E402
                     SubstanceDeclaration)


def a_aps(o, request, f):
    wc = o.operations.first().work_centre if o.operations.exists() else None
    if wc is None:
        raise AppError('The order has no operations.')
    orders = list(ProductionOrder.objects.filter(status__in=('released', 'in_progress'), operations__work_centre=wc).distinct().select_related('product'))
    seq, b, a, late = MI.sequence(orders, (f.i('changeover') or 30))
    return {'message': f'{wc}: {" → ".join(x.number for x in seq[:12])}{" …" if len(seq) > 12 else ""} – changeovers {b} → {a}'
                       + (f'; late: {", ".join(x.number for x in late[:5])}' if late else '; none late.')}


_ro.actions = list(_ro.actions) + [
    Act('aps', 'Optimise the sequence (APS)', a_aps, lambda o, r: o.status in OPEN and app.any(r, *PLAN), fields=(('changeover', 'Changeover minutes', 'int', False),))]


def buf_extra(o, request):
    try:
        nf = MI.net_flow(o)
    except Exception:   # noqa: BLE001
        return {}
    return {'totals': {'net_flow': nf['net_flow'], 'top_of_red': nf['top_red'], 'top_of_yellow': nf['top_yellow'], 'top_of_green': nf['top_green'],
                       'to_order': nf['order']},
            **({'warnings': [f'{nf["colour"].capitalize()} zone – order {nf["order"]:g}.']} if nf['colour'] in ('red', 'yellow') else {})}


R(Reg('buffer', DdmrpBuffer, 'DDMRP buffer', 'DDMRP buffers', 'Planning', cols=('product', 'warehouse', 'adu', 'dlt', 'lt_factor', 'var_factor', 'is_active'),
      form=('product', 'warehouse', 'adu', 'dlt', 'lt_factor', 'var_factor', 'moq', 'order_cycle', 'is_active'), manage=PLAN, view=ALL, search=('product__name',),
      filters=('warehouse', 'is_active'), title='product', extra=buf_extra, files=False, deletable=True,
      help='Demand-driven buffers: red, yellow and green zones from the average daily usage and the decoupled lead time; the net flow position '
           '(on hand + on order − qualified demand) says when and how much to order.'))


def a_kanban(o, request, f):
    sg = run(lambda: MI.kanban_signal(o, (f.i('cards') or 1), request.user))
    return {'message': f'{sg.qty:g} ordered ({sg.document}); {o.cards - o.empty} full card(s) left.'}


def a_kanban_back(o, request, f):
    sg = o.signals.filter(status='open').order_by('at').first()
    if sg is None:
        raise AppError('No card is out.')
    MI.kanban_filled(sg)
    return {'message': 'A card is back full.'}


R(Reg('kanban', KanbanLoop, 'Kanban loop', 'Kanban loops', 'Planning', cols=('product', 'warehouse', 'container_qty', 'cards', 'empty', 'source', 'is_active'),
      form=('product', 'warehouse', 'container_qty', 'cards', 'source', 'supplier', 'from_warehouse', 'is_active'), manage=PLAN, view=ALL, search=('product__name',),
      filters=('source', 'is_active'), title='product', files=False, info=('empty',),
      actions=[Act('signal', 'Card empty – reorder', a_kanban, lambda o, r: o.is_active and app.any(r, *FLOOR), style='primary', fields=(('cards', 'Cards', 'int', False),)),
               Act('back', 'Card back full', a_kanban_back, lambda o, r: o.empty > 0 and app.any(r, *FLOOR))],
      help='Kanban: a card of a container quantity; an empty card makes the production order, the purchase order or the transfer at once.'))


def a_drp(o, request, f):
    from ZeoInventory.models import Warehouse
    central = Warehouse.objects.filter(code=f.s('central')).first()
    if central is None:
        raise AppError('Name the central warehouse (code).', 'central')
    plants = list(Warehouse.objects.filter(is_active=True).exclude(pk=central.pk))
    rows = MI.drp(o.product, plants, central, (f.i('days') or 30))
    return {'message': '; '.join(f'{r["warehouse"]}: need {r["need"]:g}, has {r["on_hand"]:g}, send {r["transfer"]:g}' for r in rows) or 'No other warehouse.'}


_rip = app.regs['itemplan']
_rip.actions = list(getattr(_rip, 'actions', []) or []) + [
    Act('drp', 'Multi-plant supply plan', a_drp, lambda o, r: app.any(r, *PLAN), fields=(('central', 'Central warehouse (code)', 'text', True), ('days', 'Horizon (days)', 'int', False)))]


def a_iot_key(o, request, f):
    import hashlib
    import secrets
    key = secrets.token_urlsafe(24)
    st = S.settings()
    st.iot_key_hash = hashlib.sha256(key.encode()).hexdigest()
    st.save(update_fields=['iot_key_hash'])
    return {'message': f'The machine data key (shown once): {key} – the gateway posts to /zeo-manufacturing/api/iot/<machine code>/ with the header X-ZEO-Key.'}


def mc_extra3(o, request):
    out = mc_extra2(o, request) or {}
    if o.signals.exists():
        t = today()
        so = MI.signal_oee(o, t - timedelta(days=7), t)
        out.setdefault('totals', {}).update({'oee_7_days_pct': so['oee'], 'availability_pct': so['availability'], 'stopped_min': so['stopped_min']})
    return out


_mc.extra = mc_extra3
_mc.actions = list(_mc.actions) + [Act('iot_key', 'Machine data key', a_iot_key, lambda o, r: app.any(r, *MGR),
                                       confirm='A new key replaces the old one – the gateway must use the new key.')]
R(Reg('signal', MachineSignal, 'Machine signal', 'Machine data', 'Production', cols=('machine', 'at', 'state', 'count', 'reject', 'code'), form=(), manage=MGR, view=ALL,
      create='none', search=('machine__code', 'code'), filters=('machine', 'state'), title='machine', files=False,
      help='States and counters from the machines (PLC / IoT gateway): a stop becomes an unplanned downtime; OEE from the machine\'s own data.'))


def a_rev_release(o, request, f):
    run(lambda: MI.release_revision(o, request.user))
    return {'message': f'Revision {o.revision} released' + (' – its bill is now the default.' if o.bom_id else '.')}


R(Reg('revision', ItemRevision, 'Item revision', 'Item revisions (PLM)', 'Engineering', cols=('product', 'revision', 'description', 'bom', 'status', 'released_at'),
      form=('product', 'revision', 'description', 'cad_file', 'bom'), manage=PLAN, view=ALL, search=('product__name', 'revision'), filters=('status',), title='product',
      subtitle='revision', edit_when=lambda o: o.status in ('draft', 'review'), info=('status', 'released_by', 'released_at'), files=True,
      actions=[Act('release', 'Release', a_rev_release, lambda o, r: o.status in ('draft', 'review') and app.any(r, *MGR), style='primary',
                   confirm='The released revision replaces the one before (obsolete); its bill becomes the default.')],
      help='The engineering revisions of an item with their drawings and CAD files; releasing one makes the one before obsolete.'))


def eto_extra(o, request):
    c = MI.eto_cost(o)
    return {'totals': {'budget': c['budget'], 'engineering': c['engineering'], 'production': c['production'], 'purchases': c['purchases'], 'actual': c['actual'],
                       'left': c['left']}}


def eto_defaults(o, request):
    o.created_by = o.created_by or request.user
    if not o.number:
        o.number = app.next_number('eto', 'ETO', on=o)


def a_eto_next(o, request, f):
    run(lambda: MI.eto_advance(o, request.user))
    return {'message': f'{o.number}: {o.get_stage_display()}.'}


R(Reg('eto', EtoJob, 'Engineer-to-order job', 'Engineer-to-order jobs', 'Production', cols=('number', 'name', 'customer', 'stage', 'budget', 'due_date'),
      form=('name', 'customer', 'sales_ref', 'project', 'product', 'bom', 'budget', 'engineering_hours', 'engineering_rate', 'due_date'), manage=PLAN, view=ALL,
      search=('number', 'name', 'customer__name'), filters=('stage',), title='number', subtitle='name', defaults=eto_defaults, extra=eto_extra, files=True,
      actions=[Act('next', 'Next stage', a_eto_next, lambda o, r: o.stage != 'delivered' and app.any(r, *PLAN), style='primary')],
      help='A product designed for one customer: engineering (the design bill), buying, production and delivery, with the cost against its budget.'))


def br_extra(o, request):
    ok, bad = MI.audit(o)
    rows = [{'step': e.step, 'value': e.value, 'meaning': e.get_meaning_display(), 'by': e.signed_name, 'at': timezone.localtime(e.at).strftime('%d/%m/%Y %H:%M:%S')}
            for e in o.entries.all()]
    return {'tables': [tbl('Steps', [('step', 'Step', 'number'), ('instruction', 'Instruction', 'text'), ('expect', 'Expected', 'text')], o.steps or []),
                       tbl('Signatures', [('step', 'Step', 'number'), ('value', 'Result', 'text'), ('meaning', 'Meaning', 'text'), ('by', 'Signed by', 'text'),
                                          ('at', 'At', 'text')], rows)],
            **({} if ok else {'warnings': ['The audit trail does not check – an entry was changed.']})}


def a_br_sign(o, request, f):
    e = run(lambda: MI.sign(o, f.i('step', True, 'Step'), request.user, f.s('password'), f.s('meaning'), f.s('value')))
    return {'message': f'Signed: step {e.step}, {e.get_meaning_display().lower()} {e.signed_name} at {timezone.localtime(e.at):%H:%M:%S}.'}


R(Reg('ebr', BatchRecord, 'Electronic batch record', 'Electronic batch records', 'Quality', cols=('order', 'status', 'created_at'), form=('order', 'steps'),
      manage=MGR, view=ALL, create=PLAN, search=('order__number',), filters=('status',), title='order', extra=br_extra, files=True, edit_when=lambda o: not o.entries.exists(),
      actions=[Act('sign', 'Sign a step', a_br_sign, lambda o, r: o.status in ('open', 'review') and app.any(r, *FLOOR), style='primary',
                   fields=(('step', 'Step (0 for the QA review)', 'int', True), ('value', 'Result recorded', 'text', False),
                           ('meaning', 'Meaning', 'choice:performed=Performed by|verified=Verified by|reviewed=Reviewed by (QA)|approved=Approved by (QA release)', True),
                           ('password', 'Your password (electronic signature)', 'password', True)))],
      help='The batch executed step by step with electronic signatures (21 CFR Part 11): the signer\'s password again, the meaning and the time; the person who did a '
           'step does not verify it; every entry is in a hash chain, so a change shows.'))


def sub_check(o, request, old):
    if o.ppm < 0:
        raise AppError('The concentration is not negative.', 'ppm')


R(Reg('substance', SubstanceDeclaration, 'Substance declaration', 'Substances (RoHS / REACH)', 'Quality', cols=('product', 'substance', 'cas', 'ppm', 'rohs', 'svhc', 'source'),
      form=('product', 'substance', 'cas', 'ppm', 'rohs', 'svhc', 'source'), manage=MGR, view=ALL, search=('product__name', 'substance', 'cas'), filters=('rohs', 'svhc'),
      title='product', subtitle='substance', check=sub_check, files=True, deletable=True,
      help='The substances declared in an item: RoHS (lead, mercury, cadmium, chromium VI, PBB, PBDE 0.1 %, cadmium 0.01 %, four phthalates 0.1 %) and the REACH '
           'candidate list (above 0.1 % by weight the customer must be told).'))


def a_compliance(o, request, f):
    c = MI.compliance(o.product)
    parts = []
    if c['rohs']:
        parts.append('RoHS over the limit: ' + ', '.join(f'{x["item"]} {x["substance"]} {x["ppm"]:g} ppm' for x in c['rohs'][:5]))
    if c['svhc']:
        parts.append('SVHC above 0.1 %: ' + ', '.join(f'{x["item"]} {x["substance"]}' for x in c['svhc'][:5]))
    if c['missing']:
        parts.append('No declaration: ' + ', '.join(c['missing'][:5]))
    return {'message': ('Compliant (RoHS and REACH). ' if c['ok'] else 'Not compliant. ') + ' '.join(parts)}


_bom.actions = list(getattr(_bom, 'actions', []) or []) + [Act('compliance', 'RoHS / REACH check', a_compliance, lambda o, r: app.any(r, *ALL))]


def a_abc(o, request, f):
    res = MI.allocate(f.dt('from', True, 'From'), f.dt('to', True, 'To'))
    return {'message': '; '.join(f'{k}: rate {v[0]:,.2f}, shared {v[1]:,.2f}, unused {v[2]:,.2f}' for k, v in res.items()) or 'No activity pool.'}


R(Reg('activity', ActivityPool, 'Activity pool', 'Activity-based costing', 'Costing', cols=('code', 'name', 'driver', 'cost', 'accounts', 'capacity'),
      form=('code', 'name', 'driver', 'cost', 'accounts', 'capacity'), manage=MGR, view=ALL, search=('code', 'name'), filters=(), title='code', subtitle='name', files=False,
      children=(('Used by', 'activityuse', 'pool'),),
      actions=[Act('allocate', 'Share the costs', a_abc, lambda o, r: app.any(r, *MGR), fields=(('from', 'From', 'date', True), ('to', 'To', 'date', True)))],
      help='Activity-based costing: the cost of each activity (from the GL accounts or entered) divided by its driver (set-ups, inspections, moves …) and charged '
           'to the orders and items that used it; the cost of the unused capacity apart.'))
R(Reg('activityuse', ActivityUse, 'Activity used', 'Activities used', 'Costing', cols=('pool', 'order', 'product', 'date', 'qty', 'cost'), form=('pool', 'order', 'product', 'date', 'qty'),
      manage=MGR, view=ALL, create=FLOOR, child_of='pool', search=('order__number',), filters=('pool',), title='pool', files=False, deletable=True, info=('cost',)))
app.features += [
    _F('aps', 'Advanced planning: APS, DDMRP, kanban, multi-plant', 'Planning', 'The sequence optimised for changeovers and due dates; demand-driven buffers; '
       'kanban loops; supply plans between warehouses.', regs=('buffer', 'kanban'), in_use=lambda: DdmrpBuffer.objects.count() + KanbanLoop.objects.count()),
    _F('mes', 'Machine data (MES / IoT)', 'Work centres', 'Machine states and counters from the shop floor; stops and OEE from them.', regs=('signal',),
       in_use=lambda: MachineSignal.objects.count()),
    _F('plm', 'PLM and engineer to order', 'Engineering', 'Item revisions with their drawings; engineer-to-order jobs with their budget.', regs=('revision', 'eto'),
       in_use=lambda: ItemRevision.objects.count() + EtoJob.objects.count()),
    _F('ebr', 'Electronic batch records (21 CFR Part 11)', 'Quality', 'Batches executed and signed electronically with an audit trail.', regs=('ebr',),
       in_use=lambda: BatchRecord.objects.count()),
    _F('compliance', 'RoHS and REACH', 'Quality', 'Substance declarations of the items and the compliance of a product through its bill.', regs=('substance',),
       in_use=lambda: SubstanceDeclaration.objects.count()),
    _F('abc', 'Activity-based costing', 'Costing', 'Activity pools with their drivers charged to the orders and items.', regs=('activity', 'activityuse'),
       in_use=lambda: ActivityPool.objects.count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

app.pack_models.update({'scrapreason': (ScrapReason, 'code'), 'losscat': (LossCategory, 'code'), 'qplan': (InspectionPlan, 'code')})
app.pack_labels.update({k: v['label'] for k, v in PACKS.items()})
app.pack_descriptions.update({k: v['description'] for k, v in PACKS.items()})


from . import app197   # noqa: E402,F401  v1.97.0 split / merge / backorder, lots made, shop floor, quality points, resource planning


# v1.96.0 the figures an extra gives (expected yield, net flow, OEE, the cost of a job …) shown as a "Figures" table (the totals box shows only money totals)
def _qp_extra(o, request):
    rows = [{'name': c.get('name'), 'kind': 'Check' if c.get('kind') == 'check' else 'Measure', 'min': c.get('min'), 'max': c.get('max'), 'unit': c.get('unit', '')}
            for c in (o.characteristics or []) if isinstance(c, dict)]   # v1.104.0 (checklist) a row that is not a row is left out
    return {'tables': [tbl('Characteristics', [('name', 'Characteristic', 'text'), ('kind', 'Kind', 'text'), ('min', 'Minimum', 'number'), ('max', 'Maximum', 'number'),
                                               ('unit', 'Unit', 'text')], rows)]}


app.regs['qplan'].extra = _qp_extra
_MONEY_TOTALS = {'subtotal', 'discount', 'tax', 'total', 'currency'}


def _figures(fn):
    def wrapped(o, request):
        out = fn(o, request) or {}
        extra = [(k, v) for k, v in (out.get('totals') or {}).items() if k not in _MONEY_TOTALS]
        if extra:
            rows = [{'item': k.replace('_', ' ').capitalize().replace(' pct', ' %'), 'value': f'{v:,.2f}' if isinstance(v, float) else ('–' if v is None else str(v))} for k, v in extra]
            out['tables'] = [tbl('Figures', (('item', 'Item', 'text'), ('value', 'Value', 'text')), rows)] + list(out.get('tables') or [])
            out['totals'] = {k: v for k, v in (out.get('totals') or {}).items() if k in _MONEY_TOTALS}
            if not out['totals']:
                out.pop('totals')
        return out
    wrapped._figures = True
    return wrapped


for _r in app.regs.values():
    if _r.extra and not getattr(_r.extra, '_figures', False):
        _r.extra = _figures(_r.extra)


# ------------------------------------------------------------------ v1.101.2 a simple start (keep this block last)
# A new company sees production orders and bills of materials. Quality, the shop floor screen, resource planning, work-centre calendars,
# split / merge and lots made are switched on in Settings › Features (or with the "Everything" preset); a company that already uses one keeps it.
# The pack's inspection plans do not count: quality is "in use" when there are inspections.
for _f in app.features:
    _f.standard = False

# ------------------------------------------------------------------ v1.105.3 guided workflows (the status moved only by typing it in the form)
from zeo.appkit.flows import step as _st, steps as _steps   # noqa: E402
_steps(app, 'sample', [
    _st('tested', 'Tested', 'tested', ('kept',), style='primary', fields=(('note', 'Result', 'text', True),)),
    _st('dispose', 'Disposed', 'disposed', ('kept', 'tested'), style='danger', fields=(('note', 'How / why', 'text', False),)),
])


# ------------------------------------------------------------------ v1.106.5 shared routings and the actual cost of the output
app.features += [
    _F('routings', 'Shared routings', 'Production', 'Operations kept once in a routing and used by several bills of materials: a bill with no operations of its own '
       'uses its routing\'s – a change to the routing is costed again in every bill that uses it.', regs=('routing', 'routingop'), fields={'bom': ('routing',)},
       needs=('routing',), in_use=lambda: Routing.objects.count()),
    _F('actual_cost', 'Actual cost of the output', 'Costing', 'At closing, the normal production variance of the output still in stock goes into its stock '
       'value (FIFO and average items); the scrap variance, standard-cost items and what was sold already stay in the variance accounts.',
       settings=('variance_to_stock',), in_use=lambda: int(bool(S.settings().variance_to_stock))),
]
