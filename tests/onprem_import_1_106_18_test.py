"""v1.106.18 – a company from an on-premise ZEO server into ZEO Cloud (shared cloud and own database): complete test.

Needs throw-away copies only (the test refuses otherwise):
  ZT_CLOUD_DB   ZEO Cloud (a copy, migrated to this version; ZEO_DB_NAME must be the same)
  ZT_ONPREM_DB  an on-premise server of this version with the companies ZT_SCHEMA (Accounting / HR sample data) and ZT_SCHEMA_B
  ZT_OLD_DB     an on-premise server of an older version (1.106.12 or newer) with the company ZT_SCHEMA
  ZT_OLD_REF_DB a copy of ZT_OLD_DB migrated to this version (the reference for the reports of the older import)
  ZT_ONPREM_ADMIN / ZT_CLOUD_ADMIN  a system administrator of each
  ZT_OLD_ADMIN_EMAIL  the e-mail of ZT_OLD_DB's system administrator (default admin@qatest.ae)
  ZT_EMP_PREFIX  the employee code prefix of company ZT_SCHEMA's users (FRC: FRC-001, FRC-003 must exist)

  ZEO_DB_NAME=$ZT_CLOUD_DB ZEO_CLOUD=1 ZEO_IMPORT_TEST_OK=$ZT_CLOUD_DB python3 tests/onprem_import_1_106_18_test.py
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile

E = os.environ
CLOUD, ONP, OLD, OLDREF = E.get('ZT_CLOUD_DB', ''), E.get('ZT_ONPREM_DB', ''), E.get('ZT_OLD_DB', ''), E.get('ZT_OLD_REF_DB', '')
A, B = E.get('ZT_SCHEMA', ''), E.get('ZT_SCHEMA_B', '')
HERE = os.getcwd()
PY = sys.executable


def on(db, code, cloud=False):
    """Run Django code against another database (an on-premise server) in its own process; returns its last line as JSON."""
    env = dict(E, ZEO_DB_NAME=db)
    if not cloud:
        env.pop('ZEO_CLOUD', None)
    pre = ('import os, sys, json, django; sys.path.insert(0, os.getcwd()); os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zeo.settings");'
           'import warnings; warnings.filterwarnings("ignore"); django.setup()\n')
    r = subprocess.run([PY, '-c', pre + code], cwd=HERE, env=env, capture_output=True, text=True, timeout=7200)
    out = [x for x in r.stdout.splitlines() if x.startswith('@@')]
    if r.returncode or not out:
        raise RuntimeError(f'{db}: {r.stderr[-1500:]}')
    return json.loads(out[-1][2:])


def manage(db, *args, cloud=False):
    env = dict(E, ZEO_DB_NAME=db)
    if not cloud:
        env.pop('ZEO_CLOUD', None)
    return subprocess.run([PY, 'manage.py', *args], cwd=HERE, env=env, capture_output=True, text=True, timeout=7200)


if __name__ == '__main__':
    if not CLOUD or E.get('ZEO_DB_NAME') != CLOUD or E.get('ZEO_IMPORT_TEST_OK') != CLOUD or not (ONP and OLD and OLDREF and A and B):
        sys.exit('Throw-away copies only: set ZT_CLOUD_DB (= ZEO_DB_NAME = ZEO_IMPORT_TEST_OK), ZT_ONPREM_DB, ZT_OLD_DB, ZT_OLD_REF_DB, ZT_SCHEMA, ZT_SCHEMA_B.')

sys.path.insert(0, HERE)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'zeo.settings')
import warnings  # noqa: E402
warnings.filterwarnings('ignore')
import django  # noqa: E402
django.setup()
from django.conf import settings  # noqa: E402
from django.contrib.auth import authenticate  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402
from UserManagement.models import CustomUser, company as Company  # noqa: E402
from ZeoCloud import onprem, owndb, services as S  # noqa: E402
from ZeoCloud.models import AccountCompany, CompanyAdmin, DatabaseServer, Plan, PlatformAdmin, SharedRowOwner  # noqa: E402
settings.ZEO_MOVE_SETTLE = 0
RES = []
MEDIA = str(settings.MEDIA_ROOT)


def ck(ref, name, ok, info=''):
    RES.append((ref, name, 'Passed' if ok else 'Failed', str(info)[:600]))
    print(('PASS ' if ok else 'FAIL ') + f'{ref} {name}' + ('' if ok else f'  -> {str(info)[:600]}'), flush=True)


def T():
    return time.strftime('%H:%M:%S')


# ---------------------------------------------------------------- what a company holds, comparable across servers
FP = r'''
from django.db import connection
from ZeoCloud.onprem import _match_keys, _cols
def fp(schema, skip):
    with connection.cursor() as cur:
        cur.execute("select tablename from pg_tables where schemaname=%s order by 1", [schema])
        out = {}
        for (t,) in cur.fetchall():
            drop = [c for (tt, c) in skip if tt == t]
            cur.execute(f'select count(*), md5(coalesce(string_agg((to_jsonb(zq_x) - %s::text[])::text, %s order by (to_jsonb(zq_x) - %s::text[])::text), %s)) from "{schema}"."{t}" zq_x', [drop, chr(30), drop, ''])
            out[t] = list(cur.fetchone())
        return out
def ident(schema, cols):
    """for every (table, column, shared table): {row id: what the value names} – a login by e-mail / name, a list row by its key"""
    out = {}
    with connection.cursor() as cur:
        keys = {}
        for t, c, ref in cols:
            cur.execute("select 1 from information_schema.columns where table_schema=%s and table_name=%s and column_name=%s", [schema, t, c])
            if not cur.fetchone():
                continue
            if ref == 'UserManagement_customuser':
                expr = "coalesce(lower(zq_r.email), zq_r.username)"
            elif ref == 'django_content_type':
                expr = "zq_r.app_label || '.' || zq_r.model"
            elif ref == 'auth_group':   # a company's own role is "<name> [<schema>]" – compared by <name>
                expr = "regexp_replace(zq_r.name, ' (\\(\\d+\\) )?\\[[a-z0-9_]+\\]$', '')"
            else:
                if ref not in keys:
                    keys[ref] = _match_keys(cur, ref, list(_cols(cur, ref)))
                expr = " || '|' || ".join(f'coalesce(zq_r."{k}"::text, %s)' % "''" for k in keys[ref])
            cur.execute("select a.attname from pg_index i join pg_attribute a on a.attrelid=i.indrelid and a.attnum=any(i.indkey) where i.indrelid=%s::regclass and i.indisprimary", [f'"{schema}"."{t}"'])
            pk = [r[0] for r in cur.fetchall()]
            pkx = " || '|' || ".join(f'zq_x."{p}"::text' for p in pk) if pk else 'zq_x.ctid::text'
            cur.execute(f'select {pkx}, {expr} from "{schema}"."{t}" zq_x join public."{ref}" zq_r on zq_r.id = zq_x."{c}"')
            out[f'{t}.{c}'] = dict(cur.fetchall())
    return out
'''


def mapped_columns(m):
    from ZeoAdmin.management.commands.zeo_export_company import INT_REFS
    cols = [(t, c, ref) for t, c, ref, _r in m['foreign_keys']]
    cols += [(t, c, 'UserManagement_customuser') for t, c in m['user_columns']]
    cols += [(t, c, ref) for t, c, ref in INT_REFS if ref != 'UserManagement_company']
    return cols


def skip_of(m):
    from ZeoAdmin.management.commands.zeo_export_company import INT_REFS, JSON_REFS
    return ([[t, c] for t, c, _r in mapped_columns(m)] + [list(x) for x in m['file_columns']] + [[t, c] for t, c, _r in INT_REFS]
            + [[t, c] for t, c, _s, _r in JSON_REFS] + [['django_migrations', 'id'], ['django_migrations', 'applied'],
                                                       ['ZeoApps_companygroup', 'id'], ['ZeoApps_companygroup', 'created_at'],
                                                       ['ZeoApps_companyoption', 'changed_at']])   # re-saved when the owner is made administrator


ROLE_ROWS = 'ZeoApps_companygroup'   # the import may add company copies of standard roles here (checked in IM-4C / IM-4E)


def table_diff(src, dst):
    return [t for t in src['fp'] if t != ROLE_ROWS and src['fp'][t] != dst['fp'].get(t)]


def ident_diff(src, dst):
    out = []
    for k, rows in src['id'].items():
        d = dst['id'].get(k, {})
        if any(d.get(pk) != v for pk, v in rows.items()) or (not k.startswith(ROLE_ROWS) and set(d) - set(rows)):
            out.append(k)
    return out


def fp_on(db, schema, m, cloud=False):
    return on(db, FP + f'print("@@" + json.dumps({{"fp": fp({schema!r}, {skip_of(m)!r}), "id": ident({schema!r}, {mapped_columns(m)!r})}}))', cloud=cloud)


def fp_here(key, schema, m):
    ns = {}
    exec(FP, ns)
    ns['connection'] = owndb.conn(key)
    return {'fp': ns['fp'](schema, skip_of(m)), 'id': ns['ident'](schema, mapped_columns(m))}


REPORTS = r'''
import json
from rest_framework.test import APIClient
from UserManagement.models import CustomUser
def reps(schema, user, only=None):
    u = CustomUser.objects.get(username=user)
    c = APIClient(); c.force_authenticate(user=u)
    keys = only or [r['key'] for r in c.get(f'/dashboard/api/reports/?schema={schema}').json()['reports']]
    out = {}
    for k in keys:
        r = c.get(f'/dashboard/api/reports/{k}/?schema={schema}&from=2026-01-01&to=2026-12-04')
        try:
            b = r.json()
        except Exception:
            b = None
        if isinstance(b, dict):
            b = {kk: vv for kk, vv in b.items() if kk in ('columns', 'rows', 'totals', 'summary')}
            if k == 'pj-sla-breaches':
                b['rows'] = [{x: y for x, y in rr.items() if x != 'over'} for rr in b.get('rows', [])]
        txt = json.dumps(b, sort_keys=True, default=str).replace(schema, '<company>')   # a renamed schema is in some column keys
        out[k] = [r.status_code, hashlib.md5(txt.encode()).hexdigest()]
    return out
import hashlib
'''


def reports_on(db, schema, user, cloud=False, only=None):
    return on(db, REPORTS + f'print("@@" + json.dumps(reps({schema!r}, {user!r}, {only!r})))', cloud=cloud)


def reports_here(schema, user, only=None):
    ns = {}
    exec(REPORTS, ns)
    return ns['reps'](schema, user, only)


def report_diff(db, src_schema, src_user, src, dst_schema, dst_user, dst):
    """Reports that differ; those are read again on both sides once (a report with "days left" read on both sides of the
    company's midnight differs by a day)."""
    rd = [k for k in src if src[k] != dst.get(k)]
    if not rd:
        return []
    a = reports_on(db, src_schema, src_user, only=rd)
    b = reports_here(dst_schema, dst_user, only=rd)
    return [k for k in rd if a[k] != b.get(k)]


def counts():
    from django.contrib.auth.models import Group
    from Core.models import Nationality as nationality
    with owndb.conn('').cursor() as cur:
        cur.execute("select count(*) from pg_namespace where nspname not like 'pg_%' and nspname <> 'information_schema'")
        ns = cur.fetchone()[0]
    return {'users': CustomUser.objects.count(), 'groups': Group.objects.count(), 'nationalities': nationality.objects.count(),
            'companies': Company.objects.count(), 'links': AccountCompany.objects.count(), 'schemas_main': ns,
            'owners': SharedRowOwner.objects.count(), 'admins': CompanyAdmin.objects.count(),
            'imported_files': sum(len(f) for _d, _s, f in os.walk(os.path.join(MEDIA, 'imported')))}


def export(db, schema, out, *extra):
    r = manage(db, 'zeo_export_company', '--schema', schema, '--out', out, *extra)
    return r.returncode == 0 and os.path.exists(out), (r.stdout[-300:] + r.stderr[-600:])


def manifest(path):
    return json.loads(zipfile.ZipFile(path).read('manifest.json'))


def sha(p):
    return hashlib.sha256(open(p, 'rb').read()).hexdigest()


tmp = tempfile.mkdtemp(prefix='zeoimptest')
print(T(), 'set-up')
# ---------------------------------------------------------------- 0. the on-premise server: cases worth bringing over
SETUP = r'''
from django.db import connection
from django.contrib.auth.models import Group, Permission
from django_tenants.utils import schema_context
from UserManagement.models import CustomUser, company as Company
from ZeoCloud.models import SharedRowOwner, CompanyAdmin, SecurityPolicy, MediaFile
from Core.models import Nationality as nationality
from ZeoAdmin.management.commands.zeo_export_company import user_columns, file_columns
import os
S = %r
comp = Company.objects.get(schema_name=S)
out = {}
alice = CustomUser.objects.create_user(username='alice.onprem', email='alice@acme.test', password='x' * 12); alice.tenants.add(comp)
dev = CustomUser.objects.create_user(username='%s', email='devadmin@onprem.test', password='y' * 12); dev.tenants.add(comp)
u3 = CustomUser.objects.get(username=os.environ.get('ZT_EMP_PREFIX', 'FRC') + '-003'); u3.set_password('Onprem#2026x'); u3.save()
from tenant_users.tenants.models import UserTenantPermissions
hrm = Group.objects.get(name='HR Manager')
for x in (alice, dev):
    UserTenantPermissions.objects.get_or_create(profile=x, defaults={'is_superuser': False, 'is_staff': False})[0].groups.add(hrm)
CompanyAdmin.objects.update_or_create(user=CustomUser.objects.get(username=os.environ.get('ZT_EMP_PREFIX', 'FRC') + '-001'), company=comp, defaults={'admin': True})
nat = nationality.objects.create(N_name='Atlantean')
SharedRowOwner.objects.create(model='Core.nationality', object_id=nat.pk, schema_name=S)
g = Group.objects.create(name='QA On-prem Role'); g.permissions.add(*Permission.objects.order_by('id')[:3])
SecurityPolicy.objects.update_or_create(schema=S, defaults={'min_length': 12})
media = str(__import__('django.conf', fromlist=['settings']).settings.MEDIA_ROOT)
os.makedirs(os.path.join(media, 'onprem_test'), exist_ok=True)
open(os.path.join(media, 'onprem_test', 'contract.pdf'), 'wb').write(b'%%PDF-1.4 on-premise contract ' + os.urandom(64))
open(os.path.join(media, 'onprem_test', 'logo.png'), 'wb').write(b'\x89PNG on-premise logo ' + os.urandom(64))
comp.logo = 'onprem_test/logo.png'; comp.save()
with schema_context(S):
    from EmpManagement.models import emp_master
    e = emp_master.objects.order_by('id').first(); e.emp_nationality_id = nat.pk; e.save(update_fields=['emp_nationality'])
    from AskZeo.models import AgentPermission
    AgentPermission.objects.get_or_create(group=g)
    with connection.cursor() as cur:
        for t, c in file_columns():
            cur.execute("select 1 from pg_tables where schemaname=%%s and tablename=%%s", [S, t])
            if not cur.fetchone():
                continue
            cur.execute(f'select id from "{S}"."{t}" order by id limit 1')
            r = cur.fetchone()
            if r:
                cur.execute(f'update "{S}"."{t}" set "{c}" = %%s where id = %%s', ['onprem_test/contract.pdf', r[0]])
                out['file_row'] = [t, c, r[0]]
                MediaFile.objects.create(path='onprem_test/contract.pdf', schema=S, model=t, object_id=str(r[0]), field=c)
                break
        for t, c in user_columns():
            cur.execute("select 1 from information_schema.columns where table_schema=%%s and table_name=%%s and column_name=%%s and is_nullable='YES'", [S, t, c])
            if not cur.fetchone():
                continue
            cur.execute(f'select id from "{S}"."{t}" order by id limit 1')
            r = cur.fetchone()
            if r:
                cur.execute(f'update "{S}"."{t}" set "{c}" = 99999 where id = %%s', [r[0]])
                out['ghost'] = [t, c, r[0]]
                break
print('@@' + json.dumps(out))
'''
setup = on(ONP, SETUP % (A, 'devadmin'))
ck('IM-00', f'On-premise set-up: a login with a ZEO Cloud e-mail, a user name taken on ZEO Cloud, a password, an explicit administrator, a company-made nationality, a new role, sign-in rules, files, a former login still referenced ({setup.get("ghost")})',
   bool(setup.get('file_row')) and bool(setup.get('ghost')), setup)
cadmin = CustomUser.objects.get(username=E.get('ZT_CLOUD_ADMIN', 'devadmin'))
PlatformAdmin.objects.get_or_create(user=cadmin)
alice_cloud = CustomUser.objects.create_user(username='alice', email='alice@acme.test', password='Cloud#2026alice')
alice_hash = alice_cloud.password
dev_hash, dev_email = cadmin.password, cadmin.email
owner_b = CustomUser.objects.create_user(username='owner.b', email='owner.b@acme.test', password='Cloud#2026owner')
owner_c = CustomUser.objects.create_user(username='owner.c', email='owner.c@acme.test', password='Cloud#2026ownerc')
S.ensure_plans()
accA = S.create_account('QA Import A', cadmin.email, Plan.objects.get(code='advance'), owner=cadmin, apps=[])
accB = S.create_account('QA Import B', owner_b.email, Plan.objects.get(code='premium'), owner=owner_b, apps=[])
accC = S.create_account('QA Import C', owner_c.email, Plan.objects.get(code='advance'), owner=owner_c, apps=[])
accS = S.create_account('QA Import Standard', owner_c.email, Plan.objects.get(code='standard'), owner=owner_c, apps=[])
others = [c.schema_name for c in Company.objects.exclude(schema_name__in=['public', 'zeo_template'])]
OTHERS0 = {s: fp_here('', s, {'foreign_keys': [], 'user_columns': [], 'file_columns': []})['fp'] for s in others}
cadmin_admin_of = {c.schema_name for c in Company.objects.all() if CompanyAdmin.objects.filter(user=cadmin, company=c, admin=True).exists()}

# ---------------------------------------------------------------- 1. the export changes nothing on the on-premise server
reports_on(ONP, A, 'qaadmin')   # v1.107.24 (P4) the on-premise server in use: a first read may bring stored details up to date (a second writes nothing)
pre = on(ONP, 'from django.db import connection\n' + FP + f'print("@@" + json.dumps({{"fp": fp({A!r}, []), "users": __import__("UserManagement.models", fromlist=["CustomUser"]).CustomUser.objects.count()}}))')
fA = os.path.join(tmp, 'a.zeoc')
ok, info = export(ONP, A, fA)
post = on(ONP, 'from django.db import connection\n' + FP + f'print("@@" + json.dumps({{"fp": fp({A!r}, []), "users": __import__("UserManagement.models", fromlist=["CustomUser"]).CustomUser.objects.count()}}))')
mA = manifest(fA) if ok else {}
ck('IM-01', f'Export on the on-premise server: {len(mA.get("tables", {}))} tables, {sum(mA.get("tables", {}).values()):,} rows, '
   f'{len(mA.get("shared", {}).get("UserManagement_customuser", []))} logins, {len(mA.get("files", []))} files, checksums', ok and mA.get('files'), info)
ck('IM-02', 'The export changes nothing on the on-premise server (every table and the logins)', pre == post)
names = zipfile.ZipFile(fA).namelist()
ck('IM-03', 'The file holds the data dump, the manifest, the files and a checksum of each; it is readable by its owner only',
   {'schema.dump', 'manifest.json', 'SHA256SUMS'} <= set(names) and any(n.startswith('files/') for n in names) and oct(os.stat(fA).st_mode)[-3:] == '600', names[:5])
srcA = fp_on(ONP, A, mA)
repA_src = reports_on(ONP, A, 'qaadmin')

# ---------------------------------------------------------------- 2. refusals – nothing changes
C0 = counts()
fbad = os.path.join(tmp, 'bad.zeoc')
with zipfile.ZipFile(fA) as zi, zipfile.ZipFile(fbad, 'w') as zo:
    for n in zi.namelist():
        d = zi.read(n)
        if n == 'manifest.json':
            d = d.replace(b'"rows"', b'"rowz"', 1) if b'"rows"' in d else d + b' '
        zo.writestr(n, d)
try:
    onprem.import_company(fbad, accA); bad = 'imported'
except onprem.ImportError_ as e:
    bad = str(e)
ck('IM-10', 'A damaged file is refused (checksum)', 'checksum' in bad, bad)
fnew = os.path.join(tmp, 'newer.zeoc')
m2 = dict(mA); m2['migrations'] = mA['migrations'] + [['Core', '9999_from_the_future']]
with zipfile.ZipFile(fA) as zi, zipfile.ZipFile(fnew, 'w') as zo:
    sums = []
    for n in zi.namelist():
        d = json.dumps(m2).encode() if n == 'manifest.json' else zi.read(n)
        if n != 'SHA256SUMS':
            zo.writestr(n, d); sums.append(f'{hashlib.sha256(d).hexdigest()}  {n}')
    zo.writestr('SHA256SUMS', '\n'.join(sums) + '\n')
try:
    onprem.import_company(fnew, accA); newer = 'imported'
except onprem.ImportError_ as e:
    newer = str(e)
ck('IM-11', 'An export from a newer ZEO version is refused ("update ZEO Cloud first")', 'newer' in newer, newer)
try:
    onprem.import_company(fA, accA, to='own'); r = 'imported'
except onprem.ImportError_ as e:
    r = str(e)
ck('IM-12', 'Own database on a plan without own databases: refused', 'Premium' in r, r)
AccountCompany.objects.create(company=Company.objects.get(schema_name=others[0]), account=accS)   # the Standard plan's one company
try:
    onprem.import_company(fA, accS, schema='qa_std_two'); r = 'imported'
except onprem.ImportError_ as e:
    r = str(e)
ck('IM-13', 'The plan limit counts imported companies (Standard: one – the second is refused)', 'allows' in r or 'all are in use' in r, r)
try:
    onprem.import_company(fA, accA, schema=others[0]); r = 'imported'
except onprem.ImportError_ as e:
    r = str(e)
ck('IM-14', 'A schema name ZEO Cloud already has is refused when asked for by name', 'already' in r, r)
real = onprem._psql
calls = {'n': 0}


def failing(key, f, single=True):
    calls['n'] += 1
    if f.endswith('post.sql'):
        raise owndb.MoveError('psql failed: simulated failure while making the keys')
    return real(key, f, single)


C1 = counts()
onprem._psql = failing
try:
    onprem.import_company(fA, accA, schema='qa_fail_half'); r = 'imported'
except onprem.ImportError_ as e:
    r = str(e)
onprem._psql = real
C2 = counts()
ck('IM-15', 'A failure half way (after the data was copied): everything undone – no schema, company, login, role, master row or file left',
   'simulated' in r and C2 == C1 and not owndb.schema_exists('', 'qa_fail_half'), (r[:120], {k: (C1[k], C2[k]) for k in C1 if C1[k] != C2[k]}))

# ---------------------------------------------------------------- 3. older version → shared cloud (account A)
fO = os.path.join(tmp, 'old.zeoc')
ok, info = export(OLD, A, fO)
mO = manifest(fO) if ok else {}
older, missing = onprem.version_check(mO) if ok else ([], ['?'])
ck('IM-20', f'Export of an older server ({mO.get("zeo_version")}): {len(older)} updates to run, nothing unknown', ok and older and not missing, (info, older[:3], missing[:3]))
srcO = fp_on(OLDREF, A, mO)
repO_src = reports_on(OLDREF, A, 'qaadmin')
t0 = time.time()
repO = onprem.import_company(fO, accA)
sO = repO['schema']
ck('IM-21', f'Imported into the shared cloud in {time.time() - t0:.0f} s as {sO} ({repO["tables"]} tables, {repO["rows"]:,} rows, {repO["updates"]} updates run)',
   owndb.where_is(sO) == '' and owndb.schema_exists('', sO))
pend = manage(CLOUD, 'showmigrations', cloud=True)
with owndb.conn('').cursor() as cur:
    cur.execute(f'select count(*) from "{sO}".django_migrations')
    nmig = cur.fetchone()[0]
ck('IM-22', f'The older company is brought up to date: every migration of this version recorded ({nmig})', nmig >= len(mO['migrations']) + len(older), (nmig, len(mO['migrations']), len(older)))
dstO = fp_here('', sO, mO)
diff = table_diff(srcO, dstO)
ck('IM-23', f'Every table and row the same as the on-premise company brought up to date ({len(dstO["fp"])} tables; references compared by what they name)', not diff, diff[:10])
idiff = ident_diff(srcO, dstO)
ck('IM-24', f'Every reference to a login, role, content type or master row names the same thing ({len(srcO["id"])} columns)', not idiff, idiff[:10])
qa_cloud = CustomUser.objects.filter(email__iexact=E.get('ZT_OLD_ADMIN_EMAIL', 'admin@qatest.ae')).first()   # the older server's system administrator
repO_dst = reports_here(sO, cadmin.username)   # a system administrator on both sides: every record
rd = report_diff(OLDREF, A, 'qaadmin', repO_src, sO, cadmin.username, repO_dst)
ck('IM-25', f'All {len(repO_src)} reports give the same answer as on the on-premise server ({sum(1 for v in repO_src.values() if v[0] == 200)} with rows)', not rd, rd[:15])
repO_adm = reports_here(sO, qa_cloud.username)
ra = report_diff(OLDREF, A, 'qaadmin', repO_src, sO, qa_cloud.username, repO_adm)
ck('IM-26', 'The on-premise system administrator, now administrator of this company only, sees the same reports – except the secret recipes '
   '(Manufacturing), which stay with the people named on them', set(ra) <= {'mfg-bomop', 'mfg-bomoutput', 'mfg-bomsub', 'mfg-bom', 'mfg-bomline'}, ra)

# ---------------------------------------------------------------- 4. this version → own database of a Premium account (B), name clash
t0 = time.time()
repB = onprem.import_company(fA, accB, to='own')
sB, keyB = repB['schema'], repB['database']
srvB = DatabaseServer.objects.get(key=keyB)
ck('IM-30', f'Imported into the own database {srvB.name} in {time.time() - t0:.0f} s; the schema name was taken, so it is {sB}',
   sB == f'{A[:58]}_2' and repB['renamed_from'] == A and owndb.where_is(sB) == keyB and owndb.schema_exists(keyB, sB) and not owndb.schema_exists('', sB), repB)
dstB = fp_here(keyB, sB, mA)
diff = table_diff(srcA, dstB)
ck('IM-31', f'Every table and row identical to the on-premise company ({len(dstB["fp"])} tables, checksum of every row without the re-pointed columns)', not diff, diff[:10])
idiff = ident_diff(srcA, dstB)
ck('IM-32', f'Every reference names the same login, role, content type or master row ({len(srcA["id"])} columns)', not idiff, idiff[:10])
with owndb.conn(keyB).cursor() as cur:
    cur.execute('select sequencename, last_value from pg_sequences where schemaname=%s', [sB])
    seqB = dict(cur.fetchall())
seqA = on(ONP, f'from django.db import connection\nc=connection.cursor(); c.execute("select sequencename, last_value from pg_sequences where schemaname=%s", [{A!r}]); print("@@"+json.dumps(dict(c.fetchall())))')
seqA.pop('ZeoApps_companygroup_id_seq', None); seqB.pop('ZeoApps_companygroup_id_seq', None)   # company copies of roles may be added (IM-4E)
ck('IM-33', f'Every numbering sequence continues where the on-premise server was ({len(seqB)})', seqA == seqB, [k for k in seqA if seqA[k] != seqB.get(k)][:5])
compB = Company.objects.get(schema_name=sB)
cadmin.tenants.add(compB)   # a system administrator of ZEO Cloud reads every record, as the on-premise one did (removed again below)
repB_dst = reports_here(sB, cadmin.username)
rd = report_diff(ONP, A, 'qaadmin', repA_src, sB, cadmin.username, repB_dst)
cadmin.tenants.remove(compB)
ck('IM-34', f'All {len(repA_src)} reports give the same answer as on the on-premise server', not rd, rd[:15])
with owndb.conn(keyB).cursor() as cur:
    cur.execute('select count(*) from public."UserManagement_customuser"'); nu = cur.fetchone()[0]
ck('IM-35', f'The own database has its copy of the shared rows (logins {nu}, roles, masters)', nu >= len(mA['shared']['UserManagement_customuser']))

# ---------------------------------------------------------------- 5. logins, administrators and security
um = {}
for u in mA['shared']['UserManagement_customuser']:
    c = CustomUser.objects.filter(email__iexact=u['email']).first() if u.get('email') else None
    um[u['username']] = c
al = CustomUser.objects.get(username='alice')
ck('IM-40', 'A login whose e-mail is on ZEO Cloud is the same login (no second one); its password stays as it was',
   um['alice.onprem'] == al and al.password == alice_hash and CustomUser.objects.filter(email__iexact='alice@acme.test').count() == 1)
dv = CustomUser.objects.filter(email='devadmin@onprem.test').first()
cadmin.refresh_from_db()
ck('IM-41', f'A user name ZEO Cloud already has goes to another person: a new login {dv and dv.username}, the ZEO Cloud one untouched',
   dv is not None and dv.username != 'devadmin' and cadmin.password == dev_hash and cadmin.email == dev_email and
   not cadmin.tenants.filter(schema_name=sB).exists(), (dv and dv.username, repB['usernames_changed']))
newu = [CustomUser.objects.get(username=n) for n in repO['logins_new'] + repB['logins_new']]
ck('IM-42', f'Nobody becomes a system administrator of ZEO Cloud ({len(newu)} new logins, the on-premise system administrators included)',
   newu and not any(u.is_superuser or u.is_staff for u in newu) and not qa_cloud.is_superuser)
compB = Company.objects.get(schema_name=sB)
ad = {a.user.username for a in CompanyAdmin.objects.filter(company=compB, admin=True)}
ck('IM-43', 'Administrators of this company only: the on-premise system administrators, the explicit administrator and the account owner',
   {qa_cloud.username, um[E.get('ZT_EMP_PREFIX', 'FRC') + '-001'].username, owner_b.username} <= ad and not CompanyAdmin.objects.filter(user=qa_cloud, admin=True).exclude(company__schema_name__in=[sB, sO]).exists(), ad)
dvp = authenticate(username=dv.username, password='y' * 12)
ck('IM-44', 'An on-premise password still works for a login made by the import (exported with the password)', dvp is not None)
from rest_framework_simplejwt.tokens import AccessToken  # noqa: E402
jc = APIClient(); jc.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(qa_cloud)))
r1 = jc.get(f'/dashboard/api/reports/employees/?schema={sB}')
r2 = jc.get(f'/dashboard/api/reports/employees/?schema={others[0]}')
ck('IM-45', 'An imported login opens its company and not the other companies on ZEO Cloud', r1.status_code == 200 and r2.status_code in (401, 403, 404), (r1.status_code, r2.status_code))
ck('IM-46', 'Members get only this company (a new login: the imported company only)', set(dv.tenants.values_list('schema_name', flat=True)) == {sB}, list(dv.tenants.values_list('schema_name', flat=True)))
rt = repB['references_left_empty']
g = setup['ghost']
ck('IM-47', f'A login deleted on the on-premise server is left empty where it was referenced – never someone else ({rt})', rt.get(f'{g[0]}.{g[1]}') == 1, rt)
from django.contrib.auth.models import Group  # noqa: E402
grp = Group.objects.filter(name=f'QA On-prem Role [{sB}]').first()
ck('IM-48', 'A role of the company is made as the company\'s own role with its permissions; a standard role is the shared one',
   grp is not None and grp.permissions.count() == 3 and Group.objects.filter(name='HR Manager').count() == 1, grp and grp.permissions.count())
