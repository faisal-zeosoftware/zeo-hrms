from datetime import date as _date   # v1.20.2 (WPS pay period)
from zeo.workflow_utils import replace_existing_workflows
from EmpManagement.email_utils import warn_if_email_not_configured
from rest_framework import serializers
from .models import (SalaryComponent,EmployeeSalaryStructure,PayrollRun,Payslip,PayslipComponent,LoanType,LoanApplication,
                    LoanRepayment,LoanApprovalLevels,LoanApproval,AdvanceSalaryRequest,AdvanceSalaryApproval,AdvanceCommonWorkflow,PayslipApproval,PayslipCommonWorkflow,AirTicketPolicy,AirTicketAllocation,AirTicketRequest,
                    LoanEmailTemplate,LoanNotification,AdvanceSalaryEmailTemplate,AdvanceSalaryNotification,AirTicketRule,AirticketApproval,AirticketEmailTemplate,AirticketWorkflow,PayStructure,PayslipLeave,AirticketApprovalWorkflow,AdvanceApprovalWorkflow,LoanApprovalWorkflow,PayslipApprovalWorkflow,AirticketNotification,
                    SalaryRevisionHistory,SalaryStructure,LeaveEncashment
                    
                    )

import calendar
from EmpManagement .models import EmployeeBankDetail,emp_master,EmailConfiguration
from decimal import Decimal
from UserManagement.models import CustomUser
from calendars .serializer import LeaveRequestSerializer,EmployeeLeaveBalanceSerializer,EmployeeOvertimeSerializer
from calendars .models import emp_leave_balance



class SalaryComponentSerializer(serializers.ModelSerializer):
    # v1.73.7: the payroll category is a key of Payroll › Payroll categories (the 21 system ones or the company's own)
    payroll_category = serializers.CharField(max_length=50, required=False, default='basic')
    # v1.107.14 (manual test) a component is kept per branch: the template picker listed "Basic" twice – the branch tells them apart
    branch_name = serializers.CharField(source='branch.branch_name', read_only=True, default='')

    class Meta:
        model = SalaryComponent
        fields = '__all__'

    def validate_payroll_category(self, v):
        v = (v or '').strip()
        try:
            from PayrollExtras.categories import all_keys
            keys = all_keys()
        except Exception:
            keys = {k for k, _l in SalaryComponent.COMPONENT_MASTER_CHOICES}
        if v not in keys:
            raise serializers.ValidationError('Choose a payroll category of Payroll › Payroll categories.')
        return v

    def to_representation(self, instance):   # v1.67.19: the branch's name, so pickers can tell two "Basic" apart
        rep = super().to_representation(instance)
        rep['branch_name'] = instance.branch.branch_name if instance.branch_id and instance.branch else ''
        return rep

    def validate(self, attrs):
        # v1.11.0: a formula with an error was saved and then silently paid as 0 – check it before saving
        import re
        from .formula import problems
        data = {**({f: getattr(self.instance, f) for f in ('code', 'name', 'formula', 'component_value_type')} if self.instance else {}), **attrs}
        code = (data.get('code') or '').strip()
        if 'code' in attrs and code and not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', code) and (not self.instance or self.instance.code != code):
            raise serializers.ValidationError({'code': 'Use letters, digits and _ only, starting with a letter (e.g. HRA, OT_1) – the code is used in formulas.'})
        # v1.73.7: once an item is on a payslip its payroll category and type stay (gratuity, pension, WPS and the reports read
        # them – a change would rewrite past months); make a new item instead
        if self.instance and self.instance.pk:
            changed = [f for f in ('payroll_category', 'component_type') if f in attrs and attrs[f] != getattr(self.instance, f)]
            if changed and PayslipComponent.objects.filter(component_id=self.instance.pk).exists():
                raise serializers.ValidationError({f: 'This item is on payslips already – its payroll category and type cannot change. '
                                                      'Make a new item (and switch this one off) instead.' for f in changed})
        formula = (data.get('formula') or '').strip()
        if data.get('component_value_type') == 'variable' and formula and ('formula' in attrs or 'component_value_type' in attrs):
            errs = problems(formula, own_code=code or None, own_name=data.get('name'))
            if errs:
                raise serializers.ValidationError({'formula': errs})
        return attrs
class EmployeeSalaryStructureSerializer(serializers.ModelSerializer):
    # For readable output
    employee_id = serializers.IntegerField(source='employee.id', read_only=True)
    emp_code = serializers.SerializerMethodField(read_only=True)
    component_name = serializers.CharField(source='component.name', read_only=True)
    component_type = serializers.CharField(source='component.get_component_type_display', read_only=True)
    emp_name = serializers.SerializerMethodField()
    department = serializers.CharField(source='employee.emp_dept_id.dept_name', read_only=True)
    designation = serializers.CharField(source='employee.emp_desgntn_id.desgntn_job_title', read_only=True)
    # s_fixied = serializers.BooleanField(source='component.is_fixed', read_only=True)
    component_value_type = serializers.CharField(source='component.component_value_type',read_only=True)

    payroll_category = serializers.CharField(source='component.payroll_category',read_only=True)

    class Meta:
        model = EmployeeSalaryStructure
        # Include 'employee' and 'component' for input
        fields = [
            'id', 'employee', 'emp_code','employee_id',
            'component', 'component_name', 'component_type','component_value_type',
            'payroll_category',
            'amount', 'is_active', 'date_created', 'date_updated','department','designation','emp_name'
        ]
        extra_kwargs = {
            'employee': {'write_only': False},  # Allow it in input and output
            'component': {'write_only': True}   # Hide component ID in output
        }

    def get_emp_code(self, obj):
        return obj.employee.emp_code
    def get_emp_name(self, obj):
        return f"{obj.employee.emp_first_name} {obj.employee.emp_last_name}"

    def validate(self, attrs):
        # v1.106.9 (bulk test gaps 9 and 27): a component of another branch (each branch has its own "Basic", listed 3 times) and a fixed
        # amount left empty were both saved – an Abu Dhabi employee got Dubai's Basic, and a Basic of 0.00
        emp = attrs.get('employee') or getattr(self.instance, 'employee', None)
        comp = attrs.get('component') or getattr(self.instance, 'component', None)
        if emp is not None and comp is not None and comp.branch_id and emp.emp_branch_id_id and comp.branch_id != emp.emp_branch_id_id:
            mine = SalaryComponent.objects.filter(branch_id=emp.emp_branch_id_id, name=comp.name).first()
            raise serializers.ValidationError({'component': f'{comp.name} of {comp.branch} is for that branch – {emp} works in {emp.emp_branch_id}.'
                                               + (f' Choose {comp.name} of {emp.emp_branch_id}.' if mine else '')})
        if comp is not None and getattr(comp, 'component_value_type', 'fixed') == 'fixed' and not self.instance:   # a new line
            amt = attrs.get('amount')
            if amt is None or Decimal(str(amt)) <= 0:
                raise serializers.ValidationError({'amount': f'Enter the amount of {comp.name}.'})
        return attrs

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        # Replace employee ID with employee code in output
        rep['employee'] = rep.pop('emp_code')
        # Replace component ID with component name
        rep['component'] = rep.pop('component_name')
        return rep

class EmpBulkuploadSalaryStructureSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = EmployeeSalaryStructure
        fields = '__all__'

from zeo.module_helpers import ServerSetFields as _ServerSetFields   # v1.107.17


class LoanApplicationSerializer(_ServerSetFields, serializers.ModelSerializer):
    # v1.107.17 (QA block 4): status, EMI and balance of a new loan are worked out here (amount / months), not taken from the client
    server_set_on_create = ('status', 'remaining_balance', 'emi_amount', 'approved_on', 'disbursement_date')
    # v1.67.11 (loans, item 112): the guarantor (an employee) and the employee's written consent to the monthly deduction
    # (Decree-Law 33/2021 Art. 25(1)(a)) – kept in PayrollPlus.LoanTerms (no new column in this core app)
    guarantor = serializers.IntegerField(required=False, allow_null=True, write_only=True)
    consent = serializers.BooleanField(required=False, write_only=True)

    class Meta:
        model = LoanApplication
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(LoanApplicationSerializer, self).to_representation(instance)
        if instance.employee:
            rep['employee'] =instance.employee.emp_code
        if instance.loan_type:
            rep['loan_type'] =instance.loan_type.loan_type
        if instance.branch:
            rep['branch'] =instance.branch.branch_name
        try:   # v1.67.11 (loans): principal / profit / asked / approved amount, guarantor, months skipped, write-off, payout
            from PayrollPlus.lending import loan_terms_public
            rep['terms'] = loan_terms_public(instance)
        except Exception:
            pass
        return rep

    def _v16711_check(self, data):
        """v1.67.11 (loans, items 110, 111): the loan type's highest amount and months and its eligibility rules; with a flat profit
        (item 112) the loan amount becomes principal + profit (the principal is what the limits look at)."""
        try:
            from PayrollPlus import lending as L
        except ImportError:
            return data
        inst = self.instance
        loan_type = data.get('loan_type') or getattr(inst, 'loan_type', None)
        employee = data.get('employee') or getattr(inst, 'employee', None)
        if not loan_type or not employee:
            return data
        months = data.get('repayment_period') if 'repayment_period' in data else getattr(inst, 'repayment_period', 0)
        guarantor = data.pop('guarantor', None)
        consent = data.pop('consent', None)
        if inst is None:
            principal = data.get('amount_requested') or 0
            probs = L.check_loan(employee, loan_type, principal, months, data.get('emi_amount'), guarantor_id=guarantor)
            # v1.67.19: UAE – a loan is repaid from the wage only with the worker's written consent (Decree-Law 33/2021
            # Art. 25(1)(a)). A loan entered by HR needs the consent tick; the employee's own request (self service) is his consent.
            if L.uae() and not consent:
                req = self.context.get('request') if hasattr(self, 'context') else None
                own = bool(req and getattr(employee, 'users_id', None) and employee.users_id == getattr(req.user, 'pk', None))
                if not own:
                    probs = dict(probs)
                    from Translations.i18n import tr as _tr
                    probs["consent"] = _tr('Tick "The employee agreed in writing to the monthly deduction" – a loan is repaid from the '
                                          'wage only with the worker\'s written consent (UAE Decree-Law 33/2021, Art. 25).')
        else:
            t = L.terms_of(inst.pk)
            changed = any(k in data and data[k] != getattr(inst, k) for k in ('amount_requested', 'repayment_period', 'loan_type'))
            if not changed:
                self._v16711 = {'guarantor': guarantor, 'consent': consent}
                return data
            principal = data.get('amount_requested', inst.amount_requested)
            if 'amount_requested' not in data or data['amount_requested'] == inst.amount_requested:
                principal = L.d(inst.amount_requested) - L.d(t.interest)
            probs = {k: v for k, v in L.check_loan(employee, loan_type, principal, months, data.get('emi_amount'), exclude_pk=inst.pk).items()
                     if k in ('amount_requested', 'repayment_period')}   # the eligibility of a running loan is not asked again
        if probs:
            raise serializers.ValidationError(probs)
        total = L.total_with_profit(loan_type, principal, months)
        if total != L.q2(principal):
            data['amount_requested'] = total
            if data.get('emi_amount') in (None, ''):
                data['emi_amount'] = L.q2(total / int(months or 1))
        self._v16711 = {'principal': L.q2(principal), 'months': int(months or 0), 'guarantor': guarantor, 'consent': consent}
        return data

    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        data = self._v16711_check(data)   # v1.67.11 (loans, items 110–112)
        loan_type = data.get('loan_type')
        employee = data.get('employee')
        if self.instance is not None:   # v1.67.11 (loans): a partial edit (PATCH) keeps the loan's own type and employee
            loan_type = loan_type or self.instance.loan_type
            employee = employee or self.instance.employee

        # ---------------- BASIC CHECKS ----------------
        if not loan_type:
            raise serializers.ValidationError({
                "loan_type": "Loan type is required."
            })

        if not employee:
            raise serializers.ValidationError({
                "employee": "Employee is required."
            })

        # ---------------- SAFE BRANCH ACCESS ----------------
        branch = getattr(employee, "emp_branch_id", None)

        if not branch:
            raise serializers.ValidationError({
                "employee": "Employee branch is not assigned."
            })

        # ---------------- GET WORKFLOW ----------------
        workflow = LoanApprovalWorkflow.objects.filter(
            loan_type=loan_type,
            branch=branch
        ).first()

        # ✅ FIX 1: fallback if branch-based not found
        if not workflow:
            workflow = LoanApprovalWorkflow.objects.filter(
                loan_type=loan_type
            ).first()

        if not workflow and __import__('ZeoAdmin.approval_defaults', fromlist=['x']).fill_missing():   # v1.88.0 (#203) no chain: "No approval" is made, never refused
            workflow = LoanApprovalWorkflow.objects.filter(
                loan_type=loan_type,
                branch=branch
            ).first()
        if not workflow:
            raise serializers.ValidationError({
                "loan_type": "Approval workflow is not configured for this loan type."
            })

        approval_type = workflow.approval_type

        # ---------------- GET FIRST LEVEL ----------------
        first_level = workflow.loan_levels.order_by('level').first()

        # ✅ FIX 2: only enforce level for multi approval
        if approval_type == 'multi_approval' and not first_level:
            raise serializers.ValidationError({
                "loan_type": "Approval levels are not configured."
            })

        # ---------------- REPORTING MANAGER ----------------
        if approval_type == 'reporting_manager':
            if __import__('LeavePolicy.approvers', fromlist=['pick']).pick(getattr(employee, 'emp_reporting_manager', None), employee)[0] is None:   # v1.107.2: no reporting manager → branch HR → company HR → administrator (as leave), refused only when there is no one
                raise serializers.ValidationError({
                    "employee": "This employee does not have a reporting manager assigned."
                })

        # ---------------- MULTI APPROVAL ----------------
        if approval_type == 'multi_approval':
            if not first_level.approver:
                raise serializers.ValidationError({
                    "loan_type": f"Approver is not configured for level {first_level.level}."
                })

        return data
    

