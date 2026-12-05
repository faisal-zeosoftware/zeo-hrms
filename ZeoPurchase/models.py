"""ZEO Purchase (v1.78.0) – procure to pay on the shared suppliers and items: requests (also Inventory's reorder list and requisitions),
requests for quotation to several suppliers with the comparison, purchase orders with approval by amount, receipts through Inventory
(partial, backorders), supplier bills through Accounting with the three-way match (ordered, received, billed) and tolerances, supplier
returns (stock out and a debit note), supplier price lists and supplier performance."""
from django.conf import settings
from ZeoAdmin.approval_defaults import approval_on   # v1.88.0 (#203) approval switches start off in a new company
from django.db import models

from zeo.appkit.docrows import DocRowFields   # v1.86.0 (#222)
from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, PackItem, SequenceBase

USER = settings.AUTH_USER_MODEL
BRANCH = 'OrganisationManager.brnch_mstr'
PARTNER = 'ZeoMasters.Partner'
PRODUCT = 'ZeoMasters.Product'
MONEY = dict(max_digits=18, decimal_places=3)
QTY = dict(max_digits=16, decimal_places=4)

ROLES = (('pur_manager', 'Purchase manager – suppliers, prices, approvals'),
         ('pur_buyer', 'Buyer – requests for quotation and purchase orders'),
         ('pur_requester', 'Requester – purchase requests'),
         ('pur_ap', 'Purchase billing – receipts, bills, returns'),
         ('pur_viewer', 'Purchase viewer (read only)'))
REQ_STATUS = (('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('ordered', 'Ordered'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled'))
RFQ_STATUS = (('draft', 'Draft'), ('sent', 'Sent to suppliers'), ('compared', 'Quotes in'), ('awarded', 'Awarded'), ('cancelled', 'Cancelled'))
PO_STATUS = (('draft', 'Draft'), ('approval', 'Waiting for approval'), ('approved', 'Approved'), ('sent', 'Sent to the supplier'), ('part_received', 'Partly received'),
             ('received', 'Received'), ('billed', 'Billed'), ('closed', 'Closed'), ('cancelled', 'Cancelled'))
MADE_IN = (('ledger', 'ZEO Accounting'), ('connected', 'The connected accounting (Odoo / Zoho Books)'),
           ('export', 'ZEO Purchase – the journal goes to the Excel / CSV export'))   # v1.89.0 (#192)
PO_KINDS = (('standard', 'Standard'), ('blanket', 'Blanket / framework'), ('release', 'Release (call-off)'), ('service', 'Services'), ('import', 'Import'))   # v1.83.3.5
SUPPLIER_STATUS = (('prospect', 'Prospect'), ('onboarding', 'Being checked'), ('approved', 'Approved'), ('blocked', 'Blocked'))
DOC_KINDS = (('licence', 'Trade licence'), ('vat', 'VAT registration certificate'), ('iso', 'ISO / quality certificate'), ('insurance', 'Insurance'),
             ('bank', 'Bank letter (IBAN)'), ('moa', 'Memorandum / articles'), ('id', 'Owner / signatory ID'), ('other', 'Other'))
BILL_POLICY = (('received', 'Bill what was received (three-way match)'), ('ordered', 'Bill what was ordered (services, advances)'))


