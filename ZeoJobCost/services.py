"""ZEO Job Costing services (v1.94.0): estimates, jobs, budgets and control, the job cost ledger rebuilt from the documents of the other apps,
re-tag, openings, close checks, figures for the dashboard and the reports.

The ledger (JobCostEntry) holds one row per document line that reaches a job. Rows made from documents (auto=True) are rebuilt for a job
whenever one of its documents changes (signals.py) and every night, so they always equal the documents; openings and re-tags are kept.
"""
import logging
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.apps import apps as djapps
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import (D0, BudgetTransfer, CostCategory, CostType, Estimate, EstimateCost, EstimateLine, ItemCost, JobBudget, JobBudgetLine,
                     JobCostEntry, JobCostSettings, JobOpening, JobProfile, Retag, WorkPackage)

log = logging.getLogger(__name__)
Q2 = Decimal('0.01')
Q4 = Decimal('0.0001')
COST_KINDS_IN_COST = ('actual', 'opening', 'provisional', 'accrual')


class JobError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(cond, message, field=None):
    if not cond:
        if message.startswith('Accounting is not active'):   # v1.106.5 say why Accounting refused it (a missing rate, a closed period …)
            try:
                from zeo.appkit.engine import last_error
                why = last_error()
            except Exception:   # noqa: BLE001
                why = ''
            if why:
                message = f'Accounting refused it: {why}'
        raise JobError(message, field)


def r2(x):
    return Decimal(x or 0).quantize(Q2, rounding=ROUND_HALF_UP)


def r4(x):
    return Decimal(x or 0).quantize(Q4, rounding=ROUND_HALF_UP)


def dec(x):
    try:
        return Decimal(str(x if x not in (None, '') else 0))
    except Exception:   # noqa: BLE001
        return D0


def _M(label):
    try:
        return djapps.get_model(*label.split('.'))
    except (LookupError, ValueError):
        return None


def settings():
    return JobCostSettings.get()


def is_india():
    """the company keeps its books with the India GST codes (Accounting, India pack)"""
    Tax = _M('ZeoLedger.Tax')
    try:
        return Tax is not None and Tax.objects.filter(code__startswith='IN-GST', is_active=True).exists()
    except Exception:   # noqa: BLE001
        return False


def interstate(job=None, partner=None):
    """India: the supply goes between states – IGST – when the supplier's state is not the place of supply (the site of the job, IGST Act
    s.12(3)(a)); our sales: the company's GST state; a subcontractor's bill: the subcontractor's state"""
    site = (getattr(job, 'site_state', '') or '').strip()
    frm = (getattr(partner, 'state', '') or '').strip()[:2] if partner is not None else (JobCostSettings.get().gst_state or '').strip()
    return bool(site and frm and site != frm)


def tax_code(use='sale', treatment='SR', job=None, partner=None):
    """v1.100.0 the company's own tax code in Accounting for a use (sale / purchase) and a treatment (SR standard, OS out of scope, ZR …): the
    country pack decides the code and the rate (UAE SR 5 %, KSA-SR 15 %, BH-SR 10 %, OM-SR 5 % …); a company that is not VAT registered charges none.
    Returns (code, rate %) – rate None when Accounting has no such code (the code is then the treatment, as before)."""
    Tax, LS = _M('ZeoLedger.Tax'), _M('ZeoLedger.LedgerSettings')
    if Tax is None:
        return treatment, None
    if treatment == 'SR' and is_india():   # v1.100.0 India: CGST + SGST within the state, IGST between states, at the GST rate of the setting
        rt = JobCostSettings.get().gst_rate
        code = f"IN-{'IGST' if interstate(job, partner) else 'GST'}{format(dec(rt).normalize(), 'f')}{'-P' if use == 'purchase' else ''}"
        t = Tax.objects.filter(code=code, is_active=True).first()
        if t is not None:
            return t.code, Decimal(t.rate)
    try:
        if treatment == 'SR' and LS is not None and not LS.get().vat_registered:
            treatment = 'OS'
        t = Tax.objects.filter(use=use, treatment=treatment, is_active=True).order_by('id').first()
        if t is None and treatment in ('OS', 'ZR', 'EX'):   # the packs have out-of-scope codes for sales only
            t = Tax.objects.filter(treatment=treatment, is_active=True).order_by('id').first()
    except Exception:   # noqa: BLE001  Accounting not migrated in this company
        return treatment, None
    return (t.code, Decimal(t.rate)) if t else (treatment, None)


def vat_rate(use='sale', job=None):
    """the standard VAT (GST) rate of the company: its standard tax code in Accounting, else the Job Costing setting"""
    code, rate = tax_code(use, 'SR', job)
    return rate if rate is not None else dec(JobCostSettings.get().vat_pct)


def vat_of(*amounts, job=None):
    """VAT line by line as Accounting works it out (each line rounded), so a claim shows the VAT of its invoice; amounts signed"""
    rt = vat_rate(job=job)
    return sum((r2(dec(a) * rt / 100) for a in amounts), Decimal(0))


def app():
    from .app import app as a
    return a


def active():
    try:
        return JobCostSettings.objects.filter(activated_at__isnull=False).exists()
    except Exception:   # noqa: BLE001 – no table yet (another company, before migrate)
        return False


def features_on(key):
    """a feature of Settings › Job Costing › Features is on (an unknown key is off)"""
    try:
        from zeo.appkit import features
        a = app()
        if key not in {f.key for f in getattr(a, 'features', [])}:
            return False
        return bool(features.state(a).get(key))
    except Exception:   # noqa: BLE001
        return False


def today():
    from zeo.appkit.engine import today as t
    return t()


def next_number(kind, prefix):
    return app().next_number(kind, prefix)


def job_number():
    """JOB/YYYY/#### (the prefix from the settings)"""
    s = settings()
    y = today().year
    from .models import JobSequence
    with transaction.atomic():
        seq, _ = JobSequence.objects.select_for_update().get_or_create(kind=f'job{y}')
        seq.last += 1
        seq.save()
    return f'{s.job_prefix or "JOB"}/{y}/{seq.last:04d}'


# ------------------------------------------------------------------ cost structure
def default_category(kind):
    """the default category of a cost kind (material, labour, subcontract, equipment, overhead)"""
    c = CostCategory.objects.filter(cost_type__kind=kind, is_default=True, is_active=True).first()
    return c or CostCategory.objects.filter(cost_type__kind=kind, is_active=True).order_by('code').first()


def category_for_item(product_id, service=False):
    if product_id:
        ic = ItemCost.objects.filter(product_id=product_id).select_related('category').first()
        if ic and ic.category_id:
            return ic.category
    return default_category('subcontract' if service else 'material') or default_category('material')


def category_account(cat):
    if cat is None:
        return ''
    return cat.account or cat.cost_type.account or ''


def job_of_project(pid):
    if not pid:
        return None
    return JobProfile.objects.filter(project_id=pid).first()


def package_for_task(job, task_id=None, stage_id=None):
    if task_id:
        p = WorkPackage.objects.filter(job=job, task_id=task_id).first()
        if p:
            return p
        T = _M('ProjectManagement.Task')
        t = T.objects.filter(pk=task_id).first() if T else None
        if t is not None:
            stage_id = stage_id or t.stage_id
            try:   # a sub-task (Projects TaskDetail.parent_task_id) takes the package of its parent
                TD = _M('ZeoProjects.TaskDetail')
                td = TD.objects.filter(task_id=task_id).first() if TD else None
                if td and td.parent_task_id:
                    return package_for_task(job, td.parent_task_id, stage_id)
            except Exception:   # noqa: BLE001
                pass
    if stage_id:
        return WorkPackage.objects.filter(job=job, stage_id=stage_id).first()
    return None


