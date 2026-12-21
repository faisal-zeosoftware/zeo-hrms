"""v1.106.18 – export one company of an on-premise ZEO server, to bring it into ZEO Cloud (a company in the shared cloud or in the
customer's own database). Run on the on-premise server:

    python manage.py zeo_export_company --schema acme --out /tmp/acme.zeoc
    python manage.py zeo_export_company --schema acme --out /tmp/acme.zeoc --no-passwords     # the users set a new password
    python manage.py zeo_export_company --list                                                # the companies on this server

The file (.zeoc, a zip) holds:
  manifest.json   ZEO version, the company row, its migrations, every table with its row count, the foreign keys from the
                  company's tables to the shared tables, the shared rows they point to (users – also former users –, roles,
                  content types, countries, currencies …), the members of the company, its administrators and invited logins,
                  sign-in rules, language settings and own words, notifications, the uploaded files' register
  schema.dump     pg_dump -Fc of the company's schema
  files/          the uploaded files of the company (unless --no-files)
  SHA256SUMS      a checksum of every file

The file is confidential (it holds the company's data and, unless --no-passwords, the password hashes of its users): move it
over an encrypted channel and delete it after the import. Nothing on this server is changed.

The command uses Django and PostgreSQL only and imports nothing from newer ZEO code: on a server of an older version copy this
one file into ZeoAdmin/management/commands/ and run it (1.24.0 or newer).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from datetime import date, datetime
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

FORMAT = 'zeo-company-export/1'
SAFE = re.compile(r'^[a-z_][a-z0-9_]{0,62}$')
# Company tables that keep the id of a login as a plain number (no foreign key): taken from the field names. A column of
# another record that happens to match the names is listed here.
NOT_USERS = {('ZeoJobCost_subcontract', 'hse_contractor_id')}
USER_NAME = re.compile(r'(user|_by$|_by_id$|approver|owner|actor)')
# Shared tables with rows of one company: (table, column, 'id' = the company id / 'schema' = the schema name)
COMPANY_ROWS = [
    ('ZeoCloud_companyadmin', 'company_id', 'id'), ('ZeoCloud_companyaccess', 'company_id', 'id'),
    ('ZeoCloud_securitypolicy', 'schema', 'schema'), ('LanguagePack_companylanguagesettings', 'schema_name', 'schema'),
    ('LanguagePack_companyterm', 'schema_name', 'schema'), ('UserManagement_usernotificationinbox', 'schema_name', 'schema'),
    ('ZeoCloud_mediafile', 'schema', 'schema'), ('ZeoCloud_sharedrowowner', 'schema_name', 'schema'),
]
# Company tables that keep the id of a shared row as a plain number or inside JSON (re-pointed on import)
INT_REFS = [('ZeoApps_companygroup', 'group_id', 'auth_group'), ('ZeoApps_companygroup', 'template_id', 'auth_group'),
            ('ZeoAdmin_testcompany', 'company_id', 'UserManagement_company')]
U, G = 'UserManagement_customuser', 'auth_group'
JSON_REFS = [   # (table, column, shape, shared table): list = [ids]; objlist:<key> = [{key: id}]; dictlists = {k: [ids]};
                # dictvalues = {k: id}; option:<key>:<field> = the CompanyOption <key>'s value[field] = [ids]
    ('SelfService_grievancesetting', 'officer_user_ids', 'list', U), ('SelfService_grievancesetting', 'escalate_to_user_ids', 'list', U),
    ('SelfService_grievance', 'assigned_user_ids', 'list', U), ('ZeoPeople_chatmessage', 'read_by', 'list', U),
    ('Chatter_message', 'recipients', 'objlist:user_id', U), ('Chatter_message', 'mentions', 'list', U),
    ('Chatter_message', 'reactions', 'dictlists', U), ('ZeoPurchase_punchoutcatalog', 'open_cookies', 'dictvalues', U),
    ('ZeoInsights_customreport', 'groups', 'list', G), ('ZeoInsights_customdashboard', 'groups', 'list', G),
    ('SavedViews_savedview', 'share_groups', 'list', G), ('ZeoApps_companyoption', 'value', 'option:all_branch_groups:ids', G),
]


def json_ids(value, shape):
    """The ids inside one JSON value of the given shape."""
    out = []
    try:
        if shape == 'list':
            out = [x for x in (value or []) if isinstance(x, int)]
        elif shape.startswith('objlist:'):
            k = shape.split(':', 1)[1]
            out = [x.get(k) for x in (value or []) if isinstance(x, dict) and isinstance(x.get(k), int)]
        elif shape == 'dictlists':
            out = [i for v in (value or {}).values() if isinstance(v, list) for i in v if isinstance(i, int)]
        elif shape == 'dictvalues':
            out = [v for v in (value or {}).values() if isinstance(v, int)]
        elif shape.startswith('option:'):
            _o, _k, f = shape.split(':')
            out = [x for x in ((value or {}).get(f) or []) if isinstance(x, int)]
    except Exception:   # noqa: BLE001 – an unexpected shape is left as it is
        return []
    return out


def json_map(value, shape, mp):
    """The same value with every id re-pointed through mp; an id mp does not know is dropped (never someone else)."""
    if shape == 'list':
        return [mp[x] for x in (value or []) if isinstance(x, int) and x in mp] if isinstance(value, list) else value
    if shape.startswith('objlist:'):
        k = shape.split(':', 1)[1]
        out = []
        for x in value or []:
            if isinstance(x, dict) and isinstance(x.get(k), int):
                x = dict(x, **{k: mp.get(x[k])})
            out.append(x)
        return out
    if shape == 'dictlists':
        return {kk: [mp[i] for i in v if isinstance(i, int) and i in mp] if isinstance(v, list) else v for kk, v in (value or {}).items()}
    if shape == 'dictvalues':
        return {kk: mp[v] for kk, v in (value or {}).items() if not isinstance(v, int) or v in mp} if isinstance(value, dict) else value
    if shape.startswith('option:'):
        _o, _k, f = shape.split(':')
        if isinstance(value, dict) and isinstance(value.get(f), list):
            return dict(value, **{f: [mp[x] for x in value[f] if isinstance(x, int) and x in mp]})
    return value


USER_FIELDS = ('id', 'username', 'email', 'first_name', 'last_name', 'is_active', 'is_ess', 'password', 'date_joined', 'last_login')


def user_columns(tables=None):
    """[(table, column)] of the company tables that keep a login's id as a plain number."""
    from django.apps import apps
    from django.db import models as M
    tenant = set(getattr(settings, 'TENANT_APPS', []))
    out = []
    for m in apps.get_models():
        if m._meta.app_config.name not in tenant:
            continue
        t = m._meta.db_table
        if tables is not None and t not in tables:
            continue
        for f in m._meta.concrete_fields:
            if isinstance(f, M.IntegerField) and not f.is_relation and USER_NAME.search(f.name) and (t, f.column) not in NOT_USERS:
                out.append((t, f.column))
    return out


