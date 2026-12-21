"""v1.79.0 Manufacturing reports in the report centre: production by item, cost of orders (planned and actual), variances, work in
progress, work centre load, material usage."""
from collections import defaultdict
from decimal import Decimal


def mfg_reports(a, page):
    from .models import MaterialLine, Movement, OperationLine, ProductionOrder
    from . import services as S
    codes = [a.code(r) for r, _ in a.roles]
    mgr = [a.code('mfg_manager')]

    def f(x):
        return float(x or 0)

    def by_item(run):
        agg = defaultdict(lambda: {'orders': set(), 'made': Decimal(0), 'scrap': Decimal(0), 'value': Decimal(0)})
        for m in Movement.objects.filter(kind__in=('output', 'scrap'), date__gte=run.date_from, date__lte=run.date_to).select_related('order__product'):
            v = agg[str(m.order.product)]
            v['orders'].add(m.order_id)
            if m.kind == 'output':
                v['made'] += m.qty
                v['value'] += m.value
            else:
                v['scrap'] += m.qty
        rows = [{'item': k, 'orders': len(v['orders']), 'made': f(v['made']), 'scrap': f(v['scrap']), 'value': f(v['value']),
                 'scrap_pct': round(f(v['scrap']) * 100 / (f(v['made']) + f(v['scrap'])), 1) if v['made'] + v['scrap'] else None} for k, v in sorted(agg.items())]
        return ([('item', 'Item', 'text'), ('orders', 'Orders', 'number'), ('made', 'Made', 'number'), ('scrap', 'Scrapped', 'number'), ('scrap_pct', 'Scrap %', 'number'),
                 ('value', 'To stock', 'number')], rows, {'no_totals': ('scrap_pct',)})

    def costs(run):
        rows = []
        for o in ProductionOrder.objects.filter(status__in=('done', 'closed', 'in_progress'), start_date__gte=run.date_from, start_date__lte=run.date_to).select_related('product'):
            act = o.material_cost + o.labour_cost + o.overhead_cost
            rows.append({'order': o.number, 'item': str(o.product), 'made': f(o.done_qty), 'planned_unit': f(o.unit_cost), 'materials': f(o.material_cost),
                         'labour': f(o.labour_cost), 'overhead': f(o.overhead_cost), 'actual_unit': round(f(act) / f(o.done_qty), 4) if o.done_qty else None,
                         'variance': f(o.variance), 'status': o.get_status_display(), '_url': f'{page}r/order/{o.pk}'})
        return ([('order', 'Order', 'text'), ('item', 'Item', 'text'), ('made', 'Made', 'number'), ('planned_unit', 'Planned per unit', 'number'), ('materials', 'Materials', 'number'),
                 ('labour', 'Labour and machine', 'number'), ('overhead', 'Overhead', 'number'), ('actual_unit', 'Actual per unit', 'number'), ('variance', 'Variance', 'number'),
                 ('status', 'Status', 'text')], rows, {'no_totals': ('planned_unit', 'actual_unit'), 'filters': ['status']})

    def variances(run):
        rows = []
        for m in Movement.objects.filter(kind='close', date__gte=run.date_from, date__lte=run.date_to).select_related('order__product'):
            o = m.order
            rows.append({'order': o.number, 'item': str(o.product), 'date': m.date, 'made': f(o.done_qty), 'scrapped': f(o.scrap_qty), 'variance': f(m.value), 'entry': m.document})
        return ([('order', 'Order', 'text'), ('item', 'Item', 'text'), ('date', 'Closed', 'date'), ('made', 'Made', 'number'), ('scrapped', 'Scrapped', 'number'),
                 ('variance', 'Variance (+ unfavourable)', 'number'), ('entry', 'Entry', 'text')], rows)

    def variance_types(run):   # v1.96.0 (#248)
        from . import gaps as G
        from .models import VARIANCE_TYPES
        rows = G.by_type_rows(run.date_from, run.date_to)
        return ([('order', 'Order', 'text'), ('item', 'Item', 'text'), ('made', 'Made', 'number'), ('scrapped', 'Scrapped', 'number')]
                + [(k, lab, 'number') for k, lab in VARIANCE_TYPES] + [('total', 'Total (+ unfavourable)', 'number')], rows,
                {'no_totals': ('made', 'scrapped'), 'notes': ['Unfavourable variances are positive. Each type is posted to its own account (Manufacturing set-up).']})

    def scrap_pareto(run):   # v1.96.0 (#254)
        from . import gaps as G
        rows = [{'reason': x['reason'], 'category': x['category'], 'reports': x['reports'], 'qty': f(x['qty']), 'cost': f(x['cost']), 'recovered': f(x['recovered']),
                 'net': f(x['net']), 'cum_pct': f(x['cum_pct'])} for x in G.pareto(run.date_from, run.date_to)]
        return ([('reason', 'Reason', 'text'), ('category', 'Category', 'text'), ('reports', 'Reports', 'number'), ('qty', 'Quantity', 'number'), ('cost', 'Cost', 'number'),
                 ('recovered', 'Recovered', 'number'), ('net', 'Cost of poor quality', 'number'), ('cum_pct', 'Cumulative %', 'number')], rows,
                {'no_totals': ('cum_pct',), 'notes': ['Biggest first: the few reasons that make most of the cost.']})

    # ---- v1.96.0 part 2: yield control (#255), quality (#253), planning (#256)
    def yield_spc(run):
        from . import gaps2 as G2
        from ZeoMasters.models import Product
        ids = ProductionOrder.objects.filter(status__in=('done', 'closed'), kind='standard').order_by().values_list('product_id', flat=True).distinct()
        rows = []
        for p in Product.objects.filter(pk__in=list(ids)).order_by('name'):
            r = G2.spc(p)
            for x in r['points']:
                rows.append({'item': str(p), 'order': x['order'], 'yield': x['yield'], 'mean': r['mean'], 'lcl': r['lcl'], 'ucl': r['ucl'], 'out': 'outside' if x['out'] else ''})
        return ([('item', 'Item', 'text'), ('order', 'Order', 'text'), ('yield', 'Yield %', 'number'), ('mean', 'Mean %', 'number'), ('lcl', 'Lower limit', 'number'),
                 ('ucl', 'Upper limit', 'number'), ('out', 'Out of control', 'text')], rows,
                {'no_totals': ('yield', 'mean', 'lcl', 'ucl'), 'notes': ['Control limits: the mean ± 3 standard deviations of the last 25 batches.']})

    def yield_lot(run):
        from . import gaps2 as G2
        from ZeoMasters.models import Product
        ids = ProductionOrder.objects.filter(status__in=('done', 'closed')).order_by().values_list('product_id', flat=True).distinct()
        rows = []
        for p in Product.objects.filter(pk__in=list(ids)).order_by('name'):
            rows += [{'item': str(p), 'component': x['component'], 'lot': x['lot'], 'batches': x['batches'], 'yield': f(x['yield'])} for x in G2.yield_by_lot(p)]
        return ([('item', 'Item made', 'text'), ('component', 'Main component', 'text'), ('lot', 'Its lot', 'text'), ('batches', 'Batches', 'number'), ('yield', 'Yield %', 'number')],
                rows, {'no_totals': ('yield',)})

    def quality(run):
        from .models import Inspection, Nonconformance
        agg = defaultdict(lambda: {'n': 0, 'pass': 0, 'fail': 0, 'ncr': 0})
        for i in Inspection.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('plan'):
            v = agg[str(i.plan)]
            v['n'] += 1
            v['pass'] += i.result == 'pass'
            v['fail'] += i.result == 'fail'
            v['ncr'] += i.ncrs.count()
        rows = [{'plan': k, 'inspections': v['n'], 'passed': v['pass'], 'failed': v['fail'], 'ncrs': v['ncr'],
                 'pass_pct': round(v['pass'] * 100 / (v['pass'] + v['fail']), 1) if v['pass'] + v['fail'] else None} for k, v in sorted(agg.items())]
        opn = Nonconformance.objects.exclude(status='closed').count()
        return ([('plan', 'Inspection plan', 'text'), ('inspections', 'Inspections', 'number'), ('passed', 'Passed', 'number'), ('failed', 'Failed', 'number'),
                 ('pass_pct', 'Pass %', 'number'), ('ncrs', 'Non-conformances', 'number')], rows, {'no_totals': ('pass_pct',), 'notes': [f'Open non-conformances: {opn}.']})

    def samples(run):
        from .models import RetainedSample
        rows = [{'item': str(x.product), 'lot': x.lot, 'kept_at': x.location, 'taken_on': x.taken_on.isoformat(), 'keep_until': x.keep_until.isoformat(), 'status': x.get_status_display(),
                 '_url': f'{page}r/sample/{x.pk}'} for x in RetainedSample.objects.filter(status='kept').select_related('product')]
        return ([('item', 'Item', 'text'), ('lot', 'Lot', 'text'), ('kept_at', 'Kept at', 'text'), ('taken_on', 'Taken on', 'date'), ('keep_until', 'Keep until', 'date'),
                 ('status', 'Status', 'text')], rows)

    def fc_accuracy(run):
        from . import gaps2 as G2
        rows, summary = G2.forecast_accuracy(run.date_from, run.date_to)
        return ([('item', 'Item', 'text'), ('months', 'Months', 'number'), ('forecast', 'Forecast', 'number'), ('actual', 'Actual sales', 'number'), ('mape', 'MAPE %', 'number'),
                 ('bias', 'Bias %', 'number')], summary, {'no_totals': ('mape', 'bias'), 'notes': ['MAPE: the mean absolute error over the actual; bias: over (+) or under (–) forecast.']})

    def wip(run):
        rows = [{'order': o.number, 'item': str(o.product), 'status': o.get_status_display(), 'materials': f(o.material_cost), 'labour': f(o.labour_cost + o.overhead_cost),
                 'to_stock': f(o.output_value), 'in_wip': f(S.wip(o)), '_url': f'{page}r/order/{o.pk}'}
                for o in ProductionOrder.objects.filter(status__in=('released', 'in_progress', 'done')).select_related('product')]
        return ([('order', 'Order', 'text'), ('item', 'Item', 'text'), ('status', 'Status', 'text'), ('materials', 'Materials', 'number'), ('labour', 'Labour and overhead', 'number'),
                 ('to_stock', 'To stock', 'number'), ('in_wip', 'In work in progress', 'number')], rows)

    def load(run):
        agg = defaultdict(lambda: {'open': Decimal(0), 'done': Decimal(0), 'hpd': Decimal(8)})
        for op in OperationLine.objects.filter(order__status__in=('released', 'in_progress', 'done', 'closed')).select_related('work_centre'):
            v = agg[str(op.work_centre)]
            v['hpd'] = op.work_centre.hours_per_day or Decimal(8)
            if op.done:
                v['done'] += op.actual_min / 60
            else:
                v['open'] += max(Decimal(0), op.planned_min - op.actual_min) / 60
        rows = [{'work_centre': k, 'open_hours': round(f(v['open']), 1), 'days': round(f(v['open']) / f(v['hpd']), 1), 'hours_done': round(f(v['done']), 1)} for k, v in sorted(agg.items())]
        return [('work_centre', 'Work centre', 'text'), ('open_hours', 'Open hours', 'number'), ('days', 'Days of work', 'number'), ('hours_done', 'Hours reported', 'number')], rows

    def usage(run):
        agg = defaultdict(lambda: {'planned': Decimal(0), 'issued': Decimal(0), 'value': Decimal(0)})
        for m in MaterialLine.objects.filter(order__start_date__gte=run.date_from, order__start_date__lte=run.date_to, order__status__in=('done', 'closed')).exclude(
                order__bom_id__in=_hidden(run)).select_related('component'):
            v = agg[str(m.component)]
            v['planned'] += m.planned
            v['issued'] += m.issued
            v['value'] += m.value
        rows = [{'component': k, 'planned': f(v['planned']), 'issued': f(v['issued']), 'difference': f(v['issued'] - v['planned']), 'value': f(v['value'])} for k, v in sorted(agg.items())]
        return [('component', 'Component', 'text'), ('planned', 'Planned', 'number'), ('issued', 'Used', 'number'), ('difference', 'Difference', 'number'), ('value', 'Value', 'number')], rows

    # ---- v1.83.4.1 multi-level bill, where used, co-product split, OEE, tool life
    from .models import Bom, BomLine, Machine, Tool

    def qp(run):
        return getattr(getattr(run, 'request', None), 'query_params', {}) or {}

    def _hidden(run):   # v1.96.0 (#259) the secret formulas the reader may not see
        from . import gaps as G
        return set(G.hidden_boms(getattr(getattr(run, 'request', None), 'user', None) or getattr(run, 'user', None)))

    def bom_tree(run):
        hid = _hidden(run)
        boms = [x for x in Bom.objects.filter(is_active=True).select_related('product').order_by('product__name', 'code') if x.pk not in hid]
        q = qp(run)
        b = next((x for x in boms if str(x.pk) == str(q.get('bom'))), None) or (boms[0] if boms else None)
        rows = []
        if b is not None:
            for x in S.tree(b):
                rows.append({'level': x['level'], 'item': x['item'], 'type': x['type'], 'qty': x['qty'], 'unit_cost': x['unit_cost'],
                             'cost': round(x['qty'] * x['unit_cost'], 2) if x['level'] == 1 else None})
        opts = [{'key': 'bom', 'label': 'Bill', 'value': str(b.pk) if b else '', 'choices': [{'value': str(x.pk), 'label': f'{x.code} {x.product}'} for x in boms]}]
        return ([('level', 'Level', 'number'), ('item', 'Component', 'text'), ('type', 'Type', 'text'), ('qty', 'Quantity for a batch', 'number'),
                 ('unit_cost', 'Unit cost', 'number'), ('cost', 'Cost (level 1)', 'number')], rows, {'no_totals': ('level', 'qty', 'unit_cost'), 'options': opts})

    def where_used(run):
        from ZeoMasters.models import Product
        ids = BomLine.objects.order_by().values_list('component_id', flat=True).distinct()
        items = list(Product.objects.filter(pk__in=ids).order_by('name'))
        q = qp(run)
        p_ = next((x for x in items if str(x.pk) == str(q.get('item'))), None) or (items[0] if items else None)
        hid = _hidden(run)
        hid_codes = set(Bom.objects.filter(pk__in=hid).values_list('code', flat=True))
        rows = [r for r in (S.where_used(p_) if p_ is not None else []) if r.get('bom') not in hid_codes and r.get('bom_id') not in hid]
        opts = [{'key': 'item', 'label': 'Component', 'value': str(p_.pk) if p_ else '', 'choices': [{'value': str(x.pk), 'label': str(x)} for x in items]}]
        return ([('bom', 'Bill', 'text'), ('item', 'Made item', 'text'), ('qty', 'Quantity', 'number'), ('per', 'Per batch of', 'number'), ('version', 'Version', 'text'),
                 ('status', 'Status', 'text'), ('default', 'Default', 'text')], rows, {'no_totals': ('qty', 'per'), 'options': opts})

    def coproducts(run):
        rows = []
        hid = _hidden(run)
        for b in Bom.objects.filter(is_active=True, outputs__isnull=False).exclude(pk__in=hid).distinct().select_related('product'):
            try:
                c = S.rollup(b, save=False)   # v1.107.2 (QA 12/16) a report reads the cost, it never saves it
            except S.MfgError:
                continue
            per = Decimal(b.qty) or Decimal(1)
            y = S.bom_yield(b)
            tot = sum(S.batch_cost(b), Decimal(0))
            sp = S.split(b, tot)
            rows.append({'bom': b.code, 'output': 'Main product', 'item': str(b.product), 'qty': f(per * y), 'share': round(f(sp['main_share']) * 100, 2),
                         'cost': f(S.r2(sp['main_cost'])), 'unit_cost': f(c['unit']), 'method': b.get_cost_split_display()})
            for x in sp['rows']:
                rows.append({'bom': b.code, 'output': x['kind'], 'item': x['item'], 'qty': f(x['qty']), 'share': f(x['share']) if x['share'] is not None else None,
                             'cost': f(x['cost']), 'unit_cost': f(x['unit_cost']), 'method': b.get_cost_split_display() if x['kind'] == 'Co-product' else ''})
        return ([('bom', 'Bill', 'text'), ('output', 'Output', 'text'), ('item', 'Item', 'text'), ('qty', 'Quantity per batch', 'number'), ('share', 'Share %', 'number'),
                 ('cost', 'Cost of a batch', 'number'), ('unit_cost', 'Cost per unit', 'number'), ('method', 'Split by', 'text')], rows,
                {'no_totals': ('qty', 'share', 'unit_cost', 'cost')})

    def oee(run):
        rows = []
        for m in Machine.objects.filter(is_active=True).select_related('work_centre'):
            from . import floor as FL   # v1.97.0 with the OEE target of the work centre
            x = FL.oee_state(m, run.date_from, run.date_to)
            if not x['run'] and not x['down']:
                continue
            x['below_target'] = 'below' if x['below_target'] else ''
            rows.append({'machine': str(m), 'work_centre': m.work_centre.code, **x})
        return ([('machine', 'Machine', 'text'), ('work_centre', 'Work centre', 'text'), ('run', 'Run (min)', 'number'), ('down', 'Stopped (min)', 'number'),
                 ('good', 'Good', 'number'), ('rejected', 'Rejected', 'number'), ('availability', 'Availability %', 'number'), ('performance', 'Performance %', 'number'),
                 ('quality', 'Quality %', 'number'), ('oee', 'OEE %', 'number'), ('target', 'Target %', 'number'), ('below_target', 'Against the target', 'text')],
                rows, {'no_totals': ('availability', 'performance', 'quality', 'oee', 'target')})

    def tools(run):
        rows = []
        for t in Tool.objects.exclude(status='retired').select_related('work_centre'):
            st = S.tool_state(t)
            rows.append({'tool': str(t), 'kind': t.get_kind_display(), 'work_centre': t.work_centre.code if t.work_centre_id else '', 'used': t.used_cycles,
                         'life': t.life_cycles or None, 'life_pct': f(st['life_pct']) if st['life_pct'] is not None else None, 'left': st['left'],
                         'next': st['next_maintenance'], 'status': t.get_status_display(), 'warning': st['warning']})
        return ([('tool', 'Tool', 'text'), ('kind', 'Kind', 'text'), ('work_centre', 'Work centre', 'text'), ('used', 'Cycles used', 'number'), ('life', 'Life', 'number'),
                 ('life_pct', 'Life used %', 'number'), ('left', 'Cycles left', 'number'), ('next', 'Next maintenance in', 'number'), ('status', 'Status', 'text'),
                 ('warning', 'Warning', 'text')], rows, {'no_totals': ('used', 'life', 'life_pct', 'left', 'next')})

    # ---- v1.83.4.2 planning: MRP, capacity, schedule (Gantt), master schedule, S&OP
    from datetime import timedelta
    from .models import Forecast, MpsEntry, MrpRun, OperationLine as OL, Proposal, WorkCentre

    def mrp_rep(run):
        r_ = MrpRun.objects.filter(status='done').order_by('-id').first()
        rows = []
        if r_ is not None:
            for x in r_.proposals.select_related('product'):
                rows.append({'item': f'{x.product.number} {x.product.name}', 'level': x.level, 'what': x.get_kind_display(), 'qty': f(x.qty), 'need': f(x.need), 'start': x.start, 'due': x.due,
                             'for': '; '.join(f"{p['ref']} {p['qty']:g}" for p in (x.pegging or [])), 'status': x.get_status_display(), '_url': f'{page}r/proposal/{x.pk}'})
        return ([('item', 'Item', 'text'), ('level', 'Level', 'number'), ('what', 'Make / buy', 'text'), ('qty', 'Quantity', 'number'), ('need', 'Net requirement', 'number'),
                 ('start', 'Start / order by', 'date'), ('due', 'Needed on', 'date'), ('for', 'For (pegging)', 'text'), ('status', 'Status', 'text')], rows,
                {'no_totals': ('level', 'qty', 'need'), 'filters': ['what', 'status'], 'notes': [f'The last MRP run: {r_.number} of {r_.date:%d/%m/%Y}.' if r_ else 'No MRP run yet.']})

    def crp(run):
        r_ = MrpRun.objects.filter(status='done').order_by('-id').first()
        load = S.load_by_week(r_)
        rows = []
        wk = S._week(run.date_from)
        memo = {'span': (wk, run.date_to + timedelta(days=6))}   # v1.106.11 the operators' calendars read once for the report
        wcs = list(WorkCentre.objects.filter(is_active=True))
        while wk <= run.date_to:
            for wc in wcs:
                cap, stops = S.capacity(wc, wk, wk + timedelta(days=6), memo)
                hrs = load.get(wc, {}).get(wk, Decimal(0))
                if not cap and not hrs:
                    continue
                free = cap - stops
                rows.append({'week': wk, 'work_centre': str(wc), 'capacity': f(cap), 'stops': f(stops), 'available': f(free), 'load': f(S.r2(hrs)),
                             'pct': f((hrs * 100 / free).quantize(Decimal('0.1'), rounding='ROUND_HALF_UP')) if free else None, 'over': 'Over capacity' if hrs > free else ''})
            wk += timedelta(days=7)
        return ([('week', 'Week of', 'date'), ('work_centre', 'Work centre', 'text'), ('capacity', 'Capacity (h)', 'number'), ('stops', 'Machine stops (h)', 'number'),
                 ('available', 'Available (h)', 'number'), ('load', 'Load (h)', 'number'), ('pct', 'Load %', 'number'), ('over', '', 'text')], rows,
                {'no_totals': ('pct',), 'filters': ['work_centre']})

    def gantt(run):
        from django.utils import timezone
        d0 = S._week(run.date_from)
        days = [d0 + timedelta(days=i) for i in range(7)]
        rows = []
        cache = S.WindowCache()
        for op in OL.objects.exclude(sched_start=None).filter(order__status__in=('released', 'in_progress'), done=False).select_related('order__product', 'work_centre') \
                .order_by('work_centre__code', 'sched_start'):
            s_, e_ = timezone.localtime(op.sched_start), timezone.localtime(op.sched_end)
            if e_.date() < d0 or s_.date() > days[-1]:
                continue
            r = {'work_centre': op.work_centre.code, 'order': op.order.number, 'operation': f'{op.seq} {op.name}', 'start': s_.strftime('%d/%m %H:%M'),
                 'end': e_.strftime('%d/%m %H:%M'), 'due': op.order.due_date, 'late': 'Late' if op.order.due_date and e_.date() > op.order.due_date else '',
                 '_url': f'{page}r/order/{op.order_id}'}
            for i, dd in enumerate(days):
                w = S._work_window(op.work_centre, dd, cache)   # the working hours of the day
                h = 0
                if w is not None:
                    a, b = max(s_, w[0]), min(e_, w[1])
                    h = (b - a).total_seconds() / 3600 if b > a else 0
                r[f'd{i}'] = ('█' * max(1, int(round(h))) + f' {h:.1f}') if h else ''
            rows.append(r)
        cols = [('work_centre', 'Work centre', 'text'), ('order', 'Order', 'text'), ('operation', 'Operation', 'text'), ('start', 'Start', 'text'), ('end', 'End', 'text')]
        cols += [(f'd{i}', dd.strftime('%a %d/%m'), 'text') for i, dd in enumerate(days)]
        cols += [('due', 'Due', 'date'), ('late', '', 'text')]
        return (cols, rows, {'filters': ['work_centre'], 'notes': ['Each day shows the hours of the operation (█ = about an hour) – schedule the shop floor from a production order first.']})

    def mps_rep(run):
        from collections import defaultdict
        rows = []
        d0 = S._week(run.date_from)
        weeks = []
        w = d0
        while w <= run.date_to and len(weeks) < 13:
            weeks.append(w)
            w += timedelta(days=7)
        items = set(MpsEntry.objects.values_list('product_id', flat=True)) | set(Forecast.objects.values_list('product_id', flat=True))
        from ZeoMasters.models import Product
        try:
            from ZeoSales.models import OrderLine
        except Exception:   # noqa: BLE001
            OrderLine = None
        for p in Product.objects.filter(pk__in=items).order_by('name'):
            if S.default_bom(p) is None:
                continue
            bal = Decimal(0)
            if S.inventory_on() and p.track_stock:
                from ZeoInventory import services as IS
                bal = Decimal(IS.on_hand(p))
            fc = defaultdict(lambda: Decimal(0))
            for x in Forecast.objects.filter(product=p):
                fc[x.month] += x.qty
            orders = defaultdict(lambda: Decimal(0))
            if OrderLine is not None:
                for ln in OrderLine.objects.filter(product=p, order__status__in=('confirmed', 'part_delivered')).select_related('order'):
                    dd = ln.order.delivery_date or ln.order.date
                    orders[S._week(max(dd, run.date_from))] += Decimal(ln.qty) - Decimal(ln.delivered)
            for wk in weeks:
                mps = sum((Decimal(e.qty) for e in MpsEntry.objects.filter(product=p, date__gte=wk, date__lt=wk + timedelta(days=7))), Decimal(0))
                days_in_month = Decimal(((wk.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).day)
                f_wk = S.r2(fc.get(wk.replace(day=1), Decimal(0)) * 7 / days_in_month)
                o_wk = orders.get(wk, Decimal(0))
                dem = max(f_wk, o_wk)
                bal = bal + mps - dem
                rows.append({'item': f'{p.number} {p.name}', 'week': wk, 'forecast': f(f_wk), 'orders': f(o_wk), 'mps': f(mps), 'projected': f(bal),
                             'atp': f(S.r2(mps - o_wk)) if mps else None})
        return ([('item', 'Item', 'text'), ('week', 'Week of', 'date'), ('forecast', 'Forecast (week share)', 'number'), ('orders', 'Sales orders', 'number'),
                 ('mps', 'Master schedule', 'number'), ('projected', 'Projected stock', 'number'), ('atp', 'Available to promise', 'number')], rows,
                {'no_totals': ('projected', 'atp'), 'filters': ['item'], 'notes': ['Demand of a week = the larger of its share of the month forecast and its sales orders.']})

    def sop(run):
        from collections import defaultdict
        agg = defaultdict(lambda: defaultdict(lambda: Decimal(0)))
        m0 = run.date_from.replace(day=1)

        def cat(p):
            return str(p.category) if getattr(p, 'category_id', None) else 'No category'
        for x in Forecast.objects.filter(month__gte=m0, month__lte=run.date_to).select_related('product__category'):
            agg[(cat(x.product), x.month)]['forecast'] += x.qty
        try:
            from ZeoSales.models import OrderLine
            for ln in OrderLine.objects.filter(order__status__in=('confirmed', 'part_delivered', 'delivered', 'invoiced')).exclude(product=None).select_related('order', 'product__category'):
                dd = ln.order.delivery_date or ln.order.date
                if m0 <= dd <= run.date_to:
                    agg[(cat(ln.product), dd.replace(day=1))]['orders'] += ln.qty
        except Exception:   # noqa: BLE001
            pass
        for o in ProductionOrder.objects.exclude(status='cancelled').select_related('product__category'):
            dd = o.due_date or o.start_date
            if dd and m0 <= dd <= run.date_to:
                agg[(cat(o.product), dd.replace(day=1))]['made'] += o.qty
        r_ = MrpRun.objects.filter(status='done').order_by('-id').first()
        if r_ is not None:
            for x in r_.proposals.filter(status__in=('proposed', 'firm')).select_related('product__category'):
                if m0 <= x.due <= run.date_to:
                    agg[(cat(x.product), x.due.replace(day=1))]['planned_make' if x.kind == 'make' else 'planned_buy'] += x.qty
        rows = [{'family': k[0], 'month': k[1], 'forecast': f(v['forecast']), 'orders': f(v['orders']), 'demand': f(max(v['forecast'], v['orders'])),
                 'made': f(v['made']), 'planned_make': f(v['planned_make']), 'planned_buy': f(v['planned_buy']),
                 'gap': f(v['made'] + v['planned_make'] + v['planned_buy'] - max(v['forecast'], v['orders']))} for k, v in sorted(agg.items())]
        return ([('family', 'Family (category)', 'text'), ('month', 'Month', 'date'), ('forecast', 'Forecast', 'number'), ('orders', 'Sales orders', 'number'),
                 ('demand', 'Demand', 'number'), ('made', 'Production orders', 'number'), ('planned_make', 'Planned to make', 'number'),
                 ('planned_buy', 'Planned to buy', 'number'), ('gap', 'Supply − demand', 'number')], rows, {'filters': ['family']})

    def people_capacity(run):   # v1.93.0 (#166)
        from . import labour as LB
        rows = []
        for wc in WorkCentre.objects.filter(is_active=True):
            for x in LB.capacity(wc, run.date_from, run.date_to):
                if x['hours'] or x['absent']:
                    rows.append({'date': x['date'], 'work_centre': str(wc), 'hours': f(x['hours']), 'operators': x['operators'], 'present': x['present'],
                                 'available': f(x['available']), 'absent': ', '.join(x['absent'])})
        return ([('date', 'Date', 'date'), ('work_centre', 'Work centre', 'text'), ('hours', 'Hours', 'number'), ('operators', 'Qualified operators', 'number'),
                 ('present', 'Working', 'number'), ('available', 'Available (h)', 'number'), ('absent', 'Away (leave, holiday, weekend)', 'text')], rows,
                {'no_totals': ('operators', 'present'), 'filters': ['work_centre']})

    def absorption_rep(run):
        from . import labour as LB
        rows = [{k: (f(v) if not isinstance(v, str) else v) for k, v in x.items()} for x in LB.absorption(run.date_from, run.date_to)]
        return ([('work_centre', 'Work centre', 'text'), ('hours', 'Hours logged', 'number'), ('capacity', 'Available (h)', 'number'),
                 ('utilisation', 'Utilisation %', 'number'), ('rate', 'Labour rate', 'number'), ('absorbed', 'Absorbed', 'number'),
                 ('payroll', 'At payroll rates', 'number'), ('difference', 'Over (+) / under (−) absorbed', 'number')], rows,
                {'no_totals': ('utilisation', 'rate')})

    def piece_rep(run):
        from .models import TimeLog
        from collections import defaultdict as dd
        agg = dd(lambda: {'logs': 0, 'hours': Decimal(0), 'good': Decimal(0), 'amount': Decimal(0), 'sent': ''})
        for lg in TimeLog.objects.filter(date__gte=run.date_from, date__lte=run.date_to, operator__isnull=False).select_related('operator', 'pay_run'):
            k = f'{lg.operator.emp_code} {lg.operator.emp_first_name or ""} {lg.operator.emp_last_name or ""}'.strip()
            x = agg[k]
            x['logs'] += 1
            x['hours'] += Decimal(lg.run_min or 0) / 60
            x['good'] += Decimal(lg.good_qty or 0)
            x['amount'] += Decimal(lg.piece_amount or 0)
            if lg.pay_run_id:
                x['sent'] = lg.pay_run.get_status_display()
        rows = [{'operator': k, 'logs': v['logs'], 'hours': f(S.r2(v['hours'])), 'good': f(v['good']), 'per_hour': f(S.r2(v['good'] / v['hours'])) if v['hours'] else None,
                 'amount': f(S.r2(v['amount'])), 'pay': v['sent']} for k, v in sorted(agg.items())]
        return ([('operator', 'Operator', 'text'), ('logs', 'Time logs', 'number'), ('hours', 'Hours', 'number'), ('good', 'Good units', 'number'),
                 ('per_hour', 'Units per hour', 'number'), ('amount', 'Piece rate and incentive', 'number'), ('pay', 'Payroll', 'text')], rows,
                {'no_totals': ('per_hour',)})

    mgr_ = [a.code('mfg_manager')]
    from .reports197 import more   # v1.97.0
    extra = more(a, page, codes, mgr_)
    return {**extra, 'mfg-people-capacity': ('Capacity less leave', 'Manufacturing', "Each work centre's hours a day less its qualified operators on leave, a holiday or their weekend (HR).",
                                    people_capacity, 'next30', codes),   # v1.93.0 (#166)
            'mfg-absorption': ('Labour absorption', 'Manufacturing', 'Per work centre: hours logged, utilisation, labour absorbed at its rate against the cost at the operators\' '
                               'payroll rates – over or under absorbed.', absorption_rep, 'month', mgr_),
            'mfg-piece-rate': ('Piece rate and incentives', 'Manufacturing', 'Per operator: hours, good units, units per hour and the piece-rate and incentive pay, with its payroll status.',
                               piece_rep, 'month', mgr_),
            'mfg-mrp': ('MRP planned orders', 'Manufacturing', 'The planned orders of the last MRP run with what they are for (pegging).', mrp_rep, None, codes),
            'mfg-capacity': ('Capacity planning', 'Manufacturing', 'Hours available and the load of the orders and the planned orders per work centre and week.', crp, 'next90', codes),
            'mfg-schedule': ('Shop floor schedule (Gantt)', 'Manufacturing', 'The scheduled operations per work centre, day by day, and the late orders.', gantt, 'next30', codes),
            'mfg-mps': ('Master production schedule', 'Manufacturing', 'Forecast, sales orders, master schedule, projected stock and available to promise by week.', mps_rep, 'next90', codes),
            'mfg-sop': ('Sales and operations plan', 'Manufacturing', 'Demand (forecast and orders) against the production and the planned supply per family and month.', sop, 'next90', codes),
            'mfg-bom-tree': ('Multi-level bill', 'Manufacturing', 'Every level of a bill with the quantity for a batch, made, bought and phantom components.', bom_tree, None, codes),
            'mfg-where-used': ('Where used', 'Manufacturing', 'The bills a component is used in.', where_used, None, codes),
            'mfg-coproducts': ('Co-product cost split', 'Manufacturing', 'The joint cost of a batch split between the main and the co-products; by-products and waste.', coproducts, None, codes),
            'mfg-oee': ('Overall equipment effectiveness (OEE)', 'Manufacturing', 'Availability × performance × quality of each machine.', oee, 'month', codes),
            'mfg-tools': ('Tool life', 'Manufacturing', 'Cycles used, life left and the next maintenance of the tools and moulds.', tools, None, codes),
            'mfg-by-item': ('Production by item', 'Manufacturing', 'Made, scrapped and the value to stock per item.', by_item, 'month', codes),
            'mfg-costs': ('Cost of production orders', 'Manufacturing', 'Planned and actual cost per unit: materials, labour, overhead, variance.', costs, 'month', codes),
            'mfg-variances': ('Production variances', 'Manufacturing', 'The variance of each closed order and its entry.', variances, 'month', mgr),
            'mfg-wip': ('Work in progress', 'Manufacturing', 'What is in work in progress for each open order.', wip, None, codes),
            'mfg-load': ('Work centre load', 'Manufacturing', 'Open hours and days of work per work centre.', load, None, codes),
            'mfg-variance-types': ('Variances by type', 'Manufacturing', 'The variance of each closed order split into price, usage, mix, labour, overhead, subcontract, '
                                   'scrap and yield.', variance_types, 'month', mgr),
            'mfg-scrap-pareto': ('Scrap by reason (Pareto)', 'Manufacturing', 'Scrap by reason with its cost, the value recovered and the cumulative % – the cost of poor quality.',
                                 scrap_pareto, 'month', codes),
            'mfg-usage': ('Material usage', 'Manufacturing', 'Planned against used components of the finished orders.', usage, 'month', codes),
            'mfg-yield-spc': ('Yield control chart (SPC)', 'Manufacturing', 'The yield of each batch with the mean and the control limits; batches out of control flagged.', yield_spc, None, codes),
            'mfg-yield-lot': ('Yield by component lot', 'Manufacturing', 'The average yield of the batches by the lot of their main component.', yield_lot, None, codes),
            'mfg-quality': ('Quality: inspections and non-conformances', 'Manufacturing', 'Inspections passed and failed per plan, the non-conformances they opened.', quality, 'month', codes),
            'mfg-samples': ('Retained samples', 'Manufacturing', 'The samples kept with their dates; those past their date to dispose of.', samples, None, codes),
            'mfg-forecast-accuracy': ('Forecast accuracy', 'Manufacturing', 'Forecast against actual sales per item: MAPE and bias.', fc_accuracy, 'year', codes)}