# ------------------------------------------------------------------ estimates
def measure_qty(layout, m, qty):
    """the quantity from the measurement of the line layout"""
    if layout is None or layout.measurement == 'none' or not m or m.get('formula'):   # v1.98.0 a quantity formula gave the quantity
        return dec(qty)
    nos, ln, w, h, kgm = (dec(m.get(k)) for k in ('nos', 'length', 'width', 'height', 'kgm'))
    nos = nos or Decimal(1)
    if layout.measurement == 'nos_l':
        return r4(nos * ln)
    if layout.measurement == 'nos_l_w':
        return r4(nos * ln * w)
    if layout.measurement == 'nos_l_w_h':
        return r4(nos * ln * w * h)
    if layout.measurement == 'nos_l_kgm':
        return Decimal(nos * ln * kgm / 1000).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)
    return dec(qty)


def part_rates(layout, line):
    """the rate per unit of each price part (a part charged as % of another part follows it)"""
    parts = list((layout.parts if layout else None) or [])
    vals = list(line.parts or [])
    out = []
    for i, p in enumerate(parts[:6]):
        if (p.get('charged_as') or 'amount') == 'pct':
            base = int(p.get('base') or 1) - 1
            b = out[base] if 0 <= base < len(out) else D0
            out.append(r4(b * dec(p.get('pct')) / 100))
        else:
            out.append(r4(dec(vals[i] if i < len(vals) else 0)))
    return out


def recalc_line(ln, est=None):
    est = est or ln.estimate
    layout = est.layout
    m = {k: str(getattr(ln, k)) for k in ('nos', 'length', 'width', 'height', 'kgm') if getattr(ln, k, None) is not None}
    if m:
        ln.measure = m
        EstimateLine.objects.filter(pk=ln.pk).update(measure=m)
    ln.qty = measure_qty(layout, ln.measure, ln.qty)
    if layout is not None:   # the rates typed per price part (dynamic fields p<layout>_<n>) → parts; information columns → info
        ex = ln.extra or {}
        n = len(layout.parts or [])
        if n:
            ln.parts = [float(dec(ex.get(f'p{layout.pk}_{i + 1}', (ln.parts or [0] * n)[i] if i < len(ln.parts or []) else 0))) for i in range(n)]
        k = len(layout.info_cols or [])
        if k:
            ln.info = [ex.get(f'i{layout.pk}_{j + 1}', '') for j in range(k)]
        EstimateLine.objects.filter(pk=ln.pk).update(parts=ln.parts, info=ln.info)
    cost = D0
    for c in ln.costs.all():
        amt = r4(dec(c.qty) * dec(c.unit_cost))
        if c.amount != amt:
            c.amount = amt
            c.save(update_fields=['amount'])
        cost += amt
    ln.unit_cost = r4(cost)
    rates = part_rates(layout, ln) if layout and layout.parts else []
    if dec(ln.rate) > 0 and not any(rates):   # one rate (a provisional sum, a lump sum line)
        ln.unit_price = r4(ln.rate)
    elif rates:
        ln.unit_price = r4(sum(rates, D0))
    else:
        mk = dec(ln.markup_pct if ln.markup_pct is not None else est.markup_pct)
        ln.unit_price = r4(ln.unit_cost * (1 + mk / 100))
    ln.amount = r2(dec(ln.qty) * ln.unit_price)
    ln.cost_amount = r2(dec(ln.qty) * ln.unit_cost)
    EstimateLine.objects.filter(pk=ln.pk).update(qty=ln.qty, unit_cost=ln.unit_cost, unit_price=ln.unit_price, amount=ln.amount, cost_amount=ln.cost_amount)
    return ln


def recalc(est):
    """totals of the estimate: provisional and optional lines stay out of the total; totals per price part"""
    layout = est.layout
    nparts = len((layout.parts if layout else None) or [])
    pt = [D0] * nparts
    cost = price = prov = D0
    for ln in est.lines.all():
        recalc_line(ln, est)
        if ln.line_kind in ('provisional', 'optional'):
            prov += ln.amount
            continue
        cost += ln.cost_amount
        price += ln.amount
        if nparts:
            for i, r in enumerate(part_rates(layout, ln)):
                pt[i] += r2(dec(ln.qty) * r)
    est.cost_total, est.price_total, est.provisional_total = r2(cost), r2(price), r2(prov)
    est.vat_total = r2(price * dec(est.vat_pct) / 100)
    est.margin_pct = r2((price - cost) * 100 / price) if price else D0
    est.part_totals = [{'label': (layout.parts[i].get('label') or f'Part {i + 1}'), 'amount': float(r2(v))} for i, v in enumerate(pt)] if nparts else []
    Estimate.objects.filter(pk=est.pk).update(cost_total=est.cost_total, price_total=est.price_total, provisional_total=est.provisional_total,
                                              vat_total=est.vat_total, margin_pct=est.margin_pct, part_totals=est.part_totals)
    return est


def part_costs(est):
    """cost and margin by price part (the costs of a line go to the part they name; empty = the first part)"""
    layout = est.layout
    parts = (layout.parts if layout else None) or []
    out = []
    for i, p in enumerate(parts):
        out.append({'label': p.get('label') or f'Part {i + 1}', 'price': D0, 'cost': D0})
    if not out:
        return []
    for ln in est.lines.exclude(line_kind__in=('provisional', 'optional')):
        for i, r in enumerate(part_rates(layout, ln)):
            out[i]['price'] += r2(dec(ln.qty) * r)
        for c in ln.costs.all():
            k = (c.part or 1) - 1
            if 0 <= k < len(out):
                out[k]['cost'] += r2(dec(ln.qty) * dec(c.amount))
    for x in out:
        x['margin'] = r2((x['price'] - x['cost']) * 100 / x['price']) if x['price'] else D0
    return out


def quotation_from_estimate(est, user=None):
    """a Sales quotation with one line per estimate line (provisional and optional lines as optional rows)"""
    must(est.partner_id, 'Choose the customer first.', 'partner')
    must(est.lines.exists(), 'Add the lines first.')
    must(not est.sales_order_id, 'The quotation is made already.')
    SO, SL = _M('ZeoSales.Order'), _M('ZeoSales.OrderLine')
    must(SO is not None, 'Sales is not installed.')
    recalc(est)
    with transaction.atomic():
        o = SO.objects.create(partner_id=est.partner_id, date=today(), status='quote', branch_id=est.branch_id,
                              notes=f'From estimate {est.number} – {est.title}'[:2000])
        try:
            from ZeoSales import app as SA
            # v1.106.13 (H7) the quotation number only, as a quotation made in Sales: the order number (SO-…) comes at Confirm –
            # the order kept SQ-… as its order number for ever
            o.quote_number = SA.app.next_number('quote', 'SQ')
            o.save(update_fields=['quote_number'])
        except Exception:   # noqa: BLE001
            pass
        tax = _vat_code(est)
        for i, ln in enumerate(est.lines.all(), 1):
            q = dec(ln.qty)
            row = SL(order=o, product_id=ln.product_id, description=ln.description[:255], qty=q, price=ln.unit_price, unit_cost=ln.unit_cost,
                     tax_code=tax, sequence=i * 10, optional=ln.line_kind in ('provisional', 'optional'), is_service=ln.supply_mode == 'install' or not ln.product_id)   # v1.106.13 (H8) a line without an item is a service
            row.net = r2(q * dec(ln.unit_price))
            row.vat = r2(row.net * dec(est.vat_pct) / 100)
            row.save()
        try:
            from ZeoSales import services as SS
            SS.totals(o)
        except Exception:   # noqa: BLE001
            pass
        est.sales_order_id = o.pk
        est.status = 'quoted'
        est.save(update_fields=['sales_order_id', 'status'])
    app().event('estimate', est.pk, f'Quotation {o.quote_number or o.number} made', user)
    return o


