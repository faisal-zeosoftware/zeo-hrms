"""v1.102.0 – Settings › Integrations (company administrators): connections, hand-off rules, mapping, the outbox."""
from django.core.paginator import Paginator
from django.utils import timezone
from django.db import transaction
from django.db.models import Count, Q
from django.utils.dateparse import parse_date
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from Chatter.messaging import put_secret

from . import services as S
from . import specs as SP
from .connectors import CLASSES, supported
from .models import KINDS, LINK_STATES, MAP_KINDS, MODES, Connection, Link, Mapping, Rule

OPTION_KEYS = ('api', 'tenant', 'token_url', 'scope', 'accounts_url', 'journal', 'request_vendor', 'walkin_partner', 'misc_item', 'ticket_project', 'paths', 'path',
               'test_path', 'auth_header', 'auth_prefix', 'no_poll', 'vendor_group', 'customer_group', 'walkin_number',
               'credit_reason_code',
               'create_items', 'item_category', 'item_account_set', 'item_unit', 'item_structure', 'item_price_list')   # v1.106.9 Sage 300 creates items   # v1.104.0 UAE e-invoicing (Adept ASP Connector)


def bad(msg, code=400, field=None):
    return Response({'detail': msg, 'field': field}, status=code)


class Base(APIView):
    permission_classes = [IsAuthenticated]

    def initial(self, request, *a, **k):
        super().initial(request, *a, **k)
        from AccessControl.access import ctx
        c = ctx(request)
        if not (c and c.admin):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('Integrations are set up by a company administrator.')


def conn_json(c, counts=None):
    cnt = counts or {}
    return {'id': c.pk, 'name': c.name, 'kind': c.kind, 'kind_label': c.get_kind_display(), 'url': c.url, 'database': c.database, 'company_ref': c.company_ref,
            'username': c.username, 'has_secret': bool(c.secret), 'has_secret2': bool(c.secret2), 'options': c.options or {}, 'active': c.active,
            'poll_minutes': c.poll_minutes, 'last_ok': c.last_ok, 'last_error': c.last_error, 'last_poll': c.last_poll,
            'supports': list(CLASSES[c.kind].supports) if CLASSES[c.kind].supports is not None else None, 'counts': cnt.get(c.pk, {})}


def rule_json(r):
    s = SP.BY_KEY.get(r.doc)
    trig = dict(s.triggers()).get(r.trigger, r.trigger) if s else r.trigger
    return {'id': r.pk, 'connection': r.connection_id, 'connection_name': r.connection.name, 'doc': r.doc, 'doc_label': s.label if s else r.doc, 'app': s.app if s else '',
            'trigger': r.trigger, 'trigger_label': str(trig), 'mode': r.mode, 'status_back': r.status_back, 'confirm': r.confirm, 'branches': r.branches or [],
            'active': r.active, 'note': r.note, 'sent': r.links.filter(state='sent').count(), 'waiting': r.links.filter(state__in=('queued', 'failed', 'stopped')).count()}


def link_json(x, full=False):
    s = SP.BY_KEY.get(x.doc)
    out = {'id': x.pk, 'direction': x.direction, 'doc': x.doc, 'doc_label': s.label if s else x.doc, 'object_id': x.object_id, 'number': x.number,
           'connection': x.connection.name if x.connection_id else (x.source or ''), 'mode': x.mode, 'state': x.state, 'state_label': x.get_state_display(),
           'external_id': x.external_id, 'external_number': x.external_number, 'ext_status': x.ext_status, 'error': x.error, 'attempts': x.attempts,
           'next_try': x.next_try, 'created_at': x.created_at, 'sent_at': x.sent_at, 'status_at': x.status_at, 'app': s.app if s else ''}
    if full:
        out['log'] = x.log or []
        out['detail'] = x.ext_detail or {}
    return out


def _secret_fields(c, d):
    for f in ('secret', 'secret2'):
        if f in d and d.get(f) not in (None, ''):
            setattr(c, f, put_secret(str(d[f])))
            if f == 'secret':
                c.token = ''
        if d.get(f'clear_{f}'):
            setattr(c, f, '')


