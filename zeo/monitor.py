"""v1.106.16 (QA 16/16 item 12) live monitoring after a release: every error gets a bug reference, slow requests are logged and
alerted, and a daily error report goes out. It builds on zeo/alerts.py (1.106.12: errors and red health checks e-mailed).

* Bug reference – an error is known by where it happened and what it was (logger and line, exception type, the message without its
  numbers): the same error always has the same reference, ``ERR-1A2B3C4D``. The reference is in the alert e-mail's subject, in the
  ``X-ZEO-Error-Ref`` header of the answer that failed (support can ask the user for it) and in the daily report. Put it on the bug
  ticket: the report then shows which errors are new and which come back.
* Error register – every error is written to ``<ZEO_MONITOR_DIR>/errors-YYYY-MM-DD.jsonl`` (one line: time, reference, where,
  message, company, address, user), also when no e-mail address is set and when the e-mail is held back by the 30-minute throttle.
* Slow requests – a request that takes longer than ZEO_SLOW_REQUEST_SECONDS (default 5) is written to ``slow-YYYY-MM-DD.jsonl``; when
  the same address (numbers taken out) is slow ZEO_SLOW_ALERT_COUNT times (default 5) in an hour, an alert is e-mailed – at most once
  an hour per address.
* Daily error report – the beat job ``zeoadmin-error-report`` (06:10 Gulf time) e-mails yesterday's errors (reference, count, first
  and last time, companies, new or seen before) and the slowest addresses to ZEO_ALERT_EMAILS. ``manage.py zeo_error_report
  [--day YYYY-MM-DD] [--print]`` makes it by hand.
* Settings › System health – two more rows: "Errors (24 h)" and "Slow requests (24 h)".
* Files older than ZEO_MONITOR_KEEP_DAYS (default 90) are removed by the daily report. No table, no migration. Nothing personal is
  written but the user id; no request bodies, no passwords.
"""
import hashlib
import json
import logging
import os
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta

from django.conf import settings

log = logging.getLogger('zeo.alerts.monitor')   # zeo.alerts…: never e-mailed itself (no loop)
NUM = re.compile(r'\b\d+\b|0x[0-9a-f]+|[0-9a-f]{8}-[0-9a-f-]{27,}', re.I)


def _dir():
    d = getattr(settings, 'ZEO_MONITOR_DIR', '') or os.path.join(str(settings.BASE_DIR), 'logs', 'monitor')
    os.makedirs(d, exist_ok=True)
    return d


def slow_seconds():
    try:
        return float(getattr(settings, 'ZEO_SLOW_REQUEST_SECONDS', 5) or 5)
    except (TypeError, ValueError):
        return 5.0


def norm_path(path):
    """/zeo-sales/api/orders/123/lines/ → /zeo-sales/api/orders/N/lines/"""
    return re.sub(r'/\d+(?=/|$)', '/N', (path or '').split('?')[0])[:200]


def ref_for(where, kind, message):
    stem = NUM.sub('N', str(message or ''))[:160]
    return 'ERR-' + hashlib.md5(f'{where}|{kind}|{stem}'.encode('utf-8', 'replace')).hexdigest()[:8].upper()


def where_of(exc):
    """the file and line in ZEO's own code where an exception was raised (the last frame inside the project)"""
    import traceback
    base = str(settings.BASE_DIR)
    frames = traceback.extract_tb(exc.__traceback__) if exc is not None and exc.__traceback__ else []
    own = [f for f in frames if f.filename.startswith(base) and '/site-packages/' not in f.filename] or frames
    if not own:
        return '?'
    f = own[-1]
    return f'{os.path.relpath(f.filename, base)}:{f.lineno}'


def ref_for_exception(exc):
    return ref_for(where_of(exc), type(exc).__name__, str(exc))


def ref_for_record(record):
    """an error log line: its exception (same reference as the answer's X-ZEO-Error-Ref), else where it was logged"""
    if record.exc_info and record.exc_info[1] is not None:
        return ref_for_exception(record.exc_info[1]), where_of(record.exc_info[1]), type(record.exc_info[1]).__name__, str(record.exc_info[1])
    return ref_for(f'{record.name}:{record.lineno}', record.levelname, record.getMessage()), f'{record.name}:{record.lineno}', record.levelname, \
        record.getMessage()


def _append(kind, row, on=None):
    try:
        p = os.path.join(_dir(), f'{kind}-{(on or date.today()).isoformat()}.jsonl')
        with open(p, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, default=str, ensure_ascii=False) + '\n')
    except Exception:   # noqa: BLE001 – monitoring never breaks what it watches
        pass


