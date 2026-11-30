"""v1.105.0 – the help workbooks of the demo data, made from a demo company built with ZEO_DEMO_RECORD (python manage.py
make_demo_data --all-apps with that variable set keeps the workbook it loaded and the journal of the screen fillers):

  upload(...)    the upload workbook: the demo workbook of the company (company core, HR, payroll, the ERP flows) with the records
                 of every other screen as action rows – the same records made again through the same screens in a new company, the
                 links between them as references ({ref:…}) or looked up by code / name ({q:…}), each taken through the same
                 workflow steps. Loaded by Settings › Data workbook (or python manage.py load_workbook).
  transactions(...)  every screen with its records as people read them: the fields by their labels, links by name, the steps.
  guide(...)     the manual setup, step by step: the order of the screens, what to fill (mandatory first), an example, the buttons
                 and what you see after.

python manage.py demo_help_workbooks --schema <demo company> --record <folder> --out <folder> --level simple|heavy
"""
import datetime
import json
import os
import re
from decimal import Decimal

APP_TITLE = {'zeo-ledger': 'Accounting', 'zeo-sales': 'Sales', 'zeo-purchase': 'Purchase', 'zeo-inventory': 'Inventory', 'zeo-masters': 'Masters',
             'zeo-crm': 'CRM', 'zeo-assets': 'Assets', 'zeo-maintenance': 'Maintenance', 'zeo-property': 'Property', 'zeo-manufacturing': 'Manufacturing',
             'zeo-job-costing': 'Job Costing', 'zeo-pos': 'POS', 'zeo-garage': 'Garage', 'zeo-hr': 'HR services', 'zeo-people': 'People',
             'zeo-hse': 'HSE', 'zeo-projects': 'Projects', 'learning': 'Learning', 'learning-plus': 'Learning', 'performance': 'Performance',
             'shift-planner': 'Shift planner', 'zeo-flow': 'Workflows', 'self-service': 'Self-service', 'hr-actions': 'HR actions'}
NATURAL = ('code', 'emp_code', 'branch_code', 'username', 'name', 'title', 'dept_name', 'desgntn_job_title', 'ctgry_title', 'type_name',
           'subject', 'reference', 'plate', 'vin', 'serial_no', 'email', 'number')
_NK = {}


def _load_screens():
    """every app's screens registered (a command / background process may not have imported them yet)"""
    from django.urls import get_resolver
    get_resolver().url_patterns


def _model(label):
    from django.apps import apps
    try:
        return apps.get_model(label) if label else None
    except (LookupError, ValueError):
        return None


_PM = {}


def model_of_path(path):
    """the model behind an API path (the journal of a REST screen whose view names no queryset)"""
    base = re.sub(r'/\d+/.*$', '/', path.split('?')[0])
    if base in _PM:
        return _PM[base]
    m = None
    try:
        from django.urls import resolve
        v = resolve(base)
        cls = getattr(v.func, 'cls', None) or getattr(v.func, 'view_class', None)
        qs = getattr(cls, 'queryset', None)
        m = qs.model if qs is not None else None
        if m is None:
            ser = getattr(cls, 'serializer_class', None)
            m = getattr(getattr(ser, 'Meta', None), 'model', None)
    except Exception:   # noqa: BLE001
        m = None
    _PM[base] = m
    return m


def _label(name):
    """a screen / field name as people read it: TrainingBudget → Training budget, department_id → Department"""
    n = re.sub(r'_id$', '', str(name))
    n = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', n).replace('_', ' ').strip()
    return n[:1].upper() + n[1:].lower() if n else str(name)


def _field(model, name):
    if model is None:
        return None
    try:
        return model._meta.get_field(name)
    except Exception:   # noqa: BLE001
        if name.endswith('_id'):
            try:
                return model._meta.get_field(name[:-3])
            except Exception:   # noqa: BLE001
                return None
    return None


def _nk_fields(model):
    """the text fields that may find one record of the model in another company, best first"""
    lab = model._meta.label
    if lab in _NK:
        return _NK[lab]
    from django.db import models as M
    names = {f.name: f for f in model._meta.fields}
    text = (M.CharField, M.SlugField, M.EmailField)
    # the record's number first: the screens of the other apps rename the shared masters (a Property vendor names its partner, a
    # spare part recodes its item) while the numbers come out the same when the same rows are made in the same order
    out = ['number'] if isinstance(names.get('number'), text) else []
    out += [n for n in NATURAL if n != 'number' and isinstance(names.get(n), text)]
    out += [f.name for f in model._meta.fields if f.unique and not f.primary_key and isinstance(f, text) and f.name not in out]
    _NK[lab] = out
    return out


