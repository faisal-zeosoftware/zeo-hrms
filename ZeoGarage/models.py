"""ZEO Garage (v1.83.0) – workshop management for car, fleet, tyre and body shops: vehicles and their history, online and walk-in
appointments, digital check-in with photos, multi-point inspection (green / amber / red), estimates with customer approval, job cards
with labour and parts, bays and technicians with time clocks, suggested work from the concern and fault codes, parts issued from
Inventory and requested from Purchase, insurance claims with the customer excess, invoices in Accounting (customer and insurer),
delivery with the next service due, service reminders, WhatsApp / SMS messages, feedback, packages, fleet customers and job costing."""
from django.conf import settings
from django.db import models

from zeo.appkit.models import AppSettingsBase, EventBase, FileBase, PackItem, SequenceBase

USER = settings.AUTH_USER_MODEL
BRANCH = 'OrganisationManager.brnch_mstr'
PARTNER = 'ZeoMasters.Partner'
PRODUCT = 'ZeoMasters.Product'
EMP = 'EmpManagement.emp_master'
MONEY = dict(max_digits=18, decimal_places=3)
QTY = dict(max_digits=16, decimal_places=4)

ROLES = (('gar_manager', 'Workshop manager – prices, approvals, invoices, set-up'),
         ('gar_advisor', 'Service advisor – appointments, check-in, estimates, delivery'),
         ('gar_technician', 'Technician – own jobs, inspection, time clock'),
         ('gar_parts', 'Parts – issue, return and request parts'),
         ('gar_viewer', 'Garage viewer (read only)'))

FUELS = (('petrol', 'Petrol'), ('diesel', 'Diesel'), ('hybrid', 'Hybrid'), ('electric', 'Electric (EV)'), ('cng', 'CNG / LPG'))
GEARS = (('automatic', 'Automatic'), ('manual', 'Manual'), ('cvt', 'CVT'), ('dct', 'Dual clutch'))
BODY = (('sedan', 'Sedan'), ('suv', 'SUV / 4x4'), ('hatch', 'Hatchback'), ('pickup', 'Pick-up'), ('van', 'Van / LCV'), ('truck', 'Truck / HCV'),
        ('bus', 'Bus'), ('coupe', 'Coupe'), ('bike', 'Motorcycle'))
EMIRATES = (('DXB', 'Dubai'), ('AUH', 'Abu Dhabi'), ('SHJ', 'Sharjah'), ('AJM', 'Ajman'), ('UAQ', 'Umm Al Quwain'), ('RAK', 'Ras Al Khaimah'),
            ('FUJ', 'Fujairah'), ('OTH', 'Other country'))
APPT_STATUS = (('requested', 'Requested'), ('confirmed', 'Confirmed'), ('arrived', 'Arrived – job opened'), ('no_show', 'No show'), ('cancelled', 'Cancelled'))
SOURCES = (('walk_in', 'Walk-in'), ('phone', 'Phone'), ('online', 'Online booking'), ('whatsapp', 'WhatsApp'), ('reminder', 'Service reminder'), ('fleet', 'Fleet contract'),
           ('insurance', 'Insurance company'))
JOB_TYPES = (('service', 'Periodic service'), ('repair', 'Mechanical / electrical repair'), ('body', 'Body and paint (accident)'), ('tyres', 'Tyres and alignment'),
             ('ac', 'A/C'), ('diagnosis', 'Diagnosis only'), ('warranty', 'Warranty'), ('pdi', 'Pre-delivery / pre-purchase inspection'))
JOB_STATUS = (('checkin', 'Checked in'), ('inspection', 'Inspection'), ('estimate', 'Estimate'), ('approval', 'Waiting for customer approval'),
              ('approved', 'Approved'), ('in_progress', 'In progress'), ('parts', 'Waiting for parts'), ('hold', 'On hold'), ('qc', 'Quality check'),
              ('ready', 'Ready for pickup'), ('delivered', 'Delivered'), ('cancelled', 'Cancelled'))
