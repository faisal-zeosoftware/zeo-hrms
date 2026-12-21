from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
from django.shortcuts import render
from .models import (SalaryComponent,EmployeeSalaryStructure,PayslipComponent,Payslip,PayrollRun,LoanType,LoanApplication,
                     LoanRepayment,LoanApprovalLevels,LoanApproval,PayslipApproval,PayslipCommonWorkflow,AdvanceSalaryRequest,AdvanceSalaryApproval,AdvanceCommonWorkflow,AirTicketPolicy,AirTicketAllocation,AirTicketRequest,
                     LoanEmailTemplate,LoanNotification,AdvanceSalaryEmailTemplate,AdvanceSalaryNotification,AirTicketRule,AirticketApproval,AirticketEmailTemplate,AirticketWorkflow,PayStructure,PayslipLeave,AirticketApprovalWorkflow,AdvanceApprovalWorkflow,LoanApprovalWorkflow,PayslipApprovalWorkflow,AirticketNotification,
                     SalaryRevisionHistory,SalaryStructure,LeaveEncashment,PayrollRunBranch)

from .serializer import (SalaryComponentSerializer,EmpBulkuploadSalaryStructureSerializer,EmployeeSalaryStructureSerializer,PayslipSerializer,PaySlipComponentSerializer,LoanTypeSerializer,LoanApplicationSerializer,LoanRepaymentSerializer,
                         LoanApprovalSerializer,LoanApprovalLevelsSerializer,PayrollRunSerializer,PayslipConfirmedSerializer,SIFSerializer,AdvanceSalaryRequestSerializer,AdvanceSalaryApprovalSerializer,AdvanceCommonWorkflowSerializer,PayslipCommonWorkflowSerializer,PayslipApprovalSerializer,AirTicketPolicySerializer,AirTicketAllocationSerializer
                         ,AirTicketRequestSerializer,LoanEmailTemplateSerializer,LoanNotificationSerializer,AdvSalaryEmailTemplateSerializer,AdvSalaryNotificationSerializer,AirTicketRuleSerializer,AirticketEmailTemplateSerializer,AirticketEscalationRuleSerializer,AirticketWorkflowSerializer,AirtcketApprovalSerializer,LoanEscalationRuleSerializer,
                         AdvSalaryEscalationRuleSerializer,PayStructureSerializer,PayslipLeaveSerializer,AirticketApprovalWorkflowSerializer,AdvanceApprovalWorkflowSerializer,LoanApprovalWorkflowSerializer,PayslipApprovalWorkflowSerializer,AirticketNotifySerializer,SalaryRevisionHistorySerializer,SalaryStructureSerializer,BenefitLiabilitySerializer,
                         DetailedPayslipSerializer,LeaveEncashmentSerializer
                         )

from rest_framework import status,generics,viewsets,permissions
from .permissions import(SalaryComponentPermission,EmployeeSalaryStructurePermission,PayrollRunPermission,PayslipComponentPermission,PayslipPermission)
from .resource import EmployeeSalaryStructureResource
from EmpManagement.models import emp_master
from rest_framework.decorators import action
from OrganisationManager.models import DocumentNumbering
from django.core.exceptions import ValidationError
from decimal import Decimal, InvalidOperation,ROUND_HALF_UP
from rest_framework.response import Response
from django.utils import timezone
from rest_framework.exceptions import NotFound
from tablib import Dataset
from rest_framework.parsers import MultiPartParser, FormParser
from django.db import transaction
from .utils import generate_payslip_pdf,get_employee_benefit_liability,evaluate_formula
from .models import (SalaryComponent,EmployeeSalaryStructure,PayrollRun,Payslip,PayslipComponent,LoanType,LoanApplication,
                     LoanRepayment,LoanApprovalLevels,LoanApproval)
from .serializer import (SalaryComponentSerializer,EmployeeSalaryStructureSerializer,PayslipSerializer,PaySlipComponentSerializer,LoanTypeSerializer,LoanApplicationSerializer,LoanRepaymentSerializer,
                         LoanApprovalSerializer,LoanApprovalLevelsSerializer,PayrollRunSerializer)
from rest_framework import status,generics,viewsets,permissions
from datetime import datetime
import logging
from django_tenants.utils import get_tenant_model
from django.http import HttpResponse
from rest_framework.views import APIView
import csv
from rest_framework import serializers
import pytz
from .tasks import send_payslip_email_task,accrue_air_tickets
from django.db import connection
from django.db.models import Q
from openpyxl import Workbook
from tablib import Dataset
from openpyxl.styles import PatternFill,Alignment,Font,NamedStyle,Border, Side
from django.http import HttpResponse
import io
from UserManagement.models import CustomUser
from django.core.mail import send_mail
from EmpManagement.utils import send_notification_email,get_employee_context
from django.shortcuts import get_object_or_404, redirect
from calendars .models import leave_type,emp_leave_balance
from decimal import Decimal, InvalidOperation
from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.response import Response

from EmpManagement.models import emp_master
from calendars.models import leave_type, emp_leave_balance
from PayrollManagement.models import EmployeeSalaryStructure, LeaveEncashment
from PayrollManagement.utils import  evaluate_formula
from PayrollManagement.signals import get_formula_variables
from AccessControl.access import limit_by_branch, check_branch, allowed_branches, run_in_branches, deny_branch  # v1.22.0 branch rights




# Set up logging
logger = logging.getLogger(__name__)
# Create your views here.


class _SalaryComponentRights(permissions.BasePermission):
    """v1.11.0: anyone logged in could create or change salary components before; reading stays open (payslips)."""
    message = 'You may not change salary components.'

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS or getattr(view, 'action', '') in ('formula_help', 'check_formula'):
            return True
        from Chatter.views import has_code
        return has_code(request, 'add_salarycomponent', 'change_salarycomponent', 'delete_salarycomponent')


class SalaryComponentViewSet(viewsets.ModelViewSet):
    queryset = SalaryComponent.objects.select_related('branch').all()   # v1.67.19: branch_name
    serializer_class = SalaryComponentSerializer
    permission_classes = [_SalaryComponentRights]

    # v1.67.19: a component saved on this screen is paid only to the employees it is assigned to (not to the whole branch)
    def perform_create(self, serializer):
        from .signals import assigned_only
        with assigned_only():
            serializer.save()

    def perform_update(self, serializer):
        from .signals import assigned_only
        with assigned_only():
            serializer.save()

    @action(detail=False, methods=['get'], url_path='formula-help')
    def formula_help(self, request):
        """v1.11.0: everything a formula may use – for the formula writer."""
        from .formula import known_names, FUNCTIONS, OPERATORS, VARIABLES
        known = known_names()
        comps = [{'name': k, 'label': v} for k, v in known.items() if v.startswith('Component:')]
        leaves = [{'name': k, 'label': v} for k, v in known.items() if k.startswith('leave_balance_')]
        stat = [{'name': k, 'label': v} for k, v in known.items() if k.startswith('stat_') or k.startswith('statutory_')]   # v1.31.0
        return Response({'variables': [{'name': k, 'label': v} for k, v in VARIABLES.items()] + stat, 'components': comps, 'leave_balances': leaves,
                         'statutory': stat,
                         'functions': [{'name': k, 'label': v} for k, v in FUNCTIONS.items()], 'operators': OPERATORS})

    @action(detail=False, methods=['post'], url_path='check-formula')
    def check_formula(self, request):
        """v1.11.0: {formula, code?, name?, employee?, month?, year?} → problems, and the value for one employee."""
        from .formula import problems, calculate, names_in
        from .signals import get_formula_variables
        from calendar import monthrange
        from datetime import date as _date
        formula = (request.data.get('formula') or '').strip()
        errs = problems(formula, own_code=request.data.get('code') or None, own_name=request.data.get('name')) if formula else ['The formula is empty.']
        out = {'ok': not errs, 'problems': errs}
        emp_id = request.data.get('employee')
        if emp_id and not errs:
            from EmpManagement.models import emp_master
            emp = emp_master.objects.filter(pk=emp_id).first()
            if emp:
                today = _zt_today()
                y, m = int(request.data.get('year') or today.year), int(request.data.get('month') or today.month)
                v = get_formula_variables(emp, _date(y, m, 1), _date(y, m, monthrange(y, m)[1]))
                value, err, warns = calculate(formula, v)
                names, _, _ = names_in(formula)
                lower = {k.lower(): k for k in v}
                def _fmt(x):
                    try:
                        return f'{Decimal(str(x)).quantize(Decimal("0.01"), rounding='ROUND_HALF_UP'):,}'
                    except Exception:
                        return str(x)
                used = {n: _fmt(v.get(n, v.get(lower.get(n.lower(), ''), ''))) for n in sorted(names)}
                try:   # v1.67.19: a payslip line holds at most 99,999,999.99 – say so instead of "OK"
                    if value is not None and abs(Decimal(str(value))) > Decimal('99999999.99'):
                        warns = list(warns or []) + ['The result is more than 99,999,999.99, the largest amount a payslip line can hold – check the formula.']
                except Exception:
                    pass
                out.update({'employee': f'{emp.emp_first_name} ({emp.emp_code})', 'period': f'{m:02d}/{y}', 'value': str(value), 'error': err,
                            'warnings': warns, 'used': used})
        return Response(out)
    @action(detail=False, methods=['get'])
    def fixed_components(self, request):
        queryset = self.get_queryset().filter(component_value_type='fixed')
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)
    @action(detail=False, methods=['get'])
    def variable_components(self, request):
        queryset = self.get_queryset().filter(component_value_type='variable')
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)


class EmployeeSalaryStructureViewSet(viewsets.ModelViewSet):
    queryset = EmployeeSalaryStructure.objects.all()
    serializer_class = EmployeeSalaryStructureSerializer

    def perform_create(self, serializer):
        # v1.67.19 ("+ New salary assignment"): a formula component given to one employee gets its amount at once (it was saved
        # with no amount); a fixed one without an amount is 0
        row = serializer.save()
        c = row.component
        try:
            if c.component_value_type == 'variable' and (c.formula or '').strip():
                from .signals import _recalculate_component_for
                _recalculate_component_for(c, [row.employee])
            elif row.amount is None:
                EmployeeSalaryStructure.objects.filter(pk=row.pk).update(amount=0)
        except Exception:   # noqa: BLE001 – the row is saved; the next salary save works the amount out
            import logging
            logging.getLogger(__name__).exception('amount of a new salary assignment')

class BenefitLiabilityAPIView(APIView):
    # v1.62.0: salary, gratuity and leave liability of every employee – only for company admins and users with the right to view
    # employee salaries; before, any signed-in employee could read it (a view without a list is not narrowed by the row rules)
    queryset = EmployeeSalaryStructure.objects.none()

    def get(self, request):
        from AccessControl.access import ctx
        from rest_framework.exceptions import PermissionDenied
        c = ctx(request)
        if not (c.admin or 'view_employeesalarystructure' in c.codes):
            raise PermissionDenied('You do not have permission to view the benefit liability report.')

        as_of_date = request.GET.get(
            "as_of_date"
        )

        if not as_of_date:

            as_of_date = datetime.today().date()

        else:

            as_of_date = datetime.strptime(
                as_of_date,
                "%Y-%m-%d"
            ).date()

        employees = limit_by_branch(request, emp_master.objects.filter(
            is_active=True
        ), branch_path='emp_branch_id')  # v1.22.0 branch rights

        results = []

        for employee in employees:

            results.append(
                get_employee_benefit_liability(
                    employee,
                    as_of_date
                )
            )

        serializer = (
            BenefitLiabilitySerializer(
                results,
                many=True
            )
        )

        return Response(serializer.data)

class SalaryStructureViewSet(viewsets.ModelViewSet):
    queryset = SalaryStructure.objects.all()
    serializer_class = SalaryStructureSerializer

class SalaryRevisionHistoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SalaryRevisionHistory.objects.select_related('employee', 'component')
    serializer_class = SalaryRevisionHistorySerializer

    def get_queryset(self):
        qs = super().get_queryset()
        employee_id = self.request.query_params.get('employee_id')
        component_id = self.request.query_params.get('component_id')
        if employee_id:
            qs = qs.filter(employee_id=employee_id)
        if component_id:
            qs = qs.filter(component_id=component_id)
        return qs

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        from_date = request.query_params.get('from_date')
        to_date = request.query_params.get('to_date')

        data = self.get_serializer(queryset, many=True).data

        if from_date or to_date:
            for row in data:
                row['revisions'] = [
                    r for r in row['revisions']
                    if self._in_range(r['revised_on'], from_date, to_date)
                ]
            data = [row for row in data if row['revisions']]  # drop rows with no matching revisions in range

        return Response(data)

    @staticmethod
    def _in_range(revised_on, from_date, to_date):
        d = revised_on[:10]  # 'YYYY-MM-DD'
        if from_date and d < from_date:
            return False
        if to_date and d > to_date:
            return False
        return True