from Core.models import Nationality as nationality  # noqa: E402
nat = nationality.objects.filter(N_name='Atlantean', pk__in=SharedRowOwner.objects.filter(schema_name__in=[sO, sB], model='Core.nationality').values('object_id'))
ck('IM-49', 'A nationality the company had made is the company\'s own row on ZEO Cloud (the other companies do not see it)',
   nat.exists() and not SharedRowOwner.objects.filter(model='Core.nationality', object_id__in=nat.values('pk')).exclude(schema_name__in=[sO, sB]).exists())
from ZeoCloud.models import SecurityPolicy, MediaFile  # noqa: E402
ck('IM-4A', 'Sign-in rules come along (minimum length 12)', SecurityPolicy.objects.filter(schema=sB, min_length=12).exists())
fr = setup['file_row']
with owndb.conn(keyB).cursor() as cur:
    cur.execute(f'select "{fr[1]}" from "{sB}"."{fr[0]}" where id=%s', [fr[2]]); fv = cur.fetchone()[0]
src_file = os.path.join(MEDIA, 'onprem_test', 'contract.pdf')
ff = repB['files_folder']
ck('IM-4B', f'Files go to media/{ff} with the same content, and the record, the logo and the file register point there',
   ff.startswith('imported/') and fv == f'{ff}onprem_test/contract.pdf' and sha(os.path.join(MEDIA, fv)) == sha(src_file)
   and MediaFile.objects.filter(schema=sB, path=fv).exists() and compB.logo.name == f'{ff}onprem_test/logo.png', (fv, compB.logo.name))