def file_columns(tables=None):
    """[(table, column)] of the company tables with uploaded files (FileField / ImageField)."""
    from django.apps import apps
    from django.db import models as M
    tenant = set(getattr(settings, 'TENANT_APPS', []))
    out = []
    for m in apps.get_models():
        if m._meta.app_config.name not in tenant:
            continue
        t = m._meta.db_table
        if tables is not None and t not in tables:
            continue
        for f in m._meta.concrete_fields:
            if isinstance(f, M.FileField):
                out.append((t, f.column))
    return out


def _json(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (bytes, memoryview)):
        return None
    return v


def _rows(cur, sql, params=None):
    cur.execute(sql, params or [])
    cols = [c[0] for c in cur.description]
    return [{c: _json(v) for c, v in zip(cols, r)} for r in cur.fetchall()]


def _exists(cur, schema, table):
    cur.execute('SELECT 1 FROM pg_tables WHERE schemaname = %s AND tablename = %s', [schema, table])
    return cur.fetchone() is not None


def _cols(cur, schema, table):
    cur.execute('SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s', [schema, table])
    return {r[0] for r in cur.fetchall()}


def _pg_tool(name):
    for d in (getattr(settings, 'ZEO_PG_BIN', ''), '/usr/lib/postgresql/16/bin', '/usr/bin', '/usr/local/bin'):
        if d and os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return name


