# v1.67.9 (screens) item 19: dates shown dd/mm/yyyy (date-times dd/mm/yyyy HH:MM)
"""v1.52.0 – ZEO administration API (/zeo-admin/api/…)."""
import json
import re   # v1.107.2
from datetime import date, timedelta   # v1.62.11 (item 95) timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import Q   # v1.62.11 (item 95)
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import models as M
from Translations.i18n import tr   # v1.62.11 (item 95)

U = get_user_model()


def bad(msg, code=400):
    return Response({'detail': msg}, status=code)


class Base(APIView):
    permission_classes = [IsAuthenticated]

    def initial(self, request, *a, **k):
        super().initial(request, *a, **k)
        from AccessControl.access import ctx
        self.c = ctx(request)

    @property
    def admin(self):
        return bool(self.c and self.c.admin)

    def need_admin(self):
        if not self.admin:
            raise PermissionError('Company administrators only.')

    def handle_exception(self, exc):
        if isinstance(exc, PermissionError):
            return bad(str(exc), 403)
        return super().handle_exception(exc)


def company_users():
    schema = getattr(connection, 'schema_name', '')
    return U.objects.filter(tenants__schema_name=schema, is_active=True).distinct()


def uname(u):
    return (u.get_full_name() or u.username or u.email) if u else ''


# ------------------------------------------------------------------ scheduled reports (22)
class SchedulesView(Base):
    def get(self, request):
        from DashboardManagement.reports import REPORTS, _allowed
        from .schedules import json_row
        qs = M.ReportSchedule.objects.select_related('owner')
        if not self.admin:
            qs = qs.filter(owner=request.user)
        reports = [{'key': k, 'title': v[0], 'section': v[1], 'period': v[4] is not None} for k, v in REPORTS.items() if _allowed(self.c, v[5])]
        try:   # v1.53.1 report names in the user's language
            from Translations.reports import localize_list
            reports = localize_list(reports, request)
        except Exception:
            pass
        rows = [json_row(s) for s in qs]
        names = {r['key']: r['title'] for r in reports}
        for r in rows:
            r['report_title'] = names.get(r['report'], r['report_title'])
        return Response({'rows': rows, 'reports': sorted(reports, key=lambda r: (r['section'], r['title'])),
                         'can_any_address': self.admin, 'my_email': request.user.email})

    def post(self, request):
        from DashboardManagement.reports import REPORTS, _allowed
        from .schedules import check, json_row, next_run
        d = request.data
        s = M.ReportSchedule.objects.filter(pk=d.get('id')).first() if d.get('id') else M.ReportSchedule(owner=request.user)
        if s is None or (s.pk and s.owner_id != request.user.pk and not self.admin):
            return bad('Not found.', 404)
        spec = REPORTS.get(d.get('report') or s.report)
        if spec is None or not _allowed(self.c, spec[5]):
            return bad('Choose a report you may run.')
        s.name = (d.get('name') or spec[0])[:120]
        s.report = d.get('report') or s.report
        s.params = d.get('params') if isinstance(d.get('params'), dict) else (s.params or {})
        for f, choices in (('period', M.ReportSchedule.PERIODS), ('frequency', M.ReportSchedule.FREQ), ('fmt', M.ReportSchedule.FORMATS)):
            if d.get(f) in dict(choices):
                setattr(s, f, d[f])
        try:
            s.weekday = min(max(int(d.get('weekday', s.weekday) or 0), 0), 6)
            s.day = min(max(int(d.get('day', s.day) or 1), 1), 31)
            s.hour = min(max(int(d.get('hour', s.hour) or 0), 0), 23)
        except (TypeError, ValueError):
            return bad('Give the day and the hour as numbers.')
        rec = d.get('recipients', s.recipients)
        if isinstance(rec, str):
            rec = [x.strip() for x in rec.replace(';', ',').split(',') if x.strip()]
        s.recipients = list(dict.fromkeys(rec or []))
        if not self.admin and any(r.lower() != (request.user.email or '').lower() for r in s.recipients):
            return bad('You can schedule a report to your own e-mail; an administrator can add other addresses.', 403)
        if 'active' in d:
            s.active = str(d['active']).lower() in ('1', 'true')
        p = check(s)
        if p:
            return bad(p)
        s.next_run = next_run(s)
        s.save()
        return Response(json_row(s), status=201)


class ScheduleView(Base):
    def _get(self, request, pk):
        s = M.ReportSchedule.objects.select_related('owner').filter(pk=pk).first()
        if s is None or (s.owner_id != request.user.pk and not self.admin):
            raise PermissionError('Not found.')
        return s

    def delete(self, request, pk):
        self._get(request, pk).delete()
        return Response(status=204)

    def post(self, request, pk, action=None):
        from .schedules import json_row, send
        s = self._get(request, pk)
        if action == 'send':
            st = send(s)
            return Response({**json_row(s), 'result': st}, status=200 if not st.startswith('failed') else 400)
        return bad('Unknown action.')


# ------------------------------------------------------------------ API keys and webhooks (23)
def key_json(k):
    return {'id': k.pk, 'name': k.name, 'prefix': f'zeo_{k.prefix}_…', 'user': uname(k.user), 'user_id': k.user_id, 'read_only': k.read_only,
            'allowed_ips': k.allowed_ips, 'expires_at': k.expires_at, 'active': k.active, 'last_used': k.last_used, 'last_ip': k.last_ip,
            'uses': k.uses, 'created_at': k.created_at, 'created_by': uname(k.created_by), 'scopes': k.scopes or [], 'v1_only': k.v1_only}


def _scopes(d, read_only):
    """v1.61.0 (scopes, problem) from the request."""
    from .api_v1 import SCOPE_KEYS
    raw = d.get('scopes') or []
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(',') if x.strip()]
    bad_ = [x for x in raw if x not in SCOPE_KEYS]
    if bad_:
        return None, 'Unknown scope: ' + ', '.join(bad_)
    if read_only and any(x.endswith(':write') for x in raw):
        return None, 'A read-only key cannot have a write scope – untick "read only" or remove the write scope.'
    return sorted(set(raw), key=SCOPE_KEYS.index), None


def _today_v1_106_13():
    from zeo.tz import today
    return today()


class ApiKeysView(Base):
    def get(self, request):
        self.need_admin()
        return Response({'rows': [key_json(k) for k in M.ApiKey.objects.select_related('user', 'created_by')],
                         'users': [{'id': u.pk, 'name': uname(u), 'email': u.email} for u in company_users().order_by('email', 'pk')[:1000]],
                         'schema': getattr(connection, 'schema_name', ''),
                         'scopes': [{'scope': s, 'meaning': m} for s, m in __import__('ZeoAdmin.api_v1', fromlist=['scopes_on']).scopes_on()]})   # v1.67.19 (apps)

    def post(self, request):
        from .apikeys import hash_key, make_key
        self.need_admin()
        d = request.data
        name = (d.get('name') or '').strip()[:120]
        u = company_users().filter(pk=d.get('user_id')).first()
        if not name or u is None:
            return bad('Give the key a name and choose the user it acts as.')
        if u.is_superuser and not request.user.is_superuser:
            return bad('A key cannot act as the platform administrator.', 403)
        if getattr(u, 'is_ess', False):   # v1.106.13 (QA 7/16) such a key was made, then refused at every call
            return bad('An API key acts as a staff user – choose a user who is not a self-service employee.')
        from .apikeys import parse_ips
        ips, wrong = parse_ips(d.get('allowed_ips'))
        if wrong:   # v1.106.13 any text was kept ("not-an-ip", "300.1.1.1") and the key then worked from nowhere
            return bad(f'Not an IP address or network: {", ".join(wrong[:5])}. Write e.g. 94.200.1.5 or 10.0.0.0/24, one per line or separated by commas.')
        exp = parse_date(str(d.get('expires_at') or '')) or None
        if exp is not None and exp < _today_v1_106_13():
            return bad('The expiry date is in the past – the key would not work. Choose a later date or leave it empty.')
        ro = str(d.get('read_only', True)).lower() not in ('0', 'false')
        scopes, prob = _scopes(d, ro)
        if prob:
            return bad(prob)
        prefix, raw = make_key()
        k = M.ApiKey.objects.create(name=name, prefix=prefix, key_hash=hash_key(raw), user=u, read_only=ro,
                                    allowed_ips=ips, expires_at=exp, created_by=request.user,
                                    scopes=scopes, v1_only=str(d.get('v1_only', False)).lower() in ('1', 'true'))
        return Response({**key_json(k), 'key': raw, 'note': 'Copy the key now – it is not shown again.'}, status=201)