class PayrollRunSerializer(serializers.ModelSerializer):
    from OrganisationManager .models import brnch_mstr
    # `branch` is now M2M through PayrollRunBranch, which DRF makes read-only by
    # default (it can't be written via a plain .set() because the through model
    # has a required extra field: document_number). branch_ids is the write path;
    # perform_create/bulk logic in the view turns each id into a PayrollRunBranch
    # row with its own generated number.
    branch_ids = serializers.PrimaryKeyRelatedField(
        queryset=brnch_mstr.objects.all(),
        many=True,
        write_only=True,
        source='branch',
        required=False,
    )
 
    class Meta:
        model = PayrollRun
        fields = '__all__'
 
    def to_representation(self, instance):
        # v1.23.0 (Phase 0): a run nested in many payslips is built once per request
        ctx = self.context if isinstance(self.context, dict) else None
        cache = ctx.setdefault('_payroll_runs', {}) if ctx is not None and self.parent is not None else None
        if cache is not None and instance.pk in cache:
            return dict(cache[instance.pk])
        rep = self._rep(instance)
        if self.parent is not None:   # v1.56.1 nested in each payslip: not the run's list of every employee id (86 MB for 7,500 payslips)
            rep.pop('employees', None)
        if cache is not None:
            cache[instance.pk] = rep
        return rep

    def _rep(self, instance):
        rep = super().to_representation(instance)
 
        rep['branch'] = [
            {'id': b.id, 'name': b.branch_name}
            for b in instance.branch.all()
        ]
        rep['document_numbers'] = [
            {'branch': bd.branch.branch_name, 'document_number': bd.document_number}
            for bd in instance.branch_documents.select_related('branch').all()
        ]
 
        rep['department'] = [d.dept_name for d in instance.department.all()]
        rep['category'] = [c.ctgry_title for c in instance.category.all()]
        try:   # v1.18.0: who prepared / approved / paid, and the deadline checks
            from PayrollPlus.services import run_control_row
            rep['control'] = run_control_row(instance)
        except Exception:
            pass
 
        return rep
 
    def validate(self, data):
        # v1.15.1: a run is approved / paid only when every payslip has been approved or rejected (it could be closed with
        # payslips still waiting, and paid in WPS without approval)
        # v1.16.0 (D16): the run moves processed → approved → paid (paid = closed); "approved" can be taken back to
        # "processed" while the run is not paid. Other status changes are refused with a message that says what to do.
        if self.instance is not None and 'status' in data and data.get('status') != self.instance.status:
            old, new = str(self.instance.status or '').lower(), str(data.get('status') or '').lower()
            if old == 'paid':
                raise serializers.ValidationError({'status': ['This payroll run is paid and closed. It cannot be changed.']})
            allowed = {('processed', 'approved'), ('approved', 'paid'), ('approved', 'processed')}
            if (old, new) not in allowed:
                msg = {
                    'approved': 'Only a processed payroll run can be approved. Process the payroll first.',
                    'paid': 'Approve the payroll run before you mark it as paid.',
                    'processed': 'Only an approved payroll run can be set back to processed.',
                    'pending': 'A payroll run cannot be set back to pending. Delete the run and run the payroll again.',
                }.get(new, 'This status change is not allowed.')
                raise serializers.ValidationError({'status': [msg]})
        if self.instance is not None and data.get('status') in ('approved', 'paid') and data.get('status') != self.instance.status:
            waiting =self.instance.payslips.filter(approvals__status='Pending').distinct().count()
            if waiting:
                raise serializers.ValidationError({'status': [f'Approve or reject every payslip first: {waiting} payslip(s) are waiting for approval.']})
        month = data.get('month')
        year = data.get('year')
        branches = data.get('branch')  # list of brnch_mstr instances, from branch_ids
        department = data.get('department')
        category = data.get('category')
        employees = data.get('employees', [])
 
        # ---------------- COLLECT EMPLOYEES ----------------
        if employees:
            employee_ids = set(emp.id for emp in employees)
        else:
            qs = emp_master.objects.filter(is_active=True)
 
            if branches:
                branch_ids = [b.id for b in branches]
                qs = qs.filter(emp_branch_id__in=branch_ids)
 
            if department:
                qs = qs.filter(emp_dept_id__in=department)
 
            if category:
                qs = qs.filter(emp_ctgry_id__in=category)

            # v1.18.0: employees who join after the payroll month are not in its run (they were paid a full month)
            if month and year:
                import calendar as _cal
                from datetime import date as _d
                from django.db.models import Q as _Q
                _end = _d(int(year), int(month), _cal.monthrange(int(year), int(month))[1])
                qs = qs.filter(_Q(emp_joined_date__isnull=True) | _Q(emp_joined_date__lte=_end))
 
            employee_ids = set(qs.values_list('id', flat=True))
 
        # ---------------- CHECK DUPLICATES ----------------
        existing_runs = PayrollRun.objects.filter(
            month=month,
            year=year,
            employees__id__in=employee_ids
        )
 
        if self.instance:
            existing_runs = existing_runs.exclude(pk=self.instance.pk)
        try:   # v1.67.19: an off-cycle run (bonus, correction, arrears …) does not pay the month's salary – it never blocks the monthly run
            from PayrollPlus.models import OffCycleRun as _OCR
            existing_runs = existing_runs.exclude(pk__in=_OCR.objects.values('payroll_run_id'))
        except Exception:   # noqa: BLE001
            pass
 
        duplicate_ids = set(
            existing_runs.values_list('employees__id', flat=True).distinct()
        )
        # v1.67.19: an employee whose only payslip of the month was REJECTED may be paid by a new (correction) run – the
        # rejected payslip pays nothing (before: "Payroll already exists", and he could not be paid for the month)
        if duplicate_ids:
            _slips = Payslip.objects.filter(payroll_run__in=existing_runs, employee_id__in=duplicate_ids)
            _live = set(_slips.exclude(status__iexact='rejected').values_list('employee_id', flat=True))
            _rejected = set(_slips.filter(status__iexact='rejected').values_list('employee_id', flat=True))
            duplicate_ids -= (_rejected - _live)
 
        remaining_employee_ids = employee_ids - duplicate_ids
 
        if not remaining_employee_ids:
            duplicate_emps = emp_master.objects.filter(
                id__in=duplicate_ids
            ).values_list('emp_code', flat=True)
 
            raise serializers.ValidationError({
                "non_field_errors": [
                    f"Payroll already exists for employees in "
                    f"{month}/{year}: {', '.join(duplicate_emps)}"
                ]
            })
 
        self._payroll_employee_ids = remaining_employee_ids
        return data
####NEW#####
####NEW#####
class PaySlipComponentSerializer(serializers.ModelSerializer):

    component_name = serializers.CharField(
        source='component.name',
        read_only=True
    )

    component_type = serializers.CharField(
        source='component.get_component_type_display',
        read_only=True
    )

    component_code = serializers.CharField(
        source='component.code',
        read_only=True
    )

    show_in_payslip = serializers.BooleanField(
        source='component.show_in_payslip',
        read_only=True
    )

    class Meta:
        model = PayslipComponent
        fields = [
            'id',
            'component_name',
            'component_code',
            'component_type',
            'amount',
            'show_in_payslip',
        ]


# ============================================================
# PAYSLIP LEAVE SERIALIZER
# ============================================================

class PayslipLeaveSerializer(serializers.ModelSerializer):

    leave_type_name = serializers.CharField(
        source="leave_type.leave_type",
        read_only=True
    )

    class Meta:
        model = PayslipLeave
        fields = [
            "leave_type",
            "leave_type_name",
            "days",
        ]


# ============================================================
# LEAVE BALANCE SERIALIZER
# ============================================================

class PayrollLeaveBalanceSerializer(serializers.ModelSerializer):

    leave_type_name = serializers.CharField(
        source='leave_type.leave_type',
        read_only=True
    )

    class Meta:
        model = emp_leave_balance
        fields = [
            'leave_type',
            'leave_type_name',
            'balance',
            'openings',
            'updated_at',
        ]


# ============================================================
# NORMAL PAYSLIP SERIALIZER
# ============================================================

