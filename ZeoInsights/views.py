"""v1.53.0 – insights API (/insights/api/…): the report builder and the dashboard builder."""
import re
import uuid

from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import builder as B
from . import dashboards as D
from .models import CustomDashboard, CustomReport


def bad(msg, code=400):
    return Response({'detail': msg}, status=code)


class Base(APIView):
    permission_classes = [IsAuthenticated]

    def initial(self, request, *a, **k):
        super().initial(request, *a, **k)
        from AccessControl.access import ctx
        self.c = ctx(request)
        if not self.c.backoffice:
            self.permission_denied(request, message='Reports are for HR and other staff users.')


def _owner(u):
    # v1.62.0 reports: the person's name (employee record), not the login name
    if not u:
        return ''
    try:
        from DashboardManagement.report_present import _people
        name = _people(None).get(u.username)
        if name:
            return name
    except Exception:
        pass
    return (u.get_full_name() if hasattr(u, 'get_full_name') else '') or u.username


def _groups():
    try:
        from django.contrib.auth.models import Group
        from ZeoApps import groupscope   # v1.62.0 isolation: the groups of this company only
        qs = Group.objects.filter(pk__in=groupscope.visible_ids()) if groupscope.schema() else Group.objects.all()
        return sorted(({'id': g.id, 'name': groupscope.label(g)} for g in qs), key=lambda r: r['name'].lower())
    except Exception:
        return []


def _share(obj, d):
    if d.get('shared') in ('me', 'all', 'groups'):
        obj.shared = d['shared']
    if isinstance(d.get('groups'), list):
        obj.groups = [int(g) for g in d['groups'] if str(g).isdigit()]


# ------------------------------------------------------------------ report builder (62)
def report_json(cr, user=None):
    return {'id': cr.pk, 'key': f'c-{cr.pk}', 'name': cr.name, 'description': cr.description, 'section': cr.section, **B.as_dict(cr),
            'shared': cr.shared, 'groups': cr.groups, 'owner': _owner(cr.owner), 'owner_id': cr.owner_id, 'mine': user is not None and cr.owner_id == user.pk,
            'updated_at': cr.updated_at}


class MetaView(Base):
    def get(self, request):
        from DashboardManagement.reports import REPORTS, ReportListView, _allowed
        try:   # v1.105.4 the reports of the report centre (its titles, the apps of the company, its country and organisation fields; the
            # designed statements and the CRM industry reports too) – the designer offered reports the company does not have
            listed = ReportListView().get(request).data.get('reports') or []
            reports = [{'key': r['key'], 'title': r['title'], 'section': r.get('section') or '', 'period': r.get('period')} for r in listed
                       if not str(r['key']).startswith('c-')]
        except Exception:   # noqa: BLE001
            reports = [{'key': k, 'title': v[0], 'section': v[1], 'period': v[4]} for k, v in REPORTS.items() if _allowed(self.c, v[5])]
            try:   # v1.53.1 report names in the user's language
                from Translations.reports import localize_list
                reports = localize_list(reports, request)
            except Exception:
                pass
        reports += [{'key': r['key'], 'title': r['title'], 'section': r['section'], 'period': r['period'], 'custom': True} for r in B.listing(request, self.c)]
        try:
            from . import defaults as _df
            places = _df.places()
        except Exception:   # noqa: BLE001
            places = []
        return Response({'places': places, 'models': B.models_for(self.c), 'reports': sorted(reports, key=lambda r: (r['section'], r['title'])),
                         'groups': _groups(), 'ops': B.OPS, 'periods': [{'key': k, 'label': l} for k, l in D.PERIODS], 'admin': self.c.admin})


class FieldsView(Base):
    def get(self, request):
        key = request.query_params.get('model') or ''
        if B.model_allowed(self.c, key) is None:
            return bad('Choose a record type you may view.', 403)
        return Response(B.fields_for(key, self.c, request))   # v1.107.2 without the fields hidden from this person