class ApiKeyView(Base):
    def patch(self, request, pk):
        self.need_admin()
        k = M.ApiKey.objects.filter(pk=pk).first()
        if k is None:
            return bad('Not found.', 404)
        if 'active' in request.data:
            k.active = str(request.data['active']).lower() in ('1', 'true')
        if 'read_only' in request.data:
            k.read_only = str(request.data['read_only']).lower() in ('1', 'true')
        if 'v1_only' in request.data:   # v1.61.0
            k.v1_only = str(request.data['v1_only']).lower() in ('1', 'true')
        if 'scopes' in request.data or 'read_only' in request.data:
            sc, prob = _scopes({'scopes': request.data.get('scopes', k.scopes)}, k.read_only)
            if prob:
                return bad(prob)
            k.scopes = sc
        k.save()
        return Response(key_json(k))

    def delete(self, request, pk):
        self.need_admin()
        M.ApiKey.objects.filter(pk=pk).delete()
        return Response(status=204)


def hook_json(h):
    from .webhooks import model_label
    return {'id': h.pk, 'name': h.name, 'url': h.url, 'models': [{'key': k, 'label': model_label(k)} for k in h.models_list or []],
            'models_list': h.models_list, 'events': h.events, 'active': h.active, 'has_secret': bool(h.secret), 'last_status': h.last_status,
            'last_at': h.last_at, 'failures': h.failures, 'branches': [int(b) for b in (h.branches or []) if str(b).isdigit()]}   # v1.67.28


class WebhooksView(Base):
    def get(self, request):
        from .webhooks import CHOICES, EVENTS
        self.need_admin()
        from django.apps import apps as _apps   # v1.67.28: the branches a webhook can be limited to
        brs = [{'id': b.pk, 'name': b.branch_name} for b in _apps.get_model('OrganisationManager', 'brnch_mstr').objects.order_by('branch_name')]
        return Response({'rows': [hook_json(h) for h in M.Webhook.objects.all()], 'choices': [{'key': k, 'label': l} for k, l in CHOICES if _app_shown(k)], 'events': EVENTS,
                         'branches': brs})   # v1.67.19 (apps)

    def post(self, request):
        import secrets
        from .webhooks import EVENTS, forget, put_secret, valid_model
        self.need_admin()
        d = request.data
        h = M.Webhook.objects.filter(pk=d.get('id')).first() if d.get('id') else M.Webhook()
        if h is None:
            return bad('Not found.', 404)
        h.name = (d.get('name') or h.name or '').strip()[:120]
        h.url = (d.get('url') or h.url or '').strip()
        if not h.name or not h.url.startswith(('https://', 'http://')):
            return bad('Give the name and the URL (https://…).')
        from zeo.outbound import check_url   # v1.106.13 (QA 7/16) not the server's metadata address (nor, on ZEO Cloud, its network)
        prob = check_url(h.url)
        if prob:
            return bad(prob)
        ms = [m for m in (d.get('models_list') or h.models_list or []) if valid_model(m)]
        evs = [e for e in (d.get('events') or h.events or []) if e in EVENTS]
        if not ms or not evs:
            return bad('Choose at least one record type and one event.')
        h.models_list, h.events = ms, evs
        if 'branches' in d:   # v1.67.28 (optional by-branch connections): empty = every branch
            from django.apps import apps as _apps
            want = {int(x) for x in (d.get('branches') or []) if str(x).isdigit()}
            known = set(_apps.get_model('OrganisationManager', 'brnch_mstr').objects.filter(pk__in=want).values_list('pk', flat=True))
            if want - known:
                return bad('Choose branches of this company.')
            h.branches = sorted(known)
        resumed = False
        if 'active' in d:
            was = h.active
            h.active = str(d['active']).lower() in ('1', 'true')
            if h.active:
                h.failures = 0
                resumed = h.pk is not None and not was
        new_secret = None
        if not h.secret or d.get('new_secret'):
            new_secret = secrets.token_urlsafe(32)
            h.secret = put_secret(new_secret)
        h.save()
        forget()
        if resumed:   # v1.107.2 switched on again: what was not sent goes out now
            from .webhooks import resume
            resume(h)
        out = hook_json(h)
        if new_secret:
            out['secret'] = new_secret
            out['note'] = 'Keep the signing secret – it checks the X-ZEO-Signature header; it is not shown again.'
        return Response(out, status=201)


class WebhookView(Base):
    def get(self, request, pk, action=None):
        self.need_admin()
        h = M.Webhook.objects.filter(pk=pk).first()
        if h is None:
            return bad('Not found.', 404)
        return Response({'webhook': hook_json(h), 'deliveries': [{'id': x.pk, 'event': x.event, 'status': x.status, 'code': x.code, 'response': x.response,
                                                                   'tries': x.tries, 'next_try': x.next_try, 'at': x.at}
                                                                  for x in h.deliveries.all()[:50]]})

    def post(self, request, pk, action=None):
        from .webhooks import deliver, test
        self.need_admin()
        h = M.Webhook.objects.filter(pk=pk).first()
        if h is None:
            return bad('Not found.', 404)
        if action == 'test':
            x = test(h)
            return Response({'status': x.status, 'code': x.code, 'response': x.response})
        if action == 'retry':
            x = deliver(int(request.data.get('delivery')))
            return Response({'status': x.status if x else 'not found'})
        return bad('Unknown action.')

    def delete(self, request, pk, action=None):
        from .webhooks import forget
        self.need_admin()
        M.Webhook.objects.filter(pk=pk).delete()
        forget()
        return Response(status=204)


# ------------------------------------------------------------------ imports (63)
class ImportMappingView(Base):
    """GET ?endpoint=&headers=[json] → the remembered mapping of this file layout (or null)."""
    def get(self, request):
        from .imports import find_mapping
        try:
            headers = json.loads(request.query_params.get('headers') or '[]')
        except ValueError:
            headers = []
        m = find_mapping(request.query_params.get('endpoint') or '', headers)
        if m is None and headers:
            # v1.107.2 (G11): no mapping remembered for this layout – suggest one from the usual column names of other systems
            try:
                from DataTools.automap import suggest
                fields = self._fields(request, request.query_params.get('endpoint') or '')
                sug = suggest(headers, fields) if fields else {}
            except Exception:   # noqa: BLE001
                sug = {}
            if sug:
                return Response({'mapping': sug, 'name': '', 'used': 0, 'updated_at': None, 'suggested': True})
        return Response({'mapping': m.mapping if m else None, 'name': m.name if m else '', 'used': m.used if m else 0,
                         'updated_at': m.updated_at if m else None})

    @staticmethod
    def _fields(request, endpoint):
        from DataTools.views import FieldsView
        from rest_framework.test import APIRequestFactory, force_authenticate
        sub = APIRequestFactory().get('/tools/api/fields/', {'endpoint': endpoint, 'schema': request.query_params.get('schema', '')})
        force_authenticate(sub, user=request.user)
        sub.tenant = getattr(request, 'tenant', None)
        resp = FieldsView.as_view()(sub)
        data = getattr(resp, 'data', None) or {}
        return data.get('fields') if isinstance(data, dict) else None


class ImportsView(Base):
    def get(self, request):
        from .imports import batch_json
        qs = M.ImportBatch.objects.select_related('user')
        if not self.admin:
            qs = qs.filter(user=request.user)
        if request.query_params.get('endpoint'):
            qs = qs.filter(endpoint=request.query_params['endpoint'])
        return Response([batch_json(b) for b in qs[:200]])


class ImportUndoView(Base):
    def post(self, request, pk):
        from .imports import batch_json, undo
        b = M.ImportBatch.objects.filter(pk=pk).first()
        if b is None or (b.user_id != request.user.pk and not self.admin):
            return bad('Not found.', 404)
        try:
            res = undo(b, request.user)
        except ValueError as e:
            return bad(str(e))
        return Response({**batch_json(b), **res})


# ------------------------------------------------------------------ out of office (64)
def _eng_today():
    from zeo.appkit.engine import today
    return today()


def ooo_json(o, names=None):
    from zeo.appkit.engine import today as _today
    t = _today()
    names = names or {}
    state = 'cancelled' if o.cancelled else ('ended' if (not o.active or o.end_date < t) else ('now' if o.start_date <= t else 'planned'))
    return {'id': o.pk, 'user': uname(o.user), 'user_id': o.user_id, 'delegate': uname(o.delegate), 'delegate_id': o.delegate_id,
            'start_date': o.start_date, 'end_date': o.end_date, 'note': o.note, 'include_pending': o.include_pending, 'active': o.active,
            'moved': o.moved, 'state': state,
            # v1.62.11 (item 95)
            'source': o.source, 'automatic': o.source == 'leave', 'leave_request_id': o.leave_request_id, 'leave_number': o.leave_number,
            'give_back': o.give_back, 'returned': o.returned, 'returned_at': o.returned_at,
            'back_on': (o.end_date + timedelta(days=1)) if o.give_back and state in ('now', 'planned') else None,
            'rules': [dict(r, delegate=names.get(r.get('delegate_id'), '')) for r in (o.rules or [])]}


