"""v1.67.6 (setup) item 5 – a required setup for every app, like the HR setup guide (1.62.1).

HR has its 15-step setup guide with the "required setup" gate (ZeoAdmin.setup_gate). The other apps could be used the minute
they were activated, without numbering, defaults or masters. Now each of Projects, CRM, Property, Maintenance, Asset
Management, People and HSE has a short wizard (Settings › Apps › Setup), and its transactions (POST / PUT / PATCH on the app's
transaction screens) answer 409 `setup_required` until the wizard is complete – unless the administrator allows them early.
Payroll and HR keep the HR guide (Payroll needs HR).

Steps of every app (a step marked "auto" is ticked by itself when the data is there; the others are confirmed – or skipped
when they can be):
    industry   Industry and starting data   auto: the app's industry pack (pipelines, categories, permit types …) is installed
    numbering  Document numbering           auto: every series of the app exists (Settings › Document numbering, item 4)
    masters    The app's own masters        auto: e.g. Projects – SLA policy and issue categories; CRM – a pipeline;
                                            Property – a building; Maintenance – categories; Asset Management – categories and
                                            locations; HSE – a site; People – a benefit plan
    print      Printed documents            auto: every document of the app has a default design (item 6) – can be skipped
    accounts   Accounts                     confirm: the GL accounts of the app's postings (Property, Asset Management) – can be
                                            skipped (also for the apps without postings)
    people     Who uses the app             auto: a user has a role of the app (or confirm) – can be skipped

Companies already using an app count as complete: the gate is switched on only when an app is activated for the FIRST time
(never set up before) and has no records. State: ZeoApps.CompanyOption 'setup:<app>' {gate_on, allow, steps}.
"""
import json
import re

from django.apps import apps as djapps
from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse
from django.utils import timezone

from .services import tr_ as tr

APPS_WITH_WIZARD = ('projects', 'crm', 'property', 'maintenance', 'assets', 'people', 'hse', 'inventory', 'accounting', 'sales', 'purchase', 'manufacturing', 'garage', 'jobcosting',
                    'pos', 'documents')   # v1.102.0 POS had its masters (store, register, cashier) but no wizard; v1.105.0 Documents (an app of its own)
# v1.102.0 (user request 27 Nov: "based on priority the wizards come one by one") – the apps whose setup comes BEFORE an app's own: opening
# Sales asks the Accounting wizard, then Inventory, then Sales. Only apps that are active and still waiting for their setup are asked, and
# their entries wait too (an app cannot post into an Accounting that is not set up). HR (hrms) is the HR setup guide; Payroll and People use it.
WIZARD_FIRST = {
    'inventory': ('accounting',),
    'sales': ('accounting', 'inventory'),
    'purchase': ('accounting', 'inventory'),
    'manufacturing': ('accounting', 'inventory'),
    'garage': ('accounting', 'inventory'),
    'pos': ('accounting', 'inventory'),
    'jobcosting': ('accounting', 'projects', 'inventory', 'purchase'),
    'property': ('accounting',),
    'assets': ('accounting',),
    'maintenance': ('assets',),
    'people': ('hrms',),
    'payroll': ('hrms',),
}
HR_KEYS = ('hrms', 'payroll')   # their wizard is the HR setup guide
STEPS = [
    # key, title, can skip, auto check
    ('industry', 'Industry and starting data', False),
    ('numbering', 'Document numbering', False),
    ('masters', "The app's own masters", False),
    ('print', 'Printed documents', True),
    ('accounts', 'Accounts (if used)', True),
    ('people', 'Who uses the app', True),
]
MASTERS = {
    # v1.67.24 (pending 225, decision 14 Nov): what a transaction cannot work without – Projects also a customer (contracts,
    # billing and projects are made for one)
    'projects': (['ZeoProjects.SLAPolicy', 'ZeoProjects.IssueCategory', 'ZeoProjects.Customer'], 'SLA policy, issue categories and a customer', '/main-sidebar/zeo-projects/customers'),   # v1.105.4 was …/settings: "Page not found"
    'crm': (['ZeoCRM.Pipeline'], 'a sales pipeline', '/main-sidebar/zeo-crm/r/pipeline'),
    'property': (['ZeoProperty.Building'], 'a building or project with its units', '/main-sidebar/zeo-property/r/building'),
    'maintenance': (['ZeoMaintenance.Category'], 'work-order categories', '/main-sidebar/zeo-maintenance/r/category'),
    'assets': (['ZeoAssets.Category', 'ZeoAssets.Location'], 'asset categories and locations', '/main-sidebar/zeo-assets/r/category'),
    'people': (['ZeoPeople.BenefitPlan'], 'a benefit plan', '/main-sidebar/zeo-people/r/benefit_plan'),   # v1.105.4 the register is benefit_plan
    'hse': (['ZeoHSE.Site'], 'a site', '/main-sidebar/zeo-hse/setup'),
    'inventory': (['ZeoInventory.Warehouse'], 'a warehouse', '/main-sidebar/zeo-inventory/r/warehouse'),   # v1.75.0
    'accounting': (['ZeoLedger.GLAccount'], 'a chart of accounts', '/main-sidebar/zeo-ledger/r/account'),   # v1.76.0
    'sales': (['ZeoSales.Team'], 'a sales team', '/main-sidebar/zeo-sales/r/team'),   # v1.77.0
    'purchase': (['ZeoMasters.Partner'], 'a supplier', '/main-sidebar/zeo-masters/r/partner'),   # v1.78.0
    'manufacturing': (['ZeoMfg.Bom'], 'a bill of materials', '/main-sidebar/zeo-manufacturing/r/bom'),   # v1.79.0
    'garage': (['ZeoGarage.Vehicle'], 'a vehicle', '/main-sidebar/zeo-garage/r/vehicle'),   # v1.83.0
    'jobcosting': (['ZeoJobCost.CostCategory'], 'cost categories', '/main-sidebar/zeo-job-costing/r/category'),   # v1.94.0
    'pos': (['ZeoPOS.Store', 'ZeoPOS.Register', 'ZeoPOS.Cashier'], 'a store, a register and a cashier', '/main-sidebar/zeo-pos/r/store'),   # v1.94.0
    'documents': (['ZeoDocs.DocCategory'], 'document categories', '/main-sidebar/documents?tab=settings'),   # v1.105.0
}
POSTS_TO_ACCOUNTS = ('property', 'assets', 'inventory', 'accounting', 'sales', 'purchase', 'pos', 'manufacturing', 'garage', 'jobcosting')
# v1.105.4 (wizard check, user request 30 Nov "check every app wizard … like a user"): with ZEO Accounting (the built-in ledger) the
# Accounts step said "The app does not post to accounting" for every app – it only knew the external Accounting integration – while
# the apps' settings pointed at accounts missing from the chart (POS over / short and gift cards, Job Costing WIP and contract
# revenue, Sales and Purchase retention, Inventory inter-company …): the first such posting stopped with "The account … is missing".
# Now the step lists every account the app posts to and adds the missing ones to the chart (next to their neighbours, to rename).
MASTER_KINDS = {'inventory': ('warehouse',),   # v1.93.1 register kinds of the MASTERS above that are also numbered series
                'manufacturing': ('bom',), 'garage': ('vehicle',)}   # v1.107.2 (G3) = v1.107.4 F4: the BOM and the vehicle the wizard asks for were refused
                # "Finish the setup first" – a new company could never finish the Manufacturing or Garage setup
