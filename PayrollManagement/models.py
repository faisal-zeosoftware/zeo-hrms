from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.utils import timezone
from datetime import datetime,timedelta
from EmpManagement .utils import send_notification_email,get_employee_context
from EmpManagement.utils import approver_msg as _approver_msg   # v1.73.21 (item 3)
from EmpManagement .models import RequestNotification
# from calendars .models import LeaveApproval
from django.db.models import Max 
from django.db import transaction
from django.db.models.signals import pre_save
from django.conf import settings
from decimal import Decimal
# Create your models here.

    
def _zt_step_user(user, employee):
    """v1.73.19 (item 5): the person who decides a level – the named approver, else branch HR → company HR → administrator."""
    try:
        from LeavePolicy.approvers import pick
        return pick(user, employee)[0]
    except Exception:   # noqa: BLE001
        return user


def _zt_fl(level, employee):
    """v1.73.19 (item 5): the person who decides a first level (resolved once): the named approver, else branch HR → company HR → admin."""
    if level is None:
        return None
    if not hasattr(level, '_zt_who'):
        level._zt_who = _zt_step_user(level.approver, employee)
    return level._zt_who


class SalaryComponent(models.Model):
    COMPONENT_TYPES = [
        ('deduction', 'Deduction'),
        ('addition', 'Addition'),
        ('others', 'Others'),
    ]
    COMPONENT_MASTER_CHOICES = [
        ('basic', 'Basic Salary'),
        ('hra', 'HRA'),
        ('education_allowance', 'Education Allowance'),
        ('transport_allowance', 'Transport Allowance'),
        ('food_allowance', 'Food Allowance'),
        ('housing_allowance', 'Housing Allowance'),
        ('telephone_allowance', 'Telephone Allowance'),
        ('medical_allowance', 'Medical Allowance'),
        ('travel_allowance', 'Travel Allowance'),
        ('other_allowance', 'Other Allowance'),
        ('bonus', 'Bonus'),
        ('commission', 'Commission'),
        ('overtime', 'Overtime'),
        ('loan', 'Loan Deduction'),
        ('advance_salary', 'Advance Salary'),
        ('air_ticket', 'Air Ticket'),
        ('gratuity', 'Gratuity'),
        ('leave_encashment', 'Leave Encashment'),
        ('pf', 'Provident Fund'),
        ('esi', 'ESI'),
        ('tax', 'Tax'),
        
    ]
    COMPONENT_VALUE_TYPES = [
    ('fixed', 'Fixed'),
    ('variable', 'Variable'),]

    name = models.CharField(max_length=100)  # Component name (e.g., HRA, PF)
    component_type = models.CharField(max_length=20, choices=COMPONENT_TYPES)
    payroll_category = models.CharField(max_length=50,choices=COMPONENT_MASTER_CHOICES,default='basic')
    branch = models.ForeignKey('OrganisationManager.brnch_mstr', on_delete=models.CASCADE,null=True,blank=True, related_name='salary_components')
    code = models.CharField(max_length=20,null=True)
    deduct_leave=models.BooleanField(default=False)
    component_value_type = models.CharField(max_length=20,choices=COMPONENT_VALUE_TYPES,default='fixed')
    formula = models.CharField(max_length=255, blank=True, null=True, help_text="Formula to calculate this component (e.g., 'basic_salary * 0.4')")
    description = models.TextField(blank=True, null=True)
    show_in_payslip = models.BooleanField(default=True, help_text="Should this component be shown on the payslip?")
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['name', 'branch'], name='unique_salary_component_name_per_branch'),
            models.UniqueConstraint(fields=['code', 'branch'], name='unique_salary_component_code_per_branch'),
        ]
    def __str__(self):
        return f"{self.name} ({self.get_component_type_display()})"

class SalaryStructure(models.Model):
    name = models.CharField(max_length=100, help_text="Name of the structure (e.g., Manager, Worker)")
    description = models.TextField(blank=True, null=True)
    branch = models.ManyToManyField('OrganisationManager.brnch_mstr', blank=True, related_name='salary_structures')
    components = models.ManyToManyField(SalaryComponent, related_name='salary_structures', help_text="Salary components included in this structure")
    employees = models.ManyToManyField('EmpManagement.emp_master', related_name='assigned_salary_structures', blank=True, help_text="Employees assigned to this structure")
    is_active = models.BooleanField(default=True)
    date_created = models.DateTimeField(auto_now_add=True)
    date_updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name
class EmployeeSalaryStructure(models.Model):
    employee = models.ForeignKey('EmpManagement.emp_master', on_delete=models.CASCADE, related_name='salary_structures')
    component = models.ForeignKey(SalaryComponent, on_delete=models.CASCADE, related_name='employee_components')
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, null=True, blank=True, help_text="Amount for this component")
    is_active = models.BooleanField(default=True, help_text="Is this component active for the employee?")
    date_created = models.DateTimeField(auto_now_add=True)
    date_updated = models.DateTimeField(auto_now=True)
    valid_from = models.DateField(
        null=True,
        blank=True,
        help_text="Month from which this amount becomes active"
    )

    valid_until = models.DateField(
        null=True,
        blank=True,
        help_text="Last month for which this amount is active"
    )

    class Meta:
        unique_together = ('employee', 'component')  # Ensure no duplicate components for an employee
        permissions = (
            ('import_salarycomponent', 'Can import Salary component'),
            # Add more custom permissions here
        )

    def __str__(self):
        return f"{self.employee} - {self.component.name} ({self.amount})"

class PayStructure(models.Model):

    WORKING_DAY_CHOICES = [
        ('SUN', 'Sunday'),
        ('MON', 'Monday'),
        ('TUE', 'Tuesday'),
        ('WED', 'Wednesday'),
        ('THU', 'Thursday'),
        ('FRI', 'Friday'),
        ('SAT', 'Saturday'),
    ]

    SALARY_CALCULATION_CHOICES = [
        ('CALENDAR_DAYS', 'Calendar Days'),
        ('ORGANIZATION_DAYS', 'Organization Days'),
        ('FIXED_DAYS', 'Fixed Days'),
    ]

    OVERTIME_SOURCE_CHOICES = [
        ('ATTENDANCE', 'Attendance-Based'),
        ('MANUAL', 'Manual Entry'),
        ('COMBINED', 'Combined'),
    ]

    ATTENDANCE_CYCLE_CHOICES = [
        ('MONTH', 'Calendar Month'),
        ('CUSTOM', 'Custom Cycle'),
    ]

    branch       = models.ManyToManyField('OrganisationManager.brnch_mstr', blank=True, related_name='payroll_structures')
    department   = models.ManyToManyField('OrganisationManager.dept_master', blank=True, related_name='payroll_deptstructures')
    category     = models.ManyToManyField('OrganisationManager.ctgry_master', blank=True, related_name='payroll_ctgrystructures')
    designation  = models.ManyToManyField('OrganisationManager.desgntn_master', blank=True, related_name='payroll_desgntnstructures')
    # 1️⃣ Working week
    working_days = models.JSONField(
        default=list,
        help_text="Example: ['MON','TUE','WED','THU','FRI']"
    )

    # 2️⃣ Salary calculation
    salary_calculation_type = models.CharField(
        max_length=20,
        choices=SALARY_CALCULATION_CHOICES,
        default='CALENDAR_DAYS'
    )
    fixed_working_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True
    )

    # 3️⃣ Attendance cycle
    attendance_cycle_type = models.CharField(
        max_length=10,
        choices=ATTENDANCE_CYCLE_CHOICES,
        default='MONTH'
    )
    cycle_start_day = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Example: 26"
    )
    cycle_end_day = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Example: 25"
    )

    payday = models.PositiveSmallIntegerField(
        null=True,
        blank=True
    )
    overtime_source = models.CharField(
        max_length=20,
        choices=OVERTIME_SOURCE_CHOICES,
        default='ATTENDANCE'
    )
    payroll_start_month = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"PayStructure - {self.branch}"

    def clean(self):
        super().clean()
        if self.salary_calculation_type in ['ORGANIZATION_DAYS', 'FIXED_DAYS'] and self.fixed_working_days is None:
            raise ValidationError({
                'fixed_working_days': f"Fixed working days is required when calculation type is {self.get_salary_calculation_type_display()}."
            })
class PayrollRun(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('processed', 'Processed'),
        ('approved', 'Approved'),
        ('paid', 'Paid'),
    ]
    
    MONTH_CHOICES = [
        (1, 'January'),
        (2, 'February'),
        (3, 'March'),
        (4, 'April'),
        (5, 'May'),
        (6, 'June'),
        (7, 'July'),
        (8, 'August'),
        (9, 'September'),
        (10, 'October'),
        (11, 'November'),
        (12, 'December'),
    ]
    
    # document_number = models.CharField(max_length=50, unique=True, null=True, blank=True)
    name = models.CharField(max_length=100, blank=True, help_text="Optional payroll run name")
    arabic_name = models.CharField(max_length=100, blank=True, help_text="arabic payroll run name")
    month = models.IntegerField(choices=MONTH_CHOICES, help_text="Month of the payroll period")
    year = models.IntegerField(help_text="Year of the payroll period")
    # 🔐 FROZEN ATTENDANCE DATES
    attendance_start_date = models.DateField(blank=True,null=True,)
    attendance_end_date = models.DateField(blank=True,null=True,)
    payment_date = models.DateField(null=True, blank=True, help_text="When employees will be paid")
    branch = models.ManyToManyField('OrganisationManager.brnch_mstr',through='PayrollRunBranch',related_name='payroll_runs',blank=True,)
    department = models.ManyToManyField('OrganisationManager.dept_master',blank=True)
    employees = models.ManyToManyField('EmpManagement.emp_master',blank=True)
    category = models.ManyToManyField('OrganisationManager.ctgry_master',blank=True)
    designation = models.ManyToManyField('OrganisationManager.desgntn_master',blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        permissions = (
                ("add_wps", "Can add wps"),
                ("view_wps", "Can view wps"),
                ("change_wps", "Can change wps"),
                ("export_wps", "Can export wps"),
                ("delete_wps", "Can delete wps"),
        )
    def get_employees(self):
        from EmpManagement.models import emp_master
        try:
            # ✅ If specific employees are selected, return only them
            if self.employees.exists():
                return self.employees.all()

            # ✅ Otherwise fall back to branch/department/category filtering
            employees = emp_master.objects.all()
            if self.branch:
                employees = employees.filter(emp_branch_id=self.branch)
            if self.department:
                employees = employees.filter(emp_dept_id=self.department)
            if self.category:
                employees = employees.filter(emp_ctgry_id=self.category)

            return employees
        except Exception:
            return emp_master.objects.none()

    def get_month_display(self):
        return dict(self.MONTH_CHOICES).get(self.month, 'Unknown')

    def __str__(self):
        return f"Payroll - {self.get_month_display()} {self.year} ({self.status})"

class PayrollRunBranch(models.Model):
    """
    The join row for PayrollRun <-> brnch_mstr. Exists specifically to carry a
    document_number per branch, since numbering sequences are branch-scoped
    (see DocumentNumbering's unique_type_per_branch constraint) and a single
    run can now touch several branches at once.
    """
    payroll_run = models.ForeignKey(
        'PayrollRun', on_delete=models.CASCADE, related_name='branch_documents'
    )
    branch = models.ForeignKey('OrganisationManager.brnch_mstr', on_delete=models.CASCADE)
    document_number = models.CharField(max_length=50, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
 
    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['payroll_run', 'branch'], name='unique_branch_per_payroll_run'
            ),
        ]
 
    def __str__(self):
        return f"{self.payroll_run_id} - {self.branch.branch_name} - {self.document_number}"
