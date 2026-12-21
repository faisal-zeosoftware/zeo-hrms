"""ZEO Accounting (v1.76.0) – the general ledger on the app kit.

Chart of accounts, fiscal years and periods, journals, journal entries (posted entries are never edited – corrected by a reversal),
customer invoices and credit notes, supplier bills and debit notes, receipts and payments with allocation and post-dated cheques,
bank statements and reconciliation, multi-currency with revaluation, cost centres, budgets, UAE VAT (VAT 201 by emirate), corporate
tax (9 % above AED 375,000, small business relief), e-invoicing data (PINT AE). Partners and items are the shared masters
(ZeoMasters); HR, payroll and Inventory journals come from the accounting outbox (ZeoAccounting.JournalBatch)."""
from django.conf import settings
from django.db import models

from zeo.appkit.docrows import DocRowFields   # v1.86.0 (#222)
from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, SequenceBase

USER = settings.AUTH_USER_MODEL
BRANCH = 'OrganisationManager.brnch_mstr'
PARTNER = 'ZeoMasters.Partner'
PRODUCT = 'ZeoMasters.Product'
MONEY = dict(max_digits=18, decimal_places=3)
RATE = dict(max_digits=18, decimal_places=8)

ROLES = (('gl_manager', 'Finance manager – set-up, periods, year end, approvals'),
         ('gl_accountant', 'Accountant – journals, invoices, bills, payments, bank'),
         ('gl_ar', 'Receivables – customer invoices and receipts'),
         ('gl_ap', 'Payables – supplier bills and payments'),
         ('gl_viewer', 'Accounting viewer (read only)'),
         ('gl_auditor', 'Auditor – reads everything, balance confirmations'))

TYPES = (('asset', 'Asset'), ('liability', 'Liability'), ('equity', 'Equity'), ('income', 'Income'), ('expense', 'Expense'))
GROUPS = (
    ('cash', 'Cash'), ('bank', 'Bank'), ('receivable', 'Receivable'), ('current_asset', 'Other current asset'), ('inventory', 'Inventory'),
    ('prepayment', 'Prepayment'), ('fixed_asset', 'Fixed asset'), ('accum_depr', 'Accumulated depreciation'), ('non_current_asset', 'Other non-current asset'),
    ('payable', 'Payable'), ('current_liability', 'Other current liability'), ('tax', 'Tax (VAT, corporate tax)'), ('non_current_liability', 'Non-current liability'),
    ('equity', 'Capital and reserves'), ('retained', 'Retained earnings'),
    ('revenue', 'Revenue'), ('other_income', 'Other income'),
    ('cost_of_sales', 'Cost of sales'), ('expense', 'Operating expense'), ('depreciation', 'Depreciation'), ('finance_cost', 'Finance cost'), ('other_expense', 'Other expense'),
    ('income_tax', 'Income tax expense'),
)
GROUP_TYPE = {'cash': 'asset', 'bank': 'asset', 'receivable': 'asset', 'current_asset': 'asset', 'inventory': 'asset', 'prepayment': 'asset',
              'fixed_asset': 'asset', 'accum_depr': 'asset', 'non_current_asset': 'asset', 'payable': 'liability', 'current_liability': 'liability',
              'tax': 'liability', 'non_current_liability': 'liability', 'equity': 'equity', 'retained': 'equity', 'revenue': 'income',
              'other_income': 'income', 'cost_of_sales': 'expense', 'expense': 'expense', 'depreciation': 'expense', 'finance_cost': 'expense',
              'other_expense': 'expense', 'income_tax': 'expense'}
CT = (('deductible', 'Deductible'), ('half', '50 % deductible (entertainment)'), ('non_deductible', 'Not deductible (fines, penalties, donations …)'),
      ('exempt_income', 'Exempt income (dividends, qualifying gains)'), ('ct_expense', 'Corporate tax itself (added back)'))
CONTROL = (('', 'None'), ('receivable', 'Customer balances'), ('payable', 'Supplier balances'), ('bank', 'Bank / cash'))
EMIRATES = (('AZ', 'Abu Dhabi'), ('DU', 'Dubai'), ('SH', 'Sharjah'), ('AJ', 'Ajman'), ('UQ', 'Umm Al Quwain'), ('RK', 'Ras Al Khaimah'), ('FU', 'Fujairah'))
TREATMENTS = (('SR', 'Standard rated'), ('ZR', 'Zero rated'), ('EX', 'Exempt'), ('OS', 'Out of scope'), ('RC', 'Reverse charge (imported services)'),
              ('IM', 'Imported goods (reverse charge through customs)'), ('BL', 'Blocked input tax (not recoverable)'))
ACCOUNT_KINDS = (('current', 'Current account'), ('call', 'Call account'), ('deposit', 'Fixed deposit'), ('escrow', 'Escrow account'),
                 ('card', 'Credit card'), ('gateway', 'Card / payment gateway clearing'), ('petty', 'Petty cash'), ('cash', 'Cash'),
                 ('trust', 'Trust / client money'))   # v1.83.2.1; v1.94.0 (#227) trust
JOURNAL_KINDS = (('general', 'General'), ('sale', 'Sales'), ('purchase', 'Purchases'), ('bank', 'Bank'), ('cash', 'Cash'),
                 ('opening', 'Opening balances'), ('fx', 'Exchange revaluation'), ('closing', 'Year end'), ('outbox', 'From other apps'))
ENTRY_STATUS = (('draft', 'Draft'), ('posted', 'Posted'), ('reversed', 'Reversed'))
DOC_KINDS = (('invoice', 'Customer invoice'), ('credit', 'Customer credit note'), ('bill', 'Supplier bill'), ('debit', 'Supplier debit note'))
DOC_STATUS = (('draft', 'Draft'), ('posted', 'Posted'), ('part_paid', 'Partly paid'), ('paid', 'Paid'), ('cancelled', 'Cancelled'))
PAY_KINDS = (('receipt', 'Receipt from a customer'), ('payment', 'Payment to a supplier'), ('transfer', 'Transfer between bank / cash accounts'))
PAY_METHODS = (('transfer', 'Bank transfer'), ('cheque', 'Cheque'), ('cash', 'Cash'), ('card', 'Card'), ('other', 'Other'),
               ('netting', 'Netting (customer against supplier)'), ('writeoff', 'Write-off'))   # v1.83.1 part 2
PAY_STATUS = (('draft', 'Draft'), ('posted', 'Posted'), ('pdc', 'Post-dated cheque (held)'), ('cleared', 'Cheque cleared'), ('bounced', 'Cheque returned'),
              ('reversed', 'Reversed'))
PERIOD_STATUS = (('open', 'Open'), ('closed', 'Closed – the finance manager may still post'), ('locked', 'Locked'))
TAX_COUNTRIES = (('AE', 'United Arab Emirates'), ('SA', 'Saudi Arabia'), ('BH', 'Bahrain'), ('OM', 'Oman'), ('QA', 'Qatar'), ('KW', 'Kuwait'), ('IN', 'India'))
VAT_PERIODS = (('quarterly', 'Quarterly'), ('monthly', 'Monthly'))
EINV_STATUS = (('', 'Not sent'), ('ready', 'Ready for the service provider'), ('sent', 'Sent'), ('accepted', 'Accepted'), ('rejected', 'Rejected'))
SOURCES = (('manual', 'Manual'), ('invoice', 'Invoice / bill'), ('payment', 'Receipt / payment'), ('outbox', 'Other ZEO app'), ('fx', 'Revaluation'),
           ('closing', 'Year end'), ('opening', 'Opening balance'), ('recurring', 'Recurring'), ('bank', 'Bank'),
           ('allocation', 'Allocation'), ('schedule', 'Prepayment / accrual schedule'),   # v1.83.1 part 2
           ('assets', 'Fixed assets'), ('ic', 'Inter-company'),   # v1.83.1.3
           ('treasury', 'Treasury'))   # v1.83.2.2


