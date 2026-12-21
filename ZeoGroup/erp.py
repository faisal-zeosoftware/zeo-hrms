"""v1.106.0 – the group's ERP: finance view, documents of every company, master data and set-up copies, inter-company netting and
settlement, asset transfers, employee cost recharges, group approval rules and access to many companies at once.

Every function reads or writes company by company (schema_context); the group is the one of ZeoGroup.scope (the companies of a cloud
account with group features, or every company of a server of its own).
"""
import datetime as dt
import logging
from collections import defaultdict
from decimal import Decimal

from django.apps import apps as djapps
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Q, Sum
from django_tenants.utils import schema_context

from zeo.tz import today as _today

log = logging.getLogger(__name__)
D0 = Decimal(0)


def _tr(t, *a):
    from Translations.i18n import tr
    return tr(t, *a)


def r2(x):
    return Decimal(x or 0).quantize(Decimal('0.01'), rounding='ROUND_HALF_UP')


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def app_on(key):
    try:
        from ZeoApps.services import is_active
        return bool(is_active(key))
    except Exception:   # noqa: BLE001
        return False


def _company(group, schema):
    from .scope import company_in
    return company_in(group, schema)


def _log(group, kind, text, payload=None, result=None, ok=True, by=None):
    from .models import GroupAction
    return GroupAction.objects.create(key=group['key'], kind=kind, text=text[:300], payload=payload or {}, result=result or {}, ok=ok,
                                      by=by if getattr(by, 'pk', None) else None)


def actions(group, kind=None, limit=100):
    from .models import GroupAction
    qs = GroupAction.objects.filter(key=group['key'])
    if kind:
        qs = qs.filter(kind=kind)
    return [{'id': a.pk, 'kind': a.kind, 'text': a.text, 'ok': a.ok, 'result': a.result, 'by': getattr(a.by, 'email', '') if a.by_id else '',
             'at': a.at.isoformat()} for a in qs[:limit]]


# ================================================================== 1. finance view
FIN_KEYS = ['cash_bank', 'receivables', 'payables', 'stock', 'revenue_month', 'revenue_year', 'profit_year', 'open_sales', 'open_purchases']


def company_finance(comp, fresh=False, f=None):
    from .filters import Filters
    f = f or Filters()   # v1.106.2 balances at the end of the period, revenue of the period, year to date to its end
    key = f'zeo:group:fin:{comp.schema_name}:{f.key()}'
    if not fresh:
        hit = cache.get(key)
        if hit:
            return dict(hit, cached=True)
    from .consolidation import company_currency
    today = f.as_at
    m0, m1, y0 = f.d0, min(f.d1, f.today), f.year_start
    out = {'company': comp.name, 'schema_name': comp.schema_name, 'company_id': comp.id, 'currency': company_currency(comp), 'error': '',
           'accounting': False, **{k: 0.0 for k in FIN_KEYS}, 'open_sales_n': 0, 'open_purchases_n': 0}
    try:
        with schema_context(comp.schema_name):
            if app_on('accounting'):
                from ZeoLedger import services as LS
                out['accounting'] = True
                out['currency'] = LS.base_currency() or out['currency']
                by = {r['account__group']: r2((r['d'] or 0) - (r['c'] or 0))
                      for r in LS.lines(None, today).values('account__group').annotate(d=Sum('debit'), c=Sum('credit'))}
                out['cash_bank'] = _num(by.get('cash', D0) + by.get('bank', D0))
                out['receivables'] = _num(by.get('receivable', D0))
                out['payables'] = _num(-by.get('payable', D0))
                out['stock'] = _num(by.get('inventory', D0))

                def rev(d0):
                    a = LS.lines(d0, m1 if d0 == m0 else today).filter(account__group='revenue').aggregate(d=Sum('debit'), c=Sum('credit'))
                    return _num(r2((a['c'] or 0) - (a['d'] or 0)))
                out['revenue_month'], out['revenue_year'] = rev(m0), rev(y0)
                a = LS.lines(y0, today).filter(account__type__in=('income', 'expense')).aggregate(d=Sum('debit'), c=Sum('credit'))
                out['profit_year'] = _num(r2((a['c'] or 0) - (a['d'] or 0)))
            if app_on('sales'):
                from ZeoSales.models import Order as SO
                q = SO.objects.filter(status__in=('confirmed', 'part_delivered', 'delivered'))
                out['open_sales_n'] = q.count()
                out['open_sales'] = _num(sum((Decimal(o.total or 0) - Decimal(o.invoiced or 0) for o in q.only('total', 'invoiced')), D0))
            if app_on('purchase'):
                from ZeoPurchase.models import Order as PO
                q = PO.objects.filter(status__in=('approved', 'sent', 'part_received', 'received'))
                out['open_purchases_n'] = q.count()
                out['open_purchases'] = _num(sum((Decimal(o.total or 0) - Decimal(o.billed or 0) for o in q.only('total', 'billed')), D0))
    except Exception as e:   # noqa: BLE001
        log.exception('group finance of %s', comp.schema_name)
        out['error'] = str(e)[:200]
    cache.set(key, out, 300)
    return out


