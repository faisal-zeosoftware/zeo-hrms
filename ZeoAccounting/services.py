"""ZEO accounting integration – builds balanced journals from payroll runs, month-end provisions, final settlements and
expense claims, resolves accounts and dimensions by the company's posting rules, and sends them to the connector.

Posting rules (AccountingSettings):
  department_mode / branch_mode   none | analytic | gl | both
  employee_mode                   none | analytic | gl | both | partner
  dims_on                         cost  – only expense (cost) lines carry department / employee / branch
                                  all   – every line (deductions, payables) carries them too

GL resolution of a line:  AccountMap for the employee › for the department › for the branch › for everyone › the default
account; then, for each dimension in GL mode that the explicit row did not already cover, the pattern
({account}-{dept}, {account}-{emp}, {account}-{branch}) with the dimension's GL code (DimensionMap) or its ZEO code."""
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
import calendar
import logging
from collections import OrderedDict, defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import (AccountingSettings, AccountMap, DimensionMap, JournalBatch, JournalLine, ProvisionBalance, SyncLog)

log = logging.getLogger(__name__)
M = apps.get_model
ZERO = Decimal('0.00')
TWO = Decimal('0.01')
OPEN = ('draft', 'ready', 'failed', 'posting')
DONE = ('posted', 'exported')


class Refused(Exception):
    def __init__(self, message, status=400, problems=None):
        super().__init__(message)
        self.message, self.status, self.problems = message, status, problems or []


def q2(v):
    return Decimal(str(v or 0)).quantize(TWO, rounding=ROUND_HALF_UP)


def month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def emp_name(e):
    if e is None:
        return ''
    n = ' '.join(x for x in [e.emp_first_name, getattr(e, 'emp_middle_name', None), e.emp_last_name] if x and str(x).strip())
    return f'{n} ({e.emp_code})' if n else e.emp_code


def settings():
    return AccountingSettings.get()


# v1.106.7 the shipped default accounts are Odoo-style codes. With ZEO Accounting as the books they missed its chart (2110 salaries payable,
# 1420 advances) or – worse – hit another account of it (2310 = leave salary provision for the gratuity provision, 1410 = stock in transit
# for staff loans, 2150 = GRNI for reimbursements due, 2190 = commissions payable for deductions). A default nobody changed now takes the
# matching account of ZEO's chart; an account the company entered itself is kept.
ZEO_BOOK_DEFAULTS = {
    'payable_account': ('2110', '2300'), 'settlement_payable_account': ('2115', '2300'), 'rounding_account': ('6999', '6990'),
    'gratuity_provision_account': ('2310', '2600'), 'leave_expense_account': ('6155', '6160'), 'leave_provision_account': ('2320', '2310'),
    'default_deduction_account': ('2190', '2200'),
    # other apps' defaults (zeo_code)
    'loan_receivable': ('1410', '1330'), 'advance_receivable': ('1420', '1330'), 'expense_payable': ('2150', '2200'),
    'expense_advance': ('1450', '1330'), 'expense_default': ('6990', '7000'), 'accrual': ('224005', '2200'), 'air_provision': ('2330', '2310'),
}
ZEO_BASIC, ZEO_PENSION, ZEO_EMPLOYER = '6000', '2330', '6190'


def zeo_books():
    """ZEO Accounting keeps the books: its chart is there and no Odoo / Zoho Books connection is set.
    v1.106.17 (QA 10/16): asked once inside a payroll run."""
    try:
        from PayrollManagement.perf import memo
    except ImportError:
        return _zeo_books()
    return memo('v10617-zeo-books', _zeo_books)


def _zeo_books():
    try:
        return bool(ledger_chart()) and settings().connector not in ('odoo', 'zoho')
    except Exception:   # noqa: BLE001
        return False


def zeo_code(key, value, books=None):
    """The ZEO chart account for a default that was never changed (else the value as it is)."""
    d = ZEO_BOOK_DEFAULTS.get(key)
    if d and str(value or '') in ('', d[0]) and (zeo_books() if books is None else books):
        return d[1]
    return value


class _BookSettings:
    def __init__(self, st, books):
        self._st, self.zeo = st, books

    def __getattr__(self, k):
        v = getattr(self._st, k)
        return zeo_code(k, v, self.zeo) if k in ZEO_BOOK_DEFAULTS else v


def book_settings():
    """settings() with the default accounts of ZEO's chart when ZEO Accounting keeps the books (journal builders only)."""
    return _BookSettings(settings(), zeo_books())


def _is_pension(c):
    t = f"{getattr(c, 'code', '') or ''} {getattr(c, 'name', '') or ''}".upper()
    return any(k in t for k in ('GPSSA', 'ADPF', 'PENSION', 'SSSD', 'GOSI'))


def _comp_default(c, st, side):
    """v1.106.7 the default of a component without its own account, by what it is (ZEO books only): basic → salaries and wages,
    pension → pension contributions payable, an employer contribution → other staff costs."""
    if not getattr(st, 'zeo', False):
        return st.default_expense_account if side in ('debit', 'employer') else st.default_deduction_account
    if side == 'debit':
        if getattr(c, 'payroll_category', '') == 'basic' and st._st.default_expense_account == '6100':
            return ZEO_BASIC
        return st.default_expense_account
    if side == 'employer':
        return ZEO_EMPLOYER if st._st.default_expense_account == '6100' else st.default_expense_account
    if _is_pension(c) and st._st.default_deduction_account == '2190':
        return ZEO_PENSION
    return st.default_deduction_account


def logit(batch, action, ok=True, detail='', by=None):
    SyncLog.objects.create(batch=batch, action=action, ok=ok, detail=str(detail)[:4000], by=by if getattr(by, 'pk', None) else None)


# ------------------------------------------------------------------ names of departments, employees, branches
class Dims:
    """Names, codes and mappings of the departments / employees / branches of one build."""

    def __init__(self):
        self.st = settings()
        self.maps = {(d.kind, d.local_id): d for d in DimensionMap.objects.all()}
        self.depts = {d.pk: d for d in M('OrganisationManager', 'dept_master').objects.all()}
        self.branches = {b.pk: b for b in M('OrganisationManager', 'brnch_mstr').objects.all()}
        self.emps = {}

    def emp(self, pk):
        if pk and pk not in self.emps:
            self.emps[pk] = M('EmpManagement', 'emp_master').objects.filter(pk=pk).first()
        return self.emps.get(pk)

    def name(self, kind, pk):
        if not pk:
            return ''
        if kind == 'department':
            d = self.depts.get(pk)
            return d.dept_name if d else f'#{pk}'
        if kind == 'branch':
            b = self.branches.get(pk)
            return b.branch_name if b else f'#{pk}'
        return emp_name(self.emp(pk))

    def code(self, kind, pk):
        """The GL code of the dimension: DimensionMap.gl_code, else the ZEO code (department / branch / employee code)."""
        m = self.maps.get((kind, pk))
        if m and m.gl_code:
            return m.gl_code
        if kind == 'department':
            d = self.depts.get(pk)
            return (d.dept_code or '') if d else ''
        if kind == 'branch':
            b = self.branches.get(pk)
            return (b.branch_code or '') if b else ''
        e = self.emp(pk)
        return e.emp_code if e else ''

    def ref(self, kind, pk):
        m = self.maps.get((kind, pk))
        return (m.analytic_ref if m else '') or ''

    def partner(self, pk):
        m = self.maps.get(('employee', pk))
        return (m.partner_ref if m else '') or ''


# ------------------------------------------------------------------ accounts
class Accounts:
    def __init__(self):
        self.rows = defaultdict(list)
        for a in AccountMap.objects.all():
            self.rows[(a.kind, str(a.key))].append(a)

    def find(self, kind, key, side, emp=None, dept=None, branch=None, default=''):
        """(account, level) – level is 'employee' / 'department' / 'branch' when a specific row gave it."""
        rows = self.rows.get((kind, str(key)), [])
        if not rows and kind == 'settlement':
            # v1.62.11 (EOS gap check): settlement lines are keyed per record (loan_12, advance_3, other_5, air_ticket_due) –
            # use the mapping of their kind (loan, advance, other, air_ticket); before, these always fell to the default account
            import re
            base = 'other' if str(key).startswith('other_') else re.sub(r'_(\d+|due|hr)$', '', str(key))   # v1.62.11 (EOS settings): + air_ticket_hr
            if str(key).startswith('asset_'):
                base = 'assets'   # v1.67.0 (regression): asset recovery lines (asset_om_<id>, asset_<id>) use the "Asset recovery" mapping
            if base != str(key):
                rows = self.rows.get((kind, base), [])
        field ='debit_account' if side == 'debit' else 'credit_account'
        for level, test in (('employee', lambda r: emp and r.employee_id == emp),
                            ('department', lambda r: dept and r.department_id == dept and not r.employee_id),
                            ('branch', lambda r: branch and r.branch_id == branch and not r.employee_id and not r.department_id),
                            (None, lambda r: not r.employee_id and not r.department_id and not r.branch_id)):
            for r in rows:
                if test(r) and getattr(r, field):
                    return getattr(r, field), level
        return default, None


