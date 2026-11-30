"""v1.27.0 – group dashboard, group reports, one approval inbox, one notification feed.

Every figure is read company by company (`schema_context`), with the rights of a company administrator for the
summaries and reports (see scope.acting_user) and with the person's own rights for the approval inbox. Own-database
companies work the same way: the connection follows the company (ZeoCloud router).
"""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import datetime as dt
import logging
from decimal import Decimal

from django.core.cache import cache
from django.db.models import Q, Sum
from django.utils import timezone
from django_tenants.utils import schema_context

log = logging.getLogger(__name__)
SUMMARY_TTL = 15 * 60

GROUP_REPORTS = [
    # key, title (the company reports of the same key run in each company and are put together)
    ('headcount', 'Headcount'),
    ('joiners-leavers', 'Joiners and leavers'),
    ('payroll-register', 'Payroll register'),
    ('payroll-cost', 'Payroll cost'),
    ('leave-balance', 'Leave balances'),
    ('leave-liability', 'Leave liability'),
    ('gratuity', 'Gratuity provision'),
    ('documents', 'Document expiry'),
    ('requests-pending', 'Requests waiting for approval'),
]


def drf_request(user, params=None, lang=None):
    """A request object for the company views and reports (they read user, query_params, headers)."""
    from django.test import RequestFactory
    from rest_framework.request import Request
    headers = {'HTTP_X_LANGUAGE': lang} if lang else {}
    r = Request(RequestFactory().get('/dashboard/api/group/', data=params or {}, **headers))
    r.user = user
    r._zeo_ctx = None
    return r


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ------------------------------------------------------------------ dashboard
def company_summary(comp, user, fresh=False, f=None):
    from .filters import Filters
    f = f or Filters()   # v1.106.2 period, branches, departments, expiry and overdue days
    key = f'zeo:group:sum:{comp.schema_name}:{f.key()}'
    if not fresh:
        hit = cache.get(key)
        if hit:
            return dict(hit, cached=True)
    today = f.today
    m_from, m_to, at = f.d0, f.d1, f.as_at
    out = {'company_id': comp.id, 'company': comp.name, 'schema_name': comp.schema_name, 'error': '',
           'employees': 0, 'joiners': 0, 'leavers': 0, 'on_leave': 0, 'payroll_month': '', 'payroll_gross': 0.0,
           'payroll_net': 0.0, 'payslips': 0, 'documents_30': 0, 'approvals': 0, 'at': timezone.now().isoformat(),
           # v1.106.1 alerts of the ERP apps
           'erp_approvals': 0, 'overdue_receivables': 0.0, 'overdue_receivables_n': 0, 'overdue_payables': 0.0, 'overdue_payables_n': 0, 'low_stock': 0,
           'branches': [], 'departments': []}   # v1.106.2 the names, for the filters
    try:
        with schema_context(comp.schema_name):
            from django.apps import apps
            E = apps.get_model('EmpManagement', 'emp_master')
            try:
                out['branches'] = sorted({b for b in apps.get_model('OrganisationManager', 'brnch_mstr').objects.values_list('branch_name', flat=True) if b})
                out['departments'] = sorted({d for d in apps.get_model('OrganisationManager', 'dept_master').objects.values_list('dept_name', flat=True) if d})
            except Exception:   # noqa: BLE001 – names for the filter only
                log.info('group filter names of %s', comp.schema_name)
            act = f.employees(E.objects.filter(is_active=True))
            out['employees'] = act.count()
            out['joiners'] = f.employees(E.objects.filter(emp_joined_date__gte=m_from, emp_joined_date__lte=m_to)).count()
            R = apps.get_model('EmpManagement', 'EmployeeResignation')
            out['leavers'] = f.employees(R.objects.exclude(status__iexact='rejected').filter(
                Q(last_working_date__gte=m_from, last_working_date__lte=m_to) |
                Q(last_working_date__isnull=True, resigned_on__gte=m_from, resigned_on__lte=m_to)), 'employee__').count()
            L = apps.get_model('calendars', 'employee_leave_request')
            out['on_leave'] = f.employees(L.objects.filter(status__iexact='approved', start_date__lte=at, end_date__gte=at,
                                                           employee__is_active=True), 'employee__').values('employee').distinct().count()
            Run = apps.get_model('PayrollManagement', 'PayrollRun')
            Slip = apps.get_model('PayrollManagement', 'Payslip')
            # the last payroll up to the end of the period
            run = (Run.objects.filter(payslips__isnull=False).filter(Q(year__lt=m_to.year) | Q(year=m_to.year, month__lte=m_to.month))
                   .order_by('-year', '-month').distinct().first())
            if run is not None:
                same = Run.objects.filter(year=run.year, month=run.month)
                slips = f.employees(Slip.objects.filter(payroll_run__in=same), 'employee__')
                agg = slips.aggregate(g=Sum('gross_salary'), n=Sum('net_salary'))
                out['payroll_month'] = f'{run.year}-{int(run.month):02d}'
                out['payroll_gross'] = _num(agg['g'])
                out['payroll_net'] = _num(agg['n'])
                out['payslips'] = slips.count()
            req = drf_request(user, {'from': today.isoformat(), 'to': (today + dt.timedelta(days=f.expiry_days)).isoformat()})
            out['documents_30'] = len(f.expiring(f.rows(_report_rows(req, 'documents'))))    # key kept: expiring within the chosen days
            out['approvals'] = len(f.rows(_report_rows(drf_request(user), 'requests-pending')))
        try:   # v1.106.1 ERP alerts: documents waiting for approval, overdue invoices and bills, items below their minimum
            from .alerts import company_alerts
            out.update(company_alerts(comp, f))
        except Exception:   # noqa: BLE001
            log.exception('group alerts of %s', comp.schema_name)
    except Exception as e:
        log.exception('group summary of %s', comp.schema_name)
        out['error'] = str(e)[:200]
    cache.set(key, out, SUMMARY_TTL)
    return out


