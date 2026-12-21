"""ZEO Job Costing phase 2 (v1.95.0): site material requests, billing plans and claims for the five billing methods, customer and
subcontractor retention, % of completion revenue with over/under billing and the loss provision, the job cash flow into the cash forecast,
quotation to production (Make lines), task quantities driving progress, HSE permits on tasks, the fully loaded labour rate and the
payroll true-up."""
import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.db.models.signals import pre_save
from django.utils import timezone

from zeo.appkit.engine import Act, AppError, Reg, add_months, today

from . import labour as LB
from . import reports as RP
from . import services as S
from .app import ACC, ALL, EST, JOB_EXTRA, MGR, SITE, R, app, money, run, tbl
from .models import (BillingLine, CashPlanLine, ClaimLine, CostCategory, Delay, EmployeeCostItem, Estimate, EstimateLine, JobCostEntry, JobCostSettings,
                     JobProductionLink, JobProfile, MaterialRequest, MaterialRequestLine, PayrollTrueUp, ProgressClaim, RetentionEntry, RevenueRun,
                     TaskMeasure, WorkPackage)

D0 = Decimal(0)
dec, r2, must, JobError = S.dec, S.r2, S.must, S.JobError


# ====================================================================== site material requests
@transaction.atomic
def mr_issue(mr, user=None):
    """issue what the store has (a posted stock issue to the job); what is short goes to a purchase request"""
    must(mr.status in ('approved',), 'Approve the request first.')
    Doc, Line = S._M('ZeoInventory.StockDoc'), S._M('ZeoInventory.StockDocLine')
    must(Doc is not None, 'Inventory is not installed.')
    must(mr.warehouse_id, 'Choose the store to issue from.', 'warehouse')
    from ZeoInventory import services as IS
    short = []
    doc = None
    for ln in mr.lines.select_related('product'):
        try:
            have = Decimal(IS.available(ln.product, mr.warehouse))
        except Exception:   # noqa: BLE001
            have = D0
        q = min(dec(ln.qty) - dec(ln.issued), have)
        if q > 0:
            if doc is None:
                doc = Doc.objects.create(kind='consumption', date=S.today(), warehouse_id=mr.warehouse_id, project_id=mr.job.project_id,
                                         reference=mr.number, charge_to=mr.job.number, branch_id=mr.job.branch_id, note=f'Site request {mr.number}')
            Line.objects.create(doc=doc, product=ln.product, qty=q, cost_category_id=ln.category_id or getattr(S.category_for_item(ln.product_id), 'pk', None),
                                work_package_id=mr.package_id)
            ln.issued = dec(ln.issued) + q
            ln.save(update_fields=['issued'])
        rest = dec(ln.qty) - dec(ln.issued)
        if rest > 0:
            short.append({'product': ln.product_id, 'qty': str(rest), 'note': f'{mr.job.number} {ln.note}'.strip()})
    if doc is not None:
        try:
            IS.post(doc, user)
        except Exception as e:   # noqa: BLE001
            raise JobError(getattr(e, 'message', str(e)))
        mr.stock_doc_id = doc.pk
    if short:
        PR = S._M('ZeoPurchase.Request')
        if PR is not None:
            pr = PR.objects.create(date=S.today(), needed_by=mr.needed_by, requested_by=user if user and user.is_authenticated else None,
                                   department=f'{mr.job.number} {mr.job.title}'[:120], warehouse_id=mr.warehouse_id, lines=short, source='requisition',
                                   note=f'Short from site request {mr.number}')
            try:
                from ZeoPurchase.app import app as PA
                pr.number = PA.next_number('request', 'PR')
                pr.save(update_fields=['number'])
            except Exception:   # noqa: BLE001
                pass
            mr.purchase_request_id = pr.pk
    mr.status = 'issued' if not short else 'ordered'
    mr.save()
    S.rebuild(mr.job)
    return doc, short


def mr_check(o, request, old):
    if o.package_id and o.package.job_id != o.job_id:
        raise AppError('Choose a work package of this job.', 'package')


def a_mr_submit(o, request, f):
    if not o.lines.exists():
        raise AppError('Add the items.')
    o.status = 'submitted'
    o.save(update_fields=['status'])
    return {'message': f'{o.number} submitted.'}


def a_mr_approve(o, request, f):
    o.status = 'approved'
    o.save(update_fields=['status'])
    return {'message': f'{o.number} approved.'}


def a_mr_issue(o, request, f):
    doc, short = run(lambda: mr_issue(o, request.user))
    msg = (f'Issued on {doc.number}. ' if doc else '') + (f'{len(short)} item(s) short – sent to Purchase as a request.' if short else 'Everything issued.')
    return {'message': msg}


R(Reg('mreq', MaterialRequest, 'Site material request', 'Site material requests', 'Site',
      cols=('number', 'job', 'package', 'date', 'needed_by', 'warehouse', 'status', 'requested_by'),
      form=('job', 'package', 'task_id', 'needed_by', 'warehouse', 'note'), number=('mreq', 'MR'), manage=MGR, view=ALL, create=tuple(r for r in ALL if r != 'jc_viewer'),   # v1.106.9 a viewer reads only
      search=('number', 'job__number', 'note'), filters=('status', 'job'), title='number', subtitle='job', check=mr_check,
      defaults=lambda o, r: (setattr(o, 'requested_by', r.user), setattr(o, 'date', today())), edit_when=lambda o: o.status == 'draft',
      own=(('requested_by', 'user'),), own_edit=True, info=('stock_doc_id', 'purchase_request_id'), children=(('Items', 'mrline', 'request'),),
      actions=[Act('submit', 'Submit', a_mr_submit, lambda o, r: o.status == 'draft', style='primary'),
               Act('approve', 'Approve', a_mr_approve, lambda o, r: o.status == 'submitted' and app.any(r, *MGR), style='primary'),
               Act('issue', 'Issue from the store', a_mr_issue, lambda o, r: o.status == 'approved' and app.any(r, *MGR, 'jc_site'), style='primary',
                   confirm='What the store has is issued to the job (a posted stock issue); what is short goes to Purchase as a request.')],
      help='Material asked for by the site: issued from the store to the job, the rest bought.'))
R(Reg('mrline', MaterialRequestLine, 'Item', 'Items', 'Site', cols=('product', 'qty', 'category', 'issued', 'note'), form=('request', 'product', 'qty', 'category', 'note'),
      manage=MGR, view=ALL, create=ALL, child_of='request', search=('product__name',), filters=(), title='product', deletable=True, files=False,
      edit_when=lambda o: o.request.status == 'draft'))


# ====================================================================== billing plan and claims
def billing_from_estimate(job, user=None):
    """the billing lines of a job from its estimate (one per normal line; unit price: qty × rate; others: the amount)"""
    if job.billing_lines.exists() or not job.estimate_id:
        return 0
    n = 0
    for ln in EstimateLine.objects.filter(estimate_id=job.estimate_id).exclude(line_kind__in=('provisional', 'optional')):
        wp = WorkPackage.objects.filter(job=job, code=(ln.package or 'GEN').upper()[:20]).first()
        BillingLine.objects.create(job=job, sequence=ln.sequence, description=ln.description[:255], package=wp, estimate_line_id=ln.pk, qty=ln.qty, unit=ln.unit,
                                   rate=ln.unit_price, value=ln.amount)
        n += 1
    return n


def claimed_before(job, exclude=None):
    qs = job.claims.filter(status__in=('certified', 'invoiced'))
    if exclude:
        qs = qs.exclude(pk=exclude)
    return dec(qs.aggregate(s=Sum('gross_to_date'))['s'] and qs.order_by('-period_to', '-id').first().gross_to_date)


