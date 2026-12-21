"""v1.84.0 (#142) Inventory across the group of companies, and the archive of old movements.

1. Inter-company transfers. A group company is a customer / supplier of this company that stands for another ZEO company
   (Setup › Group companies, linked both ways). A delivery to it is an inter-company sale at the transfer price (the seller's cost
   + the mark-up, or the price typed on the line): the seller books its cost of sales at cost and the inter-company sale and
   receivable at the transfer price; the buyer gets the goods receipt waiting for arrival (or received at once), valued at the
   transfer price against the inter-company payable, each line keeping the seller's cost (the group cost). When the buyer receives,
   the seller's delivery shows "Received" and the buyer's receipt number.
2. Group stock. Stock and value of every item across the group's companies the user may see, in this company's currency, with the
   unrealised inter-company profit on the stock still held taken out – the consolidated (group cost) value.
3. Archive. Old movements of a closed period move to the archive; each item keeps a balance brought forward per warehouse, bin,
   lot and serial (quantity, value and the receipt date of its stock), so valuation, stock ledger, ageing and the clearing accounts
   from the cut-off on are exactly as before – checked in the same run (if anything differs, nothing is archived).
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.db.models import Max, Q, Sum

from . import services as S
from .models import (ArchiveRow, CostApplication, CostLayer, InterCompany, StockArchive, StockDoc, StockDocLine, StockMove, StockValue, Warehouse)

Z = Decimal(0)


def _t(text, *a):
    try:
        from Translations.i18n import tr
        return tr(text, *a)
    except Exception:   # noqa: BLE001
        return text.format(*a) if a else text


class GroupError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(cond, msg, field=None):
    if not cond:
        raise GroupError(msg, field)


def here():
    return connection.schema_name


def _in(schema):
    from django_tenants.utils import schema_context
    return schema_context(schema)


def _company_name(schema):
    from UserManagement.models import company as Company
    with _in('public'):
        c = Company.objects.filter(schema_name=schema).first()
    return (getattr(c, 'name', '') or schema) if c else None


def _member(user, schema):
    """the user may work in the other company's inventory (a member with an inventory role, or its administrator)"""
    if user is None or not getattr(user, 'pk', None):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    try:
        if not user.tenants.filter(schema_name=schema).exists():
            return False
    except Exception:   # noqa: BLE001
        return False
    from tenant_users.permissions.models import UserTenantPermissions as UTP
    with _in(schema):
        p = UTP.objects.filter(profile_id=user.pk).first()
        if p is None:
            return False
        if p.is_superuser or p.is_staff:
            return True
        names = set(p.permissions.values_list('codename', flat=True)) | set(
            p.groups.values_list('permissions__codename', flat=True))
        return bool(names & {'inv_manager', 'inv_storekeeper', 'inv_accountant'})


def link_back(ic):
    """the other company's row that points back at this company (None: not linked both ways)"""
    me = here()
    with _in(ic.other_schema):
        try:
            return InterCompany.objects.filter(other_schema=me, is_active=True).select_related('partner', 'receive_warehouse').first()
        except Exception:   # noqa: BLE001 – the other company has no inventory yet
            return None


def check_link(ic, outgoing=False):
    """the problems of a group company link (empty: ready). outgoing: for a delivery to that company – v1.107.2 (G12) only what the
    sale needs; the warehouse for goods coming FROM that company is not asked (a company that only sells to a group company could not
    deliver: "Choose the warehouse the goods from … come into")."""
    out = []
    if ic.other_schema == here():
        return [_t('A company cannot be its own group company.')]
    if _company_name(ic.other_schema) is None:
        return [_t('There is no ZEO company with the code "{0}".', ic.other_schema)]
    back = link_back(ic)
    if back is None:
        out.append(_t('{0} has no group company pointing back at this company yet (its Inventory › Setup › Group companies).', ic))
    elif back.receive_warehouse_id is None and not back.auto_receive:
        pass
    if ic.receive_warehouse_id is None and not outgoing:
        out.append(_t('Choose the warehouse the goods from {0} come into.', ic))
    return out


def link_of(partner_id):
    if not partner_id:
        return None
    return InterCompany.objects.filter(partner_id=partner_id, is_active=True).first()


