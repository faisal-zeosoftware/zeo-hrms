"""v1.106.17 – a company moved from the shared cloud to an own database and back, complete (63 checks).

    Run ONLY on a throw-away copy of a test database – it links two companies to cloud accounts, makes own databases,
    moves companies, adds a customer and a user and removes old copies:
        createdb -T <test database> zeo_move_copy
        ZEO_DB_NAME=zeo_move_copy ZEO_CLOUD=1 ZEO_MOVE_TEST_DB=zeo_move_copy \
        ZT_SCHEMA=<company A> ZT_SCHEMA_B=<company B> ZT_ADMIN=<administrator user name> python3 tests/cloud_move_1_106_17_test.py
    Company A should have Accounting and HR sample data. Both companies end in the shared cloud again; drop the copy afterwards.
"""
import os, sys, json, time, hashlib, subprocess, datetime as dt
DB = os.environ.get('ZEO_DB_NAME', '')
if not DB or os.environ.get('ZEO_MOVE_TEST_DB') != DB:
    sys.exit('Run on a throw-away copy only: set ZEO_MOVE_TEST_DB to the name of that copy (the same as ZEO_DB_NAME).')
sys.path.insert(0, os.getcwd()); os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'zeo.settings')
import warnings; warnings.filterwarnings('ignore')
import django
django.setup()
from rest_framework.test import APIClient
from UserManagement.models import CustomUser
SCH = os.environ['ZT_SCHEMA']
admin = CustomUser.objects.get(username=os.environ['ZT_ADMIN'])


def client(user=admin, lang=None):
    c = APIClient(); c.force_authenticate(user=user)
    return c


def call(method, path, data=None, user=admin, lang=None, **params):
    from urllib.parse import urlencode
    c = client(user, lang)
    url = f'/{path.lstrip("/")}?{urlencode({"schema": SCH, **params})}'
    r = getattr(c, method)(url, data or {}, format='json') if method != 'get' else c.get(url)
    try:
        body = r.json()
    except Exception:
        body = r.content[:300]
    return r.status_code, body

from django.conf import settings
from zeo.tz import today as _zt_today   # the same day as the move's (the company's day, not the server's UTC day)
from django.core.management import call_command
from django_tenants.utils import schema_context
settings.ZEO_MOVE_SETTLE = 1
from ZeoCloud import owndb, dbrouting, services as S
from ZeoCloud.models import Account, AccountCompany, DatabaseServer, MoveJob, PlatformAdmin, Plan
from UserManagement.models import company as Company
A_SCH, B_SCH = SCH, os.environ['ZT_SCHEMA_B']
RES = []
def ck(ref, name, ok, info=''):
    RES.append((ref, name, 'Passed' if ok else 'Failed', str(info)[:500]))
    print(('PASS ' if ok else 'FAIL ') + f'{ref} {name}' + ('' if ok else f'  -> {str(info)[:500]}'), flush=True)
def T(): return time.strftime('%H:%M:%S')

# ---------------------------------------------------------------- helpers
def fingerprint(key, schema):
    """{table: (rows, md5 of every row)} and {sequence: last value} of one schema in one database."""
    c = owndb.conn(key)
    with c.cursor() as cur:
        cur.execute("select tablename from pg_tables where schemaname=%s order by 1", [schema]); tabs = [r[0] for r in cur.fetchall()]
        out = {}
        for t in tabs:
            cur.execute(f'select count(*), md5(coalesce(string_agg(x::text, %s order by x::text), %s)) from "{schema}"."{t}" x', ['\x1e', ''])
            out[t] = tuple(cur.fetchone())
        cur.execute("select sequencename, last_value from pg_sequences where schemaname=%s", [schema]); seq = dict(cur.fetchall())
    return out, seq
def where(schema):
    dbrouting.forget(); S.forget(schema)
    return owndb.where_is(schema)