def _payroll_currency():
    """v1.106.17 (QA 10/16): read once inside a payroll run."""
    from .perf import memo
    return memo('v10617-currency', _payroll_currency_read)


def _payroll_currency_read():
    """v1.67.10 (regression): the currency of a payslip is the company's (the currency set on the company, else the currency
    of the company's country). It was the currency of the employee's own country – an Indian employee of a UAE company
    got "Amounts in INR" / "INR 9,385.17" on the payslip (the amount in words said dirhams) and INR in the registers."""
    try:
        from django.db import connection
        comp = getattr(connection, 'tenant', None)
        if getattr(comp, 'country', None) is None and getattr(comp, 'currency', None) is None:   # set_schema() without the company row
            from UserManagement.models import company as _Company
            comp = _Company.objects.filter(schema_name=connection.schema_name).select_related('country', 'currency').first()
        cur = getattr(comp, 'currency', None)
        if cur is not None:
            return cur
        ctry = getattr(comp, 'country', None)
        if ctry is not None and hasattr(ctry, 'currency'):
            return ctry.currency.first()
    except Exception:
        return None
    return None


class Payslip(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('processed', 'Processed'),
        ('paid', 'Paid'),
        ('rejected', 'Rejected'),
        ('Approved', 'Approved'),
    ]

    payroll_run = models.ForeignKey(
        PayrollRun,
        on_delete=models.CASCADE,
        related_name='payslips'
    )

    employee = models.ForeignKey(
        'EmpManagement.emp_master',
        on_delete=models.CASCADE,
        related_name='payslips'
    )

    gross_salary = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    net_salary = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    total_deductions = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    total_additions = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    total_working_days = models.PositiveIntegerField(
        default=0,
        help_text="Total working days in the payroll period"
    )

    days_worked = models.PositiveIntegerField(
        default=0,
        help_text="Number of days the employee worked"
    )

    pro_rata_adjustment = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Pro-rata adjustment"
    )

    arrears = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Arrears amount"
    )

    send_email = models.BooleanField(
        default=False,
        help_text="Send this payslip via email if True"
    )

    payslip_pdf = models.FileField(
        upload_to='payslips/',
        null=True,
        blank=True,
        validators=[FileExtensionValidator(allowed_extensions=['pdf'])],
    )

    confirm_status = models.BooleanField(
        default=False,
        help_text="confirm this payslip if True"
    )

    trial_status = models.BooleanField(
        default=False,
        help_text="confirm this payslip if True"
    )

    rejection_reason = models.TextField(null=True, blank=True)

    currency = models.ForeignKey(
        "Core.crncy_mstr",
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    def save(self, *args, **kwargs):
        if not self.employee_id:   # v1.56.1: a payslip without an employee answered 500 (RelatedObjectDoesNotExist)
            raise ValidationError({'employee': 'Choose the employee.'})
        if not self.currency:   # v1.67.10 (regression): the salary is paid in the company's currency
            self.currency = _payroll_currency()
        if not self.currency and self.employee and self.employee.emp_country_id:
            if hasattr(self.employee.emp_country_id, 'currency'):
                self.currency = self.employee.emp_country_id.currency.first()
        super().save(*args, **kwargs)

    def move_to_next_level(self):

        # -------- REJECT CHECK --------
        if self.approvals.filter(status__iexact='Rejected').exists():
            self.status = 'rejected'   # v1.15.1: the status list value (screens look for 'rejected'); was 'Rejected'
            self.save(update_fields=['status'])
            return

        # -------- CURRENT LEVEL --------
        current_level = self.approvals.filter(
            status__iexact='Approved'
        ).aggregate(
            max_level=Max('level')
        )['max_level'] or 0

        # -------- EMPLOYEE / BRANCH CHECK --------
        if not self.employee or not self.employee.emp_branch_id:
            return

        workflow = PayslipApprovalWorkflow.objects.filter(
            branch__id=self.employee.emp_branch_id.id
        ).first()

        if not workflow:
            return

        # -------- NEXT LEVEL --------
        next_level = workflow.payslip_levels.filter(
            level=current_level + 1
        ).first()

        if next_level:

            if workflow.approval_type == 'reporting_manager':
                approver = payslip_manager(self.employee)
            else:
                approver = next_level.approver

            if not approver:
                return

            # ✅ prevent duplicate approvals
            if not PayslipApproval.objects.filter(
                request=self,
                level=next_level.level
            ).exists():

                approver, step_role = own_payslip_approver(self, approver, next_level.role)
                PayslipApproval.objects.create(
                    request=self,
                    approver=approver,
                    role=step_role,
                    level=next_level.level,
                    status='Pending',
                    employee=self.employee
                )

        else:
            self.status = 'Approved'
            self.save(update_fields=['status'])


def employee_visible_q():
    """v1.107.10 (QA): the payslips an employee may see. A payslip was shown as soon as its own status was Approved – with "No approval"
    for payslips (the default of a new company) that is the moment it is calculated, so employees saw (and downloaded) the trial payroll
    of the setup and every run still being checked. Now: an approved payslip of a run that is approved or paid, or a payslip that is
    paid (runs settled outside the 8 steps keep their history)."""
    from .released import released_q   # v1.107.12: one rule for every screen
    return released_q()


class PayslipApprovalWorkflow(models.Model):

    APPROVAL_TYPE_CHOICES = [
        ('no_approval', 'No Approval'),
        ('reporting_manager', 'Reporting Manager'),
        ('multi_approval', 'Multi Approval'),
    ]

    approval_type = models.CharField(
        max_length=30,
        choices=APPROVAL_TYPE_CHOICES,
        default='no_approval'
    )

    branch = models.ManyToManyField(
        'OrganisationManager.brnch_mstr',
        blank=True
    )


class PayslipCommonWorkflow(models.Model):

    workflow = models.ForeignKey(
        PayslipApprovalWorkflow,
        related_name='payslip_levels',
        on_delete=models.CASCADE,
        null=True
    )

    level = models.PositiveIntegerField()

    approver = models.ForeignKey(
        'UserManagement.CustomUser',
        on_delete=models.SET_NULL,
        null=True
    )

    role = models.CharField(max_length=100)

    class Meta:
        ordering = ['level']

    def __str__(self):
        return f"Level {self.level} - {self.role} ({self.approver})"


class PayslipApproval(models.Model):

    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Approved', 'Approved'),
        ('Rejected', 'Rejected'),
    ]

    request = models.ForeignKey(
        Payslip,
        on_delete=models.CASCADE,
        related_name='approvals'
    )

    employee = models.ForeignKey(
        'EmpManagement.emp_master',
        on_delete=models.CASCADE
    )

    approver = models.ForeignKey(
        'UserManagement.CustomUser',
        on_delete=models.SET_NULL,
        null=True
    )

    role = models.CharField(max_length=100, null=True, blank=True)

    level = models.PositiveIntegerField()

    note = models.TextField(null=True, blank=True)

    rejection_reason = models.TextField(null=True, blank=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='Pending'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.request} - {self.approver} - {self.status}"

    def approve(self, note=None):

        self.status = 'Approved'

        if note:
            self.note = note

        self.save(update_fields=['status', 'note'])

        self.request.move_to_next_level()

    def reject(self, rejection_reason, note=None):

        self.status = 'Rejected'

        if note:
            self.note = note

        self.rejection_reason = rejection_reason

        self.save(update_fields=[
            'status',
            'note',
            'rejection_reason'
        ])

        self.request.status = 'rejected'   # v1.15.1: the status list value (screens look for 'rejected'); was 'Rejected'

        # ✅ FIXED
        self.request.rejection_reason = rejection_reason

        self.request.save(update_fields=[
            'status',
            'rejection_reason'
        ])


def payslip_manager(emp):
    """v1.26.0 – the reporting manager's login, else the login of Reports-to (an employee, e.g. from the bulk upload)."""
    m = getattr(emp, 'emp_reporting_manager', None) if emp else None
    if m is not None:
        return m
    rt = getattr(emp, 'emp_reports_to', None) if emp else None
    u = getattr(rt, 'users', None) if rt else None
    return u if u is not None and u.is_active else None


def own_payslip_approver(payslip, approver, role):
    """v1.18.0: an approver never approves his / her own payslip (the approval check refuses it), so the step stayed pending
    forever and the whole payroll run could not be approved (e.g. the HR manager's own payslip at the HR manager level).
    That step goes to the employee's reporting manager instead (or stays with the company administrator when there is none)."""
    emp = getattr(payslip, 'employee', None)
    if approver is None or emp is None or getattr(emp, 'users_id', None) != getattr(approver, 'pk', None):
        return approver, role
    mgr = getattr(emp, 'emp_reporting_manager', None)
    if mgr is not None and mgr.pk != approver.pk:
        return mgr, f'{role or "Approver"} (own payslip – reporting manager)'[:100]
    try:   # F19: no reporting manager (e.g. the general manager) – branch HR → company HR → another administrator, never himself
        from LeavePolicy.approvers import pick
        other, how = pick(None, emp, exclude_ids=(approver.pk,))
        if other is not None:
            return other, f'{role or "Approver"} (own payslip – {how.replace("_", " ")})'[:100]
    except Exception:   # noqa: BLE001
        pass
    return None, f'{role or "Approver"} (own payslip – company administrator)'[:100]


@receiver(post_save, sender=Payslip)
def create_initial_payslip_approval(sender, instance, created, **kwargs):

    if not created:
        return

    # prevent duplicate initial approval
    if instance.approvals.exists():
        return

    # -------- SAFE BRANCH CHECK --------
    if not instance.employee:
        return

    workflow = PayslipApprovalWorkflow.objects.filter(
        branch__id=instance.employee.emp_branch_id.id
    ).first() if instance.employee.emp_branch_id else None

    # v1.26.0: no approval set-up for the branch (or no branch) = no approval. Before, the payslip got no approval step,
    # stayed "pending" and, once confirmed, was in no list at all (Trial, Approvals and Final pay sheet were empty).
    approval_type = workflow.approval_type if workflow else 'no_approval'

    # -------- NO APPROVAL --------
    if approval_type == 'no_approval':

        PayslipApproval.objects.create(
            request=instance,
            approver=instance.employee.user if hasattr(instance.employee, 'user') else None,
            role="Auto Approval" if workflow else "Auto Approval (no approval set-up for the branch)",
            level=1,
            status='Approved',
            employee=instance.employee
        )

        instance.status = 'Approved'
        instance.save(update_fields=['status'])

        return

    # -------- REPORTING MANAGER --------
    if approval_type == 'reporting_manager':

        manager = payslip_manager(instance.employee)   # v1.26.0: also Reports-to (employee) with a login

        if manager:

            PayslipApproval.objects.create(
                request=instance,
                approver=manager,
                role="Reporting Manager",
                level=1,
                status='Pending',
                employee=instance.employee
            )

        else:
            instance.status = 'Approved'
            instance.save(update_fields=['status'])

        return

    # -------- MULTI APPROVAL --------
    if approval_type == 'multi_approval':

        first_level = PayslipCommonWorkflow.objects.filter(
            workflow=workflow
        ).order_by('level').first()

        # v1.26.0: no level / no person on the first level -> the company administrator approves (was: no step at all and
        # the payslip disappeared once confirmed)
        if not first_level or not first_level.approver:
            PayslipApproval.objects.create(request=instance, approver=None, role='Company administrator (no approver set)',
                                           level=first_level.level if first_level else 1, status='Pending', employee=instance.employee)
            return

        step_approver, step_role = own_payslip_approver(instance, first_level.approver, first_level.role)
        PayslipApproval.objects.create(
            request=instance,
            approver=step_approver,
            role=step_role,
            level=first_level.level,
            status='Pending',
            employee=instance.employee
        )

        return
    
