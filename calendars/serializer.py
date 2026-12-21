from Translations.i18n import tr   # v1.67.5 (bugs) L2 messages
from zeo.workflow_utils import replace_existing_workflows
from EmpManagement.email_utils import warn_if_email_not_configured
from rest_framework import serializers
from .models import (weekend_calendar,assign_weekend,holiday_calendar,holiday,assign_holiday,WeekendDetail,leave_type,leave_entitlement,emp_leave_balance,leave_accrual_transaction,employee_leave_request,
                     applicablity_critirea,leave_reset_transaction,Attendance,Shift,ShiftPattern,EmployeeShiftSchedule,
                    ShiftOverride,EmployeeMachineMapping,LeaveReport,
                     LeaveApprovalLevels,LeaveApproval,LvApprovalNotify,LvEmailTemplate,LvCommonWorkflow,LvRejectionReason,LeaveApprovalReport,
                    AttendanceReport,lvBalanceReport,CompensatoryLeaveRequest,CompensatoryLeaveBalance,CompensatoryLeaveTransaction,EmployeeYearlyCalendar,LeaveResetPolicy,LeaveCarryForwardTransaction,
                    LeaveEncashmentTransaction,EmployeeRejoining,EmployeeOvertime,MonthlyAttendanceSummary,AttendanceRecheck,OvertimePolicy,OvertimeRule,AttendanceLog,AttendancePolicy,LeavePayRule,
                    LatinEarlyoutEmailTemplate,LateinEarlyRequestNotification,LateinEarlyoutRequest,LateinEarlyoutApprovalLevel,LateinEarlyoutRequest,LateinEarlyoutApproval,LVApprovalWorkflow,LatinEarlyApprovalWorkflow,
                    AttendanceCalendar,CompensatoryLeaveAllocation,AttendanceValidationPolicy,LateComingPolicy,EarlyExitPolicy,AttendancePolicyAssignment,EmpAttendancePolicy

)
from OrganisationManager.serializer import BranchSerializer,CtgrySerializer,DeptSerializer
from OrganisationManager.models import brnch_mstr,dept_master,ctgry_master
from EmpManagement.models import emp_master,EmailConfiguration
from rest_framework import serializers
from django.utils import timezone
from UserManagement .models import CustomUser
from OrganisationManager.serializer import DocumentNumberingSerializer
import json




def _uname(u):
    """v1.62.0 people: "Name (code)" of a user (HRActions.names), else the login name."""
    if u is None:
        return None
    try:
        from HRActions.names import user_obj_name
        return user_obj_name(u) or u.username
    except Exception:
        return getattr(u, 'username', None)

class WeekendDetailSerializer(serializers.ModelSerializer):
    week_of_month = serializers.ChoiceField(choices=[(i, i) for i in range(1, 6)], required=False, allow_null=True, allow_blank=True)
    month_of_year = serializers.ChoiceField(choices=[(i, i) for i in range(1, 13)], required=False, allow_null=True, allow_blank=True)
    class Meta:
        model = WeekendDetail
        fields = '__all__'

class WeekendCalendarSerailizer(serializers.ModelSerializer):
    alternate_weekends = serializers.JSONField(required=False)
    year = serializers.ChoiceField(choices=[(year, year) for year in range(2000, 2040)])
    # details = WeekendDetailSerializer(many=True)
    details = WeekendDetailSerializer(many=True, read_only=True)
    class Meta:
        model = weekend_calendar
        fields = '__all__'
    def validate_alternate_weekends(self, value):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except:
                raise serializers.ValidationError("Invalid JSON format for alternate_weekends")
        return value
        
    def validate(self, attrs):
        calendar_code=attrs.get("calendar_code")
        calendar=weekend_calendar.objects.filter(calendar_code=calendar_code)
        if self.instance:
            calendar=calendar.exclude(id=self.instance.id)
        if calendar.exists():
            from Translations.i18n import tr as _tr   # v1.67.16 (bug list item 10): a message with its field, not a set printed as text
            raise serializers.ValidationError({'calendar_code': _tr('A weekend calendar with the code "{0}" already exists.', calendar_code)})
        return attrs

class WeekendAssignSerializer(serializers.ModelSerializer):
    
    class Meta:
        model = assign_weekend
        fields = '__all__'
    
    def validate(self, data):
        related_to = data.get('related_to')
        weekend_model = data.get('weekend_model')
        # v1.62.1 (tester 30-10 item 193): on an edit the assignment itself is not "already assigned"
        others = assign_weekend.objects.all()
        if self.instance is not None:
            others = others.exclude(pk=self.instance.pk)
        
        if related_to == 'branch':
            existing_branches = data.get('branch')
            if existing_branches:
                existing = others.filter(
                    weekend_model=weekend_model,
                    branch__in=existing_branches
                ).exists()
                if existing:
                    raise serializers.ValidationError("The branch is already assigned to a weekend calendar.")
        
        elif related_to == 'department':
            existing_departments = data.get('department')
            if existing_departments:
                existing = others.filter(
                    weekend_model=weekend_model,
                    department__in=existing_departments
                ).exists()
                if existing:
                    raise serializers.ValidationError("The department is already assigned to a weekend calendar.")
        
        elif related_to == 'category':
            existing_categories = data.get('category')
            if existing_categories:
                existing = others.filter(
                    weekend_model=weekend_model,
                    category__in=existing_categories
                ).exists()
                if existing:
                    raise serializers.ValidationError("The category is already assigned to a weekend calendar.")
        
        elif related_to == 'employee':
            existing_employees = data.get('employee')
            if existing_employees:
                existing = others.filter(
                    weekend_model=weekend_model,
                    employee__in=existing_employees
                ).exists()
                if existing:
                    raise serializers.ValidationError("The employee is already assigned to a weekend calendar.")

        return data
    def to_representation(self, instance):
        rep = super(WeekendAssignSerializer, self).to_representation(instance)
        if instance.weekend_model:
            rep['weekend_model'] =instance.weekend_model.calendar_code
        # Handling Many-to-Many relationships correctly
        if instance.branch.exists():  # Ensure branch is not empty
            rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        
        if instance.category.exists():  # Ensure branch is not empty
            rep['category'] = [category.ctgry_title for category in instance.category.all()]
        
        if instance.department.exists():
            rep['department'] = [dept.dept_name for dept in instance.department.all()]
        if instance.designation.exists():
            rep['designation'] = [dept.desgntn_job_title for dept in instance.designation.all()]
        if instance.employee.exists():
            rep['employee'] = [emp.emp_code for emp in instance.employee.all()]
    
        return rep
class HolidaySerializer(serializers.ModelSerializer):
    class Meta:
        model = holiday
        fields = '__all__'

    def validate(self, attrs):
        # v1.62.10 (item 176): a holiday may not end before it starts (it was saved and counted as no day)
        a = attrs.get('start_date', getattr(self.instance, 'start_date', None))
        b = attrs.get('end_date', getattr(self.instance, 'end_date', None))
        if a and b and b < a:
            from Translations.i18n import tr
            raise serializers.ValidationError({'end_date': [tr('The end date is before the start date.')]})
        return attrs

class HolidayCalandarSerializer(serializers.ModelSerializer):
    year = serializers.ChoiceField(choices=[(year, year) for year in range(2000, 2040)])
    holiday_list = serializers.SerializerMethodField()   # v1.15.1: sorted by date
    holidays=HolidaySerializer(many=True,read_only=True,source="holiday_set")
    # v1.67.8 (fixes) item 1: active / inactive (kept in ZeoApps.CompanyOption – calendars is core, no new column)
    is_active = serializers.BooleanField(required=False)
    # holiday = HolidaySerializer(many=True,)
    class Meta:
        model = holiday_calendar
        fields = '__all__'
    def to_representation(self, instance):   # v1.67.8 (fixes)
        d = super().to_representation(instance)
        from calendars.holiday_active import inactive_ids
        if not hasattr(self, '_zeo_inactive'):
            self._zeo_inactive = inactive_ids()
        d['is_active'] = instance.pk not in self._zeo_inactive
        return d
    def create(self, validated_data):   # v1.67.8 (fixes)
        act = validated_data.pop('is_active', None)
        obj = super().create(validated_data)
        if act is False:
            from calendars.holiday_active import set_active
            set_active(obj.pk, False)
        return obj
    def update(self, instance, validated_data):   # v1.67.8 (fixes)
        act = validated_data.pop('is_active', None)
        obj = super().update(instance, validated_data)
        if act is not None:
            from calendars.holiday_active import set_active
            set_active(obj.pk, bool(act))
            if hasattr(self, '_zeo_inactive'):
                del self._zeo_inactive
        return obj
    def get_holiday_list(self, obj):
        return HolidaySerializer(obj.holiday_list.all().order_by('start_date', 'id'), many=True).data
    def validate(self, attrs):
        calendar_title=attrs.get("calendar_title")
        calendar=holiday_calendar.objects.filter(calendar_title=calendar_title)
        if self.instance:
            calendar=calendar.exclude(id=self.instance.id)
        if calendar.exists():
            from Translations.i18n import tr as _tr   # v1.67.16 (bug list item 10)
            raise serializers.ValidationError({'calendar_title': _tr('A holiday calendar "{0}" already exists.', calendar_title)})
        return attrs

