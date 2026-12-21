"""ZEO Accounting (v1.76.0) – the ledger engine: posting, reversal, balances, invoices / bills, payments and allocation, post-dated
cheques, bank reconciliation, exchange revaluation, year end, VAT 201, corporate tax, the outbox of the other ZEO apps."""
import calendar
import logging
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.apps import apps
from django.db import connection, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import (GROUP_TYPE, Allocation, BankLine, BankStatement, CostCentre, CtReturn, Document, DocumentLine, Entry, EntryLine, FiscalYear,
                     FxRate, GLAccount, Journal, LedgerSettings, MODULES, Payment, Period, PostingRight, Recurring, Tax, VatReturn)
from django.utils.timezone import localdate as today_   # v1.79.3

log = logging.getLogger(__name__)
D0 = Decimal('0')
CENT = Decimal('0.01')

# account roles (default codes of the standard chart; a company changes them in the set-up)
ROLE_CODES = {'receivable': '1200', 'payable': '2100', 'vat_out': '2210', 'vat_in': '1350', 'vat_settle': '2220', 'pdc_in': '1250', 'pdc_out': '2250',
              'retained': '3200', 'opening': '3900', 'fx_gain': '4910', 'fx_loss': '6910', 'rounding': '6990', 'suspense': '1999',
              'ct_payable': '2230', 'ct_expense': '8900', 'revenue': '4000', 'expense': '5100',   # v1.106.13 (H9) was 6000 Salaries and wages
              'disc_allowed': '4150', 'disc_received': '4930',   # v1.89.0 (#198) early-payment discounts
              'late_fee': '4940'}   # v1.94.0 (#229)
ROLE_LABELS = {'receivable': 'Customer balances (receivable)', 'payable': 'Supplier balances (payable)', 'vat_out': 'VAT output', 'vat_in': 'VAT recoverable (input)',
               'vat_settle': 'VAT payable to the FTA (return)', 'pdc_in': 'Post-dated cheques received', 'pdc_out': 'Post-dated cheques issued',
               'retained': 'Retained earnings', 'opening': 'Opening balance equity', 'fx_gain': 'Exchange gain', 'fx_loss': 'Exchange loss',
               'rounding': 'Rounding difference', 'suspense': 'Suspense', 'ct_payable': 'Corporate tax payable', 'ct_expense': 'Corporate tax expense',
               'revenue': 'Default sales account', 'expense': 'Default purchase account',
               'disc_allowed': 'Early-payment discounts allowed', 'disc_received': 'Early-payment discounts received',
               'late_fee': 'Late payment charges'}
AUTO_ROLES = {'disc_allowed': ('Early-payment discounts allowed', 'revenue'), 'disc_received': ('Early-payment discounts received', 'other_income'),
              'late_fee': ('Late payment charges', 'other_income')}
VAT_BOX_LABELS = [
    ('1a', 'Standard rated supplies in Abu Dhabi'), ('1b', 'Standard rated supplies in Dubai'), ('1c', 'Standard rated supplies in Sharjah'),
    ('1d', 'Standard rated supplies in Ajman'), ('1e', 'Standard rated supplies in Umm Al Quwain'), ('1f', 'Standard rated supplies in Ras Al Khaimah'),
    ('1g', 'Standard rated supplies in Fujairah'), ('2', 'Tax refunds provided to tourists'), ('3', 'Supplies subject to the reverse charge provisions'),
    ('4', 'Zero rated supplies'), ('5', 'Exempt supplies'), ('6', 'Goods imported into the UAE'), ('7', 'Adjustments to goods imported into the UAE'),
    ('8', 'Totals'), ('9', 'Standard rated expenses'), ('10', 'Supplies subject to the reverse charge provisions (recoverable)'), ('11', 'Totals'),
    ('12', 'Total value of due tax for the period'), ('13', 'Total value of recoverable tax for the period'), ('14', 'Payable tax for the period'),
]
EMIRATE_BOX = {'AZ': '1a', 'DU': '1b', 'SH': '1c', 'AJ': '1d', 'UQ': '1e', 'RK': '1f', 'FU': '1g'}
_EMIRATE_NAMES = {'abu dhabi': 'AZ', 'abudhabi': 'AZ', 'al ain': 'AZ', 'auh': 'AZ', 'dubai': 'DU', 'dxb': 'DU', 'sharjah': 'SH', 'shj': 'SH',
                  'ajman': 'AJ', 'umm al quwain': 'UQ', 'umm al qaiwain': 'UQ', 'ras al khaimah': 'RK', 'rak': 'RK', 'fujairah': 'FU'}


def branch_emirate(branch):
    """v1.106.9 (bulk test gap 4): the emirate of a branch, from its emirate / state (else its city) – '' when not a UAE emirate.
    The place of supply falls back to it before the company's emirate: every invoice of the Abu Dhabi and Sharjah branches was tagged
    Dubai, so VAT 201 boxes 1a and 1c stayed 0."""
    if not branch:
        return ''
    if isinstance(branch, int):
        from OrganisationManager.models import brnch_mstr
        branch = brnch_mstr.objects.filter(pk=branch).select_related('br_state_id').first()
        if branch is None:
            return ''
    for v in (getattr(getattr(branch, 'br_state_id', None), 'state_name', '') or '', getattr(branch, 'br_city', '') or ''):
        k = ' '.join(str(v).lower().replace('-', ' ').split())
        if k in _EMIRATE_NAMES:
            return _EMIRATE_NAMES[k]
    return ''


def place_of_supply(emirate='', branch=None):
    """v1.106.9 (gap 4): the chosen emirate, else the branch's, else the company's"""
    return emirate or branch_emirate(branch) or settings().emirate
CT_RATE, CT_THRESHOLD, SBR_REVENUE, SBR_LAST = Decimal('0.09'), Decimal('375000'), Decimal('3000000'), date(2029, 12, 31)


def _not_waiting(obj):
    """v1.107.2 (QA 8/16): an invoice, bill, payment or journal entry sent for approval in ZEO Flow is not posted before the
    decision – by the screen, a workflow action, a recurring entry or a script."""
    from zeo.appkit.engine import waiting_approval
    name = waiting_approval(obj)
    must(not name, f'This record is waiting for approval ("{name}") – it is posted after the decision.')


class LedgerError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(cond, message, field=None):
    if not cond:
        raise LedgerError(message, field)


def must_plain_account(a, field, label, old_id=None):
    """v1.106.13 (QA 12, B12-04): a lease, a prepayment / accrual schedule … posts by journal, never to an account kept by its own sub-ledger –
    the customer / supplier control accounts (the ageing), the VAT accounts (the VAT return) or the stock accounts (the stock valuation): a demo
    lease on Inventory and VAT output put the stock value 178,098.92 and the VAT 201 2,902.14 off their accounts. Checked when the account is
    chosen (new record or changed), so a record made before keeps posting."""
    if a is None or (old_id is not None and a.pk == old_id):
        return
    roles = settings().accounts or {}
    keep = {roles.get(r) or ROLE_CODES.get(r) for r in ('receivable', 'payable', 'vat_out', 'vat_in', 'vat_settle')}
    try:
        from ZeoInventory import services as _inv
        from django.apps import apps as _apps
        st = _inv.settings()
        keep |= {_inv.account(k, st=st) for k in ('inventory', 'grni')}
        keep |= set(_apps.get_model('ZeoInventory', 'StockValue').objects.order_by().values_list('inventory_account', flat=True).distinct())
    except Exception:   # noqa: BLE001 – no Inventory in the company
        pass
    bad = a.code in {x for x in keep if x} or a.control in ('receivable', 'payable') or a.group == 'tax' or a.group == 'inventory'
    from Translations.i18n import tr as _tr   # the user's language ({0} = the account)
    must(not bad, _tr('{0} is kept by its own ledger (customers, suppliers, VAT or stock) – choose another account.', str(a)), field)


def r2(x):
    """money rounded to the company currency's decimals (v1.106.13: 3 for KWD, OMR, BHD – it was always 2)"""
    from zeo.money import rmoney
    return rmoney(x)


def settings():
    return LedgerSettings.get()


def account(role):
    """the GL account of a role (set-up › Accounts, else the standard code)"""
    code = (settings().accounts or {}).get(role) or ROLE_CODES.get(role)
    a = GLAccount.objects.filter(code=code).first() if code else None
    if a is None and role in AUTO_ROLES and code:   # v1.89.0 (#198) a chart made before 1.89.0 gets the discount account when it is first needed
        try:
            a = _make_role_account(code, *AUTO_ROLES[role])
        except Exception:   # noqa: BLE001
            a = None
    must(a is not None, f'The account for "{ROLE_LABELS.get(role, role)}" ({code}) is missing – add it to the chart of accounts or choose another in the set-up.')
    return a


def _make_role_account(code, name, kind):
    near = GLAccount.objects.filter(code__startswith=code[:2]).exclude(code=code).order_by('code').first() or GLAccount.objects.filter(code__startswith=code[:1]).first()
    kw = {}
    for f in GLAccount._meta.concrete_fields:
        if f.name in ('id', 'code', 'name') or f.primary_key or not near:
            continue
        if f.name in ('parent', 'kind', 'type', 'account_type', 'group', 'nature', 'category', 'currency', 'ct_treatment'):
            kw[f.attname] = getattr(near, f.attname)
    return GLAccount.objects.create(code=code, name=name, **kw)


def set_schedule(doc):
    """v1.89.0 (#198) the instalments of the document's payment term and its early-payment discount; the due date = the first instalment"""
    from ZeoMasters import terms as T
    if doc.kind in ('credit', 'debit') or not doc.total:
        doc.schedule, doc.discount_until, doc.discount_amount = [], None, D0
        doc.due_date = doc.due_date or doc.date
        return doc
    rows = T.schedule(doc.payment_term if doc.payment_term_id else None, doc.date, doc.total, delivery=doc.supply_date)
    doc.schedule = T.as_json(rows)
    doc.due_date = rows[0]['due'] if rows else doc.date
    doc.discount_until, doc.discount_amount = T.discount(doc.payment_term if doc.payment_term_id else None, doc.date, doc.total)
    return doc


def balance_on(doc, on):
    """v1.106.11 (test item 11 on 1.106.10): what was open on a document at the end of a past day – today's balance plus what was settled on
    it after that day (receipts / payments dated later, credit / debit notes dated later). Before, an ageing or statement as of a past
    month-end used today's balance: an invoice paid after the month-end was missing from that month's ageing, which then disagreed with the
    receivable / payable account at that date."""
    if on is None or on >= timezone.localdate():
        return doc.balance
    back = D0
    for a in doc.allocations.filter(payment__date__gt=on).exclude(payment__status__in=('reversed', 'bounced', 'cancelled', 'draft')):
        back += (a.doc_amount or a.amount) + (a.discount or D0)
    und = undone_after(on, doc.allocations.values_list('payment_id', flat=True))   # v1.107.15 reversed / returned after that day
    if und:
        for a in doc.allocations.filter(payment_id__in=und):
            back -= (a.doc_amount or a.amount) + (a.discount or D0)
    if doc.kind in ('invoice', 'bill'):
        for n in doc.adjust_notes.filter(date__gt=on).exclude(status__in=('draft', 'cancelled')):
            paid_by = sum(((x.doc_amount or x.amount) + (x.discount or D0)
                           for x in n.allocations.exclude(payment__status__in=('reversed', 'bounced', 'cancelled', 'draft'))), D0)
            back += max(r2(n.total - n.balance - paid_by), D0)   # what the later note settled on this document
    elif doc.original_id and doc.original is not None and doc.original.date > on:
        # a note dated before its invoice / bill: it settles it only from the invoice's date – until then the note is open in full
        paid_by = sum(((x.doc_amount or x.amount) + (x.discount or D0)
                       for x in doc.allocations.exclude(payment__status__in=('reversed', 'bounced', 'cancelled', 'draft'))), D0)
        back += max(r2(doc.total - doc.balance - paid_by), D0)
    if (doc.total or 0) < 0:   # v1.106.13 (B12-02) a negative document: never more negative than its total
        return r2(max(doc.balance + back, doc.total))
    return r2(min(doc.balance + back, doc.total))


_BAD_PAY = ('reversed', 'bounced', 'cancelled', 'draft')


def undone_after(on, pay_ids=None):
    """v1.107.15 (QA 10/16 retest on 1.107.14): the receipts / payments dated by `on` (a past day) that were reversed or returned (cheque)
    AFTER that day – {payment id}. Until their reversal they settled their invoices and bills and the ledger has them; the ageing and the
    open balance of a past day left them out on every date: a receipt of 04/11 reversed on 18/12 was missing from the customer ageing at
    30/11 (0.00 for the customer against 1,150.00 received on the receivable account)."""
    if on is None or on >= timezone.localdate():
        return set()
    qs = Payment.objects.filter(status__in=('reversed', 'bounced'), date__lte=on).exclude(entry__isnull=True)
    if pay_ids is not None:
        qs = qs.filter(pk__in=list(pay_ids))
    by_entry = dict(qs.values_list('entry_id', 'pk'))
    if not by_entry:
        return set()
    return {by_entry[e] for e in Entry.objects.filter(reversal_of_id__in=list(by_entry), date__gt=on).values_list('reversal_of_id', flat=True)}


def balances_on(docs, on):
    """v1.106.16 (QA 10/16): balance_on() of many documents with a few queries – the ageing of a past day called it once per document
    (2 queries and ~12 ms each: a two-year customer ageing took 28 s). The same rules as balance_on(), the same results."""
    docs = list(docs)
    if on is None or on >= timezone.localdate():
        return {d.pk: d.balance for d in docs}
    ids = [d.pk for d in docs]
    back = defaultdict(lambda: D0)
    for doc_id, da, a, disc in (Allocation.objects.filter(doc_id__in=ids, payment__date__gt=on).exclude(payment__status__in=_BAD_PAY)
                                .values_list('doc_id', 'doc_amount', 'amount', 'discount')):
        back[doc_id] += (da or a) + (disc or D0)
    # v1.107.15 a receipt / payment of that day or before, reversed or returned later: it had settled its part that day (today's balance
    # has it back)
    und = undone_after(on, Allocation.objects.filter(doc_id__in=ids).values_list('payment_id', flat=True).distinct())
    if und:
        for doc_id, da, a, disc in Allocation.objects.filter(doc_id__in=ids, payment_id__in=und).values_list('doc_id', 'doc_amount', 'amount', 'discount'):
            back[doc_id] -= (da or a) + (disc or D0)
    inv = [d.pk for d in docs if d.kind in ('invoice', 'bill')]
    notes = list(Document.objects.filter(original_id__in=inv, date__gt=on).exclude(status__in=('draft', 'cancelled'))
                 .only('id', 'original_id', 'total', 'balance')) if inv else []
    late = [d for d in docs if d.kind not in ('invoice', 'bill') and d.original_id and d.original is not None and d.original.date > on]
    paid = defaultdict(lambda: D0)   # what receipts / payments (any date) settled on these notes
    nids = [n.pk for n in notes] + [d.pk for d in late]
    if nids:
        for doc_id, da, a, disc in (Allocation.objects.filter(doc_id__in=nids).exclude(payment__status__in=_BAD_PAY)
                                    .values_list('doc_id', 'doc_amount', 'amount', 'discount')):
            paid[doc_id] += (da or a) + (disc or D0)
    for n in notes:
        back[n.original_id] += max(r2(n.total - n.balance - paid[n.pk]), D0)
    for d in late:
        back[d.pk] += max(r2(d.total - d.balance - paid[d.pk]), D0)
    out = {}
    for d in docs:
        b = back[d.pk]
        out[d.pk] = r2(max(d.balance + b, d.total)) if (d.total or 0) < 0 else r2(min(d.balance + b, d.total))
    return out


def open_instalments(doc, on=None, bal=None):
    """[{due, open (document currency), label, seq}] – a document without a schedule is one instalment at its due date
    v1.106.11 on: as at the end of that day (balance_on); v1.106.16 bal: that balance worked out already (balances_on)"""
    from ZeoMasters import terms as T
    if bal is None:
        bal = balance_on(doc, on) if on is not None else doc.balance
    if doc.schedule and (doc.total or 0) > 0:
        return T.open_instalments(doc.schedule, doc.total, bal)
    # v1.106.13 (QA 12, B12-02): a document with a negative total (e.g. a claim whose deductions were more than the work) is one open
    # amount at its due date – before, its schedule had only negative instalments, none counted as open, and the ageing, open items and
    # statements left it out while the receivable / payable account had it (Customer ageing 84.17 M against the account's 47.33 M)
    return [{'seq': 1, 'due': doc.due_date or doc.date, 'open': bal, 'label': '', 'amount': doc.total}] if bal else []


def refresh_due(doc):
    """the due date = the first instalment still open"""
    if doc.schedule:
        op = open_instalments(doc)
        if op:
            doc.due_date = op[0]['due']
    return doc


def base_currency():
    return (settings().currency or 'AED').upper()


