"""ZEO Job Costing (v1.94.0) – the cost and profit of every job on the shared ZEO project.

A job is a ProjectManagement.Project with a JobProfile here (linked by its id – no migration in the core apps). Every cost and revenue that
reaches a job is one row of the job cost ledger (JobCostEntry), rebuilt from the documents of the other apps (purchase orders, supplier
bills, stock issues, approved timesheets, project expenses, journals); reports, the dashboard and the budget control read only that ledger.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models

from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, PackItem, SequenceBase

USER = settings.AUTH_USER_MODEL
BRANCH = 'OrganisationManager.brnch_mstr'
PARTNER = 'ZeoMasters.Partner'
PRODUCT = 'ZeoMasters.Product'
EMP = 'EmpManagement.emp_master'
MONEY = dict(max_digits=18, decimal_places=3)
COST = dict(max_digits=18, decimal_places=4)
QTY = dict(max_digits=16, decimal_places=4)
D0 = Decimal(0)

ROLES = (('jc_manager', 'Job manager – jobs, budgets, transfers, overrides'),
         ('jc_estimator', 'Estimator – estimates, line layouts'),
         ('jc_site', 'Site – material requests, progress, site sheets'),
         ('jc_accounts', 'Job accounts – billing, revenue, re-tag, close'),
         ('jc_viewer', 'Job Costing viewer (read only)'))

COST_KINDS = (('material', 'Material'), ('labour', 'Labour'), ('subcontract', 'Subcontract'), ('equipment', 'Equipment'), ('overhead', 'Overheads'),
              ('other', 'Other'))
BILLING = (('progress', 'Progress %'), ('milestone', 'Lump-sum milestones'), ('unit_price', 'Unit price (re-measured)'), ('cost_plus', 'Cost-plus'),
           ('tm', 'Time and materials'))
CONTROL = (('off', 'Off'), ('notify', 'Notify (warn and tell the job manager)'), ('block', 'Block (a job manager may override with a reason)'))
JOB_STATUS = (('estimate', 'Estimate'), ('active', 'Active'), ('on_hold', 'On hold'), ('completed', 'Completed'), ('closed', 'Closed'))
CONTRACT_STATUS = (('draft', 'Draft'), ('active', 'Active'), ('completed', 'Completed'), ('closed', 'Closed'))
EST_STATUS = (('draft', 'Draft'), ('quoted', 'Quotation made'), ('won', 'Won'), ('lost', 'Lost'))
LINE_KINDS = (('normal', 'Normal'), ('provisional', 'Provisional sum (not in the total until confirmed)'), ('pc_sum', 'Prime cost sum'),
              ('optional', 'Optional (not in the total until accepted)'))
SUPPLY_MODES = (('supply', 'Supply'), ('make', 'Make (production)'), ('install', 'Install / service'))
MEASURE = (('none', 'No measurement'), ('nos_l', 'Nos × length'), ('nos_l_w', 'Nos × length × width (area)'), ('nos_l_w_h', 'Nos × length × width × height (volume)'),
           ('nos_l_kgm', 'Nos × length × kg/m → tonnes'))
BUDGET_STATUS = (('draft', 'Draft'), ('approved', 'Approved'), ('superseded', 'Superseded'))
TRANSFER_STATUS = (('draft', 'Draft'), ('submitted', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected'))
ENTRY_KINDS = (('commitment', 'Committed'), ('actual', 'Actual cost'), ('revenue', 'Revenue'), ('accrual', 'Accrual / provision'), ('opening', 'Opening'),
               ('provisional', 'Provisional (to be trued up)'))


# v1.100.0 VAT on retention: on the full value at each claim (the retention is withheld after VAT), or on the retention when it is released (invoiced)
RET_VAT = (('full', 'VAT on the full value at each claim (retention withheld after VAT)'), ('release', 'VAT on the retention when it is released (invoiced)'))


class JobCostSettings(AppSettingsBase):
    job_prefix = models.CharField('job number prefix', max_length=10, default='JOB')
    budget_control = models.CharField('budget control on purchase requests and orders', max_length=6, choices=CONTROL, default='notify')
    tolerance_pct = models.DecimalField('tolerance before the control acts (%)', max_digits=6, decimal_places=2, default=0)
    cost_lock_date = models.DateField('cost lock date (no re-tag on or before)', null=True, blank=True)
    cost_to_wip = models.BooleanField('costs to work in progress (moved to cost of sales with the revenue)', default=False)
    # v1.106.5 people and equipment deployed at a daily cost reach the general ledger: job cost account (with the project) against a recovery account
    deployment_journal = models.BooleanField('post deployment charges to Accounting', default=True,
                                             help_text='Each month (and every night for the month so far): debit the job cost, credit the recovery account')
    recovery_account = models.CharField('recovery account for deployment charges', max_length=20, default='5990',
                                        help_text='Credited with the internal charge of own equipment and staff deployed on jobs (reduces overheads)')
    wip_account = models.CharField('work in progress (GL account)', max_length=20, default='1450')
    asset_account = models.CharField('contract asset – earned not billed (GL account)', max_length=20, default='1260')
    liability_account = models.CharField('contract liability – billed not earned (GL account)', max_length=20, default='2410')
    loss_account = models.CharField('loss on contracts (GL account)', max_length=20, default='5340')
    provision_account = models.CharField('provision for contract losses (GL account)', max_length=20, default='2420')
    risk_margin_pct = models.DecimalField('jobs at risk below forecast margin (%)', max_digits=6, decimal_places=2, default=5)
    close_needs_clear = models.BooleanField('a job closes only when its tasks, tickets and HSE actions are closed (or a manager overrides)', default=True)
    # v1.95.0 billing and revenue
    revenue_account = models.CharField('contract revenue (GL account)', max_length=20, default='4200')
    retention_account = models.CharField('retention receivable (GL account)', max_length=20, default='1240')
    advance_account = models.CharField('customer advances (GL account)', max_length=20, default='2400')
    retention_vat = models.CharField('VAT on retention', max_length=8, default='full', choices=RET_VAT,
                                     help_text='VAT is due on what the tax invoice asks for. "Full value": the progress invoice charges VAT on the whole work and the '
                                               'retention is withheld after VAT – no VAT when it is released. "When released": the progress invoice charges VAT on '
                                               'the net and the release invoice charges VAT on the retention. A job can choose its own treatment.')
    vat_pct = models.DecimalField('VAT % on claims', max_digits=6, decimal_places=2, default=5,
                                  help_text='Used only when Accounting is not active; otherwise the rate of the company\'s standard tax code (its country).')
    # v1.96.0 contract management
    sub_retention_account = models.CharField('retention payable to subcontractors (GL account)', max_length=20, default='2120')
    sub_advance_account = models.CharField('advances to subcontractors (GL account)', max_length=20, default='1320')
    hse_hold = models.CharField('subcontractor HSE compliance on certificates', max_length=6, default='warn',
                                choices=(('off', 'Off'), ('warn', 'Warn on the certificate'), ('block', 'Hold the certificate until compliant')))
    guarantee_warn_days = models.PositiveSmallIntegerField('warn before a guarantee expires (days)', default=30)
    # v1.97.0 labour on site
    labour_source = models.CharField('labour cost from', max_length=12, default='timesheets',
                                     choices=(('timesheets', 'Timesheets (Projects)'), ('site_sheets', 'Daily site sheets')))
    induction_code = models.CharField('HSE site induction (competency code)', max_length=30, default='IND', blank=True)
    # v1.98.0 building blocks
    agency_tolerance_pct = models.DecimalField('agency invoice tolerance against the site sheets (%)', max_digits=6, decimal_places=2, default=2)
    hours_per_week = models.DecimalField('working hours a week (manpower plan)', max_digits=6, decimal_places=2, default=48)
    plan_hourly_cost = models.DecimalField('average hourly labour cost (manpower plan)', max_digits=10, decimal_places=2, default=20)
    # v1.99.0 completion
    customers_per_job = models.CharField('customers per job', max_length=4, default='one',
                                         choices=(('one', 'One customer per job'), ('many', 'Several customers per job')))
    lock_customer = models.BooleanField('lock the job customer once invoiced', default=False)
    request_budget_check = models.BooleanField('check purchase requests against the job budget when approved', default=False)
    ot_from_payroll = models.BooleanField('overtime multipliers from the payroll overtime policies', default=False)
    mandays_account = models.CharField('statistical account of man-days (Accounting)', max_length=20, default='MANDAYS', blank=True)
    # v1.100.0 retention release schedule
    stage_completion_pct = models.DecimalField('release schedule: % of the retention released at completion (the rest after the defects period)',
                                               max_digits=6, decimal_places=2, default=50)
    auto_release_stages = models.BooleanField('release the retention stages by themselves on their date (an invoice is made)', default=False)
    # v1.100.0 India – GST and TDS (Accounting with the India pack)
    gst_state = models.CharField('GST state of the company (registration)', max_length=2, blank=True, help_text='The two-digit GST state code, e.g. 27 Maharashtra.')
    gst_rate = models.DecimalField('GST rate on claims (%)', max_digits=5, decimal_places=2, default=18, help_text='5, 12, 18 or 28 – the GST codes of the India pack.')
    gst_tds_deductor = models.BooleanField('we deduct TDS under GST from subcontractors (a government body or notified person, CGST Act s.51)', default=False)
    revenue_method = models.CharField('% of completion by', max_length=8, default='cost',
                                      choices=(('cost', 'Cost to cost (input)'), ('output', 'Progress certified (output)')))

    class Meta:
        permissions = [(k, f'Job Costing role: {v}') for k, v in ROLES]


class JobSequence(SequenceBase):
    pass


class JobEvent(EventBase):
    pass


class JobFile(FileBase):
    pass


# ------------------------------------------------------------------ cost structure
class CostType(PackItem):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    name_ar = models.CharField('Arabic name', max_length=80, blank=True)
    kind = models.CharField(max_length=12, choices=COST_KINDS, default='material')
    account = models.CharField('default GL account', max_length=20, blank=True)
    sequence = models.PositiveSmallIntegerField('order', default=10)

    class Meta:
        ordering = ['sequence', 'code']

    def __str__(self):
        return f'{self.code} {self.name}'


class CostCategory(PackItem):
    cost_type = models.ForeignKey(CostType, on_delete=models.PROTECT, related_name='categories', verbose_name='cost type')
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    name_ar = models.CharField('Arabic name', max_length=80, blank=True)
    account = models.CharField('GL account (empty: the cost type)', max_length=20, blank=True)
    is_default = models.BooleanField('default of its cost type', default=False)

    class Meta:
        ordering = ['cost_type__sequence', 'code']

    def __str__(self):
        return f'{self.code} {self.name}'


class CostSubCategory(models.Model):
    category = models.ForeignKey(CostCategory, on_delete=models.CASCADE, related_name='subs', verbose_name='cost category')
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    account = models.CharField('GL account (empty: the category)', max_length=20, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['category__code', 'code']

    def __str__(self):
        return f'{self.code} {self.name}'


class ContractType(PackItem):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    billing = models.CharField('default billing', max_length=12, choices=BILLING, default='progress')

    def __str__(self):
        return self.name


class LineLayout(PackItem):
    """Line columns (setting `line_columns`): up to 6 price parts and 6 information columns on estimate lines, a measurement."""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    parts = models.JSONField('price parts', default=list, blank=True,
                             help_text='[{label, label_ar, charged_as: amount|pct, base: part no., pct, revenue_account, category, billing, printed}] – at most 6')
    info_cols = models.JSONField('information columns', default=list, blank=True, help_text='[{label, type: text|number, printed}] – at most 6')
    measurement = models.CharField(max_length=10, choices=MEASURE, default='none')

    def __str__(self):
        return self.name


class JobType(PackItem):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    billing = models.CharField('billing method', max_length=12, choices=BILLING, default='progress')
    layout = models.ForeignKey(LineLayout, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='line layout')
    retention_pct = models.DecimalField('retention %', max_digits=6, decimal_places=2, default=0)
    tabs = models.JSONField('job tabs shown', default=list, blank=True, help_text='empty: every tab of the switched-on features')

    def __str__(self):
        return self.name


class Contract(models.Model):
    number = models.CharField(max_length=24, blank=True, db_index=True)
    title = models.CharField(max_length=200)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    contract_type = models.ForeignKey(ContractType, null=True, blank=True, on_delete=models.PROTECT, related_name='contracts', verbose_name='contract type')
    value = models.DecimalField('contract value', default=0, **MONEY)
    currency = models.CharField(max_length=3, default='AED')
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=CONTRACT_STATUS, default='draft')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.number} {self.title}'.strip()


# ------------------------------------------------------------------ the job
class JobProfile(models.Model):
    project_id = models.IntegerField('project', unique=True, help_text='ProjectManagement.Project id')
    number = models.CharField(max_length=24, blank=True, db_index=True)
    title = models.CharField(max_length=200)
    contract = models.ForeignKey(Contract, null=True, blank=True, on_delete=models.SET_NULL, related_name='jobs')
    job_type = models.ForeignKey(JobType, null=True, blank=True, on_delete=models.SET_NULL, related_name='jobs', verbose_name='job type')
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    contract_value = models.DecimalField('contract value', default=0, **MONEY)
    variations = models.DecimalField('approved variations', default=0, **MONEY)
    retention_pct = models.DecimalField('retention %', max_digits=6, decimal_places=2, default=0)
    retention_vat = models.CharField('VAT on retention', max_length=8, blank=True, default='', choices=RET_VAT,
                                     help_text='Empty: the treatment in the Job Costing settings.')   # v1.100.0
    retention_cap_pct = models.DecimalField('retention limit (% of the contract value)', max_digits=6, decimal_places=2, default=0,
                                            help_text='Retention stops once the retention held reaches this % of the contract value. 0: no limit.')
    # v1.100.0 India
    site_state = models.CharField('GST state of the site (place of supply)', max_length=2, blank=True,
                                  help_text='Works on immovable property are supplied where the property is (IGST Act s.12(3)(a)): another state than the company → IGST.')
    customer_gst_tds = models.BooleanField('the customer deducts TDS under GST (2 %)', default=False, help_text='A government department, local authority, '
                                           'government agency or notified person (CGST Act s.51), on a contract above ₹2,50,000.')
    customer_it_tds_pct = models.DecimalField('income-tax TDS the customer deducts (%)', max_digits=5, decimal_places=2, default=0,
                                              help_text='Usually 2 % for a company (Income-tax Act 2025 s.393(1), table item 6(i)). 0: none.')
    billing = models.CharField('billing method', max_length=12, choices=BILLING, default='progress')
    currency = models.CharField(max_length=3, default='AED')
    fx_rate = models.DecimalField('contract rate (1 unit of the contract currency in the company currency)', max_digits=14, decimal_places=6, default=1)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    manager = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='job manager')
    status = models.CharField(max_length=10, choices=JOB_STATUS, default='active')
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField('planned completion', null=True, blank=True)
    close_date = models.DateField(null=True, blank=True)
    estimate = models.ForeignKey('Estimate', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    sales_order_id = models.IntegerField('sales order', null=True, blank=True)
    property_project_id = models.IntegerField('property project', null=True, blank=True)
    property_building_id = models.IntegerField('building', null=True, blank=True)
    property_unit_id = models.IntegerField('unit', null=True, blank=True)
    hse_site_id = models.IntegerField('HSE site', null=True, blank=True)
    landlord_mode = models.CharField('landlord works', max_length=10, blank=True, default='',
                                     choices=(('', '–'), ('capitalise', 'Capitalised (investment property)'), ('owner', 'Recharged to the owner'),
                                              ('tenant', 'Recharged to the tenant')))
    lease_id = models.IntegerField('lease (Property)', null=True, blank=True)
    recharge_markup_pct = models.DecimalField('recharge markup %', max_digits=6, decimal_places=2, default=0)
    service_charge_budget_id = models.IntegerField('service-charge budget (Property)', null=True, blank=True)
    service_charge_line = models.CharField('service-charge budget line', max_length=120, blank=True)
    service_charge_posted = models.DecimalField('posted to the service-charge budget', default=0, **MONEY)
    excluded = models.BooleanField('left out of the dashboard and reports', default=False)
    retention_months = models.PositiveSmallIntegerField('retention released (months after completion)', default=12)
    budget_mode = models.CharField('budget', max_length=8, default='total', choices=(('total', 'Total'), ('monthly', 'By month')))
    tm_hourly_rate = models.DecimalField('T&M labour rate per hour (empty: cost + markup)', null=True, blank=True, **COST)
    tm_labour_markup_pct = models.DecimalField('T&M labour markup %', max_digits=6, decimal_places=2, default=0)
    tm_material_markup_pct = models.DecimalField('T&M materials and other markup %', max_digits=6, decimal_places=2, default=0)
    amc_contract_id = models.IntegerField('AMC after the defects period (Projects)', null=True, blank=True)
    completed_contract = models.BooleanField('revenue at completion (completed contract)', default=False)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.number} {self.title}'.strip()

    @property
    def revised_value(self):
        return Decimal(self.contract_value or 0) + Decimal(self.variations or 0)

    @property
    def rate(self):
        """the contract rate to the company currency (1 when the contract is in the company currency)"""
        return Decimal(self.fx_rate or 1) if self.fx_rate else Decimal(1)

    @property
    def revised_base(self):
        """the revised contract value in the company currency (at the contract rate)"""
        return self.revised_value * self.rate


class WorkPackage(models.Model):
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='packages')
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    stage_id = models.IntegerField('project stage', null=True, blank=True)
    task_id = models.IntegerField('project task', null=True, blank=True)
    sequence = models.PositiveSmallIntegerField('order', default=10)
    weight = models.DecimalField('weight in the job (%)', max_digits=6, decimal_places=2, default=0)
    progress = models.DecimalField('% complete', max_digits=6, decimal_places=2, default=0)

    class Meta:
        ordering = ['job', 'sequence', 'code']
        unique_together = [('job', 'code')]

    def __str__(self):
        return f'{self.code} {self.name}'


# ------------------------------------------------------------------ estimates
class Estimate(models.Model):
    number = models.CharField(max_length=24, blank=True, db_index=True)
    title = models.CharField(max_length=200)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    date = models.DateField(null=True, blank=True)
    revision = models.PositiveSmallIntegerField(default=0)
    job_type = models.ForeignKey(JobType, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='job type')
    layout = models.ForeignKey(LineLayout, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='line layout')
    markup_pct = models.DecimalField('default markup %', max_digits=6, decimal_places=2, default=15)
    vat_pct = models.DecimalField('VAT %', max_digits=6, decimal_places=2, default=5)
    status = models.CharField(max_length=8, choices=EST_STATUS, default='draft')
    approval = models.CharField('approval', max_length=10, blank=True, default='',
                                choices=(('', 'Not needed / not asked'), ('pending', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected')))
    sales_order_id = models.IntegerField('quotation (Sales)', null=True, blank=True)
    job = models.ForeignKey(JobProfile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    cost_total = models.DecimalField('estimated cost', default=0, **MONEY)
    price_total = models.DecimalField('price before VAT', default=0, **MONEY)
    vat_total = models.DecimalField('VAT', default=0, **MONEY)
    margin_pct = models.DecimalField('margin %', max_digits=8, decimal_places=2, default=0)
    provisional_total = models.DecimalField('provisional sums (not in the total)', default=0, **MONEY)
    part_totals = models.JSONField('totals by price part', default=list, blank=True)
    note = models.TextField(blank=True)
    proposal_design = models.ForeignKey('ZeoMasters.ProposalDesign', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                        verbose_name='proposal design')   # v1.101.3

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.number} {self.title}'.strip()


class EstimateLine(models.Model):
    estimate = models.ForeignKey(Estimate, on_delete=models.CASCADE, related_name='lines')
    sequence = models.PositiveIntegerField('place', default=0)
    description = models.CharField('item', max_length=255)
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    package = models.CharField('work package code', max_length=20, blank=True)
    line_kind = models.CharField('line', max_length=12, choices=LINE_KINDS, default='normal')
    supply_mode = models.CharField('supply mode', max_length=8, choices=SUPPLY_MODES, default='supply')
    layout = models.ForeignKey(LineLayout, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='line layout',
                               help_text='Copied from the estimate')
    extra = models.JSONField('price parts and information columns as entered', default=dict, blank=True)
    nos = models.DecimalField('nos', null=True, blank=True, **QTY)
    length = models.DecimalField('length (m)', null=True, blank=True, **QTY)
    width = models.DecimalField('width (m)', null=True, blank=True, **QTY)
    height = models.DecimalField('height (m)', null=True, blank=True, **QTY)
    kgm = models.DecimalField('unit weight (kg/m)', null=True, blank=True, **QTY)
    measure = models.JSONField('measurement', default=dict, blank=True, help_text='{nos, length, width, height, kgm}')
    qty = models.DecimalField('quantity', default=1, **QTY)
    unit = models.CharField(max_length=12, default='nos')
    parts = models.JSONField('price parts (rate per unit)', default=list, blank=True, help_text='one rate per part of the line layout')
    info = models.JSONField('information columns', default=list, blank=True)
    markup_pct = models.DecimalField('markup % (empty: the estimate)', max_digits=6, decimal_places=2, null=True, blank=True)
    rate = models.DecimalField('rate (one-rate layout)', default=0, **COST)
    unit_cost = models.DecimalField('cost per unit', default=0, **COST)
    unit_price = models.DecimalField('price per unit', default=0, **COST)
    cost_amount = models.DecimalField('cost', default=0, **MONEY)
    amount = models.DecimalField(default=0, **MONEY)
    bom_id = models.IntegerField('bill of materials (Make lines)', null=True, blank=True)

    class Meta:
        ordering = ['estimate', 'sequence', 'id']

    def __str__(self):
        return self.description


class EstimateCost(models.Model):
    line = models.ForeignKey(EstimateLine, on_delete=models.CASCADE, related_name='costs')
    category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='cost category')
    description = models.CharField(max_length=200, blank=True)
    part = models.PositiveSmallIntegerField('price part (1–6; empty: the first)', null=True, blank=True)
    qty = models.DecimalField('quantity per unit of the line', default=1, **QTY)
    unit = models.CharField(max_length=12, blank=True)
    unit_cost = models.DecimalField('unit cost', default=0, **COST)
    amount = models.DecimalField('cost per unit of the line', default=0, **COST)

    class Meta:
        ordering = ['line', 'id']

    def __str__(self):
        return self.description or str(self.category)


# ------------------------------------------------------------------ budgets
class JobBudget(models.Model):
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='budgets')
    version = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, choices=BUDGET_STATUS, default='draft')
    source = models.CharField(max_length=60, blank=True, help_text='estimate number, copy of version …')
    total = models.DecimalField(default=0, **MONEY)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['job', '-version']
        unique_together = [('job', 'version')]

    def __str__(self):
        return f'{self.job.number} v{self.version}'


class JobBudgetLine(models.Model):
    budget = models.ForeignKey(JobBudget, on_delete=models.CASCADE, related_name='lines')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='work package')
    category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='cost category')
    qty = models.DecimalField('quantity', default=0, **QTY)
    amount = models.DecimalField('budget', default=0, **MONEY)

    class Meta:
        ordering = ['budget', 'package__sequence', 'category__code']

    def __str__(self):
        return f'{self.category}'


class BudgetTransfer(models.Model):
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='transfers')
    from_package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='from work package')
    from_category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='from category')
    to_package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='to work package')
    to_category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='to category')
    amount = models.DecimalField(default=0, **MONEY)
    reason = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=TRANSFER_STATUS, default='draft')
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or f'Transfer {self.pk}'


# ------------------------------------------------------------------ the job cost ledger
class JobCostEntry(models.Model):
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='entries')
    date = models.DateField(db_index=True)
    kind = models.CharField(max_length=12, choices=ENTRY_KINDS, default='actual', db_index=True)
    category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='cost category')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    source_app = models.CharField('from', max_length=20, blank=True)
    source_model = models.CharField(max_length=30, blank=True)
    source_id = models.IntegerField(null=True, blank=True)
    source_line = models.IntegerField(null=True, blank=True)
    document = models.CharField(max_length=40, blank=True)
    partner = models.CharField('supplier / employee', max_length=150, blank=True)
    description = models.CharField(max_length=255, blank=True)
    qty = models.DecimalField('quantity', default=0, **QTY)
    amount = models.DecimalField(default=0, **MONEY)
    fx_amount = models.DecimalField('amount in the contract currency', default=0, **MONEY)
    currency = models.CharField(max_length=3, blank=True)
    auto = models.BooleanField('made from a document (rebuilt)', default=True)
    retagged = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']
        indexes = [models.Index(fields=['job', 'category']), models.Index(fields=['source_app', 'source_model', 'source_id'])]

    def __str__(self):
        return f'{self.document or self.get_kind_display()} {self.amount}'


class Retag(models.Model):
    """A cost moved to another job, category or package: the document line is taken by the new place from then on (rebuilds keep it)."""
    source_app = models.CharField(max_length=20)
    source_model = models.CharField(max_length=30)
    source_id = models.IntegerField()
    source_line = models.IntegerField(null=True, blank=True)
    from_job = models.ForeignKey(JobProfile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    to_job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='+')
    to_category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    to_package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    reason = models.CharField(max_length=255)
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at']


class JobOpening(models.Model):
    """Cost of a job taken over mid-way (imported from Excel or typed): one line per category and package."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='openings')
    as_of = models.DateField('as of')
    category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='cost category')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    amount = models.DecimalField('cost to date', default=0, **MONEY)
    billed = models.DecimalField('billed to date', default=0, **MONEY)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['job', 'category__code']


