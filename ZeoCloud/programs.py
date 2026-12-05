"""v1.107.0 Refer & Earn and the Partner Program (SOP of 4 December 2026).

One source per customer: a partner deal registration (or a partner code) beats a referral code; between two codes the first wins.
A referral pays once – a share of the first year's paid subscription, capped; a partner earns on every paid invoice, the first-year
rate in the first 12 months from the first paid invoice and the renewal rate after. An earning waits `wait_days` after the invoice was
paid (refund window), then is ready for the monthly statement. A void invoice cancels its waiting earnings and claws back paid ones.
All rates live in the console (CloudSettings.program) over DEFAULTS."""
import logging
import re
import secrets
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from zeo.tz import today as _today

log = logging.getLogger(__name__)

DEFAULTS = {
    'referral_rate': 10, 'referral_cap': 5000, 'customer_discount': 10, 'attribution_days': 90, 'wait_days': 30, 'payout_min': 200,
    'deal_days': 90, 'exit_days': 90, 'currency': 'AED',
    'tiers': {'registered': {'first': 20, 'renewal': 10, 'customers': 0, 'revenue': 0},
              'silver': {'first': 25, 'renewal': 15, 'customers': 5, 'revenue': 50000},
              'gold': {'first': 30, 'renewal': 20, 'customers': 15, 'revenue': 150000}},
}
FREE_MAIL = {'gmail.com', 'yahoo.com', 'hotmail.com', 'outlook.com', 'live.com', 'icloud.com', 'aol.com', 'proton.me', 'protonmail.com',
             'yandex.com', 'mail.com', 'msn.com', 'gmx.com', 'zoho.com', 'rediffmail.com'}
D2 = Decimal('0.01')


def conf():
    from .approvals import conf as c
    return c()


def rates():
    """the console's rates over the defaults (tiers merged one level down)"""
    have = dict(getattr(conf(), 'program', None) or {})
    out = {k: v for k, v in DEFAULTS.items() if k != 'tiers'}
    out.update({k: v for k, v in have.items() if k in out})
    tiers = {k: dict(v) for k, v in DEFAULTS['tiers'].items()}
    for k, v in (have.get('tiers') or {}).items():
        if k in tiers and isinstance(v, dict):
            tiers[k].update({kk: vv for kk, vv in v.items() if kk in tiers[k]})
    out['tiers'] = tiers
    return out


def q2(x):
    return Decimal(str(x)).quantize(D2, rounding=ROUND_HALF_UP)


def new_code(name, model):
    """a short, readable, unique code: the first letters of the name + 2 digits (FAISAL10, ADEPT42)"""
    base = re.sub(r'[^A-Z]', '', (name or 'ZEO').upper())[:8] or 'ZEO'
    for _ in range(50):
        c = f'{base}{secrets.randbelow(90) + 10}'
        if not model.objects.filter(code=c).exists():
            return c
    return f'{base}{secrets.token_hex(3).upper()}'


def domain_of(email):
    d = (email or '').rsplit('@', 1)[-1].strip().lower()
    return '' if d in FREE_MAIL else d


def _digits(p):
    return re.sub(r'\D', '', p or '')[-9:]


# ------------------------------------------------------------------ attribution (at the sign-up, or by Adept in the console)
def find_code(code):
    """(referrer, partner) for a code typed or carried by ?ref= – an inactive referrer or a partner not approved is no code"""
    from .models import Partner, Referrer
    c = (code or '').strip().upper()[:30]
    if not c:
        return None, None
    p = Partner.objects.filter(code__iexact=c, state='approved').first()
    if p:
        return None, p
    r = Referrer.objects.filter(code__iexact=c, active=True).first()
    return r, None


def deal_for(acc):
    """a confirmed, unexpired deal registration that matches the new account (e-mail domain, e-mail, trade licence, name)"""
    from .models import DealRegistration
    today = _today()
    qs = DealRegistration.objects.filter(state='confirmed').filter(Q(expires__isnull=True) | Q(expires__gte=today), account__isnull=True)
    dom = domain_of(acc.owner_email)
    cond = Q(email__iexact=acc.owner_email)
    if dom:
        cond |= Q(domain__iexact=dom)
    if acc.trn:
        cond |= Q(trade_licence__iexact=acc.trn)
    cond |= Q(company_name__iexact=acc.name.strip())
    return qs.filter(cond).order_by('decided_at', 'created_at').first()