def wait_job(job_id, secs=900):
    for _ in range(secs * 2):
        j = MoveJob.objects.get(pk=job_id)
        if j.state not in ('waiting', 'running'): return j
        time.sleep(0.5)
    return MoveJob.objects.get(pk=job_id)
def last_jobs(schema, after_id):
    return list(MoveJob.objects.filter(schema=schema, id__gt=after_id).order_by('id'))
REPORTS = ['gl-trial-balance', 'gl-profit-loss', 'gl-balance-sheet', 'gl-general-ledger', 'gl-ar-ageing', 'gl-ap-ageing', 'gl-vat201',
           'employees', 'headcount', 'leave-balance', 'payroll-register', 'gratuity', 'documents', 'loans',
           'inv-ledger', 'inv-valuation', 'sal-invoice', 'sal-order', 'crm-pipeline', 'inv-movement']
CLOCK = {'pj-sla-breaches': ('over',)}
def app_snapshot(schema, user=admin, keys=None):
    """What the user sees: reports with fixed dates, the employee list, the company dashboard."""
    global SCH
    old, SCH = SCH, schema
    try:
        out = {}
        for k in (keys or REPORTS):
            st, b = call('get', f'dashboard/api/reports/{k}/', user=user, **{'from': '2026-01-01', 'to': '2026-12-04'})
            if st == 200 and isinstance(b, dict):
                b = {kk: vv for kk, vv in b.items() if kk in ('columns', 'rows', 'totals', 'summary')}
                if k in CLOCK:   # minutes since a deadline – moves with the clock between two runs
                    b['rows'] = [{kk: vv for kk, vv in r.items() if kk not in CLOCK[k]} for r in b.get('rows', [])]
            out[k] = (st, hashlib.md5(json.dumps(b, sort_keys=True, default=str).encode()).hexdigest(), len(b.get('rows', [])) if isinstance(b, dict) else 0)
        return out
    finally:
        SCH = old
def tb_total(schema):
    global SCH
    old, SCH = SCH, schema
    try:
        st, b = call('get', 'dashboard/api/reports/gl-trial-balance/', **{'from': '2026-01-01', 'to': '2026-12-04'})
        return st, (b.get('totals') if isinstance(b, dict) else b)
    finally:
        SCH = old
def pg_dbs():
    with owndb.conn('').cursor() as cur:
        cur.execute('SELECT datname FROM pg_database WHERE datname LIKE %s ORDER BY 1', [DB + '%'])
        return [r[0] for r in cur.fetchall()]

# ---------------------------------------------------------------- 0. set-up: two accounts on the shared cloud
print(T(), 'set-up')
S.ensure_plans()
PlatformAdmin.objects.get_or_create(user=admin)
for name, sch in (('QA Account A', A_SCH), ('QA Account B', B_SCH)):
    call_command('cloud_link', account=name, owner=admin.username, plan='advance', schemas=sch, stdout=open(os.devnull, 'w'))
accA, accB = Account.objects.get(name='QA Account A'), Account.objects.get(name='QA Account B')
compA, compB = Company.objects.get(schema_name=A_SCH), Company.objects.get(schema_name=B_SCH)
ck('MV-00', 'Two companies on the shared cloud, each in its own account', where(A_SCH) == '' and where(B_SCH) == '' and
   AccountCompany.objects.filter(company=compA, account=accA).exists() and AccountCompany.objects.filter(company=compB, account=accB).exists())
from django.contrib.auth.models import Group
with schema_context(A_SCH):
    from AskZeo.models import AgentPermission
    g = Group.objects.order_by('id').first()
    AgentPermission.objects.get_or_create(group=g)