class ItemCost(models.Model):
    """Job Costing fields of an item (kept here: the item master is not changed)."""
    product_id = models.IntegerField(unique=True)
    category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    last_cost = models.DecimalField(default=0, **COST)


class PartnerJob(models.Model):
    """Job Costing fields of a business partner (customer or subcontractor)."""
    partner = models.OneToOneField(PARTNER, on_delete=models.CASCADE, related_name='+')
    is_subcontractor = models.BooleanField(default=False)
    trade = models.CharField(max_length=60, blank=True)
    retention_pct = models.DecimalField('retention %', max_digits=6, decimal_places=2, default=0)
    billing = models.CharField('default billing (customers)', max_length=12, choices=BILLING, blank=True)
    guarantee_required = models.BooleanField('bank guarantee required', default=False)


# ====================================================================== v1.95.0 phase 2 – site, billing, revenue, production, labour cost
MR_STATUS = (('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('issued', 'Issued from the store'), ('ordered', 'Sent to Purchase'),
             ('closed', 'Closed'), ('rejected', 'Rejected'))
CLAIM_STATUS = (('draft', 'Draft'), ('submitted', 'Submitted to the customer'), ('certified', 'Certified'), ('invoiced', 'Invoiced'), ('cancelled', 'Cancelled'))
RUN_STATUS = (('simulated', 'Simulated'), ('posted', 'Posted'), ('reversed', 'Reversed'))
RET_SIDE = (('customer', 'Customer (receivable)'), ('subcontractor', 'Subcontractor (payable)'))
RET_KIND = (('held', 'Held'), ('released', 'Released'))
REV_METHOD = (('cost', 'Cost to cost (input)'), ('output', 'Progress certified (output)'))


class MaterialRequest(models.Model):
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='material_requests')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    task_id = models.IntegerField('task', null=True, blank=True)
    date = models.DateField(null=True, blank=True)
    needed_by = models.DateField(null=True, blank=True)
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='issue from store')
    status = models.CharField(max_length=10, choices=MR_STATUS, default='draft')
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    stock_doc_id = models.IntegerField('stock issue', null=True, blank=True)
    purchase_request_id = models.IntegerField('purchase request', null=True, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or f'Request {self.pk}'


class MaterialRequestLine(models.Model):
    request = models.ForeignKey(MaterialRequest, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='item')
    qty = models.DecimalField('quantity', default=1, **QTY)
    category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='cost category')
    issued = models.DecimalField(default=0, **QTY)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['request', 'id']