def _people(qs):
    """v1.62.11 (item 95): the users to choose a colleague from, by the employee's name (user name when there is no employee)."""
    from django.apps import apps
    E = apps.get_model('EmpManagement', 'emp_master')
    users = list(qs)
    emp = {e.users_id: e for e in E.objects.filter(users_id__in=[u.pk for u in users]).only('users_id', 'emp_first_name', 'emp_last_name', 'emp_code')}
    out = []
    for u in users:
        e = emp.get(u.pk)
        n = ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x) if e else ''
        out.append({'id': u.pk, 'name': f'{n} ({e.emp_code})' if n else uname(u), 'employee': bool(n)})
    out.sort(key=lambda x: (not x['employee'], x['name'].lower()))
    return out


def _ooo_names(rows):
    ids = set()
    for o in rows:
        ids |= {r.get('delegate_id') for r in (o.rules or [])}
    return {u.pk: uname(u) for u in U.objects.filter(pk__in=[i for i in ids if i])}


def _leave_types():
    from django.apps import apps
    try:
        LT = apps.get_model('calendars', 'leave_type')
        return [{'id': x.pk, 'name': x.name, 'unit': getattr(x, 'unit', 'days')} for x in LT.objects.all().order_by('name')]
    except Exception:
        return []


def _bool(v, default=True):
    if v is None:
        return default
    return str(v).lower() not in ('0', 'false', 'no', '')


class OutOfOfficeView(Base):
    def get(self, request):
        from .delegation import is_approver, kinds, kinds_on, my_standins, settings_get
        mine = list(M.OutOfOffice.objects.filter(user=request.user, waiting_leave=False).select_related('user', 'delegate')[:20])
        for_me = list(M.OutOfOffice.objects.filter(Q(delegate=request.user) | Q(rules__contains=[{'delegate_id': request.user.pk}]), active=True,
                                                   waiting_leave=False, end_date__gte=_eng_today()).select_related('user', 'delegate'))
        names = _ooo_names(mine + for_me)
        s = settings_get()
        d, rules = my_standins(request.user.pk)
        sn = {u.pk: uname(u) for u in U.objects.filter(pk__in=[x for x in [d] + [r['delegate_id'] for r in rules] if x])}
        out = {'mine': [ooo_json(o, names) for o in mine], 'for_me': [ooo_json(o, names) for o in for_me],
               'users': _people(company_users().exclude(pk=request.user.pk).filter(is_active=True).order_by('username', 'email', 'pk')[:1000]),
               'kinds': [label for key, label, *_ in kinds_on()],   # v1.67.19 (apps): only the approvals of the company's apps
               # v1.62.11 (item 95)
               'kind_list': [{'key': key, 'label': label} for key, label, *_ in kinds_on()], 'leave_types': _leave_types(),
               'auto': {'on': s['on'], 'give_back': s['give_back'], 'types': s['types']}, 'approver': is_approver(request.user),
               'standins': {'delegate_id': d, 'delegate': sn.get(d, ''), 'rules': [dict(r, delegate=sn.get(r['delegate_id'], '')) for r in rules]}}
        if self.admin and request.query_params.get('all'):
            rows = list(M.OutOfOffice.objects.filter(end_date__gte=_eng_today(), active=True, waiting_leave=False).select_related('user', 'delegate'))
            out['all'] = [ooo_json(o, _ooo_names(rows)) for o in rows]
        return Response(out)

    def post(self, request):
        from .delegation import check, clean_rules, save_my_standins, settings_get, start, warnings
        d = request.data
        user = request.user
        if d.get('user_id') and str(d.get('user_id')) != str(request.user.pk):   # an administrator sets it for someone who is away
            self.need_admin()
            user = company_users().filter(pk=d.get('user_id')).first()
            if user is None:
                return bad('User not found.', 404)
        delegate = company_users().filter(pk=d.get('delegate_id')).first()
        a, b = parse_date(str(d.get('start_date') or '')), parse_date(str(d.get('end_date') or ''))
        rules = clean_rules(d.get('rules'))   # v1.62.11 (item 95) a different colleague per approval type / leave type
        p = check(user, delegate, a, b, rules=rules)
        if not p and delegate is not None:   # v1.67.22 (pending C13): a colleague who cannot approve is refused (setting)
            from .delegation import rights_problem
            p = rights_problem(user, delegate.pk, rules)
        if p:
            from Translations.i18n import current_lang, for_lang
            return bad(for_lang(p, current_lang()))
        o = M.OutOfOffice.objects.create(user=user, delegate=delegate, start_date=a, end_date=b, note=(d.get('note') or '')[:255],
                                         include_pending=_bool(d.get('include_pending')), created_by=request.user, rules=rules,
                                         give_back=_bool(d.get('give_back'), settings_get()['give_back']))
        if _bool(d.get('keep'), False):   # "Keep these colleagues for next time" (My stand-ins)
            save_my_standins(user, delegate.pk, rules, request.user)
        n = start(o)
        o.refresh_from_db()
        return Response({**ooo_json(o, _ooo_names([o])), 'moved_now': n, 'warnings': warnings(rules, delegate.pk)}, status=201)

    def delete(self, request, pk=None):
        from .delegation import end
        o = M.OutOfOffice.objects.filter(pk=pk).select_related('user', 'delegate').first()
        if o is None or (o.user_id != request.user.pk and not self.admin):
            return bad('Not found.', 404)
        if o.start_date > _eng_today():
            o.delete()
            return Response(status=204)
        n = end(o)   # v1.62.11 (item 95): "I am back" – the waiting approvals come back at once (when give back is on)
        return Response({'returned': n})


class CompanyEmailView(Base):
    """v1.79.5 Settings › E-mail configuration › "Send e-mails from this company" (CompanyOption 'company_email').
    Off: no notification, approval, report or message e-mails leave the company (sign-in, password, invitation and
    security e-mails still go). A new company starts with it off; a company made before 1.79.5 keeps sending."""
    def _can(self):
        return self.admin or bool(self.c and self.c.codes & {'change_emailconfiguration', 'add_emailconfiguration'})

    def get(self, request):
        from zeo.mailguard import is_mail_off, FAIL_KEY
        from ZeoApps.models import CompanyOption
        f = (CompanyOption.objects.filter(key=FAIL_KEY).values_list('value', flat=True).first() or {}) if self._can() else {}
        # v1.106.13 (QA 8/16): the e-mails the mail server refused (newest first)
        return Response({'on': not is_mail_off(), 'can_edit': self._can(), 'failed_count': int(f.get('count') or 0), 'last_failure': f.get('last'),
                         'failures': list(reversed(f.get('items') or []))[:20]})

    def put(self, request):
        if not self._can():
            return bad(tr('You do not have permission to do this.'), 403)
        from django.db import connection
        from ZeoApps.models import CompanyOption
        from zeo.mailguard import forget, is_mail_off
        if request.data.get('clear_failures'):   # v1.106.13 (QA 8/16) clear the list of failed e-mails
            from zeo.mailguard import FAIL_KEY
            CompanyOption.objects.filter(key=FAIL_KEY).delete()
            if 'on' not in request.data:
                return Response({'on': not is_mail_off(), 'can_edit': True, 'failed_count': 0, 'last_failure': None, 'failures': []})
        on = bool(request.data.get('on'))
        CompanyOption.objects.update_or_create(key='company_email', defaults={'value': {'on': on, 'by': request.user.pk}})
        forget(connection.schema_name)
        return Response({'on': not is_mail_off(), 'can_edit': True})


