"""QA 12/16 – every app dashboard: run time, each card's figure = the report or list it opens (also for each branch picked), the cards of
a branch never add up to more than the company.
    ZEO_TEST_SCHEMA=<company> FROM=… TO=… ZEO_THROTTLE=off python manage.py shell < tests/qa12_dashboard_sweep.py"""
import json
import os
import re
import time
from urllib.parse import urlparse, parse_qs

from django.db import connection
from rest_framework.test import APIClient

from UserManagement.models import CustomUser

S = os.environ['ZEO_TEST_SCHEMA']
D0, D1 = os.environ.get('FROM', '2024-12-01'), os.environ.get('TO', '2026-11-30')
OUT = open(os.environ.get('OUT', f'/tmp/qa12_dashboards_{S}.jsonl'), 'w')
c = APIClient(HTTP_HOST='localhost')
c.force_authenticate(CustomUser.objects.get(username='admin'))
q = f'?schema={S}'
connection.set_schema(S)
from OrganisationManager.models import brnch_mstr
BR = list(brnch_mstr.objects.values_list('id', flat=True))
connection.set_schema_to_public()
APPS = ['zeo-projects', 'zeo-hse', 'zeo-crm', 'zeo-property', 'zeo-masters', 'zeo-maintenance', 'zeo-inventory', 'zeo-ledger', 'zeo-sales',
        'zeo-purchase', 'zeo-manufacturing', 'zeo-job-costing', 'zeo-pos', 'zeo-garage', 'zeo-people', 'zeo-hr', 'zeo-assets']
HR = ['/dashboard/api/ceo/', '/dashboard/api/overview/', '/dashboard/api/home/', '/dashboard/api/team/', '/dashboard/api/calendar/']


def val(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.fullmatch(r'\s*(-?[\d,]+(?:\.\d+)?)\s*', str(v or ''))
    return float(m.group(1).replace(',', '')) if m else None


def get(path, extra=''):
    t0 = time.time()
    r = c.get(f'{path}{q}{extra}')
    return r.status_code, round(time.time() - t0, 2), (r.json() if 'json' in r.get('Content-Type', '') else {})


for app in APPS:
    rec = {'dash': app}
    st, secs, d = get(f'/{app}/api/dashboard/', f'&from={D0}&to={D1}')
    rec.update(status=st, secs=secs)
    if st != 200:
        rec['detail'] = str(d)[:200]
        OUT.write(json.dumps(rec) + '\n'); OUT.flush(); continue
    st0, _s, dnow = get(f'/{app}/api/dashboard/')
    cards = d.get('cards') or []
    rec['cards'] = len(cards)
    # 1. a card that opens a report or a list: its figure is in what it opens
    links, bad = 0, []
    for cd in cards:
        v = val(cd.get('value'))
        ln = cd.get('link') or ''
        if v is None or not ln:
            continue
        u = urlparse(ln)
        qs = {k: vv[0] for k, vv in parse_qs(u.query).items()}
        m = re.search(r'report-options/r/([\w-]+)', u.path)
        if m:
            links += 1
            extra = ''.join(f'&{k}={vv}' for k, vv in qs.items())
            st2, _s2, b2 = get(f'/dashboard/api/reports/{m.group(1)}/', extra)
            if st2 != 200:
                bad.append((cd['label'], ln, f'status {st2}')); continue
            tots = [float(x) for x in (b2.get('totals') or {}).values() if isinstance(x, (int, float))]
            nums = {float(x) for r in b2.get('rows') or [] for x in r.values() if isinstance(x, (int, float)) and not isinstance(x, bool)}
            if not (any(abs(abs(t) - abs(v)) < 0.011 for t in tots) or abs(len(b2.get('rows') or []) - v) < 0.011 or any(abs(abs(n) - abs(v)) < 0.011 for n in nums)):
                bad.append((cd['label'], v, ln, b2.get('totals'), len(b2.get('rows') or [])))
            continue
        m = re.match(r'r/(\w+)', ln)
        if m:
            links += 1
            extra = ''.join(f'&{k}={vv}' for k, vv in qs.items())
            st2, _s2, b2 = get(f'/{app}/api/r/{m.group(1)}/', extra + '&limit=1')
            if st2 != 200:
                bad.append((cd['label'], ln, f'status {st2}', str(b2)[:120])); continue
            cnt = b2.get('count') if isinstance(b2, dict) else None
            if cnt is not None and float(v) == int(v) and '(' not in cd['label'] and '%' not in str(cd.get('value')) and abs(cnt - v) > 0.01:
                bad.append((cd['label'], v, ln, 'count', cnt))
    rec['links'] = links
    rec['link_bad'] = bad[:8]
    # 2. branches: a money card of the company = the same card summed over each branch (strict filter) – an administrator's view
    if BR and len(BR) > 1:
        sums = {}
        for b in BR:
            st3, _s3, d3 = get(f'/{app}/api/dashboard/', f'&from={D0}&to={D1}&branch={b}')
            if st3 != 200:
                sums = None; rec['branch_error'] = st3; break
            for cd in d3.get('cards') or []:
                v = val(cd.get('value'))
                if v is not None:
                    sums[cd['label']] = sums.get(cd['label'], 0) + v
                ln = cd.get('link') or ''
                m = re.match(r'r/(\w+)', ln)
                if m and v is not None and float(v) == int(v) and '(' not in cd['label'] and '%' not in str(cd.get('value')):
                    u = urlparse(ln); qs2 = {k: vv[0] for k, vv in parse_qs(u.query).items()}
                    st4, _s4, b4 = get(f'/{app}/api/r/{m.group(1)}/', ''.join(f'&{k}={vv}' for k, vv in qs2.items()) + '&limit=1')
                    if st4 == 200 and isinstance(b4, dict) and b4.get('count') is not None and abs(b4['count'] - v) > 0.01:
                        rec.setdefault('branch_link_bad', []).append((b, cd['label'], v, ln, b4['count']))
        if sums is not None:
            gaps = []
            for cd in cards:
                v = val(cd.get('value'))
                lab = cd['label']
                if v is None or lab not in sums or '%' in lab or 'margin' in lab.lower() or 'days' in lab.lower() or 'rate' in lab.lower() or 'average' in lab.lower():
                    continue
                if abs(sums[lab] - v) > 0.011 and sums[lab] > v + 0.011:   # more in the branches than in the company: a figure counted twice
                    gaps.append((lab, v, round(sums[lab], 2)))
            rec['branch_over'] = gaps[:8]
    OUT.write(json.dumps(rec, default=str) + '\n'); OUT.flush()

for p in HR:
    rec = {'dash': p}
    st, secs, d = get(p, f'&from={D0}&to={D1}')
    rec.update(status=st, secs=secs, keys=list(d.keys())[:15] if isinstance(d, dict) else None, detail=str(d)[:200] if st != 200 else '')
    OUT.write(json.dumps(rec, default=str) + '\n'); OUT.flush()
print('END')
