"""v1.97.0 Manufacturing on the app kit: split / merge / backorder, the lot and serial numbers made, work centre time off and capacity per
item, OEE target and machine reliability, subcontract resupply and dropship, quality control points and alerts, the shop floor
(operators by PIN, steps of the operations) and resource planning (see floor.py)."""
from datetime import timedelta
from decimal import Decimal

from zeo.appkit.engine import Act, AppError, Reg, today
from zeo.appkit.features import Feature as _F

from . import floor as FL
from . import services as S
from .app import ALL, FLOOR, MGR, OPEN, PLAN, app, run, tbl
from .models import (BomOperation, Inspection, InspectionPlan, OperationLine, OperationStep, PlanNeed, PlanResource, PlanRole, PlanService, PlanSlot,
                     ProductionOrder, QualityAlert, QualityTeam, ShopOperator, StepResult, WorkCentre, WorkCentreCapacity, WorkCentreTimeOff)

R = app.reg
_ro = app.regs['order']
_wc = app.regs['workcentre']
_bop = app.regs['bomop']
_qp = app.regs['qplan']
_ins = app.regs['inspection']

app.settings_fields = tuple(app.settings_fields) + ('lot_rule', 'lot_days', 'qc_block', 'pin_tries', 'plan_week_hours')

app.option('quality-teams', lambda: QualityTeam.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), QualityTeam)
app.option('plan-roles', lambda: PlanRole.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), PlanRole)
app.option('plan-resources', lambda: PlanResource.objects.filter(is_active=True).select_related('employee', 'machine'), lambda x: str(x),
           ('name', 'employee__emp_first_name', 'employee__emp_last_name', 'employee__emp_code'), PlanResource)
app.option('production-orders', lambda: ProductionOrder.objects.exclude(status__in=('closed', 'cancelled')).select_related('product'),
           lambda x: f'{x.number or "Draft"} {x.product}', ('number', 'product__name'), ProductionOrder)
app.option('bom-operations', lambda: BomOperation.objects.select_related('bom'), lambda x: f'{x.bom.code if x.bom_id else (x.routing.code if x.routing_id else "")} {x.seq} {x.name}', ('bom__code', 'name'), BomOperation)
app.option('shop-operators', lambda: ShopOperator.objects.filter(is_active=True).select_related('employee'), lambda x: str(x),
           ('employee__emp_first_name', 'employee__emp_last_name', 'employee__emp_code'), ShopOperator)
try:
    from ZeoMasters.models import Partner as _P
    app.option('suppliers', lambda: _P.objects.filter(status='active', merged_into__isnull=True), lambda x: x.name, ('name', 'number'), _P)   # v1.101.2 status, not is_active (server error); merged ones left out
except Exception:   # noqa: BLE001
    pass


# ------------------------------------------------------------------ production orders: lot / serial made, split, merge, backorder, subcontract, alerts
def a_produce2(o, request, f):
    sn = [x.strip() for x in (f.s('serials') or '').replace(',', '\n').splitlines() if x.strip()]
    v = run(lambda: S.produce(o, f.s('qty') or 0, f.s('scrap') or 0, f.dt('date'), request.user, lot=f.s('lot'), serials=sn, expiry=f.dt('expiry')))
    o.refresh_from_db()
    made = f' – lot {o.lot}' if o.lot else (f' – {len(sn)} serial number(s)' if sn else '')
    return {'message': f'Output reported: {S.n(o.done_qty)} of {S.n(o.qty)} made' + (f', {S.n(o.scrap_qty)} scrapped' if o.scrap_qty else '')
                       + f'{made}; {v:,.2f} to stock.'}