ck('MV-06', f'Set-up: a record of the company linked to a role ({g.name}) – a shared row the own database must also have', True)
# v1.107.24 (P4) a user who has left the company but still has a record in it – made here (the test database may have no such user)
LEFT_USER = CustomUser.objects.filter(username='qa_left_user').first() or CustomUser.objects.create_user(username='qa_left_user', email='qa_left_user@example.test', password='Qa!x' + 'z' * 10)
with schema_context(A_SCH):
    from django.apps import apps as _apps
    _done = None
    for _m in _apps.get_models():
        if _m._meta.app_label in ('UserManagement', 'auth', 'admin', 'contenttypes', 'sessions', 'ZeoCloud', 'django_tenants'):
            continue
        for _f in _m._meta.fields:
            if getattr(_f, 'related_model', None) is CustomUser and _f.null:
                try:
                    _row = _m.objects.exclude(**{_f.name: None}).order_by('pk').first()
                except Exception:   # noqa: BLE001
                    _row = None
                if _row is not None:
                    _m.objects.filter(pk=_row.pk).update(**{_f.name: LEFT_USER})
                    _done = f'{_m._meta.label}.{_f.name} #{_row.pk}'
                    break
        if _done:
            break
ck('MV-07', f'Set-up: a record of the company points to a user who is not in the company ({_done})', bool(_done) and not LEFT_USER.tenants.filter(pk=compA.pk).exists())
APP_A0, APP_B0 = app_snapshot(A_SCH), app_snapshot(B_SCH)
ALL = [r['key'] for r in call('get', 'dashboard/api/reports/')[1]['reports']]; t0 = time.time()
ALL_A0 = app_snapshot(A_SCH, keys=ALL); print(T(), f'{len(ALL)} reports read in {time.time()-t0:.0f} s')
# v1.107.24 (P4) the fingerprint after the reports were read once: a first read may bring stored details up to date (e.g. the probation
# end date to a confirmation date typed on the Job form); a second read writes nothing (checked by MV-08), so the move alone is compared
FA0, SA0 = fingerprint('', A_SCH); FB0, SB0 = fingerprint('', B_SCH)
app_snapshot(A_SCH, keys=ALL)
FA0b, SA0b = fingerprint('', A_SCH)
ck('MV-08', 'Reading every report a second time changes no table and no numbering sequence', FA0 == FA0b and SA0 == SA0b,
   [t for t in FA0 if FA0[t] != FA0b.get(t)][:10] + [x for x in SA0 if SA0[x] != SA0b.get(x)][:10])
print(T(), f'A: {len(FA0)} tables, {sum(v[0] for v in FA0.values()):,} rows, {len(SA0)} sequences; B: {len(FB0)} tables')
ck('MV-01', f'Reports open before the move ({sum(1 for v in APP_A0.values() if v[0]==200)} of {len(REPORTS)} answer for A)',
   sum(1 for v in APP_A0.values() if v[0] == 200) >= len(REPORTS) - 3, {k: v[0] for k, v in APP_A0.items() if v[0] != 200})

# ---------------------------------------------------------------- 1. checks before a move
c = client()
st, b = c.post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'own'}, format='json'), None
ck('MV-02', 'To own database is refused while the plan is not Premium (409)', st.status_code == 409, st.content[:200])
st = c.post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'shared'}, format='json')
ck('MV-03', 'Moving a company to where it already is: refused with a message', st.status_code == 409 and 'already' in st.content.decode().lower(), st.content[:200])
from rest_framework.test import APIClient as _AC
anon = _AC().post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'own'}, format='json')
ck('MV-04', 'The console move is refused without signing in', anon.status_code in (401, 403), anon.status_code)
from UserManagement.models import CustomUser
plain = CustomUser.objects.exclude(pk=admin.pk).exclude(pk__in=PlatformAdmin.objects.values('user_id')).first()
if plain:
    r = client(plain).post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'own'}, format='json')
    ck('MV-05', 'The console move is for Adept staff only (403 for another user)', r.status_code == 403, r.status_code)