class PurchaseSettings(AppSettingsBase):
    currency = models.CharField(max_length=3, default='AED')
    bill_policy = models.CharField(max_length=10, choices=BILL_POLICY, default='received')
    qty_tolerance = models.DecimalField('quantity tolerance % (bill vs received)', max_digits=6, decimal_places=2, default=0)
    price_tolerance = models.DecimalField('price tolerance % (bill vs order)', max_digits=6, decimal_places=2, default=2)
    over_receipt = models.DecimalField('receive up to % more than ordered', max_digits=6, decimal_places=2, default=0)
    project_budget_check = models.CharField('orders of a project against its cost budget', max_length=6, default='warn',   # v1.93.0 (#165)
                                            choices=(('off', 'Off'), ('warn', 'Warn (noted on the order)'), ('block', 'Block (refused)')))
    approve_amount = models.DecimalField('orders above this amount need the purchase manager', null=True, blank=True, **MONEY)
    approve_amount_2 = models.DecimalField('orders above this amount also need the finance manager', null=True, blank=True, **MONEY)
    default_warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    rfq_min_quotes = models.PositiveSmallIntegerField('quotes needed above the approval amount', default=0)
    bills_in = models.CharField('supplier bills are entered in', max_length=10, choices=MADE_IN, default='ledger')   # v1.89.0 (#192)
    request_approval = models.BooleanField('purchase requests need approval', default=approval_on,
                                           help_text='Off: a submitted request is approved at once')   # v1.88.0 (#203)

    class Meta:   # v1.80.4 the roles' rights (as Inventory) – before, the role groups had no rights and only administrators could use the app
        permissions = [(k, f'Purchase role: {v}') for k, v in ROLES]

    approval_matrix = models.BooleanField('approve by the approval matrix (instead of the two amounts)', default=False)   # v1.83.3.5
    approved_suppliers_only = models.BooleanField('order only from approved suppliers', default=False)
    required_documents = models.CharField('documents a supplier needs', max_length=120, default='licence,vat', blank=True,
                                          help_text='licence, vat, iso, insurance, bank, moa, id, other – comma separated')
    rebate_account = models.CharField('supplier rebates to account', max_length=20, default='5100', blank=True)
    receive_steps = models.CharField('receiving steps', max_length=1, default='1', choices=(('1', 'One step – receive'), ('2', 'Two steps – receive, then quality check'),
                                                                                           ('3', 'Three steps – receive, quality check, then put away')))   # v1.83.3.6
    variance_account = models.CharField('purchase price variance account', max_length=20, default='5840', blank=True)
    retention_account = models.CharField('retentions payable account', max_length=20, default='2120', blank=True)
    # v1.105.4 chasing late orders, letters of credit
    chase_after_days = models.PositiveSmallIntegerField('chase a late order after (days)', default=1)
    chase_every_days = models.PositiveSmallIntegerField('chase again every (days)', default=3)
    chase_supplier = models.BooleanField('e-mail the supplier when an order is late', default=True)
    lc_check = models.CharField('orders against their letter of credit', max_length=6, default='warn',
                                choices=(('off', 'Off'), ('warn', 'Warn'), ('block', 'Block')))


class PurchaseSequence(SequenceBase):
    pass


class PurchaseEvent(EventBase):
    pass


class PurchaseFile(FileBase):
    pass


class SupplierPrice(PackItem):
    """the supplier's price list: price from a quantity, lead time, the supplier's code; the best price is proposed"""
    supplier = models.ForeignKey(PARTNER, on_delete=models.CASCADE, related_name='+')
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+')
    supplier_code = models.CharField("supplier's code", max_length=60, blank=True)
    min_qty = models.DecimalField('from quantity', default=0, **QTY)
    price = models.DecimalField(default=0, max_digits=18, decimal_places=6)
    currency = models.CharField(max_length=3, blank=True)
    lead_days = models.PositiveSmallIntegerField('lead time (days)', default=0)
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True)
    moq = models.DecimalField('minimum order quantity', default=0, **QTY)   # v1.83.3.5
    multiple = models.DecimalField('order in multiples of', default=0, **QTY)
    agreement = models.ForeignKey('SupplierAgreement', null=True, blank=True, on_delete=models.SET_NULL, related_name='prices')

    class Meta:
        ordering = ['product', 'price']


class Request(models.Model):
    """a purchase request (from a department, Inventory's reorder list or a requisition) – approved, then ordered or sent for quotation"""
    number = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    needed_by = models.DateField(null=True, blank=True)
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    department = models.CharField('for (department, project …)', max_length=120, blank=True)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    lines = models.JSONField(default=list, blank=True, help_text='[{product, qty, note}]')
    source = models.CharField(max_length=20, blank=True, help_text='reorder, requisition or empty')
    status = models.CharField(max_length=10, choices=REQ_STATUS, default='draft')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft request'


class Rfq(models.Model):
    number = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    reply_by = models.DateField('quotes by', null=True, blank=True)
    suppliers = models.ManyToManyField(PARTNER, blank=True, related_name='+')
    lines = models.JSONField(default=list, blank=True, help_text='[{product, qty}]')
    request = models.ForeignKey(Request, null=True, blank=True, on_delete=models.SET_NULL, related_name='rfqs')
    status = models.CharField(max_length=10, choices=RFQ_STATUS, default='draft')
    awarded_to = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft RFQ'


