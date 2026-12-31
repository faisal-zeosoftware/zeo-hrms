"""v1.106.5 – Property: the gap review of 30 Nov 2026 (ZEO Books 1.106.4 tested as a UAE property manager's year).

Faults
* F1 a running lease taken over at go-live: "Taken over" with "paid up to" and the deposit already held – the instalments up to that day and
  the deposit are paid by an opening receipt, nothing of it goes to Accounting, rent is earned only after that day, no commission and no
  move-in inspection.
* F2 the owner statement collects only what is the owner's money (rent, service and utility charges of the units managed for the owner) –
  fees billed to a tenant are the company's income (they were paid out to the owner, with their VAT, and the management fee taken on them).
* F3 "Terminate early" ends the lease properly: the unit stays under notice until the end date, the move-out is planned, the cheques of
  the cancelled instalments are returned, the bills after the end are voided (and reversed in Accounting), an optional penalty is billed.
* F4 a cancelled facility booking voids its fee (or credits it when it was paid).
* F5, F6 reports: the deposit register never shows a negative amount held; aged receivables name the owner of an owner's bill.
* F7 a residential sale needs the building's completion date (or the VAT chosen on the sale) – it was zero rated when the date was empty.
* F8 a credit note carries the VAT of the bill it credits (it was all net: the VAT was never reversed).

Gaps
* G1 UAE rules by emirate (Setup › UAE rules by emirate): rent increase rule, notices, transfer fee – the building's emirate decides.
* G2 anti-money laundering on sales (Settings › Property › AML checks, off by default): KYC and sanctions screening before a sale is
  signed, cash or virtual-asset payments from the threshold (AED 55,000) and PEP / sanctions matches in an AML register for the FIU report.
* G3 a trust bank account for the owners' money: the managed units' collections and the owner payouts go through it.
* G4 online payments confirm themselves (a signed callback from the company's payment provider posts the receipt); direct debit mandates.
* G6 holiday homes: calendar link (iCal) per unit and import of a channel calendar, guests' registration, bedrooms on the Tourism Dirham.
* G7 the rental index kept in ZEO (Setup › Rental index): taken at renewal when the lease has no index rent.
* posting faults are shown on the record and sent to the accountants once (they went only to the server log).
"""
import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.db.models import Q, Sum
from django.http import Http404, HttpResponse

from zeo.appkit.engine import Act, AppError, In, Reg, add_months, call, d, linked, today

from . import app as A
from . import complete as C
from . import uae as U
from .app import ALL_STAFF, DEALS, FIN, LEASING, MGR, PAGE, SALES, VIEW, ZERO, app, cur, money, set_unit, when
from .models import (EMIRATES, Allocation, AmlCase, Bill, Booking, CalendarBlock, ChargeType, Cheque, Commission, EmirateRule, FacilityBooking, Lease,
                     Mandate, MoveOut, Receipt, RentIndex, RentRecognition, SaleContract, Unit)

log = logging.getLogger(__name__)
R = app.reg
regs = app.regs
EMIRATE_NAMES = dict(EMIRATES)


class Form(In):
    """the form of an action called from code (the fields as a dict)"""
    def __init__(self, data=None):
        self.d = dict(data or {})
        self.files = {}


def act_of(kind, name):
    return next(a for a in regs[kind].actions if a.name == name)


def ensure_charge(code, name, kind='fee', vat=0):
    ch = ChargeType.objects.filter(code=code).first()
    if ch is None:
        ch = ChargeType.objects.create(code=code, name=name, kind=kind, vat_percent=vat, review_status='reviewed')
    return ch


# ================================================================== F1 a running lease taken over at go-live
regs['lease'].form = tuple(regs['lease'].form) + ('taken_over', 'paid_up_to', 'deposit_held')
regs['lease'].info = tuple(regs['lease'].info or ()) + ('penalty',)
_lease_check2 = regs['lease'].check


def lease_check4(o, request, old):
    if o.taken_over:
        if not o.paid_up_to:
            raise AppError('A lease taken over needs the date the rent is paid up to (paid to the earlier system). Leave it on the day before the start when nothing was paid.', 'paid_up_to')
        if o.start and o.paid_up_to < o.start - timedelta(days=1):
            raise AppError(f'"Paid up to" is before the lease starts ({d(o.start)}).', 'paid_up_to')
        if o.end and o.paid_up_to > o.end:
            raise AppError(f'"Paid up to" is after the lease ends ({d(o.end)}).', 'paid_up_to')
        if o.deposit_held and o.deposit_held not in (ZERO, o.deposit):
            raise AppError(f'The deposit already held is the whole deposit ({cur()} {o.deposit}) or nothing: enter the part still to collect as the deposit of the lease.', 'deposit_held')
    else:
        o.paid_up_to, o.deposit_held = None, None
    return _lease_check2(o, request, old) if _lease_check2 else None


regs['lease'].check = lease_check4


def apply_takeover(o, user=None):
    """the instalments up to "paid up to" and the deposit already held: paid by one opening receipt that never goes to Accounting"""
    take = []
    for b in o.bills.exclude(status='void').filter(is_credit=False).select_related('charge').order_by('due_date', 'id'):
        if b.charge.kind == 'rent' and (b.period_to or b.due_date) and (b.period_to or b.due_date) <= o.paid_up_to:
            take.append(b)
        elif b.charge.kind == 'deposit' and o.deposit_held and o.deposit_held >= b.total:
            take.append(b)
    if not take:
        return None
    amt = money(sum((b.total for b in take), ZERO))
    r = Receipt.objects.create(number=app.next_number('receipt', 'PRC'), party=o.party, received_on=today(), amount=amt, method='opening',
                               reference=f'Paid before go-live – lease {o.number}', note=f'Taken over: rent paid up to {d(o.paid_up_to)}'
                               + (f', deposit {cur()} {o.deposit_held} held' if o.deposit_held else ''), status='draft')
    for b in take:
        Allocation.objects.create(receipt=r, bill=b, amount=b.total)
    r.allocated, r.status = amt, 'posted'
    r.save(update_fields=['allocated', 'status'])
    for b in take:
        b.source = 'opening'
        b.save(update_fields=['source'])
        A.refresh_bill(b)
    app.event('receipt', r.pk, f'Opening receipt of lease {o.number} (taken over) – not posted to Accounting', user)
    app.event('lease', o.pk, f'Taken over: {len(take)} billing record(s) paid before go-live ({cur()} {amt}) – {r.number}', user)
    return r


def _undo_new_lease_work(o, user):
    """no commission and no move-in inspection for a lease that was running before ZEO"""
    n = Commission.objects.filter(lease=o, status='pending').delete()[0]
    if n:
        app.event('lease', o.pk, f'Taken over: {n} commission(s) not raised', user)
    if o.mnt_inspection_id and linked(app, 'ZeoMaintenance'):
        try:
            from ZeoMaintenance.models import Inspection
            Inspection.objects.filter(pk=o.mnt_inspection_id, status='planned').update(status='cancelled')
            app.event('lease', o.pk, 'Taken over: the move-in inspection is not needed (cancelled in Maintenance)', user)
        except Exception:   # noqa: BLE001
            log.exception('cancel move-in inspection')


_activate = act_of('lease', 'activate').run


def a_lease_activate5(o, request, f):
    out = _activate(o, request, f)
    o.refresh_from_db()
    if o.taken_over and o.status == 'active':
        _undo_new_lease_work(o, request.user)
        r = apply_takeover(o, request.user)
        if r is not None:
            msg = (out or {}).get('message', '') if isinstance(out, dict) else ''
            return {'message': (msg + ' ' if msg else '') + f'Taken over: {cur()} {r.amount} paid before go-live ({r.number}, not posted to Accounting).'}
    return out


act_of('lease', 'activate').run = a_lease_activate5


def is_opening(source, pk):
    s = str(pk)
    if not s.isdigit():
        return False
    if source == 'prop_bill':
        return Bill.objects.filter(pk=int(s), source='opening').exists()
    if source == 'prop_receipt':
        return Receipt.objects.filter(pk=int(s), method='opening').exists()
    return False


