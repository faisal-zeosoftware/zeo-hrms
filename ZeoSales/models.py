"""ZEO Sales (v1.77.0) – order to cash on the shared masters: quotations and sales orders (from CRM too), prices from the price books
and discount rules, credit control, deliveries through Inventory (partial, backorders), invoices through Accounting (by order or by
delivery, down payments), returns (stock back and a credit note), commissions of the salespeople."""
from decimal import Decimal
from django.conf import settings
from django.db import models

from zeo.appkit.docrows import DocRowFields   # v1.86.0 (#222)
from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, PackItem, SequenceBase

# v1.107.2 (test finding 3): the place of supply was a free 2-letter box – "Dubai" was saved as "Du"; now a list of the VAT emirate codes
EMIRATES = (('AZ', 'Abu Dhabi'), ('DU', 'Dubai'), ('SH', 'Sharjah'), ('AJ', 'Ajman'), ('UQ', 'Umm Al Quwain'), ('RK', 'Ras Al Khaimah'), ('FU', 'Fujairah'))

USER = settings.AUTH_USER_MODEL
BRANCH = 'OrganisationManager.brnch_mstr'
PARTNER = 'ZeoMasters.Partner'
PRODUCT = 'ZeoMasters.Product'
EMP = 'EmpManagement.emp_master'
MONEY = dict(max_digits=18, decimal_places=3)
QTY = dict(max_digits=16, decimal_places=4)

ROLES = (('sal_manager', 'Sales manager – prices, discounts, credit, approvals'),
         ('sal_user', 'Salesperson – quotations and orders'),
         ('sal_billing', 'Sales billing – deliveries, invoices, returns'),
         ('sal_viewer', 'Sales viewer (read only)'),
         ('sal_credit', 'Credit controller – second-level credit approvals and credit limits'))   # v1.89.0 (#197)
STATUS = (('quote', 'Quotation'), ('sent', 'Quotation sent'), ('approval', 'Waiting for approval'), ('confirmed', 'Confirmed'), ('hold', 'On credit hold'),
          ('credit', 'Waiting for credit approval'), ('part_delivered', 'Partly delivered'), ('delivered', 'Delivered'), ('invoiced', 'Invoiced'), ('closed', 'Closed'), ('cancelled', 'Cancelled'),
          ('lost', 'Lost'), ('merged', 'Merged into another order'))
INVOICE_POLICY = (('delivered', 'Invoice what was delivered'), ('ordered', 'Invoice what was ordered (services, advance billing)'))
CREDIT = (('off', 'No credit control'), ('warn', 'Warn when over the limit or overdue'), ('approval', 'Ask for credit approval when over the limit or overdue'),
          ('block', 'Hold the order when over the limit or overdue'))
MADE_IN = (('ledger', 'ZEO Accounting'), ('connected', 'The connected accounting (Odoo / Zoho Books) – its numbering and VAT'),
           ('export', 'ZEO Sales & Purchase – ZEO prints the tax invoice; the journal goes to the Excel / CSV export'))   # v1.89.0 (#192)
RULE_KINDS = (('percent', 'Discount %'), ('price', 'Fixed price'), ('free', 'Buy X get Y free'))
RETURN_STATUS = (('draft', 'Draft'), ('done', 'Done'), ('cancelled', 'Cancelled'))
SHIP_STEPS = (('1', 'One step – deliver'), ('2', 'Two steps – pick, then ship'), ('3', 'Three steps – pick, pack, then ship'))
DELIVERY_STEPS = (('picking', 'To pick'), ('packing', 'To pack'), ('ready', 'Ready to ship'), ('shipped', 'Shipped'), ('delivered', 'Delivered (signed)'),
                  ('cancelled', 'Cancelled'))
CHARGE_METHODS = (('fixed', 'Fixed per order'), ('weight', 'Per kg'), ('percent', '% of the order (net)'))
ORDER_KINDS = (('standard', 'Standard order'), ('blanket', 'Blanket / framework order'), ('calloff', 'Call-off'))
PRICE_METHODS = (('price', 'Contract price'), ('discount', 'Discount % on the list price'), ('costplus', 'Cost plus %'))
AGREEMENT_STATUS = (('draft', 'Draft'), ('approval', 'Waiting for approval'), ('active', 'Active'), ('expired', 'Expired'), ('cancelled', 'Cancelled'))
HOLD_BLOCKS = (('both', 'Delivery and invoicing'), ('delivery', 'Delivery only'), ('invoice', 'Invoicing only'))
HOLD_RELEASE = (('manager', 'The sales manager'), ('billing', 'Sales billing or the manager'), ('any', 'Any sales user'))