class Quote(models.Model):
    """a supplier's answer to an RFQ: price per line, lead time, validity"""
    rfq = models.ForeignKey(Rfq, on_delete=models.CASCADE, related_name='quotes')
    supplier = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    reference = models.CharField('supplier quote no.', max_length=60, blank=True)
    prices = models.JSONField(default=list, blank=True, help_text='[{product, price}] in the RFQ line order')
    currency = models.CharField(max_length=3, blank=True)
    lead_days = models.PositiveSmallIntegerField('delivery (days)', default=0)
    valid_until = models.DateField(null=True, blank=True)
    total = models.DecimalField(default=0, **MONEY)
    note = models.CharField(max_length=255, blank=True)
    from_portal = models.BooleanField('sent by the supplier online', default=False)   # v1.105.4
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['total']


class Order(models.Model):
    number = models.CharField(max_length=30, blank=True, db_index=True)
    supplier = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    date = models.DateField()
    expected_date = models.DateField('expected delivery', null=True, blank=True)
    buyer = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payment_term = models.ForeignKey('ZeoMasters.PaymentTerm', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    currency = models.CharField(max_length=3, blank=True)
    supplier_ref = models.CharField('supplier quote / reference', max_length=60, blank=True)
    # v1.89.0 (#196) Ordered from (= the supplier) / Bill from – Pay to / Ship to / Bill to (our branch, its TRN)
    pay_to = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='bill from / pay to',
                               help_text='Empty = the supplier; e.g. its finance company or head office')
    ship_to_kind = models.CharField('ship to', max_length=9, default='warehouse', choices=(('warehouse', 'Our warehouse'), ('site', 'A site (drop-ship)')))
    ship_to_site = models.TextField('drop-ship site address', blank=True)
    bill_policy = models.CharField(max_length=10, choices=BILL_POLICY, blank=True, help_text='Empty: the set-up')
    rfq = models.ForeignKey(Rfq, null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')
    request = models.ForeignKey(Request, null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')
    status = models.CharField(max_length=14, choices=PO_STATUS, default='draft')
    approval_note = models.CharField(max_length=255, blank=True)
    approvals = models.JSONField(default=list, blank=True, help_text='[{level, by, at}]')
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    billed = models.DecimalField(default=0, **MONEY)
    notes = models.TextField('notes to the supplier', blank=True)
    terms = models.TextField('terms and conditions', blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    # v1.83.3.5
    kind = models.CharField('order type', max_length=10, choices=PO_KINDS, default='standard')
    supplier_ack = models.DateTimeField('confirmed by the supplier', null=True, blank=True)   # v1.96.0 (#241) supplier portal
    supplier_promise = models.DateField('supplier promises delivery on', null=True, blank=True)
    supplier_note = models.CharField("supplier's note", max_length=255, blank=True)
    po_type = models.ForeignKey('PurchaseType', null=True, blank=True, on_delete=models.SET_NULL, related_name='orders', verbose_name='purchase type')   # v1.95.0 (#240)
    po_type_version = models.PositiveSmallIntegerField('template version', null=True, blank=True)
    project = models.ForeignKey('ProjectManagement.Project', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', db_constraint=False)   # v1.93.0 (#165)
    department = models.CharField('for (department, project …)', max_length=120, blank=True)
    incoterm = models.CharField('Incoterm', max_length=3, blank=True)
    blanket = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='releases', verbose_name='blanket order')
    blanket_until = models.DateField('releases until', null=True, blank=True)
    version = models.PositiveSmallIntegerField(default=1)
    approved_total = models.DecimalField('approved total', default=0, **MONEY)
    amend_reason = models.CharField('amendment reason', max_length=200, blank=True)
    recur_every = models.CharField('repeat every', max_length=10, blank=True, choices=(('', '–'), ('week', 'Week'), ('month', 'Month'), ('quarter', 'Quarter')))
    recur_next = models.DateField('next order', null=True, blank=True)
    recur_until = models.DateField('repeat until', null=True, blank=True)
    recur_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='repeats', verbose_name='repeat of')
    tender = models.ForeignKey('Tender', null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')
    retention_pct = models.DecimalField('retention % held from each bill', max_digits=6, decimal_places=2, default=0)   # v1.83.3.6
    retention_held = models.DecimalField('retention held', default=0, **MONEY)
    retention_released = models.DecimalField('retention released', default=0, **MONEY)
    shipment = models.ForeignKey('Shipment', null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')
    lc = models.ForeignKey('ZeoLedger.LcLg', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', db_constraint=False,
                           verbose_name='letter of credit', help_text='v1.105.4 the import LC that pays this order')
    advance_paid = models.DecimalField('advances paid', default=0, **MONEY)   # v1.105.4
    chased_on = models.DateField('last chased', null=True, blank=True)
    chase_count = models.PositiveSmallIntegerField('times chased', default=0)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft PO'


class OrderLine(DocRowFields):   # v1.86.0 (#222) item, section, note and text rows; optional rows; the unit
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    description = models.CharField(max_length=255, blank=True)
    qty = models.DecimalField(default=1, **QTY)
    price = models.DecimalField(default=0, max_digits=18, decimal_places=6)
    discount = models.DecimalField('discount %', default=0, max_digits=6, decimal_places=3)
    tax_code = models.CharField('VAT code', max_length=15, blank=True, help_text='Accounting tax code (SR-P, RC, IM …)')
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    received = models.DecimalField(default=0, **QTY)
    billed_qty = models.DecimalField('billed', default=0, **QTY)
    returned = models.DecimalField(default=0, **QTY)
    is_service = models.BooleanField(default=False)
    account_code = models.CharField('expense account (services)', max_length=20, blank=True)
    price_source = models.CharField('price from', max_length=200, blank=True)   # v1.83.3.5
    agreement = models.ForeignKey('SupplierAgreement', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    blanket_line = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='release_lines')
    for_sale_line = models.IntegerField('for sales order line', null=True, blank=True)   # v1.95.0 (#236) special order: received and reserved to it
    for_sale = models.CharField('for sales order', max_length=30, blank=True)
    # v1.94.0 Job Costing: the job (project) of the line – empty: the order's project – and its cost category and work package (ids of ZeoJobCost)
    project = models.ForeignKey('ProjectManagement.Project', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', db_constraint=False,
                                verbose_name='job (empty: the order\'s project)')
    cost_category_id = models.IntegerField('cost category', null=True, blank=True)
    work_package_id = models.IntegerField('work package', null=True, blank=True)

    class Meta:
        ordering = ['order', 'sequence', 'id']
        default_manager_name = 'items'   # order.lines: the item rows that count (no sections, notes, optional rows)


class Receipt(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='receipts')
    date = models.DateField()
    stock_doc_id = models.IntegerField(null=True, blank=True)
    stock_number = models.CharField(max_length=30, blank=True)
    delivery_note = models.CharField("supplier's delivery note", max_length=60, blank=True)
    lines = models.JSONField(default=list, blank=True)
    value = models.DecimalField(default=0, **MONEY)
    on_time = models.BooleanField(default=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=10, default='done', choices=(('quality', 'Quality check'), ('putaway', 'To put away'), ('done', 'Done')))   # v1.83.3.6
    inspection = models.JSONField(default=list, blank=True, help_text='[{line, received, accepted, rejected, reason}]')
    location = models.CharField('put away to', max_length=60, blank=True)
    asn = models.ForeignKey('Asn', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='shipping notice')

    class Meta:
        ordering = ['-date', '-id']


class Bill(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='bills')
    kind = models.CharField(max_length=8, choices=(('bill', 'Bill'), ('debit', 'Debit note')), default='bill')
    date = models.DateField()
    supplier_ref = models.CharField('supplier invoice no.', max_length=60, blank=True)
    doc_id = models.IntegerField(null=True, blank=True)
    doc_number = models.CharField(max_length=30, blank=True)
    total = models.DecimalField(default=0, **MONEY)
    lines = models.JSONField(default=list, blank=True)
    match = models.JSONField(default=list, blank=True, help_text='the three-way match per line')
    made_in = models.CharField(max_length=10, choices=MADE_IN, default='ledger')   # v1.89.0 (#192) not "ledger": no Accounting document (doc_id empty)
    net = models.DecimalField('net (before VAT)', default=0, max_digits=18, decimal_places=3)
    vat = models.DecimalField('VAT', default=0, max_digits=18, decimal_places=3)
    journal = models.CharField(max_length=30, blank=True)
    doc_lines = models.JSONField(default=list, blank=True, help_text='v1.89.0 (#192) the lines with net, VAT and account (no Accounting document)')
    status = models.CharField(max_length=10, default='open', choices=(('open', 'Open'), ('hold', 'On hold'), ('disputed', 'Disputed')))   # v1.83.3.6
    hold_reason = models.CharField(max_length=200, blank=True)
    retention = models.DecimalField('retention held', default=0, **MONEY)
    variance = models.DecimalField('price variance', default=0, **MONEY)
    paid = models.DecimalField('paid', default=0, **MONEY)   # v1.92.0 Record payment (a bill entered outside ZEO Accounting)
    paid_on = models.DateField('fully paid on', null=True, blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def get_status_display(self):
        """v1.106.17 (K9, QA 3/16 UAT): "Open" means not on hold – a bill paid in full showed "Open" next to "Fully paid on"; the
        payables clerk read it as unpaid. The badge says Paid / Partly paid (the status itself stays open: filters and actions are unchanged)"""
        if self.status == 'open' and self.total and self.paid:
            return 'Paid' if self.paid >= self.total else 'Partly paid'
        return dict(self._meta.get_field('status').choices).get(self.status, self.status)


class Return(models.Model):
    number = models.CharField(max_length=30, blank=True)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name='returns')
    date = models.DateField()
    reason = models.CharField(max_length=120, blank=True)
    lines = models.JSONField(default=list, blank=True, help_text='[{line, qty}]')
    debit_note = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('done', 'Done')), default='draft')
    stock_number = models.CharField(max_length=30, blank=True)
    debit_number = models.CharField(max_length=30, blank=True)
    total = models.DecimalField(default=0, **MONEY)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft return'



# ------------------------------------------------------------------ v1.83.3.5 supplier onboarding, agreements, the approval matrix, amendments with versions,
# blanket orders with releases, recurring orders, sealed tenders with scoring (#144, #145)
class SupplierProfile(models.Model):
    """a supplier's onboarding: its documents with their expiry, checked and approved before it is ordered from"""
    partner = models.OneToOneField(PARTNER, on_delete=models.CASCADE, related_name='+', verbose_name='supplier')
    status = models.CharField(max_length=10, choices=SUPPLIER_STATUS, default='prospect')
    category = models.CharField('what it supplies', max_length=120, blank=True)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    blocked_reason = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['partner__name']

    def __str__(self):
        return str(self.partner)


class SupplierDocument(models.Model):
    profile = models.ForeignKey(SupplierProfile, on_delete=models.CASCADE, related_name='documents')
    kind = models.CharField(max_length=10, choices=DOC_KINDS)
    number = models.CharField(max_length=60, blank=True)
    issued = models.DateField(null=True, blank=True)
    expiry = models.DateField(null=True, blank=True)
    checked = models.BooleanField('checked against the original', default=False)

    class Meta:
        ordering = ['profile', 'kind']


class SupplierAgreement(models.Model):
    """a purchase agreement with a supplier: the agreed prices (its price list lines), a commitment and what was released against it, a
    rebate on the volume bought"""
    number = models.CharField(max_length=20, blank=True)
    supplier = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    name = models.CharField(max_length=120)
    date_from = models.DateField('valid from')
    date_to = models.DateField('valid to', null=True, blank=True)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('active', 'Active'), ('expired', 'Expired'), ('cancelled', 'Cancelled')), default='draft')
    commitment_amount = models.DecimalField('committed amount (net)', null=True, blank=True, **MONEY)
    price_protection = models.BooleanField('prices fixed until the end (no increase)', default=True)
    rebate_tiers = models.JSONField('volume rebate', default=list, blank=True, help_text='[{"from": 100000, "percent": 2}]')
    rebate_claimed = models.DecimalField('rebate claimed', default=0, **MONEY)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date_from', '-id']

    def __str__(self):
        return f'{self.number or "Draft"} {self.name}'


