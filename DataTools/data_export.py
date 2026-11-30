"""v1.105.4 – Export data: the company's history for a period, to files another software can import (like Zoho's "Export data").

Masters › Data exports (company admins): from a date to a date (empty = today), what (everything or one area), Excel or CSV.
"Make the export file" runs in the background (the Celery worker when one answers, else a thread) and attaches one .zip:

  READ-ME.txt                 what is in the file and the order to import it into another software
  manifest.json               the period, the tables, their rows and columns
  import-ready/               accounting in the layout other software imports (Zoho Books, QuickBooks, Odoo, Tally …):
                              chart of accounts, contacts, items, taxes, opening balances on the first day, journals (one row per
                              account line), sales invoices and credit notes, supplier bills and debit notes (one row per item
                              line), payments and receipts with what they settle, trial balance on the last day
  all-data/<app>              every table of the area: one workbook per app (a sheet per table) or one CSV per table. Masters
                              (accounts, customers, suppliers, items, employees …) in full; records with a date of their own –
                              and their lines – in the period. A link shows the readable name and, next to it, the ID.
  files/                      (optional) the documents attached to the records

Never exported: passwords, keys, tokens, secrets and encrypted values (any column whose name says so), the platform's own tables.
"""
import csv
import datetime
import io
import json
import logging
import os
import re
import tempfile
import threading
import time
import zipfile
from decimal import Decimal

from django.apps import apps as django_apps
from django.conf import settings
from django.db import connection, models
from django.utils import timezone

log = logging.getLogger(__name__)

BASE = str(settings.BASE_DIR)
XLSX_MAX = 1_000_000            # rows per sheet (Excel holds 1,048,576)
STALE = 600                     # seconds without a heartbeat = the job stopped (the server restarted)

AREA_APPS = {
    'accounting': {'ZeoLedger', 'ZeoAccounting', 'ZeoMasters', 'ExpenseManagement'},
    'sales': {'ZeoSales', 'ZeoPurchase', 'ZeoCRM', 'ZeoPOS', 'ZeoMasters'},
    'stock': {'ZeoInventory', 'ZeoMfg', 'ZeoMasters'},
    'hr': {'EmpManagement', 'EmployeeProfile', 'PayrollManagement', 'PayrollPlus', 'PayrollExtras', 'LeavePolicy', 'AttendancePlus', 'ShiftPlanner',
           'calendars', 'HRActions', 'ZeoHR', 'ZeoPeople', 'RecruitmentManagement', 'PerformanceManagement', 'LearningManagement', 'LearningPlus',
           'OrgStructure', 'OrganisationManager', 'SelfService', 'ExpenseManagement'},
    'projects': {'ZeoProjects', 'ZeoJobCost', 'ProjectManagement', 'ProjectControl', 'ZeoProperty', 'ZeoMasters'},
    'operations': {'ZeoHSE', 'ZeoMaintenance', 'ZeoAssets', 'AssetPlus', 'ZeoGarage', 'ZeoMasters'},
}
# the platform, its keys and its machinery – not the company's business data
SKIP_APPS = {'AISettings', 'ZeoCloud', 'ZeoLicence', 'ZeoDeveloper', 'LanguagePack', 'Translations', 'DataTools', 'ZeoAI', 'AskZeo', 'ZeoMobile',
             'ZeoConnect', 'SavedViews'}
SECRET = re.compile(r'(password|passwd|secret|token|api_?key|private|_key$|^key_|otp|salt|_hash$|^hash|cipher|encrypt|credential|signature)', re.I)
HISTORY = re.compile(r'(Event|Log|History|Audit|Trail|Snapshot|Notification|Session|Activity)$')
SKIP_LABELS = {'ZeoApps.CompanyOption', 'Chatter.UserFlag', 'ZeoMasters.DataExport'}   # internal options (may hold set-up values), screen flags
SKIP_MODEL = re.compile(r'(Sequence|Settings|Cache|Lock|Job|Queue|Heartbeat)$')
DATE_NAMES = ('date', 'business_date', 'doc_date', 'entry_date', 'invoice_date', 'bill_date', 'order_date', 'posting_date', 'txn_date', 'transaction_date', 'attendance_start_date', 'payment_date',
              'issue_date', 'issued_on', 'sale_date', 'receipt_date', 'delivery_date', 'start_date', 'from_date', 'period_start', 'occurred_at',
              'reported_at', 'conducted_on', 'planned_on', 'attendance_date', 'work_date', 'punch_time', 'opened_at', 'requested_on', 'applied_on',
              'accrual_date', 'received_date', 'expense_date', 'claim_date', 'visit_date', 'service_date', 'start')