def _vat_code(est):
    return tax_code('sale', 'SR')[0] if dec(est.vat_pct) > 0 else tax_code('sale', 'ZR')[0]


@transaction.atomic
def job_from_estimate(est, user=None, title=None, start=None):
    """the job (shared project + job profile), its work packages and the first budget from the estimate's cost lines"""
    must(est.job_id is None, f'The job is made already ({est.job}).')
    must(est.lines.exists(), 'The estimate has no lines.')
    recalc(est)
    P = _M('ProjectManagement.Project')
    so = None
    SO = _M('ZeoSales.Order')
    if est.sales_order_id and SO is not None:
        so = SO.objects.filter(pk=est.sales_order_id).first()
    project = None
    if so is not None and so.project_id:
        project = so.project
    if project is None:
        base = (title or est.title)[:180]
        t, k = base, 2
        while P.objects.filter(title=t).exists():
            t = f'{base} ({k})'
            k += 1
        project = P.objects.create(title=t, start_date=start or today(), status='in_progress', description=f'Job from estimate {est.number}.')
        if est.branch_id:
            try:
                project.branches.add(est.branch_id)
            except Exception:   # noqa: BLE001
                pass
        if so is not None and not so.project_id:
            so.project = project
            so.save(update_fields=['project'])
    jt = est.job_type
    job = JobProfile.objects.create(project_id=project.pk, number=job_number(), title=project.title, job_type=jt, partner_id=est.partner_id,
                                    contract_value=est.price_total, retention_pct=jt.retention_pct if jt else D0,
                                    billing=jt.billing if jt else 'progress', branch_id=est.branch_id, status='active', start_date=project.start_date,
                                    estimate=est, sales_order_id=est.sales_order_id)
    codes = []
    for ln in est.lines.all():
        c = (ln.package or 'GEN').upper()[:20]
        if c not in codes:
            codes.append(c)
    S_ = _M('ProjectManagement.ProjectStage')
    pk_of = {}
    for i, c in enumerate(codes, 1):
        stage = S_.objects.create(project=project, title=c, sequence=i) if S_ else None
        wp = WorkPackage.objects.create(job=job, code=c, name=PACKAGE_NAMES.get(c, c), stage_id=stage.pk if stage else None, sequence=i * 10)
        pk_of[c] = wp
    b = JobBudget.objects.create(job=job, version=1, source=f'Estimate {est.number}')
    agg = defaultdict(lambda: [D0, D0])
    for ln in est.lines.exclude(line_kind__in=('provisional', 'optional')).prefetch_related('costs'):
        wp = pk_of[(ln.package or 'GEN').upper()[:20]]
        for c in ln.costs.all():
            k = (wp.pk, c.category_id)
            agg[k][0] += r4(dec(ln.qty) * dec(c.qty))
            agg[k][1] += r2(dec(ln.qty) * dec(c.amount))
    for (wp_id, cat_id), (q, a) in agg.items():
        JobBudgetLine.objects.create(budget=b, package_id=wp_id, category_id=cat_id, qty=q, amount=a)
    b.total = r2(sum((v[1] for v in agg.values()), D0))
    b.save(update_fields=['total'])
    est.job = job
    est.status = 'won'
    est.save(update_fields=['job', 'status'])
    sync_finance(job)
    hse_site(job)
    app().event('job', job.pk, f'Made from estimate {est.number}: contract {job.contract_value:,.2f}, budget {b.total:,.2f}', user)
    return job


PACKAGE_NAMES = {'CIV': 'Civil works', 'MEP': 'MEP works', 'FIN': 'Finishes', 'GEN': 'General', 'STR': 'Structure', 'EXT': 'External works',
                 'FAB': 'Fabrication', 'INS': 'Installation', 'TC': 'Testing and commissioning', 'PRE': 'Preliminaries'}


def sync_finance(job):
    """the existing Projects screens keep working: contract value and budget of ProjectControl.ProjectFinance follow the job"""
    PF = _M('ProjectControl.ProjectFinance')
    if PF is None:
        return
    b = approved_budget(job) or job.budgets.order_by('-version').first()
    defaults = {'contract_value': r2(job.revised_value), 'budget_amount': r2(b.total if b else 0), 'currency': job.currency or 'AED', 'billing_type': 'fixed'}
    if job.partner_id:
        defaults.update(customer_partner_id=job.partner_id, customer_name=str(job.partner)[:200])
    PF.objects.update_or_create(project_id=job.project_id, defaults=defaults)


@transaction.atomic
def make_job(project, user=None, **kw):
    """a job profile for an existing project (Projects › project › Job costing)"""
    must(not JobProfile.objects.filter(project_id=project.pk).exists(), 'The project is a job already.')
    job = JobProfile.objects.create(project_id=project.pk, number=job_number(), title=project.title, status='active', start_date=project.start_date, **kw)
    sync_finance(job)
    hse_site(job)
    app().event('job', job.pk, 'Job made for the project', user)
    return job


def hse_site(job):
    """v1.94.0 HSE link 1: the HSE site of the job (when HSE is installed and the link is on)"""
    if not features_on('hse_links'):
        return None
    Site = _M('ZeoHSE.Site')
    if Site is None:
        return None
    try:
        s = Site.objects.filter(project_id=job.project_id).first()
        if s is None:
            code = (job.number or f'JOB{job.pk}').replace('/', '-')[:30]
            s = Site.objects.create(code=code, name=job.title[:150], kind='Project site', project_id=job.project_id, branch_id=job.branch_id)
        if job.hse_site_id != s.pk:
            JobProfile.objects.filter(pk=job.pk).update(hse_site_id=s.pk)
            job.hse_site_id = s.pk
        return s
    except Exception:   # noqa: BLE001 – HSE tables not in this company
        log.exception('HSE site of job %s', job.pk)
        return None


# ------------------------------------------------------------------ budgets
def approved_budget(job):
    return job.budgets.filter(status='approved').order_by('-version').first()


@transaction.atomic
def approve_budget(b, user=None):
    must(b.status == 'draft', 'Only a draft budget is approved.')
    b.total = r2(b.lines.aggregate(s=Sum('amount'))['s'] or 0)
    JobBudget.objects.filter(job=b.job, status='approved').exclude(pk=b.pk).update(status='superseded')
    b.status, b.approved_by, b.approved_at = 'approved', (user if user and user.is_authenticated else None), timezone.now()
    b.save()
    sync_finance(b.job)
    app().event('budget', b.pk, f'Approved: {b.total:,.2f}', user)
    return b


@transaction.atomic
def revise_budget(b, user=None):
    """a new draft version from this one (lines copied)"""
    job = b.job
    v = (job.budgets.order_by('-version').values_list('version', flat=True).first() or 0) + 1
    n = JobBudget.objects.create(job=job, version=v, source=f'Copy of version {b.version}', total=b.total)
    for ln in b.lines.all():
        JobBudgetLine.objects.create(budget=n, package_id=ln.package_id, category_id=ln.category_id, qty=ln.qty, amount=ln.amount)
    return n