# ------------------------------------------------------------------ inter-company transfer
def prepare(doc):
    """before posting: a delivery to a group company is an inter-company sale (link and checks)"""
    if doc.kind != 'delivery' or doc.ic_link_id or not doc.partner_id:
        return
    ic = link_of(doc.partner_id)
    if ic is None:
        return
    probs = check_link(ic, outgoing=True)
    must(not probs, ' '.join(probs))
    back = link_back(ic)
    mine = {ln.product.code or str(ln.product) for ln in doc.lines.select_related('product')}
    with _in(ic.other_schema):
        must(back.receive_warehouse_id is not None, _t('{0}: choose there (Inventory › Setup › Group companies) the warehouse the goods from this company come into.', ic))
        from ZeoMasters.models import Product
        codes = set(Product.objects.filter(code__in=list(mine)).values_list('code', flat=True))
    missing = sorted(mine - codes)
    must(not missing, _t('These items are not in the item list of {0} (same code needed): {1}', ic, ', '.join(missing[:20])))
    doc.ic_link = ic
    doc.save(update_fields=['ic_link'])


def offset_for(doc, kind):
    """the account role on the other side of an inter-company movement"""
    if not doc.ic_link_id:
        return None
    return {'delivery': 'ic_cogs', 'receipt': 'ic_payable'}.get(kind)


def _sale_journal(doc, total, user):
    """the seller: inter-company receivable / inter-company sales at the transfer price"""
    st = S.settings()
    if st.accounting_mode == 'periodic' or not total:
        return None
    JB, JL = S._jb()
    rec, rev = S.account('ic_receivable', st=st), S.account('ic_revenue', st=st)
    amt = S.rnd(total, S.JOURNAL_PLACES)
    label = f'Inter-company sale {doc.number} to {doc.ic_link}'
    b = JB.objects.create(number='', source='inventory', source_id=str(doc.number)[:40], source_label=label[:200], date=doc.date, document_date=doc.date,
                          reference=label[:120], status='ready', total_debit=amt, total_credit=amt, lines_count=2,
                          idempotency_key=f'inv:IC:{doc.pk}', branch_id=doc.warehouse.branch_id, created_by=user)
    b.number = f'INV-JE-{b.pk:05d}'
    b.save(update_fields=['number'])
    JL.objects.create(batch=b, seq=1, account=rec, base_account=rec, label=label[:255], debit=amt, credit=Z, branch_id=b.branch_id)
    JL.objects.create(batch=b, seq=2, account=rev, base_account=rev, label=label[:255], debit=Z, credit=amt, branch_id=b.branch_id)
    return b


def after_post(doc, user=None):
    """after a delivery to a group company is posted: transfer prices, the seller's sale journal and the buyer's receipt"""
    if not doc.ic_link_id:
        return None
    if doc.kind == 'receipt':
        return _received(doc)
    if doc.kind != 'delivery':
        return None
    ic = doc.ic_link
    st = S.settings()
    mk = Decimal(ic.markup or 0) / 100
    lines, total = [], Z
    for ln in doc.lines.select_related('product'):
        qty = abs(Decimal(ln.base_qty or 0))
        if not qty:
            continue
        cost = abs(Decimal(StockMove.objects.filter(line=ln, kind='delivery').aggregate(v=Sum('value'))['v'] or 0)) / qty
        price = Decimal(ln.transfer_price) if ln.transfer_price is not None else cost * (1 + mk)
        StockDocLine.objects.filter(pk=ln.pk).update(transfer_price=S.q6(price), ic_cost=S.q6(cost))
        total += qty * price
        lines.append({'code': ln.product.code, 'qty': qty, 'price': S.q6(price), 'cost': S.q6(cost), 'lot': ln.lot, 'serial': ln.serial, 'expiry': ln.expiry})
    _sale_journal(doc, S.q2(total), user)
    back = link_back(ic)
    cur = (st.currency or '').upper()
    me, my_name = here(), _company_name(here())
    with _in(ic.other_schema):
        from ZeoMasters.models import Product
        from .app import app as A_, PREFIX
        st2 = S.settings()
        same = (st2.currency or '').upper() == cur
        r = StockDoc.objects.create(kind='receipt', date=doc.date, document_date=doc.date, warehouse=back.receive_warehouse, partner=back.partner,
                                    reference=f'{doc.number} ({my_name})'[:80], origin_app='intercompany', origin_ref=f'{me}:{doc.pk}'[:60], ic_link=back,
                                    ic_ref=doc.number, ic_status='sent', currency='' if same else cur, created_by=None,
                                    number=A_.next_number('doc_receipt', PREFIX.get('receipt', 'GRN')))
        r.branch_id = r.warehouse.branch_id
        r.save(update_fields=['branch'])
        for x in lines:
            p = Product.objects.get(code=x['code'])
            StockDocLine.objects.create(doc=r, product=p, qty=x['qty'], unit_cost=x['price'], transfer_price=x['price'], ic_cost=x['cost'],
                                        lot=x['lot'] or '', serial=x['serial'] or '', expiry=x['expiry'], note=f'From {doc.number}')
        rnum = r.number
        if back.auto_receive:
            S.post(r, None)
            r.refresh_from_db()
    StockDoc.objects.filter(pk=doc.pk).update(ic_ref=rnum, ic_status='received' if back.auto_receive else 'sent')
    return rnum