def run_recognition5(on=None):
    """as 1.105.2, but a lease taken over earns only the rent billed in ZEO, from the day after "paid up to" (the earlier months are in the earlier books)"""
    on = on or today()
    made = 0
    for lease in Lease.objects.filter(status__in=('active', 'notice', 'ended', 'renewed', 'terminated', 'amended')).select_related('unit'):
        if not U.recognises(lease):
            continue
        start = lease.start
        end = min(lease.end, lease.move_out_on) if lease.move_out_on else lease.end
        if lease.status == 'amended':
            nxt = Lease.objects.filter(previous=lease, change='amendment').order_by('start').first()
            if nxt:
                end = min(end, nxt.start - timedelta(days=1))
        qs = lease.bills.filter(charge__kind='rent').exclude(status__in=('void', 'draft'))
        if lease.taken_over and lease.paid_up_to:
            start = max(start, lease.paid_up_to + timedelta(days=1))
            qs = qs.exclude(source='opening')
        if not end or end < start:
            continue
        inv = qs.filter(is_credit=False).aggregate(s=Sum('amount'))['s'] or ZERO
        crd = qs.filter(is_credit=True).aggregate(s=Sum('amount'))['s'] or ZERO
        total = money(inv - crd)
        days = (end - start).days + 1
        m = date(start.year, start.month, 1)
        done = {r.month: r for r in lease.recognitions.all()}
        import calendar
        while m <= end:
            m_end = date(m.year, m.month, calendar.monthrange(m.year, m.month)[1])
            if min(m_end, end) > on:
                break
            if m not in done:
                d0, d1 = max(start, m), min(end, m_end)
                n = (d1 - d0).days + 1
                earned = sum((r.amount for r in done.values()), ZERO)
                amt = money(total - earned) if d1 == end else money(total * n / days)
                if amt:
                    done[m] = RentRecognition.objects.create(lease=lease, month=m, days=n, amount=amt)
                    made += 1
            m = add_months(m, 1)
    return made


U.run_recognition = run_recognition5


# ------------------------------------------------------------------ posting: opening documents are never posted; a refusal is shown, not only logged
_post_one = U._post_one
REC_KIND = {'prop_bill': 'bill', 'prop_receipt': 'receipt', 'prop_payout': 'statement', 'prop_commission': 'commission', 'prop_vendor': 'purchase_order'}


def _post_error(source, pk, msg):
    s = app.settings()
    la = dict(s.ledger_accounts or {})
    errs = dict(la.get('errors') or {})
    key = f'{source}:{pk}'
    if msg is None:
        if key in errs:
            errs.pop(key)
            la['errors'] = errs
            s.ledger_accounts = la
            s.save(update_fields=['ledger_accounts'])
        return
    if errs.get(key) == msg:
        return
    errs[key] = msg[:300]
    if len(errs) > 300:
        errs = dict(list(errs.items())[-300:])
    la['errors'] = errs
    s.ledger_accounts = la
    s.save(update_fields=['ledger_accounts'])
    kind, rid = REC_KIND.get(source), str(pk)
    if str(pk)[:1] in ('S', 'R'):   # rent earned (S<lease>-<month>) or a refund (R<id>)
        kind = 'lease' if str(pk)[0] == 'S' else 'refund'
        rid = re.sub(r'\D.*$', '', str(pk)[1:]) or '0'
    if kind and rid.isdigit():
        app.event(kind, int(rid), f'Not posted to Accounting: {msg}', None)
        app.tell(app.users_with_role('prop_finance') or app.users_with_role('prop_manager'), f'Not posted to Accounting: {kind} {pk}', msg[:300],
                 kind, int(rid), str(pk), PAGE + f'r/{kind}/{rid}', summary=f'Fix the posting of {kind} {pk}')


def _post_one5(source, pk, user=None):
    if is_opening(source, pk):
        return False
    from ZeoAccounting.services import Refused, build_property
    from ZeoLedger import services as LS
    try:
        with transaction.atomic():
            b = build_property(source, pk, user)
            if b.status != 'ready':
                _post_error(source, pk, '; '.join(str(x) for x in (getattr(b, 'problems', None) or getattr(b, 'errors', None) or ['the entry is not ready'])))
                return False
            LS.import_outbox(b, user)
        _post_error(source, pk, None)
        return True
    except (Refused, LS.LedgerError) as e:
        msg = str(getattr(e, 'message', e))
        log.info('Property %s %s not posted: %s', source, pk, msg)
        _post_error(source, pk, msg)
    except Exception as e:   # noqa: BLE001 – never block the Property work
        log.exception('Property %s %s not posted', source, pk)
        _post_error(source, pk, f'{type(e).__name__}: {e}')
    return False


U._post_one = _post_one5
_items = app.hooks.get('accounting_items')


def h_accounting_items5(kind, since=None):
    out = _items(kind, since)
    if kind == 'bills':
        opening = set(Bill.objects.filter(source='opening', pk__in=[x['id'] for x in out]).values_list('pk', flat=True))
        out = [x for x in out if x['id'] not in opening]
    elif kind == 'receipts':
        out = [x for x in out if x.get('method') != 'opening']
        trust = trust_code()
        if trust:
            for x in out:
                amt = ZERO
                for a in Allocation.objects.filter(receipt_id=x['id']).select_related('bill__charge', 'bill__unit'):
                    b = a.bill
                    if b.party_id and b.unit_id and b.charge.kind in ('rent', 'service', 'utility') and U.managed(b.unit, b.period_from or b.due_date):
                        amt += a.amount
                if amt and x.get('method') in ('cheque', 'transfer', 'direct_debit', 'online', 'card'):
                    x['trust_account'], x['trust_amount'] = trust, float(amt)
    elif kind == 'payouts':
        trust = trust_code()
        if trust:
            for x in out:
                x['bank_account'] = trust
    return out


app.hooks['accounting_items'] = h_accounting_items5


def trust_code(s=None):
    s = s or app.settings()
    if not s.ledger_trust_journal:
        return ''
    try:
        from ZeoLedger.models import Journal
        j = Journal.objects.filter(pk=s.ledger_trust_journal).select_related('account').first()
        return j.account.code if j and j.account_id else ''
    except Exception:   # noqa: BLE001
        return ''