def revised_budget(job):
    """{(package id, category id): revised amount} = approved budget + approved transfers"""
    out = defaultdict(lambda: D0)
    b = approved_budget(job)
    if b is not None:
        for ln in b.lines.all():
            out[(ln.package_id, ln.category_id)] += dec(ln.amount)
    for t in job.transfers.filter(status='approved'):
        out[(t.from_package_id, t.from_category_id)] -= dec(t.amount)
        out[(t.to_package_id, t.to_category_id)] += dec(t.amount)
    for fn in BUDGET_EXTRA:   # v1.96.0 approved variations raise the budget
        for k, v in (fn(job) or {}).items():
            out[k] += dec(v)
    return out


BUDGET_EXTRA = []


def spent(job, exclude_po=None, on=None):
    """{(package id, category id): (actual, committed)}"""
    out = defaultdict(lambda: [D0, D0])
    qs = job.entries.all()
    if on:   # v1.106.5
        qs = qs.filter(date__lte=on)
    if exclude_po:
        qs = qs.exclude(source_app='purchase', source_model='order', source_id=exclude_po, kind='commitment')
    for e in qs.values('package_id', 'category_id', 'kind').annotate(s=Sum('amount')):
        k = (e['package_id'], e['category_id'])
        if e['kind'] == 'commitment':
            out[k][1] += dec(e['s'])
        elif e['kind'] in COST_KINDS_IN_COST:
            out[k][0] += dec(e['s'])
    return out


def available(job, package_id, category_id, exclude_po=None, by_category=False):
    rb = revised_budget(job)
    sp = spent(job, exclude_po)
    if by_category or not any(k[0] == package_id and k[1] == category_id for k in rb):
        bud = sum((v for k, v in rb.items() if k[1] == category_id), D0)
        act = sum((v[0] for k, v in sp.items() if k[1] == category_id), D0)
        com = sum((v[1] for k, v in sp.items() if k[1] == category_id), D0)
    else:
        bud = rb.get((package_id, category_id), D0)
        a, c = sp.get((package_id, category_id), (D0, D0))
        act, com = a, c
    return bud, act, com, bud - act - com


@transaction.atomic
def submit_transfer(t, user=None):
    must(t.status == 'draft', 'Only a draft transfer is submitted.')
    must(dec(t.amount) > 0, 'Enter the amount.', 'amount')
    must((t.from_package_id, t.from_category_id) != (t.to_package_id, t.to_category_id), 'Choose another place to move the budget to.', 'to_category')
    t.status, t.requested_by = 'submitted', (user if user and user.is_authenticated else None)
    if not t.number:
        t.number = next_number('transfer', 'BT')
    t.save()
    return t


@transaction.atomic
def approve_transfer(t, user=None):
    must(t.status == 'submitted', 'Only a submitted transfer is approved.')
    bud, act, com, left = available(t.job, t.from_package_id, t.from_category_id)
    must(dec(t.amount) <= left, f'Only {left:,.2f} of {t.from_category} is not spent or committed – the transfer is {dec(t.amount):,.2f}.')
    t.status, t.approved_by, t.approved_at = 'approved', (user if user and user.is_authenticated else None), timezone.now()
    t.save()
    app().event('transfer', t.pk, f'Approved: {dec(t.amount):,.2f} from {t.from_category} to {t.to_category}', user)
    return t


def po_budget_check(order, mode=None):
    """v1.94.0 the purchase order (or request) against the job budget by work package and category.
    Returns warnings (Notify) or raises JobError (Block); [] when every line fits."""
    s = settings()
    closed_job_check(order)   # v1.106.5 whatever the budget control
    mode = mode or s.budget_control
    if mode == 'off' or not features_on('budget_control'):
        return []
    need = defaultdict(lambda: D0)
    jobs = {}
    rate = _fx_rate(getattr(order, 'currency', ''), getattr(order, 'date', None) or today())   # v1.106.5 a foreign-currency order in the company currency
    for ln in order.lines.all():
        pid = getattr(ln, 'project_id', None) or getattr(order, 'project_id', None)
        job = jobs.get(pid) or job_of_project(pid)
        if job is None:
            continue
        jobs[pid] = job
        cat_id = getattr(ln, 'cost_category_id', None) or getattr(category_for_item(ln.product_id, getattr(ln, 'is_service', False)), 'pk', None)
        if not cat_id:
            continue
        net = r2(dec(ln.qty) * dec(ln.price) * (1 - dec(getattr(ln, 'discount', 0)) / 100) * rate)
        need[(job.pk, getattr(ln, 'work_package_id', None), cat_id)] += net
    out = []
    tol = dec(s.tolerance_pct)
    for (job_id, wp, cat_id), amt in need.items():
        job = next(j for j in jobs.values() if j.pk == job_id)
        bud, act, com, left = available(job, wp, cat_id, exclude_po=order.pk if order.pk else None)
        allowed = left + r2(bud * tol / 100)
        if amt > allowed:
            cat = CostCategory.objects.get(pk=cat_id)
            msg = (f'{job.number} {cat.code}: this order {amt:,.2f} – budget {bud:,.2f}, spent {act:,.2f}, committed {com:,.2f}, '
                   f'left {left:,.2f}.')
            out.append(msg)
    if out and mode == 'block':
        raise JobError('Over the job budget: ' + ' '.join(out) + ' A job manager can override it with a reason, or move budget with a transfer.')
    if out:
        _notify_over(jobs.values(), order, out)
    return out


def closed_job_check(order):
    """v1.106.5 no new purchase order or request on a closed job (Reopen the job first)"""
    pids = {getattr(order, 'project_id', None)} | {getattr(ln, 'project_id', None) for ln in order.lines.all()}
    shut = [j.number for j in JobProfile.objects.filter(project_id__in=[p for p in pids if p], status='closed')]
    must(not shut, f'Job {", ".join(shut)} is closed – reopen it (Job › Reopen) before ordering for it.')


def _notify_over(jobs, order, msgs):
    for job in jobs:
        try:
            if job.manager_id:
                app().tell_emp(job.manager, f'Over budget – {job.number}', ' '.join(msgs), 'job', job.pk, job.number, app().page + f'r/job/{job.pk}',
                               summary=f'Order {getattr(order, "number", "")} is over the budget of {job.number}')
        except Exception:   # noqa: BLE001
            log.exception('budget notice')


# ------------------------------------------------------------------ the job cost ledger
def _qty_price(ln):
    return dec(ln.qty), dec(ln.price) * (1 - dec(getattr(ln, 'discount', 0)) / 100)


def _fx_rate(cur, on, doc_id=None):
    """v1.106.5 1 unit of a document's currency in the company currency: the rate of its Accounting document when it has one, else the rate of
    the day (Accounting › Exchange rates), else the Gulf peg; 1 for the company currency"""
    try:
        from ZeoLedger import services as LS
        base = LS.base_currency()
    except Exception:   # noqa: BLE001  Accounting not installed
        return Decimal(1)
    cur = (cur or '').upper()
    if not cur or cur == base:
        return Decimal(1)
    if doc_id:
        d = _M('ZeoLedger.Document').objects.filter(pk=doc_id).only('rate', 'currency').first()
        if d is not None and dec(d.rate) and (d.currency or '').upper() == cur:
            return dec(d.rate)
    try:
        return dec(LS.fx(cur, on or today()))
    except Exception:   # noqa: BLE001  no rate entered: the peg (AED base), else 1 with the foreign amount kept on the entry
        peg = {'USD': '3.6725', 'SAR': '0.97933', 'QAR': '1.00890', 'OMR': '9.5500', 'BHD': '9.7676', 'KWD': '11.95'}.get(cur) if base == 'AED' else None
        return Decimal(peg) if peg else Decimal(1)


