"""v1.78.0 Purchase reports in the report centre: purchases by supplier, item and month, open orders to receive, received not billed,
bills that did not match, supplier performance, price history."""
from collections import defaultdict
from decimal import Decimal


def purchase_reports(a, page):
    from .models import Bill, Order, OrderLine
    codes = [a.code(r) for r, _ in a.roles]
    mgr = [a.code('pur_manager')]
    DONE = ('approved', 'sent', 'part_received', 'received', 'billed', 'closed')

    def f(x):
        return float(x or 0)

    def qp(run):
        return getattr(getattr(run, 'request', None), 'query_params', {}) or {}

    def orders(run):
        qs = Order.objects.filter(status__in=DONE, date__gte=run.date_from, date__lte=run.date_to)
        b = getattr(run, 'branches', None)
        if b:
            from zeo.appkit.engine import branch_q   # v1.106.9 a picked branch: only its orders (records without a branch in none)
            qs = qs.filter(branch_q(Order, list(b), 'branch', strict=getattr(run, 'branch_strict', False)))
        return qs

    def by(key, label):
        def fn(run):
            agg = defaultdict(lambda: {'orders': 0, 'net': Decimal(0), 'vat': Decimal(0), 'billed': Decimal(0)})
            for o in orders(run).select_related('supplier'):
                k = {'supplier': str(o.supplier), 'month': o.date.strftime('%Y-%m'), 'branch': str(o.branch or '–')}[key]
                agg[k]['orders'] += 1
                agg[k]['net'] += o.net
                agg[k]['vat'] += o.vat
                agg[k]['billed'] += o.billed
            rows = [{key: k, 'orders': v['orders'], 'net': f(v['net']), 'vat': f(v['vat']), 'billed': f(v['billed'])} for k, v in sorted(agg.items())]
            return [(key, label, 'text'), ('orders', 'Orders', 'number'), ('net', 'Purchases (net)', 'number'), ('vat', 'VAT', 'number'), ('billed', 'Billed', 'number')], rows
        return fn

    def by_item(run):
        agg = defaultdict(lambda: {'qty': Decimal(0), 'net': Decimal(0), 'low': None, 'high': None})
        for ln in OrderLine.items.filter(order__in=orders(run)).select_related('product'):
            k = str(ln.product or ln.description)
            v = agg[k]
            v['qty'] += ln.qty
            v['net'] += ln.net
            v['low'] = ln.price if v['low'] is None else min(v['low'], ln.price)
            v['high'] = ln.price if v['high'] is None else max(v['high'], ln.price)
        rows = [{'item': k, 'qty': f(v['qty']), 'net': f(v['net']), 'avg': round(f(v['net']) / f(v['qty']), 4) if v['qty'] else None, 'low': f(v['low']), 'high': f(v['high'])}
                for k, v in sorted(agg.items(), key=lambda x: -x[1]['net'])]
        return ([('item', 'Item', 'text'), ('qty', 'Quantity', 'number'), ('net', 'Purchases (net)', 'number'), ('avg', 'Average price', 'number'), ('low', 'Lowest price', 'number'),
                 ('high', 'Highest price', 'number')], rows, {'no_totals': ('avg', 'low', 'high')})

    def to_receive(run):
        rows = []
        for ln in OrderLine.items.filter(order__status__in=('approved', 'sent', 'part_received')).select_related('order__supplier', 'product'):
            left = ln.qty - ln.received
            if left > 0:
                rows.append({'order': ln.order.number, 'supplier': str(ln.order.supplier), 'item': ln.description, 'ordered': f(ln.qty), 'received': f(ln.received),
                             'to_receive': f(left), 'expected': ln.order.expected_date, '_url': f'{page}r/order/{ln.order_id}'})
        return ([('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('item', 'Item', 'text'), ('ordered', 'Ordered', 'number'), ('received', 'Received', 'number'),
                 ('to_receive', 'To receive', 'number'), ('expected', 'Expected', 'date')], rows)

    def grni(run):
        rows = []
        for o in Order.objects.filter(status__in=('approved', 'sent', 'part_received', 'received')).select_related('supplier'):
            amt = sum(((ln.received - ln.billed_qty - ln.returned) * ln.price * (1 - ln.discount / 100) for ln in o.lines.all() if ln.received > ln.billed_qty + ln.returned), Decimal(0))
            if amt > 0:
                rows.append({'order': o.number, 'supplier': str(o.supplier), 'received_not_billed': f(amt), '_url': f'{page}r/order/{o.pk}'})
        return [('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('received_not_billed', 'Received, not billed (net)', 'number')], rows

    def mismatches(run):
        rows = []
        for b in Bill.objects.filter(kind='bill', date__gte=run.date_from, date__lte=run.date_to).select_related('order__supplier'):
            for m in b.match or []:
                if not (m.get('qty_ok') and m.get('price_ok')):
                    rows.append({'bill': b.doc_number, 'supplier': str(b.order.supplier), 'order': b.order.number, 'item': m.get('item'), 'received': m.get('received'),
                                 'billed': m.get('bill_qty'), 'order_price': m.get('order_price'), 'bill_price': m.get('bill_price')})
        return ([('bill', 'Bill', 'text'), ('supplier', 'Supplier', 'text'), ('order', 'Order', 'text'), ('item', 'Item', 'text'), ('received', 'Received', 'number'),
                 ('billed', 'Billed', 'number'), ('order_price', 'Order price', 'number'), ('bill_price', 'Bill price', 'number')], rows,
                {'no_totals': ('order_price', 'bill_price'), 'empty_ok': 'Every bill matched what was received, at the order price.'})   # v1.107.14

    def performance(run):
        from .services import supplier_performance
        rows = supplier_performance(run.date_from, run.date_to)
        return ([('supplier', 'Supplier', 'text'), ('spend', 'Purchases (net)', 'number'), ('receipts', 'Receipts', 'number'), ('on_time_pct', 'On time %', 'number'),
                 ('avg_lead_days', 'Average days to receive', 'number'), ('returned', 'Returned', 'number')], rows, {'no_totals': ('on_time_pct', 'avg_lead_days')})

    # ---- v1.83.3.5 supplier documents, agreements, amendments, tenders
    from datetime import date as _date
    from . import services as S
    from .models import OrderVersion, SupplierAgreement, Tender

    def documents(run):
        on = _date.today()
        rows = [{'supplier': str(x.profile.partner), 'status': x.profile.get_status_display(), 'document': x.get_kind_display(), 'number': x.number, 'expiry': x.expiry,
                 'days': (x.expiry - on).days, 'state': 'Expired' if x.expiry < on else 'Expires soon', '_url': f'{page}r/supplierprofile/{x.profile_id}'}
                for x in S.expiring_documents(on, 60)]
        return ([('supplier', 'Supplier', 'text'), ('status', 'Supplier status', 'text'), ('document', 'Document', 'text'), ('number', 'Number', 'text'), ('expiry', 'Expiry', 'date'),
                 ('days', 'Days left', 'number'), ('state', 'State', 'text')], rows, {'no_totals': ('days',), 'filters': ['state', 'supplier']})

    def agreements(run):
        rows = []
        for ag in SupplierAgreement.objects.exclude(status='cancelled').select_related('supplier'):
            u = S.agreement_use(ag)
            r = S.rebate_due(ag, min(run.date_to, ag.date_to or run.date_to)) if ag.rebate_tiers else None
            rows.append({'agreement': ag.number or 'Draft', 'supplier': str(ag.supplier), 'from': ag.date_from, 'to': ag.date_to, 'status': ag.get_status_display(),
                         'committed': f(ag.commitment_amount) if ag.commitment_amount else None, 'ordered': f(u['net']), 'used_pct': u['pct'],
                         'rebate': f(r['rebate']) if r else None, 'claimed': f(ag.rebate_claimed), 'due': f(r['due']) if r else None, '_url': f'{page}r/suppagreement/{ag.pk}'})
        return ([('agreement', 'Agreement', 'text'), ('supplier', 'Supplier', 'text'), ('from', 'From', 'date'), ('to', 'To', 'date'), ('status', 'Status', 'text'),
                 ('committed', 'Committed', 'number'), ('ordered', 'Ordered', 'number'), ('used_pct', 'Used %', 'number'), ('rebate', 'Rebate earned', 'number'),
                 ('claimed', 'Claimed', 'number'), ('due', 'Rebate due', 'number')], rows, {'no_totals': ('used_pct',)})

    def amendments(run):
        rows = [{'order': v.order.number, 'supplier': str(v.order.supplier), 'version': v.version, 'date': v.at.date(), 'by': str(v.by or ''), 'reason': v.reason,
                 'total_then': f(v.total), 'total_now': f(v.order.total), 'change': f(v.order.total - v.total), '_url': f'{page}r/order/{v.order_id}'}
                for v in OrderVersion.objects.filter(at__date__gte=run.date_from, at__date__lte=run.date_to).select_related('order__supplier', 'by')]
        return ([('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('version', 'Version kept', 'number'), ('date', 'Amended', 'date'), ('by', 'By', 'text'),
                 ('reason', 'Reason', 'text'), ('total_then', 'Total then', 'number'), ('total_now', 'Total now', 'number'), ('change', 'Change', 'number')], rows,
                {'no_totals': ('version',)})

    def tenders(run):
        rows = []
        for t in Tender.objects.filter(closing__gte=run.date_from, closing__lte=run.date_to):
            for b in t.bids.select_related('supplier'):
                rows.append({'tender': t.number, 'title': t.title, 'closing': t.closing, 'status': t.get_status_display(), 'supplier': str(b.supplier),
                             'total': f(b.total) if t.status != 'open' else None, 'score': float(b.score) if b.score is not None and t.status != 'open' else None,
                             'awarded': 'Awarded' if t.awarded_to_id == b.supplier_id else '', '_url': f'{page}r/tender/{t.pk}'})
        return ([('tender', 'Tender', 'text'), ('title', 'Title', 'text'), ('closing', 'Closing', 'date'), ('status', 'Status', 'text'), ('supplier', 'Supplier', 'text'),
                 ('total', 'Bid', 'number'), ('score', 'Score', 'number'), ('awarded', '', 'text')], rows, {'no_totals': ('score',)})

    # ---- v1.83.3.6 spend, scorecard, GRNI against the ledger, shipments, held bills
    from django.db.models import Q
    from .models import Shipment

    def spend(run):
        q = qp(run)
        by_ = q.get('by') if q.get('by') in ('supplier', 'category', 'month') else 'supplier'
        agg = defaultdict(lambda: Decimal(0))
        for ln in OrderLine.objects.filter(order__status__in=DONE, order__date__gte=run.date_from, order__date__lte=run.date_to).select_related('order__supplier', 'product__category'):
            k = str(ln.order.supplier) if by_ == 'supplier' else (str(ln.product.category) if ln.product_id and ln.product.category_id else 'No category') if by_ == 'category' else ln.order.date.strftime('%Y-%m')
            agg[k] += ln.net
        tot = sum(agg.values(), Decimal(0))
        rows, cum = [], Decimal(0)
        for k, v in sorted(agg.items(), key=lambda kv: -kv[1]):
            cum += v
            rows.append({'what': k, 'spend': f(v), 'share': round(float(v / tot * 100), 1) if tot else None, 'cumulative': round(float(cum / tot * 100), 1) if tot else None})
        lab = {'supplier': 'Supplier', 'category': 'Category', 'month': 'Month'}[by_]
        opts = [{'key': 'by', 'label': 'By', 'value': by_, 'choices': [{'value': 'supplier', 'label': 'Supplier'}, {'value': 'category', 'label': 'Category'},
                                                                         {'value': 'month', 'label': 'Month'}]}]
        return ([('what', lab, 'text'), ('spend', 'Spend (net)', 'number'), ('share', 'Share %', 'number'), ('cumulative', 'Cumulative %', 'number')], rows,
                {'no_totals': ('share', 'cumulative'), 'options': opts})

    def scorecard(run):
        rows = S.scorecard(run.date_from, run.date_to)
        return ([('supplier', 'Supplier', 'text'), ('receipts', 'Receipts', 'number'), ('on_time_pct', 'On time %', 'number'), ('accepted_pct', 'Accepted %', 'number'),
                 ('variance_pct', 'Price variance %', 'number'), ('disputes', 'Disputes', 'number'), ('score', 'Score', 'number')], rows,
                {'no_totals': ('on_time_pct', 'accepted_pct', 'variance_pct', 'score')})

    def grni_tie(run):
        rows, t = S.grni_tie(run.date_to)
        out = [{'order': x['order'], 'supplier': x['supplier'], 'item': x['item'], 'received': f(x['received']), 'billed': f(x['billed']), 'open': f(x['open']), 'value': f(x['value'])}
               for x in rows]
        out += [{'order': '', 'supplier': '', 'item': 'Received not billed (the order lines)', 'received': None, 'billed': None, 'open': None, 'value': f(t['orders'])},
                {'order': '', 'supplier': '', 'item': 'GRNI in the ledger', 'received': None, 'billed': None, 'open': None, 'value': f(t['gl'])},
                {'order': '', 'supplier': '', 'item': 'Difference', 'received': None, 'billed': None, 'open': None, 'value': f(t['difference'])}]
        return ([('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('item', 'Item', 'text'), ('received', 'Received', 'number'), ('billed', 'Billed', 'number'),
                 ('open', 'Not billed', 'number'), ('value', 'Value (order price)', 'number')], out,
                {'no_totals': ('received', 'billed', 'open', 'value'), 'notes': [f'Received not billed at {run.date_to:%d/%m/%Y}: {t["orders"]:,.2f}; GRNI in the ledger: {t["gl"]:,.2f}; '
                                                                        f'difference: {t["difference"]:,.2f}.']})

    def shipments(run):
        rows = [{'shipment': x.number, 'mode': x.get_mode_display(), 'bl_awb': x.bl_awb, 'container': x.container, 'eta': x.eta, 'status': x.get_status_display(),
                 'orders': x.orders.count(), 'declaration': x.declaration, 'duty': f(x.duty), 'import_vat': f(x.import_vat), 'estimate': x.estimate_doc, 'actual': x.actual_doc,
                 '_url': f'{page}r/shipment/{x.pk}'} for x in Shipment.objects.filter(Q(eta__isnull=True) | Q(eta__gte=run.date_from, eta__lte=run.date_to))]
        return ([('shipment', 'Shipment', 'text'), ('mode', 'Mode', 'text'), ('bl_awb', 'BL / AWB', 'text'), ('container', 'Container', 'text'), ('eta', 'Arrives', 'date'),
                 ('status', 'Status', 'text'), ('orders', 'Orders', 'number'), ('declaration', 'Declaration', 'text'), ('duty', 'Duty', 'number'), ('import_vat', 'Import VAT', 'number'),
                 ('estimate', 'Estimate', 'text'), ('actual', 'Actual', 'text')], rows, {'filters': ['status', 'mode']})

    def held(run):
        rows = [{'bill': b.doc_number, 'order': b.order.number, 'supplier': str(b.order.supplier), 'ref': b.supplier_ref, 'date': b.date, 'total': f(b.total),
                 'status': b.get_status_display(), 'reason': b.hold_reason, '_url': f'{page}r/bill/{b.pk}'}
                for b in Bill.objects.filter(status__in=('hold', 'disputed')).select_related('order__supplier')]
        return ([('bill', 'Bill', 'text'), ('order', 'Order', 'text'), ('supplier', 'Supplier', 'text'), ('ref', 'Supplier invoice', 'text'), ('date', 'Date', 'date'),
                 ('total', 'Total', 'number'), ('status', 'Status', 'text'), ('reason', 'Reason', 'text')], rows)

    return {'pur-spend': ('Spend analysis', 'Purchase', 'Spend by supplier, category or month with its share and the cumulative share (the few suppliers that make most of it).', spend, 'year', codes),
            'pur-scorecard': ('Supplier scorecard', 'Purchase', 'Per supplier: on-time receipts, accepted at the quality check, price variance, disputes and a score.', scorecard, 'year', codes),
            'pur-grni-tie': ('Received not billed against the ledger', 'Purchase', 'The order lines received and not billed at the date (order price) against the GRNI account.', grni_tie, 'month', codes),
            'pur-shipments': ('Import shipments', 'Purchase', 'Shipments with their waybill, container, arrival, customs and landed costs.', shipments, 'year', codes),
            'pur-held-bills': ('Bills on hold or disputed', 'Purchase', 'Supplier bills left out of the payment runs and why.', held, None, codes),
            'pur-supplier-docs': ('Supplier documents expiring', 'Purchase', 'Supplier documents expired or expiring in the next 60 days.', documents, None, codes),
            'pur-agreements': ('Supplier agreements', 'Purchase', 'Each agreement: committed, ordered against it, the rebate earned, claimed and due.', agreements, 'year', codes),
            'pur-amendments': ('Order amendments', 'Purchase', 'Purchase orders amended: the version kept, why, by whom and the change in the total.', amendments, 'month', codes),
            'pur-tenders': ('Tenders', 'Purchase', 'The bids of each tender with their totals and scores (shown once opened).', tenders, 'year', codes),
            'pur-by-supplier': ('Purchases by supplier', 'Purchase', 'Orders, purchases, VAT and billed per supplier.', by('supplier', 'Supplier'), 'month', codes),
            'pur-by-item': ('Purchases by item', 'Purchase', 'Quantity, purchases and the lowest / highest price per item.', by_item, 'month', codes),
            'pur-by-branch': ('Purchases by receiving branch', 'Purchase', 'Orders, purchases, VAT and billed per branch (Bill to / receiving).',
                              by('branch', 'Branch'), 'month', codes),   # v1.89.0 (#196)
            'pur-by-month': ('Purchases by month', 'Purchase', 'Orders and purchases per month.', by('month', 'Month'), 'year', codes),
            'pur-to-receive': ('Open orders to receive', 'Purchase', 'Approved order lines not received yet.', to_receive, None, codes),
            'pur-grni': ('Received, not billed', 'Purchase', 'Orders with goods received and no supplier bill yet.', grni, None, codes),
            'pur-mismatch': ('Bills that did not match', 'Purchase', 'Bill lines accepted above the received quantity or the order price.', mismatches, 'month', mgr),
            'pur-performance': ('Supplier performance', 'Purchase', 'Spend, on-time receipts, days to receive and returns per supplier.', performance, 'month', codes)}
