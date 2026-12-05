"""
ZEO Projects (v1.14.0) – IT service management on top of ZEO: customers, support tickets with SLA,
AMC contracts, development requests, project delivery extras (milestones, change requests, risks) and a
customer portal.

Existing ZEO tables are not changed. Projects, tasks and timesheets stay in ProjectManagement / ProjectControl;
everything new lives here. Rows of other apps are referenced by integer id where the other app has no committed
migrations of its own (project_id, task_id), and by foreign key for employees, users and branches (the same way
ProjectManagement does).

Tables
* ProjectsSettings     – one row: numbering, business hours, reminders, portal and mailbox settings
* Customer / Contact   – customer companies and their people (a contact may get a portal login)
* ServiceProduct       – what is supported: Odoo, Sage, Microsoft 365, hosting, network …
* SupportTeam          – ERP, Development, Infrastructure, HR/Payroll … with members and a lead
* IssueCategory        – bug, configuration, training, development, infrastructure …
* SLAPolicy / SLATarget – response and resolution targets per priority
* AMCContract          – maintenance agreement: coverage, hours, SLA, billing, renewal (versions via previous)
* AMCBilling           – planned / invoiced / paid instalments of a contract
* Ticket               – support ticket with stage, SLA clock, AMC coverage and billing status
* TicketMessage / TicketFile – conversation (public or internal) and files
* TicketEvent          – readable history of a ticket
* WorkLog              – time spent on a ticket (remote / onsite, billable, travel and other charges, approval)
* DevRequest           – development request raised from a ticket: technical → commercial → customer approval → task
* ProjectProfile       – customer, type, references, scope and deliverables of a ZEO project
* Milestone            – deliverable, planned date, customer acceptance (UAT sign-off) and invoicing
* ChangeRequest        – scope additions with internal and customer approval
* ProjectRisk          – risks and issues
* ProjectExpense       – third-party and other project costs (for profitability)
* TaskDetail           – task extras: acceptance criteria, reviewer, priority, blockers, dependencies, progress
* PlanTemplate / PlanTemplateLine – reusable project plans per product or project type (v1.15.0)
* TaskFile             – attachments on project tasks and sub-tasks (v1.15.0)
* NotificationSetting  – which e-mails and to-dos are sent: company default, per customer, per user (v1.15.0)
"""
from decimal import Decimal

from django.conf import settings
from ZeoAdmin.approval_defaults import approval_on   # v1.88.0 (#203) approval switches start off in a new company
from django.db import models

ZERO = Decimal('0.00')
USER = settings.AUTH_USER_MODEL
EMP = 'EmpManagement.emp_master'
BRANCH = 'OrganisationManager.brnch_mstr'

# v1.67.13 (service)
SITE_TYPES = (('office', 'Office'), ('villa', 'Villa'), ('building', 'Building'), ('tower', 'Tower'), ('warehouse', 'Warehouse'),
              ('factory', 'Factory'), ('shop', 'Shop'), ('hotel', 'Hotel'), ('hospital', 'Hospital'), ('school', 'School'),
              ('other', 'Other'))
EQUIPMENT_STATUS = (('in_service', 'In service'), ('under_repair', 'Under repair'), ('out_of_service', 'Out of service'),
                    ('removed', 'Removed'))
PARTS_COVER = (('none', 'Not included'), ('included', 'Included'), ('limit', 'Included up to a limit'))
COVER_SCOPE = (('all', 'All equipment of the covered sites'), ('categories', 'Equipment of chosen categories'),
               ('selected', 'Selected equipment only'))
TICKET_KINDS = (('request', 'Request'), ('callout', 'Emergency call-out'), ('visit', 'Preventive visit'),
                # v1.96.0 Job Costing site tickets (made by Job Costing only)
                ('site_query', 'Site query (RFI)'), ('snag', 'Snag'), ('defect', 'Defect'))
COVER_KINDS = (('', '–'), ('covered', 'Covered'), ('warranty', 'Warranty'), ('chargeable', 'Chargeable'), ('internal', 'Internal'))

PRIORITIES = (('low', 'Low'), ('medium', 'Medium'), ('high', 'High'), ('critical', 'Critical'))
PRIORITY_ORDER = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}

TICKET_STAGES = (
    ('new', 'New'),
    ('assigned', 'Assigned'),
    ('in_progress', 'In Progress'),
    ('waiting_customer', 'Waiting for Customer'),
    ('waiting_internal', 'Waiting for Internal Team'),
    ('pending_dev_approval', 'Pending Development Approval'),
    ('under_development', 'Under Development'),
    ('testing', 'Testing'),
    ('resolved', 'Resolved'),
    ('closed', 'Closed'),
    ('reopened', 'Reopened'),
)
OPEN_STAGES = ('new', 'assigned', 'in_progress', 'waiting_customer', 'waiting_internal', 'pending_dev_approval',
               'under_development', 'testing', 'reopened')
DONE_STAGES = ('resolved', 'closed')
# stages that pause the resolution clock (the ball is with the customer)
PAUSE_STAGES = ('waiting_customer',)

CHANNELS = (('portal', 'Customer portal'), ('internal', 'Employee helpdesk'), ('email', 'E-mail'),
            ('manual', 'Entered by support'), ('web', 'Website form'), ('api', 'API'), ('phone', 'Phone'),
            ('whatsapp', 'WhatsApp'), ('walk_in', 'Walk-in / visit'), ('teams', 'Teams / video call'), ('chat', 'Live chat'))
