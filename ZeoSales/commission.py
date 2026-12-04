"""v1.89.0 (#199) – salespeople and commission.

Who: a Salesperson – an employee (paid through payroll: the formula variable `sales_commission_amount`) or an external agent (a business
partner – paid by a supplier bill). The order's salesperson (`seller`) comes from the customer's default salesperson.

How much, per invoice line – the most specific active plan wins: the item, then its category, then the salesperson's, the team's, then a
plan for everyone:
    base      the line's net (sales) or its margin (net − cost) – plan.basis
    rate      plan.percent, or the slab of the salesperson's month sales so far ([[up to, %], …], the last "up to" empty = above)
    + plan.per_unit × quantity
    none      below the item's minimum price (plan.below_min_price) or below the plan's minimum margin %
Shares: the salesperson's `split_with` gets split_pct % (60 / 40); the team leader gets plan.leader_pct % of the base.
When: "invoiced" (earned at once) or "paid" (waiting until the invoice is paid; paid after plan.no_commission_after_days → none).
FIX: a return / credit note takes the commission back – a negative line in proportion to the credit note (it was not reduced before).
Targets per salesperson / team and month; the target bonus (plan.target_bonus_pct of the month's sales) is added on the statement.
Payout: the monthly statement (draft → approved) → payroll (employee, marked paid by the payslip) or a supplier bill (agent) → paid.
"""
from calendar import monthrange
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import Commission, CommissionPlan, CommissionStatement, CustomerSalesperson, Invoice, Salesperson, SalesTarget

D0 = Decimal(0)
CENT = Decimal('0.01')


def r2(x):
    """money rounded to the company currency's decimals (v1.106.13: 3 for KWD, OMR, BHD – it was always 2)"""
    from zeo.money import rmoney
    return rmoney(x)


class CommissionError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def must(ok, msg):
    if not ok:
        raise CommissionError(msg)


def month_of(d):
    return date(d.year, d.month, 1)


# ------------------------------------------------------------------ who
def seller_for_employee(emp_id):
    if not emp_id:
        return None
    sp = Salesperson.objects.filter(kind='employee', employee_id=emp_id).first()
    if sp is None:
        sp = Salesperson.objects.create(kind='employee', employee_id=emp_id)
    return sp


def default_seller(partner_id):
    cs = CustomerSalesperson.objects.filter(partner_id=partner_id).select_related('salesperson').first()
    return cs.salesperson if cs and cs.salesperson.is_active else None


def order_seller(o):
    """the order's salesperson: the one chosen, else the employee salesperson, else the customer's default"""
    if o.seller_id:
        return o.seller
    if o.salesperson_id:
        return seller_for_employee(o.salesperson_id)
    return default_seller(o.partner_id)


def visible_partner_ids(user):
    """salespeople who see only their own customers: the customers whose default salesperson they are (None = everybody)"""
    emp = getattr(user, 'employee', None) or getattr(user, 'emp_master', None)
    emp_id = getattr(emp, 'pk', None)
    if not emp_id:
        return None
    sp = Salesperson.objects.filter(kind='employee', employee_id=emp_id, own_only=True).first()
    if sp is None:
        return None
    return set(CustomerSalesperson.objects.filter(salesperson=sp).values_list('partner_id', flat=True)), sp


# ------------------------------------------------------------------ how much
def plan_for(sp, product, team):
    plans = list(CommissionPlan.objects.filter(is_active=True))
    cat_id = getattr(product, 'category_id', None)

    def pick(f):
        return next((p for p in plans if f(p)), None)
    got = (pick(lambda p: product is not None and p.product_id == getattr(product, 'pk', None))
           or pick(lambda p: cat_id and p.category_id == cat_id and not p.product_id)
           or pick(lambda p: sp is not None and p.salesperson_id == sp.pk and not p.product_id and not p.category_id)
           or pick(lambda p: team is not None and p.team_id == getattr(team, 'pk', None) and not (p.product_id or p.category_id or p.salesperson_id))
           or pick(lambda p: not (p.product_id or p.category_id or p.salesperson_id or p.team_id)))
    if got is None and team is not None and Decimal(getattr(team, 'commission', 0) or 0) > 0:
        # the team's default commission % (Sales teams) is its plan – a team made after 1.89.0 has no converted plan yet
        got, _ = CommissionPlan.objects.get_or_create(team=team, product=None, category=None, salesperson=None,
                                                      defaults={'name': f'{team} – {Decimal(team.commission):g} %'[:80], 'percent': team.commission})
    return got


