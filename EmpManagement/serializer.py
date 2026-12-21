from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from zeo.workflow_utils import replace_existing_workflows
from EmpManagement.email_utils import warn_if_email_not_configured

from rest_framework import serializers
from rest_framework.validators import UniqueValidator
from django.core.validators import RegexValidator
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.contrib.contenttypes.models import ContentType
import datetime
from OrganisationManager .models import AssetAllocation
from calendars.serializer import WeekendCalendarSerailizer,HolidayCalandarSerializer,HolidaySerializer,EmployeeLeaveBalanceSerializer,LateinEarlyoutRequestSerializer
from calendars .models import holiday
from PayrollManagement .serializer import AdvanceSalaryRequestSerializer,LoanApplicationSerializer,PayslipSerializer,AirTicketRequestSerializer,EmployeeSalaryStructureSerializer
from decimal import Decimal
from calendar import month_name
from django.utils import timezone
from django.db import models  # Ensure models import is included


from .models import (emp_family,EmpJobHistory,EmpQualification,Emp_Documents,EmpLeaveRequest,emp_master,Emp_CustomField,
                    EmpFamily_CustomField,EmpJobHistory_CustomField,EmpQualification_CustomField,EmpDocuments_CustomField,
                    notification,Report,Doc_Report,RequestType,
                    GeneralRequest,GeneralRequestReport,EmployeeMarketingSkill,EmployeeProgramSkill,EmployeeLangSkill,Approval,
                    ApprovalLevel,RequestNotification,Emp_CustomFieldValue,EmailTemplate,EmailConfiguration,SelectedEmpNotify,NotificationSettings,
                    DocExpEmailTemplate,CommonWorkflow,Doc_CustomFieldValue,EmployeeBankDetail,Fam_CustomFieldValue,Qualification_CustomFieldValue,
                    JobHistory_CustomFieldValue,DocumentRequest,DocumentApprovalLevel,DocumentApproval,ResignationApprovalLevel,ResignationApproval,DocRequestEmailTemplate,
                    DocRequestNotification,EndOfService,EmployeeResignation,DocRequestType,ResignationEmailTemplate,ResignationRequestNotification,ApprovalWorkflow,DocumentApprovalWorkflow,ResignationApprovalWorkflow,document_type,
                    )

from OrganisationManager.serializer import CompanyPolicySerializer,AssetRequestSerializer
from calendars.models import employee_leave_request,assign_holiday
from UserManagement .models import CustomUser


'''employee set'''
#EMPLOYEE FAMILY

def _uname(u):
    """v1.62.0 people: "Name (code)" of a user (HRActions.names), else the login name."""
    if u is None:
        return None
    try:
        from HRActions.names import user_obj_name
        return user_obj_name(u) or u.username
    except Exception:
        return getattr(u, 'username', None)

class Fam_CustomFieldValueSerializer(serializers.ModelSerializer):
    def to_representation(self, instance):
        rep = super(Fam_CustomFieldValueSerializer, self).to_representation(instance)
        if instance.emp_custom_field:  # Check if emp_state_id is not None
            rep['emp_custom_field'] = instance.emp_custom_field
        return rep
    class Meta:
        model = Fam_CustomFieldValue
        fields = '__all__'
    
    def validate_emp_custom_field(self, value):
        # v1.12.0: was validate_field_name on a column that does not exist (never ran); the typed check of the
        # value itself is DataTools.forms.check_row (run for every value serializer)
        if not EmpFamily_CustomField.objects.filter(emp_custom_field__iexact=str(value or '').strip()).exists():
            raise serializers.ValidationError(f'There is no custom field called “{value}”. Add it in the form designer first.')
        return value
class EmpFam_CustomFieldSerializer(serializers.ModelSerializer):
    field_values = Fam_CustomFieldValueSerializer(many=True, read_only=True)
    class Meta:
        model = EmpFamily_CustomField
        fields = '__all__'
        extra_kwargs = {'emp_custom_field': {'required': True, 'allow_null': False, 'allow_blank': False}}   # v1.107.2 (QA 7/16) an empty body made a nameless record

class EmpFamSerializer(serializers.ModelSerializer):
    fam_custom_fields=Fam_CustomFieldValueSerializer(many=True, read_only=True, source='custom_field_values')
    created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    
    class Meta:
        model= emp_family
        fields = '__all__' 
    def to_representation(self, instance):
        rep = super(EmpFamSerializer, self).to_representation(instance)
        if instance.emp_id:  # Check if emp_state_id is not None
            rep['emp_id'] = instance.emp_id.emp_first_name + " " + instance.emp_id.emp_last_name
        return rep
    
#experiance
class JobHistory_CustomFieldValueSerializer(serializers.ModelSerializer):
    def to_representation(self, instance):
        rep = super(JobHistory_CustomFieldValueSerializer, self).to_representation(instance)
        if instance.emp_custom_field:  # Check if emp_state_id is not None
            rep['emp_custom_field'] = instance.emp_custom_field
        return rep
    class Meta:
        model = JobHistory_CustomFieldValue
        fields = '__all__'
    
    def validate_emp_custom_field(self, value):
        # v1.12.0: was validate_field_name on a column that does not exist (never ran); the typed check of the
        # value itself is DataTools.forms.check_row (run for every value serializer)
        if not EmpJobHistory_CustomField.objects.filter(emp_custom_field__iexact=str(value or '').strip()).exists():
            raise serializers.ValidationError(f'There is no custom field called “{value}”. Add it in the form designer first.')
        return value

class EmpJobHistory_Udf_Serializer(serializers.ModelSerializer):
    field_values = JobHistory_CustomFieldValueSerializer(many=True, read_only=True)
    class Meta:
        model = EmpJobHistory_CustomField
        fields = '__all__'
        extra_kwargs = {'emp_custom_field': {'required': True, 'allow_null': False, 'allow_blank': False}}   # v1.107.2 (QA 7/16) an empty body made a nameless record 


class EmpJobHistorySerializer(serializers.ModelSerializer):
    job_history_custom_fields=JobHistory_CustomFieldValueSerializer(many=True, read_only=True, source='custom_field_values')
    created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    class Meta:
        model= EmpJobHistory
        fields = '__all__' 
    def to_representation(self, instance):
        rep = super(EmpJobHistorySerializer, self).to_representation(instance)
        if instance.emp_id:  # Check if emp_state_id is not None
            rep['emp_id'] = instance.emp_id.emp_first_name + " " + instance.emp_id.emp_last_name
        return rep
 

#EMPLOYEE QUALIFICATION CREDENTIALS
class Qualification_CustomFieldValueSerializer(serializers.ModelSerializer):
    def to_representation(self, instance):
        rep = super(Qualification_CustomFieldValueSerializer, self).to_representation(instance)
        if instance.emp_custom_field:  # Check if emp_state_id is not None
            rep['emp_custom_field'] = instance.emp_custom_field
        return rep
    class Meta:
        model = Qualification_CustomFieldValue
        fields = '__all__'
    
    def validate_emp_custom_field(self, value):
        # v1.12.0: was validate_field_name on a column that does not exist (never ran); the typed check of the
        # value itself is DataTools.forms.check_row (run for every value serializer)
        if not EmpQualification_CustomField.objects.filter(emp_custom_field__iexact=str(value or '').strip()).exists():
            raise serializers.ValidationError(f'There is no custom field called “{value}”. Add it in the form designer first.')
        return value
    
class Emp_qf_udf_Serializer(serializers.ModelSerializer):
    field_values = Qualification_CustomFieldValueSerializer(many=True, read_only=True)
    class Meta:
        model = EmpQualification_CustomField
        fields = '__all__'
        extra_kwargs = {'emp_custom_field': {'required': True, 'allow_null': False, 'allow_blank': False}}   # v1.107.2 (QA 7/16) an empty body made a nameless record 

class Emp_qf_Serializer(serializers.ModelSerializer):
    qualification_fields=Qualification_CustomFieldValueSerializer(many=True, read_only=True, source='custom_field_values')
    created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    class Meta:
        model = EmpQualification
        fields = '__all__' 
    def to_representation(self, instance):
        rep = super(Emp_qf_Serializer, self).to_representation(instance)
        if instance.emp_id:  # Check if emp_state_id is not None
            rep['emp_id'] = instance.emp_id.emp_first_name + " " + instance.emp_id.emp_last_name
        return rep
 
class Document_typeSerializer(serializers.ModelSerializer):
    class Meta:
        model = document_type
        fields = '__all__'
 

#EMPLOYEE DOCUMENT CREDENTIALS
class DOC_CustomFieldValueSerializer(serializers.ModelSerializer):
    # content_type_name = serializers.SerializerMethodField()
    def to_representation(self, instance):
        rep = super(DOC_CustomFieldValueSerializer, self).to_representation(instance)
        if instance.emp_custom_field:  # Check if emp_state_id is not None
            rep['emp_custom_field'] = instance.emp_custom_field
        return rep
    class Meta:
        model = Doc_CustomFieldValue
        fields = '__all__'
    
    def validate_emp_custom_field(self, value):
        # v1.12.0: was validate_field_name on a column that does not exist (never ran); the typed check of the
        # value itself is DataTools.forms.check_row (run for every value serializer)
        if not EmpDocuments_CustomField.objects.filter(emp_custom_field__iexact=str(value or '').strip()).exists():
            raise serializers.ValidationError(f'There is no custom field called “{value}”. Add it in the form designer first.')
        return value
class EmpDocuments_Udf_Serializer(serializers.ModelSerializer):
    field_values = DOC_CustomFieldValueSerializer(many=True, read_only=True)
    class Meta:
        model = EmpDocuments_CustomField
        fields = '__all__'
        extra_kwargs = {'emp_custom_field': {'required': True, 'allow_null': False, 'allow_blank': False}}   # v1.107.2 (QA 7/16) an empty body made a nameless record

