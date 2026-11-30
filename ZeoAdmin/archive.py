"""v1.105.7 – Settings › Archive and delete: history in two steps (proposal of 29 Nov 2026).

1. Archive (reversible). A kind of history up to a cut-off date – fully paid invoices and bills, closed sales and purchase documents,
   paid payroll runs, attendance punches, expired documents, inactive records with no transactions, change history, system logs.
   The records chosen, with everything that belongs to them (lines, allocations, notes, files on the record), leave the live
   tables and are kept in the company's archive (ArchiveItem) as they were; a ZIP is made at once – data.xlsx (a sheet per table),
   data.json (to restore or load back) and files/ (the documents and attachments). Links from records that stay (a journal line to
   its invoice, a loan instalment to its payslip) are emptied and noted, and put back by Restore. Restore puts everything back
   with the same numbers. Nothing inside the legal lock (financial records 7 years by default; VAT 5; real estate 15), on legal hold
   or still used is taken; what is left out is listed with the reason.
2. Delete (for good, later). After the waiting days, once the ZIP has been downloaded, and approved by a second administrator: the
   archive rows and the files are removed (the ZIP is the only copy), and the tables are compacted at night so the space goes back
   to the disk. Every archive, restore, approval and delete is written to the audit log; the batch itself is never removed.

Business rules stay where they are: this moves storage, it posts nothing – the ledger, stock and payroll figures do not change
(a paid invoice has no open balance; its journal stays in the books)."""
import base64
import datetime as dt
import hashlib
import io
import json
import logging
import os
import zipfile
from collections import defaultdict
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.db import connection, models, transaction
from django.db.models import Q
from django.utils import timezone

log = logging.getLogger(__name__)
LIMIT = 20000          # records chosen per archiving (more: archive again)
ROW_LIMIT = 400000     # rows per archiving with everything that came with them
GENERIC_SKIP = {'Chatter.RecordLog', 'ZeoAdmin.ArchiveItem', 'ZeoAdmin.ArchiveBatch'}


class Refused(Exception):
    pass


def tr(s, *a):
    try:
        from Translations.i18n import tr as _tr
        return _tr(s, *a)
    except Exception:   # noqa: BLE001
        return s.format(*a) if a else s


def _m(label):
    try:
        return apps.get_model(label)
    except (LookupError, ValueError):
        return None


def settings_row():
    from .models import ArchiveSettings
    return ArchiveSettings.get()


def schema():
    return getattr(connection, 'schema_name', 'public')


def today():
    try:
        from zeo.tz import today as _t
        return _t()
    except Exception:   # noqa: BLE001
        return timezone.localdate()


def years_back(n, on=None):
    on = on or today()
    try:
        return on.replace(year=on.year - n)
    except ValueError:
        return on.replace(year=on.year - n, day=28)


# ------------------------------------------------------------------ the kinds of history
def _holds():
    from . import history as H
    return H.holds()


def _log_qs(keys, cut, hold):
    """querysets of the log categories of 1.62.0 (history.py) before the cut-off, legal holds left out"""
    from . import history as H
    out = []
    cutoff = timezone.make_aware(dt.datetime.combine(cut + dt.timedelta(days=1), dt.time.min)) if cut else None
    for k in keys:
        if k not in H.CAT:
            continue
        for src in H._sources(k):
            r = H._qs(src, cutoff, hold)
            if r is not None and r[0] is not None:
                qs = r[0]
                if qs.model._meta.label == 'Chatter.RecordLog':   # the audit lines of archiving and cleaning stay
                    qs = qs.exclude(model__startswith='ZeoAdmin.')
                out.append(qs)
    return out


def _paid_documents(cut, hold, skip=None):
    """fully paid invoices, bills and notes dated on or before the cut-off, with the receipts / payments that settled them – when
    those are dated on or before the cut-off too, reconciled with the bank (or cash, or a bank never reconciled) and settle only
    documents that go with them"""
    D, P, A = _m('ZeoLedger.Document'), _m('ZeoLedger.Payment'), _m('ZeoLedger.Allocation')
    notes = _paid_documents.notes = []   # what is left out, and why (shown with the preview)
    if D is None:
        return []
    skip = skip or {}
    docs = set(D.objects.filter(status='paid', date__lte=cut).exclude(pk__in=[int(x) for x in skip.get('ZeoLedger.Document', ())])
               .values_list('pk', flat=True)[:LIMIT])
    if not docs:
        return []
    allocs = list(A.objects.filter(doc_id__in=docs).values_list('doc_id', 'payment_id'))
    pays = {p for _, p in allocs if p}
    ok_pay = set()
    EL, BS = _m('ZeoLedger.EntryLine'), _m('ZeoLedger.BankStatement')
    reconciling = set(BS.objects.values_list('journal_id', flat=True).distinct()) if BS else set()
    for p in P.objects.filter(pk__in=pays).select_related('journal'):
        if str(p.pk) in skip.get('ZeoLedger.Payment', ()):
            continue
        if p.date > cut or p.status not in ('posted', 'cleared'):
            notes.append({'record': f'ZeoLedger.Payment:{p.pk}', 'reason': tr('payment {0} is after the cut-off or not posted', p.number or p.pk)})
            continue
        j = p.journal
        if j and j.kind == 'bank' and j.pk in reconciling and p.entry_id and EL is not None:
            if EL.objects.filter(entry_id=p.entry_id, account_id=j.account_id, bank_line__isnull=True).exists():
                notes.append({'record': f'ZeoLedger.Payment:{p.pk}', 'reason': tr('payment {0} is not reconciled with the bank yet', p.number or p.pk)})
                continue   # not reconciled with the bank yet
        ok_pay.add(p.pk)
    # a payment may only go when every document it settles goes; a document only when every payment on it goes
    changed = True
    while changed:
        changed = False
        by_pay = defaultdict(set)
        for d, p in A.objects.filter(payment_id__in=ok_pay).values_list('doc_id', 'payment_id'):
            by_pay[p].add(d)
        for p, ds in by_pay.items():
            if p in ok_pay and not ds <= docs:
                ok_pay.discard(p)
                changed = True
        for d, p in allocs:
            if d in docs and p and p not in ok_pay:
                docs.discard(d)
                notes.append({'record': f'ZeoLedger.Document:{d}', 'reason': tr('a payment on it stays')})
                changed = True
    out = [D.objects.filter(pk__in=docs)]
    if ok_pay:
        out.append(P.objects.filter(pk__in=ok_pay))
    return out