def finance(group, fresh=False, currency=None, f=None):
    """per company and the group total in the group's reporting currency (entered rates, else the Gulf pegs)"""
    from .consolidation import Rates, reporting_currency
    from .filters import Filters
    f = f or Filters()
    all_comps = group['companies']
    group = f.pick(group)
    to = (currency or f.currency or reporting_currency(group['key'])).upper()
    rates = Rates(group['key'])
    month = f.as_at.replace(day=1)
    rows, total, missing = [], {k: 0.0 for k in FIN_KEYS}, []
    for comp in group['companies']:
        r = company_finance(comp, fresh, f)
        rate, how = rates.find(r['currency'], to, month)
        r['rate'], r['rate_how'] = (float(rate) if rate is not None else None), how
        if rate is None:
            missing.append(r['currency'])
        else:
            for k in FIN_KEYS:
                r[k + '_rc'] = round(r[k] * float(rate), 2)
                total[k] = round(total[k] + r[k + '_rc'], 2)
        rows.append(r)
    dflt = f.default_period
    return {'currency': to, 'companies': rows, 'total': total, 'missing_rates': sorted(set(missing)), 'keys': FIN_KEYS,
            'filters': f.as_json(), 'options': {'companies': [{'schema_name': c.schema_name, 'name': c.name} for c in all_comps]},
            'labels': {'cash_bank': 'Cash and bank', 'receivables': 'Receivables', 'payables': 'Payables', 'stock': 'Stock value',
                       'revenue_month': 'Revenue this month' if dflt else 'Revenue in the period',
                       'revenue_year': 'Revenue this year' if dflt else 'Revenue, year to date',
                       'profit_year': 'Profit this year' if dflt else 'Profit, year to date',
                       'open_sales': 'Open sales orders (to invoice)', 'open_purchases': 'Open purchase orders (to bill)'}}


# ================================================================== 6. documents of every company in one list
DOC_KINDS = {
    'sales_orders': ('sales', 'ZeoSales', 'Order', 'Sales orders'),
    'invoices': ('sales', 'ZeoSales', 'Invoice', 'Customer invoices'),
    'purchase_orders': ('purchase', 'ZeoPurchase', 'Order', 'Purchase orders'),
    'bills': ('purchase', 'ZeoPurchase', 'Bill', 'Supplier bills'),
}


def documents(group, kind, date_from=None, date_to=None, status='', q=''):
    if kind not in DOC_KINDS:
        raise ValueError(_tr('Choose sales orders, customer invoices, purchase orders or supplier bills.'))
    app_key, label, model, title = DOC_KINDS[kind]
    rows, missing = [], []
    for comp in group['companies']:
        try:
            with schema_context(comp.schema_name):
                if not app_on(app_key):
                    missing.append(comp.name)
                    continue
                M = djapps.get_model(label, model)
                qs = M.objects.all()
                if date_from:
                    qs = qs.filter(date__gte=date_from)
                if date_to:
                    qs = qs.filter(date__lte=date_to)
                if kind in ('sales_orders', 'purchase_orders'):
                    if status:
                        qs = qs.filter(status=status)
                    else:
                        qs = qs.exclude(status__in=('quote', 'sent', 'lost', 'merged')) if kind == 'sales_orders' else qs
                    party = 'partner' if kind == 'sales_orders' else 'supplier'
                    qs = qs.select_related(party)
                    if q:
                        qs = qs.filter(Q(number__icontains=q) | Q(**{f'{party}__name__icontains': q}))
                    for o in qs.order_by('-date', '-id')[:300]:
                        p = getattr(o, party)
                        rows.append({'company': comp.name, 'schema': comp.schema_name, 'number': o.number, 'date': o.date.isoformat(), 'party': str(p),
                                     'status': o.get_status_display(), 'status_key': o.status, 'currency': o.currency, 'net': _num(o.net),
                                     'total': _num(o.total), 'done': _num(getattr(o, 'invoiced', None) if kind == 'sales_orders' else o.billed)})
                else:
                    qs = qs.select_related('order', 'order__partner' if kind == 'invoices' else 'order__supplier')
                    if q:
                        party = 'order__partner__name' if kind == 'invoices' else 'order__supplier__name'
                        qs = qs.filter(Q(doc_number__icontains=q) | Q(order__number__icontains=q) | Q(**{f'{party}__icontains': q}))
                    for d in qs.order_by('-date', '-id')[:300]:
                        p = d.order.partner if kind == 'invoices' else d.order.supplier
                        rows.append({'company': comp.name, 'schema': comp.schema_name, 'number': d.doc_number or getattr(d, 'supplier_ref', ''),
                                     'date': d.date.isoformat(), 'party': str(p), 'order': d.order.number, 'status': d.get_kind_display(),
                                     'status_key': d.kind, 'currency': d.order.currency, 'total': _num(d.total)})
        except Exception as e:   # noqa: BLE001
            log.exception('group documents %s', comp.schema_name)
            missing.append(f'{comp.name} ({str(e)[:80]})')
    rows.sort(key=lambda r: (r['date'], r['number']), reverse=True)
    return {'kind': kind, 'title': title, 'rows': rows[:1000], 'not_used_in': missing}