class CompanyEmailTestView(Base):
    """v1.107.2 (QA 11/16) Settings › E-mail configuration › Send a test e-mail: through the company's active mail server, now,
    with the server's own answer when it refuses (wrong password, port, TLS …). Goes even while the company's e-mails are off."""
    def post(self, request):
        from django.core.mail import EmailMessage, get_connection
        from EmpManagement.models import EmailConfiguration
        from zeo.mailguard import essential, explain
        if not (self.admin or bool(self.c and self.c.codes & {'change_emailconfiguration', 'add_emailconfiguration'})):
            return bad(tr('You do not have permission to do this.'), 403)
        to = str(request.data.get('to') or getattr(request.user, 'email', '') or '').strip()
        if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', to):
            return bad(tr('Enter the e-mail address to send the test to.'))
        cfg = EmailConfiguration.objects.filter(is_active=True).first()
        if cfg is None or not cfg.email_host or not cfg.email_host_user:
            return bad(tr('There is no active e-mail configuration – add one and tick Is active.'))
        if not cfg.email_host_password:
            return bad(tr('The password of the e-mail configuration must be typed again (the server\'s key changed).'))
        subj = tr('ZEO Books – test e-mail')
        body = tr('This test e-mail was sent by ZEO Books through {0}:{1} as {2}. If you received it, the company\'s e-mails work.',
                  cfg.email_host, cfg.email_port, cfg.email_host_user)
        msg = None
        try:
            conn = get_connection(host=cfg.email_host, port=cfg.email_port, username=cfg.email_host_user, password=cfg.email_host_password,
                                  use_tls=bool(cfg.email_use_tls) and int(cfg.email_port or 0) != 465, use_ssl=int(cfg.email_port or 0) == 465,
                                  timeout=20, fail_silently=False)
            msg = EmailMessage(subj, body, cfg.email_host_user, [to], connection=conn)
            with essential():
                msg.send()
        except Exception as e:   # noqa: BLE001 – the mail server's answer is the useful part
            # v1.107.10 (QA 11 as a user) the mail layer already lists the refused e-mail – listing it here too showed it twice
            why = explain(e)[:300]
            return bad(tr('The mail server refused the test e-mail: {0}', why))
        try:   # v1.107.10 the go-live check counts this test too (it kept warning "Send a test e-mail")
            from ZeoAdmin.setup_guide import mark_test_mail_ok
            mark_test_mail_ok()
        except Exception:   # noqa: BLE001
            pass
        return Response({'ok': True, 'detail': tr('Test e-mail sent to {0}. Check the inbox (and the spam folder).', to)})


class OooSettingsView(Base):
    """v1.62.11 (item 95) Settings › Out of office rules (CompanyOption 'ooo_auto')."""
    def get(self, request):
        from .delegation import settings_get
        try:   # v1.67.24 (pending 291): without HR there is no leave – the page says so instead of leave-type choices
            from ZeoApps.services import is_active as _ia
            _hr = bool(_ia('hrms'))
        except Exception:   # noqa: BLE001
            _hr = True
        return Response({**settings_get(), 'leave_types': _leave_types() if _hr else [], 'can_edit': self._can(), 'hr_active': _hr})

    def _can(self):
        return self.admin or bool(self.c and self.c.codes & {'change_leavepolicy', 'change_lvapprovalworkflow'})

    def put(self, request):
        from .delegation import settings_set
        if not self._can():
            return bad(tr('You do not have permission to do this.'), 403)
        d = request.data
        if d.get('types') == 'some' and not d.get('type_ids'):
            return Response({'type_ids': [tr('Choose at least one leave type.')]}, status=400)
        return Response(settings_set(d))


class OooLeaveChoiceView(Base):
    """v1.62.11 (item 95) "Approvals go to" on a leave request of an approver (kept on a waiting out-of-office row)."""
    def _hr(self, request):   # v1.67.22 (pending C13): HR who enter leave for employees choose for them too
        return bool(self.admin or (self.c and ({'add_employee_leave_request', 'change_employee_leave_request'} & set(self.c.codes or ()))))

    def get(self, request):
        from .delegation import is_approver, my_standins, settings_get
        s = settings_get()
        who = request.user
        if request.query_params.get('employee'):   # v1.67.22 (pending C13): HR's leave screens – the employee's own choice
            if not self._hr(request):
                return bad(tr('Not found.'), 404)
            from django.apps import apps as _apps
            e = _apps.get_model('EmpManagement', 'emp_master').objects.filter(pk=request.query_params['employee']).select_related('users').first()
            who = getattr(e, 'users', None) if e else None
            if who is None:
                return Response({'auto': s['on'], 'approver': False, 'users': [], 'chosen': None, 'default_id': None, 'types': s['types'], 'type_ids': s['type_ids']})
        out = {'auto': s['on'], 'types': s['types'], 'type_ids': s['type_ids'], 'approver': is_approver(who), 'chosen': None,
               'default_id': my_standins(who.pk)[0], 'rights': s.get('rights', 'refuse'),
               'users': _people(company_users().exclude(pk=who.pk).filter(is_active=True).order_by('username', 'email', 'pk')[:1000])}
        out['results'] = out['users']   # v1.67.22 (C13): also a plain list for the pickers of HR's leave form
        lr = request.query_params.get('leave_request')
        if lr:
            o = M.OutOfOffice.objects.filter(leave_request_id=lr, cancelled=False).first()
            out['chosen'] = o.delegate_id if o else None
        return Response(out)

    def post(self, request):
        from django.apps import apps
        from .delegation import choose_for_leave, clean_rules
        LR = apps.get_model('calendars', 'employee_leave_request')
        req = LR.objects.filter(pk=request.data.get('leave_request')).select_related('employee').first()
        if req is None:
            return bad(tr('Not found.'), 404)
        owner = getattr(req.employee, 'users', None)
        if owner is None or (owner.pk != request.user.pk and not self._hr(request)):   # v1.67.22 (C13): HR too
            return bad(tr('Not found.'), 404)
        delegate = company_users().filter(pk=request.data.get('delegate_id')).first()
        if delegate is None or delegate.pk == owner.pk:
            return Response({'delegate_id': [tr('Choose the colleague who approves for you.')]}, status=400)
        from .delegation import Refused as _DR
        try:
            o = choose_for_leave(req, owner, delegate.pk, clean_rules(request.data.get('rules')) if 'rules' in request.data else None)
        except _DR as ex:
            from Translations.i18n import current_lang, for_lang
            m = for_lang(ex.args[0], current_lang())
            return Response({'detail': m, 'delegate_id': [m]}, status=400)
        return Response({'ok': True, 'ooo_id': o.pk if o else None})


class OooHandedView(Base):
    """v1.62.11 (item 95) the approvals handed over by out of office to me / by me (inbox and review window line)."""
    def get(self, request):
        from .delegation import handed_info
        return Response(handed_info(request.user, request.query_params.get('kind') or None))


class StandInLevelsView(Base):
    """v1.62.11 (item 95) HR's stand-in of each level of an approval workflow (Approval levels editor)."""
    def get(self, request):
        k = request.query_params.get('kind') or ''
        qs = M.StandIn.objects.filter(scope='level', kind=k).select_related('delegate')
        return Response([{'workflow_id': s.workflow_id, 'level_no': s.level_no, 'delegate_id': s.delegate_id, 'delegate': uname(s.delegate)} for s in qs])

    def put(self, request):
        from .delegation import LEVELS
        if not (self.admin or (self.c and self.c.codes and any(c.startswith(('add_', 'change_')) and ('level' in c or 'workflow' in c) for c in self.c.codes))):
            return bad(tr('You do not have permission to do this.'), 403)
        d = request.data
        k, wf = str(d.get('kind') or ''), d.get('workflow_id')
        if k not in LEVELS or not str(wf or '').isdigit():
            return bad(tr('Not found.'), 404)
        M.StandIn.objects.filter(scope='level', kind=k, workflow_id=int(wf)).delete()
        users = {u.pk for u in company_users().filter(pk__in=[x.get('delegate_id') for x in d.get('levels') or [] if x.get('delegate_id')])}
        n = 0
        for x in d.get('levels') or []:
            uid = x.get('delegate_id')
            if uid and int(uid) in users and str(x.get('level_no') or '').isdigit():
                M.StandIn.objects.create(scope='level', kind=k, workflow_id=int(wf), level_no=int(x['level_no']), delegate_id=int(uid), updated_by=request.user)
                n += 1
        return Response({'saved': n})


class LevelMoveView(Base):
    """v1.67.19: the approver of a level changed (Approval levels editor) – how many approvals wait for the old approver (POST
    dry_run) and move them to the new one. Body {kind, workflow_id, changes: [{level, from, to}], dry_run}."""
    def post(self, request):
        from .delegation import LEVELS, move_level
        if not (self.admin or (self.c and self.c.codes and any(c.startswith(('add_', 'change_')) and ('level' in c or 'workflow' in c) for c in self.c.codes))):
            return bad(tr('You do not have permission to do this.'), 403)
        d = request.data
        k, wf = str(d.get('kind') or ''), d.get('workflow_id')
        if k not in LEVELS or not str(wf or '').isdigit():
            return bad(tr('Not found.'), 404)
        users = set(company_users().values_list('pk', flat=True))
        changes = [c for c in d.get('changes') or [] if str(c.get('to') or '').isdigit() and int(c['to']) in users]
        dry = d.get('dry_run') in (True, 'true', 1, '1')
        res = move_level(k, int(wf), changes, by=request.user, dry_run=dry)
        return Response({'changes': res, 'total': sum(x['count'] for x in res)})


