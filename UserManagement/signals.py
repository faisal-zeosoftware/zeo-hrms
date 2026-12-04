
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
                    defaults={
                        'subject': f'General Request - {t_type.replace("_", " ").title()}',
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour general request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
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
                    defaults={
                        'subject': f'Document Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour document request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)

            # ResignationEmailTemplate
            for t_type in ['resignation_created', 'resignation_approved', 'resignation_rejected']:
                if not hr_on:
                    break
                email_template, created =ResignationEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults={
                        'subject': f'Resignation Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour resignation request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)

            # LvEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not hr_on:
                    break
                email_template, created = LvEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults={
                        'subject': f'Leave Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour leave request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)

            # AssetEmailTemplate
            for t_type in ['asset_created', 'asset_approved', 'asset_rejected']:
                email_template, created = AssetEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults={
                        'subject': f'Asset Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour asset request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)

            # LoanEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not pay_on:
                    break
                email_template, created = LoanEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults={
                        'subject': f'Loan Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour loan request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)

            # AdvanceSalaryEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not pay_on:
                    break
                email_template, created = AdvanceSalaryEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults={
                        'subject': f'Advance Salary Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour advance salary request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)
            #AirticketEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not pay_on:
                    break
                email_template, created = AirticketEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults={
                        'subject': f'Airticket Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour airticket request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)
            #LateinearlyoutEmailTemplate
            for t_type in ['request_created', 'request_approved', 'request_rejected']:
                if not hr_on:
                    break
                email_template, created = LatinEarlyoutEmailTemplate.objects.get_or_create(
                    template_type=t_type,
                    defaults={
                        'subject': f'Lateinearlyout Request - {t_type.replace("_", " ").title()}', 
                        'body': f'Dear {{{{ recipient_name }}}},\n\nYour lateinearlyout request has been {"created" if "created" in t_type else "approved" if "approved" in t_type else "rejected"}.\n\nRegards,\nManagement'
                    }
                )
                email_template.branch.add(branch)
post_save.connect(add_company_to_superusers, sender=company)
post_schema_sync.connect(create_default_email_templates)