# ================================================================== 3 + 4. master data and set-up copied between companies
# kind: (app key, label, model, natural key, title, order). Foreign keys are found in the target by the same natural key (FK_KEYS);
# a foreign key that cannot be found is left empty (or the record is skipped when it is required).
COPY_KINDS = [
    # master data (3)
    ('uoms', 'products', 'ZeoMasters', 'UOM', ('code',), 'Units of measure', 'masters'),
    ('tax_codes', 'products', 'ZeoMasters', 'TaxCode', ('code',), 'Tax codes (items)', 'masters'),
    ('payment_terms', 'products', 'ZeoMasters', 'PaymentTerm', ('code',), 'Payment terms', 'masters'),
    ('categories', 'products', 'ZeoMasters', 'ProductCategory', ('code',), 'Item categories', 'masters'),
    ('items', 'products', 'ZeoMasters', 'Product', ('code',), 'Items', 'masters'),
    ('partners', 'products', 'ZeoMasters', 'Partner', ('name',), 'Customers and suppliers', 'masters'),
    ('price_books', 'products', 'ZeoMasters', 'PriceBook', ('code',), 'Price lists (with their prices)', 'masters'),
    # set-up (4)
    ('accounts', 'accounting', 'ZeoLedger', 'GLAccount', ('code',), 'Chart of accounts', 'setup'),
    ('taxes', 'accounting', 'ZeoLedger', 'Tax', ('code',), 'VAT / taxes (Accounting)', 'setup'),
    ('warehouses', 'inventory', 'ZeoInventory', 'Warehouse', ('code',), 'Warehouses', 'setup'),
    ('asset_categories', 'assets', 'ZeoAssets', 'Category', ('code',), 'Asset categories', 'setup'),
    ('po_rules', 'purchase', 'ZeoPurchase', 'ApprovalRule', ('name',), 'Purchase approval rules', 'setup'),
]
KIND = {k[0]: k for k in COPY_KINDS}
FK_KEYS = {('ZeoMasters', 'UOM'): 'code', ('ZeoMasters', 'TaxCode'): 'code', ('ZeoMasters', 'PaymentTerm'): 'code',
           ('ZeoMasters', 'ProductCategory'): 'code', ('ZeoMasters', 'Product'): 'code', ('ZeoMasters', 'Partner'): 'name',
           ('ZeoLedger', 'GLAccount'): 'code', ('ZeoLedger', 'Tax'): 'code', ('ZeoAssets', 'Category'): 'code'}
SKIP = {'id', 'created_at', 'updated_at', 'number', 'used_in', 'apps_text', 'roles_text'}   # numbers are given by each company


def copy_kinds():
    return [{'key': k[0], 'title': k[5], 'section': k[6]} for k in COPY_KINDS]


def _fields(M):
    return [f for f in M._meta.concrete_fields if f.name not in SKIP and not f.primary_key]


def _read(kind):
    _, app_key, label, model, nat, _, _ = KIND[kind]
    M = djapps.get_model(label, model)
    rows = []
    for o in M.objects.all().order_by('pk'):
        d = {}
        for f in _fields(M):
            v = getattr(o, f.attname)
            if f.is_relation:
                rel = f.related_model
                fk = FK_KEYS.get((rel._meta.app_label, rel.__name__))
                if rel is M:
                    fk = nat[0]
                if fk and v is not None:
                    tgt = rel.objects.filter(pk=v).values_list(fk, flat=True).first()
                    d[f.name] = ('@fk', rel._meta.app_label, rel.__name__, fk, tgt)
                else:
                    d[f.name] = ('@fk', None, None, None, None)
            else:
                d[f.name] = v
        if kind == 'price_books':
            d['@items'] = [{'product': i.product.code, 'min_qty': i.min_qty, 'price': i.price} for i in o.items.select_related('product')] \
                if hasattr(o, 'items') else []
        rows.append(d)
    return rows


def _write(kind, rows, overwrite):
    _, app_key, label, model, nat, _, _ = KIND[kind]
    M = djapps.get_model(label, model)
    made = changed = kept = skipped = 0
    problems = []
    later = []   # self references set after every record is there (account headings, category parents)
    for d in rows:
        keyval = {k: d[k] for k in nat}
        if not all(keyval.values()):
            skipped += 1
            continue
        look = {f'{k}__iexact': v for k, v in keyval.items()} if nat == ('name',) else keyval
        o = M.objects.filter(**look).first()
        if o is not None and not overwrite:
            kept += 1
            continue
        vals, required_missing = {}, None
        for f in _fields(M):
            if f.name not in d:
                continue
            v = d[f.name]
            if isinstance(v, tuple) and v and v[0] == '@fk':
                _, app_l, mdl, fk, tgt = v
                if mdl is None or tgt is None:
                    vals[f.attname] = None
                    if not f.null:
                        required_missing = f.verbose_name
                    continue
                if (app_l, mdl) == (label, model):
                    later.append((keyval, f.attname, fk, tgt))
                    vals[f.attname] = None
                    continue
                rel = djapps.get_model(app_l, mdl)
                look2 = {f'{fk}__iexact': tgt} if fk == 'name' else {fk: tgt}
                vals[f.attname] = rel.objects.filter(**look2).values_list('pk', flat=True).first()
                if vals[f.attname] is None and not f.null:
                    required_missing = f'{f.verbose_name} {tgt}'
            else:
                vals[f.attname] = v
        if required_missing:
            skipped += 1
            problems.append(f'{list(keyval.values())[0]}: {required_missing} is not in this company')
            continue
        try:
            with transaction.atomic():
                if o is None:
                    o = M(**vals)
                    _number(kind, o)
                    o.save()
                    made += 1
                else:
                    for k, v in vals.items():
                        if k in [f'{x}' for x in nat]:
                            continue
                        if v is None and getattr(o, k) is not None and k.endswith('_id'):
                            continue   # a link this company has and the source has not: kept
                        setattr(o, k, v)
                    o.save()
                    changed += 1
                if kind == 'price_books' and d.get('@items') is not None and hasattr(o, 'items'):
                    from ZeoMasters.models import Product, PriceBookItem
                    for it in d['@items']:
                        p = Product.objects.filter(code=it['product']).first()
                        if p is None:
                            continue
                        PriceBookItem.objects.update_or_create(price_book=o, product=p, min_qty=it['min_qty'], defaults={'price': it['price']})
        except Exception as e:   # noqa: BLE001
            skipped += 1
            problems.append(f'{list(keyval.values())[0]}: {str(e)[:120]}')
    for keyval, attname, fk, tgt in later:
        o = M.objects.filter(**keyval).first()
        p = M.objects.filter(**{fk: tgt}).values_list('pk', flat=True).first()
        if o is not None and p is not None and getattr(o, attname) != p:
            M.objects.filter(pk=o.pk).update(**{attname: p})
    return {'made': made, 'changed': changed, 'kept': kept, 'skipped': skipped, 'problems': problems[:30]}


