from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from django_tenants.signals import post_schema_sync
from django.dispatch import receiver
from django_tenants.utils import schema_context
from django.apps import apps
from datetime import date
from .models import AssetType,AssetApprovalWorkflow,AssetApprovalLevel,ctgry_master,dept_master,desgntn_master
from EmpManagement .models import document_type
from UserManagement .models import company
from django.db.models.signals import post_migrate
from django.dispatch import receiver
from django.contrib.auth.models import Group, Permission
from PayrollManagement .models import SalaryComponent
import contextvars

# v1.62.1 (user request 2 Nov): (name, code) of the first branch chosen on the Create company form ("Copy from an existing
# company"); None = the company name and BR-<schema> as before. Set by UserManagement.company_jobs around the creation.
FIRST_BRANCH = contextvars.ContextVar('zeo_first_branch', default=None)


@receiver(post_schema_sync)
def create_tenant_defaults(sender, tenant, **kwargs):
    # from EmpManagement .models import document_type
    with schema_context(tenant.schema_name):
        # Resolve models
        brnch_mstr = apps.get_model('OrganisationManager', 'brnch_mstr')
        leave_type = apps.get_model('calendars', 'leave_type')
        weekend_calendar = apps.get_model('calendars', 'weekend_calendar')
        assign_weekend = apps.get_model('calendars', 'assign_weekend')
        holiday_calendar = apps.get_model('calendars', 'holiday_calendar')
        holiday = apps.get_model('calendars', 'holiday')
        assign_holiday = apps.get_model('calendars', 'assign_holiday')
        SalaryComponent = apps.get_model('PayrollManagement', 'SalaryComponent')

        # Branch
        _first = FIRST_BRANCH.get()
        branch = brnch_mstr.objects.create(
            branch_name=(_first[0] if _first else tenant.name)[:100],
            # branch_logo=tenant.logo,
            branch_code=(_first[1] if _first else f"BR-{tenant.schema_name[:10].upper()}")[:50],
            probation_period_days=30,
            br_country=tenant.country,
            br_city="Sample City",
            br_pincode="123456",
            br_branch_nmbr_1=f"BN-{tenant.schema_name[:10].upper()}",
            br_branch_mail=getattr(tenant, 'company_email', 'branch@example.com'),
        )

        # Current year
        current_year = _zt_today().year

        # 1. Create Default Weekend Calendar (Saturdays and Sundays as off)
        weekend = weekend_calendar.objects.create(
            description=f"Default Weekend Calendar {current_year}",
            calendar_code=f"WEND-{current_year}-{tenant.schema_name[:5]}",
            year=current_year,
            monday='fullday',
            tuesday='fullday',
            wednesday='fullday',
            thursday='fullday',
            friday='fullday',
            saturday='leave',
            sunday='leave'
        )

        # Assign Weekend Calendar to Default Branch
        assignment_w = assign_weekend.objects.create(
            related_to='branch',
            weekend_model=weekend
        )
        assignment_w.branch.add(branch)

        # 2. Create Default Holiday Calendar
        h_calendar = holiday_calendar.objects.create(
            calendar_title=f"Default Holiday Calendar {current_year}",
            year=current_year
        )

        # v1.15.1: the default holidays come from the company's country pack (CountryPack/holidays.py) instead of a
        # fixed western list for every company. Islamic holidays are added with their expected dates and a note.
        try:
            from CountryPack.packs import pack_for_country
            from CountryPack.holidays import seed_calendar
            _ctry = getattr(tenant, 'country', None)
            seed_calendar(h_calendar, pack_for_country(_ctry) if _ctry is not None else 'AE', current_year)   # v1.26.0: by ISO / name
        except Exception:
            holiday.objects.get_or_create(
                description=f"New Year's Day {current_year}",
                defaults={'calendar': h_calendar, 'start_date': date(current_year, 1, 1), 'end_date': date(current_year, 1, 1)},
            )

        # Assign Holiday Calendar to Default Branch
        assignment_h = assign_holiday.objects.create(
            related_to='branch',
            holiday_model=h_calendar
        )
        assignment_h.branch.add(branch)

       # Default leave types
        default_leaves = [
            ("Sick Leave", "SL", "paid", True,  False, "sick"),
            ("Annual Leave", "AL", "paid", False, False, "annual"),
            ("Casual Leave", "CL", "paid", False, False, "casual"),
            ("Maternity Leave", "ML", "paid", False, False, "maternity"),
            ("Paternity Leave", "PL", "paid", False, False, "paternity"),
            ("Compensatory Leave", "COMP", "paid", False, True, "compensatory"),
        ]

        for (
            name,
            code,
            leave_type_value,
            enable_leave_pay_rule,
            is_compensatory,
            leave_category,
        ) in default_leaves:

            leave_type.objects.update_or_create(
                code=f"{code}-{tenant.schema_name[:3].upper()}",
                branch=branch,
                defaults={
                    "name": name,
                    "type": leave_type_value,
                    "unit": "days",
                    "negative": False,
                    "description": f"Default {name}",
                    "allow_half_day": True,
                    "include_weekend": False,
                    "include_holiday": False,
                    "use_common_workflow": True,
                    "include_dashboard": True,
                    "leave_category":f"leave_category{name}",

                    "enable_leave_pay_rule": enable_leave_pay_rule,
                    "is_compensatory": is_compensatory,

                    # leave category
                    "leave_category": leave_category,
                },
            )
            # Default salary components - PASSING branch EXPLICITLY
            default_salary_components = [
                ("Basic", "addition", "BAS", "basic", "fixed", "", False, True, False, False),
                # v1.106.7 the UAE name (the country pack added "Housing Allowance" next to "HRA"); no "Petty Cash" – it is no salary item
                ("Housing Allowance", "addition", "HRA", "hra", "fixed", "", False, True, False, False),
                ("Air Ticket", "addition", "ATK", "air_ticket", "fixed", "", False, True, False, True),
                ("Gratuity", "others", "GTY", "gratuity", "variable", "monthly_gratuity_accrual", False, False, False, True),   # v1.67.19: a provision (employer cost), never paid on the payslip
                # deductions used automatically by payroll for approved loans and salary advances
                ("Loan Deduction", "deduction", "LOAN", "loan", "variable", "", True, True, False, False),
                ("Advance Salary Deduction", "deduction", "ADV", "advance_salary", "variable", "", False, True, True, False),
                ]
            for (
                name,
                component_type,
                code,
                payroll_category,
                component_value_type,
                formula,
                loan,
                show_in_payslip,
                advance_salary,
                air_ticket,
            ) in default_salary_components:
                obj, created = SalaryComponent.objects.get_or_create(
                    code=code,
                    branch=branch,  # Link to branch for uniqueness
                    defaults={
                        "name": name,
                        "component_type": component_type,
                        "payroll_category": payroll_category,
                        "component_value_type": component_value_type,
                        # "fixed": fixed,
                        "formula": formula,
                        "description": f"Default {name} Component",
                        # "loan": loan,
                        "show_in_payslip": show_in_payslip,
                        # v1.67.15 Basic and HRA are reduced by unpaid leave / absence (no wage for unpaid leave) – a new company's
                        # Basic was not, so an employee on 4 days' unpaid leave was paid the whole basic
                        "deduct_leave": code in ("BAS", "HRA"),
                        # "advance_salary":advance_salary,
                        # "air_ticket":air_ticket,
                    },
                )
        # Standard departments, designations, categories and religions (OrganisationManager/defaults.py)
        from OrganisationManager import defaults as std_defaults
        std_defaults.load_all([branch], schema=tenant.schema_name)

        country_name = (tenant.country.country_name.strip().upper()if tenant.country else "")
        # v1.14.0: the document types of the company country's pack (AE: Emirates ID, Passport – as before)
        try:
            from CountryPack.services import document_types_for_country
            default_document_types = document_types_for_country(tenant.country) if tenant.country else []
        except ImportError:
            default_document_types = ["Emirates ID", "Passport"] if country_name in ["UAE", "UNITED ARAB EMIRATES"] else []
        if default_document_types:
            for name in default_document_types:
                doc_type, created = document_type.objects.get_or_create(
                    type_name=name,
                    defaults={
                        "description": f"Default {name} document type",
                    }
                )

                doc_type.branch.add(branch)