def _sales(cut, hold):
    O = _m('ZeoSales.Order')
    return [O.objects.filter(status__in=('closed', 'cancelled', 'lost', 'merged'), date__lte=cut)] if O else []


def _purchase(cut, hold):
    out = []
    O, R, Q_ = _m('ZeoPurchase.Order'), _m('ZeoPurchase.Rfq'), _m('ZeoPurchase.Request')
    if O:
        out.append(O.objects.filter(status__in=('closed', 'cancelled'), date__lte=cut))
    if R:
        out.append(R.objects.filter(status__in=('awarded', 'cancelled'), date__lte=cut))
    if Q_:
        out.append(Q_.objects.filter(status__in=('ordered', 'rejected', 'cancelled'), date__lte=cut))
    return out


def _punches(cut, hold):
    out = []
    end = timezone.make_aware(dt.datetime.combine(cut + dt.timedelta(days=1), dt.time.min))
    P = _m('AttendancePlus.Punch')
    if P:
        out.append(P.objects.filter(ts__lt=end).exclude(employee_id__in=hold['employees']))
    L = _m('calendars.AttendanceLog')
    if L:
        qs = L.objects.filter(timestamp__lt=end)
        try:
            emp_f = next(f.name for f in L._meta.get_field('attendance').related_model._meta.fields if f.name in ('employee', 'emp', 'employee_id', 'emp_id'))
            qs = qs.exclude(**{f'attendance__{emp_f}__in': hold['employees']})
        except Exception:   # noqa: BLE001
            pass
        out.append(qs)
    return out


def _payroll(cut, hold):
    R, PS = _m('PayrollManagement.PayrollRun'), _m('PayrollManagement.Payslip')
    if R is None:
        return []
    qs = R.objects.filter(status='paid').filter(Q(year__lt=cut.year) | Q(year=cut.year, month__lte=cut.month))
    if hold['employees'] and PS is not None:
        emp = next((f.name for f in PS._meta.fields if f.name in ('employee', 'emp', 'emp_id', 'employee_id')), None)
        if emp:
            held = PS.objects.filter(**{f'{emp}__in': hold['employees']}).values_list('payroll_run_id', flat=True)
            qs = qs.exclude(pk__in=held)
    return [qs]


def _dms(cut, hold):
    D = _m('ZeoDocs.Document')
    if D is None:
        return []
    t = today()
    qs = D.objects.filter(status__in=('expired', 'superseded', 'obsolete', 'archived', 'disposed'), legal_hold=False) \
        .filter(Q(expiry_date__lte=cut) | Q(expiry_date__isnull=True, updated_at__date__lte=cut)) \
        .filter(Q(retention_until__isnull=True) | Q(retention_until__lte=t))
    if hold['employees']:
        qs = qs.exclude(employee_id__in=hold['employees'])
    return [qs]


def _emp_docs(cut, hold):
    E = _m('EmpManagement.Emp_Documents')
    if E is None:
        return []
    qs = E.objects.filter(emp_doc_expiry_date__lte=cut).exclude(emp_id__in=hold['employees'])
    newer = E.objects.filter(emp_id=models.OuterRef('emp_id'), document_type=models.OuterRef('document_type'),
                             emp_doc_expiry_date__gt=models.OuterRef('emp_doc_expiry_date'))
    emp_m = E._meta.get_field('emp_id').related_model
    left = Q(pk__in=[])
    fields = {x.name: x for x in emp_m._meta.fields}
    for f in ('emp_status', 'is_active', 'emp_active'):
        if f in fields:
            left = Q(**{f'emp_id__{f}': False}) if isinstance(fields[f], models.BooleanField) \
                else ~Q(**{f'emp_id__{f}__in': ('active', 'Active', 'probation')})
            break
    return [qs.filter(Q(is_active=False) | left | Q(models.Exists(newer)))]


