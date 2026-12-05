from django.urls import path, include
from . views import (StandardMastersView,FiscalYearViewSet,PeriodViewSet,BranchViewSet,DepartmentViewSet,DocNumberingviewset,FiscalPeriodDatesView,
                     DesignationViewSet,CatogoryViewSet,CompanyFiscalData,permissionviewset,Groupviewset,permviewset,FiscalYearDatesView,DeptBulkUploadViewSet,DesignationBulkUploadViewSet,
                   save_notification_settings,CompanyPolicyViewSet,list_data_in_schema,CategoryBulkUploadViewSet,AnnouncementViewSet,
                   AnnouncementCommentViewSet,AssetTypeViewSet,AssetMasterViewSet,Asset_CustomFieldValueViewSet,AssetReportViewset,AssetTransactionReportViewset,AssetAllocationViewSet,AssetRequestViewSet,AssetCustomFieldViewSet,
                   GratuityTableViewset,FolderViewSet,DocumentViewSet,AssetEmailTemplateViewset,AssetApprovalLevelViewset,AssetApprovalViewset,EscalationRuleViewSet,BranchGeoFenceViewSet,UserBranchAccessViewSet,
                   UserAccessibleBranchListAPIView,AssetNotificationsViewSet
                   )
from rest_framework.routers import DefaultRouter

router = DefaultRouter()



router.register(r'Branch', BranchViewSet)
router.register(r'Department', DepartmentViewSet)
router.register(r'Dept-bulkupload', DeptBulkUploadViewSet,basename='dept_bulkupload')
router.register(r'Designation', DesignationViewSet)
router.register(r'Desigtn-bulkupload', DesignationBulkUploadViewSet,basename='Desigtn_bulkupload')
router.register(r'Catogory', CatogoryViewSet)
router.register(r'Category-bulkupload', CategoryBulkUploadViewSet,basename='Category_bulkupload')
router.register(r'fiscal-years', FiscalYearViewSet)
router.register(r'periods', PeriodViewSet)
router.register(r'permissions', permissionviewset)
router.register(r'Group', Groupviewset)
router.register(r'perm', permviewset)
router.register(r'document-numbering', DocNumberingviewset)
router.register(r'policies', CompanyPolicyViewSet, basename='companypolicy')
router.register(r'announcements', AnnouncementViewSet, basename='announcement')
router.register(r'announcement-comments', AnnouncementCommentViewSet, basename='announcement-comments')
# router.register(r'e-attendance', AttendanceViewSet, basename='e-attendance')
router.register(r'asset-type', AssetTypeViewSet, basename='asset-type')
router.register(r'assets', AssetMasterViewSet, basename='asset-master')
router.register(r'asset-allocations', AssetAllocationViewSet, basename='asset-allocations')
router.register(r'asset-Request', AssetRequestViewSet, basename='assets-Request')
router.register(r'asset-email-template', AssetEmailTemplateViewset, basename='asset-email-template')
router.register(r'asset-notification',AssetNotificationsViewSet, basename='asset-notification')
router.register(r'asset-request-approvals', AssetApprovalViewset,basename='asset_request_approvals')
router.register(r'asset-request-approvals-levels', AssetApprovalLevelViewset,basename='asset_request_approvals_levels')
router.register(r'asset-escalation-rules',EscalationRuleViewSet, basename='asset-escalation-rules')
router.register(r'asset-customfield', AssetCustomFieldViewSet, basename='assets-customfield')
router.register(r'asset-customfield-value', Asset_CustomFieldValueViewSet, basename='assets-customfield-value')
router.register(r'asset-Report', AssetReportViewset, basename='assets-Report')
router.register(r'asset-transaction-report', AssetTransactionReportViewset, basename='assets-transaction-report')
router.register(r'gratuity', GratuityTableViewset, basename='gratuity')
router.register(r'folders', FolderViewSet,'folders')
router.register(r'documents', DocumentViewSet,'folder-documents')
router.register(r'user-branch-access', UserBranchAccessViewSet,'user-branch-access')

router.register(r'branch-geofence', BranchGeoFenceViewSet,'branch-geofence')




urlpatterns = [
    # Other paths
    path('api/masters/standard/', StandardMastersView.as_view(), name='standard-masters'),
    path('api/', include(router.urls)),

    path('company-fiscal-data/<int:company_id>/', CompanyFiscalData.as_view(), name='company-fiscal-data'),
    path('fiscal_periods/<int:fiscal_year_id>/<int:period_number>/dates/', FiscalPeriodDatesView.as_view(), name='fiscal-period-dates'),
    path('fiscal_years/<int:fiscal_year_id>/dates/', FiscalYearDatesView.as_view(), name='fiscal-year-dates'),
    path('save-notification-settings/', save_notification_settings, name='save-notification-settings'),
    path('policies/<int:pk>/download/', CompanyPolicyViewSet.as_view({'get': 'download_policy'}), name='download_policies'),   # v1.106.16 pk (policy_id: 500 on every call)
    path('api/schema-data/', list_data_in_schema, name='list_data_in_schema'),
    path('api/user-accessible-branches/',UserAccessibleBranchListAPIView.as_view(),name='user-accessible-branches'),

    
    ]