class PayslipComponent(models.Model):
    payslip = models.ForeignKey(Payslip, on_delete=models.CASCADE, related_name='components')
    component = models.ForeignKey(SalaryComponent, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    def __str__(self):
        return f"{self.payslip.employee} - {self.component.name} ({self.amount})"
class PayslipLeave(models.Model):
    payslip = models.ForeignKey(
        "PayrollManagement.Payslip",
        on_delete=models.CASCADE,
        related_name="leave_details"
    )
    leave_type = models.ForeignKey(
        "calendars.leave_type",
        on_delete=models.CASCADE
    )
    days = models.DecimalField(max_digits=5, decimal_places=2)

    class Meta:
        unique_together = ("payslip", "leave_type")

    def __str__(self):
        return f"{self.leave_type} - {self.days} days"
class LoanCommonWorkflow(models.Model):
    level    = models.IntegerField()
    role     = models.CharField(max_length=50, null=True, blank=True)
    approver = models.ForeignKey('UserManagement.CustomUser', null=True, blank=True, on_delete=models.SET_NULL)
    created_at         = models.DateTimeField(auto_now_add=True)
    created_by         = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['level'], name='Loan_common_workflow_levels')
        ]
    def __str__(self):
        return f"Level {self.level} - {self.role or self.approver}"
    
class LoanEmailTemplate(models.Model):
    template_type = models.CharField(max_length=50, choices=[
        ('request_created', 'Request Created'),
        ('request_approved', 'Request Approved'),
        ('request_rejected', 'Request Rejected')
    ])
    subject             = models.CharField(max_length=255)
    body                = models.TextField()
    created_at          = models.DateTimeField(auto_now_add=True)
    created_by          = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')
    branch              = models.ManyToManyField('OrganisationManager.brnch_mstr',blank=True)
    Department          = models.ManyToManyField('OrganisationManager.dept_master',blank=True)
    Category            = models.ManyToManyField('OrganisationManager.ctgry_master',blank=True)
    Designation         = models.ManyToManyField('OrganisationManager.desgntn_master',blank=True)

    def __str__(self):
        return f"{self.template_type} - {self.subject}"
class LoanNotification(models.Model):
    recipient_user = models.ForeignKey('UserManagement.CustomUser', null=True, blank=True, on_delete=models.CASCADE)
    recipient_employee = models.ForeignKey('EmpManagement.emp_master', null=True, blank=True, on_delete=models.CASCADE, related_name='loan_notification')
    message = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)
    deligate_user = models.ForeignKey('UserManagement.CustomUser',null=True,blank=True,on_delete=models.CASCADE,related_name='loan_deligated_notifications')

    def __str__(self):
        if self.recipient_user:
            return f"Notification for {self.recipient_user.emp_code}: {self.message}"
        else:
            return f"Notification for employee: {self.message}"

class LoanType(models.Model):
    loan_type           = models.CharField(max_length=255)  # e.g., Personal, Housing, Car
    max_amount          = models.DecimalField(max_digits=10, decimal_places=2)
    repayment_period    = models.PositiveIntegerField()  # in months
    min_approvals_required        = models.PositiveIntegerField(null=True, blank=True, help_text="Minimum number of approvals required to approve the request")
    created_at          = models.DateTimeField(auto_now_add=True)
    updated_at          = models.DateTimeField(auto_now=True)
    use_common_workflow = models.BooleanField(default=False)
    created_by          = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')
    branch = models.ManyToManyField('OrganisationManager.brnch_mstr',blank=True)


    def __str__(self):
        return f"{self.loan_type}"


def _v1072_pause_dates(obj, start_date=None, resume_date=None):
    """v1.107.2 (QA 4/16) dates of a pause / resume as dates (the screens send text); a resume before the pause start is refused"""
    from datetime import date as _date

    def _d(v):
        if v in (None, ''):
            return None
        if isinstance(v, _date):
            return v
        try:
            return _date.fromisoformat(str(v)[:10])
        except ValueError:
            raise ValidationError(f'{v} is not a date (YYYY-MM-DD).')
    s, r = _d(start_date), _d(resume_date)
    base = s or obj.pause_start_date
    if r is not None and base and r < base:
        raise ValidationError(f'The resume date {r:%d/%m/%Y} is before the pause start {base:%d/%m/%Y}.')
    return s, r


def _v1072_resume(obj, resume_date, reason, active='Approved'):
    """v1.107.2 (QA 4/16) a resume dated in the future keeps the loan / advance paused until then (payroll deducts again from the
    period of the resume date, as the loan plan shows); before, it was active at once and the months still meant to be paused
    were deducted. A resume dated today or earlier makes it active now."""
    from zeo.tz import today as _today
    if obj.status != 'Paused':
        raise ValidationError("Loan is not currently paused.")
    _, r = _v1072_pause_dates(obj, None, resume_date)
    obj.resume_date = r
    obj.resume_reason = reason   # kept on the object for the screen's answer (no column)
    if r is None or r <= _today():
        obj.status = active
    obj.save()