def _received(doc):
    """the buyer posted the receipt: the seller's delivery shows it received"""
    if doc.origin_app != 'intercompany' or ':' not in (doc.origin_ref or ''):
        return None
    schema, pk = doc.origin_ref.split(':', 1)
    StockDoc.objects.filter(pk=doc.pk).update(ic_status='received')
    with _in(schema):
        StockDoc.objects.filter(pk=int(pk)).update(ic_status='received', ic_ref=doc.number)
    return doc.number


def ic_cancel_check(doc):
    """a reversal of an inter-company delivery waits until the buyer's receipt is cancelled / reversed"""
    if doc.ic_link_id and doc.kind == 'delivery' and doc.ic_status == 'received':
        raise GroupError(_t('{0} received this delivery ({1}): it returns the goods first (a return to supplier there).', doc.ic_link, doc.ic_ref))


def on_reverse(doc, user=None, on=None):
    """a reversal of an inter-company delivery: refused once the group company received it; otherwise its draft receipt there is
    cancelled and the inter-company sale journal reversed"""
    if not doc.ic_link_id or doc.kind != 'delivery':
        return
    ic_cancel_check(doc)
    ic = doc.ic_link
    me = here()
    with _in(ic.other_schema):
        StockDoc.objects.filter(origin_app='intercompany', origin_ref=f'{me}:{doc.pk}', status='draft').update(status='cancelled', ic_status='cancelled')
    StockDoc.objects.filter(pk=doc.pk).update(ic_status='cancelled')
    JB, JL = S._jb()
    b0 = JB.objects.filter(idempotency_key=f'inv:IC:{doc.pk}').first()
    if b0 is None or JB.objects.filter(idempotency_key=f'inv:IC:{doc.pk}:R').exists():
        return
    on = on or S.today()
    label = f'Reversal of inter-company sale {doc.number}'
    b = JB.objects.create(number='', source='inventory', source_id=str(doc.number)[:40], source_label=label[:200], date=on, document_date=on,
                          reference=label[:120], status='ready', total_debit=b0.total_debit, total_credit=b0.total_credit, lines_count=b0.lines_count,
                          idempotency_key=f'inv:IC:{doc.pk}:R', branch_id=b0.branch_id, created_by=user if getattr(user, 'pk', None) else None)
    b.number = f'INV-JE-{b.pk:05d}'
    b.save(update_fields=['number'])
    for ln in JL.objects.filter(batch=b0).order_by('seq'):
        JL.objects.create(batch=b, seq=ln.seq, account=ln.account, base_account=ln.base_account, label=label[:255], debit=ln.credit, credit=ln.debit,
                          branch_id=ln.branch_id)


def ic_transfers(date_from, date_to):
    """the inter-company deliveries and receipts of the period"""
    out = []
    for dc in StockDoc.objects.filter(ic_link__isnull=False, status='posted', date__range=(date_from, date_to)).select_related('ic_link').order_by('date', 'id'):
        tp = Z
        cost = Z
        for ln in dc.lines.all():
            q = abs(Decimal(ln.base_qty or 0))
            tp += q * Decimal(ln.transfer_price or 0)
            cost += q * Decimal(ln.ic_cost or 0)
        out.append({'id': dc.pk, 'number': dc.number, 'date': dc.date, 'kind': 'Sale (delivery)' if dc.kind == 'delivery' else 'Purchase (receipt)',
                    'company': str(dc.ic_link), 'other_doc': dc.ic_ref, 'status': dc.get_ic_status_display() if dc.ic_status else '',
                    'cost': float(S.q2(cost)), 'transfer': float(S.q2(tp)), 'markup': float(S.q2(tp - cost))})
    return out