def _fx(row, cur, rate):
    """v1.106.5 a row in a foreign currency: amount in the company currency, the original in fx_amount / currency"""
    if rate != 1:
        row['fx_amount'], row['currency'] = row['amount'], (cur or '').upper()
        row['amount'] = r2(dec(row['amount']) * rate)
    return row


def _po_rows(job):
    """commitments of the purchase orders and the actual cost of their bills (service and non-stock lines; stock lines count when issued)"""
    PO, POL, Bill = _M('ZeoPurchase.Order'), _M('ZeoPurchase.OrderLine'), _M('ZeoPurchase.Bill')
    if PO is None:
        return []
    rows = []
    pid = job.project_id
    line_q = Q(order__project_id=pid, project__isnull=True) | Q(project_id=pid) if _has_field(POL, 'project') else Q(order__project_id=pid)
    lines = POL.items.filter(line_q).exclude(order__status__in=('draft', 'cancelled', 'approval')).select_related('order', 'product', 'order__supplier')
    for ln in lines:
        o = ln.order
        q, pr = _qty_price(ln)
        stock = _stock_line(ln)
        cat = _cat_of(ln)
        wp = getattr(ln, 'work_package_id', None)
        left = q - (dec(ln.received) if stock else dec(ln.billed_qty)) - (D0 if stock else dec(getattr(ln, 'returned', 0)))
        if o.status in ('closed',):
            left = D0
        if left > 0:
            od = o.date if hasattr(o, 'date') else today()
            rows.append(_fx(dict(kind='commitment', date=od, category=cat, package_id=wp, source_app='purchase',
                                 source_model='order', source_id=o.pk, source_line=ln.pk, document=o.number or '', partner=str(o.supplier)[:150],
                                 description=(ln.description or str(ln.product or ''))[:255], qty=left, amount=r2(left * pr)),
                            o.currency, _fx_rate(o.currency, od)))   # v1.106.5 a foreign-currency order in the company currency
    if Bill is not None:
        ids = {x.order_id for x in lines}
        for b in Bill.objects.filter(order_id__in=ids).select_related('order'):
            bcur = getattr(b, 'currency', '') or b.order.currency
            brate = _fx_rate(bcur, b.date, getattr(b, 'doc_id', None))   # v1.106.5 the bill's own rate in Accounting
            for x in b.lines or []:
                try:
                    ln = next((l for l in lines if l.pk == int(x.get('line'))), None)
                except (TypeError, ValueError):
                    ln = None
                if ln is None or _stock_line(ln):
                    continue
                q = dec(x.get('qty'))
                pr = dec(x.get('price') or ln.price) * (1 - dec(ln.discount) / 100)
                amt = r2(q * pr) * (-1 if b.kind == 'debit' else 1)
                cat = CostCategory.objects.filter(pk=x.get('cost_category_id')).first() if x.get('cost_category_id') else _cat_of(ln)
                rows.append(_fx(dict(kind='actual', date=b.date, category=cat, package_id=x.get('work_package_id') or getattr(ln, 'work_package_id', None),
                                     source_app='purchase', source_model='bill', source_id=b.pk, source_line=ln.pk, document=b.doc_number or b.supplier_ref,
                                     partner=str(ln.order.supplier)[:150], description=(ln.description or str(ln.product or ''))[:255], qty=q, amount=amt),
                                bcur, brate))
    return rows


def _has_field(model, name):
    try:
        model._meta.get_field(name)
        return True
    except Exception:   # noqa: BLE001
        return False


def _stock_line(ln):
    try:
        from ZeoPurchase.services import stock_line
        return bool(stock_line(ln))
    except Exception:   # noqa: BLE001
        return bool(ln.product_id and getattr(ln.product, 'track_stock', False) and not ln.is_service)


_CATS = {}


def _cat_of(ln):
    cid = getattr(ln, 'cost_category_id', None)
    if cid:
        c = CostCategory.objects.filter(pk=cid).first()
        if c:
            return c
    return category_for_item(ln.product_id, getattr(ln, 'is_service', False))


def _stock_rows(job):
    """stock issued to the job (consumption, delivery, scrap), returns from site; production orders are counted by their own WIP"""
    Doc, Line = _M('ZeoInventory.StockDoc'), _M('ZeoInventory.StockDocLine')
    if Doc is None:
        return []
    rows = []
    docs = Doc.objects.filter(project_id=job.project_id, status='posted', kind__in=('consumption', 'delivery', 'scrap', 'dropship', 'return_in'))
    if _has_field(Doc, 'origin_app'):
        docs = docs.exclude(origin_app='manufacturing')
    for d in docs:
        sign = Decimal(-1) if d.kind == 'return_in' else Decimal(1)
        lines = list(d.lines.all().select_related('product'))
        vals = {}
        for ln in lines:
            v = D0
            for m in ln.moves.all():
                v += abs(dec(m.value))
            vals[ln.pk] = v
        total = sum(vals.values(), D0)
        if total == 0 and dec(getattr(d, 'total_value', 0)):   # no values per move: the document value by quantity
            tq = sum((abs(dec(l.base_qty or l.qty)) for l in lines), D0) or Decimal(1)
            for ln in lines:
                vals[ln.pk] = r2(abs(dec(d.total_value)) * abs(dec(ln.base_qty or ln.qty)) / tq)
        for ln in lines:
            cat = CostCategory.objects.filter(pk=getattr(ln, 'cost_category_id', None)).first() if getattr(ln, 'cost_category_id', None) else category_for_item(ln.product_id)
            rows.append(dict(kind='actual', date=d.date, category=cat, package_id=getattr(ln, 'work_package_id', None), source_app='inventory',
                             source_model='stockdoc', source_id=d.pk, source_line=ln.pk, document=d.number or '', partner='',
                             description=str(ln.product)[:255], qty=sign * abs(dec(ln.qty)), amount=r2(sign * vals.get(ln.pk, D0))))
    return rows


def _mfg_rows(job):
    """production orders of the job: while open their work in progress; when closed what they cost (material, labour and overhead)"""
    MO = _M('ZeoMfg.ProductionOrder')
    if MO is None:
        return []
    rows = []
    try:
        from .models import JobProductionLink
    except ImportError:   # before 1.95.0
        JobProductionLink = None
    for mo in MO.objects.filter(project_id=job.project_id).exclude(status__in=('draft', 'cancelled')).select_related('product'):
        link = JobProductionLink.objects.filter(order_id=mo.pk).first() if JobProductionLink else None
        wp = link.package_id if link else None
        mat, lab, ovh = dec(mo.material_cost), dec(mo.labour_cost), dec(mo.overhead_cost)
        out_v = dec(getattr(mo, 'output_value', 0))
        if mo.status in ('closed', 'done') and link is not None:
            # made for the job (Make line): the whole cost reaches the job split by price part (material / fabrication)
            mcat = link.material_category or default_category('material')
            fcat = link.fabrication_category or default_category('labour')
            if mat:
                rows.append(dict(kind='actual', date=getattr(mo, 'end_date', None) or today(), category=mcat, package_id=wp, source_app='manufacturing',
                                 source_model='order', source_id=mo.pk, source_line=1, document=mo.number, description=f'{mo.product} – materials',
                                 qty=dec(mo.done_qty), amount=r2(mat)))
            if lab + ovh:
                rows.append(dict(kind='actual', date=getattr(mo, 'end_date', None) or today(), category=fcat, package_id=wp, source_app='manufacturing',
                                 source_model='order', source_id=mo.pk, source_line=2, document=mo.number, description=f'{mo.product} – fabrication',
                                 qty=dec(mo.done_qty), amount=r2(lab + ovh)))
            continue
        if mo.status not in ('closed', 'done'):
            wip = r2(mat + lab + ovh - out_v)
            if wip:
                rows.append(dict(kind='actual', date=getattr(mo, 'start_date', None) or today(), category=(link.material_category if link else None) or default_category('material'),
                                 package_id=wp, source_app='manufacturing', source_model='order', source_id=mo.pk, source_line=0, document=mo.number,
                                 description=f'{mo.product} – work in progress', qty=dec(mo.qty), amount=wip))
    return rows