def prepare_claim(c):
    """the lines and amounts of a claim for its method"""
    job = c.job
    s = JobCostSettings.get()
    prev_claim = job.claims.filter(status__in=('certified', 'invoiced')).exclude(pk=c.pk).order_by('-period_to', '-id').first()
    prev_lines = {x.billing_line_id: x for x in prev_claim.lines.all()} if prev_claim else {}
    if c.method in ('progress', 'unit_price', 'milestone'):
        billing_from_estimate(job)
        if not c.lines.exists():
            for bl in job.billing_lines.all():
                p = prev_lines.get(bl.pk)
                pct = dec(p.pct_to_date) if p else D0
                if c.method == 'progress' and bl.package_id and dec(bl.package.progress):   # task quantities drive the package progress
                    pct = max(pct, dec(bl.package.progress))
                if LINE_PCT_FN[0] is not None:   # v1.99.0 % fabricated / % installed
                    x = LINE_PCT_FN[0](bl, c)
                    if x is not None:
                        pct = max(pct, min(Decimal(100), dec(x)))
                ClaimLine.objects.create(claim=c, billing_line=bl, description=bl.description, contract_value=bl.value, pct_to_date=pct,
                                         qty_to_date=dec(p.qty_to_date) if p else D0, rate=bl.rate, previous=dec(p.to_date) if p else D0)
        gross = D0
        for ln in c.lines.all():
            if c.method == 'unit_price':
                ln.to_date = r2(dec(ln.qty_to_date) * dec(ln.rate))
            else:
                ln.to_date = r2(dec(ln.contract_value) * dec(ln.pct_to_date) / 100)
            ln.this_period = ln.to_date - dec(ln.previous)
            ln.save(update_fields=['to_date', 'this_period'])
            gross += ln.to_date
        c.gross_to_date = gross
    elif c.method == 'tm' and TM_FN[0] is not None and TM_FN[0](job, c.period_to) is not None:   # v1.99.0 the T&M rates of the job
        c.gross_to_date = r2(TM_FN[0](job, c.period_to))
    elif c.method in ('cost_plus', 'tm'):
        cost = dec(job.entries.filter(kind__in=S.COST_KINDS_IN_COST, date__lte=c.period_to).aggregate(s=Sum('amount'))['s'])
        c.gross_to_date = r2(cost * (1 + dec(c.markup_pct) / 100))
    # v1.96.0 payment certificate: materials on site (certified, not yet built in) and the consultant's certified gross to date
    c.gross_to_date = dec(c.gross_to_date) + dec(getattr(c, 'materials_on_site', 0))
    if getattr(c, 'certified_amount', None) is not None:
        c.gross_to_date = dec(c.certified_amount)
    c.previous = dec(prev_claim.gross_to_date) if prev_claim else D0
    c.this_claim = c.gross_to_date - c.previous
    c.retention = r2(c.this_claim * dec(job.retention_pct) / 100) if S.features_on('retention') else D0
    if RET_CAP_FN[0]:   # v1.100.0 the retention limit of the job
        c.retention = RET_CAP_FN[0](job, c, c.retention)
    c.advance_recovery = advance_recovery(c)
    # v1.100.0 'full': VAT on the whole work of the period (the retention is withheld after VAT); otherwise VAT on the net billed
    # the rate of the company's standard tax code (its country), line by line as on the invoice
    c.net = c.this_claim - c.retention - c.advance_recovery - dec(c.deductions)
    c.vat = S.vat_of(c.this_claim, -c.advance_recovery, -dec(c.deductions), D0 if ret_vat(job) == 'full' else -c.retention, job=job)
    for fn in CLAIM_FNS:   # v1.100.0 India: the TDS the customer deducts
        fn(c)
    c.save()
    return c


def advance_recovery(c):
    """phase 3 (advances): the % of the claim that recovers the advance, capped at what is left"""
    fn = ADVANCE_FN[0]
    return fn(c) if fn else D0


ADVANCE_FN = [None]
CLAIM_FNS = []        # v1.100.0 fn(claim) after the claim's figures
RET_CAP_FN = [None]    # v1.100.0 fn(job, claim, retention) → the retention within the job's limit


def ret_vat(job):
    """v1.100.0 the VAT treatment of the job's retention, the job's own choice else the Job Costing setting (VAT is due on what the tax invoice asks for –
    retention): 'full' (VAT on the full value at each claim, none on the release) or 'release' (VAT on the net at each claim and on the release invoice)"""
    v = (getattr(job, 'retention_vat', '') if job is not None else '') or JobCostSettings.get().retention_vat
    return v if v in ('full', 'release') else 'full'


def release_tax(job, use='sale', partner=None):
    """the tax code of the retention release invoice / bill (the company's own codes): VAT only when the job's retention is taxed on release"""
    return S.tax_code(use, 'SR' if ret_vat(job) == 'release' else 'OS', job, partner)[0]
LINE_PCT_FN = [None]   # v1.99.0 fn(billing line, claim) → % to date or None
TM_FN = [None]         # v1.99.0 fn(job, up to) → T&M value to date


# the accounts of the contracting chart (ZEO's industry accounts for contracting); made the first time a job posts, when the company has not
# pointed the setting at another account
JOB_ACCOUNTS = {
    'revenue_account': ('4200', 'Contract revenue', 'revenue', 'إيرادات العقود'),
    'retention_account': ('1240', 'Retention receivable', 'receivable', 'محتجزات مدينة'),
    'asset_account': ('1260', 'Contract assets (unbilled work)', 'current_asset', 'أصول العقود (أعمال غير مفوترة)'),
    'liability_account': ('2410', 'Contract liabilities (billed in advance)', 'current_liability', 'التزامات العقود (مفوتر مقدماً)'),
    'provision_account': ('2420', 'Provision for contract losses', 'current_liability', 'مخصص خسائر العقود'),
    'loss_account': ('5340', 'Expected losses on contracts', 'cost_of_sales', 'الخسائر المتوقعة على العقود'),
    'advance_account': ('2400', 'Customer deposits and advances', 'current_liability', 'دفعات مقدمة وتأمينات العملاء'),
}


def ensure_accounts(*keys):
    try:
        from ZeoLedger.closing import ensure_account
    except Exception:   # noqa: BLE001
        return
    s = JobCostSettings.get()
    for k in keys or JOB_ACCOUNTS:
        code, name, group, ar = JOB_ACCOUNTS[k]
        if (getattr(s, k) or '') == code:
            ensure_account(code, name, group, ar)


