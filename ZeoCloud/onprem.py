"""v1.106.18 – bring a company from an on-premise ZEO server into ZEO Cloud: as a company in the shared cloud (a schema of the main
database) or in an account's own database (Premium), next to the companies already there.

    On the on-premise server:   python manage.py zeo_export_company --schema acme --out acme.zeoc
    On ZEO Cloud:               python manage.py cloud_import_company acme.zeoc --account "Acme Group" [--to shared|own|<key>]
                                (or the console: customer → Import an on-premise company)

What happens (import_company):
 1. The file is checked: format, checksums, the ZEO version – an export from an older version is accepted and brought up to date
    (its migrations run after the import); one from a newer version is refused.
 2. The account may take one more company (plan limit, read-only subscription); the target database is ready (an own database is
    made when the account is Premium and has none).
 3. The schema name: the company's own, or with _2, _3 … when ZEO Cloud already has it (never two companies with one schema).
 4. Shared rows are matched, never mixed up:
      logins          by e-mail; a login whose e-mail is not on ZEO Cloud is created (its user name made unique). A login matched
                      by e-mail keeps everything it has on ZEO Cloud (password, rights elsewhere) and only gets this company.
                      Nobody becomes a system administrator of ZEO Cloud: the on-premise system administrators are administrators
                      of this company only.
      roles           by name (made when missing, with the permissions this server has).
      content types   by app and model.
      countries, currencies, nationalities … (Core)  by their codes / names; a row the company had made itself, or one ZEO
                      Cloud does not have, is added as the company's own row (the other companies do not see it).
 5. The company's tables are restored under the new schema name, every reference to a shared row is changed to the ZEO Cloud
    row (the foreign keys and the logins kept as plain numbers); a login the export could not bring (deleted on the on-premise
    server) is left empty, never pointed at someone else. Then the keys and indexes are made – they check every reference.
 6. The uploaded files go to media/imported/<schema>/ and their fields follow.
 7. The company is registered (company, address, account, members, administrators, invited logins, sign-in rules, language
    settings and own words, notifications, file register) and the account owner administers it.
 8. Rows of every table counted against the export; then the migrations of an older export.
Any failure undoes everything: the schema, the company, the logins, roles and rows that were made, the files.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections, transaction
from django.utils import timezone

from . import dbrouting, owndb
from .models import Account, AccountCompany, DatabaseServer

log = logging.getLogger(__name__)
FORMAT = 'zeo-company-export/1'
SAFE = owndb.SAFE
JOB = 'zeo:cloud:import:{}'


class ImportError_(Exception):
    pass


def tr(s, *a):
    from . import services as S
    return S.tr(s, *a)


# ---------------------------------------------------------------- the file
def open_export(path, work):
    """Unpack an export into work/ and check it. Returns the manifest."""
    try:
        with zipfile.ZipFile(path) as z:
            root = os.path.realpath(work)
            for n in z.namelist():
                dst = os.path.realpath(os.path.join(work, n))
                if not dst.startswith(root + os.sep):
                    raise ImportError_('The file is not a ZEO company export (unsafe name inside).')
            z.extractall(work)
    except zipfile.BadZipFile:
        raise ImportError_('The file is not a ZEO company export (not a zip file).')
    mp, sp = os.path.join(work, 'manifest.json'), os.path.join(work, 'SHA256SUMS')
    if not os.path.exists(mp) or not os.path.exists(sp) or not os.path.exists(os.path.join(work, 'schema.dump')):
        raise ImportError_('The file is not a ZEO company export (manifest, checksums or data missing).')
    for line in open(sp, encoding='utf-8').read().splitlines():
        if not line.strip():
            continue
        h, name = line.split('  ', 1)
        full = os.path.join(work, name)
        if not os.path.exists(full):
            raise ImportError_(f'The export is incomplete: {name} is missing.')
        d = hashlib.sha256()
        with open(full, 'rb') as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b''):
                d.update(chunk)
        if d.hexdigest() != h:
            raise ImportError_(f'The export is damaged: {name} does not match its checksum.')
    m = json.load(open(mp, encoding='utf-8'))
    if m.get('format') != FORMAT:
        raise ImportError_('The file is not a ZEO company export of a known format.')
    if not SAFE.match(m.get('schema') or ''):
        raise ImportError_('The export names an unusual schema.')
    return m


def version_check(m):
    """(older, missing) – older: migrations this server has that the export does not (they run after the import);
    missing: migrations of the export this server does not know (a newer version – refused)."""
    from django.db.migrations.loader import MigrationLoader
    loader = MigrationLoader(None, ignore_no_migrations=True)
    disk = set(loader.disk_migrations)
    have = {tuple(x) for x in m.get('migrations') or []}
    tenant = {a.split('.')[-1] for a in settings.TENANT_APPS}
    labels = {}
    from django.apps import apps
    for a in apps.get_app_configs():
        labels[a.label] = a.name
    missing = sorted(x for x in have if x not in disk)
    older = sorted(x for x in disk if x not in have and (labels.get(x[0], '') in settings.TENANT_APPS or x[0] in tenant))
    return older, missing


def free_schema(name):
    """name, or name_2, name_3 … – free on ZEO Cloud (companies, every database, addresses).
    v1.107.2: a database that cannot be reached stops the import with its name (it used to count every
    name as taken, so the search never ended)."""
    from UserManagement.models import company as Company, Domain
    keys = [''] + list(DatabaseServer.objects.filter(state__in=('ready', 'creating')).values_list('key', flat=True))
    down = []
    for k in keys:
        try:
            owndb.schema_exists(k, name)
        except Exception:   # noqa: BLE001
            down.append(k or 'shared')
    if down:
        raise ImportError_('These company databases cannot be reached, so a free schema name cannot be chosen: '
                           + ', '.join(down) + '. Fix them (or set them to retired in the console) and try again.')

    def taken(s):
        if Company.objects.filter(schema_name=s).exists() or Domain.objects.filter(domain=f'{s}.localhost').exists():
            return True
        return any(owndb.schema_exists(k, s) for k in keys)
    if not taken(name):
        return name
    for n in range(2, 1000):
        s = f'{name[:58]}_{n}'
        if not taken(s):
            return s
    raise ImportError_(f'No free schema name for {name} (tried {name}_2 to {name}_999); give --schema.')


# ---------------------------------------------------------------- shared rows
def _table_model(table):
    from django.apps import apps
    for m in apps.get_models():
        if m._meta.db_table == table:
            return m
    return None


def _cols(cur, table, schema='public'):
    cur.execute('SELECT column_name, is_nullable FROM information_schema.columns WHERE table_schema = %s AND table_name = %s', [schema, table])
    return {r[0]: r[1] == 'YES' for r in cur.fetchall()}


def _public_fks(cur, table):
    cur.execute("""SELECT a.attname, cf.relname FROM pg_constraint c
                     JOIN pg_class ct ON ct.oid = c.conrelid JOIN pg_namespace nt ON nt.oid = ct.relnamespace
                     JOIN pg_class cf ON cf.oid = c.confrelid JOIN pg_namespace nf ON nf.oid = cf.relnamespace
                     JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                    WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1 AND nt.nspname = 'public' AND ct.relname = %s
                      AND nf.nspname = 'public'""", [table])
    return dict(cur.fetchall())


def _match_keys(cur, table, cols):
    """The columns that name a row of a master list: a unique constraint (not the id), else its code / name columns."""
    cur.execute("""SELECT array_agg(a.attname ORDER BY a.attnum) FROM pg_constraint c
                     JOIN pg_class ct ON ct.oid = c.conrelid JOIN pg_namespace nt ON nt.oid = ct.relnamespace
                     JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
                    WHERE c.contype = 'u' AND nt.nspname = 'public' AND ct.relname = %s GROUP BY c.oid, c.conname ORDER BY c.conname""", [table])
    for (keys,) in cur.fetchall():
        if keys and 'id' not in keys:
            return list(keys)
    named = [c for c in cols if c != 'id' and (c.endswith('code') or c.endswith('name') or c in ('code', 'name', 'title'))]
    return named or [c for c in cols if c != 'id']


class Mapper:
    """old id → ZEO Cloud id for every shared table the company points to; remembers what it made (undo)."""

    def __init__(self, m, schema, by=None):
        self.m, self.schema, self.by = m, schema, by
        self.map = {}             # table → {old: new}
        self.made = []            # (table, id) created on ZEO Cloud
        self.owned = []           # (model label, id) rows of the company's own
        self.users_new, self.users_matched, self.renamed = [], [], []
        self.unknown = {}

    def run(self):
        shared = self.m.get('shared') or {}
        conn = owndb.conn(owndb.CONTROL)
        with transaction.atomic(using=owndb.CONTROL):
            with conn.cursor() as cur:
                self._users(cur, shared.get('UserManagement_customuser') or [])
                self._content_types(cur, shared.get('django_content_type') or [])
                self._groups(cur, shared.get('auth_group') or [])
                rest = [t for t in shared if t not in ('UserManagement_customuser', 'django_content_type', 'auth_group')]
                done, guard = set(), 0
                while rest and guard < 20:   # a table after the tables it points to
                    guard += 1
                    for t in list(rest):
                        deps = {r for r in _public_fks(cur, t).values() if r in rest and r != t}
                        if deps - done:
                            continue
                        self._rows(cur, t, shared[t])
                        done.add(t)
                        rest.remove(t)
                if rest:
                    raise ImportError_(f'Shared tables that point at each other: {rest}')
        return self

    # logins
    def _users(self, cur, users):
        from UserManagement.models import CustomUser
        cols = _cols(cur, 'UserManagement_customuser')
        mp = self.map.setdefault('UserManagement_customuser', {})
        for u in users:
            email = (u.get('email') or '').strip()
            hit = CustomUser.objects.using(owndb.CONTROL).filter(email__iexact=email).order_by('id').first() if email else None
            if hit is not None:
                mp[u['id']] = hit.pk
                self.users_matched.append((u.get('username'), hit.username))
                continue
            name = (u.get('username') or f'user{u["id"]}')[:150]
            base, n = name, 1
            while CustomUser.objects.using(owndb.CONTROL).filter(username__iexact=name).exists():
                n += 1
                name = f'{base[:140]}-{self.schema[:6]}{n if n > 2 else ""}'
            if name != base:
                self.renamed.append((base, name))
            nu = CustomUser(username=name, email=email or None)
            for f in ('first_name', 'last_name', 'is_active', 'is_ess'):
                if f in u and f in cols and u[f] is not None:
                    setattr(nu, f, u[f])
            nu.is_superuser = False   # never a system administrator of ZEO Cloud
            nu.is_staff = False
            if u.get('password'):
                nu.password = u['password']
            else:
                nu.set_unusable_password()
            nu.save(using=owndb.CONTROL)
            try:
                from tenant_users.tenants.models import UserTenantPermissions
                UserTenantPermissions.objects.using(owndb.CONTROL).get_or_create(profile=nu, defaults={'is_superuser': False, 'is_staff': False})
            except Exception:   # noqa: BLE001
                log.exception('rights record of %s', name)
            mp[u['id']] = nu.pk
            self.made.append(('UserManagement_customuser', nu.pk))
            self.users_new.append(name)

    def _content_types(self, cur, rows):
        from django.contrib.contenttypes.models import ContentType
        mp = self.map.setdefault('django_content_type', {})
        for r in rows:
            ct = ContentType.objects.db_manager(owndb.CONTROL).filter(app_label=r['app_label'], model=r['model']).first()
            if ct is None:
                ct = ContentType.objects.db_manager(owndb.CONTROL).create(app_label=r['app_label'], model=r['model'])
                self.made.append(('django_content_type', ct.pk))
            mp[r['id']] = ct.pk

    def _groups(self, cur, rows):
        """Standard role groups (shared templates: "HR Manager", "Sales – …") are the same group by name. Every other group is the
        company's own: a new group "<name> [<schema>]" with the same permissions – never another company's group of that name."""
        from django.contrib.auth.models import Group, Permission
        from ZeoApps.groupscope import SUFFIX, is_standard_name
        mp = self.map.setdefault('auth_group', {})
        self.standard, self.own_new = set(), {}
        disp = {r.get('group_id'): r.get('display_name') for r in self.m.get('company_groups') or []}

        def perms_of(r):
            out = []
            for app, model, code in r.get('_permissions') or []:
                p = Permission.objects.using(owndb.CONTROL).filter(content_type__app_label=app, content_type__model=model, codename=code).first()
                if p is not None:
                    out.append(p)
            return out
        for r in rows:
            if is_standard_name(r['name']):
                g = Group.objects.using(owndb.CONTROL).filter(name=r['name']).first()
                if g is None:
                    g = Group.objects.using(owndb.CONTROL).create(name=r['name'])
                    self.made.append(('auth_group', g.pk))
                    g.permissions.add(*perms_of(r))
                mp[r['id']] = g.pk
                self.standard.add(r['id'])
                continue
            base = (disp.get(r['id']) or SUFFIX.sub('', r['name'])).strip()[:120] or 'Group'
            name, n = f'{base} [{self.schema}]', 1
            while Group.objects.using(owndb.CONTROL).filter(name=name).exists():
                n += 1
                name = f'{base} ({n}) [{self.schema}]'
            g = Group.objects.using(owndb.CONTROL).create(name=name)
            self.made.append(('auth_group', g.pk))
            g.permissions.add(*perms_of(r))
            mp[r['id']] = g.pk
            self.own_new[g.pk] = base

    def _rows(self, cur, table, rows):
        cols = _cols(cur, table)
        if not cols:
            raise ImportError_(f'ZEO Cloud has no shared table {table} – is the export from another product?')
        fks = _public_fks(cur, table)
        keys = _match_keys(cur, table, cols)
        model = _table_model(table)
        label = model._meta.label_lower if model else ''
        mp = self.map.setdefault(table, {})
        for r in rows:
            vals = {c: r.get(c) for c in cols if c != 'id' and c in r}
            for c, ref in fks.items():   # its own links follow the rows already mapped
                if vals.get(c) is not None:
                    vals[c] = self.map.get(ref, {}).get(vals[c], vals[c])
            hit = None
            if keys and all(k in vals for k in keys):   # a row ZEO Cloud has (also one the company had made, if the names agree)
                where = ' AND '.join(f'"{k}" IS NOT DISTINCT FROM %s' for k in keys)
                cur.execute(f'SELECT id FROM public."{table}" WHERE {where} ORDER BY id LIMIT 1', [vals[k] for k in keys])
                x = cur.fetchone()
                hit = x[0] if x else None
            if hit is not None:
                mp[r['id']] = hit
                continue
            use = [c for c in vals]
            cur.execute(f'INSERT INTO public."{table}" ({", ".join(chr(34) + c + chr(34) for c in use)}) VALUES ({", ".join(["%s"] * len(use))}) RETURNING id',
                        [json.dumps(vals[c]) if isinstance(vals[c], (dict, list)) else vals[c] for c in use])
            new = cur.fetchone()[0]
            mp[r['id']] = new
            self.made.append((table, new))
            if label:   # ZEO Cloud did not have it: the company's own row (other companies do not see it)
                self.owned.append((label, new))

    def undo(self):
        conn = owndb.conn(owndb.CONTROL)
        for table, pk in reversed(self.made):
            try:
                with transaction.atomic(using=owndb.CONTROL), conn.cursor() as cur:
                    if table == 'UserManagement_customuser':
                        cur.execute('SELECT count(*) FROM public."UserManagement_customuser_tenants" WHERE customuser_id = %s', [pk])
                        if cur.fetchone()[0]:
                            continue
                        cur.execute('DELETE FROM public.permissions_usertenantpermissions_groups WHERE usertenantpermissions_id IN '
                                    '(SELECT id FROM public.permissions_usertenantpermissions WHERE profile_id = %s)', [pk])
                        cur.execute('DELETE FROM public.permissions_usertenantpermissions WHERE profile_id = %s', [pk])
                    if table == 'auth_group':
                        cur.execute('DELETE FROM public.auth_group_permissions WHERE group_id = %s', [pk])
                        cur.execute('DELETE FROM public.permissions_usertenantpermissions_groups WHERE group_id = %s', [pk])
                    cur.execute(f'DELETE FROM public."{table}" WHERE id = %s', [pk])
            except Exception:   # noqa: BLE001
                log.exception('undo %s %s', table, pk)


# ---------------------------------------------------------------- restore under a new name
def _rename_ddl(text, old, new):
    text = re.sub(rf'(?<![\w"$])(?:"{re.escape(old)}"|{re.escape(old)})\.', f'"{new}".', text)
    text = re.sub(rf'^(CREATE|ALTER|COMMENT ON) SCHEMA (?:"{re.escape(old)}"|{re.escape(old)})\b', rf'\1 SCHEMA "{new}"', text, flags=re.M)
    return text


def _rename_data(src, dst, old, new):
    """COPY headers and setval lines get the new schema; the rows inside COPY blocks are not touched."""
    pat = re.compile(rf'^(COPY |SELECT pg_catalog\.setval\(\')(?:"{re.escape(old)}"|{re.escape(old)})\.')
    inside = False
    with open(src, encoding='utf-8', errors='surrogateescape') as fi, open(dst, 'w', encoding='utf-8', errors='surrogateescape') as fo:
        for line in fi:
            if inside:
                if line.rstrip('\n') == '\\.':
                    inside = False
                fo.write(line)
                continue
            if line.startswith('COPY '):
                inside = True
                line = pat.sub(lambda mt: mt.group(1) + f'"{new}".', line, count=1)
            elif line.startswith("SELECT pg_catalog.setval('"):
                line = pat.sub(lambda mt: mt.group(1) + f'"{new}".', line, count=1)
            fo.write(line)


def _psql(key, sql_file, single=True):
    p = owndb._params(key)
    args = [owndb._tool('psql'), *owndb._pg_args(p), '-d', p['NAME'], '-v', 'ON_ERROR_STOP=1', '-q', '-f', sql_file]
    if single:
        args.insert(1, '-1')
    owndb._run(args, p, timeout=6 * 3600)


def _pg_restore_to_file(dump, section, out):
    p = owndb._params('')
    owndb._run([owndb._tool('pg_restore'), '--no-owner', '--no-privileges', f'--section={section}', '-f', out, dump], p)


def _remap(key, schema, mapper, m, say):
    """Every reference to a shared row → the ZEO Cloud row; logins kept as numbers too. Returns the empty-ed references."""
    conn = owndb.conn(key)
    from ZeoAdmin.management.commands.zeo_export_company import user_columns, INT_REFS, JSON_REFS, json_map
    nulled = {}
    with conn.cursor() as cur:
        cur.execute('SELECT tablename FROM pg_tables WHERE schemaname = %s', [schema])
        tables = {r[0] for r in cur.fetchall()}
        cols_of = {}

        def cols(t):
            if t not in cols_of:
                cols_of[t] = _cols(cur, t, schema)
            return cols_of[t]

        temp = {}
        for ref, mp in mapper.map.items():
            changed = {o: n for o, n in mp.items() if o != n}
            name = f'zimp_map_{len(temp)}'
            cur.execute(f'CREATE TEMP TABLE {name} (old bigint PRIMARY KEY, new bigint NOT NULL) ON COMMIT DROP')
            if mp:
                from psycopg2.extras import execute_values
                execute_values(cur, f'INSERT INTO {name} (old, new) VALUES %s', list(mp.items()), page_size=1000)
            temp[ref] = (name, bool(changed))
        jobs = [(t, c, ref) for t, c, ref, _rc in m.get('foreign_keys') or []]
        ucols = {tuple(x) for x in (m.get('user_columns') or [])} | set(user_columns(tables))
        jobs += [(t, c, 'UserManagement_customuser') for t, c in sorted(ucols)]
        seen = set()
        for t, c, ref in jobs:
            if (t, c) in seen or t not in tables or c not in cols(t):
                continue
            seen.add((t, c))
            name, changed = temp.get(ref, (None, False))
            if name is None:   # nothing in the column points anywhere (the export brought no row of that table)
                cur.execute(f'SELECT 1 FROM "{schema}"."{t}" WHERE "{c}" IS NOT NULL LIMIT 1')
                if cur.fetchone():
                    raise ImportError_(f'{t}.{c} points to {ref}, which the export did not bring.')
                continue
            plain = (t, c) in ucols and (t, c, ref) not in {(a, b, d) for a, b, d, _e in m.get('foreign_keys') or []}
            if plain:   # a login kept as a number: one the export could not bring is left empty, never someone else
                if cols(t)[c]:
                    cur.execute(f'UPDATE "{schema}"."{t}" x SET "{c}" = NULL WHERE "{c}" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {name} m WHERE m.old = x."{c}")')
                else:
                    cur.execute(f'UPDATE "{schema}"."{t}" x SET "{c}" = %s WHERE "{c}" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {name} m WHERE m.old = x."{c}")',
                                [mapper.fallback_user])
                if cur.rowcount:
                    nulled[f'{t}.{c}'] = cur.rowcount
            if changed:
                cur.execute(f'UPDATE "{schema}"."{t}" x SET "{c}" = m.new FROM {name} m WHERE x."{c}" = m.old AND m.old <> m.new')
        # roles and companies kept as plain numbers
        for t, c, ref in INT_REFS:
            if t not in tables or c not in cols(t):
                continue
            if ref not in temp:   # a link to another company of the on-premise server (a test company): it does not come along
                cur.execute(f'UPDATE "{schema}"."{t}" SET "{c}" = NULL WHERE "{c}" IS NOT NULL')
                if cur.rowcount:
                    nulled[f'{t}.{c}'] = cur.rowcount
                continue
            name, _ch = temp[ref]
            cur.execute(f'SELECT count(*) FROM "{schema}"."{t}" x WHERE "{c}" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {name} m WHERE m.old = x."{c}")')
            lost = cur.fetchone()[0]
            if lost and cols(t)[c]:
                cur.execute(f'UPDATE "{schema}"."{t}" x SET "{c}" = NULL WHERE "{c}" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {name} m WHERE m.old = x."{c}")')
                nulled[f'{t}.{c}'] = lost
            cur.execute(f'UPDATE "{schema}"."{t}" x SET "{c}" = m.new FROM {name} m WHERE x."{c}" = m.old')
        # ids inside JSON
        for t, c, shape, ref in JSON_REFS:
            if t not in tables or c not in cols(t):
                continue
            mp = mapper.map.get(ref, {})
            where = 'WHERE key = %s' if shape.startswith('option:') else f'WHERE "{c}" IS NOT NULL'
            cur.execute(f'SELECT id, "{c}" FROM "{schema}"."{t}" {where}', [shape.split(':')[1]] if shape.startswith('option:') else [])
            for pk, v in cur.fetchall():
                raw = json.loads(v) if isinstance(v, str) else v
                new = json_map(raw, shape, mp)
                if new != raw:
                    cur.execute(f'UPDATE "{schema}"."{t}" SET "{c}" = %s WHERE id = %s', [json.dumps(new), pk])
    return nulled


def files_folder(schema):
    """media/imported/<10 characters>/ – short, so that a file's path still fits its field (often 100 characters)."""
    return f'imported/{hashlib.sha1(schema.encode()).hexdigest()[:10]}/'