class LedgerSettings(AppSettingsBase):
    currency = models.CharField(max_length=3, default='AED')
    fy_start_month = models.PositiveSmallIntegerField('financial year starts (month)', default=1)
    fy_start_day = models.PositiveSmallIntegerField('financial year starts (day of the month, 1–28)', default=1,
                                                    help_text='v1.79.3 like Sage 200 Evolution: e.g. 26 with month 3 → years run 26 March to 25 March')
    vat_registered = models.BooleanField('VAT registered', default=True)
    trn = models.CharField('tax registration number (TRN)', max_length=20, blank=True)
    vat_period = models.CharField('VAT return', max_length=10, choices=VAT_PERIODS, default='quarterly')
    vat_first_month = models.PositiveSmallIntegerField('first month of a VAT quarter (stagger)', default=1)
    emirate = models.CharField('emirate of the business', max_length=2, choices=EMIRATES, default='DU')
    lock_date = models.DateField('nothing on or before (lock date)', null=True, blank=True)
    prior_year_posting = models.BooleanField('allow posting to closed years (finance manager, journal entries)', default=False,
                                             help_text='Like Sage 300 "Allow posting to prior years": the profit or loss of a late entry goes to retained earnings at once')
    ct_trn = models.CharField('corporate tax registration number', max_length=20, blank=True)
    ct_sbr = models.BooleanField('elect small business relief (revenue up to AED 3 m)', default=False)
    ct_qfzp = models.BooleanField('qualifying free zone person', default=False)
    einvoicing = models.BooleanField('e-invoicing (PINT AE) data on invoices', default=False)
    endpoint_id = models.CharField('Peppol participant ID', max_length=60, blank=True)
    auto_post = models.BooleanField('post invoices and payments on save', default=False)
    decimals = models.PositiveSmallIntegerField(default=2)
    segment_display = models.BooleanField('show accounts with their dimensions (6100-DXB-SAL)', default=False)   # v1.83.1 (#146)
    segment_separator = models.CharField(max_length=1, default='-')
    # v1.83.1 part 2: journal entries above this amount need approval before posting (empty: none); the ZEO Flow approval flow that
    # approves them (empty: the finance manager approves in Accounting – never the person who made the entry)
    je_approval_above = models.DecimalField('journal entries above this amount need approval', null=True, blank=True, max_digits=18, decimal_places=2)
    je_approval_flow = models.PositiveIntegerField('ZEO Flow approval flow for journal entries (id)', null=True, blank=True)
    # v1.83.1.3 budget control: warn or block a manual journal entry or a purchase order that takes an account (and its dimensions) over budget
    budget_control = models.CharField('budget control', max_length=6, choices=(('off', 'Off'), ('warn', 'Warn'), ('block', 'Block')), default='off')
    budget_period = models.CharField('budget checked', max_length=4, choices=(('year', 'For the whole year'), ('ytd', 'Year to date (up to the month)')),
                                     default='ytd')
    budget_on_po = models.BooleanField('check purchase orders (commitments)', default=True)
    writeoff_above = models.DecimalField('write-offs above this amount need the finance manager\'s approval', null=True, blank=True, max_digits=18,
                                         decimal_places=2, default=100)
    # v1.83.2.1 bank and cash: payments above this amount are released by two signatories of the bank account (empty: no dual release)
    dual_release_above = models.DecimalField('payments above this amount need two signatories', null=True, blank=True, max_digits=18, decimal_places=2)
    pdc_alert_days = models.PositiveSmallIntegerField('remind of post-dated cheques due within (days)', default=3)
    # v1.94.0 (#229) interest / late fees on overdue customer invoices
    late_fee_rate = models.DecimalField('late fee (% of the overdue amount per month)', default=0, max_digits=6, decimal_places=3)
    late_fee_grace = models.PositiveSmallIntegerField('late fee from (days after the due date)', default=0)
    late_fee_min = models.DecimalField('smallest late fee charged', default=0, max_digits=18, decimal_places=2)
    late_fee_tax = models.CharField('tax code on late fees (empty: no VAT)', max_length=20, blank=True)
    # v1.83.2.4 multi-currency: a reporting currency next to the company currency on every ledger line; who may type an exchange rate other than the
    # day's rate; the rate the month-end revaluation uses
    reporting_currency = models.CharField('reporting currency (empty: none)', max_length=3, blank=True)
    rate_rights = models.CharField('typing an exchange rate other than the day\'s rate', max_length=8,
                                   choices=(('all', 'Anyone who posts'), ('manager', 'Only the finance manager')), default='all')
    reval_rate_type = models.CharField('revaluation uses', max_length=8, choices=(('closing', 'The month-end (closing) rate, else the daily rate'),
                                                                               ('spot', 'The daily rate')), default='closing')
    # v1.105.5 the UAE Central Bank's daily rates imported every working day (Accounting › Exchange rate imports)
    cbuae_auto = models.BooleanField('import the UAE Central Bank rates every working day', default=False)
    cbuae_currencies = models.CharField('currencies imported from the Central Bank (empty: the active currencies)', max_length=200, blank=True)
    accounts = models.JSONField(default=dict, blank=True, help_text='role → account code (receivable, payable, vat_out, vat_in, fx_gain …)')
    # v1.97.0 (#232–#235) the country of the tax returns and e-invoicing; Saudi ZATCA phase 2, Zakat; India GST and TDS
    tax_country = models.CharField('tax country (returns, e-invoices)', max_length=2, default='AE', choices=TAX_COUNTRIES)
    zatca_env = models.CharField('ZATCA environment', max_length=10, default='sandbox', choices=(('sandbox', 'Developer portal (sandbox)'),
                                                                                             ('simulation', 'Simulation'), ('core', 'Production (core)')))
    zatca_csid = models.TextField('ZATCA certificate (CSID, base64)', blank=True)
    zatca_secret = models.TextField('ZATCA CSID secret (encrypted)', blank=True)
    zatca_key = models.TextField('signing private key (encrypted)', blank=True)
    zatca_csr = models.TextField('certificate signing request', blank=True)
    zatca_icv = models.PositiveIntegerField('last invoice counter value', default=0)
    zatca_pih = models.CharField('hash of the last e-invoice', max_length=100, blank=True)
    zatca_unit = models.CharField('e-invoicing unit (solution / branch serial)', max_length=60, blank=True, default='1-ZEO|2-Books|3-1')
    zakat_accounts = models.JSONField('zakat: account codes added / deducted', default=dict, blank=True,
                                      help_text='{"add": ["3*", "25*"], "deduct": ["15*", "16*"], "expense": "6990", "payable": "2290"}')
    gst_state = models.CharField('GST state code of the business', max_length=2, blank=True, help_text='The first 2 digits of the GSTIN (27 Maharashtra …)')
    irp_user = models.CharField('e-invoice portal (IRP) user', max_length=60, blank=True)
    irp_password = models.TextField('IRP password (encrypted)', blank=True)
    tds_accounts = models.JSONField('TDS / TCS payable accounts', default=dict, blank=True, help_text='{"tds": "2240", "tcs": "2245", "tds_receivable": "1360"}')

    class Meta:   # v1.80.4 the roles' rights (as Inventory) – before, the role groups had no rights and only administrators could use the app
        permissions = [(k, f'Accounting role: {v}') for k, v in ROLES]


class PostingRight(models.Model):
    """v1.79.3 per-user posting rights (Sage 200 Evolution agent date and period-lock rights)"""
    user = models.OneToOneField(USER, on_delete=models.CASCADE, related_name='+')
    allow_locked = models.BooleanField('may post in locked periods and locked modules', default=False)
    periods_back = models.PositiveSmallIntegerField('may post this many periods back (empty: no limit)', null=True, blank=True)
    periods_ahead = models.PositiveSmallIntegerField('may post this many periods ahead (empty: no limit)', null=True, blank=True)
    date_from = models.DateField('may post from (date)', null=True, blank=True)
    date_to = models.DateField('may post up to (date)', null=True, blank=True)
    lock_gl = models.BooleanField('no postings: general ledger', default=False)
    lock_ar = models.BooleanField('no postings: customers', default=False)
    lock_ap = models.BooleanField('no postings: suppliers', default=False)
    lock_bank = models.BooleanField('no postings: bank and cash', default=False)
    lock_apps = models.BooleanField('no postings: other ZEO apps', default=False)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    def __str__(self):
        return str(self.user)


class LedgerSequence(SequenceBase):
    pass


class LedgerEvent(EventBase):
    pass


class LedgerFile(FileBase):
    pass


class GLAccount(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=150)
    name_ar = models.CharField('name (Arabic)', max_length=150, blank=True)
    group = models.CharField(max_length=24, choices=GROUPS, default='expense')
    type = models.CharField(max_length=10, choices=TYPES, default='expense', editable=False)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='children', verbose_name='heading')
    is_heading = models.BooleanField('heading (no postings)', default=False)
    control = models.CharField('control account', max_length=10, choices=CONTROL, blank=True)
    currency = models.CharField('currency (empty: company)', max_length=3, blank=True)
    reconcile = models.BooleanField('matched (open items)', default=False)
    tax = models.ForeignKey('Tax', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='default tax')
    ct_treatment = models.CharField('corporate tax', max_length=16, choices=CT, default='deductible')
    cost_centre_required = models.BooleanField(default=False)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', help_text='Empty: every branch')
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    # v1.83.1 (#146) two-level account master: the account of the group chart and of the local (statutory) chart this account maps to;
    # how it may be posted (a reconciliation account fed only by its sub-ledger takes no manual journal)
    group_code = models.CharField('group chart account', max_length=20, blank=True)
    local_code = models.CharField('local chart account', max_length=20, blank=True)
    posting = models.CharField('posting', max_length=10, choices=(('any', 'Manual and automatic'), ('auto', 'Automatic only (from the other apps)')),
                               default='any')
    intercompany = models.BooleanField('inter-company account (eliminated on consolidation)', default=False)   # v1.83.1.3

    class Meta:
        ordering = ['code']

    def save(self, *a, **kw):
        self.type = GROUP_TYPE.get(self.group, self.type)
        super().save(*a, **kw)

    def __str__(self):
        return f'{self.code} {self.name}'


