"""v1.83.2.4 multi-currency (#153, #154): currencies and rate types (daily UAE Central Bank, month average, month end, budget, customs); each ledger
line in its own currency, the company currency and – when set – a reporting currency; month-end revaluation of open invoices and bills, foreign
bank accounts and other foreign-currency accounts at the closing (else daily) rate, reversed the next day; customers' and suppliers' currencies
(default, also allowed, "currency fixed") checked here and in Sales and Purchase; a draft document's currency changed with its prices converted or
kept; the rate locked when it posts and typed only by the finance manager when the set-up says so; documents settled in another currency; the
ageing in both currencies tied to the ledger. VAT stays in AED: converted at the Central Bank rate of the date of supply (Decree-Law 8/2017
Art. 69) and shown in AED with the rate on the tax invoice (Executive Regulation Art. 59(1)(k))."""
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from . import services as S
from .models import Document, DocumentLine, EntryLine, GLAccount, Journal, PartnerCurrency

D0 = Decimal(0)
must, r2 = S.must, S.r2


def reval_type():
    return S.settings().reval_rate_type or 'closing'


# ------------------------------------------------------------------ revaluation
def revalue_lines(on):
    """what the month-end revaluation would post: [{what, ref, account, partner, currency, amount_currency, booked, revalued, difference}]"""
    base = S.base_currency()
    rt = reval_type()
    out = []
    for doc in Document.objects.filter(status__in=('posted', 'part_paid')).exclude(currency='').exclude(currency=base).filter(date__lte=on).select_related('partner'):
        new_rate = S.fx(doc.currency, on, rt)
        ctl = S.account('receivable' if doc.sale else 'payable')
        sg = S.doc_sign(doc) * (1 if doc.sale else -1)   # as the ledger has it: receivables debit (+), payables credit (−)
        done = EntryLine.objects.filter(posted=True, entry__source='fx', doc=doc, account=ctl, date__lte=on).aggregate(d=Sum('debit'), c=Sum('credit'))
        booked = r2(r2(doc.balance * (doc.rate or 1)) * sg + (done['d'] or D0) - (done['c'] or D0))   # with a revaluation already posted at the date
        new = r2(r2(doc.balance * new_rate) * sg)
        diff = r2(new - booked)
        if diff:
            out.append({'what': doc.get_kind_display(), 'ref': doc.number, 'account': ctl, 'partner': doc.partner, 'doc': doc,
                        'currency': doc.currency, 'amount_currency': r2(doc.balance * sg), 'booked': booked, 'revalued': new, 'difference': diff,
                        'rate': new_rate, 'sale': doc.sale})
    banks = set()
    for j in Journal.objects.filter(kind__in=('bank', 'cash'), is_active=True).exclude(currency='').exclude(currency=base).exclude(account__isnull=True):
        banks.add(j.account_id)
        fc = S.lines(None, on).filter(account=j.account).aggregate(s=Sum('amount_currency'))['s'] or D0
        book = S.balance(j.account, on)
        rate = S.fx(j.currency, on, rt)
        new = r2(Decimal(fc) * rate)
        if new - book:
            out.append({'what': 'Bank account', 'ref': j.code, 'account': j.account, 'partner': None, 'currency': j.currency, 'amount_currency': r2(fc),
                        'booked': book, 'revalued': new, 'difference': r2(new - book), 'rate': rate})
    for a in GLAccount.objects.exclude(currency='').exclude(currency=base).exclude(pk__in=banks).exclude(control__in=('receivable', 'payable')).filter(is_heading=False):
        fc = S.lines(None, on).filter(account=a).aggregate(s=Sum('amount_currency'))['s'] or D0
        book = S.balance(a, on)
        if not fc and not book:
            continue
        rate = S.fx(a.currency, on, rt)
        new = r2(Decimal(fc) * rate)
        if new - book:
            out.append({'what': 'Account in a foreign currency', 'ref': a.code, 'account': a, 'partner': None, 'currency': a.currency, 'amount_currency': r2(fc),
                        'booked': book, 'revalued': new, 'difference': r2(new - book), 'rate': rate})
    return out