from django.db.models.signals import post_save
# from django.dispatch import receiver
# from calendars .models import leave_type
from .models import brnch_mstr, DocumentNumbering
# from PayrollManagement .models import SalaryComponent
from datetime import timedelta
from django.utils import timezone
from django.db import transaction

def branch_doc_prefix(branch, doc_type):
    """e.g. BR-DXB + leave_request → DXB-LEA; unique per document type (a number is added when needed)."""
    import re
    code = re.sub(r'[^A-Z0-9]', '', (branch.branch_code or '').upper())
    code = re.sub(r'^BR(?=[A-Z0-9])', '', code) or f'B{branch.pk}'
    # v1.22.1: the types added for the other transaction screens have their own short codes (EXP… would repeat)
    short = {'expense_trip': 'TRP', 'expense_report': 'EXR', 'expense_advance': 'EXA', 'profile_change_request': 'PCR',
             'letter_request': 'LTR', 'grievance': 'GRV', 'asset_return': 'ART', 'asset_transfer': 'ATR',
             'asset_maintenance': 'AMN', 'asset_damage': 'ADM', 'asset_loss': 'ALS', 'asset_disposal': 'ADS',
             'manpower_requisition': 'MRF', 'job_offer': 'OFR', 'attendance_correction': 'ACR',
             'employee_transfer': 'ETR', 'exit_settlement': 'FSS', 'shift_request': 'SHR'}.get(doc_type, doc_type[:3].upper())
    base = f"{code[:3]}-{short}"
    prefix, n = base, 2
    while DocumentNumbering.objects.filter(type=doc_type, prefix__iexact=prefix).exclude(branch_id=branch).exists():
        prefix = f"{code[:2]}{n}-{short}"
        n += 1
    return prefix[:8]