def month_sales(sp, on, exclude_invoice=None):
    """the salesperson's net sales (commission base of sales lines) of the month before this invoice"""
    m0 = month_of(on)
    qs = Commission.objects.filter(seller=sp, kind__in=('sale', 'return'), date__gte=m0, date__lte=on)
    if exclude_invoice is not None:
        qs = qs.exclude(invoice=exclude_invoice)
    return qs.aggregate(s=Sum('base'))['s'] or D0


def slab_amount(plan, base, before):
    """the commission of `base` when `before` was sold this month already – each part at the rate of its slab"""
    slabs = plan.slabs or []
    if not slabs:
        return r2(base * Decimal(plan.percent) / 100)
    amt, start, left = D0, Decimal(before), Decimal(base)
    lo = D0
    for upto, pct in slabs:
        hi = Decimal(str(upto)) if upto not in (None, '') else None
        if hi is not None and start >= hi:
            lo = hi
            continue
        room = (hi - start) if hi is not None else left
        take = min(left, room)
        amt += take * Decimal(str(pct)) / 100
        left -= take
        start += take
        lo = hi or lo
        if left <= 0:
            break
    return r2(amt)


def _tiers(pl):
    """[[from %, rate], …] – also the other version's [{"from": .., "rate": ..}, …]"""
    out = []
    for t in pl.tiers or []:
        a, b = (t.get('from'), t.get('rate')) if isinstance(t, dict) else (tuple(t) + (None, None))[:2]
        if a not in (None, '') and b not in (None, ''):
            out.append((Decimal(str(a)), Decimal(str(b))))
    return sorted(out)


def num_(x):
    return f'{Decimal(x):,.2f}'


def split_of(o, sp):
    """v1.92.0 the share of this order: the order's own "shared with" (its %) – else the salesperson's own sharing"""
    if getattr(o, 'split_seller_id', None) and o.split_pct:
        return o.split_seller, Decimal(o.split_pct)
    if sp.split_with_id and sp.split_pct:
        return sp.split_with, Decimal(sp.split_pct)
    return None, D0


MAX_SHARES = 4   # v1.95.0 (#237) the salesperson and up to 4 more: 5 in all


def check_shares(o):
    """the order's shares: up to 4 other salespeople, each once, not the salesperson; together under 100 %"""
    from .services import must as _m
    rows = [x for x in (o.shares or []) if str(x.get('seller') or '').strip()]
    _m(len(rows) <= MAX_SHARES, f'Share an order with at most {MAX_SHARES} more salespeople (5 in all).', 'shares')
    ids, total = [], D0
    for x in rows:
        sid = int(str(x['seller']).strip())
        _m(sid not in ids, 'A salesperson is named twice in the shares.', 'shares')
        _m(not (o.seller_id and sid == o.seller_id), 'The salesperson of the order is not one of the shares – they keep the rest.', 'shares')
        try:
            p = Decimal(str(x.get('pct') or 0))
        except Exception:   # noqa: BLE001
            p = D0
        _m(D0 < p < 100, 'Each share is more than 0 and less than 100 %.', 'shares')
        _m(Salesperson.objects.filter(pk=sid).exists(), 'Choose the salesperson of each share.', 'shares')
        ids.append(sid)
        total += p
    _m(total < 100, f'The shares add up to {total:g} % – the salesperson must keep part of the order.', 'shares')
    o.shares = [{'seller': int(str(x['seller']).strip()), 'pct': float(Decimal(str(x['pct'])))} for x in rows]
    return o.shares


def shares_of(o, sp):
    """[(salesperson, %)] of the others on this order: the order's shares (up to 4), else the one "shared with", else the salesperson's own"""
    rows = [x for x in (getattr(o, 'shares', None) or []) if x.get('seller')]
    if rows:
        by = {s.pk: s for s in Salesperson.objects.filter(pk__in=[int(x['seller']) for x in rows])}
        return [(by[int(x['seller'])], Decimal(str(x['pct']))) for x in rows if int(x['seller']) in by]
    other, share = split_of(o, sp)
    return [(other, share)] if other is not None and share else []