ROLE_PREFIX = {'documents': ('manage_dms', 'manage_correspondence'), 'projects': ('zp_',), 'crm': ('crm_',), 'property': ('prop_',), 'maintenance': ('mnt_',), 'assets': ('am_', 'asset'),
               'people': ('ppl_',), 'hse': ('hse_',), 'inventory': ('inv_',), 'accounting': ('gl_',), 'sales': ('sal_',), 'purchase': ('pur_',), 'manufacturing': ('mfg_',), 'garage': ('gar_',), 'pos': ('pos_',), 'jobcosting': ('jc_',)}
SLUG = {'crm': 'zeo-crm', 'property': 'zeo-property', 'maintenance': 'zeo-maintenance', 'assets': 'zeo-assets', 'people': 'zeo-people', 'inventory': 'zeo-inventory', 'accounting': 'zeo-ledger', 'sales': 'zeo-sales', 'purchase': 'zeo-purchase', 'manufacturing': 'zeo-manufacturing', 'garage': 'zeo-garage', 'pos': 'zeo-pos', 'jobcosting': 'zeo-job-costing'}
CACHE = 'zeo:appsetup:{}:{}'


# v1.102.0 the entry registers of the apps whose documents are not in the numbering series (ZeoApps.numbering.SERIES): without them the
# gate of Accounting, Sales, Purchase, Manufacturing, Garage, Job Costing and POS matched no path – their wizards never held an entry back.
# Masters and settings (accounts, taxes, warehouses, BOMs, vehicles, stores, cost categories …) stay open: the wizards ask for them.
TX_KINDS = {
    'accounting': ('entry', 'eline', 'doc', 'dline', 'payment', 'alloc', 'statement', 'bline', 'vat', 'ct', 'writeoff', 'netting', 'deposit', 'pline',
                   'cashcount', 'settlement', 'topup', 'opening', 'assetreval', 'iccharge', 'fcentry', 'loan', 'deposit_fd'),
    'sales': ('order', 'line', 'return', 'delivery', 'tax_invoice', 'tax_invoice_line', 'invoice', 'proforma', 'commission', 'comm_statement', 'credit', 'dunning'),
    'purchase': ('request', 'rfq', 'quote', 'order', 'line', 'return', 'receipt', 'bill', 'tender', 'asn', 'shipment', 'payrun', 'portal_invoice'),
    'manufacturing': ('order', 'material', 'movement', 'timelog', 'piecerun', 'scrap', 'inspection', 'ncr', 'mrprun', 'proposal', 'downtime', 'loss',
                      'reading'),
    'garage': ('job', 'line', 'inspection', 'time', 'appointment'),
    'jobcosting': ('estimate', 'estline', 'estcost', 'job', 'budget', 'bline', 'transfer', 'entry', 'mreq', 'mrline', 'billline', 'claim', 'cline',
                   'retention', 'revenue', 'variation', 'varline', 'advance', 'subcontract', 'sline', 'subcert', 'scline', 'backcharge', 'siteticket',
                   'sitesheet', 'sheetline', 'accrual', 'retainer', 'contract'),
    'pos': ('sale', 'shift', 'cashmove', 'replenish', 'wastage', 'ticket', 'invoicerequest', 'repair'),
}
TX_EXTRA = {'pos': r'|pos/|hub/', 'manufacturing': r'|floor/'}   # the till and the offline hub; the shop floor