# ------------------------------------------------------------------ group stock (consolidated)
def _unrealised(on):
    """per product code: the inter-company profit in the stock still held at the cut-off (the receipts from group companies whose
    stock is not used up), in this company's currency – FIFO layers where kept; otherwise the share of the item's stock"""
    used = {r['layer_id']: Decimal(r['s'] or 0) for r in CostApplication.objects.filter(date__lte=on).values('layer_id').annotate(s=Sum('qty'))}
    out = defaultdict(lambda: Z)
    for L in CostLayer.objects.filter(received_date__lte=on, move__line__ic_cost__isnull=False, move__kind='receipt').select_related('move__line', 'move__doc', 'product'):
        left = Decimal(L.qty_in) - used.get(L.pk, Z)
        if left <= 0:
            continue
        ln = L.move.line
        rate = S.doc_rate(L.move.doc) if L.move.doc_id else Decimal(1)
        unit_tp = Decimal(ln.transfer_price or 0) * rate / (ln.factor or 1)
        unit_gc = Decimal(ln.ic_cost or 0) * rate / (ln.factor or 1)
        out[L.product.code] += left * (unit_tp - unit_gc)
    return out


def group_companies(user):
    """[(schema, name)] of this company and the group companies linked both ways that the user may see"""
    me = here()
    res = [(me, _company_name(me))]
    for ic in InterCompany.objects.filter(is_active=True):
        if any(s == ic.other_schema for s, _n in res):
            continue
        if link_back(ic) is None or not _member(user, ic.other_schema):
            continue
        res.append((ic.other_schema, str(ic)))
    return res


def group_stock(on, user):
    """per item code: quantity and value in every company of the group, the total, the unrealised inter-company profit and the
    consolidated value at group cost – in this company's currency"""
    st = S.settings()
    cur = (st.currency or '').upper()
    cols = group_companies(user)
    items = defaultdict(lambda: {'name': '', 'q': defaultdict(lambda: Z), 'v': defaultdict(lambda: Z), 'unreal': Z})
    notes = []
    for schema, name in cols:
        with _in(schema):
            st2 = S.settings()
            c2 = (st2.currency or '').upper()
            rate = Decimal(1)
            if c2 and c2 != cur:
                with _in(cols[0][0]):
                    r = S.fx_rate(c2, on)
                if r is None:
                    notes.append(f'{name}: no exchange rate {c2} → {cur} at {on:%d/%m/%Y} – shown at 1.')
                else:
                    rate = r
            from ZeoMasters.models import Product
            codes = dict(Product.objects.values_list('pk', 'code'))
            names = dict(Product.objects.values_list('pk', 'name'))
            for r in S.valuation(on, group='item'):
                code = codes.get(r['item_id']) or f'#{r["item_id"]}'
                it = items[code]
                it['name'] = it['name'] or names.get(r['item_id'], '')
                it['q'][schema] += Decimal(str(r['qty']))
                it['v'][schema] += Decimal(str(r['value'])) * rate
            for code, amt in _unrealised(on).items():
                items[code]['unreal'] += amt * rate
    rows = []
    for code in sorted(items):
        it = items[code]
        tq = sum(it['q'].values(), Z)
        tv = S.q2(sum(it['v'].values(), Z))
        un = S.q2(it['unreal'])
        if not tq and not tv:
            continue
        row = {'code': code, 'item': it['name'], 'qty': float(tq), 'value': float(tv), 'unrealised': float(un), 'group_value': float(tv - un)}
        for schema, _n in cols:
            row[f'q_{schema}'] = float(it['q'].get(schema, Z))
            row[f'v_{schema}'] = float(S.q2(it['v'].get(schema, Z)))
        rows.append(row)
    return cols, rows, notes