class PayslipSerializer(serializers.ModelSerializer):

    currency_details = serializers.SerializerMethodField()

    payroll_run = PayrollRunSerializer(
        read_only=True
    )

    employee = serializers.StringRelatedField()

    components = serializers.SerializerMethodField()

    leave_details = PayslipLeaveSerializer(
        many=True,
        read_only=True
    )

    employee_details = serializers.SerializerMethodField()   # v1.20.2: the payslip page header (one payslip only)
    employee_name = serializers.SerializerMethodField()   # v1.26.0: pay sheets showed the employee code only
    employee_code = serializers.SerializerMethodField()
    payroll_warnings = serializers.SerializerMethodField()   # v1.62.2 (items 41, 51)

    class Meta:
        model = Payslip
        fields = '__all__'

    def get_payroll_warnings(self, obj):
        """v1.62.2 (items 41, 51): negative net pay, a component replaced by the statutory scheme, deductions carried over."""
        try:
            from .payroll_guards import warnings_of
            return warnings_of(obj)
        except Exception:
            return []

    def get_employee_name(self, obj):
        e = obj.employee
        return ' '.join(x for x in (getattr(e, 'emp_first_name', ''), getattr(e, 'emp_last_name', '')) if x) if e else ''

    def get_employee_code(self, obj):
        return getattr(obj.employee, 'emp_code', '') if obj.employee_id else ''

    def get_employee_details(self, obj):
        """v1.20.2 – name, designation, MoHRE person ID, Emirates ID and the salary account for the payslip header. Only for a
        single payslip (lists of payslips stay light)."""
        view = self.context.get('view')
        if getattr(view, 'action', None) != 'retrieve':
            return None
        e = obj.employee
        if e is None:
            return None
        out = {'emp_code': e.emp_code, 'emp_first_name': e.emp_first_name, 'emp_last_name': e.emp_last_name,
               'designation': getattr(getattr(e, 'emp_desgntn_id', None), 'desgntn_job_title', '') or '',
               'department': getattr(getattr(e, 'emp_dept_id', None), 'dept_name', '') or '',
               'branch': getattr(getattr(e, 'emp_branch_id', None), 'branch_name', '') or '',   # v1.67.19: the employee's own branch
               'category': getattr(getattr(e, 'emp_ctgry_id', None), 'ctgry_title', '') or '',
               'person_id': getattr(e, 'person_id', '') or '', 'emp_company_email': getattr(e, 'emp_company_email', '') or '',
               'emirates_id': '', 'emp_bank': []}
        try:
            from EmployeeProfile.models import EmployeeIdentity
            i = EmployeeIdentity.objects.filter(employee_id=e.pk).first()
            out['emirates_id'] = (i.emirates_id if i else '') or ''
        except Exception:
            pass
        try:
            out['emp_bank'] = [{'bank_name': b.bank_name, 'iban_number': b.iban_number, 'account_number': b.account_number, 'is_active': b.is_active}
                               for b in e.bank_details.all().order_by('-is_active', '-id')]
        except Exception:
            pass
        return out

    # --------------------------------------------------------
    # Currency
    # --------------------------------------------------------

    def get_currency_details(self, obj):

        request = self.context.get("request")

        if (
            request
            and hasattr(request, "tenant")
            and request.tenant.currency
        ):

            currency = request.tenant.currency

            return {
                "currency_name": currency.currency_name,
                "currency_code": currency.currency_code,
                "symbol": currency.symbol
            }

        return None

    # --------------------------------------------------------
    # Components
    # --------------------------------------------------------

    def get_components(self, obj):

        # IMPORTANT:
        # Normal payslip only shows components where
        # show_in_payslip=True

        # v1.56.1 (release checklist §16): read the prefetched rows of the list (two queries per payslip before – 7,500 payslips
        # took minutes); a single payslip without the prefetch reads them as before
        pf = getattr(obj, '_prefetched_objects_cache', {}) or {}
        if 'components' in pf:
            payslip_components = [c for c in obj.components.all() if c.component_id and c.component.show_in_payslip]
        else:
            payslip_components = (
                obj.components
                .filter(
                    component__show_in_payslip=True
                )
                .select_related('component')
            )

        payslip_components_data = PaySlipComponentSerializer(
            payslip_components,
            many=True
        ).data

        # Only active salary structure components
        # which are also visible in payslip
        epf = getattr(obj.employee, '_prefetched_objects_cache', {}) or {}
        # v1.62.0 speed: in a list the salary lines of an employee are read and serialised once (the same query and order
        # as before, but not again for each of the employee's payslips – Payslip approvals asked it ~280 times)
        ss_memo = None
        if self.parent is not None and isinstance(self.context, dict):
            ss_memo = self.context.setdefault('_payslip_ss', {})
        if ss_memo is not None and obj.employee_id in ss_memo:
            salary_structures_data = ss_memo[obj.employee_id]
        else:
            if 'salary_structures' in epf:
                salary_structures = [x for x in obj.employee.salary_structures.all() if x.is_active and x.component_id and x.component.show_in_payslip]
            else:
                salary_structures = (
                    obj.employee.salary_structures
                    .filter(
                        is_active=True,
                        component__show_in_payslip=True
                    )
                    .select_related('component')
                )

            salary_structures_data = (
                EmployeeSalaryStructureSerializer(
                    salary_structures,
                    many=True
                ).data
            )
            if ss_memo is not None:
                ss_memo[obj.employee_id] = salary_structures_data

        combined = []

        # Use component ID instead of component name
        component_ids = set()

        # ----------------------------------------------------
        # PayslipComponent
        # ----------------------------------------------------

        for pc in payslip_components_data:

            # We need component ID from actual object
            # rather than relying on serialized name
            pc_obj = next(
                (
                    item
                    for item in payslip_components
                    if item.id == pc['id']
                ),
                None
            )

            component_id = (
                pc_obj.component.id
                if pc_obj and pc_obj.component
                else None
            )

            combined.append({
                'id': pc['id'],
                'component_id': component_id,
                'component_name': pc['component_name'],
                'component_code': pc.get('component_code'),
                'component_type': pc['component_type'],
                'payslip_amount': pc['amount'],
                'structure_amount': None,
                'is_active': True,
                'date_created': None,
                'date_updated': None,
                'employee': str(obj.employee),
                'component': pc['component_name'],
                'show_in_payslip': True,
            })

            if component_id:
                component_ids.add(component_id)

        # ----------------------------------------------------
        # EmployeeSalaryStructure
        # ----------------------------------------------------

        for ss in salary_structures_data:

            # Your EmployeeSalaryStructureSerializer currently
            # returns component as a name.
            #
            # Therefore we keep the name matching here for
            # compatibility with your existing serializer.

            existing = next(
                (
                    item
                    for item in combined
                    if item['component_name'] == ss['component']
                ),
                None
            )

            if existing:

                existing['structure_amount'] = ss['amount']
                existing['is_active'] = ss['is_active']
                existing['date_created'] = ss['date_created']
                existing['date_updated'] = ss['date_updated']

            else:

                combined.append({
                    'id': ss['id'],
                    'component_id': None,
                    'component_name': ss['component'],
                    'component_code': None,
                    'component_type': ss['component_type'],
                    'payslip_amount': None,
                    'structure_amount': ss['amount'],
                    'is_active': ss['is_active'],
                    'date_created': ss['date_created'],
                    'date_updated': ss['date_updated'],
                    'employee': ss['employee'],
                    'component': ss['component'],
                    'show_in_payslip': True,
                })
        for item in combined:
                    payslip_amt = item.get('payslip_amount')
                    structure_amt = item.get('structure_amount')
        
                    if payslip_amt is not None:
                        item['amount'] = payslip_amt
                    elif structure_amt is not None:
                        item['amount'] = structure_amt
                    else:
                        item['amount'] = "0.00"
        
                # return combined
        return combined

class PayslipApprovalSerializer(serializers.ModelSerializer):
    request = PayslipSerializer(read_only=True)
    class Meta:
        model = PayslipApproval
        fields = '__all__'
# ============================================================
# CONFIRMED PAYSLIP SERIALIZER
# ============================================================

class PayslipConfirmedSerializer(serializers.ModelSerializer):

    payroll_run = PayrollRunSerializer(
        read_only=True
    )

    employee = serializers.StringRelatedField()

    components = serializers.SerializerMethodField()

    leave_details = PayslipLeaveSerializer(
        many=True,
        read_only=True
    )

    class Meta:
        model = Payslip
        fields = '__all__'

    # --------------------------------------------------------
    # Components
    # --------------------------------------------------------
    def get_components(self, obj):

        # Confirmed payslip also only shows
        # show_in_payslip=True

        # v1.56.1 (release checklist §16): read the prefetched rows of the list (two queries per payslip before – 7,500 payslips
        # took minutes); a single payslip without the prefetch reads them as before
        pf = getattr(obj, '_prefetched_objects_cache', {}) or {}
        if 'components' in pf:
            payslip_components = [c for c in obj.components.all() if c.component_id and c.component.show_in_payslip]
        else:
            payslip_components = (
                obj.components
                .filter(
                    component__show_in_payslip=True
                )
                .select_related('component')
            )

        payslip_components_data = PaySlipComponentSerializer(
            payslip_components,
            many=True
        ).data

        epf = getattr(obj.employee, '_prefetched_objects_cache', {}) or {}
        # v1.62.0 speed: in a list the salary lines of an employee are read and serialised once (the same query and order
        # as before, but not again for each of the employee's payslips – Payslip approvals asked it ~280 times)
        ss_memo = None
        if self.parent is not None and isinstance(self.context, dict):
            ss_memo = self.context.setdefault('_payslip_ss', {})
        if ss_memo is not None and obj.employee_id in ss_memo:
            salary_structures_data = ss_memo[obj.employee_id]
        else:
            if 'salary_structures' in epf:
                salary_structures = [x for x in obj.employee.salary_structures.all() if x.is_active and x.component_id and x.component.show_in_payslip]
            else:
                salary_structures = (
                    obj.employee.salary_structures
                    .filter(
                        is_active=True,
                        component__show_in_payslip=True
                    )
                    .select_related('component')
                )

            salary_structures_data = (
                EmployeeSalaryStructureSerializer(
                    salary_structures,
                    many=True
                ).data
            )
            if ss_memo is not None:
                ss_memo[obj.employee_id] = salary_structures_data

        combined = []

        # ----------------------------------------------------
        # Payslip Components
        # ----------------------------------------------------

        for pc in payslip_components_data:

            combined.append({
                'id': pc['id'],
                'component_name': pc['component_name'],
                'component_code': pc.get('component_code'),
                'component_type': pc['component_type'],
                'payslip_amount': pc['amount'],
                'structure_amount': None,
                'is_active': True,
                'date_created': None,
                'date_updated': None,
                'employee': str(obj.employee),
                'component': pc['component_name'],
                'show_in_payslip': True,
            })

        # ----------------------------------------------------
        # Salary Structure
        # ----------------------------------------------------

        for ss in salary_structures_data:

            existing = next(
                (
                    item
                    for item in combined
                    if item['component_name'] == ss['component']
                ),
                None
            )

            if existing:

                existing['structure_amount'] = ss['amount']
                existing['is_active'] = ss['is_active']
                existing['date_created'] = ss['date_created']
                existing['date_updated'] = ss['date_updated']

            else:

                combined.append({
                    'id': ss['id'],
                    'component_name': ss['component'],
                    'component_code': None,
                    'component_type': ss['component_type'],
                    'payslip_amount': None,
                    'structure_amount': ss['amount'],
                    'is_active': ss['is_active'],
                    'date_created': ss['date_created'],
                    'date_updated': ss['date_updated'],
                    'employee': ss['employee'],
                    'component': ss['component'],
                    'show_in_payslip': True,
                })

        # ----------------------------------------------------
        # Merge into single "amount" field
        # ----------------------------------------------------

        for item in combined:
            payslip_amt = item.get('payslip_amount')
            structure_amt = item.get('structure_amount')

            if payslip_amt is not None:
                item['amount'] = payslip_amt
            elif structure_amt is not None:
                item['amount'] = structure_amt
            else:
                item['amount'] = "0.00"

        return combined
    


# ============================================================
# DETAILED PAYROLL COMPONENT SERIALIZER
#
# This one intentionally DOES NOT filter show_in_payslip.
# ============================================================

class DetailedPayrollComponentSerializer(
    serializers.ModelSerializer
):

    component_name = serializers.CharField(
        source='component.name',
        read_only=True
    )

    component_code = serializers.CharField(
        source='component.code',
        read_only=True
    )

    component_type = serializers.CharField(
        source='component.get_component_type_display',
        read_only=True
    )

    payroll_category = serializers.CharField(
        source='component.payroll_category',
        read_only=True
    )

    payroll_category_display = serializers.CharField(
        source='component.get_payroll_category_display',
        read_only=True
    )

    component_value_type = serializers.CharField(
        source='component.component_value_type',
        read_only=True
    )

    show_in_payslip = serializers.BooleanField(
        source='component.show_in_payslip',
        read_only=True
    )

    formula = serializers.CharField(
        source='component.formula',
        read_only=True
    )

    class Meta:
        model = PayslipComponent

        fields = [
            'id',

            'component_name',
            'component_code',

            'component_type',

            'payroll_category',
            'payroll_category_display',

            'component_value_type',

            'formula',

            'amount',

            'show_in_payslip',
        ]


# ============================================================
# DETAILED PAYROLL REPORT SERIALIZER
#
# This returns ALL components.
#
# show_in_payslip=True
# show_in_payslip=False
#
# Both are returned.
# ============================================================

class DetailedPayslipSerializer(
    serializers.ModelSerializer
):

    payroll_run = PayrollRunSerializer(
        read_only=True
    )

    employee_code = serializers.CharField(
        source='employee.emp_code',
        read_only=True
    )

    employee_name = serializers.SerializerMethodField()

    employee_category = serializers.SerializerMethodField()

    components = serializers.SerializerMethodField()

    leave_balances = serializers.SerializerMethodField()

    leave_details = PayslipLeaveSerializer(
        many=True,
        read_only=True
    )

    currency_details = serializers.SerializerMethodField()

    class Meta:
        model = Payslip

        fields = [
            'id',

            'payroll_run',

            'employee',
            'employee_code',
            'employee_name',
            'employee_category',

            # Salary totals
            'gross_salary',
            'total_additions',
            'total_deductions',
            'net_salary',

            # Attendance
            'total_working_days',
            'days_worked',
            'pro_rata_adjustment',
            'arrears',

            # ALL salary components
            'components',

            # Leave
            'leave_balances',
            'leave_details',

            # Status
            'status',
            'created_at',

            # Currency
            'currency_details',
        ]

    # --------------------------------------------------------
    # Employee name
    # --------------------------------------------------------

    def get_employee_name(self, obj):

        employee = obj.employee

        first_name = (
            employee.emp_first_name
            or ''
        )

        last_name = (
            employee.emp_last_name
            or ''
        )

        return f"{first_name} {last_name}".strip()

    # --------------------------------------------------------
    # Employee category
    # --------------------------------------------------------

    def get_employee_category(self, obj):

        employee = obj.employee

        category = getattr(
            employee,
            'emp_ctgry_id',
            None
        )

        if not category:
            return None

        try:
            return category.ctgry_title
        except AttributeError:
            return str(category)

    # --------------------------------------------------------
    # ALL Components
    # --------------------------------------------------------

    def get_components(self, obj):

        # IMPORTANT:
        #
        # NO show_in_payslip FILTER HERE.
        #
        # This API returns:
        #
        # Basic
        # Housing
        # Transport
        # Gratuity
        # Leave Salary
        # Air Ticket
        # etc.

        components = (
            obj.components
            .select_related('component')
            .all()
        )

        return DetailedPayrollComponentSerializer(
            components,
            many=True
        ).data

    # --------------------------------------------------------
    # Leave balances
    # --------------------------------------------------------

    def get_leave_balances(self, obj):

        balances = (
            emp_leave_balance.objects
            .filter(
                employee=obj.employee
            )
            .select_related('leave_type')
            .order_by('leave_type')
        )

        return PayrollLeaveBalanceSerializer(
            balances,
            many=True
        ).data

    # --------------------------------------------------------
    # Currency
    # --------------------------------------------------------

    def get_currency_details(self, obj):

        request = self.context.get("request")

        if (
            request
            and hasattr(request, "tenant")
            and request.tenant.currency
        ):

            currency = request.tenant.currency

            return {
                "currency_name": currency.currency_name,
                "currency_code": currency.currency_code,
                "symbol": currency.symbol
            }

        return None