def _files(work, key, schema, m, say):
    """Uploaded files to media/imported/<code>/…; their fields follow. Returns ({old path: new path}, folder)."""
    files = m.get('files') or []
    media = str(getattr(settings, 'MEDIA_ROOT', '') or '')
    if not files or not media:
        return {}, None
    prefix = files_folder(schema)
    from ZeoAdmin.management.commands.zeo_export_company import file_columns
    conn = owndb.conn(key)
    with conn.cursor() as cur:
        cur.execute('SELECT tablename FROM pg_tables WHERE schemaname = %s', [schema])
        tables = {r[0] for r in cur.fetchall()}
        fcols = sorted(x for x in ({tuple(x) for x in (m.get('file_columns') or [])} | set(file_columns(tables))) if x[0] in tables)
        limit = 100
        for t, c in fcols:
            cur.execute('SELECT character_maximum_length FROM information_schema.columns WHERE table_schema = %s AND table_name = %s AND column_name = %s', [schema, t, c])
            r = cur.fetchone()
            if r and r[0]:
                limit = min(limit, r[0])
        paths = {}
        for p in files:
            np = prefix + p
            if len(np) > limit:   # too long for the field: a short name with the same extension
                ext = os.path.splitext(p)[1][:10]
                np = prefix + hashlib.sha1(p.encode()).hexdigest()[:16] + ext
            paths[p] = np
        root = os.path.realpath(os.path.join(media, prefix))
        for p, np in paths.items():
            dst = os.path.realpath(os.path.join(media, np))
            if not dst.startswith(root + os.sep):
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(work, 'files', p), dst)
        cur.execute('CREATE TEMP TABLE zimp_files (old text PRIMARY KEY, new text NOT NULL)')
        from psycopg2.extras import execute_values
        execute_values(cur, 'INSERT INTO zimp_files (old, new) VALUES %s', list(paths.items()))
        for t, c in fcols:
            cur.execute('SELECT 1 FROM information_schema.columns WHERE table_schema = %s AND table_name = %s AND column_name = %s', [schema, t, c])
            if cur.fetchone():
                cur.execute(f'UPDATE "{schema}"."{t}" x SET "{c}" = f.new FROM zimp_files f WHERE x."{c}" = f.old')
        cur.execute('DROP TABLE zimp_files')
    return paths, os.path.join(media, prefix)