def _tx_paths(app):
    """Regex of the app's transaction paths (writes there wait for the setup)."""
    if app == 'projects':
        # v1.107.2 (QA): "amc" also matched amc-types/ and project/api/ also matched stages/ – two Setup masters of Projects, so
        # New AMC type and New project stage were refused with "Finish the setup of Projects first". The words now end at a "/".
        return (r'^/(zeo-projects/api/(tickets|amc|contracts|dev-requests|change-requests|worklogs|projects)/|'
                r'project/api/(projects|tasks|timesheets)/|project-control/api/(timesheets|entries)/)')
    if app == 'hse':
        return r'^/zeo-hse/api/(risks|permits|incidents|inspections|observations|toolbox|actions|audits|r/)'
    if app == 'documents':   # v1.105.0 registering documents and correspondence wait for the setup; categories, folders and settings stay open
        return r'^/zeo-apps/dms/(documents|correspondence)/'
    from .numbering import SERIES
    # v1.93.1: a master the setup asks for (the Inventory warehouse) is not a transaction – the gate refused the very warehouse
    # that completes the "app's own masters" step, so a new company could never finish the Inventory setup
    kinds = [k for k, _l, _p in SERIES.get(app, []) if k not in MASTER_KINDS.get(app, ())]
    kinds += [k for k in TX_KINDS.get(app, ()) if k not in kinds]
    return rf'^/{SLUG[app]}/api/(r/({"|".join(kinds)})/|quotation/|sales-order/{TX_EXTRA.get(app, "")})'


TX = {a: re.compile(_tx_paths(a)) for a in APPS_WITH_WIZARD}


def M(lab):
    return djapps.get_model(lab)


def _opt(app):
    CO = M('ZeoApps.CompanyOption')
    o = CO.objects.filter(key=f'setup:{app}').first()
    return o, (dict(o.value or {}) if o else {})


def _save(app, v):
    CO = M('ZeoApps.CompanyOption')
    CO.objects.update_or_create(key=f'setup:{app}', defaults={'value': v})
    forget(app)


def forget(app=None):
    for a in ([app] if app else APPS_WITH_WIZARD):
        cache.delete(CACHE.format(connection.schema_name, a))


# ------------------------------------------------------------------ the automatic checks
def _auto(app, key):
    from . import services as S
    try:
        if key == 'industry':
            if app == 'hse':
                return bool(M('ZeoHSE.HSESettings').get().packs_installed)
            if app == 'projects':
                return M('ZeoProjects.SLAPolicy').objects.exists()
            if app == 'documents':   # v1.105.0 an industry pack (or the company's own categories) is there
                return M('ZeoDocs.DocCategory').objects.exists()
            return bool(S.kit(app).settings().packs_installed)
        if key == 'numbering':
            from .numbering import missing
            return not missing([app])
        if key == 'masters':
            labels, _t, _l = MASTERS[app]
            return all(M(lab).objects.exists() for lab in labels)
        if key == 'print':
            from PrintTemplates.appdocs import APP_DOCS
            from PrintTemplates.models import PrintDefault
            docs = [d[0] for d in APP_DOCS if d[6] == app]
            return not docs or set(docs) <= set(PrintDefault.objects.filter(branch_id__isnull=True, language='').values_list('doc_type', flat=True))
        if key == 'accounts':   # v1.67.8 (fixes) item 8: the GL mappings are checked (None: nothing to map – skipped with a note)
            st, _note, _miss = accounts_check(app)
            return None if st == 'skip' else st == 'done'
        if key == 'people':
            from AccessControl.access import company_perms
            from django.db.models import Q
            from .services import APP_OF_LABEL
            pre = ROLE_PREFIX.get(app, ())
            # v1.67.19 (walkthrough): a permission of one of the app's models counts too – the Projects roles carry the plain
            # model rights (add_project, view_ticket …), not zp_ ones, so "Who uses the app" never ticked and contracts and
            # projects answered 409 setup_required although every engineer had a Projects role
            q = Q(groups__permissions__content_type__app_label__in=[k for k, v in APP_OF_LABEL.items() if v == app])
            for p_ in pre:
                q |= Q(groups__permissions__codename__startswith=p_)
            users = company_perms().filter(is_superuser=False, profile__is_active=True)
            # v1.105.4 (wizard check): a company with only its administrators (who have every app) – the owner who just made it –
            # had to skip this step in each of the 16 wizards. It ticks itself until the first other user is added.
            # v1.106.13 the cheap question first: with no other user yet the join through groups and permissions (1 s on a server with
            # many companies, twice per app) is not run – Get started took 12 s to appear for a new trading company
            return not users.exists() or users.filter(q).exists()
    except Exception:   # noqa: BLE001
        return False
    return False