OPEN = ('checkin', 'inspection', 'estimate', 'approval', 'approved', 'in_progress', 'parts', 'hold', 'qc', 'ready')
PRIORITY = (('normal', 'Normal'), ('urgent', 'Urgent'), ('vip', 'VIP / fleet SLA'))
FUEL_LEVEL = (('e', 'Empty'), ('q', '1/4'), ('h', '1/2'), ('t', '3/4'), ('f', 'Full'))
LINE_KINDS = (('labour', 'Labour'), ('part', 'Part'), ('other', 'Consumables / other'), ('sublet', 'Sublet (outside work)'))
LINE_STATUS = (('proposed', 'Proposed'), ('approved', 'Approved'), ('declined', 'Declined by the customer'), ('done', 'Done'))
PAYER = (('customer', 'Customer'), ('insurer', 'Insurance'), ('warranty', 'Warranty / goodwill'))
CLAIM_STATUS = (('', '–'), ('submitted', 'Submitted'), ('survey', 'Survey done'), ('approved', 'Approved'), ('supplement', 'Supplement requested'),
                ('rejected', 'Rejected'), ('invoiced', 'Invoiced to insurer'), ('paid', 'Paid'))
RAG = (('green', 'OK'), ('amber', 'Needs attention soon'), ('red', 'Needs work now'), ('na', 'Not checked'))
CHECK_KINDS = (('checkin', 'Check-in'), ('inspection', 'Multi-point inspection'), ('qc', 'Quality check'), ('delivery', 'Delivery'))
BAY_KINDS = (('general', 'General repair'), ('service', 'Express service'), ('lift', 'Two-post lift'), ('alignment', 'Alignment'), ('paint', 'Paint booth'),
             ('body', 'Body shop'), ('wash', 'Wash and detailing'), ('ev', 'EV / high voltage'), ('diag', 'Diagnosis'))
REMINDER_STATUS = (('due', 'Due'), ('sent', 'Reminder sent'), ('booked', 'Booked'), ('done', 'Serviced'), ('skipped', 'Skipped'))
CHANNELS = (('whatsapp', 'WhatsApp'), ('sms', 'SMS'), ('email', 'E-mail'))
EVENTS = (('checkin', 'Vehicle checked in'), ('estimate', 'Estimate ready for approval'), ('approved', 'Estimate approved'), ('parts', 'Waiting for parts'),
          ('ready', 'Ready for pickup'), ('delivered', 'Delivered – thank you'), ('feedback', 'Feedback request'), ('reminder', 'Service reminder'),
          ('appointment', 'Appointment confirmed'),
          ('expiry', 'Mulkiya / insurance / warranty expiring'), ('recall', 'Recall campaign'), ('payment', 'Payment link'), ('portal', 'Customer portal link'),
          ('booking', 'Online booking received'))   # v1.105.2
TIME_STATUS = (('running', 'Running'), ('paused', 'Paused'), ('done', 'Stopped'))


class GarageSettings(AppSettingsBase):
    currency = models.CharField(max_length=3, default='AED')
    labour_rate = models.DecimalField('labour rate per hour (sold)', default=250, **MONEY)
    warehouse = models.ForeignKey('ZeoInventory.Warehouse', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                  verbose_name='parts store (Inventory)')
    labour_tax = models.CharField('VAT code of labour', max_length=15, default='SR')
    approval_needed = models.BooleanField('work starts only after the customer approved the estimate', default=True)
    approval_above = models.DecimalField('… for estimates above (0: always)', default=0, **MONEY)
    invoice_at = models.CharField('invoice', max_length=10, choices=(('ready', 'When the vehicle is ready'), ('delivery', 'At delivery')), default='delivery')
    release_with_balance = models.BooleanField('allow delivery with a balance due (manager)', default=False)
    service_km = models.PositiveIntegerField('next service after (km)', default=10000)
    service_months = models.PositiveSmallIntegerField('next service after (months)', default=6)

    remind_days = models.PositiveSmallIntegerField('send the service reminder (days before)', default=7)
    feedback = models.BooleanField('ask for feedback after delivery', default=True)
    review_link = models.CharField('Google review link', max_length=255, blank=True)
    whatsapp_number = models.CharField('WhatsApp number of the workshop', max_length=30, blank=True)
    slot_minutes = models.PositiveSmallIntegerField('appointment slot (minutes)', default=30)
    open_from = models.TimeField('workshop opens', null=True, blank=True)
    open_to = models.TimeField('workshop closes', null=True, blank=True)
    # v1.105.2 costing: work in progress until the invoice, then cost of sales
    use_wip = models.BooleanField('parts, labour and sublet go to work in progress until the job is invoiced', default=True)
    wip_account = models.CharField('work in progress – labour and sublet (account)', max_length=20, default='1455')
    cogs_parts_account = models.CharField('cost of parts sold (account)', max_length=20, default='5000')
    cogs_labour_account = models.CharField('cost of labour sold (account)', max_length=20, default='5050')
    cogs_sublet_account = models.CharField('cost of sublet work (account)', max_length=20, default='5060')
    labour_applied_account = models.CharField('labour applied to jobs (account, credit)', max_length=20, default='6105')
    rework_account = models.CharField('cancelled / rework cost not billed (account)', max_length=20, default='5070')
    warranty_income_account = models.CharField('warranty claims recovered (account)', max_length=20, default='4180')
    # v1.105.2 the customer online
    payment_link = models.CharField('online payment link', max_length=300, blank=True, help_text='Your gateway link with {amount} {ref} {name}')
    booking_on = models.BooleanField('online booking page', default=True)
    booking_days = models.PositiveSmallIntegerField('bookings up to (days ahead)', default=30)
    portal_on = models.BooleanField('customer portal and approval links', default=True)
    # v1.105.2 workshop
    comeback_days = models.PositiveSmallIntegerField('a return within (days) is a comeback', default=30)
    comeback_km = models.PositiveIntegerField('… or within (km)', default=1000)
    expiry_days = models.PositiveSmallIntegerField('warn before Mulkiya / insurance / warranty expiry (days)', default=30)
    loan_fee = models.DecimalField('courtesy car fee per day (0: free)', default=0, **MONEY)
    public_url = models.CharField('public address of ZEO for the customer links', max_length=200, blank=True, help_text='https://erp.example.com – kept from the first link made')

    class Meta:   # v1.105.2 the roles' rights (as Manufacturing and Job Costing) – before, the role groups had no rights and only administrators could use the Garage
        permissions = [(k, f'Garage role: {v}') for k, v in ROLES]


