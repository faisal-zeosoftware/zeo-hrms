"""ZEO Job Costing phase 3 (v1.96.0) – contract management: customer and subcontract variations, payment certificates and the customer
advance, subcontractor bids, subcontracts, certificates and the bill matched to the certified amount, back-charges, material price
adjustment, the forecast to complete and earned value, bank guarantees, foreign-currency contracts, site queries / snags / defects as
Projects tickets of the job, subcontractor HSE compliance and HSE back-charges, Property instalments tied to the construction progress,
handover and snags from Property inspections."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from zeo.appkit.engine import Act, AppError, Reg, today

from . import phase2 as P2
from . import reports as RP
from . import services as S
from .app import ACC, ALL, JOB_EXTRA, MGR, SITE, R, app, money, run, tbl
from .models import (Advance, BackCharge, CostCategory, EvSnapshot, Forecast, ForecastLine, JobCostSettings, JobGuarantee, JobProfile, PriceBase,
                     ProgressClaim, ProgressInstalment, RetentionEntry, SiteTicket, SubBid, SubCertificate, SubCertificateLine, Subcontract, SubcontractLine,
                     Variation, VariationLine)

D0 = Decimal(0)
dec, r2, must, JobError = S.dec, S.r2, S.must, S.JobError
on = S.features_on

P2.JOB_ACCOUNTS.update({
    'sub_retention_account': ('2120', 'Retention payable to subcontractors', 'current_liability', 'محتجزات مقاولي الباطن الدائنة'),
    'sub_advance_account': ('1320', 'Advances to suppliers', 'current_asset', 'دفعات مقدمة للموردين'),
})


def _call(hook, **kw):
    from zeo.appkit.engine import call
    return call(app, 'ZeoLedger', hook, **kw)


def _dims(job):
    try:
        from ZeoProjects.erp_links import dims_for
        return dims_for(job.project_id) or {}
    except Exception:   # noqa: BLE001
        return {}


SUB_RET_CAP_FN = [None]
BILL_FNS = []   # v1.100.0 fn(certificate, subcontract, job) → more bill lines


def _tax(use='sale'):
    return S.tax_code(use, 'SR')[0]   # v1.100.0 the company's own standard code (its country and rate)


# ====================================================================== variations
def var_totals(v):
    if v.lines.exists():
        v.value = r2(v.lines.aggregate(s=Sum('value'))['s'] or 0)
        v.cost = r2(v.lines.aggregate(s=Sum('cost'))['s'] or 0)
        v.save(update_fields=['value', 'cost'])
    return v


def refresh_contract(job):
    """the job's approved variations (customer) and each subcontract's approved variations"""
    job.variations = r2(job.variation_orders.filter(side='customer', status='approved').aggregate(s=Sum('value'))['s'] or 0)
    job.save(update_fields=['variations'])
    for sc in job.subcontracts.all():
        sc.variations = r2(sc.variation_orders.filter(status='approved').aggregate(s=Sum('value'))['s'] or 0)
        sc.save(update_fields=['variations'])


@transaction.atomic
def approve_variation(v, user=None):
    must(v.status in ('draft', 'submitted'), 'Only a draft or submitted variation is approved.')
    var_totals(v)
    must(v.value or v.cost, 'The variation has no price and no cost.')
    if v.side == 'subcontract':
        must(v.subcontract_id, 'Choose the subcontract.', 'subcontract')
    v.status, v.approved_date = 'approved', today()
    v.save(update_fields=['status', 'approved_date'])
    job = v.job
    if v.side == 'customer':
        P2.billing_from_estimate(job)
        from .models import BillingLine
        if dec(v.value):
            seq = (job.billing_lines.order_by('-sequence').values_list('sequence', flat=True).first() or 0) + 10
            pkg = v.lines.exclude(package=None).values_list('package_id', flat=True).first()
            BillingLine.objects.create(job=job, sequence=seq, description=f'{v.number} {v.title}'[:255], package_id=pkg, qty=1, unit='lot', rate=v.value,
                                       value=v.value, variation=True)
    else:
        seq = (v.subcontract.lines.order_by('-sequence').values_list('sequence', flat=True).first() or 0) + 10
        SubcontractLine.objects.create(subcontract=v.subcontract, sequence=seq, description=f'{v.number} {v.title}'[:255], qty=1, unit='lot', rate=v.value,
                                       value=v.value, variation=True)
    refresh_contract(job)
    S.sync_finance(job)
    S.rebuild(job)
    app.event('variation', v.pk, f'Approved: price {v.value:,.2f}, cost budget {v.cost:,.2f}', user)
    return v


def variation_budget(job):
    """approved customer variations raise the budget by their cost lines (package, category)"""
    out = defaultdict(lambda: D0)
    if not on('variations'):
        return out
    for v in job.variation_orders.filter(side='customer', status='approved').prefetch_related('lines'):
        lines = list(v.lines.all())
        if lines:
            for ln in lines:
                if dec(ln.cost):
                    out[(ln.package_id, (ln.category_id or getattr(S.default_category('material'), 'pk', None)))] += dec(ln.cost)
        elif dec(v.cost):
            out[(None, getattr(S.default_category('material'), 'pk', None))] += dec(v.cost)
    return out


S.BUDGET_EXTRA.append(variation_budget)


def variation_number(side='customer'):
    """v1.107.2 (QA 5/16 numbering): customer variations (VO) and subcontract variations (SVO) each have their own counter.
    Before, both took the next number of one counter – VO-00002, SVO-00003, VO-00004: each series had gaps. The SVO counter
    starts after the highest SVO number already given, so no number is repeated."""
    if side == 'customer':
        return app.next_number('variation', 'VO')
    import re
    Seq = app.sequence_model
    if not Seq.objects.filter(kind='variation_sub').exists():
        top = 0
        for n in Variation.objects.filter(number__startswith='SVO-').values_list('number', flat=True):
            m = re.search(r'(\d+)$', n or '')
            top = max(top, int(m.group(1))) if m else top
        Seq.objects.get_or_create(kind='variation_sub', defaults={'last': top})
    return app.next_number('variation_sub', 'SVO')


def var_saver(o, request, creating, old):
    if o.side == 'subcontract' and o.subcontract_id and o.subcontract.job_id != o.job_id:
        raise AppError('Choose a subcontract of this job.', 'subcontract')
    if creating and not o.number:
        o.number = variation_number(o.side)
    o.save()
    return o


def vline_saver(o, request, creating, old):
    if o.variation.status not in ('draft', 'submitted'):
        raise AppError('An approved variation is not changed.')
    if dec(o.rate) and dec(o.qty):
        o.value = r2(dec(o.qty) * dec(o.rate))
    o.save()
    var_totals(o.variation)
    return o


def a_var_submit(o, request, f):
    var_totals(o)
    o.status = 'submitted'
    o.save(update_fields=['status'])
    return {'message': f'{o.number} submitted.'}


def a_var_approve(o, request, f):
    run(lambda: approve_variation(o, request.user))
    return {'message': f'{o.number} approved – the contract is now {money(o.job.revised_value)}.' if o.side == 'customer'
            else f'{o.number} approved – the subcontract is now {money(o.subcontract.revised_value)}.'}


def a_var_reject(o, request, f):
    o.status = 'rejected'
    o.save(update_fields=['status'])
    return {'message': f'{o.number} rejected.'}


def from_change_requests(job, user=None):
    """a draft variation for each change request of the project approved by the customer (or by us) that has none yet"""
    CR = S._M('ZeoProjects.ChangeRequest')
    if CR is None:
        return 0
    have = set(job.variation_orders.exclude(change_request_id=None).values_list('change_request_id', flat=True))
    n = 0
    for cr in CR.objects.filter(project_id=job.project_id, status__in=('approved', 'customer_approved', 'done')).exclude(pk__in=have):
        v = Variation.objects.create(job=job, side='customer', title=cr.title[:200], reason='client', value=dec(cr.extra_amount), days=cr.extra_days or 0,
                                     change_request_id=cr.pk, number=app.next_number('variation', 'VO'), note=cr.description or '')
        app.event('variation', v.pk, f'From change request {cr.number}', user)
        n += 1
    return n


R(Reg('variation', Variation, 'Variation', 'Variations', 'Contract',
      cols=('number', 'job', 'side', 'subcontract', 'title', 'reason', 'value', 'cost', 'days', 'status', 'approved_date'),
      form=('job', 'side', 'subcontract', 'title', 'reason', 'value', 'cost', 'days', 'instructed_by', 'note'), manage=MGR, view=ALL, create=('jc_manager', 'jc_accounts'),
      search=('number', 'title', 'job__number'), filters=('status', 'side', 'reason', 'job'), title='number', subtitle='title', saver=var_saver,
      edit_when=lambda o: o.status in ('draft', 'submitted'), info=('change_request_id',), children=(('Lines', 'varline', 'variation'),),
      links={'change_request_id': 'jobcosting.change_requests'},
      actions=[Act('submit', 'Submit', a_var_submit, lambda o, r: o.status == 'draft', style='primary'),
               Act('approve', 'Approve', a_var_approve, lambda o, r: o.status in ('draft', 'submitted') and app.any(r, *MGR), style='primary',
                   confirm='A customer variation changes the contract value, adds a billing line and raises the budget by its cost; a subcontract variation '
                           'changes the subcontract value.'),
               Act('reject', 'Reject', a_var_reject, lambda o, r: o.status in ('draft', 'submitted') and app.any(r, *MGR), style='danger')],
      help='A change to the contract (customer) or to a subcontract with its price, cost budget and time. Only an approved variation changes the contract '
           'value and raises the budget.'))
R(Reg('varline', VariationLine, 'Variation line', 'Variation lines', 'Contract', cols=('description', 'package', 'category', 'qty', 'unit', 'rate', 'value', 'cost'),
      form=('variation', 'description', 'package', 'category', 'qty', 'unit', 'rate', 'value', 'cost'), manage=MGR, view=ALL, create=('jc_manager', 'jc_accounts'),
      child_of='variation', search=('description',), filters=(), title='description', saver=vline_saver, deletable=True, files=False,
      edit_when=lambda o: o.variation.status in ('draft', 'submitted')))
app.regs['job'].actions.append(Act('from_cr', 'Variations from change requests', lambda o, r, f: {'message': f'{from_change_requests(o, r.user)} variation(s) made.'},
                                   lambda o, r: app.any(r, *MGR), shown=lambda r: on('variations')))
try:
    from ZeoProjects.models import ChangeRequest as _CR
    app.provide('jobcosting.change_requests', lambda: _CR.objects.all(), lambda x: f'{x.number} {x.title}', ('number', 'title'))
except Exception:   # noqa: BLE001
    pass


# ====================================================================== the customer advance
def advance_recovery(c):
    """the % of the claim that recovers the invoiced advance(s), capped at what is left"""
    if not on('advances'):
        return D0
    total = D0
    rec_before = dec(c.job.claims.filter(status='invoiced').exclude(pk=c.pk).aggregate(s=Sum('advance_recovery'))['s'])
    for a in c.job.advances.filter(status__in=('invoiced', 'recovered')).order_by('id'):
        left = max(D0, dec(a.amount) - rec_before)
        rec_before = max(D0, rec_before - dec(a.amount))
        total += min(r2(dec(c.this_claim) * dec(a.recovery_pct) / 100), left)
    return r2(max(D0, total))


P2.ADVANCE_FN[0] = advance_recovery


def advance_left(job):
    inv = dec(job.advances.filter(status__in=('invoiced', 'recovered')).aggregate(s=Sum('amount'))['s'])
    rec = dec(job.claims.filter(status='invoiced').aggregate(s=Sum('advance_recovery'))['s'])
    return inv, rec, inv - rec


def adv_saver(o, request, creating, old):
    if not dec(o.amount) and dec(o.pct):
        o.amount = r2(o.job.revised_value * dec(o.pct) / 100)
    if creating and not o.number:
        o.number = app.next_number('advance', 'ADV')
    o.save()
    return o


@transaction.atomic
def invoice_advance(a, user=None):
    must(a.status == 'draft', 'The advance is invoiced already.')
    must(dec(a.amount) > 0, 'Enter the amount (or the %).', 'amount')
    must(a.job.partner_id, 'The job has no customer.')
    P2.ensure_accounts('advance_account')
    s = JobCostSettings.get()
    ln = {'description': f'Advance payment {a.job.number} {a.job.title}', 'qty': 1, 'price': str(a.amount), 'tax_code': _tax(), 'account_code': s.advance_account}
    dm = _dims(a.job)
    if dm:
        ln['dims'] = dm
    res = _call('make_doc', kind='invoice', partner_id=a.job.partner_id, date=today(), reference=a.number, source='jobcosting', source_ref=a.number,
                branch_id=a.job.branch_id, user=user, lines=[ln], currency=a.job.currency if a.job.rate != 1 else '')
    must(res is not None, 'Accounting is not active (or the link to it is off).')
    a.doc_id, a.doc_number, a.status = res['id'], res['number'], 'invoiced'
    a.save(update_fields=['doc_id', 'doc_number', 'status'])
    app.event('advance', a.pk, f'Invoiced as {res["number"]}', user)
    return res


def a_adv_invoice(o, request, f):
    res = run(lambda: invoice_advance(o, request.user))
    return {'message': f'Advance invoice {res["number"]} made.'}


R(Reg('advance', Advance, 'Advance payment', 'Advance payments', 'Contract', cols=('number', 'job', 'pct', 'amount', 'recovery_pct', 'status', 'doc_number', 'guarantee'),
      form=('job', 'pct', 'amount', 'recovery_pct', 'guarantee'), manage=ACC, view=ALL, create=ACC, search=('number', 'job__number'), filters=('status', 'job'),
      title='number', subtitle='job', saver=adv_saver, edit_when=lambda o: o.status == 'draft', info=('doc_number',),
      actions=[Act('invoice', 'Invoice the advance', a_adv_invoice, lambda o, r: o.status == 'draft' and app.any(r, *ACC), style='primary',
                   confirm='A tax invoice for the advance (to customer advances); each claim then recovers its % until it is all recovered.')],
      help="The customer's advance payment: invoiced once to customer advances, recovered as a % of each claim."))


# ====================================================================== subcontracts, bids, certificates, back-charges
def sub_saver(o, request, creating, old):
    if o.package_id and o.package.job_id != o.job_id:
        raise AppError('Choose a work package of this job.', 'package')
    if creating and not o.number:
        o.number = app.next_number('subcontract', 'SC')
    if not o.category_id:
        o.category = S.default_category('subcontract')
    o.save()
    return o


def sline_saver(o, request, creating, old):
    if dec(o.rate) and dec(o.qty):
        o.value = r2(dec(o.qty) * dec(o.rate))
    o.save()
    sc = o.subcontract
    if sc.status == 'draft':
        sc.value = r2(sc.lines.filter(variation=False).aggregate(s=Sum('value'))['s'] or 0)
        sc.save(update_fields=['value'])
    return o


def hse_problems(sc):
    """why the subcontractor is not HSE-compliant now (empty: compliant or no HSE link)"""
    if not on('hse_links'):
        return []
    C = S._M('ZeoHSE.Contractor')
    if C is None:
        return []
    c = C.objects.filter(pk=sc.hse_contractor_id).first() if sc.hse_contractor_id else C.objects.filter(partner_id=sc.supplier_id).first()
    if c is None:
        return ['not registered as an HSE contractor']
    out = []
    t = today()
    if c.status != 'approved':
        out.append(f'HSE approval: {c.get_status_display().lower()}')
    if c.insurance_expiry and c.insurance_expiry < t:
        out.append(f'insurance expired {c.insurance_expiry:%d/%m/%Y}')
    if c.licence_expiry and c.licence_expiry < t:
        out.append(f'trade licence expired {c.licence_expiry:%d/%m/%Y}')
    NC = S._M('ZeoHSE.Nonconformity')
    if NC is not None:
        n = NC.objects.filter(supplier=c, severity__in=('major', 'critical')).exclude(status__in=('closed', 'cancelled')).count()
        if n:
            out.append(f'{n} serious HSE non-conformit{"y" if n == 1 else "ies"} open')
    return out


def certified_before(sc, exclude=None):
    qs = sc.certificates.filter(status__in=('certified', 'billed'))
    if exclude:
        qs = qs.exclude(pk=exclude)
    last = qs.order_by('-period_to', '-id').first()
    return last


def prepare_cert(c):
    sc = c.subcontract
    prev = certified_before(sc, c.pk)
    prev_lines = {x.sub_line_id: x for x in prev.lines.all()} if prev else {}
    if not c.lines.exists():
        for sl in sc.lines.all():
            p = prev_lines.get(sl.pk)
            SubCertificateLine.objects.create(certificate=c, sub_line=sl, description=sl.description, value=sl.value,
                                              pct_to_date=dec(p.pct_to_date) if p else D0, previous=dec(p.to_date) if p else D0)
    gross = D0
    for ln in c.lines.all():
        ln.to_date = r2(dec(ln.value) * dec(ln.pct_to_date) / 100)
        ln.this_period = ln.to_date - dec(ln.previous)
        ln.save(update_fields=['to_date', 'this_period'])
        gross += ln.to_date
    c.gross_to_date = gross
    c.previous = dec(prev.gross_to_date) if prev else D0
    c.this_cert = c.gross_to_date - c.previous
    c.retention = r2(c.this_cert * dec(sc.retention_pct) / 100)
    if SUB_RET_CAP_FN[0]:   # v1.100.0 the retention limit of the subcontract
        c.retention = SUB_RET_CAP_FN[0](sc, c, c.retention)
    rec_before = dec(sc.certificates.filter(status__in=('certified', 'billed')).exclude(pk=c.pk).aggregate(s=Sum('advance_recovery'))['s'])
    c.advance_recovery = min(r2(c.this_cert * dec(sc.advance_recovery_pct) / 100), max(D0, dec(sc.advance) - rec_before))
    if c.status == 'draft':
        BackCharge.objects.filter(certificate=c, status='applied').update(status='open', certificate=None)
        open_bc = BackCharge.objects.filter(subcontract=sc, status='open')
        c.back_charges = r2(open_bc.aggregate(s=Sum('amount'))['s'] or 0)
    else:
        c.back_charges = r2(BackCharge.objects.filter(certificate=c).aggregate(s=Sum('amount'))['s'] or 0)
    c.net = c.this_cert - c.retention - c.advance_recovery - c.back_charges
    c.hse_warning = '; '.join(hse_problems(sc))[:255]
    c.save()
    return c


def cert_saver(o, request, creating, old):
    if creating:
        must_sc = o.subcontract
        if must_sc.status not in ('active', 'completed'):
            raise AppError('Activate the subcontract first.', 'subcontract')
        if o.subcontract.certificates.filter(status='draft').exclude(pk=o.pk).exists():
            raise AppError('A draft certificate of this subcontract is open – certify or delete it first.')
        o.number = o.number or app.next_number('subcert', 'SCC')
    o.save()
    prepare_cert(o)
    return o


def scline_saver(o, request, creating, old):
    if o.certificate.status != 'draft':
        raise AppError('A certified certificate is not changed.')
    if dec(o.pct_to_date) > 100 or dec(o.pct_to_date) < 0:
        raise AppError('Enter a % between 0 and 100.', 'pct_to_date')
    o.save()
    prepare_cert(o.certificate)
    return o


@transaction.atomic
def certify(c, user=None, override=''):
    must(c.status == 'draft', 'Only a draft certificate is certified.')
    prepare_cert(c)
    must(c.this_cert > 0 or c.back_charges > 0, 'Nothing certified this period.')
    s = JobCostSettings.get()
    if c.hse_warning and s.hse_hold == 'block' and on('hse_links'):
        must(override, f'Held for HSE compliance: {c.hse_warning}. A job manager may certify with a reason.', 'override')
        app.event('subcert', c.pk, f'HSE hold overridden: {override}', user)
    BackCharge.objects.filter(subcontract=c.subcontract, status='open').update(status='applied', certificate=c)
    c.status = 'certified'
    c.save(update_fields=['status'])
    S.rebuild(c.subcontract.job)
    app.event('subcert', c.pk, f'Certified: {c.this_cert:,.2f}, net {c.net:,.2f}', user)
    return c


@transaction.atomic
def bill_cert(c, user=None):
    """the supplier bill in Accounting matched to the certificate: the work certified, less retention, advance recovered and back-charges"""
    must(c.status == 'certified', 'Certify the certificate first.')
    sc, job = c.subcontract, c.subcontract.job
    P2.ensure_accounts('sub_retention_account', 'sub_advance_account')
    s = JobCostSettings.get()
    acct = S.category_account(sc.category) or '5300'
    try:   # v1.107.15 the subcontract cost account is made in the chart the first time (as the equipment, labour and accrual postings do):
        from ZeoLedger.closing import ensure_account   # a trading chart has no 5130 / 5300, and the bill line went to another account
        ensure_account(acct, getattr(sc.category, 'name', '') or 'Subcontract costs', 'cost_of_sales')
    except ImportError:
        pass
    tax, os_ = S.tax_code('purchase', 'SR', job, sc.supplier)[0], S.tax_code('purchase', 'OS')[0]   # v1.100.0 purchase codes on the bill
    dm = _dims(job)
    lines = [{'description': f'{sc.number} {sc.title} – work to {c.period_to:%d/%m/%Y} ({c.number})', 'qty': 1, 'price': str(c.this_cert), 'tax_code': tax,
              'account_code': acct}]
    if c.retention:
        lines.append({'description': f'Retention {sc.retention_pct} % held', 'qty': -1, 'price': str(c.retention),
                      'tax_code': os_ if P2.ret_vat(job) == 'full' else tax, 'account_code': s.sub_retention_account})
    if c.advance_recovery:
        lines.append({'description': 'Advance recovered', 'qty': -1, 'price': str(c.advance_recovery), 'tax_code': tax, 'account_code': s.sub_advance_account})
    for fn in BILL_FNS:   # v1.100.0 India: TDS deducted from the subcontractor
        lines += fn(c, sc, job) or []
    for bc in BackCharge.objects.filter(certificate=c):
        lines.append({'description': f'Back-charge: {bc.description}'[:200], 'qty': -1, 'price': str(bc.amount), 'tax_code': tax, 'account_code': acct})
    for x in lines:
        if dm:
            x['dims'] = dict(dm)
    res = _call('make_doc', kind='bill', partner_id=sc.supplier_id, date=today(), reference=c.number, supplier_ref=c.number, source='jobcosting', source_ref=c.number,
                branch_id=job.branch_id, user=user, lines=lines)
    must(res is not None, 'Accounting is not active (or the link to it is off) – the bill cannot be made.')
    c.doc_id, c.doc_number, c.status = res['id'], res['number'], 'billed'
    c.save(update_fields=['doc_id', 'doc_number', 'status'])
    if c.retention:
        RetentionEntry.objects.create(job=job, side='subcontractor', kind='held', date=today(), partner_id=sc.supplier_id, amount=c.retention, document=res['number'],
                                      source=c.number, due_date=sc.end_date)
    S.rebuild(job)
    app.event('subcert', c.pk, f'Billed as {res["number"]}', user)
    return res


def sub_retention_left(sc):
    qs = RetentionEntry.objects.filter(side='subcontractor', partner_id=sc.supplier_id, job=sc.job)
    h = dec(qs.filter(kind='held').aggregate(s=Sum('amount'))['s'])
    r = dec(qs.filter(kind='released').aggregate(s=Sum('amount'))['s'])
    return h - r


@transaction.atomic
def release_sub_retention(sc, amount=None, user=None):
    left = sub_retention_left(sc)
    amount = dec(amount) if amount not in (None, '') else left
    must(amount > 0 and amount <= left, f'Up to {left:,.2f} of retention is held.')
    open_t = sc.tickets.filter(kind__in=('snag', 'defect'), status='open').count()
    must(not open_t, f'{open_t} open snag / defect ticket(s) of this subcontractor – fix or charge them back first.')
    P2.ensure_accounts('sub_retention_account')
    s = JobCostSettings.get()
    res = _call('make_doc', kind='bill', partner_id=sc.supplier_id, date=today(), reference=f'{sc.number} retention', supplier_ref=f'{sc.number} RET',
                source='jobcosting', source_ref=sc.number, branch_id=sc.job.branch_id, user=user,
                lines=[{'description': f'Retention released – {sc.number} {sc.title}', 'qty': 1, 'price': str(amount),
                        'tax_code': P2.release_tax(sc.job, 'purchase', sc.supplier), 'account_code': s.sub_retention_account}])
    RetentionEntry.objects.create(job=sc.job, side='subcontractor', kind='released', date=today(), partner_id=sc.supplier_id, amount=amount,
                                  document=res['number'] if res else '', source=sc.number, doc_id=res['id'] if res else None)
    return amount, res


def _sub_rows(job):
    """subcontract cost: the certified work is actual cost; back-charges reduce it; the rest of the subcontract value is committed"""
    rows = []
    if not on('subcontracts'):
        return rows
    for sc in job.subcontracts.exclude(status='draft'):
        done = D0
        for c in sc.certificates.filter(status__in=('certified', 'billed')):
            done += dec(c.this_cert)
            if dec(c.this_cert):
                rows.append(dict(kind='actual', date=c.period_to, category=sc.category, package_id=sc.package_id, source_app='jobcosting', source_model='subcert',
                                 source_id=c.pk, source_line=None, document=c.doc_number or c.number, partner=str(sc.supplier)[:150],
                                 description=f'{sc.number} certificate {c.number}', qty=Decimal(1), amount=r2(c.this_cert)))
            for bc in BackCharge.objects.filter(certificate=c):
                rows.append(dict(kind='actual', date=c.period_to, category=sc.category, package_id=sc.package_id, source_app='jobcosting', source_model='backcharge',
                                 source_id=bc.pk, source_line=None, document=c.number, partner=str(sc.supplier)[:150],
                                 description=f'Back-charge: {bc.description}'[:255], qty=Decimal(1), amount=-r2(bc.amount)))
        left = dec(sc.revised_value) - done
        if sc.status == 'active' and left > 0:
            rows.append(dict(kind='commitment', date=sc.start_date or today(), category=sc.category, package_id=sc.package_id, source_app='jobcosting',
                             source_model='subcontract', source_id=sc.pk, source_line=None, document=sc.number, partner=str(sc.supplier)[:150],
                             description=f'{sc.title} – not yet certified', qty=Decimal(1), amount=r2(left)))
    return rows


S.EXTRA_SOURCES.append(_sub_rows)

_old_sub_ret = P2._sub_retention


def _sub_retention_all(job):
    """subcontractor retention: Purchase's and the subcontract certificates'"""
    qs = RetentionEntry.objects.filter(job=job, side='subcontractor')
    own = dec(qs.filter(kind='held').aggregate(s=Sum('amount'))['s']) - dec(qs.filter(kind='released').aggregate(s=Sum('amount'))['s'])
    return _old_sub_ret(job) + own


P2._sub_retention = _sub_retention_all


def a_sub_activate(o, request, f):
    if not o.lines.exists() and not dec(o.value):
        raise AppError('Add the scope lines (or the value) first.')
    if not dec(o.value):
        o.value = r2(o.lines.aggregate(s=Sum('value'))['s'] or 0)
    if not o.lines.exists():
        SubcontractLine.objects.create(subcontract=o, description=o.title[:255], qty=1, unit='lot', rate=o.value, value=o.value)
    o.status = 'active'
    o.save(update_fields=['status', 'value'])
    S.rebuild(o.job)
    probs = hse_problems(o)
    return {'message': f'{o.number} active – {money(o.value)} committed on the job.' + (f' HSE: {"; ".join(probs)}.' if probs else '')}


def a_sub_complete(o, request, f):
    o.status = 'completed'
    o.save(update_fields=['status'])
    S.rebuild(o.job)
    return {'message': f'{o.number} completed – what was not certified is no longer committed.'}


def a_sub_release(o, request, f):
    amt, res = run(lambda: release_sub_retention(o, f.n('amount'), request.user))
    return {'message': f'{money(amt)} retention released' + (f' – bill {res["number"]}.' if res else '.')}


def a_cert_certify(o, request, f):
    run(lambda: certify(o, request.user, f.s('override')))
    return {'message': f'{o.number} certified: {money(o.this_cert)}; net {money(o.net)}.' + (f' HSE: {o.hse_warning}.' if o.hse_warning else '')}


def a_cert_bill(o, request, f):
    res = run(lambda: bill_cert(o, request.user))
    return {'message': f'Bill {res["number"]} made for the certified {money(o.net)} (before VAT).'}


def a_cert_calc(o, request, f):
    prepare_cert(o)
    return {'message': f'{o.number}: this certificate {money(o.this_cert)}, net {money(o.net)}.'}


def cert_extra(o, request):
    out = {'tables': [tbl('Certificate', [('gross', 'Gross to date', 'number'), ('previous', 'Certified before', 'number'), ('this', 'This certificate', 'number'),
                                          ('retention', 'Retention', 'number'), ('advance', 'Advance recovered', 'number'), ('back', 'Back-charges', 'number'),
                                          ('net', 'Net before VAT', 'number')],
                          [{'gross': o.gross_to_date, 'previous': o.previous, 'this': o.this_cert, 'retention': o.retention, 'advance': o.advance_recovery,
                            'back': o.back_charges, 'net': o.net}])]}
    if o.hse_warning:
        out['warnings'] = [f'HSE compliance: {o.hse_warning}']
    return out


def sub_extra(o, request):
    done = dec(o.certificates.filter(status__in=('certified', 'billed')).aggregate(s=Sum('this_cert'))['s'])
    out = {'tables': [tbl('Subcontract figures', [('value', 'Value', 'number'), ('variations', 'Variations', 'number'), ('revised', 'Revised value', 'number'),
                                                  ('certified', 'Certified', 'number'), ('left', 'Still to certify', 'number'), ('retention', 'Retention held', 'number'),
                                                  ('back', 'Back-charges open', 'number')],
                          [{'value': o.value, 'variations': o.variations, 'revised': o.revised_value, 'certified': done, 'left': o.revised_value - done,
                            'retention': sub_retention_left(o), 'back': dec(o.back_charges_list.filter(status='open').aggregate(s=Sum('amount'))['s'])}])]}
    probs = hse_problems(o)
    if probs:
        out['warnings'] = ['HSE compliance: ' + '; '.join(probs)]
    return out


@transaction.atomic
def award_bid(b, user=None):
    must(b.status == 'received', 'Only a received bid is awarded.')
    sc = Subcontract.objects.create(job=b.job, supplier=b.supplier, title=b.scope[:200], package=b.package, category=S.default_category('subcontract'),
                                    value=b.amount, bid=b, number=app.next_number('subcontract', 'SC'),
                                    retention_pct=b.job.retention_pct or 0)
    SubcontractLine.objects.create(subcontract=sc, description=b.scope[:255], qty=1, unit='lot', rate=b.amount, value=b.amount)
    b.status = 'awarded'
    b.save(update_fields=['status'])
    SubBid.objects.filter(job=b.job, package=b.package, scope=b.scope, status='received').exclude(pk=b.pk).update(status='lost')
    return sc


def a_bid_award(o, request, f):
    sc = run(lambda: award_bid(o, request.user))
    return {'message': f'Awarded – subcontract {sc.number} made (draft).', 'open': {'reg': 'subcontract', 'id': sc.pk}}


R(Reg('subbid', SubBid, 'Subcontractor bid', 'Subcontractor bids', 'Subcontracts', cols=('job', 'package', 'scope', 'supplier', 'amount', 'duration_days', 'received', 'status'),
      form=('job', 'package', 'scope', 'supplier', 'amount', 'duration_days', 'received', 'note'), manage=MGR, view=ALL, create=MGR, search=('scope', 'supplier__name', 'job__number'),
      filters=('status', 'job'), title='scope', subtitle='supplier', edit_when=lambda o: o.status == 'received', deletable=True,
      actions=[Act('award', 'Award', a_bid_award, lambda o, r: o.status == 'received' and app.any(r, *MGR), style='primary',
                   confirm='The bid becomes the subcontract; the other bids for the same scope are marked not awarded.')],
      help='Bids of subcontractors for a scope of the job, compared side by side; the awarded bid becomes the subcontract.'))
R(Reg('subcontract', Subcontract, 'Subcontract', 'Subcontracts', 'Subcontracts',
      cols=('number', 'job', 'supplier', 'title', 'package', 'value', 'variations', 'retention_pct', 'status'),
      form=('job', 'supplier', 'title', 'package', 'category', 'value', 'retention_pct', 'advance', 'advance_recovery_pct', 'start_date', 'end_date', 'hse_contractor_id', 'note'),
      manage=MGR, view=ALL, create=MGR, search=('number', 'title', 'supplier__name', 'job__number'), filters=('status', 'job', 'supplier'), title='number', subtitle='title',
      saver=sub_saver, extra=sub_extra, info=('variations', 'bid'), links={'hse_contractor_id': 'jobcosting.hse_contractors'},
      children=(('Scope lines', 'sline', 'subcontract'), ('Certificates', 'subcert', 'subcontract'), ('Back-charges', 'backcharge', 'subcontract'),
                ('Variations', 'variation', 'subcontract')),
      actions=[Act('activate', 'Activate', a_sub_activate, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary',
                   confirm='The subcontract value is committed on the job (its budget is checked by the job reports).'),
               Act('complete', 'Completed', a_sub_complete, lambda o, r: o.status == 'active' and app.any(r, *MGR)),
               Act('release', 'Release retention', a_sub_release, lambda o, r: sub_retention_left(o) > 0 and app.any(r, *ACC),
                   fields=(('amount', 'Amount (empty: all that is held)', 'decimal', False),), confirm='A supplier bill for the retention released.')],
      help='A subcontract of the job: scope lines, value, retention and advance; certified period by period and billed.'))
R(Reg('sline', SubcontractLine, 'Scope line', 'Scope lines', 'Subcontracts', cols=('sequence', 'description', 'qty', 'unit', 'rate', 'value', 'variation'),
      form=('subcontract', 'sequence', 'description', 'qty', 'unit', 'rate', 'value'), manage=MGR, view=ALL, child_of='subcontract', search=('description',), filters=(),
      title='description', saver=sline_saver, deletable=True, files=False, edit_when=lambda o: o.subcontract.status == 'draft'))
R(Reg('subcert', SubCertificate, 'Subcontractor certificate', 'Subcontractor certificates', 'Subcontracts',
      cols=('number', 'subcontract', 'period_to', 'this_cert', 'retention', 'back_charges', 'net', 'status', 'doc_number'),
      form=('subcontract', 'period_to', 'note'), manage=('jc_manager', 'jc_accounts', 'jc_site'), view=ALL, create=('jc_manager', 'jc_accounts', 'jc_site'),
      search=('number', 'subcontract__number', 'subcontract__supplier__name'), filters=('status', 'subcontract'), title='number', subtitle='subcontract', saver=cert_saver,
      extra=cert_extra, edit_when=lambda o: o.status == 'draft', info=('gross_to_date', 'previous', 'this_cert', 'retention', 'advance_recovery', 'back_charges', 'net',
                                                                       'hse_warning', 'doc_number'),
      children=(('Lines', 'scline', 'certificate'), ('Back-charges', 'backcharge', 'certificate')),
      actions=[Act('calc', 'Calculate', a_cert_calc, lambda o, r: o.status == 'draft'),
               Act('certify', 'Certify', a_cert_certify, lambda o, r: o.status == 'draft' and app.any(r, *MGR, 'jc_accounts'), style='primary',
                   fields=(('override', 'Reason to certify while held for HSE (job manager)', 'text', False),),
                   confirm='The work certified becomes job cost; the open back-charges of the subcontractor are taken on this certificate.'),
               Act('bill', 'Make the bill', a_cert_bill, lambda o, r: o.status == 'certified' and app.any(r, *ACC), style='primary',
                   confirm='The supplier bill in Accounting for the certified work, less retention, advance recovered and back-charges.')],
      help="A subcontractor's certificate: % to date per scope line less certified before, retention, advance recovery and back-charges; the bill is made from it."))
R(Reg('scline', SubCertificateLine, 'Certificate line', 'Certificate lines', 'Subcontracts', cols=('description', 'value', 'pct_to_date', 'to_date', 'previous', 'this_period'),
      form=('certificate', 'pct_to_date'), manage=('jc_manager', 'jc_accounts', 'jc_site'), view=ALL, create='none', child_of='certificate', search=('description',),
      filters=(), title='description', saver=scline_saver, files=False))
R(Reg('backcharge', BackCharge, 'Back-charge', 'Back-charges', 'Subcontracts', cols=('date', 'subcontract', 'kind', 'description', 'amount', 'status', 'certificate'),
      form=('subcontract', 'date', 'kind', 'description', 'amount', 'ticket_id', 'hse_reference'), manage=MGR, view=ALL, create=('jc_manager', 'jc_site'),
      search=('description', 'subcontract__number'), filters=('status', 'kind'), title='description', edit_when=lambda o: o.status == 'open', deletable=True, files=True,
      defaults=lambda o, r: o.date or setattr(o, 'date', today()),
      help='A cost charged back to a subcontractor – a snag or defect fixed by others, an HSE violation, damage – taken on its next certificate.'))
try:
    from ZeoHSE.models import Contractor as _HC
    app.provide('jobcosting.hse_contractors', lambda: _HC.objects.filter(is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'))
except Exception:   # noqa: BLE001
    pass


# ====================================================================== material price adjustment
def last_purchase_price(product_id):
    OL = S._M('ZeoPurchase.OrderLine')
    if OL is None or not product_id:
        return None
    ln = OL.objects.filter(product_id=product_id, price__gt=0).exclude(order__status__in=('draft', 'cancelled')).order_by('-order__date', '-id').first()
    return dec(ln.price) if ln else None


def adjust(pb):
    """beyond the threshold: (market rate − base rate ± the threshold band) × quantity; inside it nothing"""
    if pb.source == 'purchase':
        p = last_purchase_price(pb.product_id)
        if p is not None:
            pb.current_rate = p
    pb.checked_on = today()
    base, cur, thr = dec(pb.base_rate), dec(pb.current_rate), dec(pb.threshold_pct)
    adj = D0
    if base and cur:
        band = base * thr / 100
        if cur > base + band:
            adj = (cur - base - band) * dec(pb.qty)
        elif cur < base - band:
            adj = (cur - base + band) * dec(pb.qty)
    pb.adjustment = r2(adj)
    pb.save()
    return pb


def a_pb_check(o, request, f):
    adjust(o)
    return {'message': f'Market rate {o.current_rate:,.4f} against base {o.base_rate:,.4f}: adjustment {money(o.adjustment)}.'}


def a_pb_bill(o, request, f):
    adjust(o)
    if not o.adjustment:
        raise AppError('Within the threshold – nothing to adjust.')
    v = Variation.objects.create(job=o.job, side='customer', title=f'Price adjustment – {o.description}'[:200], reason='price', value=o.adjustment,
                                 number=app.next_number('variation', 'VO'),
                                 note=f'Base {o.base_rate} / market {o.current_rate} on {o.checked_on:%d/%m/%Y}, threshold {o.threshold_pct} %, quantity {o.qty}')
    o.variation = v
    o.save(update_fields=['variation'])
    return {'message': f'Variation {v.number} made for {money(o.adjustment)} – approve it to bill it.', 'open': {'reg': 'variation', 'id': v.pk}}


R(Reg('pricebase', PriceBase, 'Price adjustment item', 'Price adjustment', 'Contract',
      cols=('job', 'description', 'unit', 'base_rate', 'threshold_pct', 'qty', 'current_rate', 'checked_on', 'adjustment', 'variation'),
      form=('job', 'product', 'description', 'unit', 'base_rate', 'threshold_pct', 'qty', 'source', 'current_rate'), manage=ACC, view=ALL, create=ACC,
      search=('description', 'job__number'), filters=('job', 'source'), title='description', subtitle='job', deletable=True, files=True,
      actions=[Act('check', 'Check the market rate', a_pb_check, lambda o, r: app.any(r, *ACC)),
               Act('bill', 'Bill as a variation', a_pb_bill, lambda o, r: o.variation_id is None and app.any(r, *ACC), style='primary')],
      help='Materials with a price adjustment clause (steel, copper, cement …): base rate, market rate and the threshold; beyond the threshold the '
           'difference × quantity becomes a variation.'))


# ====================================================================== forecast to complete and earned value
@transaction.atomic
def make_forecast(job, user=None):
    """a draft forecast: per category the revised budget, cost to date, committed and the estimate to complete (what the budget still has, at least
    the open commitments)"""
    rb = S.revised_budget(job)
    sp = S.spent(job)
    by = defaultdict(lambda: [D0, D0, D0])
    for (wp, c), v in rb.items():
        by[c][0] += v
    for (wp, c), (a, cm) in sp.items():
        by[c][1] += a
        by[c][2] += cm
    f = Forecast.objects.create(job=job, as_of=today(), number=app.next_number('forecast', 'FC'))
    for cid, (b, a, cm) in by.items():
        if cid is None or not (b or a or cm):
            continue
        etc = max(D0, b - a - cm)
        ForecastLine.objects.create(forecast=f, category_id=cid, budget=r2(b), actual=r2(a), committed=r2(cm), to_complete=r2(etc), eac=r2(a + cm + etc),
                                    variance=r2(b - (a + cm + etc)))
    fc_totals(f)
    return f


def fc_totals(f):
    agg = f.lines.aggregate(b=Sum('budget'), a=Sum('actual'), c=Sum('committed'), t=Sum('to_complete'), e=Sum('eac'))
    f.budget, f.actual, f.committed, f.to_complete, f.eac = (r2(agg[k] or 0) for k in ('b', 'a', 'c', 't', 'e'))
    f.save()
    return f


def fline_saver(o, request, creating, old):
    if o.forecast.status != 'draft':
        raise AppError('An approved forecast is not changed – make a new one.')
    if dec(o.to_complete) < 0:
        raise AppError('The estimate to complete is not negative.', 'to_complete')
    o.eac = r2(dec(o.actual) + dec(o.committed) + dec(o.to_complete))
    o.variance = r2(dec(o.budget) - o.eac)
    o.save()
    fc_totals(o.forecast)
    return o


def a_fc_approve(o, request, f):
    fc_totals(o)
    Forecast.objects.filter(job=o.job, status='approved').update(status='superseded')
    o.status = 'approved'
    o.save(update_fields=['status'])
    app.event('forecast', o.pk, f'Approved: cost at completion {o.eac:,.2f}', request.user)
    return {'message': f'{o.number} approved – the job forecast at completion is now {money(o.eac)}.'}


def a_job_forecast(o, request, f):
    fc = run(lambda: make_forecast(o, request.user))
    return {'message': f'Forecast {fc.number} made (draft) – enter the estimate to complete per category and approve it.', 'open': {'reg': 'forecast', 'id': fc.pk}}


def earned_pct(job, on_=None):
    """the job's progress: task quantities (when used), else the certified progress, else cost to cost"""
    on_ = on_ or today()
    if on('task_progress'):
        p = dec(P2.job_progress(job))
        if p:
            return min(Decimal(100), p)
    last = job.claims.filter(status__in=('certified', 'invoiced'), period_to__lte=on_).order_by('-period_to', '-id').first()
    if last and job.revised_value:
        return min(Decimal(100), dec(last.gross_to_date) * 100 / dec(job.revised_value))
    f = S.figures(job, on_)
    return min(Decimal(100), dec(f['cost']) * 100 / dec(f['eac'])) if f['eac'] else D0