def _context():
    schema, path, user = '', '', None
    try:
        from django.db import connection
        schema = getattr(connection, 'schema_name', '') or ''
    except Exception:   # noqa: BLE001
        pass
    try:
        from Chatter.tracking import current_request
        rq = current_request()
        if rq is not None:
            path = norm_path(rq.path)
            user = getattr(getattr(rq, 'user', None), 'pk', None)
    except Exception:   # noqa: BLE001
        pass
    return schema, path, user


def record_error(ref, where, kind, message, schema=None, path=None, user=None):
    s, p, u = _context()
    _append('errors', {'at': datetime.now().isoformat(timespec='seconds'), 'ref': ref, 'where': where, 'kind': kind,
                       'message': str(message or '')[:300], 'company': schema if schema is not None else s,
                       'path': path if path is not None else p, 'user': user if user is not None else u})


def record_slow(method, path, seconds, status, schema='', user=None):
    np_ = norm_path(path)
    _append('slow', {'at': datetime.now().isoformat(timespec='seconds'), 'method': method, 'path': np_, 'seconds': round(seconds, 2),
                     'status': status, 'company': schema, 'user': user})
    try:   # an alert when the same address is slow again and again
        from django.core.cache import cache
        from .alerts import _once, _send
        key = 'zeo:slow:' + hashlib.md5(f'{method} {np_}'.encode()).hexdigest()
        n = cache.get(key) or 0
        cache.set(key, n + 1, 3600)
        limit = int(getattr(settings, 'ZEO_SLOW_ALERT_COUNT', 5) or 5)
        if n + 1 >= limit and _once(f'slow:{method}:{np_}', 3600):
            _send(f'Slow: {method} {np_} took {seconds:.1f} s', f'{method} {np_} took more than {slow_seconds():g} s {n + 1} times in the '
                  f'last hour (this time {seconds:.1f} s, answer {status}, company {schema or "-"}).\n\nThe daily error report lists the slowest '
                  f'addresses; the requests are in {_dir()}.')
    except Exception:   # noqa: BLE001
        pass


def read(kind, on):
    p = os.path.join(_dir(), f'{kind}-{on.isoformat()}.jsonl')
    out = []
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    return out


def last_24h():
    now = datetime.now()
    since = now - timedelta(hours=24)
    rows = {'errors': [], 'slow': []}
    for k in rows:
        for d in (now.date() - timedelta(days=1), now.date()):
            rows[k] += [r for r in read(k, d) if str(r.get('at', '')) >= since.isoformat(timespec='seconds')]
    return rows


def _known_refs(before, days=30):
    seen = set()
    for i in range(1, days + 1):
        seen |= {r.get('ref') for r in read('errors', before - timedelta(days=i))}
    return seen


def report(on=None):
    """{'day', 'errors': [{ref, count, first, last, where, kind, message, companies, paths, new}], 'slow': [{path, count, max, avg}]}"""
    on = on or (date.today() - timedelta(days=1))
    errs = read('errors', on)
    known = _known_refs(on)
    g = defaultdict(lambda: {'count': 0, 'first': None, 'last': None, 'companies': set(), 'paths': set()})
    for r in errs:
        x = g[r.get('ref')]
        x['count'] += 1
        x['first'] = x['first'] or r.get('at')
        x['last'] = r.get('at')
        for k in ('where', 'kind', 'message'):
            x[k] = r.get(k)
        if r.get('company'):
            x['companies'].add(r['company'])
        if r.get('path'):
            x['paths'].add(r['path'])
    errors = sorted(({'ref': k, **v, 'companies': sorted(v['companies']), 'paths': sorted(v['paths'])[:5], 'new': k not in known}
                     for k, v in g.items()), key=lambda x: (-x['count'], x['ref']))
    s = defaultdict(list)
    for r in read('slow', on):
        s[f"{r.get('method')} {r.get('path')}"].append(float(r.get('seconds') or 0))
    slow = sorted(({'path': k, 'count': len(v), 'max': round(max(v), 1), 'avg': round(sum(v) / len(v), 1)} for k, v in s.items()),
                  key=lambda x: (-x['count'], -x['max']))
    return {'day': on.isoformat(), 'errors': errors, 'slow': slow}


