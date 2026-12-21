"""QA 12/16 – every report of the report centre on one company: run time, status, total = the sum of its column (averages averaged),
a row's date inside the period, branches (each + "No branch") add up to the company, drill-downs open rows that hold the figure clicked,
the printed PDF has the screen's captions and totals. One JSON line per report in OUT.
    ZEO_TEST_SCHEMA=<company> FROM=… TO=… OUT=/tmp/sweep.jsonl ZEO_THROTTLE=off python manage.py shell < tests/qa12_report_sweep.py"""
import io
import json
import os
import re
import time

from django.db import connection
from rest_framework.test import APIClient

from UserManagement.models import CustomUser

S = os.environ['ZEO_TEST_SCHEMA']
D0, D1 = os.environ.get('FROM', '2024-12-01'), os.environ.get('TO', '2026-11-30')
OUT = open(os.environ.get('OUT', f'/tmp/qa12_reports_{S}.jsonl'), 'a')
ONLY = [k for k in os.environ.get('ONLY', '').split(',') if k]
done = set()
try:
    for l in open(OUT.name):
        done.add(json.loads(l)['key'])
except Exception:   # noqa: BLE001
    pass

admin = CustomUser.objects.get(username='admin')
c = APIClient(HTTP_HOST='localhost')
c.force_authenticate(admin)
q = f'?schema={S}'

connection.set_schema(S)
from OrganisationManager.models import brnch_mstr
BR = list(brnch_mstr.objects.values_list('id', flat=True))
connection.set_schema_to_public()

lst = c.get(f'/dashboard/api/reports/{q}').json()
reps = lst.get('reports') if isinstance(lst, dict) else lst
keys = [r['key'] for r in reps if not r.get('hidden') and not r.get('disabled')]
print('reports offered', len(keys), 'branches', BR, flush=True)


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def run(key, extra=''):
    t0 = time.time()
    r = c.get(f'/dashboard/api/reports/{key}/{q}&from={D0}&to={D1}{extra}')
    secs = round(time.time() - t0, 2)
    try:
        body = r.json()
    except Exception:   # noqa: BLE001
        body = {'raw': r.content[:300].decode('utf8', 'replace')}
    return r.status_code, secs, body


def pdf_text(b):
    from pypdf import PdfReader
    rd = PdfReader(io.BytesIO(b))
    return '\n'.join((p.extract_text() or '') for p in rd.pages), len(rd.pages)