def planned_pct(job, on_):
    if not job.start_date or not job.end_date or job.end_date <= job.start_date:
        return D0
    if on_ <= job.start_date:
        return D0
    if on_ >= job.end_date:
        return Decimal(100)
    return Decimal((on_ - job.start_date).days * 100) / Decimal((job.end_date - job.start_date).days)


def ev_snapshot(job, on_=None):
    on_ = on_ or today()
    bac = sum(S.revised_budget(job).values(), D0)
    pp, ep = planned_pct(job, on_), earned_pct(job, on_)
    pv, ev = r2(bac * pp / 100), r2(bac * ep / 100)
    ac = r2(S.figures(job, on_)['cost'])
    cpi = (ev / ac).quantize(Decimal('0.001')) if ac else D0
    spi = (ev / pv).quantize(Decimal('0.001')) if pv else D0
    snap, _ = EvSnapshot.objects.update_or_create(job=job, date=on_, defaults=dict(bac=r2(bac), planned_pct=pp.quantize(Decimal('0.001')),
                                                                                   earned_pct=ep.quantize(Decimal('0.001')), pv=pv, ev=ev, ac=ac, cpi=cpi, spi=spi,
                                                                                   eac=r2(bac / cpi) if cpi else D0))
    return snap


def a_job_ev(o, request, f):
    s_ = ev_snapshot(o, f.dt('date') or today())
    return {'message': f'Earned value {money(s_.ev)}, planned {money(s_.pv)}, actual {money(s_.ac)} – CPI {s_.cpi}, SPI {s_.spi}.'}


