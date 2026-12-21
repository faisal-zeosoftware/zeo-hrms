"""ZEO POS (v1.94.0 – v1.97.0) – point of sale for retail, food and beverage and service counters on the shared masters of ZEO
(items, customers, prices, VAT codes), with stock in Inventory, the summarised shift journals in Accounting, credit control and
commission in Sales and Payroll, and cashier shifts in HR.

Phase 1 (v1.94.0) retail core: stores, registers, payment methods, cashiers with PINs, shifts with float, paid in / out, safe drops,
X and Z reports, blind close and the cash count by notes and coins; selling, returns, exchanges, parked bills, layaway, customer orders;
UAE VAT (prices with VAT, simplified and full tax invoice, credit notes); five layouts and five themes; light offline (PWA + IndexedDB).
Phase 2 (v1.95.0) the offline register and the store hub: device keys, sync batches, standalone mode, offline limits.
Phase 3 (v1.96.0) food and beverage: floors and tables, modifiers, combos, kitchen stations and tickets, recipes, service charge.
Phase 4 (v1.97.0) growth: promotions, loyalty, store groups, franchise royalty, provider adapters."""
import hashlib
from decimal import Decimal
import secrets

from django.conf import settings
from django.db import models

from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, SequenceBase

USER = settings.AUTH_USER_MODEL
BRANCH = 'OrganisationManager.brnch_mstr'
PARTNER = 'ZeoMasters.Partner'
PRODUCT = 'ZeoMasters.Product'
EMP = 'EmpManagement.emp_master'
MONEY = dict(max_digits=18, decimal_places=3)
QTY = dict(max_digits=16, decimal_places=4)

ROLES = (('pos_manager', 'Store manager – set-up, approvals, Z report, posting'),
         ('pos_supervisor', 'Supervisor – approvals at the till, returns, cash'),
         ('pos_cashier', 'Cashier – sell, take payments, own shift'),
         ('pos_viewer', 'POS viewer (reports, read only)'))

LAYOUTS = (('standard', 'Standard – grid and bill'), ('lane', 'A – Supermarket lane'), ('tables', 'B – Restaurant tables'),
           ('catalogue', 'C – Boutique catalogue'), ('arabic', 'D – Arabic (right to left)'), ('mobile', 'E – Mobile handheld'),
           ('kiosk', 'K – Self-checkout kiosk'))   # v1.98.0
THEMES = (('daylight', 'Daylight – white, blue'), ('night', 'Night – dark, amber'), ('souq', 'Souq – sand, teal, saffron'),
          ('express', 'Express – black and white, large'), ('fresh', 'Fresh – light green, rounded'))
EMIRATES = (('AZ', 'Abu Dhabi'), ('DU', 'Dubai'), ('SH', 'Sharjah'), ('AJ', 'Ajman'), ('UQ', 'Umm Al Quwain'), ('RK', 'Ras Al Khaimah'), ('FU', 'Fujairah'))
STORE_MODES = (('single', 'Single register (offline register)'), ('hub', 'Store hub on the shop network'), ('cloud', 'Cloud only (online)'))
PAY_KINDS = (('cash', 'Cash'), ('card', 'Card terminal'), ('foreign', 'Foreign cash'), ('giftcard', 'Gift card'), ('credit', 'On account (credit sale)'),
             ('storecredit', 'Store credit'), ('points', 'Loyalty points'), ('bnpl', 'Buy now, pay later (Tabby / Tamara)'), ('link', 'Payment link / QR'),
             ('staff', 'Staff meal / staff account'), ('other', 'Other'))
CASHIER_ROLES = (('cashier', 'Cashier'), ('supervisor', 'Supervisor'), ('manager', 'Manager'))
REASON_KINDS = (('discount', 'Discount'), ('price', 'Price change'), ('return', 'Return'), ('void', 'Void'), ('paid_in', 'Paid in'),
                ('paid_out', 'Paid out'), ('no_sale', 'Drawer opened (no sale)'), ('wastage', 'Wastage'), ('comp', 'Complimentary'))
SHIFT_STATUS = (('open', 'Open'), ('closed', 'Closed – counted'), ('posted', 'Posted to Accounting'))
MOVE_KINDS = (('in', 'Paid in'), ('out', 'Paid out'), ('drop', 'Safe drop'), ('deposit', 'Bank deposit'), ('float', 'Opening float'),
              ('collect', 'Customer payment of invoices'))   # v1.98.0 cash taken for the customer's invoices (posted by Accounting at once)
SALE_KINDS = (('sale', 'Sale'), ('return', 'Return'))
SALE_STATUS = (('parked', 'Parked'), ('layaway', 'Layaway'), ('order', 'Customer order'), ('done', 'Done'), ('void', 'Voided'))
ORDER_KINDS = (('', '–'), ('deliver', 'Deliver later'), ('ship', 'Ship from the warehouse'), ('collect', 'Click and collect'))
INVOICE_TYPES = (('simplified', 'Simplified tax invoice'), ('full', 'Tax invoice'))
SERVICE = (('', 'Retail'), ('dine_in', 'Dine-in'), ('takeaway', 'Takeaway'), ('delivery', 'Delivery'), ('drive', 'Drive-through'))