def natural_q(model, pk):
    """{q:App.Model?field=value} of a record that the journal did not make (the company core, the ERP flows of the workbook)"""
    from django.contrib.auth import get_user_model
    if model._meta.concrete_model is get_user_model():   # a login: {user:…} finds this company's own (FRC-001.<company> when taken)
        from django.db import connection
        un = get_user_model().objects.filter(pk=pk).values_list('username', flat=True).first()
        if not un:
            return None
        su = get_user_model().objects.filter(pk=pk).values_list('is_superuser', flat=True).first()
        if su or un == f'{connection.schema_name}_admin':   # the administrator who made the demo: the user who loads the workbook
            return '{me}'
        un = re.sub(r'\.' + re.escape(connection.schema_name) + r'$', '', un)
        return '{user:' + un + '}' if '{' not in un and '}' not in un else None
    nk = _nk_fields(model)
    if not nk:
        return None
    try:
        obj = model.objects.filter(pk=pk).values(*nk).first()
    except Exception:   # noqa: BLE001
        return None
    if not obj:
        return None
    from django.db import connection
    from urllib.parse import quote
    sch = connection.schema_name.upper()
    q = None
    for k in nk:   # the first field whose value is this record's alone
        v = obj.get(k)
        if v in (None, '') or len(str(v)) > 120:
            continue
        v = str(v)
        try:
            if model.objects.filter(**{k: v}).count() != 1:
                continue
        except Exception:   # noqa: BLE001
            continue
        if sch and sch in v.upper():   # made with the company (BR-<COMPANY>): the part before the company's name
            q = f'{k}__istartswith={quote(v[:v.upper().index(sch)], safe=" -_.()/")}'
        else:
            q = f'{k}={quote(v, safe=" -_.()/,:")}' if any(ch in v for ch in '&=?%') else f'{k}={v}'
        break
    if q is None:
        return None
    if any(ch in q for ch in '{}'):
        return None
    return '{q:' + model._meta.label + '?' + q + '}'


def display(model, pk):
    """a linked record as people read it"""
    try:
        o = model.objects.filter(pk=pk).first()
        return str(o) if o is not None else str(pk)
    except Exception:   # noqa: BLE001
        return str(pk)


class Journal:
    """the journal entries as workbook rows: ids → references"""

    def __init__(self, entries):
        self.entries = entries
        self.made = {}   # (model label, id) → ref
        self.n = 0
        self.unlinked = 0
        self.regs = _regs_by_path()

    def ref_of(self, label, pk):
        return self.made.get((_concrete(label), str(pk)))

    def link(self, target, v):
        """a link value (id) → {ref:…} when the journal made it, else a lookup by code / name, else the id itself"""
        if isinstance(v, bool) or v in (None, ''):
            return v
        if isinstance(v, list):
            return [self.link(target, x) for x in v]
        if not (isinstance(v, int) or (isinstance(v, str) and v.isdigit())):
            return v
        ref = self.ref_of(target._meta.label, v)
        if ref:
            return '{ref:' + ref + '}'
        q = natural_q(target, v)
        if q:
            return q
        self.unlinked += 1
        return v

    def body(self, model, data, reg=None):
        if not isinstance(data, dict):
            return data
        out = {}
        for k, v in data.items():
            f = _field(model, k)
            tgt = getattr(f, 'related_model', None) if f is not None else None
            if tgt is not None and (f.many_to_one or f.many_to_many or f.one_to_one):
                out[k] = self.link(tgt, v)
            elif reg is not None and isinstance(v, list) and v and isinstance(v[0], dict):
                out[k] = self.table(reg, k, v)
            else:
                out[k] = _plain(v)
        return out

    def table(self, reg, name, rows):
        """a table of the form (lines): its columns that hold a chosen record (item, partner …) as references / lookups"""
        try:
            from zeo.appkit.engine import fmeta
            cols = fmeta(reg, name).get('columns') or []
        except Exception:   # noqa: BLE001
            return rows
        tg = {}
        for col in cols:
            t = str(col.get('type') or '')
            m = _opt_model(reg, dict(col, _field=name)) if (t == 'opt' or t.startswith('fk:')) else None
            if m is not None:
                tg[col['key']] = m
        if not tg:
            return rows
        return [{k: (self.link(tg[k], v) if k in tg else _plain(v)) for k, v in row.items()} if isinstance(row, dict) else row for row in rows]

    def path(self, label, path):
        """the record's id in an action path → its reference"""
        m = re.search(r'/(\d+)/(?=(do/)?[\w-]+/?$)', path)
        if not m:
            return path
        ref = self.ref_of(label, m.group(1))
        return path[:m.start(1)] + ('{ref:' + ref + '}' if ref else m.group(1)) + path[m.end(1):]

    def rows(self, admins=()):
        out = []
        for e in self.entries:
            if isinstance(e.get('data'), dict) and e['data'].get('preview_token'):   # a change made after its preview (HR actions ›
                continue                                                           # transfers): the token is the demo company's own
            model = _model(e['model']) or model_of_path(e['path'])
            if model is not None and not e['model']:
                e['model'] = model._meta.label
            path = e['path'].split('?')[0]
            create = e['id'] is not None and not re.search(r'/\d+/', path)
            reg = self.regs.get(re.sub(r'/\d+/.*$', '/', path)) if not re.search(r'/do/', path) else None
            row = {'@endpoint': self.path(e['model'], path) if not create else path, '@body': _json(self.body(model, e['data'] or {}, reg)),
                   '@note': e.get('screen') or '', '@screen': e.get('screen') or '', '@create': create}
            if e['method'] != 'post':
                row['@method'] = e['method'].upper()
            if e.get('user') and e['user'] not in admins:   # an employee's own request (the administrator is the loader's default)
                from django.db import connection
                row['@as'] = re.sub(r'\.' + re.escape(connection.schema_name) + r'$', '', e['user'])   # FRC-002.<company> → FRC-002
            if e.get('date'):
                row['@date'] = str(e['date'])[:10]
            if create:
                self.n += 1
                ref = f'S{self.n:05d}'
                self.made[(_concrete(e['model']), str(e['id']))] = ref
                row['@ref'] = ref
            out.append(row)
        return out