def has_accounting():
    """v1.67.8 (fixes) item 8: the company uses the accounting integration – an accounting app is connected, or accounts were
    mapped, or journals were made (an untouched default export set-up is not "accounting")."""
    try:
        AS, AM, JB = M('ZeoAccounting.AccountingSettings'), M('ZeoAccounting.AccountMap'), M('ZeoAccounting.JournalBatch')
    except LookupError:
        return False
    row = AS.objects.order_by('id').first()
    return bool((row is not None and row.connector != 'export') or AM.objects.exists() or JB.objects.exists())


def ledger_on():
    """v1.105.4 the company keeps its books in ZEO Accounting (the built-in ledger)"""
    try:
        from .services import is_active
        return bool(is_active('accounting'))
    except Exception:   # noqa: BLE001
        return False


def _num_code(c):
    return isinstance(c, str) and c.strip().isdigit()


ACCOUNT_NAMES = {   # v1.105.4 the names of the accounts an app adds to the chart (its settings labels read "… to account")
    'sales': {'rebate_account': 'Volume rebates', 'shipping_account': 'Shipping charges recovered', 'retention_account': 'Retention receivable',
              'discount_account': 'Cash discounts allowed', 'commission_expense_account': 'Sales commission', 'commission_payable_account': 'Commissions payable'},
    'purchase': {'rebate_account': 'Supplier rebates', 'variance_account': 'Purchase price variance', 'retention_account': 'Retention payable'},
    'pos': {'over_short_account': 'Cash over / short', 'giftcard_account': 'Gift cards (liability)', 'storecredit_account': 'Store credit (liability)',
            'deposit_account': 'Customer deposits (layaway)', 'tips_account': 'Tips payable', 'staff_meal_account': 'Staff meals',
            'service_charge_account': 'Service charge income', 'rounding_account': 'Cash rounding'},
    'manufacturing': {'absorb_account': 'Production labour and overhead absorbed', 'variance_account': 'Production variances'},
}


def ledger_accounts(app):
    """v1.105.4 [(code, name)] – the accounts the app posts to in ZEO Accounting (its settings, else the standard codes)"""
    out = []
    try:
        if app == 'accounting':
            from ZeoLedger import services as LS
            acc = LS.settings().accounts or {}
            for role, code in LS.ROLE_CODES.items():
                if role not in LS.AUTO_ROLES:   # made by Accounting itself the first time they are needed
                    out.append((acc.get(role) or code, LS.ROLE_LABELS.get(role, role)))
        elif app == 'inventory':
            from ZeoInventory.models import ACCOUNT_ROLES
            names = {r[0]: r[1] for r in ACCOUNT_ROLES}
            for st in M('ZeoInventory.AccountSet').objects.filter(parent__isnull=True):
                for role, code in (st.accounts or {}).items():
                    out.append((code, names.get(role, role)))
        elif app == 'jobcosting':
            from ZeoJobCost.phase2 import JOB_ACCOUNTS
            o = M('ZeoJobCost.JobCostSettings').get()
            for f, (code, name, _g, _ar) in JOB_ACCOUNTS.items():
                out.append((getattr(o, f, '') or code, name))
        elif app in ('sales', 'purchase', 'pos', 'manufacturing'):
            lab = {'sales': 'ZeoSales.SalesSettings', 'purchase': 'ZeoPurchase.PurchaseSettings', 'pos': 'ZeoPOS.POSSettings',
                   'manufacturing': 'ZeoMfg.MfgSettings'}[app]
            Mo = M(lab)
            o = Mo.get() if hasattr(Mo, 'get') else Mo.objects.first()
            for f in Mo._meta.concrete_fields:
                if f.name.endswith('_account') and isinstance(getattr(o, f.name, None), str):
                    nm = ACCOUNT_NAMES.get(app, {}).get(f.name)
                    if not nm:
                        nm = re.sub(r'\s*\((Accounting|GL account)\)|\s*(to )?account\b', '', str(f.verbose_name or f.name), flags=re.I).strip()
                    out.append((getattr(o, f.name), nm[:1].upper() + nm[1:]))
    except Exception:   # noqa: BLE001 – an app without these settings yet
        pass
    seen, res = set(), []
    for code, name in out:
        code = (code or '').strip()
        if _num_code(code) and code not in seen:
            seen.add(code)
            res.append((code, str(name)))
    return res