def _timesheet_rows(job):
    """approved timesheets at their cost (Projects); from phase 2 at the loaded rate as provisional cost, trued up by the approved payroll"""
    TS, TX = _M('ProjectManagement.TimeSheet'), _M('ProjectControl.TimesheetExtra')
    if TS is None or TX is None:
        return []
    rows = []
    lab = default_category('labour')
    ts = {t.pk: t for t in TS.objects.filter(project_id=job.project_id).select_related('employee', 'task')}
    if not ts:
        return []
    loaded = features_on('loaded_labour')
    trued = set()
    if loaded:
        from .models import PayrollTrueUp
        trued = {(x.employee_id, x.month) for x in PayrollTrueUp.objects.filter(job=job)}
    for x in TX.objects.filter(timesheet_id__in=list(ts), approval_status='approved'):
        t = ts[x.timesheet_id]
        hrs = dec(x.hours)
        amt = dec(x.cost_amount)
        kind = 'actual'
        if loaded:
            from . import labour as LB
            rate = LB.loaded_rate(t.employee, t.date)
            if rate:
                amt = r2(hrs * rate)
            month = t.date.replace(day=1)
            kind = 'actual' if (t.employee_id, month) in trued else 'provisional'
            if (t.employee_id, month) in trued:
                continue   # replaced by the payroll true-up rows
        wp = package_for_task(job, t.task_id)
        rows.append(dict(kind=kind, date=t.date, category=lab, package_id=wp.pk if wp else None, source_app='projects', source_model='timesheet',
                         source_id=t.pk, source_line=None, document=f'TS {t.pk}', partner=_emp(t.employee), description=(t.description or '')[:255],
                         qty=hrs, amount=r2(amt)))
    return rows


def _emp(e):
    if e is None:
        return ''
    return f'{e.emp_code} {e.emp_first_name or ""} {e.emp_last_name or ""}'.strip()[:150]


EXP_KIND = {'third_party': 'subcontract', 'license': 'overhead', 'travel': 'overhead', 'hardware': 'equipment', 'other': 'overhead'}


def _expense_rows(job):
    PE = _M('ZeoProjects.ProjectExpense')
    if PE is None:
        return []
    rows = []
    hse = hse_category()
    for x in PE.objects.filter(project_id=job.project_id):
        cat = hse if (hse and x.description.startswith('HSE claim')) else (default_category(EXP_KIND.get(x.category, 'overhead')) or default_category('overhead'))
        rows.append(dict(kind='actual', date=x.date, category=cat, package_id=None, source_app='projects', source_model='expense', source_id=x.pk,
                         source_line=None, document=f'EXP {x.pk}', partner=(x.vendor or '')[:150], description=x.description[:255], qty=Decimal(1),
                         amount=r2(x.amount)))
    return rows


def hse_category():
    return CostCategory.objects.filter(code__in=('OH-HSE', 'HSE')).first()


# v1.106.5 apps whose supplier documents reach the job through their own rows (not again from Accounting)
OWN_COST_SOURCES = ('purchase', 'jobcosting', 'inventory', 'expenses', 'expense', 'payroll', 'manufacturing', 'mfg', 'projects', 'pos', 'sales', 'assets')


def _journal_rows(job):
    """manual journals and GL payments with the job's project dimension on cost accounts"""
    EL = _M('ZeoLedger.EntryLine')
    if EL is None:
        return []
    try:
        from ZeoProjects.erp_links import dims_for
        dm = dims_for(job.project_id)
    except Exception:   # noqa: BLE001
        dm = {}
    if not dm:
        return []
    (code, val), = list(dm.items())[:1]
    rows = []
    q = Q(entry__source__in=('manual', 'payment', 'receipt', 'gl'))
    # v1.106.5 supplier bills and debit notes entered in Accounting (not made by Purchase, Job Costing or another app that brings its own cost)
    Doc = _M('ZeoLedger.Document')
    if Doc is not None:
        own = Doc.objects.filter(kind__in=('bill', 'debit'), entry__isnull=False).exclude(source__in=OWN_COST_SOURCES).values('entry_id')
        q |= Q(entry_id__in=own)
    qs = EL.objects.filter(q, posted=True, dims__contains={code: val}, account__type='expense').select_related('entry', 'account')
    acc_cat = {}
    for c in CostCategory.objects.exclude(account=''):
        acc_cat.setdefault(c.account, c)
    for ln in qs:
        cat = acc_cat.get(ln.account.code) or default_category('overhead')
        rows.append(dict(kind='actual', date=ln.date or ln.entry.date, category=cat, package_id=None, source_app='accounting', source_model='entry',
                         source_id=ln.entry_id, source_line=ln.pk, document=ln.entry.number or '', partner='', description=(ln.description or ln.entry.narration or '')[:255],
                         qty=Decimal(1), amount=r2(dec(ln.debit) - dec(ln.credit))))
    return rows


def _revenue_rows(job):
    """what was invoiced on the job's sales orders (before VAT)"""
    SO, SL = _M('ZeoSales.Order'), _M('ZeoSales.OrderLine')
    if SO is None:
        return []
    rows = []
    for o in SO.objects.filter(project_id=job.project_id).exclude(status__in=('cancelled', 'lost', 'merged')):
        for ln in SL.objects.filter(order=o, optional=False):
            q = dec(ln.qty)
            if q and dec(ln.invoiced_qty):
                sd = getattr(o, 'confirmed_at', None) and o.confirmed_at.date() or o.date
                rows.append(_fx(dict(kind='revenue', date=sd, category=None, package_id=None,
                                     source_app='sales', source_model='order', source_id=o.pk, source_line=ln.pk, document=o.number, partner=str(o.partner)[:150],
                                     description=(ln.description or '')[:255], qty=dec(ln.invoiced_qty), amount=r2(dec(ln.net) * dec(ln.invoiced_qty) / q)),
                                getattr(o, 'currency', ''), _fx_rate(getattr(o, 'currency', ''), sd)))   # v1.106.5 in the company currency
    return rows


SOURCES = [_po_rows, _stock_rows, _mfg_rows, _timesheet_rows, _expense_rows, _journal_rows, _revenue_rows]
EXTRA_SOURCES = []   # later phases add theirs (claims, certificates, payroll true-up, shared costs …)


def _key(r):
    return (r['source_app'], r['source_model'], r['source_id'], r['source_line'])


