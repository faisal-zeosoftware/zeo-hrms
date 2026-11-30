from .app import app

from zeo.appkit.printing import enable as _print_enable   # v1.101.3 the PDF button and "Print as…" on every transaction screen
_print_enable(app)
urlpatterns = app.urls()