class POSSettings(AppSettingsBase):
    currency = models.CharField(max_length=3, default='AED')
    walkin_customer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='walk-in customer',
                                        help_text='The customer of the summarised shift invoice (made by ZEO when empty)')
    prices_include_vat = models.BooleanField('shelf prices include VAT', default=True)
    receipt_language = models.CharField(max_length=4, default='both', choices=(('en', 'English'), ('ar', 'Arabic'), ('both', 'English and Arabic')))
    receipt_footer = models.CharField(max_length=200, blank=True, default='Thank you for shopping with us')
    receipt_footer_ar = models.CharField('receipt footer (Arabic)', max_length=200, blank=True, default='شكراً لتسوقكم معنا')
    full_invoice_above = models.DecimalField('full tax invoice for a VAT-registered customer above', default=10000, **MONEY,
                                             help_text='FTA: a simplified tax invoice is allowed up to AED 10,000 for a registered customer, and at any value for others')
    return_days = models.PositiveSmallIntegerField('returns accepted within (days)', default=30)
    # v1.98.0 LS Central / Foodics settings
    quick_cash = models.JSONField('quick cash buttons', default=list, blank=True, help_text='e.g. [50, 100, 200, 500] – the till adds "exact"')
    tip_percents = models.JSONField('tip % buttons', default=list, blank=True, help_text='e.g. [10, 15, 20]')
    idle_minutes = models.PositiveSmallIntegerField('sign the cashier out after idle (minutes, 0: never)', default=0)
    order_tags = models.JSONField('order tags', default=list, blank=True, help_text='e.g. ["VIP", "Birthday", "Staff"]')
    tag_required = models.BooleanField('an order tag is required', default=False)
    discount_needs_customer = models.BooleanField('a discount needs the customer', default=False)
    void_needs_customer = models.BooleanField('a void needs the customer', default=False)
    dinein_needs_table = models.BooleanField('dine-in needs the table and the guests', default=True)
    kitchen_after_payment = models.BooleanField('quick service: to the kitchen after full payment', default=False)
    salesperson_required = models.BooleanField('salesperson required on each sale', default=False)
    drawer_limit = models.DecimalField('cash in the drawer above which the till asks for a safe drop (0: off)', default=0, **MONEY)
    day_starts_at = models.TimeField('business day starts at', null=True, blank=True, help_text='e.g. 05:00 – sales before it count in the day before')
    short_numbers = models.BooleanField('short order numbers (1–99) to call out', default=False)
    kot_language = models.CharField('KOT language', max_length=4, default='both', choices=(('en', 'English'), ('ar', 'Arabic'), ('both', 'English and Arabic')))
    kot_sort = models.CharField('KOT order of the items', max_length=8, default='order', choices=(('order', 'As ordered'), ('course', 'By course'),
                                                                                                    ('category', 'By category')))
    kot_default_mods = models.BooleanField('print the default extras on the KOT', default=True)
    eod_count_required = models.BooleanField('end of day: the stock count first', default=False)
    eod_print = models.BooleanField('end of day: print the product mix and the Z', default=True)
    eod_email = models.CharField('end of day report to (emails)', max_length=250, blank=True)
    receipt_logo = models.BooleanField('logo on the receipt', default=True)
    forecast_days = models.PositiveSmallIntegerField('reorder forecast: sales of the last (days)', default=28)   # v1.98.0
    lead_days = models.PositiveSmallIntegerField('reorder forecast: days until the goods arrive', default=7)
    cover_days = models.PositiveSmallIntegerField('reorder forecast: days of stock to keep after that', default=14)
    receipt_barcode = models.BooleanField('barcode of the receipt number on the receipt (returns find the sale with one scan)', default=True)   # v1.98.0
    own_barcode_prefix = models.CharField('in-store barcodes start with', max_length=3, default='29',
                                          help_text='EAN-13 barcodes made by ZEO for items without one (20–29 are for in-store use; keep clear of the scale prefixes)')
    refund_to_original = models.BooleanField('refund to the original payment method', default=True)
    cashier_discount = models.DecimalField('cashier discount limit %', max_digits=5, decimal_places=2, default=10)
    supervisor_discount = models.DecimalField('supervisor discount limit %', max_digits=5, decimal_places=2, default=25)
    blind_close = models.BooleanField('blind close (the cashier does not see the expected cash)', default=False)
    over_short_account = models.CharField('cash over / short account', max_length=20, default='6995')
    giftcard_account = models.CharField('gift cards account (liability)', max_length=20, default='2455')   # v1.107.2 (G4) 2450 is rent received in advance
    storecredit_account = models.CharField('store credit account (liability)', max_length=20, default='2451')
    deposit_account = models.CharField('customer deposits account (layaway)', max_length=20, default='2460')
    tips_account = models.CharField('tips payable account', max_length=20, default='2475')   # v1.107.2 (G4) 2470 is government fees collected
    sync_minutes = models.PositiveSmallIntegerField('offline data refreshed every (minutes)', default=5)
    offline_hours = models.PositiveSmallIntegerField('warn after offline for (hours)', default=12)
    offline_stop_hours = models.PositiveSmallIntegerField('stop selling after offline for (hours, 0 = never)', default=72)
    offline_refund_limit = models.DecimalField('refund limit while offline', default=500, **MONEY)
    offline_giftcard_limit = models.DecimalField('gift card redemption limit while offline (phase 2)', default=0, **MONEY)
    alert_voids = models.PositiveSmallIntegerField('alert: voids in a shift above', default=5)
    alert_refunds = models.DecimalField('alert: refunds in a shift above', default=1000, **MONEY)
    alert_discount_pct = models.DecimalField('alert: discounts above % of sales in a shift', max_digits=5, decimal_places=2, default=10)
    punch_attendance = models.BooleanField('opening and closing a shift punches attendance (HR)', default=False)
    commission_component = models.CharField('commission paid through the monthly input (component code)', max_length=20, default='ZCOMM')
    staff_discount = models.DecimalField('staff discount %', max_digits=5, decimal_places=2, default=0)
    staff_meal_account = models.CharField('staff meals account (expense)', max_length=20, default='6165')   # v1.107.2 (G4) 6150 is gratuity expense
    tourist_refund = models.BooleanField('tourist VAT refund (Planet tag) – switched on when the operator is confirmed', default=False)
    b2c_einvoice = models.BooleanField('B2C e-invoices – switched on when the mandate covers retail', default=False)
    service_charge_pct = models.DecimalField('service charge % (dine-in)', max_digits=5, decimal_places=2, default=0)
    service_charge_account = models.CharField('service charge account', max_length=20, default='4060')
    tips_to_staff = models.BooleanField('tips are paid to the staff through payroll', default=False)

    # v1.99.0 phase 6
    display_welcome = models.CharField('customer display: welcome', max_length=80, blank=True, default='Welcome')
    display_welcome_ar = models.CharField('customer display: welcome (Arabic)', max_length=80, blank=True, default='أهلاً وسهلاً')
    display_thanks = models.CharField('customer display: thank you', max_length=80, blank=True, default='Thank you – see you soon')
    display_thanks_ar = models.CharField('customer display: thank you (Arabic)', max_length=80, blank=True, default='شكراً لزيارتكم')
    cash_rounding = models.DecimalField('round cash bills to', max_digits=5, decimal_places=2, default=0,
                                        choices=((0, 'No rounding'), (Decimal('0.05'), '0.05'), (Decimal('0.25'), '0.25'), (Decimal('0.50'), '0.50'), (1, '1.00')))
    rounding_all = models.BooleanField('round every bill (not only cash)', default=False)
    rounding_account = models.CharField('cash rounding account', max_length=20, default='6990')
    close_max_diff = models.DecimalField('closing: over / short allowed (above it a manager closes)', default=0, **MONEY)
    gs1 = models.BooleanField('read GS1 barcodes (item, lot, expiry, weight)', default=False)
    quick_notes = models.JSONField('quick notes for the kitchen', default=list, blank=True, help_text='e.g. No onion, Extra spicy, Less sugar')
    tip_after_payment = models.BooleanField('tips added after payment (card bills, the same shift)', default=False)
    alert_nosales = models.PositiveSmallIntegerField('alert: drawer opened without a sale in a shift above', default=5)
    alert_lines = models.PositiveSmallIntegerField('alert: lines taken off in a shift above', default=15)
    alert_emails = models.CharField('alerts by email to', max_length=250, blank=True, help_text='Comma-separated; the POS managers see them in ZEO too')
    report_emails = models.CharField('reports by email to', max_length=250, blank=True)
    report_freq = models.CharField('reports by email', max_length=8, blank=True, choices=(('', 'Not sent'), ('daily', 'Every day (yesterday)'),
                                                                                         ('weekly', 'Every Monday (last week)'), ('monthly', 'On the 1st (last month)')))
    ticket_prefix = models.CharField('event tickets: code prefix', max_length=6, default='TK')
    repair_days = models.PositiveSmallIntegerField('repairs: ready within (days)', default=7)
    repair_item = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='repairs: the service item on the bill')

    class Meta:
        permissions = [(k, f'POS role: {v}') for k, v in ROLES]


class POSSequence(SequenceBase):
    pass


class POSEvent(EventBase):
    pass


class POSFile(FileBase):
    pass


# v1.98.0 printing without a cable: the browser's printer driver, a network printer through the store hub, a Bluetooth printer paired with this
# device, or an Epson / Star printer that takes the job itself over the network (ePOS-Print / WebPRNT)
PRINT_ROUTES = (('browser', 'Browser print (printer driver)'), ('escpos', 'Network printer through the store hub (ESC/POS, port 9100)'),
                ('bt', 'Bluetooth printer paired with this device'), ('epos', 'Epson printer with ePOS-Print (network, no hub)'),
                ('webprnt', 'Star printer with WebPRNT (network, no hub)'))
KOT_ROUTES = (('', 'No printer (kitchen screen only)'), ('escpos', 'Network printer through the store hub (ESC/POS, port 9100)'),
              ('epos', 'Epson printer with ePOS-Print (network, no hub)'), ('webprnt', 'Star printer with WebPRNT (network, no hub)'))
LABEL_ROUTES = (('browser', 'Browser print (printer driver)'), ('escpos', 'Network label printer through the store hub (port 9100)'),
                ('bt', 'Bluetooth label printer paired with this device'))
LABEL_LANGS = (('zpl', 'ZPL (Zebra and compatibles)'), ('tspl', 'TSPL (TSC, Xprinter label, Rongta label)'), ('escpos', 'ESC/POS (receipt printer)'))
LABEL_SIZES = (('a4', 'A4 sheet, 21 labels (63.5 x 38.1 mm)'), ('50x25', '50 x 25 mm'), ('40x30', '40 x 30 mm'), ('38x25', '38 x 25 mm'),
               ('58x40', '58 x 40 mm'), ('60x40', '60 x 40 mm'), ('100x50', '100 x 50 mm'))
PRINTER_HELP = "The printer's IP address on the shop network, e.g. 192.168.1.50 (the hub prints to port 9100 unless you add :port)"


# v1.99.0 the customer display and the pole display
DISPLAY_MODES = (('window', 'Second screen on this PC (opens on the other monitor)'), ('device', 'Separate screen (tablet or TV, paired by a link)'))
POLE_ROUTES = (('', 'None'), ('serial', 'Pole on this PC (USB / serial, Chrome or Edge)'), ('printer', 'Pole through the receipt printer (ESC/POS pass-through)'),
               ('hub', 'Pole on the store hub PC (its serial port)'))
POLE_PROTOCOLS = (('epson', 'ESC/POS – Epson DM-D, CD5220 and most poles'), ('aedex', 'AEDEX'), ('plain', 'Plain text (clear and write)'))


