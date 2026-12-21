"""v1.79.1 – a very long report stays on the server.

A report of more than 20,000 rows (the daily attendance of 11,000 employees for three months is about a million rows – 450 MB as
one answer, more than a browser or the web server can hold) is kept for the user in a small SQLite file of the server, and the
screen asks for one page at a time (search and sort in the file). Excel / CSV of every row is written from the file in the
background (DataTools/import_jobs.py) and downloaded when ready. A short report is answered whole, as before.

    GET dashboard/api/reports/<key>/?paged=1       → the first page + {'paged': {'token', 'count'}} when the report is long
    GET dashboard/api/reports/page/<token>/?page=&size=&q=&sort=&dir=
    POST dashboard/api/reports/page/<token>/export/ {'format': 'xlsx' | 'csv'} → a job (count, then the file)
"""
import re
import json
import os
import sqlite3
import time
import uuid

from django.core.cache import cache
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from DataTools.import_jobs import _dir, task

PAGED_ROWS = 20000     # more rows than this: kept on the server, one page at a time
TTL = 24 * 3600
MAX_PAGE = 500


def _key(token):
    return f'zeo:repstore:{token}'


def _path(token):
    return os.path.join(_dir(), f'report-{token}.sqlite')


def keep(request, key, data):
    """data: the whole report answer. Writes its rows to the file and returns the answer with the first page only."""
    sweep()
    # v1.79.3 the user's earlier copy of the same report goes (a million-row report is hundreds of MB – kept copies filled the disk)
    last = f'zeo:repstore:last:{request.user.pk}:{key}:{getattr(request, "tenant", None) and request.tenant.schema_name or ""}'
    try:
        old = cache.get(last)
        if old:
            os.remove(_path(old))
            cache.delete(_key(old))
    except (OSError, Exception):   # noqa: BLE001
        pass
    token = uuid.uuid4().hex
    try:
        cache.set(last, token, TTL)
    except Exception:   # noqa: BLE001
        pass
    cols = [c['key'] for c in data['columns']]
    extra = sorted({k for r in data['rows'][:50] for k in r if k.startswith('_') or k not in cols})   # links of the rows (_m, _id …)
    allk = cols + [k for k in extra if k not in cols]
    db = sqlite3.connect(_path(token))
    try:
        db.execute('PRAGMA journal_mode=OFF')
        db.execute('PRAGMA synchronous=OFF')
        db.execute('CREATE TABLE r (n INTEGER PRIMARY KEY, ' + ', '.join(f'c{i}' for i in range(len(allk))) + ', j TEXT, s TEXT)')
        ins = 'INSERT INTO r VALUES (?, ' + ', '.join('?' for _ in allk) + ', ?, ?)'

        def gen():
            for n, row in enumerate(data['rows']):
                vals = [_cell(row.get(k)) for k in allk]
                yield (n, *vals, json.dumps(row, default=str), ' '.join(str(v) for v in vals[:len(cols)] if v not in (None, '')).lower())
        db.executemany(ins, gen())
        db.commit()
    finally:
        db.close()
    meta = {'user_id': request.user.pk, 'key': key, 'cols': allk, 'columns': data['columns'], 'count': len(data['rows']), 'title': data.get('title') or key,
            'made': time.time()}
    cache.set(_key(token), meta, TTL)
    out = dict(data)
    out['rows'] = data['rows'][:100]
    out['paged'] = {'token': token, 'count': len(data['rows']), 'size': 100}
    return out


def _cell(v):
    if v is None or isinstance(v, (int, float, str)):
        return v
    if isinstance(v, bool):
        return int(v)
    return str(v)


def _meta(request, token):
    m = cache.get(_key(token))
    if not m or m['user_id'] != request.user.pk or not os.path.exists(_path(token)):
        return None
    return m


def _query(m, token, q='', sort='', desc=False):
    where, args = '', []
    q = (q or '').strip().lower()
    if q:
        where = 'WHERE s LIKE ?'
        args.append(f'%{q}%')
    order = 'n'
    if sort in m['cols']:
        i = m['cols'].index(sort)
        order = f'c{i} {"DESC" if desc else "ASC"}, n'
    return where, args, order


