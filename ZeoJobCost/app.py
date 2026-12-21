"""ZEO Job Costing on the app kit (v1.94.0): the cost structure, estimates with cost lines and price parts, jobs on the shared ZEO project,
budgets by work package and category with transfers and control, the job cost ledger, re-tag, openings, the job page and close.
Later phases (1.95.0 – 1.100.0) add their registers in phase2.py … phase8.py."""
from decimal import Decimal

from django.db.models import Q, Sum

from zeo.appkit.engine import Act, App, AppError, Reg, d, in_branches, today

from . import services as S
from .models import (ROLES, BudgetTransfer, Contract, ContractType, CostCategory, CostSubCategory, CostType, Estimate, EstimateCost, EstimateLine,
                     ItemCost, JobBudget, JobBudgetLine, JobCostEntry, JobCostSettings, JobEvent, JobFile, JobOpening, JobProfile, JobSequence, JobType,
                     LineLayout, PartnerJob, Retag, WorkPackage)
from .packs import PACKS, PRESETS

PAGE = '/main-sidebar/zeo-job-costing/'


def _after_activate(code):
    """the pack pre-ticks its Features; the Developer pack blocks over-budget orders"""
    def run(a, user):
        from zeo.appkit import features as FT
        keys = PRESETS.get(code, ('', ()))[1]
        known = {f.key for f in getattr(a, 'features', [])}
        FT.save(a, {k: True for k in keys if k in known}, user)
        if code == 'developer':
            JobCostSettings.objects.update(budget_control='block')
    return run


for _k, _p in PACKS.items():
    _p['after'] = _after_activate(_k)

app = App(
    label='ZeoJobCost', slug='zeo-job-costing', title='Job Costing', settings_model=JobCostSettings, sequence_model=JobSequence, event_model=JobEvent,
    file_model=JobFile, roles=ROLES, role_prefix='jc_', manager_role='jc_manager', packs=PACKS,
    pack_labels={k: v['label'] for k, v in PACKS.items()}, pack_descriptions={k: v['description'] for k, v in PACKS.items()},
    industry_from_company={'CON': 'general', 'OG': 'epc', 'MFG': 'mto', 'PM': 'developer'},
    pack_models={'costtype': (CostType, 'code'), 'category': (CostCategory, 'code'), 'contracttype': (ContractType, 'code'),
                 'layout': (LineLayout, 'code'), 'jobtype': (JobType, 'code')},
    prefixes={'estimate': 'EST', 'contract': 'CON', 'transfer': 'BT'},
    links=(('ZeoSales', 'Sales', 'An estimate becomes a Sales quotation; the won quotation becomes the job and its invoices are the job revenue.'),
           ('ZeoPurchase', 'Purchase', 'Orders and bills carry the job, work package and cost category of each line; orders are checked against the job budget.'),
           ('ZeoInventory', 'Inventory', 'Stock issued to a job and returned from site is the job cost of its category.'),
           ('ZeoLedger', 'Accounting', 'Journals with the project dimension reach the job; the job is compared with the general ledger.'),
           ('ZeoMfg', 'Manufacturing', 'Production orders made for a job carry their cost to it.')),
    page=PAGE,
)
app.settings_fields = ('job_prefix', 'budget_control', 'tolerance_pct', 'cost_lock_date', 'cost_to_wip', 'deployment_journal', 'recovery_account', 'wip_account', 'asset_account', 'liability_account',
                       'loss_account', 'provision_account', 'risk_margin_pct', 'close_needs_clear')

MGR = ('jc_manager',)
EST = ('jc_manager', 'jc_estimator')
ACC = ('jc_manager', 'jc_accounts')
SITE = ('jc_manager', 'jc_site')
ALL = ('jc_manager', 'jc_estimator', 'jc_site', 'jc_accounts', 'jc_viewer')
R = app.reg


def run(fn):
    try:
        return fn()
    except S.JobError as e:
        raise AppError(e.message, e.field)


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols],
            'rows': [{k: (float(v) if isinstance(v, Decimal) else v) for k, v in r.items()} for r in rows]}


def money(x):
    return f'{Decimal(x or 0):,.2f}'


# ------------------------------------------------------------------ options
app.option('jobs', lambda: JobProfile.objects.exclude(status='closed'), lambda x: f'{x.number} {x.title}', ('number', 'title'), JobProfile)
app.option('categories', lambda: CostCategory.objects.filter(is_active=True).select_related('cost_type'), lambda x: f'{x.code} {x.name}', ('code', 'name'), CostCategory)
app.option('cost-types', lambda: CostType.objects.filter(is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'), CostType)
app.option('packages', lambda: WorkPackage.objects.select_related('job'), lambda x: f'{x.job.number} {x.code} {x.name}', ('code', 'name', 'job__number'), WorkPackage)
app.option('layouts', lambda: LineLayout.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), LineLayout)
app.option('job-types', lambda: JobType.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), JobType)
app.option('contract-types', lambda: ContractType.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), ContractType)
app.option('contracts', lambda: Contract.objects.exclude(status='closed'), lambda x: str(x), ('number', 'title'), Contract)
app.option('estimates', lambda: Estimate.objects.all(), lambda x: str(x), ('number', 'title'), Estimate)
app.option('budgets', lambda: JobBudget.objects.select_related('job'), lambda x: str(x), ('job__number',), JobBudget)
app.option('estimate-lines', lambda: EstimateLine.objects.select_related('estimate'), lambda x: f'{x.estimate.number} {x.description}', ('description',), EstimateLine)
try:
    from ZeoMasters.models import Partner as _Pt, Product as _Pr
    app.option('partners', lambda: _Pt.objects.filter(status='active', merged_into__isnull=True), lambda x: str(x), ('name', 'number', 'arabic_name'), _Pt)   # v1.101.2 a partner has a status, not is_active (the list gave a server error); merged ones left out
    app.option('items', lambda: _Pr.objects.filter(is_active=True), lambda x: f'{x.number} {x.name}', ('number', 'name', 'code'), _Pr)
except Exception:   # noqa: BLE001
    pass