# ---------------------------------------------------------------- 2. shared -> own database (console, one company)
accA.plan = Plan.objects.get(code='premium'); accA.save(update_fields=['plan'])
before_jobs = MoveJob.objects.order_by('-id').values_list('id', flat=True).first() or 0
t0 = time.time()
r = c.post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'own'}, format='json')
ck('MV-10', 'Move to own database starts (202) and shows its steps', r.status_code == 202 and r.json().get('state') in ('waiting', 'running', 'done'), r.content[:300])
job1 = wait_job(r.json()['id']); secs = time.time() - t0
accA.refresh_from_db(); srv = DatabaseServer.objects.filter(account=accA).first()
ck('MV-11', f'Move finished ({secs:.0f} s): {job1.tables} tables, {job1.rows:,} rows', job1.state == 'done', (job1.state, job1.error, job1.log[-400:]))
ck('MV-12', 'Own database made (PostgreSQL database, state ready) and the account is on own hosting',
   srv and srv.state == 'ready' and srv.name in pg_dbs() and accA.hosting == 'own' and accA.db_alias == srv.key, (srv and (srv.name, srv.state), pg_dbs(), accA.hosting, accA.db_alias))
KEY = srv.key
ck('MV-13', 'The company now lives in the own database; the main database keeps only the old copy',
   where(A_SCH) == KEY and owndb.schema_exists(KEY, A_SCH) and not owndb.schema_exists('', A_SCH) and owndb.schema_exists('', job1.old_copy),
   (where(A_SCH), job1.old_copy))
ck('MV-14', f'Old copy kept 7 days ({job1.old_copy}, until {job1.keep_until})', job1.keep_until and (job1.keep_until - _zt_today()).days in (6, 7, 8), job1.keep_until)
FA1, SA1 = fingerprint(KEY, A_SCH)
diff = [t for t in FA0 if FA0[t] != FA1.get(t)]
ck('MV-15', f'Every table and row identical after the move ({len(FA1)} tables, checksum of every row)', set(FA0) == set(FA1) and not diff, diff[:10])
ck('MV-16', f'Every numbering sequence identical ({len(SA1)})', SA0 == SA1, [s for s in SA0 if SA0[s] != SA1.get(s)][:10])
APP_A1 = app_snapshot(A_SCH)
ALL_A1 = app_snapshot(A_SCH, keys=ALL)
dif = [k for k in ALL if ALL_A1[k] != ALL_A0[k]]
ck('MV-17b', f'Every report of every app ({len(ALL)}) gives the same answer from the own database ({sum(1 for v in ALL_A0.values() if v[0]==200)} with rows)', not dif, dif[:20])
ck('MV-17', f'Every report gives the same figures from the own database ({len(REPORTS)} reports)', APP_A1 == APP_A0, [k for k in REPORTS if APP_A1[k] != APP_A0[k]])
with owndb.conn(KEY).cursor() as cur:
    cur.execute('select count(*) from public."UserManagement_customuser"'); nu = cur.fetchone()[0]
    cur.execute('select count(*) from public."django_content_type"'); nct = cur.fetchone()[0]
    cur.execute("select count(*) from pg_namespace where nspname in (%s, %s)", [B_SCH, 'zeo_template']); other = cur.fetchone()[0]
ck('MV-18', f'Users ({nu}) and the shared masters were copied to the own database', nu >= 1 and nct > 100, (nu, nct))
ck('MV-19', "No other company's data is in the own database", other == 0, other)
FB1, SB1 = fingerprint('', B_SCH)
ck('MV-20', 'The other company (account B) is untouched: same rows, same reports, still in the main database',
   FB1 == FB0 and SB1 == SB0 and where(B_SCH) == '' and app_snapshot(B_SCH) == APP_B0)
mv = c.get(f'/cloud/api/console/moves/{job1.id}/').json()
ck('MV-21', 'The move screen shows where from / to, tables, rows and can be rolled back', mv.get('from') == 'Shared cloud' and mv.get('to') == 'Own database'
   and mv.get('tables') == job1.tables and mv.get('can_back') is True, {k: mv.get(k) for k in ('from', 'to', 'tables', 'rows', 'can_back', 'percent')})