def fx(cur, on, rate_type='spot'):
    """1 unit of cur in the company currency on a date (the latest rate up to the date). v1.83.2.4 a rate type (month average, closing, budget,
    customs): its latest rate in the same month, else the daily rate"""
    if not cur or cur.upper() == base_currency():
        return Decimal('1')
    if rate_type and rate_type != 'spot':
        r = FxRate.objects.filter(currency=cur.upper(), rate_type=rate_type, date__lte=on, date__gte=date(on.year, on.month, 1)).order_by('-date').first()
        if r is not None:
            return r.rate
    r = FxRate.objects.filter(currency=cur.upper(), rate_type='spot', date__lte=on).order_by('-date').first()
    must(r is not None, f'Enter the exchange rate of {cur.upper()} on or before {on:%d/%m/%Y} (Accounting › Exchange rates, or import the UAE Central '
                        f'Bank rates on Accounting › Exchange rate imports).', 'rate')
    return r.rate


def to_reporting(base_amount, on):
    """v1.83.2.4 an amount of the company currency in the reporting currency of the set-up (the daily rate of the date)"""
    rc = (settings().reporting_currency or '').upper()
    if not rc or rc == base_currency():
        return r2(base_amount)
    return r2(Decimal(base_amount) / fx(rc, on))


# ------------------------------------------------------------------ periods
def fiscal_year_of(on, make=True):
    y = FiscalYear.objects.filter(start__lte=on, end__gte=on).first()
    if y is None and make:
        y = make_year(on)
    return y


def add_months(d0, n):
    y, m = divmod(d0.month - 1 + n, 12)
    y, m = d0.year + y, m + 1
    return date(y, m, min(d0.day, calendar.monthrange(y, m)[1]))


def year_start_of(on):
    """v1.79.3 the start of the financial year holding the date – start month and day (Sage 200 Evolution style)"""
    st = settings()
    m, dd = st.fy_start_month or 1, min(max(st.fy_start_day or 1, 1), 28)
    start = date(on.year, m, dd)
    return start if on >= start else date(on.year - 1, m, dd)


def build_periods(y):
    """twelve periods from the year start; a short first year stops at its end, the last period always ends on the year end"""
    if y.periods.exists():
        return
    for i in range(12):
        ps = add_months(y.start, i)
        if ps > y.end:
            break
        pe = add_months(y.start, i + 1) - timedelta(days=1)
        if i == 11 or pe >= y.end:
            pe = y.end
        Period.objects.create(year=y, number=i + 1, start=ps, end=pe)
        if pe == y.end:
            break


def year_bounds(on):
    """v1.107.10 the name, start and end the financial year of a day has or would get (make_year's rules) – nothing saved"""
    start = year_start_of(on)
    # v1.107.2 (N12): the next year follows the company's own years – a company keeping Dec–Nov years (entered in Financial years)
    # got a calendar year "2026" (Jan–Dec) on top of "FY 2025-26" (Dec 2025 – Nov 2026) when a December document was posted
    prev = FiscalYear.objects.filter(end__lt=on).order_by('-end').first()
    if prev is not None and (on - prev.end).days <= 366:
        start = prev.end + timedelta(days=1)
        while add_months(start, 12) - timedelta(days=1) < on:
            start = add_months(start, 12)
    end = add_months(start, 12) - timedelta(days=1)
    nxt = FiscalYear.objects.filter(start__gt=on).order_by('start').first()
    if nxt is not None and end >= nxt.start:
        end = nxt.start - timedelta(days=1)
    sy = start.year
    name = str(sy) if (start.month, start.day) == (1, 1) else f'{sy}-{str(sy + 1)[-2:]}'
    return name, start, end


def make_year(on):
    name, start, end = year_bounds(on)
    y = FiscalYear.objects.filter(start__lte=on, end__gte=on).first()
    if y is None:
        y, _ = FiscalYear.objects.get_or_create(name=name, defaults={'start': start, 'end': end})
    build_periods(y)
    return y


def fiscal_year_seen(on):
    """v1.107.10 (QA 12) for reports: the financial year of the day, or – when none is kept yet – an unsaved one with the dates it would get.
    Opening a report saves nothing: a trial balance or general ledger of a year without a financial year created that year and its 12
    periods (fiscal_year_of makes them, as posting must)."""
    y = FiscalYear.objects.filter(start__lte=on, end__gte=on).first()
    if y is None:
        name, start, end = year_bounds(on)
        y = FiscalYear(name=name, start=start, end=end)
    return y


def module_of(e):
    """v1.79.3 which module an entry belongs to, for module locks and user rights"""
    if e.source == 'invoice':
        return 'ap' if getattr(e.journal, 'kind', '') == 'purchase' else 'ar'
    if e.source in ('payment', 'bank'):
        return 'bank'
    if e.source == 'outbox':
        return 'apps'
    if e.source == 'closing':
        return None      # year end, VAT return, corporate tax: the finance manager's own closing work
    return 'gl'


MODULE_LABEL = dict(MODULES)


def posting_right(user):
    if user is None or not getattr(user, 'is_authenticated', False):
        return None
    return PostingRight.objects.filter(user=user, is_active=True).first()


def check_user_right(r, on, module, p):
    if r is None:
        return
    lab = MODULE_LABEL.get(module, '').split(' (')[0].lower()
    if module and getattr(r, f'lock_{module}', False):
        raise LedgerError(f'You may not post in {lab} – ask the finance manager.', 'date')
    if r.date_from and on < r.date_from:
        raise LedgerError(f'You may post from {r.date_from:%d/%m/%Y} only.', 'date')
    if r.date_to and on > r.date_to:
        raise LedgerError(f'You may post up to {r.date_to:%d/%m/%Y} only.', 'date')
    if p is None or (r.periods_back is None and r.periods_ahead is None):
        return
    now = Period.objects.filter(start__lte=today_(), end__gte=today_()).first()
    if now is None:
        return
    if p.start < now.start and r.periods_back is not None:
        n = Period.objects.filter(start__gte=p.start, start__lt=now.start).count()
        must(n <= r.periods_back, f'You may post up to {r.periods_back} period(s) back – {p} is {n} back.', 'date')
    if p.start > now.start and r.periods_ahead is not None:
        n = Period.objects.filter(start__gt=now.start, start__lte=p.start).count()
        must(n <= r.periods_ahead, f'You may post up to {r.periods_ahead} period(s) ahead – {p} is {n} ahead.', 'date')


def check_open(on, manager=False, prior_year=False, module='gl', user=None):
    st = settings()
    if st.lock_date and on <= st.lock_date:
        raise LedgerError(f'The books are locked up to {st.lock_date:%d/%m/%Y} – choose a later date.', 'date')
    y = fiscal_year_of(on)
    if y.status != 'open':   # v1.79.3 prior-year posting (Sage 300 style)
        if not st.prior_year_posting:
            raise LedgerError(f'The financial year {y.name} is closed. To post an adjustment into it, switch on "Allow posting to closed years" '
                              f'in Accounting setup, or reopen the year.', 'date')
        must(prior_year, f'The financial year {y.name} is closed – only the finance manager may post a journal entry into it.', 'date')
    p = y.periods.filter(start__lte=on, end__gte=on).first()
    r = posting_right(user) if module else None
    free = bool(r and r.allow_locked)
    if p is not None:
        must(p.status != 'locked' or free, f'{p} is locked.', 'date')
        if module and getattr(p, f'lock_{module}', False) and not free:
            raise LedgerError(f'{p} is locked for {MODULE_LABEL[module].split(" (")[0].lower()}.', 'date')
        must(p.status == 'open' or manager or free, f'{p} is closed – only the finance manager may post in it.', 'date')
    check_user_right(r, on, module, p)


# ------------------------------------------------------------------ entries
def acting_user(user=None):
    """v1.106.13 (QA 5/16 – history): the user given, else the signed-in user of the request being served. The journals that
    Inventory, Property, Payroll … post on their own (the outbox) were made with no user – 366 of 937 entries of the demo company
    showed no "Created by" / "Posted by", although the change history knew who pressed the button. A background job keeps none."""
    if getattr(user, 'pk', None):
        return user
    try:
        from Chatter.tracking import current_request
        r = current_request()
        u = getattr(r, 'user', None) if r is not None else None
        if u is not None and getattr(u, 'is_authenticated', False) and getattr(u, 'pk', None):
            return u
    except Exception:   # noqa: BLE001
        pass
    return user


def next_number(prefix, on=None):
    """v1.106.13 `on` = the document's date (financial year of the number when numbering restarts every year)."""
    from .app import app
    return app.next_number(prefix, prefix, on=on)


def make_entry(journal, on, lines, *, narration='', reference='', source='manual', source_ref='', partner=None, branch=None, currency='',
               rate=None, user=None, post=True, manager=False, auto_reverse=None, prior_year=False):
    """lines: [{account, debit, credit, partner, cost_centre, description, amount_currency, tax, tax_base, vat_box, emirate, due_date, doc}]"""
    # v1.106.13 (QA 5/16) "Created by": the user whose action made it, also for the journals the other apps post (the posting
    # rights below are still checked with the user given – a journal posted on its own is not refused for the clerk's rights)
    e = Entry.objects.create(journal=journal, date=on, narration=narration[:255], reference=reference[:80], source=source, source_ref=str(source_ref)[:60],
                             partner=partner, branch=branch, currency=currency or '', rate=rate, created_by=acting_user(user), auto_reverse=auto_reverse)
    for ln in lines:
        if not ln.get('debit') and not ln.get('credit'):
            continue
        kw = {'branch_id': ln['branch_id']} if ln.get('branch_id') else {'branch': ln.get('branch', branch)}   # v1.83.1 a branch by id (other apps)
        kw.update({k: v for k, v in (ln.get('slots') or {}).items() if k in ('d1', 'd2', 'd3', 'd4', 'd5', 'd6')})   # v1.83.1 a reversal keeps the dimensions
        EntryLine.objects.create(entry=e, account=ln['account'], partner=ln.get('partner', partner), cost_centre=ln.get('cost_centre'),
                                 description=(ln.get('description') or narration)[:255],
                                 debit=r2(ln.get('debit')), credit=r2(ln.get('credit')), currency=ln.get('currency', currency) or '',
                                 amount_currency=r2(ln.get('amount_currency')), tax=ln.get('tax'), tax_base=ln.get('tax_base'),
                                 vat_box=ln.get('vat_box', ''), emirate=ln.get('emirate', ''), due_date=ln.get('due_date'), doc=ln.get('doc'), date=on,
                                 dims=ln.get('dims') or {}, gst_head=ln.get('gst_head', ''), **kw)
    if post:
        post_entry(e, user, manager=manager, prior_year=prior_year)
    return e


def _dims_on_lines(e, lines_):
    """v1.83.1 (#149) every line gets its dimensions (chosen, from its branch / cost centre, account defaults) and is checked:
    required / blocked per account and the cross-validation rules. A reversal keeps the dimensions of what it reverses."""
    from . import dims as DM
    if not DM.types():
        return
    problems = []
    for ln in lines_:
        if e.reversal_of_id:
            continue
        problems += [p for p in DM.resolve(ln, strict=False) if p not in problems]
        ln.save(update_fields=list(DM.SLOTS))
    must(not problems, ' '.join(problems))


@transaction.atomic
def post_entry(e, user=None, manager=False, prior_year=False):
    must(e.status == 'draft', 'Only a draft can be posted.')
    _not_waiting(e)
    from . import closing as CL   # v1.83.1 part 2: audit period 13 and approval of journal entries
    if e.audit_period:
        CL.check_period13(e, manager)
    else:
        check_open(e.date, manager, prior_year, module_of(e), user)
    CL.check_approval(e)
    lines = list(e.lines.select_related('account'))
    must(lines, 'Add the lines of the entry.')
    dr = sum((ln.debit for ln in lines), D0)
    cr = sum((ln.credit for ln in lines), D0)
    diff = r2(dr - cr)
    if diff and abs(diff) <= Decimal('0.05') * max(1, len(lines)) and e.source != 'manual':   # rounding of converted amounts
        ra = account('rounding')
        EntryLine.objects.create(entry=e, account=ra, description='Rounding', debit=-diff if diff < 0 else 0, credit=diff if diff > 0 else 0, date=e.date)
        lines = list(e.lines.select_related('account'))
        dr = sum((ln.debit for ln in lines), D0)
        cr = sum((ln.credit for ln in lines), D0)
    must(r2(dr) == r2(cr), f'The entry does not balance: debit {r2(dr):,.2f}, credit {r2(cr):,.2f} (difference {r2(dr - cr):,.2f}).')
    for ln in lines:
        a = ln.account
        must(not a.is_heading, f'{a} is a heading – post to an account under it.')
        must(a.is_active, f'{a} is not active.')
        must(not (ln.debit and ln.credit), 'A line is either a debit or a credit.')
        must(ln.debit >= 0 and ln.credit >= 0, 'Amounts are positive – use the other column.')
        if a.cost_centre_required:
            must(ln.cost_centre_id, f'{a} needs a cost centre on each line.')
        if a.control in ('receivable', 'payable') and e.source == 'manual':
            must(ln.partner_id, f'{a} is a control account – choose the customer or supplier on the line.')
        if getattr(a, 'posting', 'any') == 'auto' and e.source == 'manual' and not e.reversal_of_id:   # v1.83.1 reconciliation account
            must(False, f'{a} is posted only from its own app (automatic only) – a manual journal cannot use it.')
    _dims_on_lines(e, lines)
    from . import group as G   # v1.83.1.3 budget control (block: refused here; warn: the Post action says so)
    G.check_entry(e)
    from . import banking as BK   # v1.83.2.1 a reconciled bank account takes nothing on or before its reconciled date
    BK.check_entry_lock(e)
    if not e.number:
        e.number = next_number(e.journal.code, e.date)
    e.status, e.total, e.posted_at, e.posted_by = 'posted', r2(dr), timezone.now(), acting_user(user)   # v1.106.13 who posted it, also automatically
    e.save()
    e.lines.update(posted=True, date=e.date)
    _reporting_amounts(e)
    roll_forward(e, user)   # v1.79.3
    return e


def _reporting_amounts(e):
    """v1.83.2.4 each line in the reporting currency at the entry's daily rate; a rounding difference goes to the largest line"""
    rc = (settings().reporting_currency or '').upper()
    if not rc:
        return
    ls = list(e.lines.all())
    for ln in ls:
        ln.amount_reporting = to_reporting(ln.debit - ln.credit, e.date)
    diff = sum((ln.amount_reporting for ln in ls), D0)
    if diff and ls:
        big = max(ls, key=lambda x: abs(x.amount_reporting))
        big.amount_reporting -= diff
    EntryLine.objects.bulk_update(ls, ['amount_reporting'])


@transaction.atomic
def reverse_entry(e, on=None, user=None, narration='', prior_year=False):
    must(e.status == 'posted', 'Only a posted entry can be reversed.')
    on = on or e.date
    # v1.107.15 (QA 10/16 retest on 1.107.14): never before the entry it reverses. A payment of 08/12 reversed "on 25/11" put the reversal
    # in November without the payment: the supplier account at 30/11 showed 550.00 that no bill or payment of November explains, and the
    # ageing at 30/11 disagreed with the payables account. Payments, returned cheques, cancelled documents and the Reverse button use it.
    must(on >= e.date, f'The reversal date ({on:%d/%m/%Y}) is before {e.number} ({e.date:%d/%m/%Y}) – a reversal is dated on or after the entry it reverses.')
    r = make_entry(e.journal, on, [{'account': ln.account, 'debit': ln.credit, 'credit': ln.debit, 'partner': ln.partner, 'cost_centre': ln.cost_centre,
                                    'branch': ln.branch, 'description': ln.description, 'currency': ln.currency, 'amount_currency': -ln.amount_currency,
                                    'tax': ln.tax, 'tax_base': -(ln.tax_base or 0) if ln.tax_base is not None else None, 'vat_box': ln.vat_box,
                                    'emirate': ln.emirate, 'doc': ln.doc, 'dims': ln.dims,
                                    'slots': {k: getattr(ln, k) for k in ('d1', 'd2', 'd3', 'd4', 'd5', 'd6')}} for ln in e.lines.all()],
                   narration=narration or f'Reversal of {e.number}', reference=e.number, source=e.source, source_ref=e.source_ref, partner=e.partner,
                   branch=e.branch, currency=e.currency, rate=e.rate, user=user, post=False)
    r.reversal_of = e
    r.save(update_fields=['reversal_of'])
    post_entry(r, user, manager=True, prior_year=prior_year)
    e.status = 'reversed'
    e.save(update_fields=['status'])
    for ln in e.lines.exclude(match=''):
        EntryLine.objects.filter(match=ln.match).update(match='')
    return r


# ------------------------------------------------------------------ balances
def branch_ids(branch):
    """v1.105.3 the branches a report reads: None / '' = every branch; one id; or a list of ids (an empty list = none). Before, the
    reports took one branch only – with two of three branches chosen (or a user allowed two branches) they showed every branch."""
    if branch is None or branch == '':
        return None
    if isinstance(branch, (list, tuple, set, frozenset)):
        return [int(b) for b in branch]
    return [int(branch)]


