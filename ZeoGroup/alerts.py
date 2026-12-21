"""v1.106.1 – the group dashboard's alerts, the ERP approvals in the group inbox, and drill-down on every figure of the Group view.

* ERP approvals: purchase orders at the user's level, sales orders waiting for the sales manager, journal entries and write-offs waiting
  for the accounting manager, credit approvals – each by the company's own rights of the user (the same checks as the app's buttons).
* Alerts per company: ERP documents waiting for approval, customer invoices overdue, supplier bills overdue, items below their minimum.
* Drill: the rows behind a figure (one company or all), each with the screen that opens it in its company.
"""
import datetime as dt
import logging
from decimal import Decimal

from django.db.models import Sum
from django_tenants.utils import schema_context

from zeo.tz import today as _today

log = logging.getLogger(__name__)
D0 = Decimal(0)


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _on(key):
    try:
        from ZeoApps.services import is_active
        if not is_active(key):
            return False
    except Exception:   # noqa: BLE001
        return False
    # v1.106.16 (QA 8/16 on 1.106.15): an app not in the licence / plan – its orders were listed in the Inbox (number, supplier, total)
    from ZeoLicence.middleware import app_closed
    return not app_closed(key)


def _req(user):
    from .services import drf_request
    return drf_request(user)


K = '/main-sidebar/'


# ================================================================== ERP approvals waiting for this user (one company)
def erp_waiting(user, req=None):
    """rows in the shape of DashboardManagement pending_approvals (module, module_label, document_number, summary, date) + route"""
    req = req or _req(user)
    out = []
    if _on('purchase'):
        try:
            from ZeoPurchase import services as PS, app as PA
            from ZeoPurchase.models import Order
            roles = set()
            if PA.app.any(req, *PA.MGR):
                roles.add('pur_manager')
            if PA.finance(req):
                roles.add('finance')
            for o in Order.objects.filter(status='approval').select_related('supplier'):
                done = {a['level'] for a in o.approvals or [] if a.get('version', 1) == o.version}
                left = [x for x in PS.levels_needed(o) if x not in done]
                if left and left[0] != 'group' and PS.may_approve(left[0], user, roles):
                    out.append({'module': 'erp_po', 'module_label': 'Purchase order', 'document_number': o.number, 'date': o.date,
                                'summary': f'{o.supplier} · {o.total:,.2f} {o.currency or ""} – {PS.level_label(left[0])}', 'route': f'{K}zeo-purchase/r/order/{o.pk}',
                                'amount': _num(o.total)})
        except Exception:   # noqa: BLE001
            log.exception('erp waiting – purchase')
    if _on('sales'):
        try:
            from ZeoSales import app as SA
            from ZeoSales.models import Order as SO, CreditRequest
            if SA.app.any(req, *SA.MGR):
                for o in SO.objects.filter(status__in=('approval',)).select_related('partner'):
                    out.append({'module': 'erp_so', 'module_label': 'Sales order', 'document_number': o.number or o.quote_number, 'date': o.date,
                                'summary': f'{o.partner} · {o.total:,.2f} {o.currency or ""} – {o.hold_reason}'[:250], 'route': f'{K}zeo-sales/r/order/{o.pk}',
                                'amount': _num(o.total)})
                for cr in CreditRequest.objects.filter(status='pending'):
                    out.append({'module': 'erp_credit', 'module_label': 'Credit approval', 'document_number': getattr(cr, 'number', '') or str(cr.pk),
                                'date': cr.created_at.date(),
                                'summary': ' · '.join(x for x in [str(cr.partner), cr.get_kind_display(),
                                                                  f'over the limit by {cr.over_amount:,.2f}' if cr.over_amount else '',
                                                                  f'oldest invoice {cr.overdue_days} days overdue' if cr.overdue_days else '',
                                                                  (cr.problems or cr.reason or '').strip()] if x)[:250], 'route': f'{K}zeo-sales/r/credit/{cr.pk}',
                                'amount': _num(cr.over_amount)})
        except Exception:   # noqa: BLE001
            log.exception('erp waiting – sales')
    if _on('accounting'):
        try:
            from ZeoLedger import app as LA
            from ZeoLedger.models import Entry, WriteOff
            if LA.app.any(req, *LA.MGR):
                for e in Entry.objects.filter(status='draft', approval='pending'):
                    out.append({'module': 'erp_je', 'module_label': 'Journal entry', 'document_number': e.number, 'date': e.date,
                                'summary': e.narration[:250], 'route': f'{K}zeo-ledger/r/entry/{e.pk}', 'amount': None})
                for w in WriteOff.objects.filter(status='approval').select_related('doc'):
                    out.append({'module': 'erp_wo', 'module_label': 'Write-off', 'document_number': w.number, 'date': w.date,
                                'summary': f'{w.doc.number} · {w.amount:,.2f} – {w.reason}'[:250], 'route': f'{K}zeo-ledger/r/writeoff/{w.pk}', 'amount': _num(w.amount)})
        except Exception:   # noqa: BLE001
            log.exception('erp waiting – accounting')
    return out


