"""v1.28.0 – Enterprise licence.

Enterprise runs on the client's own servers with no connection to Adept. Adept issues a licence file (.zeolic) signed
with its private key: client, installation ID, plan, limits, apps, features and the end date. ZEO checks the signature
with Adept's public key, so the file cannot be edited; renewal = a new file. Enterprise is never self-service: the
client requests it from Adept (sign-up page or Settings → Subscription), Adept answers and issues the licence.

Tables (shared schema):
  on the client's server   Installation (its ID), LicenceFile (uploaded files, the newest valid one counts)
  on Adept's cloud server  EnterpriseRequest (requests from the sign-up page / owners), IssuedLicence (what Adept signed)
"""
import uuid

from django.conf import settings
from django.db import models


class Installation(models.Model):
    """One row: the ID of this installation (shown in Settings → Licence, written into the licence by Adept)."""
    installation_id = models.CharField(max_length=40, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # v1.107.2 (QA 17) what Adept's licence server answered last (online activation / renewal and the newest ZEO version)
    online_checked_at = models.DateTimeField(null=True, blank=True)
    online_error = models.CharField(max_length=300, blank=True)
    latest_version = models.CharField(max_length=30, blank=True)
    latest_notes = models.CharField(max_length=300, blank=True, help_text='Where the release notes of the newest version are')

    @classmethod
    def current(cls):
        row = cls.objects.order_by('id').first()
        if row is None:
            row = cls.objects.create(installation_id='ZEO-' + uuid.uuid4().hex[:20].upper())
        return row


class LicenceFile(models.Model):
    text = models.TextField()
    licence_id = models.CharField(max_length=40, blank=True)
    client = models.CharField(max_length=200, blank=True)
    valid_until = models.DateField(null=True, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    uploaded_at = models.DateTimeField(auto_now_add=True)
    # v1.107.2 (QA 17, L-02) the machine code of the server the file was first used on – a licence issued before 1.107.2 has no
    # machine code inside, so a copy of the database on another server is recognised by this
    machine = models.CharField(max_length=20, blank=True)
    how = models.CharField(max_length=10, blank=True, default='upload', help_text='upload / online')

    class Meta:
        ordering = ['-id']


class EnterpriseRequest(models.Model):
    STATES = [('new', 'New'), ('contacted', 'Contacted'), ('licensed', 'Licence issued'), ('closed', 'Closed')]
    company = models.CharField(max_length=200)
    name = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=40, blank=True)
    country = models.CharField(max_length=80, blank=True)
    employees = models.PositiveIntegerField(null=True, blank=True)
    companies = models.PositiveIntegerField(null=True, blank=True)
    message = models.TextField(blank=True)
    account = models.ForeignKey('ZeoCloud.Account', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                help_text='Sent by the owner of a ZEO Cloud account')
    state = models.CharField(max_length=12, choices=STATES, default='new')
    note = models.TextField(blank=True, help_text='Adept notes')
    ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']


class IssuedLicence(models.Model):
    licence_id = models.CharField(max_length=40, unique=True)
    client = models.CharField(max_length=200)
    installation_id = models.CharField(max_length=40)
    valid_from = models.DateField()
    valid_until = models.DateField()
    limits = models.JSONField(default=dict, blank=True)     # {companies, employees, users} – empty = no limit
    apps = models.JSONField(default=list, blank=True)
    features = models.JSONField(default=list, blank=True)
    text = models.TextField()
    request = models.ForeignKey(EnterpriseRequest, on_delete=models.SET_NULL, null=True, blank=True, related_name='licences')
    note = models.TextField(blank=True)
    # v1.106.17 ZEO Books support from the client's own servers: '' allowed while the licence is valid, 'allow', 'block'
    support = models.CharField(max_length=6, blank=True, default='')
    support_customer_id = models.PositiveIntegerField(null=True, blank=True)
    machine = models.CharField(max_length=20, blank=True, help_text='v1.107.2 the machine code of the client server (from its server code)')
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']


class SupportAccess(models.Model):
    """v1.107.2 (QA 17, L-06) Adept remote support on a client's own server – only with the client's consent, for a limited time,
    every grant, sign-in and end written down. The client's server administrator grants it (Settings → Licence or
    `manage.py zeo_support_access grant`); ZEO opens the Adept support sign-in with a one-time password that the administrator
    passes to Adept; it closes by itself at the end time or when the administrator ends it."""
    STATES = [('open', 'Open'), ('ended', 'Ended'), ('expired', 'Expired')]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                             help_text='the Adept support sign-in on this server')
    reason = models.CharField(max_length=300)
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    granted_by_name = models.CharField(max_length=150, blank=True)
    granted_at = models.DateTimeField(auto_now_add=True)
    until = models.DateTimeField()
    state = models.CharField(max_length=8, choices=STATES, default='open')
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by_name = models.CharField(max_length=150, blank=True)
    log = models.JSONField(default=list, blank=True, help_text='[{at, what, ip}] grant, sign-ins, end')

    class Meta:
        ordering = ['-id']