R(Reg('forecast', Forecast, 'Forecast at completion', 'Forecasts', 'Control', cols=('number', 'job', 'as_of', 'budget', 'actual', 'committed', 'to_complete', 'eac', 'status'),
      form=('job', 'as_of', 'note'), manage=MGR, view=ALL, create='none', search=('number', 'job__number'), filters=('status', 'job'), title='number', subtitle='job',
      edit_when=lambda o: o.status == 'draft', info=('budget', 'actual', 'committed', 'to_complete', 'eac'), children=(('Categories', 'fline', 'forecast'),),
      actions=[Act('approve', 'Approve', a_fc_approve, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary',
                   confirm="Its total becomes the job's cost at completion (profit forecast, % of completion, the loss provision).")],
      help='The forecast at completion: per category the cost to date, committed and the estimate to complete. Approved, it is the job forecast.'))
R(Reg('fline', ForecastLine, 'Forecast line', 'Forecast lines', 'Control', cols=('category', 'budget', 'actual', 'committed', 'to_complete', 'eac', 'variance'),
      form=('forecast', 'to_complete'), manage=MGR, view=ALL, create='none', child_of='forecast', search=(), filters=(), title='category', saver=fline_saver, files=False))
R(Reg('evsnap', EvSnapshot, 'Earned value', 'Earned value', 'Control', cols=('date', 'job', 'bac', 'planned_pct', 'earned_pct', 'pv', 'ev', 'ac', 'cpi', 'spi', 'eac'),
      form=(), manage=MGR, view=ALL, create='none', search=('job__number',), filters=('job',), title='date', deletable=True, files=False,
      help='Planned value (the budget × the time elapsed), earned value (the budget × the progress), actual cost; CPI and SPI below 1 are behind.'))