def _report_rows(req, key):
    try:
        from DashboardManagement.reports import REPORTS, Run
        spec = REPORTS.get(key)
        if not spec:
            return []
        res = spec[3](Run(req, {'period': spec[4]}))
        return list(res[1] or [])
    except Exception:
        log.exception('group report rows %s', key)
        return []


def _report_count(req, key):
    return len(_report_rows(req, key))


def _one(args):
    from django.db import close_old_connections
    comp, user, fresh, f = args
    try:
        return company_summary(comp, user, fresh, f)
    finally:
        close_old_connections()     # each worker thread has its own connection


def dashboard(group, user, fresh=False, f=None):
    from .filters import Filters
    f = f or Filters()
    all_comps = group['companies']
    comps = f.pick(group)['companies']
    if len(comps) > 2:     # four companies at a time (each in its own connection / database)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as ex:
            rows = list(ex.map(_one, [(c, user, fresh, f) for c in comps]))
    else:
        rows = [company_summary(c, user, fresh, f) for c in comps]
    keys = ['employees', 'joiners', 'leavers', 'on_leave', 'payroll_gross', 'payroll_net', 'payslips', 'documents_30', 'approvals',
            'erp_approvals', 'overdue_receivables_n', 'overdue_payables_n', 'low_stock']   # v1.106.1 (amounts stay per company: their own currency)
    total = {k: sum(_num(r.get(k)) for r in rows) for k in keys}
    # v1.53.0: the payroll of companies in other currencies is converted to the group's reporting currency
    out_cur, missing = 'AED', []
    try:
        from . import consolidation as C
        out_cur = f.currency or C.reporting_currency(group['key'])
        rates = C.Rates(group['key'])
        by_schema = {c.schema_name: c for c in comps}
        g_rc = n_rc = 0.0
        for r in rows:
            comp = by_schema.get(r.get('schema_name'))
            r['currency'] = C.company_currency(comp) if comp else out_cur
            m = C.parse_month(r.get('payroll_month'))
            if m is None:
                r['payroll_gross_rc'] = r['payroll_net_rc'] = 0.0
                continue
            rate, how = rates.find(r['currency'], out_cur, m)
            if rate is None:
                missing.append(r['company'])
                r['payroll_gross_rc'] = r['payroll_net_rc'] = None
                continue
            r['payroll_gross_rc'] = round(_num(r.get('payroll_gross')) * float(rate), 2)
            r['payroll_net_rc'] = round(_num(r.get('payroll_net')) * float(rate), 2)
            g_rc += r['payroll_gross_rc']
            n_rc += r['payroll_net_rc']
        total['payroll_gross'], total['payroll_net'] = round(g_rc, 2), round(n_rc, 2)
    except Exception:
        log.exception('group dashboard currency')
    options = {'companies': [{'schema_name': c.schema_name, 'name': c.name} for c in all_comps],
               'branches': sorted({b for r in rows for b in r.pop('branches', []) or []}),
               'departments': sorted({d for r in rows for d in r.pop('departments', []) or []})}
    return {'companies': rows, 'total': total, 'today': _zt_today().isoformat(), 'currency': out_cur, 'currency_missing': missing,
            'filters': f.as_json(), 'options': options}


# ------------------------------------------------------------------ reports
def report_list():
    from DashboardManagement.reports import REPORTS
    return [{'key': k, 'title': REPORTS[k][0] if k in REPORTS else t, 'period': REPORTS[k][4] if k in REPORTS else None}
            for k, t in GROUP_REPORTS if k in REPORTS]


