"""v1.83.0 Garage reports in the report centre: job queue, job profitability, technician productivity and incentives, insurance claims,
revenue by job type and by labour operation, parts used, turnaround, service reminders due, customer feedback."""
from collections import defaultdict
from decimal import Decimal


def garage_reports(a, page):
    from . import services as S
    from .models import OPEN, Job, JobLine, Reminder
    codes = [a.code(r) for r, _ in a.roles]
    mgr = [a.code('gar_manager')]

    def f(x):
        return float(x or 0)

    def jobs(run, delivered=True):
        qs = Job.objects.filter(status='delivered', delivered_at__date__gte=run.date_from, delivered_at__date__lte=run.date_to) if delivered else \
            Job.objects.filter(date__gte=run.date_from, date__lte=run.date_to)
        b = getattr(run, 'branches', None)
        if b:
            from zeo.appkit.engine import branch_q   # v1.106.9 (F4)
            qs = qs.filter(branch_q(None, list(b), 'branch', strict=getattr(run, 'branch_strict', False)))
        return qs.select_related('vehicle', 'customer')

    def queue(run):
        rows = [{'job': j.number, 'vehicle': j.vehicle.plate, 'customer': str(j.customer), 'type': j.get_job_type_display(), 'status': j.get_status_display(),
                 'bay': str(j.bay or ''), 'promised': j.promised, 'total': f(j.total), '_url': f'{page}r/job/{j.pk}'}
                for j in Job.objects.filter(status__in=OPEN).select_related('vehicle', 'customer', 'bay').order_by('promised', 'pk')]
        return ([('job', 'Job card', 'text'), ('vehicle', 'Vehicle', 'text'), ('customer', 'Customer', 'text'), ('type', 'Type', 'text'), ('status', 'Status', 'text'),
                 ('bay', 'Bay', 'text'), ('promised', 'Promised', 'datetime'), ('total', 'Total', 'number')], rows, {'filters': ['status', 'type', 'bay']})

    def profit(run):
        rows = []
        for j in jobs(run):
            cost = j.cost_parts + j.cost_labour + j.cost_other
            rows.append({'job': j.number, 'vehicle': j.vehicle.plate, 'customer': str(j.customer), 'labour': f(j.labour), 'parts': f(j.parts), 'other': f(j.other),
                         'net': f(j.net), 'cost': f(cost), 'margin': f(j.margin), 'margin_pct': round(float(j.margin / j.net * 100), 1) if j.net else None,
                         '_url': f'{page}r/job/{j.pk}'})
        return ([('job', 'Job card', 'text'), ('vehicle', 'Vehicle', 'text'), ('customer', 'Customer', 'text'), ('labour', 'Labour', 'number'), ('parts', 'Parts', 'number'),
                 ('other', 'Other', 'number'), ('net', 'Net', 'number'), ('cost', 'Cost', 'number'), ('margin', 'Margin', 'number'), ('margin_pct', 'Margin %', 'number')],
                rows, {'no_totals': ('margin_pct',)})

    def technicians(run):
        rows = [{'technician': r['technician'], 'jobs': r['jobs'], 'sold': f(r['sold']), 'clocked': f(r['clocked']), 'efficiency': r['efficiency'], 'target': r['target'],
                 'labour': f(r['labour']), 'incentive': f(r['incentive'])} for r in S.productivity(run.date_from, run.date_to)]
        return ([('technician', 'Technician', 'text'), ('jobs', 'Jobs', 'number'), ('sold', 'Sold hours', 'number'), ('clocked', 'Clocked hours', 'number'),
                 ('efficiency', 'Efficiency %', 'number'), ('target', 'Target %', 'number'), ('labour', 'Labour sold', 'number'), ('incentive', 'Incentive', 'number')],
                rows, {'no_totals': ('efficiency', 'target'), 'notes': ['Efficiency = sold (flat-rate) hours ÷ clocked hours. The incentive is paid when the target is met.']})

    def insurance(run):
        rows = [{'job': j.number, 'insurer': str(j.insurer or ''), 'claim': j.claim_no, 'vehicle': j.vehicle.plate, 'status': j.get_claim_status_display(),
                 'approved': f(j.approved_amount), 'excess': f(j.excess), 'insurer_pays': f(j.insurer_share), 'customer_pays': f(j.customer_share), 'invoices': j.invoice_numbers,
                 '_url': f'{page}r/job/{j.pk}'} for j in jobs(run, False).filter(is_insurance=True).select_related('insurer')]
        return ([('job', 'Job card', 'text'), ('insurer', 'Insurance company', 'text'), ('claim', 'Claim no.', 'text'), ('vehicle', 'Vehicle', 'text'), ('status', 'Claim status', 'text'),
                 ('approved', 'Approved', 'number'), ('excess', 'Excess', 'number'), ('insurer_pays', 'Insurer pays', 'number'), ('customer_pays', 'Customer pays', 'number'),
                 ('invoices', 'Invoices', 'text')], rows, {'filters': ['insurer', 'status']})

    def by_type(run):
        agg = defaultdict(lambda: {'jobs': 0, 'net': Decimal(0), 'margin': Decimal(0), 'hours': 0.0})
        for j in jobs(run):
            k = j.get_job_type_display()
            agg[k]['jobs'] += 1
            agg[k]['net'] += j.net
            agg[k]['margin'] += j.margin
            if j.checked_in_at and j.delivered_at:
                agg[k]['hours'] += (j.delivered_at - j.checked_in_at).total_seconds() / 3600
        rows = [{'type': k, 'jobs': v['jobs'], 'net': f(v['net']), 'margin': f(v['margin']), 'avg': f(v['net'] / v['jobs']) if v['jobs'] else 0,
                 'tat': round(v['hours'] / v['jobs'], 1) if v['jobs'] else None} for k, v in sorted(agg.items())]
        return ([('type', 'Job type', 'text'), ('jobs', 'Jobs', 'number'), ('net', 'Revenue (net)', 'number'), ('margin', 'Margin', 'number'), ('avg', 'Average job', 'number'),
                 ('tat', 'Turnaround (h)', 'number')], rows, {'no_totals': ('avg', 'tat')})

    def by_operation(run):
        agg = defaultdict(lambda: {'count': 0, 'hours': Decimal(0), 'net': Decimal(0)})
        for ln in JobLine.objects.filter(kind='labour', status='done', job__in=jobs(run)).select_related('service'):
            k = str(ln.service or ln.description)
            agg[k]['count'] += 1
            agg[k]['hours'] += Decimal(ln.qty)
            agg[k]['net'] += ln.net
        rows = [{'operation': k, 'count': v['count'], 'hours': f(v['hours']), 'net': f(v['net'])} for k, v in sorted(agg.items(), key=lambda x: -x[1]['net'])]
        return [('operation', 'Labour operation', 'text'), ('count', 'Times', 'number'), ('hours', 'Hours sold', 'number'), ('net', 'Revenue', 'number')], rows

    def parts_used(run):
        agg = defaultdict(lambda: {'qty': Decimal(0), 'net': Decimal(0), 'cost': Decimal(0)})
        for ln in JobLine.objects.filter(kind='part', job__in=jobs(run)).exclude(status='declined').select_related('product'):
            k = str(ln.product or ln.description)
            agg[k]['qty'] += Decimal(ln.issued)
            agg[k]['net'] += ln.net
            agg[k]['cost'] += Decimal(ln.issued) * Decimal(ln.unit_cost or 0)
        rows = [{'part': k, 'qty': f(v['qty']), 'net': f(v['net']), 'cost': f(v['cost']), 'margin': f(v['net'] - v['cost'])} for k, v in sorted(agg.items(), key=lambda x: -x[1]['net'])]
        return [('part', 'Part', 'text'), ('qty', 'Issued', 'number'), ('net', 'Sold', 'number'), ('cost', 'Cost', 'number'), ('margin', 'Margin', 'number')], rows

    def reminders(run):
        rows = [{'vehicle': str(r.vehicle), 'customer': str(r.vehicle.customer), 'due_date': r.due_date, 'due_km': r.due_km, 'status': r.get_status_display(),
                 '_url': f'{page}r/reminder/{r.pk}'} for r in Reminder.objects.filter(status__in=('due', 'sent')).select_related('vehicle__customer').order_by('due_date')]
        return ([('vehicle', 'Vehicle', 'text'), ('customer', 'Customer', 'text'), ('due_date', 'Due', 'date'), ('due_km', 'Due km', 'number'), ('status', 'Status', 'text')],
                rows, {'no_totals': ('due_km',)})

    def feedback(run):
        rows = [{'job': j.number, 'customer': str(j.customer), 'vehicle': j.vehicle.plate, 'rating': j.rating, 'comment': j.feedback, '_url': f'{page}r/job/{j.pk}'}
                for j in jobs(run).exclude(rating=None)]
        return ([('job', 'Job card', 'text'), ('customer', 'Customer', 'text'), ('vehicle', 'Vehicle', 'text'), ('rating', 'Rating', 'number'), ('comment', 'Comment', 'text')],
                rows, {'no_totals': ('rating',)})

    return {'gar-queue': ('Job queue', 'Garage', 'Every open job card with its status, bay and promised time.', queue, None, codes),
            'gar-profit': ('Job profitability', 'Garage', 'Labour, parts, cost and margin of each delivered job.', profit, 'month', mgr),
            'gar-technicians': ('Technician productivity', 'Garage', 'Sold and clocked hours, efficiency, labour sold and the incentive per technician.', technicians, 'month', mgr),
            'gar-insurance': ('Insurance claims', 'Garage', 'Claims by insurer: approved, excess, what the insurer and the customer pay.', insurance, 'month', codes),
            'gar-by-type': ('Revenue by job type', 'Garage', 'Jobs, revenue, margin and turnaround per job type.', by_type, 'month', codes),
            'gar-by-operation': ('Revenue by labour operation', 'Garage', 'How often each operation was sold, hours and revenue.', by_operation, 'month', codes),
            'gar-parts': ('Parts used on jobs', 'Garage', 'Parts issued to jobs: quantity, sold, cost and margin.', parts_used, 'month', codes),
            'gar-reminders': ('Service reminders due', 'Garage', 'Vehicles due for service that have not booked yet.', reminders, None, codes),
            'gar-feedback': ('Customer feedback', 'Garage', 'Ratings and comments after delivery.', feedback, 'month', codes)}