def flags_for(acc):
    """words for the console when the customer looks like the referrer (self-referral)"""
    out = []
    r = acc.referrer
    if r is None:
        return out
    if r.email.lower() == (acc.owner_email or '').lower():
        out.append('Same e-mail as the referrer')
    if domain_of(r.email) and domain_of(r.email) == domain_of(acc.owner_email):
        out.append('Same e-mail domain as the referrer')
    if _digits(r.mobile) and _digits(r.mobile) == _digits(acc.contact_phone):
        out.append('Same phone as the referrer')
    if r.company and r.company.strip().lower() == acc.name.strip().lower():
        out.append('Same company name as the referrer')
    if r.user_id and acc.owner_id == r.user_id:
        out.append('The referrer is the owner')
    return out


def attach(acc, code='', by=None, force=False):
    """at the sign-up: a matching partner deal wins; else the code. Returns 'partner' | 'referrer' | '' (nothing)."""
    from . import services as S
    if (acc.partner_id or acc.referrer_id) and not force:
        return ''
    deal = deal_for(acc)
    if deal is not None:
        acc.partner, acc.referrer, acc.ref_code, acc.ref_at = deal.partner, None, deal.partner.code, timezone.now()
        acc.save(update_fields=['partner', 'referrer', 'ref_code', 'ref_at'])
        deal.account, deal.state = acc, 'won'
        deal.save(update_fields=['account', 'state'])
        S.event(acc, 'program', f'Partner of record: {deal.partner.name} (registered deal)', by)
        return 'partner'
    ref, partner = find_code(code)
    if partner is not None:
        acc.partner, acc.ref_code, acc.ref_at = partner, partner.code, timezone.now()
        acc.save(update_fields=['partner', 'ref_code', 'ref_at'])
        S.event(acc, 'program', f'Partner of record: {partner.name} (code {partner.code})', by)
        return 'partner'
    if ref is not None:
        acc.referrer, acc.ref_code, acc.ref_at = ref, ref.code, timezone.now()
        acc.save(update_fields=['referrer', 'ref_code', 'ref_at'])
        fl = flags_for(acc)
        S.event(acc, 'program', f'Referred by {ref.name} (code {ref.code})' + (f' – check: {", ".join(fl)}' if fl else ''), by)
        return 'referrer'
    return ''


# ------------------------------------------------------------------ earnings
def _first_paid(acc):
    from .models import Invoice
    return Invoice.objects.filter(account=acc, state='paid').exclude(paid_on__isnull=True).order_by('paid_on', 'id').values_list('paid_on', flat=True).first()


def on_invoice_paid(inv, by=None):
    """the earnings of a paid invoice (once per invoice); called by services.mark_paid"""
    from .models import Earning
    try:
        acc = inv.account
        if not (acc.referrer_id or acc.partner_id) or Earning.objects.filter(invoice=inv).exclude(kind='clawback').exists():
            return []
        R = rates()
        base = q2(inv.amount or 0)
        if base <= 0:
            return []
        first = _first_paid(acc) or inv.paid_on or _today()
        paid_on = inv.paid_on or _today()
        in_first_year = paid_on < first + timedelta(days=365)
        ready = paid_on + timedelta(days=int(R['wait_days']))
        out = []
        with transaction.atomic():
            if acc.partner_id:
                p = acc.partner
                t = R['tiers'].get(p.tier) or R['tiers']['registered']
                rate = Decimal(str(t['first'] if in_first_year else t['renewal']))
                out.append(Earning.objects.create(partner=p, account=acc, invoice=inv, kind='first_year' if in_first_year else 'renewal', base=base,
                                                  rate=rate, amount=q2(base * rate / 100), currency=inv.currency, ready_on=ready,
                                                  note=f'{p.get_tier_display()} tier'))
            elif acc.referrer_id and in_first_year:
                rate = Decimal(str(R['referral_rate']))
                cap = Decimal(str(R['referral_cap'] or 0))
                had = Earning.objects.filter(account=acc, referrer=acc.referrer).exclude(state='cancelled').aggregate(s=Sum('amount'))['s'] or Decimal(0)
                amt = q2(base * rate / 100)
                note = ''
                if cap and had + amt > cap:
                    amt, note = max(q2(cap - had), Decimal(0)), f'capped at {cap}'
                if amt > 0:
                    out.append(Earning.objects.create(referrer=acc.referrer, account=acc, invoice=inv, kind='referral', base=base, rate=rate,
                                                      amount=amt, currency=inv.currency, ready_on=ready, note=note))
        from . import services as S
        for e in out:
            S.event(acc, 'program', f'{e.get_kind_display()}: {e.amount} {e.currency} on invoice {inv.number} (ready {e.ready_on})', by)
        return out
    except Exception:   # noqa: BLE001 – a paid invoice stays paid; the earning can be added again from the console
        log.exception('earnings of invoice %s', getattr(inv, 'pk', '?'))
        return []


