from django.urls import path

from . import views as V
from .app import app

from zeo.appkit.printing import enable as _print_enable   # v1.101.3 the PDF button and "Print as…" on every transaction screen
_print_enable(app)
urlpatterns = app.urls() + [
    path('api/scan/', V.ScanView.as_view(app=app)),        # v1.75.0
    path('api/scan/docs/', V.ScanDocsView.as_view(app=app)),            # v1.96.0 (#243) the phone's scanning pages
    path('api/scan/catalogue/', V.ScanCatalogueView.as_view(app=app)),
    path('api/scan/sync/', V.ScanSyncView.as_view(app=app)),
    path('api/labels/', V.LabelsView.as_view(app=app)),
    path('api/doc/<int:pk>/note.pdf', V.NoteView.as_view(app=app)),
    path('api/import/opening/', V.OpeningImportView.as_view(app=app)),
]