def branch_in(ids, field='branch'):
    """v1.106.9 (test 11, F4) the rows of these branches; 0 = "No branch" (the rows without one) – with it the branches and "No branch"
    add up to the company"""
    q = Q(**{f'{field}_id__in': [i for i in ids if i]}) if any(ids) else Q(pk__in=[])
    if 0 in ids:
        q |= Q(**{f'{field}__isnull': True})
    return q


def lines(date_from=None, date_to=None, branch=None, cost_centre=None):
    qs = EntryLine.objects.filter(posted=True)
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)
    ids = branch_ids(branch)
    if ids is not None:
        qs = qs.filter(branch_in(ids))
    if cost_centre:
        qs = qs.filter(cost_centre_id=cost_centre)
    return qs


def balance(acc, date_to=None, date_from=None, **kw):
    a = lines(date_from, date_to, **kw).filter(account=acc).aggregate(d=Sum('debit'), c=Sum('credit'))
    return r2((a['d'] or 0) - (a['c'] or 0))


def trial_balance(date_from, date_to, **kw):
    """per account: opening (before date_from; income / expense from the start of the year), movement, closing"""
    # v1.106.17 a report only reads: a year without a financial year is not opened by looking at it (the start of the year from the set-up)
    y = fiscal_year_of(date_from, make=False)
    ystart = y.start if y else year_start_of(date_from)
    rows = []
    op = {r['account']: r for r in lines(None, date_from - timedelta(days=1), **kw).values('account').annotate(d=Sum('debit'), c=Sum('credit'))}
    op_pl = {r['account']: r for r in lines(ystart, date_from - timedelta(days=1), **kw).values('account').annotate(d=Sum('debit'), c=Sum('credit'))}
    mv = {r['account']: r for r in lines(date_from, date_to, **kw).values('account').annotate(d=Sum('debit'), c=Sum('credit'))}
    for a in GLAccount.objects.filter(is_heading=False).order_by('code'):
        src = op_pl if a.type in ('income', 'expense') else op
        o = src.get(a.pk) or {}
        m = mv.get(a.pk) or {}
        opening = r2((o.get('d') or 0) - (o.get('c') or 0))
        md, mc = r2(m.get('d') or 0), r2(m.get('c') or 0)
        closing = opening + md - mc
        if opening or md or mc:
            rows.append({'id': a.pk, 'code': a.code, 'name': a.name, 'type': a.type, 'group': a.group, 'opening': opening, 'debit': md, 'credit': mc,
                         'closing': closing})
    # earlier years' profit not yet closed into retained earnings
    if ystart:
        prior = lines(None, ystart - timedelta(days=1), **kw).filter(account__type__in=('income', 'expense')).aggregate(d=Sum('debit'), c=Sum('credit'))
        pr = r2((prior['d'] or 0) - (prior['c'] or 0))
        if pr:
            rows.append({'id': None, 'code': '', 'name': 'Profit of earlier years not closed', 'type': 'equity', 'group': 'retained', 'opening': pr,
                         'debit': D0, 'credit': D0, 'closing': pr})
    return rows


def profit_and_loss(date_from, date_to, **kw):
    sec = defaultdict(lambda: D0)
    rows = []
    for r in lines(date_from, date_to, **kw).filter(account__type__in=('income', 'expense')).values('account__code', 'account__name', 'account__group',
                                                                                                  'account__type', 'account_id').annotate(d=Sum('debit'), c=Sum('credit')).order_by('account__code'):
        amt = r2((r['c'] or 0) - (r['d'] or 0)) if r['account__type'] == 'income' else r2((r['d'] or 0) - (r['c'] or 0))
        sec[r['account__group']] += amt
        rows.append({'id': r['account_id'], 'code': r['account__code'], 'name': r['account__name'], 'group': r['account__group'], 'type': r['account__type'], 'amount': amt})
    revenue = sec['revenue']
    cos = sec['cost_of_sales']
    gross = revenue - cos
    opex = sec['expense'] + sec['depreciation']
    operating = gross + sec['other_income'] - opex
    before_tax = operating - sec['finance_cost'] - sec['other_expense']
    net = before_tax - sec['income_tax']
    return {'rows': rows, 'revenue': revenue, 'cost_of_sales': cos, 'gross': gross, 'other_income': sec['other_income'], 'operating_expenses': opex,
            'operating': operating, 'finance_cost': sec['finance_cost'], 'other_expense': sec['other_expense'], 'before_tax': before_tax,
            'income_tax': sec['income_tax'], 'net': net}


def balance_sheet(on, **kw):
    y = fiscal_year_of(on, make=False)   # v1.106.17 reading the balance sheet of a past date does not open that year
    rows = []
    sums = defaultdict(lambda: D0)
    for r in lines(None, on, **kw).filter(account__type__in=('asset', 'liability', 'equity')).values('account_id', 'account__code', 'account__name', 'account__group',
                                                                                                     'account__type').annotate(d=Sum('debit'), c=Sum('credit')).order_by('account__code'):
        amt = r2((r['d'] or 0) - (r['c'] or 0))
        if r['account__type'] != 'asset':
            amt = -amt
        if not amt:
            continue
        sums[r['account__type']] += amt
        rows.append({'id': r['account_id'], 'code': r['account__code'], 'name': r['account__name'], 'group': r['account__group'], 'type': r['account__type'], 'amount': amt})
    pl = lines(None, on, **kw).filter(account__type__in=('income', 'expense')).aggregate(d=Sum('debit'), c=Sum('credit'))
    unclosed = r2((pl['c'] or 0) - (pl['d'] or 0))
    if unclosed:
        rows.append({'id': None, 'code': '', 'name': 'Profit for the year (not yet closed)', 'group': 'retained', 'type': 'equity', 'amount': unclosed})
        sums['equity'] += unclosed
    return {'rows': rows, 'assets': sums['asset'], 'liabilities': sums['liability'], 'equity': sums['equity'],
            'difference': r2(sums['asset'] - sums['liability'] - sums['equity']), 'year': y.name if y else ''}


def cash_flow(date_from, date_to, **kw):
    """indirect method from the movements of the balance-sheet groups"""
    pl = profit_and_loss(date_from, date_to, **kw)
    mv = defaultdict(lambda: D0)
    for r in lines(date_from, date_to, **kw).filter(account__type__in=('asset', 'liability', 'equity')).values('account__group').annotate(d=Sum('debit'), c=Sum('credit')):
        mv[r['account__group']] += r2((r['d'] or 0) - (r['c'] or 0))
    dep = lines(date_from, date_to, **kw).filter(account__group='depreciation').aggregate(d=Sum('debit'), c=Sum('credit'))
    depreciation = r2((dep['d'] or 0) - (dep['c'] or 0))
    working = -(mv['receivable'] + mv['current_asset'] + mv['inventory'] + mv['prepayment']) - (mv['payable'] + mv['current_liability'] + mv['tax'])
    operating = pl['net'] + depreciation + working
    investing = -(mv['fixed_asset'] + mv['non_current_asset']) - mv['accum_depr'] - depreciation
    financing = -(mv['non_current_liability'] + mv['equity'] + mv['retained'])
    cash = mv['cash'] + mv['bank']
    return {'profit': pl['net'], 'depreciation': depreciation, 'working_capital': working, 'operating': operating, 'investing': investing,
            'financing': financing, 'net_change': cash, 'check': r2(operating + investing + financing - cash)}


# ------------------------------------------------------------------ invoices and bills
def doc_sign(doc):
    return -1 if doc.kind in ('credit', 'debit') else 1


def calc_doc(doc):
    net = vat = D0
    for ln in doc.lines.select_related('tax'):
        ln.net = r2(Decimal(ln.qty) * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))
        t = ln.tax
        ln.vat = r2(ln.net * t.rate / 100) if t is not None and t.treatment in ('SR', 'BL') else D0
        if ln.fixed_vat is not None and ln.vat and abs(ln.fixed_vat - ln.vat) <= Decimal('1'):   # v1.107.3 the VAT as charged (a POS shift's receipts)
            ln.vat = r2(ln.fixed_vat)
        ln.save(update_fields=['net', 'vat'])
        net += ln.net
        vat += ln.vat
    doc.net, doc.vat, doc.total = r2(net), r2(vat), r2(net + vat)
    if doc.status == 'draft':
        doc.balance = doc.total
    doc.save(update_fields=['net', 'vat', 'total', 'balance'])
    return doc


def journal_of(kind):
    k = 'sale' if kind in ('invoice', 'credit') else 'purchase'
    j = Journal.objects.filter(kind=k, is_active=True).order_by('id').first()
    must(j is not None, f'Add a {"sales" if k == "sale" else "purchases"} journal (Accounting › Journals).')
    return j


@transaction.atomic
def post_doc(doc, user=None):
    """invoice: Dr receivable / Cr revenue + VAT output; bill: Dr expense + VAT input / Cr payable; reverse charge: Dr VAT input / Cr VAT output (notional)"""
    must(doc.status == 'draft', 'Only a draft can be posted.')
    _not_waiting(doc)
    calc_doc(doc)
    must(doc.lines.exists(), 'Add the lines.')
    must(doc.total, 'The total is 0 – enter the prices of the lines.')   # v1.106.6 it said "Add the lines." on a document that has them
    # v1.107.10 (QA19-A01, QA 13): a line saved with a tax of the other side (a purchase tax on a customer invoice) is not posted – it
    # went out with VAT 0.00 and in no box of the VAT return
    _want = 'sale' if doc.sale else 'purchase'
    _bad = doc.lines.exclude(tax__isnull=True).exclude(tax__use=_want).select_related('tax').first()
    must(_bad is None, (f'Line "{(_bad.description or "")[:40]}" has {_bad.tax.code}, a ' + ('purchase' if _want == 'sale' else 'sales')
                        + ' tax – choose a ' + ('sales' if _want == 'sale' else 'purchase') + ' tax for it.') if _bad else '', 'lines')
    set_schedule(doc)   # v1.89.0 (#198)
    sale = doc.sale
    sign = doc_sign(doc)
    st = settings()
    cur = (doc.currency or '').upper()
    rate = Decimal(doc.rate) if doc.rate else fx(cur, doc.date)
    if doc.original_id and doc.kind in ('credit', 'debit'):
        # v1.105.4 a credit / debit note on an invoice or bill is in its currency and at its rate: the VAT adjusted is the VAT charged
        # (before: the note's own date rate – its VAT in AED differed from the invoice's, and settling the invoice left the rate
        # difference on the receivable, so the ageing no longer tied to the ledger)
        o = doc.original
        ocur = (o.currency or '').upper()
        must(ocur == cur or (not ocur and cur == base_currency()) or (not cur and ocur == base_currency()),
             f'A note on {o.number} is in its currency ({ocur or base_currency()}).', 'currency')
        if cur and cur != base_currency():
            rate = Decimal(o.rate) if o.rate else fx(cur, o.date)
        # v1.106.13 (QA 13) the notes of one invoice / bill together are at most its total (each note alone was not checked)
        before = Document.objects.filter(original_id=o.pk, kind=doc.kind).exclude(pk=doc.pk).exclude(status__in=('draft', 'cancelled')) \
            .aggregate(t=Sum('total'))['t'] or D0
        must(r2(before + (doc.total or D0)) <= r2(o.total) + Decimal('0.01'),
             f'{o.number} is {o.total:,.2f}; its {doc.get_kind_display().lower()}s would come to {before + (doc.total or D0):,.2f} '
             f'({before:,.2f} posted already) – a note cannot be more than what is left of it.', 'lines')
    doc.rate = rate if cur and cur != base_currency() else None
    emirate = doc.emirate or branch_emirate(doc.branch_id) or st.emirate   # v1.106.9 gap 4
    out = []

    def side(amount_base, is_debit_normal):
        """for the document's normal direction (invoice: credit the revenue); a credit note flips it"""
        amount_base = r2(amount_base) * sign
        if is_debit_normal:
            return (amount_base, D0) if amount_base >= 0 else (D0, -amount_base)
        return (D0, amount_base) if amount_base >= 0 else (-amount_base, D0)

    total_base = D0
    for ln in doc.lines.select_related('tax', 'account', 'product'):
        acc = ln.account or (ln.product and _product_account(ln.product, sale)) or account('revenue' if sale else 'expense')
        net_b = r2(ln.net * rate)
        vat_b = r2(ln.vat * rate)
        t = ln.tax
        tr = t.treatment if t else ('OS' if not st.vat_registered else 'SR')
        box = ''
        if sale:
            box = EMIRATE_BOX.get(emirate, '1b') if tr == 'SR' else {'ZR': '4', 'EX': '5'}.get(tr, '')
        else:
            box = {'SR': '9', 'RC': '10', 'IM': '10'}.get(tr, '')
        if t is not None and t.gst:   # v1.97.0 (#235) India GST is not in the UAE VAT boxes
            box = ''
        blocked = (not sale) and tr == 'BL'
        dr, cr = side(net_b + (vat_b if blocked else 0), not sale)
        out.append({'account': acc, 'debit': dr, 'credit': cr, 'cost_centre': ln.cost_centre, 'description': ln.description or str(ln.product or ''),
                    'tax': t, 'tax_base': r2(net_b * sign), 'vat_box': box, 'emirate': emirate if sale else '', 'currency': cur, 'amount_currency': r2(ln.net * sign),
                    'dims': ln.dims or {}})
        total_base += net_b + vat_b
        if vat_b and not blocked:
            va = (t.account if t and t.account_id else None) or account('vat_out' if sale else 'vat_in')
            rec = (t.recoverable if t else Decimal(100)) / 100 if not sale else 1
            vr = r2(vat_b * rec)
            if t is not None and t.gst:   # v1.97.0 (#235) CGST + SGST within the state, IGST between states
                from . import india as IN
                for acc_, amt_, head in IN.gst_split(doc, t, vr, va):
                    dr, cr = side(amt_, not sale)
                    out.append({'account': acc_, 'debit': dr, 'credit': cr, 'description': f'{head} {t.rate / (2 if head != "IGST" else 1):g} %', 'tax': t,
                                'gst_head': head})
            elif t is not None and t.split_account_id:   # the other team's 1.100.0: a tax with a second account, half each (CGST + SGST / UTGST)
                h1 = r2(vr / 2)
                for acc_, amt_, lbl_ in ((va, h1, 'CGST'), (t.split_account, vr - h1, 'SGST / UTGST')):
                    dr, cr = side(amt_, not sale)
                    out.append({'account': acc_, 'debit': dr, 'credit': cr, 'description': f'{lbl_} {t.rate / 2:g} %', 'tax': t, 'vat_box': box, 'emirate': ''})
            else:
                dr, cr = side(vr, not sale)
                out.append({'account': va, 'debit': dr, 'credit': cr, 'description': f'VAT {t.rate:g} %' if t else 'VAT', 'tax': t, 'vat_box': box,
                            'emirate': emirate if sale else ''})
            if vr != vat_b:   # the part not recoverable is a cost
                dr, cr = side(vat_b - vr, True)
                out.append({'account': acc, 'debit': dr, 'credit': cr, 'description': 'VAT not recoverable', 'cost_centre': ln.cost_centre, 'dims': ln.dims or {}})
        if not sale and tr in ('RC', 'IM') and t is not None:   # reverse charge: the notional VAT both ways
            rc = r2(net_b * t.rate / 100)
            if rc:
                dr, cr = side(rc, True)
                out.append({'account': t.account or account('vat_in'), 'debit': dr, 'credit': cr, 'description': 'VAT reverse charge (recoverable)', 'tax': t, 'vat_box': '' if t.gst else '10',
                            'gst_head': 'IGST' if t.gst else ''})
                dr, cr = side(rc, False)
                out.append({'account': t.rc_account or account('vat_out'), 'debit': dr, 'credit': cr, 'description': 'VAT reverse charge (due)', 'tax': t,
                            'vat_box': ('' if t.gst else ('3' if tr == 'RC' else '6')), 'gst_head': 'IGST' if t.gst else ''})
    ctl = account('receivable' if sale else 'payable')
    from . import india as IN   # v1.97.0 (#235) TDS deducted from a supplier's bill, TCS collected on a customer's invoice
    wh_lines, wh = IN.withholding(doc, rate, sale, side)
    out += wh_lines
    dr, cr = side(r2(total_base + wh), sale)
    out.insert(0, {'account': ctl, 'debit': dr, 'credit': cr, 'partner': doc.partner, 'due_date': doc.due_date or doc.date, 'doc': doc,
                   'description': f'{doc.get_kind_display()} {doc.supplier_ref or ""}'.strip(), 'currency': cur, 'amount_currency': r2((doc.total + wh / (rate or 1)) * sign)})
    if not doc.number:
        prefix = {'invoice': 'INV', 'credit': 'CN', 'bill': 'BILL', 'debit': 'DBN'}[doc.kind]
        if doc.kind in ('invoice', 'credit'):   # v1.106.5 a number no other app (Sales, Projects billing) issued already
            from ZeoMasters.docnumbers import free
            doc.number = free(lambda: next_number(prefix, doc.date))
        else:
            doc.number = next_number(prefix, doc.date)
    j = doc.journal or journal_of(doc.kind)
    e = make_entry(j, doc.date, out, narration=f'{doc.get_kind_display()} {doc.number} – {doc.partner}', reference=doc.number, source='invoice',
                   source_ref=doc.pk, partner=doc.partner, branch=doc.branch, currency=cur if cur != base_currency() else '', rate=doc.rate, user=user)
    doc.entry, doc.status, doc.total_base, doc.balance = e, 'posted', r2(total_base), r2(doc.total + (wh / (rate or 1) if wh else 0))
    if st.tax_country == 'SA' and sale:   # v1.97.0 (#232) ZATCA phase 2: counter, hash chain, XML and QR when the invoice is posted
        from . import zatca as ZT
        ZT.stamp(doc)
    if st.einvoicing and sale:
        doc.einv_type = doc.einv_type or ('381' if doc.kind == 'credit' else '380')
        doc.einv_status = 'ready'
        if not doc.einv_uuid:
            import uuid
            doc.einv_uuid = str(uuid.uuid4())
    doc.save()
    if doc.original_id and doc.kind in ('credit', 'debit'):   # a note settles its original invoice / bill first
        _apply_note(doc)
    return doc