def a_split(o, request, f):
    qs = [x.strip() for x in (f.s('qtys') or '').replace(';', ',').split(',') if x.strip()]
    from decimal import Decimal as _D, InvalidOperation as _Bad
    try:   # v1.106.9 words instead of numbers: a message, not a server error
        [_D(x) for x in qs]
    except (_Bad, ValueError):
        raise AppError('Enter the quantities of the new orders as numbers, separated by commas (e.g. 40, 30).', 'qtys')
    made = run(lambda: FL.split(o, qs, request.user))
    return {'message': f'Split: {", ".join((x.number or f"draft {x.pk}") + " (" + S.n(x.qty) + ")" for x in made)}; {o.number or "this order"} keeps {S.n(o.qty)}.'}


def a_merge(objs, request, f):
    objs = list(objs)
    if len(objs) < 2:
        raise AppError('Select two or more orders to merge.')
    objs.sort(key=lambda x: (x.due_date or today(), x.pk))
    t = run(lambda: FL.merge(objs[0], objs[1:], request.user))
    return {'message': f'Merged into {t.number or "draft " + str(t.pk)}: {S.n(t.qty)} to make; the others are cancelled.', 'open': f'r/order/{t.pk}'}


def a_backorder(o, request, f):
    b = run(lambda: FL.backorder(o, request.user))
    return {'message': f'{o.number} is done with {S.n(o.qty)}; backorder {b.number} for {S.n(b.qty)}.', 'open': f'r/order/{b.pk}'}


def a_resupply(o, request, f):
    no, sup, rows = run(lambda: FL.resupply(o, request.user))
    return {'message': f'{no}: {len(rows)} component(s) sent to {sup.name}.'}


def a_dropship(o, request, f):
    sup = f.obj('supplier', __import__('ZeoMasters.models', fromlist=['Partner']).Partner, True, 'Supplier')
    po = run(lambda: FL.dropship(o, sup, request.user))
    return {'message': f'{po.number}: the components from {sup.name}, delivered to the subcontractor.', 'open': None}


def a_use_sub(o, request, f):
    v, picked = run(lambda: FL.use_at_sub(o, request.user))
    return {'message': f'{len(picked)} component(s) used at the subcontractor: {v:,.2f} into work in progress.'}


def a_alert(o, request, f):
    a = run(lambda: FL.raise_alert(f.s('title'), order=o, description=f.s('description'), raised_by=str(request.user), user=request.user,
                                   priority=f.s('priority') or 'normal'))
    return {'message': f'{a.number} raised' + (f' – team {a.team}.' if a.team_id else '.'), 'open': f'r/qalert/{a.pk}'}


def a_plan_people(o, request, f):
    made = run(lambda: FL.from_production(o, request.user))
    return {'message': f'{len(made)} shift(s) to plan for the operations (Resource planning).' if made else
            'No operation at a work centre with a planning role (Planning roles › work centre), or planned already.'}


def _untouched(o):
    return FL._untouched(o)


for _a in _ro.actions:
    if _a.name == 'produce':
        _a.run = a_produce2
        _a.fields = tuple(_a.fields) + (('lot', 'Lot made (empty: by the set-up rule)', 'text', False),
                                        ('serials', 'Serial numbers made (one per line)', 'textarea', False), ('expiry', 'Lot expiry (empty: by the set-up)', 'date', False))