# ------------------------------------------------------------------ the journal builder
class Builder:
    """Collects entries (one per employee / component) and turns them into the journal lines the rules ask for."""

    def __init__(self, source, source_id, label, jdate, reference='', doc_date=None):
        self.st = book_settings()
        self.dims = Dims()
        self.accts = Accounts()
        self.source, self.source_id, self.label, self.date, self.reference = source, str(source_id), label, jdate, reference or label
        self.doc_date = doc_date or jdate   # v1.70.5: the document's own date; the posting date (self.date) defaults to it
        self.entries = []
        self.problems = []
        self.extra = {}

    def problem(self, code, text, block=True, **kw):
        p = {'code': code, 'text': text, 'block': block, **kw}
        if p not in self.problems:
            self.problems.append(p)

    def add(self, account, label, amount, side, emp=None, dept=None, branch=None, cost=False, level=None, group=None, partner=None, tags=None):
        """amount on the debit (side='debit') or credit side; a negative amount goes to the other side."""
        amount = q2(amount)
        if not amount:
            return
        if not account:
            self.problem('account', f'No account for "{label}" – fill it in Accounting › Accounts.', group=group or label)
        self.entries.append({'account': account or '?', 'label': label, 'dr': amount if side == 'debit' else ZERO,
                             'cr': amount if side == 'credit' else ZERO, 'emp': emp, 'dept': dept, 'branch': branch, 'cost': cost,
                             'level': level, 'group': group or label, 'bp': partner, 'tags': tags or {}})

    def _native_books(self):
        v = getattr(self, '_native', None)
        if v is None:
            try:
                v = bool(zeo_books()) and self.st.connector not in ('odoo', 'zoho')
            except Exception:   # noqa: BLE001
                v = False
            self._native = v
        return v

    # -- rules
    def keeps(self, e):
        return e['cost'] or self.st.dims_on == 'all'

    def resolve(self, e):
        st, d = self.st, self.dims
        keep = self.keeps(e)
        dept = e['dept'] if keep and st.department_mode != 'none' else None
        emp = e['emp'] if keep and st.employee_mode != 'none' else None
        branch = e['branch'] if keep and st.branch_mode != 'none' else None
        if branch is None and e.get('branch') and self._native_books():   # v1.106.9 (bulk test gap 15): ZEO Accounting keeps the branch on
            branch = e['branch']   # every line (a branch's profit and loss showed no salary costs); no GL pattern or analytic is applied for it
        account = e['account']
        lvl = e['level']
        # GL patterns – branch, then department, then employee; a specific AccountMap row already chose the account for its level
        if branch and st.branch_mode in ('gl', 'both') and lvl is None:
            account = self._pattern(st.branch_gl_pattern, account, 'branch', branch, e)
        if dept and st.department_mode in ('gl', 'both') and lvl not in ('department', 'employee'):
            account = self._pattern(st.dept_gl_pattern, account, 'department', dept, e)
        if emp and st.employee_mode in ('gl', 'both') and lvl != 'employee':
            account = self._pattern(st.emp_gl_pattern, account, 'employee', emp, e)
        analytics = {}
        for kind, pk, mode in (('department', dept, st.department_mode), ('employee', emp, st.employee_mode), ('branch', branch, st.branch_mode)):
            if pk and mode in ('analytic', 'both'):
                ref = d.ref(kind, pk)
                if ref:
                    analytics[kind] = ref
                elif st.connector in ('odoo', 'zoho'):
                    self.problem('dimension', f'{kind.title()} "{d.name(kind, pk)}" has no analytic account / tag in the accounting app.',
                                 kind=kind, id=pk)
        analytics.update(e.get('tags') or {})   # v1.50.0 project / cost centre of a cost allocation
        partner = ''
        if e.get('bp') and getattr(st, 'partner_lines', True):   # v1.44.0 business partner of a receivable / payable line
            partner = self.bp_ref(e['bp'])
        elif emp and st.employee_mode == 'partner':
            partner = d.partner(emp)
            if not partner and st.connector in ('odoo', 'zoho'):
                self.problem('dimension', f'Employee "{d.name("employee", emp)}" has no partner / contact in the accounting app.',
                             kind='employee', id=emp)
        return account, dept, emp, branch, analytics, partner

    def bp_ref(self, pk):
        """v1.44.0: the partner id in the accounting app (Partner.accounting_ref); exports carry the BP number."""
        p = M('ZeoMasters', 'Partner').objects.filter(pk=pk).only('number', 'name', 'accounting_ref').first()
        if p is None:
            return ''
        if self.st.connector in ('odoo', 'zoho'):
            if not p.accounting_ref:
                self.problem('partner', f'Business partner {p.name} ({p.number}) is not in the accounting app yet – Accounting › Business partners › Match.',
                             block=False, id=pk)
            return p.accounting_ref or ''
        return p.number

    def _pattern(self, pattern, account, kind, pk, e):
        code = self.dims.code(kind, pk)
        if not code:
            self.problem('gl', f'{kind.title()} "{self.dims.name(kind, pk)}" has no GL code – set it in Accounting › Departments / Employees.',
                         kind=kind, id=pk)
            return account
        vals = {'account': account, 'dept': '', 'emp': '', 'branch': ''}
        vals[{'department': 'dept', 'employee': 'emp', 'branch': 'branch'}[kind]] = code
        if e.get('dept'):
            vals['dept'] = vals['dept'] or self.dims.code('department', e['dept'])
        if e.get('branch'):
            vals['branch'] = vals['branch'] or self.dims.code('branch', e['branch'])
        try:
            return pattern.format(**vals)
        except (KeyError, IndexError, ValueError):
            self.problem('pattern', f'The GL code pattern "{pattern}" is not valid (use {{account}} {{dept}} {{emp}} {{branch}}).')
            return account

    def lines(self):
        groups = OrderedDict()
        for e in self.entries:
            account, dept, emp, branch, analytics, partner = self.resolve(e)
            k = (account, e['group'], dept, emp, branch, tuple(sorted(analytics.items())), partner)
            g = groups.get(k)
            if g is None:
                g = groups[k] = {'account': account, 'base_account': e['account'], 'label': e['label'], 'net': ZERO, 'dept': dept, 'emp': emp,
                                 'branch': branch, 'analytics': analytics, 'partner': partner}
            g['net'] += e['dr'] - e['cr']
        out = []
        for g in groups.values():
            if not g['net']:
                continue
            g['debit'], g['credit'] = (g['net'], ZERO) if g['net'] > 0 else (ZERO, -g['net'])
            out.append(g)
        dr = sum((x['debit'] for x in out), ZERO)
        cr = sum((x['credit'] for x in out), ZERO)
        diff = dr - cr
        if diff:
            if abs(diff) > Decimal('1.00'):
                self.problem('balance', f'The journal is out of balance by {diff:,.2f}.')
            out.append({'account': self.st.rounding_account, 'base_account': self.st.rounding_account, 'label': 'Rounding difference',
                        'debit': -diff if diff < 0 else ZERO, 'credit': diff if diff > 0 else ZERO, 'dept': None, 'emp': None, 'branch': None,
                        'analytics': {}, 'partner': ''})
        return out

    # -- save
    def _groups(self):
        """v1.67.28 (optional by-branch connections): the entries of each branch that posts to its own accounting connection,
        and the rest (key None, the company connection). Without branch connections – or when some entry has no branch –
        there is one group, as before."""
        own = branch_connection_ids()
        if not own:
            return {None: self.entries}
        if any(e.get('branch') is None for e in self.entries):
            if any(e.get('branch') in own for e in self.entries):
                self.problem('branch_conn', 'Some lines have no branch, so this journal goes through the company connection, not the branch connection.',
                             block=False)
            return {None: self.entries}
        g = {}
        for e in self.entries:
            g.setdefault(e['branch'] if e['branch'] in own else None, []).append(e)
        return g

    @transaction.atomic
    def save(self, user=None):
        """Makes (or remakes) the open batch of this source. A posted batch is never touched: reverse it first.
        v1.67.28: one batch per branch that has its own accounting connection (and one for the rest)."""
        groups = self._groups()
        if len(groups) == 1 and None in groups:
            out = self._save_one(user, None)
            keep = {out.pk}
        else:
            all_entries, base = self.entries, [p for p in self.problems if p.get('code') != 'balance']
            out, keep = None, set()
            for br in sorted(groups, key=lambda x: (x is not None, x or 0)):
                self.entries, self.problems = groups[br], [dict(p) for p in base]
                b = self._save_one(user, br)
                keep.add(b.pk)
                out = out or b
            self.entries, self.problems = all_entries, base
        # a journal of a branch that no longer has its own connection (or the other way round) is not posted twice
        JournalBatch.objects.filter(source=self.source, source_id=self.source_id, status__in=('draft', 'ready', 'failed')).exclude(pk__in=keep).update(
            status='cancelled', last_error='Replaced: the branch connections changed (v1.67.28).')
        return out

    def _save_one(self, user, branch):
        version = JournalBatch.objects.filter(source=self.source, source_id=self.source_id, status__in=('reversed', 'cancelled'),
                                              **({'branch_id': branch} if branch is not None else {})).exclude(
                                                  last_error__startswith='Replaced: the branch connections').count() if branch is not None else \
            JournalBatch.objects.filter(source=self.source, source_id=self.source_id, status__in=('reversed', 'cancelled'), branch_id__isnull=True).exclude(
                last_error__startswith='Replaced: the branch connections').count()
        key = f'{self.source}:{self.source_id}:{version}' + (f':b{branch}' if branch is not None else '')
        b = JournalBatch.objects.select_for_update().filter(idempotency_key=key).first()
        if b and b.status not in ('draft', 'ready', 'failed'):
            raise Refused(f'This journal is already {b.get_status_display().lower()} ({b.number}). Reverse it to build it again.')
        lines = self.lines()
        if not lines:
            raise Refused('There is nothing to post.')
        if self.date is None:   # v1.70.5: no fallback to today – a journal needs the document's date
            raise Refused('The document has no date, so its journal cannot be made. Enter the date on the document first.')
        if b is None:
            b = JournalBatch(idempotency_key=key, source=self.source, source_id=self.source_id, created_by=_acting(user))   # v1.106.13
        b.source_label, b.reference = self.label, self.reference[:120]
        b.document_date = self.doc_date   # v1.70.5
        if not (b.pk and b.posting_date_set):   # a posting date the user changed is kept when the journal is built again
            b.date = self.date
        pp = period_problem(b.date, self.st)
        if pp and pp not in self.problems:
            self.problems.append(pp)
        b.connector = branch_connection(branch).connector if branch is not None else self.st.connector   # v1.67.28
        b.branch_id = branch
        b.rules = {'department': self.st.department_mode, 'employee': self.st.employee_mode, 'branch': self.st.branch_mode,
                   'dims_on': self.st.dims_on, **self.extra, **({'branch_connection': branch} if branch is not None else {})}
        b.problems = self.problems
        b.status = 'draft' if any(p['block'] for p in self.problems) else 'ready'
        b.total_debit = sum((x['debit'] for x in lines), ZERO)
        b.total_credit = sum((x['credit'] for x in lines), ZERO)
        b.lines_count = len(lines)
        b.last_error = ''
        b.save()
        if not b.number:
            b.number = f'ZJ-{b.date:%Y}-{b.pk:05d}'
            b.save(update_fields=['number'])
        b.lines.all().delete()
        d = self.dims
        JournalLine.objects.bulk_create([JournalLine(batch=b, seq=i + 1, account=x['account'], base_account=x['base_account'], label=x['label'][:255],
                                                     debit=x['debit'], credit=x['credit'], department_id=x['dept'], department=d.name('department', x['dept']),
                                                     employee_id=x['emp'], employee=d.name('employee', x['emp'])[:200], branch_id=x['branch'],
                                                     branch=d.name('branch', x['branch']), analytics=x['analytics'], partner_ref=x['partner'])
                                         for i, x in enumerate(lines)])
        logit(b, 'build', True, f'{len(lines)} lines, {b.total_debit:,.2f}', user)
        return b


def lock_date(st=None):
    return getattr(st or settings(), 'lock_date', None)


def period_problem(on, st=None):
    """v1.70.5: a posting date on or before "books closed up to" blocks the journal (change the posting date or open the period)."""
    lk = lock_date(st)
    if on and lk and on <= lk:
        return {'code': 'period', 'text': f'The posting date {on:%d/%m/%Y} is in a closed period (books closed up to {lk:%d/%m/%Y}). '
                                          f'Change the posting date of the journal.', 'block': True}
    return None


def set_posting_date(batch, on, user=None):
    """v1.70.5: change the posting date of a journal that is not posted yet; it must be after "books closed up to"."""
    if batch.status not in ('draft', 'ready', 'failed'):
        raise Refused(f'The journal is {batch.get_status_display().lower()} – its posting date cannot change. Reverse it instead.')
    if on is None:
        raise Refused('Give the posting date.')
    pp = period_problem(on)
    if pp:
        raise Refused(pp['text'].replace(' Change the posting date of the journal.', ''))
    old = batch.date
    batch.date, batch.posting_date_set = on, True
    batch.problems = [p for p in (batch.problems or []) if p.get('code') != 'period']
    if batch.status in ('draft', 'ready'):
        batch.status = 'draft' if any(p.get('block') for p in batch.problems) else 'ready'
    batch.save(update_fields=['date', 'posting_date_set', 'problems', 'status'])
    logit(batch, 'posting_date', True, f'{old:%d/%m/%Y} → {on:%d/%m/%Y}', user)
    return batch


# ------------------------------------------------------------------ sources
def build_payroll(run_id, user=None):
    Run = M('PayrollManagement', 'PayrollRun')
    run = Run.objects.filter(pk=run_id).first()
    if run is None:
        raise Refused('Payroll run not found.', 404)
    if run.status not in ('approved', 'paid'):
        raise Refused('Only an approved or paid payroll run can be posted.')
    st = book_settings()
    jdate = run.payment_date or month_end(date(run.year, run.month, 1))
    _base, _nm = f'{run.get_month_display()} {run.year}', (run.name or '').strip()
    if _nm.startswith(_base):   # v1.106.7 the run's own name starts with the month: "Payroll November 2026 – November 2026 – …"
        _nm = _nm[len(_base):].lstrip(' –-')
    label = f'Payroll {_base}' + (f' – {_nm}' if _nm else '')
    # v1.70.5: the document is the payroll of the month (its last day); the posting date stays the run's payment date when it has one
    b = Builder('payroll', run.pk, label, jdate, f'Payroll {run.year}-{run.month:02d}', doc_date=month_end(date(run.year, run.month, 1)))
    slips = run.payslips.exclude(status='rejected').select_related('employee').prefetch_related('components__component')
    acc_of, payout_of = _accrual_accounts()   # v1.62.7 (item 18)
    try:   # v1.62.11 (item 228)
        from PayrollPlus.payctl import release_component_ids as _v16211_rel
        held_rel = _v16211_rel()
    except ImportError:
        held_rel = set()
    n = 0
    # v1.66.0 (item 118): an air ticket cash payout paid on the payslip is taken from the posted air ticket provision first (Dr provision),
    # the rest is expense – only with Air ticket rules › "Post the air ticket provision" on
    _air_on = _v1660_air_posting()
    try:   # v1.67.24 (P-BUG-26)
        from PayrollPlus.monthly_inputs import quantity_input_ids
        _qty = quantity_input_ids()
    except Exception:   # noqa: BLE001
        _qty = set()
    _air_prov = {pb.employee_id: pb.amount for pb in ProvisionBalance.objects.filter(kind='air_ticket')} if _air_on else {}
    _air_used = {}
    if _air_on:
        from PayrollPlus.air_policy import payslip_ticket_cash as _air_cash
    for p in slips:
        e = p.employee
        dept, branch = e.emp_dept_id_id, e.emp_branch_id_id
        b.dims.emps[e.pk] = e
        adds = deds = ZERO
        _air_left = min(_air_cash(p), q2(_air_prov.get(e.pk, 0))) if _air_on and q2(_air_prov.get(e.pk, 0)) > 0 else ZERO
        for pc in p.components.all():
            c = pc.component
            amt = q2(pc.amount)
            if not amt or c.pk in _qty:   # v1.67.24 (P-BUG-26): an hours / days quantity input is no money – no journal line
                continue
            if c.component_type == 'addition':
                if not c.show_in_payslip:
                    continue
                if c.pk in payout_of:   # v1.62.7 (item 18): payout of an accrued balance – Dr the accrual liability, not the expense
                    acct, lvl = b.accts.find('component', c.pk, 'debit', e.pk, dept, branch, '')
                    b.add(acct or payout_of[c.pk], c.name, amt, 'debit', e.pk, dept, branch, cost=False, level=lvl, group=f'c{c.pk}')
                    adds += amt
                    continue
                if c.pk in held_rel:   # v1.62.11 (item 228): held salary released – the cost was booked in the held month: Dr salaries payable
                    acct, lvl = b.accts.find('payable', 'net', 'debit', e.pk, dept, branch, st.payable_account)
                    b.add(acct, c.name, amt, 'debit', e.pk, dept, branch, cost=False, level=lvl, group=f'c{c.pk}')
                    adds += amt
                    continue
                if _air_left > 0 and getattr(c, 'payroll_category', '') == 'air_ticket':   # v1.66.0 (item 118)
                    have = min(_air_left, amt)
                    pa, pl = b.accts.find('provision', 'air_ticket', 'credit', e.pk, dept, branch, _v1660_air_accounts()[1])
                    b.add(pa, f'{c.name} (from provision)', have, 'debit', e.pk, dept, branch, cost=False, level=pl, group=f'c{c.pk}p')
                    _air_left -= have
                    _air_used[str(e.pk)] = str(q2(Decimal(str(_air_used.get(str(e.pk), 0))) + have))
                    adds += have
                    amt -= have
                    if not amt:
                        continue
                acct, lvl = b.accts.find('component', c.pk, 'debit', e.pk, dept, branch, _comp_default(c, st, 'debit'))
                b.add(acct, c.name, amt, 'debit', e.pk, dept, branch, cost=True, level=lvl, group=f'c{c.pk}')
                adds += amt
            elif c.component_type == 'deduction':
                if not c.show_in_payslip:
                    continue
                # v1.67.11 (loans, item 117): a loan / advance instalment repays the receivable (Payroll › Loan and advance settings ›
                # accounts) unless the component has its own account
                _v16711_def = _v16711_default(getattr(c, 'payroll_category', '')) or _comp_default(c, st, 'credit')
                acct, lvl = b.accts.find('component', c.pk, 'credit', e.pk, dept, branch, _v16711_def)
                b.add(acct, c.name, amt, 'credit', e.pk, dept, branch, cost=False, level=lvl, group=f'c{c.pk}')
                deds += amt
            elif c.pk in acc_of:   # v1.62.7 (item 18): accrued this month (accrue now – pay later): Dr expense, Cr the accrual account
                acct, lvl = b.accts.find('component', c.pk, 'debit', e.pk, dept, branch, st.default_expense_account)
                b.add(acct, f'{c.name} (accrued)', amt, 'debit', e.pk, dept, branch, cost=True, level=lvl, group=f'c{c.pk}e')
                acct, lvl = b.accts.find('component', c.pk, 'credit', e.pk, dept, branch, '')
                b.add(acct or acc_of[c.pk], f'{c.name} (accrued)', amt, 'credit', e.pk, dept, branch, cost=False, level=lvl, group=f'c{c.pk}l')
            else:   # others – employer contribution / cost: Dr expense, Cr liability; does not change the net pay
                acct, lvl = b.accts.find('component', c.pk, 'debit', e.pk, dept, branch, _comp_default(c, st, 'employer'))
                lbl = c.name if 'employer' in c.name.lower() else f'{c.name} (employer)'
                b.add(acct, lbl, amt, 'debit', e.pk, dept, branch, cost=True, level=lvl, group=f'c{c.pk}e')
                acct, lvl = b.accts.find('component', c.pk, 'credit', e.pk, dept, branch, _comp_default(c, st, 'credit'))
                b.add(acct, lbl, amt, 'credit', e.pk, dept, branch, cost=False, level=lvl, group=f'c{c.pk}l')
        net = q2(p.net_salary) if p.net_salary is not None else adds - deds
        acct, lvl = b.accts.find('payable', 'net', 'credit', e.pk, dept, branch, st.payable_account)
        b.add(acct, 'Salaries payable', net, 'credit', e.pk, dept, branch, cost=False, level=lvl, group='net')
        n += 1
    if not n:
        raise Refused('The payroll run has no payslips.')
    b.extra = {'payslips': n}
    if _air_used:   # v1.66.0 (item 118): taken off ProvisionBalance when the journal is posted / exported
        b.extra['air_provision_used'] = _air_used
    return b.save(user)