class DocumentSerializer(serializers.ModelSerializer):
    emp_id = serializers.PrimaryKeyRelatedField(queryset=emp_master.objects.all(),required=False)
    document_type = serializers.PrimaryKeyRelatedField(queryset=document_type.objects.all(),required=False,allow_null=True)
    doc_custom_fields=DOC_CustomFieldValueSerializer(many=True, read_only=True, source='custom_field_values')
    created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    class Meta:
        model = Emp_Documents
        fields = '__all__' 

    def to_internal_value(self, data):
        data = data.copy()

        if 'document_type' in data:
            value = data.get('document_type')

            if value not in ['', None]:
                if isinstance(value, str) and not value.isdigit():
                    document_type_obj = document_type.objects.filter(
                        type_name=value
                    ).first()

                    if document_type_obj:
                        data['document_type'] = document_type_obj.pk
                else:
                    data['document_type'] = int(value)

        # v1.40.1: the screen echoes emp_id the way GET shows it (the employee's name) or as the employee code;
        # resolve both to the pk instead of failing with "Expected pk value, received str."
        if 'emp_id' in data:
            value = data.get('emp_id')
            if isinstance(value, str) and value.strip() and not value.strip().isdigit():
                v = value.strip()
                emp = emp_master.objects.filter(emp_code__iexact=v).first()
                if emp is None:
                    from django.db.models import Value as _V, F
                    from django.db.models.functions import Concat, Trim, Coalesce
                    emp = emp_master.objects.annotate(
                        _full=Trim(Concat(Coalesce(F('emp_first_name'), _V('')), _V(' '), Coalesce(F('emp_last_name'), _V(''))))
                    ).filter(_full__iexact=v).first()
                if emp is not None:
                    data['emp_id'] = emp.pk
            elif value in ('', None) and self.instance is not None:
                data.pop('emp_id')   # blank on update keeps the employee

        return super().to_internal_value(data)

        
    def get_fields(self):
        fields = super().get_fields()
        fields['is_active'].read_only = True
        return fields

    def validate(self, attrs):
        # v1.13.0: the expiry date must be after the issue date (both are required by the table)
        inst = self.instance
        issued = attrs.get('emp_doc_issued_date', getattr(inst, 'emp_doc_issued_date', None))
        expiry = attrs.get('emp_doc_expiry_date', getattr(inst, 'emp_doc_expiry_date', None))
        if issued and expiry and expiry <= issued:
            raise serializers.ValidationError({'emp_doc_expiry_date': 'The expiry date must be after the issue date.'})
        if issued and issued > _zt_today():
            raise serializers.ValidationError({'emp_doc_issued_date': 'The issue date cannot be in the future.'})
        return attrs
    def to_representation(self, instance):
        rep = super(DocumentSerializer, self).to_representation(instance)
        if instance.emp_id:
            rep['emp_id'] = f"{instance.emp_id.emp_first_name or ''} {instance.emp_id.emp_last_name or ''}".strip()
            rep['emp_id_id'] = instance.emp_id_id          # v1.40.1: the pk, for the edit screen
            rep['employee_code'] = instance.emp_id.emp_code
        # if instance.emp_id:  # Check if emp_state_id is not None
        #     rep['emp_id'] = instance.emp_id.emp_first_name + " " + instance.emp_id.emp_last_name
        if instance.document_type:
            rep['document_type'] = instance.document_type.type_name
        return rep
    def create(self, validated_data):
        # Remove any non-existent or invalid fields
        writable_fields = ['emp_id', 'document_type', 'emp_doc_number', 'emp_doc_issued_date', 'emp_doc_expiry_date', 'emp_doc_document', 'is_active', 'created_by', 'updated_by']   # v1.13.0: emp_sl_no is not a field
        valid_data = {k: v for k, v in validated_data.items() if k in writable_fields}

        # Create the Emp_Documents object with valid data
        instance = Emp_Documents.objects.create(**valid_data)

        return instance
 
class DocBulkuploadSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True) 
    class Meta:
        model = Emp_Documents
        fields = '__all__'


# EMPLOYEE LEAVE REQUEST
class EmpLeaveRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmpLeaveRequest
        fields = '__all__' 
    def to_representation(self, instance):
        rep = super(EmpLeaveRequestSerializer, self).to_representation(instance)
        if instance.employee:  # Check if emp_state_id is not None
            rep['employee'] = instance.employee.emp_first_name + " " + instance.employee.emp_last_name
        
        return rep
"""employee"""


class Emp_CustomFieldValueSerializer(serializers.ModelSerializer):
    # content_type_name = serializers.SerializerMethodField()
    def to_representation(self, instance):
        rep = super(Emp_CustomFieldValueSerializer, self).to_representation(instance)
        if instance.emp_custom_field:  # Check if emp_state_id is not None
            rep['emp_custom_field'] = instance.emp_custom_field
        return rep
    class Meta:
        model = Emp_CustomFieldValue
        fields = '__all__'
    
    def validate_emp_custom_field(self, value):
        # v1.12.0: was validate_field_name on a column that does not exist (never ran); the typed check of the
        # value itself is DataTools.forms.check_row (run for every value serializer)
        if not Emp_CustomField.objects.filter(emp_custom_field__iexact=str(value or '').strip()).exists():
            raise serializers.ValidationError(f'There is no custom field called “{value}”. Add it in the form designer first.')
        return value
    
    
class CustomFieldSerializer(serializers.ModelSerializer):
    field_values = Emp_CustomFieldValueSerializer(many=True, read_only=True)
    class Meta:
        model = Emp_CustomField
        fields = '__all__' 
    
    
#emp bank details  
class EmpBankDetailsSerializer(serializers.ModelSerializer):
    # v1.13.0: spaces / lower case allowed on input, checked and cleaned in validate_iban_number
    iban_number = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=40)

    class Meta:
        model = EmployeeBankDetail
        fields = '__all__'

    def validate_iban_number(self, value):
        # v1.40.1: one rule for every screen – the company's country decides (UAE: AE + 21 digits; other countries: any
        # country's IBAN, 15–34 characters), mod-97 check digits; the same check as the employee page and the import
        if value in (None, ''):
            return value
        from EmployeeProfile.validators import clean_iban
        try:
            return clean_iban(value) or None
        except ValueError as e:
            raise serializers.ValidationError(str(e))

class EmpBankBulkuploadSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)
    class Meta:
        model = EmployeeBankDetail
        fields = '__all__'
#Employee Skills
class EmpMarketSkillSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeMarketingSkill
        fields = '__all__'
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['marketing_skill'] = instance.marketing_skill.marketing if instance.marketing_skill else None
        return representation
class EmpPrgrmSkillSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeProgramSkill
        fields = '__all__'
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['program_skill'] = instance.program_skill.programming_language if instance.program_skill else None
        return representation
class EmpLangSkillSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeLangSkill
        fields = '__all__'
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['language_skill'] = instance.language_skill.language if instance.language_skill else None
        return representation
from rest_framework import serializers
from django.conf import settings
import os
import json
from .models import Report
class EmployeeReportSerializer(serializers.ModelSerializer):
    # report_data = serializers.SerializerMethodField()
    class Meta:
        model = Report
        fields = '__all__'
    # def get_report_data(self, obj):
    #     if obj.report_data:
    #         try:
    #             file_path = os.path.join(settings.MEDIA_ROOT, obj.report_data.name)
    #             with open(file_path, 'r') as f:
    #                 return json.load(f)
    #         except Exception as e:
    #             return {"error": str(e)}
    #     return None

class DocumentReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = Doc_Report
        fields = '__all__'

class GeneralReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = GeneralRequestReport
        fields = '__all__'

class EmployeeFilterSerializer(serializers.ModelSerializer):
    class Meta:
        model = emp_master
        fields = ['id','emp_code', 'emp_first_name', 'emp_last_name']

def _request_details(req, request=None):   # v1.40.1: what the approver needs to see on the approvals page (general / document requests)
    if req is None:
        return {}
    emp = getattr(req, 'employee', None)
    rt = getattr(req, 'request_type', None)
    d = {
        'id': req.id,
        'document_number': req.document_number,
        'employee': getattr(emp, 'emp_code', None),
        'employee_name': ' '.join(x for x in [getattr(emp, 'emp_first_name', ''), getattr(emp, 'emp_last_name', '')] if x).strip() if emp else '',
        'request_type': getattr(rt, 'name', None) or getattr(rt, 'type_name', None) or '',
        'reason': req.reason,
        'total': getattr(req, 'total', None),
        'remarks': req.remarks,
        'status': req.status,
        'branch': getattr(getattr(req, 'branch', None), 'branch_name', None),
        'created_at_date': req.created_at_date,
        'document_url': '',
    }
    doc = getattr(req, 'request_document', None)
    if doc:
        try:
            d['document_url'] = request.build_absolute_uri(doc.url) if request else doc.url
        except Exception:
            d['document_url'] = ''
    return d


class ApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()
    request_details = serializers.SerializerMethodField()   # v1.40.1

    class Meta:
        model = Approval
        fields = '__all__'

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "delegate_to_name": _uname(obj.deligate_to),   # v1.62.0 people
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }

    def get_request_details(self, obj):   # v1.40.1
        return _request_details(obj.general_request, self.context.get('request'))

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if instance.general_request:
            rep['general_request'] = instance.general_request.document_number
            rep['employee_id'] = getattr(instance.general_request.employee, 'emp_code', None)   # v1.40.1
        if instance.approver:
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        if instance.deligate_to:
            rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None
        return rep

class LvRqstApprovalSerializer(serializers.ModelSerializer):
    from calendars.serializer import LvApprovalSerializer
    approvals = LvApprovalSerializer(many=True, read_only=True)  # Include approval details
    leave_type = serializers.SerializerMethodField()

    class Meta:
        model = employee_leave_request
        fields = ['id', 'approvals','start_date','end_date','leave_type','reason','document_number']
    def get_leave_type(self, obj):
        # Safely return the leave type name if it exists
        return getattr(obj.leave_type, 'name', None)
        
class GeneralRequestApprovalSerializer(serializers.ModelSerializer):
    approvals = ApprovalSerializer(many=True, read_only=True)  # Include approval details

    class Meta:
        model = GeneralRequest
        fields = ['id', 'approvals','document_number', 'reason', 'status', 'created_at_date','request_type','remarks']
        # fields = ['id', 'doc_number', 'reason', 'status', 'created_at_date', 'approvals']


