"""v1.102.0 – activation that guides: companion apps, industry bundles, the history of an app activated later, and what deactivating
an app leaves behind.

RECOMMENDS   app → the apps that complete it (not needed – DEPENDS is what is needed): offered with a tick when the app is activated
BUNDLES      the apps of a kind of business, ticked together on the new-company form (Settings › Companies › New)
history()    an app activated later finds work done before it: Accounting finds POS shifts closed but never posted – "start from today"
             leaves them, "from <date>" posts the ones from that date
impact()     what deactivating an app leaves: documents waiting to be posted or sent (deactivation is refused until they are done) and open
             documents (said, not refused)
"""
import logging

log = logging.getLogger(__name__)

RECOMMENDS = {
    'sales': [('inventory', 'Deliveries take the stock out and the cost of sales is known.'), ('accounting', 'Tax invoices post to the ledger; customer balances and credit control.')],
    'purchase': [('inventory', 'Receipts put the stock in at the order price.'), ('accounting', 'Supplier bills post with the three-way match; supplier balances.')],
    'inventory': [('purchase', 'Orders and receipts from suppliers.'), ('sales', 'Orders and deliveries to customers.'), ('accounting', 'Stock journals and the closing stock JV.')],
    'accounting': [('sales', 'Quotations, orders and tax invoices.'), ('purchase', 'Orders and supplier bills.')],
    'manufacturing': [('purchase', 'Materials short for production are ordered.'), ('sales', 'Orders made to order.'), ('accounting', 'Production costs and variances in the ledger.')],
    'garage': [('inventory', 'Parts from stock.'), ('purchase', 'Parts not in stock are requested.'), ('accounting', 'Invoices and insurance claims in the ledger.')],
    'pos': [('accounting', 'Each closed shift posts its sales, takings and over / short.'), ('sales', 'Credit sales and invoices for account customers.'), ('crm', 'Loyalty members are CRM contacts.')],
    'jobcosting': [('purchase', 'Orders and bills charged to the job.'), ('inventory', 'Materials issued to site.'), ('accounting', 'Job revenue, WIP and retention in the ledger.')],
    'crm': [('sales', 'A won quotation becomes a sales order.')],
    'property': [('accounting', 'Rent bills, receipts and cheques in the ledger.'), ('maintenance', 'Tenant requests become work orders.'), ('crm', 'Leads for units to let or sell.')],
    'maintenance': [('assets', 'Work orders on the asset register.'), ('purchase', 'Spare parts and contractors ordered.')],
    'assets': [('accounting', 'Depreciation and disposals post to the ledger.'), ('maintenance', 'Preventive plans and work orders.')],
    'hrms': [('payroll', 'Salaries, WPS and end of service.')],
    'payroll': [('accounting', 'The payroll journal posts to the ledger.')],
    'projects': [('hrms', 'Team members and timesheets.')],
    'hse': [('hrms', 'Training, attendance hours and sick leave for the safety figures.')],
}

BUNDLES = [   # code, label, apps, what
    ('trading', 'Trading and distribution', ('sales', 'purchase', 'inventory', 'accounting', 'crm'), 'Buy, stock, sell, invoice'),
    ('retail', 'Retail shop', ('pos', 'inventory', 'purchase', 'accounting'), 'Tills, stock, suppliers, ledger'),
    ('restaurant', 'Restaurant and café', ('pos', 'inventory', 'purchase', 'accounting'), 'Tables, kitchen, recipes, stock'),
    ('manufacturing', 'Manufacturing', ('manufacturing', 'inventory', 'purchase', 'sales', 'accounting'), 'Bills of materials, production, costing'),
    ('construction', 'Construction and contracting', ('projects', 'jobcosting', 'purchase', 'inventory', 'accounting', 'hse'), 'Estimates, jobs, budgets, site'),
    ('property', 'Real estate', ('property', 'maintenance', 'crm', 'accounting'), 'Units, leases, billing, requests'),
    ('garage', 'Garage and workshop', ('garage', 'inventory', 'purchase', 'accounting'), 'Job cards, parts, invoices'),
    ('services', 'Services and consulting', ('crm', 'sales', 'projects', 'accounting'), 'Leads, quotations, projects, invoices'),
    ('clinic', 'Clinic and healthcare', ('pos', 'inventory', 'purchase', 'accounting', 'crm'), 'Counter, pharmacy stock, suppliers'),
    ('hr', 'HR and payroll only', ('hrms', 'payroll'), 'People, leave, attendance, salaries'),
    ('documents', 'Document management only', ('documents',), 'Folders, versions, approvals, expiry, correspondence'),   # v1.105.0
]


def recommends(key, active):
    from .services import BY_KEY, installed
    return [{'key': k, 'title': BY_KEY[k][2], 'why': why} for k, why in RECOMMENDS.get(key, []) if k in BY_KEY and k not in active and installed(k)]


def bundles():
    from .services import BY_KEY, installed
    return [{'code': c, 'label': lb, 'what': w, 'apps': [k for k in keys if k in BY_KEY and installed(k)], 'titles': [BY_KEY[k][2] for k in keys if k in BY_KEY]}
            for c, lb, keys, w in BUNDLES]


# ------------------------------------------------------------------ the history of an app activated later
def _pos_unposted(since=None):
    from ZeoPOS.models import Shift
    qs = Shift.objects.filter(status='closed')
    if since:
        qs = qs.filter(business_date__gte=since)
    return qs


HISTORY = {   # app activated → [(key, what, the queryset fn(since), the posting fn(obj, user), the app it comes from)]
    'accounting': [('pos_shifts', 'POS shifts closed but not posted to Accounting', _pos_unposted, 'pos')],
}