def _v16711_default(category):
    try:
        from PayrollPlus.lending import component_default_account
        return component_default_account(category)
    except Exception:
        return None


def _v16711_settle_default(key):
    try:
        from PayrollPlus.lending import settlement_default_account
        return settlement_default_account(key)
    except Exception:
        return None


def _accrual_accounts():
    """v1.62.7 (item 18): ({accrued component id: accrual account}, {payout component id: accrual account}) of the "Accrue now – pay
    later" components (PayrollPlus); an AccountMap row of the component still wins."""
    try:
        S = M('PayrollPlus', 'AccrualSetting')
    except LookupError:
        return {}, {}
    acc, pay = {}, {}
    for s in S.objects.all():
        a = zeo_code('accrual', (s.accrual_account or '').strip() or '224005')
        if s.enabled:
            acc[s.component_id] = a
        if s.payout_component_id:
            pay[s.payout_component_id] = a
    return acc, pay


def _report_rows(fn, as_of):
    from DashboardManagement import reports as R

    class FakeRun:
        pass
    r = FakeRun()
    r.today = as_of
    r.date_from = r.date_to = as_of
    r.branches = None
    r.employees = M('EmpManagement', 'emp_master').objects.filter(is_active=True).select_related(
        'emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id', 'emp_nationality', 'emp_reporting_manager')
    cols, rows = getattr(R, fn)(r)
    return rows


def provision_amounts(as_of):
    """{kind: {employee id: amount}} – gratuity accrued and leave salary liability (basic) as of the date."""
    out = {'gratuity': {}, 'leave': {}}
    for r in _report_rows('r_gratuity', as_of):
        if r.get('_emp'):
            out['gratuity'][r['_emp']] = q2(r.get('amount') or 0)
    for r in _report_rows('r_leave_liability', as_of):
        if r.get('_emp'):
            out['leave'][r['_emp']] = q2(r.get('liability') or 0)
    try:   # v1.66.0 (item 118): the air ticket provision when Air ticket rules › "Post the air ticket provision" is on
        from PayrollPlus import air_policy as _AP
        if _AP.settings()['post_provision']:
            out['air_ticket'] = {k: q2(v[0]) for k, v in _AP.liabilities(as_of).items()}
    except ImportError:
        pass
    return out


def _v1660_air_accounts():
    """v1.66.0 (item 118): (expense, provision) accounts of the air ticket provision (Air ticket rules; a mapping 'provision / air_ticket' wins)."""
    try:
        from PayrollPlus import air_policy as _AP
        ex, pr = _AP.accounts()
    except ImportError:
        ex, pr = '6160', '2330'
    return ex, zeo_code('air_provision', pr)


def _v1660_air_posting():
    try:
        from PayrollPlus import air_policy as _AP
        return bool(_AP.settings()['post_provision'])
    except ImportError:
        return False


def build_provisions(as_of=None, user=None, amounts=None):
    """Month-end provisions: the change since the last posted provision, per employee (Dr expense / Cr provision; a fall is
    the other way round). Employees no longer active fall to zero only through their final settlement."""
    st = book_settings()
    as_of = month_end(as_of or _zt_today())
    amounts = amounts if amounts is not None else provision_amounts(as_of)
    prev = {(p.kind, p.employee_id): p.amount for p in ProvisionBalance.objects.all()}
    b = Builder('provision', as_of.strftime('%Y-%m'), (f'Gratuity, leave salary and air ticket provisions {as_of:%B %Y}' if 'air_ticket' in amounts
                else f'Gratuity and leave salary provisions {as_of:%B %Y}'), as_of, f'Provisions {as_of:%Y-%m}')   # v1.66.0 (item 118)
    Emp = M('EmpManagement', 'emp_master')
    emps = {e.pk: e for e in Emp.objects.filter(pk__in={k for v in amounts.values() for k in v})}
    b.dims.emps.update(emps)
    new = {'gratuity': {}, 'leave': {}}
    acc = {'gratuity': (st.gratuity_expense_account, st.gratuity_provision_account, 'Gratuity provision'),
           'leave': (st.leave_expense_account, st.leave_provision_account, 'Leave salary provision')}
    if 'air_ticket' in amounts:   # v1.66.0 (item 118): Dr air ticket expense, Cr air ticket provision (the change per employee)
        new['air_ticket'] = {}
        acc['air_ticket'] = (*_v1660_air_accounts(), 'Air ticket provision')
    for kind, rows in amounts.items():
        exp_a, prov_a, label = acc[kind]
        for emp_id, amt in rows.items():
            delta = q2(amt) - q2(prev.get((kind, emp_id), 0))
            if not delta:
                continue
            e = emps.get(emp_id)
            dept, branch = (e.emp_dept_id_id, e.emp_branch_id_id) if e else (None, None)
            ea, el = b.accts.find('provision', kind, 'debit', emp_id, dept, branch, exp_a)
            pa, pl = b.accts.find('provision', kind, 'credit', emp_id, dept, branch, prov_a)
            b.add(ea, label, delta, 'debit', emp_id, dept, branch, cost=True, level=el, group=f'{kind}-x')
            b.add(pa, label, delta, 'credit', emp_id, dept, branch, cost=False, level=pl, group=f'{kind}-p')
            new[kind][str(emp_id)] = str(q2(amt))
    b.extra = {'provision': new, 'as_of': as_of.isoformat()}
    if not b.entries:
        raise Refused('The provisions have not changed since the last posting.')
    return b.save(user)


def build_cost_allocation(month, rows, user=None):
    """v1.50.0: the month's payroll cost moved from the employee's department to the projects / cost centres it was
    allocated to (Cr the salary cost on the employee's own department, Dr the same account tagged with the project /
    cost centre). rows: PayrollPlus.costalloc.compute()['rows']."""
    st = book_settings()
    b = Builder('cost_allocation', month.strftime('%Y-%m'), f'Payroll cost allocation {month:%B %Y}', month_end(month), f'Cost allocation {month:%Y-%m}')
    base = getattr(st, 'default_expense_account', '') or ''
    for r in rows:
        emp, dept, branch = r['employee_id'], r.get('department_id'), r.get('branch_id')
        acct, lvl = b.accts.find('allocation', 'salary', 'debit', emp, dept, branch, base)
        for sp in r['splits']:
            if sp.get('home') and sp['kind'] == 'department' and sp['id'] == dept:
                continue   # stays where payroll posted it
            amt = q2(sp['amount'])
            tag = {'project': 'project', 'cost_center': 'cost_center', 'department': 'department'}[sp['kind']]
            label = f'Salary cost – {sp.get("name") or tag}'
            b.add(acct, label, amt, 'debit', None, sp['id'] if sp['kind'] == 'department' else None, branch, cost=False, level=lvl,
                  group=f'alloc-{sp["kind"]}-{sp["id"]}', tags={} if sp['kind'] == 'department' else {tag: sp.get('name') or str(sp['id'])})
            b.add(acct, f'Salary cost moved – {r["name"]}', amt, 'credit', emp, dept, branch, cost=True, level=lvl, group='alloc-from')
    if not b.entries:
        raise Refused('Nothing is allocated away from the departments this month.')
    return b.save(user)


SETTLEMENT_PROVISION = {'gratuity': 'gratuity', 'leave': 'leave'}