_ro.actions = list(_ro.actions) + [
    Act('split', 'Split', a_split, lambda o, r: o.status in ('draft', 'released') and o.kind == 'standard' and app.any(r, *PLAN) and _untouched(o),
        fields=(('qtys', 'Quantities of the new orders (e.g. 40, 30)', 'text', True),),
        confirm='New orders for the quantities given; this order keeps the rest.'),
    Act('merge', 'Merge the selected orders', a_merge, lambda o, r: app.any(r, *PLAN), many=True,
        confirm='Orders of one item not started yet become one order (the earliest due date); the others are cancelled.'),
    Act('backorder', 'Finish with a backorder', a_backorder, lambda o, r: o.status in OPEN and o.kind == 'standard' and (o.done_qty or o.scrap_qty)
        and o.done_qty + o.scrap_qty < o.qty and app.any(r, *FLOOR), style='primary',
        confirm='This order is done with what was made; a new order is released for the rest (what was issued for it moves with it).'),
    Act('resupply', 'Send components to the subcontractor', a_resupply, lambda o, r: o.status in OPEN and o.operations.exclude(subcontractor=None).exists()
        and app.any(r, *FLOOR) and S.inventory_on()),
    Act('dropship', 'Buy components delivered to the subcontractor', a_dropship, lambda o, r: o.status in OPEN and o.operations.exclude(subcontractor=None).exists()
        and app.any(r, *PLAN) and S.purchase_on(), fields=(('supplier', 'Supplier of the components', 'opt:suppliers', True),)),
    Act('use_sub', 'Components used at the subcontractor', a_use_sub, lambda o, r: o.status in OPEN and bool(o.sub_warehouse_id) and app.any(r, *FLOOR)),
    Act('alert', 'Quality alert', a_alert, lambda o, r: o.status not in ('cancelled',) and app.any(r, *FLOOR),
        fields=(('title', 'What is wrong', 'text', True), ('description', 'Details', 'textarea', False),
                ('priority', 'Priority', 'choice:normal=Normal|high=High|urgent=Urgent|low=Low', False))),
    Act('plan_people', 'Plan people for the operations', a_plan_people, lambda o, r: o.status in OPEN and app.any(r, *PLAN))]
_ro.info = tuple(_ro.info) + ('lot', 'lot_expiry', 'serials', 'backorder_of', 'split_from', 'merged_into', 'sub_warehouse')
_ro_extra0 = _ro.extra


def mo_extra197(o, request):
    out = _ro_extra0(o, request) or {}
    ins = list(Inspection.objects.filter(order=o).select_related('plan', 'operation'))
    if ins:
        out.setdefault('tables', []).append(tbl('Quality checks', [('number', 'Inspection', 'text'), ('plan', 'Plan', 'text'), ('at', 'At', 'text'),
                                                                   ('result', 'Result', 'text'), ('blocking', 'Stops the work', 'text')],
                                                [{'number': x.number, 'plan': str(x.plan), 'at': f'{x.operation.seq} {x.operation.name}' if x.operation_id else 'Output',
                                                  'result': x.get_result_display(), 'blocking': 'yes' if x.blocking else 'no', '_url': f'r/inspection/{x.pk}'} for x in ins]))
        bl = [x.number for x in ins if x.blocking and x.result != 'pass']
        if bl:
            out.setdefault('warnings', []).append(f'Quality check(s) to pass before the work goes on: {", ".join(bl[:5])}.')
    rel = [('Backorder of', o.backorder_of), ('Split from', o.split_from), ('Merged into', o.merged_into)] + \
          [('Backorder', x) for x in o.backorders.all()] + [('Split into', x) for x in o.splits.all()] + [('Merged here', x) for x in o.merged.all()]
    rel = [(k, x) for k, x in rel if x is not None]
    if rel:
        out.setdefault('tables', []).append(tbl('Related orders', [('how', 'How', 'text'), ('order', 'Order', 'text'), ('qty', 'Quantity', 'number'), ('status', 'Status', 'text')],
                                                [{'how': k, 'order': x.number or f'Draft {x.pk}', 'qty': float(x.qty), 'status': x.get_status_display(),
                                                  '_url': f'r/order/{x.pk}'} for k, x in rel]))
    if o.sub_warehouse_id:
        out.setdefault('tables', []).append(tbl('At the subcontractor', [('item', 'Component', 'text'), ('sent', 'Sent', 'number'), ('issued', 'Used', 'number')],
                                                [{'item': str(m.component), 'sent': float(m.sent), 'issued': float(m.issued)} for m in o.materials.select_related('component')]))
    al = list(o.alerts.all()[:20])
    if al:
        out.setdefault('tables', []).append(tbl('Quality alerts', [('number', 'Alert', 'text'), ('title', 'Title', 'text'), ('stage', 'Stage', 'text')],
                                                [{'number': a.number, 'title': a.title, 'stage': a.get_stage_display(), '_url': f'r/qalert/{a.pk}'} for a in al]))
    return out