class GarageSequence(SequenceBase):
    pass


class GarageEvent(EventBase):
    pass


class GarageFile(FileBase):
    pass


# ------------------------------------------------------------------ set-up (packs)
class Brand(PackItem):
    name = models.CharField(max_length=60)
    country = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class CarModel(PackItem):
    brand = models.ForeignKey(Brand, on_delete=models.CASCADE, related_name='models')
    name = models.CharField(max_length=60)
    body = models.CharField(max_length=8, choices=BODY, blank=True)

    class Meta:
        ordering = ['brand__name', 'name']

    def __str__(self):
        return f'{self.brand} {self.name}'


class Skill(PackItem):
    name = models.CharField(max_length=60)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Service(PackItem):
    """a labour operation with its standard hours (flat rate) – what the estimate and the technician's efficiency are measured on"""
    code = models.CharField(max_length=20, blank=True)
    name = models.CharField(max_length=120)
    name_ar = models.CharField('name in Arabic', max_length=120, blank=True)
    category = models.CharField(max_length=40, blank=True, help_text='Engine, brakes, A/C, electrical, body …')
    hours = models.DecimalField('standard hours', default=1, max_digits=8, decimal_places=2)
    price = models.DecimalField('fixed price (0: hours × labour rate)', default=0, **MONEY)
    skill = models.ForeignKey(Skill, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    keywords = models.CharField('words in a customer concern that suggest it', max_length=255, blank=True,
                                help_text='Comma separated: "brake noise, squeal, grinding"')
    parts = models.JSONField('usual parts', default=list, blank=True, help_text='[{product, qty}]')

    class Meta:
        ordering = ['category', 'name']

    def __str__(self):
        return f'{self.code} {self.name}'.strip()


class Package(PackItem):
    """a fixed-price service package (minor / major service, A/C service …) by brand or for every vehicle"""
    name = models.CharField(max_length=120)
    brands = models.ManyToManyField(Brand, blank=True, related_name='+')
    interval_km = models.PositiveIntegerField('every (km)', null=True, blank=True)
    interval_months = models.PositiveSmallIntegerField('every (months)', null=True, blank=True)
    price = models.DecimalField('package price (0: sum of the lines)', default=0, **MONEY)
    lines = models.JSONField(default=list, blank=True, help_text='[{kind, service, product, description, qty, hours, price}]')

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Bay(PackItem):
    code = models.CharField(max_length=12)
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=10, choices=BAY_KINDS, default='general')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class Technician(models.Model):
    employee = models.OneToOneField(EMP, on_delete=models.CASCADE, related_name='+')
    skills = models.ManyToManyField(Skill, blank=True, related_name='+')
    cost_rate = models.DecimalField('cost per hour', default=0, **MONEY)
    incentive = models.DecimalField('incentive % of labour sold', default=0, max_digits=6, decimal_places=2)
    target_efficiency = models.DecimalField('target efficiency %', default=85, max_digits=6, decimal_places=2)
    bay = models.ForeignKey(Bay, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='usual bay')
    pin_hash = models.CharField('technician screen PIN (hashed)', max_length=128, blank=True)   # v1.105.2
    week_hours = models.DecimalField('hours a week (planner)', default=48, max_digits=6, decimal_places=2)   # v1.105.2
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['employee__emp_first_name']

    def __str__(self):
        e = self.employee
        return f'{e.emp_first_name} {e.emp_last_name or ""}'.strip()