# class PaySlipComponentSerializer(serializers.ModelSerializer):
#     component_name = serializers.CharField(source='component.name', read_only=True)
#     component_type = serializers.CharField(source='component.get_component_type_display', read_only=True)

#     class Meta:
#         model = PayslipComponent
#         fields = ['id', 'component_name', 'component_type', 'amount']

# class PayslipLeaveSerializer(serializers.ModelSerializer):
#     leave_type_name = serializers.CharField(
#         source="leave_type.leave_type", read_only=True
#     )

#     class Meta:
#         model = PayslipLeave
#         fields = ["leave_type", "leave_type_name", "days"]
        
# class EmployeeBankSerializer(serializers.ModelSerializer):
#     class Meta:
#         model = EmployeeBankDetail
#         fields = "__all__"

# class EmployeePayslipSerializer(serializers.ModelSerializer):
#     emp_bank =  EmployeeBankSerializer(
#         many=True,
#         read_only=True,
#         source="bank_details"
#     )

#     loan_requests = LoanApplicationSerializer(
#         many=True,
#         read_only=True,
#         source="loan"
#     )

#     leave_requests = LeaveRequestSerializer(
#         many=True,
#         read_only=True,
#         source="employee_leave_request_set"
#     )

#     leave_balance = EmployeeLeaveBalanceSerializer(
#         many=True,
#         read_only=True,
#         source="emp_leave_balance_set"
#     )

#     overtime = EmployeeOvertimeSerializer(
#         many=True,
#         read_only=True,
#         source="employeeovertime_set"
#     )

#     class Meta:
#         model = emp_master
#         fields = "__all__"

# class PayslipSerializer(serializers.ModelSerializer):
#     currency_details = serializers.SerializerMethodField()
#     payroll_run = PayrollRunSerializer(read_only=True)
#     employee = serializers.StringRelatedField()
#     components = serializers.SerializerMethodField()
#     currency_details = serializers.SerializerMethodField()
#     employee_details = EmployeePayslipSerializer(source="employee",read_only=True)
#     unpaid_leave_days = serializers.SerializerMethodField()

#     class Meta:
#         model = Payslip
#         fields = '__all__'
#     def get_unpaid_leave_days(self, obj):
#         from calendars .models import employee_leave_request
#         from django.db.models import Sum
#         payroll = obj.payroll_run

#         if (
#             not payroll
#             or not payroll.attendance_start_date
#             or not payroll.attendance_end_date
#         ):
#             return 0

#         total = (
#             employee_leave_request.objects.filter(
#                 employee_id=obj.employee_id,
#                 status="approved",
#                 leave_type__name__iexact="Unpaid Leave",   # <-- filter by name
#                 start_date__lte=payroll.attendance_end_date,
#                 end_date__gte=payroll.attendance_start_date,
#             )
#             .aggregate(total=Sum("number_of_days"))
#         )
#         return total["total"] or 0

    
#     def get_currency_details(self, obj):
#         request = self.context.get("request")
#         if request and hasattr(request, "tenant") and request.tenant.currency:
#             currency = request.tenant.currency
#             return {
#                 "currency_name": currency.currency_name,
#                 "currency_code": currency.currency_code,
#                 "symbol": currency.symbol
#             }
#         return None
#     def get_components(self, obj):
#         # Fetch PayslipComponent data
#         payslip_components = PaySlipComponentSerializer(
#             obj.components.all(), many=True
#         ).data

#         # Fetch EmployeeSalaryStructure data
#         salary_structures = EmployeeSalaryStructureSerializer(
#             obj.employee.salary_structures.filter(is_active=True), many=True
#         ).data

#         # Combine data into a single list
#         combined = []
#         component_names = set()

#         # Process PayslipComponent entries
#         for pc in payslip_components:
#             combined.append({
#                 'id': pc['id'],
#                 'component_name': pc['component_name'],
#                 'component_type': pc['component_type'],
#                 'payslip_amount': pc['amount'],
#                 'structure_amount': None,
#                 'is_active': None,
#                 'date_created': None,
#                 'date_updated': None,
#                 'employee': str(obj.employee),
#                 'component': pc['component_name']
#             })
#             component_names.add(pc['component_name'])

#         # Process EmployeeSalaryStructure entries
#         for ss in salary_structures:
#             if ss['component'] in component_names:
#                 # Update existing component with structure data
#                 for item in combined:
#                     if item['component_name'] == ss['component']:
#                         item['structure_amount'] = ss['amount']
#                         item['is_active'] = ss['is_active']
#                         item['date_created'] = ss['date_created']
#                         item['date_updated'] = ss['date_updated']
#                         break
#             else:
#                 # Add new component from salary structure
#                 combined.append({
#                     'id': ss['id'],
#                     'component_name': ss['component'],
#                     'component_type': ss['component_type'],
#                     'payslip_amount': None,
#                     'structure_amount': ss['amount'],
#                     'is_active': ss['is_active'],
#                     'date_created': ss['date_created'],
#                     'date_updated': ss['date_updated'],
#                     'employee': ss['employee'],
#                     'component': ss['component']
#                 })

#         return combined

# class PayslipConfirmedSerializer(serializers.ModelSerializer):
#     payroll_run = PayrollRunSerializer(read_only=True)
#     employee = serializers.StringRelatedField()
#     components = serializers.SerializerMethodField()

#     class Meta:
#         model = Payslip
#         fields = '__all__'
#     def get_components(self, obj):
#         # Fetch PayslipComponent data
#         payslip_components = PaySlipComponentSerializer(
#             obj.components.all(), many=True
#         ).data

#         # Fetch EmployeeSalaryStructure data
#         salary_structures = EmployeeSalaryStructureSerializer(
#             obj.employee.salary_structures.filter(is_active=True), many=True
#         ).data

#         # Combine data into a single list
#         combined = []
#         component_names = set()

#         # Process PayslipComponent entries
#         for pc in payslip_components:
#             combined.append({
#                 'id': pc['id'],
#                 'component_name': pc['component_name'],
#                 'component_type': pc['component_type'],
#                 'payslip_amount': pc['amount'],
#                 'structure_amount': None,
#                 'is_active': None,
#                 'date_created': None,
#                 'date_updated': None,
#                 'employee': str(obj.employee),
#                 'component': pc['component_name']
#             })
#             component_names.add(pc['component_name'])

#         # Process EmployeeSalaryStructure entries
#         for ss in salary_structures:
#             if ss['component'] in component_names:
#                 # Update existing component with structure data
#                 for item in combined:
#                     if item['component_name'] == ss['component']:
#                         item['structure_amount'] = ss['amount']
#                         item['is_active'] = ss['is_active']
#                         item['date_created'] = ss['date_created']
#                         item['date_updated'] = ss['date_updated']
#                         break
#             else:
#                 # Add new component from salary structure
#                 combined.append({
#                     'id': ss['id'],
#                     'component_name': ss['component'],
#                     'component_type': ss['component_type'],
#                     'payslip_amount': None,
#                     'structure_amount': ss['amount'],
#                     'is_active': ss['is_active'],
#                     'date_created': ss['date_created'],
#                     'date_updated': ss['date_updated'],
#                     'employee': ss['employee'],
#                     'component': ss['component']
#                 })

#         return combined
V16711_RULE_FIELDS = ('min_service_months', 'not_in_probation', 'max_times_basic', 'max_instalment_pct', 'no_leavers', 'open_loans', 'interest',
                      'interest_rate', 'guarantor')


class LoanTypeSerializer(serializers.ModelSerializer):
    # v1.67.11 (loans, items 111, 112): the loan type's eligibility, profit and guarantor rules – kept in PayrollPlus.LoanTypeRule
    min_service_months = serializers.IntegerField(required=False, allow_null=True, write_only=True)
    not_in_probation = serializers.BooleanField(required=False, write_only=True)
    max_times_basic = serializers.DecimalField(max_digits=7, decimal_places=2, required=False, allow_null=True, write_only=True)
    max_instalment_pct = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True, write_only=True)
    no_leavers = serializers.BooleanField(required=False, write_only=True)
    open_loans = serializers.CharField(required=False, allow_blank=True, write_only=True)
    interest = serializers.CharField(required=False, allow_blank=True, write_only=True)
    interest_rate = serializers.DecimalField(max_digits=6, decimal_places=3, required=False, allow_null=True, write_only=True)
    guarantor = serializers.CharField(required=False, allow_blank=True, write_only=True)

    class Meta:
        model = LoanType
        fields = '__all__'
    def validate(self, attrs):
        loan_type=attrs.get("loan_type")
        loan = LoanType.objects.filter(loan_type__iexact=str(loan_type or '').strip())   # v1.67.16: case and spaces do not make a second type
        if self.instance:
            loan=loan.exclude(id=self.instance.id)
        if loan.exists():
            from Translations.i18n import tr as _tr
            # v1.67.16 (bug list 11/11 item 16): the message was "{'X is already exists.'}" (a set printed as text), with no field
            raise serializers.ValidationError({'loan_type': _tr('A loan type "{0}" already exists.', str(loan_type).strip())})
        # v1.67.11 (loans, item 110): the highest amount and the months are limits the loan requests are checked against
        if 'max_amount' in attrs and (attrs['max_amount'] is None or attrs['max_amount'] <= 0):
            from Translations.i18n import tr as _tr
            raise serializers.ValidationError({'max_amount': _tr('Enter the highest amount of a loan of this type (more than 0).')})
        if 'repayment_period' in attrs and (attrs['repayment_period'] is None or attrs['repayment_period'] <= 0):
            from Translations.i18n import tr as _tr
            raise serializers.ValidationError({'repayment_period': _tr('Enter the longest repayment period in months (1 or more).')})
        return attrs

    def _v16711_save(self, instance, rule):
        if not rule:
            return
        try:
            from PayrollPlus import lending as L
        except ImportError:
            return
        try:
            L.save_rule(instance.pk, rule)
        except L.LendError as e:
            raise serializers.ValidationError(e.problems and {k: e.message for k in e.problems} or {'detail': e.message})

    def create(self, validated_data):
        from django.db import transaction as _tx
        rule = {k: validated_data.pop(k) for k in V16711_RULE_FIELDS if k in validated_data}
        with _tx.atomic():
            inst = super().create(validated_data)
            self._v16711_save(inst, rule)
        return inst

    def update(self, instance, validated_data):
        from django.db import transaction as _tx
        rule = {k: validated_data.pop(k) for k in V16711_RULE_FIELDS if k in validated_data}
        with _tx.atomic():
            inst = super().update(instance, validated_data)
            self._v16711_save(inst, rule)
        return inst

    def to_representation(self, instance):
        rep = super(LoanTypeSerializer, self).to_representation(instance)
        rep['branch'] = [
            branch.branch_name
            for branch in instance.branch.all()
        ]
        try:   # v1.67.11 (loans)
            from PayrollPlus.lending import rule_dict
            rep.update(rule_dict(instance.pk))
        except Exception:
            pass
        return rep

