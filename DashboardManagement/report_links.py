"""v1.101.2 drill-down for the reports of Purchase, Sales, Inventory, Manufacturing and Job Costing that list records without a link:
a row opens the bill, the order, the job, the contract, the item or the customer / supplier it is about. Reports that give their own link
(_url) are left as they are."""
import re

from django.db.models import F   # v1.107.2

from django.apps import apps

APPS = {'pur-': 'purchase', 'sal-': 'sales', 'inv-': 'inventory', 'mfg-': 'mfg', 'jc-': 'jobcost'}
# column → what it names (the first column of a row that names something gets the link)
ORDER = ('bill', 'order', 'job', 'contract', 'item', 'component', 'supplier', 'customer', 'what')


def _m(label):
    try:
        return apps.get_model(*label.split('.'))
    except LookupError:
        return None


def _first(v):
    return str(v or '').strip().split(' ')[0]


class _Finder:
    def __init__(self, app):
        self.app, self.cache = app, {}

    def _get(self, what, key, fn):
        k = (what, key)
        if k not in self.cache:
            try:
                self.cache[k] = fn()
            except Exception:   # noqa: BLE001 – an app that is not installed
                self.cache[k] = None
        return self.cache[k]

    def url(self, col, v):
        if v in (None, ''):
            return None
        t = _first(v)
        if col == 'bill':
            D = _m('ZeoLedger.Document')
            pk = self._get('bill', t, lambda: D.objects.filter(number=t).order_by('pk').values_list('pk', flat=True).first()) if D else None
            return f'/main-sidebar/zeo-ledger/r/doc/{pk}' if pk else None
        if col == 'order':
            model, slug = {'purchase': ('ZeoPurchase.Order', 'zeo-purchase'), 'sales': ('ZeoSales.Order', 'zeo-sales'),
                           'mfg': ('ZeoMfg.ProductionOrder', 'zeo-manufacturing')}.get(self.app, (None, None))
            M = _m(model) if model else None
            pk = self._get('order', t, lambda: M.objects.filter(number=t).order_by('pk').values_list('pk', flat=True).first()) if M else None
            return f'/main-sidebar/{slug}/r/order/{pk}' if pk else None
        if col == 'job':
            M = _m('ZeoJobCost.JobProfile')
            pk = self._get('job', t, lambda: M.objects.filter(number=t).order_by('pk').values_list('pk', flat=True).first()) if M else None
            return f'/main-sidebar/zeo-job-costing/r/job/{pk}' if pk else None
        if col == 'contract':
            M = _m('ZeoJobCost.Contract')
            pk = self._get('contract', t, lambda: M.objects.filter(number=t).order_by('pk').values_list('pk', flat=True).first()) if M else None
            return f'/main-sidebar/zeo-job-costing/r/contract/{pk}' if pk else None
        if col in ('item', 'component'):
            M = _m('ZeoMasters.Product')
            pk = self._get('item', t, lambda: M.objects.filter(code=t).order_by('pk').values_list('pk', flat=True).first()) if M else None
            return f'/main-sidebar/zeo-masters/r/item/{pk}' if pk else None
        if col in ('supplier', 'customer', 'what'):
            M = _m('ZeoMasters.Partner')
            name = re.sub(r'\s*\((BP|CUS|SUP)-\d+\)\s*$', '', str(v)).strip()
            pk = self._get('partner', name, lambda: M.objects.filter(name=name).order_by(F('parent_id').asc(nulls_first=True), 'pk').values_list('pk', flat=True).first()) if M else None
            return f'/main-sidebar/zeo-masters/r/partner/{pk}' if pk else None
        return None


def add_links(key, rows):
    app = next((a for p, a in APPS.items() if key.startswith(p)), None)
    if app is None or not rows or not isinstance(rows[0], dict):
        return rows
    if any(isinstance(r, dict) and r.get('_url') for r in rows[:50]):
        return rows
    f = _Finder(app)
    cols = [c for c in ORDER if any(isinstance(r, dict) and r.get(c) not in (None, '') for r in rows[:50])]
    if not cols:
        return rows
    for r in rows:
        if not isinstance(r, dict) or r.get('_url'):
            continue
        for c in cols:
            u = f.url(c, r.get(c))
            if u:
                r['_url'] = u
                break
    return rows