# ================================================================== alerts of one company (whatever the user's role: the group's figures)
def _f(f):
    from .filters import Filters
    return f or Filters()


def company_alerts(comp, f=None):
    f = _f(f)
    today = f.today
    a = {'erp_approvals': 0, 'overdue_receivables': 0.0, 'overdue_receivables_n': 0, 'overdue_payables': 0.0, 'overdue_payables_n': 0, 'low_stock': 0}
    with schema_context(comp.schema_name):
        if _on('purchase'):
            from ZeoPurchase.models import Order
            a['erp_approvals'] += Order.objects.filter(status='approval').count()
        if _on('sales'):
            from ZeoSales.models import Order as SO
            a['erp_approvals'] += SO.objects.filter(status='approval').count()
        if _on('accounting'):
            from ZeoLedger.models import Document, Entry, WriteOff
            a['erp_approvals'] += Entry.objects.filter(status='draft', approval='pending').count() + WriteOff.objects.filter(status='approval').count()
            for kind, key in (('invoice', 'overdue_receivables'), ('bill', 'overdue_payables')):
                q = Document.objects.filter(kind=kind, status__in=('posted', 'part_paid'), due_date__lt=f.overdue_before, balance__gt=0)
                agg = q.aggregate(s=Sum('balance'))
                a[key], a[key + '_n'] = _num(agg['s']), q.count()
        if _on('inventory'):
            a['low_stock'] = len(_low_stock(limit=500))
    return a


def _low_stock(limit=300):
    from ZeoMasters.models import Product
    from ZeoInventory.models import StockMove
    rows = []
    items = Product.objects.filter(is_active=True, track_stock=True, min_qty__gt=0).only('code', 'name', 'min_qty', 'reorder_qty')[:2000]
    have = {r['product_id']: r['q'] for r in StockMove.objects.filter(product__in=items).values('product_id').annotate(q=Sum('qty'))}
    for p in items:
        q = Decimal(have.get(p.pk) or 0)
        if q < Decimal(p.min_qty or 0):
            rows.append({'code': p.code, 'name': p.name, 'on_hand': _num(q), 'min_qty': _num(p.min_qty), 'reorder_qty': _num(p.reorder_qty),
                         'route': f'{K}zeo-masters/r/item/{p.pk}'})
            if len(rows) >= limit:
                break
    return rows


# ================================================================== drill-down
DRILLS = {
    # group dashboard (HR)
    'employees': 'Employees', 'joiners': 'Joined this month', 'leavers': 'Left this month', 'on_leave': 'On leave today',
    'payroll_gross': 'Last payroll – payslips', 'documents_30': 'Documents and visas expired or expiring soon', 'approvals': 'Requests waiting for approval',
    # alerts (ERP)
    'erp_approvals': 'ERP documents waiting for approval', 'overdue_receivables': 'Customer invoices overdue', 'overdue_payables': 'Supplier bills overdue',
    'low_stock': 'Items below their minimum',
    # group finance
    'cash_bank': 'Cash and bank accounts', 'receivables': 'Receivables by customer', 'payables': 'Payables by supplier', 'stock': 'Stock value by item',
    'revenue_month': 'Revenue this month by account', 'revenue_year': 'Revenue this year by account', 'profit_year': 'Profit this year by account',
    'open_sales': 'Open sales orders (to invoice)', 'open_purchases': 'Open purchase orders (to bill)',
}


def _cols(*spec):
    return [{'key': k, 'label': l, 'type': t} for k, l, t in spec]


def _report_rows(user, key, params=None):
    from DashboardManagement.reports import ReportView
    from .services import drf_request
    r = ReportView().get(drf_request(user, params or {}), key)
    if r.status_code != 200:
        return [], []
    d = r.data
    return list(d.get('columns') or []), list(d.get('rows') or [])