try:
    from ProjectManagement.models import Project as _Pj
    app.option('projects', lambda: _Pj.objects.filter(is_active=True), lambda x: x.title, ('title',), _Pj)
except Exception:   # noqa: BLE001
    pass
app.provide('jobcosting.jobs', lambda: JobProfile.objects.exclude(status='closed'), lambda x: f'{x.number} {x.title}', ('number', 'title'))
app.provide('jobcosting.categories', lambda: CostCategory.objects.filter(is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name'))
app.provide('jobcosting.packages', lambda: WorkPackage.objects.select_related('job'), lambda x: f'{x.job.number} {x.code} {x.name}', ('code', 'name', 'job__number'))
try:
    from ProjectManagement.models import Project as _Pj2
    app.provide('jobcosting.projects', lambda: _Pj2.objects.filter(is_active=True), lambda x: x.title, ('title',))
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoMasters.models import Product as _Pr2
    app.provide('jobcosting.items', lambda: _Pr2.objects.filter(is_active=True), lambda x: f'{x.number} {x.name}', ('number', 'name', 'code'))
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoProperty.models import Project as _PP
    app.provide('jobcosting.property_projects', lambda: _PP.objects.all(), lambda x: str(x), ('name',))
except Exception:   # noqa: BLE001
    pass


# ------------------------------------------------------------------ cost structure
def gl_code_check(o, request, old):
    """v1.107.15 the GL account of a cost type / category / sub-category is typed as a code: a code that is not in the chart of
    accounts (or is a heading) was saved without a word, and only the posting of a cost on it failed later (a subcontract bill, an
    equipment or overhead charge)"""
    code = (o.account or '').strip()
    o.account = code
    if not code or (old is not None and (getattr(old, 'account', '') or '').strip() == code):
        return   # only a code the user typed now (a saved record keeps its code – the packs' own codes are made on first use)
    from .packs import TYPES as _T
    if code in {t['account'] for t in _T} | {'5150', '5200', '5300', '5400'}:
        return   # ZEO's own job cost accounts: made in the chart the first time a cost posts to them
    from django.apps import apps as _apps
    try:
        G = _apps.get_model('ZeoLedger', 'GLAccount')
    except LookupError:   # Accounting not installed: nothing to check against
        return
    from Translations.i18n import tr
    a = G.objects.filter(code=code).first()
    if a is None:
        raise AppError(tr('{0} is not an account of the chart of accounts (Accounting › Chart of accounts).', code), 'account')
    if a.is_heading or not a.is_active:
        raise AppError(tr('{0} {1} is a heading or not active – choose an account that takes postings.', code, a.name), 'account')


def cat_check(o, request, old):
    gl_code_check(o, request, old)
    if o.is_default:
        CostCategory.objects.filter(cost_type=o.cost_type, is_default=True).exclude(pk=o.pk).update(is_default=False)


def layout_check(o, request, old):
    if len(o.parts or []) > 6:
        raise AppError('At most 6 price parts.', 'parts')
    if len(o.info_cols or []) > 6:
        raise AppError('At most 6 information columns.', 'info_cols')
    for i, p in enumerate(o.parts or [], 1):
        if not (p.get('label') or '').strip():
            raise AppError(f'Price part {i}: enter its label.', 'parts')
        if (p.get('charged_as') or 'amount') == 'pct':
            b = int(p.get('base') or 0)
            if not 1 <= b < i:
                raise AppError(f'Price part {i} is a % of an earlier part: enter that part\'s number (1 to {i - 1}).', 'parts')
        if p.get('category') and not CostCategory.objects.filter(code=p['category']).exists():
            raise AppError(f'Price part {i}: unknown cost category {p["category"]}.', 'parts')


R(Reg('costtype', CostType, 'Cost type', 'Cost types', 'Setup', cols=('code', 'name', 'name_ar', 'kind', 'account', 'sequence', 'is_active'),
      form=('code', 'name', 'name_ar', 'kind', 'account', 'sequence', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('kind', 'is_active'),
      title='name', deletable=True, review=True, children=(('Categories', 'category', 'cost_type'),), check=gl_code_check,
      help='Material, labour, subcontract, equipment and overheads – each with its default GL account.'))
R(Reg('category', CostCategory, 'Cost category', 'Cost categories', 'Setup', cols=('code', 'name', 'name_ar', 'cost_type', 'account', 'is_default', 'is_active'),
      form=('cost_type', 'code', 'name', 'name_ar', 'account', 'is_default', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'),
      filters=('cost_type', 'is_active'), title='name', subtitle='code', check=cat_check, deletable=True, review=True,
      children=(('Sub-categories', 'subcategory', 'category'),),
      help='Where a cost is budgeted and reported (SUB-CIV, MAT-MEP …); the GL account of the category, else of its type.'))
R(Reg('subcategory', CostSubCategory, 'Sub-category', 'Sub-categories', 'Setup', cols=('code', 'name', 'category', 'account', 'is_active'),
      form=('category', 'code', 'name', 'account', 'is_active'), manage=MGR, view=ALL, child_of='category', search=('code', 'name'), filters=('is_active',),
      title='name', deletable=True, files=False, check=gl_code_check))
R(Reg('contracttype', ContractType, 'Contract type', 'Contract types', 'Setup', cols=('code', 'name', 'billing', 'is_active'), form=('code', 'name', 'billing', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=(), title='name', deletable=True, review=True, files=False))
R(Reg('layout', LineLayout, 'Line layout', 'Line layouts', 'Setup', cols=('code', 'name', 'measurement', 'is_active'),
      form=('code', 'name', 'parts', 'info_cols', 'measurement', 'is_active'), manage=MGR, view=ALL, create=EST, search=('code', 'name'), filters=('is_active',),
      title='name', check=layout_check, deletable=True, review=True, files=False,
      tables={'parts': [('label', 'Price part', 'text'), ('label_ar', 'Arabic', 'text'), ('charged_as', 'Charged as (amount / pct)', 'text'),
                        ('base', '% of part no.', 'number'), ('pct', '%', 'number'), ('revenue_account', 'Revenue account', 'text'),
                        ('category', 'Cost category code', 'text'), ('billing', 'Billed', 'text')],
              'info_cols': [('label', 'Information column', 'text'), ('type', 'Type (text / number)', 'text'), ('printed', 'On the customer print', 'bool')]},
      help='Line columns: up to 6 price parts (supply, installation, testing …; a part may be a % of another) and 6 information columns on estimate lines, '
           'with their revenue account and cost category, and the measurement (Nos × length × …).'))
R(Reg('jobtype', JobType, 'Job type', 'Job types', 'Setup', cols=('code', 'name', 'billing', 'layout', 'retention_pct', 'is_active'),
      form=('code', 'name', 'billing', 'layout', 'retention_pct', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('billing', 'is_active'),
      title='name', deletable=True, review=True, files=False, help='The billing method, line layout and retention a new job of this type starts with.'))
R(Reg('partnerjob', PartnerJob, 'Customer / subcontractor (Job Costing)', 'Customers and subcontractors', 'Setup',
      cols=('partner', 'is_subcontractor', 'trade', 'retention_pct', 'billing', 'guarantee_required'),
      form=('partner', 'is_subcontractor', 'trade', 'retention_pct', 'billing', 'guarantee_required'), manage=MGR, view=ALL, search=('partner__name', 'trade'),
      filters=('is_subcontractor',), title='partner', deletable=True, files=False))
R(Reg('itemcost', ItemCost, 'Item cost category', 'Item cost categories', 'Setup', cols=('product_id', 'category', 'last_cost'), form=('product_id', 'category'),
      manage=MGR, view=ALL, search=(), filters=('category',), title='product_id', deletable=True, files=False, links={'product_id': 'jobcosting.items'},
      help='The cost category an item goes to when it is bought for or issued to a job (else Material, or Subcontract for services).'))


# ------------------------------------------------------------------ contracts and jobs
def job_extra(o, request):
    f = S.figures(o)
    out = {'tables': [tbl('Job figures', [('contract', 'Contract', 'number'), ('variations', 'Variations', 'number'), ('billed', 'Billed', 'number'),
                                         ('cost', 'Cost to date', 'number'), ('committed', 'Committed', 'number'), ('budget', 'Budget', 'number'),
                                         ('eac', 'Forecast at completion', 'number'), ('margin', 'Forecast margin', 'number'), ('margin_pct', 'Margin %', 'number'),
                                         ('budget_used_pct', 'Budget used %', 'number')], [f]),
                      tbl('Budget and cost by category', [('category', 'Category', 'text'), ('type', 'Type', 'text'), ('budget', 'Budget', 'number'),
                                                          ('actual', 'Actual', 'number'), ('committed', 'Committed', 'number'), ('available', 'Available', 'number'),
                                                          ('used', 'Used %', 'number')], S.by_category(o)),
                      tbl('Work packages', [('package', 'Work package', 'text'), ('budget', 'Budget', 'number'), ('actual', 'Actual', 'number'),
                                            ('committed', 'Committed', 'number'), ('available', 'Available', 'number'), ('progress', '% complete', 'number')],
                          S.by_package(o)),
                      tbl('Cost by month', [('month', 'Month', 'text'), ('cost', 'Cost', 'number')], S.by_month(o))]}
    g = S.gl_check(o)
    if g['dimension']:
        out['tables'].append(tbl('Job and the general ledger', [('job', 'Job ledger (actual)', 'number'), ('gl', 'General ledger (project dimension)', 'number'),
                                                               ('difference', 'Difference', 'number')], [g]))
    items = S.open_items(o)
    if items:
        out['warnings'] = ['Open: ' + '; '.join(items)]
    for fn in JOB_EXTRA:
        try:
            more = fn(o, request) or {}
            out['tables'] += more.get('tables', [])
            out.setdefault('warnings', []).extend(more.get('warnings', []))
        except Exception:   # noqa: BLE001
            pass
    return out


JOB_EXTRA = []


def job_saver(o, request, creating, old):
    if creating:
        if not o.project_id:
            P = S._M('ProjectManagement.Project')
            base = o.title[:180]
            t, k = base, 2
            while P.objects.filter(title=t).exists():
                t = f'{base} ({k})'
                k += 1
            p = P.objects.create(title=t, start_date=o.start_date or today(), status='in_progress', description='Job made in Job Costing.')
            o.project_id = p.pk
        if not o.number:
            o.number = S.job_number()
        if o.job_type_id and not o.retention_pct:
            o.retention_pct = o.job_type.retention_pct
        if o.job_type_id and old is None:
            o.billing = o.job_type.billing
    o.save()
    S.sync_finance(o)
    if creating:
        S.hse_site(o)
    return o


def job_check(o, request, old):
    if JobProfile.objects.filter(project_id=o.project_id).exclude(pk=o.pk).exists() and o.project_id:
        raise AppError('That project is a job already.', 'project_id')
    if old is not None and old.status == 'closed' and o.status == 'closed':
        changed = [f for f in ('contract_value', 'retention_pct', 'billing') if getattr(old, f) != getattr(o, f)]
        if changed:
            raise AppError('A closed job is not changed – reopen it first.')


def a_rebuild(o, request, f):
    n = S.rebuild(o)
    S.openings(o)
    return {'message': f'{n} cost line(s) made from the documents of {o.number}.'}


def a_close(o, request, f):
    run(lambda: S.close_job(o, request.user, f.s('reason')))
    return {'message': f'{o.number} closed.'}


def a_reopen(o, request, f):
    run(lambda: S.reopen_job(o, request.user))
    return {'message': f'{o.number} reopened.'}


def a_new_budget(o, request, f):
    b = o.budgets.order_by('-version').first()
    if b is None:
        n = JobBudget.objects.create(job=o, version=1, source='Typed')
    else:
        n = run(lambda: S.revise_budget(b, request.user))
    return {'message': f'Budget version {n.version} made (draft).', 'open': {'kind': 'budget', 'id': n.pk}}


def a_hse(o, request, f):
    s = S.hse_site(o)
    if s is None:
        raise AppError('HSE is not installed, or the HSE link (Settings › Job Costing › Features) is off.')
    return {'message': f'HSE site {s.code} – {s.name}.'}


def a_openings(o, request, f):
    n = S.openings(o)
    return {'message': f'{n} opening line(s) in the job cost ledger.'}


def a_import_openings(o, request, f):
    rows = f.j('rows') or []
    if isinstance(rows, dict):
        rows = [rows]
    # v1.106.6 the table on the screen picks the category and the package (ids); the Excel template and the API give their codes
    rows = [r for r in rows if isinstance(r, dict) and any(r.get(k) not in (None, '') for k in ('category', 'amount', 'billed'))]
    if not rows:
        raise AppError('Add the opening lines.', 'rows')
    for r in rows:
        if isinstance(r.get('category'), int):
            r['category'] = CostCategory.objects.filter(pk=r['category']).values_list('code', flat=True).first() or r['category']
        if isinstance(r.get('package'), int):
            wp = WorkPackage.objects.filter(pk=r['package']).first()
            if wp is not None and wp.job_id != o.pk:
                raise AppError(f'Work package {wp.code} belongs to job {wp.job.number}.', 'rows')
            r['package'] = wp.code if wp else None
    n = run(lambda: S.import_openings(o, rows, f.dt('as_of') or today()))
    return {'message': f'{n} opening line(s) imported.'}


def job_defaults(o, request):
    s = JobCostSettings.get()
    o.status = o.status or 'active'


R(Reg('contract', Contract, 'Contract', 'Contracts', 'Jobs', cols=('number', 'title', 'partner', 'contract_type', 'value', 'currency', 'start_date', 'end_date', 'status'),
      form=('title', 'partner', 'contract_type', 'value', 'currency', 'start_date', 'end_date', 'status', 'note'), number=('contract', 'CON'), manage=MGR, view=ALL,
      search=('number', 'title', 'partner__name'), filters=('status', 'contract_type'), title='number', subtitle='title', children=(('Jobs', 'job', 'contract'),),
      help='A contract with the customer above one or more jobs (phase 1: the contract and its jobs; billing on the contract comes with contract management).'))
R(Reg('job', JobProfile, 'Job', 'Jobs', 'Jobs',
      cols=('number', 'title', 'partner', 'job_type', 'contract_value', 'billing', 'retention_pct', 'manager', 'status', 'end_date'),
      form=('title', 'project_id', 'partner', 'contract', 'job_type', 'contract_value', 'retention_pct', 'retention_vat', 'billing', 'currency', 'manager', 'status', 'start_date',
            'end_date', 'completed_contract', 'property_project_id', 'property_building_id', 'property_unit_id', 'note'),
      manage=MGR, view=ALL, create=MGR, search=('number', 'title', 'partner__name'), filters=('status', 'job_type', 'billing', 'manager'),
      title='number', subtitle='title', saver=job_saver, check=job_check, extra=job_extra, defaults=job_defaults,
      info=('variations', 'hse_site_id', 'estimate', 'sales_order_id', 'close_date'),
      links={'project_id': 'jobcosting.projects', 'sales_order_id': 'sales.orders', 'property_project_id': 'jobcosting.property_projects', 'property_building_id': 'property.buildings',
             'property_unit_id': 'property.units'},
      children=(('Work packages', 'package', 'job'), ('Budgets', 'budget', 'job'), ('Budget transfers', 'transfer', 'job'), ('Cost entries', 'entry', 'job'),
                ('Openings', 'opening', 'job')),
      actions=[Act('rebuild', 'Recalculate the costs', a_rebuild, lambda o, r: app.any(r, *ACC)),
               Act('budget', 'New budget version', a_new_budget, lambda o, r: o.status != 'closed' and app.any(r, *MGR)),
               Act('openings', 'Openings to the ledger', a_openings, lambda o, r: o.openings.exists() and app.any(r, *ACC)),
               Act('import_openings', 'Import openings', a_import_openings, lambda o, r: o.status != 'closed' and app.any(r, *ACC),
                   fields=(('as_of', 'As of', 'date', True), ('rows', 'Opening lines', 'json', True)),
                   tables={'rows': ([('category', 'Cost category', 'opt', 'categories'), ('package', 'Work package', 'opt', 'packages'), ('amount', 'Cost to date', 'number'),
                                     ('billed', 'Billed to date', 'number'), ('note', 'Note', 'text')],)}),
               Act('hse', 'HSE site', a_hse, lambda o, r: app.any(r, *MGR), shown=lambda r: S.features_on('hse_links')),
               Act('close', 'Close the job', a_close, lambda o, r: o.status != 'closed' and app.any(r, *ACC), style='danger',
                   confirm='Checks open tasks, tickets, HSE actions and commitments; the job ledger is made again first.',
                   fields=(('reason', 'Reason (when items are still open)', 'text', False),)),
               Act('reopen', 'Reopen', a_reopen, lambda o, r: o.status == 'closed' and app.any(r, *MGR))],
      help='A job is a ZEO project with its contract value, billing method, retention, budget and every cost and revenue that reaches it.'))
R(Reg('package', WorkPackage, 'Work package', 'Work packages', 'Jobs', cols=('job', 'code', 'name', 'weight', 'progress', 'sequence'),
      form=('job', 'code', 'name', 'stage_id', 'task_id', 'weight', 'progress', 'sequence'), manage=MGR, view=ALL, child_of='job', search=('code', 'name'),
      filters=('job',), title='name', subtitle='code', deletable=True, files=False,
      help='A part of the job (civil, MEP, finishes …) on a stage or top task of the project: cost and budget sit here, tasks and sub-tasks inherit it.'))
R(Reg('opening', JobOpening, 'Opening', 'Openings', 'Jobs', cols=('job', 'as_of', 'category', 'package', 'amount', 'billed', 'note'),
      form=('job', 'as_of', 'category', 'package', 'amount', 'billed', 'note'), manage=ACC, view=ALL, child_of='job', search=('note',), filters=('job',),
      title='category', deletable=True, files=False, help='The cost and billing of a job taken over mid-way, by category and package.'))


# ------------------------------------------------------------------ estimates
def est_extra(o, request):
    S.recalc(o)
    lay = o.layout
    nparts = len((lay.parts if lay else None) or [])
    cols = [('description', 'Item', 'text'), ('package', 'Package', 'text'), ('qty', 'Qty', 'number'), ('unit', 'Unit', 'text')]
    for i in range(nparts):
        cols.append((f'p{i}', lay.parts[i].get('label') or f'Part {i + 1}', 'number'))
    cols += [('unit_cost', 'Cost / unit', 'text'), ('unit_price', 'Rate', 'number'), ('amount', 'Amount', 'text'), ('kind', 'Line', 'text')]
    rows = []
    for ln in o.lines.all():
        r = {'description': ln.description, 'package': ln.package, 'qty': float(ln.qty), 'unit': ln.unit, 'unit_cost': f'{ln.unit_cost:,.4f}',
             'unit_price': float(ln.unit_price), 'amount': f'{ln.amount:,.2f}' if ln.line_kind not in ('provisional', 'optional') else f'({ln.amount:,.2f})',
             'kind': ln.get_line_kind_display() if ln.line_kind != 'normal' else ''}
        for i, rt in enumerate(S.part_rates(lay, ln) if nparts else []):
            r[f'p{i}'] = float(rt)
        rows.append(r)
    out = {'tables': [tbl('Estimate', cols, rows),
                      tbl('Totals', [('cost', 'Estimated cost', 'number'), ('price', 'Before VAT', 'number'), ('vat', 'VAT', 'number'), ('total', 'Total', 'number'),
                                     ('margin', 'Margin %', 'number'), ('provisional', 'Provisional and optional (not in the total)', 'number')],
                          [{'cost': o.cost_total, 'price': o.price_total, 'vat': o.vat_total, 'total': o.price_total + o.vat_total, 'margin': o.margin_pct,
                            'provisional': o.provisional_total}])]}
    pc = S.part_costs(o)
    if pc:
        out['tables'].append(tbl('Margin by price part', [('label', 'Price part', 'text'), ('price', 'Price', 'number'), ('cost', 'Cost', 'number'),
                                                          ('margin', 'Margin %', 'number')], pc))
    return out


def est_saver(o, request, creating, old):
    if creating and not o.date:
        o.date = today()
    if o.job_type_id and not o.layout_id and o.job_type.layout_id:
        o.layout_id = o.job_type.layout_id
    o.save()
    EstimateLine.objects.filter(estimate=o).update(layout_id=o.layout_id)
    S.recalc(o)
    return o


def estline_defaults(o, request):
    if o.estimate_id:
        o.layout_id = o.estimate.layout_id


def estline_saver(o, request, creating, old):
    if o.estimate.status == 'won':
        raise AppError('The estimate is won – the job budget is changed with a new budget version.')
    if not o.sequence:
        top = EstimateLine.objects.filter(estimate=o.estimate).order_by('-sequence').values_list('sequence', flat=True).first() or 0
        o.sequence = top + 10
    o.layout_id = o.estimate.layout_id
    o.save()
    S.recalc(o.estimate)
    return o


def estcost_saver(o, request, creating, old):
    if o.line.estimate.status == 'won':
        raise AppError('The estimate is won – the job budget is changed with a new budget version.')
    o.amount = S.r4(Decimal(o.qty or 0) * Decimal(o.unit_cost or 0))
    o.save()
    S.recalc(o.line.estimate)
    return o


def est_dyn(request):
    """the price parts and information columns of every line layout as fields of the line, shown for the lines of that layout"""
    if not S.features_on('line_columns'):
        return []
    out = []
    for lay in LineLayout.objects.filter(is_active=True):
        for i, p in enumerate(lay.parts or [], 1):
            if (p.get('charged_as') or 'amount') == 'pct':
                continue
            out.append({'code': f'p{lay.pk}_{i}', 'label': f'{p.get("label") or f"Part {i}"} rate', 'type': 'money', 'section': 'Price parts',
                        'when': [{'field': 'layout', 'in': [lay.pk]}]})
        for j, c in enumerate(lay.info_cols or [], 1):
            out.append({'code': f'i{lay.pk}_{j}', 'label': c.get('label') or f'Column {j}', 'type': 'number' if c.get('type') == 'number' else 'text',
                        'section': 'Information', 'when': [{'field': 'layout', 'in': [lay.pk]}]})
    return out


def a_recalc(o, request, f):
    S.recalc(o)
    return {'message': f'{o.number}: cost {money(o.cost_total)}, price {money(o.price_total)}, margin {o.margin_pct} %.'}


def a_quote(o, request, f):
    so = run(lambda: S.quotation_from_estimate(o, request.user))
    return {'message': f'Sales quotation {so.quote_number or so.number} made.', 'url': f'/main-sidebar/zeo-sales/r/order/{so.pk}'}


def a_job(o, request, f):
    job = run(lambda: S.job_from_estimate(o, request.user, f.s('title') or None, f.dt('start')))
    return {'message': f'Job {job.number} made with its work packages and budget.', 'open': {'kind': 'job', 'id': job.pk}}


def a_lost(o, request, f):
    o.status = 'lost'
    o.save(update_fields=['status'])
    app.event('estimate', o.pk, f'Lost: {f.s("reason")}', request.user)
    return {'message': 'Marked as lost.'}


def a_revise(o, request, f):
    n = Estimate.objects.create(title=o.title, partner_id=o.partner_id, date=today(), revision=o.revision + 1, job_type_id=o.job_type_id, layout_id=o.layout_id,
                                markup_pct=o.markup_pct, vat_pct=o.vat_pct, branch_id=o.branch_id, number=f'{o.number.split("-R")[0]}-R{o.revision + 1}', note=o.note)
    for ln in o.lines.all():
        costs = list(ln.costs.all())
        ln.pk = None
        ln.estimate = n
        ln.save()
        for c in costs:
            c.pk = None
            c.line = ln
            c.save()
    S.recalc(n)
    return {'message': f'Revision {n.revision} made.', 'open': {'kind': 'estimate', 'id': n.pk}}


R(Reg('estimate', Estimate, 'Estimate', 'Estimates', 'Estimates',
      cols=('number', 'title', 'partner', 'date', 'revision', 'job_type', 'layout', 'cost_total', 'price_total', 'margin_pct', 'status'),
      form=('title', 'partner', 'date', 'job_type', 'layout', 'markup_pct', 'vat_pct', 'note'), number=('estimate', 'EST'), manage=EST, view=ALL, create=EST,
      search=('number', 'title', 'partner__name'), filters=('status', 'job_type'), title='number', subtitle='title', saver=est_saver, extra=est_extra,
      links={'sales_order_id': 'sales.orders'},
      edit_when=lambda o: o.status in ('draft', 'quoted'),
      info=('cost_total', 'price_total', 'vat_total', 'margin_pct', 'provisional_total', 'sales_order_id', 'job'),
      children=(('Lines', 'estline', 'estimate'),),
      actions=[Act('recalc', 'Recalculate', a_recalc, lambda o, r: app.any(r, *EST)),
               Act('quote', 'Create quotation', a_quote, lambda o, r: not o.sales_order_id and o.status == 'draft' and app.any(r, *EST), style='primary',
                   confirm='A Sales quotation with one line per estimate line (provisional and optional lines as optional rows).'),
               Act('job', 'Create job', a_job, lambda o, r: o.job_id is None and o.status in ('draft', 'quoted') and app.any(r, *MGR), style='primary',
                   confirm='The job (a ZEO project), its work packages and budget version 1 from the cost lines.',
                   fields=(('title', 'Job title (empty: the estimate title)', 'text', False), ('start', 'Start date', 'date', False))),
               Act('revise', 'New revision', a_revise, lambda o, r: app.any(r, *EST)),
               Act('lost', 'Lost', a_lost, lambda o, r: o.status in ('draft', 'quoted') and app.any(r, *EST), style='danger',
                   fields=(('reason', 'Reason', 'text', False),))],
      help='The estimate is the quotation with its cost: lines with cost lines by category, price parts (line columns), markup and margin; '
           'won, it becomes the job and its budget.'))
_estline = R(Reg('estline', EstimateLine, 'Estimate line', 'Estimate lines', 'Estimates',
                 cols=('sequence', 'description', 'package', 'qty', 'unit', 'unit_cost', 'unit_price', 'amount', 'line_kind', 'supply_mode'),
                 form=('estimate', 'description', 'product', 'package', 'line_kind', 'supply_mode', 'qty', 'unit', 'nos', 'length', 'width', 'height', 'kgm',
                       'rate', 'markup_pct', 'sequence', 'layout'),
                 manage=EST, view=ALL, create=EST, child_of='estimate', search=('description',), filters=(), title='description', defaults=estline_defaults,
                 saver=estline_saver, deletable=True, files=False, readonly=('layout',), info=('unit_cost', 'unit_price', 'amount', 'cost_amount'),
                 children=(('Cost lines', 'estcost', 'line'),),
                 help='Quantity (or the measurement), the rate of each price part – or one rate, or the cost plus the markup – and the cost lines.'))
_estline.dyn, _estline.dyn_store = est_dyn, 'extra'
R(Reg('estcost', EstimateCost, 'Cost line', 'Cost lines', 'Estimates', cols=('category', 'description', 'part', 'qty', 'unit', 'unit_cost', 'amount'),
      form=('line', 'category', 'description', 'part', 'qty', 'unit', 'unit_cost'), manage=EST, view=ALL, create=EST, child_of='line', search=('description',),
      filters=(), title='description', saver=estcost_saver, deletable=True, files=False,
      help='What one unit of the line costs in each category (material, labour, subcontract …); the part says which price part it belongs to.'))


# ------------------------------------------------------------------ budgets and transfers
def budget_extra(o, request):
    rb = S.revised_budget(o.job)
    sp = S.spent(o.job)
    rows = []
    for ln in o.lines.select_related('category', 'package'):
        a, c = sp.get((ln.package_id, ln.category_id), (Decimal(0), Decimal(0)))
        rev = rb.get((ln.package_id, ln.category_id), Decimal(0)) if o.status == 'approved' else ln.amount
        rows.append({'package': str(ln.package or ''), 'category': str(ln.category), 'budget': ln.amount, 'revised': rev, 'actual': a, 'committed': c,
                     'available': rev - a - c})
    return {'tables': [tbl('Budget against cost', [('package', 'Package', 'text'), ('category', 'Category', 'text'), ('budget', 'Budget', 'number'),
                                                   ('revised', 'With transfers', 'number'), ('actual', 'Actual', 'number'), ('committed', 'Committed', 'number'),
                                                   ('available', 'Available', 'number')], rows)]}


def a_approve_budget(o, request, f):
    run(lambda: S.approve_budget(o, request.user))
    return {'message': f'Version {o.version} approved – {money(o.total)}.'}


def a_revise_budget(o, request, f):
    n = run(lambda: S.revise_budget(o, request.user))
    return {'message': f'Version {n.version} made.', 'open': {'kind': 'budget', 'id': n.pk}}


def budget_saver(o, request, creating, old):
    if creating and not o.version:
        o.version = (JobBudget.objects.filter(job=o.job).order_by('-version').values_list('version', flat=True).first() or 0) + 1
    o.save()
    return o


def bline_saver(o, request, creating, old):
    if o.budget.status != 'draft':
        raise AppError('Only a draft budget is changed – make a new version, or move budget with a transfer.')
    if o.package_id and o.package.job_id != o.budget.job_id:
        raise AppError('Choose a work package of this job.', 'package')
    o.save()
    JobBudget.objects.filter(pk=o.budget_id).update(total=o.budget.lines.aggregate(s=Sum('amount'))['s'] or 0)
    return o


R(Reg('budget', JobBudget, 'Job budget', 'Job budgets', 'Jobs', cols=('job', 'version', 'status', 'total', 'source', 'approved_by', 'approved_at'),
      form=('job', 'version', 'note'), manage=MGR, view=ALL, create=MGR, search=('job__number', 'job__title'), filters=('status', 'job'), title='job',
      saver=budget_saver, extra=budget_extra, edit_when=lambda o: o.status == 'draft', info=('total', 'status', 'approved_by', 'approved_at', 'source'),
      children=(('Lines', 'bline', 'budget'),),
      actions=[Act('approve', 'Approve', a_approve_budget, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary',
                   confirm='The approved version is the one purchase orders are checked against; the earlier approved version is superseded.'),
               Act('revise', 'New version', a_revise_budget, lambda o, r: o.status != 'draft' and app.any(r, *MGR))],
      help='The cost budget of the job by work package and cost category – from the estimate or typed; a new version for each change.'))
R(Reg('bline', JobBudgetLine, 'Budget line', 'Budget lines', 'Jobs', cols=('package', 'category', 'qty', 'amount'), form=('budget', 'package', 'category', 'qty', 'amount'),
      manage=MGR, view=ALL, create=MGR, child_of='budget', search=('category__code',), filters=(), title='category', saver=bline_saver, deletable=True, files=False))


def a_t_submit(o, request, f):
    run(lambda: S.submit_transfer(o, request.user))
    return {'message': f'{o.number} sent for approval.'}


def a_t_approve(o, request, f):
    run(lambda: S.approve_transfer(o, request.user))
    return {'message': f'{o.number} approved.'}


def a_t_reject(o, request, f):
    o.status = 'rejected'
    o.save(update_fields=['status'])
    app.event('transfer', o.pk, f'Rejected: {f.s("reason")}', request.user)
    return {'message': 'Rejected.'}


def transfer_check(o, request, old):
    for fld in ('from_package', 'to_package'):
        p = getattr(o, fld)
        if p is not None and p.job_id != o.job_id:
            raise AppError('Choose a work package of this job.', fld)


R(Reg('transfer', BudgetTransfer, 'Budget transfer', 'Budget transfers', 'Jobs',
      cols=('number', 'job', 'from_package', 'from_category', 'to_package', 'to_category', 'amount', 'status', 'approved_by'),
      form=('job', 'from_package', 'from_category', 'to_package', 'to_category', 'amount', 'reason'), manage=MGR, view=ALL,
      create=tuple(r for r in ALL if r != 'jc_viewer'),   # v1.106.9 a Job Costing viewer reads only (it could ask for budget transfers)
      search=('number', 'job__number', 'reason'), filters=('status', 'job'), title='number', check=transfer_check, edit_when=lambda o: o.status == 'draft',
      own=(('requested_by', 'user'),), own_edit=True, defaults=lambda o, r: setattr(o, 'requested_by', r.user),
      actions=[Act('submit', 'Send for approval', a_t_submit, lambda o, r: o.status == 'draft', style='primary'),
               Act('approve', 'Approve', a_t_approve, lambda o, r: o.status == 'submitted' and app.any(r, *MGR), style='primary'),
               Act('reject', 'Reject', a_t_reject, lambda o, r: o.status == 'submitted' and app.any(r, *MGR), style='danger', fields=(('reason', 'Reason', 'text', True),))],
      help='Move budget between work packages and categories of a job; the total stays the same (only a variation raises it).'))


# ------------------------------------------------------------------ the ledger
def a_retag(o, request, f):
    to_job = f.obj('to_job', JobProfile, True, 'Job')
    cat = f.obj('to_category', CostCategory, False, 'Category')
    wp = f.obj('to_package', WorkPackage, False, 'Work package')
    if wp is not None and wp.job_id != to_job.pk:
        raise AppError('Choose a work package of that job.', 'to_package')
    run(lambda: S.retag(o, to_job, cat, wp, f.s('reason'), request.user))
    return {'message': f'Re-tagged to {to_job.number}.'}


R(Reg('entry', JobCostEntry, 'Cost entry', 'Cost entries', 'Jobs',
      cols=('date', 'job', 'kind', 'category', 'package', 'document', 'partner', 'description', 'qty', 'amount', 'source_app'),
      form=(), manage=ACC, view=ALL, create='none', search=('document', 'description', 'partner', 'job__number'),
      filters=('job', 'kind', 'category', 'source_app'), title='document', files=False,
      actions=[Act('retag', 'Re-tag', a_retag, lambda o, r: o.kind in ('actual', 'provisional') and app.any(r, *ACC),
                   fields=(('to_job', 'Job', 'opt:jobs', True), ('to_category', 'Category', 'opt:categories', False), ('to_package', 'Work package', 'opt:packages', False),
                           ('reason', 'Reason', 'text', True)),
                   confirm='The cost leaves this place and is made at the new one (never edited); the journal lines follow.')],
      help='The job cost ledger: one line per document line that reached a job (commitments, actual cost, revenue, openings).'))
R(Reg('retag', Retag, 'Re-tag', 'Re-tags', 'Jobs', cols=('at', 'from_job', 'to_job', 'to_category', 'to_package', 'source_app', 'source_id', 'reason', 'user'),
      form=(), manage=ACC, view=ALL, create='none', search=('reason',), filters=('to_job',), title='reason', files=False))


# ------------------------------------------------------------------ hooks for the other apps
def h_budget_check(order, mode=None):
    """ZeoPurchase asks: the order against the job budgets; [] fine, warnings, or AppError (block)"""
    try:
        return S.po_budget_check(order, mode)
    except S.JobError as e:
        raise AppError(e.message)


def h_job_of_project(pid):
    return S.job_of_project(pid)


app.hooks.update({'budget_check': h_budget_check, 'job_of_project': h_job_of_project, 'rebuild_project': S.rebuild_project})


# ------------------------------------------------------------------ dashboard, my work
def dashboard(request):
    jobs = in_branches(JobProfile.objects.exclude(status='closed'), request)
    risk = []
    tot = {'contract': Decimal(0), 'billed': Decimal(0), 'cost': Decimal(0), 'committed': Decimal(0), 'margin': Decimal(0)}
    s = JobCostSettings.get()
    rows = []
    for j in jobs.order_by('-id')[:200]:
        f = S.figures(j)
        for k in tot:
            tot[k] += f[k] if k != 'contract' else f['revised']
        if f['revised'] and (f['margin_pct'] < Decimal(s.risk_margin_pct) or f['budget_used_pct'] > 90):
            risk.append((j, f))
        rows.append((j, f))
    return {'cards': [{'label': 'Active jobs', 'value': jobs.filter(status='active').count(), 'link': 'r/job?status=active'},
                      {'label': 'Contract value', 'value': money(tot['contract'])},
                      {'label': 'Billed', 'value': money(tot['billed'])},
                      {'label': 'Cost to date', 'value': money(tot['cost'])},
                      {'label': 'Committed', 'value': money(tot['committed'])},
                      {'label': 'Forecast margin', 'value': money(tot['margin']), 'tone': 'bad' if tot['margin'] < 0 else 'ok'},
                      {'label': 'Jobs at risk', 'value': len(risk), 'tone': 'bad' if risk else 'ok'},
                      {'label': 'Estimates open', 'value': Estimate.objects.filter(status__in=('draft', 'quoted')).count(), 'link': 'r/estimate?status=draft'},
                      {'label': 'Transfers to approve', 'value': BudgetTransfer.objects.filter(status='submitted').count(), 'link': 'r/transfer?status=submitted'}],
            'bars': [{'title': 'Forecast margin by job', 'items': [{'label': j.number, 'value': float(f['margin'])} for j, f in rows[:12]]}],
            'lists': [{'title': 'Jobs at risk', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.number} {j.title}',
                                                                        'sub': f'margin {f["margin_pct"]} % · budget used {f["budget_used_pct"]} %',
                                                                        'badge': money(f['margin'])} for j, f in risk[:10]]},
                      {'title': 'Budgets to approve', 'kind': 'budget', 'rows': [{'id': b.pk, 'title': str(b), 'badge': money(b.total)}
                                                                                for b in JobBudget.objects.filter(status='draft').select_related('job')[:10]]}]}


def my_work(request):
    out = []
    if app.any(request, *MGR):
        out.append({'title': 'Transfers to approve', 'kind': 'transfer', 'rows': [{'id': t.pk, 'title': f'{t.number} {t.job.number}', 'badge': money(t.amount)}
                                                                                  for t in BudgetTransfer.objects.filter(status='submitted').select_related('job')[:30]]})
        out.append({'title': 'Budgets to approve', 'kind': 'budget', 'rows': [{'id': b.pk, 'title': str(b), 'badge': money(b.total)}
                                                                            for b in JobBudget.objects.filter(status='draft').select_related('job')[:30]]})
    me = app.my_emp(request)
    if me is not None:
        out.append({'title': 'My jobs', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.number} {j.title}'}
                                                                for j in JobProfile.objects.filter(manager=me).exclude(status='closed')[:30]]})
    return out


app.dashboard, app.my_work, app.daily = dashboard, my_work, S.daily

from zeo.appkit.features import Feature as _F   # noqa: E402

app.features = [
    _F('budget_control', 'Budget control', 'Budgets', 'Purchase requests and orders checked against the job budget by work package and category: '
       'Notify warns and tells the job manager; Block stops the order (a job manager may override it with a reason).', settings=('budget_control', 'tolerance_pct'),
       in_use=lambda: 0),
    _F('budget_transfers', 'Budget transfers', 'Budgets', 'Move budget between work packages and categories with approval; the total stays the same.',
       regs=('transfer',), in_use=lambda: BudgetTransfer.objects.count()),
    _F('line_columns', 'Line columns', 'Estimates', 'Up to 6 price parts (supply, installation, testing …) and 6 information columns on estimate lines, '
       'each part with its revenue account and cost category; margin by part.', regs=('layout',), in_use=lambda: LineLayout.objects.exclude(parts=[]).filter(
           pk__in=Estimate.objects.values('layout_id')).count()),
    _F('measurement', 'Measurement on lines', 'Estimates', 'Nos × length × width × height, or × kg/m to tonnes, gives the quantity of a line.',
       fields={'estline': ('nos', 'length', 'width', 'height', 'kgm')}, in_use=lambda: EstimateLine.objects.exclude(nos=None).count()),
    _F('contracts', 'Contracts above jobs', 'Jobs', 'A contract with the customer above one or more jobs.', regs=('contract', 'contracttype'),
       fields={'job': ('contract',)}, in_use=lambda: Contract.objects.count()),
    _F('hse_links', 'HSE on jobs', 'Links', 'The HSE site of each job, HSE figures on the job, the HSE cost category, open HSE items at close; '
       'later phases: permits on tasks, subcontractor HSE compliance and back-charges, the crew check.', in_use=lambda: JobProfile.objects.exclude(hse_site_id=None).count()),
    _F('property_links', 'Property developments', 'Links', 'A job linked to the Property project, building and unit it builds.',
       fields={'job': ('property_project_id', 'property_building_id', 'property_unit_id')},
       in_use=lambda: JobProfile.objects.exclude(property_project_id=None).count()),
]
app.presets = {k: v for k, v in PRESETS.items()}
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

# later phases register their screens, features and hooks
for _mod in ('phase2', 'phase3', 'phase4', 'phase5', 'phase6', 'phase7', 'phase8'):
    try:
        __import__(f'ZeoJobCost.{_mod}')
    except ImportError as _e:
        if f'ZeoJobCost.{_mod}' not in str(_e):
            raise
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# v1.101.3 the estimate printed as a proposal (Masters › Proposal designs)
from ZeoMasters.proposals import add_to_document as _proposal   # noqa: E402
from .models import EstimatePage   # noqa: E402
_proposal(app, 'estimate', EstimatePage, 'estimate', 'estimate', EST)

# ------------------------------------------------------------------ v1.105.3 guided workflows (the status moved only by typing it in the form)
from zeo.appkit.flows import step as _st, steps as _steps   # noqa: E402
_steps(app, 'contract', [
    _st('activate', 'Activate', 'active', ('draft',), style='primary', fields=(('start_date', 'Start date', 'date', False),)),
    _st('complete', 'Completed', 'completed', ('active',), fields=(('end_date', 'End date', 'date', False),)),
    _st('close', 'Close', 'closed', ('completed', 'active')),
    _st('reopen', 'Back to draft', 'draft', ('active',)),
])
_steps(app, 'backcharge', [
    _st('cancel', 'Cancel', 'cancelled', ('open',), style='danger'),
    _st('reopen', 'Reopen', 'open', ('cancelled',)),
])