@transaction.atomic
def rebuild(job):
    """the job's rows made from documents, made again (openings and re-tagged rows are kept)"""
    moved = {(x.source_app, x.source_model, x.source_id, x.source_line) for x in Retag.objects.all()}
    rows = []
    for fn in SOURCES + EXTRA_SOURCES:
        try:
            rows += fn(job) or []
        except Exception:   # noqa: BLE001 – one source failing never stops the others
            log.exception('job %s source %s', job.pk, fn.__name__)
    # the rows are matched to the stored ones by their document line, so a row keeps its id while its document lives (links stay valid)
    have = {}
    for e in JobCostEntry.objects.filter(job=job, auto=True):
        have.setdefault((e.kind, e.source_app, e.source_model, e.source_id, e.source_line), []).append(e)
    new, upd, keep = [], [], set()
    for r in rows:
        if r['kind'] != 'commitment' and _key(r) in moved:
            continue   # re-tagged to another place: that place keeps it
        if not r.get('amount') and r['kind'] != 'commitment':
            continue
        cat = r.pop('category', None)
        vals = {k: v for k, v in r.items() if k in ENTRY_FIELDS}
        k = (r['kind'], r['source_app'], r['source_model'], r['source_id'], r['source_line'])
        lst = have.get(k)
        if lst:
            e = lst.pop(0)
            keep.add(e.pk)
            changed = e.category_id != getattr(cat, 'pk', None)
            e.category = cat
            for f_, v in vals.items():
                if getattr(e, f_) != v:
                    setattr(e, f_, v)
                    changed = True
            if changed:
                upd.append(e)
        else:
            new.append(JobCostEntry(job=job, category=cat, auto=True, **vals))
    JobCostEntry.objects.filter(job=job, auto=True).exclude(pk__in=keep).delete()
    if upd:
        JobCostEntry.objects.bulk_update(upd, ['category', 'date', 'kind', 'package_id', 'document', 'partner', 'description', 'qty', 'amount', 'fx_amount', 'currency'])
    JobCostEntry.objects.bulk_create(new)
    return len(keep) + len(new)


ENTRY_FIELDS = {'date', 'kind', 'package_id', 'source_app', 'source_model', 'source_id', 'source_line', 'document', 'partner', 'description', 'qty', 'amount',
                'fx_amount', 'currency'}


def rebuild_project(pid):
    job = job_of_project(pid)
    if job is not None:
        rebuild(job)
    return job


def rebuild_all():
    n = 0
    for job in JobProfile.objects.exclude(status='closed'):
        rebuild(job)
        n += 1
    return n


def openings(job):
    """openings typed or imported → ledger rows (kept by rebuilds: auto=False)"""
    JobCostEntry.objects.filter(job=job, kind='opening', auto=False, source_model='opening').delete()
    rows = []
    for o in job.openings.all():
        if dec(o.amount):
            rows.append(JobCostEntry(job=job, date=o.as_of, kind='opening', category_id=o.category_id, package_id=o.package_id, source_app='jobcosting',
                                     source_model='opening', source_id=o.pk, document='Opening', description=o.note or 'Cost to date (opening)',
                                     amount=r2(o.amount), auto=False))
        if dec(o.billed):
            rows.append(JobCostEntry(job=job, date=o.as_of, kind='revenue', category_id=None, package_id=o.package_id, source_app='jobcosting',
                                     source_model='opening', source_id=o.pk, document='Opening', description='Billed to date (opening)',
                                     amount=r2(o.billed), auto=False))
    JobCostEntry.objects.bulk_create(rows)
    return len(rows)


def import_openings(job, rows, as_of):
    """rows: [{category: code, package: code, amount, billed}] (from the Excel template)"""
    n = 0
    for r in rows:
        cat = CostCategory.objects.filter(code=str(r.get('category') or '').strip()).first()
        must(cat is not None, f'Unknown cost category "{r.get("category")}".')
        wp = WorkPackage.objects.filter(job=job, code=str(r.get('package') or '').strip()).first() if r.get('package') else None
        JobOpening.objects.create(job=job, as_of=as_of, category=cat, package=wp, amount=dec(r.get('amount')), billed=dec(r.get('billed')),
                                  note=str(r.get('note') or '')[:200])
        n += 1
    openings(job)
    return n


@transaction.atomic
def retag(entry, to_job, to_category=None, to_package=None, reason='', user=None):
    """move a cost to another job, category or package: the row moves (with a re-tag record); the old job never makes it again"""
    s = settings()
    must(entry.kind in ('actual', 'provisional'), 'Only actual costs are re-tagged (commitments follow their order).')
    if s.cost_lock_date and entry.date <= s.cost_lock_date:
        raise JobError(f'Costs on or before the cost lock date {s.cost_lock_date:%d/%m/%Y} are not re-tagged.')
    must(reason, 'Give the reason.', 'reason')
    must(to_job is not None, 'Choose the job.', 'to_job')
    rt = Retag.objects.create(source_app=entry.source_app, source_model=entry.source_model, source_id=entry.source_id or 0, source_line=entry.source_line,
                              from_job=entry.job, to_job=to_job, to_category=to_category or entry.category, to_package=to_package, reason=reason,
                              user=user if user and user.is_authenticated else None)
    old_job = entry.job
    entry.job, entry.category, entry.package = to_job, to_category or entry.category, to_package
    entry.auto, entry.retagged = False, True   # the row moves (same id); rebuilds of the old job skip its document line
    entry.save()
    rebuild(old_job)
    _retag_dims(entry, to_job, old_job)
    app().event('job', old_job.pk, f'{entry.document} {entry.amount:,.2f} re-tagged to {to_job.number} {to_category or entry.category}: {reason}', user)
    return rt


def _retag_dims(entry, to_job, old_job=None):
    """the journal lines of the document follow: their project dimension becomes the new job's"""
    try:
        from ZeoProjects.erp_links import dims_for
        new = dims_for(to_job.project_id)
        old = dims_for((old_job or entry.job).project_id)
        if not new or not old or entry.source_app not in ('accounting',):
            return
        EL = _M('ZeoLedger.EntryLine')
        ln = EL.objects.filter(pk=entry.source_line).first()
        if ln is not None:
            ln.dims = {**(ln.dims or {}), **new}
            ln.save(update_fields=['dims'])
    except Exception:   # noqa: BLE001
        log.exception('re-tag dimensions')


# ------------------------------------------------------------------ figures
def figures(job, on=None):
    """contract, billed, cost to date, committed, budget, forecast at completion, margins"""
    qs = job.entries.all()
    if on:
        qs = qs.filter(date__lte=on)
    agg = {x['kind']: dec(x['s']) for x in qs.values('kind').annotate(s=Sum('amount'))}
    cost = sum((agg.get(k, D0) for k in COST_KINDS_IN_COST), D0)
    committed = agg.get('commitment', D0)
    billed = agg.get('revenue', D0)
    rb = revised_budget(job)
    budget = sum(rb.values(), D0)
    sp = spent(job, on=on)   # v1.106.5 as at the date asked for
    eac = D0
    keys = set(rb) | set(sp)
    for k in keys:
        a, c = sp.get(k, (D0, D0))
        eac += max(rb.get(k, D0), a + c)
    fc = forecast_total(job, on=on)
    if fc is not None:
        eac = fc
    contract = r2(job.revised_base)   # v1.96.0 a foreign-currency contract at its contract rate
    margin = contract - eac
    return {'contract': r2(dec(job.contract_value) * job.rate), 'variations': r2(dec(job.variations) * job.rate), 'revised': contract, 'billed': r2(billed), 'cost': r2(cost),
            'committed': r2(committed), 'budget': r2(budget), 'eac': r2(eac), 'margin': r2(margin),
            'margin_pct': r2(margin * 100 / contract) if contract else D0, 'margin_to_date': r2(billed - cost),
            'budget_used_pct': r2((cost + committed) * 100 / budget) if budget else D0}


def forecast_total(job, on=None):
    """the saved forecast at completion (contract management) – None when there is none; v1.106.5 on: the last one approved as of that day"""
    try:
        from .models import Forecast
        qs = Forecast.objects.filter(job=job, status='approved')
        if on:
            qs = qs.filter(as_of__lte=on)
        f = qs.order_by('-as_of', '-id').first()
        return dec(f.eac) if f is not None else None
    except Exception:   # noqa: BLE001
        return None