# ================================================================== F2 the owner statement: only the owner's money
def build_statement_base5(o):
    own = Unit.objects.filter(owner=o.owner)
    if o.building_id:
        own = own.filter(building=o.building)
    shares = {u.pk: Decimal(1) for u in own}
    for u in Unit.objects.exclude(owner=o.owner).exclude(co_owners=[]):
        for x in (u.co_owners or []):
            if str(x.get('owner')) == str(o.owner_id) and x.get('percent') and (not o.building_id or u.building_id == o.building_id):
                shares[u.pk] = Decimal(str(x['percent'])) / 100
    for u in own:
        others = sum(Decimal(str(x.get('percent') or 0)) for x in (u.co_owners or []) if str(x.get('owner')) != str(o.owner_id))
        if others:
            shares[u.pk] = max(ZERO, (100 - others) / 100)
    ag = o.owner.agreements.filter(status='active').order_by('-start').first()
    fee_pct = ag.fee_percent if ag else ZERO
    lines, collected = [], ZERO
    # v1.106.5 F2: rent, service and utility charges only – a fee billed to the tenant (admin, agency, late, bounce …) is the company's income,
    # and nothing paid before go-live (the opening receipt of a lease taken over)
    allocs = Allocation.objects.filter(receipt__status='posted', receipt__received_on__range=(o.period_from, o.period_to), bill__unit_id__in=list(shares),
                                       bill__charge__kind__in=('rent', 'service', 'utility'), bill__party__isnull=False, bill__is_credit=False) \
        .exclude(receipt__method__in=('credit', 'opening')).select_related('bill__unit__building', 'bill__charge', 'receipt')
    for a in allocs:
        amt = money(a.amount * shares[a.bill.unit_id])
        collected += amt
        lines.append({'date': d(a.receipt.received_on), 'unit': a.bill.unit.label, 'text': f'{a.bill.description or a.bill.charge.name} ({a.receipt.number})'
                      + (f' · share {shares[a.bill.unit_id] * 100:.0f}%' if shares[a.bill.unit_id] != 1 else ''), 'amount': float(amt)})
    fees = money(collected * fee_pct / 100)
    if fees:
        lines.append({'date': d(o.period_to), 'unit': '', 'text': f'Management fee {fee_pct}%', 'amount': -float(fees)})
    exp, other = ZERO, ZERO
    bills = Bill.objects.filter(owner=o.owner, due_date__range=(o.period_from, o.period_to), is_credit=False).exclude(status='void').select_related('charge', 'unit')
    if o.building_id:
        bills = bills.filter(Q(unit__building=o.building) | Q(unit__isnull=True))
    for b in bills:
        if b.charge.kind == 'fee':
            other += b.total
        else:
            exp += b.total
        lines.append({'date': d(b.due_date), 'unit': b.unit.label if b.unit_id else '', 'text': f'{b.description or b.charge.name} ({b.number})', 'amount': -float(b.total)})
    contrib = ZERO
    for r in Receipt.objects.filter(owner=o.owner, party__isnull=True, status='posted', received_on__range=(o.period_from, o.period_to)).exclude(method__in=('credit', 'opening')):
        contrib += r.amount
        lines.append({'date': d(r.received_on), 'unit': '', 'text': f'Owner contribution ({r.number}) {r.reference}', 'amount': float(r.amount)})
    o.collected, o.fees, o.expenses, o.other_fees, o.contributions = money(collected), fees, money(exp), money(other), money(contrib)
    o.net = o.collected + o.contributions - o.fees - o.expenses - o.other_fees
    o.lines = sorted(lines, key=lambda x: x['date'] or '')


U._build_statement = build_statement_base5


def build_statement5(o):
    build_statement_base5(o)
    ag = o.owner.agreements.filter(status='active').order_by('-start').first()
    # 1.105.2 B2: only the units the agreement covers are collected for the owner
    units = Unit.objects.filter(owner=o.owner)
    if o.building_id:
        units = units.filter(building=o.building)
    out_units = [u for u in units if not U.managed(u, o.period_to)]
    if out_units:
        labels = {u.label for u in out_units}
        gone = Allocation.objects.filter(receipt__status='posted', receipt__received_on__range=(o.period_from, o.period_to), bill__unit__in=out_units,
                                         bill__charge__kind__in=('rent', 'service', 'utility'), bill__party__isnull=False, bill__is_credit=False) \
            .exclude(receipt__method__in=('credit', 'opening')).aggregate(s=Sum('amount'))['s'] or ZERO
        if gone:
            pct = ag.fee_percent if ag else ZERO
            o.collected = max(ZERO, money(o.collected - gone))
            o.fees = money(o.collected * pct / 100)
            o.lines = [x for x in (o.lines or []) if not (x.get('unit') in labels and x.get('amount', 0) > 0)]
            o.lines = [dict(x, amount=-float(o.fees)) if str(x.get('text', '')).startswith('Management fee') else x for x in o.lines]
    fv = money(o.fees * U.std_rate() / 100) if (ag is not None and ag.fee_vat and o.fees) else ZERO
    o.fee_vat = fv
    if fv:
        o.lines = list(o.lines or []) + [{'date': d(o.period_to), 'unit': '', 'text': f'VAT {float(U.std_rate()):g}% on the management fee', 'amount': -float(fv)}]
    o.net = o.collected + o.contributions - o.fees - fv - o.expenses - o.other_fees


U.build_statement3 = build_statement5
C.build_statement2 = A.build_statement = build_statement5


# ================================================================== F3 early termination
def a_lease_terminate5(o, request, f):
    s = app.settings()
    end = f.dt('move_out_on', True, 'Ends on')
    if o.start and end < o.start:
        raise AppError(f'The lease starts on {d(o.start)}.', 'move_out_on')
    if o.end and end > o.end:
        raise AppError(f'The lease ends on {d(o.end)} anyway – give notice instead.', 'move_out_on')
    months = f.n('penalty_months', None)
    months = Decimal(str(months)) if months is not None else (s.termination_penalty_months or ZERO)
    if not o.moveouts.exclude(status='cancelled').exists():   # the move-out with its inspection (Maintenance) as "Plan move-out" makes it
        o.move_out_on = end
        o.save(update_fields=['move_out_on'])
        act_of('lease', 'moveout').run(o, request, Form({'move_out_on': end.isoformat(), 'inspection_on': (f.dt('inspection_on') or end).isoformat()}))
    else:
        o.moveouts.exclude(status__in=('cancelled', 'settled')).update(move_out_on=end)
    o.refresh_from_db()
    o.status, o.move_out_on, o.renewal_status = 'terminated', end, 'leaving'
    o.notes = (o.notes + '\n' if o.notes else '') + f'Terminated early on {d(end)}: {f.s("reason")}'
    voided = 0
    for b in o.bills.filter(status__in=('issued', 'draft'), paid=0, period_from__gt=end):
        b.status = 'void'
        b.save(update_fields=['status'])
        voided += 1
        try:
            U.reverse_posted('prop_bill', b.pk, request.user)
        except Exception:   # noqa: BLE001
            log.exception('reverse bill %s', b.pk)
    returned = 0
    for c in o.cheques.filter(status='received', cheque_date__gt=end):
        c.status, c.note = 'returned', (c.note + ' ' if c.note else '') + f'returned – lease ended early on {d(end)}'
        c.save(update_fields=['status', 'note'])
        returned += 1
    pen = ZERO
    if months and months > 0 and o.annual_rent:
        pen = money(o.annual_rent * months / 12)
        ch = ensure_charge('EARLY_TERMINATION', 'Early termination penalty', 'fee', 0)
        U.make_bill3(party=o.party, unit=o.unit, lease=o, ch=ch, amount=pen, due=end, desc=f'Early termination penalty ({float(months):g} month(s) of rent) – {o.unit.label}',
                     source='termination', vat_percent=U.std_rate() if U.is_commercial3(o.unit) else ZERO)
    o.penalty = pen
    o.save()
    set_unit(o.unit, 'notice', f'lease {o.number} ends early on {d(end)}', request.user)
    app.event('lease', o.pk, f'Terminated early – ends {d(end)}: {f.s("reason")}. {voided} bill(s) voided, {returned} cheque(s) to return'
              + (f', penalty {cur()} {pen}' if pen else ''), request.user)
    return {'message': f'The lease ends on {d(end)}. The move-out is planned; {voided} later instalment(s) voided, {returned} cheque(s) to return to the tenant'
            + (f', penalty {cur()} {pen} billed' if pen else '') + '. Settle the deposit on the move-out.'}


_term = act_of('lease', 'terminate')
_term.run = a_lease_terminate5
_term.fields = (('move_out_on', 'Ends on', 'date', True), ('reason', 'Reason', 'text', True), ('inspection_on', 'Move-out inspection on', 'date', False),
                ('penalty_months', 'Penalty in months of rent (empty = Settings › Property)', 'decimal', False))


