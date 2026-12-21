"""v1.33.0 – Shared masters of the ZEO business apps (the Odoo `product` / `res.partner` idea).

CRM uses them today (accounts, products, price books, tax codes, payment terms on quotations and sales orders); the Sales,
Inventory, Purchase and Accounting apps of later releases use the SAME tables, so nothing is re-keyed when they arrive.
Masters are company-wide (no branch): every branch sells the same products to the same accounts.
"""
from django.db import models

EMP = 'EmpManagement.emp_master'
MONEY = dict(max_digits=18, decimal_places=3)   # v1.107.2 (QA 4/16) 3 places: KWD, OMR, BHD (the company's precision rounds it)


TAX_CATEGORIES = (('', '–'), ('S', 'S – standard rate'), ('Z', 'Z – zero rated'), ('E', 'E – exempt'), ('O', 'O – out of scope'))


class UOM(models.Model):
    """Unit of measure. A unit may be a multiple of a base unit (1 box = 12 pcs → base = pcs, factor = 12)."""
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=60)
    category = models.CharField(max_length=10, default='unit', choices=(('unit', 'Units'), ('weight', 'Weight'), ('length', 'Length'), ('area', 'Area'),
                                                                        ('volume', 'Volume'), ('time', 'Time'), ('other', 'Other')))
    base = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='multiples', verbose_name='base unit',
                             help_text='Leave empty for a base unit (pcs, kg, m). A box of 12 pcs: base = pcs, factor = 12')
    factor = models.DecimalField('units of the base unit', max_digits=12, decimal_places=4, default=1)
    unece_code = models.CharField('e-invoice unit code', max_length=3, blank=True, help_text='UN/ECE Rec. 20 code used on e-invoices: C62 pieces, KGM kg, LTR litre, MTR metre, HUR hour, DAY day, MON month')   # v1.44.0
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['category', 'name']
        verbose_name = 'unit of measure'
        verbose_name_plural = 'units of measure'

    def __str__(self):
        return self.name

    def to_base(self, qty):
        return qty * self.factor if self.base_id else qty