app.regs['job'].actions += [
    Act('forecast', 'Forecast at completion', a_job_forecast, lambda o, r: o.status != 'closed' and app.any(r, *MGR), shown=lambda r: on('forecast_ev')),
    Act('ev', 'Earned value today', a_job_ev, lambda o, r: app.any(r, *ALL), fields=(('date', 'On (empty: today)', 'date', False),), shown=lambda r: on('forecast_ev')),
]


# ====================================================================== guarantees
def guar_warnings(job):
    days = JobCostSettings.get().guarantee_warn_days or 30
    lim = today() + timedelta(days=days)
    out = []
    for g in job.guarantees.filter(status__in=('open', 'extended'), expiry__lte=lim):
        out.append(f'{g.get_kind_display()} guarantee {g.number} ({money(g.amount)}) '
                   + ('expired' if g.expiry < today() else 'expires') + f' {g.expiry:%d/%m/%Y}')
    return out


def a_guar_extend(o, request, f):
    o.expiry = f.dt('expiry', True, 'New expiry')
    o.status = 'extended'
    o.save(update_fields=['expiry', 'status'])
    return {'message': f'Extended to {o.expiry:%d/%m/%Y}.'}


def a_guar_release(o, request, f):
    o.status = 'released'
    o.save(update_fields=['status'])
    return {'message': 'Released.'}