# ================================================================== F8 a credit note carries the VAT of the bill
def a_bill_credit5(o, request, f):
    # v1.106.13 (QA 13) each credit note was checked against the bill's total alone: one bill of 565.62 got 14 credit notes (7,918.68)
    from django.db.models import Sum as _Sum
    done = money(Bill.objects.filter(credit_of=o, is_credit=True).aggregate(t=_Sum('total'))['t'] or ZERO)
    left = money(o.total - done)
    if left <= 0:
        raise AppError(f'{o.number} is credited in full already ({cur()} {done}).', 'amount')
    amt = money(f.n('amount') or min(o.balance or left, left) or left)
    if amt <= 0 or amt > left:
        raise AppError(f'Up to {cur()} {left} can still be credited' + (f' ({cur()} {done} credited already).' if done else '.'), 'amount')
    vat = money(amt * o.vat / o.total) if o.total and o.vat else ZERO
    cn = Bill.objects.create(number=app.next_number('credit', 'PCN'), party=o.party, owner=o.owner, unit=o.unit, lease=o.lease, sale=o.sale, charge=o.charge,
                             description=f'Credit note for {o.number}: {f.s("reason")}'[:200], due_date=today(), invoice_date=today(), amount=amt - vat, vat=vat, total=amt,
                             paid=amt, status='paid', source='credit', is_credit=True, credit_of=o, vat_treatment=o.vat_treatment, emirate=o.emirate,
                             period_from=o.period_from, period_to=o.period_to)
    rc = Receipt.objects.create(number=app.next_number('receipt', 'PRC'), party=o.party, owner=o.owner, received_on=today(), amount=amt, method='credit',
                                reference=f'Credit note {cn.number}', note=f.s('reason')[:200])
    A.post_receipt(rc, request.user if request else None, [o.pk])
    user = request.user if request else None
    app.event('bill', o.pk, f'Credit note {cn.number} for {cur()} {amt}' + (f' (VAT {vat})' if vat else '') + f' – {f.s("reason")}', user)
    app.event('bill', cn.pk, f'Credit note for {o.number} – {f.s("reason")}', user)
    return cn


act_of('bill', 'credit').run = a_bill_credit5
C.a_bill_credit = a_bill_credit5


# ================================================================== F4 a cancelled facility booking
class _Req:
    def __init__(self, user):
        self.user = user


def cancel_bill(b, reason, user):
    """void an unpaid bill (reversed in Accounting) or credit a paid one"""
    if b is None or b.status == 'void' or b.is_credit:
        return ''
    if b.paid == 0 and b.status in ('draft', 'issued'):
        b.status = 'void'
        b.save(update_fields=['status'])
        app.event('bill', b.pk, f'Voided – {reason}', user)
        try:
            U.reverse_posted('prop_bill', b.pk, user)
        except Exception:   # noqa: BLE001
            log.exception('reverse bill %s', b.pk)
        return f'{b.number} voided'
    cn = a_bill_credit5(b, _Req(user), Form({'amount': str(b.total), 'reason': reason}))
    return f'{b.number} credited ({cn.number})'


def a_fb_cancel5(o, request, f):
    o.status = 'cancelled'
    o.save(update_fields=['status'])
    done = cancel_bill(o.bill, f'facility booking {o.number} cancelled', request.user) if o.bill_id else ''
    app.event('facility_booking', o.pk, 'Cancelled' + (f' – fee {done}' if done else ''), request.user)
    return {'message': 'Booking cancelled' + (f'; the fee {done}.' if done else '.')}


act_of('facility_booking', 'cancel').run = a_fb_cancel5


# ================================================================== F7 + G2 signing a sale
def kyc_problem(p):
    if not p.kyc_done:
        return f'{p.name}: the KYC documents are not checked (tick "KYC documents checked" on the tenant / buyer).'
    if p.sanctions in ('', None):
        return f'{p.name}: not screened against the sanctions lists – enter the screening result.'
    if p.sanctions in ('match', 'confirmed'):
        return f'{p.name}: the sanctions screening has a {"confirmed" if p.sanctions == "confirmed" else "possible"} match – no sale until compliance clears it.'
    return ''


def aml_case(kind, party, sale=None, receipt=None, amount=ZERO, note='', user=None):
    q = AmlCase.objects.filter(kind=kind, party=party, sale=sale)
    if receipt is not None:
        q = q.filter(receipt=receipt)
    if q.exclude(status='not_required').exists():
        return None
    c = AmlCase.objects.create(number=app.next_number('aml', 'AML'), kind=kind, party=party, sale=sale, receipt=receipt, amount=money(amount or 0), note=note,
                               branch_id=(sale.branch_id if sale is not None else party.branch_id))
    app.event('aml', c.pk, f'Opened – {c.get_kind_display()}: {note}', user)
    app.tell(app.users_with_role('prop_manager'), f'AML review: {c.number}', f'{party.name} – {c.get_kind_display()} {cur()} {c.amount}. {note}',
             'aml', c.pk, c.number, PAGE + f'r/aml/{c.pk}', summary=f'Review AML item {c.number}')
    return c


_sign = act_of('sale', 'sign').run


def a_sale_sign5(o, request, f):
    if not o.vat_treatment and U.unit_use(o.unit) == 'residential' and not o.unit.completed_on \
            and not SaleContract.objects.filter(unit=o.unit, status__in=('signed', 'completed', 'handed_over')).exclude(pk=o.pk).exists():
        raise AppError(f'{o.unit.label}: enter "building completed on" on the unit – the first sale of a residential unit is zero rated only within three years of '
                       'completion, a later one exempt. For an off-plan sale choose "Zero rated" in the VAT of this sale.', 'vat_treatment')
    s = app.settings()
    if s.aml_on:
        p = o.party
        prob = kyc_problem(p)
        if p.sanctions in ('match', 'confirmed'):
            aml_case('sanctions', p, o, note=f'Sale {o.number}: sanctions screening {p.get_sanctions_display()}', user=request.user)
        if prob:
            raise AppError(prob, 'party')
        if p.pep:
            aml_case('pep', p, o, amount=o.price, note=f'Sale {o.number}: the buyer is a politically exposed person (enhanced due diligence)', user=request.user)
    return _sign(o, request, f)


act_of('sale', 'sign').run = a_sale_sign5
_post_receipt = A.post_receipt


def post_receipt5(r, user, bill_ids=None):
    out = _post_receipt(r, user, bill_ids)
    try:
        aml_receipt(r, user)
    except Exception:   # noqa: BLE001 – never stop a receipt
        log.exception('AML check of receipt %s', r.pk)
    return out


A.post_receipt = C.post_receipt = post_receipt5


def aml_receipt(r, user=None):
    s = app.settings()
    if not s.aml_on or not r.party_id or r.method not in ('cash', 'virtual'):
        return None
    sale_ids = set(Bill.objects.filter(allocations__receipt=r, sale__isnull=False).values_list('sale_id', flat=True))
    if not sale_ids:
        sale_ids = set(SaleContract.objects.filter(party=r.party).exclude(status='cancelled').values_list('pk', flat=True)[:1])
    if not sale_ids:
        return None
    th = s.aml_cash_threshold or Decimal(55000)
    for sid in sale_ids:
        sale = SaleContract.objects.get(pk=sid)
        same = Receipt.objects.filter(party=r.party, status='posted', method=r.method, allocations__bill__sale=sale).distinct()
        total = sum((x.amount for x in same), ZERO) + (r.amount if not same.filter(pk=r.pk).exists() else ZERO)
        if r.amount >= th or total >= th:
            what = 'cash' if r.method == 'cash' else 'virtual-asset'
            return aml_case(r.method, r.party, sale, r, r.amount, f'{what} payment {r.number} of {cur()} {r.amount} on sale {sale.number} '
                            f'({what} paid on the sale: {cur()} {total}; report from {cur()} {th})', user)
    return None


def a_aml_reported(o, request, f):
    o.status, o.report_ref, o.reported_on = 'reported', f.s('report_ref'), f.dt('reported_on') or today()
    o.save(update_fields=['status', 'report_ref', 'reported_on'])
    app.event('aml', o.pk, f'Reported to the FIU – {o.report_ref}', request.user)
    return o


def a_aml_not_required(o, request, f):
    o.status = 'not_required'
    o.note = (o.note + '\n' if o.note else '') + f'Not required: {f.s("reason")}'
    o.save(update_fields=['status', 'note'])
    app.event('aml', o.pk, f'Not required – {f.s("reason")}', request.user)
    return o