# class LoanApplicationSerializer(serializers.ModelSerializer):
#     class Meta:
#         model = LoanApplication
#         fields = '__all__'
#     def to_representation(self, instance):
#         rep = super(LoanApplicationSerializer, self).to_representation(instance)
#         if instance.employee:
#             rep['employee'] =instance.employee.emp_code
#         if instance.loan_type:
#             rep['loan_type'] =instance.loan_type.loan_type
#         if instance.branch:
#             rep['branch'] =instance.branch.branch_name
#         return rep
#     def validate(self, data):
#         email_config = EmailConfiguration.objects.filter(is_active=True).first()
#         if not email_config:
#                 raise serializers.ValidationError({
#                     "email_configuration": "No active email configuration found. Please configure and activate an email configuration."
#                 })
#         if not email_config.email_host_user:
#                 raise serializers.ValidationError({
#                     "email_configuration": "Email username is not configured."
#                 })
#         if not email_config.email_host_password:
#                 raise serializers.ValidationError({
#                     "email_configuration": "Email password is not configured."
#                       })
#         loan_type = data.get('loan_type')
#         employee = data.get('employee')

#         # ---------------- BASIC CHECKS ----------------
#         if not loan_type:
#             raise serializers.ValidationError({
#                 "loan_type": "Loan type is required."
#             })

#         if not employee:
#             raise serializers.ValidationError({
#                 "employee": "Employee is required."
#             })

#         # ---------------- SAFE BRANCH ACCESS ----------------
#         branch = getattr(employee, "emp_branch_id", None)

#         if not branch:
#             raise serializers.ValidationError({
#                 "employee": "Employee branch is not assigned."
#             })

#         # ---------------- GET WORKFLOW ----------------
#         workflow = LoanApprovalWorkflow.objects.filter(
#             loan_type=loan_type,
#             branch=branch
#         ).first()

#         # ✅ FIX 1: fallback if branch-based not found
#         if not workflow:
#             workflow = LoanApprovalWorkflow.objects.filter(
#                 loan_type=loan_type
#             ).first()

#         if not workflow:
#             raise serializers.ValidationError({
#                 "loan_type": "Approval workflow is not configured for this loan type."
#             })

#         approval_type = workflow.approval_type

#         # ---------------- GET FIRST LEVEL ----------------
#         first_level = workflow.loan_levels.order_by('level').first()

#         # ✅ FIX 2: only enforce level for multi approval
#         if approval_type == 'multi_approval' and not first_level:
#             raise serializers.ValidationError({
#                 "loan_type": "Approval levels are not configured."
#             })

#         # ---------------- REPORTING MANAGER ----------------
#         if approval_type == 'reporting_manager':
#             if not getattr(employee, "emp_reporting_manager", None):
#                 raise serializers.ValidationError({
#                     "employee": "This employee does not have a reporting manager assigned."
#                 })

#         # ---------------- MULTI APPROVAL ----------------
#         if approval_type == 'multi_approval':
#             if not first_level.approver:
#                 raise serializers.ValidationError({
#                     "loan_type": f"Approver is not configured for level {first_level.level}."
#                 })

#         return data
class LoanRepaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = LoanRepayment
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(LoanRepaymentSerializer, self).to_representation(instance)
        if instance.loan:
            rep['loan'] =instance.loan.loan_type.loan_type
        return rep
class LoanApprovalLevelsSerializer(serializers.ModelSerializer):
    class Meta:
        model = LoanApprovalLevels
        fields = [
            "id",
            "level",
            "role",
            "approver",
            "escalate_to",
            "escalate_after_days",
            "escalate_after_hours",
            "escalate_after_minutes",
        ]
        read_only_fields = ('workflow',)
    def to_representation(self, instance):
        rep = super(LoanApprovalLevelsSerializer, self).to_representation(instance)
        if instance.approver:
            rep['approver'] =instance.approver.username
        return rep

class LoanApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = LoanApprovalLevelsSerializer(source='loan_levels', many=True)

    class Meta:
        model = LoanApprovalWorkflow
        fields = '__all__'

    def create(self, validated_data):
        # ✅ FIX: use source name
        levels_data = validated_data.pop('loan_levels', [])
        branches = validated_data.pop('branch', [])

        replace_existing_workflows(LoanApprovalWorkflow, branches, loan_type=validated_data.get('loan_type'))  # latest configuration wins
        workflow = LoanApprovalWorkflow.objects.create(**validated_data)

        if branches:
            workflow.branch.set(branches)

        # ---------------- MULTI APPROVAL ----------------
        if workflow.approval_type == 'multi_approval':

            for level_data in levels_data:
                level_data.pop('workflow', None)

                LoanApprovalLevels.objects.create(
                    workflow=workflow,
                    **level_data
                )

        # ---------------- NO APPROVAL ----------------
        elif workflow.approval_type == 'no_approval':

            LoanApprovalLevels.objects.create(
                workflow=workflow,
                level=1,
                role='Auto Level',
                approver=None
            )

        # ---------------- REPORTING MANAGER ----------------
        elif workflow.approval_type == 'reporting_manager':

            # the approver is each applicant's own reporting manager, resolved when the loan is requested
            LoanApprovalLevels.objects.create(
                workflow=workflow,
                level=1,
                role='Reporting Manager',
                approver=None
            )

        return workflow

    def update(self, instance, validated_data):
        # ✅ FIX: use source name
        levels_data = validated_data.pop('loan_levels', None)
        branches = validated_data.pop('branch', None)

        instance.approval_type = validated_data.get(
            'approval_type',
            instance.approval_type
        )

        instance.loan_type = validated_data.get(
            'loan_type',
            instance.loan_type
        )

        instance.save()

        if branches is not None:
            instance.branch.set(branches)

        # ---------------- RESET LEVELS ----------------
        instance.loan_levels.all().delete()

        # ---------------- MULTI APPROVAL ----------------
        if instance.approval_type == 'multi_approval':

            if levels_data is not None:

                for level_data in levels_data:
                    level_data.pop('workflow', None)

                    LoanApprovalLevels.objects.create(
                        workflow=instance,
                        **level_data
                    )

        # ---------------- NO APPROVAL ----------------
        elif instance.approval_type == 'no_approval':

            LoanApprovalLevels.objects.create(
                workflow=instance,
                level=1,
                role='Auto Level',
                approver=None
            )

        # ---------------- REPORTING MANAGER ----------------
        elif instance.approval_type == 'reporting_manager':

            reporting_manager = None

            request = self.context.get('request')

            if request and hasattr(request.user, 'employee'):
                reporting_manager = request.user.employee.reporting_manager

            LoanApprovalLevels.objects.create(
                workflow=instance,
                level=1,
                role='Reporting Manager',
                approver=reporting_manager
            )

        return instance
    
    def to_representation(self, instance):
        rep = super( LoanApprovalWorkflowSerializer, self).to_representation(instance)
        # if instance.branch.exists():
        rep['branch'] = [b.branch_name for b in instance.branch.all()]
        if instance.loan_type:
             rep['loan_type'] =instance.loan_type.loan_type
        return rep
    
class LoanApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()

    class Meta:
        model = LoanApproval
        fields = '__all__'

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }
    

    def to_representation(self, instance):
        rep = super(LoanApprovalSerializer, self).to_representation(instance)
        if instance.loan_request:
            rep['loan_request'] =instance.loan_request.document_number
        if instance.employee_id:
            try:
                emp = emp_master.objects.get(id=instance.employee_id)
                rep['employee_id'] = emp.emp_code
            except emp_master.DoesNotExist:
                rep['employee_id'] = None
        if instance.loan_request:
            rep['document_number']= getattr(instance.loan_request,'document_number')
        if instance.deligate_to:
            rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None
        if instance.approver:
            rep['approver'] = instance.approver.username
        return rep
    
    
class SIFSerializer(serializers.Serializer):
    payroll_run_id = serializers.IntegerField()
    department_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True
    )
    employee_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True
    )
    branch_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True
    )
    def validate_payroll_run_id(self, value):
        if not PayrollRun.objects.filter(id=value).exists():
            raise serializers.ValidationError("Invalid PayrollRun ID")
        return value
    def generate_sif_data(self):
        """v1.15.1: one EDR per payslip of the run that is paid (not rejected, no approval step waiting), with the payslip's
        net pay split into fixed / variable income and the leave days of the month. Before, the amounts came from the salary
        structure (not what payroll paid: no unpaid leave, overtime, loans …), the variable part crashed (is_fixed no longer
        exists), "Days on Leave" was missing and an employee who left in the month was not paid."""
        payroll_run = PayrollRun.objects.get(id=self.validated_data['payroll_run_id'])
        slips = payroll_run.payslips.select_related('employee').order_by('employee__emp_code')
        branch_ids = self.validated_data.get("branch_ids", [])
        if branch_ids:   # v1.73.24: the WPS branch (working branch, or the visa branch – Payroll controls)
            try:
                from PayrollPlus.bankfiles import wps_branch_q
                slips = slips.filter(wps_branch_q(branch_ids))
            except ImportError:
                slips = slips.filter(employee__emp_branch_id__in=branch_ids)
        department_ids = self.validated_data.get("department_ids", [])
        if department_ids:
            slips = slips.filter(employee__emp_dept_id__in=department_ids)
        employee_ids = self.validated_data.get("employee_ids", [])
        if employee_ids:
            slips = slips.filter(employee_id__in=employee_ids)

        month, year = payroll_run.month, payroll_run.year
        last_day = calendar.monthrange(year, month)[1]
        pay_start_date = f"{year}-{month:02d}-01"
        pay_end_date = f"{year}-{month:02d}-{last_day}"
        try:   # v1.20.2: Payroll controls → pay period of the WPS file
            from PayrollPlus.models import PayrollPlusSettings as _PPS
            _wps_cycle = _PPS.get().wps_period == 'attendance'
        except Exception:
            _wps_cycle = False

        sif_data = []
        total_salary = Decimal("0.00")
        skipped_employees = []

        for ps in slips:
            employee = ps.employee
            if (ps.status or '').lower() == 'rejected':
                skipped_employees.append({"emp_code": employee.emp_code, "reason": "Payslip was rejected"})
                continue
            if ps.approvals.filter(status='Pending').exists():
                skipped_employees.append({"emp_code": employee.emp_code, "reason": "Payslip is waiting for approval"})
                continue
            # v1.67.19: employees paid in cash, by cheque or by a non-WPS bank transfer are not in the WPS file
            try:
                from PayrollPlus.paysplit import main_method as _main_method
                _mode = _main_method(employee.pk)
            except Exception:   # noqa: BLE001
                _mode = 'wps'
            if _mode in ('cash', 'cheque', 'bank_transfer'):
                skipped_employees.append({"emp_code": employee.emp_code,
                                          "reason": {"cash": "Paid in cash", "cheque": "Paid by cheque"}.get(_mode, "Paid by bank transfer (non-WPS)")})
                continue
            # ✅ Get the employee’s active bank detail
            bank_detail = employee.bank_details.filter(is_active=True).first()
            if not bank_detail:
                skipped_employees.append({
                    "emp_code": employee.emp_code,
                    "reason": "Missing or inactive bank details"
                })
                continue

            # ✅ Person ID validation
            if not employee.person_id or len(employee.person_id) != 14:
                skipped_employees.append({
                    "emp_code": employee.emp_code,
                    "reason": "Invalid or missing Person ID (14 digits required)"
                })
                continue

            # ✅ Routing code validation
            if not bank_detail.route_code or len(bank_detail.route_code) != 9:
                skipped_employees.append({
                    "emp_code": employee.emp_code,
                    "reason": "Invalid or missing Routing Code (9 digits required)"
                })
                continue

            # ✅ IBAN validation – v1.20.2: or the 16-digit salary card of an exchange house (WPS agent), kept as the account number
            _acct = bank_detail.iban_number if bank_detail.iban_number and len(bank_detail.iban_number) == 23 else None
            if _acct is not None:   # v1.106.7 the check digits too – the bank rejects the whole file for one wrong IBAN (the employee page marked it ✗)
                try:
                    from EmployeeProfile.validators import iban_mod97_ok as _ibok
                    if not _ibok(str(_acct).upper()):
                        skipped_employees.append({"emp_code": employee.emp_code,
                                                  "reason": "IBAN check digits are wrong – copy it again from the bank letter"})
                        continue
                except (ImportError, ValueError):
                    pass
            if _acct is None and bank_detail.account_number and str(bank_detail.account_number).isdigit() and len(str(bank_detail.account_number)) == 16:
                _acct = str(bank_detail.account_number)
            if _acct is None:
                skipped_employees.append({
                    "emp_code": employee.emp_code,
                    "reason": "Invalid or missing IBAN (23 characters) or salary card number (16 digits)"
                })
                continue

            # ✅ net pay of the payslip: variable = additions of variable components (overtime, encashment, expenses …), fixed = the rest
            net = max(Decimal(str(ps.net_salary or 0)), Decimal("0.00"))
            try:   # v1.62.11 (item 228): a held salary is not paid this month – the file pays net − held, a fully held one is left out
                from PayrollPlus.payctl import held_amount as _v16211_held
                _held = _v16211_held(ps)
            except ImportError:
                _held = Decimal("0.00")
            try:   # v1.63.0 (item 27): a split salary – the file pays the WPS portion (held salary off the main portion first)
                from PayrollPlus.paysplit import wps_amount as _v1630_wps
                _v1630_amt, _v1630_split = _v1630_wps(ps, net, _held)
            except ImportError:
                _v1630_amt, _v1630_split = max(net - _held, Decimal("0.00")), None
            if _v1630_split is not None:
                net = _v1630_amt
                if net == 0:
                    skipped_employees.append({"emp_code": employee.emp_code, "reason": ("Salary held (Payroll › Hold / release salary)" if _held > 0
                                                                                      else "Salary paid outside WPS (salary split)")})
                    continue
            elif _held > 0:
                net = max(net - _held, Decimal("0.00"))
                if net == 0:
                    skipped_employees.append({"emp_code": employee.emp_code, "reason": "Salary held (Payroll › Hold / release salary)"})
                    continue
            variable_income = Decimal("0.00")
            for pc in ps.components.select_related('component'):
                c = pc.component
                if c.show_in_payslip and c.component_type == 'addition' and c.component_value_type == 'variable':
                    variable_income += Decimal(str(pc.amount or 0))
            variable_income = min(max(variable_income, Decimal("0.00")), net)
            fixed_income = net - variable_income
            leave_days = sum((Decimal(str(x.days or 0)) for x in ps.leave_details.all()), Decimal("0"))

            total_salary += fixed_income + variable_income

            # v1.20.2: the pay period is the salary month, or the run's attendance cycle (e.g. 26 Aug – 25 Sep) when Payroll controls
            # say so; from the joining date / to the last working day for joiners and leavers; days = the days of that period (was 30)
            _ps0, _pe0 = _date.fromisoformat(pay_start_date), _date.fromisoformat(pay_end_date)
            if _wps_cycle and payroll_run.attendance_start_date and payroll_run.attendance_end_date:
                _ps0, _pe0 = payroll_run.attendance_start_date, payroll_run.attendance_end_date
            if employee.emp_joined_date and employee.emp_joined_date > _ps0:
                _ps0 = employee.emp_joined_date
            try:
                from .signals import last_working_day as _lwd
                _l = _lwd(employee)
                if _l and _l < _pe0:
                    _pe0 = _l
            except Exception:
                pass
            row = {
                "Type": "EDR",
                "Person ID": employee.person_id,
                "Routing Code": bank_detail.route_code,
                "IBAN Number": _acct,
                "Pay Start Date": _ps0.isoformat(),
                "Pay End Date": _pe0.isoformat(),
                "Number of Days": max(0, (_pe0 - _ps0).days + 1),
                "Fixed Income": f"{fixed_income:.2f}",
                "Variable Income": f"{variable_income:.2f}",
                "Days on Leave": f"{leave_days.normalize():f}" if leave_days else "0",
            }
            sif_data.append(row)
        return sif_data, total_salary, skipped_employees
    
