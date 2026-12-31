from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from zeo.report_files import report_file, report_rel  # v1.7.0: report files per company and report
from django.shortcuts import render
from django.conf import settings
from datetime import date
import logging
logger = logging.getLogger(__name__)   # v1.40.1
from django.utils import timezone
from openpyxl import load_workbook
from .models import (emp_family,Emp_Documents,EmpJobHistory,EmpLeaveRequest,EmpQualification,GeneralRequest,RequestType,
                     emp_master,notification,EmpFamily_CustomField,EmpJobHistory_CustomField,
                     EmpQualification_CustomField,EmpDocuments_CustomField,LanguageSkill,MarketingSkill,ProgrammingLanguageSkill,Emp_CustomField,Report,Doc_Report,GeneralRequest,RequestType,GeneralRequestReport,EmployeeLangSkill,EmployeeProgramSkill,
                     EmployeeMarketingSkill,Approval,ApprovalLevel,RequestNotification,Emp_CustomFieldValue,
                     EmailTemplate,EmailConfiguration,SelectedEmpNotify,NotificationSettings,DocExpEmailTemplate,CommonWorkflow,Doc_CustomFieldValue,EmployeeBankDetail,Fam_CustomFieldValue,Qualification_CustomFieldValue,JobHistory_CustomFieldValue,
                     DocumentApprovalLevel,DocumentApproval,DocumentRequest,ResignationApprovalLevel,ResignationApproval,DocRequestEmailTemplate,DocRequestNotification,EndOfService,EmployeeResignation,DocRequestType,ResignationEmailTemplate,ResignationRequestNotification,
                     ApprovalWorkflow,DocumentApprovalWorkflow,ResignationApprovalWorkflow,document_type
                     )
from .serializer import (Emp_qf_Serializer,EmpFamSerializer,EmpSerializer,NotificationSerializer,RequestTypeSerializer,
                         EmpJobHistorySerializer,EmpLeaveRequestSerializer,DocumentSerializer,GeneralRequestSerializer,
                         GeneralReportSerializer,EmpMarketSkillSerializer,EmployeeReportSerializer,EmpBulkUploadSerializer,CustomFieldSerializer,
                         EmpFam_CustomFieldSerializer,EmpJobHistory_Udf_Serializer,Emp_qf_udf_Serializer,EmpDocuments_Udf_Serializer,
                         DocBulkuploadSerializer,DocumentReportSerializer,EmpPrgrmSkillSerializer,EmpLangSkillSerializer,ApprovalSerializer,ApprovalLevelSerializer,
                         ReqNotifySerializer,Emp_CustomFieldValueSerializer,EmailTemplateSerializer,EmployeeFilterSerializer,EmailConfigurationSerializer,SelectedEmpNotifySerializer,
                         NotificationSettingsSerializer,DocExpEmailTemplateSerializer,CommonWorkflowSerializer,DOC_CustomFieldValueSerializer,EmpBankDetailsSerializer,EmpBankBulkuploadSerializer,EmplistSerializer,Fam_CustomFieldValueSerializer,
                         Qualification_CustomFieldValueSerializer,JobHistory_CustomFieldValueSerializer,DocApprovalLevelSerializer,DocApprovalSerializer,DocRequestSerializer,ResignationApprovalLevelSerializer,ResignationApprovalSerializer,
                         DocRequestEmailTemplateSerializer,DocRequestNotificationSerializer,EndOfServiceSerializer,EmployeeResignationSerializer,DocRequestTypeSerializer,EscalationRuleSerializer,ResignationTemplateSerializer,ResignationRequestNotificationSerializer,
                         ApprovalWorkflowSerializer,DocumentApprovalWorkflowSerializer,ResignationApprovalWorkflowSerializer,Document_typeSerializer)

from .resource import EmployeeResource,DocumentResource,EmpCustomFieldValueResource,EmpDocumentCustomFieldValueResource,EmpBankDetailsResource, MarketingSkillResource,ProLangSkillResource
from .permissions import (IsSuperUserOrHasGeneralRequestPermission,IsSuperUserOrInSameBranch,EmpCustomFieldPermission,EmpCustomFieldValuePermission,
                        EmpFamilyCustomFieldPermission,EmpJobHistoryCustomFieldPermission,EmpQualificationCustomFieldPermission,ReportPermission,DocReportPermission,GeneralRequestReportPermission,
                        EmployeeMarketingSkillPermission,EmployeeProgramSkillPermission,EmployeeLangSkillPermission,NotificationPermission,ApprovalLevelPermission,EmployeeMarketingSkillPermission,RequestTypePermission,
                        CanViewApprovedResignations,CanCreateEOS,EmployeeResignationPermission,DocTypePermission)
from django.core.exceptions import ValidationError, ObjectDoesNotExist   # v1.106.8 fix ObjectDoesNotExist was used but not imported
from Translations.i18n import tr   # v1.28.1
from rest_framework.decorators import action
from phonenumber_field.modelfields import PhoneNumberField
from rest_framework import viewsets,filters
from tablib import Dataset
from io import BytesIO
import os,json
from django.db.models import Field
from rest_framework.response import Response
from rest_framework.views import APIView
from django.http import HttpResponse,JsonResponse
from rest_framework.parsers import MultiPartParser, FormParser
from openpyxl import Workbook
from openpyxl.styles import PatternFill,Alignment,Font,NamedStyle,Border, Side
from rest_framework import status,generics,viewsets,permissions
from .permissions import EmployeePermission, EmplistPermission
from DataTools.permissions import CustomFieldDesignPermission, CustomFieldValuePermission  # v1.12.0 form designer
from datetime import datetime, timedelta
from OrganisationManager.models import DocumentNumbering
from OrganisationManager.serializer import AnnouncementSerializer,AssetAllocationSerializer
from rest_framework.parsers import MultiPartParser, FormParser
import pandas as pd,openpyxl
from django.views.decorators.csrf import csrf_exempt
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.core.cache import cache
import redis
import json
from calendars .serializer import AttendanceSerializer,LateinEarlyoutRequestSerializer
from rest_framework.exceptions import NotFound
from calendars .serializer import EmployeeLeaveBalanceSerializer,LeaveTypeSerializer
from calendars .models import leave_type, employee_leave_request
from django.db.models import Q
from PayrollManagement .serializer import PayslipSerializer,LoanApplicationSerializer,AdvanceSalaryRequestSerializer,AirTicketRequestSerializer,EmployeeSalaryStructureSerializer
from PayrollManagement .models import EmployeeSalaryStructure
from .utils import calculate_settlement,send_notification_email
import csv
import io
from django.db import models
from Core .mixins import BranchAccessMixin
from django.core.mail import send_mail
from .utils import send_notification_email,get_employee_context
from UserManagement.models import CustomUser
from AccessControl.access import limit_by_branch, check_branch, allowed_branches, BranchReportMixin  # v1.22.0 branch rights




r = redis.StrictRedis(host='localhost', port=6379, db=0)


def _qlist(data, key):
    """v1.107.2 (QA 7/16) a list field of a report request: form data (the screens) or JSON (the API, any client) – request.data.getlist
    answered "'dict' object has no attribute 'getlist'" to every JSON call"""
    if hasattr(data, 'getlist'):
        return data.getlist(key)
    v = data.get(key) if isinstance(data, dict) else None
    if v in (None, ''):
        return []
    return v if isinstance(v, list) else [v]


def _hv(v):
    """v1.107.23 (P3 error log) a value of a report column as a filter choice: lists and dicts as text, records by name – a list value answered
    "unhashable type: 'list'" and a record "Object of type emp_master is not JSON serializable" (500) when no column was chosen"""
    if isinstance(v, (list, dict)):
        return json.dumps(v, default=str, sort_keys=True)
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def _report_error(e):
    """v1.107.2 (QA 7/16) a report that failed: logged for support, the caller gets plain words (not the Python error)"""
    import logging
    logging.getLogger('zeo.reports').exception('report request failed: %s', e)
    return 'The report request is not valid – choose the fields again and retry.'

class CustomAuthentication(BaseAuthentication):
    def authenticate(self, request):
        user = request.user
        if user.is_authenticated:
            companies = user.companies.all()
            if companies:
                # If user has associated companies, return the user and None
                return user, None
            else:
                # If user has no associated companies, raise PermissionDenied
                raise PermissionDenied("You do not have access to any schemas.")
        return None

#EMPLOYEE CRUD
# v1.23.0 (Phase 0) – the reverse lists EmpSerializer nests; read once per request instead of once per employee
EMP_PREFETCH = ('airticket_requests', 'document_requests', 'salary_structures', 'payslips', 'bank_details', 'advance_salary_requests',
                'loan', 'asset_requests', 'generalrequest_set', 'employee_leave_request_set', 'emp_leave_balance_set', 'custom_field_values',
                'emp_family', 'emp_documents', 'emp_qualification', 'emp_job_history', 'emp_market_skills', 'emp_prgrm_skills',
                'emp_lang_skills', 'policy_file', 'resignations', 'lateinearlyout')
_EMP_PF = None


def _emp_prefetch():
    global _EMP_PF
    if _EMP_PF is None:
        names = {r.get_accessor_name() for r in emp_master._meta.related_objects} | {f.name for f in emp_master._meta.many_to_many}
        _EMP_PF = [n for n in EMP_PREFETCH if n in names]
        # v1.62.0 speed: + the payslip components / leave lines, the salary components and the document custom fields and
        # types (one query per payslip / salary line / document before – ~1,600 of the 2,600 queries of the 48-employee list)
        for deep in ('emp_leave_balance_set__leave_type', 'employee_leave_request_set__leave_type', 'payslips__payroll_run',
                     'payslips__components__component', 'payslips__leave_details__leave_type', 'salary_structures__component',
                     'emp_documents__custom_field_values', 'emp_documents__document_type', 'emp_family__custom_field_values',
                     # v1.106.16 (QA 10/16 on 1.106.15): the approvals of each leave request and their users – ~6 queries per leave
                     # request before (a 15-employee list with 167 requests: 4,620 queries, 3 s)
                     'employee_leave_request_set__approvals', 'employee_leave_request_set__approvals__approver',
                     'employee_leave_request_set__approvals__deligate_to', 'generalrequest_set__approvals'):
            if deep.split('__')[0] in names:
                _EMP_PF.append(deep)
    return _EMP_PF