@transaction.atomic
def commission_for(o, inv):
    """the commission lines of one invoice of the order"""
    from .services import settings as sales_settings
    sp = order_seller(o)
    if sp is None:
        return []
    if not o.seller_id:
        o.seller = sp
        o.save(update_fields=['seller'])
    st = sales_settings()
    # v1.89.0 (#192) an invoice not in ZEO Accounting: its payment is not seen here – earned when invoiced
    status = 'earned' if (st.commission_on == 'invoiced' or getattr(inv, 'made_in', 'ledger') != 'ledger') else 'waiting'
    team = o.team or sp.team
    rows = []
    picked = [(o.lines.filter(pk=int(x['line'])).select_related('product', 'product__category').first(), Decimal(str(x['qty']))) for x in (inv.lines or [])]
    picked = [(ln, q) for ln, q in picked if ln is not None and q]
    if not picked:   # an older invoice without its lines: the order's share as one line, at the team's / salesperson's plan
        base = r2(inv.total * o.net / o.total) if o.total else r2(inv.total)
        picked = [(None, base)]
    before = month_sales(sp, inv.date, exclude_invoice=inv)
    for ln, q in picked:
        if ln is None:
            plan = plan_for(sp, None, team)
            net, cost, qty, product = q, D0, Decimal(1), None
        else:
            product = ln.product
            plan = plan_for(sp, product, team)
            net = r2(q * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))
            cost = r2(q * Decimal(ln.unit_cost or 0))
            qty = q
        if plan is None:
            continue
        base = net - cost if plan.basis == 'margin' else net
        note = ''
        amount = D0
        if ln is not None and plan.below_min_price and product is not None and product.min_price and Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100) < product.min_price:
            note = 'Sold below the minimum price – no commission'
        elif plan.min_margin_pct is not None and net and (net - cost) * 100 / net < plan.min_margin_pct:
            note = f'Margin below {plan.min_margin_pct:g} % – no commission'
        else:
            amount = slab_amount(plan, base, before) + r2(Decimal(plan.per_unit or 0) * qty)
            disc = Decimal(getattr(ln, 'discount', 0) or 0)
            if plan.discount_above is not None and plan.discount_penalty and disc > plan.discount_above and amount > 0:   # v1.92.0
                less = r2(base * Decimal(plan.discount_penalty) * (disc - plan.discount_above) / 100)
                amount = max(D0, amount - less)
                note = f'Discount {disc:g} % – {num_(less)} less'
        before += net
        others = shares_of(o, sp)   # v1.95.0 (#237) up to 4 more salespeople
        parts = [(other, share, r2(amount * share / 100)) for other, share in others] if amount else []
        mine = amount - sum((p for _, _, p in parts), D0)
        rows.append(Commission.objects.create(seller=sp, salesperson_id=sp.employee_id, order=o, invoice=inv, date=inv.date, base=net, percent=plan.percent,
                                              amount=mine, plan=plan, kind='sale', note=(note or (getattr(ln, 'description', '') or ''))[:200], status=status))
        for other, share, part in parts:
            if part:
                rows.append(Commission.objects.create(seller=other, salesperson_id=other.employee_id, order=o, invoice=inv, date=inv.date, base=D0, percent=share,
                                                      amount=part, plan=plan, kind='split', note=f'{share:g} % of {sp}'[:200], status=status))
        if plan.leader_pct and team is not None and team.leader_id and not note.startswith(('Sold below', 'Margin below')):
            leader = seller_for_employee(team.leader_id)
            if leader is not None and leader.pk != sp.pk:
                rows.append(Commission.objects.create(seller=leader, salesperson_id=leader.employee_id, order=o, invoice=inv, date=inv.date, base=D0,
                                                      percent=plan.leader_pct, amount=r2(base * Decimal(plan.leader_pct) / 100), plan=plan, kind='leader',
                                                      note=f'Team leader share – {sp}'[:200], status=status))
    return rows