SPAN = {'start_date', 'from_date', 'period_start', 'opened_at', 'received_date', 'start'}   # a project, contract, fiscal year, holiday list, stock layer …:
#   still running in the period though it began before it – such a record is in when it began by the end of the period
STAMP_NAMES = ('at', 'created_at', 'created', 'created_on', 'timestamp', 'time', 'logged_at', 'sent_at', 'when', 'date')
PARENT_NAMES = ('doc', 'document', 'order', 'entry', 'invoice', 'bill', 'sale', 'receipt', 'delivery', 'payment', 'run', 'payslip', 'header', 'parent',
                'request', 'quote', 'rfq', 'stock_doc', 'shift', 'batch', 'statement', 'job', 'voucher', 'claim', 'expense', 'sheet', 'return', 'move',
                'ticket', 'incident', 'inspection', 'permit', 'risk', 'work_order', 'mo', 'production', 'count', 'transfer', 'requisition', 'asn',
                'shipment', 'tender', 'contract', 'lease', 'booking', 'reservation', 'pick', 'wave', 'settlement', 'commission', 'slip', 'process',
                'payroll_run', 'leave_request', 'compensatory_request', 'loan', 'advance', 'sale_line', 'order_line', 'doc_line')


def _area_apps(area):
    return None if area in ('', 'all', None) else AREA_APPS.get(area, set())


# ---------------------------------------------------------------------------------------------- which tables
def _local_apps():
    return [a for a in django_apps.get_app_configs() if str(a.path).startswith(BASE) and a.label not in SKIP_APPS]


def _date_field(m, names=DATE_NAMES):
    by = {f.name: f for f in m._meta.concrete_fields}
    for n in names:
        f = by.get(n)
        if isinstance(f, (models.DateField, models.DateTimeField)):
            return n
    return None


def _parent_date(m, depth=2):
    """a line without a date of its own takes its header's date (invoice line → invoice date; payslip line → payslip → payroll run)"""
    for f in m._meta.concrete_fields:
        if f.is_relation and f.many_to_one and not f.null and f.related_model is not None and f.related_model is not m and \
                (f.name in PARENT_NAMES or f.name.endswith(('_doc', '_order', '_entry', '_run', '_request'))):
            d = _date_field(f.related_model)
            if d:
                return f'{f.name}__{d}'
            if depth > 1:
                up = _parent_date(f.related_model, depth - 1)
                if up:
                    return f'{f.name}__{up}'
    return None


def plan(area='all', history=False):
    """[(app label, app title, model, how: 'all' | 'period', date path)] of the tables this company has"""
    have = set(connection.introspection.table_names())
    want = _area_apps(area)
    out = []
    for a in _local_apps():
        if want is not None and a.label not in want:
            continue
        for m in a.get_models():
            o = m._meta
            if o.abstract or o.proxy or not o.managed or o.db_table not in have or SKIP_MODEL.search(m.__name__):
                continue
            hist = bool(HISTORY.search(m.__name__))
            if hist and not history:
                continue
            if o.label in SKIP_LABELS:
                continue
            d = _date_field(m, STAMP_NAMES) if hist else (_date_field(m) or _parent_date(m))
            out.append((a.label, a.verbose_name or a.label, m, 'period' if d else 'all', d))
    return out


# ---------------------------------------------------------------------------------------------- one table → rows
def _label_of(model):
    names = {f.name for f in model._meta.concrete_fields}
    if 'emp_code' in names:
        parts = ['emp_code'] + [n for n in ('emp_first_name', 'emp_last_name') if n in names]
        return parts, lambda v: ' '.join(str(x) for x in v if x)
    for n in ('name', 'title', 'full_name', 'display_name', 'label', 'branch_name', 'dept_name', 'desgntn_name', 'company_name', 'email', 'username'):
        if n in names:
            code = next((c for c in ('code', 'number') if c in names and c != n), None)
            if code:
                return [code, n], lambda v: f'{v[1]} ({v[0]})' if v[0] and v[1] else str(v[1] or v[0] or '')
            return [n], lambda v: str(v[0] or '')
    for n in ('number', 'code', 'reference'):
        if n in names:
            return [n], lambda v: str(v[0] or '')
    return [], None


class Labels:
    """the readable name of a linked record, one query per linked table"""

    def __init__(self):
        self.maps = {}

    def get(self, model, pk):
        if pk is None:
            return ''
        k = model._meta.label
        if k not in self.maps:
            fields, fn = _label_of(model)
            mp = {}
            if fn:
                try:
                    for row in model._base_manager.values_list('pk', *fields).iterator(chunk_size=5000):
                        mp[row[0]] = fn(row[1:])
                except Exception:   # noqa: BLE001 – a table of another schema (shared) or not readable
                    mp = {}
            self.maps[k] = mp
        return self.maps[k].get(pk, str(pk))


def _cell(v):
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'Yes' if v else 'No'
    if isinstance(v, datetime.datetime):
        if timezone.is_aware(v):
            v = timezone.localtime(v)
        return v.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    if isinstance(v, (bytes, memoryview)):
        return ''
    if isinstance(v, datetime.timedelta):
        return str(v)
    return v