class ApprovalRule(models.Model):
    """the approval matrix: who approves an order of this amount, branch, department, item category or order type – level by level"""
    name = models.CharField(max_length=80)
    level = models.PositiveSmallIntegerField(default=1, help_text='1 approves first, then 2 …')
    min_amount = models.DecimalField('from total', default=0, **MONEY)
    max_amount = models.DecimalField('up to total', null=True, blank=True, **MONEY)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    department = models.CharField(max_length=120, blank=True, help_text='Empty: every department')
    category = models.ForeignKey('ZeoMasters.ProductCategory', null=True, blank=True, on_delete=models.CASCADE, related_name='+', help_text='An order with an item of it')
    kind = models.CharField('order type', max_length=10, choices=PO_KINDS, blank=True)
    approver_role = models.CharField('approved by (role)', max_length=12, blank=True, choices=(('', '–'), ('pur_manager', 'Purchase manager'), ('finance', 'Finance manager')))
    approver = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='or a person')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['level', 'min_amount']

    def __str__(self):
        return self.name


class OrderVersion(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='versions')
    version = models.PositiveSmallIntegerField()
    at = models.DateTimeField(auto_now_add=True)
    by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    reason = models.CharField(max_length=200, blank=True)
    total = models.DecimalField(default=0, **MONEY)
    snapshot = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['order', '-version']


