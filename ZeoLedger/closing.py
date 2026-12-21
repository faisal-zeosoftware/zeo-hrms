"""v1.83.1 part 2 – journals, close and settlements:
allocations by % or by a statistical account, journal templates, prepayment / accrual / deferred-revenue schedules, journal approval
(in Accounting or through a ZEO Flow approval flow), posting preview, audit period 13, the month-end checklist, netting a customer
against a supplier, write-offs with approval and the statement of changes in equity."""
import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from . import dims as DM
from . import services as S
from .models import (AllocRule, BankStatement, CloseTask, Document, Entry, EntryLine, FiscalYear, GLAccount, Journal, JournalTemplate, Netting,
                     Payment, Period, Recurring, Schedule, StatValue, WriteOff)

D0 = Decimal(0)
must, r2 = S.must, S.r2


def month_end(d):
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def ensure_account(code, name, group, name_ar=''):
    """an account a feature needs, made in the chart the first time (a company may point the role elsewhere in the set-up)"""
    a = GLAccount.objects.filter(code=code).first()
    if a is None:
        # v1.107.2 (50-user test): two users posting the first revaluation (or another first use) at the same moment – the second one
        # stopped with 'Code "3300" exists already'; it now uses the account the first one made
        from django.db import IntegrityError, transaction
        try:
            with transaction.atomic():
                a = GLAccount.objects.create(code=code, name=name, name_ar=name_ar, group=group)
        except IntegrityError:
            a = GLAccount._base_manager.filter(code=code).first()
            if a is None:
                raise
    return a


def role_account(role, code, name, group, name_ar=''):
    c = (S.settings().accounts or {}).get(role)
    if c:
        return S.account(role)
    return ensure_account(code, name, group, name_ar)


def general_journal():
    return Journal.objects.filter(kind='general', is_active=True).order_by('id').first() or Journal.objects.filter(kind='general').order_by('id').first()


def parse_dims(text):
    """"BR:DXB DEPT:SAL" or {"BR": "DXB"} → {"BR": "DXB", "DEPT": "SAL"}"""
    if isinstance(text, dict):
        return {str(k).strip().upper(): str(v).strip() for k, v in text.items() if str(v).strip()}
    out = {}
    for part in str(text or '').replace(',', ' ').split():
        if ':' in part:
            k, v = part.split(':', 1)
            if k.strip() and v.strip():
                out[k.strip().upper()] = v.strip()
    return out


def dims_text(d):
    return ' '.join(f'{k}:{v}' for k, v in (d or {}).items())


def _acc(code, what='account'):
    a = GLAccount.objects.filter(code=str(code or '').strip()).first()
    must(a is not None, f'{what.capitalize()} {code} is not in the chart of accounts.')
    return a


# ------------------------------------------------------------------ statistical accounts and allocations
def stat_total(acc, value_code, dim_code, date_from, date_to):
    """the statistical quantity of one dimension value (and the values under it) in the period; none in the period: the latest before it"""
    t = DM.type_of(dim_code)
    v = DM.find_value(t, value_code) if t else None
    codes = {value_code}
    if v is not None:
        codes |= {x.code for x in v.type.values.all() if DM.under(x, {value_code}, t)}
    qs = [x for x in StatValue.objects.filter(account=acc, date__lte=date_to) if str((x.dims or {}).get(dim_code, '')) in codes]
    inside = [x for x in qs if x.date >= date_from]
    if inside:
        return sum((x.value for x in inside), D0)
    if qs:   # a stock figure (head count, area): the latest value before the period
        last = max(x.date for x in qs)
        return sum((x.value for x in qs if x.date == last), D0)
    return D0


