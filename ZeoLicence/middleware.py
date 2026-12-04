"""v1.28.0 – Enterprise licence checks for every request (only with ZEO_EDITION=enterprise).

  read-only (licence ended beyond the grace period, no licence after the evaluation, or one that starts later):
      saving is refused with 423 and the reason – viewing, exports, reports and print work; the licence screen,
      sign-in and the language stay open so the new file can be uploaded;
  an app the licence does not include: saving in it is refused (as for ZEO Cloud app licences).
v1.106.13 (QA 16/16 licensing):
  * an app the licence does not include cannot be opened either – its screens' APIs answer 423 also for reading;
  * every app is checked: POS, Garage, Job Costing and Documents were missing;
  * the check fails closed – if it cannot run, a change is refused (503) instead of going through; reading still works.
"""
import json
import logging
import re

from django.http import HttpResponse

log = logging.getLogger(__name__)
SAFE = ('GET', 'HEAD', 'OPTIONS')
OPEN = ('/licence/', '/users/token', '/users/validate-credentials', '/users/verify-otp', '/users/send-otp',
        '/users/send-reset-otp', '/users/verify-reset-otp', '/users/reset-password', '/users/change-password',
        '/language/', '/admin', '/static', '/media', '/mobile/api/unlock/', '/users/sso/', '/users/2fa/', '/scim/', '/users/sign-in-link/')   # v1.54.0, v1.56.0
READONLY_OK = re.compile(r'notif|/language/api/me|assistant|/export|/report|/views/api', re.I)
# one list for ZEO Cloud and Enterprise (v1.106.13): the URL prefix of each licensed app
APP_PREFIX = [('/payroll-plus/', 'payroll'), ('/accounting/', 'payroll'), ('/payroll/', 'payroll'), ('/zeo-projects/', 'projects'), ('/zeo-crm/', 'crm'),
              ('/zeo-property/', 'property'), ('/zeo-maintenance/', 'maintenance'), ('/zeo-assets/', 'assets'), ('/zeo-hse/', 'hse'),
              ('/zeo-inventory/', 'inventory'), ('/zeo-ledger/', 'accounting'), ('/zeo-sales/', 'sales'), ('/zeo-purchase/', 'purchase'),
              ('/zeo-manufacturing/', 'manufacturing'), ('/zeo-pos/', 'pos'), ('/zeo-garage/', 'garage'), ('/zeo-job-costing/', 'jobcosting'),
              ('/zeo-apps/dms/', 'documents')]


def app_of(path):
    return next((a for p, a in APP_PREFIX if path.startswith(p)), None)


def _json(data, status):
    return HttpResponse(json.dumps(data), status=status, content_type='application/json')


class LicenceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            from .licence import edition_on
            on = edition_on()
        except Exception:
            log.exception('licence check: edition')
            on = True
        if not on or request.method == 'OPTIONS' or request.path.startswith(OPEN):
            return self.get_response(request)
        safe = request.method in SAFE or bool(READONLY_OK.search(request.path))
        try:
            blocked = self.check(request, safe)
        except Exception:
            log.exception('licence check')
            # v1.106.13 fail closed: a change is refused when the licence cannot be checked; reading still works
            blocked = None if safe else _json({'detail': 'The licence could not be checked. Please try again in a minute.', 'licence': 'error'}, 503)
        return blocked or self.get_response(request)

    def check(self, request, safe=False):
        from Translations.i18n import tr
        from .licence import app_allowed, current
        app = app_of(request.path)
        if app and not app_allowed(app):   # v1.106.13 not in the licence: closed for reading too
            return _json({'detail': tr('{0} is not in the ZEO licence of this server.', app.title()), 'licence': 'app'}, 423)
        if safe:
            return None
        st = current()
        if st['read_only']:
            return _json({'detail': tr('Read-only: {0}', st['message']), 'licence': st['status']}, 423)
        return None