# v1.15.0 work approval: tickets not covered by an AMC, and time beyond the hours limit
APPROVAL_STATUS = (('none', 'Not needed'), ('pending', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected'))
APPROVAL_REASONS = (('not_covered', 'Not covered by an AMC'), ('over_hours', 'Extra hours'))
BILLABLE = (('amc', 'AMC covered'), ('chargeable', 'Chargeable'), ('warranty', 'Warranty'), ('internal', 'Internal'))
CONTRACT_TYPES = (('comprehensive', 'Comprehensive'), ('non_comprehensive', 'Non-comprehensive'),
                  ('remote', 'Remote only'), ('onsite', 'Onsite'))
BILLING_FREQ = (('annual', 'Annual'), ('half_yearly', 'Half-yearly'), ('quarterly', 'Quarterly'), ('monthly', 'Monthly'))
CONTRACT_STATUS = (('draft', 'Draft'), ('active', 'Active'), ('expiring', 'Expiring'), ('renewed', 'Renewed'),
                   ('expired', 'Expired'), ('cancelled', 'Cancelled'))
RENEWAL_STATUS = (('none', 'Not started'), ('in_progress', 'Follow-up'), ('quoted', 'Quotation sent'),
                  ('won', 'Renewed'), ('lost', 'Lost'))
SUPPORT_TIMING = (('business', 'Business hours'), ('24x7', '24 / 7'))
INVOICE_STATUS = (('planned', 'Planned'), ('pi_to_create', 'PI to create'), ('pi_created', 'PI created'), ('pi_sent', 'PI sent'),
                  ('to_invoice', 'Invoice to create'), ('invoiced', 'Invoiced'), ('partly_paid', 'Partly paid'), ('paid', 'Paid'),
                  ('cancelled', 'Cancelled'))   # v1.67.13 (billing): PI stages and part payment added
PROJECT_TYPES = (('implementation', 'Implementation'), ('customization', 'Customization'), ('migration', 'Migration'),
                 ('integration', 'Integration'), ('infrastructure', 'Infrastructure'), ('consulting', 'Consulting'),
                 ('internal', 'Internal product development'),
                 # v1.106.5 the project types of the other industries (the IT ones above are offered to IT companies only)
                 ('supply_install', 'Supply and installation'), ('installation', 'Installation'), ('fitout', 'Fit-out / construction'),
                 ('service', 'Service / maintenance work'), ('study', 'Study / design'), ('other', 'Other'))
IT_PROJECT_TYPES = ('implementation', 'customization', 'migration', 'integration', 'infrastructure', 'consulting', 'internal')
GENERAL_PROJECT_TYPES = ('supply_install', 'installation', 'fitout', 'service', 'study', 'consulting', 'internal', 'other')
BILLING_METHODS = (('fixed', 'Fixed price'), ('milestone', 'Milestone based'), ('time_and_material', 'Time and material'),
                   ('advance', 'Advance + milestones'), ('non_billable', 'Not billable'))
MILESTONE_STATUS = (('planned', 'Planned'), ('in_progress', 'In progress'), ('ready', 'Ready for acceptance'),
                    ('accepted', 'Accepted'), ('rejected', 'Rejected by customer'))
CR_STATUS = (('draft', 'Draft'), ('submitted', 'Waiting for approval'), ('approved', 'Approved – waiting for customer'),
             ('customer_approved', 'Approved by customer'), ('rejected', 'Rejected'), ('done', 'Done'))
DEV_STATUS = (
    ('submitted', 'Waiting for technical review'),
    ('tech_approved', 'Waiting for commercial approval'),
    ('commercial_approved', 'Waiting for customer approval'),
    ('approved', 'Approved – task created'),
    ('in_progress', 'Under development'),
    ('testing', 'Testing'),
    ('deployed', 'Deployed – waiting for customer confirmation'),
    ('done', 'Done'),
    ('rejected', 'Rejected'),
    ('cancelled', 'Cancelled'),
)
WORKLOG_STATUS = (('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('rejected', 'Rejected'))
RISK_KIND = (('risk', 'Risk'), ('issue', 'Issue'))
LEVEL = (('low', 'Low'), ('medium', 'Medium'), ('high', 'High'))
RISK_STATUS = (('open', 'Open'), ('mitigating', 'Being handled'), ('closed', 'Closed'))



def _co_currency():
    try:   # v1.106.13 (QA 11) the company's currency, not AED in every country
        from CountryPack.services import company_currency_code
        return company_currency_code()
    except Exception:   # noqa: BLE001
        return ''

class ProjectsSettings(models.Model):
    ticket_prefix = models.CharField(max_length=10, default='TKT')
    amc_prefix = models.CharField(max_length=10, default='AMC')
    dev_prefix = models.CharField(max_length=10, default='DR')
    cr_prefix = models.CharField(max_length=10, default='CR')
    project_prefix = models.CharField(max_length=10, default='PRJ')
    customer_prefix = models.CharField(max_length=10, default='CUS')
    number_padding = models.PositiveSmallIntegerField(default=5)
    currency = models.CharField(max_length=3, default='AED')
    timezone = models.CharField(max_length=50, default='Asia/Dubai')
    work_days = models.JSONField(default=list, blank=True, help_text='Weekdays 0=Mon … 6=Sun; empty = Mon–Fri')
    work_start = models.TimeField(default='09:00')
    work_end = models.TimeField(default='18:00')
    holiday_calendar_ids = models.JSONField(default=list, blank=True, help_text='ZEO holiday calendars; empty = all')
    renewal_reminder_days = models.JSONField(default=list, blank=True, help_text='Days before expiry; empty = 90, 60, 30, 0')
    after_expiry_reminder_days = models.PositiveSmallIntegerField(default=7, help_text='Remind again every N days after expiry (0 = never)')
    expiring_window_days = models.PositiveSmallIntegerField(default=30)
    waiting_customer_reminder_days = models.PositiveSmallIntegerField(default=3)
    auto_close_resolved_days = models.PositiveSmallIntegerField(default=7, help_text='0 = never close automatically')
    escalation_minutes = models.PositiveIntegerField(default=60, help_text='Escalate again every N minutes while breached')
    approval_not_covered = models.BooleanField(default=approval_on, help_text='Tickets not covered by an AMC need a manager approval before work starts')
    approval_hours_limit = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('1.00'),
                                               help_text='Time on one ticket beyond this needs approval (0 = no limit)')
    weekly_report_enabled = models.BooleanField(default=True, help_text='E-mail a weekly summary to managers every Monday')
    weekly_report_emails = models.CharField(max_length=500, blank=True, help_text='Comma separated; empty = support managers and management')
    notify_customer = models.BooleanField(default=True)
    portal_enabled = models.BooleanField(default=True)
    portal_url = models.CharField(max_length=255, blank=True, help_text='Address of the portal login page, used in invitation e-mails')
    portal_show_hours = models.BooleanField(default=True, help_text='Customers see used / remaining AMC hours')
    portal_show_invoices = models.BooleanField(default=True)
    default_team = models.ForeignKey('SupportTeam', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    default_sla = models.ForeignKey('SLAPolicy', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # e-mail to ticket (IMAP, read by the scheduled job; no paid service)
    # v1.67.13 (billing): proforma / tax invoices, payments and collection follow-ups
    invoices_made_in = models.CharField(max_length=10, default='zeo', choices=(('zeo', 'ZEO'), ('external', 'External accounting system')))
    default_payment_days = models.PositiveSmallIntegerField(default=30, help_text='Invoice due after N days when the customer has no terms')
    default_vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('5.00'))
    billing_user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                     help_text='Gets the billing to-dos; empty = the project managers / support managers')
    pi_followup_days = models.PositiveSmallIntegerField(default=3, help_text='Follow up a sent PI after N days')
    pi_to_create_days = models.PositiveSmallIntegerField(default=2, help_text='Remind when an item waits N days for its PI or invoice')
    invoice_terms = models.TextField(blank=True, help_text='Printed at the bottom of PIs and invoices (bank details, terms)')
    # v1.67.14 (service releases 3 – 5): field service
    labour_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('150.00'),
                                      help_text='Chargeable hourly rate when the job has no contract rate')
    parts_markup = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('25.00'), help_text='% on the part cost for chargeable parts')
    report_to_customer = models.BooleanField(default=True, help_text='E-mail the service report to the customer when the job is finished')
    ppm_horizon_days = models.PositiveSmallIntegerField(default=30, help_text='Preventive visits are planned this many days ahead')
    mailbox_enabled = models.BooleanField(default=False)
    mailbox_host = models.CharField(max_length=200, blank=True)
    mailbox_port = models.PositiveIntegerField(default=993)
    mailbox_ssl = models.BooleanField(default=True)
    mailbox_user = models.CharField(max_length=200, blank=True)
    mailbox_password = models.CharField(max_length=200, blank=True)
    mailbox_folder = models.CharField(max_length=100, default='INBOX')
    mailbox_last_check = models.DateTimeField(null=True, blank=True)
    mailbox_last_error = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Projects settings'

    @classmethod
    def get(cls):
        obj = cls.objects.order_by('id').first()
        if obj:
            return obj
        try:   # v1.67.23 (GCC invoices): a new company's VAT rate is its country's (SA 15 %, BH 10 %, QA / KW none)
            from .gcc_invoice import default_vat_rate
            cur = _co_currency()
            return cls.objects.create(default_vat_rate=default_vat_rate(), **({'currency': cur} if cur else {}))
        except Exception:   # noqa: BLE001
            return cls.objects.create()


class Sequence(models.Model):
    """Next number per prefix (TKT, AMC, DR …), locked while a number is taken."""
    key = models.CharField(max_length=20, unique=True)
    next_number = models.PositiveIntegerField(default=1)


class Customer(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=200)
    trn = models.CharField('Tax registration number', max_length=30, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    website = models.CharField(max_length=200, blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, blank=True, default='United Arab Emirates')
    email_domains = models.CharField(max_length=300, blank=True, help_text='Comma separated, used to match incoming e-mails')
    payment_days = models.PositiveSmallIntegerField(null=True, blank=True, help_text='v1.67.13 – invoice due after N days; empty = company default')
    account_manager = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_accounts')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_customers')
    default_sla = models.ForeignKey('SLAPolicy', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    partner = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='pj_customers', verbose_name='business partner')   # v1.42.0
    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Contact(models.Model):
    PORTAL_ROLES = (('user', 'Own tickets'), ('manager', 'All company tickets'))
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='contacts')
    name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    designation = models.CharField(max_length=100, blank=True)
    is_primary = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    portal_user = models.OneToOneField(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_contact')
    portal_role = models.CharField(max_length=10, choices=PORTAL_ROLES, default='user')
    portal_can_approve = models.BooleanField(default=False, help_text='May approve milestones, change and development requests')
    created_at = models.DateTimeField(auto_now_add=True)

    partner = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='pj_contacts', verbose_name='business partner')   # v1.42.0
    class Meta:
        ordering = ['customer__name', '-is_primary', 'name']

    def __str__(self):
        return f'{self.name} ({self.customer.name})'


