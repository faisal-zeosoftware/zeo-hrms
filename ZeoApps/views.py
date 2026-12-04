"""v1.21.0 – Settings → Apps: which apps the company uses, with the industry each one is set up for."""
from django.db import connection
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from zeo.appkit.engine import CompanyMember

from . import services as S


def _ctx(request):
    try:
        from AccessControl.access import ctx
        return ctx(request)
    except Exception:
        return None


def can_manage(request):
    c = _ctx(request)
    if c is not None and c.admin:
        return True
    u = request.user
    return bool(getattr(u, 'is_superuser', False) or (c is not None and 'manage_apps' in getattr(c, 'codes', set())))


class Base(APIView):
    zeo_access = False   # rights are checked here
    zeo_scope = False
    permission_classes = [CompanyMember]


class AppsView(Base):
    """GET – every app of ZEO: installed, active, industry (and the company industry, which is each app's default)."""

    def get(self, request):
        code, label = S.company_industry()
        lite = request.query_params.get('lite')
        if lite:
            out = {'active': S.active_keys(), 'can_manage': can_manage(request)}
            try:   # v1.55.0: pay frequencies switched on in Payroll controls (menu "Pay calendars" shows only then)
                from PayrollPlus.models import PayrollPlusSettings
                out['pay_cycles'] = PayrollPlusSettings.get().pay_frequencies()
            except Exception:
                out['pay_cycles'] = []
            try:   # v1.75.0 Settings › Features of the kit apps: "feat:inventory.lots" in the menu
                from zeo.appkit.engine import REGISTRY
                from zeo.appkit import features as FT
                out['features'] = {a.slug.replace('zeo-', ''): FT.state(a) for a in REGISTRY.values() if getattr(a, 'features', None) and a.activated()}
                if 'ledger' in out['features']:   # v1.101.2 the menu names Accounting "accounting" (feat:accounting.…) – its items were never hidden
                    out['features']['accounting'] = out['features']['ledger']
                from .hrfeatures import state as _hrstate
                out['features']['hrms'] = _hrstate()
            except Exception:
                out['features'] = {}
            try:   # v1.74.0 ZEO Developer: the menu Settings › Developer shows only when the company switched Developer mode on
                from ZeoDeveloper.models import DeveloperSettings
                out['developer_mode'] = DeveloperSettings.get().developer_mode
            except Exception:
                out['developer_mode'] = False
            try:   # v1.56.1: a login with no rights and no employee record sees only Home and its own profile in the menu
                from AccessControl.access import ctx
                c = ctx(request)
                out['bare_login'] = bool(c is not None and not c.admin and not c.codes and c.emp is None)
            except Exception:
                out['bare_login'] = False
            return Response(out)
        return Response({'apps': S.all_states(), 'company_industry': code, 'company_industry_label': label,
                         'industries': S.company_industries(), 'can_manage': can_manage(request), 'company': connection.schema_name,
                         'core': S.tr_(S.CORE_TEXT), 'depends': S.DEPENDS,   # v1.67.3 (apps)
                         'bundles': __import__('ZeoApps.activation', fromlist=['bundles']).bundles()})   # v1.102.0