class HolidayAssignSerializer(serializers.ModelSerializer):
    class Meta:
        model = assign_holiday
        fields = '__all__'

    def validate(self, data):
        # v1.67.17 (checklist): the same holiday calendar given twice to the same branch / department / category / designation /
        # employee made duplicate rows (Assign weekends already refused this) – refused with the same kind of message
        related_to = data.get('related_to') if 'related_to' in data else getattr(self.instance, 'related_to', None)
        cal = data.get('holiday_model') or getattr(self.instance, 'holiday_model', None)
        others = assign_holiday.objects.filter(holiday_model=cal)
        if self.instance is not None:
            others = others.exclude(pk=self.instance.pk)
        msgs = {'branch': "The branch already has this holiday calendar.", 'department': "The department already has this holiday calendar.",
                'category': "The category already has this holiday calendar.", 'designation': "The designation already has this holiday calendar.",
                'employee': "The employee already has this holiday calendar."}
        if cal is not None and related_to in msgs:
            chosen = data.get(related_to)
            if chosen and others.filter(**{f'{related_to}__in': chosen}).exists():
                raise serializers.ValidationError(tr(msgs[related_to]))
        return data

    def to_representation(self, instance):
        rep = super(HolidayAssignSerializer, self).to_representation(instance)
        if instance.holiday_model:
            rep['holiday_model'] =instance.holiday_model.calendar_title
        # Handling Many-to-Many relationships correctly
        if instance.branch.exists():  # Ensure branch is not empty
            rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        
        if instance.category.exists():  # Ensure branch is not empty
            rep['category'] = [category.ctgry_title for category in instance.category.all()]
        
        if instance.department.exists():
            rep['department'] = [dept.dept_name for dept in instance.department.all()]

        if instance.designation.exists():
            rep['designation'] = [desgntn.desgntn_job_title for desgntn in instance.designation.all()]
        
        if instance.employee.exists():
            rep['employee'] = [emp.emp_code for emp in instance.employee.all()]
    
        return rep
#leave
class LeavePayRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeavePayRule
        fields = '__all__'

class ApplicableSerializer(serializers.ModelSerializer):
    class Meta:
        model = applicablity_critirea
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(ApplicableSerializer, self).to_representation(instance)
        if instance.leave_type:  
            rep['leave_type'] = instance.leave_type.name
        rep['branch'] = [branch.branch_name for branch in instance.branch.all()]

        # Department names
        rep['department'] = [dept.dept_name for dept in instance.department.all()]

        # Designation names
        rep['designation'] = [desg.desgntn_job_title for desg in instance.designation.all()]

        # Role/Category names
        rep['role'] = [role.ctgry_title for role in instance.role.all()]
        return rep
class AccrualSerializer(serializers.ModelSerializer):
    class Meta:
        model = leave_accrual_transaction
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(AccrualSerializer, self).to_representation(instance)
        if instance.employee:  
            rep['employee'] = instance.employee.emp_first_name
        if instance.leave_type:  
            rep['leave_type'] = instance.leave_type.name
        return rep

class ResetSerializer(serializers.ModelSerializer):
    class Meta:
        model = leave_reset_transaction
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(ResetSerializer, self).to_representation(instance)
        if instance.employee:  
            rep['employee'] = instance.employee.emp_first_name
        if instance.leave_type:  
            rep['leave_type'] = instance.leave_type.name
        return rep
class LeaveCarryForwardTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveCarryForwardTransaction
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(LeaveCarryForwardTransactionSerializer, self).to_representation(instance)
        if instance.employee:  
            rep['employee'] = instance.employee.emp_first_name
        if instance.leave_type:  
            rep['leave_type'] = instance.leave_type.name
        return rep
class LeaveEncashmentTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveEncashmentTransaction
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(LeaveEncashmentTransactionSerializer, self).to_representation(instance)
        if instance.employee:  
            rep['employee'] = instance.employee.emp_first_name
        if instance.leave_type:  
            rep['leave_type'] = instance.leave_type.name
        return rep

class LeaveResetPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveResetPolicy
        fields = '__all__'

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.leave_type:
            rep['leave_type'] = instance.leave_type.name
            rep['leave_type_id'] = instance.leave_type_id   # v1.65.0: the screens need the id of the type too
        try:   # v1.65.0 (items 82, 83, 84): birth date, days given back, extension link
            from LeavePolicy.leave_rules import info_of
            i = info_of(instance)
            if i is not None:
                rep['birth_date'] = i.birth_date
                rep['extension_of'] = i.extension_of_id
                rep['cancelled_days'] = i.cancelled_days
                rep['original_end_date'] = i.original_end_date
        except Exception:
            pass

        if instance.leave_entitlement:
            rep['leave_entitlement'] = str(instance.leave_entitlement)

        return rep
    