def ensure_ledger_accounts(app):
    """v1.105.4 the accounts of ledger_accounts(app) that the chart lacks are added – next to the nearest code (its group and heading),
    as Accounting does for its own roles; → (added [(code, name)], headings [(code, name)] that cannot take postings)"""
    from ZeoLedger.models import GLAccount
    from ZeoLedger import services as LS
    want = ledger_accounts(app)
    have = {c: h for c, h in GLAccount.objects.filter(code__in=[c for c, _ in want]).values_list('code', 'is_heading')}
    added, heads = [], []
    for code, name in want:
        if code in have:
            if have[code]:
                heads.append((code, name))
            continue
        try:
            LS._make_role_account(code, name, None)
            added.append((code, name))
        except Exception:   # noqa: BLE001
            pass
    return added, heads


def accounts_check(app):
    """v1.67.8 (fixes) item 8: ('done' | 'open' | 'skip', note, missing) of the Accounts step. Property: every Property account of
    Settings › Accounting integration › Account mapping has a mapped account (else the default code is used – listed as missing);
    Asset Management: every capitalised asset category has its GL accounts (asset, accumulated depreciation, depreciation
    expense, gain / loss on disposal)."""
    if app not in POSTS_TO_ACCOUNTS:
        return 'skip', tr('The app does not post to accounting – nothing to map.'), []
    if ledger_on() and app not in ('property', 'assets'):   # v1.105.4 the books are in ZEO Accounting
        if app == 'garage':
            return 'done', tr('Garage posts through the accounts of Sales and Inventory – they are checked in their wizards.'), []
        added, heads = ensure_ledger_accounts(app)
        n = len(ledger_accounts(app))
        note = tr('The {0} accounts the app posts to are in the chart of accounts (Accounting › Chart of accounts).', n)
        if added:
            note += ' ' + tr('Added now, to rename or move if you like: {0}.', ', '.join(f'{c} {nm}' for c, nm in added))
        if heads:
            return 'open', note, [tr('{0} {1} is a heading – choose a posting account in the settings of the app.', c, nm) for c, nm in heads]
        return 'done', note, []
    if not has_accounting() and not ledger_on():   # v1.105.4 ZEO Accounting counts too (Property and Assets check their own mappings)
        return 'skip', tr('The company has no accounting integration yet (Settings › Accounting integration is not set up) – nothing to '
                          'map now. Once it is set up, this step lists the accounts that are missing.'), []
    missing = []
    if app == 'property':
        from ZeoAccounting.services import PROPERTY_ACCOUNTS
        rows = {r.key: r for r in M('ZeoAccounting.AccountMap').objects.filter(kind='property', department_id__isnull=True,
                                                                                 employee_id__isnull=True, branch_id__isnull=True)}
        for key, label, side, default, _group in PROPERTY_ACCOUNTS:
            r = rows.get(key)
            ok = r is not None and (side == 'credit' or (r.debit_account or '').strip()) and (side == 'debit' or (r.credit_account or '').strip())
            if not ok:
                missing.append(tr('{0} – not mapped (the default {1} would be used)', tr(label), default))
                if ledger_on() and default and str(default).isdigit():   # v1.105.4 the default must exist in ZEO Accounting's chart
                    try:
                        from ZeoLedger.models import GLAccount
                        from ZeoLedger import services as LS
                        if not GLAccount.objects.filter(code=default).exists():
                            LS._make_role_account(str(default), str(label).split(' (')[0], None)
                    except Exception:   # noqa: BLE001
                        pass
    elif app == 'assets':
        if ledger_on():   # v1.106.9 (gap 11): categories left without accounts get the standard ones (disposal 4930 made when missing)
            try:
                from ZeoAssets.services import fill_category_accounts
                fill_category_accounts()
            except Exception:   # noqa: BLE001
                pass
        F = (('gl_asset', 'asset'), ('gl_accumulated', 'accumulated depreciation'), ('gl_expense', 'depreciation expense'),
             ('gl_disposal', 'gain / loss on disposal'))
        for c in M('ZeoAssets.Category').objects.filter(capitalise=True).order_by('code'):
            if hasattr(c, 'is_active') and not c.is_active:
                continue
            gone = [tr(lbl) for f, lbl in F if not (getattr(c, f, '') or '').strip()]
            if gone:
                missing.append(tr('{0}: {1}', c.name, ', '.join(gone)))
    return ('open' if missing else 'done'), '', missing


