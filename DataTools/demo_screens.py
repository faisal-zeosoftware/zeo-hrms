"""v1.105.0 – demo records for every screen of the business apps that the demo data did not fill.

The demo workbook (demo_data / demo_apps / demo_erp) gives each app its main business flow – orders, invoices, payments, the
industry's own app. Most other screens stayed empty (measured on 1.104.1: 124 of 511 screens had records). This step fills each
screen that has fewer records than asked, the way a user would:

  * through the screen's own API (POST /<app>/api/r/<screen>/ – the same checks, numbering, branch rules and workflows as the
    form), as the company administrator of the demo company;
  * with values that fit each field (its type, its choices, the records it links to – a customer, an item, a warehouse of the
    company – names and amounts that look real, dates inside the demo months);
  * the screens that others depend on first (settings and masters, then documents, then the lines of a document), in passes, so
    a screen that needs a record of a later screen is tried again once that record exists;
  * then the flow: most records go through the screen's workflow actions in their order (submit → approve → post …), some stop
    half-way (drafts, waiting for approval) and a few are rejected or cancelled – so every status of the screen has examples.

Nothing outside the company is touched: actions that send e-mail, WhatsApp or SMS, reach a bank, a web store, an outside AI or an
EDI partner, and screens that hold keys or connections, are never run here (the demo company is also neutralized: no e-mail).

fill(schema, n=10) → {'screens': …, 'created': …, 'failed': …, 'flow': …, 'by_screen': {app.kind: {...}}}
"""
import datetime
import logging
import random
import re
from decimal import Decimal

log = logging.getLogger(__name__)

ORDER = ['ZeoMasters', 'ZeoInventory', 'ZeoLedger', 'ZeoPurchase', 'ZeoSales', 'ZeoCRM', 'ZeoAssets', 'ZeoMaintenance', 'ZeoProperty',
         'ZeoMfg', 'ZeoJobCost', 'ZeoPOS', 'ZeoGarage', 'ZeoHR']
APP_KEY = {'ZeoInventory': 'inventory', 'ZeoLedger': 'accounting', 'ZeoPurchase': 'purchase', 'ZeoSales': 'sales', 'ZeoCRM': 'crm',
           'ZeoAssets': 'assets', 'ZeoMaintenance': 'maintenance', 'ZeoProperty': 'property', 'ZeoMfg': 'manufacturing',
           'ZeoJobCost': 'jobcosting', 'ZeoPOS': 'pos', 'ZeoGarage': 'garage'}

# screens never filled here: connections, keys and outside services, the archive, screens that only a job writes
SKIP = {
    # v1.106.9 + 'tax': invented VAT codes ("COD01182", zero rated at 5 %, 12.5 %) were picked by invoices – the company's VAT codes come
    # from its country pack only
    'ZeoLedger': {'channel', 'exchange', 'ibanchange', 'closetask', 'consgroup', 'iclink', 'iccharge', 'year', 'period', 'currency', 'tax'},
    'ZeoSales': {'webstore', 'qpage'},
    'ZeoPurchase': {'punchout', 'edipartner', 'edimsg', 'portal_invoice'},
    'ZeoInventory': {'archive', 'groupco', 'rfid'},
    'ZeoCRM': {'lead_connector', 'mail_inbox', 'ai_suggestion', 'conversation', 'conversation_message', 'campaign_send', 'campaign_recipient'},
    'ZeoMasters': {'duplicate', 'mailtpl', 'pdesign', 'psection'},
    'ZeoMfg': {'secretview', 'signal'},
    'ZeoPOS': set(),
}
# workflow actions never run by the demo (they leave the company, change keys, or only show / print)
NEVER = re.compile(r'(^|_)(email|whatsapp|sms|send_email|send_whatsapp|send_sms|ai|ai_[a-z]+|secret|keys?|new_key|test|fetch|outbox|import|'
                   r'iban|unlock|rfid|iot_key|h2h_send|bank_status|file|pdf|print_as|preview|portal|zatca_keys|zatca_onboard|excel|'
                   r'merge|duplicate|copy|archive|rescan|check|read|order_file|orders|stock|cart|start_punch|insert_field|ask_ai|ai_undo)$')
# v1.106.13 (QA 13) actions that bill a whole year or a period ahead at once: the demo had invoices dated 2027 – 2030 (service charge
# estimates of a budget of 2030, "Bill the next period now" of a recurring charge); the daily job bills those when they are due
NO_DEMO_ACTS = {'ZeoProperty.budget': ('bill',), 'ZeoProperty.recurring': ('bill_now',),
                # v1.106.13 "Already in the books" with no cost in the ledger: its impairment took Computers and IT equipment below zero
                'ZeoAssets.asset': ('mark_books',)}
# v1.106.13 (QA 13) an asset put in the books against any account (Contract assets, Stock in transit … went below zero): the opening
# balances, as the demo's asset register
ACT_BODY = {'ZeoAssets.asset': {'post_books': {'account': '3900'}}}
NEGATIVE = re.compile(r'^(reject|refuse|cancel|void|lost|disqualify|bounce|terminate|block|blacklist|dismiss|ignore|short|broken|no_show|fail|faulty)$')   # v1.107.2 no show (16 of 20 garage appointments were no-shows), failed / faulty
SKIP_FIELDS = {'status', 'state', 'stage_status', 'review_status', 'number', 'created_by', 'updated_by', 'approved_by', 'posted_by'}

FIRST = ['Ahmed', 'Fatima', 'Omar', 'Layla', 'Yousef', 'Mariam', 'Khalid', 'Noura', 'Rashid', 'Sara', 'Hamad', 'Aisha', 'Rahul', 'Priya', 'John', 'Anna']
LAST = ['Al Mansoori', 'Al Hashimi', 'Haddad', 'Nair', 'Khan', 'Fernandes', 'Al Suwaidi', 'Rahman', 'Mathew', 'Al Zaabi', 'Saleh', 'Pillai']
COMP = ['Gulf Star Trading', 'Desert Rose Supplies', 'Blue Lagoon Services', 'Al Noor Contracting', 'Emirates Prime Logistics', 'Palm Coast Foods',
        'Falcon Ridge Engineering', 'Coral Bay Technical', 'Sahara Industrial', 'Crescent Medical Supplies', 'Pearl Harbour Marine', 'Oasis Office Solutions']
WORDS = ['Standard', 'Premium', 'Quarterly', 'Annual', 'North', 'South', 'Main', 'Express', 'Special', 'Regular', 'Corporate', 'Retail',
         'Wholesale', 'Project', 'Service', 'Head office', 'Warehouse', 'Showroom', 'Site', 'Branch']

# what a screen needs that its field types do not say (a formula, a pattern, accounts of one kind, numbers that must add up …)
def _acc(*kinds):
    return lambda c, i: gl_pk(c, kinds, i)


def _code(*codes, kinds=(), groups=()):
    """v1.106.13 (QA 13) the account of that purpose (the first of the codes the chart has), else one of the kinds – a random asset made
    a lease depreciate into Vehicles and the loss allowance sit in Deposits paid"""
    def f(c, i):
        try:
            from django.apps import apps as _apps
            A = _apps.get_model('ZeoLedger', 'GLAccount')
            for code in codes:
                x = A.objects.filter(code=code, is_heading=False).first()
                if x is not None:
                    return x.pk
        except Exception:   # noqa: BLE001
            return None
        if groups:   # v1.106.13 not in the chart: an account of the group (a random asset accrued deposit interest into Computers)
            try:
                x = A.objects.filter(group__in=groups, is_heading=False, is_active=True).exclude(control__gt='').order_by('code').first()
                if x is not None:
                    return x.pk
            except Exception:   # noqa: BLE001
                pass
        return gl_pk(c, kinds, i) if kinds else None
    return f