@transaction.atomic
def take_back(o, credit_inv, credit_total):
    """FIX: a return / credit note takes back the commission of the invoices it reverses, in proportion (credit / invoiced)"""
    invoiced = Invoice.objects.filter(order=o, kind='invoice').aggregate(s=Sum('total'))['s'] or D0
    if not invoiced or not credit_total:
        return []
    ratio = min(Decimal(credit_total) / invoiced, Decimal(1))
    rows = []
    by = {}
    for c in Commission.objects.filter(order=o, kind__in=('sale', 'split', 'leader')).exclude(status='void'):
        k = (c.seller_id, c.salesperson_id, c.plan_id)
        b = by.setdefault(k, [D0, D0, False])
        b[0] += c.amount
        b[1] += c.base
        b[2] = b[2] or c.status != 'waiting'
    for (seller_id, emp_id, plan_id), (amt, base, earned) in by.items():
        back = r2(amt * ratio)
        if not back:
            continue
        # taken back from commission still waiting for the payment: waits too and follows the sale (earned, or none when paid late)
        rows.append(Commission.objects.create(seller_id=seller_id, salesperson_id=emp_id, order=o, invoice=credit_inv, date=credit_inv.date,
                                              base=-r2(base * ratio), percent=D0, amount=-back, plan_id=plan_id, kind='return',
                                              note=f'Credit note {credit_inv.doc_number} – commission taken back', status='earned' if earned else 'waiting'))
    return rows


def update_commissions():
    """'paid' commissions are earned once the invoice is paid in Accounting – or none when it was paid after the plan's days"""
    from .services import call, ledger_on
    n = 0
    for c in Commission.objects.filter(status='waiting').exclude(kind='return').select_related('invoice', 'plan'):
        s = call('ZeoLedger', 'doc_status', doc_id=c.invoice.doc_id) if c.invoice_id and c.invoice.made_in == 'ledger' and ledger_on() else None
        if s and s['status'] == 'paid':
            late = False
            if c.plan_id and c.plan.no_commission_after_days and s.get('paid_on'):
                paid_on = s['paid_on'] if isinstance(s['paid_on'], date) else date.fromisoformat(str(s['paid_on'])[:10])
                late = (paid_on - c.date).days > c.plan.no_commission_after_days
            c.status = 'void' if late else 'earned'
            if late:
                c.note = (f'Paid after {c.plan.no_commission_after_days} days – no commission; ' + c.note)[:200]
            c.save(update_fields=['status', 'note'])
            n += 1
    for c in Commission.objects.filter(status='waiting', kind='return'):   # a take-back follows the sale lines of the same salesperson
        src = set(Commission.objects.filter(order_id=c.order_id, seller_id=c.seller_id, kind__in=('sale', 'split', 'leader')).values_list('status', flat=True))
        if src and src <= {'void'}:
            c.status = 'void'
        elif src - {'void', 'waiting'}:
            c.status = 'earned'
        else:
            continue
        c.save(update_fields=['status'])
        n += 1
    return n


# ------------------------------------------------------------------ targets and statements
def target_of(sp, m):
    t = SalesTarget.objects.filter(salesperson=sp, month=m).first()
    return t.amount if t else D0


def achievement(m, team=None):
    """[{salesperson, target, sales, pct}] of a month"""
    out = []
    last = date(m.year, m.month, monthrange(m.year, m.month)[1])
    for sp in Salesperson.objects.filter(is_active=True).select_related('team'):
        if team is not None and sp.team_id != team.pk:
            continue
        sales = Commission.objects.filter(seller=sp, kind__in=('sale', 'return'), date__gte=m, date__lte=last).aggregate(s=Sum('base'))['s'] or D0
        tg = target_of(sp, m)
        if not sales and not tg:
            continue
        out.append({'salesperson': str(sp), 'id': sp.pk, 'team': str(sp.team or ''), 'target': tg, 'sales': sales,
                    'pct': float(round(sales * 100 / tg, 1)) if tg else None})
    return out


@transaction.atomic
def make_statements(m, user=None, only=None):
    """the draft statement of each salesperson for the month: every earned line not on a statement yet (+ the target bonus);
    only = the salespeople picked on the list (else all)"""
    m = month_of(m)
    last = date(m.year, m.month, monthrange(m.year, m.month)[1])
    made = []
    qs = Salesperson.objects.filter(commissions__status='earned', commissions__statement=None, commissions__date__lte=last)
    if only:
        qs = qs.filter(pk__in=[getattr(x, 'pk', x) for x in only])
    for sp in list(qs.distinct()) + [x for x in _clawback_sellers(last) if not only or x.pk in {getattr(y, 'pk', y) for y in only}]:
        if any(x.salesperson_id == sp.pk for x in made):
            continue
        clawback(sp, last)
        st = CommissionStatement.objects.filter(salesperson=sp, month=m, status='draft').first() or CommissionStatement.objects.create(salesperson=sp, month=m)
        Commission.objects.filter(seller=sp, status='earned', statement=None, date__lte=last).update(statement=st)
        recalc(st)
        made.append(st)
    return made