def build_settlement(settlement_id, user=None):
    S = M('PayrollPlus', 'ExitSettlement')
    s = S.objects.filter(pk=settlement_id).first()
    if s is None:
        raise Refused('Final settlement not found.', 404)
    if s.status not in ('approved', 'paid'):
        raise Refused('Only an approved or paid final settlement can be posted.')
    st = book_settings()
    e = M('EmpManagement', 'emp_master').objects.filter(pk=s.employee_id).first()
    dept, branch = (e.emp_dept_id_id, e.emp_branch_id_id) if e else (None, None)
    # v1.107.10 (QA 1 by hand, B1079-13): posted at approval, before the payment, it took the last working day – a settlement approved and
    # paid in December for a last day in January was an expense of January while its payment (December) cleared the liability
    # first (Salaries payable in debit at the year end). Not paid yet: the earlier of the last working day and today.
    _acc = getattr(s, 'accounting_date', None) or s.paid_on
    if not _acc:
        _acc = min(d for d in (s.last_working_date, _zt_today()) if d)
    b = Builder('settlement', s.pk, f'Final settlement {s.number or s.pk} – {emp_name(e)}', _acc,
                s.number or f'Settlement {s.pk}', doc_date=s.paid_on or s.last_working_date)   # v1.62.11 (EOS settings): the accounting date first; v1.70.5: document = paid on / last day
    if e:
        b.dims.emps[e.pk] = e
    prov = {p.kind: p.amount for p in ProvisionBalance.objects.filter(employee_id=s.employee_id)}
    used = {}
    for ln in s.lines or []:
        amt = q2(ln.get('amount'))
        if not amt or ln.get('kind') not in ('earning', 'deduction'):
            continue
        key, label = ln.get('key') or 'other', ln.get('label') or ln.get('key')
        if str(key).startswith('other_') and ln.get('account'):   # v1.62.11 (EOS settings): the account entered on the other line
            b.add(ln['account'], label, amt, 'debit' if ln['kind'] == 'earning' else 'credit', e and e.pk, dept, branch,
                  cost=ln['kind'] == 'earning', level='employee', group=key)
            continue
        if str(key).startswith('recovery_') and ln.get('component_id') and ln['kind'] == 'deduction':   # v1.63.0 (item 28): a recovery's balance – the component's account
            acct, lvl = b.accts.find('settlement', key, 'credit', e and e.pk, dept, branch, '')
            if not acct:
                _c = M('PayrollManagement', 'SalaryComponent').objects.filter(pk=ln['component_id']).first()
                acct, lvl = b.accts.find('component', ln['component_id'], 'credit', e and e.pk, dept, branch, _comp_default(_c, st, 'credit') if _c else st.default_deduction_account)
            b.add(acct, label, amt, 'credit', e and e.pk, dept, branch, cost=False, level=lvl, group=key)
            continue
        if key == 'gratuity_adjustment':   # v1.62.11 (EOS settings): HR's gratuity adjustment – the gratuity expense (mapping first)
            acct, lvl = b.accts.find('settlement', key, 'debit' if ln['kind'] == 'earning' else 'credit', e and e.pk, dept, branch, '')
            if not acct:
                acct, lvl = b.accts.find('settlement', 'gratuity', 'debit', e and e.pk, dept, branch, st.gratuity_expense_account)
            b.add(acct, label, amt, 'debit' if ln['kind'] == 'earning' else 'credit', e and e.pk, dept, branch, cost=True, level=lvl, group=key)
            continue
        if ln['kind'] == 'earning' and str(key).startswith('held_'):   # v1.67.15 (C10): salary held on an earlier payslip – already an expense
            acct, lvl = b.accts.find('settlement', key, 'debit', e and e.pk, dept, branch, '')   # and in Salaries payable (payroll journal)
            if not acct:
                acct, lvl = b.accts.find('payable', 'net', 'debit', e and e.pk, dept, branch, st.payable_account)
            b.add(acct, label, amt, 'debit', e and e.pk, dept, branch, cost=False, level=lvl, group=key)
            continue
        if ln['kind'] == 'earning' and str(key).startswith('accrual_'):   # v1.62.7 (item 18): accrued balance paid at exit
            have = min(q2(ln.get('from_balance')), amt) if q2(ln.get('from_balance')) > 0 else ZERO
            if have:   # Dr the accrual liability for the balance, Dr expense for the days after the last payroll
                acct, lvl = b.accts.find('settlement', key, 'debit', e and e.pk, dept, branch, '')
                b.add(acct or ln.get('account') or '224005', f'{label} (accrued balance)', have, 'debit', e and e.pk, dept, branch, cost=False,
                      level=lvl, group=f'{key}-a')
            if amt - have:
                acct, lvl = b.accts.find('settlement', key, 'debit', e and e.pk, dept, branch, st.default_expense_account)
                b.add(acct, label, amt - have, 'debit', e and e.pk, dept, branch, cost=True, level=lvl, group=key)
            continue
        if ln['kind'] == 'earning':
            pk = SETTLEMENT_PROVISION.get(key)
            if pk is None and _v1660_air_posting() and (str(key) == 'air_ticket' or str(key).startswith('air_ticket_')):
                pk = 'air_ticket'   # v1.66.0 (item 118): air ticket lines of the settlement – from the air ticket provision first
            if pk:   # paid from the provision first, the rest is this month's expense
                have = min(q2(prov.get(pk, 0)) - q2(used.get(pk, 0)), amt) if q2(prov.get(pk, 0)) - q2(used.get(pk, 0)) > 0 else ZERO
                if have:
                    pa = {'gratuity': st.gratuity_provision_account, 'leave': st.leave_provision_account}.get(pk) or _v1660_air_accounts()[1]
                    acct, lvl = b.accts.find('provision', pk, 'credit', e and e.pk, dept, branch, pa)
                    b.add(acct, f'{label} (from provision)', have, 'debit', e and e.pk, dept, branch, cost=False, level=lvl, group=f'{key}-p')
                    used[pk] = str(q2(used.get(pk, 0)) + have)
                rest = amt - have
                default = {'gratuity': st.gratuity_expense_account, 'leave': st.leave_expense_account}.get(pk) or _v1660_air_accounts()[0]
            else:
                rest, default = amt, (ZEO_BASIC if getattr(st, 'zeo', False) and str(key) in ('salary', 'notice') and st._st.default_expense_account == '6100'
                                      else st.default_expense_account)   # v1.106.7 the final salary and notice pay are salaries and wages
            if rest:
                acct, lvl = b.accts.find('settlement', key, 'debit', e and e.pk, dept, branch, default)
                b.add(acct, label, rest, 'debit', e and e.pk, dept, branch, cost=True, level=lvl, group=key)
        else:
            # v1.67.11 (loans, item 117): a loan / advance recovered at exit repays its receivable unless a settlement mapping says otherwise
            _sd = _v16711_settle_default(key) or (ZEO_PENSION if getattr(st, 'zeo', False) and str(key).startswith('stat_') and _is_pension(type('c', (), {'code': key, 'name': label})())
                                                  and st._st.default_deduction_account == '2190' else st.default_deduction_account)   # v1.106.7
            acct, lvl = b.accts.find('settlement', key, 'credit', e and e.pk, dept, branch, _sd)
            b.add(acct, label, amt, 'credit', e and e.pk, dept, branch, cost=False, level=lvl, group=key)
    acct, lvl = b.accts.find('payable', 'settlement', 'credit', e and e.pk, dept, branch, st.settlement_payable_account)
    b.add(acct, 'Final settlement payable', q2(s.net), 'credit', e and e.pk, dept, branch, cost=False, level=lvl, group='net')
    b.extra = {'settlement_provision_used': used, 'employee_id': s.employee_id}
    try:   # v1.62.11 (EOS settings): the journal of the settlement journals (empty = the journal of Accounting › Settings)
        from PayrollPlus.eos_settings import settings as _eos_settings
        _jc = (_eos_settings().get('journal_code') or '').strip()
        if _jc:
            b.extra['journal_code'] = _jc
    except ImportError:
        pass
    return b.save(user)


# v1.107.2 (G9): the expense categories of the pack name accounts of the HR chart (6110 mileage … 6230 training). In ZEO Accounting's chart
# most of them do not exist – the expense claims journal was refused ("These accounts are not in the chart of accounts: 6140") – and two
# mean something else: 6150 is End-of-service benefits and 6160 Leave salary and air tickets, so a taxi claim was booked as gratuity.
# With ZEO Accounting keeping the books a pack code is read as the ZEO account below (made in the chart the first time when it is new).
EXPENSE_ZEO = {'6110': '7100', '6120': '7100', '6130': '7100', '6145': '7100', '6150': '7100', '6160': '7100', '6170': '7100',
               '6140': '6165', '6180': '6550', '6190': '6800', '6210': '6650', '6220': '7110', '6230': '6190', '6990': '7000'}
EXPENSE_ZEO_NEW = {'7100': ('Travel and transport', 'السفر والنقل'), '7110': ('Office supplies', 'لوازم مكتبية')}
EXPENSE_ZEO_CLASH = {'6150', '6160', '6190', '6990'}   # in ZEO's chart these are payroll / rounding accounts


def expense_category_code(code, books=None):
    code = str(code or '').strip()
    if not code or code not in EXPENSE_ZEO or not (zeo_books() if books is None else books):
        return code
    try:
        from ZeoLedger.models import GLAccount
        if code not in EXPENSE_ZEO_CLASH and GLAccount.objects.filter(code=code).exists():
            return code   # the company made this account itself
        new = EXPENSE_ZEO[code]
        if new in EXPENSE_ZEO_NEW and not GLAccount.objects.filter(code=new).exists():
            from ZeoLedger.closing import ensure_account
            ref = GLAccount.objects.filter(code='7000').first()
            ensure_account(new, EXPENSE_ZEO_NEW[new][0], getattr(ref, 'group', '') or 'expense', EXPENSE_ZEO_NEW[new][1])
        return new
    except Exception:   # noqa: BLE001 – the journal shows the account as it was
        return code


def expense_paid(report, user=None):
    """v1.107.2 (G10): an expense report reimbursed directly (bank / cash) made no journal for the payment – the expense claims journal
    credits "Reimbursements due" and that stayed open while the bank never showed the money paid. Once the report is in an expense
    claims journal and reimbursed directly: Dr Reimbursements due / Cr bank, dated the day reimbursed (source 'expense_pay')."""
    if getattr(report, 'status', '') != 'reimbursed' or report.reimburse_via != 'direct' or q2(report.amount_to_reimburse or 0) <= 0:
        return None
    if report.payroll_run_id:
        return None
    if JournalBatch.objects.filter(source='expense_pay', source_id=str(report.pk)).exclude(status__in=('reversed', 'cancelled')).exists():
        return None
    inj = [x for x in JournalBatch.objects.filter(source='expense').exclude(status__in=('reversed', 'cancelled')).values_list('rules', flat=True)
           if report.pk in ((x or {}).get('reports') or [])]
    if not inj:
        return None   # paid before its expense journal is built: build_expenses makes this journal then
    ES = M('ExpenseManagement', 'ExpenseSettings')
    est = ES.objects.order_by('id').first()
    e = M('EmpManagement', 'emp_master').objects.filter(pk=report.employee_id).first()
    dept, branch = (report.department_id or (e.emp_dept_id_id if e else None)), (report.branch_id or (e.emp_branch_id_id if e else None))
    b = Builder('expense_pay', str(report.pk), f'Expense report {report.number or report.pk} reimbursed', report.reimbursed_on or _zt_today(),
                (report.reimbursement_reference or report.number or f'Expenses {report.pk}')[:120])
    if e:
        b.dims.emps[e.pk] = e
    try:
        from PayrollPlus.pay_journal import _bank_default
        bank = _bank_default()
    except Exception:   # noqa: BLE001
        bank = '1010'
    amt = q2(report.amount_to_reimburse)
    b.add(zeo_code('expense_payable', est.payable_account if est else '2150'), 'Reimbursements due', amt, 'debit', report.employee_id, dept, branch, group='pay')
    b.add(bank, 'Reimbursed by bank', amt, 'credit', report.employee_id, dept, branch, group='bank')
    b.extra = {'report': report.pk}
    try:
        bt = b.save(user)
    except Refused:
        return None
    if bt.status == 'ready' and zeo_books() and settings().connector not in ('odoo', 'zoho'):
        transaction.on_commit(lambda pk=bt.pk: _ledger_quiet(pk, user))
    return bt


def build_expenses(date_from, date_to, user=None):
    """Approved / reimbursed expense reports of the period that are not in another journal yet."""
    Rep = M('ExpenseManagement', 'ExpenseReport')
    ES = M('ExpenseManagement', 'ExpenseSettings')
    est = ES.objects.order_by('id').first()
    done = set()
    for x in JournalBatch.objects.filter(source='expense').exclude(status__in=('reversed', 'cancelled')).values_list('rules', flat=True):
        done.update((x or {}).get('reports', []))
    qs = Rep.objects.filter(status__in=('approved', 'reimbursed'), approved_at__date__gte=date_from, approved_at__date__lte=date_to).exclude(pk__in=done)
    reps = list(qs.order_by('approved_at', 'id'))
    if not reps:
        raise Refused('No approved expense reports in this period that are not posted yet.')
    st = book_settings()
    b = Builder('expense', f'{date_from:%Y%m%d}-{date_to:%Y%m%d}', f'Expense claims {date_from:%d/%m/%Y} – {date_to:%d/%m/%Y}', date_to,
                f'Expenses {date_from:%Y-%m-%d}..{date_to:%Y-%m-%d}')
    Emp = M('EmpManagement', 'emp_master')
    emps = {e.pk: e for e in Emp.objects.filter(pk__in={r.employee_id for r in reps})}
    b.dims.emps.update(emps)
    exp_default = zeo_code('expense_default', (est.default_expense_account if est else '') or st.default_expense_account)
    # v1.67.22 (pending C12): air ticket claims (Air ticket settings › expense categories that are air tickets) are taken from the employee's
    # air ticket provision first – only with "Post the air ticket provision" on
    try:
        from PayrollPlus.air_policy import claim_provision_split as _v16722_split, accounts as _v16722_air_acc
        _air_take = _v16722_split([(r.employee_id, x.category_id, x.amount_aed) for r in reps for x in r.expenses.exclude(status='rejected')])
        _air_prov_acc = zeo_code('air_provision', _v16722_air_acc()[1])
    except ImportError:
        _air_take, _air_prov_acc = {}, ''
    _air_used = {}
    try:
        from PayrollPlus.air_policy import settings as _v16722_ast
        _air_cats = set(_v16722_ast().get('expense_category_ids') or [])
    except ImportError:
        _air_cats = set()
    for r in reps:
        e = emps.get(r.employee_id)
        branch = r.branch_id or (e.emp_branch_id_id if e else None)
        rdept = r.department_id or (e.emp_dept_id_id if e else None)
        for x in r.expenses.exclude(status='rejected').select_related('category'):
            dept = x.department_id or rdept
            _amt = q2(x.amount_aed)
            if x.category_id in _air_cats and q2(_air_take.get(r.employee_id, 0)) > 0:   # v1.67.22 (C12)
                _t = min(_amt, q2(_air_take[r.employee_id]))
                _air_take[r.employee_id] = q2(_air_take[r.employee_id]) - _t
                pa, pl = b.accts.find('provision', 'air_ticket', 'credit', r.employee_id, dept, branch, _air_prov_acc)
                b.add(pa, f'{x.category.name} (from air ticket provision)', _t, 'debit', r.employee_id, dept, branch, cost=False, level=pl, group=f'cat{x.category_id}p')
                _air_used[str(r.employee_id)] = str(q2(Decimal(str(_air_used.get(str(r.employee_id), 0))) + _t))
                _amt -= _t
                if not _amt:
                    continue
            acct, lvl = b.accts.find('expense', x.category_id, 'debit', r.employee_id, dept, branch,
                                     expense_category_code(x.category.gl_account) or exp_default)   # v1.107.2 (G9)
            b.add(acct, x.category.name, _amt, 'debit', r.employee_id, dept, branch, cost=True, level=lvl, group=f'cat{x.category_id}')
        if r.advance_applied:
            b.add(zeo_code('expense_advance', est.advance_account if est else '1450'), 'Advances used', r.advance_applied, 'credit', r.employee_id, rdept, branch, group='adv')
        if r.amount_to_reimburse:
            b.add(zeo_code('expense_payable', est.payable_account if est else '2150'), 'Reimbursements due', r.amount_to_reimburse, 'credit', r.employee_id, rdept, branch, group='pay')
    b.extra = {'reports': [r.pk for r in reps]}
    if _air_used:   # v1.67.22 (C12): taken off ProvisionBalance when the journal is posted / exported
        b.extra['air_provision_used'] = _air_used
    bt = b.save(user)
    for r in reps:   # v1.107.2 (G10) reports already reimbursed directly: their payment journal too
        if r.status == 'reimbursed' and r.reimburse_via == 'direct':
            transaction.on_commit(lambda r=r: expense_paid(r, user))
    return bt


