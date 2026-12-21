"""v1.97.0 Manufacturing reports: allocation of the components, machine reliability (MTBF / MTTR), work centre calendar, quality alerts,
step results, resource planning (planned against attendance and timesheets, hours by role)."""
from collections import defaultdict
from decimal import Decimal


def more(a, page, codes, mgr):
    from . import floor as FL
    from .models import Machine, PlanSlot, QualityAlert, StepResult, WorkCentre

    def f(x):
        return float(x or 0)

    def allocation(run):
        rows = [dict(r, needed=f(r['needed']), allocated=f(r['allocated']), short=f(r['short']), _url=f'{page}r/order/{r.pop("order_id")}') for r in FL.allocation()]
        return ([('order', 'Order', 'text'), ('due', 'Due', 'date'), ('item', 'Item made', 'text'), ('component', 'Component', 'text'), ('warehouse', 'Warehouse', 'text'),
                 ('needed', 'Still needed', 'number'), ('allocated', 'Allocated', 'number'), ('short', 'Short', 'number'), ('status', 'Status', 'text')], rows,
                {'filters': ['component', 'status'], 'notes': ['The open orders take the available stock of their components by due date (first come, first served).']})

    def reliability(run):
        rows = []
        for m in Machine.objects.filter(is_active=True).select_related('work_centre'):
            x = FL.reliability(m, run.date_from, run.date_to)
            rows.append({'machine': str(m), 'work_centre': m.work_centre.code, **x})
        return ([('machine', 'Machine', 'text'), ('work_centre', 'Work centre', 'text'), ('breakdowns', 'Breakdowns', 'number'), ('operating_hours', 'Operating hours', 'number'),
                 ('repair_hours', 'Repair hours', 'number'), ('mtbf', 'MTBF (hours)', 'number'), ('mttr', 'MTTR (hours)', 'number'), ('availability', 'Availability %', 'number')],
                rows, {'no_totals': ('mtbf', 'mttr', 'availability'),
                       'notes': ['MTBF: operating hours ÷ breakdowns. MTTR: repair hours ÷ breakdowns. Breakdowns are the machine downtime with the reason "Breakdown".']})

    def calendar(run):
        from datetime import timedelta
        rows = []
        for w in WorkCentre.objects.filter(is_active=True):
            hrs, stops = FL.S.capacity(w, run.date_from, run.date_to)
            rows.append({'work_centre': str(w), 'off_hours': f(FL.off_hours(w, run.date_from, run.date_to)), 'capacity': f(hrs), 'stops': f(stops),
                         'holidays': len(FL.holidays(run.date_from, run.date_to)) if w.use_holidays else 0,
                         'time_off': w.time_off.filter(start__date__lte=run.date_to, end__date__gte=run.date_from).count()})
        _ = timedelta
        return ([('work_centre', 'Work centre', 'text'), ('time_off', 'Time off', 'number'), ('holidays', 'Public holidays', 'number'), ('off_hours', 'Hours closed', 'number'),
                 ('capacity', 'Hours available', 'number'), ('stops', 'Machine stops (hours)', 'number')], rows)

    def alerts(run):
        rows = [{'number': x.number, 'date': x.date, 'title': x.title, 'item': str(x.product or ''), 'order': x.order.number if x.order_id else '',
                 'team': str(x.team or ''), 'priority': x.get_priority_display(), 'stage': x.get_stage_display(),
                 'days': ((x.closed_on or FL.S.today()) - x.date).days, '_url': f'{page}r/qalert/{x.pk}'}
                for x in QualityAlert.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('product', 'order', 'team')]
        return ([('number', 'Alert', 'text'), ('date', 'Date', 'date'), ('title', 'Title', 'text'), ('item', 'Item', 'text'), ('order', 'Order', 'text'), ('team', 'Team', 'text'),
                 ('priority', 'Priority', 'text'), ('stage', 'Stage', 'text'), ('days', 'Days open', 'number')], rows, {'filters': ['stage', 'team'], 'no_totals': ('days',)})

    def steps(run):
        agg = defaultdict(lambda: {'done': 0, 'failed': 0, 'values': []})
        for r in StepResult.objects.filter(at__date__gte=run.date_from, at__date__lte=run.date_to).select_related('step__operation__bom'):
            k = (r.step.operation.bom.code, f'{r.step.operation.seq} {r.step.operation.name}', r.step.title, r.step.get_kind_display())
            agg[k]['done'] += 1
            agg[k]['failed'] += 0 if r.ok else 1
            if r.value is not None:
                agg[k]['values'].append(Decimal(r.value))
        rows = [{'bom': k[0], 'operation': k[1], 'step': k[2], 'kind': k[3], 'done': v['done'], 'failed': v['failed'],
                 'fail_pct': round(v['failed'] * 100 / v['done'], 1) if v['done'] else None,
                 'avg': f(sum(v['values'], Decimal(0)) / len(v['values'])) if v['values'] else None} for k, v in sorted(agg.items())]
        return ([('bom', 'Bill', 'text'), ('operation', 'Operation', 'text'), ('step', 'Step', 'text'), ('kind', 'Kind', 'text'), ('done', 'Recorded', 'number'),
                 ('failed', 'Failed', 'number'), ('fail_pct', 'Failed %', 'number'), ('avg', 'Average value', 'number')], rows, {'no_totals': ('fail_pct', 'avg')})

    def planned_actual(run):
        # v1.107.2 (QA 12/16) the employees of the branches picked (each branch showed every employee: the branches added up to 4 × the company)
        emps = run.all_employees.values('id') if getattr(run, 'branches', None) is not None and hasattr(run, 'all_employees') else None
        rows = FL.planned_vs_actual(run.date_from, run.date_to, emps)
        return ([('employee', 'Employee', 'text'), ('planned', 'Planned (hours)', 'number'), ('attendance', 'Attendance (hours)', 'number'),
                 ('timesheets', 'Timesheets (hours)', 'number'), ('difference', 'Attendance − planned', 'number'), ('pct', 'Attendance % of planned', 'number')],
                rows, {'no_totals': ('pct',)})

    def by_role(run):
        agg = defaultdict(lambda: {'shifts': 0, 'hours': Decimal(0), 'open': Decimal(0), 'cost': Decimal(0)})
        for s in PlanSlot.objects.filter(start__date__gte=run.date_from, start__date__lte=run.date_to).select_related('role'):
            k = str(s.role or 'No role')
            h = FL._hours(s)
            agg[k]['shifts'] += 1
            agg[k]['hours'] += h
            agg[k]['open'] += h if not s.resource_id else 0
            agg[k]['cost'] += h * Decimal(s.role.cost_per_hour if s.role_id else 0)
        rows = [{'role': k, 'shifts': v['shifts'], 'hours': f(v['hours']), 'open': f(v['open']), 'cost': f(v['cost'])} for k, v in sorted(agg.items())]
        return ([('role', 'Role', 'text'), ('shifts', 'Shifts', 'number'), ('hours', 'Hours', 'number'), ('open', 'Open (not assigned)', 'number'), ('cost', 'Cost', 'number')], rows)

    return {'mfg-allocation': ('Component allocation', 'Manufacturing', 'Which open order gets the stock of each component by due date, and what is short.', allocation, None, codes),
            'mfg-reliability': ('Machine reliability (MTBF / MTTR)', 'Manufacturing', 'Breakdowns, operating and repair hours, mean time between failures and to repair.',
                                reliability, 'year', codes),
            'mfg-calendar': ('Work centre calendar', 'Manufacturing', 'Time off and public holidays of each work centre and the hours left.', calendar, 'next30', codes),
            'mfg-alerts': ('Quality alerts', 'Manufacturing', 'The quality alerts of the period with their team, stage and days open.', alerts, 'month', codes),
            'mfg-steps': ('Shop floor steps', 'Manufacturing', 'The steps of the operations recorded on the shop floor, failed %, average measured value.', steps, 'month', codes),
            'mfg-planned-actual': ('Planned against attendance', 'Manufacturing', 'Per employee: hours planned (resource planning), worked (attendance) and booked (timesheets).',
                                   planned_actual, 'month', codes),
            'mfg-plan-roles': ('Planning by role', 'Manufacturing', 'Shifts and hours planned per role, still open, and their cost.', by_role, 'month', codes)}