class Checklist(PackItem):
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=10, choices=CHECK_KINDS, default='inspection')
    items = models.JSONField(default=list, blank=True, help_text='[{group, item}]')

    class Meta:
        ordering = ['kind', 'name']

    def __str__(self):
        return self.name


class FaultCode(PackItem):
    code = models.CharField('fault code (DTC)', max_length=10)
    name = models.CharField(max_length=160)
    system = models.CharField(max_length=30, blank=True)
    services = models.ManyToManyField(Service, blank=True, related_name='+', verbose_name='suggested work')

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} – {self.name}'


class Template(PackItem):
    event = models.CharField(max_length=12, choices=EVENTS)
    channel = models.CharField(max_length=10, choices=CHANNELS, default='whatsapp')
    text = models.TextField(help_text='{customer} {vehicle} {plate} {job} {total} {link} {workshop} {date}')
    text_ar = models.TextField('text in Arabic', blank=True)

    class Meta:
        ordering = ['event']

    def __str__(self):
        return f'{self.get_event_display()} ({self.get_channel_display()})'


class FleetContract(models.Model):
    """a fleet or corporate customer: its own labour rate, a parts discount, monthly invoicing and the vehicles under contract"""
    customer = models.OneToOneField(PARTNER, on_delete=models.CASCADE, related_name='+')
    labour_rate = models.DecimalField('labour rate per hour (0: the standard)', default=0, **MONEY)
    parts_discount = models.DecimalField('parts discount %', default=0, max_digits=6, decimal_places=2)
    monthly = models.BooleanField('one invoice a month for all its jobs', default=True)
    approval_limit = models.DecimalField('jobs up to this amount need no approval', default=0, **MONEY)
    contact = models.CharField('fleet manager', max_length=80, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['customer__name']

    def __str__(self):
        return str(self.customer)


# ------------------------------------------------------------------ vehicles and appointments
class Vehicle(models.Model):
    number = models.CharField(max_length=20, blank=True)
    plate = models.CharField('plate number', max_length=20)
    plate_code = models.CharField('plate code', max_length=6, blank=True)
    plate_emirate = models.CharField('emirate', max_length=3, choices=EMIRATES, default='DXB')
    customer = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='owner / customer')
    driver = models.CharField('driver (fleet)', max_length=80, blank=True)
    driver_phone = models.CharField(max_length=30, blank=True)
    brand = models.ForeignKey(Brand, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    model = models.ForeignKey(CarModel, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    vin = models.CharField('VIN / chassis no.', max_length=30, blank=True)
    engine_no = models.CharField('engine no.', max_length=30, blank=True)
    colour = models.CharField(max_length=30, blank=True)
    fuel = models.CharField(max_length=8, choices=FUELS, default='petrol')
    gearbox = models.CharField(max_length=10, choices=GEARS, default='automatic')
    odometer = models.PositiveIntegerField('last odometer (km)', default=0)
    registration_expiry = models.DateField('Mulkiya expiry', null=True, blank=True)
    insurer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='insurance company')
    policy_no = models.CharField('policy no.', max_length=40, blank=True)
    insurance_expiry = models.DateField(null=True, blank=True)
    warranty_until = models.DateField('warranty until', null=True, blank=True)
    last_service = models.DateField(null=True, blank=True)
    next_service_date = models.DateField(null=True, blank=True)
    next_service_km = models.PositiveIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['plate']

    def __str__(self):
        return f'{self.plate_code} {self.plate} {self.brand or ""} {self.model.name if self.model_id else ""}'.replace('  ', ' ').strip()


class Appointment(models.Model):
    number = models.CharField(max_length=20, blank=True)
    date = models.DateField()
    time = models.TimeField(null=True, blank=True)
    customer = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    phone = models.CharField(max_length=30, blank=True)
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name='appointments')
    vehicle_text = models.CharField('vehicle (not registered yet)', max_length=120, blank=True)
    job_type = models.CharField(max_length=10, choices=JOB_TYPES, default='service')
    package = models.ForeignKey(Package, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    concern = models.TextField('what the customer says', blank=True)
    source = models.CharField(max_length=10, choices=SOURCES, default='phone')
    bay = models.ForeignKey(Bay, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    advisor = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    pickup = models.BooleanField('pick-up and drop', default=False)
    status = models.CharField(max_length=10, choices=APPT_STATUS, default='requested')
    job = models.ForeignKey('Job', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['date', 'time']

    def __str__(self):
        return self.number or 'Appointment'


# ------------------------------------------------------------------ the job card
class Job(models.Model):
    number = models.CharField('job card', max_length=20, blank=True)
    date = models.DateField()
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    customer = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='jobs')
    appointment = models.ForeignKey(Appointment, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    job_type = models.CharField(max_length=10, choices=JOB_TYPES, default='service')
    priority = models.CharField(max_length=8, choices=PRIORITY, default='normal')
    concern = models.TextField('customer concern', blank=True)
    diagnosis = models.TextField('advisor / technician findings', blank=True)
    advisor = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='service advisor')
    technicians = models.ManyToManyField(Technician, blank=True, related_name='jobs')
    bay = models.ForeignKey(Bay, null=True, blank=True, on_delete=models.SET_NULL, related_name='jobs')
    status = models.CharField(max_length=12, choices=JOB_STATUS, default='checkin')
    hold_reason = models.CharField(max_length=200, blank=True)
    promised = models.DateTimeField('promised delivery', null=True, blank=True)
    # check-in
    odometer_in = models.PositiveIntegerField('odometer in (km)', default=0)
    fuel_in = models.CharField('fuel level in', max_length=1, choices=FUEL_LEVEL, default='h')
    keys = models.BooleanField('keys received', default=True)
    spare_key = models.BooleanField('spare key received', default=False)
    belongings = models.CharField('customer belongings in the vehicle', max_length=255, blank=True)
    damage = models.TextField('existing damage / warning lights', blank=True)
    checkin_list = models.JSONField('check-in checklist', default=list, blank=True, help_text='[{group, item, ok, note}]')
    checked_in_at = models.DateTimeField(null=True, blank=True)
    fault_codes = models.ManyToManyField(FaultCode, blank=True, related_name='+', verbose_name='fault codes read (DTC)')
    # estimate and approval
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by_name = models.CharField('approved by (customer)', max_length=80, blank=True)
    approved_via = models.CharField('approved via', max_length=12, blank=True, choices=(('', '–'), ('counter', 'At the counter'), ('phone', 'Phone'),
                                                                                      ('whatsapp', 'WhatsApp'), ('email', 'E-mail'), ('insurer', 'Insurance approval'),
                                                                                      ('link', 'Online approval link')))   # v1.105.2
    # insurance
    is_insurance = models.BooleanField('insurance job', default=False)
    insurer = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='insurance company')
    claim_no = models.CharField('claim no.', max_length=40, blank=True)
    policy_no = models.CharField('policy no.', max_length=40, blank=True)
    accident_date = models.DateField(null=True, blank=True)
    police_report = models.CharField('police report no.', max_length=40, blank=True)
    surveyor = models.CharField(max_length=80, blank=True)
    survey_date = models.DateField(null=True, blank=True)
    claim_status = models.CharField(max_length=10, choices=CLAIM_STATUS, blank=True)
    approved_amount = models.DecimalField('amount approved by the insurer', default=0, **MONEY)
    excess = models.DecimalField('customer excess (deductible)', default=0, **MONEY)
    # money
    labour = models.DecimalField(default=0, **MONEY)
    parts = models.DecimalField(default=0, **MONEY)
    other = models.DecimalField('consumables and sublet', default=0, **MONEY)
    net = models.DecimalField('net (before VAT)', default=0, **MONEY)
    vat = models.DecimalField('VAT', default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    customer_share = models.DecimalField('customer pays', default=0, **MONEY)
    insurer_share = models.DecimalField('insurer pays', default=0, **MONEY)
    cost_parts = models.DecimalField('parts cost', default=0, **MONEY)
    cost_labour = models.DecimalField('labour cost', default=0, **MONEY)
    cost_other = models.DecimalField('other costs', default=0, **MONEY)
    margin = models.DecimalField(default=0, **MONEY)
    sold_hours = models.DecimalField(default=0, max_digits=10, decimal_places=2)
    clocked_hours = models.DecimalField(default=0, max_digits=10, decimal_places=2)
    invoice_numbers = models.CharField(max_length=120, blank=True)
    invoiced = models.DecimalField(default=0, **MONEY)
    parts_request = models.CharField('parts requested (Purchase)', max_length=60, blank=True)
    fleet_monthly = models.BooleanField('on the monthly fleet invoice', default=False)
    # delivery
    ready_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    odometer_out = models.PositiveIntegerField('odometer out (km)', null=True, blank=True)
    handed_to = models.CharField('handed over to', max_length=80, blank=True)
    released_with_balance = models.BooleanField(default=False)
    next_service_date = models.DateField(null=True, blank=True)
    next_service_km = models.PositiveIntegerField(null=True, blank=True)
    rating = models.PositiveSmallIntegerField('customer rating (1–5)', null=True, blank=True)
    feedback = models.TextField('customer feedback', blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    # v1.105.2 costing in the books
    wip_parts = models.DecimalField('parts in work in progress', default=0, **MONEY)
    wip_labour = models.DecimalField('labour in work in progress', default=0, **MONEY)
    wip_sublet = models.DecimalField('sublet in work in progress', default=0, **MONEY)
    cost_tagged = models.DecimalField('other costs tagged to the job (journals, bills, expenses)', default=0, **MONEY)
    cost_entry = models.CharField('cost of sales entry', max_length=60, blank=True)
    advance = models.DecimalField('advance received', default=0, **MONEY)
    depreciation = models.DecimalField('depreciation / betterment the insurer deducts (customer pays)', default=0, **MONEY)
    # v1.105.2 the customer online and signatures
    public_token = models.CharField(max_length=48, blank=True, db_index=True)
    estimate_sent_at = models.DateTimeField(null=True, blank=True)
    signature_in = models.TextField('customer signature at check-in', blank=True)
    signed_in_by = models.CharField(max_length=80, blank=True)
    signature_out = models.TextField('customer signature at delivery', blank=True)
    signed_out_by = models.CharField(max_length=80, blank=True)
    signature_approval = models.TextField('signature on the approval', blank=True)
    # v1.105.2 workshop
    comeback_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='comebacks', verbose_name='comeback of job')
    is_comeback = models.BooleanField('comeback (repeat repair)', default=False)
    comeback_reason = models.CharField(max_length=200, blank=True)
    old_parts = models.CharField('old parts', max_length=10, blank=True, choices=(('', '–'), ('customer', 'Returned to the customer'), ('dispose', 'Disposed'),
                                                                               ('core', 'Core returned to the supplier'), ('warranty', 'Kept for the warranty claim')))

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Job card'


class JobLine(models.Model):
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='lines')
    kind = models.CharField(max_length=7, choices=LINE_KINDS, default='labour')
    service = models.ForeignKey(Service, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    product = models.ForeignKey(PRODUCT, null=True, blank=True, on_delete=models.PROTECT, related_name='+', verbose_name='part')
    description = models.CharField(max_length=255, blank=True)
    qty = models.DecimalField('quantity / hours', default=1, **QTY)
    price = models.DecimalField(default=0, max_digits=18, decimal_places=4)
    discount = models.DecimalField('discount %', default=0, max_digits=6, decimal_places=2)
    tax_code = models.CharField('VAT code', max_length=15, blank=True)
    net = models.DecimalField(default=0, **MONEY)
    vat = models.DecimalField(default=0, **MONEY)
    payer = models.CharField(max_length=9, choices=PAYER, default='customer')
    status = models.CharField(max_length=9, choices=LINE_STATUS, default='proposed')
    technician = models.ForeignKey(Technician, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    issued = models.DecimalField('parts issued', default=0, **QTY)
    unit_cost = models.DecimalField(default=0, max_digits=18, decimal_places=4)
    from_inspection = models.BooleanField('from the inspection', default=False)
    suggested = models.BooleanField('suggested work', default=False)
    # v1.105.2 sublet (outside work) and cores
    supplier = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='sublet supplier')
    cost = models.DecimalField('sublet cost (net)', default=0, **MONEY)
    sublet_order = models.CharField('sublet order', max_length=30, blank=True)
    sublet_bill = models.CharField('supplier bill', max_length=30, blank=True)
    core_charge = models.DecimalField('core charge (refundable)', default=0, **MONEY)
    core_status = models.CharField(max_length=9, blank=True, choices=(('', '–'), ('due', 'Core due to the supplier'), ('returned', 'Core returned'), ('credited', 'Core credited')))
    supplement = models.PositiveSmallIntegerField('insurance supplement no.', default=0)

    class Meta:
        ordering = ['job', 'id']

    def __str__(self):
        return self.description or str(self.service or self.product or '')


class Inspection(models.Model):
    """digital multi-point inspection: every item green / amber / red with a note and the photos (files of the record)"""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='inspections')
    checklist = models.ForeignKey(Checklist, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    date = models.DateField()
    inspector = models.ForeignKey(Technician, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    results = models.JSONField(default=list, blank=True, help_text='[{group, item, status (green / amber / red / na), note}]')
    tyres = models.JSONField('tyres (tread mm, pressure psi)', default=list, blank=True, help_text='[{position, tread, pressure, note}]')
    summary = models.TextField(blank=True)
    done = models.BooleanField(default=False)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return f'Inspection {self.job}'


class TimeLog(models.Model):
    """the technician's clock on a job (start, pause, stop) – clocked hours against the sold hours"""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='times')
    line = models.ForeignKey(JobLine, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='labour line')
    technician = models.ForeignKey(Technician, on_delete=models.PROTECT, related_name='times')
    start = models.DateTimeField()
    end = models.DateTimeField(null=True, blank=True)
    hours = models.DecimalField(default=0, max_digits=8, decimal_places=2)
    status = models.CharField(max_length=8, choices=TIME_STATUS, default='running')
    pause_reason = models.CharField(max_length=80, blank=True)
    cost = models.DecimalField('labour cost posted', default=0, **MONEY)   # v1.105.2
    entry = models.CharField('journal entry', max_length=30, blank=True)

    class Meta:
        ordering = ['-start']


class Reminder(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='reminders')
    due_date = models.DateField(null=True, blank=True)
    due_km = models.PositiveIntegerField(null=True, blank=True)
    reason = models.CharField(max_length=120, default='Periodic service')
    kind = models.CharField(max_length=10, default='service', choices=(('service', 'Periodic service'), ('mulkiya', 'Mulkiya (registration) expiry'),   # v1.105.2
                                                                     ('insurance', 'Insurance expiry'), ('warranty', 'Warranty expiry'), ('recall', 'Recall campaign')))
    recall = models.ForeignKey('Recall', null=True, blank=True, on_delete=models.SET_NULL, related_name='reminders')
    status = models.CharField(max_length=8, choices=REMINDER_STATUS, default='due')
    sent_at = models.DateTimeField(null=True, blank=True)
    appointment = models.ForeignKey(Appointment, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['due_date']


class Message(models.Model):
    """a WhatsApp / SMS / e-mail to the customer – prepared from the template, opened in WhatsApp (link) or sent"""
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.CASCADE, related_name='messages')
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    event = models.CharField(max_length=12, choices=EVENTS)
    channel = models.CharField(max_length=10, choices=CHANNELS, default='whatsapp')
    to = models.CharField(max_length=60, blank=True)
    text = models.TextField()
    link = models.CharField('WhatsApp link', max_length=600, blank=True)
    status = models.CharField(max_length=10, choices=(('prepared', 'Prepared'), ('sent', 'Sent'), ('failed', 'Failed')), default='prepared')
    at = models.DateTimeField(auto_now_add=True)
    by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-at']


# ====================================================================== v1.105.2 the gaps of the garage
class EstimateVersion(models.Model):
    """the estimate as it was sent: the first one and every insurance supplement, with what the insurer approved and deducted"""
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='versions')
    no = models.PositiveSmallIntegerField('version', default=0, help_text='0: the original estimate, 1, 2 …: supplements')
    date = models.DateField()
    lines = models.JSONField(default=list, blank=True)
    net = models.DecimalField(default=0, **MONEY)
    vat = models.DecimalField(default=0, **MONEY)
    total = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, default='sent', choices=(('sent', 'Sent'), ('approved', 'Approved'), ('partial', 'Approved in part'), ('rejected', 'Rejected')))
    approved = models.DecimalField('approved by the insurer', default=0, **MONEY)
    depreciation = models.DecimalField('depreciation / betterment deducted', default=0, **MONEY)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['job', 'no']
        unique_together = ('job', 'no')

    def __str__(self):
        return f'{self.job} – ' + ('estimate' if not self.no else f'supplement {self.no}')