class AdvanceSalaryRequestSerializer(_ServerSetFields, serializers.ModelSerializer):
    # v1.107.17 (QA block 6): a new advance waits for its approval steps (status not from the client)
    currency_details = serializers.SerializerMethodField()
    # v1.67.11 (loans, item 115): the number of monthly instalments (PayrollPlus.AdvanceTerms)
    instalments = serializers.IntegerField(required=False, allow_null=True, write_only=True, min_value=1, max_value=24)
    class Meta:
        model = AdvanceSalaryRequest
        fields = '__all__'

    def validate_requested_on(self, value):
        """v1.107.10 (G5): the day the employee asked may not be in the future."""
        import datetime as _dt
        if value and value > _dt.date.today():
            raise serializers.ValidationError('The request date cannot be in the future.')
        return value

    def _v16711_check(self, data):
        """v1.67.11 (loans, item 115): % of the wage, one advance a month, instalments, not for leavers (on a new request; the amount
        of an edit is checked against the % again)."""
        try:
            from PayrollPlus import lending as L
        except ImportError:
            return data
        n = data.pop('instalments', None)
        emp = data.get('employee') or getattr(self.instance, 'employee', None)
        if emp is None:
            return data
        if self.instance is None:
            # v1.107.14: "one advance a month" goes by the month of Requested on (the advance's own month), not the day keyed in
            probs = L.check_advance(emp, data.get('requested_amount') or 0, n or 1, on=data.get('requested_on'))
        else:
            if n is None:
                n = L.adv_terms(self.instance.pk).instalments or 1
            _on = data.get('requested_on', self.instance.requested_on) or self.instance.created_at
            # an edit that moves the advance to another month is checked against that month too
            _moved = 'requested_on' in data and L._as_day(data.get('requested_on')) != L._as_day(self.instance.requested_on)
            probs = {k: v for k, v in L.check_advance(emp, data.get('requested_amount', self.instance.requested_amount), n,
                                                      exclude_pk=self.instance.pk, on=_on).items() if k in ('requested_amount', 'instalments')
                     and not (k == 'requested_amount' and 'One salary advance a month' in v and not _moved)}
        if probs:
            raise serializers.ValidationError(probs)
        self._v16711 = {'instalments': int(n or 1)}
        return data

    def save(self, **kwargs):
        inst = super().save(**kwargs)
        v = getattr(self, '_v16711', None)
        if v:
            try:
                from PayrollPlus.lending import adv_terms
                t = adv_terms(inst.pk)
                if t.requested_amount is None:
                    t.requested_amount = inst.requested_amount
                t.instalments = v['instalments']
                t.save()
            except ImportError:
                pass
        return inst
    def get_currency_details(self, obj):
        request = self.context.get("request")
        if request and hasattr(request, "tenant") and request.tenant.currency:
            currency = request.tenant.currency
            return {
                "currency_name": currency.currency_name,
                "currency_code": currency.currency_code,
                "symbol": currency.symbol
            }
        return None
    
    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        data = self._v16711_check(data)   # v1.67.11 (loans, item 115)
        employee = data.get('employee') or getattr(self.instance, 'employee', None)   # v1.67.11 (loans): a PATCH keeps the employee

        if not employee:
            raise serializers.ValidationError({
                "employee": "Employee is required."
            })

        # ✅ correct branch filtering
        workflow = AdvanceApprovalWorkflow.objects.filter(
            branch=employee.emp_branch_id
        ).first()

        if not workflow and __import__('ZeoAdmin.approval_defaults', fromlist=['x']).fill_missing():   # v1.88.0 (#203) no chain: "No approval" is made, never refused
            workflow = AdvanceApprovalWorkflow.objects.filter(
                branch=employee.emp_branch_id
            ).first()
        if not workflow:
            raise serializers.ValidationError({
                "workflow": "Approval workflow is not configured for this branch."
            })

        approval_type = workflow.approval_type

        # ---------------- NO APPROVAL ----------------
        if approval_type == 'no_approval':
            return data

        # ---------------- REPORTING MANAGER ----------------
        if approval_type == 'reporting_manager':
            if __import__('LeavePolicy.approvers', fromlist=['pick']).pick(getattr(employee, 'emp_reporting_manager', None), employee)[0] is None:   # v1.107.2: no reporting manager → branch HR → company HR → administrator (as leave), refused only when there is no one
                raise serializers.ValidationError({
                    "employee": "This employee does not have a reporting manager assigned."
                })
            return data

        # ---------------- MULTI APPROVAL ----------------
        if approval_type == 'multi_approval':

            first_level = workflow.advance_levels.order_by('level').first()

            if not first_level:
                raise serializers.ValidationError({
                    "approval_level": "Approval levels are not configured."
                })

            if not first_level.approver:
                raise serializers.ValidationError({
                    "approver": f"No approver configured for level {first_level.level}."
                })

        return data
    def to_representation(self, instance):
        rep = super().to_representation(instance)
         # ✅ employee code
        if instance.employee:
            rep['employee'] = instance.employee.emp_code
        if instance.branch:
            rep['branch']=instance.branch.branch_name
        try:   # v1.67.11 (loans): instalments, what is deducted and left, asked / approved amount, payout
            from PayrollPlus import lending as L
            t = L.adv_terms(instance.pk)
            rep['terms'] = {'instalments': t.instalments or 1, 'deducted': str(L.advance_taken(instance.pk)),
                            'left': str(L.advance_left(instance)) if instance.status not in ('Deducted', 'Rejected', 'Cancelled') else '0.00',
                            'requested_amount': str(t.requested_amount) if t.requested_amount is not None else None,
                            'approved_amount': str(t.approved_amount) if t.approved_amount is not None else None, 'payout': t.payout or {}}
        except Exception:
            pass
        return rep
    
class AdvanceSalaryApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()
    class Meta:
        model = AdvanceSalaryApproval
        fields = '__all__'

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }
    
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.request:
            rep['request'] = instance.request.document_number

        if instance.employee:
            rep['employee'] = instance.employee.emp_code

        if instance.approver:
            rep['approver'] = instance.approver.username

        if instance.deligate_to:
            rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None

        return rep

class AdvanceCommonWorkflowSerializer(serializers.ModelSerializer):
    approver = serializers.PrimaryKeyRelatedField(queryset=CustomUser.objects.all(),required=False,allow_null=True)
    
    class Meta:
        model = AdvanceCommonWorkflow
        fields = '__all__'
    def to_internal_value(self, data):
        data = data.copy()

        if data.get("approver") in [0, "0"]:
            data["approver"] = None

        return super().to_internal_value(data)

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        # ✅ Fix role
        if not instance.role:
            if instance.workflow.approval_type == 'reporting_manager':
                rep['role'] = "Reporting Manager"
            elif instance.workflow.approval_type == 'no_approval':
                rep['role'] = "Auto Approval"
            else:
                rep['role'] = "Approver"

        # ✅ No Approval
        if instance.workflow.approval_type == 'no_approval':
            rep['approver'] = None

        # ✅ Reporting Manager
        elif instance.workflow.approval_type == 'reporting_manager':

            employee = self.context.get('employee')

            if employee and getattr(employee, 'emp_reporting_manager', None):
                rep['approver'] = employee.emp_reporting_manager.username
            else:
                rep['approver'] = None

        # ✅ Multi Approval
        elif instance.approver:
            rep['approver'] = instance.approver.username

        return rep
class AdvanceApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = AdvanceCommonWorkflowSerializer(many=True,source='advance_levels',required=False)

    class Meta:
        model = AdvanceApprovalWorkflow
        fields = '__all__'

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.branch.exists():
            rep['branch'] = [b.branch_name for b in instance.branch.all()]

        return rep

    def create(self, validated_data):
        levels_data = validated_data.pop('advance_levels', [])
        branches = validated_data.pop('branch', [])

        replace_existing_workflows(AdvanceApprovalWorkflow, branches)  # latest configuration wins
        workflow = AdvanceApprovalWorkflow.objects.create(**validated_data)

        if branches:
            workflow.branch.set(branches)

        # ---------------- MULTI APPROVAL ----------------
        if workflow.approval_type == 'multi_approval':

            for level_data in levels_data:
                level_data.pop('workflow', None)

                AdvanceCommonWorkflow.objects.create(
                    workflow=workflow,
                    **level_data
                )

        # ---------------- NO APPROVAL ----------------
        elif workflow.approval_type == 'no_approval':

            AdvanceCommonWorkflow.objects.create(
                workflow=workflow,
                level=1,
                role='Auto Level',
                approver=None
            )

        # ---------------- REPORTING MANAGER ----------------
        elif workflow.approval_type == 'reporting_manager':

            reporting_manager = None

            request = self.context.get('request')

            if request and hasattr(request.user, 'employee'):
                reporting_manager = request.user.employee.reporting_manager

            AdvanceCommonWorkflow.objects.create(
                workflow=workflow,
                level=1,
                role='Reporting Manager',
                approver=reporting_manager
            )

        return workflow


    def update(self, instance, validated_data):
        levels_data = validated_data.pop('advance_levels', None)
        branches = validated_data.pop('branch', None)

        # ---------------- BASIC UPDATE ----------------
        instance.approval_type = validated_data.get(
            'approval_type',
            instance.approval_type
        )
        instance.save()

        # ---------------- BRANCH UPDATE ----------------
        if branches is not None:
            instance.branch.set(branches)

        # ---------------- LEVELS UPDATE (SAFE DIFF LOGIC) ----------------
        if levels_data is not None:

            # ✅ FIX 1: enforce single level rule for reporting_manager / no_approval
            if instance.approval_type in ['reporting_manager', 'no_approval']:
                levels_data = levels_data[:1]

            existing_levels = {
                lvl.id: lvl for lvl in instance.advance_levels.all()
            }

            incoming_ids = []

            for level_data in levels_data:
                level_id = level_data.get('id')

                # ================= UPDATE EXISTING LEVEL =================
                if level_id and level_id in existing_levels:

                    obj = existing_levels[level_id]

                    obj.level = level_data.get('level', obj.level)

                    # ✅ FIX 2 (keep consistent rule enforcement)
                    if instance.approval_type == 'no_approval':
                        obj.approver = None
                        obj.role = 'Auto Level'

                    elif instance.approval_type == 'reporting_manager':

                        reporting_manager = None

                        request = self.context.get('request')

                        if request and hasattr(request.user, 'employee'):
                            reporting_manager = request.user.employee.reporting_manager

                        obj.approver = reporting_manager
                        obj.role = 'Reporting Manager'

                    else:
                        obj.approver = level_data.get('approver', obj.approver)
                        obj.role = level_data.get('role', obj.role)

                    obj.escalate_to = level_data.get('escalate_to', obj.escalate_to)
                    obj.escalate_after_days = level_data.get('escalate_after_days', obj.escalate_after_days)
                    obj.escalate_after_hours = level_data.get('escalate_after_hours', obj.escalate_after_hours)
                    obj.escalate_after_minutes = level_data.get('escalate_after_minutes', obj.escalate_after_minutes)

                    obj.save()
                    incoming_ids.append(obj.id)

                # ================= CREATE NEW LEVEL =================
                else:
                    level_data.pop('workflow', None)

                    # ✅ FIX 3: enforce rule here too
                    if instance.approval_type == 'no_approval':

                        level_data['approver'] = None
                        level_data['role'] = 'Auto Level'

                    elif instance.approval_type == 'reporting_manager':

                        reporting_manager = None

                        request = self.context.get('request')

                        if request and hasattr(request.user, 'employee'):
                            reporting_manager = request.user.employee.reporting_manager

                        level_data['approver'] = reporting_manager
                        level_data['role'] = 'Reporting Manager'

                    new_obj = AdvanceCommonWorkflow.objects.create(
                        workflow=instance,
                        **level_data
                    )

                    incoming_ids.append(new_obj.id)

            # ================= DELETE REMOVED LEVELS =================
            instance.advance_levels.exclude(id__in=incoming_ids).delete()

        return instance

class PayslipApprovalSerializer(serializers.ModelSerializer):
    request = PayslipSerializer(read_only=True)
    class Meta:
        model = PayslipApproval
        fields = '__all__'
class PayslipCommonWorkflowSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayslipCommonWorkflow
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(PayslipCommonWorkflowSerializer, self).to_representation(instance)
        if instance.approver:  
            rep['approver'] = instance.approver.username 
        return rep
def _may_approve_payslips(user):
    """v1.107.2 (F-02): the approver's own login may approve payslips in the current company"""
    try:
        if user.is_superuser:
            return True
        from tenant_users.tenants.models import UserTenantPermissions
        from django.contrib.auth.models import Permission
        utp = UserTenantPermissions.objects.filter(profile=user).first()
        if utp is None:
            return False
        if utp.is_superuser:
            return True
        gids = list(utp.groups.values_list('id', flat=True))
        return Permission.objects.filter(group__id__in=gids, codename='change_payslipapproval').exists()
    except Exception:   # noqa: BLE001 – never block saving on a lookup error
        return True


class PayslipApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = PayslipCommonWorkflowSerializer(many=True,source='payslip_levels')
    # created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = PayslipApprovalWorkflow
        fields = '__all__'

    def validate(self, attrs):
        # v1.107.2 (F-02): an approver whose groups lack the payslip-approval right was accepted – the run then waited for ever
        # ("You do not have permission to change payslip approval" when that user pressed Approve). Refused when saving, naming
        # the user and the right to give.
        bad = []
        for lv in attrs.get('payslip_levels') or []:
            u = lv.get('approver')
            if u is not None and not _may_approve_payslips(u):
                bad.append(f"{lv.get('level')}: {getattr(u, 'username', u)}")
        if bad:
            raise serializers.ValidationError({'levels': 'These approvers cannot approve payslips – give their group the right '
                                               '"Can change payslip approval" (e.g. the Payroll Manager group), or choose another user. '
                                               'Level ' + '; level '.join(bad)})
        return attrs

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        if instance.branch.exists():
            rep['branch'] = [b.branch_name for b in instance.branch.all()]

        return rep

    def create(self, validated_data):
        levels_data = validated_data.pop('payslip_levels', [])

        branches = validated_data.pop('branch', [])
        replace_existing_workflows(PayslipApprovalWorkflow, branches)  # latest configuration wins
        workflow = PayslipApprovalWorkflow.objects.create(**validated_data)

        if branches:
            workflow.branch.set(branches)

        for level_data in levels_data:
            level_data.pop('workflow', None)

            PayslipCommonWorkflow.objects.create(
                workflow=workflow,
                **level_data
            )

        return workflow

    def update(self, instance, validated_data):
        levels_data = validated_data.pop('payslip_levels', None)
        branches = validated_data.pop('branch', None)

        instance.approval_type = validated_data.get(
            'approval_type',
            instance.approval_type
        )
        instance.save()

        if branches is not None:
            instance.branch.set(branches)

        if levels_data is not None:
            instance.payslip_levels.all().delete()

            for level_data in levels_data:
                level_data.pop('workflow', None)

                PayslipCommonWorkflow.objects.create(
                    workflow=instance,
                    **level_data
                )

        return instance
class AirTicketRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = AirTicketRule
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(AirTicketRuleSerializer, self).to_representation(instance)
        if instance.policy:  
            rep['policy'] = instance.policy.name 
        return rep

class AirTicketPolicySerializer(serializers.ModelSerializer):
    rules = AirTicketRuleSerializer(many=True, read_only=True)
    class Meta:
        model = AirTicketPolicy
        fields = '__all__'

    def validate_amount(self, v):   # v1.67.19 (field check): -5 was saved – the model's own check (clean) never ran through the API
        if v is not None and v <= 0:
            from Translations.i18n import tr
            raise serializers.ValidationError(tr('Amount must be greater than 0.'))
        return v

    def validate(self, data):
        # v1.66.0 (item 123): with Air ticket rules › "Two policies for the same employee" = refuse, an active policy whose country and
        # limits cross another active policy is refused (default 'first': saved as before)
        inst = getattr(self, 'instance', None)
        full = {k: data.get(k, getattr(inst, k, None) if inst is not None and k in ('country', 'is_active') else None)
                for k in ('country', 'is_active')}
        for k in ('eligible_departments', 'eligible_designations', 'eligible_categories', 'branch'):
            full[k] = data[k] if k in data else (list(getattr(inst, k).all()) if inst is not None else [])
        if full['is_active'] is None:
            full['is_active'] = True
        from PayrollPlus.air_policy import overlap_problem
        _why = overlap_problem(full, exclude_pk=getattr(inst, 'pk', None))
        if _why:
            raise serializers.ValidationError({'country': _why})
        return data
    def to_representation(self, instance):
        rep = super(AirTicketPolicySerializer, self).to_representation(instance)
        if instance.country:  
            rep['country'] = instance.country.country_name
        if instance.eligible_departments.exists():  
            rep['eligible_departments'] = [dept.dept_name for dept in instance.eligible_departments.all()]

        if instance.eligible_designations.exists():  
            rep['eligible_designations'] = [desg.desgntn_job_title for desg in instance.eligible_designations.all()]

        if instance.eligible_categories.exists():  
            rep['eligible_categories'] = [cat.ctgry_title for cat in instance.eligible_categories.all()]

        return rep
class AirTicketAllocationSerializer(serializers.ModelSerializer):
    # employee = serializers.PrimaryKeyRelatedField(queryset=emp_master.objects.all())
    # policy = serializers.PrimaryKeyRelatedField(queryset=AirTicketPolicy.objects.all())
    # allocated_by = serializers.PrimaryKeyRelatedField(queryset=emp_master.objects.all(), allow_null=True)

    class Meta:
        model = AirTicketAllocation
        fields = '__all__'
        extra_kwargs = {'remaining_amount': {'required': False, 'allow_null': True}}

    def validate(self, attrs):
        # F23: 'Amount Left' left empty means the full amount (as its help says) – it was saved as 0, the allocation showed
        # 'Used' and the employee could not ask for the ticket
        if self.instance is None and attrs.get('remaining_amount') in (None, '') or (self.instance is None and not attrs.get('remaining_amount') and attrs.get('amount')):
            attrs['remaining_amount'] = attrs.get('amount') or 0
        elif 'remaining_amount' in attrs and attrs['remaining_amount'] is None:
            attrs['remaining_amount'] = (self.instance.amount if self.instance else attrs.get('amount')) or 0
        return super().validate(attrs)

    def to_representation(self, instance):
        rep = super(AirTicketAllocationSerializer, self).to_representation(instance)
        if instance.policy:  
            rep['policy'] = instance.policy.name 
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code
        return rep
class AirTicketRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = AirTicketRequest
        fields = '__all__'
        # v1.107.2 (QA 14) no allocation: say why instead of "This field may not be null"
        extra_kwargs = {'allocation': {'error_messages': {
            'null': 'You have no air ticket entitlement to use yet – HR gives it under Payroll › Air tickets (by your air ticket policy).',
            'required': 'You have no air ticket entitlement to use yet – HR gives it under Payroll › Air tickets (by your air ticket policy).',
            'does_not_exist': 'This air ticket entitlement was not found – choose one of your own entitlements.'}}}
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.employee:
            rep['employee'] = instance.employee.emp_code

        if instance.allocation:
            rep['allocation'] = instance.allocation.policy.name
        
        if instance.branch:
            rep['branch'] = instance.branch.branch_name

        return rep

    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        employee = data.get('employee')
        branch = data.get('branch')

        # v1.62.3 (items 101, 102, 103): the allocation must be the employee's own, approved, active, not expired, with an amount
        # left and no other ticket / cash payout request (a cash payout was accepted on an allocation whose ticket was approved,
        # on another employee's allocation and on a pending / expired allocation – all paid by payroll)
        inst = getattr(self, 'instance', None)
        # v1.73.1 (ESS test B8) a ticket request needs the departure date and the destination (an empty one was sent and used up the
        # entitlement); the return, if given, is not before the departure. Cash (encashment) needs neither.
        _rt = str(data.get('request_type', getattr(inst, 'request_type', 'TICKET')) or 'TICKET').upper()
        _dep = data.get('departure_date', getattr(inst, 'departure_date', None))
        _ret = data.get('return_date', getattr(inst, 'return_date', None))
        _to = data.get('destination', getattr(inst, 'destination', None))
        _req = self.context.get('request') if hasattr(self, 'context') else None
        _emp0 = data.get('employee', getattr(inst, 'employee', None))
        _own = bool(_req and _emp0 is not None and getattr(_emp0, 'users_id', None) and _emp0.users_id == getattr(_req.user, 'id', None))
        if _rt == 'TICKET' and _own:   # the employee's own request (HR may record a ticket before the dates are known)
            _miss = {}
            if not _dep:
                _miss['departure_date'] = 'The departure date is required for a ticket.'
            if not str(_to or '').strip():
                _miss['destination'] = 'The destination is required for a ticket.'
            if _miss:
                raise serializers.ValidationError(_miss)
        if _dep and _ret and _ret < _dep:
            raise serializers.ValidationError({'return_date': 'The return is before the departure.'})
        _alloc = data.get('allocation', getattr(inst, 'allocation', None))
        _emp = data.get('employee', getattr(inst, 'employee', None))
        if inst is None or (getattr(_alloc, 'pk', None) != inst.allocation_id or getattr(_emp, 'pk', None) != inst.employee_id
                            or data.get('request_type', inst.request_type) != inst.request_type):
            from PayrollPlus.air_rules import request_problem
            _why = request_problem(_emp.pk if _emp is not None else None, _alloc,
                                   data.get('request_date') or getattr(inst, 'request_date', None), exclude_pk=getattr(inst, 'pk', None),
                                   request_type=data.get('request_type', getattr(inst, 'request_type', 'TICKET')))   # v1.66.0 (item 120)
            if _why:
                raise serializers.ValidationError({'allocation': _why})
            # v1.66.0 (items 119, 122): probation, leavers, ticket or cash as the policy allows, rule years, a second request of the
            # same cycle – each a company setting (Air ticket rules), off = as before
            from PayrollPlus.air_policy import request_problem as _v1660_problem
            _why = _v1660_problem(_emp, _alloc, data.get('request_type', getattr(inst, 'request_type', 'TICKET')),
                                  data.get('request_date') or getattr(inst, 'request_date', None),
                                  data.get('departure_date') or getattr(inst, 'departure_date', None), exclude_pk=getattr(inst, 'pk', None))
            if _why:
                raise serializers.ValidationError({'allocation': _why})
        if employee is None and inst is not None:
            employee = inst.employee

        if not branch:
            return data

        # ✅ FIX: correct ManyToMany filtering
        workflow = AirticketApprovalWorkflow.objects.filter(
            branch=branch
        ).first()

        if not workflow and __import__('ZeoAdmin.approval_defaults', fromlist=['x']).fill_missing():   # v1.88.0 (#203) no chain: "No approval" is made, never refused
            workflow = AirticketApprovalWorkflow.objects.filter(
                branch=branch
            ).first()
        if not workflow:
            raise serializers.ValidationError({
                "branch": "No workflow configured for this branch."
            })

        # ✅ Reporting manager check
        if workflow.approval_type == 'reporting_manager':
            if __import__('LeavePolicy.approvers', fromlist=['pick']).pick(getattr(employee, 'emp_reporting_manager', None), employee)[0] is None:   # v1.107.2: no reporting manager → branch HR → company HR → administrator (as leave), refused only when there is no one
                raise serializers.ValidationError({
                    "employee": "This employee does not have a reporting manager assigned."
                })

        return data
    
class AirtcketApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()
    class Meta:
        model = AirticketApproval
        fields = '__all__'

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }
    
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.request:
            rep['request'] = instance.request.document_number

        if instance.employee:
            rep['employee'] = instance.employee.emp_code

        if instance.approver:
            rep['approver'] = instance.approver.username
        if instance.deligate_to:
             rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None

        return rep
    
class AirticketWorkflowSerializer(serializers.ModelSerializer):
    workflow = serializers.PrimaryKeyRelatedField(read_only=True)
    class Meta:
        model = AirticketWorkflow
        fields = '__all__'
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        # ✅ Role fallback (same as resignation)
        if not instance.role:
            if instance.workflow.approval_type == 'reporting_manager':
                rep['role'] = "Reporting Manager"
            elif instance.workflow.approval_type == 'no_approval':
                rep['role'] = "Auto Approval"
            else:
                rep['role'] = "Approver"

        # ✅ Reporting manager logic
        if instance.workflow.approval_type == 'reporting_manager':
            employee = self.context.get('employee')

            if employee and getattr(employee, 'emp_reporting_manager', None):
                rep['approver'] = employee.emp_reporting_manager.username
            else:
                rep['approver'] = None

        elif instance.approver:
            rep['approver'] = instance.approver.username
        else:
            rep['approver'] = None

        return rep

    def to_internal_value(self, data):
        # ✅ FIX: handle "Invalid pk 0"
        if data.get('approver') == 0:
            data['approver'] = None
        return super().to_internal_value(data)
    
class AirticketEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = AirticketEmailTemplate
        fields = '__all__'

    def validate(self, attrs):   # v1.73.19 (item 7): one template per type, as the other modules
        t = attrs.get('template_type')
        if t:
            q = AirticketEmailTemplate.objects.filter(template_type=t)
            if self.instance:
                q = q.exclude(pk=self.instance.pk)
            if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(q, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
                raise serializers.ValidationError({'template_type': f'{t} template already exists.'})
        return attrs
class AirticketNotifySerializer(serializers.ModelSerializer):
    class Meta:
        model = AirticketNotification
        fields = '__all__'
class AirticketApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = AirticketWorkflowSerializer(many=True, source='airticket_levels')

    class Meta:
        model = AirticketApprovalWorkflow
        fields = '__all__'
        
    def to_representation(self, instance):
        rep = super(AirticketApprovalWorkflowSerializer, self).to_representation(instance)
        if instance.branch:
           rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        return rep

    def create(self, validated_data):
        levels_data = validated_data.pop('airticket_levels', [])   # ✅ FIX
        branches = validated_data.pop('branch', [])

        replace_existing_workflows(AirticketApprovalWorkflow, branches)  # latest configuration wins
        workflow = AirticketApprovalWorkflow.objects.create(**validated_data)
        workflow.branch.set(branches)

        # same as the other modules: single-level workflows get their level 1 row automatically
        if not levels_data and workflow.approval_type in ('reporting_manager', 'no_approval'):
            levels_data = [{'level': 1, 'role': 'Reporting Manager' if workflow.approval_type == 'reporting_manager' else 'Auto Level'}]

        for level_data in levels_data:
            AirticketWorkflow.objects.create(
                workflow=workflow,   # 🔥 auto link
                **level_data
            )

        return workflow

    def update(self, instance, validated_data):
        levels_data = validated_data.pop('airticket_levels', None)
        branches = validated_data.pop('branch', None)

        instance.approval_type = validated_data.get(
            'approval_type',
            instance.approval_type
        )
        instance.save()

        if branches is not None:
            instance.branch.set(branches)

        if levels_data is not None:

            # ✅ FIX 1: enforce single level rule if needed
            if instance.approval_type in ['reporting_manager', 'no_approval']:
                levels_data = levels_data[:1]

            instance.airticket_levels.all().delete()

            for level_data in levels_data:

                # ✅ FIX 2: remove unsafe FK injection
                level_data.pop('workflow', None)

                # ✅ FIX 3: enforce business rule
                if instance.approval_type in ['reporting_manager', 'no_approval']:
                    level_data['approver'] = None

                AirticketWorkflow.objects.create(
                    workflow=instance,
                    **level_data
                )

        return instance

class AirticketEscalationRuleSerializer(serializers.ModelSerializer):
    approver_name = serializers.CharField(source='approver.username', read_only=True)
    escalate_to_name = serializers.CharField(source='escalate_to.username', read_only=True)

    class Meta:
        model = AirticketWorkflow
        fields = [
            'id',
            'level',
            'role',
            'approver',
            'approver_name',
            'escalate_to',
            'escalate_to_name',
            'escalate_after_days',
            'escalate_after_hours',
            'escalate_after_minutes',
        ]
        read_only_fields = [
            'level', 'role', 'approver',  'approver_name', 'escalate_to_name'
        ]
class LoanEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = LoanEmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_type=attrs.get("template_type")
        temp=LoanEmailTemplate.objects.filter(template_type=template_type)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_name": f"{template_type} template already exists."
        })
        return attrs
class LoanNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = LoanNotification
        fields = '__all__'
class AdvSalaryEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = AdvanceSalaryEmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_type=attrs.get("template_type")
        temp=AdvanceSalaryEmailTemplate.objects.filter(template_type=template_type)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_name": f"{template_type} template already exists."
        })
        return attrs
class AdvSalaryNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = AdvanceSalaryNotification
        fields = '__all__'

class AdvSalaryEscalationRuleSerializer(serializers.ModelSerializer):
    approver_name = serializers.CharField(source='approver.username', read_only=True)
    escalate_to_name = serializers.CharField(source='escalate_to.username', read_only=True)

    class Meta:
        model = AdvanceCommonWorkflow
        fields = [
            'id',
            'level',
            'role',
            'approver',
            'approver_name',
            'escalate_to',
            'escalate_to_name',
            'escalate_after_days',
            'escalate_after_hours',
            'escalate_after_minutes',
        ]
        read_only_fields = [
            'level',
            'role',
            'approver',
            'approver_name',
            'escalate_to_name'
        ]
        
class LoanEscalationRuleSerializer(serializers.ModelSerializer):
    loan_type = serializers.PrimaryKeyRelatedField(source='workflow.loan_type',read_only=True)
    loan_type_name = serializers.CharField(source='loan_type.name', read_only=True)
    approver_name = serializers.CharField(source='approver.username', read_only=True)
    escalate_to_name = serializers.CharField(source='escalate_to.username', read_only=True)

    class Meta:
        model = LoanApprovalLevels
        fields = [
            'id',
            'level',
            'role',
            'loan_type',
            'loan_type_name',
            'approver',
            'approver_name',
            'escalate_to',
            'escalate_to_name',
            'escalate_after_days',
            'escalate_after_hours',
            'escalate_after_minutes',
        ]
        read_only_fields = [
            'level', 'role', 'approver', 'loan_type', 
            'loan_type_name', 'approver_name', 'escalate_to_name'
        ]
def _work_week(v):
    """v1.67.19: the work week is a list of day keys; an edit sent it as JSON text inside JSON and the text was stored."""
    import json as _json
    for _ in range(3):   # text stored once or twice over
        if not isinstance(v, str):
            break
        try:
            v = _json.loads(v) if v.strip() else []
        except ValueError:
            v = [x.strip() for x in v.split(',') if x.strip()]
    return [str(x) for x in v] if isinstance(v, (list, tuple)) else []


class PayStructureSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayStructure
        fields = '__all__'

    def validate_working_days(self, value):
        return _work_week(value)

    def to_representation(self, instance):
            rep = super().to_representation(instance)
            rep['working_days'] = _work_week(rep.get('working_days'))
    
            rep['branch'] = [
                branch.branch_name
                for branch in instance.branch.all()
            ]
    
            rep['department'] = [
                department.dept_name
                for department in instance.department.all()
            ]
    
            rep['category'] = [
                category.ctgry_title
                for category in instance.category.all()
            ]
            rep['designation'] =[
                designation.desgntn_job_title 
                for designation in instance.designation.all()
            ]
    
            return rep

class PayslipLeaveSerializer(serializers.ModelSerializer):
    leave_type_name = serializers.CharField(
        source="leave_type.name", read_only=True
    )

    class Meta:
        model = PayslipLeave
        fields = ["leave_type", "leave_type_name", "days"]

class BenefitLiabilitySerializer(
    serializers.Serializer
):
    employee_id = serializers.IntegerField()
    employee_code = serializers.CharField()
    employee_name = serializers.CharField()

    joining_date = serializers.DateField()
    as_of_date = serializers.DateField()

    service_days = serializers.IntegerField()
    years_of_service = serializers.DecimalField(
        max_digits=8,
        decimal_places=2
    )

    basic_salary = serializers.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    total_salary = serializers.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    gratuity_days = serializers.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    gratuity_amount = serializers.DecimalField(
        max_digits=18,
        decimal_places=2
    )
    # Leave Salary
    unused_annual_leave_days = serializers.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    leave_salary_accrued = serializers.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    
    salary_components = serializers.DictField()

    gratuity_bands = serializers.ListField()

class SalaryRevisionHistorySerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source='employee.__str__', read_only=True)
    component_name = serializers.CharField(source='component.name', read_only=True)

    class Meta:
        model = SalaryRevisionHistory
        fields = ['id', 'employee', 'employee_name', 'component', 'component_name', 'revisions', 'date_updated']
class SalaryStructureSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalaryStructure
        fields = '__all__'



DEFAULT_ENCASHMENT_FORMULA = "basic_salary / fixed_days * encashment_days"
class LeaveEncashmentSerializer(serializers.ModelSerializer):
    employee_name = serializers.SerializerMethodField()
    employee_code = serializers.SerializerMethodField()
    leave_type_name = serializers.SerializerMethodField()
    formula = serializers.CharField(
        write_only=True,
        required=False,
        default=DEFAULT_ENCASHMENT_FORMULA
    )

    class Meta:
        model = LeaveEncashment
        fields = [
            "id",
            "employee", "employee_code", "employee_name",
            "leave_type", "leave_type_name",
            "leave_balance", "encashment_days",
            "basic_salary", "total_salary",
            "fixed_days", "calendar_days",
            "formula", "formula_used", "encashment_amount",
            "status", "remarks",
            "approved_by", "approved_at", "processed_at",
            "payroll_run", "created_at", "updated_at",
        ]
        read_only_fields = [
            "leave_balance", "basic_salary", "total_salary",
            "fixed_days", "calendar_days", "formula_used",
            "encashment_amount", "approved_by", "approved_at",
            "processed_at", "payroll_run", "created_at", "updated_at",
        ]

    def get_employee_name(self, obj):
        return f"{obj.employee.emp_first_name} {obj.employee.emp_last_name or ''}".strip()

    def get_employee_code(self, obj):
        return obj.employee.emp_code

    def get_leave_type_name(self, obj):
        return obj.leave_type.name