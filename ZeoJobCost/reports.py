"""v1.94.0 Job Costing reports in the report centre: job cost and profit, cost by type and category, budget against actual, work package
profitability, estimated against actual, cost detail, job against the general ledger. Later phases add theirs to EXTRA."""
from collections import defaultdict
from decimal import Decimal

EXTRA = []   # [fn(a, page) → {key: spec}] of later phases


def jc_reports(a, page):
    from . import services as S
    from .models import CostCategory, EstimateCost, JobCostEntry, JobProfile
    codes = [a.code(r) for r, _ in a.roles]
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def f(x):
        return float(x or 0)

    def jobs():
        return JobProfile.objects.exclude(status='closed').order_by('number')

    def profit(run):
        rows = []
        for j in JobProfile.objects.all().order_by('number'):
            x = S.figures(j, run.date_to)
            rows.append({'job': f'{j.number} {j.title}', 'customer': str(j.partner or ''), 'status': j.get_status_display(), 'contract': f(x['revised']),
                         'billed': f(x['billed']), 'cost': f(x['cost']), 'committed': f(x['committed']), 'budget': f(x['budget']), 'eac': f(x['eac']),
                         'margin': f(x['margin']), 'margin_pct': f(x['margin_pct']), '_url': f'{page}r/job/{j.pk}'})
        return ([('job', 'Job', 'text'), ('customer', 'Customer', 'text'), ('status', 'Status', 'text'), ('contract', 'Contract', 'number'),
                 ('billed', 'Billed', 'number'), ('cost', 'Cost to date', 'number'), ('committed', 'Committed', 'number'), ('budget', 'Budget', 'number'),
                 ('eac', 'Forecast at completion', 'number'), ('margin', 'Forecast margin', 'number'), ('margin_pct', 'Margin %', 'number')], rows,
                {'no_totals': ('margin_pct',), 'filters': ['status']})

    def by_category(run):
        rows = []
        for j in jobs():
            for r in S.by_category(j):
                rows.append({'job': j.number, **{k: (f(v) if isinstance(v, Decimal) else v) for k, v in r.items()}})
        return ([('job', 'Job', 'text'), ('type', 'Cost type', 'text'), ('category', 'Category', 'text'), ('budget', 'Budget', 'number'),
                 ('actual', 'Actual', 'number'), ('committed', 'Committed', 'number'), ('available', 'Available', 'number'), ('used', 'Used %', 'number')], rows,
                {'no_totals': ('used',), 'filters': ['job', 'type']})

    def budget(run):
        rows = []
        for j in jobs():
            rb = S.revised_budget(j)
            b = S.approved_budget(j)
            orig = defaultdict(Decimal)
            if b is not None:
                for ln in b.lines.all():
                    orig[(ln.package_id, ln.category_id)] += Decimal(ln.amount)
            sp = S.spent(j)
            cats = {c.pk: c for c in CostCategory.objects.all()}
            pk = {p.pk: p for p in j.packages.all()}
            for k in sorted(set(rb) | set(sp), key=lambda x: (str(pk.get(x[0], '')), str(cats.get(x[1], '')), str(x))):   # v1.106.17 a fixed order also for equal names
                a_, c_ = sp.get(k, (Decimal(0), Decimal(0)))
                rv = rb.get(k, Decimal(0))
                rows.append({'job': j.number, 'package': str(pk.get(k[0], '') or ''), 'category': str(cats.get(k[1], '') or ''), 'original': f(orig.get(k)),
                             'transfers': f(rv - orig.get(k, Decimal(0))), 'revised': f(rv), 'actual': f(a_), 'committed': f(c_), 'variance': f(rv - a_ - c_)})
        return ([('job', 'Job', 'text'), ('package', 'Work package', 'text'), ('category', 'Category', 'text'), ('original', 'Original budget', 'number'),
                 ('transfers', 'Transfers', 'number'), ('revised', 'Revised budget', 'number'), ('actual', 'Actual', 'number'), ('committed', 'Committed', 'number'),
                 ('variance', 'Variance (+ under budget)', 'number')], rows, {'filters': ['job']})

    def packages(run):
        rows = []
        for j in jobs():
            rev = Decimal(j.revised_value or 0)
            pk = list(j.packages.all())
            tb = sum((Decimal(r['budget']) for r in S.by_package(j)), Decimal(0)) or Decimal(1)
            for r in S.by_package(j):
                share = rev * Decimal(r['budget']) / tb if rev else Decimal(0)
                cost = Decimal(r['actual'])
                rows.append({'job': j.number, 'package': r['package'], 'revenue_share': f(S.r2(share)), 'budget': f(r['budget']), 'cost': f(cost),
                             'committed': f(r['committed']), 'margin': f(S.r2(share - cost - Decimal(r['committed']))),
                             'progress': f(r['progress']) if r['progress'] is not None else None})
        return ([('job', 'Job', 'text'), ('package', 'Work package', 'text'), ('revenue_share', 'Revenue share (by budget)', 'number'), ('budget', 'Budget', 'number'),
                 ('cost', 'Cost', 'number'), ('committed', 'Committed', 'number'), ('margin', 'Margin after commitments', 'number'), ('progress', '% complete', 'number')],
                rows, {'no_totals': ('progress',), 'filters': ['job']})

    def est_actual(run):
        rows = []
        for j in jobs().exclude(estimate=None):
            est = defaultdict(Decimal)
            for c in EstimateCost.objects.filter(line__estimate_id=j.estimate_id).exclude(line__line_kind__in=('provisional', 'optional')).select_related('line', 'category'):
                est[c.category] += Decimal(c.line.qty) * Decimal(c.amount)
            act = defaultdict(Decimal)
            for e in j.entries.filter(kind__in=S.COST_KINDS_IN_COST).select_related('category'):
                act[e.category] += Decimal(e.amount)
            for c in set(est) | set(act):
                e_, a_ = est.get(c, Decimal(0)), act.get(c, Decimal(0))
                rows.append({'job': j.number, 'category': str(c or '(none)'), 'estimated': f(S.r2(e_)), 'actual': f(S.r2(a_)), 'difference': f(S.r2(e_ - a_)),
                             'pct': f(S.r2(a_ * 100 / e_)) if e_ else None})
        return ([('job', 'Job', 'text'), ('category', 'Category', 'text'), ('estimated', 'Estimated', 'number'), ('actual', 'Actual', 'number'),
                 ('difference', 'Difference (+ under)', 'number'), ('pct', 'Actual / estimate %', 'number')], rows, {'no_totals': ('pct',), 'filters': ['job']})

    def detail(run):
        rows = [{'date': e.date, 'job': e.job.number, 'kind': e.get_kind_display(), 'category': str(e.category or ''), 'package': str(e.package or ''),
                 'document': e.document, 'partner': e.partner, 'description': e.description, 'qty': f(e.qty), 'amount': f(e.amount), 'from': e.source_app,
                 '_url': f'{page}r/entry/{e.pk}'}
                for e in JobCostEntry.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('job', 'category', 'package').order_by('job__number', 'date')]
        return ([('date', 'Date', 'date'), ('job', 'Job', 'text'), ('kind', 'Kind', 'text'), ('category', 'Category', 'text'), ('package', 'Package', 'text'),
                 ('document', 'Document', 'text'), ('partner', 'Supplier / employee', 'text'), ('description', 'Description', 'text'), ('qty', 'Qty', 'number'),
                 ('amount', 'Amount', 'number'), ('from', 'From', 'text')], rows, {'no_totals': ('qty',), 'filters': ['job', 'kind', 'category']})

    def glcheck(run):
        rows = []
        for j in jobs():
            g = S.gl_check(j)
            rows.append({'job': f'{j.number} {j.title}', 'job_ledger': f(g['job']), 'gl': f(g['gl']) if g['gl'] is not None else None,
                         'difference': f(g['difference']) if g['difference'] is not None else None, 'note': '' if g['dimension'] else g['note']})
        return ([('job', 'Job', 'text'), ('job_ledger', 'Job ledger (actual)', 'number'), ('gl', 'General ledger', 'number'), ('difference', 'Difference', 'number'),
                 ('note', 'Note', 'text')], rows)

    out = {'jc-profit': ('Job cost and profit', 'Job Costing', 'Contract, billing, cost to date, committed, budget and the forecast at completion of each job.',
                         profit, 'month', codes),
           'jc-by-category': ('Cost by type and category', 'Job Costing', 'Budget, actual, committed and available per cost category of each job.', by_category, None, codes),
           'jc-budget': ('Budget against actual', 'Job Costing', 'Original budget, transfers, revised budget, actual, committed and the variance.', budget, None, codes),
           'jc-packages': ('Work package profitability', 'Job Costing', 'Revenue share, cost and margin of each work package.', packages, None, codes),
           'jc-est-actual': ('Estimated against actual', 'Job Costing', "The estimate's cost per category against the actual cost of the job.", est_actual, None, codes),
           'jc-detail': ('Job cost detail', 'Job Costing', 'Every line of the job cost ledger with its document.', detail, 'month', codes),
           'jc-glcheck': ('Job against the general ledger', 'Job Costing', 'The job cost ledger compared with the general ledger by the project dimension.',
                          glcheck, None, acc)}
    for fn in EXTRA:
        try:
            out.update(fn(a, page) or {})
        except Exception:   # noqa: BLE001
            pass
    return out