def _product_account(p, sale):
    for attr in (('income_account', 'revenue_account') if sale else ('expense_account', 'cost_account')):
        code = getattr(p, attr, '') or ''
        if code:
            a = GLAccount.objects.filter(code=getattr(code, 'code', code)).first()
            if a:
                return a
    return None


def _apply_note(note):
    o = note.original
    amt = min(note.total, o.balance)
    if amt <= 0:
        return
    o.balance = r2(o.balance - amt)
    o.status = 'paid' if o.balance <= 0 else 'part_paid'
    o.save(update_fields=['balance', 'status'])
    note.balance = r2(note.total - amt)
    note.status = 'paid' if note.balance <= 0 else 'part_paid'
    note.save(update_fields=['balance', 'status'])


@transaction.atomic
def cancel_doc(doc, user=None, on=None):
    # v1.105.3 (accounting test): a credit / debit note settles its original invoice / bill when posted, so it was "paid" and could never be
    # cancelled – nor its invoice (part paid by the note). A note is cancelled now: what it settled on the original comes back first.
    applied = D0
    if doc.kind in ('credit', 'debit') and doc.original_id and doc.status in ('part_paid', 'paid'):
        paid_by = sum(((a.doc_amount or a.amount) + (a.discount or D0) for a in doc.allocations.exclude(payment__status__in=('reversed', 'bounced'))), D0)
        applied = r2(doc.total - doc.balance - paid_by)
        if paid_by:   # v1.107.14 say what stops it: a note refunded or settled by a payment
            nums = ', '.join(sorted({a.payment.number for a in doc.allocations.exclude(payment__status__in=('reversed', 'bounced')).select_related('payment') if a.payment_id}))
            must(False, f'{doc.number} is settled by {nums or "a payment"} – reverse that payment first, then cancel the note.')
        must(applied > 0, 'Only a posted document that nothing was paid on can be cancelled.')
    else:
        must(doc.status in ('posted',), 'Only a posted document that nothing was paid on can be cancelled.')
    # v1.105.3 (multi-branch test): the allocations of a receipt that was reversed or a cheque that was returned are history – before, they
    # kept the invoice from being cancelled ("reverse them first") although they were reversed
    must(not doc.allocations.exclude(payment__status__in=('reversed', 'bounced')).exists(),
         'Payments were allocated to it – reverse them first, or issue a credit note.')
    if doc.entry_id:
        reverse_entry(doc.entry, on or doc.date, user, f'Cancelled {doc.number}')
    if applied > 0:   # v1.105.3 the original is open again by what the note settled
        o = doc.original
        o.balance = r2(o.balance + applied)
        o.status = 'posted' if o.balance >= o.total else 'part_paid'
        o.save(update_fields=['balance', 'status'])
    doc.status, doc.balance = 'cancelled', D0
    doc.save(update_fields=['status', 'balance'])
    return doc


# ------------------------------------------------------------------ payments
@transaction.atomic
def post_payment(p, user=None):
    """receipt: Dr bank (or PDC received) / Cr receivable; payment: Dr payable / Cr bank (or PDC issued); transfer: Dr to-bank / Cr bank.
    Allocations settle the invoices / bills; the exchange difference between the invoice rate and the payment rate is realised."""
    must(p.status == 'draft', 'Only a draft can be posted.')
    _not_waiting(p)
    must(p.amount and p.amount > 0, 'Enter the amount.', 'amount')
    must(p.journal.account_id or p.contra_account_id, f'{p.journal} has no bank / cash account.')   # v1.83.1 netting / write-off: against an account
    from . import banking as BK   # v1.83.2.1 dual release, cheque numbers, vouchers against the general ledger, bank charges
    BK.check_release(p)
    if p.kind == 'payment':   # v1.106.17 (K10): a bill held or disputed in Purchase is not paid – before, only the payment run skipped it
        try:
            from django.apps import apps as _apps
            _held = list(_apps.get_model('ZeoPurchase', 'Bill').objects.filter(doc_id__in=p.allocations.values('doc_id'), status__in=('hold', 'disputed'))
                         .values_list('doc_number', 'hold_reason'))
        except LookupError:
            _held = []
        must(not _held, 'On hold in Purchase – release it first: ' + '; '.join(f'{n} ({r})' if r else n for n, r in _held))
    BK.assign_cheque(p)
    cur = (p.currency or p.journal.currency or '').upper()
    rate = Decimal(p.rate) if p.rate else fx(cur, p.date)
    base = r2(p.amount * rate)
    pdc = p.method == 'cheque' and p.cheque_date and p.cheque_date > p.date
    if p.kind != 'transfer' and not p.partner_id and p.gl_lines.exists():
        return _post_gl_voucher(p, cur, rate, base, pdc, user)
    if p.kind == 'transfer':
        must(p.to_journal_id and p.to_journal.account_id, 'Choose the bank / cash account to transfer to.', 'to_journal')
        # v1.105.4 each bank keeps its own currency: the amount leaves the first bank in its currency and arrives in the other's (what the
        # bank credited, else at the rates of the day); between two currencies the difference is a realised exchange gain / loss. Before:
        # only the company-currency value moved – a foreign bank's balance in its currency did not go down, and the next revaluation
        # booked the whole transfer again as an exchange gain.
        bc = base_currency()
        fcur = cur or bc
        tcur = (p.to_journal.currency or bc).upper()
        if tcur == fcur:
            to_amt = Decimal(p.amount)
        elif p.to_amount:
            to_amt = Decimal(p.to_amount)
        else:
            to_amt = r2(Decimal(p.amount) * rate / fx(tcur, p.date))
        if tcur == fcur or fcur == bc:
            to_base = base   # the same currency, or paid in the company currency: that is its value
        elif tcur == bc:
            to_base = r2(to_amt)   # the company currency received
        else:
            to_base = r2(to_amt * fx(tcur, p.date))
        diff = r2(to_base - base)
        lines_ = [{'account': p.to_journal.account, 'debit': to_base, 'description': f'Transfer from {p.journal.code}',
                   'currency': tcur if tcur != bc else '', 'amount_currency': r2(to_amt) if tcur != bc else D0},
                  {'account': p.journal.account, 'credit': base, 'description': f'Transfer to {p.to_journal.code}',
                   'currency': fcur if fcur != bc else '', 'amount_currency': -r2(Decimal(p.amount)) if fcur != bc else D0}]
        if diff:
            lines_.append({'account': account('fx_gain' if diff > 0 else 'fx_loss'), 'credit' if diff > 0 else 'debit': abs(diff),
                           'description': f'Exchange difference on the transfer {fcur} → {tcur}'})
        if tcur != fcur:
            p.to_amount = r2(to_amt)
        e = make_entry(p.journal, p.date, lines_, narration=f'Transfer {p.journal.code} → {p.to_journal.code}', reference=p.reference, source='payment',
                       source_ref=p.pk, user=user, branch=p.branch)
        p.number = p.number or next_number('TRF', p.date)
        p.entry, p.status = e, 'posted'
        p.save()
        return p
    must(p.partner_id, 'Choose the customer or supplier.', 'partner')
    sale = p.kind == 'receipt'
    ctl = account('receivable' if sale else 'payable')
    if pdc:
        # v1.79.3 the bank's PDC account is the cheques RECEIVED (an asset); a cheque issued goes to "Post-dated cheques issued" (a liability)
        bank_acc = (p.journal.pdc_account or account('pdc_in')) if sale else account('pdc_out')
    else:
        bank_acc = p.contra_account or p.journal.account
    allocated = D0
    fx_total = D0
    ctl_lines = []
    allowed = payable_for(p.partner)
    # v1.106.9 (bulk test gap 8): the invoices / bills are locked and read again before their open amount is checked. Two receipts posted at the
    # same moment both saw the full balance and both settled it: the invoice was paid twice, the ageing no longer tied to the ledger.
    _locked = {d.pk: d for d in Document.objects.select_for_update().filter(pk__in=p.allocations.values('doc_id')).order_by('pk')}
    for a in p.allocations.select_related('doc', 'doc__partner'):
        if a.doc_id in _locked:
            _locked[a.doc_id].partner = a.doc.partner
            a.doc = _locked[a.doc_id]
        doc = a.doc
        must(doc.status in ('posted', 'part_paid'), f'{doc} is not open.')
        must(doc.partner_id in allowed, f'{doc} is of another partner' + (' – a branch settles only its own documents; its head office may settle those of all its branches.'
                                                                           if p.partner and p.partner.parent_id else '.'))   # v1.101.2
        must((doc.kind in ('invoice', 'debit')) == sale or (doc.kind in ('credit', 'bill')) != sale, f'{doc} cannot be settled by a {p.get_kind_display().lower()}.')
        amt = r2(a.amount)
        # v1.83.2.4 cross-currency settlement: the amount paid (payment currency) settles its worth in the document's currency at the payment date
        d_amt = to_doc_currency(p, doc, amt, rate)
        disc = r2(a.discount or 0)   # v1.89.0 (#198) the early-payment discount settles the rest of the document
        if disc:
            must(doc.discount_until and p.date <= doc.discount_until, f'{doc}: the early-payment discount was until {doc.discount_until:%d/%m/%Y}.' if doc.discount_until
                 else f'{doc}: its payment term has no early-payment discount.')
            must(disc <= r2(doc.discount_amount) + Decimal('0.005'), f'{doc}: the discount is at most {doc.discount_amount:,.2f}.')
            must(r2(d_amt + disc) >= r2(doc.balance) - Decimal('0.005'), f'{doc}: the discount is given when the rest is paid in full ({r2(doc.balance - disc):,.2f}).')
        must(0 < d_amt <= doc.balance + Decimal('0.005'), f'{doc}: at most {doc.balance:,.2f} {(doc.currency or base_currency()).upper()} is open.')
        doc_rate = Decimal(doc.rate) if doc.rate else Decimal(1)
        at_doc = r2(d_amt * doc_rate)
        at_pay = r2(amt * rate)
        a.doc_amount = d_amt
        a.save(update_fields=['doc_amount'])
        a.fx_diff = r2(at_pay - at_doc) if sale else r2(at_doc - at_pay)
        a.save(update_fields=['fx_diff'])
        fx_total += a.fx_diff
        dcur = (doc.currency or '').upper()
        # v1.107.10 (manual QA on 1.107.9): the control account of the DOCUMENT is settled – the refund of a customer credit note (a payment)
        # was posted to Trade payables and the receipt of a supplier's refund of a debit note to Trade receivables; the customer kept his
        # credit in receivables and the supplier a debit balance in receivables
        dctl = account('receivable' if doc.kind in ('invoice', 'credit') else 'payable')
        if disc:
            d_base = r2(disc * doc_rate)
            ctl_lines.append({'account': dctl, 'debit': D0 if sale else d_base, 'credit': d_base if sale else D0, 'partner': doc.partner, 'doc': doc,
                              'description': f'{doc.number} – early-payment discount', 'currency': dcur if dcur != base_currency() else '',
                              'amount_currency': -disc if sale else disc})
            ctl_lines.append({'account': account('disc_allowed' if sale else 'disc_received'), 'debit': d_base if sale else D0, 'credit': D0 if sale else d_base,
                              'description': f'Early-payment discount {doc.number}'})
        # v1.79.6 the line is the document's partner – a branch's invoice paid by its head office is settled on the branch
        dcur = (doc.currency or '').upper()
        ctl_lines.append({'account': dctl, 'debit': D0 if sale else at_doc, 'credit': at_doc if sale else D0, 'partner': doc.partner, 'doc': doc,
                          'description': f'{doc.number}' + (f' – paid by {p.partner}' if doc.partner_id != p.partner_id else ''),
                          'currency': dcur if dcur != base_currency() else '', 'amount_currency': -d_amt if sale else d_amt})
        doc.balance = r2(doc.balance - d_amt - disc)
        doc.status = 'paid' if doc.balance <= Decimal('0.005') else 'part_paid'
        refresh_due(doc)
        doc.save(update_fields=['balance', 'status', 'due_date'])
        allocated += amt
    must(allocated <= p.amount + Decimal('0.005'), 'The allocations are more than the amount.')
    rest = r2(p.amount - allocated)
    if rest:   # on account (advance) – stays open on the partner
        ctl_lines.append({'account': ctl, 'debit': D0 if sale else r2(rest * rate), 'credit': r2(rest * rate) if sale else D0, 'partner': p.partner,
                          'description': 'On account', 'currency': cur, 'amount_currency': -rest if sale else rest})
    lines_ = [{'account': bank_acc, 'debit': base if sale else D0, 'credit': D0 if sale else base, 'description': p.reference or p.cheque_no,
               'currency': cur, 'amount_currency': p.amount if sale else -p.amount}] + ctl_lines
    if fx_total:
        if fx_total > 0:
            lines_.append({'account': account('fx_gain'), 'credit': fx_total, 'description': 'Realised exchange gain'})
        else:
            lines_.append({'account': account('fx_loss'), 'debit': -fx_total, 'description': 'Realised exchange loss'})
    lines_ = _merge_bank(lines_ + _charge_lines(p, rate), bank_acc)
    p.number = p.number or next_number('RCT' if sale else 'PAY', p.date)
    kinds_ = set(p.allocations.values_list('doc__kind', flat=True))   # v1.107.10 a refund is named a refund, not "payment to a supplier"
    what_ = ('Refund to a customer' if kinds_ == {'credit'} else 'Refund from a supplier' if kinds_ == {'debit'} else p.get_kind_display())
    e = make_entry(p.journal, p.date, lines_, narration=f'{what_} {p.number} – {p.partner}', reference=p.reference or p.cheque_no,
                   source='payment', source_ref=p.pk, partner=p.partner, branch=p.branch, currency=cur if cur != base_currency() else '', rate=rate, user=user)
    p.entry, p.unallocated, p.status = e, rest, ('pdc' if pdc else 'posted')
    p.rate = rate if cur and cur != base_currency() else None
    p.save()
    return p


def _charge_lines(p, rate):
    """v1.83.2.1 bank charges on the voucher: Dr the charges account / Cr the bank (also for a cheque held as a PDC – the bank charges now)"""
    if not p.charges or not p.journal.account_id:
        return []
    from . import banking as BK
    c = r2(p.charges * rate)
    acc = p.charges_account or BK.charges_account()
    return [{'account': acc, 'debit': c, 'description': 'Bank charges'}, {'account': p.journal.account, 'credit': c, 'description': 'Bank charges', '_bank': True}]


def _merge_bank(lines_, bank_acc):
    """the charges taken off the voucher's bank line, so the bank statement shows one amount (charges with a cheque held as a PDC stay apart)"""
    out, first = [], next((x for x in lines_ if x['account'] == bank_acc and not x.get('_bank')), None)
    for x in lines_:
        if x.pop('_bank', False) and first is not None and x['account'] == bank_acc:
            first['credit'] = r2((first.get('credit') or D0) + x['credit'] - (first.get('debit') or D0))
            first['debit'] = D0
            if first['credit'] < 0:
                first['debit'], first['credit'] = -first['credit'], D0
            continue
        out.append(x)
    return out