def _inactive(cut, hold):
    """customers / suppliers archived and items made inactive that no transaction uses"""
    out = []
    try:
        from DataTools.usage import usage
    except Exception:   # noqa: BLE001
        return out
    for label, flt in (('ZeoMasters.Partner', Q(status='archived')), ('ZeoMasters.Product', Q(is_active=False))):
        M = _m(label)
        if M is None:
            continue
        ids = []
        for o in M.objects.filter(flt)[:LIMIT]:
            try:
                if not usage(o)[0]:
                    ids.append(o.pk)
            except Exception:   # noqa: BLE001
                continue
        out.append(M.objects.filter(pk__in=ids))
    return out


# key: (group, label, description, lock: legal | audit | noise | none, roots(cut, hold) → [querysets], amount field of the roots)
KINDS = {
    'paid_documents': ('Receivables and payables', 'Fully paid invoices, bills and notes',
                       'With their lines, allocations and the receipts / payments that settled them (bank-reconciled). Their journals stay '
                       'in the books: statements, ageing and the trial balance do not change.', 'legal', _paid_documents, 'total'),
    'sales_closed': ('Sales and Purchase', 'Closed, cancelled and lost sales documents',
                     'Quotations and orders with their lines, deliveries, invoice links and commissions. Invoices stay in Accounting.', 'legal', _sales, 'total'),
    'purchase_closed': ('Sales and Purchase', 'Closed purchase orders, RFQs and requests',
                        'With their lines, receipts and bill links, quotes. Bills stay in Accounting.', 'legal', _purchase, 'total'),
    'payroll_runs': ('HR and attendance', 'Paid payroll runs',
                     'Payroll runs marked paid, with their payslips, components and approvals (the Excel has every line). Loans, leave and '
                     'end of service keep their totals.', 'legal', _payroll, None),
    'attendance_punches': ('HR and attendance', 'Attendance punches',
                           'Raw punches of devices, kiosks and the app; the daily attendance (hours, late, overtime) stays.', 'audit', _punches, None),
    'dms_documents': ('Documents', 'Expired, superseded, obsolete or archived documents',
                      'Document Center documents with their versions and files, past their retention date and not on legal hold.', 'none', _dms, None),
    'employee_documents': ('Documents', 'Expired employee documents',
                           'Passports, visas, IDs … expired: of people who left, made inactive, or replaced by a newer one.', 'none', _emp_docs, None),
    'inactive_records': ('Inactive records', 'Archived customers / suppliers and inactive items with no transactions',
                         'Only records no transaction uses, with their addresses, banks and prices.', 'none', _inactive, None),
    'record_history': ('System logs', 'Change history and audit logs',
                       'Who changed what, and the approval / configuration audit (the "view as" log stays).', 'audit',
                       lambda cut, hold: _log_qs(('record_log', 'approval_audit'), cut, hold), None),
    'system_logs': ('System logs', 'Read inbox and notifications, message, webhook, automation, import and export logs',
                    'The system noise of Settings › History retention, archived instead of removed.', 'noise',
                    lambda cut, hold: _log_qs(('inbox', 'notifications', 'messages', 'webhooks_ok', 'webhooks_failed', 'automation', 'imports',
                                               'exports'), cut, hold), None),
}


def latest_cut(kind, s=None):
    """the latest cut-off the lock allows"""
    s = s or settings_row()
    lock = KINDS[kind][3]
    t = today()
    if lock == 'legal':
        return years_back(s.lock_years, t)
    if lock == 'audit':
        return t - dt.timedelta(days=s.audit_days)
    if lock == 'noise':
        return t - dt.timedelta(days=7)
    return t


# ------------------------------------------------------------------ the plan: the records and everything that belongs to them
def _key(m):
    return f'{m._meta.app_label}.{m._meta.model_name}'


def _generic_models():
    """models that hang on a record by (model, object_id): notes, activities, followers, tags, field values, files"""
    out = []
    for m in apps.get_models():
        if m._meta.label in GENERIC_SKIP or m._meta.proxy:
            continue
        names = {f.name for f in m._meta.fields}
        if {'model', 'object_id'} <= names:
            out.append(m)
    return out


def _kit_kinds():
    """{model class: [(file model, register kind)]} of the app kit registers (their files: model = the register kind)"""
    out = defaultdict(list)
    try:
        from zeo.appkit.engine import REGISTRY
        for a in REGISTRY.values():
            fm = getattr(a, 'file_model', None)
            for r in a.regs.values():
                if fm is not None:
                    out[r.model].append((fm, r.kind))
    except Exception:   # noqa: BLE001
        pass
    return out


class Plan:
    def __init__(self):
        self.objs = defaultdict(dict)       # model → {pk: instance}
        self.origin = {}                    # (label, pk) → root key
        self.roots = []                     # [(model, pk)]
        self.updates = []                   # [label, attname, pk, value]
        self.blocked = {}                   # root key → reason

    def add(self, obj, root):
        m = type(obj)
        if obj.pk in self.objs[m]:
            return False
        self.objs[m][obj.pk] = obj
        self.origin[(m._meta.label, str(obj.pk))] = root
        return True

    def rows(self):
        return sum(len(v) for v in self.objs.values())