def recalc(st):
    m = st.month
    last = date(m.year, m.month, monthrange(m.year, m.month)[1])
    sales = Commission.objects.filter(seller=st.salesperson, kind__in=('sale', 'return'), date__gte=m, date__lte=last).aggregate(s=Sum('base'))['s'] or D0
    tg = target_of(st.salesperson, m)
    bonus = tier = acc = D0
    pl = plan_for(st.salesperson, None, st.salesperson.team)
    if tg and sales >= tg and pl is not None and pl.target_bonus_pct:
        bonus = r2(sales * Decimal(pl.target_bonus_pct) / 100)
    if pl is not None and tg and sales > 0:   # v1.92.0 the rate of the tier reached on the whole month, the accelerator above the target
        reached = sales * 100 / tg
        rate = None
        for frm, pct in _tiers(pl):
            if reached >= frm:
                rate = pct
        if rate is not None and rate > Decimal(pl.percent or 0):
            tier = r2(sales * (rate - Decimal(pl.percent or 0)) / 100)
        if pl.accelerator and sales > tg:
            acc = r2((sales - tg) * Decimal(pl.accelerator) / 100)
    total = r2((st.lines.aggregate(s=Sum('amount'))['s'] or D0) + bonus + tier + acc)
    capped = D0
    if pl is not None and pl.cap is not None and total > pl.cap:
        capped, total = r2(total - pl.cap), r2(pl.cap)
    st.sales, st.target, st.bonus, st.tier_extra, st.accelerator, st.capped = sales, tg, bonus, tier, acc, capped
    st.total = total
    if not st.number:
        st.number = f'COM-{m:%Y%m}-{st.salesperson_id}'
    st.save()
    return st


@transaction.atomic
def approve(st, user=None):
    must(st.status == 'draft', 'Only a draft statement is approved.')
    recalc(st)
    st.status, st.approved_by, st.approved_at = 'approved', user, timezone.now()
    st.save()
    st.lines.update(status='approved')
    accrue(st, user)   # v1.92.0
    sp = st.salesperson
    if sp.kind == 'agent':   # an agent: a supplier bill in Accounting
        from .services import call, ledger_on
        must(sp.partner_id, f'{sp} has no business partner – link the agent first.')
        if ledger_on() and st.total > 0:
            last = date(st.month.year, st.month.month, monthrange(st.month.year, st.month.month)[1])   # not before the end of the month it is for
            res = call('ZeoLedger', 'make_doc', kind='bill', partner_id=sp.partner_id, date=max(timezone.localdate(), last), reference=st.number, supplier_ref=st.number,
                       source='sales', source_ref=st.number, user=user,
                       lines=[{'description': f'Sales commission {st.month:%m/%Y}', 'qty': 1, 'price': st.total, 'tax_code': 'SR', 'account_code': '6300'}])
            st.bill_doc_id, st.bill_number = res['id'], res['number']
            st.save(update_fields=['bill_doc_id', 'bill_number'])
    return st


@transaction.atomic
def mark_paid(st, on=None, run_id=None):
    st.status, st.paid_on = 'paid', on or timezone.localdate()
    if run_id:
        st.payroll_run_id = run_id
    st.save()
    st.lines.update(status='paid')
    return st


# ------------------------------------------------------------------ payroll (employees)
def payroll_statements(employee_id, end_date=None):
    qs = CommissionStatement.objects.filter(salesperson__kind='employee', salesperson__employee_id=employee_id, status='approved', payroll_run_id__isnull=True)
    if end_date:
        qs = qs.filter(month__lte=end_date)
    return qs


def sales_commission_amount(employee, start_date=None, end_date=None):
    """payroll formula variable: the approved commission statements of the employee not paid yet"""
    emp_id = getattr(employee, 'pk', employee)
    return r2(payroll_statements(emp_id, end_date).aggregate(s=Sum('total'))['s'] or D0)


def mark_paid_by_payslip(payslip):
    run = payslip.payroll_run
    end = date(run.year, run.month, monthrange(run.year, run.month)[1]) if run else None
    n = 0
    for st in payroll_statements(payslip.employee_id, end):
        mark_paid(st, getattr(run, 'payment_date', None), run_id=payslip.payroll_run_id)
        n += 1
    return n