def drill_company(comp, user, metric, f=None):
    """(columns, rows) of a figure in one company; each row may carry 'route' (the screen in that company)
    v1.106.2: the same filters as the figure (period, branches, departments, expiry and overdue days)"""
    from django.apps import apps
    f = _f(f)
    today, at = f.today, f.as_at
    m0, m1, y0 = f.d0, f.d1, f.year_start
    with schema_context(comp.schema_name):
        if metric in ('employees', 'joiners', 'leavers', 'on_leave'):
            E = apps.get_model('EmpManagement', 'emp_master')
            if metric == 'leavers':
                R = apps.get_model('EmpManagement', 'EmployeeResignation')
                from django.db.models import Q
                qs = f.employees(R.objects.exclude(status__iexact='rejected').filter(
                    Q(last_working_date__gte=m0, last_working_date__lte=m1) | Q(last_working_date__isnull=True, resigned_on__gte=m0, resigned_on__lte=m1)),
                    'employee__').select_related('employee')
                rows = [{'emp_code': r.employee.emp_code, 'name': ' '.join(x for x in [r.employee.emp_first_name, r.employee.emp_last_name] if x),
                         'date': (r.last_working_date or r.resigned_on), 'status': r.status, 'route': f'{K}employee-details/{r.employee_id}/details'} for r in qs]
                return _cols(('emp_code', 'Code', 'text'), ('name', 'Employee', 'text'), ('date', 'Last day', 'date'), ('status', 'Status', 'text')), rows
            if metric == 'on_leave':
                L = apps.get_model('calendars', 'employee_leave_request')
                qs = f.employees(L.objects.filter(status__iexact='approved', start_date__lte=at, end_date__gte=at, employee__is_active=True),
                                 'employee__').select_related('employee', 'leave_type')
                rows = [{'emp_code': x.employee.emp_code, 'name': ' '.join(y for y in [x.employee.emp_first_name, x.employee.emp_last_name] if y),
                         'leave': str(getattr(x, 'leave_type', '') or ''), 'from': x.start_date, 'to': x.end_date, 'route': f'{K}employee-details/{x.employee_id}/details'} for x in qs]
                return _cols(('emp_code', 'Code', 'text'), ('name', 'Employee', 'text'), ('leave', 'Leave', 'text'), ('from', 'From', 'date'), ('to', 'To', 'date')), rows
            qs = E.objects.filter(is_active=True)
            if metric == 'joiners':
                qs = E.objects.filter(emp_joined_date__gte=m0, emp_joined_date__lte=m1)
            qs = f.employees(qs).select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id').order_by('emp_code', 'pk')[:3000]
            rows = [{'emp_code': e.emp_code, 'name': ' '.join(x for x in [e.emp_first_name, e.emp_last_name] if x), 'branch': getattr(e.emp_branch_id, 'branch_name', ''),
                     'department': getattr(e.emp_dept_id, 'dept_name', ''), 'designation': getattr(e.emp_desgntn_id, 'desgntn_job_title', ''),
                     'joined': e.emp_joined_date, 'route': f'{K}employee-details/{e.pk}/details'} for e in qs]
            return _cols(('emp_code', 'Code', 'text'), ('name', 'Employee', 'text'), ('branch', 'Branch', 'text'), ('department', 'Department', 'text'),
                         ('designation', 'Designation', 'text'), ('joined', 'Joined', 'date')), rows
        if metric == 'payroll_gross':
            Run = apps.get_model('PayrollManagement', 'PayrollRun')
            Slip = apps.get_model('PayrollManagement', 'Payslip')
            from django.db.models import Q
            run = (Run.objects.filter(payslips__isnull=False).filter(Q(year__lt=m1.year) | Q(year=m1.year, month__lte=m1.month))
                   .order_by('-year', '-month').distinct().first())
            if run is None:
                return _cols(('name', 'Employee', 'text')), []
            qs = f.employees(Slip.objects.filter(payroll_run__in=Run.objects.filter(year=run.year, month=run.month)), 'employee__').select_related('employee')
            rows = [{'emp_code': s.employee.emp_code, 'name': ' '.join(x for x in [s.employee.emp_first_name, s.employee.emp_last_name] if x), 'month': f'{run.year}-{int(run.month):02d}',
                     'gross': _num(s.gross_salary), 'deductions': _num(s.total_deductions), 'net': _num(s.net_salary), 'route': f'{K}employee-details/{s.employee_id}/details'} for s in qs]
            return _cols(('emp_code', 'Code', 'text'), ('name', 'Employee', 'text'), ('month', 'Month', 'text'), ('gross', 'Gross', 'number'),
                         ('deductions', 'Deductions', 'number'), ('net', 'Net', 'number')), rows
        if metric in ('documents_30', 'approvals'):
            cols, rows = _report_rows(user, 'documents' if metric == 'documents_30' else 'requests-pending',
                                      {'from': today.isoformat(), 'to': (today + dt.timedelta(days=f.expiry_days)).isoformat()} if metric == 'documents_30' else {})
            rows = f.rows(rows)
            return cols, (f.expiring(rows) if metric == 'documents_30' else rows)
        if metric == 'erp_approvals':
            rows = []
            for row in erp_waiting_all():
                rows.append(row)
            return _cols(('module_label', 'What', 'text'), ('document_number', 'Number', 'text'), ('date', 'Date', 'date'), ('summary', 'Details', 'text'),
                         ('amount', 'Amount', 'number')), rows
        if metric in ('overdue_receivables', 'overdue_payables'):
            from ZeoLedger.models import Document
            kind = 'invoice' if metric == 'overdue_receivables' else 'bill'
            qs = Document.objects.filter(kind=kind, status__in=('posted', 'part_paid'), due_date__lt=f.overdue_before, balance__gt=0).select_related('partner').order_by('due_date')
            rows = [{'number': d.number, 'party': str(d.partner), 'date': d.date, 'due': d.due_date, 'days': (today - d.due_date).days, 'total': _num(d.total),
                     'open': _num(d.balance), 'currency': d.currency, 'route': f'{K}zeo-ledger/r/doc/{d.pk}'} for d in qs[:2000]]
            return _cols(('number', 'Number', 'text'), ('party', 'Customer' if kind == 'invoice' else 'Supplier', 'text'), ('date', 'Date', 'date'),
                         ('due', 'Due', 'date'), ('days', 'Days overdue', 'number'), ('total', 'Total', 'number'), ('open', 'Open', 'number')), rows
        if metric == 'low_stock':
            return _cols(('code', 'Item', 'text'), ('name', 'Name', 'text'), ('on_hand', 'On hand', 'number'), ('min_qty', 'Minimum', 'number'),
                         ('reorder_qty', 'Reorder quantity', 'number')), _low_stock()
        if metric in ('cash_bank', 'stock', 'revenue_month', 'revenue_year', 'profit_year'):
            from ZeoLedger import services as LS
            if metric in ('cash_bank', 'stock'):
                groups = ('cash', 'bank') if metric == 'cash_bank' else ('inventory',)
                q = LS.lines(None, at).filter(account__group__in=groups)
                sign = 1
            elif metric == 'profit_year':
                q = LS.lines(y0, at).filter(account__type__in=('income', 'expense'))
                sign = -1
            else:
                q = LS.lines(m0, min(m1, today)).filter(account__group='revenue') if metric == 'revenue_month' else LS.lines(y0, at).filter(account__group='revenue')
                sign = -1
            rows = []
            for r in q.values('account_id', 'account__code', 'account__name', 'account__group').annotate(d=Sum('debit'), c=Sum('credit')).order_by('account__code'):
                amt = sign * _num((r['d'] or 0) - (r['c'] or 0))
                if amt:
                    rows.append({'code': r['account__code'], 'name': r['account__name'], 'group': r['account__group'], 'amount': round(amt, 2),
                                 'route': f'{K}zeo-ledger/r/account/{r["account_id"]}'})
            return _cols(('code', 'Account', 'text'), ('name', 'Name', 'text'), ('group', 'Group', 'text'), ('amount', 'Amount', 'number')), rows
        if metric in ('receivables', 'payables'):
            from ZeoLedger import services as LS
            grp = 'receivable' if metric == 'receivables' else 'payable'
            sign = 1 if grp == 'receivable' else -1
            rows = []
            for r in (LS.lines(None, at).filter(account__group=grp).values('partner_id', 'partner__name')
                      .annotate(d=Sum('debit'), c=Sum('credit')).order_by('partner__name')):
                amt = sign * _num((r['d'] or 0) - (r['c'] or 0))
                if abs(amt) >= 0.005:
                    rows.append({'party': r['partner__name'] or '(no partner)', 'amount': round(amt, 2),
                                 'route': f'{K}zeo-masters/r/partner/{r["partner_id"]}' if r['partner_id'] else ''})
            rows.sort(key=lambda x: -x['amount'])
            return _cols(('party', 'Customer' if grp == 'receivable' else 'Supplier', 'text'), ('amount', 'Balance', 'number')), rows
        if metric in ('open_sales', 'open_purchases'):
            if metric == 'open_sales':
                from ZeoSales.models import Order
                qs = Order.objects.filter(status__in=('confirmed', 'part_delivered', 'delivered')).select_related('partner')
                rows = [{'number': o.number, 'party': str(o.partner), 'date': o.date, 'status': o.get_status_display(), 'total': _num(o.total),
                         'open': _num(Decimal(o.total or 0) - Decimal(o.invoiced or 0)), 'route': f'{K}zeo-sales/r/order/{o.pk}'} for o in qs[:2000]]
            else:
                from ZeoPurchase.models import Order
                qs = Order.objects.filter(status__in=('approved', 'sent', 'part_received', 'received')).select_related('supplier')
                rows = [{'number': o.number, 'party': str(o.supplier), 'date': o.date, 'status': o.get_status_display(), 'total': _num(o.total),
                         'open': _num(Decimal(o.total or 0) - Decimal(o.billed or 0)), 'route': f'{K}zeo-purchase/r/order/{o.pk}'} for o in qs[:2000]]
            return _cols(('number', 'Number', 'text'), ('party', 'Customer' if metric == 'open_sales' else 'Supplier', 'text'), ('date', 'Date', 'date'),
                         ('status', 'Status', 'text'), ('total', 'Total', 'number'), ('open', 'Still to ' + ('invoice' if metric == 'open_sales' else 'bill'), 'number')), rows
    raise ValueError('Unknown figure.')