class FiscalYear(models.Model):
    name = models.CharField(max_length=20, unique=True)
    start = models.DateField()
    end = models.DateField()
    status = models.CharField(max_length=8, choices=(('open', 'Open'), ('closed', 'Closed')), default='open')
    closing_entry = models.ForeignKey('Entry', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-start']

    def __str__(self):
        return self.name


MODULES = (('gl', 'General ledger (journal entries)'), ('ar', 'Customers (invoices, credit notes)'), ('ap', 'Suppliers (bills, debit notes)'),
           ('bank', 'Bank and cash (receipts, payments, transfers)'), ('apps', 'Other ZEO apps (payroll, inventory, property …)'))


class Period(models.Model):
    year = models.ForeignKey(FiscalYear, on_delete=models.CASCADE, related_name='periods')
    number = models.PositiveSmallIntegerField()
    start = models.DateField()
    end = models.DateField()
    status = models.CharField(max_length=8, choices=PERIOD_STATUS, default='open')
    # v1.79.3 module locks (Sage 200 Evolution style) – a locked module takes no postings dated in the period
    lock_gl = models.BooleanField('locked: general ledger', default=False)
    lock_ar = models.BooleanField('locked: customers', default=False)
    lock_ap = models.BooleanField('locked: suppliers', default=False)
    lock_bank = models.BooleanField('locked: bank and cash', default=False)
    lock_apps = models.BooleanField('locked: other ZEO apps', default=False)

    class Meta:
        ordering = ['start']
        unique_together = [('year', 'number')]

    def __str__(self):   # v1.79.3 a period that does not start on the 1st shows its dates
        return f'{self.start:%b %Y}' if self.start.day == 1 else f'P{self.number} {self.start:%d/%m}–{self.end:%d/%m/%Y}'


class CostCentre(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Tax(models.Model):
    code = models.CharField(max_length=15, unique=True)
    name = models.CharField(max_length=80)
    use = models.CharField(max_length=8, choices=(('sale', 'Sales'), ('purchase', 'Purchases')), default='sale')
    treatment = models.CharField(max_length=2, choices=TREATMENTS, default='SR')
    rate = models.DecimalField('rate %', max_digits=6, decimal_places=3, default=5)
    recoverable = models.DecimalField('recoverable %', max_digits=6, decimal_places=2, default=100)
    account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='VAT account')
    rc_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='reverse-charge output account')
    # v1.100.0 India GST within a state: the tax split half and half – CGST on the tax account, SGST / UTGST on this one
    split_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='second half of the tax (SGST / UTGST)',
                                      help_text='India, a supply within the state: half of the tax (CGST) goes to the tax account, half (SGST / UTGST) here. Empty: one tax.')
    is_active = models.BooleanField(default=True)
    # v1.97.0 (#235) India GST: within the state CGST + SGST (half each), between states IGST – by the place of supply
    gst = models.BooleanField('India GST (CGST / SGST / IGST by the place of supply)', default=False)
    sgst_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='SGST account')
    igst_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='IGST account')
    hsn = models.CharField('HSN / SAC (default)', max_length=10, blank=True)
    export = models.BooleanField('exports (zero rated export)', default=False)   # v1.97.0 (#232 / #233) the export box of the GCC returns

    class Meta:
        ordering = ['use', 'code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Journal(models.Model):
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=10, choices=JOURNAL_KINDS, default='general')
    account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='bank / cash account')
    pdc_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='post-dated cheques account')
    currency = models.CharField(max_length=3, blank=True)
    iban = models.CharField('IBAN', max_length=34, blank=True)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # v1.83.2.1 the bank account: its bank, kind, number, overdraft, reconciled-up-to lock, petty cash custodian and float, gateway fees
    bank = models.ForeignKey('Bank', null=True, blank=True, on_delete=models.PROTECT, related_name='accounts')
    bank_branch = models.CharField('bank branch', max_length=80, blank=True)
    account_kind = models.CharField('account kind', max_length=8, choices=ACCOUNT_KINDS, blank=True)
    account_no = models.CharField('account number', max_length=34, blank=True)
    overdraft_limit = models.DecimalField('overdraft limit', default=0, **MONEY)
    recon_locked = models.DateField('reconciled up to (locked)', null=True, blank=True)
    custodian = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='custodian (petty cash)')
    float_amount = models.DecimalField('petty cash float', default=0, **MONEY)
    fee_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='fees account (card / gateway)')
    # v1.94.0 (#227) an escrow / trust account: the property project whose sale money it holds, the escrow (RERA) number, the operating account
    # releases go to; (#228) a company card: its holder
    escrow_project = models.CharField('property project (escrow)', max_length=20, blank=True, help_text='ZEO Property project whose off-plan sale money is held')
    escrow_ref = models.CharField('escrow account number (regulator)', max_length=40, blank=True)
    release_to = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='releases go to (operating account)')
    card_holder = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='card holder')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Entry(models.Model):
    number = models.CharField(max_length=30, blank=True, db_index=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='entries')
    date = models.DateField()
    reference = models.CharField(max_length=80, blank=True)
    narration = models.CharField(max_length=255, blank=True)
    currency = models.CharField(max_length=3, blank=True, help_text='Empty: the company currency')
    rate = models.DecimalField(null=True, blank=True, **RATE)
    status = models.CharField(max_length=10, choices=ENTRY_STATUS, default='draft')
    source = models.CharField(max_length=10, choices=SOURCES, default='manual')
    source_ref = models.CharField(max_length=60, blank=True)
    reversal_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='reversals')
    auto_reverse = models.DateField('reverse on', null=True, blank=True)
    # v1.83.1 part 2: audit period 13 (an adjustment dated the last day of the year, kept apart from period 12) and approval
    audit_period = models.BooleanField('audit period 13', default=False)
    approval = models.CharField(max_length=10, blank=True, choices=(('', '–'), ('pending', 'Waiting for approval'), ('approved', 'Approved'),
                                                                     ('rejected', 'Rejected')))
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    # v1.83.1.4 parallel books: an entry for every book (empty), or only for the IFRS book or only for the local (statutory / tax) book
    book = models.CharField('book', max_length=6, blank=True, choices=(('', 'Every book'), ('ifrs', 'IFRS book only'), ('local', 'Local book only')))
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    total = models.DecimalField(default=0, **MONEY)
    posted_at = models.DateTimeField(null=True, blank=True)
    posted_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']
        verbose_name_plural = 'entries'

    def delete(self, *args, **kwargs):
        """v1.107.2 (test finding 6b): a draft deleted while waiting for approval leaves no request in My Approvals"""
        if self.approval == 'pending':
            try:
                from django.utils import timezone as _tz
                from ZeoFlow.models import ApprovalRequest
                from ZeoFlow import registry as _FR
                for rq in ApprovalRequest.objects.filter(model=_FR.model_key(type(self)), object_id=str(self.pk), status='pending'):
                    rq.status, rq.decided_at = 'cancelled', _tz.now()
                    rq.note = (rq.note + '\n' if rq.note else '') + 'The journal entry was deleted.'
                    rq.save(update_fields=['status', 'decided_at', 'note'])
                    rq.steps.filter(status__in=('waiting', 'pending')).update(status='skipped')
            except Exception:   # noqa: BLE001 – ZEO Flow not installed
                pass
        return super().delete(*args, **kwargs)

    def on_approval_decision(self, status, req=None):
        """v1.107.2 (test finding 5): a ZEO Flow decision sets the entry's approval, whatever the flow's status field"""
        if self.status != 'draft' or self.approval != 'pending':
            return
        from django.utils import timezone as _tz
        who = None
        if req is not None and status == 'approved':
            st = req.steps.filter(status='approved').order_by('-decided_at').first() if hasattr(req, 'steps') else None
            who = getattr(st, 'approver', None)
        self.approval = status
        self.approved_by, self.approved_at = (who, _tz.now()) if status == 'approved' else (None, None)
        type(self).objects.filter(pk=self.pk).update(approval=self.approval, approved_by=self.approved_by, approved_at=self.approved_at)

    def __str__(self):
        return self.number or f'Draft {self.pk}'