with owndb.conn(keyB).cursor() as cur:
    cur.execute(f'select group_id, template_id, display_name from "{sB}"."ZeoApps_companygroup"')
    cg = cur.fetchall()
    cur.execute(f"select value from \"{sB}\".\"ZeoApps_companyoption\" where key='all_branch_groups'")
    opt = cur.fetchone()
own_g = Group.objects.filter(pk__in=[r[0] for r in cg])
elsewhere = set()
for sch in [x for x in Company.objects.values_list('schema_name', flat=True) if x not in (sB, 'public')]:
    k = owndb.where_is(sch)
    try:
        with owndb.conn(k).cursor() as cur:
            cur.execute(f'select group_id from "{sch}"."ZeoApps_companygroup"')
            elsewhere |= {r[0] for r in cur.fetchall()}
    except Exception:
        pass
ck('IM-4C', f'The company\'s own roles are new roles of this company ({", ".join(g.name for g in own_g)}) – none is another company\'s role',
   own_g.exists() and all(g.name.endswith(f'[{sB}]') for g in own_g) and not (set(own_g.values_list('pk', flat=True)) & elsewhere), [g.name for g in own_g])
ids = (json.loads(opt[0]) if isinstance(opt[0], str) else opt[0]).get('ids', []) if opt else []
ck('IM-4D', 'The "every branch" roles of the company (kept as ids inside a setting) point at the company\'s own administrators role',
   ids and set(ids) <= set(own_g.values_list('pk', flat=True)) and all('Company administrators' in Group.objects.get(pk=i).name for i in ids), ids)