def _post_gl_voucher(p, cur, rate, base, pdc, user):
    """v1.83.2.1 a receipt or payment against the general ledger: the lines' accounts (with VAT and dimensions) against the bank"""
    from . import banking as BK
    sale = p.kind == 'receipt'
    must(not pdc, 'A voucher against the general ledger is paid now – a post-dated cheque needs a customer or supplier.')
    gls = list(p.gl_lines.select_related('account', 'tax'))
    tot = r2(sum((x.amount + x.vat for x in gls), D0))
    must(tot == r2(p.amount), f'The lines add up to {tot:,.2f}, the voucher is {p.amount:,.2f}.')
    lines_ = [{'account': p.journal.account, 'debit': base if sale else D0, 'credit': D0 if sale else base, 'description': p.reference or p.notes[:80],
               'currency': cur, 'amount_currency': p.amount if sale else -p.amount}]
    for x in gls:
        must(x.account.control not in ('receivable', 'payable'), f'{x.account} is a customer / supplier account – choose the partner on the voucher instead.')
        net, vat = r2(x.amount * rate), r2(x.vat * rate)
        box = ''
        if x.tax_id and x.vat:
            box = (EMIRATE_BOX.get(place_of_supply('', p.branch_id), '1b') if x.tax.treatment == 'SR' else '') if sale else ('9' if x.tax.treatment == 'SR' else '')   # v1.106.9 gap 4
        lines_.append({'account': x.account, 'debit': D0 if sale else net, 'credit': net if sale else D0, 'description': x.description or p.reference,
                       'dims': x.dims or {}, 'tax': x.tax if x.vat else None, 'tax_base': net if x.vat else None, 'vat_box': box,
                       'currency': cur, 'amount_currency': -x.amount if sale else x.amount})
        if x.vat:
            va = x.tax.account if x.tax_id and x.tax.account_id else account('vat_out' if sale else 'vat_in')
            lines_.append({'account': va, 'debit': D0 if sale else vat, 'credit': vat if sale else D0, 'description': f'VAT – {x.description or p.reference}',
                           'tax': x.tax, 'vat_box': box})
    lines_ = _merge_bank(lines_ + _charge_lines(p, rate), p.journal.account)
    p.number = p.number or next_number('RCT' if sale else 'PAY', p.date)
    e = make_entry(p.journal, p.date, lines_, narration=f'{"Receipt" if sale else "Payment"} {p.number} – {p.reference or "general ledger"}', reference=p.reference or p.cheque_no,
                   source='payment', source_ref=p.pk, branch=p.branch, currency=cur if cur != base_currency() else '', rate=rate, user=user)
    p.entry, p.unallocated, p.status = e, D0, 'posted'
    p.rate = rate if cur and cur != base_currency() else None
    p.save()
    return p


def _pdc_account_of(p, sale):
    """the PDC account the cheque was booked to (v1.79.3: issued cheques to "Post-dated cheques issued"; a cheque issued before
    1.79.3 that went to the bank's PDC account is cleared from there)"""
    if sale:
        return p.journal.pdc_account or account('pdc_in')
    out = account('pdc_out')
    if p.entry_id and p.journal.pdc_account_id and not p.entry.lines.filter(account=out).exists() and p.entry.lines.filter(account_id=p.journal.pdc_account_id).exists():
        return p.journal.pdc_account
    return out


@transaction.atomic
def clear_pdc(p, on=None, user=None):
    """the cheque is cleared on its date: Dr bank / Cr PDC received (receipt) – Dr PDC issued / Cr bank (payment)"""
    must(p.status == 'pdc', 'Only a held post-dated cheque can be cleared.')
    on = on or p.cheque_date
    # v1.107.15 a cheque dated 15/01/2027 was "cleared" on 20/12/2026 – a bank does not pay a cheque before its date
    must(not p.cheque_date or not on or on >= p.cheque_date,
         f'A post-dated cheque is cleared on or after its date ({p.cheque_date:%d/%m/%Y}) – leave the date empty to use it.', 'date')
    base = r2(p.amount * (p.rate or 1))
    sale = p.kind == 'receipt'
    pdc_acc = _pdc_account_of(p, sale)
    lines_ = [{'account': p.journal.account, 'debit': base if sale else D0, 'credit': D0 if sale else base, 'description': f'Cheque {p.cheque_no} cleared'},
              {'account': pdc_acc, 'debit': D0 if sale else base, 'credit': base if sale else D0, 'description': f'Cheque {p.cheque_no} cleared'}]
    e = make_entry(p.journal, on, lines_, narration=f'PDC {p.cheque_no} cleared ({p.number})', reference=p.cheque_no, source='payment', source_ref=p.pk,
                   partner=p.partner, branch=p.branch, user=user)
    p.clear_entry, p.status = e, 'cleared'
    p.save(update_fields=['clear_entry', 'status'])
    return p


@transaction.atomic
def bounce(p, on=None, user=None):
    """a returned cheque: the payment entry is reversed and the invoices are open again"""
    must(p.status in ('pdc', 'posted', 'cleared') and p.method == 'cheque', 'Only a cheque can be returned.')
    on = on or timezone.localdate()
    if p.clear_entry_id:
        reverse_entry(p.clear_entry, on, user, f'Cheque {p.cheque_no} returned')
    reverse_entry(p.entry, on, user, f'Cheque {p.cheque_no} returned')
    _undo_allocations(p)
    p.status = 'bounced'
    p.save(update_fields=['status'])
    return p


def _undo_allocations(p):
    for a in p.allocations.select_related('doc'):
        doc = a.doc
        doc.balance = r2(doc.balance + (a.doc_amount or a.amount) + (a.discount or D0))   # v1.89.0 (#198) the discount comes back too
        doc.status = 'posted' if doc.balance >= doc.total else 'part_paid'
        refresh_due(doc)
        doc.save(update_fields=['balance', 'status', 'due_date'])


@transaction.atomic
def reverse_payment(p, on=None, user=None):
    must(p.status in ('posted', 'pdc', 'cleared'), 'Only a posted payment can be reversed.')
    on = on or p.date
    if p.clear_entry_id:
        reverse_entry(p.clear_entry, on, user)
    reverse_entry(p.entry, on, user)
    _undo_allocations(p)
    p.status = 'reversed'
    p.save(update_fields=['status'])
    return p


# ------------------------------------------------------------------ v1.79.6 head office and branches of a customer / supplier
# A branch is a company partner whose company (parent) is another company – the head office (ZeoMasters: commercial partner).
# Each branch keeps its own invoices, bills and balance; the head office may pay (or receive) for its branches, and the
# statements, ledgers and ageing can show a head office with its branches consolidated or branch-wise.
def head_office_map():
    """{partner id: head office id} for every partner under a company (branches, and the people / addresses of a company)"""
    Partner = apps.get_model('ZeoMasters', 'Partner')
    return dict(Partner.objects.filter(parent__isnull=False, parent__kind='company').values_list('pk', 'parent_id'))


def payable_for(partner):
    """the partners whose documents this partner may settle: itself, and – for a head office – its branches"""
    Partner = apps.get_model('ZeoMasters', 'Partner')
    if partner is None:   # v1.101.2 a payment without a partner (a transfer) settles no documents
        return []
    if partner.parent_id and partner.parent.kind == 'company':
        return [partner.pk]
    return [partner.pk] + list(Partner.objects.filter(parent_id=partner.pk).values_list('pk', flat=True))


def open_docs(partner, sale=True):
    """the open documents a receipt / payment of the partner can settle – a head office: also those of its branches (v1.79.6)"""
    kinds = ('invoice', 'debit') if sale else ('bill', 'credit')
    return Document.objects.filter(partner_id__in=payable_for(partner), kind__in=kinds, status__in=('posted', 'part_paid')).select_related('partner').order_by('due_date', 'date')


def pay_currency(p):
    return (p.currency or (p.journal.currency if p.journal_id else '') or base_currency()).upper()


def to_doc_currency(p, doc, amt, rate=None):
    """v1.83.2.4 an amount of the payment's currency in the document's currency (the same amount when they are the same currency)"""
    dc = (doc.currency or base_currency()).upper()
    if dc == pay_currency(p):
        return r2(amt)
    rate = Decimal(rate) if rate else (Decimal(p.rate) if p.rate else fx(pay_currency(p), p.date))
    return r2(Decimal(amt) * rate / fx(dc, p.date))


def to_pay_currency(p, doc, doc_amt):
    dc = (doc.currency or base_currency()).upper()
    if dc == pay_currency(p):
        return r2(doc_amt)
    rate = Decimal(p.rate) if p.rate else fx(pay_currency(p), p.date)
    return r2(Decimal(doc_amt) * fx(dc, p.date) / rate)


def auto_allocate(p):
    """oldest first, up to the amount"""
    left = p.amount - (p.allocations.aggregate(s=Sum('amount'))['s'] or 0)
    for doc in open_docs(p.partner, p.kind == 'receipt'):
        if left <= 0:
            break
        if p.allocations.filter(doc=doc).exists():
            continue
        amt = min(left, to_pay_currency(p, doc, doc.balance))
        Allocation.objects.create(payment=p, doc=doc, amount=amt)
        left -= amt
    return p


# ------------------------------------------------------------------ partner balances, ageing, statements
def ageing(on, sale=True, buckets=(30, 60, 90, 120), branch=None):
    # v1.105.3 branch: one branch or several (the report's choice, or the branches the user may see) – before, the ageing of a branch
    # (and of a user allowed one branch) showed the documents of every branch
    kinds = ('invoice', 'credit') if sale else ('bill', 'debit')
    rows = defaultdict(lambda: defaultdict(lambda: D0))
    names = {}
    # v1.106.11 a past day: also the documents paid since then, with what was open on them that day (balance_on)
    sts = ('posted', 'part_paid') if on is None or on >= timezone.localdate() else ('posted', 'part_paid', 'paid')
    docs = list(Document.objects.filter(kind__in=kinds, status__in=sts, date__lte=on).filter(_branch_q(branch)).select_related('partner', 'original'))
    bals = balances_on(docs, on)   # v1.106.16 (QA 10/16) all at once (was 2 queries per document)
    for doc in docs:
        for ins in open_instalments(doc, on, bal=bals[doc.pk]):   # v1.89.0 (#198) each instalment in the bucket of its own due date
            amt = r2(ins['open'] * (doc.rate or 1)) * doc_sign(doc)
            days = (on - ins['due']).days
            b = 'current' if days <= 0 else next((f'{lo + 1}-{hi}' for lo, hi in zip((0,) + tuple(buckets), buckets) if days <= hi), f'over {buckets[-1]}')
            rows[doc.partner_id][b] += amt
            rows[doc.partner_id]['total'] += amt
        names[doc.partner_id] = str(doc.partner)
    # receipts / payments on account
    pays = Payment.objects.filter(kind='receipt' if sale else 'payment', status__in=('posted', 'pdc', 'cleared'), date__lte=on).filter(_branch_q(branch))
    late = defaultdict(lambda: D0)
    if on is not None and on < timezone.localdate():
        # v1.107.15 (QA 10/16 retest) and those reversed or returned after that day: on account that day as any other
        und = undone_after(on, Payment.objects.filter(kind='receipt' if sale else 'payment', date__lte=on).filter(_branch_q(branch))
                           .values_list('pk', flat=True))
        if und:
            pays = Payment.objects.filter(Q(pk__in=pays.values('pk')) | Q(pk__in=list(und)))
        # v1.107.10 (QA 12) a past day: what a receipt dated by then settled on documents dated after it was still on account that day – a
        # receipt of 30/11 allocated in part to an invoice of 05/12 left that part out of the ageing at 30/11 (customer 157.50 against 0.00 in the account)
        for pid, a in (Allocation.objects.filter(payment__in=pays, doc__date__gt=on).values_list('payment_id', 'amount')):
            late[pid] += a or D0
        pays = pays.filter(Q(unallocated__gt=0) | Q(pk__in=list(late)))
    else:
        pays = pays.filter(unallocated__gt=0)
    for p in pays.select_related('partner'):
        amt = -r2((p.unallocated + late[p.pk]) * (p.rate or 1))
        rows[p.partner_id]['on account'] += amt
        rows[p.partner_id]['total'] += amt
        names[p.partner_id] = str(p.partner)
    heads = ['current'] + [f'{lo + 1}-{hi}' for lo, hi in zip((0,) + tuple(buckets), buckets)] + [f'over {buckets[-1]}', 'on account']
    return heads, [{'partner_id': k, 'partner': names[k], **{h: v.get(h, D0) for h in heads}, 'total': v['total']} for k, v in sorted(rows.items(), key=lambda kv: names[kv[0]])]


def statement(partner, date_from, date_to, sale=True):
    ctl = account('receivable' if sale else 'payable')
    qs = EntryLine.objects.filter(posted=True, account=ctl, partner=partner)
    op = qs.filter(date__lt=date_from).aggregate(d=Sum('debit'), c=Sum('credit'))
    bal = r2((op['d'] or 0) - (op['c'] or 0))
    rows = [{'date': date_from, 'number': '', 'description': 'Opening balance', 'debit': None, 'credit': None, 'balance': bal}]
    for ln in qs.filter(date__gte=date_from, date__lte=date_to).select_related('entry').order_by('date', 'id'):
        bal += ln.debit - ln.credit
        rows.append({'date': ln.date, 'number': ln.entry.number, 'description': ln.description or ln.entry.narration, 'debit': ln.debit, 'credit': ln.credit,
                     'balance': r2(bal), 'due': ln.due_date})
    return rows


# ------------------------------------------------------------------ bank reconciliation
def suggest_matches(stmt):
    """each unmatched statement line → the posted bank-account line of the same amount nearest in date (± 7 days)"""
    acc = stmt.journal.account
    out = []
    used = set()
    for bl in stmt.lines.filter(matched=False):
        q = EntryLine.objects.filter(posted=True, account=acc, bank_line__isnull=True, date__gte=bl.date - timedelta(days=7), date__lte=bl.date + timedelta(days=7))
        q = q.filter(debit=bl.amount) if bl.amount > 0 else q.filter(credit=-bl.amount)
        best = None
        for ln in q.select_related('entry'):
            if ln.pk in used:
                continue
            score = abs((ln.date - bl.date).days) - (5 if bl.reference and bl.reference in (ln.entry.reference + ln.description) else 0)
            if best is None or score < best[0]:
                best = (score, ln)
        if best:
            used.add(best[1].pk)
            out.append((bl, best[1]))
    return out


@transaction.atomic
def reconcile(stmt, pairs=None):
    n = 0
    for bl, ln in (pairs if pairs is not None else suggest_matches(stmt)):
        ln.bank_line = bl
        ln.save(update_fields=['bank_line'])
        bl.matched = True
        bl.save(update_fields=['matched'])
        n += 1
    return n


def book_balance(journal, on):
    return balance(journal.account, on)


def reconciliation(journal, on):
    """book balance; cheques / transfers in the books not yet on the bank statement; statement lines not in the books"""
    book = book_balance(journal, on)
    not_bank = EntryLine.objects.filter(posted=True, account=journal.account, date__lte=on, bank_line__isnull=True).exclude(entry__source='opening')
    unmatched = BankLine.objects.filter(statement__journal=journal, date__lte=on, matched=False)
    last = BankStatement.objects.filter(journal=journal, date__lte=on).order_by('-date', '-id').first()
    return {'book': book, 'outstanding_in': r2(not_bank.aggregate(s=Sum('debit'))['s'] or 0), 'outstanding_out': r2(not_bank.aggregate(s=Sum('credit'))['s'] or 0),
            'statement': last.closing if last else None, 'unmatched_statement': r2(unmatched.aggregate(s=Sum('amount'))['s'] or 0),
            'outstanding': list(not_bank.select_related('entry')[:200]), 'unmatched': list(unmatched[:200])}


# ------------------------------------------------------------------ exchange revaluation
def revalue(on, user=None):
    """open foreign-currency invoices / bills, foreign bank accounts and other foreign-currency accounts at the rate of the date; reversed the next
    day (v1.83.2.4 ZeoLedger/currency.py: the month-end rate when there is one, and accounts kept in a foreign currency)"""
    from . import currency as CU
    return CU.revalue(on, user)


# ------------------------------------------------------------------ year end
@transaction.atomic
def close_year(y, user=None):
    must(y.status == 'open', f'{y} is closed already.')
    out = []
    net = D0
    for r in lines(y.start, y.end).filter(account__type__in=('income', 'expense')).values('account').annotate(d=Sum('debit'), c=Sum('credit')):
        bal = r2((r['d'] or 0) - (r['c'] or 0))
        if not bal:
            continue
        a = GLAccount.objects.get(pk=r['account'])
        out.append({'account': a, 'debit': D0 if bal > 0 else -bal, 'credit': bal if bal > 0 else D0, 'description': 'Year end'})
        net += bal
    if net:
        out.append({'account': account('retained'), 'debit': net if net > 0 else D0, 'credit': -net if net < 0 else D0, 'description': f'Result of {y.name}'})
    e = None
    if out:
        j = Journal.objects.filter(kind='closing').first() or Journal.objects.filter(kind='general').first()
        e = make_entry(j, y.end, out, narration=f'Year end {y.name}: income and expenses to retained earnings', source='closing', user=user, manager=True)
    y.status, y.closing_entry = 'closed', e
    y.save(update_fields=['status', 'closing_entry'])
    y.periods.update(status='closed')
    make_year(y.end + timedelta(days=1))
    return e


YE = 'yearend:'   # source_ref of the retained-earnings adjustments of a closed year