def export_company(schema, out, passwords=True, files=True, stdout=None, db_params=None):
    """v1.107.2 db_params: the connection of an own database (ZEO Cloud Premium) – the caller pins 'default' to it too"""
    say = (lambda s: stdout.write(s)) if stdout else (lambda s: None)
    if not SAFE.match(schema or '') or schema in ('public', 'zeo_template'):
        raise CommandError('Give the schema of a company (python manage.py zeo_export_company --list).')
    connection.set_schema_to_public()
    with connection.cursor() as cur:
        comp = _rows(cur, 'SELECT * FROM public."UserManagement_company" WHERE schema_name = %s', [schema])
        if not comp:
            raise CommandError(f'No company with the schema {schema} on this server.')
        comp = comp[0]
        cur.execute('SELECT 1 FROM pg_namespace WHERE nspname = %s', [schema])
        if not cur.fetchone():
            raise CommandError(f'The company {schema} has no data on this database (is it in another database?).')
        # tables and rows
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY 1", [schema])
        tables = [r[0] for r in cur.fetchall()]
        counts = {}
        for t in tables:
            cur.execute(f'SELECT count(*) FROM "{schema}"."{t}"')
            counts[t] = cur.fetchone()[0]
        migrations = []
        if 'django_migrations' in tables:
            cur.execute(f'SELECT app, name FROM "{schema}".django_migrations ORDER BY id')
            migrations = [list(r) for r in cur.fetchall()]
        # foreign keys into the shared (public) tables and the rows they point to
        cur.execute("""SELECT ct.relname, a.attname, cf.relname, af.attname
                         FROM pg_constraint c
                         JOIN pg_class ct ON ct.oid = c.conrelid JOIN pg_namespace nt ON nt.oid = ct.relnamespace
                         JOIN pg_class cf ON cf.oid = c.confrelid JOIN pg_namespace nf ON nf.oid = cf.relnamespace
                         JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                         JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = c.confkey[1]
                        WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1 AND nt.nspname = %s AND nf.nspname = 'public'
                        ORDER BY 1, 2""", [schema])
        fks = [list(r) for r in cur.fetchall()]
        ref_ids = {}
        for t, col, ref, refcol in fks:
            cur.execute(f'SELECT DISTINCT "{col}" FROM "{schema}"."{t}" WHERE "{col}" IS NOT NULL')
            ref_ids.setdefault((ref, refcol), set()).update(r[0] for r in cur.fetchall())
        # logins kept as plain numbers
        ucols = [(t, c) for t, c in user_columns(set(tables)) if c in _cols(cur, schema, t)]
        user_ids = set(ref_ids.get(('UserManagement_customuser', 'id'), set()))
        for t, c in ucols:
            cur.execute(f'SELECT DISTINCT "{c}" FROM "{schema}"."{t}" WHERE "{c}" IS NOT NULL')
            user_ids.update(r[0] for r in cur.fetchall())
        # members, the company's shared rows
        cur.execute('SELECT customuser_id FROM public."UserManagement_customuser_tenants" WHERE company_id = %s', [comp['id']])
        members = sorted({r[0] for r in cur.fetchall()})
        company_rows = {}
        for table, col, kind in COMPANY_ROWS:
            if not _exists(cur, 'public', table):
                continue
            company_rows[table] = _rows(cur, f'SELECT * FROM public."{table}" WHERE "{col}" = %s ORDER BY 1',
                                        [comp['id'] if kind == 'id' else schema])
        for table in ('ZeoCloud_companyadmin', 'ZeoCloud_companyaccess', 'UserManagement_usernotificationinbox'):
            for r in company_rows.get(table, []):
                for k in ('user_id', 'by_id'):
                    if r.get(k):
                        user_ids.add(r[k])
        user_ids |= set(members)
        group_ids = set(ref_ids.get(('auth_group', 'id'), set()))
        for t, c, ref in INT_REFS:
            if t in tables and c in _cols(cur, schema, t):
                cur.execute(f'SELECT DISTINCT "{c}" FROM "{schema}"."{t}" WHERE "{c}" IS NOT NULL')
                ids = {r[0] for r in cur.fetchall()}
                (user_ids if ref == U else group_ids if ref == G else set()).update(ids)
        for t, c, shape, ref in JSON_REFS:
            if t not in tables or c not in _cols(cur, schema, t):
                continue
            where = 'WHERE key = %s' if shape.startswith('option:') else ''
            cur.execute(f'SELECT "{c}" FROM "{schema}"."{t}" {where}', [shape.split(':')[1]] if where else [])
            for (v,) in cur.fetchall():
                if isinstance(v, str):
                    try:
                        v = json.loads(v)
                    except ValueError:
                        continue
                (user_ids if ref == U else group_ids).update(json_ids(v, shape))
        # the company's own roles, and the roles of its members
        company_groups = []
        if 'ZeoApps_companygroup' in tables:
            gc = _cols(cur, schema, 'ZeoApps_companygroup')
            company_groups = _rows(cur, f'SELECT group_id{", template_id" if "template_id" in gc else ""}{", display_name" if "display_name" in gc else ""} '
                                        f'FROM "{schema}"."ZeoApps_companygroup" ORDER BY id')
            for r in company_groups:
                group_ids.update(x for x in (r.get('group_id'), r.get('template_id')) if x)
        cur.execute('SELECT utp.profile_id, g.group_id FROM public.permissions_usertenantpermissions utp '
                    'JOIN public.permissions_usertenantpermissions_groups g ON g.usertenantpermissions_id = utp.id WHERE utp.profile_id = ANY(%s)',
                    [members or [0]])
        rows_m = cur.fetchall()
        # a role of another company on this server (listed in its ZeoApps_companygroup, or named "… [<other schema>]") stays behind:
        # only the company's own roles, the roles its records use and the shared standard roles come along
        cur.execute("SELECT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relname = 'ZeoApps_companygroup' "
                    "AND c.relkind IN ('r', 'p') AND n.nspname <> %s", [schema])
        elsewhere = set()
        for (other,) in cur.fetchall():
            cur.execute(f'SELECT group_id FROM "{other}"."ZeoApps_companygroup"')
            elsewhere |= {r[0] for r in cur.fetchall()}
        mine = {r.get('group_id') for r in company_groups} | set(group_ids)
        cur.execute('SELECT id, name FROM public.auth_group WHERE id = ANY(%s)', [sorted({g for _u, g in rows_m}) or [0]])
        gname = dict(cur.fetchall())
        suffix = re.compile(r' \[([a-z0-9_]+)\]$')
        memberships = {}
        for uid, gid in rows_m:
            sm = suffix.search(gname.get(gid, ''))
            if gid in mine or (gid not in elsewhere and not (sm and sm.group(1) != schema)):
                memberships.setdefault(str(uid), []).append(gid)
                group_ids.add(gid)
        cur.execute('SELECT id FROM public."UserManagement_customuser" WHERE id = ANY(%s)', [sorted(user_ids)])
        user_ids = {r[0] for r in cur.fetchall()}   # logins deleted on this server cannot be brought along
        ucol = _cols(cur, 'public', 'UserManagement_customuser')
        fields = [f for f in USER_FIELDS if f in ucol]
        users = _rows(cur, f'SELECT {", ".join(chr(34) + f + chr(34) for f in fields)}, is_superuser, is_staff '
                           f'FROM public."UserManagement_customuser" WHERE id = ANY(%s) ORDER BY id', [sorted(user_ids)])
        if not passwords:
            for u in users:
                u['password'] = ''
        shared = {'UserManagement_customuser': users}
        ref_ids[('auth_group', 'id')] = group_ids
        for (ref, refcol), ids in sorted(ref_ids.items()):
            if ref == 'UserManagement_customuser' or not ids:
                continue
            shared[ref] = _rows(cur, f'SELECT * FROM public."{ref}" WHERE "{refcol}" = ANY(%s) ORDER BY 1', [sorted(ids)])
        # the company's own country / currency / state and the content types of the roles' permissions
        for col, ref in (('country_id', 'Core_cntry_mstr'), ('currency_id', 'Core_crncy_mstr'), ('state_id', 'Core_state_mstr')):
            v = comp.get(col)
            if v and not any(r.get('id') == v for r in shared.get(ref, [])):
                shared.setdefault(ref, []).extend(_rows(cur, f'SELECT * FROM public."{ref}" WHERE id = %s', [v]))
        # the rows those rows point to in turn (a state's country …), until nothing new is found
        for _round in range(6):
            added = False
            for ref in [t for t in list(shared) if t not in ('UserManagement_customuser',)]:
                cur.execute("""SELECT a.attname, cf.relname, af.attname FROM pg_constraint c
                                 JOIN pg_class ct ON ct.oid = c.conrelid JOIN pg_namespace nt ON nt.oid = ct.relnamespace
                                 JOIN pg_class cf ON cf.oid = c.confrelid JOIN pg_namespace nf ON nf.oid = cf.relnamespace
                                 JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                                 JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = c.confkey[1]
                                WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1 AND nt.nspname = 'public' AND ct.relname = %s
                                  AND nf.nspname = 'public'""", [ref])
                for col, tgt, tcol in cur.fetchall():
                    if tgt == 'UserManagement_customuser':
                        continue
                    want = {r.get(col) for r in shared[ref] if r.get(col) is not None}
                    have = {r.get(tcol) for r in shared.get(tgt, [])}
                    need = sorted(want - have)
                    if need:
                        shared.setdefault(tgt, []).extend(_rows(cur, f'SELECT * FROM public."{tgt}" WHERE "{tcol}" = ANY(%s)', [need]))
                        added = True
            if not added:
                break
        groups = shared.get('auth_group', [])
        if groups:   # roles: their permissions by app and code name
            perms = _rows(cur, 'SELECT gp.group_id, ct.app_label, ct.model, p.codename FROM public.auth_group_permissions gp '
                               'JOIN public.auth_permission p ON p.id = gp.permission_id JOIN public.django_content_type ct ON ct.id = p.content_type_id '
                               'WHERE gp.group_id = ANY(%s)', [[g['id'] for g in groups]])
            for g in groups:
                g['_permissions'] = [[p['app_label'], p['model'], p['codename']] for p in perms if p['group_id'] == g['id']]
        owned = {}
        for r in company_rows.get('ZeoCloud_sharedrowowner', []):
            owned.setdefault(r['model'], []).append(r['object_id'])
        # uploaded files
        fcols = [(t, c) for t, c in file_columns(set(tables)) if c in _cols(cur, schema, t)]
        paths = set()
        for t, c in fcols:
            cur.execute(f'SELECT DISTINCT "{c}" FROM "{schema}"."{t}" WHERE "{c}" IS NOT NULL AND "{c}" <> %s', [''])
            paths.update(r[0] for r in cur.fetchall())
        for r in company_rows.get('ZeoCloud_mediafile', []):
            paths.add(r['path'])
        if comp.get('logo'):
            paths.add(comp['logo'])
    version = ''
    for p in (os.path.join(settings.BASE_DIR, 'VERSION'), os.path.join(os.path.dirname(settings.BASE_DIR), 'VERSION')):
        if os.path.exists(p):
            version = open(p).read().strip()
            break
    db = db_params or settings.DATABASES['default']
    work = tempfile.mkdtemp(prefix='zeoexp')
    try:
        say(f'Company {comp["name"]} ({schema}): {len(tables)} tables, {sum(counts.values()):,} rows, {len(users)} logins')
        env = dict(os.environ)
        if db.get('PASSWORD'):
            env['PGPASSWORD'] = str(db['PASSWORD'])
        args = []
        for k, flag in (('HOST', '-h'), ('PORT', '-p'), ('USER', '-U')):
            if db.get(k):
                args += [flag, str(db[k])]
        r = subprocess.run([_pg_tool('pg_dump'), *args, '-d', db['NAME'], '-Fc', '-n', schema, '--no-owner', '--no-privileges',
                            '-f', os.path.join(work, 'schema.dump')], env=env, capture_output=True, text=True)
        if r.returncode:
            raise CommandError(f'pg_dump failed: {(r.stderr or r.stdout).strip()[:500]}')
        media = str(getattr(settings, 'MEDIA_ROOT', '') or '')
        copied, missing = [], []
        if files and media:
            root = os.path.realpath(media)
            for p in sorted(paths):
                src = os.path.realpath(os.path.join(root, p))
                if not src.startswith(root + os.sep) or not os.path.isfile(src):
                    missing.append(p)
                    continue
                dst = os.path.join(work, 'files', p)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                copied.append(p)
        manifest = {
            'format': FORMAT, 'zeo_version': version, 'made_at': datetime.now().isoformat(timespec='seconds'),
            'schema': schema, 'company': comp, 'tables': counts, 'migrations': migrations, 'foreign_keys': fks,
            'user_columns': [list(x) for x in ucols], 'file_columns': [list(x) for x in fcols],
            'members': members, 'memberships': memberships, 'company_groups': company_groups, 'shared': shared, 'owned_rows': owned, 'company_rows': company_rows,
            'files': copied, 'files_missing': missing, 'passwords': bool(passwords),
        }
        with open(os.path.join(work, 'manifest.json'), 'w', encoding='utf-8') as f:
            json.dump(manifest, f, ensure_ascii=False, indent=0, default=_json)
        sums = []
        for dp, _d, fs in os.walk(work):
            for fn in sorted(fs):
                full = os.path.join(dp, fn)
                h = hashlib.sha256()
                with open(full, 'rb') as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b''):
                        h.update(chunk)
                sums.append(f'{h.hexdigest()}  {os.path.relpath(full, work)}')
        with open(os.path.join(work, 'SHA256SUMS'), 'w') as f:
            f.write('\n'.join(sorted(sums, key=lambda s: s.split('  ', 1)[1])) + '\n')
        tmp = out + '.part'
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            for dp, _d, fs in os.walk(work):
                for fn in fs:
                    full = os.path.join(dp, fn)
                    z.write(full, os.path.relpath(full, work))
        os.replace(tmp, out)
        try:
            os.chmod(out, 0o600)
        except OSError:
            pass
        say(f'Written {out} ({os.path.getsize(out) / 1e6:.1f} MB): {len(copied)} files' + (f', {len(missing)} not found' if missing else ''))
        return manifest
    finally:
        shutil.rmtree(work, ignore_errors=True)