@transaction.atomic
def invoice_claim(c, user=None, on=None):
    """the tax invoice in Accounting: the work this period, less retention and advance recovery and deductions"""
    must(c.status in ('submitted', 'certified'), 'Submit or certify the claim first.')
    must(c.partner_id or c.job.partner_id, 'The job has no customer.')
    prepare_claim(c)
    must(c.this_claim > 0, 'Nothing to invoice – the value to date is not more than before.')
    # v1.106.13 (QA 12, B12-01): retention, advance recovered and contra-charges more than the work of the period made an "invoice" with a
    # negative total (INV-00029: −3,898.13), which the ageing and the statements could not show and the VAT return took as negative sales
    less = dec(c.retention) + dec(c.advance_recovery) + dec(c.deductions)
    from Translations.i18n import tr as _tr   # v1.106.13 the user's language
    must(dec(c.this_claim) - less > 0, _tr('The retention, advance recovered and contra-charges ({0}) are more than the work of this claim ({1}) – reduce the '
                                             'contra-charges, or raise a credit note for them.', f'{less:,.2f}', f'{dec(c.this_claim):,.2f}'))
    ensure_accounts('revenue_account', 'retention_account', 'advance_account')
    s = JobCostSettings.get()
    tax, os_ = S.tax_code('sale', 'SR', c.job)[0], S.tax_code('sale', 'OS')[0]   # v1.100.0 the company's own tax codes
    lines = [{'description': f'{c.job.number} {c.job.title} – work to {c.period_to:%d/%m/%Y} ({c.get_method_display()})', 'qty': 1, 'price': str(c.this_claim),
              'tax_code': tax, 'account_code': s.revenue_account}]
    try:
        from ZeoProjects.erp_links import dims_for
        dm = dims_for(c.job.project_id)
    except Exception:   # noqa: BLE001
        dm = {}
    if c.retention:
        lines.append({'description': f'Retention {c.job.retention_pct} % held' + (' (VAT charged on the full value)' if ret_vat(c.job) == 'full' else ''),
                      'qty': -1, 'price': str(c.retention), 'tax_code': os_ if ret_vat(c.job) == 'full' else tax, 'account_code': s.retention_account})
    if c.advance_recovery:
        lines.append({'description': 'Advance recovered', 'qty': -1, 'price': str(c.advance_recovery), 'tax_code': tax, 'account_code': s.advance_account})
    if dec(c.deductions):
        lines.append({'description': 'Contra-charges', 'qty': -1, 'price': str(c.deductions), 'tax_code': tax, 'account_code': s.revenue_account})
    for x in lines:
        if dm:
            x['dims'] = dict(dm)
    from zeo.appkit.engine import call
    on = on or S.today()   # v1.101.0 the invoice date may be given (e.g. the end of the claim period); else today
    res = call(app, 'ZeoLedger', 'make_doc', kind='invoice', partner_id=c.partner_id or c.job.partner_id, date=on, reference=c.number, source='jobcosting',
               source_ref=c.number, branch_id=c.job.branch_id, user=user, lines=lines, currency=c.job.currency if c.job.rate != 1 else '')
    must(res is not None, 'Accounting is not active (or the link to it is off) – the claim cannot be invoiced.')
    c.doc_id, c.doc_number, c.status = res['id'], res['number'], 'invoiced'
    c.save(update_fields=['doc_id', 'doc_number', 'status'])
    if c.retention:
        RetentionEntry.objects.create(job=c.job, side='customer', kind='held', date=on, partner_id=c.partner_id or c.job.partner_id, amount=c.retention,
                                      document=res['number'], source=c.number, due_date=c.job.end_date)
    S.rebuild(c.job)
    app.event('claim', c.pk, f'Invoiced as {res["number"]}: {c.this_claim:,.2f} less retention {c.retention:,.2f}', user)
    return res


def _claim_rows(job):
    """revenue of the job's invoiced claims (net of nothing: the gross work of the period is the revenue; retention is still owed)"""
    rows = []
    for c in job.claims.filter(status='invoiced'):
        rows.append(dict(kind='revenue', date=c.period_to, category=None, package_id=None, source_app='jobcosting', source_model='claim', source_id=c.pk,
                         source_line=None, document=c.doc_number or c.number, partner=str(job.partner or '')[:150],
                         description=f'Claim {c.number} – {c.get_method_display()}', qty=Decimal(1), amount=r2(c.this_claim * doc_rate(job, c.doc_id)),
                         fx_amount=r2(c.this_claim) if job.rate != 1 else D0, currency=job.currency if job.rate != 1 else ''))
    return rows


def doc_rate(job, doc_id):
    """the rate of the invoice in Accounting (a foreign-currency contract), else the contract rate"""
    if job.rate == 1:
        return Decimal(1)
    DOC = S._M('ZeoLedger.Document')
    if DOC is not None and doc_id:
        d = DOC.objects.filter(pk=doc_id).values_list('rate', flat=True).first()
        if d:
            return dec(d)
    return job.rate


S.EXTRA_SOURCES.append(_claim_rows)


def a_claim_prepare(o, request, f):
    run(lambda: prepare_claim(o))
    return {'message': f'{o.number}: this claim {money(o.this_claim)}, retention {money(o.retention)}, net {money(o.net)}.'}


def a_claim_submit(o, request, f):
    run(lambda: prepare_claim(o))
    if dec(o.this_claim) <= 0 and dec(getattr(o, 'certified_amount', None) or 0) <= 0:   # v1.106.9 (flow test): an empty claim was submitted and certified
        raise AppError('Nothing is claimed – enter the progress (% or quantity to date) on the claim lines first.')
    o.status = 'submitted'
    o.save(update_fields=['status'])
    return {'message': f'{o.number} submitted.'}


def a_claim_certify(o, request, f):
    o.certified_by = f.s('certified_by') or o.certified_by
    o.status = 'certified'
    o.save(update_fields=['status', 'certified_by'])
    run(lambda: prepare_claim(o))
    return {'message': f'{o.number} certified.'}


def a_claim_invoice(o, request, f):
    res = run(lambda: invoice_claim(o, request.user, on=f.dt('date')))
    return {'message': f'Invoice {res["number"]} made – {res["total"]:,.2f} with VAT.'}


def claim_saver(o, request, creating, old):
    if creating:
        o.method = o.method or o.job.billing
        if not o.number:
            o.number = app.next_number('claim', 'PC')
    o.save()
    if creating:
        prepare_claim(o)
    return o


def claim_extra(o, request):
    return {'tables': [tbl('Claim', [('gross', 'Gross to date', 'number'), ('previous', 'Claimed before', 'number'), ('this', 'This claim', 'number'),
                                     ('retention', 'Retention', 'number'), ('advance', 'Advance recovered', 'number'), ('deductions', 'Deductions', 'number'),
                                     ('net', 'Net before VAT', 'number'), ('vat', 'VAT', 'number'), ('total', 'Total', 'number')],
                           [{'gross': o.gross_to_date, 'previous': o.previous, 'this': o.this_claim, 'retention': o.retention, 'advance': o.advance_recovery,
                             'deductions': o.deductions, 'net': o.net, 'vat': o.vat, 'total': o.net + o.vat}])]}


def cline_saver(o, request, creating, old):
    if o.claim.status not in ('draft', 'submitted'):
        raise AppError('A certified claim is not changed.')
    if dec(o.pct_to_date) > 100 or dec(o.pct_to_date) < 0:
        raise AppError('Enter a % between 0 and 100.', 'pct_to_date')
    o.save()
    prepare_claim(o.claim)
    return o


R(Reg('billline', BillingLine, 'Billing line', 'Billing lines', 'Billing', cols=('job', 'sequence', 'description', 'package', 'qty', 'unit', 'rate', 'value', 'variation'),
      form=('job', 'sequence', 'description', 'package', 'qty', 'unit', 'rate', 'value'), manage=ACC, view=ALL, child_of='job', search=('description',),
      filters=('job',), title='description', deletable=True, files=False, help='What the customer is billed for: milestones, BOQ items with their rate, or packages.'))
R(Reg('claim', ProgressClaim, 'Progress claim', 'Progress claims', 'Billing',
      cols=('number', 'job', 'method', 'period_to', 'this_claim', 'retention', 'net', 'status', 'doc_number'),
      form=('job', 'method', 'period_to', 'deductions', 'markup_pct', 'certified_by', 'note'), manage=ACC, view=ALL, create=ACC, search=('number', 'job__number'),
      filters=('status', 'method', 'job'), title='number', subtitle='job', saver=claim_saver, extra=claim_extra, edit_when=lambda o: o.status in ('draft', 'submitted'),
      info=('gross_to_date', 'previous', 'this_claim', 'retention', 'advance_recovery', 'net', 'vat', 'doc_number'),
      children=(('Lines', 'cline', 'claim'),),
      actions=[Act('prepare', 'Calculate', a_claim_prepare, lambda o, r: o.status in ('draft', 'submitted') and app.any(r, *ACC)),
               Act('submit', 'Submit to the customer', a_claim_submit, lambda o, r: o.status == 'draft' and app.any(r, *ACC), style='primary'),
               Act('certify', 'Certified', a_claim_certify, lambda o, r: o.status == 'submitted' and app.any(r, *ACC), fields=(('certified_by', 'Certified by', 'text', False),)),
               Act('invoice', 'Make the invoice', a_claim_invoice, lambda o, r: o.status in ('submitted', 'certified') and app.any(r, *ACC), style='primary',
                   confirm='A tax invoice in Accounting for this period, less retention, advance recovered and deductions.',
                   fields=(('date', 'Invoice date (empty: today)', 'date', False),))],
      help='An interim claim: progress % or quantities to date per billing line (or the cost plus the markup), less what was claimed before, retention and advance.'))