class LeaveEntitlementSerializer(serializers.ModelSerializer):
    reset_policy = LeaveResetPolicySerializer(required=False)

    class Meta:
        model = leave_entitlement
        fields = '__all__'

    def create(self, validated_data):
        reset_policy_data = validated_data.pop('reset_policy', None)

        departments = validated_data.pop('departments', [])
        branches = validated_data.pop('branches', [])
        designations = validated_data.pop('designations', [])
        categories = validated_data.pop('categories', [])

        entitlement = leave_entitlement.objects.create(**validated_data)

        entitlement.departments.set(departments)
        entitlement.branches.set(branches)
        entitlement.designations.set(designations)
        entitlement.categories.set(categories)

        if reset_policy_data:
            LeaveResetPolicy.objects.create(
                leave_entitlement=entitlement,
                leave_type=entitlement.leave_type,
                **reset_policy_data
            )

        return entitlement

    def update(self, instance, validated_data):
        reset_policy_data = validated_data.pop('reset_policy', None)

        departments = validated_data.pop('departments', None)
        branches = validated_data.pop('branches', None)
        designations = validated_data.pop('designations', None)
        categories = validated_data.pop('categories', None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        if departments is not None:
            instance.departments.set(departments)

        if branches is not None:
            instance.branches.set(branches)

        if designations is not None:
            instance.designations.set(designations)

        if categories is not None:
            instance.categories.set(categories)

        if reset_policy_data:
            reset_policy, created = LeaveResetPolicy.objects.get_or_create(
                leave_entitlement=instance,
                defaults={
                    'leave_type': instance.leave_type
                }
            )

            for attr, value in reset_policy_data.items():
                setattr(reset_policy, attr, value)

            reset_policy.leave_type = instance.leave_type
            reset_policy.save()

        return instance

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.leave_type:
            rep['leave_type_name'] = instance.leave_type.name

        try:
            rep['reset_policy'] = LeaveResetPolicySerializer(
                instance.reset_policy
            ).data
        except LeaveResetPolicy.DoesNotExist:
            rep['reset_policy'] = None

        return rep
    # class Meta:
    #     model = leave_entitlement
    #     fields = '__all__'
    # def to_representation(self, instance):
    #     rep = super(LeaveEntitlementSerializer, self).to_representation(instance)
    #     if instance.leave_type:  
    #         rep['leave_type'] = instance.leave_type.name
    #     return rep

class LeaveTypeSerializer(serializers.ModelSerializer):
    pay_rules = LeavePayRuleSerializer(many=True, read_only=True)
    entitlements = LeaveEntitlementSerializer(
        source='leave_entitlement_set',
        many=True,
        read_only=True
    )
    # leave_category_name = serializers.CharField(source='leave_category.name', read_only=True)
    # v1.73.7: a key of Leave › Leave categories (the 8 system ones or the company's own)
    leave_category = serializers.CharField(max_length=30, required=False, default='annual')

    class Meta:
        model = leave_type
        fields = '__all__'

    def validate_leave_category(self, v):
        v = (v or '').strip()
        try:
            from LeavePolicy.categories import all_keys
            keys = all_keys()
        except Exception:
            keys = {k for k, _l in leave_type.CATEGORY_CHOICES}
        if v not in keys:
            raise serializers.ValidationError('Choose a leave category of Leave › Leave categories.')
        return v

    def validate_unit(self, value):
        # v1.11.0: leave requests counted days only – hourly leave was hidden until requests could take hours.
        # v1.62.4 (item 81): short leave requests take hours (leave_duration), so a type may be counted in hours.
        return value

    def validate(self, attrs):
        # v1.67.5 (bugs) L2: no second leave type of the same name (or code) for the same branch – "every branch" (no branch)
        # included, which the database constraint does not cover (NULL is never equal), so loading defaults or typing a type
        # twice made Annual Leave twice
        attrs = super().validate(attrs)
        inst = getattr(self, 'instance', None)
        # v1.67.19 (field check): "Valid to" before "Valid from" was saved
        vf = attrs.get('valid_from', getattr(inst, 'valid_from', None))
        vt = attrs.get('valid_to', getattr(inst, 'valid_to', None))
        if vf and vt and vt < vf:
            raise serializers.ValidationError({'valid_to': [tr('"Valid to" must be on or after "Valid from".')]})
        name = (attrs.get('name', getattr(inst, 'name', '')) or '').strip()
        code = (attrs.get('code', getattr(inst, 'code', '')) or '').strip()
        br = attrs['branch'] if 'branch' in attrs else getattr(inst, 'branch', None)
        qs = leave_type.objects.filter(branch=br) if br is not None else leave_type.objects.filter(branch__isnull=True)
        if inst is not None:
            qs = qs.exclude(pk=inst.pk)
        if name and qs.filter(name__iexact=name).exists():
            raise serializers.ValidationError({'name': tr('A leave type "{0}" already exists for {1}.', name, br.branch_name if br is not None else tr('every branch'))})
        if code and qs.filter(code__iexact=code).exists():
            raise serializers.ValidationError({'code': tr('The code {0} is already used for {1}.', code, br.branch_name if br is not None else tr('every branch'))})
        return attrs

    def to_representation(self, instance):
        rep = super(LeaveTypeSerializer, self).to_representation(instance)
        rep['branch_id'] = instance.branch_id   # v1.67.5 (bugs) L4: the edit form needs the id (`branch` is shown as the name)
        if instance.branch:
            rep['branch'] = instance.branch.branch_name
        return rep


from zeo.module_helpers import ServerSetFields as _ServerSetFields   # v1.107.17


class LeaveRequestSerializer(_ServerSetFields, serializers.ModelSerializer):
    # v1.107.17 (QA block 6): status is set by the approval steps, never by the client; the approved days by the approver
    server_set_on_create = ('status', 'approved_days')
    # v1.62.4 (item 81): the hours of a short leave (leave type counted in hours) – kept in applied_days / number_of_days
    leave_duration = serializers.FloatField(write_only=True, required=False, allow_null=True)
    # v1.65.0 (item 82): the date of birth of the child (maternity / parental leave) – kept in LeavePolicy.LeaveRequestInfo
    birth_date = serializers.DateField(write_only=True, required=False, allow_null=True)
    # v1.67.22 (pending C13): "Approvals go to" while away – the colleague who approves for the applicant (the mobile app and
    # HR's leave screens send it with the request); refused when that colleague cannot approve (Out of office setting)
    ooo_delegate_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = employee_leave_request
        fields = '__all__'

    def create(self, validated_data):   # v1.65.0 (item 82)
        dg = validated_data.pop('ooo_delegate_id', None)
        if dg:
            from django.db import transaction as _tx
            with _tx.atomic():
                obj = self._create(validated_data)
                self._ooo(obj, dg)
            return obj
        return self._create(validated_data)

    def _ooo(self, obj, dg):   # v1.67.22 (pending C13)
        try:
            from ZeoAdmin.delegation import choose_for_leave, Refused, settings_get, is_approver, leave_counts
            from ZeoAdmin.views import company_users
        except ImportError:
            return
        owner = getattr(obj.employee, 'users', None)
        st = settings_get()
        if owner is None or not st.get('on') or not is_approver(owner) or not leave_counts(obj, st):
            return   # not asked for this employee / leave (the company's rule decides) – ignored, as the screens do
        delegate = company_users().filter(pk=dg, is_active=True).first()
        if owner is None:
            return
        if delegate is None or delegate.pk == owner.pk:
            raise serializers.ValidationError({'ooo_delegate_id': ['Choose the colleague who approves for you.']})
        try:
            choose_for_leave(obj, owner, delegate.pk)
        except Refused as ex:
            from Translations.i18n import current_lang, for_lang
            raise serializers.ValidationError({'ooo_delegate_id': [for_lang(ex.args[0], current_lang())]})

    def _create(self, validated_data):
        bd = validated_data.pop('birth_date', None)
        try:
            from LeavePolicy.leave_rules import extras
        except ImportError:
            return super().create(validated_data)
        with extras(birth_date=bd):
            return super().create(validated_data)

    def update(self, instance, validated_data):   # v1.65.0 (item 82)
        bd = validated_data.pop('birth_date', None)
        if bd is not None:
            instance._lv_birth_date = bd
        return super().update(instance, validated_data)

    def to_internal_value(self, data):
        # v1.62.0: the supporting document may come as a data URI (JSON clients, the data workbook) – sick and maternity leave
        # need one and could only be keyed with a multipart upload
        doc = data.get('lv_document') if hasattr(data, 'get') else None
        if isinstance(doc, str) and doc.startswith('data:') and ';base64,' in doc:
            import base64
            from django.core.files.base import ContentFile
            head, raw = doc.split(';base64,', 1)
            ext = {'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg'}.get(head[5:], 'bin')
            data = data.copy() if hasattr(data, 'copy') else dict(data)
            try:
                data['lv_document'] = ContentFile(base64.b64decode(raw), name=f'leave-document.{ext}')
            except (ValueError, TypeError):
                raise serializers.ValidationError({'lv_document': ['The document could not be read.']})
        return super().to_internal_value(data)

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.employee:
            rep['employee'] = instance.employee.emp_code
            rep['employee_name'] = ' '.join(x for x in (instance.employee.emp_first_name, instance.employee.emp_last_name) if x)

        if instance.leave_type:
            rep['leave_type'] = instance.leave_type.name
            rep['leave_type_id'] = instance.leave_type_id   # v1.65.0: the screens need the id of the type too
        try:   # v1.65.0 (items 82, 83, 84): birth date, days given back, extension link
            from LeavePolicy.leave_rules import info_of
            i = _info_of_cached(instance) if instance.pk and instance.employee_id else info_of(instance)   # v1.106.16
            if i is not None:
                rep['birth_date'] = i.birth_date
                rep['extension_of'] = i.extension_of_id
                rep['cancelled_days'] = i.cancelled_days
                rep['original_end_date'] = i.original_end_date
        except Exception:
            pass

        # v1.106.17 (QA 10/16): ?lite=1 on the leave-request list leaves the approvers' conflict notes out – about 12 queries per pending
        # request; the approvals screen and a single request keep them
        if instance.status == 'pending' and self.context.get('conflicts', True):   # v1.18.0: roster / staffing conflict for the approvers
            try:
                from ShiftPlanner.services import leave_roster_conflicts
                rep['roster_conflict'] = leave_roster_conflicts(instance)
            except Exception:
                pass
            try:   # v1.51.0 colleagues of the same role away, department staffing
                from LeavePolicy.conflicts import for_approver
                rep['team_conflict'] = for_approver(instance)
            except Exception:
                pass

        return rep

    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        # v1.13.0: a partial edit (e.g. only the reason) keeps the request's own employee and leave type
        leave_type = data.get('leave_type') or getattr(self.instance, 'leave_type', None)
        employee = data.get('employee') or getattr(self.instance, 'employee', None)

        if not leave_type or not employee:
            raise serializers.ValidationError("Employee and Leave Type are required.")

        # v1.67.15 each branch has its own copy of a leave type (same name): a request given the copy of another branch (an import,
        # the API, a type picked by name) is put on the copy of the employee's branch – it was refused "Approval workflow not
        # configured for this branch" (the other copy's workflow is for the other branch)
        _br = getattr(employee, 'emp_branch_id_id', None)
        if getattr(leave_type, 'branch_id', None) and _br and leave_type.branch_id != _br:
            from calendars.models import leave_type as _LT16715
            _own = _LT16715.objects.filter(branch_id=_br, name=leave_type.name).first()
            if _own is not None:
                leave_type = _own
                data['leave_type'] = _own

        is_half_day = data.get('dis_half_day', False)
        half_day_period = data.get('half_day_period')

        # ---------------- LEAVE TYPE VALIDATION ----------------
        # v1.62.4 (item 81): every short leave request failed – leave_duration was not a field of the serializer, so it was
        # always 0 ("duration must be between 0 and 8 hours"). It is now an input field; the hours go into applied_days (the
        # request, the balance and the leave ledger of an hourly type are in hours). Also accepted as "hours".
        duration = data.pop('leave_duration', None)
        if duration is None and hasattr(self, 'initial_data') and hasattr(self.initial_data, 'get') and self.initial_data.get('hours') not in (None, ''):
            try:
                duration = float(self.initial_data.get('hours'))
            except (TypeError, ValueError):
                duration = 0
        if leave_type.unit == 'hours':
            if duration is None and self.instance is not None and getattr(self.instance, 'leave_type_id', None) == leave_type.pk:
                duration = float(self.instance.applied_days or 0)   # an edit that does not change the hours keeps them
            duration = float(duration or 0)
            if duration > 8 or duration < 0.5:   # v1.73.1 (ESS test B15) 0.25 h was accepted; the form says minimum 0.5
                raise serializers.ValidationError(
                    "For hourly leave types, the hours must be at least 0.5 and at most 8."
                )
            data['applied_days'] = duration
            data['dis_half_day'] = False

        if leave_type.unit != 'hours':
            # v1.107.17 (QA block 4): the days of a leave counted in days come from its dates (the model counts them) – a request sent
            # with applied_days −3 for 2 days was saved −3 and counted as −3 days waiting (more balance offered than there is)
            data.pop('applied_days', None)

        if leave_type.unit == 'days' and is_half_day:
            if data.get('start_date') != data.get('end_date'):
                raise serializers.ValidationError(
                    "Half-day leave must be same start and end date."
                )
            if not half_day_period:
                raise serializers.ValidationError(
                    "Half-day period is required."
                )

        # ---------------- WORKFLOW CHECK (SAFE + CONSISTENT) ----------------
        workflow = LVApprovalWorkflow.objects.filter(
            request_type=leave_type,
            branch__in=[employee.emp_branch_id]
        ).prefetch_related('leave_levels').first()

        if not workflow and __import__('ZeoAdmin.approval_defaults', fromlist=['x']).fill_missing():   # v1.88.0 (#203) no chain: "No approval" is made, never refused
            workflow = LVApprovalWorkflow.objects.filter(
                request_type=leave_type,
                branch__in=[employee.emp_branch_id]
            ).prefetch_related('leave_levels').first()
        if not workflow:
            raise serializers.ValidationError({
                # v1.67.19: say where it is set (a new leave type has no workflow until one is added)
                "leave_type": f"{leave_type.name}: no approval workflow for the branch {employee.emp_branch_id} – add one in Leave › Setup › Approval levels (choose \"No approval\" if none is needed)."
            })

        # ---------------- REPORTING MANAGER ----------------
        # v1.26.0: an employee without a reporting manager no longer blocks the request. The approver comes from
        # Reports-to (employee), else branch HR → company HR → company admin (Leave policies → Approvers), as that
        # screen says. Before, every employee loaded by the bulk upload got "No reporting manager assigned."

        # ---------------- MULTI APPROVAL ----------------
        if workflow.approval_type == 'multi_approval':
            first_level = workflow.leave_levels.order_by('level').first()

            if not first_level:
                raise serializers.ValidationError({
                    "approval": "Approval levels not configured."
                })

            if not first_level.approver:
                # v1.26.0: a level may name a role (LevelRole); a missing person goes to the fallback chain
                try:
                    from LeavePolicy.models import LevelRole
                    has_role = LevelRole.objects.filter(level_id=first_level.pk).exclude(role='user').exists()
                except Exception:
                    has_role = False
                if not has_role:
                    raise serializers.ValidationError({
                        "approver": f"No approver assigned for level {first_level.level}"
                    })

        return data
    
class EmployeeLeaveBalanceSerializer(serializers.ModelSerializer):
    leave_type_name = serializers.CharField(source='leave_type.name', read_only=True)
    negative = serializers.BooleanField(source='leave_type.negative', read_only=True)
    allow_half_day = serializers.BooleanField(source='leave_type.allow_half_day', read_only=True)
    include_dashboard = serializers.BooleanField(source='leave_type.include_dashboard', read_only=True)
    include_holiday = serializers.BooleanField(source='leave_type.include_holiday', read_only=True)
    # leave_type = serializers.PrimaryKeyRelatedField(queryset=leave_type.objects.none())

    class Meta:
        model = emp_leave_balance
        # fields = '__all__'
        fields = [
            'id',
            'employee',
            'leave_type',
            'leave_type_name',
            'balance',
            'openings',
            'updated_at',
            'created_at',
            'created_by',
            # leave_type boolean fields
            'include_dashboard',
            'negative',
            'allow_half_day',
            'include_holiday',

        ]
    def to_representation(self, instance):
        rep = super(EmployeeLeaveBalanceSerializer, self).to_representation(instance)
        if instance.leave_type:  
            rep['leave_type'] = instance.leave_type.name
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code
            rep['employee_name'] = ' '.join(x for x in (instance.employee.emp_first_name, instance.employee.emp_last_name) if x)   # v1.26.0
           
        return rep
class AttendanceLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendanceLog
        fields = ['id', 'attendance', 'log_type', 'timestamp', 'lat', 'lng', 'location', 'is_face_verified', 'verification_photo','auth_method']
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        request = self.context.get('request')

        if instance.verification_photo:
            image_url = instance.verification_photo.url

            if request:
                image_url = request.build_absolute_uri(
                    image_url
                )

            rep['verification_photo'] = image_url
        else:
            rep['verification_photo'] = None

        return rep
class AttendanceSerializer(serializers.ModelSerializer):
    logs = AttendanceLogSerializer(many=True, read_only=True)
    class Meta:
        model = Attendance
        fields ='__all__'
    def to_representation(self, instance):
        rep = super(AttendanceSerializer, self).to_representation(instance)
        if instance.shift:  
            rep['shift'] = instance.shift.name
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code
        return rep
    def update(self, instance, validated_data):
        # Detect if the date has been updated
        new_date = validated_data.get('date', instance.date)
        if new_date != instance.date and 'shift' not in validated_data:
            # v1.12.0: recalculate the shift of the new date with the shift resolver (the old call passed the
            # arguments the wrong way round and crashed)
            old_date, instance.date = instance.date, new_date
            validated_data['shift'] = instance.fetch_shift()
            instance.date = old_date
        elif 'shift' not in validated_data:
            # If the date is not updated, retain the current shift
            validated_data['shift'] = instance.shift  # Keep the existing shift

        # Update fields
        instance.shift = validated_data.get('shift', instance.shift)
        instance.date = new_date
        instance.check_in_time = validated_data.get('check_in_time', instance.check_in_time)
        instance.check_out_time = validated_data.get('check_out_time', instance.check_out_time)
        # v1.106.13 (QA 2/16) the other fields of the form (location, remarks …) were dropped without a word – saved as given
        _many = {f.name for f in instance._meta.many_to_many}
        for _k, _v in validated_data.items():
            if _k not in ('shift', 'date', 'check_in_time', 'check_out_time') and _k not in _many:
                setattr(instance, _k, _v)

        # Calculate total hours if check-out time is updated
        if instance.check_in_time and instance.check_out_time:
            instance.calculate_total_hours()
        instance.save()
        return instance
    
class ImportAttendanceSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = Attendance
        fields ='__all__'


class LatinEarlyoutEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = LatinEarlyoutEmailTemplate
        fields = '__all__'

    def validate(self, attrs):
        template_type = attrs.get("template_type")

        # ✅ Handle partial updates safely
        if not template_type:
            return attrs

        queryset = LatinEarlyoutEmailTemplate.objects.filter(
            template_type=template_type
        )

        # ✅ Exclude current instance during update
        if self.instance:
            queryset = queryset.exclude(id=self.instance.id)

        # ✅ Duplicate check
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(queryset, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({
                "template_type": f"{template_type} template already exists."
            })

        return attrs
    
class LateinEarlyRequestNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = LateinEarlyRequestNotification
        fields = '__all__'

class LateinEarlyoutRequestSerializer(serializers.ModelSerializer):

    class Meta:
        model = LateinEarlyoutRequest
        fields = '__all__'

    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()

        employee = data.get('employee') or getattr(self.instance, 'employee', None)  # v1.13.0: partial edit keeps the employee

        if not employee:
            raise serializers.ValidationError({
                "employee": "Employee is required."
            })

        # ================= SAFE BRANCH RESOLUTION =================
        branch_obj = employee.emp_branch_id or getattr(employee, "work_location", None)
        branch_id = getattr(branch_obj, "id", None)

        if not branch_id:
            raise serializers.ValidationError({
                "employee": "Employee branch is missing."
            })

        # ================= WORKFLOW LOOKUP =================
        workflow = LatinEarlyApprovalWorkflow.objects.filter(
            branch__id=branch_id 
        ).first()

        if not workflow and __import__('ZeoAdmin.approval_defaults', fromlist=['x']).fill_missing():   # v1.88.0 (#203) no chain: "No approval" is made, never refused
            workflow = LatinEarlyApprovalWorkflow.objects.filter(
                branch__id=branch_id 
            ).first()
        if not workflow:
            raise serializers.ValidationError({
                "approval": "Approval workflow not configured for this branch."
            })

        # ================= RULES =================

        if workflow.approval_type == 'multi_approval':

            if not workflow.lateinearlyout_levels.order_by('level').exists():
                raise serializers.ValidationError({
                    "approval": "Approval levels are not configured."
                })

        if workflow.approval_type == 'reporting_manager':

            if __import__('LeavePolicy.approvers', fromlist=['pick']).pick(getattr(employee, 'emp_reporting_manager', None), employee)[0] is None:   # v1.73.19 (item 5)
                raise serializers.ValidationError({
                    "employee": "Employee has no reporting manager."
                })

        return data

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.employee:
            rep['employee'] = getattr(instance.employee, "emp_code", None)

        if instance.request_type:
            rep['request_type'] = instance.request_type

        rep['branch_name'] = instance.branch.branch_name if instance.branch else None

        return rep
    

class LateinEarlyoutApprovalLevelSerializer(serializers.ModelSerializer):
    role = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    level = serializers.IntegerField(required=False)
    class Meta:
        model = LateinEarlyoutApprovalLevel
        fields = ['level', 'role', 'approver']
    def to_representation(self, instance):
        rep = super(LateinEarlyoutApprovalLevelSerializer, self).to_representation(instance)
        if instance.approver:  
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        return rep


class LatinEarlyApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = LateinEarlyoutApprovalLevelSerializer(many=True,source='lateinearlyout_levels',required=False)
    

    class Meta:
        model = LatinEarlyApprovalWorkflow
        fields = '__all__'

    # ================= FIX 1: SAFE REPRESENTATION =================
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.branch.exists():
            rep['branch'] = [b.branch_name for b in instance.branch.all()]
        else:
            rep['branch'] = []

        return rep

    # ================= FIX 2: VALIDATION =================
    def validate(self, data):

        branches = data.get('branch')
        instance = getattr(self, 'instance', None)

        if not branches:
            return data

        clean_branch_ids = []

        for b in branches:
            clean_branch_ids.append(b.id if hasattr(b, "id") else b)

        for branch_id in clean_branch_ids:

            qs = LatinEarlyApprovalWorkflow.objects.filter(
                branch__id=branch_id   # ✅ FIX HERE
            )

            if instance:
                qs = qs.exclude(id=instance.id)

            if qs.exists():
                # v1.106.9 the branch by its name (the message showed the database id: "branch 11")
                from OrganisationManager.models import brnch_mstr as _Br
                _b = _Br.objects.filter(pk=branch_id).values_list('branch_name', flat=True).first() or branch_id
                raise serializers.ValidationError(
                    f"The branch {_b} already has a late-in / early-out workflow – change that one instead."
                )

        return data

    # ================= FIX 3: CREATE =================
    def create(self, validated_data):
        levels_data = validated_data.pop('levels', None) or validated_data.pop('lateinearlyout_levels', [])
        branches = validated_data.pop('branch', [])

        replace_existing_workflows(LatinEarlyApprovalWorkflow, branches)  # latest configuration wins
        workflow = LatinEarlyApprovalWorkflow.objects.create(**validated_data)

        if branches:
            workflow.branch.set(branches)

        # ---------------- MULTI APPROVAL ----------------
        if workflow.approval_type == 'multi_approval':

            for level_data in levels_data:
                level_data.pop('workflow', None)

                # FIX: ensure safe defaults
                if not level_data.get('level'):
                    raise serializers.ValidationError("Level is required")

                LateinEarlyoutApprovalLevel.objects.create(
                    workflow=workflow,
                    **level_data
                )

        # ---------------- NO APPROVAL ----------------
        elif workflow.approval_type == 'no_approval':

            LateinEarlyoutApprovalLevel.objects.create(
                workflow=workflow,
                level=1,
                role='Auto Level',
                approver=None
            )

        # ---------------- REPORTING MANAGER ----------------
        elif workflow.approval_type == 'reporting_manager':

            reporting_manager = None

            request = self.context.get('request')

            if request and hasattr(request.user, 'employee') and request.user.employee:
                reporting_manager = getattr(
                    request.user.employee,
                    'reporting_manager',
                    None
                )

            LateinEarlyoutApprovalLevel.objects.create(
                workflow=workflow,
                level=1,
                role='Reporting Manager',
                approver=reporting_manager
            )

        return workflow
    # ================= FIX 4: UPDATE =================
    def update(self, instance, validated_data):

        levels_data = validated_data.pop('lateinearlyout_levels', None)
        branches = validated_data.pop('branch', None)

        # ================= BASIC UPDATE =================
        approval_type = validated_data.get('approval_type', instance.approval_type)

        instance.approval_type = approval_type
        instance.save()

        # ================= BRANCH UPDATE =================
        if branches is not None:
            instance.branch.set(branches)

        # ================= LEVEL LOGIC (FIXED) =================

        # clear old levels
        instance.lateinearlyout_levels.all().delete()

        # ================= NO APPROVAL =================
        if approval_type == "no_approval":

            LateinEarlyoutApprovalLevel.objects.create(
                workflow=instance,
                level=1,
                role="Auto Level",
                approver=None
            )

            return instance

        # ================= REPORTING MANAGER =================
        if approval_type == "reporting_manager":

            reporting_manager = None
            request = self.context.get("request")

            if request and hasattr(request.user, "employee") and request.user.employee:
                reporting_manager = getattr(
                    request.user.employee,
                    "reporting_manager",
                    None
                )

            LateinEarlyoutApprovalLevel.objects.create(
                workflow=instance,
                level=1,
                role="Reporting Manager",
                approver=reporting_manager
            )

            return instance

        # ================= MULTI APPROVAL =================

        # only process if levels provided
        if levels_data is None:
            return instance

        for level_data in levels_data:

            LateinEarlyoutApprovalLevel.objects.create(
                workflow=instance,
                role=level_data.get("role") or "",
                approver=level_data.get("approver"),
                level=level_data.get("level"),
                # escalate_to=level_data.get("escalate_to"),
                # escalate_after_days=level_data.get("escalate_after_days"),
                # escalate_after_hours=level_data.get("escalate_after_hours"),
                # escalate_after_minutes=level_data.get("escalate_after_minutes"),
            )

        return instance

class LateinEarlyoutApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()
    class Meta:
        model = LateinEarlyoutApproval
        fields = '__all__'

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "delegate_to_name": _uname(obj.deligate_to),   # v1.62.0 people
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }

    def to_representation(self, instance):
        rep = super(LateinEarlyoutApprovalSerializer, self).to_representation(instance)
        if instance.approver:  
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        if instance.lateinearlyout_request:
            rep['lateinearlyout_request'] = instance.lateinearlyout_request.document_number
        if instance.deligate_to:
            rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None
        return rep

class ShiftSerializer(serializers.ModelSerializer):
    # v1.67.19 (shift check 3, 10): whether the shift may be planned (Shift master › Active) and its branches (empty = all)
    active = serializers.SerializerMethodField(read_only=True)
    branch_ids = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Shift
        fields = '__all__'

    def _rule(self, obj):
        cache = self.context.setdefault('_shift_rules', None) if hasattr(self, 'context') else None
        if cache is None:
            try:
                from ShiftPlanner.models import ShiftRule
                cache = {r.shift_id: r for r in ShiftRule.objects.all()}
            except Exception:   # noqa: BLE001
                cache = {}
            try:
                self.context['_shift_rules'] = cache
            except Exception:   # noqa: BLE001
                pass
        return cache.get(obj.pk)

    def get_active(self, obj):
        r = self._rule(obj)
        return True if r is None else bool(r.active)

    def get_branch_ids(self, obj):
        r = self._rule(obj)
        return [int(b) for b in (r.branch_ids or [])] if r else []
class ShiftPatternSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShiftPattern
        fields = '__all__'
        extra_kwargs = {'created_by': {'required': False, 'allow_null': True}}   # v1.106.9 (flow test): set from the user, as the other masters

    def validate(self, attrs):   # v1.67.19 (shift check 3): a shift switched off is not put into a pattern again
        try:
            from ShiftPlanner.usable import config_shift_ids, inactive, pattern_shift_ids
        except ImportError:
            return attrs
        cfg = attrs.get('pattern_config', None)
        if isinstance(cfg, str):   # v1.106.9 (sweep) a file import gives the configuration as text: kept as data, not as a string
            import json as _json
            try:
                cfg = _json.loads(cfg) if cfg.strip() else None
            except ValueError:
                raise serializers.ValidationError({'pattern_config': 'The pattern configuration is not valid (JSON).'})
            attrs['pattern_config'] = cfg
        if cfg is None:
            return attrs
        had = set(pattern_shift_ids(self.instance)) if self.instance is not None else set()
        new = [i for i in config_shift_ids(cfg) if i not in had]
        off = inactive(new)
        if off:
            from Translations.i18n import tr as _tr
            raise serializers.ValidationError({'pattern_config': _tr('“{0}” is switched off in Shift master (Active = No) – choose another shift.', off[0][1])})
        return attrs
    def to_representation(self, instance):
        rep = super(ShiftPatternSerializer, self).to_representation(instance)
        if instance.monday_shift:  
            rep['monday_shift'] = instance.monday_shift.name
        if instance.tuesday_shift:  
            rep['tuesday_shift'] = instance.tuesday_shift.name
        if instance.wednesday_shift:  
            rep['wednesday_shift'] = instance.wednesday_shift.name
        if instance.thursday_shift:  
            rep['thursday_shift'] = instance.thursday_shift.name
        if instance.friday_shift:  
            rep['friday_shift'] = instance.friday_shift.name
        if instance.saturday_shift:  
            rep['saturday_shift'] = instance.saturday_shift.name
        if instance.sunday_shift:  
            rep['sunday_shift'] = instance.sunday_shift.name
        return rep
class ShiftOverrideSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShiftOverride
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(ShiftOverrideSerializer, self).to_representation(instance)
        if instance.override_shift:  
            rep['override_shift'] = instance.override_shift.name
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code
        return rep


class EmployeeShiftScheduleSerializer(serializers.ModelSerializer):
    # v1.67.5 (bugs) S3: the pattern's name / type / rotation with each row (the list no longer needs the pattern list)
    shift_pattern_name = serializers.CharField(source='shift_pattern.name', read_only=True, default='')
    shift_pattern_type = serializers.CharField(source='shift_pattern.pattern_type', read_only=True, default='')
    shift_pattern_config = serializers.JSONField(source='shift_pattern.pattern_config', read_only=True, default=None)
    shift_pattern_work_days = serializers.IntegerField(source='shift_pattern.work_days', read_only=True, default=None)
    shift_pattern_off_days = serializers.IntegerField(source='shift_pattern.off_days', read_only=True, default=None)
    branch_names = serializers.SerializerMethodField(read_only=True)
    department_names = serializers.SerializerMethodField(read_only=True)
    designation_names = serializers.SerializerMethodField(read_only=True)
    category_names = serializers.SerializerMethodField(read_only=True)
    employee_names = serializers.SerializerMethodField(read_only=True)
    # week_patterns = ShiftPatternSerializer(many=True, read_only=True)
    start_date = serializers.DateField(default=timezone.now().date)
    class Meta:
        model = EmployeeShiftSchedule
        fields = '__all__'
    def validate(self, attrs):
        from EmpManagement.models import emp_master
        from django.db.models import Q
        from datetime import date

        inst = self.instance
        start_date = attrs.get('start_date', getattr(inst, 'start_date', None))
        end_date = attrs.get('end_date', getattr(inst, 'end_date', None))

        if end_date and start_date and start_date > end_date:
            raise serializers.ValidationError(
                "End date must be greater than or equal to start date"
            )

        request = self.context['request']

        # v1.12.0: the overlap check covers every assignment route. Two schedules may not both assign the same
        # employee directly (employee / employee_offsets), and two group schedules (branch, department,
        # designation, category) may not cover the same employee at the same time. A direct assignment over a
        # group schedule is allowed – it wins in the shift resolver (ShiftPlanner/resolver.py).
        def ids(key):
            d = request.data
            if key in d:
                v = d.getlist(key) if hasattr(d, 'getlist') else d.get(key)
                if not isinstance(v, (list, tuple)):
                    v = [v]
                out = set()
                for x in v:
                    if isinstance(x, str) and ',' in x:
                        out |= {int(y) for y in x.split(',') if y.strip().isdigit()}
                    elif str(x).isdigit():
                        out.add(int(x))
                return out
            if inst is not None:
                return set(getattr(inst, key).values_list('id', flat=True))
            return set()

        offsets = request.data.get('employee_offsets') if 'employee_offsets' in request.data else getattr(inst, 'employee_offsets', None)
        direct = ids('employee') | {int(k) for k in (offsets or {}) if str(k).isdigit()} if isinstance(offsets or {}, dict) else ids('employee')
        groups = {'emp_branch_id__in': ids('branches'), 'emp_dept_id__in': ids('departments'),
                  'emp_desgntn_id__in': ids('designations'), 'emp_ctgry_id__in': ids('categories')}

        def group_emps(g):
            q = Q()
            for k, v in g.items():
                if v:
                    q |= Q(**{k: v})
            return set(emp_master.objects.filter(q).values_list('id', flat=True)) if q else set()

        new_group = group_emps(groups)
        from Translations.i18n import tr as _tr
        if not direct and not any(groups.values()):   # v1.67.19 (shift check 6): an allocation must apply to somebody
            raise serializers.ValidationError(_tr('Choose who the shift pattern is for: employees, or a branch, department, designation or category.'))
        try:   # v1.67.19 (shift check 5): a shift limited to some branches only for employees of those branches
            from ShiftPlanner.usable import pattern_branch_problem
            pat = attrs.get('shift_pattern', getattr(inst, 'shift_pattern', None))
            why = pattern_branch_problem(pat, list(emp_master.objects.filter(id__in=direct | new_group))) if pat is not None else ''
        except ImportError:
            why = ''
        if why:
            raise serializers.ValidationError(why)
        others = EmployeeShiftSchedule.objects.filter(start_date__lte=end_date or date.max).filter(
            Q(end_date__gte=start_date) | Q(end_date__isnull=True)).prefetch_related('employee', 'branches', 'departments', 'designations', 'categories')
        if inst is not None:
            others = others.exclude(id=inst.id)
        for o in others:
            o_direct = {e.id for e in o.employee.all()} | {int(k) for k in (o.employee_offsets or {}) if str(k).isdigit()}
            clash = direct & o_direct
            if new_group and not clash:
                o_group = group_emps({'emp_branch_id__in': {x.id for x in o.branches.all()}, 'emp_dept_id__in': {x.id for x in o.departments.all()},
                                      'emp_desgntn_id__in': {x.id for x in o.designations.all()}, 'emp_ctgry_id__in': {x.id for x in o.categories.all()}})
                clash = new_group & o_group
            if clash:
                emp = emp_master.objects.filter(id__in=clash).order_by('emp_code').first()
                # v1.67.19 (shift check 7): the employee's name, the other schedule's dates and what to do
                from datetime import timedelta as _td
                who = f"{emp.emp_first_name} {emp.emp_last_name or ''}".strip() + f" ({emp.emp_code})" if emp else ''
                till = o.end_date.strftime('%d/%m/%Y') if o.end_date else _tr('open-ended')
                raise serializers.ValidationError(_tr(
                    '{0} is already on “{1}” ({2} – {3}). One employee has one shift pattern at a time: end “{1}” on {4} '
                    '(Edit › To) or choose other dates.', who, o.schedule_name or o.id, o.start_date.strftime('%d/%m/%Y'), till,
                    (start_date - _td(days=1)).strftime('%d/%m/%Y') if start_date else ''))

        return attrs
    def get_branch_names(self, obj):
        return list(obj.branches.values('id', 'branch_name'))

    def get_department_names(self, obj):
        return list(obj.departments.values('id', 'dept_name'))

    def get_designation_names(self, obj):
        return list(obj.designations.values('id', 'desgntn_job_title'))

    def get_category_names(self, obj):
        return list(obj.categories.values('id', 'ctgry_title'))

    def get_employee_names(self, obj):
        return list(obj.employee.values('id', 'emp_code', 'emp_first_name', 'emp_last_name'))
class EmployeeMappingSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeMachineMapping
        fields = '__all__'
class LeaveReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveReport
        fields = '__all__'

class LvApprovalLevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveApprovalLevels
        fields = '__all__'

    def validate(self, attrs):
        level = attrs.get('level')
        workflow = attrs.get('workflow') or getattr(self.instance, 'workflow', None)

        qs = LeaveApprovalLevels.objects.all()

        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)

        if workflow and level is not None:
            if qs.filter(workflow=workflow, level=level).exists():
                raise serializers.ValidationError(
                    f"Level {level} already exists for this workflow."
                )

        return attrs

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.approver:
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')

        if instance.escalate_to:
            rep['escalate_to'] = instance.escalate_to.username
            rep['escalate_to_name'] = _uname(instance.escalate_to)   # v1.62.0 people: the person's name (the login name stays in 'escalate_to')
        return rep
    