def _reverse_relations(m):
    for f in m._meta.get_fields(include_hidden=True):
        if f.auto_created and not f.concrete and (f.one_to_many or f.one_to_one) and getattr(f, 'field', None) is not None:
            yield f
    for f in m._meta.get_fields(include_hidden=True):   # many-to-many: the rows of the link table
        if f.many_to_many:
            through = f.remote_field.through if f.concrete else f.through
            if through is None:
                continue
            for tf in through._meta.fields:
                if tf.is_relation and tf.related_model is m:
                    yield ('through', through, tf)


def build_plan(querysets):
    """the records of the querysets and, recursively, what belongs to them (CASCADE relations, link tables, notes and files on the
    record); links from rows that stay (SET_NULL) are noted for Restore; a record that something kept still protects is left out"""
    from django.db.models import CASCADE, PROTECT, RESTRICT, SET_DEFAULT, SET_NULL, DO_NOTHING
    p = Plan()
    n = 0
    for qs in querysets:
        for o in qs.iterator() if hasattr(qs, 'iterator') else qs:
            if n >= LIMIT:
                break
            rk = f'{o._meta.label}:{o.pk}'
            if p.add(o, rk):
                p.roots.append((type(o), o.pk))
                n += 1
    generic = _generic_models()
    kit = _kit_kinds()
    guard = []      # (model, field name, pks) whose rows must all go
    nulls = []      # (model, field, pks) to empty on the rows that stay
    queue = [(m, list(objs.keys())) for m, objs in list(p.objs.items())]
    while queue:
        m, pks = queue.pop()
        if not pks:
            continue
        if p.rows() > ROW_LIMIT:
            raise Refused(tr('Too much at once ({0} rows) – choose an earlier cut-off date.', p.rows()))
        for chunk in [pks[i:i + 2000] for i in range(0, len(pks), 2000)]:
            new = defaultdict(list)
            for rel in _reverse_relations(m):
                if isinstance(rel, tuple):
                    _, through, tf = rel
                    for row in through._base_manager.filter(**{f'{tf.attname}__in': chunk}):
                        src = getattr(row, tf.attname)
                        if p.add(row, p.origin.get((m._meta.label, str(src)))):
                            new[through].append(row.pk)
                    continue
                rm, fld = rel.related_model, rel.field
                od = rel.on_delete
                if od is CASCADE:
                    for row in rm._base_manager.filter(**{f'{fld.name}__in': chunk}):
                        if p.add(row, p.origin.get((m._meta.label, str(getattr(row, fld.attname))))):
                            new[rm].append(row.pk)
                elif od in (SET_NULL, SET_DEFAULT):
                    nulls.append((rm, fld, chunk))
                elif od in (PROTECT, RESTRICT, DO_NOTHING):
                    guard.append((rm, fld, chunk))
            key = _key(m)
            for gm in generic:
                for row in gm._base_manager.filter(model=key, object_id__in=[str(x) for x in chunk]):
                    if p.add(row, p.origin.get((m._meta.label, str(row.object_id)))):
                        new[gm].append(row.pk)
            for fm, kind in kit.get(m, ()):
                for row in fm._base_manager.filter(model=kind, object_id__in=[str(x) for x in chunk]):
                    if p.add(row, p.origin.get((m._meta.label, str(row.object_id)))):
                        new[fm].append(row.pk)
            queue += [(k, v) for k, v in new.items()]
    # rows that stay and protect something chosen: their root is left out
    for rm, fld, pks in guard:
        inplan = set(p.objs.get(rm, {}).keys())
        for pk, ref in rm._base_manager.filter(**{f'{fld.name}__in': pks}).values_list('pk', fld.attname):
            if pk in inplan:
                continue
            tm = fld.related_model
            root = p.origin.get((tm._meta.label, str(ref)))
            if root and root not in p.blocked:
                p.blocked[root] = tr('used by {0} {1} that stays', rm._meta.verbose_name, pk)
    for rm, fld, pks in nulls:
        inplan = set(p.objs.get(rm, {}).keys())
        for pk, ref in rm._base_manager.filter(**{f'{fld.name}__in': pks}).values_list('pk', fld.attname):
            if pk not in inplan:
                p.updates.append([rm._meta.label, fld.attname, _jsonable(pk), _jsonable(ref)])
    return p


def plan_for(kind, cut):
    """the plan without the roots something kept protects (built again until nothing is blocked)"""
    hold = _holds()
    if hold['company'] and KINDS[kind][3] in ('legal', 'audit'):
        raise Refused(tr('The whole company is on legal hold – nothing is archived.'))
    fn = KINDS[kind][4]
    qsets = fn(cut, hold)
    skipped = list(getattr(fn, 'notes', None) or [])
    done = defaultdict(set)
    for _ in range(6):
        p = build_plan(qsets)
        if not p.blocked:
            p.skipped = skipped
            return p
        skipped += [{'record': k, 'reason': v} for k, v in p.blocked.items()]
        bad = defaultdict(set)
        for k in p.blocked:
            label, pk = k.split(':', 1)
            bad[label].add(pk)
        if kind == 'paid_documents':   # the pairing of documents and payments is worked out again without them
            for k, v in bad.items():
                done[k] |= v
            qsets = fn(cut, hold, skip=done)
            seen = {x['record'] for x in skipped}
            skipped += [x for x in (getattr(fn, 'notes', None) or []) if x['record'] not in seen]
        else:
            qsets = [qs.exclude(pk__in=list(bad.get(qs.model._meta.label, ()))) for qs in qsets]
    raise Refused(tr('These records are tied to others that stay – nothing could be archived.'))