class BillingLine(models.Model):
    """What the customer is billed for: a lump sum / milestone (amount), a BOQ item (qty × rate, re-measured) or a progress % of the contract."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='billing_lines')
    sequence = models.PositiveIntegerField('place', default=10)
    description = models.CharField(max_length=255)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    estimate_line_id = models.IntegerField(null=True, blank=True)
    qty = models.DecimalField('contract quantity', default=1, **QTY)
    unit = models.CharField(max_length=12, blank=True)
    rate = models.DecimalField(default=0, **COST)
    value = models.DecimalField('contract value of the line', default=0, **MONEY)
    variation = models.BooleanField('from a variation', default=False)
    basis = models.CharField('% to date from', max_length=10, default='manual',
                             choices=(('manual', 'Entered on the claim'), ('fabricated', '% fabricated (production)'), ('installed', '% installed (task progress)')))

    class Meta:
        ordering = ['job', 'sequence', 'id']

    def __str__(self):
        return self.description


class ProgressClaim(models.Model):
    """An interim claim (progress, unit price, milestone, cost-plus or T&M) – certified and invoiced: gross to date less earlier claims,
    retention held, advance recovered."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='claims')
    method = models.CharField(max_length=12, choices=BILLING, default='progress')
    period_to = models.DateField('work up to')
    status = models.CharField(max_length=10, choices=CLAIM_STATUS, default='draft')
    gross_to_date = models.DecimalField('gross to date', default=0, **MONEY)
    previous = models.DecimalField('claimed before', default=0, **MONEY)
    this_claim = models.DecimalField('this claim (gross)', default=0, **MONEY)
    retention = models.DecimalField('retention held', default=0, **MONEY)
    advance_recovery = models.DecimalField('advance recovered', default=0, **MONEY)
    deductions = models.DecimalField('other deductions (contra-charges)', default=0, **MONEY)
    net = models.DecimalField('net before VAT', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    tds_gst = models.DecimalField('TDS under GST the customer deducts', default=0, **MONEY)   # v1.100.0 India
    tds_income = models.DecimalField('income-tax TDS the customer deducts', default=0, **MONEY)
    tds_recorded = models.BooleanField('TDS recorded in Accounting', default=False)
    markup_pct = models.DecimalField('markup % (cost-plus)', max_digits=6, decimal_places=2, default=10)
    materials_on_site = models.DecimalField('materials on site (value certified)', default=0, **MONEY)
    certified_amount = models.DecimalField('certified gross to date (empty: as claimed)', null=True, blank=True, **MONEY)
    cert_number = models.CharField('payment certificate no.', max_length=40, blank=True)
    cert_date = models.DateField('certificate date', null=True, blank=True)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='customer (empty: the job customer)')
    certified_by = models.CharField('certified by (consultant)', max_length=120, blank=True)
    doc_id = models.IntegerField('invoice (Accounting)', null=True, blank=True)
    doc_number = models.CharField('invoice', max_length=30, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or f'Claim {self.pk}'


class ClaimLine(models.Model):
    claim = models.ForeignKey(ProgressClaim, on_delete=models.CASCADE, related_name='lines')
    billing_line = models.ForeignKey(BillingLine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    description = models.CharField(max_length=255)
    contract_value = models.DecimalField(default=0, **MONEY)
    pct_to_date = models.DecimalField('% complete to date', max_digits=7, decimal_places=3, default=0)
    qty_to_date = models.DecimalField('quantity to date', default=0, **QTY)
    rate = models.DecimalField(default=0, **COST)
    to_date = models.DecimalField('value to date', default=0, **MONEY)
    previous = models.DecimalField('value before', default=0, **MONEY)
    this_period = models.DecimalField('this period', default=0, **MONEY)

    class Meta:
        ordering = ['claim', 'id']


class RetentionEntry(models.Model):
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='retentions')
    side = models.CharField(max_length=14, choices=RET_SIDE, default='customer')
    kind = models.CharField(max_length=10, choices=RET_KIND, default='held')
    date = models.DateField()
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    amount = models.DecimalField(default=0, **MONEY)
    due_date = models.DateField('due (release)', null=True, blank=True)
    document = models.CharField(max_length=40, blank=True)
    source = models.CharField(max_length=40, blank=True)
    doc_id = models.IntegerField('invoice / bill (Accounting)', null=True, blank=True)
    vat = models.DecimalField('VAT charged on the release', default=0, **MONEY)   # v1.100.0

    class Meta:
        ordering = ['-date', '-id']


class RevenueRun(models.Model):
    """% of completion for one job and period: revenue to date, recognised this period, over/under billing, loss provision."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='revenue_runs')
    period_to = models.DateField('period to')
    method = models.CharField(max_length=8, choices=REV_METHOD, default='cost')
    status = models.CharField(max_length=10, choices=RUN_STATUS, default='simulated')
    contract = models.DecimalField('revised contract value', default=0, **MONEY)
    cost_to_date = models.DecimalField(default=0, **MONEY)
    eac = models.DecimalField('estimated cost at completion', default=0, **MONEY)
    pct_complete = models.DecimalField('% complete', max_digits=7, decimal_places=3, default=0)
    revenue_to_date = models.DecimalField(default=0, **MONEY)
    previous_revenue = models.DecimalField('recognised before', default=0, **MONEY)
    revenue_this = models.DecimalField('recognised this period', default=0, **MONEY)
    billed_to_date = models.DecimalField(default=0, **MONEY)
    over_under = models.DecimalField('billed − earned (+ over billed)', default=0, **MONEY)
    loss_provision = models.DecimalField('loss provision (total)', default=0, **MONEY)
    provision_change = models.DecimalField('provision change this period', default=0, **MONEY)
    entry_id = models.IntegerField('journal', null=True, blank=True)
    entry_number = models.CharField('journal', max_length=30, blank=True)
    reversal_number = models.CharField('reversal', max_length=30, blank=True)

    class Meta:
        ordering = ['-period_to', '-id']

    def __str__(self):
        return self.number or f'Run {self.pk}'


class CashPlanLine(models.Model):
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='cash_plan')
    month = models.DateField()
    inflow = models.DecimalField('money in', default=0, **MONEY)
    outflow = models.DecimalField('money out', default=0, **MONEY)
    source = models.CharField(max_length=10, choices=(('plan', 'Planned'), ('auto', 'From the job')), default='auto')

    class Meta:
        ordering = ['job', 'month']


class JobProductionLink(models.Model):
    """A production order made for a job from a Make line of its estimate: its cost reaches the job split by price part."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='production')
    order_id = models.IntegerField('production order', unique=True)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    estimate_line = models.ForeignKey(EstimateLine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    material_category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    fabrication_category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    bom_id = models.IntegerField('bill of materials', null=True, blank=True)


class TaskMeasure(models.Model):
    """The quantity of a project task (120 detectors, 85 installed): its % complete, rolled up to the work package by weight."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='task_measures')
    task_id = models.IntegerField('task', unique=True)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    planned_qty = models.DecimalField('planned quantity', default=0, **QTY)
    done_qty = models.DecimalField('done', default=0, **QTY)
    unit = models.CharField(max_length=12, blank=True)
    weight = models.DecimalField('weight in the package', max_digits=8, decimal_places=3, default=1)
    needs_permit = models.CharField('needs an HSE permit (type)', max_length=60, blank=True, help_text='hot work, work at height, confined space …')
    hold_point = models.BooleanField('hold point (customer approval before the next task)', default=False)

    class Meta:
        ordering = ['job', 'task_id']

    @property
    def pct(self):
        p = Decimal(self.planned_qty or 0)
        return min(Decimal(100), Decimal(self.done_qty or 0) * 100 / p) if p else D0


class Delay(models.Model):
    """A recorded delay of a job (a suspended permit, a late answer to a site query): the record for an extension of time."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='delays')
    date = models.DateField()
    cause = models.CharField(max_length=20, choices=(('permit', 'HSE permit'), ('rfi', 'Site query not answered'), ('client', 'Customer'), ('other', 'Other')),
                             default='other')
    days = models.DecimalField(max_digits=6, decimal_places=1, default=1)
    task_id = models.IntegerField(null=True, blank=True)
    reference = models.CharField(max_length=60, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-date', '-id']


class EmployeeCostItem(models.Model):
    """A cost of an employee besides the payslip (visa, insurance, medical, accommodation, transport): spread over the months it covers."""
    employee = models.ForeignKey(EMP, on_delete=models.CASCADE, related_name='+')
    kind = models.CharField(max_length=14, choices=(('visa', 'Visa and permits'), ('insurance', 'Medical insurance'), ('medical', 'Medical test'),
                                                    ('accommodation', 'Accommodation'), ('transport', 'Transport'), ('ticket', 'Air ticket'), ('other', 'Other')),
                            default='visa')
    amount = models.DecimalField(default=0, **MONEY)
    date_from = models.DateField('covers from')
    date_to = models.DateField('covers to')
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['employee', '-date_from']

    @property
    def months(self):
        return max(1, (self.date_to.year - self.date_from.year) * 12 + self.date_to.month - self.date_from.month + 1)


class PayrollTrueUp(models.Model):
    """The approved payroll of a month allocated to a job for one employee: replaces the provisional timesheet cost; the difference is the
    labour variance."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='trueups')
    employee = models.ForeignKey(EMP, on_delete=models.CASCADE, related_name='+')
    month = models.DateField()
    hours = models.DecimalField(default=0, **QTY)
    provisional = models.DecimalField('provisional (hours × loaded rate)', default=0, **MONEY)
    actual = models.DecimalField('payroll allocated', default=0, **MONEY)
    variance = models.DecimalField('labour variance (+ more than planned)', default=0, **MONEY)

    class Meta:
        ordering = ['-month', 'job']
        unique_together = [('job', 'employee', 'month')]


# ====================================================================== v1.96.0 contract management
VAR_STATUS = (('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('rejected', 'Rejected'))
SUB_STATUS = (('draft', 'Draft'), ('active', 'Active'), ('completed', 'Completed'), ('closed', 'Closed'))
BID_STATUS = (('received', 'Received'), ('awarded', 'Awarded'), ('lost', 'Not awarded'))
CERT_STATUS = (('draft', 'Draft'), ('certified', 'Certified'), ('billed', 'Billed'))
BC_KINDS = (('snag', 'Snag fixed by others'), ('defect', 'Defect fixed by others'), ('hse', 'HSE violation'), ('damage', 'Damage'), ('other', 'Other'))
BC_STATUS = (('open', 'Open'), ('applied', 'On a certificate'), ('cancelled', 'Cancelled'))
GUAR_KINDS = (('perf', 'Performance'), ('advance', 'Advance payment'), ('retention', 'Retention'), ('bid', 'Bid / tender'), ('warranty', 'Warranty'))
GUAR_STATUS = (('open', 'Open'), ('extended', 'Extended'), ('released', 'Released'), ('called', 'Called (encashed)'), ('expired', 'Expired'))
TICKET_KIND = (('site_query', 'Site query (RFI)'), ('snag', 'Snag'), ('defect', 'Defect'))


class Subcontract(models.Model):
    """A subcontract of the job: the supplier, its scope lines, value, retention and advance; certified period by period and billed."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='subcontracts')
    supplier = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='subcontractor')
    title = models.CharField(max_length=200)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='cost category')
    value = models.DecimalField('subcontract value', default=0, **MONEY)
    variations = models.DecimalField('approved variations', default=0, **MONEY)
    retention_pct = models.DecimalField('retention %', max_digits=6, decimal_places=2, default=0)
    advance = models.DecimalField('advance paid', default=0, **MONEY)
    advance_recovery_pct = models.DecimalField('advance recovery % of each certificate', max_digits=6, decimal_places=2, default=0)
    retention_cap_pct = models.DecimalField('retention limit (% of the subcontract value)', max_digits=6, decimal_places=2, default=0,
                                            help_text='Retention stops once the retention held reaches this % of the subcontract value. 0: no limit.')   # v1.100.0
    it_tds_pct = models.DecimalField('income-tax TDS deducted (%)', max_digits=5, decimal_places=2, default=0,
                                     help_text='India: 1 % for an individual or HUF, 2 % for others (Income-tax Act 2025 s.393(1), table item 6(i)), above ₹30,000 a bill '
                                               'or ₹1,00,000 in the year. 0: none.')
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=SUB_STATUS, default='draft')
    hse_contractor_id = models.IntegerField('HSE contractor', null=True, blank=True)
    bid = models.ForeignKey('SubBid', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='from bid')
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.number} {self.title}'.strip()

    @property
    def revised_value(self):
        return Decimal(self.value or 0) + Decimal(self.variations or 0)


