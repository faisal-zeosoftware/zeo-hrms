from django.http import HttpResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

from .app import app


@csrf_exempt
def punchout_return(request, pk):
    """v1.96.0 (#247) the supplier's catalogue posts the cart here (cxml-urlencoded / cxml-base64 form field) – only for a session we opened"""
    import base64
    from django_tenants.utils import schema_context  # noqa: F401
    from . import intl as PI
    from .models import PunchoutCatalog
    if request.method != 'POST':
        return HttpResponse('POST the cart.', status=405)
    cat = PunchoutCatalog.objects.filter(pk=pk, is_active=True).first()
    if cat is None:
        return HttpResponse('Unknown catalogue.', status=404)
    text = request.POST.get('cxml-urlencoded') or ''
    try:
        if not text and request.POST.get('cxml-base64'):   # v1.107.2 (QA 7/16) text that is not base64 answered 500
            text = base64.b64decode(request.POST['cxml-base64'], validate=False).decode('utf-8', 'replace')
        po, unknown = PI.returned_cart(cat, text)
    except PI.PurIntlError as e:
        return HttpResponse(e.message, status=400)
    except Exception:   # noqa: BLE001
        import logging
        logging.getLogger('zeo.punchout').exception('punch-out cart of catalogue %s', pk)
        return HttpResponse('The cart could not be read – the punch-out session stays open: send the cart again.', status=400)
    return HttpResponse(f'<html><body><p>The cart is in ZEO as draft purchase order {po.pk} ({po.lines.count()} lines). You can close this page.</p></body></html>')


from zeo.appkit.printing import enable as _print_enable   # v1.101.3 the PDF button and "Print as…" on every transaction screen
_print_enable(app)
from .app3 import EXTRA_URLS as _X3   # v1.105.4 e-invoices received (the ASP connector posts them here)
urlpatterns = app.urls() + [path('api/punchout/return/<int:pk>/', punchout_return)] + _X3
