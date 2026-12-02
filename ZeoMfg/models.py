"""ZEO Manufacturing (v1.79.0) – make to stock and make to order on the shared items: bills of materials with operations on work centres,
production orders (also from Sales orders and from planning), material issue and backflush through Inventory (to work in progress),
operation time with labour and overhead absorbed, output into stock, scrap, closing with the production variance in Accounting, material
planning (what to make, what to buy) and the cost roll-up."""
from decimal import Decimal

from django.conf import settings
from django.db import models

from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, PackItem, SequenceBase

USER = settings.AUTH_USER_MODEL
BRANCH = 'OrganisationManager.brnch_mstr'
PRODUCT = 'ZeoMasters.Product'
WAREHOUSE = 'ZeoInventory.Warehouse'
MONEY = dict(max_digits=18, decimal_places=3)
QTY = dict(max_digits=16, decimal_places=4)

ROLES = (('mfg_manager', 'Production manager – bills of materials, work centres, closing, costs'),
         ('mfg_planner', 'Production planner – planning and production orders'),
         ('mfg_operator', 'Shop floor – issue, operation time, output'),
         ('mfg_viewer', 'Manufacturing viewer (read only)'))
EMP = 'EmpManagement.emp_master'
BOM_KINDS = (('standard', 'Standard'), ('phantom', 'Phantom (its components go straight into the parent)'))
BOM_STATUS = (('approved', 'Approved'), ('draft', 'Draft – engineering change'))
COST_SPLIT = (('value', 'Sales value'), ('weight', 'Weight'), ('fixed', 'Fixed %'), ('standard', 'Standard cost'))
OUTPUT_KINDS = (('co', 'Co-product'), ('by', 'By-product'), ('waste', 'Waste'))
BY_METHOD = (('fixed', 'Fixed value'), ('nrv', 'Net realisable value'))
MO_KINDS = (('standard', 'Production'), ('rework', 'Rework'), ('disassembly', 'Disassembly'))   # v1.96.0 (#251)
VARIANCE_TYPES = (('price', 'Material price'), ('usage', 'Material usage'), ('mix', 'Material mix / substitutes'), ('labour', 'Labour and machine efficiency'),
                  ('overhead', 'Overhead'), ('subcontract', 'Subcontract'), ('scrap', 'Scrap'), ('yield', 'Yield and other'))   # v1.96.0 (#248)
SCRAP_DECISIONS = (('write_off', 'Write off'), ('scrap_item', 'Into a scrap item (realisable value)'), ('rework', 'Rework order'),
                   ('return', 'Return to the supplier'), ('regrade', 'Re-grade to a lower item'))   # v1.96.0 (#254)
MO_STATUS = (('draft', 'Draft'), ('released', 'Released'), ('in_progress', 'In progress'), ('done', 'Done'), ('closed', 'Closed'), ('cancelled', 'Cancelled'))


class MfgSettings(AppSettingsBase):
    default_warehouse = models.ForeignKey(WAREHOUSE, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                          verbose_name='components and finished goods warehouse')
    backflush = models.BooleanField('take the materials when the output is reported (backflush)', default=True)
    over_production = models.DecimalField('produce up to % more than ordered', max_digits=6, decimal_places=2, default=0)
    absorb_account = models.CharField('labour and overhead absorbed (GL account)', max_length=20, default='5990')
    variance_account = models.CharField('production variances (GL account)', max_length=20, default='5900')
    plan_days = models.PositiveSmallIntegerField('planning horizon (days)', default=30)
    tool_warn_pct = models.DecimalField('warn when a tool has used % of its life', max_digits=6, decimal_places=2, default=90)   # v1.83.4.1
    # v1.83.4.2 – planning
    consumption = models.CharField('forecast consumed by sales orders', max_length=10, default='month',
                                   choices=(('none', 'Not consumed'), ('month', 'In the same month'), ('backward', 'Backward (days before)'), ('both', 'Backward and forward (days)')))
    consumption_days = models.PositiveSmallIntegerField('consumption window (days)', default=15)
    mrp_horizon = models.PositiveSmallIntegerField('MRP horizon (days)', default=90)
    day_start = models.PositiveSmallIntegerField('shop floor day starts at (hour)', default=8)
    piece_component = models.CharField('piece rate paid through the monthly input (component code)', max_length=20, default='ZPIECE')   # v1.93.0 (#166)
    # v1.96.0 (#249) picking components to the production line and putting the output away (1, 2 or 3 steps)
    pick_steps = models.CharField('components', max_length=1, default='1', choices=(('1', 'Issued from the store (1 step)'), ('2', 'Picked to the line, then used (2 steps)')))
    output_steps = models.CharField('finished goods', max_length=1, default='1', choices=(('1', 'Into stock (1 step)'), ('2', 'Into the receiving bin, then put away (2 steps)')))
    line_bin = models.CharField('production line bin (code)', max_length=40, blank=True)
    output_bin = models.CharField('finished goods receiving bin (code)', max_length=40, blank=True)
    # v1.96.0 (#248) each production variance on its own account (empty: the production variances account)
    variance_accounts = models.JSONField('GL account per variance', default=dict, blank=True,
                                        help_text='{"price": "5910", "usage": "5920", "mix": "5925", "labour": "5930", "overhead": "5940", "subcontract": "5945", '
                                                  '"scrap": "5950", "yield": "5960"}')
    energy_rate = models.DecimalField('energy cost per kWh', default=0, max_digits=12, decimal_places=4)   # v1.96.0 (#258)
    iot_key_hash = models.CharField('machine data key (SHA-256)', max_length=64, blank=True)   # v1.96.0 (#261) the IoT gateway's key
    # v1.97.0 the lot of what is made, the shop floor and quality checks that stop the work
    lot_rule = models.CharField('lot of what is made', max_length=8, default='order',
                                choices=(('order', 'The order number'), ('date', 'Item code + date + number'), ('manual', 'Entered when the output is reported')))
    lot_days = models.PositiveSmallIntegerField('shelf life of a made lot (days; 0: the item\'s or none)', default=0)
    qc_block = models.BooleanField('open quality checks stop the operation / the order from being finished', default=True)
    pin_tries = models.PositiveSmallIntegerField('shop floor: wrong PINs before the operator is locked', default=5)
    plan_week_hours = models.DecimalField('resource planning: hours a week when the employee has none', max_digits=6, decimal_places=2, default=48)
    # v1.106.5 actual cost: at closing, the normal production variance of what is still in stock goes into the stock value of the made item
    # (FIFO / average items; the scrap variance and standard-cost items stay in the variance accounts)
    variance_to_stock = models.BooleanField('actual cost: the variance of the output still in stock goes into its stock value (FIFO / average items)', default=False)

    class Meta:   # v1.80.4 the roles' rights (as Inventory) – before, the role groups had no rights and only administrators could use the app
        permissions = [(k, f'Manufacturing role: {v}') for k, v in ROLES]


class MfgSequence(SequenceBase):
    pass


class MfgEvent(EventBase):
    pass


class MfgFile(FileBase):
    pass