class StandInMineView(Base):
    """v1.62.11 (item 95) "My stand-ins": the colleagues for my next out of office (used by the automatic one too)."""
    def get(self, request):
        from .delegation import my_standins
        d, rules = my_standins(request.user.pk)
        return Response({'delegate_id': d, 'rules': rules})

    def put(self, request):
        from .delegation import clean_rules, save_my_standins
        rules = clean_rules(request.data.get('rules'))
        ids = [request.data.get('delegate_id')] + [r['delegate_id'] for r in rules]
        if request.user.pk in [int(x) for x in ids if str(x or '').isdigit()]:
            return bad(tr('Choose someone else.'))
        if any(not r['delegate_id'] for r in rules):
            return bad(tr('Choose the colleague for each approval type you added.'))
        from .delegation import rights_problem   # v1.67.22 (pending C13)
        _p = rights_problem(request.user, int(request.data['delegate_id']) if str(request.data.get('delegate_id') or '').isdigit() else None, rules)
        if _p:
            from Translations.i18n import current_lang, for_lang
            return bad(for_lang(_p, current_lang()))
        save_my_standins(request.user, request.data.get('delegate_id') or None, rules, request.user)
        return Response({'ok': True})


# ------------------------------------------------------------------ health (69)
class HealthView(Base):
    def get(self, request):
        from .health import run
        self.need_admin()
        return Response(run(test_mail=request.query_params.get('test_mail') == '1'))


# ------------------------------------------------------------------ v1.53.0 data retention and privacy (68)
def _emp_name(e):
    return ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x) or e.emp_code


class RetentionView(Base):
    def get(self, request):
        from . import privacy as P
        self.need_admin()
        if request.query_params.get('q') is not None:   # employee search for the export
            from django.apps import apps
            from django.db.models import Q
            t = request.query_params['q'].strip()
            E = apps.get_model('EmpManagement', 'emp_master')
            qs = E.objects.filter(Q(emp_code__icontains=t) | Q(emp_first_name__icontains=t) | Q(emp_last_name__icontains=t)) if t else E.objects.none()
            return Response({'employees': [{'id': e.pk, 'code': e.emp_code, 'name': _emp_name(e), 'active': e.is_active} for e in qs.order_by('emp_code', 'pk')[:20]]})
        p = P.policy()
        rows = [{'id': e.pk, 'code': e.emp_code, 'name': _emp_name(e), 'left_on': d} for e, d in P.due(p)[:500]]
        return Response({'policy': {'anonymise_after_years': p.anonymise_after_years, 'automatic': p.automatic, 'delete_documents': p.delete_documents,
                                    'delete_attachments': p.delete_attachments, 'last_run': p.last_run, 'last_result': p.last_result},
                         'due': rows,
                         'done': [{'employee_id': a.employee_id, 'code': a.emp_code, 'left_on': a.left_on, 'removed': a.removed, 'automatic': a.automatic,
                                   'by': uname(a.by), 'at': a.at} for a in M.AnonymisedEmployee.objects.select_related('by')[:100]],
                         'exports': [{'employee_id': x.employee_id, 'code': x.emp_code, 'records': x.records, 'files': x.files, 'by': uname(x.by),
                                      'self_service': x.self_service, 'at': x.at} for x in M.PrivacyExport.objects.select_related('by')[:50]]})

    def put(self, request):
        from . import privacy as P
        self.need_admin()
        p, d = P.policy(), request.data
        try:
            y = int(d.get('anonymise_after_years', p.anonymise_after_years) or 0)
        except (TypeError, ValueError):
            return bad('Give the number of years.')
        if not 0 <= y <= 50:
            return bad('Between 0 (never) and 50 years.')
        p.anonymise_after_years = y
        for f in ('automatic', 'delete_documents', 'delete_attachments'):
            if f in d:
                setattr(p, f, str(d[f]).lower() in ('1', 'true'))
        p.updated_by = request.user
        p.save()
        return self.get(request)


class LegalHoldsView(Base):
    """v1.61.0 GET the holds (active first, then released); POST {employee_id, reason, case_ref} place a hold;
    POST {id, action: 'release', note} release it. Company administrators only."""
    def _rows(self):
        from django.apps import apps
        E = apps.get_model('EmpManagement', 'emp_master')
        hs = list(M.LegalHold.objects.select_related('placed_by', 'released_by').order_by('released_at', '-placed_at', '-pk')[:300])
        names = {e.pk: _emp_name(e) for e in E.objects.filter(pk__in=[h.employee_id for h in hs])}
        return [{'id': h.id, 'scope': h.scope, 'case_model': h.case_model, 'case_id': h.case_id, 'case_label': h.case_label,
                 'employee_id': h.employee_id, 'code': h.emp_code, 'name': names.get(h.employee_id, ''), 'reason': h.reason,
                 'case_ref': h.case_ref, 'placed_by': uname(h.placed_by), 'placed_at': h.placed_at, 'active': h.released_at is None,
                 'released_by': uname(h.released_by), 'released_at': h.released_at, 'release_note': h.release_note} for h in hs]

    def get(self, request):
        self.need_admin()
        return Response({'rows': self._rows()})

    def post(self, request):
        from django.apps import apps
        from django.utils import timezone
        from Translations.i18n import tr
        self.need_admin()
        d = request.data
        if d.get('action') == 'release':
            h = M.LegalHold.objects.filter(pk=d.get('id'), released_at__isnull=True).first()
            if h is None:
                return bad(tr('Active hold not found.'), 404)
            note = str(d.get('note') or '').strip()
            if not note:
                return bad(tr('Say why the hold is released (e.g. the case is closed).'))
            h.released_by, h.released_at, h.release_note = request.user, timezone.now(), note[:300]
            h.save(update_fields=['released_by', 'released_at', 'release_note'])
            return Response({'rows': self._rows()})
        E = apps.get_model('EmpManagement', 'emp_master')
        reason = str(d.get('reason') or '').strip()
        scope = d.get('scope') or 'employee'
        if scope in ('case', 'company'):   # v1.62.0 a held case (its employee too) or the whole company (no history cleaning)
            if not reason:
                return bad(tr('Give the reason for the hold.'))
            emp_id, label, code = 0, '', ''
            if scope == 'case':
                CASES = {'ZeoHR.DisciplinaryCase': 'employee_id', 'ZeoHR.HRTicket': 'employee_id', 'EmpManagement.EmployeeResignation': 'employee_id'}
                cm = d.get('case_model') or 'ZeoHR.DisciplinaryCase'
                if cm not in CASES:
                    return bad(tr('Choose a disciplinary case, an HR ticket or a resignation.'))
                obj = apps.get_model(cm).objects.filter(pk=d.get('case_id')).first() if str(d.get('case_id') or '').isdigit() else None
                if obj is None:
                    return bad(tr('Case not found.'))
                emp_id = getattr(obj, CASES[cm], 0) or 0
                e = E.objects.filter(pk=emp_id).first()
                code = getattr(e, 'emp_code', '') or ''
                label = str(getattr(obj, 'number', '') or getattr(obj, 'document_number', '') or obj)[:200]
            elif M.LegalHold.objects.filter(scope='company', released_at__isnull=True).exists():
                return bad(tr('The company is under a legal hold already.'))
            M.LegalHold.objects.create(employee_id=emp_id, emp_code=code, reason=reason[:300], case_ref=str(d.get('case_ref') or '')[:120],
                                       placed_by=request.user, scope=scope, case_model=d.get('case_model', '') if scope == 'case' else '',
                                       case_id=str(d.get('case_id') or '') if scope == 'case' else '', case_label=label)
            return Response({'rows': self._rows()}, status=201)
        e = E.objects.filter(pk=d.get('employee_id')).first() if str(d.get('employee_id') or '').isdigit() else None
        if e is None:
            return bad(tr('Choose the employee.'))
        if not reason:
            return bad(tr('Give the reason for the hold.'))
        if M.LegalHold.objects.filter(employee_id=e.pk, released_at__isnull=True, scope='employee').exists():
            return bad(tr('{0} is under a legal hold already.', e.emp_code))
        if M.AnonymisedEmployee.objects.filter(employee_id=e.pk).exists():
            return bad(tr('{0} was anonymised already – there is nothing left to hold.', e.emp_code))
        M.LegalHold.objects.create(employee_id=e.pk, emp_code=e.emp_code or '', reason=reason[:300], case_ref=str(d.get('case_ref') or '')[:120],
                                   placed_by=request.user)
        return Response({'rows': self._rows()}, status=201)


class AnonymiseView(Base):
    """POST {employee_ids: [..]} – anonymise these employees who left (whether due or not; HR decides)."""
    def post(self, request):
        from django.apps import apps
        from . import privacy as P
        self.need_admin()
        ids = [int(x) for x in request.data.get('employee_ids') or [] if str(x).isdigit()]
        if not ids:
            return bad('Choose the employees.')
        E = apps.get_model('EmpManagement', 'emp_master')
        done, failed = [], []
        p = P.policy()
        for e in E.objects.filter(pk__in=ids):
            try:
                P.anonymise(e, request.user, p)
                done.append(e.emp_code)
            except ValueError as ex:
                failed.append(f'{e.emp_code}: {ex}')
        return Response({'anonymised': done, 'failed': failed})