def columns(m):
    """[(header, field name, kind, extra)]; secrets left out"""
    cols = []
    for f in m._meta.concrete_fields:
        if SECRET.search(f.name) or isinstance(f, models.BinaryField):
            continue
        head = str(f.verbose_name or f.name)
        head = head[:1].upper() + head[1:]
        if f.is_relation and f.related_model is not None:
            cols.append((head, f.attname, 'fk', f.related_model))
            cols.append((f'{head} ID', f.attname, 'raw', None))
        elif f.choices:
            cols.append((head, f.name, 'choice', dict((str(k), str(v)) for k, v in f.flatchoices)))
        elif isinstance(f, models.FileField):
            cols.append((head, f.name, 'file', None))
        else:
            cols.append((head, f.name, 'raw', None))
    if cols and cols[0][1] in ('id',):
        cols[0] = ('ID', 'id', 'raw', None)
    return cols


def table_rows(m, how, dpath, d0, d1, labels):
    """the header and the rows of one table"""
    cols = columns(m)
    qs = m._base_manager.all()
    if how == 'period' and dpath:
        last = dpath.split('__')[-1]
        target = m
        for part in dpath.split('__')[:-1]:
            target = target._meta.get_field(part).related_model
        f = target._meta.get_field(last)
        span = last in SPAN
        if isinstance(f, models.DateTimeField):
            tz = timezone.get_current_timezone()
            a = timezone.make_aware(datetime.datetime.combine(d0, datetime.time.min), tz)
            b = timezone.make_aware(datetime.datetime.combine(d1 + datetime.timedelta(days=1), datetime.time.min), tz)
            qs = qs.filter(**{f'{dpath}__lt': b}) if span else qs.filter(**{f'{dpath}__gte': a, f'{dpath}__lt': b})
        else:
            qs = qs.filter(**{f'{dpath}__lte': d1}) if span else qs.filter(**{f'{dpath}__gte': d0, f'{dpath}__lte': d1})
        if span:   # began by the end of the period and not ended before it (a leave, contract or project that overlaps the period)
            ends = {x.name: x for x in target._meta.concrete_fields if isinstance(x, (models.DateField, models.DateTimeField))}
            end = next((n for n in ('end_date', 'to_date', 'period_end', 'valid_to', 'valid_until', 'closed_at', 'end') if n in ends), None)
            if end:
                from django.db.models import Q
                pre = dpath.rsplit('__', 1)[0] + '__' if '__' in dpath else ''
                lo = d0 if not isinstance(ends[end], models.DateTimeField) else timezone.make_aware(datetime.datetime.combine(d0, datetime.time.min))
                qs = qs.filter(Q(**{f'{pre}{end}__gte': lo}) | Q(**{f'{pre}{end}__isnull': True}))
        if '__' not in dpath and f.null:   # a record without its date yet (a draft) is not left out
            from django.db.models import Q
            qs = m._base_manager.filter(Q(pk__in=qs.values('pk')) | Q(**{f'{dpath}__isnull': True}))
    names = list(dict.fromkeys(c[1] for c in cols))
    pos = {n: i for i, n in enumerate(names)}

    def gen():
        for row in qs.order_by('pk').values_list(*names).iterator(chunk_size=2000):
            out = []
            for head, n, kind, extra in cols:
                v = row[pos[n]]
                if kind == 'fk':
                    out.append(labels.get(extra, v) if v is not None else '')
                elif kind == 'choice':
                    out.append(extra.get(str(v), _cell(v)) if v not in (None, '') else '')
                elif kind == 'file':
                    out.append(str(v or ''))
                else:
                    out.append(_cell(v))
            yield out
    return [c[0] for c in cols], gen()


# ---------------------------------------------------------------------------------------------- import-ready accounting
def _ledger():
    try:
        return {n: django_apps.get_model('ZeoLedger', n) for n in ('GLAccount', 'Entry', 'EntryLine', 'Document', 'DocumentLine', 'Payment', 'Allocation', 'Tax')}
    except LookupError:
        return None


def _num(v):
    return float(v or 0)