@receiver(post_save, sender=brnch_mstr)
def create_defaults_for_branch(sender, instance, created, **kwargs):
    if not created:
        return

    # a new branch sees the company's standard departments, designations and categories (v1.7.2)
    try:
        from OrganisationManager import defaults as std_defaults
        std_defaults.load_all([instance], create=False)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Standard masters could not be linked to the new branch')

    with transaction.atomic():
        try:   # v1.67.6 (setup) item 4: the company-wide series of the other apps live on the head office only
            from ZeoApps.numbering import COMPANY_WIDE as _cw
        except Exception:
            _cw = {}
        for doc_type, _ in DocumentNumbering.DOCUMENT_TYPES:
            if doc_type in _cw:
                continue

            # v1.10.0: a prefix of its own per branch (all branches used "BR-…" and produced the same numbers)
            prefix = branch_doc_prefix(instance, doc_type)

            DocumentNumbering.objects.get_or_create(
                branch_id=instance,
                type=doc_type,
                defaults={
                    'prefix': prefix,
                    'suffix': '',
                    'current_number': 0,
                    'total_length': 12,
                    'created_by': getattr(instance, 'br_created_by', None),
                    'start_date': _zt_today(),
                    # v1.67.8 (fixes) item 6: no end date unless one is entered (was today + 365 – the numbering of the branch
                    # stopped after a year: "Document number cannot be generated outside the valid date range")
                    'end_date': None,
                }
            )

    # v1.22.0: a branch added later gets the first branch's calendars, leave types, workflows and salary components
    try:
        from OrganisationManager.branch_setup import for_new_branch   # v1.62.1: the branch chosen on the form
        if brnch_mstr.objects.exclude(pk=instance.pk).exists():
            for_new_branch(instance, user=getattr(instance, 'br_created_by', None))
    except Exception:
        import logging
        logging.getLogger(__name__).exception('The set-up of the first branch could not be copied to the new branch')

    # Default e-mail templates. They used to be created only from post_schema_sync, which can run
    # before the first branch exists, so new companies had no templates at all.
    try:
        from django.db import connection
        from UserManagement.signals import create_default_email_templates
        tenant = getattr(connection, 'tenant', None)
        if tenant is not None and getattr(tenant, 'schema_name', 'public') != 'public':
            create_default_email_templates(sender=None, tenant=tenant)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Default e-mail templates could not be created')