# ------------------------------------------------------------------ rows as JSON and back
def _jsonable(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, memoryview)):
        return 'b64:' + base64.b64encode(bytes(v)).decode()
    if hasattr(v, 'name') and hasattr(v, 'storage'):   # a file
        return v.name or ''
    if isinstance(v, (dict, list)):
        return v
    return str(v)


def row_data(o):
    return {f.attname: _jsonable(getattr(o, f.attname)) for f in o._meta.concrete_fields}


def _value(f, v):
    if v is None:
        return None
    if isinstance(f, (models.JSONField,)):
        return v
    if isinstance(v, str) and v.startswith('b64:') and isinstance(f, models.BinaryField):
        return base64.b64decode(v[4:])
    if isinstance(f, models.FileField):
        return v
    try:
        return f.to_python(v)
    except Exception:   # noqa: BLE001
        return v


def instance(model, data):
    kw = {}
    for f in model._meta.concrete_fields:
        if f.attname in data:
            kw[f.attname] = _value(f, data[f.attname])
    return model(**kw)


def _title(o):
    try:
        s = str(o)
    except Exception:   # noqa: BLE001
        s = ''
    if not s or s.endswith(f'object ({o.pk})'):   # no name of its own: the kind, the number and the date
        d = _date(o)
        s = f'{str(o._meta.verbose_name).capitalize()} {o.pk}' + (f' – {d:%d/%m/%Y}' if d else '')
    return s[:255]


def _plural(m):
    v, one = str(m._meta.verbose_name_plural), str(m._meta.verbose_name)
    if v == one + 's' and one.endswith(('ch', 'sh', 'x', 'ss')):
        return one + 'es'
    return v


def _date(o):
    for n in ('date', 'disposal_date', 'ts', 'at', 'created_at', 'timestamp'):
        v = getattr(o, n, None)
        if isinstance(v, dt.datetime):
            return v.date()
        if isinstance(v, dt.date):
            return v
    return None


def _files(o):
    out = []
    for f in o._meta.concrete_fields:
        if isinstance(f, models.FileField):
            v = getattr(o, f.attname)
            if v and getattr(v, 'name', ''):
                out.append(v.name)
    return out


# ------------------------------------------------------------------ sizes
def _table_bytes(tables):
    tot = 0
    with connection.cursor() as cur:
        for t in tables:
            try:
                cur.execute('SELECT pg_total_relation_size(%s::regclass)', [f'"{t}"'])
                tot += cur.fetchone()[0] or 0
            except Exception:   # noqa: BLE001
                pass
    return tot


# ------------------------------------------------------------------ preview, archive, restore, approve, delete, compact
def check_cut(kind, cut):
    if kind not in KINDS:
        raise Refused(tr('Choose what to archive.'))
    if cut is None:
        raise Refused(tr('Choose the cut-off date.'))
    last = latest_cut(kind)
    if cut > last:
        lock = KINDS[kind][3]
        why = (tr('financial records are kept {0} years', settings_row().lock_years) if lock == 'legal' else
               tr('change history and punches are kept {0} days', settings_row().audit_days) if lock == 'audit' else tr('logs are kept at least 7 days'))
        raise Refused(tr('The cut-off can be {0} at the latest – {1}.', last.strftime('%d/%m/%Y'), why))


def preview(kind, cut):
    check_cut(kind, cut)
    p = plan_for(kind, cut)
    counts = {m._meta.label: len(v) for m, v in p.objs.items() if v}
    amt = Decimal(0)
    af = KINDS[kind][5]
    if af:
        for m, pk in p.roots:
            v = getattr(p.objs[m][pk], af, None)
            if v is not None:
                amt += Decimal(v)
    files = sum(len(_files(o)) for objs in p.objs.values() for o in objs.values())
    roots_by = defaultdict(int)
    for m, _ in p.roots:
        roots_by[_plural(m)] += 1
    tables = sorted({m._meta.db_table for m in p.objs})
    return {'kind': kind, 'cut_off': cut.isoformat(), 'records': len(p.roots), 'by_type': dict(roots_by), 'rows': p.rows(), 'tables': counts,
            'files': files, 'amount': float(amt), 'skipped': len(getattr(p, 'skipped', [])), 'skipped_sample': getattr(p, 'skipped', [])[:20],
            'links_emptied': len(p.updates), 'more': len(p.roots) >= LIMIT, 'size_now': _table_bytes(tables)}


def _next_number():
    from .models import ArchiveBatch
    n = ArchiveBatch.objects.count() + 1
    while ArchiveBatch.objects.filter(number=f'ARC-{n:05d}').exists():
        n += 1
    return f'ARC-{n:05d}'


def _audit(text, user=None, pk=0):
    """a permanent audit-log line (RecordLog, model ZeoAdmin.archivebatch – left out of every archiving and cleaning)"""
    try:
        from Chatter.models import RecordLog
        RecordLog.objects.create(model='ZeoAdmin.archivebatch', object_id=str(pk), record_label='Archive and delete', action='updated',
                                 changes={'archive': {'label': 'Archive', 'old': '', 'new': text[:2000]}},
                                 user=user, user_name=((user.get_full_name() or user.username) if user else 'ZEO Books')[:150])
    except Exception:   # noqa: BLE001
        log.exception('archive audit line')