R(Reg('guarantee', JobGuarantee, 'Bank guarantee', 'Bank guarantees', 'Contract',
      cols=('job', 'direction', 'kind', 'number', 'bank', 'amount', 'currency', 'expiry', 'status', 'subcontract'),
      form=('job', 'direction', 'kind', 'subcontract', 'bank', 'number', 'amount', 'currency', 'issued', 'expiry', 'lclg_id', 'note'), manage=ACC, view=ALL, create=ACC,
      search=('number', 'bank', 'job__number'), filters=('status', 'kind', 'direction', 'job'), title='number', subtitle='job', files=True,
      links={'lclg_id': 'jobcosting.lclg'},
      actions=[Act('extend', 'Extend', a_guar_extend, lambda o, r: o.status in ('open', 'extended') and app.any(r, *ACC), fields=(('expiry', 'New expiry', 'date', True),)),
               Act('release', 'Released', a_guar_release, lambda o, r: o.status in ('open', 'extended') and app.any(r, *ACC))],
      help='Bank guarantees of the job – performance, advance payment, retention – given to the customer or received from subcontractors; the job warns before '
           'they expire. The bank side (facility, margin, commission) stays in Accounting › Letters of guarantee.'))
try:
    from ZeoLedger.models import LcLg as _LG
    app.provide('jobcosting.lclg', lambda: _LG.objects.filter(kind='lg'), lambda x: f'{x.number} {x.get_purpose_display()} {x.amount:,.2f}', ('number',))
