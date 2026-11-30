"""v1.105.0 – demo records for the HR modules that the demo data left empty (measured on 1.104.1): Learning, Learning plus (venues,
trainers, budgets, skills), Performance (KPIs, appraisal templates and cycles, goal sheets, check-ins, improvement plans,
compensation), Shift planner (rules, rosters, open shifts, requests, on-call), Workflows (approval flows), Self-service (letter
templates and requests, profile changes, grievances) and HR actions (transfers, warnings, rejoining).

Each list screen of these modules is a REST "viewset". This step finds the module's viewsets in the URL map, posts records to their
own create API as the company administrator (the same checks as the screen), with values that fit each field of the screen's form
(serializer): employees, departments and branches of the company, choices, dates in the demo months, amounts that look real.
The records are then taken through the screen's own actions (submit → approve → complete …) – most all the way, some half-way, a few
rejected – in passes, so a screen that needs a record of another screen (a nomination needs a session) is tried again.

fill(schema, n=10) → {'created': …, 'by_screen': {path: {...}}}
"""
import datetime
import logging
import random
import re

from .demo_screens import COMP, FIRST, LAST, NEGATIVE, _num_for, _text_for

log = logging.getLogger(__name__)
MODULES = ('LearningManagement', 'LearningPlus', 'PerformanceManagement', 'ShiftPlanner', 'ZeoFlow', 'SelfService', 'HRActions')
NEVER = re.compile(r'(email|send|sms|whatsapp|pdf|export|import|download|print|preview|ai|sync|test|calendar|feed|ics|bulk|delete|purge|reset|'
                   r'copy|clone|duplicate|merge|generate_all|run_all|recalc_all|template)', re.I)
SKIP_PATHS = re.compile(r'(feed|calendar|ics|audit|notification|alert|log|history|custom-records|runs|scheduled)', re.I)


def _ids(label, **flt):
    def f(rnd, i, start, end):
        from django.apps import apps as _apps
        try:
            ids = list(_apps.get_model(label).objects.filter(**flt).order_by('-pk').values_list('pk', flat=True)[:40])
        except Exception:   # noqa: BLE001
            return None
        return rnd.choice(ids) if ids else None
    return f


def _d(days):
    return lambda rnd, i, start, end: (start + datetime.timedelta(days=days + i * 3)).isoformat()


# rules between fields that the form types do not say
HINTS = {
    # half of the sessions are past (attended, results), half still open for nominations
    '/learning/api/sessions/': {'nomination_deadline': lambda rnd, i, s, e: (e + datetime.timedelta(days=5 + i) if i % 2 else s + datetime.timedelta(days=i)).isoformat(),
                                'start_date': lambda rnd, i, s, e: (e + datetime.timedelta(days=15 + i) if i % 2 else s + datetime.timedelta(days=i + 7)).isoformat(),
                                'end_date': lambda rnd, i, s, e: (e + datetime.timedelta(days=17 + i) if i % 2 else s + datetime.timedelta(days=i + 9)).isoformat()},
    '/performance/api/templates/': {'kpi_weight': 70, 'competency_weight': 30},
    '/learning/plus/api/session-extras/': {'session_id': _ids('LearningManagement.TrainingSession')},
    '/learning/plus/api/attendance/': {'session_id': _ids('LearningManagement.TrainingSession'), 'nomination_id': _ids('LearningManagement.Nomination')},
    '/learning/plus/api/skill-levels/': {'level': lambda rnd, i, s, e: 1 + i % 5},
    '/learning/api/results/': {'feedback_rating': lambda rnd, i, s, e: 3 + i % 3, 'nomination': _ids('LearningManagement.Nomination')},
    '/learning/plus/api/session-costs/': {'session_id': _ids('LearningManagement.TrainingSession')},
}


def viewsets():
    """(path, viewset class) of every create-able list API of the modules"""
    from django.urls import get_resolver
    from django.urls.resolvers import URLPattern, URLResolver
    out = []

    def walk(patterns, prefix):
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern):
                cb = p.callback
                cls = getattr(cb, 'cls', None)
                acts = getattr(cb, 'actions', None) or {}
                if cls is None or acts.get('post') != 'create':
                    continue
                if cls.__module__.split('.')[0] not in MODULES:
                    continue
                route = prefix + str(p.pattern)
                route = route.replace('^', '').replace('$', '').replace('\\.(?P<format>[a-z0-9]+)/?', '')
                if '(?P' in route or '<' in route:
                    continue
                out.append(('/' + route.lstrip('/'), cls))
    walk(get_resolver().url_patterns, '')
    seen, res = set(), []
    for path, cls in out:
        path = path.rstrip('/') + '/'
        if path in seen or SKIP_PATHS.search(path):
            continue
        seen.add(path)
        res.append((path, cls))
    first = ('/learning/api/courses/', '/learning/api/sessions/', '/performance/api/kpis/', '/performance/api/templates/', '/performance/api/cycles/')
    res.sort(key=lambda x: (0 if x[0] in first else 1, first.index(x[0]) if x[0] in first else 0))
    return res