class ServiceProduct(models.Model):
    CATEGORIES = (('erp', 'ERP / business software'), ('microsoft', 'Microsoft'), ('cloud', 'Cloud hosting'),
                  ('network', 'Network'), ('hardware', 'Hardware'), ('custom', 'Custom development'), ('other', 'Other'))
    name = models.CharField(max_length=120, unique=True)
    category = models.CharField(max_length=20, choices=CATEGORIES, default='erp')
    default_team = models.ForeignKey('SupportTeam', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    is_active = models.BooleanField(default=True)

    item = models.ForeignKey('ZeoMasters.Product', null=True, blank=True, on_delete=models.SET_NULL, related_name='pj_services', verbose_name='item (master)')   # v1.43.0 item master
    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class SupportTeam(models.Model):
    name = models.CharField(max_length=100, unique=True)
    lead = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_led_teams')
    members = models.ManyToManyField(EMP, blank=True, related_name='zp_teams')
    email_alias = models.CharField(max_length=200, blank=True, help_text='Incoming e-mails to this address go to the team')
    auto_assign = models.BooleanField(default=True, help_text='Give new tickets to the member with the fewest open tickets')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class IssueCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)
    default_team = models.ForeignKey(SupportTeam, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    needs_development = models.BooleanField(default=False)
    default_billable = models.CharField(max_length=12, choices=BILLABLE, blank=True,
                                        help_text='Empty = AMC covered when the customer has an active AMC')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Issue categories'

    def __str__(self):
        return self.name


class SLAPolicy(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, blank=True)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'SLA policy'
        verbose_name_plural = 'SLA policies'

    def __str__(self):
        return self.name


class SLATarget(models.Model):
    policy = models.ForeignKey(SLAPolicy, on_delete=models.CASCADE, related_name='targets')
    priority = models.CharField(max_length=10, choices=PRIORITIES)
    response_minutes = models.PositiveIntegerField()
    resolution_minutes = models.PositiveIntegerField()
    business_hours = models.BooleanField(default=True, help_text='Count only working hours (24/7 contracts always count all hours)')

    class Meta:
        unique_together = ('policy', 'priority')


class AMCContract(models.Model):
    number = models.CharField(max_length=30, unique=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='contracts')
    title = models.CharField(max_length=200)
    contract_type = models.CharField(max_length=20, choices=CONTRACT_TYPES, default='comprehensive')
    products = models.ManyToManyField(ServiceProduct, blank=True, related_name='contracts')
    start_date = models.DateField()
    end_date = models.DateField()
    value = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO, help_text='Contract amount for the whole term')
    currency = models.CharField(max_length=3, default='AED')
    billing_frequency = models.CharField(max_length=12, choices=BILLING_FREQ, default='annual')
    unlimited_hours = models.BooleanField(default=False)
    included_hours = models.DecimalField(max_digits=8, decimal_places=2, default=ZERO)
    # v1.67.23 (pending 270): the included hours are for the whole term (as before) or for each calendar month – a monthly allowance;
    # hours used over a month's allowance are billed at hourly_rate_outside ("Bill extra hours", ZeoProjects/services.overage)
    hours_period = models.CharField(max_length=6, choices=(('term', 'Whole contract term'), ('month', 'Each month')), default='term')
    onsite_hours = models.DecimalField(max_digits=8, decimal_places=2, default=ZERO, help_text='Part of the included hours that may be onsite (0 = no limit)')
    hourly_rate_outside = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO, help_text='Rate for chargeable work outside the contract')
    sla_policy = models.ForeignKey(SLAPolicy, null=True, blank=True, on_delete=models.SET_NULL, related_name='contracts')
    support_timing = models.CharField(max_length=10, choices=SUPPORT_TIMING, default='business')
    exclusions = models.TextField(blank=True, default='New development, new implementations, hardware replacement, third-party services')
    account_manager = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_contracts')
    status = models.CharField(max_length=12, choices=CONTRACT_STATUS, default='draft')
    previous = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='renewals')
    version = models.PositiveSmallIntegerField(default=1)
    renewal_status = models.CharField(max_length=12, choices=RENEWAL_STATUS, default='none')
    renewal_owner = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_renewals')
    renewal_quote_ref = models.CharField(max_length=60, blank=True)
    renewal_value = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    renewal_note = models.TextField(blank=True)
    lost_reason = models.CharField(max_length=255, blank=True)
    reminders_sent = models.JSONField(default=list, blank=True, help_text='Reminder keys already sent, e.g. "90", "30", "after:2026-10-01"')
    # v1.67.13 (service)
    amc_type = models.ForeignKey('AMCType', null=True, blank=True, on_delete=models.PROTECT, related_name='contracts')
    covered_sites = models.ManyToManyField('CustomerSite', blank=True, related_name='contracts', help_text='Empty = every site of the customer')
    cover_scope = models.CharField(max_length=12, choices=COVER_SCOPE, default='all')
    covered_categories = models.ManyToManyField('EquipmentCategory', blank=True, related_name='contracts')
    covered_equipment = models.ManyToManyField('CustomerEquipment', blank=True, related_name='contracts')
    visits_per_year = models.PositiveSmallIntegerField(default=0)
    callouts_per_year = models.PositiveSmallIntegerField(null=True, blank=True, help_text='Empty = unlimited')
    parts_limit = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text='Per contract year, when parts are included up to a limit')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-start_date', '-id']
        verbose_name = 'AMC contract'
        permissions = [('renew_amccontract', 'Can renew AMC contracts')]

    def __str__(self):
        return f'{self.number} – {self.customer.name}'