def import_sheets(d0, d1):
    """[(name, header, rows)] – accounting laid out the way Zoho Books, QuickBooks, Odoo and Tally import it"""
    L = _ledger()
    if L is None or L['GLAccount']._meta.db_table not in set(connection.introspection.table_names()) or not L['GLAccount'].objects.exists():
        return []
    from django.db.models import Sum
    out = []
    try:
        base = (django_apps.get_model('ZeoLedger', 'LedgerSettings').objects.values_list('currency', flat=True).first() or '').upper()
    except Exception:   # noqa: BLE001
        base = ''

    def cur(c):
        return (c or base or '').upper()

    def rate(r):
        return _num(r) or 1.0
    A = L['GLAccount']
    acc = {a.pk: a for a in A.objects.all()}
    tax = {t.pk: t for t in L['Tax'].objects.all()}
    out.append(('Chart of accounts', ['Account Code', 'Account Name', 'Account Name (Arabic)', 'Account Type', 'Account Group', 'Parent Account Code',
                                      'Currency', 'Heading', 'Active', 'Description'],
                [[a.code, a.name, a.name_ar or '', a.get_type_display(), a.get_group_display() if a.group else '', acc[a.parent_id].code if a.parent_id in acc else '',
                  a.currency or '', 'Yes' if a.is_heading else 'No', 'Yes' if a.is_active else 'No', a.notes or ''] for a in sorted(acc.values(), key=lambda x: x.code or '')]))
    out.append(('Taxes', ['Tax Code', 'Tax Name', 'Rate %', 'Used on', 'Treatment', 'Account Code', 'Active'],
                [[t.code, t.name, _num(t.rate), t.get_use_display() if hasattr(t, 'get_use_display') else t.use, t.get_treatment_display() if hasattr(t, 'get_treatment_display') else t.treatment,
                  acc[t.account_id].code if t.account_id in acc else '', 'Yes' if t.is_active else 'No'] for t in tax.values()]))
    try:
        P = django_apps.get_model('ZeoMasters', 'Partner')
        rows = []
        for p in P.objects.all().order_by('name').iterator(chunk_size=2000):
            roles = set()
            for x in (p.roles or []) if isinstance(p.roles, list) else []:
                v = x.get('role') or x.get('Role') or '' if isinstance(x, dict) else x
                if v:
                    roles.add(str(v).lower())
            if not roles:
                roles = {r.strip().lower() for r in (p.roles_text or '').split(',') if r.strip()}
            kind = 'Customer and supplier' if {'customer', 'supplier'} <= roles else 'Customer' if 'customer' in roles else 'Supplier' if 'supplier' in roles else ', '.join(sorted(roles)).title()
            rows.append([p.number, p.name, kind, p.company_name or (p.name if p.kind == 'company' else ''), p.first_name or '', p.last_name or '', p.email or '',
                         p.phone or '', p.mobile or '', p.tax_id or '', p.address or '', p.city or '', p.country or '', cur(p.currency),
                         str(p.payment_term) if p.payment_term_id else '', _num(p.credit_limit), p.get_status_display() if hasattr(p, 'get_status_display') else p.status])
        out.append(('Contacts', ['Contact Number', 'Display Name', 'Contact Type', 'Company Name', 'First Name', 'Last Name', 'Email', 'Phone', 'Mobile',
                                 'Tax Registration Number', 'Billing Address', 'City', 'Country', 'Currency', 'Payment Terms', 'Credit Limit', 'Status'], rows))
        I = django_apps.get_model('ZeoMasters', 'Product')
        out.append(('Items', ['Item Code', 'Item Name', 'Item Name (Arabic)', 'Type', 'Category', 'Unit', 'Barcode', 'Sales Price', 'Purchase Price', 'Cost Price',
                              'Tax', 'Track Stock', 'HS Code', 'Description', 'Active'],
                    [[x.code or x.number, x.name, x.arabic_name or '', x.get_kind_display(), str(x.category) if x.category_id else '', str(x.uom) if x.uom_id else '',
                      x.barcode or '', _num(x.sale_price), _num(x.purchase_price), _num(x.cost_price), str(x.tax) if x.tax_id else '',
                      'Yes' if x.track_stock else 'No', x.hs_code or '', x.description or '', 'Yes' if x.is_active else 'No']
                     for x in I.objects.select_related('category', 'uom', 'tax').order_by('code', 'name').iterator(chunk_size=2000)]))
    except LookupError:
        pass
    EL = L['EntryLine']
    posted = EL.objects.filter(entry__status__in=('posted', 'reversed'))

    def balances(qs):
        rows = []
        for r in qs.values('account_id').annotate(dr=Sum('debit'), cr=Sum('credit')).order_by():
            a = acc.get(r['account_id'])
            net = _num(r['dr']) - _num(r['cr'])
            if a and abs(net) >= 0.005:
                rows.append([a.code, a.name, a.get_type_display(), round(net, 2) if net > 0 else 0, round(-net, 2) if net < 0 else 0])
        return sorted(rows, key=lambda x: x[0] or '')
    before = d0 - datetime.timedelta(days=1)
    ob = balances(posted.filter(entry__date__lt=d0))
    out.append((f'Opening balances {before.isoformat()}', ['Account Code', 'Account Name', 'Account Type', 'Debit', 'Credit'], ob))
    pb = []
    for r in posted.filter(entry__date__lt=d0, partner__isnull=False, account__group__in=('receivable', 'payable')).values(
            'account_id', 'partner__number', 'partner__name').annotate(dr=Sum('debit'), cr=Sum('credit')).order_by('partner__name'):
        net = _num(r['dr']) - _num(r['cr'])
        if abs(net) >= 0.005:
            a = acc.get(r['account_id'])
            pb.append([r['partner__number'], r['partner__name'], a.code if a else '', a.name if a else '', round(net, 2) if net > 0 else 0, round(-net, 2) if net < 0 else 0])
    out.append(('Opening balances by contact', ['Contact Number', 'Contact Name', 'Account Code', 'Account Name', 'Debit', 'Credit'], pb))

    def journal_rows():
        q = posted.filter(entry__date__gte=d0, entry__date__lte=d1).select_related('entry', 'entry__journal', 'partner', 'cost_centre', 'branch').order_by('entry__date', 'entry_id', 'pk')
        for x in q.iterator(chunk_size=2000):
            e, a = x.entry, acc.get(x.account_id)
            yield [e.date.isoformat(), e.number, str(e.journal) if e.journal_id else '', e.reference or '', e.narration or '', a.code if a else '', a.name if a else '',
                   x.partner.name if x.partner_id else '', x.description or '', _num(x.debit), _num(x.credit), cur(x.currency or e.currency), _num(x.amount_currency) or _num(x.debit) - _num(x.credit),
                   tax[x.tax_id].code if x.tax_id in tax else '', str(x.cost_centre) if x.cost_centre_id else '', str(x.branch) if x.branch_id else '', e.source or '',
                   e.source_ref or '', e.get_status_display()]
    out.append(('Journals', ['Journal Date', 'Journal Number', 'Journal', 'Reference', 'Notes', 'Account Code', 'Account Name', 'Contact Name', 'Description',
                             'Debit', 'Credit', 'Currency', 'Amount in Currency', 'Tax Code', 'Cost Centre', 'Branch', 'Source', 'Source Reference', 'Status'], journal_rows()))

    def doc_rows(kinds):
        q = L['DocumentLine'].objects.filter(doc__kind__in=kinds, doc__date__gte=d0, doc__date__lte=d1).exclude(doc__status='draft').select_related(
            'doc', 'doc__partner', 'product', 'uom').order_by('doc__date', 'doc_id', 'sequence', 'pk')
        for x in q.iterator(chunk_size=2000):
            dct, a, t = x.doc, acc.get(x.account_id), tax.get(x.tax_id)
            if getattr(x, 'row_type', '') in ('section', 'note'):
                continue
            yield [dct.get_kind_display(), dct.number, dct.date.isoformat(), dct.due_date.isoformat() if dct.due_date else '', dct.partner.name if dct.partner_id else '',
                   dct.partner.number if dct.partner_id else '', dct.bill_to_trn or (dct.partner.tax_id if dct.partner_id else '') or '', dct.reference or dct.supplier_ref or '',
                   cur(dct.currency), rate(dct.rate), (x.product.code or x.product.number) if x.product_id else '', x.product.name if x.product_id else '',
                   x.description or '', _num(x.qty), str(x.uom) if x.uom_id else '', _num(x.price), _num(x.discount), t.code if t else '', _num(t.rate) if t else 0,
                   _num(x.net), _num(x.vat), a.code if a else '', a.name if a else '', _num(dct.total), _num(dct.balance), dct.get_status_display(), dct.emirate or '']
    hd = ['Document Type', 'Document Number', 'Date', 'Due Date', 'Contact Name', 'Contact Number', 'Tax Registration Number', 'Reference', 'Currency',
          'Exchange Rate', 'Item Code', 'Item Name', 'Description', 'Quantity', 'Unit', 'Rate', 'Discount %', 'Tax Code', 'Tax %', 'Line Amount (excl. tax)',
          'Line Tax', 'Account Code', 'Account Name', 'Document Total', 'Balance Due', 'Status', 'Emirate / Place of Supply']
    out.append(('Sales invoices and credit notes', hd, doc_rows(('invoice', 'credit'))))
    out.append(('Supplier bills and debit notes', hd, doc_rows(('bill', 'debit'))))

    def pay_rows():
        al = {}
        for x in L['Allocation'].objects.filter(payment__date__gte=d0, payment__date__lte=d1).select_related('doc'):
            al.setdefault(x.payment_id, []).append(f'{x.doc.number} {_num(x.amount):.2f}' if x.doc_id else f'{_num(x.amount):.2f}')
        q = L['Payment'].objects.filter(date__gte=d0, date__lte=d1).exclude(status='draft').select_related('partner', 'journal', 'to_journal').order_by('date', 'pk')
        for p in q.iterator(chunk_size=2000):
            yield [p.get_kind_display(), p.number, p.date.isoformat(), p.partner.name if p.partner_id else '', p.partner.number if p.partner_id else '',
                   p.get_method_display() if p.method else '', _num(p.amount), cur(p.currency), rate(p.rate), str(p.journal) if p.journal_id else '', str(p.to_journal) if p.to_journal_id else '',
                   p.reference or '', p.cheque_no or '', p.cheque_date.isoformat() if p.cheque_date else '', p.cheque_bank or '', _num(p.unallocated),
                   '; '.join(al.get(p.pk, [])), p.get_status_display(), p.notes or '']
    out.append(('Payments and receipts', ['Payment Type', 'Payment Number', 'Date', 'Contact Name', 'Contact Number', 'Payment Mode', 'Amount', 'Currency',
                                          'Exchange Rate', 'Paid Through (bank / cash)', 'Transferred To', 'Reference', 'Cheque Number', 'Cheque Date',
                                          'Cheque Bank', 'Unused Amount', 'Applied To (document amount)', 'Status', 'Notes'], pay_rows()))
    out.append((f'Trial balance {d1.isoformat()}', ['Account Code', 'Account Name', 'Account Type', 'Debit', 'Credit'], balances(posted.filter(entry__date__lte=d1))))
    return out