def _number(kind, o):
    """a record that the target company numbers itself (items ITM…, partners BP…)"""
    if not hasattr(o, 'number') or getattr(o, 'number', ''):
        return
    from ZeoMasters.app import app as MA
    if kind == 'items':
        o.number = MA.next_number('item', 'ITM')
    elif kind == 'partners':
        from ZeoMasters import partners as PT
        o.number = PT.next_number()


def _account_taxes(rows):
    """after the taxes are there: the accounts' default tax (accounts are copied before the taxes)"""
    from ZeoLedger.models import GLAccount, Tax
    n = 0
    for d in rows:
        v = d.get('tax')
        if isinstance(v, tuple) and v[4]:
            t = Tax.objects.filter(code=v[4]).first()
            if t is not None:
                n += GLAccount.objects.filter(code=d['code'], tax__isnull=True).update(tax=t)
    return n


def copy_data(group, user, source_schema, targets, kinds, overwrite=False):
    """copy master data / set-up from one company to others. Add missing only (default) never changes what a company has; Update also
    brings the source's values to records with the same code."""
    src = _company(group, source_schema)
    kinds = [k for k, *_ in COPY_KINDS if k in (kinds or [])]   # the order of COPY_KINDS (units before items …)
    if not kinds:
        raise ValueError(_tr('Choose what to copy.'))
    tgts = [_company(group, t) for t in targets or [] if t != source_schema]
    if not tgts:
        raise ValueError(_tr('Choose the companies to copy to.'))
    data, unused = {}, []
    with schema_context(src.schema_name):
        for k in kinds:
            app_key = KIND[k][1]
            if app_key != 'products' and not app_on(app_key):
                unused.append(KIND[k][5])
                continue
            data[k] = _read(k)
    result = {}
    for c in tgts:
        res = {}
        try:
            with schema_context(c.schema_name):
                for k, rows in data.items():
                    app_key = KIND[k][1]
                    if app_key != 'products' and not app_on(app_key):
                        res[k] = {'not_used': True}
                        continue
                    res[k] = _write(k, rows, overwrite)
                if 'accounts' in data and 'taxes' in data and app_on('accounting'):
                    res['accounts']['taxes_set'] = _account_taxes(data['accounts'])
        except Exception as e:   # noqa: BLE001
            log.exception('group copy to %s', c.schema_name)
            res['error'] = str(e)[:200]
        result[c.name] = res
    titles = ', '.join(KIND[k][5] for k in data)
    _log(group, 'copy', f'{titles} from {src.name} to {", ".join(c.name for c in tgts)}' + (' (update)' if overwrite else ''),
         {'source': source_schema, 'targets': targets, 'kinds': kinds, 'overwrite': overwrite}, result, by=user)
    return {'result': result, 'not_used_in_source': unused}


# ================================================================== 5. inter-company netting and settlement
def ic_positions(group):
    """what each company of the group owes / is owed by the others (Accounting › Inter-company companies), as each sees it"""
    rows = []
    for comp in group['companies']:
        try:
            with schema_context(comp.schema_name):
                if not app_on('accounting'):
                    continue
                from ZeoLedger import group as LG
                for r in LG.ic_balances(_today()):
                    rows.append({'company': comp.name, 'schema': comp.schema_name, 'other': r['company'], 'other_schema': r['schema'],
                                 'due_from': _num(r['due_from']), 'due_to': _num(r['due_to']), 'net': _num(r['net_here']),
                                 'net_there': _num(r.get('net_there_ours')), 'difference': _num(r.get('difference')), 'problem': r.get('problem', '')})
        except Exception as e:   # noqa: BLE001
            log.exception('ic positions %s', comp.schema_name)
            rows.append({'company': comp.name, 'schema': comp.schema_name, 'problem': str(e)[:150]})
    return rows


def _link(schema_other):
    from ZeoLedger.models import IcLink
    lk = IcLink.objects.filter(schema=schema_other, is_active=True).select_related('due_from', 'due_to', 'partner').first()
    if lk is None:
        raise ValueError(_tr('{0} has no inter-company link to the other company (Accounting › Inter-company companies).', connection.schema_name))
    return lk


def net_off(group, user, a_schema, b_schema, on=None):
    """in each of the two companies: what it owes the other and what the other owes it are set against each other (Dr due to / Cr due from),
    so only the net stays open"""
    ca, cb = _company(group, a_schema), _company(group, b_schema)
    on = on or _today()
    out = {}
    with transaction.atomic():
        for me, other in ((ca, cb), (cb, ca)):
            with schema_context(me.schema_name):
                from ZeoLedger import services as LS, group as LG
                lk = _link(other.schema_name)
                due_from = LS.balance(lk.due_from, on)
                due_to = -LS.balance(lk.due_to, on)
                amt = r2(min(due_from, due_to))
                if amt <= 0:
                    out[me.name] = {'netted': 0.0, 'note': 'nothing to set off'}
                    continue
                e = LS.make_entry(LG.general_journal(), on, [
                    {'account': lk.due_to, 'debit': amt, 'partner': lk.partner, 'description': f'Netting with {other.name}'},
                    {'account': lk.due_from, 'credit': amt, 'partner': lk.partner, 'description': f'Netting with {other.name}'}],
                    narration=f'Inter-company netting with {other.name}', reference='IC-NET', source='ic', source_ref=f'net:{other.schema_name}',
                    partner=lk.partner, user=None, manager=True)
                out[me.name] = {'netted': _num(amt), 'entry': e.number}
    _log(group, 'netting', f'Netting {ca.name} ⇄ {cb.name}', {'a': a_schema, 'b': b_schema, 'on': str(on)}, out, by=user)
    return out


