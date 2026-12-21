"""v1.107.0 control console – server health, failed jobs, the customer's diagnosis and owner view, trial follow-up, the country
list clean-up, removed databases, the customer export, the console log, and the Refer & Earn / Partner Program screens.
Adept staff only (ConsoleBase); every change made here is written to the console log (ConsoleBase.finalize_response)."""
import logging
import os
import re
import shutil
import time
import unicodedata
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Count, Max, Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from zeo.tz import today as _today

from . import programs as PG
from . import services as S
from .models import (Account, AccountEvent, ConsoleLog, DatabaseServer, DealRegistration, Earning, FailedJob, Invoice, Partner, Referrer)
from .views import ConsoleBase, account_json, tr

log = logging.getLogger(__name__)


def _iso(v):
    return v.isoformat() if v else None


# ------------------------------------------------------------------ 1 server health
def active_apps(schema):
    """the apps switched on in one company"""
    from django_tenants.utils import schema_context
    try:
        with schema_context(schema):
            from ZeoApps.services import active_keys
            return sorted(active_keys())
    except Exception:   # noqa: BLE001
        return []
    finally:
        connection.set_schema_to_public()


def _check(name, state, text, value=None):
    return {'name': name, 'state': state, 'text': text, 'value': value}


def health():
    out = []
    # disk where the database, the media and the code live
    for label, path in (('Disk (code and media)', str(getattr(settings, 'MEDIA_ROOT', '') or settings.BASE_DIR)),):
        try:
            while path and not os.path.exists(path) and os.path.dirname(path.rstrip('/\\')) != path:   # v1.107.2 media folder not made yet: its disk
                path = os.path.dirname(path.rstrip('/\\'))
            u = shutil.disk_usage(path)
            free_gb, pct = u.free / 1e9, (u.total - u.free) * 100 / u.total   # v1.107.2 what is not free (reserved blocks count as used)
            st = 'bad' if free_gb < 2 or pct > 95 else 'warn' if free_gb < 10 or pct > 85 else 'ok'
            out.append(_check(label, st, tr('{0} GB free of {1} GB ({2}% used)', f'{free_gb:.1f}', f'{u.total / 1e9:.0f}', f'{pct:.0f}'),
                              {'free_gb': round(free_gb, 1), 'used_pct': round(pct)}))
        except OSError as e:
            out.append(_check(label, 'warn', str(e)))
    with connection.cursor() as cur:
        cur.execute('select current_database(), pg_database_size(current_database())')
        db, size = cur.fetchone()
        cur.execute('select rolcreatedb, rolsuper from pg_roles where rolname = current_user')
        createdb, superuser = cur.fetchone()
        cur.execute("select count(*) from pg_stat_activity where datname = current_database()")
        conns = cur.fetchone()[0]
        cur.execute('show max_connections')
        maxc = int(cur.fetchone()[0])
        cur.execute("select coalesce(sum(pg_database_size(datname)), 0) from pg_database where datname like %s", [db + '_%'])
        own = float(cur.fetchone()[0] or 0)   # Decimal from Postgres sum()
    size = float(size or 0)
    out.append(_check('Database size', 'ok', tr('{0}: {1} GB; own databases {2} GB', db, f'{size / 1e9:.2f}', f'{own / 1e9:.2f}'),
                      {'gb': round(size / 1e9, 2)}))
    out.append(_check('Create database right', 'ok' if (createdb or superuser) else 'bad',
                      tr('The database user may create databases (Create database works).') if (createdb or superuser)
                      else tr('The database user may not create databases – Create database fails. In psql: ALTER ROLE <user> CREATEDB;')))
    out.append(_check('Database connections', 'warn' if conns > 0.8 * maxc else 'ok', tr('{0} of {1} in use', conns, maxc)))
    try:
        ok = bool(S.template_ready())
    except Exception:   # noqa: BLE001
        ok = None
    if ok is not None:
        out.append(_check('Ready company template', 'ok' if ok else 'warn',
                          tr('Ready – new companies are made in seconds.') if ok else tr('Not ready – new companies are made from scratch (slower).')))
    try:
        from django_redis import get_redis_connection
        get_redis_connection('default').ping()
        out.append(_check('Redis (cache)', 'ok', tr('Answers')))
    except Exception as e:   # noqa: BLE001
        out.append(_check('Redis (cache)', 'bad', str(e)[:200]))
    hb = os.path.join(str(settings.BASE_DIR), '.zeo-beat-heartbeat')
    if os.path.exists(hb):
        age = time.time() - os.path.getmtime(hb)
        out.append(_check('Celery beat (daily jobs)', 'ok' if age < 900 else 'bad', tr('Last beat {0} minutes ago', int(age // 60))))
    else:
        out.append(_check('Celery beat (daily jobs)', 'warn', tr('No heartbeat file – is Celery beat running?')))
    try:
        from zeo.celery import app as capp
        w = capp.control.ping(timeout=1.0) or []
        out.append(_check('Celery workers', 'ok' if w else 'bad', tr('{0} answering', len(w)) if w else tr('No worker answered')))
    except Exception as e:   # noqa: BLE001
        out.append(_check('Celery workers', 'warn', str(e)[:200]))
    backend = getattr(settings, 'EMAIL_BACKEND', '')
    mail_ok = 'smtp' in backend and bool(getattr(settings, 'EMAIL_HOST', ''))
    out.append(_check('E-mail', 'ok' if mail_ok else 'warn', tr('SMTP {0}', getattr(settings, 'EMAIL_HOST', '')) if mail_ok
                      else tr('No SMTP server set – alerts and reminders are not sent.')))
    nf = FailedJob.objects.filter(state='open').count()
    out.append(_check('Failed jobs', 'warn' if nf else 'ok', tr('{0} open', nf)))
    nr = len(retired_dbs())
    out.append(_check('Removed databases on disk', 'warn' if nr else 'ok', tr('{0} waiting to be dropped', nr)))
    from django.conf import settings as st
    ver = ''
    try:
        ver = open(os.path.join(str(st.BASE_DIR), 'VERSION')).read().strip()
    except OSError:
        pass
    worst = 'bad' if any(c['state'] == 'bad' for c in out) else 'warn' if any(c['state'] == 'warn' for c in out) else 'ok'
    return {'state': worst, 'checks': out, 'version': ver, 'at': timezone.now().isoformat()}


class ConsoleHealthView(ConsoleBase):
    def get(self, request):
        return Response(health())


# ------------------------------------------------------------------ 2 failed jobs
def job_json(f):
    return {'id': f.pk, 'job': f.job, 'kind': f.kind, 'account': f.account_id, 'customer': f.account.name if f.account_id else '',
            'name': f.name, 'schema': f.schema, 'step': f.step, 'error': f.error, 'at': _iso(f.at), 'state': f.state,
            'user': getattr(f.user, 'email', '') if f.user_id else '', 'retried_job': f.retried_job,
            'handled_by': getattr(f.handled_by, 'email', '') if f.handled_by_id else '', 'handled_at': _iso(f.handled_at),
            'can_retry': f.state == 'open' and f.kind in ('signup', 'company', 'company_full') and bool(f.req)}


class ConsoleJobsView(ConsoleBase):
    def get(self, request):
        st = request.query_params.get('state') or 'open'
        qs = FailedJob.objects.select_related('account', 'user', 'handled_by')
        if st != 'all':
            qs = qs.filter(state=st)
        return Response({'jobs': [job_json(f) for f in qs[:300]], 'open': FailedJob.objects.filter(state='open').count()})


class ConsoleJobView(ConsoleBase):
    """POST {action: retry | dismiss}"""
    def post(self, request, pk):
        f = FailedJob.objects.select_related('account').filter(pk=pk).first()
        if f is None:
            return Response({'detail': tr('Not found.')}, status=404)
        a = request.data.get('action')
        if a == 'dismiss':
            f.state, f.handled_by, f.handled_at = 'dismissed', request.user, timezone.now()
            f.save(update_fields=['state', 'handled_by', 'handled_at'])
            return Response(job_json(f))
        if a != 'retry' or f.state != 'open':
            return Response({'detail': tr('Only an open failed job can be tried again.')}, status=400)
        r = f.req or {}
        connection.set_schema_to_public()
        from UserManagement.models import company as Company
        if f.kind in ('signup', 'company'):
            acc = Account.objects.filter(pk=r.get('account')).first()
            if acc is None:
                return Response({'detail': tr('The account is gone.')}, status=400)
            name = r.get('name') or f.name
            if Company.objects.filter(name__iexact=name, cloud__account=acc).exists():
                return Response({'detail': tr('A company with this name exists already.')}, status=409)
            owner = acc.owner or request.user
            job, schema = S.start_company(acc, name, r.get('industry') or 'OTH', r.get('apps') or ['hrms'], owner, extra=bool(r.get('extra')),
                                          country_id=r.get('country_id'), db=r.get('db') or '', sample=r.get('sample') or '')
        else:
            from UserManagement.company_jobs import start
            data = dict(r.get('data') or {})
            acc = Account.objects.filter(pk=(r.get('account') or {}).get('id')).first() if r.get('account') else None
            owner = (acc.owner if acc else None) or f.user or request.user
            data['owner'] = owner
            for k, model in (('country', 'Core.cntry_mstr'), ('currency', 'Core.crncy_mstr'), ('state', 'Core.state_mstr')):
                if data.get(k) not in (None, ''):
                    from django.apps import apps as dj
                    data[k] = dj.get_model(model).objects.filter(pk=data[k]).first()
            if Company.objects.filter(name__iexact=data.get('name') or '').exists():
                return Response({'detail': tr('A company with this name exists already.')}, status=409)
            job, schema = start(data, r.get('apps') or [], owner, copy=r.get('copy'), account=r.get('account'))
        f.state, f.retried_job, f.handled_by, f.handled_at = 'retried', job, request.user, timezone.now()
        f.save(update_fields=['state', 'retried_job', 'handled_by', 'handled_at'])
        if f.account_id:
            S.event(f.account, 'company', f'Failed job tried again by Adept – {f.name}', request.user)
        return Response(dict(job_json(f), job=job, schema=schema), status=202)


# ------------------------------------------------------------------ 3 why can't this customer … (diagnosis)
def diagnose(acc):
    from . import approvals as AP
    ok_c, extra, msg_c = S.check_company_add(acc)
    ok_d, msg_d = S.check_database_add(acc)
    st = S.status_of(acc)
    lim, use = S.limits(acc), S.usage(acc)
    apps = []
    for k in S.APP_KEYS:
        l = S.licence(acc, k)
        apps.append({'app': k, 'title': S.APP_TITLES.get(k, k), 'state': l.get('state'), 'until': l.get('valid_until'),
                     'companies': l.get('companies'), 'used': l.get('used')})
    pend = list(AP.pending(acc).values('pk', 'kind', 'created_at')) if hasattr(AP, 'pending') else []
    rows = [
        {'what': 'Create a company', 'ok': ok_c, 'why': msg_c or (tr('Yes – the next one is an extra company (charged).') if extra else tr('Yes'))},
        {'what': 'Create a database', 'ok': ok_d, 'why': msg_d or tr('Yes')},
        {'what': 'Users', 'ok': not lim.get('users') or use.get('users', 0) < lim['users'],
         'why': tr('{0} of {1} used', use.get('users', 0), lim.get('users') or '∞')},
        {'what': 'Employees', 'ok': not lim.get('employees') or use.get('employees', 0) < lim['employees'],
         'why': tr('{0} of {1} used', use.get('employees', 0), lim.get('employees') or '∞')},
        {'what': 'Status', 'ok': not st.get('read_only'), 'why': tr('{0}{1}', st.get('status'), f" – {st.get('days_left')} days left" if st.get('days_left') is not None else '')},
        {'what': 'Trial: every app', 'ok': S.trial_rule(acc, 'trial_all_apps'), 'why': _flag_src(acc, 'trial_all_apps')},
        {'what': 'Trial: own databases', 'ok': S.trial_rule(acc, 'trial_databases'), 'why': _flag_src(acc, 'trial_databases')},
        {'what': 'Waiting for approval', 'ok': not pend, 'why': tr('{0} request(s) in Approvals', len(pend)) if pend else tr('Nothing waiting')},
    ]
    owner = acc.owner
    last = None
    if owner is not None:
        last = owner.last_login
        try:
            from .models import LoginSession
            ls = LoginSession.objects.filter(user=owner).aggregate(m=Max('last_seen'))['m']
            last = max([x for x in (last, ls) if x], default=None)
        except Exception:   # noqa: BLE001
            pass
    return {'rows': rows, 'apps': apps, 'owner_last_signin': _iso(last), 'flags': acc.console_flags or {},
            'source': source_json(acc), 'fraud': PG.flags_for(acc)}


def _flag_src(acc, key):
    v = (acc.console_flags or {}).get(key)
    if v is None:
        return tr('Console default ({0})', tr('on') if S.trial_rule(acc, key) else tr('off'))
    return tr('Set for this customer ({0})', tr('on') if v else tr('off'))


def source_json(acc):
    if acc.partner_id:
        return {'kind': 'partner', 'id': acc.partner_id, 'name': acc.partner.name, 'code': acc.ref_code, 'at': _iso(acc.ref_at)}
    if acc.referrer_id:
        return {'kind': 'referrer', 'id': acc.referrer_id, 'name': acc.referrer.name, 'code': acc.ref_code, 'at': _iso(acc.ref_at)}
    return {'kind': '', 'code': ''}


class ConsoleDiagnosisView(ConsoleBase):
    def get(self, request, pk):
        acc = Account.objects.select_related('plan', 'owner', 'partner', 'referrer').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        return Response(diagnose(acc))


class ConsoleFlagsView(ConsoleBase):
    """PATCH {trial_all_apps: true|false|null, trial_databases: true|false|null} – null = the console's default"""
    def patch(self, request, pk):
        acc = Account.objects.filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        fl = dict(acc.console_flags or {})
        for k in ('trial_all_apps', 'trial_databases'):
            if k in request.data:
                v = request.data[k]
                if v is None or v == '':
                    fl.pop(k, None)
                else:
                    fl[k] = bool(v)
        acc.console_flags = fl
        acc.save(update_fields=['console_flags'])
        for l in S.company_links(acc, include_archived=True):
            S.forget(l.company.schema_name)
        S.event(acc, 'console', f'Trial rules for this customer: {fl or "console default"}', request.user)
        return Response(diagnose(acc))


# ------------------------------------------------------------------ 7 the owner's view (read-only, no sign-in as the owner)
class ConsoleOwnerView(ConsoleBase):
    def get(self, request, pk):
        acc = Account.objects.select_related('plan', 'owner').filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        from .views import _db_choices
        ok, extra, msg = S.check_company_add(acc)
        comps = []
        for l in S.company_links(acc, include_archived=True):
            c = l.company
            st = S.status_of(acc)
            comps.append({'name': c.name, 'schema': c.schema_name, 'apps': active_apps(c.schema_name),
                          'where': 'Own database' if l.db_alias else 'Shared cloud', 'archived': l.archived, 'read_only': st['read_only']})
        return Response({'owner': acc.owner_email, 'account': {'name': acc.name, 'plan': acc.plan.name, 'can_create': ok, 'next_is_extra': extra,
                                                                 'create_note': msg, 'banner': S.banner_of(acc, owner=True),
                                                                 'databases': _db_choices(acc)},
                         'companies': comps, 'subscription': account_json(acc, full=True)})


class ConsoleEmailOwnerView(ConsoleBase):
    """POST {subject, body} – an e-mail to the account owner from the console (written down in the history)"""
    def post(self, request, pk):
        acc = Account.objects.filter(pk=pk).first()
        if acc is None or not acc.owner_email:
            return Response({'detail': tr('Not found.')}, status=404)
        sub, body = str(request.data.get('subject') or '').strip()[:200], str(request.data.get('body') or '').strip()[:8000]
        if not sub or not body:
            return Response({'detail': tr('Enter the subject and the message.')}, status=400)
        from .approvals import _send
        if not _send([acc.owner_email], sub, body):
            return Response({'detail': tr('The e-mail could not be sent – check the e-mail settings of the server.')}, status=502)
        S.event(acc, 'email', f'E-mail to the owner: {sub}', request.user)
        return Response({'sent': True})


# ------------------------------------------------------------------ 4 trial follow-up
def _apps_used(acc):
    used = set()
    for l in S.company_links(acc):
        try:
            for a in active_apps(l.company.schema_name):
                used.add(a)
        except Exception:   # noqa: BLE001
            pass
    return sorted(used)


class ConsoleTrialsView(ConsoleBase):
    def get(self, request):
        today = _today()
        days = max(1, min(int(request.query_params.get('days') or 7), 90))
        ending = int(request.query_params.get('ending') or 3)
        new = Account.objects.filter(created_at__date__gte=today - timedelta(days=days)).select_related('plan', 'owner').order_by('-created_at')
        soon = Account.objects.filter(state='trial', trial_ends__gte=today, trial_ends__lte=today + timedelta(days=ending)).select_related('plan', 'owner').order_by('trial_ends')
        ended = Account.objects.filter(state='trial', trial_ends__lt=today, trial_ends__gte=today - timedelta(days=14)).select_related('plan', 'owner').order_by('-trial_ends')

        def row(a):
            last = getattr(a.owner, 'last_login', None) if a.owner_id else None
            return {'id': a.pk, 'name': a.name, 'owner_email': a.owner_email, 'contact': a.contact_name, 'phone': a.contact_phone,
                    'plan': a.plan.name, 'state': a.state, 'trial_ends': _iso(a.trial_ends), 'created': _iso(a.created_at),
                    'last_signin': _iso(last), 'companies': len(S.company_links(a)), 'apps_used': _apps_used(a), 'source': source_json(a)}
        return Response({'new': [row(a) for a in new], 'ending': [row(a) for a in soon], 'ended': [row(a) for a in ended], 'days': days,
                         'ending_days': ending})


# ------------------------------------------------------------------ 8 the country list clean-up
SAME = [('Russia', 'Russian Federation'), ('United States', 'United States of America'), ('South Korea', 'Korea (Republic of)'),
        ('Syria', 'Syrian Arab Republic'), ('Vietnam', 'Viet Nam'), ('Iran', 'Iran (Islamic Republic of)'),
        ('Tanzania', 'Tanzania, United Republic of'), ('Moldova', 'Moldova (Republic of)'), ('Bolivia', 'Bolivia (Plurinational State of)'),
        ('Venezuela', 'Venezuela (Bolivarian Republic of)'), ('Laos', "Lao People's Democratic Republic"), ('Taiwan', 'Taiwan, Province of China'),
        ('Czechia', 'Czech Republic'), ('Eswatini', 'Swaziland'), ('North Macedonia', 'Macedonia (the former Yugoslav Republic of)')]


def fix_text(s):
    """'CuraÃ§ao' → 'Curaçao' (UTF-8 read as Latin-1); other names unchanged"""
    if not s or 'Ã' not in s and 'Â' not in s:
        return s
    try:
        return s.encode('latin-1').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def _norm(s):
    s = unicodedata.normalize('NFKD', fix_text(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z]', '', s)


def country_refs(ids):
    """{country id: number of records that use it}: companies, states, currencies, tax systems; branches, employees and air-ticket
    policies in every company"""
    from django.apps import apps as dj
    from Core.models import cntry_mstr
    from django_tenants.utils import get_tenant_model, schema_context
    out = {i: 0 for i in ids}
    if not ids:
        return out
    connection.set_schema_to_public()
    shared, tenant = [], []
    for m in dj.get_models():
        for f in m._meta.get_fields():
            if getattr(f, 'related_model', None) is cntry_mstr and f.many_to_one and not f.auto_created:
                (shared if m._meta.app_label in [a.split('.')[-1] for a in settings.SHARED_APPS] else tenant).append((m, f.name))
    for m, fn in shared:
        for r in m.objects.filter(**{f'{fn}__in': ids}).values(fn).annotate(n=Count('pk')):
            out[r[fn]] = out.get(r[fn], 0) + r['n']
    for sch in get_tenant_model().objects.exclude(schema_name='public').values_list('schema_name', flat=True):
        try:
            with schema_context(sch):
                for m, fn in tenant:
                    for r in m.objects.filter(**{f'{fn}__in': ids}).values(fn).annotate(n=Count('pk')):
                        out[r[fn]] = out.get(r[fn], 0) + r['n']
        except Exception:   # noqa: BLE001 – a schema without these tables
            connection.set_schema_to_public()
    connection.set_schema_to_public()
    return out


def country_groups():
    from Core.models import cntry_mstr
    rows = list(cntry_mstr.objects.all().values('id', 'country_name', 'country_code', 'is_active'))
    by = {}
    for r in rows:
        by.setdefault(_norm(r['country_name']), []).append(r)
    alias = {_norm(a): _norm(b) for a, b in SAME}
    for a, b in alias.items():
        if a != b and a in by and b in by:   # 'Vietnam' / 'Viet Nam' read the same already
            by[b] = by.pop(a) + by[b]
    # a name cut short ("United Kingdom of Great Britain and Northern Irela") joins the full one
    keys = sorted(by, key=len)
    for k in keys:
        if k not in by:
            continue
        longer = [x for x in by if x != k and x.startswith(k) and len(k) >= 20]
        if longer:
            by[longer[0]] = by.pop(k) + by[longer[0]]
    groups = [g for g in by.values() if len(g) > 1 or any(fix_text(r['country_name']) != r['country_name'] for r in g)]
    ids = [r['id'] for g in groups for r in g]
    refs = country_refs(ids)
    out = []
    for g in groups:
        for r in g:
            r['refs'] = refs.get(r['id'], 0)
            r['fixed'] = fix_text(r['country_name'])
        good = [r for r in g if r['fixed'] == r['country_name']]
        keep = max(good or g, key=lambda r: (r['is_active'], bool(r['country_code']), r['refs'], -r['id']))
        out.append({'keep': keep['id'], 'rows': sorted(g, key=lambda r: r['id'] != keep['id'])})
    return out


@transaction.atomic
def merge_countries(keep_id, drop_ids):
    """every record of the dropped countries now points to the kept one; the dropped ones are made inactive (never deleted)"""
    from django.apps import apps as dj
    from Core.models import cntry_mstr, state_mstr
    from django_tenants.utils import get_tenant_model, schema_context
    connection.set_schema_to_public()
    keep = cntry_mstr.objects.get(pk=keep_id)
    drops = list(cntry_mstr.objects.filter(pk__in=drop_ids).exclude(pk=keep_id))
    moved = 0
    shared_labels = [a.split('.')[-1] for a in settings.SHARED_APPS]
    for d in drops:
        have = set(state_mstr.objects.filter(country=keep).values_list('state_name', flat=True)) if hasattr(state_mstr, 'state_name') else set()
        for st in state_mstr.objects.filter(country=d):
            if getattr(st, 'state_name', None) not in have:
                st.country = keep
                st.save(update_fields=['country'])
                moved += 1
    for m in dj.get_models():
        for f in m._meta.get_fields():
            if getattr(f, 'related_model', None) is not cntry_mstr or not f.many_to_one or f.auto_created or m is state_mstr:
                continue
            if m._meta.app_label in shared_labels:
                moved += m.objects.filter(**{f'{f.name}__in': [d.pk for d in drops]}).update(**{f.name: keep})
            else:
                for sch in get_tenant_model().objects.exclude(schema_name='public').values_list('schema_name', flat=True):
                    try:
                        # v1.107.1 a savepoint per company: a company without this app's table (a company made before the app came, or a
                        # schema being made) refused the update and the whole merge stopped ("current transaction is aborted")
                        with schema_context(sch), transaction.atomic():
                            moved += m.objects.filter(**{f'{f.name}__in': [d.pk for d in drops]}).update(**{f.name: keep})
                    except Exception:   # noqa: BLE001
                        connection.set_schema_to_public()
    connection.set_schema_to_public()
    for d in drops:
        d.is_active = False
        d.save(update_fields=['is_active'])
    if fix_text(keep.country_name) != keep.country_name and not cntry_mstr.objects.filter(country_name=fix_text(keep.country_name)).exclude(pk=keep.pk).exists():
        keep.country_name = fix_text(keep.country_name)
        keep.save(update_fields=['country_name'])
    return {'kept': keep.country_name, 'deactivated': [d.country_name for d in drops], 'records_moved': moved}


class ConsoleCountriesView(ConsoleBase):
    def get(self, request):
        return Response({'groups': country_groups()})

    def post(self, request):
        """{keep, drop: [ids]} merge; or {rename: id} – fix the garbled name of one country"""
        from Core.models import cntry_mstr
        if request.data.get('rename'):
            c = cntry_mstr.objects.filter(pk=request.data['rename']).first()
            if c is None:
                return Response({'detail': tr('Not found.')}, status=404)
            new = fix_text(c.country_name)
            if new == c.country_name:
                return Response({'detail': tr('Nothing to fix.')}, status=400)
            if cntry_mstr.objects.filter(country_name=new).exclude(pk=c.pk).exists():
                return Response({'detail': tr('{0} exists already – merge them instead.', new)}, status=409)
            c.country_name = new
            c.save(update_fields=['country_name'])
            return Response({'renamed': new, 'groups': country_groups()})
        keep, drop = request.data.get('keep'), [int(x) for x in (request.data.get('drop') or []) if str(x).isdigit()]
        if not keep or not drop or int(keep) in drop:
            return Response({'detail': tr('Choose the country to keep and the ones to merge into it.')}, status=400)
        res = merge_countries(int(keep), drop)
        return Response(dict(res, groups=country_groups()))


# ------------------------------------------------------------------ 9 removed databases still on disk
def retired_dbs():
    out = []
    rows = list(DatabaseServer.objects.filter(state='retired').select_related('account').order_by('retired_on'))
    if not rows:
        return out
    with connection.cursor() as cur:   # v1.107.2 size only the removed databases (sizing every database of the server took seconds)
        cur.execute('select datname, pg_database_size(datname) from pg_database where datname = any(%s)', [[d.name for d in rows]])
        on_disk = {n: s for n, s in cur.fetchall()}
    for d in rows:
        if d.name in on_disk:
            due = (d.retired_on + timedelta(days=30)) if d.retired_on else None
            out.append({'key': d.key, 'name': d.name, 'label': d.label, 'customer': d.account.name if d.account_id else '',
                        'retired_on': _iso(d.retired_on), 'drop_on': _iso(due), 'size_gb': round(on_disk[d.name] / 1e9, 2), 'backup': d.backup,
                        'keep': (d.note or '').startswith('KEEP')})
    return out


class ConsoleRetiredView(ConsoleBase):
    def get(self, request):
        return Response({'databases': retired_dbs()})

    def post(self, request):
        """{key, action: drop | keep | release} – drop now (a backup first), keep (the daily job leaves it), release (dropped on its day)"""
        d = DatabaseServer.objects.filter(key=request.data.get('key'), state='retired').first()
        if d is None:
            return Response({'detail': tr('Not found.')}, status=404)
        a = request.data.get('action')
        if a == 'keep':   # the daily job leaves a database whose note starts with KEEP (owndb.drop_retired)
            if not (d.note or '').startswith('KEEP'):
                d.note = ('KEEP – ' + (d.note or ''))[:2000]
                d.save(update_fields=['note'])
        elif a == 'release':   # dropped on its day again (30 days after it was removed)
            d.note = re.sub(r'^KEEP – ', '', d.note or '')
            d.save(update_fields=['note'])
        elif a == 'drop':
            from .lifecycle import make_backup
            if not d.backup:
                try:
                    d.backup = make_backup(f'database-{d.key}', db_key=d.key) or ''
                    d.save(update_fields=['backup'])
                except Exception as e:   # noqa: BLE001
                    return Response({'detail': tr('The backup failed – the database was not dropped: {0}', str(e)[:200])}, status=500)
            if not d.backup:
                return Response({'detail': tr('No backup could be made – the database was not dropped.')}, status=500)
            from . import owndb
            name, bk = d.name, d.backup
            res = owndb.drop_one(d)
            if res is not True:
                return Response({'detail': tr('Not dropped: {0}', res)}, status=409)
            log.info('database %s dropped from the console (backup %s)', name, bk)
        else:
            return Response({'detail': tr('Unknown action.')}, status=400)
        return Response({'databases': retired_dbs()})


# ------------------------------------------------------------------ 10 customer export, the console log
class ConsoleExportView(ConsoleBase):
    def get(self, request):
        from openpyxl import Workbook
        from openpyxl.styles import Font
        wb = Workbook()
        ws = wb.active
        ws.title = 'Customers'
        head = ['Customer', 'Owner', 'Owner e-mail', 'Contact', 'Phone', 'Country', 'TRN', 'Plan', 'Status', 'Trial ends', 'Renews on', 'Companies',
                'Extra companies', 'Employees', 'Users', 'Storage GB', 'Source', 'Code', 'Unpaid invoices', 'Paid (all time)', 'Created']
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True)
        for a in Account.objects.select_related('plan', 'partner', 'referrer').order_by('name'):
            use = S.usage(a)
            st = S.status_of(a)
            src = source_json(a)
            unpaid = a.invoices.filter(state='unpaid').count()
            paid = a.invoices.filter(state='paid').aggregate(s=Sum('amount'))['s'] or 0
            ws.append([a.name, a.owner_name, a.owner_email, a.contact_name, a.contact_phone, a.country, a.trn, a.plan.name, st['status'],
                       a.trial_ends, a.renews_on, use.get('companies', 0), use.get('extra_companies', 0), use.get('employees', 0), use.get('users', 0),
                       use.get('storage_gb', 0), f"{src['kind']} {src.get('name', '')}".strip(), a.ref_code, unpaid, float(paid),
                       timezone.localtime(a.created_at).replace(tzinfo=None)])
        for col, w in zip('ABCDEFGHIJKLMNOPQRSTU', (30, 20, 28, 20, 16, 18, 14, 12, 12, 12, 12, 10, 10, 10, 8, 10, 24, 12, 10, 14, 18)):
            ws.column_dimensions[col].width = w
        import io
        buf = io.BytesIO()
        wb.save(buf)
        r = HttpResponse(buf.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        r['Content-Disposition'] = f'attachment; filename="zeo-cloud-customers-{_today()}.xlsx"'
        return r


class ConsoleLogView(ConsoleBase):
    def get(self, request):
        qs = ConsoleLog.objects.all()
        q = (request.query_params.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(email__icontains=q) | Q(path__icontains=q) | Q(summary__icontains=q))
        return Response({'log': [{'at': _iso(l.at), 'email': l.email, 'method': l.method, 'path': l.path, 'status': l.status, 'summary': l.summary}
                                 for l in qs[:500]]})


# ------------------------------------------------------------------ Refer & Earn and the Partner Program – console
def referrer_json(r):
    agg = r.earnings.exclude(state='cancelled').aggregate(t=Sum('amount'))
    paid = r.earnings.filter(state='paid').aggregate(t=Sum('amount'))
    return {'id': r.pk, 'name': r.name, 'email': r.email, 'mobile': r.mobile, 'company': r.company, 'code': r.code, 'active': r.active,
            'payout_details': r.payout_details, 'vat_trn': r.vat_trn, 'notes': r.notes, 'created_at': _iso(r.created_at),
            'customers': r.accounts.count(), 'paying': r.accounts.filter(state='active').count(),
            'earned': str(agg['t'] or 0), 'paid': str(paid['t'] or 0), 'link': f'/signup?ref={r.code}'}


def partner_json(p, full=False):
    st = PG.partner_stats(p)
    agg = p.earnings.exclude(state='cancelled').aggregate(t=Sum('amount'))
    out = {'id': p.pk, 'name': p.name, 'trade_licence': p.trade_licence, 'licence_expiry': _iso(p.licence_expiry), 'vat_trn': p.vat_trn,
           'contact_name': p.contact_name, 'email': p.email, 'mobile': p.mobile, 'areas': p.areas, 'segments': p.segments,
           'consultants': p.consultants, 'expected_customers': p.expected_customers, 'way': p.way, 'references': p.references, 'tier': p.tier,
           'tier_label': p.get_tier_display(), 'state': p.state, 'state_label': p.get_state_display(), 'code': p.code, 'certified': p.certified,
           'certified_on': _iso(p.certified_on), 'payout_details': p.payout_details, 'notes': p.notes, 'created_at': _iso(p.created_at),
           'approved_at': _iso(p.approved_at), 'stats': st, 'suggested_tier': PG.tier_for(st), 'earned': str(agg['t'] or 0),
           'users': list(p.users.values_list('email', flat=True)), 'link': f'/signup?ref={p.code}'}
    if full:
        out['customers'] = [{'id': a.pk, 'name': a.name, 'plan': a.plan.name, 'state': a.state, 'trial_ends': _iso(a.trial_ends),
                             'renews_on': _iso(a.renews_on)} for a in p.accounts.select_related('plan').order_by('name')]
        out['deals'] = [deal_json(d) for d in p.deals.all()[:200]]
    return out


def deal_json(d):
    return {'id': d.pk, 'partner': d.partner.name, 'partner_id': d.partner_id, 'company_name': d.company_name, 'domain': d.domain,
            'trade_licence': d.trade_licence, 'contact_name': d.contact_name, 'email': d.email, 'phone': d.phone, 'apps': d.apps, 'plan': d.plan,
            'state': d.state, 'state_label': d.get_state_display(), 'expires': _iso(d.expires), 'account': d.account_id, 'note': d.note,
            'created_at': _iso(d.created_at), 'clash': deal_clash(d)}


def deal_clash(d):
    """an existing customer or another partner's live registration for the same prospect"""
    out = []
    dom = (d.domain or PG.domain_of(d.email)).lower()
    accs = Account.objects.filter(Q(name__iexact=d.company_name) | (Q(owner_email__iendswith='@' + dom) if dom else Q(pk=0)))
    for a in accs[:3]:
        out.append(f'Already a customer: {a.name} ({a.state})')
    others = DealRegistration.objects.filter(state__in=('waiting', 'confirmed')).exclude(pk=d.pk).exclude(partner=d.partner).filter(
        Q(company_name__iexact=d.company_name) | (Q(domain__iexact=dom) if dom else Q(pk=0)))
    for o in others[:3]:
        out.append(f'Registered by {o.partner.name} on {o.created_at:%Y-%m-%d} ({o.state})')
    return out


def _txt(d, k, n=300):
    return str(d.get(k) or '').strip()[:n]


class ConsoleProgramSummaryView(ConsoleBase):
    def get(self, request):
        PG.refresh()
        e = Earning.objects.exclude(state='cancelled')
        return Response({'rates': PG.rates(), 'referrers': Referrer.objects.count(), 'partners': Partner.objects.filter(state='approved').count(),
                         'applications': Partner.objects.filter(state='applied').count(),
                         'deals_waiting': DealRegistration.objects.filter(state='waiting').count(),
                         'waiting': str(e.filter(state='waiting').aggregate(t=Sum('amount'))['t'] or 0),
                         'ready': str(e.filter(state='ready').aggregate(t=Sum('amount'))['t'] or 0),
                         'paid': str(e.filter(state='paid').aggregate(t=Sum('amount'))['t'] or 0),
                         'referred': Account.objects.exclude(referrer__isnull=True).count(),
                         'referred_paying': Account.objects.exclude(referrer__isnull=True).filter(state='active').count(),
                         'partner_customers': Account.objects.exclude(partner__isnull=True).count()})

    def patch(self, request):
        """the program's rates (Settings): any of DEFAULTS' keys; tiers: {silver: {first, renewal, customers, revenue}}"""
        from .approvals import conf
        c = conf()
        cur = dict(c.program or {})
        d = request.data
        for k in PG.DEFAULTS:
            if k == 'tiers' and isinstance(d.get('tiers'), dict):
                t = dict(cur.get('tiers') or {})
                for name, vals in d['tiers'].items():
                    if name in PG.DEFAULTS['tiers'] and isinstance(vals, dict):
                        t[name] = {kk: float(vv) for kk, vv in vals.items() if kk in PG.DEFAULTS['tiers'][name] and _num(vv)}
                cur['tiers'] = t
            elif k in d and k != 'tiers':
                if k == 'currency':
                    cur[k] = str(d[k])[:3].upper()
                elif _num(d[k]):
                    cur[k] = float(d[k])
                else:
                    return Response({'detail': tr('Enter a number for {0}.', k)}, status=400)
        c.program = cur
        c.save(update_fields=['program'])
        return Response({'rates': PG.rates()})


def _num(v):
    try:
        return float(v) >= 0
    except (TypeError, ValueError):
        return False


class ConsoleReferrersView(ConsoleBase):
    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        qs = Referrer.objects.all()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(email__icontains=q) | Q(code__icontains=q) | Q(company__icontains=q))
        return Response({'referrers': [referrer_json(r) for r in qs[:500]]})

    def post(self, request):
        d = request.data
        name, email = _txt(d, 'name', 150), _txt(d, 'email', 254)
        if not name or '@' not in email:
            return Response({'detail': tr('Enter the name and a valid e-mail address.')}, status=400)
        code = _txt(d, 'code', 30).upper() or PG.new_code(name, Referrer)
        if Referrer.objects.filter(code__iexact=code).exists() or Partner.objects.filter(code__iexact=code).exists():
            return Response({'detail': tr('This code is taken.')}, status=409)
        r = Referrer.objects.create(name=name, email=email, mobile=_txt(d, 'mobile', 30), company=_txt(d, 'company', 150), code=code,
                                    payout_details=_txt(d, 'payout_details', 1000), vat_trn=_txt(d, 'vat_trn', 20), notes=_txt(d, 'notes', 2000),
                                    accepted_terms_at=timezone.now() if d.get('accepted_terms') else None)
        if d.get('send_code'):
            send_code(r)
        return Response(referrer_json(r), status=201)


def send_code(r):
    from .approvals import _send
    host = getattr(settings, 'ZEO_PUBLIC_URL', '') or ''
    return _send([r.email], tr('Your ZEO Books referral link'),
                 tr('Hello {0},\n\nYour referral code is {1}. Share this link: {2}/signup?ref={1}\n\nWhen a company you refer becomes a paying '
                    'ZEO Books customer you earn a share of its first year. Terms: Adept Business Solution – www.adept-sol.com, '
                    'info@adept-sol.com, +971 55 890 9733.', r.name, r.code, host.rstrip('/')))


class ConsoleReferrerView(ConsoleBase):
    def patch(self, request, pk):
        r = Referrer.objects.filter(pk=pk).first()
        if r is None:
            return Response({'detail': tr('Not found.')}, status=404)
        d = request.data
        for k, n in (('name', 150), ('mobile', 30), ('company', 150), ('payout_details', 1000), ('vat_trn', 20), ('notes', 2000)):
            if k in d:
                setattr(r, k, _txt(d, k, n))
        if 'email' in d and '@' in str(d['email']):
            r.email = _txt(d, 'email', 254)
        if 'active' in d:
            r.active = bool(d['active'])
        r.save()
        if d.get('send_code'):
            send_code(r)
        return Response(referrer_json(r))


class ConsolePartnersView(ConsoleBase):
    def get(self, request):
        st = request.query_params.get('state') or ''
        qs = Partner.objects.all()
        if st:
            qs = qs.filter(state=st)
        return Response({'partners': [partner_json(p) for p in qs[:500]]})

    def post(self, request):
        """Adept adds a partner (approved at once when approve=true)"""
        p, bad = _partner_from(request.data)
        if bad:
            return bad
        if request.data.get('approve'):
            _approve(p, request.user)
        return Response(partner_json(p, full=True), status=201)


def _partner_from(d):
    name, email = _txt(d, 'name', 150), _txt(d, 'email', 254)
    if not name or '@' not in email:
        return None, Response({'detail': tr('Enter the company name and a valid e-mail address.')}, status=400)
    code = PG.new_code(name, Partner)
    while Referrer.objects.filter(code__iexact=code).exists():
        code = PG.new_code(name + 'P', Partner)
    way = d.get('way') if d.get('way') in ('referral', 'resell', 'both') else 'referral'
    p = Partner.objects.create(name=name, email=email, trade_licence=_txt(d, 'trade_licence', 60), vat_trn=_txt(d, 'vat_trn', 20),
                               licence_expiry=_date(d.get('licence_expiry')), contact_name=_txt(d, 'contact_name', 150), mobile=_txt(d, 'mobile', 30),
                               areas=_txt(d, 'areas'), segments=_txt(d, 'segments'), consultants=_int(d.get('consultants')),
                               expected_customers=_int(d.get('expected_customers')), way=way, references=_txt(d, 'references', 2000), code=code,
                               payout_details=_txt(d, 'payout_details', 1000))
    return p, None


def _int(v):
    try:
        return max(0, min(int(v), 32000))
    except (TypeError, ValueError):
        return 0


def _date(v):
    from datetime import date
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _approve(p, by):
    from UserManagement.models import CustomUser
    p.state, p.approved_at, p.approved_by = 'approved', timezone.now(), by
    p.save(update_fields=['state', 'approved_at', 'approved_by'])
    u = CustomUser.objects.filter(email__iexact=p.email).first()
    if u is not None:
        p.users.add(u)
    from .approvals import _send
    host = (getattr(settings, 'ZEO_PUBLIC_URL', '') or '').rstrip('/')
    _send([p.email], tr('Welcome to the ZEO Books Partner Program'),
          tr('Hello {0},\n\nYour partner application is approved. Your partner code is {1}; customers who sign up with {2}/signup?ref={1} are '
             'yours. Sign in to ZEO Books with this e-mail address and open Partner portal to register deals and follow your customers and '
             'earnings.\n\nAdept Business Solution – www.adept-sol.com, info@adept-sol.com, +971 55 890 9733', p.contact_name or p.name, p.code, host))


class ConsolePartnerView(ConsoleBase):
    def get(self, request, pk):
        p = Partner.objects.filter(pk=pk).first()
        if p is None:
            return Response({'detail': tr('Not found.')}, status=404)
        return Response(partner_json(p, full=True))

    def post(self, request, pk):
        """{action: approve | decline | end | certify | tier, tier?: registered|silver|gold, email?: add a portal user}"""
        p = Partner.objects.filter(pk=pk).first()
        if p is None:
            return Response({'detail': tr('Not found.')}, status=404)
        a = request.data.get('action')
        if a == 'approve':
            _approve(p, request.user)
        elif a == 'decline':
            p.state = 'declined'
            p.save(update_fields=['state'])
        elif a == 'end':
            p.state = 'ended'
            p.save(update_fields=['state'])
        elif a == 'certify':
            p.certified, p.certified_on = True, _today()
            p.save(update_fields=['certified', 'certified_on'])
        elif a == 'tier' and request.data.get('tier') in dict(Partner.TIERS):
            p.tier, p.tier_reviewed_on = request.data['tier'], _today()
            p.save(update_fields=['tier', 'tier_reviewed_on'])
        elif a == 'user':
            from UserManagement.models import CustomUser
            u = CustomUser.objects.filter(email__iexact=_txt(request.data, 'email', 254)).first()
            if u is None:
                return Response({'detail': tr('No login with this e-mail – the person signs up first (a free trial is fine).')}, status=404)
            p.users.add(u)
        elif a == 'edit':
            d = request.data
            for k, n in (('contact_name', 150), ('mobile', 30), ('areas', 300), ('segments', 300), ('payout_details', 1000), ('notes', 2000),
                         ('vat_trn', 20), ('trade_licence', 60)):
                if k in d:
                    setattr(p, k, _txt(d, k, n))
            p.save()
        else:
            return Response({'detail': tr('Unknown action.')}, status=400)
        return Response(partner_json(p, full=True))


class ConsoleDealsView(ConsoleBase):
    def get(self, request):
        st = request.query_params.get('state') or ''
        qs = DealRegistration.objects.select_related('partner')
        if st:
            qs = qs.filter(state=st)
        return Response({'deals': [deal_json(d) for d in qs[:500]]})


class ConsoleDealView(ConsoleBase):
    def post(self, request, pk):
        """{action: confirm | decline, note?}"""
        d = DealRegistration.objects.select_related('partner').filter(pk=pk).first()
        if d is None:
            return Response({'detail': tr('Not found.')}, status=404)
        a = request.data.get('action')
        if a not in ('confirm', 'decline') or d.state != 'waiting':
            return Response({'detail': tr('Only a waiting registration can be confirmed or declined.')}, status=400)
        d.state = 'confirmed' if a == 'confirm' else 'declined'
        d.decided_at, d.decided_by = timezone.now(), request.user
        d.note = _txt(request.data, 'note', 1000) or d.note
        if a == 'confirm':
            d.expires = _today() + timedelta(days=int(PG.rates()['deal_days']))
        d.save()
        from .approvals import _send
        _send([d.partner.email], tr('Deal registration {0}: {1}', d.company_name, tr('confirmed') if a == 'confirm' else tr('declined')),
              tr('Your registration of {0} is {1}.', d.company_name, tr('confirmed until {0}', d.expires) if a == 'confirm' else tr('declined'))
              + (f'\n\n{d.note}' if d.note else ''))
        return Response(deal_json(d))


class ConsoleEarningsView(ConsoleBase):
    def get(self, request):
        PG.refresh()
        st = request.query_params.get('state') or ''
        qs = Earning.objects.select_related('account', 'invoice', 'partner', 'referrer')
        if st:
            qs = qs.filter(state=st)
        return Response({'statements': PG.statements(), 'lines': [dict(PG.line_json(e), payee=(e.partner or e.referrer).name) for e in qs[:1000]],
                         'payout_min': PG.rates()['payout_min']})

    def post(self, request):
        """{ids: [line ids], paid_on, ref} – the lines paid out"""
        ids = [int(x) for x in (request.data.get('ids') or []) if str(x).isdigit()]
        on = _date(request.data.get('paid_on')) or _today()
        if not ids:
            return Response({'detail': tr('Choose the lines that were paid.')}, status=400)
        n = PG.mark_lines_paid(ids, on, _txt(request.data, 'ref', 80), request.user)
        return Response({'paid': n, 'statements': PG.statements()})


class ConsoleStatementView(ConsoleBase):
    """GET ?payee=p12|r5&state=ready|paid – one payee's statement as Excel; POST {payee} – e-mail it to the payee"""
    def _lines(self, request, key):
        st = request.query_params.get('state') or request.data.get('state') or 'ready'
        kind, pk = key[:1], int(key[1:] or 0)
        qs = Earning.objects.filter(state=st).select_related('account', 'invoice')
        qs = qs.filter(partner_id=pk) if kind == 'p' else qs.filter(referrer_id=pk)
        who = (Partner if kind == 'p' else Referrer).objects.filter(pk=pk).first()
        return who, list(qs.order_by('created_at'))

    def get(self, request):
        key = request.query_params.get('payee') or ''
        if not re.fullmatch(r'[pr]\d+', key):
            return Response({'detail': tr('Not found.')}, status=404)
        who, lines = self._lines(request, key)
        if who is None:
            return Response({'detail': tr('Not found.')}, status=404)
        return _statement_xlsx(who, lines)

    def post(self, request):
        key = str(request.data.get('payee') or '')
        if not re.fullmatch(r'[pr]\d+', key):
            return Response({'detail': tr('Not found.')}, status=404)
        who, lines = self._lines(request, key)
        if who is None:
            return Response({'detail': tr('Not found.')}, status=404)
        total = sum((e.amount for e in lines), Decimal(0))
        body = tr('Hello {0},\n\nYour ZEO Books statement:\n\n', who.name) + '\n'.join(
            f'{e.created_at:%Y-%m} · {e.account.name} · invoice {e.invoice.number if e.invoice_id else "-"} · {e.base} × {e.rate}% = {e.amount} {e.currency}'
            for e in lines) + f'\n\nTotal: {total}\n\n' + tr('VAT-registered partners: please send your tax invoice for this amount to Adept.') + \
            '\n\nAdept Business Solution – www.adept-sol.com, info@adept-sol.com, +971 55 890 9733'
        from .approvals import _send
        if not _send([who.email], tr('Your ZEO Books statement'), body):
            return Response({'detail': tr('The e-mail could not be sent – check the e-mail settings of the server.')}, status=502)
        return Response({'sent': True, 'lines': len(lines), 'total': str(total)})


def _statement_xlsx(who, lines):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    import io
    wb = Workbook()
    ws = wb.active
    ws.title = 'Statement'
    ws.append([f'ZEO Books – statement for {who.name}'])
    ws['A1'].font = Font(bold=True, size=13)
    ws.append([f'Code {who.code} · {who.email} · {_today()}'])
    ws.append([])
    ws.append(['Month', 'Customer', 'Invoice', 'Paid on', 'Paid amount (excl. VAT)', 'Rate %', 'Earned', 'Kind', 'Status', 'Note'])
    for c in ws[4]:
        c.font = Font(bold=True)
    tot = Decimal(0)
    for e in lines:
        ws.append([f'{e.created_at:%Y-%m}', e.account.name, e.invoice.number if e.invoice_id else '', e.invoice.paid_on if e.invoice_id else None,
                   float(e.base), float(e.rate), float(e.amount), e.get_kind_display(), e.get_state_display(), e.note])
        tot += e.amount
    ws.append([])
    ws.append(['', '', '', '', '', 'Total', float(tot)])
    ws.cell(ws.max_row, 6).font = Font(bold=True)
    ws.append([])
    ws.append(['Adept Business Solution – www.adept-sol.com · info@adept-sol.com · +971 55 890 9733'])
    for col, w in zip('ABCDEFGHIJ', (10, 30, 16, 12, 22, 8, 12, 26, 14, 30)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    r = HttpResponse(buf.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    r['Content-Disposition'] = f'attachment; filename="zeo-statement-{who.code}-{_today()}.xlsx"'
    return r


class ConsoleSourceView(ConsoleBase):
    """POST {code} – Adept links a customer to a referrer or a partner (or {code: ''} unlinks it)"""
    def post(self, request, pk):
        acc = Account.objects.filter(pk=pk).first()
        if acc is None:
            return Response({'detail': tr('Not found.')}, status=404)
        code = _txt(request.data, 'code', 30)
        if not code:
            acc.referrer = acc.partner = None
            acc.ref_code, acc.ref_at = '', None
            acc.save(update_fields=['referrer', 'partner', 'ref_code', 'ref_at'])
            S.event(acc, 'program', 'Referrer / partner removed by Adept', request.user)
            return Response(diagnose(acc))
        ref, partner = PG.find_code(code)
        if ref is None and partner is None:
            return Response({'detail': tr('No active referrer or approved partner has this code.')}, status=404)
        acc.referrer, acc.partner = (None, partner) if partner else (ref, None)
        acc.ref_code, acc.ref_at = code.upper(), timezone.now()
        acc.save(update_fields=['referrer', 'partner', 'ref_code', 'ref_at'])
        S.event(acc, 'program', f'Linked by Adept to {(partner or ref).name} ({code.upper()})', request.user)
        return Response(diagnose(acc))


class ConsoleInvoiceVoidView(ConsoleBase):
    """POST – void / refund an invoice: its waiting rewards and margins are cancelled, paid ones clawed back"""
    def post(self, request, pk):
        inv = Invoice.objects.select_related('account').filter(pk=pk).first()
        if inv is None:
            return Response({'detail': tr('Not found.')}, status=404)
        if inv.state == 'void':
            return Response({'detail': tr('The invoice is void already.')}, status=400)
        inv.state = 'void'
        inv.note = (f'Void {_today()} – {_txt(request.data, "reason", 200)}. ' + (inv.note or ''))[:255]
        inv.save(update_fields=['state', 'note'])
        PG.on_invoice_void(inv, request.user, note=f'Invoice {inv.number} void / refunded')
        S.event(inv.account, 'invoice', f'Invoice {inv.number} void / refunded', request.user, invoice=inv.pk)
        return Response(account_json(Account.objects.get(pk=inv.account_id), full=True))


# ------------------------------------------------------------------ public: become a referrer, apply as a partner
def _limited(request, key, n=5):
    ip = (request.META.get('HTTP_X_FORWARDED_FOR') or request.META.get('REMOTE_ADDR') or '').split(',')[0].strip()
    k = f'zeo:cloud:{key}:{ip}'
    c = cache.get(k) or 0
    if c >= n:
        return True
    cache.set(k, c + 1, 3600)
    return False


class ReferrerJoinView(APIView):
    """POST {name, email, mobile, company?, payout_details?, accepted_terms: true} – anyone may become a referrer; the code is e-mailed"""
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if not S.cloud_on():
            return Response({'detail': tr('Not available.')}, status=404)
        if _limited(request, 'refjoin'):
            return Response({'detail': tr('Too many requests – try again in an hour.')}, status=429)
        d = request.data
        if not d.get('accepted_terms'):
            return Response({'detail': tr('Accept the referral terms.')}, status=400)
        name, email = _txt(d, 'name', 150), _txt(d, 'email', 254)
        if not name or '@' not in email:
            return Response({'detail': tr('Enter your name and a valid e-mail address.')}, status=400)
        r = Referrer.objects.filter(email__iexact=email).first()
        if r is None:
            r = Referrer.objects.create(name=name, email=email, mobile=_txt(d, 'mobile', 30), company=_txt(d, 'company', 150),
                                        code=PG.new_code(name, Referrer), payout_details=_txt(d, 'payout_details', 1000),
                                        accepted_terms_at=timezone.now())
            try:
                from . import alerts
                alerts.send('signup', f'New referrer – {name}', f'{name} <{email}> joined Refer & Earn (code {r.code}).')
            except Exception:   # noqa: BLE001
                pass
        send_code(r)   # the code goes to the e-mail address only (no code shown to whoever typed the address)
        return Response({'sent': True, 'message': tr('Your referral link is on its way to {0}.', email)}, status=201)


class PartnerApplyView(APIView):
    """POST the partner application (SOP section 8) – Adept reviews it in the console"""
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if not S.cloud_on():
            return Response({'detail': tr('Not available.')}, status=404)
        if _limited(request, 'papply', 3):
            return Response({'detail': tr('Too many requests – try again in an hour.')}, status=429)
        p, bad = _partner_from(request.data)
        if bad:
            return bad
        try:
            from . import alerts
            alerts.send('signup', f'Partner application – {p.name}', f'{p.name} ({p.contact_name}, {p.email}, {p.mobile}) applied to the Partner '
                        f'Program.\nAreas: {p.areas}\nSegments: {p.segments}\nExpected customers: {p.expected_customers}\n\nControl console › Partners.')
        except Exception:   # noqa: BLE001
            pass
        return Response({'received': True, 'message': tr('Thank you – Adept reviews your application within 5 working days.')}, status=201)


# ------------------------------------------------------------------ the partner portal (a partner's own logins)
class PartnerPortalView(APIView):
    permission_classes = [IsAuthenticated]

    def partner(self, request):
        return Partner.objects.filter(users=request.user, state='approved').first()

    def get(self, request):
        p = self.partner(request)
        if p is None:
            return Response({'detail': tr('This login is not a partner login.')}, status=404)
        PG.refresh()
        today = _today()
        out = partner_json(p, full=True)
        for k in ('payout_details', 'notes', 'references'):
            out.pop(k, None)
        accs = p.accounts.select_related('plan')
        out['trials_ending'] = [{'name': a.name, 'trial_ends': _iso(a.trial_ends)} for a in accs.filter(state='trial', trial_ends__lte=today + timedelta(days=7))]
        out['renewals_due'] = [{'name': a.name, 'renews_on': _iso(a.renews_on)} for a in accs.filter(state='active', renews_on__lte=today + timedelta(days=60))]
        out['earnings'] = [PG.line_json(e) for e in p.earnings.select_related('account', 'invoice')[:300]]
        out['rates'] = {'tier': p.get_tier_display(), **PG.rates()['tiers'].get(p.tier, {})}
        return Response(out)

    def post(self, request):
        """register a deal: {company_name, domain?, trade_licence?, contact_name, email, phone, apps[], plan}"""
        p = self.partner(request)
        if p is None:
            return Response({'detail': tr('This login is not a partner login.')}, status=404)
        d = request.data
        name = _txt(d, 'company_name', 200)
        if not name:
            return Response({'detail': tr('Enter the company name.')}, status=400)
        dom = (_txt(d, 'domain', 120) or PG.domain_of(_txt(d, 'email', 254))).lower()
        reg = DealRegistration(partner=p, company_name=name, domain=dom, trade_licence=_txt(d, 'trade_licence', 60),
                               contact_name=_txt(d, 'contact_name', 150), email=_txt(d, 'email', 254), phone=_txt(d, 'phone', 30),
                               apps=[a for a in (d.get('apps') or []) if isinstance(a, str)][:20], plan=_txt(d, 'plan', 20))
        clash = deal_clash(reg)
        reg.save()
        try:
            from . import alerts
            alerts.send('signup', f'Deal registration – {p.name}: {name}', f'{p.name} registered {name} ({reg.contact_name}, {reg.email}).'
                        + (f'\nCheck: {"; ".join(clash)}' if clash else '') + '\n\nControl console › Partners › Deal registrations.')
        except Exception:   # noqa: BLE001
            pass
        return Response(deal_json(reg), status=201)