class SalesSettings(AppSettingsBase):
    currency = models.CharField(max_length=3, default='AED')
    invoice_policy = models.CharField(max_length=10, choices=INVOICE_POLICY, default='delivered')
    credit_control = models.CharField(max_length=8, choices=CREDIT, default='warn')
    # v1.105.4 quotation reminders, the online payment link, free-of-charge and sample lines
    quote_remind_days = models.PositiveSmallIntegerField('remind the salesperson before a quotation expires (days)', default=3)
    payment_link = models.CharField('online payment link', max_length=300, blank=True, help_text='e.g. https://pay.example.com/?amount={amount}&ref={ref} – {amount} {ref} {name}')
    samples_account = models.CharField('samples and gifts account', max_length=20, default='6460', blank=True)
    deemed_vat = models.BooleanField('VAT on samples and gifts above the limit (deemed supply)', default=True)
    gift_limit = models.DecimalField('samples / gifts free of VAT per customer in 12 months', default=500, **MONEY)
    overdue_days = models.PositiveSmallIntegerField('hold when an invoice is overdue by more than (days)', default=30)
    quote_days = models.PositiveSmallIntegerField('quotation valid for (days)', default=30)
    approve_discount = models.DecimalField('discount above this % needs the sales manager', max_digits=6, decimal_places=2, null=True, blank=True)
    approve_amount = models.DecimalField('orders above this amount need the sales manager', null=True, blank=True, **MONEY)
    default_warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    commission_on = models.CharField('commission when', max_length=8, choices=(('invoiced', 'Invoiced'), ('paid', 'Paid')), default='paid')
    min_margin = models.DecimalField('warn below this margin %', max_digits=6, decimal_places=2, null=True, blank=True)
    # v1.82.0 combining documents – off by default (only standard features on)
    allow_merge_quotes = models.BooleanField('allow merging quotations into one order', default=False)
    allow_combine_delivery = models.BooleanField('allow delivering several orders on one delivery note', default=False)
    # v1.89.0 (#197) credit approvals
    credit_level2_pct = models.DecimalField('credit approval by the credit controller when over the limit by more than (%)', max_digits=6, decimal_places=2,
                                            null=True, blank=True)
    credit_level2_amount = models.DecimalField('… or by more than (amount)', null=True, blank=True, **MONEY)
    credit_pdc_reduces = models.BooleanField('post-dated cheques in hand reduce the amount owed', default=True)
    credit_auto_hold_days = models.PositiveSmallIntegerField('put a customer on credit hold when an invoice is overdue by more than (days)', null=True, blank=True,
                                                             help_text='Released by itself when it is paid; empty = never')
    credit_limit_approval = models.BooleanField('credit limits are set by an approved request', default=False)
    # v1.89.0 (#196) third-party billing is the feature "Sold to and Bill to another company" (Settings › Features; off as standard)
    bill_to_owes = models.CharField('when Bill to is another company, the invoice is owed by', max_length=8, default='bill_to',
                                    choices=(('bill_to', 'The Bill to company (the invoice and the statement are in its name)'),
                                             ('customer', 'The customer (Sold to) – Bill to is only printed')))
    invoices_in = models.CharField('invoices are made in', max_length=10, choices=MADE_IN, default='ledger',
                                   help_text='Without ZEO Accounting: the connected accounting, or ZEO Sales with the journal export. '
                                             'Credit control is off when the customer balance is not in ZEO.')   # v1.89.0 (#192)
    approve_longer_term = models.BooleanField('a payment term longer than the customer\'s needs the sales manager', default=True)   # v1.89.0 (#198)

    class Meta:   # v1.80.4 the roles' rights (as Inventory) – before, the role groups had no rights and only administrators could use the app
        permissions = [(k, f'Sales role: {v}') for k, v in ROLES]

    approve_margin = models.DecimalField('orders below this margin % need the sales manager', max_digits=6, decimal_places=2, null=True, blank=True)   # v1.83.3.1
    rebate_account = models.CharField('volume rebates to account', max_length=20, default='4100', blank=True)
    ship_steps = models.CharField('delivery steps', max_length=1, choices=SHIP_STEPS, default='1')   # v1.83.3.2
    reserve_on_confirm = models.BooleanField('reserve the stock when an order is confirmed', default=False)
    gs1_prefix = models.CharField('GS1 company prefix (for SSCC)', max_length=12, blank=True, help_text='7 to 10 digits from GS1 UAE; the extension digit is 0')
    sscc_next = models.PositiveIntegerField('next SSCC serial', default=1)
    shipping_account = models.CharField('shipping charges to account', max_length=20, default='4050', blank=True)
    retention_account = models.CharField('retentions to account', max_length=20, default='1240', blank=True)   # v1.83.3.3
    discount_account = models.CharField('cash discounts to account', max_length=20, default='4100', blank=True)
    commission_expense_account = models.CharField('commission expense account', max_length=20, default='6300', blank=True)   # v1.83.3.4
    commission_payable_account = models.CharField('commissions payable account', max_length=20, default='2190', blank=True)
    accrue_commissions = models.BooleanField('accrue the commissions in ZEO Accounting when a statement is approved', default=False,
                                             help_text='Dr commission expense / Cr commissions payable at the end of the month (employees); map the payroll commission to the payable account')   # v1.92.0


class SalesSequence(SequenceBase):
    pass


class SalesEvent(EventBase):
    pass


class SalesFile(FileBase):
    pass


class Team(PackItem):
    name = models.CharField(max_length=80)
    leader = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    members = models.ManyToManyField(EMP, blank=True, related_name='+')
    commission = models.DecimalField('commission % (default)', max_digits=6, decimal_places=2, default=0)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Salesperson(models.Model):
    """v1.89.0 (#199) who sells: an employee (paid through payroll) or an external agent (a business partner – paid by a supplier bill)"""
    kind = models.CharField(max_length=8, choices=(('employee', 'Employee'), ('agent', 'External agent')), default='employee')
    employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='agent (business partner)')
    name = models.CharField(max_length=120, blank=True, help_text='Empty = the employee or the agent')
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.SET_NULL, related_name='salespeople')
    territory = models.CharField(max_length=80, blank=True)
    split_with = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='share the commission with')
    split_pct = models.DecimalField('share of the other (%)', max_digits=5, decimal_places=2, default=0, help_text='e.g. 40 = 60 / 40')
    own_only = models.BooleanField('sees only own customers and orders', default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        if self.name:
            return self.name
        e = self.employee
        if e is not None:
            nm = ' '.join(x for x in (getattr(e, 'emp_first_name', ''), getattr(e, 'emp_last_name', '')) if x).strip()
            return nm or str(e)
        return str(self.partner or f'#{self.pk}')


class CustomerSalesperson(models.Model):
    """v1.89.0 (#199) the default salesperson (and territory) of a customer"""
    partner = models.OneToOneField(PARTNER, on_delete=models.CASCADE, related_name='+', verbose_name='customer')
    salesperson = models.ForeignKey(Salesperson, on_delete=models.CASCADE, related_name='customers')
    territory = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ['partner']


class CommissionPlan(models.Model):
    """v1.89.0 (#199) how commission is worked out; the most specific plan of a line wins (item > category > salesperson > team > all)"""
    name = models.CharField(max_length=80)
    salesperson = models.ForeignKey(Salesperson, null=True, blank=True, on_delete=models.CASCADE, related_name='plans')
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.CASCADE, related_name='plans')
    category = models.ForeignKey('ZeoMasters.ProductCategory', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    basis = models.CharField('on', max_length=6, choices=(('sales', 'Sales (net of VAT)'), ('margin', 'Margin (gross profit)')), default='sales')
    percent = models.DecimalField('commission %', max_digits=6, decimal_places=2, default=0)
    slabs = models.JSONField('slabs', default=list, blank=True, help_text='[[up to, %], …] on the month\'s sales of the salesperson, e.g. [[100000, 2], [null, 3]]')
    per_unit = models.DecimalField('fixed amount per unit', default=0, **MONEY)
    leader_pct = models.DecimalField('team leader share (% of the base)', max_digits=6, decimal_places=2, default=0)
    target_bonus_pct = models.DecimalField('bonus % of sales when the month\'s target is reached', max_digits=6, decimal_places=2, default=0)
    no_commission_after_days = models.PositiveSmallIntegerField('none when paid after (days)', null=True, blank=True)
    min_margin_pct = models.DecimalField('none below margin %', max_digits=6, decimal_places=2, null=True, blank=True)
    below_min_price = models.BooleanField('none on lines sold below the minimum price', default=True)
    # v1.92.0 (#199 + the other team's 1.83.3.4 commission rules)
    tiers = models.JSONField('rates by achievement', default=list, blank=True,
                             help_text='[[% of the target reached, commission %], …] e.g. [[80, 3], [100, 4]] – the whole month\'s sales at the rate of the tier reached '
                                       '(the part above the plan\'s own % is added on the statement)')
    accelerator = models.DecimalField('extra % on the sales above the target', max_digits=6, decimal_places=2, default=0)
    cap = models.DecimalField('at most a month', null=True, blank=True, max_digits=18, decimal_places=2)
    discount_above = models.DecimalField('less commission when the discount is above %', max_digits=6, decimal_places=2, null=True, blank=True)
    discount_penalty = models.DecimalField('commission % less for each % of discount above it', max_digits=6, decimal_places=3, default=0)
    clawback_days = models.PositiveSmallIntegerField('taken back when the invoice is not paid after (days)', null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class SalesTarget(models.Model):
    """v1.89.0 (#199) the sales target of a salesperson or a team for a month"""
    salesperson = models.ForeignKey(Salesperson, null=True, blank=True, on_delete=models.CASCADE, related_name='targets')
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.CASCADE, related_name='targets')
    month = models.DateField(help_text='the first day of the month')
    amount = models.DecimalField('target (net sales)', **MONEY)

    class Meta:
        ordering = ['-month']


class CommissionStatement(models.Model):
    """v1.89.0 (#199) a salesperson's commission of a month: approved → payroll (employee) or a supplier bill (agent) → paid"""
    number = models.CharField(max_length=30, blank=True)
    salesperson = models.ForeignKey(Salesperson, on_delete=models.PROTECT, related_name='statements')
    month = models.DateField()
    sales = models.DecimalField('net sales of the month', default=0, **MONEY)
    target = models.DecimalField(default=0, **MONEY)
    bonus = models.DecimalField('target bonus', default=0, **MONEY)
    tier_extra = models.DecimalField('rate by achievement', default=0, **MONEY)   # v1.92.0
    accelerator = models.DecimalField('accelerator above the target', default=0, **MONEY)
    capped = models.DecimalField('less – over the monthly cap', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    accrual_entry = models.CharField('accrued in', max_length=30, blank=True)
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('approved', 'Approved'), ('paid', 'Paid'), ('cancelled', 'Cancelled')))
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    payroll_run_id = models.IntegerField(null=True, blank=True)
    bill_doc_id = models.IntegerField(null=True, blank=True)
    bill_number = models.CharField(max_length=30, blank=True)
    paid_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['-month', 'salesperson']

    def __str__(self):
        return self.number or f'{self.salesperson} {self.month:%m/%Y}'