def settle(group, user, payer_schema, payee_schema, amount, payer_bank, payee_bank, on=None):
    """the payer pays the payee what it owes: payer Dr due to / Cr bank, payee Dr bank / Cr due from (each in its own currency)"""
    cp, cr = _company(group, payer_schema), _company(group, payee_schema)
    on = on or _today()
    amount = r2(amount)
    if amount <= 0:
        raise ValueError(_tr('Enter the amount.'))
    out = {}
    with transaction.atomic():
        with schema_context(cp.schema_name):
            from ZeoLedger import services as LS, group as LG
            from ZeoLedger.models import GLAccount
            lk = _link(cr.schema_name)
            bank = GLAccount.objects.filter(code=payer_bank, group__in=('bank', 'cash')).first()
            if bank is None:
                raise ValueError(_tr('{0} is not a bank or cash account of {1}.', payer_bank, cp.name))
            pay_cur = LS.base_currency()
            e = LS.make_entry(LG.general_journal(), on, [
                {'account': lk.due_to, 'debit': amount, 'partner': lk.partner, 'description': f'Paid to {cr.name}'},
                {'account': bank, 'credit': amount, 'description': f'Inter-company settlement to {cr.name}'}],
                narration=f'Inter-company settlement to {cr.name}', reference='IC-SET', source='ic', source_ref=f'set:{cr.schema_name}',
                partner=lk.partner, user=None, manager=True)
            out[cp.name] = {'paid': _num(amount), 'currency': pay_cur, 'entry': e.number}
        with schema_context(cr.schema_name):
            from ZeoLedger import services as LS, group as LG
            from ZeoLedger.models import GLAccount
            lk = _link(cp.schema_name)
            bank = GLAccount.objects.filter(code=payee_bank, group__in=('bank', 'cash')).first()
            if bank is None:
                raise ValueError(_tr('{0} is not a bank or cash account of {1}.', payee_bank, cr.name))
            cur = LS.base_currency()
            got = amount if cur == pay_cur else r2(amount * LS.fx(pay_cur, on))
            e = LS.make_entry(LG.general_journal(), on, [
                {'account': bank, 'debit': got, 'description': f'Inter-company settlement from {cp.name}'},
                {'account': lk.due_from, 'credit': got, 'partner': lk.partner, 'description': f'Received from {cp.name}'}],
                narration=f'Inter-company settlement from {cp.name}', reference='IC-SET', source='ic', source_ref=f'set:{cp.schema_name}',
                partner=lk.partner, user=None, manager=True)
            out[cr.name] = {'received': _num(got), 'currency': cur, 'entry': e.number}
    _log(group, 'settle', f'{cp.name} paid {amount} to {cr.name}', {'payer': payer_schema, 'payee': payee_schema, 'amount': str(amount)}, out, by=user)
    return out


# ================================================================== 7a. asset transfer between companies
def assets_of(group, schema):
    c = _company(group, schema)
    with schema_context(c.schema_name):
        if not app_on('assets'):
            return []
        from ZeoAssets.models import AssetCard
        return [{'id': a.pk, 'code': a.code, 'name': a.name, 'category': str(a.category), 'cost': _num(a.purchase_cost), 'accumulated': _num(a.accumulated),
                 'book_value': _num(a.book_value), 'status': a.get_status_display()} for a in AssetCard.objects.exclude(status='disposed').select_related('category').order_by('code', 'pk')[:2000]]


