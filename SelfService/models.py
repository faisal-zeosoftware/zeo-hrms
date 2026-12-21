"""v1.13.0 – Employee self service: field policy, profile change requests, HR letters, grievances.

Tables are keyed by the existing row ids (employee_id, branch_id, user_id …) so the core apps need no migrations.
"""
from django.db import models

POLICY_CHOICES = [('self', 'Employee changes it directly'), ('request', 'Employee requests – HR approves'),
                  ('hr', 'HR only (shown read-only)'), ('hidden', 'Not shown in self service')]


class EssFieldPolicy(models.Model):
    """HR override of the default ESS policy of a profile field ('' field = adding / removing records of the group)."""
    group = models.CharField(max_length=40)
    field = models.CharField(max_length=80, blank=True, default='')
    policy = models.CharField(max_length=10, choices=POLICY_CHOICES)
    updated_by_id = models.IntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('group', 'field')]
        ordering = ['group', 'field']


class ProfileChangeRequest(models.Model):
    ACTIONS = [('create', 'Add'), ('update', 'Change'), ('delete', 'Remove')]
    STATUSES = [('pending', 'Waiting for HR'), ('approved', 'Approved'), ('rejected', 'Rejected'),
                ('withdrawn', 'Withdrawn'), ('failed', 'Approved – could not be applied')]
    number = models.CharField(max_length=30, blank=True, default='', db_index=True)
    employee_id = models.IntegerField(db_index=True)
    branch_id = models.IntegerField(null=True, blank=True, db_index=True)
    group = models.CharField(max_length=40)
    record_id = models.IntegerField(null=True, blank=True)
    action = models.CharField(max_length=10, choices=ACTIONS, default='update')
    old_values = models.JSONField(default=dict, blank=True)
    new_values = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=500, blank=True, default='')
    status = models.CharField(max_length=12, choices=STATUSES, default='pending', db_index=True)
    decided_by_id = models.IntegerField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=500, blank=True, default='')
    applied_at = models.DateTimeField(null=True, blank=True)
    applied_record_id = models.IntegerField(null=True, blank=True)
    error = models.JSONField(default=dict, blank=True)
    created_by_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


class ChangeRequestAttachment(models.Model):
    request = models.ForeignKey(ProfileChangeRequest, on_delete=models.CASCADE, related_name='attachments')
    file = models.FileField(upload_to='ess/change_requests/')
    name = models.CharField(max_length=200, blank=True, default='')
    uploaded_by_id = models.IntegerField(null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)


LETTER_TYPES = [
    ('salary_certificate', 'Salary certificate'),
    ('salary_transfer', 'Salary transfer letter (to bank)'),
    ('noc_travel', 'NOC – travel'),
    ('noc_visa', 'NOC – visa'),
    ('noc_other', 'NOC – other'),
    ('experience', 'Experience certificate'),
    ('employment', 'Employment certificate'),
    ('embassy', 'Embassy letter'),
    ('bank_account', 'Bank account opening letter'),
    ('increment', 'Increment letter'),          # v1.67.26 (item 234) compensation cycle
    ('general', 'General letter (mail merge)'),  # v1.67.26 (item 234) any text sent to many employees
]


class LetterTemplate(models.Model):
    letter_type = models.CharField(max_length=30, choices=LETTER_TYPES)
    language = models.CharField(max_length=2, choices=[('en', 'English'), ('ar', 'Arabic')], default='en')
    branch_id = models.IntegerField(null=True, blank=True, help_text='empty = all branches')
    title = models.CharField(max_length=200)
    body = models.TextField(help_text='Text with placeholders such as {employee_name}, {designation}, {basic_salary}')
    footer = models.CharField(max_length=300, blank=True, default='')
    signatory_name = models.CharField(max_length=120, blank=True, default='')
    signatory_title = models.CharField(max_length=120, blank=True, default='')
    show_salary = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    version = models.PositiveIntegerField(default=0, help_text='v1.61.0 the current version number (0 = no history yet)')
    updated_by_id = models.IntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('letter_type', 'language', 'branch_id')]
        ordering = ['letter_type', 'language']