PER_USD = {'USD': 1, 'AED': 3.6725, 'SAR': 3.75, 'QAR': 3.64, 'OMR': 0.3845, 'BHD': 0.376, 'KWD': 0.307, 'INR': 84.0, 'EUR': 0.92, 'GBP': 0.79}


def _base_ccy():
    try:
        from ZeoLedger.services import base_currency
        return str(base_currency() or 'AED').upper()
    except Exception:   # noqa: BLE001
        return 'AED'


def _foreign(c, i):
    """a foreign currency of the demo (never the company's own)"""
    base = _base_ccy()
    opts = [x for x in ('USD', 'EUR', 'GBP', 'SAR', 'AED', 'INR') if x != base]
    return opts[i % len(opts)]


def _fx_rate(c, i):
    """v1.106.13 (QA 13) 1 unit of the demo's foreign currency in the company currency, close to the market (was a random 250 – 12,000:
    1 USD = 9,000 SAR, an LC margin of 3.7 million)"""
    base = _base_ccy()
    f = _foreign(c, i)
    if f in PER_USD and base in PER_USD:
        return round(PER_USD[base] / PER_USD[f] * (1 + ((i % 5) - 2) * 0.002), 6)
    return 1


def _journal(kind):
    def f(c, i):
        try:
            from django.apps import apps as _apps
            J = _apps.get_model('ZeoLedger', 'Journal')
            x = J.objects.filter(kind=kind, is_active=True).order_by('id').first()
            return x.pk if x else None
        except Exception:   # noqa: BLE001
            return None
    return f


def _ecl_allowance(c, i):
    """the loss allowance account of the receivables (made once in the demo chart when it has none)"""
    try:
        from django.apps import apps as _apps
        A = _apps.get_model('ZeoLedger', 'GLAccount')
        x = A.objects.filter(code='1295').first()
        if x is None:
            near = A.objects.filter(code='1200').first()
            x = A.objects.create(code='1295', name='Loss allowance on receivables (ECL)', name_ar='مخصص الخسائر الائتمانية المتوقعة للذمم المدينة',
                                 type='asset', group='current_asset', parent=near.parent if near is not None else None)
        return x.pk
    except Exception:   # noqa: BLE001
        return None


def _open(label, *statuses):
    """a record of that model still open (a pro-forma of an open order, a certificate of an active subcontract)"""
    def f(c, i):
        from django.apps import apps as _apps
        try:
            ids = list(_apps.get_model(label).objects.filter(status__in=statuses).order_by('-pk').values_list('pk', flat=True)[:30])
        except Exception:   # noqa: BLE001
            return None
        return c.rnd.choice(ids) if ids else None
    return f


def _month_end_before(d, k):
    """the last day of the k-th month before the month of d (k = 0: the month before)"""
    first = d.replace(day=1)
    for _ in range(k % 6):
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    return first - datetime.timedelta(days=1)


def _pick_q(label, c, exclude=None, **flt):
    from django.apps import apps as _apps
    try:
        qs = _apps.get_model(label).objects.filter(**flt)
        if exclude:
            qs = qs.exclude(**exclude)
        ids = list(qs.order_by('pk').values_list('pk', flat=True)[:50])
    except Exception:   # noqa: BLE001
        return None
    return c.rnd.choice(ids) if ids else None


def _seq(base):
    return lambda c, i: base + i


# v1.106.16 (QA 16/16) _FX / _fx() removed: the demo exchange rates come from _foreign() / _fx_rate() (PER_USD) only