# ------------------------------------------------------------------ archive
def _check_cutoff(cut):
    st = S.settings()
    must(st.lock_date is not None and cut <= st.lock_date, _t('Only a closed stock period is archived: close the period first (closed up to {0}).', st.lock_date.strftime("%d/%m/%Y") if st.lock_date else "—"), 'cut_off')
    must(st.archived_to is None or cut > st.archived_to, _t('Movements up to {0} are archived already.', st.archived_to.strftime("%d/%m/%Y") if st.archived_to else ""), 'cut_off')
    pend = StockValue.objects.filter(valuation_date__lte=cut, gl='pending').count()
    must(not pend, _t('{0} cost entries up to the cut-off are not in the GL yet – post the journals first.', pend), 'cut_off')
    return st


def _keys_and_reasons(cut):
    """the costing keys with movements up to the cut-off: which can be archived and why the others stay"""
    old = StockMove.objects.filter(date__lte=cut)
    keys = set(old.values_list('costing_key', flat=True).distinct())
    why = {}
    # a later movement that points at an older one (a return of an earlier receipt, a transfer received after the cut-off)
    for k in StockMove.objects.filter(date__gt=cut, source_move__date__lte=cut).order_by().values_list('source_move__costing_key', flat=True).distinct():
        why[k] = _t('a later movement refers to an earlier one (a return or a transfer received later)')
    for k in StockValue.objects.filter(move__date__lte=cut, valuation_date__gt=cut).order_by().values_list('costing_key', flat=True).distinct():
        why.setdefault(k, _t('cost entries after the cut-off on earlier movements'))
    for k, q in old.filter(owner__isnull=True).values('costing_key').annotate(s=Sum('qty')).values_list('costing_key', 's'):
        if Decimal(q or 0) < 0:
            why.setdefault(k, _t('negative stock at the cut-off'))
    return keys, why


def _positions(key, cut):
    """physical stock of a key at the cut-off: {(warehouse, bin, lot, serial, expiry, owner): qty}"""
    pos = defaultdict(lambda: Z)
    meta = {}
    for r in StockMove.objects.filter(costing_key=key, date__lte=cut).values('warehouse_id', 'bin_id', 'lot', 'serial', 'owner_id', 'product_id').annotate(s=Sum('qty'), e=Max('expiry')):
        k = (r['warehouse_id'], r['bin_id'], r['lot'], r['serial'], r['owner_id'])
        pos[k] += Decimal(r['s'] or 0)
        meta[k] = (r['product_id'], r['e'])
    return {k: v for k, v in pos.items() if v}, meta


def _layers_at(key, cut):
    """the layers of a key holding stock at the cut-off: [{lot, serial, date (receipt, the age), qty, unit}] (transfers keep the date of
    the stock they took)"""
    ages = S._ages(cut).get(key, [])
    return ages


def preview(cut):
    _check_cutoff(cut)
    keys, why = _keys_and_reasons(cut)
    ok = sorted(k for k in keys if k not in why)
    nm = StockMove.objects.filter(date__lte=cut, costing_key__in=ok).count()
    nv = StockValue.objects.filter(valuation_date__lte=cut, costing_key__in=ok).count()
    from ZeoMasters.models import Product
    pids = {}
    for k in why:
        p = StockMove.objects.filter(costing_key=k).values_list('product_id', flat=True).first()
        pids[k] = p
    pn = dict(Product.objects.filter(pk__in=[p for p in pids.values() if p]).values_list('pk', 'name'))
    return {'cut_off': cut.isoformat(), 'keys': len(ok), 'moves': nm, 'values': nv,
            'kept': [{'item': pn.get(pids.get(k), k), 'key': k, 'why': w} for k, w in sorted(why.items())]}


def _snapshot(cut):
    """what must not change: valuation per item and warehouse at the cut-off and today, ageing by date, the stock ledger from the day
    after, the clearing accounts, the pending GL entries"""
    t = S.today()
    v1 = {(r['item_id'], r.get('warehouse_id')): (round(r['qty'], 4), round(r['value'], 2)) for r in S.valuation(cut, group='item_warehouse')}
    v2 = {(r['item_id'], r.get('warehouse_id')): (round(r['qty'], 4), round(r['value'], 2)) for r in S.valuation(max(t, cut), group='item_warehouse')}
    ag = defaultdict(lambda: Z)
    for key, rows in S._ages(max(t, cut)).items():
        for dt, q, _u in rows:
            ag[(key.split(':')[-1], dt)] += Decimal(q)
    ag = {k: round(float(v), 4) for k, v in ag.items() if round(float(v), 4)}
    cl = {r['account']: float(r['stock_side']) for r in S.clearing(max(t, cut), detail=False)['rows']}
    pend = StockValue.objects.filter(gl='pending').count()
    return {'v_cut': v1, 'v_now': v2, 'ageing': ag, 'clearing': cl, 'pending': pend}