R(Reg('aml', AmlCase, 'AML item', 'Anti-money laundering', 'Deals', cols=('number', 'kind', 'party', 'sale', 'amount', 'found_on', 'status', 'report_ref'),
      form=('kind', 'party', 'sale', 'receipt', 'amount', 'note'), number=('aml', 'AML'), manage=MGR, view=MGR + FIN, search=('number', 'party__name', 'report_ref'),
      filters=('status', 'kind'), subtitle='party', info=('found_on', 'reported_on'), edit_when=lambda o: o.status == 'to_review',
      actions=[Act('reported', 'Reported to the FIU', a_aml_reported, when(('to_review',), *MGR), style='primary',
                   fields=(('report_ref', 'Report no. (goAML)', 'text', True), ('reported_on', 'Reported on', 'date', False))),
               Act('not_required', 'Not required', a_aml_not_required, when(('to_review',), *MGR), fields=(('reason', 'Reason', 'text', True),))],
      help='Cash or virtual-asset payments on a sale from the reporting threshold, buyers who are politically exposed or match a sanctions list: '
           'review each one and record the FIU (goAML) report, or close it as not required.'))
regs['party'].form = tuple(regs['party'].form) + ('kyc_done', 'kyc_on', 'pep', 'sanctions', 'sanctions_on', 'source_of_funds')
regs['party'].filters = tuple(regs['party'].filters) + ('sanctions', 'pep')
regs['party'].children = tuple(regs['party'].children or ()) + (('Anti-money laundering', 'aml', 'party'), ('Direct debit mandates', 'mandate', 'party'))
regs['sale'].children = tuple(regs['sale'].children or ()) + (('Anti-money laundering', 'aml', 'sale'),)


# ================================================================== G1 + G7 UAE rules by emirate, the rental index
class Rule:
    def __init__(self, em, row=None):
        s = app.settings()
        self.emirate, self.row = em, row
        if row is not None:
            self.rent_cap, self.cap_percent, self.years = row.rent_cap, row.cap_percent, row.years_before_increase
            self.notice_days, self.eviction_months = row.terms_notice_days, row.eviction_notice_months
            self.fee_percent, self.fee_name, self.law = row.transfer_fee_percent, row.transfer_fee_name, row.law
        else:   # no rule for the emirate: Settings › Property (the Dubai rental index applies to Dubai only)
            self.rent_cap = 'index' if (s.rent_cap_rule == 'dubai' and em == 'DU') else 'none'
            self.cap_percent, self.years = None, 0
            self.notice_days, self.eviction_months = s.terms_notice_days or 90, s.eviction_notice_months or 12
            self.fee_percent = s.dld_fee_percent
            self.fee_name = 'DLD transfer fee' if em == 'DU' else 'Transfer fee'
            self.law = 'Law 26 of 2007, Art. 14' if em == 'DU' else ''
        self.fee_name = self.fee_name or ('DLD transfer fee' if em == 'DU' else 'Transfer fee')
        self.name = EMIRATE_NAMES.get(em, em or 'the emirate')


def rule_for(unit):
    em = U.emirate_of(unit) if unit is not None else U.default_emirate()
    return Rule(em, EmirateRule.objects.filter(emirate=em, is_active=True).first())


def index_rent_for(lease):
    u = lease.unit
    em = U.emirate_of(u)
    t = today()
    qs = RentIndex.objects.filter(emirate=em, is_active=True).filter(Q(valid_from__isnull=True) | Q(valid_from__lte=t)).filter(Q(valid_to__isnull=True) | Q(valid_to__gte=t))
    comm = (u.building.community or '').strip() if u.building_id else ''
    best = None
    for x in qs:
        score = 0
        if x.community:
            if not comm or x.community.strip().lower() != comm.lower():
                continue
            score += 4
        if x.unit_type_id:
            if x.unit_type_id != u.unit_type_id:
                continue
            score += 2
        if x.bedrooms is not None:
            if x.bedrooms != u.bedrooms:
                continue
            score += 1
        if best is None or score > best[0]:
            best = (score, x)
    return best[1] if best else None


def first_lease(o):
    x, n = o, 0
    while x.previous_id and n < 30:
        x, n = x.previous, n + 1
    return x


def renewal_check5(o, new_rent, notice_on, request=None):
    if C.country() != 'AE':
        return
    r = rule_for(o.unit)
    if new_rent and o.annual_rent and new_rent != o.annual_rent:
        days = r.notice_days or 90
        sent = notice_on or o.terms_notice_on
        if not sent or (o.end - sent).days < days:
            raise AppError(f'The rent changes from {cur()} {o.annual_rent} to {new_rent}: in {r.name} the tenant must be told of new terms at least {days} days before the '
                           f'lease ends' + (f' ({r.law})' if r.law else '') + f' – on or before {d(o.end - timedelta(days=days))}. Enter the date the notice was sent.',
                           'terms_notice_on')
    if not (new_rent and o.annual_rent and new_rent > o.annual_rent):
        return
    if r.years:
        since = first_lease(o).start
        if since and (o.end - since).days + 1 < r.years * 365:
            raise AppError(f'In {r.name} the rent is not increased in the first {r.years} year(s) of the tenancy (since {d(since)}) – Property › Setup › UAE rules by emirate.', 'annual_rent')
    if r.rent_cap == 'index':
        idx = o.index_rent
        if not idx:
            x = index_rent_for(o)
            if x is not None:
                idx = o.index_rent = x.average_rent
                o.save(update_fields=['index_rent'])
        if not idx:
            raise AppError(f'Enter the average rent of the rental index for this unit (index rent), or keep it in Setup › Rental index – in {r.name} the increase is capped by it.',
                           'index_rent')
        pct = U.allowed_increase(o.annual_rent, idx)
        cap = money(o.annual_rent * (1 + pct / 100))
        if new_rent > cap:
            raise AppError(f'The rental index allows {pct:g} % at most (rent {cur()} {o.annual_rent}, index {idx}): the new rent can be up to {cap}.', 'annual_rent')
        o.allowed_increase = pct
        o.save(update_fields=['allowed_increase'])
    elif r.rent_cap == 'percent' and r.cap_percent is not None:
        cap = money(o.annual_rent * (1 + r.cap_percent / 100))
        if new_rent > cap:
            raise AppError(f'In {r.name} the rent goes up by {float(r.cap_percent):g} % at most per renewal: the new rent can be up to {cap}.', 'annual_rent')
        o.allowed_increase = r.cap_percent
        o.save(update_fields=['allowed_increase'])


U.renewal_check = renewal_check5


def a_lease_eviction5(o, request, f):
    r = rule_for(o.unit)
    on = f.dt('on') or today()
    o.eviction_notice_on, o.eviction_reason = on, f.s('reason')
    o.save(update_fields=['eviction_notice_on', 'eviction_reason'])
    months = r.eviction_months or 12
    ends = add_months(on, months)
    if not U.feature_on('legal'):
        app.event('lease', o.pk, f'Eviction notice served {d(on)} ({o.eviction_reason}); it ends {d(ends)}', request.user)
        return {'message': f'Eviction notice recorded: it ends on {d(ends)} ({months} months in {r.name}).'}
    from .models import LegalCase
    case = LegalCase.objects.create(number=app.next_number('legal_case', 'LGL'), kind='eviction', party=o.party, lease=o, branch_id=o.branch_id, reason=o.eviction_reason,
                                    notice_served_on=on, notice_effective_on=ends, status='notice', authority=f.s('authority') or 'Notary public / registered mail')
    app.event('lease', o.pk, f'Eviction notice served {d(on)} ({o.eviction_reason}); it ends {d(ends)} – case {case.number}', request.user)
    return {'message': f'Eviction notice recorded: it ends on {d(ends)} ({months} months in {r.name}). Case {case.number}.'}


act_of('lease', 'eviction').run = a_lease_eviction5
_sale_check4 = regs['sale'].check