def on_invoice_void(inv, by=None, note='Invoice void / refunded'):
    """refund or cancellation: waiting / ready earnings cancelled, paid ones clawed back (a negative line on the next statement)"""
    from .models import Earning
    out = []
    for e in Earning.objects.filter(invoice=inv).exclude(kind='clawback'):
        if e.state in ('waiting', 'ready'):
            e.state, e.note = 'cancelled', (note + (' · ' + e.note if e.note else ''))[:300]
            e.save(update_fields=['state', 'note'])
            out.append(e)
        elif e.state == 'paid' and not Earning.objects.filter(invoice=inv, kind='clawback', referrer=e.referrer, partner=e.partner).exists():
            out.append(Earning.objects.create(referrer=e.referrer, partner=e.partner, account=e.account, invoice=inv, kind='clawback', base=e.base,
                                              rate=e.rate, amount=-e.amount, currency=e.currency, state='ready', ready_on=_today(), note=note[:300]))
    return out


def refresh():
    """waiting earnings whose refund window passed → ready"""
    from .models import Earning
    return Earning.objects.filter(state='waiting', ready_on__lte=_today()).update(state='ready')


def payee_key(e):
    return f'p{e.partner_id}' if e.partner_id else f'r{e.referrer_id}'


def statements():
    """the ready lines by payee: [{key, kind, id, name, email, payout_details, lines, total, below_min}]"""
    from .models import Earning
    refresh()
    R = rates()
    groups = {}
    for e in Earning.objects.filter(state='ready').select_related('account', 'invoice', 'partner', 'referrer').order_by('created_at'):
        k = payee_key(e)
        who = e.partner or e.referrer
        g = groups.setdefault(k, {'key': k, 'kind': 'partner' if e.partner_id else 'referrer', 'id': who.pk, 'name': who.name, 'email': who.email,
                                  'payout_details': who.payout_details, 'vat_trn': who.vat_trn, 'lines': [], 'total': Decimal(0),
                                  'currency': e.currency})
        g['lines'].append(line_json(e))
        g['total'] += e.amount
    out = []
    for g in groups.values():
        g['below_min'] = g['total'] < Decimal(str(R['payout_min']))
        g['total'] = str(q2(g['total']))
        out.append(g)
    return sorted(out, key=lambda g: g['name'].lower())


def line_json(e):
    return {'id': e.pk, 'kind': e.kind, 'kind_label': e.get_kind_display(), 'customer': e.account.name, 'account': e.account_id,
            'invoice': e.invoice.number if e.invoice_id else '', 'paid_on': e.invoice.paid_on.isoformat() if e.invoice_id and e.invoice.paid_on else None,
            'base': str(e.base), 'rate': str(e.rate), 'amount': str(e.amount), 'currency': e.currency, 'state': e.state,
            'state_label': e.get_state_display(), 'ready_on': e.ready_on.isoformat() if e.ready_on else None,
            'paid_out_on': e.paid_on.isoformat() if e.paid_on else None, 'pay_ref': e.pay_ref, 'note': e.note}


def mark_lines_paid(ids, paid_on, ref, by=None):
    from .models import Earning
    n = Earning.objects.filter(pk__in=ids, state='ready').update(state='paid', paid_on=paid_on, pay_ref=(ref or '')[:80])
    return n


# ------------------------------------------------------------------ partner tiers
def partner_stats(p):
    """active paid customers and the last 12 months' paid subscriptions of a partner's customers"""
    from .models import Invoice
    today = _today()
    accs = p.accounts.exclude(state='cancelled')
    active = accs.filter(state='active').count()
    rev = Invoice.objects.filter(account__partner=p, state='paid', paid_on__gte=today - timedelta(days=365)).aggregate(s=Sum('amount'))['s'] or 0
    return {'customers': accs.count(), 'active_paid': active, 'revenue_12m': str(q2(rev))}


def tier_for(stats):
    T = rates()['tiers']
    rev = Decimal(stats['revenue_12m'])
    for k in ('gold', 'silver'):
        if stats['active_paid'] >= T[k]['customers'] or rev >= Decimal(str(T[k]['revenue'])):
            return k
    return 'registered'