# ------------------------------------------------------------------ v1.40.0 Property app (SRS 9.1 / 23) – one journal per Property document
# The Property app is a kit app: its hooks give the postable documents (accounting_items) and take the accounting number
# back (accounting_posted). Accounts come from AccountMap kind 'property' (key below); the default when the accountant
# has not mapped one yet. Dimensions: branch of the bill, employee (agent) of a commission; building has no dimension kind.
PROPERTY_ACCOUNTS = [   # (key, label, side, default account, group)
    ('receivable', 'Tenant / buyer receivable', 'debit', '1280', 'Property – balances'),
    ('receivable_owner', 'Owner receivable (owner bills)', 'debit', '1210', 'Property – balances'),
    ('deposit', 'Tenant deposits held (liability)', 'credit', '2440', 'Property – balances'),
    ('vat_output', 'VAT output (on invoices)', 'credit', '2210', 'Property – balances'),
    ('vat_input', 'VAT input (on vendor bills)', 'debit', '1350', 'Property – balances'),
    ('bank', 'Bank (transfers, cheques, direct debit)', 'debit', '1010', 'Property – cash and bank'),
    ('cash', 'Cash receipts', 'debit', '1000', 'Property – cash and bank'),
    ('card', 'Card / online receipts (clearing)', 'debit', '1015', 'Property – cash and bank'),
    ('income_rent', 'Rent income', 'credit', '4300', 'Property – income'),
    ('income_service', 'Service charge income', 'credit', '4310', 'Property – income'),
    ('income_utility', 'Utility recharge income', 'credit', '4315', 'Property – income'),
    ('income_fee', 'Fees income (late fee, reservation, admin)', 'credit', '4330', 'Property – income'),
    ('income_sale', 'Sale instalments (property sales)', 'credit', '4320', 'Property – income'),
    ('income_recharge', 'Maintenance recharge income', 'credit', '4335', 'Property – income'),
    ('income_other', 'Other property income', 'credit', '4390', 'Property – income'),
    ('income_mgmt', 'Management fee income (owner payouts)', 'credit', '4340', 'Property – income'),
    ('owner_payable', 'Owner payable (rent collected for owners)', 'credit', '2500', 'Property – payables'),
    ('agent_payable', 'Agent commission payable (employees)', 'credit', '2190', 'Property – payables'),
    ('broker_payable', 'Broker commission payable', 'credit', '2510', 'Property – payables'),
    ('vendor_payable', 'Vendor payable (maintenance)', 'credit', '2100', 'Property – payables'),
    ('commission_expense', 'Commission expense', 'debit', '6300', 'Property – expenses'),
    ('maintenance_expense', 'Maintenance / repairs expense', 'debit', '6400', 'Property – expenses'),
    # v1.105.2 rent invoiced ahead of the months it is for (released month by month), and government fees collected for the authority
    ('rent_advance', 'Rent received in advance / accrued rent', 'credit', '2450', 'Property – balances'),
    ('gov_fees', 'Government fees collected (Ejari, DLD … passed on)', 'credit', '2470', 'Property – payables'),
]
PROP_DEFAULT = {k: a for k, _, _, a, _ in PROPERTY_ACCOUNTS}
CHARGE_INCOME = {'rent': 'income_rent', 'service': 'income_service', 'utility': 'income_utility', 'fee': 'income_fee', 'sale': 'income_sale',
                 'maintenance': 'income_recharge', 'deposit': 'deposit', 'other': 'income_other', 'government': 'gov_fees'}
RECEIPT_ACCOUNT = {'cash': 'cash', 'card': 'card', 'online': 'card'}   # the rest (cheque, transfer, direct debit) → bank
PROP_KIND = {'prop_bill': 'bills', 'prop_receipt': 'receipts', 'prop_payout': 'payouts', 'prop_commission': 'commissions', 'prop_vendor': 'vendor_bills'}
PROP_SOURCES = tuple(PROP_KIND)


def ledger_chart():
    """v1.105.2 the account codes of ZEO Ledger's chart when ZEO Ledger keeps this company's books (else an empty set: no check)"""
    try:
        from zeo.appkit.engine import REGISTRY
        from ZeoApps.services import is_active
        if 'ZeoLedger' not in REGISTRY or not is_active('accounting'):
            return set()
        return set(M('ZeoLedger', 'GLAccount').objects.values_list('code', flat=True))
    except Exception:   # noqa: BLE001 – Ledger not installed
        return set()


def property_app():
    """The Property kit app when it is installed and activated in this company, else None."""
    try:
        from zeo.appkit.engine import other_app
        return other_app('ZeoProperty')
    except Exception:   # noqa: BLE001 – kit not loaded in this process
        return None


def property_items(kind, since=None):
    prop = property_app()
    return prop.hooks['accounting_items'](kind, since) if prop else []


def _prop_item(kind, pk):
    for it in property_items(kind, date(2000, 1, 1)):
        if it['id'] == int(pk):
            return it
    raise Refused(f'Property {kind.replace("_", " ")[:-1]} #{pk} not found (or not issued / posted yet).', 404)


PARTNER_KEYS = ('receivable', 'receivable_owner', 'owner_payable', 'broker_payable', 'vendor_payable', 'deposit')
EMIRATE_BOX = {'AZ': '1a', 'DU': '1b', 'SH': '1c', 'AJ': '1d', 'UQ': '1e', 'RK': '1f', 'FU': '1g'}   # v1.105.2 the VAT 201 box of a supply by emirate


def vat_tags(treatment, emirate, base=None):
    """v1.105.2 the VAT 201 box of a Property line (carried to ZEO Ledger in the line's analytics): standard rated → 1a–1g by emirate,
    zero rated → 4, exempt → 5, vendor bill → 9; out of scope → none. With base: the taxable line (its amount in the box), else the VAT line."""
    box = {'SR': EMIRATE_BOX.get(emirate or 'DU', '1b'), 'ZR': '4', 'EX': '5', 'IN': '9'}.get(treatment or '', '')
    if not box:
        return {}
    t = {'vat_box': box, 'emirate': emirate or ''}
    if base is not None:
        t['tax_base'] = str(q2(base))
    return t   # v1.44.0


class PropBuilder(Builder):
    def acct(self, key, emp=None, branch=None):
        """Account of a Property key: the mapped debit or credit account (whichever is filled), else the default."""
        a, lvl = self.accts.find('property', key, 'debit', emp, None, branch, '')
        if not a:
            a, lvl = self.accts.find('property', key, 'credit', emp, None, branch, PROP_DEFAULT.get(key, ''))
        return a, lvl

    def put(self, key, label, amount, side, emp=None, branch=None, group=None, partner=None, tags=None):
        a, lvl = self.acct(key, emp, branch)
        if a and q2(amount):   # v1.62.0: which ZEO key each account plays (receivable, income, VAT …) – for invoice / bill sync
            self.extra.setdefault('doc', {}).setdefault('roles', {})[a] = key
        self.add(a, label, amount, side, emp, None, branch, cost=True, level=lvl, group=group or key,
                 partner=partner if key in PARTNER_KEYS else None, tags=tags)


def build_prop_bill(pk, user=None):
    """Dr receivable (tenant / buyer, or the owner) / Cr income by charge kind (security deposit → deposits held), Cr VAT output.
    A credit note is the same entry the other way round.
    v1.105.2: rent of a unit managed for its owner → owner payable (the company collects it as the owner's agent, VAT included);
    rent of the company's own units → rent received in advance (released month by month); government fees → passed on;
    every line carries its VAT 201 box (1a–1g by emirate, 4 zero rated, 5 exempt)."""
    it = _prop_item('bills', pk)
    kind = 'Credit note' if it['credit'] else 'Invoice'
    b = PropBuilder('prop_bill', it['id'], f"{kind} {it['number']} – {it['party']} – {it['charge']}"[:200], it['date'], it['number'])
    dr, cr = ('credit', 'debit') if it['credit'] else ('debit', 'credit')
    sign = -1 if it['credit'] else 1
    br = it.get('branch')
    desc = it.get('description') or it['charge']
    b.put('receivable_owner' if it.get('party_kind') == 'owner' else 'receivable', f"{it['party']} – {it['number']}", it['total'], dr, branch=br,
          partner=it.get('partner_id'))
    unit = it.get('unit') or ''
    ck = it.get('charge_kind')
    managed = bool(it.get('managed')) and ck in ('rent', 'service', 'utility')
    if ck == 'deposit' or ck == 'government':
        key = CHARGE_INCOME[ck]
    elif managed:
        key = 'owner_payable'
    elif it.get('advance'):
        key = 'rent_advance'
    else:
        key = CHARGE_INCOME.get(ck, 'income_other')
    tr, em = (it.get('treatment') or ''), (it.get('emirate') or '')
    label = desc if unit in desc else f'{desc} {unit}'.strip()
    if managed:
        b.put('owner_payable', f"{label} – for {it.get('owner') or 'the owner'}", it['total'], cr, branch=br, partner=it.get('owner_partner_id'))
    else:
        b.put(key, label, it['amount'], cr, branch=br, tags=vat_tags(tr, em, sign * Decimal(str(it['amount']))) if key not in ('deposit', 'gov_fees') else None)
        b.put('vat_output', f"VAT – {it['number']}", it.get('vat') or 0, cr, branch=br, tags=vat_tags(tr, em) if tr == 'SR' else None)
    b.extra = {'prop_kind': 'bills', 'prop_id': it['id'], 'building': it.get('building', ''),
               'doc': {**b.extra.get('doc', {}), 'kind': 'credit_note' if it['credit'] else 'invoice', 'number': it['number'],
                       'date': str(it['date']), 'due': str(it.get('due') or it['date']), 'party': it['party'], 'charge': it['charge'],
                       'description': desc, 'unit': unit, 'amount': float(it['amount']), 'vat': float(it.get('vat') or 0),
                       'total': float(it['total']), 'treatment': tr, 'emirate': em}}   # v1.62.0
    return b.save(user)


def build_prop_recognition(key, user=None):
    """v1.105.2 rent earned in a month (straight line over the lease, rent-free days spread): Dr rent received in advance / Cr rent income.
    Kept under the invoices source as S<lease>-<yyyymm>."""
    it = None
    for x in property_items('recognitions', date(2000, 1, 1)):
        if x['key'] == key:
            it = x
            break
    if it is None:
        raise Refused(f'Rent recognition {key} not found.', 404)
    b = PropBuilder('prop_bill', key, f"Rent earned {it['month']:%m/%Y} – lease {it['lease']} – {it['party']}"[:200], it['date'], f"{it['lease']}/{it['month']:%Y%m}")
    b.put('rent_advance', f"Rent earned {it['month']:%m/%Y} – {it['lease']}", it['amount'], 'debit', branch=it.get('branch'))
    b.put('income_rent', f"Rent {it['month']:%m/%Y} – {it['unit']}", it['amount'], 'credit', branch=it.get('branch'))
    b.extra = {'prop_kind': 'recognitions', 'prop_id': it['id']}
    return b.save(user)


def _deposit_billed(bill_number):
    """Was the deposit bill itself journalled (Dr receivable / Cr deposits held)? Then the receipt clears the receivable."""
    try:
        from ZeoProperty.models import Bill
        pk = Bill.objects.filter(number=bill_number).values_list('pk', flat=True).first()
    except Exception:   # noqa: BLE001
        return False
    return bool(pk) and JournalBatch.objects.filter(source='prop_bill', source_id=str(pk)).exclude(status__in=('cancelled', 'reversed')).exists()


def build_prop_receipt(pk, user=None):
    """Dr bank / cash / card (by method) / Cr receivable per allocated bill; the deposit part goes straight to the deposits
    liability when the deposit bill was never journalled. Money not allocated yet stays on the receivable (advance)."""
    it = _prop_item('receipts', pk)
    b = PropBuilder('prop_receipt', it['id'], f"Receipt {it['number']} – {it['party']}"[:200], it['date'], it['number'])
    # v1.106.5 the owners' money (rent of the units managed for them) goes to the trust bank account of Settings › Property
    trust = q2(it.get('trust_amount') or 0) if (it.get('trust_account') and it['method'] != 'deposit') else ZERO
    main = q2(it['amount']) - trust
    if trust > 0:
        b.add(it['trust_account'], f"{it['number']} owners' money {it.get('reference') or it['method']}".strip(), trust, 'debit', cost=True, group='trust')
    if it['method'] == 'deposit':   # v1.105.2 the held security deposit applied to the tenant's bills at move-out
        b.put('deposit', f"{it['number']} deposit applied – {it['party']}", it['amount'], 'debit', partner=it.get('partner_id'))
    elif main <= 0:
        pass
    elif it.get('bank_account'):   # v1.105.2 the bank account of the Ledger bank journal chosen in Settings › Property (bank statement matching)
        b.add(it['bank_account'], f"{it['number']} {it.get('reference') or it['method']}".strip(), main, 'debit', cost=True, group='bank')
    else:
        b.put(RECEIPT_ACCOUNT.get(it['method'], 'bank'), f"{it['number']} {it.get('reference') or it['method']}".strip(), main, 'debit')
    alloc = ZERO
    for a in it.get('bills') or []:
        key = 'deposit' if a.get('deposit') and not _deposit_billed(a['bill']) else 'receivable'
        if it.get('owner'):   # v1.105.2 money an owner pays in is held for the owner (settled on the owner statement)
            key = 'owner_payable'
        b.put(key, f"{it['party']} – {a['bill']}", a['amount'], 'credit', group=f"{key}-{a['bill']}", partner=it.get('partner_id'))
        alloc += q2(a['amount'])
    rest = q2(it['amount']) - alloc
    if rest > 0:
        b.put('owner_payable' if it.get('owner') else 'receivable', f"{it['party']} – unallocated", rest, 'credit', group='unalloc', partner=it.get('partner_id'))
    b.extra = {'prop_kind': 'receipts', 'prop_id': it['id'],
               'doc': {**b.extra.get('doc', {}), 'kind': 'payment', 'number': it['number'], 'date': str(it['date']), 'party': it['party'],
                       'amount': float(it['amount']), 'method': it['method'], 'reference': it.get('reference') or '',
                       'bills': [{'bill': a['bill'], 'amount': float(a['amount'])} for a in it.get('bills') or []]}}   # v1.62.0
    return b.save(user)


