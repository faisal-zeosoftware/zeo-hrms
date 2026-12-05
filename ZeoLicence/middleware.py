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
# v1.106.15 fix (QA 15 retest): the opens, clicks and unsubscribe links of marketing e-mails – a recipient can always unsubscribe,
# whatever the company's licence (also by the one-click POST of the List-Unsubscribe header)
PUBLIC_APP_PAGES = ('/zeo-crm/api/m/',)
READONLY_OK = re.compile(r'notif|/language/api/me|assistant|/export|/report|/views/api', re.I)
# one list for ZEO Cloud and Enterprise (v1.106.13): the URL prefix of each licensed app
APP_PREFIX = [('/payroll-plus/', 'payroll'), ('/accounting/', 'payroll'), ('/payroll/', 'payroll'), ('/zeo-projects/', 'projects'), ('/zeo-crm/', 'crm'),
              ('/zeo-property/', 'property'), ('/zeo-maintenance/', 'maintenance'), ('/zeo-assets/', 'assets'), ('/zeo-hse/', 'hse'),
              ('/zeo-inventory/', 'inventory'), ('/zeo-ledger/', 'accounting'), ('/zeo-sales/', 'sales'), ('/zeo-purchase/', 'purchase'),
              ('/zeo-manufacturing/', 'manufacturing'), ('/zeo-pos/', 'pos'), ('/zeo-garage/', 'garage'), ('/zeo-job-costing/', 'jobcosting'),
              ('/zeo-apps/dms/', 'documents')]


def app_of(path):
    return next((a for p, a in APP_PREFIX if path.startswith(p)), None)


LICENSED_APPS = {a for _, a in APP_PREFIX}


def app_closed(app):
    """v1.106.16 (QA 8/16 on 1.106.15): '' or why an app cannot be opened – not in the Enterprise licence, or not in the ZEO Cloud plan.
    The middlewares close an app's own URLs (423, reading too); screens outside them that show the app's records – Print (PDF, record
    list, preview) and the Inbox – ask here, so a purchase order is not printed or listed when Purchase is not in the licence. A licence
    that ended (read-only) still prints. If the check fails, reading goes on (as the Enterprise middleware does for reading)."""
    if not app or app not in LICENSED_APPS:
        return ''
    try:
        from Translations.i18n import tr
        from .licence import app_allowed, edition_on
        if edition_on() and not app_allowed(app):
            return tr('{0} is not in the ZEO licence of this server.', app.title())
        from ZeoCloud.services import app_licence_state, cloud_on, link_of_schema, APP_TITLES
        if cloud_on():
            from django.db import connection
            schema = getattr(connection, 'schema_name', 'public')
            link = link_of_schema(schema) if schema and schema != 'public' else None
            if link is not None and app_licence_state(link.account, app) == 'none':
                return tr('{0} is not in your plan.', APP_TITLES.get(app, app))
    except Exception:   # noqa: BLE001
        log.exception('licence check: app_closed')
    return ''


def _json(data, status):
    return HttpResponse(json.dumps(data), status=status, content_type='application/json')



def _safe_tr(text):
    """v1.106.16 the message in the user's language when it can be read; the English text when the database or cache is down"""
    try:
        from Translations.i18n import tr
        return tr(text)
    except Exception:   # noqa: BLE001
        return text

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
        if not on or request.method == 'OPTIONS' or request.path.startswith(PUBLIC_APP_PAGES) or request.path.startswith(OPEN):
            return self.get_response(request)
        safe = request.method in SAFE or bool(READONLY_OK.search(request.path))
        try:
            blocked = self.check(request, safe)
        except Exception:
            log.exception('licence check')
            # v1.106.13 fail closed: a change is refused when the licence cannot be checked; reading still works
            blocked = None if safe else _json({'detail': _safe_tr('The licence could not be checked. Please try again in a minute.'), 'licence': 'error'}, 503)
        return blocked or self.get_response(request)

    def check(self, request, safe=False):
        from Translations.i18n import tr
        from .licence import app_allowed, current
        app = app_of(request.path)
        if app and not app_allowed(app):   # v1.106.13 not in the licence: closed for reading too
            return _json({'detail': tr('{0} is not in the ZEO licence of this server.', tr(__import__('ZeoCloud.services', fromlist=['APP_TITLES']).APP_TITLES.get(app, app.title()))), 'licence': 'app'}, 423)
        if safe:
            return None
        st = current()
        if st['read_only']:
            return _json({'detail': tr('Read-only: {0}', st['message']), 'licence': st['status']}, 423)
        return None