def _conn_from(c, d):
    if 'kind' in d:
        if d['kind'] not in CLASSES:
            raise ValueError('Choose the kind of system.')
        c.kind = d['kind']
    for f, n in (('name', 80), ('url', 300), ('database', 120), ('company_ref', 120), ('username', 150)):
        if f in d:
            setattr(c, f, str(d.get(f) or '').strip()[:n])
    if 'active' in d:
        c.active = bool(d['active'])
    if 'poll_minutes' in d:
        try:
            c.poll_minutes = max(0, min(int(d.get('poll_minutes') or 0), 1440))
        except (TypeError, ValueError):
            raise ValueError('Status every … minutes is a whole number.')
    if 'options' in d and isinstance(d['options'], dict):
        c.options = {k: v for k, v in d['options'].items() if k in OPTION_KEYS and v not in (None, '')}
    if not c.name:
        raise ValueError('Give the connection a name.')
    if c.url and not c.url.lower().startswith(('http://', 'https://')):
        raise ValueError('The address starts with https://')
    if c.kind in ('odoo', 'bc', 'sage300', 'rest') and not c.url:
        raise ValueError('Enter the address of the other system.')
    if c.url:   # v1.106.13 (QA 7/16) not the server's metadata address (nor, on ZEO Cloud, its own network)
        from zeo.outbound import check_url
        prob = check_url(c.url)
        if prob:
            raise ValueError(prob)
    _secret_fields(c, d)


class OverviewView(Base):
    def get(self, request):
        counts = {}
        for r in Link.objects.values('connection', 'state').annotate(n=Count('id')):
            counts.setdefault(r['connection'], {})[r['state']] = r['n']
        from ZeoApps.services import BY_KEY as APPS
        cat = SP.catalogue()
        for c in cat:
            c['app_label'] = 'Company' if c['app'] == 'core' else (APPS.get(c['app'], (None, None, c['app']))[2])
        try:
            from OrganisationManager.models import brnch_mstr
            branches = [{'id': b.pk, 'name': b.branch_name} for b in brnch_mstr.objects.all().order_by('branch_name', 'pk')[:200]]
        except Exception:   # noqa: BLE001
            branches = []
        return Response({'connections': [conn_json(c, counts) for c in Connection.objects.all()],
                         'rules': [rule_json(r) for r in Rule.objects.select_related('connection')],
                         'docs': cat, 'kinds': [{'value': k, 'label': v, 'supports': list(CLASSES[k].supports) if CLASSES[k].supports is not None else None} for k, v in KINDS],
                         'modes': [{'value': k, 'label': v} for k, v in MODES], 'states': [{'value': k, 'label': v} for k, v in LINK_STATES],
                         'map_kinds': [{'value': k, 'label': v} for k, v in MAP_KINDS], 'branches': branches,
                         'totals': {s: n for s, n in Link.objects.values_list('state').annotate(n=Count('id'))}})


class ConnectionsView(Base):
    def post(self, request, pk=None, action=None):
        d = request.data if isinstance(request.data, dict) else {}
        if pk and action == 'test':
            c = Connection.objects.filter(pk=pk).first()
            if c is None:
                return bad('Not found.', 404)
            ok, txt = S.test(c)
            return Response({'ok': ok, 'detail': txt})
        c = Connection(created_by=request.user, kind=d.get('kind') or 'rest')
        try:
            _conn_from(c, d)
        except ValueError as e:
            return bad(str(e))
        c.save()
        return Response(conn_json(c), status=201)

    def patch(self, request, pk=None, action=None):
        c = Connection.objects.filter(pk=pk).first()
        if c is None:
            return bad('Not found.', 404)
        try:
            _conn_from(c, request.data if isinstance(request.data, dict) else {})
        except ValueError as e:
            return bad(str(e))
        c.save()
        S.forget()
        return Response(conn_json(c))

    def delete(self, request, pk=None, action=None):
        c = Connection.objects.filter(pk=pk).first()
        if c is None:
            return bad('Not found.', 404)
        if c.links.filter(mode='handoff', state='sent').exclude(ext_status__in=S.FINAL).exists():
            return bad('Documents handed off to this connection are still open there – switch the connection off instead (their status is then not read back).')
        c.delete()
        S.forget()
        return Response({'ok': True})


