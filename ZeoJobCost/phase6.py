"""ZEO Job Costing v1.99.0 – completion: the full dashboard (all jobs and one job, also on the Projects page), statements, registers and the
other reports, multi-level approvals (estimates, revisions, site material requests) with escalation, the price history of items, monthly
budgets, several customers per job and the customer lock, jobs left out of reports, the retention release date, time-and-materials rates,
plan templates per industry pack, printed documents, the customer portal for snags and defects, the AMC after the defects period, the
purchase request budget check, hold points, payroll overtime multipliers, the man-days allocation in the ledger, and the manufacturing-to-
order completion (cost by price part, billing by % fabricated / % installed, an Installation category)."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from zeo.appkit.engine import Act, AppError, Reg, add_months, today
from zeo.appkit.engine import ids_link   # v1.106.16 (QA 12) cards open exactly what they count

from . import phase2 as P2
from . import phase3 as P3
from . import phase4 as P4
from . import reports as RP
from . import services as S
from .app import ACC, ALL, EST, JOB_EXTRA, MGR, SITE, R, app, money, run, tbl
from .models import (Approval, ApprovalLevel, BudgetMonth, CostCategory, Estimate, EstimateCost, EstimateLine, JobCostEntry, JobCostSettings, JobCustomer,
                     JobProductionLink, JobProfile, MaterialRequest, PlanTemplate, ProgressClaim, RetentionEntry, SiteTicket, WorkPackage)

D0 = Decimal(0)
dec, r2, must, JobError = S.dec, S.r2, S.must, S.JobError
on = S.features_on
M = S._M


def f_(x):
    return float(x or 0)


# ====================================================================== the documents of a job
def jobs_for(request=None, include_excluded=False, status=None, partner=None, job=None):
    qs = JobProfile.objects.all()
    if job:
        return qs.filter(pk=job)
    if not include_excluded:
        qs = qs.filter(excluded=False)
    if status == 'open' or status is None:
        qs = qs.exclude(status='closed')
    elif status and status != 'all':
        qs = qs.filter(status=status)
    if partner:
        qs = qs.filter(Q(partner_id=partner) | Q(customers__partner_id=partner)).distinct()
    return qs


def job_docs(job):
    """ids and querysets of everything made for the job in the other apps.
    v1.106.13 (QA 12, B12-05): in a job-wise report filtered by branches the user picked, the job decides the branch – its orders, bills,
    production and stock documents follow it whatever branch they carry. Before, a job without a branch whose purchase orders were in Dubai
    was in no branch at all (Purchase register 1,230,000.00 for the company, 0.00 under every branch and "No branch"). A user limited to
    some branches keeps the scope of each document."""
    from zeo.appkit import engine as _E
    if _E.SCOPE_STRICT.get():
        return _E.unscoped(_job_docs)(job)
    return _job_docs(job)


def _job_docs(job):
    pid = job.project_id
    out = {'quotations': [], 'orders': [], 'pos': [], 'bills': [], 'sinv': [], 'mos': [], 'stock': [], 'expenses': [], 'tasks': 0, 'requests': [],
           'journals': 0, 'cust_docs': set(), 'supp_docs': set()}
    SO, SI = M('ZeoSales.Order'), M('ZeoSales.Invoice')
    if SO is not None:
        so = list(SO.objects.filter(project_id=pid))
        out['quotations'] = [o for o in so if o.status in ('quote', 'sent', 'approval')]
        out['orders'] = [o for o in so if o.status not in ('quote', 'sent', 'approval', 'cancelled', 'lost')]
        if SI is not None:
            out['sinv'] = list(SI.objects.filter(order__project_id=pid))
            out['cust_docs'] |= {x.doc_id for x in out['sinv'] if x.doc_id}
    PO, OL, PB = M('ZeoPurchase.Order'), M('ZeoPurchase.OrderLine'), M('ZeoPurchase.Bill')
    if PO is not None:
        ids = set(PO.objects.filter(project_id=pid).values_list('pk', flat=True)) | set(OL.objects.filter(project_id=pid).values_list('order_id', flat=True))
        out['pos'] = list(PO.objects.filter(pk__in=ids))
        out['bills'] = list(PB.objects.filter(order_id__in=ids))
        out['supp_docs'] |= {b.doc_id for b in out['bills'] if b.doc_id}
    MO = M('ZeoMfg.ProductionOrder')
    if MO is not None:
        out['mos'] = list(MO.objects.filter(project_id=pid))
    SD = M('ZeoInventory.StockDoc')
    if SD is not None:
        out['stock'] = list(SD.objects.filter(project_id=pid, status='posted'))
    PE = M('ZeoProjects.ProjectExpense')
    if PE is not None:
        out['expenses'] = list(PE.objects.filter(project_id=pid))
    T = M('ProjectManagement.Task')
    if T is not None:
        out['tasks'] = T.objects.filter(project_id=pid, is_active=True).count()
    PR = M('ZeoPurchase.Request')
    if PR is not None:
        out['requests'] = list(PR.objects.filter(pk__in=MaterialRequest.objects.filter(job=job).exclude(purchase_request_id=None).values('purchase_request_id')))
    out['journals'] = job.entries.filter(source_app='accounting').values('source_id').distinct().count()
    # Job Costing's own documents in Accounting
    out['cust_docs'] |= set(job.claims.exclude(doc_id=None).values_list('doc_id', flat=True))
    out['cust_docs'] |= set(job.advances.exclude(doc_id=None).values_list('doc_id', flat=True))
    out['cust_docs'] |= set(job.retentions.filter(side='customer').exclude(doc_id=None).values_list('doc_id', flat=True))
    try:
        out['cust_docs'] |= set(M('ZeoJobCost.RetainerPeriod').objects.filter(retainer__job=job).exclude(doc_id=None).values_list('doc_id', flat=True))
        out['cust_docs'] |= set(job.pass_throughs.exclude(doc_id=None).values_list('doc_id', flat=True))
    except Exception:   # noqa: BLE001
        pass
    for sc in job.subcontracts.all():
        out['supp_docs'] |= set(sc.certificates.exclude(doc_id=None).values_list('doc_id', flat=True))
    out['supp_docs'] |= set(job.retentions.filter(side='subcontractor').exclude(doc_id=None).values_list('doc_id', flat=True))
    return out


def ledger_docs(ids):
    DOC = M('ZeoLedger.Document')
    if DOC is None or not ids:
        return []
    return list(DOC.objects.filter(pk__in=ids).exclude(status='cancelled').select_related('partner'))


def sign(d):
    return Decimal(-1) if d.kind in ('credit', 'debit') else Decimal(1)


def balances(job, docs=None):
    docs = docs or job_docs(job)
    cust = ledger_docs(docs['cust_docs'])
    supp = ledger_docs(docs['supp_docs'])
    inv = sum((dec(d.total) for d in cust if d.kind == 'invoice'), D0)
    cr = sum((dec(d.total) for d in cust if d.kind == 'credit'), D0)
    cbal = sum((sign(d) * dec(d.balance) for d in cust), D0)
    billed = sum((dec(d.total) for d in supp if d.kind == 'bill'), D0)
    dn = sum((dec(d.total) for d in supp if d.kind == 'debit'), D0)
    sbal = sum((sign(d) * dec(d.balance) for d in supp), D0)
    held, rel, left = P2.retention_balance(job)
    sub_ret = P2._sub_retention(job)
    return {'invoiced': r2(inv), 'credit_notes': r2(cr), 'received': r2(inv - cr - cbal), 'customer_balance': r2(cbal), 'retention_held': r2(held),
            'retention_released': r2(rel), 'retention_outstanding': r2(left), 'outstanding_incl_retention': r2(cbal + left), 'supplier_billed': r2(billed),
            'supplier_refunds': r2(dn), 'supplier_paid': r2(billed - dn - sbal), 'supplier_balance': r2(sbal), 'sub_retention': r2(sub_ret),
            'cust': cust, 'supp': supp}


def cost_by_type(job, on_=None):
    qs = job.entries.filter(kind__in=S.COST_KINDS_IN_COST)
    if on_:
        qs = qs.filter(date__lte=on_)
    out = defaultdict(lambda: D0)
    for x in qs.values('category__cost_type__name').annotate(s=Sum('amount')):
        out[x['category__cost_type__name'] or 'Other'] += dec(x['s'])
    return dict(out)


REV_TYPES = {'claim': 'Progress claims', 'invoice': 'Sales invoices', 'retainer': 'Retainers', 'passthrough': 'Recharges', 'landlord': 'Landlord recharges'}


def revenue_by_type(job):
    out = defaultdict(lambda: D0)
    for x in job.entries.filter(kind='revenue').values('source_model').annotate(s=Sum('amount')):
        out[REV_TYPES.get(x['source_model'], (x['source_model'] or 'Other').replace('_', ' ').capitalize())] += dec(x['s'])
    return dict(out)


def to_bill_now(job):
    claims = job.claims.filter(status__in=('submitted', 'certified'))
    t = dec(claims.aggregate(s=Sum('this_claim'))['s'])
    try:
        t += dec(job.pass_throughs.filter(status='to_bill').aggregate(s=Sum('price'))['s'])
    except Exception:   # noqa: BLE001
        pass
    return r2(t)


def attachments(job):
    from .models import JobFile
    return JobFile.objects.filter(model='job', object_id=job.pk).count()


def job_summary(job, docs=None):
    docs = docs or job_docs(job)
    f = S.figures(job)
    b = balances(job, docs)
    revenue = dec(f['billed'])
    cost = dec(f['cost'])
    gp = revenue - cost
    open_po = sum((max(D0, dec(o.total) - dec(o.billed)) for o in docs['pos'] if o.status not in ('draft', 'cancelled', 'closed')), D0)
    inv_used = dec(job.entries.filter(source_app='inventory', kind='actual').aggregate(s=Sum('amount'))['s'])
    return {'contract': f['revised'], 'invoiced': revenue, 'invoiced_pct': r2(revenue * 100 / f['revised']) if f['revised'] else D0, 'cost': cost,
            'gross_profit': r2(gp), 'margin_pct': r2(gp * 100 / revenue) if revenue else D0, 'forecast_margin': f['margin'], 'forecast_margin_pct': f['margin_pct'],
            'committed': f['committed'], 'budget': f['budget'], 'eac': f['eac'], 'still_to_invoice': r2(max(D0, dec(f['revised']) - revenue)),
            'to_bill_now': to_bill_now(job), 'open_po': r2(open_po), 'open_mos': sum(1 for x in docs['mos'] if x.status not in ('done', 'closed', 'cancelled')),
            'open_quotations': len(docs['quotations']), 'open_quotation_value': r2(sum((dec(x.net) for x in docs['quotations']), D0)),
            'inventory_used': r2(inv_used), 'attachments': attachments(job),
            # v1.106.5 the documents' totals (with VAT, advances …) no longer replace 'invoiced' (the job revenue): the margin was divided by them
            **{('invoiced_docs' if k == 'invoiced' else k): v for k, v in b.items() if k not in ('cust', 'supp')}}


def job_dashboard(job):
    """the dashboard of one job: KPIs, document counts, cost by type and category, revenue by type, customer and supplier balances"""
    docs = job_docs(job)
    s = job_summary(job, docs)
    cards = [('Contract value', s['contract']), ('Invoiced (net)', s['invoiced'], f"{s['invoiced_pct']} % of the contract"), ('Total cost', s['cost']),
             ('Gross profit', s['gross_profit'], f"{s['margin_pct']} % margin"), ('Customer balance', s['customer_balance']),
             ('Retention outstanding', s['retention_outstanding']), ('Outstanding incl. retention', s['outstanding_incl_retention']),
             ('Supplier balance', s['supplier_balance']), ('Still to invoice', s['still_to_invoice']), ('To bill now', s['to_bill_now']),
             ('Open POs (not billed)', s['open_po']), ('Open production orders', s['open_mos']), ('Open quotations', s['open_quotations']),
             ('Committed', s['committed']), ('Forecast margin', s['forecast_margin'], f"{s['forecast_margin_pct']} %"), ('Attachments', s['attachments'])]
    counts = [('Quotations', len(docs['quotations'])), ('Sales orders', len(docs['orders'])), ('Production orders', len(docs['mos'])),
              ('Purchase orders', len(docs['pos'])), ('Supplier bills', len(docs['bills'])), ('Customer invoices', len([d for d in ledger_docs(docs['cust_docs']) if d.kind == 'invoice'])),
              ('Stock documents', len(docs['stock'])), ('Expenses', len(docs['expenses'])), ('Journals', docs['journals']), ('Tasks', docs['tasks']),
              ('Purchase requests', len(docs['requests'])), ('Progress claims', job.claims.count())]
    ct = cost_by_type(job)
    cats = S.by_category(job)
    b = balances(job, docs)
    cust_rows = defaultdict(lambda: {'invoiced': D0, 'credit': D0, 'balance': D0})
    for d in b['cust']:
        r_ = cust_rows[str(d.partner)]
        if d.kind == 'invoice':
            r_['invoiced'] += dec(d.total)
        else:
            r_['credit'] += dec(d.total)
        r_['balance'] += sign(d) * dec(d.balance)
    supp_rows = defaultdict(lambda: {'billed': D0, 'refunds': D0, 'balance': D0})
    for d in b['supp']:
        r_ = supp_rows[str(d.partner)]
        if d.kind == 'bill':
            r_['billed'] += dec(d.total)
        else:
            r_['refunds'] += dec(d.total)
        r_['balance'] += sign(d) * dec(d.balance)
    tables = [
        tbl('Documents of the job', [(f'c{i}', lb, 'number') for i, (lb, _) in enumerate(counts)], [{f'c{i}': v for i, (_, v) in enumerate(counts)}]),
        tbl('Cost by cost type', [('type', 'Cost type', 'text'), ('amount', 'Cost', 'number'), ('share', '% of cost', 'number')],
            [{'type': k, 'amount': v, 'share': r2(v * 100 / s['cost']) if s['cost'] else D0} for k, v in sorted(ct.items())]),
        tbl('Cost by cost category', [('category', 'Category', 'text'), ('type', 'Cost type', 'text'), ('budget', 'Budget', 'number'), ('actual', 'Actual', 'number'),
                                      ('committed', 'Committed', 'number'), ('available', 'Remaining', 'number')], cats),
        tbl('Revenue by revenue type', [('type', 'Revenue type', 'text'), ('amount', 'Revenue', 'number')],
            [{'type': k, 'amount': v} for k, v in sorted(revenue_by_type(job).items())]),
        tbl('Customer outstanding incl. retention', [('customer', 'Customer', 'text'), ('invoiced', 'Invoiced', 'number'), ('credit', 'Credit notes', 'number'),
                                                     ('received', 'Received', 'number'), ('balance', 'Balance', 'number'), ('retention', 'Retention outstanding', 'number'),
                                                     ('total', 'Total outstanding', 'number')],
            [{'customer': k, 'invoiced': v['invoiced'], 'credit': v['credit'], 'received': v['invoiced'] - v['credit'] - v['balance'], 'balance': v['balance'],
              'retention': P2.retention_balance(job, partner_id=_pid(k))[2] if len(cust_rows) > 1 else b['retention_outstanding'],
              'total': v['balance'] + (P2.retention_balance(job, partner_id=_pid(k))[2] if len(cust_rows) > 1 else b['retention_outstanding'])} for k, v in cust_rows.items()]),
        tbl('Supplier balance (payable)', [('supplier', 'Supplier', 'text'), ('billed', 'Billed', 'number'), ('refunds', 'Refunds', 'number'),
                                           ('paid', 'Paid', 'number'), ('balance', 'Balance', 'number')],
            [{'supplier': k, 'billed': v['billed'], 'refunds': v['refunds'], 'paid': v['billed'] - v['refunds'] - v['balance'], 'balance': v['balance']}
             for k, v in supp_rows.items()]),
    ]
    return {'cards': [{'label': c[0], 'value': money(c[1]) if isinstance(c[1], Decimal) else c[1], 'hint': c[2] if len(c) > 2 else ''} for c in cards],
            'tables': tables, 'summary': s}


def _pid(partner_name):
    from ZeoMasters.models import Partner
    return Partner.objects.filter(name=partner_name).values_list('pk', flat=True).first()


def job_extra_p6(o, request):
    d = job_dashboard(o)
    out = {'tables': [tbl('Job dashboard', [('k', 'Figure', 'text'), ('v', 'Value', 'text'), ('h', '', 'text')],
                          [{'k': c['label'], 'v': str(c['value']), 'h': c.get('hint') or ''} for c in d['cards']])] + d['tables']}
    if o.retention_pct and o.end_date:
        out['tables'].append(tbl('Retention release', [('date', 'Retention released on', 'text'), ('left', 'Still held', 'number')],
                                 [{'date': release_date(o).strftime('%d/%m/%Y') if release_date(o) else '', 'left': P2.retention_balance(o)[2]}]))
    return out


JOB_EXTRA.append(job_extra_p6)


def release_date(job):
    return add_months(job.end_date, job.retention_months or 0) if job.end_date else None


# ====================================================================== the app dashboard
def dashboard(request):
    q = request.query_params if hasattr(request, 'query_params') else {}
    status = q.get('status') or 'open'
    partner = q.get('customer') or None
    job_id = q.get('job') or None
    incl = q.get('excluded') == '1'
    jobs = list(jobs_for(request, incl, status, partner, job_id).select_related('partner')[:300])
    from zeo.appkit.engine import dash_period, in_branches
    frm, to = dash_period(request)
    if not job_id:
        jobs = [j for j in jobs if in_branches(JobProfile.objects.filter(pk=j.pk), request).exists()]
    tot = defaultdict(lambda: D0)
    rows, risk = [], []
    ctype = defaultdict(lambda: D0)
    rtype = defaultdict(lambda: D0)
    counts = defaultdict(int)
    s = JobCostSettings.get()
    for j in jobs:
        docs = job_docs(j)
        sm = job_summary(j, docs)
        for k in ('contract', 'invoiced', 'cost', 'gross_profit', 'customer_balance', 'supplier_balance', 'retention_held', 'retention_outstanding',
                  'sub_retention', 'inventory_used', 'committed', 'still_to_invoice', 'to_bill_now', 'open_po', 'outstanding_incl_retention', 'eac'):
            tot[k] += dec(sm[k])
        for k, v in cost_by_type(j).items():
            ctype[k] += v
        for k, v in revenue_by_type(j).items():
            rtype[k] += v
        for k in ('quotations', 'orders', 'pos', 'bills', 'mos', 'expenses', 'requests', 'stock'):
            counts[k] += len(docs[k])
        counts['invoices'] += len([d for d in ledger_docs(docs['cust_docs']) if d.kind == 'invoice'])
        counts['journals'] += docs['journals']
        counts['tasks'] += docs['tasks']
        rows.append((j, sm))
        if sm['contract'] and (sm['forecast_margin_pct'] < dec(s.risk_margin_pct) or S.figures(j)['budget_used_pct'] > 90):
            risk.append((j, sm))
    prof = r2(tot['gross_profit'] * 100 / tot['invoiced']) if tot['invoiced'] else D0
    cards = [{'label': 'Jobs', 'value': len(jobs), 'link': ids_link('job', jobs)}, {'label': 'Contract value', 'value': money(tot['contract'])},
             {'label': 'Invoiced (net)', 'value': money(tot['invoiced']), 'hint': f"{r2(tot['invoiced'] * 100 / tot['contract']) if tot['contract'] else 0} % of the contracts"},
             {'label': 'Total cost', 'value': money(tot['cost'])}, {'label': 'Gross profit', 'value': money(tot['gross_profit']), 'hint': f'{prof} % margin',
                                                                    'tone': 'bad' if tot['gross_profit'] < 0 else 'ok'},
             {'label': 'Forecast cost at completion', 'value': money(tot['eac'])}, {'label': 'Committed', 'value': money(tot['committed'])},
             {'label': 'Still to invoice', 'value': money(tot['still_to_invoice'])}, {'label': 'To bill now', 'value': money(tot['to_bill_now']), 'link': 'r/claim?status=certified'},
             {'label': 'Jobs at risk', 'value': len(risk), 'tone': 'bad' if risk else 'ok'}]
    groups = [
        {'title': 'Documents', 'cards': [{'label': 'Quotations', 'value': counts['quotations']}, {'label': 'Sales orders', 'value': counts['orders']},
                                         {'label': 'Production orders', 'value': counts['mos']}, {'label': 'Purchase orders', 'value': counts['pos']},
                                         {'label': 'Supplier bills', 'value': counts['bills']}, {'label': 'Customer invoices', 'value': counts['invoices']},
                                         {'label': 'Stock documents', 'value': counts['stock']}, {'label': 'Expenses', 'value': counts['expenses']},
                                         {'label': 'Journal vouchers', 'value': counts['journals']}, {'label': 'Tasks', 'value': counts['tasks']},
                                         {'label': 'Purchase requests', 'value': counts['requests']},
                                         {'label': 'Material requests', 'value': MaterialRequest.objects.filter(job__in=jobs).count(), 'link': 'r/mreq'}]},
        {'title': 'Cost by cost type', 'cards': [{'label': k, 'value': money(v), 'link': 'r/entry'} for k, v in sorted(ctype.items())]
         + [{'label': 'Total cost', 'value': money(sum(ctype.values(), D0))}]},
        {'title': 'Balances, retention and KPIs', 'cards': [
            {'label': 'Inventory used', 'value': money(tot['inventory_used'])}, {'label': 'Customer balance', 'value': money(tot['customer_balance'])},
            {'label': 'Supplier balance', 'value': money(tot['supplier_balance'])}, {'label': 'Retention held', 'value': money(tot['retention_held'])},
            {'label': 'Retention outstanding', 'value': money(tot['retention_outstanding']), 'link': 'r/retention'},
            {'label': 'Outstanding incl. retention', 'value': money(tot['outstanding_incl_retention'])},
            {'label': 'Subcontractor retention', 'value': money(tot['sub_retention'])}, {'label': 'Profitability', 'value': f'{prof} %'},
            {'label': 'Open POs (not billed)', 'value': money(tot['open_po'])}]},
    ]
    tables = [
        tbl('All jobs – open a job for its own dashboard', [('job', 'Job', 'text'), ('customer', 'Customer', 'text'), ('status', 'Status', 'text'),
                                                             ('contract', 'Contract value', 'number'), ('invoiced', 'Invoiced', 'number'), ('cost', 'Cost', 'number'),
                                                             ('gp', 'Gross profit', 'number'), ('margin', 'Margin %', 'number'),
                                                             ('outstanding', 'Outstanding incl. retention', 'number')],
            [{'job': f'{j.number} {j.title}', 'customer': str(j.partner or ''), 'status': j.get_status_display(), 'contract': sm['contract'], 'invoiced': sm['invoiced'],
              'cost': sm['cost'], 'gp': sm['gross_profit'], 'margin': sm['margin_pct'], 'outstanding': sm['outstanding_incl_retention'], '_link': f'r/job/{j.pk}'}
             for j, sm in rows]),
    ]
    tables[0]['link_key'] = '_link'
    bars = [{'title': 'Gross profit by job', 'items': [{'label': j.number, 'value': float(sm['gross_profit'])} for j, sm in rows[:15]]},
            {'title': 'Cost by cost type', 'items': [{'label': k, 'value': float(v)} for k, v in sorted(ctype.items())]},
            {'title': 'Revenue by revenue type', 'items': [{'label': k, 'value': float(v)} for k, v in sorted(rtype.items())]},
            {'title': 'Cost by month (last 6 months)', 'items': monthly_cost(jobs)}]
    me = getattr(request, 'user', None)
    lists = [{'title': 'Jobs at risk', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.number} {j.title}', 'sub': f"forecast margin {sm['forecast_margin_pct']} %",
                                                              'badge': money(sm['forecast_margin'])} for j, sm in risk[:10]]},
             {'title': 'Waiting for my approval', 'kind': 'approval', 'rows': [{'id': a.pk, 'title': a.label, 'sub': a.name, 'badge': money(a.amount)}
                                                                              for a in my_approvals(me)[:10]]},
             {'title': 'Claims to invoice', 'kind': 'claim', 'rows': [{'id': c.pk, 'title': f'{c.number} {c.job.number}', 'badge': money(c.this_claim)}
                                                                     for c in ProgressClaim.objects.filter(status__in=('submitted', 'certified'), job__in=jobs).select_related('job')[:10]]},
             {'title': 'Late site tickets', 'kind': 'siteticket', 'rows': [{'id': t.pk, 'title': t.subject, 'sub': f'{t.job.number} · due {t.reply_due:%d/%m/%Y}'}
                                                                          for t in SiteTicket.objects.filter(status='open', reply_due__lt=today(), job__in=jobs).select_related('job')[:10]]},
             {'title': 'Guarantees expiring', 'kind': 'guarantee', 'rows': [{'id': g.pk, 'title': f'{g.number} {g.job.number}', 'sub': f'expires {g.expiry:%d/%m/%Y}',
                                                                            'badge': money(g.amount)}
                                                                           for g in M('ZeoJobCost.JobGuarantee').objects.filter(status__in=('open', 'extended'), job__in=jobs,
                                                                                                                                 expiry__lte=today() + timedelta(days=60)).select_related('job')[:10]]}]
    filters = [{'name': 'job', 'label': 'Job', 'value': job_id or '', 'options': [{'value': '', 'label': 'All jobs'}] +
                [{'value': str(j.pk), 'label': f'{j.number} {j.title}'[:60]} for j in JobProfile.objects.exclude(status='closed').order_by('-id')[:200]]},
               {'name': 'customer', 'label': 'Customer', 'value': partner or '', 'options': [{'value': '', 'label': 'All customers'}] +
                [{'value': str(p['partner_id']), 'label': p['partner__name']} for p in JobProfile.objects.exclude(partner=None).values('partner_id', 'partner__name').distinct()]},
               {'name': 'status', 'label': 'Job status', 'value': status, 'options': [{'value': 'open', 'label': 'Open'}, {'value': 'active', 'label': 'Active'},
                                                                                       {'value': 'completed', 'label': 'Completed'}, {'value': 'closed', 'label': 'Closed'},
                                                                                       {'value': 'all', 'label': 'All'}]},
               {'name': 'excluded', 'label': 'Excluded jobs', 'value': '1' if incl else '', 'options': [{'value': '', 'label': 'Left out'}, {'value': '1', 'label': 'Included'}]}]
    return {'filters': filters, 'cards': cards, 'groups': groups, 'tables': tables, 'bars': bars, 'lists': lists}


def monthly_cost(jobs):
    t = today().replace(day=1)
    out = []
    for i in range(5, -1, -1):
        a = add_months(t, -i)
        b = add_months(a, 1) - timedelta(days=1)
        v = JobCostEntry.objects.filter(job__in=jobs, kind__in=S.COST_KINDS_IN_COST, date__gte=a, date__lte=b).aggregate(s=Sum('amount'))['s']
        out.append({'label': a.strftime('%m/%Y'), 'value': float(v or 0)})
    return out


app.dashboard = dashboard


# ====================================================================== multi-level approvals
def levels(doc, amount):
    return [lv for lv in ApprovalLevel.objects.filter(document=doc, is_active=True).order_by('sequence') if dec(amount) >= dec(lv.min_amount)]


def approvals_of(doc, obj_id):
    return Approval.objects.filter(document=doc, object_id=obj_id).exclude(state='cancelled').order_by('sequence', 'id')


def may_approve(a, user):
    if user is None or not user.is_authenticated:
        return False
    lv = a.level
    if lv is None:
        return False
    if lv.users.filter(pk=user.pk).exists():
        return True
    if lv.role:
        try:
            return app.any(_Req(user), lv.role)
        except Exception:   # noqa: BLE001
            return False
    return False


class _Req:
    def __init__(self, user):
        self.user = user


def my_approvals(user):
    if user is None or not getattr(user, 'is_authenticated', False):
        return []
    return [a for a in Approval.objects.filter(state='pending').select_related('level') if may_approve(a, user)]


@transaction.atomic
def start_approval(doc, obj, amount, label, user=None):
    """the approval of a document by its levels (by amount); True when approval is needed, False when no level applies"""
    lv = levels(doc, amount)
    approvals_of(doc, obj.pk).filter(state__in=('waiting', 'pending')).update(state='cancelled')
    if not lv:
        return False
    for i, x in enumerate(lv):
        Approval.objects.create(document=doc, object_id=obj.pk, label=label[:200], amount=r2(amount), level=x, sequence=x.sequence, name=x.name,
                                state='pending' if i == 0 else 'waiting', pending_since=timezone.now() if i == 0 else None)
    _notify(doc, obj.pk)
    return True


def _notify(doc, obj_id):
    a = approvals_of(doc, obj_id).filter(state='pending').select_related('level').first()
    if a is None or a.level is None:
        return
    try:
        for u in a.level.users.all():
            emp = app.emp_of_user(u) if hasattr(app, 'emp_of_user') else None
            if emp is not None:
                app.tell_emp(emp, f'To approve – {a.label}', f'{a.name}: {a.label} ({a.amount:,.2f})', 'approval', a.pk, a.label, app.page + f'r/approval/{a.pk}')
    except Exception:   # noqa: BLE001
        pass


@transaction.atomic
def decide(doc, obj_id, user, approve=True, comment=''):
    """the current level approves or rejects; returns 'approved' (last level done), 'pending' or 'rejected'"""
    a = approvals_of(doc, obj_id).filter(state='pending').select_related('level').first()
    must(a is not None, 'Nothing is waiting for approval.')
    must(may_approve(a, user), f'This waits for "{a.name}" – you are not one of its approvers.')
    a.state, a.done_by, a.done_at, a.comment = ('approved' if approve else 'rejected'), user, timezone.now(), comment[:255]
    a.save()
    if not approve:
        approvals_of(doc, obj_id).filter(state='waiting').update(state='cancelled')
        return 'rejected'
    nxt = approvals_of(doc, obj_id).filter(state='waiting').first()
    if nxt is None:
        return 'approved'
    nxt.state, nxt.pending_since = 'pending', timezone.now()
    nxt.save(update_fields=['state', 'pending_since'])
    _notify(doc, obj_id)
    return 'pending'


def escalate():
    """nightly: a level pending longer than its hours goes to the escalation users (once)"""
    n = 0
    for a in Approval.objects.filter(state='pending', escalated=False).select_related('level'):
        lv = a.level
        if lv is None or not lv.escalation_hours or a.pending_since is None:
            continue
        if timezone.now() - a.pending_since >= timedelta(hours=lv.escalation_hours):
            for u in lv.escalate_to.all():
                lv.users.add(u)   # the escalation users may approve from now on
            a.escalated = True
            a.save(update_fields=['escalated'])
            n += 1
    return n


S.DAILY_EXTRA.append(lambda: escalate())


def est_doc(o):
    return 'revision' if (o.revision or 0) > 0 else 'estimate'


def a_est_submit(o, request, f):
    S.recalc(o)
    o.refresh_from_db()
    need = run(lambda: start_approval(est_doc(o), o, o.price_total, f'{o.number} {o.title}', request.user))
    o.approval = 'pending' if need else 'approved'
    o.save(update_fields=['approval'])
    return {'message': 'Sent for approval.' if need else 'No approval level applies – approved.'}


def a_est_decide(approve):
    def fn(o, request, f):
        res = run(lambda: decide(est_doc(o), o.pk, request.user, approve, f.s('comment')))
        o.approval = {'approved': 'approved', 'rejected': 'rejected'}.get(res, 'pending')
        o.save(update_fields=['approval'])
        return {'message': {'approved': 'Approved.', 'rejected': 'Rejected.', 'pending': 'Approved at this level – sent to the next level.'}[res]}
    return fn


def est_needs_approval(o):
    return bool(levels(est_doc(o), o.price_total)) and o.approval != 'approved'


def _gate(act):
    run0 = act.run

    def gated(o, request, f):
        if est_needs_approval(o):
            raise AppError('The estimate needs its approval first (Send for approval).')
        return run0(o, request, f)
    act.run = gated


for _a in app.regs['estimate'].actions:
    if _a.name in ('quote', 'job'):
        _gate(_a)
app.regs['estimate'].actions += [
    Act('submit_approval', 'Send for approval', a_est_submit, lambda o, r: o.approval in ('', 'rejected') and o.status == 'draft' and app.any(r, *EST),
        style='primary', shown=lambda r: on('approvals')),
    Act('approve_level', 'Approve', a_est_decide(True), lambda o, r: o.approval == 'pending', style='primary', fields=(('comment', 'Comment', 'text', False),),
        shown=lambda r: on('approvals')),
    Act('reject_level', 'Reject', a_est_decide(False), lambda o, r: o.approval == 'pending', style='danger', fields=(('comment', 'Reason', 'text', True),),
        shown=lambda r: on('approvals')),
]
app.regs['estimate'].info = tuple(app.regs['estimate'].info) + ('approval',)

# site material requests: approval by levels when there are levels
_mr_approve = P2.a_mr_approve


def mr_amount(mr):
    t = D0
    for ln in mr.lines.select_related('product'):
        p = P3.last_purchase_price(ln.product_id) or dec(getattr(ln.product, 'cost_price', 0))
        t += dec(ln.qty) * dec(p)
    return r2(t)


def a_mr_approve_levels(o, request, f):
    amt = mr_amount(o)
    if on('approvals') and levels('mreq', amt):
        if not approvals_of('mreq', o.pk).exists():
            start_approval('mreq', o, amt, f'{o.number} {o.job.number}', request.user)
        res = run(lambda: decide('mreq', o.pk, request.user, True, f.s('comment')))
        if res != 'approved':
            return {'message': 'Approved at this level – sent to the next level.'}
    return _mr_approve(o, request, f)


for _a in app.regs['mreq'].actions:
    if _a.name == 'approve':
        _a.run = a_mr_approve_levels
        _a.allowed = lambda o, r: o.status == 'submitted' and (app.any(r, *MGR) or (on('approvals') and any(may_approve(a, r.user) for a in
                                                                                                         approvals_of('mreq', o.pk).filter(state='pending'))))


def a_appr_go(o, request, f):
    obj = Estimate if o.document in ('estimate', 'revision') else MaterialRequest
    return {'message': o.label, 'open': {'kind': 'estimate' if obj is Estimate else 'mreq', 'id': o.object_id}}


R(Reg('applevel', ApprovalLevel, 'Approval level', 'Approval levels', 'Setup', cols=('document', 'sequence', 'name', 'role', 'min_amount', 'escalation_hours', 'is_active'),
      form=('document', 'sequence', 'name', 'users', 'role', 'min_amount', 'escalation_hours', 'escalate_to', 'is_active'), manage=MGR, view=MGR, create=MGR,
      search=('name',), filters=('document', 'is_active'), title='name', deletable=True, files=False,
      help='Multi-level approval of estimates, estimate revisions and site material requests: each level by users or a role, from an amount, escalated '
           'to other users after a number of hours without an answer.'))
R(Reg('approval', Approval, 'Approval', 'Approvals', 'Approvals', cols=('label', 'document', 'sequence', 'name', 'amount', 'state', 'pending_since', 'done_by', 'done_at',
                                                                         'escalated'),
      form=(), manage=MGR, view=ALL, create='none', search=('label', 'name'), filters=('state', 'document'), title='label', subtitle='name', files=False,
      actions=[Act('open', 'Open the document', a_appr_go, lambda o, r: True)],
      help='Every approval step of estimates, revisions and site material requests; "Pending" are waiting for their approvers.'))


# ====================================================================== price history
def price_history(product_id, limit=10):
    rows = []
    OL, SL = M('ZeoPurchase.OrderLine'), M('ZeoSales.OrderLine')
    if OL is not None and product_id:
        for ln in OL.objects.filter(product_id=product_id).exclude(order__status__in=('draft', 'cancelled')).select_related('order', 'order__supplier').order_by('-order__date', '-pk')[:limit]:
            rows.append({'kind': 'Purchase', 'date': ln.order.date, 'document': ln.order.number, 'partner': str(ln.order.supplier), 'qty': ln.qty, 'price': ln.price,
                         'job': str(ln.order.project or '') if getattr(ln.order, 'project_id', None) else ''})
    if SL is not None and product_id:
        for ln in SL.objects.filter(product_id=product_id).exclude(order__status__in=('cancelled',)).select_related('order', 'order__partner').order_by('-order__date', '-pk')[:limit]:
            rows.append({'kind': 'Sale', 'date': ln.order.date, 'document': ln.order.number or ln.order.quote_number, 'partner': str(ln.order.partner), 'qty': ln.qty,
                         'price': ln.price, 'job': str(ln.order.project or '') if getattr(ln.order, 'project_id', None) else ''})
    return sorted(rows, key=lambda x: x['date'], reverse=True)


def estline_extra(o, request):
    if not on('price_history') or not o.product_id:
        return {}
    h = price_history(o.product_id)
    lp = next((x['price'] for x in h if x['kind'] == 'Purchase'), None)
    ls = next((x['price'] for x in h if x['kind'] == 'Sale'), None)
    return {'tables': [tbl('Price history', [('kind', 'Kind', 'text'), ('date', 'Date', 'text'), ('document', 'Document', 'text'), ('partner', 'Supplier / customer', 'text'),
                                             ('qty', 'Quantity', 'number'), ('price', 'Unit price', 'number')],
                           [{**x, 'date': x['date'].strftime('%d/%m/%Y')} for x in h]),
                       tbl('Last prices', [('purchase', 'Last purchase cost', 'number'), ('sale', 'Last sale price', 'number')], [{'purchase': lp or 0, 'sale': ls or 0}])]}


_old_est_extra = app.regs['estline'].extra


def _estline_extra(o, request):
    out = (_old_est_extra(o, request) if _old_est_extra else None) or {}
    x = estline_extra(o, request)
    if x:
        out['tables'] = list(out.get('tables') or []) + x['tables']
    return out


app.regs['estline'].extra = _estline_extra


# ====================================================================== monthly budget
def monthly_from_budget(job):
    """the approved budget spread evenly over the months of the job (a start for monthly budgeting)"""
    must(job.start_date and job.end_date, 'Enter the start and planned completion of the job.')
    rb = S.revised_budget(job)
    a, b = job.start_date.replace(day=1), job.end_date.replace(day=1)
    months = []
    while a <= b:
        months.append(a)
        a = add_months(a, 1)
    job.budget_months.all().delete()
    n = 0
    for (wp, c), v in rb.items():
        if not c or not v:
            continue
        left = dec(v)
        for i, m in enumerate(months):
            amt = r2(dec(v) / len(months)) if i + 1 < len(months) else left
            left -= amt
            BudgetMonth.objects.create(job=job, month=m, category_id=c, package_id=wp, amount=amt)
            n += 1
    JobProfile.objects.filter(pk=job.pk).update(budget_mode='monthly')
    return n


def a_monthly(o, request, f):
    n = run(lambda: monthly_from_budget(o))
    return {'message': f'{n} monthly budget line(s) – edit them under Monthly budget.'}


def bm_saver(o, request, creating, old):
    o.month = o.month.replace(day=1)
    o.save()
    return o


R(Reg('budgetmonth', BudgetMonth, 'Monthly budget line', 'Monthly budget', 'Budgets', cols=('job', 'month', 'category', 'package', 'amount'),
      form=('job', 'month', 'category', 'package', 'amount'), manage=MGR, view=ALL, create=MGR, search=('job__number',), filters=('job', 'category'), title='month',
      subtitle='job', saver=bm_saver, deletable=True, files=False, help='The budget of a job month by month, by cost category and work package.'))


# ====================================================================== several customers, customer lock, T&M
def invoiced_docs_exist(job):
    return job.claims.filter(status='invoiced').exists() or job.advances.exclude(doc_id=None).exists() or bool(job_docs(job)['sinv'])


_old_job_check = app.regs['job'].check


def job_check6(o, request, old):
    if _old_job_check:
        _old_job_check(o, request, old)
    if o.pk and JobCostSettings.get().lock_customer:
        prev = JobProfile.objects.filter(pk=o.pk).values_list('partner_id', flat=True).first()
        if prev and prev != o.partner_id and invoiced_docs_exist(o):
            raise AppError('The customer is locked – the job has invoices.', 'partner')


app.regs['job'].check = job_check6


def claim_check6(o, request, old):
    if o.partner_id and o.partner_id != o.job.partner_id:
        if JobCostSettings.get().customers_per_job != 'many':
            raise AppError('One customer per job (Setup) – the claim is for the job customer.', 'partner')
        if not o.job.customers.filter(partner_id=o.partner_id).exists():
            raise AppError('Add the customer to the job first (Customers of the job).', 'partner')


_old_claim_check = app.regs['claim'].check


def _claim_check(o, request, old):
    if _old_claim_check:
        _old_claim_check(o, request, old)
    claim_check6(o, request, old)


app.regs['claim'].check = _claim_check
app.regs['claim'].form = tuple(app.regs['claim'].form) + ('partner',)

R(Reg('jobcustomer', JobCustomer, 'Customer of the job', 'Customers of the job', 'Jobs', cols=('job', 'partner', 'share_pct', 'note'),
      form=('job', 'partner', 'share_pct', 'note'), manage=MGR, view=ALL, create=MGR, child_of='job', search=('partner__name',), filters=(), title='partner',
      deletable=True, files=False, help='Other customers billed on the job (Setup: several customers per job) – each with its own balance and retention.'))


def tm_value(job, upto):
    """T&M to date: labour hours × the T&M rate (else labour cost + its markup), all other cost + the materials markup; None when the job has
    no T&M rates (the claim's own markup on the cost applies)"""
    if not on('tm_rates') or not (job.tm_hourly_rate or job.tm_labour_markup_pct or job.tm_material_markup_pct):
        return None
    lab_kind = Q(category__cost_type__kind='labour')
    qs = job.entries.filter(kind__in=S.COST_KINDS_IN_COST, date__lte=upto)
    lab = qs.filter(lab_kind)
    other = dec(qs.exclude(lab_kind).aggregate(s=Sum('amount'))['s'])
    if job.tm_hourly_rate:
        hours = dec(lab.aggregate(s=Sum('qty'))['s'])
        labour = hours * dec(job.tm_hourly_rate)
    else:
        labour = dec(lab.aggregate(s=Sum('amount'))['s']) * (1 + dec(job.tm_labour_markup_pct) / 100)
    return labour + other * (1 + dec(job.tm_material_markup_pct) / 100)


P2.TM_FN[0] = tm_value
app.regs['job'].form = tuple(app.regs['job'].form) + ('excluded', 'retention_months', 'budget_mode', 'tm_hourly_rate', 'tm_labour_markup_pct', 'tm_material_markup_pct')
app.regs['job'].info = tuple(app.regs['job'].info) + ('amc_contract_id',)
for _a in app.regs['job'].actions:
    if _a.name == 'release':
        _a.fields = tuple(_a.fields) + (('customer', 'Customer (several customers: whose retention)', 'int', False),)


# ====================================================================== plan templates per pack
PLANS = [
    ('GC-BLD', 'Building – shell and core', 'general', [('Mobilisation and site set-up', 7, 'GEN', False, ''), ('Excavation and foundations', 21, 'CIV', False, ''),
                                                          ('Substructure inspection (consultant)', 1, 'CIV', True, ''), ('Superstructure', 60, 'CIV', False, 'Work at height'),
                                                          ('Blockwork and plaster', 30, 'FIN', False, ''), ('MEP first fix', 30, 'MEP', False, ''),
                                                          ('Finishes', 45, 'FIN', False, ''), ('Testing, snagging and handover', 14, 'GEN', True, '')]),
    ('FIT-OUT', 'Interior fit-out', 'fitout', [('Survey and measurements', 3, 'GEN', False, ''), ('Shop drawings and material submittals', 10, 'GEN', True, ''),
                                               ('Authority approval (civil defence / developer)', 14, 'GEN', True, ''), ('Partitions and ceilings', 20, 'FIN', False, 'Work at height'),
                                               ('MEP modifications', 15, 'MEP', False, 'Hot work'), ('Joinery and finishes', 20, 'FIN', False, ''),
                                               ('Snagging and handover', 7, 'GEN', True, '')]),
    ('FIRE-SAFETY', 'Fire and safety system', 'mep', [('Survey', 3, 'GEN', False, ''), ('Shop drawings', 7, 'MEP', False, ''),
                                                      ('Civil Defence approval of drawings', 14, 'GEN', True, ''), ('Installation', 30, 'MEP', False, 'Work at height'),
                                                      ('Testing and commissioning', 7, 'MEP', False, ''), ('Civil Defence inspection and completion certificate', 7, 'GEN', True, ''),
                                                      ('Handover and O&M manuals', 3, 'GEN', False, '')]),
    ('EPC-PLANT', 'EPC – plant / infrastructure', 'epc', [('Engineering and design', 30, 'GEN', True, ''), ('Procurement of long-lead items', 60, 'GEN', False, ''),
                                                           ('Civil works', 45, 'CIV', False, ''), ('Mechanical erection', 45, 'MEP', False, 'Hot work'),
                                                           ('Electrical and instrumentation', 30, 'MEP', False, ''), ('Pre-commissioning and commissioning', 21, 'MEP', True, ''),
                                                           ('Performance test and handover', 7, 'GEN', True, '')]),
    ('MTO-STEEL', 'Made to order – fabricate and install', 'mto', [('Shop drawings and approval', 7, 'GEN', True, ''), ('Material procurement', 14, 'GEN', False, ''),
                                                                    ('Fabrication', 21, 'STR', False, 'Hot work'), ('Painting / galvanising', 7, 'STR', False, ''),
                                                                    ('Delivery to site', 2, 'STR', False, ''), ('Installation', 14, 'STR', False, 'Work at height'),
                                                                    ('Inspection and handover', 3, 'GEN', True, '')]),
    ('DEV-TOWER', 'Developer – residential tower', 'developer', [('Design and authority approvals', 90, 'GEN', True, ''), ('Enabling works', 30, 'CIV', False, ''),
                                                                  ('Structure', 240, 'CIV', False, 'Work at height'), ('MEP and facade', 180, 'MEP', False, ''),
                                                                  ('Finishes', 150, 'FIN', False, ''), ('Completion certificate', 30, 'GEN', True, ''),
                                                                  ('Unit handover to buyers', 60, 'GEN', False, '')]),
    ('SMALL-WORK', 'Small works / maintenance job', 'smallworks', [('Site visit and quotation', 1, 'GEN', False, ''), ('Customer approval', 1, 'GEN', True, ''),
                                                                    ('Work', 3, 'GEN', False, ''), ('Customer sign-off', 1, 'GEN', True, '')]),
]


def seed_plans():
    for code, name, pack, steps in PLANS:
        PlanTemplate.objects.get_or_create(code=code, defaults={'name': name, 'pack': pack, 'steps': [
            {'name': n, 'days': d, 'package': p, 'hold_point': h, 'permit': pm} for n, d, p, h, pm in steps]})


@transaction.atomic
def tasks_from_plan(job, tpl, start=None, user=None):
    """the project tasks of the job from a plan template – one after the other, each on its work package's stage; hold points and permits
    as task quantities of the job"""
    T = M('ProjectManagement.Task')
    must(T is not None, 'Projects is not installed.')
    must(job.project_id, 'Link the job to a project first (the tasks are made in its project).')   # v1.101.2 it ended in "A required value is missing."
    from .models import TaskMeasure
    d0 = start or job.start_date or today()
    seq = (T.objects.filter(project_id=job.project_id).order_by('-sequence').values_list('sequence', flat=True).first() or 0)
    made = 0
    for st in tpl.steps or []:
        wp = WorkPackage.objects.filter(job=job, code=(st.get('package') or 'GEN').upper()).first() or WorkPackage.objects.filter(job=job).order_by('sequence').first()
        days = int(st.get('days') or 1)
        seq += 10
        stage_id = getattr(wp, 'stage_id', None)
        PS = M('ProjectManagement.ProjectStage')
        if stage_id and not PS.objects.filter(pk=stage_id, project_id=job.project_id).exists():
            stage_id = None   # v1.106.9 (sweep) the work package's stage was deleted or is of another project: a database error
        if not stage_id:   # v1.101.2 a task needs a stage: a work package with no project stage ended in "A required value is missing."
            ps = PS.objects.filter(project_id=job.project_id, is_end_stage=False).order_by('sequence', 'id').first() or PS.objects.create(project_id=job.project_id, title='Works', sequence=10)
            stage_id = ps.pk
        t = T.objects.create(title=str(st.get('name'))[:200], project_id=job.project_id, stage_id=stage_id, description=f'{tpl.code} – {job.number}',
                             start_date=d0, end_date=d0 + timedelta(days=days - 1), sequence=seq)
        if st.get('hold_point') or st.get('permit'):
            TaskMeasure.objects.create(job=job, task_id=t.pk, package=wp, planned_qty=1, unit='lot', weight=1, hold_point=bool(st.get('hold_point')),
                                       needs_permit=str(st.get('permit') or '')[:60])
        d0 = d0 + timedelta(days=days)
        made += 1
    app.event('job', job.pk, f'{made} task(s) from the plan {tpl.code}', user)
    return made


def a_plan_tasks(o, request, f):
    seed_plans()
    code = f.s('template')
    tpl = PlanTemplate.objects.filter(code__iexact=code, is_active=True).first() if code else None
    if tpl is None:
        s = JobCostSettings.get()
        tpl = PlanTemplate.objects.filter(pack=getattr(s, 'industry', '') or 'general', is_active=True).first() or PlanTemplate.objects.filter(is_active=True).first()
    if tpl is None:
        raise AppError('Choose the plan template.', 'template')
    n = run(lambda: tasks_from_plan(o, tpl, f.dt('start'), request.user))
    return {'message': f'{n} task(s) made from the plan "{tpl.name}".'}


R(Reg('plan', PlanTemplate, 'Plan template', 'Plan templates', 'Setup', cols=('code', 'name', 'pack', 'is_active'), form=('code', 'name', 'pack', 'steps', 'is_active'),
      manage=MGR, view=ALL, create=MGR, search=('code', 'name'), filters=('pack', 'is_active'), title='name', deletable=True, files=False,
      tables={'steps': [('name', 'Task', 'text'), ('days', 'Days', 'number'), ('package', 'Work package code', 'text'), ('hold_point', 'Hold point', 'bool'),
                        ('permit', 'Needs a permit', 'text')]},
      help='The plan of tasks for a kind of job, one per industry pack (fire & safety: survey → shop drawings → Civil Defence approval → installation → '
           'testing → handover). "Tasks from a plan template" on the job makes them.'))
app.regs['job'].actions.append(Act('plan_tasks', 'Tasks from a plan template', a_plan_tasks, lambda o, r: o.status != 'closed' and app.any(r, *MGR),
                                   fields=(('template', 'Template code (empty: the one of your industry)', 'text', False), ('start', 'Start (empty: the job start)', 'date', False)),
                                   shown=lambda r: on('plan_templates')))


# ====================================================================== the AMC after the defects period
@transaction.atomic
def make_amc(job, months=12, value=None, user=None):
    AMC, CU = M('ZeoProjects.AMCContract'), M('ZeoProjects.Customer')
    must(AMC is not None, 'Projects (AMC contracts) is not installed.')
    must(job.partner_id, 'The job has no customer.')
    must(not job.amc_contract_id, 'The job has its AMC already.')
    from ZeoProjects import services as ZP
    cu = CU.objects.filter(partner_id=job.partner_id).first()
    if cu is None:
        cu = CU.objects.create(code=ZP.next_number('customer')[:30], name=str(job.partner)[:200], partner_id=job.partner_id)
    start = release_date(job) or today()
    try:
        num = ZP.next_number('amc')
    except Exception:   # noqa: BLE001
        num = f'AMC-{job.number}'
    c = AMC.objects.create(number=num[:30], customer=cu, title=f'AMC – {job.title}'[:200], start_date=start, end_date=add_months(start, months) - timedelta(days=1),
                           value=dec(value or 0), status='draft')
    JobProfile.objects.filter(pk=job.pk).update(amc_contract_id=c.pk)
    app.event('job', job.pk, f'AMC {c.number} made (from {start:%d/%m/%Y}); later tickets are normal service tickets', user)
    return c


def a_amc(o, request, f):
    c = run(lambda: make_amc(o, f.i('months') or 12, f.n('value'), request.user))
    return {'message': f'AMC {c.number} made in Projects (draft) – from {c.start_date:%d/%m/%Y}.'}


app.regs['job'].actions.append(Act('amc', 'AMC after the defects period', a_amc, lambda o, r: o.status in ('completed', 'closed') and not o.amc_contract_id and app.any(r, *MGR),
                                   fields=(('months', 'Months (default 12)', 'int', False), ('value', 'Contract value', 'decimal', False)),
                                   shown=lambda r: on('site_tickets')))


# ====================================================================== purchase request budget check (hook for Purchase)
def request_check(request_obj):
    """a purchase request made from a site material request, against the job budget (Notify: warnings; Block: refused)"""
    s = JobCostSettings.get()
    if not s.request_budget_check or not on('budget_control') or s.budget_control == 'off':
        return []
    mr = MaterialRequest.objects.filter(purchase_request_id=request_obj.pk).select_related('job').first()
    if mr is None:
        return []
    need = defaultdict(lambda: D0)
    PR = M('ZeoMasters.Product')
    for ln in request_obj.lines or []:
        pid = ln.get('product')
        p = PR.objects.filter(pk=pid).first() if pid else None
        price = P3.last_purchase_price(pid) or dec(getattr(p, 'cost_price', 0))
        cat = S.category_for_item(pid)
        if cat is None:
            continue
        need[cat.pk] += dec(ln.get('qty')) * dec(price)
    out = []
    tol = dec(s.tolerance_pct)
    for cat_id, amt in need.items():
        bud, act, com, left = S.available(mr.job, mr.package_id, cat_id)
        if amt > left + r2(bud * tol / 100):
            out.append(f'{mr.job.number} {CostCategory.objects.get(pk=cat_id).code}: this request {r2(amt):,.2f} – left {left:,.2f}.')
    if out and s.budget_control == 'block':
        raise AppError('Over the job budget: ' + ' '.join(out))
    return out


app.hooks['request_check'] = request_check


# ====================================================================== payroll overtime multipliers
_mult0 = P4.mult_of


def mult_of(lr, ot_type):
    if lr is None and JobCostSettings.get().ot_from_payroll:
        OP = M('calendars.OvertimePolicy')
        if OP is not None:
            code = {'normal': 'NORMAL', 'night': 'NIGHT', 'weekend': 'WEEKEND', 'holiday': 'HOLIDAY'}.get(ot_type, 'NORMAL')
            p = OP.objects.filter(ot_type=code, is_active=True).order_by('id').first()
            if p is not None and p.rate_multiplier:
                return dec(p.rate_multiplier)
    return _mult0(lr, ot_type)


P4.mult_of = mult_of


# ====================================================================== man-days to the ledger (statistical account and allocation)
_spread0 = P4.spread


def spread(run_, user=None):
    n = _spread0(run_, user)
    try:
        post_mandays(run_)
    except Exception:   # noqa: BLE001 – the job shares stand without the ledger
        pass
    return n


def post_mandays(run_):
    """the man-days of the month per job as values of the statistical account (by the job's project dimension), so Accounting's allocation
    rules by statistical account spread the camp and transport accounts over the jobs in the ledger too"""
    code = JobCostSettings.get().mandays_account
    SA, SV = M('ZeoLedger.StatAccount'), M('ZeoLedger.StatValue')
    if SA is None or not code:
        return 0
    acc, _ = SA.objects.get_or_create(code=code, defaults={'name': 'Man-days on site', 'name_ar': 'أيام العمل في الموقع', 'unit': 'man-days'})
    from ZeoProjects.erp_links import dims_for
    a = run_.month.replace(day=1)
    end = add_months(a, 1) - timedelta(days=1)
    n = 0
    for ln in run_.lines.select_related('job'):
        dm = dims_for(ln.job.project_id)
        if not dm:
            continue
        SV.objects.filter(account=acc, date=end, dims=dm).delete()
        SV.objects.create(account=acc, date=end, value=ln.man_days, dims=dm, note=f'{run_.number} {ln.job.number}')
        n += 1
    return n


P4.spread = spread


# ====================================================================== manufacturing to order completion
def pct_fabricated(bl, c):
    """the % fabricated of a billing line made from a Make estimate line (its production orders: done ÷ planned)"""
    if bl.basis == 'installed':
        return dec(bl.package.progress) if bl.package_id else None
    if bl.basis != 'fabricated' or not bl.estimate_line_id:
        return None
    MO = M('ZeoMfg.ProductionOrder')
    links = JobProductionLink.objects.filter(estimate_line_id=bl.estimate_line_id)
    q = d_ = D0
    for lk in links:
        mo = MO.objects.filter(pk=lk.order_id).first()
        if mo is not None:
            q += dec(mo.qty)
            d_ += dec(mo.done_qty)
    return r2(d_ * 100 / q) if q else None


P2.LINE_PCT_FN[0] = pct_fabricated

_billing0 = P2.billing_from_estimate


def billing_from_estimate(job, user=None):
    """Manufacturing-to-order (Make lines): a billing line per price part – fabrication by % fabricated, installation by % installed"""
    n = _billing0(job, user)
    if not n or not on('billing_by_part'):
        return n
    from .models import BillingLine
    for bl in list(job.billing_lines.filter(variation=False)):
        ln = EstimateLine.objects.filter(pk=bl.estimate_line_id).select_related('estimate__layout').first()
        if ln is None or ln.supply_mode != 'make':
            continue
        lay = ln.layout or ln.estimate.layout
        parts = list((lay.parts if lay else None) or [])
        pr = S.part_rates(lay, ln) if lay else []
        if not parts or not pr or not any(pr):
            bl.basis = 'fabricated'
            bl.save(update_fields=['basis'])
            continue
        seq = bl.sequence
        for i, p in enumerate(parts):
            val = r2(dec(pr[i] if i < len(pr) else 0) * dec(ln.qty))
            if not val:
                continue
            lab = str(p.get('label', '')).lower()
            basis = 'installed' if ('install' in lab or 'erect' in lab) else 'fabricated'
            BillingLine.objects.create(job=job, sequence=seq, description=f'{bl.description} – {p.get("label")}'[:255], package=bl.package, estimate_line_id=ln.pk,
                                       qty=ln.qty, unit=ln.unit, rate=pr[i], value=val, basis=basis)
            seq += 1
        bl.delete()
    return job.billing_lines.count()


P2.billing_from_estimate = billing_from_estimate


_mfg0 = S._mfg_rows


def _mfg_rows(job):
    """Made-to-order production cost split by the price parts of its estimate line: the materials over the material cost lines of the line,
    fabrication (labour and overhead) over the other cost lines, each on its own cost category"""
    rows = _mfg0(job)
    if not on('billing_by_part'):
        return rows
    out = []
    for r_ in rows:
        lk = JobProductionLink.objects.filter(order_id=r_['source_id'], job=job).first() if r_.get('source_app') == 'manufacturing' and r_.get('source_line') in (1, 2) else None
        costs = list(EstimateCost.objects.filter(line_id=lk.estimate_line_id).select_related('category__cost_type')) if lk and lk.estimate_line_id else []
        is_mat = r_.get('source_line') == 1
        group = [c for c in costs if c.category_id and (c.category.cost_type.kind == 'material' if is_mat else c.category.cost_type.kind in ('labour', 'overhead', 'equipment'))]
        tot = sum((dec(c.amount) for c in group), D0)
        if len({c.category_id for c in group}) < 2 or not tot:
            out.append(r_)
            continue
        by_cat = defaultdict(lambda: D0)
        for c in group:
            by_cat[c.category_id] += dec(c.amount)
        left = dec(r_['amount'])
        cats = {c.category_id: c.category for c in group}
        items = list(by_cat.items())
        for i, (cid, v) in enumerate(items):
            amt = r2(dec(r_['amount']) * v / tot) if i + 1 < len(items) else left
            left -= amt
            out.append({**r_, 'category': cats[cid], 'source_line': r_['source_line'] * 100 + i + 1, 'amount': amt,
                        'description': f"{r_.get('description', '')} – {cats[cid].name}"[:255]})
    return out


S.SOURCES[S.SOURCES.index(_mfg0)] = _mfg_rows


def install_category():
    c = CostCategory.objects.filter(code='LAB-INS').first()
    if c is None:
        lab = S.default_category('labour')
        if lab is not None:
            c = CostCategory.objects.create(code='LAB-INS', name='Installation', name_ar='التركيب', cost_type=lab.cost_type)
    return c


_job_from_est0 = S.job_from_estimate


def job_from_estimate(est, user=None, *a, **kw):
    """Install / Service lines: their labour budget goes to the Installation category"""
    job = _job_from_est0(est, user, *a, **kw)
    if on('billing_by_part'):
        ins = install_category()
        b = job.budgets.order_by('-version').first()
        if ins is not None and b is not None and b.status == 'draft':
            for ln in EstimateLine.objects.filter(estimate=est, supply_mode='install'):
                wp = WorkPackage.objects.filter(job=job, code=(ln.package or 'GEN').upper()[:20]).first()
                for c in ln.costs.filter(category__cost_type__kind='labour'):
                    amt = r2(dec(c.qty) * dec(c.unit_cost) * dec(ln.qty))
                    bl = b.lines.filter(package=wp, category=c.category).first()
                    if bl is not None and amt:
                        bl.amount = max(D0, dec(bl.amount) - amt)
                        bl.save(update_fields=['amount'])
                        x, _ = b.lines.get_or_create(package=wp, category=ins, defaults={'amount': D0})
                        x.amount = dec(x.amount) + amt
                        x.save(update_fields=['amount'])
    return job


S.job_from_estimate = job_from_estimate


# ====================================================================== portal tickets → site tickets
def pick_portal_ticket(sender, instance, created=False, **kw):
    try:
        if instance.ticket_kind not in ('snag', 'defect') or not instance.project_id or not S.active() or not on('site_tickets'):
            return
        job = JobProfile.objects.filter(project_id=instance.project_id).first()
        if job is None or SiteTicket.objects.filter(ticket_id=instance.pk).exists():
            return
        SiteTicket.objects.create(job=job, ticket_id=instance.pk, kind=instance.ticket_kind, subject=(instance.subject or '')[:255], description=instance.description or '',
                                  raised=today(), reply_due=today() + timedelta(days=P3.DUE_DAYS.get(instance.ticket_kind, 14)), location='Customer portal')
    except Exception:   # noqa: BLE001
        pass


try:
    from django.db.models.signals import post_save
    from ZeoProjects.models import Ticket as _TKT
    post_save.connect(pick_portal_ticket, sender=_TKT, weak=False, dispatch_uid='jc-portal-ticket')
except Exception:   # noqa: BLE001
    pass


# ====================================================================== reports
def p6_reports(a, page):
    codes = [a.code(r) for r, _ in a.roles]
    acc = [a.code('jc_manager'), a.code('jc_accounts')]

    def J():
        held = _JOBS.get()
        if held is not None:
            return list(held)
        return list(jobs_for(include_excluded=False, status='all').select_related('partner', 'contract'))

    def in_period(d, run_):
        return d is None or (run_.date_from <= d <= run_.date_to)

    def cust_statement(run_):
        rows = []
        for j in J():
            for d in sorted(ledger_docs(job_docs(j)['cust_docs']), key=lambda x: x.date):
                if not in_period(d.date, run_):
                    continue
                amt = sign(d) * dec(d.total)
                rows.append({'date': d.date.strftime('%d/%m/%Y'), 'job': j.number, 'customer': str(d.partner), 'document': d.number, 'kind': d.get_kind_display(),
                             'debit': f_(amt if amt > 0 else 0), 'credit': f_(-amt if amt < 0 else 0), 'received': f_(dec(d.total) - dec(d.balance) if d.kind == 'invoice' else 0),
                             'balance': f_(sign(d) * dec(d.balance))})
        return ([('date', 'Date', 'text'), ('job', 'Job', 'text'), ('customer', 'Customer', 'text'), ('document', 'Document', 'text'), ('kind', 'Kind', 'text'),
                 ('debit', 'Invoiced', 'number'), ('credit', 'Credit notes', 'number'), ('received', 'Received', 'number'), ('balance', 'Balance', 'number')],
                rows, {'filters': ['job', 'customer']})

    def supp_statement(run_):
        rows = []
        for j in J():
            for d in sorted(ledger_docs(job_docs(j)['supp_docs']), key=lambda x: x.date):
                if not in_period(d.date, run_):
                    continue
                amt = sign(d) * dec(d.total)
                rows.append({'date': d.date.strftime('%d/%m/%Y'), 'job': j.number, 'supplier': str(d.partner), 'document': d.number, 'kind': d.get_kind_display(),
                             'billed': f_(amt if amt > 0 else 0), 'refund': f_(-amt if amt < 0 else 0), 'paid': f_(dec(d.total) - dec(d.balance) if d.kind == 'bill' else 0),
                             'balance': f_(sign(d) * dec(d.balance))})
        return ([('date', 'Date', 'text'), ('job', 'Job', 'text'), ('supplier', 'Supplier', 'text'), ('document', 'Document', 'text'), ('kind', 'Kind', 'text'),
                 ('billed', 'Billed', 'number'), ('refund', 'Refunds', 'number'), ('paid', 'Paid', 'number'), ('balance', 'Balance', 'number')],
                rows, {'filters': ['job', 'supplier']})

    def open_items(side):
        def fn(run_):
            rows = []
            t = today()
            for j in J():
                ids = job_docs(j)['cust_docs' if side == 'cust' else 'supp_docs']
                for d in ledger_docs(ids):
                    if not dec(d.balance):
                        continue
                    due = d.due_date or d.date
                    rows.append({'job': j.number, 'partner': str(d.partner), 'document': d.number, 'date': d.date.strftime('%d/%m/%Y'), 'due': due.strftime('%d/%m/%Y'),
                                 'days': max(0, (t - due).days), 'total': f_(d.total), 'open': f_(sign(d) * dec(d.balance))})
            return ([('job', 'Job', 'text'), ('partner', 'Customer' if side == 'cust' else 'Supplier', 'text'), ('document', 'Document', 'text'), ('date', 'Date', 'text'),
                     ('due', 'Due', 'text'), ('days', 'Days overdue', 'number'), ('total', 'Total', 'number'), ('open', 'Open', 'number')],
                    rows, {'no_totals': ('days',), 'filters': ['job', 'partner']})
        return fn

    def outstanding(run_):
        rows = []
        for j in J():
            b = balances(j)
            rows.append({'job': f'{j.number} {j.title}', 'customer': str(j.partner or ''), 'invoiced': f_(b['invoiced']), 'credit': f_(b['credit_notes']),
                         'received': f_(b['received']), 'balance': f_(b['customer_balance']), 'retention': f_(b['retention_outstanding']),
                         'total': f_(b['outstanding_incl_retention'])})
        return ([('job', 'Job', 'text'), ('customer', 'Customer', 'text'), ('invoiced', 'Invoiced', 'number'), ('credit', 'Credit notes', 'number'),
                 ('received', 'Received', 'number'), ('balance', 'Balance', 'number'), ('retention', 'Retention outstanding', 'number'),
                 ('total', 'Total outstanding', 'number')], rows, {'filters': ['customer']})

    def retention_out(run_):
        rows = []
        t = today()
        for j in J():
            h, rl, left = P2.retention_balance(j)
            if not (h or P2._sub_retention(j)):
                continue
            rd = release_date(j)
            mode = P2.ret_vat(j)   # v1.100.0 the VAT treatment of the job's retention and the VAT still to charge on the release
            vat_due = S.vat_of(left, job=j) if mode == 'release' else D0
            rows.append({'job': f'{j.number} {j.title}', 'customer': str(j.partner or ''), 'pct': f_(j.retention_pct), 'held': f_(h), 'released': f_(rl), 'outstanding': f_(left),
                         'vat_mode': 'When released' if mode == 'release' else 'Full value at each claim', 'vat_due': f_(vat_due),
                         'vat_by': add_months(j.end_date, 12).strftime('%d/%m/%Y') if mode == 'release' and j.end_date and left > 0 else '',
                         'release': rd.strftime('%d/%m/%Y') if rd else '', 'days': (rd - t).days if rd else 0, 'sub': f_(P2._sub_retention(j))})
        return ([('job', 'Job', 'text'), ('customer', 'Customer', 'text'), ('pct', 'Retention %', 'number'), ('held', 'Held', 'number'), ('released', 'Released (invoiced)', 'number'),
                 ('outstanding', 'Outstanding', 'number'), ('vat_mode', 'VAT on retention', 'text'), ('vat_due', 'VAT due on release', 'number'), ('vat_by', 'VAT due at the latest (12 months after completion)', 'text'),
                 ('release', 'Release date', 'text'), ('days', 'Days to release', 'number'),
                 ('sub', 'Subcontractor retention', 'number')], rows, {'no_totals': ('pct', 'days')})

    def supp_balance(run_):
        agg = defaultdict(lambda: {'billed': D0, 'refunds': D0, 'balance': D0})
        for j in J():
            for d in ledger_docs(job_docs(j)['supp_docs']):
                x = agg[(j.number, str(d.partner))]
                if d.kind == 'bill':
                    x['billed'] += dec(d.total)
                else:
                    x['refunds'] += dec(d.total)
                x['balance'] += sign(d) * dec(d.balance)
        rows = [{'job': k[0], 'supplier': k[1], 'billed': f_(v['billed']), 'refunds': f_(v['refunds']), 'paid': f_(v['billed'] - v['refunds'] - v['balance']),
                 'balance': f_(v['balance'])} for k, v in sorted(agg.items())]
        return ([('job', 'Job', 'text'), ('supplier', 'Supplier', 'text'), ('billed', 'Billed', 'number'), ('refunds', 'Refunds', 'number'), ('paid', 'Paid', 'number'),
                 ('balance', 'Balance', 'number')], rows, {'filters': ['job', 'supplier']})

    def revenue_register(run_):
        rows = [{'date': e.date.strftime('%d/%m/%Y'), 'job': e.job.number, 'document': e.document, 'customer': e.partner, 'type': REV_TYPES.get(e.source_model, e.source_model),
                 'description': e.description, 'amount': f_(e.amount)}
                for e in JobCostEntry.objects.filter(kind='revenue', date__gte=run_.date_from, date__lte=run_.date_to, job__excluded=False).select_related('job').order_by('date')]
        return ([('date', 'Date', 'text'), ('job', 'Job', 'text'), ('document', 'Document', 'text'), ('customer', 'Customer', 'text'), ('type', 'Revenue type', 'text'),
                 ('description', 'Description', 'text'), ('amount', 'Revenue', 'number')], rows, {'filters': ['job', 'type']})

    def sales_register(run_):
        rows = []
        for j in J():
            d = job_docs(j)
            for o in d['quotations'] + d['orders']:
                if not in_period(o.date, run_):
                    continue
                rows.append({'number': o.number or o.quote_number, 'date': o.date.strftime('%d/%m/%Y'), 'job': j.number, 'customer': str(o.partner), 'status': o.get_status_display(),
                             'net': f_(o.net), 'vat': f_(o.vat), 'total': f_(o.total), 'invoiced': f_(o.invoiced)})
        return ([('number', 'Number', 'text'), ('date', 'Date', 'text'), ('job', 'Job', 'text'), ('customer', 'Customer', 'text'), ('status', 'Status', 'text'),
                 ('net', 'Net', 'number'), ('vat', 'VAT', 'number'), ('total', 'Total', 'number'), ('invoiced', 'Invoiced', 'number')], rows, {'filters': ['job', 'status']})

    def purchase_register(run_):
        rows = []
        for j in J():
            for o in job_docs(j)['pos']:
                if not in_period(o.date, run_):
                    continue
                rows.append({'number': o.number, 'date': o.date.strftime('%d/%m/%Y'), 'job': j.number, 'supplier': str(o.supplier), 'status': o.get_status_display(),
                             'net': f_(o.net), 'total': f_(o.total), 'billed': f_(o.billed), 'to_bill': f_(max(D0, dec(o.total) - dec(o.billed)))})
        return ([('number', 'Number', 'text'), ('date', 'Date', 'text'), ('job', 'Job', 'text'), ('supplier', 'Supplier', 'text'), ('status', 'Status', 'text'),
                 ('net', 'Net', 'number'), ('total', 'Total', 'number'), ('billed', 'Billed', 'number'), ('to_bill', 'Still to bill', 'number')], rows, {'filters': ['job', 'supplier']})

    def pnl(run_):
        rows = []
        for j in J():
            qs = j.entries.filter(date__gte=run_.date_from, date__lte=run_.date_to)
            rev = dec(qs.filter(kind='revenue').aggregate(s=Sum('amount'))['s'])
            rows.append({'job': j.number, 'level': 'Revenue', 'line': 'Revenue', 'amount': f_(rev)})
            cost_t = D0
            for x in qs.filter(kind__in=S.COST_KINDS_IN_COST).values('category__cost_type__name', 'category__code', 'category__name').annotate(s=Sum('amount')).order_by('category__code'):
                rows.append({'job': j.number, 'level': x['category__cost_type__name'] or 'Other', 'line': f"{x['category__code'] or ''} {x['category__name'] or ''}".strip(),
                             'amount': -f_(x['s'])})
                cost_t += dec(x['s'])
            rows.append({'job': j.number, 'level': 'Gross profit', 'line': f'Margin {r2((rev - cost_t) * 100 / rev) if rev else 0} %', 'amount': f_(rev - cost_t)})
        return ([('job', 'Job', 'text'), ('level', 'Revenue / cost type', 'text'), ('line', 'Category', 'text'), ('amount', 'Amount', 'number')],
                rows, {'filters': ['job', 'level'], 'no_totals': ('amount',)})

    def contract_summary(run_):
        Ct = M('ZeoJobCost.Contract')
        rows = []
        for c in Ct.objects.all():
            jobs = [j for j in c.jobs.filter(excluded=False)]
            fig = [S.figures(j) for j in jobs]
            contract = sum((dec(x['revised']) for x in fig), D0)
            cost = sum((dec(x['cost']) for x in fig), D0)
            rev = sum((dec(x['billed']) for x in fig), D0)
            bud = sum((dec(x['budget']) for x in fig), D0)
            rows.append({'contract': f'{c.number} {c.title}', 'customer': str(c.partner or ''), 'jobs': len(jobs), 'value': f_(contract), 'budget': f_(bud), 'cost': f_(cost),
                         'revenue': f_(rev), 'profit': f_(rev - cost), 'margin': f_(r2((rev - cost) * 100 / rev) if rev else 0),
                         'used': f_(r2(cost * 100 / bud) if bud else 0)})
        return ([('contract', 'Contract', 'text'), ('customer', 'Customer', 'text'), ('jobs', 'Jobs', 'number'), ('value', 'Contract value', 'number'),
                 ('budget', 'Budget', 'number'), ('cost', 'Actual cost', 'number'), ('revenue', 'Revenue', 'number'), ('profit', 'Gross profit', 'number'),
                 ('margin', 'Margin %', 'number'), ('used', 'Budget used %', 'number')], rows, {'no_totals': ('margin', 'used')})

    def revenue_type(run_):
        rows = []
        for j in J():
            for k, v in revenue_by_type(j).items():
                rows.append({'job': j.number, 'type': k, 'amount': f_(v)})
        return ([('job', 'Job', 'text'), ('type', 'Revenue type', 'text'), ('amount', 'Revenue', 'number')], rows, {'filters': ['job', 'type']})

    def item_of_entry(e):
        if e.source_app == 'purchase' and e.source_line:
            ln = M('ZeoPurchase.OrderLine').objects.filter(pk=e.source_line).select_related('product').first()
            return ln.product if ln else None
        if e.source_app == 'inventory' and e.source_line:
            ln = M('ZeoInventory.StockDocLine').objects.filter(pk=e.source_line).select_related('product').first()
            return ln.product if ln else None
        return None

    def est_item(run_):
        rows = []
        for j in J():
            if not j.estimate_id:
                continue
            est = defaultdict(lambda: [D0, D0])
            for ln in EstimateLine.objects.filter(estimate_id=j.estimate_id).exclude(line_kind__in=('provisional', 'optional')).select_related('product'):
                k = ln.product.name if ln.product_id else ln.description
                est[k][0] += dec(ln.qty)
                est[k][1] += dec(ln.cost_amount)
            act = defaultdict(lambda: D0)
            for e in j.entries.filter(kind='actual', source_app__in=('purchase', 'inventory')):
                p = item_of_entry(e)
                act[p.name if p else e.description[:60]] += dec(e.amount)
            for k in sorted(set(est) | set(act)):
                rows.append({'job': j.number, 'item': k, 'est_qty': f_(est[k][0]) if k in est else 0, 'est_cost': f_(est[k][1]) if k in est else 0, 'actual': f_(act.get(k, 0)),
                             'variance': f_((est[k][1] if k in est else D0) - act.get(k, D0))})
        return ([('job', 'Job', 'text'), ('item', 'Item', 'text'), ('est_qty', 'Estimated qty', 'number'), ('est_cost', 'Estimated cost', 'number'),
                 ('actual', 'Actual cost', 'number'), ('variance', 'Estimated − actual', 'number')], rows, {'filters': ['job']})

    def billing_status(run_):
        rows = []
        for j in J():
            fig = S.figures(j)
            claimed = dec(j.claims.filter(status='invoiced').aggregate(s=Sum('this_claim'))['s'])
            rows.append({'job': f'{j.number} {j.title}', 'method': j.get_billing_display(), 'contract': f_(fig['revised']), 'billed': f_(fig['billed']), 'claimed': f_(claimed),
                         'retention': f_(P2.retention_balance(j)[2]), 'to_bill_now': f_(to_bill_now(j)), 'still': f_(max(D0, dec(fig['revised']) - dec(fig['billed']))),
                         'pct': f_(r2(dec(fig['billed']) * 100 / dec(fig['revised'])) if fig['revised'] else 0)})
        return ([('job', 'Job', 'text'), ('method', 'Billing method', 'text'), ('contract', 'Contract', 'number'), ('billed', 'Billed', 'number'),
                 ('claimed', 'Claimed (invoiced)', 'number'), ('retention', 'Retention outstanding', 'number'), ('to_bill_now', 'To bill now', 'number'),
                 ('still', 'Still to invoice', 'number'), ('pct', '% billed', 'number')], rows, {'filters': ['method'], 'no_totals': ('pct',)})

    def materials(run_):
        rows = []
        for j in J():
            for d in job_docs(j)['stock']:
                if not in_period(d.date, run_) or d.kind not in ('consumption', 'delivery', 'scrap', 'dropship', 'return_in'):
                    continue
                for ln in d.lines.select_related('product'):
                    q = dec(ln.base_qty or ln.qty)
                    rows.append({'date': d.date.strftime('%d/%m/%Y'), 'job': j.number, 'document': d.number, 'item': str(ln.product), 'issued': f_(q if d.kind != 'return_in' else 0),
                                 'returned': f_(q if d.kind == 'return_in' else 0), 'value': f_(dec(ln.value) * (-1 if d.kind == 'return_in' else 1))})
        return ([('date', 'Date', 'text'), ('job', 'Job', 'text'), ('document', 'Document', 'text'), ('item', 'Item', 'text'), ('issued', 'Issued', 'number'),
                 ('returned', 'Returned', 'number'), ('value', 'Value', 'number')], rows, {'filters': ['job', 'item']})

    def purchase_usage(run_):
        rows = []
        for j in J():
            d = job_docs(j)
            bought = defaultdict(lambda: [D0, D0])
            for o in d['pos']:
                for ln in o.lines.select_related('product').filter(Q(project_id=j.project_id) | Q(project_id=None)):
                    if ln.product_id:
                        bought[str(ln.product)][0] += dec(ln.received)
                        bought[str(ln.product)][1] += dec(ln.received) * dec(ln.price)
            used = defaultdict(lambda: D0)
            for sd in d['stock']:
                for ln in sd.lines.select_related('product'):
                    used[str(ln.product)] += dec(ln.base_qty or ln.qty) * (-1 if sd.kind == 'return_in' else 1)
            for k in sorted(set(bought) | set(used)):
                rows.append({'job': j.number, 'item': k, 'bought': f_(bought[k][0]), 'value': f_(bought[k][1]), 'used': f_(used.get(k, 0)),
                             'diff': f_(bought[k][0] - used.get(k, D0))})
        return ([('job', 'Job', 'text'), ('item', 'Item', 'text'), ('bought', 'Received', 'number'), ('value', 'Purchase value', 'number'), ('used', 'Issued to the job', 'number'),
                 ('diff', 'Received − issued', 'number')], rows, {'filters': ['job']})

    def mos(run_):
        rows = []
        for j in J():
            for o in job_docs(j)['mos']:
                rows.append({'number': o.number, 'job': j.number, 'item': str(o.product), 'qty': f_(o.qty), 'done': f_(o.done_qty), 'status': o.get_status_display(),
                             'material': f_(o.material_cost), 'labour': f_(o.labour_cost), 'overhead': f_(o.overhead_cost),
                             'total': f_(dec(o.material_cost) + dec(o.labour_cost) + dec(o.overhead_cost))})
        return ([('number', 'Production order', 'text'), ('job', 'Job', 'text'), ('item', 'Item', 'text'), ('qty', 'Quantity', 'number'), ('done', 'Done', 'number'),
                 ('status', 'Status', 'text'), ('material', 'Material', 'number'), ('labour', 'Labour', 'number'), ('overhead', 'Overhead', 'number'),
                 ('total', 'Total cost', 'number')], rows, {'filters': ['job', 'status']})

    def finished_rm(run_):
        rows = []
        for j in J():
            for o in job_docs(j)['mos']:
                rows.append({'job': j.number, 'order': o.number, 'item': f'▸ {o.product}', 'planned': f_(o.qty), 'issued': f_(o.done_qty), 'value': f_(o.output_value)})
                for m in o.materials.select_related('component'):
                    rows.append({'job': j.number, 'order': o.number, 'item': f'    {m.component}', 'planned': f_(m.planned), 'issued': f_(m.issued), 'value': f_(m.value)})
        return ([('job', 'Job', 'text'), ('order', 'Production order', 'text'), ('item', 'Finished item / raw material', 'text'), ('planned', 'Planned', 'number'),
                 ('issued', 'Done / issued', 'number'), ('value', 'Value', 'number')], rows, {'filters': ['job', 'order'], 'no_totals': ('planned', 'issued')})

    def labour_ot(run_):
        from .models import SiteSheetLine
        rows = []
        for ln in SiteSheetLine.objects.filter(sheet__status='approved', sheet__date__gte=run_.date_from, sheet__date__lte=run_.date_to,
                                               sheet__job__excluded=False).select_related('sheet__job', 'employee'):
            rows.append({'date': ln.sheet.date.strftime('%d/%m/%Y'), 'job': ln.sheet.job.number, 'who': S._emp(ln.employee) if ln.employee_id else ln.worker_name,
                         'normal': f_(ln.normal_hours), 'ot': f_(ln.ot_hours), 'kind': ln.get_ot_type_display() if dec(ln.ot_hours) else '', 'idle': f_(ln.idle_hours),
                         'cost': f_(ln.cost), 'source': 'Site sheet'})
        for e in JobCostEntry.objects.filter(source_model='timesheet', date__gte=run_.date_from, date__lte=run_.date_to, job__excluded=False).select_related('job'):
            rows.append({'date': e.date.strftime('%d/%m/%Y'), 'job': e.job.number, 'who': e.partner, 'normal': f_(e.qty), 'ot': 0, 'kind': '', 'idle': 0, 'cost': f_(e.amount),
                         'source': 'Timesheet'})
        return ([('date', 'Date', 'text'), ('job', 'Job', 'text'), ('who', 'Employee', 'text'), ('normal', 'Normal h', 'number'), ('ot', 'Overtime h', 'number'),
                 ('kind', 'Overtime kind', 'text'), ('idle', 'Idle h', 'number'), ('cost', 'Cost', 'number'), ('source', 'From', 'text')], rows, {'filters': ['job', 'who', 'source']})

    def price_hist(run_):
        # v1.106.13 (QA 12, B12-05): the prices of the items on every document – a price list, not a branch figure (before: empty under any branch)
        from zeo.appkit.engine import SCOPE_BRANCHES as _SB
        tok = _SB.set(None)
        try:
            return _price_hist(run_)
        finally:
            _SB.reset(tok)

    def _price_hist(run_):
        rows = []
        items = set(EstimateLine.objects.exclude(product=None).values_list('product_id', flat=True))
        PL = M('ZeoPurchase.OrderLine')
        if PL is not None:
            items |= set(PL.objects.exclude(project_id=None).exclude(product=None).values_list('product_id', flat=True))
        PR = M('ZeoMasters.Product')
        for pid in sorted(items)[:300]:   # v1.106.17 the same 300 items each time (a set has no fixed order)
            p = PR.objects.filter(pk=pid).first()
            for x in price_history(pid, 20):
                if not in_period(x['date'], run_):
                    continue
                rows.append({'item': str(p), 'kind': x['kind'], 'date': x['date'].strftime('%d/%m/%Y'), 'document': x['document'], 'partner': x['partner'], 'job': x['job'],
                             'qty': f_(x['qty']), 'price': f_(x['price']), 'amount': f_(dec(x['qty']) * dec(x['price']))})
        return ([('item', 'Item', 'text'), ('kind', 'Purchase / sale', 'text'), ('date', 'Date', 'text'), ('document', 'Document', 'text'), ('partner', 'Supplier / customer', 'text'),
                 ('job', 'Project', 'text'), ('qty', 'Quantity', 'number'), ('price', 'Unit price', 'number'), ('amount', 'Amount', 'number')],
                rows, {'filters': ['item', 'kind'], 'no_totals': ('price',)})

    def monthly_budget(run_):
        rows = []
        for bm in BudgetMonth.objects.filter(month__gte=run_.date_from.replace(day=1), month__lte=run_.date_to, job__excluded=False).select_related('job', 'category'):
            end = add_months(bm.month, 1) - timedelta(days=1)
            act = dec(JobCostEntry.objects.filter(job=bm.job, category=bm.category, kind__in=S.COST_KINDS_IN_COST, date__gte=bm.month, date__lte=end,
                                                  **({'package': bm.package} if bm.package_id else {})).aggregate(s=Sum('amount'))['s'])
            rows.append({'month': bm.month.strftime('%m/%Y'), 'job': bm.job.number, 'category': f'{bm.category.code} {bm.category.name}', 'budget': f_(bm.amount), 'actual': f_(act),
                         'variance': f_(dec(bm.amount) - act), 'used': f_(r2(act * 100 / dec(bm.amount)) if bm.amount else 0)})
        return ([('month', 'Month', 'text'), ('job', 'Job', 'text'), ('category', 'Category', 'text'), ('budget', 'Budget', 'number'), ('actual', 'Actual', 'number'),
                 ('variance', 'Budget − actual', 'number'), ('used', 'Used %', 'number')], rows, {'filters': ['job', 'category'], 'no_totals': ('used',)})

    def product_categ(run_):
        agg = defaultdict(lambda: D0)
        for e in JobCostEntry.objects.filter(kind='actual', source_app__in=('purchase', 'inventory'), date__gte=run_.date_from, date__lte=run_.date_to,
                                             job__excluded=False).select_related('job'):
            p = item_of_entry(e)
            c = getattr(p, 'category', None) if p else None
            path = []
            while c is not None and len(path) < 4:
                path.insert(0, c.name)
                c = c.parent
            key = path or ['No category']
            for i in range(1, len(key) + 1):
                agg[(e.job.number, ' › '.join(key[:i]))] += dec(e.amount)
        rows = [{'job': k[0], 'category': k[1], 'level': k[1].count('›') + 1, 'amount': f_(v)} for k, v in sorted(agg.items())]
        return ([('job', 'Job', 'text'), ('category', 'Product category (tree)', 'text'), ('level', 'Level', 'number'), ('amount', 'Cost', 'number')],
                rows, {'filters': ['job', 'level'], 'no_totals': ('level', 'amount')})

    out = {
        'jc-cust-statement': ('Customer statement (job-wise)', 'Job Costing', 'Invoices, credit notes, receipts and the balance of each job by customer.', cust_statement, 'year', acc),
        'jc-supp-statement': ('Supplier statement (job-wise)', 'Job Costing', 'Bills, refunds, payments and the balance of each job by supplier.', supp_statement, 'year', acc),
        'jc-cust-open': ('Customer open items (job-wise)', 'Job Costing', 'Unpaid customer documents of the jobs with the days overdue.', open_items('cust'), None, acc),
        'jc-supp-open': ('Supplier open items (job-wise)', 'Job Costing', 'Unpaid supplier documents of the jobs with the days overdue.', open_items('supp'), None, acc),
        'jc-outstanding': ('Job outstanding incl. retention', 'Job Costing', 'Invoiced, credit notes, received, balance, retention outstanding and the total per job.', outstanding, None, acc),
        'jc-retention-out': ('Retention outstanding', 'Job Costing', 'Retention held, released and outstanding per job with the release date; subcontractor retention.', retention_out, None, acc),
        'jc-supp-balance': ('Supplier balance (job-wise)', 'Job Costing', 'Billed, refunds, paid and balance per supplier and job.', supp_balance, None, acc),
        'jc-revenue-register': ('Revenue register', 'Job Costing', 'Every revenue line of the jobs with its document and type.', revenue_register, 'month', acc),
        'jc-sales-register': ('Sales register / quotations', 'Job Costing', 'Quotations and sales orders of the jobs.', sales_register, 'year', codes),
        'jc-purchase-register': ('Purchase register (job-wise)', 'Job Costing', 'Purchase orders of the jobs: billed and still to bill.', purchase_register, 'year', codes),
        'jc-pnl': ('Job profit and loss', 'Job Costing', 'Revenue, cost by type and category, gross profit and margin per job.', pnl, 'year', acc),
        'jc-contract-summary': ('Contract summary (jobs together)', 'Job Costing', 'Each contract with its jobs: value, budget, cost, revenue, profit, margin.', contract_summary, None, acc),
        'jc-revenue-type': ('Revenue by revenue type', 'Job Costing', 'Revenue of each job by type: claims, sales invoices, retainers, recharges.', revenue_type, None, acc),
        'jc-est-item': ('Estimated against actual – item-wise', 'Job Costing', 'Estimated quantity and cost of each item against the actual cost on the job.', est_item, None, codes),
        'jc-billing-status': ('Billing status by billing method', 'Job Costing', 'Contract, billed, claimed, retention, to bill now and still to invoice per job.', billing_status, None, acc),
        'jc-materials': ('Materials issued to jobs', 'Job Costing', 'Items issued to and returned from the jobs with their value.', materials, 'month', codes),
        'jc-purchase-usage': ('Material purchase against usage', 'Job Costing', 'Items received for each job against the items issued to it.', purchase_usage, None, codes),
        'jc-mo': ('Production orders (job-wise)', 'Job Costing', 'Production orders of the jobs with their cost.', mos, None, codes),
        'jc-finished-rm': ('Finished items with raw materials', 'Job Costing', 'Each production order of a job with its raw materials planned and issued.', finished_rm, None, codes),
        'jc-labour-ot': ('Labour and overtime', 'Job Costing', 'Hours by employee and job from the site sheets and timesheets: normal, overtime by kind, idle, cost.', labour_ot, 'month', acc),
        'jc-price-history': ('Item price history', 'Job Costing', 'Purchase and sale prices of the items of the estimates and jobs.', price_hist, 'year', codes),
        'jc-monthly-budget': ('Monthly budget against actual', 'Job Costing', 'The monthly budget of each job by category against the actual cost of the month.', monthly_budget, 'year', codes),
        'jc-product-categ': ('Cost by product category (tree)', 'Job Costing', 'Material cost of the jobs by product category, sub-category and sub-sub-category.', product_categ, 'year', acc),
    }
    # v1.106.13 (QA 12, B12-05): branches picked on a job-wise report choose the JOBS (by the job's branch); everything of a chosen job is then
    # counted whatever branch its documents carry – before, the supplier statement, open bills and price history were 0.00 under every branch
    for k, v in list(out.items()):
        if 'J' in getattr(getattr(v[3], '__code__', None), 'co_freevars', ()):   # only the reports that go through the jobs
            out[k] = v[:3] + (_jobwise(v[3], J),) + v[4:]
    return out


_JOBS = __import__('contextvars').ContextVar('zeo_jc_jobs', default=None)


def _jobwise(fn, J):
    def run_(r, *a, **k):
        from zeo.appkit import engine as _E
        if not _E.SCOPE_STRICT.get() or _JOBS.get() is not None:
            return fn(r, *a, **k)
        tok = _JOBS.set(J())
        try:
            return _E.unscoped(fn)(r, *a, **k)
        finally:
            _JOBS.reset(tok)
    run_.__name__ = getattr(fn, '__name__', 'report')   # no __wrapped__: the report runner adds the branch scope around it
    return run_


RP.EXTRA.append(p6_reports)

app.settings_fields = tuple(app.settings_fields) + ('customers_per_job', 'lock_customer', 'request_budget_check', 'ot_from_payroll', 'mandays_account')
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features += [
    _F('approvals', 'Approval levels', 'Control', 'Multi-level approval of estimates, estimate revisions and site material requests by role or users, from an amount, '
       'with escalation.', regs=('applevel', 'approval'), in_use=lambda: Approval.objects.count()),
    _F('price_history', 'Price history', 'Estimates', 'The last purchase cost and sale price of the items on estimate lines and the item price history report.',
       in_use=lambda: 0),
    _F('monthly_budget', 'Monthly budget', 'Budgets', 'A job budgeted month by month by cost category and work package, against the actual of each month.',
       regs=('budgetmonth',), fields={'job': ('budget_mode',)}, in_use=lambda: BudgetMonth.objects.count()),
    _F('several_customers', 'Several customers per job', 'Jobs', 'Other customers billed on a job, each with its own balance and retention.', regs=('jobcustomer',),
       settings=('customers_per_job',), fields={'claim': ('partner',)}, in_use=lambda: JobCustomer.objects.count()),
    _F('tm_rates', 'Time-and-materials rates', 'Billing', 'T&M claims: labour hours at the T&M rate (or labour cost + markup), materials and other cost + markup.',
       fields={'job': ('tm_hourly_rate', 'tm_labour_markup_pct', 'tm_material_markup_pct')}, needs=('billing_methods',), in_use=lambda: JobProfile.objects.exclude(tm_hourly_rate=None).count()),
    _F('plan_templates', 'Plan templates', 'Jobs', 'The tasks of a new job from the plan template of its industry (with hold points and permits).', regs=('plan',),
       in_use=lambda: PlanTemplate.objects.count()),
    _F('billing_by_part', 'Billing by price part (made to order)', 'Production', 'Make lines billed per price part – fabrication by % fabricated, installation by % '
       'installed; production cost split by price part; Install / Service lines on an Installation category.', needs=('made_to_order',), in_use=lambda: 0),
]
