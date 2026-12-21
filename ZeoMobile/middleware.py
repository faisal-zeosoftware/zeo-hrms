"""v1.107.2 – an installed app older than the server accepts (ZeoMobile.views.min_app) gets 426 on every mobile call except
/mobile/api/info/ and /mobile/api/crash/: the app then shows "Update ZEO Books" with the store link and blocks the rest.
Browsers (the web app, /m on the web) are never stopped – they always load the server's own screens."""
from django.http import JsonResponse

OPEN = ('/mobile/api/info/', '/mobile/api/crash/')


class AppVersionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        p = request.path
        if request.META.get('HTTP_X_ZEO_APP') and not p.startswith(OPEN):
            from .views import min_app, store_links, too_old, tr
            if too_old(request):
                return JsonResponse({'detail': tr('This version of the ZEO Books app is too old for this server. Update the app to go on.'),
                                     'code': 'app_update_required', 'min_app': min_app(), 'store': store_links()}, status=426)
        return self.get_response(request)