# v1.106.16 (QA 10/16 on 1.106.15 – the employee list nests every leave request with its approvals): read per employee, once per
# request, instead of one query per leave request. Saves of these tables clear the cache (zeo.reqcache watches them).
def _balances_of(emp_id):
    from zeo import reqcache

    def read():
        out = {}
        for lt, bal in emp_leave_balance.objects.filter(employee_id=emp_id).values_list('leave_type_id', 'balance'):
            out.setdefault(lt, bal)
        return out
    return reqcache.get('leave-balance-of', emp_id, read, models=('calendars.emp_leave_balance',))


def _info_of_cached(req):
    from zeo import reqcache
    from LeavePolicy.models import LeaveRequestInfo

    def read():
        ids = list(employee_leave_request.objects.filter(employee_id=req.employee_id).values_list('pk', flat=True))
        return {i.request_id: i for i in LeaveRequestInfo.objects.filter(request_id__in=ids)}
    m = reqcache.get('leave-info-of', req.employee_id, read, models=('LeavePolicy.LeaveRequestInfo', 'calendars.employee_leave_request'))
    return m.get(req.pk)


def _emp_code_of(emp_id):
    from zeo import reqcache

    def read():
        return emp_master.objects.filter(id=emp_id).values_list('emp_code', flat=True).first()
    return reqcache.get('emp-code', emp_id, read, models=('EmpManagement.emp_master',))