# ---------------------------------------------------------------- 3. working in the own database
from rest_framework_simplejwt.tokens import AccessToken
jc = _AC(); jc.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(admin)))
r = jc.get(f'/dashboard/api/reports/gl-trial-balance/?schema={A_SCH}&from=2026-01-01&to=2026-12-04')
ck('MV-30', 'Signing in with a token and opening a report works in the own database', r.status_code == 200, r.status_code)
SCH = A_SCH
st, p = call('post', 'zeo-masters/api/r/partner/', {'kind': 'individual', 'name': 'QA Moved Customer', 'is_customer': True})
pid = p.get('id') if isinstance(p, dict) else None
ck('MV-31', 'A new record is saved in the own database', st in (200, 201) and pid, (st, str(p)[:200]))
with owndb.conn(KEY).cursor() as cur:
    cur.execute(f'select count(*) from "{A_SCH}"."ZeoMasters_partner" where name=%s', ['QA Moved Customer']); in_own = cur.fetchone()[0]
with owndb.conn('').cursor() as cur:
    cur.execute(f'select count(*) from "{job1.old_copy}"."ZeoMasters_partner" where name=%s', ['QA Moved Customer']); in_old = cur.fetchone()[0]
ck('MV-32', 'It is written to the own database only (not the old copy in the main database)', in_own == 1 and in_old == 0, (in_own, in_old))
with owndb.conn(KEY).cursor() as cur:
    cur.execute(f'select max(id) from "{A_SCH}"."ZeoMasters_partner" where name<>%s', ['QA Moved Customer']); mx = cur.fetchone()[0]
ck('MV-33', 'Its number continues the old numbering (no clash)', pid and mx and pid > mx, (pid, mx))
nu_user = CustomUser.objects.create_user(username='qa_moved_user', email='qa_moved_user@example.test', password='Qa!x' + 'y' * 10)
from ZeoCloud.services import grant_admin
grant_admin(nu_user, compA)
owndb.push_user(nu_user.pk, keys=[KEY])
with owndb.conn(KEY).cursor() as cur:
    cur.execute('select count(*) from public."UserManagement_customuser" where username=%s', ['qa_moved_user']); pushed = cur.fetchone()[0]
ck('MV-34', 'A user added to the company afterwards is copied to the own database', pushed == 1, pushed)
st, _ = call('get', 'dashboard/api/reports/employees/', user=nu_user)
ck('MV-35', 'That user can open the company in the own database', st == 200, st)
SCH = B_SCH
st, _ = call('get', 'dashboard/api/reports/employees/')
ck('MV-36', 'The other company still opens from the main database at the same time', st == 200, st)
SCH = A_SCH
with owndb.conn(KEY).cursor() as cur:
    cur.execute('select count(*) from public."UserManagement_customuser" where username=%s', ['qa_left_user']); exu = cur.fetchone()[0]
    cur.execute('select count(*) from public.auth_group where id=%s', [g.pk]); exg = cur.fetchone()[0]
ck('MV-37', 'A user who has left the company but still has records (activities) and the role used by a record are in the own database', exu == 1 and exg == 1, (exu, exg))
with schema_context(A_SCH):
    names = list(AgentPermission.objects.order_by('group__name').values_list('group__name', flat=True))
ck('MV-38', 'The record linked to a role still shows its role in the own database', names == [g.name], names)
r = subprocess.run([sys.executable, 'manage.py', 'cloud_migrate'], capture_output=True, text=True, env=os.environ, timeout=1800)
pend = subprocess.run([sys.executable, 'manage.py', 'showmigrations', '--plan'], capture_output=True, text=True, env=os.environ).stdout.count('[ ]')
ck('MV-39', 'Update after a new version (cloud_migrate): main and own database migrated, the company in its own database too, nothing left unapplied',
   r.returncode == 0 and 'Done' in r.stdout and pend == 0 and tb_total(A_SCH)[0] == 200, (r.returncode, r.stdout[-300:], r.stderr[-300:], pend))
