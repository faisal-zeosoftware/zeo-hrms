from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from zeo.report_files import report_file, report_rel  # v1.7.0: report files per company and report
import logging
logger = logging.getLogger(__name__)   # v1.40.1
from django.shortcuts import render
from rest_framework.response import Response
from django.http import FileResponse, Http404
from rest_framework import status,generics,viewsets,permissions
from rest_framework.exceptions import ValidationError
from rest_framework.decorators import api_view
from django.http import FileResponse
from openpyxl import load_workbook
from docx import Document
from django_tenants.utils import schema_context
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from AccessControl.access import limit_by_branch, BranchReportMixin  # v1.22.0 branch rights
from .models import (brnch_mstr,dept_master,DocumentNumbering,
                     desgntn_master,ctgry_master,FiscalPeriod,FiscalYear,CompanyPolicy,Announcement,
                     AnnouncementComment,AnnouncementView,Asset, AssetAllocation,AssetRequest,AssetCustomField,AssetType,
                     AssetReport,AssetCustomFieldValue,AssetTransactionReport,GratuityTable,AssetApprovalLevel,AssetApproval,AssetEmailTemplate,UserBranchAccess,BranchGeoFence,AssetApprovalWorkflow,AssetNotification)

from . serializer import (BranchSerializer,PermissionSerializer,GroupSerializer,permserializer,DocumentNumberingSerializer,
                          CtgrySerializer,DeptSerializer,DesgSerializer,FiscalYearSerializer,PeriodSerializer,DeptUploadSerializer,CtgryUploadSerializer,
                          DesgUploadSerializer,CompanyPolicySerializer,AnnouncementSerializer,AnnouncementCommentSerializer,AssetSerializer,AssetAllocationSerializer,AssetRequestSerializer,AssetCustomFieldSerializer,
                          AssetTypeSerializer,AssetCustomFieldValueSerializer,AssetReportSerializer,AssetTransactionReportSerializer,GratuityTableSerializer,FolderSerializer, DocumentSerializer,AssetApprovalLevelSerializer,AssetApprovalSerializer,
                          AssetEmailTemplateSerializer,EscalationRuleSerializer,UserBranchAccessSerializer,BranchGeoFenceSerializer,AssetApprovalWorkflowSerializer,AssetNotifySerializer)
from rest_framework.permissions import IsAuthenticated,AllowAny,IsAuthenticatedOrReadOnly,IsAdminUser
from .resource import (DepartmentResource,DesignationResource,DesgtnReportResource,DeptReportResource,CategoryResource)
from EmpManagement.models import emp_master
from UserManagement.permissions import IsAdminUser,IsSuperUser
from datetime import timedelta
from rest_framework.views import APIView
from openpyxl import Workbook
from django.http import JsonResponse
from tablib import Dataset
from openpyxl.styles import PatternFill,Alignment,Font
from django.http import HttpResponse
from io import BytesIO
from .permissions import (BranchPermission,DepartmentPermission,DesignationPermission,CategoryPermission,FiscalYearPermission,DocumentNumberingPermission,
                          CompanyPolicyPermission,AssetMasterPermission,Asset_CustomFieldValuePermission,AssetTypePermission,AssetRequestPermission)
# Create your views here.
from django.contrib.auth.models import Permission,Group
from django.core.exceptions import PermissionDenied
from tenant_users.tenants.models import UserTenantPermissions
from rest_framework.decorators import action
import subprocess
import os
from django.utils import timezone
from django.db.models import Q,Field
from django.contrib.contenttypes.models import ContentType
from django.core.mail import EmailMessage,send_mail
from EmpManagement.models import EmailConfiguration  # Adjust path
from django.views.decorators.csrf import csrf_exempt
from django.db import transaction
from django.conf import settings
import json
from datetime import date,datetime
from django.core.cache import cache
from django.utils import timezone
import io
import pandas as pd
from django.http import HttpResponse
from rest_framework.decorators import action
from rest_framework.response import Response
from Core .mixins import BranchAccessMixin
from rest_framework.exceptions import NotFound
from UserManagement.models import CustomUser
from EmpManagement.utils import send_notification_email,get_employee_context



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

def get_model_permissions(model):
    content_type = ContentType.objects.get_for_model(model)
    permissions = Permission.objects.filter(
        Q(content_type=content_type)
    )
    return permissions