class AMCBilling(models.Model):
    contract = models.ForeignKey(AMCContract, on_delete=models.CASCADE, related_name='billing')
    due_date = models.DateField()
    period_label = models.CharField(max_length=60, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    status = models.CharField(max_length=12, choices=INVOICE_STATUS, default='planned')
    invoice_no = models.CharField(max_length=60, blank=True)
    invoice_date = models.DateField(null=True, blank=True)
    paid_date = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['due_date', 'id']


class Ticket(models.Model):
    number = models.CharField(max_length=30, unique=True)
    subject = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.PROTECT, related_name='tickets',
                                 help_text='Empty = internal helpdesk ticket')
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='tickets')
    requester_employee = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_requested_tickets')
    requester_email = models.EmailField(blank=True)
    requester_name = models.CharField(max_length=150, blank=True)
    product = models.ForeignKey(ServiceProduct, null=True, blank=True, on_delete=models.SET_NULL, related_name='tickets')
    contract = models.ForeignKey(AMCContract, null=True, blank=True, on_delete=models.SET_NULL, related_name='tickets')
    category = models.ForeignKey(IssueCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name='tickets')
    priority = models.CharField(max_length=10, choices=PRIORITIES, default='medium')
    channel = models.CharField(max_length=10, choices=CHANNELS, default='manual')
    team = models.ForeignKey(SupportTeam, null=True, blank=True, on_delete=models.SET_NULL, related_name='tickets')
    assigned_to = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_tickets')
    stage = models.CharField(max_length=24, choices=TICKET_STAGES, default='new', db_index=True)
    billable_status = models.CharField(max_length=12, choices=BILLABLE, default='amc')
    covered = models.BooleanField(default=False, help_text='Product and category are covered by the linked AMC')
    coverage_note = models.CharField(max_length=255, blank=True)
    # SLA clock
    sla_policy = models.ForeignKey(SLAPolicy, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    sla_business_hours = models.BooleanField(default=True)
    response_minutes = models.PositiveIntegerField(null=True, blank=True)
    resolution_minutes = models.PositiveIntegerField(null=True, blank=True)
    response_due = models.DateTimeField(null=True, blank=True, db_index=True)
    resolution_due = models.DateTimeField(null=True, blank=True, db_index=True)
    first_response_at = models.DateTimeField(null=True, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    paused_minutes = models.PositiveIntegerField(default=0)
    response_breached = models.BooleanField(default=False)
    resolution_breached = models.BooleanField(default=False, db_index=True)
    escalation_level = models.PositiveSmallIntegerField(default=0)
    last_escalated_at = models.DateTimeField(null=True, blank=True)
    waiting_since = models.DateTimeField(null=True, blank=True)
    waiting_reminded_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)
    reopen_count = models.PositiveSmallIntegerField(default=0)
    approval_status = models.CharField(max_length=10, choices=APPROVAL_STATUS, default='none', db_index=True)
    approval_reason = models.CharField(max_length=12, choices=APPROVAL_REASONS, blank=True)
    approval_requested_hours = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    approved_extra_hours = models.DecimalField(max_digits=7, decimal_places=2, default=ZERO,
                                               help_text='Hours approved beyond the company limit')
    approval_note = models.TextField(blank=True)
    approval_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approval_at = models.DateTimeField(null=True, blank=True)
    satisfaction = models.PositiveSmallIntegerField(null=True, blank=True, help_text='1 – 5')
    satisfaction_note = models.TextField(blank=True)
    # v1.67.13 (service)
    site = models.ForeignKey('CustomerSite', null=True, blank=True, on_delete=models.PROTECT, related_name='tickets')
    equipment = models.ForeignKey('CustomerEquipment', null=True, blank=True, on_delete=models.PROTECT, related_name='tickets')
    ticket_kind = models.CharField(max_length=10, choices=TICKET_KINDS, default='request')
    coverage_kind = models.CharField(max_length=12, choices=COVER_KINDS, blank=True)
    parts_chargeable = models.BooleanField(default=False, help_text='Labour covered, parts charged (parts limit used up)')
    project_id = models.IntegerField(null=True, blank=True, db_index=True)
    task_id = models.IntegerField(null=True, blank=True, db_index=True)
    email_message_id = models.CharField(max_length=255, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-id']
        permissions = [
            ('assign_ticket', 'Can assign, escalate and close any ticket (support manager)'),
            ('work_ticket', 'Can work on tickets of own teams (support engineer)'),
        ]

    def __str__(self):
        return f'{self.number} {self.subject}'

    @property
    def is_open(self):
        return self.stage in OPEN_STAGES


class TicketFile(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='files')
    file = models.FileField(upload_to='zeo_projects/tickets/%Y/%m/')
    name = models.CharField(max_length=255)
    size = models.PositiveIntegerField(default=0)
    is_internal = models.BooleanField(default=False)
    uploaded_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    uploaded_at = models.DateTimeField(auto_now_add=True)


class TicketMessage(models.Model):
    VIA = (('staff', 'Support'), ('portal', 'Customer portal'), ('email', 'E-mail'), ('system', 'System'))
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='messages')
    body = models.TextField()
    is_internal = models.BooleanField(default=False, help_text='Internal note: never shown to the customer')
    via = models.CharField(max_length=10, choices=VIA, default='staff')
    author_user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    author_contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    author_name = models.CharField(max_length=150, blank=True)
    files = models.ManyToManyField(TicketFile, blank=True, related_name='messages')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']


class TicketEvent(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='events')
    kind = models.CharField(max_length=30)
    text = models.CharField(max_length=500)
    public = models.BooleanField(default=True, help_text='Shown to the customer in the portal')
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    user_name = models.CharField(max_length=150, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at', '-id']


class WorkLog(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='worklogs')
    employee = models.ForeignKey(EMP, on_delete=models.CASCADE, related_name='zp_worklogs')
    date = models.DateField()
    hours = models.DecimalField(max_digits=6, decimal_places=2)
    description = models.TextField(blank=True)
    onsite = models.BooleanField(default=False)
    billable = models.BooleanField(default=False, help_text='Chargeable outside the AMC')
    counts_against_amc = models.BooleanField(default=True)
    travel_cost = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    other_charges = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    status = models.CharField(max_length=10, choices=WORKLOG_STATUS, default='submitted', db_index=True)
    cost_rate = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    cost_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)
    billed_doc = models.ForeignKey('BillDocument', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')   # v1.67.14 "Bill this job"
    visit = models.ForeignKey('ServiceVisit', null=True, blank=True, on_delete=models.SET_NULL, related_name='worklogs')   # v1.67.14
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']
        permissions = [('approve_worklog', 'Can approve support work logs')]


class DevRequest(models.Model):
    number = models.CharField(max_length=30, unique=True)
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name='dev_requests')
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL, related_name='dev_requests')
    title = models.CharField(max_length=255)
    issue = models.TextField()
    proposed_solution = models.TextField(blank=True)
    estimated_hours = models.DecimalField(max_digits=8, decimal_places=2, default=ZERO)
    estimated_cost = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    chargeable = models.BooleanField(default=True)
    needs_customer_approval = models.BooleanField(default=approval_on)
    status = models.CharField(max_length=20, choices=DEV_STATUS, default='submitted', db_index=True)
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    requested_at = models.DateTimeField(auto_now_add=True)
    tech_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    tech_at = models.DateTimeField(null=True, blank=True)
    tech_note = models.TextField(blank=True)
    commercial_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    commercial_at = models.DateTimeField(null=True, blank=True)
    commercial_note = models.TextField(blank=True)
    quoted_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    customer_decision_by = models.CharField(max_length=150, blank=True)
    customer_decision_at = models.DateTimeField(null=True, blank=True)
    customer_note = models.TextField(blank=True)
    project_id = models.IntegerField(null=True, blank=True)
    task_id = models.IntegerField(null=True, blank=True)
    assigned_to = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_dev_requests')
    deployed_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    rejected_reason = models.TextField(blank=True)

    class Meta:
        ordering = ['-requested_at', '-id']
        permissions = [
            ('approve_tech_devrequest', 'Can give technical approval to development requests'),
            ('approve_commercial_devrequest', 'Can give commercial approval to development requests'),
        ]