class EmpViewSet(viewsets.ModelViewSet):
    queryset = emp_master.objects.all()
    serializer_class = EmpSerializer
    # permission_classes = [EmployeePermission]
    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset().select_related(
            'emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id', 'emp_nationality', 'emp_relegion',
            'emp_country_id', 'emp_state_id', 'emp_reporting_manager', 'work_location', 'visa_location',
            'emp_weekend_calendar', 'holiday_calendar', 'users')
        if getattr(self, 'action', None) in ('list', 'retrieve'):   # v1.23.0 (Phase 0): the nested lists in one query each
            queryset = queryset.prefetch_related(*_emp_prefetch())

        # ESS user → show only own employee profile
        if user.is_authenticated and getattr(user, 'is_ess', False):
            return queryset.filter(users=user)

        # HR / Admin → show all employees
        return queryset

    # v1.56.1 release checklist §16 "Big lists": the list carried every employee's payslips, leave, requests, documents … –
    # 1,280 employees answered 104 MB in two minutes. Above LITE_ABOVE employees the list leaves the history lists out
    # (they stay on the record: GET Employee/<id>/); ?full=1 keeps them.
    LITE_ABOVE = 50
    HEAVY = ('announcements', 'projects', 'airticket_request', 'document_requests', 'emp_salary', 'payslip', 'advance_salary_requests',
             'loan_requests', 'assets_requests', 'requests', 'leave_rqsts', 'leave_balance', 'emp_family', 'emp_documents',
             'emp_qualification', 'emp_job_history', 'emp_market_skills', 'emp_prgrm_skills', 'emp_lang_skills', 'policy_file',
             'holidays', 'resignation_requests', 'lateinearlyout_request', 'face_encoding')

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        qp = request.query_params
        yes = lambda k: str(qp.get(k, '')).lower() in ('1', 'true')
        # v1.106.17 (QA 10/16): ?mine=1 – the signed-in user's own employee record, in full (the employee dashboard read the whole list
        # to find it: slow, and empty history above 50 employees); ?lite=1 – the light list at any size (screens that only pick or list
        # employees: a 15-employee company sent every leave request, payslip and document with it)
        if yes('mine'):
            own = qs.filter(users=request.user)
            page = self.paginate_queryset(own)
            ser = self.get_serializer(page if page is not None else own, many=True)
            return self.get_paginated_response(ser.data) if page is not None else Response(ser.data)
        if not yes('lite') and (yes('full') or qs.count() <= self.LITE_ABOVE):
            return super().list(request, *args, **kwargs)
        qs = qs.prefetch_related(None).prefetch_related('custom_field_values', 'bank_details')
        page = self.paginate_queryset(qs)
        ser = self.get_serializer(page if page is not None else qs, many=True)
        for k in self.HEAVY:
            ser.child.fields.pop(k, None)
        return self.get_paginated_response(ser.data) if page is not None else Response(ser.data)
    # def get_queryset(self):
    #     user = self.request.user
    #     if user.is_authenticated:
    #         if hasattr(user, 'is_ess') and user.is_ess:  # If user is an ESS, they can only access their own employee information
    #             return emp_master.objects.filter(users=user)
    #         else:
    #             return emp_master.objects.all()  # Other users can access all employee information
    #     return emp_master.objects.none()

    def destroy(self, request, *args, **kwargs):
        employee = self.get_object()

        # v1.67.24 (L-BUG-18): an employee not used anywhere yet (a record made by mistake – only the zero leave balances and empty
        # salary rows ZEO makes by itself) is deleted for good, as the Delete button says; an employee with any transaction is
        # deactivated as before (the screens show "in use – make inactive" first)
        try:
            from DataTools.usage import usage as _usage
            _n, _k = _usage(employee)
        except Exception:   # noqa: BLE001
            _n = 1
        if _n == 0 and str(request.query_params.get('deactivate') or '') not in ('1', 'true'):
            code = employee.emp_code
            from django.db import transaction as _tx
            with _tx.atomic():
                if employee.users_id:
                    try:
                        from ZeoCloud.sharedrows import deactivate_login_here
                        deactivate_login_here(employee.users)
                    except Exception:   # noqa: BLE001
                        pass
                type(employee).objects.filter(pk=employee.pk).delete()   # the model's delete() only deactivates – a real delete here
            return Response({'message': f'Employee {code} deleted.', 'deleted': True, 'employee_code': code}, status=status.HTTP_200_OK)

        # Already inactive
        if employee.is_active is False:
            return Response(
                {
                    "message": f"Employee {employee.emp_code} is already inactive.",
                    "is_active": False
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # Deactivate employee
        employee.is_active = False
        employee.emp_status = False

        # Store who deactivated the employee
        if request.user.is_authenticated:
            employee.updated_by = request.user

        employee.save(
            update_fields=[
                "is_active",
                "emp_status",
                "updated_by",
                "updated_at"
            ]
        )

        # Deactivate linked login user
        if employee.users:
            # v1.62.0 isolation: a login that is also in other companies is not switched off for them – only this company's access goes
            from ZeoCloud.sharedrows import deactivate_login_here
            deactivate_login_here(employee.users)

        return Response(
            {
                "message": f"Employee {employee.emp_code} deactivated successfully.",
                "employee_id": employee.id,
                "employee_code": employee.emp_code,
                "is_active": False
            },
            status=status.HTTP_200_OK
        )

    
    @action(
        detail=True,
        methods=['POST', 'GET', 'DELETE', 'PUT', 'PATCH'],
        url_path=r'emp_family(?:/(?P<family_id>[^/.]+))?'
    )
    def emp_family(self, request, pk=None, family_id=None):
        employee = self.get_object()

        if request.method == 'POST':
            data = request.data.copy()
            data['emp_id'] = employee.pk

            serializer = EmpFamSerializer(
                data=data,
                context={'request': request}
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

            return Response(serializer.data, status=status.HTTP_201_CREATED)

        elif request.method == 'GET':
            if family_id:
                try:
                    family_member = employee.emp_family.get(pk=family_id)
                except (ObjectDoesNotExist, ValueError):
                    return Response(
                        {'error': 'Family member not found.'},
                        status=status.HTTP_404_NOT_FOUND
                    )

                serializer = EmpFamSerializer(
                    family_member,
                    context={'request': request}
                )
                return Response(serializer.data)

            family_members = employee.emp_family.all().order_by('id')
            serializer = EmpFamSerializer(
                family_members,
                many=True,
                context={'request': request}
            )
            return Response(serializer.data)

        elif request.method in ['PUT', 'PATCH']:
            if not family_id:
                return Response(
                    {'error': 'Family member ID is required.'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            try:
                family_member = employee.emp_family.get(pk=family_id)
            except (ObjectDoesNotExist, ValueError):
                return Response(
                    {'error': 'Family member not found.'},
                    status=status.HTTP_404_NOT_FOUND
                )

            data = request.data.copy()
            data['emp_id'] = employee.pk

            serializer = EmpFamSerializer(
                family_member,
                data=data,
                partial=True,  # screens send only the edited fields
                context={'request': request}
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

            return Response(serializer.data)

        elif request.method == 'DELETE':
            if not family_id:
                return Response(
                    {'error': 'Family member ID is required.'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            try:
                family_member = employee.emp_family.get(pk=family_id)
            except (ObjectDoesNotExist, ValueError):
                return Response(
                    {'error': 'Family member not found.'},
                    status=status.HTTP_404_NOT_FOUND
                )

            family_member.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        
    # @action(detail=True, methods=['POST', 'GET'])
    # def emp_family(self, request, pk=None):
    #     employee = self.get_object()

    #     if request.method == 'POST':
    # # Add the employee.pk to the request data
    #         request.data['emp_id'] = employee.pk

    #         serializer = EmpFamSerializer(data=request.data, context={'request': request})
    #         serializer.is_valid(raise_exception=True)  # Raise exception for invalid data
    #         serializer.save()
    #         return Response(serializer.data, status=status.HTTP_201_CREATED)

    #     elif request.method == 'GET':
    #         family_members = employee.emp_family.all()
    #         serializer = EmpFamSerializer(family_members, many=True)
    #         return Response(serializer.data)
    #     elif request.method == 'PUT':
    #         family_member_id = request.data.get('id')

    #         if not family_member_id:
    #             return Response(
    #                 {'error': 'Family member id is required.'},
    #                 status=status.HTTP_400_BAD_REQUEST
    #             )

    #         try:
    #             family_member = employee.emp_family.get(
    #                 pk=family_member_id
    #             )
    #         except EmpFam.DoesNotExist:
    #             return Response(
    #                 {'error': 'Family member not found for this employee.'},
    #                 status=status.HTTP_404_NOT_FOUND
    #             )

    #         data = request.data.copy()
    #         data['emp_id'] = employee.pk

    #         serializer = EmpFamSerializer(
    #             family_member,
    #             data=data,
    #             context={'request': request}
    #         )

    #         serializer.is_valid(raise_exception=True)
    #         serializer.save()

    #         return Response(
    #             serializer.data,
    #             status=status.HTTP_200_OK
    #         )
    @action(
        detail=True,
        methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
        url_path=r'emp_qualification(?:/(?P<qualification_id>[^/.]+))?',
        serializer_class=Emp_qf_Serializer,   # <-- add this
    )
    def emp_qalification(self, request, pk=None, qualification_id=None):
        employee = self.get_object()

        # ---------- LIST / CREATE ----------
        if qualification_id is None:
            if request.method == 'GET':
                qs = EmpQualification.objects.filter(emp_id=employee).order_by('id')
                return Response(
                    Emp_qf_Serializer(qs, many=True, context={'request': request}).data
                )

            if request.method == 'POST':
                data = request.data.copy()
                data.pop('emp_id', None)
                serializer = Emp_qf_Serializer(data=data, context={'request': request})
                serializer.is_valid(raise_exception=True)
                obj = serializer.save(emp_id=employee)
                return Response(
                    Emp_qf_Serializer(obj, context={'request': request}).data,
                    status=status.HTTP_201_CREATED,
                )

            return Response(
                {'error': 'Employee Qualification ID is required in the URL.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ---------- DETAIL ----------
        if request.method == 'POST':
            return Response(
                {'error': 'POST is only allowed without Employee Qualification ID.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        emp_qualification = get_object_or_404( EmpQualification, pk=qualification_id, emp_id=employee)

        if request.method == 'GET':
            return Response(
                Emp_qf_Serializer(emp_qualification, context={'request': request}).data
            )

        if request.method in ('PUT', 'PATCH'):
            data = request.data.copy()
            data.pop('emp_id', None)
            # the record from the URL (not the view method); screens send only the edited fields
            serializer = Emp_qf_Serializer(
                emp_qualification,
                data=data,
                partial=True,
                context={'request': request},
            )
            serializer.is_valid(raise_exception=True)
            obj = serializer.save(emp_id=employee)
            return Response(Emp_qf_Serializer(obj, context={'request': request}).data)

        if request.method == 'DELETE':
            emp_qualification.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

            
    @action(
            detail=True,
            methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
            url_path=r'emp_job_history(?:/(?P<emp_job_history_id>[^/.]+))?',
            serializer_class=EmpJobHistorySerializer,   # <-- add this
        )
    def emp_job_history(self, request, pk=None,emp_job_history_id=None):
        employee = self.get_object()

        # ---------- LIST / CREATE ----------
        if emp_job_history_id is None:
            if request.method == 'GET':
                qs = EmpJobHistory.objects.filter(emp_id=employee).order_by('id')
                return Response(
                    EmpJobHistorySerializer(qs, many=True, context={'request': request}).data
                )

            if request.method == 'POST':
                data = request.data.copy()
                data.pop('emp_id', None)
                serializer = EmpJobHistorySerializer(data=data, context={'request': request})
                serializer.is_valid(raise_exception=True)
                obj = serializer.save(emp_id=employee)
                return Response(
                    EmpJobHistorySerializer(obj, context={'request': request}).data,
                    status=status.HTTP_201_CREATED,
                )

            return Response(
                {'error': 'JobHistory ID is required in the URL.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ---------- DETAIL ----------
        if request.method == 'POST':
            return Response(
                {'error': 'POST is only allowed without JobHistory ID.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        emp_job_history = get_object_or_404( EmpJobHistory, pk=emp_job_history_id, emp_id=employee)

        if request.method == 'GET':
            return Response(
                EmpJobHistorySerializer(emp_job_history, context={'request': request}).data
            )

        if request.method in ('PUT', 'PATCH'):
            data = request.data.copy()
            data.pop('emp_id', None)
            serializer = EmpJobHistorySerializer(
                emp_job_history,
                data=data,
                partial=True,
                context={'request': request},
            )
            serializer.is_valid(raise_exception=True)
            obj = serializer.save(emp_id=employee)
            return Response(EmpJobHistorySerializer(obj, context={'request': request}).data)

        if request.method == 'DELETE':
            emp_job_history.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
    
 
    @action(
            detail=True,
            methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
            url_path=r'emp_documents(?:/(?P<document_id>[^/.]+))?',
            serializer_class=DocumentSerializer,   # <-- add this
        )
    def emp_documents(self, request, pk=None, document_id=None):
        employee = self.get_object()

        # ---------- LIST / CREATE ----------
        if document_id is None:
            if request.method == 'GET':
                qs = Emp_Documents.objects.filter(emp_id=employee).order_by('id')
                return Response(
                    DocumentSerializer(qs, many=True, context={'request': request}).data
                )

            if request.method == 'POST':
                data = request.data.copy()
                data.pop('emp_id', None)
                serializer = DocumentSerializer(data=data, context={'request': request})
                serializer.is_valid(raise_exception=True)
                obj = serializer.save(emp_id=employee)
                return Response(
                    DocumentSerializer(obj, context={'request': request}).data,
                    status=status.HTTP_201_CREATED,
                )

            return Response(
                {'error': 'Document ID is required in the URL.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ---------- DETAIL ----------
        if request.method == 'POST':
            return Response(
                {'error': 'POST is only allowed without Document ID.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        emp_documents = get_object_or_404( Emp_Documents, pk=document_id, emp_id=employee)

        if request.method == 'GET':
            return Response(
                DocumentSerializer(emp_documents, context={'request': request}).data
            )

        if request.method in ('PUT', 'PATCH'):
            data = request.data.copy()
            data.pop('emp_id', None)
            serializer = DocumentSerializer(
                emp_documents,
                data=data,
                partial=True,
                context={'request': request},
            )
            serializer.is_valid(raise_exception=True)
            obj = serializer.save(emp_id=employee)
            return Response(DocumentSerializer(obj, context={'request': request}).data)

        if request.method == 'DELETE':
            emp_documents.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        
    @action(detail=True, methods=['POST', 'GET', 'DELETE'])
    def emp_market_skills(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'POST':
    # Add the employee.pk to the request data
            request.data['emp_id'] = employee.pk

            serializer = EmpMarketSkillSerializer(data=request.data, context={'request': request})
            serializer.is_valid(raise_exception=True)  # Raise exception for invalid data
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        elif request.method == 'GET':
            family_members = employee.emp_market_skills.all()
            serializer = EmpMarketSkillSerializer(family_members, many=True)
            return Response(serializer.data)
            
        elif request.method == 'DELETE':
            # Delete all emp_market_skills related to the employee
            skills = employee.emp_market_skills.all()
            skills_count = skills.count()
            skills.delete()
            return Response({"detail": f"{skills_count} skills deleted successfully."}, status=status.HTTP_204_NO_CONTENT)


    @action(detail=True, methods=['POST', 'GET','DELETE'])
    def emp_programlangskill(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'POST':
        # Add the employee.pk to the request data
            request.data['emp_id'] = employee.pk

            serializer = EmpPrgrmSkillSerializer(data=request.data, context={'request': request})
            serializer.is_valid(raise_exception=True)  # Raise exception for invalid data
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        elif request.method == 'GET':
            family_members = employee.emp_prgrm_skills.all()
            serializer = EmpPrgrmSkillSerializer(family_members, many=True)
            return Response(serializer.data)

        elif request.method == 'DELETE':
            # Delete all emp_market_skills related to the employee
            skills = employee.emp_prgrm_skills.all()
            skills_count = skills.count()
            skills.delete()
            return Response({"detail": f"{skills_count} skills deleted successfully."}, status=status.HTTP_204_NO_CONTENT)


    @action(detail=True, methods=['POST', 'GET','DELETE'])
    def emp_languageskill(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'POST':
        # Add the employee.pk to the request data
            request.data['emp_id'] = employee.pk

            serializer = EmpLangSkillSerializer(data=request.data, context={'request': request})
            serializer.is_valid(raise_exception=True)  # Raise exception for invalid data
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        elif request.method == 'GET':
            family_members = employee.emp_lang_skills.all()
            serializer = EmpLangSkillSerializer(family_members, many=True)
            return Response(serializer.data)
        
        elif request.method == 'DELETE':
            # Delete all emp_market_skills related to the employee
            skills = employee.emp_lang_skills.all()
            skills_count = skills.count()
            skills.delete()
            return Response({"detail": f"{skills_count} skills deleted successfully."}, status=status.HTTP_204_NO_CONTENT)
    
    
    @action(detail=True, methods=['get'])
    def attendance(self, request, pk=None):
        user = self.get_object()
        attendance = user.get_attendance()
        serializer = AttendanceSerializer(attendance, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)
    
    @action(detail=True, methods=['get'])
    def leave_balance(self, request, pk=None):
        user = self.get_object()

        # Get leave balance
        leave_balance = user.get_leave_balance()

        # v1.16.0 (D20): every leave type is offered, also one with a pending request (an employee may plan two
        # separate annual leaves) – the leave request API decides (overlap, balance incl. pending days, policy rules).
        # Before, types with a pending request were hidden from My leave / the HR leave screen.
        available_leave_types = leave_type.objects.all()
        # v1.62.0: a company with one set of leave types per branch showed every type twice in My leave (the employee's
        # branch with its balance and the other branch's with 0). Only the employee's branch and company-wide types; a
        # balance row of another branch's type is still shown when it holds days.
        from django.db.models import Q as _Q
        if user.emp_branch_id_id:
            available_leave_types = available_leave_types.filter(_Q(branch__isnull=True) | _Q(branch_id=user.emp_branch_id_id))
            leave_balance = leave_balance.filter(_Q(leave_type__branch__isnull=True) | _Q(leave_type__branch_id=user.emp_branch_id_id)
                                                 | ~_Q(balance=0) & _Q(balance__isnull=False))

        try:   # v1.67.5 (bugs) L5: an empty balance on a type for the other gender (maternity for a man) is not shown or offered
            from calendars.utils import BalanceView
            _bv = BalanceView()
            _hide = [b.pk for b in leave_balance.select_related('employee') if _bv.hidden(user.emp_branch_id_id, user.emp_gender, b.leave_type_id, b.balance)]
            if _hide:
                leave_balance = leave_balance.exclude(pk__in=_hide)
            available_leave_types = available_leave_types.exclude(pk__in=[t for t in available_leave_types.values_list('id', flat=True)
                                                                          if _bv.gender(t) and (user.emp_gender or '').upper()[:1] != _bv.gender(t)])
        except Exception:   # noqa: BLE001
            logger.exception('leave balance filter')
        try:   # v1.67.24 (L-BUG-14): a zero balance of a leave type that is not in the employee's leave policy is no tile in
            # self service (the zero rows every new employee gets for every type); a type with days left or used stays
            from LeavePolicy.engine import policy_for as _pf, emp_lines as _el
            _pol = _pf(user)
            if _pol is not None:
                _g = (user.emp_gender or '').upper()[:1]
                # v1.106.13 (QA 14 ESS): the lines as they apply to the employee's branch – a branch added after the policy has
                # its own copies of Annual, Sick … and they were "outside the policy": hidden, never offered in My leave
                _in = {ln.leave_type_id for ln in _el(user, _pol) if getattr(ln, 'gender', 'B') in ('B', '', None) or ln.gender == _g}
                leave_balance = leave_balance.exclude(~_Q(leave_type_id__in=_in) & (_Q(balance=0) | _Q(balance__isnull=True)))
        except Exception:   # noqa: BLE001
            logger.exception('leave balance – types outside the policy')
        # Serialize data
        leave_balance_serializer = EmployeeLeaveBalanceSerializer(leave_balance, many=True)
        leave_type_serializer = LeaveTypeSerializer(available_leave_types, many=True)

        # v1.26.0: the leave types this employee can request – every line of their leave policy (gender rule applied), also
        # per-event and unpaid types that never have a balance row (maternity, parental, bereavement, unpaid, Hajj …), plus
        # every type that has a balance. The screens offered only types with a balance, so those could never be requested.
        # F13: a type of another branch (its balance still shown when it holds days) is not offered for a new request
        applicable = set(b.leave_type_id for b in leave_balance.select_related('leave_type')
                         if not user.emp_branch_id_id or getattr(b.leave_type, 'branch_id', None) in (None, user.emp_branch_id_id))
        try:
            from LeavePolicy.engine import policy_for, emp_lines
            pol = policy_for(user)
            if pol is not None:
                g = (user.emp_gender or '').upper()[:1]
                for line in emp_lines(user, pol):   # v1.106.13 (QA 14 ESS): the employee's branch copies (see above)
                    if getattr(line, 'gender', 'B') in ('B', '', None) or line.gender == g:
                        applicable.add(line.leave_type_id)
            else:
                applicable |= set(available_leave_types.values_list('id', flat=True))
        except Exception:
            applicable |= set(available_leave_types.values_list('id', flat=True))
        if user.emp_branch_id_id:   # v1.62.0: types of another branch are not offered (see above)
            applicable &= set(available_leave_types.values_list('id', flat=True)) | set(b.leave_type_id for b in leave_balance)
        applicable &= set(available_leave_types.values_list('id', flat=True)) | set(b.leave_type_id for b in leave_balance)   # v1.67.5 (bugs) L5
        return Response({
            "leave_balance": leave_balance_serializer.data,
            "available_leave_types": leave_type_serializer.data,
            "applicable_type_ids": sorted(applicable),
        }, status=status.HTTP_200_OK)
    
    @action(detail=True, methods=['GET'])
    def emp_payslip(self, request, pk=None):
        employee = self.get_object()
        # Only fetch payslips where confirm_status is True
        payslips = employee.payslips.filter(status="Approved")
        serializer = PayslipSerializer(payslips, many=True)
        return Response(serializer.data)
    @action(detail=True, methods=['GET'])
    def emp_asset(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'GET':
            payslip = employee.allocations.all()
            serializer = AssetAllocationSerializer(payslip, many=True)
            return Response(serializer.data)
    @action(detail=True, methods=['GET'])
    def emp_announcement(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'GET':
            # v1.13.0: also announcements for the employee's branch / department / designation / category (and company-wide)
            from OrganisationManager.announcements import announcements_for
            payslip = announcements_for(employee)
            serializer = AnnouncementSerializer(payslip, many=True)
            return Response(serializer.data)
    @action(detail=True, methods=['GET'])
    def emp_loan(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'GET':
            payslip = employee.loan.all()
            serializer = LoanApplicationSerializer(payslip, many=True)
            return Response(serializer.data) 
    @action(detail=True, methods=['GET'])
    def emp_adv_salary(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'GET':
            payslip = employee.advance_salary_requests.all()
            serializer = AdvanceSalaryRequestSerializer(payslip, many=True)
            return Response(serializer.data)
        
    @action(
    detail=True,
    methods=['POST', 'GET', 'DELETE', 'PUT', 'PATCH'],
    url_path=r'emp_bank_details(?:/(?P<bank_id>[^/.]+))?'
)
    def emp_bank_details(self, request, pk=None, bank_id=None):
        employee = self.get_object()

        if request.method == 'POST':
            # Add the employee.pk to the request data
            data = request.data.copy()
            data['employee'] = employee.pk

            serializer = EmpBankDetailsSerializer(
                data=data,
                context={'request': request}
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

            return Response(
                serializer.data,
                status=status.HTTP_201_CREATED
            )

        elif request.method == 'GET':
            if bank_id:
                try:
                    bank = employee.bank_details.get(pk=bank_id)
                except (ObjectDoesNotExist, ValueError):   # v1.106.8 fix the class name was wrong (NameError → 500)
                    return Response(
                        {'error': 'Bank details not found.'},
                        status=status.HTTP_404_NOT_FOUND
                    )

                serializer = EmpBankDetailsSerializer(
                    bank,
                    context={'request': request}
                )
                return Response(serializer.data)

            emp_banks = employee.bank_details.all()
            serializer = EmpBankDetailsSerializer(emp_banks, many=True)
            return Response(serializer.data)

        elif request.method in ['PUT', 'PATCH']:
            if not bank_id:
                return Response(
                    {'error': 'Bank ID is required.'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            try:
                bank = employee.bank_details.get(pk=bank_id)
            except (ObjectDoesNotExist, ValueError):   # v1.106.8 fix the class name was wrong (NameError → 500)
                return Response(
                    {'error': 'Bank details not found.'},
                    status=status.HTTP_404_NOT_FOUND
                )

            data = request.data.copy()
            data['employee'] = employee.pk

            serializer = EmpBankDetailsSerializer(
                bank,
                data=data,
                partial=True,  # screens send only the edited fields
                context={'request': request}
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

            return Response(serializer.data)

        elif request.method == 'DELETE':
            if not bank_id:
                return Response(
                    {'error': 'Bank ID is required.'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            try:
                bank = employee.bank_details.get(pk=bank_id)
            except (ObjectDoesNotExist, ValueError):   # v1.106.8 fix the class name was wrong (NameError → 500)
                return Response(
                    {'error': 'Bank details not found.'},
                    status=status.HTTP_404_NOT_FOUND
                )

            bank.delete()

            return Response(
                {'message': 'Bank details deleted successfully.'},
                status=status.HTTP_204_NO_CONTENT
            )

    @action(detail=True, methods=['GET'])
    def emp_projects(self, request, pk=None):
        from ProjectManagement.models import Project   # v1.106.8 fix was not imported (NameError → 500)
        from ProjectManagement.serializer import ProjectSerializer
        employee = self.get_object()
        projects = Project.objects.filter(models.Q(managers=employee) | models.Q(members=employee)).distinct()
        return Response(ProjectSerializer(projects, many=True, context={'request': request}).data)

    @action(detail=True, methods=['GET'])
    def emp_resignation(self, request, pk=None):
        employee = self.get_object()
        resignation = employee.resignations.filter(status__iexact='approved')
        serializer = EmployeeResignationSerializer(resignation, many=True, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['GET'])
    def lateinearlyout_requests(self, request, pk=None):
        employee = self.get_object()
        requests = employee.lateinearlyout.filter(status='APPROVED')
        serializer = LateinEarlyoutRequestSerializer(requests, many=True, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['GET'])
    def my_profile(self, request):
        user = request.user

        try:
            employee = emp_master.objects.get(users=user)
        except emp_master.DoesNotExist:
            return Response({"detail": "No employee record linked to this user."}, status=404)

        serializer = self.get_serializer(employee)
        return Response(serializer.data)
    @action(detail=False, methods=['get'])
    def filter_empty_user_non_ess(self, request):
        filtered_employees = self.filter_queryset(self.get_queryset()).filter(users__isnull=True, is_ess=False)  # v1.13.0: scoped
        serializer = EmployeeFilterSerializer(filtered_employees, many=True)
        return Response(serializer.data)
    @action(detail=True, methods=['GET'])
    def emp_airticket(self, request, pk=None):
        employee = self.get_object()
        airtickets = employee.airticket_requests.filter(status='APPROVED'  ) # ✅ MUST match model choices
        serializer = AirTicketRequestSerializer(airtickets, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)
    @action(detail=True, methods=['GET'])
    def emp_document_requests(self, request, pk=None):
        employee = self.get_object()
        document_requests = employee.document_requests.all()
        serializer = DocRequestSerializer(document_requests, many=True)
        return Response(serializer.data)
    @action(detail=True, methods=['GET'])
    def salary(self, request, pk=None):
        from django.db.models import Sum
        from decimal import Decimal
        employee = self.get_object()

        salary = EmployeeSalaryStructure.objects.filter(
            employee=employee,
            is_active=True,
            component__component_value_type="fixed"   # <-- only fixed components now
        ).select_related("component")

        serializer = EmployeeSalaryStructureSerializer(salary, many=True)

        gross = salary.filter(
            component__component_type="addition"
        ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

        deductions = salary.filter(
            component__component_type="deduction"
        ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

        return Response({
            "employee": employee.emp_code,
            "employee_name": f"{employee.emp_first_name} {employee.emp_last_name}",
            "gross_salary": gross,
            "total_deductions": deductions,
            "net_salary": gross - deductions,
            "components": serializer.data
        })
    
    @action(detail=False, methods=['get'])
    def export_employee_data(self, request):
        excluded_fields = {'id', 'is_ess', 'created_at', 'created_by', 'updated_at', 'updated_by', 'emp_profile_pic'}
        excluded_fields |= _fa_hidden(request)   # v1.107.2 (security test): Settings › Field access – a hidden field is not exported
        display_names = {
            "emp_code": "Employee Code",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "emp_last_name": "Last Name",
            "emp_gender": "Gender",
            "emp_date_of_birth": "Date of Birth",
            "emp_personal_email": "Email",
            "emp_mobile_number_1": "Mobile Number",
            "emp_mobile_number_2": "Mobile Number2",
            "emp_country_id": "Country",
            "emp_state_id": "State",
            "emp_city": "City",
            "emp_permenent_address": "Permanent Address",
            "emp_present_address": "Present Address",
            "emp_status": "Status",
            "emp_joined_date": "Joining Date",
            "emp_date_of_confirmation": "Confirmation Date",
            "emp_relegion": "Religion",
            "emp_blood_group": "Blood Group",
            "emp_nationality": "Nationality",
            "emp_marital_status": "Marital Status",
            "emp_father_name": "Father Name",
            "emp_mother_name": "Mother Name",
            "work_location": "Work Location",
            "is_active": "Active",
            "emp_ot_applicable": "OT Applicable",
            "visa_location": "Visa Location",
            "emp_branch_id": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category"
        }

        # Fetch all employees
        employees = limit_by_branch(request, self.filter_queryset(self.get_queryset()), branch_path='emp_branch_id')  # v1.22.0 branch rights; v1.56.1 + the row rules (a self-service login exported every employee of its branch)

        # Fetch all distinct field names from Emp_CustomField
        custom_fields = Emp_CustomField.objects.values_list('emp_custom_field', flat=True).distinct()

        # Prepare headers combining emp_master fields and custom_fields
        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        headers = emp_master_fields + list(custom_fields)

        # Create an Excel workbook
        wb = Workbook()
        ws = wb.active

        # Define default cell formats
        default_fill = PatternFill(start_color='FFC0CB', end_color='FFC0CB', fill_type='solid')  # pink background color
        default_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

        # Write headers with display names
        for col_num, header in enumerate(headers, start=1):
            display_name = display_names.get(header, header.capitalize())
            ws.cell(row=1, column=col_num, value=display_name)  # Capitalize header names
            ws.cell(row=1, column=col_num).fill = default_fill
            ws.cell(row=1, column=col_num).alignment = default_alignment

        # Write employee data and custom fields
        for row_num, employee in enumerate(employees, start=2):
            for col_num, header in enumerate(headers, start=1):
                if header in custom_fields:
                    # Fetch custom field value
                    custom_field_value = Emp_CustomFieldValue.objects.filter(emp_master=employee, emp_custom_field=header).first()
                    value = custom_field_value.field_value if custom_field_value else ''
                else:
                    value = getattr(employee, header, '')

                ws.cell(row=row_num, column=col_num, value=str(value))
                ws.cell(row=row_num, column=col_num).alignment = default_alignment

        # Auto-size columns
        for col in ws.columns:
            max_length = 0
            for cell in col:
                try:
                    if len(str(cell.value)) > max_length:
                        max_length = len(str(cell.value))
                except:
                    pass
            adjusted_width = (max_length + 2) * 1.2
            ws.column_dimensions[col[0].column_letter].width = adjusted_width

        # Save the workbook to an in-memory buffer
        buffer = BytesIO()
        wb.save(buffer)
        buffer.seek(0)

        # Prepare response
        response = HttpResponse(buffer.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename="Empployee_data.xlsx"'
        return response

    @action(detail=False, methods=['get'])
    def export_employee_data_csv(self, request):
        excluded_fields = {
            'id', 'is_ess', 'created_at', 'created_by',
            'updated_at', 'updated_by', 'emp_profile_pic'
        }
        excluded_fields |= _fa_hidden(request)   # v1.107.2 (security test): Settings › Field access – a hidden field is not exported
        display_names = {
            "emp_code": "Employee Code",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "emp_last_name": "Last Name",
            "emp_gender": "Gender",
            "emp_date_of_birth": "Date of Birth",
            "emp_personal_email": "Email",
            "emp_mobile_number_1": "Mobile Number",
            "emp_mobile_number_2": "Mobile Number2",
            "emp_country_id": "Country",
            "emp_state_id": "State",
            "emp_city": "City",
            "emp_permenent_address": "Permanent Address",
            "emp_present_address": "Present Address",
            "emp_status": "Status",
            "emp_joined_date": "Joining Date",
            "emp_date_of_confirmation": "Confirmation Date",
            "emp_relegion": "Religion",
            "emp_blood_group": "Blood Group",
            "emp_nationality": "Nationality",
            "emp_marital_status": "Marital Status",
            "emp_father_name": "Father Name",
            "emp_mother_name": "Mother Name",
            "work_location": "Work Location",
            "is_active": "Active",
            "emp_ot_applicable": "OT Applicable",
            "visa_location": "Visa Location",
            "emp_branch_id": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category"
        }

        # Fetch all employees
        employees = limit_by_branch(request, self.filter_queryset(self.get_queryset()), branch_path='emp_branch_id')  # v1.22.0 branch rights; v1.56.1 + the row rules (a self-service login exported every employee of its branch)

        # Fetch all distinct field names from Emp_CustomField
        custom_fields = Emp_CustomField.objects.values_list('emp_custom_field', flat=True).distinct()

        # Prepare headers
        emp_master_fields = [
            field.name for field in emp_master._meta.get_fields()
            if isinstance(field, Field) and field.name not in excluded_fields
        ]
        headers = emp_master_fields + list(custom_fields)

        # Prepare HTTP response with CSV content type
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="Employee_data.csv"'

        writer = csv.writer(response)

        # Write header row
        header_row = [display_names.get(h, h.capitalize()) for h in headers]
        writer.writerow(header_row)

        # Write employee rows
        for employee in employees:
            row = []
            for header in headers:
                if header in custom_fields:
                    custom_field_value = Emp_CustomFieldValue.objects.filter(
                        emp_master=employee, emp_custom_field=header
                    ).first()
                    value = custom_field_value.field_value if custom_field_value else ''
                else:
                    value = getattr(employee, header, '')
                row.append(str(value))
            writer.writerow(row)

        return response

class ReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = Report.objects.all()
    serializer_class = EmployeeReportSerializer
    permission_classes = [ReportPermission]
    # permission_classes = [IsSuperUserOrInSameBranch]

     
    # def get_queryset(self):
    #     user = self.request.user
    #     print ("user",user)
    #     # If superuser, return all reports
    #     if user.is_superuser:
    #         return Report.objects.all()
       
    #    # Filter reports based on user's branch
    #     if user.is_authenticated:
    #         print("authenticated")
    #         if hasattr(user, 'branches'):
            
    #             print("all")  
    #             user_branch_id = user.branches
    #             print("branch",user_branch_id)
    #             return Report.objects.filter(branch_id=user_branch_id)
            
    #     # If user does not have branch_id (should not happen with proper user model setup), return empty queryset or handle as needed
    #     return Report.objects.none()
   

    def __init__(self, *args, **kwargs):
        super(ReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request

    def get_available_fields(self):
        excluded_fields = {'id', 'is_ess','created_at', 'created_by', 'updated_at', 'updated_by', 'emp_profile_pic'}
        excluded_fields |= _fa_hidden(getattr(self, 'request', None))   # v1.107.2 field access: a hidden field is not offered
        display_names = {
            "emp_code": "Employee Code",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",
            "emp_last_name": "Last Name",
            "emp_gender": "Gender",
            "emp_date_of_birth": "Date of Birth",
            "emp_personal_email": "Email",
            "emp_company_email":"Company Email",
            "emp_mobile_number_1": "Mobile Number",
            "emp_mobile_number_2": "Mobile Number2",
            "emp_country_id": "Country",
            "emp_state_id": "State",
            "emp_city": "City",
            "emp_permenent_address": "Permanent Address",
            "emp_present_address": "Present Address",
            "emp_status": "Status",
            "emp_relegion": "Religion",
            "emp_blood_group": "Blood Group",
            "emp_nationality": "Nationality",
            "emp_marital_status": "Marital Status",
            "emp_father_name": "Father Name",
            "emp_mother_name": "Mother Name",
            "work_location": "Work Location",
            "is_active": "Active",
            "emp_ot_applicable": "OT Applicable",
            "visa_location": "Visa Location",
            "emp_branch_id": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "emp_reporting_manager":"Reporting Manager",
            "emp_joined_date":"Joined Date",
            "emp_date_of_confirmation": "Confirmation Date",
            "emp_nationality":"Nationality",
            "emp_ot_applicable":"OT Applicable",
            "emp_weekend_calendar":"Weekend Calendar",
            "work_location": "Work Location",
            "visa_location": "Visa Location",
            "face_encoding": "Face Encoding",
            "barcode_number":"Barcode Number",
            "attendance_source":"Attendance Source",
            "person_id":"Person ID",
            "holiday_calendar":"Holiday Calendar"


        }
        
        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        emp_custom_fields = list(Emp_CustomField.objects.values_list('emp_custom_field', flat=True))        
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + emp_custom_fields} 
        return available_fields

    @action(detail=False, methods=['get'])
    def select_employee_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
        

    @csrf_exempt
    @action(detail=False, methods=['post'])
    def emp_select_report(self, request, *args, **kwargs):
        # if not request.user.is_superuser:
        #     return Response({"error": "You do not have permission to access this resource."}, status=status.HTTP_403_FORBIDDEN)
        if request.method == 'POST':
            try:
                file_name = request.POST.get('file_name', 'reports')  # Default to 'report' if 'file_name' is not provided
                fields_to_include = _qlist(getattr(request, 'data', request.POST), 'fields')
            except Exception as e:
                return JsonResponse({'status': 'error', 'message': _report_error(e)}, status=400)

            if not fields_to_include:
                fields_to_include = list(self.get_available_fields().keys())

            # v1.106.13 (QA 2/16) the employees (this viewset's own queryset is the saved reports: "Use a QuerySet for emp_master", 500)
            employees = limit_by_branch(request, emp_master.objects.all(), branch_path='emp_branch_id')  # v1.22.0 branch rights; v1.56.1 + the row rules (a self-service login exported every employee of its branch)

            report_data = self.generate_report_data(fields_to_include, employees)
            file_path = report_file(file_name, 'Report')  # Use 'file_name' provided by the user

            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format

            Report.objects.create(file_name=file_name, report_data=report_rel(file_name, 'Report'))
            return JsonResponse({
                'status': 'success',
                'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],
                'selected_fields_data': fields_to_include,
                
            })

        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)
    
    def ensure_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if Report.objects.filter(file_name='std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            employees = self._fast(self._scoped(emp_master.objects.all(), 'emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, employees)
            file_path = report_file(file_name, 'Report')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            Report.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'Report')}
            )

            print("Standard report generated successfully.")

        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = Report.objects.get(file_name=self._std_name('std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except Report.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    

    def generate_report_data(self, fields_to_include, employees):
        _hid = _fa_hidden(getattr(self, 'request', None))   # v1.107.2 field access: a hidden field is never written into the report
        fields_to_include = [f for f in fields_to_include if f not in _hid]
        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        custom_fields = list(Emp_CustomFieldValue.objects.filter(emp_master__in=employees).values_list('emp_custom_field', flat=True).distinct())

        report_data = []
        for employee in employees:
            employee_data = {}
            for field in fields_to_include:
                if field in emp_master_fields:
                    value = getattr(employee, field, 'N/A')
                    if isinstance(value, date):
                        value = value.isoformat()  # Convert date to ISO format string
                elif field in custom_fields:
                    # Fetch the custom field value directly from Emp_CustomFieldValue
                    custom_field_value = Emp_CustomFieldValue.objects.filter(
                        emp_master=employee, 
                        emp_custom_field=field
                    ).first()
                    value = custom_field_value.field_value if custom_field_value else 'N/A'
                else:
                    value = 'N/A'
                employee_data[field] = value
            report_data.append(employee_data)

        return report_data

    
    @action(detail=False, methods=['get'])
    def select_filter_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        selected_fields = request.session.get('selected_fields', [])  # Get selected fields from session
        print("selected fields:",selected_fields)
        report_id = request.GET.get('report_id')  # Get report_id from query parameters

        return Response({
            'available_fields': available_fields,
            'selected_fields': selected_fields,
            'report_id': report_id
        })   

        

    @csrf_exempt
    @action(detail=False, methods=['post'])
    def generate_employee_filter_table(self, request, *args, **kwargs):
        selected_fields = _qlist(getattr(request, 'data', request.POST), 'selected_fields')
        report_id = request.POST.get('report_id')
        available_fields = self.get_available_fields()
       
        # Save selected fields to session
        request.session['selected_fields'] = selected_fields
        print("select fields",selected_fields)
        # Fetch report data based on report_id
        try:
            report = Report.objects.get(id=report_id)
            report_file_path = os.path.join(settings.MEDIA_ROOT, report.report_data.name)  # Assuming report_data is a FileField
            with open(report_file_path, 'r') as file:
                report_content = json.load(file)  # Load content of the report file as JSON
        except Report.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)
        print("reportcontnt",report_content)
        # If no fields are selected for filtration, default to all existing fields in the report
        if not selected_fields:
            if report_content:
                selected_fields = list(report_content[0].keys())  # Default to all keys in the first record
            else:
                selected_fields = []  # No data in the report

        # Fetch employees data from emp_master
        employees = self._fast(self._scoped(emp_master.objects.all(), 'emp_branch_id'))   # v1.107.23 (P3 error log): this screen's queryset is its reports, not employees – "Cannot query std_report" (500)

        # Get unique values for selected_fields
        unique_values = self.get_unique_values_for_fields(employees, selected_fields, report_content)
        processed_unique_values = {}
        for field, values in unique_values.items():
            processed_unique_values[field] = {
                'values': values,
            }

        return JsonResponse({
            'selected_fields': selected_fields,
            'report_id': report_id,
            'report_content': report_content,  # Pass report_content to the frontend
            'unique_values': processed_unique_values,
        })

       

    def get_unique_values_for_fields(self, employees, selected_fields, report_content):
        unique_values = {field: set() for field in selected_fields}

        # Extract data from the JSON content
        for record in report_content:
            for field in selected_fields:
                if field in record:
                    unique_values[field].add(_hv(record[field]))

        # Fetch additional data from Emp_CustomField if necessary
        for field in selected_fields:
            if field not in unique_values:
                continue
            for employee in employees:
                if not hasattr(employee, field):
                    # v1.107.23 (P3 error log): the values are in Emp_CustomFieldValue (Emp_CustomField has no employee) – a column
                    # that is not an employee field answered 500 ("Cannot resolve keyword 'emp_master'")
                    custom_field_value = Emp_CustomFieldValue.objects.filter(emp_master=employee, emp_custom_field=field).first()
                    if custom_field_value and custom_field_value.field_value not in (None, ''):
                        unique_values[field].add(custom_field_value.field_value)

        # Convert sets to lists
        for field in unique_values:
            unique_values[field] = list(unique_values[field])
        return unique_values
    
    
    @csrf_exempt
    @action(detail=False, methods=['post'])
    def filter_existing_report(self, request, *args, **kwargs):
        report_id = request.data.get('report_id')
        if not report_id:
            return HttpResponse('Report ID is missing', status=400)

        try:
            report_instance = Report.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except (Report.DoesNotExist, json.JSONDecodeError) as e:
            return HttpResponse(f'Report not found or invalid JSON format: {str(e)}', status=404)

        selected_fields = [key for key in request.data.keys() if key != 'report_id']
        filter_criteria = {}

        for field in selected_fields:
            values = [str(val).strip() for val in _qlist(request.data, field) if str(val).strip()]
            if values:
                filter_criteria[field] = values

        field_names = {
            "Employee Code": "emp_code",
            "First Name": "emp_first_name",
            "Middle Name": "emp_middle_name",   # v1.13.0
            "Last Name": "emp_last_name",
            "Gender": "emp_gender",
            "Date of Birth": "emp_date_of_birth",
            "Email": "emp_personal_email",
            "Mobile Number": "emp_mobile_number_1",
            "Mobile Number2": "emp_mobile_number_2",
            "Country": "emp_country_id",
            "State": "emp_state_id",
            "City": "emp_city",
            "Permanent Address": "emp_permenent_address",
            "Present Address": "emp_present_address",
            "Status": "emp_status",
            "Joining Date": "emp_joined_date",
            "Confirmation Date": "emp_date_of_confirmation",
            "Religion": "emp_relegion",
            "Blood Group": "emp_blood_group",
            "Nationality": "emp_nationality",
            "Marital Status": "emp_marital_status",
            "Father Name": "emp_father_name",
            "Mother Name": "emp_mother_name",
            "Work Location": "work_location",
            "Active": "is_active",
            "OT Applicable": "emp_ot_applicable",
            "Visa Location": "visa_location",
            "Branch": "emp_branch_id",
            "Department": "emp_dept_id",
            "Designation": "emp_desgntn_id",
            "Category": "emp_ctgry_id",
            # Add other field mappings as per your needs
        }

        filtered_data = [row for row in report_data if self.match_filter_criteria(row, filter_criteria, field_names)]
        print("filtered data",filtered_data)
        # Save filtered data to session for Excel generation
        request.session['filtered_data'] = filtered_data
        request.session.modified = True
        display_named = self.get_available_fields()

        return JsonResponse({
        'filtered_data': filtered_data,
        'report_id': report_id,
    })
        

    def match_filter_criteria(self, row_data, filter_criteria, field_names):
        for column_heading, field_name in field_names.items():
            if field_name in filter_criteria:
                values = filter_criteria[field_name]
                row_value = row_data.get(field_name)
                if row_value is None or row_value.strip() not in values:
                    return False
        for custom_field_name in filter_criteria.keys():
            if custom_field_name not in field_names.values():
                custom_field_values = filter_criteria[custom_field_name]
                custom_field_value = row_data.get(custom_field_name, '').strip().lower()
                if custom_field_value and custom_field_value not in [val.lower() for val in custom_field_values]:
                    return False
        return True

    

    
    @action(detail=False, methods=['get'])
    def generate_excel(self, request, *args, **kwargs):
        report_id = request.GET.get('report_id')
        if not report_id:
            return HttpResponse('Report ID is missing', status=400)

        filtered_data = request.session.get('filtered_data')
        if not filtered_data:
            return HttpResponse('No filtered data available', status=400)

        # Mapping of internal field names to display names
        field_names_mapping = {
            "emp_code": "Employee Code",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "emp_last_name": "Last Name",
            "emp_gender": "Gender",
            "emp_date_of_birth": "Date of Birth",
            "emp_personal_email": "Email",
            "emp_mobile_number_1": "Mobile Number",
            "emp_mobile_number_2": "Mobile Number2",
            "emp_country_id": "Country",
            "emp_state_id": "State",
            "emp_city": "City",
            "emp_permenent_address": "Permanent Address",
            "emp_present_address": "Present Address",
            "emp_status": "Status",
            "emp_joined_date": "Joining Date",
            "emp_date_of_confirmation": "Confirmation Date",
            "emp_relegion": "Religion",
            "emp_blood_group": "Blood Group",
            "emp_nationality": "Nationality",
            "emp_marital_status": "Marital Status",
            "emp_father_name": "Father Name",
            "emp_mother_name": "Mother Name",
            "work_location": "Work Location",
            "is_active": "Active",
            "emp_ot_applicable": "OT Applicable",
            "visa_location": "Visa Location",
            "emp_branch_id": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
        }

        try:
            report_instance = Report.objects.get(id=int(report_id))
        except (Report.DoesNotExist, ValueError):
            return HttpResponse('Invalid or missing Report ID', status=404)

        # Create an Excel workbook
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = 'Filtered Report'
        
        # Define style for header row
        header_style = NamedStyle(name="header_style")
        header_style.font = Font(bold=True, color="FFFFFF")
        header_style.fill = PatternFill(start_color="0070C0", end_color="0070C0", fill_type="solid")

        # Add header row to Excel using display names and apply style
        if filtered_data:
            headers = [field_names_mapping.get(field_name, field_name) for field_name in filtered_data[0].keys()]
            sheet.append(headers)
            for cell in sheet[1]:
                cell.style = header_style

        # Add data rows to Excel using values from filtered_data
        for row in filtered_data:
            row_values = [row.get(field_name, '') for field_name in filtered_data[0].keys()]
            sheet.append(row_values)

        # Autofit column widths
        for column_cells in sheet.columns:
            length = max(len(str(cell.value)) for cell in column_cells)
            sheet.column_dimensions[column_cells[0].column_letter].width = length + 2

        # Save the workbook to a BytesIO stream
        excel_file = BytesIO()
        workbook.save(excel_file)
        excel_file.seek(0)

        # Prepare the response with Excel file as attachment
        response = HttpResponse(excel_file, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename=filtered_report_{report_id}.xlsx'

        return response

class CustomFieldViewset(viewsets.ModelViewSet):
    queryset = Emp_CustomField.objects.all()
    serializer_class = CustomFieldSerializer
    # v1.12.0: everyone in the company can read the field list (ESS profile, lists); designer rights to change it
    permission_classes = [CustomFieldDesignPermission]

    def handle_exception(self, exc):
        if isinstance(exc, ValidationError):
            error_messages = [str(error) for error in exc]
            error_message = ', '.join(error_messages)
            return Response({'error': error_message}, status=status.HTTP_400_BAD_REQUEST)
        
        return super().handle_exception(exc)
    
    def get_available_fields(self):
        # Get the field names along with their data types
        # emp_master_fields = [
        #     {'name': field.name, 'type': field.get_internal_type()}
        #     for field in emp_master._meta.get_fields()
        #     if isinstance(field, Field)
        # ]
        # return emp_master_fields
        emp_master_fields = [
        {'name': field.name, 'type': field.__class__.__name__}
        for field in emp_master._meta.get_fields()
        if isinstance(field, Field)
        ]
        return emp_master_fields
    
    @action(detail=False, methods=['get'])
    def employee_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
    
    # def get_available_fields(self):
    #     emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) ]                
    #     return emp_master_fields

    # @action(detail=False, methods=['get'])
    # def employee_fields(self, request, *args, **kwargs):
    #     available_fields = self.get_available_fields()
    #     return Response({'available_fields': available_fields})


class Emp_CustomFieldValueViewSet(viewsets.ModelViewSet):
    queryset = Emp_CustomFieldValue.objects.all()
    serializer_class = Emp_CustomFieldValueSerializer
    # v1.12.0: HR rights, or an employee for their own record (self service)
    permission_classes = [CustomFieldValuePermission]
    zeo_access = False

    def get_queryset(self):
        # v1.16.0: ?emp_master=<id> (ESS profile); a self-service employee only reads their own values
        qs = super().get_queryset()
        emp = self.request.query_params.get('emp_master')
        if emp and str(emp).isdigit():
            qs = qs.filter(emp_master_id=int(emp))
        try:
            from AccessControl.access import ctx
            c = ctx(self.request)
            if not c.admin and not ({'view_emp_customfieldvalue', 'change_emp_master', 'view_emp_master'} & c.codes):
                qs = qs.filter(emp_master_id=c.emp.pk if c.emp is not None else -1)
        except Exception:
            pass
        return qs

    
      
class EmpFam_CustomFieldViewset(viewsets.ModelViewSet):
    queryset = EmpFamily_CustomField.objects.all()
    serializer_class = EmpFam_CustomFieldSerializer
    permission_classes = [CustomFieldDesignPermission]  # v1.12.0

    def handle_exception(self, exc):
        if isinstance(exc, ValidationError):
            error_messages = [str(error) for error in exc]
            error_message = ', '.join(error_messages)
            return Response({'error': error_message}, status=status.HTTP_400_BAD_REQUEST)
        
        return super().handle_exception(exc)
    
    def get_available_fields(self):
        # Get the field names along with their data types
        # emp_master_fields = [
        #     {'name': field.name, 'type': field.get_internal_type()}
        #     for field in emp_master._meta.get_fields()
        #     if isinstance(field, Field)
        # ]
        # return emp_master_fields
        emp_master_fields = [
        {'name': field.name, 'type': field.__class__.__name__}
        for field in emp_family._meta.get_fields()
        if isinstance(field, Field)
        ]
        return emp_master_fields
    
    @action(detail=False, methods=['get'])
    def employee_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
class Fam_CustomFieldValueViewSet(viewsets.ModelViewSet):
    queryset = Fam_CustomFieldValue.objects.all()
    serializer_class = Fam_CustomFieldValueSerializer
    permission_classes = [CustomFieldValuePermission]  # v1.12.0
    zeo_access = False


class EmpJobHistory_UdfViewset(viewsets.ModelViewSet):
    queryset = EmpJobHistory_CustomField.objects.all()
    serializer_class = EmpJobHistory_Udf_Serializer
    permission_classes = [CustomFieldDesignPermission]  # v1.12.0

    def handle_exception(self, exc):
        if isinstance(exc, ValidationError):
            error_messages = [str(error) for error in exc]
            error_message = ', '.join(error_messages)
            return Response({'error': error_message}, status=status.HTTP_400_BAD_REQUEST)
        
        return super().handle_exception(exc)
    
    def get_available_fields(self):
        # Get the field names along with their data types
        # emp_master_fields = [
        #     {'name': field.name, 'type': field.get_internal_type()}
        #     for field in emp_master._meta.get_fields()
        #     if isinstance(field, Field)
        # ]
        # return emp_master_fields
        emp_master_fields = [
        {'name': field.name, 'type': field.__class__.__name__}
        for field in EmpJobHistory._meta.get_fields()
        if isinstance(field, Field)
        ]
        return emp_master_fields
    
    @action(detail=False, methods=['get'])
    def employee_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})

class JobHistory_CustomFieldValueViewSet(viewsets.ModelViewSet):
    queryset = JobHistory_CustomFieldValue.objects.all()
    serializer_class = JobHistory_CustomFieldValueSerializer
    permission_classes = [CustomFieldValuePermission]  # v1.12.0
    zeo_access = False

class EmpQf_UdfViewset(viewsets.ModelViewSet):
    queryset = EmpQualification_CustomField.objects.all()
    serializer_class = Emp_qf_udf_Serializer
    permission_classes = [CustomFieldDesignPermission]  # v1.12.0

    def handle_exception(self, exc):
        if isinstance(exc, ValidationError):
            error_messages = [str(error) for error in exc]
            error_message = ', '.join(error_messages)
            return Response({'error': error_message}, status=status.HTTP_400_BAD_REQUEST)
        
        return super().handle_exception(exc)
    
    def get_available_fields(self):
        # Get the field names along with their data types
        # emp_master_fields = [
        #     {'name': field.name, 'type': field.get_internal_type()}
        #     for field in emp_master._meta.get_fields()
        #     if isinstance(field, Field)
        # ]
        # return emp_master_fields
        emp_master_fields = [
        {'name': field.name, 'type': field.__class__.__name__}
        for field in EmpQualification._meta.get_fields()
        if isinstance(field, Field)
        ]
        return emp_master_fields
    
    @action(detail=False, methods=['get'])
    def employee_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})

class Qf_CustomFieldValueViewSet(viewsets.ModelViewSet):
    queryset = Qualification_CustomFieldValue.objects.all()
    serializer_class = Qualification_CustomFieldValueSerializer
    permission_classes = [CustomFieldValuePermission]  # v1.12.0
    zeo_access = False



class EmpDoc_UdfViewset(viewsets.ModelViewSet):
    queryset = EmpDocuments_CustomField.objects.all()
    serializer_class = EmpDocuments_Udf_Serializer
    permission_classes = [CustomFieldDesignPermission]  # v1.12.0

    def handle_exception(self, exc):
        if isinstance(exc, ValidationError):
            error_messages = [str(error) for error in exc]
            error_message = ', '.join(error_messages)
            return Response({'error': error_message}, status=status.HTTP_400_BAD_REQUEST)
        
        return super().handle_exception(exc)
    
    def get_available_fields(self):
        # Get the field names along with their data types
        # emp_master_fields = [
        #     {'name': field.name, 'type': field.get_internal_type()}
        #     for field in emp_master._meta.get_fields()
        #     if isinstance(field, Field)
        # ]
        # return emp_master_fields
        emp_master_fields = [
        {'name': field.name, 'type': field.__class__.__name__}
        for field in Emp_Documents._meta.get_fields()
        if isinstance(field, Field)
        ]
        return emp_master_fields
    
    @action(detail=False, methods=['get'])
    def employee_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
class Doc_CustomFieldValueViewSet(viewsets.ModelViewSet):
    queryset = Doc_CustomFieldValue.objects.all()
    serializer_class = DOC_CustomFieldValueSerializer
    permission_classes = [CustomFieldValuePermission]  # v1.12.0
    zeo_access = False



class EmpbulkuploadViewSet(viewsets.ModelViewSet):
    queryset = emp_master.objects.all()
    serializer_class = EmpBulkUploadSerializer
    parser_classes = (MultiPartParser, FormParser)

    # ---------------- v1.26.0: new importer (background job, partial import, error file, more columns) ----------------
    @action(detail=False, methods=['post'], url_path='import', parser_classes=[MultiPartParser, FormParser])
    def import_employees(self, request):
        """file=<xlsx|csv>, mode=partial|all, dry_run=1 -> 202 {job}; poll import-status/?job=…"""
        from . import bulk_import
        f = request.FILES.get('file')
        if f is None:
            return Response({"error": "Please provide a file."}, status=400)
        if f.size > 20 * 1024 * 1024:
            return Response({"error": "The file is larger than 20 MB."}, status=400)
        mode = 'all' if str(request.data.get('mode', '')).lower() in ('all', 'all_or_nothing') else 'partial'
        dry = str(request.data.get('dry_run', '')).lower() in ('1', 'true', 'yes')
        sync = str(request.data.get('sync', '')).lower() in ('1', 'true', 'yes')
        pics = request.FILES.get('pictures')   # v1.67.5 (bugs) I1: the profile pictures as a .zip (file names as in "Profile Picture")
        if pics is not None and pics.size > 200 * 1024 * 1024:
            return Response({"error": "The pictures .zip is larger than 200 MB."}, status=400)
        if pics is not None and not pics.name.lower().endswith('.zip'):
            return Response({"error": "Upload the profile pictures as one .zip file."}, status=400)
        job = bulk_import.start(f.name, f.read(), mode=mode, dry_run=dry, user=request.user, run_now=sync,
                                pictures=pics.read() if pics is not None else None)
        if sync:
            return Response(dict(bulk_import.status(job) or {}, job=job))
        return Response({"job": job, "status_url": f"/employee/api/emp-bulkupload/import-status/?job={job}"}, status=202)

    @action(detail=False, methods=['get'], url_path='import-status')
    def import_status(self, request):
        from . import bulk_import
        st = bulk_import.status(request.query_params.get('job', ''))
        if not st:
            return Response({"detail": "Unknown or expired job."}, status=404)
        if st.get('by') and st['by'] != request.user.pk and not request.user.is_superuser:
            return Response({"detail": "Not your upload."}, status=403)
        out = {k: v for k, v in st.items() if k not in ('by',)}
        if request.query_params.get('brief'):
            out['errors'] = (out.get('errors') or [])[:200]
        try:   # v1.67.8 (fixes) item 14: the row messages in the user's language
            from Translations.i18n import current_lang
            out = bulk_import.localize_status(out, current_lang(request))
        except Exception:
            pass
        return Response(out)

    @action(detail=False, methods=['get'], url_path='import-errors')
    def import_errors(self, request):
        from django.http import HttpResponse
        from . import bulk_import
        st = bulk_import.status(request.query_params.get('job', ''))
        if not st:
            return Response({"detail": "Unknown or expired job."}, status=404)
        try:   # v1.67.8 (fixes) item 14: the error file in the user's language too
            from Translations.i18n import current_lang
            st = bulk_import.localize_status(st, current_lang(request))
        except Exception:
            pass
        resp = HttpResponse(bulk_import.error_csv(st), content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = 'attachment; filename="employee_upload_errors.csv"'
        return resp

    @action(detail=False, methods=['get'], url_path='import-template')
    def import_template(self, request):
        import openpyxl
        from django.http import HttpResponse
        from . import bulk_import
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'EmployeeMaster'
        ws.append(bulk_import.TEMPLATE_HEADERS)
        ws.append(['EMP-0001', 'Ahmed', '', 'Khan', 'Male', '15/04/1990', '01/09/2024', 'PAKISTANI', 'Head Office', 'Finance', 'Accountant',
                   'Staff', '', 'ahmed@example.com', '', '0501234567', 'Married', 'Islam', 'United Arab Emirates', 'Dubai', 'False', 'False',
                   'manual', '', 'Emirates NBD', 'AE070331234567890123456', '', '302620122', '', 'WPS', '784-1990-1234567-1', '01/09/2027',
                   'AB1234567', '01/01/2030', '201/2024/1234567', '01/09/2026', '12345678', '01/09/2026', '6000', '2500', '800', '500', 'Active', '']
                  + bulk_import.TEMPLATE_SAMPLE_EXTRA)   # v1.67.5 (bugs) I1
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = max(14, len(str(col[0].value)) + 2)
        notes = wb.create_sheet('Read me')
        for line in ['Required columns end with *. Dates as dd/mm/yyyy.',
                     'Nationality: the nationality (FILIPINO) or the country (Philippines) – both work.',
                     'Branch / Department / Designation / Category: the name or the code.',
                     'Reports To: the employee code of the line manager (may be further down the file).',
                     'Salary: one column per salary component, named as in Payroll → Salary components (Basic Salary, Housing Allowance …).',
                     'Status Left / Exit date in the past: the employee is imported as a leaver (not active).',
                     'Rows with errors are listed after the upload with the reason; the other rows are imported.',
                     # v1.67.5 (bugs) I1
                     'Title: Mr, Mrs, Ms, Miss, Dr, Eng or Prof. Name in Arabic and Preferred Name are kept with the identity details.',
                     'Attendance Card / Barcode: the number on the employee\'s card – used by the barcode / QR punch; it must be unique.',
                     'Visa Location / Work Location: a branch name or code. City: text.',
                     'Profile Picture: the file name of the picture (e.g. EMP-0001.jpg). Put all pictures in one .zip and choose it as '
                     '"Profile pictures (.zip)" next to this file. JPG, PNG, WebP or GIF, up to 5 MB each.']:
            notes.append([line])
        out = io.BytesIO()
        wb.save(out)
        resp = HttpResponse(out.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = 'attachment; filename="employee_upload_template.xlsx"'
        return resp

    @action(detail=False, methods=['post'], parser_classes=[MultiPartParser, FormParser])
    def bulk_upload(self, request):
        if 'file' not in request.FILES:
            return Response({"error": "Please provide a file."}, status=400)

        upload_file = request.FILES['file']
        filename = upload_file.name.lower()
        all_errors = {"sheet1_errors": [], "sheet2_errors": []}

        try:
            dataset_sheet1 = Dataset()
            dataset_sheet2 = Dataset()
            dataset_sheet1.headers = []
            dataset_sheet2.headers = ['Employee Code', 'Field Name', 'Field Value']

            # ---------------- XLS/XLSX ----------------
            if filename.endswith(('.xlsx', '.xls')):
                workbook = load_workbook(upload_file, data_only=True)

                # Sheet 1: EmployeeMaster
                if "EmployeeMaster" not in workbook.sheetnames:
                    return Response({"error": "Sheet1 (EmployeeMaster) missing"}, status=400)
                sheet1 = workbook["EmployeeMaster"]
                dataset_sheet1.headers = [cell.value for cell in sheet1[1]]
                for row in sheet1.iter_rows(min_row=2):
                    dataset_sheet1.append([cell.value for cell in row])

                # Sheet 2: UDF
                if "UDF" in workbook.sheetnames:
                    sheet2 = workbook["UDF"]
                    if sheet2.max_row > 1:
                        headers = [cell.value for cell in sheet2[1]]

                        # Wide format parsing: all columns after Employee Code are UDF
                        emp_code_index = headers.index("Employee Code")
                        for row in sheet2.iter_rows(min_row=2):
                            emp_code = str(row[emp_code_index].value or "")
                            for col_idx, field_name in enumerate(headers):
                                if field_name == "Employee Code":
                                    continue
                                field_value = row[col_idx].value
                                if field_value not in (None, ''):
                                    dataset_sheet2.append([emp_code, field_name, str(field_value)])

            # ---------------- CSV ----------------
            elif filename.endswith('.csv'):
                file_data = upload_file.read().decode("utf-8-sig")
                csv_reader = csv.DictReader(io.StringIO(file_data))
                headers = csv_reader.fieldnames

                employee_columns = [f.column_name for f in EmployeeResource().fields.values()]
                dataset_sheet1.headers = employee_columns

                for row in csv_reader:
                    emp_row = [row.get(col, '') for col in employee_columns]
                    dataset_sheet1.append(emp_row)

                    emp_code = row.get('Employee Code', '')

                    # Wide format UDF columns
                    udf_columns = [h for h in headers if h not in employee_columns]
                    for udf_col in udf_columns:
                        field_value = row.get(udf_col, '')
                        if field_value not in (None, ''):
                            dataset_sheet2.append([emp_code, udf_col, str(field_value)])

            else:
                return Response({"error": "Invalid file format. Only .xlsx, .xls, .csv supported."}, status=400)

            # ---------------- Validation ----------------
            employee_resource = EmployeeResource()
            custom_field_resource = EmpCustomFieldValueResource()

            # EmployeeMaster validation
            for row_idx, row in enumerate(dataset_sheet1.dict, start=2):
                try:
                    employee_resource.before_import_row(row, row_idx=row_idx)
                except ValidationError as e:
                    all_errors["sheet1_errors"].append({"row": row_idx, "error": str(e)})

            # UDF validation
            for row_idx, row in enumerate(dataset_sheet2.dict, start=2):
                try:
                    field_name = (row.get('Field Name') or '').strip()
                    field_value = row.get('Field Value', '')
                    emp_code = row.get('Employee Code', '')

                    if not field_name:
                        raise ValidationError("Field Name cannot be empty")
                    if not emp_code:
                        raise ValidationError("Employee Code cannot be empty")

                    # Check if custom field exists
                    custom_field = Emp_CustomField.objects.filter(emp_custom_field=field_name).first()
                    if not custom_field:
                        raise ValidationError(f"Custom field '{field_name}' does not exist.")

                    # Handle date fields
                    if custom_field.data_type == 'date' and field_value:
                        if isinstance(field_value, (datetime, date)):
                            field_value = field_value.strftime('%d-%m-%Y')
                        elif isinstance(field_value, str):
                            field_value = field_value.strip()
                            if ' ' in field_value:
                                field_value = field_value.split(' ')[0]
                            for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d'):
                                try:
                                    parsed_date = datetime.strptime(field_value, fmt)
                                    field_value = parsed_date.strftime('%d-%m-%Y')
                                    break
                                except ValueError:
                                    continue
                            else:
                                raise ValidationError(
                                    f"Invalid date format for field '{field_name}'. Expected DD-MM-YYYY or DD/MM/YYYY."
                                )

                    # Update row with normalized value
                    row['Field Value'] = field_value

                except ValidationError as e:
                    all_errors["sheet2_errors"].append({"row": row_idx, "error": str(e)})

            if all_errors["sheet1_errors"] or all_errors["sheet2_errors"]:
                return Response({"errors": all_errors}, status=400)

            # ---------------- Import ----------------
            with transaction.atomic():
                employee_result = employee_resource.import_data(dataset_sheet1, dry_run=False, raise_errors=True)

            if dataset_sheet2:
                with transaction.atomic():
                    custom_field_result = custom_field_resource.import_data(dataset_sheet2, dry_run=False, raise_errors=True)
                return Response({
                    "message": f"{employee_result.total_rows} Employee records created, "
                               f"{custom_field_result.total_rows} UDF records created successfully"
                })

            return Response({"message": f"{employee_result.total_rows} Employee records created successfully."})

        except Exception as e:
            return Response({"error": str(e)}, status=400)

    
    @action(detail=False, methods=['get'])
    def download_default_excel_file(self, request):
        resource = EmployeeResource()
        headers = [field.column_name for field in resource.fields.values()]

        wb = Workbook()

        # ======== Common Styles ========
        black_font = Font(color="000000", bold=True)
        blue_fill = PatternFill(start_color="FF87CEEB", end_color="FF87CEEB", fill_type="solid")
        yellow_fill = PatternFill(start_color="FFF8DC", end_color="FFF8DC", fill_type="solid")  # light cream/yellow
        border_style = Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin')
        )

        # Helper function to style header row
        def style_header_row(ws, max_cols=10):
            """Style header row with blue fill and black bold text across full width."""
            for col in range(1, max_cols + 1):
                cell = ws.cell(row=1, column=col)
                if not cell.value:
                    cell.value = ""
                cell.fill = blue_fill
                cell.font = black_font
                cell.border = border_style
                ws.column_dimensions[cell.column_letter].width = 25
            ws.freeze_panes = "A2"  # freeze header

        # ======================================================
        # Sheet 1: EmployeeMaster
        # ======================================================
        ws1 = wb.active
        ws1.title = "EmployeeMaster"

        for col_num, header in enumerate(headers, 1):
            ws1.cell(row=1, column=col_num, value=header)
        style_header_row(ws1, max_cols=len(headers) + 5)

        # ======================================================
        # Sheet 2: UDF
        # ======================================================
        ws2 = wb.create_sheet(title="UDF")
        udf_headers = ["Employee Code"]
        for col_num, header in enumerate(udf_headers, 1):
            ws2.cell(row=1, column=col_num, value=header)
        style_header_row(ws2, max_cols=10)

        # ======================================================
        # Sheet 3: Instructions
        # ======================================================
        ws3 = wb.create_sheet(title="Instructions")
        ws3.sheet_view.showGridLines = False

        # Header Row
        ws3.cell(row=1, column=1, value="Instructions")
        ws3["A1"].alignment = Alignment(horizontal="center", vertical="center")
        style_header_row(ws3, max_cols=1)

        # Detailed instruction content
        instruction_text = (
            "📘 INSTRUCTIONS FOR EMPLOYEE BULK UPLOAD\n\n"
            "➡ SHEET 1: EmployeeMaster\n"
            "   • Employee Code - Must be unique for each employee (no duplicates).\n"
            "   • Employee First Name, Gender, DOB, Joining Date, and Confirmation Date are mandatory.\n"
            "   • DOB, Joining Date, and Confirmation Date must be in format DD/MM/YYYY.\n"
            "   • Branch, Department, Designation, and Category must match existing master data.\n"
            "   • Work Location, Visa Location must match existing branch names.\n"
            "   • Country and State names must match the database (case-insensitive).\n"
            "   • Nationality and Religion must exist in their respective master tables.\n"
            "   • Marital Status allowed values: Married, Single, Divorced, Widow.\n"
            "   • Gender allowed values: Male, Female, Other (or M, F, O).\n"
            "   • Email must follow valid format (e.g., name@domain.com).\n"
            "   • Person ID must be exactly 14 digits (numbers only, no scientific notation).\n"
            "   • Boolean fields (Iss ESS, Employee Status, Active, OT Applicable) accept values: True/False, Yes/No, 1/0.\n"
            "   • Trim unnecessary spaces — extra spaces are auto-normalized but discouraged.\n\n"
            "➡ SHEET 2: UDF (User Defined Fields)\n"
            "   • Used for uploading additional (custom) fields linked to employees.\n"
            "   • Only 'Employee Code' column is predefined; users can add extra columns for their custom fields.\n"
            "   • Employee Code must exist in EmployeeMaster.\n"
            "   • Date fields must be in DD-MM-YYYY or DD/MM/YYYY format.\n"
            "   • Dropdown, Radio, or Checkbox values must match allowed options in their setup.\n"
            "   • If a UDF field already exists for an employee, the system updates the value instead of duplicating.\n\n"
            "⚠️ COMMON VALIDATION NOTES:\n"
            "   • Ensure mandatory columns are filled; missing mandatory data will stop import.\n"
            "   • Ensure column headers are not renamed.\n"
            "   • Do not change sheet names.\n"
            "   • Do not delete or reorder system-generated columns.\n"
            "   • For optional fields, leave them blank (do not delete the column).\n\n"
                    )

        # Create bordered instruction box
        ws3.merge_cells("A2:A45")
        cell = ws3["A2"]
        cell.value = instruction_text
        cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")
        cell.font = Font(color="000000", bold=False)
        cell.fill = yellow_fill
        cell.border = border_style

        # Set readable layout
        ws3.column_dimensions["A"].width = 120  # wide enough for content
        for row in range(2, 46):
            ws3.row_dimensions[row].height = 25  # comfortable text height

        # ======================================================
        # Save to response
        # ======================================================
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        response = HttpResponse(
            output,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = 'attachment; filename=\"Employee_BulkUpload_Template.xlsx\"'
        return response
    @action(detail=False, methods=['get'])
    def download_default_csv_file(self, request):
        # Use EmployeeResource column names
        resource = EmployeeResource()
        headers = [field.column_name for field in resource.fields.values()]

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)  # only headers, no data

        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="Employee_Sample_Template.csv"'
        return response
#EMP_FAMILY
class EmpFamViewSet(viewsets.ModelViewSet):
    queryset = emp_family.objects.all()  # Retrieve all instances of emp_family model
    serializer_class = EmpFamSerializer  # Use EmpFamSerializer for serialization
    # permission_classes = [IsAuthenticated]  # Require authentication for access

    def get_queryset(self):
        user = self.request.user
        if user.is_authenticated:  # Check if user is authenticated
            if user.is_superuser or user.is_staff:  # Check if user is a superuser or staff
                return emp_family.objects.all()  # Return all instances of emp_family
            # v1.106.9 the company administrator and HR with the right see the records of their branches (the global flags
            # above are the server's: a company administrator saw none – the bulk-uploaded rows were not listed)
            from Chatter.views import has_code
            if has_code(self.request, 'view_emp_family', 'change_emp_family'):
                from AccessControl.access import limit_by_branch
                return limit_by_branch(self.request, emp_family.objects.all(), emp_field='emp_id')
            elif hasattr(user, 'emp_id'):  # If not a superuser or staff, filter based on emp_id
                return emp_family.objects.filter(emp_id=user.emp_id)
            elif user.is_ess:  # If user is an ESS, filter based on created_by
                return emp_family.objects.filter(created_by=user)
        return emp_family.objects.none()  # Return an empty queryset if user is not authenticated or does not meet any condition

#EMP_JOB HISTORY
class EmpJobHistoryvSet(viewsets.ModelViewSet):
    queryset = EmpJobHistory.objects.all()
    serializer_class = EmpJobHistorySerializer
    # permission_classes = [IsAuthenticated]
    def get_queryset(self):
        user = self.request.user
        if user.is_authenticated:
            if user.is_superuser or user.is_staff:  # Check if user is a superuser or staff
                return EmpJobHistory.objects.all()  # Return all instances of emp_family
            # v1.106.9 the company administrator and HR with the right see the records of their branches (the global flags
            # above are the server's: a company administrator saw none – the bulk-uploaded rows were not listed)
            from Chatter.views import has_code
            if has_code(self.request, 'view_empjobhistory', 'change_empjobhistory'):
                from AccessControl.access import limit_by_branch
                return limit_by_branch(self.request, EmpJobHistory.objects.all(), emp_field='emp_id')
            elif hasattr(user, 'emp_id'):  # Assuming 'emp_id' is the attribute that stores employee ID
                return EmpJobHistory.objects.filter(emp_id=user.emp_id)
            elif user.is_ess:  # If user is an ESS, filter based on created_by
                return EmpJobHistory.objects.filter(created_by=user)
        return EmpJobHistory.objects.none()
    def get_serializer_context(self):
        return {'request': self.request}
    
#EMP_QUALIFICATION HISTORY
class Emp_QualificationViewSet(viewsets.ModelViewSet):
    queryset = EmpQualification.objects.all()
    serializer_class = Emp_qf_Serializer
    permission_classes = [EmpQualificationCustomFieldPermission]
    def get_queryset(self):
        user = self.request.user
        if user.is_authenticated:
            if user.is_superuser or user.is_staff:  # Check if user is a superuser or staff
                return EmpQualification.objects.all()  # Return all instances of emp_family
            # v1.106.9 the company administrator and HR with the right see the records of their branches (the global flags
            # above are the server's: a company administrator saw none – the bulk-uploaded rows were not listed)
            from Chatter.views import has_code
            if has_code(self.request, 'view_empqualification', 'change_empqualification'):
                from AccessControl.access import limit_by_branch
                return limit_by_branch(self.request, EmpQualification.objects.all(), emp_field='emp_id')
            elif hasattr(user, 'emp_id'):  # Assuming 'emp_id' is the attribute that stores employee ID
                return EmpQualification.objects.filter(emp_id=user.emp_id)
            elif user.is_ess:  # If user is an ESS, filter based on created_by
                return EmpQualification.objects.filter(created_by=user)
        return EmpQualification.objects.none()
    def get_serializer_context(self):
        return {'request': self.request}
    

    
class DocumentViewSet(viewsets.ModelViewSet):
    queryset = document_type.objects.all()
    serializer_class = Document_typeSerializer
    # permission_classes = [DocTypePermission,] 
    def get_queryset(self):
        """v1.67.9 (screens) item 17: every document type – lists read for new choices leave the inactive ones out
        (AccessControl.access.active_only); the register (X-Include-Inactive) shows them with the Active / Inactive filter."""
        return document_type.objects.all()
    def destroy(self, request, *args, **kwargs):
        # v1.67.9 (screens) item 17: Delete deletes a document type nobody uses (a used one is refused before this runs –
        # DataTools.usage, 409 "in use" with Make inactive). It used to be switched off silently and then vanished from the
        # list for good (the list showed active ones only): it could not be made active again and its name stayed taken.
        return super().destroy(request, *args, **kwargs)
    

#EMP_DOCUMENT 
class Emp_DocumentViewSet(viewsets.ModelViewSet):
    queryset = Emp_Documents.objects.all()
    serializer_class = DocumentSerializer
    # permission_classes = [IsAuthenticated]
    def get_serializer_context(self):
        return {'request': self.request}
    def get_queryset(self):
        user = self.request.user
        if user.is_authenticated:
            if user.is_superuser or user.is_staff:  # Check if user is a superuser or staff
                return Emp_Documents.objects.all()  # Return all instances of emp_family
            # v1.62.10 (item 168): HR with the document rights work on their branches' documents – Update on Expiring documents
            # answered 404 for an HR manager who has an employee record (only the own documents were found)
            from Chatter.views import has_code
            if has_code(self.request, 'view_emp_documents', 'change_emp_documents'):
                from AccessControl.access import limit_by_branch
                return limit_by_branch(self.request, Emp_Documents.objects.all(), emp_field='emp_id')
            elif hasattr(user, 'emp_id'):  # Assuming 'emp_id' is the attribute that stores employee ID
                return Emp_Documents.objects.filter(emp_id=user.emp_id)
            elif user.is_ess:  # If user is an ESS, filter based on created_by
                return Emp_Documents.objects.filter(created_by=user)
        return Emp_Documents.objects.none()
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        # Check if there are any existing documents with the same emp_id and document_type
        # v1.56.1: employee and document type are needed (a KeyError answered 500 before)
        missing = [f for f in ('emp_id', 'document_type') if not serializer.validated_data.get(f)]
        if missing:
            from rest_framework.exceptions import ValidationError as _VE
            raise _VE({f: ['This field is required.'] for f in missing})
        existing_documents = Emp_Documents.objects.filter(
            emp_id=serializer.validated_data['emp_id'],
            document_type=serializer.validated_data['document_type']
        )

        if existing_documents.exists():
            # Deactivate existing documents
            for doc in existing_documents:
                doc.is_active = False
                doc.save()

        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

class Doc_ReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = Doc_Report.objects.all()
    serializer_class = DocumentReportSerializer
    permission_classes = [DocReportPermission]
    def __init__(self, *args, **kwargs):
        super(Doc_ReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request

    def get_available_fields(self):
        # Define your available fields logic specific to documents
        excluded_fields = {'id', 'created_at', 'created_by', 'updated_at', 'updated_by', 'emp_sl_no', 'emp_doc_document'}
        included_emp_master_fields = {'emp_first_name', 'emp_joined_date', 'emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id'}
        
        display_names = {
            "emp_id": "Employee ID",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "emp_joined_date": "Joining Date",
            "emp_branch_id": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "emp_doc_type": "Document Type",
            "emp_doc_number": "Document Number",
            "emp_doc_issued_date": "Issued Date",
            "emp_doc_expiry_date": "Expiry Date",
            "is_active": "Active",
            "document_type": "Document Type"
        }
        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name in included_emp_master_fields]
        emp_document_fields = [field.name for field in Emp_Documents._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + emp_document_fields}
        return available_fields
    def ensure_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if Doc_Report.objects.filter(file_name='doc_std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()   
    def generate_standard_report(self):
        try:
            file_name = self._std_name('doc_std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            documents = self._fast(self._scoped(Emp_Documents.objects.all(), 'emp_id__emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.doc_report_data(fields_to_include, documents)
            file_path = report_file(file_name, 'Doc_Report')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            Doc_Report.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'Doc_Report')}
            )

            print("Standard report generated successfully.")

        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = Doc_Report.objects.get(file_name=self._std_name('doc_std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except Doc_Report.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    @action(detail=False, methods=['get'])
    def select_document_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return JsonResponse({'available_fields': available_fields})
        
    @action(detail=False, methods=['post'])
    def generate_document_report(self, request, *args, **kwargs):
        if request.method == 'POST':
            try:
                file_name = request.data.get('file_name', 'report')
                fields_to_include = _qlist(getattr(request, 'data', request.POST), 'fields')
                # from_date = request.data.get('from_date')
                # to_date = request.data.get('to_date')
            except Exception as e:
                return JsonResponse({'status': 'error', 'message': _report_error(e)}, status=400)

            if not fields_to_include:
                fields_to_include = list(self.get_available_fields().keys())

            documents = limit_by_branch(request, Emp_Documents.objects.all(), branch_path='emp_id__emp_branch_id')  # v1.22.0 branch rights
            # documents = self.filter_documents_by_date_range(documents, from_date, to_date)

            report_data = self.doc_report_data(fields_to_include, documents)

            if not report_data:
                return JsonResponse({'status': 'error', 'message': 'No data to write into report'}, status=400)

            file_path = report_file(file_name, 'Doc_Report')
            try:
                with open(file_path, 'w') as file:
                    json.dump(report_data, file, default=str)
            except Exception as e:
                return JsonResponse({'status': 'error', 'message': 'Failed to write file – ' + _report_error(e)}, status=500)

            if Doc_Report.objects.filter(file_name=file_name).exists():   # v1.107.23 (P3 error log): a second report of the same name answered 500
                return JsonResponse({'status': 'error', 'message': f'A document report named "{file_name}" already exists – choose another name.'}, status=400)
            try:
                Doc_Report.objects.create(file_name=file_name, report_data=report_rel(file_name, 'Doc_Report'))
            except Exception as e:
                return JsonResponse({'status': 'error', 'message': 'Failed to save report – ' + _report_error(e)}, status=500)

            return JsonResponse({'status': 'success', 'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1], 'selected_fields_data': fields_to_include})
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)

    def doc_report_data(self, fields_to_include, documents):
        column_headings = {
            "emp_id": "Employee ID",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "emp_joined_date": "Joining Date",
            "emp_branch_id": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "emp_doc_type": "Document Type",
            "emp_doc_number": "Document Number",
            "emp_doc_issued_date": "Issued Date",
            "emp_doc_expiry_date": "Expiry Date",
            "is_active": "Active",
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        emp_document_fields = [field.name for field in Emp_Documents._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        report_data = []
        for document in documents:
            document_data = {}
            for field in fields_to_include:
                if field in emp_master_fields:
                    value = getattr(document.emp_id, field, 'N/A')
                    if isinstance(value, date):
                        value = value.isoformat()
                elif field in emp_document_fields:
                    value = getattr(document, field, 'N/A')
                else:
                    value = 'N/A'
                document_data[field] = value
            report_data.append(document_data)

        # print(f"Final report data: {report_data}")
        
        return report_data

    @action(detail=False, methods=['get'])
    def select_filter_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        selected_fields = request.session.get('selected_fields', [])
        report_id = request.GET.get('report_id')
        
        return Response({
            'available_fields': available_fields,
            'selected_fields': selected_fields,
            'report_id': report_id
        }) 
    @action(detail=False, methods=['post'])
    def filter_by_date(self, request, *args, **kwargs):
        tenant_id = request.tenant.schema_name
        report_id = request.data.get('report_id')
        start_date = request.data.get('start_date')
        end_date = request.data.get('end_date')

        # Replace slashes with hyphens
        # v1.106.13 (QA 2/16) without a date the report answered 500 (None.replace)
        if not start_date or not end_date:
            return JsonResponse({'status': 'error', 'message': 'Choose the start and end dates.'}, status=400)
        start_date = str(start_date).replace('/', '-')
        end_date = str(end_date).replace('/', '-')

        # Parse and validate the date range
        try:
            start_date = datetime.fromisoformat(start_date)
            end_date = datetime.fromisoformat(end_date)
        except ValueError as e:
            return JsonResponse({'status': 'error', 'message': f'Invalid date format: {str(e)}'}, status=400)

        # Fetch report data from your database
        try:
            report_instance = Doc_Report.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except Doc_Report.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

        # Filter data by date range
        date_filtered_data = [
            row for row in report_data
            if 'emp_doc_expiry_date' in row and row['emp_doc_expiry_date'] and
            start_date <= datetime.fromisoformat(row['emp_doc_expiry_date']) <= end_date
        ]

        # Save filtered data to Redis cache
        cache_key = f"{tenant_id}_{report_id}_date_filtered_data"
        cache.set(cache_key, date_filtered_data, timeout=None)  # Set timeout as needed

        return JsonResponse({
            'date_filtered_data': date_filtered_data,
            'report_id': report_id,
        })
      
    @action(detail=False, methods=['post'])
    def generate_doc_filter_table(self, request, *args, **kwargs):
        selected_fields = _qlist(getattr(request, 'data', request.POST), 'selected_fields')
        report_id = request.data.get('report_id')

        # Save selected fields to session
        request.session['selected_fields'] = selected_fields

        # Fetch date-filtered report data from session
        date_filtered_data = request.session.get('date_filtered_data', [])
        print("previosly date filtered ",date_filtered_data)
        
        # If no date-filtered data, attempt to fetch full report
        if not date_filtered_data:
            try:
                report = Doc_Report.objects.get(id=report_id)
                report_file_path = os.path.join(settings.MEDIA_ROOT, report.report_data.name)
                with open(report_file_path, 'r') as file:
                    report_content = json.load(file)
            except Doc_Report.DoesNotExist:
                return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

            date_filtered_data = report_content

        # If no fields are selected for filtration, default to all existing fields in the report
        if not selected_fields:
            if date_filtered_data:
                selected_fields = list(date_filtered_data[0].keys())  # Default to all keys in the first record
            else:
                selected_fields = []  # No data in the report
        # Get unique values for selected_fields from date-filtered data
        unique_values = self.get_unique_values_for_fields(date_filtered_data, selected_fields)

        processed_unique_values = {}
        for field, values in unique_values.items():
            processed_unique_values[field] = {
                'values': values,
            }

        return JsonResponse({
            'selected_fields': selected_fields,
            'report_id': report_id,
            'report_content': date_filtered_data,  # Pass filtered data to the frontend
            'unique_values': processed_unique_values,
        })

    def get_unique_values_for_fields(self, data, selected_fields):
        unique_values = {field: set() for field in selected_fields}
        # Extract data from the provided content
        for record in data:
            for field in selected_fields:
                if field in record:
                    unique_values[field].add(_hv(record[field]))

        # Convert sets to lists
        for field in unique_values:
            unique_values[field] = list(unique_values[field])
        return unique_values
       
    @action(detail=False, methods=['post'])
    def filter_document_report(self, request, *args, **kwargs):
        tenant_id = request.tenant.schema_name
        report_id = request.data.get('report_id')

        # Retrieve filtered data from Redis cache
        cache_key = f"{tenant_id}_{report_id}_date_filtered_data"
        filtered_data = cache.get(cache_key)

        if filtered_data is None:
            return JsonResponse({'status': 'error', 'message': 'No date-filtered data available'}, status=404)

        # Apply additional filtering here if needed
        # For example, based on other fields:
        additional_filters = {key: value for key, value in request.data.items() if key not in ('report_id',)}
        
        # Further filter based on additional criteria
        filtered_data = [
            row for row in filtered_data
            if all(row.get(key) == value for key, value in additional_filters.items())
        ]

        return JsonResponse({
            'filtered_data': filtered_data,
            'report_id': report_id,
        })

    # def match_filter_criteria(self, row_data, filter_criteria):
    #     for field, values in filter_criteria.items():
    #         row_value = row_data.get(field, '').strip() if row_data.get(field) else ''
    #         print(f"Checking field {field} with values {values} against row value {row_value}")  # Debugging statement
    #         if row_value not in values:
    #             return False
    #     return True 
    
    @action(detail=False, methods=['get'])
    def generate_excel_report(self, request, *args, **kwargs):
        report_id = request.GET.get('report_id')
        if not report_id:
            return HttpResponse('Report ID is missing', status=400)

        filtered_data = request.session.get('filtered_data')
        if not filtered_data:
            return HttpResponse('No filtered data available', status=400)

        # Mapping of internal field names to display names 
        field_names_mapping = {
            "emp_id": "Employee Code",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "emp_joined_date": "Joining Date",
            "emp_branch_id": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "emp_doc_type": "Document Type",
            "emp_doc_number": "Document Number",
            "emp_doc_issued_date": "Issued Date",
            "emp_doc_expiry_date": "Expiry Date",
            "is_active": "Active",
        }

        try:
            report_instance = Doc_Report.objects.get(id=int(report_id))
        except (Doc_Report.DoesNotExist, ValueError):
            return HttpResponse('Invalid or missing Report ID', status=404)

        # Create an Excel workbook
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = 'Filtered Report'
        
        # Define style for header row
        header_style = NamedStyle(name="header_style")
        header_style.font = Font(bold=True, color="FFFFFF")
        header_style.fill = PatternFill(start_color="0070C0", end_color="0070C0", fill_type="solid")

        # Add header row to Excel using display names and apply style
        if filtered_data:
            headers = [field_names_mapping.get(field_name, field_name) for field_name in filtered_data[0].keys()]
            sheet.append(headers)
            for cell in sheet[1]:
                cell.style = header_style

        # Add data rows to Excel using values from filtered_data
        for row in filtered_data:
            row_values = [row.get(field_name, '') for field_name in filtered_data[0].keys()]
            sheet.append(row_values)

        # Autofit column widths
        for column_cells in sheet.columns:
            length = max(len(str(cell.value)) for cell in column_cells)
            sheet.column_dimensions[column_cells[0].column_letter].width = length + 2

        # Save the workbook to a BytesIO stream
        excel_file = BytesIO()
        workbook.save(excel_file)
        excel_file.seek(0)

        # Prepare the response with Excel file as attachment
        response = HttpResponse(excel_file, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename=filtered_report_{report_id}.xlsx'
        return response
     
class Bulkupload_DocumentViewSet(viewsets.ModelViewSet):
    queryset = Emp_Documents.objects.all()
    serializer_class = DocBulkuploadSerializer
    parser_classes = (MultiPartParser, FormParser)
    
    @action(detail=False, methods=['get'])
    def download_demo_excel(self, request):
        # Only column headers
        columns = ["Employee Code", "Document Type", "Document Number", "Document Issued Date","Document Expiry Date","Active"]

        # Empty DataFrame (only headers, no rows)
        df = pd.DataFrame(columns=columns)

        # Save to Excel in memory
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="xlsxwriter") as writer:
            df.to_excel(writer, index=False, sheet_name="Employee Documents")

        buffer.seek(0)
        response = HttpResponse(
            buffer,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="sample_emp_documents_sheet.xlsx"'
        return response

    @action(detail=False, methods=['get'])
    def download_demo_csv(self, request):
        # Only column headers
        columns = ["Employee Code", "Document Type", "Document Number", "Document Issued Date","Document Expiry Date","Active"]

        df = pd.DataFrame(columns=columns)

        buffer = io.StringIO()
        df.to_csv(buffer, index=False)

        response = HttpResponse(buffer.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="sample_emp_documents_sheet.csv"'
        return response
    @action(detail=False, methods=['post'], parser_classes=[MultiPartParser, FormParser])
    def bulk_upload(self, request):
        if 'file' not in request.FILES:
            return Response({"error": "Please provide a file."}, status=400)

        upload_file = request.FILES['file']
        filename = upload_file.name.lower()
        all_errors = {"sheet1_errors": [], "sheet2_errors": []}

        try:
            dataset_sheet1 = Dataset()
            dataset_sheet2 = Dataset()
            dataset_sheet1.headers = []
            dataset_sheet2.headers = ['Document Number', 'Field Name', 'Field Value']

            # ---------------- XLS/XLSX ----------------
            if filename.endswith(('.xlsx', '.xls')):
                workbook = load_workbook(upload_file, data_only=True)

                # Sheet 1: DocumentMaster
                if "DocumentMaster" not in workbook.sheetnames:
                    return Response({"error": "Sheet1 (DocumentMaster) missing"}, status=400)
                sheet1 = workbook["DocumentMaster"]
                dataset_sheet1.headers = [cell.value for cell in sheet1[1]]
                for row in sheet1.iter_rows(min_row=2):
                    dataset_sheet1.append([cell.value for cell in row])

                # Sheet 2: UDF
                if "Doc-UDF" in workbook.sheetnames:
                    sheet2 = workbook["Doc-UDF"]
                    if sheet2.max_row > 1:
                        headers = [cell.value for cell in sheet2[1]]

                        # Wide format parsing: all columns after Employee Code are UDF
                        emp_code_index = headers.index("Document Number")
                        for row in sheet2.iter_rows(min_row=2):
                            emp_code = str(row[emp_code_index].value or "")
                            for col_idx, field_name in enumerate(headers):
                                if field_name == "Document Number":
                                    continue
                                field_value = row[col_idx].value
                                if field_value not in (None, ''):
                                    dataset_sheet2.append([emp_code, field_name, str(field_value)])

            # ---------------- CSV ----------------
            elif filename.endswith('.csv'):
                file_data = upload_file.read().decode("utf-8-sig")
                csv_reader = csv.DictReader(io.StringIO(file_data))
                headers = csv_reader.fieldnames

                employee_columns = [f.column_name for f in DocumentResource().fields.values()]
                dataset_sheet1.headers = employee_columns

                for row in csv_reader:
                    emp_row = [row.get(col, '') for col in employee_columns]
                    dataset_sheet1.append(emp_row)

                    emp_code = row.get('Document Number', '')

                    # Wide format UDF columns
                    udf_columns = [h for h in headers if h not in employee_columns]
                    for udf_col in udf_columns:
                        field_value = row.get(udf_col, '')
                        if field_value not in (None, ''):
                            dataset_sheet2.append([emp_code, udf_col, str(field_value)])

            else:
                return Response({"error": "Invalid file format. Only .xlsx, .xls, .csv supported."}, status=400)

            # ---------------- Validation ----------------
            employee_resource = DocumentResource()
            custom_field_resource = EmpDocumentCustomFieldValueResource()

            # DocumentMaster validation
            for row_idx, row in enumerate(dataset_sheet1.dict, start=2):
                try:
                    employee_resource.before_import_row(row, row_idx=row_idx)
                except ValidationError as e:
                    all_errors["sheet1_errors"].append({"row": row_idx, "error": str(e)})

            # UDF validation
            for row_idx, row in enumerate(dataset_sheet2.dict, start=2):
                try:
                    field_name = (row.get('Field Name') or '').strip()
                    field_value = row.get('Field Value', '')
                    emp_code = row.get('Document Number', '')

                    if not field_name:
                        raise ValidationError("Field Name cannot be empty")
                    if not emp_code:
                        raise ValidationError("Employee Code cannot be empty")

                    # Check if custom field exists
                    custom_field = EmpDocuments_CustomField.objects.filter(emp_custom_field=field_name).first()
                    if not custom_field:
                        raise ValidationError(f"Custom field '{field_name}' does not exist.")

                    # Handle date fields
                    if custom_field.data_type == 'date' and field_value:
                        if isinstance(field_value, (datetime, date)):
                            field_value = field_value.strftime('%d-%m-%Y')
                        elif isinstance(field_value, str):
                            field_value = field_value.strip()
                            if ' ' in field_value:
                                field_value = field_value.split(' ')[0]
                            for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d'):
                                try:
                                    parsed_date = datetime.strptime(field_value, fmt)
                                    field_value = parsed_date.strftime('%d-%m-%Y')
                                    break
                                except ValueError:
                                    continue
                            else:
                                raise ValidationError(
                                    f"Invalid date format for field '{field_name}'. Expected DD-MM-YYYY or DD/MM/YYYY."
                                )

                    # Update row with normalized value
                    row['Field Value'] = field_value

                except ValidationError as e:
                    all_errors["sheet2_errors"].append({"row": row_idx, "error": str(e)})

            if all_errors["sheet1_errors"] or all_errors["sheet2_errors"]:
                return Response({"errors": all_errors}, status=400)

            # ---------------- Import ----------------
            with transaction.atomic():
                employee_result = employee_resource.import_data(dataset_sheet1, dry_run=False, raise_errors=True)

            if dataset_sheet2:
                with transaction.atomic():
                    custom_field_result = custom_field_resource.import_data(dataset_sheet2, dry_run=False, raise_errors=True)
                return Response({
                    "message": f"{employee_result.total_rows} Employee Documents records created, "
                               f"{custom_field_result.total_rows} UDF records created successfully"
                })

            return Response({"message": f"{employee_result.total_rows} Employee Documents records created successfully."})

        except Exception as e:
            return Response({"error": str(e)}, status=400)

class EmplistViewSet(BranchAccessMixin,viewsets.ReadOnlyModelViewSet):  # Read-only API (GET only)
    # v1.26.0: linked names in the same query (was 4 queries per employee); ordered by code
    queryset = emp_master.objects.filter(is_active=True).select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id').order_by('emp_code')
    serializer_class = EmplistSerializer
    permission_classes = [EmplistPermission]   # 1.107.14 (O-1): approvers without the employee right get their team only (was 403)

    # v1.40.1: employee pickers on big companies – `?search=` (or `?q=`) matches the code or the name, and
    # `?page_size=` (+ `?page=`) returns a page as {count, page, page_size, results}. Without page_size the
    # whole (filtered) list comes back as before, so the other screens are unchanged.
    def get_queryset(self):
        from django.db.models import Q, Value as V, F
        from django.db.models.functions import Concat, Coalesce
        if str(self.request.query_params.get('include_left') or '').lower() in ('1', 'true', 'yes'):
            # F34: HR letters (experience letter, final NOC) are also issued to employees who have left – still only in the
            # user's branches (the branch filter of the mixin applies to this list too)
            self.queryset = emp_master.objects.all().select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id').order_by('-is_active', 'emp_code')
        qs = super().get_queryset()
        from .team_scope import has_full_employee_view, team_employee_ids
        if not has_full_employee_view(self.request.user):
            qs = qs.filter(id__in=team_employee_ids(self.request.user))   # 1.107.14 (O-1): own team only
        q = (self.request.query_params.get('search') or self.request.query_params.get('q') or '').strip()
        if q:
            qs = qs.annotate(_full=Concat(Coalesce(F('emp_first_name'), V('')), V(' '), Coalesce(F('emp_last_name'), V(''))))
            for word in q.split()[:5]:
                qs = qs.filter(Q(emp_code__icontains=word) | Q(_full__icontains=word))
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        ps = request.query_params.get('page_size')
        if not ps:
            return Response(self.get_serializer(qs, many=True).data)
        try:
            size = max(1, min(int(ps), 1000)); page = max(1, int(request.query_params.get('page') or 1))
        except (TypeError, ValueError):
            size, page = 50, 1
        total = qs.count()
        rows = qs[(page - 1) * size: page * size]
        return Response({'count': total, 'page': page, 'page_size': size, 'results': self.get_serializer(rows, many=True).data})

# EmpLeaveRequest
class EmpLeaveRequestViewSet(viewsets.ModelViewSet):
    queryset = EmpLeaveRequest.objects.all()
    serializer_class = EmpLeaveRequestSerializer
    # permission_classes = [IsAuthenticated]
    def get_serializer_context(self):
        return {'request': self.request}
    

class NotificationViewset(viewsets.ModelViewSet):
    queryset = notification.objects.all()
    serializer_class = NotificationSerializer
    permission_classes = [NotificationPermission]
    def get_queryset(self):
        user = self.request.user

        # v1.67.6 (setup) item 14: all notifications only for a company administrator or a user whose permission groups give
        # the employee-document right (was: anybody with the staff flag – a back-office user saw every employee's documents)
        from AccessControl.access import ctx as _zctx
        _c = _zctx(self.request)
        if _c.admin or 'view_notification' in _c.codes or 'view_emp_documents' in _c.codes:
            return notification.objects.all().order_by('-created_at')

        # Normal employee (ESS User) → only notifications related to their documents
        return notification.objects.filter(
            document_id__emp_id__users=user
        ).order_by('-created_at')

class EmpMarketSkillViewSet(viewsets.ModelViewSet):
    queryset = EmployeeMarketingSkill.objects.all()
    serializer_class = EmpMarketSkillSerializer 
    permission_classes = [EmployeeMarketingSkillPermission]
 
class EmpPrgrmSkillViewSet(viewsets.ModelViewSet):
    queryset = EmployeeProgramSkill.objects.all()
    serializer_class = EmpPrgrmSkillSerializer
    permission_classes = [EmployeeProgramSkillPermission]

    
class EmpLangSkillViewSet(viewsets.ModelViewSet):
    queryset = EmployeeLangSkill.objects.all()
    serializer_class = EmpLangSkillSerializer  
    permission_classes = [EmployeeLangSkillPermission]


class RequestTypeViewset(viewsets.ModelViewSet):
    queryset = RequestType.objects.all()
    serializer_class = RequestTypeSerializer
    permission_classes = [RequestTypePermission]

    def list(self, request, *args, **kwargs):   # v1.106.10 (ESS check): the standard types of a company that has none
        try:
            from SelfService.request_defaults import ensure_general_types
            ensure_general_types(request.user)
        except Exception:   # noqa: BLE001
            pass
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        request_type = serializer.save()
        if ApprovalWorkflow.objects.filter(request_type=request_type).exists():   # v1.88.0 (#203) its chain is made already (no approval by default)
            return

        # v1.73.1 (ESS test B9) a new request type started as "No approval", so every request of it was approved the moment it was
        # sent – by nobody. It starts with the reporting manager; HR chooses "No approval" on the workflow when that is wanted.
        workflow = ApprovalWorkflow.objects.create(
            request_type=request_type,
            approval_type=__import__('ZeoAdmin.approval_defaults', fromlist=['x']).new_kind('General requests')   # v1.88.0 (#203) "No approval" in a company with no approval by default
        )

        workflow.branch.set(request_type.branch.all())

        ApprovalLevel.objects.create(
            workflow=workflow,
            level=1,
            role="Auto Level",
            approver=None
        )

class EmailTemplateViewset(viewsets.ModelViewSet):
    queryset = EmailTemplate.objects.all()
    serializer_class = EmailTemplateSerializer
    # Custom action to get the placeholders dynamically
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            'request': [
                '{{ doc_number }}',
                '{{ request_type }}',
                '{{ reason }}',
                # Add other request-related placeholders here
            ],
            'employee': [
                '{{ doc_number }}',
                '{{ request_type }}',
                '{{ reason }}',
                '{{ recipient_name }}',
                '{{ emp_first_name }}',
                '{{ emp_last_name }}',
                '{{ employee_name }}',
                '{{ emp_code }}',
                '{{ emp_gender }}',
                '{{ emp_date_of_birth }}',
                '{{ emp_personal_email }}',
                '{{ emp_company_email }}',
                '{{ emp_branch_name }}',
                '{{ emp_department_name }}',
                '{{ emp_designation_name }}'
            ]
        }
        return Response(placeholders)

    # Custom action to fetch the available From and To addresses
    @action(detail=False, methods=['get'], url_path='from-to-addresses')
    def from_to_list(self, request):
        # v1.107.2 (security test): only for logins who may see the template screen; employees of their branches (template_recipients)
        from AccessControl.access import template_recipients
        to_list = template_recipients(request, self)
        if to_list is None:
            from Translations.i18n import tr as _tr
            return Response({'detail': _tr('You do not have permission to see the e-mail addresses of the employees.')}, status=403)
        from_addresses = EmailConfiguration.objects.filter(is_active=True).values_list('email_host_user', flat=True)
        return Response({
            'from_addresses': from_addresses,
            'to_addresses': to_list
        })

from django.db import transaction
class GeneralRequestViewset(viewsets.ModelViewSet):
    queryset = GeneralRequest.objects.all()
    serializer_class = GeneralRequestSerializer
    permission_classes =[IsSuperUserOrHasGeneralRequestPermission]
    def perform_create(self, serializer):
        with transaction.atomic():
            employee = serializer.validated_data.get('employee')
            document_number = serializer.validated_data.get('document_number')

            # ✅ Check employee
            if not employee:
                raise ValidationError("Employee is required.")

            # ✅ FIX: fallback to work_location if emp_branch_id missing
            branch_id = employee.emp_branch_id or employee.work_location

            if not branch_id:
                raise ValidationError("Employee branch is missing in employee master.")

            try:
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch_id,
                    type='general_request',
                )
            except DocumentNumbering.DoesNotExist:
                raise NotFound(
                    f"No document numbering configuration found for branch {branch_id} and general request."
                )

            current_date = _zt_today()

            # ✅ Manual document number validation
            if document_number:
                if doc_config.start_date and doc_config.end_date:
                    if not (doc_config.start_date <= current_date <= doc_config.end_date):
                        raise ValidationError(
                            "Document number cannot be assigned outside the valid date range."
                        )
            else:
                # ✅ Auto-generate
                document_number = doc_config.next_unused(GeneralRequest)   # v1.37.1: skips numbers already used

            serializer.save(document_number=document_number)

    @action(detail=False, methods=['get'])
    def employee_request_history(self, request):
        employee_id = request.query_params.get('employee_id')
        if not employee_id:
            return Response({'error': 'Employee ID is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        requests = GeneralRequest.get_employee_requests(employee_id)

        # Manually serialize the fields you want
        history_data = []
        for request in requests:
            history_data.append({
                'doc_number': request.doc_number,
                'reason': request.reason,
                'branch': request.branch.branch_name if request.branch else None,
                'request_type': request.request_type.name if request.request_type else None,
                'status': request.status,
                'created_at_date': request.created_at_date,
            })

        return Response(history_data, status=status.HTTP_200_OK)
    

    # @action(detail=False, methods=['get'])
    # def employee_request_history(self, request):
    #     employee_id = request.query_params.get('employee_id')
    #     if not employee_id:
    #         return Response({'error': 'Employee ID is required'}, status=status.HTTP_400_BAD_REQUEST)
        
    #     requests = GeneralRequest.get_employee_requests(employee_id)

    #     # Manually serialize the fields you want
    #     history_data = []
    #     for request in requests:
    #         history_data.append({
    #             'doc_number': request.doc_number,
    #             'reason': request.reason,
    #             'branch': request.branch.branch_name if request.branch else None,
    #             'request_type': request.request_type.name if request.request_type else None,
    #             'status': request.status,
    #             'created_at_date': request.created_at_date,
    #         })

    #     return Response(history_data, status=status.HTTP_200_OK)

class ApprovalLevelViewset(viewsets.ModelViewSet):
    queryset = ApprovalWorkflow.objects.all()
    serializer_class = ApprovalWorkflowSerializer
    permission_classes = [ApprovalLevelPermission]

class CommonWorkflowViewSet(viewsets.ModelViewSet):
        queryset = CommonWorkflow.objects.all()
        serializer_class  = CommonWorkflowSerializer   

def _branch_ids_param(request):   # v1.40.1: the sidebar branch filter (?branch_id=[1,2]) of the approvals pages
    import json as _json
    raw = request.query_params.get('branch_id')
    if not raw:
        return []
    try:
        ids = _json.loads(raw)
        if not isinstance(ids, list):
            ids = [ids]
    except Exception:
        ids = raw.strip('[]').split(',')
    return [int(i) for i in ids if str(i).strip().isdigit()]


class ApprovalViewset(viewsets.ModelViewSet):
    queryset = Approval.objects.all()
    serializer_class = ApprovalSerializer
    lookup_field = 'pk'

    def get_queryset(self):
        user = self.request.user

        if not user.is_authenticated:
            return Approval.objects.none()

        qs = Approval.objects.select_related('general_request', 'general_request__employee', 'general_request__request_type',
                                             'general_request__branch', 'approver', 'deligate_to').order_by('-id')   # v1.40.1
        if not user.is_superuser:
            qs = qs.filter(
                Q(approver=user) |
                Q(deligate_to=user, is_deligate=True)
            ).distinct()
        ids = _branch_ids_param(self.request)
        if ids and getattr(self, 'action', None) == 'list':   # v1.40.1
            qs = qs.filter(general_request__employee__emp_branch_id__in=ids)
        return qs

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()

        note = request.data.get("note")

        approval.approve(note=note)

        return Response(
            {
                "message": "Request approved successfully.",
                "status": approval.status,
                "note": note,
            },
            status=status.HTTP_200_OK
        )

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()

        note = request.data.get("note")

        approval.reject(note=note)

        return Response(
            {
                "message": "Request rejected successfully.",
                "status": approval.status,
                "note": note,
            },
            status=status.HTTP_200_OK
        )

    
    @action(detail=True, methods=["post"])
    def delegate(self, request, pk=None):
        approval = self.get_object()

        delegate_user_id = request.data.get("deligate_to")

        if not delegate_user_id:
            return Response(
                {"error": "Delegate user is required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        delegate_user = get_object_or_404(CustomUser, pk=delegate_user_id)

        if delegate_user == approval.approver:
            return Response(
                {"error": "You cannot delegate to yourself."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if approval.is_deligate:
            return Response(
                {"error": "This approval has already been delegated."},
                status=status.HTTP_400_BAD_REQUEST
            )

        approval.deligate_to = delegate_user
        approval.is_deligate = True
        approval.deligate_response = None
        approval.save()

        # v1.40.1: the e-mail is best effort and the delegation is answered even when the user has no e-mail address
        # (the success response sat inside "if delegate_user.email", so the request ended in a 500 and the screen
        # never showed the delegation; an SMTP failure broke it too)
        if delegate_user.email:

            subject = "Delegation Assigned"

            message = f"""
                Delegation Assigned

                Hello {delegate_user.get_username() or delegate_user.username},

                You have been assigned a new delegation request.

                DELEGATION DETAILS
                ___________________

                Original Approver : {approval.approver.username}
                Delegate To       : {delegate_user.username}
                Delegated At      : {approval.updated_at}

                REQUEST DETAILS
                _________________

                Document Number : {approval.general_request.document_number}
                Employee        : {approval.general_request.employee}
                Request Type    : {approval.general_request.request_type}
                Status          : {approval.general_request.status}

                Please review the request and send your response to the original approver.

                Thank You.
                """

            try:
                send_mail(
                    subject,
                    message,
                    None,
                    [delegate_user.email],
                    fail_silently=True,
                )
            except Exception as _e:   # v1.40.1
                logger.warning("Delegation e-mail not sent: %s", _e)

        created_notification = send_notification_email(
            user=delegate_user,
            employee=None,
            branch=None,
            title="Delegation Assigned",
            message=f"{approval.approver.username} has delegated request {approval.general_request.document_number} to you.",
            template_type="request_created",
            delegate_user=approval.approver,
        )

        print("Notification Created:", created_notification)

        return Response(
            {
                "message": "Approval delegated successfully.",
                "approval_id": approval.id,
                "approver": approval.approver.username,
                "delegate_to": delegate_user.username,
                "status": approval.status,
            },
            status=status.HTTP_200_OK,
        )
    @action(detail=True, methods=["post"])
    def send_response(self, request, pk=None):
        approval = self.get_object()

        response_text = request.data.get("deligate_response")

        if not response_text:
            return Response({"error": "Response is required"}, status=400)

        approval.deligate_response = response_text
        approval.save()

        # ---------------- EMAIL ----------------
        if approval.approver and approval.approver.email:
            send_mail(
                subject="Delegation Response Received",
                message=response_text,
                from_email=None,
                recipient_list=[approval.approver.email],
                fail_silently=True,   # v1.62.1: best effort (item 203)
            )

        # ---------------- NOTIFICATION ----------------
        send_notification_email(
            user=approval.approver,
            employee=None,
            branch=None,
            title="Delegation Response Received",
            message=response_text,
            template_type="request_created",
            delegate_user=approval.deligate_to,
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })
    
class UserNotificationsViewSet(viewsets.ModelViewSet):
    queryset = RequestNotification.objects.all()
    serializer_class = ReqNotifySerializer
    # permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        # v1.67.6 (setup) item 14: every request notification only for a company administrator (was: anybody with the staff
        # flag saw the approval notifications of all users); everybody else sees the ones addressed to them
        from AccessControl.access import ctx as _zctx
        if (_zctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return RequestNotification.objects.all().order_by('-created_at')
        # Normal user → show request notifications assigned directly to them
        qs = RequestNotification.objects.filter(
            Q(recipient_user=user.id, is_deligate=False) |
            Q(recipient_employee__users=user, is_deligate=False) & (Q(recipient_user__isnull=True) | Q(recipient_user=user.id)) |   # v1.73.1 (ESS test B19) not the approver's copy
            Q(deligate_user=user.id, is_deligate=True)
        ).distinct().order_by('-created_at')

        return qs
from django.shortcuts import render, get_object_or_404
from django.http import HttpResponse


class EmailConfigurationViewSet(viewsets.ModelViewSet):
    queryset = EmailConfiguration.objects.all()
    serializer_class = EmailConfigurationSerializer
    lookup_field = 'pk'
    
    def perform_create(self, serializer):
        instance = serializer.save()
        if instance.is_active:
            # Deactivate other configurations
            EmailConfiguration.objects.filter(is_active=True).exclude(pk=instance.pk).update(is_active=False)


    
class GeneralReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = GeneralRequestReport.objects.all()
    serializer_class = GeneralReportSerializer
    # permission_classes = [GeneralRequestReportPermission]
    
    def __init__(self, *args, **kwargs):
        super(GeneralReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request

    def get_available_fields(self):
        excluded_fields = {'id', 'created_by'}
        included_emp_master_fields = { 'emp_first_name', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id','emp_branch_id'}
        
        display_names = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "emp_joined_date": "Joining Date",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "doc_number": "Document Number",
            "reason": "Reason",
            "total":"Total",
            "request_type": "Request Type",
            "approved": "Approved Request",
            "document_number": "Document Number",
            "request_document": "Request Document",
            "is_processed": "Is processed",
            "created_at_date":"Request Date",
           
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name in included_emp_master_fields]
        general_request_fields = [field.name for field in GeneralRequest._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + general_request_fields}
        return available_fields
    
    @action(detail=False, methods=['get'])
    def select_generalreport_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
       
    @action(detail=False, methods=['post'])
    def generate_general_report(self, request, *args, **kwargs):
        if request.method == 'POST':
            try:
                file_name = request.POST.get('file_name', 'report')
                fields_to_include = _qlist(getattr(request, 'data', request.POST), 'fields')
                # from_date = parse_date(request.POST.get('from_date'))
                # to_date = parse_date(request.POST.get('to_date'))
            except Exception as e:
                return JsonResponse({'status': 'error', 'message': _report_error(e)}, status=400)
            
            if not fields_to_include:
                fields_to_include = list(self.get_available_fields().keys())
            
            generalreport = limit_by_branch(request, GeneralRequest.objects.all(), branch_path='employee__emp_branch_id')  # v1.22.0 branch rights
            # documents = self.filter_documents_by_date_range(documents)

            report_data = self.generate_report_data(fields_to_include,generalreport)
            file_path = report_file(file_name, 'GeneralRequestReport')
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format


            GeneralRequestReport.objects.create(file_name=file_name, report_data=report_rel(file_name, 'GeneralRequestReport'))
            return JsonResponse({'status': 'success', 'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],'selected_fields_data': fields_to_include,})
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)

   
    def general_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if GeneralRequestReport.objects.filter(file_name='generalrequest_std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('generalrequest_std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            generalreport = self._fast(self._scoped(GeneralRequest.objects.all(), 'employee__emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, generalreport)
            file_path = report_file(file_name, 'GeneralRequestReport')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            GeneralRequestReport.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'GeneralRequestReport')}
            )
        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = GeneralRequestReport.objects.get(file_name=self._std_name('generalrequest_std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except GeneralRequestReport.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    def generate_report_data(self, fields_to_include,generalreport):
        column_headings = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_middle_name": "Middle Name",   # v1.13.0
            "branch": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "doc_number": "Document Number",
            "reason": "Reason",
            "total":"Total",
            "request_type": "Request Type",
            "approved": "Approved Request",
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        general_request_fields = [field.name for field in GeneralRequest._meta.get_fields() if isinstance(field, Field) and field.name != 'id']

        report_data = []
        for document in generalreport:
            general_data = {}
            for field in fields_to_include:
                if field in emp_master_fields:
                    value = getattr(document.employee, field, 'N/A')
                    if isinstance(value, date):
                        value = value.isoformat()
                elif field in general_request_fields:
                    value = getattr(document, field, 'N/A')
                else:
                    value = 'N/A'
                general_data[field] = value
            report_data.append(general_data)
        return report_data            

    @action(detail=False, methods=['get'])
    def select_filter_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        selected_fields = request.session.get('selected_fields', [])
        report_id = request.GET.get('report_id')  # Get report_id from query parameters

        
        return Response({
            'available_fields': available_fields,
            'selected_fields': selected_fields,
            'report_id': report_id
        }) 
      
    @action(detail=False, methods=['post'])
    def filter_by_date(self, request, *args, **kwargs):
        tenant_id = request.tenant.schema_name
        report_id = request.data.get('report_id')
        start_date = request.data.get('start_date')
        end_date = request.data.get('end_date')

        # Replace slashes with hyphens
        # v1.106.13 (QA 2/16) without a date the report answered 500 (None.replace)
        if not start_date or not end_date:
            return JsonResponse({'status': 'error', 'message': 'Choose the start and end dates.'}, status=400)
        start_date = str(start_date).replace('/', '-')
        end_date = str(end_date).replace('/', '-')

        # Parse and validate the date range
        try:
            start_date = datetime.fromisoformat(start_date)
            end_date = datetime.fromisoformat(end_date)
        except ValueError as e:
            return JsonResponse({'status': 'error', 'message': f'Invalid date format: {str(e)}'}, status=400)

        # Fetch report data from your database
        try:
            report_instance = GeneralRequestReport.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except GeneralRequestReport.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

        # Filter data by date range
        date_filtered_data = [
            row for row in report_data
            if 'created_at_date' in row and row['created_at_date'] and
            start_date <= datetime.fromisoformat(row['created_at_date']) <= end_date
        ]

        # Save filtered data to Redis cache
        cache_key = f"{tenant_id}_{report_id}_date_filtered_data"
        cache.set(cache_key, date_filtered_data, timeout=None)  # Set timeout as needed

        return JsonResponse({
            'date_filtered_data': date_filtered_data,
            'report_id': report_id,
        })
    
    @action(detail=False, methods=['post'])
    def generate_filter_table(self, request, *args, **kwargs):
        selected_fields = _qlist(getattr(request, 'data', request.POST), 'selected_fields')
        report_id = request.data.get('report_id')

        # Fetch previously filtered date data from the `apply_date_filter` method
        date_filtered_data = getattr(self, 'date_filtered_data', [])
        print("previous",date_filtered_data)

        # If no date-filtered data, attempt to fetch full report
        if not date_filtered_data:
            report_instance = get_object_or_404(GeneralRequestReport, id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
            date_filtered_data = report_data

        # Default to all fields if no specific fields selected
        if not selected_fields and date_filtered_data:
            selected_fields = list(date_filtered_data[0].keys())

        # Get unique values for selected_fields from date-filtered data
        unique_values = self.get_unique_values_for_fields(date_filtered_data, selected_fields)

        processed_unique_values = {
            field: {'values': values}
            for field, values in unique_values.items()
        }

        return JsonResponse({
            'selected_fields': selected_fields,
            'report_id': report_id,
            'report_content': date_filtered_data,
            'unique_values': processed_unique_values,
            # 'column_headings': column_headings
        })

    def get_unique_values_for_fields(self, data, selected_fields):
        unique_values = {field: set() for field in selected_fields}
        for record in data:
            for field in selected_fields:
                if field in record:
                    unique_values[field].add(_hv(record[field]))

        for field in unique_values:
            unique_values[field] = list(unique_values[field])
        return unique_values
    @action(detail=False, methods=['post'])
    def general_filter_report(self, request, *args, **kwargs):
        tenant_id = request.tenant.schema_name
        report_id = request.data.get('report_id')

        # Retrieve filtered data from Redis cache
        cache_key = f"{tenant_id}_{report_id}_date_filtered_data"
        filtered_data = cache.get(cache_key)

        if filtered_data is None:
            return JsonResponse({'status': 'error', 'message': 'No date-filtered data available'}, status=404)
        # Apply additional filtering here if needed
        # For example, based on other fields:
        additional_filters = {key: value for key, value in request.data.items() if key not in ('report_id',)}
        
        # Further filter based on additional criteria
        filtered_data = [
            row for row in filtered_data
            if all(row.get(key) == value for key, value in additional_filters.items())
        ]
        return JsonResponse({
            'filtered_data': filtered_data,
            'report_id': report_id,
        })

class UpdateESSUserView(APIView):
    def post(self, request, *args, **kwargs):
        selected_employee_ids = request.data.get('selected_employee_ids', [])

        if not selected_employee_ids:
            return Response({'detail': 'At least one selected employee ID is required.'}, status=status.HTTP_400_BAD_REQUEST)

        check_branch(request, employee_id=selected_employee_ids)  # v1.22.0 branch rights
        selected_employees = emp_master.objects.filter(id__in=selected_employee_ids)

        if not selected_employees.exists():
            return Response({'detail': 'No valid employees found.'}, status=status.HTTP_404_NOT_FOUND)

        # Update the SelectedEmpNotify record with the selected employees
        preference, created = SelectedEmpNotify.objects.get_or_create(id=1)
        branches = allowed_branches(request)  # v1.22.0 branch rights: keep other branches' selections untouched
        if branches is not None:
            others = preference.selected_employees.exclude(emp_branch_id__in=branches)
            selected_employees = list(selected_employees) + list(others)
        preference.selected_employees.set(selected_employees)
        preference.save()

        return Response({'detail': 'Selected employees updated successfully.'}, status=status.HTTP_200_OK)


def _fa_hidden(request):
    """v1.107.2 (security test on 1.107.1): the fields Settings › Field access hides from this login on the employee master – the
    employee exports (CSV / Excel) still wrote them (a hidden date of birth was in the export)."""
    try:
        from AccessControl.fieldaccess import for_model
        return set(for_model(emp_master, request)[0])
    except Exception:   # noqa: BLE001
        return set()


class ESSUserListView(APIView):
    def get(self, request, *args, **kwargs):
        ess_users = limit_by_branch(request, emp_master.objects.filter(is_ess=True), branch_path='emp_branch_id')  # v1.22.0 branch rights
        from zeo.paging import page_of, respond   # v1.106.17 ?page= / ?page_size= (1,500 employees took 50 s in one answer)
        rows, h = page_of(request, ess_users.order_by('id'))
        serializer = EmpSerializer(rows, many=True, context={'request': request})   # v1.107.2 the request: field access applies
        return respond(serializer.data, h, status.HTTP_200_OK)

class NotificationSettingsViewSet(BranchAccessMixin,viewsets.ModelViewSet):
    queryset = NotificationSettings.objects.all()
    serializer_class =  NotificationSettingsSerializer

class DocExpEmailTemplateViewset(viewsets.ModelViewSet):
    queryset = DocExpEmailTemplate.objects.all()
    serializer_class = DocExpEmailTemplateSerializer
    
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            'employee': [
                '{{ emp_first_name }}',
                '{{ emp_last_name }}',
                '{{ employee_name }}',
                '{{ emp_code }}',
                '{{ emp_branch_name }}',
                '{{ emp_department_name }}',
                '{{ emp_designation_name }}',
                '{{ document_type }}',
                '{{ expiry_date }}',
                '{{ is_active }}',
                '{{ document_number }}',
                '{{ doc_issued_date }}',
                '{{ doc_expiry_date }}',
                '{{ emp_date_of_birth }}',
            ]
        }
        return Response(placeholders)

class EmployeeBankDetailViewset(viewsets.ModelViewSet):
    queryset = EmployeeBankDetail.objects.all()
    serializer_class = EmpBankDetailsSerializer


class EmpBankBulkuploadViewSet(viewsets.ModelViewSet):
    queryset = EmployeeBankDetail.objects.all()
    serializer_class = EmpBankBulkuploadSerializer
    parser_classes = (MultiPartParser, FormParser)

    @action(detail=False, methods=['get'])
    def download_demo_excel(self, request):

        columns = [
            "Employee Code",
            "Bank Name",
            "Branch Name",
            "Account Number",
            "Bank Address",
            "Route Code",
            "IBAN/Account",
            "Active"
        ]

        df = pd.DataFrame(columns=columns)

        buffer = io.BytesIO()

        with pd.ExcelWriter(buffer, engine="xlsxwriter") as writer:
            df.to_excel(
                writer,
                index=False,
                sheet_name="Employee Bank Details"
            )

        buffer.seek(0)

        response = HttpResponse(
            buffer,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )

        response["Content-Disposition"] = (
            'attachment; filename="emp_bank_details_sheet.xlsx"'
        )

        return response

    @action(detail=False, methods=['get'])
    def download_demo_csv(self, request):

        columns = [
             "Employee Code",
             "Bank Name",
             "Branch Name",
             "Account Number",
             "Bank Address",
             "Route Code",
             "IBAN/Account",
             "Active"
        ]

        df = pd.DataFrame(columns=columns)

        buffer = io.StringIO()

        df.to_csv(buffer, index=False)

        response = HttpResponse(
            buffer.getvalue(),
            content_type="text/csv"
        )

        response["Content-Disposition"] = (
            'attachment; filename="emp_bank_details_sheet.csv"'
        )

        return response



    
    @action(
        detail=False,
        methods=['post'],
        parser_classes=[MultiPartParser, FormParser]
    )
    def bulk_upload(self, request):

        if 'file' not in request.FILES:
            return Response(
                {"error": "Please provide a file."},
                status=400
            )

        upload_file = request.FILES['file']
        filename = upload_file.name.lower()

        all_errors = {
            "sheet1_errors": []
        }

        try:

            dataset = Dataset()
            dataset.headers = []

            # ======================================================
            # XLS / XLSX
            # ======================================================

            if filename.endswith(('.xlsx', '.xls')):

                workbook = load_workbook(
                    upload_file,
                    data_only=True
                )

                # Use the first sheet for Bank Details
                if not workbook.sheetnames:
                    return Response(
                        {"error": "Bank Details sheet is missing"},
                        status=400
                    )

                sheet1 = workbook[workbook.sheetnames[0]]

                dataset.headers = [
                    cell.value
                    for cell in sheet1[1]
                ]

                for row in sheet1.iter_rows(min_row=2):
                    dataset.append([
                        cell.value
                        for cell in row
                    ])

            # ======================================================
            # CSV
            # ======================================================

            elif filename.endswith('.csv'):

                file_data = upload_file.read().decode("utf-8-sig")

                csv_reader = csv.DictReader(
                    io.StringIO(file_data)
                )

                headers = csv_reader.fieldnames

                dataset.headers = headers

                for row in csv_reader:

                    dataset.append([
                        row.get(column, '')
                        for column in headers
                    ])

            else:

                return Response(
                    {
                        "error": (
                            "Invalid file format. "
                            "Only .xlsx, .xls, .csv supported."
                        )
                    },
                    status=400
                )

            bank_resource = EmpBankDetailsResource()

            for row_idx, row in enumerate(
                dataset.dict,
                start=2
            ):

                try:

                    bank_resource.before_import_row(
                        row,
                        row_idx=row_idx
                    )

                except ValidationError as e:

                    if hasattr(e, 'messages'):

                        for error in e.messages:

                            all_errors["sheet1_errors"].append({
                                "row": row_idx,
                                "error": str(error)
                            })

                    else:

                        all_errors["sheet1_errors"].append({
                            "row": row_idx,
                            "error": str(e)
                        })

            if all_errors["sheet1_errors"]:

                return Response(
                    {
                        "errors": all_errors
                    },
                    status=400
                )
            with transaction.atomic():

                bank_result = bank_resource.import_data(
                    dataset,
                    dry_run=False,
                    raise_errors=True
                )

            return Response(
                {
                    "message": (
                        f"{bank_result.total_rows} "
                        f"Employee Bank Details records "
                        f"created successfully."
                    )
                }
            )

        except Exception as e:

            return Response(
                {
                    "error": str(e)
                },
                status=400
            )
class DocRequestTypeViewset(viewsets.ModelViewSet):
    queryset = DocRequestType.objects.all()
    serializer_class = DocRequestTypeSerializer

    def list(self, request, *args, **kwargs):   # v1.106.10 (ESS check): the standard types of a company that has none
        try:
            from SelfService.request_defaults import ensure_document_types
            ensure_document_types(request.user)
        except Exception:   # noqa: BLE001
            pass
        return super().list(request, *args, **kwargs)
    def perform_create(self, serializer):
        request_type = serializer.save()
        if DocumentApprovalWorkflow.objects.filter(request_type=request_type).exists():   # v1.88.0 (#203) its chain is made already
            return

        # v1.73.1 (ESS test B9) as for general request types: the reporting manager approves until HR sets up the workflow
        workflow =  DocumentApprovalWorkflow.objects.create(
            request_type=request_type,
            approval_type=__import__('ZeoAdmin.approval_defaults', fromlist=['x']).new_kind('Document requests')   # v1.88.0 (#203) "No approval" in a company with no approval by default
        )

        workflow.branch.set(request_type.branch.all())

        DocumentApprovalLevel.objects.create(
            workflow=workflow,
            level=1,
            role="Auto Level",
            approver=None
        )

class DocumentRequestViewset(viewsets.ModelViewSet):
    queryset = DocumentRequest.objects.all()
    serializer_class = DocRequestSerializer
    def perform_create(self, serializer):
        with transaction.atomic():

            employee = serializer.validated_data.get('employee')
            document_number = serializer.validated_data.get('document_number')

            # ✅ Employee validation
            if not employee:
                raise ValidationError("Employee is required.")
            if not serializer.validated_data.get('request_type'):   # v1.56.1: the auto-approval e-mail needs the type (500 before)
                raise ValidationError({'request_type': ['Choose the document type.']})

            # ✅ Branch fallback
            branch = employee.emp_branch_id or employee.work_location

            if not branch:
                raise ValidationError(
                    "Employee branch is missing in employee master."
                )

            # ✅ Get document numbering configuration
            try:
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch.id,
                    type='document_request'
                )

            except DocumentNumbering.DoesNotExist:
                raise NotFound(
                    f"No document numbering configuration found "
                    f"for branch {branch} and document request."
                )

            current_date = _zt_today()

            # ✅ Manual document number validation
            if document_number:

                if (
                    doc_config.start_date
                    and doc_config.end_date
                    and not (
                        doc_config.start_date
                        <= current_date
                        <= doc_config.end_date
                    )
                ):
                    raise ValidationError(
                        "Document number cannot be assigned "
                        "outside the valid date range."
                    )

            else:
                # ✅ Auto-generate document number
                document_number = doc_config.next_unused(DocumentRequest)   # v1.37.1: skips numbers already used

            # ✅ Save document request
            serializer.save(
                document_number=document_number,
                branch=branch,
                created_by=self.request.user
            )
class DocumentApprovalViewset(viewsets.ModelViewSet):
    queryset = DocumentApproval.objects.all()
    serializer_class = DocApprovalSerializer

    def get_queryset(self):
        user = self.request.user

        if not user.is_authenticated:
            return DocumentApproval.objects.none()

        qs = DocumentApproval.objects.select_related('document_request', 'document_request__employee', 'document_request__request_type',
                                                     'document_request__branch', 'approver', 'deligate_to').order_by('-id')   # v1.40.1
        if not user.is_superuser:
            qs = qs.filter(
                Q(approver=user) |
                Q(deligate_to=user, is_deligate=True)
            ).distinct()
        ids = _branch_ids_param(self.request)
        if ids and getattr(self, 'action', None) == 'list':   # v1.40.1: sidebar branch filter
            qs = qs.filter(document_request__employee__emp_branch_id__in=ids)
        return qs


    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()
        # if request.user != approval.approver:
        #     return Response({'error': 'You are not authorized to approve this request.'}, status=status.HTTP_403_FORBIDDEN)

        note = request.data.get('note')  # Get the note from the request
        approval.approve(note=note)
        return Response({'status': 'approved', 'note': note}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')  # Get the note from the request
        approval.reject(note=note)
        return Response({'status': 'rejected', 'note': note}, status=status.HTTP_200_OK)
    
    @action(detail=True, methods=["post"])
    def delegate(self, request, pk=None):
        approval = self.get_object()

        delegate_user_id = request.data.get("deligate_to")

        if not delegate_user_id:
            return Response(
                {"error": "Delegate user is required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        delegate_user = get_object_or_404(CustomUser, pk=delegate_user_id)

        if delegate_user == approval.approver:
            return Response(
                {"error": "You cannot delegate to yourself."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if approval.is_deligate:
            return Response(
                {"error": "This approval has already been delegated."},
                status=status.HTTP_400_BAD_REQUEST
            )

        approval.deligate_to = delegate_user
        approval.is_deligate = True
        approval.deligate_response = None
        approval.save()

        # v1.40.1: the e-mail is best effort and the delegation is answered even when the user has no e-mail address
        # (the success response sat inside "if delegate_user.email", so the request ended in a 500 and the screen
        # never showed the delegation; an SMTP failure broke it too)
        if delegate_user.email:

            subject = "Delegation Assigned"

            message = f"""
                Delegation Assigned

                Hello {delegate_user.get_username() or delegate_user.username},

                You have been assigned a new delegation request.

                REQUEST DETAILS
                _________________

                Document Number : {approval.document_request.document_number}
                Employee        : {approval.document_request.employee}
                Request Type    : {approval.document_request.request_type}
                Status          : {approval.document_request.status}

                Please review the request and send your response to the original approver.

                Thank You.
                """

            try:
                send_mail(
                    subject,
                    message,
                    None,
                    [delegate_user.email],
                    fail_silently=True,
                )
            except Exception as _e:   # v1.40.1
                logger.warning("Delegation e-mail not sent: %s", _e)
        created_notification = send_notification_email(
            user=delegate_user,
            employee=None,
            branch=None,
            title="Delegation Assigned",
            message=f"{approval.approver.username} has delegated request {approval.document_request.document_number} to you.",
            delegate_user=approval.approver,
            template_type="request_created",
            context={
                **get_employee_context(approval.document_request.employee),
                    "doc_number": approval.document_request.document_number,
                    "request_type": approval.document_request.request_type.type_name,
                },
                email_template_model=DocRequestEmailTemplate,
                notification_model=DocRequestNotification,
        )

        print("Notification Created:", created_notification)

        return Response(
            {
                "message": "Approval delegated successfully.",
                "approval_id": approval.id,
                "approver": approval.approver.username,
                "delegate_to": delegate_user.username,
                "status": approval.status,
            },
            status=status.HTTP_200_OK,
        )
    @action(detail=True, methods=["post"])
    def send_response(self, request, pk=None):
        approval = self.get_object()

        response_text = request.data.get("deligate_response")

        if not response_text:
            return Response({"error": "Response is required"}, status=400)

        approval.deligate_response = response_text
        approval.save()

        # ---------------- EMAIL ----------------
        if approval.approver and approval.approver.email:
            send_mail(
                subject="Delegation Response Received",
                message=response_text,
                from_email=None,
                recipient_list=[approval.approver.email],
                fail_silently=True,   # v1.62.1: best effort (item 203)
            )

        # ---------------- NOTIFICATION ----------------
        send_notification_email(
            user=approval.approver,
            employee=None,
            branch=None,
            title="Delegation Response Received",
            message=response_text,
            delegate_user=approval.deligate_to,
            template_type="request_created",
            context={
                    **get_employee_context(approval.document_request.employee),
                    "doc_number": approval.document_request.document_number,
                    "request_type": approval.document_request.request_type.type_name,
                },
                email_template_model=DocRequestEmailTemplate,
                notification_model=DocRequestNotification,
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })


class DocumentApprovalLevelViewset(viewsets.ModelViewSet):
    queryset =DocumentApprovalWorkflow.objects.all()
    serializer_class = DocumentApprovalWorkflowSerializer
class DocRequestEmailTemplateViewset(viewsets.ModelViewSet):
    queryset = DocRequestEmailTemplate.objects.all()
    serializer_class = DocRequestEmailTemplateSerializer
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            
            'employee': [
                '{{ doc_number }}',
                '{{ request_type }}',
                '{{ reason }}',
                '{{ recipient_name }}',
                '{{ emp_first_name }}',
                '{{ emp_last_name }}',
                '{{ employee_name }}',
                '{{ emp_code }}',
                '{{ emp_gender }}',
                '{{ emp_date_of_birth }}',
                '{{ emp_personal_email }}',
                '{{ emp_company_email }}',
                '{{ emp_branch_name }}',
                '{{ emp_department_name }}',
                '{{ emp_designation_name }}'
            ]
        }
        return Response(placeholders)
class DocRequestNotificationViewset(viewsets.ModelViewSet):
    queryset = DocRequestNotification.objects.all()
    serializer_class = DocRequestNotificationSerializer
    def get_queryset(self):
        user = self.request.user

        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): own notices unless asked (?all=1)
            return DocRequestNotification.objects.all().order_by('-created_at')

        # Normal user → show request notifications assigned directly to them
        qs = DocRequestNotification.objects.filter(
            Q(recipient_user=user) |
            Q(recipient_employee__users=user) & (Q(recipient_user__isnull=True) | Q(recipient_user=user))   # v1.73.1 (ESS test B19) the employee's own notifications – not the copies sent to his approvers (they name him too)
        ).order_by('-created_at')

        return qs
class EmployeeResignationViewset(viewsets.ModelViewSet):
    queryset = EmployeeResignation.objects.all()
    serializer_class = EmployeeResignationSerializer
    # permission_classes = [EmployeeResignationPermission]

    def perform_create(self, serializer):

        with transaction.atomic():

            employee = serializer.validated_data.get('employee')
            document_number = serializer.validated_data.get('document_number')

            # ✅ Employee validation
            if not employee:
                raise ValidationError("Employee is required.")

            # ✅ Branch fallback
            branch_id = employee.emp_branch_id or employee.work_location

            if not branch_id:
                raise ValidationError(
                    "Employee branch is missing in employee master."
                )

            # ✅ Get document numbering config
            try:
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch_id,
                    type='resignation_request'
                )

            except DocumentNumbering.DoesNotExist:

                raise NotFound(
                    f"No document numbering configuration found for branch "
                    f"{branch_id} and resignation request."
                )

            current_date = _zt_today()

            # ✅ Manual document number validation
            if document_number:

                if doc_config.start_date and doc_config.end_date:

                    if not (
                        doc_config.start_date <= current_date <= doc_config.end_date
                    ):

                        raise ValidationError(
                            "Document number cannot be assigned outside "
                            "the valid date range."
                        )

            else:
                # ✅ Auto-generate document number
                document_number = doc_config.next_unused(EmployeeResignation)   # v1.37.1: skips numbers already used

            serializer.save(document_number=document_number)

    @action(detail=False, methods=['get'], url_path='approved_resignations',permission_classes=[CanViewApprovedResignations])
    def list_approved_resignations(self, request):
        # Fetch all approved resignations
        approved_resignations = EmployeeResignation.objects.filter(status='Approved')

        # Serialize the employee details only
        data = []
        for resignation in approved_resignations:
            employee = resignation.employee
            data.append({
                'employee_id': employee.id,
                'employee_code': getattr(employee, 'emp_code', None),
                'employee_name': f"{getattr(employee, 'emp_first_name', '')} {getattr(employee, 'emp_last_name', '')}".strip(),
                'resignation_id': resignation.id,
                'resigned_on': resignation.resigned_on,
                'last_working_date': resignation.last_working_date,
                'status': resignation.status,
            })

        return Response(data, status=status.HTTP_200_OK)
    @action(detail=False, methods=['post'], url_path='create_eos_by_employee/(?P<employee_id>[^/.]+)',permission_classes=[CanCreateEOS])
    def create_eos_by_employee(self, request, employee_id=None):
        try:
            # Get the latest approved resignation for this employee
            resignation = EmployeeResignation.objects.filter(
                employee_id=employee_id,
                status='Approved'
            ).order_by('-id').first()

            if not resignation:
                return Response({'detail': 'No approved resignation found for this employee.'},
                                status=status.HTTP_400_BAD_REQUEST)

            # Check if EOS already exists
            if hasattr(resignation, 'eos'):
                return Response({'detail': 'EOS already exists for this resignation.'},
                                status=status.HTTP_400_BAD_REQUEST)

            with transaction.atomic():
                employee = resignation.employee
                start_date = employee.emp_joined_date
                end_date = resignation.last_working_date

                if not start_date or not end_date:
                    return Response({'detail': 'Invalid joining or last working date.'},
                                    status=status.HTTP_400_BAD_REQUEST)

                # Calculate service time
                total_days = (end_date - start_date).days
                years_of_service = total_days / 365.0

                eos = EndOfService.objects.create(
                    resignation=resignation,
                    date_of_joining=start_date,
                    date_of_resignation_termination=resignation.resigned_on,
                    last_working_date=end_date,
                    years_of_service=years_of_service,
                    total_service_days=total_days,
                )

                calculate_settlement(eos)  # Gratuity logic here

                return Response({'detail': 'EOS created successfully.'}, status=status.HTTP_201_CREATED)

        except Exception as e:
            return Response({'detail': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    
    @action(detail=False, methods=['get'], url_path='employees_with_eos')
    def employees_with_eos(self, request):
        eos_records = EndOfService.objects.select_related('resignation__employee')

        data = []
        for eos in eos_records:
            employee = eos.resignation.employee
            data.append({
                'employee_id': employee.id,
                'employee_code': getattr(employee, 'emp_code', None),
                'employee_name': f"{getattr(employee, 'emp_first_name', '')} {getattr(employee, 'emp_last_name', '')}".strip(),
                'resignation_id': eos.resignation.id,
                'eos_id': eos.id,
                'date_of_joining': eos.date_of_joining,
                'last_working_date': eos.last_working_date,
                'years_of_service': eos.years_of_service,
                'total_service_days': eos.total_service_days,
            })

        return Response(data, status=status.HTTP_200_OK)
class ResignationApprovalLevelViewset(viewsets.ModelViewSet):
    queryset = ResignationApprovalWorkflow.objects.all()
    serializer_class = ResignationApprovalWorkflowSerializer

class ResignationApprovalViewset(viewsets.ModelViewSet):
    queryset = ResignationApproval.objects.all()
    serializer_class = ResignationApprovalSerializer

    def get_queryset(self):
        user = self.request.user

        if not user.is_authenticated:
            return ResignationApproval.objects.none()

        if user.is_superuser:
            return ResignationApproval.objects.all()

        return ResignationApproval.objects.filter(
        Q(approver=user) |
        Q(deligate_to=user, is_deligate=True)
    ).distinct()

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()
        # if request.user != approval.approver:
        #     return Response({'error': 'You are not authorized to approve this request.'}, status=status.HTTP_403_FORBIDDEN)

        note = request.data.get('note')  # Get the note from the request
        approval.approve(note=note)
        return Response({'status': 'approved', 'note': note}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')  # Get the note from the request
        approval.reject(note=note)
        return Response({'status': 'rejected', 'note': note}, status=status.HTTP_200_OK)
    
    @action(detail=True, methods=["post"])
    def delegate(self, request, pk=None):
        approval = self.get_object()

        delegate_user_id = request.data.get("deligate_to")

        if not delegate_user_id:
            return Response(
                {"error": "Delegate user is required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        delegate_user = get_object_or_404(CustomUser, pk=delegate_user_id)

        if delegate_user == approval.approver:
            return Response(
                {"error": "You cannot delegate to yourself."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if approval.is_deligate:
            return Response(
                {"error": "This approval has already been delegated."},
                status=status.HTTP_400_BAD_REQUEST
            )

        approval.deligate_to = delegate_user
        approval.is_deligate = True
        approval.deligate_response = None
        approval.save()

        # v1.40.1: the e-mail is best effort and the delegation is answered even when the user has no e-mail address
        # (the success response sat inside "if delegate_user.email", so the request ended in a 500 and the screen
        # never showed the delegation; an SMTP failure broke it too)
        if delegate_user.email:

            subject = "Delegation Assigned"

            message = f"""
                Delegation Assigned

                Hello {delegate_user.get_username() or delegate_user.username},

                You have been assigned a new delegation request.

                REQUEST DETAILS
                _________________

                Document Number : {approval.resignation_request.document_number}
                Employee        : {approval.resignation_request.employee}
                Request Type    : {approval.resignation_request.termination_type}
                Status          : {approval.resignation_request.status}

                Please review the request and send your response to the original approver.

                Thank You.
                """

            try:
                send_mail(
                    subject,
                    message,
                    None,
                    [delegate_user.email],
                    fail_silently=True,
                )
            except Exception as _e:   # v1.40.1
                logger.warning("Delegation e-mail not sent: %s", _e)
        created_notification = send_notification_email(
            user=delegate_user,
            employee=None,
            branch=None,
            title="Delegation Assigned",
            message=f"{approval.approver.username} has delegated request {approval.resignation_request.document_number} to you.",
            delegate_user=approval.approver,
            template_type="resignation_created",  # v1.106.9 (M4): a type the template screen offers
            context={
                **get_employee_context(approval.resignation_request.employee),
                    "doc_number": approval.resignation_request.document_number,
                    "request_type": approval.resignation_request.termination_type,
                },
                email_template_model=ResignationEmailTemplate,
                notification_model=ResignationRequestNotification
        )

        print("Notification Created:", created_notification)

        return Response(
            {
                "message": "Approval delegated successfully.",
                "approval_id": approval.id,
                "approver": approval.approver.username,
                "delegate_to": delegate_user.username,
                "status": approval.status,
            },
            status=status.HTTP_200_OK,
        )
    @action(detail=True, methods=["post"])
    def send_response(self, request, pk=None):
        approval = self.get_object()

        response_text = request.data.get("deligate_response")

        if not response_text:
            return Response({"error": "Response is required"}, status=400)

        approval.deligate_response = response_text
        approval.save()

        # ---------------- EMAIL ----------------
        if approval.approver and approval.approver.email:
            send_mail(
                subject="Delegation Response Received",
                message=response_text,
                from_email=None,
                recipient_list=[approval.approver.email],
                fail_silently=True,   # v1.62.1: best effort (item 203)
            )

        # ---------------- NOTIFICATION ----------------
        send_notification_email(
            user=approval.approver,
            employee=None,
            branch=None,
            title="Delegation Response Received",
            message=response_text,
            delegate_user=approval.deligate_to,
            template_type="resignation_created",  # v1.106.9 (M4): a type the template screen offers
            context={
                 **get_employee_context(approval.resignation_request.employee),
                    "doc_number": approval.resignation_request.document_number,
                    "request_type": approval.resignation_request.termination_type,
                },
                email_template_model=ResignationEmailTemplate,
                notification_model=ResignationRequestNotification
                )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })


class ResignationEmailTemplateViewset(viewsets.ModelViewSet):
    queryset = ResignationEmailTemplate.objects.all()
    serializer_class = ResignationTemplateSerializer
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            
            'employee': [
                '{{ emp_first_name }}',
                '{{ emp_last_name }}',
                '{{ employee_name }}',
                '{{ emp_code }}',
                '{{ emp_branch_name }}',
                '{{ emp_department_name }}',
                '{{ emp_designation_name }}',
                '{{document_date}}',
                '{{resigned_on}}',
                '{{notice_period}}',
                '{{last_working_date}}',
                '{{location}}',
                '{{termination_type}}',
                '{{reason_for_leaving}}',
                '{{status}}',
            ]
        }
        return Response(placeholders)
    # Custom action to fetch the available From and To addresses
    @action(detail=False, methods=['get'], url_path='from-to-addresses')
    def from_to_list(self, request):
        # v1.107.2 (security test): only for logins who may see the template screen; employees of their branches (template_recipients)
        from AccessControl.access import template_recipients
        to_list = template_recipients(request, self)
        if to_list is None:
            from Translations.i18n import tr as _tr
            return Response({'detail': _tr('You do not have permission to see the e-mail addresses of the employees.')}, status=403)
        from_addresses = EmailConfiguration.objects.filter(is_active=True).values_list('email_host_user', flat=True)
        return Response({
            'from_addresses': from_addresses,
            'to_addresses': to_list
        })
class ResignationRequestNotificationViewset(viewsets.ModelViewSet):
    queryset = ResignationRequestNotification.objects.all()
    serializer_class = ResignationRequestNotificationSerializer
    def get_queryset(self):
        user = self.request.user

        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): own notices unless asked (?all=1)
            return ResignationRequestNotification.objects.all().order_by('-created_at')

        # Normal user → show request notifications assigned directly to them
        qs = ResignationRequestNotification.objects.filter(
            Q(recipient_user=user) |
            Q(recipient_employee__users=user) & (Q(recipient_user__isnull=True) | Q(recipient_user=user))   # v1.73.1 (ESS test B19) the employee's own notifications – not the copies sent to his approvers (they name him too)
        ).order_by('-created_at')

        return qs
    

from rest_framework.response import Response
from django.http import FileResponse
from io import BytesIO
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from django.shortcuts import get_object_or_404
from decimal import Decimal
class EndOfServiceViewset(viewsets.ModelViewSet):
    queryset = EndOfService.objects.all()
    serializer_class = EndOfServiceSerializer
    @action(detail=False, methods=['get'], url_path='employee/(?P<employee_id>[^/.]+)')
    def get_by_employee(self, request, employee_id=None):
        try:
            eos = self.filter_queryset(self.get_queryset()).get(resignation__employee_id=employee_id)  # v1.13.0: scoped
            serializer = self.get_serializer(eos)
            return Response(serializer.data)
        except EndOfService.DoesNotExist:
            return Response({"detail": "End of service not found for this employee."}, status=status.HTTP_404_NOT_FOUND)
    def _eos_or_404(self, pk):
        """v1.28.1: the End of service screen sends the EMPLOYEE id to /end-of-service/<id>/ and /final-settlement-data/;
        the record is found by its own id first and then by the employee, with a message that says what is missing."""
        qs = self.filter_queryset(self.get_queryset())
        eos = (qs.filter(pk=pk).first() or qs.filter(resignation__employee_id=pk).order_by('-id').first()) if str(pk).isdigit() else None   # v1.106.9 (sweep) not a number: not found (was a server error)
        if eos is None:
            from rest_framework.exceptions import NotFound
            raise NotFound(tr('No end of service record for this employee yet. Approve the resignation and create the end of service record first (Exit › End of service).'))
        return eos

    def retrieve(self, request, *args, **kwargs):
        return Response(self.get_serializer(self._eos_or_404(kwargs.get('pk'))).data)

    @action(detail=True, methods=['get'], url_path='final-settlement-data')
    def final_settlement_data(self, request, pk=None):
        eos = self._eos_or_404(pk)
        resignation = eos.resignation
        employee = resignation.employee

        # Get latest approved payslip
        payslip = employee.payslips.filter(status='Approved').order_by('-created_at').first()

        if not payslip:
            return Response({"detail": tr('The final settlement needs an approved payslip of {0}: run and approve the last month\'s payroll first (Payroll › Payslip approvals).', employee.emp_code)}, status=status.HTTP_404_NOT_FOUND)

        # Payslip component details
        components = payslip.components.all()
        deductions = []
        additions = []
        total_deductions = 0
        total_additions = 0

        for comp in components:
            item = {
                "component_name": comp.component.name,
                "amount": float(comp.amount)
            }
            if comp.component.component_type == 'deduction':
                deductions.append(item)
                total_deductions += float(comp.amount)
            elif comp.component.component_type == 'addition':
                additions.append(item)
                total_additions += float(comp.amount)

        # Include EOS specific amounts as additions
        if eos.gratuity_amount:
            additions.append({"component_name": "Gratuity", "amount": float(eos.gratuity_amount)})
            total_additions += float(eos.gratuity_amount)
        if eos.notice_pay:
            additions.append({"component_name": "Notice Pay", "amount": float(eos.notice_pay)})
            total_additions += float(eos.notice_pay)
        if eos.final_month_salary:
            additions.append({"component_name": "Final Month Salary", "amount": float(eos.final_month_salary)})
            total_additions += float(eos.final_month_salary)
        if eos.air_ticket:
            additions.append({"component_name": "Air Ticket", "amount": float(eos.air_ticket)})
            total_additions += float(eos.air_ticket)

        net_amount = total_additions - total_deductions

        # Construct response
        data = {
            "employee": {
                "code": employee.emp_code,
                "name": f"{employee.emp_first_name} {employee.emp_last_name}",
                "designation": str(employee.emp_desgntn_id),
                "department": str(employee.emp_dept_id),
            },
            "gratuity_entitlement": {
                "date_of_joining": eos.date_of_joining,
                "work_status": "Resigned",
                "date_of_resignation_termination": eos.date_of_resignation_termination,
                "notice_period_days": eos.notice_period_days,
                "last_working_date": eos.last_working_date,
                "total_service_days": eos.total_service_days,
                "leave_days_without_pay": eos.leave_days_without_pay,
                "net_days_worked": eos.net_number_of_days_worked,
                "basic_salary": float(eos.last_month_salary or 0),   # v1.15.1: was the gross pay of the last payslip
                "gross_salary": float(payslip.gross_salary or 0),
                "gratuity_days": eos.gratuity_days,
                "last_month_salary": eos.last_month_salary,
            },
            "payslip_summary": {
                "deductions": deductions,
                "additions": additions,
                "total_deductions": total_deductions,
                "total_additions": total_additions,
                "net_amount": net_amount
            },
            "status": eos.status,
            "processed_date": eos.processed_date,
        }

        return Response(data)
class EscalationRuleViewSet(viewsets.ModelViewSet):
    """
    API for managing escalation settings on each approval level.
    """
    serializer_class = EscalationRuleSerializer
    queryset = ApprovalLevel.objects.all().order_by('workflow__request_type', 'level')

    def get_queryset(self):
        queryset = super().get_queryset()
        request_type_id = self.request.query_params.get('request_type')
        branch_id = self.request.query_params.get('branch')

        if request_type_id:
            queryset = queryset.filter(request_type_id=request_type_id)
        if branch_id and str(branch_id).isdigit():
            # v1.106.16 (security test): the rule has no branch of its own – "?branch=" answered 500 on every call; the branch is the workflow's
            queryset = queryset.filter(workflow__branch__id=branch_id)

        return queryset.distinct()

    def update(self, request, *args, **kwargs):
        """
        Update only escalation fields for a level.
        """
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        return Response({
            "message": "Escalation rule updated successfully",
            "data": serializer.data
        }, status=status.HTTP_200_OK)
    @action(detail=True, methods=['post'])
    def reset(self, request, pk=None):
        instance = self.get_object()
        instance.escalate_to = None
        instance.escalate_after_days = 0
        instance.escalate_after_hours = 0
        instance.escalate_after_minutes = 0
        instance.save()
        return Response({"message": "Escalation rule reset successfully"}, status=200)

class EmployeeByUserViewSet(EmpViewSet):
    serializer_class = EmpSerializer
    def get_queryset(self):
        return emp_master.objects.filter(users=self.request.user, is_ess=False)

class ResignationRequestNotificationViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ResignationRequestNotification.objects.all()
    serializer_class = ResignationRequestNotificationSerializer   
    def get_queryset(self):
        user = self.request.user

        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return ResignationRequestNotification.objects.all().order_by('-created_at')

        # Normal user → show request notifications assigned directly to them
        qs = ResignationRequestNotification.objects.filter(
            Q(recipient_user=user) |
            Q(recipient_employee__users=user) & (Q(recipient_user__isnull=True) | Q(recipient_user=user))   # v1.73.1 (ESS test B19) the employee's own notifications – not the copies sent to his approvers (they name him too)
        ).order_by('-created_at')

        return qs