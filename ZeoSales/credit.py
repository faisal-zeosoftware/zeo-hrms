"""v1.89.0 (#197) – credit limit and credit days with approval.

Per customer (shared Masters partner): the credit limit (a head office's limit covers its branches – v1.79.6), a temporary limit until a date,
the review date and the grace days after the due date (else the Sales set-up "overdue days"). The exposure = what the customer owes (Accounting)
+ confirmed orders not invoiced yet + this order; post-dated cheques in hand reduce what is owed (an option – else they are added back).

Sales set-up › credit control:
    off        nothing is checked (a blocked partner or a credit hold still stops the order)
    warn       the order goes on with a note
    approval   the order waits for credit approval: a request (with the reason) to the sales manager – or to the credit controller when the
               order is over the limit by more than the set-up % / amount (level 2); approved once for that exposure; rejected → back to quotation
    block      the order is held (released by the sales manager), deliveries and invoices are refused
Checked at the order confirmation, the delivery and the invoice. A daily job puts customers with an invoice overdue by more than the set-up days
on credit hold and releases them when it is paid.
Credit limits: with "credit limits are set by an approved request" a new or changed limit (temporary limit, review date, grace days) is a request
approved by the credit controller.
"""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models import CreditRequest, Order

D0 = Decimal(0)
OPEN_ORDERS = ('confirmed', 'part_delivered', 'delivered', 'hold', 'credit')
AUTO = 'Auto: '


def _S():
    from . import services
    return services


def limit_of(p, on=None):
    """the limit in force: the temporary limit until its date, else the credit limit (None = no limit)"""
    on = on or timezone.localdate()
    if p.temp_credit_limit is not None and p.temp_limit_until and p.temp_limit_until >= on:
        return p.temp_credit_limit
    return p.credit_limit if (p.credit_limit is not None and p.credit_limit > 0) else None


def grace_of(p, st):
    return p.credit_grace_days if p.credit_grace_days is not None else st.overdue_days


def _family(p):
    cp = getattr(p, 'commercial_partner', p)
    return cp, [cp.pk] + list(type(p).objects.filter(parent_id=cp.pk).values_list('pk', flat=True))


def _balance(pids, st, on=None):
    S = _S()
    open_ = overdue = D0
    oldest = 0
    for pid in pids:
        if S.ledger_on():
            b = S.call('ZeoLedger', 'partner_balance', partner_id=pid, sale=True, on=on)   # v1.107.10 as on the order date
            open_ += Decimal(str(b['open'])) + (D0 if st.credit_pdc_reduces else Decimal(str(b.get('pdc') or 0)))
            overdue += Decimal(str(b['overdue']))
            oldest = max(oldest, int(b['oldest_overdue_days'] or 0))
        else:
            from ZeoMasters.models import Partner
            x = Partner.objects.filter(pk=pid).values('balance_receivable', 'balance_overdue').first() or {}
            open_ += Decimal(x.get('balance_receivable') or 0)
            overdue += Decimal(x.get('balance_overdue') or 0)
    return open_, overdue, oldest


