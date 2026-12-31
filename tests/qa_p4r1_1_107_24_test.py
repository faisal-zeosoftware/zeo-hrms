"""v1.107.24 – Priority 4 round 1 (on 1.107.23): reading must not write, one login across companies.
Run: S=<company schema> U=<administrator> [S2=<another company of the same user>] python manage.py shell < tests/qa_p4r1_1_107_24_test.py

Fixed in 1.107.24: P4-1 opening Employee history (and any screen that reads the employment details) saved the details of employees with a
confirmation date typed on the Job form on every read, though nothing changed – the plan's end date was set and the typed date put back;
P4-2 the unused leave line of a final settlement showed the day rate rounded, so its working did not multiply out.
The final settlement, loans and fixed deposits: tests/qa_p4_eos_1_107_24_test.py, tests/qa_p4_treasury_1_107_24_test.py."""
import os
import time

from django.db import connection
from rest_framework.test import APIClient
from UserManagement.models import CustomUser

S = os.environ.get('S', 'souqlaneretailllcdemo')
S2 = os.environ.get('S2', '')
R = []


def rec(n, ok, d=''):
    R.append(bool(ok)); print(('PASS ' if ok else 'FAIL ') + n + ('' if ok else f'  – {str(d)[:600]}'), flush=True)


admin = CustomUser.objects.get(username=os.environ.get('U', 'u_admin'))
c = APIClient(HTTP_HOST='localhost'); c.force_authenticate(admin)
AUDIT = ('requestlog', 'session', 'reportrun', 'usage', 'audit', 'access', 'lastseen', 'heartbeat', 'presence', 'signin', 'apikey', 'cache', 'exportlog')


def counters():
    with connection.cursor() as cur:
        cur.execute('select pg_stat_force_next_flush()')
        cur.execute("select relname, n_tup_ins, n_tup_upd, n_tup_del from pg_stat_user_tables where schemaname=%s", [S])
        return {r[0]: r[1:] for r in cur.fetchall()}


def writes(a, b):
    ch = {t: tuple(x - y for x, y in zip(b[t], a.get(t, (0, 0, 0)))) for t in b if b[t] != a.get(t)}
    return {t: v for t, v in ch.items() if not any(k in t.lower() for k in AUDIT)}


# ---------------------------------------------------------------- P4-1 Employee history twice
url = f'/dashboard/api/reports/employee-history/?schema={S}&from=2026-01-01&to=2026-12-31'
c.get(url); time.sleep(0.5)
a = counters(); r = c.get(url); time.sleep(0.5); b = counters()
w = writes(a, b)
rec(f'P4-1 Employee history opened a second time → {r.status_code}, nothing written', r.status_code == 200 and not w, w)

# ---------------------------------------------------------------- every report twice
keys = [x['key'] for x in c.get(f'/dashboard/api/reports/?schema={S}').json()['reports']]
for k in keys:
    c.get(f'/dashboard/api/reports/{k}/?schema={S}&from=2026-01-01&to=2026-12-31')
time.sleep(1); a = counters()
for k in keys:
    c.get(f'/dashboard/api/reports/{k}/?schema={S}&from=2026-01-01&to=2026-12-31')
time.sleep(1); b = counters()
w = writes(a, b)
rec(f'P4-1 all {len(keys)} reports opened a second time – nothing written', not w, w)

# ---------------------------------------------------------------- one login across companies
if S2:
    mine = set(admin.tenants.values_list('schema_name', flat=True))
    st = [c.get(f'/employee/api/Employee/?schema={x}&lite=1').status_code for x in (S, S2)]
    rec(f'one login opens both of its companies ({S}, {S2}) → {st}', (S2 in mine or admin.is_superuser) and st == [200, 200], (st, sorted(mine)))   # a system administrator: every company
    one = next((u for u in CustomUser.objects.filter(is_superuser=False, is_active=True) if set(u.tenants.values_list('schema_name', flat=True)) == {S}), None)
    if one:
        c1 = APIClient(HTTP_HOST='localhost'); c1.force_authenticate(one)
        st = [c1.get(f'/employee/api/Employee/?schema={x}&lite=1').status_code for x in (S, S2)]
        rec(f'a login of {S} only ({one.username}) is refused in {S2} → {st}', st[0] == 200 and st[1] == 403, st)

print(f'RESULT {R.count(True)} PASS {R.count(False)} FAIL', flush=True)