class PayslipViewSet(viewsets.ModelViewSet):
    # v1.26.0: by employee code (the final pay sheet had no order) and the employee in the same query
    queryset = Payslip.objects.select_related('employee', 'payroll_run').order_by('payroll_run_id', 'employee__emp_code')
    serializer_class = PayslipSerializer

    @action(detail=False, methods=['post'], url_path='confirm-bulk')
    def confirm_bulk(self, request):
        """v1.26.0 – confirm many payslips in one call {ids: [...]} (the screen sent one full PUT per payslip, then reloaded
        the whole app). Answers how many were confirmed and where they went (approval / final pay sheet)."""
        ids = [int(x) for x in (request.data.get('ids') or []) if str(x).isdigit()]
        if not ids:
            return Response({'detail': 'Select the payslips to confirm.'}, status=status.HTTP_400_BAD_REQUEST)
        qs = self._scoped().filter(pk__in=ids)
        n = 0
        with transaction.atomic():
            for p in qs:
                if not p.confirm_status:
                    p.confirm_status = True
                    p.save(update_fields=['confirm_status'])
                    n += 1
                # v1.26.0: payslips made before 1.26.0 may have no approval step at all – give them the step a new
                # payslip gets now (auto-approved without a set-up), so they never vanish from every list
                if not p.approvals.exists():
                    from .models import create_initial_payslip_approval
                    create_initial_payslip_approval(sender=type(p), instance=p, created=True)
        approved = qs.filter(status__in=self.RELEASED).count()
        pending = qs.filter(approvals__status='Pending').distinct().count()
        return Response({'confirmed': n, 'approved': approved, 'waiting_for_approval': pending,
                         'message': f'{n} payslip(s) confirmed: {approved} in the final pay sheet, {pending} waiting in Payslip approvals.'})

    # v1.13.0: employees only ever see their own approved / paid payslips (never drafts); payroll / HR users
    # see the payslips of their branches. Every action goes through the same scoped queryset.
    RELEASED = ('Approved', 'approved', 'paid', 'Paid')

    def get_queryset(self):
        qs = super().get_queryset()
        try:
            from AccessControl.access import ctx
            c = ctx(self.request)
            if not c.admin and 'view_payslip' not in c.codes:
                from .released import released_q   # v1.107.10 (B1079-12): and the payroll run approved
                qs = qs.filter(released_q())
        except Exception:
            from .released import released_q
            qs = qs.filter(released_q())
        if getattr(self, 'action', None) != 'retrieve':   # v1.56.1 lists: the components, leave lines and structures in one query each
            from django.db.models import Prefetch
            from .models import PayslipComponent, EmployeeSalaryStructure
            qs = qs.select_related('employee__emp_dept_id', 'employee__emp_desgntn_id', 'payroll_run').prefetch_related(
                Prefetch('components', queryset=PayslipComponent.objects.select_related('component')),
                'leave_details__leave_type',
                Prefetch('employee__salary_structures', queryset=EmployeeSalaryStructure.objects.select_related('component')))
        return qs

    def _scoped(self):
        return self.filter_queryset(self.get_queryset())

    @action(detail=False, methods=['get'])
    def aproved_payslips(self, request):
        aproved_payslips = self._scoped().filter(status__in=self.RELEASED)
        serializer = self.get_serializer(aproved_payslips, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)
    def _payslip_of_month(self, request, year, month, **emp):
        """v1.62.0 (pending item 9): an employee can have several payslips in one month (the monthly run plus an
        off-cycle / bonus run). ?payslip=<id> or ?run=<payroll run id> picks one; otherwise the monthly run's payslip
        (not an off-cycle run), the latest run first. Raises Payslip.DoesNotExist when there is none."""
        qs = self._scoped().filter(payroll_run__month=month, payroll_run__year=year, **emp)
        pick = request.query_params.get('payslip')
        if pick and str(pick).isdigit():
            return qs.get(pk=int(pick))
        run = request.query_params.get('run')
        if run and str(run).isdigit():
            return qs.filter(payroll_run_id=int(run)).order_by('-id').first() or qs.none().get()
        rows = list(qs.order_by('-payroll_run_id', '-id'))
        if not rows:
            raise Payslip.DoesNotExist
        if len(rows) > 1:
            try:
                from PayrollPlus.models import OffCycleRun
                off = set(OffCycleRun.objects.filter(payroll_run_id__in=[r.payroll_run_id for r in rows])
                          .values_list('payroll_run_id', flat=True))
                regular = [r for r in rows if r.payroll_run_id not in off]
                if regular:
                    return regular[0]
            except Exception:
                pass
        return rows[0]

    @action(detail=False, methods=['get'], url_path=r'employee/(?P<emp_code>[^/.]+)/download/(?P<year>\d{4})/(?P<month>\d{1,2})')
    def download_employee_payslip_by_month(self, request, emp_code=None, year=None, month=None):
        """Download a payslip for a specific employee for a given month and year."""
        try:
            # Ensure month and year are integers
            month = int(month)
            year = int(year)
            if not 1 <= month <= 12:
                return Response({"error": "Month must be between 1 and 12"}, status=status.HTTP_400_BAD_REQUEST)

            # Fetch the payslip for the employee, month, and year (v1.13.0: only payslips this user may see)
            payslip = self._payslip_of_month(request, year, month, employee__emp_code=emp_code)
            try:   # v1.62.0 print – the company's default payslip design; the old payslip when there is none
                from PrintTemplates.hooks import payslip_response
                _r = payslip_response(request, payslip)
            except ImportError:
                _r = None
            _r = _r if _r is not None else generate_payslip_pdf(request, payslip)
            try:   # v1.62.11 (item 230): the employee's own payslip is password-protected when the company setting is on (HR downloads stay plain)
                from PayrollPlus import payslip_lock as _lock
                if _lock.for_download(payslip, request.user):
                    return _lock.protect_response(payslip, _r)
            except ImportError:
                pass
            return _r
        except Payslip.DoesNotExist:
            return Response(
                {"error": f"No payslip found for employee {emp_code} for {month}/{year}"}, 
                status=status.HTTP_404_NOT_FOUND
            )
        except ValueError:
            return Response({"error": "Invalid year or month format"}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'], url_path=r'employee/(?P<employee_id>\d+)/filter/(?P<year>\d{4})/(?P<month>\d{1,2})')
    def filter_employee_payslip_by_month(self, request, employee_id=None, year=None, month=None):
        """Retrieve payslip data for a specific employee for a given month and year."""
        try:
            # Ensure month and year are integers
            month = int(month)
            year = int(year)
            if not 1 <= month <= 12:
                return Response({"error": "Month must be between 1 and 12"}, status=status.HTTP_400_BAD_REQUEST)

            # Fetch the payslip for the employee, month, and year (v1.13.0: only payslips this user may see)
            payslip = self._payslip_of_month(request, year, month, employee_id=employee_id)
            serializer = self.get_serializer(payslip)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Payslip.DoesNotExist:
            return Response(
                {"error": f"No payslip found for employee {employee_id} for {month}/{year}"}, 
                status=status.HTTP_404_NOT_FOUND
            )
        except ValueError:
            return Response({"error": "Invalid year or month format"}, status=status.HTTP_400_BAD_REQUEST)
    def _server_pdf(self, request, payslip):
        """v1.67.24 (P-BUG-10 / 32): the payslip PDF made on the server – the company's payslip design (text, English, Arabic or
        both as Payroll controls › Payslip language says, ?lang=en|ar|en_ar to choose), else the standard PDF. Never a picture."""
        _r = None
        try:
            from PrintTemplates.hooks import payslip_response
            _r = payslip_response(request, payslip)
        except ImportError:
            _r = None
        return _r if _r is not None else generate_payslip_pdf(request, payslip)

    @action(detail=True, methods=['get'], url_path='pdf')
    def pdf(self, request, pk=None):   # v1.67.24 (P-BUG-10 / 32): Download on the payslip page – a text PDF, not a screenshot
        payslip = self.get_object()
        _r = self._server_pdf(request, payslip)
        try:
            from PayrollPlus import payslip_lock as _lock
            if _lock.for_download(payslip, request.user):
                return _lock.protect_response(payslip, _r)
        except ImportError:
            pass
        return _r

    @action(detail=True, methods=['post'], url_path='upload-pdf')
    def upload_pdf(self, request, pk=None):
        payslip = self.get_object()
        pdf_file = request.FILES.get('payslip_pdf')
        send_email = request.data.get('send_email', False)

        # Convert string to boolean
        if isinstance(send_email, str):
            send_email = send_email.lower() in ['true', '1', 'yes']
        if not pdf_file and str(request.data.get('make') or '').lower() in ('1', 'true', 'yes'):
            # v1.67.24 (P-BUG-10 / 32): "Save PDF" keeps the server's text PDF on the payslip (before: a screenshot of the screen)
            from django.core.files.base import ContentFile
            _r = self._server_pdf(request, payslip)
            data = getattr(_r, 'content', None)
            if not data or getattr(_r, 'status_code', 200) >= 400:
                return Response({'error': 'The payslip PDF could not be made.'}, status=status.HTTP_400_BAD_REQUEST)
            run = payslip.payroll_run
            pdf_file = ContentFile(data, name=f'payslip_{payslip.employee.emp_code}_{run.year}{run.month:02d}.pdf')

        if not pdf_file:
            return Response({'error': 'PDF file is required.'}, status=status.HTTP_400_BAD_REQUEST)

        # Save PDF and flag
        payslip.payslip_pdf.save(pdf_file.name, pdf_file, save=True)
        payslip.send_email = send_email
        payslip.save(update_fields=['send_email'])

        # Trigger celery task immediately if requested
        if send_email:
            schema_name = connection.schema_name
            # v1.106.18 Redis down: sent from this server instead of a server error after 20 s
            __import__('zeo.enqueue', fromlist=['enqueue']).enqueue(send_payslip_email_task, (payslip.id, schema_name), what='payslip e-mail',
                                                                   fallback=lambda: send_payslip_email_task.run(payslip.id, schema_name))

        message = "PDF uploaded."
        if send_email:
            message += " Email will be sent shortly (triggered immediately)."

        return Response({'message': message}, status=status.HTTP_200_OK)

class PayslipComponentViewSet(viewsets.ModelViewSet):
    queryset = PayslipComponent.objects.all()
    serializer_class = PaySlipComponentSerializer


class PayrollRunViewSet(viewsets.ModelViewSet):
    queryset = PayrollRun.objects.all().order_by('-year', '-month', '-id')   # v1.20.2: newest payroll first
    serializer_class = PayrollRunSerializer

    def get_queryset(self):
        # v1.106.9 (bulk test gap 18): a user limited to some branches saw every payroll run of the company (all branches'
        # salaries); now the runs of their branches only (a run of several branches shows when one of them is theirs)
        qs = super().get_queryset()
        try:
            from AccessControl.access import allowed_branches
            b = allowed_branches(self.request)
        except Exception:   # noqa: BLE001
            b = None
        if b is not None:
            qs = qs.filter(pk__in=PayrollRunBranch.objects.filter(branch_id__in=list(b)).values('payroll_run_id'))
        return qs

    def destroy(self, request, *args, **kwargs):
        # v1.107.17 (QA block 5): an approved or paid payroll run was deleted through the API with all its payslips – the screen
        # offers Delete only before approval, but nothing behind it refused (only a locked period did). Its payslips were already
        # with the employees and its WPS file and journal made. A pending or processed run is deleted as before (Recalculate).
        run = self.get_object()
        if str(run.status or '').lower() in ('approved', 'paid'):
            from Translations.i18n import tr
            return Response({'detail': tr('This payroll run is {0} – it cannot be deleted. Undo the approval first (only a run that '
                                          'is not paid yet).', tr(run.get_status_display()).lower())}, status=status.HTTP_409_CONFLICT)
        return super().destroy(request, *args, **kwargs)

    def perform_create(self, serializer):
        with transaction.atomic():
            branches = serializer.validated_data.pop('branch', None)
            employees = serializer.validated_data.get('employees')
 
            if not branches:
                # Fall back to inferring a single branch from the selected employees,
                # same as before — only used when no branch was explicitly picked.
                if employees:
                    first_employee = employees[0]
                    inferred = first_employee.emp_branch_id or first_employee.work_location
                    branches = [inferred] if inferred else []
 
            if not branches:
                raise ValidationError(
                    "At least one branch is required, or employee branch info is missing."
                )
 
            # Save the run itself first (without branch — it's handled via the
            # through model below, not a plain .set()).
            # v1.75.1: a large run (or "background" asked by the screen) is calculated in the background – the request only
            # saves the run (the employees given in the body are set by save() too: deferred as well);
            # PayrollPlus/run_background.py calculates it in batches with live progress
            _bg = None
            if hasattr(serializer, '_payroll_employee_ids'):
                try:
                    from PayrollPlus import run_background as _bg
                except ImportError:
                    _bg = None
                if _bg is not None and not _bg.wanted(_bg.truthy(self.request.data.get('background')), len(serializer._payroll_employee_ids)):
                    _bg = None
            if _bg is not None:
                with _bg.deferred():
                    payroll = serializer.save()
                    payroll.employees.set(emp_master.objects.filter(id__in=serializer._payroll_employee_ids))
            else:
                payroll = serializer.save()
                if hasattr(serializer, '_payroll_employee_ids'):
                    employees = emp_master.objects.filter(
                        id__in=serializer._payroll_employee_ids
                    )
                    payroll.employees.set(employees)
 
            # One PayrollRunBranch per selected branch, each with its own number.
            # If any branch's DocumentNumbering config is missing or exhausted,
            # the whole run rolls back — you never end up with 3 of 4 branches numbered.
            for branch in branches:
                document_number = self._resolve_document_number(branch)
                PayrollRunBranch.objects.create(
                    payroll_run=payroll,
                    branch=branch,
                    document_number=document_number,
                )
            try:   # v1.18.0: who prepared the run (segregation of duties)
                from PayrollPlus.services import record_prepared
                record_prepared(payroll, self.request.user)
            except ImportError:
                pass
            if _bg is not None:
                self._zeo_progress = _bg.start(payroll, self.request.headers.get('X-Zeo-Progress'), self.request.user,
                                               n_employees=len(serializer._payroll_employee_ids))

    def create(self, request, *args, **kwargs):
        # v1.75.1: tell the screen the run is calculated in the background (and the token of its progress)
        self._zeo_progress = None
        # v1.106.9 (bulk test gap 7): two runs of the same month made 0.5 s apart both passed "Payroll already exists" and were
        # both paid. The check and the save now run under a lock of the company and the month, so the second waits and is refused.
        with transaction.atomic():
            try:
                from django.db import connection as _cn
                _y, _m = int(request.data.get('year') or 0), int(request.data.get('month') or 0)
                with _cn.cursor() as _c:
                    _c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', [f'payroll-run:{_cn.schema_name}:{_y}:{_m}'])
            except (TypeError, ValueError):
                pass
            resp = super().create(request, *args, **kwargs)
        if self._zeo_progress and isinstance(resp.data, dict):
            resp.data['background'] = True
            resp.data['progress_token'] = self._zeo_progress
        return resp

    def perform_update(self, serializer):
        # v1.18.0: segregation of duties – the preparer may not approve / release the run; who approved / paid is recorded
        old = str(serializer.instance.status or '').lower()
        new = str(serializer.validated_data.get('status', old) or '').lower()
        self._zeo_not_calculating(serializer.instance)   # v1.75.1
        try:
            from PayrollPlus import services as _pp
        except ImportError:
            _pp = None
        if _pp and new != old:
            try:
                _pp.check_run_status_change(serializer.instance, new, self.request.user)
            except _pp.Refused as ex:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied(ex.message)
        run = serializer.save()
        if _pp and new != old:
            _pp.record_status_change(run, new, self.request.user, str(self.request.data.get('payment_ref') or ''))
 
    def _zeo_not_calculating(self, run):
        """v1.75.1: no change, approval or delete while the run is calculated in the background."""
        try:
            from PayrollPlus.run_background import is_calculating
        except ImportError:
            return
        if is_calculating(run.pk):
            from rest_framework.exceptions import ValidationError as _VE
            raise _VE({'detail': 'This payroll is still being calculated. Wait until it is finished.'})

    def perform_destroy(self, instance):
        self._zeo_not_calculating(instance)   # v1.75.1
        # v1.16.0 (D16): a paid run is closed (salaries transferred, WPS file made) – it stays as the record of the payment
        if str(instance.status or '').lower() == 'paid':
            from rest_framework.exceptions import ValidationError as _DRFValidationError
            raise _DRFValidationError({'detail': 'This payroll run is paid and closed. It cannot be deleted.'})
        from .signals import _v10617_buffered
        with _v10617_buffered():   # v1.106.17 (QA 10/16): the history of the deleted payslips and lines in one insert
            super().perform_destroy(instance)

    def _resolve_document_number(self, branch):
        try:
            doc_config = DocumentNumbering.objects.get(
                branch_id=branch.id,
                type='payroll_run',
            )
        except DocumentNumbering.DoesNotExist:
            raise NotFound(
                f"No document numbering configuration found for branch "
                f"{branch} and payslip request."
            )
 
        current_date = _zt_today()
        if doc_config.start_date and doc_config.end_date:
            if not (doc_config.start_date <= current_date <= doc_config.end_date):
                raise ValidationError(
                    f"Document number cannot be generated for branch {branch} "
                    f"outside the valid date range."
                )
 
        return doc_config.get_next_number()




    @action(detail=True,methods=['get'],url_path='detailed-payslips')
    def detailed_payslips(self, request, pk=None):
        # pk here IS the payroll_run id — no query param needed
        payroll_run = self.get_object()

        payslips = (
            Payslip.objects
            .filter(payroll_run=payroll_run)
            .select_related('employee', 'payroll_run')
            .prefetch_related(
                'components__component',
                'leave_details__leave_type',
            )
        )

        serializer = DetailedPayslipSerializer(
            payslips,
            many=True,
            context={'request': request}
        )

        return Response(serializer.data)
# class EmpBulkuploadSalaryStructureViewSet(viewsets.ModelViewSet):
#     queryset = EmployeeSalaryStructure.objects.all()
#     serializer_class = EmpBulkuploadSalaryStructureSerializer
#     @action(detail=False, methods=['post'], parser_classes=[MultiPartParser, FormParser])
#     def bulk_upload(self, request):
#         if request.method == 'POST' and request.FILES.get('file'):
#             excel_file = request.FILES['file']
#             dataset = Dataset()
#             file_name = excel_file.name.lower()

#             try:
#                 if file_name.endswith('.xlsx'):
#                     dataset.load(excel_file.read(), format='xlsx')

#                 elif file_name.endswith('.csv'):
#                     dataset.load(
#                         excel_file.read().decode('utf-8-sig'),
#                         format='csv'
#                     )

#                 else:
#                     return Response(
#                         {"error": "Invalid file format. Upload .xlsx or .csv only."},
#                         status=400
#                     )

#                 resource = EmployeeSalaryStructureResource()
#                 all_errors = []
#                 valid_rows = []

#                 with transaction.atomic():
#                     for row_idx, row in enumerate(dataset.dict, start=2):
#                         try:
#                             resource.before_import_row(row, row_idx=row_idx)
#                         except ValidationError as e:
#                             all_errors.extend(
#                                 [f"Row {row_idx}: {error}" for error in e.messages]
#                             )

#                 if all_errors:
#                     return Response({"errors": all_errors}, status=400)

#                 with transaction.atomic():
#                     result = resource.import_data(
#                         dataset,
#                         dry_run=False,
#                         raise_errors=True
#                     )

#                 return Response(
#                     {"message": f"{result.total_rows} records created successfully"}
#                 )

#             except Exception as e:
#                 return Response({"error": str(e)}, status=400)

#         return Response({"error": "Please provide an Excel or CSV file."}, status=400)
    
#     @action(detail=False, methods=['get'])
#     def download_default_excel_file(self, request):
#         resource = EmployeeSalaryStructureResource()
#         headers = [field.column_name for field in resource.fields.values()]
#         wb = Workbook()

#         # ======== Common Styles ========
#         black_font = Font(color="000000", bold=True)
#         blue_fill = PatternFill(start_color="1E90FF", end_color="1E90FF", fill_type="solid")
#         yellow_fill = PatternFill(start_color="FFF8DC", end_color="FFF8DC", fill_type="solid")  # light cream/yellow
#         border_style = Border(
#             left=Side(style='thin'),
#             right=Side(style='thin'),
#             top=Side(style='thin'),
#             bottom=Side(style='thin')
#         )

#         # Helper function to style header row
#         def style_header_row(ws, max_cols=10):
#             """Style header row with blue fill and black bold text across full width."""
#             for col in range(1, max_cols + 1):
#                 cell = ws.cell(row=1, column=col)
#                 if not cell.value:
#                     cell.value = ""
#                 cell.fill = blue_fill
#                 cell.font = black_font
#                 cell.border = border_style
#                 ws.column_dimensions[cell.column_letter].width = 25
#             ws.freeze_panes = "A2"  # freeze header
#         # ======================================================
#         # Sheet 1: SalaryComponent
#         # ======================================================
#         ws1 = wb.active
#         ws1.title = "Salary Component"
#         for col_num, header in enumerate(headers, 1):
#             ws1.cell(row=1, column=col_num, value=header)

#         style_header_row(ws1, max_cols=len(headers))
#          # ======================================================
#         # Save response
#         # ======================================================
#         output = io.BytesIO()
#         wb.save(output)
#         output.seek(0)

#         response = HttpResponse(
#             output,
#             content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
#         )
#         response['Content-Disposition'] = (
#             'attachment; filename="SalaryComponent_BulkUpload_Template.xlsx"'
#         )
#         return response
    
#     @action(detail=False, methods=['get'])
#     def download_default_csv_file(self, request):
#         resource = EmployeeSalaryStructureResource()
#         headers = [field.column_name for field in resource.fields.values()]
        
#         output = io.StringIO()
#         writer = csv.writer(output)
#         writer.writerow(headers)  # only headers, no data

#         response = HttpResponse(output.getvalue(), content_type='text/csv')
#         response['Content-Disposition'] = 'attachment; filename="Employee_SalaryComponent_Template.csv"'
#         return response
class EmpBulkuploadSalaryStructureViewSet(viewsets.ModelViewSet):
    queryset = EmployeeSalaryStructure.objects.all()
    serializer_class = EmpBulkuploadSalaryStructureSerializer
    @action(detail=False, methods=['post'], parser_classes=[MultiPartParser, FormParser])
    def bulk_upload(self, request):
        if request.method != 'POST' or not request.FILES.get('file'):
            return Response({"error": "Please provide an Excel or CSV file."}, status=400)
 
        excel_file = request.FILES['file']
        file_name = excel_file.name.lower()
        dataset = Dataset()
 
        try:
            if file_name.endswith('.xlsx'):
                dataset.load(excel_file.read(), format='xlsx')
            elif file_name.endswith('.csv'):
                dataset.load(excel_file.read().decode('utf-8-sig'), format='csv')
            else:
                return Response(
                    {"error": "Invalid file format. Upload .xlsx or .csv only."},
                    status=400
                )
        except Exception as e:
            return Response({"error": f"Could not read file: {str(e)}"}, status=400)
 
        headers = [h.strip() if h else h for h in (dataset.headers or [])]
        if not headers or headers[0] != 'Employee Code':
            return Response(
                {"error": "First column header must be exactly 'Employee Code'."},
                status=400
            )
 
        component_columns = [h for h in headers[1:] if h]
        if not component_columns:
            return Response(
                {"error": "No salary component columns found in the file."},
                status=400
            )
 
        # Validate every column header maps to a real SalaryComponent
        # v1.26.0: component names match without regard to case / spaces
        _by_name = {}
        for c in SalaryComponent.objects.all().order_by('id'):
            _by_name.setdefault(' '.join(c.name.split()).lower(), c)
        existing_components = {h: _by_name[' '.join(h.split()).lower()] for h in component_columns if ' '.join(h.split()).lower() in _by_name}
        unknown_components = [c for c in component_columns if c not in existing_components]
        if unknown_components:
            return Response(
                {"error": f"Unknown salary component column(s): {', '.join(unknown_components)}"},
                status=400
            )
 
        all_errors = []
        valid_entries = []  # (employee, component_obj, amount)
        seen_emp_codes = set()
 
        for row_idx, row in enumerate(dataset.dict, start=2):
            emp_code = str(row.get('Employee Code') or '').strip()
            if not emp_code:
                all_errors.append(f"Row {row_idx}: Employee Code cannot be empty")
                continue
 
            if emp_code in seen_emp_codes:
                all_errors.append(f"Row {row_idx}: Duplicate Employee Code '{emp_code}' in file")
            seen_emp_codes.add(emp_code)
 
            employee = emp_master.objects.filter(emp_code__iexact=emp_code).first()
            if not employee:
                all_errors.append(f"Row {row_idx}: no employee with code {emp_code}")
                continue
 
            # Components actually assigned to this employee (i.e. an
            # EmployeeSalaryStructure row already exists for them — created
            # when they were added to a SalaryStructure via the m2m signal).
            # A component NOT in this set cannot receive an amount here.
            assigned_component_ids = set(
                EmployeeSalaryStructure.objects.filter(employee=employee)
                .values_list('component_id', flat=True)
            )
 
            row_has_component = False
            for comp_name in component_columns:
                raw_val = row.get(comp_name)
                if raw_val is None:
                    continue
                val = str(raw_val).strip()
                if val == '':
                    continue  # blank cell = no amount entered for this component, skip
 
                component_obj = existing_components[comp_name]
 
                # v1.26.0: a component the employee does not have yet is given to them (before: error "not assigned" –
                # and the screen only said "Salary upload failed!")
 
                row_has_component = True
                try:
                    amount = Decimal(val)
                except (InvalidOperation, ValueError, TypeError):
                    all_errors.append(
                        f"Row {row_idx}: Amount for '{comp_name}' must be a valid number"
                    )
                    continue
 
                if amount < 0:
                    all_errors.append(
                        f"Row {row_idx}: Amount for '{comp_name}' must be at least 0.00"
                    )
                    continue
 
                valid_entries.append((employee, component_obj, amount))
 
            if not row_has_component:
                all_errors.append(
                    f"Row {row_idx}: no salary amount for {emp_code}"
                )
 
        if all_errors:
            return Response({"errors": all_errors}, status=400)
 
        updated_count = created_count = 0
        with transaction.atomic():
            for employee, component, amount in valid_entries:
                row, created = EmployeeSalaryStructure.objects.get_or_create(
                    employee=employee, component=component, defaults={'amount': amount, 'is_active': True})
                if created:
                    created_count += 1
                else:
                    EmployeeSalaryStructure.objects.filter(pk=row.pk).update(amount=amount, is_active=True)
                    updated_count += 1
 
        return Response({
            "message": f"{updated_count} salary amount(s) updated, {created_count} added",
            "updated": updated_count, "created": created_count
        })
 
    # ------------------------------------------------------------------
    # DOWNLOAD TEMPLATE - EXCEL
    # ------------------------------------------------------------------
    @action(detail=False, methods=['get'])
    def download_default_excel_file(self, request):
        component_names = list(
            SalaryComponent.objects.order_by('name').values_list('name', flat=True)
        )
        headers = ['Employee Code'] + component_names
 
        wb = Workbook()
        ws = wb.active
        ws.title = "Employee Salary Structure"
 
        black_font = Font(color="000000", bold=True)
        blue_fill = PatternFill(start_color="1E90FF", end_color="1E90FF", fill_type="solid")
        border_style = Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin'),
        )
 
        for col_num, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col_num, value=header)
            cell.fill = blue_fill
            cell.font = black_font
            cell.border = border_style
            ws.column_dimensions[cell.column_letter].width = 25
 
        ws.freeze_panes = "A2"
 
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
 
        response = HttpResponse(
            output,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = (
            'attachment; filename="EmployeeSalaryStructure_BulkUpload_Template.xlsx"'
        )
        return response
 
    # ------------------------------------------------------------------
    # DOWNLOAD TEMPLATE - CSV
    # ------------------------------------------------------------------
    @action(detail=False, methods=['get'])
    def download_default_csv_file(self, request):
        component_names = list(
            SalaryComponent.objects.order_by('name').values_list('name', flat=True)
        )
        headers = ['Employee Code'] + component_names
 
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)
 
        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = (
            'attachment; filename="EmployeeSalaryStructure_BulkUpload_Template.csv"'
        )
        return response