class PosCategory(models.Model):
    """v1.98.0 POS categories – how the till, the menus and the kitchen group items, separate from the item master's categories"""
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=60)
    name_ar = models.CharField('name (Arabic)', max_length=60, blank=True)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children')
    color = models.CharField('colour (#hex)', max_length=9, blank=True)
    sequence = models.PositiveSmallIntegerField(default=10)
    products = models.ManyToManyField(PRODUCT, blank=True, related_name='pos_categories', verbose_name='items')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sequence', 'name']

    def __str__(self):
        return self.name


BILL_VAT = (('', 'As the items (standard)'), ('export', 'Export – zero-rated (goods leave the UAE)'), ('dz', 'Designated zone – outside the scope'))


class Store(models.Model):
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.PROTECT, related_name='+',
                                  help_text='The stock the store sells from (Inventory)')
    price_book = models.ForeignKey('ZeoMasters.PriceBook', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='price list',
                                   help_text='Empty: the list price of the item')
    emirate = models.CharField('emirate (VAT return)', max_length=2, choices=EMIRATES, default='DU')
    address = models.CharField(max_length=250, blank=True)
    address_ar = models.CharField('address (Arabic)', max_length=250, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    trn = models.CharField('TRN on the receipt (empty: the company)', max_length=20, blank=True)
    mode = models.CharField('store mode', max_length=6, choices=STORE_MODES, default='cloud')
    hub_url = models.CharField('store hub address', max_length=200, blank=True, help_text='e.g. http://192.168.1.10:8080 – phase 2')
    order_token = models.CharField('online ordering link key', max_length=40, blank=True, editable=False)   # v1.98.0 the store's own ordering page
    online_orders = models.BooleanField('online ordering page (pickup / delivery)', default=False)
    delivery_fee = models.DecimalField('delivery charge', default=0, **MONEY)
    min_order = models.DecimalField('minimum online order', default=0, **MONEY)
    scan_go = models.BooleanField('Scan & Go (customers scan with their phone)', default=False)   # v1.99.0
    esl_token = models.CharField('shelf label feed key', max_length=40, blank=True, editable=False)
    cash_journal = models.ForeignKey('ZeoLedger.Journal', null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='cash account (Accounting)',
                                     help_text="The store's till cash in Accounting (empty: the payment method's account)")
    safe_journal = models.ForeignKey('ZeoLedger.Journal', null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='safe (Accounting)')
    default_customer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='walk-in customer of the store')
    open_from = models.TimeField(null=True, blank=True)
    open_to = models.TimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Register(models.Model):
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name='registers')
    code = models.CharField(max_length=12)
    name = models.CharField(max_length=80)
    layout = models.CharField(max_length=10, choices=LAYOUTS, default='standard')
    theme = models.CharField(max_length=10, choices=THEMES, default='daylight')
    series = models.CharField('receipt series', max_length=12, blank=True, help_text='Prefix of the receipts of this register (empty: STORE-REG)')
    last_no = models.PositiveIntegerField('last receipt number', default=0)
    printer = models.CharField('receipt printer', max_length=10, default='browser', choices=PRINT_ROUTES)
    printer_address = models.CharField('printer address', max_length=80, blank=True, help_text=PRINTER_HELP)
    paper_mm = models.PositiveSmallIntegerField('receipt paper (mm)', default=80, choices=((80, '80 mm'), (58, '58 mm')))   # v1.98.0
    drawer = models.BooleanField('cash drawer on the printer', default=True)
    scanner = models.BooleanField(default=True)
    scale = models.BooleanField('scale', default=False)
    scale_prefix = models.CharField('weight barcodes start with', max_length=6, blank=True, default='21,22',
                                    help_text='EAN-13 barcodes with the weight or the price inside (21 weight, 22 price): 2 + prefix, 5 item digits, 5 value digits, check')
    categories = models.ManyToManyField('ZeoMasters.ProductCategory', blank=True, related_name='+', verbose_name='categories on this register',
                                        help_text='Empty: every category')   # v1.98.0 (Odoo: limited categories)
    pos_categories = models.ManyToManyField('PosCategory', blank=True, related_name='+', verbose_name='POS categories on this register')
    start_category = models.ForeignKey('ZeoMasters.ProductCategory', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                       verbose_name='the till opens on')
    methods = models.ManyToManyField('PayMethod', blank=True, related_name='+', verbose_name='payment methods on this register', help_text='Empty: every method')
    price_book = models.ForeignKey('ZeoMasters.PriceBook', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='price list of this register',
                                   help_text="Empty: the store's price list")   # v1.98.0
    price_mode = models.CharField('prices on this register', max_length=5, blank=True, default='', choices=(('', 'As POS settings'), ('incl', 'Include VAT'),
                                                                                                         ('excl', 'Before VAT (VAT added at the total)')))   # v1.98.0
    default_tax = models.ForeignKey('ZeoMasters.TaxCode', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='VAT of items without a VAT code')
    vat_treatment = models.CharField('VAT treatment of its bills', max_length=8, blank=True, choices=BILL_VAT,
                                     help_text='e.g. a counter in a designated zone or for export – the cashier can still change it on a bill (supervisor)')
    receipt_print = models.CharField('receipt', max_length=6, default='auto', choices=(('auto', 'Print after each sale'), ('ask', 'Ask the cashier'),
                                                                                      ('never', 'Do not print (e-receipt, reprint on request)')))
    order_types = models.ManyToManyField('OrderType', blank=True, related_name='+', help_text='Empty: every order type of the store')
    scale_link = models.CharField('scale', max_length=8, default='barcode', choices=(('barcode', 'Weight barcodes only (printed by the scale)'),
                                                                                   ('serial', 'Scale connected to this PC (USB / serial, Chrome or Edge)')))   # v1.98.0
    scale_baud = models.PositiveIntegerField('scale speed (baud)', default=9600)
    customer_display = models.BooleanField(default=False)
    terminal = models.CharField('card terminal', max_length=12, default='standalone', choices=(('standalone', 'Stand-alone (the cashier types the amount)'),
                                                                                             ('network', 'Linked over the network (provider to confirm)')))
    label_printer = models.CharField('label printer address', max_length=80, blank=True, help_text=PRINTER_HELP)
    label_route = models.CharField('label printer', max_length=10, default='browser', choices=LABEL_ROUTES)   # v1.98.0
    label_lang = models.CharField('label printer language', max_length=8, default='zpl', choices=LABEL_LANGS)
    label_size = models.CharField('label size', max_length=10, default='50x25', choices=LABEL_SIZES)
    label_dpi = models.PositiveSmallIntegerField('label printer resolution', default=203, choices=((203, '203 dpi (8 dots/mm)'), (300, '300 dpi (12 dots/mm)')))
    # v1.99.0 customer display, pole display, cash machine
    display_mode = models.CharField('customer display', max_length=8, default='window', choices=DISPLAY_MODES)
    display_token = models.CharField(max_length=40, blank=True, editable=False)
    display_lang = models.CharField('customer display language', max_length=4, default='both', choices=(('both', 'English and Arabic'), ('en', 'English'), ('ar', 'Arabic')))
    pole_route = models.CharField('pole display', max_length=8, blank=True, default='', choices=POLE_ROUTES)
    pole_protocol = models.CharField('pole display commands', max_length=8, default='epson', choices=POLE_PROTOCOLS)
    pole_baud = models.PositiveIntegerField('pole display speed (baud)', default=9600)
    pole_port = models.CharField('pole display port on the hub PC', max_length=40, blank=True, help_text='e.g. COM3 or /dev/ttyUSB0')
    pole_cols = models.PositiveSmallIntegerField('pole display characters per line', default=20)
    cash_machine = models.CharField('cash machine', max_length=8, blank=True, default='', choices=(('', 'None'), ('cashdro', 'Cashdro (to try on the machine)')))
    cash_machine_url = models.CharField('cash machine address', max_length=120, blank=True, help_text='https://192.168.1.50')
    cash_machine_user = models.CharField('cash machine user', max_length=40, blank=True)
    cash_machine_secret = models.CharField('cash machine password (kept encrypted)', max_length=400, blank=True)
    is_backup_hub = models.BooleanField('backup hub (takes over open tables)', default=False)
    device_key_hash = models.CharField(max_length=64, blank=True, editable=False)
    device_name = models.CharField(max_length=80, blank=True)
    blocked = models.BooleanField('blocked (lost or stolen)', default=False)
    blocked_reason = models.CharField(max_length=200, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    last_sync = models.DateTimeField(null=True, blank=True)
    waiting = models.PositiveIntegerField('sales waiting to upload (as the register said)', default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['store__code', 'code']
        unique_together = [('store', 'code')]

    def __str__(self):
        return f'{self.store.code}-{self.code} {self.name}'

    @property
    def prefix(self):
        return (self.series or f'{self.store.code}-{self.code}').upper()

    def new_key(self):
        k = secrets.token_urlsafe(32)
        self.device_key_hash = hashlib.sha256(k.encode()).hexdigest()
        return k

    def key_ok(self, k):
        return bool(self.device_key_hash) and secrets.compare_digest(self.device_key_hash, hashlib.sha256((k or '').encode()).hexdigest())


class PayMethod(models.Model):
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=60)
    name_ar = models.CharField('name (Arabic)', max_length=60, blank=True)
    kind = models.CharField(max_length=12, choices=PAY_KINDS, default='cash')
    journal = models.ForeignKey('ZeoLedger.Journal', null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='clearing account (Accounting)',
                                help_text='Cash: the till; card: the card clearing account the settlement clears; gift cards and store credit: their liability')
    currency = models.CharField('currency (foreign cash)', max_length=3, blank=True)
    rate = models.DecimalField("today's rate to AED", max_digits=14, decimal_places=6, default=0, help_text='Empty: the rate in Accounting of the day')
    opens_drawer = models.BooleanField(default=True)
    gives_change = models.BooleanField('gives change (in AED)', default=False)
    allows_tip = models.BooleanField(default=False)
    needs_reference = models.BooleanField('asks for the approval / reference no.', default=False)
    offline_ok = models.BooleanField('works offline', default=True)
    kiosk = models.BooleanField('on the self-checkout kiosk', default=False)   # v1.98.0
    stores = models.ManyToManyField(Store, blank=True, related_name='methods', help_text='Empty: every store')
    sequence = models.PositiveSmallIntegerField(default=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sequence', 'code']

    def __str__(self):
        return self.name


class Cashier(models.Model):
    user = models.OneToOneField(USER, on_delete=models.CASCADE, related_name='pos_cashier')
    employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    name = models.CharField('name on the receipt', max_length=60)
    pin_hash = models.CharField(max_length=128, blank=True, editable=False)
    role = models.CharField(max_length=10, choices=CASHIER_ROLES, default='cashier')
    stores = models.ManyToManyField(Store, blank=True, related_name='cashiers', help_text='Empty: every store')
    discount_limit = models.DecimalField('own discount limit % (empty: the role)', max_digits=5, decimal_places=2, null=True, blank=True)
    layout = models.CharField('own layout (empty: the register)', max_length=10, choices=LAYOUTS, blank=True)
    theme = models.CharField('own theme (empty: the register)', max_length=10, choices=THEMES, blank=True)
    language = models.CharField(max_length=2, default='en', choices=(('en', 'English'), ('ar', 'Arabic')))
    commission_pct = models.DecimalField('commission % of own sales', max_digits=5, decimal_places=2, default=0)
    failed_pins = models.PositiveSmallIntegerField(default=0, editable=False)
    badge_hash = models.CharField('badge', max_length=64, blank=True, editable=False)
    training = models.BooleanField('training mode (nothing is saved or posted)', default=False)   # v1.98.0 sign in by scanning the employee's badge
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def set_pin(self, pin):
        from django.contrib.auth.hashers import make_password
        self.pin_hash = make_password(str(pin))

    def pin_ok(self, pin):
        from django.contrib.auth.hashers import check_password
        return bool(self.pin_hash) and check_password(str(pin or ''), self.pin_hash)

    @property
    def offline_pin(self):
        """a salted hash the register keeps to check the PIN offline (never the PIN)"""
        return self.pin_hash


class Reason(models.Model):
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=80)
    name_ar = models.CharField('name (Arabic)', max_length=80, blank=True)
    kind = models.CharField(max_length=10, choices=REASON_KINDS)
    restock = models.BooleanField('returned goods go back to stock', default=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['kind', 'code']

    def __str__(self):
        return self.name


class Shift(models.Model):
    number = models.CharField(max_length=30, blank=True)
    register = models.ForeignKey(Register, on_delete=models.PROTECT, related_name='shifts')
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name='shifts')
    cashier = models.ForeignKey(Cashier, on_delete=models.PROTECT, related_name='shifts')
    business_date = models.DateField()
    opened_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)
    opening_float = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=8, choices=SHIFT_STATUS, default='open')
    blind = models.BooleanField(default=False)
    count = models.JSONField('cash count', default=dict, blank=True, help_text='note / coin → number')
    counted_cash = models.DecimalField(null=True, blank=True, **MONEY)
    expected_cash = models.DecimalField(default=0, **MONEY)
    over_short = models.DecimalField('over (+) / short (−)', default=0, **MONEY)
    other_counts = models.JSONField('other methods counted', default=dict, blank=True)
    totals = models.JSONField(default=dict, blank=True)
    z_no = models.PositiveIntegerField('Z number', null=True, blank=True)
    invoice_ref = models.CharField('shift invoice (Accounting)', max_length=60, blank=True)
    posting = models.JSONField('postings in Accounting', default=list, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    closed_offline = models.BooleanField(default=False)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-opened_at']

    def __str__(self):
        return self.number or f'Shift {self.pk}'


class CashMove(models.Model):
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name='moves')
    kind = models.CharField(max_length=8, choices=MOVE_KINDS)
    amount = models.DecimalField(**MONEY)
    reason = models.ForeignKey(Reason, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    note = models.CharField(max_length=200, blank=True)
    at = models.DateTimeField()
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    account = models.CharField('expense / income account (paid out / in)', max_length=20, blank=True)
    client_uuid = models.CharField(max_length=40, blank=True, db_index=True)
    deposit_ref = models.CharField('deposit slip (Accounting)', max_length=60, blank=True)

    class Meta:
        ordering = ['-at']

    def __str__(self):
        return f'{self.get_kind_display()} {self.amount}'


class Sale(models.Model):
    number = models.CharField('receipt no.', max_length=40, blank=True, db_index=True)
    client_uuid = models.CharField('unique id from the register', max_length=40, unique=True)
    register = models.ForeignKey(Register, on_delete=models.PROTECT, related_name='sales')
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name='sales')
    shift = models.ForeignKey(Shift, null=True, blank=True, on_delete=models.PROTECT, related_name='sales')
    cashier = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='sales')
    salesperson = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    kind = models.CharField(max_length=6, choices=SALE_KINDS, default='sale')
    status = models.CharField(max_length=8, choices=SALE_STATUS, default='done')
    original = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='returns', verbose_name='returned receipt')
    customer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    customer_name = models.CharField(max_length=120, blank=True)
    customer_phone = models.CharField(max_length=30, blank=True)
    customer_trn = models.CharField(max_length=20, blank=True)
    invoice_type = models.CharField(max_length=10, choices=INVOICE_TYPES, default='simplified')
    at = models.DateTimeField()
    business_date = models.DateField()
    subtotal = models.DecimalField('before VAT', default=0, **MONEY)
    discount = models.DecimalField(default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    paid = models.DecimalField(default=0, **MONEY)
    change = models.DecimalField(default=0, **MONEY)
    tip = models.DecimalField(default=0, **MONEY)
    cost = models.DecimalField(default=0, **MONEY)
    order_kind = models.CharField(max_length=8, choices=ORDER_KINDS, blank=True)
    from_store = models.ForeignKey(Store, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='stock from store')
    deliver_on = models.DateField(null=True, blank=True)
    deliver_to = models.CharField(max_length=250, blank=True)
    delivered = models.BooleanField(default=False)
    gift_receipt = models.BooleanField(default=False)
    note = models.CharField(max_length=250, blank=True)
    void_reason = models.ForeignKey(Reason, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_by = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    offline = models.BooleanField('sold offline', default=False)
    uploaded_at = models.DateTimeField(null=True, blank=True)
    stock_ref = models.CharField('stock document', max_length=60, blank=True)
    ledger_ref = models.CharField('own invoice (credit / tax invoice)', max_length=60, blank=True)
    ledger_doc_id = models.IntegerField(null=True, blank=True)
    printed = models.PositiveSmallIntegerField(default=0)
    service = models.CharField(max_length=10, choices=SERVICE, blank=True)
    table = models.ForeignKey('Table', null=True, blank=True, on_delete=models.SET_NULL, related_name='bills')
    covers = models.PositiveSmallIntegerField(default=0)
    service_charge = models.DecimalField(default=0, **MONEY)
    waiter = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    source = models.CharField('ordered through', max_length=12, blank=True, help_text='till, qr, talabat, deliveroo, careem, noon, shopify, woo')
    source_ref = models.CharField(max_length=60, blank=True)
    loyalty_earned = models.IntegerField(default=0)
    loyalty_used = models.IntegerField(default=0)
    promo_lines = models.JSONField('promotions applied', default=list, blank=True)
    # v1.98.0
    answers = models.JSONField('answers to the prompts', default=list, blank=True)
    brand = models.ForeignKey('Brand', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    scheduled_at = models.DateTimeField('ready for (pickup / delivery time)', null=True, blank=True)
    sales_order = models.CharField('Sales order', max_length=30, blank=True)
    pay_status = models.CharField('online payment', max_length=8, blank=True, choices=(('', '—'), ('link', 'Link sent'), ('paid', 'Paid online'), ('failed', 'Failed')))
    pay_ref = models.CharField('online payment reference', max_length=80, blank=True)
    order_type = models.ForeignKey('OrderType', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tags = models.JSONField('order tags', default=list, blank=True)
    call_no = models.PositiveSmallIntegerField('order number to call', null=True, blank=True)
    # v1.99.0
    rounding = models.DecimalField('cash rounding', default=0, **MONEY)
    car = models.CharField('car (drive-through)', max_length=40, blank=True)
    drive_stage = models.CharField('drive-through', max_length=8, blank=True, choices=(('', '—'), ('order', 'Ordering'), ('pay', 'At the pay window'),
                                                                                   ('pickup', 'At the pickup window'), ('done', 'Served')))
    drive_times = models.JSONField(default=dict, blank=True)
    go_code = models.CharField('Scan & Go basket', max_length=12, blank=True)
    vat_treatment = models.CharField('VAT treatment of the bill', max_length=8, blank=True, choices=BILL_VAT)

    class Meta:
        ordering = ['-at', '-id']

    def __str__(self):
        return self.number or self.client_uuid[:8]


class SaleLine(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    name = models.CharField(max_length=200)
    barcode = models.CharField(max_length=40, blank=True)
    qty = models.DecimalField(**QTY)
    uom = models.ForeignKey('ZeoMasters.UOM', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='unit')
    factor = models.DecimalField('stock units in one', max_digits=18, decimal_places=6, default=1)
    list_price = models.DecimalField(default=0, **MONEY)
    price = models.DecimalField('price (with VAT when the shelf price includes it)', default=0, **MONEY)
    discount_pct = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    discount = models.DecimalField('discount amount', default=0, **MONEY)
    reason = models.ForeignKey(Reason, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='discount / return reason')
    price_changed = models.BooleanField(default=False)
    approved_by = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tax = models.ForeignKey('ZeoMasters.TaxCode', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tax_rate = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    excise = models.DecimalField('excise included', default=0, **MONEY)
    net = models.DecimalField('before VAT', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    cost = models.DecimalField(default=0, **MONEY)
    lot = models.CharField(max_length=40, blank=True)
    serial = models.CharField(max_length=60, blank=True)
    expiry = models.DateField(null=True, blank=True)
    salesperson = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    original_line = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='returned_lines')
    restock = models.BooleanField(default=True)
    is_giftcard = models.BooleanField(default=False)
    modifiers = models.JSONField(default=list, blank=True)
    course = models.PositiveSmallIntegerField(default=0)
    warranty_for = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='extended warranty of')   # v1.99.0
    warranty_until = models.DateField(null=True, blank=True)
    seat = models.PositiveSmallIntegerField(default=0)
    kitchen_status = models.CharField(max_length=8, blank=True)
    answers = models.JSONField(default=list, blank=True)   # v1.98.0 prompts asked for the item
    note = models.CharField(max_length=200, blank=True)
    promo = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return self.name


class SalePayment(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='payments')
    method = models.ForeignKey(PayMethod, on_delete=models.PROTECT, related_name='+')
    amount = models.DecimalField('amount (AED)', **MONEY)
    currency = models.CharField(max_length=3, blank=True)
    foreign_amount = models.DecimalField(null=True, blank=True, **MONEY)
    rate = models.DecimalField(max_digits=14, decimal_places=6, default=1)
    tip = models.DecimalField(default=0, **MONEY)
    reference = models.CharField(max_length=60, blank=True)
    card = models.ForeignKey('GiftCard', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'{self.method} {self.amount}'


class GiftCard(models.Model):
    code = models.CharField(max_length=30, unique=True)
    kind = models.CharField(max_length=8, default='gift', choices=(('gift', 'Gift card'), ('credit', 'Store credit')))
    customer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    initial = models.DecimalField(default=0, **MONEY)
    balance = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=8, default='active', choices=(('active', 'Active'), ('used', 'Used up'), ('blocked', 'Blocked'), ('expired', 'Expired')))
    expires = models.DateField(null=True, blank=True)
    issued_at = models.DateTimeField(auto_now_add=True)
    sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='issued on')

    class Meta:
        ordering = ['-issued_at']

    def __str__(self):
        return self.code


class GiftCardMove(models.Model):
    card = models.ForeignKey(GiftCard, on_delete=models.CASCADE, related_name='moves')
    sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    amount = models.DecimalField('amount (+ loaded, − used)', **MONEY)
    at = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['-at']


class Replenish(models.Model):
    """a replenishment request of a store (reorder levels per store) – becomes a transfer request in Inventory"""
    number = models.CharField(max_length=30, blank=True)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name='+')
    date = models.DateField()
    lines = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=8, default='draft', choices=(('draft', 'Draft'), ('sent', 'Sent to Inventory'), ('done', 'Received')))
    inventory_ref = models.CharField(max_length=60, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Request {self.pk}'


class StoreItem(models.Model):
    """the store's own reorder level, shelf price change (markdown) and shelf label of an item"""
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+')
    min_qty = models.DecimalField('reorder level', default=0, **QTY)
    max_qty = models.DecimalField('fill up to', default=0, **QTY)
    markdown_price = models.DecimalField('markdown price', null=True, blank=True, **MONEY)
    markdown_until = models.DateField(null=True, blank=True)
    shelf = models.CharField('shelf / aisle', max_length=20, blank=True)
    label_printed = models.DateTimeField(null=True, blank=True)
    sold_out = models.BooleanField('sold out', default=False)   # v1.98.0 off the till and the QR menu at once
    sold_out_at = models.DateTimeField(null=True, blank=True)
    lead_days = models.PositiveSmallIntegerField('days until the goods arrive', null=True, blank=True, help_text='Empty: POS settings')

    class Meta:
        ordering = ['store', 'product__name']
        unique_together = [('store', 'product')]

    def __str__(self):
        return f'{self.store.code} {self.product}'


class SyncBatch(models.Model):
    """one upload from a register or a store hub: how many sales came, how many were already saved (idempotent), which failed"""
    register = models.ForeignKey(Register, null=True, blank=True, on_delete=models.SET_NULL, related_name='batches')
    store = models.ForeignKey(Store, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    via_hub = models.BooleanField(default=False)
    at = models.DateTimeField(auto_now_add=True)
    received = models.PositiveIntegerField(default=0)
    saved = models.PositiveIntegerField(default=0)
    duplicates = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['-at']


class CommissionRun(models.Model):
    number = models.CharField(max_length=30, blank=True)
    month = models.DateField(help_text='The first day of the month')
    lines = models.JSONField(default=list, blank=True)
    total = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=8, default='draft', choices=(('draft', 'Draft'), ('approved', 'Approved'), ('sent', 'Sent to Payroll')))
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-month']

    def __str__(self):
        return self.number or f'Commission {self.month:%m/%Y}'


# ------------------------------------------------------------------ phase 3 – food and beverage (v1.96.0)
class Floor(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='floors')
    name = models.CharField(max_length=60)
    name_ar = models.CharField(max_length=60, blank=True)
    sequence = models.PositiveSmallIntegerField(default=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['store', 'sequence', 'name']

    def __str__(self):
        return f'{self.store.code} {self.name}'


class Table(models.Model):
    floor = models.ForeignKey(Floor, on_delete=models.CASCADE, related_name='tables')
    code = models.CharField(max_length=10)
    seats = models.PositiveSmallIntegerField(default=4)
    shape = models.CharField(max_length=6, default='square', choices=(('square', 'Square'), ('round', 'Round'), ('long', 'Long')))
    x = models.PositiveSmallIntegerField(default=0)
    y = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=8, default='free', choices=(('free', 'Free'), ('seated', 'Seated'), ('ordered', 'Ordered'), ('bill', 'Bill printed'),
                                                                      ('dirty', 'To clean'), ('reserved', 'Reserved')))
    seated_at = models.DateTimeField(null=True, blank=True)
    qr_token = models.CharField(max_length=32, blank=True, editable=False)
    linked_to = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='linked', verbose_name='joined to table')   # v1.99.0
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['floor', 'code']
        unique_together = [('floor', 'code')]

    def __str__(self):
        return self.code


class ModifierGroup(models.Model):
    name = models.CharField(max_length=60)
    name_ar = models.CharField(max_length=60, blank=True)
    required = models.BooleanField(default=False)
    min_choose = models.PositiveSmallIntegerField(default=0)
    max_choose = models.PositiveSmallIntegerField(default=1)
    options = models.JSONField(default=list, blank=True, help_text='[{name, name_ar, price, product}] – a product option takes its stock')
    products = models.ManyToManyField(PRODUCT, blank=True, related_name='+', verbose_name='offered on')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Combo(models.Model):
    product = models.OneToOneField(PRODUCT, on_delete=models.CASCADE, related_name='pos_combo', verbose_name='combo item (priced)')
    groups = models.JSONField(default=list, blank=True, help_text='[{name, choose: 1, items: [{product, extra}]}]')
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return str(self.product)


class Station(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='stations')
    code = models.CharField(max_length=10)
    name = models.CharField(max_length=60)
    categories = models.ManyToManyField('ZeoMasters.ProductCategory', blank=True, related_name='+', help_text='Items of these categories go to this station')
    pos_categories = models.ManyToManyField('PosCategory', blank=True, related_name='+', verbose_name='POS categories')
    printer_address = models.CharField('kitchen printer address', max_length=80, blank=True, help_text=PRINTER_HELP)
    printer_route = models.CharField('kitchen printer (KOT)', max_length=10, blank=True, default='', choices=KOT_ROUTES)   # v1.98.0
    paper_mm = models.PositiveSmallIntegerField('KOT paper (mm)', default=80, choices=((80, '80 mm'), (58, '58 mm')))
    copies = models.PositiveSmallIntegerField('KOT copies', default=1)
    all_items = models.BooleanField('every item (expo / pass)', default=False, help_text='Gets every item of the order, whatever its category')
    screen = models.BooleanField('kitchen screen (KDS)', default=True)
    target_minutes = models.PositiveSmallIntegerField('cooking time target (minutes)', default=12)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['store', 'code']
        unique_together = [('store', 'code')]

    def __str__(self):
        return f'{self.store.code} {self.name}'


class KitchenTicket(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='tickets')
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name='tickets')
    course = models.PositiveSmallIntegerField(default=1)
    lines = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=8, default='new', choices=(('new', 'New'), ('cooking', 'Cooking'), ('ready', 'Ready'), ('served', 'Served'), ('void', 'Voided')))
    kind = models.CharField(max_length=8, default='order', choices=(('order', 'Order'), ('cancel', 'Cancel')))   # v1.98.0
    printed_at = models.DateTimeField('KOT printed', null=True, blank=True)
    fire_at = models.DateTimeField('to the kitchen at', null=True, blank=True)   # v1.98.0 scheduled orders and held courses
    print_tries = models.PositiveSmallIntegerField(default=0)
    sent_at = models.DateTimeField()
    ready_at = models.DateTimeField(null=True, blank=True)
    bumped_by = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['sent_at']