HINTS = {
    # v1.106.16 (QA 13 on 1.106.15) the item settings and warehouses made on the screens allowed negative stock at random (the demo's own
    # school books set to "allow"): the supplier returns of the demo then took Inventory below zero – the company's rule (block) stays
    # v1.107.2 (QA 13) no serial / lot tracking switched on at random: a restaurant's Kunafa then needed a scanned serial number and could no
    # longer be sold at the till (the item settings made on the screens belong to the company's own goods)
    'ZeoInventory.itemsetting': {'negative': lambda c, i: '', 'tracking': lambda c, i: 'none'},
    'ZeoAssets.asset': {'depreciated_to': None},
    # v1.106.16 a booking is a working day (08:00 – 17:00) inside the period, at an hourly cost of plant (was months long at up to 14,400 an hour)
    'ZeoJobCost.booking': {'start': lambda c, i: f'{min(c.end, c.start + datetime.timedelta(days=(i * 5) % max(1, (c.end - c.start).days + 1))).isoformat()}T08:00:00',
                           'end': lambda c, i: f'{min(c.end, c.start + datetime.timedelta(days=(i * 5) % max(1, (c.end - c.start).days + 1))).isoformat()}T17:00:00',
                           'hourly_cost': lambda c, i: 150 + 25 * (i % 6)},   # v1.106.16 an asset made on the screen has no depreciation in the books yet
    'ZeoInventory.warehouse': {'negative': lambda c, i: 'block', 'allow_negative': lambda c, i: False},
    'ZeoInventory.putaway': {'bin_kind': lambda c, i: c.rnd.choice(['storage', 'picking', 'receiving'])},
    'ZeoInventory.reorder': {'min_qty': 5, 'max_qty': 60, 'reorder_qty': 25, 'safety_qty': 2},
    'ZeoInventory.template': {'code_pattern': '{code}-{values}', 'name_pattern': '{name} {values}'},
    'ZeoLedger.dimtype': {'slot': lambda c, i: (i % 6) + 1},
    # v1.106.13 (QA 5/16) real-world rates per currency: the entry 'ZeoLedger.fxrate' further down (QA 13, _foreign / _fx_rate) is the
    # one used – v1.106.16 (QA 16/16) this earlier duplicate of the same key, silently overridden, removed
    # v1.106.13 (QA 5/16): a unit's rounding step is 1, 0.5, 0.01 or 0.001 – the generic number made PCS "counted in steps of
    # 351.39" and no line of 1, 2 or 10 pieces could be entered in the demo company
    'ZeoInventory.unit': {'rounding': lambda c, i: ('1', '0.5', '0.01', '0.001')[i % 4]},
    # v1.106.9: a demo rule never makes a dimension required or blocked – a random "required" on gift cards or cash over / short
    # stopped every POS shift of the demo company from closing ("… Dimension 6 is required on this account")
    'ZeoLedger.accdim': {'rule': 'optional'},
    'ZeoLedger.chequebook': {'first_no': lambda c, i: 100000 + i * 1000, 'last_no': lambda c, i: 100000 + i * 1000 + 49,
                             'next_no': lambda c, i: 100000 + i * 1000, 'digits': 6, '@parents': {'kind': 'bank'}},
    'ZeoLedger.signatory': {'@parents': {'kind': 'bank'}},
    # v1.106.13 (B12-12) a demo journal is a plain journal; the first is the company card, on its own account – before, any account (Cost of
    # goods sold, Share capital, then Salaries payable …) became its "bank account" and its reconciliation locked that account for everyone
    'ZeoLedger.journal': {'kind': 'general', 'account_kind': lambda c, i: 'card' if i == 0 else '',
                          'account': lambda c, i: _card_account() if i == 0 else None},
    # v1.106.13 (QA 13) each account of its purpose (a random asset or liability made prepayments, vehicles and deposits go below zero)
    'ZeoLedger.schedule': {'kind': 'accrual', 'pl_account': _code('6200', '7000', kinds=('expense',)), 'bs_account': _code('2200', kinds=('liability',)),
                           'months': 12},
    'ZeoLedger.lease': {'rou_account': _code('1700', kinds=('asset',)), 'acc_account': _code('1590', kinds=('asset',)),
                        'liability_account': _code('2750', kinds=('liability',)), 'interest_account': _code('6900', kinds=('expense',)),
                        'depreciation_account': _code('6600', kinds=('expense',)), 'clearing_account': _code('2200', kinds=('liability',)),
                        'months': 36, 'rate': 6},
    'ZeoLedger.ecl': {'rates': [{'band': 'current', 'rate': 0.5}, {'band': '1-30', 'rate': 1}, {'band': '31-60', 'rate': 3},
                                {'band': '61-90', 'rate': 8}, {'band': '91-120', 'rate': 20}, {'band': '120+', 'rate': 50}],
                      'allowance_account': _ecl_allowance, 'expense_account': _code('7000', kinds=('expense',))},
    'ZeoLedger.finreport': {'lines': lambda c, i: [{'ref': 'REV', 'label': 'Revenue', 'type': 'accounts', 'accounts': '4', 'sign': 'credit'},
                                                   {'ref': 'COS', 'label': 'Cost of sales', 'type': 'accounts', 'accounts': '5', 'sign': 'debit'},
                                                   {'ref': 'GP', 'label': 'Gross profit', 'type': 'formula', 'formula': 'REV-COS'}],
                            'columns': None},
    # v1.106.12 fix (QA 15): the recurring entries got lines with a debit and a credit each, unequal totals and an end date before the
    # next date – the nightly job then failed for every demo company (now refused on the screen as well)
    'ZeoLedger.recurring': {'lines': lambda c, i: [{'account': gl(c, ('expense',), i), 'debit': 1000 + 250 * (i % 4), 'credit': 0,
                                                    'description': 'Monthly charge'},
                                                   {'account': gl(c, ('liability',), i), 'debit': 0, 'credit': 1000 + 250 * (i % 4),
                                                    'description': 'Accrued'}],
                            'currency': '', 'end_date': None, 'every': 'month', 'auto_post': False},
    'ZeoLedger.jtemplate': {'lines': lambda c, i: [{'account': gl(c, ('expense',), i), 'side': 'debit', 'percent': 100},
                                                   {'account': gl(c, ('liability',), i), 'side': 'credit', 'percent': 100}]},
    'ZeoLedger.allocrule': {'accounts': lambda c, i: gl(c, ('expense',), i), 'to_account': lambda c, i: gl(c, ('expense',), i + 3),
                            'targets': None},
    'ZeoLedger.partnercur': {'currency': lambda c, i: ['USD', 'EUR', 'GBP', 'SAR', 'INR'][i % 5], 'allowed': None},
    'ZeoPeople.benefit_plan': {'deduction_component': None},   # v1.106.9 empty: ZEO makes BEN-<plan code> (it got a person's name)
    'ZeoPurchase.tender': {'price_weight': 60, 'criteria': [{'name': 'Delivery time', 'weight': 25}, {'name': 'Quality', 'weight': 15}]},
    'ZeoPurchase.asn': {'number': lambda c, i: f'ASN{2400 + i}', 'lines': None},
    'ZeoSales.carrier': {'tracking_url': 'https://track.demo-carrier.example/{0}'},
    'ZeoSales.milestone': {'percent': lambda c, i: [20, 30, 25][i % 3], 'amount': None, '@parents': {'status__in': ('quote', 'sent', 'confirmed')}},
    'ZeoSales.proforma': {'percent': 50, 'amount': None, 'lines': None, 'order': _open('ZeoSales.Order', 'quote', 'sent', 'confirmed')},
    'ZeoSales.order': {'bill_to': None, 'bill_to_addr': None, 'ship_to_addr': None, 'blanket': None, 'blanket_until': None, 'split_seller': None,
                       'split_pct': None, 'shares': None, 'price_book': None, 'currency': None},
    # v1.106.13 (B12-03) a demo job is in the company currency (rate 1); a claim's contra-charges stay small
    'ZeoJobCost.job': {'currency': None, 'fx_rate': 1},
    'ZeoJobCost.sheetline': {'package': None, 'employee': None, 'agency_partner': None, 'normal_hours': 8, 'ot_hours': 2, 'idle_hours': 0},
    'ZeoJobCost.subcert': {'subcontract': _open('ZeoJobCost.Subcontract', 'active', 'approved', 'open')},
    'ZeoCRM.customer_profile': {'category': None},
    'ZeoAssets.depreciation': {'period_from': lambda c, i: c.start.replace(day=1).isoformat(),
                               'period_to': lambda c, i: (c.start.replace(day=28)).isoformat()},
    'ZeoProperty.lease': {'schedule': None, 'rent_steps': None, 'allocations': None, 'charges': None, 'parties': None, 'occupants': None},
    # v1.107.21 (P2 round 2) the UAE rules by emirate as the screen's defaults (no increase limit, 90 days' notice, 12 months' eviction notice) –
    # the demo had "no increase in the first 2026 years" and notices of 2 … 30 days in every emirate
    'ZeoProperty.emirate_rule': {'rent_cap': 'none', 'cap_percent': None, 'years_before_increase': 0, 'terms_notice_days': 90, 'eviction_notice_months': 12},
    'ZeoProperty.budget': {'basis': None, 'year': lambda c, i: c.end.year},   # v1.106.13 (QA 13) this year (was up to 2030: its estimates billed now)
    # v1.106.13 (QA 13) a random next billing date months ahead: "Bill the next period now" made invoices dated next year
    'ZeoProperty.recurring': {'next_due': lambda c, i: c.day().isoformat(), 'until': None},
    'ZeoJobCost.formula': {'expression': lambda c, i: ['2*(L+W)*H', 'L*W', 'L*W*H', '(L+W)*2'][i % 4], 'variables': None},
    'ZeoJobCost.layout': {'parts': None},
    'ZeoJobCost.claim': {'deductions': lambda c, i: 0 if i % 3 else 150},   # v1.106.13 contra-charges smaller than the work claimed
    'ZeoJobCost.guarantee': {'number': lambda c, i: f'BG{77100 + i}', 'bank': lambda c, i: c.rnd.choice(['Emirates NBD', 'ADCB', 'Mashreq'])},
    'ZeoLedger.lclg': {'number': lambda c, i: f'LC{55100 + i}', 'journal': _journal('bank'), 'margin_account': None, 'margin_pct': 10,
                       'amount': lambda c, i: 15000 + 2500 * (i % 4), 'commission': 150},   # v1.106.13 a bank journal, the standard margin account
    'ZeoLedger.fxrate': {'currency': _foreign, 'rate': _fx_rate},
    'ZeoLedger.deposit_fd': {'journal': _journal('bank'), 'principal': lambda c, i: 5000 * (1 + i % 3), 'rate': 4,
                             'deposit_account': _code('1315', '1310', kinds=('asset',), groups=('current_asset', 'non_current_asset')),
                             'accrued_account': _code('1360', '1210', kinds=('asset',), groups=('current_asset',)),
                             'income_account': _code('4940', '4900', kinds=('income',))},
    'ZeoLedger.loan': {'direction': 'taken', 'journal': _journal('bank'), 'principal': lambda c, i: 50000 + 10000 * (i % 3),
                       'loan_account': _code('2700', kinds=('liability',)), 'interest_account': _code('6900', kinds=('expense',)),
                       'accrued_account': _code('2205', '2200', kinds=('liability',)), 'fee_account': _code('2705', '6700', kinds=('liability', 'expense'))},
    'ZeoLedger.cashcount': {'journal': _journal('cash')},   # v1.106.13 the cash is counted, not the bank
    'ZeoLedger.topup': {'from_journal': _journal('bank'), 'amount': lambda c, i: 500 + 100 * (i % 5)},
    'ZeoLedger.payment': {'amount': lambda c, i: 400 + 150 * (i % 7), 'to_amount': None, 'charges': None},
    # v1.105.0 a period close in the past only (a close up to a later day stopped every stock posting of the demo after it)
    'ZeoInventory.close': {'period_end': lambda c, i: _month_end_before(c.start, i).isoformat()},
    # periods stay open and posting rights never stop the demo's own postings
    'ZeoLedger.period': {'status': 'open', 'lock_gl': False, 'lock_ar': False, 'lock_ap': False, 'lock_bank': False, 'lock_apps': False},
    'ZeoLedger.postright': {'allow_locked': True, 'lock_gl': False, 'lock_ar': False, 'lock_ap': False, 'lock_bank': False, 'lock_apps': False,
                            'date_from': None, 'date_to': None, 'periods_back': 12, 'periods_ahead': 12},
    'ZeoLedger.budgetline': {'@parents': {'status__in': ('draft',)}},
    'ZeoHR.hd_category': {'redirect': ''},   # a helpdesk category for tickets (not sent to the complaint or letter form)
    'ZeoHR.ticket': {'category': lambda c, i: _pick_q('ZeoHR.HelpdeskCategory', c, redirect='')},   # not one sent to another form
    'ZeoHR.kb': {'review_on': lambda c, i: (c.end + datetime.timedelta(days=90 + i)).isoformat()},
}