def _concrete(label):
    m = _model(label)
    return m._meta.concrete_model._meta.label if m is not None else label


def _opt_model(r, col):
    """the model of a table column that holds a chosen record (as demo_screens._opt_pk chooses it)"""
    try:
        if str(col.get('type')).startswith('fk:'):
            from django.apps import apps as _apps
            return _apps.get_model('ZeoMasters', 'Item')
        name = col.get('options') if isinstance(col.get('options'), str) else None
        if not name:
            spec = next((c for c in (r.tables or {}).get(col.get('_field'), ()) if c[0] == col['key']), None)
            name = spec[3] if spec and len(spec) > 3 else None
        o = r.app.options.get(name) if name else None
        return o[0]().model if o else None
    except Exception:   # noqa: BLE001
        return None


def _regs_by_path():

    _load_screens()
    from zeo.appkit.engine import REGISTRY
    out = {}
    for app in REGISTRY.values():
        for kind, r in app.regs.items():
            out[f'/{app.slug}/api/r/{kind}/'] = r
    return out


def _plain(v):
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def _json(v):
    return json.dumps(v, ensure_ascii=False, default=str)


def _app_of(path):
    seg = path.strip('/').split('/')[0]
    return APP_TITLE.get(seg, seg.replace('-', ' ').title())


def _before_screens(wb, ix, hdr):
    """the setup the screens need: every feature of every app on (every screen is there) – the apps that are on from the start
    before the first sheet of the apps, the business apps right after they are activated – and the expense category of the claims"""
    from openpyxl.styles import Font, PatternFill
    from zeo.appkit.engine import REGISTRY
    erp = ('zeo-inventory', 'zeo-ledger', 'zeo-purchase', 'zeo-sales', 'zeo-manufacturing', 'zeo-job-costing', 'zeo-pos', 'zeo-garage')
    early, late = [], []
    for app in REGISTRY.values():
        fs = getattr(app, 'features', None)
        if fs:
            (late if app.slug in erp else early).append({'@method': 'PATCH', '@endpoint': f'/{app.slug}/api/features/',
                                                         '@body': _json({f.key: True for f in fs}), '@note': f'{app.title} › Settings › Features: every feature on'})
    # the loader runs the sheets in the order of the Index rows: the rows go in at their place
    pos, orders = {}, {}
    first_row = None
    for r in range(2, ix.max_row + 1):
        nm = ix.cell(r, hdr.index('Sheet') + 1).value
        o = int(ix.cell(r, hdr.index('Order') + 1).value or 0)
        orders[nm], pos[nm] = o, r
        if first_row is None and o > 300:   # the first sheet the demo added after the template's
            first_row = r
    first_row = first_row or ix.max_row + 1
    cols = ['@ref', '@skip_if', '@as', '@method', '@endpoint', '@body', '@expect', '@note']
    plan = [('Setup – features 2', late, pos.get('ERP – apps', first_row) + 1, orders.get('ERP – apps', 300) + 5,
             'Every feature of the business apps, after they are activated'),
            ('Setup – features', early, first_row, orders.get(ix.cell(first_row, hdr.index('Sheet') + 1).value, 305) - 5,
             'Every feature of the apps that are on from the start; the expense category of the claims')]
    plan.append(('Setup – defaults', [{'job': 'expense-defaults'}], first_row, plan[1][3] - 1,
                 'Expenses › the standard categories, policies and limits'))
    for name, rows, at, order, note in sorted(plan, key=lambda x: (-x[2], x[0] != 'Setup – defaults')):
        ws = wb.create_sheet(name)
        cols = ['job'] if name == 'Setup – defaults' else ['@ref', '@skip_if', '@as', '@method', '@endpoint', '@body', '@expect', '@note']
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True, color='FFFFFF')
            c.fill = PatternFill('solid', fgColor='2F5D50')
        for r in rows:
            ws.append([r.get(c) for c in cols])
        vals = {'Order': order, 'Sheet': name, 'App': 'Apps', 'Screen': 'Settings › Features', 'Endpoint': '', 'How': 'job' if name == 'Setup – defaults' else 'action',
                'Phase': 'setup', 'Mandatory': 'No – demo data', 'Hand import': 'No – Data workbook', 'Notes': note}
        ix.insert_rows(at)
        for j, h in enumerate(hdr, start=1):
            ix.cell(at, j).value = vals.get(h)


def expense_defaults():
    """the workbook job "expense-defaults": the standard expense categories, policies and limits (as setup_zeo --expense-defaults)"""
    import io
    from django.core.management import call_command
    from django.db import connection
    call_command('load_expense_defaults', schema=connection.schema_name, verbosity=0, stdout=io.StringIO())
    return {'preventive_jobs': 1}