class PrivacyExportView(Base):
    """GET <emp_id>/ (administrators) or me/ (the employee's own data) → a zip file."""
    def get(self, request, emp_id=None):
        from django.apps import apps
        from django.http import HttpResponse
        from . import privacy as P
        E = apps.get_model('EmpManagement', 'emp_master')
        if emp_id is None:
            e = E.objects.filter(users=request.user).order_by('-is_active', 'id').first()
            if e is None:
                return bad('Your login is not linked to an employee.', 404)
            mine = True
        else:
            self.need_admin()
            e = E.objects.filter(pk=emp_id).first()
            if e is None:
                return bad('Employee not found.', 404)
            mine = False
        content, name, n, f = P.export(e, request.user, self_service=mine)
        resp = HttpResponse(content, content_type='application/zip')
        resp['Content-Disposition'] = f'attachment; filename="{name}"'
        resp['X-Records'] = str(n)
        resp['X-Files'] = str(f)
        return resp


# ------------------------------------------------------------------ v1.53.0 test company (67)
def test_json(t):
    return {'id': t.pk, 'name': t.name, 'schema_name': t.schema_name, 'company_id': t.company_id, 'kinds': t.kinds, 'state': t.state,
            'state_label': t.get_state_display(), 'step': t.step, 'result': t.result, 'error': t.error, 'by': uname(t.by), 'at': t.at}


def _app_shown(key):
    """v1.67.19 (apps): a record type ('App.model') of an app the company has, or of the core."""
    try:
        from ZeoApps.services import shown
        return shown(key)
    except Exception:   # noqa: BLE001
        return True


class TestCompanyView(Base):
    def get(self, request, pk=None):
        from .sandbox import KINDS
        self.need_admin()
        need = {'leave_types': 'hrms', 'leave_policies': 'hrms', 'letter_templates': 'hrms', 'salary_components': 'payroll'}   # v1.67.19 (apps)
        from ZeoApps.services import active_keys
        act = active_keys()
        return Response({'kinds': [{'key': k, 'label': l} for k, l in KINDS if need.get(k) in (None, *act)],
                         'rows': [test_json(t) for t in M.TestCompany.objects.exclude(state='deleted').select_related('by')[:20]]})

    def post(self, request, pk=None):
        from UserManagement.models import company
        from .sandbox import start
        self.need_admin()
        if M.TestCompany.objects.filter(state='running').exists():
            return bad('A test company is being made – wait until it is ready.')
        try:
            from ZeoApps.models import CompanyOption
            if CompanyOption.objects.filter(key__in=('test_company_of', 'neutralized')).exists():
                return bad('This is a test company itself – make test companies from the real company.')
        except Exception:
            pass
        src = company.objects.filter(schema_name=connection.schema_name).first()
        try:
            t = start(src, request.user, request.data.get('kinds') or [], (request.data.get('name') or '').strip() or None)
        except ValueError as e:
            return bad(str(e))
        return Response(test_json(t), status=202)

    def delete(self, request, pk=None):
        from .sandbox import delete
        self.need_admin()
        t = M.TestCompany.objects.filter(pk=pk).first()
        if t is None:
            return bad('Not found.', 404)
        try:
            delete(t, request.user)
        except ValueError as e:
            return bad(str(e))
        return Response(status=204)


# ------------------------------------------------------------------ v1.56.0 setup guide (77)
class GuideBase(Base):
    """v1.107.3 (F-03): the HR setup guide is also open to members of the "Company administrators" permission group (the group
    holds every right and every branch – ZeoApps.adminbranches); before, such a user got "No Access" on the guide."""
    @property
    def admin(self):
        if super().admin:
            return True
        try:
            from ZeoApps.adminbranches import every_branch
            return bool(every_branch(self.request.user))
        except Exception:   # noqa: BLE001
            return False


class SetupGuideView(GuideBase):
    """GET the steps with their progress; POST {action: opened} when the guide opened by itself the first time."""
    def get(self, request):
        from . import setup_guide as SG
        if not self.admin:
            return Response({'steps': [], 'can_use': False})
        SG.set_user(request.user)   # v1.80.4 (#213)
        out = SG.overview(full=request.query_params.get('full') == '1')
        out['can_use'] = True
        return Response(out)

    def post(self, request):
        self.need_admin()
        g = M.SetupGuide.get()
        if request.data.get('action') == 'opened' and not g.opened_at:
            g.opened_at = timezone.now()
            g.save(update_fields=['opened_at', 'updated_at'])
        return Response({'ok': True})


class SetupGuideStepView(GuideBase):
    def get(self, request, key):
        from . import setup_guide as SG
        self.need_admin()
        try:
            return Response(SG.step(key, request.user))
        except SG.GuideError as e:
            return Response({'detail': str(e), 'problems': e.problems}, status=e.status)

    def post(self, request, key):
        from . import setup_guide as SG
        self.need_admin()
        origin = request.headers.get('Origin') or ''
        try:
            msg, st = SG.post(key, request.data or {}, request.user, base_url=origin)
        except SG.GuideError as e:
            return Response({'detail': str(e), 'problems': e.problems}, status=e.status)
        return Response({'message': msg, 'step': st, 'overview': SG.overview()})


class SetupGuideHomeView(GuideBase):
    """The Home checklist after go-live (company administrators)."""
    def get(self, request):
        from . import setup_guide as SG
        if not self.admin:   # v1.62.1 employees see the "still being set up" notice (setup-gate/), never the checklist
            return Response({'items': [], 'live': False, 'admin': False})
        g = M.SetupGuide.get()
        SG.set_user(request.user)   # v1.80.4 (#213)
        ov = SG.overview()
        from django.apps import apps as _apps
        new_company = not _apps.get_model('EmpManagement', 'emp_master').objects.exists()
        from . import setup_gate as GATE
        gate = GATE.info(admin=True)
        return Response({'items': SG.home_items(), 'live': bool(g.live_at), 'done': ov['done'], 'total': ov['total'],
                         'auto_open': not g.live_at and not g.opened_at and new_company,
                         # an existing company that never opened the guide is not reminded of it on Home
                         'show': bool(g.live_at or g.opened_at or new_company or gate['blocked']),
                         'gate': gate, 'admin': True})   # v1.62.1 required setup before HR transactions


class SetupGateView(Base):
    """v1.62.1 – GET: is the company still waiting for the required setup steps (every signed-in user: the self-service
    notice); POST {allow: true | false} (company administrators): "Allow transactions before the setup is finished"."""
    def get(self, request):
        from . import setup_gate as GATE
        return Response(GATE.info(admin=self.admin))

    def post(self, request):
        from . import setup_gate as GATE
        self.need_admin()
        v = request.data.get('allow')
        if not isinstance(v, bool):
            v = str(v).lower() in ('1', 'true', 'yes', 'on')
        if v:   # v1.102.0 (user request 27 Nov): no HR entries before the setup is finished – an early allow is no longer given
            return Response({'detail': tr_('Entries open when the setup wizard is finished – allowing them earlier is no longer possible.')}, status=400)
        GATE.set_allow(v, request.user)
        out = GATE.info(admin=True)
        out['message_saved'] = tr_('Transactions are allowed before the setup is finished.') if v else \
            tr_('Transactions wait until every setup step is done.')
        return Response(out)


class SetupGuideMatrixView(GuideBase):
    def get(self, request):
        from . import category_matrix as CM
        self.need_admin()
        return Response({'rows': CM.rows(), 'options': CM.options(), 'exceptions': CM.exceptions()})

    def post(self, request):
        from . import category_matrix as CM
        self.need_admin()
        try:
            n = CM.save(request.data or {}, request.user)
        except CM.MatrixError as e:
            return bad(str(e))
        return Response({'changed': n, 'rows': CM.rows(), 'options': CM.options(), 'exceptions': CM.exceptions()})


class SetupGuideTemplateView(GuideBase):
    def get(self, request, kind):
        from django.http import HttpResponse
        from . import guide_templates as GT
        self.need_admin()
        try:
            data = GT.download(kind)
        except GT.TemplateError as e:
            return bad(str(e), 404)
        r = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        r['Content-Disposition'] = f'attachment; filename="zeo-books-setup-{kind}.xlsx"'
        return r

    def post(self, request, kind):
        from . import guide_templates as GT
        self.need_admin()
        f = request.FILES.get('file')
        if f is None:
            return bad(tr_('Choose the Excel file.'))
        if f.size > 10 * 1024 * 1024:
            return bad(tr_('The file is larger than 10 MB.'))
        try:
            return Response(GT.upload(kind, f, request.user))
        except GT.TemplateError as e:
            return bad(str(e))