R(Reg('cline', ClaimLine, 'Claim line', 'Claim lines', 'Billing', cols=('description', 'contract_value', 'pct_to_date', 'qty_to_date', 'rate', 'to_date', 'previous', 'this_period'),
      form=('claim', 'pct_to_date', 'qty_to_date'), manage=ACC, view=ALL, create='none', child_of='claim', search=('description',), filters=(), title='description',
      saver=cline_saver, files=False))


# ====================================================================== retention
def retention_balance(job, side='customer', partner_id=None):
    qs = job.retentions.filter(side=side)
    if partner_id:   # v1.99.0 several customers per job
        qs = qs.filter(partner_id=partner_id)
    held = dec(qs.filter(kind='held').aggregate(s=Sum('amount'))['s'])
    rel = dec(qs.filter(kind='released').aggregate(s=Sum('amount'))['s'])
    return held, rel, held - rel


def _sub_retention(job):
    """subcontractor retention held on the bills of the job's purchase orders (Purchase keeps it)"""
    PO = S._M('ZeoPurchase.Order')
    if PO is None:
        return D0
    return dec(PO.objects.filter(project_id=job.project_id).aggregate(s=Sum('retention_held'))['s'])


@transaction.atomic
def release_retention(job, amount=None, user=None, reason='', partner_id=None):
    partner_id = partner_id or None
    held, rel, left = retention_balance(job, partner_id=partner_id)
    amount = dec(amount) if amount not in (None, '') else left
    must(amount > 0 and amount <= left, f'Up to {left:,.2f} of retention is held.')
    blockers = RELEASE_CHECKS and [m for fn in RELEASE_CHECKS for m in (fn(job) or [])]
    must(not blockers, 'Retention is not released: ' + '; '.join(blockers or []))
    ensure_accounts('retention_account')
    s = JobCostSettings.get()
    from zeo.appkit.engine import call
    res = call(app, 'ZeoLedger', 'make_doc', kind='invoice', partner_id=partner_id or job.partner_id, date=S.today(), reference=f'{job.number} retention',
               source='jobcosting', source_ref=job.number, branch_id=job.branch_id, user=user, currency=job.currency if job.rate != 1 else '',
               lines=[{'description': f'Retention released – {job.number} {job.title}', 'qty': 1, 'price': str(amount),
                       'tax_code': release_tax(job), 'account_code': s.retention_account}])
    vat = r2(dec(res['total']) - amount) if res else D0   # v1.100.0 the VAT of the release invoice (only when taxed on release)
    e = RetentionEntry.objects.create(job=job, side='customer', kind='released', date=S.today(), partner_id=partner_id or job.partner_id, amount=amount,
                                      document=res['number'] if res else '', source=reason[:40], doc_id=res['id'] if res else None, vat=max(vat, D0))
    app.event('job', job.pk, f'Retention {amount:,.2f} released' + (f' – invoice {res["number"]}' if res else ''), user)
    return e


RELEASE_CHECKS = []   # phase 3: open defect tickets block the release


def a_release(o, request, f):
    e = run(lambda: release_retention(o, f.n('amount'), request.user, f.s('reason'), f.i('customer') if f.s('customer') else None))
    return {'message': f'{e.amount:,.2f} released' + (f' – invoice {e.document}.' if e.document else '.')}


R(Reg('retention', RetentionEntry, 'Retention', 'Retention', 'Billing', cols=('date', 'job', 'side', 'kind', 'partner', 'amount', 'due_date', 'document', 'source'),
      form=(), manage=ACC, view=ALL, create='none', search=('document', 'job__number'), filters=('side', 'kind', 'job'), title='document', files=False,
      help='Retention held on each claim and released at completion or at the end of the defects period.'))
app.regs['job'].actions.append(Act('release', 'Release retention', a_release, lambda o, r: retention_balance(o)[2] > 0 and app.any(r, *ACC),
                                   fields=(('amount', 'Amount (empty: all that is held)', 'decimal', False), ('reason', 'Reason', 'text', False)),
                                   confirm='An invoice for the retention released (Accounting).', shown=lambda r: S.features_on('retention')))


# ====================================================================== % of completion revenue
def poc(job, period_to, method='cost'):
    """the figures of a revenue run (nothing is posted)"""
    rev_contract = dec(job.revised_base)   # v1.96.0 in the company currency
    cost = dec(job.entries.filter(kind__in=('actual', 'opening', 'provisional'), date__lte=period_to).aggregate(s=Sum('amount'))['s'])
    f = S.figures(job, on=period_to)   # v1.106.5 the forecast as it stood at the end of the period (not today's)
    eac = max(dec(f['eac']), cost)
    billed = dec(job.entries.filter(kind='revenue', date__lte=period_to).aggregate(s=Sum('amount'))['s'])
    if job.completed_contract:
        pct = Decimal(100) if job.status in ('completed', 'closed') else D0
    elif method == 'output':
        last = job.claims.filter(status__in=('certified', 'invoiced'), period_to__lte=period_to).order_by('-period_to', '-id').first()
        pct = (dec(last.gross_to_date) * 100 / dec(job.revised_value)) if (last and job.revised_value) else D0   # both in the contract currency
    else:
        pct = cost * 100 / eac if eac else D0
    pct = min(Decimal(100), pct).quantize(Decimal('0.001'))
    rev = r2(rev_contract * pct / 100)
    prev = job.revenue_runs.filter(status='posted', period_to__lt=period_to).order_by('-period_to', '-id').first()
    prev_rev = dec(prev.revenue_to_date) if prev else D0
    # v1.106.5 IAS 37 / IFRS 15: the whole expected loss shows at once – the provision is the part of it NOT already in the P&L through the
    # revenue recognised and the cost incurred (before, the full loss was provided on top, so a loss contract showed more than its loss)
    expected = max(D0, eac - rev_contract)
    loss = r2(max(D0, expected + rev - cost)) if expected else D0
    prev_loss = dec(prev.loss_provision) if prev else D0
    return {'contract': r2(rev_contract), 'cost_to_date': r2(cost), 'eac': r2(eac), 'pct_complete': pct, 'revenue_to_date': rev, 'previous_revenue': prev_rev,
            'revenue_this': rev - prev_rev, 'billed_to_date': r2(billed), 'over_under': r2(billed - rev), 'loss_provision': loss,
            'provision_change': loss - prev_loss}


