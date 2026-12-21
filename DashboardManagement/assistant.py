"""
Ask ZEO AI – questions about the company's data in plain language (v1.9.0).

POST /dashboard/api/assistant/   {"messages": [{"role": "user"|"assistant", "content": "..."}], "branch": "1,2"}
  → {"answer": markdown, "links": [{"label", "url"}], "mode": "ai"|"basic"}
GET  /dashboard/api/assistant/   → {"enabled", "mode", "suggestions": [...]}

Safety
* The model never sees the database and never writes SQL. It can only call the tools below, which run the
  report centre (DashboardManagement/reports.py) and the record view (records.py) *as the asking user*:
  the same rights, the same branches, ESS users only their own data.
* Only what the tools return is sent to the AI provider (the company's AI provider), never whole tables:
  at most 100 rows per call, long texts cut.
* v1.15.1: by default NO external AI service is ever called. The built-in, free "basic" mode answers from the company's
  own reports on this server. The external provider is used only when BOTH of these are set (owner's explicit choice):
    ZEO_AI_EXTERNAL     true to allow calls to the external AI provider (default false – no paid AI, no data leaves the server)
    ANTHROPIC_API_KEY   key of the company's Anthropic account (ignored unless ZEO_AI_EXTERNAL=true)
* Server settings (environment variables / .env, nothing in settings.py):
    ZEO_AI_ENABLED      0 to switch Ask ZEO AI off
* v1.16.0: the external provider, address, model and key are chosen per company in Settings → AI settings
  (AISettings app; key encrypted). External is used only when ZEO_AI_EXTERNAL=true (server) AND the company chose
  "External AI" with the Ask ZEO switch on AND the monthly call limit is not reached. Every call is logged
  (AISettings.AICallLog); on any error the answer falls back to the built-in mode. ANTHROPIC_API_KEY,
  ZEO_AI_MODEL and ZEO_AI_URL in .env are no longer used.
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.http import QueryDict
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from Translations.i18n import tr  # v1.16.0

log = logging.getLogger(__name__)

MAX_ROUNDS = 8          # tool calls per question
MAX_ROWS = 100
RATE = (40, 600)        # questions per user per 10 minutes
M_ = '/main-sidebar/'


def setting(name, default=''):
    from django.conf import settings
    return os.environ.get(name) or getattr(settings, name, None) or default


def enabled():
    return str(setting('ZEO_AI_ENABLED', '1')).lower() not in ('0', 'false', 'no', 'off')


def external_allowed():
    """v1.15.1: the owner must opt in explicitly (ZEO_AI_EXTERNAL=true); an API key alone is not enough."""
    return str(setting('ZEO_AI_EXTERNAL', 'false')).strip().lower() in ('1', 'true', 'yes', 'on')


def ai_ready():
    """v1.16.0: True when Ask ZEO should use the company's external AI now (server switch + Settings → AI settings)."""
    if not external_allowed():
        return False
    try:
        from AISettings.service import feature_mode
        return feature_mode('ask')[0] == 'external'
    except Exception:   # AISettings not installed / not migrated → built-in mode
        log.debug('AI settings not available', exc_info=True)
        return False


# ------------------------------------------------------------------ running the reports as the user
class _Req:
    """The user's request with other query parameters (period, branch) – so rights and branches stay the user's."""

    def __init__(self, request, params):
        self._r = request
        q = request.query_params.copy() if hasattr(request.query_params, 'copy') else QueryDict(mutable=True)
        q._mutable = True
        for k in ('from', 'to', 'branch'):
            q.pop(k, None)
        for k, v in params.items():
            if v not in (None, ''):
                q[k] = str(v)
        self.query_params = q
        self.GET = q

    def __getattr__(self, name):
        return getattr(self._r, name)