def _diff(a, b):
    out = []
    for k in ('v_cut', 'v_now', 'clearing'):
        for x in set(a[k]) | set(b[k]):
            if a[k].get(x) != b[k].get(x):
                out.append(f'{k} {x}: {a[k].get(x)} → {b[k].get(x)}')
    for x in set(a['ageing']) | set(b['ageing']):
        if abs((a['ageing'].get(x) or 0) - (b['ageing'].get(x) or 0)) > 0.0005:
            out.append(f'ageing {x}: {a["ageing"].get(x)} → {b["ageing"].get(x)}')
    if a['pending'] != b['pending']:
        out.append(f'pending GL entries {a["pending"]} → {b["pending"]}')
    return out


def _row(arc, kind, obj, fields):
    data = {}
    for f in fields:
        v = getattr(obj, f)
        data[f] = v.isoformat() if hasattr(v, 'isoformat') else (str(v) if isinstance(v, Decimal) else v)
    return ArchiveRow(archive=arc, kind=kind, date=getattr(obj, 'date', None) or obj.valuation_date, product_id=obj.product_id,
                      warehouse_id=obj.warehouse_id, doc_id=obj.doc_id, data=data)


MOVE_F = ('id', 'doc_id', 'line_id', 'date', 'seq', 'kind', 'product_id', 'warehouse_id', 'branch_id', 'bin_id', 'lot', 'serial', 'expiry', 'qty',
          'costing_key', 'in_cost', 'owner_id', 'source_move_id', 'offset_role', 'value')
VALUE_F = ('id', 'move_id', 'doc_id', 'landed_id', 'product_id', 'warehouse_id', 'costing_key', 'valuation_date', 'seq', 'kind', 'amount',
           'inventory_account', 'offset_role', 'offset_account', 'in_stock', 'gl', 'journal_id', 'note')