class ProjectProfile(models.Model):
    project_id = models.IntegerField(unique=True)
    number = models.CharField(max_length=30, unique=True)
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL, related_name='projects')
    project_type = models.CharField(max_length=20, choices=PROJECT_TYPES, default='implementation')
    billing_method = models.CharField(max_length=20, choices=BILLING_METHODS, default='milestone')
    contract_ref = models.CharField(max_length=100, blank=True, help_text='Contract / sales order / LPO reference')
    scope = models.TextField(blank=True)
    deliverables = models.TextField(blank=True)
    invoiced_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO, help_text='Invoiced outside milestones (advance, T&M)')
    portal_visible = models.BooleanField(default=True)
    product = models.ForeignKey(ServiceProduct, null=True, blank=True, on_delete=models.SET_NULL, related_name='projects')
    plan_template = models.ForeignKey('PlanTemplate', null=True, blank=True, on_delete=models.SET_NULL, related_name='projects')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # v1.67.24 (pending 288): "change project" lets a project manager change the projects they manage; this right every project
        permissions = [('change_all_projects', 'Can change every project (not only the ones they manage)')]


class Milestone(models.Model):
    project_id = models.IntegerField(db_index=True)
    sequence = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    planned_date = models.DateField(null=True, blank=True)
    depends_on = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    status = models.CharField(max_length=12, choices=MILESTONE_STATUS, default='planned')
    completed_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.CharField(max_length=150, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    acceptance_note = models.TextField(blank=True)
    invoice_status = models.CharField(max_length=12, choices=INVOICE_STATUS, default='planned')
    invoice_no = models.CharField(max_length=60, blank=True)
    invoice_date = models.DateField(null=True, blank=True)
    paid_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['project_id', 'sequence', 'id']


class ChangeRequest(models.Model):
    number = models.CharField(max_length=30, unique=True)
    project_id = models.IntegerField(db_index=True)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    extra_hours = models.DecimalField(max_digits=8, decimal_places=2, default=ZERO)
    extra_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    extra_days = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=CR_STATUS, default='submitted')
    requested_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)
    customer_decision_by = models.CharField(max_length=150, blank=True)
    customer_decision_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-requested_at', '-id']
        permissions = [('approve_changerequest', 'Can approve project change requests')]


class ProjectRisk(models.Model):
    project_id = models.IntegerField(db_index=True)
    kind = models.CharField(max_length=6, choices=RISK_KIND, default='risk')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    impact = models.CharField(max_length=6, choices=LEVEL, default='medium')
    probability = models.CharField(max_length=6, choices=LEVEL, default='medium')
    owner = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_risks')
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=RISK_STATUS, default='open')
    mitigation = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['status', '-id']


class ProjectExpense(models.Model):
    CATEGORIES = (('third_party', 'Third-party service'), ('license', 'Licence'), ('travel', 'Travel'),
                  ('hardware', 'Hardware'), ('other', 'Other'))
    project_id = models.IntegerField(db_index=True)
    date = models.DateField()
    category = models.CharField(max_length=12, choices=CATEGORIES, default='third_party')
    description = models.CharField(max_length=255)
    vendor = models.CharField(max_length=150, blank=True)
    vendor_partner = models.ForeignKey('ZeoMasters.Partner', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='vendor (business partner)')   # v1.67.4 (masters)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']