def archive(kind, cut, user=None, note=''):
    from .models import ArchiveBatch, ArchiveItem
    check_cut(kind, cut)
    p = plan_for(kind, cut)
    if not p.roots:
        raise Refused(tr('Nothing to archive up to {0}.', cut.strftime('%d/%m/%Y')))
    tables = sorted({m._meta.db_table for m in p.objs})
    size_before = _table_bytes(tables)
    roots = {(m._meta.label, str(pk)) for m, pk in p.roots}
    af = KINDS[kind][5]
    amt = sum((Decimal(getattr(p.objs[m][pk], af, 0) or 0) for m, pk in p.roots), Decimal(0)) if af else Decimal(0)
    with transaction.atomic():
        b = ArchiveBatch.objects.create(number=_next_number(), kind=kind, label=KINDS[kind][1], cut_off=cut, archived_by=user, note=note[:300],
                                        counts={m._meta.label: len(v) for m, v in p.objs.items() if v}, roots=len(p.roots), rows=p.rows(),
                                        amount=amt, skipped=getattr(p, 'skipped', [])[:500], field_updates=p.updates, tables=tables,
                                        size_before=size_before)
        items, nfiles = [], 0
        for m, objs in p.objs.items():
            for pk, o in objs.items():
                nfiles += len(_files(o))
                items.append(ArchiveItem(batch=b, model=m._meta.label, pk_value=str(pk), root=(m._meta.label, str(pk)) in roots, title=_title(o),
                                         date=_date(o), data=row_data(o)))
                if len(items) >= 2000:
                    ArchiveItem.objects.bulk_create(items)
                    items = []
        ArchiveItem.objects.bulk_create(items)
        for label, att, pk, _ in p.updates:   # links from records that stay
            M = _m(label)
            M._base_manager.filter(pk=pk).update(**{att: None})
        for m, objs in p.objs.items():   # out of the live tables (no business signals: storage only)
            ids = list(objs.keys())
            for i in range(0, len(ids), 2000):
                m._base_manager.filter(pk__in=ids[i:i + 2000])._raw_delete(m._base_manager.db)
        b.files = nfiles
        write_file(b)
        b.save()
    _audit(f'{b.number}: {b.roots} {b.label.lower()} up to {cut:%d/%m/%Y} archived ({b.rows} rows, {b.files} files)', user, b.pk)
    return b


def _media_root():
    return getattr(settings, 'MEDIA_ROOT', '') or os.path.join(os.getcwd(), 'media')


def write_file(b):
    """the ZIP: data.xlsx (Summary + a sheet per table), data.json (restore / load back), files/ (the documents and attachments)"""
    import openpyxl
    from openpyxl.utils import get_column_letter
    from .models import ArchiveItem
    folder = os.path.join(_media_root(), 'archives', schema())
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f'{b.number}.zip')
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet('Summary')
    for r in (['Archive', b.number], ['What', b.label], ['Cut-off', b.cut_off.isoformat() if b.cut_off else ''], ['Company', schema()],
              ['Archived at', timezone.localtime(b.archived_at).strftime('%d/%m/%Y %H:%M') if b.archived_at else ''], ['Records', b.roots],
              ['Rows', b.rows], ['Amount', float(b.amount)], [], ['Table', 'Rows']):
        ws.append(r)
    for k, v in sorted((b.counts or {}).items()):
        ws.append([k, v])
    data = {'format': 'zeo-archive-1', 'number': b.number, 'kind': b.kind, 'label': b.label, 'cut_off': b.cut_off.isoformat() if b.cut_off else None,
            'company': schema(), 'field_updates': b.field_updates, 'items': []}
    used_names = set()
    files = []
    by_model = defaultdict(list)
    for it in ArchiveItem.objects.filter(batch=b).order_by('model', 'id').iterator():
        by_model[it.model].append(it)
        data['items'].append({'model': it.model, 'pk': it.pk_value, 'root': it.root, 'title': it.title, 'date': it.date.isoformat() if it.date else None,
                              'data': it.data})
    for label, its in sorted(by_model.items()):
        name = label.split('.', 1)[-1][:28] or 'Sheet'
        base, k = name, 1
        while name.lower() in used_names:
            k += 1
            name = f'{base[:26]}{k}'
        used_names.add(name.lower())
        sh = wb.create_sheet(name)
        cols = list(its[0].data.keys()) if its else []
        sh.append(['(table)', label])
        sh.append(cols)
        M = _m(label)
        ffields = {f.attname for f in (M._meta.concrete_fields if M else []) if isinstance(f, models.FileField)}
        for it in its:
            sh.append([json.dumps(it.data.get(c), ensure_ascii=False) if isinstance(it.data.get(c), (dict, list)) else it.data.get(c) for c in cols])
            for c in ffields:
                if it.data.get(c):
                    files.append((label, it.pk_value, it.data[c]))
    xbuf = io.BytesIO()
    wb.save(xbuf)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('data.xlsx', xbuf.getvalue())
        z.writestr('data.json', json.dumps(data, ensure_ascii=False, default=str))
        z.writestr('README.txt', f'ZEO Books archive {b.number} – {b.label} up to {b.cut_off}.\n'
                                 'data.xlsx: a sheet per table (the first row of a sheet names the table).\n'
                                 'data.json: every row as it was – Settings › Archive and delete › Load an archive file shows it again.\n'
                                 'files/: the documents and attachments of the records, by table and record.\n')
        root = _media_root()
        for label, pk, name in files:
            src = os.path.join(root, name)
            if os.path.isfile(src):
                z.write(src, f'files/{label}/{pk}/{os.path.basename(name)}')
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    b.file_path, b.file_size, b.sha256 = path, os.path.getsize(path), h.hexdigest()
    return path