def report_text(rep):
    lines = [f"ZEO daily error report – {rep['day']}", '']
    if not rep['errors']:
        lines.append('No errors.')
    else:
        new = sum(1 for e in rep['errors'] if e['new'])
        lines.append(f"{sum(e['count'] for e in rep['errors'])} errors, {len(rep['errors'])} different ({new} new – give each a bug reference "
                     f"ticket):")
        for e in rep['errors'][:40]:
            lines.append(f"  {e['ref']}  {e['count']:>5}×  {'NEW ' if e['new'] else '    '}{e['kind']} at {e['where']}: {str(e['message'])[:120]}")
            lines.append(f"            {e['first'][11:16]}–{e['last'][11:16]}  companies: {', '.join(e['companies'][:5]) or '-'}"
                         f"  addresses: {', '.join(e['paths'][:3]) or '-'}")
    lines.append('')
    if rep['slow']:
        lines.append(f'Slow requests (over {slow_seconds():g} s):')
        for x in rep['slow'][:15]:
            lines.append(f"  {x['count']:>5}×  max {x['max']:>6.1f} s  avg {x['avg']:>6.1f} s  {x['path']}")
    else:
        lines.append(f'No request took more than {slow_seconds():g} s.')
    return '\n'.join(lines)


def cleanup(keep_days=None):
    keep = int(keep_days or getattr(settings, 'ZEO_MONITOR_KEEP_DAYS', 90) or 90)
    cut = date.today() - timedelta(days=keep)
    gone = 0
    for n in os.listdir(_dir()):
        m = re.match(r'(errors|slow)-(\d{4}-\d{2}-\d{2})\.jsonl$', n)
        if m and date.fromisoformat(m.group(2)) < cut:
            try:
                os.remove(os.path.join(_dir(), n))
                gone += 1
            except OSError:
                pass
    return gone


def daily_report(on=None, send=True):
    rep = report(on)
    text = report_text(rep)
    sent = 0
    if send:
        from .alerts import _send
        n = sum(e['count'] for e in rep['errors'])
        new = sum(1 for e in rep['errors'] if e['new'])
        sent = _send(f"Daily error report {rep['day']}: {n} errors ({new} new), {sum(x['count'] for x in rep['slow'])} slow requests", text)
    cleanup()
    return {'day': rep['day'], 'errors': len(rep['errors']), 'slow': len(rep['slow']), 'mails': sent, 'text': text}


def health_checks():
    """the rows of Settings › System health"""
    from ZeoAdmin.health import _c
    r = last_24h()
    refs = {e.get('ref') for e in r['errors']}
    if not r['errors']:
        e = _c('errors', 'Errors (24 h)', 'ok', 'None')
    else:
        top = sorted(refs, key=lambda x: -sum(1 for e in r['errors'] if e.get('ref') == x))[:5]
        e = _c('errors', 'Errors (24 h)', 'warn' if len(r['errors']) < 50 else 'bad', f"{len(r['errors'])} ({len(refs)} different)",
               ', '.join(top) + ' – the daily error report lists them; ZEO_ALERT_EMAILS gets them by e-mail.')
    paths = {s.get('path') for s in r['slow']}
    if not r['slow']:
        s = _c('slow', 'Slow requests (24 h)', 'ok', f'None over {slow_seconds():g} s')
    else:
        s = _c('slow', 'Slow requests (24 h)', 'warn', f"{len(r['slow'])} over {slow_seconds():g} s",
               ', '.join(sorted(paths)[:5]))
    return [e, s]


class MonitorMiddleware:
    """the time of each request; a slow one is logged; an error answer carries its bug reference (X-ZEO-Error-Ref)"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        t0 = time.monotonic()
        response = self.get_response(request)
        secs = time.monotonic() - t0
        try:
            ref = getattr(request, '_zeo_error_ref', None)
            if ref and getattr(response, 'status_code', 200) >= 500:
                response['X-ZEO-Error-Ref'] = ref
            if secs >= slow_seconds() and not request.path.startswith(('/health', '/static', '/media')):
                from django.db import connection
                record_slow(request.method, request.path, secs, getattr(response, 'status_code', 0), getattr(connection, 'schema_name', '') or '',
                            getattr(getattr(request, 'user', None), 'pk', None))
        except Exception:   # noqa: BLE001
            pass
        return response

    def process_exception(self, request, exception):
        """the reference only – the error itself is written to the register by the log handler (Django logs every failed request)"""
        try:
            request._zeo_error_ref = ref_for_exception(exception)
        except Exception:   # noqa: BLE001
            pass
        return None