class EntryLine(models.Model):
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name='lines')
    account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='lines')
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    cost_centre = models.ForeignKey(CostCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='lines')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    description = models.CharField(max_length=255, blank=True)
    debit = models.DecimalField(default=0, **MONEY)
    credit = models.DecimalField(default=0, **MONEY)
    currency = models.CharField(max_length=3, blank=True)
    amount_currency = models.DecimalField('amount in the currency', default=0, **MONEY)
    amount_reporting = models.DecimalField('amount in the reporting currency', default=0, **MONEY)   # v1.83.2.4
    tax = models.ForeignKey(Tax, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tax_base = models.DecimalField('taxable amount', null=True, blank=True, **MONEY)
    vat_box = models.CharField(max_length=4, blank=True)
    gst_head = models.CharField('GST head', max_length=5, blank=True)   # v1.97.0 (#235) IGST / CGST / SGST
    emirate = models.CharField(max_length=2, choices=EMIRATES, blank=True)
    due_date = models.DateField(null=True, blank=True)
    doc = models.ForeignKey('Document', null=True, blank=True, on_delete=models.SET_NULL, related_name='entry_lines')
    match = models.CharField('matched as', max_length=20, blank=True, db_index=True)
    bank_line = models.ForeignKey('BankLine', null=True, blank=True, on_delete=models.SET_NULL, related_name='matched_lines')
    date = models.DateField(null=True, blank=True, db_index=True)        # the entry's date (copied for fast reports)
    posted = models.BooleanField(default=False, db_index=True)
    # v1.83.1 (#149) dimensions: what was chosen on the line {type code: value code}, and the value of each dimension slot (1–6)
    # resolved at posting – the reports group by the slots
    dims = models.JSONField(default=dict, blank=True)
    d1 = models.ForeignKey('DimensionValue', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    d2 = models.ForeignKey('DimensionValue', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    d3 = models.ForeignKey('DimensionValue', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    d4 = models.ForeignKey('DimensionValue', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    d5 = models.ForeignKey('DimensionValue', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    d6 = models.ForeignKey('DimensionValue', null=True, blank=True, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['entry', 'id']


class Document(models.Model):
    """customer invoice / credit note, supplier bill / debit note"""
    kind = models.CharField(max_length=8, choices=DOC_KINDS, default='invoice')
    number = models.CharField(max_length=30, blank=True, db_index=True)
    partner = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    date = models.DateField()
    supply_date = models.DateField('date of supply', null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    supplier_ref = models.CharField('supplier invoice no.', max_length=60, blank=True)
    reference = models.CharField('your reference / PO', max_length=60, blank=True)
    original = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='adjust_notes', verbose_name='original invoice')
    currency = models.CharField(max_length=3, blank=True)
    rate = models.DecimalField(null=True, blank=True, **RATE)
    emirate = models.CharField('place of supply (emirate)', max_length=2, choices=EMIRATES, blank=True)
    journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payment_term = models.ForeignKey('ZeoMasters.PaymentTerm', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # v1.89.0 (#198) the instalments of the term [{seq, due, pct, amount, label}] and the early-payment discount
    schedule = models.JSONField(default=list, blank=True)
    discount_until = models.DateField('early-payment discount until', null=True, blank=True)
    discount_amount = models.DecimalField('early-payment discount', default=0, **MONEY)
    # v1.89.0 (#196) the addresses as issued (a later change of the partner never changes this document)
    sold_to_name = models.CharField('sold to', max_length=200, blank=True)
    bill_to_name = models.CharField('bill to', max_length=200, blank=True)
    bill_to_address = models.TextField('bill-to address', blank=True)
    bill_to_trn = models.CharField('bill-to TRN', max_length=40, blank=True)
    ship_to_address = models.TextField('ship-to address', blank=True)
    status = models.CharField(max_length=10, choices=DOC_STATUS, default='draft')
    net = models.DecimalField(default=0, **MONEY)
    vat = models.DecimalField(default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    balance = models.DecimalField('to pay', default=0, **MONEY)
    total_base = models.DecimalField('total in the company currency', default=0, **MONEY)
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)
    source = models.CharField(max_length=30, blank=True, help_text='App that made it (sales, purchase …)')
    source_ref = models.CharField(max_length=60, blank=True)
    einv_type = models.CharField('e-invoice type', max_length=3, blank=True, help_text='380 invoice, 381 credit note, 480 …')
    einv_uuid = models.CharField(max_length=40, blank=True)
    einv_status = models.CharField(max_length=10, choices=EINV_STATUS, blank=True)
    einv_message = models.CharField(max_length=255, blank=True)
    # v1.97.0 (#232) ZATCA phase 2: counter, hash chain, QR, XML; (#235) India: place of supply, IRN, TDS / TCS
    zatca_icv = models.PositiveIntegerField('invoice counter value', null=True, blank=True)
    zatca_hash = models.CharField('invoice hash', max_length=100, blank=True)
    zatca_pih = models.CharField('previous invoice hash', max_length=100, blank=True)
    zatca_qr = models.TextField('QR (TLV base64)', blank=True)
    zatca_xml = models.TextField('e-invoice XML', blank=True)
    place_of_supply = models.CharField('place of supply (GST state code)', max_length=2, blank=True)
    irn = models.CharField('invoice reference number (IRN)', max_length=64, blank=True)
    tds_section = models.CharField('TDS section', max_length=20, blank=True, choices=(('', 'None'), ('393-T6i-1', '393(1) T6(i) contractor – individual / HUF 1 %'),
                                   ('393-T6i-2', '393(1) T6(i) contractor – others 2 %'), ('393-T6iii-10', '393(1) T6(iii) professional fees 10 %'),
                                   ('393-T6iii-2', '393(1) T6(iii) technical services / call centre 2 %'), ('393-T2ii-10', '393(1) T2(ii) rent – land, building 10 %'),
                                   ('393-T2ii-2', '393(1) T2(ii) rent – plant and machinery 2 %'), ('393-T1ii-2', '393(1) T1(ii) commission / brokerage 2 %'),
                                   ('393-T5ii-10', '393(1) T5(ii) interest other than securities 10 %'), ('393-T8ii-0.1', '393(1) T8(ii) purchase of goods 0.1 %')))
    tds_amount = models.DecimalField('TDS deducted', default=0, **MONEY)
    tcs_rate = models.DecimalField('TCS %', default=0, max_digits=6, decimal_places=3)
    tcs_amount = models.DecimalField('TCS collected', default=0, **MONEY)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Draft {self.get_kind_display()}'

    @property
    def sale(self):
        return self.kind in ('invoice', 'credit')


class DocumentLine(DocRowFields):   # v1.86.0 (#222) item, section, note and text rows; optional rows; the unit
    ROWS_PARENT = 'doc'
    doc = models.ForeignKey(Document, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    description = models.CharField(max_length=255, blank=True)
    account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    qty = models.DecimalField(default=1, max_digits=16, decimal_places=4)
    price = models.DecimalField(default=0, max_digits=18, decimal_places=6)
    discount = models.DecimalField('discount %', default=0, max_digits=6, decimal_places=3)
    tax = models.ForeignKey(Tax, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    net = models.DecimalField(default=0, **MONEY)
    vat = models.DecimalField(default=0, **MONEY)
    # v1.107.3 the VAT as charged on the documents this line sums up (a POS shift: its receipts, each a simplified tax invoice).
    # calc_doc keeps it instead of working VAT out again on the summed net, so the VAT return shows the VAT the customers were charged.
    fixed_vat = models.DecimalField('VAT as charged', null=True, blank=True, **MONEY)
    cost_centre = models.ForeignKey(CostCentre, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    dims = models.JSONField(default=dict, blank=True)   # v1.83.1 {dimension type code: value code} – goes to the entry line

    class Meta:
        ordering = ['doc', 'sequence', 'id']
        default_manager_name = 'items'   # doc.lines: the item rows that count


class Payment(models.Model):
    kind = models.CharField(max_length=8, choices=PAY_KINDS, default='receipt')
    number = models.CharField(max_length=30, blank=True, db_index=True)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    date = models.DateField()
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='bank / cash')
    to_journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='to bank / cash')
    to_amount = models.DecimalField('amount received (to bank\'s currency)', null=True, blank=True, max_digits=18, decimal_places=3,
                                    help_text='v1.105.4 a transfer between banks of different currencies: what the other bank received (empty: at the rates of the day)')
    method = models.CharField(max_length=8, choices=PAY_METHODS, default='transfer')
    amount = models.DecimalField(**MONEY)
    currency = models.CharField(max_length=3, blank=True)
    rate = models.DecimalField(null=True, blank=True, **RATE)
    cheque_no = models.CharField(max_length=30, blank=True)
    cheque_date = models.DateField('cheque date', null=True, blank=True)
    cheque_bank = models.CharField(max_length=80, blank=True)
    reference = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=10, choices=PAY_STATUS, default='draft')
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    clear_entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    unallocated = models.DecimalField(default=0, **MONEY)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)
    # v1.83.1 part 2 a netting or a write-off settles the open items against this account instead of a bank
    contra_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='against account')
    # v1.83.2.1 bank charges on the voucher, cheque book and print, dual release, PDC deposit slip, a bounced cheque's charges and replacement
    charges = models.DecimalField('bank charges', default=0, **MONEY)
    charges_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='charges account')
    cheque_book = models.ForeignKey('ChequeBook', null=True, blank=True, on_delete=models.PROTECT, related_name='payments')
    printed_at = models.DateTimeField('cheque printed', null=True, blank=True)
    approvals = models.JSONField(default=list, blank=True, help_text='[{user, name, at}] the signatories who released the payment')
    deposit = models.ForeignKey('DepositSlip', null=True, blank=True, on_delete=models.SET_NULL, related_name='payments')
    bounce_charges = models.DecimalField('charges of the returned cheque', default=0, **MONEY)
    replaced_by = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='replacement cheque')
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft'


class PaymentLine(models.Model):
    """v1.83.2.1 a receipt or payment against the general ledger: the account, the amount before VAT, the VAT and the dimensions"""
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name='gl_lines')
    account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+')
    description = models.CharField(max_length=255, blank=True)
    amount = models.DecimalField('amount before VAT', **MONEY)
    tax = models.ForeignKey(Tax, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='VAT')
    vat = models.DecimalField('VAT amount', default=0, **MONEY)
    dims = models.JSONField('dimensions', default=dict, blank=True)

    class Meta:
        ordering = ['id']


class Allocation(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name='allocations')
    doc = models.ForeignKey(Document, on_delete=models.PROTECT, related_name='allocations')
    amount = models.DecimalField('amount (in the payment currency)', **MONEY)
    discount = models.DecimalField('early-payment discount taken', default=0, **MONEY)   # v1.89.0 (#198)
    fx_diff = models.DecimalField('realised exchange difference', default=0, **MONEY)
    doc_amount = models.DecimalField('settled on the document (its currency)', default=0, **MONEY)   # v1.83.2.4 cross-currency settlement

    class Meta:
        ordering = ['id']


STMT_SOURCES = (('manual', 'Typed'), ('csv', 'CSV / Excel'), ('mt940', 'MT940'), ('camt053', 'CAMT.053'))


class BankStatement(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='statements')
    number = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    opening = models.DecimalField(default=0, **MONEY)
    closing = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, choices=(('open', 'Open'), ('done', 'Reconciled')), default='open')
    source = models.CharField('read from', max_length=8, choices=STMT_SOURCES, default='manual')   # v1.83.2.1
    file_name = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'{self.journal.code} {self.date}'


class BankLine(models.Model):
    statement = models.ForeignKey(BankStatement, on_delete=models.CASCADE, related_name='lines')
    date = models.DateField()
    description = models.CharField(max_length=255, blank=True)
    reference = models.CharField(max_length=80, blank=True)
    amount = models.DecimalField('balance change (+ in, − out)', **MONEY)
    matched = models.BooleanField(default=False)
    # v1.83.2.1 the counterparty and what ZEO suggests for the line (a match with its confidence, or a rule's account)
    counterparty = models.CharField(max_length=120, blank=True)
    suggestion = models.JSONField(default=dict, blank=True)
    confidence = models.PositiveSmallIntegerField('confidence %', default=0)
    rule = models.ForeignKey('BankRule', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='entered in ZEO as')

    class Meta:
        ordering = ['date', 'id']


class Budget(models.Model):
    name = models.CharField(max_length=80)
    year = models.ForeignKey(FiscalYear, on_delete=models.CASCADE, related_name='budgets')
    account = models.ForeignKey(GLAccount, on_delete=models.CASCADE, related_name='budgets')
    cost_centre = models.ForeignKey(CostCentre, null=True, blank=True, on_delete=models.CASCADE, related_name='budgets')
    amounts = models.JSONField(default=list, blank=True, help_text='12 monthly amounts')
    total = models.DecimalField(default=0, **MONEY)

    class Meta:
        ordering = ['year', 'account__code']


RATE_TYPES = (('spot', 'Daily (UAE Central Bank)'), ('average', 'Month average'), ('closing', 'Month end (closing)'), ('budget', 'Budget'),
              ('customs', 'Customs (imports)'))   # v1.83.2.4


class FxRate(models.Model):
    currency = models.CharField(max_length=3)
    date = models.DateField()
    rate = models.DecimalField('1 unit = … company currency', **RATE)
    rate_type = models.CharField('rate type', max_length=8, choices=RATE_TYPES, default='spot')   # v1.83.2.4

    class Meta:
        ordering = ['currency', '-date']
        unique_together = [('currency', 'date', 'rate_type')]


class FxImport(models.Model):
    """v1.105.5 exchange rates imported: the UAE Central Bank's daily rates (fetched from its public page) or an Excel / CSV file of rates
    (month end, month average, budget, customs, daily)"""
    SOURCES = (('cbuae', 'UAE Central Bank (daily rates)'), ('file', 'Excel / CSV file'))
    source = models.CharField(max_length=6, choices=SOURCES, default='cbuae')
    date = models.DateField('rates of', help_text='The Central Bank\'s rates of this day; for a file, the date of rows without one')
    rate_type = models.CharField('rate type (rows without one)', max_length=8, choices=RATE_TYPES, default='spot')
    replace = models.BooleanField('replace rates already entered', default=False)
    rows = models.JSONField(default=list, blank=True, help_text='[{currency, date, rate_type, rate, result}]')
    status = models.CharField(max_length=8, choices=(('draft', 'Draft'), ('done', 'Imported'), ('failed', 'Failed')), default='draft')
    message = models.TextField(blank=True)
    imported = models.PositiveIntegerField('rates added or changed', default=0)
    auto = models.BooleanField('by the daily job', default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return f'{self.get_source_display()} {self.date:%d/%m/%Y}'


class Recurring(models.Model):
    name = models.CharField(max_length=80)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+')
    every = models.CharField(max_length=8, choices=(('month', 'Every month'), ('quarter', 'Every quarter'), ('year', 'Every year')), default='month')
    next_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    lines = models.JSONField(default=list, blank=True, help_text='[{account, debit, credit, description, cost_centre}]')
    currency = models.CharField(max_length=3, blank=True, help_text='v1.105.5 the amounts of the lines in this currency, converted at the rate of each date '
                                                                       '(empty: the company currency)')
    auto_post = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['next_date']


class VatReturn(models.Model):
    start = models.DateField()
    end = models.DateField()
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('filed', 'Filed')), default='draft')
    boxes = models.JSONField(default=dict, blank=True)
    adjustments = models.JSONField(default=dict, blank=True, help_text='box → {amount, vat}')
    due = models.DecimalField(default=0, **MONEY)
    filed_at = models.DateField(null=True, blank=True)
    reference = models.CharField('FTA reference', max_length=40, blank=True)
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    form = models.CharField('return', max_length=4, default='AE', choices=(('AE', 'UAE VAT 201'), ('SA', 'Saudi Arabia (ZATCA)'), ('BH', 'Bahrain (NBR)'),
                                                                       ('OM', 'Oman (Tax Authority)'), ('IN', 'India GSTR-3B')))   # v1.97.0

    class Meta:
        ordering = ['-end']

    def __str__(self):
        return f'VAT {self.start:%d/%m/%Y} – {self.end:%d/%m/%Y}'


class CtReturn(models.Model):
    year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT, related_name='+')
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('filed', 'Filed')), default='draft')
    revenue = models.DecimalField(default=0, **MONEY)
    profit = models.DecimalField('accounting profit', default=0, **MONEY)
    adjustments = models.JSONField(default=list, blank=True)
    taxable = models.DecimalField('taxable income', default=0, **MONEY)
    tax = models.DecimalField(default=0, **MONEY)
    sbr = models.BooleanField('small business relief', default=False)
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-year__start']


