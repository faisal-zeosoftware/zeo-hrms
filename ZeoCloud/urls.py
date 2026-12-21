from django.urls import path

from . import console_ops as CO
from . import views as V
from . import approval_views as AV
from . import lifecycle_views as LV   # v1.67.1 (companies)
from . import support_views as SV   # v1.106.17 ZEO Books support tickets

urlpatterns = [
    path('api/signup/plans/', V.SignupPlansView.as_view()),
    path('api/signup/', V.SignupView.as_view()),
    path('api/jobs/<str:job>/', V.JobView.as_view()),
    path('api/jobs/<str:job>/retry/', V.JobRetryView.as_view()),   # v1.67.2 (signup)
    path('api/status/', V.StatusView.as_view()),
    path('api/domain-company/', V.DomainCompanyView.as_view()),   # v1.67.26 custom domain (public)
    path('api/notices/seen/', V.NoticesSeenView.as_view()),
    path('api/accounts/<int:pk>/subscription/', V.SubscriptionView.as_view()),
    path('api/accounts/<int:pk>/companies/', V.AccountCompanyCreateView.as_view()),
    path('api/accounts/<int:pk>/request/', V.RequestView.as_view()),
    path('api/accounts/<int:pk>/security/', V.SecurityView.as_view()),
    path('api/accounts/<int:pk>/export/', V.AccountExportView.as_view()),        # v1.107.2 (QA 11/16) export all data
    path('api/exports/<str:token>/', V.AccountExportFileView.as_view()),
    path('api/accounts/<int:pk>/databases/', V.AccountDatabasesView.as_view()),                  # v1.26.0
    path('api/accounts/<int:pk>/databases/<str:key>/', V.AccountDatabaseView.as_view()),
    path('api/accounts/<int:pk>/moves/', V.AccountMovesView.as_view()),
    path('api/db-jobs/<str:job>/', V.DbJobView.as_view()),
    path('api/console/me/', V.ConsoleMeView.as_view()),
    path('api/console/settings/', AV.ConsoleSettingsView.as_view()),             # v1.105.6
    path('api/console/requests/', AV.ConsoleRequestsView.as_view()),
    path('api/console/requests/<int:pk>/', AV.ConsoleRequestView.as_view()),
    path('api/console/customers/', V.ConsoleCustomersView.as_view()),
    path('api/console/customers/<int:pk>/', V.ConsoleCustomerView.as_view()),
    path('api/console/customers/<int:pk>/action/', V.ConsoleActionView.as_view()),
    path('api/console/customers/<int:pk>/apps/', V.ConsoleAppsView.as_view()),
    path('api/console/customers/<int:pk>/invoices/', V.ConsoleInvoicesView.as_view()),
    path('api/console/customers/<int:pk>/companies/', V.ConsoleCompaniesView.as_view()),
    path('api/console/invoices/<int:pk>/paid/', V.ConsoleInvoicePaidView.as_view()),
    path('api/console/invoices/<int:pk>/odoo/', V.ConsoleInvoiceOdooView.as_view()),   # v1.28.0
    path('api/console/unlinked/', V.ConsoleUnlinkedView.as_view()),
    path('api/console/plans/', V.ConsolePlansView.as_view()),
    path('api/console/databases/', V.ConsoleDatabasesView.as_view()),                         # v1.24.0
    path('api/console/customers/<int:pk>/moves/', V.ConsoleMovesView.as_view()),
    path('api/console/customers/<int:pk>/change-plan/', V.ConsoleChangePlanView.as_view()),
    path('api/console/moves/<int:pk>/', V.ConsoleMoveView.as_view()),
    path('api/console/customers/<int:pk>/import/', V.ConsoleImportView.as_view()),     # v1.106.18 on-premise company
    path('api/console/imports/<str:job>/', V.ConsoleImportJobView.as_view()),
    # v1.67.1 (companies) make inactive / active, delete (kept 30 days), the backup download, restore (Adept)
    path('api/companies/<int:pk>/life/', LV.CompanyLifeView.as_view()),
    path('api/companies/<int:pk>/delete/', LV.CompanyDeleteView.as_view()),
    path('api/deleted-backups/<str:token>/', LV.DeletedBackupView.as_view()),
    path('api/console/deleted/', LV.ConsoleDeletedView.as_view()),
    # v1.107.0 console: health, failed jobs, diagnosis, owner view, trials, countries, removed databases, export, log, programs
    path('api/console/health/', CO.ConsoleHealthView.as_view()),
    path('api/console/jobs/', CO.ConsoleJobsView.as_view()),
    path('api/console/jobs/<int:pk>/', CO.ConsoleJobView.as_view()),
    path('api/console/customers/<int:pk>/diagnosis/', CO.ConsoleDiagnosisView.as_view()),
    path('api/console/customers/<int:pk>/flags/', CO.ConsoleFlagsView.as_view()),
    path('api/console/customers/<int:pk>/owner-view/', CO.ConsoleOwnerView.as_view()),
    path('api/console/customers/<int:pk>/email/', CO.ConsoleEmailOwnerView.as_view()),
    path('api/console/customers/<int:pk>/source/', CO.ConsoleSourceView.as_view()),
    path('api/console/customers/export/', CO.ConsoleExportView.as_view()),
    path('api/console/trials/', CO.ConsoleTrialsView.as_view()),
    path('api/console/countries/', CO.ConsoleCountriesView.as_view()),
    path('api/console/retired-databases/', CO.ConsoleRetiredView.as_view()),
    path('api/console/log/', CO.ConsoleLogView.as_view()),
    path('api/console/invoices/<int:pk>/void/', CO.ConsoleInvoiceVoidView.as_view()),
    path('api/console/program/', CO.ConsoleProgramSummaryView.as_view()),
    path('api/console/referrers/', CO.ConsoleReferrersView.as_view()),
    path('api/console/referrers/<int:pk>/', CO.ConsoleReferrerView.as_view()),
    path('api/console/partners/', CO.ConsolePartnersView.as_view()),
    path('api/console/partners/<int:pk>/', CO.ConsolePartnerView.as_view()),
    path('api/console/deals/', CO.ConsoleDealsView.as_view()),
    path('api/console/deals/<int:pk>/', CO.ConsoleDealView.as_view()),
    path('api/console/earnings/', CO.ConsoleEarningsView.as_view()),
    path('api/console/statement/', CO.ConsoleStatementView.as_view()),
    path('api/refer/', CO.ReferrerJoinView.as_view()),                 # public: become a referrer
    path('api/partners/apply/', CO.PartnerApplyView.as_view()),        # public: apply as a partner
    path('api/partner/', CO.PartnerPortalView.as_view()),              # a partner's own portal (its logins)
    # v1.106.17 ZEO Books support tickets: Help & support (customer), the Enterprise relay and the console's controls
    path('api/support/status/', SV.SupportStatusView.as_view()),
    path('api/support/tickets/', SV.SupportTicketsView.as_view()),
    path('api/support/tickets/<int:pk>/', SV.SupportTicketView.as_view()),
    path('api/support/people/', SV.SupportPeopleView.as_view()),
    path('api/support/access/', SV.SupportAccessView.as_view()),
    path('api/console/support/access/<int:pk>/open/', SV.ConsoleSupportOpenView.as_view()),   # v1.107.2 (QA 11/16) Adept opens a company only with consent
    path('api/support/remote/', SV.SupportRemoteView.as_view()),
    path('api/console/support/', SV.ConsoleSupportView.as_view()),
]