class ReportsView(Base):
    def get(self, request):
        rows = [report_json(cr, request.user) for cr in CustomReport.objects.select_related('owner') if B.visible(cr, request.user, self.c)]
        return Response(rows)

    def post(self, request):
        d = request.data
        cr = CustomReport.objects.filter(pk=d.get('id')).first() if d.get('id') else CustomReport(owner=request.user)
        if cr is None or (cr.pk and cr.owner_id != request.user.pk and not self.c.admin):
            return bad('Only the person who made the report (or an administrator) can change it.', 403)
        _, err = B.clean(d, self.c, request)
        if err:
            return bad(err)
        name = (d.get('name') or '').strip()[:120]
        if not name:
            return bad('Give the report a name.')
        cr.name, cr.description, cr.section = name, (d.get('description') or '')[:255], ((d.get('section') or 'My reports').strip() or 'My reports')[:60]
        cr.model = d['model']
        cr.columns = [{'field': x['field'], 'label': (x.get('label') or '')[:80]} for x in d['columns']]
        cr.filters = [{'field': f['field'], 'op': f['op'], 'value': f.get('value', ''), 'value2': f.get('value2', '')} for f in d.get('filters') or []]
        cr.group_by = d.get('group_by') or ''
        cr.aggregates = [{'fn': a['fn'], 'field': a.get('field') or ''} for a in d.get('aggregates') or []]
        cr.sort = d.get('sort') or ''
        try:
            cr.limit = max(int(d.get('limit') or 0), 0)
        except (TypeError, ValueError):
            cr.limit = 0
        cr.date_field = d.get('date_field') or ''
        _share(cr, d)
        cr.save()
        return Response(report_json(cr, request.user), status=201)


class ReportView(Base):
    def delete(self, request, pk):
        cr = CustomReport.objects.filter(pk=pk).first()
        if cr is None or (cr.owner_id != request.user.pk and not self.c.admin):
            return bad('Not found.', 404)
        cr.delete()
        return Response(status=204)


class PreviewView(Base):
    """POST a definition (not saved) → the first 50 rows, as the report centre would show them."""
    def post(self, request):
        d = request.data
        try:
            cols, rows, extra = B.run(d, request, limit=50 if not d.get('group_by') else None)
        except ValueError as e:
            return bad(str(e))
        return Response({'columns': [{'key': k, 'label': l, 'type': t} for k, l, t in cols], 'rows': rows[:50], 'count': len(rows)})


# ------------------------------------------------------------------ dashboard builder (61)
def _suite(cards):
    """v1.62.0 reports: 'hrms' when most cards are HRMS reports, else the app of the cards (assets, hse …)."""
    try:
        from ZeoApps.reports import app_of
    except Exception:
        return ''
    apps = []
    for x in cards:
        k = str(x.get('report') or '')
        if k.startswith('c-'):
            m = CustomReport.objects.filter(pk=k[2:]).values_list('model', flat=True).first() if k[2:].isdigit() else None
            apps.append('hrms' if (m or '').split('.')[0] in ('EmpManagement', 'calendars', 'PayrollManagement', 'OrganisationManager') else (m or '').split('.')[0].lower())
        else:
            apps.append(app_of(k) or 'hrms')
    if not apps:
        return ''
    top = max(sorted(set(apps)), key=apps.count)   # v1.107.2 (QA 12/16) a tie goes to the first app by name (a set's order changed between runs)
    return top


def dash_json(db, user, c=None, full=False):
    out = {'id': db.pk, 'name': db.name, 'description': db.description, 'shared': db.shared, 'groups': db.groups, 'owner': _owner(db.owner),
           'owner_id': db.owner_id, 'can_edit': db.owner_id == user.pk or bool(c and c.admin), 'cards_count': len(db.cards or []), 'updated_at': db.updated_at,
           'suite': _suite(db.cards or []), 'options': db.options or {}}   # v1.62.0 reports: the HRMS report centre opens an HR dashboard first
    try:   # v1.105.4 where this dashboard is the default: for everybody (the company) and for this user
        from .models import DashboardDefault
        from . import defaults as _df
        out['default_for'] = sorted(DashboardDefault.objects.filter(dashboard_id=db.pk).values_list('key', flat=True))
        out['my_default_for'] = sorted(k for k, v in _df.my_defaults(user).items() if v == db.pk)
    except Exception:   # noqa: BLE001
        out['default_for'], out['my_default_for'] = [], []
    if full:
        out['cards'] = db.cards or []
        if c is not None:   # v1.73.6: the cards this person may run – the others are hidden (kept when the owner saves)
            out['cards'] = [dict(x, allowed=may_run(c, x.get('report'))) for x in out['cards']]
    return out


def may_run(c, key):
    """v1.73.6: may the person (AccessControl ctx) run the report of a card? Report-builder reports (c-<id>) check themselves."""
    key = str(key or '')
    if key.startswith(('c-', 'gl-fr-', 'crmx-')):   # v1.105.4 the designed statements and the CRM industry reports check themselves when run
        return True
    from DashboardManagement.reports import REPORTS, _allowed
    spec = REPORTS.get(key)
    if not spec or key in _hidden_reports():   # v1.105.4 a report of an app the company does not have (or not of its country): no card
        return False
    return _allowed(c, spec[5])