class Ctx:
    def __init__(self, schema, n, start, end, rnd):
        self.schema, self.n, self.start, self.end, self.rnd = schema, n, start, end, rnd
        self.stats = {'screens': 0, 'created': 0, 'failed': 0, 'flow': 0, 'by_screen': {}}
        self.client = None
        self.user = None

    def day(self, after=None, span=None):
        a = after or self.start
        b = self.end if span is None else min(self.end + datetime.timedelta(days=400), a + datetime.timedelta(days=span))
        if b <= a:
            return a
        return a + datetime.timedelta(days=self.rnd.randint(0, (b - a).days))


# ------------------------------------------------------------------ values that fit a field
def _num_for(name, label, t, rnd, i):
    s = f'{name} {label}'.lower()
    if re.search(r'percent|pct|%|rate_pct|discount|vat_rate|margin|share|retention|markup', s):
        return rnd.choice([5, 10, 12.5, 15])
    # v1.106.13 (QA 12, B12-03): an exchange rate is not an amount – "fx_rate" (contract rate) got 250 … 12,000, so a USD job posted
    # its invoices at 12,000 AED per dollar (the demo company's receivables were 47 M instead of thousands)
    if re.search(r'fx_rate|exchange|contract rate|currency rate|rate to the company currency', s):
        return 1
    if re.search(r'qty|quantity|count|units|pieces|seats|capacity', s):
        return rnd.randint(1, 25)
    # v1.107.2 (merge test, QA 4's kit) the measures of an estimate line multiply into its quantity: Nos × length × width × height at
    # 10 … 500 each made 7,705,557,126 units and estimates of 499 trillion AED in the demo companies – a few pieces of a few metres
    if re.search(r'^(nos|length|width|height|depth|kgm)\b|\bnos\b', s):
        return {'nos': rnd.randint(1, 12), 'kgm': rnd.choice([2.5, 7.85, 12, 28])}.get(name, round(rnd.uniform(0.5, 6), 2))
    if re.search(r'days|terms|lead_time|month|period|hours|minutes|interval|frequency|level|priority|sequence|seq|order|position|weight|age', s):
        return rnd.randint(1, 30)
    if re.search(r'years', s):   # v1.107.21 a number of years ("no increase in the first … years") – it was 2026
        return rnd.randint(1, 3)
    if re.search(r'year', s):
        return datetime.date.today().year
    if re.search(r'amount|price|cost|value|total|budget|limit|fee|rent|salary|rate|charge|balance|deposit|premium|principal|credit', s):
        return round(rnd.choice([250, 480, 750, 1200, 1850, 2500, 3600, 4800, 7500, 12000]) * (1 + i % 3 * 0.1), 2)
    return rnd.randint(1, 10) if t == 'int' else round(rnd.uniform(10, 500), 2)


def _singular(p):
    """v1.105.0 a screen's plural as one record: categories → category, boxes → box, items → item"""
    if re.search(r'[^aeiou]ies$', p):
        return p[:-3] + 'y'
    if re.search(r'(ss|x|ch|sh)es$', p):
        return p[:-2]
    return p[:-1] if p.endswith('s') and not p.endswith('ss') else p


_LOCAL = {}
_AREAS = {'AE': ['Al Qusais', 'Business Bay', 'Al Nahda', 'Mussafah', 'Al Majaz', 'JLT'], 'SA': ['Al Olaya', 'Al Malaz', 'Al Rawdah', 'Al Khobar Corniche'],
          'QA': ['West Bay', 'Al Sadd', 'Bin Mahmoud', 'Al Wakrah'], 'OM': ['Al Khuwair', 'Ruwi', 'Al Ghubra', 'Sohar Industrial Estate'],
          'BH': ['Seef', 'Diplomatic Area', 'Juffair', 'Sitra'], 'KW': ['Sharq', 'Salmiya', 'Hawally', 'Shuwaikh'], 'IN': ['Koramangala', 'Whitefield', 'Baner', 'Hinjewadi']}
_IBAN_LEN = {'AE': 23, 'SA': 24, 'QA': 29, 'OM': 23, 'BH': 22, 'KW': 30}


def _local():
    """v1.107.2 (QA 13) the country of the demo company whose screens are filled: its cities, phone prefix, country name, tax number and IBAN.
    Every record made on the screens had UAE values in every country – a Saudi, Qatari or Indian demo company's customers were in Dubai and
    the United Arab Emirates (its sales were all to UAE customers), with UAE phone numbers, TRNs and IBANs."""
    from django.db import connection
    k = connection.schema_name
    if k not in _LOCAL:
        try:
            from ZeoApps.countrydefaults import current_country
            cc = current_country()
        except Exception:   # noqa: BLE001
            cc = 'AE'
        from .demo_data import COUNTRIES
        C = COUNTRIES.get(cc) or COUNTRIES['AE']
        from .demo_data import LEGAL
        _LOCAL[k] = {'cc': cc if cc in COUNTRIES else 'AE', 'country': C['country'], 'legal': LEGAL.get(cc, 'LLC'), 'cities': list(C['cities']), 'mobile': C.get('mobile') or C['phone'],
                     'areas': _AREAS.get(cc, _AREAS['AE'])}
    return _LOCAL[k]