from tenant_users.tenants.models import UserTenantPermissions  # noqa: E402
hr = Group.objects.get(name='HR Manager')
ag = set(UserTenantPermissions.objects.get(profile=al).groups.values_list('name', flat=True))
dg = set(UserTenantPermissions.objects.get(profile=dv).groups.values_list('name', flat=True))
ck('IM-4E', 'Roles of the members: a login also in other companies gets the company copy "HR Manager [schema]" (its rights elsewhere unchanged); a new login the role itself',
   f'HR Manager [{sB}]' in ag and 'HR Manager' not in ag and 'HR Manager' in dg, (ag, dg))

# ---------------------------------------------------------------- 6. merge: a second company into the same own database
repB2 = onprem.import_company(os.path.join(tmp, 'b.zeoc') if export(ONP, B, os.path.join(tmp, 'b.zeoc'))[0] else '', accB, to=keyB)
sB2 = repB2['schema']
ck('IM-50', f'A second on-premise company into the same own database ({sB2}): both there, each its own schema',
   owndb.where_is(sB2) == keyB and owndb.schema_exists(keyB, sB) and owndb.schema_exists(keyB, sB2))
mB = manifest(os.path.join(tmp, 'b.zeoc'))
d2 = fp_here(keyB, sB2, mB)
s2 = fp_on(ONP, B, mB)
ck('IM-51', 'The second company identical to its on-premise original', not table_diff(s2, d2) and not ident_diff(s2, d2), (table_diff(s2, d2)[:5], ident_diff(s2, d2)[:5]))
OTHERS1 = {s: fp_here('', s, {'foreign_keys': [], 'user_columns': [], 'file_columns': []})['fp'] for s in others}
ck('IM-52', f'The companies already on ZEO Cloud are untouched ({", ".join(others)})', OTHERS1 == OTHERS0)
_adm = {c.schema_name for c in Company.objects.all() if CompanyAdmin.objects.filter(user=cadmin, company=c, admin=True).exists()} - cadmin_admin_of
ck('IM-53', 'The account owner of A did not get administrator rights in the other accounts\' companies', _adm <= {sO}, sorted(_adm))