class DocRequestSerializer(serializers.ModelSerializer):
    document_numbering_details = serializers.SerializerMethodField()
    class Meta:
        model = DocumentRequest
        fields = '__all__'
    def get_document_numbering_details(self, obj):
        return {
            "document_number": obj.document_number,
            "prefix": obj.document_number.split('-')[0] if obj.document_number else None,
            # "year": obj.document_number.split('-')[1] if obj.document_number else None,
        }
    
    def to_representation(self, instance):
        rep = super(DocRequestSerializer, self).to_representation(instance)
        if instance.request_type:  
            rep['request_type'] = instance.request_type.type_name
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code
        if instance.branch:
            rep['branch']=instance.branch.branch_name
        
        return rep
    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        employee = data.get("employee")
        request_type = data.get("request_type")

        if employee and request_type:

            workflow = DocumentApprovalWorkflow.objects.filter(
                request_type=request_type,
                branch__in=[employee.emp_branch_id]
            ).first()

            if not workflow:
                workflow = DocumentApprovalWorkflow.objects.filter(
                    request_type=request_type
                ).first()

            # v1.40.1: no workflow / no level for this document type -> the request is approved automatically by the
            # post_save signal (like leave, loans, advances since 1.37.1); it used to be refused with "Approval workflow is not configured."
            approval_type = workflow.approval_type if workflow else 'no_approval'

            if approval_type == "reporting_manager":
                if __import__('LeavePolicy.approvers', fromlist=['pick']).pick(getattr(employee, 'emp_reporting_manager', None), employee)[0] is None:   # v1.73.19 (item 5): no manager → branch HR → company HR → admin
                    raise serializers.ValidationError({
                        "reporting_manager": "Employee has no reporting manager. Set it in Employee Master before raising this request."
                    })

        return data


class EmployeeResignationSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeResignation
        fields = '__all__'
    
# v1.13.0: employee code numbering (EmployeeProfile) – off when the app is not installed / migrated
def _auto_code_on(branch_id):
    try:
        from django.apps import apps as _apps
        if not _apps.is_installed('EmployeeProfile'):
            return False
        from EmployeeProfile.services import auto_code_enabled
        return auto_code_enabled(branch_id)
    except Exception:
        return False


def _auto_code_any():
    try:
        from django.apps import apps as _apps
        if not _apps.is_installed('EmployeeProfile'):
            return False
        from EmployeeProfile.services import table_ready
        from EmployeeProfile.models import EmployeeCodeSetting
        return table_ready('EmployeeProfile_employeecodesetting') and EmployeeCodeSetting.objects.filter(enabled=True).exists()
    except Exception:
        return False


# v1.13.0: one code per marital status (the model also lists 'divorced' / 'widow'; old rows keep them)
MARITAL_CODES = {'m': 'M', 'married': 'M', 's': 'S', 'single': 'S', 'unmarried': 'S', 'd': 'D', 'divorced': 'D',
                 'w': 'W', 'widow': 'W', 'widowed': 'W', 'widower': 'W'}


def marital_code(v):
    if v in (None, ''):
        return v
    return MARITAL_CODES.get(str(v).strip().lower(), v)


#EMPLOYEE SERIALIZER
def _login_link_problem(request, u):
    """v1.107.2 (security test on 1.107.1): an HR manager linked an employee record to any login – the server's system
    administrator, or a colleague's login, which then saw that employee's payslips and raised requests in his name. The link of a
    login to an employee is a user-rights change: a company administrator (or a user with the right to manage user rights), a login
    of this company, never a system administrator. '' = allowed."""
    if request is None or getattr(request.user, 'is_superuser', False):
        return ''
    try:
        from django.db import connection
        from AccessControl.access import ctx
        from tenant_users.tenants.models import UserTenantPermissions
        c = ctx(request)
        if not (c.admin or c.model_right('change', UserTenantPermissions)):
            return 'Only a company administrator can link a login to an employee (Settings › Users or Give access).'
        if u is None:
            return ''
        if u.is_superuser:
            return 'A system administrator\'s login is not linked to an employee.'
        try:
            from ZeoCloud.services import is_platform_admin
            if is_platform_admin(u):
                return 'A system administrator\'s login is not linked to an employee.'
        except Exception:   # noqa: BLE001
            pass
        sch = getattr(connection, 'schema_name', '') or ''
        if sch and sch != 'public' and not u.tenants.filter(schema_name=sch).exists():
            return f'The login {u.username} is not a login of this company.'
    except Exception:   # noqa: BLE001 – when in doubt, refuse
        return 'The login could not be checked – link it from Settings › Users.'
    return ''


class EmpSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(read_only=True)
    announcements = serializers.SerializerMethodField()
    projects = serializers.SerializerMethodField() 
    airticket_request      =  AirTicketRequestSerializer(many=True,read_only=True,source='airticket_requests')
    document_requests      = DocRequestSerializer(many=True, read_only=True)
    emp_salary  = EmployeeSalaryStructureSerializer(many=True, read_only=True, source='salary_structures')
    payslip  = PayslipSerializer(many=True, read_only=True, source='payslips')
    emp_bank = EmpBankDetailsSerializer(many=True,read_only=True, source='bank_details')
    advance_salary_requests   =  AdvanceSalaryRequestSerializer(many=True, read_only=True)
    loan_requests   =  LoanApplicationSerializer(many=True, read_only=True, source='loan')
    assets_requests   =  AssetRequestSerializer(many=True, read_only=True, source='asset_requests')
    requests = GeneralRequestApprovalSerializer(many=True, read_only=True, source='generalrequest_set')
    leave_rqsts = LvRqstApprovalSerializer(many=True, read_only=True, source='employee_leave_request_set')
    leave_balance = EmployeeLeaveBalanceSerializer(many=True, read_only=True, source='emp_leave_balance_set')
    custom_fields = Emp_CustomFieldValueSerializer(many=True, read_only=True, source='custom_field_values')
    emp_family = EmpFamSerializer(many=True, read_only=True)
    emp_documents = DocumentSerializer(many=True, read_only=True)
    emp_qualification = Emp_qf_Serializer(many=True, read_only=True)
    emp_job_history = EmpJobHistorySerializer(many=True, read_only=True)
    emp_market_skills = EmpMarketSkillSerializer(many=True, read_only=True)
    emp_prgrm_skills = EmpPrgrmSkillSerializer(many=True, read_only=True)
    emp_lang_skills= EmpLangSkillSerializer(many=True, read_only=True)
    policy_file = CompanyPolicySerializer(many=True, read_only=True)
    emp_weekend_calendar = WeekendCalendarSerailizer(required=False, read_only=True)
    holiday_calendar = HolidayCalandarSerializer(required=False, read_only=True)
    holidays = serializers.SerializerMethodField()
    branch                 = serializers.SerializerMethodField()
    resignation_requests   =  EmployeeResignationSerializer(many=True, read_only=True, source='resignations')
    lateinearlyout_request =  LateinEarlyoutRequestSerializer(many=True, read_only=True, source='lateinearlyout')
    
    
    
    # created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    # updated_by = serializers.HiddenField(default=serializers.CurrentUserDefault())


    def validate_person_id(self, value):
        if value and len(value) != 14:
            raise serializers.ValidationError(
                "Person ID must be exactly 14 characters."
            )
        return value

    # ---- v1.7.2: checks and conveniences for every way an employee is saved (screens, import, API) ----
    # Linked fields may arrive as names (the GET answer shows names); they are turned back into ids.
    NAME_FIELDS = {
        'emp_reporting_manager': ('UserManagement.CustomUser', 'username'),
        'emp_reports_to': ('EmpManagement.emp_master', 'emp_code'),   # v1.26.0: line manager as an employee
        'emp_branch_id': ('OrganisationManager.brnch_mstr', 'branch_name'),
        'work_location': ('OrganisationManager.brnch_mstr', 'branch_name'),
        'visa_location': ('OrganisationManager.brnch_mstr', 'branch_name'),
        'emp_dept_id': ('OrganisationManager.dept_master', 'dept_name'),
        'emp_desgntn_id': ('OrganisationManager.desgntn_master', 'desgntn_job_title'),
        'emp_ctgry_id': ('OrganisationManager.ctgry_master', 'ctgry_title'),
        'emp_nationality': ('Core.Nationality', 'N_name'),
        'emp_relegion': ('Core.ReligionMaster', 'religion'),
        'emp_country_id': ('Core.cntry_mstr', 'country_name'),
        'emp_state_id': ('Core.state_mstr', 'state_name'),
    }
    CALENDAR_FIELDS = {'emp_weekend_calendar': 'calendars.weekend_calendar', 'holiday_calendar': 'calendars.holiday_calendar'}
    BLOOD_GROUPS = ('A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-')

    def to_internal_value(self, data):
        from django.apps import apps as _apps
        if hasattr(data, 'getlist'):
            # keep a QueryDict (form posts: empty file / unticked box rules), but a changeable copy without deep-copying files
            from django.http import QueryDict
            copy = QueryDict(mutable=True)
            for key in data.keys():
                copy.setlist(key, data.getlist(key))
            data = copy
        else:
            data = dict(data)
        for field, (model, attr) in self.NAME_FIELDS.items():
            v = data.get(field)
            if isinstance(v, str) and v.strip() and not v.strip().isdigit():
                obj = _apps.get_model(model).objects.filter(**{attr + '__iexact': v.strip()}).first()
                if obj is not None:
                    data[field] = obj.pk
        if 'emp_marital_status' in data and data.get('emp_marital_status') not in (None, ''):
            data['emp_marital_status'] = marital_code(data.get('emp_marital_status'))   # v1.13.0
        for field in ('barcode_number', 'person_id'):
            if field in data and (data[field] is None or str(data[field]).strip() in ('', 'null')):
                data[field] = None
            elif field in data and isinstance(data[field], str):
                data[field] = data[field].strip()
        calendars = {}
        for f in list(self.CALENDAR_FIELDS):
            if f in data:
                calendars[f] = data.get(f)
                del data[f]
        ret = super().to_internal_value(data)
        errors = {}
        for field, raw in calendars.items():
            if isinstance(raw, dict):
                raw = raw.get('id')
            if raw in (None, '', 'null'):
                ret[field] = None
                continue
            obj = _apps.get_model(self.CALENDAR_FIELDS[field]).objects.filter(pk=raw).first() if str(raw).isdigit() else None
            if obj is None:
                errors[field] = 'This calendar does not exist.'
            else:
                ret[field] = obj
        if errors:
            raise serializers.ValidationError(errors)
        return ret

    def validate_emp_code(self, value):
        value = (value or '').strip()
        if not value:
            # v1.13.0: an empty code is filled on save when employee code numbering is on (checked in validate)
            if self.instance is None and _auto_code_any():
                return ''
            raise serializers.ValidationError('Enter the employee code.')
        qs = emp_master.objects.filter(emp_code__iexact=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(f'Employee code "{value}" is already used.')
        return value

    def validate(self, attrs):
        import re
        inst = self.instance
        errors = {}
        # v1.67.6 (setup) item 9: one login – one employee (a login linked to a second employee is refused)
        u = attrs.get('users')
        if u is not None and emp_master.objects.filter(users=u).exclude(pk=getattr(inst, 'pk', None)).exists():
            other = emp_master.objects.filter(users=u).exclude(pk=getattr(inst, 'pk', None)).first()
            raise serializers.ValidationError({'users': [f'The login {u.username} already belongs to {other.emp_first_name or ""} {other.emp_last_name or ""} ({other.emp_code}).'.replace('  ', ' ')]})
        if 'users' in attrs and (getattr(inst, 'users_id', None) if inst is not None else None) != getattr(u, 'pk', None):
            _bad = _login_link_problem(self.context.get('request'), u)   # v1.107.2 (security test on 1.107.1)
            if _bad:
                try:
                    from Translations.i18n import tr as _tr
                    _bad = _tr(_bad) if not getattr(u, 'username', None) or u.username not in _bad else _bad
                except Exception:   # noqa: BLE001
                    pass
                raise serializers.ValidationError({'users': [_bad]})

        def now(k):
            return attrs[k] if k in attrs else (getattr(inst, k, None) if inst is not None else None)

        def changed(k):
            return k in attrs and (inst is None or attrs[k] != getattr(inst, k, None))

        if inst is None or 'emp_first_name' in attrs:
            if not (now('emp_first_name') or '').strip():
                errors['emp_first_name'] = 'Enter the first name.'
        if inst is None or 'emp_branch_id' in attrs:
            if not now('emp_branch_id'):
                errors['emp_branch_id'] = 'Choose the branch.'
        # v1.13.0: empty employee code only when numbering is on for the branch (filled in create)
        if inst is None and not (attrs.get('emp_code') or '').strip() and 'emp_branch_id' not in errors:
            b = now('emp_branch_id')
            if not _auto_code_on(getattr(b, 'pk', b)):
                errors['emp_code'] = 'Enter the employee code (automatic numbering is off for this branch).'
        dob, joined = now('emp_date_of_birth'), now('emp_joined_date')
        if dob and changed('emp_date_of_birth') and dob > _zt_today():
            errors['emp_date_of_birth'] = 'The date of birth cannot be in the future.'
        if dob and joined and (changed('emp_date_of_birth') or changed('emp_joined_date')) and 'emp_date_of_birth' not in errors:
            age = joined.year - dob.year - ((joined.month, joined.day) < (dob.month, dob.day))
            if age < 18:   # v1.13.0: UAE minimum age for full employment (15-18 only as juveniles with a permit)
                errors['emp_joined_date'] = 'The employee must be at least 18 years old on the joining date (UAE minimum age for employment). Check the date of birth and the joining date.'
        for k in ('emp_mobile_number_1', 'emp_mobile_number_2'):
            v = (attrs.get(k) or '').strip()
            if v and changed(k) and (not re.fullmatch(r'\+?[0-9 ()\-]{6,24}', v) or len(re.sub(r'\D', '', v)) < 7):
                errors[k] = 'Enter a valid phone number (digits, spaces, + and -).'
        if 'emp_blood_group' in attrs and attrs['emp_blood_group']:
            bg = re.sub(r'\s+', '', str(attrs['emp_blood_group'])).upper().replace('POSITIVE', '+').replace('NEGATIVE', '-').replace('POS', '+').replace('NEG', '-')
            if bg not in self.BLOOD_GROUPS:
                if changed('emp_blood_group'):
                    errors['emp_blood_group'] = 'Use A+, A-, B+, B-, AB+, AB-, O+ or O-.'
            else:
                attrs['emp_blood_group'] = bg
        # v1.12.0: a reporting manager who (directly or indirectly) reports to this employee would make a loop
        if inst is not None and changed('emp_reporting_manager') and now('emp_reporting_manager'):
            mgr = now('emp_reporting_manager')
            mgr_id = getattr(mgr, 'pk', mgr)
            if inst.users_id and mgr_id == inst.users_id:
                errors['emp_reporting_manager'] = 'An employee cannot be their own reporting manager.'
            else:
                try:
                    from django.apps import apps as _apps
                    if _apps.is_installed('OrgStructure'):
                        from OrgStructure.services import would_loop_manager
                        if would_loop_manager(inst.pk, mgr_id):
                            errors['emp_reporting_manager'] = 'This manager already reports (directly or indirectly) to the employee – choose another manager.'
                except Exception:
                    pass
        # v1.22.0: the reporting manager must be a user of this company (else approvals wait for someone who cannot open it)
        if changed('emp_reporting_manager') and now('emp_reporting_manager') and 'emp_reporting_manager' not in errors:
            try:
                from django.db import connection as _cn
                from UserManagement.models import CustomUser as _CU
                mgr = now('emp_reporting_manager')
                mgr_id = getattr(mgr, 'pk', mgr)
                if _cn.schema_name != 'public' and not _CU.objects.filter(pk=mgr_id, tenants__schema_name=_cn.schema_name).exists():
                    errors['emp_reporting_manager'] = 'This user does not belong to this company – choose a user of the company as reporting manager.'
            except Exception:
                pass
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    def _user(self):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        return user if getattr(user, 'is_authenticated', False) else None

    def _active_flag(self):
        raw = getattr(self, 'initial_data', {}).get('is_active') if hasattr(self, 'initial_data') else None
        if raw is None or raw == '':
            return None
        return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')

    
    class Meta:
        model = emp_master
        fields = '__all__' 
        extra_kwargs = {
            # uniqueness of the code is checked (ignoring upper / lower case) in validate_emp_code
            'emp_code': {'validators': [], 'required': False, 'allow_blank': True},   # v1.13.0: blank = numbered on save when numbering is on
            'person_id': {'validators': [RegexValidator(r'^[A-Za-z0-9-]{14}$', 'Person ID must be exactly 14 letters or digits.'), UniqueValidator(queryset=emp_master.objects.all(), message='This Person ID is already used by another employee.')]},
            'barcode_number': {'validators': [UniqueValidator(queryset=emp_master.objects.all(), message='This attendance card / barcode is already used by another employee.')]},
        }
    def create(self, validated_data):
        validated_data['is_active'] = True  # Force is_active to True
        if self._user() and not validated_data.get('created_by'):
            validated_data['created_by'] = self._user()
        if not (validated_data.get('emp_code') or '').strip():
            # v1.13.0: next number of the branch's rule; the rule row stays locked until the employee is saved
            from django.db import transaction
            from EmployeeProfile.services import allocate_code
            b = validated_data.get('emp_branch_id')
            with transaction.atomic():
                validated_data['emp_code'] = allocate_code(getattr(b, 'pk', b))
                if not validated_data['emp_code']:
                    raise serializers.ValidationError({'emp_code': 'Enter the employee code.'})
                return super().create(validated_data)
        return super().create(validated_data)
    # v1.16.0 (D15): leave balances / leave requests / salary rows each read their leave type or salary component again
    # (one query per row: ~1,100 of the employee list's queries). The rows are read exactly as before (same query, same
    # order); only the linked leave type / component comes from one read per request.
    _SHARED_LINKS = (('emp_leave_balance_set', 'leave_type', 'calendars.leave_type'),
                     ('employee_leave_request_set', 'leave_type', 'calendars.leave_type'),
                     ('salary_structures', 'component', 'PayrollManagement.SalaryComponent'))

    def _share_linked_rows(self, instance):
        from django.apps import apps as _apps
        ctx = self.context if isinstance(self.context, dict) else {}
        known = ctx.setdefault('_shared_link_rows', {})
        cache = getattr(instance, '_prefetched_objects_cache', None)
        if cache is None:
            cache = instance._prefetched_objects_cache = {}
        wanted = {f.source for f in self.fields.values() if getattr(f, 'source', None)}   # v1.56.1 the light list leaves them out
        for rel, fk, label in self._SHARED_LINKS:
            if rel not in wanted:
                continue
            manager = getattr(instance, rel, None)
            if manager is None or rel in cache:
                continue
            qs = manager.all()
            rows = list(qs)                               # the same query the nested list runs
            if label not in known:
                known[label] = {o.pk: o for o in _apps.get_model(label)._default_manager.all()}
            field = rows[0]._meta.get_field(fk) if rows else None
            for row in rows:
                obj = known[label].get(getattr(row, field.attname))
                if obj is not None:
                    field.set_cached_value(row, obj)
            cache[rel] = qs                               # the nested list iterates these rows

    def to_representation(self, instance):
        try:
            self._share_linked_rows(instance)
        except Exception:
            pass
        rep = super(EmpSerializer, self).to_representation(instance)
        if rep.get('emp_marital_status'):   # v1.13.0: old rows may hold 'divorced' / 'widow' – screens and filters see one code
            rep['emp_marital_status'] = marital_code(rep['emp_marital_status'])
        if instance.emp_state_id:  # Check if emp_state_id is not None
            rep['emp_state_id'] = instance.emp_state_id.state_name
        if instance.emp_country_id:  
            rep['emp_country_id'] = instance.emp_country_id.country_name
        if instance.emp_desgntn_id:  
            rep['emp_desgntn_id'] = instance.emp_desgntn_id.desgntn_job_title
        if instance.emp_dept_id:  
            rep['emp_dept_id'] = instance.emp_dept_id.dept_name
        if instance.emp_ctgry_id:
            rep['emp_ctgry_id'] =instance.emp_ctgry_id.ctgry_title
        if instance.emp_branch_id:
            rep['emp_branch_id'] =instance.emp_branch_id.branch_name
        if instance.emp_nationality:
            rep['emp_nationality'] =instance.emp_nationality.N_name
        if instance.emp_relegion:
            rep['emp_relegion'] =instance.emp_relegion.religion
        if instance.emp_reporting_manager:
            rep['emp_reporting_manager'] =instance.emp_reporting_manager.username
            rep['emp_reporting_manager_name'] = _uname(instance.emp_reporting_manager)   # v1.62.0 people: the person's name (the login name stays in 'emp_reporting_manager')
        if instance.work_location:
                    rep['work_location'] =instance.work_location.branch_name
        if instance.visa_location:
            rep['visa_location'] =instance.visa_location.branch_name
        return rep
    def update(self, instance, validated_data):
        try:   # v1.80.0 (#210): branch / department / designation / category of an employee with salary or leave only through the change wizard
            from django.apps import apps as _apps
            if _apps.is_installed('HRActions') and not self.context.get('change_wizard'):
                from HRActions.figures import lock_problem
                _p = lock_problem(instance, validated_data)
                if _p:
                    raise serializers.ValidationError(_p)
        except ImportError:
            pass
        if 'is_active' not in validated_data:
            validated_data['is_active'] = instance.is_active
        if self._user():
            validated_data['updated_by'] = self._user()
        # "Employee Is Active" on the edit screens: the employee's status, and its login with it
        active = self._active_flag()
        if active is not None:
            validated_data['emp_status'] = active
            if active != bool(instance.is_active):
                validated_data['is_active'] = active
                linked = instance.users
                if linked is not None and (not active or instance.is_ess or validated_data.get('is_ess')):
                    linked.is_active = active
                    linked.save(update_fields=['is_active'])
        return super().update(instance, validated_data)        
    
    def _holidays_in_list(self, obj):
        """v1.62.0 speed: in the employee list the holiday assignments are read once and the holidays of the same set of
        calendars are serialised once (5 queries per employee before). Same calendars and holidays as below."""
        from calendars.serializer import HolidaySerializer
        ctx = self.context
        if ctx.get('_emp_hol_assign') is None:
            rows = []
            for a in assign_holiday.objects.prefetch_related('branch', 'department', 'category', 'employee'):
                rows.append((a.related_to, a.holiday_model_id, {x.pk for x in a.branch.all()}, {x.pk for x in a.department.all()},
                             {x.pk for x in a.category.all()}, {x.pk for x in a.employee.all()}))
            ctx['_emp_hol_assign'] = rows
            ctx['_emp_hol_data'] = {}
        cals = set()
        for rel, cal, br, dp, ct, em in ctx['_emp_hol_assign']:
            if (rel == 'branch' and obj.emp_branch_id_id and obj.emp_branch_id_id in br) or \
               (rel == 'department' and obj.emp_dept_id_id and obj.emp_dept_id_id in dp) or \
               (rel == 'category' and obj.emp_ctgry_id_id and obj.emp_ctgry_id_id in ct) or \
               (rel == 'employee' and obj.pk in em):
                cals.add(cal)
        key = frozenset(cals)
        if key not in ctx['_emp_hol_data']:
            holidays = holiday.objects.filter(calendar__in=cals).order_by('start_date', 'id')
            ctx['_emp_hol_data'][key] = HolidaySerializer(holidays, many=True).data
        return ctx['_emp_hol_data'][key]

    def get_holidays(self, obj):
        from calendars.serializer import HolidaySerializer
        if isinstance(self.context, dict) and self.parent is not None and getattr(self.context.get('view'), 'action', '') == 'list':
            return self._holidays_in_list(obj)

        # Collect all applicable holiday calendars for this employee
        holiday_calendars = set()

        # 1️⃣ Branch-level holidays
        if obj.emp_branch_id:
            holiday_calendars.update(
                assign_holiday.objects.filter(
                    related_to="branch",
                    branch=obj.emp_branch_id
                ).values_list("holiday_model", flat=True)
            )

        # 2️⃣ Department-level holidays
        if obj.emp_dept_id:
            holiday_calendars.update(
                assign_holiday.objects.filter(
                    related_to="department",
                    department=obj.emp_dept_id
                ).values_list("holiday_model", flat=True)
            )

        # 3️⃣ Category-level holidays
        if obj.emp_ctgry_id:
            holiday_calendars.update(
                assign_holiday.objects.filter(
                    related_to="category",
                    category=obj.emp_ctgry_id
                ).values_list("holiday_model", flat=True)
            )

        # 4️⃣ Employee-level holidays
        holiday_calendars.update(
            assign_holiday.objects.filter(
                related_to="employee",
                employee=obj
            ).values_list("holiday_model", flat=True)
        )

        # 5️⃣ Now fetch all holidays from these calendars
        holidays = holiday.objects.filter(calendar__in=holiday_calendars).order_by('start_date', 'id')   # v1.15.1: by date
        return HolidaySerializer(holidays, many=True).data
    def get_announcements(self, obj):
        from OrganisationManager .models import Announcement
        now = timezone.now()
        # v1.13.0: direct, branch, department, designation, category and company-wide announcements within their dates
        from OrganisationManager.announcements import announcements_for, announcement_targets
        # v1.16.0 (D15): the announcement targets are read once per request (the list serialises every employee)
        ctx = self.context if isinstance(self.context, dict) else {}
        if ctx.get('_announcement_targets') is None:
            ctx['_announcement_targets'] = announcement_targets()
        announcements = announcements_for(obj, now=now, targets=ctx['_announcement_targets'])
        return announcements.values(
            "id", "title", "message", "created_at", "is_sticky",
            "allow_comments", "attachment","schedule_at","expires_at"
        )
    def get_projects(self, obj):
        from ProjectManagement .serializer import ProjectSerializer  # to avoid circular import
        from ProjectManagement .models import Project

        # v1.23.0 (Phase 0): the projects are serialised once per request, not once per employee
        ctx = self.context if isinstance(self.context, dict) else None
        if ctx is not None and getattr(self, 'many_parent', None) is None and ctx.get('view') is not None and getattr(ctx['view'], 'action', '') == 'list':
            if ctx.get('_emp_projects') is None:
                qs = Project.objects.prefetch_related('managers', 'members', 'tasks__task_managers', 'tasks__task_members',
                                                      'tasks__stage', 'tasks__project')
                data, by_emp = {}, {}
                for p, d in zip(qs, ProjectSerializer(qs, many=True).data):
                    data[p.pk] = d
                    for e in list(p.managers.all()) + list(p.members.all()):
                        lst = by_emp.setdefault(e.pk, [])
                        if p.pk not in lst:
                            lst.append(p.pk)
                ctx['_emp_projects'] = (data, by_emp)
            data, by_emp = ctx['_emp_projects']
            return [data[i] for i in by_emp.get(obj.pk, [])]
        projects = Project.objects.filter(
            models.Q(managers=obj) | models.Q(members=obj)
        ).distinct()
        return ProjectSerializer(projects, many=True).data
    def get_branch(self, obj):
        if obj.emp_branch_id:
            return {
                "id": obj.emp_branch_id.id,
                "name": obj.emp_branch_id.branch_name
            }
        return None 
class EmplistSerializer(serializers.ModelSerializer):
    class Meta:
        model = emp_master
        fields = ['emp_code', 'emp_first_name', 'emp_last_name', 'emp_profile_pic','id','is_active','emp_branch_id',
                  'emp_dept_id','emp_desgntn_id','emp_ctgry_id']
    def to_representation(self, instance):
        rep = super(EmplistSerializer, self).to_representation(instance)
        if instance.emp_desgntn_id:  
            rep['emp_desgntn_id'] = instance.emp_desgntn_id.desgntn_job_title
        if instance.emp_dept_id:  
            rep['emp_dept_id'] = instance.emp_dept_id.dept_name
        if instance.emp_ctgry_id:
            rep['emp_ctgry_id'] =instance.emp_ctgry_id.ctgry_title
        if instance.emp_branch_id:
            rep['emp_branch_id'] =instance.emp_branch_id.branch_name
        # v1.26.0: name for drop-downs (leave requests showed the code only)
        rep['emp_name'] = ' '.join(x for x in (instance.emp_first_name, instance.emp_last_name) if x)
        rep['branch_id'] = instance.emp_branch_id_id
        return rep
class EmpBulkUploadSerializer(serializers.ModelSerializer):
    # v1.12.0: custom field VALUES of the new employee ([{emp_custom_field, field_value}]); this used to create
    # field definitions with an emp_master argument they do not have (TypeError)
    emp_custom_fields = serializers.ListField(child=serializers.DictField(), required=False, write_only=True)
    file = serializers.FileField(write_only=True) 
    class Meta:
        model = emp_master
        fields = '__all__'

    def create(self, validated_data):
        custom_fields_data = validated_data.pop('emp_custom_fields', [])
        file=validated_data.pop('file', None)
        instance = super().create(validated_data)
        for custom_field_data in custom_fields_data:
            name = custom_field_data.get('emp_custom_field')
            if name and custom_field_data.get('field_value') not in (None, ''):
                Emp_CustomFieldValue(emp_master=instance, emp_custom_field=name, field_value=custom_field_data.get('field_value')).save()
        return instance

class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = notification
        fields = '__all__'


class NotSerializer(serializers.ModelSerializer):
    class Meta:
        model = notification
        fields = '__all__'

class RequestTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = RequestType
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(RequestTypeSerializer, self).to_representation(instance)
        if instance.salary_component:  # Check if emp_state_id is not None
            rep['salary_component'] = instance.salary_component.name
        if instance.branch:
           rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        return rep
class EmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_type=attrs.get("template_type")
        temp=EmailTemplate.objects.filter(template_type=template_type)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_name": f"{template_type} template already exists."
        })
        return attrs