def transfer_asset(group, user, source_schema, asset_id, target_schema, on=None, post_gl=True):
    """the asset goes to the sister company at its net book value: a new card there (same code when free, cost, depreciation so far,
    method and life), the card here disposed with a transfer movement. With Accounting and inter-company links in both companies the
    books follow: here Dr due from (NBV) + Dr accumulated depreciation / Cr asset cost; there Dr asset (NBV) / Cr due to."""
    cs, ct = _company(group, source_schema), _company(group, target_schema)
    if cs.schema_name == ct.schema_name:
        raise ValueError(_tr('Choose another company.'))
    on = on or _today()
    with transaction.atomic():
        with schema_context(cs.schema_name):
            from ZeoAssets.models import AssetCard, Movement
            a = AssetCard.objects.select_related('category').filter(pk=asset_id).exclude(status='disposed').first()
            if a is None:
                raise ValueError(_tr('Asset not found (or disposed already).'))
            snap = {f.attname: getattr(a, f.attname) for f in a._meta.concrete_fields
                    if f.name not in ('id', 'created_at', 'updated_at', 'branch', 'hr_asset', 'location', 'parent', 'holder_employee', 'supplier_partner',
                                      'model_item', 'category', 'mnt_asset_id', 'property_unit_id')}
            cat = {f.name: getattr(a.category, f.name) for f in a.category._meta.concrete_fields if f.name not in ('id', 'parent', 'hr_type')}
            nbv = r2(a.book_value if a.book_value else Decimal(a.purchase_cost) - Decimal(a.accumulated))
            acc_dep = r2(a.accumulated)
            cost = r2(a.purchase_cost)
        with schema_context(ct.schema_name):
            if not app_on('assets'):
                raise ValueError(_tr('{0} does not use Asset Management.', ct.name))
            from ZeoAssets.models import AssetCard as AC2, Category as Cat2
            c2 = Cat2.objects.filter(code=cat['code']).first() or Cat2.objects.filter(name__iexact=cat['name']).first()
            if c2 is None:
                c2 = Cat2.objects.create(**{k: v for k, v in cat.items() if k in {f.name for f in Cat2._meta.concrete_fields}})
            code = snap.get('code') or ''
            if code and AC2.objects.filter(code=code).exists():
                code = f'{code}-T'
            new = AC2(**{k: v for k, v in snap.items() if k in {f.attname for f in AC2._meta.concrete_fields}})
            new.category, new.code, new.status, new.holder, new.due_back = c2, code, 'available', '', None
            new.notes = (f'Transferred from {cs.name} ({snap.get("code")}) on {on:%d/%m/%Y}. ' + (snap.get('notes') or ''))[:2000]
            new.save()
            target = {'id': new.pk, 'code': new.code}
        with schema_context(cs.schema_name):
            from ZeoAssets.models import AssetCard, Movement
            a = AssetCard.objects.get(pk=asset_id)
            a.status = 'disposed'
            a.notes = (f'Transferred to {ct.name} ({target["code"]}) on {on:%d/%m/%Y}. ' + (a.notes or ''))[:2000]
            a.save(update_fields=['status', 'notes'])
            Movement.objects.create(card=a, kind='transfer', from_text=cs.name[:200], to_text=ct.name[:200], note=f'Transferred to {ct.name}'[:255], by=user if getattr(user, 'pk', None) else None)
        gl = {}
        if post_gl:
            gl = _asset_books(cs, ct, cat, cost, acc_dep, nbv, snap.get('code') or '', on)
    res = {'source': snap.get('code'), 'target': target, 'book_value': _num(nbv), 'books': gl}
    _log(group, 'asset', f'Asset {snap.get("code")} {snap.get("name")} moved {cs.name} → {ct.name}', {'source': source_schema, 'asset': asset_id, 'target': target_schema}, res, by=user)
    return res


def _asset_books(cs, ct, cat, cost, acc_dep, nbv, code, on):
    out = {}
    try:
        with schema_context(cs.schema_name):
            if not app_on('accounting'):
                return {'note': 'no Accounting in ' + cs.name}
            from ZeoLedger import services as LS, group as LG
            from ZeoLedger.models import GLAccount, IcLink
            lk = IcLink.objects.filter(schema=ct.schema_name, is_active=True).first()
            a_acc = GLAccount.objects.filter(code=cat.get('gl_asset') or '').first()
            d_acc = GLAccount.objects.filter(code=cat.get('gl_accumulated') or '').first()
            if lk is None or a_acc is None or (acc_dep and d_acc is None):
                return {'note': 'books not changed: inter-company link or the asset accounts of the category missing'}
            lines = [{'account': lk.due_from, 'debit': nbv, 'partner': lk.partner, 'description': f'Asset {code} to {ct.name}'}]
            if acc_dep:
                lines.append({'account': d_acc, 'debit': acc_dep, 'description': f'Asset {code} – depreciation so far'})
            lines.append({'account': a_acc, 'credit': cost, 'description': f'Asset {code} transferred to {ct.name}'})
            e = LS.make_entry(LG.general_journal(), on, lines, narration=f'Asset {code} transferred to {ct.name}', reference=code[:80], source='ic',
                              source_ref=f'asset:{ct.schema_name}', partner=lk.partner, user=None, manager=True)
            out[cs.name] = e.number
        with schema_context(ct.schema_name):
            if not app_on('accounting'):
                return out
            from ZeoLedger import services as LS, group as LG
            from ZeoLedger.models import GLAccount, IcLink
            lk = IcLink.objects.filter(schema=cs.schema_name, is_active=True).first()
            a_acc = GLAccount.objects.filter(code=cat.get('gl_asset') or '').first()
            if lk is None or a_acc is None:
                out['note'] = f'books of {ct.name} not changed: inter-company link or asset account missing'
                return out
            e = LS.make_entry(LG.general_journal(), on, [
                {'account': a_acc, 'debit': nbv, 'description': f'Asset {code} from {cs.name} at net book value'},
                {'account': lk.due_to, 'credit': nbv, 'partner': lk.partner, 'description': f'Asset {code} from {cs.name}'}],
                narration=f'Asset {code} received from {cs.name}', reference=code[:80], source='ic', source_ref=f'asset:{cs.schema_name}',
                partner=lk.partner, user=None, manager=True)
            out[ct.name] = e.number
    except Exception as e:   # noqa: BLE001
        log.exception('asset books')
        out['note'] = str(getattr(e, 'message', e))[:200]
    return out