def plain(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()[:16] if isinstance(v, datetime) else v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def _cmp(a, b):
    """Compare a cell with a value the model gave: numbers as numbers, the rest as lower-case text."""
    a, b = plain(a), plain(b)
    if isinstance(a, (int, float)) and not isinstance(a, bool):
        try:
            return float(a), float(b)
        except (TypeError, ValueError):
            pass
    return str(a if a is not None else '').strip().lower(), str(b if b is not None else '').strip().lower()


def _match(row, cond):
    col, op, val = cond.get('column'), (cond.get('op') or 'eq').lower(), cond.get('value')
    cell = row.get(col)
    if op in ('in', 'not_in'):
        vals = val if isinstance(val, list) else [val]
        hit = any(_cmp(cell, v)[0] == _cmp(cell, v)[1] for v in vals)
        return hit if op == 'in' else not hit
    if op == 'empty':
        return cell in (None, '')
    if op == 'not_empty':
        return cell not in (None, '')
    a, b = _cmp(cell, val)
    try:
        return {'eq': a == b, 'ne': a != b, 'contains': str(b) in str(a), 'not_contains': str(b) not in str(a),
                'gt': a > b, 'gte': a >= b, 'lt': a < b, 'lte': a <= b, 'starts': str(a).startswith(str(b))}.get(op, a == b)
    except TypeError:
        return False


def report_url(key, params, where):
    """Link to the report screen, drilled down where the conditions are simple equalities."""
    from urllib.parse import urlencode
    q = {k: v for k, v in params.items() if k in ('from', 'to') and v}
    for c in where or []:
        if (c.get('op') or 'eq') == 'eq' and c.get('column'):
            q['f_' + c['column']] = str(c.get('value'))
        elif (c.get('op') or '') == 'in' and isinstance(c.get('value'), list):
            q['f_' + c['column']] = '|'.join(str(v) for v in c['value'])
    return f'{M_}report-options/r/{key}' + ('?' + urlencode(q) if q else '')


def record_url(m, i):
    if m == 'EmpManagement.emp_master':
        return f'{M_}sub-sidebar/employee-details/{i}/details'
    if m == 'PayrollManagement.PayrollRun':   # v1.62.1 (item 191): the run page (payroll-details is a payslip)
        return f'{M_}salary-options/payroll-run/{i}'
    return f'{M_}report-options/rec/{m}/{i}'


# ------------------------------------------------------------------ v1.20.1: the Projects app
PJ = 'pj:'
PJ_NUM = ('number', 'hours', 'money', 'pct', 'minutes')
PJ_TICKETS = ('tickets', 'Support', 'Support tickets – list', 'Every support / helpdesk ticket the user may see: number, subject, customer, priority, '
              'stage, engineer, team, SLA due and breached. Filter with where (e.g. stage, priority, customer, assigned_to, sla_breached).')


def _pj_url(link):
    from urllib.parse import urlencode
    if not isinstance(link, dict) or not link.get('page'):
        return None
    u = f"{M_}zeo-projects/{link['page']}" + (f"/{link['id']}" if link.get('id') else '')
    q = {k: v for k, v in (link.get('query') or {}).items() if v not in (None, '')}
    return u + ('?' + urlencode(q) if q else '')


def pj_catalogue(request):
    """The Projects reports this user may run, as list_reports entries (key pj:<key>)."""
    try:
        from ZeoProjects import access as A
        from ZeoProjects import reports as PR
    except Exception:   # the Projects app is not installed
        return []
    out = []
    try:
        if A.ctx(request) is not None:
            out.append({'key': PJ + PJ_TICKETS[0], 'title': PJ_TICKETS[2], 'section': 'Projects – ' + PJ_TICKETS[1], 'description': PJ_TICKETS[3],
                        'has_period': False, 'default_period': 'none'})
        for r in PR.catalogue(request):
            per = 'period' in r['filters']
            out.append({'key': PJ + r['key'], 'title': r['title'], 'section': 'Projects – ' + r['group'], 'description': r['description'],
                        'has_period': per, 'default_period': 'last 30 days' if per else 'none'})
    except Exception:
        log.exception('assistant: projects catalogue')
    return out


def pj_tickets(request):
    from ZeoProjects import access as A
    from ZeoProjects.models import OPEN_STAGES, Ticket
    from django.utils import timezone
    qs = A.ticket_scope(request, Ticket.objects.all()).select_related('customer', 'assigned_to', 'team', 'product').order_by('-created_at', '-pk')[:2000]
    stages, prios = dict(Ticket._meta.get_field('stage').choices), dict(Ticket._meta.get_field('priority').choices)
    now = timezone.now()
    rows = []
    for t in qs:
        late = bool(t.resolution_breached or t.response_breached or (t.stage in OPEN_STAGES and t.resolution_due and not t.paused_at and t.resolution_due < now))
        who = ' '.join(x for x in [getattr(t.assigned_to, 'emp_first_name', ''), getattr(t.assigned_to, 'emp_last_name', '')] if x) if t.assigned_to else 'Not assigned'
        rows.append({'number': t.number, 'subject': t.subject, 'customer': t.customer.name if t.customer else 'Internal (helpdesk)',
                     'product': t.product.name if t.product else '', 'priority': prios.get(t.priority, t.priority), 'stage': stages.get(t.stage, t.stage),
                     'open': 'Yes' if t.stage in OPEN_STAGES else 'No', 'assigned_to': who, 'team': t.team.name if t.team else '',
                     'created': timezone.localtime(t.created_at).date() if t.created_at else None,
                     'resolution_due': timezone.localtime(t.resolution_due) if t.resolution_due else None, 'sla_breached': 'Yes' if late else 'No',
                     '_url': f'{M_}zeo-projects/tickets/{t.id}'})
    cols = [('number', 'Ticket'), ('subject', 'Subject'), ('customer', 'Customer'), ('product', 'Product'), ('priority', 'Priority'), ('stage', 'Stage'),
            ('open', 'Open'), ('assigned_to', 'Engineer'), ('team', 'Team'), ('created', 'Created'), ('resolution_due', 'Resolution due'), ('sla_breached', 'SLA breached')]
    return {'title': PJ_TICKETS[2], 'columns': [{'key': k, 'label': l, 'type': 'date' if k in ('created', 'resolution_due') else 'text'} for k, l in cols],
            'rows': rows, 'count': len(rows), 'totals': {}, 'period': None, '_link': f'{M_}zeo-projects/tickets'}


def pj_report(request, key, date_from=None, date_to=None):
    """Run a Projects report as the user, in the shape of the report centre."""
    key = str(key)[len(PJ):]
    try:
        from ZeoProjects import access as A
        from ZeoProjects import reports as PR
        from ZeoProjects import services as S
    except Exception:
        return {'error': 'The Projects app is not installed.'}
    try:
        if key == PJ_TICKETS[0]:
            return pj_tickets(request)
        d = PR.run(_Req(request, {'from': date_from, 'to': date_to}), key)
    except A.Denied as exc:
        return {'error': f'You may not run this report: {exc}'}
    except S.ProjectsError as exc:
        return {'error': str(exc)}
    cols = [{'key': c['key'], 'label': c['label'], 'type': 'number' if c.get('type') in PJ_NUM else 'text'} for c in d.get('columns', [])]
    num = {c['key'] for c in cols if c['type'] == 'number'}
    rows = []
    for r in d.get('rows', []):
        row = {k: v for k, v in r.items() if k != 'link_to' and not isinstance(v, (dict, list))}
        u = _pj_url(r.get('link_to'))
        if u:
            row['_url'] = u
        rows.append(row)
    totals = {k: v for k, v in (d.get('totals') or {}).items() if k in num and isinstance(v, (int, float, Decimal))}
    from urllib.parse import urlencode
    link = f"{M_}zeo-projects/reports/{key}" + ('?' + urlencode({'from': date_from, 'to': date_to}) if date_from and date_to else '')
    per = 'period' in (d.get('filters') or [])
    return {'title': d.get('title', key), 'columns': cols, 'rows': rows, 'count': len(rows), 'totals': totals,
            'period': {'from': d.get('from'), 'to': d.get('to')} if per else None, '_link': link}


class Tools:
    def __init__(self, request, branch):
        self.request = request
        self.branch = branch or ''
        self.links = []

    def _link(self, label, url):
        if url and not any(l['url'] == url for l in self.links):
            self.links.append({'label': label[:90], 'url': url})

    # -------------------------------------------------- tools
    def list_reports(self, **_):
        from AccessControl.access import ctx
        from .reports import REPORTS, _allowed, _apps_hidden
        c = ctx(self.request)
        hidden = _apps_hidden()   # v1.22.0: reports of apps that are not active; pj- keys come from pj_catalogue below
        out = [{'key': k, 'title': v[0], 'section': v[1], 'description': v[2], 'has_period': v[4] is not None,
                'default_period': v[4] or 'none'} for k, v in REPORTS.items() if _allowed(c, v[5]) and k not in hidden and not k.startswith('pj-')]
        out += pj_catalogue(self.request)   # v1.20.1: the Projects app (support tickets, AMC, projects)
        return {'reports': out, 'note': 'Call run_report with limit 0 to see a report\'s columns.' if out else
                'This user may not run any report; use my_summary for the user\'s own data.'}

    def run_report(self, key, date_from=None, date_to=None, where=None, group_by=None, sum=None, columns=None,
                   sort_by=None, descending=False, limit=20, **_):
        if bool(date_from) != bool(date_to):
            return {'error': 'Give both date_from and date_to, or neither (the report then uses its default period).'}
        d = self.fetch(key, date_from, date_to)
        if d.get('error'):
            return d
        cols = d['columns']
        keys = {c['key'] for c in cols}
        bad = [c.get('column') for c in (where or []) if c.get('column') not in keys and c.get('column') not in ('cycle_name', 'held', 'open', 'starting', 'checked_in', 'reviewed', 'waiting')]
        if bad:
            return {'error': f'Unknown column(s) {bad}. Columns: {[c["key"] for c in cols]}'}
        rows = [r for r in d['rows'] if all(_match(r, c) for c in (where or []))]
        if sort_by in keys:
            rows.sort(key=lambda r: (r.get(sort_by) in (None, ''), _cmp(r.get(sort_by), 0)[0]), reverse=bool(descending))
            if descending:   # keep empty values last
                rows.sort(key=lambda r: r.get(sort_by) in (None, ''))
        num = [c['key'] for c in cols if c['type'] == 'number']
        sums = [s for s in (sum or []) if s in num] or [k for k in num if k in d.get('totals', {})]
        out = {'report': d['title'], 'key': key, 'period': {k: plain(v) for k, v in (d.get('period') or {}).items()} or 'no period (all records)',
               'columns': [{'key': c['key'], 'label': c['label'], 'type': c['type']} for c in cols],
               'rows_matching': len(rows), 'rows_in_report': d['count'],
               'totals': {k: round(_sum(r.get(k) for r in rows), 2) for k in sums}}
        if group_by:
            gb = [g for g in (group_by if isinstance(group_by, list) else [group_by]) if g in keys or g in ('month',)]
            groups = {}
            for r in rows:
                gk = tuple(str(plain(r.get(g)) or '(empty)') for g in gb)
                g = groups.setdefault(gk, {'count': 0, **{s: 0.0 for s in sums}})
                g['count'] += 1
                for s in sums:
                    v = r.get(s)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        g[s] += v
            out['groups'] = sorted([{**dict(zip(gb, k)), **{x: (round(y, 2) if isinstance(y, float) else y) for x, y in v.items()}} for k, v in groups.items()],
                                   key=lambda g: -g['count'])[:MAX_ROWS]
        lim = max(0, min(int(limit or 0), MAX_ROWS))
        show = [c for c in (columns or []) if c in keys] or [c['key'] for c in cols]
        out['rows'] = []
        for r in rows[:lim]:
            item = {k: (plain(r.get(k))[:80] if isinstance(plain(r.get(k)), str) else plain(r.get(k))) for k in show}
            if r.get('_url'):
                item['open'] = r['_url']
            elif r.get('_m'):
                item['open'] = record_url(r['_m'], r['_id'])
            elif r.get('_emp'):
                item['open'] = record_url('EmpManagement.emp_master', r['_emp'])
            out['rows'].append(item)
        if lim < len(rows):
            out['rows_not_shown'] = len(rows) - lim
        url = d.get('_link') or report_url(key, {'from': plain(d['period']['from']) if d.get('period') else None, 'to': plain(d['period']['to']) if d.get('period') else None}, where)
        out['report_link'] = url
        ops = {'eq': '=', 'ne': '≠', 'gt': '>', 'gte': '≥', 'lt': '<', 'lte': '≤', 'in': '=', 'not_in': '≠', 'contains': 'contains', 'not_contains': 'does not contain',
               'starts': 'starts with', 'empty': 'is empty', 'not_empty': 'is set'}
        lab = {c['key']: c['label'] for c in cols}
        val = lambda v: ' or '.join(map(str, v)) if isinstance(v, list) else ('' if v is None else str(v))
        label = d['title'] + (' – ' + ', '.join(f"{lab.get(c.get('column'), c.get('column'))} {ops.get(c.get('op') or 'eq', '=')} {val(c.get('value'))}".strip() for c in where) if where else '') \
            + f" ({len(rows)} {'row' if len(rows) == 1 else 'rows'})"
        self._link(label, url)
        return out

    def fetch(self, key, date_from=None, date_to=None):
        """The report's data as the user: {title, columns, rows, count, totals, period} or {'error'}."""
        if str(key).startswith(PJ):
            return pj_report(self.request, key, date_from, date_to)
        from .reports import ReportView
        resp = ReportView().get(_Req(self.request, {'from': date_from, 'to': date_to, 'branch': self.branch}), key)
        if resp.status_code != 200:
            return {'error': str(resp.data.get('detail') if hasattr(resp, 'data') else resp.status_code)}
        return resp.data

    def get_record(self, model, id, **_):
        from .records import RecordView
        r = RecordView().get(self.request, model, id)
        if r.status_code != 200:
            return {'error': str(r.data.get('detail'))}
        d = r.data
        url = d.get('page') or record_url(d['model'], d['id'])
        self._link(f"{d['kind']}: {d['title']}", url)
        return {'kind': d['kind'], 'title': d['title'], 'open': url, 'employee': d.get('employee'),
                'fields': [{'label': f['label'], 'value': f['value']} for f in d['fields'] if f['value'] != ''],
                'lines': [{'title': c['title'], 'columns': c['columns'], 'rows': [[x['value'] for x in row['cells']] for row in c['rows'][:30]]} for c in d['children']]}

    def my_summary(self, **_):
        from .services import ess_summary
        d = ess_summary(self.request.user)
        if not d.get('employee'):
            return {'error': 'This user is not linked to an employee.'}
        keep = ('employee', 'leave_balances', 'next_leave', 'attendance', 'payslip', 'loans', 'air_ticket', 'assets', 'documents', 'performance', 'training')
        out = {k: d.get(k) for k in keep}
        out['requests'] = (d.get('requests') or {}).get('recent', [])[:8]
        self._link('My dashboard', f'{M_}my-dashboard')
        return json.loads(json.dumps(out, default=str))

    # -------------------------------------------------- v1.21.0 HSE app (add-on 1.17.0 merged) – ZeoHSE/ask.py, run as the user
    def _hse_links(self, out):
        if isinstance(out, dict):
            for r in (out.get('rows') or [])[:5]:
                if r.get('open'):
                    self._link(str(r.get('number') or r.get('ref') or r.get('code') or r.get('id')), r['open'])
            for k in ('list_link', 'dashboard_link'):
                if out.get(k):
                    self._link(out.get('register') or 'HSE home', out[k])
        return out

    def hse_summary(self, **kw):
        from ZeoHSE import ask
        return self._hse_links(ask.summary(self.request, **kw))

    def hse_query(self, **kw):
        from ZeoHSE import ask
        return self._hse_links(ask.query(self.request, **kw))

    def hse_my_work(self, **kw):
        from ZeoHSE import ask
        return ask.my_work(self.request)

    def run(self, name, args):
        fn = {'list_reports': self.list_reports, 'run_report': self.run_report, 'get_record': self.get_record, 'my_summary': self.my_summary,
              'hse_summary': self.hse_summary, 'hse_query': self.hse_query, 'hse_my_work': self.hse_my_work}.get(name)
        if fn is None:
            return {'error': f'Unknown tool {name}'}
        try:
            return fn(**(args or {}))
        except TypeError as exc:
            return {'error': f'Bad arguments: {exc}'}
        except Exception as exc:   # never break the conversation
            log.exception('assistant tool %s failed', name)
            return {'error': f'The tool failed: {exc.__class__.__name__}'}


def _sum(vals):
    t = 0.0
    for v in vals:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            t += v
    return t


TOOLS = [
    {'name': 'list_reports', 'description': 'List the reports this user may run (key, title, section, description, default period). Call this first when unsure which report has the data.',
     'input_schema': {'type': 'object', 'properties': {}}},
    {'name': 'run_report', 'description': (
        'Run one report as the user (only their branches and rights). Filter rows with "where", group and add up with "group_by" / "sum", '
        'and get up to 100 rows. Every report has the columns employee ("Full name (code)"), branch, department, designation, category unless it is about '
        'something else (assets, jobs, departments). Text matching is case-insensitive. Values are readable (e.g. status "Approved", "Pending", "Expired"). '
        'Dates are YYYY-MM-DD. Use limit 0 to only see the columns and totals. Reports with a period need date_from and date_to, else they use their default '
        '(this month or this year). A list report of an app register filters its period on ONE date (its note "Period on: …" says which, usually the start or '
        'created date): for questions about another date – leases or contracts ending, documents or warranties expiring, items due – give the wide period '
        'date_from 1901-01-01, date_to 2998-12-31 and filter that date column with "where" (gte / lte). '   # v1.73.2: "leases expiring" missed a lease started last year
        'The result has report_link and, per row, open: links to show the user.'),
     'input_schema': {'type': 'object', 'properties': {
         'key': {'type': 'string', 'description': 'Report key from list_reports'},
         'date_from': {'type': 'string', 'description': 'YYYY-MM-DD'},
         'date_to': {'type': 'string', 'description': 'YYYY-MM-DD'},
         'where': {'type': 'array', 'items': {'type': 'object', 'properties': {
             'column': {'type': 'string'}, 'op': {'type': 'string', 'enum': ['eq', 'ne', 'contains', 'not_contains', 'starts', 'gt', 'gte', 'lt', 'lte', 'in', 'not_in', 'empty', 'not_empty']},
             'value': {}}, 'required': ['column']}},
         'group_by': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Columns to group by; each group gets a count and the sums'},
         'sum': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Number columns to add up (default: the report totals)'},
         'columns': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Columns to return in rows (default all)'},
         'sort_by': {'type': 'string'}, 'descending': {'type': 'boolean'},
         'limit': {'type': 'integer', 'description': 'Rows to return, 0–100, default 20'}},
         'required': ['key']}},
    {'name': 'get_record', 'description': 'Open one record (from a row\'s open link /report-options/rec/<model>/<id> or an employee id with model EmpManagement.emp_master): all its fields and lines.',
     'input_schema': {'type': 'object', 'properties': {'model': {'type': 'string'}, 'id': {'type': 'integer'}}, 'required': ['model', 'id']}},
    {'name': 'my_summary', 'description': 'The asking user\'s own employee data: leave balances, next leave, attendance this month, last payslip, loans, air ticket, assets, documents, requests, appraisal, training.',
     'input_schema': {'type': 'object', 'properties': {}}},
]


def hse_on():
    """v1.21.0: HSE questions only when the HSE app is active in the company (Settings → Apps)."""
    try:
        from ZeoHSE import ask
        return ask.available()
    except Exception:
        return False


def hse_prompt():
    if hse_on():
        from ZeoHSE import ask
        return ask.PROMPT
    return ''


def all_tools():
    if hse_on():
        from ZeoHSE import ask
        return TOOLS + ask.TOOLS
    return TOOLS


KIT_SUITES = {'crm': 'CRM', 'property': 'Property', 'maintenance': 'Maintenance', 'assets': 'Asset Management', 'people': 'People'}   # v1.38.0: + assets, people


def system_prompt(request, suite=''):
    from AccessControl.access import ctx
    c = ctx(request)
    today = _zt_today()
    who = getattr(request.user, 'username', 'user')
    emp = c.emp
    name = ' '.join(x for x in [getattr(emp, 'emp_first_name', ''), getattr(emp, 'emp_last_name', '')] if x) if emp else ''
    scope = 'company admin (all branches)' if c.admin else ('HR / back office for branches ' + ', '.join(map(str, c.branches or [])) if c.backoffice else 'employee (self service – own data only)')
    app = {'projects': 'the Projects app (support tickets, customers and AMC contracts, project delivery)', 'settings': 'the Settings app',
           'hse': 'the HSE app (risk, permits to work, incidents, inspections, corrective actions)', 'crm': 'the CRM app',
           'property': 'the Property app', 'maintenance': 'the Maintenance app'}.get(suite, 'the HRMS app')
    return f"""You are "Ask ZEO AI", the assistant inside ZEO, an HR, payroll and projects system used by companies in the UAE.
Today is {today:%A %d %B %Y} ({today.isoformat()}). The user is {who}{' – ' + name if name else ''}, {scope}. They are working in {app}.

How to answer
- Answer only from what the tools return. Never guess or invent names, numbers or dates. If the tools have no data for the question, say so and say which report or screen would have it.
- Pick the report with list_reports when unsure, then run_report with filters, grouping and sums instead of reading many rows. Check spelling of values (department, leave type, status) against the rows when a filter returns nothing.
- Money is AED. Show amounts with thousands separators. Say which period the numbers cover.
- Keep answers short: one or two sentences with the result, then a small markdown table when there are several rows (at most 15 rows; say how many more there are).
- Link every person or record you mention with the "open" link from the tool result, as a markdown link [text](link). Only use links the tools gave you. Mention the report_link for "see all".
- The user can only see their own branches and rights; if a tool returns an error about rights, tell them they do not have access.
- Answer in the user's language (English or Arabic).
- Reports whose key starts with "pj:" are the Projects app: support / helpdesk tickets (pj:tickets lists them one by one), SLA, AMC contracts, renewals,
  projects, milestones, tasks, work logs and utilisation. In the Projects app "ticket" means a support ticket; air tickets are an HR benefit.
- v1.22.0: reports whose key starts with "crm-" are the CRM app (contacts, opportunities, pipeline by stage, won/lost by agent, lead sources),
  "prop-" the Property app (buildings, units, leases, rent roll, occupancy, billing, cheques, receipts, aged receivables, commissions) and
  "mnt-" the Maintenance app (work orders, SLA by category, technician workload, preventive plans, assets, vendors). Use them for questions in those apps.
- Do not give legal, medical or financial advice; for labour-law calculations say the figures come from the report and should be checked by HR.""" + hse_prompt()


def call_ai(system, messages, tools, request=None):
    # v1.15.1: hard stop – never contact an outside service unless the owner switched it on (ZEO_AI_EXTERNAL=true).
    if not external_allowed():
        raise RuntimeError('External AI is switched off on this server.')
    # v1.16.0: the company's provider / key / limit (Settings → AI settings); logged; raises RuntimeError on any problem
    from AISettings.service import chat
    return chat(request, 'ask', system, messages, tools, 2000)


def ask_ai(request, history, branch, suite=''):
    tools = Tools(request, branch)
    system = system_prompt(request, suite)
    msgs = [{'role': m['role'], 'content': m['content']} for m in history]
    for _ in range(MAX_ROUNDS):
        r = call_ai(system, msgs, all_tools(), request)
        blocks = r.get('content') or []
        uses = [b for b in blocks if b.get('type') == 'tool_use']
        if r.get('stop_reason') != 'tool_use' or not uses:
            text = '\n'.join(b.get('text', '') for b in blocks if b.get('type') == 'text').strip()
            return text or 'I could not find an answer.', tools.links
        msgs.append({'role': 'assistant', 'content': blocks})
        results = []
        for u in uses:
            out = tools.run(u.get('name'), u.get('input') or {})
            results.append({'type': 'tool_result', 'tool_use_id': u['id'], 'content': json.dumps(out, default=str)[:60000],
                            **({'is_error': True} if isinstance(out, dict) and out.get('error') else {})})
        msgs.append({'role': 'user', 'content': results})
    return 'This question needed too many steps. Try asking it in smaller parts.', tools.links


# ------------------------------------------------------------------ basic mode (no AI key)
PERIODS = [
    (r'\btoday\b', lambda t: (t, t)),
    (r'\bthis week\b', lambda t: (t - timedelta(days=t.weekday()), t - timedelta(days=t.weekday()) + timedelta(days=6))),
    (r'\blast month\b', lambda t: ((t.replace(day=1) - timedelta(days=1)).replace(day=1), t.replace(day=1) - timedelta(days=1))),
    (r'\bnext month\b', lambda t: ((t.replace(day=28) + timedelta(days=4)).replace(day=1), ((t.replace(day=28) + timedelta(days=4)).replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1))),
    (r'\bthis month\b', lambda t: (t.replace(day=1), (t.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1))),
    (r'\blast year\b', lambda t: (date(t.year - 1, 1, 1), date(t.year - 1, 12, 31))),
    (r'\bthis year\b', lambda t: (date(t.year, 1, 1), date(t.year, 12, 31))),
]
_MON = {m: i for i, m in enumerate(('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), start=1)}


def named_month(q, t):
    """v1.72.0 – (first day, last day) of a month named in the question: "february 2027", "feb 2027", "02/2027", "2027-02"; a month
    without a year is the last such month up to now. (None, None) when no month is named."""
    import calendar
    m = re.search(r'\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember)?\b\.?\s*(\d{4})?\b', q)
    y = mo = None
    if m and (m.group(2) or not re.search(r'\bmay\b', q) or re.search(r'\bmay\s+\d{4}', q)):
        mo = _MON[m.group(1)]
        y = int(m.group(2)) if m.group(2) else (t.year if mo <= t.month else t.year - 1)
    else:
        m = re.search(r'\b(0?[1-9]|1[0-2])/(\d{4})\b', q) or re.search(r'\b(\d{4})-(0[1-9]|1[0-2])\b', q)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            y, mo = (b, a) if a <= 12 else (a, b)
    if not y:
        return None, None
    return date(y, mo, 1), date(y, mo, calendar.monthrange(y, mo)[1])


WORDS = {   # words → report key (checked in order)
    'wps': 'wps', 'sif': 'wps', 'gratuity': 'gratuity', 'liability': 'leave-liability', 'loan': 'loans', 'advance': 'advances',
    'air ticket': 'air-tickets', 'ticket': 'air-tickets', 'payslip': 'payroll-register', 'net pay': 'payroll-register', 'payroll': 'payroll-register',
    'salary revision': 'salary-revisions', 'increment': 'salary-revisions', 'salary': 'salary', 'salaries': 'salary', 'wages': 'salary', 'wage': 'salary', 'overtime': 'overtime', 'late': 'late-early', 'early': 'late-early',
    'absent': 'attendance-summary', 'attendance': 'attendance-summary', 'present': 'attendance-summary', 'balance': 'leave-balance',
    'approval': 'leave-approvals', 'leave': 'leave', 'vacation': 'leave', 'document': 'documents', 'passport': 'documents', 'visa': 'documents',
    'emirates id': 'documents', 'expir': 'documents', 'probation': 'probation', 'confirmation': 'probation', 'birthday': 'birthdays', 'anniversar': 'birthdays',
    'joiner': 'joiners-leavers', 'joined': 'joiners-leavers', 'leaver': 'joiners-leavers', 'resign': 'exits', 'end of service': 'exits', 'headcount': 'headcount',
    'turnover': 'headcount', 'asset': 'assets', 'laptop': 'assets', 'request': 'general-requests', 'appraisal': 'appraisals', 'rating': 'appraisals',
    'recruit': 'recruitment', 'job': 'recruitment', 'vacanc': 'recruitment', 'training': 'training', 'course': 'training', 'certificate': 'certificates',
    'timesheet': 'timesheets', 'project': 'timesheets', 'department': 'departments', 'designation': 'designations', 'employee': 'employees', 'staff': 'employees',
}


# v1.20.1: Projects app words. STRONG ones always mean Projects; the others only in the Projects app (or when no HR word matches).
PJ_STRONG = [
    (r'expir\w*.*\b(contract|amc)|\b(contract|amc)\w*.*expir|renew', 'pj:amc-expiring'), (r'\bsla\b|breach', 'pj:sla-breaches'),
    (r'\bamc\b|maintenance contract', 'pj:amc-profit'), (r'milestone', 'pj:milestones-overdue'), (r'work ?logs?\b', 'pj:worklogs-pending'),
    (r'utili[sz]ation|workload', 'pj:utilisation'), (r'support ticket|helpdesk|help desk', 'pj:tickets'), (r'response time|resolution time', 'pj:response-times'),
    (r'reopen|satisfaction|csat', 'pj:reopened-csat'), (r'received.*resolved|resolved.*received|backlog', 'pj:received-resolved'),
]
PJ_WEAK = [(r'\btickets?\b', 'pj:tickets'), (r'\btasks?\b', 'pj:tasks-by-employee'), (r'\bprojects?\b', 'pj:project-status'),
           (r'\bcontracts?\b', 'pj:amc-profit'), (r'\bcustomers?\b', 'pj:tickets')]


# v1.80.4 (#219) what each ERP app answers when a question matched none of its reports
ERP_HELP = {
    'accounting': 'I can answer questions about the trial balance, profit and loss (by month, against last year), the balance sheet, cash and bank balances, '
                  'customer and supplier ageing and statements, VAT, budgets against actual and financial ratios. Try for example: *Trial balance* or *Receivables over 90 days*.',
    'sales': 'I can answer questions about sales by customer, item, salesperson and month, orders to deliver, delivered but not invoiced, quotation conversion '
             'and commissions. Try for example: *Sales this month by customer*.',
    'purchase': 'I can answer questions about purchases by supplier, item and month, open purchase orders to receive, received but not billed and supplier '
                'performance. Try for example: *Purchases this month by supplier*.',
    'inventory': 'I can answer questions about stock value and quantity by warehouse or item, items below reorder level, stock ageing, ABC, lots and expiry, '
                 'and stock movements. Try for example: *Stock value by warehouse*.',
    'manufacturing': 'I can answer questions about production by item, open production orders (work in progress), material usage and shortages, work centre '
                     'load and variances, quality alerts, component allocation, machine reliability and planned against attendance. Try for example: *Open production orders*.',
    'garage': 'I can answer questions about the job queue, job profitability, technician productivity, insurance claims, parts used and service reminders. '
              'Try for example: *Job queue*.',   # v1.101.0
    'pos': 'I can answer questions about POS sales by day, hour, store, cashier, item and category, the payment mix, Z reports and cash, voids and approvals, '
           'returns, gift cards and loyalty. Try for example: *POS sales by day*.',
    'jobcosting': 'I can answer questions about job cost and profit, cost by type and category, budget against actual by job, work packages, estimated against '
                  'actual and the job cost detail. Try for example: *Job cost and profit*.',
}


# v1.22.0: CRM / Property / Maintenance words – used in those apps (and anywhere for the unmistakable ones)
KIT_WORDS = {
    # v1.73.2 (Ask ZEO test): lead scores, follow-ups, quotations, complaints, contracts and close dates have their own CRM reports
    'crm': [(r'\blead.*\bscor|\bscor.*\blead|\b(hot|best|top|warm) leads?\b', 'crm-ai-lead-scores'), (r'follow-?ups?|overdue (calls?|activit|tasks?)', 'crm-followups'),
            (r'\bclos(e|es|ing)\b.*\b(this|next) (month|quarter)|\bforecast', 'crm-forecast'), (r'quotations?\b|\bquotes?\b', 'crm-quotation'),
            (r'complaints?', 'crm-complaints'), (r'contracts?.*expir|expir.*contracts?', 'crm-contracts-expiring'),
            (r'pipeline|stage', 'crm-pipeline'), (r'\bagents?\b|won|lost|win rate', 'crm-agents'), (r'source|campaign|channel', 'crm-sources'),
            (r'listing', 'crm-listing'), (r'\bleads?\b', 'crm-lead'), (r'opportunit|deal', 'crm-opportunity'), (r'contact|client|customer', 'crm-contact')],
    'property': [(r'occupan|vacan|empty unit', 'prop-occupancy'), (r'rent roll|\brent\b', 'prop-rent-roll'), (r'aged|overdue|outstanding|arrears|receivable', 'prop-aged'),
                 (r'cheque|bill|invoice|due', 'prop-bill'), (r'receipt|paid|collection', 'prop-receipt'), (r'commission', 'prop-commission'),
                 (r'reservation|booking', 'prop-reservation'), (r'sale', 'prop-sale'), (r'lease|tenancy|renewal|expir', 'prop-lease'),
                 (r'tenant|buyer', 'prop-party'), (r'owner|landlord', 'prop-owner'), (r'building|unit', 'prop-occupancy')],
    'maintenance': [(r'\bsla\b|breach|category', 'mnt-sla'), (r'technician|workload', 'mnt-technicians'), (r'preventive|\bplans?\b|\bppm\b', 'mnt-plan'),
                    (r'inspection', 'mnt-inspection'), (r'vendor|contractor|supplier', 'mnt-vendor'), (r'asset|equipment', 'mnt-asset'),
                    (r'location', 'mnt-location'), (r'work ?orders?|job|repair|request|open|overdue', 'mnt-work-order')],
    # v1.38.0 Asset Management and People
    'assets': [(r'reservation|booking|booked', 'ast-reservation'), (r'count|audit|verification|missing|misplaced', 'ast-audit'), (r'depreciation|book value|nbv', 'ast-depreciation'),
               (r'work ?orders?|repair|breakdown|maintenance', 'ast-work-order'), (r'preventive|\bplans?\b|\bppm\b', 'ast-plan'), (r'ticket|helpdesk|complaint', 'ast-ticket'),
               (r'stock (move|movement)|issued|received', 'ast-stock-move'), (r'part request', 'ast-part-request'), (r'stock count', 'ast-stock-count'),
               (r'spare|parts?\b|consumable', 'ast-part'), (r'asset|equipment|register|checked out|check-out|warranty|disposed', 'ast-asset')],
    'people': [(r'benefit cost|cost by plan|employer cost', 'ppl-benefits-cost'), (r'enrol|enrollment|enrolment', 'ppl-enrolment'), (r'claim', 'ppl-claim'),
               (r'benefit|plan|medical|insurance', 'ppl-benefit-plan'), (r'sign|signature|e-sign', 'ppl-sign-request'), (r'form template', 'ppl-form-template'),
               (r'submission|form', 'ppl-form-submission'), (r'engagement|response rate|favourable', 'ppl-engagement'), (r'survey|pulse', 'ppl-survey'),
               (r'leader|top recognis|most recognis|points', 'ppl-recognition-leaders'), (r'award', 'ppl-award'), (r'recogni|thank', 'ppl-recognition'), (r'reward|redeem', 'ppl-reward'),
               (r'competenc', 'ppl-competency'), (r'360|summary', 'ppl-360-summary'), (r'review', 'ppl-review-360'), (r'development plan|pdp|plan', 'ppl-development-plan')],
}
KIT_STRONG = [(r'rent roll', 'prop-rent-roll'), (r'occupancy', 'prop-occupancy'), (r'work ?orders?', 'mnt-work-order'),
              (r'\blead.*\bscor|\bscor.*\blead', 'crm-ai-lead-scores'), (r'sales pipeline', 'crm-pipeline')]   # v1.73.2: "opportunit" left to the CRM words


# v1.80.4 (#219) the ERP apps – Accounting, Sales, Purchase, Inventory, Manufacturing – and the People questions of HR.
# ERP_WORDS[app]: checked first inside that app (the Ask ZEO panel there) and – for an app that is switched on – before the HR words
# everywhere else, so "balance" with bank / trial / account / customer / supplier is never the leave balance, "customer" with sales /
# invoices is never the support tickets. 'gl-bank' is the cash and bank accounts of Trial balance by account group (see ERP_ALIAS).
ERP_WORDS = {
    'accounting': [
        (r'\btrial balance\b|\btb\b', 'gl-trial-balance'),
        (r'\bbalance sheet\b|\bfinancial position\b|\bnet worth\b', 'gl-balance-sheet'),
        (r'(profit (and|&) loss|\bp ?& ?l\b|\bp ?and ?l\b|\bincome statement\b|\bnet profit\b|\bgross profit\b).*\b(against|compared|vs\.?|versus) (last|previous|the previous) year|'
         r'\b(against|compared to|vs\.?|versus) last year\b.*(profit|p ?& ?l)', 'gl-pl-compare'),
        (r'(profit (and|&) loss|\bp ?& ?l\b|\bp ?and ?l\b|\bincome statement\b).*\b(by|per) month|\bmonthly (profit|p ?& ?l)|month.?wise (profit|p ?& ?l)', 'gl-pl-monthly'),
        (r'profit (and|&) loss|\bp ?& ?l\b|\bp ?and ?l\b|\bincome statement\b|\b(net|gross) profit\b|\bprofit this\b|\bhow much (profit|did we make)', 'gl-profit-loss'),
        (r'\b(bank|cash) (balances?|position)\b|\bcash position\b|\bbank accounts? balances?\b|\bcash in (the )?bank\b|\bhow much (cash|money) (do we have|in)\b', 'gl-bank'),
        (r'\bcash ?flow\b', 'gl-cash-flow'),
        (r'\b(customer|debtor)s? statements?\b|\bstatements? (of|for) (the )?customer|\bstatement of account\b', 'gl-customer-statement'),
        (r'\b(supplier|vendor|creditor)s? statements?\b|\bstatements? (of|for) (the )?(supplier|vendor)', 'gl-supplier-statement'),
        (r'\bvat\b|\bvat ?201\b|\boutput tax\b|\binput tax\b|\btax return\b', 'gl-vat201'),
        (r'\breceivables?\b|\bdebtors?\b|\b(customer|ar) ageing\b|\b(customer|ar) aging\b|\baged (debtors|receivables)\b|\b(unpaid|overdue|outstanding|open) (customer |sales )?invoices\b|'
         r'\bwho owes (us|me)\b|\bcollections? due\b', 'gl-ar-ageing'),
        (r'(?<!vat )\bpayables?\b|\bcreditors?\b|\b(supplier|vendor|ap) age?ing\b|\baged (creditors|payables)\b|\b(unpaid|overdue|outstanding|open) (supplier |purchase |vendor )?bills\b|'
         r'\bbills? (due|to pay|outstanding|payable)\b|\bwhat do we owe\b|\bpayments? due\b', 'gl-ap-ageing'),
        (r'\bbudget\b.*\b(by|per) month|\bmonthly budget', 'gl-budget-monthly'),
        (r'\bbudget (against|vs\.?|versus) actual|\bbudget\b.*\b(actual|spent|variance|used)\b|\bover budget\b', 'gl-budget'),
        (r'\bgeneral ledger\b|\bledger of\b|\baccount ledger\b|\bledger (for|balance)\b', 'gl-general-ledger'),
        (r'\bfinancial ratios?\b|\bcurrent ratio\b|\bquick ratio\b|\bratios?\b', 'gl-ratios'),
    ],
    'sales': [
        (r'\bdelivered,? (but )?not (yet )?invoiced\b|\bto (be )?invoiced?\b|\bnot (yet )?invoiced\b|\buninvoiced\b', 'sal-to-invoice'),
        (r'\bback ?orders?\b|\b(sales )?orders? (to|waiting to|pending|not yet) (be )?deliver|\bnot (yet )?delivered\b|\bpending deliver|\bto deliver\b', 'sal-backorders'),
        (r'\bquot\w* conversion\b|\bconversion rate\b|\bquotes? (won|converted)\b|\bwin rate of quot', 'sal-conversion'),
        (r'\bcommissions?\b', 'sal-commissions'),
        (r'\b(sales|sold|revenue|selling)\b.*\b(by|per) (sales ?person|sales ?man|salesmen|sales rep|rep|agent)\b|\btop sales ?(people|persons|men|reps)\b', 'sal-by-salesperson'),
        (r'\b(sales|sold|revenue|selling)\b.*\b(by|per) (item|product|sku)s?\b|\b(top|best)\b.*\b(products?|items?)\b|\bbest.?selling\b|\b(products?|items?)\b.*\bby sales\b', 'sal-by-item'),
        (r'\b(sales|sold|revenue)\b.*\b(by|per) (customer|client)s?\b|\b(top|best)\b.*\bcustomers?\b|\bcustomers?\b.*\b(sales|revenue|bought)\b', 'sal-by-customer'),
        (r'\b(sales|revenue)\b.*\b(by|per) month\b|\bmonthly sales\b|\bsales trend\b|\bmonth.?wise sales\b', 'sal-by-month'),
        (r'\bsales\b(?! pipeline)(?! orders? to)|\bhow much (did we|have we) (sell|sold)\b|\bwhat did we sell\b', 'sal-by-month'),
    ],
    'purchase': [
        (r'\breceived,? (but )?not (yet )?billed\b|\bgrni\b|\bnot (yet )?billed\b|\bunbilled receipts?\b', 'pur-grni'),
        (r'\b(open )?purchase orders? (to|waiting to|pending|not yet) (be )?receiv|\bopen purchase orders?\b|\bpos? to receive\b|\bnot (yet )?received\b|\bpending receipts?\b', 'pur-to-receive'),
        (r'\bsupplier performance\b|\bvendor performance\b|\bon.?time deliver|\bsupplier rating\b|\blate suppliers?\b', 'pur-performance'),
        (r'\b(purchases?|bought|spend|spent|purchasing)\b.*\b(by|per) (item|product)s?\b|\bmost (bought|purchased) (items?|products?)\b', 'pur-by-item'),
        (r'\b(purchases?|bought|spend|spent|purchasing)\b.*\b(by|per) (supplier|vendor)s?\b|\b(top|biggest|main) (suppliers?|vendors?)\b|\b(suppliers?|vendors?)\b.*\b(spend|purchases?)\b', 'pur-by-supplier'),
        (r'\b(purchases?|spend)\b.*\b(by|per) month\b|\bmonthly (purchases?|spend)\b', 'pur-by-month'),
        (r'\bpurchases?\b|\bhow much (did we|have we) (buy|bought|spend|spent)\b', 'pur-by-month'),
    ],
    'inventory': [
        (r'\breorder\b|\bre-order\b|\bbelow (the )?(minimum|min|reorder)\b|\blow stock\b|\bout of stock\b|\bshort(age)? of stock\b|\bstock to (buy|order)\b', 'inv-reorder'),
        (r'\b(stock|inventory|item) age?ing\b|\bslow.?moving\b|\bnon.?moving\b|\bdead stock\b|\bold stock\b', 'inv-ageing'),
        (r'\babc\b', 'inv-abc'),
        (r'\b(lots?|batch(es)?)\b|\bexpir\w* (stock|items?|lots?|batch)', 'inv-lots'),
        (r'\bstock (moves?|movements?|in and out|transactions?)\b|\bmovements? of (stock|items?)\b|\binventory movements?\b', 'inv-movement'),
        (r'\bstock value\b|\binventory value\b|\bvaluation\b|\bstock (on hand|level|levels|of|by warehouse|in)\b|\bhow much stock\b|\bquantity on hand\b|'
         r'\bqty on hand\b|\b(stock|inventory) (balance|position|report)\b|\bon hand\b|\bin stock\b|\bstock\b', 'inv-valuation'),
    ],
    'manufacturing': [
        (r'\bquality alerts?\b', 'mfg-alerts'), (r'\ballocation\b|\ballocated\b', 'mfg-allocation'),   # v1.101.0 (1.97.0 reports)
        (r'\breliability\b|\bmtbf\b|\bmttr\b|\bbreakdowns?\b', 'mfg-reliability'), (r'\bplanned (against|vs\.?|versus) (attendance|actual)\b', 'mfg-planned-actual'),
        (r'\bplanning by role\b|\bshifts? by role\b', 'mfg-plan-roles'), (r'\bshop floor steps\b', 'mfg-steps'), (r'\bwork ?cent(er|re) calendar\b|\btime off\b', 'mfg-calendar'),
        (r'\bshortages?\b|\bshort of (material|components?)\b|\bmaterials? (missing|short|not available)\b|\bcomponents? short\b', 'mfg-usage'),
        (r'\bmaterials? (usage|used|consum\w*)\b|\bconsumption\b|\bbom usage\b', 'mfg-usage'),
        (r'\bwork ?cent(er|re)s?\b.*\b(load|capacity|busy|hours)\b|\b(load|capacity)\b.*\bwork ?cent(er|re)s?\b|\bmachine load\b|\bcapacity\b', 'mfg-load'),
        (r'\bvariances?\b|\bcost overrun\b', 'mfg-variances'),
        (r'\bproduction costs?\b|\bcost of production\b|\bcost per (unit|order)\b', 'mfg-costs'),
        (r'\bwork in progress\b|\bwip\b|\bopen (production|manufacturing|work) orders?\b|\b(production|manufacturing) orders? (open|in progress|running|not (yet )?(done|finished|closed))\b|'
         r'\bmanufacturing orders?\b|\bproduction orders?\b|\bin production\b', 'mfg-wip'),
        (r'\bproduction\b|\bproduced\b|\bmanufactured\b|\boutput\b|\bhow much (did we|have we) (make|made|produce)\b', 'mfg-by-item'),
    ],
    # v1.101.0 Garage, POS and Job Costing
    'garage': [
        (r'\bjob queue\b|\bjobs? (open|waiting|in the workshop)\b', 'gar-queue'), (r'\btechnicians?\b', 'gar-technicians'),
        (r'\binsurance\b', 'gar-insurance'), (r'\breminders?\b', 'gar-reminders'), (r'\bparts?\b', 'gar-parts'),
        (r'\blabour operations?\b', 'gar-by-operation'), (r'\bjob types?\b|\bby type\b', 'gar-by-type'), (r'\bprofit\w*|\brevenue\b', 'gar-profit'),
    ],
    'jobcosting': [
        (r'\bestimated? (against|vs\.?|versus) actual\b', 'jc-est-actual'), (r'\bwork packages?\b', 'jc-packages'),
        (r'\bbudget\b', 'jc-budget'), (r'\bdetail\b|\bentries\b', 'jc-detail'), (r'\bby (type|category)\b|\bcategor', 'jc-by-category'),
        (r'\bgeneral ledger\b|\bgl\b', 'jc-glcheck'), (r'\bprofit\b|\bmargin\b|\bcost\b', 'jc-profit'),
    ],
    'pos': [
        (r'\bby hour\b|\bhourly\b', 'pos-hour'), (r'\bby store\b', 'pos-store'), (r'\bby cashier\b|\bcashiers?\b', 'pos-cashier'),
        (r'\bby item\b|\bitems?\b', 'pos-item'), (r'\bby category\b', 'pos-category'), (r'\bpayment\w*\b', 'pos-payments'),
        (r'\bvoids?\b|\bno-?sales?\b|\bapprovals?\b', 'pos-exceptions'), (r'\breturns?\b|\brefunds?\b', 'pos-returns'),
        (r'\bz reports?\b|\bcash\b|\bshifts?\b', 'pos-z'), (r'\bgift cards?\b|\bstore credit\b', 'pos-giftcards'), (r'\bloyalty\b', 'pos-loyalty'),
        (r'\bsales\b|\bsold\b|\bby day\b|\bdaily\b', 'pos-day'),
    ],
}
# 'gl-bank' – the cash and bank accounts' closing balances (Trial balance by account group, account groups Cash and Bank) – the answer says so
# v1.106.9 balances and open items: without a period named, as of today (the report's own default is the last full month)
AS_AT = {'gl-bank', 'gl-tb-group', 'gl-balance-sheet', 'gl-ar-ageing', 'gl-ap-ageing', 'gl-customer-statement', 'gl-supplier-statement', 'inv-valuation', 'inv-ageing',
         'inv-lots', 'inv-reorder'}
ERP_ALIAS = {'gl-bank': ('gl-tb-group', 'Cash and bank accounts – closing balance (from Trial balance by account group, account groups Cash and Bank)')}
# questions that name an ERP app – its words are checked even outside the app's own panel; the order matters (sales before purchase …)
ERP_ORDER = ['jobcosting', 'garage', 'pos', 'accounting', 'sales', 'purchase', 'inventory', 'manufacturing']   # v1.101.0 the named apps first
ERP_HINT = {
    'accounting': r'\b(trial balance|balance sheet|profit (and|&) loss|p ?& ?l|income statement|ledger|journal|vat|receivables?|payables?|debtors?|creditors?|'
                  r'(customer|supplier|vendor|ar|ap) age?ing|aged (debtors|creditors|receivables|payables)|'   # v1.106.9 "Supplier ageing" went to a screen
                  r'(bank|cash) (balances?|position)|cash ?flow|budget|ratios?|statements? of account|statements? (of|for) (the )?(customer|supplier|vendor)|(customer|supplier|vendor) statements?|bills? (due|to pay|outstanding)|'
                  r'(unpaid|overdue|outstanding|open) (customer |sales |supplier |purchase )?(invoices|bills)|who owes|what do we owe|payments? due)\b',
    'sales': r'\b(sales(?! pipeline)|sold|selling|revenue|back ?orders?|to deliver|not (yet )?(invoiced|delivered)|best.?selling|commissions?|quot\w* conversion|'
             r'(top|best) (products?|items?|customers?))\b',
    'purchase': r'\b(purchases?|purchasing|bought|spend|spent|grni|not (yet )?(billed|received)|purchase orders?|pos? to receive|supplier performance|'
                r'vendor performance|(top|biggest|main) (suppliers?|vendors?))\b',
    'inventory': r'\b(stock(?! count)|inventory|reorder|re-order|warehouses?|on hand|in stock|valuation|slow.?moving|non.?moving|lots?|batch(es)?|abc)\b',
    'manufacturing': r'\b(production|produced|manufactur\w*|work in progress|wip|bills? of materials?|boms?|shortages?|work ?cent(er|re)s?|variances?|capacity|machine load|output|'
                     r'quality alerts?|allocation|reliability|mtbf|mttr|breakdowns?|planned (against|vs\.?|versus) (attendance|actual)|planning by role|shop floor)\b',
    'garage': r'\b(garage|workshop|job queue|job cards?|technicians?|service reminders?|insurance claims?|job profitability|labour operations?)\b',   # v1.101.0
    'jobcosting': r'\b(job cost\w*|job costing|jobs? (cost|budget|margin|profit)|by job|estimated? (against|vs\.?|versus) actual|work packages?|progress claims?|retention|'
                  r'cost by (type|category))\b',
    'pos': r'\b(pos|point of sale|till|cashiers?|z reports?|voids?|no-?sales?|gift cards?|store credit|loyalty)\b',
}


def erp_pick(q, suite='', active=None):
    """(report key, app) of an ERP question, or (None, app named but switched off) / (None, None). Inside an ERP app's panel its own words
    come first; elsewhere the first switched-on ERP app named by the question."""
    if active is None:
        try:
            from ZeoApps.services import is_active as active
        except Exception:   # noqa: BLE001
            active = lambda k: True   # noqa: E731
    order = ([suite] if suite in ERP_WORDS else []) + [a for a in ERP_ORDER if a != suite]
    off = None
    for app in order:
        if app != suite and not re.search(ERP_HINT[app], q):
            continue
        k = next((k for pat, k in ERP_WORDS[app] if re.search(pat, q)), None)
        if k is None:
            continue
        if not active(app):
            off = off or app
            continue
        return k, app
    return None, off


def staff_question(q):
    """v1.107.10 (QA 14): a question about employees by department / branch – "Sales", "Purchase" or "Inventory" is then a department
    name, not the app of that name."""
    return bool(re.search(r'\b(employees?|staff|head ?count|workers?|people)\b', q) and re.search(r'\b(departments?|branch(es)?|how many|count|list)\b', q)
                and not re.search(r'\b(invoices?|orders?|quotations?|bills?|stock|revenue|turnover|sold)\b', q))


def pick_report(q, suite):
    if re.search(r'\basset tickets?\b|\bspare parts?\b', q) and suite in ('', 'assets', 'hrms', 'hr'):   # v1.80.4 (#219) – not air tickets / inventory
        try:
            from ZeoApps.services import is_active
            if is_active('assets'):
                return 'ast-ticket' if re.search(r'tickets?', q) else 'ast-part'
        except Exception:   # noqa: BLE001
            pass
    # v1.107.10 (QA 14): "How many employees in the Sales department?" opened the Sales app's "Sales by month" – a department named
    # like an app (Sales, Purchase, Inventory …) is about employees when the question is about employees
    staff_q = staff_question(q)
    if not staff_q and (suite in ERP_WORDS or suite in ('', 'hrms', 'hr', 'settings', 'people', 'payroll')):   # v1.80.4 (#219)
        k, _app = erp_pick(q, suite)
        if k:
            return k
    if re.search(r'\btimesheets?\b', q) and not re.search(r'\b(approv|pending|waiting)\w*', q):   # v1.80.4 (#219) hours by project are the timesheets
        return 'timesheets'
    if suite in KIT_WORDS:
        k = next((k for pat, k in KIT_WORDS[suite] if re.search(pat, q)), None)
        if k:
            return k
    kit = next((k for pat, k in KIT_STRONG if re.search(pat, q)), None)
    if kit:
        return kit
    strong = next((k for pat, k in PJ_STRONG if re.search(pat, q)), None)
    if strong:
        return strong
    weak = next((k for pat, k in PJ_WEAK if re.search(pat, q)), None)
    if suite == 'projects' and weak:
        return weak
    hr = next((k for w, k in WORDS.items() if w in q), None)
    if hr is None and suite in ('', 'hrms', 'hr', 'settings') and 'people' in KIT_WORDS:
        # v1.38.1: People (benefits, surveys, recognition, signatures, 360°) is part of HRMS – its words count on HR pages too,
        # after the HR reports, so "leave" or "payroll" questions are never taken for a People report
        ppl = sorted([(pat, k) for pat, k in KIT_WORDS['people'] if k not in ('ppl-review-360', 'ppl-form-submission', 'ppl-development-plan')],
                     key=lambda x: 0 if x[1] == 'ppl-recognition' else 1)   # "recognitions by award" is about recognitions
        hr = next((k for pat, k in ppl if re.search(pat, q)), None)
        if hr is None:
            hr = next((k for pat, k in KIT_WORDS['people'] if re.search(pat, q) and re.search(r'360|form|development plan|pdp', q)), None)
    return hr or weak


def _wf_log(request, question, kind):
    try:
        from ZeoAI.models import AILog
        AILog.objects.create(kind='ask', by=getattr(request, 'user', None), summary=question[:300], data={'kind': kind, 'via': 'assistant'})
    except Exception:
        pass


def _settings_answer(request, q):
    """v1.38.0: figures of the Settings suite – workflow rules, runs, approvals waiting, users and apps of the company."""
    user = getattr(request, 'user', None)
    out, links = [], []
    try:
        from ZeoFlow.models import ApprovalStep, Workflow, WorkflowRun
        from django.db.models import Q as _Q
        from django.utils import timezone as _tz
        if re.search(r'approval', q):
            mine = ApprovalStep.objects.filter(status='pending').filter(_Q(approver=user) | _Q(delegate=user) | _Q(escalated_to=user)).count()
            allp = ApprovalStep.objects.filter(status='pending').values('request_id').distinct().count()
            late = ApprovalStep.objects.filter(status='pending', due_at__lt=_tz.now()).count()
            out.append(f'**{mine}** approval step(s) are waiting for you; **{allp}** request(s) are waiting in the company, **{late}** step(s) past their deadline.')
            links.append({'label': 'Automation › My approvals', 'url': '/main-sidebar/automation/approvals'})
        if re.search(r'workflow|automation|rule|run|scheduled|execution', q):
            act = Workflow.objects.filter(state='active').count()
            dr = Workflow.objects.filter(state='draft').count()
            since = _tz.now() - timedelta(days=30)
            runs = WorkflowRun.objects.filter(started_at__gte=since)
            out.append(f'**{act}** active workflow rule(s) (**{dr}** draft). Last 30 days: **{runs.count()}** run(s), **{runs.filter(status="failed").count()}** failed, '
                       f'**{runs.filter(status="running").count()}** running.')
            top = list(runs.values_list('workflow__name', flat=True))
            if top:
                from collections import Counter as _C
                out.append('Most active: ' + ', '.join(f'{n} ({c})' for n, c in _C(top).most_common(3)) + '.')
            links.append({'label': 'Automation › Execution log', 'url': '/main-sidebar/automation/runs'})
    except Exception:
        pass
    try:
        if re.search(r'user|compan|apps?\b|licen', q):
            from django.db import connection as _conn
            from UserManagement.models import CustomUser as _U
            n_users = _U.objects.filter(tenants__schema_name=_conn.schema_name, is_active=True).distinct().count()
            from ZeoApps import services as _S
            apps_ = [x['title'] for x in _S.all_states() if x['active']]
            out.append(f'**{n_users}** active user(s) in this company. Active apps: ' + ', '.join(apps_) + '.')
            links.append({'label': 'Settings › Apps', 'url': '/main-sidebar/settings/apps'})
    except Exception:
        pass
    if not out:
        return None
    return '\n\n'.join(out), links


def ask_basic(request, question, branch, suite='', lang=None):
    """Without an AI key: find the report by its words, the period and values named in the question; give the count and totals.
    v1.106.9 (Ask ZEO check): lang = the language of the answer (an Arabic question got the report answer in English)."""
    from .reports import REPORTS
    T = lambda s_, *a_: tr(s_, *a_, lang=lang)   # noqa: E731
    t = _zt_today()
    q = question.lower()
    if re.search(r'workflow|automation|approval flow|execution log|scheduled action|runs? failed|failed runs?', q) or \
            (suite == 'settings' and re.search(r'approval|rule|run|user|compan|apps?\b|licen', q)):   # v1.38.0 Settings suite: automation, approvals, users, apps
        got = _settings_answer(request, q)
        if got is not None:
            return got
    key = pick_report(q, suite)
    off_note = ''
    erp_key, erp_app = erp_pick(q, suite) if (not staff_question(q) and (suite in ERP_WORDS or suite in ('', 'hrms', 'hr', 'settings', 'people', 'payroll'))) else (None, None)
    if key is None or key != erp_key:
        erp_key = None
    if erp_key is None and erp_app:   # v1.80.4 (#219) an app that is on may still have the report ("bills due" in Property); a looser match of another app ("balance" → Leave balance) does not count
        try:
            from ZeoApps.services import is_active as _on
            got = next(((s_, k) for s_ in ('property', 'maintenance', 'assets', 'crm') if s_ != suite and _on(s_)
                        for pat, k in KIT_WORDS.get(s_, []) if re.search(pat, q)), None)
            key = got[1] if got else None
            if got:
                from ZeoApps.services import BY_KEY as _BY
                off_note = f"{_BY[erp_app][2]} is not switched on in this company – this is from {_BY[got[0]][2]}"
        except Exception:   # noqa: BLE001
            key = None
    if erp_key is None and erp_app and not key:   # v1.80.4 (#219) the question is about an app that is switched off
        from ZeoApps.services import BY_KEY
        return T('{0} is not switched on in this company, so I cannot answer that. An administrator switches it on in Settings › Apps.', T(BY_KEY[erp_app][2])), \
            [{'label': T('Settings › Apps'), 'url': '/main-sidebar/settings/apps'}]
    alias_note = off_note   # v1.80.4 (#219) the note goes first, as the alias note
    alias_where = []
    if key in ERP_ALIAS:   # v1.80.4 (#219) 'gl-bank' – the cash and bank accounts of Trial balance by account group
        key, alias_note = ERP_ALIAS[key]
        alias_where = [{'column': 'group', 'op': 'in', 'value': ['Cash', 'Bank']}]
    pj = bool(key and key.startswith(PJ))
    hrms_off = False
    if key and not pj:   # v1.22.0: reports of apps that are switched off (HRMS too) are not used
        from .reports import _apps_hidden
        if key in _apps_hidden():
            key = None
    try:
        from ZeoApps.services import is_active
        hrms_off = not is_active('hrms')
    except Exception:
        pass
    # v1.106.13 (QA 14): "show me the salary of Bilal" named another person and was answered with the asker's own summary
    try:
        from AskZeo.engine import _names_other
        _other = _names_other(q) and not re.search(r'\b(my|mine|myself)\b', q)
    except Exception:   # noqa: BLE001
        _other = False
    if not pj and not hrms_off and not _other and re.search(r'\b(my|i|me)\b', q) and re.search(r'leave|balance|payslip|salary|document|asset|loan', q):
        tools = Tools(request, branch)
        d = tools.my_summary()
        if d.get('error'):
            return d['error'], []
        bal = ', '.join(f"{b['name']} {b['balance']:g}" for b in d.get('leave_balances') or []) or 'none'
        ps = d.get('payslip')
        return (f"**Your leave balance:** {bal}.\n\n" + (f"**Last payslip:** {ps['period']} – net AED {float(ps['net']):,.0f}.\n\n" if ps else '')
                + f"Documents: {len(d.get('documents') or [])} · assets with you: {len(d.get('assets') or [])}."), tools.links
    if not pj and not hrms_off and not erp_key and suite in ('', 'hrms', 'hr'):   # v1.37.0 workforce analytics (forecasts, hot-spots, hiring needs, cost comparison)
        try:
            from ZeoAI import workforce as _wf
            if re.search(r'forecast|budget|turnover|attrition|absentee|hot.?spot|hiring need|hires|headcount|compare|workforce|manpower|recruitment need', q):
                got = _wf.answer(question, getattr(request, 'user', None))
                if got is not None:
                    _wf_log(request, question, got[2])
                    return got[0], [{'label': 'AI assistants › Workforce', 'url': '/hr-modules/zeo-ai/workforce'}]
        except ImportError:
            pass
    if not pj and hse_on() and (suite == 'hse' or not key):   # v1.21.0 HSE questions (incidents, permits, actions, audits…)
        from ZeoHSE import ask
        hp = next(((a, b) for pat, f in PERIODS if re.search(pat, q) for a, b in [f(t)]), (None, None))
        got = ask.basic(request, question, hp)
        if got is not None:
            return got
    if pj and key not in {r['key'] for r in pj_catalogue(request)}:
        return ('You do not have access to that part of Projects. Ask your administrator for the Projects rights, '
                'or ask about your own tickets, for example *Show my tickets*.'), []
    if key is None or (key not in REPORTS and not pj):
        if suite in ERP_HELP:   # v1.80.4 (#219)
            return ERP_HELP[suite], []
        if suite in KIT_SUITES:
            return ({'crm': 'I can answer questions about contacts, opportunities, the sales pipeline by stage, won and lost deals by agent and lead sources. '
                            'Try for example: *Pipeline by stage this month*.',
                     'property': 'I can answer questions about occupancy, the rent roll, leases and renewals, bills and cheques, receipts, aged receivables, '
                                 'reservations, sales and commissions. Try for example: *Occupancy by building*.',
                     'maintenance': 'I can answer questions about work orders, SLA by category, technician workload, preventive plans, inspections, '
                                    'assets and vendors. Try for example: *Open work orders by priority*.',
                     'assets': 'I can answer questions about the asset register, reservations, physical counts, depreciation runs, work orders, '
                               'tickets, spare parts and stock movements. Try for example: *Assets checked out by location* or *Tickets open this month*.',
                     'people': 'I can answer questions about benefit plans and enrolments, claims, signature requests, forms, surveys and engagement, '
                               'recognition and rewards, competencies, 360° reviews and development plans. Try for example: *Benefits cost by plan*.'}[suite]), []
        if suite == 'hse':
            return ('I can answer questions about incidents, near misses, permits to work, risk assessments, inspections, observations, '
                    'corrective actions, audits and the other HSE registers. Try for example: *How many open corrective actions are overdue?*'), []
        if suite == 'projects':
            return ('I can answer questions about support tickets, SLA breaches, AMC contracts and renewals, projects, milestones, tasks, work logs '
                    'and utilisation. Try for example: *Which tickets are open by priority?*'), []
        if hrms_off:
            return ('HRMS is not active in this company, so I cannot answer questions about employees, leave or payroll. '
                    'Open one of your apps and ask about its records.'), []
        return T('I can answer questions about employees, leave, attendance, payroll, loans, documents, assets, requests, exits, appraisals, '
                 'recruitment, training, timesheets and – in the Projects app – support tickets, AMC contracts and projects. '
                 'Try for example: *How many leave requests are pending?*'), []
    tools = Tools(request, branch)
    period = next(((a, b) for pat, f in PERIODS if re.search(pat, q) for a, b in [f(t)]), (None, None))
    if key == 'gl-pl-compare' and re.search(r'\b(against|compared( to| with)?|vs\.?|versus) (the )?(last|previous) year\b', q) and \
            not re.search(r'\bthis year\b', q) and len(re.findall(r'\blast year\b', q)) < 2:
        period = (None, None)   # v1.106.9 (Ask ZEO check): "… against last year" compares THIS year – it was read as the period 2025 (against 2024)
    if period == (None, None):   # v1.72.0 fix: a named month ("February 2027", "Feb 2027", "02/2027") was ignored – the current month was used
        period = named_month(q, t)
    if period == (None, None) and key in AS_AT:   # v1.106.9 (Ask ZEO check): a balance with no period named is TODAY's – "bank balance",
        period = (t.replace(day=1), t)            # "unpaid invoices", "balance sheet" answered with the end of last month
    probe = tools.run_report(key, date_from=period[0], date_to=period[1], limit=0)
    if probe.get('error'):
        if 'may not' in probe['error']:
            return T('You do not have access to that report. You can ask about your own data, for example *What is my leave balance?*'), []
        return probe['error'], []
    # values named in the question (status, department, leave type, employee …)
    d = tools.fetch(key, period[0], period[1])
    where = []
    for col in [c['key'] for c in d['columns'] if c['type'] == 'text' and c['key'] not in ('subject', 'open', 'sla_breached', 'description')]:
        vals = {str(r.get(col)).strip() for r in d['rows'] if r.get(col) not in (None, '')}
        if len(vals) > 400:
            continue
        hits = [v for v in vals if len(v) > 2 and (re.search(r'(?<![\w])' + re.escape(v.lower().split(' (')[0]) + r'(?![\w])', q)
                                                   # v1.73.0: or the code in brackets – "Grace Mendoza (DPT-005)" is found by "dpt-005"
                                                   or any(len(x) > 3 and re.search(r'(?<![\w-])' + re.escape(x) + r'(?![\w-])', q)
                                                          for x in re.findall(r'\(([^()]+)\)', v.lower())))]
        if not hits and col in ('branch', 'branch_name', 'location', 'work_location'):
            # v1.107.10 (QA 14): "employees in Dubai" / "فرع دبي" did not find the branch "Dubai Branch" – the whole name was needed.
            # A branch is also found by its own word (the name without branch / office / showroom …), when only one branch has it.
            GEN = r'\b(branch|office|showroom|store|shop|warehouse|site|plant|factory|main|the|of|llc|l\.l\.c)\b'
            core = {v: re.sub(r'\s+', ' ', re.sub(GEN, ' ', v.lower().split(' (')[0])).strip() for v in vals}
            hits = [v for v, k in core.items() if len(k) > 2 and re.search(r'(?<![\w])' + re.escape(k) + r'(?![\w])', q)]
            if len(hits) > 1:
                hits = []
        if hits:
            where.append({'column': col, 'op': 'in', 'value': sorted(hits, key=len, reverse=True)[:5]})
    if alias_where:   # v1.80.4 (#219) the rows the alias stands for (cash and bank accounts)
        where = [w for w in where if w['column'] not in {a['column'] for a in alias_where}] + alias_where
    if re.search(r'pending|waiting', q) and not any(w['column'] == 'status' for w in where) and 'status' in {c['key'] for c in d['columns']}:
        where.append({'column': 'status', 'op': 'eq', 'value': 'Pending'})
    if re.search(r'expired', q) and key == 'documents':
        where = [w for w in where if w['column'] != 'status'] + [{'column': 'status', 'op': 'eq', 'value': 'Expired'}]
    elif re.search(r'expir', q) and key == 'documents':
        where = [w for w in where if w['column'] != 'status'] + [{'column': 'status', 'op': 'in', 'value': ['Expiring in 30 days', 'Expiring in 90 days']}]
    if key == PJ + 'tickets':
        if re.search(r'\bopen\b|pending|unresolved|not (yet )?(resolved|closed)', q):
            where.append({'column': 'open', 'op': 'eq', 'value': 'Yes'})
        from ZeoProjects import access as PA
        if re.search(r'\b(my|me|i)\b', q) and PA.can(request, 'ticket_all'):   # others only see their own tickets anyway
            from AccessControl.access import ctx
            e = ctx(request).emp
            if e is not None:
                where.append({'column': 'assigned_to', 'op': 'eq', 'value': ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x)})
    labels0 = {c['key']: c['label'].lower() for c in d['columns']}
    gb = [k for k, l in labels0.items() if re.search(r'\b(by|per)\s+(' + re.escape(l.split(' (')[0]) + '|' + re.escape(k.replace('_', ' ')) + r')\b', q)]
    tools.links = []   # only the answer's own link
    res = tools.run_report(key, date_from=period[0], date_to=period[1], where=where, group_by=gb or None, limit=0 if gb else 10)
    labels_all = {c['key']: c['label'] for c in res['columns']}
    labels_all = {k: T(v) for k, v in labels_all.items()}   # v1.106.9 the report's words in the reader's language
    head = f"**{T(res['report'])}**" + (' (' + T('{0} to {1}', res['period']['from'], res['period']['to']) + ')' if isinstance(res['period'], dict) else '') + \
           (' – ' + ', '.join(f"{labels_all.get(w['column'], w['column'])} = {' / '.join(T(str(x)) for x in w['value']) if isinstance(w['value'], list) else T(str(w['value']))}" for w in where) if where else '')
    labels = {c['key']: T(c['label']) for c in res['columns']}
    parts = [head + ': ' + (T('**{0}** row.', res['rows_matching']) if res['rows_matching'] == 1 else T('**{0}** rows.', res['rows_matching']))]
    if alias_note:   # v1.80.4 (#219) which report the figure comes from
        parts.insert(0, f'_{T(alias_note)}._')
    if res.get('totals'):
        parts.append(' · '.join(f"{labels[k]}: **{v:,.2f}**".replace('.00**', '**') for k, v in res['totals'].items()))
    if res.get('groups'):
        named = [k for k in (res.get('totals') or {}) if re.search(r'\b' + re.escape(labels[k].split(' (')[0].lower()) + r'\b', q)]
        sums = (named or list(res.get('totals') or {}))[:3]
        t = ['| ' + ' | '.join([labels[g] for g in gb] + [T('Rows')] + [labels[s] for s in sums]) + ' |', '|' + '---|' * (len(gb) + 1 + len(sums))]
        for g in res['groups'][:15]:
            t.append('| ' + ' | '.join([str(g.get(x, '')) for x in gb] + [str(g['count'])] + [f"{g.get(s, 0):,.2f}".replace('.00', '') for s in sums]) + ' |')
        parts.append('\n'.join(t))
    elif res['rows']:
        org = {'branch', 'department', 'designation', 'category'}
        cols = [c['key'] for c in res['columns'] if c['key'] not in org][:6]
        t = ['| ' + ' | '.join(labels[c] for c in cols) + ' |', '|' + '---|' * len(cols)]
        for r in res['rows']:
            cells = [(f"{r[c]:,.2f}".replace('.00', '') if isinstance(r.get(c), float) else str(r.get(c, '') if r.get(c) is not None else '')).replace('|', '/') for c in cols]
            if r.get('open'):
                cells[0] = f"[{cells[0]}]({r['open']})"
            t.append('| ' + ' | '.join(cells) + ' |')
        parts.append('\n'.join(t))
        if res.get('rows_not_shown'):
            parts.append(T('…and {0} more – [open the report]({1}).', res['rows_not_shown'], res['report_link']))
    return '\n\n'.join(parts), tools.links


# ------------------------------------------------------------------ API
def _throttled(user):
    k = f'zeo-ask:{user.pk}'
    hits = [h for h in (cache.get(k) or []) if h > time.time() - RATE[1]]
    if len(hits) >= RATE[0]:
        return True
    cache.set(k, hits + [time.time()], RATE[1])
    return False


PJ_SUGGEST = [('pj:tickets', 'Which tickets are open, by priority?'), ('pj:sla-breaches', 'Which tickets breached the SLA this month?'),
              ('pj:amc-expiring', 'AMC contracts expiring in the next 90 days'), ('pj:milestones-overdue', 'Which milestones are overdue?'),
              ('pj:tasks-by-employee', 'Pending tasks by employee'), ('pj:worklogs-pending', 'Work logs waiting for approval')]


KIT_SUGGEST = {
    'crm': [('crm-pipeline', 'Sales pipeline by stage'), ('crm-agents', 'Won and lost deals by agent this month'),
            ('crm-sources', 'Which lead sources bring the most deals?'), ('crm-opportunity', 'Open opportunities by stage')],
    'property': [('prop-occupancy', 'Occupancy by building'), ('prop-rent-roll', 'Rent roll this month'), ('prop-aged', 'Aged receivables by tenant'),
                 ('prop-lease', 'Leases expiring in the next 90 days'), ('prop-bill', 'Bills due this month')],
    'maintenance': [('mnt-work-order', 'Open work orders by priority'), ('mnt-sla', 'Work orders by category and SLA this month'),
                    ('mnt-technicians', 'Technician workload'), ('mnt-plan', 'Preventive plans due this month')],
    'assets': [('ast-asset', 'Assets by status and location'), ('ast-ticket', 'Tickets open this month'), ('ast-work-order', 'Work orders due this week'),
               ('ast-depreciation', 'Depreciation runs this year'), ('ast-part', 'Spare parts below minimum stock')],
    'people': [('ppl-benefits-cost', 'Benefits cost by plan'), ('ppl-engagement', 'Survey engagement this year'), ('ppl-recognition-leaders', 'Who was recognised most this quarter?'),
               ('ppl-sign-request', 'Signature requests pending'), ('ppl-development-plan', 'Development plans in progress')],
}


def suggestions(request, suite=''):
    from AccessControl.access import ctx
    from .reports import REPORTS, _allowed
    c = ctx(request)
    if suite == 'projects':
        pjk = {r['key'] for r in pj_catalogue(request)}
        return [t for k, t in PJ_SUGGEST if k in pjk][:6]
    if suite == 'hse':   # v1.21.0
        if not hse_on():
            return []
        from ZeoHSE import ask
        return ask.suggestions(request)[:6]
    if suite in KIT_SUITES:   # v1.22.0
        from .reports import _apps_hidden
        hidden = _apps_hidden()
        can = {k for k, v in REPORTS.items() if _allowed(c, v[5]) and k not in hidden}
        return [t for k, t in KIT_SUGGEST.get(suite, []) if k in can][:6]
    if suite == 'settings':   # v1.38.0
        return ['How many approvals are waiting for me?', 'Which workflow rules are active and how many runs failed?', 'How many users and active apps?',
                'Headcount by branch and department']
    from .reports import _apps_hidden
    hidden = _apps_hidden()   # v1.22.0: nothing from a switched-off HRMS
    can = {k for k, v in REPORTS.items() if _allowed(c, v[5]) and k not in hidden}
    s = []
    for key, text in [('documents', 'Whose documents expire in the next 30 days?'), ('leave', 'How many leave requests are pending?'),
                      ('payroll-register', 'Total net pay by department for last month'), ('headcount', 'Headcount by branch and department'),
                      ('attendance-summary', 'Who was absent most this month?'), ('loans', 'Which loans are still outstanding?'),
                      ('gratuity', 'Total gratuity accrued by department'), ('probation', 'Whose probation ends this month?'),
                      ('ppl-benefits-cost', 'Benefits cost by plan'), ('ppl-engagement', 'Survey response rate')]:   # v1.38.1: People inside HRMS
        if key in can:
            s.append(text)
    if c.emp is not None and 'leave-balance' not in hidden:
        s.append('What is my leave balance?')
    return s[:6]


class AssistantView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        suite = str(request.query_params.get('suite') or '')[:20]
        return Response({'enabled': enabled(), 'mode': 'ai' if ai_ready() else 'basic', 'external': ai_ready(), 'suggestions': suggestions(request, suite) if enabled() else []})

    def post(self, request):
        if not enabled():
            return Response({'detail': 'Ask ZEO is switched off on this server.'}, status=status.HTTP_403_FORBIDDEN)
        msgs = [m for m in (request.data.get('messages') or []) if isinstance(m, dict) and m.get('role') in ('user', 'assistant') and str(m.get('content') or '').strip()]
        msgs = [{'role': m['role'], 'content': str(m['content'])[:4000]} for m in msgs][-12:]
        while msgs and msgs[0]['role'] != 'user':
            msgs.pop(0)
        if not msgs or msgs[-1]['role'] != 'user':
            return Response({'detail': 'Ask a question.'}, status=status.HTTP_400_BAD_REQUEST)
        if _throttled(request.user):
            return Response({'detail': 'You have asked many questions in a short time. Wait a few minutes.'}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        branch = ','.join(re.findall(r'\d+', str(request.data.get('branch') or '')))
        suite = str(request.data.get('suite') or '')[:20]   # v1.20.1: the app the user is in (hrms / projects / settings)
        started = time.time()
        mode = 'ai' if ai_ready() else 'basic'
        fallback = ''
        try:
            if mode == 'ai':
                try:
                    answer, links = ask_ai(request, msgs, branch, suite)
                except RuntimeError as exc:   # v1.16.0: external AI failed / limit reached → answer in the built-in mode
                    fallback, mode = str(exc), 'basic'
                    answer, links = ask_basic(request, msgs[-1]['content'], branch, suite)
                    answer = f"_{tr('The external AI could not be used ({0}). This answer comes from the built-in mode.', fallback)}_\n\n" + answer
            else:
                answer, links = ask_basic(request, msgs[-1]['content'], branch, suite)
        except RuntimeError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        # v1.16.0: the question is not logged when it went to an external AI's log already – only its length
        log.info('ask-zeo-ai user=%s mode=%s secs=%.1f chars=%d', request.user.pk, mode, time.time() - started, len(msgs[-1]['content']))
        return Response({'answer': answer, 'links': links[:8], 'mode': mode, **({'fallback': fallback} if fallback else {})})