_ro.extra = mo_extra197


# ------------------------------------------------------------------ work centres: time off, capacity per item, OEE target, reliability
_wc.form = tuple(_wc.form) + ('oee_target', 'cleanup_min', 'use_holidays')
_wc.children = tuple(_wc.children) + (('Time off', 'timeoff', 'work_centre'), ('Capacity per item', 'wccap', 'work_centre'))
_wc_extra0 = _wc.extra


def wc_extra197(o, request):
    out = _wc_extra0(o, request) or {}
    t = today()
    rows = []
    for m in o.machines.filter(is_active=True):
        x = FL.oee_state(m, t - timedelta(days=30), t)
        rl = FL.reliability(m, t - timedelta(days=90), t)
        rows.append({'machine': str(m), 'oee': x['oee'], 'target': x['target'], 'below': 'yes' if x['below_target'] else '', 'mtbf': rl['mtbf'], 'mttr': rl['mttr'],
                     'breakdowns': rl['breakdowns']})
    if rows:
        out.setdefault('tables', []).append(tbl('Machines: OEE (30 days) and reliability (90 days)',
                                                [('machine', 'Machine', 'text'), ('oee', 'OEE %', 'number'), ('target', 'Target %', 'number'), ('below', 'Below target', 'text'),
                                                 ('mtbf', 'MTBF (hours)', 'number'), ('mttr', 'MTTR (hours)', 'number'), ('breakdowns', 'Breakdowns', 'number')], rows))
        if any(r['below'] for r in rows):
            out.setdefault('warnings', []).append('A machine is below the OEE target of the work centre.')
    off = list(o.time_off.filter(end__gte=__import__('django.utils.timezone', fromlist=['now']).now())[:8])
    hol = sorted(FL.holidays(t, t + timedelta(days=90))) if o.use_holidays else []
    if off or hol:
        out.setdefault('tables', []).append(tbl('Closed (next)', [('when', 'When', 'text'), ('why', 'Why', 'text')],
                                                [{'when': str(x).split(' ', 1)[1], 'why': x.get_reason_display() + (f' – {x.note}' if x.note else '')} for x in off]
                                                + [{'when': f'{d:%d/%m/%Y}', 'why': 'Public holiday (HR)'} for d in hol[:8]]))
    return out


_wc.extra = wc_extra197


def to_check(o, request, old):
    if o.end <= o.start:
        raise AppError('The time off must end after it starts.', 'end')


R(Reg('timeoff', WorkCentreTimeOff, 'Time off', 'Work centre time off', 'Setup', cols=('work_centre', 'start', 'end', 'reason', 'note'),
      form=('work_centre', 'start', 'end', 'reason', 'note'), manage=MGR, view=ALL, create=PLAN, child_of='workcentre', search=('work_centre__code', 'note'),
      filters=('work_centre', 'reason'), title='work_centre', check=to_check, files=False, deletable=True,
      help='When the work centre is closed (shutdown, maintenance of the line, a holiday of its own): nothing is scheduled then and the capacity is less. '
           'The public holidays of the HR holiday calendar count too when the work centre says so.'))


def cap_check(o, request, old):
    if Decimal(o.units_per_cycle or 0) <= 0:
        raise AppError('Enter the units of one cycle.', 'units_per_cycle')


R(Reg('wccap', WorkCentreCapacity, 'Capacity per item', 'Capacity per item', 'Setup', cols=('work_centre', 'product', 'units_per_cycle', 'cycle_min', 'setup_min', 'cleanup_min'),
      form=('work_centre', 'product', 'units_per_cycle', 'cycle_min', 'setup_min', 'cleanup_min'), manage=MGR, view=ALL, create=PLAN, child_of='workcentre',
      search=('product__name', 'work_centre__code'), filters=('work_centre',), title='product', check=cap_check, files=False, deletable=True,
      help='How many units of an item the work centre does in one cycle (an oven of 50 loaves, a press of 4 parts) with its set-up and clean-up: '
           'the operation time of the item at the work centre (cycles × cycle time + set-up + clean-up) instead of the minutes of the bill.'))