def _rule_from(r, d):
    if 'connection' in d:
        r.connection = Connection.objects.filter(pk=d.get('connection')).first()
    if getattr(r, 'connection_id', None) is None or r.connection is None:   # v1.106.9 (sweep) no connection chosen: a server error
        raise ValueError('Choose the connection.')
    if 'doc' in d:
        r.doc = str(d.get('doc') or '')
    s = SP.BY_KEY.get(r.doc)
    if s is None or s.model is None:
        raise ValueError('Choose the ZEO document.')
    if not supported(r.connection.kind, s.type):
        raise ValueError(f'{r.connection.get_kind_display()} does not take a {s.label.lower()} – use a REST connection for it.')
    if 'trigger' in d:
        r.trigger = str(d.get('trigger') or s.default or SP.ANY)
    if not r.trigger:
        r.trigger = s.default or SP.ANY
    if r.trigger not in [v for v, _ in s.triggers()]:
        raise ValueError('Choose the state that sends it.')
    for f in ('mode',):
        if f in d:
            r.mode = d[f] if d[f] in dict(MODES) else 'handoff'
    for f in ('status_back', 'confirm', 'active'):
        if f in d:
            setattr(r, f, bool(d[f]))
    if 'branches' in d:
        r.branches = [int(b) for b in d.get('branches') or [] if str(b).isdigit()]
    if 'note' in d:
        r.note = str(d.get('note') or '')[:200]
    if r.mode == 'handoff' and s.app == 'core':
        r.mode = 'copy'   # masters are copied – ZEO keeps them
    dup = Rule.objects.filter(connection=r.connection, doc=r.doc).exclude(pk=r.pk).exists()
    if dup:
        raise ValueError(f'{s.label} already goes to {r.connection.name} – change that rule.')


class RulesView(Base):
    def post(self, request, pk=None, action=None):
        d = request.data if isinstance(request.data, dict) else {}
        if pk and action == 'backfill':
            r = Rule.objects.select_related('connection').filter(pk=pk).first()
            if r is None:
                return bad('Not found.', 404)
            since = parse_date(str(d.get('since') or '')) if d.get('since') else None
            with transaction.atomic():
                n = S.backfill(r, since, request.user)
            return Response({'queued': n})
        r = Rule()
        try:
            _rule_from(r, d)
        except ValueError as e:
            return bad(str(e))
        r.save()
        S.forget()
        return Response(rule_json(r), status=201)

    def patch(self, request, pk=None, action=None):
        r = Rule.objects.select_related('connection').filter(pk=pk).first()
        if r is None:
            return bad('Not found.', 404)
        try:
            _rule_from(r, request.data if isinstance(request.data, dict) else {})
        except ValueError as e:
            return bad(str(e))
        r.save()
        S.forget()
        return Response(rule_json(r))

    def delete(self, request, pk=None, action=None):
        r = Rule.objects.filter(pk=pk).first()
        if r is None:
            return bad('Not found.', 404)
        r.delete()
        S.forget()
        return Response({'ok': True})


class MappingsView(Base):
    def get(self, request, pk=None):
        q = request.query_params
        qs = Mapping.objects.select_related('connection')
        if q.get('connection'):
            qs = qs.filter(connection_id=q.get('connection'))
        if q.get('kind'):
            qs = qs.filter(kind=q.get('kind'))
        if q.get('q'):
            qs = qs.filter(Q(zeo_label__icontains=q['q']) | Q(zeo_ref__icontains=q['q']) | Q(external_ref__icontains=q['q']) | Q(external_label__icontains=q['q']))
        return Response({'rows': [{'id': m.pk, 'connection': m.connection_id, 'connection_name': m.connection.name, 'kind': m.kind, 'kind_label': m.get_kind_display(),
                                   'zeo_ref': m.zeo_ref, 'zeo_label': m.zeo_label, 'external_ref': m.external_ref, 'external_label': m.external_label, 'auto': m.auto,
                                   'updated_at': m.updated_at} for m in qs[:500]], 'count': qs.count()})

    def post(self, request, pk=None):
        d = request.data if isinstance(request.data, dict) else {}
        c = Connection.objects.filter(pk=d.get('connection')).first()
        if c is None or d.get('kind') not in dict(MAP_KINDS) or not str(d.get('zeo_ref') or '').strip() or not str(d.get('external_ref') or '').strip():
            return bad('Choose the connection and the kind, and enter the ZEO code / id and the id in the other system.')
        zref = str(d['zeo_ref']).strip()[:80]
        label = str(d.get('zeo_label') or '')[:200]
        if d['kind'] in ('partner', 'item') and not zref.startswith(('p:', 'i:', 'walkin', 'misc', 'request-vendor')):
            from ZeoMasters.models import Partner, Product
            M, pre = (Partner, 'p:') if d['kind'] == 'partner' else (Product, 'i:')
            o = M.objects.filter(Q(number=zref) | Q(pk=int(zref) if zref.isdigit() else 0)).first()
            if o is None:
                return bad(f'No ZEO {"customer / supplier" if pre == "p:" else "item"} with the number {zref}.', field='zeo_ref')
            zref, label = f'{pre}{o.pk}', label or str(o)
        m, _ = Mapping.objects.update_or_create(connection=c, kind=d['kind'], zeo_ref=zref, defaults={
            'external_ref': str(d['external_ref']).strip()[:120], 'zeo_label': label, 'external_label': str(d.get('external_label') or '')[:200], 'auto': False})
        return Response({'id': m.pk}, status=201)

    def delete(self, request, pk=None):
        Mapping.objects.filter(pk=pk).delete()
        return Response({'ok': True})