def archive(arc, user=None):
    """archive the movements up to arc.cut_off of the keys that can be archived; checked, all or nothing"""
    cut = arc.cut_off
    st = _check_cutoff(cut)
    keys, why = _keys_and_reasons(cut)
    ok = sorted(k for k in keys if k not in why)
    must(ok, _t('Nothing to archive up to this date.'))
    before = _snapshot(cut)
    nmoves = nvals = 0
    with transaction.atomic():
        sid = transaction.savepoint()
        for key in ok:
            moves = list(StockMove.objects.filter(costing_key=key, date__lte=cut))
            vals = list(StockValue.objects.filter(costing_key=key, valuation_date__lte=cut))
            if not moves:
                continue
            product = moves[0].product
            meth = S.method_of(product, st)
            own = key.startswith('own')
            pos, meta = _positions(key, cut)
            # value and age of the stock at the cut-off
            kv = S.q2(sum((Decimal(v.amount) for v in vals if v.in_stock), Z))
            kq = sum(pos.values(), Z)
            chunks = []   # (pos key, qty, unit, age date)
            if own or not kq:
                chunks = [(pk, q, None, cut) for pk, q in pos.items()]
            else:
                ages = sorted(S._ages(cut).get(key, []), key=lambda x: x[0])
                lay = [[dt, Decimal(q), Decimal(u)] for dt, q, u in ages if Decimal(q) > 0]
                if meth in ('average', 'standard') or not lay:
                    unit = kv / kq
                    lay = [[dt, q, unit] for dt, q, _u in lay] or [[cut, kq, unit]]
                for pk, q in sorted(pos.items(), key=lambda x: str(x[0])):
                    need = q
                    pool = [L for L in lay if L[1] > 0]
                    for L in pool:
                        if need <= 0:
                            break
                        t = min(L[1], need)
                        chunks.append((pk, t, L[2], L[0]))
                        L[1] -= t
                        need -= t
                    if need > 0:   # rounding of the layer shares
                        chunks.append((pk, need, kv / kq, cut))
            chunks.sort(key=lambda c: (c[3], str(c[0])))   # oldest stock first (FIFO order)
            # archive copies
            ArchiveRow.objects.bulk_create([_row(arc, 'move', m, MOVE_F) for m in moves] + [_row(arc, 'value', v, VALUE_F) for v in vals], batch_size=2000)
            # clearing accounts: what the archived entries booked on accounts other than the inventory side stays as a summary (no stock)
            summ = defaultdict(lambda: Z)
            for v in vals:
                summ[(v.inventory_account, v.offset_account, v.offset_role, v.warehouse_id)] += Decimal(v.amount)
            # remove the old rows
            ids = [m.pk for m in moves]
            CostApplication.objects.filter(Q(out_move_id__in=ids) | Q(layer__move_id__in=ids)).delete()
            CostLayer.objects.filter(move_id__in=ids).delete()
            StockValue.objects.filter(pk__in=[v.pk for v in vals]).delete()
            StockMove.objects.filter(pk__in=ids).delete()
            # balances brought forward
            booked = Z
            last = None
            for (wh, bn, lot, ser, ow), q, unit, age in chunks:
                pid, exp = meta[(wh, bn, lot, ser, ow)]
                w = Warehouse.objects.get(pk=wh)
                m = StockMove.objects.create(doc=None, line=None, date=cut, seq=S.next_seq(), kind='opening', product_id=pid, warehouse=w, branch_id=w.branch_id,
                                             bin_id=bn, lot=lot, serial=ser, expiry=exp, qty=q, costing_key=key, owner_id=ow,
                                             in_cost=None if (own or unit is None) else S.q6(unit), offset_role='opening', age_date=age, value=Z)
                last = m
                if own or unit is None:
                    continue
                amt = S.q2(q * Decimal(unit))
                booked += amt
                inv = S.account('inventory', product, w, st)
                StockValue.objects.create(move=m, doc=None, product_id=pid, warehouse=w, costing_key=key, valuation_date=cut, seq=S.next_seq(), kind='direct',
                                          amount=amt, inventory_account=inv, offset_role='opening', offset_account=inv, in_stock=True, gl='none',
                                          note=f'Brought forward ({arc.number})')
                StockMove.objects.filter(pk=m.pk).update(value=amt)
            rest = S.q2(kv - booked)
            if rest and last is not None and not own:
                inv = S.account('inventory', product, last.warehouse, st)
                StockValue.objects.create(move=last, doc=None, product_id=last.product_id, warehouse=last.warehouse, costing_key=key, valuation_date=cut,
                                          seq=S.next_seq(), kind='revaluation', amount=rest, inventory_account=inv, offset_role='opening', offset_account=inv,
                                          in_stock=True, gl='none', note=f'Brought forward – rounding ({arc.number})')
            # the clearing side of the archived entries (no stock value)
            for (inv_a, off_a, role, wh), amt in summ.items():
                if not S.q2(amt):
                    continue
                StockValue.objects.create(move=None, doc=None, product=product, warehouse_id=wh, costing_key=key, valuation_date=cut, seq=S.next_seq(), kind='direct',
                                          amount=S.q2(amt), inventory_account=inv_a, offset_role=role, offset_account=off_a, in_stock=False, gl='none',
                                          note=f'Archived up to {cut:%d/%m/%Y} ({arc.number})')
            nmoves += len(moves)
            nvals += len(vals)
        S.recost_keys(set(ok), st)
        after = _snapshot(cut)
        diffs = _diff(before, after)
        if diffs:
            transaction.savepoint_rollback(sid)
            raise GroupError(_t('Not archived – the check found differences (nothing changed): {0}', '; '.join(diffs[:8])))
        transaction.savepoint_commit(sid)
        st.archived_to = cut
        st.save(update_fields=['archived_to'])
        from django.utils import timezone
        arc.status, arc.keys, arc.moves, arc.values, arc.done_at = 'done', len(ok), nmoves, nvals, timezone.now()
        arc.skipped = [{'key': k, 'why': w} for k, w in sorted(why.items())]
        arc.save()
    return arc


def archived_rows(date_from, date_to, product=None):
    q = ArchiveRow.objects.filter(kind='move', date__range=(date_from, date_to))
    if product is not None:
        q = q.filter(product_id=getattr(product, 'pk', product))
    return q.select_related('archive').order_by('date', 'id')