class Tender(models.Model):
    """a sealed tender: bids stay sealed (encrypted) until it is opened after the closing date, then scored on price and the criteria"""
    number = models.CharField(max_length=20, blank=True)
    title = models.CharField(max_length=150)
    closing = models.DateField('bids close on')
    lines = models.JSONField(default=list, blank=True, help_text='[{product, qty}]')
    suppliers = models.ManyToManyField(PARTNER, blank=True, related_name='+')
    price_weight = models.DecimalField('price weight %', max_digits=5, decimal_places=2, default=60)
    criteria = models.JSONField('other criteria', default=list, blank=True, help_text='[{"name": "Quality", "weight": 25}, {"name": "Delivery", "weight": 15}]')
    status = models.CharField(max_length=10, choices=(('open', 'Open for bids'), ('opened', 'Opened'), ('awarded', 'Awarded'), ('cancelled', 'Cancelled')), default='open')
    opened_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    opened_at = models.DateTimeField(null=True, blank=True)
    awarded_to = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-closing', '-id']

    def __str__(self):
        return f'{self.number} {self.title}'


class TenderBid(models.Model):
    tender = models.ForeignKey(Tender, on_delete=models.CASCADE, related_name='bids')
    supplier = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    received_at = models.DateTimeField(auto_now_add=True)
    sealed = models.TextField('sealed bid', blank=True)
    prices = models.JSONField(default=list, blank=True, help_text='[price per tender line] – shown once the tender is opened')
    total = models.DecimalField(null=True, blank=True, **MONEY)
    lead_days = models.PositiveSmallIntegerField('delivery (days)', null=True, blank=True)
    scores = models.JSONField('criteria scores (0–10)', default=dict, blank=True)
    score = models.DecimalField('total score', null=True, blank=True, max_digits=7, decimal_places=2)

    class Meta:
        ordering = ['tender', '-score', 'id']
        unique_together = [('tender', 'supplier')]



