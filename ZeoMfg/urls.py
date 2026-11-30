import hashlib
import hmac
import json

from django.http import JsonResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

from .app import app


@csrf_exempt
def iot(request, code):
    """v1.96.0 (#261) machine data from the shop floor gateway: POST [{at, state, count, reject, code}] with the header X-ZEO-Key"""
    from . import intl as I
    from .models import Machine, MfgSettings
    if request.method != 'POST':
        return JsonResponse({'error': 'POST the signals.'}, status=405)
    st = MfgSettings.get()
    key = request.headers.get('X-ZEO-Key', '')
    if not st.iot_key_hash or not hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), st.iot_key_hash):
        return JsonResponse({'error': 'Wrong key.'}, status=403)
    m = Machine.objects.filter(code=code).first()
    if m is None:
        return JsonResponse({'error': f'No machine {code}.'}, status=404)
    try:
        rows = json.loads(request.body.decode() or '[]')
        rows = rows if isinstance(rows, list) else [rows]
        n, stops = I.ingest(m, rows)
    except I.S.MfgError as e:
        return JsonResponse({'error': e.message}, status=400)
    except ValueError:
        return JsonResponse({'error': 'The body is a JSON list of signals.'}, status=400)
    return JsonResponse({'signals': n, 'stops': stops})


from . import floor_views as FV   # noqa: E402  v1.97.0 the shop floor and planning screens

from zeo.appkit.printing import enable as _print_enable   # v1.101.3 the PDF button and "Print as…" on every transaction screen
_print_enable(app)
from .pdf import MfgPdfView   # noqa: E402  v1.101.0 the printed documents (the PDF button answered "not found")

urlpatterns = [path('api/r/<str:kind>/<int:pk>/pdf/', MfgPdfView.as_view(app=app))] + app.urls() + [path('api/iot/<str:code>/', iot),
                            path('api/floor/', FV.FloorHomeView.as_view(app=app)),
                            path('api/floor/sign-in/', FV.FloorSignInView.as_view(app=app)),
                            path('api/floor/queue/', FV.FloorQueueView.as_view(app=app)),
                            path('api/floor/op/<int:pk>/', FV.FloorOpView.as_view(app=app)),
                            path('api/floor/photo/<int:pk>/', FV.FloorPhotoView.as_view(app=app)),
                            path('api/planning/', FV.PlanningView.as_view(app=app))]