class ReqNotifySerializer(serializers.ModelSerializer):
    class Meta:
        model = RequestNotification
        fields = '__all__'
    
    def to_representation(self, instance):
        rep = super(ReqNotifySerializer, self).to_representation(instance)
        rep['recipient_user'] = instance.recipient_user.username if instance.recipient_user else None
        rep['recipient_employee'] = instance.recipient_employee.emp_first_name if instance.recipient_employee else None
        # rep['approval'] = instance.approval.id if instance.approval else None
        return rep


class EmailConfigurationSerializer(serializers.ModelSerializer):
    email_host_password = serializers.CharField(write_only=True, required=False, max_length=120)   # v1.107.2 kept encrypted (fits the column)
    class Meta:
        model = EmailConfiguration
        fields = '__all__'
    def validate(self, attrs):
        if attrs.get("is_active"):
            if not attrs.get("email_host_user") and not (self.instance is not None and 'email_host_user' not in attrs and self.instance.email_host_user):   # v1.107.2 an edit keeps the saved user
                raise serializers.ValidationError({
                    "email_host_user": "This field is required when the configuration is active."
                })

            if not attrs.get("email_host_password") and not (self.instance is not None and self.instance.email_host_password):   # v1.107.2 an edit keeps the saved password
                raise serializers.ValidationError({
                    "email_host_password": "This field is required when the configuration is active."
                })

        return attrs
    
    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Mask the password field
        data['email_host_password'] = '********' if instance.email_host_password else ''
        return data
    