def steps(app):
    _o, v = _opt(app)
    marks = v.get('steps') or {}
    out = []
    labels, what, link = MASTERS.get(app, ([], '', ''))
    links = {'industry': f'/main-sidebar/settings/apps', 'numbering': '/main-sidebar/settings/document-numbering', 'masters': link,
             # v1.67.8 (fixes) item 8: was /main-sidebar/settings/accounting – an address without a page
             'print': '/main-sidebar/settings/print-templates',
             'accounts': {'property': '/main-sidebar/salary-options/accounting', 'assets': '/main-sidebar/zeo-assets/r/category'}.get(
                 app, '/main-sidebar/zeo-ledger/r/account' if app in POSTS_TO_ACCOUNTS else ''),
             'people': '/main-sidebar/settings/user-grouping-master'}
    hints = {'industry': 'The ready-made setup of the industry (categories, pipelines, permit types …) – from Settings › Apps.',
             'numbering': 'A numbering series for every document of the app.', 'masters': tr('The app needs {0}.', tr(what)),   # v1.102.0 translated here
             'print': 'A default design for every printed document of the app.',
             'accounts': {'property': 'The GL accounts of the Property postings – checked in Settings › Accounting integration › Account mapping.',
                          'assets': 'The GL accounts of every capitalised asset category (asset, depreciation, disposal).'}.get(
                              app, 'The accounts the app posts to are in the chart of accounts.' if app in POSTS_TO_ACCOUNTS else 'The app does not post to accounting.'),
             'people': 'At least one user has a role of the app (Permission groups). While only the administrators use the company (they can use every app), this step is done.'}
    for key, title, can_skip in STEPS:
        auto = _auto(app, key)
        mark = (marks.get(key) or {}).get('status', '')
        status = 'done' if auto else (mark if mark in ('done', 'skipped') else 'open')
        if mark == 'done' and auto is False and key in ('industry', 'numbering', 'masters', 'accounts'):   # v1.67.8 (fixes) + accounts
            status = 'open'   # the data is missing – confirming does not help
        # v1.105.2: the Property accounts step no longer re-opens (and blocks leasing) once journals exist – an account that is not
        # mapped takes the default of the real-estate chart, and a journal with a wrong account is held in Accounting integration
        row = {'key': key, 'title': title, 'can_skip': can_skip, 'auto': auto is not None, 'status': status, 'hint': hints[key],
               'link': links[key]}
        if key == 'accounts':   # v1.67.8 (fixes) item 8: what is missing, or why the step is skipped
            try:
                st, note, missing = accounts_check(app)
            except Exception:   # noqa: BLE001
                st, note, missing = 'open', '', []
            row.update(note=note, missing=missing, auto=True)
            if st == 'skip':
                row['status'] = 'skipped'
                row['link'] = '' if app not in POSTS_TO_ACCOUNTS else links[key]
            elif app == 'property':   # v1.105.2 (A5): never blocks – an account not mapped takes the default of the real-estate chart
                row['status'], row['can_skip'] = ('done' if st == 'done' else 'skipped'), True
        out.append(row)
    if app == 'purchase':   # v1.106.9 (bulk test gap 36): approvals start off (#203) – the choice is shown, it never holds the setup back
        try:
            ps = M('ZeoPurchase.PurchaseSettings')
            ps = ps.get() if hasattr(ps, 'get') else ps.objects.first()
            on = bool(ps and (ps.approval_matrix or ps.approve_amount is not None))
        except Exception:   # noqa: BLE001
            on = False
        out.append({'key': 'approvals', 'title': 'Order approvals', 'can_skip': True, 'auto': True, 'status': 'done' if on else 'skipped',
                    'hint': ('Orders above the approval amount wait for approval.' if on else
                             'No approval amount is set: every purchase order is approved at once. Set one to have larger orders approved.'),
                    'link': '/main-sidebar/zeo-purchase/setup'})
    return out


def state(app, fresh=False, _keep=None):
    """{enforced, allow, blocked, open: [titles], steps}. _keep (a list): receives the steps worked out here (full() uses them)"""
    k = CACHE.format(connection.schema_name, app)
    st = None if fresh else cache.get(k)
    if st is None:
        _o, v = _opt(app)
        from .services import is_active
        on = bool(v.get('gate_on')) and is_active(app)
        if on and app in TX_KINDS and not v.get('v1102'):   # v1.102.0 newly held back: an app already in use counts as set up (once)
            from .industrylock import transactions
            v['v1102'] = True
            if transactions(app):
                v.update(gate_on=False, complete_reason='in use before 1.102.0')
                on = False
            _save(app, v)
        sts = steps(app) if on or fresh else []
        if _keep is not None:
            _keep.extend(sts)
        # v1.106.9 (bulk test gap 2): "Who uses the app" only informs – adding a user without a role of the app (or a role that
        # could not be given) re-opened it and stopped Sales with "Finish the setup of Inventory first" in a working company
        open_ = [s['title'] for s in sts if s['key'] != 'people' and not (s['status'] == 'done' or (s['can_skip'] and s['status'] == 'skipped'))]
        if on and not open_ and sts and not [a for a in before(app) if pending(a)]:   # v1.106.9 a finished setup stays finished (its linked apps too): the gate is switched off once
            v.update(gate_on=False, complete_reason='setup finished', completed_at=timezone.now().isoformat())
            _save(app, v)
            on = False
        # v1.102.0: an early "allow" is no longer given; one given before 1.102.0 is kept (that company works with its records)
        st = {'app': app, 'enforced': on, 'allow': bool(v.get('allow')), 'open': open_, 'blocked': on and bool(open_) and not v.get('allow')}
        cache.set(k, st, 20)
    if 'first' not in st:   # v1.102.0 the linked apps whose setup is not finished (their entries come first)
        st = dict(st, first=[a for a in before(app) if pending(a)])
        if st['first'] and st['enforced']:
            st['blocked'] = True
    if 'first_titles' not in st:   # v1.106.9 (bulk test gap 35): the notice named no step ("…wait until these steps are done: .")
        try:
            from .services import BY_KEY
            st = dict(st, first_titles=[tr('Setup of {0}', tr(BY_KEY[a][2])) for a in st.get('first') or [] if a in BY_KEY])
        except Exception:   # noqa: BLE001
            st = dict(st, first_titles=[])
    return st