def run_report(group, user, key, params, lang=None):
    """The company report `key` in every company of the group, one table with a Company column first."""
    from DashboardManagement.reports import REPORTS, ReportView
    if key not in dict(GROUP_REPORTS) or key not in REPORTS:
        raise ValueError('Unknown group report.')
    cols, rows, totals, notes, errors, per_company = None, [], {}, [], [], []
    title = REPORTS[key][0]
    for comp in group['companies']:
        try:
            with schema_context(comp.schema_name):
                req = drf_request(user, {k: v for k, v in (params or {}).items() if k in ('from', 'to', 'as_of')}, lang)
                r = ReportView().get(req, key)
                if r.status_code != 200:
                    errors.append({'company': comp.name, 'error': str((r.data or {}).get('detail') or r.status_code)})
                    continue
                d = r.data
        except Exception as e:
            log.exception('group report %s in %s', key, comp.schema_name)
            errors.append({'company': comp.name, 'error': str(e)[:200]})
            continue
        title = d.get('title') or title
        if cols is None:
            cols = [{'key': '_company', 'label': 'Company', 'type': 'text'}] + list(d.get('columns') or [])
        for row in d.get('rows') or []:
            rows.append(dict(row, _company=comp.name, _schema=comp.schema_name))
        for k, v in (d.get('totals') or {}).items():
            totals[k] = _num(totals.get(k)) + _num(v)
        per_company.append({'company': comp.name, 'count': d.get('count', len(d.get('rows') or [])), 'totals': d.get('totals') or {}})
        for n in d.get('notes') or []:
            if n not in notes:
                notes.append(n)
    return {'key': key, 'title': title, 'columns': cols or [{'key': '_company', 'label': 'Company', 'type': 'text'}],
            'rows': rows, 'totals': totals, 'count': len(rows), 'per_company': per_company, 'notes': notes, 'errors': errors,
            'from': (params or {}).get('from'), 'to': (params or {}).get('to')}


def report_xlsx(data):
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = (data.get('title') or 'Report')[:31]
    cols = data['columns']
    ws.append([c.get('label') or c['key'] for c in cols])
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in data['rows']:
        ws.append([_cell(r.get(c['key'])) for c in cols])
    if data.get('totals'):
        ws.append([('Total' if i == 0 else (data['totals'].get(c['key']) if c['key'] in data['totals'] else None)) for i, c in enumerate(cols)])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(40, max(10, max(len(str(c.value or '')) for c in col) + 2))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cell(v):
    if isinstance(v, (dict, list)):
        return str(v)
    if isinstance(v, Decimal):
        return float(v)
    return v


def _sysadmin_in(user, schema):
    """v1.67.8 (fixes) item 11: a system administrator not switched off in this company."""
    try:
        from ZeoCloud.companyadmin import sysadmin_in
        return sysadmin_in(user, schema)
    except Exception:   # noqa: BLE001
        return bool(getattr(user, 'is_superuser', False))


# ------------------------------------------------------------------ approval inbox and notifications
def inbox(group, user):
    """The person's own approvals in every company of the group they work in (their own rights in each)."""
    from DashboardManagement.services import pending_approvals
    items, errors = [], []
    mine = set(user.tenants.values_list('schema_name', flat=True))
    for comp in group['companies']:
        if comp.schema_name not in mine and not _sysadmin_in(user, comp.schema_name):   # v1.67.8 (fixes) item 11
            continue
        try:
            with schema_context(comp.schema_name):
                req = drf_request(user)
                for i in pending_approvals(user, req):
                    d = {k: (v.isoformat() if hasattr(v, 'isoformat') else v) for k, v in i.items()}
                    d.update(company=comp.name, schema_name=comp.schema_name, company_id=comp.id)
                    items.append(d)
                from .alerts import erp_waiting   # v1.106.1 purchase and sales orders, journal entries, write-offs, credit approvals
                for i in erp_waiting(user, req):
                    d = {k: (v.isoformat() if hasattr(v, 'isoformat') else v) for k, v in i.items()}
                    d.update(company=comp.name, schema_name=comp.schema_name, company_id=comp.id)
                    items.append(d)
        except Exception as e:
            log.exception('group inbox %s', comp.schema_name)
            errors.append({'company': comp.name, 'error': str(e)[:200]})
    items.sort(key=lambda x: (x.get('date') or '9999'))
    return {'items': items, 'count': len(items), 'errors': errors}


def feed(group, user, limit=60):
    from UserManagement.models import UserNotificationInbox as N
    names = {c.schema_name: c.name for c in group['companies']}
    qs = N.objects.filter(user=user, schema_name__in=list(names)).order_by('-created_at')
    rows = [{'id': n.id, 'title': n.title, 'message': n.message, 'type': n.notification_type, 'company': names.get(n.schema_name, n.schema_name),
             'schema_name': n.schema_name, 'branch': n.branch_name, 'is_read': n.is_read, 'created_at': n.created_at.isoformat()}
            for n in qs[:limit]]
    return {'items': rows, 'unread': qs.filter(is_read=False).count()}


def feed_read(group, user, ids=None):
    from UserManagement.models import UserNotificationInbox as N
    qs = N.objects.filter(user=user, schema_name__in=[c.schema_name for c in group['companies']], is_read=False)
    if ids:
        qs = qs.filter(pk__in=[int(i) for i in ids if str(i).isdigit()])
    return qs.update(is_read=True)