def mark_downloaded(b, user):
    if not b.downloaded_at:
        b.downloaded_at, b.downloaded_by = timezone.now(), user
        b.save(update_fields=['downloaded_at', 'downloaded_by'])


def restore(b, user=None):
    from .models import ArchiveItem
    if b.status not in ('archived', 'approved'):
        raise Refused(tr('Only an archive not yet deleted can be restored.'))
    by_model = defaultdict(list)
    for it in ArchiveItem.objects.filter(batch=b).iterator():
        by_model[it.model].append(it)
    from django.db import IntegrityError
    try:
        with transaction.atomic():
            for label, its in by_model.items():
                M = _m(label)
                if M is None:
                    raise Refused(tr('{0} is no longer in this version – the archive cannot be restored.', label))
                objs = [instance(M, it.data) for it in its]
                for i in range(0, len(objs), 1000):
                    M._base_manager.bulk_create(objs[i:i + 1000])
            for label, att, pk, val in b.field_updates or []:
                M = _m(label)
                if M is not None:
                    M._base_manager.filter(pk=pk).update(**{att: val})
            ArchiveItem.objects.filter(batch=b).delete()
            b.status, b.restored_by, b.restored_at = 'restored', user, timezone.now()
            b.save()
    except IntegrityError as e:
        raise Refused(tr('A record with the same number was entered meanwhile – the archive cannot be restored ({0}).', str(e).split('\n')[0][:200]))
    _audit(f'{b.number}: restored ({b.rows} rows back)', user, b.pk)
    return b


def approve(b, user):
    s = settings_row()
    if b.status != 'archived':
        raise Refused(tr('Only an archive waiting to be deleted can be approved.'))
    if b.archived_by_id and getattr(user, 'pk', None) == b.archived_by_id:
        raise Refused(tr('A second administrator approves the delete – not the one who archived it.'))
    if not b.downloaded_at:
        raise Refused(tr('Download the archive file first – after the delete it is the only copy.'))
    ready = b.archived_at + dt.timedelta(days=s.wait_days)
    if timezone.now() < ready:
        raise Refused(tr('The delete can be approved from {0} ({1} days after archiving).', timezone.localtime(ready).strftime('%d/%m/%Y'), s.wait_days))
    b.status, b.approved_by, b.approved_at = 'approved', user, timezone.now()
    b.save()
    _audit(f'{b.number}: delete approved', user, b.pk)
    return b


def delete(b, user=None):
    from .models import ArchiveItem
    if b.status != 'approved':
        raise Refused(tr('The delete is approved by a second administrator first.'))
    root = _media_root()
    gone = 0
    for it in ArchiveItem.objects.filter(batch=b).iterator():
        M = _m(it.model)
        if M is None:
            continue
        for f in M._meta.concrete_fields:
            if isinstance(f, models.FileField) and it.data.get(f.attname):
                pth = os.path.join(root, it.data[f.attname])
                if os.path.isfile(pth) and not M._base_manager.filter(**{f.attname: it.data[f.attname]}).exists():
                    try:
                        os.remove(pth)
                        gone += 1
                    except OSError:
                        pass
    with transaction.atomic():
        ArchiveItem.objects.filter(batch=b).delete()
        b.status, b.deleted_by, b.deleted_at = 'deleted', user, timezone.now()
        b.save()
    _audit(f'{b.number}: deleted for good ({b.rows} rows, {gone} files); the ZIP {os.path.basename(b.file_path)} is the only copy', user, b.pk)
    return b


def compact(batches=None):
    """VACUUM FULL of the tables rows left (and the archive's own), outside any transaction – at night; → bytes given back"""
    from .models import ArchiveBatch, ArchiveItem
    qs = batches if batches is not None else ArchiveBatch.objects.filter(status='deleted', compacted_at__isnull=True)
    todo = list(qs)
    if not todo:
        return 0
    tables = sorted({t for b in todo for t in (b.tables or [])} | {ArchiveItem._meta.db_table})
    before = _table_bytes(tables)
    with connection.cursor() as cur:
        for t in tables:
            try:
                cur.execute(f'VACUUM (FULL, ANALYZE) "{t}"')
            except Exception:   # noqa: BLE001
                log.info('vacuum %s', t, exc_info=True)
    after = _table_bytes(tables)
    now = timezone.now()
    for b in todo:
        b.size_after, b.compacted_at = _table_bytes(b.tables or []), now
        b.save(update_fields=['size_after', 'compacted_at'])
    return max(before - after, 0)