class TaskDetail(models.Model):
    task_id = models.IntegerField(unique=True)
    parent_task_id = models.IntegerField(null=True, blank=True, db_index=True, help_text='Set for a sub-task')
    priority = models.CharField(max_length=10, choices=PRIORITIES, default='medium')
    phase = models.CharField(max_length=60, blank=True, help_text='Analysis, Configuration, Development, Migration, Testing, Deployment')
    acceptance_criteria = models.TextField(blank=True)
    reviewer = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_reviews')
    depends_on = models.JSONField(default=list, blank=True, help_text='Task ids that must be finished first')
    blockers = models.TextField(blank=True)
    progress = models.PositiveSmallIntegerField(default=0)
    estimated_hours = models.DecimalField(max_digits=8, decimal_places=2, default=ZERO)
    customer_approval = models.BooleanField(default=False, help_text='The customer must approve this task')
    customer_approved_by = models.CharField(max_length=150, blank=True)
    customer_approved_at = models.DateTimeField(null=True, blank=True)
    milestone = models.ForeignKey(Milestone, null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks')
    overdue_notified_on = models.DateField(null=True, blank=True)
    actual_start = models.DateField(null=True, blank=True, help_text='Set when the task is started')
    actual_end = models.DateField(null=True, blank=True, help_text='Set when the task is completed')



# ------------------------------------------------------------------ v1.15.0 plan templates
class PlanTemplate(models.Model):
    """A reusable project plan, e.g. "Odoo implementation – standard". Picked when a project is created (or later)."""
    name = models.CharField(max_length=150, unique=True)
    product = models.ForeignKey(ServiceProduct, null=True, blank=True, on_delete=models.SET_NULL, related_name='plan_templates')
    project_type = models.CharField(max_length=20, choices=PROJECT_TYPES, blank=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class PlanTemplateLine(models.Model):
    template = models.ForeignKey(PlanTemplate, on_delete=models.CASCADE, related_name='lines')
    sequence = models.PositiveSmallIntegerField(default=1)
    phase = models.CharField(max_length=60, blank=True, help_text='Becomes a project stage')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    start_day = models.PositiveSmallIntegerField(default=0, help_text='Working days after the project start')
    duration_days = models.PositiveSmallIntegerField(default=1, help_text='Working days')
    hours = models.DecimalField(max_digits=7, decimal_places=2, default=ZERO)
    role = models.CharField(max_length=60, blank=True, help_text='Who usually does it: consultant, developer, PM …')
    is_milestone = models.BooleanField(default=False, help_text='Also create a milestone ending with this line')
    milestone_pct = models.DecimalField(max_digits=5, decimal_places=2, default=ZERO, help_text='% of the contract value')
    customer_approval = models.BooleanField(default=False)
    is_subtask = models.BooleanField(default=False, help_text='Sub-task of the nearest main task above it')

    class Meta:
        ordering = ['template', 'sequence', 'id']


# ------------------------------------------------------------------ v1.15.0 notification settings
class NotificationSetting(models.Model):
    """One row per event and scope. Company default: customer and user empty. A customer row overrides the company
    for that customer's records; a user row overrides both for that user."""
    event = models.CharField(max_length=40, db_index=True)
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.CASCADE, related_name='notification_settings')
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.CASCADE, related_name='zp_notification_settings')
    email = models.BooleanField(default=True)
    dashboard = models.BooleanField(default=True, help_text='Item in My To-do / My work')

    class Meta:
        unique_together = (('event', 'customer', 'user'),)



class TaskFile(models.Model):
    """v1.15.0 attachment on a project task or sub-task (ZEO Task id)."""
    task_id = models.IntegerField(db_index=True)
    file = models.FileField(upload_to='zeo_projects/tasks/%Y/%m/')
    name = models.CharField(max_length=255)
    size = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=255, blank=True)
    uploaded_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at', '-id']