def roll_forward(e, user=None):
    """v1.79.3 an entry posted into a closed year: its income and expense go to retained earnings at once, by an
    adjustment dated the last day of that year, so the closed year and the years after it stay right (Sage 300 style)"""
    if (e.source_ref or '').startswith(YE):
        return None
    y = fiscal_year_of(e.date, make=False)
    if y is None or y.status == 'open':
        return None
    out, net = [], D0
    for ln in e.lines.select_related('account').filter(account__type__in=('income', 'expense')):
        bal = r2(ln.debit - ln.credit)
        if not bal:
            continue
        out.append({'account': ln.account, 'debit': D0 if bal > 0 else -bal, 'credit': bal if bal > 0 else D0, 'cost_centre': ln.cost_centre,
                    'branch': ln.branch, 'description': f'Year end – {e.number}'})
        net += bal
    if not out:
        return None
    if net:
        out.append({'account': account('retained'), 'debit': net if net > 0 else D0, 'credit': -net if net < 0 else D0, 'branch': e.branch,
                    'description': f'Result of {e.number} to retained earnings'})
    j = Journal.objects.filter(kind='closing').first() or Journal.objects.filter(kind='general').first()
    return make_entry(j, y.end, out, narration=f'Year end {y.name} adjustment for {e.number}', reference=e.number, source='closing',
                      source_ref=f'{YE}{y.pk}:{e.pk}', branch=e.branch, user=user, manager=True, prior_year=True)


def late_entries(y):
    """entries posted into a closed year after it was closed (not the year-end entries themselves)"""
    return Entry.objects.filter(source_ref__startswith=f'{YE}{y.pk}:').count()


@transaction.atomic
def reopen_year(y, user=None):
    """v1.79.3 undo a year end: the closing entry and the adjustments of late entries are reversed; income and expense of the
    year show again until it is closed once more. Only the latest closed year can be reopened."""
    must(y.status == 'closed', f'{y} is open already.')
    must(not FiscalYear.objects.filter(start__gt=y.start, status='closed').exists(),
         'A later year is closed – reopen the latest closed year first.')
    y.status = 'open'
    y.save(update_fields=['status'])
    n = 0
    for e in Entry.objects.filter(status='posted').filter(Q(pk=y.closing_entry_id) | Q(source_ref__startswith=f'{YE}{y.pk}:')):
        reverse_entry(e, e.date, user, f'Year {y.name} reopened – reversal of {e.number}')
        n += 1
    y.closing_entry = None
    y.save(update_fields=['closing_entry'])
    y.periods.filter(status='closed').update(status='open')
    return n


def lock_modules(y, upto, modules, lock=True, status=None):
    """v1.79.3 lock (or unlock) modules in every period of the year that ends on or before a date"""
    qs = y.periods.filter(end__lte=upto) if upto else y.periods.all()
    upd = {f'lock_{m}': lock for m in modules}
    if status:
        upd['status'] = status
    return qs.update(**upd) if upd else 0


def change_period_end(p, end):
    """v1.79.3 period dates like Sage 200 Evolution: moving an end moves the next start"""
    nxt = p.year.periods.filter(number=p.number + 1).first()
    must(end >= p.start, 'The end is before the start of the period.', 'end')
    must(end <= p.year.end, f'The end is after the year end ({p.year.end:%d/%m/%Y}).', 'end')
    if nxt is None:
        must(end == p.year.end, 'The last period ends on the year end – change the year end instead.', 'end')
        return
    must(end + timedelta(days=1) <= nxt.end, f'The end leaves no days for {nxt}.', 'end')
    moved = EntryLine.objects.filter(posted=True, date__gt=min(end, p.end), date__lte=max(end, p.end)).exists()
    must(not moved or p.status == 'open' and nxt.status == 'open', 'Postings would move between a closed and an open period.', 'end')
    Period.objects.filter(pk=nxt.pk).update(start=end + timedelta(days=1))


# ------------------------------------------------------------------ VAT 201
def vat_period(on):
    st = settings()
    if st.vat_period == 'monthly':
        return date(on.year, on.month, 1), date(on.year, on.month, calendar.monthrange(on.year, on.month)[1])
    fm = (st.vat_first_month or 1)
    k = ((on.month - fm) % 3)
    sm = on.month - k
    sy = on.year
    if sm < 1:
        sm += 12
        sy -= 1
    em, ey = sm + 2, sy
    if em > 12:
        em -= 12
        ey += 1
    return date(sy, sm, 1), date(ey, em, calendar.monthrange(ey, em)[1])


def vat201(start, end, adjustments=None, branch=None):   # v1.105.3 branch: the share of one branch or several (the return is of the company)
    """the boxes from the posted lines: amounts from the taxable lines (tax_base), VAT from the VAT lines; adjustments column as entered"""
    adj = adjustments or {}
    if isinstance(adj, list):   # v1.104.0 (checklist): rows {box, amount, vat} from a table – a list was a server error
        adj = {str(x.get('box') or ''): x for x in adj if isinstance(x, dict) and x.get('box')}
    if not isinstance(adj, dict):
        adj = {}
    adj = {k: v for k, v in adj.items() if isinstance(v, dict)}
    box = {k: {'amount': D0, 'vat': D0, 'adjustment': D0} for k, _ in VAT_BOX_LABELS}
    qs = lines(start, end, branch=branch).exclude(vat_box='')
    # v1.79.3 added up by the database per box (a quarter of a busy company has hundreds of thousands of VAT lines)
    for r in qs.filter(tax_base__isnull=False).values('vat_box').annotate(s=Sum('tax_base')):
        if r['vat_box'] in box:
            box[r['vat_box']]['amount'] += r['s'] or D0
    for r in qs.filter(tax_base__isnull=True).values('vat_box').annotate(d=Sum('debit'), c=Sum('credit')):
        b = r['vat_box']
        if b in box:
            box[b]['vat'] += ((r['c'] or D0) - (r['d'] or D0)) if b not in ('9', '10') else ((r['d'] or D0) - (r['c'] or D0))
    # reverse charge: the taxable amount of the purchase shows in box 3 (or 6) as well as box 10
    for r in lines(start, end, branch=branch).filter(vat_box='10', tax_base__isnull=False).values('tax__treatment').annotate(s=Sum('tax_base')):
        tr = r['tax__treatment'] or 'RC'
        box['3' if tr == 'RC' else '6']['amount'] += r['s'] or D0
    for k, v in adj.items():
        if k in box:
            for fk, bk in (('vat', 'adjustment'), ('amount', 'amount')):
                try:
                    box[k][bk] += Decimal(str(v.get(fk, 0) or 0).replace(',', ''))
                except Exception:   # noqa: BLE001  not a number: left out
                    pass
    out_keys = ['1a', '1b', '1c', '1d', '1e', '1f', '1g', '2', '3', '4', '5', '6', '7']
    box['8']['amount'] = sum((box[k]['amount'] for k in out_keys), D0)
    box['8']['vat'] = sum((box[k]['vat'] for k in out_keys if k not in ('4', '5')), D0)
    box['8']['adjustment'] = sum((box[k]['adjustment'] for k in out_keys), D0)
    box['11']['amount'] = box['9']['amount'] + box['10']['amount']
    box['11']['vat'] = box['9']['vat'] + box['10']['vat']
    box['11']['adjustment'] = box['9']['adjustment'] + box['10']['adjustment']
    due = r2(box['8']['vat'] + box['8']['adjustment'])
    rec = r2(box['11']['vat'] + box['11']['adjustment'])
    box['12']['vat'], box['13']['vat'], box['14']['vat'] = due, rec, r2(due - rec)
    for k in box:
        for f in ('amount', 'vat', 'adjustment'):
            box[k][f] = r2(box[k][f])
    return [{'box': k, 'label': lbl, **box[k]} for k, lbl in VAT_BOX_LABELS], r2(due - rec)


def return_rows(ret):
    """v1.97.0 the boxes of the return's form: UAE VAT 201, Saudi Arabia, Bahrain, Oman; India GSTR-3B (tables, payable by head)"""
    form = getattr(ret, 'form', 'AE') or 'AE'
    if form == 'AE':
        return vat201(ret.start, ret.end, ret.adjustments)
    if form == 'IN':
        from . import india as IN
        t, pay = IN.gstr3b(ret.start, ret.end)
        # v1.107.10 (QA 13) the GSTR-3B lines had their code as description ("3.1a  3.1a") and no tax payable line: the names of the
        # report GSTR-3B (Reports) and the tax payable after the input tax credit
        lab = {'3.1a': 'Outward taxable supplies', '3.1b': 'Zero rated (exports)', '3.1c': 'Nil rated / exempt', '3.1d': 'Inward supplies (reverse charge)',
               '4A3': 'ITC – inward supplies under reverse charge', '4A5': 'ITC – all other', '4D': 'ITC not available (blocked)', '4C': 'Net ITC available'}
        rows = [{'box': k, 'label': lab.get(k, k), 'amount': v['taxable'], 'vat': v['igst'] + v['cgst'] + v['sgst'], 'adjustment': D0} for k, v in t.items()]
        rows.append({'box': '6.1', 'label': 'Tax payable (3.1 a + d − 4 C)', 'amount': D0, 'vat': r2(sum(pay.values(), D0)), 'adjustment': D0})
        return rows, r2(sum(pay.values(), D0))
    from . import gcc as G
    return G.vat_return(form, ret.start, ret.end, ret.adjustments)


@transaction.atomic
@transaction.atomic   # v1.106.9: the lock below holds to the end
def file_vat(ret, user=None, reference=''):
    """the VAT accounts are cleared into "VAT payable to the FTA" at the end of the period"""
    must(ret.status == 'draft', 'This return is filed already.')
    # v1.106.9 (flow test): a second return for a period already filed was filed too (two Q3 2025 returns) – one at a time, never twice
    with connection.cursor() as _c:
        _c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f'vat-file:{connection.schema_name}'])
    clash = VatReturn.objects.filter(status='filed', start__lte=ret.end, end__gte=ret.start).exclude(pk=ret.pk).order_by('start').first()
    must(clash is None, f'The VAT return {clash.start:%d/%m/%Y} – {clash.end:%d/%m/%Y} covering these dates is filed already.' if clash else '')
    rows, due = return_rows(ret)
    ret.boxes = {r['box']: {k: str(r[k]) for k in ('amount', 'vat', 'adjustment')} for r in rows}
    ret.due = due
    out = []
    accs = set(Tax.objects.exclude(account__isnull=True).values_list('account_id', flat=True)) | set(Tax.objects.exclude(rc_account__isnull=True).values_list('rc_account_id', flat=True))
    for role in ('vat_out', 'vat_in'):
        try:
            accs.add(account(role).pk)
        except LedgerError:
            pass
    for a in GLAccount.objects.filter(pk__in=accs):
        bal = balance(a, ret.end)
        if not bal:
            continue
        out.append({'account': a, 'debit': -bal if bal < 0 else D0, 'credit': bal if bal > 0 else D0, 'description': f'VAT return {ret.start:%m/%Y}–{ret.end:%m/%Y}'})
    net = sum((x['debit'] - x['credit'] for x in out), D0)
    if out:
        out.append({'account': account('vat_settle'), 'debit': -net if net < 0 else D0, 'credit': net if net > 0 else D0, 'description': 'VAT payable to the FTA'})
        j = Journal.objects.filter(kind='general').order_by('id').first()
        ret.entry = make_entry(j, ret.end, out, narration=f'VAT return {ret.start:%d/%m/%Y} – {ret.end:%d/%m/%Y}', reference=reference, source='closing', user=user, manager=True)
    ret.status, ret.filed_at, ret.reference = 'filed', timezone.localdate(), reference
    ret.save()
    return ret


# ------------------------------------------------------------------ corporate tax
def corporate_tax(y):
    """accounting profit ± adjustments by the accounts' corporate-tax treatment → taxable income → 9 % above AED 375,000;
    small business relief (revenue up to AED 3 m, periods ending by 31 Dec 2029) when elected"""
    st = settings()
    pl = profit_and_loss(y.start, y.end)
    profit = pl['before_tax']
    adds = []
    for treat, label, factor in (('non_deductible', 'Expenses not deductible', Decimal(1)), ('half', 'Entertainment – 50 % not deductible', Decimal('0.5')),
                                 ('ct_expense', 'Corporate tax booked as expense', Decimal(1))):
        a = lines(y.start, y.end).filter(account__ct_treatment=treat).aggregate(d=Sum('debit'), c=Sum('credit'))
        amt = r2(((a['d'] or 0) - (a['c'] or 0)) * factor)
        if amt and treat != 'ct_expense':
            adds.append({'label': label, 'amount': amt})
    ex = lines(y.start, y.end).filter(account__ct_treatment='exempt_income').aggregate(d=Sum('debit'), c=Sum('credit'))
    exempt = r2((ex['c'] or 0) - (ex['d'] or 0))
    if exempt:
        adds.append({'label': 'Exempt income', 'amount': -exempt})
    taxable = r2(profit + sum((x['amount'] for x in adds), D0))
    revenue = r2(pl['revenue'] + pl['other_income'])
    sbr = bool(st.ct_sbr and revenue <= SBR_REVENUE and y.end <= SBR_LAST)
    if st.ct_qfzp:
        tax = D0
        note = 'Qualifying free zone person: 0 % on qualifying income (check the de minimis and substance conditions with your tax adviser).'
    elif sbr:
        tax = D0
        note = 'Small business relief elected: treated as having no taxable income (revenue up to AED 3 million, tax periods ending by 31 Dec 2029).'
    else:
        tax = r2(max(D0, taxable - CT_THRESHOLD) * CT_RATE)
        note = '0 % up to AED 375,000 of taxable income, 9 % above.'
    return {'year': y.name, 'revenue': revenue, 'profit': profit, 'adjustments': adds, 'taxable': taxable, 'tax': tax, 'sbr': sbr, 'note': note,
            'sbr_eligible': revenue <= SBR_REVENUE and y.end <= SBR_LAST}


# ------------------------------------------------------------------ the outbox of the other ZEO apps
def _guess_group(code):
    c = (code or '9')[0]
    return {'1': 'current_asset', '2': 'current_liability', '3': 'equity', '4': 'revenue', '5': 'cost_of_sales'}.get(c, 'expense')


@transaction.atomic
def import_outbox(batch, user=None, make_missing=True):
    """a journal of Payroll, Inventory, Property … (ZeoAccounting.JournalBatch) becomes a posted entry; the batch is marked posted"""
    must(batch.status in ('ready', 'draft', 'failed'), f'{batch.number or batch.pk} is {batch.get_status_display()}.')
    out, missing = [], []
    for ln in batch.lines.all():
        code = (ln.account or '').strip()
        a = GLAccount.objects.filter(code=code).first() or (GLAccount.objects.filter(code=ln.base_account).first() if ln.base_account else None)
        if a is None:
            if not make_missing:
                missing.append(code)
                continue
            a = GLAccount.objects.create(code=code[:20], name=(ln.label or code)[:150], group=_guess_group(code))
        cc = None
        if ln.department:
            cc = CostCentre.objects.filter(name=ln.department).first() or CostCentre.objects.create(code=f'D{ln.department_id or ""}'[:20] or ln.department[:20], name=ln.department[:120])
        x = {'account': a, 'debit': ln.debit, 'credit': ln.credit, 'description': ln.label, 'cost_centre': cc, 'branch_id': ln.branch_id,
             'dims': _outbox_dims(ln)}
        pr = (getattr(ln, 'partner_ref', '') or '')
        if pr.startswith('partner:') and pr[8:].isdigit():   # v1.101.2 the party of the line (a supplier's consignment settlement on the payable)
            from django.apps import apps as _ap
            x['partner'] = _ap.get_model('ZeoMasters', 'Partner').objects.filter(pk=int(pr[8:])).first()
        elif pr:   # v1.105.2 the business partner number the journal builder writes (Property, payroll …): one balance per customer / supplier
            from django.apps import apps as _ap
            x['partner'] = _ap.get_model('ZeoMasters', 'Partner').objects.filter(number=pr).first()
        an = getattr(ln, 'analytics', None) or {}
        if an.get('vat_box'):   # v1.105.2 the VAT 201 box of the line (Property invoices, payouts, vendor bills): taxable amount or VAT
            x['vat_box'], x['emirate'] = str(an['vat_box'])[:4], str(an.get('emirate') or '')[:2]
            if an.get('tax_base') not in (None, ''):
                x['tax_base'] = Decimal(str(an['tax_base'])) * (-1 if batch.reversal_of_id else 1)   # a reversal takes the amount out of the box
        out.append(x)
    must(not missing, 'These accounts are not in the chart of accounts: ' + ', '.join(sorted(set(missing))))
    j = Journal.objects.filter(kind='outbox').first() or Journal.objects.filter(kind='general').first()
    for x in out:   # v1.83.1 the branch of the line is kept (before: dropped – payroll journals had no branch); only a branch of this company
        if x.get('branch_id') and not _branch_exists(x['branch_id']):
            x.pop('branch_id', None)
    one = {x.get('branch_id') for x in out}   # v1.106.13 (QA 13) every line in one branch: the entry is in that branch too (Branches in the books –
    br = None                                    # a stock journal of the Sharjah store was listed under no branch)
    if len(one) == 1 and None not in one:
        from OrganisationManager.models import brnch_mstr
        br = brnch_mstr.objects.filter(pk=one.pop()).first()
    e = make_entry(j, batch.date, out, narration=f'{batch.get_source_display()} – {batch.source_label}'[:255], reference=batch.number or str(batch.pk),
                   source='outbox', source_ref=batch.pk, user=user, **({'branch': br} if br is not None else {}))
    batch.status, batch.connector, batch.external_id, batch.external_ref, batch.posted_at = 'posted', 'ledger', str(e.pk), e.number, timezone.now()
    batch.save(update_fields=['status', 'connector', 'external_id', 'external_ref', 'posted_at'])
    try:   # v1.106.7 provision balances and the air ticket provision used follow the posting (as when Odoo / Zoho Books post it)
        from ZeoAccounting.services import _apply_provisions
        _apply_provisions(batch)
    except Exception:   # noqa: BLE001 – never block the posting
        log.exception('apply provisions %s', batch.pk)
    try:   # v1.105.2 the Property document gets the entry number (it stayed "Not sent" after the Ledger posted it)
        from ZeoAccounting.services import property_posted
        property_posted(batch, 'posted')
    except Exception:   # noqa: BLE001 – never block the posting
        log.exception('property_posted %s', batch.pk)
    return e