import tempfile
bdir = tempfile.mkdtemp(prefix='zeomvbk')
r = subprocess.run([sys.executable, 'manage.py', 'zeo_backup', '--dir', bdir, '--schema', A_SCH, '--no-media', '--no-encrypt', '--keep', '0'], capture_output=True, text=True, env=os.environ, timeout=1800)
dumps = [os.path.join(dp, f) for dp, _d, fs in os.walk(bdir) for f in fs]
has = False
for f in dumps:
    if f.endswith(('.dump', '.sql', '.gz', '.zst')):
        lst = subprocess.run(['pg_restore', '-l', f], capture_output=True, text=True).stdout
        has = has or ('ZeoMasters_partner' in lst and A_SCH in lst)
ck('MV-3A', 'Backup of the company while it is in its own database: made and it holds the company tables (with the new customer)', r.returncode == 0 and has, (r.returncode, r.stdout[-300:], r.stderr[-300:], dumps[:5]))
FA2, SA2 = fingerprint(KEY, A_SCH)

# ---------------------------------------------------------------- 4. guard rails
r = c.post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'own', 'db': KEY}, format='json')
ck('MV-40', 'Moving to the own database again: refused ("already there")', r.status_code == 409, r.content[:200])
with owndb.conn('').cursor() as cur:
    cur.execute(f'CREATE SCHEMA "{A_SCH}"')
r = c.post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'shared'}, format='json')
jb = wait_job(r.json()['id']) if r.status_code == 202 else None
with owndb.conn('').cursor() as cur:
    cur.execute(f'DROP SCHEMA "{A_SCH}"')
ck('MV-41', 'Target already holds a schema of that name: the move stops before copying, the company stays and works',
   jb and jb.state == 'failed' and 'already has' in jb.error and where(A_SCH) == KEY and tb_total(A_SCH)[0] == 200, (jb and (jb.state, jb.error)))
real_tool = owndb._tool
owndb._tool = lambda n: '/bin/false' if n == 'pg_restore' else real_tool(n)
r = c.post(f'/cloud/api/console/customers/{accA.pk}/moves/', {'company': compA.pk, 'to': 'shared'}, format='json')
jb = wait_job(r.json()['id'])
owndb._tool = real_tool
FA3, SA3 = fingerprint(KEY, A_SCH)
ck('MV-42', 'Copy fails half way (restore error): the move is marked failed, the half copy is removed, the company stays where it was',
   jb.state == 'failed' and where(A_SCH) == KEY and not owndb.schema_exists('', A_SCH) and not AccountCompany.objects.get(company=compA).moving and FA3 == FA2,
   (jb.state, jb.error[:200], where(A_SCH)))
ck('MV-43', 'After the failed move the company opens normally (not left "being moved")', tb_total(A_SCH)[0] == 200)
link = AccountCompany.objects.get(company=compA); link.moving = True; link.save(update_fields=['moving']); S.forget(A_SCH)
st, b = call('get', 'dashboard/api/reports/employees/')
link.moving = False; link.save(update_fields=['moving']); S.forget(A_SCH)
ck('MV-44', 'While a company is being moved its users get "being moved – try again shortly" (503), not an error', st == 503, (st, str(b)[:200]))
running = MoveJob.objects.create(account=accA, company=compA, schema=A_SCH, source=KEY, target='', state='running')
try:
    owndb.start_move(compA, '', run_now=True); dup = False
except owndb.MoveError as e:
    dup = 'already being moved' in str(e)
running.delete()
ck('MV-45', 'A second move of the same company while one runs: refused', dup)
fails = MoveJob.objects.filter(schema=A_SCH, state='failed').count()
r = c.post(f'/cloud/api/console/moves/{jb.id}/', {'back': True}, format='json')
ck('MV-46', 'Only a finished move can be rolled back (a failed one: refused)', r.status_code == 409, r.content[:200])