class LoanApplication(models.Model):
    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Approved', 'Approved'),
        ('Rejected', 'Rejected'),
        ('Disbursed', 'Disbursed'),
        ('Rejected', 'Rejected'),
        ('Paused', 'Paused'),
        ('In Progress', 'In Progress'),
        ('Closed', 'Closed'),

    ]

    employee = models.ForeignKey('EmpManagement.emp_master', on_delete=models.CASCADE,related_name="loan")
    document_number = models.CharField(max_length=50, unique=True, null=True, blank=True)
    branch           =  models.ForeignKey('OrganisationManager.brnch_mstr',on_delete=models.SET_NULL, null=True)
    loan_type = models.ForeignKey(LoanType, on_delete=models.CASCADE)
    amount_requested = models.DecimalField(max_digits=10, decimal_places=2)
    repayment_period = models.PositiveIntegerField()  # In months
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending')
    emi_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    disbursement_date = models.DateField(null=True, blank=True)
    remaining_balance = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    applied_on = models.DateTimeField(auto_now_add=True)
    approved_on = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(null=True, blank=True)
    pause_start_date = models.DateField(null=True, blank=True)
    resume_date = models.DateField(null=True, blank=True)
    pause_reason = models.TextField(null=True, blank=True)
    created_by = models.ForeignKey('UserManagement.CustomUser', on_delete=models.CASCADE, null=True, blank=True)

    def clean(self):
        """
        Custom validation to ensure no duplicate active loans of the same type.
        """
        # Check for existing loans of the same type for the same employee
        existing_loans = LoanApplication.objects.filter(
            employee=self.employee,
            loan_type=self.loan_type,
            status__in=['Pending', 'Approved', 'Disbursed', 'Paused', 'In Progress']
        ).exclude(pk=self.pk)  # Exclude the current instance during update

        if existing_loans.exists():
            raise ValidationError(
                f"An active loan of type '{self.loan_type}' already exists for this employee."
            )

    def save(self, *args, **kwargs):
        """Override save to initialize remaining balance and EMI."""
        # v1.62.0 the duplicate check runs when a loan is made or becomes active again (or changes type / employee) – not on every
        # save: a payroll run that updates the balance of an existing loan failed for the whole run when the employee already had
        # two active loans of the same type (imported data, a loan restarted by HR).
        ACTIVE = ('Pending', 'Approved', 'Disbursed', 'Paused', 'In Progress')
        old = LoanApplication.objects.filter(pk=self.pk).values('status', 'loan_type_id', 'employee_id', 'amount_requested', 'repayment_period',
                                                                'emi_amount').first() if self.pk else None   # v1.62.3 (item 107): + amount / months / EMI
        if old is None or (self.status in ACTIVE and (old['status'] not in ACTIVE or old['loan_type_id'] != self.loan_type_id
                                                      or old['employee_id'] != self.employee_id)):
            self.clean()
        if old is not None:
            self._v1623_terms_changed(old, kwargs)   # v1.62.3 (item 107)
        if self.amount_requested and self.repayment_period and not self.emi_amount:
            # v1.106.13 (QA 4/16) half up, as the reschedule (round() is half-even: 1,000.05 over 2 months gave 500.02)
            from decimal import Decimal as _D
            self.emi_amount = (_D(str(self.amount_requested)) / self.repayment_period).quantize(_D('0.01'), rounding='ROUND_HALF_UP')
        if self.remaining_balance is None:
            self.remaining_balance = self.amount_requested
        super().save(*args, **kwargs)

    # v1.62.3 (item 107): the amount or the months of a loan changed (loan request edited). The balance is amount − repaid and the
    # instalment is what is left spread over the months left (months − instalments already deducted); before, the old EMI and the old
    # saved balance stayed, so payroll stopped after the planned months with part of the new amount never deducted (10,000 → 14,000
    # after 3 instalments: 4,000 never deducted, balance shown 7,000). An EMI changed in the same save (top-up / reschedule) is kept.
    # An edit that cannot be consistent (amount below what is repaid, no month left for a balance) is refused.
    def _v1623_terms_changed(self, old, kwargs):
        from decimal import Decimal as _D
        from django.db.models import Sum as _Sum
        from Translations.i18n import tr as _tr
        amount = _D(str(self.amount_requested or 0))
        months = int(self.repayment_period or 0)
        if amount == _D(str(old['amount_requested'] or 0)) and months == int(old['repayment_period'] or 0):
            return
        reps = LoanRepayment.objects.filter(loan_id=self.pk)
        n = reps.count()
        repaid = _D(str(reps.aggregate(t=_Sum('amount_paid'))['t'] or 0))
        left = amount - repaid
        if left < 0:
            raise ValidationError(_tr('The loan amount cannot be less than what is already repaid ({0}).', f'{repaid:,.2f}'))
        months_left = months - n
        if left > 0 and months_left <= 0:
            raise ValidationError(_tr('{0} instalments are already deducted – give more months to repay the balance of {1}.', n, f'{left:,.2f}'))
        emi_given = (self.emi_amount is not None and old['emi_amount'] is not None and
                     _D(str(self.emi_amount)) != _D(str(old['emi_amount']))) or 'emi_amount' in (kwargs.get('update_fields') or ())
        if not emi_given:
            self.emi_amount = (left / months_left).quantize(_D('0.01'), rounding='ROUND_HALF_UP') if months_left > 0 else _D('0.00')
        self.remaining_balance = left
        extra = {'emi_amount', 'remaining_balance'}
        if left == 0 and n and self.status in ('Approved', 'Disbursed', 'In Progress', 'Paused'):
            self.status = 'Closed'   # the new amount is exactly what is already repaid
            extra.add('status')
        uf = kwargs.get('update_fields')
        if uf is not None:
            kwargs['update_fields'] = list(set(uf) | extra)

    
    def pause(self, start_date, reason=None):
        """Pause the loan repayments. v1.107.2 (QA 4/16): a Disbursed / In Progress loan is deducted too – it may be paused as well."""
        if self.status not in ['Approved', 'Disbursed', 'In Progress']:
            raise ValidationError("Only active loans can be paused.")
        s, _ = _v1072_pause_dates(self, start_date, None)
        self.status = 'Paused'
        self.pause_start_date = s
        self.resume_date = None
        self.pause_reason = reason
        self.save()

    def resume(self, resume_date, reason=None):
        """Resume the loan repayments (v1.107.2: a future date keeps the pause until then)."""
        _v1072_resume(self, resume_date, reason)
        def __str__(self):
            return f"{self.employee} - {self.loan_type} - {self.status}"
      
    
    def move_to_next_level(self):
        from .utils import loan_schedule_escalation

        # ---------------- REJECT CHECK ----------------
        if self.approvals.filter(status=LoanApproval.REJECTED).exists():
            self.status = 'Rejected'
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                branch=self.branch,
                title="Request Rejected",
                notification_type="loan",
                message=(f"A LoanRequest {self.loan_type}"
                        f"(Document No: {self.document_number}) has been Rejected."
                        ),
                template_type="request_rejected",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'loan_type': self.loan_type.loan_type,
                    'amount_requested': self.amount_requested,
                    'repayment_period': self.repayment_period,
                    'emi_amount': self.emi_amount,
                    'remaining_balance': self.remaining_balance,
                    'status': self.status,
                    'rejection_reason': self.rejection_reason,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification
            )
            return
        

          # ---------------- GET WORKFLOW ----------------
        workflow = LoanApprovalWorkflow.objects.filter(
            loan_type=self.loan_type,
            branch=self.employee.emp_branch_id
        ).first()

        if not workflow:
            workflow = LoanApprovalWorkflow.objects.filter(
                loan_type=self.loan_type
            ).first()

        if not workflow:
            workflow = LoanApprovalWorkflow(loan_type=self.loan_type, approval_type=__import__('ZeoAdmin.approval_defaults', fromlist=['x']).fallback_kind('Loans'))   # v1.88.0 (#203) no chain: approved as made in a company with no approval by default (else the reporting manager); v1.73.19 (item 5): no set-up – the step made at the start (reporting manager) decides; a 'No approval' set-up was saved here, so every later request of the type was approved by itself
        approval_type = workflow.approval_type
        if self.loan_type.use_common_workflow:   # v1.7.0: the common workflow's levels decide
            approval_type = "multi_approval"

        # ---------------- MINIMUM APPROVAL CHECK ----------------
        approved_count = self.approvals.filter(status=LoanApproval.APPROVED).count()
        min_required = self.loan_type.min_approvals_required

        if min_required and approved_count >= min_required:
            self.status = 'Approved'
            self.approved_on = timezone.now()
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                branch=self.branch,
                title="Request Approved",
                notification_type="loan",
                message=(f"A LoanRequest {self.loan_type}"
                        f"(Document No: {self.document_number}) has been Approved."
                        ),
                template_type="request_approved",
                context={
                    **get_employee_context(self.employee),
                    'loan_type': self.loan_type.loan_type,
                    'document_number': self.document_number,
                    'amount_requested': self.amount_requested,
                    'repayment_period': self.repayment_period,
                    'emi_amount': self.emi_amount,
                    'remaining_balance': self.remaining_balance,
                    'status': self.status,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification
            )
            return
        
        # =========================================================
    # NO APPROVAL
    # =========================================================
        if approval_type == "no_approval":

            self.status = "Approved"
            self.approved_on = timezone.now()
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                branch=self.branch,
                title="Request Approved",
                notification_type="loan",
                message=(f"A LoanRequest {self.loan_type}"
                        f"(Document No: {self.document_number}) has been AutoApproved."
                        ),
                template_type="request_approved",
                context={
                    **get_employee_context(self.employee),
                    "loan_type": self.loan_type.loan_type,
                    "document_number": self.document_number,
                    "amount_requested": self.amount_requested,
                    "repayment_period": self.repayment_period,
                    "emi_amount": self.emi_amount,
                    "remaining_balance": self.remaining_balance,
                    "status": self.status,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification,
            )
            return

        # =========================================================
        # REPORTING MANAGER
        # =========================================================
        if approval_type == "reporting_manager":

            if self.approvals.filter(status=LoanApproval.APPROVED).exists():

                self.status = "Approved"
                self.approved_on = timezone.now()
                self.save()

                send_notification_email(
                    user=self.created_by,
                    employee=self.employee,
                    branch=self.branch,
                    title="Request Approved",
                    notification_type="loan",
                    message=(f"A LoanRequest {self.loan_type}"
                        f"(Document No: {self.document_number}) has been Approved by ReportingManager."
                        ),
                    template_type="request_approved",
                    context={
                        **get_employee_context(self.employee),
                        "loan_type": self.loan_type.loan_type,
                        "document_number": self.document_number,
                        "amount_requested": self.amount_requested,
                        "repayment_period": self.repayment_period,
                        "emi_amount": self.emi_amount,
                        "remaining_balance": self.remaining_balance,
                        "status": self.status,
                    },
                    email_template_model=LoanEmailTemplate,
                    notification_model=LoanNotification,
                )

            return

        # =========================================================
        # MULTI APPROVAL
        # =========================================================

        last_approved = self.approvals.filter(
            status=LoanApproval.APPROVED
        ).order_by("-level").first()

        current_level = (last_approved.level + 1) if last_approved else 1

        if self.approvals.filter(
            level=current_level,
            status=LoanApproval.PENDING
        ).exists():
            return

        # Get next approval level
        if self.loan_type.use_common_workflow:
            next_level = LoanCommonWorkflow.objects.filter(
                level=current_level
            ).first()
        else:
            next_level = workflow.loan_levels.filter(
                level=current_level
            ).first()

        _ap = _zt_step_user(next_level.approver, self.employee) if next_level else None   # v1.73.19 (item 5): never a closed login / nobody
        if next_level and _ap is not None:

            last_approval = self.approvals.order_by("-level", "-id").first()

            note_to_carry = None
            if last_approval and last_approval.note:
                if not last_approval.note.startswith(("Escalated to", "Escalated from")):
                    note_to_carry = last_approval.note

            approval = LoanApproval.objects.create(
                loan_request=self,
                approver=_ap,
                role=next_level.role,
                level=next_level.level,
                status=LoanApproval.PENDING,
                note=note_to_carry,
                employee_id=self.employee.id,
            )

            # Schedule escalation
            loan_schedule_escalation(approval, next_level)

            # Notify next approver
            send_notification_email(
                user=_ap,
                employee=None,
                branch=self.branch,
                title="Loan Approval Required",
                notification_type="loan",
                message=_approver_msg('loan request', self.loan_type, getattr(self, 'employee', None), self.document_number),
                template_type="request_created",
                context={
                    **get_employee_context(self.employee),
                    "loan_type": self.loan_type.loan_type,
                    "document_number": self.document_number,
                    "amount_requested": self.amount_requested,
                    "repayment_period": self.repayment_period,
                    "emi_amount": self.emi_amount,
                    "remaining_balance": self.remaining_balance,
                    "status": self.status,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification,
            )

        else:
            # Final Approval
            self.status = "Approved"
            self.approved_on = timezone.now()
            self.save()

            # Notify employee/request creator
            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                branch=self.branch,
                title="Loan Request Approved",
                notification_type="loan",
                message=(f"A LoanRequest {self.loan_type}"
                        f"(Document No: {self.document_number}) has been FullyApproved."
                        ),
                template_type="request_approved",
                context={
                    **get_employee_context(self.employee),
                    "loan_type": self.loan_type.loan_type,
                    "document_number": self.document_number,
                    "amount_requested": self.amount_requested,
                    "repayment_period": self.repayment_period,
                    "emi_amount": self.emi_amount,
                    "remaining_balance": self.remaining_balance,
                    "status": self.status,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification,
            )                 
            

class LoanRepayment(models.Model):
    loan = models.ForeignKey(LoanApplication, on_delete=models.CASCADE)
    payslip = models.ForeignKey(Payslip, on_delete=models.SET_NULL, null=True, blank=True)  # ADD THIS
    repayment_date = models.DateField(auto_now_add=True,null=True)
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2)
    remaining_balance = models.DecimalField(max_digits=10, decimal_places=2)
    
    def save(self, *args, **kwargs):
        """Ensure repayments don't result in negative balance."""
        if self.remaining_balance < 0:
            self.remaining_balance = 0
        super().save(*args, **kwargs)
    def __str__(self):
        return f"{self.loan} - {self.repayment_date}"

class LoanApprovalWorkflow(models.Model):
    APPROVAL_TYPE_CHOICES = [
        ('no_approval', 'No Approval'),
        ('reporting_manager', 'Reporting Manager'),
        ('multi_approval', 'Multi Approval'),
    ]

    approval_type = models.CharField(
        max_length=30,
        choices=APPROVAL_TYPE_CHOICES,
        default='no_approval'
    )
    loan_type = models.ForeignKey('LoanType', related_name='loan_approval_workflows', on_delete=models.CASCADE, null=True, blank=True)  # Nullable for common workflow
    branch = models.ManyToManyField('OrganisationManager.brnch_mstr', blank=True)




class LoanApprovalLevels(models.Model):
    workflow = models.ForeignKey(LoanApprovalWorkflow,related_name='loan_levels',on_delete=models.CASCADE,null=True)
    level            = models.IntegerField()
    role             = models.CharField(max_length=50, null=True, blank=True)  # Use this for role-based approval like 'CEO' or 'Manager'
    approver         = models.ForeignKey('UserManagement.CustomUser', null=True, blank=True, on_delete=models.SET_NULL)  # Use this for user-based approval
    escalate_to = models.ForeignKey('UserManagement.CustomUser',on_delete=models.SET_NULL,null=True, blank=True,related_name='loan_escalated_levels')
    escalate_after_days = models.PositiveIntegerField(default=0, help_text="Escalate after X days if pending")
    escalate_after_hours = models.PositiveIntegerField(default=0, help_text="Escalate after X hours if pending")
    escalate_after_minutes = models.PositiveIntegerField(default=0, help_text="Escalate after X minutes if pending")
    def get_escalation_timedelta(self):
        """Returns the total time delta for escalation."""
        from datetime import timedelta
        total_minutes = (self.escalate_after_days * 24 * 60) + (self.escalate_after_hours * 60) + self.escalate_after_minutes
        return timedelta(minutes=total_minutes)

    class Meta:
        unique_together = ('workflow','level')
        permissions = (
                    ("add_loan_escalation", "Can add Escalation"),
                    ("view_loan_escalation", "Can view Escalation"),
                    ("change_loan_escalation", "Can change Escalation"),
                    ("export_loan_escalation", "Can export Escalation"),
                    ("delete_loan_escalation", "Can delete Escalation"),
            )
class LoanApproval(models.Model):
    PENDING = 'Pending'
    APPROVED = 'Approved'
    REJECTED = 'Rejected'
    ESCALATED = 'Escalated'

    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (APPROVED, 'Approved'),
        (REJECTED, 'Rejected'),
        (ESCALATED, 'Escalated'),
    ]
    loan_request         = models.ForeignKey(LoanApplication, related_name='approvals', on_delete=models.CASCADE,null=True, blank=True)
    approver             = models.ForeignKey('UserManagement.CustomUser', on_delete=models.CASCADE)
    role                 = models.CharField(max_length=50, null=True, blank=True)
    level                = models.IntegerField(default=1)
    status               = models.CharField(max_length=20, choices=STATUS_CHOICES,default=PENDING)
    note                 = models.TextField(null=True, blank=True)
    deligate_to         = models.ForeignKey('UserManagement.CustomUser',on_delete=models.SET_NULL,null=True,blank=True,related_name='loan_deligations_received')
    is_deligate         = models.BooleanField(default=False)
    deligate_response = models.TextField(null=True, blank=True)
    escalated = models.BooleanField(default=False)
    escalated_at = models.DateTimeField(null=True, blank=True)
    is_escalation = models.BooleanField(default=False)
    rejection_reason     = models.TextField(null=True, blank=True)
    created_at           = models.DateField(auto_now_add=True)
    updated_at           = models.DateField(auto_now=True)
    employee_id          = models.IntegerField(null=True, blank=True)

    def approve(self, note=None):
        self.status = self.APPROVED
        if note:
            self.note = note
        self.save()
        if self.loan_request:
            self.loan_request.move_to_next_level()
        

    def reject(self, rejection_reason, note=None):
        if rejection_reason:
            self.rejection_reason = rejection_reason
        self.status = self.REJECTED
        if note:
            self.note = note
        self.save()
        if self.loan_request:
            self.loan_request.status = 'Rejected'
            # v1.107.15 (retest): the reason went only to the approval row – the loan itself (Loans desk, the employee's
            # My loans, the loan's own page) showed "Rejected" with an empty reason, unlike advances and air tickets
            reason = (rejection_reason or note or '').strip()
            if reason:
                self.loan_request.rejection_reason = reason
            self.loan_request.save()
        send_notification_email(
        user=self.loan_request.created_by,
        employee=self.loan_request.employee,
        branch=self.loan_request.branch,   # v1.62.0 LoanApproval has no branch: rejecting a loan failed with an error 500
        title="Request Rejected",
        notification_type="loan",
        message=(f"A LoanRequest {self.loan_request.loan_type}"
                f"(Document No: {self.loan_request.document_number}) has been Rejected."),
        template_type="request_rejected",
        context={
            **get_employee_context(self.loan_request.employee),
            'loan_type': self.loan_request.loan_type.loan_type,
            'document_number': self.loan_request.document_number,
            'amount_requested': self.loan_request.amount_requested,
            'repayment_period': self.loan_request.repayment_period,
            'emi_amount': self.loan_request.emi_amount,
            'remaining_balance': self.loan_request.remaining_balance,
            'status': self.loan_request.status,
            'rejection_reason': self.rejection_reason,
            
        },
        email_template_model=LoanEmailTemplate,
        notification_model=LoanNotification
    )
    
        