class WorkCentre(PackItem):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    hours_per_day = models.DecimalField('capacity (hours per day)', max_digits=6, decimal_places=2, default=8)
    labour_rate = models.DecimalField('labour cost per hour', default=0, **MONEY)
    machine_rate = models.DecimalField('machine cost per hour', default=0, **MONEY)
    overhead_rate = models.DecimalField('overhead per hour', default=0, **MONEY)
    efficiency = models.DecimalField('efficiency %', max_digits=6, decimal_places=2, default=100)
    warehouse = models.ForeignKey(WAREHOUSE, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # v1.83.4.1 – shifts, capacity, GL account, qualified operators
    shifts = models.PositiveSmallIntegerField('shifts per day', default=1)
    days_per_week = models.PositiveSmallIntegerField('working days per week', default=5)
    absorb_account = models.CharField('labour and overhead absorbed (GL account; empty: the set-up)', max_length=20, blank=True)
    require_qualified = models.BooleanField('qualified operators only', default=False)
    # v1.93.0 (#166) people on the shop floor: the labour rate from payroll, piece rate and the production incentive
    rate_from_payroll = models.BooleanField('labour rate from payroll (the qualified operators\' salary cost per hour)', default=False)
    piece_rate = models.DecimalField('piece rate (per good unit, paid through payroll)', default=0, **MONEY)
    target_per_hour = models.DecimalField('incentive above (good units per hour)', max_digits=12, decimal_places=3, default=0)
    incentive_rate = models.DecimalField('incentive per unit above the target', default=0, **MONEY)
    # v1.97.0 the OEE to reach, clean-up after each order, the company's public holidays as time off
    oee_target = models.DecimalField('OEE target %', max_digits=6, decimal_places=2, default=0)
    cleanup_min = models.DecimalField('clean-up after each order (minutes)', max_digits=10, decimal_places=2, default=0)
    use_holidays = models.BooleanField('closed on public holidays (HR holiday calendar)', default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'

    def capacity_hours(self, days=1):
        """hours of one working day (hours per shift × shifts) × days"""
        from decimal import Decimal
        return Decimal(self.hours_per_day or 0) * Decimal(self.shifts or 1) * Decimal(days)


class Machine(models.Model):
    """v1.83.4.1: a machine of a work centre – the fixed asset and the maintenance asset it is, its capacity and rate, the speed for OEE"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    work_centre = models.ForeignKey(WorkCentre, on_delete=models.PROTECT, related_name='machines')
    asset_code = models.CharField('fixed asset (Asset Management code)', max_length=40, blank=True)
    maint_asset = models.CharField('maintenance asset (ZEO Maintenance code)', max_length=30, blank=True)
    hours_per_day = models.DecimalField('capacity (hours per day)', max_digits=6, decimal_places=2, default=8)
    rate = models.DecimalField('machine cost per hour', default=0, **MONEY)
    ideal_per_hour = models.DecimalField('ideal output per hour (units, for OEE)', default=0, **QTY)
    is_active = models.BooleanField(default=True)
    # v1.96.0 (#258) running hours and energy: service every so many hours
    service_every_hours = models.DecimalField('service every (running hours)', max_digits=12, decimal_places=2, default=0)
    serviced_at_hours = models.DecimalField('last serviced at (running hours)', max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Downtime(models.Model):
    """v1.83.4.1: a machine is not available – maintenance (also from ZEO Maintenance), a breakdown, set-up, no operator"""
    machine = models.ForeignKey(Machine, on_delete=models.CASCADE, related_name='downtimes')
    start = models.DateTimeField()
    end = models.DateTimeField()
    reason = models.CharField(max_length=12, choices=(('maintenance', 'Planned maintenance'), ('breakdown', 'Breakdown'), ('setup', 'Set-up / changeover'),
                                                      ('no_operator', 'No operator'), ('material', 'No material'), ('other', 'Other')), default='maintenance')
    planned = models.BooleanField('planned', default=True)
    source_ref = models.CharField('maintenance work order', max_length=30, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-start']

    def __str__(self):
        return f'{self.machine.code} {self.start:%d/%m/%Y %H:%M}'

    @property
    def minutes(self):
        return max(0, int((self.end - self.start).total_seconds() // 60))


class OperatorSkill(models.Model):
    """v1.83.4.1: an employee qualified to work at a work centre (until a date)"""
    work_centre = models.ForeignKey(WorkCentre, on_delete=models.CASCADE, related_name='operators')
    employee = models.ForeignKey(EMP, on_delete=models.CASCADE, related_name='+')
    level = models.CharField(max_length=10, choices=(('trainee', 'Trainee (with a qualified operator)'), ('qualified', 'Qualified'), ('expert', 'Expert / trainer')),
                             default='qualified')
    valid_until = models.DateField('qualified until', null=True, blank=True)
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['work_centre', 'employee']
        unique_together = (('work_centre', 'employee'),)


class Tool(models.Model):
    """v1.83.4.1: a tool, mould, die or fixture used by operations – life in cycles, maintenance every so many cycles"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=8, choices=(('tool', 'Tool'), ('mould', 'Mould'), ('die', 'Die'), ('fixture', 'Fixture')), default='mould')
    work_centre = models.ForeignKey(WorkCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    life_cycles = models.PositiveIntegerField('life (cycles)', default=0, help_text='0 = no limit')
    used_cycles = models.PositiveIntegerField('cycles used', default=0)
    maintain_every = models.PositiveIntegerField('maintenance every (cycles)', default=0)
    maintained_at = models.PositiveIntegerField('last maintained at (cycles)', default=0)
    status = models.CharField(max_length=12, choices=(('available', 'Available'), ('maintenance', 'In maintenance'), ('retired', 'Retired')), default='available')
    asset_code = models.CharField('fixed asset (Asset Management code)', max_length=40, blank=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Routing(models.Model):
    """v1.106.5 the operations shared by several bills of materials (a bill with no operations of its own uses its routing's)"""
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=120)
    note = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'.strip()


class Bom(models.Model):
    """the recipe of a made item: components per batch and the operations on the work centres"""
    code = models.CharField(max_length=30, blank=True)
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='made item')
    qty = models.DecimalField('makes (quantity per batch)', default=1, **QTY)
    version = models.CharField(max_length=20, blank=True)
    is_default = models.BooleanField('the item\'s default', default=True)
    is_active = models.BooleanField(default=True)
    unit_cost = models.DecimalField('rolled-up cost per unit', default=0, **MONEY)
    note = models.TextField(blank=True)
    # v1.83.4.1 – phantom, status and validity (engineering changes), yield, co-products
    kind = models.CharField(max_length=10, choices=BOM_KINDS, default='standard')
    status = models.CharField(max_length=10, choices=BOM_STATUS, default='approved')
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    yield_pct = models.DecimalField('expected batch yield %', max_digits=6, decimal_places=2, default=100)
    cost_split = models.CharField('joint cost split between the main and co-products', max_length=10, choices=COST_SPLIT, default='value')
    main_share = models.DecimalField('main product share % (fixed %)', max_digits=6, decimal_places=2, default=0)
    main_weight = models.DecimalField('weight of one unit of the main product (kg)', default=0, **QTY)
    # v1.96.0 (#259) a secret formula: only the people named see its components, quantities and %
    secret = models.BooleanField('secret formula (only the people named see the components)', default=False)
    secret_users = models.ManyToManyField(USER, blank=True, related_name='+', verbose_name='who may see the formula')
    secret_codes = models.BooleanField('pick lists show item codes, not names', default=False)
    yield_tolerance = models.DecimalField('yield tolerance (± % points; 0: no check)', max_digits=6, decimal_places=2, default=0)   # v1.96.0 (#255)
    routing = models.ForeignKey(Routing, null=True, blank=True, on_delete=models.PROTECT, related_name='boms',
                                verbose_name='routing (when the bill has no operations of its own)')   # v1.106.5

    class Meta:
        ordering = ['product', '-is_default', 'code']

    def __str__(self):
        return f'{self.code} {self.product}'.strip()


class BomLine(models.Model):
    bom = models.ForeignKey(Bom, on_delete=models.CASCADE, related_name='lines', verbose_name='bill of materials')
    component = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+')
    qty = models.DecimalField('quantity per batch', default=1, **QTY)
    scrap = models.DecimalField('scrap %', max_digits=6, decimal_places=2, default=0)
    note = models.CharField(max_length=120, blank=True)
    potency = models.DecimalField('standard potency % (0: not by potency)', max_digits=6, decimal_places=2, default=0)   # v1.83.4.1
    # v1.96.0 (#252) a bill for an item with variants: lines for some variants only, components of the same size / colour
    only_if = models.CharField('only for the variants with', max_length=120, blank=True, help_text='e.g. COLOUR=RED or SIZE=L,XL (attribute code = value codes)')
    match_variant = models.BooleanField('the variant of this component with the same size / colour', default=False)
    loss_category = models.ForeignKey('LossCategory', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='process loss')   # (#255)
    # v1.106.5 the quantity in another unit (250 g of an item kept in kg): the quantity per batch is worked out in the item's stock unit
    unit = models.ForeignKey('ZeoMasters.UOM', null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='unit (empty: the item\'s stock unit)')
    unit_qty = models.DecimalField('quantity in that unit', default=0, **QTY)

    class Meta:
        ordering = ['bom', 'id']


class BomSubstitute(models.Model):
    """v1.83.4.1: an alternative component used when the component is short (by priority, quantity × ratio)"""
    line = models.ForeignKey(BomLine, on_delete=models.CASCADE, related_name='substitutes', verbose_name='component')
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='substitute')
    ratio = models.DecimalField('quantity for one unit of the component', default=1, **QTY)
    priority = models.PositiveSmallIntegerField(default=1)
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['line', 'priority', 'id']


class BomOutput(models.Model):
    """v1.83.4.1: what else a batch gives – co-products (share the joint cost), by-products (credited at a fixed value or NRV), waste (disposal cost)"""
    bom = models.ForeignKey('Bom', on_delete=models.CASCADE, related_name='outputs', verbose_name='bill of materials')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='item')
    name = models.CharField('description (waste)', max_length=80, blank=True)
    kind = models.CharField(max_length=6, choices=OUTPUT_KINDS, default='co')
    qty = models.DecimalField('quantity per batch', default=1, **QTY)
    share = models.DecimalField('share % (fixed %)', max_digits=6, decimal_places=2, default=0)
    weight = models.DecimalField('weight of one unit (kg)', default=0, **QTY)
    price = models.DecimalField('sales price per unit (empty: the item\'s)', null=True, blank=True, **MONEY)
    by_method = models.CharField('by-product value', max_length=6, choices=BY_METHOD, default='fixed')
    value = models.DecimalField('fixed value per unit (by-product) / disposal cost per unit (waste)', default=0, **MONEY)
    cost_to_sell = models.DecimalField('cost to complete and sell per unit (NRV)', default=0, **MONEY)
    unit_cost = models.DecimalField('cost per unit', default=0, **MONEY)

    class Meta:
        ordering = ['bom', 'kind', 'id']