def before(app):
    """v1.102.0 the active apps whose wizard comes before the app's own, in priority order (their own linked apps first)."""
    from .services import KEYS, is_active
    seen = []

    def walk(a):
        for b in WIZARD_FIRST.get(a, ()):
            if b not in seen and b != app:
                walk(b)
                try:
                    on = is_active(b)
                except Exception:   # noqa: BLE001
                    on = False
                if on and b not in seen:
                    seen.append(b)
    walk(app)
    return sorted(seen, key=lambda x: KEYS.index(x) if x in KEYS else 99)


def hr_state():
    """the HR setup guide as a wizard: {enforced, blocked, open, done, total, link}"""
    try:
        from ZeoAdmin import setup_gate as GATE
        i = GATE.info(admin=True)
    except Exception:   # noqa: BLE001
        return {'enforced': False, 'blocked': False, 'open': [], 'done': 0, 'total': 0, 'link': '/main-sidebar/settings/setup-guide'}
    return {'enforced': i['enforced'], 'blocked': i['blocked'], 'open': i['open'], 'done': i['total'] - i['count'] if i['enforced'] else i['total'],
            'total': i['total'], 'link': i['link']}


def pending(app):
    """the app's own wizard is still open (its entries wait)"""
    if app in HR_KEYS:
        return hr_state()['blocked']
    if app not in APPS_WITH_WIZARD:
        return False
    try:
        k = CACHE.format(connection.schema_name, app)
        st = cache.get(k)
        if st is None:
            st = state(app)
        return bool(st['enforced'] and st['open'] and not st['allow'])
    except Exception:   # noqa: BLE001
        return False


def wizard(app):
    """v1.102.0 what opens when a user enters an app: the queue of wizards still to do – the linked apps first (priority), then the app's
    own – each with its steps in order; empty when nothing waits."""
    from .services import BY_KEY, is_active
    own = 'hrms' if app in HR_KEYS else app
    out = []
    for a in before(own) + [own]:
        if a in HR_KEYS:
            if not is_active('hrms'):
                continue
            h = hr_state()
            if h['blocked']:
                out.append({'app': 'hrms', 'title': tr('HR and payroll'), 'kind': 'guide', 'open': h['open'], 'done': h['done'], 'total': h['total'],
                            'link': h['link'], 'icon': BY_KEY['hrms'][3]})
            continue
        if a not in APPS_WITH_WIZARD or not is_active(a) or not pending(a):
            continue
        f = full(a)
        sts = f['steps']
        ok = sum(1 for x in sts if x['status'] == 'done' or (x['can_skip'] and x['status'] == 'skipped'))
        out.append({'app': a, 'title': tr(BY_KEY[a][2]), 'kind': 'app', 'steps': sts, 'open': f['open'], 'done': ok, 'total': len(sts),
                    'link': f'/main-sidebar/settings/app-setup/{a}', 'icon': BY_KEY[a][3], 'home': BY_KEY[a][6]})
    return {'app': own, 'title': tr(BY_KEY[own][2]) if own in BY_KEY else own, 'queue': out}


def full(app):
    keep = []
    st = dict(state(app, fresh=True, _keep=keep))
    _o, v = _opt(app)
    # v1.107.10 (QA 10/16 repeat): the steps state() has just worked out – every step's checks ran twice (the Get Started card of
    # every app home: 613 queries, 0.85–1.8 s in a company with data)
    st['steps'] = keep if keep else steps(app)
    st['started'] = v.get('started')
    st['reason'] = v.get('complete_reason') or ''   # v1.107.2 (QA) why the gate is off: set up here, or in use before
    return st