# ------------------------------------------------------------------ v1.67.13 (service) – sites, equipment, AMC types, industry packs
class CustomerSite(models.Model):
    """v1.67.13 (service): a place of a customer where service is given."""
    code = models.CharField(max_length=30, unique=True, blank=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='sites')
    name = models.CharField(max_length=150)
    site_type = models.CharField(max_length=20, choices=SITE_TYPES, default='office')
    address = models.CharField(max_length=255, blank=True)
    area = models.CharField(max_length=100, blank=True)
    city = models.CharField(max_length=100, blank=True)
    emirate = models.CharField('emirate / state', max_length=100, blank=True)
    country = models.CharField(max_length=100, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='sites')
    contact_name = models.CharField(max_length=150, blank=True)
    contact_phone = models.CharField(max_length=40, blank=True)
    access_notes = models.TextField(blank=True, help_text='Gate pass, parking, permits needed')
    working_hours = models.CharField(max_length=150, blank=True, help_text='When technicians may visit')
    branch = models.ForeignKey(BRANCH, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_sites')
    default_team = models.ForeignKey('SupportTeam', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    default_technician = models.ForeignKey(EMP, null=True, blank=True, on_delete=models.SET_NULL, related_name='zp_sites')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['customer__name', 'name']
        unique_together = (('customer', 'name'),)

    def __str__(self):
        return f'{self.code} {self.name}'.strip()


class EquipmentCategory(models.Model):
    """v1.67.13 (service): kind of customer equipment; pack content (code = the pack's natural key)."""
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=120)
    industry = models.CharField(max_length=30, blank=True, help_text='Pack that added it; empty = made by the company')
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children')
    pm_months = models.PositiveSmallIntegerField(null=True, blank=True, help_text='Default preventive frequency in months')
    checklist = models.JSONField(default=list, blank=True, help_text='v1.67.14: service checklist items (from the pack) for visits of this kind of unit')
    default_team = models.ForeignKey('SupportTeam', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    extra_fields = models.JSONField(default=list, blank=True, help_text='[{"key", "label", "type", "options"}] from the pack')
    to_review = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Equipment categories'

    def __str__(self):
        return self.name


class CustomerEquipment(models.Model):
    """v1.67.13 (service): a unit the customer owns at a site (not the company's own assets – those are ZeoAssets)."""
    number = models.CharField(max_length=30, unique=True, blank=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='equipment')
    site = models.ForeignKey(CustomerSite, on_delete=models.PROTECT, related_name='equipment')
    category = models.ForeignKey(EquipmentCategory, on_delete=models.PROTECT, related_name='equipment')
    name = models.CharField('name / tag', max_length=150)
    make = models.CharField(max_length=100, blank=True)
    model_no = models.CharField('model', max_length=100, blank=True)
    serial_no = models.CharField('serial no.', max_length=100, blank=True)
    item = models.ForeignKey('ZeoMasters.Product', null=True, blank=True, on_delete=models.SET_NULL, related_name='pj_equipment',
                             verbose_name='item (master)')
    location_in_site = models.CharField(max_length=150, blank=True, help_text='Floor, room, roof')
    install_date = models.DateField(null=True, blank=True)
    supplied_by_us = models.BooleanField(default=False)
    warranty_start = models.DateField(null=True, blank=True)
    warranty_end = models.DateField(null=True, blank=True)
    warranty_by = models.CharField(max_length=100, blank=True, help_text='Manufacturer, us, installer')
    last_pm_date = models.DateField(null=True, blank=True)    # v1.67.14: preventive visits
    next_pm_date = models.DateField(null=True, blank=True, db_index=True)
    capacity = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    capacity_unit = models.CharField(max_length=20, blank=True)
    extra = models.JSONField(default=dict, blank=True, help_text='Values of the category extra fields')
    status = models.CharField(max_length=16, choices=EQUIPMENT_STATUS, default='in_service')
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['customer__name', 'site__name', 'name']

    def __str__(self):
        return f'{self.number} {self.name}'.strip()


class EquipmentFile(models.Model):
    """v1.67.13 (service): photos and documents of a piece of equipment."""
    equipment = models.ForeignKey(CustomerEquipment, on_delete=models.CASCADE, related_name='files')
    file = models.FileField(upload_to='zeo_projects/equipment/%Y/%m/')
    name = models.CharField(max_length=255)
    size = models.PositiveIntegerField(default=0)
    uploaded_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    uploaded_at = models.DateTimeField(auto_now_add=True)


class AMCType(models.Model):
    """v1.67.13 (service): kind of AMC; pack content (code = the pack's natural key)."""
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=120)
    industry = models.CharField(max_length=30, blank=True)
    parts = models.CharField(max_length=10, choices=PARTS_COVER, default='included')
    labour_included = models.BooleanField(default=True)
    visits_per_year = models.PositiveSmallIntegerField(default=0)
    callouts_per_year = models.PositiveSmallIntegerField(null=True, blank=True, help_text='Empty = unlimited')
    sla_policy = models.ForeignKey(SLAPolicy, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    legacy_contract_type = models.CharField(max_length=20, blank=True, help_text='Contract type of before 1.67.13 this type stands for')
    terms = models.TextField(blank=True)
    to_review = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class ProjectsIndustry(models.Model):
    """v1.67.13 (service): an industry ticked for Projects (one is the main industry)."""
    code = models.CharField(max_length=30, unique=True)
    is_main = models.BooleanField(default=False)
    pack_installed = models.BooleanField(default=False, help_text='False = pack comes in a later release; General content used')
    added_at = models.DateTimeField(auto_now_add=True)
    added_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-is_main', 'code']


# ------------------------------------------------------------------ v1.67.13 (billing) PI, tax invoice, payments, follow-ups
BILL_KINDS = (('pi', 'Proforma invoice'), ('invoice', 'Tax invoice'))
BILL_STATUS = (('draft', 'Draft'), ('sent', 'Sent'), ('accepted', 'Accepted'), ('converted', 'Converted to invoice'),
               ('issued', 'Issued to customer'), ('cancelled', 'Cancelled'))
VAT_TYPES = (('standard', 'Standard rate'), ('zero', 'Zero-rated'), ('exempt', 'Exempt'))
PAY_METHODS = (('transfer', 'Bank transfer'), ('cheque', 'Cheque'), ('cash', 'Cash'), ('card', 'Card'), ('other', 'Other'))
FOLLOWUP_KINDS = (('pi', 'PI follow-up'), ('invoice', 'Invoice follow-up'), ('payment', 'Payment follow-up'))
CONTACT_METHODS = (('call', 'Call'), ('email', 'E-mail'), ('visit', 'Visit'), ('whatsapp', 'WhatsApp'), ('other', 'Other'))


class BillDocument(models.Model):
    """A proforma invoice (PI) or a tax invoice for project milestones and AMC billing lines of one customer."""
    kind = models.CharField(max_length=10, choices=BILL_KINDS)
    number = models.CharField(max_length=40, unique=True)
    external = models.BooleanField(default=False, help_text='Tax invoice made in the accounting system; only its number is kept')
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='bill_documents')
    date = models.DateField()
    supply_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=BILL_STATUS, default='draft')
    client_ref = models.CharField(max_length=100, blank=True, help_text='Client PO / approval reference')
    currency = models.CharField(max_length=3, default='AED')
    exchange_rate = models.DecimalField(max_digits=12, decimal_places=6, default=Decimal('1'), help_text='AED per 1 unit of the currency')
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    vat_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    from_pi = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='invoices')
    notes = models.TextField(blank=True)
    terms = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_to = models.CharField(max_length=300, blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True)
    sync_status = models.CharField(max_length=12, blank=True, help_text='Later: accounting connector (Odoo / Zoho / ZEO Accounting)')
    sync_ref = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']
        verbose_name = 'Billing document'

    def __str__(self):
        return f'{self.number} – {self.customer.name}'

    @property
    def balance(self):
        return (self.total or ZERO) - (self.paid_amount or ZERO)


class BillLine(models.Model):
    document = models.ForeignKey(BillDocument, on_delete=models.CASCADE, related_name='lines')
    sequence = models.PositiveSmallIntegerField(default=1)
    description = models.CharField(max_length=500)
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('1'))
    unit_price = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    vat_type = models.CharField(max_length=10, choices=VAT_TYPES, default='standard')
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('5.00'))
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    vat_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    milestone = models.ForeignKey(Milestone, null=True, blank=True, on_delete=models.SET_NULL, related_name='bill_lines')
    amc_billing = models.ForeignKey(AMCBilling, null=True, blank=True, on_delete=models.SET_NULL, related_name='bill_lines')

    class Meta:
        ordering = ['document', 'sequence', 'id']


class BillPayment(models.Model):
    document = models.ForeignKey(BillDocument, on_delete=models.PROTECT, related_name='payments')
    date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    method = models.CharField(max_length=10, choices=PAY_METHODS, default='transfer')
    reference = models.CharField(max_length=100, blank=True)
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']
        verbose_name = 'Billing payment'


class BillFollowUp(models.Model):
    """A collection follow-up on a milestone / AMC billing line (and its PI or invoice)."""
    kind = models.CharField(max_length=10, choices=FOLLOWUP_KINDS, default='payment')
    milestone = models.ForeignKey(Milestone, null=True, blank=True, on_delete=models.CASCADE, related_name='followups')
    amc_billing = models.ForeignKey(AMCBilling, null=True, blank=True, on_delete=models.CASCADE, related_name='followups')
    document = models.ForeignKey(BillDocument, null=True, blank=True, on_delete=models.SET_NULL, related_name='followups')
    date = models.DateField()
    method = models.CharField(max_length=10, choices=CONTACT_METHODS, default='call')
    contact = models.CharField(max_length=150, blank=True)
    note = models.TextField(blank=True)
    promised_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    promised_date = models.DateField(null=True, blank=True)
    next_date = models.DateField(null=True, blank=True)
    assigned_to = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    is_open = models.BooleanField(default=True, help_text='The latest follow-up of the item while it is not paid')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']
        verbose_name = 'Billing follow-up'

    def __str__(self):
        return f'{self.get_kind_display()} {self.date}'


