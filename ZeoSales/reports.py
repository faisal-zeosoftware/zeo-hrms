"""v1.77.0 Sales reports in the report centre: sales by customer, item, salesperson and month (with margin), backorders, to invoice,
quotation conversion, price rules used, commissions."""
import contextvars as _cv
import types as _types
from collections import defaultdict
from decimal import Decimal

# v1.107.10 (QA 6/16 on 1.107.9): a salesperson whose rights are "own quotations and orders" saw in the Sales reports every order of
# the branch – sales, cost and margin by customer, item, month and salesperson, quotation conversion of the colleagues – while the
# Orders list showed only their own. While a Sales report runs for such a user, orders, their lines and returns keep to the orders
# the Orders list shows them (OWN_ORDERS = their ids; None = every order the branch allows).
OWN_ORDERS = _cv.ContextVar('zeo_sales_own_orders', default=None)
_PATCHED = set()


def _install_own_scope():
    from .models import Order, OrderLine, Return
    for model, path in ((Order, 'pk'), (OrderLine, 'order_id'), (Return, 'order_id')):
        if model in _PATCHED:
            continue
        _PATCHED.add(model)
        for mgr in model._meta.managers:
            orig = mgr.get_queryset

            def get_queryset(self, _orig=orig, _path=path):
                qs = _orig()
                ids = OWN_ORDERS.get()
                if ids is not None:
                    qs = qs.filter(**{f'{_path}__in': ids})
                return qs
            mgr.get_queryset = _types.MethodType(get_queryset, mgr)


def own_scoped(a, fn):
    """fn(run) with the orders limited to the user's own when the Orders list limits them (see OWN_ORDERS)"""
    def run_(run, *args, **kw):
        req = getattr(run, 'request', None)
        reg = getattr(a, 'regs', {}).get('order') if req is not None else None
        ids = None
        if reg is not None and OWN_ORDERS.get() is None:
            try:
                restricted = not reg.views_all(req)
                if not restricted and reg.scope_fn is not None:   # the Orders list's own rule (own_orders: a salesperson's own orders,
                    base = reg.model.objects.all()                # "sees only own customers")
                    restricted = str(reg.scope_fn(base, req).query) != str(base.query)
                if restricted:
                    ids = list(reg.scope(req).values_list('pk', flat=True))
            except Exception:   # noqa: BLE001 – a report without a user (scheduled, e-mailed) keeps its rows
                ids = None
        if ids is None:
            return fn(run, *args, **kw)
        _install_own_scope()
        tok = OWN_ORDERS.set(ids)
        try:
            return fn(run, *args, **kw)
        finally:
            OWN_ORDERS.reset(tok)
    run_.__name__ = getattr(fn, '__name__', 'report')
    try:
        run_.__dict__.update(getattr(fn, '__dict__', {}) or {})
    except Exception:   # noqa: BLE001
        pass
    return run_