def alloc_shares(rule, date_from, date_to):
    """[(value code, share 0..1)] of the rule"""
    rows = [x for x in (rule.targets or []) if str(x.get('value') or '').strip()]
    must(rows, 'Add the values to allocate to.')
    t = rule.dimension
    for x in rows:
        v = DM.find_value(t, str(x['value']).strip())
        must(v is not None, f'{t.code}: "{x["value"]}" is not a value of this dimension.')
        must(not DM.is_level(v), f'{t.code}: {v.code} is a level total – allocate to values under it.')
    if rule.basis == 'percent':
        pcts = [Decimal(str(x.get('percent') or 0)) for x in rows]
        must(r2(sum(pcts, D0)) == Decimal(100), f'The percentages add up to {r2(sum(pcts, D0))} – they must add up to 100.')
        return [(str(x['value']).strip(), p / 100) for x, p in zip(rows, pcts)]
    must(rule.stat_account_id, 'Choose the statistical account.')
    q = [(str(x['value']).strip(), stat_total(rule.stat_account, str(x['value']).strip(), t.code, date_from, date_to)) for x in rows]
    tot = sum((b for _, b in q), D0)
    must(tot > 0, f'{rule.stat_account}: no quantities for these values up to {date_to:%d/%m/%Y}.')
    return [(c, b / tot) for c, b in q]


def alloc_balances(rule, date_from, date_to):
    """{account: Dr−Cr in the period} of the rule's accounts, only the lines of the source value when one is set"""
    accs = [a for a in GLAccount.objects.filter(is_heading=False) if DM.in_spec(a.code, DM.parse_accounts(rule.accounts))]
    must(accs, f'No account matches "{rule.accounts}".')
    qs = S.lines(date_from, date_to).filter(account__in=accs)
    src = parse_dims(rule.source)
    for code, val in src.items():
        t = DM.type_of(code)
        must(t is not None, f'"{code}" is not a dimension.')
        v = DM.find_value(t, val)
        must(v is not None, f'{code}: "{val}" is not a value of this dimension.')
        qs = qs.filter(**{f'd{t.slot}_id__in': DM.leaf_ids(v)})
    out = {}
    for r in qs.values('account').annotate(d=Sum('debit'), c=Sum('credit')):
        amt = r2((r['d'] or 0) - (r['c'] or 0))
        if amt:
            out[r['account']] = amt
    return out, src


@transaction.atomic
def run_allocation(rule, date_from, date_to, user=None):
    must(rule.is_active, f'{rule} is not active.')
    must(date_from <= date_to, 'The period runs backwards.')
    shares = alloc_shares(rule, date_from, date_to)
    bal, src = alloc_balances(rule, date_from, date_to)
    must(bal, f'Nothing to allocate: the accounts of {rule.code} have no balance from {date_from:%d/%m/%Y} to {date_to:%d/%m/%Y}.')
    to = _acc(rule.to_account, 'the account to post to') if rule.to_account else None
    t = rule.dimension
    lines_ = []
    accs = {a.pk: a for a in GLAccount.objects.filter(pk__in=bal)}
    for aid, amt in sorted(bal.items()):
        a = accs[aid]
        dr = amt > 0
        amt_abs = abs(amt)
        # take the balance off where it is …
        lines_.append({'account': a, 'debit': D0 if dr else amt_abs, 'credit': amt_abs if dr else D0, 'dims': dict(src),
                       'description': f'{rule.code} allocation out'})
        # … and spread it over the values; the last value takes the rounding
        done = D0
        for i, (code, share) in enumerate(shares):
            part = r2(amt_abs * share) if i < len(shares) - 1 else r2(amt_abs - done)
            done += part
            if part:
                lines_.append({'account': to or a, 'debit': part if dr else D0, 'credit': D0 if dr else part, 'dims': {**src, t.code: code},
                               'description': f'{rule.code} allocation to {t.code} {code} ({r2(share * 100)} %)'})
    e = S.make_entry(rule.journal or general_journal(), date_to, lines_, narration=f'Allocation {rule.code} {rule.name} {date_from:%d/%m/%Y}–{date_to:%d/%m/%Y}',
                     reference=rule.code, source='allocation', user=user, post=rule.post, manager=True)
    rule.last_run = date_to
    rule.save(update_fields=['last_run'])
    return e