# ------------------------------------------------------------------ v1.67.13 (collections) collection planner
COLLECTION_SOURCES = (('opening', 'Opening balance'), ('crm', 'CRM'), ('project', 'Project'), ('amc', 'AMC'), ('other', 'Other'))
COLLECTION_STATUS = (('open', 'Open'), ('partly', 'Partly collected'), ('collected', 'Collected'), ('cancelled', 'Cancelled'))


class CollectionLine(models.Model):
    """One planned collection: an amount expected on a date, from an opening balance, a CRM opportunity / sales order,
    a project milestone or an AMC billing line. Project and AMC lines take what was received from Billing (payments
    against the tax invoice); the others are updated by hand."""
    source = models.CharField(max_length=10, choices=COLLECTION_SOURCES)
    crm_kind = models.CharField(max_length=12, blank=True, help_text='opportunity / sales_order')
    crm_id = models.IntegerField(null=True, blank=True)
    milestone = models.ForeignKey(Milestone, null=True, blank=True, on_delete=models.SET_NULL, related_name='collection_lines')
    amc_billing = models.ForeignKey(AMCBilling, null=True, blank=True, on_delete=models.SET_NULL, related_name='collection_lines')
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL, related_name='collection_lines')
    customer_name = models.CharField(max_length=200)
    reference = models.CharField(max_length=120, blank=True)
    description = models.CharField(max_length=300, blank=True)
    expected_amount = models.DecimalField(max_digits=14, decimal_places=2)
    expected_date = models.DateField()
    collected_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    collected_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=COLLECTION_STATUS, default='open')
    next_followup = models.DateField(null=True, blank=True)
    last_comment = models.TextField(blank=True)
    assigned_to = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['expected_date', 'id']
        verbose_name = 'Collection plan line'

    def __str__(self):
        return f'{self.customer_name} – {self.reference or self.get_source_display()}'


class CollectionNote(models.Model):
    line = models.ForeignKey(CollectionLine, on_delete=models.CASCADE, related_name='notes')
    date = models.DateField()
    comment = models.TextField()
    next_followup = models.DateField(null=True, blank=True)
    collected_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', '-id']
        verbose_name = 'Collection note'


# ------------------------------------------------------------------ v1.67.13 (support planner) planned support jobs
ALLOC_STATUS = (('planned', 'Planned'), ('in_progress', 'In progress'), ('done', 'Done'), ('cancelled', 'Cancelled'))


class SupportAllocation(models.Model):
    """A support job planned for a day and allocated to a person. Allocating creates (or takes) a ticket assigned to
    that person, who is notified and can open everything about the job (customer, site, equipment, AMC, ticket history)
    until the ticket is closed."""
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='allocations')
    employee = models.ForeignKey(EMP, on_delete=models.PROTECT, related_name='zp_allocations')
    planned_date = models.DateField(db_index=True)
    start_time = models.TimeField(null=True, blank=True)
    hours = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('2.00'))
    instructions = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=ALLOC_STATUS, default='planned')
    access_until = models.DateTimeField(null=True, blank=True, help_text='Set when the ticket is closed: the job is then read-only history')
    notified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['planned_date', 'start_time', 'id']
        verbose_name = 'Support allocation'

    def __str__(self):
        return f'{self.ticket.number} – {self.planned_date}'


# ------------------------------------------------------------------ v1.67.14 (service releases 3 – 5): field service
VISIT_STATUS = (('open', 'Open'), ('done', 'Done'), ('cancelled', 'Cancelled'))


class ServiceVisit(models.Model):
    """A technician's visit for a ticket (usually one support allocation): start / finish with location, checklist, work done,
    parts used, customer signature – becomes the service report (SR number, PDF e-mailed to the customer)."""
    number = models.CharField(max_length=30, unique=True, blank=True)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='visits')
    allocation = models.OneToOneField('SupportAllocation', null=True, blank=True, on_delete=models.SET_NULL, related_name='visit')
    employee = models.ForeignKey(EMP, on_delete=models.PROTECT, related_name='zp_visits')
    status = models.CharField(max_length=10, choices=VISIT_STATUS, default='open', db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    start_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    start_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    end_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    end_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    checklist = models.JSONField(default=list, blank=True, help_text='[{"item", "result": ok|issue|na, "note"}]')
    work_done = models.TextField(blank=True)
    findings = models.TextField(blank=True)
    recommendation = models.TextField(blank=True)
    customer_name = models.CharField(max_length=150, blank=True)
    customer_signature = models.TextField(blank=True, help_text='PNG data URL drawn on the phone')
    rating = models.PositiveSmallIntegerField(null=True, blank=True, help_text='Customer rating 1 – 5')
    job_completed = models.BooleanField(default=False, help_text='The technician finished the work (ticket resolved)')
    report_sent_to = models.CharField(max_length=255, blank=True)
    report_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.number} {self.ticket.number}'

    @property
    def hours(self):
        if self.started_at and self.finished_at:
            return Decimal(str(round((self.finished_at - self.started_at).total_seconds() / 3600, 2)))
        return ZERO


class JobPart(models.Model):
    """A part used on a ticket. part_id / location_id / stock_move_id point to Asset Management (its stock and vans); the code,
    name and cost are copied so the job keeps them. Covered by the AMC, or chargeable (cost + markup) – billed with "Bill this job"."""
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='parts')
    visit = models.ForeignKey(ServiceVisit, null=True, blank=True, on_delete=models.SET_NULL, related_name='parts')
    part_id = models.IntegerField(null=True, blank=True, help_text='Asset Management part')
    location_id = models.IntegerField(null=True, blank=True, help_text='Asset Management store / van the part came from')
    stock_move_id = models.IntegerField(null=True, blank=True)
    code = models.CharField(max_length=40, blank=True)
    name = models.CharField(max_length=150)
    unit = models.CharField(max_length=20, default='pcs')
    qty = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('1'))
    unit_cost = models.DecimalField(max_digits=14, decimal_places=4, default=ZERO)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO, help_text='Selling price when chargeable')
    covered = models.BooleanField(default=False)
    chargeable = models.BooleanField(default=False)
    billed_doc = models.ForeignKey('BillDocument', null=True, blank=True, on_delete=models.SET_NULL, related_name='job_parts')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['id']

    @property
    def cost(self):
        return (Decimal(self.qty or 0) * Decimal(self.unit_cost or 0)).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')

    @property
    def price(self):
        return (Decimal(self.qty or 0) * Decimal(self.unit_price or 0)).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