TEMPLATE_VERSIONED = ('title', 'body', 'footer', 'signatory_name', 'signatory_title', 'show_salary')


class LetterTemplateVersion(models.Model):
    """v1.61.0 – every saved wording of a letter template; an issued letter records the version it used."""
    template = models.ForeignKey(LetterTemplate, on_delete=models.CASCADE, related_name='versions')
    version = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    body = models.TextField()
    footer = models.CharField(max_length=300, blank=True, default='')
    signatory_name = models.CharField(max_length=120, blank=True, default='')
    signatory_title = models.CharField(max_length=120, blank=True, default='')
    show_salary = models.BooleanField(default=False)
    note = models.CharField(max_length=300, blank=True, default='')
    saved_by_id = models.IntegerField(null=True, blank=True)
    saved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['template', '-version']
        unique_together = [('template', 'version')]


class LetterRequest(models.Model):
    STATUSES = [('pending', 'Waiting for HR'), ('issued', 'Ready to download'), ('rejected', 'Rejected'), ('withdrawn', 'Withdrawn')]
    number = models.CharField(max_length=30, blank=True, default='', db_index=True)
    employee_id = models.IntegerField(db_index=True)
    branch_id = models.IntegerField(null=True, blank=True, db_index=True)
    letter_type = models.CharField(max_length=30, choices=LETTER_TYPES)
    language = models.CharField(max_length=2, choices=[('en', 'English'), ('ar', 'Arabic')], default='en')
    addressee = models.CharField(max_length=300, blank=True, default='')
    purpose = models.CharField(max_length=500, blank=True, default='')
    bank_name = models.CharField(max_length=150, blank=True, default='')
    travel_from = models.DateField(null=True, blank=True)
    travel_to = models.DateField(null=True, blank=True)
    destination = models.CharField(max_length=150, blank=True, default='')
    status = models.CharField(max_length=12, choices=STATUSES, default='pending', db_index=True)
    issued_directly = models.BooleanField(default=False)
    reference_no = models.CharField(max_length=40, blank=True, default='', db_index=True)
    verification_code = models.CharField(max_length=20, blank=True, default='', db_index=True)
    pdf = models.FileField(upload_to='ess/letters/', null=True, blank=True)
    body_snapshot = models.TextField(blank=True, default='')
    template_id = models.IntegerField(null=True, blank=True, help_text='v1.61.0 the template the letter was issued with')
    template_version = models.PositiveIntegerField(null=True, blank=True, help_text='v1.61.0 the template version the letter was issued with')
    decided_by_id = models.IntegerField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=500, blank=True, default='')
    created_by_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


GRIEVANCE_CATEGORIES = [('harassment', 'Harassment'), ('pay', 'Pay'), ('workplace', 'Workplace'), ('manager', 'Manager'),
                        ('safety', 'Safety'), ('other', 'Other')]
GRIEVANCE_STATUSES = [('submitted', 'Submitted'), ('acknowledged', 'Acknowledged'), ('investigating', 'Investigating'),
                      ('resolved', 'Resolved'), ('closed', 'Closed')]


class GrievanceSetting(models.Model):
    """Per category: days to resolve and the grievance officers (user ids) who handle it."""
    category = models.CharField(max_length=20, choices=GRIEVANCE_CATEGORIES, unique=True)
    sla_days = models.PositiveIntegerField(default=10)
    acknowledge_days = models.PositiveIntegerField(default=2)
    officer_user_ids = models.JSONField(default=list, blank=True)
    escalate_to_user_ids = models.JSONField(default=list, blank=True)


