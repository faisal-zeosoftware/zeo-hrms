from django.urls import path

from .app import app
from .views import ProjectJobView

from zeo.appkit.printing import enable as _print_enable   # v1.101.3 the PDF button and "Print as…" on every transaction screen
_print_enable(app)
urlpatterns = app.urls() + [path('api/project/<int:pid>/', ProjectJobView.as_view())]   # v1.99.0 the Job costing tab of a project