class Wastage(models.Model):
    number = models.CharField(max_length=30, blank=True)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name='+')
    date = models.DateField()
    lines = models.JSONField(default=list, blank=True)
    reason = models.ForeignKey(Reason, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=8, default='draft', choices=(('draft', 'Draft'), ('posted', 'Posted')))
    stock_ref = models.CharField(max_length=60, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or f'Wastage {self.pk}'


class Driver(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='drivers')
    name = models.CharField(max_length=60)
    phone = models.CharField(max_length=30, blank=True)
    employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


# ------------------------------------------------------------------ phase 4 – growth (v1.97.0)
class StoreGroup(models.Model):
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=80)
    stores = models.ManyToManyField(Store, blank=True, related_name='groups')
    franchise = models.BooleanField('franchise stores', default=False)
    franchisee = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    royalty_pct = models.DecimalField('royalty % of net sales', max_digits=5, decimal_places=2, default=0)
    marketing_pct = models.DecimalField('marketing fee %', max_digits=5, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return self.name


PROMO_KINDS = (('percent', '% off items'), ('amount', 'Amount off items'), ('price', 'Fixed price'), ('bxgy', 'Buy X get Y'), ('mix', 'Mix and match (N for a price)'),
               ('bundle', 'Bundle price'), ('bill', '% off the bill above an amount'), ('coupon', 'Coupon code'))


class Promotion(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=100)
    name_ar = models.CharField(max_length=100, blank=True)
    kind = models.CharField(max_length=8, choices=PROMO_KINDS, default='percent')
    value = models.DecimalField('% / amount / price', default=0, **MONEY)
    buy_qty = models.DecimalField('buy (quantity)', default=0, **QTY)
    get_qty = models.DecimalField('get (quantity)', default=0, **QTY)
    get_pct = models.DecimalField('the "get" items at % off', max_digits=6, decimal_places=2, default=100)
    min_amount = models.DecimalField('bill at least', default=0, **MONEY)
    products = models.ManyToManyField(PRODUCT, blank=True, related_name='+')
    categories = models.ManyToManyField('ZeoMasters.ProductCategory', blank=True, related_name='+')
    stores = models.ManyToManyField(Store, blank=True, related_name='promotions', help_text='Empty: every store')
    groups = models.ManyToManyField(StoreGroup, blank=True, related_name='promotions')
    start = models.DateField(null=True, blank=True)
    end = models.DateField(null=True, blank=True)
    days = models.CharField('days of the week', max_length=20, blank=True, help_text='1-7 (Monday = 1), empty: every day')
    time_from = models.TimeField('happy hour from', null=True, blank=True)
    time_to = models.TimeField('happy hour to', null=True, blank=True)
    coupon = models.CharField('coupon code', max_length=30, blank=True)
    members_only = models.BooleanField('loyalty members only', default=False)
    tier = models.ForeignKey('LoyaltyTier', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    priority = models.PositiveSmallIntegerField(default=10)
    stackable = models.BooleanField('with other promotions', default=False)
    next_order = models.BooleanField('a coupon for the next visit (printed on the receipt)', default=False)   # v1.99.0
    next_valid_days = models.PositiveSmallIntegerField('next-visit coupon valid for (days)', default=30)
    max_uses = models.PositiveIntegerField(default=0)
    used = models.PositiveIntegerField(default=0, editable=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['priority', 'code']

    def __str__(self):
        return f'{self.code} {self.name}'


class LoyaltyTier(models.Model):
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=60)
    name_ar = models.CharField(max_length=60, blank=True)
    from_spend = models.DecimalField('spend in 12 months from', default=0, **MONEY)
    points_per_aed = models.DecimalField('points per AED', max_digits=8, decimal_places=3, default=1)
    discount_pct = models.DecimalField('member discount %', max_digits=5, decimal_places=2, default=0)
    birthday_points = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['from_spend']

    def __str__(self):
        return self.name


class LoyaltyMember(models.Model):
    customer = models.OneToOneField(PARTNER, on_delete=models.CASCADE, related_name='pos_member')
    card_no = models.CharField(max_length=30, unique=True)
    tier = models.ForeignKey(LoyaltyTier, null=True, blank=True, on_delete=models.SET_NULL, related_name='members')
    points = models.IntegerField(default=0)
    spend_12m = models.DecimalField(default=0, **MONEY)
    birthday = models.DateField(null=True, blank=True)
    joined = models.DateField(auto_now_add=True)
    consent_messages = models.BooleanField('agrees to WhatsApp / SMS offers', default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['card_no']

    def __str__(self):
        return f'{self.card_no} {self.customer}'


class PointsMove(models.Model):
    member = models.ForeignKey(LoyaltyMember, on_delete=models.CASCADE, related_name='moves')
    sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    points = models.IntegerField()
    kind = models.CharField(max_length=8, choices=(('earn', 'Earned'), ('redeem', 'Redeemed'), ('expire', 'Expired'), ('bonus', 'Bonus'), ('adjust', 'Adjusted')))
    at = models.DateTimeField(auto_now_add=True)
    expires = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ['-at']


class Voucher(models.Model):
    code = models.CharField(max_length=30, unique=True)
    member = models.ForeignKey(LoyaltyMember, null=True, blank=True, on_delete=models.SET_NULL, related_name='vouchers')
    amount = models.DecimalField(default=0, **MONEY)
    percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    min_amount = models.DecimalField(default=0, **MONEY)
    expires = models.DateField(null=True, blank=True)
    used_sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    reason = models.CharField(max_length=60, blank=True, help_text='birthday, welcome, complaint …')

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.code


class Feedback(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='feedback')
    rating = models.PositiveSmallIntegerField()
    comment = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField(auto_now_add=True)


class Royalty(models.Model):
    number = models.CharField(max_length=30, blank=True)
    group = models.ForeignKey(StoreGroup, on_delete=models.PROTECT, related_name='royalties')
    month = models.DateField()
    net_sales = models.DecimalField(default=0, **MONEY)
    royalty = models.DecimalField(default=0, **MONEY)
    marketing = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=8, default='draft', choices=(('draft', 'Draft'), ('invoiced', 'Invoiced')))
    invoice_ref = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['-month']

    def __str__(self):
        return self.number or f'Royalty {self.month:%m/%Y}'


class Provider(models.Model):
    """an outside service (card terminal, BNPL, delivery app, e-commerce, tourist refund, messaging): switched off until its interface is confirmed"""
    kind = models.CharField(max_length=10, choices=(('terminal', 'Card terminal'), ('bnpl', 'Buy now, pay later'), ('delivery', 'Delivery app'),
                                                    ('shop', 'Online shop'), ('tourist', 'Tourist VAT refund'), ('message', 'WhatsApp / SMS')))
    name = models.CharField(max_length=40)
    code = models.CharField(max_length=20, unique=True)
    stores = models.ManyToManyField(Store, blank=True, related_name='+')
    settings_ref = models.CharField('keys (encrypted settings name)', max_length=60, blank=True, help_text='The keys are kept in the encrypted settings, never here')
    pay_method = models.ForeignKey(PayMethod, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    commission_pct = models.DecimalField('commission %', max_digits=5, decimal_places=2, default=0)
    confirmed = models.BooleanField("the provider's interface is confirmed", default=False)
    switched_on = models.BooleanField('switched on', default=False)
    note = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ['kind', 'name']

    def __str__(self):
        return self.name



# ------------------------------------------------------------------ v1.98.0 phase 5
class QuickKeyPage(models.Model):
    """a page of the register's own buttons (items the cashier taps), set up per store or register"""
    name = models.CharField(max_length=40)
    name_ar = models.CharField('name (Arabic)', max_length=40, blank=True)
    store = models.ForeignKey(Store, null=True, blank=True, on_delete=models.CASCADE, related_name='+', help_text='Empty: every store')
    registers = models.ManyToManyField(Register, blank=True, related_name='+', help_text='Empty: every register of the store')
    sequence = models.PositiveSmallIntegerField(default=10)
    keys = models.JSONField('buttons', default=list, blank=True, help_text='[{product, label, label_ar, color}] in the order shown')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sequence', 'name']

    def __str__(self):
        return self.name


PROMPT_KINDS = (('text', 'Text'), ('number', 'Number'), ('yesno', 'Yes / no'), ('choice', 'Choice from a list'), ('id', 'ID / document number'),
                ('age', 'Age check (date of birth)'))
PROMPT_WHEN = (('sale', 'Every sale (at payment)'), ('item', 'When one of the items is sold'), ('return', 'Every return'))


class Prompt(models.Model):
    """a question the till asks during a sale (LS "infocodes"): survey, reference, ID, age check; the answers are kept on the sale"""
    code = models.CharField(max_length=12, unique=True)
    question = models.CharField(max_length=150)
    question_ar = models.CharField('question (Arabic)', max_length=150, blank=True)
    kind = models.CharField(max_length=8, choices=PROMPT_KINDS, default='text')
    choices = models.JSONField('choices', default=list, blank=True, help_text='["Instagram", "Friend", …] for a choice')
    when = models.CharField('asked', max_length=8, choices=PROMPT_WHEN, default='sale')
    categories = models.ManyToManyField('ZeoMasters.ProductCategory', blank=True, related_name='+')
    pos_categories = models.ManyToManyField('PosCategory', blank=True, related_name='+', verbose_name='POS categories')
    products = models.ManyToManyField(PRODUCT, blank=True, related_name='+')
    required = models.BooleanField(default=False)
    min_age = models.PositiveSmallIntegerField('minimum age (age check)', default=18)
    sequence = models.PositiveSmallIntegerField(default=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sequence', 'code']

    def __str__(self):
        return f'{self.code} {self.question}'


class MenuSchedule(models.Model):
    """menus by time of day: the items of these categories are sold only in these hours (breakfast, lunch …); other categories all day"""
    name = models.CharField(max_length=40)
    name_ar = models.CharField('name (Arabic)', max_length=40, blank=True)
    store = models.ForeignKey(Store, null=True, blank=True, on_delete=models.CASCADE, related_name='+', help_text='Empty: every store')
    days = models.JSONField('days', default=list, blank=True, help_text='0 Monday … 6 Sunday; empty: every day')
    time_from = models.TimeField()
    time_to = models.TimeField()
    categories = models.ManyToManyField('ZeoMasters.ProductCategory', blank=True, related_name='+')
    pos_categories = models.ManyToManyField('PosCategory', blank=True, related_name='+', verbose_name='POS categories')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['time_from', 'name']

    def __str__(self):
        return f'{self.name} {self.time_from:%H:%M}–{self.time_to:%H:%M}'


class Brand(models.Model):
    """several brands from one kitchen (cloud kitchens): each brand its menu (categories), its name on the receipt and its own sales"""
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=80)
    name_ar = models.CharField('name (Arabic)', max_length=80, blank=True)
    categories = models.ManyToManyField('ZeoMasters.ProductCategory', blank=True, related_name='+')
    pos_categories = models.ManyToManyField('PosCategory', blank=True, related_name='+', verbose_name='POS categories')
    stores = models.ManyToManyField(Store, blank=True, related_name='brands', help_text='Empty: every store')
    receipt_footer = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return self.name


class Reservation(models.Model):
    """table bookings and the waitlist"""
    number = models.CharField(max_length=30, blank=True)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='+')
    kind = models.CharField(max_length=8, default='booking', choices=(('booking', 'Booking'), ('waitlist', 'Waitlist (walk-in)')))
    name = models.CharField('guest', max_length=80)
    phone = models.CharField(max_length=30, blank=True)
    party = models.PositiveSmallIntegerField('guests', default=2)
    at = models.DateTimeField('booked for', null=True, blank=True)
    minutes = models.PositiveSmallIntegerField('table for (minutes)', default=90)
    table = models.ForeignKey('Table', null=True, blank=True, on_delete=models.SET_NULL, related_name='reservations')
    status = models.CharField(max_length=10, default='booked', choices=(('booked', 'Booked'), ('waiting', 'Waiting'), ('notified', 'Told the table is ready'),
                                                                       ('seated', 'Seated'), ('no_show', 'No show'), ('cancelled', 'Cancelled')))
    quoted_minutes = models.PositiveSmallIntegerField('wait quoted (minutes)', default=0)
    note = models.CharField(max_length=200, blank=True)
    customer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    seated_at = models.DateTimeField(null=True, blank=True)
    sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['at', 'created_at']

    def __str__(self):
        return f'{self.number or self.name} ({self.party})'


class InvoiceRequest(models.Model):
    """a customer asks for a full tax invoice from the QR code on the receipt"""
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='invoice_requests')
    company = models.CharField(max_length=150)
    trn = models.CharField('TRN', max_length=20, blank=True)
    address = models.CharField(max_length=250, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    status = models.CharField(max_length=8, default='new', choices=(('new', 'New'), ('done', 'Invoice made'), ('refused', 'Refused')))
    doc_ref = models.CharField('tax invoice', max_length=40, blank=True)
    error = models.CharField(max_length=250, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.sale} – {self.company}'



class OrderType(models.Model):
    """order types (Odoo 19 "presets"): dine-in, takeaway, delivery, members … each with its own price list, service charge and pickup times"""
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=40)
    name_ar = models.CharField('name (Arabic)', max_length=40, blank=True)
    service = models.CharField(max_length=10, choices=SERVICE, blank=True)
    price_book = models.ForeignKey('ZeoMasters.PriceBook', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='price list',
                                   help_text="Empty: the store's prices")
    service_charge = models.BooleanField('service charge', default=False)
    needs_customer = models.BooleanField('needs the customer', default=False)
    slots = models.BooleanField('pickup / delivery time', default=False)
    slot_minutes = models.PositiveSmallIntegerField('time slots of (minutes)', default=15)
    stores = models.ManyToManyField('Store', blank=True, related_name='+', help_text='Empty: every store')
    sequence = models.PositiveSmallIntegerField(default=10)
    is_default = models.BooleanField('default', default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sequence', 'code']

    def __str__(self):
        return self.name



ALLERGENS = (('gluten', 'Gluten'), ('dairy', 'Milk'), ('egg', 'Egg'), ('nuts', 'Tree nuts'), ('peanut', 'Peanut'), ('fish', 'Fish'), ('shellfish', 'Shellfish'),
             ('soy', 'Soy'), ('sesame', 'Sesame'), ('mustard', 'Mustard'), ('celery', 'Celery'), ('sulphites', 'Sulphites'), ('lupin', 'Lupin'), ('molluscs', 'Molluscs'))


class MenuInfo(models.Model):
    """an item on the menus (QR, online, kiosk, receipt): calories, allergens and the description"""
    product = models.OneToOneField(PRODUCT, on_delete=models.CASCADE, related_name='pos_menu')
    calories = models.PositiveIntegerField('calories (kcal)', null=True, blank=True)
    allergens = models.JSONField(default=list, blank=True, help_text='gluten, dairy, egg, nuts, peanut, fish, shellfish, soy, sesame, mustard, celery, sulphites, lupin, molluscs')
    description = models.CharField(max_length=250, blank=True)
    description_ar = models.CharField('description (Arabic)', max_length=250, blank=True)
    spicy = models.PositiveSmallIntegerField('spicy (0–3)', default=0)
    vegetarian = models.BooleanField(default=False)

    class Meta:
        ordering = ['product__name']

    def __str__(self):
        return str(self.product)


# ------------------------------------------------------------------ v1.99.0 phase 6
class DisplaySlide(models.Model):
    """a picture on the customer display while no bill is open (offers, the menu, the brand) – the picture is the record's first image file"""
    title = models.CharField(max_length=80)
    title_ar = models.CharField('title (Arabic)', max_length=80, blank=True)
    stores = models.ManyToManyField(Store, blank=True, related_name='+', help_text='Empty: every store')
    seconds = models.PositiveSmallIntegerField('shown for (seconds)', default=8)
    start = models.DateField(null=True, blank=True)
    end = models.DateField(null=True, blank=True)
    sequence = models.PositiveSmallIntegerField(default=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sequence', 'id']

    def __str__(self):
        return self.title


class PosAlert(models.Model):
    """unusual activity on a till: too many voids, drawer openings without a sale, lines taken off, refunds, discounts"""
    at = models.DateTimeField(auto_now_add=True)
    store = models.ForeignKey(Store, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    register = models.ForeignKey(Register, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    shift = models.ForeignKey(Shift, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    cashier = models.ForeignKey(Cashier, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    kind = models.CharField(max_length=10, choices=(('void', 'Voids'), ('no_sale', 'Drawer without a sale'), ('void_line', 'Lines taken off'),
                                                    ('refund', 'Refunds'), ('discount', 'Discounts'), ('close', 'Over / short at closing')))
    text = models.CharField(max_length=300)
    emailed = models.CharField(max_length=250, blank=True)
    seen = models.BooleanField(default=False)
    seen_by = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['-at']

    def __str__(self):
        return self.text[:60]


class GoBasket(models.Model):
    """Scan & Go: what a customer scanned with their own phone – paid at a till or the kiosk by its code"""
    code = models.CharField(max_length=12, unique=True)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='+')
    lines = models.JSONField(default=list)
    total = models.DecimalField(default=0, **MONEY)
    name = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=8, default='open', choices=(('open', 'To pay'), ('paid', 'Paid'), ('expired', 'Expired')))
    sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.code


class WarrantyPlan(models.Model):
    """an extended warranty sold at the till: the plan's item (a service) adds months to the warranty of a serial-numbered item"""
    product = models.OneToOneField(PRODUCT, on_delete=models.CASCADE, related_name='+', verbose_name='plan item (service)')
    months = models.PositiveSmallIntegerField('adds (months)')
    categories = models.ManyToManyField('ZeoMasters.ProductCategory', blank=True, related_name='+', help_text='Empty: every item with a warranty')
    min_price = models.DecimalField('for items priced from', default=0, **MONEY)
    max_price = models.DecimalField('to (0: no limit)', default=0, **MONEY)
    terms = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['months']

    def __str__(self):
        return f'{self.product} (+{self.months} months)'


REPAIR_STATUS = (('received', 'Received'), ('checking', 'Checking'), ('waiting', 'Waiting for parts / approval'), ('ready', 'Ready to collect'),
                 ('collected', 'Collected'), ('cancelled', 'Cancelled'))


class RepairOrder(models.Model):
    """an item the customer leaves for repair at the counter: received, checked, quoted, repaired, collected and paid at the till"""
    number = models.CharField(max_length=30, blank=True, db_index=True)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name='+')
    customer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    name = models.CharField('customer name', max_length=120)
    phone = models.CharField(max_length=30)
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='item')
    item = models.CharField('item (as described)', max_length=120)
    serial = models.CharField(max_length=60, blank=True, db_index=True)
    fault = models.CharField('fault as told by the customer', max_length=300)
    accessories = models.CharField('left with it', max_length=200, blank=True, help_text='charger, box, case …')
    under_warranty = models.BooleanField(default=False)
    warranty_note = models.CharField(max_length=120, blank=True)
    estimate = models.DecimalField('estimate', default=0, **MONEY)
    approved = models.BooleanField('estimate approved by the customer', default=False)
    deposit = models.DecimalField(default=0, **MONEY)
    charge = models.DecimalField('final charge', default=0, **MONEY)
    technician = models.CharField(max_length=60, blank=True)
    status = models.CharField(max_length=10, choices=REPAIR_STATUS, default='received')
    received_at = models.DateTimeField(auto_now_add=True)
    promised_on = models.DateField('ready by', null=True, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)
    sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='paid on receipt')
    log = models.JSONField(default=list, blank=True)
    note = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ['-received_at']

    def __str__(self):
        return self.number or f'Repair {self.pk}'


class TicketEvent(models.Model):
    """an event, class or attraction whose tickets are sold at the till; each ticket has a QR code checked at the door"""
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name (Arabic)', max_length=120, blank=True)
    store = models.ForeignKey(Store, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', help_text='Empty: every store')
    product = models.ForeignKey(PRODUCT, on_delete=models.PROTECT, related_name='+', verbose_name='ticket item (its price)')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    place = models.CharField(max_length=120, blank=True)
    capacity = models.PositiveIntegerField(default=0, help_text='0: no limit')
    sold = models.PositiveIntegerField(default=0, editable=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['starts_at']

    def __str__(self):
        return f'{self.name} {self.starts_at:%d/%m/%Y %H:%M}'


class Ticket(models.Model):
    code = models.CharField(max_length=24, unique=True)
    event = models.ForeignKey(TicketEvent, on_delete=models.PROTECT, related_name='tickets')
    sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    holder = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=6, default='valid', choices=(('valid', 'Valid'), ('used', 'Used'), ('void', 'Voided')))
    used_at = models.DateTimeField(null=True, blank=True)
    used_by = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return self.code


class ShelfPrice(models.Model):
    """electronic shelf labels: the shelf price of each item per store, and when it changed – the label system takes the changes"""
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='+')
    product = models.ForeignKey(PRODUCT, on_delete=models.CASCADE, related_name='+')
    price = models.DecimalField(default=0, **MONEY)
    was = models.DecimalField('before the change', default=0, **MONEY)
    changed_at = models.DateTimeField()

    class Meta:
        ordering = ['-changed_at']
        unique_together = [('store', 'product')]
