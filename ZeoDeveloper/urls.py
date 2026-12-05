from django.urls import path

from . import views as V

urlpatterns = [
    path('api/status/', V.StatusView.as_view()),
    path('api/settings/', V.SettingsView.as_view()),
    path('api/scripts/', V.ScriptsView.as_view()),
    path('api/scripts/<int:pk>/', V.ScriptView.as_view()),
    path('api/scripts/<int:pk>/versions/', V.VersionsView.as_view()),
    path('api/scripts/<int:pk>/compare/', V.CompareView.as_view()),
    path('api/scripts/<int:pk>/restore/', V.RestoreView.as_view()),
    path('api/scripts/<int:pk>/run/', V.RunView.as_view()),
    path('api/test/', V.TestView.as_view()),
    path('api/check/', V.CheckView.as_view()),
    path('api/help/', V.HelpView.as_view()),
    path('api/models/', V.ModelsView.as_view()),
    path('api/records/', V.RecordsView.as_view()),        # v1.106.9 records of an app's type to test a script on
    path('api/fields/', V.FieldsView.as_view()),
    path('api/runs/', V.RunsView.as_view()),
    path('api/runs/<int:pk>/', V.RunDetailView.as_view()),
    path('api/actions/', V.ActionsView.as_view()),
    path('api/actions/<int:pk>/<str:decision>/', V.ActionDecideView.as_view()),
    path('api/rate-tables/', V.TablesView.as_view()),
    path('api/rate-tables/<int:pk>/', V.TableView.as_view()),
    path('api/reports/', V.ReportsView.as_view()),
    path('api/reports/<int:pk>/', V.ReportView.as_view()),
    path('api/prints/', V.PrintsView.as_view()),
    path('api/prints/<int:pk>/', V.PrintView.as_view()),
    path('api/print/<int:pk>/<str:rec>/', V.PrintRecordView.as_view()),
    path('api/scheduled/', V.CalcsView.as_view()),
    path('api/scheduled/<int:pk>/', V.CalcView.as_view()),
    path('api/scheduled/<int:pk>/run/', V.CalcRunView.as_view()),
    path('api/formula/preview/', V.FormulaPreviewView.as_view()),
    path('api/link-options/', V.LinkOptionsView.as_view()),
    path('api/qr/', V.QrView.as_view()),
    path('api/templates/', V.TemplatesView.as_view()),
    path('api/templates/<str:key>/install/', V.TemplateInstallView.as_view()),
    path('api/export/', V.ExportView.as_view()),
    path('api/import/preview/', V.ImportPreviewView.as_view()),
    path('api/import/', V.ImportView.as_view()),
    path('api/uninstall/', V.UninstallView.as_view()),             # v1.106.17 remove modules and all that belongs to them
]