except Exception:   # noqa: BLE001
    pass


# ====================================================================== site queries, snags and defects (Projects tickets)
def make_ticket(t, user=None):
    """the Projects ticket of a site ticket (kind, project, task)"""
    TK = S._M('ZeoProjects.Ticket')
    if TK is None:
        return None
    try:
        from ZeoProjects import services as ZP
        tk = ZP.create_ticket(subject=f'{t.get_kind_display()}: {t.subject}'[:255], description=t.description or '', user=user, ticket_kind=t.kind,
                              priority='high' if t.kind == 'defect' else 'medium')
    except Exception as e:   # noqa: BLE001
        raise JobError(getattr(e, 'message', str(e)))
    TK.objects.filter(pk=tk.pk).update(project_id=t.job.project_id, task_id=t.task_id)
    return tk.pk


DUE_DAYS = {'site_query': 7, 'snag': 14, 'defect': 14}


def st_saver(o, request, creating, old):
    if creating:
        o.raised = o.raised or today()
        o.reply_due = o.reply_due or o.raised + timedelta(days=DUE_DAYS.get(o.kind, 7))
        if o.subcontract_id and o.subcontract.job_id != o.job_id:
            raise AppError('Choose a subcontract of this job.', 'subcontract')
        o.save()
        o.ticket_id = run(lambda: make_ticket(o, request.user))
        o.save(update_fields=['ticket_id'])
        return o
    o.save()
    return o


def close_ticket(t, answer='', user=None):
    t.answered, t.status = today(), 'closed'
    if answer:
        t.answer = answer
    t.save(update_fields=['answered', 'status', 'answer'])
    TK = S._M('ZeoProjects.Ticket')
    if TK is not None and t.ticket_id:
        TK.objects.filter(pk=t.ticket_id).update(stage='resolved', resolution_note=(answer or t.answer or '')[:2000])


def a_st_close(o, request, f):
    close_ticket(o, f.s('answer'), request.user)
    late = o.reply_due and o.answered > o.reply_due
    return {'message': ('Answered' if o.kind == 'site_query' else 'Fixed') + (f' – {(o.answered - o.reply_due).days} day(s) late.' if late else '.')}


def a_st_charge(o, request, f):
    if not o.subcontract_id:
        raise AppError('Choose the responsible subcontractor first.', 'subcontract')
    amt = f.n('amount') or o.fix_cost
    if not amt:
        raise AppError('Enter the cost to fix.', 'amount')
    bc = BackCharge.objects.create(subcontract=o.subcontract, date=today(), kind=o.kind if o.kind in ('snag', 'defect') else 'other',
                                   description=f'{o.get_kind_display()}: {o.subject}'[:255], amount=amt, ticket_id=o.ticket_id)
    o.back_charge, o.fix_cost = bc, amt
    o.save(update_fields=['back_charge', 'fix_cost'])
    return {'message': f'{money(amt)} charged back to {o.subcontract.supplier} on the next certificate.'}


def open_defects(job):
    if not on('site_tickets'):
        return []
    n = job.site_tickets.filter(kind='defect', status='open').count()
    return [f'{n} open defect(s)'] if n else []


P2.RELEASE_CHECKS.append(open_defects)


def _ticket_rows(job):
    """hours (approved work logs) and parts on the tickets of the job's project: job cost – defects and snags to Defects and warranty"""
    rows = []
    if not on('site_tickets'):
        return rows
    TK, WL, JP = S._M('ZeoProjects.Ticket'), S._M('ZeoProjects.WorkLog'), S._M('ZeoProjects.JobPart')
    if TK is None:
        return rows
    defcat = CostCategory.objects.filter(code='OH-DEF').first() or S.default_category('overhead')
    lab, mat = S.default_category('labour'), S.default_category('material')
    kinds = dict(TK.objects.filter(project_id=job.project_id).values_list('pk', 'ticket_kind'))
    if not kinds:
        return rows
    for w in WL.objects.filter(ticket_id__in=kinds, status='approved').select_related('ticket', 'employee') if WL else []:
        amt = dec(w.cost_amount) + dec(w.travel_cost) + dec(w.other_charges)
        if amt:
            rows.append(dict(kind='actual', date=w.date, category=defcat if kinds[w.ticket_id] in ('snag', 'defect') else lab, package_id=None, source_app='projects',
                             source_model='worklog', source_id=w.pk, source_line=None, document=w.ticket.number, partner=S._emp(w.employee),
                             description=f'Ticket {w.ticket.number}: {w.hours} h'[:255], qty=dec(w.hours), amount=r2(amt)))
    for p in JP.objects.filter(ticket_id__in=kinds).select_related('ticket') if JP else []:
        amt = r2(dec(p.qty) * dec(p.unit_cost))
        if amt:
            rows.append(dict(kind='actual', date=p.created_at.date(), category=defcat if kinds[p.ticket_id] in ('snag', 'defect') else mat, package_id=None,
                             source_app='projects', source_model='jobpart', source_id=p.pk, source_line=None, document=p.ticket.number, partner='',
                             description=f'Ticket {p.ticket.number}: {p.name}'[:255], qty=dec(p.qty), amount=amt))
    return rows


S.EXTRA_SOURCES.append(_ticket_rows)

R(Reg('siteticket', SiteTicket, 'Site ticket', 'Site queries, snags and defects', 'Site',
      cols=('raised', 'job', 'kind', 'subject', 'location', 'subcontract', 'reply_due', 'answered', 'status', 'fix_cost'),
      form=('job', 'kind', 'subject', 'description', 'task_id', 'location', 'subcontract', 'reply_due', 'fix_cost'), manage=('jc_manager', 'jc_site'), view=ALL,
      create=('jc_manager', 'jc_site'), search=('subject', 'location', 'job__number'), filters=('kind', 'status', 'job'), title='subject', subtitle='job', saver=st_saver,
      edit_when=lambda o: o.status == 'open', info=('ticket_id', 'answer', 'back_charge', 'property_inspection_id'), files=True,
      links={'task_id': 'jobcosting.tasks', 'ticket_id': 'jobcosting.tickets'},
      actions=[Act('close', 'Answered / fixed', a_st_close, lambda o, r: o.status == 'open' and app.any(r, *MGR, 'jc_site'), style='primary',
                   fields=(('answer', 'Answer / what was done', 'text', False),)),
               Act('charge', 'Charge back', a_st_charge, lambda o, r: o.back_charge_id is None and o.kind in ('snag', 'defect') and app.any(r, *MGR),
                   fields=(('amount', 'Cost to fix (empty: the cost entered)', 'decimal', False),),
                   confirm="The cost to fix goes on the responsible subcontractor's next certificate.")],
      help='Site queries (RFI) with the answer due date – a late answer is the record for a time or cost claim; snags before handover; defects in the '
           'defects period (open defects stop the release of retention). Each is a Projects ticket of the job, with its work logs and parts as job cost.'))
try:
    from ZeoProjects.models import Ticket as _TK
    app.provide('jobcosting.tickets', lambda: _TK.objects.exclude(project_id=None), lambda x: f'{x.number} {x.subject}', ('number', 'subject'))
except Exception:   # noqa: BLE001
    pass


# ====================================================================== Property: instalments on progress, handover, snags
def _sales_of(job):
    SC, U = S._M('ZeoProperty.SaleContract'), S._M('ZeoProperty.Unit')
    if SC is None or not (job.property_building_id or job.property_unit_id):
        return []
    qs = SC.objects.exclude(status__in=('draft', 'cancelled'))
    if job.property_unit_id:
        qs = qs.filter(unit_id=job.property_unit_id)
    else:
        qs = qs.filter(unit__building_id=job.property_building_id)
    return list(qs.select_related('unit'))


def certified_progress(job):
    last = job.claims.filter(status__in=('certified', 'invoiced')).order_by('-period_to', '-id').first()
    if last and job.revised_value:
        return min(Decimal(100), dec(last.gross_to_date) * 100 / dec(job.revised_value))
    return dec(P2.job_progress(job)) if on('task_progress') else D0


@transaction.atomic
def progress_instalments(job, user=None):
    """plan items of the buyers' sale contracts with a completion % ({"label": "On 30 % completion", "percent": 10, "progress": 30}): when the
    job's certified progress reaches it, the instalment's billing record falls due today"""
    if not on('property_links'):
        return 0, 0
    PB = S._M('ZeoProperty.Bill')
    for sc in _sales_of(job):
        for i, p in enumerate(sc.plan or []):
            if p.get('progress') not in (None, ''):
                ProgressInstalment.objects.get_or_create(sale_id=sc.pk, plan_index=i, defaults=dict(job=job, label=(p.get('label') or f'Instalment {i + 1}')[:120],
                                                                                                     progress_pct=dec(p.get('progress'))))
    pct = certified_progress(job)
    n = 0
    for pi in job.instalments.filter(reached_on=None, progress_pct__lte=pct):
        pi.reached_on = today()
        if PB is not None:
            b = PB.objects.filter(sale_id=pi.sale_id, description__startswith=pi.label).exclude(status__in=('void', 'paid')).order_by('id').first()
            if b is not None:
                PB.objects.filter(pk=b.pk).update(due_date=today())
                pi.bill_id = b.pk
        pi.save()
        n += 1
    return job.instalments.count(), n


def a_job_instalments(o, request, f):
    total, n = run(lambda: progress_instalments(o, request.user))
    return {'message': f'{total} instalment(s) on progress; {n} reached now ({certified_progress(o):.2f} % certified) – due today.'}


_inv_claim = P2.invoice_claim