# ------------------------------------------------------------------ journal templates
@transaction.atomic
def entry_from_template(tpl, on, amount=None, user=None, narration=''):
    rows = [x for x in (tpl.lines or []) if str(x.get('account') or '').strip()]
    must(rows, 'Add the lines of the template.')
    amount = Decimal(str(amount)) if amount not in (None, '') else None
    pct_rows = [x for x in rows if x.get('percent') not in (None, '', 0, '0')]
    must(not pct_rows or amount is not None, 'The template has lines in % – enter the amount.')
    lines_ = []
    done = {'dr': D0, 'cr': D0}
    last_pct = {}
    for i, x in enumerate(rows):
        side = 'cr' if str(x.get('side') or '').strip().lower() in ('cr', 'credit', 'c') else 'dr'
        if x.get('percent') not in (None, '', 0, '0'):
            last_pct[side] = i
    for i, x in enumerate(rows):
        side = 'cr' if str(x.get('side') or '').strip().lower() in ('cr', 'credit', 'c') else 'dr'
        if x.get('percent') not in (None, '', 0, '0'):
            pct = Decimal(str(x['percent']))
            amt = r2(amount * pct / 100)
            if last_pct.get(side) == i:   # the last % line of each side takes the rounding, so the side adds up to the amount
                tot_pct = sum((Decimal(str(y['percent'])) for y in rows if y.get('percent') not in (None, '', 0, '0')
                               and ('cr' if str(y.get('side') or '').strip().lower() in ('cr', 'credit', 'c') else 'dr') == side), D0)
                if tot_pct == 100:
                    amt = r2(amount - done[side])
            done[side] += amt
        else:
            amt = r2(Decimal(str(x.get('amount') or 0)))
        lines_.append({'account': _acc(x['account']), 'debit': amt if side == 'dr' else D0, 'credit': amt if side == 'cr' else D0,
                       'description': x.get('description') or narration or tpl.narration or tpl.name, 'dims': parse_dims(x.get('dims'))})
    e = S.make_entry(tpl.journal or general_journal(), on, lines_, narration=narration or tpl.narration or tpl.name, reference=tpl.code, user=user, post=False)
    return e


# ------------------------------------------------------------------ prepayment / accrual / deferred-revenue schedules
def schedule_plan(s):
    """[(month end, amount)] – equal months, or by the days of each month (a start in the middle of a month makes a short first month and
    a short last month); the last month takes the rounding"""
    must(s.months and s.months > 0, 'Enter the number of months.')
    must(s.amount and s.amount > 0, 'Enter the amount.')
    end = S.add_months(s.start, s.months) - timedelta(days=1)
    plan = []
    if s.method == 'days':
        days = (end - s.start).days + 1
        d = s.start
        while d <= end:
            me = min(month_end(d), end)
            plan.append([me, (me - d).days + 1])
            d = me + timedelta(days=1)
        out, done = [], D0
        for i, (me, n) in enumerate(plan):
            amt = r2(s.amount * n / days) if i < len(plan) - 1 else r2(s.amount - done)
            done += amt
            out.append((me, amt))
        return out
    each = r2(s.amount / s.months)
    out, done = [], D0
    for i in range(s.months):
        me = month_end(S.add_months(date(s.start.year, s.start.month, 1), i))
        amt = each if i < s.months - 1 else r2(s.amount - done)
        done += amt
        out.append((me, amt))
    return out


def schedule_check(s):
    must(s.pl_account.type in ('income', 'expense'), f'{s.pl_account} is not an income or expense account.', 'pl_account')
    must(s.bs_account.type in ('asset', 'liability'), f'{s.bs_account} is not a balance-sheet account.', 'bs_account')
    if s.kind == 'deferred':
        must(s.pl_account.type == 'income', 'Deferred revenue is released to an income account.', 'pl_account')
    else:
        must(s.pl_account.type == 'expense', 'A prepayment or accrual is spread to an expense account.', 'pl_account')