class LvApprovalSerializer(serializers.ModelSerializer):
    created_at = serializers.DateField(read_only=True)
    delegation_details = serializers.SerializerMethodField()
    request_details=serializers.SerializerMethodField()

    class Meta:
        model = LeaveApproval
        fields = '__all__'
        
    def get_request_details(self, obj):
        d = dict(LeaveRequestSerializer(obj.leave_request, context=self.context).data) if obj.leave_request else {}
        # v1.26.0: what the approver needs to decide – the balance of that leave type and the attachment link
        lr = obj.leave_request
        if lr is not None:
            try:
                b = _balances_of(lr.employee_id).get(lr.leave_type_id)   # v1.106.16: one query per employee, not per request
                d['balance'] = float(b) if b is not None else None
            except Exception:
                d['balance'] = None
            d['leave_type_name'] = getattr(lr.leave_type, 'name', '')
            d['days'] = lr.number_of_days
            req = self.context.get('request')
            if lr.lv_document:
                try:
                    d['document_url'] = req.build_absolute_uri(lr.lv_document.url) if req else lr.lv_document.url
                except Exception:
                    d['document_url'] = ''
        return d

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "delegate_to_name": _uname(obj.deligate_to),   # v1.62.0 people
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }
    

    def to_representation(self, instance):
        rep = super(LvApprovalSerializer, self).to_representation(instance)
        if instance.approver:
            rep['approver'] = instance.approver.username   
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        if instance.leave_request:
            rep['leave_request'] = instance.leave_request.document_number 
        if instance.employee_id:
            rep['employee_id'] = _emp_code_of(instance.employee_id)   # v1.106.16: once per employee and request (was a query per row)
        if instance.deligate_to:
                rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None
        return rep
    