class ActivateView(Base):
    """POST {industry} – activate the app (default industry: the company master's)."""

    def post(self, request, key):
        if not can_manage(request):
            return Response({'detail': 'Only a company administrator can activate apps.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            added = S.activate(key, (request.data or {}).get('industry') or None, request.user)
        except S.AppsError as e:
            return Response({'detail': e.message}, status=e.status)
        d = request.data or {}
        from . import activation as AC   # v1.102.0 companion apps, all features, the history from a date
        also, failed = [], []
        for k in [x for x in (d.get('also') or []) if x in S.BY_KEY]:
            if S.is_active(k):
                continue
            try:
                S.activate(k, None, request.user)
                also.append(S.BY_KEY[k][2])
            except S.AppsError as e:
                failed.append(f'{S.BY_KEY[k][2]}: {e.message}')
        feats = AC.features_all(key, request.user) if d.get('features') == 'all' else 0
        hist = None
        if d.get('history_from'):
            from django.utils.dateparse import parse_date
            since = parse_date(str(d['history_from'])[:10])
            if since is None:
                return Response({'detail': 'The history date is YYYY-MM-DD.'}, status=400)
            hist = AC.catch_up(key, since, request.user)
        out = S.state(key)
        out['added'] = dict(added or {}, also=also, also_failed=failed, features_on=feats, history=hist)
        return Response(out)


class ImpactView(Base):
    """v1.102.0 GET what deactivating the app leaves: documents waiting (refused) and open documents (said)"""

    def get(self, request, key):
        if key not in S.BY_KEY:
            return Response({'detail': 'Unknown app.'}, status=404)
        from .activation import impact
        return Response(impact(key))


class HistoryView(Base):
    """v1.102.0 GET ?from=YYYY-MM-DD – what an app activated later would post from that date"""

    def get(self, request, key):
        from django.utils.dateparse import parse_date
        from .activation import history
        since = parse_date(request.query_params.get('from') or '') if request.query_params.get('from') else None
        return Response({'history': history(key, since)})


class NumberingView(Base):
    """v1.67.6 (setup) item 4 – GET the document types of the active apps and the series still missing;
    POST adds the missing series (administrator or the add right of Document numbering). Existing series never change."""

    def _can(self, request, verb):
        c = _ctx(request)
        return bool(c is not None and (c.admin or f'{verb}_documentnumbering' in c.codes))

    def get(self, request):
        from . import numbering as N
        if not self._can(request, 'view'):
            return Response({'detail': S.tr_('You may not see the document numbering.')}, status=status.HTTP_403_FORBIDDEN)
        if request.query_params.get('list'):   # the choices of the form (the active apps only)
            return Response(N.types_json())
        return Response({'types': N.types_json(), 'missing': N.ensure(apply=False)})

    def post(self, request):
        from . import numbering as N
        if not self._can(request, 'add'):
            return Response({'detail': S.tr_('You may not add document numbering.')}, status=status.HTTP_403_FORBIDDEN)
        made = N.ensure(apply=True, user=request.user)
        return Response({'added': made, 'detail': S.tr_('{0} numbering series added.', len(made))})


class YearlyNumberingView(Base):
    """v1.106.13 – Settings › Document numbering › "Restart numbering every financial year" (ZeoApps.yearly).
    GET {on, since, example}; POST {on: true|false} – administrator or the change right of Document numbering."""

    def _can(self, request, verb):
        c = _ctx(request)
        return bool(c is not None and (c.admin or f'{verb}_documentnumbering' in c.codes))

    def get(self, request):
        from . import yearly
        if not self._can(request, 'view'):
            return Response({'detail': S.tr_('You may not see the document numbering.')}, status=status.HTTP_403_FORBIDDEN)
        return Response(yearly.state())

    def post(self, request):
        from . import yearly
        if not self._can(request, 'change'):
            return Response({'detail': S.tr_('You may not change the document numbering.')}, status=status.HTTP_403_FORBIDDEN)
        on = request.data.get('on')
        if not isinstance(on, bool):
            return Response({'detail': S.tr_('Send on: true or false.')}, status=status.HTTP_400_BAD_REQUEST)
        st = yearly.set_on(on, request.user)
        st['detail'] = S.tr_('Numbers now restart every financial year, e.g. {0}.', st['example']) if on else \
            S.tr_('Numbers now run on without restarting each year.')
        return Response(st)


class AppSetupView(Base):
    """v1.67.6 (setup) item 5 – GET the setup wizard of an app; POST {step, status: done|skipped|open} or {allow: true|false}."""

    def get(self, request, key):
        from . import appsetup as A
        if key not in A.APPS_WITH_WIZARD:
            return Response({'detail': S.tr_('This app has no setup wizard (HR and Payroll use the setup guide).')}, status=404)
        out = A.full(key)
        out['can_manage'] = can_manage(request)
        out['title'] = S.tr_(S.BY_KEY[key][2])
        out['home'] = S.BY_KEY[key][6]   # v1.102.0
        out['first_titles'] = [S.tr_(S.BY_KEY[a][2]) for a in out.get('first') or [] if a in S.BY_KEY]
        return Response(out)

    def post(self, request, key):
        from . import appsetup as A
        if key not in A.APPS_WITH_WIZARD:
            return Response({'detail': S.tr_('This app has no setup wizard (HR and Payroll use the setup guide).')}, status=404)
        if not can_manage(request):
            return Response({'detail': S.tr_('Only a company administrator can change the setup of an app.')}, status=status.HTTP_403_FORBIDDEN)
        d = request.data or {}
        try:
            if 'allow' in d:
                out = A.set_allow(key, str(d.get('allow')).lower() in ('1', 'true'), request.user)
            else:
                out = A.mark(key, d.get('step'), d.get('status'), request.user)
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)
        out['can_manage'] = True
        out['title'] = S.tr_(S.BY_KEY[key][2])
        out['home'] = S.BY_KEY[key][6]   # v1.102.0
        out['first_titles'] = [S.tr_(S.BY_KEY[a][2]) for a in out.get('first') or [] if a in S.BY_KEY]
        return Response(out)


class AppWizardView(Base):
    """v1.102.0 GET – the wizards that open when a user enters an app (linked apps first, then the app's own); can_manage: the user can
    do the setup (a company administrator) – others get a notice that the app is being set up."""

    def get(self, request, key):
        from . import appsetup as A
        if key not in S.BY_KEY:
            return Response({'detail': S.tr_('Unknown app.')}, status=404)
        out = A.wizard(key)
        out['can_manage'] = can_manage(request)
        return Response(out)


class SetupOverviewView(Base):
    """v1.102.0 GET – Settings › Setup of the apps: every active app's setup in priority order."""

    def get(self, request):
        from . import appsetup as A
        return Response({'apps': A.overview(), 'can_manage': can_manage(request)})


class DeactivateView(Base):
    def post(self, request, key):
        if not can_manage(request):
            return Response({'detail': 'Only a company administrator can deactivate apps.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            S.deactivate(key, request.user)
        except S.AppsError as e:
            return Response({'detail': e.message}, status=e.status)
        return Response(S.state(key))



class HrFeaturesView(Base):
    """v1.75.1 Settings › Features of HRMS: GET the list; PATCH {key: true|false}; POST {do: all | standard | preset, preset}"""

    def get(self, request):
        from . import hrfeatures as HF
        return Response(HF.listing() | {'can_change': can_manage(request)})

    def patch(self, request):
        from . import hrfeatures as HF
        from zeo.appkit.engine import AppError
        if not can_manage(request):
            return Response({'detail': 'Only an administrator switches HR features on or off.'}, status=403)
        try:
            HF.save({k: v for k, v in dict(request.data).items()}, request.user)
        except AppError as e:
            return Response({'detail': e.message}, status=400)
        return Response(HF.listing() | {'can_change': True})

    def post(self, request):
        from . import hrfeatures as HF
        from zeo.appkit.engine import AppError
        if not can_manage(request):
            return Response({'detail': 'Only an administrator switches HR features on or off.'}, status=403)
        do = str(request.data.get('do') or '')
        if do == 'all':
            vals = {f.key: True for f in HF.FEATURES}
        elif do == 'standard':
            vals = {f.key: bool(HF.used(f)) for f in HF.FEATURES}
        elif do == 'preset' and str(request.data.get('preset') or '') in HF.PRESETS:
            vals = {k: True for k in HF.PRESETS[str(request.data.get('preset'))][1]}
        else:
            return Response({'detail': 'Choose: all, standard or preset.'}, status=400)
        try:
            HF.save(vals, request.user)
        except AppError as e:
            return Response({'detail': e.message}, status=400)
        return Response(HF.listing() | {'can_change': True})