@receiver(post_save, sender=LoanApplication)
def create_initial_loan_approval(sender, instance, created, **kwargs):

    if not created:
        return
    
    with transaction.atomic():

        # ---------------- GET WORKFLOW ----------------
        if instance.loan_type.use_common_workflow:
            first_level = LoanCommonWorkflow.objects.order_by("level").first()
            workflow = None
        else:
            workflow = LoanApprovalWorkflow.objects.filter(
                loan_type=instance.loan_type,
                branch=instance.employee.emp_branch_id
            ).first()

            # Same as GeneralRequest
            if not workflow:
                workflow = LoanApprovalWorkflow.objects.create(
                    loan_type=instance.loan_type,
                    approval_type="no_approval"
                )

            first_level = workflow.loan_levels.order_by("level").first()

        # Same as GeneralRequest
        if workflow and not first_level:
            first_level = LoanApprovalLevels.objects.create(
                workflow=workflow,
                level=1,
                role="Auto Level",
                approver=None
            )

        # v1.7.0: loan types on the common workflow go through its levels (they were auto-approved)
        approval_type = workflow.approval_type if workflow else ("multi_approval" if first_level else "no_approval")

        # =========================================================
        # NO APPROVAL
        # =========================================================

        if approval_type == "no_approval":

            approver = getattr(instance.employee, "users", None) or instance.created_by

            if not approver:
                raise ValidationError("Employee does not have a system user assigned.")

            LoanApproval.objects.create(
                loan_request=instance,
                approver=approver,
                role="Auto Approval",
                level=1,
                status=LoanApproval.APPROVED,
                employee_id=instance.employee.id
            )

            instance.status = "Approved"
            instance.save(update_fields=["status"])

            send_notification_email(
                user=approver,
                employee=instance.employee,
                branch=instance.employee.emp_branch_id,
                title="Request Approved",
                notification_type="loan",
                message=(f"A LoanRequest {instance.loan_type}"
                        f"(Document No: {instance.document_number}) has been AutoApproved."
                        ),
                template_type="request_approved",
                context={
                    **get_employee_context(instance.employee),
                    "loan_type": instance.loan_type.loan_type,
                    "document_number": instance.document_number,
                    "amount_requested": instance.amount_requested,
                    "repayment_period": instance.repayment_period,
                    "emi_amount": instance.emi_amount,
                    "remaining_balance": instance.remaining_balance,
                    "status": instance.status,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification,
            )

            return

        # =========================================================
        # REPORTING MANAGER
        # =========================================================

        if approval_type == "reporting_manager":

            manager = _zt_step_user(getattr(instance.employee, "emp_reporting_manager", None), instance.employee)   # v1.73.19 (item 5): a closed login / the employee himself → HR

            if not manager:
                raise ValidationError("Employee has no reporting manager.")

            LoanApproval.objects.create(
                loan_request=instance,
                approver=manager,
                role="Reporting Manager",
                level=1,
                status=LoanApproval.PENDING,
                employee_id=instance.employee.id
            )

            send_notification_email(
                user=manager,
                employee=instance.employee,
                branch=instance.employee.emp_branch_id,
                title="Request Created",
                notification_type="loan",
                message=_approver_msg('loan request', instance.loan_type, getattr(instance, 'employee', None), instance.document_number),
                template_type="request_created",
                context={
                    **get_employee_context(instance.employee),
                    "loan_type": instance.loan_type.loan_type,
                    "document_number": instance.document_number,
                    "amount_requested": instance.amount_requested,
                    "repayment_period": instance.repayment_period,
                    "emi_amount": instance.emi_amount,
                    "remaining_balance": instance.remaining_balance,
                    "status": instance.status,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification,
            )

            return

        # =========================================================
        # MULTI APPROVAL
        # =========================================================

        if approval_type == "multi_approval":

            if first_level and _zt_fl(first_level, instance.employee):

                _first = LoanApproval.objects.create(
                    loan_request=instance,
                    approver=_zt_fl(first_level, instance.employee),
                    role=first_level.role,
                    level=first_level.level,
                    status=LoanApproval.PENDING,
                    employee_id=instance.employee.id
                )
                # v1.106.10: the escalation of level 1 was never scheduled (only of level 2 and up)
                from .utils import loan_schedule_escalation
                transaction.on_commit(lambda: loan_schedule_escalation(_first, first_level))

                send_notification_email(
                    user=_zt_fl(first_level, instance.employee),
                    employee=instance.employee,
                    branch=instance.employee.emp_branch_id,
                    title="Request Created",
                    notification_type="loan",
                    message=_approver_msg('loan request', instance.loan_type, getattr(instance, 'employee', None), instance.document_number),
                    template_type="request_created",
                    context={
                        **get_employee_context(instance.employee),
                        "loan_type": instance.loan_type.loan_type,
                        "document_number": instance.document_number,
                        "amount_requested": instance.amount_requested,
                        "repayment_period": instance.repayment_period,
                        "emi_amount": instance.emi_amount,
                        "remaining_balance": instance.remaining_balance,
                        "status": instance.status,
                    },
                    email_template_model=LoanEmailTemplate,
                    notification_model=LoanNotification,
                )

            return
    
class AdvanceSalaryEmailTemplate(models.Model):
    template_type = models.CharField(max_length=50, choices=[
        ('request_created', 'Request Created'),
        ('request_approved', 'Request Approved'),
        ('request_rejected', 'Request Rejected')
    ])
    subject             = models.CharField(max_length=255)
    body                = models.TextField()
    created_at          = models.DateTimeField(auto_now_add=True)
    created_by          = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')
    branch              = models.ManyToManyField('OrganisationManager.brnch_mstr',blank=True)
    Department          = models.ManyToManyField('OrganisationManager.dept_master',blank=True)
    Category            = models.ManyToManyField('OrganisationManager.ctgry_master',blank=True)
    Designation         = models.ManyToManyField('OrganisationManager.desgntn_master',blank=True)

    def __str__(self):
        return f"{self.template_type} - {self.subject}"
class AdvanceSalaryNotification(models.Model):
    recipient_user = models.ForeignKey('UserManagement.CustomUser', null=True, blank=True, on_delete=models.CASCADE)
    recipient_employee = models.ForeignKey('EmpManagement.emp_master', null=True, blank=True, on_delete=models.CASCADE, related_name='advance_salary_notification')
    message = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)
    deligate_user = models.ForeignKey('UserManagement.CustomUser',null=True,blank=True,on_delete=models.CASCADE,related_name='advsalary_deligated_notifications')
    def __str__(self):
        if self.recipient_user:
            return f"Notification for {self.recipient_user.emp_code}: {self.message}"
        else:
            return f"Notification for employee: {self.message}"
           
class AdvanceSalaryRequest(models.Model):
    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Approved', 'Approved'),
        ('Rejected', 'Rejected'),
        ('Cancelled', 'Cancelled'),
        ('Deducted', 'Deducted'),
        ('Paused', 'Paused'),
        
    ]

    employee = models.ForeignKey('EmpManagement.emp_master', on_delete=models.CASCADE, related_name='advance_salary_requests')
    document_number = models.CharField(max_length=50, unique=True, null=True, blank=True)
    branch           =  models.ForeignKey('OrganisationManager.brnch_mstr',on_delete=models.SET_NULL, null=True)
    requested_amount = models.DecimalField(max_digits=10, decimal_places=2)
    reason = models.TextField(blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending')
    remarks = models.TextField(blank=True, null=True)
    pause_start_date = models.DateField(null=True, blank=True)
    resume_date = models.DateField(null=True, blank=True)
    pause_reason = models.TextField(null=True, blank=True)
    # v1.107.10 (G5): the day the employee asked – an advance keyed in later is still deducted from the pay period of this day
    requested_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey('UserManagement.CustomUser', on_delete=models.CASCADE, null=True, blank=True)


    def __str__(self):
        return f"{self.employee} - {self.requested_amount} - {self.status}"
    
    def move_to_next_level(self):
        from .utils import schedule_escalation

        # ❌ If rejected → stop
        if self.approvals.filter(status='Rejected').exists():
            self.status = 'Rejected'
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                branch=self.branch,
                title="Request Rejected",
                notification_type="request",
                message=f"Your AdvanceSalaryRequest {self.document_number} has been Rejected.",
                template_type="request_rejected",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'requested_amount': self.requested_amount,
                    'reason': self.reason,
                    'remarks': self.remarks,
                },
                email_template_model=AdvanceSalaryEmailTemplate,
                notification_model=AdvanceSalaryNotification
            )
            return

        # ---------------- MINIMUM APPROVAL CHECK ----------------
        approved_count = self.approvals.filter(status='Approved').count()
        min_required = getattr(self, 'min_approvals_required', None)

        if min_required and approved_count >= min_required:
            self.status = 'Approved'
            self.approval_date = timezone.now()
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                message=f"Your AdvanceSalaryRequest {self.document_number} has been Approved.",
                template_type="request_approved",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'requested_amount': self.requested_amount,
                    'reason': self.reason,
                    'remarks': self.remarks,
                },
                email_template_model=AdvanceSalaryEmailTemplate,
                notification_model=AdvanceSalaryNotification
            )
            return

        # ---------------- CURRENT LEVEL ----------------
        last_approved = self.approvals.filter(
            status='Approved'
        ).order_by('-level').first()

        current_level = last_approved.level if last_approved else 0

        # ---------------- WORKFLOW ----------------
        workflow = AdvanceApprovalWorkflow.objects.filter(
            branch=self.employee.emp_branch_id
        ).first()

        if not workflow:
            return

        # ---------------- NEXT LEVEL ----------------
        next_level = workflow.advance_levels.filter(
            level=current_level + 1
        ).first()

        if next_level:

            # same logic
            if workflow.approval_type == 'reporting_manager':
                approver = _zt_step_user(self.employee.emp_reporting_manager, self.employee)
            else:
                approver = _zt_fl(next_level, self.employee)   # v1.73.19 (item 5)

            if not approver:
                raise ValidationError(f"No approver configured for level {next_level.level}")

            last_approval = self.approvals.order_by('-level', '-id').first()

            note_to_carry = None
            if last_approval and last_approval.note:
                if not (
                    last_approval.note.startswith("Escalated to") or
                    last_approval.note.startswith("Escalated from")
                ):
                    note_to_carry = last_approval.note

            # ---------------- PREVENT DUPLICATE LEVEL ----------------
            if not AdvanceSalaryApproval.objects.filter(
                request=self,
                level=next_level.level,
                status__in=['Pending', 'Approved', 'Escalated']
            ).exists():

                new_approval = AdvanceSalaryApproval.objects.create(
                    request=self,
                    approver=approver,
                    role=next_level.role,
                    level=next_level.level,
                    status='Pending',
                    employee=self.employee,
                    note=note_to_carry
                )

                # ---------------- ESCALATION (FIXED) ----------------
                if (
                    hasattr(next_level, "get_escalation_timedelta")
                    and next_level.get_escalation_timedelta()
                    and next_level.get_escalation_timedelta().total_seconds() > 0
                    and not getattr(new_approval, "escalated", False)
                ):
                    # v1.7.0: the function takes (approval, level_rule); 'level=' raised TypeError at level 2
                    schedule_escalation(new_approval, next_level)

                # ---------------- NOTIFICATION ----------------
                send_notification_email(
                    user=approver,
                    employee=None,
                    message=_approver_msg('salary advance request', None, getattr(self, 'employee', None), self.document_number),
                    template_type="request_created",
                    context={
                        **get_employee_context(self.employee),
                        'document_number': self.document_number,
                        'requested_amount': self.requested_amount,
                        'reason': self.reason,
                        'remarks': self.remarks,
                    },
                    email_template_model=AdvanceSalaryEmailTemplate,
                    notification_model=AdvanceSalaryNotification
                )

        else:
            # ---------------- FINAL APPROVAL ----------------
            self.status = 'Approved'
            self.approval_date = timezone.now()
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                message=f"Your AdvanceSalaryRequest {self.document_number} has been Approved.",
                template_type="request_approved",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'requested_amount': self.requested_amount,
                    'reason': self.reason,
                    'remarks': self.remarks,
                },
                email_template_model=AdvanceSalaryEmailTemplate,
                notification_model=AdvanceSalaryNotification
            )
            return
    def pause(self, start_date, reason=None):
        """Pause the advance deduction."""
        if self.status not in ['Approved']:
            raise ValidationError("Only active advance salary request can be paused.")
        s, _ = _v1072_pause_dates(self, start_date, None)
        self.status = 'Paused'
        self.pause_start_date = s
        self.resume_date = None
        self.pause_reason = reason
        self.save()

    def resume(self, resume_date, reason=None):
        """Resume the advance deduction (v1.107.2: a future date keeps the pause until then)."""
        _v1072_resume(self, resume_date, reason)
        def __str__(self):
            return f"{self.employee} - {self.loan_type} - {self.status}"