class PayslipConfirmedViewSet(viewsets.ModelViewSet):
    queryset = Payslip.objects.all()
    serializer_class = PayslipConfirmedSerializer
    def get_queryset(self):
        return Payslip.objects.filter(status='processed')

# v1.67.16 (bug list 11/11 item 16): the loan types a new company starts with (UAE: repaid from the wage without interest –
# Decree-Law 33/2021 Art. 25(1)(a)); made the first time the list is read in a company that has none at all.
DEFAULT_LOAN_TYPES = [('Personal loan', 10000, 12), ('Emergency loan', 5000, 6)]


def ensure_loan_defaults(user=None):
    made = []
    if not LoanType.objects.exists():
        for name, amount, months in DEFAULT_LOAN_TYPES:
            made.append(LoanType.objects.create(loan_type=name, max_amount=amount, repayment_period=months,
                                                created_by=user if getattr(user, 'pk', None) else None))
    return made


def ensure_loan_chain(t):
    """v1.67.16 (bug list item 16): a new loan type gets the standard approval chain (the reporting manager approves, every branch) –
    before, Approval levels showed nothing for it and every loan request of the type was refused "Approval workflow is not configured
    for this loan type" until one was made by hand. A type on the common workflow is left alone."""
    if getattr(t, 'use_common_workflow', False) or LoanApprovalWorkflow.objects.filter(loan_type=t).exists():
        return None
    from OrganisationManager.models import brnch_mstr
    from .models import LoanApprovalLevels
    k = __import__('ZeoAdmin.approval_defaults', fromlist=['x']).new_kind('Loans')   # v1.88.0 (#203) "No approval" in a company with no approval by default
    w = LoanApprovalWorkflow.objects.create(loan_type=t, approval_type=k)
    LoanApprovalLevels.objects.create(workflow=w, level=1, role='Reporting Manager' if k == 'reporting_manager' else 'No approval')
    brs = list(t.branch.all()) or list(brnch_mstr.objects.all())
    if brs:
        w.branch.add(*brs)
    return w