# ------------------------------------------------------------------ v1.83.3.6 receiving in steps with the quality check, shipping notices, import shipments with
# customs and landed costs, bill holds and disputes, retentions, price variances, payment runs with the bank file (#144, #145)
class Asn(models.Model):
    """the supplier's advance shipping notice: what is coming on an order, when and how"""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='asns')
    number = models.CharField("supplier's notice no.", max_length=60)
    ship_date = models.DateField('shipped on', null=True, blank=True)
    eta = models.DateField('arrives on', null=True, blank=True)
    carrier = models.CharField(max_length=80, blank=True)
    tracking = models.CharField('tracking / waybill', max_length=80, blank=True)
    lines = models.JSONField(default=list, blank=True, help_text='[{line, qty}]')
    status = models.CharField(max_length=10, choices=(('expected', 'Expected'), ('received', 'Received'), ('cancelled', 'Cancelled')), default='expected')

    class Meta:
        ordering = ['eta', 'id']

    def __str__(self):
        return f'{self.number} ({self.order})'


class Shipment(models.Model):
    """an import shipment: one or more purchase orders in a container or on a waybill, tracked to the warehouse, cleared through customs, its
    landed costs estimated at receipt and then actual"""
    number = models.CharField(max_length=20, blank=True)
    mode = models.CharField(max_length=5, choices=(('sea', 'Sea'), ('air', 'Air'), ('land', 'Land')), default='sea')
    bl_awb = models.CharField('BL / AWB no.', max_length=60, blank=True)
    container = models.CharField('container(s)', max_length=120, blank=True)
    vessel = models.CharField('vessel / flight', max_length=80, blank=True)
    port_of_loading = models.CharField(max_length=60, blank=True)
    port_of_discharge = models.CharField(max_length=60, blank=True)
    etd = models.DateField('departs on', null=True, blank=True)
    eta = models.DateField('arrives on', null=True, blank=True)
    status = models.CharField(max_length=10, choices=(('booked', 'Booked'), ('transit', 'In transit'), ('arrived', 'Arrived'), ('cleared', 'Cleared customs'),
                                                      ('received', 'Received')), default='booked')
    declaration = models.CharField('customs declaration no.', max_length=40, blank=True)
    customs_value = models.DecimalField('customs value (CIF, AED)', default=0, **MONEY)
    duty = models.DecimalField('customs duty', default=0, **MONEY)
    import_vat = models.DecimalField('import VAT', default=0, **MONEY)
    estimates = models.JSONField('landed cost estimate', default=list, blank=True, help_text='[{charge, amount, basis}] – freight, insurance, duty, clearing …')
    estimate_doc = models.CharField('estimate (Inventory)', max_length=30, blank=True)
    actual_doc = models.CharField('actual (Inventory)', max_length=30, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-eta', '-id']

    def __str__(self):
        return self.number or 'Draft shipment'


class PaymentRun(models.Model):
    """the supplier bills due paid together: chosen by due date, held and disputed bills left out, paid from a bank account, with the bank file"""
    number = models.CharField(max_length=20, blank=True)
    date = models.DateField('payment date')
    due_by = models.DateField('bills due by')
    journal_id = models.IntegerField('paid from (bank)', null=True, blank=True)
    supplier = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', help_text='Empty: every supplier')
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('approved', 'Approved'), ('paid', 'Paid'), ('cancelled', 'Cancelled')), default='draft')
    items = models.JSONField(default=list, blank=True, help_text='[{doc, number, supplier, due, amount, iban, pay}]')
    total = models.DecimalField(default=0, **MONEY)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payments = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft run'