class BranchViewSet(viewsets.ModelViewSet):
    queryset = brnch_mstr.objects.all()
    serializer_class = BranchSerializer
    # permission_classes = [BranchPermission]

    def get_queryset(self):
        # v1.62.0 speed: the branch list (asked by almost every page, often twice) embeds the branch's projects with
        # their tasks, its announcements and policies – one query per task / announcement / employee code before
        # (~790 queries and 2 s for 2 branches). The same rows are now read in a few queries.
        qs = super().get_queryset()
        if self.request.method != 'GET':
            return qs
        from django.db.models import Prefetch
        from ProjectManagement.models import Project, Task
        tasks = Task.objects.select_related('project', 'stage').prefetch_related('task_managers', 'task_members')
        return qs.prefetch_related(
            Prefetch('branch_projects', queryset=Project.objects.prefetch_related('branches', Prefetch('tasks', queryset=tasks))),
            Prefetch('branch_announcements', queryset=Announcement.objects.prefetch_related('branches', 'specific_employees', 'department', 'designation', 'category')),
            Prefetch('policies', queryset=CompanyPolicy.objects.select_related('department', 'category', 'designation').prefetch_related('branch', 'specific_users')),
        )
    
    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['tenant_id'] = self.request.query_params.get('tenant_id')
        return context  
    
    @action(detail=True, methods=['post'], url_path='copy-setup')
    def copy_setup(self, request, pk=None):
        """v1.62.1 (user request 2 Nov): copy the setup of another branch into this one – calendars, leave types with
        their entitlements and approvals, salary components and pay structures. Only what this branch does not have yet
        is added; nothing it has is changed, so it can be run again after the source branch got something new."""
        from Translations.i18n import tr
        from OrganisationManager.branch_setup import copy_setup
        if not (request.user.is_superuser or request.user.has_perm('OrganisationManager.change_brnch_mstr')):
            return Response({'detail': tr('You do not have the right to change branches.')}, status=403)
        branch = self.get_object()
        src_id = request.data.get('source') or request.data.get('copy_setup_from')
        source = brnch_mstr.objects.exclude(pk=branch.pk).filter(pk=src_id).first() if src_id else None
        if source is None:
            return Response({'source': [tr('Choose the branch to copy from.')]}, status=400)
        done = copy_setup(branch, source=source, user=request.user)
        added = sum(v for v in done.values() if isinstance(v, int))
        return Response({'source': source.branch_name, 'copied': done, 'added': added,
                         'detail': tr('{0} items copied from {1}.', added, source.branch_name) if added
                         else tr('Nothing new – this branch already has the setup of {0}.', source.branch_name)})

    @action(detail=True, methods=['get'])
    def departments(self, request, pk=None):
        branch = self.get_object()
        depts = branch.dept_branches.all()   # v1.106.8 fix the related name is "dept_branches" (was a 500)
        serializer = DeptSerializer(depts, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['POST', 'GET'])
    def companypolicies(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'GET':
            family_members = employee.policies.all()
            serializer = CompanyPolicySerializer(family_members, many=True)
            return Response(serializer.data)
#DEPARTMENT 


class MasterGuardMixin:
    """v1.7.2 – Department / Designation / Category:
    * new records without a branch are linked to the branches of the person creating them (else nobody in a branch sees them);
    * created by / updated by are filled in, and editing no longer overwrites "created by";
    * a record still used by employees cannot be deleted (the employees silently lost it before)."""
    master_prefix = ''     # dept / desgntn / ctgry
    employee_field = ''    # emp_dept_id / ...

    def get_queryset(self):
        # v1.62.0 speed: the branches of every row in one query (two queries per row before; these lists load on most pages)
        qs = super().get_queryset()
        if self.request.method == 'GET' and any(f.name == 'branch' and f.many_to_many for f in qs.model._meta.get_fields()):
            qs = qs.prefetch_related('branch')
        return qs

    def _branches_for(self):
        from AccessControl.access import ctx
        c = ctx(self.request)
        if getattr(c, 'branches', None):
            return list(c.branches)
        return list(brnch_mstr.objects.values_list('id', flat=True))

    def perform_create(self, serializer):
        user = self.request.user if self.request.user.is_authenticated else None
        extra = {}
        if user is not None:
            extra[f'{self.master_prefix}_created_by'] = user
            extra[f'{self.master_prefix}_updated_by'] = user
        obj = serializer.save(**extra)
        if not obj.branch.exists():
            obj.branch.set(self._branches_for())

    def perform_update(self, serializer):
        user = self.request.user if self.request.user.is_authenticated else None
        keep = getattr(serializer.instance, f'{self.master_prefix}_created_by', None)
        extra = {f'{self.master_prefix}_created_by': keep}
        if user is not None:
            extra[f'{self.master_prefix}_updated_by'] = user
        serializer.save(**extra)

    def destroy(self, request, *args, **kwargs):
        from EmpManagement.models import emp_master
        obj = self.get_object()
        used = emp_master.objects.filter(**{self.employee_field: obj}).count()
        if used:
            return Response({'detail': f'"{obj}" is used by {used} employee{"s" if used != 1 else ""}. '
                                       f'Move them to another one first, or mark this one inactive.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return super().destroy(request, *args, **kwargs)

class DepartmentViewSet(MasterGuardMixin, viewsets.ModelViewSet):
    master_prefix, employee_field = 'dept', 'emp_dept_id'
    queryset = dept_master.objects.all()
    serializer_class = DeptSerializer
    # authentication_classes = [SessionAuthentication,]
    permission_classes = [DepartmentPermission]
     

    @action(detail=False, methods=['get'])
    def department_report(self, request):
        queryset = dept_master.objects.all()
        branch_ids = request.query_params.get('branch')
        if branch_ids:
            try:
                branch_list = [
                    int(b.strip())
                    for b in branch_ids.split(',')
                    if b.strip()
                ]
                for bid in branch_list:
                    queryset=queryset.filter(branch=bid)

                queryset = queryset.distinct()

            except ValueError:
                return Response(
                    {"error": "Invalid branch format"},
                    status=400
                )
        resource = DeptReportResource()
        dataset = resource.export(queryset)
        fields = [field.column_name for field in resource.get_fields()]

        data = []
        for row in dataset.dict:
            row_data = {}

            for field in fields:
                value = row.get(field)

                # Boolean conversion
                if field == "Active":
                    value = bool(value)

                row_data[field] = value

            data.append(row_data)

        return Response(data)
        
    
    @action(detail=False, methods=['get'])
    def deparment_excel_report(self,request):
        if request.method == 'GET':
            queryset = dept_master.objects.all()
            resource = DeptReportResource()
            dataset = resource.export(queryset)

            fields = [field.column_name for field in resource.get_fields()]
            # Create an Excel workbook
            wb = Workbook()
            ws = wb.active

            # Define default cell formats
            default_fill = PatternFill(start_color='FFC0CB', end_color='FFC0CB', fill_type='solid')  # pink background color
            default_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

            # Apply default styles to headings
            for col_num, field_name in enumerate(dataset.headers):
                ws.cell(row=1, column=col_num + 1, value=field_name)
                ws.cell(row=1, column=col_num + 1).fill = default_fill
                ws.cell(row=1, column=col_num + 1).alignment = default_alignment

            # Write data to the Excel file with boolean conversion
            for row_num, row in enumerate(dataset.dict, start=2):
                for col_num, field_name in enumerate(fields, start=1):
                    value = row[field_name]
                    if field_name == 'dept_is_active':
                        value = 'True' if value else 'False'
                    ws.cell(row=row_num, column=col_num, value=value)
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
            response['Content-Disposition'] = 'attachment; filename="deparment_Report.xlsx"'
            return response
    @action(detail=True, methods=['POST', 'GET'])
    def policies(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'GET':
            family_members = employee.policies.all()
            serializer = CompanyPolicySerializer(family_members, many=True)
            return Response(serializer.data)
@api_view(['POST'])
def save_notification_settings(request):
    selected_departments = request.data.get('departments', [])
    branch = request.data.get('branch')

    try:
        branch = brnch_mstr.objects.get(id=branch)
    except brnch_mstr.DoesNotExist:
        return Response({"error": "Branch not found"}, status=404)

    # Assuming you store department notification settings per branch
    branch.departments.set(selected_departments)
    branch.save()

    return Response({"status": "success"})

 #Dept BulkUpload       
def _checked_import(resource, dataset):
    """v1.105.2 – the department / designation / category uploads: every line tested first, each bad line answered with what to fix
    (the line of the Excel file, the first data row being line 2); nothing saved while a line is wrong. Before, the first bad line
    stopped the upload with a database message ("1: null value in column …") and an empty Active column was refused."""
    heads = list(dataset.headers or [])
    for h in heads:   # an empty Active means active (the screen's default)
        if str(h or '').strip().lower() in ('active', 'is active'):
            i = heads.index(h)
            col = ['TRUE' if str(v or '').strip() == '' else v for v in dataset.get_col(i)]
            del dataset[h]
            dataset.insert_col(i, col, header=h)
    check = resource.import_data(dataset, dry_run=True, raise_errors=False)
    errs = []
    for n, row_errs in check.row_errors():
        for e in row_errs:
            msg = str(getattr(e, 'error', e)).split('\nDETAIL')[0].strip()
            import re as _re
            m = _re.search(r'value too long for type character varying\((\d+)\)', msg)
            if m:
                msg = f'A value is too long – at most {m.group(1)} characters.'
            elif 'violates not-null constraint' in msg:
                col = _re.search(r'column "([^"]+)"', msg)
                msg = f'{(col.group(1) if col else "A column").replace("_", " ")} is required.'
            errs.append({'row': int(n) + 1, 'error': msg[:300]})
    for inv in getattr(check, 'invalid_rows', []) or []:
        for f, ms in (getattr(inv, 'field_specific_errors', {}) or {}).items():
            for m in ms:
                errs.append({'row': int(getattr(inv, 'number', 0)) + 1, 'error': f'{f}: {m}'})
        for m in (getattr(inv, 'non_field_specific_errors', []) or []):
            errs.append({'row': int(getattr(inv, 'number', 0)) + 1, 'error': str(m)})
    if errs:
        return Response({'error': 'Nothing was saved – fix these lines of the file and upload it again.', 'errors': errs,
                         'total': len(dataset)}, status=400)
    result = resource.import_data(dataset, dry_run=False, raise_errors=True)
    return Response({"message": f"{result.total_rows} records uploaded successfully.", 'created': result.total_rows})


class DeptBulkUploadViewSet(viewsets.ModelViewSet):
    queryset = dept_master.objects.all()
    serializer_class = DeptUploadSerializer
    
    @action(detail=False, methods=['post'])
    def bulk_upload(self, request):
        if not request.FILES.get('file'):
            return Response({"error": "Please provide a file."}, status=400)

        uploaded_file = request.FILES['file']
        file_name = uploaded_file.name.lower()

        try:
            dataset = Dataset()

            # Handle CSV
            if file_name.endswith('.csv'):
                dataset.load(uploaded_file.read().decode('utf-8-sig'), format='csv')

            # Handle Excel
            elif file_name.endswith('.xlsx') or file_name.endswith('.xls'):
                dataset.load(uploaded_file.read(), format='xlsx')

            else:
                return Response({"error": "Invalid file format. Only CSV or Excel files are supported."}, status=400)

            # Import via resource
            resource = DepartmentResource()
            return _checked_import(resource, dataset)   # v1.105.2

        except Exception as e:
            return Response({"error": str(e)}, status=400)
    @action(detail=False, methods=['get'])
    def download_demo_excel(self, request):
        # Only column headers
        columns = ["Department Name", "Department Code", "Description", "Active", "Branch"]

        # Empty DataFrame (only headers, no rows)
        df = pd.DataFrame(columns=columns)

        # Save to Excel in memory
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="xlsxwriter") as writer:
            df.to_excel(writer, index=False, sheet_name="Departments")

        buffer.seek(0)
        response = HttpResponse(
            buffer,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="department_demo.xlsx"'
        return response

    @action(detail=False, methods=['get'])
    def download_demo_csv(self, request):
        # Only column headers
        columns = ["Department Name", "Department Code", "Description", "Active", "Branch"]

        df = pd.DataFrame(columns=columns)

        buffer = io.StringIO()
        df.to_csv(buffer, index=False)

        response = HttpResponse(buffer.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="department_demo.csv"'
        return response
#DESIGNATION 
class DesignationViewSet(MasterGuardMixin, viewsets.ModelViewSet):
    master_prefix, employee_field = 'desgntn', 'emp_desgntn_id'
    queryset = desgntn_master.objects.all()
    serializer_class = DesgSerializer
    # authentication_classes = [SessionAuthentication,]
    permission_classes = [DesignationPermission,] 
    
    @action(detail=False, methods=['get'])
    def designation_report(self, request):
        queryset = desgntn_master.objects.all()
        resource = DesgtnReportResource()
        dataset = resource.export(queryset)

        # Get the fields from the resource
        fields = [field.column_name for field in resource.get_fields()]

        # Prepare JSON response
        data = [
            {field: row[field] if field != 'desgntn_is_active' else (True if row[field] else False)
            for field in fields}
            for row in dataset.dict
        ]
        print(data)
        return JsonResponse(data, safe=False)

    @action(detail=True, methods=['POST', 'GET'])
    def policies(self, request, pk=None):
        employee = self.get_object()
        if request.method == 'GET':
            family_members = employee.policies.all()
            serializer = CompanyPolicySerializer(family_members, many=True)
            return Response(serializer.data)   
    
    @action(detail=False, methods=['get'])
    def designation_excel_report(self,request):
        if request.method == 'GET':
            queryset = desgntn_master.objects.all()
            resource = DesgtnReportResource()
            dataset = resource.export(queryset)

            fields = [field.column_name for field in resource.get_fields()]
            # Create an Excel workbook
            wb = Workbook()
            ws = wb.active

            # Define default cell formats
            default_fill = PatternFill(start_color='FFC0CB', end_color='FFC0CB', fill_type='solid')  # pink background color
            default_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

            # Apply default styles to headings
            for col_num, field_name in enumerate(dataset.headers):
                ws.cell(row=1, column=col_num + 1, value=field_name)
                ws.cell(row=1, column=col_num + 1).fill = default_fill
                ws.cell(row=1, column=col_num + 1).alignment = default_alignment

            # Write data to the Excel file with boolean conversion
            for row_num, row in enumerate(dataset.dict, start=2):
                for col_num, field_name in enumerate(fields, start=1):
                    value = row[field_name]
                    if field_name == 'desgntn_is_active':
                        value = 'True' if value else 'False'
                    ws.cell(row=row_num, column=col_num, value=value)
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
            response['Content-Disposition'] = 'attachment; filename="designtn_Report.xlsx"'
            return response

    

#Designation BulkUpload
class DesignationBulkUploadViewSet(viewsets.ModelViewSet):
    queryset = desgntn_master.objects.all()
    serializer_class = DesgUploadSerializer
   
    @action(detail=False, methods=['post'])
    def bulk_upload(self, request):
        if not request.FILES.get('file'):
            return Response({"error": "Please provide a file."}, status=400)

        uploaded_file = request.FILES['file']
        file_name = uploaded_file.name.lower()

        try:
            dataset = Dataset()

            # Handle CSV
            if file_name.endswith('.csv'):
                dataset.load(uploaded_file.read().decode('utf-8-sig'), format='csv')

            # Handle Excel
            elif file_name.endswith('.xlsx') or file_name.endswith('.xls'):
                dataset.load(uploaded_file.read(), format='xlsx')

            else:
                return Response({"error": "Invalid file format. Only CSV or Excel files are supported."}, status=400)

            # Import via resource
            resource = DesignationResource()
            return _checked_import(resource, dataset)   # v1.105.2

        except Exception as e:
            return Response({"error": str(e)}, status=400)
    @action(detail=False, methods=['get'])
    def download_demo_excel(self, request):
        # Only column headers
        columns = ["Job Tittle", "Designation Code", "Description", "Active","Branch"]

        # Empty DataFrame (only headers, no rows)
        df = pd.DataFrame(columns=columns)

        # Save to Excel in memory
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="xlsxwriter") as writer:
            df.to_excel(writer, index=False, sheet_name="Designation")

        buffer.seek(0)
        response = HttpResponse(
            buffer,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="sample_designation_sheet.xlsx"'
        return response

    @action(detail=False, methods=['get'])
    def download_demo_csv(self, request):
        # Only column headers
        columns = ["Job Tittle", "Designation Code", "Description", "Active","Branch"]

        df = pd.DataFrame(columns=columns)

        buffer = io.StringIO()
        df.to_csv(buffer, index=False)

        response = HttpResponse(buffer.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="sample_designation_sheet.csv"'
        return response

#CATOGARY CRUD
class CatogoryViewSet(MasterGuardMixin, viewsets.ModelViewSet):
    master_prefix, employee_field = 'ctgry', 'emp_ctgry_id'
    queryset = ctgry_master.objects.all()
    serializer_class = CtgrySerializer
    # authentication_classes = [SessionAuthentication,]
    permission_classes = [CategoryPermission,] 

class CategoryBulkUploadViewSet(viewsets.ModelViewSet):
    queryset = ctgry_master.objects.all()
    serializer_class = CtgryUploadSerializer
    
    @action(detail=False, methods=['post'])
    def bulk_upload(self, request):
        if not request.FILES.get('file'):
            return Response({"error": "Please provide a file."}, status=400)

        uploaded_file = request.FILES['file']
        file_name = uploaded_file.name.lower()

        try:
            dataset = Dataset()

            # Handle CSV
            if file_name.endswith('.csv'):
                dataset.load(uploaded_file.read().decode('utf-8-sig'), format='csv')

            # Handle Excel
            elif file_name.endswith('.xlsx') or file_name.endswith('.xls'):
                dataset.load(uploaded_file.read(), format='xlsx')

            else:
                return Response({"error": "Invalid file format. Only CSV or Excel files are supported."}, status=400)

            # Import via resource
            resource = CategoryResource()
            return _checked_import(resource, dataset)   # v1.105.2

        except Exception as e:
            return Response({"error": str(e)}, status=400)
    @action(detail=False, methods=['get'])
    def download_demo_excel(self, request):
        # Only column headers
        columns = ["Category", "Category Code", "Description", "Active","Branch"]

        # Empty DataFrame (only headers, no rows)
        df = pd.DataFrame(columns=columns)

        # Save to Excel in memory
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="xlsxwriter") as writer:
            df.to_excel(writer, index=False, sheet_name="Category")

        buffer.seek(0)
        response = HttpResponse(
            buffer,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="sample_category_sheet.xlsx"'
        return response

    @action(detail=False, methods=['get'])
    def download_demo_csv(self, request):
        # Only column headers
        columns = ["Category", "Category Code", "Description", "Active","Branch"]

        df = pd.DataFrame(columns=columns)

        buffer = io.StringIO()
        df.to_csv(buffer, index=False)

        response = HttpResponse(buffer.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="sample_category_sheet.csv"'
        return response

class FiscalYearViewSet(viewsets.ModelViewSet):
    queryset = FiscalYear.objects.all()
    serializer_class = FiscalYearSerializer
    permission_classes = [FiscalYearPermission] 

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        # Create the FiscalYear instance
        self.perform_create(serializer)
        
        # Automatically create 12 FiscalPeriod instances with a gap of 30 days
        fiscal_year = serializer.instance
        start_date = fiscal_year.start_date
        for period_number in range(1, 13):
            period_start_date = start_date + timedelta(days=(period_number - 1) * 30)
            period_end_date = period_start_date + timedelta(days=29)
            FiscalPeriod.objects.create(
                fiscal_year=fiscal_year,
                period_number=period_number,
                start_date=period_start_date,
                end_date=period_end_date,
                branch=fiscal_year.branch_id
            )
        
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

class PeriodViewSet(viewsets.ModelViewSet):
    queryset = FiscalPeriod.objects.all()
    serializer_class = PeriodSerializer
    permission_classes = [FiscalYearPermission] 

class CompanyFiscalData(APIView):
    def get(self, request, company_id):
        try:
            fiscal_years = FiscalYear.objects.filter(company_id=company_id)
            fiscal_years_serializer = FiscalYearSerializer(fiscal_years, many=True)
            
            fiscal_periods = FiscalPeriod.objects.filter(company_id=company_id)
            fiscal_periods_serializer = PeriodSerializer(fiscal_periods, many=True)
            
            return Response({
                'fiscal_years': fiscal_years_serializer.data,
                'fiscal_periods': fiscal_periods_serializer.data
            })
        except:
            return Response(status=status.HTTP_404_NOT_FOUND)
        

# v1.18.0: approval screens for people who approve without an HR right (line managers, department heads, named approvers).
# The approval APIs already return the steps of the user; the menu only showed the screens to holders of the view right.
# The rights list of the user gets automatic codes "approver_<model>" (has an approval step of that kind) and "role_line_manager".
APPROVER_MODELS = (('calendars', 'LeaveApproval'), ('PayrollManagement', 'PayslipApproval'), ('OrganisationManager', 'AssetApproval'),
                   ('EmpManagement', 'ResignationApproval'), ('PayrollManagement', 'LoanApproval'), ('PayrollManagement', 'AdvanceSalaryApproval'),
                   ('PayrollManagement', 'AirticketApproval'), ('calendars', 'LateinEarlyoutApproval'), ('EmpManagement', 'DocumentApproval'),
                   ('EmpManagement', 'Approval'))


# v1.86.1 (BUG-010): the level (set-up) table of each kind of approval
LEVEL_MODELS = {('calendars', 'LeaveApproval'): 'calendars.LeaveApprovalLevels', ('calendars', 'LateinEarlyoutApproval'): 'calendars.LateinEarlyoutApprovalLevel',
                ('EmpManagement', 'DocumentApproval'): 'EmpManagement.DocumentApprovalLevel', ('EmpManagement', 'Approval'): 'EmpManagement.ApprovalLevel',
                ('PayrollManagement', 'LoanApproval'): 'PayrollManagement.LoanApprovalLevels', ('OrganisationManager', 'AssetApproval'): 'OrganisationManager.AssetApprovalLevel',
                ('EmpManagement', 'ResignationApproval'): 'EmpManagement.ResignationApprovalLevel', ('PayrollManagement', 'AdvanceSalaryApproval'): 'PayrollManagement.AdvanceCommonWorkflow',
                ('PayrollManagement', 'AirticketApproval'): 'PayrollManagement.AirticketWorkflow', ('PayrollManagement', 'PayslipApproval'): 'PayrollManagement.PayslipCommonWorkflow'}


def approver_codes(user):
    from django.apps import apps as _apps
    out = []
    for app, name in APPROVER_MODELS:
        try:
            m = _apps.get_model(app, name)
        except LookupError:
            continue
        try:
            if m.objects.filter(approver=user).exists():
                out.append(f'approver_{m._meta.model_name}')
        except Exception:
            continue
    try:
        E = _apps.get_model('EmpManagement', 'emp_master')
        if E.objects.filter(emp_reporting_manager=user, is_active=True).exists():
            out.append('role_line_manager')
            # v1.86.1 (BUG-010, BUG-011): a reporting manager approves the requests of the team in the standard chains (leave, late
            # in / early out, documents, general requests …) – the approval screens show from the start, not only after the first
            # request reached them (an ESS reporting manager could not find Late in / early out or Document approvals)
            for app, name in APPROVER_MODELS:
                c = f'approver_{name.lower()}'
                if c not in out and name != 'PayslipApproval':   # payroll is approved by payroll / finance, not the line manager
                    out.append(c)
    except Exception:
        pass
    try:   # v1.86.1 (BUG-010): a named approver of a level, or a level for a role the user has (e.g. "Payroll Manager"), sees the
        # approval screen before the first request reaches them
        from tenant_users.permissions.models import UserTenantPermissions as _UTP
        p = _UTP.objects.filter(profile_id=user.pk).first()
        roles = {str(n).strip().lower() for n in (p.groups.values_list('name', flat=True) if p else [])}
        for (app, name), lv in LEVEL_MODELS.items():
            c = f'approver_{name.lower()}'
            if c in out:
                continue
            try:
                L = _apps.get_model(*lv.split('.'))
            except LookupError:
                continue
            fields = {f.name for f in L._meta.concrete_fields}
            hit = L.objects.filter(approver=user).exists()
            if not hit and roles and 'role' in fields:
                hit = any(str(r or '').strip().lower() in roles for r in L.objects.exclude(role='').exclude(role__isnull=True).values_list('role', flat=True).distinct()[:200])
            if hit:
                out.append(c)
    except Exception:
        pass
    try:   # v1.86.1: a stand-in (delegate) approves for someone else – the same screens
        for app, name in APPROVER_MODELS:
            c = f'approver_{name.lower()}'
            if c in out:
                continue
            m = _apps.get_model(app, name)
            fields = {f.name for f in m._meta.get_fields()}
            if 'deligate_to' in fields and m.objects.filter(deligate_to=user).exists():
                out.append(c)
    except Exception:
        pass
    return out


class permissionviewset(viewsets.ModelViewSet):
    queryset = UserTenantPermissions.objects.all()
    serializer_class = PermissionSerializer


    # v1.26.0: a login invited from another ZEO account keeps its rights for this company apart (ZeoCloud
    # CompanyAccess) – changing them here must not change its rights in its own account
    def _invited(self, instance):
        try:
            from ZeoCloud.rights import access_of
            return access_of(instance.profile_id) is not None
        except ImportError:
            return False

    def _create_checked(self, request, *args, **kwargs):
        # v1.62.0 rights only for a login of this company: a row for a login of another company was saved, could not be opened
        # or removed here, and would have given that login rights in this company the day it was added to it
        from django.db import connection
        from UserManagement.models import CustomUser
        pid = request.data.get('profile')
        if not CustomUser.objects.filter(pk=pid if str(pid).isdigit() else 0, tenants__schema_name=connection.schema_name).exists():
            return Response({'profile': ['This login is not a user of this company – add it in Settings › Users first.']}, status=status.HTTP_400_BAD_REQUEST)
        if 'groups' in request.data:   # v1.62.0 isolation: only groups of this company
            from ZeoApps import groupscope
            raw = _qlist(getattr(request, 'data', request.POST), 'groups') if hasattr(request.data, 'getlist') else request.data.get('groups')
            ids = [g.get('id') if isinstance(g, dict) else g for g in (raw or [])]
            ok = groupscope.visible_ids() | set(groupscope.rows()) | set(groupscope.copy_map())
            if any(str(i).isdigit() and int(i) not in ok for i in ids):
                from Translations.i18n import tr
                return Response({'groups': [tr('Choose permission groups of this company only.')]}, status=status.HTTP_400_BAD_REQUEST)
        # v1.107.15 (manual retest of 1.107.14): the rights row of a login is shared by all its companies. A login of another
        # company that accepted an invitation here already has a row – with no group of THIS company – and Assign permissions ›
        # New refused it: "This user already has permission groups – change that row instead." Its groups for this company go
        # on that row (the other companies' groups are kept, as when the row is changed).
        ex = UserTenantPermissions.objects.filter(profile_id=pid).first()
        if ex is not None:
            from ZeoApps import groupscope
            cm = groupscope.copy_map()
            here = groupscope.visible_ids() | set(groupscope.rows()) | set(cm) | set(cm.values())
            from ZeoCloud import companyadmin as CA
            if not (set(ex.groups.values_list('id', flat=True)) & here) and not CA.is_admin(ex.profile_id, connection.schema_name):
                self.kwargs[self.lookup_url_kwarg or self.lookup_field] = ex.pk
                resp = self.update(request, partial=True)
                if getattr(resp, 'status_code', 500) == 200:
                    resp.status_code = status.HTTP_201_CREATED
                return resp
        return super().create(request, *args, **kwargs)

    def _isolated_update(self, request, instance, partial):
        """v1.62.0 isolation: the rights row of a login is shared by all its companies (public schema). A company changes only
        the groups it can see (the groups of the login's other companies are kept), templates are stored as this company's
        copies for its own users, a login that is in other companies keeps the template (the copy applies here through
        ZeoCloud/rights.py), and the administrator flag of a login of other companies is changed only by someone who
        administers all of them."""
        from ZeoApps import groupscope
        from Translations.i18n import tr
        from tenant_users.permissions.models import UserTenantPermissions as UTP
        sch = groupscope.schema()
        d = request.data
        plain = {k: d.get(k) for k in d.keys() if k != 'groups'} if hasattr(d, 'getlist') else {k: v for k, v in dict(d).items() if k != 'groups'}
        others = list(instance.profile.tenants.exclude(schema_name__in=[sch, 'public']).values_list('schema_name', flat=True))
        if 'is_superuser' in plain:
            # v1.67.7 (admin): administrator rights are per company now (ZeoCloud/companyadmin.py) – the change is for THIS
            # company only (before 1.67.7 a login of other companies could not be changed here: the flag was shared). Refused
            # when it would leave the company without an administrator, or by someone who is not its owner / administrator.
            want = str(plain.pop('is_superuser')).lower() in ('1', 'true', 'yes')
            from ZeoCloud import companyadmin as CA
            if want != CA.is_admin(instance.profile_id, sch):
                try:
                    CA.set_admin(instance.profile_id, sch, want, by=request.user, request=request)
                except CA.AdminError as e:
                    return Response({'is_superuser': [e.msg], 'code': e.code}, status=e.status)
            instance.is_superuser = want
        _ = others
        new_groups = None
        if 'groups' in d:
            raw = d.getlist('groups') if hasattr(d, 'getlist') else d.get('groups')
            ids = [g.get('id') if isinstance(g, dict) else g for g in (raw or [])]
            ids = [int(i) for i in ids if str(i).isdigit()]
            vis = groupscope.visible_ids() | set(groupscope.rows())
            cm = groupscope.copy_map()
            if any(i not in vis and i not in cm for i in ids):
                return Response({'groups': [tr('Choose permission groups of this company only.')]}, status=status.HTTP_400_BAD_REQUEST)
            ids = groupscope.substitute(ids)
            if others:
                back = {v: k for k, v in cm.items()}
                ids = [back.get(i, i) for i in ids]
            through = UTP.groups.through
            current = set(through.objects.filter(usertenantpermissions_id=instance.pk).values_list('group_id', flat=True))
            here = vis | set(cm) | set(cm.values())
            new_groups = sorted((current - here) | set(ids))
        ser = self.get_serializer(instance, data=plain, partial=partial or 'groups' not in plain)
        ser.is_valid(raise_exception=True)
        ser.save()
        if new_groups is not None:
            row = UTP.objects.get(pk=instance.pk)
            row._prefetched_objects_cache = {}
            row.groups.set(new_groups)
        groupscope.forget()
        return Response(self.get_serializer(UTP.objects.get(pk=instance.pk)).data)

    def _beyond_own(self, request):
        """v1.106.13 (security test): someone who may manage user rights but is not a company administrator can hand out only
        groups whose rights they hold themselves – not "Company administrators" or any group with more rights than their own"""
        if 'groups' not in request.data:
            return None
        from AccessControl.access import ctx
        c = ctx(request)
        if c.admin:
            return None
        from django.contrib.auth.models import Group, Permission
        raw = _qlist(getattr(request, 'data', request.POST), 'groups') if hasattr(request.data, 'getlist') else request.data.get('groups')
        ids = [int(i) for i in [g.get('id') if isinstance(g, dict) else g for g in (raw or [])] if str(i).isdigit()]
        need = set(f'{a}.{cn}' for a, cn in Permission.objects.filter(group__id__in=ids).values_list('content_type__app_label', 'codename'))
        if need - set(c.qcodes):
            from Translations.i18n import tr
            return Response({'groups': [tr('You can only give groups whose rights you have yourself. Ask a company administrator.')]},
                            status=status.HTTP_403_FORBIDDEN)
        return None

    def create(self, request, *args, **kwargs):   # noqa: F811 (v1.106.13 the rights check comes first)
        r = self._beyond_own(request)
        return r if r is not None else self._create_checked(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        r = self._beyond_own(request)   # v1.106.13
        if r is not None:
            return r
        instance = self.get_object()
        if not self._invited(instance):
            from django.db import connection
            if getattr(connection, 'schema_name', 'public') not in ('', 'public'):
                return self._isolated_update(request, instance, kwargs.get('partial', False))   # v1.62.0 isolation
            return super().update(request, *args, **kwargs)
        from django.contrib.auth.models import Group
        from django.db import connection
        from ZeoCloud.models import CompanyAccess
        from ZeoCloud import rights as overlay
        ca = CompanyAccess.objects.get(user_id=instance.profile_id, company__schema_name=connection.schema_name)
        if 'groups' in request.data:
            ids = [g.get('id') if isinstance(g, dict) else g for g in (request.data.get('groups') or [])]
            # v1.62.0 isolation: only groups of this company (another company's group id was accepted)
            from ZeoApps import groupscope
            ok = groupscope.visible_ids() | set(groupscope.rows()) | set(groupscope.copy_map())
            ids = groupscope.substitute([int(i) for i in ids if str(i).isdigit() and int(i) in ok])
            ca.groups = list(Group.objects.filter(id__in=ids).values_list('name', flat=True))
        if 'is_superuser' in request.data:
            _want = str(request.data.get('is_superuser')).lower() in ('1', 'true', 'yes')
            if _want != bool(ca.admin):   # v1.67.7 (admin): never the last administrator; only the owner / an administrator
                from ZeoCloud import companyadmin as CA
                try:
                    CA.check_change(instance.profile_id, connection.schema_name, _want, by=request.user)
                except CA.AdminError as e:
                    return Response({'is_superuser': [e.msg], 'code': e.code}, status=e.status)
            ca.admin = _want
        ca.save()
        overlay.forget()
        fresh = UserTenantPermissions.objects.get(pk=instance.pk)
        return Response(self.get_serializer(fresh).data)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if not self._invited(instance):
            return super().destroy(request, *args, **kwargs)
        from django.db import connection
        from ZeoCloud.models import CompanyAccess
        CompanyAccess.objects.filter(user_id=instance.profile_id, company__schema_name=connection.schema_name).update(groups=[], admin=False)
        from ZeoCloud import rights as overlay
        overlay.forget()
        return Response(status=status.HTTP_204_NO_CONTENT)
    def get_serializer_class(self):
        return PermissionSerializer

    def _mine_compact_cached(self, request):
        """v1.107.10 (QA 10/16 repeat): ?me=1 is part of every app start and read the ~5,600 rights of an administrator's groups each
        time (0.6–0.8 s of server time in a company with data, 123 KB). Kept per company and user under the rights version that every
        change of groups, rights or a user's groups moves on (AccessControl/access.py forget_rights), so a change shows at once."""
        from django.core.cache import cache
        from django.db import connection
        try:
            from AccessControl.access import _shared_version
            ver = _shared_version()
        except Exception:   # noqa: BLE001
            return self._mine_compact(request)
        key = f'zeo:me_rights:{getattr(connection, "schema_name", "public")}:{request.user.pk}:{ver}'
        try:
            hit = cache.get(key)
        except Exception:   # noqa: BLE001 – no cache: work it out
            hit = None
        if hit is not None:
            return hit
        out = self._mine_compact(request)
        try:
            cache.set(key, out, 600)
        except Exception:   # noqa: BLE001
            pass
        return out

    def _mine_compact(self, request):
        """v1.38.0: ?me=1 is asked by every page for the menu and the list rights, and it only needs the codenames.
        The full rows (name / app / model of ~1,600 permissions per group) were ~1 MB per page load; this is ~30 KB."""
        from django.db.models import Prefetch
        from django.contrib.auth.models import Permission
        rows = (UserTenantPermissions.objects.filter(profile_id=request.user.id).select_related('profile')
                .prefetch_related(Prefetch('groups__permissions', queryset=Permission.objects.select_related('content_type').only('id', 'codename', 'content_type__app_label')),
                                  Prefetch('user_permissions', queryset=Permission.objects.select_related('content_type').only('id', 'codename', 'content_type__app_label'))))
        out = []
        from ZeoApps.groupscope import label as _glabel
        for r in rows:
            codes = set()
            groups = []
            for g in r.groups.all():
                groups.append({'id': g.pk, 'name': _glabel(g), 'permissions': []})   # v1.62.0 isolation: the company's name of it
                codes.update(_menu_codes(g.permissions.select_related('content_type')))   # v1.105.1 a kit app's tick never stands for another app's screen of that name (rights team 1.105.2)
                codes.update(_kit_open_codes(g.permissions.filter(codename__startswith='view_').select_related('content_type')))   # v1.105.1 the app screens opened by a ticked "view" (menu); v1.105.4 one query
            codes.update(_menu_codes(r.user_permissions.select_related('content_type')))
            try:   # v1.107.3 (F-03): a member of "Company administrators" sees the company-administrator screens (HR setup wizard …)
                from ZeoApps.adminbranches import every_branch
                if every_branch(r.profile):
                    codes.add('zeo_company_admin')
            except Exception:   # noqa: BLE001
                pass
            # one de-duplicated list of codenames (the groups repeat the same ones; 45 groups were 5,000 entries)
            out.append({'id': r.pk, 'user': r.profile.username, 'is_superuser': r.is_superuser, 'is_staff': r.is_staff,
                        'profile': r.profile_id, 'groups': groups, 'user_permissions': [], 'codes': sorted(codes)})
        return out

    def list(self, request, *args, **kwargs):
        if request.query_params.get('me') in ('1', 'true') and request.user.is_authenticated:
            resp = Response(self._mine_compact_cached(request))
        else:
            resp = super().list(request, *args, **kwargs)
        try:   # v1.70.7: the caller's own row first – about 160 screens read "my rights" as the first row, and a company
            # administrator gets every user's row here (for the rights screens): with another user's row first, the administrator
            # was shown that user's rights (e.g. Settings › Form designer: "You do not have the right to see this page")
            data0 = resp.data.get('results') if isinstance(resp.data, dict) else resp.data
            if request.user.is_authenticated and isinstance(data0, list) and len(data0) > 1:
                own = [r for r in data0 if str(r.get('profile')) == str(request.user.pk)]
                if own and data0[0] is not own[0]:
                    data0[:] = own + [r for r in data0 if str(r.get('profile')) != str(request.user.pk)]
        except Exception:
            pass
        try:
            user = request.user
            data = resp.data.get('results') if isinstance(resp.data, dict) else resp.data
            if user.is_authenticated and not user.is_superuser and isinstance(data, list):
                codes = approver_codes(user)
                if codes:
                    row = next((r for r in data if str(r.get('profile')) == str(user.pk)), None)
                    if row is None:
                        row = {'profile': user.pk, 'is_superuser': False, 'groups': []}
                        data.append(row)
                    groups = list(row.get('groups') or [])
                    groups.append({'id': 0, 'name': 'Approver (automatic)', 'permissions': [{'codename': c, 'name': c} for c in codes]})
                    row['groups'] = groups
        except Exception:
            pass
        return resp

    def finalize_response(self, request, response, *args, **kwargs):   # v1.106.9 gap 33: the renderer is known only here
        response = super().finalize_response(request, response, *args, **kwargs)
        if getattr(self, 'action', None) == 'list' and getattr(response, 'status_code', 0) == 200:
            response = self._gzip(request, response)
        return response

    def _gzip(self, request, resp):
        # v1.106.9 (bulk test gap 33): Assign permissions loaded 2.1 MB (every right of every group of every user) – sent compressed
        # (about a tenth) when the browser accepts it; only this list, so no other answer changes
        try:
            if 'gzip' in (request.META.get('HTTP_ACCEPT_ENCODING') or ''):
                from django.utils.text import compress_string
                resp.render()
                if len(resp.content) > 200_000:
                    z = compress_string(resp.content)
                    resp.content = z
                    resp['Content-Encoding'] = 'gzip'
                    resp['Content-Length'] = str(len(z))
                    resp['Vary'] = 'Accept-Encoding'
        except Exception:   # noqa: BLE001 – sent as before
            pass
        return resp

    def get_queryset(self):
        user = self.request.user
        if user.is_authenticated:
            from django.db import connection
            # v1.62.0 speed: the permissions with their content type in the same query (app / model of each permission were
            # one query per permission per group per user – 4,500 queries and ~50 s for the Assign permissions page)
            from django.db.models import Prefetch
            _perms = Permission.objects.select_related('content_type')
            try:   # v1.106.13 only this company's groups (the serializer leaves the others out): a system administrator's groups of every
                from ZeoApps import groupscope as _gs   # company with all their rights were read into memory – the worker was killed
                _own = Group.objects.exclude(pk__in=_gs.foreign_ids())
            except Exception:   # noqa: BLE001
                _own = Group.objects.all()
            fast = UserTenantPermissions.objects.select_related('profile').prefetch_related(
                Prefetch('groups', queryset=_own.prefetch_related(Prefetch('permissions', queryset=_perms))))   # v1.106.13 the direct rights
            # are read per row by the serializer, and not for a system administrator (every right – 5,600 rows each: 126 users = 660,000)
            mine = self.request.query_params.get('me') in ('1', 'true')
            if self.request.query_params.get('own') in ('1', 'true'):   # v1.106.14 the caller's own row (full shape) – about 160 screens read only the
                return fast.filter(profile_id=user.id)                       # first row; a company administrator was sent every user's rights (37 MB)
            sch0 = getattr(connection, 'schema_name', 'public')
            company_admin = False
            if not user.is_superuser and not mine and sch0 != 'public' and user.tenants.filter(schema_name=sch0).exists():
                try:   # v1.26.0: the company administrator (e.g. a ZEO Cloud account owner) manages the rights of this company's users
                    from ZeoCloud.rights import is_admin
                    company_admin = is_admin(user, sch0)
                except ImportError:
                    company_admin = False
            if (user.is_superuser or company_admin) and not mine:
                # Superusers see the permissions of the users of this company (v1.22.0: not of every company – that
                # listed thousands of rows and the menu waited minutes for it)
                sch = getattr(connection, 'schema_name', 'public')
                return fast.filter(profile__tenants__schema_name=sch).distinct() if sch != 'public' else fast
            else:
                # Regular users only see their assigned permissions
                return fast.filter(profile_id=user.id)
        return UserTenantPermissions.objects.none() 
    # def get_queryset(self):
    # def get_queryset(self):
    #     user = self.request.user
    #     return UserTenantPermissions.objects.filter(profile=user)  # Optional filtering

    # serializer_class = PermissionSerializer

STANDARD_GROUP_NAMES = ('HR Manager', 'Payroll Manager')
STANDARD_GROUP_PREFIXES = ('Projects – ', 'CRM – ', 'Property – ', 'Maintenance – ', 'HSE – ')
try:   # v1.62.0 isolation: the full list (Asset Management, Accounting, People, HR operations, Business partners too)
    from ZeoApps.groupscope import STANDARD_GROUP_NAMES, STANDARD_GROUP_PREFIXES   # noqa: F811
except Exception:
    pass


def company_group_ids():
    """v1.22.0: the permission groups of the current company – standard role groups, groups made in it, groups of its users.
    v1.62.0 isolation: never another company's copies or groups; a template the company has its own copy of is replaced
    by the copy (ZeoApps/groupscope.py)."""
    from ZeoApps import groupscope
    return groupscope.visible_ids()


class Groupviewset(viewsets.ModelViewSet):
    queryset = Group.objects.all()
    serializer_class = GroupSerializer

    def get_queryset(self):
        from django.db import connection
        qs = super().get_queryset()
        if getattr(connection, 'schema_name', 'public') == 'public':
            return qs
        # v1.62.0 speed: the permissions and their content type prefetched (one query per permission before – Permission groups / Branch permissions pages)
        from django.db.models import Prefetch
        qs = qs.prefetch_related(Prefetch('permissions', queryset=Permission.objects.select_related('content_type')))
        qs = qs.filter(pk__in=company_group_ids()).order_by('name')   # v1.22.0: not the groups of other companies
        if getattr(self, 'action', None) == 'list' and self.request.query_params.get('all_apps') != '1':
            # v1.67.19 (apps): the role groups of the apps the company does not use are not listed (their rights stay as they are)
            from ZeoApps import groupscope, services as AS
            active = AS.active_keys()
            hide = [g.pk for g in Group.objects.filter(pk__in=company_group_ids()) if not AS.group_shown(groupscope.label(g), active)]
            if hide:   # a group someone of this company is in stays listed
                from tenant_users.permissions.models import UserTenantPermissions as UTP
                mine = UTP.objects.filter(profile__tenants__schema_name=connection.schema_name).values_list('id', flat=True)
                used = set(UTP.groups.through.objects.filter(group_id__in=hide, usertenantpermissions_id__in=mine).values_list('group_id', flat=True))
                hide = [x for x in hide if x not in used]
            if hide:
                qs = qs.exclude(pk__in=hide)
        return qs

    # ---- v1.62.0 isolation: the groups are shared (public schema) – a company changes only its own
    def _in_company(self):
        from django.db import connection
        return getattr(connection, 'schema_name', 'public') not in ('', 'public')

    def _template_mode(self, request):
        """A platform administrator maintaining the shared templates from inside a company (?scope=template)."""
        from ZeoApps import groupscope
        return request.query_params.get('scope') == 'template' and groupscope.is_platform_admin(request.user)

    def create(self, request, *args, **kwargs):
        from ZeoApps import groupscope
        from Translations.i18n import tr
        if not self._in_company():
            return super().create(request, *args, **kwargs)
        name = str(request.data.get('name') or '').strip()
        if name and groupscope.name_taken(name):
            return Response({'name': [tr('A permission group with this name exists in this company already.')]}, status=status.HTTP_400_BAD_REQUEST)
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        from ZeoApps import groupscope
        display = str(serializer.validated_data.get('name') or '').strip()
        if self._in_company():
            serializer.validated_data['name'] = groupscope.unique_name(display)   # v1.62.0 isolation: unique in the company only
        g = serializer.save()
        try:
            from ZeoApps.models import CompanyGroup
            CompanyGroup.objects.update_or_create(group_id=g.pk, defaults={'display_name': display if g.name != display else ''})
            groupscope.forget()
        except Exception:
            pass

    def update(self, request, *args, **kwargs):
        from ZeoApps import groupscope
        from Translations.i18n import tr
        if not self._in_company() or self._template_mode(request):
            return super().update(request, *args, **kwargs)
        partial = kwargs.pop('partial', False)
        g = self.get_object()
        ser = self.get_serializer(g, data=request.data, partial=partial)
        ser.is_valid(raise_exception=True)
        display = str(ser.validated_data.get('name') or '').strip() or groupscope.label(g)
        perms = ser.validated_data.get('permissions')
        if display.lower() != groupscope.label(g).strip().lower() and groupscope.name_taken(display, exclude_id=g.pk):
            return Response({'name': [tr('A permission group with this name exists in this company already.')]}, status=status.HTTP_400_BAD_REQUEST)
        reason = groupscope.shared_reason(g)
        if reason:
            # a shared group (standard template / used by other companies): this company gets its own copy, the others keep theirs
            c, moved = groupscope.customise(g, permissions=perms, display=display)
            data = dict(self.get_serializer(c).data)
            data.update(copied_from=g.pk, users_moved=moved, detail=tr(
                '"{0}" is shared by other companies, so your changes were saved in your company\'s own copy. Other companies are not affected.', display))
            return Response(data)
        from ZeoApps.models import CompanyGroup
        with transaction.atomic():
            if perms is not None:
                g.permissions.set(perms)
            if display != groupscope.label(g):
                g.name = display if g.name == display else groupscope.unique_name(display)
                g.save(update_fields=['name'])
                CompanyGroup.objects.update_or_create(group_id=g.pk, defaults={'display_name': display if g.name != display else ''})
        groupscope.forget()
        return Response(self.get_serializer(Group.objects.get(pk=g.pk)).data)

    def destroy(self, request, *args, **kwargs):
        from ZeoApps import groupscope
        from Translations.i18n import tr
        if not self._in_company() or self._template_mode(request):
            return super().destroy(request, *args, **kwargs)
        g = self.get_object()
        if (groupscope.rows().get(g.pk) or (None, ''))[0]:
            # this company's copy of a template: back to the standard group (its users get the template again)
            t, moved = groupscope.reset(g)
            return Response({'detail': tr('Your own copy was removed – this company uses the standard group "{0}" again.', groupscope.label(t) if t else ''),
                             'reset_to': t.pk if t else None, 'users_moved': moved}, status=status.HTTP_200_OK)
        reason = groupscope.shared_reason(g)
        if reason:
            return Response({'detail': groupscope.refuse_text(reason)}, status=status.HTTP_403_FORBIDDEN)
        resp = super().destroy(request, *args, **kwargs)
        try:
            from ZeoApps.models import CompanyGroup
            CompanyGroup.objects.filter(group_id=g.pk).delete()
            groupscope.forget()
        except Exception:
            pass
        return resp

class permviewset(viewsets.ModelViewSet):
    queryset = Permission.objects.select_related('content_type').order_by('id')
    serializer_class=permserializer

class DocNumberingviewset(BranchAccessMixin,viewsets.ModelViewSet):
    queryset = DocumentNumbering.objects.all()
    serializer_class = DocumentNumberingSerializer
    permission_classes = [DocumentNumberingPermission]

    def get_queryset(self):
        """v1.67.6 (setup) item 4: only the series of the active apps (?all=1: every series kept)."""
        qs = super().get_queryset()
        if self.request.query_params.get('all') in ('1', 'true'):
            return qs
        try:
            from ZeoApps.numbering import active_types
            return qs.filter(type__in=active_types())
        except Exception:
            return qs
    # def get_queryset(self):
    #     queryset = super().get_queryset()

    #     branch_id = self.request.query_params.get('branch_id')
    #     doc_type = self.request.query_params.get('type')

    #     if branch_id:
    #         queryset = queryset.filter(branch_id=branch_id)

    #     if doc_type:
    #         queryset = queryset.filter(type=doc_type)

    #     return queryset


from django.shortcuts import get_object_or_404
    
class FiscalYearDatesView(APIView):
    def get(self, request, fiscal_year_id):
        try:
            fiscal_year = FiscalYear.objects.get(id=fiscal_year_id)
        except FiscalYear.DoesNotExist:
            return Response({"error": "Fiscal year not found."}, status=status.HTTP_404_NOT_FOUND)

        start_date = fiscal_year.start_date
        end_date = fiscal_year.end_date

        if start_date is None or end_date is None:
            return Response({"error": "Fiscal year does not have valid start and end dates."}, status=status.HTTP_400_BAD_REQUEST)

        date_list = []
        current_date = start_date
        while current_date <= end_date:
            date_list.append(current_date)
            current_date += timedelta(days=1)

        return Response({
            "fiscal_year": fiscal_year.id,
            "branch": fiscal_year.branch_id.id,
            "dates": date_list
        })
    
class FiscalPeriodDatesView(APIView):
    def get(self, request, fiscal_year_id, period_number):
        try:
            fiscal_period = FiscalPeriod.objects.get(fiscal_year_id=fiscal_year_id, period_number=period_number)
        except FiscalPeriod.DoesNotExist:
            return Response({"error": "Fiscal period not found."}, status=404)

        start_date = fiscal_period.start_date
        end_date = fiscal_period.end_date

        date_list = []
        current_date = start_date
        while current_date <= end_date:
            date_list.append(current_date)
            current_date += timedelta(days=1)

        return Response({
            "fiscal_year": fiscal_period.fiscal_year.id,
            "period_number": fiscal_period.period_number,
            "branch": fiscal_period.branch.id,
            "dates": date_list
        })
    
class CompanyPolicyViewSet(viewsets.ModelViewSet):
    queryset = CompanyPolicy.objects.all()
    serializer_class = CompanyPolicySerializer
    permission_classes = [CompanyPolicyPermission]
    # v1.12.0: get_queryset already limits employees to the policies that apply to them; the central access layer
    # only adds the branch limit (else it kept just the policies naming the user)
    self_service_actions = ('list', 'retrieve', 'download_policy')
    
    def get_queryset(self):
        user = self.request.user

        if not user.is_authenticated:
            return CompanyPolicy.objects.none()

        # Admin can see all policies
        if user.is_superuser:
            return CompanyPolicy.objects.all()

        # v1.12.0 fix: HR with company-policy rights see the policies of their branches (they saw none before)
        from AccessControl.access import ctx as _ctx
        c = _ctx(self.request)
        if c.admin or c.codes & {'view_companypolicy', 'change_companypolicy', 'add_companypolicy', 'delete_companypolicy'}:
            qs = CompanyPolicy.objects.all()
            if c.branches is not None:
                qs = qs.filter(Q(branch__in=c.branches) | Q(branch__isnull=True)).distinct()
            return qs

        # v1.12.0 fix: employees see the policies that apply to them – assigned to them by name, or matching their
        # branch / department / category / designation (an empty rule matches everyone). The old code read
        # attributes that do not exist (emp_master / emp_branch) and so showed nothing.
        emp = emp_master.objects.filter(users=user).first()
        if emp is None:
            return CompanyPolicy.objects.filter(specific_users__id=user.id).distinct()
        rules = (Q(branch__isnull=True) | Q(branch=emp.emp_branch_id_id)) & \
            (Q(department__isnull=True) | Q(department=emp.emp_dept_id_id)) & \
            (Q(category__isnull=True) | Q(category=emp.emp_ctgry_id_id)) & \
            (Q(designation__isnull=True) | Q(designation=emp.emp_desgntn_id_id))
        has_rule = Q(branch__isnull=False) | Q(department__isnull=False) | Q(category__isnull=False) | Q(designation__isnull=False)
        return CompanyPolicy.objects.filter(
            Q(specific_users__id=user.id) | (rules & (has_rule | Q(specific_users__isnull=True)))
        ).distinct()
    
    # def get_queryset(self):
    #     user = self.request.user
    #     if user.is_authenticated:
    #         if user.is_superuser:
    #             return self.queryset
    #         # Get the employee's branch, department, and category
    #         emp_branch = user.emp_master.emp_branch_id
    #         emp_dept = user.emp_master.emp_dept_id
    #         emp_category = user.emp_master.emp_ctgry_id

    #         # Filter policies by matching the branch, department, and category
    #         return self.queryset.filter(
    #             branch=emp_branch,
    #             department=emp_dept,
    #             category=emp_category
    #         )
    #     return CompanyPolicy.objects.none()
    
    @action(detail=True, methods=['get'], url_path='download', url_name='download_policy')
    def download_policy(self, request, pk=None):
        policy = self.get_object()

        if not policy.policy_file:
            return Response({'error': 'File not found'}, status=status.HTTP_404_NOT_FOUND)

        file_extension = os.path.splitext(policy.policy_file.name)[1].lower()

        if file_extension == '.docx':
            return self.convert_docx_to_pdf(policy)

        elif file_extension == '.xlsx':
            return self.convert_xlsx_to_pdf(policy)
        elif file_extension == '.txt':
            return self.convert_txt_to_pdf(policy)

        elif file_extension == '.pdf':
            try:
                response = FileResponse(policy.policy_file.open(), content_type='application/pdf')
                response['Content-Disposition'] = f'attachment; filename="{policy.title}.pdf"'
                return response
            except FileNotFoundError:
                raise Http404("File not found")

        else:
            return Response({'error': 'Unsupported file format'}, status=status.HTTP_400_BAD_REQUEST)

    def convert_docx_to_pdf(self, policy):
        """
        Convert .docx content to a readable paragraph format in a PDF.
        """
        doc = Document(policy.policy_file)
        buffer = BytesIO()
        pdf_canvas = canvas.Canvas(buffer, pagesize=A4)
        width, height = A4
        y_position = height - 50  # Starting position for text
        
        # Read each paragraph and add it as text to the PDF
        for para in doc.paragraphs:
            if y_position < 50:  # Check if page needs to be advanced
                pdf_canvas.showPage()
                y_position = height - 50
            text = para.text
            pdf_canvas.drawString(50, y_position, text)
            y_position -= 20  # Move down for the next line

        pdf_canvas.save()

        buffer.seek(0)
        return FileResponse(buffer, as_attachment=True, filename=f'{policy.title}.pdf')

    def convert_xlsx_to_pdf(self, policy):
        """
        Convert .xlsx content to a paragraph-like format in a PDF.
        """
        policy.policy_file.open()
        workbook = load_workbook(policy.policy_file)
        sheet = workbook.active

        buffer = BytesIO()
        pdf_canvas = canvas.Canvas(buffer, pagesize=A4)
        width, height = A4
        y_position = height - 50  # Starting position for text

        # Iterate over rows and columns to format as paragraph-like text
        for row in sheet.iter_rows(values_only=True):
            row_text = ', '.join([str(cell) for cell in row if cell is not None])  # Join all cells with a comma
            if y_position < 50:  # Check if page needs to be advanced
                pdf_canvas.showPage()
                y_position = height - 50

            pdf_canvas.drawString(50, y_position, row_text)
            y_position -= 20  # Move down for the next line

        pdf_canvas.save()

        buffer.seek(0)
        return FileResponse(buffer, as_attachment=True, filename=f'{policy.title}.pdf')

    def convert_txt_to_pdf(self, policy):
        """
        Convert .txt content to a readable paragraph format in a PDF.
        """
        policy.policy_file.open()
        buffer = BytesIO()
        pdf_canvas = canvas.Canvas(buffer, pagesize=A4)
        width, height = A4
        y_position = height - 50  # Starting position for text

        # Read the .txt file line by line and write it to the PDF
        for line in policy.policy_file:
            if y_position < 50:  # Check if page needs to be advanced
                pdf_canvas.showPage()
                y_position = height - 50

            # Decode if it's a binary file (bytes) to text
            text = line.decode('utf-8').strip()
            pdf_canvas.drawString(50, y_position, text)
            y_position -= 20  # Move down for the next line

        pdf_canvas.save()

        buffer.seek(0)
        return FileResponse(buffer, as_attachment=True, filename=f'{policy.title}.pdf')
    
@api_view(['GET'])   # v1.56.1 a DRF view: sign-in and the user's own companies only (it answered without a login)
def list_data_in_schema(request):
    schema_name = request.GET.get('schema')  # Use explicit schema name if tenant is unavailable
    if not schema_name:
        return JsonResponse({"error": "Schema name is required"}, status=400)

    try:
        with schema_context(schema_name):
            branches = brnch_mstr.objects.all()
            departments = dept_master.objects.all()
            designations = desgntn_master.objects.all()
            categories = ctgry_master.objects.all()

            data = {
                'branches': [{'id': branch.id, 'name': branch.branch_name} for branch in branches],
                'departments': [{'id': dept.id, 'name': dept.dept_name} for dept in departments],
                'designations': [{'id': desig.id, 'name': desig.desgntn_job_title} for desig in designations],
                'categories': [{'id': cat.id, 'name': cat.ctgry_title} for cat in categories],
            }

            return JsonResponse(data)
    except Exception as e:
        logger.exception("schema-data"); return JsonResponse({"error": "The lists could not be read."}, status=400)

class AnnouncementViewSet(viewsets.ModelViewSet):
    queryset = Announcement.objects.all()
    serializer_class = AnnouncementSerializer
    # permission_classes = [permissions.IsAuthenticated]

    # def get_queryset(self):
    #     user = self.request.user
    #     employee = getattr(user, 'employee', None)

    #     if not employee:
    #         return Announcement.objects.none()

    #     return Announcement.objects.filter(
    #         Q(specific_employees=employee) | Q(branches=employee.branch),
    #         Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())
    #     ).distinct().order_by('-is_sticky', '-created_at')

    def perform_create(self, serializer):
        instance = serializer.save()
        # v1.107.2 (QA 8/16): the people it is for, each their own e-mail and bell, when it is published (a scheduled one: by the job)
        from .announcements import send_due
        transaction.on_commit(lambda: send_due([instance.pk]))

    def send_announcement_emails(self, announcement):   # v1.107.2 no longer used (kept for old callers): see announcements.send_due
        from .announcements import send_due
        return send_due([announcement.pk])

    def _old_send_announcement_emails(self, announcement):
        

        if not announcement.send_email:
            return

        config = EmailConfiguration.objects.filter(is_active=True).first()
        if not config or not config.email_host_user or not config.email_host_password:
            return

        recipients = set()
        recipients.update(emp.emp_personal_email for emp in announcement.specific_employees.all() if emp.emp_personal_email)
        for branch in announcement.branches.all():
            branch_employees = emp_master.objects.filter(emp_branch_id=branch)
            recipients.update(emp.emp_personal_email for emp in branch_employees if emp.emp_personal_email)

        subject = f"{'[Sticky] ' if announcement.is_sticky else ''}New Announcement: {announcement.title}"
        # body = announcement.message
        body = f"""
        Dear {announcement.message},

        {announcement.message}

        {'[Sticky]' if announcement.is_sticky else ''}
        {'[Expires on {}]'.format(announcement.expires_at) if announcement.expires_at else ''}

        Regards,
        HR Team
        """
        email = EmailMessage(
            subject,
            body,
            config.email_host_user,
            list(recipients),
        )

        if announcement.attachment:
            email.attach_file(announcement.attachment.path)

        email.send(fail_silently=True)
    # Mark announcement as viewed
    @action(detail=True, methods=['post'])
    def mark_as_viewed(self, request, pk=None):
        announcement = self.get_object()
        emp_id = request.data.get('employee_id')
        try:
            employee = emp_master.objects.get(id=emp_id)
        except emp_master.DoesNotExist:
            return Response({'error': 'Employee not found'}, status=404)

        view_obj, created = AnnouncementView.objects.get_or_create(announcement=announcement, employee=employee)
        return Response({'status': 'viewed', 'created': created})
class AnnouncementCommentViewSet(viewsets.ModelViewSet):
    queryset = AnnouncementComment.objects.all()
    serializer_class = AnnouncementCommentSerializer

    def create(self, request, *args, **kwargs):
        announcement_id = request.data.get('announcement')
        employee_id = request.data.get('employee')
        try:
            announcement = Announcement.objects.get(id=announcement_id)
            if not announcement.allow_comments:
                return Response({'error': 'Comments are disabled for this announcement.'}, status=400)
        except Announcement.DoesNotExist:
            return Response({'error': 'Announcement not found'}, status=404)

        return super().create(request, *args, **kwargs)

from django.db import transaction
def _branch_assets(request, qs):
    """v1.22.0 branch rights: assets have no branch and stay shared, except an asset currently handed out to an
    employee of another branch (company admins: unchanged)."""
    from AccessControl.access import allowed_branches
    mine = allowed_branches(request)
    if mine is None:
        return qs
    elsewhere = AssetAllocation.objects.filter(returned_date__isnull=True).exclude(employee__emp_branch_id__in=mine).values('asset_id')
    return qs.exclude(id__in=elsewhere)


class AssetTypeViewSet(viewsets.ModelViewSet):
    queryset = AssetType.objects.all()
    serializer_class = AssetTypeSerializer
    permission_classes = [AssetTypePermission]

    def list(self, request, *args, **kwargs):   # v1.106.10 (ESS check): the standard asset types of a company that has none
        try:
            from SelfService.request_defaults import ensure_asset_types
            ensure_asset_types(request.user)
        except Exception:   # noqa: BLE001
            pass
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        t = serializer.save()
        # v1.106.10 (ESS check): the chain made by the signal gets the type's branches (saved after the signal ran)
        brs = list(t.branch.all())
        if brs:
            for w in AssetApprovalWorkflow.objects.filter(asset_type=t):
                w.branch.set(brs)
  
class AssetMasterViewSet(viewsets.ModelViewSet):
    queryset = Asset.objects.all()
    serializer_class = AssetSerializer
    permission_classes = [AssetMasterPermission]

    def get_queryset(self):
        return _branch_assets(self.request, super().get_queryset())  # v1.22.0 branch rights
class _AssetSelfServiceAccess(permissions.BasePermission):
    """v1.12.0: these two viewsets had no permission classes (and the project default is empty).
    Logged in; reading is limited to the user's own rows by the central access layer unless they hold view_<model>;
    writes need add_/change_/delete_<model> (or company admin) – except that an employee may raise / withdraw
    their own asset request (`self_service_writes`)."""
    message = 'You do not have permission to do this.'

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        from AccessControl.access import ctx
        c = ctx(request)
        if c.admin:
            return True
        model = view.queryset.model._meta.model_name
        action_name = getattr(view, 'action', None)
        verb = {'create': 'add', 'destroy': 'delete'}.get(action_name, 'change')
        if f'{verb}_{model}' in c.codes:
            return True
        if action_name in getattr(view, 'self_service_writes', ()) and c.emp is not None:
            st = request.data.get('status') if hasattr(request.data, 'get') else None
            if action_name == 'create' and st and str(st).lower() != 'pending':
                self.message = 'A new request always starts as pending.'
                return False
            return True
        self.message = f'You do not have permission to {verb} {view.queryset.model._meta.verbose_name}.'
        return False

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        from AccessControl.access import ctx
        c = ctx(request)
        model = view.queryset.model._meta.model_name
        verb = {'create': 'add', 'destroy': 'delete'}.get(getattr(view, 'action', None), 'change')
        if c.admin or f'{verb}_{model}' in c.codes:
            return True
        # self-service: only an own request that is still pending, and never its status
        if str(getattr(obj, 'status', '')).lower() != 'pending':
            self.message = 'Only a pending request can be changed or withdrawn.'
            return False
        new_status = request.data.get('status') if hasattr(request.data, 'get') else None
        if new_status and str(new_status).lower() != str(obj.status).lower():
            self.message = 'You cannot change the status of your own request.'
            return False
        return True


class AssetRequestViewSet(viewsets.ModelViewSet):
    queryset = AssetRequest.objects.all()
    serializer_class = AssetRequestSerializer
    permission_classes = [_AssetSelfServiceAccess]
    self_service_writes = ('create', 'update', 'partial_update', 'destroy')   # own pending request only (the access layer checks the employee)


    def perform_create(self, serializer):
        with transaction.atomic():

            employee = serializer.validated_data.get('employee')
            document_number = serializer.validated_data.get('document_number')

            # ✅ Employee check
            if not employee:
                raise ValidationError("Employee is required.")

            # ✅ Branch fetch
            branch_id = employee.emp_branch_id or employee.work_location

            if not branch_id:
                raise ValidationError("Employee branch is missing in employee master.")

            try:
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch_id,
                    type='asset_request',
                )
            except DocumentNumbering.DoesNotExist:
                raise NotFound(
                    f"No document numbering configuration found for branch {branch_id} and asset request."
                )

            current_date = _zt_today()

            # ✅ Manual document validation
            if document_number:
                if doc_config.start_date and doc_config.end_date:
                    if not (doc_config.start_date <= current_date <= doc_config.end_date):
                        raise ValidationError(
                            "Document number cannot be assigned outside the valid date range."
                        )
            else:
                # ✅ Auto-generate document number
                document_number = doc_config.next_unused(AssetRequest)   # v1.37.1: skips numbers already used

            serializer.save(
                document_number=document_number,
                branch=branch_id
            )

    @action(detail=False, methods=['get'])
    def employee_request_history(self, request):
            employee_id = request.query_params.get('employee_id')
            if not employee_id:
                return Response({'error': 'Employee ID is required'}, status=status.HTTP_400_BAD_REQUEST)
            
            # v1.12.0: only rows the user may see (an employee used to read anybody's history)
            requests = self.filter_queryset(self.get_queryset()).filter(employee_id=employee_id).order_by('-request_date', '-id')

            # Manually serialize the fields you want
            history_data = []
            for request in requests:
                history_data.append({
                    'document_number': request.document_number,
                    'reason': request.reason,
                    'branch': request.branch.branch_name if request.branch else None,
                    'asset_type': request.asset_type.name if request.asset_type else None,
                    'status': request.status,
                    'created_at_date': request.request_date,  # v1.12.0: created_at_date does not exist
                })

            return Response(history_data, status=status.HTTP_200_OK)
    
class AssetAllocationViewSet(viewsets.ModelViewSet):
    queryset = AssetAllocation.objects.all()
    serializer_class = AssetAllocationSerializer
    permission_classes = [_AssetSelfServiceAccess]   # v1.12.0: employees could allocate assets to themselves
    @action(detail=True, methods=['post'])
    def return_asset(self, request, pk=None):
        allocation = self.get_object()
        condition = request.data.get('return_condition')
        returned_date = request.data.get('returned_date')  # Optional
        
        if not condition:
            return Response(
                {"error": "Return condition is required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            allocation.return_asset(condition, returned_date)
        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {"message": "Asset returned successfully."},
            status=status.HTTP_200_OK
        )
    
class AssetEmailTemplateViewset(viewsets.ModelViewSet):
    queryset = AssetEmailTemplate.objects.all()
    serializer_class = AssetEmailTemplateSerializer
    # Custom action to get the placeholders dynamically
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            'request': [
                '{{ asset_type }}',
                '{{ requested_asset }}',
                '{{ reason }}',
                # Add other request-related placeholders here
            ],
            'employee': [
                '{{ asset_type }}',
                '{{ requested_asset}}',
                '{{ reason }}',
                '{{ status }}',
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
                '{{ emp_designation_name }}',
                '{{ emp_joined_date }}'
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
    

class AssetNotificationsViewSet(viewsets.ModelViewSet):
    queryset = AssetNotification.objects.all()
    serializer_class = AssetNotifySerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return AssetNotification.objects.all().order_by('-created_at')
        # Normal user → show request notifications assigned directly to them
        qs = AssetNotification.objects.filter(
            Q(recipient_user=user.id, is_deligate=False) |
            Q(recipient_employee__users=user, is_deligate=False) & (Q(recipient_user__isnull=True) | Q(recipient_user=user.id)) |   # v1.73.1 (ESS test B19) not the approver's copy
            Q(deligate_user=user.id,is_deligate=True)
        ).distinct().order_by('-created_at')

        return qs

class AssetApprovalViewset(viewsets.ModelViewSet):
    queryset = AssetApproval.objects.all()
    serializer_class = AssetApprovalSerializer
    lookup_field = 'pk'

    def get_queryset(self):
        user = self.request.user

        qs = AssetApproval.objects.select_related(
            'asset_request',
            'approver'
        ).all()

        # ---------------- USER FILTER ---------------- #
        if not user.is_authenticated:
            return AssetApproval.objects.none()

        if not user.is_superuser:
            qs = qs.filter(
                Q(approver=user) |
                Q(deligate_to=user, is_deligate=True)
            )

        # ---------------- BRANCH FILTER ---------------- #
        branch_param = self.request.query_params.get('branch_id')

        branch_ids = []

        if branch_param and branch_param.lower() != 'null':

            branch_param = branch_param.strip()

            if branch_param.startswith('[') and branch_param.endswith(']'):
                branch_param = branch_param[1:-1]

            branch_ids = [
                int(i)
                for i in branch_param.split(',')
                if i.strip().isdigit()
            ]

        multi_branch = self.request.query_params.getlist('branch_id')

        if len(multi_branch) > 1:
            branch_ids = [
                int(i)
                for i in multi_branch
                if i.strip().isdigit()
            ]

        # ---------------- FIX: SAFE FILTER ---------------- #
        if branch_ids:
            qs = qs.filter(
                asset_request__branch__id__in=branch_ids
            )

        return qs.distinct()

    # ---------------- APPROVE ---------------- #
    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()
        approval.approve(note=request.data.get('note', ''))
        return Response({'status': 'approved'})

    # ---------------- REJECT ---------------- #
    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()
        approval.reject(note=request.data.get('note', ''))
        return Response({'status': 'rejected'})
    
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

                Document Number : {approval.asset_request.document_number}
                Employee        : {approval.asset_request.employee}
                Request Type    : {approval.asset_request.asset_type}
                Status          : {approval.asset_request.status}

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
            message=f"{approval.approver.username} has delegated request {approval.asset_request.document_number} to you.",
            delegate_user=approval.approver,
            template_type="asset_created",  # v1.106.9 (M4): a type the template screen offers
            context={
                **get_employee_context(approval.asset_request.employee),
                    "doc_number": approval.asset_request.document_number,
                    "request_type": approval.asset_request.asset_type.name,
                },
                email_template_model=AssetEmailTemplate,
                notification_model=AssetNotification,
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
            template_type="asset_created",  # v1.106.9 (M4): a type the template screen offers
            context={
                    **get_employee_context(approval.asset_request.employee),
                    "doc_number": approval.asset_request.document_number,
                    "request_type": approval.asset_request.asset_type.name,
                },
                email_template_model=AssetEmailTemplate,
                notification_model=AssetNotification,
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })
    
class AssetApprovalLevelViewset(viewsets.ModelViewSet):
    queryset =  AssetApprovalWorkflow.objects.all()
    serializer_class =  AssetApprovalWorkflowSerializer
    #permission_classes = [ApprovalLevelPermission]
    
class Asset_CustomFieldValueViewSet(viewsets.ModelViewSet):
    queryset = AssetCustomFieldValue.objects.all()
    serializer_class = AssetCustomFieldValueSerializer

class AssetCustomFieldViewSet(viewsets.ModelViewSet):   # v1.12.0: was defined twice
    queryset = AssetCustomField.objects.all()
    serializer_class = AssetCustomFieldSerializer


class AssetReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = AssetReport.objects.all()
    serializer_class = AssetReportSerializer
    
    def __init__(self, *args, **kwargs):
        super(AssetReportViewset, self).__init__(*args, **kwargs)
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request

    def get_available_fields(self):
        excluded_fields = {'id'}
        display_names = {
            "asset_type": "Asset Type",
            "name": "Name",
            "model": "Model",
            "purchase_date": "Purchase Date",
            "status": "Status",
            "condition": "Condition",
            "serial_number":"Serial Number"
        }
        
        asset_fields = [field.name for field in Asset._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        custom_fields = list(AssetCustomField.objects.values_list('custom_field', flat=True))        
        available_fields = {field: display_names.get(field, field) for field in asset_fields + custom_fields} 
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

            assets = _branch_assets(request, Asset.objects.all())  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, assets)
            file_path = report_file(file_name, 'AssetReport')  # Use 'file_name' provided by the user

            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format

            AssetReport.objects.create(file_name=file_name, report_data=report_rel(file_name, 'AssetReport'))
            return JsonResponse({
                'status': 'success',
                'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],
                'selected_fields_data': fields_to_include,
                
            })

        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)
    
    def ensure_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if AssetReport.objects.filter(file_name='std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            asset = Asset.objects.all() if self._branches() is None else _branch_assets(self.request, Asset.objects.all())  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, asset)
            file_path = report_file(file_name, 'AssetReport')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            AssetReport.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'AssetReport')}
            )

            print("Standard report generated successfully.")

        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = AssetReport.objects.get(file_name=self._std_name('std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except AssetReport.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    def generate_report_data(self, fields_to_include, assets):
        asset_fields = [field.name for field in Asset._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        report_data = []

        for asset in assets:
            # Get custom fields specific to the asset type
            asset_custom_fields = AssetCustomField.objects.filter(asset_type=asset.asset_type).values_list('custom_field', flat=True)
            employee_data = {}

            for field in fields_to_include:
                if field in asset_fields:
                    # Handle standard asset fields
                    value = getattr(asset, field, 'N/A')
                    if isinstance(value, date):
                        value = value.isoformat()  # Convert date to ISO format string
                elif field in asset_custom_fields:
                    # Handle custom fields specific to the asset type
                    custom_field_value = AssetCustomFieldValue.objects.filter(
                        asset=asset,
                        custom_field__custom_field=field
                    ).first()
                    value = custom_field_value.field_value if custom_field_value else 'N/A'
                else:
                    # Field not found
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
            report = AssetReport.objects.get(id=report_id)
            report_file_path = os.path.join(settings.MEDIA_ROOT, report.report_data.name)  # Assuming report_data is a FileField
            with open(report_file_path, 'r') as file:
                report_content = json.load(file)  # Load content of the report file as JSON
        except AssetReport.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)
        print("reportcontnt",report_content)
        # If no fields are selected for filtration, default to all existing fields in the report
        if not selected_fields:
            if report_content:
                selected_fields = list(report_content[0].keys())  # Default to all keys in the first record
            else:
                selected_fields = []  # No data in the report

        # Fetch employees data from emp_master
        employees = _branch_assets(request, Asset.objects.all())  # v1.22.0 branch rights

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
                    custom_field_value = AssetCustomField.objects.filter(Asset=employee, field_name=field).first()
                    if custom_field_value:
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
            report_instance = AssetReport.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except (AssetReport.DoesNotExist, json.JSONDecodeError) as e:
            return HttpResponse(f'Report not found or invalid JSON format: {str(e)}', status=404)

        selected_fields = [key for key in request.data.keys() if key != 'report_id']
        filter_criteria = {}

        for field in selected_fields:
            values = [str(val).strip() for val in _qlist(request.data, field) if str(val).strip()]
            if values:
                filter_criteria[field] = values

        field_names = {
            "Asset Type":"asset_type",
            "Name":"name",
            "Model":"model" ,
            "Purchase Date":"purchase_date",
            "Status":"status",
            "Condition":"condition",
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
class AssetTransactionReportViewset(BranchReportMixin, viewsets.ModelViewSet):  # v1.22.0 branch rights
    queryset = AssetTransactionReport.objects.all()
    serializer_class = AssetTransactionReportSerializer

    def list(self, request, *args, **kwargs):
        # v1.7.0: the standard report was never created for this screen, so it always showed no rows
        pass   # v1.107.23 (P3 speed): the standard report is rebuilt when the list is opened (BranchReportMixin.initial), not for every request
        return super().list(request, *args, **kwargs)

    def get_available_fields(self):
        excluded_fields = {'id'}
        included_emp_master_fields = { 'emp_first_name', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id','emp_branch_id'}
        
        display_names = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "emp_joined_date": "Joining Date",
            "emp_branch_id":"Branches",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "asset":"Asset",
            "assigned_date":"Assigned Date",
            "returned_date":"returned_date",
            "return_condition":"Return Condition",
            "returned_date":"Returned Date"


           
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name in included_emp_master_fields]
        asset_fields = [field.name for field in AssetAllocation._meta.get_fields() if isinstance(field, Field) and field.name not in excluded_fields]
        
        available_fields = {field: display_names.get(field, field) for field in emp_master_fields + asset_fields}
        return available_fields
    @action(detail=False, methods=['get'])
    def select_asset_fields(self, request, *args, **kwargs):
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
            
            generalreport = limit_by_branch(request, AssetAllocation.objects.all(), branch_path='employee__emp_branch_id')  # v1.22.0 branch rights
            # documents = self.filter_documents_by_date_range(documents)

            report_data = self.generate_report_data(fields_to_include,generalreport)
            file_path = report_file(file_name, 'AssetTransactionReport')
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)  # Serialize dates to string format


            AssetTransactionReport.objects.create(file_name=file_name, report_data=report_rel(file_name, 'AssetTransactionReport'))
            return JsonResponse({'status': 'success', 'file': str(file_path).replace('\\', '/').rsplit('/', 1)[-1],'selected_fields_data': fields_to_include,})
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=405)

   
    def general_standard_report_exists(self):
        # Update the standard report if it exists, otherwise create a new one
        if AssetTransactionReport.objects.filter(file_name='assetTransaction_std_report').exists():
            self.generate_standard_report()
        else:
            self.generate_standard_report()
    
    def generate_standard_report(self):
        try:
            file_name = self._std_name('assetTransaction_std_report')  # v1.22.0 branch rights
            fields_to_include = self.get_available_fields().keys()
            generalreport = self._fast(self._scoped(AssetAllocation.objects.all(), 'employee__emp_branch_id'))  # v1.22.0 branch rights

            report_data = self.generate_report_data(fields_to_include, generalreport)
            file_path = report_file(file_name, 'AssetTransactionReport')

            # Save report data to a file
            with open(file_path, 'w') as file:
                json.dump(report_data, file, default=str)

            # Update or create the standard report entry in the database
            AssetTransactionReport.objects.update_or_create(
                file_name=file_name,
                defaults={'report_data': report_rel(file_name, 'AssetTransactionReport')}
            )
        except Exception as e:
            print(f"Error generating standard report: {str(e)}")

    @action(detail=False, methods=['get'])
    def std_report(self, request, *args, **kwargs):
        try:
            # Ensure the standard report is up-to-date
            self.generate_standard_report()
            report = AssetTransactionReport.objects.get(file_name=self._std_name('assetTransaction_std_report'))  # v1.22.0 branch rights
            serializer = self.get_serializer(report)
            return Response(serializer.data)
        except AssetTransactionReport.DoesNotExist:
            return Response({"error": "Standard report not found."}, status=status.HTTP_404_NOT_FOUND)
    
    def generate_report_data(self, fields_to_include,generalreport):
        column_headings = {
            "employee": "Employee Code",
            "emp_first_name": "First Name",
            "branch": "Branch",
            "emp_dept_id": "Department",
            "emp_desgntn_id": "Designation",
            "emp_ctgry_id": "Category",
            "asset":"Asset",
            "assigned_date":"Assigned Date",
            "returned_date":"returned_date",
            "return_condition":"Return Condition"
        }

        emp_master_fields = [field.name for field in emp_master._meta.get_fields() if isinstance(field, Field) and field.name != 'id']
        general_request_fields = [field.name for field in AssetAllocation._meta.get_fields() if isinstance(field, Field) and field.name != 'id']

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
            report_instance = AssetTransactionReport.objects.get(id=report_id)
            report_data = json.loads(report_instance.report_data.read().decode('utf-8'))
        except AssetTransactionReport.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Report not found'}, status=404)

        # Filter data by date range
        date_filtered_data = [
            row for row in report_data
            if 'created_at_date' in row and row['assigned_date'] and
            start_date <= datetime.fromisoformat(row['assigned_date']) <= end_date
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
            report_instance = get_object_or_404(AssetTransactionReport, id=report_id)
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
class GratuityTableViewset(viewsets.ModelViewSet):
    queryset = GratuityTable.objects.all()
    serializer_class = GratuityTableSerializer

from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from .models import Folder, Document
from .serializer import FolderSerializer, DocumentSerializer


class FolderViewSet(viewsets.ModelViewSet):
    queryset = Folder.objects.all().select_related('parent', 'created_by')
    serializer_class = FolderSerializer
    # permission_classes = [IsAuthenticated]

    # def perform_create(self, serializer):
    #     serializer.save(created_by=self.request.user)

    @action(detail=False, methods=['get'])
    def root_folders(self, request):
        """Return top-level folders (where parent is null)."""
        folders = self.filter_queryset(Folder.objects.filter(parent__isnull=True))  # v1.22.0 branch rights: same row rules as the list
        serializer = self.get_serializer(folders, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def children(self, request, pk=None):
        """Return all subfolders and documents of this folder."""
        folder = self.get_object()
        serializer = self.get_serializer(folder)
        return Response(serializer.data)


class DocumentViewSet(viewsets.ModelViewSet):
    queryset = Document.objects.all().select_related('folder', 'uploaded_by')
    serializer_class = DocumentSerializer
    # permission_classes = [IsAuthenticated]

    # def perform_create(self, serializer):
    #     serializer.save(uploaded_by=self.request.user)

    @action(detail=False, methods=['get'])
    def by_folder(self, request):
        """Filter documents by folder id"""
        folder_id = request.query_params.get('folder_id')
        if not folder_id:
            return Response({"error": "folder_id parameter is required"}, status=400)

        docs = self.filter_queryset(Document.objects.filter(folder_id=folder_id))  # v1.22.0 branch rights: same row rules as the list
        serializer = self.get_serializer(docs, many=True)
        return Response(serializer.data)
    
class EscalationRuleViewSet(viewsets.ModelViewSet):
    """
    API for managing escalation settings on each approval level.
    """
    serializer_class = EscalationRuleSerializer
    queryset = AssetApprovalLevel.objects.all().order_by('workflow__asset_type', 'level')

    def get_queryset(self):
        queryset = super().get_queryset()
        asset_type_id = self.request.query_params.get('asset_type')
        branch_id = self.request.query_params.get('branch')

        # ✅ FIX 1: correct relation path
        if asset_type_id:
            queryset = queryset.filter(workflow__asset_type_id=asset_type_id)

        # ✅ FIX 2: ManyToMany safe filter
        if branch_id:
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

        return Response(
            {"message": "Escalation rule reset successfully"},
            status=200
        )



class UserBranchAccessViewSet(viewsets.ModelViewSet):
    queryset = UserBranchAccess.objects.all()
    serializer_class = UserBranchAccessSerializer
class UserAccessibleBranchListAPIView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request):
        # v1.22.0 branch rights: exactly the branches the access layer allows – all for company admins; else every
        # "User branch access" row (not only the first) with the employee's own branch as fallback
        from AccessControl.access import allowed_branches
        mine = allowed_branches(request)
        branches = brnch_mstr.objects.all() if mine is None else brnch_mstr.objects.filter(id__in=mine)

        serializer = BranchSerializer(branches, many=True)
        return Response(serializer.data)
class BranchGeoFenceViewSet(viewsets.ModelViewSet):
    queryset = BranchGeoFence.objects.all()
    serializer_class = BranchGeoFenceSerializer


class StandardMastersView(APIView):
    """GET ?kind=department|designation|category → the standard list with what already exists.
    POST {kind, branches?} → adds the missing ones and links them to the branches (default: the user's branches)."""
    CODES = {'department': 'add_dept_master', 'designation': 'add_desgntn_master', 'category': 'add_ctgry_master',
             # v1.40.1: the three skill masters of the employee page (Languages, Marketing skills, Programming skills)
             'language': 'add_languageskill', 'marketing': 'add_marketingskill', 'programming': 'add_programminglanguageskill'}
    SKILLS = ('language', 'marketing', 'programming')

    def _check(self, request, kind):
        from AccessControl.access import ctx
        if kind not in self.CODES:
            return Response({'detail': 'kind must be department, designation, category, language, marketing or programming.'}, status=status.HTTP_400_BAD_REQUEST)
        c = ctx(request)
        if not (c.admin or self.CODES[kind] in c.codes):
            return Response({'detail': 'You may not add records to this list.'}, status=status.HTTP_403_FORBIDDEN)
        return None

    def get(self, request):
        from . import defaults
        kind = request.query_params.get('kind', '')
        bad = self._check(request, kind)
        if bad:
            return bad
        if kind in self.SKILLS:   # v1.40.1
            return Response({'kind': kind, 'items': defaults.preview_skills(kind)})
        return Response({'kind': kind, 'items': defaults.preview(kind)})

    def post(self, request):
        from . import defaults
        from AccessControl.access import ctx
        kind = request.data.get('kind', '')
        bad = self._check(request, kind)
        if bad:
            return bad
        if kind in self.SKILLS:   # v1.40.1: no branches – the skill masters are company-wide
            return Response(defaults.load_skills(kind), status=status.HTTP_200_OK)
        c = ctx(request)
        allowed = list(c.branches) if getattr(c, 'branches', None) else list(brnch_mstr.objects.values_list('id', flat=True))
        wanted = request.data.get('branches') or allowed
        branches = [b for b in brnch_mstr.objects.filter(id__in=wanted) if b.id in allowed]
        result = defaults.load(kind, branches, request.user if request.user.is_authenticated else None)
        if kind == 'department':
            try:
                result['religions'] = defaults.load_religions()
            except Exception:
                pass
        return Response(result, status=status.HTTP_200_OK)


_KIT_IDX = {}
_OTHER_CRUD = None


def _menu_codes(perms):
    """v1.105.1 the codenames for the menu (?me=1). The menu matches a codename alone, so a View / Add / Change / Delete tick of an
    app kit screen whose name another app also has (Maintenance "asset" and HR "asset", Sales and HR "announcement" …) is left out:
    it would show the other app's screen. The app kit screens are opened by their 'open:' codes (below) instead."""
    global _OTHER_CRUD
    try:
        from zeo.appkit.engine import REGISTRY
        if _OTHER_CRUD is None:
            from django.apps import apps as _apps
            _OTHER_CRUD = {f'{v}_{m._meta.model_name}' for m in _apps.get_models() if m._meta.app_label not in REGISTRY
                           for v in ('view', 'add', 'change', 'delete')}
    except Exception:   # noqa: BLE001
        return {p.codename for p in perms}
    out = set()
    for p in perms:
        lab = getattr(getattr(p, 'content_type', None), 'app_label', '')
        if lab in REGISTRY and p.codename in _OTHER_CRUD:
            continue
        out.add(p.codename)
    return out


def _kit_open_codes(perms):
    """v1.105.1 'open:<app page>/<screen>' for every app screen whose record type the group may view (Settings › Permission groups:
    the View tick of e.g. "Sales › Quotation / order") – the menu shows those screens and the app's home, as it does for the app roles"""
    out = set()
    try:
        from zeo.appkit.engine import REGISTRY
        # v1.105.4 the screens of each app by their model, once (was a loop over every register for every right, and a query per right)
        n = sum(len(a.regs) for a in REGISTRY.values())
        idx = _KIT_IDX.get(n)   # rebuilt when more apps have registered their screens
        if idx is None:
            idx = {}
            for label, app in REGISTRY.items():
                for k, r in app.regs.items():
                    idx.setdefault((label, r.model._meta.model_name), []).append((app.slug, k))
            _KIT_IDX.clear()
            _KIT_IDX[n] = idx
        for p in perms:
            if not p.codename.startswith('view_'):
                continue
            for slug, k in idx.get((getattr(p.content_type, 'app_label', ''), p.codename[5:]), ()):
                out.add(f'open:{slug}/{k}')
                out.add(f'open:{slug}')
    except Exception:   # noqa: BLE001
        pass
    return out