for key in keys:
    if ONLY and key not in ONLY:
        continue
    if key in done:
        continue
    rec = {'key': key}
    try:
        st, secs, b = run(key)
        rec.update(status=st, secs=secs)
        if st != 200:
            rec['detail'] = str(b.get('detail') or b)[:300]
            OUT.write(json.dumps(rec, default=str) + '\n'); OUT.flush(); continue
        if b.get('job'):
            rec['background'] = True
            OUT.write(json.dumps(rec, default=str) + '\n'); OUT.flush(); continue
        cols, rows, tot = b.get('columns') or [], b.get('rows') or [], b.get('totals') or {}
        rec.update(rows=len(rows), cols=len(cols), totals=tot, title=b.get('title'))
        # 1. each total = the sum of its column (the figure the screen shows under the table)
        bad = {}
        meta0 = (b.get('ui') or {}).get('totals_meta') or {}
        for k, v in tot.items():
            if (meta0.get(k) or {}).get('agg') in ('avg', 'ratio'):
                nums_ = [num(r.get(k)) for r in rows if num(r.get(k)) is not None]
                if meta0[k]['agg'] == 'avg' and nums_ and abs(round(sum(nums_) / len(nums_), 2) - v) > 0.011:
                    bad[k] = (v, 'avg', round(sum(nums_) / len(nums_), 2))
                continue
            s = round(sum(num(r.get(k)) or 0 for r in rows), 2)
            if abs(s - v) > 0.011:
                bad[k] = (v, s)
        rec['total_mismatch'] = bad
        # 2. the period: a row's own date (the column "date") is inside it
        dcols = [x['key'] for x in cols if x.get('type') == 'date' and x['key'] in ('date', 'posted', 'doc_date', 'entry_date', 'invoice_date', 'bill_date', 'txn_date')]
        out_of = []
        if b.get('period') and dcols:
            for r in rows:
                for k in dcols:
                    v = str(r.get(k) or '')[:10]
                    if re.match(r'\d{4}-\d{2}-\d{2}$', v) and not (D0 <= v <= D1):
                        out_of.append((k, v))
        rec['outside_period'] = out_of[:5]
        rec['outside_count'] = len(out_of)
        # 3. branches: Head office + each branch + "No branch" = the company (v1.106.9 strict rule), for every total
        if tot and BR and len(BR) > 1:
            parts = {}
            br_secs = 0
            for bid in BR + ['none']:
                st2, s2, b2 = run(key, f'&branch={bid}')
                br_secs += s2
                if st2 != 200:
                    parts[str(bid)] = f'status {st2}'
                    continue
                nts = ' '.join(b2.get('notes') or [])
                if 'whole company' in nts or 'does not apply' in nts:   # company-only reports say so for a branch
                    parts = None
                    rec['branch_note'] = nts[:120]
                    break
                parts[str(bid)] = b2.get('totals') or {}
            gaps = {}
            meta = (b.get('ui') or {}).get('totals_meta') or {}
            for k, v in (tot.items() if parts is not None else []):
                if any(isinstance(p, str) for p in parts.values()):
                    break
                if (meta.get(k) or {}).get('agg') in ('avg', 'ratio'):   # an average is not added up over branches
                    continue
                s = round(sum((p.get(k) or 0) for p in parts.values()), 2)
                if abs(s - v) > max(0.011, abs(v) * 1e-9):
                    gaps[k] = (v, s)
            rec['branch_gaps'] = gaps
            rec['branch_errors'] = {k: v for k, v in (parts or {}).items() if isinstance(v, str)}
            rec['branch_secs'] = round(br_secs, 2)
        # 3b. drill-down: the cell's link opens rows whose count, or the sum of the same column, is the figure clicked
        drills, dbad = 0, []
        cache = {}
        for r in rows[:400]:
            for ck, d in list((r.get('_cell') or {}).items())[:6] + ([('_row', r['_drill'])] if isinstance(r.get('_drill'), dict) else []):
                if drills >= 25 or not isinstance(d, dict) or not d.get('report'):
                    continue
                val = num(r.get(ck)) if ck != '_row' else None
                if ck != '_row' and not val:
                    continue
                drills += 1
                tk = (d['report'], d.get('from') or D0, d.get('to') or D1)
                if tk not in cache:
                    st3, _s3, b3 = c.get(f"/dashboard/api/reports/{d['report']}/{q}&from={tk[1]}&to={tk[2]}").status_code, 0, None
                    rr = c.get(f"/dashboard/api/reports/{d['report']}/{q}&from={tk[1]}&to={tk[2]}")
                    cache[tk] = rr.json() if rr.status_code == 200 else {'error': rr.status_code}
                tb = cache[tk]
                if 'error' in tb:
                    dbad.append((ck, d['report'], f"status {tb['error']}")); continue
                norm = lambda v: str('' if v is None else v).strip().lower()
                got = [x for x in tb.get('rows') or [] if all(any(norm(x.get(fk)) == norm(v) for v in str(fv).split('|')) for fk, fv in (d.get('f') or {}).items())
                       and (not d.get('nz') or (x.get(d['nz']) not in (0, None, '', False)))]
                if ck == '_row':
                    if not got and any(num(v_) for k_, v_ in r.items() if not k_.startswith('_')):
                        dbad.append(('_row', d['report'], 'no rows', d.get('f')))
                    continue
                sums = {k2: round(sum(num(x.get(k2)) or 0 for x in got), 2) for k2 in {k for x in got for k in x if num(x.get(k)) is not None}}
                ok = abs(len(got) - val) < 0.011 or any(abs(abs(v2) - abs(val)) < 0.011 for v2 in sums.values())
                # v1.107.14 an opening or closing balance drills to a ledger: it is the first / last running balance, not a sum
                if not ok and got and (ck in ('opening', 'closing', 'balance') or d['report'] in ('inv-ledger', 'gl-general-ledger')):   # v1.107.15 a ledger: its last line
                    edge = got[0] if ck == 'opening' else got[-1]
                    ok = any(abs(abs(num(v_) or 0) - abs(val)) < 0.011 for k_, v_ in edge.items() if not k_.startswith('_') and num(v_) is not None)
                if not ok:
                    dbad.append((ck, val, d['report'], len(got), d.get('f'), {k2: v2 for k2, v2 in list(sums.items())[:6]}))
        rec['drills'] = drills
        rec['drill_bad'] = dbad[:6]
        # 4. PDF: captions and totals as on the screen
        if not os.environ.get('SKIP_PDF') and rows and len(rows) <= 5000:
            t0 = time.time()
            rp = c.post(f'/dashboard/api/reports/{key}/pdf/{q}&from={D0}&to={D1}', {}, format='json')
            rec['pdf_secs'] = round(time.time() - t0, 2)
            ct = rp.get('Content-Type', '')
            if rp.status_code == 200 and 'pdf' in ct:
                txt, pages = pdf_text(b''.join(rp.streaming_content) if getattr(rp, 'streaming', False) else rp.content)
                flat = re.sub(r'\s+', ' ', txt)
                miss_caps = [x['label'] for x in cols if x['label'] and re.sub(r'\s+', ' ', x['label']) not in flat]
                miss_tot = [k for k, v in tot.items() if f'{v:,.2f}' not in flat]
                rec.update(pdf_pages=pages, pdf_missing_captions=miss_caps[:8], pdf_missing_totals=miss_tot[:8])
            else:
                rec['pdf_status'] = rp.status_code
                rec['pdf_detail'] = (rp.content[:250].decode('utf8', 'replace') if 'json' in ct else ct)
    except Exception as e:   # noqa: BLE001
        import traceback
        rec['error'] = repr(e)[:300]
        rec['tb'] = traceback.format_exc()[-1200:]
    OUT.write(json.dumps(rec, default=str) + '\n')
    OUT.flush()
print('END', flush=True)