def erp_waiting_all():
    """every ERP document waiting for approval in the current company (whoever approves) – for the alert's drill-down"""
    out = []
    if _on('purchase'):
        from ZeoPurchase.models import Order
        for o in Order.objects.filter(status='approval').select_related('supplier'):
            out.append({'module_label': 'Purchase order', 'document_number': o.number, 'date': o.date, 'summary': f'{o.supplier} – {o.approval_note}'[:250],
                        'amount': _num(o.total), 'route': f'{K}zeo-purchase/r/order/{o.pk}'})
    if _on('sales'):
        from ZeoSales.models import Order as SO
        for o in SO.objects.filter(status='approval').select_related('partner'):
            out.append({'module_label': 'Sales order', 'document_number': o.number or o.quote_number, 'date': o.date, 'summary': f'{o.partner} – {o.hold_reason}'[:250],
                        'amount': _num(o.total), 'route': f'{K}zeo-sales/r/order/{o.pk}'})
    if _on('accounting'):
        from ZeoLedger.models import Entry, WriteOff
        for e in Entry.objects.filter(status='draft', approval='pending'):
            out.append({'module_label': 'Journal entry', 'document_number': e.number, 'date': e.date, 'summary': e.narration[:250], 'amount': None,
                        'route': f'{K}zeo-ledger/r/entry/{e.pk}'})
        for w in WriteOff.objects.filter(status='approval'):
            out.append({'module_label': 'Write-off', 'document_number': w.number, 'date': w.date, 'summary': w.reason[:250], 'amount': _num(w.amount),
                        'route': f'{K}zeo-ledger/r/writeoff/{w.pk}'})
    return out