def _hidden_reports():
    """v1.105.4 the reports the report centre hides in this company (apps not active, country, organisation fields)"""
    try:
        from DashboardManagement.reports import _apps_hidden, _country_hidden, _org_hidden
        return set(_org_hidden()) | set(_country_hidden()) | set(_apps_hidden())
    except Exception:   # noqa: BLE001
        return set()


def usable(db, user, c):
    """v1.73.6: a dashboard is listed when the person owns it or may run at least one of its cards."""
    return db.owner_id == user.pk or bool(c and c.admin) or not db.cards or any(may_run(c, x.get('report')) for x in db.cards or [])


def clean_card(x):
    from DashboardManagement.reports import REPORTS
    if not isinstance(x, dict) or REPORTS.get(x.get('report') or '') is None:
        raise ValueError('Choose the report of the card.')
    view = x.get('view') if x.get('view') in D.VIEWS else 'number'
    return {'id': str(x.get('id') or uuid.uuid4().hex[:8])[:12], 'title': (x.get('title') or '')[:80], 'report': x['report'],
            'period': x.get('period') if x.get('period') in dict(D.PERIODS) else 'report', 'view': view,
            'value': x.get('value') if str(x.get('value') or '').startswith(('count', 'sum:')) else 'count', 'group': (x.get('group') or '')[:80],
            'size': x.get('size') if x.get('size') in D.SIZES else ('w' if view in ('bar', 'line', 'table', 'column', 'area', 'progress') else 's'),
            'limit': min(max(int(x.get('limit') or 8), 1), 50), 'columns': [str(k)[:80] for k in (x.get('columns') or [])][:8],
            'color': x.get('color') if x.get('color') in D.PALETTE else '',   # v1.73.4
            'icon': x.get('icon') if re.fullmatch(r'[a-z0-9_]{2,40}', str(x.get('icon') or '')) else ''}


class DashboardsView(Base):
    def get(self, request):
        if self.c.admin:   # v1.73.6: the company's default dashboards (once, for the active apps)
            try:
                from . import defaults
                defaults.ensure(request.user)
            except Exception:   # noqa: BLE001 – never block the list
                import logging
                logging.getLogger(__name__).exception('default dashboards')
        return Response([dash_json(db, request.user, self.c) for db in CustomDashboard.objects.select_related('owner')
                         if B.visible(db, request.user, self.c) and usable(db, request.user, self.c)])

    def post(self, request):
        d = request.data
        db = CustomDashboard.objects.filter(pk=d.get('id')).first() if d.get('id') else CustomDashboard(owner=request.user)
        if db is None or (db.pk and db.owner_id != request.user.pk and not self.c.admin):
            return bad('Only the person who made the dashboard (or an administrator) can change it.', 403)
        name = (d.get('name') or db.name or '').strip()[:120]
        if not name:
            return bad('Give the dashboard a name.')
        db.name, db.description = name, str((d.get('description') if 'description' in d else db.description) or '')[:255]
        if isinstance(d.get('options'), dict):   # v1.73.5: theme and the default date filter
            o = d['options']
            f = o.get('filter') if isinstance(o.get('filter'), dict) else {}
            db.options = {'theme': o.get('theme') if o.get('theme') in D.THEMES else 'aurora',
                          'filter': {'preset': str(f.get('preset') or '')[:20], 'from': str(f.get('from') or '')[:10], 'to': str(f.get('to') or '')[:10]}}
        if isinstance(d.get('cards'), list):
            try:
                db.cards = [clean_card(x) for x in d['cards']][:40]
            except (ValueError, TypeError) as e:
                return bad(str(e))
        _share(db, d)
        db.save()
        return Response(dash_json(db, request.user, self.c, full=True), status=201)


class DashboardView(Base):
    def _get(self, request, pk):
        db = CustomDashboard.objects.select_related('owner').filter(pk=pk).first()
        if db is None or not B.visible(db, request.user, self.c):
            return None
        return db

    def get(self, request, pk):
        db = self._get(request, pk)
        if db is None:
            return bad('Not found.', 404)
        return Response(dash_json(db, request.user, self.c, full=True))

    def delete(self, request, pk):
        db = self._get(request, pk)
        if db is None or (db.owner_id != request.user.pk and not self.c.admin):
            return bad('Not found.', 404)
        db.delete()
        return Response(status=204)


class AddCardView(Base):
    """POST {card} – add a card (from a report: "Add to a dashboard")."""
    def post(self, request, pk):
        db = CustomDashboard.objects.filter(pk=pk).first()
        if db is None or (db.owner_id != request.user.pk and not self.c.admin):
            return bad('Choose one of your dashboards.', 404)
        try:
            card = clean_card(request.data.get('card') or request.data)
        except (ValueError, TypeError) as e:
            return bad(str(e))
        db.cards = (db.cards or []) + [card]
        db.save(update_fields=['cards', 'updated_at'])
        return Response(dash_json(db, request.user, self.c, full=True), status=201)