def ensure_loan_setup(user=None):
    """v1.86.1 (BUG-001): the standard loan types and their approval chains – made the first time anything reads them (the loan type
    list, the setup guide), so every screen shows the same setup from the start"""
    try:
        ensure_loan_defaults(user)
        for t in LoanType.objects.filter(loan_approval_workflows__isnull=True, use_common_workflow=False):
            ensure_loan_chain(t)
    except Exception:   # noqa: BLE001 – never blocks a screen
        logging.getLogger(__name__).exception('default loan types')


class LoanTypeviewset(viewsets.ModelViewSet):
    queryset = LoanType.objects.all()
    serializer_class = LoanTypeSerializer

    def list(self, request, *a, **k):
        try:
            ensure_loan_defaults(request.user)
            for t in LoanType.objects.filter(loan_approval_workflows__isnull=True, use_common_workflow=False):
                ensure_loan_chain(t)
        except Exception:   # noqa: BLE001 – never blocks the list
            logging.getLogger(__name__).exception('default loan types')
        return super().list(request, *a, **k)

    def perform_create(self, serializer):
        super().perform_create(serializer)
        try:
            ensure_loan_chain(serializer.instance)
        except Exception:   # noqa: BLE001 – the type is saved; the chain can be made in Approval levels
            logging.getLogger(__name__).exception('loan approval chain of %s', serializer.instance)