# ---------------------------------------------------------------------------------------------- writers
def _safe(s, n=31):
    s = re.sub(r'[\[\]:*?/\\]', ' ', str(s)).strip() or 'Sheet'
    return s[:n]


class Writer:
    """the .zip: CSV files or Excel workbooks (one per app; a sheet per table, a long table over several sheets)"""

    def __init__(self, path, fmt):
        self.z = zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True)
        self.fmt, self.tmp = fmt, tempfile.mkdtemp(prefix='zeo-export-')
        self.book, self.book_name, self.sheets = None, None, set()

    def open_book(self, name):
        self.close_book()
        import xlsxwriter
        path = os.path.join(self.tmp, re.sub(r'[^A-Za-z0-9 ._-]', '_', name))
        self.book = xlsxwriter.Workbook(path, {'constant_memory': True, 'strings_to_numbers': False, 'strings_to_formulas': False, 'strings_to_urls': False,
                                               'default_date_format': 'yyyy-mm-dd'})
        self.book_name, self.book_path, self.sheets = name, path, set()
        self.bold = self.book.add_format({'bold': True, 'bg_color': '#EEF2F7'})

    def close_book(self):
        if self.book is not None:
            if not self.sheets:
                self.book.add_worksheet('Empty').write(0, 0, 'No records in this period.')
            self.book.close()
            self.z.write(self.book_path, self.book_name)
            os.remove(self.book_path)
            self.book = None

    def _sheet(self, title):
        base, n = _safe(title), 2
        name = base
        while name.lower() in self.sheets:
            suffix = f' ({n})'
            name, n = base[:31 - len(suffix)] + suffix, n + 1
        self.sheets.add(name.lower())
        return self.book.add_worksheet(name)

    def table(self, folder, title, header, rows, beat=None):
        """→ rows written"""
        count = 0
        if self.fmt == 'csv':
            path = os.path.join(self.tmp, 'part.csv')
            with open(path, 'w', newline='', encoding='utf-8-sig') as fh:
                w = csv.writer(fh)
                w.writerow(header)
                for r in rows:
                    w.writerow(r)
                    count += 1
                    if beat and count % 5000 == 0:
                        beat(count)
            self.z.write(path, f'{folder}/{re.sub(r"[^A-Za-z0-9 ._()-]", "_", title)}.csv')
            os.remove(path)
            return count
        ws, i = None, 0
        for r in rows:
            if ws is None or i > XLSX_MAX:
                ws, i = self._sheet(title), 0
                for c, h in enumerate(header):
                    ws.write_string(0, c, str(h), self.bold)
                ws.freeze_panes(1, 0)
                i = 1
            for c, v in enumerate(r):
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    ws.write_number(i, c, v)
                elif v not in ('', None):
                    ws.write_string(i, c, str(v)[:32000])
            i += 1
            count += 1
            if beat and count % 5000 == 0:
                beat(count)
        if ws is None:   # no rows: the header alone, so the importer sees the layout
            ws = self._sheet(title)
            for c, h in enumerate(header):
                ws.write_string(0, c, str(h), self.bold)
        return count

    def text(self, name, s):
        self.z.writestr(name, s)

    def add_file(self, src, name):
        self.z.write(src, name)

    def close(self):
        self.close_book()
        self.z.close()
        try:
            os.rmdir(self.tmp)
        except OSError:
            pass


