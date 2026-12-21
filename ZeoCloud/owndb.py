"""v1.24.0 – own databases for Premium accounts and the Move tool.

- create_own_db(account)        a new PostgreSQL database for the account: the shared tables (structure), the masters
                                (countries, currencies …), the account's users and the migration history.
- move(company, target)         one company between the main database ('') and an own database (key), either way:
                                copy (pg_dump / pg_restore), checks (tables, rows, sequences), switch, old copy kept 7 days.
- move_back(job)                roll back a move: the company goes back where it came from, with its current data.
- sync_shared(key)              the shared rows an own database needs (masters, content types, users) – after updates.
- migrate_all()                 shared and company migrations in every database (cloud_migrate).

Shared tables (users, companies, accounts …) are always read and written in the main database (dbrouting). An own
database keeps a copy only of the rows its company tables point to, so that their foreign keys hold.
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import contextlib
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import timedelta

from django.conf import settings
from django.db import connections, close_old_connections
from django.utils import timezone

from . import dbrouting
from .models import Account, AccountCompany, DatabaseServer, MoveJob, PlatformAdmin

log = logging.getLogger(__name__)
KEEP_DAYS = 7
RETIRED_DAYS = 30   # v1.67.1 (companies) a removed / deleted own database is dropped 30 days later (was right after the old copies, "7 days")
CONTROL = 'control'
SAFE = re.compile(r'^[a-z_][a-z0-9_]{0,62}$')


class MoveError(Exception):
    pass


# ---------------------------------------------------------------- connections
def conn(key):
    """Connection on the public schema of a database: '' / 'control' = main, otherwise the own database."""
    if not key or key == CONTROL:
        c = connections[CONTROL]
        c.set_schema_to_public()
        return c
    return dbrouting.ensure_alias(key)


def _params(key):
    main = connections['default']._zeo_main
    if not key or key == CONTROL:
        p = dict(main)
    else:
        p = dbrouting.params_of(key, main)
        if not p:
            raise MoveError(f'Database {key} is not registered.')
    return p


def _pg_args(p):
    a = []
    if p.get('HOST'):
        a += ['-h', str(p['HOST'])]
    if p.get('PORT'):
        a += ['-p', str(p['PORT'])]
    if p.get('USER'):
        a += ['-U', str(p['USER'])]
    return a


def _pg_env(p):
    e = dict(os.environ)
    if p.get('PASSWORD'):
        e['PGPASSWORD'] = str(p['PASSWORD'])
    return e


def _run(cmd, p, stdin=None, timeout=3600):
    r = subprocess.run(cmd, env=_pg_env(p), stdin=stdin, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise MoveError(f'{os.path.basename(cmd[0])} failed: {(r.stderr or r.stdout).strip()[:800]}')
    return r


def _tool(name):
    for d in (getattr(settings, 'ZEO_PG_BIN', ''), '/usr/lib/postgresql/16/bin', '/usr/bin', '/usr/local/bin'):
        if d and os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return name


def schema_exists(key, schema):
    with conn(key).cursor() as cur:
        cur.execute('SELECT 1 FROM pg_namespace WHERE nspname = %s', [schema])
        return cur.fetchone() is not None


def where_is(schema):
    """'' (main) or the own database key the registry gives for a schema."""
    link = AccountCompany.objects.filter(company__schema_name=schema).first()
    return (link.db_alias or '') if link else ''


# ---------------------------------------------------------------- shared rows
def _replica_tables(initial=False):
    """Shared tables that company tables point to: masters and content types (all rows). The migration history only
    when the database is made (its tables are a copy of the main database's at that moment); later the own database
    keeps its own history (cloud_migrate)."""
    from django.apps import apps
    out = ['django_content_type'] + (['django_migrations'] if initial else [])
    for m in apps.get_app_config('Core').get_models():
        out.append(m._meta.db_table)
    return out


def _copy_rows(src, dst, table, where='', params=None):
    """Insert or update every row of a table from src into dst (same columns, same ids)."""
    with src.cursor() as cur:
        cur.execute('SELECT a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace '
                    "WHERE n.nspname = 'public' AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum", [table])
        cols = [r[0] for r in cur.fetchall()]
        if not cols:
            return 0
        cur.execute(f'SELECT {", ".join(chr(34) + c + chr(34) for c in cols)} FROM public."{table}" {where}', params or [])
        rows = cur.fetchall()
    if not rows:
        return 0
    with dst.cursor() as cur:
        cur.execute('SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) '
                    'WHERE i.indrelid = %s::regclass AND i.indisprimary', [f'public."{table}"'])
        pk = [r[0] for r in cur.fetchall()]
        qc = ', '.join(f'"{c}"' for c in cols)
        upd = ', '.join(f'"{c}" = EXCLUDED."{c}"' for c in cols if c not in pk)
        conflict = f'ON CONFLICT ({", ".join(chr(34) + c + chr(34) for c in pk)}) DO ' + (f'UPDATE SET {upd}' if upd else 'NOTHING') if pk else ''
        from psycopg2.extras import execute_values
        execute_values(cur, f'INSERT INTO public."{table}" ({qc}) VALUES %s {conflict}', rows, page_size=500)
        if pk == ['id']:   # numbering of the copy follows (django_migrations gets new rows in the own database)
            cur.execute(f"SELECT setval(pg_get_serial_sequence('public.\"{table}\"', 'id'), GREATEST((SELECT max(id) FROM public.\"{table}\"), 1))")
    return len(rows)


def users_for(key):
    """Ids of the users an own database needs: members of its companies, the owners, Adept staff."""
    from UserManagement.models import CustomUser
    comp_ids = list(AccountCompany.objects.filter(db_alias=key).values_list('company_id', flat=True))
    ids = set(CustomUser.objects.using(CONTROL).filter(tenants__id__in=comp_ids).values_list('id', flat=True)) if comp_ids else set()
    srv = DatabaseServer.objects.filter(key=key).select_related('account').first()
    if srv and srv.account and srv.account.owner_id:
        ids.add(srv.account.owner_id)
    ids |= set(PlatformAdmin.objects.values_list('user_id', flat=True))
    return sorted(ids)


def shared_refs(key, schema):
    """v1.106.17 (move test) – {(shared table, column): ids} the company's rows point to: every foreign key from the company's
    tables into the shared tables of the main database (users – also former users no longer in the company –, roles …).
    The own database needs those rows before the company's data is restored there, or the restore stops on the first
    foreign key (a record still assigned to a user who has left the company)."""
    if not SAFE.match(schema):
        return {}
    out = {}
    with conn(key).cursor() as cur:
        cur.execute("""SELECT ct.relname, a.attname, cf.relname, af.attname
                         FROM pg_constraint c
                         JOIN pg_class ct ON ct.oid = c.conrelid JOIN pg_namespace nt ON nt.oid = ct.relnamespace
                         JOIN pg_class cf ON cf.oid = c.confrelid JOIN pg_namespace nf ON nf.oid = cf.relnamespace
                         JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                         JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = c.confkey[1]
                        WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1 AND nt.nspname = %s AND nf.nspname = 'public'""", [schema])
        fks = cur.fetchall()
        for table, col, ref, refcol in fks:
            cur.execute(f'SELECT DISTINCT "{col}" FROM "{schema}"."{table}" WHERE "{col}" IS NOT NULL')
            ids = {r[0] for r in cur.fetchall()}
            if ids:
                out.setdefault((ref, refcol), set()).update(ids)
    return out


def copy_shared_refs(src, dst, schema):
    """Copy into dst the shared rows the company in src points to (see shared_refs). Returns {table: rows}."""
    done = {}
    full = set(_replica_tables(initial=True))
    for (table, col), ids in sorted(shared_refs(src, schema).items()):
        if table in full:   # copied whole already (masters, content types)
            continue
        done[table] = done.get(table, 0) + _copy_rows(conn(CONTROL), conn(dst), table, f'WHERE "{col}" = ANY(%s)', [sorted(ids)])
    return done


def sync_shared(key, users=True, initial=False, progress=None):
    """Bring the copies of the shared rows in an own database up to date. Returns {table: rows}.
    progress(i, n): v1.62.1 – called after each table (the % of a database job)."""
    src, dst = conn(CONTROL), conn(key)
    done = {}
    tables = _replica_tables(initial)
    n = len(tables) + (1 if users else 0)
    for i, t in enumerate(tables):
        try:
            done[t] = _copy_rows(src, dst, t)
        except Exception as e:          # a table missing on one side (before migrate) – report, go on
            log.warning('sync %s.%s: %s', key, t, e)
            done[t] = f'error: {e}'[:120]
        if progress:
            progress(i + 1, n)
    if users:
        ids = users_for(key)
        done['UserManagement_customuser'] = _copy_rows(src, dst, 'UserManagement_customuser', 'WHERE id = ANY(%s)', [ids]) if ids else 0
    return done


def push_user(user_id, keys=None):
    """A user was saved in the main database: refresh the copy in every own database that has (or needs) it.
    keys: own databases that need the user now (a company there was just given to the user)."""
    for srv in DatabaseServer.objects.filter(state='ready'):
        try:
            if (keys and srv.key in keys) or user_id in users_for(srv.key):
                _copy_rows(conn(CONTROL), conn(srv.key), 'UserManagement_customuser', 'WHERE id = %s', [user_id])
        except Exception:
            log.exception('push user %s to %s', user_id, srv.key)


def push_row(model, pk):
    t = model._meta.db_table
    for srv in DatabaseServer.objects.filter(state='ready'):
        try:
            _copy_rows(conn(CONTROL), conn(srv.key), t, 'WHERE id = %s', [pk])
        except Exception:
            log.exception('push %s %s to %s', t, pk, srv.key)


# ---------------------------------------------------------------- own database
def db_name_for(account, n=1):
    base = re.sub(r'[^a-z0-9_]', '_', str(connections[CONTROL].settings_dict['NAME']).lower())
    return (f'{base}_acc{account.id}' + (f'_{n}' if n > 1 else ''))[:63]


def databases_of(account, include_retired=False):
    """v1.26.0: the own databases of an account (the default one – Account.db_alias – first)."""
    qs = DatabaseServer.objects.filter(account=account)
    if not include_retired:
        qs = qs.exclude(state='retired')
    return sorted(qs, key=lambda d: (d.key != account.db_alias, d.created_at))


def _next_key(account):
    """acc12 for the first database of account 12, then acc12_2, acc12_3 …
    v1.67.1 (companies): a retired key is NOT used again – a retired database is kept 30 days for a restore (before, a new
    database took the key of a removed one and so its PostgreSQL database too). The row goes when the database is dropped."""
    n = 1
    while True:
        key = f'acc{account.id}' + (f'_{n}' if n > 1 else '')
        srv = DatabaseServer.objects.filter(key=key).first()
        if srv is None and not _pg_db_exists(db_name_for(account, n)):
            return key, n
        n += 1


def _pg_db_exists(name):
    try:
        with conn(CONTROL).cursor() as cur:
            cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', [name])
            return cur.fetchone() is not None
    except Exception:
        return False


# v1.62.1 the steps of a new database (the % of Add database, and the first part of Duplicate database)
CREATE_PLAN = [('db', 'Creating the database', 8), ('structure', 'Copying the structure of the shared tables', 52),
               ('shared', 'Copying users and masters', 40)]


class _NoSteps:
    def begin(self, key, detail='', **kw):
        pass

    def sub(self, fraction, detail=None, **kw):
        pass

    def part(self, lo, hi):
        return self


def _part(P, lo, hi):
    """lo–hi of the current step of P (a Progress, _Steps or _NoSteps) as a target with .sub()."""
    if hasattr(P, 'part'):
        return P.part(lo, hi)
    from ZeoApps.job_progress import Share
    return Share(P, lo, hi)


class _Part:
    def __init__(self, steps, lo, hi):
        self.steps, self.lo, self.hi = steps, lo, hi

    def sub(self, fraction, detail=None, **kw):
        self.steps.sub(self.lo + (self.hi - self.lo) * max(0.0, min(1.0, float(fraction))), detail)


class _Steps:
    """v1.62.1: the steps of create_own_db as parts of one step of a bigger job (Duplicate database): the parent shows
    the sub step as its detail."""

    def __init__(self, share, plan):
        tot = float(sum(w for _k, _l, w in plan)) or 1.0
        self.r, acc = {}, 0.0
        for k, l, w in plan:
            self.r[k] = (acc / tot, (acc + w) / tot, l)
            acc += w
        self.share, self.cur = share, plan[0][0]

    def begin(self, key, detail='', **kw):
        self.cur = key
        self.share.sub(self.r[key][0], self.r[key][2])

    def sub(self, fraction, detail=None, **kw):
        lo, hi, label = self.r[self.cur]
        self.share.sub(lo + (hi - lo) * max(0.0, min(1.0, float(fraction))), label)

    def part(self, lo, hi):
        return _Part(self, lo, hi)


def create_own_db(account, by=None, note='', new=False, label='', progress=None):
    """Create (or finish creating) an own database of an account. Returns the DatabaseServer.

    new=False: the account's default database (made when the account changes to Premium – as in 1.24.0).
    new=True (v1.26.0): one more database for the account (Settings → Subscription → Databases, or the console).
    progress (v1.62.1): a Progress with the steps of CREATE_PLAN (or _Steps inside a bigger job); None = not shown."""
    from . import services as S
    from ZeoApps.job_progress import timed_watch
    P = progress or _NoSteps()
    if new:
        key, n = _next_key(account)
    else:
        key = account.db_alias or f'acc{account.id}'
        n = int(key.rsplit('_', 1)[1]) if '_' in key and key.rsplit('_', 1)[1].isdigit() else 1
    srv, _ = DatabaseServer.objects.get_or_create(key=key, defaults={'account': account, 'name': db_name_for(account, n),
                                                                     'label': label or account.name, 'state': 'creating', 'note': note})
    if srv.state == 'ready':
        return srv
    if label:
        srv.label = label[:120]
    srv.state, srv.note = 'creating', note or ''
    if new and not srv.extra:   # v1.26.0 an extra database: its own subscription, starting with a 14-day trial
        srv.extra = True
    if new and not srv.trial_ends:   # a removed database added again keeps its old trial (no second trial)
        srv.trial_ends = _zt_today() + timedelta(days=S.DB_TRIAL_DAYS)
    srv.save(update_fields=['state', 'label', 'note', 'extra', 'trial_ends'])
    dbrouting.forget()
    try:
        main = _params(CONTROL)
        P.begin('db', ('PostgreSQL database {0}', [srv.name]))
        with timed_watch(P, 'createdb', 3, ('PostgreSQL database {0}', [srv.name])), conn(CONTROL).cursor() as cur:
            cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', [srv.name])
            if not cur.fetchone():
                cur.execute(f'CREATE DATABASE "{srv.name}"')
        own = dict(_params(key))
        psql, pg_dump = _tool('psql'), _tool('pg_dump')
        # structure of the shared tables (no rows – shared data stays in the main database)
        P.begin('structure', 'Reading the structure from the main database (no rows)')
        _run([psql, *_pg_args(own), '-d', srv.name, '-v', 'ON_ERROR_STOP=1', '-q', '-c', 'DROP SCHEMA IF EXISTS public CASCADE'], own)
        with tempfile.NamedTemporaryFile(suffix='.sql') as f:
            with timed_watch(_part(P, 0.0, 0.4), 'dbstruct_dump', 15, 'Reading the structure from the main database (no rows)'):
                _run([pg_dump, *_pg_args(main), '-d', main['NAME'], '--schema-only', '--no-owner', '--no-privileges',
                      '-n', 'public', *(['-n', 'extensions'] if schema_exists('', 'extensions') else []), '-f', f.name], main)
            P.sub(0.4, 'Making the tables in the new database')
            with timed_watch(_part(P, 0.4, 1.0), 'dbstruct_load', 6, 'Making the tables in the new database'):
                _run([psql, *_pg_args(own), '-d', srv.name, '-v', 'ON_ERROR_STOP=1', '-q', '-f', f.name], own)
        srv.state = 'ready'
        srv.save(update_fields=['state'])
        dbrouting.forget()
        P.begin('shared', 'Countries, currencies, users and the other shared rows')
        sync_shared(key, initial=True, progress=lambda i, n: P.sub(i / max(n, 1), ('{0} of {1} tables', [i, n])))
        # the first database is the default one – v1.106.16: not for a shared plan trying databases in its free trial (the main database
        # stays the default and the hosting stays shared; Create company asks where the company goes)
        if (not account.db_alias or not new) and (account.plan.hosting == 'own' or not new):
            account.hosting, account.db_alias = 'own', key
            account.save(update_fields=['hosting', 'db_alias'])
        S.event(account, 'database', f'Own database {srv.name} created' + (f' – {srv.label}' if new and srv.label else '')
                + (f' (extra database: trial until {srv.trial_ends}, then {S.db_price(srv) or "the price agreed"} a year)' if srv.extra else ''), by=by)
        if srv.extra:   # v1.26.0 Adept invoices each extra database
            to = getattr(settings, 'ZEO_CLOUD_ADMIN_EMAIL', '') or ''
            if to:
                try:
                    from django.core.mail import send_mail
                    send_mail(f'ZEO Cloud – extra database for {account.name}',
                              f'{account.name} ({account.owner_email}) added the database "{srv.label or srv.name}" ({srv.name}).\n'
                              f'Free trial until {srv.trial_ends}; after that it is read-only until it is marked paid in the console '
                              f'(customer → Databases → Paid until).', None, [to], fail_silently=True)
                except Exception:
                    log.exception('extra database mail')
        return srv
    except Exception as e:
        srv.state, srv.note = 'failed', f'{e}'[:2000]
        srv.save(update_fields=['state', 'note'])
        dbrouting.forget()
        raise


# ---------------------------------------------------------------- v1.62.1 Add database in the background, with progress
DBJOB = 'zeo:cloud:dbjob:{}'
CREATING = 'zeo:cloud:dbcreate:{}'   # account id → job id while a new database is being made


def _job_set(job, **kw):
    from django.core.cache import cache
    d = cache.get(DBJOB.format(job)) or {}
    d.update(kw)
    cache.set(DBJOB.format(job), d, 60 * 60 * 24)


def db_job_status(job):
    from django.core.cache import cache
    return cache.get(DBJOB.format(job))


def creating(account_id):
    """The job id of a new database still being made for the account, or ''."""
    from django.core.cache import cache
    j = cache.get(CREATING.format(account_id))
    st = db_job_status(j) if j else None
    return j if st and st.get('state') == 'running' else ''


def start_create_db(account, by=None, label=''):
    """One more, empty database (as create_own_db(new=True)) in a thread: returns a job id for db_job_status() – the
    screen shows what is being done, the % and the steps. The synchronous create_own_db stays for the console,
    the plan change and Duplicate database."""
    import uuid
    from django.core.cache import cache
    from ZeoApps.job_progress import Progress
    if creating(account.pk):
        raise MoveError('A database is already being created for this account.')
    job = uuid.uuid4().hex[:16]
    _job_set(job, kind='create', account=account.pk, label=label, key='', error='', by=getattr(by, 'pk', None))
    P = Progress(lambda **kw: _job_set(job, **kw), CREATE_PLAN)
    cache.set(CREATING.format(account.pk), job, 60 * 60 * 6)
    threading.Thread(target=_run_create_db, args=(job, account.pk, getattr(by, 'pk', None), label, P), daemon=True).start()
    return job


def _run_create_db(job, account_id, by_id, label, P):
    from django.core.cache import cache
    from UserManagement.models import CustomUser
    close_old_connections()
    try:
        account = Account.objects.get(pk=account_id)
        by = CustomUser.objects.filter(pk=by_id).first() if by_id else None
        srv = create_own_db(account, by=by, new=True, label=label, progress=P)
        cache.delete(f'zeo:cloud:usage:{account_id}')
        P.finish('done', key=srv.key, name=srv.name, label=srv.label)
    except Exception as e:
        log.exception('new database (job %s)', job)
        P.finish('failed', error=str(e)[:300])
    finally:
        cache.delete(CREATING.format(account_id))
        close_old_connections()


def forget_db(key):
    from django.core.cache import cache
    cache.delete(f'zeo:cloud:dbst:{key}')


def set_default_db(account, key, by=None):
    """v1.26.0: new companies of the account are made in this database."""
    from . import services as S
    srv = DatabaseServer.objects.filter(account=account, key=key, state='ready').first()
    if srv is None:
        raise MoveError('This database is not ready.')
    account.db_alias, account.hosting = key, 'own'
    account.save(update_fields=['db_alias', 'hosting'])
    S.event(account, 'database', f'Default database for new companies: {srv.label or srv.name}', by=by)
    return srv


def remove_db(account, key, by=None):
    """v1.26.0: an empty database that is not the default one is retired (dropped by the daily job after 30 days –
    v1.67.1 (companies), was 7). A database with companies: lifecycle.delete_database (backup, companies deleted)."""
    from . import services as S
    srv = DatabaseServer.objects.filter(account=account, key=key).exclude(state='retired').first()
    if srv is None:
        raise MoveError('Not found.')
    if key == account.db_alias:
        raise MoveError('This is the default database – make another one the default first.')
    if AccountCompany.objects.filter(db_alias=key).exclude(company__zeo_life__state='deleted').exists():
        raise MoveError('This database has companies – use Delete database (a backup is made and its companies are deleted with it).')
    if MoveJob.objects.filter(target=key, state__in=('waiting', 'running')).exists() or dup_running(key):
        raise MoveError('A copy or a move into this database is still running.')
    srv.state, srv.retired_on, srv.retired_by = 'retired', _zt_today(), by if getattr(by, 'pk', None) else None   # v1.67.1 (companies)
    srv.save(update_fields=['state', 'retired_on', 'retired_by'])
    dbrouting.forget()
    forget_db(key)
    S.event(account, 'database', f'Database removed – {srv.label or srv.name} (deleted after {RETIRED_DAYS} days)', by=by)
    return srv


# ---------------------------------------------------------------- v1.26.0 duplicate a whole database
DUP = 'zeo:cloud:dbdup:{}'


def _dup_set(job, **kw):
    """Progress of a database copy in the cache; while it runs, both databases point to the job (dup_running)."""
    from django.core.cache import cache
    d = cache.get(DUP.format(job)) or {}
    d.update(kw)
    cache.set(DUP.format(job), d, 60 * 60 * 24)
    for k in (d.get('source'), d.get('target')):
        if not k:
            continue
        if d.get('state') == 'running':
            cache.set(DUP.format('db:' + k), job, 60 * 60 * 6)
        else:
            cache.delete(DUP.format('db:' + k))


def dup_status(job):
    from django.core.cache import cache
    return cache.get(DUP.format(job))


def dup_running(key):
    from django.core.cache import cache
    j = cache.get(DUP.format('db:' + key))
    st = dup_status(j) if j else None
    return bool(st and st.get('state') == 'running')


DUP_CREATE, DUP_COMPANIES, DUP_FINISH = 12, 85, 3   # v1.62.1 weights of the % (the companies by their size)
DUP_COPY_PART = 0.75   # of one company: the copy (Duplicate company) – the rest is the move into the new database


def _dup_plan(rows):
    total = float(sum(r['size'] for r in rows)) or 1.0
    return ([('create', 'Creating the new database', DUP_CREATE)]
            + [(f"c{r['id']}", ('Copying {0}', [r['name']]), max(0.5, DUP_COMPANIES * r['size'] / total)) for r in rows]
            + [('finish', 'Finishing', DUP_FINISH)])


def start_duplicate_db(account, source_key, label, by=None, neutralize=False, suffix=''):
    """A new own database with a copy of every company of `source_key` (data, settings and users, like Duplicate
    company). Runs in the background: returns a job id for dup_status().

    v1.62.1: dup_status() also has the % (create the database, then one share per company – by its size – that moves
    with the duplicate-company progress and the move into the new database), what is being done now and the steps;
    every company row has its own percent."""
    import uuid
    from ZeoApps.job_progress import Progress, _schema_bytes
    src = DatabaseServer.objects.filter(account=account, key=source_key, state='ready').first()
    if src is None:
        raise MoveError('This database is not ready.')
    if dup_running(source_key):
        raise MoveError('This database is already being copied.')
    links = list(AccountCompany.objects.select_related('company').filter(account=account, db_alias=source_key, archived=False)
                 .exclude(company__zeo_life__state='deleted'))   # v1.67.1 (companies) a deleted company is not copied
    if not links:
        raise MoveError('This database has no companies to copy.')
    job = uuid.uuid4().hex[:16]
    suffix = (suffix or label or 'Copy').strip()[:30]
    rows = []
    for l in links:
        try:
            size = _schema_bytes(l.company.schema_name, source_key)
        except Exception:
            size = 0
        rows.append({'id': l.company_id, 'name': l.company.name, 'copy': f'{l.company.name} ({suffix})'[:100], 'state': 'waiting',
                     'error': '', 'percent': 0, 'size': max(size, 1024 * 1024)})
    _dup_set(job, state='running', step='Creating the new database', source=source_key, target='', label=label, account=account.id,
             companies=rows, error='', by=getattr(by, 'pk', None), neutralize=bool(neutralize), kind='duplicate')
    P = Progress(lambda **kw: _dup_set(job, **kw), _dup_plan(rows))
    threading.Thread(target=_run_duplicate_db, args=(job, account.id, source_key, label, getattr(by, 'pk', None), bool(neutralize), P),
                     daemon=True).start()
    return job


class _Row:
    """v1.62.1: lo–hi of one company of a database copy: its own percent in the companies list and the parent's %."""

    def __init__(self, P, rows, row, lo, hi, wrap=None):
        self.P, self.rows, self.row, self.lo, self.hi, self.wrap = P, rows, row, lo, hi, wrap

    def sub(self, fraction, detail=None, **kw):
        f = self.lo + (self.hi - self.lo) * max(0.0, min(1.0, float(fraction)))
        self.row['percent'] = max(self.row.get('percent') or 0, min(99, int(round(f * 100))))
        if detail is not None and self.wrap:
            detail = self.wrap(detail)
        self.P.sub(f, detail, companies=self.rows)


def _dup_probe(D, sub):
    """The duplicate-company job of one company, read every 1.5 s: (fraction, its detail)."""
    def probe(_secs):
        ds = D.status(sub) or {}
        if not ds.get('started'):
            return None
        d = (ds.get('detail_t') or ds.get('step_t') or ds.get('step') or '', ds.get('detail_p') or [])
        return (ds.get('percent') or 0) / 100.0, d
    return probe


def _run_duplicate_db(job, account_id, source_key, label, by_id, neutralize, P=None):
    from . import services as S
    from UserManagement.models import CustomUser, company as Company
    from ZeoApps import duplicate as D
    from ZeoApps.job_progress import Progress, Share, _Watch
    close_old_connections()
    st = dup_status(job) or {}
    rows = st.get('companies') or []
    if P is None:
        for r in rows:
            r.setdefault('size', 1024 * 1024)
        P = Progress(lambda **kw: _dup_set(job, **kw), _dup_plan(rows))
    try:
        account = Account.objects.get(pk=account_id)
        by = CustomUser.objects.filter(pk=by_id).first() if by_id else None
        P.begin('create', 'Creating the new database')
        srv = create_own_db(account, by=by, new=True, label=label or f'Copy of {DatabaseServer.objects.get(key=source_key).label}',
                            progress=_Steps(Share(P), CREATE_PLAN))
        P.set(target=srv.key)
        for row in rows:
            row['state'], row['percent'] = 'copying', 0
            P.begin(f"c{row['id']}", ('Copying every table and row of {0}', [row['name']]), companies=rows)
            try:
                comp = Company.objects.filter(pk=row['id']).first()
                if comp is None:
                    raise MoveError('The company no longer exists.')
                name, n = row['copy'], 2
                from .lifecycle import name_clash   # v1.67.1 (companies) unique within the account only
                while name_clash(name, account=account) is not None:
                    name = f"{row['copy'][:95]} {n}"
                    n += 1
                sub = f'{job}-{row["id"]}'
                schema = D.schema_for(name)
                D._set(sub, state='running', step=D.STEPS[0], schema=schema)
                # the duplicate-company job has its own % – it moves this company's share of the bar (1.5 s)
                with _Watch(_Row(P, rows, row, 0.0, DUP_COPY_PART), _dup_probe(D, sub), every=1.5):
                    D._run(sub, comp.pk, name, schema, neutralize, by_id or (account.owner_id or 0))   # copy next to the original
                close_old_connections()
                ds = D.status(sub) or {}
                if ds.get('state') != 'done' or not ds.get('company_id'):
                    raise MoveError(ds.get('error') or 'The copy failed.')
                new = Company.objects.get(pk=ds['company_id'])
                tail = _Row(P, rows, row, DUP_COPY_PART, 1.0, wrap=lambda d: ('Moving the copy to the new database – {0}', [d]))
                mv = start_move(new, srv.key, by=by, settle=0, run_now=True, account=account, progress=tail)   # then into the new database
                if mv.state != 'done':
                    raise MoveError(f'Copied, but not moved to the new database: {mv.error}'[:300])
                row.update(state='done', copy=name, copy_id=new.pk, percent=100)
            except Exception as e:
                log.exception('duplicate database %s: %s', source_key, row.get('name'))
                row.update(state='failed', error=str(e)[:300])
            P.set(companies=rows)
        failed = [r for r in rows if r['state'] != 'done']
        P.begin('finish', 'Noting the copy in the history')
        S.event(account, 'database', f'Database copied – {srv.label} ({len(rows) - len(failed)} of {len(rows)} compan{"y" if len(rows) == 1 else "ies"})', by=by, job=job)
        from django.core.cache import cache
        cache.delete(f'zeo:cloud:usage:{account.pk}')
        P.finish('done', failed=len(failed), companies=rows)
    except Exception as e:
        log.exception('duplicate database %s', source_key)
        P.finish('failed', error=str(e)[:300], companies=rows)
    finally:
        close_old_connections()


# ---------------------------------------------------------------- move
def _tables_and_rows(key, schema, progress=None):
    """{table: rows} and {sequence: last value} of one schema – the checks before the switch.
    progress(i, n): v1.62.1 – every 25 tables counted."""
    rows, seqs = {}, {}
    with conn(key).cursor() as cur:
        cur.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind IN ('r', 'p') ORDER BY 1", [schema])
        names = [t for (t,) in cur.fetchall()]
        for i, t in enumerate(names):
            cur.execute(f'SELECT count(*) FROM "{schema}"."{t}"')
            rows[t] = cur.fetchone()[0]
            if progress and (i % 25 == 24 or i == len(names) - 1):
                progress(i + 1, len(names))
        cur.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind = 'S' ORDER BY 1", [schema])
        for (s,) in cur.fetchall():
            cur.execute(f'SELECT last_value, is_called FROM "{schema}"."{s}"')
            seqs[s] = tuple(cur.fetchone())
    return rows, seqs


def _say(job, step, line=None):
    job.step = step[:120]
    if line or step:
        job.log = (job.log + f'{timezone.localtime():%H:%M:%S} {line or step}\n')[-20000:]
    job.save(update_fields=['step', 'log'])


# ---------------------------------------------------------------- v1.62.1 progress of a move (cache – MoveJob has no field for it)
MV = 'zeo:cloud:move:{}'


def _mv_set(job_id, **kw):
    from django.core.cache import cache
    d = cache.get(MV.format(job_id)) or {}
    d.update(kw)
    cache.set(MV.format(job_id), d, 60 * 60 * 24 * 3)


def move_progress(job_id):
    """{percent, step, detail, stages, started, elapsed, remaining …} of a move, or None (older moves, or after 3 days)."""
    from django.core.cache import cache
    from ZeoApps.job_progress import with_elapsed
    return with_elapsed(cache.get(MV.format(job_id)))


def _move_plan(dst, settle):
    plan = [('close', 'Closing the company for the move', 12 if settle else 2)]
    if dst:
        plan.append(('shared', 'Copying users and masters', 8))
    plan += [('copy', 'Copying the data', 55), ('check', 'Checking tables, rows and numbering', 13),
             ('switch', 'Switching to the new database', 12 if settle else 3)]
    return plan


def _wait(P, secs, detail):
    """time.sleep(secs) with the % of the current step moving each second."""
    t0 = time.time()
    while True:
        left = secs - (time.time() - t0)
        if left <= 0:
            break
        time.sleep(min(1.0, left))
        P.sub(min(1.0, (time.time() - t0) / secs), detail)


def start_move(company, target, by=None, settle=None, run_now=False, account=None, progress=None):
    """Queue (and start in a thread) the move of one company to target ('' = main database, or an own database key).
    progress (v1.62.1): a target with .sub(fraction, step) that follows this move (Duplicate database)."""
    link = AccountCompany.objects.select_related('account').filter(company=company).first()
    acc = account or (link.account if link else None)
    source = (link.db_alias or '') if link else ''
    if source == (target or ''):
        raise MoveError('The company is already there.')
    if MoveJob.objects.filter(schema=company.schema_name, state__in=('waiting', 'running')).exists():
        raise MoveError('This company is already being moved.')
    job = MoveJob.objects.create(account=acc, company=company, schema=company.schema_name, source=source, target=target or '',
                                 created_by=by if getattr(by, 'pk', None) else None)
    _mv_set(job.id, state='waiting', percent=0, step='Waiting', step_t='Waiting', step_p=[], detail='', stages=[
        dict(key=k, label=l, state='waiting', seconds=None) for k, l, _w in
        _move_plan(target or '', getattr(settings, 'ZEO_MOVE_SETTLE', 12) if settle is None else settle)])
    if run_now:
        run_move(job.id, settle=settle, own_thread=False, progress=progress)
        job.refresh_from_db()
    else:
        threading.Thread(target=run_move, args=(job.id,), kwargs={'settle': settle}, daemon=True).start()
    return job


def run_move(job_id, settle=None, own_thread=True, progress=None):
    from . import services as S
    from ZeoApps.job_progress import Progress
    if own_thread:
        close_old_connections()
    job = MoveJob.objects.get(pk=job_id)
    schema, src, dst = job.schema, job.source, job.target
    settle = getattr(settings, 'ZEO_MOVE_SETTLE', 12) if settle is None else settle
    link = AccountCompany.objects.filter(company__schema_name=schema).first()
    restored = renamed = False
    job.state, job.started_at = 'running', timezone.now()
    job.save(update_fields=['state', 'started_at'])
    seen = {}

    def setter(**kw):   # the move's own progress (cache), and the job that waits for it (Duplicate database)
        _mv_set(job_id, **kw)
        seen.update(kw)
        if progress is not None and 'percent' in kw:
            try:
                progress.sub((kw['percent'] or 0) / 100.0, seen.get('step_t') or seen.get('step') or '')
            except Exception:
                pass
    P = Progress(setter, _move_plan(dst, settle))
    try:
        if not SAFE.match(schema):
            raise MoveError('Unusual schema name – move it by hand.')
        if not link:
            raise MoveError('The company is not linked to an account.')
        if (link.db_alias or '') != src:
            raise MoveError('The company is not where the job expects it.')
        for k in (src, dst):
            if k and not DatabaseServer.objects.filter(key=k, state='ready').exists():
                raise MoveError(f'Database {k} is not ready.')
        if not schema_exists(src, schema):
            raise MoveError('The company data is not in the source database.')
        if schema_exists(dst, schema):
            raise MoveError('The target database already has a schema with this name.')

        _say(job, 'Closing the company for the move')
        P.begin('close', 'The users see "being moved – try again shortly"')
        link.moving = True
        link.save(update_fields=['moving'])
        S.forget(schema)
        if settle:
            _wait(P, settle, 'The users see "being moved – try again shortly"')   # every process sees "moving" (503) before the copy starts

        if dst:
            _say(job, 'Copying users and masters', f'shared rows → {dst}')
            P.begin('shared', 'Countries, currencies, users and the other shared rows')
            sync_shared(dst, progress=lambda i, n: P.sub(i / max(n, 1), ('{0} of {1} tables', [i, n])))
            ids = set(users_for(dst))
            from UserManagement.models import CustomUser
            ids |= set(CustomUser.objects.using(CONTROL).filter(tenants=link.company_id).values_list('id', flat=True))
            if ids:
                _copy_rows(conn(CONTROL), conn(dst), 'UserManagement_customuser', 'WHERE id = ANY(%s)', [sorted(ids)])
            # v1.106.17 every shared row the company's data points to – also users who have left the company and roles
            copy_shared_refs(src, dst, schema)

        _say(job, 'Copying the data')
        P.begin('copy', 'Copying every table and row (pg_dump / pg_restore)')
        ps, pd = _params(src), _params(dst)
        with tempfile.NamedTemporaryFile(suffix='.dump') as f:
            # one pg_dump and one pg_restore: their progress is not visible – estimated from the size and the last moves
            with P.copy(schema, 'Copying every table and row', db=src, kind='dump'):
                _run([_tool('pg_dump'), *_pg_args(ps), '-d', ps['NAME'], '-Fc', '-n', schema, '--no-owner', '--no-privileges', '-f', f.name], ps)
                restored = True
                _run([_tool('pg_restore'), *_pg_args(pd), '-d', pd['NAME'], '--no-owner', '--no-privileges', '--exit-on-error', f.name], pd)

        _say(job, 'Checking tables, rows and numbering')
        P.begin('check', 'Counting the rows in the old place')
        r1, s1 = _tables_and_rows(src, schema, progress=lambda i, n: P.sub(0.5 * i / max(n, 1), ('Counting the rows in the old place – {0} of {1} tables', [i, n])))
        r2, s2 = _tables_and_rows(dst, schema, progress=lambda i, n: P.sub(0.5 + 0.5 * i / max(n, 1), ('Counting the rows in the new place – {0} of {1} tables', [i, n])))
        if set(r1) != set(r2):
            raise MoveError(f'Tables differ: {sorted(set(r1) ^ set(r2))[:10]}')
        bad = [t for t in r1 if r1[t] != r2[t]]
        if bad:
            raise MoveError('Row counts differ: ' + ', '.join(f'{t} {r1[t]}→{r2[t]}' for t in bad[:10]))
        badseq = [s for s in s1 if s1[s] != s2.get(s)]
        if badseq:
            raise MoveError(f'Numbering differs: {badseq[:10]}')
        job.tables, job.rows = len(r1), sum(r1.values())
        _say(job, 'Switching to the new database', f'{job.tables} tables, {job.rows} rows, {len(s1)} sequences – same in both')
        P.begin('switch', ('{0} tables, {1} rows – the same in both', [job.tables, f'{job.rows:,}']), tables=job.tables, rows=job.rows)

        old = f'zmv_{_zt_today():%Y%m%d}_{schema}'[:63]
        n = 1
        while schema_exists(src, old):
            n += 1
            old = f'zmv{n}_{_zt_today():%Y%m%d}_{schema}'[:63]
        with conn(src).cursor() as cur:
            cur.execute(f'ALTER SCHEMA "{schema}" RENAME TO "{old}"')
        renamed = True
        link.db_alias = dst
        link.save(update_fields=['db_alias'])
        dbrouting.forget()
        S.forget(schema)
        if settle:
            _wait(P, settle, 'Every user now opens the company in the new place')   # every process now finds the company in the new database
        link.moving = False
        link.save(update_fields=['moving'])
        job.old_copy, job.keep_until = old, _zt_today() + timedelta(days=KEEP_DAYS)
        job.state, job.finished_at = 'done', timezone.now()
        job.save(update_fields=['old_copy', 'keep_until', 'state', 'finished_at', 'tables', 'rows'])
        _say(job, 'Done', f'old copy kept as {old} in {src or "the main database"} until {job.keep_until}')
        P.finish('done')
        if link.account_id:
            S.event(link.account, 'move', f'{link.company.name} moved to {dst or "the shared cloud"}', by=job.created_by,
                    job=job.id, tables=job.tables, rows=job.rows)
        if dst:
            sync_shared(dst)            # users of this company are now needed there for good
    except Exception as e:
        log.exception('move %s', schema)
        try:
            if renamed:
                # the switch failed half way: undo the rename, the company stays where it was
                with conn(src).cursor() as cur:
                    cur.execute(f'ALTER SCHEMA "{old}" RENAME TO "{schema}"')
                if link:
                    link.db_alias = src
                    link.save(update_fields=['db_alias'])
            if restored and schema_exists(dst, schema):
                with conn(dst).cursor() as cur:
                    cur.execute(f'DROP SCHEMA "{schema}" CASCADE')
        except Exception:
            log.exception('move clean-up %s', schema)
        if link:
            link.moving = False
            link.save(update_fields=['moving'])
        dbrouting.forget()
        S.forget(schema)
        job.state, job.error, job.finished_at = 'failed', str(e)[:2000], timezone.now()
        job.save(update_fields=['state', 'error', 'finished_at'])
        _say(job, 'Failed – the company stays where it was', str(e)[:300])
        P.finish('failed', error=str(e)[:300])
    finally:
        if own_thread:
            close_old_connections()


def move_back(job, by=None, settle=None, run_now=False):
    """Roll back a finished move: the company goes back to where it was, with its current data."""
    if job.state != 'done':
        raise MoveError('Only a finished move can be moved back.')
    if not job.company:
        raise MoveError('The company no longer exists.')
    from .models import AccountCompany as _AC   # v1.106.16 (console QA) only the company's last move can be moved back
    if (_AC.objects.filter(company_id=job.company_id).values_list('db_alias', flat=True).first() or '') != (job.target or ''):
        raise MoveError('The company has moved again since this move – move it from where it is now.')
    new = start_move(job.company, job.source, by=by, settle=settle, run_now=run_now, account=job.account)
    if new.state in ('waiting', 'running', 'done'):
        job.state = 'rolled_back'
        job.save(update_fields=['state'])
    return new


def drop_old_copies(today=None):
    """Old copies older than 7 days are removed (cloud_daily)."""
    today = today or _zt_today()
    out = []
    for job in MoveJob.objects.filter(state__in=('done', 'rolled_back')).exclude(old_copy='').filter(keep_until__lt=today):
        try:
            if schema_exists(job.source, job.old_copy):
                with conn(job.source).cursor() as cur:
                    cur.execute(f'DROP SCHEMA "{job.old_copy}" CASCADE')
            out.append(job.old_copy)
            job.old_copy = ''
            job.save(update_fields=['old_copy'])
        except Exception:
            log.exception('drop old copy %s', job.old_copy)
    return out


def retire_empty():
    """An own database without companies (the account left Premium) is retired: no longer used; dropped by cloud_daily
    once the old copies in it are past their 7 days."""
    for srv in DatabaseServer.objects.filter(state='ready'):
        # v1.26.0: an empty extra database of a Premium account stays (the owner may fill it); retired only when the
        # account left Premium (hosting shared) – an explicit Remove retires it at once (remove_db)
        if not AccountCompany.objects.filter(db_alias=srv.key).exists() and srv.account and srv.account.db_alias != srv.key \
                and srv.account.hosting != 'own':
            srv.state, srv.retired_on = 'retired', _zt_today()   # v1.67.1 (companies)
            srv.save(update_fields=['state', 'retired_on'])
    dbrouting.forget()


def drop_retired(today=None):
    """Drop retired own databases whose old copies have all expired (cloud_daily).
    v1.67.1 (companies): only RETIRED_DAYS (30) days after it was retired (a server administrator can restore it until
    then); the companies deleted with it are removed first (lifecycle.purge_company)."""
    today = today or _zt_today()
    out = []
    for srv in DatabaseServer.objects.filter(state='retired'):
        if srv.retired_on is None:   # retired before 1.67.1: the 30 days start now
            srv.retired_on = _zt_today()
            srv.save(update_fields=['retired_on'])
        if today <= srv.retired_on + timedelta(days=RETIRED_DAYS):
            continue
        if (srv.note or '').startswith('KEEP'):   # v1.107.0 the console's "Keep" – left on the disk until Adept releases it
            continue
        if MoveJob.objects.filter(source=srv.key, keep_until__gte=today).exclude(old_copy='').exists():
            continue
        if drop_one(srv, today) is True:
            out.append(srv.name)
    return out


def drop_one(srv, today=None):
    """v1.107.0 (from drop_retired) the companies deleted with the database are removed, then the database is dropped and forgotten.
    True when dropped; otherwise the reason in words (companies still in it, an error)."""
    today = today or _zt_today()
    try:
        from .lifecycle import purge_company
        from .models import CompanyLife
        for life in CompanyLife.objects.filter(state='deleted', company__cloud__db_alias=srv.key).select_related('company'):
            purge_company(life, today)
    except Exception as e:
        log.exception('remove the companies of retired database %s', srv.name)
        return f'the companies deleted with it could not be removed: {e}'[:300]
    if AccountCompany.objects.filter(db_alias=srv.key).exists():
        return 'companies are still in this database'
    try:
        if srv.key in connections.settings:
            connections[srv.key].close()
        with conn(CONTROL).cursor() as cur:
            cur.execute('SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()', [srv.name])
            cur.execute(f'DROP DATABASE IF EXISTS "{srv.name}"')
        MoveJob.objects.filter(source=srv.key).exclude(old_copy='').update(old_copy='')
        srv.delete()
        return True
    except Exception as e:
        log.exception('drop retired database %s', srv.name)
        return str(e)[:300]


# ---------------------------------------------------------------- plan changes
def change_hosting(account, to_own, by=None, settle=None, run_now=False):
    """Premium ↔ shared: create the own database if needed and move every company of the account, one after the other.

    Returns the ids of the companies that will move."""
    target = create_own_db(account, by=by).key if to_own else ''
    if to_own:   # v1.26.0: companies already in one of the account's own databases stay there
        ids = [l.company_id for l in AccountCompany.objects.filter(account=account, archived=False) if not l.db_alias]
    else:
        ids = [l.company_id for l in AccountCompany.objects.filter(account=account, archived=False) if l.db_alias]
    if not to_own:
        account.hosting, account.db_alias = 'shared', ''
        account.save(update_fields=['hosting', 'db_alias'])
    if run_now:
        _move_many(ids, target, getattr(by, 'pk', None), settle, own_thread=False)
    else:
        threading.Thread(target=_move_many, args=(ids, target, getattr(by, 'pk', None), settle), daemon=True).start()
    return ids


def _move_many(company_ids, target, by_id, settle, own_thread=True):
    from UserManagement.models import company as Company, CustomUser
    if own_thread:
        close_old_connections()
    by = CustomUser.objects.filter(pk=by_id).first() if by_id else None
    for cid in company_ids:
        comp = Company.objects.filter(pk=cid).first()
        if comp:
            try:
                start_move(comp, target, by=by, settle=settle, run_now=True)
            except MoveError:
                log.warning('move %s skipped', cid)
    if not target:
        retire_empty()
    if own_thread:
        close_old_connections()


# ---------------------------------------------------------------- updates
def migrate_all_each(stdout=None):
    """v1.107.2 (QA 11/16) like migrate_all, but every company on its own: one that fails is reported, the others still go.
    Returns ({own db: state}, {schema: error})."""
    from django.core.management import call_command
    from UserManagement.models import company
    out, failed = {}, {}
    for srv in DatabaseServer.objects.filter(state='ready'):
        with dbrouting.pin(srv.key):
            call_command('migrate_schemas', '--shared', interactive=False, verbosity=0)
        out[srv.key] = 'shared ok'
    schemas = list(company.objects.exclude(schema_name='public').order_by('id').values_list('schema_name', flat=True))
    for i, sch in enumerate(schemas, 1):
        try:
            # v1.107.10 (QA 10/16 repeat): a company in its own database is migrated there – migrate_schemas -s checks that the schema
            # exists in the database 'default' points at, so every own-database company failed ("Schema … does not exist") and
            # cloud_migrate could never finish on a server with one.
            key = where_is(sch)
            with (dbrouting.pin(key) if key else contextlib.nullcontext()):
                call_command('migrate_schemas', schema_name=sch, interactive=False, verbosity=0, executor='standard')
            if stdout:
                stdout.write(f'  [{i}/{len(schemas)}] {sch} ok')
        except Exception as e:   # noqa: BLE001 – the next company still goes
            log.exception('migrate %s', sch)
            failed[sch] = str(e)[:300]
            if stdout:
                stdout.write(f'  [{i}/{len(schemas)}] {sch} FAILED: {str(e)[:200]}')
    for srv in DatabaseServer.objects.filter(state='ready'):
        sync_shared(srv.key)
    return out, failed


def migrate_all(stdout=None):
    """Shared migrations in every own database, company migrations in every company wherever it lives, shared rows."""
    from django.core.management import call_command
    out = {}
    for srv in DatabaseServer.objects.filter(state='ready'):
        with dbrouting.pin(srv.key):
            call_command('migrate_schemas', '--shared', interactive=False, verbosity=0)
        out[srv.key] = 'shared ok'
    call_command('migrate_schemas', '--tenant', interactive=False, verbosity=0, executor='standard')
    for srv in DatabaseServer.objects.filter(state='ready'):
        sync_shared(srv.key)
    return out