class BomOperation(models.Model):
    bom = models.ForeignKey(Bom, null=True, blank=True, on_delete=models.CASCADE, related_name='operations', verbose_name='bill of materials')
    routing = models.ForeignKey(Routing, null=True, blank=True, on_delete=models.CASCADE, related_name='operations')   # v1.106.5 or of a shared routing
    seq = models.PositiveSmallIntegerField('step', default=10)
    name = models.CharField(max_length=80)
    work_centre = models.ForeignKey(WorkCentre, on_delete=models.PROTECT, related_name='+')
    setup_min = models.DecimalField('set-up (minutes per order)', max_digits=10, decimal_places=2, default=0)
    run_min = models.DecimalField('run (minutes per unit)', max_digits=10, decimal_places=3, default=0)
    # v1.83.4.1
    code = models.CharField('operation code', max_length=20, blank=True)
    yield_pct = models.DecimalField('step yield %', max_digits=6, decimal_places=2, default=100)
    machine = models.ForeignKey(Machine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tool = models.ForeignKey(Tool, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='tool / mould')
    tool_cycles = models.DecimalField('tool cycles per unit', max_digits=10, decimal_places=3, default=1)
    # v1.96.0 (#250) an operation done by a subcontractor
    subcontractor = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    subcontract_cost = models.DecimalField('subcontract cost per unit', default=0, **MONEY)
    # v1.96.0 (#252) routing details
    queue_min = models.DecimalField('queue before (minutes)', max_digits=10, decimal_places=2, default=0)
    move_min = models.DecimalField('move after (minutes)', max_digits=10, decimal_places=2, default=0)
    crew_size = models.DecimalField('crew (people)', max_digits=6, decimal_places=2, default=1)
    overlap_pct = models.DecimalField('the next step may start after % of this one', max_digits=6, decimal_places=2, default=100)
    parallel = models.BooleanField('runs at the same time as the step before', default=False)
    alt_work_centre = models.ForeignKey(WorkCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='alternative work centre')
    instructions = models.TextField('work instructions (shop floor)', blank=True)   # v1.97.0
    cleanup_min = models.DecimalField('clean-up (minutes per order; empty: the work centre\'s)', max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ['bom', 'seq', 'id']


class ProductionOrder(models.Model):
    number = models.CharField(max_length=30, blank=True, db_index=True)
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='item to make')
    bom = models.ForeignKey(Bom, null=True, blank=True, on_delete=models.PROTECT, related_name='orders', verbose_name='bill of materials')
    qty = models.DecimalField('quantity to make', default=1, **QTY)
    done_qty = models.DecimalField('made', default=0, **QTY)
    scrap_qty = models.DecimalField('scrapped', default=0, **QTY)
    warehouse = models.ForeignKey(WAREHOUSE, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    start_date = models.DateField('start', null=True, blank=True)
    due_date = models.DateField('due', null=True, blank=True)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    source = models.CharField(max_length=20, blank=True, help_text='sales, planning or empty')
    source_ref = models.CharField('for (sales order …)', max_length=60, blank=True)
    project = models.ForeignKey('ProjectManagement.Project', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', db_constraint=False)   # v1.93.0 (#165)
    status = models.CharField(max_length=12, choices=MO_STATUS, default='draft')
    unit_cost = models.DecimalField('planned cost per unit', default=0, **MONEY)
    material_cost = models.DecimalField('materials', default=0, **MONEY)
    labour_cost = models.DecimalField('labour and machine', default=0, **MONEY)
    overhead_cost = models.DecimalField('overhead', default=0, **MONEY)
    output_value = models.DecimalField('to stock', default=0, **MONEY)
    variance = models.DecimalField(default=0, **MONEY)
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    # v1.96.0 (#248) the standard cost of one unit when released, and the variances by type at closing
    std_material = models.DecimalField('standard materials per unit', default=0, **MONEY)
    std_labour = models.DecimalField('standard labour and machine per unit', default=0, **MONEY)
    std_overhead = models.DecimalField('standard overhead per unit', default=0, **MONEY)
    std_subcontract = models.DecimalField('standard subcontract per unit', default=0, **MONEY)
    subcontract_cost = models.DecimalField('subcontract', default=0, **MONEY)   # v1.96.0 (#250) the subcontractors' bills
    variances = models.JSONField('variances by type', default=dict, blank=True)
    # v1.96.0 (#251) rework and disassembly orders
    kind = models.CharField('order type', max_length=12, choices=MO_KINDS, default='standard')
    rework_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='reworks', verbose_name='rework of')
    energy_cost = models.DecimalField('energy', default=0, **MONEY)   # v1.96.0 (#258)
    # v1.96.0 (#255) yield control: below the tolerance the order is held for review
    yield_hold = models.BooleanField('held – yield below the tolerance', default=False)
    yield_reason = models.ForeignKey('YieldReason', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='reason for the yield')
    yield_note = models.CharField('yield review', max_length=200, blank=True)
    output_weight = models.DecimalField('weight made (catch weight, kg)', default=0, **QTY)
    # v1.96.0 (#249) picking and put-away
    picked = models.BooleanField('picked to the line', default=False)
    to_put_away = models.DecimalField('output waiting to be put away', default=0, **QTY)
    # v1.97.0 the lot / serial numbers of what is made, backorders, split and merged orders, components at the subcontractor
    lot = models.CharField('lot made', max_length=40, blank=True)
    lot_expiry = models.DateField('lot expiry', null=True, blank=True)
    serials = models.JSONField('serial numbers made', default=list, blank=True)
    backorder_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='backorders', verbose_name='backorder of')
    split_from = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='splits', verbose_name='split from')
    merged_into = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='merged', verbose_name='merged into')
    sub_warehouse = models.ForeignKey(WAREHOUSE, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='components at (subcontractor)')

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or 'Draft production order'