def _text_for(name, label, mx, rnd, i, plural):
    s = f'{name} {label}'.lower()
    L = _local()
    mx = mx or 120
    if 'email' in s:
        v = f'{rnd.choice(FIRST).lower()}.{i}@demo-company.example'
    elif re.search(r'phone|mobile|tel|whatsapp|fax', s):
        v = f"{L['mobile']}{rnd.randint(1000000, 9999999)}"
    elif 'iban' in s:
        v = iban(rnd, L['cc'])
    elif re.search(r'(^|_)(trn|vat_trn|tax_registration(_no|_number)?)$', name) or re.search(r'\btrn\b', s):
        from .demo_erp import demo_tax_number
        v = demo_tax_number(L['cc'], f'{label}{i}{rnd.randint(1, 10 ** 6)}') or f'{rnd.randint(10 ** 9, 10 ** 10 - 1)}'   # v1.106.16 a TRN has 15 digits; v1.107.2 the country's form
    elif re.search(r'(^|_)(emirates_id|eid)(_no|_number)?$', name):
        from EmployeeProfile.validators import luhn_digit
        f14 = f'784{rnd.randint(1970, 2004)}{rnd.randint(1000000, 9999999)}'
        v = f'{f14[:3]}-{f14[3:7]}-{f14[7:]}-{luhn_digit(f14)}'
    elif re.search(r'(^|_)(code|ref|reference|sku|barcode|serial|tag|plate|lot|batch|no)(_|$)', name) or 'code' in s:
        v = f'{re.sub("[^A-Z]", "", label.upper())[:3] or "DM"}{i:03d}{rnd.randint(10, 99)}'
    elif re.search(r'website|url|link', s):
        v = 'https://www.demo-company.example'
    elif re.search(r'(^|_)(first_name)', name):
        v = rnd.choice(FIRST)
    elif re.search(r'(^|_)(last_name|surname)', name):
        v = rnd.choice(LAST)
    elif re.search(r'person|contact|manager|employee|driver|technician|inspector|owner|tenant|signatory|attention|holder|by$|agent', s):
        v = f'{rnd.choice(FIRST)} {rnd.choice(LAST)}'
    elif re.search(r'company|supplier|vendor|customer|bank|broker|carrier|insurer|party|lessor|lender|issuer', s):
        v = f"{rnd.choice(COMP)} {L['legal']}"
    elif re.search(r'address|street|location|area|site', s):
        v = f'Office {rnd.randint(101, 1909)}, {rnd.choice(L["areas"])}'
    elif re.search(r'city|emirate', s):
        v = rnd.choice(L['cities'])
    elif re.search(r'country', s):
        v = L['country']
    elif re.search(r'colou?r', s):
        v = rnd.choice(['#1f4e9a', '#1f7a4d', '#b38b2d'])
    elif re.search(r'note|remark|comment|description|reason|detail|instruction|purpose|summary|narration|memo|condition', s):
        v = f'{label} for demo record {i} – {rnd.choice(["as agreed", "monthly routine", "client request", "per policy", "standard terms"])}.'
    elif name in ('name', 'title', 'display_name', 'legal_name') and re.search(r'vendor|supplier|customer|contractor|tenant|partner|client|carrier|'
                                                                              r'broker|insurer|lessor|lender|bank|agenc|provider', str(plural).lower()):
        # v1.106.13 (QA 13) a business partner made on such a screen was "South Vendor 6" – and sales and the customer ageing showed it
        sfx = ["LLC", "FZE", "Trading LLC", "Co. LLC"] if L['cc'] == 'AE' else [L['legal'], f"Trading {L['legal']}"]   # v1.107.2 the country's legal form
        v = f'{COMP[i % len(COMP)]} {sfx[(i // len(COMP)) % len(sfx)]}'
    else:
        v = f'{rnd.choice(WORDS)} {_singular(str(plural))[:40]} {i}'
    return v[:mx]


def iban(rnd, cc='AE'):
    """an IBAN of the company's country with correct check digits (UAE: AE kk bbb aaaaaaaaaaaaaaaa); India has none – an account number"""
    if cc not in _IBAN_LEN:
        return f'{rnd.randint(10 ** 11, 10 ** 12 - 1)}'
    if cc == 'AE':
        bban = f'{rnd.choice(["033", "026", "035", "030", "044"])}{rnd.randint(10 ** 15, 10 ** 16 - 1)}'
    else:
        n = _IBAN_LEN[cc] - 4
        bank = {'SA': '10', 'QA': 'QNBA', 'OM': '018', 'BH': 'NBOB', 'KW': 'NBOK'}[cc]
        bban = bank + ''.join(str(rnd.randint(0, 9)) for _ in range(n - len(bank)))
    num = int(''.join(str(int(ch, 36)) for ch in bban + cc + '00'))
    return f'{cc}{98 - num % 97:02d}{bban}'


def _pick(model, rnd, used=None):
    try:
        qs = model.objects.all()
        if hasattr(model, 'is_active'):
            qs = qs.filter(is_active=True)
        ids = list(qs.order_by('-pk').values_list('pk', flat=True)[:60])
    except Exception:   # noqa: BLE001
        return None
    if not ids:
        return None
    return rnd.choice(ids)


def gl(c, kinds=None, i=0):
    """the code of a postable account of the chart (of one of these kinds: asset, liability, income, expense, equity)"""
    try:
        from django.apps import apps as _apps
        A = _apps.get_model('ZeoLedger', 'GLAccount')
        qs = A.objects.filter(is_heading=False, is_active=True, control='')
        try:   # v1.106.9: never the stock accounts – a demo schedule or template posting to Inventory put the GL off the stock valuation
            from ZeoInventory import services as _inv
            st = _inv.settings()
            stock = {_inv.account(k, st=st) for k in ('inventory', 'grni')}
            stock |= set(_apps.get_model('ZeoInventory', 'StockValue').objects.order_by().values_list('inventory_account', flat=True).distinct())
            qs = qs.exclude(code__in=[x for x in stock if x])
        except Exception:   # noqa: BLE001 – no Inventory in the company
            pass
        # v1.106.13 (QA 12, B12-04): never a tax account (VAT output / input, VAT payable, corporate tax) – a demo recurring journal posted
        # 2,902.14 to VAT output without a VAT box, so the VAT 201 and the VAT account disagreed
        qs = qs.exclude(group__in=('tax', 'inventory')).exclude(control__in=('receivable', 'payable'))
        try:
            from ZeoLedger.services import ROLE_CODES as _rc, settings as _ls
            ctl = {(_ls().accounts or {}).get(r) or _rc.get(r) for r in ('receivable', 'payable', 'vat_out', 'vat_in')}
            qs = qs.exclude(code__in=[x for x in ctl if x])
        except Exception:   # noqa: BLE001
            pass
        if kinds:
            qs = qs.filter(type__in=kinds)
        codes = list(qs.order_by('code').values_list('code', flat=True)[:200])
        return codes[(i * 7) % len(codes)] if codes else None
    except Exception:   # noqa: BLE001
        return None


def _card_account():
    """v1.106.13 the demo's company card account (2260 Company credit card), made once"""
    try:
        from django.apps import apps as _apps
        A = _apps.get_model('ZeoLedger', 'GLAccount')
        a = A.objects.filter(code='2260').first() or A.objects.create(code='2260', name='Company credit card', group='current_liability')
        return a.pk
    except Exception:   # noqa: BLE001
        return None


def gl_pk(c, kinds, i=0):
    try:
        from django.apps import apps as _apps
        A = _apps.get_model('ZeoLedger', 'GLAccount')
        code = gl(c, kinds, i)
        x = A.objects.filter(code=code).first()
        return x.pk if x else None
    except Exception:   # noqa: BLE001
        return None


def _opt_pk(r, col, rnd):
    try:
        if str(col.get('type')).startswith('fk:'):
            from django.apps import apps as _apps
            return _pick(_apps.get_model('ZeoMasters', 'Item'), rnd)
        name = col.get('options') if isinstance(col.get('options'), str) else None
        if not name:
            spec = next((c for c in (r.tables or {}).get(col.get('_field'), ()) if c[0] == col['key']), None)
            name = spec[3] if spec and len(spec) > 3 else None
        o = r.app.options.get(name) if name else None
        if not o:
            return None
        ids = list(o[0]().order_by('-pk').values_list('pk', flat=True)[:60])
        return rnd.choice(ids) if ids else None
    except Exception:   # noqa: BLE001
        return None


