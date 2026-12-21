"""v1.73.15 – demo data API (Create company › "Do you want demo data?", Choose a company › Demo data).

GET    /users/api/demo-data/            the choices (levels, industries, countries, minutes of each choice), the demo companies, the job
POST   /users/api/demo-data/            {"level": "simple"|"heavy", "scope": "all"|"one", "industry": "CON", "country": "AE"} → 202 {job}
POST   /users/api/demo-data/refresh/    {"level": optional} – the demo companies again with fresh dates → 202 {job}
DELETE /users/api/demo-data/            delete every demo company (only companies marked as demo)
GET    /users/api/demo-data/job/[<id>/] progress of the (last) job

Who may: the users who may create companies (system administrators and company administrators) make one demo company of one industry;
v1.106.9 the actions over every demo company of the server – all 14 at once, Refresh, Remove – are for system administrators only (a company
administrator could delete or remake the demo companies other companies' users were working in).
"""
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from Translations.i18n import tr

from . import demo_jobs as J
from .demo_data import COUNTRIES, INDUSTRIES, LEVELS, PLAN, estimate


def may_make(request):
    """System administrators and company administrators (the users who create companies); never a self-service user."""
    user = request.user
    if not getattr(user, 'is_authenticated', False) or getattr(user, 'is_ess', False):
        return False
    if getattr(user, 'is_superuser', False) or getattr(user, 'is_staff', False):
        return True
    try:
        from AccessControl.access import ctx
        return bool(ctx(request).admin)
    except Exception:   # noqa: BLE001
        return False


def is_system_admin(request):
    """v1.106.9 a system administrator (the actions over every demo company of the server)"""
    user = request.user
    return bool(getattr(user, 'is_authenticated', False) and not getattr(user, 'is_ess', False)
                and (getattr(user, 'is_superuser', False) or getattr(user, 'is_staff', False)))


SERVER_ONLY = 'Only a system administrator can make all the demo companies, refresh them or remove them – they are shared by every company of the server.'


def _demo_choices():
    from .demo_subs import choices as c
    return c()


def choices():
    levels = [{'key': k, 'title': tr(v['title']), 'text': tr(v['text']), 'months': v['months'],
               'minutes': {'all': estimate(k, 'all'), 'one': estimate(k, 'one')}} for k, v in LEVELS.items()]
    return {
        'levels': levels,
        'scopes': [{'key': 'all', 'title': tr('All industries'), 'text': tr('14 demo companies in the 7 countries')},
                   {'key': 'one', 'title': tr('One industry'), 'text': tr('One demo company of the industry you choose')}],
        'apps': _app_choices(),   # v1.105.0 "Only these apps"
        # v1.105.4 each industry, then its types of business ("CON:mep" – Construction – MEP and specialist trades)
        'industries': [{'key': k, 'title': ' – '.join(tr(x) for x in t.split(' – ')), 'apps': INDUSTRIES[k.split(':')[0]]['apps'],
                        **({'sub': k.split(':', 1)[1]} if ':' in k else {})} for k, t in _demo_choices()],
        'countries': [{'key': k, 'title': tr(v['country'])} for k, v in COUNTRIES.items()],
        'plan': [{'key': p[0], 'name': p[3], 'country': COUNTRIES[p[1]]['country'], 'industry': INDUSTRIES[p[2]]['title']} for p in PLAN],
    }


def _app_choices():
    """v1.105.0 the apps the demo data can be limited to (key, title, what each needs)."""
    from ZeoApps.services import APPS, requires
    return [{'key': a[0], 'title': tr(a[2]), 'needs': requires(a[0])} for a in APPS]