class TaxCode(models.Model):
    code = models.CharField(max_length=15, unique=True)
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=8, default='vat', choices=(('vat', 'VAT'), ('gst', 'GST'), ('excise', 'Excise'), ('none', 'No tax')))
    rate = models.DecimalField('rate %', max_digits=6, decimal_places=3, default=0)
    inclusive = models.BooleanField('prices include tax', default=False)
    country = models.CharField(max_length=2, blank=True, help_text='ISO code of the country pack that seeded it; empty = made by the company')
    is_default = models.BooleanField('default for new products', default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['-is_default', 'rate', 'name']

    def __str__(self):
        return f'{self.name} ({self.rate:g}%)' if self.rate else self.name


class PaymentTerm(models.Model):
    code = models.CharField(max_length=15, unique=True)
    name = models.CharField(max_length=80)
    days = models.PositiveSmallIntegerField('due after (days)', default=30)
    kind = models.CharField(max_length=10, default='net', choices=(('net', 'Net days after invoice'), ('advance', 'Advance / before delivery'),
                                                                   ('eom', 'End of month + days'), ('cheques', 'Post-dated cheques')))
    instalments = models.PositiveSmallIntegerField('number of payments', default=1)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    # v1.89.0 (#198) split terms (lines), early-payment discount, the text printed on the documents, where it is used
    use = models.CharField('used for', max_length=8, default='both', choices=(('both', 'Customers and suppliers'), ('sale', 'Customers'), ('purchase', 'Suppliers')))
    discount_pct = models.DecimalField('early-payment discount %', max_digits=5, decimal_places=2, default=0)
    discount_days = models.PositiveSmallIntegerField('discount if paid within (days)', default=0)
    text = models.CharField('printed text', max_length=200, blank=True, help_text='Printed on quotations, orders, invoices and bills; empty = the name')
    text_ar = models.CharField('printed text (Arabic)', max_length=200, blank=True)

    class Meta:
        ordering = ['-is_default', 'days', 'name']

    def __str__(self):
        return self.name


class PaymentTermLine(models.Model):
    """v1.89.0 (#198) one instalment of a split term: e.g. 30 % advance, 40 % on delivery, 30 % 60 days after the invoice"""
    BASIS = (('invoice', 'Invoice / bill date'), ('eom', 'End of the invoice month'), ('delivery', 'Delivery / receipt date'), ('advance', 'Advance (order date)'))
    term = models.ForeignKey(PaymentTerm, on_delete=models.CASCADE, related_name='lines')
    sequence = models.PositiveSmallIntegerField(default=1)
    percent = models.DecimalField('% of the total', max_digits=6, decimal_places=2, default=100)
    basis = models.CharField(max_length=8, choices=BASIS, default='invoice')
    days = models.PositiveSmallIntegerField('days after', default=0)
    label = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['term', 'sequence', 'id']

    def __str__(self):
        return self.label or f'{self.percent:g}% {self.get_basis_display()} + {self.days}'


class ProductCategory(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'product categories'

    def __str__(self):
        return self.name


ITEM_KINDS = (('goods', 'Goods'), ('service', 'Service'), ('bundle', 'Bundle / kit'), ('spare_part', 'Spare part'), ('consumable', 'Consumable'),
              ('asset_model', 'Asset model'), ('charge', 'Charge (rent, fee, utility)'), ('fee', 'Fee / subscription'))   # v1.43.0


class Product(models.Model):
    """The item master (v1.43.0): goods, services, spare parts, consumables, asset models, charges and fees – one list for every app.
    Stock quantities are NOT kept here – the apps keep their own stock per store / location (Asset Management parts, later Inventory)."""
    number = models.CharField(max_length=20, unique=True, blank=True)
    code = models.CharField('SKU / internal code', max_length=40, blank=True)
    name = models.CharField(max_length=150)
    kind = models.CharField(max_length=12, default='goods', choices=ITEM_KINDS)
    category = models.ForeignKey(ProductCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='products')
    uom = models.ForeignKey(UOM, null=True, blank=True, on_delete=models.SET_NULL, verbose_name='unit')
    barcode = models.CharField(max_length=40, blank=True)
    sale_price = models.DecimalField('list price', default=0, **MONEY)
    cost_price = models.DecimalField('cost', default=0, **MONEY)
    tax = models.ForeignKey(TaxCode, null=True, blank=True, on_delete=models.SET_NULL, verbose_name='sales tax')
    track_stock = models.BooleanField('track stock (Inventory app)', default=False)
    min_price = models.DecimalField('minimum selling price', null=True, blank=True, **MONEY, help_text='A quotation line below this needs approval')
    description = models.TextField(blank=True, help_text='Printed on quotations')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # v1.43.0 item master
    arabic_name = models.CharField('name in Arabic', max_length=200, blank=True)
    is_sold = models.BooleanField('can be sold', default=True)
    is_purchased = models.BooleanField('can be purchased', default=True)
    manufacturer = models.CharField(max_length=100, blank=True)
    manufacturer_no = models.CharField('manufacturer part / model no.', max_length=80, blank=True)
    hs_code = models.CharField('HS code (customs)', max_length=20, blank=True)
    country_of_origin = models.CharField(max_length=60, blank=True)
    weight_kg = models.DecimalField('weight (kg)', max_digits=10, decimal_places=3, null=True, blank=True)
    purchase_price = models.DecimalField('last purchase price', null=True, blank=True, **MONEY)
    preferred_supplier = models.ForeignKey('Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='supplied_items')
    supplier_code = models.CharField("supplier's item code", max_length=60, blank=True)
    lead_time_days = models.PositiveSmallIntegerField('lead time (days)', null=True, blank=True)
    min_qty = models.DecimalField('minimum stock', max_digits=12, decimal_places=2, default=0)
    reorder_qty = models.DecimalField('reorder quantity', max_digits=12, decimal_places=2, default=0)
    valuation = models.CharField('stock valuation', max_length=10, default='average', choices=(('average', 'Weighted average'), ('fifo', 'FIFO'), ('standard', 'Standard cost')))
    standard_cost = models.DecimalField(null=True, blank=True, **MONEY)
    income_account = models.CharField('income account', max_length=40, blank=True, help_text='Code in the chart of accounts (Accounting / Odoo / Zoho)')
    expense_account = models.CharField('expense / COGS account', max_length=40, blank=True)
    stock_account = models.CharField('stock / asset account', max_length=40, blank=True)
    tags = models.JSONField(default=list, blank=True)
    used_in = models.JSONField('used in apps', default=list, blank=True)
    apps_text = models.CharField('used in', max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)
    # v1.44.0 accounting-ready: e-invoice tax category, stock value
    tax_category = models.CharField('e-invoice tax category', max_length=1, blank=True, choices=TAX_CATEGORIES,
                                    help_text='S standard rate, Z zero rated, E exempt, O out of scope (empty: from the sales tax)')
    exemption_reason = models.CharField('exemption / zero-rate reason', max_length=150, blank=True, help_text='Printed on e-invoices for Z / E / O items')
    stock_qty = models.DecimalField('in stock', max_digits=14, decimal_places=2, default=0, help_text='Filled by ZEO from the stores of the apps')
    stock_value = models.DecimalField('stock value', default=0, **MONEY)

    class Meta:
        ordering = ['name']
        verbose_name = 'item'

    def __str__(self):
        return f'{self.code} {self.name}'.strip()


class PriceBook(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    currency = models.CharField(max_length=3, default='AED')
    kind = models.CharField(max_length=8, default='fixed', choices=(('fixed', 'Fixed prices per product'), ('markup', '% on the list price')))
    percent = models.DecimalField('% on the list price', max_digits=6, decimal_places=2, default=0, help_text='-10 = 10% below the list price (kind = % on the list price)')
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['-is_default', 'name']

    def __str__(self):
        return self.name

    def price_of(self, product, qty=1):
        """Unit price of the product in this book, or None when the book has no price for it."""
        if self.kind == 'markup':
            return (product.sale_price * (100 + self.percent) / 100).quantize(product.sale_price.__class__('0.01'))
        best = None
        for it in self.items.filter(product=product).order_by('-min_qty'):
            if qty >= it.min_qty:
                best = it.price
                break
        return best


class PriceBookItem(models.Model):
    price_book = models.ForeignKey(PriceBook, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='prices')
    min_qty = models.DecimalField('from quantity', max_digits=12, decimal_places=2, default=1)
    price = models.DecimalField(**MONEY)

    class Meta:
        ordering = ['product__name', 'min_qty']
        unique_together = [('price_book', 'product', 'min_qty')]


ACCOUNT_KINDS = (('customer', 'Customer'), ('prospect', 'Prospect'), ('supplier', 'Supplier'), ('both', 'Customer and supplier'), ('partner', 'Partner / broker'))


class Account(models.Model):
    """A company you deal with (Odoo: res.partner is_company). CRM contacts are the people in it."""
    branch = models.ForeignKey('OrganisationManager.brnch_mstr', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                               help_text='Branch that owns the account; empty = every branch')
    number = models.CharField(max_length=20, unique=True, blank=True)
    name = models.CharField(max_length=150)
    legal_name = models.CharField(max_length=200, blank=True)
    kind = models.CharField(max_length=10, choices=ACCOUNT_KINDS, default='customer')
    industry = models.CharField(max_length=80, blank=True)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='subsidiaries', verbose_name='parent account')
    tax_id = models.CharField('tax registration no. (TRN / GSTIN)', max_length=30, blank=True)
    licence_no = models.CharField('trade licence no.', max_length=40, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    website = models.CharField(max_length=120, blank=True)
    billing_address = models.TextField(blank=True)
    shipping_address = models.TextField(blank=True)
    city = models.CharField(max_length=60, blank=True)
    country = models.CharField(max_length=60, blank=True)
    payment_term = models.ForeignKey(PaymentTerm, null=True, blank=True, on_delete=models.SET_NULL)
    price_book = models.ForeignKey(PriceBook, null=True, blank=True, on_delete=models.SET_NULL)
    currency = models.CharField(max_length=3, blank=True)
    credit_limit = models.DecimalField(null=True, blank=True, **MONEY)
    owner = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='account manager')
    tags = models.JSONField(default=list, blank=True, help_text='e.g. VIP, Government, Reseller')
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    partner = models.ForeignKey('Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='crm_accounts',
                                verbose_name='business partner')   # v1.41.0: the CRM part of a company partner

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


# ====================================================================== v1.41.0 business partners (Odoo res.partner / SAP BP)
from django.conf import settings as _settings
from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, SequenceBase

USER = _settings.AUTH_USER_MODEL

MASTER_ROLES = (
    ('mst_manager', 'Masters manager – edits business partners, merges duplicates'),
    ('mst_viewer', 'Business partners viewer (read only)'),
)

# roles a partner can have – any app may add one (customer / supplier like Odoo's ranks, plus the industry roles)
PARTNER_ROLES = (
    ('customer', 'Customer'), ('prospect', 'Prospect'), ('supplier', 'Supplier / vendor'), ('tenant', 'Tenant'), ('buyer', 'Buyer'),
    ('owner', 'Owner / landlord'), ('broker', 'Broker / agent'), ('contractor', 'Contractor'), ('student', 'Student'),
    ('guardian', 'Guardian'), ('patient', 'Patient'), ('insurer', 'Insurer'), ('employee', 'Employee'), ('other', 'Other'),
)
PARTNER_KINDS = (('individual', 'Individual'), ('company', 'Company'))
CONTACT_TYPES = (('contact', 'Contact'), ('invoice', 'Invoice address'), ('delivery', 'Delivery address'), ('other', 'Other address'))


PRINT_LAYOUTS = (('', "The company's template"), ('professional', 'Professional'), ('modern', 'Modern'), ('classic', 'Classic'), ('minimal', 'Minimal'),
                 ('spreadsheet', 'Spreadsheet'), ('elegant', 'Elegant'), ('bilingual', 'Bilingual (English / Arabic)'),
                 ('compact', 'Compact (smaller type, fewer pages)'),
                 ('standard', 'Previous standard layout'), ('formal', 'Previous formal layout (English and Arabic)'))   # v1.95.0 (#238); v1.101.3 the print templates
COMPANY_TEMPLATES = tuple(x for x in PRINT_LAYOUTS if x[0])


class MasterSettings(AppSettingsBase):
    """Settings of the shared masters. Masters are always on (no activation): they exist under every business app."""
    duplicate_check = models.BooleanField('warn about possible duplicates on save', default=True)
    # v1.44.0 credit control
    credit_control = models.CharField('credit control', max_length=5, default='warn', choices=(('off', 'Off'), ('warn', 'Warn – the user may go on'), ('block', 'Block – a manager may go on')),
                                      help_text='Checked when a lease, sales order, AMC contract or bill is made for a customer over its credit limit or with overdue invoices')
    credit_overdue_days = models.PositiveSmallIntegerField('overdue days that stop new business', null=True, blank=True,
                                                           help_text='E.g. 60: an invoice more than 60 days overdue counts like an exceeded credit limit. Empty = not checked')
    lock_shared = models.BooleanField('only managers change a partner used by several apps', default=True,
                                      help_text='Names, phones, e-mails, IDs and tax numbers of a partner used in more than one app are changed by '
                                                'a Masters manager or the manager of an app; other users see them read-only.')
    # v1.101.3 the print templates of every printed document (a customer / supplier may have its own; any can be chosen when printing)
    print_template = models.CharField('print template', max_length=12, default='professional', choices=COMPANY_TEMPLATES,
                                      help_text='The design of quotations, orders, invoices, vouchers and every other printed document.')
    print_colour = models.CharField('print accent colour', max_length=7, blank=True,
                                    help_text='Your brand colour for the printed documents, e.g. #0f8b8d. Empty: the colour of the template.')
    print_bank = models.BooleanField('show the bank details on invoices and quotations', default=True)
    print_words = models.BooleanField('show the amount in words', default=True)

    class Meta:
        permissions = [(k, f'Masters role: {v}') for k, v in MASTER_ROLES]
        verbose_name = 'Masters settings'

    @classmethod
    def get(cls):
        from django.utils import timezone
        s = cls.objects.order_by('id').first() or cls.objects.create()
        if not s.activated_at:   # always on
            s.activated_at = timezone.now()
            s.save(update_fields=['activated_at'])
        return s


class MasterSequence(SequenceBase):
    pass


class MasterEvent(EventBase):
    pass


class MasterFile(FileBase):
    pass


BUYER_ID_TYPES = (('', '–'), ('CRN', 'Commercial registration'), ('MOM', 'MOMRAH licence'), ('MLS', 'MHRSD licence'), ('700', '700 number'),
                  ('SAG', 'MISA licence'), ('NAT', 'National ID'), ('GCC', 'GCC ID'), ('IQA', 'Iqama'), ('PAS', 'Passport'), ('OTH', 'Other ID'))



PRINT_LANGS = (('', 'The reader\'s language'), ('en', 'English'), ('ar', 'Arabic'), ('both', 'English and Arabic'))
MAIL_DOCS = (('sales_quote', 'Sales quotation'), ('sales_order', 'Sales order'), ('sales_invoice', 'Sales invoice'), ('sales_credit', 'Credit note'),
             ('pur_rfq', 'Request for quotation'), ('pur_order', 'Purchase order'), ('pur_return', 'Purchase return / debit note'))   # v1.95.0 (#239)


class Partner(models.Model):
    """One person or company the business deals with – customer, supplier, tenant, owner, student… (roles).
    The master keeps what every app and Accounting need to recognise, contact, invoice and pay the party; each app keeps its own
    details in its own record linked here (CRM contact / account, Property tenant / owner / broker / vendor, …)."""
    number = models.CharField(max_length=20, unique=True, blank=True)
    kind = models.CharField('individual / company', max_length=10, choices=PARTNER_KINDS, default='individual')
    name = models.CharField('display name', max_length=200)
    first_name = models.CharField(max_length=80, blank=True)
    middle_name = models.CharField(max_length=80, blank=True)
    last_name = models.CharField(max_length=80, blank=True)
    arabic_name = models.CharField('name in Arabic', max_length=200, blank=True)
    legal_name = models.CharField('legal name', max_length=200, blank=True)
    company_name = models.CharField('company (text)', max_length=200, blank=True, help_text='Company of an individual without a company record')
    # Odoo: parent_id + type – a person (or address) of a company
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children', verbose_name='company',
                               limit_choices_to={'kind': 'company'})
    contact_type = models.CharField('type', max_length=10, choices=CONTACT_TYPES, default='contact')
    job_title = models.CharField(max_length=80, blank=True)
    # individual
    gender = models.CharField(max_length=6, blank=True, choices=(('', '–'), ('male', 'Male'), ('female', 'Female')))
    date_of_birth = models.DateField(null=True, blank=True)
    nationality = models.CharField(max_length=60, blank=True)
    id_type = models.CharField('ID type', max_length=30, blank=True, help_text='Emirates ID, passport, Civil ID, QID, Iqama, Aadhaar… (country pack)')
    id_number = models.CharField('ID number', max_length=60, blank=True)
    id_expiry = models.DateField('ID expiry', null=True, blank=True)
    # company
    tax_id = models.CharField('tax registration no. (TRN / VAT / GSTIN)', max_length=40, blank=True)
    licence_no = models.CharField('trade licence no.', max_length=60, blank=True)
    licence_expiry = models.DateField('trade licence expiry', null=True, blank=True)
    registration_authority = models.CharField(max_length=100, blank=True)
    # contact
    mobile = models.CharField(max_length=30, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    other_phones = models.JSONField(default=list, blank=True, help_text='[{"label": "Home", "number": "+971…"}]')
    website = models.CharField(max_length=150, blank=True)
    address = models.TextField('main address', blank=True)
    city = models.CharField(max_length=80, blank=True)
    country = models.CharField(max_length=60, blank=True)
    addresses = models.JSONField('other addresses', default=list, blank=True, help_text='[{"label": "Site", "address": "…", "country": "AE"}]')
    gln = models.CharField('GLN', max_length=13, blank=True, help_text='v1.101.2: Global Location Number (GS1) – pharmacies, hospitals, distributors (track and trace)')
    preferred_language = models.CharField(max_length=5, blank=True, choices=(('', '–'), ('en', 'English'), ('ar', 'Arabic'), ('hi', 'Hindi'), ('ur', 'Urdu'),
                                                                            ('ml', 'Malayalam'), ('tl', 'Filipino'), ('fr', 'French'), ('ru', 'Russian')))
    preferred_channel = models.CharField(max_length=10, blank=True, choices=(('', '–'), ('email', 'E-mail'), ('sms', 'SMS'), ('whatsapp', 'WhatsApp'),
                                                                            ('portal', 'Portal'), ('phone', 'Phone call')))
    # v1.95.0 (#238) how documents to this customer / supplier are printed (quotations, orders, invoices, RFQs, purchase orders)
    print_layout = models.CharField('print template', max_length=12, blank=True, choices=PRINT_LAYOUTS)   # v1.101.3 the print templates
    print_language = models.CharField('print language', max_length=4, blank=True, choices=PRINT_LANGS)
    # roles and status
    roles = models.JSONField('other roles', default=list, blank=True, help_text='Roles chosen here, e.g. a supplier with no app record yet. The apps add theirs (tenant, customer, owner…) from their own records.')
    roles_text = models.CharField('roles', max_length=200, blank=True)
    apps_text = models.CharField('used in', max_length=200, blank=True)
    status = models.CharField(max_length=10, default='active', choices=(('active', 'Active'), ('blocked', 'Blocked'), ('archived', 'Archived')),
                              help_text='Blocked: no new business in any app')
    blocked_reason = models.CharField(max_length=200, blank=True)
    tags = models.JSONField(default=list, blank=True)
    # commercial (company or individual customer / supplier)
    payment_term = models.ForeignKey(PaymentTerm, null=True, blank=True, on_delete=models.SET_NULL, verbose_name='customer payment term')
    supplier_term = models.ForeignKey(PaymentTerm, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='supplier payment term',
                                      help_text='Empty = the customer payment term')   # v1.89.0 (#198)
    price_book = models.ForeignKey(PriceBook, null=True, blank=True, on_delete=models.SET_NULL)
    currency = models.CharField(max_length=3, blank=True)
    credit_limit = models.DecimalField(null=True, blank=True, **MONEY)
    # v1.44.0 credit control and balances (filled by ZEO from the apps' invoices, receipts and bills)
    credit_hold = models.BooleanField('on credit hold', default=False, help_text='No new business on credit until a manager releases it')
    credit_hold_reason = models.CharField(max_length=200, blank=True)
    # v1.89.0 (#197) grace days after the due date, a temporary limit until a date, the review date of the limit
    credit_grace_days = models.PositiveSmallIntegerField('grace days after the due date', null=True, blank=True,
                                                         help_text='Overdue more than this stops new business on credit; empty = the Sales set-up')
    temp_credit_limit = models.DecimalField('temporary credit limit', null=True, blank=True, **MONEY)
    temp_limit_until = models.DateField('temporary limit until', null=True, blank=True)
    credit_review_date = models.DateField('credit review date', null=True, blank=True)
    balance_receivable = models.DecimalField('receivable', default=0, **MONEY)
    balance_payable = models.DecimalField('payable', default=0, **MONEY)
    balance_overdue = models.DecimalField('overdue', default=0, **MONEY)
    balance_at = models.DateTimeField('balances worked out at', null=True, blank=True)
    # v1.44.0 e-invoicing (ZATCA / UAE PINT AE / Oman Fawtara / India GST) – structured address and ids
    street = models.CharField(max_length=150, blank=True)
    building_no = models.CharField('building no.', max_length=10, blank=True)
    additional_no = models.CharField('additional no.', max_length=10, blank=True, help_text='Saudi national address')
    district = models.CharField('district / area', max_length=80, blank=True)
    postal_code = models.CharField(max_length=12, blank=True)
    state = models.CharField('emirate / state / province', max_length=60, blank=True, help_text='India: the GST state code (e.g. 32 Kerala)')
    country_code = models.CharField('country code', max_length=2, blank=True, help_text='ISO code: AE, SA, OM, QA, KW, IN…')
    einvoice_channel = models.CharField('e-invoices sent by', max_length=7, blank=True, choices=(('', '–'), ('email', 'E-mail (PDF)'), ('peppol', 'Peppol / e-invoicing network'),
                                                                                         ('portal', 'Customer portal'), ('none', 'Not sent')))
    einvoice_id = models.CharField('e-invoice address (endpoint id)', max_length=60, blank=True, help_text='Peppol participant id, usually the tax number (UAE / Oman)')
    einvoice_scheme = models.CharField('endpoint scheme', max_length=10, blank=True, help_text='Peppol scheme id of the endpoint, e.g. 0235 (UAE TIN), 0088 (GLN)')
    buyer_id_type = models.CharField('other buyer id type', max_length=4, blank=True, choices=BUYER_ID_TYPES, help_text='Saudi e-invoices: needed when the buyer has no VAT number')
    buyer_id = models.CharField('other buyer id', max_length=40, blank=True)
    # links
    portal_user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='employee (when also an employee)')
    accounting_ref = models.CharField('accounting partner id', max_length=60, blank=True, help_text='Id of this partner in Odoo / Zoho / the ZEO Accounting app')
    external_ids = models.JSONField(default=dict, blank=True)
    merged_into = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    consent = models.BooleanField('consent to keep personal data', default=False)
    consent_on = models.DateField(null=True, blank=True)
    retain_until = models.DateField('keep data until', null=True, blank=True)
    notes = models.TextField(blank=True)
    used_in = models.JSONField('used in apps', default=list, blank=True, help_text='Filled by ZEO: the app records of this partner')
    search_keys = models.CharField(max_length=400, blank=True, db_index=True, help_text='Normalised phone / e-mail / ID / tax no. for the duplicate check')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'business partner'
        verbose_name_plural = 'business partners'

    def __str__(self):
        return self.name

    @property
    def commercial_partner(self):
        """Odoo commercial_partner_id: invoices, balances and the credit limit roll up to the company."""
        return self.parent if (self.parent_id and self.parent.kind == 'company') else self


class PartnerBank(models.Model):
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE, related_name='banks')
    bank = models.CharField(max_length=120)
    account_name = models.CharField('account holder', max_length=150, blank=True)
    account_no = models.CharField('account no.', max_length=40, blank=True)
    iban = models.CharField('IBAN', max_length=34, blank=True)
    swift = models.CharField('SWIFT / BIC', max_length=11, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    is_default = models.BooleanField(default=False)

    class Meta:
        ordering = ['-is_default', 'bank']
        verbose_name = 'bank account'

    def __str__(self):
        return f'{self.bank} {self.iban or self.account_no}'.strip()


EMIRATES = (('', '–'), ('AZ', 'Abu Dhabi'), ('DU', 'Dubai'), ('SH', 'Sharjah'), ('AJ', 'Ajman'), ('UQ', 'Umm Al Quwain'), ('RK', 'Ras Al Khaimah'),
            ('FU', 'Fujairah'))


class PartnerAddress(models.Model):
    """v1.89.0 (#196) a saved address of a partner: invoice (Bill to), delivery (Ship to) or a site – with its contact and TRN.
    Documents copy the address when they are issued: a later change here never changes an issued invoice."""
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE, related_name='saved_addresses')
    kind = models.CharField(max_length=10, default='delivery', choices=(('invoice', 'Invoice address (Bill to)'), ('delivery', 'Delivery address (Ship to)'),
                                                                       ('site', 'Site / project'), ('other', 'Other')))
    label = models.CharField('name of the address', max_length=80, blank=True, help_text='e.g. Head office, Warehouse JAFZA, Site – Marina tower')
    company_name = models.CharField('company / addressee', max_length=200, blank=True, help_text='Empty = the partner')
    contact_name = models.CharField('contact', max_length=120, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    street = models.CharField('street / building', max_length=200, blank=True)
    address = models.TextField('address', blank=True)
    city = models.CharField(max_length=80, blank=True)
    emirate = models.CharField('emirate', max_length=2, blank=True, choices=EMIRATES)
    country = models.CharField('country code', max_length=2, blank=True, default='AE')
    po_box = models.CharField('P.O. box', max_length=20, blank=True)
    tax_id = models.CharField('TRN', max_length=40, blank=True, help_text='Empty = the partner\'s TRN')
    is_default_invoice = models.BooleanField('default invoice address', default=False)
    is_default_delivery = models.BooleanField('default delivery address', default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['partner', '-is_default_invoice', '-is_default_delivery', 'label', 'id']
        verbose_name_plural = 'partner addresses'

    def __str__(self):
        return f'{self.label or self.get_kind_display()} – {self.city or self.street or self.address[:40]}'.strip(' –')

    def lines(self):
        em = dict(EMIRATES).get(self.emirate, '') if self.emirate else ''
        out = [self.street, self.address, ', '.join(x for x in (self.city, em) if x),
               ('P.O. Box ' + self.po_box) if self.po_box else '', self.country if self.country and self.country != 'AE' else '']
        return [x.strip() for x in out if x and x.strip()]


class DuplicatePair(models.Model):
    """Two partners that look like the same person / company. A person decides: merge, or not a duplicate."""
    number = models.CharField(max_length=20, unique=True, blank=True)
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE, related_name='+', verbose_name='partner')
    other = models.ForeignKey(Partner, on_delete=models.CASCADE, related_name='+', verbose_name='looks like')
    reason = models.CharField(max_length=120, blank=True)
    score = models.PositiveSmallIntegerField(default=0, help_text='100 = same ID / tax no.; 60 = same e-mail or mobile')
    status = models.CharField(max_length=10, default='open', choices=(('open', 'To review'), ('merged', 'Merged'), ('dismissed', 'Not a duplicate')))
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['status', '-score', '-id']
        verbose_name = 'possible duplicate'
        unique_together = [('partner', 'other')]



# ====================================================================== v1.67.4 (masters) shared stores and locations
LOCATION_KINDS = (('site', 'Site'), ('building', 'Building'), ('floor', 'Floor'), ('room', 'Room / area'), ('store', 'Store / warehouse'),
                  ('vehicle', 'Vehicle'), ('external', 'External / customer site'))   # v1.67.4 (masters) same kinds as Asset Management


class Location(models.Model):
    """v1.67.4 (masters) – one list of the company's places: sites, buildings, rooms and stores (warehouses).

    Asset Management locations / stores are its first users, Maintenance locations the second; the Inventory app (1.77) keeps
    its stock per store on these same records. The apps keep their own record (floor plan, custodian, Property unit…) linked
    here by `shared_location`; name, kind, parent, branch, address and active are kept in step."""
    number = models.CharField(max_length=20, unique=True, blank=True)
    code = models.CharField(max_length=30, blank=True, help_text='Code of the first app record (the apps keep their own codes)')
    name = models.CharField(max_length=150)
    kind = models.CharField(max_length=10, choices=LOCATION_KINDS, default='room')
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children', verbose_name='inside')
    branch = models.ForeignKey('OrganisationManager.brnch_mstr', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    address = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    used_in = models.JSONField('used in apps', default=list, blank=True)
    apps_text = models.CharField('used in', max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'store / location'
        verbose_name_plural = 'stores and locations'

    def __str__(self):
        return f'{self.code or self.number} {self.name}'.strip()

    @property
    def is_store(self):
        return self.kind == 'store'

    def path(self):
        names, x, guard = [], self, 0
        while x is not None and guard < 12:
            names.append(x.name)
            x, guard = x.parent, guard + 1
        return ' › '.join(reversed(names))


class MailTemplate(models.Model):
    """v1.95.0 (#239) the e-mail a document goes out with: subject and text with {placeholders}, its language, the PDF attached"""
    doc_type = models.CharField('document', max_length=14, choices=MAIL_DOCS)
    name = models.CharField(max_length=80)
    language = models.CharField(max_length=2, default='en', choices=(('en', 'English'), ('ar', 'Arabic')))
    subject = models.CharField(max_length=200, help_text='e.g. Quotation {number} from {company}')
    body = models.TextField(help_text='Placeholders: {number} {date} {partner} {contact} {total} {currency} {due_date} {reference} {company} {user}')
    attach_pdf = models.BooleanField('attach the document (PDF)', default=True)
    cc = models.CharField('copy to (cc)', max_length=200, blank=True)
    is_default = models.BooleanField('default for the document', default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['doc_type', 'language', 'name']

    def __str__(self):
        return f'{self.name} ({self.get_language_display()})'


class PortalUpload(models.Model):
    """v1.96.0 (#241) an invoice a supplier sent through the supplier portal: entered by accounts payable as the bill of the order"""
    partner = models.ForeignKey(Partner, on_delete=models.CASCADE, related_name='portal_uploads', verbose_name='supplier')
    order_number = models.CharField('purchase order', max_length=30)
    reference = models.CharField("supplier's invoice no.", max_length=60)
    date = models.DateField('invoice date')
    amount = models.DecimalField('total with VAT', max_digits=18, decimal_places=3, default=0)
    file = models.FileField(upload_to='portal_invoices/%Y/%m/', null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=(('new', 'New'), ('entered', 'Bill entered'), ('rejected', 'Rejected')), default='new')
    answer = models.CharField('our answer', max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.reference} ({self.partner})'


# ------------------------------------------------------------------ v1.101.3 proposal designs (quotations and estimates in pages)
PROPOSAL_INDUSTRIES = (('general', 'Any business'), ('trading', 'Trading and distribution'), ('furniture', 'Furniture and interiors'),
                       ('construction', 'Construction and fit-out'), ('mep', 'MEP and engineering services'), ('it', 'IT and software services'),
                       ('manufacturing', 'Manufacturing'), ('facility', 'Facility management and maintenance'), ('events', 'Events and exhibitions'),
                       ('hospitality', 'Hospitality and catering'), ('healthcare', 'Healthcare and medical supplies'), ('logistics', 'Logistics and freight'),
                       ('consulting', 'Professional services and consulting'))
PROPOSAL_STYLES = (('short', 'Short quote'), ('classic', 'Classic proposal'), ('visual', 'Visual brochure'), ('technical', 'Detailed technical'),
                   ('premium', 'Premium'))
PROPOSAL_USE = (('quotation', 'Sales quotations'), ('estimate', 'Job Costing estimates'), ('both', 'Quotations and estimates'))
PROPOSAL_FONTS = (('sans', 'Modern (sans-serif)'), ('serif', 'Classic (serif)'))
SECTION_KINDS = (('cover', 'Cover page'), ('letter', 'Covering letter'), ('text', 'Text page – about us, scope, approach …'),
                 ('materials', 'Materials / pictures with captions'), ('items', 'The priced lines (quotation or estimate)'),
                 ('timeline', 'Programme in weeks'), ('terms', 'Terms – numbered clauses'), ('clients', 'Clients and projects'),
                 ('closing', 'Closing page – next steps, contact, acceptance'), ('upload', 'A page designed elsewhere (attach the picture)'))


class ProposalDesign(models.Model):
    """A quotation / estimate made of pages – cover, letter, about us, the priced lines, terms, clients, closing – in the company's colours."""
    name = models.CharField(max_length=120)
    industry = models.CharField(max_length=14, choices=PROPOSAL_INDUSTRIES, default='general')
    style = models.CharField(max_length=10, choices=PROPOSAL_STYLES, blank=True)
    use_for = models.CharField('used for', max_length=10, choices=PROPOSAL_USE, default='both')
    description = models.CharField(max_length=255, blank=True)
    primary_colour = models.CharField('main colour', max_length=7, default='#16324f', help_text='Headings, the total, the cover band, e.g. #16324f')
    accent_colour = models.CharField('accent colour', max_length=7, default='#0f8b8d', help_text='Small headings, lines and figures')
    paper_colour = models.CharField('cover background', max_length=7, default='#f4f1ec')
    font = models.CharField('text font', max_length=5, choices=PROPOSAL_FONTS, default='sans')
    heading_font = models.CharField('heading font', max_length=5, choices=PROPOSAL_FONTS, default='sans')
    is_default = models.BooleanField('the default design', default=False, help_text='Used when a quotation / estimate has no design chosen')
    is_active = models.BooleanField('active', default=True)
    library_key = models.CharField('sample', max_length=40, blank=True, db_index=True, help_text='The sample this design was made from')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['industry', 'name']
        verbose_name = 'Proposal design'

    def __str__(self):
        return self.name


class ProposalSection(models.Model):
    """One page (or part) of a proposal design, in order. The text uses a few simple marks – see the help of the field."""
    design = models.ForeignKey(ProposalDesign, on_delete=models.CASCADE, related_name='sections')
    sequence = models.PositiveIntegerField('order', default=10)
    kind = models.CharField('section', max_length=10, choices=SECTION_KINDS, default='text')
    variable = models.BooleanField('typed on each quotation', default=False,
                                   help_text='On: each quotation / estimate gets its own copy of this text to change (Prepare proposal pages). '
                                             'Off: the same text on every proposal.')
    title = models.CharField(max_length=200, blank=True)
    eyebrow = models.CharField('small heading', max_length=80, blank=True)
    text = models.TextField(blank=True, help_text=(
        'Fields (or use the "Insert a field" button): {customer} {contact} {customer_address} {customer_trn} {customer_phone} {customer_email} {project} '
        '{quote_number} {reference} {date} {valid_until} {total} {salesperson} {company} {company_phone} {company_email} {company_website}. '
        'Marks: an empty line starts a paragraph · "- " a bullet · "> " the lead sentence · "* 18 :: years in the UAE" a key figure · '
        '"## Title :: text" a card · "Title :: text" a clause (terms) · "Name :: note :: picture" a material · "#2b2622 Espresso" a colour · '
        '"Phase :: 1 :: 4" a programme bar (start week, weeks) · "W4 :: text" a milestone · "Project | Client | Scope | Year | Value" a project · '
        '"1. Step :: text" a next step · "To: …" / "Sign: …" letter lines · "Accept: …" the acceptance text · "Contact: name | role | phone | e-mail" · '
        '"Overlay: text :: x mm :: y mm :: size" text written on an uploaded page.'))
    image_name = models.CharField('picture', max_length=255, blank=True,
                                  help_text='The name of a picture attached to this section (empty: the first one attached), or a sample picture')
    options = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['design', 'sequence', 'id']
        verbose_name = 'Proposal section'

    def __str__(self):
        return f'{self.get_kind_display()} – {self.title}' if self.title else self.get_kind_display()


class ProposalPageBase(models.Model):
    """The text of a "typed on each quotation" section for one quotation / estimate"""
    section = models.ForeignKey(ProposalSection, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    sequence = models.PositiveIntegerField('order', default=10)
    title = models.CharField(max_length=200, blank=True)
    text = models.TextField(blank=True, help_text='The same marks and placeholders as the design (bullets "- ", key figures "* ", …).')

    class Meta:
        abstract = True
        ordering = ['sequence', 'id']

    def __str__(self):
        return self.title or 'Page'


# ------------------------------------------------------------------ v1.105.4 data export (the company's history to files, like Zoho's "Export data")
EXPORT_FORMATS = (('xlsx', 'Excel workbooks (.xlsx)'), ('csv', 'CSV files (.csv, UTF-8)'))
EXPORT_AREAS = (('all', 'Everything'), ('accounting', 'Accounting, customers, suppliers and items'), ('sales', 'Sales, purchases, CRM and POS'),
                ('stock', 'Inventory and manufacturing'), ('hr', 'HR, payroll, leave and attendance'), ('projects', 'Projects, job costing and property'),
                ('operations', 'HSE, maintenance, assets and garage'))
EXPORT_STATUS = (('draft', 'Not made yet'), ('queued', 'Waiting to start'), ('running', 'Being made'), ('done', 'Ready'), ('failed', 'Stopped'))


class DataExport(models.Model):
    """One export of the company's data for a period: every record of the chosen area from a date to a date (masters in full),
    as Excel workbooks or CSV files in one .zip – and accounting sheets laid out for import into other software."""
    number = models.CharField(max_length=20, unique=True, blank=True)
    title = models.CharField('name', max_length=120, blank=True, help_text='Your name for this export, e.g. "Year 2025 for the auditor"')
    date_from = models.DateField('from', help_text='Transactions dated from this day. Masters (customers, suppliers, items, employees, accounts) come in full.')
    date_to = models.DateField('to', null=True, blank=True, help_text='Empty = up to today.')
    area = models.CharField('what to export', max_length=12, choices=EXPORT_AREAS, default='all')
    fmt = models.CharField('file type', max_length=4, choices=EXPORT_FORMATS, default='xlsx')
    import_sheets = models.BooleanField('import-ready accounting sheets', default=True,
                                        help_text='Chart of accounts, contacts, items, opening balances, journals, invoices, bills and payments in the layout other software imports.')
    all_data = models.BooleanField('all records, app by app', default=True, help_text='Every table of the chosen area, with readable names next to the IDs.')
    audit_logs = models.BooleanField('audit history and logs', default=False, help_text='Who changed what and when, for the period.')
    files = models.BooleanField('attached files', default=False, help_text='The documents attached to records, in a "files" folder.')
    status = models.CharField(max_length=10, choices=EXPORT_STATUS, default='draft')
    progress = models.CharField(max_length=300, blank=True)
    table_count = models.PositiveIntegerField('tables', default=0)
    rows = models.PositiveIntegerField(default=0)
    size = models.BigIntegerField('file size (bytes)', default=0)
    message = models.TextField(blank=True)
    manifest = models.JSONField(default=dict, blank=True)
    made_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    beat = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.number or f'Export {self.pk}'