def check(o, amount=None):
    """{'problems': [...], 'hard': [...] (blocked / on hold), 'exposure', 'limit', 'over_amount', 'over_pct', 'overdue_days', 'level'}"""
    S = _S()
    st = S.settings()
    p = o.partner
    if getattr(o, 'bill_to_id', None) and o.bill_to_id != o.partner_id and st.bill_to_owes == 'bill_to' and S.third_party():
        p = o.bill_to   # v1.89.0 (#196) the company that is invoiced carries the credit
    cp, fam = _family(p)
    hard = []
    if getattr(p, 'status', 'active') == 'blocked':
        hard.append(f'{p} is blocked: {p.blocked_reason or "see the partner"}.')
    for x in dict.fromkeys((p, cp)):
        if getattr(x, 'credit_hold', False):
            hard.append((f'{x} is on credit hold' if x.pk == p.pk else f'Its head office {x} is on credit hold') + f': {x.credit_hold_reason or "see the partner"}.')
    out = {'problems': [], 'hard': hard, 'exposure': D0, 'limit': None, 'over_amount': D0, 'over_pct': D0, 'overdue_days': 0, 'level': 1}
    from .services import made_in as _made_in
    if st.credit_control == 'off' or _made_in() == 'connected':   # v1.89.0 (#192) no customer balance in ZEO; v1.106.13 ZEO tax invoices count (H12)
        return out
    lim = limit_of(cp)
    on = getattr(o, 'date', None)
    on = on if (on and on < timezone.localdate()) else None   # v1.107.10 a back-dated order: its own date, not today
    open_, overdue, oldest = _balance(fam if lim is not None or len(fam) > 1 else [p.pk], st, on)
    others = Order.objects.filter(partner_id__in=fam, status__in=OPEN_ORDERS).exclude(pk=o.pk).exclude(kind='blanket')   # a blanket order is not owed – its call-offs are
    this = Decimal(amount) if amount is not None else (o.total - o.invoiced if o.status not in ('quote', 'sent', 'approval') else o.total)
    if getattr(o, 'kind', '') == 'blanket':
        this = D0
    exposure = open_ + sum((x.total - x.invoiced for x in others), D0) + max(this, D0)
    out.update(exposure=exposure, limit=lim, overdue_days=oldest)
    if lim is not None and exposure > lim:
        over = exposure - lim
        out['over_amount'] = over
        out['over_pct'] = (over * 100 / lim).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
        who = f'the head office {cp} and its branches' if len(fam) > 1 else 'the customer'
        out['problems'].append(f'Over the credit limit of {who}: {exposure:,.2f} owed and ordered against {lim:,.2f} (over by {over:,.2f}).')
    g = grace_of(cp, st)
    if oldest > g:
        out['problems'].append(f'Beyond the credit days: an invoice is {oldest} days overdue (grace {g} days; {overdue:,.2f} overdue).')
    if (st.credit_level2_pct is not None and out['over_pct'] > st.credit_level2_pct) or \
            (st.credit_level2_amount is not None and out['over_amount'] > st.credit_level2_amount):
        out['level'] = 2
    return out


def approved_for(o, exposure):
    """approved once: an approved request of the order that covers this exposure"""
    return CreditRequest.objects.filter(order=o, kind='order', status='approved', exposure__gte=exposure - Decimal('0.01')).exists()


def approvers(level):
    from .app import app
    return app.users_with_role('sal_credit' if level == 2 else 'sal_manager')


def _tell(req, subject, text, users):
    try:
        from .app import app
        app.tell(users, subject, text, 'credit', req.pk, req.number, f'r/credit/{req.pk}')
    except Exception:   # noqa: BLE001
        pass


@transaction.atomic
def request(o, chk, stage, user=None, reason=''):
    """the pending request of the order (one at a time, refreshed with the latest figures)"""
    from .app import app
    req = CreditRequest.objects.filter(order=o, kind='order', status='pending').first() or CreditRequest(order=o, kind='order', partner=o.partner)
    req.stage, req.problems = stage, ' '.join(chk['problems'])
    req.exposure, req.limit, req.over_amount, req.over_pct, req.overdue_days, req.level = (chk['exposure'], chk['limit'], chk['over_amount'], chk['over_pct'],
                                                                                          chk['overdue_days'], chk['level'])
    if reason:
        req.reason = reason
    if user is not None and getattr(user, 'is_authenticated', False) and not req.requested_by_id:
        req.requested_by = user
    new = req.pk is None
    if not req.number:
        req.number = app.next_number('credit', 'CR', on=getattr(req, 'date', None))
    req.save()
    if new:
        app.event('order', o.pk, f'Credit approval asked ({req.number}): {req.problems}', user)
        _tell(req, f'Credit approval {req.number} – {o.partner}', f'Order {o.number or o.quote_number} of {o.partner}: {req.problems} '
              f'{("Reason: " + req.reason) if req.reason else ""}', approvers(req.level))
    return req


def gate(o, stage, user=None, reason='', manager=False):
    """the credit check of a stage. Returns (go_on, note): confirm sets the order's status itself; deliver / invoice raise when stopped."""
    S = _S()
    st = S.settings()
    chk = check(o)
    if chk['hard'] and stage != 'confirm':
        raise S.SalesError(' '.join(chk['hard']) + ' Release it on the customer first.')
    probs = chk['problems']
    if not probs:
        return True, ''
    mode = st.credit_control
    if mode == 'warn':
        return True, ' '.join(probs)
    if mode == 'block':
        if stage == 'confirm':
            return False, ' '.join(probs)
        if approved_for(o, chk['exposure']):   # released by the sales manager for this amount
            return True, 'Released by the sales manager. ' + ' '.join(probs)
        raise S.SalesError(' '.join(probs) + ' Credit control blocks the ' + ('delivery.' if stage == 'deliver' else 'invoice.'))
    # approval
    if approved_for(o, chk['exposure']):
        return True, 'Credit approved. ' + ' '.join(probs)
    req = request(o, chk, stage, user, reason)
    if stage == 'confirm':
        return False, req
    raise S.SalesError(f'Waiting for credit approval ({req.number}): ' + ' '.join(probs) + ' The approvers were told.')