README = """ZEO data export – {company}
Period: {d0} to {d1}   (made {made} by {by})
What: {area}   File type: {fmt}

import-ready/   Accounting laid out for import into another software (Zoho Books, QuickBooks, Odoo, Tally, Sage …):
    Chart of accounts           account code, name, type, group, parent
    Taxes                       tax codes and rates
    Contacts                    customers and suppliers (contact type), TRN, address, payment terms, credit limit
    Items                       goods and services with prices, unit, tax, barcode
    Opening balances <date>     every account's balance on the day before the period – import it as one opening journal
    Opening balances by contact the receivable / payable of each customer and supplier on that day (for their opening balances)
    Journals                    every posted account line of the period (one row per line; a journal = the rows with one number)
    Sales invoices and credit notes / Supplier bills and debit notes
                                one row per item line, with the document's number, date, contact, tax and totals repeated
    Payments and receipts       with the documents each one settles
    Trial balance <date>        to check the totals after the import

  Suggested order: chart of accounts → taxes → contacts → items → opening balances → invoices and bills → payments.
  Import EITHER the journals (the whole general ledger) OR the invoices, bills and payments – not both, or the amounts count twice.
  Most software asks you to match the columns once: the column names here are the usual ones of those import screens.

all-data/       Every table of the area{one_per}. Masters (accounts, customers, suppliers,
                items, employees, branches …) in full; records with a date of their own – and their lines – in the period;
                long-running records (projects, contracts, fiscal years, holiday lists) when they began by the end of the period.
                A linked record shows its readable name, and its ID in the next column. Dates are YYYY-MM-DD.
{files_note}
manifest.json   the tables, their row counts and columns.

Not in the file: passwords, keys, tokens and other secrets, and the platform's own settings.
CSV files are UTF-8 (with a BOM, so Excel reads Arabic). Keep this file safe – it holds the company's data.
"""


