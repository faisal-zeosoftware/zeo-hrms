"""v1.94.0 (#227) escrow and trust accounts linked to ZEO Property, (#228) company card spend.

An escrow account is a bank account (Journal, account kind escrow or trust) that names the ZEO Property project whose off-plan sale money it holds.
Money leaves it only by a release against a construction milestone, approved by a second finance manager and posted as a transfer to the operating
account. The escrow statement compares what the buyers paid in ZEO Property with what reached the escrow account, and what was released."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.apps import apps as dj
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from . import services as S
from .models import EntryLine, EscrowRelease, Journal, Payment

must, r2 = S.must, S.r2
D0 = Decimal(0)
ESCROW_KINDS = ('escrow', 'trust')


def escrow_accounts():
    return Journal.objects.filter(account_kind__in=ESCROW_KINDS, is_active=True).exclude(account__isnull=True).select_related('account')


def _prop(name):
    try:
        return dj.get_model('ZeoProperty', name)
    except LookupError:
        return None


def _pid(pid):
    return int(pid) if str(pid or '').strip().isdigit() else None


def projects():
    P = _prop('Project')
    return [(str(p.pk), f'{p.number} {p.name}'.strip()) for p in P.objects.filter(is_active=True).order_by('number', 'name')] if P else []


def project_name(pid):
    pid = _pid(pid)
    P = _prop('Project')
    if not (P and pid):
        return ''
    p = P.objects.filter(pk=pid).first()
    return f'{p.number} {p.name}'.strip() if p else f'Project {pid}'


def collections(pid, d0=None, d1=None):
    """what buyers paid on the sale contracts of the project's units (ZEO Property receipts allocated to sale bills)"""
    A = _prop('Allocation')
    pid = _pid(pid)
    if not (A and pid):
        return D0
    qs = A.objects.filter(receipt__status='posted', bill__sale__unit__building__project_id=pid)
    if d0:
        qs = qs.filter(receipt__received_on__gte=d0)
    if d1:
        qs = qs.filter(receipt__received_on__lte=d1)
    return r2(qs.aggregate(s=Sum('amount'))['s'] or D0)


def released(j, d0=None, d1=None):
    qs = EscrowRelease.objects.filter(journal=j, status='posted')
    if d0:
        qs = qs.filter(date__gte=d0)
    if d1:
        qs = qs.filter(date__lte=d1)
    return r2(qs.aggregate(s=Sum('amount'))['s'] or D0)


def statement(j, d0, d1):
    """one escrow account over a period"""
    acc = j.account
    opening = S.balance(acc, d0 - timedelta(days=1))
    mv = S.lines(d0, d1).filter(account=acc).aggregate(d=Sum('debit'), c=Sum('credit'))
    dep, out = r2(mv['d'] or D0), r2(mv['c'] or D0)
    rel = released(j, d0, d1)
    closing = S.balance(acc, d1)
    coll = collections(j.escrow_project, d0, d1)
    coll_all = collections(j.escrow_project, None, d1)
    dep_all = r2(S.lines(None, d1).filter(account=acc).aggregate(d=Sum('debit'))['d'] or D0)
    return {'journal': j, 'project': project_name(j.escrow_project), 'escrow_ref': j.escrow_ref, 'opening': opening, 'collected': coll, 'deposited': dep,
            'released': rel, 'other_out': r2(out - rel), 'closing': closing,
            'not_deposited': r2(coll_all - dep_all) if j.escrow_project else D0}


def check(r):
    must(r.journal.account_kind in ESCROW_KINDS, f'{r.journal} is not an escrow or trust account.', 'journal')
    must(r.amount and r.amount > 0, 'Type the amount released.', 'amount')
    to = r.to_journal or r.journal.release_to
    must(to is not None and to.pk != r.journal_id and to.account_id, 'Choose the operating account the money goes to.', 'to_journal')
    must(to.account_kind not in ESCROW_KINDS, 'Releases go to an operating account, not to another escrow account.', 'to_journal')
    if r.milestone_pct is not None:
        must(Decimal(0) <= r.milestone_pct <= Decimal(100), 'Construction completed is between 0 and 100 %.', 'milestone_pct')