# ------------------------------------------------------------------ operations of the bill: instructions and steps
_bop.form = tuple(_bop.form) + ('instructions', 'cleanup_min')
_bop.children = tuple(_bop.children or ()) + (('Steps on the shop floor', 'opstep', 'operation'),)
_bop.files = True


def step_check(o, request, old):
    if o.kind == 'measure' and o.min_value is None and o.max_value is None:
        raise AppError('A measure has a minimum or a maximum.', 'min_value')
    if o.min_value is not None and o.max_value is not None and o.min_value > o.max_value:
        raise AppError('The minimum is above the maximum.', 'min_value')


R(Reg('opstep', OperationStep, 'Step', 'Steps on the shop floor', 'Production', cols=('seq', 'kind', 'title', 'min_value', 'max_value', 'unit', 'required'),
      form=('operation', 'seq', 'kind', 'title', 'text', 'min_value', 'max_value', 'unit', 'component', 'required', 'alert_on_fail'), manage=MGR, view=ALL, create=PLAN,
      child_of='bomop', search=('title',), filters=('kind',), title='title', check=step_check, files=True, deletable=True,
      help='What the operator does on the shop floor screen at this operation: read an instruction (with its pictures – add files), check, measure within '
           'limits, take a photo, note something, register the lot of a component. The operation is finished only when its required steps are done.'))
R(Reg('stepresult', StepResult, 'Step result', 'Step results', 'Quality', cols=('operation', 'step', 'value', 'text', 'ok', 'operator', 'at'), form=(), manage=MGR, view=ALL,
      create='none', search=('operation__order__number', 'step__title'), filters=('ok',), title='step', files=True,
      help='What the operators recorded at the steps of the operations (with their photos).'))


# ------------------------------------------------------------------ shop floor operators
def sop_defaults(o, request):
    pass


def a_pin(o, request, f):
    run(lambda: FL.set_pin(o, f.s('pin')))
    return {'message': f'PIN set for {o}.'}


R(Reg('shopop', ShopOperator, 'Shop floor operator', 'Shop floor operators', 'Setup', cols=('employee', 'badge', 'locked', 'last_in', 'is_active'),
      form=('employee', 'badge', 'is_active'), manage=MGR, view=MGR, search=('employee__emp_first_name', 'employee__emp_last_name', 'employee__emp_code', 'badge'),
      filters=('locked', 'is_active'), title='employee', files=False, deletable=True, info=('wrong', 'locked', 'last_in'),
      actions=[Act('pin', 'Set the PIN', a_pin, lambda o, r: app.any(r, *MGR), style='primary', fields=(('pin', 'PIN (4 to 8 digits)', 'password', True),),
                   confirm='The operator signs in on the shop floor screen with this PIN (it is kept as a hash). A locked operator is unlocked.')],
      help='Who signs in on the shop floor screen (Manufacturing › Shop floor) with a PIN or a badge – the time logs and steps are theirs.'))