def _ser_fields(cls, request):
    v = cls()
    v.request, v.format_kwarg, v.action, v.kwargs = request, None, 'create', {}
    try:
        ser = v.get_serializer_class()(context={'request': request, 'view': v})
        return ser.fields
    except Exception:   # noqa: BLE001
        return {}


def _value(name, f, rnd, i, start, end, dates):
    from rest_framework import serializers as S
    if f.read_only or name in ('id', 'status', 'state', 'created_by', 'updated_by', 'approved_by', 'created_at', 'updated_at'):
        return None
    if isinstance(f, (S.PrimaryKeyRelatedField, S.ManyRelatedField)):
        qs = getattr(f, 'queryset', None) or getattr(getattr(f, 'child_relation', None), 'queryset', None)
        if qs is None:
            return None
        try:
            ids = list(qs.order_by('-pk').values_list('pk', flat=True)[:50])
        except Exception:   # noqa: BLE001
            return None
        if not ids:
            return None
        return [rnd.choice(ids)] if isinstance(f, S.ManyRelatedField) else rnd.choice(ids)
    if isinstance(f, S.ChoiceField):
        ch = [k for k in f.choices if k not in ('', None)]
        return rnd.choice(ch) if ch else None
    if isinstance(f, S.BooleanField):
        return rnd.random() < .5
    if isinstance(f, (S.DateField, S.DateTimeField)):
        s = name.lower()
        span = max(1, (end - start).days)
        if re.search(r'(end|to|until|expiry|due|deadline|finish|close|return|review|next)', s):
            d = (dates.get('start') or start) + datetime.timedelta(days=rnd.randint(10, 60))
        else:
            d = start + datetime.timedelta(days=rnd.randint(0, span))
            dates.setdefault('start', d)
        return d.isoformat() if isinstance(f, S.DateField) and not isinstance(f, S.DateTimeField) else f'{d.isoformat()}T09:00:00'
    if isinstance(f, S.TimeField):
        return f'{rnd.choice([8, 9, 14, 18])}:00:00'
    if isinstance(f, (S.IntegerField,)):
        return _num_for(name, str(f.label or ''), 'int', rnd, i)
    if isinstance(f, (S.DecimalField, S.FloatField)):
        v = _num_for(name, str(f.label or ''), 'decimal', rnd, i)
        if getattr(f, 'max_value', None) is not None:
            v = min(v, float(f.max_value))
        return v
    if isinstance(f, S.EmailField):
        return f'{rnd.choice(FIRST).lower()}.{i}@demo-company.example'
    if isinstance(f, (S.JSONField, S.ListField, S.DictField, S.FileField, S.ImageField, S.SerializerMethodField)):
        return None
    if isinstance(f, S.CharField):
        if f.required is False and rnd.random() < .3:
            return None
        return _text_for(name, str(f.label or name), getattr(f, 'max_length', None) or 120, rnd, i, name)
    return None


def _call(client, schema, method, path, data=None, model=None, screen=''):
    from zeo import throttles as _thr
    from . import demo_record
    _thr.INTERNAL.on = True
    try:
        url = path + ('&' if '?' in path else '?') + 'schema=' + schema
        r = getattr(client, method)(url, data=data, format='json') if data is not None else getattr(client, method)(url)
        try:
            res = r.json()
        except Exception:   # noqa: BLE001
            res = None
        if demo_record.on():   # v1.105.0 the journal of the upload workbook (as whom: the employee of a self-service request)
            demo_record.add(method, path, dict(data) if isinstance(data, dict) else data, r.status_code, res, model,
                            getattr(getattr(client, 'handler', None), '_force_user', None), screen)
        return r.status_code, res
    except Exception as e:   # noqa: BLE001
        return 500, {'detail': f'{type(e).__name__}: {e}'}
    finally:
        _thr.INTERNAL.on = False