# ---------------------------------------------------------------- 5. own database -> shared (roll back the first move)
t0 = time.time()
r = c.post(f'/cloud/api/console/moves/{job1.id}/', {'back': True}, format='json')
ck('MV-50', 'Roll back the move: the company goes back to the shared cloud (202)', r.status_code == 202, r.content[:300])
job2 = wait_job(r.json()['id']); secs = time.time() - t0
job1.refresh_from_db()
ck('MV-51', f'Move back finished ({secs:.0f} s): {job2.tables} tables, {job2.rows:,} rows', job2.state == 'done' and job1.state == 'rolled_back', (job2.state, job2.error, job1.state))
ck('MV-52', 'The company is in the main database again; the own database keeps only the old copy',
   where(A_SCH) == '' and owndb.schema_exists('', A_SCH) and not owndb.schema_exists(KEY, A_SCH) and owndb.schema_exists(KEY, job2.old_copy), (where(A_SCH), job2.old_copy))
FA4, SA4 = fingerprint('', A_SCH)
ck('MV-53', 'Every table, row and sequence came back as it was in the own database – including the new customer',
   FA4 == FA2 and SA4 == SA2, [t for t in FA2 if FA2[t] != FA4.get(t)][:10])
with owndb.conn('').cursor() as cur:
    cur.execute(f'select count(*) from "{A_SCH}"."ZeoMasters_partner" where name=%s', ['QA Moved Customer']); back_has = cur.fetchone()[0]
ck('MV-54', 'The customer made in the own database is in the main database now', back_has == 1)
APP_A4 = app_snapshot(A_SCH)
ch = [k for k in REPORTS if APP_A4[k] != APP_A0[k]]
ck('MV-55', 'Reports after the round trip = before, except those that list customers (one customer added)', set(ch) <= {'sal-invoice', 'sal-order', 'crm-pipeline', 'gl-ar-ageing'} and APP_A4['gl-trial-balance'] == APP_A0['gl-trial-balance'], ch)
ck('MV-56', 'Signing in with a token works again from the main database',
   jc.get(f'/dashboard/api/reports/gl-trial-balance/?schema={A_SCH}&from=2026-01-01&to=2026-12-04').status_code == 200)

# ---------------------------------------------------------------- 6. whole account by plan change: B advance -> premium -> advance
FB5, SB5 = fingerprint('', B_SCH); APP_B5 = app_snapshot(B_SCH); FA5, SA5 = fingerprint('', A_SCH)
last = MoveJob.objects.order_by('-id').values_list('id', flat=True).first()
t0 = time.time()
r = c.post(f'/cloud/api/console/customers/{accB.pk}/change-plan/', {'plan': 'premium'}, format='json')
ck('MV-60', 'Plan change to Premium starts the move of every company of the account', r.status_code == 200 and r.json().get('moving') == [compB.pk], (r.status_code, r.content[:300]))
time.sleep(2)
jobs = last_jobs(B_SCH, last); jb = wait_job(jobs[-1].id) if jobs else None; secs = time.time() - t0
accB.refresh_from_db(); srvB = DatabaseServer.objects.filter(account=accB).first()
ck('MV-61', f'Account B moved to its own database ({secs:.0f} s)', jb and jb.state == 'done' and srvB and where(B_SCH) == srvB.key and accB.hosting == 'own', (jb and (jb.state, jb.error), where(B_SCH)))
ck('MV-62', 'Each account has its own database; B is not in A\'s database or the other way round',
   srvB and srvB.key != KEY and srvB.name != srv.name and not owndb.schema_exists(KEY, B_SCH) and not owndb.schema_exists(srvB.key, A_SCH))