def _unique_emails(wb):
    """e-mails of the employees with the company's id ({company}): a login's e-mail is unique on the server, and the same workbook
    may be loaded into several companies"""
    for name in ('Employees',):
        if name not in wb.sheetnames:
            continue
        ws = wb[name]
        hdr = [c.value for c in ws[1]]
        for j, h in enumerate(hdr, start=1):
            if h and 'mail' in str(h).lower():
                for r in range(2, ws.max_row + 1):
                    v = ws.cell(r, j).value
                    if isinstance(v, str) and '@' in v and '{company}' not in v:
                        a, _, d = v.partition('@')
                        ws.cell(r, j).value = f'{a}.c{{company}}@{d}'


def read_journals(folder, schema):
    out = []
    for job in ('screens', 'hr'):
        p = os.path.join(folder, f'{schema}-{job}.json')
        if os.path.exists(p):
            with open(p) as fh:
                out.extend(json.load(fh))
    return out


# ---------------------------------------------------------------------- 1, 2 the upload workbook
def upload(schema, folder, out_path, level):
    """the demo workbook of the company with the journal as action sheets (instead of the "demo-screens" and "demo-hr" jobs)"""
    _load_screens()
    from django_tenants.utils import schema_context
    from openpyxl import load_workbook
    from openpyxl.styles import Font, PatternFill
    wb = load_workbook(os.path.join(folder, f'{schema}-workbook.xlsx'))
    ix = wb['Index']
    hdr = [c.value for c in ix[1]]
    es = wb['Every screen']
    eh = [c.value for c in es[1]]
    lm = None
    for r in range(es.max_row, 1, -1):   # the screens' jobs are replaced by their records; the Document Center keeps its job (files)
        job = es.cell(r, eh.index('job') + 1).value
        lm = lm or es.cell(r, eh.index('@month') + 1).value
        if job in ('demo-screens', 'demo-hr'):
            es.delete_rows(r)
    order = max(int(ix.cell(r, hdr.index('Order') + 1).value or 0) for r in range(2, ix.max_row + 1))
    _before_screens(wb, ix, hdr)
    _unique_emails(wb)
    with schema_context(schema):
        from django.contrib.auth import get_user_model
        U = get_user_model()
        admins = set(U.objects.filter(is_superuser=True).values_list('username', flat=True)) | {f'{schema}_admin'}
        try:
            from UserManagement.models import company_admin
            admins |= set(company_admin.objects.values_list('user__username', flat=True))
        except Exception:   # noqa: BLE001
            pass
        J = Journal(read_journals(folder, schema))
        rows = J.rows(admins)
    # consecutive records of one app go on one sheet (the journal order is kept: a record is made after what it links to)
    groups = []
    for r in rows:
        app = _app_of(r['@endpoint'])
        if not groups or groups[-1][0] != app or len(groups[-1][1]) >= 900:
            groups.append((app, []))
        groups[-1][1].append(r)
    cols = ['@month', '@ref', '@date', '@as', '@method', '@endpoint', '@body', '@expect', '@note']
    used = set(wb.sheetnames)
    for k, (app, rs) in enumerate(groups, start=1):
        name = f'S{k:02d} {app}'[:31]
        while name in used:
            name = name[:28] + f'_{k}'
        used.add(name)
        ws = wb.create_sheet(name)
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True, color='FFFFFF')
            c.fill = PatternFill('solid', fgColor='2F5D50')
        for r in rs:
            r = dict(r, **{'@month': lm})
            ws.append([r.get(c) for c in cols])
        order += 10
        screens = sorted({r['@screen'] for r in rs if r['@screen']})
        vals = {'Order': order, 'Sheet': name, 'App': app, 'Screen': ', '.join(screens)[:250], 'Endpoint': '', 'How': 'action', 'Phase': 'monthly',
                'Mandatory': 'No – demo data', 'Hand import': 'No – Data workbook',
                'Notes': f'{app}: {len(rs)} records and workflow steps of the screens ({level} demo)'}
        ix.append([vals.get(h) for h in hdr])
    rm = wb['Read me']
    rm.insert_rows(1, 6)
    rm['A1'] = f'ZEO Books – {"Simple" if level == "simple" else "Heavy"} demo data for every screen (upload workbook)'
    rm['A2'] = 'Create a company with every app ticked, then Settings › Data workbook › Upload this file › Check › Load.'
    rm['A3'] = ('The sheets S01, S02 … make the records of every screen through the screen itself and take them through their workflow; '
                'links are references to earlier rows or looked up by code / name.')
    rm['A4'] = 'Every name, number and address is invented (fictional company).'
    rm['A5'] = 'www.adept-sol.com · info@adept-sol.com · +971 55 890 9733'
    wb.save(out_path)
    return {'rows': len(rows), 'sheets': len(groups), 'unlinked': J.unlinked}