# ================================================================== 7b. employee cost recharged to a sister company
def recharge(group, user, source_schema, target_schema, employee_id, month, percent=100, income_account='', their_account=''):
    """the payroll cost of an employee for a month (gross of the payslips) – or a % of it – charged to the company the employee worked for,
    as an inter-company charge posted in both companies (Accounting › Inter-company charges)"""
    cs, ct = _company(group, source_schema), _company(group, target_schema)
    y, m = [int(x) for x in str(month).split('-')[:2]]
    pct = Decimal(str(percent or 100))
    with schema_context(cs.schema_name):
        from django.apps import apps
        E = apps.get_model('EmpManagement', 'emp_master')
        Slip = apps.get_model('PayrollManagement', 'Payslip')
        emp = E.objects.filter(pk=employee_id).first()
        if emp is None:
            raise ValueError(_tr('Employee not found.'))
        agg = Slip.objects.filter(employee=emp, payroll_run__year=y, payroll_run__month=m).aggregate(g=Sum('gross_salary'))
        gross = r2(agg['g'] or 0)
        if not gross:
            raise ValueError(_tr('{0} has no payslip for {1}.', emp, f'{y}-{m:02d}'))
        amt = r2(gross * pct / 100)
        if not app_on('accounting'):
            raise ValueError(_tr('{0} does not use Accounting.', cs.name))
        from ZeoLedger import group as LG
        from ZeoLedger.models import GLAccount, IcCharge, IcLink
        lk = IcLink.objects.filter(schema=ct.schema_name, is_active=True).first()
        if lk is None:
            raise ValueError(_tr('{0} has no inter-company link to {1} (Accounting › Inter-company companies).', cs.name, ct.name))
        inc = GLAccount.objects.filter(code=income_account).first() if income_account else \
            GLAccount.objects.filter(group='other_income', intercompany=True).first() or GLAccount.objects.filter(group='other_income').first()
        if inc is None:
            raise ValueError(_tr('Choose the income account for the recharge.'))
        on = dt.date(y, m, 28)
        ch = IcCharge.objects.create(date=on, link=lk, description=f'Staff cost recharge – {emp} {y}-{m:02d} ({num(pct)} % of {gross:,.2f})'[:255],
                                     amount=amt, income_account=inc, their_account=their_account or _expense_code(ct))
        LG.post_charge(ch, user)
        res = {'charge': ch.number, 'amount': _num(amt), 'gross': _num(gross), 'their_entry': ch.their_entry}
    _log(group, 'recharge', f'Recharge {res["charge"]}: {emp} {y}-{m:02d} {cs.name} → {ct.name}', {'employee': employee_id, 'month': month, 'percent': str(pct)}, res, by=user)
    return res


def num(x):
    x = Decimal(x)
    return f'{x.normalize():f}'


def _expense_code(comp):
    with schema_context(comp.schema_name):
        from ZeoLedger.models import GLAccount
        a = GLAccount.objects.filter(type='expense', intercompany=True, is_heading=False).first() or \
            GLAccount.objects.filter(group='expense', is_heading=False, name__icontains='salar').first() or \
            GLAccount.objects.filter(group='expense', is_heading=False).order_by('code').first()
        return a.code if a else ''


def employees_of(group, schema):
    c = _company(group, schema)
    with schema_context(c.schema_name):
        from django.apps import apps
        E = apps.get_model('EmpManagement', 'emp_master')
        return [{'id': e.pk, 'code': getattr(e, 'emp_code', ''), 'name': str(e)} for e in E.objects.filter(is_active=True).order_by('pk')[:3000]]


# ================================================================== 8. group approval of purchase orders
def rule_for(schema, amount):
    """the group rule a purchase order of this company and amount falls under (None: no group approval)"""
    from .models import GroupApprovalRule
    from .scope import key_of_schema
    key = key_of_schema(schema)
    if not key:
        return None
    qs = GroupApprovalRule.objects.filter(key=key, doc='purchase_order', is_active=True).filter(Q(schema='') | Q(schema=schema))
    for r in qs.order_by('min_amount'):
        if Decimal(amount or 0) > r.min_amount:
            return r
    return None


def may_group_approve(user, schema):
    """the user has the group's approval right (owner, server administrator, Group finance head) for the group of this company"""
    from .scope import groups_for, RIGHTS
    for g in groups_for(user):
        if g['features'] and 'approve' in RIGHTS.get(g['role'], set()) and any(c.schema_name == schema for c in g['companies']):
            return True
    return False


def rules(group):
    from .models import GroupApprovalRule
    names = {c.schema_name: c.name for c in group['companies']}
    return [{'id': r.pk, 'doc': r.doc, 'doc_label': r.get_doc_display(), 'schema': r.schema, 'company': names.get(r.schema, '') if r.schema else _tr('Every company'),
             'min_amount': _num(r.min_amount), 'note': r.note, 'is_active': r.is_active} for r in GroupApprovalRule.objects.filter(key=group['key'])]


def save_rule(group, user, data, pk=None):
    from .models import GroupApprovalRule
    schema = data.get('schema') or ''
    if schema:
        _company(group, schema)
    try:
        amt = Decimal(str(data.get('min_amount')))
    except Exception:   # noqa: BLE001
        raise ValueError(_tr('Enter the amount above which the group approves.'))
    r = GroupApprovalRule.objects.filter(pk=pk, key=group['key']).first() if pk else GroupApprovalRule(key=group['key'])
    if r is None:
        raise ValueError(_tr('Not found.'))
    r.schema, r.min_amount, r.note, r.is_active, r.by = schema, amt, str(data.get('note') or '')[:200], bool(data.get('is_active', True)), user
    r.save()
    return rules(group)


def delete_rule(group, pk):
    from .models import GroupApprovalRule
    GroupApprovalRule.objects.filter(pk=pk, key=group['key']).delete()
    return rules(group)