REFUND_ACCOUNT = {'deposit': 'deposit', 'reservation': 'income_fee'}   # sale / overpayment / other → the receivable


def build_prop_refund(pk, user=None):
    """Dr deposits held (reservation fee: fees income; others: receivable) / Cr bank. Kept under the receipts source as R<id>."""
    it = _prop_item('refunds', pk)
    b = PropBuilder('prop_receipt', f"R{it['id']}", f"Refund {it['number']} – {it['party']}"[:200], it['date'], it['number'])
    b.put(REFUND_ACCOUNT.get(it.get('kind'), 'receivable'), f"Refund {it.get('kind', '')} – {it['party']}", it['amount'], 'debit', partner=it.get('partner_id'))
    b.put('bank', f"{it['number']} {it.get('reference') or ''}".strip(), it['amount'], 'credit')
    b.extra = {'prop_kind': 'refunds', 'prop_id': it['id']}
    return b.save(user)


def build_prop_payout(pk, user=None):
    """Dr owner payable (net + management fees) / Cr bank (net) / Cr management fee income (fees)."""
    it = _prop_item('payouts', pk)
    b = PropBuilder('prop_payout', it['id'], f"Owner payout {it['number']} – {it['owner']}"[:200], it['date'], it['number'])
    net, fees, fvat = q2(it['net']), q2(it.get('fees') or 0), q2(it.get('fee_vat') or 0)
    em = it.get('emirate') or ''
    obills = q2(it.get('owner_bills') or 0)   # v1.105.2 the owner's bills (expenses, leasing fees) deducted on the statement are settled by it
    b.put('owner_payable', f"{it['owner']} – {it['number']}", net + fees + fvat + obills, 'debit', partner=it.get('partner_id'))
    b.put('receivable_owner', f"Owner bills deducted – {it['number']}", obills, 'credit', partner=it.get('partner_id'))
    if it.get('bank_account'):   # v1.106.5 paid out of the trust bank account of the owners' money
        b.add(it['bank_account'], f"Payout {it['number']}", net, 'credit', cost=True, group='trust')
    else:
        b.put('bank', f"Payout {it['number']}", net, 'credit')
    # v1.105.2 the management fee is a standard-rated service (5 %), on the company's VAT return
    b.put('income_mgmt', f"Management fees – {it['owner']}", fees, 'credit', tags=vat_tags('SR', em, fees) if fvat else None)
    b.put('vat_output', f"VAT on fees – {it['number']}", fvat, 'credit', tags=vat_tags('SR', em))
    b.extra = {'prop_kind': 'payouts', 'prop_id': it['id'], 'collected': it.get('collected'), 'expenses': it.get('expenses')}
    return b.save(user)


def build_prop_commission(pk, user=None):
    """Dr commission expense / Cr agent payable (employee dimension) or broker payable."""
    it = _prop_item('commissions', pk)
    emp = it.get('employee_id') if not it.get('broker') else None
    b = PropBuilder('prop_commission', it['id'], f"Commission {it['number']} – {it['agent']}"[:200], it['date'], it['number'])
    if emp:
        b.dims.emp(emp)
    b.put('commission_expense', f"Commission {it['number']} – {it['agent']}", it['amount'], 'debit', emp=emp)
    b.put('broker_payable' if it.get('broker') else 'agent_payable', f"{it['agent']} – {it['number']}", it['amount'], 'credit', emp=emp,
          partner=it.get('partner_id'))
    b.extra = {'prop_kind': 'commissions', 'prop_id': it['id']}
    return b.save(user)


def build_prop_vendor(pk, user=None):
    """Purchase order with the vendor's invoice matched: Dr maintenance expense (+ VAT input when the item carries a vat) / Cr vendor payable."""
    it = _prop_item('vendor_bills', pk)
    b = PropBuilder('prop_vendor', it['id'], f"Vendor bill {it.get('invoice_no') or it['number']} – {it['vendor']}"[:200], it['date'], it.get('invoice_no') or it['number'])
    vat = q2(it.get('vat') or 0)   # v1.105.2 the VAT of the vendor's invoice (the purchase order has its VAT %) – recoverable, box 9
    b.put('maintenance_expense', f"{it.get('description') or it['number']} – {it['vendor']}", q2(it['amount']) - vat, 'debit',
          tags=vat_tags('IN', '', q2(it['amount']) - vat) if vat else None)
    b.put('vat_input', f"VAT – {it.get('invoice_no') or it['number']}", vat, 'debit', tags=vat_tags('IN', ''))
    b.put('vendor_payable', f"{it['vendor']} – {it.get('invoice_no') or it['number']}", it['amount'], 'credit', partner=it.get('partner_id'))
    b.extra = {'prop_kind': 'vendor_bills', 'prop_id': it['id'],
               'doc': {**b.extra.get('doc', {}), 'kind': 'bill', 'number': it['number'], 'invoice_no': it.get('invoice_no') or it['number'],
                       'date': str(it['date']), 'party': it['vendor'], 'description': it.get('description') or it['number'],
                       'amount': float(it['amount']) - float(vat), 'vat': float(vat), 'total': float(it['amount'])}}   # v1.62.0
    return b.save(user)


PROP_BUILD = {'prop_bill': build_prop_bill, 'prop_receipt': build_prop_receipt, 'prop_payout': build_prop_payout,
              'prop_commission': build_prop_commission, 'prop_vendor': build_prop_vendor}


def build_property(source, pk, user=None):
    if property_app() is None:
        raise Refused('The Property app is not active in this company.')
    if pk in (None, ''):   # v1.105.2 no document given (was a server error)
        raise Refused('Choose the Property documents to journal.')
    if source == 'prop_receipt' and str(pk).upper().startswith('R'):
        return build_prop_refund(int(str(pk)[1:]), user)
    if source == 'prop_bill' and str(pk).upper().startswith('S'):   # v1.105.2 rent earned in a month
        return build_prop_recognition(str(pk).upper(), user)
    return PROP_BUILD[source](int(pk), user)


def property_posted(batch, status='posted', paid=False):
    """Tell the Property app the number of the journal in the accounting app (after post / export / ack / reversal)."""
    prop = property_app()
    r = batch.rules or {}
    if prop is None or batch.source not in PROP_SOURCES or not r.get('prop_id'):
        return
    ref = '' if status == 'not_sent' else (batch.external_ref or batch.number)
    try:
        prop.hooks['accounting_posted'](r.get('prop_kind') or PROP_KIND[batch.source], r['prop_id'], ref, status=status, paid=paid)
    except Exception as ex:   # noqa: BLE001 – never block the posting
        log.exception('property_posted %s', batch.pk)
        logit(batch, 'property', False, ex)


def property_check_paid(user=None):
    """Odoo: read payment_state of the posted Property invoices and tell Property the ones that are paid / in payment.
    TODO v1.40.0: Zoho Books journals carry no payment state – only Odoo is read."""
    st = settings()
    if st.connector != 'odoo':
        raise Refused('Only Odoo reports the payment state of an invoice.')
    con = connector(st)
    qs = JournalBatch.objects.filter(source='prop_bill', status='posted', connector='odoo').exclude(external_id='')
    todo = {int(b.external_id): b for b in qs if not (b.rules or {}).get('paid')}
    if not todo:
        return {'checked': 0, 'paid': 0}
    rows = con.call('account.move', 'read', ids=list(todo), fields=['payment_state'])
    n = 0
    for r in rows or []:
        b = todo.get(r.get('id'))
        if b and r.get('payment_state') in ('paid', 'in_payment'):
            b.rules = {**(b.rules or {}), 'paid': r['payment_state']}
            b.save(update_fields=['rules'])
            property_posted(b, 'posted', paid=True)
            logit(b, 'paid', True, r['payment_state'], user)
            n += 1
    return {'checked': len(todo), 'paid': n}


def _prop_auto(source, pk):
    """Property tells us a document is done (property_payout / property_refund / property_vendor_bill): build when auto_build is on."""
    st = settings()
    if not st.auto_build or property_app() is None:
        return None
    try:
        b = build_property(source, pk)
    except Refused as ex:
        log.info('%s %s not built: %s', source, pk, ex.message)
        return None
    hooks_fire('journal.ready', b)
    if st.auto_post and b.status == 'ready' and st.connector in ('odoo', 'zoho'):
        transaction.on_commit(lambda: _post_quiet(b.pk))
    return b.pk


# Hooks the Property app calls through zeo.appkit.engine.call(app, 'ZeoAccounting', name, pk). ZeoAccounting is not a kit
# app (not in REGISTRY), so those calls are no-ops today; register HOOKS on an App instance when it becomes one.
HOOKS = {'property_payout': lambda pk: _prop_auto('prop_payout', pk), 'property_refund': lambda pk: _prop_auto('prop_receipt', f'R{pk}'),
         'property_vendor_bill': lambda pk: _prop_auto('prop_vendor', pk)}


def recheck(batch, user=None):
    """Build the batch again from its source (after a mapping was filled in)."""
    if batch.status not in ('draft', 'ready', 'failed'):
        raise Refused('Only a draft, ready or failed journal can be checked again.')
    if batch.source in PROP_SOURCES:   # v1.40.0
        return build_property(batch.source, batch.source_id, user)
    if batch.source in ('prj_invoice', 'prj_payment'):   # v1.67.14 (billing connectors)
        from .projects_billing import build as _prj_build
        return _prj_build(batch.source, batch.source_id, user)
    if batch.source == 'payroll':
        return build_payroll(int(batch.source_id), user)
    if batch.source == 'settlement':
        return build_settlement(int(batch.source_id), user)
    if batch.source == 'provision':
        return build_provisions(date.fromisoformat(batch.rules.get('as_of')), user)
    if batch.source == 'expense':
        return _rebuild_expenses(batch, user)
    raise Refused('This journal cannot be rebuilt.')


@transaction.atomic
def _rebuild_expenses(batch, user):
    a, b = batch.source_id.split('-')
    batch.rules = {}
    batch.status = 'cancelled'
    batch.save(update_fields=['rules', 'status'])   # let its reports be picked up again
    return build_expenses(date(int(a[:4]), int(a[4:6]), int(a[6:])), date(int(b[:4]), int(b[4:6]), int(b[6:])), user)


# ------------------------------------------------------------------ after posting / exporting
def _apply_provisions(batch, undo=False):
    r = batch.rules or {}
    if batch.source == 'provision':
        as_of = date.fromisoformat(r.get('as_of'))
        if not undo:
            prev = {}
            for kind, rows in (r.get('provision') or {}).items():
                for emp, amt in rows.items():
                    p, _ = ProvisionBalance.objects.get_or_create(kind=kind, employee_id=int(emp), defaults={'as_of': as_of})
                    prev.setdefault(kind, {})[emp] = str(p.amount)
                    p.amount, p.as_of, p.batch = Decimal(amt), as_of, batch
                    p.save()
            batch.rules = {**r, 'provision_before': prev}
            batch.save(update_fields=['rules'])
        else:
            for kind, rows in (r.get('provision_before') or {}).items():
                for emp, amt in rows.items():
                    ProvisionBalance.objects.filter(kind=kind, employee_id=int(emp)).update(amount=Decimal(amt))
    elif batch.source in ('payroll', 'expense', 'air_ticket') and r.get('air_provision_used'):   # v1.66.0 (item 118); v1.67.22 (C12) claims, bought tickets
        for emp, amt in r['air_provision_used'].items():
            p = ProvisionBalance.objects.filter(kind='air_ticket', employee_id=int(emp)).first()
            if p:
                p.amount = p.amount + Decimal(amt) if undo else max(ZERO, p.amount - Decimal(amt))
                p.save(update_fields=['amount'])
    elif batch.source == 'settlement':
        emp = r.get('employee_id')
        for kind, amt in (r.get('settlement_provision_used') or {}).items():
            p = ProvisionBalance.objects.filter(kind=kind, employee_id=emp).first()
            if p:
                p.amount = p.amount + Decimal(amt) if undo else max(ZERO, p.amount - Decimal(amt))
                p.save(update_fields=['amount'])


def mark_done(batch, status, user=None, external_id='', external_ref=''):
    batch.status = status
    batch.posted_at = timezone.now()
    batch.posted_by = user if getattr(user, 'pk', None) else None
    if external_id:
        batch.external_id = str(external_id)
    if external_ref:
        batch.external_ref = str(external_ref)
    batch.last_error = ''
    batch.save()
    _apply_provisions(batch)
    property_posted(batch, 'posted' if status == 'posted' else 'exported')   # v1.40.0
    if batch.source in ('prj_invoice', 'prj_payment'):   # v1.67.14 (billing connectors): sync status on the Projects invoice
        from .projects_billing import posted as _prj_posted
        _prj_posted(batch)
    if batch.source in ('sal_invoice', 'pur_bill'):   # v1.89.0 (#192) the number given by the connected accounting, the journal number
        from .trade_billing import _write_back
        _write_back(batch)
    hooks_fire('journal.posted' if status == 'posted' else 'journal.exported', batch)


# ------------------------------------------------------------------ v1.67.28 branch connections
def branch_connection_ids():
    from .models import BranchConnection
    return set(BranchConnection.objects.filter(active=True).values_list('branch_id', flat=True))


def branch_connection(branch_id):
    from .models import BranchConnection
    return BranchConnection.objects.filter(branch_id=branch_id, active=True).first() if branch_id is not None else None