# ---------------------------------------------------------------------- 4 transactions, 3 the manual guide
def _screens(schema, folder):
    """the journal by screen: [(app, screen, reg or None, model, [records: {'values': {label: text}, 'steps': [...]}])]"""
    _load_screens()
    from django_tenants.utils import schema_context
    from zeo.appkit.engine import REGISTRY, fmeta
    by_path = {}
    for app in REGISTRY.values():
        for kind, r in app.regs.items():
            by_path[f'/{app.slug}/api/r/{kind}/'] = r
    out, idx = [], {}
    with schema_context(schema):
        entries = read_journals(folder, schema)
        for e in entries:
            path = e['path'].split('?')[0]
            model = _model(e['model']) or model_of_path(path)
            if model is not None:
                e['model'] = model._meta.label
            create = e['id'] is not None and not re.search(r'/\d+/', path)
            base = re.sub(r'/\d+/.*$', '/', path)
            key = (e['model'], base)
            if create:
                if key not in idx:
                    r = by_path.get(base)
                    idx[key] = len(out)
                    scr_ = e.get('screen') or ''
                    if r is None and model is not None and (not scr_ or ' ' not in scr_.strip()):
                        scr_ = f'{_app_of(path)} › {str(model._meta.verbose_name_plural).capitalize()}'
                    out.append([_app_of(path), scr_ or base, r, model, [], {}])
                s = out[idx[key]]
                vals = {}
                for k, v in (e['data'] or {}).items():
                    if k.endswith('_id') and k[:-3] in (e['data'] or {}):   # the same link twice (shift and shift_id)
                        continue
                    lab, txt = k, v
                    try:
                        fm = fmeta(s[2], k) if s[2] is not None else None
                        if fm is None:
                            raise LookupError(k)
                        lab = str(fm['label'])
                        if fm and fm.get('required'):
                            s[5][lab] = True
                    except Exception:   # noqa: BLE001
                        f = _field(model, k)
                        lab = str(f.verbose_name).capitalize() if f is not None else _label(k)
                        if f is not None:
                            if not f.blank and not f.has_default() and not f.primary_key:
                                s[5][lab] = True
                    f = _field(model, k)
                    tgt = getattr(f, 'related_model', None) if f is not None else None
                    if tgt is not None and isinstance(v, (int, str)) and str(v).isdigit():
                        txt = display(tgt, v)
                    elif tgt is not None and isinstance(v, list):
                        txt = ', '.join(display(tgt, x) for x in v)
                    elif isinstance(v, (list, dict)):
                        txt = _table_text(v)
                    elif isinstance(v, bool):
                        txt = 'Yes' if v else 'No'
                    vals[lab] = txt
                s[4].append({'id': e['id'], 'values': vals, 'steps': [], 'date': str(e.get('date') or '')[:10], 'number': _number(model, e['id'])})
            else:
                m = re.search(r'/(\d+)/(?:do/)?([\w-]+)/?$', path)
                if m and key in idx:
                    s = out[idx[key]]
                    for rec in s[4]:
                        if str(rec['id']) == m.group(1):
                            rec['steps'].append(_act_label(s[2], m.group(2)))
                            break
        for s in out:   # where each record ended (its status now)
            for rec in s[4]:
                rec['status'] = _status(s[3], rec['id'])
    return out


CORE_SCREENS = [
    ('OrganisationManager.brnch_mstr', ('Settings', 'Settings › Branches')), ('OrganisationManager.dept_master', ('HR', 'HR › Departments')),
    ('OrganisationManager.desgntn_master', ('HR', 'HR › Designations')), ('EmpManagement.emp_master', ('HR', 'HR › Employees')),
    ('PayrollManagement.SalaryComponent', ('Payroll', 'Payroll › Salary components')), ('calendars.holiday', ('Leave', 'Leave › Holidays')),
    ('calendars.employee_leave_request', ('Leave', 'Leave › Leave requests')), ('AttendancePlus.AttendanceRule', ('Attendance', 'Attendance › Rules')),
    ('calendars.Attendance', ('Attendance', 'Attendance › Daily attendance')), ('PayrollManagement.PayrollRun', ('Payroll', 'Payroll › Payroll runs')),
    ('PayrollManagement.Payslip', ('Payroll', 'Payroll › Payslips')), ('ExpenseManagement.Expense', ('Expenses', 'Expenses › Claims')),
    ('RecruitmentManagement.JobOpening', ('Recruitment', 'Recruitment › Job openings')),
    ('RecruitmentManagement.Candidate', ('Recruitment', 'Recruitment › Candidates')),
]