class MaterialLine(models.Model):
    order = models.ForeignKey(ProductionOrder, on_delete=models.CASCADE, related_name='materials')
    component = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+')
    planned = models.DecimalField('planned', default=0, **QTY)
    issued = models.DecimalField(default=0, **QTY)
    value = models.DecimalField('value issued', default=0, **MONEY)
    # v1.83.4.1 – substitutes, potency
    substitute_for = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    potency = models.DecimalField('standard potency %', max_digits=6, decimal_places=2, default=0)
    actual_potency = models.DecimalField('potency of the lot %', max_digits=6, decimal_places=2, default=0)
    note = models.CharField(max_length=160, blank=True)
    std_price = models.DecimalField('standard price when released', default=0, max_digits=18, decimal_places=6)   # v1.96.0 (#248)
    lot = models.CharField('lot issued', max_length=60, blank=True)   # v1.96.0 (#255) yield by raw-material lot
    picked = models.DecimalField('picked to the line', default=0, **QTY)   # v1.96.0 (#249)
    sent = models.DecimalField('at the subcontractor', default=0, **QTY)   # v1.97.0 sent (or delivered direct) to the subcontractor

    class Meta:
        ordering = ['order', 'id']


class OperationLine(models.Model):
    order = models.ForeignKey(ProductionOrder, on_delete=models.CASCADE, related_name='operations')
    seq = models.PositiveSmallIntegerField('step', default=10)
    name = models.CharField(max_length=80)
    work_centre = models.ForeignKey(WorkCentre, on_delete=models.PROTECT, related_name='+')
    planned_min = models.DecimalField('planned (minutes)', max_digits=12, decimal_places=2, default=0)
    actual_min = models.DecimalField('actual (minutes)', max_digits=12, decimal_places=2, default=0)
    cost = models.DecimalField('cost absorbed', default=0, **MONEY)
    done = models.BooleanField(default=False)
    # v1.83.4.1
    code = models.CharField('operation code', max_length=20, blank=True)
    machine = models.ForeignKey(Machine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tool = models.ForeignKey(Tool, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tool_cycles = models.DecimalField('tool cycles per unit', max_digits=10, decimal_places=3, default=1)
    # v1.83.4.2 finite schedule
    sched_start = models.DateTimeField('scheduled start', null=True, blank=True)
    sched_end = models.DateTimeField('scheduled end', null=True, blank=True)
    # v1.96.0 (#250) a subcontracted operation: the subcontractor, the cost per unit and its purchase order
    subcontractor = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    subcontract_cost = models.DecimalField('subcontract cost per unit', default=0, **MONEY)
    po_number = models.CharField('subcontract purchase order', max_length=30, blank=True)
    queue_min = models.DecimalField('queue (minutes)', max_digits=10, decimal_places=2, default=0)   # v1.96.0 (#252)
    move_min = models.DecimalField('move (minutes)', max_digits=10, decimal_places=2, default=0)
    crew_size = models.DecimalField('crew', max_digits=6, decimal_places=2, default=1)
    overlap_pct = models.DecimalField('next step after %', max_digits=6, decimal_places=2, default=100)
    parallel = models.BooleanField(default=False)
    alt_work_centre = models.ForeignKey(WorkCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['order', 'seq', 'id']


class TimeLog(models.Model):
    """v1.83.4.1: operation time on a machine by an operator – run and stop minutes, good and rejected units (for OEE)"""
    order = models.ForeignKey('ProductionOrder', on_delete=models.CASCADE, related_name='timelogs')
    operation = models.ForeignKey(OperationLine, null=True, blank=True, on_delete=models.SET_NULL, related_name='logs')
    machine = models.ForeignKey(Machine, null=True, blank=True, on_delete=models.SET_NULL, related_name='logs')
    operator = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    date = models.DateField()
    run_min = models.DecimalField('run (minutes)', max_digits=12, decimal_places=2, default=0)
    down_min = models.DecimalField('stopped (minutes)', max_digits=12, decimal_places=2, default=0)
    good_qty = models.DecimalField('good', default=0, **QTY)
    reject_qty = models.DecimalField('rejected', default=0, **QTY)
    # v1.93.0 (#166) clock on / off, the cost at the operator's payroll rate, the piece-rate pay
    started_at = models.DateTimeField('clocked on', null=True, blank=True)
    ended_at = models.DateTimeField('clocked off', null=True, blank=True)
    labour_cost = models.DecimalField('cost at the payroll rate', default=0, **MONEY)
    piece_amount = models.DecimalField('piece rate and incentive', default=0, **MONEY)
    pay_run = models.ForeignKey('PieceRun', null=True, blank=True, on_delete=models.SET_NULL, related_name='logs')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return f'{self.order.number} {self.date:%d/%m/%Y} {self.operator or ""}'.strip()


class PieceRun(models.Model):
    """v1.93.0 (#166) the piece-rate and incentive pay of a month: calculated from the time logs, approved by the production manager, sent to
    Payroll › Monthly inputs"""
    month = models.DateField(unique=True, help_text='the first day of the payroll month')
    status = models.CharField(max_length=10, choices=(('draft', 'Calculated'), ('approved', 'Approved'), ('sent', 'Sent to payroll')), default='draft')
    total = models.DecimalField(default=0, **MONEY)
    lines = models.JSONField(default=list, blank=True, help_text='[{employee, name, units, amount}]')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-month']

    def __str__(self):
        return f'Piece rate {self.month:%m/%Y}'


class EngineeringChange(models.Model):
    """v1.83.4.1: a controlled change of a bill – a new draft version, approved, then applied from a date (the old version ends the day before)"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    bom = models.ForeignKey('Bom', on_delete=models.PROTECT, related_name='changes', verbose_name='bill of materials')
    new_bom = models.ForeignKey('Bom', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='new version')
    title = models.CharField(max_length=120)
    reason = models.CharField(max_length=10, choices=(('cost', 'Cost reduction'), ('quality', 'Quality'), ('supplier', 'Supplier / material'),
                                                     ('customer', 'Customer request'), ('regulation', 'Regulation / safety'), ('other', 'Other')), default='quality')
    description = models.TextField(blank=True)
    effective = models.DateField('effective from', null=True, blank=True)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('applied', 'Applied'),
                                                     ('rejected', 'Rejected')), default='draft')
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.number} {self.title}'.strip()


class Movement(models.Model):
    """what happened on the shop floor: materials issued / returned, output, scrap, time – with the Inventory document and the value"""
    order = models.ForeignKey(ProductionOrder, on_delete=models.CASCADE, related_name='movements')
    kind = models.CharField(max_length=12, choices=(('issue', 'Materials issued'), ('return', 'Materials returned'), ('output', 'Output to stock'),
                                                    ('scrap', 'Scrap'), ('time', 'Operation time'), ('close', 'Closing variance'),
                                                    ('subcontract', 'Subcontractor\'s bill'), ('energy', 'Energy')))   # v1.96.0
    date = models.DateField()
    qty = models.DecimalField(default=0, **QTY)
    value = models.DecimalField(default=0, **MONEY)
    document = models.CharField(max_length=40, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']


class Plan(models.Model):
    """a planning run: what to make (production orders) and what to buy (purchase requests) for the sales orders and the reorder points"""
    number = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    horizon = models.DateField('demand up to', null=True, blank=True)
    rows = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, choices=(('draft', 'Suggested'), ('done', 'Orders made')), default='draft')
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Planning run'


# ------------------------------------------------------------------ v1.83.4.2 planning: item policies, forecasts, master schedule, MRP
LOT_RULES = (('lfl', 'Lot for lot'), ('fixed', 'Fixed quantity'), ('eoq', 'Economic order quantity'), ('poq', 'Period order quantity (days)'),
             ('min_max', 'Up to the maximum'))


class ItemPlan(models.Model):
    """how an item is planned: make or buy, lot size, safety stock, lead time, time fences"""
    product = models.OneToOneField(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    make_or_buy = models.CharField('make or buy', max_length=4, choices=(('make', 'Make'), ('buy', 'Buy')), default='make')
    lot_rule = models.CharField('lot size', max_length=8, choices=LOT_RULES, default='lfl')
    fixed_qty = models.DecimalField('fixed quantity', default=0, **QTY)
    min_qty = models.DecimalField('minimum quantity', default=0, **QTY)
    max_qty = models.DecimalField('maximum (up to)', default=0, **QTY)
    multiple = models.DecimalField('in multiples of', default=0, **QTY)
    period_days = models.PositiveSmallIntegerField('period (days, period order quantity)', default=7)
    order_cost = models.DecimalField('cost of one order (EOQ)', default=0, **MONEY)
    holding_pct = models.DecimalField('holding cost % a year (EOQ)', max_digits=6, decimal_places=2, default=20)
    annual_demand = models.DecimalField('demand a year (EOQ; empty: the forecasts of 12 months)', null=True, blank=True, **QTY)
    safety_stock = models.DecimalField('safety stock', default=0, **QTY)
    lead_days = models.PositiveSmallIntegerField('lead time (days)', default=0)
    demand_fence = models.PositiveSmallIntegerField('demand time fence (days: orders only, no forecast)', default=0)
    planning_fence = models.PositiveSmallIntegerField('planning time fence (days: no new proposals – the planner decides)', default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['product']

    def __str__(self):
        return str(self.product)


class Forecast(models.Model):
    """the expected sales of an item in a month (consumed by the sales orders of the month)"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    month = models.DateField(help_text='the first day of the month')
    qty = models.DecimalField('quantity', default=0, **QTY)
    note = models.CharField(max_length=120, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['month', 'product']
        unique_together = (('product', 'month'),)


class MpsEntry(models.Model):
    """the master production schedule of an end item: what will be made, by date (replaces its forecast in planning)"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    date = models.DateField()
    qty = models.DecimalField('quantity', default=0, **QTY)
    firm = models.BooleanField('firm', default=False)
    note = models.CharField(max_length=120, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['date', 'product']


class MrpRun(models.Model):
    number = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    horizon = models.DateField('demand up to', null=True, blank=True)
    mode = models.CharField(max_length=10, choices=(('regen', 'Regenerative (every item)'), ('net', 'Net change (items changed since the last run)')), default='regen')
    items = models.PositiveIntegerField('items planned', default=0)
    status = models.CharField(max_length=10, choices=(('done', 'Planned'), ('superseded', 'Superseded')), default='done')
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or 'MRP run'


class Proposal(models.Model):
    """a planned order of an MRP run: make (a production order) or buy (a purchase request), with what it is for (pegging)"""
    run = models.ForeignKey(MrpRun, on_delete=models.CASCADE, related_name='proposals')
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='item')
    kind = models.CharField(max_length=4, choices=(('make', 'Make'), ('buy', 'Buy')))
    qty = models.DecimalField('quantity', default=0, **QTY)
    need = models.DecimalField('net requirement', default=0, **QTY)
    start = models.DateField('start / order by')
    due = models.DateField('needed on')
    level = models.PositiveSmallIntegerField('low-level code', default=0)
    pegging = models.JSONField('for', default=list, blank=True)
    inside_fence = models.BooleanField('inside the planning fence', default=False)
    status = models.CharField(max_length=10, choices=(('proposed', 'Proposed'), ('firm', 'Firm'), ('done', 'Order made'), ('ignored', 'Ignored')), default='proposed')
    order_ref = models.CharField('order made', max_length=40, blank=True)

    class Meta:
        ordering = ['level', 'due', 'id']

    def __str__(self):
        return f'{self.get_kind_display()} {self.product} × {self.qty:g}'


class MrpMessage(models.Model):
    """what the planner should act on: expedite, reduce or cancel an order, a start date passed, below safety stock, no bill"""
    run = models.ForeignKey(MrpRun, on_delete=models.CASCADE, related_name='messages')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    kind = models.CharField(max_length=10, choices=(('expedite', 'Expedite'), ('cancel', 'Reduce or cancel'), ('late', 'Start date passed'),
                                                   ('fence', 'Inside the planning fence'), ('safety', 'Below safety stock'), ('no_bom', 'No bill of materials'),
                                                   ('capacity', 'Over capacity')))
    text = models.CharField(max_length=255)
    ref = models.CharField('order', max_length=40, blank=True)
    date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['kind', 'date', 'id']



class ScrapReason(models.Model):
    """v1.96.0 (#254) why something was scrapped"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    category = models.CharField(max_length=12, choices=(('material', 'Material'), ('machine', 'Machine'), ('method', 'Method'), ('man', 'Operator'),
                                                        ('measurement', 'Measurement'), ('other', 'Other')), default='other')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class ScrapReport(models.Model):
    """v1.96.0 (#254) scrap reported on the shop floor with the reason, who and where, and what is done with it"""
    number = models.CharField(max_length=30, blank=True)
    order = models.ForeignKey(ProductionOrder, null=True, blank=True, on_delete=models.SET_NULL, related_name='scrap_reports')
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='item scrapped')
    qty = models.DecimalField(default=1, **QTY)
    date = models.DateField()
    reason = models.ForeignKey(ScrapReason, on_delete=models.PROTECT, related_name='reports')
    operator = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    machine = models.ForeignKey(Machine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    in_stock = models.BooleanField('the item is in stock (scrapped from the warehouse)', default=False)
    decision = models.CharField(max_length=12, choices=SCRAP_DECISIONS, blank=True)
    target = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='scrap / lower-grade item')
    target_value = models.DecimalField('value per unit of the scrap / lower-grade item', default=0, **MONEY)
    supplier = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='supplier (return)')
    cost = models.DecimalField('cost of the scrap', default=0, **MONEY)
    recovered = models.DecimalField('value recovered', default=0, **MONEY)
    status = models.CharField(max_length=10, choices=(('open', 'To decide'), ('done', 'Decided')), default='open')
    result = models.CharField(max_length=200, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Scrap {self.pk}'


class MachineReading(models.Model):
    """v1.96.0 (#258) a machine's running-hours and energy meters on a date"""
    machine = models.ForeignKey(Machine, on_delete=models.CASCADE, related_name='readings')
    date = models.DateField()
    hours = models.DecimalField('running hours meter', max_digits=12, decimal_places=2, default=0)
    kwh = models.DecimalField('energy meter (kWh)', max_digits=14, decimal_places=2, default=0)
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['machine', '-date', '-id']


class SecretView(models.Model):
    """v1.96.0 (#259) every opening of a secret formula"""
    bom = models.ForeignKey(Bom, on_delete=models.CASCADE, related_name='views')
    user = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name='+')
    what = models.CharField(max_length=60)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at']



# ------------------------------------------------------------------ v1.96.0 (#255) yield control
class LossCategory(models.Model):
    """a process loss with its expected % (evaporation, trimming, spillage …)"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    expected_pct = models.DecimalField('expected loss %', max_digits=6, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class YieldReason(models.Model):
    """why a batch yielded less (or more) than expected"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class LossRecord(models.Model):
    """the loss recorded on a batch by category"""
    order = models.ForeignKey(ProductionOrder, on_delete=models.CASCADE, related_name='losses')
    category = models.ForeignKey(LossCategory, on_delete=models.PROTECT, related_name='records')
    qty = models.DecimalField('quantity lost', default=0, **QTY)
    date = models.DateField()
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['-date', '-id']


# ------------------------------------------------------------------ v1.96.0 (#253) quality management
class InspectionPlan(models.Model):
    """what is checked on an item at receipt, during production or at the end: characteristics with their limits and the sampling"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    stage = models.CharField(max_length=10, choices=(('receipt', 'At receipt'), ('process', 'In process'), ('final', 'Final')), default='final')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.CASCADE, related_name='+', help_text='Empty: every item of the category')
    category = models.ForeignKey('ZeoMasters.ProductCategory', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    sampling = models.CharField(max_length=6, choices=(('all', 'Every unit'), ('fixed', 'A fixed number'), ('pct', 'A %')), default='fixed')
    sample = models.DecimalField('sample (number or %)', default=1, **QTY)
    characteristics = models.JSONField(default=list, blank=True, help_text='[{"name": "Length", "kind": "number", "min": 99.5, "max": 100.5, "unit": "mm"}, '
                                                                           '{"name": "Finish", "kind": "check"}]')
    hold_on_fail = models.BooleanField('hold the lot when it fails', default=True)
    is_active = models.BooleanField(default=True)
    # v1.97.0 quality control points: started on their own at the receipt / the operation / the output, how often, whether they stop the work
    auto = models.BooleanField('start on its own (receipt, operation, output)', default=False)
    operation_code = models.CharField('in process: at the operation (code; empty: every operation)', max_length=20, blank=True)
    work_centre = models.ForeignKey(WorkCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='in process: at the work centre')
    frequency = models.CharField(max_length=8, default='every', choices=(('every', 'Every time'), ('nth', 'Every n-th time'), ('random', 'Randomly, % of the time'),
                                                                         ('days', 'Once every n days')))
    freq_n = models.PositiveSmallIntegerField('n (times / % / days)', default=1)
    counter = models.PositiveIntegerField('times seen', default=0)
    last_on = models.DateField('last started', null=True, blank=True)
    blocking = models.BooleanField('the work waits until it has passed', default=True)
    team = models.ForeignKey('QualityTeam', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='quality team (alerts)')
    instructions = models.TextField('instructions for the inspector', blank=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Inspection(models.Model):
    number = models.CharField(max_length=30, blank=True)
    plan = models.ForeignKey(InspectionPlan, on_delete=models.PROTECT, related_name='inspections')
    order = models.ForeignKey(ProductionOrder, null=True, blank=True, on_delete=models.SET_NULL, related_name='inspections')
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+')
    lot = models.CharField(max_length=60, blank=True)
    reference = models.CharField('receipt / document', max_length=60, blank=True)
    qty = models.DecimalField('quantity of the lot', default=0, **QTY)
    sample = models.DecimalField('sampled', default=0, **QTY)
    results = models.JSONField(default=list, blank=True, help_text='[{"name": "Length", "value": 100.2}, {"name": "Finish", "ok": true}]')
    result = models.CharField(max_length=8, choices=(('open', 'To check'), ('pass', 'Passed'), ('fail', 'Failed')), default='open')
    inspector = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    date = models.DateField()
    note = models.CharField(max_length=200, blank=True)
    operation = models.ForeignKey(OperationLine, null=True, blank=True, on_delete=models.SET_NULL, related_name='inspections')   # v1.97.0
    trigger = models.CharField('started by', max_length=10, default='manual', choices=(('manual', 'By hand'), ('receipt', 'The receipt'), ('operation', 'The operation'),
                                                                                       ('output', 'The output')))
    blocking = models.BooleanField('the work waits for it', default=False)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Inspection {self.pk}'


class Nonconformance(models.Model):
    """a non-conformance with its corrective and preventive actions (CAPA); serious ones are also recorded in ZEO HSE"""
    number = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    source = models.CharField(max_length=10, choices=(('inspection', 'Inspection'), ('production', 'Production'), ('supplier', 'Supplier'), ('customer', 'Customer complaint')),
                              default='inspection')
    inspection = models.ForeignKey(Inspection, null=True, blank=True, on_delete=models.SET_NULL, related_name='ncrs')
    order = models.ForeignKey(ProductionOrder, null=True, blank=True, on_delete=models.SET_NULL, related_name='ncrs')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    lot = models.CharField(max_length=60, blank=True)
    severity = models.CharField(max_length=8, choices=(('minor', 'Minor'), ('major', 'Major'), ('critical', 'Critical')), default='minor')
    description = models.TextField()
    disposition = models.CharField(max_length=12, blank=True, choices=(('use_as_is', 'Use as is'), ('rework', 'Rework'), ('scrap', 'Scrap'), ('return', 'Return to supplier')))
    root_cause = models.TextField('root cause', blank=True)
    actions = models.JSONField('corrective and preventive actions', default=list, blank=True, help_text='[{"action": "…", "kind": "corrective", "owner": "…", "due": "2026-12-01", "done": false}]')
    hse_ref = models.CharField('ZEO HSE record', max_length=40, blank=True)
    status = models.CharField(max_length=10, choices=(('open', 'Open'), ('capa', 'Actions in progress'), ('closed', 'Closed')), default='open')
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'NCR {self.pk}'


class RetainedSample(models.Model):
    """a sample of a batch kept for later checks, until a date"""
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+')
    order = models.ForeignKey(ProductionOrder, null=True, blank=True, on_delete=models.SET_NULL, related_name='samples')
    lot = models.CharField(max_length=60, blank=True)
    qty = models.DecimalField(default=1, **QTY)
    location = models.CharField('kept at', max_length=80, blank=True)
    taken_on = models.DateField()
    keep_until = models.DateField()
    status = models.CharField(max_length=10, choices=(('kept', 'Kept'), ('tested', 'Tested'), ('disposed', 'Disposed')), default='kept')
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['keep_until', 'id']


# ------------------------------------------------------------------ v1.96.0 (#256) planning: what-if versions, forecast accuracy
class PlanVersion(models.Model):
    """a what-if copy of the planned orders of an MRP run, changed and compared with the live plan"""
    name = models.CharField(max_length=80)
    run = models.ForeignKey('MrpRun', on_delete=models.CASCADE, related_name='versions')
    rows = models.JSONField(default=list, blank=True, help_text='[{"product": id, "kind": "make", "qty": 10, "due": "2026-12-01"}]')
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.name


# ------------------------------------------------------------------ v1.96.0 international options (#260 – #262)
class DdmrpBuffer(models.Model):
    """(#260) a demand-driven buffer: zones from the average daily usage, the decoupled lead time and the lead-time / variability factors"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    adu = models.DecimalField('average daily usage (empty: from the last 90 days)', null=True, blank=True, **QTY)
    dlt = models.DecimalField('decoupled lead time (days)', default=10, max_digits=8, decimal_places=2)
    lt_factor = models.DecimalField('lead time factor (0.2 long – 0.7 short)', default=Decimal('0.5'), max_digits=4, decimal_places=2)
    var_factor = models.DecimalField('variability factor (0.2 low – 0.7 high)', default=Decimal('0.5'), max_digits=4, decimal_places=2)
    moq = models.DecimalField('minimum order quantity', default=0, **QTY)
    order_cycle = models.DecimalField('order cycle (days)', default=0, max_digits=8, decimal_places=2)
    zones = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['product']

    def __str__(self):
        return f'Buffer {self.product}'


class KanbanLoop(models.Model):
    """(#260) a kanban loop: cards of a container quantity; an empty card is a signal to make (production order) or to buy (purchase order)"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    container_qty = models.DecimalField('quantity per card', default=1, **QTY)
    cards = models.PositiveSmallIntegerField('cards in the loop', default=3)
    source = models.CharField(max_length=6, choices=(('make', 'Make'), ('buy', 'Buy'), ('move', 'Move from another warehouse')), default='make')
    supplier = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    from_warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='from warehouse')
    empty = models.PositiveSmallIntegerField('empty cards (signalled)', default=0)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f'Kanban {self.product}'


class KanbanSignal(models.Model):
    loop = models.ForeignKey(KanbanLoop, on_delete=models.CASCADE, related_name='signals')
    at = models.DateTimeField(auto_now_add=True)
    qty = models.DecimalField(**QTY)
    document = models.CharField('order made', max_length=40, blank=True)
    status = models.CharField(max_length=8, choices=(('open', 'Ordered'), ('filled', 'Card back full')), default='open')

    class Meta:
        ordering = ['-at']


class MachineSignal(models.Model):
    """(#261) machine data from the shop floor (PLC / IoT gateway): state and counters"""
    machine = models.ForeignKey(Machine, on_delete=models.CASCADE, related_name='signals')
    at = models.DateTimeField(db_index=True)
    state = models.CharField(max_length=6, choices=(('run', 'Running'), ('idle', 'Idle'), ('down', 'Stopped'), ('setup', 'Set-up')))
    count = models.DecimalField('parts made since the last signal', default=0, **QTY)
    reject = models.DecimalField('parts rejected since the last signal', default=0, **QTY)
    code = models.CharField('stop / alarm code', max_length=30, blank=True)

    class Meta:
        ordering = ['machine', 'at']


class ItemRevision(models.Model):
    """(#261) PLM: the engineering revisions of an item with its drawings / CAD files; releasing one makes the one before obsolete"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    revision = models.CharField(max_length=10)
    description = models.CharField(max_length=200, blank=True)
    cad_file = models.FileField('drawing / CAD file', upload_to='mfg_cad/%Y/%m/', null=True, blank=True)
    bom = models.ForeignKey(Bom, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='bill of this revision')
    status = models.CharField(max_length=10, choices=(('draft', 'In design'), ('review', 'In review'), ('released', 'Released'), ('obsolete', 'Obsolete')), default='draft')
    released_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['product', '-id']
        unique_together = (('product', 'revision'),)

    def __str__(self):
        return f'{self.product} rev {self.revision}'


class EtoJob(models.Model):
    """(#261) engineer to order: a one-off product designed for the customer – engineering, buying and making against its budget"""
    number = models.CharField(max_length=30, blank=True)
    name = models.CharField(max_length=120)
    customer = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    sales_ref = models.CharField('sales order', max_length=40, blank=True)
    project = models.ForeignKey('ProjectManagement.Project', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', db_constraint=False)
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='item designed')
    bom = models.ForeignKey(Bom, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='design bill')
    stage = models.CharField(max_length=12, choices=(('engineering', 'Engineering'), ('procurement', 'Buying'), ('production', 'Production'), ('delivered', 'Delivered')),
                             default='engineering')
    budget = models.DecimalField('cost budget', default=0, **MONEY)
    engineering_hours = models.DecimalField('engineering hours', default=0, max_digits=10, decimal_places=2)
    engineering_rate = models.DecimalField('engineering cost per hour', default=0, **MONEY)
    due_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or self.name


class BatchRecord(models.Model):
    """(#262) electronic batch record (21 CFR Part 11): the steps of a batch executed and signed electronically, every entry in a hash chain"""
    order = models.OneToOneField(ProductionOrder, on_delete=models.CASCADE, related_name='batch_record')
    steps = models.JSONField(default=list, blank=True, help_text='[{"step": 1, "instruction": "Weigh API", "expect": "10.0 ± 0.1 kg", "verify": true}]')
    status = models.CharField(max_length=10, choices=(('open', 'In execution'), ('review', 'For QA review'), ('released', 'Released by QA'), ('rejected', 'Rejected')), default='open')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'EBR {self.order}'


class BatchEntry(models.Model):
    record = models.ForeignKey(BatchRecord, on_delete=models.CASCADE, related_name='entries')
    step = models.PositiveSmallIntegerField()
    value = models.CharField('result recorded', max_length=200, blank=True)
    meaning = models.CharField(max_length=12, choices=(('performed', 'Performed by'), ('verified', 'Verified by'), ('reviewed', 'Reviewed by'), ('approved', 'Approved by')))
    user = models.ForeignKey(USER, on_delete=models.PROTECT, related_name='+')
    signed_name = models.CharField('name of the signer', max_length=150)
    at = models.DateTimeField()
    prev_hash = models.CharField(max_length=64, blank=True)
    hash = models.CharField(max_length=64)

    class Meta:
        ordering = ['record', 'id']


class SubstanceDeclaration(models.Model):
    """(#262) a substance in an item (supplier declaration): for RoHS and the REACH candidate list (SVHC)"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    substance = models.CharField(max_length=120)
    cas = models.CharField('CAS number', max_length=20, blank=True)
    ppm = models.DecimalField('concentration (ppm by weight)', default=0, max_digits=12, decimal_places=2)
    svhc = models.BooleanField('on the REACH candidate list (SVHC)', default=False)
    rohs = models.CharField('RoHS substance', max_length=6, blank=True, choices=(('', '—'), ('Pb', 'Lead'), ('Hg', 'Mercury'), ('Cd', 'Cadmium'), ('CrVI', 'Hexavalent chromium'),
                                                                               ('PBB', 'PBB'), ('PBDE', 'PBDE'), ('DEHP', 'DEHP'), ('BBP', 'BBP'), ('DBP', 'DBP'), ('DIBP', 'DIBP')))
    source = models.CharField('declared by', max_length=120, blank=True)

    class Meta:
        ordering = ['product', 'substance']


class ActivityPool(models.Model):
    """(#262) activity-based costing: the cost of an activity (set-ups, inspections, material moves …) shared by its cost driver"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    driver = models.CharField('cost driver', max_length=60, help_text='set-ups, inspections, moves, purchase orders …')
    cost = models.DecimalField('cost of the period', default=0, **MONEY)
    accounts = models.CharField('or from the GL accounts (codes, comma separated)', max_length=200, blank=True)
    capacity = models.DecimalField('driver quantity of the period', default=0, **QTY)

    def __str__(self):
        return f'{self.code} {self.name}'


class ActivityUse(models.Model):
    pool = models.ForeignKey(ActivityPool, on_delete=models.CASCADE, related_name='uses')
    order = models.ForeignKey(ProductionOrder, null=True, blank=True, on_delete=models.CASCADE, related_name='activities')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    date = models.DateField()
    qty = models.DecimalField('driver quantity used', **QTY)
    cost = models.DecimalField(default=0, **MONEY)

    class Meta:
        ordering = ['-date', '-id']


# ------------------------------------------------------------------ v1.97.0 work centres: time off, capacity per item; MTBF / MTTR come from the downtime
class WorkCentreTimeOff(models.Model):
    """a work centre is closed: a holiday, a shutdown, maintenance of the whole line – no work is scheduled in it"""
    work_centre = models.ForeignKey(WorkCentre, on_delete=models.CASCADE, related_name='time_off')
    start = models.DateTimeField()
    end = models.DateTimeField()
    reason = models.CharField(max_length=12, default='holiday', choices=(('holiday', 'Public holiday'), ('shutdown', 'Shutdown'), ('maintenance', 'Maintenance'),
                                                                         ('other', 'Other')))
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['work_centre', 'start']

    def __str__(self):
        return f'{self.work_centre.code} {self.start:%d/%m/%Y %H:%M} – {self.end:%d/%m/%Y %H:%M}'


class WorkCentreCapacity(models.Model):
    """how many units of an item a work centre does in one cycle, with its own set-up and clean-up – the operation time of the item there"""
    work_centre = models.ForeignKey(WorkCentre, on_delete=models.CASCADE, related_name='capacities')
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    units_per_cycle = models.DecimalField('units per cycle', default=1, **QTY)
    cycle_min = models.DecimalField('cycle (minutes)', max_digits=10, decimal_places=2, default=0)
    setup_min = models.DecimalField('set-up (minutes)', max_digits=10, decimal_places=2, default=0)
    cleanup_min = models.DecimalField('clean-up (minutes)', max_digits=10, decimal_places=2, default=0)

    class Meta:
        ordering = ['work_centre', 'product']
        unique_together = (('work_centre', 'product'),)

    def __str__(self):
        return f'{self.work_centre.code} {self.product}'


# ------------------------------------------------------------------ v1.97.0 shop floor: operators by PIN, the steps of an operation and their results
class ShopOperator(models.Model):
    """an employee who signs in on the shop floor tablet with a PIN (kept as a hash)"""
    employee = models.OneToOneField(EMP, on_delete=models.CASCADE, related_name='+')
    pin_hash = models.CharField(max_length=128, blank=True)
    badge = models.CharField('badge (scanned instead of the PIN)', max_length=40, blank=True)
    wrong = models.PositiveSmallIntegerField('wrong PINs', default=0)
    locked = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    last_in = models.DateTimeField('last signed in', null=True, blank=True)

    class Meta:
        ordering = ['employee']

    def __str__(self):
        e = self.employee
        return f'{e.emp_code} {e.emp_first_name} {e.emp_last_name or ""}'.strip()


STEP_KINDS = (('instruction', 'Instruction (read and confirm)'), ('check', 'Check (pass / fail)'), ('measure', 'Measure (a value within limits)'),
              ('photo', 'Take a photo'), ('text', 'Note something'), ('lot', 'Register the lot / serial of a component'))


class OperationStep(models.Model):
    """a step of an operation the operator does on the shop floor: read, check, measure, take a photo …"""
    operation = models.ForeignKey(BomOperation, on_delete=models.CASCADE, related_name='steps')
    seq = models.PositiveSmallIntegerField('step', default=10)
    kind = models.CharField(max_length=12, choices=STEP_KINDS, default='instruction')
    title = models.CharField(max_length=120)
    text = models.TextField('what to do', blank=True)
    min_value = models.DecimalField('minimum', null=True, blank=True, max_digits=16, decimal_places=4)
    max_value = models.DecimalField('maximum', null=True, blank=True, max_digits=16, decimal_places=4)
    unit = models.CharField(max_length=20, blank=True)
    component = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='component (lot step)')
    required = models.BooleanField('must be done before the operation is finished', default=True)
    alert_on_fail = models.BooleanField('a failed check raises a quality alert', default=True)

    class Meta:
        ordering = ['operation', 'seq', 'id']

    def __str__(self):
        return f'{self.seq} {self.title}'


class StepResult(models.Model):
    """what the operator recorded for a step of an order's operation"""
    operation = models.ForeignKey(OperationLine, on_delete=models.CASCADE, related_name='step_results')
    step = models.ForeignKey(OperationStep, on_delete=models.CASCADE, related_name='results')
    value = models.DecimalField(null=True, blank=True, max_digits=16, decimal_places=4)
    text = models.CharField(max_length=200, blank=True)
    ok = models.BooleanField(default=True)
    operator = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['operation', 'step__seq', 'id']


# ------------------------------------------------------------------ v1.97.0 quality alerts and teams
class QualityTeam(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    members = models.ManyToManyField(USER, blank=True, related_name='+')
    email = models.CharField('e-mail of the team', max_length=120, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


ALERT_STAGES = (('new', 'New'), ('confirmed', 'Confirmed'), ('in_progress', 'Being solved'), ('solved', 'Solved'), ('closed', 'Closed'))


class QualityAlert(models.Model):
    """a quality problem raised on the shop floor, from a failed check or by anyone – a team works on it stage by stage"""
    number = models.CharField(max_length=30, blank=True)
    title = models.CharField(max_length=160)
    date = models.DateField()
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='item')
    order = models.ForeignKey(ProductionOrder, null=True, blank=True, on_delete=models.SET_NULL, related_name='alerts')
    operation = models.ForeignKey(OperationLine, null=True, blank=True, on_delete=models.SET_NULL, related_name='alerts')
    work_centre = models.ForeignKey(WorkCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    inspection = models.ForeignKey('Inspection', null=True, blank=True, on_delete=models.SET_NULL, related_name='alerts')
    lot = models.CharField(max_length=60, blank=True)
    team = models.ForeignKey(QualityTeam, null=True, blank=True, on_delete=models.SET_NULL, related_name='alerts')
    responsible = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    priority = models.CharField(max_length=6, default='normal', choices=(('low', 'Low'), ('normal', 'Normal'), ('high', 'High'), ('urgent', 'Urgent')))
    stage = models.CharField(max_length=12, choices=ALERT_STAGES, default='new')
    description = models.TextField(blank=True)
    root_cause = models.TextField('root cause', blank=True)
    corrective = models.TextField('corrective action', blank=True)
    preventive = models.TextField('preventive action', blank=True)
    raised_by = models.CharField('raised by', max_length=120, blank=True)
    closed_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Alert {self.pk}'


# ------------------------------------------------------------------ v1.97.0 resource planning: roles, people and equipment, the shifts planned
class PlanRole(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    colour = models.CharField(max_length=7, default='#3b82f6')
    cost_per_hour = models.DecimalField('cost per hour', default=0, **MONEY)
    work_centre = models.ForeignKey(WorkCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='production: the operations at')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class PlanResource(models.Model):
    """who (an employee) or what (a machine, a vehicle, a room …) is planned, with the roles it can take"""
    kind = models.CharField(max_length=10, default='employee', choices=(('employee', 'Employee'), ('equipment', 'Equipment / material')))
    employee = models.OneToOneField(EMP, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    machine = models.ForeignKey(Machine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    name = models.CharField('name (equipment)', max_length=80, blank=True)
    roles = models.ManyToManyField(PlanRole, blank=True, related_name='resources')
    default_role = models.ForeignKey(PlanRole, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    week_hours = models.DecimalField('hours a week (contract; 0: the set-up)', max_digits=6, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['kind', 'name', 'id']

    def __str__(self):
        if self.employee_id:
            e = self.employee
            return f'{e.emp_first_name} {e.emp_last_name or ""}'.strip()
        return self.name or (str(self.machine) if self.machine_id else f'Resource {self.pk}')


class PlanService(models.Model):
    """selling this item asks for hours of a role per unit (a service, an installation …): a confirmed sales order gives shifts to plan"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item sold')
    role = models.ForeignKey(PlanRole, on_delete=models.CASCADE, related_name='+')
    hours_per_unit = models.DecimalField('hours per unit', max_digits=10, decimal_places=2, default=1)

    class Meta:
        ordering = ['product', 'role']
        unique_together = (('product', 'role'),)


class PlanNeed(models.Model):
    """hours of a role a project (or anything else) needs between two dates – spread over shifts by the planner"""
    project = models.ForeignKey('ProjectManagement.Project', null=True, blank=True, on_delete=models.CASCADE, related_name='+', db_constraint=False)
    role = models.ForeignKey(PlanRole, on_delete=models.CASCADE, related_name='needs')
    hours = models.DecimalField(max_digits=10, decimal_places=2)
    date_from = models.DateField('from')
    date_to = models.DateField('to')
    note = models.CharField(max_length=120, blank=True)
    planned = models.DecimalField('hours planned', max_digits=10, decimal_places=2, default=0)

    class Meta:
        ordering = ['date_from', 'id']


SLOT_SOURCES = (('manual', 'Planned by hand'), ('sales', 'Sales order'), ('project', 'Project'), ('production', 'Production order'))


class PlanSlot(models.Model):
    """a shift of work: a resource (empty: open, to be taken) in a role from start to end, for a sales order, a project or a production order"""
    resource = models.ForeignKey(PlanResource, null=True, blank=True, on_delete=models.SET_NULL, related_name='slots')
    role = models.ForeignKey(PlanRole, null=True, blank=True, on_delete=models.SET_NULL, related_name='slots')
    start = models.DateTimeField()
    end = models.DateTimeField()
    hours = models.DecimalField('hours', max_digits=8, decimal_places=2, default=0)
    source = models.CharField(max_length=10, choices=SLOT_SOURCES, default='manual')
    sales_ref = models.CharField('sales order', max_length=30, blank=True)
    project = models.ForeignKey('ProjectManagement.Project', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', db_constraint=False)
    order = models.ForeignKey(ProductionOrder, null=True, blank=True, on_delete=models.SET_NULL, related_name='slots', verbose_name='production order')
    need = models.ForeignKey(PlanNeed, null=True, blank=True, on_delete=models.SET_NULL, related_name='slots')
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('published', 'Published')))
    repeat_weeks = models.PositiveSmallIntegerField('repeat every week for (weeks)', default=0)
    note = models.CharField(max_length=160, blank=True)

    class Meta:
        ordering = ['start', 'id']

    def __str__(self):
        return f'{self.role or ""} {self.start:%d/%m %H:%M} {self.resource or "open"}'.strip()