def give_back_payslip(payslip):
    """a payslip deleted / rejected: its statements are payable again with the next payroll"""
    if not payslip.payroll_run_id:
        return 0
    n = 0
    for st in CommissionStatement.objects.filter(salesperson__employee_id=payslip.employee_id, payroll_run_id=payslip.payroll_run_id, status='paid'):
        st.status, st.paid_on, st.payroll_run_id = 'approved', None, None
        st.save()
        st.lines.update(status='approved')
        n += 1
    return n


# ------------------------------------------------------------------ v1.92.0 clawback and accrual (the other team's 1.83.3.4 rules, in #199)
def _invoice_open(inv):
    """what is still owed on the invoice: ZEO Accounting's balance, or a ZEO tax invoice less what was recorded as paid; None when not known"""
    from .models import TaxInvoice
    if inv is None or not inv.doc_id:
        return None
    if getattr(inv, 'made_in', 'ledger') == 'export':
        ti = TaxInvoice.objects.filter(pk=inv.doc_id).first()
        return (ti.total - ti.paid) if ti else None
    if getattr(inv, 'made_in', 'ledger') != 'ledger':
        return None
    from .services import call
    try:
        r = call('ZeoLedger', 'doc_status', doc_id=inv.doc_id) or {}
    except Exception:   # noqa: BLE001
        return None
    b = r.get('balance')
    return Decimal(str(b)) if b is not None else None


def _claw_candidates(sp, last):
    """this salesperson's earned / approved / paid commission lines on invoices older than the plan's days that are still not paid"""
    from datetime import timedelta
    out = []
    qs = Commission.objects.filter(seller=sp, kind__in=('sale', 'split', 'leader'), status__in=('earned', 'approved', 'paid'), invoice__isnull=False,
                                   plan__clawback_days__isnull=False).select_related('invoice', 'plan')
    done = set(Commission.objects.filter(seller=sp, kind='clawback').values_list('invoice_id', 'note'))
    for c in qs:
        if c.invoice.date + timedelta(days=c.plan.clawback_days) >= last:
            continue
        key = (c.invoice_id, f'Taken back – line #{c.pk}')
        if key in done:
            continue
        left = _invoice_open(c.invoice)
        if left is not None and left > 0:
            out.append(c)
    return out


def _clawback_sellers(last):
    sps = Salesperson.objects.filter(commissions__plan__clawback_days__isnull=False).distinct()
    return [sp for sp in sps if _claw_candidates(sp, last)]


def clawback(sp, last):
    """a line taking back the commission of each invoice not paid within the plan's days (once; it comes back when the invoice is paid later
    only by a manual line – as in payroll)"""
    rows = []
    for c in _claw_candidates(sp, last):
        rows.append(Commission.objects.create(seller=sp, salesperson_id=sp.employee_id, order_id=c.order_id, invoice_id=c.invoice_id, date=last, base=D0,
                                              percent=c.percent, amount=-c.amount, plan=c.plan, kind='clawback', status='earned',
                                              note=f'Taken back – line #{c.pk}'))
    return rows


def accrue(st, user=None):
    """an approved statement of an employee: Dr commission expense / Cr commissions payable in ZEO Accounting, when Sales set-up › Accrue is on"""
    from .services import call, ledger_on, settings as sales_settings
    ss = sales_settings()
    if not getattr(ss, 'accrue_commissions', False) or st.salesperson.kind != 'employee' or not st.total or not ledger_on():
        return None
    last = date(st.month.year, st.month.month, monthrange(st.month.year, st.month.month)[1])
    t = r2(st.total)
    ex, pa = ss.commission_expense_account or '6300', ss.commission_payable_account or '2190'
    txt = f'Sales commission {st.month:%m/%Y} – {st.salesperson}'[:200]
    ls = [{'account_code': ex, 'debit': t if t > 0 else 0, 'credit': -t if t < 0 else 0, 'description': txt},
          {'account_code': pa, 'debit': -t if t < 0 else 0, 'credit': t if t > 0 else 0, 'description': txt}]
    res = call('ZeoLedger', 'journal', date=last, lines=ls, narration=txt, reference=st.number, source_ref=st.number, user=user) or {}
    st.accrual_entry = str(res.get('number') or res.get('id') or '')[:30]
    st.save(update_fields=['accrual_entry'])
    return res