class PurchaseType(models.Model):
    """v1.95.0 (#240) a type of purchase order (goods, services, capital items, imports …) with its template: number prefix, kind, warehouse,
    buyer, payment term, Incoterm, the delivery / warranty / penalty / inspection terms and preset lines. Each change keeps the version before."""
    code = models.CharField(max_length=10, unique=True, help_text='Also the prefix of the order numbers of this type (empty prefix: PO)')
    name = models.CharField(max_length=80)
    arabic_name = models.CharField('name in Arabic', max_length=120, blank=True)
    prefix = models.CharField('order number prefix', max_length=8, blank=True)
    kind = models.CharField(max_length=10, choices=PO_KINDS, default='standard')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    buyer = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payment_term = models.ForeignKey('ZeoMasters.PaymentTerm', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    incoterm = models.CharField('Incoterm', max_length=3, blank=True)
    delivery_terms = models.TextField('delivery terms', blank=True)
    warranty_terms = models.TextField('warranty', blank=True)
    penalty_terms = models.TextField('penalties (late delivery)', blank=True)
    inspection_terms = models.TextField('inspection and acceptance', blank=True)
    notes = models.TextField('notes to the supplier', blank=True)
    lines = models.JSONField('template lines', default=list, blank=True, help_text='[{product, description, qty}]')
    version = models.PositiveSmallIntegerField(default=1)
    history = models.JSONField('earlier versions', default=list, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'

    def terms_text(self):
        parts = [('Delivery', self.delivery_terms), ('Warranty', self.warranty_terms), ('Penalties', self.penalty_terms),
                 ('Inspection and acceptance', self.inspection_terms)]
        return '\n\n'.join(f'{k}: {v.strip()}' for k, v in parts if (v or '').strip())


# ------------------------------------------------------------------ v1.96.0 international options (#247): punch-out catalogues, vendor-managed inventory, EDI
class PunchoutCatalog(models.Model):
    supplier = models.ForeignKey(PARTNER, on_delete=models.CASCADE, related_name='+')
    name = models.CharField(max_length=80)
    url = models.CharField('supplier punch-out address', max_length=255)
    from_domain = models.CharField('our identity domain', max_length=30, default='NetworkID')
    from_identity = models.CharField('our identity', max_length=80)
    to_identity = models.CharField("supplier's identity", max_length=80, blank=True)
    secret_enc = models.TextField('shared secret (encrypted)', blank=True)
    open_cookies = models.JSONField('open punch-out sessions', default=dict, blank=True, help_text='{buyer cookie: user id}')
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class VmiAgreement(models.Model):
    """the supplier keeps our stock of its items between a minimum and a maximum: it sees the stock and proposes the replenishment"""
    supplier = models.ForeignKey(PARTNER, on_delete=models.CASCADE, related_name='+')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', on_delete=models.CASCADE, related_name='+')
    items = models.JSONField(default=list, blank=True, help_text='[{"product": id, "min": 20, "max": 100}]')
    auto_approve = models.BooleanField('the supplier\'s proposals are ordered without approval', default=False)
    last_proposal = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f'VMI {self.supplier} – {self.warehouse}'


class EdiPartner(models.Model):
    partner = models.ForeignKey(PARTNER, on_delete=models.CASCADE, related_name='+')
    standard = models.CharField(max_length=8, choices=(('x12', 'ANSI X12'), ('edifact', 'UN/EDIFACT')), default='x12')
    our_id = models.CharField('our interchange id', max_length=35)
    their_id = models.CharField('their interchange id', max_length=35)
    qualifier = models.CharField('id qualifier (X12)', max_length=2, default='ZZ')
    control = models.PositiveIntegerField('last control number', default=0)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f'EDI {self.partner} ({self.get_standard_display()})'


class EdiMessage(models.Model):
    partner = models.ForeignKey(EdiPartner, on_delete=models.CASCADE, related_name='messages')
    direction = models.CharField(max_length=3, choices=(('out', 'Sent'), ('in', 'Received')))
    kind = models.CharField(max_length=10, help_text='850 / 855 / 856 / 810 / ORDERS / ORDRSP / DESADV / INVOIC')
    control = models.CharField(max_length=20, blank=True)
    reference = models.CharField(max_length=60, blank=True)
    content = models.TextField()
    status = models.CharField(max_length=10, choices=(('ok', 'Processed'), ('error', 'Error')), default='ok')
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']



# ------------------------------------------------------------------ v1.105.4 supplier advances, e-invoices received
class SupplierAdvance(models.Model):
    """an advance paid to the supplier against a purchase order: asked, approved, paid (Accounting, on account) and set against its bills"""
    number = models.CharField(max_length=30, blank=True)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name='advances')
    date = models.DateField()
    amount = models.DecimalField(**MONEY)
    percent = models.DecimalField('% of the order', max_digits=6, decimal_places=2, null=True, blank=True)
    journal_id = models.IntegerField('bank / cash account', null=True, blank=True)
    method = models.CharField(max_length=8, default='transfer', choices=(('transfer', 'Bank transfer'), ('cheque', 'Cheque'), ('cash', 'Cash'), ('card', 'Card')))
    reference = models.CharField(max_length=60, blank=True)
    payment = models.CharField('payment voucher', max_length=30, blank=True)
    applied = models.DecimalField('set against bills', default=0, **MONEY)
    status = models.CharField(max_length=10, default='requested', choices=(('requested', 'Requested'), ('approved', 'Approved'), ('paid', 'Paid'),
                                                                           ('applied', 'Set against the bills'), ('cancelled', 'Cancelled')))
    note = models.CharField(max_length=255, blank=True)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Advance {self.pk}'


class EInvoiceIn(models.Model):
    """an e-invoice received (UBL / PINT AE from the ASP, or a file): read, matched to the supplier by TRN and to its purchase order, entered as the bill"""
    number = models.CharField(max_length=30, blank=True)
    source = models.CharField(max_length=8, default='upload', choices=(('asp', 'From the ASP'), ('upload', 'Uploaded / pasted'), ('email', 'By e-mail')))
    kind = models.CharField(max_length=8, default='invoice', choices=(('invoice', 'Invoice'), ('credit', 'Credit note')))
    xml = models.TextField('e-invoice (XML)')
    uuid = models.CharField(max_length=60, blank=True)
    invoice_no = models.CharField("supplier's invoice no.", max_length=60, blank=True)
    date = models.DateField(null=True, blank=True)
    supplier_trn = models.CharField('supplier TRN', max_length=40, blank=True)
    supplier_name = models.CharField(max_length=200, blank=True)
    supplier = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    order_ref = models.CharField('order reference', max_length=60, blank=True)
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.SET_NULL, related_name='einvoices', verbose_name='purchase order')
    currency = models.CharField(max_length=3, blank=True)
    net = models.DecimalField('net', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    lines = models.JSONField(default=list, blank=True, help_text='[{name, code, qty, price, net, vat_pct, order_line}]')
    problems = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, default='new', choices=(('new', 'To check'), ('matched', 'Matched'), ('entered', 'Bill entered'),
                                                                     ('rejected', 'Rejected'), ('duplicate', 'Duplicate')))
    bill = models.ForeignKey(Bill, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    answer = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or self.invoice_no or f'E-invoice {self.pk}'