class ReportPageView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, token):
        m = _meta(request, token)
        if m is None:
            return Response({'detail': 'This report is no longer kept – run it again.'}, status=status.HTTP_404_NOT_FOUND)
        size = max(1, min(MAX_PAGE, int(request.query_params.get('size') or 100)))
        page = max(1, int(request.query_params.get('page') or 1))
        where, args, order = _query(m, token, request.query_params.get('q'), request.query_params.get('sort') or '', request.query_params.get('dir') == 'desc')
        db = sqlite3.connect(_path(token))
        try:
            count = db.execute(f'SELECT COUNT(*) FROM r {where}', args).fetchone()[0] if where else m['count']
            rows = [json.loads(x[0]) for x in db.execute(f'SELECT j FROM r {where} ORDER BY {order} LIMIT ? OFFSET ?', args + [size, (page - 1) * size])]
        finally:
            db.close()
        return Response({'rows': rows, 'count': count, 'page': page, 'size': size, 'total': m['count']})

    def post(self, request, token, action='export'):
        from DataTools import import_jobs as J
        m = _meta(request, token)
        if m is None:
            return Response({'detail': 'This report is no longer kept – run it again.'}, status=status.HTTP_404_NOT_FOUND)
        want = str((request.data or {}).get('format') or 'xlsx').lower()
        if want not in ('csv', 'xlsx', 'pdf'):   # v1.107.2 (N13): a format that is not made is refused, not answered with Excel
            return Response({'detail': 'Choose Excel, CSV or PDF.'}, status=status.HTTP_400_BAD_REQUEST)
        if want == 'pdf' and (m.get('count') or 0) > PDF_MAX_ROWS:
            return Response({'detail': f'A PDF holds up to {PDF_MAX_ROWS:,} rows – this report has {m["count"]:,}. Export Excel or CSV, or narrow the report.'},
                            status=status.HTTP_400_BAD_REQUEST)
        fmt = want
        q = (request.data or {}).get('q') or ''
        job = J.start_task(request, 'DashboardManagement.report_store:export', [], {'token': token, 'format': fmt, 'q': q, 'sort': (request.data or {}).get('sort') or '',
                                                                                   'dir': (request.data or {}).get('dir') or '', 'page': f'/main-sidebar/report-options/r/{m["key"]}'},
                           label=m['title'], kind='export')
        return Response({'job': J.public(job)}, status=status.HTTP_202_ACCEPTED)


def export_path(schema, token, fmt):
    return os.path.join(_dir(), f'{schema}-{token}.{fmt}')


@task('DashboardManagement.report_store:export')
def export(rows, params, ctx):
    """every row of the kept report (with the search and sort of the screen) as Excel or CSV, written as it is read"""
    m = cache.get(_key(params['token']))
    if not m:
        raise ValueError('The report is no longer kept – run it again.')
    job = ctx.job
    where, args, order = _query(m, params['token'], params.get('q'), params.get('sort') or '', params.get('dir') == 'desc')
    db = sqlite3.connect(_path(params['token']))
    labels = [c['label'] for c in m['columns']]
    keys = [c['key'] for c in m['columns']]
    idx = [m['cols'].index(k) for k in keys]
    fmt = params.get('format') or 'xlsx'
    out = export_path(job['schema'], job['token'], fmt)
    try:
        count = db.execute(f'SELECT COUNT(*) FROM r {where}', args).fetchone()[0] if where else m['count']
        ctx.set_total(count)
        cur = db.execute(f'SELECT {", ".join(f"c{i}" for i in idx)} FROM r {where} ORDER BY {order}', args)
        if fmt == 'pdf':   # v1.107.2 (N13): asking for PDF gave the Excel file
            _write_pdf(out, m, labels, cur, ctx)
        elif fmt == 'csv':
            import csv
            with open(out, 'w', encoding='utf-8-sig', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(labels)
                for row in cur:
                    w.writerow(['' if v is None else v for v in row])
                    ctx.row(True)
        else:
            if count > 1_048_575:
                raise ValueError(f'{count:,} rows are more than one Excel sheet holds (1,048,575) – export CSV, or narrow the report.')
            from openpyxl import Workbook
            wb = Workbook(write_only=True)
            ws = wb.create_sheet(re.sub(r'[\[\]:*?/\\]+', '-', str(m['title'] or 'Report')).strip(" '-")[:30] or 'Report')   # v1.101.0 a / in the title
            ws.append(labels)
            for row in cur:
                ws.append(['' if v is None else v for v in row])
                ctx.row(True)
            wb.save(out)
    finally:
        db.close()
    safe = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in (m['title'] or m['key']))[:60]
    job['file'] = f'{safe}-{time.strftime("%Y-%m-%d")}.{fmt}'
    job['file_path'] = out
    return {'file': job['file'], 'rows': count, 'message': f'{m["title"]}: {count:,} rows – the {fmt.upper()} file is ready to download.'}