class LVApprovalWorkflowSerializer(serializers.ModelSerializer):

    levels = LvApprovalLevelSerializer(many=True,source='leave_levels',required=False)

    class Meta:
        model = LVApprovalWorkflow
        fields = '__all__'

    # v1.15.1: "for compensatory leave" on the Leave approval levels screen sends no leave type – the workflow is saved for
    # the company's compensatory leave type and its levels are marked compensatory (before, saving failed: leave type required,
    # so compensatory-off work requests never got an approver)
    def _is_comp(self):
        v = (getattr(self, 'initial_data', None) or {}).get('is_compensatory')
        return v is True or str(v).lower() in ('true', '1', 'yes')

    def to_internal_value(self, data):
        if self._is_comp() and not data.get('request_type'):
            t = leave_type.objects.filter(is_compensatory=True).order_by('branch_id', 'id').first()
            if t is not None:
                data = data.copy() if hasattr(data, 'copy') else dict(data)
                data['request_type'] = t.pk
        return super().to_internal_value(data)

    def _mark_comp(self, workflow):
        if self._is_comp():
            workflow.leave_levels.update(is_compensatory=True)
            LeaveApprovalLevels.objects.filter(is_compensatory=True).exclude(workflow=workflow).update(is_compensatory=False)

    def save(self, **kwargs):
        workflow = super().save(**kwargs)
        self._mark_comp(workflow)
        return workflow

    # ---------------- REPRESENTATION ---------------- #
    def to_representation(self, instance):

        rep = super().to_representation(instance)

        rep['levels'] = LvApprovalLevelSerializer(
            instance.leave_levels.all().order_by('level'),
            many=True,
            context=self.context
        ).data

        rep['request_type'] = (
            instance.request_type.name if instance.request_type else None
        )

        rep['branch'] = [
            b.branch_name for b in instance.branch.all()
        ] if instance.branch.exists() else []
        # v1.26.0: the ids too – the edit dialog matched names back to ids and opened with an empty leave type / branch
        rep['request_type_id'] = instance.request_type_id
        rep['branch_ids'] = [b.pk for b in instance.branch.all()]

        return rep

    # ---------------- CREATE ---------------- #
    def create(self, validated_data):

        # ✅ MUST match related_name / source
        levels_data = validated_data.pop('leave_levels', [])
        branches = validated_data.pop('branch', [])

        replace_existing_workflows(LVApprovalWorkflow, branches, request_type=validated_data.get('request_type'))  # latest configuration wins
        workflow = LVApprovalWorkflow.objects.create(**validated_data)

        if branches:
            workflow.branch.set(branches)

        # =========================================================
        # APPROVAL TYPE
        # =========================================================
        if workflow.approval_type == "reporting_manager":

            LeaveApprovalLevels.objects.create(
                workflow=workflow,
                level=1,
            )

        elif workflow.approval_type == "no_approval":

            LeaveApprovalLevels.objects.create(
                workflow=workflow,
                level=1,
            )

        else:

            for level_data in levels_data:
                LeaveApprovalLevels.objects.create(
                    workflow=workflow,
                    **level_data
                )

        return workflow

    # ---------------- UPDATE---------------- #
    def update(self, instance, validated_data):

        levels_data = validated_data.pop('levels', None)

        if levels_data is None:
            levels_data = validated_data.pop('leave_levels', None)

        branches = validated_data.pop('branch', None)

        instance.request_type = validated_data.get(
            'request_type',
            instance.request_type
        )

        instance.approval_type = validated_data.get(
            'approval_type',
            instance.approval_type
        )
        instance.save()

        # ---------------- BRANCH UPDATE ---------------- #
        if branches is not None:
            instance.branch.set(branches)
        instance.leave_levels.all().delete()

        # =========================================================
        # REPORTING MANAGER
        # =========================================================
        if instance.approval_type == "reporting_manager":

            LeaveApprovalLevels.objects.create(
                workflow=instance,
                level=1,
            )

            return instance

        # =========================================================
        # NO APPROVAL
        # =========================================================
        if instance.approval_type == "no_approval":

            LeaveApprovalLevels.objects.create(
                workflow=instance,
                level=1,
            )

            return instance

        # =========================================================
        # MULTI APPROVAL ONLY
        # =========================================================
        if levels_data is not None:

            for level_data in levels_data:

                # 🔥 FIX invalid pk issue (VERY IMPORTANT)
                if level_data.get("approver") in [0, "0", "", None]:
                    level_data["approver"] = None

                if level_data.get("escalate_to") in [0, "0", "", None]:
                    level_data["escalate_to"] = None

                level_data.pop('workflow', None)

                LeaveApprovalLevels.objects.create(
                    workflow=instance,
                    **level_data
                )

        return instance

class LvEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = LvEmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_type=attrs.get("template_type")
        temp=LvEmailTemplate.objects.filter(template_type=template_type)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_name": f"{template_type} template already exists."
        })
        return attrs
class LvApprovalNotifySerializer(serializers.ModelSerializer):
    class Meta:
        model = LvApprovalNotify
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(LvApprovalNotifySerializer, self).to_representation(instance)
        rep['recipient_user'] = instance.recipient_user.username if instance.recipient_user else None
        rep['recipient_employee'] = instance.recipient_employee.emp_first_name if instance.recipient_employee else None
        # rep['approval'] = instance.approval.id if instance.approval else None
        return rep

class LvCommonWorkflowSerializer(serializers.ModelSerializer):
    class Meta:
        model = LvCommonWorkflow
        fields = '__all__'
class LvRejectionReasonSerializer(serializers.ModelSerializer):
    class Meta:
        model = LvRejectionReason
        fields = '__all__'
class LvApprovalReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveApprovalReport
        fields = '__all__'

class AttendanceReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendanceReport
        fields = '__all__'
class lvBalanceReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = lvBalanceReport
        fields = '__all__'

class CompensatoryLeaveAllocationSerializer(serializers.ModelSerializer):
    attendances = AttendanceSerializer(many=True, read_only=True)
    employee_name = serializers.SerializerMethodField()   # v1.11.0: the list showed the employee id

    class Meta:
        model = CompensatoryLeaveAllocation
        fields ='__all__'

    def validate_credited_days(self, v):   # v1.67.19 (field check): -5 days were credited
        if v is not None and v <= 0:
            from Translations.i18n import tr
            raise serializers.ValidationError(tr('Days to credit: enter more than 0.'))
        return v

    def get_employee_name(self, o):
        e = o.employee
        name = ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x)
        return f'{name} ({e.emp_code})' if name else e.emp_code