def history(key, since=None):
    from .services import is_active
    out = []
    for k, what, qs, src in HISTORY.get(key, []):
        if not is_active(src):
            continue
        try:
            q = qs(since)
            n = q.count()
            first = q.order_by('business_date').values_list('business_date', flat=True).first() if n else None
        except Exception:   # noqa: BLE001
            log.exception('history %s', k)
            continue
        if n:
            out.append({'key': k, 'what': what, 'count': n, 'first': first.isoformat() if first else None})
    return out


def catch_up(key, since, user=None):
    """post the work done before the app was activated, from `since` – each document in its own transaction (a failure stops nothing else)"""
    from django.db import transaction
    done, failed = 0, []
    for k, what, qs, src in HISTORY.get(key, []):
        if k == 'pos_shifts':
            from ZeoPOS import services as PS
            for sh in qs(since).order_by('business_date', 'pk'):
                try:
                    with transaction.atomic():
                        PS.post_shift(sh, user)
                    done += 1
                except Exception as e:   # noqa: BLE001
                    failed.append({'what': f'Shift {sh.number}', 'why': getattr(e, 'message', None) or str(e)[:200]})
    return {'posted': done, 'failed': failed[:50]}


# ------------------------------------------------------------------ what deactivating leaves behind
def _count(label, flt=None, exclude=None):
    from django.apps import apps
    try:
        m = apps.get_model(*label.split('.'))
        qs = m.objects.filter(**(flt or {}))
        if exclude:
            qs = qs.exclude(**exclude)
        return qs.count()
    except Exception:   # noqa: BLE001
        return 0


OPEN = {   # app → [(what, model, filter)] – said when it is switched off
    'pos': [('open shifts', 'ZeoPOS.Shift', {'status': 'open'}), ('parked bills', 'ZeoPOS.Sale', {'status': 'parked'})],
    'sales': [('confirmed orders not delivered', 'ZeoSales.Order', {'status__in': ('confirmed', 'part_delivered')}),
              ('orders waiting for the sales manager or on hold', 'ZeoSales.Order', {'status__in': ('approval', 'hold', 'credit')})],   # v1.106.13
    'purchase': [('orders waiting for goods', 'ZeoPurchase.Order', {'status__in': ('approved', 'sent', 'part_received')}),
                 ('orders waiting for approval', 'ZeoPurchase.Order', {'status': 'approval'}),   # v1.106.13 (QA 13) not said before
                 ('requests not ordered', 'ZeoPurchase.Request', {'status__in': ('submitted', 'approved')})],
    'inventory': [('draft stock documents', 'ZeoInventory.StockDoc', {'status': 'draft'})],
    'accounting': [('draft journal entries', 'ZeoLedger.Entry', {'status': 'draft'}), ('draft invoices and bills', 'ZeoLedger.Document', {'status': 'draft'})],
    'manufacturing': [('production orders in progress', 'ZeoMfg.ProductionOrder', {'status__in': ('released', 'in_progress')})],
    'garage': [('job cards in the workshop', 'ZeoGarage.Job', {'status__in': ('approved', 'in_progress', 'parts', 'hold', 'qc', 'ready')})],
    'maintenance': [('open work orders', 'ZeoMaintenance.WorkOrder', {'status__in': ('new', 'assigned', 'in_progress', 'on_hold')})],
    'jobcosting': [('active jobs', 'ZeoJobCost.JobProfile', {'status': 'active'})],
}


def impact(key):
    from .services import is_active
    waiting, open_ = [], []
    if key == 'pos' and is_active('accounting'):
        n = _count('ZeoPOS.Shift', {'status': 'closed'})
        if n:
            waiting.append({'what': 'POS shifts closed but not posted to Accounting', 'count': n, 'fix': 'POS › Shifts › Post to Accounting'})
    if key == 'accounting' and is_active('pos'):
        n = _count('ZeoPOS.Shift', {'status': 'closed'})
        if n:
            waiting.append({'what': 'POS shifts closed but not posted to Accounting', 'count': n, 'fix': 'POS › Shifts › Post to Accounting'})
    try:   # v1.102.0 documents of the app waiting in the Integrations outbox
        from ZeoConnect.models import Link
        from ZeoConnect.specs import SPECS
        docs = [s.key for s in SPECS if s.app == key]
        n = Link.objects.filter(doc__in=docs, direction='out', state__in=('queued', 'sending', 'failed')).count() if docs else 0
        if n:
            waiting.append({'what': 'documents waiting to be sent to another system', 'count': n, 'fix': 'Settings › Integrations › Outbox'})
    except Exception:   # noqa: BLE001
        pass
    for what, label, flt in OPEN.get(key, []):
        n = _count(label, flt)
        if n:
            open_.append({'what': what, 'count': n})
    return {'waiting': waiting, 'open': open_, 'refused': bool(waiting)}


def features_all(key, user=None):
    """'Everything on' at activation: every feature of the app switched on (the standard ones are on already – "Basics only")"""
    from .services import kit, BY_KEY
    import importlib.util
    try:   # v1.106.13 (QA 13) Projects, HSE and Documents have no feature list: "Everything on" logged an error (no ZeoProjects.app)
        if key not in BY_KEY or importlib.util.find_spec(f'{BY_KEY[key][1]}.app') is None:
            return 0
    except (ImportError, ValueError):
        return 0
    try:
        a = kit(key)
        fs = getattr(a, 'features', None)
        if not fs:
            return 0
        from zeo.appkit import features as FT
        FT.save(a, {f.key: True for f in fs}, user)
        return len(fs)
    except Exception:   # noqa: BLE001
        log.exception('features of %s', key)
        return 0