class WarrantyClaim(models.Model):
    """warranty work claimed back from the manufacturer (dealer warranty) or the parts supplier"""
    number = models.CharField(max_length=20, blank=True)
    job = models.ForeignKey(Job, on_delete=models.PROTECT, related_name='warranty_claims')
    claim_from = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+', verbose_name='claimed from (manufacturer / supplier)')
    date = models.DateField()
    reference = models.CharField('their claim reference', max_length=60, blank=True)
    lines = models.JSONField(default=list, blank=True)
    labour = models.DecimalField(default=0, **MONEY)
    parts = models.DecimalField(default=0, **MONEY)
    claimed = models.DecimalField(default=0, **MONEY)
    approved = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, default='draft', choices=(('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'),
                                                                      ('rejected', 'Rejected'), ('invoiced', 'Invoiced'), ('paid', 'Paid')))
    invoice_number = models.CharField(max_length=30, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Warranty claim'


class Advance(models.Model):
    """an advance or deposit from the customer on a job – a receipt on account in Accounting, set against the invoice"""
    number = models.CharField(max_length=20, blank=True)
    job = models.ForeignKey(Job, on_delete=models.PROTECT, related_name='advances')
    date = models.DateField()
    amount = models.DecimalField(**MONEY)
    method = models.CharField(max_length=10, default='card', choices=(('cash', 'Cash'), ('card', 'Card'), ('transfer', 'Bank transfer'), ('online', 'Online payment')))
    journal_id = models.IntegerField('cash / bank account (Accounting)', null=True, blank=True)
    reference = models.CharField(max_length=60, blank=True)
    receipt = models.CharField('receipt (Accounting)', max_length=30, blank=True)
    applied = models.DecimalField('set against invoices', default=0, **MONEY)
    status = models.CharField(max_length=10, default='received', choices=(('reported', 'Reported online – to confirm'), ('received', 'Received'),
                                                                         ('applied', 'Set against the invoice'), ('refunded', 'Refunded')))

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return self.number or 'Advance'


class LoanCar(models.Model):
    """a courtesy (loan) car of the workshop"""
    plate = models.CharField(max_length=20)
    name = models.CharField('make and model', max_length=80)
    odometer = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, default='free', choices=(('free', 'Available'), ('out', 'With a customer'), ('service', 'In service')))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['plate']

    def __str__(self):
        return f'{self.plate} {self.name}'