def _branch_exists(pk):
    from django.apps import apps
    return apps.get_model('OrganisationManager', 'brnch_mstr').objects.filter(pk=pk).exists()


def _project_of(ln):
    """v1.93.0 (#165) the project of an outbox line: analytics {"project": id} (Inventory, Manufacturing, payroll cost allocation)"""
    v = (getattr(ln, 'analytics', None) or {}).get('project')
    if isinstance(v, dict):
        v = v.get('id')
    try:
        return int(str(v).lstrip('Pp')) if v not in (None, '') else None
    except ValueError:
        return None


def _outbox_dims(ln):
    """v1.83.1 the dimensions of a line of another app's journal: department, employee (and branch through the line's branch)"""
    from . import dims as DM
    out = {}
    for t in DM.types():
        sid = {'department': ln.department_id, 'employee': ln.employee_id, 'project': _project_of(ln)}.get(t.source)
        if sid:
            v = DM.value_for_source(t, sid)
            if v is not None:
                out[t.code] = v.code
    return out


def outbox_waiting():
    try:
        JB = apps.get_model('ZeoAccounting', 'JournalBatch')
    except LookupError:
        return []
    return list(JB.objects.filter(status='ready').order_by('date', 'id')[:500])


# ------------------------------------------------------------------ recurring, daily
def recurring_lines_problem(lines):
    """v1.106.12 fix (QA 15): the lines of a recurring entry checked before they are kept – a wrong one failed every night"""
    if not isinstance(lines, list) or not lines:
        return 'Add the lines (account, debit or credit).'
    dr = cr = D0
    for i, x in enumerate(lines, 1):
        if not isinstance(x, dict):
            return f'Line {i} is not valid.'
        code = str(x.get('account') or '').strip()
        if not code:
            return f'Line {i}: the account code.'
        if not GLAccount.objects.filter(code=code).exists():
            return f'Line {i}: there is no account {code}.'
        try:
            d, c = Decimal(str(x.get('debit') or 0)), Decimal(str(x.get('credit') or 0))
        except Exception:   # noqa: BLE001
            return f'Line {i}: debit and credit are amounts.'
        if d < 0 or c < 0:
            return f'Line {i}: no amount below 0.'
        if d and c:
            return f'Line {i} is either a debit or a credit.'
        if not d and not c:
            return f'Line {i}: the debit or the credit.'
        cc = str(x.get('cost_centre') or '').strip()
        if cc and not CostCentre.objects.filter(code=cc).exists():
            return f'Line {i}: there is no cost centre {cc}.'
        dr, cr = dr + d, cr + c
    if r2(dr) != r2(cr):
        return f'The debits ({r2(dr):,.2f}) and the credits ({r2(cr):,.2f}) are not equal.'
    return ''


def _recurring_next(r, anchor_day):
    """the next date: the same day of the month as the first entry (31 Jan → 28 Feb → 31 Mar, not the 28th for ever)"""
    m = {'month': 1, 'quarter': 3, 'year': 12}[r.every]
    y, mo = divmod(r.next_date.month - 1 + m, 12)
    yy, mm = r.next_date.year + y, mo + 1
    return r.next_date.replace(year=yy, month=mm, day=min(anchor_day, calendar.monthrange(yy, mm)[1]))


def run_recurring(on=None, user=None):
    """v1.106.12 fix (QA 15): each recurring entry on its own – one wrong template rolled back all of them, every night, and the
    job still showed as run; a template whose lines are wrong is skipped (and logged) and the others are made"""
    on = on or timezone.localdate()
    made = 0
    for r in Recurring.objects.filter(is_active=True, next_date__lte=on):
        problem = recurring_lines_problem(r.lines)
        if problem:
            log.error('recurring entry %s (%s) skipped: %s', r.pk, r.name, problem)
            continue
        first = Entry.objects.filter(source='recurring', source_ref=r.pk).order_by('date').values_list('date', flat=True).first()
        anchor = (first or r.next_date).day
        try:
            with transaction.atomic():
                while r.next_date <= on and (not r.end_date or r.next_date <= r.end_date):
                    ls = [{'account': GLAccount.objects.get(code=x['account']), 'debit': Decimal(str(x.get('debit') or 0)), 'credit': Decimal(str(x.get('credit') or 0)),
                           'description': x.get('description', ''), 'cost_centre': CostCentre.objects.filter(code=x.get('cost_centre') or '').first()} for x in r.lines]
                    cur = (r.currency or '').upper()
                    rate = None
                    if cur and cur != base_currency():   # v1.105.5 the lines are in the currency: each time at the rate of its date, the amount in currency kept
                        rate = fx(cur, r.next_date)
                        for x in ls:
                            x['currency'], x['amount_currency'] = cur, r2(x['debit'] - x['credit'])
                            x['debit'], x['credit'] = r2(x['debit'] * rate), r2(x['credit'] * rate)
                        diff = r2(sum((x['debit'] - x['credit'] for x in ls), D0))
                        if diff and ls:   # rounding: the last line takes the cent
                            big = max(ls, key=lambda x: x['debit'] + x['credit'])
                            if big['debit']:
                                big['debit'] = r2(big['debit'] - diff)
                            else:
                                big['credit'] = r2(big['credit'] + diff)
                    else:
                        cur = ''
                    make_entry(r.journal, r.next_date, ls, narration=r.name, source='recurring', source_ref=r.pk, user=user, post=r.auto_post, currency=cur, rate=rate)
                    made += 1
                    r.next_date = _recurring_next(r, anchor)
                r.save(update_fields=['next_date'])
        except Exception:   # noqa: BLE001
            log.exception('recurring entry %s (%s)', r.pk, r.name)
    return made

def daily():
    out = {'recurring': 0, 'pdc_cleared': 0}
    try:
        out['recurring'] = run_recurring()
    except Exception:   # noqa: BLE001
        log.exception('recurring entries')
    try:   # v1.83.1 part 2 the months of the prepayment / accrual / deferred-revenue schedules that have ended
        from . import closing as CL
        out['schedules'] = len(CL.run_schedules())
    except Exception:   # noqa: BLE001
        log.exception('schedules')
    for p in Payment.objects.filter(status='pdc', cheque_date__lte=timezone.localdate()):
        try:
            clear_pdc(p)
            out['pdc_cleared'] += 1
        except Exception:   # noqa: BLE001
            log.exception('PDC %s', p.pk)
    for e in Entry.objects.filter(status='posted', auto_reverse__lte=timezone.localdate(), reversals__isnull=True).exclude(auto_reverse__isnull=True):
        try:
            reverse_entry(e, e.auto_reverse)
        except Exception:   # noqa: BLE001
            log.exception('auto reverse %s', e.pk)
    return out


# ------------------------------------------------------------------ e-invoice (PINT AE) data
def einvoice_xml(doc):
    """UBL 2.1 invoice in the PINT AE profile – the data the accredited service provider sends (the company's ASP signs and transmits)"""
    from xml.sax.saxutils import escape as x
    st = settings()
    p = doc.partner
    cur = (doc.currency or base_currency()).upper()
    lines_xml = []
    all_lines = list(doc.lines.select_related('tax', 'product'))
    # v1.100.0 a negative out-of-scope line on an invoice with taxed lines is an amount the customer withholds (retention after VAT on the full value),
    # not a supply: EN 16931 (PINT AE, ZATCA) does not mix "not subject to VAT" with other categories (BR-O-11) – it goes to a note, the lines and
    # the amounts are the full value the invoice asks for
    taxed = any(x.tax and x.tax.treatment != 'OS' for x in all_lines)
    held = [x for x in all_lines if taxed and x.net < 0 and x.tax and x.tax.treatment == 'OS']
    use = [x for x in all_lines if x not in held]
    held_amt = -sum((x.net for x in held), Decimal(0))
    net_x = sum((x.net for x in use), Decimal(0))
    note = ''.join(f'<cbc:Note>{x(ln.description or "Withheld")}: {-ln.net} {(doc.currency or base_currency()).upper()} – withheld by the customer, '
                   f'payable later (no VAT effect)</cbc:Note>' for ln in held)
    for i, ln in enumerate(use, 1):
        t = ln.tax
        cat = {'SR': 'S', 'ZR': 'Z', 'EX': 'E', 'OS': 'O'}.get(t.treatment if t else 'SR', 'S')
        lines_xml.append(
            f'<cac:InvoiceLine><cbc:ID>{i}</cbc:ID><cbc:InvoicedQuantity unitCode="C62">{ln.qty}</cbc:InvoicedQuantity>'
            f'<cbc:LineExtensionAmount currencyID="{cur}">{ln.net}</cbc:LineExtensionAmount>'
            f'<cac:Item><cbc:Name>{x(ln.description or str(ln.product or ""))}</cbc:Name><cac:ClassifiedTaxCategory><cbc:ID>{cat}</cbc:ID>'
            f'<cbc:Percent>{(t.rate if t else 0):g}</cbc:Percent><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory></cac:Item>'
            f'<cac:Price><cbc:PriceAmount currencyID="{cur}">{ln.price}</cbc:PriceAmount></cac:Price></cac:InvoiceLine>')
    root = 'CreditNote' if doc.kind == 'credit' else 'Invoice'
    return (f'<?xml version="1.0" encoding="UTF-8"?><{root} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{root}-2" '
            f'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
            f'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
            f'<cbc:CustomizationID>urn:peppol:pint:billing-1@ae-1</cbc:CustomizationID><cbc:ProfileID>urn:peppol:bis:billing</cbc:ProfileID>'
            f'<cbc:ID>{x(doc.number)}</cbc:ID><cbc:UUID>{doc.einv_uuid}</cbc:UUID><cbc:IssueDate>{doc.date:%Y-%m-%d}</cbc:IssueDate>'
            f'<cbc:{"CreditNoteTypeCode" if root == "CreditNote" else "InvoiceTypeCode"}>{doc.einv_type or ("381" if root == "CreditNote" else "380")}'
            f'</cbc:{"CreditNoteTypeCode" if root == "CreditNote" else "InvoiceTypeCode"}>{note}<cbc:DocumentCurrencyCode>{cur}</cbc:DocumentCurrencyCode>'
            f'<cac:AccountingSupplierParty><cac:Party><cbc:EndpointID schemeID="0235">{x(st.endpoint_id or st.trn)}</cbc:EndpointID>'
            f'<cac:PartyTaxScheme><cbc:CompanyID>{x(st.trn)}</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme></cac:Party></cac:AccountingSupplierParty>'
            f'<cac:AccountingCustomerParty><cac:Party><cac:PartyName><cbc:Name>{x(str(p))}</cbc:Name></cac:PartyName>'
            f'<cac:PartyTaxScheme><cbc:CompanyID>{x(getattr(p, "tax_id", "") or "")}</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme></cac:Party></cac:AccountingCustomerParty>'
            f'<cac:TaxTotal><cbc:TaxAmount currencyID="{cur}">{doc.vat}</cbc:TaxAmount></cac:TaxTotal>'
            f'<cac:LegalMonetaryTotal><cbc:LineExtensionAmount currencyID="{cur}">{net_x}</cbc:LineExtensionAmount>'
            f'<cbc:TaxExclusiveAmount currencyID="{cur}">{net_x}</cbc:TaxExclusiveAmount><cbc:TaxInclusiveAmount currencyID="{cur}">{net_x + doc.vat}</cbc:TaxInclusiveAmount>'
            f'<cbc:PayableAmount currencyID="{cur}">{doc.balance + held_amt if held else doc.balance}</cbc:PayableAmount></cac:LegalMonetaryTotal>' + ''.join(lines_xml) + f'</{root}>')


def einvoice_problems(doc):
    st = settings()
    out = []
    if not st.trn:
        out.append('The company TRN is missing (Accounting › Setup).')
    if doc.sale and not getattr(doc.partner, 'tax_id', ''):
        out.append(f'{doc.partner} has no TRN – needed for a B2B e-invoice.')
    if not doc.number:
        out.append('Post the invoice first.')
    return out


# ------------------------------------------------------------------ checks
def integrity():
    """every posted entry balances; the receivable / payable control accounts equal the open documents and payments on account"""
    bad = []
    for e in Entry.objects.filter(status__in=('posted', 'reversed')).annotate(d=Sum('lines__debit'), c=Sum('lines__credit')):
        if r2(e.d or 0) != r2(e.c or 0):
            bad.append(f'{e.number} does not balance')
    tot = EntryLine.objects.filter(posted=True).aggregate(d=Sum('debit'), c=Sum('credit'))
    return {'entries_out_of_balance': bad, 'ledger_balanced': r2(tot['d'] or 0) == r2(tot['c'] or 0), 'debit': r2(tot['d'] or 0), 'credit': r2(tot['c'] or 0)}


# ------------------------------------------------------------------ v1.79.3 customer / supplier ledger and statement of open items
PARTY_KINDS = {True: ('invoice', 'credit'), False: ('bill', 'debit')}


def control_accounts(sale=True):
    """the receivable (or payable) control account of the set-up and every account marked as a customer (supplier) control account"""
    role = 'receivable' if sale else 'payable'
    ids = set(GLAccount.objects.filter(control=role).values_list('pk', flat=True))
    try:
        ids.add(account(role).pk)
    except LedgerError:
        pass
    return ids


def _branch_q(branch, field='branch'):
    ids = branch_ids(branch)   # v1.105.3 one branch or several
    return branch_in(ids, field) if ids is not None else Q()