class AdvanceApprovalWorkflow(models.Model):
    APPROVAL_TYPE_CHOICES = [
        ('no_approval', 'No Approval'),
        ('reporting_manager', 'Reporting Manager'),
        ('multi_approval', 'Multi Approval'),
    ]

    approval_type = models.CharField(
        max_length=30,
        choices=APPROVAL_TYPE_CHOICES,
        default='no_approval'
    )
    branch = models.ManyToManyField('OrganisationManager.brnch_mstr', blank=True)
    


class AdvanceCommonWorkflow(models.Model):
    workflow = models.ForeignKey(AdvanceApprovalWorkflow, related_name='advance_levels', on_delete=models.CASCADE, null=True)
    level = models.PositiveIntegerField()
    approver = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True)
    role = models.CharField(max_length=100,blank=True,null=True)
    escalate_to = models.ForeignKey('UserManagement.CustomUser',on_delete=models.SET_NULL,null=True, blank=True,related_name='adv_salary_escalated_levels')
    escalate_after_days = models.PositiveIntegerField(default=0, help_text="Escalate after X days if pending")
    escalate_after_hours = models.PositiveIntegerField(default=0, help_text="Escalate after X hours if pending")
    escalate_after_minutes = models.PositiveIntegerField(default=0, help_text="Escalate after X minutes if pending")
    class Meta:
        ordering = ['level']
        permissions = (
                ("add_advsalary_escalation", "Can add Escalation"),
                ("view_advsalary_escalation", "Can view Escalation"),
                ("change_advsalary_escalation", "Can change Escalation"),
                ("export_advsalary_escalation", "Can export Escalation"),
                ("delete_advsalary_escalation", "Can delete Escalation"),
        )
    def get_escalation_timedelta(self):
        """Returns the total time delta for escalation."""
        from datetime import timedelta
        total_minutes = (self.escalate_after_days * 24 * 60) + (self.escalate_after_hours * 60) + self.escalate_after_minutes
        return timedelta(minutes=total_minutes)

        

    def __str__(self):
        return f"Level {self.level} - {self.role} ({self.approver})"
class AdvanceSalaryApproval(models.Model):
    
    PENDING = 'Pending'
    APPROVED = 'Approved'
    REJECTED = 'Rejected'
    ESCALATED = 'Escalated'

    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (APPROVED, 'Approved'),
        (REJECTED, 'Rejected'),
        (ESCALATED, 'Escalated'),
    ]

    request = models.ForeignKey(AdvanceSalaryRequest, on_delete=models.CASCADE, related_name='approvals')
    employee = models.ForeignKey('EmpManagement.emp_master', on_delete=models.CASCADE)
    approver = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True)
    role = models.CharField(max_length=100, null=True, blank=True)
    level = models.PositiveIntegerField()
    note = models.TextField(null=True, blank=True)
    deligate_to     = models.ForeignKey('UserManagement.CustomUser',on_delete=models.SET_NULL,null=True,blank=True,related_name='advsalary_deligations_received')
    is_deligate     = models.BooleanField(default=False)
    deligate_response = models.TextField(null=True, blank=True)
    escalated = models.BooleanField(default=False)
    escalated_at = models.DateTimeField(null=True, blank=True)
    is_escalation = models.BooleanField(default=False)
    rejection_reason     = models.TextField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by      = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')
    updated_at      = models.DateField(auto_now=True)

    def __str__(self):
        return f"{self.request} - {self.approver} - {self.status}"

    def approve(self, note=None):
        self.status = 'Approved'
        if note:
            self.note = note
        self.save()
        self.request.move_to_next_level()

    def reject(self, rejection_reason, note=None):
        self.status = 'Rejected'
        if note:
            self.note = note
        self.save()
        self.request.status = 'Rejected'
        self.request.remarks = rejection_reason
        self.request.save()
        send_notification_email(
        user=self.request.created_by,
        employee=self.request.employee,
        message=f"Your AdvanceSalaryRequest {self.request.document_number} has been Rejected.",
        template_type="request_rejected",
        context={
            **get_employee_context(self.request.employee),
            'document_number': self.request.document_number,
            'requested_amount': self.request.requested_amount,
            'reason': self.request.reason,
            'remarks': self.request.remarks,
            'rejection_reason':self.rejection_reason,
            
        },
        email_template_model=AdvanceSalaryEmailTemplate,
        notification_model=AdvanceSalaryNotification
    )
@receiver(post_save, sender=AdvanceSalaryRequest)
def create_initial_advance_approval(sender, instance, created, **kwargs):
    if not created:
        return

    # ✅ FIX 1: correct branch filtering + stable selection
    workflow = AdvanceApprovalWorkflow.objects.filter(
        branch=instance.employee.emp_branch_id
    ).order_by('-id').first()

    if not workflow:
        return

    approval_type = workflow.approval_type

    # ---------------- NO APPROVAL ----------------
    if approval_type == 'no_approval':
        approver = instance.created_by or getattr(instance.employee, 'users', None)

        if not approver:
            raise ValidationError("Employee has no system user.")

        AdvanceSalaryApproval.objects.create(
            request=instance,
            approver=approver,
            role="Auto Approval",
            level=1,
            status=AdvanceSalaryApproval.APPROVED,
            employee=instance.employee
        )

        instance.status = "Approved"
        instance.save(update_fields=['status'])

        send_notification_email(
            user=approver,
            employee=instance.employee,
            message=f"Your AdvanceSalaryRequest {instance.document_number} has been AutoApproved.",
            template_type="request_approved",
            context={
                **get_employee_context(instance.employee),
                'document_number': instance.document_number,
                'requested_amount': instance.requested_amount,
                'reason': instance.reason,
                'status': instance.status,
            },
            email_template_model=AdvanceSalaryEmailTemplate,
            notification_model=AdvanceSalaryNotification
        )
        return

    # ---------------- REPORTING MANAGER ----------------
    if approval_type == 'reporting_manager':
        manager = _zt_step_user(instance.employee.emp_reporting_manager, instance.employee)   # v1.73.19 (item 5): a closed login / the employee himself → HR

        if not manager:
            raise ValidationError("Employee has no reporting manager.")

        AdvanceSalaryApproval.objects.create(
            request=instance,
            approver=manager,
            role="Reporting Manager",
            level=1,
            status=AdvanceSalaryApproval.PENDING,
            employee=instance.employee
        )

        send_notification_email(
            user=manager,
            employee=None,
            message=_approver_msg('salary advance request', None, getattr(instance, 'employee', None), instance.document_number),
            template_type="request_created",
            context={
                **get_employee_context(instance.employee),
                'document_number': instance.document_number,
                'requested_amount': instance.requested_amount,
                'reason': instance.reason,
            },
            email_template_model=AdvanceSalaryEmailTemplate,
            notification_model=AdvanceSalaryNotification
        )
        return

    # ---------------- MULTI APPROVAL ----------------
    if approval_type == 'multi_approval':

        first_level = workflow.advance_levels.order_by('level').first()

        if not first_level:
            return

        # ✅ FIX 2: approver safety
        if not _zt_fl(first_level, instance.employee):
            raise ValidationError(f"No approver configured for level {first_level.level}")

        _first = AdvanceSalaryApproval.objects.create(
            request=instance,
            approver=_zt_fl(first_level, instance.employee),
            role=first_level.role,
            level=first_level.level,
            status=AdvanceSalaryApproval.PENDING,
            employee=instance.employee
        )
        # v1.106.10: the escalation of level 1 was never scheduled (only of level 2 and up)
        from .utils import schedule_escalation as _adv_sched
        transaction.on_commit(lambda: _adv_sched(_first, first_level))

        send_notification_email(
            user=_zt_fl(first_level, instance.employee),
            employee=None,
            message=_approver_msg('salary advance request', None, getattr(instance, 'employee', None), instance.document_number),
            template_type="request_created",
            context={
                **get_employee_context(instance.employee),
                'document_number': instance.document_number,
                'requested_amount': instance.requested_amount,
                'reason': instance.reason,
            },
            email_template_model=AdvanceSalaryEmailTemplate,
            notification_model=AdvanceSalaryNotification
        )
        return
    
class AirTicketPolicy(models.Model):
    ALLOWANCE_TYPE_CHOICES = [
        ('CASH', 'Cash'),
        ('TICKET', 'Ticket'),
        ('BOTH', 'Both'),
    ]
    TRAVEL_CLASS_CHOICES = [
        ('ECONOMY', 'Economy'),
        ('BUSINESS', 'Business'),
        ('FIRST', 'First Class'),
    ]
    name = models.CharField(max_length=100)
    allowed_in_probation = models.BooleanField(default=False)
    frequency_years = models.PositiveIntegerField(default=1)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    allowance_type = models.CharField(max_length=10, choices=ALLOWANCE_TYPE_CHOICES, default='TICKET')
    country =models.ForeignKey('Core.cntry_mstr',on_delete=models.CASCADE, related_name='air_ticket_country')
    eligible_departments = models.ManyToManyField('OrganisationManager.dept_master', blank=True)
    eligible_designations = models.ManyToManyField('OrganisationManager.desgntn_master', blank=True)
    eligible_categories = models.ManyToManyField('OrganisationManager.ctgry_master', blank=True)
    branch = models.ManyToManyField('OrganisationManager.brnch_mstr',blank=True)
    travel_class = models.CharField(max_length=20, choices=TRAVEL_CLASS_CHOICES, default='ECONOMY')
    is_active = models.BooleanField(default=True)
    def clean(self):
        if self.amount <= 0:
            raise ValidationError("Amount must be positive.")
        if AirTicketPolicy.objects.filter(
            country=self.country,
            eligible_departments__in=self.eligible_departments.all(),
            eligible_categories__in=self.eligible_categories.all(),
            is_active=True
        ).exclude(pk=self.pk).exists():
            raise ValidationError("An active policy already exists for this country, department, and category combination.")

    def __str__(self):
        return f"{self.name} – {self.get_allowance_type_display()}"