@receiver(post_save, sender=AssetType)
def create_workflow_and_default_level(sender, instance, created, **kwargs):
    if not created:
        return

    if AssetApprovalWorkflow.objects.filter(asset_type=instance).exists():
        return
    # 1. Create Workflow – v1.106.10 (ESS check): it was always 'no_approval', so every asset request was approved the moment it was
    #    sent, by nobody, while the employee read "sent for approval" (general and document requests were fixed in 1.73.1 / 1.88.0).
    #    Now the reporting manager approves, or "No approval" in a company that chose no approval by default – as for the other types.
    workflow = AssetApprovalWorkflow.objects.create(
        asset_type=instance,
        approval_type=__import__('ZeoAdmin.approval_defaults', fromlist=['x']).new_kind('Asset requests')
    )

    # 2. the type's branches – v1.106.10: they are saved after the type (the API sets them after this signal), so the chain had none;
    #    taken when the save is committed, every branch when the type names none
    def _branches(wid=workflow.pk, tid=instance.pk):
        try:
            from OrganisationManager.models import brnch_mstr
            t = AssetType.objects.filter(pk=tid).first()
            w = AssetApprovalWorkflow.objects.filter(pk=wid).first()
            if t is not None and w is not None and not w.branch.exists():
                w.branch.set(list(t.branch.all()) or list(brnch_mstr.objects.all()))
        except Exception:   # noqa: BLE001
            pass
    from django.db import transaction as _tx
    _tx.on_commit(_branches)

    # 3. Create Default Level
    AssetApprovalLevel.objects.create(
        workflow=workflow,
        level=1,
        role="Auto Level",
        approver=None
    )