def partner_ledger(date_from, date_to, sale=True, branch=None, partner=None, include_pdc=True, in_currency=False):
    """every posting on the customer (supplier) control accounts by partner: opening balance, the invoices, credit notes, receipts,
    payments, journals, exchange differences and returned cheques, with the running balance. Customer: + they owe us; supplier: + we owe them.
    include_pdc=False: the post-dated cheques still held at the end date are left out (lines and balances – the balance before the cheques).
    in_currency=False: amounts in the company currency (with the transaction currency and its amount);
    in_currency=True: one ledger per partner and currency, every amount and the balance in that currency (exchange revaluations left out)."""
    accs = control_accounts(sale)
    sgn = 1 if sale else -1
    base = base_currency()
    qs = EntryLine.objects.filter(posted=True, account_id__in=accs, partner__isnull=False, date__lte=date_to)
    ids = branch_ids(branch)   # v1.105.3 one branch or several
    if ids is not None:
        qs = qs.filter(Q(branch_id__in=ids) | Q(branch__isnull=True, entry__branch_id__in=ids)
                       | (Q(branch__isnull=True, entry__branch__isnull=True) if 0 in ids else Q(pk__in=[])))
    if partner:
        qs = qs.filter(partner_id=partner)
    lines_ = list(qs.select_related('entry', 'doc').order_by('date', 'entry_id', 'id'))
    pay_ids = {int(ln.entry.source_ref) for ln in lines_ if ln.entry.source == 'payment' and str(ln.entry.source_ref).isdigit()}
    pays = {p.pk: p for p in Payment.objects.filter(pk__in=pay_ids).select_related('clear_entry', 'partner')}
    held = {k for k, p in pays.items() if _held_pdc(p, date_to)}
    Partner = apps.get_model('ZeoMasters', 'Partner')
    groups = {}

    def grp(pid, cur):
        k = (pid, cur if in_currency else '')
        if k not in groups:
            groups[k] = {'partner_id': pid, 'currency': cur if in_currency else base, 'opening': D0, 'bal': D0, 'rows': [], 'debit': D0, 'credit': D0}
        return groups[k]

    for ln in lines_:
        e = ln.entry
        pay = pays.get(int(e.source_ref)) if e.source == 'payment' and str(e.source_ref).isdigit() else None
        if pay is not None and pay.pk in held and not include_pdc:
            continue
        cur = (ln.currency or e.currency or base).upper()
        if in_currency and e.source == 'fx':   # a revaluation changes the company-currency value only
            continue
        amt = r2((ln.debit - ln.credit) * sgn)
        fc = (abs(r2(ln.amount_currency)) * (1 if amt >= 0 else -1)) if ln.currency and ln.amount_currency else amt
        value = fc if in_currency else amt
        g = grp(ln.partner_id, cur)
        if date_from and ln.date < date_from:
            g['opening'] = r2(g['opening'] + value)
            g['bal'] = g['opening']
            continue
        g['bal'] = r2(g['bal'] + value)
        doc = ln.doc
        desc = ln.description or e.narration
        if pay is not None:   # a receipt / payment (its lines carry the document they settle)
            is_pdc = pay.method == 'cheque' and pay.cheque_date and pay.cheque_date > pay.date
            typ = ('Receipt' if pay.kind == 'receipt' else 'Payment') + (' – PDC' if is_pdc else '')
            if is_pdc and not e.reversal_of_id:   # as it stood at the end of the period
                typ += (f' (held, due {pay.cheque_date:%d/%m/%Y})' if pay.pk in held else
                        {'cleared': ' (cleared)', 'bounced': ' (returned)', 'reversed': ' (reversed)'}.get(pay.status, ''))
            if e.reversal_of_id:
                typ = 'Cheque returned' if pay.status == 'bounced' else 'Payment reversed'
            number, ref = pay.number, ' '.join(x for x in (pay.cheque_no and f'Chq {pay.cheque_no}', pay.cheque_bank, pay.reference) if x)
            desc = (f'Against {doc.number}' if doc is not None else (ln.description or 'On account')) if not e.reversal_of_id else (e.narration or desc)
            if pay.partner_id != ln.partner_id and not e.reversal_of_id:   # v1.79.6 paid by the head office (or for a branch)
                desc += f' – paid by {pay.partner}'
            url = f'r/payment/{pay.pk}'
        elif doc is not None:
            typ, number, ref = doc.get_kind_display(), doc.number, doc.supplier_ref or doc.reference
            if e.reversal_of_id:
                typ = f'{typ} cancelled'
            url = f'r/doc/{doc.pk}'
        else:
            typ = {'fx': 'Exchange revaluation', 'outbox': 'Other ZEO app', 'opening': 'Opening balance'}.get(e.source, 'Journal')
            if e.reversal_of_id:
                typ = 'Reversal'
            number, ref, url = e.number, e.reference, f'r/entry/{e.pk}'
        if in_currency:
            deb, cre = (abs(fc), D0) if ln.debit > 0 else (D0, abs(fc))
        else:
            deb, cre = ln.debit, ln.credit
        g['debit'] += deb
        g['credit'] += cre
        g['rows'].append({'kind': 'line', 'partner_id': ln.partner_id, 'date': ln.date, 'type': typ, 'number': number or e.number, 'entry': e.number,
                          'reference': ref or '', 'description': desc, 'due': ln.due_date, 'currency': cur, 'amount_currency': fc,
                          'debit': deb, 'credit': cre, 'amount': value, 'balance': g['bal'], 'pdc': bool(pay and pay.pk in held), 'url': url})
    partners = {p.pk: p for p in Partner.objects.filter(pk__in={k[0] for k in groups})}
    out = []
    for k in sorted(groups, key=lambda k: (str(partners[k[0]].name).lower() if k[0] in partners else '', k[0], k[1])):
        g = groups[k]
        if not g['rows'] and not g['opening']:
            continue
        g['rows'].insert(0, {'kind': 'opening', 'partner_id': g['partner_id'], 'date': date_from, 'balance': g['opening']})
        out.append({'partner': partners.get(g['partner_id']), 'partner_id': g['partner_id'], 'currency': g['currency'], 'opening': g['opening'],
                    'closing': g['bal'], 'debit': r2(g['debit']), 'credit': r2(g['credit']), 'rows': g['rows']})
    return out


def _held_pdc(p, on):
    """a post-dated cheque still held on the date (not cleared, returned or reversed by then)"""
    if p.method != 'cheque' or not p.cheque_date or p.date > on:
        return False
    if p.status == 'pdc':
        return True
    if p.status == 'cleared':
        return bool(p.clear_entry_id and p.clear_entry.date > on)
    if p.status in ('bounced', 'reversed'):   # held on the date if it was returned / reversed only later
        rev = Entry.objects.filter(reversal_of_id=p.entry_id).order_by('date').first() if p.entry_id else None
        return bool(rev and rev.date > on and p.cheque_date > p.date)
    return False


def _counted(p, on):
    """the payment settled its invoices on the date (posted by then and not returned / reversed by then)"""
    if p.date > on or p.status == 'draft':
        return False
    if p.status in ('bounced', 'reversed'):
        rev = Entry.objects.filter(reversal_of_id=p.entry_id).order_by('date').first() if p.entry_id else None
        return bool(rev and rev.date > on)
    return True


def open_items(on, sale=True, branch=None, partner=None, include_pdc=True, in_currency=False):
    """statement of account: the invoices / bills (and credit / debit notes) still open on the date by partner, before the post-dated cheques held,
    the payments on account, and the post-dated cheques held (received from customers / issued to suppliers) – to show under the open items.
    Open amount = total − payments counted on the date (a held PDC is not counted: it is listed below) − notes applied by the date.
    include_pdc=False: the cheques held are not listed (the open items stay before them – what is owed until the cheques clear).
    in_currency=True: one statement per partner and currency, the amounts in that currency."""
    _bc = base_currency()   # v1.107.10 (QA 10/16 repeat): once – it was read for every open item (10,043 reads of the ledger settings, 5 of the 6 s of Confirmations)
    kinds = PARTY_KINDS[sale]
    docs = Document.objects.filter(kind__in=kinds, date__lte=on).exclude(status__in=('draft', 'cancelled')).filter(_branch_q(branch))
    pays = Payment.objects.filter(kind='receipt' if sale else 'payment', date__lte=on).exclude(status='draft').filter(_branch_q(branch))
    if partner:   # v1.79.6 also the head office's receipts / payments that settle this partner's documents
        docs = docs.filter(partner_id=partner)
        pays = pays.filter(Q(partner_id=partner) | Q(allocations__doc__partner_id=partner)).distinct()
    docs = list(docs.select_related('partner', 'original'))
    pays = list(pays.select_related('partner', 'clear_entry', 'journal').prefetch_related('allocations', 'allocations__doc'))   # v1.106.16 (QA 10/16): journal and allocations with the list (two queries per payment before)
    held = {p.pk for p in pays if _held_pdc(p, on)}
    counted = {p.pk for p in pays if p.pk not in held and _counted(p, on)}
    alloc = defaultdict(lambda: D0)
    pdc_alloc = defaultdict(list)
    for a in Allocation.objects.filter(payment_id__in=held | counted).select_related('doc', 'doc__partner'):
        if a.payment_id in held:
            pdc_alloc[a.payment_id].append(a)
        else:
            alloc[a.doc_id] += (a.doc_amount or a.amount) + (a.discount or D0)   # v1.89.0 (#198) a discount taken settles too
    applied = defaultdict(lambda: D0)   # credit / debit notes on their original document
    # v1.106.11 a note settles its original only once both exist: a note dated before its invoice / bill is open in full until that date
    for n in Document.objects.filter(original__isnull=False, kind__in=kinds, date__lte=on, original__date__lte=on).exclude(status__in=('draft', 'cancelled')):
        applied[n.original_id] += r2(n.total - n.balance) if n.status in ('paid', 'part_paid') else D0
    by = defaultdict(lambda: {'items': [], 'pdc': []})
    for d in docs:
        sign = doc_sign(d)
        if sign > 0:
            open_amt = r2(d.total - alloc[d.pk] - applied[d.pk])
        else:   # a note: what was not applied to its original
            open_amt = r2(d.total - (r2(d.total - d.balance) if d.original_id and d.status in ('paid', 'part_paid')
                                     and d.original is not None and d.original.date <= on else D0) - alloc[d.pk])
        if open_amt <= Decimal('0.005'):
            continue
        rate = d.rate or Decimal(1)
        by[d.partner_id]['partner'] = d.partner
        from ZeoMasters import terms as _T
        parts = _T.open_instalments(d.schedule, d.total, open_amt) if (d.schedule and sign > 0) else [{'due': d.due_date or d.date, 'open': open_amt, 'label': ''}]
        for k, ins in enumerate(parts):   # v1.89.0 (#198) one row per open instalment
            due = ins['due']
            o_amt = r2(ins['open'])
            by[d.partner_id]['items'].append({'type': d.get_kind_display(), 'number': d.number + (f' ({ins.get("seq")}/{len(d.schedule)})' if len(parts) > 1 or len(d.schedule or []) > 1 else ''),
                                              'date': d.date, 'due': due, 'reference': d.supplier_ref or d.reference,
                                              'currency': (d.currency or _bc).upper(), 'total': r2(d.total * sign) if k == 0 else D0, 'open_currency': r2(o_amt * sign),
                                              'open': r2(o_amt * rate) * sign, 'days': max((on - due).days, 0), 'url': f'r/doc/{d.pk}'})
    for p in pays:
        rate = p.rate or Decimal(1)
        cur = (p.currency or p.journal.currency or _bc).upper() if p.journal_id else _bc
        if p.pk in held:
            al = pdc_alloc.get(p.pk, [])
            # v1.79.6 a cheque of a head office for its branches' documents: listed under each partner whose documents it pays (the rest on account
            # under the head office) – so each branch's net balance equals its ledger balance; one cheque only: the same as before
            parts = defaultdict(list)
            for a in al:
                parts[a.doc.partner_id].append(a)
            al = [a for a in al if a.doc.date <= on]   # v1.107.10 (QA 12) a document dated after the day: the cheque was on account that day
            rest = r2(p.amount - sum((a.amount for a in al), D0))
            if not al or rest > Decimal('0.005'):
                parts.setdefault(p.partner_id, [])
            for pid, als in parts.items():
                mine = rest if pid == p.partner_id else D0
                by[pid]['partner'] = als[0].doc.partner if als else p.partner
                by[pid]['pdc'].append({'number': p.number, 'date': p.date, 'cheque_no': p.cheque_no, 'cheque_date': p.cheque_date, 'bank': p.cheque_bank,
                                       'currency': cur, 'amount_currency': r2(sum((a.amount for a in als), D0) + mine),
                                       # in the company currency as the books took it off the open items: the part paid on a document at the
                                       # document's rate, the rest (on account) at the cheque's rate – so the net balance equals the ledger balance
                                       'amount': r2(sum((r2((a.doc_amount or a.amount) * (a.doc.rate or 1)) for a in als), D0) + r2(mine * rate)),
                                       'against': ', '.join(a.doc.number for a in als) or 'On account', 'url': f'r/payment/{p.pk}',
                                       'paid_by': str(p.partner) if pid != p.partner_id else ''})
        elif p.pk in counted:
            # v1.107.10 (QA 12) what it settled on documents dated after the day was still on account that day (a statement at 30/11 of a
            # receipt of 30/11 allocated in part to an invoice of 05/12 showed 157.50 owed against 0.00 in the customer's ledger)
            onacc = r2(p.amount - sum((a.amount for a in p.allocations.all() if a.doc.date <= on), D0))
            if onacc > Decimal('0.005'):
                by[p.partner_id]['partner'] = p.partner
                by[p.partner_id]['items'].append({'type': 'Payment on account' if not sale else 'Receipt on account', 'number': p.number, 'date': p.date, 'due': p.date,
                                                  'reference': ' '.join(x for x in (p.cheque_no and f'Chq {p.cheque_no}', p.reference) if x),
                                                  'currency': cur, 'total': -r2(p.amount), 'open_currency': -onacc, 'open': -r2(onacc * rate), 'days': 0,
                                                  'url': f'r/payment/{p.pk}'})
    out = []
    for pid, v in by.items():
        if partner and pid != int(partner):
            continue
        if not include_pdc:
            v['pdc'] = []
        keys = sorted({r['currency'] for r in v['items'] + v['pdc']}) if in_currency else [None]
        for cur in keys:
            items = [r for r in v['items'] if cur is None or r['currency'] == cur]
            pdc = [r for r in v['pdc'] if cur is None or r['currency'] == cur]
            items.sort(key=lambda r: (r['date'], r['number'] or ''))
            pdc.sort(key=lambda r: (r['cheque_date'] or r['date'], r['number'] or ''))
            fld_i, fld_p = ('open_currency', 'amount_currency') if cur else ('open', 'amount')
            outstanding = r2(sum((r[fld_i] for r in items), D0))
            pdc_total = r2(sum((r[fld_p] for r in pdc), D0))
            out.append({'partner': v['partner'], 'partner_id': pid, 'currency': cur or _bc, 'items': items, 'pdc': pdc,
                        'outstanding': outstanding, 'pdc_total': pdc_total, 'net': r2(outstanding - pdc_total)})
    out.sort(key=lambda x: (str(x['partner'].name).lower(), x['currency']))
    return out


# ------------------------------------------------------------------ v1.79.6 a head office with its branches in the ledgers and statements
HO_MODES = ('each', 'consolidated', 'branch_wise')


def _ho_families(groups):
    """the groups (one per partner and currency) put together per head office and currency: [(head office partner, currency, [member groups])];
    a partner without a head office is its own head office; the head office's own group first, then its branches by name"""
    Partner = apps.get_model('ZeoMasters', 'Partner')
    ho = head_office_map()
    fam = {}
    for g in groups:
        key = (ho.get(g['partner_id'], g['partner_id']), g['currency'])
        fam.setdefault(key, []).append(g)
    heads = {p.pk: p for p in Partner.objects.filter(pk__in={k[0] for k in fam})}
    out = []
    for (hid, cur), members in fam.items():
        members.sort(key=lambda g: (g['partner_id'] != hid, str(getattr(g['partner'], 'name', '') or '').lower()))
        out.append((heads.get(hid), cur, members))
    out.sort(key=lambda t: (str(getattr(t[0], 'name', '') or '').lower(), t[1]))
    return out


def ledger_by_head_office(groups, mode):
    """partner_ledger groups → one group per head office (and currency). Every line carries 'branch' (the customer / supplier it belongs to).
    consolidated: the lines of the head office and its branches in date order with one running balance;
    branch_wise: each branch's lines with its own opening, running balance and closing ('branch_opening' / 'branch_closing' rows)."""
    if mode not in ('consolidated', 'branch_wise'):
        return groups
    out = []
    for head, cur, members in _ho_families(groups):
        if len(members) == 1 and members[0]['partner_id'] == getattr(head, 'pk', None):   # no branches in the period: as before
            out.append(members[0])
            continue
        opening = r2(sum((g['opening'] for g in members), D0))
        g2 = {'partner': head, 'partner_id': getattr(head, 'pk', members[0]['partner_id']), 'currency': cur, 'opening': opening,
              'closing': r2(sum((g['closing'] for g in members), D0)), 'debit': r2(sum((g['debit'] for g in members), D0)),
              'credit': r2(sum((g['credit'] for g in members), D0)), 'branches': len(members)}
        rows = [{'kind': 'opening', 'partner_id': g2['partner_id'], 'date': members[0]['rows'][0]['date'], 'balance': opening}]
        if mode == 'consolidated':
            lines_ = []
            for i, g in enumerate(members):
                name = str(g['partner'] or '')
                lines_ += [(r['date'], i, n, dict(r, branch=name)) for n, r in enumerate(g['rows']) if r['kind'] == 'line']
            lines_.sort(key=lambda t: (t[0], t[1], t[2]))
            bal = opening
            for *_, r in lines_:
                bal = r2(bal + r['amount'])
                r['balance'] = bal
                rows.append(r)
        else:
            for g in members:
                name = str(g['partner'] or '')
                rows.append({'kind': 'branch_opening', 'branch': name, 'date': g['rows'][0]['date'], 'balance': g['opening']})
                rows += [dict(r, branch=name) for r in g['rows'] if r['kind'] == 'line']
                rows.append({'kind': 'branch_closing', 'branch': name, 'balance': g['closing'], 'debit': r2(g['debit']), 'credit': r2(g['credit'])})
        g2['rows'] = rows
        out.append(g2)
    return out


def open_items_by_head_office(groups, mode):
    """open_items groups → one group per head office (and currency); items and cheques carry 'branch'.
    branch_wise: g['branches'] = [{'branch', 'items', 'pdc', 'outstanding', 'pdc_total', 'net'}] in the order printed."""
    if mode not in ('consolidated', 'branch_wise'):
        return groups
    out = []
    for head, cur, members in _ho_families(groups):
        if len(members) == 1 and members[0]['partner_id'] == getattr(head, 'pk', None):   # nothing open at its branches: as before
            out.append(members[0])
            continue
        items, pdc, parts = [], [], []
        for g in members:
            name = str(g['partner'] or '')
            gi = [dict(r, branch=name) for r in g['items']]
            gp = [dict(r, branch=name) for r in g['pdc']]
            items += gi
            pdc += gp
            parts.append({'branch': name, 'partner_id': g['partner_id'], 'items': gi, 'pdc': gp, 'outstanding': g['outstanding'], 'pdc_total': g['pdc_total'], 'net': g['net']})
        if mode == 'consolidated':
            items.sort(key=lambda r: (r['date'], r['number'] or ''))
            pdc.sort(key=lambda r: (r['cheque_date'] or r['date'], r['number'] or ''))
        outstanding, pdc_total = r2(sum((g['outstanding'] for g in members), D0)), r2(sum((g['pdc_total'] for g in members), D0))
        out.append({'partner': head, 'partner_id': getattr(head, 'pk', members[0]['partner_id']), 'currency': cur, 'items': items, 'pdc': pdc,
                    'outstanding': outstanding, 'pdc_total': pdc_total, 'net': r2(outstanding - pdc_total), 'branches': parts})
    return out