class CommonWorkflowSerializer(serializers.ModelSerializer):
    class Meta:
        model = CommonWorkflow
        fields = '__all__'

class GeneralRequestSerializer(serializers.ModelSerializer):
    approvals = ApprovalSerializer(many=True, read_only=True)
    document_numbering_details = serializers.SerializerMethodField()

    class Meta:
        model = GeneralRequest
        fields = '__all__'

    def get_document_numbering_details(self, obj):
        return {
            "document_number": obj.document_number,
            "prefix": obj.document_number.split('-')[0] if obj.document_number else None,
            # "year": obj.document_number.split('-')[1] if obj.document_number else None,
        }
    def to_internal_value(self, data):
        # v1.13.0: `total` is stored in whole dirhams (integer column). Accept 125 / 125.00, refuse 125.50 with a clear message.
        raw = data.get('total') if hasattr(data, 'get') else None
        if raw not in (None, ''):
            from decimal import Decimal, InvalidOperation
            try:
                amt = Decimal(str(raw).replace(',', '').strip())
            except InvalidOperation:
                raise serializers.ValidationError({'total': 'Enter the amount as a number of dirhams, e.g. 125.'})
            if amt != amt.to_integral_value():
                raise serializers.ValidationError({'total': 'Enter the amount in whole dirhams (AED) – fils cannot be stored. Round it, e.g. 125 instead of 125.50, or submit receipts as an expense claim.'})
            if amt < 0:
                raise serializers.ValidationError({'total': 'The amount cannot be negative.'})
            if str(raw) != str(int(amt)):
                data = data.copy() if hasattr(data, 'copy') else dict(data)
                data['total'] = str(int(amt))
        return super().to_internal_value(data)
    def to_representation(self, instance):
        rep = super(GeneralRequestSerializer, self).to_representation(instance)
        if instance.employee:  
            rep['employee'] = instance.employee.emp_code
        if instance.request_type:  
            rep['request_type'] = instance.request_type.name
        if instance.branch:
            rep['branch']=instance.branch.branch_name
        return rep
    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        request_type = data.get("request_type")
        employee = data.get("employee")
        if request_type is None or employee is None:   # v1.40.1: partial update (approve / remarks) has neither
            return data

        if request_type.use_common_workflow:
            first_level = CommonWorkflow.objects.order_by("level").first()

            if not first_level:
                # v1.73.2 (test run): the bare "Approval levels are not configured." did not say what to do
                raise serializers.ValidationError({
                    "approval": (f'The request type "{request_type.name}" uses the common approval workflow, which has no levels yet. '
                                 'HR: add the levels of the common approval workflow, or untick "Use the common approval workflow" '
                                 'on the request type and set its own approval levels (e.g. reporting manager).')
                })

            approval_type = 'multi_approval'   # v1.40.1: CommonWorkflow has no approval_type (AttributeError before)

        else:
            workflow = ApprovalWorkflow.objects.filter(
                request_type=request_type,
                branch__in=[employee.emp_branch_id]
            ).first()

            if not workflow:
                workflow = ApprovalWorkflow.objects.filter(
                    request_type=request_type
                ).first()

            # v1.40.1: no workflow / no level for this request type -> approved automatically by the post_save signal
            # (like leave, loans, advances since 1.37.1); it used to be refused with "Approval workflow is not configured."
            approval_type = workflow.approval_type if workflow else 'no_approval'

        if approval_type == "reporting_manager" and __import__('LeavePolicy.approvers', fromlist=['pick']).pick(getattr(employee, 'emp_reporting_manager', None), employee)[0] is None:   # v1.73.19 (item 5)
            raise serializers.ValidationError({
                "reporting_manager": "Employee has no reporting manager."
            })

        levels = self.initial_data.get("levels", [])
        cleaned_levels = []

        for level in levels:
            approver = level.get("approver")
            level_type = level.get("approval_type")

            if approver == 0:
                approver = None

            if level_type in ["no_approval", "reporting_manager"]:
                approver = None

            if level_type == "multi_approval" and not approver:
                raise serializers.ValidationError({
                    "approver": "Approver is required for multi approval level."
                })

            level["approver"] = approver
            cleaned_levels.append(level)

        self._validated_levels = cleaned_levels

        return data
        
        
    
def _workflow_levels(approval_type, levels_data, level_model):
    """v1.40.1: the level rows a workflow gets from the form. No approval / reporting manager have one fixed level
    (the form still sends an empty row with approver 0 - it used to fail with 'Invalid pk "0"' / 'levels: This field is required');
    multi approval needs an approver on every level and the levels are numbered 1..n in the order given."""
    if approval_type == 'reporting_manager':
        return [{'level': 1, 'role': 'Reporting Manager', 'approver': None}]
    if approval_type != 'multi_approval':
        return [{'level': 1, 'role': 'Auto Level', 'approver': None}]
    out = []
    for i, ld in enumerate(levels_data or []):
        ld = dict(ld)
        ld.pop('workflow', None)
        if not ld.get('approver'):
            raise serializers.ValidationError({'levels': [f'Level {i + 1}: choose an approver (or change the approval type to "No approval").']})
        ld['level'] = i + 1
        out.append(ld)
    if not out:
        raise serializers.ValidationError({'levels': ['Add at least one approval level with an approver (or choose "No approval").']})
    return out


class ApprovalLevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = ApprovalLevel
        fields = ['id', 'level', 'role', 'approver', 'escalate_to', 'escalate_after_days', 'escalate_after_hours', 'escalate_after_minutes']
        extra_kwargs = {'role': {'required': False, 'allow_blank': True, 'allow_null': True}, 'level': {'required': False}}   # v1.40.1

    def to_internal_value(self, data):   # v1.40.1: the form sends 0 / '' for "no approver"
        data = data.copy() if hasattr(data, 'copy') else dict(data)
        for k in ('approver', 'escalate_to'):
            if data.get(k) in (0, '0', '', 'null', None):
                data[k] = None
        if data.get('level') in ('', None):
            data['level'] = 1
        return super().to_internal_value(data)

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        if instance.approver:
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        return rep


class ApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = ApprovalLevelSerializer(many=True, required=False)   # v1.40.1: not needed for "No approval" / "Reporting manager"
    # created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = ApprovalWorkflow
        fields = '__all__'

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        if instance.request_type:
            rep['request_type'] = instance.request_type.name
        if instance.branch.exists():
            rep['branch'] = [b.branch_name for b in instance.branch.all()]
        return rep

    def create(self, validated_data):
        levels_data = validated_data.pop('levels', [])
        branches = validated_data.pop('branch', [])

        levels_data = _workflow_levels(validated_data.get('approval_type'), levels_data, ApprovalLevel)   # v1.40.1
        replace_existing_workflows(ApprovalWorkflow, branches, request_type=validated_data.get('request_type'))  # latest configuration wins
        workflow = ApprovalWorkflow.objects.create(**validated_data)
        workflow.branch.set(branches)

        for level_data in levels_data:
            ApprovalLevel.objects.create(workflow=workflow, **level_data)

        return workflow

    def update(self, instance, validated_data):

        levels_data = validated_data.pop('levels', None)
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

        if branches is not None:
            instance.branch.set(branches)

        if levels_data is not None or instance.approval_type != 'multi_approval':   # v1.40.1: a type change rewrites the fixed level too

            instance.levels.all().delete()

            # existing logic
            if instance.approval_type == 'multi_approval':

                for level_data in _workflow_levels('multi_approval', levels_data, ApprovalLevel):   # v1.40.1
                    ApprovalLevel.objects.create(
                        workflow=instance,
                        **level_data
                    )

            elif instance.approval_type == 'reporting_manager':

                ApprovalLevel.objects.create(
                    workflow=instance,
                    level=1,
                    role='Reporting Manager',
                    approver=None
                )

            elif instance.approval_type == 'no_approval':

                ApprovalLevel.objects.create(
                    workflow=instance,
                    level=1,
                    role='Auto Level',
                    approver=None
                )

        return instance
    

class SelectedEmpNotifySerializer(serializers.ModelSerializer):
    class Meta:
        model = SelectedEmpNotify
        fields = '__all__'