class BranchSettings:
    """The company AccountingSettings with the branch's own connection on top: the address, database / organisation, login,
    keys and (when given) the journal of the branch; every posting rule stays the company's. save() keeps the branch's
    tokens (Zoho refreshes the access token)."""
    OWN = ('connector', 'odoo_url', 'odoo_db', 'odoo_login', 'odoo_api', 'odoo_company_id', 'zoho_api_domain', 'zoho_accounts_domain',
           'zoho_org_id', 'zoho_client_id', 'secrets')

    def __init__(self, st, bc):
        object.__setattr__(self, '_st', st)
        object.__setattr__(self, '_bc', bc)

    def __getattr__(self, name):
        bc = object.__getattribute__(self, '_bc')
        if name in BranchSettings.OWN:
            return getattr(bc, name)
        if name == 'journal_code' and bc.journal_code:
            return bc.journal_code
        return getattr(object.__getattribute__(self, '_st'), name)

    def __setattr__(self, name, value):
        setattr(self._bc if name in BranchSettings.OWN else self._st, name, value)

    def save(self, *a, **kw):
        fields = kw.get('update_fields')
        if fields is None or set(fields) & set(BranchSettings.OWN):
            self._bc.save()
        if fields is not None and set(fields) - set(BranchSettings.OWN):
            self._st.save(update_fields=[f for f in fields if f not in BranchSettings.OWN])


def settings_for(branch_id=None):
    """the settings a journal of this branch is posted with (the company's when the branch has no connection of its own)"""
    st = settings()
    bc = branch_connection(branch_id)
    return BranchSettings(st, bc) if bc else st


# ------------------------------------------------------------------ posting
def connector(st=None):
    st = st or settings()
    if st.connector == 'odoo':
        from .connectors.odoo import Odoo
        return Odoo(st)
    if st.connector == 'zoho':
        from .connectors.zoho import Zoho
        return Zoho(st)
    return None


def post(batch, user=None):
    st = settings_for(batch.branch_id) if batch.branch_id is not None and (batch.rules or {}).get('branch_connection') is not None else settings()
    if batch.source == 'reversal' and batch.reversal_of_id and (batch.reversal_of.rules or {}).get('branch_connection') is not None:
        st = settings_for(batch.reversal_of.branch_id)   # v1.67.28: a reversal goes where the journal went
    if batch.status in DONE:
        return batch
    if batch.status not in ('ready', 'failed'):
        raise Refused('Fix the problems first – the journal is not ready to post.', problems=batch.problems)
    if any(p.get('block') for p in batch.problems or []):
        raise Refused('Fix the problems first.', problems=batch.problems)
    pp = period_problem(batch.date)   # v1.70.5: the period may have been closed after the journal was built
    if pp:
        raise Refused(pp['text'], problems=[pp])
    if batch.connector == 'ledger' or (batch.source != 'reversal' and batch.connector not in ('odoo', 'zoho') and st.connector not in ('odoo', 'zoho')
                                       and zeo_books()):
        return post_to_ledger(batch, user)   # v1.106.7 ZEO Accounting keeps the books (a reversal of a journal entered there too)
    if batch.source == 'reversal' and batch.connector and batch.connector != st.connector:
        raise Refused(f'This reversal belongs to {batch.connector.title()} – enter it there and mark it as exported.')
    con = connector(st)
    if con is None:
        raise Refused('No accounting application is connected – download the journal (Excel / CSV) or let the other application pull it.')
    with transaction.atomic():
        b = JournalBatch.objects.select_for_update().get(pk=batch.pk)
        if b.status in DONE or b.status == 'posting':
            return b
        b.status, b.attempts, b.connector = 'posting', b.attempts + 1, st.connector
        b.save(update_fields=['status', 'attempts', 'connector'])
    try:
        kind = document_kind(b, st)
        if b.source == 'reversal' and b.reversal_of_id and (b.reversal_of.rules or {}).get('style') == 'documents' and hasattr(con, 'reverse_document'):
            ext_id, ext_ref = con.reverse_document(b.reversal_of, b)   # v1.62.0 credit note / cancelled payment instead of a JV
        elif kind and hasattr(con, 'post_document'):
            if kind == 'payment':
                _invoice_ids(b)
            ext_id, ext_ref = con.post_document(b, kind)   # v1.62.0 customer invoice / credit note, customer payment, vendor bill
            b.rules = {**(b.rules or {}), 'style': 'documents', 'doc_kind': kind}
            b.save(update_fields=['rules'])
        else:
            ext_id, ext_ref = con.post(b)
    except Exception as ex:   # noqa: BLE001 – every failure is shown on the journal and retried
        b.status, b.last_error = 'failed', str(ex)[:2000]
        b.save(update_fields=['status', 'last_error'])
        logit(b, 'post', False, ex, user)
        # v1.106.13 (QA 7/16): "refused" also when the application could not be reached – say which, and that the journal waits
        txt = str(ex)
        if 'cannot be reached' in txt or 'too many requests' in txt or ' 50' in txt[:40]:
            raise Refused(f'Not posted – {txt}. The journal is kept as "Failed" and is posted again every hour (or press Post).', status=503)
        raise Refused(f'The accounting application refused the journal: {txt}', status=502)
    mark_done(b, 'posted', user, ext_id, ext_ref)
    logit(b, 'post', True, f'{st.connector} {ext_ref or ext_id}', user)
    return b


def _acting(user=None):
    """v1.106.13 (QA 5/16 – history): the user given, else the signed-in user of the request being served (journals built and
    posted on their own – stock, Property, payroll – had no "made by" / "posted by"); None in a background job."""
    if getattr(user, 'pk', None):
        return user
    try:
        from Chatter.tracking import current_request
        r = current_request()
        u = getattr(r, 'user', None) if r is not None else None
        return u if (u is not None and getattr(u, 'is_authenticated', False) and getattr(u, 'pk', None)) else None
    except Exception:   # noqa: BLE001
        return None


def post_to_ledger(batch, user=None):
    """v1.106.7 the payroll, provision, final settlement and expense journals go into ZEO Accounting like the stock journals (1.106.6):
    they waited as "Ready to post" until someone pressed "Post the journals of the other apps" in Accounting."""
    from ZeoLedger import services as LS
    try:
        with transaction.atomic():
            b = JournalBatch.objects.select_for_update().get(pk=batch.pk)
            if b.status in DONE:
                return b
            LS.import_outbox(b, user if getattr(user, 'pk', None) else None, make_missing=False)
            who = _acting(user)   # v1.106.13 (QA 5/16) the journals posted on their own show who caused them
            if who is not None:
                JournalBatch.objects.filter(pk=b.pk).update(posted_by=who)
    except LS.LedgerError as ex:
        raise Refused(f'ZEO Accounting refused the journal: {getattr(ex, "message", ex)}', status=409)
    b.refresh_from_db()
    logit(b, 'post', True, f'ledger {b.external_ref}', user)
    hooks_fire('journal.posted', b)
    return b


def _ledger_quiet(pk, user=None):
    try:
        b = JournalBatch.objects.filter(pk=pk, status='ready').first()
        if b is not None:
            post_to_ledger(b, user)
    except Refused as ex:
        log.info('journal %s left ready to post: %s', pk, ex.message)


def document_kind(batch, st=None):
    """v1.62.0: 'invoice' / 'credit_note' / 'payment' / 'bill' when the company sends documents instead of journal vouchers,
    else None. Only Property invoices and credit notes, receipts (not refunds) and vendor bills are documents; payroll,
    provisions, settlements, expenses, owner payouts, commissions and refunds always go as journal vouchers."""
    st = st or settings()
    if batch.source in ('sal_invoice', 'pur_bill') and st.connector in ('odoo', 'zoho'):   # v1.89.0 (#192) made there: always a document
        from .trade_billing import doc_kind
        return doc_kind(batch)
    if st.post_style != 'documents' or st.connector not in ('odoo', 'zoho'):
        return None
    doc = (batch.rules or {}).get('doc') or {}
    if batch.source == 'prop_bill':
        return doc.get('kind') or 'invoice'
    if batch.source == 'prop_receipt' and not str(batch.source_id).upper().startswith('R'):
        return 'payment'
    if batch.source == 'prop_vendor':
        return 'bill'
    if batch.source == 'prj_invoice':   # v1.67.14 (billing connectors)
        return 'invoice'
    if batch.source == 'prj_payment':
        return 'payment'
    return None


def _invoice_ids(batch):
    """v1.62.0: the ids in the accounting app of the invoices a receipt pays (bills synced as documents), on rules['doc']['bills']."""
    doc = (batch.rules or {}).get('doc') or {}
    nums = [x['bill'] for x in doc.get('bills') or []]
    if not nums:
        return
    found = {}
    for jb in JournalBatch.objects.filter(source__in=('prop_bill', 'prj_invoice'), reference__in=nums, status='posted').exclude(external_id=''):   # v1.67.14 + Projects invoices
        if (jb.rules or {}).get('style') == 'documents' and jb.connector == batch.connector:
            found[jb.reference] = jb.external_id
    for x in doc['bills']:
        x['invoice_id'] = found.get(x['bill'], '')
    batch.rules = {**batch.rules, 'doc': doc}
    batch.save(update_fields=['rules'])


@transaction.atomic
def reverse(batch, user=None, on=None):
    """A posted / exported journal is never edited: a reversing journal (debits and credits swapped) is made and posted, and
    the source can be built again."""
    if batch.status not in DONE:
        raise Refused('Only a posted or exported journal can be reversed.')
    on = on or _zt_today()
    pp = period_problem(on)   # v1.70.5: not into a closed period
    if pp:
        raise Refused(pp['text'].replace('Change the posting date of the journal.', 'Give a later reversal date.'))
    r = JournalBatch.objects.create(source='reversal', source_id=str(batch.pk), source_label=f'Reversal of {batch.number} – {batch.source_label}'[:200],
                                    date=on, document_date=on, reference=f'Reversal {batch.number}', connector=batch.connector, reversal_of=batch,
                                    total_debit=batch.total_credit, total_credit=batch.total_debit, lines_count=batch.lines_count,
                                    idempotency_key=f'reversal:{batch.pk}', rules=batch.rules, status='ready',
                                    created_by=_acting(user), branch_id=batch.branch_id)   # v1.106.13
    r.number = f'ZJ-{on:%Y}-{r.pk:05d}'
    r.save(update_fields=['number'])
    JournalLine.objects.bulk_create([JournalLine(batch=r, seq=l.seq, account=l.account, base_account=l.base_account, label=f'Reversal – {l.label}'[:255],
                                                 debit=l.credit, credit=l.debit, department_id=l.department_id, department=l.department,
                                                 employee_id=l.employee_id, employee=l.employee, branch_id=l.branch_id, branch=l.branch,
                                                 analytics=l.analytics, partner_ref=l.partner_ref) for l in batch.lines.all()])
    batch.status = 'reversed'
    batch.save(update_fields=['status'])
    _apply_provisions(batch, undo=True)
    property_posted(batch, 'not_sent')   # v1.40.0: the Property document can be journalled again
    logit(batch, 'reverse', True, r.number, user)
    if batch.connector in ('odoo', 'zoho') and batch.external_id:   # posted there – post the reversal there too
        _via = settings_for(batch.branch_id) if (batch.rules or {}).get('branch_connection') is not None else settings()   # v1.67.28
        if batch.connector == _via.connector:
            transaction.on_commit(lambda: _post_quiet(r.pk, user))
        else:   # the company has moved to another application since: the reversal is entered there by hand
            r.problems = [{'code': 'connector', 'block': True, 'text': f'{batch.number} was posted to {batch.connector.title()}, which is no longer '
                           f'connected – enter this reversal there by hand (Excel) and mark it as exported.'}]
            r.status = 'draft'
            r.save(update_fields=['problems', 'status'])
    elif batch.connector == 'ledger' and batch.external_id:   # v1.106.7 entered in ZEO Accounting: the reversal is entered there too
        transaction.on_commit(lambda: _ledger_quiet(r.pk, user))
    return r


def _post_quiet(pk, user=None):
    try:
        post(JournalBatch.objects.get(pk=pk), user)
    except Refused as ex:
        log.warning('reversal %s not posted: %s', pk, ex.message)


def cancel(batch, user=None):
    if batch.status not in ('draft', 'ready', 'failed'):
        raise Refused('Only a journal that was not posted can be cancelled.')
    batch.status = 'cancelled'
    batch.save(update_fields=['status'])
    logit(batch, 'cancel', True, '', user)
    return batch


# ------------------------------------------------------------------ export (Tally, Sage, QuickBooks, Xero … or any other app)
EXPORT_COLS = ['Journal', 'Date', 'Reference', 'Line', 'Account', 'Base account', 'Description', 'Debit', 'Credit', 'Department', 'Department code',
               'Employee', 'Employee code', 'Branch', 'Analytic department', 'Analytic employee', 'Analytic branch', 'Partner',
               'Document date']   # v1.70.5: "Date" stays the posting date (the column the import templates already use); the document date is added last


def export_rows(batches):
    d = Dims()
    for b in batches:
        for l in b.lines.all():
            yield [b.number, b.date.isoformat(), b.reference, l.seq, l.account, l.base_account, l.label, float(l.debit), float(l.credit),
                   l.department, d.code('department', l.department_id) if l.department_id else '', l.employee,
                   d.code('employee', l.employee_id) if l.employee_id else '', l.branch, l.analytics.get('department', l.department if b.rules.get('department') in ('analytic', 'both') else ''),
                   l.analytics.get('employee', ''), l.analytics.get('branch', ''), l.partner_ref, (b.document_date or b.date).isoformat()]