# ---------------------------------------------------------------- the import
def _set(job, **kw):
    if not job:
        return
    k = JOB.format(job)
    st = cache.get(k) or {}
    st.update(kw)
    if 'line' in kw:
        st.setdefault('log', []).append(f'{timezone.now():%H:%M:%S} {kw.pop("line")}')
        st.pop('line', None)
    cache.set(k, st, 7 * 86400)


def job_status(job):
    return cache.get(JOB.format(job))


def check_export(path, account=None):
    """What an import would do, without changing anything."""
    work = tempfile.mkdtemp(prefix='zeoimp')
    try:
        m = open_export(path, work)
        older, missing = version_check(m)
        from UserManagement.models import CustomUser
        users = m['shared'].get('UserManagement_customuser') or []
        matched = [u['username'] for u in users if (u.get('email') or '').strip() and CustomUser.objects.filter(email__iexact=u['email'].strip()).exists()]
        out = {'company': m['company'].get('name'), 'schema': m['schema'], 'schema_here': free_schema(m['schema']),
               'zeo_version': m.get('zeo_version'), 'tables': len(m['tables']), 'rows': sum(m['tables'].values()),
               'logins': len(users), 'logins_matched': matched, 'members': len(m.get('members') or []),
               'files': len(m.get('files') or []), 'passwords': m.get('passwords'),
               'older': len(older), 'newer': [list(x) for x in missing[:10]], 'ok': not missing}
        if account is not None:
            from . import services as S
            ok, extra, msg = S.check_company_add(account, admin=True)
            out.update(account_ok=ok, extra=extra, account_message=msg)
            out['ok'] = out['ok'] and ok
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def import_company(path, account, to='shared', schema=None, name=None, by=None, job=None):
    """Import an export into ZEO Cloud. to: 'shared', 'own' (the account's default own database, made when needed) or an own
    database key of the account. Returns a report dict. Raises ImportError_ (everything undone)."""
    from . import services as S
    say = lambda s, pct=None: (_set(job, line=s, step=s, **({'percent': pct} if pct is not None else {})), log.info('import: %s', s))   # noqa: E731
    work = tempfile.mkdtemp(prefix='zeoimp')
    t0 = time.time()
    mapper = None
    key = None
    new = None
    comp = None
    restored = False
    files_root = None
    try:
        say('Checking the file', 2)
        m = open_export(path, work)
        older, missing = version_check(m)
        if missing:
            raise ImportError_(tr('The export is from a newer ZEO version than this server ({0}); update ZEO Cloud first.',
                                  ', '.join(f'{a}.{b}' for a, b in missing[:5])))
        if account is not None:
            ok, extra, msg = S.check_company_add(account, admin=True)
            if not ok:
                raise ImportError_(msg)
        else:   # v1.107.2 (QA 11/16) an on-premise server (ZEO Cloud → on-premise): this database, within the server's licence
            extra = False
            if to not in ('', 'shared', None):
                raise ImportError_(tr('On a server without ZEO Cloud the company goes into this database.'))
            why = onprem_limit()
            if why:
                raise ImportError_(why)
        # where it goes
        if to in ('', 'shared', None):
            key = ''
        elif to == 'own':
            if getattr(account.plan, 'hosting', '') != 'own':
                raise ImportError_(tr('Own databases are part of Premium – change the plan first.'))
            key = owndb.create_own_db(account, by=by).key
        else:
            if not DatabaseServer.objects.filter(key=to, account=account, state='ready').exists():
                raise ImportError_(tr('The database {0} is not a ready database of this account.', to))
            key = to
        old = m['schema']
        if schema:
            if not SAFE.match(schema):
                raise ImportError_(tr('A schema name has small letters, digits and _ only.'))
            if free_schema(schema) != schema:
                raise ImportError_(tr('ZEO Cloud already has a company with the schema {0}.', schema))
            new = schema
        else:
            new = free_schema(old)
        say(f'Company {m["company"].get("name")} → {new} in {key or "the shared cloud"}' + (f' ({len(older)} updates to run)' if older else ''), 5)
        # shared rows
        say('Matching logins, roles and master lists', 8)
        mapper = Mapper(m, new, by)
        mapper.fallback_user = (account.owner_id if account is not None else None) or getattr(by, 'pk', None)
        mapper.run()
        say(f'Logins: {len(mapper.users_matched)} matched by e-mail, {len(mapper.users_new)} new', 12)
        # data under the new name
        dump = os.path.join(work, 'schema.dump')
        pre, data, post = (os.path.join(work, f'{x}.sql') for x in ('pre', 'data', 'post'))
        for sec, f in (('pre-data', pre), ('data', data + '.orig'), ('post-data', post)):
            _pg_restore_to_file(dump, sec, f)
        for f in (pre, post):
            with open(f, encoding='utf-8') as fh:
                text = _rename_ddl(fh.read(), old, new)
            with open(f, 'w', encoding='utf-8') as fh:
                fh.write(text)
        _rename_data(data + '.orig', data, old, new)
        os.remove(data + '.orig')
        if owndb.schema_exists(key, new):
            raise ImportError_(tr('The database already has the schema {0}.', new))
        say('Making the tables', 15)
        restored = True
        _psql(key, pre)
        say(f'Copying {sum(m["tables"].values()):,} rows', 25)
        _psql(key, data)
        say('Pointing the records at the ZEO Cloud logins, roles and lists', 60)
        with transaction.atomic(using=owndb.CONTROL if not key else owndb.conn(key).alias):
            nulled = _remap(key, new, mapper, m, say)
        if key:   # the own database keeps a copy of the shared rows its companies point to
            say('Copying the shared rows to the own database', 66)
            owndb.sync_shared(key)
            for table, mp in mapper.map.items():
                if mp:
                    owndb._copy_rows(owndb.conn(owndb.CONTROL), owndb.conn(key), table, 'WHERE id = ANY(%s)', [sorted(set(mp.values()))])
        say('Keys and indexes (every reference checked)', 70)
        _psql(key, post)
        say('Checking the rows', 80)
        with owndb.conn(key).cursor() as cur:
            bad = []
            for t, n in m['tables'].items():
                cur.execute(f'SELECT count(*) FROM "{new}"."{t}"')
                if cur.fetchone()[0] != n:
                    bad.append(t)
        if bad:
            raise ImportError_(f'Row counts differ after the copy: {bad[:10]}')
        files, files_root = _files(work, key, new, m, say)   # {old path: new path}
        # register
        say('Registering the company', 85)
        comp = _register(m, new, key, account, mapper, extra, name, files, by)
        S.forget(new)
        _forget_cache(new)
        dbrouting.forget()
        if older:
            say(f'Bringing the company up to date ({len(older)} updates)', 90)
            from django.core.management import call_command
            call_command('migrate_schemas', schema_name=new, interactive=False, verbosity=0)
            if key:
                owndb.sync_shared(key)
        say('Roles and their members', 95)
        _roles(m, new, key, mapper)
        if account is not None:
            S.event(account, 'company', f'Company imported from an on-premise server – {comp.name} ({new})'
                    + (f' into {key}' if key else ''), by, schema=new)
        rep = {'company_id': comp.pk, 'company': comp.name, 'schema': new, 'renamed_from': old if new != old else '',
               'database': key or '', 'tables': len(m['tables']), 'rows': sum(m['tables'].values()),
               'logins_new': mapper.users_new, 'logins_matched': mapper.users_matched, 'usernames_changed': mapper.renamed,
               'own_rows': len(mapper.owned), 'files': len(files), 'files_folder': files_folder(new) if files else '', 'files_missing': len(m.get('files_missing') or []),
               'updates': len(older), 'references_left_empty': nulled, 'seconds': round(time.time() - t0, 1),
               'from_version': m.get('zeo_version')}
        say('Done', 100)
        _set(job, state='done', result=rep, finished=timezone.now().isoformat())
        return rep
    except Exception as e:
        log.exception('import of a company')
        say(f'Failed – everything undone: {str(e)[:300]}')
        try:
            if comp is not None:
                _unregister(comp)
            if restored and new and key is not None and owndb.schema_exists(key, new):
                with owndb.conn(key).cursor() as cur:
                    cur.execute(f'DROP SCHEMA "{new}" CASCADE')
            if mapper is not None:
                mapper.undo()
            if files_root and os.path.isdir(files_root):
                shutil.rmtree(files_root, ignore_errors=True)
        except Exception:   # noqa: BLE001
            log.exception('import clean-up')
        dbrouting.forget()
        _set(job, state='failed', error=str(e)[:2000], finished=timezone.now().isoformat())
        if isinstance(e, ImportError_):
            raise
        raise ImportError_(str(e)[:1000])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _register(m, schema, key, account, mapper, extra, name, files, by):
    from UserManagement.models import company as Company, CustomUser
    from .models import CompanyAdmin, CompanyAccess
    from . import services as S
    um = mapper.map.get('UserManagement_customuser', {})
    c = dict(m['company'])
    with transaction.atomic(using=owndb.CONTROL):
        comp = Company(name=(name or c.get('name') or schema)[:100], schema_name=schema)
        fields = {f.attname: f for f in Company._meta.concrete_fields}
        for col, v in c.items():
            if col in ('id', 'schema_name', 'name') or col not in fields or v is None:
                continue
            f = fields[col]
            if f.is_relation:
                ref = f.related_model._meta.db_table
                v = mapper.map.get(ref, {}).get(v)
                if v is None:
                    continue
            elif col == 'logo':
                v = files.get(v, v)
            elif f.get_internal_type() in ('DateField',) and col in ('paid_until', 'created_on'):
                continue
            setattr(comp, col, v)
        if not comp.country_id:
            comp.country = S.default_country()
        comp.auto_create_schema = False
        comp.save()
        if account is not None:   # v1.107.2 an on-premise server has no cloud account
            AccountCompany.objects.create(company=comp, account=account, extra=bool(extra), db_alias=key or '')
        rows = m.get('company_rows') or {}
        sysadmins = {u['id'] for u in m['shared'].get('UserManagement_customuser') or [] if u.get('is_superuser')}
        explicit = {r['user_id']: r for r in rows.get('ZeoCloud_companyadmin', [])}
        for old in m.get('members') or []:
            u = CustomUser.objects.filter(pk=um.get(old)).first()
            if u is None:
                continue
            u.tenants.add(comp)
            try:
                from tenant_users.tenants.models import UserTenantPermissions
                UserTenantPermissions.objects.get_or_create(profile=u, defaults={'is_superuser': False, 'is_staff': False})
            except Exception:   # noqa: BLE001
                pass
            # administrators of this company only: their explicit row, else the on-premise default (system administrators)
            r = explicit.get(old)
            admin = r['admin'] if r is not None else (old in sysadmins)
            CompanyAdmin.objects.update_or_create(user=u, company=comp, defaults={'admin': bool(admin), 'by_id': um.get((r or {}).get('by_id'))})
        for r in rows.get('ZeoCloud_companyaccess', []):
            if um.get(r['user_id']):
                CompanyAccess.objects.update_or_create(user_id=um[r['user_id']], company=comp,
                                                       defaults={'admin': bool(r.get('admin')), 'groups': r.get('groups') or []})
        conn = owndb.conn(owndb.CONTROL)
        with conn.cursor() as cur:
            def copy(table, row, **over):
                cols = _cols(cur, table)
                vals = {k: v for k, v in row.items() if k in cols and k != 'id'}
                vals.update({k: v for k, v in over.items() if k in cols})
                ks = list(vals)
                cur.execute(f'INSERT INTO public."{table}" ({", ".join(chr(34) + k + chr(34) for k in ks)}) VALUES ({", ".join(["%s"] * len(ks))})',
                            [json.dumps(vals[k]) if isinstance(vals[k], (dict, list)) else vals[k] for k in ks])
            for r in rows.get('ZeoCloud_securitypolicy', []):
                copy('ZeoCloud_securitypolicy', r, schema=schema)
            for r in rows.get('LanguagePack_companylanguagesettings', []):
                copy('LanguagePack_companylanguagesettings', r, schema_name=schema, updated_by_id=um.get(r.get('updated_by_id')))
            for r in rows.get('LanguagePack_companyterm', []):
                copy('LanguagePack_companyterm', r, schema_name=schema, updated_by_id=um.get(r.get('updated_by_id')))
            for r in rows.get('UserManagement_usernotificationinbox', []):
                if um.get(r['user_id']):
                    copy('UserManagement_usernotificationinbox', r, schema_name=schema, user_id=um[r['user_id']])
            for r in rows.get('ZeoCloud_mediafile', []):
                copy('ZeoCloud_mediafile', r, schema=schema, path=files.get(r['path'], r['path']))
            for label, pk in mapper.owned:
                copy('ZeoCloud_sharedrowowner', {'model': label, 'object_id': pk, 'created_at': timezone.now()}, schema_name=schema,
                     created_by=getattr(by, 'pk', None))
    if account is not None and account.owner_id:
        S.grant_admin(account.owner, comp)
    elif account is None and getattr(by, 'pk', None):   # v1.107.2 on-premise: the administrator who imported it
        S.grant_admin(by, comp)
    return comp