PDF_MAX_ROWS = 100_000


def _write_pdf(out, m, labels, cur, ctx):
    """v1.107.2 (N13): every row of a long report as a landscape A4 PDF – title, date, columns sized to their text, page numbers"""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas
    W, H = landscape(A4)
    left, top, bottom, lh = 28, H - 40, 34, 11
    c = canvas.Canvas(out, pagesize=(W, H))
    n = max(1, len(labels))
    widths = [max(4, min(40, len(str(x)))) for x in labels]
    sample = []
    rows_iter = iter(cur)
    for row in rows_iter:   # the widths from the first rows
        sample.append(row)
        for i, v in enumerate(row[:n]):
            widths[i] = max(widths[i], min(40, len(_pdf_text(v))))
        if len(sample) >= 200:
            break
    total_w = sum(widths) or 1
    xs, x = [], left
    for w in widths:
        xs.append(x)
        x += (W - 2 * left) * w / total_w
    maxch = [max(3, int((W - 2 * left) * w / total_w / 4.4)) for w in widths]
    title = str(m.get('title') or 'Report')
    page = [0]

    def head():
        page[0] += 1
        c.setFont('Helvetica-Bold', 11)
        c.drawString(left, H - 24, title[:120])
        c.setFont('Helvetica', 7)
        c.drawRightString(W - left, H - 24, f'{time.strftime("%d/%m/%Y")} · page {page[0]}')
        c.setFont('Helvetica-Bold', 7)
        for i, lb in enumerate(labels):
            c.drawString(xs[i], top, str(lb)[:maxch[i]])
        c.line(left, top - 3, W - left, top - 3)
        c.setFont('Helvetica', 7)
        return top - lh - 2

    y = head()

    def put(row):
        nonlocal y
        if y < bottom:
            c.showPage()
            y = head()
        for i, v in enumerate(row[:n]):
            t = _pdf_text(v)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                c.drawRightString(xs[i] + (W - 2 * left) * widths[i] / total_w - 4, y, t[:maxch[i]])
            else:
                c.drawString(xs[i], y, t[:maxch[i]])
        y -= lh
        ctx.row(True)

    for row in sample:
        put(row)
    for row in rows_iter:
        put(row)
    c.save()


def _pdf_text(v):
    if v is None:
        return ''
    if isinstance(v, float):
        return f'{v:,.2f}'
    if isinstance(v, int) and not isinstance(v, bool):
        return f'{v:,}'
    return str(v).replace('\n', ' ')


STORE_MB = int(os.environ.get('ZEO_REPORT_STORE_MB', '4000') or 4000)   # v1.79.3 the kept reports and files together at most (the oldest go first)


def sweep(hours=24):
    cut = time.time() - hours * 3600
    try:
        kept = []
        for f in os.listdir(_dir()):
            p = os.path.join(_dir(), f)
            if f.startswith('report-') or f.endswith(('.xlsx', '.csv', '.pdf')):
                if os.path.getmtime(p) < cut:
                    os.remove(p)
                else:
                    kept.append((os.path.getmtime(p), os.path.getsize(p), p))
        total = sum(k[1] for k in kept)
        for _, size, p in sorted(kept):   # v1.79.3 over the limit: the oldest first
            if total <= STORE_MB * 1024 * 1024:
                break
            os.remove(p)
            total -= size
    except OSError:
        pass