def fill(schema, n=10, start=None, end=None, seed=5, passes=3):
    from django.contrib.auth import get_user_model
    from django_tenants.utils import schema_context
    from rest_framework.test import APIClient, APIRequestFactory
    from rest_framework.request import Request
    logging.getLogger('django.request').setLevel(logging.ERROR)
    rnd = random.Random(seed)
    today = datetime.date.today()
    start = start or today.replace(day=1) - datetime.timedelta(days=31)
    end = end or today
    stats = {'created': 0, 'flow': 0, 'by_screen': {}}
    with schema_context(schema):
        U = get_user_model()
        admin = U.objects.filter(username=f'{schema}_admin').first() or U.objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
        client = APIClient(HTTP_HOST='localhost')
        client.force_authenticate(admin)
        raw = APIRequestFactory().post('/x/', {}, format='json')
        raw.user = admin
        req = Request(raw)
        req.user = admin
        vs = viewsets()
        later = []
        for p in range(passes):
            for path, cls in vs:
                rec = stats['by_screen'].setdefault(path, {'module': cls.__module__.split('.')[0], 'screen': cls.__name__.replace('ViewSet', ''),
                                                           'before': None, 'created': 0, 'flow': 0, 'why': ''})
                try:
                    model = cls.queryset.model if getattr(cls, 'queryset', None) is not None else None
                    have = model.objects.count() if model is not None else 0
                except Exception:   # noqa: BLE001
                    model, have = None, 0
                if rec['before'] is None:
                    rec['before'] = have
                if have >= n:
                    continue
                fields = _ser_fields(cls, req)
                if not fields:
                    rec['why'] = 'no form'
                    continue
                acts = [a for a in (cls.get_extra_actions() if hasattr(cls, 'get_extra_actions') else [])
                        if getattr(a, 'detail', False) and 'post' in getattr(a, 'mapping', {}) and not NEVER.search(a.__name__)]
                fails = 0
                for k in range(n - have):
                    i = have + k + 1
                    dates = {}
                    body = {}
                    hs = HINTS.get(path, {})
                    for name, f in fields.items():
                        if name in hs:
                            h = hs[name]
                            v = h(rnd, i, start, end) if callable(h) else h
                        else:
                            v = _value(name, f, rnd, i, start, end, dates)
                        if v is not None:
                            body[name] = v
                    ok = None
                    for _try in range(3):
                        st, res = _call(client, schema, 'post', path, dict(body), model, rec['screen'])
                        if st < 300 and isinstance(res, dict) and res.get('id'):
                            ok = res['id']
                            break
                        if isinstance(res, dict) and st == 400:
                            bad = [k_ for k_ in res if k_ in body or k_ in fields]
                            if not bad:
                                break
                            for b in bad:
                                f = fields.get(b)
                                v = _value(b, f, rnd, i + 20 + _try, start, end, {}) if f is not None else None
                                if v is None or v == body.get(b) or _try >= 1:
                                    if f is not None and f.required and v is not None:
                                        body[b] = v
                                    else:
                                        body.pop(b, None)
                                else:
                                    body[b] = v
                            missing = [k_ for k_ in res if k_ not in body and k_ in fields]
                            for b in missing:
                                v = _value(b, fields[b], rnd, i, start, end, dates)
                                if v is not None:
                                    body[b] = v
                        else:
                            break
                    if ok:
                        rec['created'] += 1
                        stats['created'] += 1
                        later.append((path, ok, i, acts))
                    else:
                        fails += 1
                        rec['why'] = f'{st}: {str(res)[:220]}'
                        if fails >= 3 and rec['created'] == 0:
                            break
        # the flow at the end, the dependent screens first (nominations approved before their session is closed)
        order = {pth: n_ for n_, (pth, _c) in enumerate(vs)}
        order_model = {}
        for pth, cls_ in vs:
            try:
                order_model[pth] = cls_.queryset.model
            except Exception:   # noqa: BLE001
                order_model[pth] = None
        for path, ok, i, acts in sorted(later, key=lambda x: -order.get(x[0], 0)):
            stop = len(acts) if i % 10 < 6 else (i % 10 - 5)
            neg = i % 10 == 9
            done = 0
            for a in acts:
                if done >= stop:
                    break
                if NEGATIVE.match(a.__name__) and not neg:
                    continue
                url = a.url_path if hasattr(a, 'url_path') else a.__name__
                st2, _ = _call(client, schema, 'post', f'{path.rstrip("/")}/{ok}/{url}/', {}, order_model.get(path), stats['by_screen'][path]['screen'])
                if st2 < 300:
                    done += 1
                    if neg and NEGATIVE.match(a.__name__):
                        break
            if done:
                stats['by_screen'][path]['flow'] += 1
                stats['flow'] += 1
    return stats


def from_row(row):
    from django.db import connection
    def d(v):
        try:
            return datetime.date.fromisoformat(str(v)[:10])
        except Exception:   # noqa: BLE001
            return None
    st = fill(connection.schema_name, int(row.get('n') or 10), d(row.get('start')), d(row.get('end')), int(row.get('seed') or 5))
    return {'preventive_jobs': 1, 'created': st['created'], 'flow': st['flow']}