def sales_reports(a, page):
    from .models import Commission, Order, OrderLine, Return
    codes = [a.code(r) for r, _ in a.roles]
    mgr = [a.code('sal_manager')]
    DONE = ('confirmed', 'part_delivered', 'delivered', 'invoiced', 'closed')

    def f(x):
        return float(x or 0)

    def orders(run):
        qs = Order.objects.filter(status__in=DONE, date__gte=run.date_from, date__lte=run.date_to)
        b = getattr(run, 'branches', None)
        if b:
            from zeo.appkit.engine import branch_q   # v1.106.9 a picked branch: only its orders (records without a branch in none)
            qs = qs.filter(branch_q(Order, list(b), 'branch', strict=getattr(run, 'branch_strict', False)))
        return qs

    def returned(run, d0=None, d1=None):
        """v1.106.9 (test 11, F6): the goods customers returned in the period (returns done) – value credited (when a credit note was made)
        and cost put back into stock (when restocked), per order line; the analyses below deduct them, as the P&L does"""
        qs = Return.objects.filter(status='done', date__gte=d0 or run.date_from, date__lte=d1 or run.date_to).select_related('order__partner', 'order__salesperson')
        b = getattr(run, 'branches', None)
        if b:
            from zeo.appkit.engine import branch_q
            qs = qs.filter(branch_q(Order, list(b), 'order__branch', strict=getattr(run, 'branch_strict', False)))
        out = []
        lines = {ln.pk: ln for ln in OrderLine.objects.filter(order__returns__in=qs).select_related('product').distinct()}
        for r in qs:
            for x in r.lines or []:
                ln = lines.get(int(x.get('line') or 0))
                q = Decimal(str(x.get('qty') or 0))
                if ln is None or not ln.qty or not q:
                    continue
                out.append({'order': r.order, 'date': r.date, 'line': ln, 'qty': q,
                            'net': (ln.net / ln.qty * q) if r.refund else Decimal(0), 'cost': round(ln.unit_cost * q, 2) if r.restock else Decimal(0)})   # v1.107.15 to the cent, as the order's cost
        return out

    def by(key, label):
        def kof(o, dt):
            return {'customer': str(o.partner), 'salesperson': str(o.salesperson or '–'), 'month': dt.strftime('%Y-%m')}[key]

        def fn(run):
            agg = defaultdict(lambda: {'orders': 0, 'sales': Decimal(0), 'returns': Decimal(0), 'cost': Decimal(0)})
            for o in orders(run).select_related('partner', 'salesperson'):
                k = kof(o, o.date)
                agg[k]['orders'] += 1
                agg[k]['sales'] += o.net
                agg[k]['cost'] += o.cost
            for x in returned(run):
                k = kof(x['order'], x['date'])
                agg[k]['returns'] += x['net']
                agg[k]['cost'] -= x['cost']
            rows = []
            for k, v in sorted(agg.items()):
                net = v['sales'] - v['returns']
                rows.append({key: k, 'orders': v['orders'], 'sales': f(v['sales']), 'returns': f(v['returns']), 'net': f(net), 'cost': f(v['cost']),
                             'margin': f(net - v['cost']), 'margin_pct': round(float((net - v['cost']) / net * 100), 1) if net else None})
            return ([(key, label, 'text'), ('orders', 'Orders', 'number'), ('sales', 'Sales', 'number'), ('returns', 'Returns', 'number'),
                     ('net', 'Net sales', 'number'), ('cost', 'Cost', 'number'), ('margin', 'Margin', 'number'), ('margin_pct', 'Margin %', 'number')], rows,
                    {'no_totals': ('margin_pct',), 'notes': ['Net sales = orders confirmed in the period less the goods returned in the period (credit notes); '
                                                             'cost less the cost of the goods put back into stock. The P&L shows the same figures once '
                                                             'the orders are invoiced – an order confirmed but not invoiced yet is here and not in the P&L.']})
        return fn

    def by_item(run):
        agg = defaultdict(lambda: {'qty': Decimal(0), 'sales': Decimal(0), 'returns': Decimal(0), 'cost': Decimal(0)})
        for ln in OrderLine.items.filter(order__in=orders(run)).select_related('product'):
            k = str(ln.product or ln.description)
            agg[k]['qty'] += ln.qty
            agg[k]['sales'] += ln.net
            agg[k]['cost'] += round(ln.qty * ln.unit_cost, 2)   # v1.107.15 (QA 12) each line to the cent, as the order's cost and the COGS (1,372.730001 → 1,372.73)
        for x in returned(run):
            ln = x['line']
            k = str(ln.product or ln.description)
            agg[k]['qty'] -= x['qty']
            agg[k]['returns'] += x['net']
            agg[k]['cost'] -= x['cost']
        rows = [{'item': k, 'qty': f(v['qty']), 'sales': f(v['sales']), 'returns': f(v['returns']), 'net': f(v['sales'] - v['returns']), 'cost': f(v['cost']),
                 'margin': f(v['sales'] - v['returns'] - v['cost'])} for k, v in sorted(agg.items(), key=lambda x: -(x[1]['sales'] - x[1]['returns']))]
        return ([('item', 'Item', 'text'), ('qty', 'Quantity (net of returns)', 'number'), ('sales', 'Sales', 'number'), ('returns', 'Returns', 'number'),
                 ('net', 'Net sales', 'number'), ('cost', 'Cost', 'number'), ('margin', 'Margin', 'number')], rows)

    def by_ship_to(run):   # v1.89.0 (#196)
        from ZeoMasters.models import EMIRATES
        em = dict(EMIRATES)
        agg = defaultdict(lambda: {'orders': 0, 'sales': Decimal(0), 'returns': Decimal(0)})

        def key(o):
            site = (o.ship_to_addr.label if o.ship_to_addr_id else (o.ship_to_address or '').splitlines()[0] if o.ship_to_address else '') or '–'
            return (em.get(o.ship_to_emirate or o.emirate, o.ship_to_emirate or o.emirate or '–'), o.ship_to_city or '–', site)
        for o in orders(run).select_related('ship_to_addr'):
            k = key(o)
            agg[k]['orders'] += 1
            agg[k]['sales'] += o.net
        # v1.106.16 (QA 12) less the goods returned in the period, as Sales by customer / item / month: "Sales (net)" here was before the
        # returns – 187,632 against 174,471 net sales in the other four reports of the same two years
        for x in returned(run):
            agg[key(x['order'])]['returns'] += x['net']
        rows = [{'emirate': k[0], 'city': k[1], 'site': k[2], 'orders': v['orders'], 'sales': f(v['sales']), 'returns': f(v['returns']),
                 'net': f(v['sales'] - v['returns'])} for k, v in sorted(agg.items())]
        return ([('emirate', 'Emirate', 'text'), ('city', 'City', 'text'), ('site', 'Ship to', 'text'), ('orders', 'Orders', 'number'),
                 ('sales', 'Sales', 'number'), ('returns', 'Returns', 'number'), ('net', 'Net sales', 'number')],
                rows, {'filters': ['emirate', 'city']})

    def backorders(run):
        rows = []
        for ln in OrderLine.items.filter(order__status__in=('confirmed', 'part_delivered')).select_related('order__partner', 'product'):
            left = ln.qty - ln.delivered
            if left > 0:
                rows.append({'order': ln.order.number, 'customer': str(ln.order.partner), 'item': ln.description, 'ordered': f(ln.qty), 'delivered': f(ln.delivered),
                             'to_deliver': f(left), 'promised': ln.order.delivery_date, '_url': f'{page}r/order/{ln.order_id}'})
        return ([('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('delivered', 'Delivered', 'number'),
                 ('to_deliver', 'To deliver', 'number'), ('promised', 'Promised', 'date')], rows)

    def to_invoice(run):
        rows = []
        for o in Order.objects.filter(status__in=('confirmed', 'part_delivered', 'delivered')).select_related('partner'):
            amt = sum(((ln.delivered - ln.invoiced_qty - ln.returned) * ln.price * (1 - ln.discount / 100) for ln in o.lines.all() if ln.delivered > ln.invoiced_qty + ln.returned), Decimal(0))
            if amt > 0:
                rows.append({'order': o.number, 'customer': str(o.partner), 'delivered_not_invoiced': f(amt), '_url': f'{page}r/order/{o.pk}'})
        return [('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('delivered_not_invoiced', 'Delivered, not invoiced (net)', 'number')], rows

    def conversion(run):
        qs = Order.objects.filter(date__gte=run.date_from, date__lte=run.date_to)
        agg = defaultdict(lambda: {'quotes': 0, 'won': 0, 'lost': 0, 'won_value': Decimal(0)})
        for o in qs.select_related('salesperson'):
            k = str(o.salesperson or '–')
            agg[k]['quotes'] += 1
            if o.status in DONE:
                agg[k]['won'] += 1
                agg[k]['won_value'] += o.net
            elif o.status in ('lost', 'cancelled'):
                agg[k]['lost'] += 1
        rows = [{'salesperson': k, 'quotations': v['quotes'], 'won': v['won'], 'lost': v['lost'], 'rate': round(v['won'] * 100 / v['quotes'], 1) if v['quotes'] else None,
                 'won_value': f(v['won_value'])} for k, v in sorted(agg.items())]
        return ([('salesperson', 'Salesperson', 'text'), ('quotations', 'Quotations', 'number'), ('won', 'Won', 'number'), ('lost', 'Lost', 'number'), ('rate', 'Won %', 'number'),
                 ('won_value', 'Won value', 'number')], rows, {'no_totals': ('rate',)})

    def commissions(run):   # v1.89.0 (#199) the salesperson / agent of the line and its kind (sale, return, share, team leader)
        rows = [{'salesperson': str(c.seller or c.salesperson or '–'), 'kind': c.get_kind_display(), 'order': c.order.number, 'date': c.date, 'base': f(c.base),
                 'percent': f(c.percent), 'amount': f(c.amount), 'status': c.get_status_display(), 'statement': c.statement.number if c.statement_id else ''}
                for c in Commission.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('salesperson', 'seller', 'order', 'statement')]
        return ([('salesperson', 'Salesperson', 'text'), ('kind', 'Kind', 'text'), ('order', 'Order', 'text'), ('date', 'Date', 'date'), ('base', 'Base', 'number'),
                 ('percent', '%', 'number'), ('amount', 'Commission', 'number'), ('status', 'Status', 'text'), ('statement', 'Statement', 'text')], rows,
                {'no_totals': ('percent',), 'filters': ['salesperson', 'status', 'kind']})

    def comm_by_month(run):   # v1.89.0 (#199)
        from django.db.models import Sum
        from django.db.models.functions import TruncMonth
        rows = []
        for x in (Commission.objects.filter(date__gte=run.date_from, date__lte=run.date_to).exclude(status='void').annotate(m=TruncMonth('date'))
                  .values('seller__name', 'm').annotate(base=Sum('base'), amount=Sum('amount')).order_by('seller__name', 'm')):
            rows.append({'salesperson': x['seller__name'] or '–', 'month': x['m'].strftime('%Y-%m') if x['m'] else '', 'base': f(x['base']), 'amount': f(x['amount'])})
        return ([('salesperson', 'Salesperson', 'text'), ('month', 'Month', 'text'), ('base', 'Commission base', 'number'), ('amount', 'Commission', 'number')], rows,
                {'filters': ['salesperson']})

    def vs_target(run):   # v1.89.0 (#199)
        from datetime import date as _d
        from . import commission as CM
        rows, m = [], _d(run.date_from.year, run.date_from.month, 1)
        while m <= run.date_to:
            for x in CM.achievement(m):
                rows.append({'month': m.strftime('%Y-%m'), 'salesperson': x['salesperson'], 'team': x['team'], 'target': f(x['target']), 'sales': f(x['sales']),
                             'pct': x['pct']})
            m = _d(m.year + (m.month == 12), m.month % 12 + 1, 1)
        return ([('month', 'Month', 'text'), ('salesperson', 'Salesperson', 'text'), ('team', 'Team', 'text'), ('target', 'Target', 'number'), ('sales', 'Sales (net)', 'number'),
                 ('pct', 'Achieved %', 'number')], rows, {'no_totals': ('pct',), 'filters': ['salesperson', 'team']})

    def unpaid(run):   # v1.89.0 (#199) earned / approved and not paid
        from .models import CommissionStatement
        rows = [{'salesperson': str(c.seller or c.salesperson or '–'), 'order': c.order.number, 'date': c.date, 'amount': f(c.amount), 'status': c.get_status_display(),
                 'statement': c.statement.number if c.statement_id else ''}
                for c in Commission.objects.filter(status__in=('earned', 'approved')).select_related('seller', 'salesperson', 'order', 'statement')]
        rows += [{'salesperson': str(s.salesperson), 'order': '', 'date': s.month, 'amount': f(s.bonus), 'status': 'Target bonus', 'statement': s.number}
                 for s in CommissionStatement.objects.filter(status='approved', bonus__gt=0).select_related('salesperson')]
        return ([('salesperson', 'Salesperson', 'text'), ('order', 'Order', 'text'), ('date', 'Date', 'date'), ('amount', 'Commission', 'number'), ('status', 'Status', 'text'),
                 ('statement', 'Statement', 'text')], rows, {'filters': ['salesperson', 'status']})

    def _credit_rows(run=None):   # v1.89.0 (#197) one row per customer with sales orders or a limit
        """v1.106.13 (QA 12, decision on 251.2): a credit limit is for the whole company. With branches chosen, the branches choose the
        CUSTOMERS (those with a sales order or an invoice in them); each customer's owed, orders, exposure, overdue and limit are the whole
        company's. Before, a branch compared the branch's balance only with the company-wide limit (Beyond the credit days: owed 2.45 M for the
        company, -3.7 M over the branches)"""
        from zeo.appkit.engine import SCOPE_BRANCHES as _SB
        if _SB.get() is None:
            return _credit_rows_()
        pids = set(Order.objects.values_list('partner_id', flat=True))
        try:
            from django.apps import apps as _apps
            pids |= set(_apps.get_model('ZeoLedger', 'Document').objects.filter(kind__in=('invoice', 'credit')).values_list('partner_id', flat=True))
        except LookupError:
            pass
        tok = _SB.set(None)
        try:
            return _credit_rows_(only=pids)
        finally:
            _SB.reset(tok)

    def _credit_rows_(only=None):
        from ZeoMasters.models import Partner
        from . import credit as CR, services as SS
        st = SS.settings()
        pids = set(Order.objects.values_list('partner_id', flat=True))
        try:   # v1.106.13 also the customers who owe on an invoice made without a sales order (as under a branch)
            from django.apps import apps as _apps
            pids |= set(_apps.get_model('ZeoLedger', 'Document').objects.filter(kind__in=('invoice', 'credit')).values_list('partner_id', flat=True))
        except LookupError:
            pass
        out = []
        # v1.106.13 a contact's orders and invoices count for its company (the family's head) – before, a customer whose invoices were all on
        # its contacts was not in the list
        if only is not None:   # the customers of the branches chosen
            pids = set(only)
        heads = set(Partner.objects.filter(pk__in=pids).values_list('parent_id', flat=True)) - {None}
        cands = Partner.objects.filter(pk__in=pids | heads, parent__isnull=True)
        if only is None:
            cands = cands | Partner.objects.filter(credit_limit__gt=0, parent__isnull=True)
        for p in cands.order_by('name', 'pk'):   # v1.107.2 (QA 10/16) the same order after a restore (no order before: as stored)
            cp, fam = CR._family(p)
            if cp.pk != p.pk:
                continue
            open_, overdue, oldest = CR._balance(fam, st)
            orders_ = sum((x.total - x.invoiced for x in Order.objects.filter(partner_id__in=fam, status__in=CR.OPEN_ORDERS)), Decimal(0))
            lim = CR.limit_of(cp)
            exp_ = open_ + orders_
            out.append({'customer': str(cp), 'limit': f(lim) if lim is not None else None, 'temporary_until': cp.temp_limit_until if lim is not None and lim == cp.temp_credit_limit else None,
                        'owed': f(open_), 'orders': f(orders_), 'exposure': f(exp_), 'available': f(lim - exp_) if lim is not None else None,
                        'used_pct': round(float(exp_ * 100 / lim), 1) if lim else None, 'overdue': f(overdue), 'oldest_days': oldest, 'grace': CR.grace_of(cp, st),
                        'hold': 'Yes' if cp.credit_hold else '', 'review': cp.credit_review_date})
        return out

    CRED_COLS = [('customer', 'Customer', 'text'), ('limit', 'Credit limit', 'number'), ('owed', 'Owed', 'number'), ('orders', 'Orders not invoiced', 'number'),
                 ('exposure', 'Exposure', 'number'), ('available', 'Available', 'number'), ('used_pct', 'Used %', 'number'), ('overdue', 'Overdue', 'number'),
                 ('oldest_days', 'Oldest overdue (days)', 'number'), ('hold', 'On hold', 'text'), ('review', 'Review date', 'date')]

    def _cred_meta(run):
        from zeo.appkit.engine import SCOPE_BRANCHES as _SB
        m = {'no_totals': ('used_pct', 'oldest_days', 'limit', 'available')}
        if _SB.get() is not None:   # v1.106.13 the branches chose the customers; the figures are the company's
            m['notes'] = ['The customers of the branches chosen, each with the whole company\'s figures – a credit limit is for the whole company.']
            m['by_branch'] = True
        return m

    def exposure(run):
        return CRED_COLS, sorted(_credit_rows(run), key=lambda x: -x['exposure']), _cred_meta(run)

    def near_limit(run):
        return CRED_COLS, [x for x in _credit_rows(run) if x['used_pct'] is not None and x['used_pct'] >= 80], _cred_meta(run)

    def beyond_days(run):
        return CRED_COLS, [x for x in _credit_rows(run) if x['oldest_days'] > x['grace']], _cred_meta(run)

    def approvals_log(run):
        from .models import CreditRequest
        rows = [{'number': x.number, 'kind': x.get_kind_display(), 'customer': str(x.partner), 'order': x.order.number or x.order.quote_number if x.order_id else '',
                 'asked': x.created_at.date(), 'exposure': f(x.exposure), 'over': f(x.over_amount), 'level': x.get_level_display(), 'status': x.get_status_display(),
                 'by': str(x.decided_by or ''), 'note': x.note, '_url': f'{page}r/credit/{x.pk}'}
                for x in CreditRequest.objects.filter(created_at__date__gte=run.date_from, created_at__date__lte=run.date_to).select_related('partner', 'order', 'decided_by')]
        return ([('number', 'Request', 'text'), ('kind', 'Kind', 'text'), ('customer', 'Customer', 'text'), ('order', 'Order', 'text'), ('asked', 'Asked on', 'date'),
                 ('exposure', 'Exposure', 'number'), ('over', 'Over the limit by', 'number'), ('level', 'Level', 'text'), ('status', 'Status', 'text'),
                 ('by', 'Decided by', 'text'), ('note', 'Note', 'text')], rows, {'filters': ['status', 'kind', 'customer']})

    # ---- v1.83.3.1 price agreements, blanket orders, the hold list, price history, margin simulation
    from . import services as S
    from .models import PriceAgreement, PriceChange

    def qp(run):
        return getattr(getattr(run, 'request', None), 'query_params', {}) or {}

    def agreements(run):
        rows = []
        for ag in PriceAgreement.objects.exclude(status='cancelled').select_related('partner'):
            if ag.date_to and ag.date_to < run.date_from or ag.date_from > run.date_to:
                continue
            u = S.agreement_use(ag)
            rb = earned = Decimal(0)
            if ag.rebate_tiers:
                for p in S._agreement_customers(ag):   # v1.101.2 the customers of the agreement, not the merge check
                    r = S.rebate_for(ag, p, min(run.date_to, ag.date_to or run.date_to))
                    rb += r['volume']
                    earned += r['rebate']
            rows.append({'agreement': ag.number or 'Draft', 'name': ag.name, 'customer': str(ag.partner or ag.customer_group), 'from': ag.date_from, 'to': ag.date_to,
                         'status': ag.get_status_display(), 'committed': f(ag.commitment_amount) if ag.commitment_amount else (f(ag.commitment_qty) if ag.commitment_qty else None),
                         'used_qty': f(u['qty']), 'used_net': f(u['net']), 'used_pct': u['pct'], 'volume': f(rb), 'rebate': f(earned), 'credited': f(ag.rebate_settled),
                         'due': f(earned - ag.rebate_settled) if ag.rebate_tiers else None, '_url': f'{page}r/agreement/{ag.pk}'})
        return ([('agreement', 'Agreement', 'text'), ('name', 'Name', 'text'), ('customer', 'Customer / group', 'text'), ('from', 'From', 'date'), ('to', 'To', 'date'),
                 ('status', 'Status', 'text'), ('committed', 'Committed', 'number'), ('used_qty', 'Used (quantity)', 'number'), ('used_net', 'Used (net)', 'number'),
                 ('used_pct', 'Used %', 'number'), ('volume', 'Sales for the rebate', 'number'), ('rebate', 'Rebate earned', 'number'), ('credited', 'Credited', 'number'),
                 ('due', 'Rebate due', 'number')], rows, {'no_totals': ('committed', 'used_pct')})

    def blankets(run):
        rows = []
        for o in Order.objects.filter(kind='blanket').exclude(status__in=('cancelled', 'lost')).select_related('partner'):
            for x in S.blanket_rows(o):
                rows.append({'order': o.number or o.quote_number, 'customer': str(o.partner), 'until': o.blanket_until, 'item': x['item'], 'ordered': f(x['ordered']),
                             'called_off': f(x['called_off']), 'left': f(x['left']), 'left_value': f(x['left'] * x['price']), '_url': f'{page}r/order/{o.pk}'})
        return ([('order', 'Blanket order', 'text'), ('customer', 'Customer', 'text'), ('until', 'Call-offs until', 'date'), ('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'),
                 ('called_off', 'Called off', 'number'), ('left', 'Left', 'number'), ('left_value', 'Left (value)', 'number')], rows)

    def holds(run):
        from django.utils import timezone
        now = timezone.now()
        rows = []
        for o in Order.objects.filter(status__in=('approval', 'hold')).select_related('partner'):
            rows.append({'order': o.quote_number or o.number, 'customer': str(o.partner), 'reason': o.get_status_display(), 'note': o.hold_reason[:120], 'stops': 'Confirmation',
                         'released_by': 'The sales manager', 'since': o.date, 'days': (now.date() - o.date).days, 'total': f(o.total), '_url': f'{page}r/order/{o.pk}'})
        for o in Order.objects.filter(hold__isnull=False).select_related('partner', 'hold'):
            rows.append({'order': o.number, 'customer': str(o.partner), 'reason': str(o.hold), 'note': o.hold_note, 'stops': o.hold.get_blocks_display(),
                         'released_by': o.hold.get_release_by_display(), 'since': o.held_at.date() if o.held_at else None,
                         'days': (now - o.held_at).days if o.held_at else None, 'total': f(o.total), '_url': f'{page}r/order/{o.pk}'})
        return ([('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('reason', 'Reason', 'text'), ('note', 'Note', 'text'), ('stops', 'Stops', 'text'),
                 ('released_by', 'Released by', 'text'), ('since', 'Since', 'date'), ('days', 'Days', 'number'), ('total', 'Total', 'number')], rows,
                {'no_totals': ('days',), 'filters': ['reason', 'customer']})

    def price_history(run):
        rows = [{'when': c.changed_at.date(), 'item': str(c.product), 'what': c.what, 'old': f(c.old) if c.old is not None else None, 'new': f(c.new) if c.new is not None else None,
                 'change_pct': round(float((c.new - c.old) / c.old * 100), 1) if c.old and c.new is not None else None, 'by': str(c.changed_by or '')}
                for c in PriceChange.objects.filter(changed_at__date__gte=run.date_from, changed_at__date__lte=run.date_to).select_related('product', 'changed_by')]
        return ([('when', 'Date', 'date'), ('item', 'Item', 'text'), ('what', 'Price', 'text'), ('old', 'From', 'number'), ('new', 'To', 'number'), ('change_pct', 'Change %', 'number'),
                 ('by', 'By', 'text')], rows, {'no_totals': ('old', 'new', 'change_pct'), 'filters': ['item', 'what']})

    PCTS = ('-10', '-5', '0', '2', '5', '10', '15')

    def margin_sim(run):
        q = qp(run)
        pp, cp = q.get('price_pct') or '5', q.get('cost_pct') or '0'
        pp, cp = (pp if pp in PCTS else '0'), (cp if cp in PCTS else '0')
        rows = S.margin_simulation(run.date_from, run.date_to, pp, cp)
        for r in rows:
            for k in ('qty', 'net', 'cost', 'margin', 'net_new', 'cost_new', 'margin_new', 'change'):
                r[k] = f(r[k])
        lab = lambda v: f'{"+" if not v.startswith("-") and v != "0" else ""}{v} %'   # noqa: E731
        opts = [{'key': 'price_pct', 'label': 'Prices changed by', 'value': pp, 'choices': [{'value': v, 'label': lab(v)} for v in PCTS]},
                {'key': 'cost_pct', 'label': 'Costs changed by', 'value': cp, 'choices': [{'value': v, 'label': lab(v)} for v in PCTS]}]
        return ([('item', 'Item', 'text'), ('qty', 'Quantity', 'number'), ('net', 'Sales', 'number'), ('cost', 'Cost', 'number'), ('margin', 'Margin', 'number'),
                 ('margin_pct', 'Margin %', 'number'), ('net_new', 'Sales (simulated)', 'number'), ('cost_new', 'Cost (simulated)', 'number'),
                 ('margin_new', 'Margin (simulated)', 'number'), ('margin_pct_new', 'Margin % (simulated)', 'number'), ('change', 'Margin change', 'number')], rows,
                {'no_totals': ('margin_pct', 'margin_pct_new'), 'options': opts,
                 'notes': [f'The sales of the period again with the prices {lab(pp)} and the costs {lab(cp)}, the quantities unchanged.']})

    # ---- v1.83.3.2 fulfilment
    from datetime import date as _date
    from .models import Delivery

    def schedule(run):
        upto = run.date_to or _date.today()
        rows = []
        for ln in OrderLine.objects.filter(order__status__in=('confirmed', 'part_delivered')).exclude(schedule=[]).select_related('order__partner'):
            for r in S.schedule_rows(ln):
                if r['open'] > 0 and r['date'] <= upto:
                    rows.append({'date': r['date'], 'order': ln.order.number, 'customer': str(ln.order.partner), 'item': ln.description, 'qty': f(r['qty']),
                                 'open': f(r['open']), 'late': (upto - r['date']).days if r['date'] < upto else 0, '_url': f'{page}r/order/{ln.order_id}'})
        rows.sort(key=lambda x: (x['date'], x['order']))
        return ([('date', 'Due', 'date'), ('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('item', 'Item', 'text'), ('qty', 'Scheduled', 'number'),
                 ('open', 'Not delivered', 'number'), ('late', 'Days late', 'number')], rows, {'no_totals': ('late',), 'filters': ['customer', 'item']})

    def atp_report(run):
        rows = []
        on = _date.today()
        for ln in OrderLine.objects.filter(order__status__in=('quote', 'sent', 'approval', 'confirmed', 'part_delivered'), optional=False, product__track_stock=True,
                                           is_service=False).exclude(order__kind='blanket').select_related('order__partner', 'product'):
            left = ln.qty - ln.delivered - ln.reserved
            if left <= 0:
                continue
            a = S.atp(ln.product, S._wh(ln.order), left, on, exclude_order=ln.order)
            rows.append({'order': ln.order.number or ln.order.quote_number, 'customer': str(ln.order.partner), 'item': ln.description, 'to_deliver': f(left),
                         'promised': ln.order.delivery_date, 'atp': a['date'], 'from': a['why'],
                         'short': 'Late' if ln.order.delivery_date and (a['date'] is None or a['date'] > ln.order.delivery_date) else '', '_url': f'{page}r/order/{ln.order_id}'})
        return ([('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('item', 'Item', 'text'), ('to_deliver', 'To deliver', 'number'), ('promised', 'Promised', 'date'),
                 ('atp', 'Can be delivered', 'date'), ('from', 'From', 'text'), ('short', '', 'text')], rows, {'filters': ['customer', 'item']})

    def shipments(run):
        rows = []
        for dv in Delivery.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('order__partner', 'carrier'):
            rows.append({'delivery': dv.number or dv.stock_number, 'date': dv.date, 'order': dv.order.number, 'customer': str(dv.order.partner), 'status': dv.get_status_display(),
                         'carrier': str(dv.carrier or ''), 'tracking': dv.tracking_no, 'packages': dv.packages.count(), 'received_by': dv.pod_name, '_url': f'{page}r/delivery/{dv.pk}'})
        return ([('delivery', 'Delivery', 'text'), ('date', 'Date', 'date'), ('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('status', 'Status', 'text'),
                 ('carrier', 'Carrier', 'text'), ('tracking', 'Tracking number', 'text'), ('packages', 'Packages', 'number'), ('received_by', 'Received by', 'text')], rows,
                {'filters': ['status', 'carrier', 'customer']})

    def consignment(run):
        rows = []
        for o in Order.objects.filter(consignment_warehouse__isnull=False).exclude(status__in=('quote', 'sent', 'lost', 'cancelled')).select_related('partner'):
            if not S.consigned(o):   # v1.107.14 the order's own warehouse is no consignment
                continue
            for ln in o.lines.filter(optional=False, is_service=False):
                at = ln.delivered - ln.used - ln.returned
                rows.append({'customer': str(o.partner), 'order': o.number, 'item': ln.description, 'sent': f(ln.delivered), 'used': f(ln.used), 'at_customer': f(at),
                             'value': f(at * ln.unit_cost), 'to_invoice': f(ln.used - ln.invoiced_qty), '_url': f'{page}r/order/{o.pk}'})
        return ([('customer', 'Customer', 'text'), ('order', 'Order', 'text'), ('item', 'Item', 'text'), ('sent', 'Sent', 'number'), ('used', 'Used', 'number'),
                 ('at_customer', 'At the customer', 'number'), ('value', 'Value at cost', 'number'), ('to_invoice', 'Used, not invoiced', 'number')], rows, {'filters': ['customer']})

    # ---- v1.83.3.3 billing
    from .models import DunningLetter, Milestone

    def milestones(run):
        rows = [{'order': m.order.number, 'customer': str(m.order.partner), 'milestone': m.name, 'due': m.due_date, 'amount': f(S.milestone_amount(m)),
                 'status': m.get_status_display(), 'invoice': m.invoice.doc_number if m.invoice_id else '', '_url': f'{page}r/order/{m.order_id}'}
                for m in Milestone.objects.exclude(order__status__in=('cancelled', 'lost')).select_related('order__partner', 'invoice')]
        return ([('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('milestone', 'Milestone', 'text'), ('due', 'Due', 'date'), ('amount', 'Amount (net)', 'number'),
                 ('status', 'Status', 'text'), ('invoice', 'Invoice', 'text')], rows, {'filters': ['status', 'customer']})

    def retentions(run):
        rows = [{'order': o.number, 'customer': str(o.partner), 'percent': f(o.retention_pct), 'held': f(o.retention_held), 'released': f(o.retention_released),
                 'still_held': f(o.retention_held - o.retention_released), '_url': f'{page}r/order/{o.pk}'}
                for o in Order.objects.filter(retention_held__gt=0).select_related('partner')]
        return ([('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('percent', 'Retention %', 'number'), ('held', 'Held', 'number'), ('released', 'Released', 'number'),
                 ('still_held', 'Still held', 'number')], rows, {'no_totals': ('percent',)})

    def recurring(run):
        rows = [{'order': o.number, 'customer': str(o.partner), 'every': o.get_recur_every_display(), 'next': o.recur_next, 'until': o.recur_until, 'net': f(o.net),
                 'invoiced': f(o.invoiced), '_url': f'{page}r/order/{o.pk}'}
                for o in Order.objects.filter(billing='recurring').exclude(status__in=('cancelled', 'lost', 'closed')).select_related('partner')]
        return ([('order', 'Order', 'text'), ('customer', 'Customer', 'text'), ('every', 'Every', 'text'), ('next', 'Next invoice', 'date'), ('until', 'Until', 'date'),
                 ('net', 'Each period (net)', 'number'), ('invoiced', 'Invoiced so far', 'number')], rows)

    def dunning(run):
        rows = [{'letter': x.number, 'date': x.date, 'customer': str(x.partner), 'level': str(x.level), 'overdue': f(x.total), 'days': x.days,
                 'sent': x.sent_at.date() if x.sent_at else None, '_url': f'{page}r/dunning/{x.pk}'}
                for x in DunningLetter.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('partner', 'level')]
        return ([('letter', 'Letter', 'text'), ('date', 'Date', 'date'), ('customer', 'Customer', 'text'), ('level', 'Level', 'text'), ('overdue', 'Overdue', 'number'),
                 ('days', 'Oldest (days)', 'number'), ('sent', 'E-mailed', 'date')], rows, {'no_totals': ('days',), 'filters': ['level', 'customer']})

    # ---- v1.83.3.4 KPIs, commission runs, warranties
    from .models import Warranty

    def kpis(run):
        rows = []
        d = run.date_from.replace(day=1)
        while d <= run.date_to:
            end = S._add_months(d, 1) - _date.resolution
            k = S.kpis(d, min(end, run.date_to))
            back = sum((x['net'] for x in returned(run, d, min(end, run.date_to))), Decimal(0))   # v1.106.9 (F6) net of returns
            rows.append({'month': d.strftime('%Y-%m'), 'orders': k['orders'], 'net': f(k['net'] - back), 'margin_pct': k['margin_pct'], 'avg_discount': k['avg_discount'],
                         'win_rate': k['win_rate'], 'days_to_confirm': k['days_to_confirm'], 'on_time_pct': k['on_time_pct']})
            d = S._add_months(d, 1)
        return ([('month', 'Month', 'text'), ('orders', 'Orders', 'number'), ('net', 'Net sales (after returns)', 'number'), ('margin_pct', 'Margin %', 'number'),
                 ('avg_discount', 'Average discount %', 'number'), ('win_rate', 'Quotations won %', 'number'), ('days_to_confirm', 'Days to confirm', 'number'),
                 ('on_time_pct', 'On-time deliveries %', 'number')], rows, {'no_totals': ('margin_pct', 'avg_discount', 'win_rate', 'days_to_confirm', 'on_time_pct')})


    def warranties(run):
        on = _date.today()
        rows = [{'serial': w.serial, 'item': str(w.product), 'customer': str(w.partner), 'start': w.start, 'end': w.end, 'state': 'Under warranty' if w.end >= on else 'Ended',
                 'claims': len(w.claims or []), '_url': f'{page}r/warranty/{w.pk}'} for w in Warranty.objects.select_related('product', 'partner')]
        return ([('serial', 'Serial number', 'text'), ('item', 'Item', 'text'), ('customer', 'Customer', 'text'), ('start', 'From', 'date'), ('end', 'To', 'date'),
                 ('state', 'Warranty', 'text'), ('claims', 'Claims', 'number')], rows, {'filters': ['state', 'item', 'customer']})

    def project_profit(run):   # v1.93.0 (#165)
        from ZeoProjects import erp_links as EL
        ids = sorted({x for x in Order.objects.filter(project__isnull=False).exclude(status='cancelled').values_list('project_id', flat=True)})
        from django.apps import apps
        P = apps.get_model('ProjectManagement', 'Project')
        names = {p.pk: p.title for p in P.objects.filter(pk__in=ids)}
        rows = []
        for pid in ids:
            x = EL.profit(pid, on=run.date_to)
            rows.append({'project': names.get(pid, f'#{pid}'), 'orders': ', '.join(x['orders']), 'contract': f(x['contract']), 'revenue': f(x['revenue']),
                         'billed_pct': f(x['billed_pct']), 'materials': f(x['materials'] + x['delivered_cost']), 'purchases': f(x['purchases']),
                         'production': f(x['production_wip']), 'labour': f(x['labour']), 'expenses': f(x['expenses']), 'cost': f(x['cost']),
                         'margin': f(x['margin']), 'margin_pct': f(x['margin_pct']), 'committed': f(x['committed']), 'budget': f(x['budget']),
                         'budget_left': f(x['budget_left'])})
        return ([('project', 'Project', 'text'), ('orders', 'Sales orders', 'text'), ('contract', 'Contract value', 'number'), ('revenue', 'Invoiced (net)', 'number'),
                 ('billed_pct', 'Billed %', 'number'), ('materials', 'Materials', 'number'), ('purchases', 'Services bought', 'number'),
                 ('production', 'Production in progress', 'number'), ('labour', 'Labour', 'number'), ('expenses', 'Expenses', 'number'), ('cost', 'Cost', 'number'),
                 ('margin', 'Margin', 'number'), ('margin_pct', 'Margin %', 'number'), ('committed', 'Committed (ordered, not billed)', 'number'),
                 ('budget', 'Cost budget', 'number'), ('budget_left', 'Budget left after committed', 'number')], rows,
                {'no_totals': ('billed_pct', 'margin_pct')})

    cred = [a.code('sal_manager'), a.code('sal_credit'), a.code('sal_billing')]
    return {'sal-project-profit': ('Project profitability', 'Sales', 'Each project made from a sales order: contract value, invoiced, costs by source (materials, services, '
                                   'production, labour, expenses), margin, committed purchases and the cost budget left.', project_profit, None, mgr),   # v1.93.0 (#165)
            'sal-credit-exposure': ('Credit exposure', 'Sales', 'Per customer: credit limit, owed, orders not invoiced, available, overdue.', exposure, None, cred),
            'sal-credit-near': ('Customers near the credit limit', 'Sales', 'Customers using 80 % or more of their credit limit.', near_limit, None, cred),
            'sal-credit-days': ('Beyond the credit days', 'Sales', 'Customers with an invoice overdue more than their grace days.', beyond_days, None, cred),
            'sal-credit-log': ('Credit approvals log', 'Sales', 'Credit requests: who asked, the exposure, who approved or rejected.', approvals_log, 'month', cred),
            'sal-kpis': ('Sales KPIs', 'Sales', 'By month: orders, sales, margin, average discount, quotations won, days to confirm and on-time deliveries.', kpis, 'year', codes),
            'sal-warranties': ('Warranties', 'Sales', 'Serial numbers sold with their warranty: from, to, still under warranty and claims.', warranties, None, codes),
            'sal-milestones': ('Billing milestones', 'Sales', 'The milestones of the orders: due, amount, reached and invoiced.', milestones, None, codes),
            'sal-retentions': ('Retentions', 'Sales', 'Retentions held from the invoices of each order, released and still held.', retentions, None, codes),
            'sal-recurring': ('Recurring invoices', 'Sales', 'Subscriptions and contracts: how often, the next invoice and what was invoiced.', recurring, None, codes),
            'sal-dunning': ('Payment reminders', 'Sales', 'The reminders of the period: level, overdue amount, oldest invoice and when it was e-mailed.', dunning, 'month', codes),
            'sal-schedule': ('Delivery schedule', 'Sales', 'Order lines due by date and not delivered, with the days late.', schedule, None, codes),
            'sal-atp': ('Available to promise', 'Sales', 'Each open order line: when it can be delivered – from stock, a purchase order or the lead time – against the promised date.', atp_report, None, codes),
            'sal-shipments': ('Shipments', 'Sales', 'Deliveries with their status, carrier, tracking number, packages and who received them.', shipments, 'month', codes),
            'sal-consignment': ('Consignment stock at customers', 'Sales', 'Goods at the customers on consignment: sent, used, still there (at cost) and used but not invoiced.', consignment, None, codes),
            'sal-agreements': ('Price agreements', 'Sales', 'Each agreement: the commitment and what was used of it, the volume rebate earned, credited and due.', agreements, 'year', codes),
            'sal-blankets': ('Blanket orders', 'Sales', 'Each blanket order line: ordered, called off and left.', blankets, None, codes),
            'sal-holds': ('Orders on hold', 'Sales', 'Quotations waiting for approval or on credit hold, and orders stopped for a reason: since when and who releases them.', holds, None, codes),
            'sal-price-history': ('Price history', 'Sales', "Changes of the items' list prices, costs and price-book prices: who, when, from and to.", price_history, 'month', codes),
            'sal-margin-sim': ('Margin simulation', 'Sales', 'The sales of the period with the prices and costs changed by a %: the margin before and after, per item.', margin_sim, 'year', mgr),
            'sal-by-customer': ('Sales by customer', 'Sales', 'Orders, sales, cost and margin per customer.', by('customer', 'Customer'), 'month', codes),
            'sal-by-item': ('Sales by item', 'Sales', 'Quantity, sales, cost and margin per item.', by_item, 'month', codes),
            'sal-by-salesperson': ('Sales by salesperson', 'Sales', 'Orders, sales and margin per salesperson.', by('salesperson', 'Salesperson'), 'month', codes),
            'sal-by-ship-to': ('Sales by ship-to', 'Sales', 'Orders and sales per ship-to emirate, city and address (site).', by_ship_to, 'month', codes),   # v1.89.0 (#196)
            'sal-by-month': ('Sales by month', 'Sales', 'Orders, sales and margin per month.', by('month', 'Month'), 'year', codes),
            'sal-backorders': ('Backorders', 'Sales', 'Confirmed order lines not delivered yet.', backorders, None, codes),
            'sal-to-invoice': ('Delivered, not invoiced', 'Sales', 'Orders with goods delivered and not invoiced yet.', to_invoice, None, codes),
            'sal-conversion': ('Quotation conversion', 'Sales', 'Quotations, won and lost per salesperson.', conversion, 'month', codes),
            'sal-commissions': ('Commissions', 'Sales', 'Commission per salesperson and invoice: earned, waiting, paid.', commissions, 'month', mgr),
            'sal-comm-by-month': ('Commission by salesperson and month', 'Sales', 'The commission base and commission of each salesperson per month.', comm_by_month, 'year', mgr),
            'sal-vs-target': ('Sales vs target', 'Sales', 'The net sales of each salesperson against the month\'s target.', vs_target, 'month', codes),
            'sal-comm-unpaid': ('Unpaid commission', 'Sales', 'Commission earned or approved and not paid yet (with target bonuses).', unpaid, None, mgr)}