def export_csv(batches):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLS)
    for row in export_rows(batches):
        w.writerow(row)
    return buf.getvalue()


def export_xlsx(batches):
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = 'Journal'
    ws.append(EXPORT_COLS)
    for c in ws[1]:
        c.font = Font(bold=True)
    for row in export_rows(batches):
        ws.append(row)
    for col, w in zip('ABCDEFGHIJKLMNOPQR', (14, 11, 22, 6, 16, 12, 34, 12, 12, 18, 10, 28, 10, 16, 16, 16, 16, 12)):
        ws.column_dimensions[col].width = w
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ------------------------------------------------------------------ mapping helpers (accounting app → ZEO)
def fetch_options():
    """Accounts and analytic accounts / tag options of the connected application, for the mapping screens."""
    con = connector()
    if con is None:
        return {'accounts': [], 'analytics': {}, 'partners': []}
    return {'accounts': con.accounts(), 'analytics': {k: con.analytics(k) for k in ('department', 'employee', 'branch')}}


def auto_map(kind, create=False, user=None):
    """Match the ZEO departments / employees / branches with the analytic accounts (tag options) of the accounting app by code
    or name; with create=True the missing ones are made there."""
    con = connector()
    if con is None:
        raise Refused('Connect Odoo or Zoho Books first.')
    d = Dims()
    if kind == 'department':
        items = [(x.pk, x.dept_name, x.dept_code or '') for x in d.depts.values()]
    elif kind == 'branch':
        items = [(x.pk, x.branch_name, x.branch_code or '') for x in d.branches.values()]
    else:
        items = [(e.pk, emp_name(e), e.emp_code) for e in M('EmpManagement', 'emp_master').objects.filter(is_active=True)]
    have = con.analytics(kind)
    by_code = {(a.get('code') or '').lower(): a for a in have if a.get('code')}
    by_name = {(a.get('name') or '').lower(): a for a in have}
    done = made = 0
    for pk, name, code in items:
        m, _ = DimensionMap.objects.get_or_create(kind=kind, local_id=pk, defaults={'label': name})
        m.label = name
        if not m.analytic_ref:
            a = by_code.get(code.lower()) if code else None
            a = a or by_name.get(name.lower())
            if a is None and create:
                a = con.create_analytic(kind, name, code)
                made += 1
            if a:
                m.analytic_ref, m.analytic_name = str(a['id']), a.get('name', '')
                done += 1
        m.save()
    return {'matched': done, 'created': made, 'total': len(items)}


def map_partners(create=False):
    con = connector()
    if con is None:
        raise Refused('Connect Odoo or Zoho Books first.')
    n = made = 0
    for e in M('EmpManagement', 'emp_master').objects.filter(is_active=True):
        m, _ = DimensionMap.objects.get_or_create(kind='employee', local_id=e.pk, defaults={'label': emp_name(e)})
        if m.partner_ref:
            continue
        ref, was_made = con.partner(emp_name(e).split(' (')[0] or e.emp_code, e.emp_code, create)
        if ref:
            m.partner_ref = str(ref)
            m.save(update_fields=['partner_ref'])
            n += 1
            made += 1 if was_made else 0
    return {'matched': n, 'created': made}


def map_business_partners(create=False):
    """v1.44.0: find (or make) each business partner with a receivable / payable in the accounting app – by its BP number as the
    reference – and keep the id in Partner.accounting_ref."""
    con = connector()
    if con is None:
        raise Refused('Connect Odoo or Zoho Books first.')
    Partner = M('ZeoMasters', 'Partner')
    qs = Partner.objects.filter(merged_into__isnull=True, accounting_ref='').exclude(status='archived').exclude(used_in=[])
    n = made = 0
    for p in qs:
        if p.parent_id and p.parent.kind == 'company':
            continue   # a person of a company: the company is the accounting partner
        try:
            ref, was_made = con.partner(p.name, p.number, create, is_company=p.kind == 'company', vat=p.tax_id, email=p.email,
                                        customer=bool(p.balance_receivable) or 'Supplier' not in (p.roles_text or ''))
        except TypeError:   # an older connector
            ref, was_made = con.partner(p.name, p.number, create)
        if ref:
            Partner.objects.filter(pk=p.pk).update(accounting_ref=str(ref))
            n += 1
            made += 1 if was_made else 0
    return {'matched': n, 'created': made, 'left': qs.count()}


def accounts_check(batch=None):
    """Accounts the journal(s) use that do not exist in the accounting app."""
    con = connector()
    if con is None:
        return []
    have = {a['code'] for a in con.accounts()}
    qs = JournalLine.objects.filter(batch=batch) if batch else JournalLine.objects.filter(batch__status__in=('draft', 'ready', 'failed'))
    need = sorted(set(qs.values_list('account', flat=True)))
    return [{'account': a, 'base': JournalLine.objects.filter(account=a).values_list('base_account', flat=True).first()} for a in need if a not in have]


def create_accounts(codes):
    """Make the missing department / employee GL accounts in the accounting app, copying the type of the base account."""
    con = connector()
    if con is None:
        raise Refused('Connect Odoo or Zoho Books first.')
    have = {a['code']: a for a in con.accounts()}
    made = []
    for code in codes:
        if code in have:
            continue
        base = JournalLine.objects.filter(account=code).values_list('base_account', 'department', 'employee', 'branch', 'label').first()
        if not base or base[0] not in have:
            raise Refused(f'Cannot create {code}: its base account is not in the accounting app.')
        parent = have[base[0]]
        name = f"{parent['name']} – {base[1] or base[2] or base[3] or code}"
        made.append(con.create_account(code, name[:100], parent))
    return made


# ------------------------------------------------------------------ automatic steps (signals / Celery)
def on_payroll_paid(run):
    """v1.106.7 the payroll journal goes into ZEO Accounting when the run is paid (closed); while it is only approved the approval can
    still be undone and the run recalculated. Odoo / Zoho Books keep their own rule (auto post)."""
    st = settings()
    if run.status != 'paid' or st.connector in ('odoo', 'zoho') or not zeo_books():
        return
    for _b in JournalBatch.objects.filter(source='payroll', source_id=str(run.pk), status='ready').values_list('pk', flat=True):
        transaction.on_commit(lambda pk=_b: _ledger_quiet(pk))
    # v1.106.9 (bulk test gap 6): and the salary payments journal (Dr salaries payable / Cr bank or cash). Since 1.106.7 a paid run made only
    # the payroll journal: salaries payable grew every month and the bank never showed the salaries.
    if st.auto_build:
        transaction.on_commit(lambda: _pay_journal_quiet(run))


def _pay_journal_quiet(run):
    try:
        from PayrollPlus.pay_journal import on_run_paid
        on_run_paid(run)
    except ImportError:
        return
    except Exception:   # noqa: BLE001 – never stop the payment of the run
        log.exception('salary payments journal for run %s', run.pk)
    for _b in JournalBatch.objects.filter(source='payroll_pay', source_id__startswith=f'{run.pk}-', status='ready').values_list('pk', flat=True):
        _ledger_quiet(_b)


def on_payroll_status(run):
    st = settings()
    if run.status == 'paid' and st.auto_build:   # v1.67.22 (pending C3): the salary payments journal of the parts not marked paid yet
        try:
            from PayrollPlus.pay_journal import on_run_paid
            transaction.on_commit(lambda: on_run_paid(run))
        except ImportError:
            pass
        return
    if run.status != 'approved' or not st.auto_build:
        return
    if JournalBatch.objects.filter(source='payroll', source_id=str(run.pk)).exclude(status__in=('cancelled', 'reversed')).exists():   # v1.106.7 reversed: a new one
        return
    try:
        b = build_payroll(run.pk)
    except Refused as ex:
        log.info('payroll %s not built: %s', run.pk, ex.message)
        return
    hooks_fire('journal.ready', b)
    if st.auto_post and b.status == 'ready' and st.connector in ('odoo', 'zoho'):
        transaction.on_commit(lambda: _post_quiet(b.pk))


def on_settlement_status(s):
    st = settings()
    if s.status != 'approved' or not st.auto_build:
        return
    if JournalBatch.objects.filter(source='settlement', source_id=str(s.pk)).exists():
        return
    try:
        b = build_settlement(s.pk)
    except Refused:
        return
    hooks_fire('journal.ready', b)
    if st.auto_post and b.status == 'ready' and st.connector in ('odoo', 'zoho'):
        transaction.on_commit(lambda: _post_quiet(b.pk))
    elif b.status == 'ready' and st.connector not in ('odoo', 'zoho') and zeo_books():   # v1.106.7
        transaction.on_commit(lambda: _ledger_quiet(b.pk))


def retry_failed():
    n = 0
    for b in JournalBatch.objects.filter(status='failed', attempts__lt=5):
        try:
            post(b)
            n += 1
        except Refused:
            pass
    # a "posting" stuck for an hour (server stopped mid-way): try again – the connector finds an entry already made
    stuck = timezone.now() - timezone.timedelta(hours=1)
    # v1.106.13 (QA 7/16) also after the 5th attempt: such a journal stayed "Posting" for ever (now "Failed" – Post sends it again)
    for b in JournalBatch.objects.filter(status='posting', created_at__lt=stuck):
        b.status = 'failed'
        b.save(update_fields=['status'])
    return n


def month_end_provisions():
    """1st of the month: the provisions of the last month end (when the company posts provisions)."""
    st = settings()
    if not st.auto_build:
        return None
    last = _zt_today().replace(day=1) - timezone.timedelta(days=1)
    if JournalBatch.objects.filter(source='provision', source_id=last.strftime('%Y-%m')).exists():
        return None
    try:
        b = build_provisions(last)
    except Refused:
        return None
    if st.auto_post and b.status == 'ready' and st.connector in ('odoo', 'zoho'):
        _post_quiet(b.pk)
    elif b.status == 'ready' and st.connector not in ('odoo', 'zoho') and zeo_books():   # v1.106.7
        _ledger_quiet(b.pk)
    return b


# ------------------------------------------------------------------ permission groups
# v1.106.9 (bulk test gap 23): these groups give the payroll journals (Settings › Accounting integration), not ZEO Accounting –
# named "Accounting – manager / accountant / viewer" they stood next to the six ZEO Accounting roles as a second set
ROLES = {'Payroll journals – manager': ('manage_accounting', 'post_accounting', 'view_accounting'),
         'Payroll journals – accountant': ('post_accounting', 'view_accounting'),
         'Payroll journals – viewer': ('view_accounting',)}
OLD_ROLE_NAMES = {'Accounting – manager': 'Payroll journals – manager', 'Accounting – accountant': 'Payroll journals – accountant',
                  'Accounting – viewer': 'Payroll journals – viewer'}


def make_roles():
    from django.contrib.auth.management import create_permissions
    from django.contrib.auth.models import Group, Permission
    from django_tenants.utils import schema_context
    with schema_context('public'):   # content types and rights are shared (public schema): make them before the groups use them
        from django.contrib.contenttypes.management import create_contenttypes
        create_contenttypes(apps.get_app_config('ZeoAccounting'), verbosity=0)
        create_permissions(apps.get_app_config('ZeoAccounting'), verbosity=0)
    for old, new in OLD_ROLE_NAMES.items():   # v1.106.9 renamed in place – the users keep their group
        if not Group.objects.filter(name=new).exists():
            Group.objects.filter(name=old).update(name=new)
    for name, codes in ROLES.items():
        g, _ = Group.objects.get_or_create(name=name)
        g.permissions.add(*Permission.objects.filter(content_type__app_label='ZeoAccounting', codename__in=codes))
        if name in FINANCE_EOS:   # v1.107.2 (G7)
            g.permissions.add(*Permission.objects.filter(content_type__app_label='PayrollPlus', codename__in=FINANCE_EOS[name]))


# v1.107.2 (G7): a final settlement waits for "Settlement checked by Finance", but only the HR / payroll managers and administrators could
# open it – a finance user (payroll journals manager or accountant) was told "Final settlement not found". Finance now sees the settlements and
# checks them; the payroll journals manager also releases the payment.
FINANCE_EOS = {'Payroll journals – manager': ('view_exitsettlement', 'validate_exitsettlement', 'pay_exitsettlement'),
               'Payroll journals – accountant': ('view_exitsettlement', 'validate_exitsettlement')}


# ------------------------------------------------------------------ webhooks (pull API users)
def hooks_fire(event, batch):
    from .models import ApiClientHook
    hooks = [h for h in ApiClientHook.objects.filter(is_active=True) if event in (h.events or [])
             and (not h.branches or batch.branch_id in {int(x) for x in h.branches if str(x).isdigit()})]   # v1.67.28: optional branch filter
    if not hooks:
        return
    import hashlib
    import hmac
    import json
    from django.db import connection
    body = json.dumps({'event': event, 'company': connection.schema_name, 'journal': {'id': batch.pk, 'number': batch.number,
                       'source': batch.source, 'date': batch.date.isoformat(), 'status': batch.status, 'total': str(batch.total_debit),
                       'branch_id': batch.branch_id}}).encode()

    def send():
        import urllib.request
        for h in hooks:
            req = urllib.request.Request(h.url, data=body, headers={'Content-Type': 'application/json', 'X-ZEO-Event': event,
                                                                    'X-ZEO-Signature': hmac.new((h.secret or '').encode(), body, hashlib.sha256).hexdigest()})
            try:
                with urllib.request.urlopen(req, timeout=8) as r:
                    h.last_status = f'{r.status} {timezone.now():%d/%m %H:%M}'
            except Exception as ex:   # noqa: BLE001
                h.last_status = f'error: {str(ex)[:80]}'
            h.save(update_fields=['last_status'])
    transaction.on_commit(send)