class SubcontractLine(models.Model):
    subcontract = models.ForeignKey(Subcontract, on_delete=models.CASCADE, related_name='lines')
    sequence = models.PositiveIntegerField('place', default=10)
    description = models.CharField(max_length=255)
    qty = models.DecimalField('quantity', default=1, **QTY)
    unit = models.CharField(max_length=12, blank=True)
    rate = models.DecimalField(default=0, **COST)
    value = models.DecimalField(default=0, **MONEY)
    variation = models.BooleanField('from a variation', default=False)

    class Meta:
        ordering = ['subcontract', 'sequence', 'id']

    def __str__(self):
        return self.description


class SubBid(models.Model):
    """A subcontractor's bid for a work package of the job; the awarded bid becomes the subcontract."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='bids')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    scope = models.CharField(max_length=200)
    supplier = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='subcontractor')
    amount = models.DecimalField(default=0, **MONEY)
    duration_days = models.PositiveIntegerField('duration (days)', null=True, blank=True)
    received = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=BID_STATUS, default='received')
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['job', 'scope', 'amount']


class SubCertificate(models.Model):
    """A subcontractor's payment certificate: % or quantity to date per line, less certified before, retention, advance recovery and
    back-charges; the supplier bill is matched to it."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    subcontract = models.ForeignKey(Subcontract, on_delete=models.CASCADE, related_name='certificates')
    period_to = models.DateField('work up to')
    status = models.CharField(max_length=10, choices=CERT_STATUS, default='draft')
    gross_to_date = models.DecimalField('gross to date', default=0, **MONEY)
    previous = models.DecimalField('certified before', default=0, **MONEY)
    this_cert = models.DecimalField('this certificate (gross)', default=0, **MONEY)
    retention = models.DecimalField('retention held', default=0, **MONEY)
    advance_recovery = models.DecimalField('advance recovered', default=0, **MONEY)
    back_charges = models.DecimalField(default=0, **MONEY)
    net = models.DecimalField('net before VAT', default=0, **MONEY)
    tds_income = models.DecimalField('income-tax TDS deducted', default=0, **MONEY)   # v1.100.0 India
    tds_gst = models.DecimalField('TDS under GST deducted', default=0, **MONEY)
    tds_base = models.DecimalField('income-tax TDS on', default=0, **MONEY)
    hse_warning = models.CharField('HSE compliance', max_length=255, blank=True)
    doc_id = models.IntegerField('bill (Accounting)', null=True, blank=True)
    doc_number = models.CharField('bill', max_length=30, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or f'Certificate {self.pk}'


class SubCertificateLine(models.Model):
    certificate = models.ForeignKey(SubCertificate, on_delete=models.CASCADE, related_name='lines')
    sub_line = models.ForeignKey(SubcontractLine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    description = models.CharField(max_length=255)
    value = models.DecimalField('line value', default=0, **MONEY)
    pct_to_date = models.DecimalField('% complete to date', max_digits=7, decimal_places=3, default=0)
    to_date = models.DecimalField('value to date', default=0, **MONEY)
    previous = models.DecimalField('value before', default=0, **MONEY)
    this_period = models.DecimalField('this period', default=0, **MONEY)

    class Meta:
        ordering = ['certificate', 'id']


class BackCharge(models.Model):
    """A cost charged back to a subcontractor (a snag or defect fixed by others, an HSE violation, damage): taken on its next certificate."""
    subcontract = models.ForeignKey(Subcontract, on_delete=models.CASCADE, related_name='back_charges_list')
    date = models.DateField()
    kind = models.CharField(max_length=8, choices=BC_KINDS, default='snag')
    description = models.CharField(max_length=255)
    amount = models.DecimalField(default=0, **MONEY)
    ticket_id = models.IntegerField('ticket', null=True, blank=True)
    hse_reference = models.CharField('HSE reference (incident, observation …)', max_length=60, blank=True)
    status = models.CharField(max_length=10, choices=BC_STATUS, default='open')
    certificate = models.ForeignKey(SubCertificate, null=True, blank=True, on_delete=models.SET_NULL, related_name='charges')

    class Meta:
        ordering = ['-date', '-id']


class Variation(models.Model):
    """A change to the contract (customer) or to a subcontract: its price and its cost budget. Only an approved variation changes the
    contract value and raises the budget."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='variation_orders')
    side = models.CharField(max_length=11, choices=(('customer', 'Customer'), ('subcontract', 'Subcontract')), default='customer')
    subcontract = models.ForeignKey(Subcontract, null=True, blank=True, on_delete=models.SET_NULL, related_name='variation_orders')
    title = models.CharField(max_length=200)
    reason = models.CharField(max_length=14, default='client', choices=(('client', 'Client instruction'), ('design', 'Design change'), ('site', 'Site condition'),
                                                                         ('price', 'Price adjustment'), ('other', 'Other')))
    status = models.CharField(max_length=10, choices=VAR_STATUS, default='draft')
    value = models.DecimalField('price (contract change)', default=0, **MONEY)
    cost = models.DecimalField('cost budget', default=0, **MONEY)
    days = models.IntegerField('time (days)', default=0)
    change_request_id = models.IntegerField('change request (Projects)', null=True, blank=True)
    instructed_by = models.CharField(max_length=120, blank=True)
    approved_date = models.DateField(null=True, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.number} {self.title}'.strip()


class VariationLine(models.Model):
    variation = models.ForeignKey(Variation, on_delete=models.CASCADE, related_name='lines')
    description = models.CharField(max_length=255)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='cost category')
    qty = models.DecimalField('quantity', default=1, **QTY)
    unit = models.CharField(max_length=12, blank=True)
    rate = models.DecimalField('price per unit', default=0, **COST)
    value = models.DecimalField('price', default=0, **MONEY)
    cost = models.DecimalField('cost budget', default=0, **MONEY)

    class Meta:
        ordering = ['variation', 'id']


class Advance(models.Model):
    """The customer's advance payment: invoiced once, recovered as a % of each claim until it is all recovered."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='advances')
    pct = models.DecimalField('advance % of the contract', max_digits=6, decimal_places=2, default=0)
    amount = models.DecimalField(default=0, **MONEY)
    recovery_pct = models.DecimalField('recovery % of each claim', max_digits=6, decimal_places=2, default=0)
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('invoiced', 'Invoiced'), ('recovered', 'Recovered')))
    doc_id = models.IntegerField('invoice (Accounting)', null=True, blank=True)
    doc_number = models.CharField('invoice', max_length=30, blank=True)
    guarantee = models.ForeignKey('JobGuarantee', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='advance payment guarantee')

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or f'Advance {self.pk}'