def tr_(s, *a):
    from Translations.i18n import tr
    return tr(s, *a)


class SignInLinkView(APIView):
    """v1.56.0 – /users/sign-in-link/ (no login): GET ?t= who the link is for; POST {t, password} choose the password."""
    permission_classes = []
    authentication_classes = []

    def get(self, request):
        from .invites import check
        hit = check(request.query_params.get('t', ''))
        if hit is None:
            return bad(tr_('This link has expired or was already used – ask HR for a new one.'), 410)
        schema, inv, u = hit
        return Response({'username': u.username, 'expires_at': inv.expires_at})

    def post(self, request):
        from .invites import use
        pw = request.data.get('password') or ''
        if pw != (request.data.get('confirm') or pw):
            return bad(tr_('The two passwords are not the same.'))
        try:
            u = use(request.data.get('t', ''), pw)
        except ValueError as e:
            return bad(str(e))
        return Response({'ok': True, 'username': u.username})


class MediaCookieView(APIView):
    """v1.56.1 – /users/media-cookie/: the signed-in user gets the cookie that opens uploaded files (and its value as
    `token` for the phone app, which adds ?zm= to file addresses)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from zeo import media_auth
        r = Response({'ok': True, 'max_age': media_auth.MAX_AGE})
        r.data['token'] = media_auth.set_cookie(r, request, request.user)
        return r

    get = post


# ------------------------------------------------------------------ v1.62.0 log and history cleaning (83.8)
class HistoryView(Base):
    """GET the categories (rows, MB, oldest, due now, legal holds), the periods and the last cleanings; PUT {days: {key: n},
    nightly}; POST {action: 'preview' | 'clean', categories: [...], confirm: <company name>}. Administrators (or the right
    "Can clean logs and history")."""
    def _need(self):
        if not (self.admin or 'clean_history' in self.c.codes):
            raise PermissionError(tr_('Company administrators only (or the right "Can clean logs and history").'))

    def get(self, request):
        from . import history as H
        self._need()
        out = H.overview()
        out['runs'] = [H.run_json(r) for r in M.HistoryRun.objects.select_related('by')[:30]]
        return Response(out)

    def put(self, request):
        from . import history as H
        self._need()
        p = H.policy()
        days = dict(p.days or {})
        test = H.is_test_company()
        try:
            for k, v in (request.data.get('days') or {}).items():
                days[k] = H.check_days(k, v, test)
        except (H.Refused, TypeError, ValueError) as e:
            return bad(tr_(str(e)) if isinstance(e, H.Refused) else tr_('Give whole numbers of days.'))
        p.days = days
        if 'nightly' in request.data:
            p.nightly = str(request.data['nightly']).lower() in ('1', 'true')
        p.updated_by = request.user
        p.save()
        return self.get(request)

    def post(self, request):
        from UserManagement.models import company
        from . import history as H
        self._need()
        keys = [k for k in (request.data.get('categories') or []) if k in H.CAT]
        if not keys:
            return bad(tr_('Choose the categories.'))
        act = request.data.get('action') or 'preview'
        if act == 'preview':
            p, hold = H.policy(), H.holds()
            return Response({'preview': [H.measure(k, p, hold) for k in keys]})
        if act != 'clean':
            return bad(tr_('Unknown action.'))
        if not self.admin:
            return bad(tr_('Only a company administrator cleans.'), 403)
        name = getattr(company.objects.filter(schema_name=connection.schema_name).first(), 'name', '')
        if ' '.join(str(request.data.get('confirm') or '').split()).lower() != ' '.join(name.split()).lower():
            return bad(tr_('Type the company name ({0}) to confirm.', name))
        run = H.clean(keys, 'manual', request.user)
        return Response({'run': H.run_json(run)})


class HistoryArchiveView(Base):
    def get(self, request, pk):
        import os
        from django.http import FileResponse
        self.need_admin()
        r = M.HistoryRun.objects.filter(pk=pk).first()
        if r is None or not r.archive or not os.path.isfile(r.archive):
            return bad(tr_('The archive file is not on the server (moved or deleted).'), 404)
        return FileResponse(open(r.archive, 'rb'), as_attachment=True, filename=os.path.basename(r.archive))


class MyHistoryView(APIView):
    """POST: clear my recently viewed records (the app clears its own search history in the browser)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from . import history as H
        n = H.clear_my_recent(request.user)
        return Response({'cleared': n})


# ------------------------------------------------------------------ v1.62.0 bank-detail changes (83.6)
class BankChangesView(Base):
    def _may_see(self):
        return self.admin or bool({'approve_bank_change', 'change_employeebankdetail', 'view_employeebankdetail'} & self.c.codes)

    def get(self, request):
        from .bankguard import change_json, policy_on
        if not self._may_see():
            return bad(tr_('You may not see bank-detail changes.'), 403)
        decider = self.admin or 'approve_bank_change' in self.c.codes
        qs = M.BankChange.objects.select_related('requested_by', 'decided_by')
        st = request.query_params.get('state')
        if st:
            qs = qs.filter(state=st)
        rows = []
        for c in qs[:300]:
            j = change_json(c)
            if not decider:
                j.pop('old_full'), j.pop('new_full')
            j['can_decide'] = decider and c.state == 'pending' and c.requested_by_id != request.user.pk
            rows.append(j)
        return Response({'rows': rows, 'on': policy_on(), 'pending': M.BankChange.objects.filter(state='pending').count(), 'decider': decider})

    def post(self, request):
        from .bankguard import change_json, decide
        c = M.BankChange.objects.filter(pk=request.data.get('id')).first()
        if c is None:
            return bad(tr_('Change not found.'), 404)
        act = request.data.get('action')
        if act not in ('approve', 'reject'):
            return bad(tr_('Approve or reject.'))
        try:
            decide(c, request.user, act == 'approve', request.data.get('note', ''))
        except ValueError as e:
            return bad(tr_(str(e)), 403 if 'right' in str(e) or 'second person' in str(e) else 400)
        except Exception as e:
            return bad(tr_('The change could not be applied: {0}', e))
        return Response(change_json(c))


# ------------------------------------------------------------------ v1.62.0 give access (83.5)
class AccessView(Base):
    """GET ?filter=no_login|not_activated&q= – employees and their login; POST {employee_ids, method, password} – give access."""
    def _need(self):
        if not (self.admin or {'give_access', 'change_emp_master'} & self.c.codes):
            raise PermissionError(tr_('HR users with the right "Can give employees access" only.'))

    def get(self, request):
        from . import giveaccess as G
        self._need()
        p = G.policy()
        from AccessControl.access import allowed_branches
        br = allowed_branches(request)   # v1.67.17 (checklist 43): None = every branch
        return Response({'rows': G.rows(request.query_params.get('filter', ''), (request.query_params.get('q') or '').strip(), branches=br),
                         'messaging': G.messaging_on(), 'app_url': bool(G.app_url()),
                         'policy': {'signin_id': p.signin_id, 'link_hours': p.link_hours, 'hr_types_password': p.hr_types_password,
                                    'default_password_on': bool(p.default_password_on and p.default_password_hash),
                                    'default_password_days': p.default_password_days},
                         'grants': [{'code': g.emp_code, 'method': g.get_method_display(), 'detail': g.detail, 'by': uname(g.by), 'at': g.at}
                                    for g in M.AccessGrant.objects.select_related('by')[:100]]})

    def post(self, request):
        from . import giveaccess as G
        self._need()
        ids = [int(x) for x in (request.data.get('employee_ids') or []) if str(x).isdigit()]
        if not ids:
            return bad(tr_('Choose the employees.'))
        if len(ids) > 2000:
            return bad(tr_('At most 2,000 employees at a time.'))
        from AccessControl.access import allowed_branches
        br = allowed_branches(request)
        if br is not None:   # v1.67.17 (checklist 43): only employees of the user's branches get a login from this user
            E = G.emp_model()
            if E.objects.filter(pk__in=ids).exclude(emp_branch_id__in=br).exists():
                return bad(tr_('You can only work with records of your own branches.'), 403)
        method = request.data.get('method') or 'auto'
        if method not in G.METHODS:
            return bad(tr_('Choose how the password is set.'))
        return Response(G.give_many(ids, method, request.user, str(request.data.get('password') or '')))


class AccessSlipsView(Base):
    """GET the PDF of the slips made by the last Give access call (the key it answered; valid 15 minutes, once)."""
    def get(self, request, key):
        from django.core.cache import cache
        from django.http import HttpResponse
        from . import giveaccess as G
        d = cache.get(f'zeo:slips:{key}')
        if not d or d.get('schema') != connection.schema_name or d.get('by') != request.user.pk:
            return bad(tr_('The slips are no longer available – give access again to print new ones.'), 404)
        cache.delete(f'zeo:slips:{key}')
        pdf = G.slip_pdf(d['slips'])
        r = HttpResponse(pdf, content_type='application/pdf')
        r['Content-Disposition'] = 'inline; filename="zeo-books-activation-slips.pdf"'
        r['Cache-Control'] = 'no-store'
        return r


