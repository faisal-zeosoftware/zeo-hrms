"""ZEO Job Costing v1.100.0 – India: GST on claims and retention with the India pack of Accounting (CGST + SGST within the state, IGST between
states – the place of supply of works on immovable property is the site, IGST Act s.12(3)(a)); the TDS a customer deducts from our claims (TDS
under GST 2 % by government deductors, CGST Act s.51, on contracts above ₹2,50,000; income-tax TDS) and records it in Accounting against the
invoice; the income-tax TDS we deduct from subcontractors (Income-tax Act 2025 s.393(1), table item 6(i): 1 % individual / HUF, 2 % others, above
₹30,000 a bill or ₹1,00,000 in the year) and the TDS under GST when we are a deductor. Checked against the official texts (CBIC, Income Tax
Department) in November 2026 – the GST returns, Form 16A / GSTR-7 filing and the IRN e-invoice stay with the company's GST software."""
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from zeo.appkit.engine import Act, today

from . import phase2 as P2
from . import phase3 as P3
from . import reports as RP
from . import services as S
from .app import ACC, app, run
from .models import JobCostSettings, JobProfile, ProgressClaim, SubCertificate, Subcontract

D0 = Decimal(0)
dec, r2, must = S.dec, S.r2, S.must
on = S.features_on
GST_TDS_PCT = Decimal(2)            # 1 % CGST + 1 % SGST, or 2 % IGST (CGST Act s.51; the SGST Acts; IGST Act s.20)
GST_TDS_ABOVE = Decimal(250000)     # the total value of the taxable supply under the contract
IT_TDS_BILL, IT_TDS_YEAR = Decimal(30000), Decimal(100000)   # Income-tax Act 2025 s.393(1), table item 6(i)
ACCOUNTS = {'tds_receivable': ('1361', 'Income-tax TDS receivable (deducted by customers)', 'current_asset'),
            'gst_tds_receivable': ('1362', 'GST TDS receivable (deducted by customers)', 'current_asset'),
            'tds_payable': ('2340', 'Income-tax TDS payable', 'current_liability'),
            'gst_tds_payable': ('2341', 'GST TDS payable', 'current_liability')}


def india():
    return on('india_gst') and S.is_india()


def _account(key):
    code, name, group = ACCOUNTS[key]
    try:
        from ZeoLedger.closing import ensure_account
        ensure_account(code, name, group)
    except Exception:   # noqa: BLE001
        pass
    return code


def fy_start(d):
    """the Indian financial (tax) year starts on 1 April"""
    return date(d.year if d.month >= 4 else d.year - 1, 4, 1)


# ====================================================================== the TDS a customer deducts from our claim
def taxable_value(c):
    """the value of the invoice before GST: the work less advance recovered and deductions (and the retention when it is taxed on release)"""
    return c.this_claim - dec(c.advance_recovery) - dec(c.deductions) - (dec(c.retention) if P2.ret_vat(c.job) == 'release' else D0)


def gst_tds_applies(job, partner=None):
    """CGST Act s.51: a government deductor, a contract above ₹2,50,000 (before GST); none when the supplier and the place of supply are in one
    state and the customer is registered in another"""
    if not job.customer_gst_tds or dec(job.revised_value) <= GST_TDS_ABOVE:
        return False
    st = (JobCostSettings.get().gst_state or '').strip()
    site = (job.site_state or '').strip()
    cust = (getattr(partner or job.partner, 'state', '') or '').strip()[:2]
    return not (st and site and st == site and cust and cust != site)


def claim_tds(c):
    if not india():
        c.tds_gst = c.tds_income = D0
        return
    job = c.job
    base = taxable_value(c)
    c.tds_gst = r2(base * GST_TDS_PCT / 100) if base > 0 and gst_tds_applies(job, c.partner if c.partner_id else None) else D0
    c.tds_income = r2(base * dec(job.customer_it_tds_pct) / 100) if base > 0 else D0


P2.CLAIM_FNS.append(claim_tds)