def sale_check5(o, request, old):
    out = _sale_check4(o, request, old) if _sale_check4 else None
    if old is None and o.unit_id:
        r = rule_for(o.unit)
        if o.dld_fee_percent in (None, Decimal(4), app.settings().dld_fee_percent):
            o.dld_fee_percent = r.fee_percent
    return out


regs['sale'].check = sale_check5


def a_sale_fee5(o, request, f):
    if o.status not in ('signed', 'completed', 'handed_over'):
        raise AppError('Bill the transfer fee once the sale is signed.')
    r = rule_for(o.unit)
    code = 'DLD_FEE' if r.emirate == 'DU' else f'TRANSFER_FEE_{r.emirate}'
    if Bill.objects.filter(sale=o, charge__code__in=('DLD_FEE', code)).exclude(status='void').exists():
        raise AppError(f'The {r.fee_name} is billed already.')
    if o.dld_fee_by == 'none' or not o.dld_fee_percent:
        raise AppError('This sale has no transfer fee (paid by: not applicable, or 0 %).')
    fee = money(o.price * o.dld_fee_percent / 100)
    if o.dld_fee_by == 'split':
        fee = money(fee / 2)
    out = []
    ch = U.gov_charge(code, f'{r.fee_name} ({r.name})' if r.emirate != 'DU' else r.fee_name)
    if o.dld_fee_by in ('buyer', 'split'):
        out.append(U.make_bill3(party=o.party, unit=o.unit, sale=o, ch=ch, amount=fee, due=f.dt('due') or today(), desc=f'{r.fee_name} {float(o.dld_fee_percent):g}% – {o.unit.label}',
                                source='sale', vat_percent=ZERO))
    app.event('sale', o.pk, f'{r.fee_name} {cur()} {fee} billed' + (' (half – the other half is ours)' if o.dld_fee_by == 'split' else '') if out else
              f'{r.fee_name} {cur()} {fee} paid by us', request.user)
    return {'message': f'{r.fee_name}: {cur()} {fee}' + (f' billed ({out[0].number}).' if out else ' – paid by the company (enter its bill in Accounting).')}


_fee_act = act_of('sale', 'dld')
_fee_act.run = a_sale_fee5
_fee_act.label = 'Bill the transfer fee'

def emirate_rule_check(o, request, old):
    """v1.107.21 (P2 round 2): the numbers of an emirate rule within sense – a demo company kept "no increase in the first 2026 years",
    and every renewal with a higher rent was refused ("not increased in the first 2026 year(s)")"""
    for f, hi, what in (('years_before_increase', 10, 'years without an increase'), ('terms_notice_days', 365, 'days of notice of new terms'),
                        ('eviction_notice_months', 24, 'months of eviction notice')):
        v = getattr(o, f)
        if v is not None and v > hi:
            raise AppError(f'At most {hi} {what} (entered {v}).', f)
    for f in ('cap_percent', 'transfer_fee_percent'):
        v = getattr(o, f)
        if v is not None and not (0 <= v <= 100):
            raise AppError('Enter a % between 0 and 100.', f)


R(Reg('emirate_rule', EmirateRule, 'UAE rule', 'UAE rules by emirate', 'Setup', cols=('emirate', 'rent_cap', 'cap_percent', 'years_before_increase', 'terms_notice_days',
                                                                                     'eviction_notice_months', 'transfer_fee_percent', 'is_active'),
      form=('emirate', 'rent_cap', 'cap_percent', 'years_before_increase', 'terms_notice_days', 'eviction_notice_months', 'transfer_fee_percent', 'transfer_fee_name', 'law',
            'note', 'is_active'), manage=MGR, view=ALL_STAFF, search=('emirate', 'law'), filters=('is_active',), title='emirate', deletable=True, files=False, check=emirate_rule_check,
      help='The rules of each emirate for the buildings there: the rent increase rule, the notice of new terms, the eviction notice and the transfer fee on a sale. '
           'An emirate without a rule uses Settings › Property (the Dubai rental index only for Dubai). Check the rules with your legal adviser.'))
R(Reg('rent_index', RentIndex, 'Rental index rent', 'Rental index', 'Setup', cols=('emirate', 'community', 'unit_type', 'bedrooms', 'average_rent', 'valid_from', 'valid_to', 'is_active'),
      form=('emirate', 'community', 'unit_type', 'bedrooms', 'average_rent', 'valid_from', 'valid_to', 'source', 'is_active'), manage=MGR + LEASING, view=ALL_STAFF,
      search=('community', 'source'), filters=('emirate', 'unit_type', 'is_active'), title='community', subtitle='emirate', deletable=True, files=False,
      help='The average annual rent of the rental index per community, unit type and bedrooms: a renewal takes it when the lease has no index rent of its own.'))


# ================================================================== G4 online payments that confirm themselves; direct debit mandates
app.settings_fields = tuple(app.settings_fields) + ('aml_on', 'aml_cash_threshold', 'termination_penalty_months', 'ledger_trust_journal', 'payment_key')
_settings_check = getattr(app, 'settings_check', None)


def settings_check5(s, request):
    # v1.106.13 (QA 13) any number was kept as the bank / trust account (-5, 999): receipts were then posted with no bank account
    for f_, what in (('ledger_bank_journal', 'Bank account for receipts and refunds'), ('ledger_trust_journal', "Bank account for the owners' money")):
        v = getattr(s, f_, None)
        if v in (None, '', 0):
            continue
        try:
            from ZeoLedger.models import Journal
            ok = Journal.objects.filter(pk=int(v), kind__in=('bank', 'cash')).exists()
        except (ValueError, TypeError):
            ok = False
        except Exception:   # noqa: BLE001 – Accounting not installed
            ok = True
        if not ok:
            raise AppError(f'{what}: choose a bank journal of Accounting.', f_)
    if s.payment_key:
        from .messaging import _fernet
        s.payment_secret = _fernet().encrypt(s.payment_key.encode()).decode()
        s.payment_key = ''
    if _settings_check:
        _settings_check(s, request)


app.settings_check = settings_check5


def payment_secret(s=None):
    s = s or app.settings()
    if not s.payment_secret:
        return ''
    try:
        from .messaging import _fernet
        return _fernet().decrypt(s.payment_secret.encode()).decode()
    except Exception:   # noqa: BLE001
        return ''


def online_payment(bill, amount, ref, user=None):
    """a payment the provider confirmed: the receipt the tenant reported is posted, or a new one is made and posted"""
    amount = money(amount or bill.balance)
    old = Receipt.objects.filter(method='online', reference=ref[:60]).exclude(status='void').first()
    if old is not None and old.status == 'posted':
        return old, False
    if old is not None:   # reported in the portal, waiting for finance
        old.amount = amount
        old.save(update_fields=['amount'])
        A.post_receipt(old, user, [bill.pk])
        app.event('receipt', old.pk, 'Confirmed by the payment provider', user)
        return old, True
    r = Receipt.objects.create(number=app.next_number('receipt', 'PRC'), party=bill.party, owner=bill.owner if not bill.party_id else None, received_on=today(), amount=amount,
                               method='online', reference=ref[:60], note=f'Paid online for {bill.number} (confirmed by the payment provider)')
    A.post_receipt(r, user, [bill.pk])
    app.event('receipt', r.pk, f'Online payment for {bill.number} confirmed by the payment provider', user)
    return r, True


from zeo.appkit.views import Base   # noqa: E402
from rest_framework.response import Response   # noqa: E402