@transaction.atomic
def post_run(run_, user=None):
    """the journal: revenue recognised against the contract asset / liability; billing (posted by the invoices to revenue) moved to the asset /
    liability; the change of the loss provision"""
    must(run_.status == 'simulated', 'Only a simulated run is posted.')
    must(not run_.job.revenue_runs.filter(status='posted', period_to__gte=run_.period_to).exclude(pk=run_.pk).exists(),
         'A later period is posted already – reverse it first.')
    x = poc(run_.job, run_.period_to, run_.method)
    for k, v in x.items():
        setattr(run_, k, v)
    ensure_accounts('revenue_account', 'asset_account', 'liability_account', 'provision_account', 'loss_account')
    s = JobCostSettings.get()
    prev = run_.job.revenue_runs.filter(status='posted').order_by('-period_to', '-id').first()
    prev_billed = dec(prev.billed_to_date) if prev else D0
    billed_this = run_.billed_to_date - prev_billed
    lines = []
    # the invoices booked the billing to revenue: take it out to the contract balance, then put the earned revenue in
    net = run_.revenue_this - billed_this    # + earned more than billed (asset), − billed more than earned (liability)
    if net > 0:
        lines += [{'account_code': s.asset_account, 'debit': str(net), 'credit': '0', 'description': f'{run_.job.number} earned not billed'},
                  {'account_code': s.revenue_account, 'debit': '0', 'credit': str(net), 'description': f'{run_.job.number} revenue (% of completion)'}]
    elif net < 0:
        lines += [{'account_code': s.revenue_account, 'debit': str(-net), 'credit': '0', 'description': f'{run_.job.number} revenue (% of completion)'},
                  {'account_code': s.liability_account, 'debit': '0', 'credit': str(-net), 'description': f'{run_.job.number} billed not earned'}]
    pc = run_.provision_change
    if pc > 0:
        lines += [{'account_code': s.loss_account, 'debit': str(pc), 'credit': '0', 'description': f'{run_.job.number} expected loss'},
                  {'account_code': s.provision_account, 'debit': '0', 'credit': str(pc), 'description': f'{run_.job.number} provision for the loss'}]
    elif pc < 0:
        lines += [{'account_code': s.provision_account, 'debit': str(-pc), 'credit': '0', 'description': f'{run_.job.number} provision used / released'},
                  {'account_code': s.loss_account, 'debit': '0', 'credit': str(-pc), 'description': f'{run_.job.number} expected loss'}]
    if lines:
        from zeo.appkit.engine import call
        res = call(app, 'ZeoLedger', 'journal', date=run_.period_to, lines=lines, narration=f'% of completion {run_.job.number} to {run_.period_to:%d/%m/%Y}',
                   reference=run_.number, source_ref=run_.number, branch_id=run_.job.branch_id, user=user)
        must(res is not None, 'Accounting is not active (or the link to it is off) – the run cannot be posted.')
        run_.entry_id, run_.entry_number = res['id'], res['number']
    run_.status = 'posted'
    run_.save()
    if pc:
        JobCostEntry.objects.filter(job=run_.job, source_model='provision', source_id=run_.pk).delete()
        JobCostEntry.objects.create(job=run_.job, date=run_.period_to, kind='accrual', category=S.default_category('overhead'), source_app='jobcosting',
                                    source_model='provision', source_id=run_.pk, document=run_.entry_number or run_.number,
                                    description='Loss provision' if pc > 0 else 'Loss provision released', amount=pc, auto=False)
    app.event('revenue', run_.pk, f'Posted: revenue {run_.revenue_this:,.2f}, over/under {run_.over_under:,.2f}, provision change {pc:,.2f}', user)
    return run_


@transaction.atomic
def reverse_run(run_, user=None):
    must(run_.status == 'posted', 'Only a posted run is reversed.')
    must(not run_.job.revenue_runs.filter(status='posted', period_to__gt=run_.period_to).exists(), 'Reverse the later periods first.')
    if run_.entry_id:
        EN = S._M('ZeoLedger.Entry')
        e = EN.objects.filter(pk=run_.entry_id).first()
        if e is not None:
            lines = [{'account_code': ln.account.code, 'debit': str(ln.credit), 'credit': str(ln.debit), 'description': f'Reversal: {ln.description}'}
                     for ln in e.lines.select_related('account')]
            from zeo.appkit.engine import call
            res = call(app, 'ZeoLedger', 'journal', date=S.today(), lines=lines, narration=f'Reversal of {e.number}', reference=run_.number, source_ref=run_.number,
                       branch_id=run_.job.branch_id, user=user)
            run_.reversal_number = res['number'] if res else ''
    JobCostEntry.objects.filter(job=run_.job, source_model='provision', source_id=run_.pk).delete()
    run_.status = 'reversed'
    run_.save()
    return run_


def a_run_post(o, request, f):
    run(lambda: post_run(o, request.user))
    return {'message': f'Posted – journal {o.entry_number or "(nothing to book)"}.'}


def a_run_reverse(o, request, f):
    run(lambda: reverse_run(o, request.user))
    return {'message': f'Reversed – {o.reversal_number}.'}


def a_run_again(o, request, f):
    x = poc(o.job, o.period_to, o.method)
    for k, v in x.items():
        setattr(o, k, v)
    o.save()
    return {'message': f'{o.pct_complete} % complete, revenue to date {money(o.revenue_to_date)}.'}


def run_saver(o, request, creating, old):
    if creating:
        o.number = o.number or app.next_number('revenue', 'POC')
        o.method = o.method or JobCostSettings.get().revenue_method
    x = poc(o.job, o.period_to, o.method)
    for k, v in x.items():
        setattr(o, k, v)
    o.save()
    return o


R(Reg('revenue', RevenueRun, 'Revenue run', 'Revenue (% of completion)', 'Billing',
      cols=('number', 'job', 'period_to', 'method', 'pct_complete', 'revenue_to_date', 'revenue_this', 'over_under', 'loss_provision', 'status', 'entry_number'),
      form=('job', 'period_to', 'method'), manage=ACC, view=ALL, create=ACC, search=('number', 'job__number'), filters=('status', 'job'), title='number', subtitle='job',
      saver=run_saver, edit_when=lambda o: o.status == 'simulated',
      info=('contract', 'cost_to_date', 'eac', 'pct_complete', 'revenue_to_date', 'previous_revenue', 'revenue_this', 'billed_to_date', 'over_under', 'loss_provision',
            'provision_change', 'entry_number', 'reversal_number'),
      actions=[Act('again', 'Simulate again', a_run_again, lambda o, r: o.status == 'simulated' and app.any(r, *ACC)),
               Act('post', 'Post', a_run_post, lambda o, r: o.status == 'simulated' and app.any(r, *ACC), style='primary',
                   confirm='The journal of the revenue earned this period, the contract asset or liability and the change of the loss provision.'),
               Act('reverse', 'Reverse', a_run_reverse, lambda o, r: o.status == 'posted' and app.any(r, *ACC), style='danger')],
      help='Revenue by % of completion (cost to cost, or the certified progress): earned more than billed is a contract asset, billed more than earned '
           'a liability; an expected loss is provided in full at once. Simulate before posting.'))


# ====================================================================== job cash flow
def cash_plan(job):
    """money in: the contract still to bill spread to completion, retention at the end; money out: commitments and the budget left"""
    CashPlanLine.objects.filter(job=job, source='auto').delete()
    f = S.figures(job)
    t = S.today().replace(day=1)
    end = (job.end_date or add_months(t, 6)).replace(day=1)
    months = max(1, (end.year - t.year) * 12 + end.month - t.month + 1)
    to_bill = max(D0, dec(f['revised']) - dec(f['billed']))
    to_spend = max(D0, dec(f['eac']) - dec(f['cost']))
    held = retention_balance(job)[2] if S.features_on('retention') else D0
    rows = []
    for i in range(months):
        m = add_months(t, i)
        rows.append(CashPlanLine(job=job, month=m, inflow=r2(to_bill / months) if i + 1 < months else r2(to_bill - r2(to_bill / months) * (months - 1)),
                                 outflow=r2(to_spend / months) if i + 1 < months else r2(to_spend - r2(to_spend / months) * (months - 1)), source='auto'))
    if held:
        rows.append(CashPlanLine(job=job, month=add_months(end, 12), inflow=r2(held), outflow=D0, source='auto'))
    CashPlanLine.objects.bulk_create(rows)
    to_forecast(job)
    return len(rows)


def to_forecast(job):
    """the job's cash plan as entries of the Accounting cash forecast (made again each time)"""
    FE = S._M('ZeoLedger.ForecastEntry')
    if FE is None:
        return 0
    try:
        tag = f'jobcosting:{job.pk}'
        FE.objects.filter(notes=tag).delete()
        n = 0
        for ln in job.cash_plan.all():
            for direction, amt in (('in', ln.inflow), ('out', ln.outflow)):
                if dec(amt):
                    FE.objects.create(name=f'{job.number} {"billing" if direction == "in" else "cost"} {ln.month:%m/%Y}'[:120], direction=direction,
                                      category='operating', amount=amt, first_date=ln.month + timedelta(days=27), repeat='once', certainty='likely', notes=tag)
                    n += 1
        return n
    except Exception:   # noqa: BLE001 – the forecast tables are not in this company
        return 0