@transaction.atomic
def revalue(on, user=None):
    """the unrealised exchange differences posted at the date and reversed the next day"""
    ls = []
    for x in revalue_lines(on):
        d = x['difference']
        gain = d > 0
        ls.append({'account': x['account'], 'debit': d if d > 0 else D0, 'credit': -d if d < 0 else D0, 'partner': x['partner'], 'doc': x.get('doc'),
                   'description': f'Revaluation {x["ref"]} {x["currency"]} {x["rate"]}'})
        ls.append({'account': S.account('fx_gain' if gain else 'fx_loss'), 'debit': D0 if gain else -d, 'credit': d if gain else D0,
                   'description': f'Revaluation {x["ref"]} {x["currency"]} {x["rate"]}'})
    if not ls:
        return None
    j = Journal.objects.filter(kind='fx').first() or Journal.objects.filter(kind='general').first()
    e = S.make_entry(j, on, ls, narration=f'Unrealised exchange revaluation at {on:%d/%m/%Y}', source='fx', user=user, manager=True)
    r = S.reverse_entry(e, on + timedelta(days=1), user, f'Reversal of the revaluation at {on:%d/%m/%Y}')
    return e, r


# ------------------------------------------------------------------ customers' and suppliers' currencies
def partner_rule(partner_id):
    pc = PartnerCurrency.objects.filter(partner_id=partner_id).first()
    if pc is None:
        return None
    allowed = {pc.currency.upper()} | ({x.strip().upper() for x in (pc.allowed or '').replace(';', ',').split(',') if x.strip()} if not pc.fixed else set())
    return {'currency': pc.currency.upper(), 'allowed': sorted(allowed), 'fixed': pc.fixed}


def currency_problem(partner_id, cur):
    """'' when the partner may deal in the currency (empty currency = the company currency)"""
    rule = partner_rule(partner_id)
    if rule is None:
        return ''
    cur = (cur or S.base_currency()).upper()
    if cur in rule['allowed']:
        return ''
    from django.apps import apps
    p = apps.get_model('ZeoMasters', 'Partner').objects.filter(pk=partner_id).first()
    if rule['fixed']:
        return f'{p} deals only in {rule["currency"]} (currency fixed).'
    return f'{p} deals in ' + ', '.join(rule['allowed']) + f' – not {cur}.'


def rate_problem(rate, cur, on, is_manager):
    """the set-up may keep the exchange rate to the day's rate for everyone but the finance manager"""
    if not rate or not cur or cur.upper() == S.base_currency() or S.settings().rate_rights != 'manager' or is_manager:
        return ''
    day = S.fx(cur, on)
    if r2(Decimal(rate) * 10000) != r2(day * 10000):
        return f'Only the finance manager types an exchange rate other than the day\'s rate ({day} on {on:%d/%m/%Y}).'
    return ''


@transaction.atomic
def change_currency(doc, new, how='convert'):
    """a draft document's currency changed: the prices converted at the rates of its date ('convert') or kept as they are ('keep')"""
    must(doc.status == 'draft', 'Only a draft is changed – the rate is fixed when the document posts.')
    base = S.base_currency()
    new = (new or base).strip().upper()
    # v1.106.8 fix (field check): any text was taken – a long one answered "A text is longer than its field allows"
    must(len(new) == 3 and new.isalpha(), 'Give the 3-letter currency code, e.g. USD or EUR.')
    old = (doc.currency or base).upper()
    must(new != old, f'The document is already in {new}.')
    pb = currency_problem(doc.partner_id, new)
    must(not pb, pb)
    if how == 'convert':
        f = S.fx(old, doc.date) / S.fx(new, doc.date)
        for ln in DocumentLine.objects.filter(doc=doc):
            ln.price = (Decimal(ln.price) * f).quantize(Decimal('0.000001'))
            ln.save(update_fields=['price'])
    doc.currency = '' if new == base else new
    doc.rate = None
    doc.save(update_fields=['currency', 'rate'])
    S.calc_doc(doc)
    return doc