# v1.79.4 financial report designer: a statement laid out to the customer's requirement – its lines (headings, accounts, formulas)
# and its columns (this period, last year, budget, variance, % of a line). Each design is a report of the report centre (gl-fr-<id>).
FR_BASIS = (('period', 'Movement in the period (profit and loss style)'), ('position', 'Balance at the date (balance sheet style)'))
FR_SCALE = (('1', 'Units'), ('1000', 'Thousands'), ('1000000', 'Millions'))


class FinReport(models.Model):
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    basis = models.CharField(max_length=10, choices=FR_BASIS, default='period')
    section = models.CharField('report centre section', max_length=60, default='Designed statements')
    subtitle = models.CharField('subtitle (printed under the title)', max_length=200, blank=True)
    scale = models.CharField('show amounts in', max_length=8, choices=FR_SCALE, default='1')
    show_codes = models.BooleanField('show account codes', default=False)
    hide_zero = models.BooleanField('hide lines and accounts that are zero', default=True)
    lines = models.JSONField(default=list, blank=True, help_text='The lines from top to bottom')
    columns = models.JSONField(default=list, blank=True, help_text='The amount columns from left to right')
    notes = models.TextField('notes (printed under the report)', blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


# ====================================================================== v1.83.1 dimensions (#149) and reporting hierarchies (#148)
DIM_SOURCES = (('own', 'Own list'), ('branch', 'Branches'), ('department', 'Departments (HR)'), ('employee', 'Employees (HR)'),
               ('project', 'Projects'), ('asset', 'Assets'), ('cost_centre', 'Cost centres'),
               ('garage_job', 'Garage job cards'))   # v1.105.2 bills, journals and expenses tagged to a garage job
DIM_RULES = (('optional', 'Optional'), ('required', 'Required'), ('blocked', 'Blocked'))


class DimensionType(models.Model):
    """an analysis axis of the ledger lines (branch, department, cost centre, project …): its values come from another ZEO list
    (automatic) or are its own; levels roll values up (Branch → Region, Department → Division)"""
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=60)
    name_ar = models.CharField('name (Arabic)', max_length=60, blank=True)
    source = models.CharField('values from', max_length=12, choices=DIM_SOURCES, default='own')
    slot = models.PositiveSmallIntegerField('slot (1–6)', unique=True, help_text='The column of the ledger line that holds it – 1 to 6, each once.')
    levels = models.JSONField(default=list, blank=True, help_text='Names of the levels from the bottom: ["Branch", "Region"]')
    in_display = models.BooleanField('in the account display (6100-DXB-SAL)', default=False)
    seq = models.PositiveSmallIntegerField('order in the display', default=1)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['slot']

    def __str__(self):
        return self.name


class DimensionValue(models.Model):
    """a value of a dimension; a value with values under it is a level total (a region, a division) – lines take the values at the bottom"""
    type = models.ForeignKey(DimensionType, on_delete=models.CASCADE, related_name='values')
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='children', verbose_name='rolls up to')
    source_id = models.IntegerField(null=True, blank=True, help_text='The record of the source list (branch, department …)')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['type', 'code']
        unique_together = (('type', 'code'),)

    def __str__(self):
        return f'{self.code} {self.name}'


class AccountDimRule(models.Model):
    """per account and dimension: required / optional / blocked, and the value taken when the line has none"""
    account = models.ForeignKey(GLAccount, on_delete=models.CASCADE, related_name='dim_rules')
    type = models.ForeignKey(DimensionType, on_delete=models.CASCADE, related_name='account_rules', verbose_name='dimension')
    rule = models.CharField(max_length=10, choices=DIM_RULES, default='required')
    default = models.ForeignKey(DimensionValue, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='default value')

    class Meta:
        ordering = ['account', 'type']
        unique_together = (('account', 'type'),)


class DimCheck(models.Model):
    """a cross-validation rule checked when a line is posted: for accounts in a range (and, if set, when a dimension has a value or a
    value under it), another dimension must be one of / must not be one of / must be filled / must be empty"""
    name = models.CharField(max_length=120)
    account_from = models.CharField('accounts from', max_length=20, blank=True)
    account_to = models.CharField('accounts to', max_length=20, blank=True)
    when_type = models.ForeignKey(DimensionType, null=True, blank=True, on_delete=models.CASCADE, related_name='+', verbose_name='when dimension')
    when_value = models.ForeignKey(DimensionValue, null=True, blank=True, on_delete=models.CASCADE, related_name='+', verbose_name='is (or is under)')
    then_type = models.ForeignKey(DimensionType, on_delete=models.CASCADE, related_name='+', verbose_name='then dimension')
    then_rule = models.CharField(max_length=8, choices=(('only', 'must be one of'), ('not', 'must not be one of'), ('filled', 'must be filled'),
                                                        ('empty', 'must be empty')), default='only')
    then_values = models.JSONField('values (codes; a level code takes the values under it)', default=list, blank=True)
    message = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


HIER_KINDS = (('ifrs', 'IFRS statements'), ('management', 'Management'), ('arabic', 'Arabic statements'), ('vat', 'VAT'), ('ct', 'Corporate tax'),
              ('group', 'Group reporting'), ('other', 'Other'))


class Hierarchy(models.Model):
    """a reporting tree over the same accounts – several can exist side by side (IFRS, management, Arabic, VAT, corporate tax, group)"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    kind = models.CharField(max_length=12, choices=HIER_KINDS, default='management')
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['code']
        verbose_name_plural = 'hierarchies'

    def __str__(self):
        return f'{self.code} {self.name}'


class HierarchyNode(models.Model):
    """a line of a hierarchy, at any depth; a line at the bottom names its accounts – codes and ranges such as 4100-4199, 6100"""
    hierarchy = models.ForeignKey(Hierarchy, on_delete=models.CASCADE, related_name='nodes')
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE, related_name='children', verbose_name='under')
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=150)
    name_ar = models.CharField('name (Arabic)', max_length=150, blank=True)
    seq = models.PositiveIntegerField('order', default=10)
    accounts = models.CharField('accounts (codes and ranges)', max_length=500, blank=True)
    note = models.CharField('note number in the statements', max_length=10, blank=True)   # v1.83.1.4
    reverse_sign = models.BooleanField('show credit balances as positive', default=False)

    class Meta:
        ordering = ['hierarchy', 'seq', 'code']
        unique_together = (('hierarchy', 'code'),)

    def __str__(self):
        return f'{self.code} {self.name}'


# ------------------------------------------------------------------ v1.83.1 part 2: journals, close, receivables / payables
class StatAccount(models.Model):
    """a statistical account: a quantity, not money (head count, square metres, machine hours) – a basis for allocations, and KPIs"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    unit = models.CharField(max_length=20, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class StatValue(models.Model):
    account = models.ForeignKey(StatAccount, on_delete=models.CASCADE, related_name='values')
    date = models.DateField()
    value = models.DecimalField(max_digits=18, decimal_places=4)
    dims = models.JSONField('dimensions', default=dict, blank=True)
    for_values = models.CharField('for', max_length=120, blank=True, editable=False)   # the dimensions as text, for the list
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['account', '-date', 'id']

    def save(self, *a, **kw):
        self.for_values = ' '.join(f'{k}:{v}' for k, v in (self.dims or {}).items() if v)[:120]
        super().save(*a, **kw)


