"""v1.106.17 – ZEO Books support tickets: Help & support (customer) and the Admin console's support controls."""
from django.utils import timezone
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from Translations.i18n import tr

from . import support as SP
from .views import ConsoleBase


def _err(e):
    return Response({'detail': tr(str(e)), 'field': e.field}, status=e.status)


def company_view(fn):
    """The cloud API runs in the shared schema: take the company from ?schema=, check the user belongs to it, run in it."""
    from functools import wraps

    @wraps(fn)
    def inner(self, request, *a, **kw):
        from django_tenants.utils import schema_context
        sch = str(request.GET.get('schema') or '').strip()
        if not sch or sch == 'public':
            return Response({'detail': tr('Choose a company.')}, status=400)
        if not request.user.tenants.filter(schema_name=sch).exists():
            return Response({'detail': tr('You do not have access to this company.')}, status=403)
        try:
            from .lifecycle import is_live
            if not is_live(sch):
                return Response({'detail': tr('This company is not active.')}, status=403)
        except Exception:   # noqa: BLE001
            pass
        with schema_context(sch):
            return fn(self, request, *a, **kw)
    return inner


def _files(request):
    return request.FILES.getlist('files') if hasattr(request, 'FILES') else []


class SupportStatusView(APIView):
    """GET – may this company raise tickets, may this user, and who may (for administrators)."""
    permission_classes = [IsAuthenticated]

    @company_view
    def get(self, request):
        ent = SP.entitlement()
        ent['may_raise'] = bool(ent['allowed'] and SP.may_raise(request.user))
        ent['is_admin'] = SP.is_admin(request.user)
        ent['reason'] = tr(ent['reason']) if ent['reason'] else ''
        try:   # v1.107.2 (QA 11/16) a ZEO Cloud customer company: its administrators decide when Adept support may open it
            from django.db import connection
            from .services import cloud_on, link_of_schema
            ent['cloud'] = bool(cloud_on() and link_of_schema(connection.schema_name))
        except Exception:   # noqa: BLE001
            ent['cloud'] = False
        return Response(ent)


class SupportTicketsView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @company_view
    def get(self, request):
        try:
            return Response({'tickets': SP.run('list', request.user, state=request.GET.get('state') or '')})
        except SP.SupportError as e:
            return _err(e)

    @company_view
    def post(self, request):
        d = request.data
        try:
            t = SP.run('create', request.user, subject=d.get('subject'), description=d.get('description'), priority=d.get('priority') or 'medium',
                       app=d.get('app') or 'general', page=d.get('page') or '', version=d.get('version') or '', files=_files(request))
            return Response(t, status=201)
        except SP.SupportError as e:
            return _err(e)


class SupportTicketView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @company_view
    def get(self, request, pk):
        try:
            return Response(SP.run('detail', request.user, id=pk))
        except SP.SupportError as e:
            return _err(e)

    @company_view
    def post(self, request, pk):   # a reply
        try:
            return Response(SP.run('reply', request.user, id=pk, body=request.data.get('body') or '', files=_files(request)))
        except SP.SupportError as e:
            return _err(e)


class SupportPeopleView(APIView):
    """The company's administrators choose the users who may contact ZEO support (when the console allows only them)."""
    permission_classes = [IsAuthenticated]

    def _guard(self, request):
        if not SP.is_admin(request.user):
            return Response({'detail': tr('Only the company\'s administrators can choose who contacts ZEO support.')}, status=403)
        return None

    @company_view
    def get(self, request):
        bad = self._guard(request)
        if bad:
            return bad
        from django.contrib.auth import get_user_model
        from UserManagement.models import company
        from .models import SupportUser
        schema = SP.current_schema()
        co = company.objects.filter(schema_name=schema).first()
        chosen = set(SupportUser.objects.filter(company=co).values_list('user_id', flat=True)) if co else set()
        U = get_user_model()
        users = U.objects.filter(is_active=True, tenants=co).order_by('username', 'email') if co else U.objects.none()
        out = [{'id': u.pk, 'name': (u.username or u.email), 'email': u.email, 'admin': SP.is_admin(u, schema), 'chosen': u.pk in chosen}
               for u in users[:1000]]
        return Response({'users': out, 'admins_only': SP.conf().support_admins_only})

    @company_view
    def put(self, request):
        bad = self._guard(request)
        if bad:
            return bad
        from UserManagement.models import company
        from .models import SupportUser
        co = company.objects.filter(schema_name=SP.current_schema()).first()
        if co is None:
            return Response({'detail': tr('Not found.')}, status=404)
        ids = {int(x) for x in (request.data.get('users') or []) if str(x).isdigit()}
        from django.contrib.auth import get_user_model
        valid = set(get_user_model().objects.filter(pk__in=ids, tenants=co).values_list('pk', flat=True))
        SupportUser.objects.filter(company=co).exclude(user_id__in=valid).delete()
        for uid in valid:
            SupportUser.objects.get_or_create(company=co, user_id=uid, defaults={'by': request.user})
        return SupportPeopleView.get.__wrapped__(self, request)