@transaction.atomic
def post_schedule(s, upto, user=None):
    """posts every month of the schedule ending on or before the date that is not posted yet; returns the entries"""
    must(s.status == 'active', f'{s} is {s.get_status_display().lower()}.')
    schedule_check(s)
    if not s.number:
        s.number = S.next_number('SCH', on=getattr(s, 'date', None))
    done = {x['month'] for x in (s.posted or [])}
    made = []
    for me, amt in schedule_plan(s):
        if me > upto or me.isoformat() in done or not amt:
            continue
        if s.kind == 'deferred':   # Dr deferred revenue / Cr revenue
            ls = [{'account': s.bs_account, 'debit': amt, 'dims': dict(s.dims or {}), 'partner': s.partner},
                  {'account': s.pl_account, 'credit': amt, 'dims': dict(s.dims or {})}]
        else:                      # Dr expense / Cr prepaid (or accrued)
            ls = [{'account': s.pl_account, 'debit': amt, 'dims': dict(s.dims or {})},
                  {'account': s.bs_account, 'credit': amt, 'dims': dict(s.dims or {}), 'partner': s.partner}]
        for ln in ls:
            ln['description'] = f'{s.number} {s.name} – {me:%b %Y}'
            ln['branch'] = s.branch
        e = S.make_entry(s.journal or general_journal(), me, ls, narration=f'{s.get_kind_display().split(" (")[0]} {s.number} {s.name} – {me:%b %Y}',
                         reference=s.number, source='schedule', source_ref=f'SCH{s.pk}', partner=s.partner, branch=s.branch, user=user, manager=True)
        s.posted = list(s.posted or []) + [{'month': me.isoformat(), 'amount': str(amt), 'entry': e.number}]
        made.append(e)
    if len(s.posted or []) >= len(schedule_plan(s)):
        s.status = 'done'
    s.save()
    return made


def schedule_remaining(s):
    done = sum((Decimal(x['amount']) for x in (s.posted or [])), D0)
    return r2(s.amount - done)


def run_schedules(on=None, user=None):
    """daily: post the months that have ended for the schedules set to post by themselves"""
    on = on or timezone.localdate()
    out = []
    for s in Schedule.objects.filter(status='active', auto_post=True):
        try:
            out += post_schedule(s, on, user)
        except S.LedgerError:
            continue
    return out


# ------------------------------------------------------------------ approval of journal entries
def needs_approval(e):
    st = S.settings()
    lim = st.je_approval_above
    if lim is None or e.source != 'manual':
        return False
    tot = e.lines.aggregate(d=Sum('debit'))['d'] or D0
    return r2(tot) > r2(lim)


def approval_flow():
    st = S.settings()
    if not st.je_approval_flow:
        return None
    try:
        from ZeoFlow.models import ApprovalFlow
    except Exception:   # noqa: BLE001 – ZEO Flow not installed
        return None
    return ApprovalFlow.objects.filter(pk=st.je_approval_flow, active=True).first()


def submit_entry(e, user=None, note=''):
    must(e.status == 'draft', 'Only a draft is sent for approval.')
    must(e.approval in ('', 'rejected'), 'This entry is already ' + ('waiting for approval.' if e.approval == 'pending' else 'approved.'))
    must(e.lines.exists(), 'Add the lines of the entry.')
    fl = approval_flow()
    e.approval = 'pending'
    e.approved_by, e.approved_at = None, None
    # v1.107.2 (test finding 5): the flow's amount ("Total") was 0 on a draft, so an amount level was skipped – it is the debit total
    e.total = r2(e.lines.aggregate(d=Sum('debit'))['d'] or D0)
    e.save(update_fields=['approval', 'approved_by', 'approved_at', 'total'])
    if fl is not None:
        from ZeoFlow import approvals as FA
        try:
            FA.submit(fl.pk, e, user=user, note=note)
        except FA.Refused as ex:
            raise S.LedgerError(str(ex))
        e.refresh_from_db()
        return 'flow'
    return 'ledger'


def decide_entry(e, user, approve, note=''):
    """the finance manager approves or rejects in Accounting (when no ZEO Flow flow is set) – never the person who made the entry"""
    must(e.status == 'draft' and e.approval == 'pending', 'This entry is not waiting for approval.')
    must(approval_flow() is None, 'This entry is approved in ZEO Flow (My approvals).')
    must(user is None or e.created_by_id != user.pk, 'The person who made the entry cannot approve it.')
    e.approval = 'approved' if approve else 'rejected'
    e.approved_by, e.approved_at = (user, timezone.now()) if approve else (None, None)
    e.save(update_fields=['approval', 'approved_by', 'approved_at'])
    return e