ALLOC_BASIS = (('percent', 'Fixed percentages'), ('stat', 'A statistical account'))


class AllocRule(models.Model):
    """moves the balance of accounts (optionally of one dimension value) to dimension values by % or by a statistical account"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    accounts = models.CharField('accounts to allocate (codes and ranges)', max_length=400)
    source = models.CharField('only the lines of (TYPE:CODE, empty: all)', max_length=60, blank=True)
    dimension = models.ForeignKey('DimensionType', on_delete=models.PROTECT, related_name='+', verbose_name='allocate to the values of')
    basis = models.CharField(max_length=8, choices=ALLOC_BASIS, default='percent')
    stat_account = models.ForeignKey(StatAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='statistical account')
    targets = models.JSONField(default=list, blank=True, help_text='[{value, percent}]')
    to_account = models.CharField('post to account (empty: the same account)', max_length=20, blank=True)
    post = models.BooleanField('post the entry', default=True)
    is_active = models.BooleanField(default=True)
    last_run = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class JournalTemplate(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    narration = models.CharField(max_length=255, blank=True)
    lines = models.JSONField(default=list, blank=True, help_text='[{account, side, percent, amount, description, dims}]')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


SCHEDULE_KINDS = (('prepayment', 'Prepayment (paid in advance → expense month by month)'),
                  ('accrual', 'Accrual (expense month by month → accrued liability)'),
                  ('deferred', 'Deferred revenue (received in advance → revenue month by month)'))


class Schedule(models.Model):
    number = models.CharField(max_length=30, blank=True, db_index=True)
    kind = models.CharField(max_length=10, choices=SCHEDULE_KINDS, default='prepayment')
    name = models.CharField(max_length=150)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    doc = models.ForeignKey('Document', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='invoice / bill')
    amount = models.DecimalField(**MONEY)
    start = models.DateField('first day covered')
    months = models.PositiveSmallIntegerField(default=12)
    method = models.CharField(max_length=6, choices=(('equal', 'Equal months'), ('days', 'By days in each month')), default='equal')
    pl_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='expense / revenue account')
    bs_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='prepaid / accrued / deferred account')
    journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    dims = models.JSONField('dimensions', default=dict, blank=True)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    auto_post = models.BooleanField('post each month by itself', default=True)
    posted = models.JSONField(default=list, blank=True, help_text='[{month, amount, entry}]')
    status = models.CharField(max_length=8, choices=(('active', 'Active'), ('done', 'Done'), ('stopped', 'Stopped')), default='active')
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-start', '-id']

    def __str__(self):
        return self.number or self.name


CLOSE_STATUS = (('open', 'To do'), ('ok', 'Passed'), ('problem', 'Problem'), ('done', 'Done'), ('waived', 'Waived'))


class CloseTask(models.Model):
    """one step of the month-end checklist of a period: checked by ZEO (auto) or ticked by a person (manual)"""
    period = models.ForeignKey(Period, on_delete=models.CASCADE, related_name='close_tasks')
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=150)
    auto = models.BooleanField(default=True)
    seq = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=8, choices=CLOSE_STATUS, default='open')
    result = models.CharField(max_length=400, blank=True)
    note = models.CharField(max_length=255, blank=True)
    done_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['period', 'seq']
        unique_together = [('period', 'code')]

    def __str__(self):
        return self.name


class Netting(models.Model):
    """a customer's balance set off against a supplier's (the same company, or a group: both partners named)"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    date = models.DateField()
    customer = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    supplier = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    amount = models.DecimalField(**MONEY)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('posted', 'Posted'), ('reversed', 'Reversed')), default='draft')
    receipt = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payment = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']
        verbose_name_plural = 'nettings'

    def __str__(self):
        return self.number or 'Draft'


class WriteOff(models.Model):
    """a small balance of an invoice or bill written off – above the amount in the set-up it needs a finance manager's approval"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    date = models.DateField()
    doc = models.ForeignKey(Document, on_delete=models.PROTECT, related_name='+', verbose_name='invoice / bill')
    amount = models.DecimalField(**MONEY)
    account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='write off to')
    reason = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('approval', 'Waiting for approval'), ('posted', 'Posted'),
                                                      ('rejected', 'Rejected'), ('reversed', 'Reversed')), default='draft')
    payment = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft'


# ------------------------------------------------------------------ v1.83.1.3: budgets, assets in the books, inter-company and consolidation
BUDGET_KINDS = (('original', 'Original'), ('revised', 'Revised'), ('forecast', 'Forecast'))


class BudgetVersion(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT, related_name='budget_versions')
    kind = models.CharField(max_length=10, choices=BUDGET_KINDS, default='original')
    control = models.BooleanField('the version budget control checks', default=False)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('approved', 'Approved')), default='draft')
    copied_from = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-year__start', 'code']

    def __str__(self):
        return f'{self.code} {self.name}'


class BudgetLine(models.Model):
    version = models.ForeignKey(BudgetVersion, on_delete=models.CASCADE, related_name='lines')
    account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+')
    dims_text = models.CharField('dimensions (BR:DXB DEPT:COM, empty: all)', max_length=200, blank=True)
    dims = models.JSONField(default=dict, blank=True)
    amounts = models.JSONField(default=list, blank=True, help_text='12 monthly amounts')
    total = models.DecimalField(default=0, **MONEY)

    class Meta:
        ordering = ['version', 'account__code', 'dims_text']


class IcLink(models.Model):
    """a company of the group as a partner: what it owes us (due from) and we owe it (due to) on inter-company accounts"""
    schema = models.CharField('company (schema)', max_length=63, unique=True)
    name = models.CharField(max_length=150)
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    due_from = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='due from (receivable)')
    due_to = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='due to (payable)')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class IcCharge(models.Model):
    """a charge to a group company, posted in both companies: here Dr due from / Cr income; there Dr expense / Cr due to"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    date = models.DateField()
    link = models.ForeignKey(IcLink, on_delete=models.PROTECT, related_name='charges', verbose_name='to company')
    description = models.CharField(max_length=255)
    amount = models.DecimalField('amount (our currency)', **MONEY)
    income_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='our income account')
    their_account = models.CharField('their expense account (code)', max_length=20)
    dims = models.JSONField('dimensions', default=dict, blank=True)
    # v1.105.3 the branch that charges: its income and due-from (before: posted without a branch – missing from the branch's reports)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', help_text='The branch that charges (empty: the company)')
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('posted', 'Posted in both'), ('reversed', 'Reversed')), default='draft')
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    their_entry = models.CharField('their entry', max_length=30, blank=True)
    their_amount = models.DecimalField('amount in their currency', null=True, blank=True, **MONEY)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft'


class ConsGroup(models.Model):
    """the companies consolidated, the group currency and the translation reserve"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    currency = models.CharField('group currency', max_length=3, default='AED')
    members = models.JSONField(default=list, blank=True, help_text='[{schema, name}]')
    cta_code = models.CharField('translation reserve (group account code)', max_length=20, default='3800')
    nci_code = models.CharField('non-controlling interest (group account code)', max_length=20, default='3950')   # v1.94.0 (#230)
    # v1.106.1 IAS 21: share capital and reserves at the rate of the day they were booked (historical) – or all at the closing rate
    equity_rates = models.CharField('equity translated at', max_length=10, default='historical',
                                    choices=(('historical', 'Historical rates (rate of each posting date)'), ('closing', 'Closing rate')))
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class AssetReval(models.Model):
    """a revaluation of a fixed asset (revaluation model): the difference to the book value posted to the asset and the revaluation surplus"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    date = models.DateField()
    card_id = models.IntegerField('asset (Asset Management)')
    card_label = models.CharField('asset', max_length=150, blank=True)
    book_value = models.DecimalField('book value before', default=0, **MONEY)
    new_value = models.DecimalField('fair value', **MONEY)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('posted', 'Posted')), default='draft')
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    note = models.CharField(max_length=255, blank=True)
    kind = models.CharField(max_length=12, default='revaluation', choices=(('revaluation', 'Revaluation (fair value)'), ('impairment', 'Impairment (IAS 36)')),
                            help_text='v1.105.6 an impairment: the loss to profit and loss (after the asset\'s revaluation surplus); a reversal up to what was impaired')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft'


# ------------------------------------------------------------------ v1.83.1.4: opening balances, leases (IFRS 16), expected credit loss (IFRS 9)
class OpeningBatch(models.Model):
    """opening balances of an old system's trial balance – old codes such as 6100-DXB-SAL split into the account and its dimensions"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    date = models.DateField('balances at (the day before the first day in ZEO)')
    source = models.CharField('from (system)', max_length=60, blank=True)
    separator = models.CharField(max_length=1, default='-')
    segments = models.CharField('segments, in order (ACCOUNT BR DEPT …)', max_length=120, default='ACCOUNT')
    account_map = models.JSONField('old account → ZEO account', default=list, blank=True, help_text='[{old, new}]')
    rows = models.JSONField(default=list, blank=True, help_text='[{code, name, debit, credit}]')
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('posted', 'Posted')), default='draft')
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Draft'


class Lease(models.Model):
    """a lease as lessee (IFRS 16): the right-of-use asset and the lease liability at the present value of the payments, interest and
    depreciation month by month"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    name = models.CharField(max_length=150)
    lessor = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    start = models.DateField('commencement date')
    months = models.PositiveSmallIntegerField('lease term (months)')
    payment = models.DecimalField('payment a month', **MONEY)
    timing = models.CharField('paid', max_length=8, choices=(('advance', 'In advance (start of each month)'), ('arrears', 'In arrears (end of each month)')),
                              default='advance')
    rate = models.DecimalField('incremental borrowing rate % a year', max_digits=7, decimal_places=4)
    direct_costs = models.DecimalField('initial direct costs', default=0, **MONEY)
    rou_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='right-of-use asset')
    acc_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='accumulated depreciation (right of use)')
    liability_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='lease liability')
    interest_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='interest on the lease liability')
    depreciation_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='depreciation of the right of use')
    clearing_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+',
                                         verbose_name='paid from (empty: the payments come with the lessor\'s bills)')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    dims = models.JSONField('dimensions', default=dict, blank=True)
    liability = models.DecimalField('lease liability at the start', default=0, **MONEY)
    posted = models.JSONField(default=list, blank=True, help_text='[{month, interest, depreciation, payment, entry}]')
    start_entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('active', 'Active'), ('ended', 'Ended')), default='draft')
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-start', '-id']

    def __str__(self):
        return self.number or self.name