# ====================================================================== v1.105.2 more garage reports
_garage_reports_v1051 = garage_reports


def garage_reports(a, page):   # noqa: F811
    out = _garage_reports_v1051(a, page)
    out.update(more_reports(a, page))
    return out


def more_reports(a, page):
    from django.db.models import Sum
    from django.utils import timezone
    from . import services as S
    from .models import (OPEN, Advance, Appointment, Job, JobLine, LoanOut, Reminder, Technician, TimeLog, TyreStorage, WarrantyClaim)
    codes = [a.code(r) for r, _ in a.roles]
    mgr = [a.code('gar_manager')]

    def f(x):
        return float(x or 0)

    def u(j):
        return f'{page}r/job/{j.pk}'

    def hours(x, y):
        return round((y - x).total_seconds() / 3600, 1) if x and y else None

    def wip(run):
        t = timezone.localdate()
        rows = []
        for j in Job.objects.filter(status__in=OPEN).select_related('vehicle', 'customer'):
            rows.append({'job': j.number, 'vehicle': j.vehicle.plate, 'customer': str(j.customer), 'status': j.get_status_display(), 'days': (t - j.date).days,
                         'parts': f(j.wip_parts), 'labour': f(j.wip_labour), 'sublet': f(j.wip_sublet), 'wip': f(j.wip_parts + j.wip_labour + j.wip_sublet),
                         'sales': f(j.net), '_url': u(j)})
        rows.sort(key=lambda r: -r['days'])
        return ([('job', 'Job card', 'text'), ('vehicle', 'Vehicle', 'text'), ('customer', 'Customer', 'text'), ('status', 'Status', 'text'), ('days', 'Days open', 'number'),
                 ('parts', 'Parts in WIP', 'number'), ('labour', 'Labour in WIP', 'number'), ('sublet', 'Sublet in WIP', 'number'), ('wip', 'Work in progress', 'number'),
                 ('sales', 'Sales value', 'number')], rows, {'no_totals': ('days',), 'filters': ['status']})

    def estimates(run):
        agg = {}
        for ln in JobLine.objects.filter(job__date__gte=run.date_from, job__date__lte=run.date_to).exclude(status='proposed').select_related('job__advisor'):
            k = str(ln.job.advisor or '–')
            x = agg.setdefault(k, {'lines': 0, 'won': 0, 'lost': 0, 'won_amt': 0, 'lost_amt': 0, 'jobs': set()})
            x['lines'] += 1
            x['jobs'].add(ln.job_id)
            if ln.status == 'declined':
                x['lost'] += 1
                x['lost_amt'] += f(ln.net)
            else:
                x['won'] += 1
                x['won_amt'] += f(ln.net)
        rows = [{'advisor': k, 'jobs': len(v['jobs']), 'lines': v['lines'], 'approved': v['won'], 'declined': v['lost'], 'approved_amt': round(v['won_amt'], 2),
                 'declined_amt': round(v['lost_amt'], 2), 'rate': round(100 * v['won_amt'] / (v['won_amt'] + v['lost_amt']), 1) if (v['won_amt'] + v['lost_amt']) else None}
                for k, v in sorted(agg.items())]
        return ([('advisor', 'Service advisor', 'text'), ('jobs', 'Jobs', 'number'), ('lines', 'Lines', 'number'), ('approved', 'Approved', 'number'), ('declined', 'Declined', 'number'),
                 ('approved_amt', 'Approved (net)', 'number'), ('declined_amt', 'Declined (net)', 'number'), ('rate', 'Win rate %', 'number')], rows, {'no_totals': ('rate',)})

    def turnaround(run):
        rows = []
        for j in Job.objects.filter(status='delivered', delivered_at__date__gte=run.date_from, delivered_at__date__lte=run.date_to).select_related('vehicle'):
            rows.append({'job': j.number, 'vehicle': j.vehicle.plate, 'type': j.get_job_type_display(), 'to_estimate': hours(j.checked_in_at, j.estimate_sent_at),
                         'to_approval': hours(j.estimate_sent_at or j.checked_in_at, j.approved_at), 'repair': hours(j.approved_at, j.ready_at),
                         'pickup': hours(j.ready_at, j.delivered_at), 'total': hours(j.checked_in_at, j.delivered_at), '_url': u(j)})
        return ([('job', 'Job card', 'text'), ('vehicle', 'Vehicle', 'text'), ('type', 'Type', 'text'), ('to_estimate', 'Check-in → estimate (h)', 'number'),
                 ('to_approval', 'Estimate → approval (h)', 'number'), ('repair', 'Approval → ready (h)', 'number'), ('pickup', 'Ready → delivered (h)', 'number'),
                 ('total', 'Total (h)', 'number')], rows, {'no_totals': ('to_estimate', 'to_approval', 'repair', 'pickup', 'total'), 'average': True})

    def advisors(run):
        agg = {}
        for j in Job.objects.filter(status='delivered', delivered_at__date__gte=run.date_from, delivered_at__date__lte=run.date_to).select_related('advisor'):
            k = str(j.advisor or '–')
            x = agg.setdefault(k, {'jobs': 0, 'net': 0, 'margin': 0, 'rated': 0, 'rating': 0, 'comebacks': 0})
            x['jobs'] += 1
            x['net'] += f(j.net)
            x['margin'] += f(j.margin)
            if j.rating:
                x['rated'] += 1
                x['rating'] += j.rating
        for j in Job.objects.filter(is_comeback=True, date__gte=run.date_from, date__lte=run.date_to).select_related('comeback_of__advisor'):
            k = str(j.comeback_of.advisor or '–') if j.comeback_of_id else '–'
            agg.setdefault(k, {'jobs': 0, 'net': 0, 'margin': 0, 'rated': 0, 'rating': 0, 'comebacks': 0})['comebacks'] += 1
        rows = [{'advisor': k, 'jobs': v['jobs'], 'net': round(v['net'], 2), 'average': round(v['net'] / v['jobs'], 2) if v['jobs'] else 0, 'margin': round(v['margin'], 2),
                 'rating': round(v['rating'] / v['rated'], 1) if v['rated'] else None, 'comebacks': v['comebacks']} for k, v in sorted(agg.items())]
        return ([('advisor', 'Service advisor', 'text'), ('jobs', 'Jobs delivered', 'number'), ('net', 'Sales (net)', 'number'), ('average', 'Average job', 'number'),
                 ('margin', 'Margin', 'number'), ('rating', 'Rating', 'number'), ('comebacks', 'Comebacks', 'number')], rows, {'no_totals': ('average', 'rating')})

    def declined(run):
        rows = []
        for ln in JobLine.objects.filter(status='declined', job__date__gte=run.date_from, job__date__lte=run.date_to).select_related('job__vehicle', 'job__customer'):
            j = ln.job
            again = JobLine.objects.filter(job__vehicle=j.vehicle, job__date__gt=j.date, description=ln.description).exclude(status='declined').exists()
            if again:
                continue
            rows.append({'date': j.date, 'job': j.number, 'customer': str(j.customer), 'phone': S.phone_of(j.customer), 'vehicle': j.vehicle.plate, 'work': ln.description,
                         'net': f(ln.net), '_url': u(j)})
        return ([('date', 'Date', 'date'), ('job', 'Job card', 'text'), ('customer', 'Customer', 'text'), ('phone', 'Phone', 'text'), ('vehicle', 'Vehicle', 'text'),
                 ('work', 'Declined work', 'text'), ('net', 'Net', 'number')], rows, {})

    def comebacks(run):
        rows = []
        for j in Job.objects.filter(is_comeback=True, date__gte=run.date_from, date__lte=run.date_to).select_related('vehicle', 'comeback_of'):
            o = j.comeback_of
            techs = ', '.join(str(t) for t in o.technicians.all()) if o else ''
            rows.append({'job': j.number, 'vehicle': j.vehicle.plate, 'first': o.number if o else '', 'first_date': o.delivered_at.date() if o and o.delivered_at else None,
                         'days': (j.date - o.delivered_at.date()).days if o and o.delivered_at else None, 'technicians': techs, 'reason': j.comeback_reason,
                         'cost': f(j.cost_parts + j.cost_labour), '_url': u(j)})
        return ([('job', 'Comeback job', 'text'), ('vehicle', 'Vehicle', 'text'), ('first', 'First job', 'text'), ('first_date', 'Delivered', 'date'), ('days', 'Days after', 'number'),
                 ('technicians', 'Technicians of the first job', 'text'), ('reason', 'Why', 'text'), ('cost', 'Cost of the rework', 'number')], rows, {'no_totals': ('days',)})

    def planner(run):
        rows = []
        # v1.105.4 one query for the period (was one per day and bay: a year of a workshop with many bays took minutes)
        aps = (Appointment.objects.filter(date__gte=run.date_from, date__lte=run.date_to, bay__is_active=True, status__in=('requested', 'confirmed'))
               .select_related('customer', 'vehicle', 'bay').order_by('date', 'time', 'pk')[:2000])
        for ap in aps:
            rows.append({'date': ap.date, 'bay': str(ap.bay), 'time': ap.time.strftime('%H:%M') if ap.time else '', 'what': f'{ap.number} {ap.get_job_type_display()}',
                         'who': str(ap.customer), 'vehicle': str(ap.vehicle or ap.vehicle_text), 'status': ap.get_status_display(), '_url': f'{page}r/appointment/{ap.pk}'})
        for j in Job.objects.filter(status__in=OPEN).select_related('bay', 'vehicle', 'customer'):
            rows.append({'date': j.date, 'bay': str(j.bay or '(no bay)'), 'time': j.promised.strftime('%d/%m %H:%M') if j.promised else '', 'what': f'{j.number} {j.get_status_display()}',
                         'who': str(j.customer), 'vehicle': j.vehicle.plate, 'status': 'In the workshop', '_url': u(j)})
        rows.sort(key=lambda r: (r['bay'], str(r['date']), r['time']))
        return ([('bay', 'Bay', 'text'), ('date', 'Date', 'date'), ('time', 'Time / promised', 'text'), ('what', 'Booking / job', 'text'), ('who', 'Customer', 'text'),
                 ('vehicle', 'Vehicle', 'text'), ('status', 'Status', 'text')], rows, {'filters': ['bay', 'status']})

    def load(run):
        rows = []
        for t in Technician.objects.filter(is_active=True).select_related('employee'):
            open_jobs = Job.objects.filter(technicians=t, status__in=OPEN)
            booked = sum((f(ln.qty) for ln in JobLine.objects.filter(job__in=open_jobs, kind='labour', status__in=('approved', 'proposed'))
                          if ln.technician_id in (None, t.pk)), 0.0)
            done = sum((f(x.hours) for x in TimeLog.objects.filter(technician=t, job__in=open_jobs, status__in=('done', 'paused'))), 0.0)
            left = max(0.0, booked - done)
            cap = f(t.week_hours) or 48.0
            rows.append({'technician': str(t), 'jobs': open_jobs.count(), 'booked': round(booked, 2), 'clocked': round(done, 2), 'left': round(left, 2), 'week': cap,
                         'load': round(100 * left / cap, 1) if cap else None})
        return ([('technician', 'Technician', 'text'), ('jobs', 'Open jobs', 'number'), ('booked', 'Sold hours', 'number'), ('clocked', 'Clocked', 'number'),
                 ('left', 'Hours left', 'number'), ('week', 'Hours a week', 'number'), ('load', 'Load % of a week', 'number')], rows, {'no_totals': ('load', 'week')})

    def warranty(run):
        rows = [{'claim': c.number, 'date': c.date, 'job': c.job.number, 'vehicle': c.job.vehicle.plate, 'from': str(c.claim_from), 'claimed': f(c.claimed), 'approved': f(c.approved),
                 'status': c.get_status_display(), 'invoice': c.invoice_number, '_url': f'{page}r/warranty/{c.pk}'}
                for c in WarrantyClaim.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('job__vehicle', 'claim_from')]
        return ([('claim', 'Claim', 'text'), ('date', 'Date', 'date'), ('job', 'Job card', 'text'), ('vehicle', 'Vehicle', 'text'), ('from', 'Claimed from', 'text'),
                 ('claimed', 'Claimed', 'number'), ('approved', 'Approved', 'number'), ('status', 'Status', 'text'), ('invoice', 'Invoice', 'text')], rows, {'filters': ['status', 'from']})

    def advances(run):
        rows = [{'number': x.number, 'date': x.date, 'job': x.job.number, 'customer': str(x.job.customer), 'amount': f(x.amount), 'applied': f(x.applied), 'open': f(x.amount - x.applied),
                 'method': x.get_method_display(), 'receipt': x.receipt, 'status': x.get_status_display(), '_url': u(x.job)}
                for x in Advance.objects.filter(date__gte=run.date_from, date__lte=run.date_to).select_related('job__customer')]
        return ([('number', 'Advance', 'text'), ('date', 'Date', 'date'), ('job', 'Job card', 'text'), ('customer', 'Customer', 'text'), ('amount', 'Amount', 'number'),
                 ('applied', 'Set against invoices', 'number'), ('open', 'Not set against yet', 'number'), ('method', 'How', 'text'), ('receipt', 'Receipt', 'text'),
                 ('status', 'Status', 'text')], rows, {'filters': ['status']})

    def sublet(run):
        rows = [{'job': ln.job.number, 'vehicle': ln.job.vehicle.plate, 'work': ln.description, 'supplier': str(ln.supplier or ''), 'order': ln.sublet_order, 'bill': ln.sublet_bill,
                 'cost': f(ln.cost), 'sold': f(ln.net), 'margin': f(ln.net - ln.cost), '_url': u(ln.job)}
                for ln in JobLine.objects.filter(kind='sublet', job__date__gte=run.date_from, job__date__lte=run.date_to).exclude(status='declined').select_related('job__vehicle', 'supplier')]
        return ([('job', 'Job card', 'text'), ('vehicle', 'Vehicle', 'text'), ('work', 'Outside work', 'text'), ('supplier', 'Supplier', 'text'), ('order', 'Order', 'text'),
                 ('bill', 'Supplier bill', 'text'), ('cost', 'Cost', 'number'), ('sold', 'Sold', 'number'), ('margin', 'Margin', 'number')], rows, {})

    def cores(run):
        rows = [{'job': ln.job.number, 'part': ln.description, 'charge': f(ln.core_charge), 'status': ln.get_core_status_display(), '_url': u(ln.job)}
                for ln in JobLine.objects.filter(core_charge__gt=0).exclude(core_status='').select_related('job')]
        return ([('job', 'Job card', 'text'), ('part', 'Part', 'text'), ('charge', 'Core charge', 'number'), ('status', 'Status', 'text')], rows, {'filters': ['status']})

    def loans(run):
        rows = [{'number': x.number, 'car': str(x.car), 'customer': str(x.customer), 'job': x.job.number if x.job_id else '', 'out': x.out_at, 'due': x.due_back,
                 'back': x.back_at, 'km': (x.km_back - x.km_out) if x.km_back else None, 'fee': f(x.fee), 'fines': f(x.fines), 'status': x.get_status_display(), '_url': f'{page}r/loan/{x.pk}'}
                for x in LoanOut.objects.filter(out_at__date__gte=run.date_from, out_at__date__lte=run.date_to).select_related('car', 'customer', 'job')]
        return ([('number', 'Loan', 'text'), ('car', 'Car', 'text'), ('customer', 'Customer', 'text'), ('job', 'Job card', 'text'), ('out', 'Out', 'datetime'), ('due', 'Due back', 'date'),
                 ('back', 'Back', 'datetime'), ('km', 'Km driven', 'number'), ('fee', 'Fee', 'number'), ('fines', 'Fines', 'number'), ('status', 'Status', 'text')], rows, {'filters': ['status']})

    def expiry(run):
        rows = [{'vehicle': r.vehicle.plate, 'customer': str(r.vehicle.customer), 'phone': S.phone_of(r.vehicle.customer), 'kind': r.get_kind_display(), 'due': r.due_date,
                 'status': r.get_status_display(), '_url': f'{page}r/vehicle/{r.vehicle_id}'}
                for r in Reminder.objects.filter(kind__in=('mulkiya', 'insurance', 'warranty', 'recall')).select_related('vehicle__customer').order_by('due_date')]
        return ([('vehicle', 'Vehicle', 'text'), ('customer', 'Customer', 'text'), ('phone', 'Phone', 'text'), ('kind', 'Alert', 'text'), ('due', 'Date', 'date'),
                 ('status', 'Status', 'text')], rows, {'filters': ['kind', 'status']})

    def tyres(run):
        rows = [{'number': x.number, 'vehicle': x.vehicle.plate, 'customer': str(x.vehicle.customer), 'tyres': x.tyres, 'location': x.location, 'in': x.date_in, 'out': x.date_out,
                 'fee': f(x.fee), 'status': x.get_status_display(), '_url': f'{page}r/tyres/{x.pk}'} for x in TyreStorage.objects.select_related('vehicle__customer').order_by('pk')]
        return ([('number', 'Storage', 'text'), ('vehicle', 'Vehicle', 'text'), ('customer', 'Customer', 'text'), ('tyres', 'Tyres', 'text'), ('location', 'Rack', 'text'),
                 ('in', 'In', 'date'), ('out', 'Out', 'date'), ('fee', 'Fee', 'number'), ('status', 'Status', 'text')], rows, {'filters': ['status']})

    return {'gar-wip': ('Work in progress', 'Garage', 'Open jobs by age with the parts, labour and sublet in work in progress.', wip, None, mgr),
            'gar-estimates': ('Estimate win rate', 'Garage', 'Approved and declined work by service advisor.', estimates, 'month', codes),
            'gar-turnaround': ('Turnaround by stage', 'Garage', 'Hours from check-in to estimate, approval, ready and delivery.', turnaround, 'month', codes),
            'gar-advisors': ('Service advisor sales', 'Garage', 'Jobs, sales, average job, margin, rating and comebacks per advisor.', advisors, 'month', mgr),
            'gar-declined': ('Declined work to follow up', 'Garage', 'Work the customer declined and has not done since – call them.', declined, 'month', codes),
            'gar-comebacks': ('Comebacks', 'Garage', 'Repeat repairs with the first job, its technicians and the rework cost.', comebacks, 'month', mgr),
            'gar-planner': ('Bay planner', 'Garage', 'Bookings by bay and time, and the jobs in the workshop.', planner, 'week', codes),
            'gar-load': ('Technician load', 'Garage', 'Sold hours of the open jobs against the clocked hours and a week of each technician.', load, None, codes),
            'gar-warranty-claims': ('Warranty claims', 'Garage', 'Claims to manufacturers and suppliers: claimed, approved, invoiced.', warranty, 'month', mgr),
            'gar-advances': ('Advances and online payments', 'Garage', 'Advances on jobs and what is set against the invoices.', advances, 'month', mgr),
            'gar-sublet': ('Sublet work', 'Garage', 'Outside work with the supplier, the bill, cost and margin.', sublet, 'month', codes),
            'gar-cores': ('Cores due', 'Garage', 'Old parts owed to the supplier for the core charge.', cores, None, codes),
            'gar-loans': ('Courtesy cars', 'Garage', 'Loans with the km, fee and fines.', loans, 'month', codes),
            'gar-expiry': ('Expiry and recall alerts', 'Garage', 'Mulkiya, insurance and warranty expiry and recall campaigns per vehicle.', expiry, None, codes),
            'gar-tyres': ('Tyre storage', 'Garage', 'Tyres kept for customers.', tyres, None, codes)}