# ------------------------------------------------------------------ quality control points, teams, alerts
_qp.form = tuple(_qp.form) + ('auto', 'operation_code', 'work_centre', 'frequency', 'freq_n', 'blocking', 'team', 'instructions')
_qp.cols = tuple(_qp.cols) + ('auto', 'frequency', 'blocking')
_qp.filters = tuple(_qp.filters) + ('auto',)
_qp.info = tuple(_qp.info or ()) + ('counter', 'last_on')
_ins.cols = tuple(_ins.cols) + ('trigger', 'blocking')
_ins.filters = tuple(_ins.filters) + ('trigger', 'blocking')
_ins.info = tuple(_ins.info) + ('operation', 'trigger', 'blocking')
for _a in _ins.actions:
    if _a.name == 'results':
        _r0 = _a.run

        def _results197(o, request, f, _r0=_r0):
            out = _r0(o, request, f)
            o.refresh_from_db()
            if o.result == 'fail' and (o.plan.team_id or QualityTeam.objects.filter(is_active=True).exists()):
                a = FL.raise_alert(f'{o.number} failed: {o.plan}'[:160], order=o.order, operation=o.operation, product=o.product, inspection=o, lot=o.lot,
                                   description=out.get('message', ''), raised_by=str(request.user), user=request.user, priority='high')
                out['message'] = out.get('message', '') + f' Quality alert {a.number} for the team.'
            return out
        _a.run = _results197