class PayCallbackView(Base):
    """POST /zeo-property/api/public/pay/callback/?schema=<company> – the company's payment provider tells ZEO a bill is paid.
    Body JSON {"bill": "BIL-00012", "amount": 31500, "reference": "…", "status": "paid"}; header X-Zeo-Signature = hex HMAC-SHA256 of the body
    with the payment callback key of Settings › Property."""
    permission_classes = []
    authentication_classes = []
    needs_activation = False
    app = app

    def post(self, request):
        if getattr(request, 'tenant', None) is None or not app.activated():
            raise Http404
        key = payment_secret()
        raw = request.body or b''
        sig = (request.META.get('HTTP_X_ZEO_SIGNATURE') or '').strip().lower()
        good = hmac.new(key.encode(), raw, hashlib.sha256).hexdigest() if key else ''
        if not key or not sig or not hmac.compare_digest(sig, good):
            return Response({'detail': 'Signature not valid.'}, status=403)
        try:
            body = json.loads(raw.decode() or '{}')
        except ValueError:
            return Response({'detail': 'Not JSON.'}, status=400)
        if str(body.get('status', 'paid')).lower() not in ('paid', 'captured', 'success', 'succeeded', 'completed'):
            return Response({'ok': True, 'ignored': True})
        b = Bill.objects.filter(number=str(body.get('bill') or '')).exclude(status='void').first()
        ref = str(body.get('reference') or '').strip()
        if b is None or not ref:
            return Response({'detail': 'Unknown bill or no reference.'}, status=404)
        try:
            amount = Decimal(str(body.get('amount'))) if body.get('amount') not in (None, '') else None
        except Exception:   # noqa: BLE001
            return Response({'detail': 'Amount not valid.'}, status=400)
        # v1.107.2 (QA 7/16) the amount is a number above 0 (-50 posted a negative receipt, 0 posted the whole bill, NaN answered a
        # Python message)
        if amount is not None and (not amount.is_finite() or amount <= 0 or amount > Decimal('999999999999')):
            return Response({'detail': 'Amount not valid – a number above 0.'}, status=400)
        with transaction.atomic():
            # v1.107.2 (QA 7/16) the bill is locked: a provider that sends the same confirmation several times at once (they retry
            # quickly) made one receipt per call – 5 posted receipts of 1,050 for one payment of 1,050
            b = Bill.objects.select_for_update().get(pk=b.pk)
            r, new = online_payment(b, amount, ref)
        return Response({'ok': True, 'receipt': r.number, 'new': new})


def a_mandate_status(new, text):
    def run(o, request, f):
        o.status = new
        o.save(update_fields=['status'])
        app.event('mandate', o.pk, text, request.user)
        return o
    return run


def a_mandate_collect(o, request, f):
    amt = money(f.n('amount') or 0)
    on = f.dt('collected_on') or today()
    qs = Bill.objects.filter(party=o.party, status__in=('issued', 'part_paid'), due_date__lte=on).order_by('due_date', 'id')
    if o.lease_id:
        qs = qs.filter(lease=o.lease)
    due = money(sum((b.balance for b in qs), ZERO))
    if not amt:
        amt = due
    if amt <= 0:
        raise AppError('Nothing is due on this mandate.', 'amount')
    if o.max_amount and amt > o.max_amount:
        raise AppError(f'The mandate allows {cur()} {o.max_amount} per collection.', 'amount')
    if o.end and on > o.end:
        raise AppError(f'The mandate ended on {d(o.end)}.', 'collected_on')
    r = Receipt.objects.create(number=app.next_number('receipt', 'PRC'), party=o.party, received_on=on, amount=amt, method='direct_debit',
                               reference=(f.s('reference') or f'Direct debit {o.mandate_ref or o.number}')[:60], note=f'Mandate {o.number}')
    A.post_receipt(r, request.user, [b.pk for b in qs])
    app.event('mandate', o.pk, f'Collected {cur()} {amt} – {r.number}', request.user)
    return {'message': f'{cur()} {amt} collected – receipt {r.number}.'}


R(Reg('mandate', Mandate, 'Direct debit mandate', 'Direct debit mandates', 'Finance', cols=('number', 'party', 'lease', 'bank', 'mandate_ref', 'max_amount', 'start', 'end', 'status'),
      form=('party', 'lease', 'bank', 'account_holder', 'account_last4', 'mandate_ref', 'max_amount', 'start', 'end', 'note'), number=('mandate', 'DDM'),
      manage=FIN + LEASING, view=ALL_STAFF, search=('number', 'party__name', 'mandate_ref'), filters=('status', 'bank'), subtitle='party', edit_when=lambda o: o.status == 'draft',
      actions=[Act('activate', 'Activate', a_mandate_status('active', 'Activated'), when(('draft',), *FIN + LEASING), style='primary'),
               Act('collect', 'Record a collection', a_mandate_collect, when(('active',), *FIN),
                   fields=(('amount', 'Amount (empty = all due)', 'decimal', False), ('collected_on', 'Collected on', 'date', False), ('reference', 'Bank reference', 'text', False))),
               Act('cancel', 'Cancel', a_mandate_status('cancelled', 'Cancelled'), when(('draft', 'active'), *FIN + LEASING), style='danger')],
      help='Direct debit mandates of tenants: the bank collects the rent on the due dates up to the limit; each collection is posted as a receipt.'))
regs['lease'].children = tuple(regs['lease'].children or ()) + (('Direct debit mandates', 'mandate', 'lease'),)


# ================================================================== G6 holiday homes
_booking_saver = regs['booking'].saver


def booking_saver5(o, request, creating, old):
    if creating and (o.rooms or 1) <= 1 and o.unit_id and (o.unit.bedrooms or 0) > 1:
        o.rooms = o.unit.bedrooms   # the Tourism Dirham is per night and bedroom
    if o.unit_id and o.check_in and o.check_out:
        blk = CalendarBlock.objects.filter(unit=o.unit, start__lt=o.check_out, end__gt=o.check_in).first()
        if blk is not None and o.status != 'cancelled':
            raise AppError(f'{o.unit.label} is taken on a booking channel from {d(blk.start)} to {d(blk.end)} ({blk.summary or "channel calendar"}).', 'check_in')
    return _booking_saver(o, request, creating, old)


regs['booking'].saver = booking_saver5
regs['booking'].form = tuple(regs['booking'].form) + ('guest_id_type', 'guest_id_no', 'guest_nationality')
regs['booking'].info = tuple(regs['booking'].info or ()) + ('guests_registered_on', 'guests_ref')


def a_booking_guests(o, request, f):
    o.guests_registered_on, o.guests_ref = f.dt('on') or today(), f.s('ref')
    o.save(update_fields=['guests_registered_on', 'guests_ref'])
    app.event('booking', o.pk, f'Guests registered with DET on {d(o.guests_registered_on)} – {o.guests_ref}', request.user)
    return o


regs['booking'].actions.append(Act('guests', 'Guests registered', a_booking_guests, lambda o, r: o.status in ('booked', 'checked_in') and app.any(r, *LEASING + MGR),
                                   fields=(('on', 'Registered on', 'date', False), ('ref', 'Registration ref.', 'text', True))))


def ical_dates(v):
    v = v.strip()
    m = re.match(r'(\d{8})', v)
    return datetime.strptime(m.group(1), '%Y%m%d').date() if m else None


def parse_ical(text):
    out, cur_ = [], None
    lines = []
    for ln in text.replace('\r\n', '\n').split('\n'):   # unfold continued lines
        if ln.startswith((' ', '\t')) and lines:
            lines[-1] += ln[1:]
        else:
            lines.append(ln)
    for ln in lines:
        if ln.strip() == 'BEGIN:VEVENT':
            cur_ = {}
        elif ln.strip() == 'END:VEVENT' and cur_ is not None:
            if cur_.get('start') and cur_.get('end') and cur_.get('uid'):
                out.append(cur_)
            cur_ = None
        elif cur_ is not None and ':' in ln:
            k, v = ln.split(':', 1)
            k = k.split(';')[0].upper()
            if k == 'DTSTART':
                cur_['start'] = ical_dates(v)
            elif k == 'DTEND':
                cur_['end'] = ical_dates(v)
            elif k == 'UID':
                cur_['uid'] = v.strip()[:200]
            elif k == 'SUMMARY':
                cur_['summary'] = v.strip()[:200]
    return out