# ---------------------------------------------------------------------------------------------- the job
def _company_name(schema):
    try:
        from UserManagement.models import company
        from django_tenants.utils import schema_context
        with schema_context('public'):
            c = company.objects.filter(schema_name=schema).first()
            return c.name if c else schema
    except Exception:   # noqa: BLE001
        return schema


def run(schema, pk):
    """make the file of export pk (in the company's schema). Writes the progress on the record; attaches the .zip."""
    from django_tenants.utils import schema_context
    with schema_context(schema):
        _run(schema, pk)


def _run(schema, pk):
    from ZeoMasters.models import DataExport, MasterFile, MasterEvent
    x = DataExport.objects.get(pk=pk)
    now = timezone.now()
    DataExport.objects.filter(pk=pk).update(status='running', started_at=now, beat=now, ended_at=None, progress='Starting…', message='', table_count=0, rows=0, size=0)
    d0 = x.date_from
    d1 = x.date_to or timezone.localdate()
    t0 = time.time()
    path = os.path.join(tempfile.gettempdir(), f'zeo-export-{schema}-{pk}-{int(t0)}.zip')
    tables, rows, manifest = 0, 0, {'period': [d0.isoformat(), d1.isoformat()], 'area': x.area, 'format': x.fmt, 'tables': []}
    last = [0.0]

    def say(text, force=False):
        if force or time.time() - last[0] > 2:
            last[0] = time.time()
            DataExport.objects.filter(pk=pk).update(progress=text[:300], beat=timezone.now(), table_count=tables, rows=rows)

    try:
        w = Writer(path, x.fmt)
        if x.import_sheets and x.area in ('all', 'accounting'):
            sheets = import_sheets(d0, d1)
            if sheets:
                if x.fmt == 'xlsx':
                    w.open_book('import-ready/Accounting import.xlsx')
                for name, head, data in sheets:
                    say(f'Import-ready: {name}')
                    n = w.table('import-ready', name, head, data, beat=lambda c, nm=name: say(f'Import-ready: {nm} – {c:,} rows'))
                    tables, rows = tables + 1, rows + n
                    manifest['tables'].append({'file': 'import-ready', 'table': name, 'rows': n, 'columns': head})
                w.close_book()
        if x.all_data:
            labels = Labels()
            todo = plan(x.area, x.audit_logs)
            book = None
            for i, (app, app_title, m, how, dpath) in enumerate(todo):
                if not m._base_manager.exists():
                    continue
                if x.fmt == 'xlsx' and book != app:
                    w.open_book(f'all-data/{app}.xlsx')
                    book = app
                title = str(m._meta.verbose_name_plural or m.__name__)
                title = title[:1].upper() + title[1:]
                say(f'{app_title}: {title} ({i + 1} of {len(todo)} tables)')
                try:
                    head, data = table_rows(m, how, dpath, d0, d1, labels)
                    n = w.table(f'all-data/{app}', title, head, data, beat=lambda c, t=title: say(f'{app_title}: {t} – {c:,} rows'))
                except Exception as e:   # noqa: BLE001 – one table that cannot be read does not stop the export
                    log.exception('export %s %s', schema, m._meta.label)
                    manifest.setdefault('skipped', []).append({'table': m._meta.label, 'why': str(e)[:200]})
                    continue
                tables, rows = tables + 1, rows + n
                manifest['tables'].append({'file': f'all-data/{app}', 'table': title, 'model': m._meta.label, 'rows': n,
                                           'filter': ('all records' if how != 'period' else f'{dpath} by the end of the period (and not ended before it)' if dpath.split('__')[-1] in SPAN
                                                      else f'{dpath} in the period'), 'columns': head})
            w.close_book()
        files_note = ''
        if x.files:
            nf = _add_files(w, d0, d1, x.area, say)
            files_note = f'files/          {nf:,} attached documents, in a folder per app and record.\n'
            manifest['files'] = nf
        by = ''
        try:
            by = x.made_by.get_full_name() or x.made_by.email if x.made_by_id else ''
        except Exception:   # noqa: BLE001
            pass
        w.text('READ-ME.txt', README.format(company=_company_name(schema), d0=d0.isoformat(), d1=d1.isoformat(), made=timezone.localtime().strftime('%Y-%m-%d %H:%M'),
                                            by=by or '-', area=x.get_area_display(), fmt=x.get_fmt_display(),
                                            one_per=': one workbook per app, a sheet per table' if x.fmt == 'xlsx' else ': a folder per app, a CSV file per table',
                                            files_note=files_note))
        manifest.update(company=_company_name(schema), made=timezone.now().isoformat(), tables_count=tables, rows=rows)
        w.text('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=1, default=str))
        w.close()
        size = os.path.getsize(path)
        name = re.sub(r'[^A-Za-z0-9._-]+', '-', f'ZEO-export-{x.number}-{d0.isoformat()}-to-{d1.isoformat()}').strip('-') + '.zip'
        from django.core.files import File
        MasterFile.objects.filter(model='data_export', object_id=pk).delete()   # a new file replaces the one made before
        with open(path, 'rb') as fh:
            mf = MasterFile(model='data_export', object_id=pk, name=name, size=min(size, 2_147_483_647), uploaded_by_id=x.made_by_id,
                            note=f'{tables} tables, {rows:,} rows')
            mf.file.save(name, File(fh), save=True)
        secs = int(time.time() - t0)
        msg = f'Ready: {tables} tables, {rows:,} rows, {size / 1048576:,.1f} MB in {secs} s. The file is under Files on this record.'
        if manifest.get('skipped'):
            msg += f' {len(manifest["skipped"])} table(s) could not be read (see manifest.json).'
        DataExport.objects.filter(pk=pk).update(status='done', ended_at=timezone.now(), beat=timezone.now(), progress='Done', table_count=tables, rows=rows, size=size,
                                                message=msg, manifest={k: v for k, v in manifest.items() if k != 'tables'} | {
                                                    'tables': [{k: v for k, v in t.items() if k != 'columns'} for t in manifest['tables']]})
        _log(x, rows, size)
        _event(MasterEvent, pk, x.made_by_id, msg)
        _notify(x, True, msg)
    except Exception as e:   # noqa: BLE001
        log.exception('data export %s/%s', schema, pk)
        DataExport.objects.filter(pk=pk).update(status='failed', ended_at=timezone.now(), progress='Stopped', message=f'Stopped: {str(e)[:500]}')
        _notify(x, False, str(e)[:300])
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _add_files(w, d0, d1, area, say):
    """the documents attached to app records (the record's own files) of the area, uploaded up to the end of the period"""
    want = _area_apps(area)
    n = 0
    from zeo.appkit.models import FileBase
    for a in _local_apps():
        if want is not None and a.label not in want:
            continue
        for m in a.get_models():
            if not issubclass(m, FileBase) or m._meta.abstract:
                continue
            try:
                for f in m.objects.all().iterator(chunk_size=500):
                    if f.model == 'data_export':
                        continue
                    try:
                        src = f.file.path
                    except Exception:   # noqa: BLE001 – a storage without local paths
                        continue
                    if os.path.exists(src):
                        w.add_file(src, f'files/{a.label}/{f.model}-{f.object_id}/{f.pk}-{os.path.basename(f.name or src)}')
                        n += 1
                        if n % 50 == 0:
                            say(f'Attached files – {n:,}')
            except Exception:   # noqa: BLE001
                log.exception('export files %s', m._meta.label)
    return n


def _log(x, rows, size):
    try:
        from ZeoAdmin.models import ExportLog
        ExportLog.objects.create(user_id=x.made_by_id, path=f'Masters › Data exports › {x.number}', kind='zip', rows=rows, bytes=size)
    except Exception:   # noqa: BLE001
        log.exception('export log')


def _event(Ev, pk, uid, text):
    try:
        Ev.objects.create(model='data_export', object_id=pk, user_id=uid, text=text[:500])
    except Exception:   # noqa: BLE001
        pass


def _notify(x, ok, msg):
    try:
        from Chatter.models import InboxItem
        if not x.made_by_id:
            return
        InboxItem.objects.create(user_id=x.made_by_id, kind='reminder', model='ZeoMasters.DataExport', object_id=str(x.pk), record_label=x.number,
                                 page=f'/main-sidebar/zeo-masters/r/data_export/{x.pk}',
                                 title=(f'Export ready: {x.number}' if ok else f'Export stopped: {x.number}')[:255], body=msg[:1000], from_name='ZEO')
    except Exception:   # noqa: BLE001
        log.exception('export notice')


def dispatch(schema, pk):
    """the background worker (Celery) when one answers, else a thread of the web server"""
    from .import_jobs import MODE, _local_cache, _worker_alive
    if MODE != 'thread' and not _local_cache() and (MODE == 'celery' or _worker_alive()):
        try:
            from .tasks import run_data_export
            run_data_export.apply_async(args=[schema, pk], retry=False)
            return 'celery'
        except Exception as ex:   # noqa: BLE001
            log.warning('data export %s: no worker (%s) – a thread instead', pk, ex)
    threading.Thread(target=run, args=(schema, pk), name=f'zeo-export-{pk}', daemon=True).start()
    return 'thread'


def stale(x):
    return x.status in ('queued', 'running') and (x.beat is None or (timezone.now() - x.beat).total_seconds() > STALE)