def drill(group, user, metric, schema='', f=None):
    """the rows behind a figure – one company (schema) or every company of the group (a Company column first)"""
    if metric not in DRILLS:
        raise ValueError('Unknown figure.')
    f = _f(f)
    comps = [c for c in (group['companies'] if schema else f.pick(group)['companies']) if not schema or c.schema_name == schema]
    if schema and not comps:
        raise ValueError('This company is not in the group.')
    cols, rows, errors = None, [], []
    for c in comps:
        try:
            cc, rr = drill_company(c, user, metric, f)
        except ValueError:
            raise
        except Exception as e:   # noqa: BLE001 – an app not used there, a table missing
            log.info('drill %s %s: %s', metric, c.schema_name, e)
            errors.append({'company': c.name, 'error': str(e)[:150]})
            continue
        if cols is None or (not cols and cc):
            cols = cc
        cur = ''
        if rr:
            try:
                with schema_context(c.schema_name):
                    from ZeoLedger import services as LS
                    cur = LS.base_currency() if _on('accounting') else ''
            except Exception:   # noqa: BLE001
                cur = ''
        for r in rr:
            r = {k: (v.isoformat() if hasattr(v, 'isoformat') else v) for k, v in r.items()}
            rows.append(dict(r, _company=c.name, _schema=c.schema_name, _currency=cur))
    cols = [{'key': '_company', 'label': 'Company', 'type': 'text'}] + list(cols or [])
    curs = sorted({r['_currency'] for r in rows if r.get('_currency')})
    return {'metric': metric, 'title': DRILLS[metric], 'filters': f.as_json(), 'columns': cols, 'rows': rows[:5000], 'count': len(rows), 'errors': errors,
            'currencies': curs, 'mixed': len(curs) > 1}   # amounts are in each company's own currency – no total when they differ