def waiting(group):
    """purchase orders of every company waiting for the group's approval"""
    out = []
    for comp in group['companies']:
        try:
            with schema_context(comp.schema_name):
                if not app_on('purchase'):
                    continue
                from ZeoPurchase import services as PS
                from ZeoPurchase.models import Order
                for o in Order.objects.filter(status='approval').select_related('supplier').order_by('date'):
                    done = {a['level'] for a in o.approvals or [] if a.get('version', 1) == o.version}
                    left = [x for x in PS.levels_needed(o) if x not in done]
                    if left and left[0] == 'group':
                        out.append({'company': comp.name, 'schema': comp.schema_name, 'id': o.pk, 'number': o.number, 'date': o.date.isoformat(),
                                    'supplier': str(o.supplier), 'total': _num(o.total), 'currency': o.currency, 'note': o.approval_note})
                    elif 'group' in left:
                        out.append({'company': comp.name, 'schema': comp.schema_name, 'id': o.pk, 'number': o.number, 'date': o.date.isoformat(),
                                    'supplier': str(o.supplier), 'total': _num(o.total), 'currency': o.currency, 'note': o.approval_note, 'earlier': True})
        except Exception:   # noqa: BLE001
            log.exception('group approvals %s', comp.schema_name)
    return out


def approve_po(group, user, schema, po_id):
    c = _company(group, schema)
    with schema_context(c.schema_name):
        from ZeoPurchase import services as PS
        from ZeoPurchase.models import Order
        o = Order.objects.get(pk=po_id)
        PS.approve(o, user, set())
        o.refresh_from_db()
        res = {'number': o.number, 'status': o.status, 'status_label': o.get_status_display()}
    _log(group, 'approve', f'Group approval of purchase order {res["number"]} ({c.name})', {'schema': schema, 'id': po_id}, res, by=user)
    return res


# ================================================================== 9. one user, many companies
def permission_groups(group):
    """the permission group names of the group's companies (each company keeps its own)"""
    names = set()
    for comp in group['companies'][:20]:
        try:
            with schema_context(comp.schema_name):
                from django.contrib.auth.models import Group
                names |= set(Group.objects.values_list('name', flat=True))
        except Exception:   # noqa: BLE001
            pass
    return sorted(names)


def give_access(group, user, email, schemas, groups=(), admin=False):
    """give a login access to many companies of the group at once, with the same permission groups (or as administrator) in each"""
    from UserManagement.models import CustomUser
    from ZeoCloud.models import CompanyAccess
    from tenant_users.tenants.models import UserTenantPermissions
    u = CustomUser.objects.filter(Q(email__iexact=(email or '').strip()) | Q(username__iexact=(email or '').strip())).first()
    if u is None:
        raise ValueError(_tr('There is no login with this e-mail. Invite the person in one company first (Users).'))
    comps = [_company(group, s) for s in schemas or []]
    if not comps:
        raise ValueError(_tr('Choose the companies.'))
    groups = [g for g in groups or [] if g]
    if not groups and not admin:
        raise ValueError(_tr('Choose the permission groups (or administrator).'))
    out = {}
    with transaction.atomic():
        UserTenantPermissions.objects.get_or_create(profile=u, defaults={'is_staff': True, 'is_superuser': False})
        for c in comps:
            was = u.tenants.filter(pk=c.pk).exists()
            if not was:
                u.tenants.add(c)
            CompanyAccess.objects.update_or_create(user=u, company=c, defaults={'admin': bool(admin), 'groups': list(groups)})
            out[c.name] = 'updated' if was else 'added'
    try:
        from ZeoCloud import rights
        rights.forget(u.pk) if hasattr(rights, 'forget') else None
    except Exception:   # noqa: BLE001
        pass
    _log(group, 'access', f'{u.email or u.username}: {", ".join(out)}' + (' as administrator' if admin else f' – {", ".join(groups)}'),
         {'email': email, 'schemas': schemas, 'groups': groups, 'admin': admin}, out, by=user)
    return out


def remove_access(group, user, email, schemas):
    from UserManagement.models import CustomUser
    u = CustomUser.objects.filter(Q(email__iexact=(email or '').strip()) | Q(username__iexact=(email or '').strip())).first()
    if u is None:
        raise ValueError(_tr('There is no login with this e-mail.'))
    comps = [_company(group, s) for s in schemas or []]
    if group.get('account_id'):
        from ZeoCloud.models import Account
        if Account.objects.filter(pk=group['account_id'], owner_id=u.pk).exists():
            raise ValueError(_tr('The owner keeps every company.'))
    u.tenants.remove(*comps)
    _log(group, 'access', f'{u.email or u.username}: access removed – {", ".join(c.name for c in comps)}', {'email': email, 'schemas': schemas}, {}, by=user)
    return {c.name: 'removed' for c in comps}


def access_rows(group):
    from UserManagement.models import CustomUser
    from ZeoCloud.models import CompanyAccess
    ids = [c.id for c in group['companies']]
    names = {c.id: c.name for c in group['companies']}
    acc = defaultdict(dict)
    for a in CompanyAccess.objects.filter(company_id__in=ids).select_related('user'):
        acc[a.user_id][a.company_id] = 'Administrator' if a.admin else ', '.join(a.groups or [])
    rows = []
    for u in CustomUser.objects.filter(tenants__id__in=ids, is_active=True, is_ess=False).distinct().order_by('email')[:500]:
        mine = set(u.tenants.filter(id__in=ids).values_list('id', flat=True))
        rows.append({'id': u.pk, 'email': u.email or u.username, 'companies': [{'company': names[i], 'rights': acc[u.pk].get(i, '')} for i in ids if i in mine]})
    return rows
