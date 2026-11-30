from django.urls import path

from .app import app
from .public import AcceptView

from zeo.appkit.printing import enable as _print_enable   # v1.101.3 the PDF button and "Print as…" on every transaction screen
_print_enable(app)
urlpatterns = [path('api/accept/<str:token>/', AcceptView.as_view())] + app.urls()   # v1.83.3.3 the customer's online acceptance