def sync_flow_decision(e):
    """v1.107.2 (test finding 5): an entry still 'pending' whose ZEO Flow request was already decided (sent before 1.107.2 through a flow
    without the status field) takes the decision now."""
    if e.approval != 'pending' or e.status != 'draft' or approval_flow() is None:
        return e
    try:
        from ZeoFlow.models import ApprovalRequest
        from ZeoFlow import registry as FR
        req = ApprovalRequest.objects.filter(model=FR.model_key(type(e)), object_id=str(e.pk)).order_by('-pk').first()
    except Exception:   # noqa: BLE001
        return e
    if req is not None and req.status in ('approved', 'rejected'):
        e.on_approval_decision(req.status, req)
    return e


def check_approval(e):
    sync_flow_decision(e)
    if needs_approval(e):
        must(e.approval == 'approved', f'Journal entries above {S.settings().je_approval_above:,.2f} need approval – send it for approval first.')


# ------------------------------------------------------------------ posting preview
class _Rollback(Exception):
    pass


def preview(fn):
    """runs a posting and undoes it: the journal lines it would make (or the reason it is refused). fn returns the entry (or an object with .entry)."""
    out = {'lines': [], 'problem': ''}
    try:
        with transaction.atomic():
            r = fn()
            e = r if isinstance(r, Entry) else getattr(r, 'entry', None)
            if e is not None:
                e.refresh_from_db()
                for ln in e.lines.select_related('account', 'partner'):
                    out['lines'].append({'account': DM.display(ln.account, ln), 'name': ln.account.name, 'partner': str(ln.partner or ''),
                                         'description': ln.description, 'debit': ln.debit, 'credit': ln.credit,
                                         'dims': ' '.join(f'{t.code}:{getattr(ln, f"d{t.slot}").code}' for t in DM.types() if getattr(ln, f'd{t.slot}_id', None))})
            raise _Rollback()
    except _Rollback:
        pass
    except S.LedgerError as ex:
        out['problem'] = ex.message
    return out


# ------------------------------------------------------------------ audit period 13
def period13(y, make=False):
    p = y.periods.filter(number=13).first()
    if p is None and make:
        p = Period.objects.create(year=y, number=13, start=y.end, end=y.end)
    return p


def check_period13(e, manager):
    """an audit adjustment: dated the last day of the year, in period 13 – open while period 12 may already be closed; the finance manager only"""
    y = S.fiscal_year_of(e.date)
    must(e.date == y.end, f'An audit-period entry is dated the last day of the year ({y.end:%d/%m/%Y}).', 'date')
    must(y.status == 'open', f'The financial year {y.name} is closed – reopen it to post audit adjustments.', 'date')
    p = period13(y)
    must(p is not None, f'{y.name} has no audit period 13 – add it on the financial year.', 'date')
    must(p.status == 'open', f'Audit period 13 of {y.name} is {p.get_status_display().split(" –")[0].lower()}.', 'date')
    must(manager, 'Only the finance manager posts audit adjustments.')
    st = S.settings()
    if st.lock_date and e.date <= st.lock_date:
        raise S.LedgerError(f'The books are locked up to {st.lock_date:%d/%m/%Y}.', 'date')


# ------------------------------------------------------------------ month-end checklist
AUTO_TASKS = [
    ('drafts', 'No draft journal entries, invoices or payments dated in the period'),
    ('outbox', 'The journals of the other ZEO apps are posted (payroll, inventory …)'),
    ('ar_tie', 'Customer open items equal the receivable control account'),
    ('ap_tie', 'Supplier open items equal the payable control account'),
    ('bank', 'Every bank account reconciled at the period end (difference 0)'),
    ('recurring', 'Recurring entries due in the period are made'),
    ('schedules', 'Prepayments, accruals and deferred revenue posted for the month'),
    ('fx', 'Foreign-currency balances revalued at the period end'),
    ('balance', 'Every entry balances and the ledger balances'),
]
MANUAL_TASKS = [
    ('stock', 'Stock count or valuation reviewed against the inventory account'),
    ('payroll', 'Payroll of the month posted and checked against the payroll register'),
    ('review', 'Profit and loss and balance sheet reviewed by the finance manager'),
]