class Command(BaseCommand):
    help = 'Export one company of this (on-premise) server for ZEO Cloud'

    def add_arguments(self, p):
        p.add_argument('--schema', default='')
        p.add_argument('--out', default='')
        p.add_argument('--no-passwords', action='store_true', help='leave the password hashes out (the users set a new password)')
        p.add_argument('--no-files', action='store_true', help='leave the uploaded files out')
        p.add_argument('--list', action='store_true')
        p.add_argument('--db', default='', help='v1.107.2 ZEO Cloud: the own database (key) the company lives in – the way from ZEO Cloud to on-premise')

    def handle(self, *a, **o):
        if o['list']:
            connection.set_schema_to_public()
            with connection.cursor() as cur:
                cur.execute('SELECT schema_name, name FROM public."UserManagement_company" WHERE schema_name NOT IN (%s, %s) ORDER BY 1', ['public', 'zeo_template'])
                for s, n in cur.fetchall():
                    self.stdout.write(f'{s:40} {n}')
            return
        out = o['out'] or f'{o["schema"]}-{datetime.now():%Y%m%d-%H%M}.zeoc'
        if o.get('db'):   # v1.107.2 a ZEO Cloud company in an own database
            from django.conf import settings as _s
            from ZeoCloud import dbrouting
            params = dbrouting.params_of(o['db'], _s.DATABASES['default'])
            if params is None:
                raise CommandError(f'No own database {o["db"]}.')
            with dbrouting.pin(o['db']):
                export_company(o['schema'], out, passwords=not o['no_passwords'], files=not o['no_files'], stdout=self.stdout, db_params=params)
        else:
            export_company(o['schema'], out, passwords=not o['no_passwords'], files=not o['no_files'], stdout=self.stdout)
