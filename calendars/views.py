from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from zeo.report_files import report_file, report_rel  # v1.7.0: report files per company and report
from django.shortcuts import render
from .models import( weekend_calendar,assign_weekend,holiday,holiday_calendar,assign_holiday,WeekendDetail,leave_type,leave_entitlement,applicablity_critirea,emp_leave_balance,leave_accrual_transaction,leave_reset_transaction,employee_leave_request,Attendance,Shift,
                     EmployeeMachineMapping,LeaveReport,LeaveApprovalLevels,LeaveApproval,LvEmailTemplate,LvApprovalNotify,LvCommonWorkflow,LvRejectionReason,LeaveApprovalReport,
                     AttendanceReport,lvBalanceReport,EmployeeYearlyCalendar,CompensatoryLeaveRequest,CompensatoryLeaveTransaction,CompensatoryLeaveBalance,ShiftPattern,EmployeeShiftSchedule,ShiftOverride,LeaveResetPolicy,LeaveCarryForwardTransaction,
                     LeaveEncashmentTransaction,EmployeeRejoining,EmployeeOvertime,MonthlyAttendanceSummary,AttendanceRecheck,OvertimePolicy,OvertimeRule,AttendanceLog,AttendancePolicy,LeavePayRule,
                     LatinEarlyoutEmailTemplate,LateinEarlyRequestNotification,LateinEarlyoutRequest,LateinEarlyoutApprovalLevel,LateinEarlyoutApproval,LVApprovalWorkflow,LatinEarlyApprovalWorkflow,AttendanceCalendar,CompensatoryLeaveAllocation,
                     AttendanceValidationPolicy,LateComingPolicy,EarlyExitPolicy,EmpAttendancePolicy,AttendancePolicyAssignment
                     )
from . serializer import (WeekendCalendarSerailizer,WeekendAssignSerializer,HolidayAssignSerializer,HolidayCalandarSerializer,HolidaySerializer,WeekendDetailSerializer,LeaveTypeSerializer,LeaveEntitlementSerializer,ApplicableSerializer,EmployeeLeaveBalanceSerializer,AccrualSerializer,ResetSerializer,LeaveRequestSerializer,
                         AttendanceSerializer,ShiftSerializer,ImportAttendanceSerializer,EmployeeMappingSerializer,LeaveReportSerializer,LvApprovalLevelSerializer,EmployeeYearlyCalendarSerializer,
                         LvApprovalSerializer,LvEmailTemplateSerializer,LvApprovalNotifySerializer,LvCommonWorkflowSerializer,LvRejectionReasonSerializer,LvApprovalReportSerializer,AttendanceReportSerializer,lvBalanceReportSerializer,
                         CompensatoryLeaveRequestSerializer,CompensatoryLeaveTransactionSerializer,CompensatoryLeaveBalanceSerializer,ShiftOverrideSerializer,ShiftPatternSerializer,EmployeeShiftScheduleSerializer,LeaveResetPolicySerializer,LeaveCarryForwardTransactionSerializer,
                         LeaveEncashmentTransactionSerializer,EmpOpeningsBlkupldSerializer,EmployeeRejoiningSerializer,EmployeeOvertimeSerializer,MonthlyAttendanceSummarySerializer,LVEscalationRuleSerializer,AttendanceRecheckSerializer,OvertimePolicySerializer,OvertimeRuleSerializer,
                         AttendanceLogSerializer,AttendancePolicySerializer,LeavePayRuleSerializer,
                         LatinEarlyoutEmailTemplateSerializer,LateinEarlyRequestNotificationSerializer,LateinEarlyoutRequestSerializer,LateinEarlyoutApprovalLevelSerializer, LateinEarlyoutApprovalSerializer,LVApprovalWorkflowSerializer,LatinEarlyApprovalWorkflowSerializer,AttendanceCalendarSerializer,CompensatoryLeaveAllocationSerializer,
                         AttendanceValidationPolicySerializer,LateComingPolicySerializer,EarlyExitPolicySerializer,EmpAttendancePolicySerializer,AttendancePolicyAssignmentSerializer,EmpBulkuploadOvertimeSerializer
                         )
from . import face_utils
from rest_framework import viewsets,filters,status
from rest_framework.response import Response
from rest_framework.decorators import action

from EmpManagement.models import emp_master
from .permissions import ModelCodePermission  # v1.12.0
from .permissions import( WeekendCalendarPermission, WeekendDetailPermission, AssignWeekendPermission, HolidayPermission, HolidayCalendarPermission, AssignHolidayPermission,LeaveTypePermission,LeaveEntitlementPermission,EmpLeaveBalancePermission,ApplicabilityCriteriaPermission,EmployeeLeaveRequestPermission,LvEmailTemplatePermission,
                            LvCommonWorkflowPermission,LvRejectionReasonPermission,LeaveApprovalLevelsPermission,EmployeeMachineMappingPermission,ShiftPermission,ShiftPatternPermission,AttendancePermission,CompensatoryLeaveRequestPermission,CompensatoryLeaveTransactionPermission,CompensatoryLeaveBalancePermission,CompensatoryLeaveRequestPermission,
                            LeaveReportPermission,LeaveApprovalReportPermission,AttendanceReportPermission,LvBalanceReportPermission,LeaveAccrualTransactionPermission,LeaveResetTransactionPermission,ShiftOverridePermission,WeekPatternAssignmentPermission,EmployeeShiftSchedulePermission,EmployeeYearlyCalendarPermission,
                        )
from rest_framework.parsers import MultiPartParser, FormParser
from EmpManagement.models import emp_master
from .resource import AttendanceResource,EmployeeOpenBalanceResource,MonthlyAttendanceResource,EmployeeOvertimeResource
from django.http import HttpResponse,JsonResponse
from tablib import Dataset
from django.core.exceptions import ValidationError
from rest_framework.views import APIView
from rest_framework.decorators import action
from django.utils import timezone
from django.shortcuts import get_object_or_404
from EmpManagement .models import EmailConfiguration
from django.utils.timezone import localtime,now
from django.conf import settings
import os,json
from datetime import date
from collections import defaultdict
from django.core.cache import cache
import redis
from rest_framework import viewsets,filters, status
from django.views.decorators.csrf import csrf_exempt
from datetime import datetime, timedelta
from django.db.models import Field
from django.db import transaction
from django.db.models import Q
from OrganisationManager.models import DocumentNumbering,BranchGeoFence
from OrganisationManager.serializer import DocumentNumberingSerializer
from rest_framework.exceptions import NotFound
from import_export.formats.base_formats import XLSX,CSV
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from datetime import date
from dateutil.relativedelta import relativedelta
from .utils import get_attendance_summary,get_employee_attendance_validation_policy
from .serializer import AttendanceSummarySerializer
from EmpManagement.models import emp_master
import calendar
from django.utils.dateparse import parse_date
from EmpManagement.utils import send_notification_email, get_employee_context
from UserManagement.models import CustomUser
from django.core.mail import EmailMessage,send_mail
import math
import io
import csv
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
from Core .mixins import BranchAccessMixin
from .utils import validate_employee_geofence,apply_check_in_policy,apply_check_out_policy
from decimal import Decimal

from django.db import transaction
from django.core.exceptions import ValidationError

from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response

# from tablib.formats import XLSX, CSV

from .models import emp_leave_balance, leave_type
from EmpManagement.models import emp_master
from AccessControl.access import limit_by_branch, check_branch, allowed_branches, BranchReportMixin  # v1.22.0 branch rights

from .utils import get_or_create_applicable_leave_balance

# Create your views here.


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

class WeekendDetailsViewset(viewsets.ModelViewSet):
    queryset = WeekendDetail.objects.all()
    serializer_class = WeekendDetailSerializer
    permission_classes = [WeekendCalendarPermission]

class WeekendViewset(viewsets.ModelViewSet):
    queryset = weekend_calendar.objects.all()
    serializer_class = WeekendCalendarSerailizer
    permission_classes = [WeekendDetailPermission]

    @action(detail=True, methods=['get'])
    def details(self, request, pk=None):
        weekend_calendar = self.get_object()
        serializer = self.get_serializer(weekend_calendar)
        return Response(serializer.data)
    # @action(detail=False, methods=['post'])
    # @action(detail=False, methods=['post'])
    # def set_monthly_weekends(self, request):
    #     data = request.data
    #     calendar_code = data.get('calendar_code')
    #     year = data.get('year')
    #     weekday = data.get('weekday')
    #     day_type = data.get('day_type')
    #     week_of_month = data.get('week_of_month')

    #     weekend_calendar, created = weekend_calendar.objects.get_or_create(calendar_code=calendar_code, year=year)
    #     for month in range(1, 13):
    #         for week in range(1, 6):  # Assuming up to 5 weeks in a month
    #             if week == week_of_month:
    #                 WeekendDetail.objects.create(
    #                     weekend_calendar=weekend_calendar,
    #                     weekday=weekday,
    #                     day_type=day_type,
    #                     week_of_month=week
    #                 )
        
    #     serializer = self.get_serializer(weekend_calendar)
    #     return Response(serializer.data)


class AssignWeekendViewset(viewsets.ModelViewSet):
    queryset = assign_weekend.objects.all()
    serializer_class = WeekendAssignSerializer
    permission_classes = [AssignWeekendPermission]
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return Response(serializer.data)

class HolidayViewset(viewsets.ModelViewSet):
    queryset = holiday.objects.all().order_by('start_date', 'id')   # v1.15.1: holidays by date
    serializer_class = HolidaySerializer
    permission_classes = [HolidayPermission]

class HolidayCalendarViewset(viewsets.ModelViewSet):
    queryset = holiday_calendar.objects.all().order_by('-year', 'id')
    serializer_class = HolidayCalandarSerializer
    permission_classes = [HolidayCalendarPermission]

    def get_queryset(self):   # v1.67.8 (fixes) item 1: ?active=1 – only the active calendars (pickers)
        qs = super().get_queryset()
        if self.request.query_params.get('active') in ('1', 'true'):
            from calendars.holiday_active import inactive_ids
            qs = qs.exclude(pk__in=inactive_ids())
        return qs

    def perform_destroy(self, instance):   # v1.67.8 (fixes) item 1: the inactive store forgets a deleted calendar
        pk = instance.pk
        super().perform_destroy(instance)
        from calendars.holiday_active import forget
        forget(pk)

class HolidayAssignViewset(viewsets.ModelViewSet):
    queryset = assign_holiday.objects.all()
    serializer_class = HolidayAssignSerializer
    permission_classes = [AssignHolidayPermission]

#leave
# Create your views here.

class LeaveTypeviewset(BranchAccessMixin,viewsets.ModelViewSet):
    queryset = leave_type.objects.all()
    serializer_class = LeaveTypeSerializer
    permission_classes = [LeaveTypePermission] 

    def get_permissions(self):
        # v1.107.10 (manual QA on 1.107.9): a manager opening Leave planner got 403 on the leave types and the planner had no
        # types to filter by. Reading the list needs only a sign-in in the company; adding, changing and deleting keep their right.
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            from rest_framework.permissions import IsAuthenticated
            return [IsAuthenticated()]
        return super().get_permissions()

    def get_queryset(self):
        # v1.10.0: a leave type without a branch is for every branch (the UAE setup adds them like that)
        qs = super().get_queryset()
        if not self.request.user.is_authenticated:
            return qs
        ids = set(qs.values_list('id', flat=True)) | set(leave_type.objects.filter(branch__isnull=True).values_list('id', flat=True))
        return leave_type.objects.filter(id__in=ids).order_by('id')