def _tie(sale, on):
    """the control accounts' balance and the open items on the date (receivable: debit balance; payable: credit balance)"""
    ids = S.control_accounts(sale)
    a = S.lines(None, on).filter(account_id__in=ids).aggregate(d=Sum('debit'), c=Sum('credit'))
    gl = r2((a['d'] or 0) - (a['c'] or 0))
    if not sale:
        gl = -gl
    oi = r2(sum((x['outstanding'] for x in S.open_items(on, sale=sale, include_pdc=False)), D0))
    return gl, oi


def run_checks(p):
    """(code, ok, result text) for every automatic step"""
    out = []
    on, start = p.end, p.start
    n = Entry.objects.filter(status='draft', date__gte=start, date__lte=on).count() + Document.objects.filter(status='draft', date__gte=start, date__lte=on).count() \
        + Payment.objects.filter(status='draft', date__gte=start, date__lte=on).count()
    out.append(('drafts', n == 0, 'None.' if not n else f'{n} draft(s) dated in the period.'))
    w = [b for b in S.outbox_waiting() if b.date <= on]
    out.append(('outbox', not w, 'None waiting.' if not w else f'{len(w)} journal(s) of the other apps waiting to be posted.'))
    for code, sale in (('ar_tie', True), ('ap_tie', False)):
        gl, oi = _tie(sale, on)
        out.append((code, gl == oi, f'Control account {gl:,.2f}, open items {oi:,.2f}' + ('.' if gl == oi else f' – difference {r2(gl - oi):,.2f}.')))
    bad = []
    for j in Journal.objects.filter(kind='bank', is_active=True).exclude(account=None):
        if not BankStatement.objects.filter(journal=j).exists():
            continue
        last = BankStatement.objects.filter(journal=j, date__lte=on).order_by('-date', '-id').first()
        rec = S.reconciliation(j, on)
        if last is None or last.date < on:
            bad.append(f'{j.code}: no statement up to {on:%d/%m/%Y}')
            continue
        diff = r2(rec['book'] - rec['outstanding_in'] + rec['outstanding_out'] + rec['unmatched_statement'] - last.closing)
        if diff:
            bad.append(f'{j.code}: difference {diff:,.2f}')
    out.append(('bank', not bad, 'Reconciled.' if not bad else '; '.join(bad) + '.'))
    rec_due = Recurring.objects.filter(is_active=True, next_date__lte=on).filter(Q(end_date__isnull=True) | Q(end_date__gte=on)).count()
    out.append(('recurring', rec_due == 0, 'Made.' if not rec_due else f'{rec_due} recurring entr{"y" if rec_due == 1 else "ies"} due and not made.'))
    late = []
    for s in Schedule.objects.filter(status='active'):
        done = {x['month'] for x in (s.posted or [])}
        if any(me <= on and me.isoformat() not in done for me, _ in schedule_plan(s)):
            late.append(str(s))
    out.append(('schedules', not late, 'Posted.' if not late else 'Not posted: ' + ', '.join(late[:10]) + '.'))
    base = S.base_currency()
    foreign = Document.objects.filter(status__in=('posted', 'part_paid'), date__lte=on).exclude(currency='').exclude(currency=base).exists()
    reval = Entry.objects.filter(source='fx', date=on, status__in=('posted', 'reversed')).exists()
    out.append(('fx', (not foreign) or reval, 'No open foreign-currency items.' if not foreign else ('Revalued.' if reval else f'Run the exchange revaluation at {on:%d/%m/%Y}.')))
    ig = S.integrity()
    ok = not ig['entries_out_of_balance'] and ig['ledger_balanced']
    out.append(('balance', ok, 'Balanced.' if ok else '; '.join(ig['entries_out_of_balance'][:5]) or 'The ledger does not balance.'))
    return out


