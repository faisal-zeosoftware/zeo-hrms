"""v1.61.0 – public API v1 (see ZeoAdmin.api_v1)."""
from django.http import JsonResponse
from django.urls import path, re_path

from . import api_v1 as A
from . import api_ai as AI   # v1.73.17
from ZeoConnect import inbound as ERP   # v1.102.0 the documents of every app

urlpatterns = [
    path('', A.IndexView.as_view()),
    path('employees/', A.EmployeesView.as_view()),
    path('employees/<int:pk>/', A.EmployeesView.as_view()),
    path('branches/', A.OrgView.as_view(kind='branches')),
    path('departments/', A.OrgView.as_view(kind='departments')),
    path('designations/', A.OrgView.as_view(kind='designations')),
    path('leave-requests/', A.LeaveRequestsView.as_view()),
    path('leave-balances/', A.LeaveBalancesView.as_view()),
    path('attendance-days/', A.AttendanceDaysView.as_view()),
    path('attendance/punches/', A.PunchesView.as_view()),
    path('payslips/', A.PayslipsView.as_view()),
    path('erp/', ERP.ErpIndexView.as_view()),                                  # v1.102.0
    path('erp/<str:path>/', ERP.ErpDocsView.as_view()),
    path('erp/<str:path>/<int:pk>/', ERP.ErpDocsView.as_view()),
    path('erp/<str:path>/<int:pk>/<str:action>/', ERP.ErpDocsView.as_view()),
    path('ai/changes/', AI.AIChangesView.as_view()),                          # v1.73.17 API for AI tools
    path('ai/changes/<int:pk>/', AI.AIChangeView.as_view()),
    path('ai/changes/<int:pk>/<str:action>/', AI.AIChangeView.as_view()),
    # v1.106.13 (QA 7/16) any other address of API v1 – e.g. /employees/abc/ – answered Django's HTML "Not Found" page
    re_path(r'^.*$', lambda request, *a, **k: JsonResponse({'detail': 'No such API v1 address – see GET /api/v1/ for the list.', 'code': 'not_found'},
                                                          status=404)),
]