def _screens_db(schema, folder, per=25):
    """every screen with records in the company (the journal's screens in their order first, then the other screens of the apps):
    the records read back from the database as people see them, the workflow steps from the journal"""
    from django_tenants.utils import schema_context
    from zeo.appkit.engine import REGISTRY, fmeta
    from DataTools.demo_screens import ORDER, SKIP, _app_on
    jr = _screens(schema, folder)
    steps = {}
    for s in jr:
        for rec in s[4]:
            steps[(s[3]._meta.label if s[3] is not None else '', str(rec['id']))] = rec['steps']
    out = []
    with schema_context(schema):
        seen = set()
        kit = {}
        labels = [x for x in ORDER if x in REGISTRY] + [x for x in REGISTRY if x not in ORDER]
        for label in labels:
            app = REGISTRY[label]
            if not _app_on(label):
                continue
            for kind, r in app.regs.items():
                if kind in SKIP.get(label, set()) or r.create == 'none':
                    continue
                kit[r.model._meta.label] = (app, r)
        jtitle = {s[3]._meta.label: (s[0], s[1]) for s in jr if s[3] is not None}
        for ml, t in CORE_SCREENS:   # the company core, HR and payroll (made by the demo workbook's own sheets)
            jtitle.setdefault(ml, t)
        order = [ml for ml, _t in CORE_SCREENS if _model(ml) is not None]
        order += [s[3]._meta.label for s in jr if s[3] is not None and s[3]._meta.label not in order]
        order += [m for m in kit if m not in order]
        for ml in order:
            if ml in seen:
                continue
            seen.add(ml)
            model = _model(ml)
            if model is None:
                continue
            app, r = kit.get(ml, (None, None))
            if r is not None:
                fields, req = [], {}
                for n in r.form:
                    try:
                        fm = fmeta(r, n)
                    except Exception:   # noqa: BLE001
                        continue
                    if fm.get('readonly'):
                        continue
                    fields.append((n, str(fm['label']), fm['type']))
                    if fm.get('required'):
                        req[str(fm['label'])] = True
                title = (app.title, f'{app.title} › {r.plural}')
            else:
                fields, req = [], {}
                for f in model._meta.fields:
                    if f.primary_key or f.name in ('created_at', 'updated_at', 'created_by', 'updated_by', 'company'):
                        continue
                    lab = str(f.verbose_name).capitalize()
                    fields.append((f.name, lab, 'fk' if f.many_to_one else 'x'))
                    if not f.blank and not f.has_default():
                        req[lab] = True
                title = jtitle.get(ml, (ml.split('.')[0], model._meta.verbose_name_plural.title()))
            try:
                objs = list(model.objects.order_by('pk')[:per])
            except Exception:   # noqa: BLE001
                continue
            if not objs:
                continue
            recs = []
            for o in objs:
                vals = {}
                for n, lab, t in fields:
                    try:
                        v = getattr(o, n)
                    except Exception:   # noqa: BLE001
                        continue
                    if hasattr(v, 'all') and callable(v.all):
                        try:
                            v = ', '.join(str(x) for x in v.all()[:6])
                        except Exception:   # noqa: BLE001
                            v = ''
                    elif isinstance(v, bool):
                        v = 'Yes' if v else 'No'
                    elif isinstance(v, (list, dict)):
                        v = _table_text(v)
                    elif hasattr(v, '_meta'):
                        v = str(v)
                    elif isinstance(v, (datetime.datetime, datetime.date)):
                        v = v.strftime('%d/%m/%Y')
                    elif isinstance(v, Decimal):
                        v = float(v)
                    elif type(v).__name__ in ('FieldFile', 'ImageFieldFile'):   # a file
                        v = os.path.basename(v.name or '')
                    disp = getattr(o, f'get_{n}_display', None)
                    if callable(disp) and t != 'fk':
                        try:
                            v = disp()
                        except Exception:   # noqa: BLE001
                            pass
                    if v not in (None, ''):
                        vals[lab] = v
                day = getattr(o, 'date', None) or getattr(o, 'created_at', None)
                recs.append({'id': o.pk, 'values': vals, 'steps': steps.get((ml, str(o.pk)), []), 'status': _status(model, o.pk),
                             'number': _number(model, o.pk), 'date': day.strftime('%d/%m/%Y') if hasattr(day, 'strftime') else ''})
            out.append([title[0], title[1], r, model, recs, req])
    return out


def _number(model, pk):
    try:
        o = model.objects.filter(pk=pk).first()
        for n in ('number', 'code', 'reference'):
            v = getattr(o, n, None)
            if v:
                return str(v)
    except Exception:   # noqa: BLE001
        pass
    return ''


def _status(model, pk):
    try:
        o = model.objects.filter(pk=pk).first()
        for n in ('status', 'state', 'stage'):
            if hasattr(o, n):
                v = getattr(o, n)
                disp = getattr(o, f'get_{n}_display', None)
                return str(disp() if callable(disp) else v)
    except Exception:   # noqa: BLE001
        pass
    return ''


def _act_label(r, name):
    if r is not None:
        for a in r.actions:
            if a.name == name:
                return str(getattr(a, 'label', '') or name.replace('_', ' ').capitalize())
    return name.replace('_', ' ').replace('-', ' ').capitalize()


def _table_text(v):
    if isinstance(v, list):
        parts = []
        for x in v[:6]:
            parts.append(', '.join(f'{k}: {y}' for k, y in x.items()) if isinstance(x, dict) else str(x))
        return ' | '.join(parts)
    if isinstance(v, dict):
        return ', '.join(f'{k}: {y}' for k, y in v.items())
    return str(v)


def _style():
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    thin = Side(style='thin', color='D7DBE6')
    return {'h': (Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='2F5D50')),
            'screen': (Font(bold=True, size=12, color='1B1640'), PatternFill('solid', fgColor='E8EEF9')),
            'wrap': Alignment(wrap_text=True, vertical='top'), 'border': Border(top=thin, bottom=thin, left=thin, right=thin)}