class LoanApplicationviewset(viewsets.ModelViewSet):
    queryset = LoanApplication.objects.all()
    serializer_class = LoanApplicationSerializer

    def perform_create(self, serializer):
        with transaction.atomic():
            employee = serializer.validated_data.get('employee')
            document_number = serializer.validated_data.get('document_number')

            # ✅ Validate employee
            if not employee:
                raise ValidationError("Employee is required.")

            # ✅ Get branch
            branch_id = employee.emp_branch_id or employee.work_location

            if not branch_id:
                raise ValidationError("Employee branch is missing in employee master.")

            try:
                # 🔥 FIX: changed type to match DB
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch_id,
                    type='loan_request'
                )
            except DocumentNumbering.DoesNotExist:
                raise NotFound(
                    f"No document numbering configuration found for branch {branch_id} and loan request."
                )

            current_date = _zt_today()

            # ✅ Manual document number validation
            if document_number:
                if doc_config.start_date and doc_config.end_date:
                    if not (doc_config.start_date <= current_date <= doc_config.end_date):
                        raise ValidationError(
                            "Document number cannot be assigned outside the valid date range."
                        )

                # ✅ Prevent duplicate numbers
                if LoanApplication.objects.filter(document_number=document_number).exists():
                    raise ValidationError("Document number already exists.")

            else:
                # ✅ Auto-generate
                document_number = doc_config.next_unused(LoanApplication)   # v1.37.1: skips numbers already used

            # v1.106.7 the HR user who records the loan is its creator: the auto-approval of a loan without approval levels fell back
            # to the creator and refused "Employee does not have a system user assigned" for every employee without a login
            _u = getattr(self.request, 'user', None)
            serializer.save(document_number=document_number, **({'created_by': _u} if getattr(_u, 'pk', None) else {}))
            # v1.67.11 (loans, items 112, 114): the amount asked, principal and profit, guarantor and consent of the new loan
            _v = getattr(serializer, '_v16711', None)
            if _v and _v.get('principal') is not None:
                from PayrollPlus.lending import loan_created
                loan_created(serializer.instance, _v['principal'], _v['months'], _v.get('guarantor'), bool(_v.get('consent')))

    def perform_update(self, serializer):
        # v1.62.3 (item 107): an edit of the amount / months that cannot match the instalments already deducted is refused by the
        # model (LoanApplication._v1623_terms_changed) – answered as a 400 with the reason instead of a server error
        from rest_framework.exceptions import ValidationError as _DRFValidationError
        try:
            serializer.save()
        except ValidationError as e:
            raise _DRFValidationError({'detail': ' '.join(e.messages)})
        # v1.67.11 (loans): principal / profit of an edited amount; guarantor and consent
        _v = getattr(serializer, '_v16711', None)
        if _v:
            from PayrollPlus import lending as L
            t = L.terms_of(serializer.instance.pk)
            if _v.get('principal') is not None:
                t.principal = _v['principal']
                t.interest = L.q2(serializer.instance.amount_requested) - _v['principal']
            if _v.get('guarantor') is not None:
                t.guarantor_id = int(_v['guarantor']) or None
            if _v.get('consent') is not None:
                t.consent = bool(_v['consent'])
            t.save()

    @action(detail=False, methods=['get'], url_path='paused-loans')
    def paused_loans(self, request):
        paused_loans = self.queryset.filter(status='Paused')
        serializer = self.get_serializer(paused_loans, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)
    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        """Pause loan repayments with a reason."""
        loan = self.get_object()
        pause_date = request.data.get('pause_start_date')
        reason = request.data.get('pause_reason')

        if not pause_date:
            return Response({"error": "Pause start date is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            loan.pause(start_date=pause_date, reason=reason)
            return Response({"status": "paused", "pause_date": pause_date, "reason": reason}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def resume(self, request, pk=None):
        """Resume loan repayments with a reason."""
        loan = self.get_object()
        resume_date = request.data.get('resume_date')
        reason = request.data.get('resume_reason')

        if not resume_date:
            return Response({"error": "Resume date is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            loan.resume(resume_date=resume_date, reason=reason)
            return Response({"status": "resumed", "resume_date": resume_date, "reason": reason}, status=status.HTTP_200_OK)
        except ValidationError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
class PayslipConfirmedViewSet(viewsets.ModelViewSet):
    queryset = Payslip.objects.all()
    serializer_class = PayslipConfirmedSerializer
    def get_queryset(self):
        return Payslip.objects.filter(status='processed')
class LoanRepaymentviewset(viewsets.ModelViewSet):
    queryset = LoanRepayment.objects.all()
    serializer_class = LoanRepaymentSerializer

class LoanApprovalLevelsviewset(viewsets.ModelViewSet):
    queryset =  LoanApprovalWorkflow.objects.all()
    serializer_class =  LoanApprovalWorkflowSerializer

class LoanApprovalviewset(viewsets.ModelViewSet):
    queryset = LoanApproval.objects.all()
    serializer_class = LoanApprovalSerializer
    lookup_field = 'pk'
    def get_queryset(self):
        """
        Filter approvals based on the authenticated user.
        """
        user = self.request.user  # Get the logged-in user
        if user.is_superuser:
            return LoanApproval.objects.all()
        return LoanApproval.objects.filter(
        Q(approver=user) |
        Q(deligate_to=user, is_deligate=True)
    ).distinct() # Filter approvals assigned to the user


    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approvals = self.get_object()
        note = request.data.get('note')  # Get the note from the request
        # v1.67.11 (loans, item 114): the approver may approve a lower amount (and fewer months) – recorded, the employee is told
        amt = request.data.get('approved_amount')
        if amt not in (None, '') and approvals.loan_request is not None:
            from PayrollPlus import lending as L
            from rest_framework.exceptions import ValidationError as _DRFValidationError
            try:
                with transaction.atomic():
                    L.approve_lower_loan(approvals.loan_request, amt, request.data.get('approved_months'), request.user, note or '')
                    approvals.loan_request.refresh_from_db()
                    approvals.approve(note=note)
            except L.LendError as e:
                raise _DRFValidationError(e.problems and {k: e.message for k in e.problems} or {'detail': e.message})
            return Response({'status': 'approved', 'note': note, 'approved_amount': str(approvals.loan_request.amount_requested)}, status=status.HTTP_200_OK)
        approvals.approve(note=note)
        return Response({'status': 'approved', 'note': note}, status=status.HTTP_200_OK)

    
    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')
        rejection_reason_id = request.data.get('rejection_reason')

        if not rejection_reason_id:
            raise ValidationError("Rejection reason is required.")

        # try:
        #     rejection_reason = LvRejectionReason.objects.get(id=rejection_reason_id)
        # except LvRejectionReason.DoesNotExist:
        #     raise ValidationError("Invalid rejection reason.")

        approval.reject(rejection_reason=rejection_reason_id, note=note)
        return Response({'status': 'rejected', 'note': note, 'rejection_reason': rejection_reason_id}, status=status.HTTP_200_OK)
    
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

                Document Number : {approval.loan_request.document_number}
                Employee        : {approval.loan_request.employee}
                Request Type    : {approval.loan_request.loan_type}
                Status          : {approval.loan_request.status}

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
            message=f"{approval.approver.username} has delegated request {approval.loan_request.document_number} to you.",
            delegate_user=approval.approver,
            template_type="request_created",
            context={
                **get_employee_context(approval.loan_request.employee),
                    "doc_number": approval.loan_request.document_number,
                    "request_type": approval.loan_request.loan_type,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification,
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
                fail_silently=True,   # v1.62.1 (tester 30-10 item 203): best effort – an SMTP failure gave a 500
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
                 **get_employee_context(approval.loan_request.employee),
                    "doc_number": approval.loan_request.document_number,
                    "request_type": approval.loan_request.loan_type,
                },
                email_template_model=LoanEmailTemplate,
                notification_model=LoanNotification,
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })
def _wps_by():
    try:
        from PayrollPlus.bankfiles import wps_by
        return wps_by()
    except ImportError:
        return 'branch'


class SIFDataView(APIView):
    def post(self, request):
        try:  # v1.14.0: the UAE WPS SIF file only where the country pack has it (Settings → Country settings)
            from CountryPack.services import WPS_SIF_OFF, feature
            if not feature('wps_sif'):
                return Response({"error": WPS_SIF_OFF, "detail": WPS_SIF_OFF}, status=status.HTTP_400_BAD_REQUEST)
        except ImportError:
            pass
        # v1.22.0 branch rights: only runs of the user's branches
        _branches = allowed_branches(request)
        if _branches is not None:
            _rid = request.data.get('payroll_run_id')
            _run = PayrollRun.objects.filter(pk=_rid).first() if str(_rid or '').isdigit() else None
            if _run is not None and not run_in_branches(_branches, _run):
                deny_branch()
        # v1.67.19: one file per WPS establishment – a run of branches with different employer IDs is made per establishment
        _data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        _groups = []
        _run0 = None
        _visa = []
        try:
            from PayrollPlus.bankfiles import establishments as _est
            _run0 = PayrollRun.objects.filter(pk=_data.get('payroll_run_id')).first() if str(_data.get('payroll_run_id') or '').isdigit() else None
            _t0 = get_tenant_model().objects.filter(schema_name=request.tenant.schema_name).first()
            _visa = [int(x) for x in (request.data.get('visa_branch_ids') or []) if str(x).isdigit()]
            _wb = None
            if _visa and _run0 is not None:   # v1.73.24: only the employees of the chosen visa branches – and their establishments
                from PayrollPlus.bankfiles import visa_employee_ids, wps_by as _wby
                _ids = visa_employee_ids(_run0, _visa) or [0]
                if hasattr(_data, 'setlist'):
                    _data.setlist('employee_ids', _ids)
                else:
                    _data['employee_ids'] = _ids
                _pairs = _run0.payslips.filter(employee_id__in=_ids).values_list('employee__visa_location_id', 'employee__emp_branch_id')
                _wb = {(v or b) if _wby() == 'visa' else b for v, b in _pairs} - {None}
                if _wb and not (_data.get('branch_ids') or []):
                    if hasattr(_data, 'setlist'):
                        _data.setlist('branch_ids', [min(_wb)])
                    else:
                        _data['branch_ids'] = [min(_wb)]
            if _run0 is not None:
                _e0 = _t0.employer_unique_id.zfill(13) if _t0 and _t0.employer_unique_id else '0' * 13
                _r0 = _t0.bank_routing_code if _t0 and _t0.bank_routing_code else '0' * 9
                _bids, _emp_g, _rout_g, _groups = _est(_run0, _data.get('branch_ids') or [], _e0, _r0)
                if _wb is not None:   # v1.73.24: only the establishments of the chosen visa branches' employees
                    _groups = [g for g in _groups if set(g['branch_ids']) & _wb]
                if hasattr(_data, 'setlist'):
                    _data.setlist('branch_ids', _bids)
                else:
                    _data['branch_ids'] = _bids
        except Exception:
            _groups = []
        serializer = SIFSerializer(data=_data)
        if serializer.is_valid():
            try:
                # sif_data, total_salary = serializer.generate_sif_data()
                sif_data, total_salary, skipped_employees = serializer.generate_sif_data()
            except serializers.ValidationError as e:
                return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

            # Log total_salary for debugging
            logger.debug(f"total_salary type: {type(total_salary)}, value: {total_salary}")

            # Get tenant for HDR and SCR
            tenant = get_tenant_model().objects.filter(schema_name=request.tenant.schema_name).first()

            # HDR row
            hdr_row = {
                'Type': 'HDR',
                'Person ID': tenant.name if tenant and tenant.name else 'UNKNOWN_COMPANY',
                'Routing Code': '',
                'IBAN Number': '',
                'Pay Start Date': '',
                'Pay End Date': '',
                'Number of Days': '',
                'Fixed Income': '',
                'Variable Income': '',
                'Days on Leave': ''
            }

            # SCR row
            payroll_run = PayrollRun.objects.get(id=serializer.validated_data['payroll_run_id'])
            month, year = payroll_run.month, payroll_run.year

            # Get tenant's timezone dynamically
            tenant_timezone = 'UTC'
            if tenant and tenant.country and tenant.country.timezone:
                tenant_timezone = tenant.country.timezone
            try:
                tz = pytz.timezone(tenant_timezone)
            except pytz.UnknownTimeZoneError:
                tz = pytz.UTC
                logger.warning(f"Invalid timezone '{tenant_timezone}' for tenant {tenant.schema_name}. Falling back to UTC.")

            current_time = datetime.now(tz=tz)

            employer_unique_id = tenant.employer_unique_id.zfill(13) if tenant and tenant.employer_unique_id else '0' * 13
            bank_routing_code = tenant.bank_routing_code if tenant and tenant.bank_routing_code else '0' * 9
            # v1.20.2: a file for one branch that is its own establishment uses that branch's employer ID and bank (Payroll controls)
            _br = serializer.validated_data.get('branch_ids') or []
            if len(_br) == 1:
                try:
                    from PayrollPlus.models import BranchWPS
                    _bw = BranchWPS.objects.filter(branch_id=_br[0]).first()
                    if _bw and _bw.employer_unique_id:
                        employer_unique_id = _bw.employer_unique_id.zfill(13)
                    if _bw and _bw.bank_routing_code:
                        bank_routing_code = _bw.bank_routing_code
                except Exception:
                    pass
            if _groups:   # v1.67.19: the establishment of this file (branch IDs from Payroll controls, else the company's)
                try:
                    from PayrollPlus.bankfiles import establishments as _est
                    _x, employer_unique_id, bank_routing_code, _y = _est(payroll_run, _br, employer_unique_id, bank_routing_code)
                except Exception:
                    pass

            # Handle total_salary
            salary_value = total_salary
            if isinstance(total_salary, dict):
                # Adjust 'amount' to the correct key based on your dictionary structure
                salary_value = total_salary.get('amount', 0.0)
                logger.debug(f"Extracted salary_value: {salary_value}")
            else:
                try:
                    salary_value = float(total_salary)
                except (TypeError, ValueError):
                    logger.error(f"Invalid total_salary value: {total_salary}")
                    return Response({"error": "Invalid total_salary value"}, status=status.HTTP_400_BAD_REQUEST)

            scr_row = {
                'Type': 'SCR',
                'Person ID': employer_unique_id,
                'Routing Code': bank_routing_code,
                'IBAN Number': current_time.strftime('%Y-%m-%d'),
                'Pay Start Date': current_time.strftime('%H%M'),
                'Pay End Date': f"{month:02d}{year}",
                'Number of Days': len(sif_data),
                'Fixed Income': f"{salary_value:.2f}",  # Use the numeric value
                'Variable Income': 'AED',
                'Days on Leave': ''
            }

            # v1.26.0: a plain summary and what still blocks the file (the screen showed HDR / SCR under employee columns and
            # never said why employees were left out – 50 payslips gave a file with 0 employee rows and total 0.00)
            warnings = []
            if len(_groups) > 1:
                from PayrollPlus.bankfiles import several_note
                warnings.append(several_note(_groups, employer_unique_id))
            if employer_unique_id == '0' * 13:
                warnings.append('The WPS employer ID (MoHRE establishment number, 13 digits) is missing – enter it in Settings → Company (edit) '
                                'or per branch in Payroll → Setup → Payroll controls.')
            if bank_routing_code == '0' * 9:
                warnings.append("The employer's bank routing code (9 digits) is missing – Settings → Company (edit).")
            if skipped_employees:
                from Translations.i18n import tr
                warnings.append(tr('{0} employee(s) are not in the file – see the list below. Add the missing details in the employee file '
                                   '(Bank / WPS, MoHRE person ID) – for many employees: Employees › Import › Bank details, and Employees › Import '
                                   'identity details for the MoHRE person ID.', len(skipped_employees)))   # v1.107.10 (QA)
            summary = {
                'company': tenant.name if tenant else '', 'employer_id': employer_unique_id, 'routing_code': bank_routing_code,
                'file_date': current_time.strftime('%Y-%m-%d'), 'file_time': current_time.strftime('%H%M'),
                'salary_month': f"{month:02d}{year}", 'employees': len(sif_data), 'total_salary': f"{salary_value:.2f}",
                'currency': 'AED', 'skipped': len(skipped_employees),
            }
            response_data = {
                'status': 'success',
                'data': {
                    'hdr': hdr_row,
                    'edr': sif_data,
                    'scr': scr_row,
                    "skipped_employees": skipped_employees,
                    'summary': summary,
                    'warnings': warnings,
                    'establishments': _groups,
                    'branch_ids': list(_br),
                    'wps_by': _wps_by(),   # v1.73.24
                    'visa_branch_ids': _visa,
                }
            }

            return Response(response_data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

class PayslipCommonWorkflowViewSet(viewsets.ModelViewSet):
    queryset = PayslipApprovalWorkflow.objects.all()
    serializer_class = PayslipApprovalWorkflowSerializer

def _actionable(view, request, ids):
    """Pending payslip approval steps among `ids` that this user may approve / reject (v1.7.0)."""
    from AccessControl.access import ctx
    from AccessControl.approvals import check
    c = ctx(request)
    view.action = 'approve'
    qs = view.filter_queryset(view.get_queryset()).filter(id__in=ids, status='Pending')
    ok = [a for a in qs if not check(request, view, a, c)]
    return ok, len(ids) - len(ok)


def _segregation(approval, user):
    """v1.18.0: the user who prepared the payroll run may not approve its payslips (PayrollPlus controls)."""
    try:
        from PayrollPlus import services as _pp
    except ImportError:
        return
    try:
        _pp.check_payslip_approver(approval.request, user)
    except _pp.Refused as ex:
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied(ex.message)


def _mail_approved(approvals, user):
    """v1.67.5 (bugs) P1: e-mail the payslips that these approvals made Approved (the last step). Errors are returned to the
    approver and kept in the payslip's log; they never undo the approval."""
    try:
        from PayrollPlus import payslip_mail
    except ImportError:
        return None
    seen, slips = set(), []
    for a in approvals:
        p = Payslip.objects.select_related('employee', 'employee__users', 'payroll_run').filter(pk=a.request_id).first()
        if p is not None and p.pk not in seen:
            seen.add(p.pk)
            slips.append(p)
    try:
        return payslip_mail.after_approval(slips, user)
    except Exception as e:   # noqa: BLE001
        logger.exception('payslip e-mails after approval')
        return {'sent': 0, 'skipped': 0, 'failed': len(slips), 'details': [{'payslip_id': p.pk, 'state': 'failed', 'text': str(e)[:200]} for p in slips]}


def _mail_line(mail):
    try:
        from PayrollPlus import payslip_mail
        return payslip_mail.summary(mail)
    except Exception:   # noqa: BLE001
        return ''


class PayslipApprovalViewSet(viewsets.ModelViewSet):
    queryset = PayslipApproval.objects.all()
    serializer_class = PayslipApprovalSerializer

    def get_queryset(self):
        # v1.62.0 speed: each approval embeds its payslip (run, employee, components, leave lines, salary lines) – about
        # nine queries per approval before (2,400 queries for the Payslip approvals page); now a few for the whole list
        qs = super().get_queryset()
        if self.request.method != 'GET':
            return qs
        # (prefetch only – a join would change the order of this unordered list)
        return qs.prefetch_related('request__payroll_run', 'request__employee__emp_dept_id', 'request__employee__emp_desgntn_id',
                                   'request__components__component', 'request__leave_details__leave_type')
    
    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')
        if approval.status != 'Pending':
            raise ValidationError("This approval has already been processed.")
        _segregation(approval, request.user)
        approval.approve(note=note)
        mail = _mail_approved([approval], request.user)   # v1.67.5 (bugs) P1: the payslip is e-mailed once it is approved
        return Response({'status': 'approved', 'email': mail, 'message': _mail_line(mail)}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')
        rejection_reason = request.data.get('rejection_reason')

        if not rejection_reason:
            raise ValidationError("Rejection reason is required.")

        if approval.status != 'Pending':
            raise ValidationError("This approval has already been processed.")

        approval.reject(rejection_reason=rejection_reason, note=note)
        return Response({'status': 'rejected'}, status=status.HTTP_200_OK)
    @action(detail=False, methods=['post'])
    def bulk_approve(self, request):
        ids = request.data.get('approval_ids', [])
        note = request.data.get('note', '')

        if not ids:
            raise ValidationError("approval_ids list is required.")

        # v1.7.0: only steps this user may act on (approver / delegate / admin, not own payslip); count before approving
        approvals, skipped = _actionable(self, request, ids)
        from rest_framework.exceptions import PermissionDenied
        done, own, own_msg, approved = 0, 0, '', []
        for approval in approvals:
            try:
                _segregation(approval, request.user)
            except PermissionDenied as ex:     # v1.18.0: payslips of a run this user prepared are left for another approver
                own += 1
                own_msg = own_msg or str(ex.detail)
                continue
            approval.approve(note=note)
            approved.append(approval)
            done += 1
        if approvals and not done and own:
            # v1.67.5 (bugs) P2: the same full message as a single approval – who prepared the run and how to go on
            # (before, the bulk path – the one the Payslip approvals screen uses – said only the first sentence)
            raise PermissionDenied(own_msg)
        mail = _mail_approved(approved, request.user)   # v1.67.5 (bugs) P1
        line = _mail_line(mail)
        from Translations.i18n import tr as _tr   # v1.67.5 (bugs): the answer in the approver's language
        return Response({'status': _tr('{0} requests approved.', done) + ((' ' + _tr('{0} skipped: not yours to approve.', skipped)) if skipped else '')
                         + ((' ' + _tr('{0} skipped: you prepared the payroll.', own)) if own else '') + (f' {line}' if line else ''),
                         'email': mail}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'])
    def bulk_reject(self, request):
        ids = request.data.get('approval_ids', [])
        note = request.data.get('note', '')
        rejection_reason = request.data.get('rejection_reason', '')

        if not ids:
            raise ValidationError("approval_ids list is required.")
        if not rejection_reason:
            raise ValidationError("rejection_reason is required.")

        approvals, skipped = _actionable(self, request, ids)
        for approval in approvals:
            approval.reject(rejection_reason=rejection_reason, note=note)

        return Response({'status': f"{len(approvals)} requests rejected." + (f" {skipped} skipped: not yours to reject." if skipped else '')}, status=status.HTTP_200_OK)

class AdvanceSalaryRequestViewset(viewsets.ModelViewSet):
    queryset = AdvanceSalaryRequest.objects.all()
    serializer_class = AdvanceSalaryRequestSerializer
    def _one_a_month(self, employee, on, exclude_pk=None):
        """v1.107.14 (QA 5/16, two users at once): the employee row is locked and "one advance a month" checked again inside the save,
        so two users keying an advance for the same employee and month at the same moment cannot both save it."""
        try:
            from PayrollPlus import lending as L
        except ImportError:
            return
        type(employee).objects.select_for_update().filter(pk=employee.pk).first()
        if not L.settings()['advances'].get('once_a_month'):
            return
        o = L.advance_in_month(employee, on, exclude_pk)
        if o is not None:
            from rest_framework.exceptions import ValidationError as _DRFValidationError
            raise _DRFValidationError({'requested_amount': [L.advance_month_message(o)]})

    def perform_create(self, serializer):
        with transaction.atomic():
            employee = serializer.validated_data.get('employee')
            self._one_a_month(employee, serializer.validated_data.get('requested_on'))
            document_number = serializer.validated_data.get('document_number')  # Get manually entered document number

            branch_id = employee.emp_branch_id.id  

            try:
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch_id,
                    type='advance_salary_request',
                    # leave_type__isnull=True
                )
            except DocumentNumbering.DoesNotExist:
                raise NotFound(f"No document numbering configuration found for branch {branch_id} and Advance Salary request.")

            current_date = _zt_today()

            # Validate if the manually entered document number is within the date range
            if document_number:
                if doc_config.start_date and doc_config.end_date:
                    if not (doc_config.start_date <= current_date <= doc_config.end_date):
                        raise ValidationError("Document number cannot be assigned outside the valid date range.")
            else:
                # If no document number is entered, generate one automatically
                document_number = doc_config.next_unused(AdvanceSalaryRequest)   # v1.37.1: skips numbers already used

            serializer.save(document_number=document_number)

    def perform_update(self, serializer):
        inst = serializer.instance
        vd = serializer.validated_data
        if 'requested_on' in vd and vd.get('requested_on') != inst.requested_on:
            with transaction.atomic():   # v1.107.14: moved to another month – checked again with the employee locked
                self._one_a_month(vd.get('employee') or inst.employee, vd.get('requested_on') or inst.created_at, inst.pk)
                serializer.save()
            return
        serializer.save()

    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        """Pause advance salary request with a reason."""
        loan = self.get_object()
        pause_date = request.data.get('pause_start_date')
        reason = request.data.get('pause_reason')

        if not pause_date:
            return Response({"error": "Pause start date is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            loan.pause(start_date=pause_date, reason=reason)
            return Response({"status": "paused", "pause_date": pause_date, "reason": reason}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def resume(self, request, pk=None):
        """Resume loan repayments with a reason."""
        loan = self.get_object()
        resume_date = request.data.get('resume_date')
        reason = request.data.get('resume_reason')

        if not resume_date:
            return Response({"error": "Resume date is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            loan.resume(resume_date=resume_date, reason=reason)
            return Response({"status": "resumed", "resume_date": resume_date, "reason": reason}, status=status.HTTP_200_OK)
        except ValidationError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

class AdvanceCommonWorkflowViewSet(viewsets.ModelViewSet):
    queryset = AdvanceApprovalWorkflow.objects.all()
    serializer_class = AdvanceApprovalWorkflowSerializer

class AdvanceSalaryApprovalViewSet(viewsets.ModelViewSet):
    queryset =AdvanceSalaryApproval.objects.all()
    serializer_class = AdvanceSalaryApprovalSerializer
    def get_queryset(self):
        """
        Filter approvals based on the authenticated user.
        """
        user = self.request.user  # Get the logged-in user
        if user.is_superuser:
            return AdvanceSalaryApproval.objects.all()
        return AdvanceSalaryApproval.objects.filter(
        Q(approver=user) |
        Q(deligate_to=user, is_deligate=True)
    ).distinct()  # Filter approvals assigned to the user

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')
        if approval.status != 'Pending':
            raise ValidationError("This approval has already been processed.")
        amt = request.data.get('approved_amount')   # v1.67.11 (loans, item 114): a lower amount approved – recorded, the employee is told
        if amt not in (None, ''):
            from PayrollPlus import lending as L
            from rest_framework.exceptions import ValidationError as _DRFValidationError
            try:
                with transaction.atomic():
                    L.approve_lower_advance(approval.request, amt, request.user, note or '')
                    approval.request.refresh_from_db()
                    approval.approve(note=note)
            except L.LendError as e:
                raise _DRFValidationError(e.problems and {k: e.message for k in e.problems} or {'detail': e.message})
            return Response({'status': 'approved', 'approved_amount': str(approval.request.requested_amount)}, status=status.HTTP_200_OK)
        approval.approve(note=note)
        return Response({'status': 'approved'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')
        rejection_reason = request.data.get('rejection_reason')

        if not rejection_reason:
            raise ValidationError("Rejection reason is required.")

        # if approval.status != 'Pending':
        #     raise ValidationError("This approval has already been processed.")

        approval.reject(rejection_reason=rejection_reason, note=note)
        return Response({'status': 'rejected'}, status=status.HTTP_200_OK)
    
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

                Document Number : {approval.request.document_number}
                Employee        : {approval.request.employee}
                Status          : {approval.request.status}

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
            message=f"{approval.approver.username} has delegated request {approval.request.document_number} to you.",
            delegate_user=approval.approver,
            template_type="request_created",
            context={
                **get_employee_context(approval.request.employee),
                "doc_number": approval.request.document_number,
            },
            email_template_model=AdvanceSalaryEmailTemplate,
            notification_model=AdvanceSalaryNotification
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
                    **get_employee_context(approval.request.employee),
                    "doc_number": approval.request.document_number,
                },
                email_template_model=AdvanceSalaryEmailTemplate,
                notification_model=AdvanceSalaryNotification
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })
    
class AirTicketRuleViewSet(viewsets.ModelViewSet):
    queryset = AirTicketRule.objects.all()
    serializer_class = AirTicketRuleSerializer
    
class AirTicketPolicyViewSet(viewsets.ModelViewSet):
    queryset = AirTicketPolicy.objects.all()
    serializer_class = AirTicketPolicySerializer
    # permission_classes = [IsAuthenticated]

class AirTicketAllocationViewSet(viewsets.ModelViewSet):
    queryset = AirTicketAllocation.objects.all()
    serializer_class = AirTicketAllocationSerializer
    # permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['post'])
    def trigger_auto_allocation(self, request):
        # Trigger automatic allocation task
        try:
            __import__('zeo.enqueue', fromlist=['enqueue']).enqueue(accrue_air_tickets, (), what='air ticket accrual', fallback=lambda: accrue_air_tickets.run())   # v1.106.18
            logger.info("Automatic air ticket allocation task triggered")
            return Response({"message": "Automatic allocation task triggered"}, status=status.HTTP_202_ACCEPTED)
        except Exception as e:
            logger.error(f"Error triggering automatic allocation: {str(e)}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    # v1.73.2 (test run): a new allocation stayed "Pending" for ever – no screen could approve it, so the employee's
    # air ticket request was refused ("no approved entitlement"). HR with the change right (or an admin) approves / rejects it.
    def _decide(self, request, new_status):
        from ZeoAdmin.delegation import user_codes
        admin, codes = user_codes(request.user.pk)
        if not (admin or {'change_airticketallocation', 'approve_airticketallocation'} & codes):
            return Response({'detail': 'You do not have permission to approve air ticket allocations.'}, status=status.HTTP_403_FORBIDDEN)
        a = self.get_object()
        if a.status != 'PENDING':
            return Response({'detail': f'This allocation is already {a.get_status_display().lower()}.'}, status=status.HTTP_400_BAD_REQUEST)
        a.status = new_status
        if new_status == 'REJECTED':
            a.is_active = False
        try:
            from EmpManagement.models import emp_master
            emp = emp_master.objects.filter(users=request.user).first()
        except Exception:
            emp = None
        if emp is not None and not a.allocated_by_id:
            a.allocated_by = emp
        a.save()
        return Response(self.get_serializer(a).data)

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        return self._decide(request, 'APPROVED')

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        return self._decide(request, 'REJECTED')

class AirTicketRequestViewSet(viewsets.ModelViewSet):
    queryset = AirTicketRequest.objects.all()
    serializer_class = AirTicketRequestSerializer
    # permission_classes = [IsAuthenticated]

    # def get_queryset(self):
    #     return AirTicketRequest.objects.filter(employee__users=self.request.user)


    def perform_create(self, serializer):
        with transaction.atomic():

            employee = serializer.validated_data.get('employee')
            document_number = serializer.validated_data.get('document_number')
            branch_id = employee.emp_branch_id

            try:
                doc_config = DocumentNumbering.objects.get(
                    branch_id=branch_id,
                    type='air_ticket_request',
                )
            except DocumentNumbering.DoesNotExist:
                raise NotFound(
                    f"No document numbering configuration found for branch {branch_id}"
                )

            current_date = _zt_today()

            # Validate manual document number
            if document_number:
                if doc_config.start_date and doc_config.end_date:
                    if not (doc_config.start_date <= current_date <= doc_config.end_date):
                        raise ValidationError(
                            "Document number cannot be assigned outside the valid date range."
                        )
            else:
                document_number = doc_config.next_unused(AirTicketRequest)   # v1.37.1: skips numbers already used

            serializer.save(
                document_number=document_number,
                created_by=self.request.user,   # ✅ FIX HERE
                # v1.62.0 the branch was left empty, so the approval workflow (looked up by branch) never started
                branch=serializer.validated_data.get('branch') or branch_id,
            )
class AirticketWorkflowViewSet(viewsets.ModelViewSet):
    queryset = AirticketApprovalWorkflow.objects.all()
    serializer_class = AirticketApprovalWorkflowSerializer

class AirticketApprovalViewSet(viewsets.ModelViewSet):
    queryset = AirticketApproval.objects.all()
    serializer_class = AirtcketApprovalSerializer
    def get_queryset(self):
        """
        Filter approvals based on the authenticated user.
        """
        user = self.request.user  # Get the logged-in user
        if user.is_superuser:
            return AirticketApproval.objects.all()
        return AirticketApproval.objects.filter(
        Q(approver=user) |
        Q(deligate_to=user, is_deligate=True)
     ).distinct()
  # Filter approvals assigned to the user

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')
        if approval.status != 'Pending':
            raise ValidationError("This approval has already been processed.")
        amt = request.data.get('approved_amount')   # v1.67.11 (loans, item 114): a lower amount approved – recorded, the employee is told
        if amt not in (None, ''):
            from PayrollPlus import lending as L
            from rest_framework.exceptions import ValidationError as _DRFValidationError
            try:
                with transaction.atomic():
                    L.approve_lower_advance(approval.request, amt, request.user, note or '')
                    approval.request.refresh_from_db()
                    approval.approve(note=note)
            except L.LendError as e:
                raise _DRFValidationError(e.problems and {k: e.message for k in e.problems} or {'detail': e.message})
            return Response({'status': 'approved', 'approved_amount': str(approval.request.requested_amount)}, status=status.HTTP_200_OK)
        approval.approve(note=note)
        return Response({'status': 'approved'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        approval = self.get_object()
        note = request.data.get('note')
        rejection_reason = request.data.get('rejection_reason')

        if not rejection_reason:
            raise ValidationError("Rejection reason is required.")

        # if approval.status != 'Pending':
        #     raise ValidationError("This approval has already been processed.")

        approval.reject(rejection_reason=rejection_reason, note=note)
        return Response({'status': 'rejected'}, status=status.HTTP_200_OK)
      
    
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

                Document Number : {approval.request.document_number}
                Employee        : {approval.request.employee}
                Request Type    : {approval.request.request_type}
                Status          : {approval.request.status}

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
            message=f"{approval.approver.username} has delegated request {approval.request.document_number} to you.",
            delegate_user=approval.approver,
            template_type="request_created",
            context={
                **get_employee_context(approval.request.employee),
                    "doc_number": approval.request.document_number,
                    "request_type": approval.request.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification,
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
                    **get_employee_context(approval.request.employee),
                    "doc_number": approval.request.document_number,
                    "request_type": approval.request.request_type,
                },
                email_template_model=AirticketEmailTemplate,
                notification_model=AirticketNotification,
        )

        return Response({
            "message": "Response sent successfully",
            "response": response_text
        })
 
class AirticketEmailTemplateViewSet(viewsets.ModelViewSet):
    queryset = AirticketEmailTemplate.objects.all()
    serializer_class = AirticketEmailTemplateSerializer
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            'employee': [
                '{{ document_number }}',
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
                '{{ emp_designation_name }}',
                '{{ requested_amount }}',
                '{{ reason }}',
                '{{ remarks }}',
                '{{ rejection_reason }}',

            ]
        }
        return Response(placeholders)
    
class AirticketNotificationsViewSet(viewsets.ModelViewSet):
    queryset = AirticketNotification.objects.all()
    serializer_class = AirticketNotifySerializer

    def get_queryset(self):
        user = self.request.user
        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return AirticketNotification.objects.all().order_by('-created_at')
        # Normal user → show request notifications assigned directly to them
        qs = AirticketNotification.objects.filter(
            Q(recipient_user=user.id, is_deligate=False) |
            Q(recipient_employee__users=user, is_deligate=False) & (Q(recipient_user__isnull=True) | Q(recipient_user=user.id)) |   # v1.73.1 (ESS test B19) not the approver's copy
            Q(deligate_user=user.id,is_deligate=True)
        ).distinct().order_by('-created_at')

        return qs
    
class AirticketEscalationRuleViewSet(viewsets.ModelViewSet):
    """
    API for managing escalation settings on each approval level.
    """
    serializer_class = AirticketEscalationRuleSerializer
    queryset = AirticketWorkflow.objects.all().order_by('level')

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
    
class LoanEmailTemplateViewSet(viewsets.ModelViewSet):
    queryset = LoanEmailTemplate.objects.all()
    serializer_class = LoanEmailTemplateSerializer
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            'employee': [
                '{{ document_number }}',
                '{{ loan_type }}',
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
                '{{ emp_designation_name }}',
                '{{ amount_requested }}',
                '{{ repayment_period }}',
                '{{ emi_amount }}',
                '{{ remaining_balance }}',
                '{{ status }}',
                '{{ rejection_reason }}',
            ]
        }
        return Response(placeholders)

class LoanNotificationViewSet(viewsets.ModelViewSet):
    queryset = LoanNotification.objects.all()
    serializer_class = LoanNotificationSerializer
    def get_queryset(self):
        user = self.request.user

        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return LoanNotification.objects.all().order_by('-created_at')

        # Normal user → show request notifications assigned directly to them
        qs = LoanNotification.objects.filter(
            Q(recipient_user=user) |
            Q(recipient_employee__users=user) & (Q(recipient_user__isnull=True) | Q(recipient_user=user))   # v1.73.1 (ESS test B19) the employee's own notifications – not the copies sent to his approvers (they name him too)
        ).order_by('-created_at')

        return qs

class AdvSalaryEmailTemplateViewSet(viewsets.ModelViewSet):
    queryset = AdvanceSalaryEmailTemplate.objects.all()
    serializer_class = AdvSalaryEmailTemplateSerializer
    @action(detail=False, methods=['get'], url_path='placeholders')
    def placeholder_list(self, request):
        placeholders = {
            'employee': [
                '{{ document_number }}',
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
                '{{ emp_designation_name }}',
                '{{ requested_amount }}',
                '{{ reason }}',
                '{{ remarks }}',
                '{{ rejection_reason }}'
            ]
        }
        return Response(placeholders)
class AdvSalaryNotificationViewSet(viewsets.ModelViewSet):
    queryset = AdvanceSalaryNotification.objects.all()
    serializer_class = AdvSalaryNotificationSerializer
    def get_queryset(self):
        user = self.request.user

        # Admin / staff / superuser → see all request notifications
        if (user.is_superuser or user.is_staff or __import__('AccessControl.access', fromlist=['ctx']).ctx(self.request).admin) and self.request.query_params.get('all') == '1':   # v1.73.19 (item 11): the bell lists the user's own notices – everybody's only when asked (?all=1)
            return AdvanceSalaryNotification.objects.all().order_by('-created_at')

        # Normal user → show request notifications assigned directly to them
        qs = AdvanceSalaryNotification.objects.filter(
            Q(recipient_user=user) |
            Q(recipient_employee__users=user) & (Q(recipient_user__isnull=True) | Q(recipient_user=user))   # v1.73.1 (ESS test B19) the employee's own notifications – not the copies sent to his approvers (they name him too)
        ).order_by('-created_at')

        return qs

class AdvSalaryEscalationRuleViewSet(viewsets.ModelViewSet):
    """
    API for managing escalation settings on each approval level.
    """
    serializer_class = AdvSalaryEscalationRuleSerializer
    queryset = AdvanceCommonWorkflow.objects.all().order_by('level')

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
            status=status.HTTP_200_OK
        )

class LoanEscalationRuleViewSet(viewsets.ModelViewSet):
    """
    API for managing escalation settings on each approval level.
    """
    serializer_class = LoanEscalationRuleSerializer
    queryset = LoanApprovalLevels.objects.all().order_by('workflow__loan_type', 'level')

    def get_queryset(self):
        queryset = super().get_queryset()
        request_type_id = self.request.query_params.get('loan_type')

        if request_type_id:
            queryset = queryset.filter(loan_type_id=request_type_id)
        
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

class PayStructureViewSet(viewsets.ModelViewSet):
    queryset = PayStructure.objects.all()
    serializer_class = PayStructureSerializer
class PayslipLeaveViewSet(viewsets.ModelViewSet):
    queryset = PayslipLeave.objects.all()
    serializer_class = PayslipLeaveSerializer
class CalculateLeaveEncashmentAPIView(APIView):
    def post(self, request):
        employee_id = request.data.get('employee_id')
        leave_type_id = request.data.get('leave_type_id')
        encashment_days = request.data.get('encashment_days')

        if not employee_id or not leave_type_id:
            return Response({"error": "employee_id and leave_type_id are required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            employee = emp_master.objects.get(id=employee_id)
        except emp_master.DoesNotExist:
            return Response({"error": "Employee not found."}, status=status.HTTP_404_NOT_FOUND)
        check_branch(request, employee_id=employee.pk)  # v1.22.0 branch rights
        from AccessControl.access import ctx as _ctx   # v1.106.16 (security test): a self-service employee read the encashment
        _c = _ctx(request)                            # (days and amount from the salary) of any colleague of the branch
        if not _c.admin and not any(q.startswith(('PayrollManagement.', 'calendars.', 'PayrollPlus.')) for q in _c.qcodes) \
                and not (_c.emp and _c.emp.pk == employee.pk):
            return Response({"error": "You can only see your own leave encashment."}, status=status.HTTP_403_FORBIDDEN)

        from calendars.models import leave_type, emp_leave_balance
        try:
            leave_type_obj = leave_type.objects.get(id=leave_type_id)
        except leave_type.DoesNotExist:
            return Response({"error": "Leave type not found."}, status=status.HTTP_404_NOT_FOUND)

        # Get balance
        balance_obj = emp_leave_balance.objects.filter(employee=employee, leave_type=leave_type_obj).first()
        available_balance = Decimal(str(balance_obj.balance)) if balance_obj and balance_obj.balance else Decimal("0.00")

        if encashment_days is not None:
            try:
                encashment_days = Decimal(str(encashment_days))
            except Exception:
                return Response({"error": "Invalid value for encashment_days."}, status=status.HTTP_400_BAD_REQUEST)
        else:
            encashment_days = available_balance
        # v1.106.13 (QA 4/16): the preview refuses what the request refuses – no negative days, not more than the balance
        if encashment_days <= 0 and request.data.get('encashment_days') is not None:
            return Response({"error": "encashment_days must be greater than 0."}, status=status.HTTP_400_BAD_REQUEST)
        if encashment_days > available_balance:
            return Response({"error": "Encashment days cannot exceed available leave balance.", "leave_balance": str(available_balance)},
                            status=status.HTTP_400_BAD_REQUEST)

        from .models import SalaryComponent, EmployeeSalaryStructure, PayStructure
        from .utils import evaluate_formula
        component = SalaryComponent.objects.filter(payroll_category='leave_encashment', branch=employee.emp_branch_id).first()

        from .basic import base_of   # v1.73.7: the categories ticked for encashment (default: every Basic line)
        basic_salary = base_of(employee, 'encashment')

        all_structs = EmployeeSalaryStructure.objects.filter(employee=employee, is_active=True)
        total_salary = sum(Decimal(str(s.amount)) for s in all_structs if s.amount)

        try:   # v1.73.7: the employee's own payroll rule (most specific match), not the branch's first
            from .signals import structure_for
            pay_structure = structure_for(employee)
        except Exception:
            pay_structure = PayStructure.objects.filter(branch=employee.emp_branch_id).first()
        fixed_days = Decimal(str(pay_structure.fixed_working_days)) if pay_structure and pay_structure.fixed_working_days else Decimal("30.00")
        calendar_days = Decimal("30.00")

        if component and component.formula:
            variables = {
                "basic_salary": basic_salary,
                "total_salary": total_salary,
                "encashment_days": encashment_days,
                "leave_balance": available_balance,
                "fixed_days": fixed_days,
                "calendar_days": calendar_days,
            }
            try:
                encashment_amount = evaluate_formula(component.formula, variables, employee, component)
            except Exception as e:
                return Response({"error": f"Error evaluating formula: {str(e)}"}, status=status.HTTP_400_BAD_REQUEST)
        else:
            encashment_amount = (basic_salary / Decimal("30.00")) * encashment_days

        return Response({
            "employee_id": employee.id,
            "employee_name": f"{employee.emp_first_name} {employee.emp_last_name or ''}",
            "leave_type_id": leave_type_obj.id,
            "leave_type_name": leave_type_obj.name,
            "available_balance": available_balance,
            "encashment_days": encashment_days,
            "basic_salary": basic_salary,
            "formula_used": component.formula if component else "basic_salary / 30 * encashment_days",
            "encashment_amount": encashment_amount.quantize(Decimal("0.01"), rounding='ROUND_HALF_UP')
        }, status=status.HTTP_200_OK)



DEFAULT_ENCASHMENT_FORMULA = "basic_salary / fixed_days * encashment_days"
class LeaveEncashmentViewSet(viewsets.ModelViewSet):
    serializer_class = LeaveEncashmentSerializer

    # v1.107.2 (QA 14): self service › My requests › Leave encashment – the leave types the signed-in employee may encash,
    # with the days that can still be asked for (the employee could not read the leave types to choose one)
    @action(detail=False, methods=['get'], url_path='my-types')
    def my_types(self, request):
        from SelfService.services import my_employee
        from LeavePolicy import engine as _le
        me = my_employee(request)
        if me is None:
            return Response({'rows': []})
        from django.apps import apps as _apps
        LT = _apps.get_model('calendars', 'leave_type')
        rows = []
        for lt in LT.objects.all().order_by('name'):
            line = _le.line_for(me, lt.pk)
            if line is None or not line.encashable:
                continue
            bal = float(_le.balance_row(me.pk, lt.pk).balance or 0)
            waiting = sum(float(x.encashment_days or 0) for x in LeaveEncashment.objects.filter(employee=me, leave_type=lt, status__in=('draft', 'pending')))
            left = max(bal - waiting, 0)
            if line.encash_max_per_year:
                # v1.107.10 (QA 14): the yearly limit counts what was encashed this leave year and what is waiting – the form
                # offered "up to 15 days" when 15 were already asked for, and the request was then refused
                y0, y1 = _le.leave_year(line.policy, _le._zt_today(), me)
                used = sum(float(x.encashment_days or 0) for x in LeaveEncashment.objects.filter(
                    employee=me, leave_type=lt, status__in=('approved', 'processed'), approved_at__date__gte=y0, approved_at__date__lte=y1))
                left = min(left, max(float(line.encash_max_per_year) - used - waiting, 0))
            if bal <= 0 or left <= 0:
                continue
            rows.append({'id': lt.pk, 'name': lt.name, 'balance': bal, 'waiting': waiting, 'can_encash': left})
        return Response({'rows': rows})

    def get_queryset(self):
        return LeaveEncashment.objects.select_related(
            "employee",
            "leave_type",
            "approved_by",
            "payroll_run",
        ).order_by("-created_at")

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        employee = self._get_employee(request.data.get("employee"))
        leave = self._get_leave_type(request.data.get("leave_type"))

        if not employee:
            return Response(
                {"error": "Employee not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not leave:
            return Response(
                {"error": "Leave type not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        days = self._decimal(request.data.get("encashment_days"))
        if days is None or days <= 0:
            return Response(
                {"error": "encashment_days must be greater than 0."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        balance = emp_leave_balance.objects.filter(
            employee=employee,
            leave_type=leave,
        ).first()

        if not balance:
            return Response(
                {"error": "Leave balance not found for this employee."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        leave_balance = Decimal(str(balance.balance or 0))

        if leave_balance <= 0:
            return Response(
                {"error": "Employee has no available leave balance."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if days > leave_balance:
            return Response(
                {
                    "error": "Encashment days cannot exceed available leave balance.",
                    "leave_balance": str(leave_balance),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # v1.10.0: the employee's leave policy (encashable leave type, days per leave year)
        try:
            from LeavePolicy.engine import check_encashment
            problems = check_encashment(LeaveEncashment(employee=employee, leave_type=leave, encashment_days=days))
        except ImportError:
            problems = []
        if problems:
            return Response({"error": " ".join(problems), "problems": problems}, status=status.HTTP_400_BAD_REQUEST)

        formula = (
            request.data.get("formula")
            or DEFAULT_ENCASHMENT_FORMULA
        ).strip()

        variables = get_formula_variables(employee=employee)
        variables["encashment_days"] = days
        variables["leave_balance"] = leave_balance

        try:
            amount = evaluate_formula(
                formula,
                variables,
                employee,
                None,
            )
        except Exception as exc:
            return Response(
                {
                    "error": "Unable to calculate leave encashment.",
                    "details": str(exc),
                    "formula": formula,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        salary = self._get_salary_values(employee, variables)

        encashment = LeaveEncashment.objects.create(
            employee=employee,
            leave_type=leave,
            leave_balance=leave_balance,
            encashment_days=days,
            basic_salary=salary["basic_salary"],
            total_salary=salary["total_salary"],
            fixed_days=variables.get("fixed_days", Decimal("0.00")),
            calendar_days=variables.get("calendar_days", Decimal("0.00")),
            formula_used=formula,
            encashment_amount=amount,
            status="pending",
            remarks=request.data.get("remarks", ""),
        )

        return Response(
            self.get_serializer(encashment).data,
            status=status.HTTP_201_CREATED,
        )

    # v1.40.1: the Edit screen can change the formula (and the days): the amount is worked out again with the
    # employee's current salary values and saved as formula_used, like on create. `formula` was write-only and
    # not a model field, so PUT/PATCH used to drop it silently.
    @transaction.atomic
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        # v1.62.2 (item 57): this screen could set the status to approved / processed directly – the leave balance was not
        # reduced and payroll never paid it (no approval date). Approving / rejecting goes through Leave › Encashment
        # approvals only (balance check, ledger "encashed", approval steps, paid with the next payroll); here only an open
        # encashment can be put back to draft / pending or cancelled.
        new_status = serializer.validated_data.get('status')
        if new_status is not None and new_status != instance.status and (
                new_status not in ('draft', 'pending', 'cancelled') or instance.status not in ('draft', 'pending')):
            from Translations.i18n import tr
            transaction.set_rollback(True)
            return Response({"error": tr("Leave encashments are approved or rejected in Leave › Encashment approvals – the leave "
                                         "balance is reduced there and the amount is paid with the next payroll.")},
                            status=status.HTTP_400_BAD_REQUEST)
        formula = serializer.validated_data.pop('formula', None)
        sent = 'formula' in request.data and str(request.data.get('formula') or '').strip()
        formula = (str(sent).strip() if sent else (instance.formula_used or DEFAULT_ENCASHMENT_FORMULA)).strip()
        obj = serializer.save()
        days = self._decimal(obj.encashment_days)
        if days is None or days <= 0:
            return Response({"error": "encashment_days must be greater than 0."}, status=status.HTTP_400_BAD_REQUEST)
        if obj.status in ('processed',):
            # the money has gone to payroll: nothing to recalculate
            return Response(self.get_serializer(obj).data)
        variables = get_formula_variables(employee=obj.employee)
        variables["encashment_days"] = days
        balance = emp_leave_balance.objects.filter(employee=obj.employee, leave_type=obj.leave_type).first()
        leave_balance = Decimal(str(balance.balance or 0)) if balance else Decimal(str(obj.leave_balance or 0))
        variables["leave_balance"] = leave_balance
        salary = self._get_salary_values(obj.employee, variables)
        variables.setdefault("total_salary", salary["total_salary"])   # listed by formula-variables, so usable here
        from .formula import calculate
        amount, err, _w = calculate(formula, variables)
        if err:
            transaction.set_rollback(True)
            return Response({"error": "Unable to calculate leave encashment.", "details": str(err), "formula": formula},
                            status=status.HTTP_400_BAD_REQUEST)
        obj.formula_used = formula
        obj.encashment_amount = amount
        obj.leave_balance = leave_balance
        obj.basic_salary = salary["basic_salary"]
        obj.total_salary = salary["total_salary"]
        obj.fixed_days = variables.get("fixed_days", Decimal("0.00"))
        obj.calendar_days = variables.get("calendar_days", Decimal("0.00"))
        obj.save()
        return Response(self.get_serializer(obj).data)

    def partial_update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return self.update(request, *args, **kwargs)

    @staticmethod
    def _get_employee(employee_id):
        if not employee_id:
            return None
        try:
            return emp_master.objects.get(id=employee_id)
        except emp_master.DoesNotExist:
            return None

    @staticmethod
    def _get_leave_type(leave_type_id):
        if not leave_type_id:
            return None
        try:
            return leave_type.objects.get(id=leave_type_id)
        except leave_type.DoesNotExist:
            return None

    @staticmethod
    def _decimal(value):
        try:
            return Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None

    @staticmethod
    def _get_salary_values(employee, variables):
        structures = EmployeeSalaryStructure.objects.filter(
            employee=employee,
            is_active=True,
        )

        total_salary = sum(
            (Decimal(str(s.amount)) for s in structures if s.amount is not None),
            Decimal("0.00"),
        )

        return {
            "basic_salary": Decimal(
                str(variables.get("basic_salary", "0.00"))
            ),
            "total_salary": total_salary,
        }
    @action(
    detail=False,
    methods=["get"],
    url_path="formula-variables"
    )
    def formula_variables(self, request):

        variables = [
            "basic_salary",
            "total_salary",
            "fixed_days",
            "calendar_days",
            "encashment_days",
        ]

        leave_types = leave_type.objects.all()

        for leave in leave_types:
            leave_code = (
                getattr(leave, "code", None)
                or getattr(leave, "leave_type", None)
                or leave.name
            )

            safe_code = (
                str(leave_code)
                .replace("-", "_")
                .replace(" ", "_")
                .replace("/", "_")
                .replace(".", "_")
                .lower()
            )

            variables.append(
                f"leave_balance_{safe_code}"
            )

        return Response({
            "variables": variables,
            "default_formula": "basic_salary / fixed_days * encashment_days"
        })

class ComponentSwitchOffView(APIView):
    """v1.67.16 (bug list 11/11 item 14) – GET ?component= → what switching it off changes (employees, templates, why it is a
    duplicate); POST {component} → takes it off every salary (payroll_guards.switch_off). Rights: change salary component."""

    def _allowed(self, request):
        try:
            from AccessControl.access import ctx
            c = ctx(request)
            return c.admin or 'change_salarycomponent' in c.codes
        except Exception:   # noqa: BLE001
            return bool(getattr(request.user, 'is_superuser', False))

    def get(self, request):
        from Translations.i18n import tr
        from .payroll_guards import duplicate_setup
        c = SalaryComponent.objects.filter(pk=request.query_params.get('component') or 0).first()
        if c is None:
            return Response({'detail': tr('Salary component not found.')}, status=404)
        dup = [b for a, b in duplicate_setup() if a.pk == c.pk]
        return Response({'id': c.pk, 'name': c.name, 'code': c.code,
                         'employees': EmployeeSalaryStructure.objects.filter(component=c, is_active=True).values('employee_id').distinct().count(),
                         'templates': SalaryStructure.objects.filter(components=c).count(),
                         'duplicate_of': dup[0].name if dup else '', 'can': self._allowed(request)})

    def post(self, request):
        from Translations.i18n import tr
        from .payroll_guards import switch_off
        if not self._allowed(request):
            return Response({'detail': tr('Only a company administrator or a user who may change salary components can do this.')}, status=403)
        from .payroll_guards import duplicate_setup
        if not any(str(a.pk) == str(request.data.get('component')) for a, _b in duplicate_setup()):
            # v1.67.16: only a component that duplicates a statutory pension scheme is switched off here
            return Response({'detail': tr('This component does not duplicate a statutory pension scheme, so it is not switched off here.')}, status=400)
        try:
            n = switch_off(request.data.get('component'), request.user)
        except ValueError as e:
            return Response({'detail': tr(str(e))}, status=400)
        return Response({'detail': tr('Switched off – taken off the salary of {0} employee(s). The statutory scheme still deducts the pension.', n),
                         'employees': n})