class LoanOut(models.Model):
    number = models.CharField(max_length=20, blank=True)
    car = models.ForeignKey(LoanCar, on_delete=models.PROTECT, related_name='loans')
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name='loans')
    customer = models.ForeignKey(PARTNER, on_delete=models.PROTECT, related_name='+')
    licence = models.CharField('driving licence no.', max_length=40, blank=True)
    out_at = models.DateTimeField()
    due_back = models.DateField(null=True, blank=True)
    km_out = models.PositiveIntegerField(default=0)
    fuel_out = models.CharField(max_length=1, choices=FUEL_LEVEL, default='f')
    back_at = models.DateTimeField(null=True, blank=True)
    km_back = models.PositiveIntegerField(null=True, blank=True)
    fuel_back = models.CharField(max_length=1, choices=FUEL_LEVEL, blank=True)
    damage = models.CharField(max_length=200, blank=True)
    fines = models.DecimalField('traffic fines / Salik', default=0, **MONEY)
    days = models.PositiveSmallIntegerField(default=0)
    fee = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=6, default='out', choices=(('out', 'Out'), ('back', 'Returned')))

    class Meta:
        ordering = ['-out_at']

    def __str__(self):
        return self.number or 'Courtesy car'


class TyreStorage(models.Model):
    """the customer's tyres kept by the workshop (tyre hotel)"""
    number = models.CharField(max_length=20, blank=True)
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='tyre_storage')
    tyres = models.CharField('tyres (size, brand, qty)', max_length=160)
    location = models.CharField('rack / location', max_length=40, blank=True)
    tread = models.CharField('tread (mm)', max_length=40, blank=True)
    date_in = models.DateField()
    date_out = models.DateField(null=True, blank=True)
    fee = models.DecimalField('storage fee', default=0, **MONEY)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=8, default='stored', choices=(('stored', 'In storage'), ('out', 'Handed back')))

    class Meta:
        ordering = ['-date_in']

    def __str__(self):
        return self.number or 'Tyre storage'


class Recall(models.Model):
    """a manufacturer recall or service campaign: the vehicles it covers get a reminder"""
    code = models.CharField('campaign code', max_length=30)
    title = models.CharField(max_length=160)
    brand = models.ForeignKey(Brand, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    model = models.ForeignKey(CarModel, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    year_from = models.PositiveSmallIntegerField(null=True, blank=True)
    year_to = models.PositiveSmallIntegerField(null=True, blank=True)
    vin_prefix = models.CharField('VIN starts with', max_length=17, blank=True)
    service = models.ForeignKey(Service, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='the work')
    claim_from = models.ForeignKey(PARTNER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name='claimed from (manufacturer)')
    valid_to = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.code} {self.title}'


class CustomerLink(models.Model):
    """the customer's portal key (the link is the key, like the estimate approval link)"""
    customer = models.OneToOneField(PARTNER, on_delete=models.CASCADE, related_name='+')
    token = models.CharField(max_length=48, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(null=True, blank=True)