class CardView(Base):
    """GET the figures of one card, run as the person looking at the dashboard."""
    def get(self, request, pk, cid):
        db = CustomDashboard.objects.filter(pk=pk).first()
        if db is None or not B.visible(db, request.user, self.c):
            return bad('Not found.', 404)
        card = next((x for x in db.cards or [] if str(x.get('id')) == str(cid)), None)
        if card is None:
            return bad('Not found.', 404)
        return Response(D.card_data(request, card, _rng(request)))


def _rng(request):
    """v1.73.5: ?from=YYYY-MM-DD&to=YYYY-MM-DD – the dashboard's date filter."""
    from datetime import date
    try:
        a, b = date.fromisoformat(request.GET.get('from', '')[:10]), date.fromisoformat(request.GET.get('to', '')[:10])
    except ValueError:
        return None
    return (a, b) if a <= b and (b - a).days <= 3700 else None


class CardRowsView(Base):
    """v1.73.5 drill-down: GET …/cards/<cid>/rows/?label=<bar, slice or row label | *>&from=&to= – the rows behind it."""
    def get(self, request, pk, cid):
        db = CustomDashboard.objects.filter(pk=pk).first()
        if db is None or not B.visible(db, request.user, self.c):
            return bad('Not found.', 404)
        card = next((x for x in db.cards or [] if str(x.get('id')) == str(cid)), None)
        if card is None:
            return bad('Not found.', 404)
        return Response(D.card_data(request, card, _rng(request), drill=request.GET.get('label') or '*'))


class CardPreviewView(Base):
    def post(self, request):
        try:
            card = clean_card(request.data)
        except (ValueError, TypeError) as e:
            return bad(str(e))
        return Response(D.card_data(request, card))


class AppDashboardView(Base):
    """v1.73.6: GET /insights/api/dashboards/for-app/<app>/ – the default dashboard of an app (for "View dashboard" on its home)."""
    def get(self, request, app):
        from . import defaults
        db = defaults.for_app(app, request.user)
        if db is None and self.c.admin:   # v1.105.4 the dashboards of the apps added since (made once, as on Reports › Dashboards)
            try:
                defaults.ensure(request.user)
                db = defaults.for_app(app, request.user)
            except Exception:   # noqa: BLE001
                db = None
        if db is None or not B.visible(db, request.user, self.c) or not usable(db, request.user, self.c):
            return Response({'id': None})
        return Response({'id': db.pk, 'name': db.name})


class DashboardDefaultView(Base):
    """v1.105.4 POST /insights/api/dashboards/<pk>/default/ {place, scope: me | company} – this dashboard opens first there: for me, or for
    everybody (an administrator; the dashboard must be shared). DELETE (same body or ?place=&scope=) – back to the standard one."""
    def _args(self, request):
        d = request.data if request.method == 'POST' else (request.data or request.query_params)
        from . import defaults
        place = defaults.place_key(d.get('place') or '')
        scope = 'company' if d.get('scope') == 'company' else 'me'
        return place, scope, {x['key'] for x in defaults.places()}

    def post(self, request, pk):
        from . import defaults
        from .models import DashboardDefault
        db = CustomDashboard.objects.filter(pk=pk).first()
        if db is None or not B.visible(db, request.user, self.c):
            return bad('Not found.', 404)
        place, scope, ok = self._args(request)
        if place not in ok:
            return bad('Choose where the dashboard opens first.')
        if scope == 'company':
            if not self.c.admin:
                return bad('Only an administrator makes a dashboard the default for everybody.', 403)
            if db.shared == 'me':
                return bad('Share the dashboard first (Customize › Who sees it) – a default for everybody must be seen by them.')
            DashboardDefault.objects.update_or_create(key=place, defaults={'dashboard_id': db.pk})
        else:
            defaults.set_my_default(request.user, place, db.pk)
        return Response(dash_json(db, request.user, self.c, full=True))

    def delete(self, request, pk):
        from . import defaults
        from .models import DashboardDefault
        db = CustomDashboard.objects.filter(pk=pk).first()
        if db is None:
            return bad('Not found.', 404)
        place, scope, ok = self._args(request)
        if scope == 'company':
            if not self.c.admin:
                return bad('Only an administrator changes the default for everybody.', 403)
            DashboardDefault.objects.filter(key=place, dashboard_id=db.pk).update(dashboard_id=None)
        elif defaults.my_defaults(request.user).get(place) == db.pk:
            defaults.set_my_default(request.user, place, None)
        return Response(dash_json(db, request.user, self.c, full=True))