R(Reg('qteam', QualityTeam, 'Quality team', 'Quality teams', 'Quality', cols=('code', 'name', 'email', 'is_active'), form=('code', 'name', 'members', 'email', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active',), title='code', subtitle='name', files=False, deletable=True,
      help='Who works on the quality alerts – the members get a notice of a new alert.'))


def qa_defaults(o, request):
    o.date = o.date or today()
    if not o.number:
        o.number = app.next_number('qalert', 'QA', on=getattr(o, 'date', None))
    if not o.raised_by:
        o.raised_by = str(request.user)[:120]


def a_advance(o, request, f):
    run(lambda: FL.advance(o, request.user))
    return {'message': f'{o.number}: {o.get_stage_display().lower()}.'}


def qa_saver(o, request, creating, old):
    o.save()
    if creating:
        FL._tell_team(o)
    return o


R(Reg('qalert', QualityAlert, 'Quality alert', 'Quality alerts', 'Quality', cols=('number', 'date', 'title', 'product', 'order', 'team', 'responsible', 'priority', 'stage'),
      form=('title', 'product', 'order', 'work_centre', 'lot', 'team', 'responsible', 'priority', 'description', 'root_cause', 'corrective', 'preventive'),
      manage=MGR, view=ALL, create=FLOOR, search=('number', 'title', 'lot', 'order__number'), filters=('stage', 'priority', 'team'), title='number', subtitle='title',
      defaults=qa_defaults, saver=qa_saver, edit_when=lambda o: o.stage != 'closed', info=('date', 'stage', 'raised_by', 'inspection', 'operation', 'closed_on'), files=True,
      actions=[Act('advance', 'Next stage', a_advance, lambda o, r: o.stage in FL.NEXT_STAGE and app.any(r, *(MGR + ('mfg_planner',))), style='primary',
                   confirm='New → confirmed → being solved → solved (with the root cause and the corrective action) → closed.')],
      help='A quality problem raised on the shop floor, by a failed check or step, or by anyone: the team works on it stage by stage with the root cause, '
           'the corrective and the preventive action.'))


# ------------------------------------------------------------------ resource planning
R(Reg('planrole', PlanRole, 'Planning role', 'Planning roles', 'Resource planning', cols=('code', 'name', 'colour', 'cost_per_hour', 'work_centre', 'is_active'),
      form=('code', 'name', 'colour', 'cost_per_hour', 'work_centre', 'is_active'), manage=PLAN, view=ALL, search=('code', 'name'), filters=('is_active',),
      title='code', subtitle='name', files=False, deletable=True,
      help='What people (or equipment) are planned as – installer, technician, machine operator … With a work centre, the operations there become shifts of the role.'))


def res_check(o, request, old):
    if o.kind == 'employee' and not o.employee_id:
        raise AppError('Choose the employee.', 'employee')
    if o.kind == 'equipment' and not (o.name or o.machine_id):
        raise AppError('Name the equipment (or choose the machine).', 'name')


R(Reg('planres', PlanResource, 'Resource', 'Resources', 'Resource planning', cols=('kind', 'employee', 'name', 'machine', 'default_role', 'week_hours', 'is_active'),
      form=('kind', 'employee', 'machine', 'name', 'roles', 'default_role', 'week_hours', 'is_active'), manage=PLAN, view=ALL,
      search=('name', 'employee__emp_first_name', 'employee__emp_last_name', 'employee__emp_code'), filters=('kind', 'is_active'), title='name', check=res_check,
      files=False, deletable=True, help='The people and the equipment (machines, vans, rooms …) that are planned, the roles they take and their hours a week.'))
R(Reg('planservice', PlanService, 'Service to plan', 'Services to plan', 'Resource planning', cols=('product', 'role', 'hours_per_unit'),
      form=('product', 'role', 'hours_per_unit'), manage=PLAN, view=ALL, search=('product__name',), filters=('role',), title='product', files=False, deletable=True,
      help='Selling this item needs hours of a role (installation, a service visit …): a confirmed sales order gives open shifts to plan.'))


def a_need_slots(o, request, f):
    made = run(lambda: FL.from_need(o, request.user))
    return {'message': f'{len(made)} open shift(s) of {o.role} – assign them in the planning.'}


R(Reg('planneed', PlanNeed, 'Project need', 'Project needs', 'Resource planning', cols=('project', 'role', 'hours', 'planned', 'date_from', 'date_to', 'note'),
      form=('project', 'role', 'hours', 'date_from', 'date_to', 'note'), manage=PLAN, view=ALL, search=('note', 'project__title'), filters=('role',), title='role',
      files=False, deletable=True, info=('planned',),
      actions=[Act('slots', 'Make the shifts', a_need_slots, lambda o, r: o.planned < o.hours and app.any(r, *PLAN), style='primary',
                   confirm='The hours not planned yet become open shifts on the working days between the dates.')],
      help='The hours of a role a project needs between two dates (allocated hours) – made into shifts to assign.'))


def slot_check(o, request, old):
    run(lambda: FL.check_slot(o))


def slot_saver(o, request, creating, old):
    o.save()
    if creating and o.repeat_weeks:
        FL.repeat(o)
    return o


def a_assign_sel(objs, request, f):
    objs = [x for x in objs if not x.resource_id]
    if not objs:
        raise AppError('Select open shifts.')
    a = min(x.start for x in objs).date()
    b = max(x.start for x in objs).date()
    ids = {x.pk for x in objs}
    done, left = run(lambda: FL.auto_assign(a, b))
    mine = [x for x in done if x.pk in ids]
    return {'message': f'{len(done)} open shift(s) assigned ({len(mine)} of those selected); {len(left)} left open – no one of the role is free then.'}


def a_publish_sel(objs, request, f):
    objs = list(objs)
    a, b = min(x.start for x in objs).date(), max(x.start for x in objs).date()
    k, told = run(lambda: FL.publish(a, b, request.user))
    return {'message': f'{k} shift(s) from {a:%d/%m} to {b:%d/%m} published; {told} employee(s) told.'}


def a_copy_week(o, request, f):
    made = run(lambda: FL.copy_week(o.start.date(), request.user))
    return {'message': f'{len(made)} shift(s) copied to the next week.'}


R(Reg('slot', PlanSlot, 'Shift', 'Planning (shifts)', 'Resource planning', cols=('start', 'end', 'hours', 'role', 'resource', 'source', 'sales_ref', 'project', 'order', 'status'),
      form=('role', 'resource', 'start', 'end', 'hours', 'project', 'order', 'sales_ref', 'note', 'repeat_weeks', 'status'), manage=PLAN, view=ALL,
      search=('note', 'sales_ref', 'resource__name', 'resource__employee__emp_first_name', 'order__number'), filters=('status', 'role', 'source', 'resource'),
      title='role', subtitle='resource', check=slot_check, saver=slot_saver, files=False, deletable=True, ordering=['start'],
      actions=[Act('assign', 'Assign the open shifts', a_assign_sel, lambda o, r: app.any(r, *PLAN), many=True,
                   confirm='The open shifts of the dates selected go to people of the role who are free: not on leave, no other shift, under their weekly hours.'),
               Act('publish', 'Publish', a_publish_sel, lambda o, r: app.any(r, *PLAN), many=True, style='primary',
                   confirm='The draft shifts of the dates selected are published and the employees told.'),
               Act('copy_week', 'Copy the week to the next', a_copy_week, lambda o, r: app.any(r, *PLAN))],
      help='Who works when, in which role, for what (a sales order, a project, a production order). Open shifts (no one yet) are assigned by hand or '
           'automatically; the Planning screen shows them as a Gantt by employee, role or project.'))


# ------------------------------------------------------------------ features (all on: the complete app)
app.features += [
    _F('orders_split', 'Split, merge and backorders', 'Production', 'Split an order not started into several, merge orders of the same item, finish an order '
       'with a backorder for the rest.', standard=True, in_use=lambda: ProductionOrder.objects.exclude(backorder_of=None, split_from=None, merged_into=None).count()),
    _F('lots_made', 'Lot and serial numbers made', 'Production', 'The lot (by the set-up rule or entered) or the serial numbers of what is made, with the expiry.',
       standard=True, settings=('lot_rule', 'lot_days'), in_use=lambda: ProductionOrder.objects.exclude(lot='').count()),
    _F('wc_calendar', 'Work centre calendar and capacity per item', 'Work centres', 'Time off of the work centres and the public holidays, capacity per item '
       '(units per cycle, set-up, clean-up), the OEE target and machine reliability (MTBF / MTTR).', standard=True, regs=('timeoff', 'wccap'),
       fields={'workcentre': ('oee_target', 'cleanup_min', 'use_holidays')}, in_use=lambda: WorkCentreTimeOff.objects.count() + WorkCentreCapacity.objects.count()),
    _F('shopfloor', 'Shop floor screen', 'Production', 'Operators sign in with a PIN, see the work of their work centre, start, pause and finish the operations '
       'and do their steps (instructions, checks, measures, photos).', standard=True, regs=('shopop', 'opstep', 'stepresult'), settings=('pin_tries',),
       in_use=lambda: ShopOperator.objects.count() + OperationStep.objects.count()),
    _F('quality_points', 'Quality control points and alerts', 'Quality', 'Inspections started on their own at the receipt, the operations and the output, '
       'how often, blocking the work until they pass; quality alerts with teams.', standard=True, regs=('qteam', 'qalert'), settings=('qc_block',),
       in_use=lambda: QualityAlert.objects.count() + InspectionPlan.objects.filter(auto=True).count()),
    _F('resource_planning', 'Resource planning', 'Planning', 'People and equipment planned in roles from sales orders, project needs and production; '
       'automatic assignment, publishing, planned against attendance and timesheets.', standard=True,
       regs=('planrole', 'planres', 'planservice', 'planneed', 'slot'), settings=('plan_week_hours',), in_use=lambda: PlanSlot.objects.count()),
]
for _f in app.features:   # the complete app: quality management (inspection plans, inspections, NCR, samples) is standard from 1.97.0
    if _f.key == 'quality':
        _f.standard = True
    if _f.key == 'quality_points':
        _f.needs = ('quality',)
for _k, _t in (('bom', 'Bill of materials'), ('inspection', 'Inspection report'), ('ncr', 'Non-conformance report'), ('qalert', 'Quality alert')):   # v1.101.0 printed
    app.regs[_k].pdf = _t
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
app.hooks.update({'receipt_checks': FL.h_receipt, 'plan_sales': lambda *, sales_order_id, user=None: [x.pk for x in FL.from_sales(
    __import__('django.apps', fromlist=['apps']).apps.get_model('ZeoSales', 'Order').objects.get(pk=sales_order_id), user)]})