class EclMatrix(models.Model):
    """expected credit loss of the trade receivables (IFRS 9 simplified approach): a loss rate per ageing band"""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    rates = models.JSONField('loss rate % per band', default=list, blank=True, help_text='[{band, rate}] current, 1-30, 31-60, 61-90, 91-120, over 120')
    allowance_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='loss allowance (credit)')
    expense_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='impairment expense')
    last_run = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


# ------------------------------------------------------------------ v1.83.2.1 bank and cash (#150)
class Bank(models.Model):
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    swift = models.CharField('SWIFT / BIC', max_length=11, blank=True)
    routing = models.CharField('routing code (UAE)', max_length=9, blank=True)
    country = models.CharField(max_length=2, default='AE')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Signatory(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.CASCADE, related_name='signatories', verbose_name='bank account')
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name='+')
    group = models.CharField('signing group', max_length=1, choices=(('A', 'A'), ('B', 'B')), default='A')
    limit = models.DecimalField('up to (empty: no limit)', null=True, blank=True, **MONEY)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['journal', 'group', 'id']
        unique_together = [('journal', 'user')]


CHEQUE_LAYOUTS = (('uae', 'UAE standard cheque (date top right, payee, amount in words, figures)'), ('custom', 'Own positions'))


class ChequeBook(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='cheque_books', verbose_name='bank account')
    first_no = models.PositiveIntegerField('first cheque number')
    last_no = models.PositiveIntegerField('last cheque number')
    next_no = models.PositiveIntegerField('next cheque number', null=True, blank=True)
    digits = models.PositiveSmallIntegerField('digits printed', default=6)
    layout = models.CharField(max_length=8, choices=CHEQUE_LAYOUTS, default='uae')
    positions = models.JSONField('own positions (mm from the top left)', default=dict, blank=True,
                                 help_text='{date: [x, y], payee: [x, y], words: [x, y], words2: [x, y], amount: [x, y]}')
    words_lang = models.CharField('amount in words', max_length=5, choices=(('en', 'English'), ('ar', 'Arabic'), ('en_ar', 'English and Arabic')), default='en')
    voided = models.JSONField('cancelled cheque numbers', default=list, blank=True)
    status = models.CharField(max_length=8, choices=(('active', 'In use'), ('done', 'Finished')), default='active')

    class Meta:
        ordering = ['journal', 'first_no']

    def __str__(self):
        return f'{self.journal.code} {self.first_no}–{self.last_no}'


class BankRule(models.Model):
    name = models.CharField(max_length=80)
    journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.CASCADE, related_name='+', verbose_name='bank account (empty: every bank)')
    contains = models.CharField('description contains', max_length=120)
    direction = models.CharField(max_length=4, choices=(('any', 'In or out'), ('in', 'Money in'), ('out', 'Money out')), default='any')
    amount_from = models.DecimalField('amount from', null=True, blank=True, **MONEY)
    amount_to = models.DecimalField('amount up to', null=True, blank=True, **MONEY)
    account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+')
    tax = models.ForeignKey(Tax, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='VAT (the amount includes it)')
    dims = models.JSONField('dimensions', default=dict, blank=True)
    auto_post = models.BooleanField('enter in ZEO on import', default=False)
    seq = models.PositiveSmallIntegerField('order', default=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['seq', 'id']

    def __str__(self):
        return self.name


class DepositSlip(models.Model):
    number = models.CharField(max_length=30, blank=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='deposited in')
    date = models.DateField()
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('deposited', 'Deposited'), ('cleared', 'Cleared')), default='draft')
    total = models.DecimalField(default=0, **MONEY)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Deposit {self.date}'


class PettyTopUp(models.Model):
    number = models.CharField(max_length=30, blank=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='petty cash')
    from_journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='paid from')
    date = models.DateField()
    amount = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, choices=(('draft', 'Requested'), ('approved', 'Approved'), ('paid', 'Paid'), ('rejected', 'Rejected')), default='draft')
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    payment = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Top-up {self.date}'


UAE_NOTES = (1000, 500, 200, 100, 50, 20, 10, 5)
UAE_COINS = ('1', '0.5', '0.25')


class CashCount(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='cash / petty cash')
    date = models.DateField()
    counts = models.JSONField('notes and coins', default=list, blank=True, help_text='[{denomination, qty}]')
    counted = models.DecimalField(default=0, **MONEY)
    book = models.DecimalField('book balance', default=0, **MONEY)
    difference = models.DecimalField(default=0, **MONEY)
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('done', 'Done')), default='draft')
    counted_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']


class GatewaySettlement(models.Model):
    number = models.CharField(max_length=30, blank=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='card / gateway clearing')
    bank = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='paid into')
    date = models.DateField()
    reference = models.CharField(max_length=80, blank=True)
    gross = models.DecimalField('sales settled (gross)', **MONEY)
    fees = models.DecimalField('fees before VAT', default=0, **MONEY)
    vat = models.DecimalField('VAT on the fees', default=0, **MONEY)
    net = models.DecimalField('paid into the bank', default=0, **MONEY)
    entry = models.ForeignKey(Entry, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('posted', 'Posted')), default='draft')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Settlement {self.date}'


class IbanChange(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.CASCADE, related_name='+', verbose_name='bank account')
    old_iban = models.CharField('IBAN now', max_length=34, blank=True)
    new_iban = models.CharField('new IBAN', max_length=34)
    reason = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=(('waiting', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected')), default='waiting')
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


# ------------------------------------------------------------------ v1.83.2.2 treasury: loans with EMI (#157), fixed deposits, facilities, LC / LG
LOAN_METHODS = (('annuity', 'Equal instalments (EMI, annuity)'), ('equal_principal', 'Equal principal + interest'), ('flat', 'Flat rate'),
                ('bullet', 'Interest only, principal at the end (bullet)'), ('step', 'Step-up / step-down instalments'), ('custom', 'The bank\'s own schedule'))
DAY_COUNTS = (('30/360', '30/360 (monthly rate = yearly / 12)'), ('act/365', 'Actual / 365'), ('act/360', 'Actual / 360'))


class Loan(models.Model):
    number = models.CharField(max_length=30, blank=True)
    name = models.CharField(max_length=120)
    direction = models.CharField(max_length=6, choices=(('taken', 'Loan taken (we borrow)'), ('given', 'Loan given (we lend)')), default='taken')
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='lender / borrower')
    facility = models.ForeignKey('Facility', null=True, blank=True, on_delete=models.SET_NULL, related_name='loans')
    principal = models.DecimalField(**MONEY)
    start = models.DateField('drawdown date')
    first_due = models.DateField('first instalment date')
    months = models.PositiveSmallIntegerField('tenor (months)')
    grace_months = models.PositiveSmallIntegerField('grace months (interest only)', default=0)
    method = models.CharField(max_length=16, choices=LOAN_METHODS, default='annuity')
    rate_type = models.CharField('rate', max_length=8, choices=(('fixed', 'Fixed'), ('floating', 'Floating (benchmark + margin)')), default='fixed')
    rate = models.DecimalField('interest rate % a year (fixed, or the benchmark today)', max_digits=8, decimal_places=4, default=0)
    benchmark = models.CharField(max_length=12, blank=True, choices=(('', '—'), ('EIBOR1M', 'EIBOR 1 month'), ('EIBOR3M', 'EIBOR 3 months'),
                                                                    ('EIBOR6M', 'EIBOR 6 months'), ('SOFR', 'SOFR'), ('OTHER', 'Other')))
    margin = models.DecimalField('margin % (floating)', max_digits=8, decimal_places=4, default=0)
    rates = models.JSONField('rate changes', default=list, blank=True, help_text='[{from, rate}] the yearly rate (benchmark + margin) from a date')
    day_count = models.CharField(max_length=8, choices=DAY_COUNTS, default='30/360')
    step_pct = models.DecimalField('instalment changes each year by %', max_digits=7, decimal_places=3, default=0)
    custom = models.JSONField('the bank\'s schedule', default=list, blank=True, help_text='[{date, principal}] the principal of each instalment')
    fee = models.DecimalField('arrangement fee', default=0, **MONEY)
    fee_method = models.CharField('fee spread', max_length=8, choices=(('eir', 'Effective interest (IFRS 9)'), ('straight', 'Straight line')), default='eir')
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='bank account')
    loan_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='loan account')
    interest_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='interest expense / income')
    accrued_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='accrued interest')
    fee_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='deferred fees (against the loan)')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    schedule = models.JSONField(default=list, blank=True, help_text='[{no, date, opening, principal, interest, payment, closing, rate, entry}]')
    events = models.JSONField(default=list, blank=True, help_text='[{date, kind, amount, note, entry}] drawdown, prepayment, rate change, restructuring, settlement')
    eir = models.DecimalField('effective rate % a year', max_digits=10, decimal_places=6, null=True, blank=True)
    status = models.CharField(max_length=8, choices=(('draft', 'Draft'), ('active', 'Running'), ('closed', 'Settled')), default='draft')
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-start', '-id']

    def __str__(self):
        return self.number or self.name