def a_cash(o, request, f):
    n = cash_plan(o)
    return {'message': f'{n} month(s) in the job cash flow, also in the cash forecast of Accounting.'}


R(Reg('cashplan', CashPlanLine, 'Cash flow month', 'Job cash flow', 'Billing', cols=('job', 'month', 'inflow', 'outflow', 'source'), form=('job', 'month', 'inflow', 'outflow'),
      manage=ACC, view=ALL, create=ACC, search=('job__number',), filters=('job', 'source'), title='month', deletable=True, files=False,
      defaults=lambda o, r: setattr(o, 'source', 'plan')))
app.regs['job'].actions.append(Act('cash', 'Job cash flow', a_cash, lambda o, r: o.status != 'closed' and app.any(r, *ACC), shown=lambda r: S.features_on('job_cash_flow')))


# ====================================================================== quotation to production
@transaction.atomic
def make_production(job, user=None):
    """a production order for every Make line of the job's estimate – always made for the job, whatever the stock"""
    must(job.estimate_id, 'The job has no estimate.')
    MO = S._M('ZeoMfg.ProductionOrder')
    must(MO is not None, 'Manufacturing is not installed.')
    from ZeoMfg import services as MS
    made = []
    for ln in EstimateLine.objects.filter(estimate_id=job.estimate_id, supply_mode='make').exclude(line_kind__in=('provisional', 'optional')):
        if JobProductionLink.objects.filter(estimate_line=ln).exists():
            continue
        must(ln.product_id, f'"{ln.description}" is a Make line without an item – choose the item to make.')
        bom = MS.default_bom(ln.product) if hasattr(MS, 'default_bom') else None
        if bom is None:
            bom = draft_bom(ln)
        wp = WorkPackage.objects.filter(job=job, code=(ln.package or 'GEN').upper()[:20]).first()
        mo = MO.objects.create(product=ln.product, bom=bom, qty=ln.qty, due_date=job.end_date, branch_id=job.branch_id, source='sales',
                               source_ref=job.number[:30], created_by=user if user and user.is_authenticated else None,
                               number=MS.app().next_number('order', 'MO'), project_id=job.project_id,
                               **({'warehouse_id': MS.settings().default_warehouse_id} if getattr(MS.settings(), 'default_warehouse_id', None) else {}))
        lay = job.estimate.layout
        mcat = fcat = None
        if lay and lay.parts:
            codes = [p.get('category') for p in lay.parts]
            mcat = CostCategory.objects.filter(code=codes[0]).first() if codes and codes[0] else None
            fcat = CostCategory.objects.filter(code=codes[1]).first() if len(codes) > 1 and codes[1] else None
        JobProductionLink.objects.create(job=job, order_id=mo.pk, package=wp, estimate_line=ln, material_category=mcat or S.default_category('material'),
                                         fabrication_category=fcat or S.default_category('labour'), bom_id=getattr(bom, 'pk', None))
        made.append(mo)
    must(made, 'No Make line without its production order.')
    S.rebuild(job)
    return made


def draft_bom(ln):
    """a one-off item: a draft bill of materials for the job from the material cost lines of the estimate line"""
    Bom, BomLine = S._M('ZeoMfg.Bom'), S._M('ZeoMfg.BomLine')
    from ZeoMfg import services as MS
    b = Bom.objects.create(product=ln.product, qty=1, version=f'JOB {ln.estimate.number}'[:20], is_default=False, code=MS.app().next_number('bom', 'BOM'),
                           note=f'Draft for {ln.description} (estimate {ln.estimate.number})')
    return b


def a_production(o, request, f):
    made = run(lambda: make_production(o, request.user))
    return {'message': f'{len(made)} production order(s): ' + ', '.join(m.number for m in made)}


R(Reg('production', JobProductionLink, 'Production for the job', 'Production for jobs', 'Site', cols=('job', 'order_id', 'package', 'estimate_line', 'material_category',
                                                                                                    'fabrication_category'),
      form=('package', 'material_category', 'fabrication_category'), manage=MGR, view=ALL, create='none', search=('job__number',), filters=('job',), title='order_id',
      files=False, links={'order_id': 'manufacturing.orders'}))
app.regs['job'].actions.append(Act('production', 'Make the production orders', a_production, lambda o, r: bool(o.estimate_id) and o.status != 'closed' and app.any(r, *MGR),
                                   confirm='A production order for each Make line of the estimate, always made for the job; on close its cost reaches the job by price part.',
                                   shown=lambda r: S.features_on('made_to_order')))


# ====================================================================== task quantities and progress
def roll_up(job):
    """task % (quantity done / planned) → work package % by weight; packages → the job"""
    by = defaultdict(lambda: [D0, D0])
    for tm in TaskMeasure.objects.filter(job=job):
        wp = tm.package or S.package_for_task(job, tm.task_id)
        if wp is None:
            continue
        w = dec(tm.weight) or Decimal(1)
        by[wp.pk][0] += w * tm.pct
        by[wp.pk][1] += w
    for wp in job.packages.all():
        if wp.pk in by and by[wp.pk][1]:
            p = (by[wp.pk][0] / by[wp.pk][1]).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
            if p != wp.progress:
                WorkPackage.objects.filter(pk=wp.pk).update(progress=p)
    return job_progress(job)


def job_progress(job):
    pk = list(job.packages.all())
    tw = sum((dec(p.weight) for p in pk), D0)
    if tw:
        return (sum((dec(p.weight) * dec(p.progress) for p in pk), D0) / tw).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
    rb = S.revised_budget(job)
    tb = sum(rb.values(), D0)
    if tb:
        return (sum((sum((v for k, v in rb.items() if k[0] == p.pk), D0) * dec(p.progress) for p in pk), D0) / tb).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')
    return D0


def tm_saver(o, request, creating, old):
    if not o.task_id:   # v1.101.2 the task is needed: it ended in "A required value is missing."
        raise AppError('Choose the project task.', 'task_id')
    if dec(o.done_qty) > dec(o.planned_qty) and dec(o.planned_qty):
        raise AppError('Done is more than planned – raise the planned quantity (a variation) first.', 'done_qty')
    if o.package_id is None:
        o.package = S.package_for_task(o.job, o.task_id)
    o.save()
    roll_up(o.job)
    return o


R(Reg('taskqty', TaskMeasure, 'Task quantity', 'Task quantities', 'Site', cols=('job', 'task_id', 'package', 'planned_qty', 'done_qty', 'unit', 'weight', 'needs_permit',
                                                                             'hold_point'),
      form=('job', 'task_id', 'package', 'planned_qty', 'done_qty', 'unit', 'weight', 'needs_permit', 'hold_point'), manage=SITE, view=ALL, create=SITE,
      search=('job__number', 'unit'), filters=('job',), title='task_id', saver=tm_saver, deletable=True, files=False, links={'task_id': 'jobcosting.tasks'},
      help='The quantity of a project task (120 detectors – 85 installed): its % complete rolls up to the work package and drives progress billing, '
           'revenue and earned value. A task can need an HSE permit, or be a hold point.'))
try:
    from ProjectManagement.models import Task as _Task
    app.provide('jobcosting.tasks', lambda: _Task.objects.filter(is_active=True).select_related('project'), lambda x: f'{x.project.title} – {x.title}',
                ('title', 'project__title'))
except Exception:   # noqa: BLE001
    pass