class PriceBase(models.Model):
    """A material with a price adjustment clause: the base rate in the contract, the market rate now, the threshold; beyond it the
    difference × quantity is billed as a variation."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='price_bases')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='material')
    description = models.CharField(max_length=200)
    unit = models.CharField(max_length=12, blank=True)
    base_rate = models.DecimalField(default=0, **COST)
    threshold_pct = models.DecimalField('threshold ± %', max_digits=6, decimal_places=2, default=5)
    qty = models.DecimalField('quantity adjusted', default=0, **QTY)
    source = models.CharField('market rate from', max_length=10, default='manual',
                              choices=(('manual', 'Typed (published index or quote)'), ('purchase', 'Last purchase price of the material')))
    current_rate = models.DecimalField('market rate', default=0, **COST)
    checked_on = models.DateField(null=True, blank=True)
    adjustment = models.DecimalField('adjustment (+ to the customer, − credit)', default=0, **MONEY)
    variation = models.ForeignKey(Variation, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['job', 'description']


class Forecast(models.Model):
    """The forecast at completion of a job: per category, the cost to complete; its total is the job's estimated cost at completion once
    approved."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='forecasts')
    as_of = models.DateField('as of')
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('approved', 'Approved'), ('superseded', 'Superseded')))
    budget = models.DecimalField(default=0, **MONEY)
    actual = models.DecimalField('cost to date', default=0, **MONEY)
    committed = models.DecimalField(default=0, **MONEY)
    to_complete = models.DecimalField('estimate to complete', default=0, **MONEY)
    eac = models.DecimalField('estimated cost at completion', default=0, **MONEY)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-as_of', '-id']

    def __str__(self):
        return self.number or f'Forecast {self.pk}'