def transactions(schema, folder, out_path, title):
    """4 – every screen with its transactions (at least 10), as people read them"""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    st = _style()
    scr = _screens_db(schema, folder)
    wb = Workbook()
    ws0 = wb.active
    ws0.title = 'Contents'
    ws0.append([title])
    ws0['A1'].font = st['screen'][0]
    ws0.append(['Every screen of the apps with its demo transactions: the fields as the screen names them, linked records by name, '
                'the workflow steps each one went through and where it ended. Use it to test the screens by hand: make the same '
                'transactions and compare.'])
    ws0.append(['Every name, number and address is invented.  www.adept-sol.com · info@adept-sol.com · +971 55 890 9733'])
    ws0.append([])
    ws0.append(['App', 'Screen', 'Transactions', 'Sheet'])
    for c in ws0[5]:
        c.font, c.fill = st['h']
    by_app = {}
    for s in scr:
        by_app.setdefault(s[0], []).append(s)
    for app, ss in by_app.items():
        ws = wb.create_sheet(app[:31])
        row = 1
        width = {}
        for s in ss:
            recs = s[4]
            labels = []
            for rec in recs:
                for k in rec['values']:
                    if k not in labels:
                        labels.append(k)
            labels = sorted(labels, key=lambda x: (0 if s[5].get(x) else 1))[:30]   # mandatory first (keeps the screen order within)
            ws.cell(row, 1, f'{s[1]}  ({len(recs)} transactions)')
            ws.cell(row, 1).font, ws.cell(row, 1).fill = st['screen']
            ws0.append([app, s[1], len(recs), ws.title])
            row += 1
            head = ['#', 'Number', 'Date'] + [(lab + ' *') if s[5].get(lab) else lab for lab in labels] + ['Workflow steps', 'Ended as']
            for j, h in enumerate(head, start=1):
                c = ws.cell(row, j, h)
                c.font, c.fill = st['h']
                c.alignment = st['wrap']
            row += 1
            for n, rec in enumerate(recs, start=1):
                vals = [n, rec['number'], rec['date']] + [_cell(rec['values'].get(lab)) for lab in labels] + [' → '.join(rec['steps']), rec['status']]
                for j, v in enumerate(vals, start=1):
                    c = ws.cell(row, j, v)
                    c.alignment = st['wrap']
                    c.border = st['border']
                    width[j] = max(width.get(j, 6), min(40, len(str(v or '')) + 2))
                row += 1
            row += 1
        for j, w in width.items():
            ws.column_dimensions[get_column_letter(j)].width = w
    ws0.column_dimensions['A'].width = 18
    ws0.column_dimensions['B'].width = 44
    ws0.column_dimensions['D'].width = 18
    wb.save(out_path)
    return {'screens': len(scr), 'transactions': sum(len(s[4]) for s in scr), 'under_10': [f'{s[0]} › {s[1]}' for s in scr if len(s[4]) < 10]}


def _cell(v):
    if v is None:
        return ''
    if isinstance(v, (dict, list)):
        return _table_text(v)
    return v if isinstance(v, (int, float)) else str(v)


# the first steps of the manual setup (before the screens of the apps): what a new company needs, in this order
BASICS = [
    ('Company', 'Create company', 'Choose a company › Create company: name, country, currency, the apps of the company.',
     'Company name *, Country *, Currency *, Apps', 'Falcon Ridge Contracting LLC, United Arab Emirates, AED, every app', 'Create',
     'The new company opens with its first branch, the standard departments, designations, leave types and salary components.'),
    ('Settings', 'Settings › Apps', 'Switch on Accounting, Sales, Purchase, Inventory and the apps of your industry; each asks for its standard set-up '
     '(chart of accounts, taxes, warehouses …).', 'App, Industry pack', 'Accounting – UAE pack; Inventory – general', 'Activate',
     'The app shows in the menu with its standard set-up (UAE VAT, chart of accounts).'),
    ('Settings', 'Settings › Branches', 'Add the branches (one per city / site).', 'Branch name *, Branch code *, City', 'Dubai head office, FRC-01, Dubai',
     'Save', 'The branch is listed; employees and documents can be given to it.'),
    ('HR', 'HR › Masters › Departments, Designations, Categories', 'Add what the company has beyond the standard lists.',
     'Name *', 'Site operations; Site engineer; Site staff', 'Save', 'The lists are offered on the employee form.'),
    ('HR', 'HR › Employees › New employee', 'Add each employee (or upload the Employees sheet).',
     'Employee code *, First name *, Last name *, Branch *, Department *, Designation *, Date of joining *, Gender, Nationality, Mobile, E-mail',
     'FRC0002, Rahul, Nair, FRC-01, Site operations, Site engineer, 01/01/2025', 'Save', 'The employee is in the directory; documents, bank and salary tabs open.'),
    ('Payroll', 'Payroll › Employee salary', 'Give each employee the salary (basic, housing, transport …).', 'Employee *, Component *, Amount *',
     'FRC0002 – Basic 9,000; Housing 3,500; Transport 1,000', 'Save', 'The monthly total shows on the employee; the payroll uses it.'),
    ('Settings', 'Settings › Users', 'Give the managers and the finance approver a login.', 'Employee *, Send by', 'FRC0001 (general manager)',
     'Create login', 'The user can sign in; the line manager approves leave.'),
    ('Leave', 'Leave › Requests', 'An employee asks for leave; the line manager approves it.', 'Employee *, Leave type *, From *, To *, Reason',
     'FRC0004, Annual leave, 10/02/2026 – 14/02/2026', 'Submit, then Approve', 'The leave balance goes down; the attendance shows leave on those days.'),
    ('Attendance', 'Attendance › Rules, Daily attendance', 'Set the working hours, then the punches come from the device or the import.',
     'Name *, Start *, End *, Grace minutes, Overtime after', 'Office hours 08:30–17:30, grace 10', 'Save', 'Late arrivals and overtime are worked out each day.'),
    ('Payroll', 'Payroll › Runs › New run', 'Make the payroll of the month for a branch; finance approves it; WPS file.',
     'Name *, Month *, Year *, Branches *', 'Dubai payroll 01/2026', 'Process, then Approve, then WPS file', 'Payslips are ready; the salary journal goes to Accounting.'),
    ('Masters', 'Masters › Customers, Suppliers, Items', 'Add the customers, suppliers and items (goods and services).',
     'Name *, Roles *; Item: Code *, Name *, Kind *, Prices', 'Gulf Star Developers (customer); Cement OPC 50 kg, 14 / 19', 'Save',
     'They are offered on quotations, orders, invoices and bills.'),
    ('Purchase', 'Purchase › Orders', 'Order from a supplier, receive the goods, then the bill comes and is paid.', 'Supplier *, Date *, Warehouse, Lines *',
     'Emirates Steel Supply, 120 × Cement', 'Submit → Receive → Bill → Pay', 'The stock goes up; the bill and its payment are in Accounting.'),
    ('Sales', 'Sales › Orders', 'Sell to a customer, deliver, invoice; the customer pays.', 'Customer *, Date *, Warehouse, Lines *',
     'Gulf Star Developers, 60 × Cement', 'Confirm → Deliver → Invoice → Pay', 'The stock goes down; the invoice and the receipt are in Accounting.'),
]


