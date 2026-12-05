"""v1.23.0 – ZEO Cloud checks on every company request (only when settings.ZEO_CLOUD is on):

* the signed-in user must be a user of the company (Adept platform administrators excepted);
* the account's status: cancelled → closed; suspended (or trial / grace period over) → read-only;
* an app whose licence ended (or is not in the plan) is read-only in the company;
* v1.26.0: a company in an extra own database whose trial / subscription ended is read-only.
Companies that are not linked to a cloud account are not touched.
v1.106.13 (QA 16/16 licensing): every app is checked (Inventory, Accounting, Sales, Purchase, Manufacturing, POS, Garage, Job Costing and
Documents were missing – one list with the Enterprise check); an app that is not in the plan cannot be opened (reading refused too),
an app whose licence ended stays readable (view, export, print); the checks fail closed – if they cannot run, the request is refused.
"""
import json
import logging
import re

from django.db import connection
from django.http import HttpResponse

log = logging.getLogger(__name__)
OPEN = ('/users/', '/core/', '/cloud/', '/language/', '/admin', '/static', '/media', '/zeo-apps/', '/mobile/', '/group/', '/licence/',
        '/recruitment/api/careers/')   # v1.57.0 public careers page: a visitor signed in to another company is not refused
SAFE = ('GET', 'HEAD', 'OPTIONS')
# v1.106.15 fix (QA 15 retest): the opens, clicks and unsubscribe links of marketing e-mails – a recipient can always unsubscribe,
# whatever the company's licence (also by the one-click POST of the List-Unsubscribe header)
PUBLIC_APP_PAGES = ('/zeo-crm/api/m/',)
READONLY_OK = re.compile(r'notif|/language/api/me|assistant|/export|/report|/views/api', re.I)
from ZeoLicence.middleware import app_of   # noqa: E402  v1.106.13 one list of app URLs (APP_PREFIX)


def _json(data, status):
    return HttpResponse(json.dumps(data), status=status, content_type='application/json')


def _user(request):
    try:
        from rest_framework_simplejwt.authentication import JWTAuthentication
        r = JWTAuthentication().authenticate(request)
        return r[0] if r else None
    except Exception:
        return None



def _safe_tr(text):
    """v1.106.16 the message in the user's language when it can be read; the English text when the database or cache is down"""
    try:
        from Translations.i18n import tr
        return tr(text)
    except Exception:   # noqa: BLE001
        return text

class CloudMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .services import cloud_on
        try:
            on = cloud_on()
        except Exception:
            log.exception('cloud check: cloud_on')
            return _json({'detail': _safe_tr('The subscription could not be checked. Please try again in a minute.'), 'cloud': 'error'}, 503)
        dms = request.path.startswith('/zeo-apps/dms/')   # v1.106.13 Documents is a licensed app under the open /zeo-apps/
        if not on or request.method == 'OPTIONS' or request.path.startswith(PUBLIC_APP_PAGES) or (request.path.startswith(OPEN) and not dms):
            return self.get_response(request)
        schema = getattr(connection, 'schema_name', 'public')
        if not schema or schema == 'public':
            return self.get_response(request)
        try:
            blocked = self.check(request, schema)
        except Exception:
            log.exception('cloud check')
            # v1.106.13 fail closed: who may use the company and the subscription could not be checked
            blocked = _json({'detail': _safe_tr('The subscription could not be checked. Please try again in a minute.'), 'cloud': 'error'}, 503)
        return blocked or self.get_response(request)

    def check(self, request, schema):
        from .services import app_licence_state, is_platform_admin, link_of_schema, status_of, tr
        user = _user(request)
        if user is not None and not is_platform_admin(user) and not user.tenants.filter(schema_name=schema).exists():
            return _json({'detail': tr('You do not have access to this company.'), 'cloud': 'access'}, 403)
        link = link_of_schema(schema)
        if link is None:
            return None
        acc = link.account
        if link.moving:
            return _json({'detail': tr('{0} is being moved. This takes a few minutes; nothing is lost. Please try again shortly.', link.company.name), 'cloud': 'moving'}, 503)
        st = status_of(acc)
        if st['blocked']:
            return _json({'detail': tr('This subscription is cancelled.'), 'cloud': 'cancelled'}, 403)
        unsafe = request.method not in SAFE and not READONLY_OK.search(request.path)
        if st['read_only'] and unsafe:
            return _json({'detail': tr('Read-only: the subscription is suspended. You can view, export and print; adding or changing records is off until the invoice is paid.'), 'cloud': 'readonly'}, 423)
        if unsafe:   # v1.105.6: a test copy (a copy of a licensed company) is read-only after its 14 days
            from .approvals import test_copy
            tc = test_copy(schema)
            if tc is not None and tc['expired']:
                return _json({'detail': tr('Read-only: this test copy ended on {0}. You can view, export and print. Make a new copy to test again.',
                                           tc['until'].strftime('%d/%m/%Y')), 'cloud': 'readonly'}, 423)
        if unsafe and link.db_alias:   # v1.26.0: an extra database whose 14-day trial or subscription ended is read-only
            from .services import db_status_of_key
            dst = db_status_of_key(link.db_alias)
            if dst and dst.get('read_only'):
                return _json({'detail': tr('Read-only: the trial or subscription of the database {0} ended. You can view, export and print; adding or changing records is off until it is paid.', dst.get('label', '')), 'cloud': 'readonly'}, 423)
        app = app_of(request.path)
        if app:
            s = app_licence_state(acc, app)
            from .services import APP_TITLES
            if s == 'none':   # v1.106.13 not in the plan: cannot be opened (reading refused too)
                return _json({'detail': tr('{0} is not in your plan.', tr(APP_TITLES.get(app, app))), 'cloud': 'app'}, 423)
            if s == 'expired' and unsafe:   # licence ended: read-only, the company keeps access to its data
                return _json({'detail': tr('{0} is read-only: its licence ended.', tr(APP_TITLES.get(app, app))), 'cloud': 'app'}, 423)
        return None