SETTINGS_CODES = [
    'add_term', 'change_term', 'delete_term',   # v1.15.0 translations are server-wide: company admins / named translators only
    'view_brnch_mstr',
    'add_brnch_mstr',
    'change_brnch_mstr',
    'delete_brnch_mstr',

    "add_customuser",
    "change_customuser",
    "delete_customuser",
    "view_customuser",

    "add_group",
    "change_group",
    "delete_group",
    "view_group",

    "add_userbranchaccess",
    "change_userbranchaccess",
    "delete_userbranchaccess",
    "view_userbranchaccess",

    "add_permission",
    "change_permission",
    "delete_permission",
    "view_permission",

    'view_state_mstr',
    'add_state_mstr',
    'change_state_mstr',
    'delete_state_mstr',


    'view_document_type',
    'add_document_type',
    'change_document_type',
    'delete_document_type',

    "add_company",
    "change_company",
    "delete_company",
    "view_company",

    'view_documentnumbering',
    'add_documentnumbering',
    'change_documentnumbering',
    'delete_documentnumbering',

    'view_companypolicy',
    'add_companypolicy',
    'change_companypolicy',
    'delete_companypolicy',

    "add_emailconfiguration",
    "change_emailconfiguration",
    "delete_emailconfiguration",
    "view_emailconfiguration",

    "add_announcement",
    "change_announcement",
    "delete_announcement",
    "view_announcement",

    'view_notificationsettings',
    'add_notificationsettings',
    'change_notificationsettings',
    'delete_notificationsettings',
]
PAYROLL_CODES = [
    # Payroll
    "add_payrollrun",
    "change_payrollrun",
    "delete_payrollrun",
    "view_payrollrun",

    # Pay Structure
    "add_paystructure",
    "change_paystructure",
    "delete_paystructure",
    "view_paystructure",

    # Salary Component
    "add_salarycomponent",
    "change_salarycomponent",
    "delete_salarycomponent",
    "view_salarycomponent",
    "import_salarycomponent",

    # Employee Salary
    "add_employeesalarystructure",
    "change_employeesalarystructure",
    "delete_employeesalarystructure",
    "view_employeesalarystructure",
    "import_employeesalarystructure",

    # v1.62.3 (item 141, user decision 1 Nov): payroll preparers always see the payslips of their runs (drafts too) – without it
    # they saw released payslips only and could not confirm / send the run's payslips for approval
    "view_payslip",

    # Payslip Approvals
    "add_payslipapproval",
    "change_payslipapproval",
    "delete_payslipapproval",
    "view_payslipapproval",

    # Payroll Approval Level
    "add_payslipcommonworkflow",
    "change_payslipcommonworkflow",
    "delete_payslipcommonworkflow",
    "view_payslipcommonworkflow",

    # Advance Salary Approval List
    "add_advancesalaryapproval",
    "change_advancesalaryapproval",
    "delete_advancesalaryapproval",
    "view_advancesalaryapproval",

    # Advance Salary Request
    "add_advancesalaryrequest",
    "change_advancesalaryrequest",
    "delete_advancesalaryrequest",
    "view_advancesalaryrequest",

    # Advance Salary Escalation
    "add_advsalary_escalation",
    "change_advsalary_escalation",
    "delete_advsalary_escalation",
    "view_advsalary_escalation",
    "export_advsalary_escalation",

    # Advance Salary Approval Level
    "add_advancecommonworkflow",
    "change_advancecommonworkflow",
    "delete_advancecommonworkflow",
    "view_advancecommonworkflow",

    # WPS
    "add_wps",
    "change_wps",
    "delete_wps",
    "view_wps",
    "export_wps",
]
# v1.67.24 (pending 285, decision 14 Nov): what the standard Payroll Manager holds besides the above – the whole payroll month
# (payslips and their lines, salary rows and revisions, monthly inputs, loans and advances with their schedules and recoveries,
# holds and splits, arrears, off-cycle and pay-calendar runs, WPS per branch, cost allocation) and payroll reports / provisions /
# journals to read. Not: final settlement approval / validation / payment, unlocking a locked period, the payroll settings,
# statutory schemes and legal rates (read only), posting to accounting, company settings and users.
PAYROLL_CODES_1_67_24 = [
    'add_payslip', 'change_payslip', 'view_payslipcomponent', 'add_payslipcomponent', 'change_payslipcomponent',
    'view_payslipleave', 'view_payrollrunbranch', 'add_payrollrunbranch', 'change_payrollrunbranch',
    'add_salarystructure', 'change_salarystructure', 'view_salarystructure', 'view_salaryrevisionhistory',
    'add_loanapplication', 'change_loanapplication', 'view_loanapplication', 'add_loanrepayment', 'change_loanrepayment', 'view_loanrepayment',
    'view_loantype', 'view_loanapproval', 'add_loanterms', 'change_loanterms', 'view_loanterms', 'add_loanevent', 'view_loanevent',
    'add_advanceterms', 'change_advanceterms', 'view_advanceterms', 'add_advanceinstalment', 'change_advanceinstalment', 'view_advanceinstalment',
    'view_loantyperule', 'add_recovery', 'change_recovery', 'view_recovery', 'add_recoveryentry', 'view_recoveryentry',
    'add_deductioncut', 'change_deductioncut', 'view_deductioncut', 'add_salaryhold', 'change_salaryhold', 'view_salaryhold',
    'add_paysplit', 'change_paysplit', 'view_paysplit', 'add_arrearline', 'change_arrearline', 'view_arrearline',
    'add_offcyclerun', 'change_offcyclerun', 'view_offcyclerun', 'add_calendarrun', 'change_calendarrun', 'view_calendarrun', 'view_paycalendar',
    'add_branchwps', 'change_branchwps', 'view_branchwps', 'add_costallocation', 'change_costallocation', 'view_costallocation',
    'view_runcontrol', 'view_provisionrun', 'view_provisionline', 'view_accrualentry', 'view_leaveencashment', 'view_periodlock',
    'view_payrollplussettings', 'view_statutoryscheme', 'view_legalrate', 'view_employeepension', 'view_exitsettlement',
    'view_journalbatch', 'view_journalline', 'view_accounting',
]
PAYROLL_CODES = PAYROLL_CODES + [c for c in PAYROLL_CODES_1_67_24 if c not in PAYROLL_CODES]
# v1.73.2 (test run): finance could not do its two steps of a final settlement (Exit › Leavers): the Payroll Manager group had only
# "view". It now checks ("Checked – send for approval" / "Send back to HR") and marks the settlement paid. Approving stays with
# the approve right, and the system still refuses the same person for two steps. Existing companies:
#   python manage.py payroll_manager_rights --apply
PAYROLL_CODES_1_73_2 = ['validate_exitsettlement', 'pay_exitsettlement']
PAYROLL_CODES = PAYROLL_CODES + [c for c in PAYROLL_CODES_1_73_2 if c not in PAYROLL_CODES]
# v1.106.9 (bulk test gap 17): the Payroll Manager saw 0 employees and 0 leave requests – the salary, WPS and leave-salary screens
# list employees. Read-only rights on the employee, the bank details and leave (no change rights).
PAYROLL_CODES_1_106_9 = ['view_emp_master', 'view_employeebankdetail', 'view_bankextra', 'view_emp_leave_balance',
                         'view_employee_leave_request', 'view_attendance', 'view_holiday', 'view_holiday_calendar', 'view_assign_holiday']