FB6, SB6 = fingerprint(srvB.key, B_SCH)
ck('MV-63', 'Every table, row and sequence of B identical in its own database', FB6 == FB5 and SB6 == SB5)
ck('MV-64', 'B\'s reports the same from its own database', app_snapshot(B_SCH) == APP_B5)
ck('MV-65', 'Account A untouched by B\'s move', fingerprint('', A_SCH) == (FA5, SA5) and where(A_SCH) == '')
last = MoveJob.objects.order_by('-id').values_list('id', flat=True).first()
r = c.post(f'/cloud/api/console/customers/{accB.pk}/change-plan/', {'plan': 'advance'}, format='json')
time.sleep(2)
jobs = last_jobs(B_SCH, last); jb = wait_job(jobs[-1].id) if jobs else None
accB.refresh_from_db(); srvB.refresh_from_db()
ck('MV-66', 'Plan change back to Advance moves B to the shared cloud', r.status_code == 200 and jb and jb.state == 'done' and where(B_SCH) == '' and accB.hosting == 'shared' and accB.db_alias == '',
   (r.status_code, jb and (jb.state, jb.error), where(B_SCH), accB.hosting))
FB7, SB7 = fingerprint('', B_SCH)
ck('MV-67', 'B identical after the round trip (every table, row and sequence)', FB7 == FB5 and SB7 == SB5)
ck('MV-68', 'B\'s reports after the round trip = before', app_snapshot(B_SCH) == APP_B5)
ck('MV-69', 'The empty own database of B is retired (no company left in it)', srvB.state in ('retired', 'removed') or srvB.inactive, srvB.state)

# ---------------------------------------------------------------- 7. second round trip of A by command line (no drift), then clean-up
r = subprocess.run([sys.executable, 'manage.py', 'cloud_move', '--schemas', A_SCH, '--to', 'own', '--settle', '1'], capture_output=True, text=True, env=os.environ)
ok1 = where(A_SCH) == KEY
r2 = subprocess.run([sys.executable, 'manage.py', 'cloud_move', '--schemas', A_SCH, '--to', 'shared', '--settle', '1'], capture_output=True, text=True, env=os.environ)
FA8, SA8 = fingerprint('', A_SCH)
ck('MV-70', 'Command line: cloud_move --to own and --to shared again – identical after a second round trip (no drift)',
   ok1 and where(A_SCH) == '' and FA8 == FA5 and SA8 == SA5, (ok1, r.stdout[-200:], r.stderr[-300:], r2.stdout[-200:], r2.stderr[-300:]))
lst = subprocess.run([sys.executable, 'manage.py', 'cloud_move', '--list'], capture_output=True, text=True, env=os.environ).stdout
ck('MV-71', 'cloud_move --list shows every move with its state', lst.count(A_SCH) >= 5 and 'done' in lst and 'failed' in lst, lst[:300])
olds = [j.old_copy for j in MoveJob.objects.filter(state__in=('done', 'rolled_back')).exclude(old_copy='')]
removed = owndb.drop_old_copies(today=_zt_today() + dt.timedelta(days=3))
left3 = [o for o in olds if owndb.schema_exists('', o) or any(owndb.schema_exists(k, o) for k in DatabaseServer.objects.filter(state='ready').values_list('key', flat=True))]
ck('MV-72', 'Old copies are kept within 7 days', len(left3) == len(olds), (len(left3), len(olds), removed))
removed = owndb.drop_old_copies(today=_zt_today() + dt.timedelta(days=8))
left8 = [o for o in olds if owndb.schema_exists('', o) or any(owndb.schema_exists(k, o) for k in DatabaseServer.objects.filter(state='ready').values_list('key', flat=True))]
ck('MV-73', f'Old copies are removed after 7 days ({len(olds)} removed)', not left8, (left8, removed))
ck('MV-74', 'Removing old copies never touches the live companies', owndb.schema_exists('', A_SCH) and owndb.schema_exists('', B_SCH) and fingerprint('', A_SCH)[0] == FA8)
try:
    owndb.retire_empty(); owndb.drop_retired(today=_zt_today() + dt.timedelta(days=31))
except Exception as e:
    print('drop_retired', e)
ck('MV-75', 'Empty own databases are dropped 30 days after they are retired', srvB.name not in pg_dbs(), pg_dbs())
print(f"\n{sum(r[2]=='Passed' for r in RES)} passed, {sum(r[2]=='Failed' for r in RES)} failed of {len(RES)}")
sys.exit(1 if any(r[2] == 'Failed' for r in RES) else 0)