def submit(r, user):
    must(r.status in ('draft', 'rejected'), 'Already sent.')
    check(r)
    must(r.certificate_ref.strip(), 'Give the engineer\'s or regulator\'s certificate the release is based on.', 'certificate_ref')
    r.status = 'waiting'
    r.save(update_fields=['status'])
    return r


def decide(r, user, approve=True):
    must(r.status == 'waiting', 'It is not waiting for approval.')
    must(r.created_by_id != getattr(user, 'pk', None), 'The person who asked for the release cannot approve it.')
    r.status, r.approved_by, r.approved_at = ('approved' if approve else 'rejected'), user, timezone.now()
    r.save(update_fields=['status', 'approved_by', 'approved_at'])
    return r


@transaction.atomic
def post(r, user):
    must(r.status == 'approved', 'Only an approved release is posted.')
    check(r)
    to = r.to_journal or r.journal.release_to
    bal = S.balance(r.journal.account, r.date)
    must(r.amount <= bal, f'{r.journal} holds {bal:,.2f} on {r.date:%d/%m/%Y} – less than the release.', 'amount')
    p = Payment.objects.create(kind='transfer', date=r.date, journal=r.journal, to_journal=to, method='transfer', amount=r.amount,
                               reference=(r.number or r.certificate_ref or 'Escrow release')[:80], created_by=user)
    S.post_payment(p, user)
    r.payment, r.status, r.to_journal = p, 'posted', to
    r.save(update_fields=['payment', 'status', 'to_journal'])
    return r


# ------------------------------------------------------------------ (#228) company cards
def card_accounts():
    return Journal.objects.filter(account_kind='card', is_active=True).exclude(account__isnull=True).select_related('account', 'card_holder')


def _employee_dim():
    T = dj.get_model('ZeoLedger', 'DimensionType')
    t = T.objects.filter(source='employee').order_by('id').first()
    return t.code if t else ''


def card_spend(d0, d1):
    """per card, month, expense account and card holder (the employee dimension of the line, else the holder of the card): what was spent"""
    emp = _employee_dim()
    try:
        vat_in = S.account('vat_in').pk
    except Exception:   # noqa: BLE001
        vat_in = None
    out = defaultdict(lambda: D0)
    from zeo.appkit.engine import unscoped as _uns
    for j in _uns(lambda: list(card_accounts()))():   # v1.106.13 (B12-09) every card – the expense line decides the branch
        # v1.106.13 (QA 12, B12-09): the card's payments of every branch – the branch of the EXPENSE line decides (below). Before, a card paid
        # from one branch for another branch's expense was in neither (10,249.92 for the company, 10,100.00 for the branches together)
        ents = _uns(lambda: list(EntryLine.objects.filter(posted=True, account=j.account, credit__gt=0, date__gte=d0, date__lte=d1)
                                 .values_list('entry_id', flat=True)))()
        for ln in EntryLine.objects.filter(entry_id__in=list(ents)).exclude(account=j.account).select_related('account'):
            if ln.account.type not in ('expense', 'asset') or ln.account.control or ln.account_id == vat_in or not (ln.debit or 0):
                continue
            holder = str((ln.dims or {}).get(emp) or '') if emp else ''
            holder = holder or (str(j.card_holder) if j.card_holder_id else '')
            out[(j.pk, str(j), ln.date.strftime('%Y-%m'), f'{ln.account.code} {ln.account.name}', holder)] += r2(ln.debit)
    return [{'card': k[1], 'journal_id': k[0], 'month': k[2], 'account': k[3], 'holder': k[4], 'amount': v} for k, v in sorted(out.items(), key=lambda x: x[0][1:])]