def start_from(data, user):
    """Start the job from a form / API body. → (job, None) or (None, error)."""
    level = str(data.get('level') or data.get('demo') or data.get('demo_level') or '').strip().lower()
    if level in ('', 'none', 'no', 'false', '0'):
        return None, None
    if level not in LEVELS:
        return None, tr('Choose Simple demo or Full demo.')
    scope = str(data.get('scope') or data.get('demo_scope') or 'all').strip().lower()
    industry = str(data.get('industry') or data.get('demo_industry') or '').strip().upper()
    # demo_country on Create company (its "country" field is the company's own country); "country" (a code) on this API
    raw_c = str(data.get('country') or '').strip()
    if not data.get('demo_country') and len(raw_c) == 2 and raw_c.isalpha() and raw_c.upper() not in COUNTRIES:
        return None, tr('Choose the country of the demo data.')   # v1.73.18 (merge test): an unknown country code made an AE company
    country = str(data.get('demo_country') or (data.get('country') if str(data.get('country') or '').upper() in COUNTRIES else '') or 'AE').strip().upper()
    sub = str(data.get('demo_sub') or data.get('sub') or '').strip()
    if ':' in industry:   # v1.105.4 a type of business: "CON:MEP" (the list sends industry:type)
        industry, _, sub = industry.partition(':')
    if scope == 'one' and industry not in INDUSTRIES:
        return None, tr('Choose the industry of the demo data.')
    if scope == 'one' and sub:
        from .demo_subs import resolve, data as sub_data
        ri, rs = resolve(industry, sub)
        if rs and not sub_data(ri, rs):
            return None, tr('Choose the industry of the demo data.')
    if scope == 'one' and country not in COUNTRIES:
        return None, tr('Choose the country of the demo data.')
    if J.running():
        # v1.107.10 (QA 13) one demo job at a time: a second request (Create company with demo data while one is being made) was given the
        # running job – the screen said the demo was being made while the one asked for never was. Now it is said, and nothing is started.
        _r = J.running() or {}
        _n = ', '.join(c.get('name') or '' for c in (_r.get('companies') or [])[:2]) or tr('another demo')
        return None, tr('{0} is being made now – one demo at a time. Make this one from Choose a company › Demo data when it is ready.', _n)
    period = None   # v1.101.0 a fixed period of full months: period_from / period_to as YYYY-MM (e.g. 2025-10 and 2026-03)
    pf, pt = str(data.get('period_from') or '').strip(), str(data.get('period_to') or '').strip()
    if pf or pt:
        from .demo_data import months_between
        try:
            months_between(pf, pt)
        except (ValueError, TypeError):
            return None, tr('Give the first and the last month of the demo data (YYYY-MM), at most 24 months.')
        period = (pf, pt)
    # v1.105.0 demo data of the chosen apps only: demo_apps (a list, or keys separated by commas); empty = every app
    # (never "apps": on Create company those are the apps of the new company itself)
    raw = data.getlist('demo_apps') if hasattr(data, 'getlist') and len(data.getlist('demo_apps')) > 1 else data.get('demo_apps')
    keys = [str(x).strip().lower() for x in (raw if isinstance(raw, (list, tuple)) else str(raw or '').split(',')) if str(x).strip()]
    only = J.only_apps(keys) if keys else None
    if keys and not only:
        return None, tr('Choose at least one app for the demo data.')
    return J.start(level, user, scope='one' if scope == 'one' else 'all', industry=industry, country=country, period=period, only=only,
                   sub=sub if scope == 'one' else ''), None   # v1.105.4 the type of business


class _Base(APIView):
    permission_classes = [IsAuthenticated]

    def refuse(self, request):
        if not may_make(request):
            return Response({'detail': tr('Only administrators can make or remove demo data.')}, status=403)
        return None


class DemoView(_Base):
    def get(self, request):
        if not may_make(request):   # v1.107.2 (QA): a question, not an error – the company picker logged a 403 for every company administrator
            return Response({'allowed': False})
        return Response(dict(choices(), companies=J.demo_companies(), job=J.status(), server_admin=is_system_admin(request)))   # v1.106.9 the screen offers All / Refresh / Remove to system administrators only

    def post(self, request):
        r = self.refuse(request)
        if r:
            return r
        scope = str((request.data or {}).get('scope') or (request.data or {}).get('demo_scope') or 'all').strip().lower()
        if scope != 'one' and not is_system_admin(request):
            return Response({'detail': tr(SERVER_ONLY)}, status=403)
        job, err = start_from(request.data, request.user)
        if err:
            return Response({'detail': err}, status=400)
        if not job:
            return Response({'detail': tr('Choose Simple demo or Full demo.')}, status=400)
        return Response({'job': job, 'status': J.status(job)}, status=202)

    def delete(self, request):
        r = self.refuse(request)
        if r:
            return r
        if not is_system_admin(request):
            return Response({'detail': tr(SERVER_ONLY)}, status=403)
        try:
            gone = J.remove(request.user)
        except ValueError as e:
            return Response({'detail': tr(str(e))}, status=409)
        return Response({'removed': gone})


class DemoRefreshView(_Base):
    def post(self, request):
        r = self.refuse(request)
        if r:
            return r
        if not is_system_admin(request):
            return Response({'detail': tr(SERVER_ONLY)}, status=403)
        try:
            job = J.refresh(request.user, (request.data or {}).get('level'))
        except ValueError as e:
            return Response({'detail': tr(str(e))}, status=400)
        return Response({'job': job, 'status': J.status(job)}, status=202)


class DemoJobView(_Base):
    def get(self, request, job=None):
        st = J.status(job)
        if not st:
            return Response({'detail': tr('No demo data job.')}, status=404)
        return Response(st)