def _task_guard(sender, instance, raw=False, **kw):
    """a task that needs an HSE permit (or follows a hold point not yet approved) does not start without it"""
    if raw or not instance.pk or instance.status != 'in_progress':
        return
    try:
        if not S.active():
            return
        old = type(instance).objects.filter(pk=instance.pk).values_list('status', flat=True).first()
        if old == 'in_progress':
            return
        tm = TaskMeasure.objects.filter(task_id=instance.pk).select_related('job').first()
        msg = (permit_problem(tm) if tm is not None else '') or hold_problem(instance)   # v1.99.0 hold points are enforced
        if msg:
            from django.core.exceptions import ValidationError
            raise ValidationError(msg)
    except Exception as e:   # noqa: BLE001
        from django.core.exceptions import ValidationError
        if isinstance(e, ValidationError):
            raise


def hold_problem(task):
    """v1.99.0 a hold point before this task (an earlier task of the project, or one it depends on) not yet approved by the customer"""
    if not S.features_on('task_progress'):
        return ''
    hps = list(TaskMeasure.objects.filter(job__project_id=task.project_id, hold_point=True).exclude(task_id=task.pk).values_list('task_id', flat=True))
    if not hps:
        return ''
    TD, T = S._M('ZeoProjects.TaskDetail'), S._M('ProjectManagement.Task')
    deps = set()
    if TD is not None:
        d = TD.objects.filter(task_id=task.pk).values_list('depends_on', flat=True).first()
        deps = {int(x) for x in (d or []) if str(x).isdigit()}
    for t in T.objects.filter(pk__in=hps):
        before = t.pk in deps or (t.sequence or 0) < (task.sequence or 0) or ((t.sequence or 0) == (task.sequence or 0) and t.pk < task.pk)
        if not before:
            continue
        ok = TD is not None and TD.objects.filter(task_id=t.pk).exclude(customer_approved_at=None).exists()
        if not ok:
            return f'Hold point "{t.title}" waits for the customer\'s approval before the next task starts.'
    return ''


def permit_problem(tm):
    if not (tm.needs_permit and S.features_on('hse_links') and tm.job.hse_site_id):
        return ''
    Permit = S._M('ZeoHSE.Permit')
    if Permit is None:
        return ''
    now = timezone.now()
    ok = Permit.objects.filter(site_id=tm.job.hse_site_id, status='active', valid_from__lte=now, valid_to__gte=now)
    if tm.needs_permit:
        ok = ok.filter(permit_type__name__icontains=tm.needs_permit) | ok.filter(permit_type__code__iexact=tm.needs_permit)
    if ok.exists():
        return ''
    sus = Permit.objects.filter(site_id=tm.job.hse_site_id, status='suspended').first()
    if sus is not None:
        Delay.objects.get_or_create(job=tm.job, date=S.today(), cause='permit', task_id=tm.task_id,
                                    defaults={'reference': sus.number, 'note': f'Permit {sus.number} suspended'})
    return f'This task needs an active HSE permit ({tm.needs_permit}) at the job site – none is active.'


try:
    from ProjectManagement.models import Task as _T2
    pre_save.connect(_task_guard, sender=_T2, weak=False, dispatch_uid='jc-task-permit')
except Exception:   # noqa: BLE001
    pass

R(Reg('delay', Delay, 'Delay', 'Delays', 'Site', cols=('date', 'job', 'cause', 'days', 'task_id', 'reference', 'note'), form=('job', 'date', 'cause', 'days', 'task_id',
                                                                                                                           'reference', 'note'),
      manage=MGR, view=ALL, create=SITE, search=('reference', 'note', 'job__number'), filters=('cause', 'job'), title='reference', deletable=True, files=False,
      help='Delays with their cause – the record for an extension of time.'))


# ====================================================================== loaded labour and the payroll true-up
def _emp_branch_scope(qs, request):
    """v1.107.10 (QA 6/16 on 1.107.9): the employee's branch decides (these costs and rates have no branch of their own – a user of one
    branch saw those of every branch); rows without an employee (a trade's rate) stay shared"""
    from django.db.models import Q as _Q
    from zeo.appkit.engine import branch_ids as _bids
    b = _bids(request)
    if b is None:
        return qs
    return qs.filter(_Q(employee__emp_branch_id__in=b) | _Q(employee__isnull=True) | _Q(employee__emp_branch_id__isnull=True))


R(Reg('empcost', EmployeeCostItem, 'Employee cost', 'Employee costs', 'Labour', scope_fn=_emp_branch_scope, cols=('employee', 'kind', 'amount', 'date_from', 'date_to', 'note'),
      form=('employee', 'kind', 'amount', 'date_from', 'date_to', 'note'), manage=MGR, view=('jc_manager', 'jc_accounts'), create=ACC, search=('employee__emp_first_name',
                                                                                                                                         'employee__emp_code', 'note'),
      filters=('kind',), title='employee', deletable=True, files=False,
      help='Visa, insurance, medical, accommodation, transport, tickets: spread over the months they cover into the loaded labour rate.'))


def a_trueup(o, request, f):
    m = f.dt('month') or add_months(S.today().replace(day=1), -1)
    n = run(lambda: LB.true_up(m.replace(day=1), request.user))
    return {'message': f'{n} employee-job line(s) trued up for {m:%m/%Y}.'}


R(Reg('trueup', PayrollTrueUp, 'Payroll true-up', 'Payroll true-up', 'Labour', cols=('month', 'job', 'employee', 'hours', 'provisional', 'actual', 'variance'),
      form=(), manage=ACC, view=('jc_manager', 'jc_accounts'), create='none', search=('job__number', 'employee__emp_code'), filters=('job',), title='employee', files=False,
      help='The approved payroll of a month allocated to the jobs by hours: it replaces the provisional cost; the difference is the labour variance.'))
app.regs['trueup'].actions.append(Act('run', 'True up a month', a_trueup, lambda o, r: app.any(r, *ACC), many=True,
                                      fields=(('month', 'Month (any day of it; empty: last month)', 'date', False),)))
app.regs['job'].actions.append(Act('trueup', 'Payroll true-up of a month', lambda o, r, f: a_trueup(o, r, f), lambda o, r: app.any(r, *ACC),
                                   fields=(('month', 'Month (any day of it; empty: last month)', 'date', False),), shown=lambda r: S.features_on('loaded_labour')))


def _trueup_rows(job):
    rows = []
    lab = S.default_category('labour')
    for t in PayrollTrueUp.objects.filter(job=job):
        rows.append(dict(kind='actual', date=calendar_end(t.month), category=lab, package_id=None, source_app='payroll', source_model='trueup', source_id=t.pk,
                         source_line=None, document=f'Payroll {t.month:%m/%Y}', partner=S._emp(t.employee), description='Payroll allocated (actual labour)',
                         qty=dec(t.hours), amount=r2(t.actual)))
    return rows


def calendar_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


S.EXTRA_SOURCES.append(_trueup_rows)


# ====================================================================== the job page
def job_extra_p2(o, request):
    out = {'tables': []}
    if S.features_on('retention'):
        h, rl, left = retention_balance(o)
        out['tables'].append(tbl('Retention', [('held', 'Customer retention held', 'number'), ('released', 'Released', 'number'), ('due', 'Still held', 'number'),
                                               ('sub', 'Subcontractor retention held', 'number')], [{'held': h, 'released': rl, 'due': left, 'sub': _sub_retention(o)}]))
    if S.features_on('poc_revenue'):
        x = poc(o, S.today(), JobCostSettings.get().revenue_method)
        out['tables'].append(tbl('% of completion today', [('pct', '% complete', 'number'), ('revenue', 'Revenue to date', 'number'), ('billed', 'Billed', 'number'),
                                                           ('over_under', 'Over (+) / under (−) billed', 'number'), ('loss', 'Loss provision', 'number')],
                                 [{'pct': x['pct_complete'], 'revenue': x['revenue_to_date'], 'billed': x['billed_to_date'], 'over_under': x['over_under'],
                                   'loss': x['loss_provision']}]))
        if x['loss_provision'] > 0:
            out.setdefault('warnings', []).append(f'Expected loss {x["loss_provision"]:,.2f}: the cost at completion is above the contract value.')
    if S.features_on('task_progress'):
        out['tables'].append(tbl('Progress', [('job', 'Job % complete (packages by weight)', 'number')], [{'job': job_progress(o)}]))
    return out