class ForecastLine(models.Model):
    forecast = models.ForeignKey(Forecast, on_delete=models.CASCADE, related_name='lines')
    category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='cost category')
    budget = models.DecimalField('revised budget', default=0, **MONEY)
    actual = models.DecimalField('cost to date', default=0, **MONEY)
    committed = models.DecimalField(default=0, **MONEY)
    to_complete = models.DecimalField('estimate to complete', default=0, **MONEY)
    eac = models.DecimalField('at completion', default=0, **MONEY)
    variance = models.DecimalField('budget − at completion', default=0, **MONEY)

    class Meta:
        ordering = ['forecast', 'category__code']


class EvSnapshot(models.Model):
    """Earned value of a job on a date: planned value, earned value, actual cost, CPI, SPI."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='ev_snapshots')
    date = models.DateField()
    bac = models.DecimalField('budget at completion', default=0, **MONEY)
    planned_pct = models.DecimalField('planned %', max_digits=7, decimal_places=3, default=0)
    earned_pct = models.DecimalField('earned %', max_digits=7, decimal_places=3, default=0)
    pv = models.DecimalField('planned value', default=0, **MONEY)
    ev = models.DecimalField('earned value', default=0, **MONEY)
    ac = models.DecimalField('actual cost', default=0, **MONEY)
    cpi = models.DecimalField('CPI (earned ÷ actual)', max_digits=9, decimal_places=3, default=0)
    spi = models.DecimalField('SPI (earned ÷ planned)', max_digits=9, decimal_places=3, default=0)
    eac = models.DecimalField('cost at completion (budget ÷ CPI)', default=0, **MONEY)

    class Meta:
        ordering = ['-date', '-id']
        unique_together = [('job', 'date')]


class JobGuarantee(models.Model):
    """A bank guarantee of the job: given to the customer (performance, advance, retention) or received from a subcontractor."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='guarantees')
    direction = models.CharField(max_length=8, default='given', choices=(('given', 'Given to the customer'), ('received', 'Received from a subcontractor')))
    kind = models.CharField(max_length=10, choices=GUAR_KINDS, default='perf')
    subcontract = models.ForeignKey(Subcontract, null=True, blank=True, on_delete=models.SET_NULL, related_name='guarantees')
    bank = models.CharField(max_length=120, blank=True)
    number = models.CharField("bank's number", max_length=40)
    amount = models.DecimalField(default=0, **MONEY)
    currency = models.CharField(max_length=3, blank=True)
    issued = models.DateField(null=True, blank=True)
    expiry = models.DateField()
    status = models.CharField(max_length=10, choices=GUAR_STATUS, default='open')
    lclg_id = models.IntegerField('letter of guarantee (Accounting)', null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['expiry', 'id']

    def __str__(self):
        return f'{self.get_kind_display()} {self.number}'


class SiteTicket(models.Model):
    """A site query, snag or defect of the job: the Projects ticket (kind, task, SLA, work logs, parts) with the job's own facts –
    location, the responsible subcontractor, the reply due date and the charge-back."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='site_tickets')
    ticket_id = models.IntegerField('ticket (Projects)', null=True, blank=True, db_index=True)
    kind = models.CharField(max_length=10, choices=TICKET_KIND, default='site_query')
    subject = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    task_id = models.IntegerField('task', null=True, blank=True)
    location = models.CharField(max_length=120, blank=True)
    subcontract = models.ForeignKey(Subcontract, null=True, blank=True, on_delete=models.SET_NULL, related_name='tickets', verbose_name='responsible subcontractor')
    raised = models.DateField()
    reply_due = models.DateField('answer / fix due', null=True, blank=True)
    answered = models.DateField('answered / fixed', null=True, blank=True)
    answer = models.TextField(blank=True)
    fix_cost = models.DecimalField('cost to fix (by others)', default=0, **MONEY)
    back_charge = models.ForeignKey(BackCharge, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    property_inspection_id = models.IntegerField('Property inspection', null=True, blank=True)
    status = models.CharField(max_length=8, default='open', choices=(('open', 'Open'), ('closed', 'Closed')))

    class Meta:
        ordering = ['-raised', '-id']

    def __str__(self):
        return self.subject


class ProgressInstalment(models.Model):
    """A Property payment-plan instalment due "on N % completion" of the job: made due when the certified progress reaches N %."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='instalments')
    sale_id = models.IntegerField('sale contract (Property)')
    plan_index = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=120)
    progress_pct = models.DecimalField('due at completion %', max_digits=6, decimal_places=2)
    reached_on = models.DateField(null=True, blank=True)
    bill_id = models.IntegerField('billing record (Property)', null=True, blank=True)

    class Meta:
        ordering = ['job', 'progress_pct', 'sale_id']
        unique_together = [('sale_id', 'plan_index')]