# ---------------------------------------------------------------- 7. the console (upload, check, import in the background) and no passwords
on(ONP, f"from UserManagement.models import CustomUser, company as C\nu = CustomUser.objects.create_user(username='nopw.user', email='nopw.user@acme.test', password='z' * 12); u.tenants.add(C.objects.get(schema_name={A!r}))\nprint('@@1')")
fN = os.path.join(tmp, 'nopw.zeoc')
ok, info = export(ONP, A, fN, '--no-passwords')
cc = APIClient(); cc.force_authenticate(user=cadmin)
with open(fN, 'rb') as fh:
    rc = cc.post(f'/cloud/api/console/customers/{accC.pk}/import/', {'file': fh, 'to': 'shared', 'check': '1'}, format='multipart')
chk = rc.json() if rc.status_code == 200 else {}
ck('IM-60', 'Console › Check: company, schema it will get, version, tables, rows, logins (matched by e-mail), files', rc.status_code == 200 and chk.get('ok') and chk.get('schema_here', '').startswith(A), rc.content[:300])
other = APIClient(); other.force_authenticate(user=owner_c)
with open(fN, 'rb') as fh:
    rx = other.post(f'/cloud/api/console/customers/{accC.pk}/import/', {'file': fh}, format='multipart')
ck('IM-61', 'The console import is for Adept staff only (403 for a customer)', rx.status_code == 403, rx.status_code)
with open(fN, 'rb') as fh:
    rc = cc.post(f'/cloud/api/console/customers/{accC.pk}/import/', {'file': fh, 'to': 'shared', 'schema': 'frc_console', 'name': 'Falcon Ridge (console)'}, format='multipart')
