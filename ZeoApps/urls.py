from django.urls import path

from . import directory as DR   # v1.67.3 (apps) the employee directory of the company core
from . import views as V
from . import permgroups as PG   # v1.67.6 (setup) item 10
from . import useremployee as UE   # v1.67.6 (setup) item 9
from . import fieldaccess_views as FAV   # v1.105.2 Settings › Field access

urlpatterns = [
    path('api/apps/', V.AppsView.as_view()),
    path('api/features/hrms/', V.HrFeaturesView.as_view()),               # v1.75.1 Settings › Features of HRMS
    path('api/apps/<str:key>/activate/', V.ActivateView.as_view()),
    path('api/apps/<str:key>/deactivate/', V.DeactivateView.as_view()),
    path('api/apps/<str:key>/impact/', V.ImpactView.as_view()),         # v1.102.0
    path('api/apps/<str:key>/history/', V.HistoryView.as_view()),       # v1.102.0
    path('api/apps/<str:key>/setup/', V.AppSetupView.as_view()),        # v1.67.6 (setup) item 5
    path('api/apps/<str:key>/wizard/', V.AppWizardView.as_view()),      # v1.102.0 the wizards asked when an app is opened
    path('api/setup-overview/', V.SetupOverviewView.as_view()),        # v1.102.0 Settings › Setup of the apps
    path('api/numbering/', V.NumberingView.as_view()),                # v1.67.6 (setup) item 4
    path('api/numbering/yearly/', V.YearlyNumberingView.as_view()),   # v1.106.13 restart every financial year
    path('api/permission-groups/', PG.GroupsView.as_view()),          # v1.67.6 (setup) item 10
    path('api/permission-catalogue/', PG.CatalogueView.as_view()),    # v1.67.6 (setup) item 10
    path('api/user-employee/', UE.UserEmployeeView.as_view()),        # v1.67.6 (setup) item 9
    path('api/field-access/', FAV.FieldAccessView.as_view()),                  # v1.105.2
    path('api/field-access/screens/', FAV.FieldAccessScreensView.as_view()),
    path('api/field-access/<str:rid>/', FAV.FieldAccessOneView.as_view()),
    path('api/directory/', DR.DirectoryView.as_view()),               # v1.67.3 (apps)
    path('api/directory/<int:pk>/', DR.DirectoryOneView.as_view()),   # v1.67.3 (apps)
]