def onprem_limit():
    """v1.107.2 an on-premise server: '' when one more company fits the server's licence (Enterprise), else the reason."""
    try:
        from ZeoLicence import licence as LIC
        if not LIC.edition_on():
            return ''
        LIC.check_add('companies', LIC.usage()['companies'])
    except Exception as e:   # noqa: BLE001
        if type(e).__name__ == 'LimitReached':
            return str(e)
        log.debug('on-premise licence limit', exc_info=True)
    return ''


def _roles(m, schema, key, mapper):
    """The company's own roles registered in the company; members in their roles. A login that is also in other companies on ZEO
    Cloud gets a company copy of a standard role (its rights elsewhere stay as they were); a new login the role itself."""
    from django.contrib.auth.models import Group
    from tenant_users.tenants.models import UserTenantPermissions
    um, gm = mapper.map.get('UserManagement_customuser', {}), mapper.map.get('auth_group', {})
    old_matched = set()
    for u in m['shared'].get('UserManagement_customuser') or []:
        if um.get(u['id']) and ('UserManagement_customuser', um[u['id']]) not in mapper.made:
            old_matched.add(u['id'])
    with owndb.conn(key).cursor() as cur:
        cur.execute(f'SELECT group_id, template_id FROM "{schema}"."ZeoApps_companygroup"')
        rows = cur.fetchall()
        have = {r[0] for r in rows}
        copies = {r[1]: r[0] for r in rows if r[1]}
        for gid, base in mapper.own_new.items():   # every own role of the company is listed in it
            if gid not in have:
                cur.execute(f'INSERT INTO "{schema}"."ZeoApps_companygroup" (group_id, created_at, display_name) VALUES (%s, now(), %s)', [gid, base])
                have.add(gid)

        def copy_of(tid):
            if tid in copies:
                return copies[tid]
            t = Group.objects.get(pk=tid)
            name, n = f'{t.name} [{schema}]', 1
            while Group.objects.filter(name=name).exists():
                n += 1
                name = f'{t.name} ({n}) [{schema}]'
            g = Group.objects.create(name=name)
            mapper.made.append(('auth_group', g.pk))
            g.permissions.set(t.permissions.all())
            cur.execute(f'INSERT INTO "{schema}"."ZeoApps_companygroup" (group_id, created_at, template_id, display_name) VALUES (%s, now(), %s, %s)',
                        [g.pk, tid, t.name])
            copies[tid] = g.pk
            return g.pk
        added = 0
        for old_uid, gids in (m.get('memberships') or {}).items():
            uid = um.get(int(old_uid))
            if not uid:
                continue
            utp, _ = UserTenantPermissions.objects.get_or_create(profile_id=uid, defaults={'is_superuser': False, 'is_staff': False})
            for og in gids:
                g = gm.get(og)
                if not g:
                    continue
                if og in mapper.standard and int(old_uid) in old_matched:
                    g = copy_of(g)
                utp.groups.add(g)
                added += 1
    try:
        from django_tenants.utils import schema_context
        from ZeoApps import groupscope
        with schema_context(schema):
            groupscope.forget()
    except Exception:   # noqa: BLE001
        pass
    return added