@transaction.atomic
def record_tds(c, user=None):
    """the customer paid the invoice less the TDS: the TDS settles the invoice against the TDS receivable accounts (the credit in Form 26AS / GSTR-7A)"""
    must(c.status == 'invoiced' and c.doc_id, 'Invoice the claim first.')
    must(not c.tds_recorded, 'The TDS of this claim is already recorded.')
    must(dec(c.tds_gst) + dec(c.tds_income) > 0, 'No TDS on this claim.')
    from ZeoLedger import services as LS
    from ZeoLedger.models import Allocation, Document, GLAccount, Payment
    d = Document.objects.get(pk=c.doc_id)
    must(dec(d.balance) >= dec(c.tds_gst) + dec(c.tds_income), f'The invoice has {d.balance:,.2f} left – less than the TDS.')
    from ZeoLedger.closing import _settlement_journal
    for amt, key, label in ((c.tds_gst, 'gst_tds_receivable', 'TDS under GST'), (c.tds_income, 'tds_receivable', 'Income-tax TDS')):
        if dec(amt) <= 0:
            continue
        acc = GLAccount.objects.get(code=_account(key))
        p = Payment.objects.create(kind='receipt', partner=d.partner, date=today(), journal=_settlement_journal(), method='writeoff', amount=amt,
                                   currency=d.currency, rate=d.rate, contra_account=acc, reference=f'TDS {c.number}'[:40],
                                   notes=f'{label} deducted by the customer – {c.number}', created_by=user)
        Allocation.objects.create(payment=p, doc=d, amount=amt)
        LS.post_payment(p, user)
    c.tds_recorded = True
    c.save(update_fields=['tds_recorded'])
    app.event('claim', c.pk, f'TDS recorded: under GST {dec(c.tds_gst):,.2f}, income tax {dec(c.tds_income):,.2f}', user)
    return c


def a_record_tds(o, request, f):
    run(lambda: record_tds(o, request.user))
    return {'message': f'TDS {dec(o.tds_gst) + dec(o.tds_income):,.2f} recorded against invoice {o.doc_number}.'}


app.regs['claim'].actions.append(Act('tds', 'Record the TDS deducted by the customer', a_record_tds,
                                     lambda o, r: o.status == 'invoiced' and not o.tds_recorded and (dec(o.tds_gst) + dec(o.tds_income)) > 0 and app.any(r, *ACC),
                                     confirm='The TDS settles that part of the invoice against the TDS receivable accounts (1361 / 1362).',
                                     shown=lambda r: india()))
app.regs['claim'].info = tuple(app.regs['claim'].info) + ('tds_gst', 'tds_income', 'tds_recorded')


# ====================================================================== the TDS we deduct from a subcontractor
def sub_tds_lines(c, sc, job):
    if not india():
        return []
    out = []
    os_ = S.tax_code('purchase', 'OS')[0]
    c.tds_income = c.tds_gst = c.tds_base = D0
    pct = dec(sc.it_tds_pct)
    if pct > 0:
        fy = fy_start(today())
        year = SubCertificate.objects.filter(subcontract__supplier_id=sc.supplier_id, status='billed', period_to__gte=fy).exclude(pk=c.pk)
        before = dec(year.aggregate(s=Sum('this_cert'))['s'])
        taxed = dec(year.aggregate(s=Sum('tds_base'))['s'])
        if c.this_cert > IT_TDS_BILL or before + c.this_cert > IT_TDS_YEAR:
            c.tds_base = before + c.this_cert - taxed   # once over the yearly limit, the earlier bills of the year too
            c.tds_income = r2(c.tds_base * pct / 100)
    if c.tds_income:
        out.append({'description': f'Income-tax TDS {pct:g} % on {c.tds_base:,.2f} (Income-tax Act 2025 s.393(1), table item 6(i))', 'qty': -1,
                    'price': str(c.tds_income), 'tax_code': os_, 'account_code': _account('tds_payable')})
    s = JobCostSettings.get()
    if s.gst_tds_deductor and dec(sc.revised_value) > GST_TDS_ABOVE:
        st, site, sup = (s.gst_state or '').strip(), (job.site_state or '').strip(), (getattr(sc.supplier, 'state', '') or '').strip()[:2]
        if not (sup and site and sup == site and st and st != site):
            base = c.this_cert - dec(c.advance_recovery) - dec(c.back_charges) - (dec(c.retention) if P2.ret_vat(job) == 'release' else D0)
            c.tds_gst = r2(base * GST_TDS_PCT / 100) if base > 0 else D0
            if c.tds_gst:
                out.append({'description': f'TDS under GST {GST_TDS_PCT:g} % (CGST Act s.51)', 'qty': -1, 'price': str(c.tds_gst), 'tax_code': os_,
                            'account_code': _account('gst_tds_payable')})
    c.save(update_fields=['tds_income', 'tds_gst', 'tds_base'])
    return out