def load(file_obj, user=None):
    """an archive ZIP loaded back, read-only (an audit after the delete)"""
    from .models import ArchiveBatch, ArchiveItem
    try:
        z = zipfile.ZipFile(file_obj)
        data = json.loads(z.read('data.json'))
    except Exception:   # noqa: BLE001
        raise Refused(tr('This is not a ZEO Books archive file (data.json is missing).'))
    if data.get('format') != 'zeo-archive-1':
        raise Refused(tr('This is not a ZEO Books archive file.'))
    with transaction.atomic():
        b = ArchiveBatch.objects.create(number=_next_number(), kind=data.get('kind') or '', label=(data.get('label') or '') + f' – loaded from {data.get("number")}',
                                        cut_off=dt.date.fromisoformat(data['cut_off']) if data.get('cut_off') else None, status='loaded', archived_by=user,
                                        note=f'Loaded from {data.get("number")} of {data.get("company")}'[:300])
        items = [ArchiveItem(batch=b, model=x['model'], pk_value=str(x['pk']), root=bool(x.get('root')), title=(x.get('title') or '')[:255],
                             date=dt.date.fromisoformat(x['date']) if x.get('date') else None, data=x.get('data') or {}) for x in data.get('items') or []]
        ArchiveItem.objects.bulk_create(items, batch_size=2000)
        counts = defaultdict(int)
        for it in items:
            counts[it.model] += 1
        b.counts, b.rows, b.roots = dict(counts), len(items), sum(1 for it in items if it.root)
        b.save()
    _audit(f'{b.number}: archive file {data.get("number")} loaded for viewing ({b.rows} rows)', user, b.pk)
    return b


def batch_json(b):
    s = settings_row()
    ready = b.archived_at + dt.timedelta(days=s.wait_days) if b.archived_at else None
    who = lambda u: (u.get_full_name() or u.email or u.username) if u else ''   # noqa: E731
    return {'id': b.pk, 'number': b.number, 'kind': b.kind, 'label': b.label, 'cut_off': b.cut_off.isoformat() if b.cut_off else None,
            'status': b.status, 'status_label': dict(b.STATUS).get(b.status, b.status), 'records': b.roots, 'rows': b.rows, 'files': b.files,
            'amount': float(b.amount), 'counts': b.counts, 'skipped': len(b.skipped or []), 'skipped_sample': (b.skipped or [])[:20],
            'file': os.path.basename(b.file_path) if b.file_path else '', 'file_size': b.file_size, 'sha256': b.sha256,
            'downloaded_at': b.downloaded_at.isoformat() if b.downloaded_at else None, 'archived_at': b.archived_at.isoformat() if b.archived_at else None,
            'archived_by': who(b.archived_by), 'approved_by': who(b.approved_by), 'deleted_at': b.deleted_at.isoformat() if b.deleted_at else None,
            'delete_from': ready.isoformat() if ready else None, 'size_before': b.size_before, 'size_after': b.size_after,
            'compacted_at': b.compacted_at.isoformat() if b.compacted_at else None, 'note': b.note}


def overview():
    from .models import ArchiveBatch
    s = settings_row()
    kinds = []
    for k, (group, label, desc, lock, _, _a) in KINDS.items():
        try:
            last = latest_cut(k, s)
        except Exception:   # noqa: BLE001
            last = None
        kinds.append({'key': k, 'group': group, 'label': label, 'description': desc, 'lock': lock, 'latest_cut': last.isoformat() if last else None})
    return {'kinds': kinds, 'settings': {'lock_years': s.lock_years, 'audit_days': s.audit_days, 'wait_days': s.wait_days, 'compact_nightly': s.compact_nightly},
            'batches': [batch_json(b) for b in ArchiveBatch.objects.select_related('archived_by', 'approved_by')[:50]]}


def save_settings(data, user=None):
    s = settings_row()
    if 'lock_years' in data:
        v = int(data['lock_years'])
        if v < 5:
            raise Refused(tr('Financial records are kept at least 5 years (UAE VAT); corporate tax asks 7, real estate 15.'))
        s.lock_years = v
    if 'audit_days' in data:
        v = int(data['audit_days'])
        if v < 365:
            raise Refused(tr('Change history and punches are kept at least 365 days.'))
        s.audit_days = v
    if 'wait_days' in data:
        v = int(data['wait_days'])
        if v < 7:
            raise Refused(tr('Wait at least 7 days between archiving and deleting.'))
        s.wait_days = v
    if 'compact_nightly' in data:
        s.compact_nightly = str(data['compact_nightly']).lower() in ('1', 'true')
    s.updated_by = user
    s.save()
    return s


def items_json(b, model=None, q='', page=1, size=50):
    from .models import ArchiveItem
    qs = ArchiveItem.objects.filter(batch=b)
    if model:
        qs = qs.filter(model=model)
    else:
        qs = qs.filter(root=True)
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(pk_value=q))
    total = qs.count()
    rows = [{'id': it.pk, 'model': it.model, 'pk': it.pk_value, 'title': it.title, 'date': it.date.isoformat() if it.date else None, 'data': it.data}
            for it in qs.order_by('model', 'id')[(page - 1) * size: page * size]]
    return {'total': total, 'page': page, 'rows': rows, 'models': sorted((b.counts or {}).keys())}