def by_category(job):
    rb = revised_budget(job)
    sp = spent(job)
    cats = defaultdict(lambda: {'budget': D0, 'actual': D0, 'committed': D0})
    for (wp, c), v in rb.items():
        cats[c]['budget'] += v
    for (wp, c), (a, cm) in sp.items():
        cats[c]['actual'] += a
        cats[c]['committed'] += cm
    names = {c.pk: c for c in CostCategory.objects.filter(pk__in=[k for k in cats if k]).select_related('cost_type')}
    rows = []
    for cid, v in cats.items():
        c = names.get(cid)
        avail = v['budget'] - v['actual'] - v['committed']
        rows.append({'category': f'{c.code} {c.name}' if c else '(no category)', 'type': c.cost_type.name if c else '', 'budget': r2(v['budget']),
                     'actual': r2(v['actual']), 'committed': r2(v['committed']), 'available': r2(avail),
                     'used': r2((v['actual'] + v['committed']) * 100 / v['budget']) if v['budget'] else None,
                     '_order': (c.cost_type.sequence, c.code) if c else (999, '')})
    rows.sort(key=lambda x: x['_order'])
    for r in rows:
        r.pop('_order')
    return rows


def by_package(job):
    rb = revised_budget(job)
    sp = spent(job)
    out = []
    for wp in job.packages.all():
        bud = sum((v for k, v in rb.items() if k[0] == wp.pk), D0)
        act = sum((v[0] for k, v in sp.items() if k[0] == wp.pk), D0)
        com = sum((v[1] for k, v in sp.items() if k[0] == wp.pk), D0)
        out.append({'package': f'{wp.code} {wp.name}', 'budget': r2(bud), 'actual': r2(act), 'committed': r2(com), 'available': r2(bud - act - com),
                    'progress': r2(wp.progress)})
    bud = sum((v for k, v in rb.items() if k[0] is None), D0)
    act = sum((v[0] for k, v in sp.items() if k[0] is None), D0)
    com = sum((v[1] for k, v in sp.items() if k[0] is None), D0)
    if bud or act or com:
        out.append({'package': '(no work package)', 'budget': r2(bud), 'actual': r2(act), 'committed': r2(com), 'available': r2(bud - act - com), 'progress': None})
    return out


def by_month(job):
    out = defaultdict(lambda: D0)
    for e in job.entries.filter(kind__in=COST_KINDS_IN_COST).values('date', 'amount'):
        out[e['date'].strftime('%Y-%m')] += dec(e['amount'])
    return [{'month': k, 'cost': r2(v)} for k, v in sorted(out.items())]


def gl_check(job):
    """the job ledger against the general ledger by the project dimension (cost accounts)"""
    EL = _M('ZeoLedger.EntryLine')
    try:
        from ZeoProjects.erp_links import dims_for
        dm = dims_for(job.project_id)
    except Exception:   # noqa: BLE001
        dm = {}
    # v1.101.2 a subcontractor's certificate (and its back-charges) is billed in Accounting with the project dimension: it is compared too
    # (it was left out of the job side only, so every job with a billed subcontract showed a difference)
    actual = r2(job.entries.filter(kind__in=('actual',)).exclude(source_app='projects', source_model='timesheet')
                .exclude(Q(source_app='jobcosting') & ~Q(source_model__in=('subcert', 'backcharge') + (('deployment',) if getattr(settings(), 'deployment_journal', False) else ()))).aggregate(s=Sum('amount'))['s'])
    if EL is None or not dm:
        return {'dimension': False, 'job': actual, 'gl': None, 'difference': None,
                'note': 'Set up an Accounting dimension whose values are the projects to compare the job with the general ledger.'}
    (code, val), = list(dm.items())[:1]
    s = EL.objects.filter(posted=True, dims__contains={code: val}, account__type='expense').aggregate(d=Sum('debit'), c=Sum('credit'))
    gl = r2(dec(s['d']) - dec(s['c']))
    return {'dimension': True, 'job': actual, 'gl': gl, 'difference': r2(actual - gl),
            'note': 'Timesheet cost is not booked by the timesheet (payroll books it); stock issued is booked by the stock journal.'}


# ------------------------------------------------------------------ close
def open_items(job):
    out = []
    T = _M('ProjectManagement.Task')
    if T is not None:
        n = T.objects.filter(project_id=job.project_id, is_active=True).exclude(status='completed').count()
        if n:
            out.append(f'{n} open task(s)')
    TK = _M('ZeoProjects.Ticket')
    if TK is not None:
        try:
            n = TK.objects.filter(project_id=job.project_id).exclude(stage__in=('closed', 'resolved', 'cancelled')).count()   # v1.96.0 the field is stage
            if n:
                out.append(f'{n} open ticket(s)')
        except Exception:   # noqa: BLE001
            pass
    if features_on('hse_links') and job.hse_site_id:
        A, I = _M('ZeoHSE.Action'), _M('ZeoHSE.Incident')
        try:
            n = A.objects.filter(site_id=job.hse_site_id).exclude(status__in=('closed', 'cancelled')).count() if A else 0
            m = I.objects.filter(site_id=job.hse_site_id).exclude(status='closed').count() if I else 0
            if n:
                out.append(f'{n} open HSE action(s)')
            if m:
                out.append(f'{m} open HSE incident(s)')
        except Exception:   # noqa: BLE001
            pass
    # v1.106.5 purchase orders and subcontracts apart (the subcontract's commitment was called "purchase orders")
    com = job.entries.filter(kind='commitment')
    c = com.filter(source_app='purchase').aggregate(s=Sum('amount'))['s']
    if dec(c):
        out.append(f'{dec(c):,.2f} still committed on purchase orders')
    c = com.exclude(source_app='purchase').aggregate(s=Sum('amount'))['s']
    if dec(c):
        out.append(f'{dec(c):,.2f} still committed on subcontracts and other commitments')
    return out


@transaction.atomic
def close_job(job, user=None, override=''):
    must(job.status != 'closed', 'The job is closed already.')
    rebuild(job)
    items = open_items(job)
    if items and settings().close_needs_clear:
        must(override, 'Open: ' + '; '.join(items) + '. Close them first, or a job manager closes the job with a reason.', 'reason')
    job.status, job.close_date = 'closed', today()
    job.save(update_fields=['status', 'close_date'])
    P = _M('ProjectManagement.Project')
    if P is not None:
        P.objects.filter(pk=job.project_id).update(status='completed')
    app().event('job', job.pk, 'Closed' + (f' with open items ({"; ".join(items)}): {override}' if items else ''), user)
    return job


def reopen_job(job, user=None):
    must(job.status == 'closed', 'Only a closed job is reopened.')
    job.status, job.close_date = 'active', None
    job.save(update_fields=['status', 'close_date'])
    app().event('job', job.pk, 'Reopened', user)
    return job


def daily():
    n = rebuild_all() if active() else 0
    out = {'jobs_rebuilt': n}
    for i, fn in enumerate(DAILY_EXTRA):
        try:
            r = fn()
            # v1.106.12 fix (QA 15): some daily steps give a number (charges posted, retentions released …); out.update(number)
            # failed after the work was done and wrote an error to the log every day
            if isinstance(r, dict):
                out.update(r)
            elif r:
                out[f'step_{i + 1}'] = r if isinstance(r, (int, float, str)) else len(r) if hasattr(r, '__len__') else str(r)
        except Exception:   # noqa: BLE001
            log.exception('job costing daily step %s', i + 1)
    return out


DAILY_EXTRA = []