job = rc.json().get('job') if rc.status_code == 202 else None
st = {}
for _ in range(900):
    st = cc.get(f'/cloud/api/console/imports/{job}/').json() if job else {}
    if st.get('state') in ('done', 'failed'):
        break
    time.sleep(1)
ck('IM-62', f'Console › Import runs in the background with its steps and % ({len(st.get("log", []))} steps): done', st.get('state') == 'done' and st.get('percent') == 100, st.get('error') or st.get('state'))
cn = Company.objects.filter(schema_name='frc_console').first()
nw = [CustomUser.objects.get(username=n) for n in (st.get('result') or {}).get('logins_new', [])]
ck('IM-63', 'The chosen schema and name are used; exported without passwords: the new login sets a new password (cannot sign in yet)',
   cn is not None and cn.name == 'Falcon Ridge (console)' and [u.username for u in nw] == ['nopw.user'] and not any(u.has_usable_password() for u in nw)
   and not any(u.get('password') for u in manifest(fN)['shared']['UserManagement_customuser']), [u.username for u in nw])
_left = [f for f in os.listdir(os.path.join(tempfile.gettempdir(), 'zeo-imports')) if f.endswith('.zeoc')]   # v1.107.24 the folder is shared with the list imports
ck('IM-64', 'The uploaded file is removed after the import', not _left, _left[:5])