# ====================================================================== v1.97.0 labour on site
OT_TYPES = (('normal', 'Overtime (normal day)'), ('night', 'Overtime (night)'), ('weekend', 'Rest day'), ('holiday', 'Public holiday'))


class LabourRate(models.Model):
    """The hourly cost of an employee or a trade on site: the normal rate (empty: the fully loaded rate) and the overtime, night, rest-day and
    holiday multipliers."""
    employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    trade = models.CharField('trade (when not for one employee)', max_length=80, blank=True)
    normal_rate = models.DecimalField('normal hourly cost (empty: the loaded rate)', null=True, blank=True, **COST)
    ot_mult = models.DecimalField('overtime ×', max_digits=5, decimal_places=2, default=Decimal('1.25'))
    night_mult = models.DecimalField('night overtime ×', max_digits=5, decimal_places=2, default=Decimal('1.50'))
    weekend_mult = models.DecimalField('rest day ×', max_digits=5, decimal_places=2, default=Decimal('1.50'))
    holiday_mult = models.DecimalField('public holiday ×', max_digits=5, decimal_places=2, default=Decimal('1.50'))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['trade', 'employee']

    def __str__(self):
        return str(self.employee or self.trade or 'Default')


class Crew(models.Model):
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='crews')
    name = models.CharField(max_length=80)
    foreman = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    kiosk_id = models.IntegerField('site kiosk (Attendance)', null=True, blank=True)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='usual work package')
    competencies = models.JSONField('competencies needed (codes)', default=list, blank=True, help_text='["WAH", "HOTWORK"] – checked with the site induction')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['job', 'name']

    def __str__(self):
        return f'{self.job.number} {self.name}'


class CrewMember(models.Model):
    crew = models.ForeignKey(Crew, on_delete=models.CASCADE, related_name='members')
    employee = models.ForeignKey(EMP, on_delete=models.CASCADE, related_name='+')
    trade = models.CharField(max_length=80, blank=True)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['crew', 'employee']
        unique_together = [('crew', 'employee')]


class SiteSheet(models.Model):
    """The daily site sheet of a crew: who worked on which work package, normal hours, overtime, idle time – filled from the site kiosk punches."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='site_sheets')
    crew = models.ForeignKey(Crew, null=True, blank=True, on_delete=models.SET_NULL, related_name='sheets')
    date = models.DateField()
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('approved', 'Approved')))
    hours = models.DecimalField('hours', default=0, **QTY)
    cost = models.DecimalField(default=0, **MONEY)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-date', 'job']

    def __str__(self):
        return self.number or f'Sheet {self.pk}'


class SiteSheetLine(models.Model):
    sheet = models.ForeignKey(SiteSheet, on_delete=models.CASCADE, related_name='lines')
    employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.CASCADE, related_name='+', help_text='empty for an agency worker')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package (empty: idle)')
    normal_hours = models.DecimalField(default=0, max_digits=6, decimal_places=2)
    ot_hours = models.DecimalField('overtime hours', default=0, max_digits=6, decimal_places=2)
    ot_type = models.CharField('overtime kind', max_length=8, choices=OT_TYPES, default='normal')
    idle_hours = models.DecimalField('idle / standby hours', default=0, max_digits=6, decimal_places=2)
    source = models.CharField(max_length=6, default='manual', choices=(('manual', 'Entered'), ('punch', 'Site punches')))
    rate = models.DecimalField('hourly cost', default=0, **COST)
    cost = models.DecimalField(default=0, **MONEY)
    agency_partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='manpower supplier (agency)')
    worker_name = models.CharField('agency worker', max_length=120, blank=True)

    class Meta:
        ordering = ['sheet', 'employee']


class SharedCostRun(models.Model):
    """Camp rent, buses, fuel … of a month spread over the jobs by man-days on site."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    month = models.DateField()
    kind = models.CharField(max_length=10, default='camp', choices=(('camp', 'Camp / accommodation'), ('transport', 'Transport'), ('other', 'Other site costs')))
    account = models.CharField('GL account (cost of the month from it)', max_length=20, blank=True)
    amount = models.DecimalField('amount to spread', default=0, **MONEY)
    category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='job cost category')
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('posted', 'Posted to the jobs')))
    man_days = models.DecimalField('man-days', default=0, **QTY)

    class Meta:
        ordering = ['-month', 'kind']

    def __str__(self):
        return self.number or f'{self.get_kind_display()} {self.month:%m/%Y}'


class SharedCostLine(models.Model):
    run = models.ForeignKey(SharedCostRun, on_delete=models.CASCADE, related_name='lines')
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='shared_costs')
    man_days = models.DecimalField('man-days', default=0, **QTY)
    amount = models.DecimalField(default=0, **MONEY)

    class Meta:
        ordering = ['run', 'job']


class UnitAllocation(models.Model):
    """A developer's job cost spread over the units it builds (by area, value or equally); on handover of a sold unit its cost is cost of sale."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='unit_allocations')
    unit_id = models.IntegerField('unit (Property)')
    unit_label = models.CharField(max_length=80, blank=True)
    basis = models.CharField(max_length=6, default='area', choices=(('area', 'Area'), ('value', 'Sale value'), ('equal', 'Equally')))
    weight = models.DecimalField(default=0, **QTY)
    share_pct = models.DecimalField('share %', max_digits=9, decimal_places=4, default=0)
    amount = models.DecimalField('cost of the unit', default=0, **MONEY)
    sale_id = models.IntegerField('sale contract (Property)', null=True, blank=True)
    cos_entry = models.CharField('cost of sale journal', max_length=30, blank=True)

    class Meta:
        ordering = ['job', 'unit_label']
        unique_together = [('job', 'unit_id')]


# ====================================================================== v1.98.0 building blocks
class Retainer(models.Model):
    """A fixed fee billed every period (monthly or quarterly) for a job, with the hours it includes and the rate of the hours above them."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='retainers')
    title = models.CharField(max_length=200)
    amount = models.DecimalField('fee per period', default=0, **MONEY)
    period = models.CharField(max_length=10, default='monthly', choices=(('monthly', 'Monthly'), ('quarterly', 'Quarterly')))
    start = models.DateField()
    end = models.DateField(null=True, blank=True)
    hours_included = models.DecimalField('hours included per period', default=0, **QTY)
    overage_rate = models.DecimalField('rate of the hours above', default=0, **COST)
    status = models.CharField(max_length=10, default='active', choices=(('draft', 'Draft'), ('active', 'Active'), ('ended', 'Ended')))

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.number} {self.title}'.strip()


class RetainerPeriod(models.Model):
    retainer = models.ForeignKey(Retainer, on_delete=models.CASCADE, related_name='periods')
    period_from = models.DateField()
    period_to = models.DateField()
    hours = models.DecimalField('hours worked', default=0, **QTY)
    overage_hours = models.DecimalField('hours above', default=0, **QTY)
    amount = models.DecimalField(default=0, **MONEY)
    doc_id = models.IntegerField(null=True, blank=True)
    doc_number = models.CharField('invoice', max_length=30, blank=True)

    class Meta:
        ordering = ['retainer', 'period_from']
        unique_together = [('retainer', 'period_from')]


class PassThrough(models.Model):
    """A cost of the job billed on to the customer at cost or with a markup (permits, utility connections, third-party tests …)."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='pass_throughs')
    entry = models.ForeignKey(JobCostEntry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='cost entry of the job')
    description = models.CharField(max_length=255, blank=True, help_text='empty: the description of the cost entry')
    cost = models.DecimalField(default=0, **MONEY)
    markup_pct = models.DecimalField('markup %', max_digits=6, decimal_places=2, default=0)
    price = models.DecimalField('billed', default=0, **MONEY)
    status = models.CharField(max_length=8, default='to_bill', choices=(('to_bill', 'To bill'), ('billed', 'Billed')))
    doc_id = models.IntegerField(null=True, blank=True)
    doc_number = models.CharField('invoice', max_length=30, blank=True)

    class Meta:
        ordering = ['job', '-id']


class Deployment(models.Model):
    """A person or a piece of equipment deployed on a job for a period at a daily cost; one resource is never on two jobs at the same time."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='deployments')
    kind = models.CharField(max_length=9, default='equipment', choices=(('employee', 'Employee'), ('equipment', 'Equipment')))
    employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    resource = models.CharField('equipment', max_length=120, blank=True)
    asset_id = models.IntegerField('asset', null=True, blank=True)
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    date_from = models.DateField()
    date_to = models.DateField()
    daily_cost = models.DecimalField(default=0, **COST)
    note = models.CharField(max_length=255, blank=True)
    posted = models.JSONField('charged to Accounting', default=dict, blank=True, help_text='v1.106.5 {month: amount posted}')

    class Meta:
        ordering = ['-date_from']