JOB_EXTRA.append(job_extra_p2)
app.regs['job'].children = tuple(app.regs['job'].children) + (('Billing lines', 'billline', 'job'), ('Claims', 'claim', 'job'), ('Revenue runs', 'revenue', 'job'),
                                                                ('Material requests', 'mreq', 'job'))

# ====================================================================== reports


def p2_reports(a, page):
    codes = [a.code(r) for r, _ in a.roles]
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def f(x):
        return float(x or 0)

    def billing(run_):
        rows = []
        for j in JobProfile.objects.exclude(status='closed'):
            claims = j.claims.filter(status='invoiced')
            h, rl, left = retention_balance(j)
            rows.append({'job': f'{j.number} {j.title}', 'contract': f(j.revised_value), 'claimed': f(claims.aggregate(s=Sum('this_claim'))['s']),
                         'retention_held': f(h), 'released': f(rl), 'retention_due': f(left), 'advance_recovered': f(claims.aggregate(s=Sum('advance_recovery'))['s']),
                         'sub_retention': f(_sub_retention(j))})
        return ([('job', 'Job', 'text'), ('contract', 'Contract', 'number'), ('claimed', 'Claimed (invoiced)', 'number'), ('retention_held', 'Retention held', 'number'),
                 ('released', 'Released', 'number'), ('retention_due', 'Retention due', 'number'), ('advance_recovered', 'Advance recovered', 'number'),
                 ('sub_retention', 'Subcontractor retention held', 'number')], rows)

    def wip(run_):
        rows = []
        m = JobCostSettings.get().revenue_method
        for j in JobProfile.objects.exclude(status='closed'):
            x = poc(j, run_.date_to, m)
            rows.append({'job': f'{j.number} {j.title}', 'contract': f(x['contract']), 'eac': f(x['eac']), 'cost': f(x['cost_to_date']), 'pct': f(x['pct_complete']),
                         'revenue': f(x['revenue_to_date']), 'billed': f(x['billed_to_date']), 'over': f(max(D0, x['over_under'])),
                         'under': f(max(D0, -x['over_under'])), 'loss': f(x['loss_provision'])})
        return ([('job', 'Job', 'text'), ('contract', 'Contract', 'number'), ('eac', 'Cost at completion', 'number'), ('cost', 'Cost to date', 'number'),
                 ('pct', '% complete', 'number'), ('revenue', 'Revenue earned', 'number'), ('billed', 'Billed', 'number'), ('over', 'Billed not earned', 'number'),
                 ('under', 'Earned not billed', 'number'), ('loss', 'Loss provision', 'number')], rows, {'no_totals': ('pct',)})

    def cash(run_):
        rows = [{'job': ln.job.number, 'month': ln.month.strftime('%m/%Y'), 'inflow': f(ln.inflow), 'outflow': f(ln.outflow), 'net': f(dec(ln.inflow) - dec(ln.outflow))}
                for ln in CashPlanLine.objects.select_related('job').order_by('month', 'job__number')]
        cum = 0
        for r in rows:
            cum += r['net']
            r['cumulative'] = round(cum, 2)
        return ([('month', 'Month', 'text'), ('job', 'Job', 'text'), ('inflow', 'Money in', 'number'), ('outflow', 'Money out', 'number'), ('net', 'Net', 'number'),
                 ('cumulative', 'Cumulative', 'number')], rows, {'no_totals': ('cumulative',), 'filters': ['job']})

    def labour(run_):
        rows = [{'month': t.month.strftime('%m/%Y'), 'job': t.job.number, 'employee': S._emp(t.employee), 'hours': f(t.hours), 'provisional': f(t.provisional),
                 'actual': f(t.actual), 'variance': f(t.variance)} for t in PayrollTrueUp.objects.filter(month__gte=run_.date_from.replace(day=1),
                                                                                                         month__lte=run_.date_to).select_related('job', 'employee')]
        return ([('month', 'Month', 'text'), ('job', 'Job', 'text'), ('employee', 'Employee', 'text'), ('hours', 'Hours', 'number'), ('provisional', 'Provisional', 'number'),
                 ('actual', 'Payroll', 'number'), ('variance', 'Variance', 'number')], rows, {'filters': ['job']})

    return {'jc-billing': ('Billing and retention statement', 'Job Costing', 'Claimed, retention held, released and due, advance recovered, subcontractor retention.',
                           billing, None, codes),
            'jc-wip': ('Over and under billing (WIP schedule)', 'Job Costing', 'Contract, cost at completion, % complete, revenue earned, billed, over and under billing, '
                       'loss provision.', wip, 'month', acc),
            'jc-cash': ('Job cash flow', 'Job Costing', 'Money in and out of the jobs by month.', cash, None, codes),
            'jc-labour': ('Labour true-up', 'Job Costing', 'Provisional labour cost against the payroll allocated to each job.', labour, 'month', acc)}


RP.EXTRA.append(p2_reports)

# ====================================================================== settings and features
app.settings_fields = tuple(app.settings_fields) + ('revenue_account', 'retention_account', 'advance_account', 'retention_vat', 'vat_pct', 'revenue_method')
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features += [
    _F('site_requests', 'Site material requests', 'Site', 'The site asks for material; the store issues it to the job and the rest goes to Purchase.', regs=('mreq', 'mrline'),
       in_use=lambda: MaterialRequest.objects.count()),
    _F('retention', 'Retention', 'Billing', 'Customer retention held on each claim and released at completion or after the defects period; subcontractor retention '
       'from the purchase orders.', regs=('retention',), fields={'job': ('retention_pct', 'retention_vat')}, in_use=lambda: RetentionEntry.objects.count()),
    _F('billing_methods', 'Billing methods and claims', 'Billing', 'Progress %, lump-sum milestones, unit price (re-measured), cost-plus and time and materials: '
       'claims, certified and invoiced in Accounting.', regs=('billline', 'claim', 'cline'), in_use=lambda: ProgressClaim.objects.count()),
    _F('poc_revenue', 'Revenue by % of completion', 'Billing', 'Revenue earned by cost to cost or the certified progress; over and under billing; the loss provision; '
       'simulate, post, reverse.', regs=('revenue',), needs=('billing_methods',), in_use=lambda: RevenueRun.objects.filter(status='posted').count()),
    _F('job_cash_flow', 'Job cash flow', 'Billing', 'Money in and out of each job by month, also in the cash forecast of Accounting.', regs=('cashplan',),
       in_use=lambda: CashPlanLine.objects.filter(source='plan').count()),
    _F('made_to_order', 'Quotation to production', 'Production', 'Estimate lines marked Make become production orders for the job (always made, whatever the stock); '
       'on close their cost reaches the job split into material and fabrication.', regs=('production',), fields={'estline': ('supply_mode',)},
       in_use=lambda: JobProductionLink.objects.count()),
    _F('task_progress', 'Task quantities and progress', 'Site', "Quantities on the project's tasks drive the work package progress, progress claims, revenue and "
       'earned value; hold points; HSE permits on tasks; delays.', regs=('taskqty', 'delay'), in_use=lambda: TaskMeasure.objects.count()),
    _F('loaded_labour', 'Fully loaded labour and payroll true-up', 'Labour', 'Timesheets at the fully loaded rate (gross pay, accruals, visa, insurance, medical …) '
       'as provisional cost, replaced by the approved payroll of the month; the labour variance.', regs=('empcost', 'trueup'),
       in_use=lambda: PayrollTrueUp.objects.count()),
]
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))