PAYROLL_CODES = PAYROLL_CODES + [c for c in PAYROLL_CODES_1_106_9 if c not in PAYROLL_CODES]
# v1.106.16 (security test): the list-level actions now need the screen's right – the payroll team runs the air-ticket
# allocation and uploads overtime (a payroll input), so the Payroll Manager group gets those two rights. Existing companies:
#   python manage.py payroll_manager_rights --apply
PAYROLL_CODES_1_106_16 = ['view_airticketallocation', 'change_airticketallocation', 'view_employeeovertime', 'add_employeeovertime', 'change_employeeovertime']
PAYROLL_CODES = PAYROLL_CODES + [c for c in PAYROLL_CODES_1_106_16 if c not in PAYROLL_CODES]
HR_MANAGER_EXCLUDED_APPS = (   # v1.106.9 the apps the standard "HR Manager" group no longer opens (their own role groups do)
    'ZeoLedger', 'ZeoSales', 'ZeoPurchase', 'ZeoInventory', 'ZeoMasters', 'ZeoPOS', 'ZeoMfg', 'ZeoGarage', 'ZeoJobCost',
    'ZeoProperty', 'ZeoMaintenance', 'ZeoCRM', 'ZeoProjects', 'ZeoHSE',
    'ZeoCloud', 'ZeoDeveloper', 'ZeoLicence', 'ZeoGroup', 'oauth2_provider', 'django_celery_beat', 'admin', 'authtoken',
    'sessions', 'sites', 'contenttypes', 'permissions')
@receiver(post_migrate)
def create_default_groups(sender, **kwargs):
    hr_group, _ = Group.objects.get_or_create(name="HR Manager")
    # v1.106.9 (bulk test gap 3): "HR Manager" held every right of every app (5,613) – an HR manager read and posted in
    # Accounting, Sales, Purchase, Inventory, POS … It keeps every HR, payroll and shared right; the business apps and the
    # platform's own administration are given by their own role groups ("Company administrators" still has everything).
    hr_group.permissions.set(
    Permission.objects.exclude(
        codename__in=SETTINGS_CODES
    ).exclude(content_type__app_label__in=HR_MANAGER_EXCLUDED_APPS)
)
    
    payroll_group, _ = Group.objects.get_or_create(name="Payroll Manager")
    payroll_group.permissions.set(
            Permission.objects.filter(
                codename__in=PAYROLL_CODES
            )
        )
    




# v1.107.10 (QA19-N02): the HR document prefixes of a branch are made from its code when the branch is saved (DXB-LEA …). The
# first branch is made by the company save with a provisional code and renamed by setup (Head Office SHJ), and HR may correct a
# code in Setup › Branches – the 28 prefixes kept the old code (ZEO-LEA-0001 for a leave of the SHJ head office). Now a change of
# the code moves the prefixes the old code made to the new code, for counters not used yet; numbers already given keep theirs.
from django.db.models.signals import pre_save as _pre_save


@receiver(_pre_save, sender=brnch_mstr)
def _branch_code_before(sender, instance, **kwargs):
    instance._old_branch_code = None
    if instance.pk:
        instance._old_branch_code = brnch_mstr.objects.filter(pk=instance.pk).values_list('branch_code', flat=True).first()


@receiver(post_save, sender=brnch_mstr)
def _branch_code_prefixes(sender, instance, created, **kwargs):
    import re
    old = getattr(instance, '_old_branch_code', None)
    if created or not old or old == instance.branch_code:
        return
    part = lambda c: re.sub(r'^BR(?=[A-Z0-9])', '', re.sub(r'[^A-Z0-9]', '', (c or '').upper()))[:3]
    o, n = part(old), part(instance.branch_code)
    if not o or not n or o == n:
        return
    try:
        for d in DocumentNumbering.objects.filter(branch_id=instance, current_number=0, prefix__startswith=o + '-'):
            new = branch_doc_prefix(instance, d.type)
            if new != d.prefix:
                d.prefix = new
                d.save(update_fields=['prefix'])
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Document prefixes not moved to the new branch code')
