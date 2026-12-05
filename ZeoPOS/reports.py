"""v1.94.0 POS reports in the report centre: sales by day, hour, store, cashier, item and category (bills, average bill, items, margin),
payment mix, discounts / voids / returns, Z reports, cash over and short, gift card liability; v1.96.0 table turnover, kitchen times,
menu engineering; v1.97.0 stores combined, loyalty, promotions."""


def pos_reports(a, page):
    from . import fnb as F
    from . import services as S
    from .models import GiftCard, LoyaltyMember, POSEvent, Sale, Shift
    codes = [a.code(r) for r, _ in a.roles]
    mgr = [a.code('pos_manager'), a.code('pos_supervisor')]
    SALE_COLS = [('key', 'Group', 'text'), ('bills', 'Bills', 'number'), ('qty', 'Items', 'number'), ('net', 'Before VAT', 'number'), ('vat', 'VAT', 'number'),
                 ('total', 'Total', 'number'), ('discount', 'Discounts', 'number'), ('margin', 'Margin', 'number'), ('margin_pct', 'Margin %', 'number'),
                 ('average_bill', 'Average bill', 'number')]

    def by(group, label):
        def fn(run):
            cols = [(k, label if k == 'key' else lb, t) for k, lb, t in SALE_COLS]
            return cols, S.sales_report(run.date_from, run.date_to, group=group), {'no_totals': ('margin_pct', 'average_bill')}
        return fn

    def payments(run):
        return [('method', 'Method', 'text'), ('amount', 'Amount', 'number')], S.payment_mix(run.date_from, run.date_to)

    def exceptions(run):
        rows = [{'at': e.at, 'what': e.model.replace('audit.', ''), 'text': e.text} for e in POSEvent.objects.filter(
            model__startswith='audit.', at__date__gte=run.date_from, at__date__lte=run.date_to).exclude(model='audit.post')[:2000]]
        return [('at', 'When', 'datetime'), ('what', 'What', 'text'), ('text', 'Details', 'text')], rows, {'filters': ['what']}

    def returns(run):
        rows = [{'number': s.number, 'date': s.business_date, 'store': str(s.store), 'cashier': str(s.cashier or ''), 'original': s.original.number if s.original_id else 'no receipt',
                 'amount': float(-s.total), 'approved': str(s.approved_by or ''), '_url': f'{page}r/sale/{s.pk}'}
                for s in Sale.objects.filter(kind='return', status='done', business_date__gte=run.date_from, business_date__lte=run.date_to).select_related(
                    'store', 'cashier', 'original', 'approved_by')]
        return ([('number', 'Return', 'text'), ('date', 'Date', 'date'), ('store', 'Store', 'text'), ('cashier', 'Cashier', 'text'), ('original', 'Receipt', 'text'),
                 ('amount', 'Refund', 'number'), ('approved', 'Approved by', 'text')], rows)

    def zreports(run):
        rows = [{'shift': s.number, 'z': s.z_no, 'store': str(s.store), 'register': str(s.register), 'cashier': str(s.cashier), 'closed': s.closed_at,
                 'sales': (s.totals or {}).get('total'), 'expected': float(s.expected_cash), 'counted': float(s.counted_cash or 0), 'over_short': float(s.over_short),
                 'status': s.get_status_display(), 'posted': s.invoice_ref, '_url': f'{page}r/shift/{s.pk}'}
                for s in Shift.objects.filter(status__in=('closed', 'posted'), business_date__gte=run.date_from, business_date__lte=run.date_to).select_related(
                    'store', 'register', 'cashier')]
        return ([('shift', 'Shift', 'text'), ('z', 'Z', 'number'), ('store', 'Store', 'text'), ('register', 'Register', 'text'), ('cashier', 'Cashier', 'text'),
                 ('closed', 'Closed', 'datetime'), ('sales', 'Takings', 'number'), ('expected', 'Expected cash', 'number'), ('counted', 'Counted', 'number'),
                 ('over_short', 'Over / short', 'number'), ('status', 'Status', 'text'), ('posted', 'Accounting', 'text')], rows, {'no_totals': ('z',), 'filters': ['store', 'cashier']})

    def liability(run):
        rows = [{'code': c.code, 'kind': c.get_kind_display(), 'customer': str(c.customer or ''), 'initial': float(c.initial), 'balance': float(c.balance),
                 'expires': c.expires, 'status': c.get_status_display()} for c in GiftCard.objects.filter(status='active', balance__gt=0).select_related('customer')]
        return ([('code', 'Card', 'text'), ('kind', 'Kind', 'text'), ('customer', 'Customer', 'text'), ('initial', 'Loaded', 'number'), ('balance', 'Balance', 'number'),
                 ('expires', 'Expires', 'date'), ('status', 'Status', 'text')], rows, {'filters': ['kind']})

    def tables(run):
        return ([('table', 'Table', 'text'), ('bills', 'Bills', 'number'), ('covers', 'Covers', 'number'), ('sales', 'Sales', 'number'), ('per_cover', 'Per cover', 'number')],
                F.table_turnover(run.date_from, run.date_to), {'no_totals': ('per_cover',)})

    def kitchen(run):
        return ([('station', 'Station', 'text'), ('tickets', 'Tickets', 'number'), ('average', 'Average minutes', 'number'), ('target', 'Target', 'number'),
                 ('late', 'Late', 'number')], F.kitchen_times(run.date_from, run.date_to), {'no_totals': ('average', 'target')})

    def menu(run):
        return ([('key', 'Item', 'text'), ('qty', 'Sold', 'number'), ('net', 'Sales', 'number'), ('margin', 'Margin', 'number'), ('unit_margin', 'Margin each', 'number'),
                 ('class', 'Class', 'text')], F.menu_engineering(run.date_from, run.date_to), {'no_totals': ('unit_margin',), 'filters': ['class']})

    def stores(run):
        from .growth import combined
        return ([('store', 'Store', 'text'), ('bills', 'Bills', 'number'), ('net', 'Before VAT', 'number'), ('vat', 'VAT', 'number'), ('total', 'Total', 'number')],
                combined(run.date_from, run.date_to))

    def loyalty(run):
        rows = [{'card': m.card_no, 'customer': str(m.customer), 'tier': str(m.tier or ''), 'points': m.points, 'spend': float(m.spend_12m)}
                for m in LoyaltyMember.objects.filter(is_active=True).select_related('customer', 'tier').order_by('-spend_12m', 'pk')[:2000]]
        return ([('card', 'Card', 'text'), ('customer', 'Customer', 'text'), ('tier', 'Tier', 'text'), ('points', 'Points', 'number'), ('spend', 'Spend 12 months', 'number')],
                rows, {'filters': ['tier']})

    def forecast(run):   # v1.98.0
        from .models import Store
        from .more import forecast as fc
        rows = []
        for st in Store.objects.filter(is_active=True):
            rows += [dict(r, store=str(st)) for r in fc(st)]
        return ([('store', 'Store', 'text'), ('item', 'Item', 'text'), ('per_day', 'Sold a day', 'number'), ('on_hand', 'On hand', 'number'), ('days_left', 'Days left', 'number'),
                 ('lead_days', 'Days to arrive', 'number'), ('suggested', 'Suggested order', 'number')], rows, {'no_totals': ('per_day', 'days_left', 'lead_days'), 'filters': ['store']})

    def brands(run):
        from .more import brand_sales
        return ([('brand', 'Brand', 'text'), ('receipts', 'Receipts', 'number'), ('sales', 'Sales', 'number'), ('vat', 'VAT', 'number')], brand_sales(run.date_from, run.date_to))

    def answers(run):
        from .more import answers_report
        return ([('question', 'Question', 'text'), ('answer', 'Answer', 'text'), ('sales', 'Sales', 'number')], answers_report(run.date_from, run.date_to), {'filters': ['question']})

    def mix(run):
        # v1.106.13 one grouped query for the period (it was one query per day and store: 4.4 s over six months) – the same rows in
        # the same order: day, the stores as listed, the items by total (as S.product_mix)
        from django.db.models import Sum
        from .models import Store, SaleLine
        stores = list(Store.objects.filter(is_active=True))
        pos = {st.pk: i for i, st in enumerate(stores)}
        name = {st.pk: str(st) for st in stores}
        q = (SaleLine.objects.filter(sale__store_id__in=list(pos), sale__business_date__gte=run.date_from, sale__business_date__lte=run.date_to,
                                     sale__status='done')
             .values('sale__business_date', 'sale__store_id', 'product__number', 'name')
             .annotate(qty=Sum('qty'), net=Sum('net'), total=Sum('total')).order_by())
        got = sorted(q, key=lambda r: (r['sale__business_date'], pos[r['sale__store_id']], -(r['total'] or 0)))
        rows = [{'code': r['product__number'] or '', 'item': r['name'], 'qty': float(r['qty'] or 0), 'net': float(r['net'] or 0),
                 'total': float(r['total'] or 0), 'day': r['sale__business_date'], 'store': name[r['sale__store_id']]} for r in got]
        return ([('day', 'Day', 'date'), ('store', 'Store', 'text'), ('item', 'Item', 'text'), ('qty', 'Qty', 'number'), ('net', 'Before VAT', 'number'), ('total', 'Total', 'number')],
                rows, {'filters': ['store']})

    return {'pos-forecast': ('POS forecast reorder', 'POS', 'Suggested orders: sales per day × (days until the goods arrive + days of cover) − stock on hand.', forecast, None, mgr),
            'pos-brands': ('POS sales by brand', 'POS', 'Receipts and sales of each brand of the kitchen.', brands, 'month', mgr),
            'pos-answers': ('POS answers to the prompts', 'POS', 'The answers given at the till – survey, how they heard of us, references.', answers, 'month', mgr),
            'pos-mix': ('POS product mix', 'POS', 'Items sold per day and store.', mix, 'month', mgr),
            'pos-day': ('POS sales by day', 'POS', 'Bills, items, sales before VAT, VAT, discounts, margin and average bill per day.', by('day', 'Day'), 'month', codes),
            'pos-hour': ('POS sales by hour', 'POS', 'When the stores sell: bills and sales per hour of the day.', by('hour', 'Hour'), 'month', codes),
            'pos-store': ('POS sales by store', 'POS', 'Sales, margin and average bill per store.', by('store', 'Store'), 'month', codes),
            'pos-cashier': ('POS sales by cashier', 'POS', 'Bills, sales, discounts and average bill per cashier.', by('cashier', 'Cashier'), 'month', mgr),
            'pos-item': ('POS sales by item', 'POS', 'Quantity, sales and margin per item.', by('item', 'Item'), 'month', codes),
            'pos-category': ('POS sales by category', 'POS', 'Sales and margin per item category.', by('category', 'Category'), 'month', codes),
            'pos-payments': ('POS payment mix', 'POS', 'Takings by payment method.', payments, 'month', mgr),
            'pos-exceptions': ('POS voids, no-sales and approvals', 'POS', 'The audit log of the tills: voids, lines taken off, drawer opened, price changes, PINs, alerts.',
                               exceptions, 'month', mgr),
            'pos-returns': ('POS returns', 'POS', 'Every return with its receipt, refund and approval.', returns, 'month', mgr),
            'pos-z': ('POS Z reports and cash', 'POS', 'Each shift: takings, expected and counted cash, over / short, the posting in Accounting.', zreports, 'month', mgr),
            'pos-giftcards': ('POS gift card and store credit liability', 'POS', 'Cards with a balance – the liability in Accounting.', liability, None, mgr),
            'pos-tables': ('POS table turnover', 'POS', 'Bills, covers and sales per table (restaurant).', tables, 'month', codes),
            'pos-kitchen': ('POS kitchen times', 'POS', 'Tickets, average cooking time and late tickets per kitchen station.', kitchen, 'month', codes),
            'pos-menu': ('POS menu engineering', 'POS', 'Stars, plough-horses, puzzles and dogs: popularity × margin of each menu item.', menu, 'month', mgr),
            'pos-stores': ('POS stores combined', 'POS', 'All stores side by side.', stores, 'month', mgr),
            'pos-loyalty': ('POS loyalty members', 'POS', 'Members, tier, points and spend of the last 12 months.', loyalty, None, mgr)}