def _invoice_claim_then_instalments(c, user=None, on=None):
    res = _inv_claim(c, user, on=on)   # v1.101.0 the invoice date passed on
    try:
        progress_instalments(c.job, user)
    except Exception:   # noqa: BLE001 – the claim is invoiced whatever happens to the Property link
        pass
    return res


P2.invoice_claim = _invoice_claim_then_instalments


def handover_ready(job, user=None):
    """a completed job: each sold unit it builds gets "Construction completed" ticked on its handover checklist"""
    n = 0
    for sc in _sales_of(job):
        items = list(sc.handover or [])
        tag = f'Construction completed ({job.number})'
        if not any(x.get('item') == tag for x in items):
            items.append({'item': tag, 'done': True, 'date': str(today())})
            type(sc).objects.filter(pk=sc.pk).update(handover=items)
            n += 1
    return n


def a_job_handover(o, request, f):
    if o.status not in ('completed', 'closed'):
        raise AppError('Set the job to completed first.')
    n = handover_ready(o, request.user)
    return {'message': f'{n} sold unit(s) marked construction completed – ready for handover.'}


def snags_from_inspections(job, user=None):
    """findings of the snag inspections (Property) of the units the job builds → snag tickets (before handover) or defects (after) of the job"""
    I = S._M('ZeoProperty.Inspection')
    if I is None or not (job.property_building_id or job.property_unit_id):
        return 0
    qs = I.objects.filter(kind='snag').exclude(status='cancelled')
    qs = qs.filter(unit_id=job.property_unit_id) if job.property_unit_id else qs.filter(unit__building_id=job.property_building_id)
    n = 0
    for ins in qs.select_related('unit', 'sale'):
        for k, it in enumerate(ins.items or []):
            if it.get('condition') in (None, '', 'ok'):
                continue
            subj = f'{ins.unit.label} – {it.get("room", "")} {it.get("item", "")}'.strip()[:255]
            if SiteTicket.objects.filter(job=job, property_inspection_id=ins.pk, subject=subj).exists():
                continue
            handed = getattr(ins.sale, 'handed_over_on', None) if ins.sale_id else None
            t = SiteTicket(job=job, kind='defect' if handed else 'snag', subject=subj, description=it.get('note') or '', location=ins.unit.label,
                           raised=ins.scheduled_on or today(), fix_cost=dec(it.get('cost')), property_inspection_id=ins.pk)
            t.reply_due = t.raised + timedelta(days=DUE_DAYS[t.kind])
            t.save()
            t.ticket_id = make_ticket(t, user)
            t.save(update_fields=['ticket_id'])
            n += 1
    return n


def a_job_snags(o, request, f):
    n = run(lambda: snags_from_inspections(o, request.user))
    return {'message': f'{n} snag / defect ticket(s) made from the Property inspections.'}


app.regs['job'].actions += [
    Act('instalments', 'Property instalments on progress', a_job_instalments, lambda o, r: bool(o.property_building_id or o.property_unit_id) and app.any(r, *ACC),
        shown=lambda r: on('property_links')),
    Act('handover', 'Units ready for handover', a_job_handover, lambda o, r: bool(o.property_building_id or o.property_unit_id) and app.any(r, *MGR),
        shown=lambda r: on('property_links')),
    Act('snags', 'Snags from Property inspections', a_job_snags, lambda o, r: bool(o.property_building_id or o.property_unit_id) and app.any(r, *MGR, 'jc_site'),
        shown=lambda r: on('property_links') and on('site_tickets')),
]


# ====================================================================== the job page
def fx_figures(job):
    inv = job.claims.filter(status='invoiced')
    billed_fx = dec(inv.aggregate(s=Sum('this_claim'))['s'])
    billed_base = dec(job.entries.filter(kind='revenue', source_model='claim').aggregate(s=Sum('amount'))['s'])
    return {'currency': job.currency, 'rate': job.rate, 'contract_fx': r2(job.revised_value), 'contract_base': r2(job.revised_base), 'billed_fx': r2(billed_fx),
            'billed_base': r2(billed_base), 'fx_diff': r2(billed_base - billed_fx * job.rate)}


def job_extra_p3(o, request):
    out = {'tables': [], 'warnings': []}
    if on('variations'):
        vs = o.variation_orders.filter(side='customer')
        out['tables'].append(tbl('Variations', [('approved', 'Approved', 'number'), ('pending', 'Waiting for approval', 'number'), ('cost', 'Budget added', 'number'),
                                                ('days', 'Time added (days)', 'number')],
                                 [{'approved': dec(vs.filter(status='approved').aggregate(s=Sum('value'))['s']),
                                   'pending': dec(vs.filter(status__in=('draft', 'submitted')).aggregate(s=Sum('value'))['s']),
                                   'cost': dec(vs.filter(status='approved').aggregate(s=Sum('cost'))['s']),
                                   'days': vs.filter(status='approved').aggregate(s=Sum('days'))['s'] or 0}]))
    if on('advances') and o.advances.exists():
        inv, rec, left = advance_left(o)
        out['tables'].append(tbl('Advance', [('invoiced', 'Advance invoiced', 'number'), ('recovered', 'Recovered', 'number'), ('left', 'Still to recover', 'number')],
                                 [{'invoiced': inv, 'recovered': rec, 'left': left}]))
    if on('subcontracts') and o.subcontracts.exists():
        rows = []
        for sc in o.subcontracts.exclude(status='draft'):
            done = dec(sc.certificates.filter(status__in=('certified', 'billed')).aggregate(s=Sum('this_cert'))['s'])
            rows.append({'sc': f'{sc.number} {sc.supplier}', 'value': sc.revised_value, 'certified': done, 'left': sc.revised_value - done,
                         'retention': sub_retention_left(sc), 'status': sc.get_status_display()})
            p = hse_problems(sc)
            if p:
                out['warnings'].append(f'{sc.number} {sc.supplier} – HSE: ' + '; '.join(p))
        out['tables'].append(tbl('Subcontracts', [('sc', 'Subcontract', 'text'), ('value', 'Revised value', 'number'), ('certified', 'Certified', 'number'),
                                                  ('left', 'Still to certify', 'number'), ('retention', 'Retention held', 'number'), ('status', 'Status', 'text')], rows))
    if on('forecast_ev'):
        ev = o.ev_snapshots.first()
        fc = o.forecasts.filter(status='approved').first()
        if ev or fc:
            out['tables'].append(tbl('Forecast and earned value', [('eac', 'Forecast at completion', 'number'), ('cpi', 'CPI', 'number'), ('spi', 'SPI', 'number'),
                                                                   ('ev', 'Earned value', 'number'), ('pv', 'Planned value', 'number')],
                                     [{'eac': fc.eac if fc else S.figures(o)['eac'], 'cpi': ev.cpi if ev else 0, 'spi': ev.spi if ev else 0, 'ev': ev.ev if ev else 0,
                                       'pv': ev.pv if ev else 0}]))
            if ev and ev.cpi and ev.cpi < 1:
                out['warnings'].append(f'CPI {ev.cpi}: the work done cost more than its budget.')
    if on('guarantees'):
        out['warnings'] += guar_warnings(o)
    if on('foreign_currency') and o.rate != 1:
        x = fx_figures(o)
        out['tables'].append(tbl(f'Contract in {o.currency}', [('contract_fx', f'Contract ({o.currency})', 'number'), ('rate', 'Contract rate', 'number'),
                                                               ('contract_base', 'Contract (company currency)', 'number'), ('billed_fx', f'Billed ({o.currency})', 'number'),
                                                               ('billed_base', 'Billed (company currency)', 'number'), ('fx_diff', 'Exchange difference', 'number')], [x]))
    if on('site_tickets'):
        late = o.site_tickets.filter(status='open', reply_due__lt=today()).count()
        if late:
            out['warnings'].append(f'{late} site ticket(s) past the answer / fix date.')
    if not out['warnings']:
        out.pop('warnings')
    return out


JOB_EXTRA.append(job_extra_p3)
app.regs['job'].children = tuple(app.regs['job'].children) + (('Variations', 'variation', 'job'), ('Subcontracts', 'subcontract', 'job'),
                                                                ('Site tickets', 'siteticket', 'job'), ('Guarantees', 'guarantee', 'job'),
                                                                ('Forecasts', 'forecast', 'job'))
app.regs['job'].form = tuple(app.regs['job'].form) + ('fx_rate',)
app.regs['claim'].form = tuple(app.regs['claim'].form) + ('materials_on_site', 'certified_amount', 'cert_number', 'cert_date')


def _open_items_p3(job):
    out = []
    if on('subcontracts'):
        n = job.subcontracts.filter(status='active').count()
        if n:
            out.append(f'{n} active subcontract(s)')
    if on('site_tickets'):
        n = job.site_tickets.filter(status='open').count()
        if n:
            out.append(f'{n} open site query / snag / defect(s)')
    return out


_old_open = S.open_items


def _open_items(job):
    return _old_open(job) + _open_items_p3(job)


S.open_items = _open_items