def _value(r, fm, i, c, dates):
    """a value for one form field (fmeta), or None to leave it out"""
    from zeo.appkit.engine import field_of
    name, t, label = fm['name'], fm['type'], str(fm.get('label') or fm['name'])
    rnd = c.rnd
    if (name in SKIP_FIELDS and not (name == 'number' and not r.number)) or fm.get('readonly'):
        return None
    hs = HINTS.get(f'{r.app.label}.{r.kind}', {})
    if name in hs:
        h = hs[name]
        if h is None:
            return None
        return h(c, i) if callable(h) else h
    if t == 'text':   # v1.105.0 a time field (shown as text): HH:MM – opening hours, happy hours, menu times
        try:
            from django.db import models as _M
            is_time = isinstance(field_of(r.model, name), _M.TimeField)
        except Exception:   # noqa: BLE001
            is_time = False
        if is_time or re.search(r'(^|_)(time|hour)(_from|_to|_start|_end)?$|^(start|end|open|close)s?_(time|at_time)$', name):
            return '22:00' if re.search(r'(to|end|close|until)', name) else '09:00'
    if t in ('text', 'textarea') and re.search(r'(^|_)account(s)?(_from|_to)?$|^to_account$', name):
        return gl(c, None, i)
    if t == 'text' and name == 'currency':
        # v1.106.13 (QA 13) a receipt, a loan or a letter of credit in a random currency (with the demo's random exchange rates) put millions
        # into the books – Cash in hand -3,709,068; only the currency screens themselves get a foreign currency, consistent with its rate
        if f'{r.app.label}.{r.kind}' not in ('ZeoLedger.fxrate', 'ZeoLedger.partnercur', 'ZeoLedger.currency', 'ZeoLedger.fximport'):
            return None
        return _foreign(c, i)
    if name == 'rate' and f'{r.app.label}.{r.kind}' != 'ZeoLedger.fxrate' and 'currency' in (r.form or ()):
        return None   # the rate of the document's currency (the company currency: none)
    if t in ('fk', 'm2m'):
        if str(fm.get('options') or '').startswith('link:'):
            return None
        try:
            f = field_of(r.model, name)
        except Exception:   # noqa: BLE001
            return None
        if f.related_model is r.model:
            return None
        pk = None
        o = r.app.options.get(fm.get('options')) if isinstance(fm.get('options'), str) else None
        if o:   # v1.106.11 the list the form offers (a register's own list for the field), not any record of the model
            try:
                ids = list(o[0]().order_by('-pk').values_list('pk', flat=True)[:60])
                pk = rnd.choice(ids) if ids else None
            except Exception:   # noqa: BLE001
                pk = None
        if pk is None:
            pk = _pick(f.related_model, rnd)
        if pk is None:
            return None
        return [pk] if t == 'm2m' else pk
    if t == 'choice':
        ch = [x['value'] for x in fm.get('choices') or [] if x['value'] not in ('', None)]
        if not ch:
            return None
        if 'default' in fm and rnd.random() < .5:
            return fm['default']
        return rnd.choice(ch)
    if t in ('bool', 'bool3'):
        if 'default' in fm:
            return fm['default'] if rnd.random() < .7 else (not fm['default'])
        return rnd.random() < .5
    if t == 'date' or t == 'datetime':
        s = name.lower()
        if re.search(r'(end|to|until|expiry|expires|due|valid_until|maturity|finish|close|closing|return|deadline|renewal|next|review)', s) and not re.search(r'period_to', s):
            d = c.day(dates.get('start') or c.start, 60) + datetime.timedelta(days=rnd.randint(15, 120))
        elif re.search(r'(birth|dob)', s):
            d = datetime.date(rnd.randint(1975, 1998), rnd.randint(1, 12), rnd.randint(1, 28))
        else:
            d = c.day()
            dates.setdefault('start', d)
        return d.isoformat() if t == 'date' else f'{d.isoformat()}T{rnd.randint(8, 17):02d}:{rnd.choice([0, 15, 30, 45]):02d}:00'
    if t in ('int', 'decimal'):
        if 'default' in fm and re.search(r'(^|_)(version|sequence)$', name):
            return None
        return _num_for(name, label, t, rnd, i)
    if t == 'json':
        cols = fm.get('columns')
        if not cols:
            return None
        cols = [dict(col, _field=name) for col in cols]
        rows = []
        for k in range(rnd.randint(1, 3)):
            row = {}
            for col in cols:
                ct = col.get('type')
                if ct in ('number', 'decimal', 'int', 'money'):
                    row[col['key']] = _num_for(col['key'], col.get('label', ''), 'decimal', rnd, k)
                elif ct == 'date':
                    row[col['key']] = c.day().isoformat()
                elif ct in ('select', 'choice') and col.get('options'):
                    opts = col['options']
                    o = rnd.choice(opts)
                    row[col['key']] = o[0] if isinstance(o, (list, tuple)) else (o.get('value') if isinstance(o, dict) else o)
                elif ct == 'opt' or str(ct).startswith('fk:'):   # a record chosen from a list (item, product, salesperson …)
                    pk = _opt_pk(r, col, rnd)
                    if pk is None:
                        return None
                    row[col['key']] = pk
                elif ct == 'bool':
                    row[col['key']] = rnd.random() < .5
                elif re.search(r'account', col['key']):
                    row[col['key']] = gl(c, None, k)
                elif col['key'] in ('ref', 'code', 'line'):
                    row[col['key']] = f'L{k + 1}'
                else:
                    row[col['key']] = _text_for(col['key'], col.get('label', ''), 60, rnd, k + 1, label)
            rows.append(row)
        return rows
    if t in ('text', 'textarea'):
        return _text_for(name, label, fm.get('max'), rnd, i, r.plural)
    return None


# ------------------------------------------------------------------ calls through the screens' API
def _call(c, method, path, data=None, model=None, screen=''):
    from zeo import throttles as _thr
    from . import demo_record
    _thr.INTERNAL.on = True
    try:
        url = path + ('&' if '?' in path else '?') + 'schema=' + c.schema
        r = getattr(c.client, method)(url, data=data, format='json') if data is not None else getattr(c.client, method)(url)
        try:
            body = r.json()
        except Exception:   # noqa: BLE001
            body = None
        if demo_record.on():   # v1.105.0 the journal of the upload workbook
            demo_record.add(method, path, data, r.status_code, body, model, None, screen)
        return r.status_code, body
    except Exception as e:   # noqa: BLE001
        return 500, {'detail': f'{type(e).__name__}: {e}'}
    finally:
        _thr.INTERNAL.on = False


def _consistent(r, body, metas, c):
    """links that must belong together: a work package of THE job, an address of THE customer, a document of THE partner"""
    from zeo.appkit.engine import field_of
    fks = {}
    for m in metas:
        if m['type'] == 'fk' and isinstance(body.get(m['name']), int):
            try:
                fks[m['name']] = field_of(r.model, m['name']).related_model
            except Exception:   # noqa: BLE001
                pass
    anchors = [n for n in fks if n in (r.child_of, 'job', 'partner', 'customer', 'supplier', 'order', 'project', 'subcontract', 'building', 'account', 'lease')] \
        or list(fks)[:1]
    for a in anchors:
        am, av = fks.get(a), body.get(a)
        if am is None or av is None:
            continue
        try:
            arow = am.objects.filter(pk=av).first()
        except Exception:   # noqa: BLE001
            continue
        for n, m in fks.items():
            if n == a:
                continue
            q = None
            for f in m._meta.fields:   # the linked record points at the anchor (a work package's job)
                if getattr(f, 'related_model', None) is am:
                    q = {f.name: av}
                    break
            if q is None and arow is not None:   # both point at the same record (the partner of the payment and of the document)
                for f in m._meta.fields:
                    rm = getattr(f, 'related_model', None)
                    if rm is not None and f.name in ('partner', 'customer', 'supplier', 'job', 'project') and hasattr(arow, f.name + '_id'):
                        q = {f.name + '_id': getattr(arow, f.name + '_id')}
                        break
            if q:
                try:
                    ids = list(m.objects.filter(**q).order_by('-pk').values_list('pk', flat=True)[:40])
                except Exception:   # noqa: BLE001
                    ids = []
                if ids:
                    body[n] = c.rnd.choice(ids)