def guide(schema, folder, out_path, title):
    """3 – the manual setup, step by step"""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    st = _style()
    scr = _screens(schema, folder)
    wb = Workbook()
    ws = wb.active
    ws.title = 'Steps'
    ws.append([title])
    ws['A1'].font = st['screen'][0]
    ws.append(['Do the steps in this order: each screen needs what the steps before it made. Fields with * must be filled. '
               'The example is one of the demo transactions (the file "4 – Transactions of every screen" has all of them).'])
    ws.append(['www.adept-sol.com · info@adept-sol.com · +971 55 890 9733'])
    ws.append([])
    head = ['Step', 'App', 'Menu', 'What to do', 'Fields (* = must be filled)', 'Example', 'Buttons, in order', 'What you see after', 'Done ✓']
    ws.append(head)
    for c in ws[5]:
        c.font, c.fill = st['h']
        c.alignment = st['wrap']
    n = 0
    for b in BASICS:
        n += 1
        ws.append([n, *b, ''])
    seen = set()
    for s in scr:
        app, screen, r, model, recs, req = s
        if (app, screen) in seen or not recs:
            continue
        seen.add((app, screen))
        labels = []
        for rec in recs:
            for k in rec['values']:
                if k not in labels:
                    labels.append(k)
        must = [x for x in labels if req.get(x)]
        rest = [x for x in labels if not req.get(x)]
        ex = recs[0]
        example = '; '.join(f'{k}: {_short(ex["values"].get(k))}' for k in (must + rest)[:8] if ex['values'].get(k) not in (None, ''))
        steps = max((rec['steps'] for rec in recs), key=len)
        group = str(getattr(r, 'group', '') or '') if r is not None else ''
        menu = f'{app} › {group + " › " if group and group not in screen else ""}{screen.split(" › ")[-1]} › New'
        acts = ['Save'] + steps
        after = (f'The record is saved{" with its number" if ex["number"] else ""} and listed on the screen'
                 + (f'; after {steps[-1]} it shows as “{ex["status"]}”.' if steps and ex['status'] else '.'))
        n += 1
        ws.append([n, app, menu, f'Add the {screen.split(" › ")[-1].lower()} of the company' + (' and take each through its steps.' if steps else '.'),
                   ', '.join([m + ' *' for m in must] + rest[:10]), example, ' → '.join(acts), after, ''])
    for row in ws.iter_rows(min_row=5):
        for c in row:
            c.alignment = st['wrap']
            c.border = st['border']
    for j, w in enumerate([6, 14, 34, 36, 48, 52, 30, 44, 8], start=1):
        ws.column_dimensions[get_column_letter(j)].width = w
    ws.freeze_panes = 'A6'
    # a checklist per app for the tester
    ck = wb.create_sheet('Checklist')
    ck.append(['App', 'Screens', 'Steps', 'Tested by', 'Date', 'Result', 'Notes'])
    for c in ck[1]:
        c.font, c.fill = st['h']
    per = {}
    for s in scr:
        per.setdefault(s[0], set()).add(s[1])
    for app, ss in per.items():
        ck.append([app, len(ss), '', '', '', '', ''])
    for j, w in enumerate([18, 10, 10, 16, 12, 12, 40], start=1):
        ck.column_dimensions[get_column_letter(j)].width = w
    wb.save(out_path)
    return {'steps': n}


def _short(v):
    v = _cell(v)
    v = str(v)
    return v if len(v) <= 60 else v[:57] + '…'