class AirTicketRule(models.Model):
    RULE_TYPE_CHOICES = [
        ('ONE_WAY', 'One Way Ticket'),
        ('TWO_WAY', 'Two Way Ticket'),
        ('ENCASHMENT', 'Encashment'),
    ]

    policy = models.ForeignKey(AirTicketPolicy, on_delete=models.CASCADE, related_name='rules')
    rule_type = models.CharField(max_length=20, choices=RULE_TYPE_CHOICES)
    required_service_years = models.PositiveIntegerField(help_text='Minimum years of service for this rule')

    apply_in_next_payroll = models.BooleanField(default=False, help_text='For encashment: Apply in next payroll?')
    remarks = models.TextField(blank=True)

    def __str__(self):
        return f"{self.get_rule_type_display()} after {self.required_service_years} year(s)"

class AirTicketAllocation(models.Model):
    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    ]
    employee = models.ForeignKey('EmpManagement.emp_master', on_delete=models.CASCADE, related_name='air_ticket_allocations')
    policy = models.ForeignKey(AirTicketPolicy, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    remaining_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    allocated_date = models.DateField(auto_now_add=True)
    expiry_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    allocated_by = models.ForeignKey('EmpManagement.emp_master', on_delete=models.SET_NULL, null=True, blank=True, related_name='allocated_tickets')
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.employee} - {self.amount} ({self.status})"

    def save(self, *args, **kwargs):
        # v1.107.2 (G6): an allocation entered by HR (screen or import) started with nothing left – the employee's ticket request was
        # refused "Nothing is left on this air ticket allocation". A new allocation starts with its whole amount left.
        if self._state.adding and not self.remaining_amount and self.amount:
            self.remaining_amount = self.amount
        super().save(*args, **kwargs)
    
class AirticketNotification(models.Model):
    recipient_user     = models.ForeignKey('UserManagement.CustomUser', null=True, blank=True,on_delete=models.CASCADE)
    recipient_employee = models.ForeignKey('EmpManagement.emp_master', null=True, blank=True, on_delete=models.CASCADE)
    message            = models.CharField(max_length=255)
    created_at         = models.DateTimeField(auto_now_add=True)
    is_read            = models.BooleanField(default=False)
    deligate_user      = models.ForeignKey('UserManagement.CustomUser',null=True,blank=True,on_delete=models.CASCADE,related_name='airticket_deligated_notifications')
    is_deligate        = models.BooleanField(default=False)

    def __str__(self):
        if self.recipient_user:
            return f"Notification for {self.recipient_user.username}: {self.message}"
        else:
            return f"Notification for employee: {self.message}"

class AirticketEmailTemplate(models.Model):
    template_type = models.CharField(max_length=50, choices=[
        ('request_created', 'Request Created'),
        ('request_approved', 'Request Approved'),
        ('request_rejected', 'Request Rejected')
    ])
    subject             = models.CharField(max_length=255)
    body                = models.TextField()
    created_at          = models.DateTimeField(auto_now_add=True)
    created_by          = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')
    branch              = models.ManyToManyField('OrganisationManager.brnch_mstr',blank=True)
    Department          = models.ManyToManyField('OrganisationManager.dept_master',blank=True)
    Category            = models.ManyToManyField('OrganisationManager.ctgry_master',blank=True)
    Designation         = models.ManyToManyField('OrganisationManager.desgntn_master',blank=True)

    def __str__(self):
        return f"{self.template_type} - {self.subject}"


class AirTicketRequest(models.Model):
    REQUEST_STATUS = [
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
        ('PROCESSED', 'Processed'),
    ]
    REQUEST_TYPE = [
        ('TICKET', 'Ticket'),
        ('ENCASHMENT', 'Encashment'),
    ]
    document_number = models.CharField(max_length=50, unique=True, null=True, blank=True)
    branch           =  models.ForeignKey('OrganisationManager.brnch_mstr',on_delete=models.SET_NULL, null=True)
    employee = models.ForeignKey('EmpManagement.emp_master', on_delete=models.CASCADE,related_name='airticket_requests')
    allocation = models.ForeignKey(AirTicketAllocation, on_delete=models.CASCADE)
    request_type = models.CharField(max_length=20, choices=REQUEST_TYPE, default='TICKET')
    request_date = models.DateField()
    departure_date = models.DateField(null=True, blank=True)
    return_date = models.DateField(null=True, blank=True)
    origin = models.CharField(max_length=100, blank=True)
    destination = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=20, choices=REQUEST_STATUS, default='PENDING')
    notes = models.TextField(blank=True)
    approved_by = models.ForeignKey('EmpManagement.emp_master', on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_tickets')
    approved_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by      = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')



    def __str__(self):
        return f"{self.employee} - {self.get_request_type_display()} ({self.get_status_display()})"
    def move_to_next_level(self):
        from django.utils import timezone
        from .utils import airticket_schedule_escalation

        # =========================================================
        # REJECT CHECK
        # =========================================================
        if self.approvals.filter(status=AirticketApproval.REJECTED).exists():
            self.status = 'REJECTED'
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                message=(f"Your AirticketRequest {self.request_type}"
                     f"(Document No: {self.document_number}) has been Rejected."
                    ),
                template_type="request_rejected",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'request_type': self.request_type,
                    'notes': self.notes,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification
            )
            return

        # =========================================================
        # WORKFLOW
        # =========================================================
        workflow = AirticketApprovalWorkflow.objects.filter(
            branch__id=self.branch.id
        ).first()

        if not workflow:
            return

        approval_type = workflow.approval_type

        # =========================================================
        # 1. NO APPROVAL FLOW
        # =========================================================
        if approval_type == 'no_approval':
            self.status = 'APPROVED'
            self.approved_date = timezone.now()
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                message=(f"Your AirticketRequest {self.request_type}"
                     f"(Document No: {self.document_number}) has been AutoApproved."
                    ),
                template_type="request_approved",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'request_type': self.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification
            )
            return

        # =========================================================
        # 2. REPORTING MANAGER FLOW
        # =========================================================
        if approval_type == 'reporting_manager':

            reporting_manager = None
            if self.employee and self.employee.emp_reporting_manager:
                reporting_manager = self.employee.emp_reporting_manager

            # if no manager, auto approve
            if not reporting_manager:
                self.status = 'APPROVED'
                self.approved_date = timezone.now()
                self.save()

                send_notification_email(
                    user=self.created_by,
                    employee=self.employee,
                    message=(f"Your AirticketRequest {self.request_type}"
                     f"(Document No: {self.document_number}) has been Approved By ReportingManager."
                    ),
                    template_type="request_approved",
                    context={
                        **get_employee_context(self.employee),
                        'document_number': self.document_number,
                        'request_type': self.request_type,
                    },
                    email_template_model=AirticketEmailTemplate,
                    notification_model=AirticketNotification
                )
                return

            # manager already approved -> this is the final approval (it used to create a new
            # pending approval for the manager every time, so the request never got approved)
            if self.approvals.filter(status=AirticketApproval.APPROVED).exists():
                self.status = 'APPROVED'
                self.approved_date = timezone.now()
                self.save()
                send_notification_email(
                    user=self.created_by,
                    employee=self.employee,
                    message=(f"Your AirticketRequest {self.request_type}"
                     f"(Document No: {self.document_number}) has been Approved By ReportingManager."
                    ),
                    template_type="request_approved",
                    context={
                        **get_employee_context(self.employee),
                        'document_number': self.document_number,
                        'request_type': self.request_type,
                    },
                    email_template_model=AirticketEmailTemplate,
                    notification_model=AirticketNotification
                )
                return
            if self.approvals.filter(status=AirticketApproval.PENDING).exists():
                return

            # create approval for manager
            new_approval = AirticketApproval.objects.create(
                request=self,
                approver=reporting_manager,
                role="Reporting Manager",
                level=1,
                status=AirticketApproval.PENDING,
                employee=self.employee
            )

            airticket_schedule_escalation(new_approval, None)

            send_notification_email(
                user=reporting_manager,
                employee=None,
                message=_approver_msg('air ticket request', self.request_type, getattr(self, 'employee', None), self.document_number),
                template_type="request_created",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'request_type': self.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification
            )
            return

        # =========================================================
        # 3. MULTI APPROVAL FLOW
        # =========================================================
        last_approved = self.approvals.filter(
            status=AirticketApproval.APPROVED
        ).order_by('-level').first()

        current_level = last_approved.level if last_approved else 0

        next_level = workflow.airticket_levels.filter(
            level__gt=current_level
        ).order_by('level').first()

        # ---------------- FINAL APPROVAL ----------------
        if not next_level:
            self.status = 'APPROVED'
            self.approved_date = timezone.now()
            self.save()

            send_notification_email(
                user=self.created_by,
                employee=self.employee,
                message=(f"Your AirticketRequest {self.request_type}"
                     f"(Document No: {self.document_number}) has been Approved."
                    ),
                template_type="request_approved",
                context={
                    **get_employee_context(self.employee),
                    'document_number': self.document_number,
                    'request_type': self.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification
            )
            return

        # ---------------- SAFETY CHECK ----------------
        if not _zt_fl(next_level, self.employee):
            raise ValidationError(f"No approver configured for level {next_level.level}")

        # ---------------- NOTE CARRY ----------------
        last_approval = self.approvals.order_by('-level', '-id').first()

        note_to_carry = None
        if last_approval and last_approval.note:
            if not last_approval.note.startswith(("Escalated to", "Escalated from")):
                note_to_carry = last_approval.note

        # ---------------- CREATE NEXT APPROVAL ----------------
        new_approval = AirticketApproval.objects.create(
            request=self,
            approver=_zt_fl(next_level, self.employee),
            role=next_level.role,
            level=next_level.level,
            status=AirticketApproval.PENDING,
            employee=self.employee,
            note=note_to_carry
        )

        # ---------------- ESCALATION ----------------
        airticket_schedule_escalation(new_approval, next_level)

        # ---------------- NOTIFICATION ----------------
        send_notification_email(
            user=_zt_fl(next_level, self.employee),
            employee=None,
            message=(f"Air ticket request {self.document_number} of "   # v1.62.0: was "Your DocumentRequest <code>"
                     f"{getattr(self.employee, 'emp_first_name', '') or ''} {getattr(self.employee, 'emp_last_name', '') or ''}".rstrip()
                     + " is waiting for your approval."),
            template_type="request_created",
            context={
                **get_employee_context(self.employee),
                'document_number': self.document_number,
                'request_type': self.request_type,
            },
            email_template_model=AirticketEmailTemplate,
            notification_model=AirticketNotification
        )

class AirticketApprovalWorkflow(models.Model):
    APPROVAL_TYPE_CHOICES = [
        ('no_approval', 'No Approval'),
        ('reporting_manager', 'Reporting Manager'),
        ('multi_approval', 'Multi Approval'),
    ]

    approval_type = models.CharField(
        max_length=30,
        choices=APPROVAL_TYPE_CHOICES,
        default='no_approval'
    )
    branch = models.ManyToManyField('OrganisationManager.brnch_mstr', blank=True)

    

class AirticketWorkflow(models.Model):
    workflow = models.ForeignKey(AirticketApprovalWorkflow,related_name='airticket_levels',on_delete=models.CASCADE)
    level = models.PositiveIntegerField()
    approver = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True)
    role = models.CharField(max_length=100,blank=True,null=True)
    escalate_to = models.ForeignKey('UserManagement.CustomUser',on_delete=models.SET_NULL,null=True, blank=True,related_name='airticket_escalated_levels')
    escalate_after_days = models.PositiveIntegerField(default=0, help_text="Escalate after X days if pending")
    escalate_after_hours = models.PositiveIntegerField(default=0, help_text="Escalate after X hours if pending")
    escalate_after_minutes = models.PositiveIntegerField(default=0, help_text="Escalate after X minutes if pending")

    def get_escalation_timedelta(self):
        """Returns the total time delta for escalation."""
        from datetime import timedelta
        total_minutes = (self.escalate_after_days * 24 * 60) + (self.escalate_after_hours * 60) + self.escalate_after_minutes
        return timedelta(minutes=total_minutes)
    class Meta:
        ordering = ['level']
        unique_together = ('workflow', 'level')
        permissions = (
                    ("add_airticket_escalation", "Can add Escalation"),
                    ("view_airticket_escalation", "Can view Escalation"),
                    ("change_airticket_escalation", "Can change Escalation"),
                    ("export_airticket_escalation", "Can export Escalation"),
                    ("delete_airticket_escalation", "Can delete Escalation"),
            )
    def __str__(self):
        return f"Level {self.level} - {self.role} ({self.approver})"
    