class NotificationSettingsSerializer(serializers.ModelSerializer):
        class Meta:
            model = NotificationSettings
            fields = '__all__'
        def validate_branch(self, value):
                instance = getattr(self, 'instance', None)

                # Convert single value to list if needed
                if not isinstance(value, (list, tuple)):
                    value = [value]

                # v1.62.0 reports (P1-6): one setting per branch AND document type – the expiry task looks them up by both
                # (a second document type of a branch was refused, so only one type could ever alert)
                dt = (getattr(self, 'initial_data', None) or {}).get('document_type') if hasattr(self, 'initial_data') else None
                if dt is None and instance is not None:
                    dt = instance.document_type_id
                qs = NotificationSettings.objects.filter(branch__in=value)
                dt_id = getattr(dt, 'pk', dt)
                if str(dt_id or '').isdigit():
                    qs = qs.filter(document_type_id=int(dt_id))

                if instance:
                    qs = qs.exclude(id=instance.id)

                if qs.exists():
                    raise serializers.ValidationError(
                        "One or more selected branches already have notification settings for this document type."
                    )

                return value
        def to_representation(self, instance):
            rep = super().to_representation(instance)

            rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
            rep['notify_users'] = [user.username for user in instance.notify_users.all()]
            rep['Department'] = [dept.dept_name for dept in instance.Department.all()]
            rep['Designation'] = [desgntn.desgntn_job_title for desgntn in instance.Designation.all()]
            rep['Category'] = [ctgry.ctgry_title for ctgry in instance.Category.all()]
            return rep
class DocExpEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocExpEmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_name=attrs.get("template_name")
        temp=DocExpEmailTemplate.objects.filter(template_name=template_name)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_name": f"{template_name} template already exists."
        })
        return attrs

class DocRequestTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocRequestType
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(DocRequestTypeSerializer, self).to_representation(instance)
        if instance.branch:
           rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        return rep

class DocApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()
    request_details = serializers.SerializerMethodField()   # v1.40.1
    class Meta:
        model = DocumentApproval
        fields = '__all__'

    def get_delegation_details(self, obj):
        return {
            "delegate_to_id": obj.deligate_to.id if obj.deligate_to else None,
            "delegate_to": obj.deligate_to.username if obj.deligate_to else None,
            "delegate_to_name": _uname(obj.deligate_to),   # v1.62.0 people
            "response": obj.deligate_response,
            "is_deligate": obj.is_deligate,
        }

    def get_request_details(self, obj):   # v1.40.1
        return _request_details(obj.document_request, self.context.get('request'))

    def to_representation(self, instance):
        rep = super(DocApprovalSerializer, self).to_representation(instance)
        if instance.approver:
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        if instance.document_request:
            rep['document_request'] = instance.document_request.document_number
            rep['employee_id'] = getattr(instance.document_request.employee, 'emp_code', None)   # v1.40.1
        if instance.deligate_to:
            rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None
        return rep
        
class DocApprovalLevelSerializer(serializers.ModelSerializer):
    approver = serializers.PrimaryKeyRelatedField(
        queryset=CustomUser.objects.all(),   # Replace User with the correct model if different
        required=False,
        allow_null=True
    )

    class Meta:
        model = DocumentApprovalLevel
        fields = '__all__'
        extra_kwargs = {'role': {'required': False, 'allow_blank': True, 'allow_null': True}, 'level': {'required': False}}   # v1.40.1

    def to_internal_value(self, data):
        data = data.copy() if hasattr(data, 'copy') else dict(data)

        if data.get("approver") in [0, "0", "", "null", None]:
            data["approver"] = None
        if data.get('level') in ('', None):   # v1.40.1
            data['level'] = 1

        return super().to_internal_value(data)

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        if instance.approver:
            rep["approver"] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        return rep
    
class DocumentApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = DocApprovalLevelSerializer(source='document_levels', many=True, required=False)   # v1.40.1: not needed for "No approval" / "Reporting manager"

    class Meta:
        model = DocumentApprovalWorkflow
        fields = '__all__'
    def to_representation(self, instance):
        rep = super(DocumentApprovalWorkflowSerializer, self).to_representation(instance)
        if instance.request_type:  
            rep['request_type'] = instance.request_type.type_name
        if instance.branch:
           rep['branch'] = [branch.branch_name for branch in instance.branch.all()]
        return rep

    def create(self, validated_data):
        levels_data = validated_data.pop('document_levels', [])
        branches = validated_data.pop('branch', [])

        if not validated_data.get('request_type'):   # v1.37.1: a workflow without a document type could be saved and was never used
            raise serializers.ValidationError({'request_type': 'Choose the document request type (Requests → Setup → Doc. request types).'})
        levels_data = _workflow_levels(validated_data.get('approval_type'), levels_data, DocumentApprovalLevel)   # v1.40.1
        replace_existing_workflows(DocumentApprovalWorkflow, branches, request_type=validated_data.get('request_type'))  # latest configuration wins
        workflow = DocumentApprovalWorkflow.objects.create(**validated_data)
        workflow.branch.set(branches)

        for level_data in levels_data:
            level_data.pop('workflow', None)
            DocumentApprovalLevel.objects.create(
                workflow=workflow,
                **level_data
            )

        return workflow

    def update(self, instance, validated_data):
        # ✅ FIX KEY
        levels_data = validated_data.pop('document_levels', None)
        branches = validated_data.pop('branch', None)

        instance.request_type = validated_data.get('request_type', instance.request_type)
        instance.approval_type = validated_data.get('approval_type', instance.approval_type)
        instance.save()

        if branches is not None:
            instance.branch.set(branches)

        if levels_data is not None or instance.approval_type != 'multi_approval':   # v1.40.1: a type change rewrites the fixed level too
            levels_data = _workflow_levels(instance.approval_type, levels_data, DocumentApprovalLevel)   # v1.40.1
            # ✅ FIX RELATION NAME
            instance.document_levels.all().delete()

            for level_data in levels_data:
                level_data.pop('workflow', None)
                DocumentApprovalLevel.objects.create(
                    workflow=instance,
                    **level_data
                )

        return instance
    
class ResignationApprovalLevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = ResignationApprovalLevel
        fields = '__all__'
    def to_representation(self, instance):
        rep = super().to_representation(instance)

        if not instance.role:
            if instance.workflow.approval_type == 'reporting_manager':
                rep['role'] = "Reporting Manager"
            elif instance.workflow.approval_type == 'no_approval':
                rep['role'] = "Auto Approval"
            else:
                rep['role'] = "Approver"

        if instance.workflow.approval_type == 'reporting_manager':
            employee = self.context.get('employee')

            if employee and getattr(employee, 'emp_reporting_manager', None):
                rep['approver'] = employee.emp_reporting_manager.username
                rep['approver_name'] = _uname(employee.emp_reporting_manager)   # v1.62.0 people
            else:
                rep['approver'] = None

        elif instance.approver:
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')

        return rep
        
class ResignationApprovalSerializer(serializers.ModelSerializer):
    delegation_details = serializers.SerializerMethodField()
    class Meta:
        model = ResignationApproval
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
        rep = super().to_representation(instance)

        # ✅ FIX: no early return
        if instance.resignation_request:
            rep['resignation_request'] = instance.resignation_request.document_number

        if instance.approver:
            rep['approver'] = instance.approver.username
            rep['approver_name'] = _uname(instance.approver)   # v1.62.0 people: the person's name (the login name stays in 'approver')
        if instance.deligate_to: 
            rep['deligate_to'] = instance.deligate_to.id if instance.deligate_to else None

        return rep
        
        
class ResignationApprovalWorkflowSerializer(serializers.ModelSerializer):
    levels = ResignationApprovalLevelSerializer(many=True,source='resignation_levels')
    # created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = ResignationApprovalWorkflow
        fields = '__all__'

    def to_representation(self, instance):

        instance = ResignationApprovalWorkflow.objects.prefetch_related(
            'resignation_levels'
        ).get(id=instance.id)

        rep = super().to_representation(instance)

        rep['levels'] = ResignationApprovalLevelSerializer(
            instance.resignation_levels.all().order_by('level'),
            many=True,
            context=self.context
        ).data

        rep['branch'] = [
            b.branch_name for b in instance.branch.all()
        ] if instance.branch.exists() else []

        return rep

    def create(self, validated_data):
        levels_data = validated_data.pop('levels', None)
        if levels_data is None:
            levels_data = validated_data.pop('resignation_levels', [])

        branches = validated_data.pop('branch', [])

        replace_existing_workflows(ResignationApprovalWorkflow, branches)  # latest configuration wins
        workflow = ResignationApprovalWorkflow.objects.create(**validated_data)

        if branches:
            workflow.branch.set(branches)


        if workflow.approval_type == 'multi_approval':

            for level_data in levels_data:
                level_data.pop('workflow', None)  # safety

                ResignationApprovalLevel.objects.create(
                    workflow=workflow,
                    **level_data
                )

        elif workflow.approval_type == 'no_approval':

            ResignationApprovalLevel.objects.create(
                workflow=workflow,
                level=1,
                role='Auto Level',
                approver=None
            )

        elif workflow.approval_type == 'reporting_manager':

            reporting_manager = None

            request = self.context.get('request')

            if request and hasattr(request.user, 'employee'):
                reporting_manager = request.user.employee.reporting_manager

            ResignationApprovalLevel.objects.create(
                workflow=workflow,
                level=1,
                role='Reporting Manager',
                approver=reporting_manager
            )

        return workflow


    def update(self, instance, validated_data):
        levels_data = validated_data.pop('resignation_levels', None)
        branches = validated_data.pop('branch', None)

        # ---------------- UPDATE MAIN FIELDS ---------------- #
        instance.approval_type = validated_data.get(
            'approval_type',
            instance.approval_type
        )
        instance.save()

        # ---------------- UPDATE BRANCH ---------------- #
        if branches is not None:
            instance.branch.set(branches)

        # ---------------- UPDATE LEVELS ---------------- #
        instance.resignation_levels.all().delete()

        # ✅ MULTI APPROVAL
        if instance.approval_type == 'multi_approval':

            # 🚨 VALIDATION
            if not levels_data:
                raise serializers.ValidationError({
                    "levels": "At least one level is required for multi approval"
                })

            for index, level_data in enumerate(levels_data, start=1):

                # Remove unwanted keys if present
                level_data.pop('workflow', None)
                level_data.pop('id', None)

                # ✅ Ensure proper ordering
                level_data['level'] = index

                ResignationApprovalLevel.objects.create(
                    workflow=instance,
                    **level_data
                )

        # ✅ NO APPROVAL
        elif instance.approval_type == 'no_approval':

            ResignationApprovalLevel.objects.create(
                workflow=instance,
                level=1,
                role='Auto Level',
                approver=None
            )

        # ✅ REPORTING MANAGER
        elif instance.approval_type == 'reporting_manager':

            reporting_manager = None

            request = self.context.get('request')

            if request and hasattr(request.user, 'employee'):
                reporting_manager = request.user.employee.reporting_manager

            ResignationApprovalLevel.objects.create(
                workflow=instance,
                level=1,
                role='Reporting Manager',
                approver=reporting_manager
            )

        return instance
    
    
        
        
class ResignationTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ResignationEmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_type=attrs.get("template_type")
        temp=ResignationEmailTemplate.objects.filter(template_type=template_type)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_type": f"{template_type} template already exists."
        })
        return attrs
class DocRequestEmailTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocRequestEmailTemplate
        fields = '__all__'
    def validate(self, attrs):
        template_type=attrs.get("template_type")
        temp=DocRequestEmailTemplate.objects.filter(template_type=template_type)
        if self.instance:
            temp=temp.exclude(id=self.instance.id)
        if __import__('EmpManagement.utils', fromlist=['x']).template_scope_clash(temp, attrs, self.instance):   # v1.73.19 (item 7): other branches allowed
            raise serializers.ValidationError({"template_name": f"{template_type} template already exists."
        })
        return attrs
class DocRequestNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocRequestNotification
        fields = '__all__'
class EmployeeResignationSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeResignation
        fields = '__all__'
    def validate(self, data):
        # Email is best-effort: the request is saved and the in-app notification is created even when
        # Settings -> Email Configuration is missing or incomplete (it used to block every request).
        warn_if_email_not_configured()
        employee = data.get('employee')

        if not employee:
            raise serializers.ValidationError({
                "employee": "Employee is required."
            })
        # v1.62.11 (EOS settings): the last working day cannot be before the joining date (Leavers › New leaver checked it already)
        _lwd = data.get('last_working_date', getattr(self.instance, 'last_working_date', None))
        if _lwd and employee.emp_joined_date and _lwd < employee.emp_joined_date:
            raise serializers.ValidationError({
                "last_working_date": "The last working day is before the joining date."
            })
        # v1.73.1 (ESS test B6) the employee's own resignation: dated today or at most 7 days back, the last working day not in the
        # past (a resignation dated 01/01/2025 with the last working day 31/01/2025 was sent). HR entering one keeps any date.
        _req = self.context.get('request') if hasattr(self, 'context') else None
        _own = bool(_req and getattr(_req, 'user', None) and employee.users_id and employee.users_id == _req.user.id)
        if _own and self.instance is None:
            from django.utils import timezone as _tz
            from datetime import timedelta as _td
            _today = _zt_today()
            _on = data.get('resigned_on')
            if _on and _on < _today - _td(days=7):
                raise serializers.ValidationError({
                    "resigned_on": __import__('Translations.i18n', fromlist=['tr']).tr('The date of resignation can be at most 7 days back (from {0:%d/%m/%Y}). Ask HR for an earlier date.', _today - _td(days=7))   # v1.73.3: translated
                })
            if _on and _on > _today + _td(days=90):
                raise serializers.ValidationError({
                    "resigned_on": "The date of resignation can be at most 90 days ahead."
                })
            if _lwd and _lwd < _today:
                raise serializers.ValidationError({
                    "last_working_date": "The last working day cannot be in the past."
                })

        # ✅ FIX 1: correct ManyToMany filtering + stable selection
        workflow = ResignationApprovalWorkflow.objects.filter(
           branch=employee.emp_branch_id 
        ).order_by('-id').first()

        if not workflow and __import__('ZeoAdmin.approval_defaults', fromlist=['x']).fill_missing():   # v1.88.0 (#203) no chain: "No approval" is made, never refused
            workflow = ResignationApprovalWorkflow.objects.filter(
               branch=employee.emp_branch_id 
            ).order_by('-id').first()
        if not workflow:
            raise serializers.ValidationError({
                "workflow": "Resignation approval workflow is not configured for this branch."
            })

        # ✅ Reporting manager check
        if workflow.approval_type == 'reporting_manager':
            if not employee.emp_reporting_manager:
                raise serializers.ValidationError({
                    "employee": "This employee does not have a reporting manager assigned."
                })

        # ✅ Multi approval check
        if workflow.approval_type == 'multi_approval':
            if not workflow.resignation_levels.exists():
                raise serializers.ValidationError({
                    "approval_level": "Approval levels are not configured for this workflow."
                })

        # ✅ FIX 2: handle update case
        qs = EmployeeResignation.objects.filter(
            employee=employee,
            status__in=['Pending', 'Approved']
        )

        if self.instance:
            qs = qs.exclude(id=self.instance.id)

        if qs.exists():
            raise serializers.ValidationError(
                "You already have an active resignation request."
            )

        return data

    def to_representation(self, instance):
        rep = super().to_representation(instance)

        # ✅ employee code
        if instance.employee:
            rep['employee'] = instance.employee.emp_code
        if instance.branch:
            rep['branch']=instance.branch.branch_name
        

        # ✅ get current (latest) approval
        latest_approval = instance.resign_approvals.order_by('-level').first()

        rep['approver'] = (
            latest_approval.approver.id
            if latest_approval and latest_approval.approver
            else None
        )

        return rep

class EndOfServiceSerializer(serializers.ModelSerializer):
    employee_code = serializers.CharField(source='resignation.employee.emp_code', read_only=True)
    employee_name = serializers.CharField(source='resignation.employee.emp_first_name', read_only=True)
    designation = serializers.CharField(source='resignation.employee.emp_desgntn_id.desgntn_job_title', read_only=True)  # Assume designation has name
    department = serializers.CharField(source='resignation.employee.emp_dept_id.dept_name', read_only=True)  # Assume department has name
    work_status = serializers.SerializerMethodField()
    basic_salary = serializers.SerializerMethodField()
    per_day_gratuity = serializers.SerializerMethodField()
    final_month_salary = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    last_payroll_processed = serializers.SerializerMethodField()
    asset_return_pending = serializers.SerializerMethodField()
    asset_clearance = serializers.SerializerMethodField()

    class Meta:
        model = EndOfService
        fields = [
            'id','employee_code', 'employee_name', 'designation', 'department',
            'date_of_joining', 'date_of_resignation_termination', 'last_working_date',
            'notice_period_days', 'total_service_days', 'net_number_of_days_worked',
            'leave_days_without_pay', 'leave_balance', 'last_month_salary',
            'gratuity_days', 'gratuity_amount', 'notice_pay', 'status', 'processed_date','basic_salary','work_status',
            'per_day_gratuity','air_ticket','final_month_salary','last_payroll_processed','asset_return_pending','asset_clearance'

        ]
        # fields = '__all__'
    def get_work_status(self, obj):
        return obj.resignation.get_termination_type_display()

    def get_basic_salary(self, obj):
        from PayrollManagement.models import EmployeeSalaryStructure,Payslip
        from PayrollManagement.basic import base_of   # v1.73.7: the categories ticked for gratuity (default: every Basic line)
        return base_of(obj.resignation.employee, 'gratuity')
    def get_asset_return_pending(self, obj):
        employee = obj.resignation.employee
        try:  # v1.12.0: AssetPlus exit clearance (assets, custody, undecided damage / loss, deductions left)
            from AssetPlus.services import clearance
            return clearance(employee.pk)['blocked']
        except Exception:
            pass
        return AssetAllocation.objects.filter(
            employee=employee,
            returned_date__isnull=True
        ).exists()

    def get_asset_clearance(self, obj):
        try:  # v1.12.0: what blocks the final settlement (AssetPlus)
            from AssetPlus.services import clearance
            c = clearance(obj.resignation.employee_id)
            return {'blocked': c['blocked'], 'waived': c['waived'], 'recovery_due': str(c['recovery_due']), 'items': [i['text'] for i in c['items']]}
        except Exception:
            return None
    def get_per_day_gratuity(self, obj):
        basic = self.get_basic_salary(obj)
        return round(basic / 30, 2) if basic else 0.0
    def get_last_payroll_processed(self, obj):
        employee = obj.resignation.employee
        latest_payslip = employee.payslips.filter(
            status__in=['paid', 'Approved']
        ).order_by(
            '-payroll_run__year', '-payroll_run__month'
        ).first()

        if latest_payslip and latest_payslip.payroll_run:
            month = month_name[latest_payslip.payroll_run.month]
            year = latest_payslip.payroll_run.year
            return f"{month} {year}"
        return None
class EscalationRuleSerializer(serializers.ModelSerializer):
    request_type = serializers.CharField(source='workflow.request_type.name',read_only=True)
    approver_name = serializers.SerializerMethodField()   # v1.62.0 people: names, not login names
    escalate_to_name = serializers.SerializerMethodField()

    def get_approver_name(self, o):
        return _uname(getattr(o, 'approver', None))

    def get_escalate_to_name(self, o):
        return _uname(getattr(o, 'escalate_to', None))
    branch = serializers.PrimaryKeyRelatedField(source='workflow.branch',many=True,read_only=True)
    class Meta:
        model = ApprovalLevel
        fields = [
            'id',
            'level',
            'role',
            'request_type',
            'branch',
            'approver',
            'approver_name',
            'escalate_to',
            'escalate_to_name',
            'escalate_after_days',
            'escalate_after_hours',
            'escalate_after_minutes',
        ]

        # v1.62.10 (item 174): escalate_to is no longer read-only – the Escalation screen of general requests could not set
        # whom a level escalates to (the PUT answered 200 and kept the old value); the other five escalation APIs allow it
        read_only_fields = [
            'level',
            'role',
            'approver',
            'request_type',
            'branch',
            'approver_name',
            'escalate_to_name'
        ]
class ResignationRequestNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = ResignationRequestNotification
        fields = '__all__'

    def to_representation(self, instance):
        rep = super(ResignationRequestNotificationSerializer, self).to_representation(instance)
        rep['recipient_user'] = instance.recipient_user.username if instance.recipient_user else None
        rep['recipient_employee'] = instance.recipient_employee.emp_first_name if instance.recipient_employee else None
        # rep['approval'] = instance.approval.id if instance.approval else None
        return rep