class OutboxView(Base):
    def get(self, request, pk=None):
        if pk:
            x = Link.objects.select_related('connection').filter(pk=pk).first()
            if x is None:
                return bad('Not found.', 404)
            out = link_json(x, True)
            spec, obj = S.obj_of(x)
            out['document'] = spec.build(obj) if obj is not None else None
            return Response(out)
        q = request.query_params
        qs = Link.objects.select_related('connection')
        if q.get('state'):
            qs = qs.filter(state__in=q['state'].split(','))
        if q.get('doc'):
            qs = qs.filter(doc=q['doc'])
        if q.get('connection'):
            qs = qs.filter(connection_id=q['connection'])
        if q.get('direction'):
            qs = qs.filter(direction=q['direction'])
        if q.get('q'):
            qs = qs.filter(Q(number__icontains=q['q']) | Q(external_number__icontains=q['q']) | Q(external_id=q['q']))
        pg = Paginator(qs, 50).get_page(q.get('page') or 1)
        return Response({'rows': [link_json(x) for x in pg.object_list], 'count': pg.paginator.count, 'page': pg.number, 'pages': pg.paginator.num_pages})

    def post(self, request, pk=None, action=None):
        d = request.data if isinstance(request.data, dict) else {}
        if pk is None:   # send one document now: {doc, id | number, connection}
            spec = SP.BY_KEY.get(d.get('doc'))
            c = Connection.objects.filter(pk=d.get('connection')).first()
            if spec is None or c is None:
                return bad('Choose the document and the connection.')
            r = Rule.objects.filter(connection=c, doc=spec.key).first()
            if r is None:
                return bad(f'Add a rule for {spec.label.lower()} to {c.name} first.')
            m = spec.model
            obj = m.objects.filter(pk=d.get('id')).first() if str(d.get('id') or '').isdigit() else None
            if obj is None and d.get('number') and spec.number:
                obj = m.objects.filter(**{spec.number.split('.')[0]: str(d['number']).strip()}).first()
            if obj is None:
                return bad('No such document.', field='number')
            with transaction.atomic():
                link = S.queue(spec, obj, r.pk, request.user, force=True)
            link.refresh_from_db()
            return Response(link_json(link, True), status=201)
        x = Link.objects.select_related('connection', 'rule').filter(pk=pk).first()
        if x is None:
            return bad('Not found.', 404)
        if action == 'send':
            if x.direction != 'out':
                return bad('This one is not sent from here.')
            if x.state == 'sending' and not (x.next_try and x.next_try <= timezone.now()):   # v1.106.9 an interrupted send can be sent again
                return bad('It is being sent now – try again in a few minutes.')
            if x.state == 'sent':
                return bad('It is sent already.')
            x.state, x.next_try = 'queued', None
            x.note(f'Send again by {request.user}')
            x.save(update_fields=['state', 'next_try', 'log'])
            S.send(x.pk)
        elif action == 'cancel':
            if x.state == 'sent' and x.mode == 'handoff':
                return bad('It is in the other system already – cancel it there; ZEO reads the status back.')
            x.state, x.next_try = 'cancelled', None
            x.note(f'Cancelled by {request.user} – the document carries on in ZEO')
            x.save(update_fields=['state', 'next_try', 'log'])
        elif action == 'status':
            if x.state != 'sent' or x.connection_id is None:
                return bad('Only a sent document has a status there.')
            S.poll_link(x)
        else:
            return bad('Unknown action.')
        x.refresh_from_db()
        return Response(link_json(x, True))


class PreviewView(Base):
    """what a document looks like when it is sent (and what API v1 returns)"""
    def get(self, request):
        q = request.query_params
        spec = SP.BY_KEY.get(q.get('doc'))
        if spec is None or spec.model is None:
            return bad('Choose the document.')
        qs = spec.model.objects.all()
        obj = qs.filter(pk=q.get('id')).first() if str(q.get('id') or '').isdigit() else None
        if obj is None and q.get('number') and spec.number:
            obj = qs.filter(**{spec.number.split('.')[0]: q['number']}).first()
        if obj is None:
            obj = qs.order_by('-pk').first()
        if obj is None:
            return bad('There is no such document yet.')
        return Response(spec.build(obj))