class ExportLogView(Base):
    def get(self, request):
        self.need_admin()
        rows = [{'user': uname(e.user), 'path': e.path, 'kind': e.kind, 'rows': e.rows, 'bytes': e.bytes, 'refused': e.refused,
                 'watermarked': e.watermarked, 'ip': e.ip, 'at': e.at} for e in M.ExportLog.objects.select_related('user')[:500]]
        return Response({'rows': rows})


class ExportCheckView(Base):
    """v1.62.0 POST {screen, kind, rows} – the app asks before it makes an export file in the browser (lists, reports):
    the company's export right and row limit, written to the export log; answers the watermark text for PDFs."""
    def post(self, request):
        from django.utils import timezone as tz
        from zeo.exportguard import _policy
        from ZeoCloud.netguard import client_ip
        kind = str(request.data.get('kind') or '')[:10]
        try:
            rows = int(request.data.get('rows'))
        except (TypeError, ValueError):
            rows = None
        rows = None if rows is not None and rows < 0 else rows
        screen = str(request.data.get('screen') or '')[:300]
        pol = _policy(connection.schema_name)
        refused = ''
        if not self.admin:
            if pol['export_control'] and self.c.backoffice and 'export_lists' not in self.c.codes:
                refused = 'needs the right "Can export lists"'
            elif pol['export_row_limit'] and rows is not None and rows > pol['export_row_limit'] and 'export_large' not in self.c.codes:
                refused = f'{rows} rows – more than the limit of {pol["export_row_limit"]}'
        M.ExportLog.objects.create(user=request.user, path=screen, kind=kind, rows=rows, refused=refused, watermarked=bool(pol['export_watermark'] and kind == 'pdf'),
                                   ip=client_ip(request))
        if refused:
            try:
                from ZeoCloud.security import event
                event('export_refused', user=request.user, schema=connection.schema_name, ip=client_ip(request),
                      detail=f'Export of "{screen}" refused: {refused}.', notify='limit' in refused)
            except Exception:
                pass
            from Translations.i18n import tr
            msg = (tr('Exports need the right "Can export lists" – ask your administrator.') if 'right' in refused else
                   tr('This export has {0} rows – more than the limit of {1}. Filter the list, or ask for the right "Can export large lists".', rows, pol['export_row_limit']))
            return Response({'detail': msg, 'code': 'export_refused'}, status=403)
        u = request.user
        label = f'ZEO - {u.email or u.username} - {tz.localtime():%d/%m/%Y %H:%M} - {client_ip(request)}'
        return Response({'ok': True, 'watermark': bool(pol['export_watermark']), 'label': label})


# ------------------------------------------------------------------ v1.67.26 (pending item 1.62.12, item 237) custom domain
class CustomDomainView(Base):
    """GET the company's own address and its DNS state; PUT {host} sets it ('' removes it); POST checks the DNS record."""
    def get(self, request):
        from . import customdomain as CD
        self.need_admin()
        return Response(CD.view())

    def put(self, request):
        from . import customdomain as CD
        self.need_admin()
        try:
            return Response(CD.set_host(request.data.get('host', '')))
        except ValueError as e:
            return Response({'detail': str(e), 'field': 'host'}, status=400)

    def post(self, request):
        from . import customdomain as CD
        self.need_admin()
        try:
            return Response(CD.check())
        except ValueError as e:
            return Response({'detail': str(e)}, status=400)


# ------------------------------------------------------------------ v1.105.7 archive first, delete later
def _archive_date(v):
    import datetime as _dt
    try:
        return _dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


class ArchiveView(Base):
    """GET the kinds (with the latest cut-off each lock allows), the settings and the archives; PUT the settings;
    POST {action: preview | archive, kind, cut_off, note}. Company administrators (or the right "Can clean logs and history")."""
    def _need(self):
        if not (self.admin or 'clean_history' in self.c.codes):
            raise PermissionError(tr_('Company administrators only (or the right "Can clean logs and history").'))

    def get(self, request):
        from . import archive as AR
        self._need()
        return Response(AR.overview())

    def put(self, request):
        from . import archive as AR
        self._need()
        if not self.admin:
            return bad(tr_('Only a company administrator changes the locks.'), 403)
        try:
            AR.save_settings(request.data, request.user)
        except (AR.Refused, TypeError, ValueError) as e:
            return bad(str(e) if isinstance(e, AR.Refused) else tr_('Give whole numbers.'))
        return Response(AR.overview())

    def post(self, request):
        from . import archive as AR
        self._need()
        kind, cut = request.data.get('kind'), _archive_date(request.data.get('cut_off'))
        act = request.data.get('action') or 'preview'
        try:
            if act == 'preview':
                return Response({'preview': AR.preview(kind, cut)})
            if act == 'archive':
                b = AR.archive(kind, cut, request.user, str(request.data.get('note') or ''))
                return Response({'batch': AR.batch_json(b), 'message': tr_('{0}: {1} records archived – download the file and keep it safe.', b.number, b.roots)})
        except AR.Refused as e:
            return bad(str(e))
        return bad(tr_('Unknown action.'))


class ArchiveBatchView(Base):
    """GET one archive with its records (?model=&q=&page=); POST its action: restore | approve | delete (with the company name) | compact"""
    def _b(self, pk):
        b = M.ArchiveBatch.objects.filter(pk=pk).first()
        if b is None:
            raise PermissionError(tr_('No such archive.'))
        return b

    def get(self, request, pk):
        from . import archive as AR
        if not (self.admin or 'clean_history' in self.c.codes):
            return bad(tr_('Company administrators only (or the right "Can clean logs and history").'), 403)
        b = self._b(pk)
        try:
            page = max(int(request.query_params.get('page') or 1), 1)
        except ValueError:
            page = 1
        return Response({'batch': AR.batch_json(b), 'items': AR.items_json(b, request.query_params.get('model') or None,
                                                                         (request.query_params.get('q') or '').strip(), page)})

    def post(self, request, pk, action=None):

        if action is None:   # v1.106.9 (sweep) this address without it gave a server error

            from rest_framework.response import Response as _R405

            return _R405({'detail': 'Method "POST" not allowed.'}, status=405)
        from UserManagement.models import company
        from . import archive as AR
        self.need_admin()
        b = self._b(pk)
        try:
            if action == 'restore':
                AR.restore(b, request.user)
                return Response({'batch': AR.batch_json(b), 'message': tr_('{0} restored: everything is back in the live screens.', b.number)})
            if action == 'approve':
                AR.approve(b, request.user)
                return Response({'batch': AR.batch_json(b), 'message': tr_('Delete of {0} approved.', b.number)})
            if action == 'delete':
                name = getattr(company.objects.filter(schema_name=connection.schema_name).first(), 'name', '')
                if ' '.join(str(request.data.get('confirm') or '').split()).lower() != ' '.join(name.split()).lower():
                    return bad(tr_('Type the company name ({0}) to confirm.', name))
                AR.delete(b, request.user)
                return Response({'batch': AR.batch_json(b), 'message': tr_('{0} deleted for good – the downloaded file is the only copy.', b.number)})
            if action == 'compact':
                freed = AR.compact([b])
                b.refresh_from_db()
                return Response({'batch': AR.batch_json(b), 'freed': freed, 'message': tr_('Tables compacted: {0} MB given back.', round(freed / 1048576, 1))})
        except AR.Refused as e:
            return bad(str(e))
        return bad(tr_('Unknown action.'))


class ArchiveFileView(Base):
    def get(self, request, pk):
        import os
        from django.http import FileResponse
        from . import archive as AR
        self.need_admin()
        b = M.ArchiveBatch.objects.filter(pk=pk).first()
        if b is None or not b.file_path or not os.path.isfile(b.file_path):
            return bad(tr_('The archive file is not on the server (moved or deleted).'), 404)
        AR.mark_downloaded(b, request.user)
        return FileResponse(open(b.file_path, 'rb'), as_attachment=True, filename=os.path.basename(b.file_path))


class ArchiveLoadView(Base):
    def post(self, request):
        from . import archive as AR
        self.need_admin()
        f = request.FILES.get('file')
        if f is None:
            return bad(tr_('Choose the archive file (.zip).'))
        try:
            b = AR.load(f, request.user)
        except AR.Refused as e:
            return bad(str(e))
        return Response({'batch': AR.batch_json(b), 'message': tr_('{0} loaded: {1} rows to view.', b.number, b.rows)})