def checklist(p, user=None):
    """makes the steps of the period (once) and runs the automatic ones again"""
    for i, (code, name) in enumerate(AUTO_TASKS):
        CloseTask.objects.get_or_create(period=p, code=code, defaults={'name': name, 'auto': True, 'seq': i + 1})
    for i, (code, name) in enumerate(MANUAL_TASKS):
        CloseTask.objects.get_or_create(period=p, code=code, defaults={'name': name, 'auto': False, 'seq': 50 + i})
    res = {c: (ok, txt) for c, ok, txt in run_checks(p)}
    for t in p.close_tasks.filter(auto=True):
        if t.code in res and t.status != 'waived':
            ok, txt = res[t.code]
            t.status, t.result = ('ok' if ok else 'problem'), txt[:400]
            t.done_at = timezone.now()
            t.save(update_fields=['status', 'result', 'done_at'])
    return list(p.close_tasks.all())


def tick(t, user, status, note=''):
    must(status in ('done', 'waived', 'open'), 'Choose done, waived or to do.')
    if status == 'waived':
        must(note.strip(), 'Say why the step is waived.', 'note')
    must(t.period.status == 'open', f'{t.period} is already closed.')
    t.status, t.note = status, (note or t.note)[:255]
    t.done_by, t.done_at = (user, timezone.now()) if status != 'open' else (None, None)
    t.save()
    return t


@transaction.atomic
def close_period(p, user=None):
    tasks = checklist(p, user)
    open_ = [t.name for t in tasks if t.status in ('open', 'problem')]
    must(not open_, 'The checklist is not complete: ' + '; '.join(open_[:6]) + '.')
    p.status = 'closed'
    p.save(update_fields=['status'])
    return p


# ------------------------------------------------------------------ netting and write-off
def _settlement_journal():
    j = Journal.objects.filter(code='SET').first()
    if j is None:
        j = Journal.objects.create(code='SET', name='Settlements (netting, write-offs)', kind='general', account=None)
    return j


def partner_open(partner, sale, on=None):
    on = on or timezone.localdate()
    return r2(sum((x['outstanding'] for x in S.open_items(on, sale=sale, partner=partner.pk, include_pdc=False)), D0))


@transaction.atomic
def post_netting(n, user=None):
    must(n.status == 'draft', 'Only a draft is posted.')
    must(n.amount and n.amount > 0, 'Enter the amount.', 'amount')
    ar = partner_open(n.customer, True, n.date)
    ap = partner_open(n.supplier, False, n.date)
    must(n.amount <= ar + Decimal('0.005'), f'{n.customer} owes {ar:,.2f} – the netting cannot be more.', 'amount')
    must(n.amount <= ap + Decimal('0.005'), f'{n.supplier} is owed {ap:,.2f} – the netting cannot be more.', 'amount')
    clr = role_account('netting', '1995', 'Netting clearing (customer against supplier)', 'current_asset', 'مقاصة الذمم المدينة والدائنة')
    j = _settlement_journal()
    n.number = n.number or S.next_number('NET', on=getattr(n, 'date', None))
    rc = Payment.objects.create(kind='receipt', partner=n.customer, date=n.date, journal=j, method='netting', amount=n.amount, contra_account=clr,
                                reference=n.number, created_by=user)
    S.auto_allocate(rc)
    S.post_payment(rc, user)
    py = Payment.objects.create(kind='payment', partner=n.supplier, date=n.date, journal=j, method='netting', amount=n.amount, contra_account=clr,
                                reference=n.number, created_by=user)
    S.auto_allocate(py)
    S.post_payment(py, user)
    n.receipt, n.payment, n.status = rc, py, 'posted'
    n.save()
    return n


@transaction.atomic
def reverse_netting(n, user=None, on=None):
    must(n.status == 'posted', 'Only a posted netting is reversed.')
    for p in (n.receipt, n.payment):
        if p is not None and p.status == 'posted':
            S.reverse_payment(p, on or n.date, user)
    n.status = 'reversed'
    n.save(update_fields=['status'])
    return n


def writeoff_needs_approval(w):
    lim = S.settings().writeoff_above
    return lim is not None and r2(w.amount) > r2(lim)


def writeoff_account(w):
    if w.account_id:
        return w.account
    if w.doc.sale:
        return role_account('bad_debts', '6950', 'Bad debts written off', 'expense', 'ديون معدومة مشطوبة')
    return role_account('writeoff_income', '4950', 'Small supplier balances written back', 'other_income', 'أرصدة موردين صغيرة مشطوبة')