def record_release(o, user=None):
    """the sales manager released a credit hold (or confirmed over the limit): approved once for the exposure now – the delivery and the
    invoice of the order go on (a larger exposure later is checked again)"""
    c = check(o)
    if not c['problems']:
        return None
    from .app import app
    CreditRequest.objects.filter(order=o, kind='order', status='pending').update(status='cancelled')
    return CreditRequest.objects.create(order=o, kind='order', partner=o.partner, stage='confirm', problems=' '.join(c['problems']), exposure=c['exposure'],
                                        limit=c['limit'], over_amount=c['over_amount'], over_pct=c['over_pct'], overdue_days=c['overdue_days'],
                                        level=c['level'], status='approved', number=app.next_number('credit', 'CR'),
                                        requested_by=user if getattr(user, 'pk', None) else None, decided_by=user if getattr(user, 'pk', None) else None,
                                        decided_at=timezone.now(), note='Released by the sales manager')


def can_decide(req, request_):
    from .app import app
    if req.status != 'pending':
        return False
    if req.kind == 'limit' or req.level == 2:
        return app.any(request_, 'sal_credit')
    return app.any(request_, 'sal_manager', 'sal_credit')


@transaction.atomic
def approve(req, user=None, note=''):
    from .app import app
    S = _S()
    S.must(req.status == 'pending', 'Only a request waiting for approval is approved.')
    req.status, req.decided_by, req.decided_at, req.note = 'approved', user, timezone.now(), (note or '')[:255]
    req.save()
    if req.kind == 'limit':
        p = req.partner
        changed = []
        for f, v in (('credit_limit', req.requested_limit), ('temp_credit_limit', req.temp_limit), ('temp_limit_until', req.temp_until),
                     ('credit_review_date', req.review_date), ('credit_grace_days', req.grace_days)):
            if v is not None:
                setattr(p, f, v)
                changed.append(f)
        if changed:
            type(p).objects.filter(pk=p.pk).update(**{f: getattr(p, f) for f in changed})
        return req
    o = req.order
    app.event('order', o.pk, f'Credit approved ({req.number}) by {user}: {note}', user)
    if o.status == 'credit':
        o.status = 'quote'
        S.confirm(o, user, manager=True, release=True)
    _tell(req, f'Credit approved – {req.number}', f'Order {o.number or o.quote_number}: credit approved. {note}',
          [x for x in [getattr(req.requested_by, 'profile', None)] if x])
    return req


@transaction.atomic
def reject(req, user=None, note=''):
    from .app import app
    S = _S()
    S.must(req.status == 'pending', 'Only a request waiting for approval is rejected.')
    req.status, req.decided_by, req.decided_at, req.note = 'rejected', user, timezone.now(), (note or '')[:255]
    req.save()
    if req.kind == 'order':
        o = req.order
        if o.status == 'credit':
            o.status, o.hold_reason = 'quote', f'Credit refused ({req.number}): {note}'[:255]
            o.save(update_fields=['status', 'hold_reason'])
        app.event('order', o.pk, f'Credit refused ({req.number}) by {user}: {note}', user)
    _tell(req, f'Credit refused – {req.number}', note or 'Refused.', [x for x in [getattr(req.requested_by, 'profile', None)] if x])
    return req


def daily():
    """auto credit hold after N days overdue; auto release (only the holds made here) when nothing is overdue beyond the days"""
    S = _S()
    st = S.settings()
    out = {'held': 0, 'released': 0}
    if not st.credit_auto_hold_days or not S.ledger_on():
        return out
    from ZeoMasters.models import Partner
    pids = set(Order.objects.values_list('partner_id', flat=True))
    for p in Partner.objects.filter(pk__in=pids):
        days = int(S.call('ZeoLedger', 'partner_balance', partner_id=p.pk, sale=True)['oldest_overdue_days'] or 0)
        if days > st.credit_auto_hold_days and not p.credit_hold:
            Partner.objects.filter(pk=p.pk).update(credit_hold=True, credit_hold_reason=f'{AUTO}an invoice is {days} days overdue'[:200])
            out['held'] += 1
        elif days <= st.credit_auto_hold_days and p.credit_hold and (p.credit_hold_reason or '').startswith(AUTO):
            Partner.objects.filter(pk=p.pk).update(credit_hold=False, credit_hold_reason='')
            out['released'] += 1
    return out