def _parent_field(r):
    from zeo.appkit.engine import field_of
    try:
        field_of(r.model, r.child_of)
        return r.child_of
    except Exception:   # noqa: BLE001
        pr = r.app.regs.get(r.child_of)
        for f in r.model._meta.fields:
            if pr is not None and getattr(f, 'related_model', None) is pr.model:
                return f.name
    return None


def _create(app, r, c, i, parent=None):
    from zeo.appkit.engine import fmeta
    body, dates, metas = {}, {}, []
    pf = _parent_field(r) if r.child_of else None
    for name in r.form:
        if r.link_off(name):
            continue
        try:
            fm = fmeta(r, name)
        except Exception:   # noqa: BLE001
            continue
        metas.append(fm)
        if pf and name == pf:
            continue
        v = _value(r, fm, i, c, dates)
        if v is not None:
            body[name] = v
    if pf and parent is not None:
        body[pf] = parent
    _consistent(r, body, metas, c)
    extra = HINTS.get(f'{app.label}.{r.kind}', {}).get('@body')
    if extra:
        body.update(extra(c, i, body) if callable(extra) else extra)
    path = f'/{app.slug}/api/r/{r.kind}/'
    last = None
    refused = {}
    for _try in range(4):
        st, res = _call(c, 'post', path, dict(body), r.model, f'{app.title} › {r.plural}')
        if st < 300 and isinstance(res, dict) and res.get('id'):
            return res['id'], None
        fld_ = None
        if isinstance(res, dict):
            fld_ = res.get('field') or next((k for k, v in res.items() if k not in ('detail', 'locked', 'code') and isinstance(v, list)), None)
        last = (st, (res or {}).get('detail') if isinstance(res, dict) else str(res)[:200], fld_)
        fld = last[2]
        msg = str(last[1] or '')
        if st >= 500 and _try < 2 and any(m['type'] in ('fk', 'm2m') and m['name'] in body for m in metas):
            for fm in metas:   # the same link twice: choose other records
                if fm['type'] in ('fk', 'm2m') and fm['name'] in body and fm['name'] != r.child_of:
                    v = _value(r, fm, i + _try, c, {})
                    if v is not None:
                        body[fm['name']] = v
            continue
        if st >= 500 or st == 403:
            break
        if fld and fld in body:   # change the value the screen refused (a duplicate code, a date before another …)
            fm = next((m for m in metas if m['name'] == fld), None)
            seen = refused.setdefault(fld, 0)
            refused[fld] = seen + 1
            if fm and fm['type'] in ('date', 'datetime'):
                d = c.start + datetime.timedelta(days=(c.end - c.start).days // (2 + seen))
                v = d.isoformat() if fm['type'] == 'date' else f'{d.isoformat()}T10:00:00'
            elif fm and fm['type'] == 'text' and re.search(r'small letters', msg):
                v = f'{re.sub("[^a-z]", "", str(fm.get("label", "x")).lower())[:6] or "x"}_{i:03d}'
            else:
                v = _value(r, fm, i + 50 + _try * 7, c, {}) if fm else None
            if v is None or v == body[fld] or (seen >= 1 and not (fm and fm.get('required'))):
                body.pop(fld, None)
            else:
                body[fld] = v
                if fm and fm['type'] == 'fk':
                    _consistent(r, body, metas, c)
        elif fld:   # a field it needs: give it one
            fm = next((m for m in metas if m['name'] == fld), None)
            v = _value(r, dict(fm, readonly=False), i, c, dates) if fm else None
            if v is None:
                break
            body[fld] = v
        elif re.search(r'already|duplicate|exists|unique', msg, re.I):
            texts = {m['name'] for m in metas if m['type'] in ('text', 'textarea')}
            for k, v in list(body.items()):
                if k in texts and isinstance(v, str) and not re.match(r'^\d{4}-\d\d-\d\d', v):
                    body[k] = (v[:-3] if len(v) > 60 else v) + f' {c.rnd.randint(10, 99)}'
        else:
            break
    return None, last


def _flow(app, r, c, pk, k):
    """run the screen's workflow actions in their order on one record: most go all the way, some stop, a few go the other way"""
    acts = [a for a in r.actions if not getattr(a, 'many', False) and not NEVER.search(a.name)
            and a.name not in NO_DEMO_ACTS.get(f'{r.app.label}.{r.kind}', ())]
    if not acts:
        return 0
    stop = len(acts) if k % 10 < 6 else (k % 10 - 5)   # 6 of 10 the whole way, the others stop after 1-4 steps
    neg = k % 10 == 9
    done = 0
    for a in acts:
        if done >= stop:
            break
        if NEGATIVE.match(a.name) and not neg:
            continue
        if neg and not NEGATIVE.match(a.name) and any(NEGATIVE.match(x.name) for x in acts) and done >= 1:
            continue
        body = {}
        for (n, l, t, q) in a.fields:
            if t == 'qtylines':
                continue
            # v1.106.13 (QA 13) an optional date of the action (the month a benefit claim is paid in …) took the server's default – often
            # next month, so the demo had records dated after today; a day of the demo months is given instead (not to dates ahead)
            fill = q or (t == 'date' and not re.search(r'until|due|expir|next|review|end|_to$|follow|remind|valid', n))
            v = _value(r, {'name': n, 'label': l, 'type': {'number': 'decimal', 'money': 'decimal', 'select': 'text'}.get(t, t)}, k, c, {}) if fill else None
            if v is not None and t == 'date':
                # v1.107.15 (QA 10/16 retest): never before the record's own date – a payment of 08/12 was reversed "on 25/11" (the
                # reversal in November without the payment; Accounting now refuses a reversal dated before its entry)
                try:
                    own = getattr(r.model.objects.filter(pk=pk).first(), 'date', None)
                    own = own.date() if isinstance(own, datetime.datetime) else own
                    if isinstance(own, datetime.date) and str(v)[:10] < own.isoformat():
                        v = own.isoformat()
                except Exception:   # noqa: BLE001
                    pass
                # v1.107.23 (P3 demo check): an interest accrual is reversed the next day – accrued "today" its reversal was dated
                # tomorrow (an entry after today in the demo); accrue at the last month end, or yesterday early in a month
                if a.name == 'accrue':
                    t0 = datetime.date.today()
                    cap = t0.replace(day=1) - datetime.timedelta(days=1)
                    if str(v)[:10] > cap.isoformat():
                        v = cap.isoformat()
            if v is not None:
                body[n] = v
        body.update(ACT_BODY.get(f'{r.app.label}.{r.kind}', {}).get(a.name, {}))
        st, res = _call(c, 'post', f'/{app.slug}/api/r/{r.kind}/{pk}/do/{a.name}/', body, r.model, f'{app.title} › {r.plural}')
        if st < 300:
            done += 1
            if neg and NEGATIVE.match(a.name):
                break
    return done


def _backdate(r, pk, c, k):
    """the record was made on a day of the demo months (its history looks real); v1.107.2 returns that day"""
    d = None
    try:
        d = c.day()
        ts = datetime.datetime.combine(d, datetime.time(9 + k % 8, (k * 7) % 60))
        from django.utils import timezone
        ts = timezone.make_aware(ts) if timezone.is_naive(ts) else ts
        upd = {}
        for f in r.model._meta.fields:
            if f.name in ('created_at', 'created', 'created_on') and f.get_internal_type() == 'DateTimeField':
                upd[f.name] = ts
        # v1.106.9 the record's own date that the screen does not ask for (it takes today: a plan's or quality alert's date, an estimate
        # version's day) – the day of the demo months as well; dates ahead (valid until, due, next …) are left as they are
        own = [f for f in r.model._meta.fields if f.get_internal_type() == 'DateField' and f.name not in (r.form or ())
               and (getattr(f, 'auto_now_add', False) or f.has_default() or f.name in ('date', 'doc_date', 'raised_on', 'opened_on', 'reported_on'))
               and not re.search(r'valid|expir|due|until|end|next|review|renew|birth|join|planned|target|deadline|horizon', f.name)]
        if own and any(f.name in ('entry', 'journal', 'posting', 'gl_entry', 'move', 'stock_move') for f in r.model._meta.fields):
            own = []   # a record posted on its day (accounting, stock) keeps it
        if own:
            # v1.106.11 (test item 11 on 1.106.10) never before the record it belongs to: a return dated before its order made a credit note
            # dated before the invoice it settles (the order's date, or its parent's own date, is the earliest day)
            try:
                obj = r.model.objects.get(pk=pk)
                for f in r.model._meta.fields:
                    if f.is_relation and f.many_to_one and f.related_model is not None and f.name not in ('branch', 'company', 'created_by', 'user'):
                        par = getattr(obj, f.name, None)
                        pd_ = getattr(par, 'date', None) if par is not None else None
                        if isinstance(pd_, datetime.date) and not isinstance(pd_, datetime.datetime) and pd_ > d:
                            d = pd_
            except Exception:   # noqa: BLE001
                pass
            have = r.model.objects.filter(pk=pk).values(*[f.name for f in own]).first() or {}
            for f in own:
                v = have.get(f.name)
                if v is not None and v >= c.end - datetime.timedelta(days=1):   # took the day it was made
                    upd[f.name] = d
        if upd:
            r.model.objects.filter(pk=pk).update(**upd)
            from . import demo_record
            demo_record.set_date(r.model, pk, d)
    except Exception:   # noqa: BLE001
        pass
    return d


def _app_on(label):
    key = APP_KEY.get(label)
    if key is None:
        return True
    try:
        from ZeoApps.services import is_active
        return is_active(key)
    except Exception:   # noqa: BLE001
        return False


def fill(schema, n=10, start=None, end=None, seed=7, only=None, user=None, passes=3):
    """fill the screens of one company (inside its schema context or not) – n records per screen at least"""
    from django.contrib.auth import get_user_model
    from django_tenants.utils import schema_context
    from rest_framework.test import APIClient
    from zeo.appkit.engine import REGISTRY
    today = datetime.date.today()
    c = Ctx(schema, n, start or today.replace(day=1) - datetime.timedelta(days=31), end or today, random.Random(seed))
    U = get_user_model()
    logging.getLogger('django.request').setLevel(logging.ERROR)   # a refused try is normal here: not a warning in the log
    with schema_context(schema):
        admin = user or U.objects.filter(username=f'{schema}_admin').first() or U.objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
        c.client = APIClient(HTTP_HOST='localhost')
        c.client.force_authenticate(admin)
        labels = [x for x in ORDER if x in REGISTRY] + [x for x in REGISTRY if x not in ORDER]
        todo = []
        for label in labels:
            if only and label not in only:
                continue
            if not _app_on(label):
                continue
            app = REGISTRY[label]
            for kind, r in app.regs.items():
                if kind in SKIP.get(label, set()) or r.create == 'none':
                    continue
                todo.append((app, r))
        tried = {}
        for p in range(passes):
            for app, r in todo:
                key = f'{app.label}.{r.kind}'
                rec = c.stats['by_screen'].setdefault(key, {'app': app.title, 'screen': str(r.plural), 'before': None, 'created': 0, 'failed': 0, 'flow': 0, 'why': ''})
                try:
                    have = r.model.objects.count()
                except Exception:   # noqa: BLE001
                    continue
                if rec['before'] is None:
                    rec['before'] = have
                if have >= n:
                    continue
                parents = [None]
                if r.child_of:
                    try:
                        from zeo.appkit.engine import field_of
                        pm = field_of(r.model, _parent_field(r)).related_model
                        pq = pm.objects.all()
                        pfil = HINTS.get(key, {}).get('@parents')
                        if pfil:
                            pq = pq.filter(**pfil)
                        elif any(f.name == 'status' for f in pm._meta.fields):   # a document still open takes new lines
                            op = pq.filter(status__in=('draft', 'new', 'open', 'active', 'pending'))
                            pq = op if op.exists() else pq
                        parents = list(pq.order_by('-pk').values_list('pk', flat=True)[:max(3, n // 3)])
                    except Exception:   # noqa: BLE001
                        parents = []
                    if not parents:
                        rec['why'] = rec['why'] or 'no parent record yet'
                        continue
                need_ = n - have
                fails = 0
                for k in range(need_):
                    i = have + k + 1
                    pk, why = _create(app, r, c, i, parents[k % len(parents)])
                    if pk:
                        rec['created'] += 1
                        c.stats['created'] += 1
                        day = _backdate(r, pk, c, i)
                        from zeo.tz import as_of   # v1.107.2 (QA 12/16) its workflow (a lease activated …) runs on the record's day
                        with as_of(day):
                            flowed = _flow(app, r, c, pk, i)
                        if flowed:
                            rec['flow'] += 1
                            c.stats['flow'] += 1
                    else:
                        fails += 1
                        rec['why'] = f'{why[0]}: {why[1]}' + (f' ({why[2]})' if why and why[2] else '') if why else rec['why']
                        if fails >= 3 and rec['created'] == 0:
                            break
                rec['failed'] = fails if p == passes - 1 or fails else rec['failed']
                tried[key] = True
        c.stats['screens'] = len(tried)
        c.stats['failed'] = sum(1 for v in c.stats['by_screen'].values() if v['created'] == 0 and (v['before'] or 0) < n)
    return c.stats


def chosen_apps(row):
    """v1.105.0 the app keys of the job row's "apps" (comma-separated; empty: every app) → a set or None"""
    keys = {a.strip().lower() for a in str(row.get('apps') or '').split(',') if a.strip()}
    return keys or None


from .demo_record import recording   # noqa: E402


@recording('screens')
def from_row(row):
    """the workbook job "demo-screens" (row: n, start, end, seed)"""
    from django.db import connection
    def d(v):
        try:
            return datetime.date.fromisoformat(str(v)[:10])
        except Exception:   # noqa: BLE001
            return None
    only = None
    keys = chosen_apps(row)
    if keys:   # v1.105.0 "Only these apps": the screens of the chosen apps and of the company core (Masters)
        from zeo.appkit.engine import REGISTRY
        from ZeoApps.services import app_of
        only = [lb for lb in REGISTRY if app_of(lb) is None or app_of(lb) in keys]
    st = fill(connection.schema_name, int(row.get('n') or 10), d(row.get('start')), d(row.get('end')), int(row.get('seed') or 7), only=only)
    return {'preventive_jobs': 1, **{k: v for k, v in st.items() if k != 'by_screen'}}