class CompensatoryLeaveRequestSerializer(serializers.ModelSerializer):
    employee_name = serializers.SerializerMethodField()   # v1.73.4 for the Compensatory work requests screen

    class Meta:
        model = CompensatoryLeaveRequest
        fields ='__all__'

    def get_employee_name(self, obj):
        e = getattr(obj, 'employee', None)
        if e is None:
            return ''
        name = ' '.join(x for x in [getattr(e, 'emp_first_name', '') or '', getattr(e, 'emp_last_name', '') or ''] if x)
        return f"{name} ({getattr(e, 'emp_code', '')})" if getattr(e, 'emp_code', '') else name
    

class CompensatoryLeaveBalanceSerializer(serializers.ModelSerializer):
    class Meta:
        model = CompensatoryLeaveBalance
        fields = '__all__'

class CompensatoryLeaveTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CompensatoryLeaveTransaction
        fields = '__all__'

class EmployeeYearlyCalendarSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeYearlyCalendar
        fields = '__all__'

class EmpOpeningsBlkupldSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = emp_leave_balance
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(EmpOpeningsBlkupldSerializer, self).to_representation(instance)
        if instance.leave_type:  
            rep['leave_type'] = instance.leave_type.name
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code
           
        return rep

class EmployeeRejoiningSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeRejoining
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(EmployeeRejoiningSerializer, self).to_representation(instance)
        if instance.deduct_from_leave_type:  
            rep['deduct_from_leave_type'] = instance.deduct_from_leave_type.name
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code     
        if instance.leave_request:    
            rep['leave_request'] = instance.leave_request.document_number   
        return rep
class DailyAttendanceSerializer(serializers.Serializer):
    date = serializers.DateField()
    status = serializers.CharField()
    leave_type = serializers.CharField(allow_null=True, required=False)

class AttendanceSummarySerializer(serializers.Serializer):
    summary = DailyAttendanceSerializer(many=True)
    total_present = serializers.IntegerField()
    total_absent = serializers.IntegerField()
class MonthlyAttendanceSummarySerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source='employee.emp_first_name', read_only=True)

    class Meta:
        model = MonthlyAttendanceSummary
        fields = [
            'id', 'employee', 'employee_name', 'month', 'year',
            'summary_data', 'total_present', 'total_absent'
        ]
class EmployeeOvertimeSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeOvertime
        fields = '__all__'

    def validate_hours(self, v):
        # v1.106.13 (QA 4/16) -5 hours of approved manual overtime was saved – the payslip's overtime went below 0 and cut the salary
        if v is not None and (v < 0 or v > 24):
            raise serializers.ValidationError(tr('Overtime hours: 0 to 24 in a day.'))
        return v

    def to_representation(self, instance):
        rep = super(EmployeeOvertimeSerializer, self).to_representation(instance)
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code  
        if instance.approved_by:
            rep['approved_by'] = instance.approved_by.username    
            rep['approved_by_name'] = _uname(instance.approved_by)   # v1.62.0 people: the person's name (the login name stays in 'approved_by')
        return rep

class LVEscalationRuleSerializer(serializers.ModelSerializer):
    request_type_name = serializers.CharField(
        source='workflow.request_type.name',
        read_only=True
    )

    approver_name = serializers.SerializerMethodField()   # v1.62.0 people: names, not login names
    escalate_to_name = serializers.SerializerMethodField()

    def get_approver_name(self, o):
        return _uname(getattr(o, 'approver', None))

    def get_escalate_to_name(self, o):
        return _uname(getattr(o, 'escalate_to', None))
    branch = serializers.PrimaryKeyRelatedField(source='workflow.branch',many=True,read_only=True)

    class Meta:
        model = LeaveApprovalLevels
        fields = [
            'id',
            'level',
            'workflow',
            'request_type_name',
            'approver',
            'approver_name',
            'branch',
            'escalate_to',
            'escalate_to_name',
            'escalate_after_days',
            'escalate_after_hours',
            'escalate_after_minutes',
        ]

        read_only_fields = [
            'request_type_name',
            'approver_name',
            'escalate_to_name'
        ]
class AttendanceRecheckSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendanceRecheck
        fields = '__all__'

    def to_representation(self, instance):
        # v1.62.10 (item 171): the Recheck list shows who answered, for which day (read-only, nothing stored)
        rep = super().to_representation(instance)
        att = getattr(instance, 'attendance', None)
        e = getattr(att, 'employee', None)
        rep['employee'] = getattr(e, 'id', None)
        rep['emp_code'] = getattr(e, 'emp_code', '') or ''
        rep['employee_name'] = ' '.join(x for x in [getattr(e, 'emp_first_name', ''), getattr(e, 'emp_last_name', '')] if x)
        rep['date'] = att.date.isoformat() if att and att.date else None
        # v1.67.16 (bug list item 4): a request HR sent and the employee has not answered yet
        waiting = instance.location == '__waiting__'
        rep['status'] = 'waiting' if waiting else 'confirmed'
        if waiting:
            rep['location'], rep['lat'], rep['lng'] = '', None, None
            rep['asked_at'] = rep.get('checked_at')
            rep['checked_at'] = None
        u = getattr(instance, 'requested_by', None)
        rep['requested_by_name'] = (getattr(u, 'username', '') or '') if u else ''
        return rep
class OvertimePolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = OvertimePolicy
        fields = '__all__'
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        rep['department'] = [dept.dept_name for dept in instance.department.all()]
        rep['designation'] = [desg.desgntn_job_title for desg in instance.designation.all()]
        rep['category'] = [cat.ctgry_title for cat in instance.category.all()]
        return rep
class OvertimeRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = OvertimeRule
        fields = '__all__'
    def to_representation(self, instance):
        rep = super().to_representation(instance)
        if instance.policy:
            rep['policy'] = instance.policy.name
        return rep
        
class AttendancePolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendancePolicy
        fields = '__all__'

    def to_internal_value(self, data):
        # v1.67.20 (1.67.17 import patch): a rounding that is not ticked hides its minutes on the screen, which then sends null –
        # the save failed with "early_check_out_minutes: This field may not be null". An empty minutes value keeps the stored /
        # default minutes.
        if hasattr(data, 'copy'):
            data = data.copy()
            for k in ('early_check_in_minutes', 'late_check_in_minutes', 'early_check_out_minutes', 'late_check_out_minutes'):
                if k in data and data.get(k) in (None, ''):
                    data.pop(k)
        return super().to_internal_value(data)

    def validate(self, attrs):   # v1.67.19 (field check): -5 minutes of early / late check-in and check-out were saved
        from Translations.i18n import tr
        errs = {k: tr('Enter 0 or more minutes.') for k in ('early_check_in_minutes', 'late_check_in_minutes', 'early_check_out_minutes', 'late_check_out_minutes')
                if attrs.get(k) is not None and attrs[k] < 0}
        if errs:
            raise serializers.ValidationError(errs)
        return super().validate(attrs)

class AttendanceCalendarSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source='employee.emp_first_name', read_only=True)
    leave_type_name = serializers.CharField(source='leave_type.name', read_only=True)

    class Meta:
        model = AttendanceCalendar
        fields = '__all__'

class AttendanceValidationPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendanceValidationPolicy
        fields = '__all__'
    def to_representation(self, instance):
            rep = super().to_representation(instance)
            if instance.branch:
                rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
                rep['department'] = [dept.dept_name for dept in instance.department.all()]
                rep['designation'] = [desg.desgntn_job_title for desg in instance.designation.all()]
                rep['category'] = [cat.ctgry_title for cat in instance.category.all()]
                rep['employee'] = [emp.emp_code for emp in instance.employee.all()]

            return rep
class LateComingPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = LateComingPolicy
        fields = '__all__'
    def to_representation(self, instance):
            rep = super().to_representation(instance)
            if instance.attendance_policy:
                rep['attendance_policy'] = instance.attendance_policy.name
                rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
                rep['department'] = [dept.dept_name for dept in instance.department.all()]
                rep['designation'] = [desg.desgntn_job_title for desg in instance.designation.all()]
                rep['category'] = [cat.ctgry_title for cat in instance.category.all()]
                rep['employee'] = [emp.emp_code for emp in instance.employee.all()]

            return rep
class EarlyExitPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = EarlyExitPolicy
        fields = '__all__'
    def to_representation(self, instance):
            rep = super().to_representation(instance)
            if instance.attendance_policy:
                rep['attendance_policy'] = instance.attendance_policy.name
                rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
                rep['department'] = [dept.dept_name for dept in instance.department.all()]
                rep['designation'] = [desg.desgntn_job_title for desg in instance.designation.all()]
                rep['category'] = [cat.ctgry_title for cat in instance.category.all()]
                rep['employee'] = [emp.emp_code for emp in instance.employee.all()]

            return rep

class EmpAttendancePolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = EmpAttendancePolicy
        fields = '__all__'

class AttendancePolicyAssignmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendancePolicyAssignment
        fields = '__all__'
class EmpBulkuploadOvertimeSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = EmployeeOvertime
        fields = '__all__'