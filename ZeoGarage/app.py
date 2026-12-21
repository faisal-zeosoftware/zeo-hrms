"""ZEO Garage on the app kit (v1.83.0): appointments, vehicles, job cards from check-in to delivery, digital inspection, estimates with the
customer's approval, technicians and bays with time clocks, parts with Inventory and Purchase, insurance claims, invoices in Accounting,
service reminders, WhatsApp messages, feedback, packages, fleet contracts and job costing."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum

from zeo.appkit.engine import Act, App, AppError, Reg, d, in_branches, today
from zeo.appkit.engine import ids_link   # v1.106.16 (QA 12) cards open exactly what they count

from . import services as S
from .models import (OPEN, ROLES, Appointment, Bay, Brand, CarModel, Checklist, FaultCode, FleetContract, GarageEvent, GarageFile, GarageSequence,
                     GarageSettings, Inspection, Job, JobLine, Message, Package, Reminder, Service, Skill, Technician, Template, TimeLog, Vehicle)
from .packs import PACKS

PAGE = '/main-sidebar/zeo-garage/'

app = App(
    label='ZeoGarage', slug='zeo-garage', title='Garage', settings_model=GarageSettings, sequence_model=GarageSequence, event_model=GarageEvent,
    file_model=GarageFile, roles=ROLES, role_prefix='gar_', manager_role='gar_manager', packs=PACKS,
    pack_labels={k: v['label'] for k, v in PACKS.items()}, pack_descriptions={k: v['description'] for k, v in PACKS.items()},
    industry_from_company={'AUT': 'general', 'OTH': 'general'},
    pack_models={'brand': (Brand, 'name'), 'carmodel': (CarModel, 'name'), 'skill': (Skill, 'name'), 'service': (Service, 'code'), 'package': (Package, 'name'),
                 'bay': (Bay, 'code'), 'checklist': (Checklist, 'name'), 'fault': (FaultCode, 'code'), 'template': (Template, 'event')},
    links=(('ZeoInventory', 'Inventory', 'Parts are issued to the job and returned from the parts store; the cost goes on the job.'),
           ('ZeoPurchase', 'Purchase', 'Parts that are not in the store become a purchase request.'),
           ('ZeoLedger', 'Accounting', 'The tax invoices of the customer and of the insurer are made in Accounting; delivery checks the balance.'),
           ('ZeoSales', 'Sales', 'The invoices are made where Sales › "Invoices are made in" says (also a ZEO tax invoice without Accounting); '
                                 'Sales › credit control checks the customer\'s credit before the invoice.'),
           ('ZeoCRM', 'CRM', 'Customers and fleet companies are the shared business partners of CRM and Sales.')),
    page=PAGE,
)
app.settings_fields = ('currency', 'labour_rate', 'warehouse', 'labour_tax', 'approval_needed', 'approval_above', 'invoice_at', 'release_with_balance',
                       'service_km', 'service_months', 'remind_days', 'feedback', 'review_link', 'whatsapp_number', 'slot_minutes', 'open_from', 'open_to')

MGR = ('gar_manager',)
ADV = ('gar_manager', 'gar_advisor')
TECH = ('gar_manager', 'gar_advisor', 'gar_technician')
PARTS = ('gar_manager', 'gar_advisor', 'gar_parts')
VIEW = ('gar_advisor', 'gar_technician', 'gar_parts', 'gar_viewer')
ALL = ('gar_manager', 'gar_advisor', 'gar_technician', 'gar_parts', 'gar_viewer')


def run(fn):
    try:
        return fn()
    except S.GarageError as e:
        raise AppError(e.message, e.field)


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols], 'rows': rows}


def money(x):
    return float(x or 0)


def ago(dt):
    if not dt:
        return ''
    from django.utils import timezone
    m = int((timezone.now() - dt).total_seconds() // 60)
    return f'{m // 60} h {m % 60} min' if m >= 60 else f'{m} min'


try:
    from ZeoInventory.models import Warehouse as _Wh
    app.option('warehouses', lambda: _Wh.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), _Wh)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoMasters.models import Product as _Product
    app.option('items', lambda: _Product.objects.filter(is_active=True, is_sold=True), lambda x: f'{x.number} {x.name}', ('number', 'name', 'code', 'barcode'), _Product)
except Exception:   # noqa: BLE001
    pass
try:
    from EmpManagement.models import emp_master as _E
    app.option('employees', lambda: _E.objects.filter(is_active=True), lambda x: f'{x.emp_code} {x.emp_first_name} {x.emp_last_name or ""}'.strip(),
               ('emp_code', 'emp_first_name', 'emp_last_name'), _E)
except Exception:   # noqa: BLE001
    pass
app.option('vehicles', lambda: Vehicle.objects.filter(is_active=True).select_related('brand', 'model'), lambda x: f'{x} – {x.customer}', ('plate', 'vin', 'customer__name'), Vehicle)
app.option('brands', lambda: Brand.objects.filter(is_active=True), lambda x: x.name, ('name',), Brand)
app.option('car-models', lambda: CarModel.objects.filter(is_active=True).select_related('brand'), lambda x: str(x), ('name', 'brand__name'), CarModel)
app.option('services', lambda: Service.objects.filter(is_active=True), lambda x: str(x), ('code', 'name', 'category'), Service)
app.option('packages', lambda: Package.objects.filter(is_active=True), lambda x: x.name, ('name',), Package)
app.option('bays', lambda: Bay.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Bay)
app.option('technicians', lambda: Technician.objects.filter(is_active=True).select_related('employee'), lambda x: str(x),
           ('employee__emp_first_name', 'employee__emp_last_name', 'employee__emp_code'), Technician)
app.option('skills', lambda: Skill.objects.filter(is_active=True), lambda x: x.name, ('name',), Skill)
app.option('checklists', lambda: Checklist.objects.filter(is_active=True), lambda x: x.name, ('name',), Checklist)
app.option('fault-codes', lambda: FaultCode.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), FaultCode)
app.option('jobs', lambda: Job.objects.all().select_related('vehicle'), lambda x: f'{x.number} {x.vehicle.plate}', ('number', 'vehicle__plate'), Job)
app.option('job-lines', lambda: JobLine.objects.filter(kind='labour'), lambda x: x.description, ('description',), JobLine)
app.provide('garage.vehicles', lambda: Vehicle.objects.all(), lambda x: str(x), ('plate', 'vin'))
app.provide('garage.jobs', lambda: Job.objects.all(), lambda x: f'{x.number} {x.vehicle.plate}', ('number',))


# ------------------------------------------------------------------ vehicles
def vehicle_defaults(o, request):
    if not o.number:
        o.number = app.next_number('vehicle', 'VH', on=o)
    if o.model_id and not o.brand_id:
        o.brand_id = o.model.brand_id


def vehicle_check(o, request, old):
    o.plate = (o.plate or '').upper().replace(' ', '')
    if not o.plate:
        raise AppError('Enter the plate number.', 'plate')
    dup = Vehicle.objects.filter(plate=o.plate, plate_code=o.plate_code, plate_emirate=o.plate_emirate).exclude(pk=o.pk).first()
    if dup:
        raise AppError(f'{o.plate_emirate} {o.plate_code} {o.plate} is registered already ({dup.number}, {dup.customer}).', 'plate')
    if o.vin:
        o.vin = o.vin.upper().replace(' ', '')
        # v1.106.16 (QA 2/16) Arabic letters, emoji, quotes and tags were saved as a VIN; a VIN (or an older chassis number) has
        # Latin letters and digits only (a dash allowed in old chassis numbers)
        import re as _re
        if not _re.fullmatch(r'[A-Z0-9-]+', o.vin):
            raise AppError('A VIN has Latin letters and digits only.', 'vin')
        if len(o.vin) not in (17,) and o.year and o.year >= 1981:
            raise AppError('A VIN has 17 letters and digits.', 'vin')
        dupv = Vehicle.objects.filter(vin=o.vin).exclude(pk=o.pk).first()
        if dupv:
            raise AppError(f'VIN {o.vin} belongs to {dupv.plate} already.', 'vin')
    if o.model_id and o.brand_id and o.model.brand_id != o.brand_id:
        raise AppError(f'{o.model} is not a {o.brand}.', 'model')


def vehicle_extra(o, request):
    hist = list(S.history(o)[:20])
    rows = [{'date': d(j.date), 'job': j.number, 'km': j.odometer_in, 'type': j.get_job_type_display(), 'work': ', '.join(ln.description for ln in j.lines.filter(kind='labour').exclude(status='declined')[:4]),
             'total': money(j.total), 'status': j.get_status_display()} for j in hist]
    out = {'tables': [tbl('Service history', [('date', 'Date', 'text'), ('job', 'Job card', 'text'), ('km', 'Km', 'number'), ('type', 'Type', 'text'), ('work', 'Work', 'text'),
                                              ('total', 'Total', 'number'), ('status', 'Status', 'text')], rows)]}
    warn = []
    t = today()
    for label, dt in (('Mulkiya (registration)', o.registration_expiry), ('Insurance', o.insurance_expiry)):
        if dt and dt < t + timedelta(days=30):
            warn.append(f'{label} {"expired" if dt < t else "expires"} on {dt:%d/%m/%Y}.')
    if o.next_service_date and o.next_service_date <= t + timedelta(days=15):
        warn.append(f'Service due on {o.next_service_date:%d/%m/%Y}' + (f' or at {o.next_service_km:,} km' if o.next_service_km else '') + '.')
    if o.warranty_until and o.warranty_until >= t:
        warn.append(f'Under warranty until {o.warranty_until:%d/%m/%Y}.')
    out['warnings'] = warn
    out['totals'] = {'currency': S.settings().currency, 'subtotal': money(sum((j.net for j in hist), Decimal(0))), 'tax': money(sum((j.vat for j in hist), Decimal(0))),
                     'total': money(sum((j.total for j in hist), Decimal(0)))}
    return out


def a_check_in(o, request, f):
    j = run(lambda: S.open_job(vehicle=o, user=request.user, concern=f.s('concern'), odometer_in=f.i('odometer') or None, job_type=f.s('job_type') or 'service'))
    S.message(j, 'checkin', request.user)
    return {'message': f'Checked in: job card {j.number}.', 'open': f'r/job/{j.pk}'}


# ------------------------------------------------------------------ appointments
def appt_defaults(o, request):
    if not o.number:
        o.number = app.next_number('appointment', 'AP', on=o)
    if not o.date:
        o.date = today()
    if o.vehicle_id and not o.customer_id:
        o.customer_id = o.vehicle.customer_id
    o.advisor = o.advisor or request.user


def appt_check(o, request, old):
    if o.vehicle_id and o.customer_id and o.vehicle.customer_id != o.customer_id and not FleetContract.objects.filter(customer_id=o.customer_id).exists():
        raise AppError(f'{o.vehicle.plate} belongs to {o.vehicle.customer}.', 'vehicle')
    if o.bay_id and o.time:
        clash = Appointment.objects.filter(bay=o.bay, date=o.date, time=o.time, status__in=('requested', 'confirmed')).exclude(pk=o.pk).first()
        if clash:
            raise AppError(f'{o.bay} is booked at {str(o.time)[:5]} on {o.date} ({clash.number}).', 'time')


def a_appt_confirm(o, request, f):
    o.status = 'confirmed'
    o.save(update_fields=['status'])
    if o.vehicle_id:
        S.message(None, 'appointment', request.user, vehicle=o.vehicle)
    return {'message': f'Appointment {o.number} confirmed.'}


def a_appt_arrive(o, request, f):
    j = run(lambda: S.open_job(appt=o, user=request.user))
    S.message(j, 'checkin', request.user)
    return {'message': f'Arrived: job card {j.number} opened.', 'open': f'r/job/{j.pk}'}


def a_appt_status(status, msg):
    def fn(o, request, f):
        o.status = status
        o.save(update_fields=['status'])
        return {'message': msg}
    return fn


# ------------------------------------------------------------------ job card
def job_defaults(o, request):
    if not o.date:
        o.date = today()
    if o.vehicle_id and not o.customer_id:
        o.customer_id = o.vehicle.customer_id
    if o.vehicle_id and not o.odometer_in:
        o.odometer_in = o.vehicle.odometer
    o.advisor = o.advisor or request.user
    o.created_by = o.created_by or request.user


def job_check(o, request, old):
    if old is not None and old.status in ('delivered', 'cancelled'):
        raise AppError('A delivered job card is not changed.')
    if o.vehicle_id and old is None:
        op = Job.objects.filter(vehicle_id=o.vehicle_id, status__in=OPEN).exclude(pk=o.pk).first()
        if op:
            raise AppError(f'{o.vehicle.plate} already has an open job card {op.number}.', 'vehicle')
    if o.vehicle_id and o.odometer_in and o.vehicle.odometer and o.odometer_in < o.vehicle.odometer and old is None:
        raise AppError(f'The odometer ({o.odometer_in:,} km) is less than the last reading ({o.vehicle.odometer:,} km).', 'odometer_in')
    if o.is_insurance and not o.insurer_id:
        raise AppError('Choose the insurance company of the claim.', 'insurer')


def job_saver(o, request, creating, old):
    if not o.number:
        o.number = app.next_number('job', 'JC', on=o)
    if creating and not o.checked_in_at:
        from django.utils import timezone
        o.checked_in_at = timezone.now()
        c = S.contract(o.customer_id)
        o.fleet_monthly = bool(c and c.monthly)
    o.save()
    S.totals(o)
    return o


STEPS = ('checkin', 'inspection', 'estimate', 'approval', 'approved', 'in_progress', 'qc', 'ready', 'delivered')


def job_extra(o, request):
    st = S.settings()
    cur = st.currency
    out = {'totals': {'currency': cur, 'subtotal': money(o.net), 'tax': money(o.vat), 'total': money(o.total), 'labour': money(o.labour), 'parts': money(o.parts),
                      'other': money(o.other), 'customer pays': money(o.customer_share), **({'insurer pays': money(o.insurer_share)} if o.is_insurance else {}),
                      'cost': money(o.cost_parts + o.cost_labour + o.cost_other), 'margin': money(o.margin),
                      'margin_pct': round(float(o.margin / o.net * 100), 1) if o.net else None}}
    from .pdf import docs_for
    out['pdfs'] = docs_for(o)   # v1.83.0 job card, estimate, quotation, tax invoice
    warn = []
    if o.status in ('approval',):
        warn.append(f'Waiting for {o.customer} to approve {o.total:,.2f} – send the estimate on WhatsApp from Messages.')
    if o.hold_reason:
        warn.append(o.hold_reason)
    if o.promised and o.status in OPEN:
        from django.utils import timezone
        if o.promised < timezone.now():
            warn.append(f'Promised for {timezone.localtime(o.promised):%d/%m %H:%M} – late.')
    sug = S.suggestions(o) if o.status in ('checkin', 'inspection', 'estimate') else []
    if sug:
        warn.append('Suggested work: ' + '; '.join(f'{sv.name} ({why})' for sv, why in sug[:4]) + ' – press "Add suggested work".')
    v = o.vehicle
    if v.warranty_until and v.warranty_until >= o.date:
        warn.append(f'Under warranty until {v.warranty_until:%d/%m/%Y} – warranty work: payer "Warranty".')
    out['warnings'] = warn
    # the steps bar (Autorox-style progress)
    cur_i = STEPS.index(o.status) if o.status in STEPS else (5 if o.status in ('parts', 'hold') else -1)
    out['stages'] = [{'key': s_, 'label': dict(Job._meta.get_field('status').choices)[s_], 'done': i < cur_i, 'current': i == cur_i} for i, s_ in enumerate(STEPS)]
    lines = [{'kind': ln.get_kind_display(), 'item': ln.description, 'qty': float(ln.qty), 'price': money(ln.price), 'net': money(ln.net), 'payer': ln.get_payer_display(),
              'status': ln.get_status_display() + (' · suggested' if ln.suggested else '') + (' · inspection' if ln.from_inspection else ''),
              'issued': float(ln.issued) if ln.kind == 'part' else None} for ln in o.lines.all()]
    out['tables'] = [tbl('Estimate and work', [('kind', 'Type', 'text'), ('item', 'Work / part', 'text'), ('qty', 'Qty / hours', 'number'), ('price', 'Price', 'number'),
                                               ('net', 'Net', 'number'), ('payer', 'Paid by', 'text'), ('status', 'Status', 'text'), ('issued', 'Issued', 'number')], lines)]
    tl = [{'tech': str(t.technician), 'start': d(t.start), 'hours': float(t.hours) if t.status == 'done' else None, 'status': t.get_status_display() + (f' ({ago(t.start)})' if t.status == 'running' else '')}
          for t in o.times.select_related('technician__employee')]
    if tl:
        out['tables'].append(tbl('Technician time', [('tech', 'Technician', 'text'), ('start', 'Started', 'text'), ('hours', 'Hours', 'number'), ('status', 'Clock', 'text')], tl))
    ins = o.inspections.first()
    if ins:
        red = [r for r in ins.results or [] if r.get('status') in ('red', 'amber')]
        out['tables'].append(tbl('Inspection findings', [('item', 'Item', 'text'), ('status', 'Result', 'text'), ('note', 'Note', 'text')],
                                 [{'item': r.get('item'), 'status': {'red': 'Needs work now', 'amber': 'Soon'}[r['status']], 'note': r.get('note', '')} for r in red]))
    msgs = [{'at': d(m.at), 'event': m.get_event_display(), 'to': m.to, 'text': m.text[:90], 'link': m.link} for m in o.messages.all()[:10]]
    if msgs:
        out['tables'].append(tbl('Messages to the customer', [('at', 'When', 'text'), ('event', 'Message', 'text'), ('to', 'To', 'text'), ('text', 'Text', 'text'),
                                                               ('link', 'WhatsApp', 'link')], msgs))
    hist = [{'date': d(j.date), 'job': j.number, 'km': j.odometer_in, 'total': money(j.total)} for j in S.history(v, exclude=o.pk)[:5]]
    if hist:
        out['tables'].append(tbl('Previous visits', [('date', 'Date', 'text'), ('job', 'Job card', 'text'), ('km', 'Km', 'number'), ('total', 'Total', 'number')], hist))
    return out


def w(*statuses, roles=ADV):
    return lambda o, r: o.status in statuses and app.any(r, *roles)


def a_inspect(o, request, f):
    ins = run(lambda: S.start_inspection(o, request.user))
    return {'message': 'Inspection opened – mark every item green, amber or red and add photos.', 'open': f'r/inspection/{ins.pk}'}


def a_suggest(o, request, f):
    n = run(lambda: S.add_suggestions(o))
    return {'message': f'{n} suggested jobs added to the estimate (proposed).' if n else 'No suggestion for this concern – add the work yourself.'}


def a_package(o, request, f):
    p = Package.objects.filter(pk=f.i('package')).first()
    if p is None:
        raise AppError('Choose the package.', 'package')
    made = S.add_package(o, p)
    return {'message': f'{p.name}: {len(made)} lines added.'}


def a_estimate(o, request, f):
    auto = run(lambda: S.send_estimate(o, request.user))
    return {'message': 'Approved automatically (within the approval limit).' if auto else f'Estimate {o.total:,.2f} sent – waiting for the customer (open the WhatsApp message to send it).'}


def a_approve(o, request, f):
    run(lambda: S.approve(o, request.user, name=f.s('name'), via=f.s('via') or 'counter', declined=f.ids('declined') if f.has('declined') else ()))
    return {'message': f'Approved by {o.approved_by_name}: {o.total:,.2f}.'}


def _tech(request, f):
    t = Technician.objects.filter(pk=f.i('technician')).first() if f.i('technician') else None
    if t is None:
        e = app.my_emp(request)
        t = Technician.objects.filter(employee=e).first() if e else None
    return t


def a_start(o, request, f):
    t = _tech(request, f)
    if t is None and not f.i('technician'):   # v1.107.10 "Technician (empty: me)" left empty by someone who is not a technician: say so
        raise AppError('You are not set up as a technician – choose the technician (Garage › Technicians).', 'technician')
    run(lambda: S.clock_on(o, t))
    return {'message': f'{t} clocked on {o.number}.'}


def a_pause(o, request, f):
    n = run(lambda: S.clock_off(o, _tech(request, f) if f.i('technician') else None, reason=f.s('reason'), done=False))
    return {'message': f'{n} clock(s) paused.' if n else 'No clock was running.'}


def a_stop(o, request, f):
    n = run(lambda: S.clock_off(o, _tech(request, f) if f.i('technician') else None))
    return {'message': f'{n} clock(s) stopped.' if n else 'No clock was running.'}


def a_issue(o, request, f):
    q = f.j('qtys') if f.has('qtys') else None
    if isinstance(q, dict) and not any(Decimal(str(v or 0)) > 0 for v in q.values()):
        raise AppError('Enter the quantity on at least one part.', 'qtys')
    doc = run(lambda: S.issue_parts(o, q or None, request.user))
    return {'message': 'Parts issued' + (f' – {doc["number"]}' if doc else '') + '.'}


def a_return_parts(o, request, f):
    q = f.j('qtys') if f.has('qtys') else None
    doc = run(lambda: S.issue_parts(o, q or None, request.user, back=True))
    return {'message': 'Parts returned to the store' + (f' – {doc["number"]}' if doc else '') + '.'}


def a_request(o, request, f):
    rq = run(lambda: S.request_parts(o, request.user))
    return {'message': f'Purchase request {rq.number} made – the job waits for parts.'}


def a_hold(o, request, f):
    S.clock_off(o, done=False, reason='on hold')
    o.status, o.hold_reason = 'hold', f.s('reason')[:200]
    o.save(update_fields=['status', 'hold_reason'])
    return {'message': 'On hold.'}


def a_qc(o, request, f):
    run(lambda: S.to_qc(o))
    return {'message': 'Sent to the quality check.'}


def a_ready(o, request, f):
    run(lambda: S.ready(o, request.user))
    return {'message': 'Ready for pickup – the customer gets the message.' + (f' Invoiced: {o.invoice_numbers}.' if o.invoice_numbers else '')}


def a_invoice(o, request, f):
    nums = run(lambda: S.invoice(o, request.user, manager=app.any(request, *MGR), on=f.dt('date')))   # v1.101.0 an invoice date (empty: today)
    note = getattr(o, '_credit_note', '')
    return {'message': f'Invoice{"s" if len(nums) > 1 else ""} {", ".join(nums)} made ({o.invoiced:,.2f}).' + (f' {note}' if note else '')}


def a_deliver(o, request, f):
    _, blocked = run(lambda: S.deliver(o, request.user, odometer=f.i('odometer') or None, handed_to=f.s('handed_to'), manager=app.any(request, *MGR)))
    if blocked:
        return {'message': blocked}
    return {'message': f'Delivered. Next service {o.next_service_date:%d/%m/%Y} or {o.next_service_km:,} km.'}


def a_feedback(o, request, f):
    r = f.i('rating')
    if not r or not 1 <= r <= 5:
        raise AppError('Rate 1 to 5.', 'rating')
    o.rating, o.feedback = r, f.s('comment')
    o.save(update_fields=['rating', 'feedback'])
    return {'message': 'Feedback saved.' + (f' Send the review link: {S.settings().review_link}' if r >= 4 and S.settings().review_link else '')}


def a_message(o, request, f):
    m = S.message(o, f.s('event') or 'ready', request.user)
    return {'message': f'Message prepared for {m.to or "the customer (no mobile number)"} – open it in WhatsApp from Messages.' if m else 'No text for this message.'}


def a_cancel(o, request, f):
    if o.lines.filter(issued__gt=0).exists():
        raise AppError('Return the issued parts to the store first.')
    S.clock_off(o)
    o.status, o.hold_reason = 'cancelled', f.s('reason')[:200]
    o.save(update_fields=['status', 'hold_reason'])
    return {'message': 'Job cancelled.'}


# job lines
def line_defaults(o, request):
    if o.job_id:
        S.price_line(o)


def line_check(o, request, old):
    if o.job.status in ('ready', 'delivered', 'cancelled'):
        raise AppError('A finished job is not changed.')
    if not (o.service_id or o.product_id or o.description):
        raise AppError('Choose the work or the part, or describe it.', 'service')
    if old is not None and (old.qty != o.qty or old.service_id != o.service_id or old.product_id != o.product_id) and old.price == o.price:
        o.price = 0
    if o.kind == 'part' and old is not None and Decimal(o.qty) < Decimal(old.issued):
        raise AppError(f'{old.issued:g} are issued already – return them first.', 'qty')
    if o.job.status in ('approved', 'in_progress', 'parts', 'hold', 'qc') and old is None and o.status == 'proposed' and S.settings().approval_needed:
        o.status = 'proposed'   # extra work found during the repair: proposed until the customer approves it again
    if o.payer == 'insurer' and not o.job.is_insurance:
        raise AppError('Mark the job as an insurance job first.', 'payer')
    S.price_line(o)


def line_saver(o, request, creating, old):
    o.save()
    S.totals(o.job)
    return o


def a_line_approve(o, request, f):
    o.status = 'approved'
    o.save(update_fields=['status'])
    S.totals(o.job)
    return {'message': 'Approved.'}


def a_line_decline(o, request, f):
    o.status = 'declined'
    o.save(update_fields=['status'])
    S.totals(o.job)
    return {'message': 'Declined by the customer.'}


# inspection
def a_ins_done(o, request, f):
    n = run(lambda: S.finish_inspection(o))
    return {'message': f'Inspection done: {n} findings added to the estimate.', 'open': f'r/job/{o.job_id}'}


def ins_extra(o, request):
    res = o.results or []
    c = {k: sum(1 for r in res if (r.get('status') or 'na') == k) for k in ('green', 'amber', 'red', 'na')}
    warn = []
    if c['red'] or c['amber']:
        warn.append(f"{c['red']} red (now) and {c['amber']} amber (soon) – " + ('added to the estimate as proposed work.' if o.done else 'they go to the estimate when the inspection is done.'))
    def thin(t):
        try:
            return float(str(t.get('tread') or '').strip()) < 3
        except ValueError:
            return False
    low = [str(t.get('position') or '') for t in (o.tyres or []) if thin(t)]
    if low:
        warn.append('Tyre tread below 3 mm: ' + ', '.join(low) + '.')
    return {'warnings': warn}


# reminders, fleet
def a_rem_book(o, request, f):
    a = S.book_reminder(o, f.dt('date', required=True, label='Date'), request.user)
    return {'message': f'Booked: appointment {a.number}.', 'open': f'r/appointment/{a.pk}'}


def a_rem_send(o, request, f):
    S.message(None, 'reminder', request.user, vehicle=o.vehicle)
    from django.utils import timezone
    o.status, o.sent_at = 'sent', timezone.now()
    o.save(update_fields=['status', 'sent_at'])
    return {'message': 'Reminder prepared on WhatsApp.'}


def a_fleet_invoice(o, request, f):
    upto = f.dt('upto') or today()
    res, jobs = run(lambda: S.fleet_invoice(o.customer, upto, request.user))
    return {'message': f'Fleet invoice {res["number"]} for {len(jobs)} jobs: {res["total"]:,.2f}.'}


def a_msg_sent(o, request, f):
    o.status = 'sent'
    o.save(update_fields=['status'])
    return {'message': 'Marked as sent.'}


R = app.reg
JOB_FORM = ('vehicle', 'customer', 'date', 'job_type', 'priority', 'concern', 'diagnosis', 'advisor', 'bay', 'technicians', 'promised', 'odometer_in', 'fuel_in', 'keys',
            'spare_key', 'belongings', 'damage', 'checkin_list', 'fault_codes', 'is_insurance', 'insurer', 'claim_no', 'policy_no', 'accident_date', 'police_report',
            'surveyor', 'survey_date', 'claim_status', 'approved_amount', 'excess', 'cost_other', 'branch')
R(Reg('job', Job, 'Job card', 'Job cards', 'Workshop',
      cols=('number', 'date', 'vehicle', 'customer', 'job_type', 'bay', 'promised', 'total', 'status'),
      form=JOB_FORM, manage=MGR, view=VIEW, create=ADV, search=('number', 'vehicle__plate', 'vehicle__vin', 'customer__name', 'claim_no'),
      filters=('status', 'job_type', 'bay', 'customer', 'is_insurance', 'branch'), title='number', subtitle='vehicle',
      defaults=job_defaults, check=job_check, saver=job_saver, extra=job_extra, deletable=False, pdf='Job card',
      edit_when=lambda o: o.status not in ('delivered', 'cancelled'),
      info=('labour', 'parts', 'other', 'net', 'vat', 'total', 'customer_share', 'insurer_share', 'cost_parts', 'cost_labour', 'margin', 'sold_hours', 'clocked_hours',
            'approved_at', 'approved_by_name', 'approved_via', 'invoice_numbers', 'invoiced', 'parts_request', 'fleet_monthly', 'checked_in_at', 'ready_at', 'delivered_at',
            'odometer_out', 'handed_to', 'released_with_balance', 'next_service_date', 'next_service_km', 'rating', 'feedback', 'hold_reason'),
      tables={'checkin_list': [('group', 'Group', 'text'), ('item', 'Item', 'text'), ('ok', 'OK', 'bool'), ('note', 'Note', 'text')]},
      children=(('Work and parts', 'line', 'job'), ('Inspections', 'inspection', 'job'), ('Technician time', 'time', 'job'), ('Messages', 'message', 'job')),
      actions=[Act('inspect', 'Start inspection', a_inspect, w('checkin', 'inspection', 'estimate', roles=TECH), style='primary'),
               Act('suggest', 'Add suggested work', a_suggest, w('checkin', 'inspection', 'estimate', 'approval')),
               Act('package', 'Add a service package', a_package, w('checkin', 'inspection', 'estimate', 'approval'), fields=(('package', 'Package', 'opt:packages', True),)),
               Act('estimate', 'Send the estimate', a_estimate, w('checkin', 'inspection', 'estimate'), style='primary',
                   confirm='The estimate goes to the customer for approval (WhatsApp message prepared).'),
               Act('approve', 'Customer approved', a_approve, w('checkin', 'inspection', 'estimate', 'approval'), style='primary',
                   fields=(('name', 'Approved by (name)', 'text', False), ('via', 'How', 'choice:counter=At the counter|phone=Phone|whatsapp=WhatsApp|email=E-mail|insurer=Insurance approval', False),
                           ('declined', 'Lines declined by the customer', 'opt-multi:job-lines', False))),
               Act('start', 'Start work (clock on)', a_start, w('approved', 'in_progress', 'parts', 'hold', 'qc', roles=TECH), style='primary',
                   fields=(('technician', 'Technician (empty: me)', 'opt:technicians', False),)),
               Act('pause', 'Pause clock', a_pause, w('in_progress', roles=TECH), fields=(('technician', 'Technician (empty: all)', 'opt:technicians', False), ('reason', 'Why', 'text', False))),
               Act('stop', 'Stop clock', a_stop, w('in_progress', 'parts', 'hold', 'qc', roles=TECH), fields=(('technician', 'Technician (empty: all)', 'opt:technicians', False),)),
               Act('issue', 'Issue parts', a_issue, w('approved', 'in_progress', 'parts', 'hold', 'qc', roles=PARTS),
                   fields=(('qtys', 'Parts to issue', 'qtylines', False),), rows=S.part_rows),
               Act('return_parts', 'Return parts', a_return_parts, w('approved', 'in_progress', 'parts', 'hold', 'qc', roles=PARTS)),
               Act('request', 'Request parts (Purchase)', a_request, w('approved', 'in_progress', 'parts', 'hold', roles=PARTS),
                   confirm='Parts not in the store become a purchase request; the job waits for parts.'),
               Act('hold', 'Put on hold', a_hold, w('approved', 'in_progress', 'parts'), fields=(('reason', 'Why', 'text', True),)),
               Act('qc', 'Quality check', a_qc, w('approved', 'in_progress', 'parts', 'hold', roles=TECH)),
               Act('ready', 'Ready for pickup', a_ready, w('qc', 'in_progress'), style='primary', confirm='The clocks stop, the work is done and the customer gets the message.'),
               Act('invoice', 'Invoice', a_invoice, lambda o, r: o.status in ('ready', 'delivered') and not o.invoice_numbers and not o.fleet_monthly and app.any(r, *ADV),
                   fields=(('date', 'Invoice date (empty: today)', 'date', False),)),
               Act('deliver', 'Deliver to the customer', a_deliver, w('ready'), style='primary',
                   fields=(('odometer', 'Odometer out (km)', 'int', False), ('handed_to', 'Handed over to', 'text', False))),
               Act('feedback', 'Customer feedback', a_feedback, w('delivered'), fields=(('rating', 'Rating 1–5', 'int', True), ('comment', 'Comment', 'text', False))),
               Act('message', 'Message the customer', a_message, lambda o, r: app.any(r, *ADV),
                   fields=(('event', 'Message', 'choice:checkin=Checked in|estimate=Estimate|approved=Approved|parts=Waiting for parts|ready=Ready for pickup|delivered=Thank you|feedback=Feedback', True),)),
               Act('cancel', 'Cancel', a_cancel, w(*OPEN, roles=MGR), style='danger', fields=(('reason', 'Why', 'text', True),))],
      help='The job card from check-in to delivery: inspection, estimate and approval, technicians and clocks, parts, quality check, invoice and delivery.'))
# v1.107.15 (QA 13 by hand on 1.107.14): picking the vehicle on a new job card left Customer empty and the form refused "Customer required",
# though job_defaults takes the customer from the vehicle (the vehicle is required) – the register fills it
app.regs['job'].filled = ('customer',)
R(Reg('line', JobLine, 'Work / part', 'Work and parts', 'Workshop',
      cols=('kind', 'service', 'product', 'description', 'qty', 'price', 'discount', 'net', 'payer', 'technician', 'issued', 'status'),
      form=('job', 'kind', 'service', 'product', 'description', 'qty', 'price', 'discount', 'tax_code', 'payer', 'technician', 'status'), manage=MGR, view=VIEW, create=TECH,
      child_of='job', search=('description',), filters=('kind', 'status'), title='description', defaults=line_defaults, check=line_check, saver=line_saver,
      edit_when=lambda o: o.job.status not in ('ready', 'delivered', 'cancelled'), files=False, deletable=True, info=('net', 'vat', 'issued', 'unit_cost', 'suggested', 'from_inspection'),
      actions=[Act('approve', 'Approve', a_line_approve, lambda o, r: o.status == 'proposed' and app.any(r, *ADV)),
               Act('decline', 'Declined by the customer', a_line_decline, lambda o, r: o.status == 'proposed' and app.any(r, *ADV))]))
R(Reg('inspection', Inspection, 'Inspection', 'Inspections', 'Workshop', cols=('job', 'date', 'inspector', 'summary', 'done'),
      form=('job', 'checklist', 'date', 'inspector', 'results', 'tyres', 'summary'), manage=MGR, view=VIEW, create=TECH, child_of='job', search=('job__number',),
      filters=('done',), title='job', extra=ins_extra, edit_when=lambda o: not o.done,
      tables={'results': [('group', 'Group', 'text'), ('item', 'Item', 'text'), ('status', 'Result', 'choice', 'green=OK (green)|amber=Soon (amber)|red=Now (red)|na=Not checked'),
                          ('note', 'Note', 'text')],
              'tyres': [('position', 'Tyre', 'text'), ('tread', 'Tread (mm)', 'decimal'), ('pressure', 'Pressure (psi)', 'decimal'), ('note', 'Note', 'text')]},
      actions=[Act('done', 'Inspection done – to the estimate', a_ins_done, lambda o, r: not o.done and app.any(r, *TECH), style='primary')],
      help='Every item green, amber or red with a note; add photos as files. Red and amber items go to the estimate.'))
R(Reg('time', TimeLog, 'Clock entry', 'Technician time', 'Workshop', cols=('job', 'technician', 'start', 'end', 'hours', 'status', 'pause_reason'),
      form=('job', 'technician', 'start', 'end', 'hours', 'status', 'pause_reason'), manage=MGR, view=VIEW, create=MGR, child_of='job', search=('job__number',),
      filters=('technician', 'status'), title='technician', files=False, deletable=True))
R(Reg('vehicle', Vehicle, 'Vehicle', 'Vehicles', 'Workshop',
      cols=('number', 'plate_emirate', 'plate_code', 'plate', 'brand', 'model', 'year', 'customer', 'odometer', 'next_service_date', 'is_active'),
      form=('plate_emirate', 'plate_code', 'plate', 'customer', 'brand', 'model', 'year', 'vin', 'engine_no', 'colour', 'fuel', 'gearbox', 'odometer', 'driver', 'driver_phone',
            'registration_expiry', 'insurer', 'policy_no', 'insurance_expiry', 'warranty_until', 'next_service_date', 'next_service_km', 'notes', 'is_active'),
      manage=MGR, view=VIEW, create=ADV, search=('plate', 'vin', 'number', 'customer__name', 'driver'), filters=('brand', 'fuel', 'customer', 'is_active'),
      title='plate', subtitle='customer', defaults=vehicle_defaults, check=vehicle_check, extra=vehicle_extra, deletable=True,
      info=('number', 'last_service'), children=(('Job cards', 'job', 'vehicle'), ('Service reminders', 'reminder', 'vehicle')),
      actions=[Act('checkin', 'Check in (walk-in)', a_check_in, lambda o, r: app.any(r, *ADV), style='primary',
                   fields=(('odometer', 'Odometer now (km)', 'int', False), ('job_type', 'Job', 'choice:service=Periodic service|repair=Repair|body=Body and paint|tyres=Tyres|ac=A/C|diagnosis=Diagnosis|warranty=Warranty|pdi=Inspection', False),
                           ('concern', 'What the customer says', 'text', False)))],
      help='Every vehicle with its owner, VIN, Mulkiya and insurance expiry, warranty and the full service history.'))
R(Reg('appointment', Appointment, 'Appointment', 'Appointments', 'Workshop',
      cols=('number', 'date', 'time', 'customer', 'vehicle', 'job_type', 'source', 'bay', 'status'),
      form=('date', 'time', 'customer', 'phone', 'vehicle', 'vehicle_text', 'job_type', 'package', 'concern', 'source', 'bay', 'advisor', 'pickup', 'branch'),
      manage=MGR, view=VIEW, create=ADV, search=('number', 'customer__name', 'vehicle__plate', 'vehicle_text', 'phone'), filters=('status', 'date', 'source', 'bay'),
      title='number', subtitle='customer', defaults=appt_defaults, check=appt_check, deletable=True, edit_when=lambda o: o.status in ('requested', 'confirmed'),
      info=('job',),
      actions=[Act('confirm', 'Confirm', a_appt_confirm, lambda o, r: o.status == 'requested' and app.any(r, *ADV), style='primary'),
               Act('arrive', 'Arrived – open the job card', a_appt_arrive, lambda o, r: o.status in ('requested', 'confirmed') and app.any(r, *ADV), style='primary'),
               Act('no_show', 'No show', a_appt_status('no_show', 'Marked as no show.'), lambda o, r: o.status in ('requested', 'confirmed') and app.any(r, *ADV)),
               Act('cancel', 'Cancel', a_appt_status('cancelled', 'Cancelled.'), lambda o, r: o.status in ('requested', 'confirmed') and app.any(r, *ADV), style='danger')],
      help='Bookings by phone, WhatsApp, the website or a reminder; Arrived opens the job card with the package.'))
R(Reg('reminder', Reminder, 'Service reminder', 'Service reminders', 'Workshop', cols=('vehicle', 'due_date', 'due_km', 'reason', 'status', 'sent_at'),
      form=('vehicle', 'due_date', 'due_km', 'reason', 'status'), manage=MGR, view=VIEW, create=ADV, search=('vehicle__plate', 'vehicle__customer__name'),
      filters=('status',), title='vehicle', files=False, deletable=True, info=('appointment',),
      actions=[Act('send', 'Send reminder', a_rem_send, lambda o, r: o.status in ('due', 'sent') and app.any(r, *ADV)),
               Act('book', 'Book an appointment', a_rem_book, lambda o, r: o.status in ('due', 'sent') and app.any(r, *ADV), style='primary',
                   fields=(('date', 'Date', 'date', True),))]))
R(Reg('message', Message, 'Message', 'Messages', 'Workshop', cols=('at', 'job', 'event', 'channel', 'to', 'text', 'status'), form=(), manage=MGR, view=VIEW, create='none',
      child_of='job', search=('to', 'text', 'job__number'), filters=('event', 'status'), title='event', files=False, info=('link',),
      actions=[Act('sent', 'Mark as sent', a_msg_sent, lambda o, r: o.status == 'prepared' and app.any(r, *ADV))]))
# set-up
R(Reg('technician', Technician, 'Technician', 'Technicians', 'Setup', cols=('employee', 'bay', 'cost_rate', 'incentive', 'target_efficiency', 'is_active'),
      form=('employee', 'skills', 'bay', 'cost_rate', 'incentive', 'target_efficiency', 'is_active'), manage=MGR, view=ALL, search=('employee__emp_first_name', 'employee__emp_code'),
      filters=('is_active',), title='employee', help='Technicians are employees of HR: skills, cost per hour (job costing), incentive on labour sold, target efficiency.'))
R(Reg('bay', Bay, 'Bay', 'Bays', 'Setup', cols=('code', 'name', 'kind', 'branch', 'is_active'), form=('code', 'name', 'kind', 'branch', 'is_active'), manage=MGR, view=ALL,
      search=('code', 'name'), filters=('kind', 'is_active'), title='name'))
R(Reg('service', Service, 'Labour operation', 'Labour operations', 'Setup', cols=('code', 'name', 'category', 'hours', 'price', 'skill', 'is_active'),
      form=('code', 'name', 'name_ar', 'category', 'hours', 'price', 'skill', 'keywords', 'parts', 'is_active'), manage=MGR, view=ALL, search=('code', 'name', 'category'),
      filters=('category', 'is_active'), title='name', tables={'parts': [('product', 'Part', 'opt', 'items'), ('qty', 'Qty', 'decimal')]},
      help='Flat-rate operations: standard hours (what the customer pays and the technician\'s efficiency is measured on), the usual parts and the concern words that suggest it.'))
R(Reg('package', Package, 'Service package', 'Service packages', 'Setup', cols=('name', 'interval_km', 'interval_months', 'price', 'is_active'),
      form=('name', 'brands', 'interval_km', 'interval_months', 'price', 'lines', 'is_active'), manage=MGR, view=ALL, search=('name',), filters=('is_active',), title='name',
      tables={'lines': [('kind', 'Type', 'choice', 'labour=Labour|part=Part|other=Other'), ('service', 'Labour operation', 'opt', 'services'), ('product', 'Part', 'opt', 'items'),
                        ('description', 'Description', 'text'), ('qty', 'Qty / hours', 'decimal'), ('price', 'Price', 'decimal')]},
      help='Fixed-price packages (minor and major service, A/C service …); the price is spread over the lines.'))
R(Reg('fleet', FleetContract, 'Fleet contract', 'Fleet contracts', 'Setup', cols=('customer', 'labour_rate', 'parts_discount', 'monthly', 'approval_limit', 'valid_to', 'is_active'),
      form=('customer', 'contact', 'phone', 'labour_rate', 'parts_discount', 'monthly', 'approval_limit', 'valid_to', 'is_active'), manage=MGR, view=ALL,
      search=('customer__name', 'contact'), filters=('monthly', 'is_active'), title='customer',
      actions=[Act('invoice', 'Monthly invoice', a_fleet_invoice, lambda o, r: o.monthly and app.any(r, *MGR), style='primary', fields=(('upto', 'Jobs up to (empty: today)', 'date', False),))],
      help='Fleet and corporate customers: their labour rate, parts discount, no approval up to a limit, and one invoice a month for all their jobs.'))
R(Reg('brand', Brand, 'Make', 'Makes', 'Setup', cols=('name', 'country', 'is_active'), form=('name', 'country', 'is_active'), manage=MGR, view=ALL, search=('name',),
      filters=('is_active',), title='name', files=False, children=(('Models', 'carmodel', 'brand'),)))
R(Reg('carmodel', CarModel, 'Model', 'Models', 'Setup', cols=('brand', 'name', 'body', 'is_active'), form=('brand', 'name', 'body', 'is_active'), manage=MGR, view=ALL,
      search=('name', 'brand__name'), filters=('brand', 'body'), title='name', files=False, child_of='brand'))
R(Reg('checklist', Checklist, 'Checklist', 'Checklists', 'Setup', cols=('name', 'kind', 'is_active'), form=('name', 'kind', 'items', 'is_active'), manage=MGR, view=ALL,
      search=('name',), filters=('kind',), title='name', tables={'items': [('group', 'Group', 'text'), ('item', 'Item', 'text')]}))
R(Reg('fault', FaultCode, 'Fault code', 'Fault codes (DTC)', 'Setup', cols=('code', 'name', 'system', 'is_active'), form=('code', 'name', 'system', 'services', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('system',), title='code', files=False,
      help='OBD fault codes with the work they suggest – read them at diagnosis and press "Add suggested work".'))
R(Reg('skill', Skill, 'Skill', 'Skills', 'Setup', cols=('name', 'is_active'), form=('name', 'is_active'), manage=MGR, view=ALL, search=('name',), filters=(), title='name', files=False))
R(Reg('template', Template, 'Message text', 'Message texts', 'Setup', cols=('event', 'channel', 'text', 'is_active'), form=('event', 'channel', 'text', 'text_ar', 'is_active'),
      manage=MGR, view=ALL, search=('text',), filters=('event', 'channel'), title='event', files=False,
      help='WhatsApp / SMS texts for each step: {customer} {vehicle} {plate} {job} {total} {date} {link}.'))


# ------------------------------------------------------------------ home (Autorox-style job queue), my work
def dashboard(request):
    from django.utils import timezone
    t = today()
    cur = S.settings().currency
    jobs = in_branches(Job.objects.all(), request)
    open_ = jobs.filter(status__in=OPEN)
    by = dict(open_.values_list('status').annotate(n=Count('id')))
    month = jobs.filter(status='delivered', delivered_at__date__gte=t.replace(day=1))
    rev = month.aggregate(s=Sum('net'))['s'] or 0
    deliv = list(month.exclude(checked_in_at=None))
    tat = (sum(((j.delivered_at - j.checked_in_at).total_seconds() for j in deliv), 0) / len(deliv) / 3600) if deliv else None
    appts = Appointment.objects.filter(date=t, status__in=('requested', 'confirmed'))
    late = open_.filter(promised__lt=timezone.now())
    rated = jobs.exclude(rating=None)
    csat = rated.aggregate(s=Sum('rating'))['s'] / rated.count() if rated.exists() else None
    clocks = TimeLog.objects.filter(status='running').select_related('job__vehicle', 'technician__employee')
    lbl = dict(Job._meta.get_field('status').choices)
    return {'cards': [{'label': 'Vehicles in the workshop', 'value': open_.count(), 'link': 'r/job'},
                      {'label': 'Appointments today', 'value': appts.count(), 'link': ids_link('appointment', appts)},
                      {'label': 'Waiting for approval', 'value': by.get('approval', 0), 'tone': 'bad' if by.get('approval') else 'ok', 'link': 'r/job?status=approval'},
                      {'label': 'Waiting for parts', 'value': by.get('parts', 0), 'tone': 'bad' if by.get('parts') else 'ok', 'link': 'r/job?status=parts'},
                      {'label': 'Ready for pickup', 'value': by.get('ready', 0), 'link': 'r/job?status=ready'},
                      {'label': 'Late (past promised time)', 'value': late.count(), 'tone': 'bad' if late.exists() else 'ok'},
                      {'label': f'Revenue this month ({cur})', 'value': f'{float(rev):,.2f}'},
                      {'label': 'Average turnaround', 'value': f'{tat:.1f} h' if tat is not None else '–'},
                      {'label': 'Customer rating', 'value': f'{csat:.1f} / 5' if csat else '–'}],
            'bars': [{'title': 'Job queue', 'items': [{'label': lbl[s_], 'value': by.get(s_, 0)} for s_ in OPEN]},
                     {'title': 'Revenue this month by job type', 'items': [{'label': dict(Job._meta.get_field('job_type').choices)[k], 'value': round(float(v or 0), 2)}
                                                                          for k, v in month.values_list('job_type').annotate(s=Sum('net'))]}],
            'lists': [{'title': 'Technicians on the clock', 'kind': 'job', 'rows': [{'id': c.job_id, 'title': f'{c.technician} – {c.job.vehicle.plate}', 'sub': c.job.number,
                                                                                    'badge': ago(c.start)} for c in clocks[:12]]},
                      {'title': 'Appointments today', 'kind': 'appointment', 'rows': [{'id': a.pk, 'title': f'{a.time:%H:%M} {a.customer}' if a.time else str(a.customer),
                                                                                       'sub': str(a.vehicle or a.vehicle_text), 'badge': a.get_job_type_display()} for a in appts[:12]]},
                      {'title': 'Ready for pickup', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.vehicle.plate} {j.customer}', 'sub': j.number, 'badge': f'{j.total:,.2f}'}
                                                                            for j in open_.filter(status='ready').select_related('vehicle', 'customer')[:12]]},
                      {'title': 'Late', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.vehicle.plate} {j.customer}', 'sub': f'{j.number} · {j.get_status_display()}',
                                                                 'badge': f'{timezone.localtime(j.promised):%d/%m %H:%M}'} for j in late.select_related('vehicle', 'customer')[:12]]}]}


def my_work(request):
    out = []
    e = app.my_emp(request)
    tech = Technician.objects.filter(employee=e).first() if e else None
    if tech:
        out.append({'title': 'My jobs', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.number} {j.vehicle.plate}', 'sub': j.get_status_display()}
                                                                  for j in Job.objects.filter(technicians=tech, status__in=OPEN).select_related('vehicle')[:30]]})
    if app.any(request, *ADV):
        out.append({'title': 'Waiting for the customer', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.number} {j.vehicle.plate}', 'badge': f'{j.total:,.2f}'}
                                                                               for j in Job.objects.filter(status='approval').select_related('vehicle')[:30]]})
        out.append({'title': 'Ready for pickup', 'kind': 'job', 'rows': [{'id': j.pk, 'title': f'{j.number} {j.vehicle.plate}', 'sub': str(j.customer)}
                                                                       for j in Job.objects.filter(status='ready').select_related('vehicle', 'customer')[:30]]})
    return out


app.dashboard, app.my_work, app.daily = dashboard, my_work, S.daily

from ZeoMasters.extensions import attach as _attach_partners  # noqa: E402
_attach_partners(app)

from zeo.appkit.features import Feature as _F   # noqa: E402

app.features = [
    _F('inspection', 'Digital inspection', 'Workshop', 'Multi-point inspection green / amber / red with photos and tyres; findings go to the estimate.',
       regs=('inspection', 'checklist'), in_use=lambda: Inspection.objects.count()),
    _F('clock', 'Technician time clock', 'Workshop', 'Clock on and off a job; clocked against sold hours (efficiency) and the labour cost of the job.', regs=('time',),
       in_use=lambda: TimeLog.objects.count()),
    _F('insurance', 'Insurance jobs', 'Billing', 'Claims, surveyor, approved amount and the customer excess; the insurer\'s and the customer\'s invoices.',
       fields={'job': ('is_insurance', 'insurer', 'claim_no', 'policy_no', 'accident_date', 'police_report', 'surveyor', 'survey_date', 'claim_status', 'approved_amount', 'excess')},
       in_use=lambda: Job.objects.filter(is_insurance=True).count()),
    _F('fleet', 'Fleet contracts', 'Billing', 'Fleet customers with their own labour rate, parts discount and one invoice a month.', regs=('fleet',),
       in_use=lambda: FleetContract.objects.count()),
    _F('packages', 'Service packages', 'Selling', 'Fixed-price minor and major services, A/C service …', regs=('package',), in_use=lambda: Package.objects.count()),
    _F('diagnostics', 'Fault codes and suggested work', 'Workshop', 'OBD fault codes and concern words suggest the labour and parts.', regs=('fault',),
       fields={'job': ('fault_codes',)}, in_use=lambda: FaultCode.objects.count()),
    _F('reminders', 'Service reminders', 'Customers', 'Next service by date and km; reminders on WhatsApp and booking from the reminder.', regs=('reminder',),
       in_use=lambda: Reminder.objects.count()),
]
for _f in app.features:
    _f.standard = True   # a garage uses all of them from the first day; each can be switched off in Settings › Features
app.presets = {'all': ('Everything', tuple(f.key for f in app.features))}


# ------------------------------------------------------------------ v1.101.2 a simple start (keep this block last)
# A new garage sees job cards, vehicles, appointments, technicians, bays, services and the digital inspection. The time clock, insurance
# jobs, fleet contracts, service packages, fault codes and service reminders are switched on in Settings › Features when needed; a garage
# that already uses one keeps it. The pack's own packages and fault codes do not count as "in use".
_VEH = {'insurance': ('insurer', 'policy_no', 'insurance_expiry'), 'reminders': ('next_service_date', 'next_service_km'), 'fleet': ('driver', 'driver_phone')}
for _f in app.features:
    _f.standard = _f.key == 'inspection'
    if _f.key in _VEH:   # the vehicle fields of the feature
        _f.fields['vehicle'] = tuple(_f.fields.get('vehicle', ())) + _VEH[_f.key]
    if _f.key == 'packages':
        _f.in_use = lambda: Package.objects.filter(pack='').count() + Appointment.objects.filter(package__isnull=False).count()
    if _f.key == 'diagnostics':
        _f.in_use = lambda: FaultCode.objects.filter(pack='').count() + Job.objects.filter(fault_codes__isnull=False).distinct().count()
app.presets = {'workshop': ('Workshop – everything for a garage', tuple(f.key for f in app.features)), 'all': ('Everything', tuple(f.key for f in app.features))}


from . import app2  # noqa: E402,F401  v1.105.2 the garage gaps (screens, actions, features) – keep this line last