# ---------------------------------------------------------------- 8. an imported company is an ordinary company
mv = owndb.start_move(compB, '', settle=0, run_now=True)
ck('IM-70', f'The company imported into the own database moves to the shared cloud like any other ({mv.tables} tables)', mv.state == 'done' and owndb.where_is(sB) == '', mv.error)
mv2 = owndb.start_move(compB, keyB, settle=0, run_now=True)
ck('IM-71', 'And back into its own database', mv2.state == 'done' and owndb.where_is(sB) == keyB, mv2.error)
r = manage(CLOUD, 'cloud_migrate', cloud=True)
ck('IM-72', 'Update after a new version (cloud_migrate) with the imported companies', r.returncode == 0 and 'Done' in r.stdout, r.stderr[-300:])
r = manage(CLOUD, 'zeo_backup', '--dir', tmp, '--schema', sB2, '--no-media', '--no-encrypt', '--keep', '0', cloud=True)
ck('IM-73', 'Backup of an imported company in its own database', r.returncode == 0, r.stderr[-300:])
c = APIClient(); c.force_authenticate(user=qa_cloud)
st, b = None, None
r = c.post(f'/zeo-masters/api/r/partner/?schema={sO}', {'kind': 'individual', 'name': 'QA customer after import', 'is_customer': True}, format='json')
ck('IM-74', 'Work goes on in the imported company: a new customer is saved with the next number', r.status_code in (200, 201) and r.json().get('id', 0) > 0, r.status_code)
OTHERS2 = {s: fp_here('', s, {'foreign_keys': [], 'user_columns': [], 'file_columns': []})['fp'] for s in others}
ck('IM-75', 'At the end the companies already on ZEO Cloud are still untouched', OTHERS2 == OTHERS0)
print(f"\n{sum(r[2] == 'Passed' for r in RES)} passed, {sum(r[2] == 'Failed' for r in RES)} failed of {len(RES)}")
json.dump(RES, open(os.path.join(tempfile.gettempdir(), 'onprem_import_results.json'), 'w'), indent=1)
sys.exit(1 if any(r[2] == 'Failed' for r in RES) else 0)