# ------------------------------------------------------------------ the ageing in both currencies, tied to the ledger
def ageing_fx(on, sale=True, branch=None):   # v1.105.3 branch: one branch or several
    """per customer (supplier) and currency: what is open in that currency, in the company currency as booked and at today's rate, the unrealised
    difference; and the tie of the booked amounts (less the cheques held) to the control account"""
    rt = reval_type()
    rows = []
    tot_booked = D0
    for g in S.open_items(on, sale, include_pdc=True, in_currency=True, branch=branch):
        cur = g['currency']
        booked = r2(sum((x['open'] for x in g['items']), D0) - sum((x['amount'] for x in g['pdc']), D0))
        fc = r2(sum((x['open_currency'] for x in g['items']), D0) - g['pdc_total'])
        rate = S.fx(cur, on, rt)
        today_ = r2(fc * rate)
        b = {'0-30': D0, '31-60': D0, '61-90': D0, '90+': D0}
        for x in g['items']:
            dd = x['days']
            k = '0-30' if dd <= 30 else '31-60' if dd <= 60 else '61-90' if dd <= 90 else '90+'
            b[k] += x['open_currency']
        rows.append({'partner': g['partner'], 'currency': cur, 'open_currency': fc, 'booked': booked, 'rate': rate, 'today': today_,
                     'unrealised': r2((today_ - booked) * (1 if sale else -1)), **{k: r2(v) for k, v in b.items()}})
        tot_booked += booked
    ctl = S.account('receivable' if sale else 'payable')
    agg_ = lambda q: r2((q.aggregate(d=Sum('debit'))['d'] or D0) - (q.aggregate(c=Sum('credit'))['c'] or D0))   # noqa: E731
    gl = S.balance(ctl, on) if S.branch_ids(branch) is None else agg_(S.lines(None, on, branch=branch).filter(account=ctl))
    if not sale:
        tot_booked = -tot_booked   # the payables as the ledger has them (credit)
    agg = lambda q: r2((q.aggregate(d=Sum('debit'))['d'] or D0) - (q.aggregate(c=Sum('credit'))['c'] or D0))   # noqa: E731
    reval = agg(S.lines(None, on, branch=branch).filter(entry__source='fx', account=ctl))
    # entries on the control account that are not invoices, notes, receipts or payments (a journal to a partner) – not open items, shown apart
    other = agg(S.lines(None, on, branch=branch).filter(account=ctl).exclude(entry__source__in=('invoice', 'payment', 'fx')))
    return rows, {'booked': r2(tot_booked), 'gl': gl, 'revaluation': reval, 'journals': other, 'difference': r2(gl - reval - other - tot_booked)}


# ------------------------------------------------------------------ the reporting currency
@transaction.atomic
def fill_reporting(upto=None):
    """the reporting-currency amounts of the lines posted before the reporting currency was chosen"""
    n = 0
    from .models import Entry
    for e in Entry.objects.filter(status__in=('posted', 'reversed')).filter(lines__amount_reporting=0).distinct():
        if upto and e.date > upto:
            continue
        S._reporting_amounts(e)
        n += 1
    return n


def tb_reporting(on):
    """the trial balance in the reporting currency: each line at its entry's rate (so it balances), against the company currency"""
    rc = (S.settings().reporting_currency or '').upper()
    must(rc, 'Choose the reporting currency in the set-up.')
    out = []
    q = S.lines(None, on).values('account_id', 'account__code', 'account__name', 'account__type').annotate(d=Sum('debit'), c=Sum('credit'), rp=Sum('amount_reporting'))
    for r in q.order_by('account__code'):
        b = r2((r['d'] or 0) - (r['c'] or 0))
        if b or r['rp']:
            out.append({'code': r['account__code'], 'name': r['account__name'], 'type': r['account__type'], 'base': b, 'reporting': r2(r['rp'] or 0),
                        'at_today': S.to_reporting(b, on)})
    return rc, out