def _forget_cache(schema):
    """Nothing cached under the schema name from before (a company of that name deleted earlier) is read by the new company."""
    try:
        for pat in (f'*:{schema}', f'*:{schema}:*'):
            cache.delete_pattern(pat)
    except Exception:   # noqa: BLE001 – a cache without patterns (tests, local memory): its entries expire on their own
        pass


def _unregister(comp):
    from .models import CompanyAdmin, CompanyAccess
    conn = owndb.conn(owndb.CONTROL)
    s = comp.schema_name
    with transaction.atomic(using=owndb.CONTROL), conn.cursor() as cur:
        for table, col in (('ZeoCloud_securitypolicy', 'schema'), ('LanguagePack_companylanguagesettings', 'schema_name'),
                           ('LanguagePack_companyterm', 'schema_name'), ('UserManagement_usernotificationinbox', 'schema_name'),
                           ('ZeoCloud_mediafile', 'schema'), ('ZeoCloud_sharedrowowner', 'schema_name')):
            cur.execute(f'DELETE FROM public."{table}" WHERE "{col}" = %s', [s])
        CompanyAdmin.objects.filter(company=comp).delete()
        CompanyAccess.objects.filter(company=comp).delete()
        AccountCompany.objects.filter(company=comp).delete()
        cur.execute('DELETE FROM public."UserManagement_customuser_tenants" WHERE company_id = %s', [comp.pk])
        cur.execute('DELETE FROM public."UserManagement_domain" WHERE tenant_id = %s', [comp.pk])
        cur.execute('DELETE FROM public."UserManagement_company" WHERE id = %s', [comp.pk])


# ---------------------------------------------------------------- in the background (console)
def start_import(path, account, to='shared', schema=None, name=None, by=None):
    job = uuid.uuid4().hex
    _set(job, state='running', percent=0, step='Waiting', account=account.pk, started=timezone.now().isoformat(), log=[])

    def run():
        close_old_connections()
        try:
            import_company(path, Account.objects.get(pk=account.pk), to=to, schema=schema, name=name, by=by, job=job)
        except Exception:   # noqa: BLE001 – the job says why
            pass
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
            close_old_connections()
    threading.Thread(target=run, daemon=True).start()
    return job
