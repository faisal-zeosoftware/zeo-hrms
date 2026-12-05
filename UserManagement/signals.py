
from .models import company

from django.db.models.signals import post_save
from .models import CustomUser

# Signal handler function to update superuser tenants
def add_company_to_superusers(sender, instance, created, **kwargs):
    if created and getattr(instance, 'schema_name', '') != 'zeo_template':  # Only process newly created companies (v1.106.13 never the template)
        from django.conf import settings as _st
        if getattr(_st, 'ZEO_CLOUD', False):   # v1.23.0 ZEO Cloud: a company is opened only by its account's people
            return
        superusers = CustomUser.objects.filter(is_superuser=True)
        for user in superusers:
            user.tenants.add(instance)
            user.save()

from django_tenants.signals import post_schema_sync
from django_tenants.utils import schema_context

# v1.106.16 (QA 8/16): the e-mails a new company sends. The old texts went to the approver as "Your general request has been created."
# and to the employee without the request number, the employee or the reason of a rejection. `zeo_fix_1_107_1_mail --apply` gives existing
# companies (and the company template) these texts where the old ones were never changed.
OLD_SUBJECT = {'general request': 'General', 'document request': 'Document', 'resignation request': 'Resignation', 'leave request': 'Leave',
               'asset request': 'Asset', 'loan request': 'Loan', 'salary advance request': 'Advance Salary', 'air ticket request': 'Airticket',
               'late in / early out request': 'Lateinearlyout'}
OLD_BODY_WORD = {'salary advance request': 'advance salary', 'air ticket request': 'airticket', 'late in / early out request': 'lateinearlyout'}


def old_mail_texts(label, t_type):
    """The texts shipped before 1.106.16 (to find the templates nobody changed)."""
    word = OLD_BODY_WORD.get(label, label.replace(' request', ''))
    state = "created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"
    return {'subject': f'{OLD_SUBJECT[label]} Request - {t_type.replace("_", " ").title()}',
            'body': f'Dear {{{{ recipient_name }}}},\n\nYour {word} request has been {state}.\n\nRegards,\nManagement'}


def default_mail_texts(label, t_type):
    """created → the approver (also the next level and an escalation); approved / rejected → the employee."""
    cap = label[0].upper() + label[1:]
    lines = '{{ message }}\n\nRequest: ' + cap + ' {{ doc_number }} – {{ request_type }}\nEmployee: {{ employee_name }} ({{ emp_code }})\nReason: {{ reason }}'
    if 'created' in t_type:
        return {'subject': cap + ' {{ doc_number }} of {{ employee_name }} – waiting for your approval',
                'body': 'Dear {{ recipient_name }},\n\n' + lines + '\n\nPlease open ZEO to approve or reject it.\n\nRegards,\nZEO'}
    if 'approved' in t_type:
        return {'subject': 'Your ' + label + ' {{ doc_number }} is approved',
                'body': 'Dear {{ recipient_name }},\n\n' + lines + '\n\nRegards,\nZEO'}
    return {'subject': 'Your ' + label + ' {{ doc_number }} is rejected',
            'body': 'Dear {{ recipient_name }},\n\n' + lines + '\nReason for the rejection: {{ rejection_reason }}\n\n'
                    'You can correct the request and send it again.\n\nRegards,\nZEO'}


def create_default_email_templates(sender, tenant, **kwargs):
    from EmpManagement.models import EmailTemplate, DocExpEmailTemplate, DocRequestEmailTemplate, ResignationEmailTemplate
    from calendars.models import LvEmailTemplate,LatinEarlyoutEmailTemplate
    from OrganisationManager.models import brnch_mstr,AssetEmailTemplate
    from PayrollManagement.models import LoanEmailTemplate, AdvanceSalaryEmailTemplate, AirticketEmailTemplate

    with schema_context(tenant.schema_name):
        try:   # v1.67.19: the templates belong to HR (loan, advance salary and air ticket to Payroll) – none while the app is off
            from ZeoApps.services import is_active
            hr_on, pay_on = is_active('hrms'), is_active('payroll')
        except Exception:   # noqa: BLE001
            hr_on = pay_on = True
        pay_on = pay_on and hr_on   # the asset request templates are kept: Asset Management uses the same register
    # GeneralRequest EmailTemplate
        for branch in brnch_mstr.objects.all():
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not hr_on:
                    break
                email_template, created = EmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('general request', t_type)
                )
                email_template.branch.add(branch)
            
            # DocExpEmailTemplate
            for t_type in ['Employee Notification', 'User Notification']:
                if not hr_on:
                    break
                email_template, created =DocExpEmailTemplate.objects.get_or_create(
                    template_name=t_type,
                    defaults={
                        'subject': f'Document Expiry - {t_type}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nThis is a notification regarding document expiry.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)

            # DocRequestEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not hr_on:
                    break
                email_template, created = DocRequestEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('document request', t_type)
                )
                email_template.branch.add(branch)

            # ResignationEmailTemplate
            for t_type in ['resignation_created', 'resignation_approved', 'resignation_rejected']:
                if not hr_on:
                    break
                email_template, created =ResignationEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('resignation request', t_type)
                )
                email_template.branch.add(branch)

            # LvEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not hr_on:
                    break
                email_template, created = LvEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('leave request', t_type)
                )
                email_template.branch.add(branch)

            # AssetEmailTemplate
            for t_type in ['asset_created', 'asset_approved', 'asset_rejected']:
                email_template, created = AssetEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('asset request', t_type)
                )
                email_template.branch.add(branch)

            # LoanEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not pay_on:
                    break
                email_template, created = LoanEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('loan request', t_type)
                )
                email_template.branch.add(branch)

            # AdvanceSalaryEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not pay_on:
                    break
                email_template, created = AdvanceSalaryEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('salary advance request', t_type)
                )
                email_template.branch.add(branch)
            #AirticketEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not pay_on:
                    break
                email_template, created = AirticketEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('air ticket request', t_type)
                )
                email_template.branch.add(branch)
            #LateinearlyoutEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not hr_on:
                    break
                email_template, created = LatinEarlyoutEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults=default_mail_texts('late in / early out request', t_type)
                )
                email_template.branch.add(branch)
post_save.connect(add_company_to_superusers, sender=company)
post_schema_sync.connect(create_default_email_templates)