def import_calendar(u, text=None):
    if text is None:
        if not u.ical_import:
            raise AppError('Enter the address of the channel calendar (iCal) on the unit.', 'ical_import')
        import requests
        from zeo.outbound import url_problem   # v1.106.12 fix (QA 15): the calendar address is checked; the answer is not shown back
        p = url_problem(u.ical_import, 'The channel calendar address')
        if p:
            raise AppError(p, 'ical_import')
        try:
            res = requests.get(u.ical_import, timeout=20, allow_redirects=False)
            res.raise_for_status()
            text = res.text
        except Exception as e:   # noqa: BLE001
            raise AppError(f'The channel calendar could not be read ({type(e).__name__}).')
    # v1.107.2 (QA 7/16) an answer that is not a calendar (the channel's error or sign-in page, an empty answer) was read as "no stays"
    # and every channel night of the unit was removed – the nights showed free and could be booked twice. Now nothing changes.
    if 'BEGIN:VCALENDAR' not in (text or '').upper():
        raise AppError('The channel did not answer with a calendar (iCal) – the channel nights are kept as they were. Check the address or try again later.')
    evs = parse_ical(text)
    seen = set()
    for e in evs:
        if e['end'] <= e['start']:
            e['end'] = e['start'] + timedelta(days=1)
        CalendarBlock.objects.update_or_create(unit=u, uid=e['uid'], defaults={'start': e['start'], 'end': e['end'], 'summary': e.get('summary', '')})
        seen.add(e['uid'])
    gone = CalendarBlock.objects.filter(unit=u, end__gte=today()).exclude(uid__in=seen).delete()[0]
    return len(evs), gone


def a_unit_calendar(o, request, f):
    if not o.ical_token:
        o.ical_token = secrets.token_urlsafe(24)
        o.save(update_fields=['ical_token'])
    url = request.build_absolute_uri(f'/zeo-property/api/public/ical/{o.ical_token}.ics') + f'?schema={connection.schema_name}'
    return {'message': f'Calendar link of {o.label} for the booking channels: {url}', 'url': url}


def a_unit_import(o, request, f):
    n, gone = import_calendar(o)
    app.event('unit', o.pk, f'Channel calendar imported: {n} stay(s), {gone} removed', request.user)
    return {'message': f'{n} stay(s) read from the channel calendar; {gone} no longer there removed.'}


regs['unit'].form = tuple(regs['unit'].form) + ('ical_import',)
regs['unit'].actions = list(regs['unit'].actions or []) + [
    Act('calendar', 'Calendar link (iCal)', a_unit_calendar, lambda o, r: o.holiday_home and app.any(r, *LEASING + MGR)),
    Act('import_calendar', 'Import the channel calendar', a_unit_import, lambda o, r: o.holiday_home and bool(o.ical_import) and app.any(r, *LEASING + MGR))]
regs['unit'].children = tuple(regs['unit'].children or ()) + (('Channel nights', 'calendar_block', 'unit'),)
R(Reg('calendar_block', CalendarBlock, 'Channel night', 'Channel nights', 'Deals', cols=('unit', 'start', 'end', 'summary', 'imported_at'), form=('unit', 'start', 'end', 'summary'),
      manage=(), view=ALL_STAFF, search=('summary', 'uid'), filters=('unit',), title='unit', subtitle='start', create='none', readonly=('unit', 'start', 'end', 'summary'),
      files=False, help='Nights of a holiday home taken on a booking channel, read from the channel\'s calendar: ZEO refuses a booking on them.'))


class IcalView(Base):
    """GET /zeo-property/api/public/ical/<token>.ics?schema=<company> – the bookings and leases of a holiday home for the booking channels"""
    permission_classes = []
    authentication_classes = []
    needs_activation = False
    app = app

    def get(self, request, token):
        if getattr(request, 'tenant', None) is None or not app.activated() or len(token) < 16:
            raise Http404
        u = Unit.objects.filter(ical_token=token).first()
        if u is None:
            raise Http404
        out = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//ZEO Books//Property//EN', 'CALSCALE:GREGORIAN']
        stamp = datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')
        for b in Booking.objects.filter(unit=u, check_out__gte=today()).exclude(status='cancelled'):
            out += ['BEGIN:VEVENT', f'UID:zeo-booking-{b.pk}@{connection.schema_name}', f'DTSTAMP:{stamp}', f'DTSTART;VALUE=DATE:{b.check_in:%Y%m%d}',
                    f'DTEND;VALUE=DATE:{b.check_out:%Y%m%d}', 'SUMMARY:Booked', 'END:VEVENT']
        for l in Lease.objects.filter(unit=u, status__in=('active', 'notice'), end__gte=today()):
            out += ['BEGIN:VEVENT', f'UID:zeo-lease-{l.pk}@{connection.schema_name}', f'DTSTAMP:{stamp}', f'DTSTART;VALUE=DATE:{l.start:%Y%m%d}',
                    f'DTEND;VALUE=DATE:{(l.end + timedelta(days=1)):%Y%m%d}', 'SUMMARY:Not available', 'END:VEVENT']
        out.append('END:VCALENDAR')
        return HttpResponse('\r\n'.join(out) + '\r\n', content_type='text/calendar; charset=utf-8')


# ================================================================== the move-out deductions charge (General pack had none)
_settle = act_of('moveout', 'settle').run


def a_mo_settle5(o, request, f):
    ensure_charge('MOVEOUT_DEDUCTION', 'Move-out deductions', 'fee', 0)
    return _settle(o, request, f)


act_of('moveout', 'settle').run = a_mo_settle5


# ================================================================== the daily job
_daily5 = app.daily


def daily5():
    out = _daily5()
    t = today()
    n = 0
    for m in Mandate.objects.filter(status='active').filter(Q(end__isnull=True) | Q(end__gte=t)).select_related('party'):
        qs = Bill.objects.filter(party=m.party, status__in=('issued', 'part_paid'), due_date=t)
        if m.lease_id:
            qs = qs.filter(lease_id=m.lease_id)
        due = sum((b.balance for b in qs), ZERO)
        if due > 0:
            n += 1
            app.tell(app.users_with_role('prop_finance'), f'Direct debit to collect: {m.number}', f'{m.party.name}: {cur()} {money(due)} due today ({m.bank}).',
                     'mandate', m.pk, m.number, PAGE + f'r/mandate/{m.pk}', summary=f'Collect {cur()} {money(due)} on mandate {m.number}')
    out['mandates_due'] = n
    k = 0
    for u in Unit.objects.filter(holiday_home=True).exclude(ical_import=''):
        try:
            import_calendar(u)
            k += 1
        except Exception:   # noqa: BLE001
            log.exception('channel calendar of unit %s', u.pk)
    out['calendars_imported'] = k
    return out


app.daily = daily5


# ================================================================== Settings › Features
from zeo.appkit.features import Feature as _F, regs_used as _used   # noqa: E402

app.features += [
    _F('aml', 'Anti-money laundering (sales)', 'Deals', 'KYC and sanctions screening of buyers, cash and virtual-asset payments from the threshold, PEP buyers: '
       'the AML register for the FIU report (turn the checks on in Settings › Property).', regs=('aml',), in_use=_used(app, 'aml')),
    _F('mandates', 'Direct debit mandates', 'Finance', 'Rent collected by the bank under a direct debit mandate of the tenant.', regs=('mandate',), in_use=_used(app, 'mandate')),
    _F('uae_rules', 'UAE rules by emirate and the rental index', 'Setup', 'The rent increase rule, notices and transfer fee of each emirate; the average rents of the rental index.',
       regs=('emirate_rule', 'rent_index'), in_use=_used(app, 'emirate_rule', 'rent_index')),
]
for _f in app.features:
    if _f.key == 'holiday_homes':
        _f.regs = tuple(_f.regs) + ('calendar_block',)
app.presets['landlord'] = (app.presets['landlord'][0], app.presets['landlord'][1] + ('mandates', 'uae_rules'))
app.presets['developer'] = (app.presets['developer'][0], app.presets['developer'][1] + ('aml', 'uae_rules'))
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
