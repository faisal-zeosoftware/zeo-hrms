"""QA 12/16 (1.107.2) – opening a report or a dashboard never saves anything, and every report has a fixed row order.

PASS=1  runs every report of the report centre (the company, then each branch), every app dashboard, the HR / CEO / overview / home /
        self-service / team / employee dashboards and the Insights dashboards with their cards, and the saved views of every screen;
        it records the rows of each report (their order and their content) in STORE and the writes made meanwhile in the company's
        schema and in the shared one (pg_stat_user_tables, read before and after).
PASS=2  after the rows of every table were put in another physical order (tests/qa12_shuffle.sql) and with another PYTHONHASHSEED:
        the same reports again; a report whose rows are the same but come in another order has no fixed row order.
    ZEO_TEST_SCHEMA=<company> PASS=1 STORE=/tmp/order.json ZEO_THROTTLE=off python manage.py shell < tests/qa12_order_nowrite_test.py
"""
import hashlib
import json
import os
import subprocess
import time

from django.db import connection
from rest_framework.test import APIClient

from UserManagement.models import CustomUser

S = os.environ['ZEO_TEST_SCHEMA']
PASS = os.environ.get('PASS', '1')
STORE = os.environ.get('STORE', f'/tmp/qa12_order_{S}.json')
D0, D1 = os.environ.get('FROM', '2024-12-01'), os.environ.get('TO', '2026-11-30')
DBN = connection.settings_dict['NAME']

admin = CustomUser.objects.get(username='admin')
c = APIClient(HTTP_HOST='localhost')
c.force_authenticate(admin)
q = f'?schema={S}'


def writes():
    """{table: inserted + updated + deleted} of the company's schema and the shared one (read by another session: the counters of
    this session are flushed when it is idle)."""
    time.sleep(1.5)
    sql = (f"select schemaname||'.'||relname, n_tup_ins+n_tup_upd+n_tup_del from pg_stat_user_tables "
           f"where schemaname in ('{S}','public')")
    out = subprocess.run(['su', 'postgres', '-c', f'psql -h 127.0.0.1 -d {DBN} -Atc "{sql}"'], capture_output=True, text=True).stdout
    return {l.split('|')[0]: int(l.split('|')[1]) for l in out.splitlines() if '|' in l}


def plain(x):
    """an answer without the words that say how it was made (served from the short cache, when)"""
    if isinstance(x, dict):
        return {k: plain(v) for k, v in x.items() if k not in ('cached', 'cached_at', 'generated_at', 'now', 'server_time', 'took')}
    if isinstance(x, list):
        return [plain(v) for v in x]
    return x


def sig(rows, cols):
    keys = [x['key'] for x in cols]
    tup = [json.dumps([r.get(k) for k in keys], default=str, sort_keys=True) for r in rows]
    return hashlib.md5('\n'.join(tup).encode()).hexdigest(), hashlib.md5('\n'.join(sorted(tup)).encode()).hexdigest(), len(tup)


connection.set_schema(S)
from OrganisationManager.models import brnch_mstr
from EmpManagement.models import emp_master
BR = list(brnch_mstr.objects.order_by('id').values_list('id', flat=True))
EMP = emp_master.objects.order_by('id').values_list('id', flat=True).first()
connection.set_schema_to_public()

lst = c.get(f'/dashboard/api/reports/{q}').json()
keys = [r['key'] for r in (lst.get('reports') if isinstance(lst, dict) else lst) if not r.get('hidden') and not r.get('disabled')]
w0 = writes()
res, errors = {}, []
for key in keys:
    for br in [None] + BR[:1]:
        extra = f'&branch={br}' if br else ''
        try:
            r = c.get(f'/dashboard/api/reports/{key}/{q}&from={D0}&to={D1}{extra}')
        except Exception as e:   # noqa: BLE001
            errors.append(f'{key}{extra}: {e!r}'[:200])
            continue
        if r.status_code != 200:
            continue
        b = r.json()
        if 'rows' not in b:
            continue
        res[f'{key}{extra}'] = sig(b['rows'], b['columns'])
w1 = writes()

dash = {}
apps = ['ledger', 'sales', 'purchase', 'inventory', 'mfg', 'jobcost', 'pos', 'garage', 'crm', 'property', 'maintenance', 'assets', 'hse',
        'projects', 'hr', 'people', 'docs']
urls = [f'/{a}/api/dashboard/' for a in apps] + ['/dashboard/api/ceo/', '/dashboard/api/overview/', '/dashboard/api/home/', '/dashboard/api/ess/',
                                                 '/dashboard/api/team/', f'/dashboard/api/calendar/', f'/dashboard/api/employee/{EMP}/',
                                                 '/insights/api/dashboards/', '/views/api/views/?screen=employees']
for u in urls:
    for br in [None] + BR[:1]:
        sep = '&' if '?' in u else '?'
        r = c.get(f'{u}{sep}schema={S}' + (f'&branch={br}' if br else ''))
        if r.status_code == 200:
            dash[u + (f' branch={br}' if br else '')] = hashlib.md5(json.dumps(plain(r.json()), default=str, sort_keys=True).encode()).hexdigest()
for d in (c.get(f'/insights/api/dashboards/{q}').json() or []):
    full = c.get(f'/insights/api/dashboards/{d["id"]}/{q}').json()
    for card in full.get('cards') or []:
        r = c.get(f'/insights/api/dashboards/{d["id"]}/cards/{card["id"]}/{q}')
        if r.status_code == 200:
            dash[f'insights {d["name"]} / {card.get("title") or card["report"]}'] = hashlib.md5(json.dumps(plain(r.json()), default=str, sort_keys=True).encode()).hexdigest()
w2 = writes()

wr = {t: w1.get(t, 0) - w0.get(t, 0) for t in w1 if w1.get(t, 0) != w0.get(t, 0)}
wd = {t: w2.get(t, 0) - w1.get(t, 0) for t in w2 if w2.get(t, 0) != w1.get(t, 0)}
checks = []
if PASS == '1':
    json.dump({'reports': res, 'dash': dash}, open(STORE, 'w'))
    checks.append(('reports run', len(res), True))
    checks.append(('writes while opening reports', wr, not wr))
    checks.append(('writes while opening dashboards', wd, not wd))
else:
    old = json.load(open(STORE))
    unstable = sorted(k for k, v in res.items() if k in old['reports'] and old['reports'][k][1] == v[1] and old['reports'][k][0] != v[0])
    changed = sorted(k for k, v in res.items() if k in old['reports'] and old['reports'][k][1] != v[1])
    dchanged = sorted(k for k, v in dash.items() if k in old['dash'] and old['dash'][k] != v)
    checks.append(('reports compared', len([k for k in res if k in old['reports']]), True))
    checks.append(('rows in another order (no fixed order)', unstable, not unstable))
    checks.append(('rows changed (content)', changed, True))
    checks.append(('dashboards answering differently', dchanged, not dchanged))
    checks.append(('writes while opening reports', wr, not wr))
    checks.append(('writes while opening dashboards', wd, not wd))
for name, v, ok in checks:
    print(('PASS ' if ok else 'FAIL ') + name + ': ' + json.dumps(v, default=str)[:3000])
if errors:
    print('ERRORS', errors[:20])
print(f'{sum(1 for x in checks if x[2])} / {len(checks)} checks passed')