P3.BILL_FNS.append(sub_tds_lines)


# ====================================================================== report
def p8_reports(a, page):
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def tds(run_):
        rows = []
        for c in ProgressClaim.objects.filter(status='invoiced').select_related('job', 'job__partner').order_by('job__number', 'id'):
            if not (c.tds_gst or c.tds_income):
                continue
            rows.append({'side': 'Deducted by the customer', 'job': f'{c.job.number} {c.job.title}', 'party': str(c.partner or c.job.partner or ''),
                         'doc': c.doc_number, 'base': float(taxable_value(c)), 'gst': float(c.tds_gst), 'it': float(c.tds_income),
                         'state': 'Recorded' if c.tds_recorded else 'To record'})
        for c in SubCertificate.objects.filter(status='billed').select_related('subcontract', 'subcontract__job', 'subcontract__supplier'):
            if not (c.tds_gst or c.tds_income):
                continue
            j = c.subcontract.job
            rows.append({'side': 'Deducted by us', 'job': f'{j.number} {j.title}', 'party': str(c.subcontract.supplier), 'doc': c.doc_number,
                         'base': float(c.tds_base or c.this_cert), 'gst': float(c.tds_gst), 'it': float(c.tds_income), 'state': 'On the bill'})
        return ([('side', 'TDS', 'text'), ('job', 'Job', 'text'), ('party', 'Customer / subcontractor', 'text'), ('doc', 'Invoice / bill', 'text'),
                 ('base', 'On (before GST)', 'number'), ('gst', 'TDS under GST', 'number'), ('it', 'Income-tax TDS', 'number'), ('state', 'Status', 'text')],
                rows, {})
    return {'jc-tds': ('TDS on claims and subcontractor bills (India)', 'Job Costing', 'The TDS customers deduct from our claims and the TDS we deduct from '
                       'subcontractors, job-wise – to match Form 26AS / GSTR-7A and to file.', tds, None, acc)}


RP.EXTRA.append(p8_reports)

# ====================================================================== fields, settings and the feature
app.regs['job'].form = tuple(app.regs['job'].form) + ('site_state', 'customer_gst_tds', 'customer_it_tds_pct')
app.regs['subcontract'].form = tuple(app.regs['subcontract'].form) + ('it_tds_pct',)
app.settings_fields = tuple(app.settings_fields) + ('gst_state', 'gst_rate', 'gst_tds_deductor')
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features += [
    _F('india_gst', 'India – GST and TDS', 'Billing', 'With the India pack of Accounting: CGST + SGST or IGST on claims and retention by the state of the site; the TDS '
       'customers deduct (under GST and income tax) recorded against the invoice; income-tax TDS (and TDS under GST) deducted on subcontractor bills.',
       needs=('billing_methods',), settings=('gst_state', 'gst_rate', 'gst_tds_deductor'),
       fields={'job': ('site_state', 'customer_gst_tds', 'customer_it_tds_pct'), 'subcontract': ('it_tds_pct',), 'claim': ('tds_gst', 'tds_income', 'tds_recorded')},
       in_use=lambda: JobProfile.objects.exclude(site_state='').count() + Subcontract.objects.filter(it_tds_pct__gt=0).count()),
]