class CostAccrual(models.Model):
    """A cost of work done that is not billed yet (a month-end accrual): job cost and a journal now, reversed when the bill comes."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='accruals')
    date = models.DateField()
    category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='cost category')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    description = models.CharField(max_length=255)
    amount = models.DecimalField(default=0, **MONEY)
    reverse_on = models.DateField('reverse on')
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('posted', 'Posted'), ('reversed', 'Reversed')))
    entry_number = models.CharField('journal', max_length=30, blank=True)
    reversal_number = models.CharField('reversal', max_length=30, blank=True)

    class Meta:
        ordering = ['-date', '-id']


class FormulaTemplate(models.Model):
    """A quantity formula for estimate lines: e.g. wall paint = 2 × (L + W) × H − openings."""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    expression = models.CharField(max_length=255, help_text='Variables in capitals, + − × ÷ ( ) and numbers, e.g. 2*(L+W)*H-O')
    variables = models.JSONField(default=list, blank=True, help_text='[{"code": "L", "label": "Length (m)"}]')
    unit = models.CharField(max_length=12, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Booking(models.Model):
    """A shared resource (crane, hoist, meeting room, vehicle) booked for a job for a time; overlapping bookings of the same resource are refused."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='bookings')
    resource = models.CharField(max_length=120)
    start = models.DateTimeField()
    end = models.DateTimeField()
    hourly_cost = models.DecimalField(default=0, **COST)
    category = models.ForeignKey(CostCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='cost category')
    status = models.CharField(max_length=10, default='booked', choices=(('booked', 'Booked'), ('used', 'Used'), ('cancelled', 'Cancelled')))
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['start']


class FundingSource(models.Model):
    """Where the money of a job comes from: owner equity, a bank loan, a grant, the customer's payments – committed and drawn."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='funding')
    name = models.CharField(max_length=150)
    kind = models.CharField(max_length=10, default='loan', choices=(('equity', 'Owner equity'), ('loan', 'Bank / project loan'), ('grant', 'Grant'),
                                                                     ('customer', 'Customer payments'), ('other', 'Other')))
    committed = models.DecimalField(default=0, **MONEY)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['job', 'name']

    def __str__(self):
        return self.name


class FundingDraw(models.Model):
    source = models.ForeignKey(FundingSource, on_delete=models.CASCADE, related_name='draws')
    date = models.DateField()
    amount = models.DecimalField(default=0, **MONEY)
    reference = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['-date']


class AgencyInvoice(models.Model):
    """A manpower supplier's invoice for a month matched to the hours of its workers on the approved site sheets before the bill is made."""
    number = models.CharField(max_length=24, blank=True, db_index=True)
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='manpower supplier')
    month = models.DateField()
    supplier_ref = models.CharField("supplier's invoice no.", max_length=60, blank=True)
    hours_billed = models.DecimalField(default=0, **QTY)
    amount = models.DecimalField('amount billed', default=0, **MONEY)
    hours_on_sheets = models.DecimalField('hours on the site sheets', default=0, **QTY)
    cost_on_sheets = models.DecimalField('cost on the site sheets', default=0, **MONEY)
    difference = models.DecimalField('amount − cost on the sheets', default=0, **MONEY)
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('matched', 'Matched'), ('disputed', 'Disputed'), ('billed', 'Billed')))
    doc_id = models.IntegerField(null=True, blank=True)
    doc_number = models.CharField('bill', max_length=30, blank=True)

    class Meta:
        ordering = ['-month', '-id']


class ManpowerPlan(models.Model):
    """The headcount a job plans by trade and week, against the people assigned to its crews and present on its site sheets."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='manpower')
    trade = models.CharField(max_length=80)
    week = models.DateField('week (Monday)')
    planned = models.DecimalField('planned headcount', default=0, max_digits=8, decimal_places=1)

    class Meta:
        ordering = ['job', 'week', 'trade']
        unique_together = [('job', 'trade', 'week')]


# ====================================================================== v1.99.0 completion
APPROVAL_DOCS = (('estimate', 'Estimate'), ('revision', 'Estimate revision'), ('mreq', 'Site material request'))


class ApprovalLevel(models.Model):
    """One level of the approval of estimates, revisions or site material requests: who approves, from which amount, escalation."""
    document = models.CharField(max_length=10, choices=APPROVAL_DOCS, default='estimate')
    sequence = models.PositiveSmallIntegerField('level', default=1)
    name = models.CharField('approver role', max_length=80)
    users = models.ManyToManyField(USER, blank=True, related_name='+', verbose_name='approving users')
    role = models.CharField('or anybody with the role', max_length=20, blank=True, choices=(('', '–'),) + tuple((k, v.split(' –')[0]) for k, v in ROLES))
    min_amount = models.DecimalField('only from amount', default=0, **MONEY)
    escalation_hours = models.PositiveIntegerField('escalate after (hours)', default=0)
    escalate_to = models.ManyToManyField(USER, blank=True, related_name='+', verbose_name='escalate to')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['document', 'sequence']

    def __str__(self):
        return f'{self.get_document_display()} {self.sequence}: {self.name}'


class Approval(models.Model):
    document = models.CharField('kind of document', max_length=10, choices=APPROVAL_DOCS)
    object_id = models.IntegerField()
    label = models.CharField('document', max_length=200, blank=True)
    amount = models.DecimalField(default=0, **MONEY)
    level = models.ForeignKey(ApprovalLevel, null=True, on_delete=models.SET_NULL, related_name='+')
    sequence = models.PositiveSmallIntegerField('level', default=1)
    name = models.CharField('approver role', max_length=80)
    state = models.CharField(max_length=10, default='waiting', choices=(('waiting', 'Waiting'), ('pending', 'Pending (your turn)'), ('approved', 'Approved'),
                                                                        ('rejected', 'Rejected'), ('cancelled', 'Cancelled')))
    pending_since = models.DateTimeField(null=True, blank=True)
    escalated = models.BooleanField(default=False)
    done_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    done_at = models.DateTimeField(null=True, blank=True)
    comment = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['document', 'object_id'])]


class BudgetMonth(models.Model):
    """The budget of a job by month (category and work package) – for jobs budgeted month by month."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='budget_months')
    month = models.DateField()
    category = models.ForeignKey(CostCategory, on_delete=models.PROTECT, related_name='+', verbose_name='cost category')
    package = models.ForeignKey(WorkPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='work package')
    amount = models.DecimalField('budget', default=0, **MONEY)

    class Meta:
        ordering = ['job', 'month', 'category__code']


class JobCustomer(models.Model):
    """Another customer of a job (several customers per job): billed on the job with its own balance and retention."""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='customers')
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    share_pct = models.DecimalField('share of the contract %', max_digits=6, decimal_places=2, null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['job', 'partner__name']
        unique_together = [('job', 'partner')]


class PlanTemplate(models.Model):
    """A plan of tasks for a kind of job (survey → shop drawings → approvals → installation → testing → handover): the tasks of a new job."""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    pack = models.CharField('industry pack', max_length=20, blank=True)
    steps = models.JSONField(default=list, blank=True, help_text='[{"name": "Survey", "days": 3, "package": "GEN", "hold_point": false, "permit": ""}]')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['pack', 'code']

    def __str__(self):
        return f'{self.code} {self.name}'


STAGE_STATUS = (('planned', 'Planned'), ('released', 'Released'))


class RetentionStage(models.Model):
    """v1.100.0 a stage of the job's retention release schedule – e.g. 50 % at practical completion, 50 % at the end of the defects period"""
    job = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name='ret_stages')
    sequence = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=80)
    pct = models.DecimalField('% of the retention held', max_digits=6, decimal_places=2, default=50)
    due_date = models.DateField('release on', null=True, blank=True)
    status = models.CharField(max_length=10, choices=STAGE_STATUS, default='planned')
    amount = models.DecimalField('released', default=0, **MONEY)
    document = models.CharField('invoice', max_length=40, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['job', 'sequence', 'id']

    def __str__(self):
        return f'{self.job.number} {self.name}'


from ZeoMasters.models import ProposalPageBase  # noqa: E402  v1.101.3


class EstimatePage(ProposalPageBase):
    """v1.101.3 a page of the estimate's proposal typed for this estimate (understanding, scope, method …)"""
    estimate = models.ForeignKey(Estimate, on_delete=models.CASCADE, related_name='proposal_pages')

    class Meta:
        ordering = ['estimate', 'sequence', 'id']
        verbose_name = 'Proposal page'
