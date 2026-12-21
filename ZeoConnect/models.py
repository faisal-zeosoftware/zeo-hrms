"""v1.102.0 – Integrations (ZEO Connect): ZEO works with other business software.

Connection   the other system: Odoo, Zoho Books, Zoho Inventory, Microsoft Dynamics 365 Business Central, Sage 300 or any software with a
             REST API (webhooks in and out). Its key / password / client secret is kept encrypted (never shown again, never logged).
Rule         which ZEO document goes to which connection, from which state: "an approved purchase order goes to Odoo". Hand-off: the
             document continues in the other system – ZEO stops at that point (no receipt or bill of it in ZEO) and reads its status back
             (received, billed, paid). Copy: the document is only copied; ZEO carries on as usual.
Mapping      a ZEO partner / item / tax / warehouse / account / unit / currency and its id in the other system (filled by itself when the
             connector finds or creates the record there; changed by hand when needed).
Link         one ZEO document in one connection – the outbox and the status: waiting, sent, failed (tried again), and the status read back.
             An inbound link (direction "in") remembers a document the other system created in ZEO through the API, so it is never made twice.
"""
from django.conf import settings
from django.db import models

USER = settings.AUTH_USER_MODEL

KINDS = (('odoo', 'Odoo'), ('zoho_books', 'Zoho Books'), ('zoho_inventory', 'Zoho Inventory'), ('bc', 'Microsoft Dynamics 365 Business Central'),
         ('sage300', 'Sage 300'), ('rest', 'Other software (REST API and webhooks)'),
         ('adept_asp', 'UAE e-invoicing – Adepxa (Adept ASP Connector)'))   # v1.104.0; v1.107.10 named Adepxa
MODES = (('handoff', 'Hand-off – continues in the other system'), ('copy', 'Copy – ZEO carries on too'))
LINK_STATES = (('queued', 'Waiting to send'), ('sending', 'Sending'), ('sent', 'Sent'), ('failed', 'Failed – will be tried again'),
               ('stopped', 'Stopped – needs attention'), ('cancelled', 'Cancelled'), ('received', 'Received from the other system'))
MAP_KINDS = (('partner', 'Customer / supplier'), ('item', 'Item'), ('tax', 'Tax'), ('warehouse', 'Warehouse'), ('account', 'Account'),
             ('uom', 'Unit'), ('currency', 'Currency'), ('journal', 'Journal'), ('employee', 'Employee'), ('project', 'Project'))


class Connection(models.Model):
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=20, choices=KINDS)
    url = models.CharField(max_length=300, help_text='Odoo / Business Central / Sage 300 / REST base address')
    database = models.CharField(max_length=120, blank=True, help_text='Odoo database; Business Central environment; Sage 300 company')
    company_ref = models.CharField(max_length=120, blank=True, help_text='Odoo company id; Zoho organisation id; Business Central company id')
    username = models.CharField(max_length=150, blank=True, help_text='Odoo login (XML-RPC); Zoho / BC client id; Sage 300 user')
    secret = models.TextField(blank=True, help_text='encrypted: API key, password or client secret')
    secret2 = models.TextField(blank=True, help_text='encrypted: Zoho refresh token; REST signing secret')
    token = models.TextField(blank=True, help_text='encrypted: the last access token and when it expires')
    options = models.JSONField(default=dict, blank=True, help_text='api (json2 / xmlrpc), tenant, token_url, accounts_url, paths …')
    active = models.BooleanField(default=True)
    poll_minutes = models.PositiveIntegerField(default=30, help_text='how often the status of handed-off documents is read back (0 = never)')
    last_ok = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    last_poll = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Rule(models.Model):
    connection = models.ForeignKey(Connection, on_delete=models.CASCADE, related_name='rules')
    doc = models.CharField(max_length=40, help_text='the ZEO document, e.g. purchase.order')
    trigger = models.CharField(max_length=30, help_text='the state that sends it, e.g. approved')
    mode = models.CharField(max_length=10, choices=MODES, default='handoff')
    status_back = models.BooleanField(default=True, help_text='read the status back (received, billed, paid …)')
    confirm = models.BooleanField(default=True, help_text='confirm / post the document in the other system (not a draft)')
    branches = models.JSONField(default=list, blank=True, help_text='only these branches (empty = all)')
    active = models.BooleanField(default=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['doc', 'id']

    def __str__(self):
        return f'{self.doc} → {self.connection}'


class Mapping(models.Model):
    connection = models.ForeignKey(Connection, on_delete=models.CASCADE, related_name='mappings')
    kind = models.CharField(max_length=12, choices=MAP_KINDS)
    zeo_ref = models.CharField(max_length=80, help_text='the ZEO id or code')
    zeo_label = models.CharField(max_length=200, blank=True)
    external_ref = models.CharField(max_length=120)
    external_label = models.CharField(max_length=200, blank=True)
    auto = models.BooleanField(default=False, help_text='found or created by the connector')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['kind', 'zeo_label']
        constraints = [models.UniqueConstraint(fields=['connection', 'kind', 'zeo_ref'], name='zeoconnect_map_unique')]


class Link(models.Model):
    connection = models.ForeignKey(Connection, null=True, blank=True, on_delete=models.CASCADE, related_name='links')
    rule = models.ForeignKey(Rule, null=True, blank=True, on_delete=models.SET_NULL, related_name='links')
    direction = models.CharField(max_length=3, default='out', choices=(('out', 'ZEO → other system'), ('in', 'Other system → ZEO')))
    doc = models.CharField(max_length=40, db_index=True)
    object_id = models.IntegerField(db_index=True)
    number = models.CharField(max_length=60, blank=True)
    mode = models.CharField(max_length=10, choices=MODES, default='handoff')
    state = models.CharField(max_length=10, choices=LINK_STATES, default='queued', db_index=True)
    external_id = models.CharField(max_length=120, blank=True, db_index=True)
    external_number = models.CharField(max_length=120, blank=True)
    source = models.CharField(max_length=120, blank=True, help_text='inbound: the API key or system that created it')
    ext_status = models.CharField(max_length=30, blank=True, help_text='received, billed, paid …')
    ext_detail = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveIntegerField(default=0)
    next_try = models.DateTimeField(null=True, blank=True, db_index=True)
    log = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    status_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['doc', 'object_id'], name='zeoconnect_link_doc')]

    def __str__(self):
        return f'{self.doc} {self.number} → {self.connection}'

    def note(self, text):
        from django.utils import timezone
        lg = list(self.log or [])
        lg.append({'at': timezone.now().isoformat(timespec='seconds'), 'text': str(text)[:500]})
        self.log = lg[-40:]