def overview():
    """v1.102.0 Settings › Setup of the apps: every active app in priority order (ERP first, HR last – as the app list) with its wizard."""
    from .services import APPS, is_active
    out = []
    for a in [x[0] for x in APPS]:
        if a in ('payroll', 'people') or not is_active(a):
            continue
        if a == 'hrms':
            h = hr_state()
            row = {'enforced': h['enforced'], 'pending': h['blocked'], 'done': h['done'], 'total': h['total'], 'link': h['link'], 'kind': 'guide',
                   'open': h['open']}
        elif a in APPS_WITH_WIZARD:
            f = full(a)
            sts = f['steps']
            ok = sum(1 for x in sts if x['status'] == 'done' or (x['can_skip'] and x['status'] == 'skipped'))
            row = {'enforced': f['enforced'], 'pending': pending(a), 'done': ok, 'total': len(sts), 'link': f'/main-sidebar/settings/app-setup/{a}',
                   'kind': 'app', 'open': f['open'], 'first': [b for b in before(a) if pending(b)],
                   # v1.107.2 (QA): a wizard finished here switches the gate off – the row said "In use before" instead of "Finished"
                   'used_before': f['reason'].startswith('in use before')}
        else:
            continue
        from .services import BY_KEY
        row.update(app=a, title=tr(BY_KEY[a][2]), icon=BY_KEY[a][3], home=BY_KEY[a][6])
        out.append(row)
    return out


# ------------------------------------------------------------------ switching on, marking, allowing
def on_activate(app, first, user=None):
    """Activation: a first activation of an app without records needs its setup (the gate on); otherwise complete."""
    if app not in APPS_WITH_WIZARD:
        return
    o, v = _opt(app)
    if o is not None:
        forget(app)
        return
    from .industrylock import transactions
    gate = bool(first) and not transactions(app)
    _save(app, {'gate_on': gate, 'allow': False, 'steps': {}, 'started': timezone.now().isoformat(),
                'by': getattr(user, 'pk', None), 'complete_reason': '' if gate else 'in use before 1.67.6'})


def mark(app, key, status, user=None):
    if key not in {k for k, _t, _s in STEPS}:
        raise ValueError(tr('Unknown step.'))
    can_skip = next(s for k, _t, s in STEPS if k == key)
    if status == 'skipped' and not can_skip:
        raise ValueError(tr('This step cannot be skipped.'))
    if status not in ('done', 'skipped', 'open'):
        raise ValueError(tr('Unknown status.'))
    _o, v = _opt(app)
    s = dict(v.get('steps') or {})
    s[key] = {'status': status, 'by': getattr(user, 'pk', None), 'at': timezone.now().isoformat()}
    v['steps'] = s
    _save(app, v)
    return full(app)


def complete(app, reason, user=None):
    """v1.104.0 the setup counts as done without the wizard – for a company whose setup is made by ZEO itself (the demo companies:
    the demo maker sets up every app through its screens). Not an early "allow": real companies still finish the wizard (1.102.0)."""
    _o, v = _opt(app)
    v.update(gate_on=False, complete_reason=reason, completed_by=getattr(user, 'pk', None), completed_at=timezone.now().isoformat())
    _save(app, v)
    forget(app)
    return v


def set_allow(app, on, user=None):
    if on:   # v1.102.0 (user request 27 Nov): no entries without the finished wizard – an early allow is no longer given
        raise ValueError(tr('Entries open when the setup wizard is finished – allowing them earlier is no longer possible.'))
    _o, v = _opt(app)
    v.update(allow=bool(on), allow_by=getattr(user, 'pk', None), allow_at=timezone.now().isoformat())
    _save(app, v)
    return full(app)


def message(app, st):
    from .services import BY_KEY
    t = tr(BY_KEY[app][2])
    if st.get('first'):   # v1.102.0 a linked app first
        names = ', '.join(tr(BY_KEY[a][2]) for a in st['first'] if a in BY_KEY)
        return tr('Finish the setup of {0} first – {1} needs it. The setup wizard opens when you open {1}.', names, t)
    n = len(st['open'])
    names = ', '.join(tr(x) for x in st['open'])
    return tr('Finish the setup of {0} first – {1} step(s) still open ({2}). Settings › Apps › {0} › Setup.', t, n, names)


class AppSetupGateMiddleware:
    """409 setup_required on an app's transaction paths while its first-time setup is open (like the HR gate)."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in ('POST', 'PUT', 'PATCH'):
            schema = getattr(connection, 'schema_name', 'public')
            if schema != 'public':
                for app, rx in TX.items():
                    if rx.match(request.path):
                        try:
                            st = state(app)
                            if st['blocked']:   # v1.106.13 (H15) checked again before refusing: the masters just added (a building, a
                                # warehouse) were seen only after the 20-second cache – the first lease was refused "Finish the setup"
                                forget(app)
                                st = state(app)
                        except Exception:   # noqa: BLE001 – never stop a company because the check failed
                            break
                        if st['blocked']:
                            from ZeoAdmin.setup_gate import _member
                            if _member(request, schema):
                                first = (st.get('first') or [None])[0]
                                body = {'code': 'setup_required', 'app': app, 'detail': message(app, st), 'steps': st['open'],
                                        'first': st.get('first') or [],
                                        'link': '/main-sidebar/settings/setup-guide' if first in HR_KEYS else
                                        f'/main-sidebar/settings/app-setup/{first or app}'}
                                return HttpResponse(json.dumps(body), status=409, content_type='application/json')
                        break
        return self.get_response(request)