def writeoff_check(w):
    d = w.doc
    must(d.status in ('posted', 'part_paid'), f'{d} is not open.')
    must(d.kind in ('invoice', 'bill'), 'Write off the balance of an invoice or a bill.')
    must(w.amount and 0 < w.amount <= d.balance + Decimal('0.005'), f'{d}: at most {d.balance:,.2f} is open.', 'amount')
    must((w.reason or '').strip(), 'Give the reason.', 'reason')


def submit_writeoff(w, user=None):
    must(w.status in ('draft', 'rejected'), 'Only a draft is sent.')
    writeoff_check(w)
    w.requested_by = w.requested_by or user
    if writeoff_needs_approval(w):
        w.status = 'approval'
        w.save()
        return w
    return post_writeoff(w, user)


@transaction.atomic
def post_writeoff(w, user=None, approver=None):
    writeoff_check(w)
    if writeoff_needs_approval(w):
        must(approver is not None, f'Write-offs above {S.settings().writeoff_above:,.2f} need the finance manager\'s approval.')
        must(w.requested_by_id != approver.pk, 'The person who asked for the write-off cannot approve it.')
        w.approved_by = approver
    d = w.doc
    acc = writeoff_account(w)
    w.number = w.number or S.next_number('WO', on=getattr(w, 'date', None))
    p = Payment.objects.create(kind='receipt' if d.sale else 'payment', partner=d.partner, date=w.date, journal=_settlement_journal(), method='writeoff',
                               amount=w.amount, currency=d.currency, rate=d.rate, contra_account=acc, reference=w.number, notes=w.reason, created_by=user)
    from .models import Allocation
    Allocation.objects.create(payment=p, doc=d, amount=w.amount)
    S.post_payment(p, user)
    w.payment, w.status = p, 'posted'
    w.save()
    return w


def reject_writeoff(w, user, note=''):
    must(w.status == 'approval', 'This write-off is not waiting for approval.')
    w.status = 'rejected'
    w.save(update_fields=['status'])
    return w


# ------------------------------------------------------------------ statement of changes in equity
def changes_in_equity(date_from, date_to, branch=None):
    """per equity account: opening, profit for the period (into the 'profit not yet closed' column), contributions / drawings / dividends and
    other movements (by source), the year-end transfer of profit, closing. The closing total equals the equity of the balance sheet."""
    eq = list(GLAccount.objects.filter(type='equity', is_heading=False).order_by('code'))
    cols = [a for a in eq]
    kw = {'branch': branch} if branch is not None and branch != '' else {}   # v1.105.3 several branches (an empty list: none)
    before = date_from - timedelta(days=1)

    def bal(acc_ids, d_from, d_to, qs_filter=None):
        qs = S.lines(d_from, d_to, **kw).filter(account_id__in=acc_ids)
        if qs_filter is not None:
            qs = qs.filter(qs_filter)
        a = qs.aggregate(d=Sum('debit'), c=Sum('credit'))
        return r2((a['c'] or 0) - (a['d'] or 0))

    pl_ids = list(GLAccount.objects.filter(type__in=('income', 'expense')).values_list('pk', flat=True))
    rows = []
    opening = {a.pk: bal([a.pk], None, before) for a in cols}
    open_pl = bal(pl_ids, None, before)
    rows.append(('Opening balance', opening, open_pl))
    profit = bal(pl_ids, date_from, date_to, ~Q(entry__source='closing'))
    rows.append(('Profit for the period', {a.pk: D0 for a in cols}, profit))
    closing_tr = {a.pk: bal([a.pk], date_from, date_to, Q(entry__source='closing')) for a in cols}
    closing_pl = bal(pl_ids, date_from, date_to, Q(entry__source='closing'))
    other = {a.pk: r2(bal([a.pk], date_from, date_to) - closing_tr[a.pk]) for a in cols}
    rows.append(('Contributions, drawings, dividends and other movements', other, D0))
    rows.append(('Profit transferred to retained earnings (year end)', closing_tr, closing_pl))
    close = {a.pk: bal([a.pk], None, date_to) for a in cols}
    close_pl = bal(pl_ids, None, date_to)
    rows.append(('Closing balance', close, close_pl))
    return cols, rows