class AirticketApproval(models.Model):
    
    PENDING = 'Pending'
    APPROVED = 'Approved'
    REJECTED = 'Rejected'
    ESCALATED = 'Escalated'

    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (APPROVED, 'Approved'),
        (REJECTED, 'Rejected'),
        (ESCALATED, 'Escalated'),
    ]

    request = models.ForeignKey(AirTicketRequest, on_delete=models.CASCADE, related_name='approvals')
    employee = models.ForeignKey('EmpManagement.emp_master', on_delete=models.CASCADE)
    approver = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True)
    role = models.CharField(max_length=100, null=True, blank=True)
    level = models.PositiveIntegerField()
    note = models.TextField(null=True, blank=True)
    deligate_to     = models.ForeignKey('UserManagement.CustomUser',on_delete=models.SET_NULL,null=True,blank=True,related_name='airticket_deligations_received')
    is_deligate     = models.BooleanField(default=False)
    deligate_response = models.TextField(null=True, blank=True)
    escalated = models.BooleanField(default=False)
    escalated_at = models.DateTimeField(null=True, blank=True)
    is_escalation = models.BooleanField(default=False)
    rejection_reason     = models.TextField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by      = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, related_name='%(class)s_created_by')
    updated_at = models.DateTimeField(auto_now=True)


    def __str__(self):
        return f"{self.request} - {self.approver} - {self.status}"

    def approve(self, note=None):
        # ✅ FIX: proper error type
        if self.status != self.PENDING:
            raise ValidationError({"detail": "This approval has already been processed."})

        self.status = self.APPROVED
        if note:
            self.note = note
        self.save()

        self.request.move_to_next_level()

    def reject(self, rejection_reason, note=None):
        # ✅ FIX: proper error type
        if self.status != self.PENDING:
            raise ValidationError({"detail": "This approval has already been processed."})

        self.status = self.REJECTED
        if note:
            self.note = note
        self.rejection_reason = rejection_reason   # ✅ store reason
        self.save()

        # ✅ FIX: correct field name (no 'remarks')
        self.request.status = 'REJECTED'
        self.request.notes = rejection_reason
        self.request.save()

        send_notification_email(
            user=self.request.created_by,
            employee=self.request.employee,
            message=(f"Your AirticketRequest {self.request.request_type}"
                     f"(Document No: {self.request.document_number}) has been Rejected."
                    ),
            template_type="request_rejected",
            context={
                **get_employee_context(self.request.employee),
                'document_number': self.request.document_number,
            },
            email_template_model=AirticketEmailTemplate,
            notification_model=AirticketNotification
        )
@receiver(post_save, sender=AirTicketRequest)
def create_initial_airticket_approval(sender, instance, created, **kwargs):

    if not created:
        return

    if not instance.branch:
        return

    from .utils import airticket_schedule_escalation

    with transaction.atomic():

        workflow = AirticketApprovalWorkflow.objects.filter(
            branch=instance.branch
        ).first()

        if not workflow:
            return

        approval_type = workflow.approval_type

        # ---------------- NO APPROVAL ----------------
        if approval_type == 'no_approval':

            approver = instance.created_by or getattr(instance.employee, 'users', None)
            if not approver:   # v1.88.0 (#203): a request made by the system (no maker, no login) – a company admin is recorded as the auto-approver
                try:
                    from django.db import connection as _cn
                    from ZeoCloud.companyadmin import approver_admin
                    approver = approver_admin(_cn.schema_name, ())
                except Exception:   # noqa: BLE001
                    approver = None

            if not approver:
                raise ValidationError("Created_by user is missing.")

            AirticketApproval.objects.create(
                request=instance,
                approver=approver,
                role="Auto Approval",
                level=1,
                status=AirticketApproval.APPROVED,
                employee=instance.employee
            )

            AirTicketRequest.objects.filter(pk=instance.pk).update(
                status="APPROVED"
            )

            send_notification_email(
                user=approver,
                employee=instance.employee,
                branch=instance.branch,
                title="Air Ticket Auto Approved",
                notification_type="air_ticket",
                message=(f"Your AirticketRequest {instance.request_type}"
                     f"(Document No: {instance.document_number}) has been AutoApproved."
                    ),
                template_type="request_approved",
                context={
                    **get_employee_context(instance.employee),
                    "document_number": instance.document_number,
                    "request_type": instance.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification,
            )

            return

        # ---------------- REPORTING MANAGER ----------------
        if approval_type == 'reporting_manager':

            manager = _zt_step_user(getattr(instance.employee, "emp_reporting_manager", None), instance.employee)   # v1.73.19 (item 5): a closed login / the employee himself → HR

            if not manager:
                raise ValidationError("Employee has no reporting manager.")

            approval = AirticketApproval.objects.create(
                request=instance,
                approver=manager,
                role="Reporting Manager",
                level=1,
                status=AirticketApproval.PENDING,
                employee=instance.employee
            )

            send_notification_email(
                user=manager,
                employee=instance.employee,
                branch=instance.branch,
                title="Air Ticket Approval Request",
                notification_type="air_ticket",
                message=_approver_msg('air ticket request', instance.request_type, getattr(instance, 'employee', None), instance.document_number),
                template_type="request_created",
                context={
                    **get_employee_context(instance.employee),
                    "document_number": instance.document_number,
                    "request_type": instance.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification,
            )

            return

        # ---------------- MULTI APPROVAL ----------------
        if approval_type == 'multi_approval':

            first_level = workflow.airticket_levels.order_by('level').first()

            if not first_level:
                raise ValidationError("No approval levels configured.")

            if not _zt_fl(first_level, instance.employee):
                raise ValidationError("First level approver is missing.")

            approval = AirticketApproval.objects.create(
                request=instance,
                approver=_zt_fl(first_level, instance.employee),
                role=first_level.role,
                level=first_level.level,
                status=AirticketApproval.PENDING,
                employee=instance.employee
            )

            airticket_schedule_escalation(approval, first_level)

            send_notification_email(
                user=_zt_fl(first_level, instance.employee),
                employee=instance.employee,
                branch=instance.branch,
                title="Air Ticket Approval Request",
                notification_type="air_ticket",
                message=_approver_msg('air ticket request', instance.request_type, getattr(instance, 'employee', None), instance.document_number),
                template_type="request_created",
                context={
                    **get_employee_context(instance.employee),
                    "document_number": instance.document_number,
                    "request_type": instance.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification
                )
            return

class SalaryRevisionHistory(models.Model):
    employee = models.ForeignKey(
        'EmpManagement.emp_master', on_delete=models.CASCADE,
        related_name='salary_revisions_history'
    )
    component = models.ForeignKey(
        SalaryComponent, on_delete=models.CASCADE,
        related_name='revision_history'
    )
    old_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    new_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    # Ties the revision to a payroll period, like "April2026" in your Attendance Class dropdown
    effective_period = models.CharField(max_length=20, blank=True, null=True)

    created_by = models.ForeignKey('UserManagement.CustomUser', on_delete=models.SET_NULL, null=True, blank=True)
       
    revised_on = models.DateTimeField(auto_now_add=True)
    remarks = models.CharField(max_length=255, blank=True, null=True)

    revisions = models.JSONField(default=list, blank=True)
    date_updated = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('employee', 'component')  # one row per employee+component

    def __str__(self):
        return f"{self.employee} - {self.component.name} ({len(self.revisions)} revisions)"

    def add_revision(self, old_amount, new_amount, revised_by=None, remarks='', effective_period=None):
        self.revisions.append({
            'old_amount': str(old_amount) if old_amount is not None else None,
            'new_amount': str(new_amount) if new_amount is not None else None,
            'revised_by': revised_by.get_full_name() if revised_by else None,
            'revised_by_id': revised_by.id if revised_by else None,
            'revised_on': timezone.now().isoformat(),
            'effective_period': effective_period,
            'remarks': remarks,
        })
        self.save(update_fields=['revisions', 'date_updated'])
        
@receiver(pre_save, sender=EmployeeSalaryStructure)
def track_salary_revision(sender, instance, **kwargs):
    if not instance.pk:
        return

    try:
        old_instance = EmployeeSalaryStructure.objects.get(pk=instance.pk)
    except EmployeeSalaryStructure.DoesNotExist:
        return

    if old_instance.amount != instance.amount:
        history, _ = SalaryRevisionHistory.objects.get_or_create(
            employee=instance.employee,
            component=instance.component,
        )
        history.add_revision(
            old_amount=old_instance.amount,
            new_amount=instance.amount,
            revised_by=getattr(instance, '_revised_by', None),
            remarks=getattr(instance, '_remarks', ''),
            # v1.62.2 (item 45): a change saved with a new valid_from takes effect on that day (payroll and arrears use it)
            effective_period=getattr(instance, '_effective_period', None) or (
                instance.valid_from.isoformat() if instance.valid_from and instance.valid_from != old_instance.valid_from else None),
        )
class LeaveEncashment(models.Model):

    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("pending", "Pending Approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("processed", "Processed"),
        ("cancelled", "Cancelled"),
    ]

    employee = models.ForeignKey(
        'EmpManagement.emp_master',
        on_delete=models.PROTECT,
        related_name="leave_encashments"
    )

    leave_type = models.ForeignKey(
        "calendars.leave_type",
        on_delete=models.PROTECT,
        related_name="leave_encashments"
    )

    # Leave balance at the time of calculation/request
    leave_balance = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00")
    )

    # Number of days employee wants to encash
    encashment_days = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    # Salary snapshot used for calculation
    basic_salary = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00")
    )

    total_salary = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00")
    )

    fixed_days = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("30.00")
    )

    calendar_days = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("30.00")
    )

    # Formula snapshot
    formula_used = models.TextField(
        blank=True,
        null=True
    )

    # Final calculated amount
    encashment_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00")
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="draft"
    )

    remarks = models.TextField(
        blank=True,
        null=True
    )

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_leave_encashments"
    )

    approved_at = models.DateTimeField(
        null=True,
        blank=True
    )

    processed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    # Optional payroll relationship
    payroll_run = models.ForeignKey(
        "PayrollManagement.PayrollRun",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="leave_encashments"
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return (
            f"{self.employee.emp_code} - "
            f"{self.leave_type.name} - "
            f"{self.encashment_days} days"
        )