class LvEmailTemplateviewset(viewsets.ModelViewSet):
    queryset = LvEmailTemplate.objects.all()
    serializer_class = LvEmailTemplateSerializer
    permission_classes = [LvEmailTemplatePermission] 
    
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            
            'employee': [
                '{{ document_number }}',
                '{{ leave_type }}',
                '{{ reason }}',
                '{{ start_date }}',
                '{{ end_date }}',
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

class LvApprovalNotifyviewset(viewsets.ModelViewSet):
    queryset = LvApprovalNotify.objects.all()
    serializer_class = LvApprovalNotifySerializer
    def get_queryset(self):
        user = self.request.user

        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return LvApprovalNotify.objects.select_related('recipient_user', 'recipient_employee').order_by('-created_at')

        # Normal user → show request notifications assigned directly to them
        # v1.107.10 (QA 10/16 repeat): with the user and the employee of each notice in the same query – two queries a notice (152 on
        # every app start of an administrator with 75 notices)
        qs = LvApprovalNotify.objects.select_related('recipient_user', 'recipient_employee').filter(
            Q(recipient_user=user) |
            Q(recipient_employee__users=user) & (Q(recipient_user__isnull=True) | Q(recipient_user=user))   # v1.73.1 (ESS test B19) the employee's own notifications – not the copies sent to his approvers (they name him too)
        ).order_by('-created_at')

        return qs
class LeaveEntitlementviewset(viewsets.ModelViewSet):
    queryset = leave_entitlement.objects.all()
    serializer_class = LeaveEntitlementSerializer
    permission_classes = [LeaveEntitlementPermission]
    def perform_create(self, serializer):
        instance = serializer.save()
        self.process_accrual(instance)

    def perform_update(self, serializer):
        instance = serializer.save()
        self.process_accrual(instance)

    def process_accrual(self, instance):
        if instance.accrual and instance.accrual_month == timezone.now().strftime('%b') and instance.accrual_day == '1st':
            employees = emp_leave_balance.objects.filter(leave_type=instance.leave_type)
            for emp_balance in employees:
                leave_accrual_transaction.objects.create(
                    employee=emp_balance.employee,
                    leave_type=instance.leave_type,
                    accrual_date=_zt_today(),
                    amount=instance.accrual_rate
                )
                emp_balance.balance += instance.accrual_rate
                emp_balance.save()
class LeavePayRuleViewset(viewsets.ModelViewSet):
    queryset = LeavePayRule.objects.all()
    serializer_class = LeavePayRuleSerializer
class LeaveResetPolicyviewset(viewsets.ModelViewSet):
    queryset = LeaveResetPolicy.objects.all()
    serializer_class = LeaveResetPolicySerializer

class LeaveCarryForwardTransactionviewset(viewsets.ModelViewSet):
    queryset = LeaveCarryForwardTransaction.objects.all()
    serializer_class = LeaveCarryForwardTransactionSerializer

class LeaveEncashmentTransactionviewset(viewsets.ModelViewSet):
    queryset = LeaveEncashmentTransaction.objects.all()
    serializer_class = LeaveEncashmentTransactionSerializer

class Applicableviewset(viewsets.ModelViewSet):
    queryset = applicablity_critirea.objects.all()
    serializer_class = ApplicableSerializer
    # permission_classes = [ApplicabilityCriteriaPermission] 



class leave_balance_viewset(viewsets.ModelViewSet):
    # v1.26.0: employee and leave type in the same query (≈2 extra queries per row: 1,315 rows took ~10 s), active employees,
    # ordered by employee code
    queryset = emp_leave_balance.objects.select_related('employee', 'leave_type').filter(employee__is_active=True).order_by('employee__emp_code', 'leave_type__name')
    serializer_class = EmployeeLeaveBalanceSerializer

    def get_queryset(self):
        # v1.67.5 (bugs) L2 / L5: the list shows each leave type once per employee – an empty row on another branch's copy of a
        # type of the employee's branch, or on a type for the other gender (maternity for a man), is left out
        qs = super().get_queryset()
        if self.request.method != 'GET' or getattr(self, 'action', None) != 'list' or str(self.request.query_params.get('all', '')) == '1':
            return qs
        from .utils import BalanceView
        bv = BalanceView()
        hide = [r['id'] for r in qs.values('id', 'employee__emp_branch_id', 'employee__emp_gender', 'leave_type_id', 'balance')
                if bv.hidden(r['employee__emp_branch_id'], r['employee__emp_gender'], r['leave_type_id'], r['balance'])]
        return qs.exclude(id__in=hide) if hide else qs

    def perform_destroy(self, instance):
        # v1.62.10 (item 170): deleting a balance row is a balance change – the days still on the leave ledger are taken off
        # with a ledger line first (engine.post), so the ledger and the balance (a new row starts at 0) stay equal
        from django.db.models import Sum
        from LeavePolicy import engine
        Ledger = engine._models()[3]
        with transaction.atomic():
            left = round(float(Ledger.objects.filter(employee_id=instance.employee_id, leave_type_id=instance.leave_type_id).aggregate(s=Sum('days'))['s'] or 0), 2)
            if abs(left) >= 0.005:
                engine.post(instance.employee_id, instance.leave_type_id, _zt_today(), 'adjustment', -left,
                            note='Balance row deleted', user_id=getattr(self.request.user, 'pk', None))
            instance.delete()
    # permission_classes = [EmpLeaveBalancePermission] 

class Acrualviewset(viewsets.ModelViewSet):
    queryset = leave_accrual_transaction.objects.all()
    serializer_class = AccrualSerializer
    permission_classes = [LeaveAccrualTransactionPermission] 

class Resetviewset(viewsets.ModelViewSet):
    queryset = leave_reset_transaction.objects.all()
    serializer_class = ResetSerializer
    permission_classes = [LeaveResetTransactionPermission] 

# class Enchashviewset(viewsets.ModelViewSet):
#     queryset = leave_encashment.objects.all()
#     serializer_class = EnchashSerializer


class LeaveRequestviewset(viewsets.ModelViewSet):
    queryset = employee_leave_request.objects.all()
    serializer_class = LeaveRequestSerializer
    permission_classes = [EmployeeLeaveRequestPermission]

    def destroy(self, request, *args, **kwargs):
        # v1.107.2 (QA 4/16) an approved leave was deleted (204) and its days stayed: the unpaid days in the attendance calendar
        # (payroll still deducted them) and the days taken from the balance. An approved leave is cancelled – that gives both back.
        obj = self.get_object()
        if (obj.status or '').lower() == 'approved':
            from Translations.i18n import tr as _tr
            return Response({'detail': _tr('An approved leave is not deleted – cancel it: the days go back to the balance and to payroll.')},
                            status=status.HTTP_400_BAD_REQUEST)
        return super().destroy(request, *args, **kwargs)
    def get_serializer_context(self):   # v1.106.17 (QA 10/16) ?lite=1 – the list without the approvers' conflict notes
        ctx = super().get_serializer_context()
        if self.action == 'list' and str(self.request.query_params.get('lite', '')).lower() in ('1', 'true'):
            ctx['conflicts'] = False
        return ctx

    def get_queryset(self):
        # Filter queryset based on user access
        if self.request.user.is_ess or getattr(self.request, '_lv_own_only', False):   # v1.67.22: own requests of a back-office employee too
            # Return only requests related to the ESS user's employee record (v1.13.0: through the login link –
            # the username is not always the employee code, which made edit / delete answer 404) and their team's
            user = self.request.user
            # v1.106.9 (rights test): the username → employee code match only for a login with no employee linked, and only
            # to an employee that has no login of its own (before, a username equal to a colleague's code showed their leave)
            mine = Q(employee__users=user)
            if not self.queryset.model.employee.field.related_model.objects.filter(users=user).exists():
                mine |= Q(employee__emp_code=user.username, employee__users__isnull=True)
            return self.queryset.filter(mine | Q(employee__emp_reporting_manager=user)).distinct()
        # v1.106.13 the employee of each row in the same query (one query per row before – 26 of 242 for 21 requests)
        return super().get_queryset().select_related('employee', 'leave_type')  # Non-ESS users can access as per their permissions
    @action(detail=False, methods=['get'], url_path='approved-leaves')
    def approved_leaves(self, request):
        # v1.13.0: scoped like the list (own / team for employees, own branches for HR) – was company-wide
        approved_queryset = self.filter_queryset(self.get_queryset()).filter(status='approved')
        serializer = self.get_serializer(approved_queryset, many=True)
        return Response(serializer.data)
    def perform_create(self, serializer):
        if getattr(self.request, '_lv_own_only', False):   # v1.67.22: without the HR right only for oneself
            _emp = serializer.validated_data.get('employee')
            if _emp is None or getattr(_emp, 'users_id', None) != self.request.user.pk:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied('You can only ask for your own leave.')
        with transaction.atomic():
            employee = serializer.validated_data.get('employee')
            branch_id = employee.emp_branch_id.id  # Ensure this field exists
            leave_type = serializer.validated_data['leave_type']

            try:
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch_id,
                    type='leave_request',
                )
            except DocumentNumbering.DoesNotExist:
                raise NotFound(f"No document numbering configuration found for branch {branch_id} and leave type {leave_type}.")

            # Check if the user entered a document number manually
            document_number = serializer.validated_data.get('document_number')

            if document_number:
                # Validate the entered document number falls within the allowed date range
                current_date = _zt_today()
                if doc_config.start_date and doc_config.end_date:
                    if not (doc_config.start_date <= current_date <= doc_config.end_date):
                        raise ValidationError("The document number cannot be assigned outside the valid date range.")
            else:
                # Generate the document number automatically
                document_number = doc_config.next_unused(employee_leave_request)   # v1.37.1: skips numbers already used
                # v1.10.0: branches that share a prefix produced the same number (save failed); take the next free one
                tries = 0
                while employee_leave_request.objects.filter(document_number=document_number).exists() and tries < 500:
                    document_number = doc_config.next_unused(employee_leave_request)   # v1.37.1: skips numbers already used
                    tries += 1

            # v1.18.0: who entered the request (the employee, or HR on their behalf) – the notice-period rule uses it
            from LeavePolicy.paid_period import deciding
            with deciding(self.request):   # v1.62.5 (item 19): HR's answer to "salary already paid" (confirm_paid_period)
                _extra = {}
                if not serializer.validated_data.get('branch') and employee.emp_branch_id_id:
                    _extra['branch'] = employee.emp_branch_id   # v1.67.19: a self-service request gets the employee's branch too
                serializer.save(document_number=document_number, created_by=self.request.user, **_extra)

    def perform_update(self, serializer):
        # v1.62.5 (item 19): a change of the dates onto days whose salary is already paid – the same question as a new request
        from LeavePolicy.paid_period import deciding
        with transaction.atomic(), deciding(self.request):
            serializer.save()
            


    @action(detail=False, methods=['get'], url_path='leave-request-history')
    def employee_leave_request(self, request):
        employee_id = request.query_params.get('employee_id')
        if not employee_id:
            return Response({'error': 'Employee ID is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        requests = employee_leave_request.objects.filter(employee_id=employee_id).order_by('-applied_on')
     
        # Manually serialize the fields you want
        history_data = []
        for request in requests:
            history_data.append({
                'start_date': request.start_date,
                'end_date': request.end_date,
                'leave_type': request.leave_type.name if request.leave_type else None,
                'reason': request.reason ,
                'status': request.status,
                'applied_on': request.applied_on,
                'number_of_days':request.number_of_days
            })

        return Response(history_data, status=status.HTTP_200_OK)
    
#     def get_serializer_class(self):
#         if self.request.method in ['POST', 'PUT']:
#             return EmployeeLeaveSerializer
#         return super().get_serializer_class()

#     def get_serializer_context(self):
#         context = super().get_serializer_context()
#         context['employee_id'] = self.request.data.get('employee_id', None)
#         return context

#filtering for using assigned models for employees
from rest_framework.response import Response
from rest_framework.decorators import action

class LeaveTypeViewSet(viewsets.ViewSet):
    @action(detail=False, methods=['get'])
    def available_leave_types(self, request):
        employee_id = request.query_params.get('employee_id')
        if not employee_id:
            return Response({"error": "employee_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            employee = emp_master.objects.get(id=employee_id)
        except emp_master.DoesNotExist:
            return Response({"error": "Employee not found"}, status=status.HTTP_404_NOT_FOUND)

        leave_types = leave_type.objects.filter(
            id__in=emp_leave_balance.objects.filter(employee=employee).values_list('leave_type_id', flat=True)
        )
        serializer = LeaveTypeSerializer(leave_types, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class EmployeeMachineMappingViewset(viewsets.ModelViewSet):
    queryset =EmployeeMachineMapping.objects.all()
    serializer_class = EmployeeMappingSerializer
    permission_classes = [EmployeeMachineMappingPermission] 
    

class ShiftViewSet(viewsets.ModelViewSet):
    queryset = Shift.objects.all()
    serializer_class = ShiftSerializer
    permission_classes = [ShiftPermission] 

    def get_queryset(self):   # v1.67.19 (shift check 3, 10): ?active=1 – only the shifts that may be planned
        qs = Shift.objects.all().order_by('name', 'id')
        if str(self.request.query_params.get('active', '')).lower() in ('1', 'true', 'yes'):
            try:
                from ShiftPlanner.models import ShiftRule
                qs = qs.exclude(pk__in=ShiftRule.objects.filter(active=False).values('shift_id'))
            except Exception:   # noqa: BLE001
                pass
        return qs

    def get_serializer_context(self):
        c = super().get_serializer_context()
        c['_shift_rules'] = None
        return c

    

class ShiftPatternViewSet(viewsets.ModelViewSet):
    queryset = ShiftPattern.objects.all().order_by('name', 'id')   # v1.67.5 (bugs) S2: a steady order (was storage order)
    serializer_class = ShiftPatternSerializer
    permission_classes = [ShiftPatternPermission]

    def perform_create(self, serializer):   # v1.106.9 (flow test): a pattern made through the API was refused "created_by: This field cannot be blank"
        serializer.save(created_by=serializer.validated_data.get('created_by') or (self.request.user if self.request.user.is_authenticated else None))

class ShiftOverrideViewSet(viewsets.ModelViewSet):
    queryset = ShiftOverride.objects.all()
    serializer_class = ShiftOverrideSerializer
    permission_classes = [ShiftOverridePermission]

class OvertimePolicyViewSet(viewsets.ModelViewSet):
    queryset = OvertimePolicy.objects.all()
    serializer_class = OvertimePolicySerializer
    permission_classes = [ModelCodePermission]   # v1.12.0: was open to anybody
class OvertimeRuleViewSet(viewsets.ModelViewSet):
    queryset = OvertimeRule.objects.all()
    serializer_class = OvertimeRuleSerializer
    permission_classes = [ModelCodePermission]   # v1.12.0: was open to anybody

class EmployeeShiftScheduleViewSet(viewsets.ModelViewSet):
    queryset = EmployeeShiftSchedule.objects.select_related('shift_pattern').order_by('-start_date', 'schedule_name', 'id')   # v1.67.5 (bugs) S3
    serializer_class = EmployeeShiftScheduleSerializer
    permission_classes = [EmployeeShiftSchedulePermission]   # v1.12.0: was commented out (open to anybody)

    def perform_create(self, serializer):   # v1.106.9 (flow test): the schedule checks itself on save and refused "created_by: This field cannot be blank"
        serializer.save(created_by=serializer.validated_data.get('created_by') or (self.request.user if self.request.user.is_authenticated else None))
    @action(detail=True, methods=['get'])
    def get_shift_for_day(self, request, *args, **kwargs):
        """
        Get shift for a given employee and date.
        URL parameters:
            employee = employee ID
            date = YYYY-MM-DD
        """

        employee_id = request.query_params.get('employee')
        date_str = request.query_params.get('date')

        if not employee_id or not date_str:
            return Response(
                {"error": "employee and date are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            employee = emp_master.objects.get(id=employee_id)

        except emp_master.DoesNotExist:
            return Response(
                {"error": "Employee not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        try:
            date = datetime.strptime(
                date_str,
                '%Y-%m-%d'
            ).date()

        except ValueError:
            return Response(
                {"error": "Invalid date format. Use YYYY-MM-DD"},
                status=status.HTTP_400_BAD_REQUEST
            )

        schedule = self.get_object()

        shift = schedule.get_shift_for_date(
            date,
            employee=employee
        )

        if shift:
            return Response(
                {
                    "employee": employee.emp_code,
                    "date": date,
                    "shift": str(shift),
                    "offset": (
                        schedule.employee_offsets.get(
                            str(employee.id), 0
                        )
                        if schedule.employee_offsets
                        else 0
                    )
                },
                status=status.HTTP_200_OK
            )

        return Response(
            {
                "employee": employee.emp_code,
                "date": date,
                "shift": "No shift"
            },
            status=status.HTTP_200_OK
        )
    @action(detail=False, methods=['get'])
    def get_shifts_for_year(self, request):
        schedule_id = request.query_params.get('schedule_id')
        year = request.query_params.get('year')
        month = request.query_params.get('month')

        if not schedule_id or not year:
            return Response(
                {"error": "schedule_id and year are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        schedule = get_object_or_404(
            EmployeeShiftSchedule,
            id=schedule_id
        )

        try:
            year = int(year)
            month = int(month) if month else None

            if month and not 1 <= month <= 12:
                raise ValueError

        except (ValueError, TypeError):
            return Response(
                {"error": "Invalid year or month"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # ---------------------------------------------------------
        # DATE RANGE
        # ---------------------------------------------------------

        if month:
            start_date = datetime(year, month, 1).date()

            if month == 12:
                end_date = datetime(year, 12, 31).date()
            else:
                end_date = (
                    datetime(year, month + 1, 1).date()
                    - timedelta(days=1)
                )

        else:
            start_date = datetime(year, 1, 1).date()
            end_date = datetime(year, 12, 31).date()

        # ---------------------------------------------------------
        # EMPLOYEES
        # ---------------------------------------------------------

        employees = schedule.get_assigned_employees()

        if not employees.exists():
            return Response(
                {
                    "error": (
                        "No employees matched this shift schedule criteria"
                    )
                },
                status=status.HTTP_404_NOT_FOUND
            )

        # ---------------------------------------------------------
        # DATES
        # ---------------------------------------------------------

        all_dates = [
            start_date + timedelta(days=i)
            for i in range((end_date - start_date).days + 1)
        ]

        # ---------------------------------------------------------
        # EMPLOYEE-SPECIFIC SHIFT RESOLUTION
        # ---------------------------------------------------------

        shifts_calendar = {}

        for employee in employees:

            shifts_calendar[employee.emp_code] = {}

            for date in all_dates:

                shift = schedule.get_shift_for_date(
                    date,
                    employee=employee
                )

                shifts_calendar[employee.emp_code][
                    date.strftime("%d-%m-%Y")
                ] = str(shift) if shift else "No shift"

        # ---------------------------------------------------------
        # RESPONSE
        # ---------------------------------------------------------

        return Response(
            {
                "schedule": schedule.schedule_name,
                "year": year,
                "month": month if month else "Full Year",
                "total_employees": employees.count(),
                "shifts": shifts_calendar
            },
            status=status.HTTP_200_OK
        )
    # def get_shift_for_day(self, request, *args, **kwargs):
    #     """
    #     Get shift for a given employee and date.
    #     URL parameters should include employee_id and date (format: YYYY-MM-DD).
    #     """
    #     employee_id = request.query_params.get('employee')
    #     date_str = request.query_params.get('date')
        
    #     if employee_id and date_str:
    #         try:
    #             employee = emp_master.objects.get(id=employee_id)
    #             date = timezone.datetime.strptime(date_str, '%Y-%m-%d').date()
    #             schedule = self.get_object()  # Assume the schedule is retrieved by URL ID
    #             # Removed extra employee argument:
    #             shift = schedule.get_shift_for_date(date)
                
    #             if shift:
    #                 return Response({"shift": str(shift)}, status=status.HTTP_200_OK)
    #             else:
    #                 return Response({"error": "No shift found for the specified date"}, status=status.HTTP_404_NOT_FOUND)
    #         except emp_master.DoesNotExist:
    #             return Response({"error": "Employee not found"}, status=status.HTTP_404_NOT_FOUND)
    #     return Response({"error": "Invalid parameters"}, status=status.HTTP_400_BAD_REQUEST)
    
    # @action(detail=False, methods=['get'])
    # def get_shifts_for_year(self, request):
    #     schedule_id = request.query_params.get('schedule_id')
    #     year = request.query_params.get('year')
    #     month = request.query_params.get('month')

    #     if not schedule_id or not year:
    #         return Response(
    #             {"error": "schedule_id and year are required"},
    #             status=status.HTTP_400_BAD_REQUEST
    #         )

    #     schedule = get_object_or_404(EmployeeShiftSchedule, id=schedule_id)

    #     try:
    #         year = int(year)
    #         month = int(month) if month else None
    #     except ValueError:
    #         return Response(
    #             {"error": "Invalid year or month"},
    #             status=status.HTTP_400_BAD_REQUEST
    #         )

    #     # Date range
    #     if month:
    #         start_date = datetime(year, month, 1).date()
    #         end_date = (
    #             datetime(year, month + 1, 1) - timedelta(days=1)
    #             if month < 12 else datetime(year, 12, 31).date()
    #         )
    #     else:
    #         start_date = datetime(year, 1, 1).date()
    #         end_date = datetime(year, 12, 31).date()

    #     # ✅ CORRECT EMPLOYEE RESOLUTION
    #     employees = schedule.get_assigned_employees()

    #     if not employees.exists():
    #         return Response(
    #             {"error": "No employees matched this shift schedule criteria"},
    #             status=status.HTTP_404_NOT_FOUND
    #         )

    #     all_dates = [
    #         start_date + timedelta(days=i)
    #         for i in range((end_date - start_date).days + 1)
    #     ]

    #     shifts_calendar = {}

    #     # Pre-calc shifts once
    #     shift_map = {
    #         date: schedule.get_shift_for_date(date)
    #         for date in all_dates
    #     }

    #     for employee in employees:
    #         shifts_calendar[employee.emp_code] = {}

    #         for date, shift in shift_map.items():
    #             shifts_calendar[employee.emp_code][
    #                 date.strftime("%d-%m-%Y")
    #             ] = str(shift) if shift else "No shift"

    #     return Response(
    #         {
    #             "schedule": schedule.schedule_name,
    #             "year": year,
    #             "month": month if month else "Full Year",
    #             "total_employees": employees.count(),
    #             "shifts": shifts_calendar
    #         },
    #         status=status.HTTP_200_OK
    #     )
class AttendancePolicyViewset(viewsets.ModelViewSet):
    queryset = AttendancePolicy.objects.all()
    serializer_class = AttendancePolicySerializer
class AttendanceValidationPolicyViewset(viewsets.ModelViewSet):
    queryset = AttendanceValidationPolicy.objects.all()
    serializer_class = AttendanceValidationPolicySerializer
def _v112_punch_denied(request, employee):
    """v1.12.0: login required; an employee may punch only for themselves. HR (attendance rights for the
    employee's branch) or a company admin may punch for others – before, anybody could punch for any id."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return Response({"detail": "Please log in."}, status=401)
    try:
        from AccessControl.access import ctx
        x = ctx(request)
    except Exception:
        return None
    if x.admin or (x.emp and x.emp.id == employee.id):
        return None
    if x.codes & {'add_attendance', 'change_attendance', 'add_punch', 'change_punch', 'add_attendance_manual'}:
        if x.branches is None or employee.emp_branch_id_id in set(x.branches):
            return None
        return Response({"detail": "You can only punch for employees of your own branches."}, status=403)
    return Response({"detail": "You can only punch for yourself."}, status=403)


def _v112_record_punch(request, employee, kind, auth_method, lat=None, lng=None, location='', photo=None):
    """v1.12.0: every punch from these screens is also stored in AttendancePlus with its source
    (web / mobile / biometric / qr) and IP, and the daily result is recalculated.
    v1.67.16 (bug list 11/11 item 3): with the punch photo – Attendance › Punch photos reads the AttendancePlus punch, which was
    stored without it, so HR saw no photos of the punches made on this screen."""
    try:
        from django.apps import apps
        if not apps.is_installed('AttendancePlus'):
            return
        from AttendancePlus.engine import add_punch
        from AttendancePlus.services import client_ip
        src = str(request.data.get('source') or '').lower()
        if src not in ('web', 'mobile', 'biometric', 'qr'):
            src = {'face': 'biometric', 'barcode': 'qr'}.get(auth_method, 'web')
        add_punch(employee, None, kind, src, ip=client_ip(request), lat=lat or None, lng=lng or None,
                  location=location or '', verified_by=auth_method or 'login', user_id=request.user.id, check=False,
                  photo=(getattr(photo, 'name', None) or None) if photo else None)
    except Exception:
        import logging
        logging.getLogger(__name__).warning('AttendancePlus punch not recorded', exc_info=True)


RECENT_ATTENDANCE_DAYS = 7     # v1.105.2
RECENT_ATTENDANCE_ROWS = 20000


def _recent_only(request, qs):
    """v1.105.2 (1,000,000 attendance days): the older attendance screens (punching details, manual entry, the attendance and
    round-off policies, face register, marking) asked for every attendance row of the company and the server ran out of memory.
    Without a date or an employee in the request, the last RECENT_ATTENDANCE_DAYS days are given (at most RECENT_ATTENDANCE_ROWS rows,
    the newest)."""
    q = request.query_params
    if any(q.get(k) for k in ('date', 'from_date', 'to_date', 'month', 'year', 'employee', 'employee_id', 'date_from', 'date_to', 'all')):
        return qs
    from django.utils import timezone as _tz
    recent = qs.filter(date__gte=_tz.localdate() - timedelta(days=RECENT_ATTENDANCE_DAYS))
    ids = list(recent.order_by('-date', '-id').values_list('pk', flat=True)[:RECENT_ATTENDANCE_ROWS])   # and at most 20,000 rows
    return qs.filter(pk__in=ids)


class AttendanceViewSet(viewsets.ModelViewSet):
    queryset = Attendance.objects.select_related('employee', 'shift').prefetch_related('logs')   # v1.23.0: was 4 queries per row
    serializer_class = AttendanceSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if getattr(self, 'action', None) == 'list':
            qs = _recent_only(self.request, qs)
        return qs
    parser_classes = [viewsets.ModelViewSet.parser_classes[0], MultiPartParser, FormParser] # JSON, MultiPart, Form
    # permission_classes = [AttendancePermission]
    from .utils import validate_employee_geofence
    
    @staticmethod
    def parse_date(date_string):
        try:
            # Parse the date from string to a datetime.date object
            return datetime.strptime(date_string, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None
    
    @action(detail=False, methods=['post'])
    def enroll_face(self, request):
        emp_id = request.data.get("employee")
        # Support both file upload (request.FILES) and base64 (request.data)
        face_photo = request.FILES.get("face_photo") or request.data.get("face_photo")
        
        if not emp_id or not face_photo:
            return Response({"detail": "Employee ID and face photo are required. You can upload a file or send a base64 string."}, status=400)
            
        try:
            employee = emp_master.objects.get(id=emp_id)
        except emp_master.DoesNotExist:
            return Response({"detail": "Employee not found"}, status=404)
        denied = _v112_punch_denied(request, employee)  # v1.12.0: own face, or HR
        if denied:
            return denied
        
        encoding = face_utils.get_face_encoding(face_photo)
        
        if encoding:
            employee.face_encoding = encoding
            employee.save()
            return Response({"detail": "Face enrolled successfully"})
        else:
            if face_utils.DeepFace is None:
                return Response({"detail": "DeepFace library is not installed on the server. Please run: pip install deepface"}, status=500)
            return Response({"detail": "Face enrollment failed. Please ensure your face is clearly visible and not too far from the camera."}, status=400)

    @action(detail=False, methods=['post'])
    def register_barcode(self, request):
        emp_id = request.data.get("employee")
        barcode = request.data.get("barcode")
        
        if not emp_id or not barcode:
            return Response({"detail": "Employee ID and barcode string are required."}, status=400)
            
        try:
            employee = emp_master.objects.get(id=emp_id)
        except emp_master.DoesNotExist:
            return Response({"detail": "Employee not found"}, status=404)
        denied = _v112_punch_denied(request, employee)  # v1.12.0
        if not denied and getattr(getattr(request, '_zeo_ctx', None), 'emp', None) is not None \
                and request._zeo_ctx.emp.id == employee.id and not request._zeo_ctx.admin:
            denied = Response({"detail": "Badges are registered by HR."}, status=403)
        if denied:
            return denied
            
        # Check if barcode is already assigned to someone else
        if emp_master.objects.filter(barcode_number=barcode).exclude(id=emp_id).exists():
            return Response({"detail": "This barcode is already assigned to another employee."}, status=400)
            
        employee.barcode_number = barcode
        employee.save()
        
        return Response({"detail": f"Barcode registered successfully for {employee.emp_code}"})
    @action(detail=False, methods=['post'])
    def punch(self, request):

        emp_id = request.data.get("employee")
        barcode = request.data.get("barcode")
        lat = (
        request.data.get("latitude")
        or request.data.get("lat")
        or request.data.get("check_in_lat")
        or request.data.get("check_out_lat")
    )

        lng = (
        request.data.get("longitude")
        or request.data.get("lng")
        or request.data.get("check_in_lng")
        or request.data.get("check_out_lng")
    )
        # lat = request.data.get("lat") or request.data.get("check_in_lat") or request.data.get("check_out_lat")
        # lng = request.data.get("lng") or request.data.get("check_in_lng") or request.data.get("check_out_lng")
        location = request.data.get("location") or request.data.get("check_in_location") or request.data.get("check_out_location")

        face_photo = face_utils.convert_base64_to_file(
            request.FILES.get("face_photo") or request.data.get("face_photo"),
            "face"
        )

        # punch_image = face_utils.convert_base64_to_file(
        #     request.FILES.get("punch_image") or request.data.get("punch_image") or request.FILES.get("check_in_image") or request.data.get("check_in_image") or request.FILES.get("check_out_image") or request.data.get("check_out_image"),
        #     "punch"
        # )
        punch_image = face_utils.convert_base64_to_file(
        request.FILES.get("attendance_image")
        or request.data.get("attendance_image")

        or request.FILES.get("punch_image")
        or request.data.get("punch_image")

        or request.FILES.get("check_in_image")
        or request.data.get("check_in_image")

        or request.FILES.get("check_out_image")
        or request.data.get("check_out_image"),

        "punch"
        )
        # 🔐 RESOLVE EMPLOYEE
        employee = None
        if barcode:
            try:
                employee = emp_master.objects.get(barcode_number=barcode)
            except emp_master.DoesNotExist:
                return Response({"detail": "Invalid barcode"}, status=400)
        elif emp_id:
            try:
                employee = emp_master.objects.get(id=emp_id)
            except emp_master.DoesNotExist:
                return Response({"detail": "Employee not found"}, status=404)
        else:
            return Response({"detail": "Provide employee ID or barcode"}, status=400)
        denied = _v112_punch_denied(request, employee)  # v1.12.0
        if denied:
            return denied

        # Determine if Check-In or Check-Out based on log history
        last_log = AttendanceLog.objects.filter(
            attendance__employee=employee
        ).order_by('-timestamp').first()

        punch_type = 'check_out' if last_log and last_log.log_type == 'check_in' else 'check_in'

        # 📋 RESOLVE ACTIVE POLICY
        policy = get_employee_attendance_validation_policy(employee)

        # 🔐 VALIDATE BARCODE VERIFICATION
        if policy and policy.enable_barcode_verification:
            if not barcode:
                return Response({"detail": "Barcode verification is mandatory."}, status=400)
            if emp_id and str(employee.id) != str(emp_id):
                return Response({"detail": "Scanned barcode does not match employee ID"}, status=400)

        # 🔐 AUTH & FACE RECOGNITION
        auth_method = "manual"
        is_verified = False

        if barcode:
            auth_method = "barcode"
            is_verified = True

        if policy and policy.enable_face_recognition:
            if not face_photo:
                return Response({"detail": "Face verification is mandatory."}, status=400)
            
            current_encoding = face_utils.get_face_encoding(face_photo)
            if not current_encoding:
                return Response({"detail": "No face detected"}, status=400)

            if not face_utils.verify_face(employee.face_encoding, current_encoding):
                return Response({"detail": "Face does not match"}, status=400)

            auth_method = "face"
            is_verified = True
        elif face_photo:
            # Face photo provided but not mandatory, verify anyway
            current_encoding = face_utils.get_face_encoding(face_photo)
            if not current_encoding:
                return Response({"detail": "No face detected"}, status=400)

            if not face_utils.verify_face(employee.face_encoding, current_encoding):
                return Response({"detail": "Face does not match"}, status=400)

            auth_method = "face"
            is_verified = True
        elif emp_id and not barcode:
            auth_method = "manual"
            is_verified = True

        # 📸 VALIDATE PHOTO CAPTURE
        if policy and policy.enable_photo_capture:
            if not punch_image:
                return Response({"detail": f"{'Check-in' if punch_type == 'check_in' else 'Check-out'} photo capture is mandatory."}, status=400)

        # 🌍 GEOFENCE
        if policy and policy.enable_geofencing:
            if not lat or not lng:
                return Response({"detail": "Location coordinates are required for geofencing"}, status=400)
            if not validate_employee_geofence(employee, lat, lng):
                return Response({"detail": "Outside geofence"}, status=400)

        if punch_type == 'check_in':
            attendance, _ = Attendance.objects.get_or_create(
                employee=employee,
                date=_zt_today()
            )
        else:
            attendance = Attendance.objects.filter(
                employee=employee,
                check_out_time__isnull=True
            ).order_by('-date').first()
            if not attendance:
                attendance, _ = Attendance.objects.get_or_create(
                    employee=employee,
                    date=_zt_today()
                )

        tenant_time = localtime(now()).time()
        is_late = is_early = False  # v1.12.0: compared with the shift and returned

        if punch_type == 'check_in':
            tenant_time, is_late = apply_check_in_policy(employee, tenant_time, attendance.shift, attendance.date)

            if not attendance.check_in_time:
                attendance.check_in_time = tenant_time
                
            if not attendance.check_in_lat:
                attendance.check_in_lat = lat
                attendance.check_in_lng = lng
                attendance.check_in_location = location

            if punch_image and not attendance.check_in_image:
                attendance.check_in_image = punch_image

        else: # check_out
            tenant_time,is_early = apply_check_out_policy(employee, tenant_time, attendance.shift, attendance.date, attendance.check_in_time)
            attendance.check_out_time = tenant_time
            attendance.check_out_lat = lat
            attendance.check_out_lng = lng
            attendance.check_out_location = location

            if punch_image:
                attendance.check_out_image = punch_image

        _v16716_log = AttendanceLog.objects.create(
            attendance=attendance,
            log_type=punch_type,
            lat=lat,
            lng=lng,
            location=location,
            is_face_verified=is_verified,
            auth_method=auth_method,
            verification_photo=punch_image,
        )

        if punch_type == 'check_out':
            attendance.calculate_total_hours()

        attendance.save()
        _v112_record_punch(request, employee, 'in' if punch_type == 'check_in' else 'out', auth_method, lat, lng, location,
                           photo=_v16716_log.verification_photo or (attendance.check_in_image if punch_type == 'check_in' else attendance.check_out_image))
        
        from calendars.utils import apply_late_early_penalties
        apply_late_early_penalties(attendance)

        image_url = None
        if punch_type == 'check_in' and attendance.check_in_image:
            image_url = request.build_absolute_uri(attendance.check_in_image.url)
        elif punch_type == 'check_out' and attendance.check_out_image:
            image_url = request.build_absolute_uri(attendance.check_out_image.url)

        return Response({
            "status": f"{'Check-in' if punch_type == 'check_in' else 'Check-out'} successful",
            "punch_type": punch_type,
            "face_verified": is_verified,
            "location": location,
            "working_hours": str(attendance.total_hours) if attendance.total_hours else None,
            "punch_image": image_url,
            "is_late": is_late,
            "is_early": is_early,
        }, status=200)
    @action(detail=False, methods=['post'])
    def check_in(self, request):

        emp_id = request.data.get("employee")
        barcode = request.data.get("barcode")

        lat = request.data.get("check_in_lat")
        lng = request.data.get("check_in_lng")
        check_in_location = request.data.get("check_in_location")

        face_photo = face_utils.convert_base64_to_file(
            request.FILES.get("face_photo") or request.data.get("face_photo"),
            "face"
        )

        check_in_image = face_utils.convert_base64_to_file(
            request.FILES.get("check_in_image") or request.data.get("check_in_image"),
            "check_in"
        )

        # 🔐 RESOLVE EMPLOYEE
        employee = None
        if barcode:
            try:
                employee = emp_master.objects.get(barcode_number=barcode)
            except emp_master.DoesNotExist:
                return Response({"detail": "Invalid barcode"}, status=400)
        elif emp_id:
            try:
                employee = emp_master.objects.get(id=emp_id)
            except emp_master.DoesNotExist:
                return Response({"detail": "Employee not found"}, status=404)
        else:
            return Response({"detail": "Provide employee ID or barcode"}, status=400)
        denied = _v112_punch_denied(request, employee)  # v1.12.0
        if denied:
            return denied

        # 📋 RESOLVE ACTIVE POLICY
        policy = get_employee_attendance_validation_policy(employee)

        # 🔐 VALIDATE BARCODE VERIFICATION
        if policy and policy.enable_barcode_verification:
            if not barcode:
                return Response({"detail": "Barcode verification is mandatory."}, status=400)
            if emp_id and str(employee.id) != str(emp_id):
                return Response({"detail": "Scanned barcode does not match employee ID"}, status=400)

        # 🔐 AUTH & FACE RECOGNITION
        auth_method = "manual"
        is_verified = False

        if barcode:
            auth_method = "barcode"
            is_verified = True

        if policy and policy.enable_face_recognition:
            if not face_photo:
                return Response({"detail": "Face verification is mandatory."}, status=400)
            
            current_encoding = face_utils.get_face_encoding(face_photo)
            if not current_encoding:
                return Response({"detail": "No face detected"}, status=400)

            if not face_utils.verify_face(employee.face_encoding, current_encoding):
                return Response({"detail": "Face does not match"}, status=400)

            auth_method = "face"
            is_verified = True
        elif face_photo:
            # Face photo provided but not mandatory, verify anyway
            current_encoding = face_utils.get_face_encoding(face_photo)
            if not current_encoding:
                return Response({"detail": "No face detected"}, status=400)

            if not face_utils.verify_face(employee.face_encoding, current_encoding):
                return Response({"detail": "Face does not match"}, status=400)

            auth_method = "face"
            is_verified = True
        elif emp_id and not barcode:
            auth_method = "manual"
            is_verified = True

        # 📸 VALIDATE PHOTO CAPTURE
        if policy and policy.enable_photo_capture:
            if not check_in_image:
                return Response({"detail": "Check-in photo capture is mandatory."}, status=400)

        # 🌍 GEOFENCE
        if policy and policy.enable_geofencing:
            if not lat or not lng:
                return Response({"detail": "Location coordinates are required for geofencing"}, status=400)
            if not validate_employee_geofence(employee, lat, lng):
                return Response({"detail": "Outside geofence"}, status=400)

        attendance, _ = Attendance.objects.get_or_create(
            employee=employee,
            date=_zt_today()
        )

        current_time = localtime(now()).time()
        current_time,is_late = apply_check_in_policy(employee, current_time, attendance.shift, attendance.date)

        if not attendance.check_in_time:
            attendance.check_in_time = current_time
        attendance.check_in_lat = lat
        attendance.check_in_lng = lng
        attendance.check_in_location = check_in_location

        if check_in_image:
            attendance.check_in_image = check_in_image

        _v16716_log = AttendanceLog.objects.create(
            attendance=attendance,
            log_type='check_in',
            lat=lat,
            lng=lng,
            location=check_in_location,
            is_face_verified=is_verified,
            auth_method=auth_method,
            
        )

        attendance.save()
        _v112_record_punch(request, employee, 'in', auth_method, lat, lng, check_in_location, photo=_v16716_log.verification_photo or attendance.check_in_image)
        # from calendars.utils import apply_late_early_penalties
        # apply_late_early_penalties(attendance)
        return Response({
            "status": "Check-in successful",
            "is_late": is_late,
            "face_verified": is_verified,
            "check_in_location": attendance.check_in_location,
            "check_in_image": request.build_absolute_uri(
                attendance.check_in_image.url
            ) if attendance.check_in_image else None
        })
    @action(detail=False, methods=['post'])
    def check_out(self, request):

        emp_id = request.data.get("employee")
        barcode = request.data.get("barcode")

        lat = request.data.get("check_out_lat")
        lng = request.data.get("check_out_lng")
        check_out_location = request.data.get("check_out_location")

        face_photo = face_utils.convert_base64_to_file(
            request.FILES.get("face_photo") or request.data.get("face_photo"),
            "face"
        )

        check_out_image = face_utils.convert_base64_to_file(
            request.FILES.get("check_out_image") or request.data.get("check_out_image"),
            "check_out"
        )

        # 🔐 RESOLVE EMPLOYEE
        employee = None
        if barcode:
            try:
                employee = emp_master.objects.get(barcode_number=barcode)
            except emp_master.DoesNotExist:
                return Response({"detail": "Invalid barcode"}, status=400)
        elif emp_id:
            try:
                employee = emp_master.objects.get(id=emp_id)
            except emp_master.DoesNotExist:
                return Response({"detail": "Employee not found"}, status=404)
        else:
            return Response({"detail": "Provide employee ID or barcode"}, status=400)
        denied = _v112_punch_denied(request, employee)  # v1.12.0
        if denied:
            return denied

        # 📋 RESOLVE ACTIVE POLICY
        policy = get_employee_attendance_validation_policy(employee)

        # 🔐 VALIDATE BARCODE VERIFICATION
        if policy and policy.enable_barcode_verification:
            if not barcode:
                return Response({"detail": "Barcode verification is mandatory."}, status=400)
            if emp_id and str(employee.id) != str(emp_id):
                return Response({"detail": "Scanned barcode does not match employee ID"}, status=400)

        # 🔐 AUTH & FACE RECOGNITION
        auth_method = "manual"
        is_verified = False

        if barcode:
            auth_method = "barcode"
            is_verified = True

        if policy and policy.enable_face_recognition:
            if not face_photo:
                return Response({"detail": "Face verification is mandatory."}, status=400)
            
            current_encoding = face_utils.get_face_encoding(face_photo)
            if not current_encoding:
                return Response({"detail": "No face detected"}, status=400)

            if not face_utils.verify_face(employee.face_encoding, current_encoding):
                return Response({"detail": "Face does not match"}, status=400)

            auth_method = "face"
            is_verified = True
        elif face_photo:
            # Face photo provided but not mandatory, verify anyway
            current_encoding = face_utils.get_face_encoding(face_photo)
            if not current_encoding:
                return Response({"detail": "No face detected"}, status=400)

            if not face_utils.verify_face(employee.face_encoding, current_encoding):
                return Response({"detail": "Face does not match"}, status=400)

            auth_method = "face"
            is_verified = True
        elif emp_id and not barcode:
            auth_method = "manual"
            is_verified = True

        # 📸 VALIDATE PHOTO CAPTURE
        if policy and policy.enable_photo_capture:
            if not check_out_image:
                return Response({"detail": "Check-out photo capture is mandatory."}, status=400)

        # 🌍 GEOFENCE
        if policy and policy.enable_geofencing:
            if not lat or not lng:
                return Response({"detail": "Location coordinates are required for geofencing"}, status=400)
            if not validate_employee_geofence(employee, lat, lng):
                return Response({"detail": "Outside geofence"}, status=400)

        # v1.12.0: a night shift checks out after midnight – use today's row, else yesterday's open row
        _today = _zt_today()
        attendance = Attendance.objects.filter(employee=employee, date=_today).first() or Attendance.objects.filter(
            employee=employee, date=_today - timedelta(days=1), check_in_time__isnull=False, check_out_time__isnull=True).first()
        if attendance is None:
            return Response({"detail": "Attendance record not found for today. Please check in first."}, status=404)

        # tenant_time = localtime(now()).time()
        # tenant_time = apply_check_out_policy(employee, tenant_time)
        tenant_time = localtime(now()).time()
        tenant_time, is_early = apply_check_out_policy(employee, tenant_time, attendance.shift, attendance.date, attendance.check_in_time)

        attendance.check_out_time = tenant_time
        attendance.check_out_lat = lat
        attendance.check_out_lng = lng
        attendance.check_out_location = check_out_location

        if check_out_image:
            attendance.check_out_image = check_out_image

        _v16716_log = AttendanceLog.objects.create(
            attendance=attendance,
            log_type='check_out',
            lat=lat,
            lng=lng,
            location=check_out_location,
            is_face_verified=is_verified,
            auth_method=auth_method
        )

        attendance.calculate_total_hours()
        attendance.save()
        _v112_record_punch(request, employee, 'out', auth_method, lat, lng, check_out_location, photo=_v16716_log.verification_photo or attendance.check_out_image)
        from calendars.utils import apply_late_early_penalties
        apply_late_early_penalties(attendance)

        return Response({
            "status": "Check-out recorded successfully",
            "is_early": is_early,
                "working_hours": str(attendance.total_hours) if attendance.total_hours else None,
                "check_out_location": attendance.check_out_location,
                "check_out_image": request.build_absolute_uri(
                    attendance.check_out_image.url
                ) if attendance.check_out_image else None
            },
            status=200)

    @action(detail=False, methods=['get'])
    def employee_attendance(self, request):
        """
        Multi-mode attendance report:
        - No filters → all employees, all dates
        - employee_id → all dates of that employee
        - date filters → filtered attendance (all employees or single employee)
        - month/year → monthly summary (all employees or single employee)
        """

        emp_id = request.query_params.get("employee_id")
        month = request.query_params.get("month")
        year = request.query_params.get("year")
        from_date = request.query_params.get("from_date")
        to_date = request.query_params.get("to_date")

        qs = _recent_only(request, Attendance.objects.all().select_related("employee", "shift").prefetch_related("logs"))   # v1.105.2
        # v1.107.2 (security test on 1.107.1): every employee's attendance went to any login (a login without rights read the check-in /
        # check-out times of the whole company) – the same rows as the attendance list: own, the team, or the branches of the right
        from AccessControl.access import scope_queryset
        qs = scope_queryset(request, self, qs)
        try:   # and the user's locations (location-level control)
            from OrgStructure.location import filter_qs as _loc
            qs = _loc(request, qs, Attendance)
        except Exception:   # noqa: BLE001
            pass

        # ------------------------------------------------------------
        # 1️⃣ IF EMPLOYEE SELECTED → SHOW ONLY THAT EMPLOYEE
        # ------------------------------------------------------------
        if emp_id:
            qs = qs.filter(employee=emp_id)

        # ------------------------------------------------------------
        # 2️⃣ APPLY DATE FILTERS IF GIVEN
        # ------------------------------------------------------------
        if month and year:
            qs = qs.filter(date__month=month, date__year=year)

        if from_date and to_date:
            qs = qs.filter(date__range=[from_date, to_date])

        if from_date and not to_date:
            qs = qs.filter(date=from_date)

        # ------------------------------------------------------------
        # 3️⃣ NO FILTER AT ALL → LIST ALL EMPLOYEES WITH ALL DATES
        # ------------------------------------------------------------
        qs = qs.order_by("employee__emp_first_name", "-date")

        result = {}

        for att in qs:
            emp_key = f"{att.employee.id} - {att.employee.emp_first_name}"

            if emp_key not in result:
                result[emp_key] = []

            # Convert durations to readable string
            total_hours = str(att.total_hours) if att.total_hours else "00:00:00"
            overtime = getattr(att, "overtime_hours", None)
            overtime_str = str(overtime) if overtime else "00:00:00"

            result[emp_key].append({
                "date": att.date,
                "day": att.date.strftime("%A"),
                "shift": att.shift.name if att.shift else None,
                "check_in": att.check_in_time,
                "check_out": att.check_out_time,
                "check_in_location": att.check_in_location,
                "check_out_location": att.check_out_location,
                "total_hours": total_hours,
                "overtime": overtime_str,
                "is_face_verified": any(log.is_face_verified for log in att.logs.all()),
                "logs": AttendanceLogSerializer(att.logs.all(), many=True).data,
            })

        return Response({
            "filtered_employee": emp_id,
            "attendance": result
        })


    @action(detail=False, methods=['get'])
    def monthly_late_and_early_attendance(self, request):
        from datetime import datetime, timedelta, time

        month = request.query_params.get("month")
        year = request.query_params.get("year")

        if not month or not year:
            return Response(
                {"detail": "month and year are required. Example: ?month=6&year=2025"},
                status=400
            )

        try:
            month = int(month)
            year = int(year)
            start_date = datetime(year, month, 1).date()
            end_date = (
                datetime(year + 1, 1, 1).date()
                if month == 12
                else datetime(year, month + 1, 1).date()
            )
        except ValueError:
            return Response({"detail": "Invalid month or year"}, status=400)

        records = Attendance.objects.filter(
            date__gte=start_date,
            date__lt=end_date,
            check_in_time__isnull=False,
            check_out_time__isnull=False,
            shift__isnull=False
        ).select_related("employee", "shift")

        result = []

        for record in records:
            shift = record.shift

            if not shift.start_time or not shift.end_time:
                continue

            check_in_dt = datetime.combine(record.date, record.check_in_time)
            check_out_dt = datetime.combine(record.date, record.check_out_time)

            shift_start_dt = datetime.combine(record.date, shift.start_time)
            shift_end_dt = datetime.combine(record.date, shift.end_time)

            # 🔥 Handle overnight shifts
            if shift_end_dt <= shift_start_dt:
                shift_end_dt += timedelta(days=1)

            if check_out_dt <= check_in_dt:
                check_out_dt += timedelta(days=1)

            break_duration = shift.break_duration or timedelta()

            expected_work_duration = shift_end_dt - shift_start_dt - break_duration
            actual_work_duration = check_out_dt - check_in_dt

            late_check_in = check_in_dt > shift_start_dt
            early_check_out = check_out_dt < shift_end_dt
            less_working_hours = actual_work_duration < expected_work_duration

            if late_check_in or early_check_out or less_working_hours:
                result.append({
                    "employee_id": record.employee.id,
                    "employee_name": f"{record.employee.emp_first_name} {record.employee.emp_last_name}",
                    "date": record.date,
                    "check_in_time": record.check_in_time,
                    "check_out_time": record.check_out_time,
                    "shift_start_time": shift.start_time,
                    "shift_end_time": shift.end_time,
                    "expected_work_duration": str(expected_work_duration),
                    "actual_work_duration": str(actual_work_duration),
                    "late_check_in": late_check_in,
                    "early_check_out": early_check_out,
                    "less_working_hours": less_working_hours
                })

        return Response(result, status=200)
RECHECK_WAITING = '__waiting__'   # v1.67.16: a recheck HR asked for, not answered yet


class AttendanceRecheckViewSet(viewsets.ModelViewSet):
    queryset = AttendanceRecheck.objects.select_related('attendance__employee').all()   # v1.62.10 (item 171): names in the list
    serializer_class = AttendanceRecheckSerializer
    @staticmethod
    def parse_date(date_string):
        try:
            # Parse the date from string to a datetime.date object
            return datetime.strptime(date_string, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None
    @action(detail=False, methods=['post'])
    def recheck_location(self, request):
        emp_id = request.data.get("employee")
        date_str = request.data.get("date")

        lat = request.data.get("lat")
        lng = request.data.get("lng")
        location_name = request.data.get("location")

        if not all([emp_id, lat, lng, location_name]):
            return Response(
                {"detail": "Employee, latitude, longitude and location are required"},
                status=400
            )

        date = self.parse_date(date_str) if date_str else _zt_today()

        try:
            attendance = Attendance.objects.get(employee_id=emp_id, date=date)
        except Attendance.DoesNotExist:
            return Response(
                {"detail": "Attendance record not found"},
                status=404
            )

        # ❌ Recheck allowed only AFTER check-in and BEFORE check-out
        if not attendance.check_in_time:
            return Response(
                {"detail": "Employee has not checked in yet"},
                status=400
            )

        if attendance.check_out_time:
            return Response(
                {"detail": "Employee already checked out"},
                status=400
            )

        # v1.67.16 (bug list 11/11 item 4): the answer fills HR's waiting request of that day (made by "+ New recheck")
        recheck = AttendanceRecheck.objects.filter(attendance=attendance, location=RECHECK_WAITING).order_by('-checked_at').first()
        if recheck is not None:
            AttendanceRecheck.objects.filter(pk=recheck.pk).update(lat=lat, lng=lng, location=location_name, checked_at=timezone.now())
            recheck.refresh_from_db()
        else:
            recheck = AttendanceRecheck.objects.create(
                attendance=attendance,
                lat=lat,
                lng=lng,
                location=location_name,
            )

        return Response(
            {
                "status": "Recheck location captured successfully",
                "checked_at": recheck.checked_at,
                "location": recheck.location
            },
            status=200
        )
    
    def send_recheckin_email(self, attendance):
        """v1.62.1 (tester 30-10 item 198): sent through the company's own SMTP settings (Settings › E-mail); before, the
        server's default mail settings were used with the company address as sender, the SMTP server refused it and the
        screen got a Server Error (500). True when sent, False when the employee has no e-mail or no SMTP is set up."""
        from django.core.mail import get_connection
        employee = attendance.employee
        to = employee and (employee.emp_personal_email or getattr(employee, 'emp_company_email', None))
        if not to:
            return False
        config = EmailConfiguration.objects.filter(is_active=True).first()
        if not config or not config.email_host_user:
            return False
        conn = get_connection(host=config.email_host, port=config.email_port, username=config.email_host_user,
                              password=config.email_host_password, use_tls=config.email_use_tls, fail_silently=False, timeout=20)
        name = ' '.join(x for x in [employee.emp_first_name, employee.emp_last_name] if x)
        body = (f"Dear {name},\n\nHR asks you to confirm where you are now: open My attendance (or the mobile app) and press "
                f"Recheck location.\n\nRegards,\nHR Team")
        EmailMessage("Please confirm your location", body, config.email_host_user, [to], connection=conn).send(fail_silently=False)
        return True

    @action(detail=False, methods=['post'], url_path='email')
    def send_email(self, request):
        """Recheck screen "Send": the employee is asked to confirm the location (in-app notification + e-mail when the
        company's SMTP is set up). v1.62.1: never a 500 – a mail problem is said in the answer."""
        import logging
        from Translations.i18n import tr
        # v1.67.19 (access rights field check): any login could ask any employee to confirm the location (an HR task)
        from Chatter.views import has_code
        if not has_code(request, 'add_attendancerecheck', 'change_attendancerecheck', 'change_attendance', 'add_attendance'):
            m = tr('Only HR can ask an employee to confirm the location.')
            return Response({"detail": m, "error": m}, status=status.HTTP_403_FORBIDDEN)
        emp_code = request.data.get("emp_code")
        if not emp_code:
            return Response({"emp_code": [tr("Choose the employee.")], "error": tr("Choose the employee."), "detail": tr("Choose the employee.")}, status=status.HTTP_400_BAD_REQUEST)   # v1.62.10 (item 171): next to the field
        # v1.62.1 (tester 30-10 item 198): the Recheck screen sends the employee's ID (a number) as emp_code –
        # emp_code__iexact=<number> is UPPER(integer) in PostgreSQL → Server Error (500). A code or an ID is accepted.
        base = Attendance.objects.select_related("employee").filter(check_in_time__isnull=False)
        attendance = base.filter(employee__emp_code__iexact=str(emp_code)).order_by("-date").first()
        if attendance is None and str(emp_code).isdigit():
            attendance = base.filter(employee_id=int(emp_code)).order_by("-date").first()
        if not attendance:
            m = tr("The employee has not clocked in.")
            return Response({"emp_code": [m], "error": m, "detail": m}, status=status.HTTP_404_NOT_FOUND)   # v1.62.10 (item 171): next to the field
        e = attendance.employee
        from AccessControl.access import ctx as _ctx
        _c = _ctx(request)
        if not _c.admin and _c.branches is not None and e.emp_branch_id_id not in set(_c.branches):
            m = tr('You can only work with records of your own branches.')
            return Response({"detail": m, "error": m}, status=status.HTTP_403_FORBIDDEN)
        try:
            from zeo.module_helpers import notify
            notify(employee=e, title=tr('Please confirm your location'),
                   message=tr('HR asks you to confirm where you are now: open My attendance and press Recheck location ({0}).', attendance.date.strftime('%d/%m/%Y')),
                   notification_type='attendance', template_type='attendance_recheck')
        except Exception:
            logging.getLogger(__name__).warning('recheck notification not sent', exc_info=True)
        name = ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x)
        try:
            sent = self.send_recheckin_email(attendance)
            note = tr('An e-mail was sent too.') if sent else tr('No e-mail was sent (no e-mail address or the company e-mail settings are not set up).')
        except Exception as x:
            logging.getLogger(__name__).warning('recheck e-mail not sent: %s', x)
            sent, note = False, tr('The e-mail could not be sent – check Settings › E-mail settings.')
        # v1.67.16 (bug list 11/11 item 4): the request is a row of the list ("Waiting for the employee") – before only an answer
        # made a row, so the screen showed nothing after Send. Kept in the existing table (calendars: no new migration).
        req = AttendanceRecheck.objects.filter(attendance=attendance, location=RECHECK_WAITING).first()
        if req is None:
            req = AttendanceRecheck.objects.create(attendance=attendance, lat=0, lng=0, location=RECHECK_WAITING,
                                                   requested_by=request.user if getattr(request.user, 'pk', None) else None)
        msg = tr('{0} was asked to confirm the location.', name) + ' ' + note
        return Response({"message": msg, "detail": msg, "email_sent": sent, "id": req.pk}, status=status.HTTP_200_OK)


class ImportAttendanceViewSet(viewsets.ModelViewSet):
    queryset = Attendance.objects.all()
    serializer_class= ImportAttendanceSerializer
    permission_classes = [AttendancePermission]
    resource_class = AttendanceResource
    parser_classes = (MultiPartParser, FormParser)

    @action(detail=False, methods=['post'])
    def bulk_upload(self, request):
        if 'file' not in request.FILES:
            return Response({"error": "Please provide a file."}, status=400)

        upload_file = request.FILES['file']
        filename = upload_file.name.lower()

        try:
            dataset = Dataset()
            resource = MonthlyAttendanceResource()

            # ---------- EXCEL ----------
            if filename.endswith('.xlsx'):
                dataset.load(upload_file.read(), format='xlsx')

            # ---------- CSV ----------
            elif filename.endswith('.csv'):
                raw = upload_file.read()
                # v1.107.2 (G17): a program or another file renamed .csv was refused with "'utf-8' codec can't decode byte 0x90 …"
                if raw[:2] == b'MZ' or raw[:4] in (b'PK\x03\x04', b'%PDF') or b'\x00' in raw[:2048]:
                    return Response({"error": "This is not a CSV file – save the attendance sheet as CSV (UTF-8) or as Excel (.xlsx) and upload it again."},
                                    status=400)
                try:
                    file_data = raw.decode('utf-8-sig')
                except UnicodeDecodeError:
                    try:
                        file_data = raw.decode('cp1252')
                    except UnicodeDecodeError:
                        return Response({"error": "The file is not readable text – save it as CSV (UTF-8) and upload it again."}, status=400)
                dataset.load(file_data, format='csv')

            else:
                return Response(
                    {"error": "Invalid file format. Only .xlsx and .csv are supported."},
                    status=400
                )

            # ---------- IMPORT ----------
            resource.import_data(dataset, dry_run=False, raise_errors=True)

            return Response({"message": "Monthly attendance imported successfully."})

        except Exception as e:
            return Response({"error": str(e)}, status=400)
        

    @action(detail=False, methods=['get'])
    def download_default_attendance_excel_file(self, request):
        resource = MonthlyAttendanceResource()
        headers = ["Identifier Code", "Year", "Month"]
        for day in range(1, 32):   # v1.107.2 (G17): day 31 too – the template stopped at day 30
            headers.append(f"{day}_In")
            headers.append(f"{day}_Out")

        wb = Workbook()

        black_font = Font(color="000000", bold=True)
        blue_fill = PatternFill(start_color="1E90FF", end_color="1E90FF", fill_type="solid")
        border_style = Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin')
        )

        def style_header_row(ws, max_cols):
            for col in range(1, max_cols + 1):
                cell = ws.cell(row=1, column=col)
                if not cell.value:
                    cell.value = ""
                cell.fill = blue_fill
                cell.font = black_font
                cell.border = border_style
                ws.column_dimensions[cell.column_letter].width = 25
            ws.freeze_panes = "A2"

        # ======================================================
        # Sheet 1: Attendance
        # ======================================================
        ws1 = wb.active
        ws1.title = "Attendance"

        for col_num, header in enumerate(headers, 1):
            ws1.cell(row=1, column=col_num, value=header)

        style_header_row(ws1, max_cols=len(headers))

        # ======================================================
        # Save response
        # ======================================================
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        response = HttpResponse(
            output,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = (
            'attachment; filename="Attendance_BulkUpload_Template.xlsx"'
        )
        return response
    
    @action(detail=False, methods=['get'])
    def download_default_attendance_csv_file(self, request):
        resource = MonthlyAttendanceResource()
        headers = ["Identifier Code", "Year", "Month"]
        for day in range(1, 32):   # v1.107.2 (G17): day 31 too – the template stopped at day 30
            headers.append(f"{day}_In")
            headers.append(f"{day}_Out")

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)

        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = (
            'attachment; filename="Attendance_BulkUpload_Template.csv"'
        )
        return response

class Leave_ReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = LeaveReport.objects.all()
    serializer_class = LeaveReportSerializer
    permission_classes = [LeaveReportPermission] 


    def __init__(self, *args, **kwargs):
        super(Leave_ReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request
    def get_available_fields(self):
        excluded_fields = {'id', 'created_by','created_at'}
        included_emp_master_fields = { 'emp_first_name', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id','emp_branch_id'}
        
        display_names = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "leave_type": "Leave Type",
            "reason": "Reason",
            "status":"Status",
            "approved_by": "Approved Request",
            "applied_on":"Request Date",
            "start_date":"Start Date",
            "end_date": "End Date",
            "document_number": "Document Number",
            "dis_half_day": "Dis Half Day",
            "half_day_period": "Half Day Period",
            "number_of_days": "Number of Days",
            "applied_days":"Applied Days",
            "approved_days":"Approved Days",
            "lv_document":"Leave Document"
           
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name in included_emp_master_fields]
        leave_request_fields = [field.name for field in employee_leave_request._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + leave_request_fields}
        return available_fields

    @action(detail=False, methods=['get'])
    def select_leavereport_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
       
    @action(detail=False, methods=['post'])
    def generate_leave_report(self, request, *args, **kwargs):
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
            
            leavereport = limit_by_branch(request, employee_leave_request.objects.all(), branch_path='employee__emp_branch_id')  # v1.22.0 branch rights
            # documents = self.filter_documents_by_date_range(documents)

            report_data = self.generate_report_data(fields_to_include,leavereport)
            file_path = report_file(file_name, 'LeaveReport')
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format


            LeaveReport.objects.create(file_name=file_name, report_data=report_rel(file_name, 'LeaveReport'))
            return JsonResponse({'status': 'success', 'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],'selected_fields_data': fields_to_include,})
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)

   
    def leave_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if LeaveReport.objects.filter(file_name='leave_std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('leave_std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            leavereport = self._fast(self._scoped(employee_leave_request.objects.all(), 'employee__emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, leavereport)
            file_path = report_file(file_name, 'LeaveReport')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            LeaveReport.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'LeaveReport')}
            )

            print("Standard report generated successfully.")

        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = LeaveReport.objects.get(file_name=self._std_name('leave_std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except LeaveReport.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    def generate_report_data(self, fields_to_include,generalreport):
        column_headings = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "leave_type": "Leave Type",
            "reason": "Reason",
            "status":"Status",
            "approved_by": "Approved Request",
            "applied_on":"Request Date",
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        leave_request_fields = [field.name for field in employee_leave_request._meta.get_fields() if isinstance(field, Field) and field.name != 'id']

        report_data = []
        for document in generalreport:
            general_data = {}
            for field in fields_to_include:
                if field in emp_master_fields:
                    value = getattr(document.employee, field, 'N/A')
                    if isinstance(value, date):
                        value = value.isoformat()
                elif field in leave_request_fields:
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
            report_instance = LeaveReport.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except LeaveReport.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

        # Filter data by date range
        date_filtered_data = [
            row for row in report_data
            if 'applied_on' in row and row['applied_on'] and
            start_date <= datetime.fromisoformat(row['applied_on']) <= end_date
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

        # Save selected fields to session
        request.session['selected_fields'] = selected_fields

        # Fetch date-filtered report data from session
        date_filtered_data = request.session.get('date_filtered_data', [])
        print("previously date filtered ",date_filtered_data)
        
        # If no date-filtered data, attempt to fetch full report
        if not date_filtered_data:
            try:
                report = LeaveReport.objects.get(id=report_id)
                report_file_path = os.path.join(settings.MEDIA_ROOT, report.report_data.name)
                with open(report_file_path, 'r') as file:
                    report_content = json.load(file)
            except LeaveReport.DoesNotExist:
                return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

            date_filtered_data = report_content

        # If no fields are selected for filtration, default to all existing fields in the report
        if not selected_fields:
            if date_filtered_data:
                selected_fields = list(date_filtered_data[0].keys())  # Default to all keys in the first record
            else:
                selected_fields = []  # No data in the report
            
        # Define display names for fields
        column_headings = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "leave_type": "Leave Type",
            "reason": "Reason",
            "status":"Status",
            "approved_by": "Approved Request",
            "applied_on":"Request Date",
        }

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
            'column_headings':column_headings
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

    
class LvApprovalLevelViewset(viewsets.ModelViewSet):
    queryset= LVApprovalWorkflow.objects.all()
    serializer_class= LVApprovalWorkflowSerializer
    permission_classes = [LeaveApprovalLevelsPermission]


class LvCommonWorkflowViewset(viewsets.ModelViewSet):
    queryset=LvCommonWorkflow.objects.all()
    serializer_class=LvCommonWorkflowSerializer
    permission_classes = [LvCommonWorkflowPermission]

class LvRejectionViewset(viewsets.ModelViewSet):
    queryset=LvRejectionReason.objects.all()
    serializer_class=LvRejectionReasonSerializer
    permission_classes = [LvRejectionReasonPermission]
    self_service_actions = {'list', 'retrieve'}   # v1.107.10 (B1079-09) the Reject dialog of every approver lists the reasons

    def get_permissions(self):
        # v1.107.10 (manual QA on 1.107.9): a manager rejecting a leave on Leave approvals could not read the reasons list (403,
        # "Error fetching categories" in the browser) – the reasons HR set up were never offered to managers. Reading the list
        # needs only a sign-in in the company; adding, changing and deleting reasons keep their right.
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            from rest_framework.permissions import IsAuthenticated
            return [IsAuthenticated()]
        return super().get_permissions()

class LvApprovalViewset(viewsets.ModelViewSet):
    queryset=LeaveApproval.objects.all()
    serializer_class=LvApprovalSerializer
    lookup_field = 'pk'

    def create(self, request, *args, **kwargs):
        # v1.62.0 approval steps are made by the leave request and its approval chain; a step posted here had no request and nobody saw it
        return Response({'detail': 'Approval steps are made by the leave request – they cannot be added here.'}, status=status.HTTP_405_METHOD_NOT_ALLOWED)
    def get_queryset(self):
        import json

        queryset = LeaveApproval.objects.select_related(
            'leave_request',
            'leave_request__employee',
            'approver'
        )
        # v1.7.0: compensatory leave steps live here too; without them approve / reject returned 404
        if getattr(self, 'action', None) == 'list':
            queryset = queryset.filter(leave_request__isnull=False)
        else:
            queryset = queryset.filter(Q(leave_request__isnull=False) | Q(compensatory_request__isnull=False))

        user = self.request.user

        if not user.is_authenticated:
            return LeaveApproval.objects.none()

        if not user.is_superuser:
            queryset = queryset.filter(
                Q(approver=user) |
                Q(deligate_to=user, is_deligate=True)
            ).distinct()

        branch_ids = self.request.query_params.get('branch_id')

        if branch_ids:
            try:
                branch_ids = json.loads(branch_ids)

                if not isinstance(branch_ids, list):
                    branch_ids = [branch_ids]

            except Exception:
                branch_ids = branch_ids.strip("[]").split(",")

            branch_ids = [
                int(i) for i in branch_ids if str(i).strip().isdigit()
            ]

            if branch_ids:
                queryset = queryset.filter(
                    leave_request__employee__emp_branch_id__in=branch_ids
                )

        return queryset
                
    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()

        # ✅ SECURITY CHECK
        # v1.10.0: the person it was delegated to may approve too
        delegate_ok = bool(approval.is_deligate and approval.deligate_to_id == request.user.pk)
        if not request.user.is_superuser and approval.approver != request.user and not delegate_ok:
            return Response(
                {"error": "You are not allowed to approve this request."},
                status=status.HTTP_403_FORBIDDEN
            )

        note = request.data.get('note')
        approved_days = request.data.get('approved_days')

        if approved_days not in [None, ""]:
            try:
                approved_days = float(approved_days)
            except ValueError:
                return Response(
                    {"error": "Invalid value for approved_days"},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            approved_days = None

        try:
            from LeavePolicy.paid_period import deciding
            with deciding(request):   # v1.62.5 (item 19): last approval on days whose salary is already paid
                approval.approve(note=note, approved_days=approved_days)
        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'status': 'approved',
            'note': note,
            'approved_days': approved_days
        }, status=status.HTTP_200_OK)

    
    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()

        # ✅ SECURITY CHECK
        delegate_ok = bool(approval.is_deligate and approval.deligate_to_id == request.user.pk)
        if not request.user.is_superuser and approval.approver != request.user and not delegate_ok:
            return Response(
                {"error": "You are not allowed to reject this request."},
                status=status.HTTP_403_FORBIDDEN
            )

        note = request.data.get('note')
        rejection_reason = request.data.get('rejection_reason')

        if not rejection_reason:
            raise ValidationError("Rejection reason is required.")

        approval.reject(rejection_reason=rejection_reason, note=note)

        return Response(
            {
                'status': 'rejected',
                'note': note,
                'rejection_reason': rejection_reason
            },
            status=status.HTTP_200_OK
        )
    # Custom action to get grouped leave approvals
    @action(detail=False, methods=['get'])
    def grouped_approvals(self, request):
        approvals = LeaveApproval.objects.select_related('leave_request', 'compensatory_request', 'approver').order_by('leave_request', 'level')
        if not request.user.is_superuser:
            # v1.73.19 (item 5): the steps of the requests the user approves (or was delegated) – it listed every approval of the company
            from AccessControl.access import ctx as _ctx
            if not getattr(_ctx(request), 'admin', False):
                mine = LeaveApproval.objects.filter(Q(approver=request.user) | Q(deligate_to=request.user, is_deligate=True))
                approvals = approvals.filter(Q(leave_request_id__in=mine.exclude(leave_request__isnull=True).values('leave_request_id'))
                                             | Q(compensatory_request_id__in=mine.exclude(compensatory_request__isnull=True).values('compensatory_request_id')))

        # Group approvals by leave_request or compensatory_request
        grouped_approvals = defaultdict(list)
        for approval in approvals:
            if approval.leave_request:
                request_id = f"LeaveRequest-{approval.leave_request.id}"
            elif approval.compensatory_request:
                request_id = f"CompensatoryRequest-{approval.compensatory_request.id}"
            else:
                # Skip approvals without any associated request
                continue

            grouped_approvals[request_id].append({
                'id': approval.id,
                'role': getattr(approval, 'role', None),   # v1.24.0: the field was removed from the model (was a 500)
                'level': approval.level,
                'status': approval.status,
                'note': approval.note,
                'created_at': approval.created_at,
                'updated_at': approval.updated_at,
                'approver': approval.approver.username,
                'rejection_reason': approval.rejection_reason or None,   # v1.24.0: a text field now
            })

        # Format data to a list of dictionaries
        response_data = [
            {
                'request_id': request_id,
                'approvals': levels
            }
            for request_id, levels in grouped_approvals.items()
        ]

        return Response(response_data, status=status.HTTP_200_OK)
    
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

        if delegate_user.email:

            subject = "Delegation Assigned"

            message = f"""
                Delegation Assigned

                Hello {delegate_user.get_username() or delegate_user.username},

                You have been assigned a new delegation request.

                REQUEST DETAILS
                _________________

                Document Number : {approval.leave_request.document_number}
                Employee        : {approval.leave_request.employee}
                Request Type    : {approval.leave_request.leave_type}
                Status          : {approval.leave_request.status}

                Please review the request and send your response to the original approver.

                Thank You.
                """

            send_mail(
                subject,
                message,
                None,
                [delegate_user.email],
                fail_silently=True,   # v1.62.1: best effort (item 203)
            )
            created_notification = send_notification_email(
                user=delegate_user,
                employee=None,
                branch=None,
                title="Delegation Assigned",
                message=f"{approval.approver.username} has delegated request {approval.leave_request.document_number} to you.",
                delegate_user=approval.approver,
                template_type="request_created",
                context={
                    **get_employee_context(approval.leave_request.employee),
                        "doc_number": approval.leave_request.document_number,
                        "request_type": approval.leave_request.leave_type,
                    },
                    email_template_model=LvEmailTemplate,
                    notification_model=LvApprovalNotify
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
                 **get_employee_context(approval.leave_request.employee),
                    "doc_number": approval.leave_request.document_number,
                    "request_type": approval.leave_request.leave_type,
                },
                email_template_model=LvEmailTemplate,
                notification_model=LvApprovalNotify
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })
    
class Lv_Approval_ReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = LeaveApprovalReport.objects.all()
    serializer_class = LvApprovalReportSerializer
    permission_classes = [LeaveApprovalReportPermission]
    
    def __init__(self, *args, **kwargs):
        super(Lv_Approval_ReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): rebuilt when the list is opened (BranchReportMixin.initial)
    def get_available_fields(self):
        excluded_fields = {'id', 'created_by','created_at','updated_at'}
        included_emp_master_fields = { 'emp_first_name', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id','emp_branch_id'}
        
        display_names = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "leave_request": "Leave Request",
            "approver":"Approver",
            "level":"Level",
            "created_at": "Approve/Reject Date",
            "status":"Status",
            "note": "Comments",
            "rejection_reason":"Rejection Reason",
           
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name in included_emp_master_fields]
        leave_approval_fields = [field.name for field in LeaveApproval._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + leave_approval_fields}
        return available_fields

    @action(detail=False, methods=['get'])
    def select_approve_report_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
       
    @action(detail=False, methods=['post'])
    def generate_leave_report(self, request, *args, **kwargs):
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
            
            leavereport = limit_by_branch(request, LeaveApproval.objects.all(), branch_path='leave_request__employee__emp_branch_id')  # v1.22.0 branch rights
            # documents = self.filter_documents_by_date_range(documents)

            report_data = self.generate_report_data(fields_to_include,leavereport)
            file_path = report_file(file_name, 'LeaveApprovalReport')
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format


            LeaveApprovalReport.objects.create(file_name=file_name, report_data=report_rel(file_name, 'LeaveApprovalReport'))
            return JsonResponse({'status': 'success', 'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],'selected_fields_data': fields_to_include,})
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)

   
    def lv_apprvl_std_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if LeaveReport.objects.filter(file_name='lv_approv_std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('lv_approv_std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            leavereport = self._fast(self._scoped(LeaveApproval.objects.all(), 'leave_request__employee__emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, leavereport)
            file_path = report_file(file_name, 'LeaveApprovalReport')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            LeaveApprovalReport.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'LeaveApprovalReport')}
            )

            print("Standard report generated successfully.")

        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = LeaveApprovalReport.objects.get(file_name=self._std_name('lv_approv_std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except LeaveApprovalReport.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    def generate_report_data(self, fields_to_include, generalreport):
        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        leave_approval_fields = [field.name for field in LeaveApproval._meta.get_fields() if isinstance(field, Field) and field.name != 'id']

        report_data = {}

        for document in generalreport:
            leave_request = document.leave_request
            compensatory_request = document.compensatory_request
            request_id = leave_request.id if leave_request else (compensatory_request.id if compensatory_request else 'N/A')

            # Shared information container (one per request_id)
            if request_id not in report_data:
                shared_data = {
                    "request_id": request_id,
                    "approvals": []
                }

                employee = leave_request.employee if leave_request else (compensatory_request.employee if compensatory_request else None)

                for field in fields_to_include:
                    if field in emp_master_fields and employee:
                        shared_data[field] = getattr(employee, field, 'N/A')
                    elif field == 'leave_request' and leave_request:
                        shared_data['leave_request'] = str(leave_request)
                    elif field == 'compensatory_request' and compensatory_request:
                        shared_data['compensatory_request'] = str(compensatory_request)
                
                report_data[request_id] = shared_data

            # Approval-specific info
            approval_data = {}
            approver = document.approver if document.approver else None

            for field in fields_to_include:
                if field in leave_approval_fields:
                    approval_data[field] = getattr(document, field, 'N/A')
                elif field == 'approver' and approver:
                    approval_data['approver'] = approver.username
                elif field == 'rejection_reason' and document.rejection_reason:
                    approval_data['rejection_reason'] = document.rejection_reason.reason_text

            report_data[request_id]["approvals"].append(approval_data)

        return list(report_data.values())
    
    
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
            report_instance = LeaveApprovalReport.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except LeaveApprovalReport.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

        # Filter data by date range
        date_filtered_data = [
            row for row in report_data
            if 'created_at' in row and row['created_at'] and
            start_date <= datetime.fromisoformat(row['created_at']) <= end_date
        ]

        # Save filtered data to Redis cache
        cache_key = f"{tenant_id}_{report_id}_date_filtered_data"
        cache.set(cache_key, date_filtered_data, timeout=None)  # Set timeout as needed

        return JsonResponse({
            'date_filtered_data': date_filtered_data,
            'report_id': report_id,
        })
    

    @action(detail=False, methods=['post'])
    def approval_filter_table(self, request, *args, **kwargs):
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
                report = LeaveApprovalReport.objects.get(id=report_id)
                report_file_path = os.path.join(settings.MEDIA_ROOT, report.report_data.name)
                with open(report_file_path, 'r') as file:
                    report_content = json.load(file)
            except LeaveApprovalReport.DoesNotExist:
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
    def approval_filter_report(self, request, *args, **kwargs):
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

class AttendanceReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = AttendanceReport.objects.all()
    serializer_class = AttendanceReportSerializer
    permission_classes = [AttendanceReportPermission]

    
    
    def __init__(self, *args, **kwargs):
        super(AttendanceReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request
    def get_available_fields(self):
        excluded_fields = {'id', 'created_by'}
        included_emp_master_fields = { 'emp_first_name', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id'}
        
        display_names = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "shift": "Shift",
            "date": "Date",
            "check_in_time":"Check In",
            "check_out_time": "Check Out",
            "total_hours":"Total Hours",
           
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name in included_emp_master_fields]
        attendance_fields = [field.name for field in Attendance._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + attendance_fields}
        return available_fields

    @action(detail=False, methods=['get'])
    def select_attendancereport_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
       
    @action(detail=False, methods=['post'])
    def generate_leave_report(self, request, *args, **kwargs):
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
            
            attendancereport = limit_by_branch(request, Attendance.objects.all(), branch_path='employee__emp_branch_id')  # v1.22.0 branch rights
            # documents = self.filter_documents_by_date_range(documents)

            report_data = self.generate_report_data(fields_to_include,attendancereport)
            file_path = report_file(file_name, 'AttendanceReport')
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format


            AttendanceReport.objects.create(file_name=file_name, report_data=report_rel(file_name, 'AttendanceReport'))
            return JsonResponse({'status': 'success', 'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],'selected_fields_data': fields_to_include,})
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)

   
    def attendance_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if AttendanceReport.objects.filter(file_name='attendance_std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('attendance_std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            attendancereport = self._fast(self._scoped(Attendance.objects.all(), 'employee__emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, attendancereport)
            file_path = report_file(file_name, 'AttendanceReport')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            AttendanceReport.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'AttendanceReport')}
            )

            print("Standard report generated successfully.")

        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = AttendanceReport.objects.get(file_name=self._std_name('attendance_std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except AttendanceReport.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    def generate_report_data(self, fields_to_include,generalreport):
        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        leave_request_fields = [field.name for field in Attendance._meta.get_fields() if isinstance(field, Field) and field.name != 'id']

        report_data = []
        for document in generalreport:
            general_data = {}
            for field in fields_to_include:
                if field in emp_master_fields:
                    value = getattr(document.employee, field, 'N/A')
                    if isinstance(value, date):
                        value = value.isoformat()
                elif field in leave_request_fields:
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
            report_instance = AttendanceReport.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except AttendanceReport.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

        # Filter data by date range
        date_filtered_data = [
            row for row in report_data
            if 'date' in row and row['date'] and
            start_date <= datetime.fromisoformat(row['date']) <= end_date
        ]

        # Save filtered data to Redis cache
        cache_key = f"{tenant_id}_{report_id}_date_filtered_data"
        cache.set(cache_key, date_filtered_data, timeout=None)  # Set timeout as needed

        return JsonResponse({
            'date_filtered_data': date_filtered_data,
            'report_id': report_id,
        })
    

    @action(detail=False, methods=['post'])
    def attendance_filter_table(self, request, *args, **kwargs):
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
                report = AttendanceReport.objects.get(id=report_id)
                report_file_path = os.path.join(settings.MEDIA_ROOT, report.report_data.name)
                with open(report_file_path, 'r') as file:
                    report_content = json.load(file)
            except AttendanceReport.DoesNotExist:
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
    def approval_filter_report(self, request, *args, **kwargs):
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

class LvBalanceReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = lvBalanceReport.objects.all()
    serializer_class = lvBalanceReportSerializer
    permission_classes = [LvBalanceReportPermission]

    

    def __init__(self, *args, **kwargs):
        super(LvBalanceReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request
    def get_available_fields(self):
        excluded_fields = {'id', 'created_by','created_at','updated_at'}
        included_emp_master_fields = { 'emp_first_name', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id','emp_branch_id'}
        
        display_names = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "leave_type": "Leave Type",
            "balance": "Balance",
            "openings":"Openings",
            
           
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name in included_emp_master_fields]
        leave_balance = [field.name for field in emp_leave_balance._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + leave_balance}
        return available_fields

    @action(detail=False, methods=['get'])
    def select_attendancereport_fields(self, request, *args, **kwargs):
        available_fields = self.get_available_fields()
        return Response({'available_fields': available_fields})
       
    @action(detail=False, methods=['post'])
    def generate_leave_report(self, request, *args, **kwargs):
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
            
            attendancereport = limit_by_branch(request, emp_leave_balance.objects.all(), branch_path='employee__emp_branch_id')  # v1.22.0 branch rights
            # documents = self.filter_documents_by_date_range(documents)

            report_data = self.generate_report_data(fields_to_include,attendancereport)
            file_path = report_file(file_name, 'lvBalanceReport')
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format


            lvBalanceReport.objects.create(file_name=file_name, report_data=report_rel(file_name, 'lvBalanceReport'))
            return JsonResponse({'status': 'success', 'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],'selected_fields_data': fields_to_include,})
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)

   
    def lvbalance_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if lvBalanceReport.objects.filter(file_name='lvbalance_std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('lvbalance_std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            lvbalancereport = self._fast(self._scoped(emp_leave_balance.objects.all(), 'employee__emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, lvbalancereport)
            file_path = report_file(file_name, 'lvBalanceReport')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            lvBalanceReport.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'lvBalanceReport')}
            )

            print("Standard report generated successfully.")

        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = lvBalanceReport.objects.get(file_name=self._std_name('lvbalance_std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except lvBalanceReport.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    def generate_report_data(self, fields_to_include,generalreport):
        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        leave_request_fields = [field.name for field in emp_leave_balance._meta.get_fields() if isinstance(field, Field) and field.name != 'id']

        report_data = []
        for document in generalreport:
            general_data = {}
            for field in fields_to_include:
                if field in emp_master_fields:
                    value = getattr(document.employee, field, 'N/A')
                    if isinstance(value, date):
                        value = value.isoformat()
                elif field in leave_request_fields:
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
        report_id = request.GET.get('report_id')

        return Response({
            'available_fields': available_fields,
            'selected_fields': selected_fields,
            'report_id': report_id
        })

    @csrf_exempt
    @action(detail=False, methods=['post'])
    def generate_balance_filter_table(self, request, *args, **kwargs):
        
        selected_fields = _qlist(getattr(request, 'data', request.POST), 'selected_fields')
        report_id = request.POST.get('report_id')

        try:
            report = lvBalanceReport.objects.get(id=report_id)
            report_file_path = os.path.join(settings.MEDIA_ROOT, report.report_data.name)
            with open(report_file_path, 'r') as file:
                report_content = json.load(file)
        except lvBalanceReport.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

        if not selected_fields:
            selected_fields = list(report_content[0].keys()) if report_content else []

        balances = limit_by_branch(request, emp_leave_balance.objects.all(), branch_path='employee__emp_branch_id')  # v1.22.0 branch rights
        unique_values = self.get_unique_values_for_fields(balances, selected_fields, report_content)

        processed_unique_values = {
            field: {'values': values} for field, values in unique_values.items()
        }

        return JsonResponse({
            'selected_fields': selected_fields,
            'report_id': report_id,
            'report_content': report_content,
            'unique_values': processed_unique_values,
        })

    def get_unique_values_for_fields(self, balances, selected_fields, report_content):
        """
        Extract unique values for the selected fields.
        """
        unique_values = {field: set() for field in selected_fields}

        for record in report_content:
            for field in selected_fields:
                if field in record:
                    unique_values[field].add(_hv(record[field]))

        for balance in balances:
            for field in selected_fields:
                if hasattr(balance, field):
                    value = getattr(balance, field, None)
                    if value is not None:
                        unique_values[field].add(_hv(value))

        return {field: list(values) for field, values in unique_values.items()}

    @csrf_exempt
    @action(detail=False, methods=['post'])
    def filter_existing_report(self, request, *args, **kwargs):
        
        report_id = request.data.get('report_id')
        if not report_id:
            return HttpResponse('Report ID is missing', status=400)

        try:
            report_instance = lvBalanceReport.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except (lvBalanceReport.DoesNotExist, json.JSONDecodeError) as e:
            return HttpResponse(f'Report not found or invalid JSON: {str(e)}', status=404)

        selected_fields = [key for key in request.data.keys() if key != 'report_id']
        # v1.107.23 (P3 error log): a JSON request answered 500 ("'dict' object has no attribute 'getlist'") – form data or JSON
        filter_criteria = {field: _qlist(request.data, field) for field in selected_fields if _qlist(request.data, field)}

        filtered_data = [
            row for row in report_data
            if self.match_filter_criteria(row, filter_criteria)
        ]

        request.session['filtered_data'] = filtered_data
        request.session.modified = True

        return JsonResponse({
            'filtered_data': filtered_data,
            'report_id': report_id,
        })

    def match_filter_criteria(self, row_data, filter_criteria):
        
        for field, values in filter_criteria.items():
            row_value = row_data.get(field)
            if row_value is None or str(row_value).strip() not in values:
                return False
        return True
class CompensatoryLeaveAllocationviewset(viewsets.ModelViewSet):
    queryset = CompensatoryLeaveAllocation.objects.all()
    serializer_class = CompensatoryLeaveAllocationSerializer
    # permission_classes = [CompensatoryLeaveAllocationPermission]
    @action(detail=True, methods=['post'])
    def allocate(self, request, pk=None):

        allocation = self.get_object()

        if allocation.is_allocated:
            return Response(
                {"error": "Already allocated"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # v1.11.0: rights check (there was none), a compensatory type for every branch counts, ledger line, days from the allocation
        from Chatter.views import has_code
        if not has_code(request, 'change_compensatoryleaveallocation', 'add_emp_leave_balance', 'change_emp_leave_balance'):
            return Response({"error": "You may not allocate compensatory leave."}, status=status.HTTP_403_FORBIDDEN)
        from LeavePolicy.compoff import comp_type, credit
        comp_leave_type = comp_type(allocation.employee)

        if not comp_leave_type:
            return Response(
                {"error": "Compensatory leave type not found"},
                status=status.HTTP_400_BAD_REQUEST
            )

        with transaction.atomic():
            days = float(request.data.get('credited_days') or allocation.credited_days or 0)
            if days <= 0:
                return Response({"error": "Days to credit must be more than 0."}, status=status.HTTP_400_BAD_REQUEST)
            allocation.credited_days = days
            credit(allocation.employee, days, ref=allocation, user_id=request.user.pk,
                   note=f'Compensatory off: {allocation.reason}'[:255])

            allocation.attendances.update(
                is_compensated=True
            )

            allocation.is_allocated = True
            allocation.save()

        return Response({
            "message": "Compensatory leave allocated successfully"
        })
class CompensatoryLeaveRequestviewset(viewsets.ModelViewSet):
    queryset = CompensatoryLeaveRequest.objects.all()
    serializer_class = CompensatoryLeaveRequestSerializer
    permission_classes = [CompensatoryLeaveRequestPermission]

    # v1.107.2 (QA 14): an employee could not claim a day worked on a weekend / holiday from self service (403 for every
    # employee). Without the HR rights the employee now sees and raises only their own work requests, which stay pending
    # until HR decides; nobody decides their own request.
    def _hr(self, request):
        try:
            return CompensatoryLeaveRequestPermission().has_permission(request, self)
        except Exception:
            return False

    def _me(self, request):
        from SelfService.services import my_employee
        return my_employee(request)

    def get_permissions(self):
        return [IsAuthenticated()]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if self._hr(request):
            return
        if self.action in ('approve', 'reject', 'update', 'partial_update', 'destroy') or self._me(request) is None:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('You may not decide or change compensatory work requests.')

    def get_queryset(self):
        qs = super().get_queryset().select_related('employee')
        if not self._hr(self.request):
            me = self._me(self.request)
            return qs.filter(employee=me) if me is not None else qs.none()
        try:   # branch rights of the HR user
            from AccessControl.access import allowed_branches
            mine = allowed_branches(self.request)
            if mine is not None:
                qs = qs.filter(employee__emp_branch_id__in=mine)
        except Exception:
            pass
        return qs

    def create(self, request, *args, **kwargs):
        if not self._hr(request):
            me = self._me(request)
            data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
            if str(data.get('employee') or me.pk) != str(me.pk):
                return Response({'detail': 'You can only raise requests for yourself.'}, status=status.HTTP_403_FORBIDDEN)
            wd = str(data.get('work_date') or '')
            try:
                wdd = datetime.strptime(wd, '%Y-%m-%d').date()
            except ValueError:
                return Response({'work_date': ['Enter the day you worked (YYYY-MM-DD).']}, status=status.HTTP_400_BAD_REQUEST)
            today = timezone.localdate()
            if wdd > today:
                return Response({'work_date': ['The day you worked cannot be in the future.']}, status=status.HTTP_400_BAD_REQUEST)
            if (today - wdd).days > 90:
                return Response({'work_date': ['Claim a worked day within 90 days.']}, status=status.HTTP_400_BAD_REQUEST)
            if CompensatoryLeaveRequest.objects.filter(employee=me, work_date=wdd).exclude(status='rejected').exists():
                return Response({'work_date': ['You already claimed this day.']}, status=status.HTTP_400_BAD_REQUEST)
            if not str(data.get('reason') or '').strip():
                return Response({'reason': ['Say what you worked on.']}, status=status.HTTP_400_BAD_REQUEST)
            data['employee'] = me.pk; data['status'] = 'pending'; data['request_type'] = 'work_request'
            ser = self.get_serializer(data=data)
            ser.is_valid(raise_exception=True)
            ser.save(created_by=request.user)
            return Response(ser.data, status=status.HTTP_201_CREATED)
        return super().create(request, *args, **kwargs)

    # v1.73.4: the compensatory work requests had no screen to approve them (the requests imported from a file stayed
    # pending); Leave › Compensatory work requests approves / rejects here – an approved request credits the day (model save)
    def _decide(self, request, to):
        obj = self.get_object()
        if (obj.status or '').lower() != 'pending':
            return Response({'detail': 'This request is already decided.'}, status=status.HTTP_400_BAD_REQUEST)
        me = self._me(request)
        if me is not None and obj.employee_id == me.pk and not getattr(request.user, 'is_superuser', False):   # v1.107.2
            return Response({'detail': 'You cannot decide your own request.'}, status=status.HTTP_403_FORBIDDEN)
        obj.status = to
        obj.save()
        return Response(self.get_serializer(obj).data)

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        return self._decide(request, 'approved')

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        return self._decide(request, 'rejected')

class CompensatoryLeaveBalancetviewset(viewsets.ModelViewSet):
    queryset = CompensatoryLeaveBalance.objects.all()
    serializer_class = CompensatoryLeaveBalanceSerializer
    permission_classes = [CompensatoryLeaveBalancePermission]

class CompensatoryLeaveTransactionviewset(viewsets.ModelViewSet):
    queryset = CompensatoryLeaveTransaction.objects.all()
    serializer_class = CompensatoryLeaveTransactionSerializer 
    permission_classes = [CompensatoryLeaveTransactionPermission]

class EmployeeYearlyCalendarViewset(viewsets.ModelViewSet):
    queryset = EmployeeYearlyCalendar.objects.all()
    serializer_class = EmployeeYearlyCalendarSerializer
    permission_classes = [EmployeeYearlyCalendarPermission]

class EmpOpeningsBlkupldViewSet(viewsets.ModelViewSet):
    queryset = emp_leave_balance.objects.all()
    serializer_class = EmpOpeningsBlkupldSerializer

    @action(detail=False, methods=['post'])
    def bulk_upload(self, request):

        # ==========================================
        # CHECK FILE
        # ==========================================

        if 'file' not in request.FILES:

            return Response(
                {
                    "error": "Please provide a file."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        upload_file = request.FILES['file']
        file_name = upload_file.name.lower()

        try:

            # ==========================================
            # READ EXCEL / CSV
            # ==========================================

            if file_name.endswith('.xlsx'):

                dataset = XLSX().create_dataset(
                    upload_file.read()
                )

            elif file_name.endswith('.csv'):

                dataset = CSV().create_dataset(
                    upload_file.read().decode('utf-8-sig')
                )

            else:

                return Response(
                    {
                        "error": (
                            "Invalid file format. "
                            "Only .xlsx and .csv are supported."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            # ==========================================
            # COUNTERS
            # ==========================================

            updated_count = 0
            created_count = 0
            not_applicable_count = 0

            errors = []

            # ==========================================
            # TRANSACTION
            # ==========================================

            with transaction.atomic():

                for row_idx, row in enumerate(
                    dataset.dict,
                    start=2
                ):

                    try:

                        # ==================================
                        # READ VALUES
                        # ==================================

                        emp_code = str(
                            row.get('Employee Code') or ''
                        ).strip()

                        leave_type_name = str(
                            row.get('Leave Type') or ''
                        ).strip()

                        openings_value = row.get('Openings')

                        # ==================================
                        # EMPLOYEE CODE
                        # ==================================

                        if not emp_code:

                            raise ValidationError(
                                "Employee Code is required."
                            )

                        try:

                            employee = emp_master.objects.get(
                                emp_code=emp_code
                            )

                        except emp_master.DoesNotExist:

                            raise ValidationError(
                                f"Employee with code "
                                f"'{emp_code}' does not exist."
                            )

                        # ==================================
                        # LEAVE TYPE
                        # ==================================

                        if not leave_type_name:

                            raise ValidationError(
                                "Leave Type is required."
                            )

                        try:

                            leave_type_obj = (
                                leave_type.objects.get(
                                    name=leave_type_name
                                )
                            )

                        except leave_type.DoesNotExist:

                            raise ValidationError(
                                f"Leave Type "
                                f"'{leave_type_name}' does not exist."
                            )

                        except leave_type.MultipleObjectsReturned:

                            raise ValidationError(
                                f"Multiple Leave Types found "
                                f"with name '{leave_type_name}'."
                            )

                        # ==================================
                        # GET / CREATE BALANCE
                        # ==================================

                        leave_balance, created = (
                            get_or_create_applicable_leave_balance(
                                employee=employee,
                                leave_type_instance=leave_type_obj
                            )
                        )

                        # ==================================
                        # NOT APPLICABLE
                        # ==================================

                        if leave_balance is None:

                            not_applicable_count += 1

                            errors.append(
                                f"Row {row_idx}: Leave type "
                                f"'{leave_type_name}' is not "
                                f"applicable for employee "
                                f"'{emp_code}'."
                            )

                            continue

                        # ==================================
                        # COUNT CREATED RECORD
                        # ==================================

                        if created:
                            created_count += 1

                        else:
                            updated_count += 1

                        # ==================================
                        # OPENINGS
                        # ==================================

                        if openings_value in [None, '']:

                            openings = Decimal('0')

                        else:

                            try:

                                openings = Decimal(
                                    str(openings_value).strip()
                                )

                            except Exception:

                                raise ValidationError(
                                    f"Invalid Openings value "
                                    f"'{openings_value}'."
                                )

                        # ==================================
                        # APPLY OPENINGS
                        # ==================================

                        leave_balance.openings = float(
                            openings
                        )

                        leave_balance.apply_openings()

                    except ValidationError as e:

                        errors.append(
                            f"Row {row_idx}: {str(e)}"
                        )

                    except Exception as e:

                        errors.append(
                            f"Row {row_idx}: "
                            f"Error processing employee "
                            f"'{row.get('Employee Code')}': "
                            f"{str(e)}"
                        )

            # ==========================================
            # RESPONSE WITH ERRORS
            # ==========================================

            if errors:

                return Response(
                    {
                        "message": (
                            "Bulk upload completed with errors."
                        ),
                        "created": created_count,
                        "updated": updated_count,
                        "not_applicable": not_applicable_count,
                        "errors": errors
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            # ==========================================
            # SUCCESS
            # ==========================================

            return Response(
                {
                    "message": "Records updated successfully.",
                    "created": created_count,
                    "updated": updated_count,
                    "not_applicable": not_applicable_count
                },
                status=status.HTTP_200_OK
            )

        except Exception as e:

            return Response(
                {
                    "error": str(e)
                },
                status=status.HTTP_400_BAD_REQUEST
            )
    @action(detail=False, methods=['get'])
    def download_default_excel_file(self, request):
        resource =EmployeeOpenBalanceResource()
        headers = [field.column_name for field in resource.fields.values()]
        wb = Workbook()

        # ======== Common Styles ========
        black_font = Font(color="000000", bold=True)
        blue_fill = PatternFill(start_color="1E90FF", end_color="1E90FF", fill_type="solid")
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
        # Sheet 1: SalaryComponent
        # ======================================================
        ws1 = wb.active
        ws1.title = "Leave Balance Openings"
        for col_num, header in enumerate(headers, 1):
            ws1.cell(row=1, column=col_num, value=header)

        style_header_row(ws1, max_cols=len(headers))
         # ======================================================
        # Save response
        # ======================================================
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        response = HttpResponse(
            output,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = (
            'attachment; filename="Leavebalance_BulkUpload_Template.xlsx"'
        )
        return response
    
    @action(detail=False, methods=['get'])
    def download_default_csv_file(self, request):
        resource = EmployeeOpenBalanceResource()
        headers = [field.column_name for field in resource.fields.values()]
        
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)  # only headers, no data

        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="Leavebalance_Template.csv"'
        return response

class ApplyOpeningsAPIView(APIView):
    def post(self, request, *args, **kwargs):
        leave_balance_id = request.data.get('leave_balance_id')
        openings = request.data.get('openings')

        if leave_balance_id is None or openings is None:
            return Response({'error': 'Missing required fields.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            leave_balance = emp_leave_balance.objects.get(id=leave_balance_id)
        except emp_leave_balance.DoesNotExist:
            return Response({'error': 'Leave balance not found for given ID.'}, status=status.HTTP_404_NOT_FOUND)

        # Update the openings and balance
        leave_balance.openings = openings
        leave_balance.balance = (leave_balance.balance or 0) + openings  # in case balance is None
        leave_balance.save()

        return Response({'success': 'Openings applied successfully.'}, status=status.HTTP_200_OK)
class EmployeeRejoiningViewset(viewsets.ModelViewSet):
    queryset = EmployeeRejoining.objects.all()
    serializer_class = EmployeeRejoiningSerializer

    # v1.107.2 (QA 14): an employee could record a return for a leave that had not started yet, link a rejoin to another
    # employee's leave and choose which balance to take unpaid days from. The employee now records only their own return,
    # on or after the first day of their approved leave and not in the future; HR changes, deletes and deducts.
    def _hr(self, request):
        try:
            from AccessControl.access import ctx
            c = ctx(request)
            return bool(c.admin or c.model_right('change', EmployeeRejoining))
        except Exception:
            return bool(getattr(request.user, 'is_superuser', False))

    def get_queryset(self):
        qs = super().get_queryset().select_related('employee', 'leave_request')
        if self._hr(self.request):
            return qs
        from SelfService.services import my_employee
        me = my_employee(self.request)
        return qs.filter(employee=me) if me is not None else qs.none()

    def create(self, request, *args, **kwargs):
        from SelfService.services import my_employee
        hr = self._hr(request)
        me = my_employee(request)
        lr = employee_leave_request.objects.filter(pk=request.data.get('leave_request')).select_related('employee').first()
        if lr is None:
            return Response({'leave_request': ['Choose the leave you are back from.']}, status=status.HTTP_400_BAD_REQUEST)
        emp_id = request.data.get('employee') or lr.employee_id
        if str(emp_id) != str(lr.employee_id):
            return Response({'leave_request': ['This leave belongs to another employee.']}, status=status.HTTP_400_BAD_REQUEST)
        if not hr and (me is None or lr.employee_id != me.pk):
            return Response({'detail': 'You can only record your own return from leave.'}, status=status.HTTP_403_FORBIDDEN)
        if (lr.status or '').lower() != 'approved':
            return Response({'leave_request': ['Only an approved leave can be closed with a return to work.']}, status=status.HTTP_400_BAD_REQUEST)
        if EmployeeRejoining.objects.filter(leave_request=lr).exists():
            return Response({'leave_request': ['Your return from this leave is already recorded.']}, status=status.HTTP_400_BAD_REQUEST)
        try:
            rd = datetime.strptime(str(request.data.get('rejoining_date') or ''), '%Y-%m-%d').date()
        except ValueError:
            return Response({'rejoining_date': ['Enter the day you were back at work (YYYY-MM-DD).']}, status=status.HTTP_400_BAD_REQUEST)
        if rd < lr.start_date:
            return Response({'rejoining_date': ['The return date cannot be before the leave started.']}, status=status.HTTP_400_BAD_REQUEST)
        if rd > timezone.localdate():
            return Response({'rejoining_date': ['You can record your return on the day you are back, not before.']}, status=status.HTTP_400_BAD_REQUEST)
        data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        data['employee'] = lr.employee_id
        if not hr:
            for k in ('deduct_from_leave_type', 'deducted', 'unpaid_leave_days'):
                data.pop(k, None)
        ser = self.get_serializer(data=data)
        ser.is_valid(raise_exception=True)
        ser.save(created_by=request.user)
        return Response(ser.data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], url_path='my-open')
    def my_open(self, request):
        """v1.107.2 self service › Back from leave: my approved leaves that have started and have no return recorded."""
        from SelfService.services import my_employee
        me = my_employee(request)
        if me is None:
            return Response({'rows': []})
        done = EmployeeRejoining.objects.filter(employee=me).values_list('leave_request_id', flat=True)
        qs = (employee_leave_request.objects.filter(employee=me, status='approved', start_date__lte=timezone.localdate())
              .exclude(pk__in=list(done)).select_related('leave_type').order_by('-start_date')[:20])
        return Response({'rows': [{'id': l.pk, 'number': l.document_number, 'leave_type': getattr(l.leave_type, 'name', ''),
                                   'start_date': l.start_date, 'end_date': l.end_date} for l in qs]})

    def update(self, request, *args, **kwargs):
        if not self._hr(request):
            return Response({'detail': 'Only HR can change a recorded return.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        if not self._hr(request):
            return Response({'detail': 'Only HR can delete a recorded return.'}, status=status.HTTP_403_FORBIDDEN)
        return super().destroy(request, *args, **kwargs)
    @action(detail=True, methods=['post'], url_path='deduct-leave-balance')
    def deduct_leave_balance(self, request, pk=None):
        """
        Custom action to choose from which leave type unpaid days should be deducted.
        """
        if not self._hr(request):   # v1.107.2 HR decides which balance pays the extra days
            return Response({'error': 'Only HR can deduct the extra days from a leave balance.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            rejoining = self.get_object()
            deduct_from_leave_type = request.data.get('deduct_from_leave_type')

            if not deduct_from_leave_type:
                return Response({"error": "leave_type_id is required."}, status=status.HTTP_400_BAD_REQUEST)

            if rejoining.deducted:
                return Response({"error": "Leave balance already deducted for this rejoining."}, status=status.HTTP_400_BAD_REQUEST)

            # Get employee leave balance
            leave_balance, _ = emp_leave_balance.objects.get_or_create(
                employee=rejoining.employee,
                leave_type_id=deduct_from_leave_type
            )

            unpaid_days = rejoining.unpaid_leave_days

            if leave_balance.balance < unpaid_days:
                return Response({"error": "Not enough balance in the selected leave type."}, status=status.HTTP_400_BAD_REQUEST)

            # Deduct unpaid days
            old_balance = leave_balance.balance
            leave_balance.balance -= unpaid_days
            leave_balance.save()

            # Update rejoining record
            rejoining.deduct_from_leave_type_id = deduct_from_leave_type
            rejoining.deducted = True
            rejoining.save()

            return Response({
                "message": "Leave balance deducted successfully.",
                "employee": rejoining.employee.emp_first_name,
                "unpaid_days": unpaid_days,
                "old_balance": old_balance,
                "new_balance": leave_balance.balance
            }, status=status.HTTP_200_OK)

        except EmployeeRejoining.DoesNotExist:
            return Response({"error": "Rejoining record not found."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
class ImmediateRejectAPIView(APIView):
    """
    API for users with special permissions to immediately reject an approved leave request by document number.
    """
    # permission_classes = [IsAuthenticated]  # Later you can add custom permission here

    def post(self, request, *args, **kwargs):
        document_number = request.data.get('document_number')
        rejection_reason = request.data.get('rejection_reason')
        note = request.data.get('note')

        if not document_number:
            return Response({'error': 'document_number is required.'}, status=status.HTTP_400_BAD_REQUEST)

        if not rejection_reason:
            return Response({'error': 'rejection_reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            leave_request = employee_leave_request.objects.get(document_number=document_number)
        except employee_leave_request.DoesNotExist:
            return Response({'error': 'Leave request not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Find the approved LeaveApproval for this leave request
        approval = LeaveApproval.objects.filter(
            leave_request=leave_request,
            status=LeaveApproval.APPROVED
        ).first()

        # v1.15.1: a leave approved without approval steps (no workflow, or settled by HR on rejoining) can be cancelled too
        if not approval and leave_request.status != 'approved':
            return Response({'error': 'No approved leave request found for this document number.'}, status=status.HTTP_400_BAD_REQUEST)

        # v1.10.0: only users with the leave cancellation right (or company admins) may cancel an approved leave
        from Chatter.views import has_code
        if not has_code(request, 'add_lv_cancellation', 'delete_lv_cancellation'):
            return Response({'error': 'You may not cancel approved leave.'}, status=status.HTTP_403_FORBIDDEN)

        # v1.62.5 (item 19): one step – a cancellation refused because the salary of its days is already paid changes nothing
        from LeavePolicy.paid_period import deciding
        with transaction.atomic(), deciding(request):
            # Perform rejection
            if approval:
                approval.status = LeaveApproval.REJECTED
                approval.rejection_reason = rejection_reason
                approval.note = note
                approval.save()

            # Also change the employee_leave_request status to REJECTED
            # leave_request.status = employee_leave_request.status='rejected'
            leave_request.status = 'cancelled'   # v1.65.0 (item 83): an approved leave cancelled has its own status (was 'rejected')
            leave_request.save()

            # Restore leave balance
            leave_request.restore_leave_balance()

        return Response(
            {
                'status': 'rejected_immediately',
                'document_number': document_number,
                'leave_approval_id': approval.id if approval else None,
                'leave_request_id': leave_request.id
            },
            status=status.HTTP_200_OK
        )
class EmployeeAttendanceSummaryAPIView(APIView):
    def get(self, request):
        month = int(request.query_params.get("month", _zt_today().month))
        year = int(request.query_params.get("year", _zt_today().year))

        start_date = date(year, month, 1)
        end_date = start_date + relativedelta(months=1) - relativedelta(days=1)

        summaries = []

        # You can apply filters here if needed (e.g., by branch, department, etc.)
        all_employees = limit_by_branch(request, emp_master.objects.all(), branch_path='emp_branch_id')  # v1.22.0 branch rights
        from zeo.paging import page_of, respond   # v1.106.17 ?page= / ?page_size= (1,500 employees took 69 s in one answer)
        all_employees, _page_headers = page_of(request, all_employees.order_by('id'))

        # for employee in all_employees:
        #     summary_data = get_attendance_summary(employee, start_date, end_date)
        #     serializer = AttendanceSummarySerializer(summary_data)

        #     # Include employee info with the summary
        #     summaries.append({
        #         # "employee_id": employee.id,
        #         "employee_name": f"{employee.emp_code}",
        #         "attendance_summary": serializer.data
        #     })
        #     return Response(serializer.data)
        for employee in all_employees:
            summary_data = get_attendance_summary(employee, start_date, end_date)
            
            if summary_data is None:
                continue  # or handle the case differently

            serializer = AttendanceSummarySerializer(summary_data)

            summaries.append({
                "employee_id": employee.id,
                "employee_name": f"{employee.emp_first_name}",
                "attendance_summary": serializer.data
            })
        return respond(summaries, _page_headers)

class MonthwiseAccrualSimulationView(APIView):
    def get(self, request, format=None):
        employee_id = request.query_params.get("employee_id")
        year = int(request.query_params.get("year", datetime.now().year))

        if not employee_id:
            return Response({"error": "employee_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            employee = emp_master.objects.get(id=employee_id)
        except emp_master.DoesNotExist:
            return Response({"error": "Employee not found"}, status=status.HTTP_404_NOT_FOUND)

        today = _zt_today()
        start_date = datetime(year, 1, 1).date()

        entitlements = leave_entitlement.objects.filter(accrual=True).order_by("leave_type", "min_experience")
        all_leave_types = leave_type.objects.all()

        # Select the best entitlement per leave type
        leave_type_entitlements = {}
        for entitlement in entitlements:
            lt = entitlement.leave_type

            base_date = (
                employee.emp_joined_date
                if entitlement.effective_after_from == "date_of_joining"
                else employee.emp_date_of_confirmation
            )
            if not base_date:
                continue

            experience = relativedelta(today, base_date)
            experience_months = experience.years * 12 + experience.months

            min_exp_months = (
                entitlement.min_experience * 12
                if entitlement.effective_after_unit == "years"
                else entitlement.min_experience
            )

            if experience_months >= min_exp_months and (
                lt not in leave_type_entitlements or
                min_exp_months > leave_type_entitlements[lt]["experience"]
            ):
                leave_type_entitlements[lt] = {
                    "entitlement": entitlement,
                    "experience": min_exp_months
                }

        accrual_summary = []

        for lt in all_leave_types:
            entitlement_info = leave_type_entitlements.get(lt)
            accrual_rate = 0
            frequency = None

            if entitlement_info:
                best_entitlement = entitlement_info["entitlement"]
                accrual_rate = best_entitlement.accrual_rate
                frequency = best_entitlement.accrual_frequency

            try:
                balance_obj = emp_leave_balance.objects.get(employee=employee, leave_type=lt)
                existing_balance = balance_obj.balance
            except emp_leave_balance.DoesNotExist:
                existing_balance = 0

            monthly_accruals = []
            accrued_sum = 0

            if frequency == "months" and accrual_rate > 0:
                for i in range(12):
                    accrual_month = start_date + relativedelta(months=i)
                    accrued_sum += accrual_rate
                    monthly_accruals.append({
                        "month": accrual_month.strftime("%b %Y"),
                        "accrued_balance": round(accrued_sum, 2),
                        "total_with_existing_balance": round(accrued_sum + existing_balance, 2)
                    })

            accrual_summary.append({
                "leave_type": lt.name,
                "accrual_frequency": frequency,
                "accrual_rate": accrual_rate,
                "existing_balance": round(existing_balance, 2),
                "monthly_accruals": monthly_accruals
            })

        response_data = {
            "employee_id": employee.id,
            "employee_name": f"{employee.emp_first_name} {employee.emp_last_name}",
            "year": year,
            "leave_accrual_summary": accrual_summary
        }

        return Response(response_data, status=status.HTTP_200_OK)
    
class LatinEarlyoutEmailTemplateViewset(viewsets.ModelViewSet):
    queryset = LatinEarlyoutEmailTemplate.objects.all()
    serializer_class = LatinEarlyoutEmailTemplateSerializer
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
                '{{request_type}}',
                '{{reason}}',
                '{{ status}}',
                '{{date}}',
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
    
class LateinEarlyRequestNotificationViewset(viewsets.ModelViewSet):
    queryset =LateinEarlyRequestNotification.objects.all()
    serializer_class = LateinEarlyRequestNotificationSerializer   
    def get_queryset(self):
        user = self.request.user

        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return LateinEarlyRequestNotification.objects.all().order_by('-created_at')

        # Normal user → show request notifications assigned directly to them
        qs =LateinEarlyRequestNotification.objects.filter(
            Q(recipient_user=user) |
            Q(recipient_employee__users=user) & (Q(recipient_user__isnull=True) | Q(recipient_user=user))   # v1.73.1 (ESS test B19) the employee's own notifications – not the copies sent to his approvers (they name him too)
        ).order_by('-created_at')

        return qs
    
class LateinEarlyoutRequestViewset(viewsets.ModelViewSet):
    queryset = LateinEarlyoutRequest.objects.all()
    serializer_class = LateinEarlyoutRequestSerializer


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
                doc_config = DocumentNumbering.objects.select_for_update().get(
                    branch_id=branch_id,
                    type='lateinearlyout_request',
                )
            except DocumentNumbering.DoesNotExist:
                raise NotFound(
                    f"No document numbering configuration found for branch {branch_id} and late in / early out request."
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
                document_number = doc_config.next_unused(LateinEarlyoutRequest)   # v1.37.1: skips numbers already used

            serializer.save(
                document_number=document_number,
                branch=branch_id,
                # created_by=self.request.user
            )

            

    # ---------------- APPROVED REQUESTS ----------------
    @action(detail=False,methods=['get'],url_path='approved_requests' )
    def list_approved_requests(self, request):

        approved_requests = LateinEarlyoutRequest.objects.filter(status='APPROVED')

        data = []
        for req in approved_requests:
            employee = req.employee

            data.append({
                'request_id': req.id,
                'employee_id': employee.id,
                'employee_code': getattr(employee, 'emp_code', None),
                'employee_name': f"{getattr(employee, 'emp_first_name', '')} {getattr(employee, 'emp_last_name', '')}".strip(),
                'request_type': req.request_type,
                'reason': req.reason,
                'status': req.status,
                'created_at': req.created_at,
            })

        return Response(data, status=status.HTTP_200_OK)

    # ---------------- PENDING REQUESTS ----------------
    @action(detail=False,methods=['get'],url_path='pending_requests')
    def list_pending_requests(self, request):

        pending_requests = LateinEarlyoutRequest.objects.filter(status='PENDING')

        data = []
        for req in pending_requests:
            employee = req.employee

            data.append({
                'request_id': req.id,
                'employee_id': employee.id,
                'employee_code': getattr(employee, 'emp_code', None),
                'employee_name': f"{getattr(employee, 'emp_first_name', '')} {getattr(employee, 'emp_last_name', '')}".strip(),
                'request_type': req.request_type,
                'reason': req.reason,
                'status': req.status,
                'created_at': req.created_at,
            })

        return Response(data, status=status.HTTP_200_OK)

    # ---------------- EMPLOYEE REQUESTS ----------------
    @action(detail=False,methods=['get'],url_path='employee_requests/(?P<employee_id>[^/.]+)')
    def employee_requests(self, request, employee_id=None):

        requests = LateinEarlyoutRequest.objects.filter(employee_id=employee_id)

        data = []
        for req in requests:
            data.append({
                'request_id': req.id,
                'request_type': req.request_type,
                'reason': req.reason,
                'status': req.status,
                'created_at': req.created_at,
            })

        return Response(data, status=status.HTTP_200_OK)
    
    @action(detail=True, methods=['post'], url_path='approve')
    def approve_request(self, request, pk=None):
        req = self.get_object()
        approval = req.lateinearlyout_approvals.filter(status='PENDING').first()

        if not approval:
            return Response({'detail': 'No pending approval found'}, status=400)

        approval.approve(note=request.data.get('note'))
        return Response({'detail': 'Approved successfully'})
    
class LateinEarlyoutApprovalLevelViewset(viewsets.ModelViewSet):
    queryset =LatinEarlyApprovalWorkflow.objects.all()
    serializer_class =LatinEarlyApprovalWorkflowSerializer

class LateinEarlyoutApprovalViewset(viewsets.ModelViewSet):
    queryset = LateinEarlyoutApproval.objects.all()
    serializer_class = LateinEarlyoutApprovalSerializer

    def get_queryset(self):
         user = self.request.user

         if not user.is_authenticated:
             return LateinEarlyoutApproval.objects.none()

         if user.is_superuser:
             return LateinEarlyoutApproval.objects.all()
         
         return LateinEarlyoutApproval.objects.filter(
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

        if delegate_user.email:

            subject = "Delegation Assigned"

            message = f"""
                Delegation Assigned

                Hello {delegate_user.get_username() or delegate_user.username},

                You have been assigned a new delegation request.


                REQUEST DETAILS
                _________________

                Employee        : {approval.lateinearlyout_request.employee}
                Request Type    : {approval.lateinearlyout_request.request_type}
                Status          : {approval.lateinearlyout_request.status}

                Please review the request and send your response to the original approver.

                Thank You.
                """

            send_mail(
                subject,
                message,
                None,
                [delegate_user.email],
                fail_silently=True,   # v1.62.1: best effort (item 203)
            )
            created_notification = send_notification_email(
                user=delegate_user,
                employee=None,
                branch=None,
                title="Delegation Assigned",
                message=f"{approval.approver.username} has delegated request {approval.lateinearlyout_request.request_type} to you.",
                delegate_user=approval.approver,
                template_type="request_created",
                context={
                    **get_employee_context(approval.lateinearlyout_request.employee),
                        "request_type": approval.lateinearlyout_request.request_type,
                    },
                    email_template_model=LatinEarlyoutEmailTemplate,
                    notification_model=LateinEarlyRequestNotification,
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
                    **get_employee_context(approval.lateinearlyout_request.employee),
                    "request_type": approval.lateinearlyout_request.request_type,
                },
                email_template_model=LatinEarlyoutEmailTemplate,
                notification_model=LateinEarlyRequestNotification,
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })


class LeaveResetPreviewAPIView(APIView):
    """
    API to preview leave reset logic without saving.
    """

    def post(self, request):
        # Accept custom reset_date or default to today
        reset_date_str = request.data.get("reset_date")
        if reset_date_str:
            try:
                reset_date = parse_date(reset_date_str)
                if not reset_date:
                    raise ValueError
            except ValueError:
                return Response({"error": "Invalid date format. Use YYYY-MM-DD."}, status=status.HTTP_400_BAD_REQUEST)
        else:
            return Response({"error": "reset_date is required."}, status=status.HTTP_400_BAD_REQUEST)

        response_data = []

        resets = LeaveResetPolicy.objects.filter(reset=True)
        for reset in resets:
            reset_month = month_name_to_number(reset.month)
            reset_day = 1 if reset.day == "1st" else calendar.monthrange(reset_date.year, reset_month)[1]

            if reset.frequency == "years":
                if reset_date.month != reset_month or reset_date.day != reset_day:
                    continue
            elif reset.frequency == "months":
                if reset_date.day != reset_day:
                    continue

            leave_type = reset.leave_type
            employees = limit_by_branch(request, emp_master.objects.all(), branch_path='emp_branch_id')  # v1.22.0 branch rights

            for emp in employees:
                leave_balance = emp_leave_balance.objects.filter(employee=emp, leave_type=leave_type).first()
                if not leave_balance:
                    continue

                initial_balance = leave_balance.balance if leave_balance.balance is not None else 0
                carry_forward_amount = 0
                encashment_amount = 0

                if reset.allow_cf and initial_balance > 0:
                    if reset.cf_unit_or_percentage == 'percentage':
                        calculated_cf = (initial_balance * reset.cf_value / 100)
                        carry_forward_amount = min(calculated_cf, reset.cf_max_limit or calculated_cf)
                    else:
                        carry_forward_amount = min(initial_balance, reset.cf_value)

                remaining_balance = initial_balance - carry_forward_amount

                if reset.allow_encashment and remaining_balance > 0:
                    if reset.encashment_unit_or_percentage == 'percentage':
                        encashment_amount = min((remaining_balance * reset.encashment_value / 100),
                                                reset.encashment_max_limit or remaining_balance)
                    else:
                        encashment_amount = min(remaining_balance, reset.encashment_value)

                response_data.append({
                    "employee": emp.emp_code,
                    "leave_type": leave_type.name,
                    "reset_date": reset_date,
                    "initial_balance": float(initial_balance),
                    "carry_forward": float(carry_forward_amount),
                    "encashment": float(encashment_amount),
                    "final_balance": float(carry_forward_amount),
                })

        return Response(response_data, status=status.HTTP_200_OK)


def month_name_to_number(month_name):
    month_map = {
        'Jan': 1, 'Feb': 2, 'Mar': 3, 'Apr': 4, 'May': 5, 'Jun': 6,
        'Jul': 7, 'Aug': 8, 'Sep': 9, 'Oct': 10, 'Nov': 11, 'Dec': 12
    }
    return month_map.get(month_name[:3], datetime.now().month)

class EmployeeOvertimeViewset(viewsets.ModelViewSet):
    queryset = EmployeeOvertime.objects.all()
    serializer_class = EmployeeOvertimeSerializer

    def get_queryset(self):
        # v1.20.2: one query for the list (employee and approver were read row by row: 8,000 entries took over 10 s), newest first,
        # and the branches picked in the top bar (?branch_id=[1,2]) are honoured
        import re as _re
        qs = super().get_queryset().select_related('employee', 'approved_by').order_by('-date', '-id')
        ids = [int(x) for x in _re.findall(r'\d+', self.request.query_params.get('branch_id', '') or '')]
        if ids and self.action == 'list':
            qs = qs.filter(employee__emp_branch_id__in=ids)
        return qs

import calendar

def get_month_number(month):
    if isinstance(month, int):
        return month
    if isinstance(month, str):
        month = month.strip().lower()
        month_map = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
        return month_map.get(month)
    return None
class MonthlyAttendanceSummaryViewSet(viewsets.ModelViewSet):
    queryset = MonthlyAttendanceSummary.objects.all()
    serializer_class = MonthlyAttendanceSummarySerializer

    @action(detail=False, methods=['post'])
    def generate(self, request):
        """Attendance per employee and day.
        v1.7.2: uses start_date / end_date when given (the report screen sends them; before, they were ignored
        and the current month was always shown), leaves out days after today and before the joining date,
        lists only active employees and also honours ?branch_id=[..] from the URL."""
        import re as _re
        from django.utils.dateparse import parse_date as _pd

        sd = _pd(str(request.data.get("start_date") or ""))
        ed = _pd(str(request.data.get("end_date") or ""))
        if sd or ed:
            if not (sd and ed):
                return Response({"error": "Give both start_date and end_date (YYYY-MM-DD)."}, status=400)
            if ed < sd:
                return Response({"error": "The end date is before the start date."}, status=400)
            if (ed - sd).days > 92:
                return Response({"error": "Choose at most 3 months."}, status=400)
            start_date, end_date = sd, ed
            year, month = sd.year, sd.month
        else:
            year = int(request.data.get("year", _zt_today().year))
            month_input = request.data.get("month", _zt_today().month)
            month = get_month_number(month_input)
            if not month:
                return Response(
                    {"error": "Invalid month. Use month name or number."},
                    status=400
                )
            start_date = date(year, month, 1)
            end_date = start_date + relativedelta(months=1) - relativedelta(days=1)
        full_month = (start_date.day == 1 and end_date == start_date + relativedelta(months=1) - relativedelta(days=1))

        # 🔹 Multiple-selection filters
        employee_ids    = request.data.get("employee_ids", [])
        branch_ids      = request.data.get("branch_ids", []) or [int(x) for x in _re.findall(r"\d+", request.query_params.get("branch_id", "") or "")]
        department_ids  = request.data.get("department_ids", [])
        category_ids    = request.data.get("category_ids", [])
        designation_ids = request.data.get("designation_ids", [])

        # v1.22.0 branch rights: picked branches / employees must be the user's; none picked = the user's branches
        check_branch(request, branch_id=branch_ids, employee_id=employee_ids)
        employees = emp_master.objects.filter(is_active=True).select_related('emp_branch_id', 'emp_dept_id', 'emp_ctgry_id', 'emp_desgntn_id')
        employees = limit_by_branch(request, employees, branch_path='emp_branch_id')  # v1.22.0 branch rights

        if employee_ids:
            employees = employees.filter(id__in=employee_ids)

        if branch_ids:
            employees = employees.filter(emp_branch_id__in=branch_ids)

        if department_ids:
            employees = employees.filter(emp_dept_id__in=department_ids)

        if category_ids:
            employees = employees.filter(emp_ctgry_id__in=category_ids)

        if designation_ids:
            employees = employees.filter(emp_desgntn_id__in=designation_ids)

        today = _zt_today()
        result = []

        for employee in employees:
            first = max(start_date, employee.emp_joined_date) if employee.emp_joined_date else start_date
            last = min(end_date, today)
            if first > last:
                continue
            summary_data = get_attendance_summary(employee, first, last)

            if not summary_data:
                continue

            serializer = AttendanceSummarySerializer(summary_data)
            days = serializer.data["summary"]
            present = sum(1 for d in days if d.get("status") == "Present")
            absent = sum(1 for d in days if d.get("status") == "Absent")
            on_leave = sum(1 for d in days if d.get("status") == "On Leave")
            name = " ".join(x for x in [employee.emp_first_name, employee.emp_last_name] if x)

            if full_month and first == start_date and last == end_date:
                # a complete month in the past: kept as the month's summary (as before)
                summary_obj, _ = MonthlyAttendanceSummary.objects.update_or_create(
                    employee=employee,
                    month=month,
                    year=year,
                    defaults={
                        "summary_data": days,
                        "total_present": present,
                        "total_absent": absent,
                    }
                )
                attendance = MonthlyAttendanceSummarySerializer(summary_obj).data
            else:
                attendance = {"employee": employee.id, "employee_name": employee.emp_first_name, "month": month, "year": year,
                              "summary_data": days, "total_present": present, "total_absent": absent}
            attendance["total_on_leave"] = on_leave

            result.append({
                "employee_id": employee.id,
                "employee_code": employee.emp_code,
                "employee_name": name,
                "branch": employee.emp_branch_id.branch_name if employee.emp_branch_id else None,
                "department": employee.emp_dept_id.dept_name if employee.emp_dept_id else None,
                "category": employee.emp_ctgry_id.ctgry_title if employee.emp_ctgry_id else None,
                "designation": employee.emp_desgntn_id.desgntn_job_title if employee.emp_desgntn_id else None,
                "month": calendar.month_name[month],
                "year": year,
                "start_date": first,
                "end_date": last,
                "attendance": attendance
            })

        return Response(result)


class BulkuploadAttendanceViewSet(viewsets.ModelViewSet):
    queryset = Attendance.objects.all()
    serializer_class = ImportAttendanceSerializer
    parser_classes = (MultiPartParser, FormParser)

    @action(detail=False, methods=['post'])
    def bulk_upload(self, request):
        if 'file' not in request.FILES:
            return Response({"error": "Please provide an Excel file."}, status=400)

        excel_file = request.FILES['file']
        if not excel_file.name.endswith('.xlsx'):
            return Response({"error": "Invalid file format. Only .xlsx is supported."}, status=400)

        try:
            dataset = Dataset()
            dataset.load(excel_file.read(), format='xlsx')
            resource = MonthlyAttendanceResource()

            result = resource.import_data(dataset, dry_run=False, raise_errors=True)

            return Response({"message": "Monthly attendance imported successfully."})
        except Exception as e:
            return Response({"error": str(e)}, status=400)

class LVEscalationRuleViewSet(viewsets.ModelViewSet):
    """
    API for managing escalation settings on each approval level.
    """
    serializer_class = LVEscalationRuleSerializer

    queryset = LeaveApprovalLevels.objects.all().order_by(
        'workflow__request_type',
        'level'
    )

    def get_queryset(self):
        queryset = super().get_queryset()

        request_type_id = self.request.query_params.get('request_type')
        branch_ids = self.request.query_params.get('branch')

        # ---------------- REQUEST TYPE FILTER ---------------- #
        if request_type_id:
            queryset = queryset.filter(
                workflow__request_type_id=request_type_id
            )

        # ---------------- BRANCH FILTER (FIXED) ---------------- #
        if branch_ids:
            try:
                # supports "1,2,3" OR "[1,2]" formats
                if isinstance(branch_ids, str):
                    branch_ids = branch_ids.replace('[', '').replace(']', '')
                    branch_ids = [int(x) for x in branch_ids.split(',') if x]

                queryset = queryset.filter(
                    workflow__branch__in=branch_ids
                )
            except Exception:
                pass  # fail-safe, don't break API

        return queryset.distinct()

    def update(self, request, *args, **kwargs):
        """
        Update only escalation fields for a level.
        """
        instance = self.get_object()

        serializer = self.get_serializer(
            instance,
            data=request.data,
            partial=True
        )
        serializer.is_valid(raise_exception=True)

        # ---------------- OPTIONAL SAFETY VALIDATION ---------------- #
        days = request.data.get('escalate_after_days')
        hours = request.data.get('escalate_after_hours')
        minutes = request.data.get('escalate_after_minutes')

        if days is not None and int(days) < 0:
            return Response(
                {"error": "escalate_after_days cannot be negative"},
                status=status.HTTP_400_BAD_REQUEST
            )

        if hours is not None and int(hours) < 0:
            return Response(
                {"error": "escalate_after_hours cannot be negative"},
                status=status.HTTP_400_BAD_REQUEST
            )

        if minutes is not None and int(minutes) < 0:
            return Response(
                {"error": "escalate_after_minutes cannot be negative"},
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer.save()

        return Response(
            {
                "message": "Escalation rule updated successfully",
                "data": serializer.data
            },
            status=status.HTTP_200_OK
        )

    @action(detail=True, methods=['post'])
    def reset(self, request, pk=None):
        """
        Reset escalation configuration for a level.
        """
        instance = self.get_object()

        instance.escalate_to = None
        instance.escalate_after_days = 0
        instance.escalate_after_hours = 0
        instance.escalate_after_minutes = 0

        instance.save()

        return Response(
            {"message": "Escalation rule reset successfully"},
            status=status.HTTP_200_OK
        )

class AttendanceCalendarViewSet(viewsets.ModelViewSet):
    queryset = AttendanceCalendar.objects.select_related('employee', 'leave_type')   # v1.107.23 (P3 speed) one query, not one per day (2,900 queries, 3.8 s)
    serializer_class = AttendanceCalendarSerializer
    filterset_fields = ['employee', 'date', 'status']

    @action(detail=False, methods=['get'])
    def calendar_view(self, request):
        employee_id = request.query_params.get('employee_id')
        branch_id = request.query_params.get('branch_id')
        start_date_str = request.query_params.get('start_date')
        end_date_str = request.query_params.get('end_date')

        if not start_date_str or not end_date_str:
            return Response(
                {"error": "start_date and end_date are required"},
                status=400
            )

        try:
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
        except ValueError:
            return Response(
                {"error": "Invalid date format. Use YYYY-MM-DD"},
                status=400
            )

        from .utils import get_employee_weekend_days, get_employee_holidays
        from .models import employee_leave_request

        # ----------------------------------------
        # Determine Employees
        # ----------------------------------------

        # v1.22.0 branch rights: ?employee_id / ?branch_id must be in the user's branches (own calendar always allowed);
        # without them only the user's branches' employees are listed
        from AccessControl.access import ctx as _ctx
        _me = _ctx(request).emp
        if employee_id:
            if not (_me is not None and str(_me.pk) == str(employee_id)):
                check_branch(request, employee_id=employee_id)
            employees = emp_master.objects.filter(id=employee_id)
        elif branch_id:
            check_branch(request, branch_id=branch_id)
            employees = emp_master.objects.filter(
                emp_branch_id_id=branch_id,
                is_active=True
            )
        else:
            employees = limit_by_branch(request, emp_master.objects.filter(is_active=True), branch_path='emp_branch_id')

        if not employees.exists():
            return Response({"error": "No employees found"}, status=404)

        response_data = []

        for employee in employees:

            # Only pull MANUAL overrides from AttendanceCalendar —
            # everything else is derived live from leave requests.
            manual_records = AttendanceCalendar.objects.filter(
                employee=employee,
                date__range=(start_date, end_date),
                is_manual=True
            ).select_related("leave_type")
            manual_map = {r.date: r for r in manual_records}

            # Approved leave requests overlapping the range, live from source of truth
            leave_requests = employee_leave_request.objects.filter(
                employee=employee,
                status='approved',
                start_date__lte=end_date,
                end_date__gte=start_date
            ).select_related('leave_type')

            # v1.62.6 (item 22): roster > shift override > shift pattern > weekend calendar (calendars/workdays.py)
            from .workdays import Plan as _WPlan
            _wplan = _WPlan(start_date, end_date, [employee.pk])

            calendar_data = []
            current_date = start_date

            while current_date <= end_date:

                manual = manual_map.get(current_date)

                if manual:
                    # Respect manual override as-is
                    status = manual.status
                    leave_name = manual.leave_type.name if manual.leave_type else None
                    is_half_day = manual.is_half_day
                    remarks = manual.remarks

                else:
                    weekday = current_date.strftime("%A")

                    # find a leave request covering this date
                    current_leave = next(
                        (lr for lr in leave_requests
                        if lr.start_date <= current_date <= lr.end_date),
                        None
                    )

                    if current_leave:
                        status = "Leave"
                        leave_name = current_leave.leave_type.name if current_leave.leave_type else None
                        is_half_day = current_leave.dis_half_day
                        remarks = f"Leave approved: {leave_name}"
                    elif _wplan.day(employee, current_date).holiday:   # v1.62.6 (item 22)
                        status = "Holiday"
                        leave_name = None
                        is_half_day = False
                        remarks = "Auto-determined"
                    elif _wplan.day(employee, current_date).off:       # v1.62.6 (item 22)
                        status = "Weekend"
                        leave_name = None
                        is_half_day = False
                        remarks = "Auto-determined"
                    else:
                        status = "Present"
                        leave_name = None
                        is_half_day = False
                        remarks = "Auto-determined"

                display_status = status
                if status == "Leave" and leave_name:
                    display_status = f"Leave ({leave_name})"
                    if is_half_day:
                        display_status += " (Half Day)"

                calendar_data.append({
                    "date": current_date.strftime("%Y-%m-%d"),
                    "day": current_date.strftime("%A"),
                    "status": status,
                    "display_status": display_status,
                    "leave_type": leave_name,
                    "is_half_day": is_half_day,
                    "remarks": remarks,
                })

                current_date += timedelta(days=1)

            response_data.append({
                "employee_id": employee.id,
                "employee_code": employee.emp_code,
                "employee_name": f"{employee.emp_first_name} {employee.emp_last_name}",
                "branch": employee.emp_branch_id.branch_name if employee.emp_branch_id else None,
                "department": employee.emp_dept_id.dept_name if employee.emp_dept_id else None,
                "calendar": calendar_data,
            })

        return Response({
            "start_date": start_date_str,
            "end_date": end_date_str,
            "total_employees": len(response_data),
            "employees": response_data
        })

class LateComingPolicyViewset(viewsets.ModelViewSet):
    queryset = LateComingPolicy.objects.all()
    serializer_class = LateComingPolicySerializer
class EarlyExitPolicyViewset(viewsets.ModelViewSet):
    queryset = EarlyExitPolicy.objects.all()
    serializer_class = EarlyExitPolicySerializer

class EmpAttendancePolicyViewset(viewsets.ModelViewSet):
    queryset = EmpAttendancePolicy.objects.all()
    serializer_class = EmpAttendancePolicySerializer

class AttendancePolicyAssignmentViewset(viewsets.ModelViewSet):
    queryset = AttendancePolicyAssignment.objects.all()
    serializer_class = AttendancePolicyAssignmentSerializer
class EmpBulkuploadOvertimeViewSet(viewsets.ModelViewSet):
    queryset = EmployeeOvertime.objects.all()
    serializer_class = EmpBulkuploadOvertimeSerializer
    parser_classes = (MultiPartParser, FormParser)

    @action(detail=False, methods=['post'],parser_classes=[MultiPartParser, FormParser])
    def bulk_upload(self, request):

        if 'file' not in request.FILES:

            return Response(
                {
                    "error": "Please provide a file."
                },
                status=400
            )

        upload_file = request.FILES['file']

        file_name = upload_file.name.lower()

        try:

            # --------------------------------------------------
            # Read Excel / CSV
            # --------------------------------------------------

            if file_name.endswith('.xlsx'):

                dataset = XLSX().create_dataset(
                    upload_file.read()
                )

            elif file_name.endswith('.csv'):

                dataset = CSV().create_dataset(
                    upload_file.read().decode('utf-8-sig')
                )

            else:

                return Response(
                    {
                        "error": (
                            "Invalid file format. "
                            "Only .xlsx and .csv "
                            "are supported."
                        )
                    },
                    status=400
                )

            # --------------------------------------------------
            # Resource
            # --------------------------------------------------

            resource = EmployeeOvertimeResource(
                user=request.user
            )

            all_errors = []

            # --------------------------------------------------
            # Import
            # --------------------------------------------------

            with transaction.atomic():

                for row_idx, row in enumerate(
                    dataset.dict,
                    start=2
                ):

                    try:

                        resource.before_import_row(
                            row,
                            row_idx=row_idx
                        )

                        resource.import_row(
                            row,
                            None
                        )

                    except ValidationError as e:

                        all_errors.extend(
                            [
                                f"Row {row_idx}: {msg}"
                                for msg in e.messages
                            ]
                        )

            # --------------------------------------------------
            # Errors
            # --------------------------------------------------

            if all_errors:

                return Response(
                    {
                        "errors": all_errors
                    },
                    status=400
                )

            # --------------------------------------------------
            # Success
            # --------------------------------------------------

            return Response(
                {
                    "message": (
                        "Manual overtime records "
                        "uploaded successfully."
                    )
                },
                status=200
            )

        except Exception as e:

            return Response(
                {
                    "error": str(e)
                },
                status=400
            )
    # ------------------------------------------------------------------
    # DOWNLOAD TEMPLATE - EXCEL
    # ------------------------------------------------------------------
    @action(detail=False, methods=['get'])
    def download_default_excel_file(self, request):

        headers = [
            'Employee Code',
            'Date',
            'OT Type',
            'Slab',
            'Hours',
        ]

        wb = Workbook()
        ws = wb.active
        ws.title = "Employee Overtime"

        # -----------------------------
        # Excel styles
        # -----------------------------

        black_font = Font(
            color="000000",
            bold=True
        )

        blue_fill = PatternFill(
            start_color="1E90FF",
            end_color="1E90FF",
            fill_type="solid"
        )

        border_style = Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin'),
        )

        # -----------------------------
        # Headers
        # -----------------------------

        for col_num, header in enumerate(headers, 1):

            cell = ws.cell(
                row=1,
                column=col_num,
                value=header
            )

            cell.fill = blue_fill
            cell.font = black_font
            cell.border = border_style

            ws.column_dimensions[
                cell.column_letter
            ].width = 25

        # -----------------------------
        # Example row
        # -----------------------------

        example_data = [
            'EMP001',
            '2026-08-18',
            'NORMAL',
            'OT',
            2
        ]

        for col_num, value in enumerate(example_data, 1):

            cell = ws.cell(
                row=2,
                column=col_num,
                value=value
            )

            cell.border = border_style

        # -----------------------------
        # Freeze header
        # -----------------------------

        ws.freeze_panes = "A2"

        # -----------------------------
        # Generate response
        # -----------------------------

        output = io.BytesIO()

        wb.save(output)
        output.seek(0)

        response = HttpResponse(
            output,
            content_type=(
                'application/vnd.openxmlformats-officedocument.'
                'spreadsheetml.sheet'
            )
        )

        response['Content-Disposition'] = (
            'attachment; '
            'filename="EmployeeOvertime_BulkUpload_Template.xlsx"'
        )

        return response

    # ------------------------------------------------------------------
    # DOWNLOAD TEMPLATE - CSV
    # ------------------------------------------------------------------
    @action(detail=False, methods=['get'])
    def download_default_csv_file(self, request):

        headers = [
            'Employee Code',
            'Date',
            'OT Type',
            'Slab',
            'Hours',
        ]

        output = io.StringIO()

        writer = csv.writer(output)

        # Header
        writer.writerow(headers)

        # Example row
        writer.writerow([
            'EMP001',
            '2026-08-18',
            'NORMAL',
            'OT',
            2
        ])

        response = HttpResponse(
            output.getvalue(),
            content_type='text/csv'
        )

        response['Content-Disposition'] = (
            'attachment; '
            'filename="EmployeeOvertime_BulkUpload_Template.csv"'
        )

        return response