class SupportRemoteView(APIView):
    """Adept's server: a signed request from an Enterprise installation (no login – the licence signs it)."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        try:
            out = SP.remote_serve(request.body, request.headers.get('X-ZEO-Time'), request.headers.get('X-ZEO-Sign'))
            return Response(out)
        except SP.SupportError as e:
            return _err(e)


# ------------------------------------------------------------------ console
def settings_part(c):
    return {'support_enabled': c.support_enabled, 'support_schema': c.support_schema, 'support_trial': c.support_trial,
            'support_grace_days': c.support_grace_days, 'support_admins_only': c.support_admins_only,
            'support_email': c.support_email, 'support_phone': c.support_phone}


class SupportAccessView(APIView):
    """v1.107.2 (QA 11/16) Help & support › Support access (company administrators): GET the grants and Adept's visits;
    POST {hours 1–72, reason, read_only} lets Adept support open the company; DELETE ends it now."""
    permission_classes = [IsAuthenticated]

    def _comp(self):
        from django.db import connection
        from UserManagement.models import company
        return company.objects.get(schema_name=connection.schema_name)

    def _out(self, comp):
        from . import supportaccess as SA
        from .models import SupportAccess
        rows = list(SupportAccess.objects.filter(company=comp).select_related('company', 'granted_by', 'ended_by')[:20])
        cur = SA.active(comp.schema_name)
        visits = []
        for a in rows:
            visits += SA.as_json(a)['visits']
        visits.sort(key=lambda v: v['at'], reverse=True)
        return {'active': SA.as_json(cur, visits=False) if cur else None, 'grants': [SA.as_json(a, visits=False) for a in rows],
                'visits': visits[:200], 'max_hours': SA.MAX_HOURS, 'is_admin': SP.is_admin(self.request.user)}

    @company_view
    def get(self, request):
        if not SP.is_admin(request.user):
            return Response({'detail': tr('Only company administrators can see support access.')}, status=403)
        return Response(self._out(self._comp()))

    @company_view
    def post(self, request):
        from . import supportaccess as SA
        if not SP.is_admin(request.user):
            return Response({'detail': tr('Only company administrators can allow support access.')}, status=403)
        d = request.data
        comp = self._comp()
        try:
            SA.grant(comp, request.user, d.get('hours'), d.get('reason') or '', read_only=str(d.get('read_only', True)).lower() not in ('0', 'false', 'no'))
        except ValueError as e:
            return Response({'detail': tr(str(e)), 'field': 'hours'}, status=400)
        return Response(self._out(comp), status=201)

    @company_view
    def delete(self, request):
        from . import supportaccess as SA
        if not SP.is_admin(request.user):
            return Response({'detail': tr('Only company administrators can end support access.')}, status=403)
        comp = self._comp()
        SA.end(comp, request.user)
        return Response(self._out(comp))


class ConsoleSupportOpenView(ConsoleBase):
    """v1.107.2 (QA 11/16) POST – Adept staff open a customer's company under its active support access: ZEO opens as the
    administrator who allowed it (view only unless the customer allowed changes), until the access ends (at most 4 hours per
    sign-in). Written to the company's audit log; every page and change is in the customer's Support access list."""
    def post(self, request, pk):
        from datetime import timedelta
        from . import supportaccess as SA
        from .models import SupportAccess
        from .security_views import _audit
        a = SupportAccess.objects.select_related('company', 'granted_by').filter(pk=pk).first()
        if a is None or a.ended_at or a.until <= timezone.now():
            return Response({'detail': tr('This support access has ended. Ask the customer to allow it again.')}, status=409)
        u = a.granted_by
        if u is None or not u.is_active or not u.tenants.filter(pk=a.company_id).exists():
            return Response({'detail': tr('The administrator who allowed the access is no longer a user of the company. Ask the customer to allow it again.')}, status=409)
        if getattr(request, 'auth', None) is not None and request.auth.get('imp'):
            return Response({'detail': tr('You are already viewing as another user – stop first.')}, status=400)
        left = a.until - timezone.now()
        life = min(left, timedelta(hours=4))
        from .security import tokens
        t = tokens(u, request, 'support', otp=True, impersonator=request.user, read_only=a.read_only, schema=a.company.schema_name, lifetime=life)
        _audit(a.company.schema_name, u, f'Adept support ({request.user.get_full_name() or request.user.email}) opened the company'
               + (' (view only)' if a.read_only else ' (can change data)'), request.user, request)
        SA._event(a.company, f'Adept support opened the company – {request.user.email}', request.user)
        return Response({'access': t['access'], 'refresh': t['refresh'], 'user_id': u.pk, 'username': u.username, 'email': u.email,
                         'name': u.get_full_name() or u.username, 'is_ess': bool(u.is_ess), 'read_only': a.read_only,
                         'expires_in': int(life.total_seconds()), 'schema': a.company.schema_name, 'company_id': a.company_id,
                         'company': a.company.name, 'support': True})


class ConsoleSupportView(ConsoleBase):
    """GET the support settings, the companies that can receive tickets and every customer's support state; PATCH the settings;
    POST {kind, id, support} sets a customer's override."""

    def get(self, request):
        from UserManagement.models import company
        c = SP.conf()
        cos = [{'schema': x.schema_name, 'name': x.name} for x in company.objects.exclude(schema_name='public')
               .exclude(schema_name__startswith='zeo_template').order_by('name', 'pk')[:500]]
        from . import supportaccess as SA   # v1.107.2 the companies whose customers allow Adept in now
        from .models import SupportAccess
        grants = [SA.as_json(a, visits=False) for a in SupportAccess.objects.filter(ended_at__isnull=True, until__gt=timezone.now())
                  .select_related('company', 'granted_by')[:200]]
        return Response({'settings': settings_part(c), 'companies': cos, 'rows': SP.console_rows(), 'access': grants})

    def patch(self, request):
        from UserManagement.models import company
        c = SP.conf()
        d = request.data
        for f in ('support_enabled', 'support_trial', 'support_admins_only'):
            if f in d:
                setattr(c, f, bool(d[f]))
        if 'support_schema' in d:
            sc = str(d.get('support_schema') or '').strip()
            if sc and not company.objects.filter(schema_name=sc).exists():
                return Response({'detail': tr('Choose a company of this server.')}, status=400)
            c.support_schema = sc
        if 'support_grace_days' in d:
            try:
                n = int(d['support_grace_days'])
            except (TypeError, ValueError):
                n = -1
            if not 0 <= n <= 365:
                return Response({'detail': tr('Grace days are 0 to 365.')}, status=400)
            c.support_grace_days = n
        for f, n in (('support_email', 150), ('support_phone', 40)):
            if f in d:
                setattr(c, f, str(d.get(f) or '').strip()[:n])
        if c.support_email and '@' not in c.support_email:
            return Response({'detail': tr('Enter a valid support e-mail.')}, status=400)
        if c.support_enabled and not c.support_schema:
            return Response({'detail': tr('Choose the support company first – the tickets are made in its Projects app.')}, status=400)
        c.updated_by, c.updated_at = request.user, timezone.now()
        c.save()
        return self.get(request)

    def post(self, request):
        from ZeoLicence.models import IssuedLicence
        from .models import Account
        d = request.data
        v = str(d.get('support') or '')
        if v not in ('', 'allow', 'block'):
            return Response({'detail': tr('Follow the plan, Always allow or Block.')}, status=400)
        M = Account if d.get('kind') == 'account' else IssuedLicence
        n = M.objects.filter(pk=d.get('id')).update(support=v)
        if not n:
            return Response({'detail': tr('Not found.')}, status=404)
        return self.get(request)
