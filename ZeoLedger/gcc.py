"""v1.97.0 GCC tax package (#232 – #234).

  * VAT returns of Saudi Arabia (ZATCA form, boxes 1 – 16), Bahrain (NBR form, boxes 1 – 17) and Oman (Tax Authority form, 1(a) – 7(c)) from the
    posted ledger lines, by the treatment of each VAT code (standard, zero rated, export, exempt, reverse charge, imports).
      Saudi Arabia – VAT Implementing Regulations (ZATCA): the return lists the basic-rate and zero-rated supplies and their output tax, the goods and
      services received and the deductible input tax, reverse-charge supplies, imports, exempt supplies, adjustments and corrections; filed by the
      last day of the month after the period – monthly above SAR 40 million of taxable supplies, else quarterly.
      Bahrain – NBR VAT return form (boxes 1 – 12 sales and purchases, 15 corrections up to BHD 5,000, 17 net VAT due); filed by the last day of the
      month after the period (monthly above BHD 3 million, else quarterly).
      Oman – Tax Authority VAT Taxpayer Guide (VAT return filing) and VAT Law Art. 72: the return within 30 days after the end of the period.
  * Zakat (Saudi Arabia) – Executive Regulations for the Collection of Zakat (ZATCA): 2.5 % of the zakat base for a Hijri year, adjusted by the days
    of a Gregorian year (2.5 % ÷ 354 × days); base = additions (equity, non-current liabilities, provisions, adjusted less book profit) less the
    deductions (net fixed and intangible assets, investments …); never below the adjusted net profit; return and payment within 120 days of the year end.
  * Domestic minimum top-up tax (Pillar Two – OECD GloBE Model Rules, in force in the UAE, Bahrain, Oman, Qatar and Kuwait from 2025) for groups with
    EUR 750 million revenue in 2 of the 4 years before: top-up % = 15 % − effective tax rate on the GloBE income less the substance-based income
    exclusion (payroll and tangible assets, transition rates Art. 9.2).
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Q, Sum

from . import services as S
from .models import EntryLine, GLAccount, Tax

D0 = Decimal(0)
r2 = S.r2

KSA_BOXES = (('1', 'Standard rated sales'), ('2', 'Private healthcare / private education / first house sales to citizens'), ('3', 'Zero rated domestic sales'),
             ('4', 'Exports'), ('5', 'Exempt sales'), ('6', 'Total sales'), ('7', 'Standard rated domestic purchases'), ('8', 'Imports subject to VAT paid at customs'),
             ('9', 'Imports subject to VAT accounted for through reverse charge'), ('10', 'Zero rated purchases'), ('11', 'Exempt purchases'), ('12', 'Total purchases'),
             ('13', 'Total VAT due for the current period'), ('14', 'Corrections from previous periods (between SAR ±5,000)'), ('15', 'VAT credit carried forward from previous periods'),
             ('16', 'Net VAT due (or claimed)'))
BH_BOXES = (('1', 'Standard rated sales'), ('2', 'Sales to registered taxpayers in other GCC states'), ('3', 'Sales subject to domestic reverse charge'),
            ('4', 'Zero rated domestic sales'), ('5', 'Exports'), ('6', 'Exempt sales'), ('7', 'Total sales'), ('8', 'Standard rated domestic purchases'),
            ('9', 'Imports subject to VAT paid at customs or deferred'), ('10', 'Imports subject to VAT accounted for through reverse charge'),
            ('11', 'Purchases subject to domestic reverse charge'), ('12', 'Purchases from non-registered suppliers, zero rated / exempt purchases'), ('13', 'Total purchases'),
            ('14', 'Total VAT due for the current period'), ('15', 'Corrections from previous periods (between BHD ±5,000)'), ('16', 'VAT credit carried forward from previous periods'),
            ('17', 'Net VAT due (or reclaimed)'))
OM_BOXES = (('1a', 'Supplies of goods / services taxed at 5 %'), ('1b', 'Supplies of goods / services taxed at 0 % (not exports)'), ('1c', 'Exempt supplies'),
            ('1d', 'Goods – reverse charge to GCC recipients (not active)'), ('1e', 'Services – reverse charge to GCC recipients (not active)'),
            ('1f', 'Profit margin scheme'), ('2a', 'Purchases from the GCC under reverse charge (not active)'),
            ('2b', 'Purchases from outside the GCC under reverse charge'), ('3a', 'Exports (zero rated)'), ('4a', 'Imports of goods – postponed VAT'),
            ('4b', 'Total goods imported (not in 4a)'), ('5a', 'Total VAT due'), ('5b', 'Adjustments of VAT due'), ('6a', 'Purchases (except imports of goods)'),
            ('6b', 'Imports of goods'), ('6c', 'VAT on fixed assets acquired'), ('6d', 'Adjustments of input VAT'), ('7a', 'Total VAT due (5a + 5b)'),
            ('7b', 'Total input VAT (6a – 6d)'), ('7c', 'Net VAT payable (or refundable)'))
FORMS = {'SA': KSA_BOXES, 'BH': BH_BOXES, 'OM': OM_BOXES}


def _classes(start, end):
    """{(use, treatment, export): {'base': …, 'vat': …, 'rc_due': …}} from the posted lines of the period"""
    out = {}

    def slot(t):
        k = (t.use, t.treatment, bool(t.export))
        return out.setdefault(k, {'base': D0, 'vat': D0, 'rc_due': D0})
    taxes = {t.pk: t for t in Tax.objects.all()}
    qs = S.lines(start, end).exclude(tax__isnull=True)
    for r in qs.filter(tax_base__isnull=False).values('tax_id').annotate(s=Sum('tax_base')):
        slot(taxes[r['tax_id']])['base'] += r['s'] or D0
    for r in qs.filter(tax_base__isnull=True).values('tax_id', 'vat_box').annotate(d=Sum('debit'), c=Sum('credit')):
        t = taxes[r['tax_id']]
        d, c = r['d'] or D0, r['c'] or D0
        if t.use == 'sale':
            slot(t)['vat'] += c - d
        elif r['vat_box'] in ('3', '6'):   # reverse charge: the VAT due side
            slot(t)['rc_due'] += c - d
        else:
            slot(t)['vat'] += d - c
    return out


def _get(cls, use, tr, export=None, field='base'):
    return sum((v[field] for (u, t, e), v in cls.items() if u == use and t in tr and (export is None or e == export)), D0)


def vat_return(form, start, end, adjustments=None):
    """the boxes of the Saudi, Bahraini or Omani VAT return → ([{box, label, amount, vat, adjustment}], net VAT due)"""
    S.must(form in FORMS, 'Choose Saudi Arabia, Bahrain or Oman.')
    cls = _classes(start, end)
    adj = adjustments or {}
    b = {k: {'amount': D0, 'vat': D0, 'adjustment': D0} for k, _ in FORMS[form]}

    def put(k, use, tr, export=None):
        b[k]['amount'] += _get(cls, use, tr, export)
        b[k]['vat'] += _get(cls, use, tr, export, 'vat')
    rc_due = _get(cls, 'purchase', ('RC',), None, 'rc_due')
    im_due = _get(cls, 'purchase', ('IM',), None, 'rc_due')
    for k, v in adj.items():
        if k in b:
            b[k]['adjustment'] += Decimal(str(v.get('vat', 0) or 0))
            b[k]['amount'] += Decimal(str(v.get('amount', 0) or 0))
    if form == 'SA':
        put('1', 'sale', ('SR',)); put('3', 'sale', ('ZR',), False); put('4', 'sale', ('ZR',), True); put('5', 'sale', ('EX',))
        put('7', 'purchase', ('SR', 'BL')); put('8', 'purchase', ('IM',)); put('9', 'purchase', ('RC',)); put('10', 'purchase', ('ZR',)); put('11', 'purchase', ('EX',))
        for tot, keys in (('6', ('1', '2', '3', '4', '5')), ('12', ('7', '8', '9', '10', '11'))):
            for f in ('amount', 'vat', 'adjustment'):
                b[tot][f] = sum((b[k][f] for k in keys), D0)
        # the reverse charge is VAT due as well as input VAT (box 9): it is added to the VAT due, so it nets to nothing when fully recoverable
        due = b['6']['vat'] + b['6']['adjustment'] + rc_due + im_due - (b['12']['vat'] + b['12']['adjustment'])
        b['13']['vat'] = r2(due)
        net = due + b['14']['adjustment'] - b['15']['adjustment']
        b['16']['vat'] = r2(net)
    elif form == 'BH':
        put('1', 'sale', ('SR',)); put('4', 'sale', ('ZR',), False); put('5', 'sale', ('ZR',), True); put('6', 'sale', ('EX',))
        put('8', 'purchase', ('SR', 'BL')); put('9', 'purchase', ('IM',)); put('10', 'purchase', ('RC',)); put('12', 'purchase', ('ZR', 'EX'))
        for tot, keys in (('7', ('1', '2', '3', '4', '5', '6')), ('13', ('8', '9', '10', '11', '12'))):
            for f in ('amount', 'vat', 'adjustment'):
                b[tot][f] = sum((b[k][f] for k in keys), D0)
        due = b['7']['vat'] + b['7']['adjustment'] + rc_due + im_due - (b['13']['vat'] + b['13']['adjustment'])
        b['14']['vat'] = r2(due)
        net = due + b['15']['adjustment'] - b['16']['adjustment']
        b['17']['vat'] = r2(net)
    else:   # Oman
        put('1a', 'sale', ('SR',)); put('1b', 'sale', ('ZR',), False); put('1c', 'sale', ('EX',)); put('3a', 'sale', ('ZR',), True)
        b['2b']['amount'] += _get(cls, 'purchase', ('RC',)); b['2b']['vat'] += rc_due
        b['4a']['amount'] += _get(cls, 'purchase', ('IM',)); b['4a']['vat'] += im_due
        b['6a']['amount'] += _get(cls, 'purchase', ('SR', 'RC', 'BL', 'ZR', 'EX')); b['6a']['vat'] += _get(cls, 'purchase', ('SR', 'RC', 'BL'), None, 'vat')
        b['6b']['amount'] += _get(cls, 'purchase', ('IM',)); b['6b']['vat'] += _get(cls, 'purchase', ('IM',), None, 'vat')
        b['5a']['vat'] = b['1a']['vat'] + b['1f']['vat'] + b['2b']['vat'] + b['4a']['vat']
        b['7a']['vat'] = b['5a']['vat'] + b['5b']['adjustment'] + sum((b[k]['adjustment'] for k in ('1a', '1b', '1c', '1f', '2b', '3a', '4a')), D0)
        b['7b']['vat'] = sum((b[k]['vat'] + b[k]['adjustment'] for k in ('6a', '6b', '6c', '6d')), D0)
        net = b['7a']['vat'] - b['7b']['vat']
        b['7c']['vat'] = r2(net)
    for k in b:
        for f in ('amount', 'vat', 'adjustment'):
            b[k][f] = r2(b[k][f])
    return [{'box': k, 'label': lbl, **b[k]} for k, lbl in FORMS[form]], r2(net)


def due_date(form, end):
    """the filing deadline: Saudi Arabia and Bahrain the last day of the next month, Oman 30 days after the period"""
    if form == 'OM':
        return end + timedelta(days=30)
    nxt = (end.replace(day=1) + timedelta(days=32)).replace(day=1)
    return (nxt + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def ensure_codes(country):
    """the export and import codes of the GCC returns on a company set up before 1.97.0"""
    from .packs import PACKS
    key = {'SA': 'gcc_ksa', 'BH': 'gcc_bahrain', 'OM': 'gcc_oman'}.get(country)
    S.must(key, 'Saudi Arabia, Bahrain or Oman.')
    pfx = {'SA': 'KSA', 'BH': 'BH', 'OM': 'OM'}[country]
    made = 0
    for row in PACKS[key]['rows']['tax']:
        if Tax.objects.filter(code=row['code']).exists():
            continue
        acc = GLAccount.objects.filter(code=str(row.get('account', '')).split(':')[-1]).first() if row.get('account') else None
        rc = GLAccount.objects.filter(code=str(row.get('rc_account', '')).split(':')[-1]).first() if row.get('rc_account') else None
        Tax.objects.create(code=row['code'], name=row['name'], use=row['use'], treatment=row['treatment'], rate=row['rate'], account=acc, rc_account=rc,
                           export=bool(row.get('export')))
        made += 1
    Tax.objects.filter(code=f'{pfx}-EXP').update(export=True)
    return made


# ------------------------------------------------------------------ Zakat
HIJRI_DAYS = 354


def zakat_rate(d0, d1):
    days = (d1 - d0).days + 1
    return Decimal('2.5') * days / HIJRI_DAYS


def _match(code, pats):
    return any(code.startswith(p.rstrip('*')) for p in pats)


def zakat(d0, d1, adjusted_profit=None, extra_add=D0, extra_deduct=D0):
    """the zakat base at the year end from the balance sheet accounts named in the set-up, the adjusted net profit and the zakat due"""
    st = S.settings()
    za = st.zakat_accounts or {}
    add_p, ded_p = za.get('add') or [], za.get('deduct') or []
    S.must(add_p or ded_p, 'Name the accounts added to and deducted from the zakat base (Accounting › Setup › Zakat accounts).')
    adds, deds = [], []
    for a in GLAccount.objects.filter(is_heading=False).order_by('code'):
        if not (_match(a.code, add_p) or _match(a.code, ded_p)):
            continue
        bal = S.balance(a, d1)
        if _match(a.code, add_p):   # equity and liabilities: credit balances
            adds.append({'account': f'{a.code} {a.name}', 'amount': r2(-bal)})
        else:
            deds.append({'account': f'{a.code} {a.name}', 'amount': r2(bal)})
    book = r2(S.profit_and_loss(d0, d1)['net'])
    adj_profit = r2(Decimal(str(adjusted_profit))) if adjusted_profit not in (None, '') else book
    # the year's book profit is not yet in the equity accounts (closed at the year end) – added, then the adjustments to the adjusted profit
    add_total = sum((x['amount'] for x in adds), D0) + book + (adj_profit - book) + Decimal(str(extra_add or 0))
    ded_total = sum((x['amount'] for x in deds), D0) + Decimal(str(extra_deduct or 0))
    base = add_total - ded_total
    floor_used = False
    if base < adj_profit:   # the minimum: the zakat base is not below the adjusted net profit
        base, floor_used = adj_profit, True
    rate = zakat_rate(d0, d1)
    due = r2(max(base, D0) * rate / 100)
    return {'additions': adds, 'deductions': deds, 'book_profit': book, 'adjusted_profit': adj_profit, 'additions_total': r2(add_total),
            'deductions_total': r2(ded_total), 'base': r2(base), 'floor_used': floor_used, 'rate': rate.quantize(Decimal('0.0001')), 'zakat': due,
            'file_by': d1 + timedelta(days=120)}


def post_zakat(d0, d1, user=None, **kw):
    """the zakat of the year as a journal: Dr zakat expense / Cr zakat payable (accounts of the set-up)"""
    z = zakat(d0, d1, **kw)
    za = S.settings().zakat_accounts or {}
    exp = GLAccount.objects.filter(code=za.get('expense', '')).first()
    pay = GLAccount.objects.filter(code=za.get('payable', '')).first()
    S.must(exp is not None and pay is not None, 'Name the zakat expense and zakat payable accounts (Zakat accounts: "expense", "payable").')
    S.must(z['zakat'] > 0, 'No zakat is due.')
    from .models import Journal
    j = Journal.objects.filter(kind='general').order_by('id').first()
    e = S.make_entry(j, d1, [{'account': exp, 'debit': z['zakat'], 'description': f'Zakat {d0:%d/%m/%Y} – {d1:%d/%m/%Y}'},
                             {'account': pay, 'credit': z['zakat'], 'description': 'Zakat payable to ZATCA'}],
                     narration=f'Zakat for the year ending {d1:%d/%m/%Y}', source='closing', user=user, manager=True)
    return z, e


# ------------------------------------------------------------------ domestic minimum top-up tax (Pillar Two)
MIN_RATE = Decimal(15)
SBIE = {2023: (10, 8), 2024: (Decimal('9.8'), Decimal('7.8')), 2025: (Decimal('9.6'), Decimal('7.6')), 2026: (Decimal('9.4'), Decimal('7.4')),
        2027: (Decimal('9.2'), Decimal('7.2')), 2028: (9, 7), 2029: (Decimal('8.2'), Decimal('6.6')), 2030: (Decimal('7.4'), Decimal('6.2')),
        2031: (Decimal('6.6'), Decimal('5.8')), 2032: (Decimal('5.8'), Decimal('5.4'))}
DMTT = {'AE': 'In force for financial years from 1 January 2025 (Ministry of Finance)', 'BH': 'In force from 1 January 2025',
        'OM': 'In force from 1 January 2025', 'QA': 'In force from 1 January 2025', 'KW': 'In force from 1 January 2025',
        'SA': 'Not in force – check ZATCA before use'}
CIT = {'AE': ('9 % above AED 375,000 (corporate tax)', Decimal(9)), 'SA': ('20 % on the share of non-Saudi owners (income tax); zakat on the Saudi / GCC share', Decimal(20)),
       'BH': ('None (46 % on oil and gas only); the minimum top-up tax for large groups', D0), 'OM': ('15 % (3 % for qualifying small companies)', Decimal(15)),
       'QA': ('10 % on the share of non-Qatari owners', Decimal(10)), 'KW': ('15 % on foreign-owned entities; the minimum top-up tax for large groups', Decimal(15))}


def top_up(year, globe_income, covered_taxes, payroll=D0, tangible=D0, revenue_eur=D0, prior_qdmtt=D0):
    """the jurisdiction's top-up tax: ETR, the substance-based income exclusion, the excess profit and the tax"""
    gi, ct = Decimal(str(globe_income or 0)), Decimal(str(covered_taxes or 0))
    pr, tg = SBIE.get(int(year), (5, 5)) if int(year) <= 2032 else (5, 5)
    sbie = r2(Decimal(str(payroll or 0)) * Decimal(pr) / 100 + Decimal(str(tangible or 0)) * Decimal(tg) / 100)
    in_scope = Decimal(str(revenue_eur or 0)) >= Decimal(750_000_000)
    if gi <= 0:
        return {'in_scope': in_scope, 'etr': None, 'top_up_pct': D0, 'sbie': sbie, 'excess': D0, 'top_up': D0, 'payroll_pct': pr, 'tangible_pct': tg}
    etr = ct * 100 / gi
    pct = max(D0, MIN_RATE - etr)
    excess = max(D0, gi - sbie)
    tax = r2(excess * pct / 100 - Decimal(str(prior_qdmtt or 0)))
    return {'in_scope': in_scope, 'etr': etr.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP'), 'top_up_pct': pct.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP'), 'sbie': sbie, 'excess': r2(excess),
            'top_up': max(D0, tax) if in_scope else D0, 'payroll_pct': pr, 'tangible_pct': tg}


def cit_estimate(country, profit):
    """the corporate / income tax of the other GCC countries at their standard rate (UAE: the 9 % corporate tax return of Accounting)"""
    label, rate = CIT.get(country, ('', D0))
    p = Decimal(str(profit or 0))
    base = max(D0, p - Decimal(375000)) if country == 'AE' else max(D0, p)
    return {'country': country, 'rule': label, 'rate': rate, 'tax': r2(base * rate / 100)}