class Grievance(models.Model):
    number = models.CharField(max_length=30, blank=True, default='', db_index=True)
    employee_id = models.IntegerField(db_index=True)
    branch_id = models.IntegerField(null=True, blank=True, db_index=True)
    category = models.CharField(max_length=20, choices=GRIEVANCE_CATEGORIES)
    subject = models.CharField(max_length=200)
    description = models.TextField()
    against = models.CharField(max_length=200, blank=True, default='', help_text='person or area concerned (optional)')
    incident_date = models.DateField(null=True, blank=True)
    confidential = models.BooleanField(default=True)
    anonymous = models.BooleanField(default=False)
    token_hash = models.CharField(max_length=64, blank=True, default='', db_index=True)
    status = models.CharField(max_length=15, choices=GRIEVANCE_STATUSES, default='submitted', db_index=True)
    assigned_user_ids = models.JSONField(default=list, blank=True)
    sla_days = models.PositiveIntegerField(default=10)
    due_date = models.DateField(null=True, blank=True)
    escalated = models.BooleanField(default=False)
    escalation_level = models.PositiveIntegerField(default=0)
    escalated_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField(blank=True, default='')
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    feedback_rating = models.PositiveSmallIntegerField(null=True, blank=True)
    feedback_text = models.CharField(max_length=1000, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-id']
        permissions = [('handle_grievance', 'Can handle employee complaints / grievances')]


class GrievanceMessage(models.Model):
    grievance = models.ForeignKey(Grievance, on_delete=models.CASCADE, related_name='messages')
    author_user_id = models.IntegerField(null=True, blank=True)
    from_employee = models.BooleanField(default=False)
    internal = models.BooleanField(default=False, help_text='note between handlers, never shown to the employee')
    text = models.TextField(blank=True, default='')
    attachment = models.FileField(upload_to='ess/grievances/', null=True, blank=True)
    event = models.CharField(max_length=30, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']


class CalendarFeed(models.Model):
    """v1.67.26 (pending item 1.62.12, item 236) – a private calendar link (iCalendar) per user: Google Calendar, Outlook or the
    phone subscribe to it and show the user's leave, the team's leave (managers), public holidays and interviews."""
    user_id = models.IntegerField(unique=True)
    token = models.CharField(max_length=64, unique=True)
    team = models.BooleanField("include my team's leave", default=True)
    holidays = models.BooleanField('include public holidays', default=True)
    interviews = models.BooleanField('include interviews', default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)


# ------------------------------------------------------------------ F36: an approved document request of a letter type waits in HR Letters
def _letter_type_for(name):
    n = ''.join(ch for ch in str(name or '').lower() if ch.isalnum())
    if 'salarytransfer' in n:
        return 'salary_transfer'
    if 'salary' in n and 'cert' in n:
        return 'salary_certificate'
    if 'experience' in n:
        return 'experience'
    if 'employment' in n:
        return 'employment'
    if 'embassy' in n:
        return 'embassy'
    if n.startswith('noc') or 'noobjection' in n:
        return 'noc_travel' if 'travel' in n else ('noc_visa' if 'visa' in n else 'noc_other')
    return None


def _doc_request_approved(sender, instance, **kwargs):
    """Before, approving a Document Request (e.g. a salary certificate) showed an "HR Letters" button but HR Letters › Waiting
    stayed empty – the letter had to be keyed in again with Issue a letter. Now the approved request waits there, ready to issue."""
    try:
        if str(instance.status or '').lower() != 'approved' or instance.request_type_id is None:
            return
        lt = _letter_type_for(getattr(instance.request_type, 'type_name', ''))
        if lt is None:
            return
        tag = f'Document request {instance.document_number}'
        if LetterRequest.objects.filter(employee_id=instance.employee_id, purpose__startswith=tag).exists():
            return
        LetterRequest.objects.create(employee_id=instance.employee_id, branch_id=instance.branch_id, letter_type=lt, language='en',
                                     purpose=f'{tag}: {instance.reason}'[:500], status='pending',
                                     created_by_id=getattr(instance, 'created_by_id', None))
    except Exception:   # noqa: BLE001 – never block the approval
        import logging
        logging.getLogger(__name__).exception('letter from document request failed')


def _connect_doc_letters():
    from django.apps import apps as _apps
    from django.db.models.signals import post_save
    try:
        post_save.connect(_doc_request_approved, sender=_apps.get_model('EmpManagement', 'DocumentRequest'), dispatch_uid='f36_doc_letters')
    except LookupError:
        pass