# ====================================================================== reports
def p3_reports(a, page):
    codes = [a.code(r) for r, _ in a.roles]
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def f(x):
        return float(x or 0)

    def variations(run_):
        rows = [{'number': v.number, 'job': v.job.number, 'side': v.get_side_display(), 'party': str(v.subcontract.supplier) if v.subcontract_id else str(v.job.partner or ''),
                 'title': v.title, 'reason': v.get_reason_display(), 'value': f(v.value), 'cost': f(v.cost), 'margin': f(dec(v.value) - dec(v.cost)), 'days': v.days,
                 'status': v.get_status_display()} for v in Variation.objects.select_related('job', 'subcontract__supplier', 'job__partner')]
        return ([('number', 'Variation', 'text'), ('job', 'Job', 'text'), ('side', 'Side', 'text'), ('party', 'Customer / subcontractor', 'text'), ('title', 'Title', 'text'),
                 ('reason', 'Reason', 'text'), ('value', 'Price', 'number'), ('cost', 'Cost budget', 'number'), ('margin', 'Margin', 'number'), ('days', 'Days', 'number'),
                 ('status', 'Status', 'text')], rows, {'filters': ['job', 'status', 'side']})

    def subcontracts(run_):
        rows = []
        for sc in Subcontract.objects.exclude(status='draft').select_related('job', 'supplier'):
            certs = sc.certificates.filter(status__in=('certified', 'billed'))
            done = dec(certs.aggregate(s=Sum('this_cert'))['s'])
            rows.append({'number': sc.number, 'job': sc.job.number, 'supplier': str(sc.supplier), 'value': f(sc.value), 'variations': f(sc.variations),
                         'certified': f(done), 'billed': f(sc.certificates.filter(status='billed').aggregate(s=Sum('net'))['s']), 'retention': f(sub_retention_left(sc)),
                         'back': f(BackCharge.objects.filter(subcontract=sc, status='applied').aggregate(s=Sum('amount'))['s']),
                         'left': f(sc.revised_value - done), 'status': sc.get_status_display()})
        return ([('number', 'Subcontract', 'text'), ('job', 'Job', 'text'), ('supplier', 'Subcontractor', 'text'), ('value', 'Value', 'number'), ('variations', 'Variations', 'number'),
                 ('certified', 'Certified', 'number'), ('billed', 'Billed (net)', 'number'), ('retention', 'Retention held', 'number'), ('back', 'Back-charged', 'number'),
                 ('left', 'Still to certify', 'number'), ('status', 'Status', 'text')], rows, {'filters': ['job', 'supplier']})

    def forecast(run_):
        rows = []
        for j in JobProfile.objects.exclude(status='closed'):
            fi = S.figures(j)
            ev = j.ev_snapshots.first()
            fc = j.forecasts.filter(status='approved').first()
            rows.append({'job': f'{j.number} {j.title}', 'contract': f(fi['revised']), 'budget': f(fi['budget']), 'cost': f(fi['cost']), 'committed': f(fi['committed']),
                         'eac': f(fi['eac']), 'variance': f(fi['budget'] - fi['eac']), 'margin': f(fi['margin']), 'forecast': fc.number if fc else '',
                         'cpi': f(ev.cpi) if ev else 0, 'spi': f(ev.spi) if ev else 0})
        return ([('job', 'Job', 'text'), ('contract', 'Contract', 'number'), ('budget', 'Revised budget', 'number'), ('cost', 'Cost to date', 'number'),
                 ('committed', 'Committed', 'number'), ('eac', 'Forecast at completion', 'number'), ('variance', 'Budget − forecast', 'number'),
                 ('margin', 'Forecast margin', 'number'), ('forecast', 'Approved forecast', 'text'), ('cpi', 'CPI', 'number'), ('spi', 'SPI', 'number')],
                rows, {'no_totals': ('cpi', 'spi')})

    def guarantees(run_):
        t = today()
        rows = [{'job': g.job.number, 'direction': g.get_direction_display(), 'kind': g.get_kind_display(), 'number': g.number, 'bank': g.bank, 'amount': f(g.amount),
                 'currency': g.currency, 'expiry': g.expiry.strftime('%d/%m/%Y'), 'days': (g.expiry - t).days, 'status': g.get_status_display()}
                for g in JobGuarantee.objects.select_related('job').order_by('expiry')]
        return ([('job', 'Job', 'text'), ('direction', 'Direction', 'text'), ('kind', 'Kind', 'text'), ('number', 'Number', 'text'), ('bank', 'Bank', 'text'),
                 ('amount', 'Amount', 'number'), ('currency', 'Currency', 'text'), ('expiry', 'Expiry', 'text'), ('days', 'Days to expiry', 'number'),
                 ('status', 'Status', 'text')], rows, {'no_totals': ('days',), 'filters': ['job', 'status']})

    def tickets(run_):
        t = today()
        rows = []
        for x in SiteTicket.objects.select_related('job', 'subcontract__supplier'):
            end = x.answered or t
            rows.append({'job': x.job.number, 'kind': x.get_kind_display(), 'subject': x.subject, 'location': x.location,
                         'responsible': str(x.subcontract.supplier) if x.subcontract_id else '', 'raised': x.raised.strftime('%d/%m/%Y'),
                         'due': x.reply_due.strftime('%d/%m/%Y') if x.reply_due else '', 'days': (end - x.raised).days,
                         'late': max(0, (end - x.reply_due).days) if x.reply_due else 0, 'cost': f(x.fix_cost), 'status': x.get_status_display()})
        return ([('job', 'Job', 'text'), ('kind', 'Kind', 'text'), ('subject', 'Subject', 'text'), ('location', 'Location', 'text'), ('responsible', 'Responsible', 'text'),
                 ('raised', 'Raised', 'text'), ('due', 'Due', 'text'), ('days', 'Days open', 'number'), ('late', 'Days late', 'number'), ('cost', 'Cost to fix', 'number'),
                 ('status', 'Status', 'text')], rows, {'no_totals': ('days', 'late'), 'filters': ['job', 'kind', 'status']})

    def fxr(run_):
        rows = []
        for j in JobProfile.objects.exclude(status='closed').exclude(fx_rate=1):
            x = fx_figures(j)
            rows.append({'job': f'{j.number} {j.title}', 'currency': j.currency, 'rate': f(x['rate']), 'contract_fx': f(x['contract_fx']), 'contract_base': f(x['contract_base']),
                         'billed_fx': f(x['billed_fx']), 'billed_base': f(x['billed_base']), 'fx_diff': f(x['fx_diff'])})
        return ([('job', 'Job', 'text'), ('currency', 'Currency', 'text'), ('rate', 'Contract rate', 'number'), ('contract_fx', 'Contract (currency)', 'number'),
                 ('contract_base', 'Contract (company currency)', 'number'), ('billed_fx', 'Billed (currency)', 'number'),
                 ('billed_base', 'Billed (company currency)', 'number'), ('fx_diff', 'Exchange difference', 'number')], rows, {'no_totals': ('rate',)})

    return {'jc-variations': ('Variations register', 'Job Costing', 'Customer and subcontract variations with price, cost budget, margin, time and status.',
                              variations, None, codes),
            'jc-subcontracts': ('Subcontract ledger', 'Job Costing', 'Each subcontract: value, variations, certified, billed, retention held, back-charged, still to certify.',
                                subcontracts, None, codes),
            'jc-forecast': ('Forecast at completion and earned value', 'Job Costing', 'Budget, cost to date, committed, forecast at completion, variance, margin, CPI, SPI.',
                            forecast, None, codes),
            'jc-guarantees': ('Bank guarantees', 'Job Costing', 'Guarantees given and received with the days to expiry.', guarantees, None, acc),
            'jc-tickets': ('Site queries, snags and defects', 'Job Costing', 'Days open and days late against the due date, the responsible subcontractor, the cost to fix.',
                           tickets, None, codes),
            'jc-fx': ('Foreign-currency contracts', 'Job Costing', 'Contract and billing in the contract currency and the company currency; the exchange difference.',
                      fxr, None, acc)}


RP.EXTRA.append(p3_reports)

# ====================================================================== settings and features
app.settings_fields = tuple(app.settings_fields) + ('sub_retention_account', 'sub_advance_account', 'hse_hold', 'guarantee_warn_days')
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features += [
    _F('variations', 'Variations', 'Contract', 'Customer and subcontract variations with price, cost budget and time; an approved one changes the contract, '
       'adds a billing line and raises the budget. Change requests of Projects become variations.', regs=('variation', 'varline'),
       in_use=lambda: Variation.objects.count()),
    _F('advances', 'Advance payments', 'Contract', "The customer's advance invoiced once and recovered as a % of each claim.", regs=('advance',),
       needs=('billing_methods',), in_use=lambda: Advance.objects.count()),
    _F('certificates', 'Payment certificates', 'Contract', "Claims certified by the consultant: certificate number and date, the certified amount when it differs "
       'from the claim, materials on site.', fields={'claim': ('materials_on_site', 'certified_amount', 'cert_number', 'cert_date')}, needs=('billing_methods',),
       in_use=lambda: ProgressClaim.objects.exclude(cert_number='').count()),
    _F('subcontracts', 'Subcontracts', 'Subcontracts', 'Bids, subcontracts with scope lines, certificates with retention, advance recovery and back-charges, the '
       'supplier bill made from the certificate; subcontractor HSE compliance when HSE is linked.', regs=('subbid', 'subcontract', 'sline', 'subcert', 'scline', 'backcharge'),
       in_use=lambda: Subcontract.objects.count()),
    _F('price_adjustment', 'Material price adjustment', 'Contract', 'Base and market rates of materials with a threshold; beyond it the difference becomes a variation.',
       regs=('pricebase',), needs=('variations',), in_use=lambda: PriceBase.objects.count()),
    _F('forecast_ev', 'Forecast and earned value', 'Control', 'The forecast to complete per category (approved, it is the job forecast) and earned value with '
       'CPI and SPI.', regs=('forecast', 'fline', 'evsnap'), in_use=lambda: Forecast.objects.count() + EvSnapshot.objects.count()),
    _F('guarantees', 'Bank guarantees', 'Contract', 'Performance, advance and retention guarantees given and received, with warnings before they expire.',
       regs=('guarantee',), in_use=lambda: JobGuarantee.objects.count()),
    _F('foreign_currency', 'Foreign-currency contracts', 'Contract', 'A contract in another currency: its rate, claims invoiced in that currency, the exchange '
       'difference.', fields={'job': ('fx_rate',)}, in_use=lambda: JobProfile.objects.exclude(fx_rate=1).count()),
    _F('site_tickets', 'Site queries, snags and defects', 'Site', 'Site queries (RFI), snags and defects as Projects tickets of the job, the answer due date, '
       'charge-back to the subcontractor; open defects stop the release of retention; ticket hours and parts are job cost.', regs=('siteticket',),
       in_use=lambda: SiteTicket.objects.count()),
]