class DiscountRule(PackItem):
    """price rules (Odoo pricelist rules / Sage 300 sales price by quantity): by item, category or every item; partner or partner tag; quantity; dates"""
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=8, choices=RULE_KINDS, default='percent')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    category = models.ForeignKey('ZeoMasters.ProductCategory', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    min_qty = models.DecimalField('from quantity', default=0, **QTY)
    value = models.DecimalField('discount % / price', default=0, max_digits=18, decimal_places=6)
    free_qty = models.DecimalField('free quantity (buy X get Y)', default=0, **QTY)
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField(default=10)

    class Meta:
        ordering = ['priority', 'name']

    def __str__(self):
        return self.name


class Order(models.Model):
    """a quotation becomes the sales order when it is confirmed (one record, as Odoo)"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    quote_number = models.CharField(max_length=30, blank=True)
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    date = models.DateField()
    valid_until = models.DateField(null=True, blank=True)
    delivery_date = models.DateField('promised delivery', null=True, blank=True)
    salesperson = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    seller = models.ForeignKey('Salesperson', null=True, blank=True, on_delete=models.SET_NULL, related_name='orders', verbose_name='salesperson / agent')   # v1.89.0 (#199)
    project = models.ForeignKey('ProjectManagement.Project', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', db_constraint=False)   # v1.93.0 (#165)
    split_seller = models.ForeignKey('Salesperson', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='shared with')   # v1.92.0
    split_pct = models.DecimalField('their share %', max_digits=6, decimal_places=2, null=True, blank=True,
                                    help_text='This order only – empty: the salesperson\'s own sharing')
    shares = models.JSONField('shared with (up to 4 more salespeople)', default=list, blank=True,
                              help_text='[{"seller": id, "pct": 20}] – this order only; the salesperson keeps the rest')   # v1.95.0 (#237)
    # v1.89.0 (#196) Sold to (= the customer) / Bill to / Ship to
    bill_to = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='bill to',
                                help_text='Empty = the customer (or its company); another company when it pays for the customer')
    bill_to_addr = models.ForeignKey('ZeoMasters.PartnerAddress', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='invoice address')
    ship_to_addr = models.ForeignKey('ZeoMasters.PartnerAddress', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='ship to')
    ship_to_once = models.TextField('one-off ship-to address', blank=True, help_text='Instead of a saved address')
    save_ship_to = models.BooleanField('save this address for the customer', default=False)
    bill_to_name = models.CharField('bill to (as issued)', max_length=200, blank=True)
    bill_to_address = models.TextField('bill-to address', blank=True)
    bill_to_trn = models.CharField('bill-to TRN', max_length=40, blank=True)
    ship_to_address = models.TextField('ship-to address', blank=True)
    ship_to_city = models.CharField('ship-to city', max_length=80, blank=True)
    ship_to_emirate = models.CharField('ship-to emirate', max_length=2, blank=True, choices=EMIRATES)
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    price_book = models.ForeignKey('ZeoMasters.PriceBook', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payment_term = models.ForeignKey('ZeoMasters.PaymentTerm', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    currency = models.CharField(max_length=3, blank=True)
    emirate = models.CharField('place of supply (emirate)', max_length=2, blank=True, choices=EMIRATES)
    reference = models.CharField('customer PO', max_length=60, blank=True)
    invoice_policy = models.CharField(max_length=10, choices=INVOICE_POLICY, blank=True, help_text='Empty: the set-up')
    status = models.CharField(max_length=16, choices=STATUS, default='quote')
    hold_reason = models.CharField(max_length=255, blank=True)
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    cost = models.DecimalField('cost of the goods', default=0, **MONEY)
    margin = models.DecimalField(default=0, **MONEY)
    invoiced = models.DecimalField(default=0, **MONEY)
    down_payment = models.DecimalField('down payment invoiced', default=0, **MONEY)
    crm_quote = models.ForeignKey('ZeoCRM.Quotation', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    crm_order = models.ForeignKey('ZeoCRM.SalesOrder', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    crm_opportunity = models.ForeignKey('ZeoCRM.Opportunity', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                        verbose_name='CRM opportunity')   # v1.106.5 quoted from a CRM opportunity
    lost_reason = models.CharField(max_length=120, blank=True)
    revision = models.PositiveSmallIntegerField(default=0)   # v1.105.4 quotation / order revisions
    revise_reason = models.CharField('revision reason', max_length=200, blank=True)
    quote_reminded_on = models.DateField(null=True, blank=True)
    notes = models.TextField('notes to the customer', blank=True)
    proposal_design = models.ForeignKey('ZeoMasters.ProposalDesign', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                        verbose_name='proposal design')   # v1.101.3
    terms = models.TextField('terms and conditions', blank=True)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    merged_into = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='merged_from', verbose_name='merged into')   # v1.82.0
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    # v1.83.3.1
    order_type = models.ForeignKey('OrderType', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    kind = models.CharField(max_length=10, choices=ORDER_KINDS, default='standard')
    blanket = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='calloffs', verbose_name='blanket order')
    blanket_until = models.DateField('call-offs until', null=True, blank=True)
    hold = models.ForeignKey('HoldReason', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='on hold')
    hold_note = models.CharField(max_length=200, blank=True)
    held_at = models.DateTimeField(null=True, blank=True)
    held_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='put on hold by')
    # v1.83.3.2
    carrier = models.ForeignKey('Carrier', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    incoterm = models.CharField('Incoterm', max_length=3, blank=True, choices=(('', '–'), ('EXW', 'EXW Ex works'), ('FCA', 'FCA Free carrier'), ('FOB', 'FOB Free on board'),
                                                                              ('CFR', 'CFR Cost and freight'), ('CIF', 'CIF Cost, insurance and freight'),
                                                                              ('CPT', 'CPT Carriage paid to'), ('CIP', 'CIP Carriage and insurance paid to'),
                                                                              ('DAP', 'DAP Delivered at place'), ('DPU', 'DPU Delivered at place unloaded'),
                                                                              ('DDP', 'DDP Delivered duty paid')))
    port_of_loading = models.CharField(max_length=60, blank=True)
    destination = models.CharField('port / place of destination', max_length=60, blank=True)
    consignment_warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                              verbose_name='consignment stock at the customer', help_text='Goods go there on delivery and are invoiced when the customer uses them')
    counter = models.BooleanField('counter / cash sale', default=False)
    # v1.83.3.3
    billing = models.CharField('billing', max_length=10, blank=True, choices=(('', 'By delivery / order (policy)'), ('milestone', 'By milestones'),
                                                                              ('recurring', 'Recurring (subscription)')))
    retention_pct = models.DecimalField('retention % held from each invoice', max_digits=6, decimal_places=2, default=0)
    retention_held = models.DecimalField('retention held', default=0, **MONEY)
    retention_released = models.DecimalField('retention released', default=0, **MONEY)
    recur_every = models.CharField('invoice every', max_length=10, blank=True, choices=(('', '–'), ('month', 'Month'), ('quarter', 'Quarter'), ('year', 'Year')))
    recur_next = models.DateField('next invoice', null=True, blank=True)
    recur_until = models.DateField('invoices until', null=True, blank=True)
    cash_discount_pct = models.DecimalField('cash discount %', max_digits=6, decimal_places=2, default=0)
    cash_discount_days = models.PositiveSmallIntegerField('if paid within (days)', default=0)
    accept_token = models.CharField(max_length=40, blank=True, db_index=True)
    accepted_by = models.CharField('accepted by (customer)', max_length=120, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or self.quote_number or 'Draft'


class OrderLine(DocRowFields):   # v1.86.0 (#222) item, section, note and text rows; optional rows; the unit
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    description = models.CharField(max_length=255, blank=True)
    qty = models.DecimalField(default=1, **QTY)
    price = models.DecimalField(default=0, max_digits=18, decimal_places=6)
    discount = models.DecimalField('discount %', default=0, max_digits=6, decimal_places=3)
    rule = models.ForeignKey(DiscountRule, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='price rule applied')
    tax_code = models.CharField('VAT code', max_length=15, blank=True, help_text='Accounting tax code (SR, ZR, EX …)')
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    unit_cost = models.DecimalField(default=0, max_digits=18, decimal_places=6)
    delivered = models.DecimalField('delivered', default=0, **QTY)
    invoiced_qty = models.DecimalField('invoiced', default=0, **QTY)
    returned = models.DecimalField('returned', default=0, **QTY)
    is_service = models.BooleanField(default=False)
    origin = models.ForeignKey(Order, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='from quotation')   # v1.82.0 merged
    # v1.83.3.1
    customer_code = models.CharField("customer's item code", max_length=60, blank=True)
    price_source = models.CharField('price from', max_length=200, blank=True)
    agreement = models.ForeignKey('PriceAgreement', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    blanket_line = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='calloff_lines')
    schedule = models.JSONField('delivery schedule', default=list, blank=True, help_text='[{date, qty}] – the quantities to deliver by date')   # v1.83.3.2
    reserved = models.DecimalField('stock reserved', default=0, **QTY)
    used = models.DecimalField('used by the customer (consignment)', default=0, **QTY)
    is_shipping = models.BooleanField('shipping charge', default=False)
    drop_ship = models.BooleanField('drop ship (the supplier delivers)', default=False)   # v1.83.3.4
    supplier = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='supplier (drop ship / special order)')
    special_order = models.BooleanField('special order (bought for this order)', default=False)   # v1.95.0 (#236)
    po_number = models.CharField('purchase order', max_length=30, blank=True)
    foc = models.CharField('free of charge', max_length=6, blank=True, default='',
                           choices=(('', '—'), ('bonus', 'Bonus goods (part of the sale)'), ('sample', 'Sample / gift')),
                           help_text='v1.105.4 no price; the cost of a sample goes to samples and gifts, with VAT above the yearly limit')

    class Meta:
        ordering = ['order', 'sequence', 'id']
        default_manager_name = 'items'   # order.lines: the item rows that count (no sections, notes, optional rows)


class Delivery(models.Model):
    """one delivery of an order: the Inventory delivery document it posted"""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='deliveries')
    date = models.DateField()
    stock_doc_id = models.IntegerField(null=True, blank=True)
    stock_number = models.CharField(max_length=30, blank=True)
    lines = models.JSONField(default=list, blank=True, help_text='[{line, qty}]')
    value = models.DecimalField('cost of the goods', default=0, **MONEY)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    invoice_number = models.CharField('invoiced on', max_length=30, blank=True)   # v1.82.0 one invoice for several deliveries
    # v1.83.3.2
    number = models.CharField(max_length=30, blank=True, db_index=True)
    status = models.CharField(max_length=10, choices=DELIVERY_STEPS, default='shipped')
    ship_to = models.TextField('ship to', blank=True)   # v1.92.0 the address it went to (as on the order when delivered)
    carrier = models.ForeignKey('Carrier', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tracking_no = models.CharField('tracking number', max_length=60, blank=True)
    consignment = models.BooleanField('to the consignment stock at the customer', default=False)
    pod_name = models.CharField('received by', max_length=80, blank=True)
    pod_at = models.DateTimeField('received at', null=True, blank=True)
    pod_note = models.CharField('remarks', max_length=200, blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or self.stock_number or f'Delivery {self.pk}'


class Invoice(models.Model):
    """an Accounting invoice made from an order (the document lives in Accounting)"""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='invoices')
    kind = models.CharField(max_length=10, choices=(('invoice', 'Invoice'), ('down', 'Down payment'), ('credit', 'Credit note'), ('milestone', 'Milestone'),
                                                    ('recurring', 'Recurring'), ('retention', 'Retention release'),
                                                    ('progress', 'Part invoice')), default='invoice')   # v1.103.0 progress: a % or an amount of the quotation
    date = models.DateField()
    doc_id = models.IntegerField(null=True, blank=True)
    doc_number = models.CharField(max_length=30, blank=True)
    total = models.DecimalField(default=0, **MONEY)
    lines = models.JSONField(default=list, blank=True)
    made_in = models.CharField(max_length=10, choices=MADE_IN, default='ledger')   # v1.89.0 (#192) doc_id → a TaxInvoice when not "ledger"
    retention = models.DecimalField('retention held', default=0, **MONEY)   # v1.83.3.3
    discount_doc = models.CharField('cash discount credit note', max_length=30, blank=True)

    class Meta:
        ordering = ['-date', '-id']


class TaxInvoice(models.Model):
    """v1.89.0 (#192) a tax invoice / credit note made by ZEO Sales when invoices are not made in ZEO Accounting: printed by ZEO (export) or
    sent to the connected accounting, which gives it its number (connected); its journal is in Accounting integration › Journals"""
    number = models.CharField(max_length=40, blank=True, db_index=True)
    kind = models.CharField(max_length=8, default='invoice', choices=(('invoice', 'Tax invoice'), ('credit', 'Tax credit note')))
    made_in = models.CharField(max_length=10, choices=MADE_IN, default='export')
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.SET_NULL, related_name='tax_invoices')
    original = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='credits', verbose_name='credit note of')
    date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    payment_term = models.ForeignKey('ZeoMasters.PaymentTerm', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    currency = models.CharField(max_length=3, blank=True)
    emirate = models.CharField('place of supply (emirate)', max_length=2, blank=True, choices=EMIRATES)
    reference = models.CharField(max_length=60, blank=True)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, default='issued', choices=(('issued', 'Issued'), ('cancelled', 'Cancelled')))
    sync_status = models.CharField('accounting', max_length=12, blank=True)
    journal = models.CharField('journal', max_length=30, blank=True)
    # v1.89.0 (#196) the addresses as issued (a later change of the partner never changes this document)
    sold_to_name = models.CharField('sold to', max_length=200, blank=True)
    bill_to_name = models.CharField('bill to', max_length=200, blank=True)
    bill_to_address = models.TextField('bill-to address', blank=True)
    bill_to_trn = models.CharField('bill-to TRN', max_length=40, blank=True)
    ship_to_address = models.TextField('ship-to address', blank=True)
    paid = models.DecimalField('paid', default=0, **MONEY)   # v1.92.0 Record payment (a ZEO tax invoice: no Accounting to see it)
    paid_on = models.DateField('fully paid on', null=True, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Tax invoice #{self.pk}'


class TaxInvoiceLine(DocRowFields):
    ROWS_PARENT = 'invoice'
    invoice = models.ForeignKey(TaxInvoice, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    description = models.CharField(max_length=255, blank=True)
    qty = models.DecimalField(default=1, **QTY)
    price = models.DecimalField(default=0, max_digits=18, decimal_places=6)
    discount = models.DecimalField('discount %', default=0, max_digits=6, decimal_places=3)
    tax_code = models.CharField('VAT code', max_length=15, blank=True)
    vat_rate = models.DecimalField('VAT %', max_digits=6, decimal_places=2, default=0)
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    account_code = models.CharField('income account', max_length=20, blank=True)

    class Meta:
        ordering = ['invoice', 'sequence', 'id']


class Return(models.Model):
    number = models.CharField(max_length=30, blank=True)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name='returns')
    date = models.DateField()
    reason = models.CharField(max_length=120, blank=True)
    lines = models.JSONField(default=list, blank=True, help_text='[{line, qty}]')
    refund = models.BooleanField('credit note', default=True)
    restock = models.BooleanField('back to stock', default=True)
    status = models.CharField(max_length=10, choices=RETURN_STATUS, default='draft')
    stock_number = models.CharField(max_length=30, blank=True)
    credit_number = models.CharField(max_length=30, blank=True)
    total = models.DecimalField(default=0, **MONEY)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft return'


class Commission(models.Model):
    salesperson = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    # v1.89.0 (#199) the salesperson / agent, the plan, why (sale, return taken back, split share, team leader share, target bonus), the statement
    seller = models.ForeignKey(Salesperson, null=True, blank=True, on_delete=models.CASCADE, related_name='commissions')
    plan = models.ForeignKey(CommissionPlan, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    kind = models.CharField(max_length=8, default='sale', choices=(('sale', 'Sale'), ('return', 'Return / credit note'), ('split', 'Shared'),
                                                                  ('leader', 'Team leader share'), ('bonus', 'Target bonus'),
                                                                  ('clawback', 'Taken back – not paid in time')))
    note = models.CharField(max_length=200, blank=True)
    statement = models.ForeignKey(CommissionStatement, null=True, blank=True, on_delete=models.SET_NULL, related_name='lines')
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='commissions')
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    date = models.DateField()
    base = models.DecimalField(default=0, **MONEY)
    percent = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    amount = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, choices=(('earned', 'Earned'), ('waiting', 'Waiting for payment'), ('approved', 'Approved'), ('paid', 'Paid out'),
                                                      ('void', 'No commission (paid late)')), default='waiting')

    class Meta:
        ordering = ['-date', '-id']


class CreditRequest(models.Model):
    """v1.89.0 (#197) a credit approval: an order over the limit / beyond the credit days, or a new credit limit of a customer"""
    number = models.CharField(max_length=30, blank=True)
    kind = models.CharField(max_length=6, default='order', choices=(('order', 'Order over credit'), ('limit', 'Credit limit')))
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.CASCADE, related_name='credit_requests')
    stage = models.CharField(max_length=8, blank=True, choices=(('confirm', 'Order confirmation'), ('deliver', 'Delivery'), ('invoice', 'Invoice')))
    reason = models.TextField('reason', blank=True)
    problems = models.TextField('why', blank=True)
    exposure = models.DecimalField('owed + ordered', default=0, **MONEY)
    limit = models.DecimalField('credit limit', null=True, blank=True, **MONEY)
    over_amount = models.DecimalField('over the limit by', default=0, **MONEY)
    over_pct = models.DecimalField('over the limit by (%)', max_digits=8, decimal_places=2, default=0)
    overdue_days = models.PositiveIntegerField('oldest invoice overdue (days)', default=0)
    level = models.PositiveSmallIntegerField('approval level', default=1, choices=((1, 'Sales manager'), (2, 'Credit controller')))
    requested_limit = models.DecimalField('new credit limit', null=True, blank=True, **MONEY)
    temp_limit = models.DecimalField('temporary credit limit', null=True, blank=True, **MONEY)
    temp_until = models.DateField('temporary limit until', null=True, blank=True)
    review_date = models.DateField('credit review date', null=True, blank=True)
    grace_days = models.PositiveSmallIntegerField('grace days after the due date', null=True, blank=True)
    status = models.CharField(max_length=10, default='pending', choices=(('pending', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected'),
                                                                         ('cancelled', 'Cancelled')))
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField('decision note', max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return self.number or f'Credit request #{self.pk}'


# ------------------------------------------------------------------ v1.83.3.1 order types and templates, blanket orders, price agreements,
# customer item codes, optional lines, hold reasons, price history (#143, #145)


class OrderType(models.Model):
    """an order type with its template: the defaults and lines a new quotation of the type starts with"""
    code = models.CharField(max_length=10, unique=True, help_text='Also the prefix of the order numbers of this type (empty prefix: SO)')
    name = models.CharField(max_length=80)
    arabic_name = models.CharField('name in Arabic', max_length=120, blank=True)
    kind = models.CharField(max_length=10, choices=ORDER_KINDS, default='standard')
    prefix = models.CharField('order number prefix', max_length=8, blank=True)
    invoice_policy = models.CharField(max_length=10, choices=INVOICE_POLICY, blank=True, help_text='Empty: the set-up')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payment_term = models.ForeignKey('ZeoMasters.PaymentTerm', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    price_book = models.ForeignKey('ZeoMasters.PriceBook', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    valid_days = models.PositiveSmallIntegerField('quotation valid for (days)', null=True, blank=True)
    notes = models.TextField('notes to the customer', blank=True)
    terms = models.TextField('terms and conditions', blank=True)
    lines = models.JSONField('template lines', default=list, blank=True, help_text='[{product, description, qty}]')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class PriceAgreement(models.Model):
    """a price agreement with a customer or a customer group (a partner tag): contract prices, discounts, cost plus and quantity breaks,
    a commitment and what was used of it, volume rebates; approved by the sales manager; renewed with new dates"""
    number = models.CharField(max_length=20, blank=True, db_index=True)
    name = models.CharField(max_length=120)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    customer_group = models.CharField('customer group (partner tag)', max_length=60, blank=True, help_text='Every customer with this tag, when no customer is chosen')
    date_from = models.DateField('valid from')
    date_to = models.DateField('valid to', null=True, blank=True)
    status = models.CharField(max_length=10, choices=AGREEMENT_STATUS, default='draft')
    currency = models.CharField(max_length=3, blank=True, help_text='Empty: the company currency')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', help_text='The branch of the rebate credit notes')
    commitment_qty = models.DecimalField('committed quantity', null=True, blank=True, **QTY)
    commitment_amount = models.DecimalField('committed amount (net)', null=True, blank=True, **MONEY)
    rebate_tiers = models.JSONField('volume rebate', default=list, blank=True, help_text='[{"from": 100000, "percent": 2}, {"from": 250000, "percent": 3}] – on the net sales of the period')
    rebate_settled = models.DecimalField('rebate credited', default=0, **MONEY)
    renewed_from = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_from', '-id']

    def __str__(self):
        return f'{self.number or "Draft"} {self.name}'


class AgreementLine(models.Model):
    agreement = models.ForeignKey(PriceAgreement, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    category = models.ForeignKey('ZeoMasters.ProductCategory', null=True, blank=True, on_delete=models.CASCADE, related_name='+', help_text='Every item of the category, when no item is chosen')
    method = models.CharField(max_length=10, choices=PRICE_METHODS, default='price')
    value = models.DecimalField('price / %', default=0, max_digits=18, decimal_places=6)
    min_qty = models.DecimalField('from quantity', default=0, **QTY)

    class Meta:
        ordering = ['agreement', 'product', 'min_qty', 'id']


class CustomerItem(models.Model):
    """the customer's own code and description of an item (on its order lines; a line can be entered by it)"""
    partner = models.ForeignKey(PARTNER, on_delete=models.CASCADE, related_name='+', verbose_name='customer')
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    code = models.CharField("customer's item code", max_length=60)
    description = models.CharField("customer's description", max_length=200, blank=True)

    class Meta:
        ordering = ['partner', 'code']
        unique_together = [('partner', 'code')]

    def __str__(self):
        return f'{self.code} – {self.product}'


class HoldReason(models.Model):
    code = models.CharField(max_length=15, unique=True)
    name = models.CharField(max_length=120)
    blocks = models.CharField('stops', max_length=10, choices=HOLD_BLOCKS, default='both')
    release_by = models.CharField('released by', max_length=10, choices=HOLD_RELEASE, default='manager')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class PriceChange(models.Model):
    """every change of an item's list price, cost or a price-book price (who, when, from, to)"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    what = models.CharField(max_length=60, help_text='List price, cost, or the price book')
    old = models.DecimalField(null=True, blank=True, max_digits=18, decimal_places=6)
    new = models.DecimalField(null=True, blank=True, max_digits=18, decimal_places=6)
    changed_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-changed_at', '-id']


class RebateCredit(models.Model):
    """a volume rebate credited to a customer (the credit note made in Accounting)"""
    agreement = models.ForeignKey(PriceAgreement, on_delete=models.PROTECT, related_name='credits')
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    date = models.DateField('up to')
    volume = models.DecimalField('sales in the period', default=0, **MONEY)
    percent = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    amount = models.DecimalField('credited', default=0, **MONEY)
    doc_id = models.IntegerField(null=True, blank=True)
    doc_number = models.CharField('credit note', max_length=30, blank=True)

    class Meta:
        ordering = ['-date', '-id']


# ------------------------------------------------------------------ v1.83.3.2 fulfilment: delivery schedules, available-to-promise, reservations, pick → pack
# → ship, packages with SSCC, proof of delivery, carriers and shipping charges, export documents, consignment at the customer, counter sales (#143, #145)
class Carrier(models.Model):
    name = models.CharField(max_length=80)
    tracking_url = models.CharField('tracking link', max_length=200, blank=True, help_text='With {0} where the tracking number goes, e.g. https://…/track?n={0}')
    method = models.CharField('charge', max_length=8, choices=CHARGE_METHODS, default='fixed')
    rate = models.DecimalField('amount / per kg / %', default=0, max_digits=18, decimal_places=4)
    minimum = models.DecimalField('minimum charge', default=0, **MONEY)
    free_above = models.DecimalField('free above (order net)', null=True, blank=True, **MONEY)
    tax_code = models.CharField('VAT code', max_length=15, default='SR')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Package(models.Model):
    """a carton or pallet of a delivery with its SSCC (GS1 serial shipping container code, 18 digits with its check digit)"""
    delivery = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name='packages')
    kind = models.CharField(max_length=8, choices=(('carton', 'Carton'), ('pallet', 'Pallet')), default='carton')
    sscc = models.CharField('SSCC', max_length=18, blank=True, db_index=True)
    weight = models.DecimalField('gross weight (kg)', default=0, max_digits=12, decimal_places=3)
    lines = models.JSONField('contents', default=list, blank=True, help_text='[{line, qty}]')

    class Meta:
        ordering = ['delivery', 'id']

    def __str__(self):
        return self.sscc



# ------------------------------------------------------------------ v1.83.3.3 billing: milestones, retentions, recurring invoices, cash discounts, dunning,
# pro-forma and the customer's acceptance of a quotation (#143, #145)
class Milestone(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='milestones')
    name = models.CharField(max_length=120)
    percent = models.DecimalField('% of the order', max_digits=7, decimal_places=3, null=True, blank=True)
    amount = models.DecimalField('or an amount (net)', null=True, blank=True, **MONEY)
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=(('planned', 'Planned'), ('ready', 'Reached – to invoice'), ('invoiced', 'Invoiced')), default='planned')
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['order', 'due_date', 'id']

    def __str__(self):
        return self.name


class DunningLevel(models.Model):
    level = models.PositiveSmallIntegerField(unique=True)
    name = models.CharField(max_length=80)
    days = models.PositiveSmallIntegerField('overdue by at least (days)')
    text = models.TextField('letter text', help_text='{customer}, {total} and {days} are filled in')
    hold = models.BooleanField('put the customer on credit hold', default=False)

    class Meta:
        ordering = ['level']

    def __str__(self):
        return f'{self.level} {self.name}'


class DunningLetter(models.Model):
    number = models.CharField(max_length=20, blank=True)
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    date = models.DateField()
    level = models.ForeignKey(DunningLevel, on_delete=models.PROTECT, related_name='+')
    items = models.JSONField('overdue invoices', default=list, blank=True)
    total = models.DecimalField('overdue', default=0, **MONEY)
    days = models.PositiveSmallIntegerField('oldest overdue (days)', default=0)
    sent_to = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number



# ------------------------------------------------------------------ v1.83.3.4 commission plans, order splits, commission runs (accrued, paid through Payroll or
# a voucher, clawed back), warranties on serial numbers, drop ship through Purchase (#143)
COMM_BASIS = (('invoiced', 'Invoiced (net)'), ('collected', 'Collected (net of the invoices paid)'), ('margin', 'Margin of the invoices'))










class ItemWarranty(models.Model):
    product = models.OneToOneField(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item')
    months = models.PositiveSmallIntegerField('warranty (months)')
    terms = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['product']


class Warranty(models.Model):
    """a serial number sold with its warranty: from the delivery to the end date"""
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='item')
    serial = models.CharField(max_length=60, db_index=True)
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    delivery = models.ForeignKey(Delivery, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    start = models.DateField()
    end = models.DateField()
    claims = models.JSONField(default=list, blank=True, help_text='[{date, fault, action}]')

    class Meta:
        ordering = ['-start', 'serial']

    def __str__(self):
        return f'{self.serial} {self.product}'


class WebStore(models.Model):
    """v1.96.0 (#244) an online store connected to ZEO Sales: its orders come in as sales orders; ZEO's stock and prices go out to it.
    The API keys are kept encrypted."""
    name = models.CharField(max_length=80)
    platform = models.CharField(max_length=12, choices=(('woocommerce', 'WooCommerce'), ('shopify', 'Shopify'), ('amazon', 'Amazon (Selling Partner API)'),
                                                        ('marketplace', 'Other marketplace (order file)')))   # v1.96.0 (#246)
    marketplace_id = models.CharField('marketplace id (Amazon)', max_length=30, blank=True, help_text='A2VIGQ35RCS4UG (amazon.ae), A17E79C6D8DWNP (amazon.sa) …')
    url = models.CharField('store address', max_length=200, help_text='https://shop.example.com (WooCommerce) or example.myshopify.com (Shopify)')
    key_enc = models.TextField('API key (encrypted)', blank=True)
    secret_enc = models.TextField('API secret / access token (encrypted)', blank=True)
    customer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                 help_text='Orders of guests (no customer account) go to this customer; empty: a customer is made per buyer')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', help_text='Stock sent to the store from here')
    price_book = models.ForeignKey('ZeoMasters.PriceBook', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', help_text='Empty: the item sale price')
    confirm_orders = models.BooleanField('confirm the orders that come in', default=True)
    push_stock = models.BooleanField('send the stock to the store', default=True)
    push_prices = models.BooleanField('send the prices to the store', default=False)
    last_order_sync = models.DateTimeField(null=True, blank=True)
    last_stock_sync = models.DateTimeField(null=True, blank=True)
    last_result = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class WebOrderLink(models.Model):
    """an order of the store brought into ZEO once"""
    store = models.ForeignKey(WebStore, on_delete=models.CASCADE, related_name='orders')
    remote_id = models.CharField(max_length=40)
    remote_number = models.CharField(max_length=40, blank=True)
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('store', 'remote_id')]


# ------------------------------------------------------------------ v1.96.0 international options (#246): configure-price-quote, loyalty, gift cards
class Configurator(models.Model):
    """an item sold configured: options with their choices and price adders, rules between them; the quotation line carries the configuration"""
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='item (or template)')
    name = models.CharField(max_length=80)
    base_price = models.DecimalField('base price', default=0, max_digits=18, decimal_places=6)
    options = models.JSONField(default=list, blank=True, help_text='[{"code": "CPU", "label": "Processor", "required": true, "choices": [{"code": "I5", "label": "Core i5", '
                                                                    '"price": 0}, {"code": "I7", "label": "Core i7", "price": 450}]}]')
    rules = models.JSONField(default=list, blank=True, help_text='[{"if": {"CPU": "I7"}, "requires": {"RAM": ["16", "32"]}}, {"if": {"CASE": "SLIM"}, "excludes": {"GPU": ["RTX"]}}]')
    make_bom = models.BooleanField('make its bill of materials (configure to order)', default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class LoyaltyProgram(models.Model):
    name = models.CharField(max_length=80)
    points_per_unit = models.DecimalField('points per 1 of the currency spent', default=1, max_digits=10, decimal_places=4)
    value_per_point = models.DecimalField('value of a point when redeemed', default=Decimal('0.01'), max_digits=10, decimal_places=4)
    min_redeem = models.PositiveIntegerField('fewest points redeemed', default=100)
    expiry_months = models.PositiveSmallIntegerField('points expire after (months, 0: never)', default=24)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class LoyaltyAccount(models.Model):
    program = models.ForeignKey(LoyaltyProgram, on_delete=models.CASCADE, related_name='accounts')
    partner = models.ForeignKey(PARTNER, on_delete=models.CASCADE, related_name='+', verbose_name='customer')
    card = models.CharField('card number', max_length=40, blank=True)
    points = models.DecimalField(default=0, max_digits=14, decimal_places=2)

    class Meta:
        unique_together = (('program', 'partner'),)

    def __str__(self):
        return f'{self.partner} – {self.points:g} points'


class LoyaltyEntry(models.Model):
    account = models.ForeignKey(LoyaltyAccount, on_delete=models.CASCADE, related_name='entries')
    date = models.DateField()
    kind = models.CharField(max_length=8, choices=(('earn', 'Earned'), ('redeem', 'Redeemed'), ('expire', 'Expired'), ('adjust', 'Adjusted')))
    points = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['-date', '-id']


class GiftCard(models.Model):
    code = models.CharField(max_length=40, unique=True)
    initial = models.DecimalField('value issued', default=0, **MONEY)
    balance = models.DecimalField(default=0, **MONEY)
    currency = models.CharField(max_length=3, blank=True)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='bought by')
    issued_on = models.DateField()
    expires_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=(('active', 'Active'), ('used', 'Used up'), ('expired', 'Expired'), ('blocked', 'Blocked')), default='active')

    class Meta:
        ordering = ['-issued_on', '-id']

    def __str__(self):
        return self.code


class GiftCardUse(models.Model):
    card = models.ForeignKey(GiftCard, on_delete=models.CASCADE, related_name='uses')
    date = models.DateField()
    amount = models.DecimalField(**MONEY)
    reference = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['-date', '-id']


from ZeoMasters.models import ProposalPageBase  # noqa: E402  v1.101.3


class QuotePage(ProposalPageBase):
    """v1.101.3 a page of the quotation's proposal typed for this quotation (project understanding, scope …)"""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='proposal_pages')

    class Meta:
        ordering = ['order', 'sequence', 'id']
        verbose_name = 'Proposal page'


# ------------------------------------------------------------------ v1.103.0 the pro-forma invoice between the quotation and the tax invoice
PF_BILL = (('full', 'The whole quotation (what is left)'), ('percent', 'A percentage of the quotation'), ('amount', 'An amount'))
PF_LINES = (('copy', 'All the lines of the quotation'), ('one', 'One line with a description'))


class ProForma(models.Model):
    """a numbered pro-forma invoice of a quotation / order (not a tax invoice): the whole quotation, a % of it or an amount (with or without VAT),
    with all the quotation's lines or one line with its description; converted to the tax invoice when the customer pays or the order goes ahead"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name='proformas', verbose_name='quotation / order')
    date = models.DateField(null=True, blank=True)
    valid_until = models.DateField(null=True, blank=True)
    bill = models.CharField('what to bill', max_length=8, choices=PF_BILL, default='full')
    percent = models.DecimalField('percentage of the quotation', default=0, max_digits=7, decimal_places=3)
    amount = models.DecimalField(default=0, **MONEY)
    amount_with_vat = models.BooleanField('the amount includes VAT', default=True)
    lines_mode = models.CharField('lines', max_length=4, choices=PF_LINES, default='copy')
    description = models.CharField('invoice description', max_length=255, blank=True, help_text='One line: empty is "50% invoice against quotation SQ-…"')
    lines = models.JSONField(default=list, blank=True)
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('sent', 'Sent'), ('invoiced', 'Invoiced'), ('cancelled', 'Cancelled')))
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='tax invoice')
    invoice_number = models.CharField('tax invoice', max_length=30, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Pro-forma {self.pk}'



# ------------------------------------------------------------------ v1.105.4 revisions, samples and gifts
class SalesRevision(models.Model):
    """a quotation / order as it was before it was revised"""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='revisions')
    revision = models.PositiveSmallIntegerField()
    at = models.DateTimeField(auto_now_add=True)
    by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    reason = models.CharField(max_length=200, blank=True)
    status_was = models.CharField(max_length=16, blank=True)
    total = models.DecimalField(default=0, **MONEY)
    snapshot = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['order', '-revision']

    def __str__(self):
        return f'{self.order} rev. {self.revision}'


class SampleIssue(models.Model):
    """a sample or gift that left (a free-of-charge line): its cost to samples and gifts, and the VAT of a deemed supply above the limit"""
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name='samples')
    line_id = models.IntegerField(null=True, blank=True)
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='customer')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='item')
    date = models.DateField()
    qty = models.DecimalField(**QTY)
    value = models.DecimalField('cost', default=0, **MONEY)
    year_total = models.DecimalField('given in the 12 months (with this)', default=0, **MONEY)
    deemed = models.DecimalField('value taxed (deemed supply)', default=0, **MONEY)
    vat = models.DecimalField('VAT (deemed supply)', default=0, **MONEY)
    journal = models.CharField(max_length=30, blank=True)
    delivery = models.CharField(max_length=30, blank=True)

    class Meta:
        ordering = ['-date', '-id']