class FixedDeposit(models.Model):
    number = models.CharField(max_length=30, blank=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='placed from')
    reference = models.CharField('bank\'s deposit number', max_length=40, blank=True)
    principal = models.DecimalField(**MONEY)
    rate = models.DecimalField('rate % a year', max_digits=8, decimal_places=4)
    start = models.DateField()
    maturity = models.DateField()
    day_count = models.CharField(max_length=8, choices=DAY_COUNTS, default='act/365')
    deposit_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='deposit account')
    accrued_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='interest receivable')
    income_account = models.ForeignKey(GLAccount, on_delete=models.PROTECT, related_name='+', verbose_name='interest income')
    accrued = models.DecimalField('interest accrued so far', default=0, **MONEY)
    accrued_to = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=(('draft', 'Draft'), ('placed', 'Placed'), ('matured', 'Matured')), default='draft')
    entries = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['maturity', 'id']

    def __str__(self):
        return self.number or self.reference or f'Deposit {self.start}'


FACILITY_KINDS = (('overdraft', 'Overdraft'), ('term', 'Term loans'), ('trust', 'Trust receipts'), ('lc', 'Letters of credit'), ('lg', 'Letters of guarantee'),
                  ('combined', 'Combined limit'))


class Facility(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    bank = models.ForeignKey('Bank', null=True, blank=True, on_delete=models.PROTECT, related_name='facilities')
    kind = models.CharField(max_length=10, choices=FACILITY_KINDS, default='combined')
    limit = models.DecimalField(**MONEY)
    rate = models.CharField('pricing', max_length=60, blank=True)
    expiry = models.DateField('renewal / expiry', null=True, blank=True)
    journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='overdraft account (for an overdraft)')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class LcLg(models.Model):
    number = models.CharField('bank\'s number', max_length=40)
    kind = models.CharField(max_length=4, choices=(('lc', 'Letter of credit (import)'), ('lg', 'Letter of guarantee')), default='lc')
    purpose = models.CharField(max_length=10, blank=True, choices=(('', '—'), ('perf', 'Performance'), ('bid', 'Bid / tender'), ('advance', 'Advance payment'),
                                                                  ('retention', 'Retention'), ('financial', 'Financial'), ('customs', 'Customs')))
    facility = models.ForeignKey(Facility, null=True, blank=True, on_delete=models.SET_NULL, related_name='lclgs')
    partner = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='beneficiary')
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='+', verbose_name='bank account')
    amount = models.DecimalField(**MONEY)
    currency = models.CharField(max_length=3, blank=True)
    issued = models.DateField()
    expiry = models.DateField()
    margin_pct = models.DecimalField('cash margin %', max_digits=6, decimal_places=2, default=0)
    margin_account = models.ForeignKey(GLAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='margin deposit account')
    commission = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, choices=(('draft', 'Draft'), ('open', 'Open'), ('used', 'Used / paid'), ('released', 'Released'), ('expired', 'Expired')),
                              default='draft')
    entries = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['expiry', 'id']

    def __str__(self):
        return f'{self.get_kind_display()} {self.number}'


# ------------------------------------------------------------------ v1.83.2.3 cash position and forecast (#158)
REPEATS = (('once', 'Once'), ('weekly', 'Every week'), ('monthly', 'Every month'), ('quarterly', 'Every quarter'), ('yearly', 'Every year'))
CERTAINTY = (('firm', 'Firm (contracted)'), ('likely', 'Likely'), ('possible', 'Possible'))


class ForecastEntry(models.Model):
    name = models.CharField(max_length=120)
    direction = models.CharField(max_length=3, choices=(('in', 'Money in'), ('out', 'Money out')), default='out')
    category = models.CharField(max_length=10, choices=(('owner', 'Owner'), ('group', 'Group companies'), ('capex', 'Capital expenditure'), ('tax', 'Tax'),
                                                        ('financing', 'Financing'), ('operating', 'Operating'), ('other', 'Other')), default='operating')
    amount = models.DecimalField(**MONEY)
    first_date = models.DateField('date (first)')
    repeat = models.CharField(max_length=10, choices=REPEATS, default='once')
    until = models.DateField('until (empty: no end)', null=True, blank=True)
    growth_pct = models.DecimalField('grows by % a year', max_digits=7, decimal_places=3, default=0)
    certainty = models.CharField(max_length=8, choices=CERTAINTY, default='likely')
    journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='bank / cash account')
    match_text = models.CharField('done when a bank line contains', max_length=60, blank=True)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['first_date', 'id']

    def __str__(self):
        return self.name


class CashForecast(models.Model):
    name = models.CharField(max_length=80)
    granularity = models.CharField('periods', max_length=6, choices=(('day', 'Days'), ('week', 'Weeks'), ('month', 'Months')), default='week')
    periods = models.PositiveSmallIntegerField('number of periods', default=13)
    scenario = models.CharField(max_length=8, choices=(('firm', 'Firm only'), ('likely', 'Firm and likely'), ('all', 'Everything (also possible)')), default='likely')
    buffer = models.DecimalField('minimum cash (alert below)', default=0, **MONEY)
    learn_delays = models.BooleanField('customers and suppliers pay as late as they did (last 12 months)', default=True)
    shift_holidays = models.BooleanField('move dates off weekends and public holidays', default=True)
    email_to = models.CharField('e-mail to (comma separated)', max_length=255, blank=True)
    email_every = models.CharField('e-mail', max_length=8, choices=(('', 'Not sent'), ('daily', 'Every day'), ('weekly', 'Every Monday')), blank=True)
    last_sent = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class ForecastSnapshot(models.Model):
    """the forecast as it was made on a day, kept to measure its accuracy against what then happened"""
    forecast = models.ForeignKey(CashForecast, on_delete=models.CASCADE, related_name='snapshots')
    made_on = models.DateField()
    rows = models.JSONField(default=list, blank=True, help_text='[{start, end, receipts, payments, closing}]')

    class Meta:
        ordering = ['-made_on', '-id']



# ------------------------------------------------------------------ v1.83.2.4 multi-currency (#153, #154)
class Currency(models.Model):
    code = models.CharField(max_length=3, unique=True)
    name = models.CharField(max_length=60)
    name_ar = models.CharField('name (Arabic)', max_length=60, blank=True)
    symbol = models.CharField(max_length=6, blank=True)
    decimals = models.PositiveSmallIntegerField(default=2)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class PartnerCurrency(models.Model):
    """the currencies a customer or supplier deals in: the default (Sales, Purchase and Accounting use it), the others allowed, and "currency fixed"
    (no other currency on its documents)"""
    partner = models.OneToOneField(PARTNER, on_delete=models.CASCADE, related_name='ledger_currency')
    currency = models.CharField('default currency', max_length=3)
    allowed = models.CharField('also allowed (USD, EUR …)', max_length=80, blank=True)
    fixed = models.BooleanField('currency fixed', default=False)

    class Meta:
        ordering = ['partner__name']

    def __str__(self):
        return f'{self.partner} {self.currency}'


ESCROW_STATUS = (('draft', 'Draft'), ('waiting', 'Waiting for approval'), ('approved', 'Approved'), ('posted', 'Posted'), ('rejected', 'Rejected'))


class EscrowRelease(models.Model):
    """v1.94.0 (#227) money released from an escrow / trust account to the operating account against a construction milestone
    (the engineer's certificate); approved by another finance manager, then posted as a transfer"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='escrow_releases', verbose_name='escrow account')
    to_journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='to (operating account)')
    date = models.DateField()
    amount = models.DecimalField(**MONEY)
    milestone_pct = models.DecimalField('construction completed %', null=True, blank=True, max_digits=6, decimal_places=2)
    certificate_ref = models.CharField('engineer / regulator certificate', max_length=60, blank=True)
    reason = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=ESCROW_STATUS, default='draft')
    payment = models.ForeignKey('Payment', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='transfer')
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Release {self.pk}'


# ------------------------------------------------------------------ v1.101.2 (#231) bank connections
class BankChannel(models.Model):
    """the bank's host-to-host channel of a bank account (files on the bank's SFTP server), or the Open Finance provider slot"""
    journal = models.ForeignKey(Journal, on_delete=models.CASCADE, related_name='channels', verbose_name='bank account')
    protocol = models.CharField(max_length=10, default='sftp', choices=(('sftp', 'Host-to-host (SFTP)'),
                                                                        ('openfin', 'Open Finance (licensed provider – off until contracted)')))
    host = models.CharField("bank's server", max_length=120, blank=True)
    port = models.PositiveIntegerField(default=22)
    username = models.CharField('user name', max_length=80, blank=True)
    auth = models.CharField('sign-in', max_length=8, default='key', choices=(('key', 'Private key'), ('password', 'Password')))
    secret = models.TextField('password / private key (encrypted)', blank=True, editable=False)
    key_passphrase = models.TextField(blank=True, editable=False)
    host_key = models.CharField("bank's host key fingerprint", max_length=80, blank=True, help_text='SHA256:… – from the bank; checked on every connection')
    out_dir = models.CharField('folder for payment files (to the bank)', max_length=200, blank=True)
    in_dir = models.CharField('folder of statements (from the bank)', max_length=200, blank=True)
    status_dir = models.CharField('folder of payment status files', max_length=200, blank=True)
    statement_format = models.CharField(max_length=10, blank=True, choices=(('', 'Find out'), ('mt940', 'MT940'), ('camt053', 'camt.053 (XML)'), ('csv', 'CSV')))
    payment_layout = models.CharField('payment file layout', max_length=40, blank=True, help_text='Payroll › File layouts (source "Supplier payment run")')
    provider = models.CharField('Open Finance provider', max_length=80, blank=True)
    enabled = models.BooleanField('switched on', default=False)
    last_fetch = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=250, blank=True)
    is_active = models.BooleanField(default=True)   # the record (a channel switched off still shows in the list)

    class Meta:
        ordering = ['journal__code']

    def __str__(self):
        return f'{self.journal} – {self.get_protocol_display()}'


class BankExchange(models.Model):
    """one file sent to or taken from the bank"""
    channel = models.ForeignKey(BankChannel, on_delete=models.CASCADE, related_name='exchanges')
    kind = models.CharField(max_length=10, choices=(('payment', 'Payment file sent'), ('statement', 'Statement received'), ('status', 'Payment status received')))
    file_name = models.CharField(max_length=200)
    size = models.PositiveIntegerField(default=0)
    ok = models.BooleanField(default=True)
    text = models.CharField(max_length=500, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at', '-id']
