"""ZEO Garage (v1.83.0) – the workshop rules: prices of a line, totals and the insurance split, the job's steps from check-in to delivery,
suggested work, the technician's clock, parts from Inventory and Purchase, invoices in Accounting, reminders, messages and job costing."""
import logging
import re
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import quote

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (OPEN, Appointment, FleetContract, Inspection, Job, JobLine, Message, Reminder, Service, Template, Technician, TimeLog,
                     Vehicle, GarageSettings)

log = logging.getLogger(__name__)
D0 = Decimal('0')


class GarageError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


def must(cond, message, field=None):
    if not cond:
        raise GarageError(message, field)


def r2(x):
    return Decimal(x or 0).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def qn(x):
    x = Decimal(x or 0)
    return f'{x.quantize(Decimal(1)) if x == x.to_integral() else x.normalize():,}'


def settings():
    return GarageSettings.get()


def app():
    from .app import app as a
    return a


def now():
    return timezone.now()


def active(key, label):
    from zeo.appkit.engine import REGISTRY
    try:
        from ZeoApps.services import is_active
        return label in REGISTRY and is_active(key)
    except Exception:   # noqa: BLE001
        return False


def call(label, name, **kw):
    from zeo.appkit.engine import REGISTRY, AppError
    a = REGISTRY.get(label)
    if a is None or name not in a.hooks:
        return None
    try:
        return a.hooks[name](**kw)
    except AppError as e:
        raise GarageError(e.message, e.field)
    except Exception as e:   # noqa: BLE001 – the other app's own error, its message on the screen
        if hasattr(e, 'message'):
            raise GarageError(e.message, getattr(e, 'field', None))
        raise


def vat_rate(code):
    if not code:
        return D0
    try:
        from ZeoLedger.models import Tax
        t = Tax.objects.filter(code=code).first()
        if t is not None:
            return Decimal(t.rate) if t.treatment in ('SR', 'BL') else D0
    except Exception:   # noqa: BLE001
        pass
    return Decimal(5) if code == 'SR' else D0


def contract(partner_id):
    return FleetContract.objects.filter(customer_id=partner_id, is_active=True).first()


# ------------------------------------------------------------------ prices and totals
def labour_rate(job):
    c = contract(job.customer_id)
    return Decimal(c.labour_rate) if c and c.labour_rate else Decimal(settings().labour_rate)


def price_line(ln):
    """the description, quantity (hours), price and VAT of a line; the user's own price is kept"""
    st = settings()
    j = ln.job
    if ln.service_id:
        sv = ln.service
        ln.kind = 'labour' if ln.kind in ('', None, 'part') and not ln.product_id else ln.kind
        if not ln.description:
            ln.description = sv.name
        if not ln.price:
            if sv.price:
                ln.qty, ln.price = Decimal(1), Decimal(sv.price)
            else:
                if not ln.qty or ln.qty == 1:
                    ln.qty = Decimal(sv.hours or 1)
                ln.price = labour_rate(j)
        if not ln.tax_code:
            ln.tax_code = st.labour_tax or 'SR'
    elif ln.product_id:
        p = ln.product
        if ln.kind == 'labour':
            ln.kind = 'part'
        if not ln.description:
            ln.description = p.name
        if not ln.price:
            ln.price = Decimal(p.sale_price or 0)
            c = contract(j.customer_id)
            if c and c.parts_discount and not ln.discount:
                ln.discount = c.parts_discount
        if not ln.tax_code:
            ln.tax_code = 'SR' if not p.tax_id or Decimal(p.tax.rate or 0) > 0 else 'ZR'
        if not ln.unit_cost:
            uc = call('ZeoInventory', 'unit_cost', product_id=p.pk, warehouse_id=st.warehouse_id) if active('inventory', 'ZeoInventory') and p.track_stock else None
            ln.unit_cost = Decimal(str(uc)) if uc is not None else Decimal(p.cost_price or 0)
    elif ln.kind == 'labour' and not ln.price and not ln.from_inspection:   # an inspection finding is priced by the advisor
        ln.price = labour_rate(j)
        ln.tax_code = ln.tax_code or st.labour_tax or 'SR'
    if not ln.tax_code:
        ln.tax_code = 'SR'
    ln.net = r2(Decimal(ln.qty) * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))
    ln.vat = r2(ln.net * vat_rate(ln.tax_code) / 100)
    return ln


def billable(job):
    return job.lines.exclude(status='declined')


def totals(job):
    lab = par = oth = vat = ins = wty = D0
    sold = D0
    cost_parts = D0
    for ln in billable(job):
        if ln.kind == 'labour':
            lab += ln.net
            sold += Decimal(ln.qty)
        elif ln.kind == 'part':
            par += ln.net
        else:
            oth += ln.net
        vat += ln.vat
        if ln.payer == 'insurer':
            ins += ln.net + ln.vat
        elif ln.payer == 'warranty':   # v1.105.2 warranty / goodwill work is not the customer's (claimed from the manufacturer or the workshop's cost)
            wty += ln.net + ln.vat
        if ln.kind == 'part':
            cost_parts += r2(Decimal(ln.issued) * Decimal(ln.unit_cost or 0))
    clocked = D0
    cost_lab = D0
    for t in job.times.select_related('technician'):
        h = t.hours if t.status == 'done' else Decimal(str(round((now() - t.start).total_seconds() / 3600, 2)))
        clocked += h
        cost_lab += r2(h * Decimal(t.technician.cost_rate or 0))
    job.labour, job.parts, job.other = r2(lab), r2(par), r2(oth)
    job.net = r2(lab + par + oth)
    job.vat = r2(vat)
    job.total = r2(job.net + job.vat)
    excess = (Decimal(job.excess or 0) + Decimal(job.depreciation or 0)) if job.is_insurance else D0   # v1.105.2 + the depreciation / betterment the insurer deducts
    excess_gross = r2(excess * (1 + vat_rate('SR') / 100))   # the excess is billed to the customer with VAT (and taken off the insurer's invoice)
    job.insurer_share = r2(max(D0, ins - excess_gross)) if job.is_insurance else D0
    job.customer_share = r2(job.total - job.insurer_share - wty)   # v1.105.2 less the warranty / goodwill work
    job.cost_parts, job.cost_labour = r2(cost_parts), r2(cost_lab)
    sublet = sum((Decimal(ln.cost or 0) for ln in billable(job).filter(kind='sublet')), D0)   # v1.105.2 the supplier's cost of the outside work
    try:
        from .services2 import tagged_cost
        job.cost_tagged = tagged_cost(job)   # v1.105.2 bills, journals and expenses tagged to the job in Accounting
    except Exception:   # noqa: BLE001
        log.exception('tagged cost')
    job.margin = r2(job.net - job.cost_parts - job.cost_labour - sublet - Decimal(job.cost_tagged or 0) - Decimal(job.cost_other or 0))
    job.sold_hours, job.clocked_hours = r2(sold), r2(clocked)
    job.save(update_fields=['labour', 'parts', 'other', 'net', 'vat', 'total', 'insurer_share', 'customer_share', 'cost_parts', 'cost_labour', 'margin',
                            'sold_hours', 'clocked_hours', 'cost_tagged'])
    return job


def history(vehicle, exclude=None):
    qs = Job.objects.filter(vehicle=vehicle).exclude(status='cancelled')
    if exclude:
        qs = qs.exclude(pk=exclude)
    return qs.order_by('-date', '-id')


# ------------------------------------------------------------------ appointments → job card
@transaction.atomic
def open_job(appt=None, vehicle=None, customer=None, user=None, **kw):
    """check-in: a job card from an appointment (or a walk-in vehicle); the package of the appointment becomes its lines"""
    if appt is not None:
        must(appt.status in ('requested', 'confirmed'), f'Appointment {appt.number} is {appt.get_status_display().lower()}.')
        must(appt.vehicle_id, 'Register the vehicle of the appointment first (plate, make, model), then press Arrived.', 'vehicle')
        vehicle, customer = appt.vehicle, appt.customer
    must(vehicle is not None, 'Choose the vehicle.', 'vehicle')
    customer = customer or vehicle.customer
    open_ = Job.objects.filter(vehicle=vehicle, status__in=OPEN).first()
    must(open_ is None, f'{vehicle.plate} already has an open job card {open_.number if open_ else ""}.')
    c = contract(customer.pk)
    j = Job.objects.create(date=timezone.localdate(), customer=customer, vehicle=vehicle, appointment=appt, job_type=(appt.job_type if appt else kw.get('job_type', 'service')),
                           concern=(appt.concern if appt else kw.get('concern', '')), advisor=user, bay=appt.bay if appt else None,
                           branch=(appt.branch if appt else None), odometer_in=kw.get('odometer_in') or vehicle.odometer, checked_in_at=now(), created_by=user,
                           fleet_monthly=bool(c and c.monthly), is_insurance=bool(appt and appt.source == 'insurance'),
                           insurer=vehicle.insurer if appt and appt.source == 'insurance' else None, policy_no=vehicle.policy_no if appt and appt.source == 'insurance' else '',
                           number=app().next_number('job', 'JC'))
    from .models import Checklist
    cl = Checklist.objects.filter(kind='checkin', is_active=True).first()
    if cl:
        j.checkin_list = [{'group': x.get('group', ''), 'item': x.get('item', ''), 'ok': None, 'note': ''} for x in cl.items or []]
        j.save(update_fields=['checkin_list'])
    if appt is not None:
        if appt.package_id:
            add_package(j, appt.package)
        appt.status, appt.job = 'arrived', j
        appt.save(update_fields=['status', 'job'])
    from . import services2 as S2
    S2.after_open(j)   # v1.105.2 a possible comeback; the recall work of a recall booking
    totals(j)
    return j


def add_package(job, pkg):
    """the lines of a fixed-price package; the package price is split over its lines in proportion"""
    from ZeoMasters.models import Product
    made = []
    for x in pkg.lines or []:
        ln = JobLine(job=job, kind=x.get('kind') or ('part' if x.get('product') else 'labour'), description=x.get('description') or '',
                     qty=Decimal(str(x.get('qty') or x.get('hours') or 1)), price=Decimal(str(x.get('price') or 0)), status='proposed')
        if x.get('service'):
            sv = x['service']
            ln.service = (Service.objects.filter(pk=sv).first() if str(sv).isdigit() else
                          Service.objects.filter(code=sv).first() or Service.objects.filter(name=sv).first())
        if x.get('product'):
            ln.product = Product.objects.filter(pk=x['product']).first()
        price_line(ln)
        made.append(ln)
    if pkg.price and made:
        base = sum((ln.net for ln in made), D0)
        if base:
            f = Decimal(pkg.price) / base
            run_ = D0
            for i, ln in enumerate(made):
                ln.price = (Decimal(ln.price) * f).quantize(Decimal('0.0001'))
                price_line(ln)
                run_ += ln.net
            made[-1].price = (Decimal(made[-1].price) + (Decimal(pkg.price) - run_) / Decimal(made[-1].qty or 1)).quantize(Decimal('0.0001'))
            price_line(made[-1])
    for ln in made:
        ln.description = f'{ln.description} ({pkg.name})' if pkg.name not in ln.description else ln.description
        ln.save()
    totals(job)
    return made


# ------------------------------------------------------------------ suggested work (concern words, fault codes, inspection, history)
def _words(text):
    """the words of a text in order ("a/c" → "ac"; "80,000 km" → "80000 km")"""
    t = (text or '').lower().replace('a/c', 'ac').replace("won't", 'wont').replace("doesn't", 'doesnt')
    t = re.sub(r'(?<=\d)[,.](?=\d{3}(?!\d))', '', t)   # v1.107.15 (QA 13 by hand): "80,000 km service" did not find the 80000 major service
    return [w for w in re.split(r'[^a-z0-9\u0600-\u06ff]+', t) if len(w) > 1]


def _same(w, k):
    """a word of the concern and of a keyword: the same, or the same first five letters ("squeaking" – "squeal", "brakes" – "brake")"""
    return w == k or (len(w) >= 5 and len(k) >= 5 and not k.isdigit() and w[:5] == k[:5])


def _hit(keyword, words):
    """the keyword's words in the text in their order, at most two other words between ("ac not cold" matches "the AC is not cold")"""
    kw = _words(keyword)
    if not kw:
        return False
    for start, w in enumerate(words):
        if not _same(w, kw[0]):
            continue
        pos, ok = start, True
        for k in kw[1:]:
            nxt = next((p for p in range(pos + 1, min(len(words), pos + 4)) if _same(words[p], k)), None)
            if nxt is None:
                ok = False
                break
            pos = nxt
        if ok:
            return True
    return False


def suggestions(job):
    """[(service, why)]: services whose words appear in the concern or findings, the work of the fault codes read, the service due by km / date"""
    out, seen = [], set(job.lines.exclude(service=None).values_list('service_id', flat=True))
    words = _words(f'{job.concern} {job.diagnosis}')
    # v1.83.0: a periodic service is already on the job (a package or a service line) – no second service is suggested
    serviced = job.lines.exclude(status='declined').filter(Q(service__category__iexact='service') | Q(description__icontains='service package')).exists()
    for sv in Service.objects.filter(is_active=True).exclude(keywords=''):
        if serviced and (sv.category or '').lower() == 'service':
            continue
        hit = [k.strip() for k in sv.keywords.split(',') if k.strip() and _hit(k, words)]
        if hit and sv.pk not in seen:
            out.append((sv, f'the concern says "{hit[0]}"'))
            seen.add(sv.pk)
    for fc in job.fault_codes.all():
        for sv in fc.services.all():
            if sv.pk not in seen:
                out.append((sv, f'fault code {fc.code} ({fc.name})'))
                seen.add(sv.pk)
    v = job.vehicle
    km = job.odometer_in or v.odometer
    if v.next_service_km and km and km >= v.next_service_km - 500 or v.next_service_date and v.next_service_date <= job.date + timedelta(days=15):
        sv = Service.objects.filter(is_active=True, category__iexact='service').order_by('hours').first()
        if sv and sv.pk not in seen and not serviced:
            out.append((sv, f'periodic service due ({v.next_service_km or "–"} km / {v.next_service_date or "–"})'))
    return out


@transaction.atomic
def add_suggestions(job, ids=None):
    """the suggested work (all, or the chosen services) as proposed lines with their usual parts"""
    from ZeoMasters.models import Product
    made = 0
    for sv, why in suggestions(job):
        if ids and sv.pk not in ids:
            continue
        ln = price_line(JobLine(job=job, kind='labour', service=sv, status='proposed', suggested=True, description=f'{sv.name}'))
        ln.save()
        made += 1
        for x in sv.parts or []:
            p = Product.objects.filter(pk=x.get('product')).first()
            if p:
                pl = price_line(JobLine(job=job, kind='part', product=p, qty=Decimal(str(x.get('qty') or 1)), status='proposed', suggested=True))
                pl.save()
    totals(job)
    return made


# ------------------------------------------------------------------ inspection
@transaction.atomic
def start_inspection(job, user=None):
    from .models import Checklist
    must(job.status in ('checkin', 'inspection', 'estimate'), 'The inspection is done at check-in, before the estimate.')
    cl = Checklist.objects.filter(kind='inspection', is_active=True).first()
    ins = Inspection.objects.create(job=job, checklist=cl, date=timezone.localdate(),
                                    results=[{'group': x.get('group', ''), 'item': x.get('item', ''), 'status': 'na', 'note': ''} for x in (cl.items if cl else [])],
                                    tyres=[{'position': p, 'tread': None, 'pressure': None, 'note': ''} for p in ('Front left', 'Front right', 'Rear left', 'Rear right', 'Spare')])
    job.status = 'inspection'
    job.save(update_fields=['status'])
    return ins


@transaction.atomic
def finish_inspection(ins):
    """red and amber items become proposed lines of the estimate (red approved first by the advisor, amber as recommendations)"""
    must(not ins.done, 'This inspection is done already.')
    job = ins.job
    n = 0
    for r in ins.results or []:
        if r.get('status') in ('red', 'amber'):
            sv = Service.objects.filter(is_active=True, name__iexact=r.get('item', '')).first()
            ln = JobLine(job=job, kind='labour', service=sv, description=f'{r.get("item")}: {r.get("note") or ("needs work now" if r["status"] == "red" else "needs attention soon")}'[:255],
                         status='proposed', from_inspection=True)
            price_line(ln)
            ln.save()
            n += 1
    for t in ins.tyres or []:
        try:
            if t.get('tread') not in (None, '') and Decimal(str(t['tread'])) < Decimal('3'):
                JobLine(job=job, kind='labour', description=f'Tyre {t.get("position")}: tread {t["tread"]} mm – replace', status='proposed', from_inspection=True,
                        tax_code='SR').save()
                n += 1
        except Exception:   # noqa: BLE001
            pass
    ins.done = True
    ins.summary = ins.summary or f'{sum(1 for r in ins.results or [] if r.get("status") == "red")} red, {sum(1 for r in ins.results or [] if r.get("status") == "amber")} amber, ' \
                                 f'{sum(1 for r in ins.results or [] if r.get("status") == "green")} green'
    ins.save(update_fields=['done', 'summary'])
    job.status = 'estimate'
    job.save(update_fields=['status'])
    totals(job)
    return n


# ------------------------------------------------------------------ estimate and approval
def needs_approval(job):
    st = settings()
    c = contract(job.customer_id)
    if c and c.approval_limit and job.total <= c.approval_limit:
        return False
    return st.approval_needed and job.total > (st.approval_above or 0)


@transaction.atomic
def send_estimate(job, user=None):
    must(job.status in ('checkin', 'inspection', 'estimate', 'approval', 'approved'), 'The estimate is sent before the work starts.')
    must(billable(job).exists(), 'Add the work and parts first.')
    totals(job)
    from . import services2 as S2
    S2.keep_version(job)   # v1.105.2 the estimate as sent (version 0; the insurer's supplements follow)
    if needs_approval(job):
        job.status = 'approval'
        job.save(update_fields=['status'])
        message(job, 'estimate', user)
        return False
    approve(job, user, name='(no approval needed)', via='counter')
    return True


@transaction.atomic
def approve(job, user=None, name='', via='counter', declined=()):
    """the customer's decision: every proposed line approved except the declined ones"""
    must(job.status in ('checkin', 'inspection', 'estimate', 'approval'), 'Only an estimate waiting for approval is approved.')
    declined = {int(x) for x in declined or []}
    for ln in job.lines.filter(status='proposed'):
        ln.status = 'declined' if ln.pk in declined else 'approved'
        ln.save(update_fields=['status'])
    must(job.lines.filter(status='approved').exists(), 'Nothing approved – decline the job or change the estimate.')
    job.status, job.approved_at, job.approved_by_name, job.approved_via = 'approved', now(), (name or str(job.customer))[:80], via or 'counter'
    from .models import EstimateVersion as _EV   # v1.105.2 the estimate version 0 is approved with the job
    _EV.objects.filter(job=job, no=0, status='sent').update(status='approved', approved=job.total)
    if job.is_insurance and job.claim_status in ('', 'submitted', 'survey'):
        job.claim_status = 'approved'
    job.save(update_fields=['status', 'approved_at', 'approved_by_name', 'approved_via', 'claim_status'])
    totals(job)
    message(job, 'approved', user)
    return job


# ------------------------------------------------------------------ the technician's clock
@transaction.atomic
def clock_on(job, tech, line=None):
    must(job.status in ('approved', 'in_progress', 'parts', 'hold', 'qc'), 'Work starts after the estimate is approved.')
    must(tech is not None, 'Choose the technician.', 'technician')
    must(not TimeLog.objects.filter(technician=tech, status='running').exists(), f'{tech} is clocked on another job – stop or pause it first.')
    t = TimeLog.objects.create(job=job, technician=tech, line=line, start=now())
    job.technicians.add(tech)
    if job.status in ('approved', 'parts', 'hold'):
        job.status, job.hold_reason = 'in_progress', ''
        job.save(update_fields=['status', 'hold_reason'])
    return t


@transaction.atomic
def clock_off(job, tech=None, reason='', done=True):
    qs = TimeLog.objects.filter(job=job, status='running')
    if tech is not None:
        qs = qs.filter(technician=tech)
    n = 0
    for t in qs:
        t.end = now()
        t.hours = r2(Decimal(str((t.end - t.start).total_seconds() / 3600)))
        t.status = 'done' if done else 'paused'
        t.pause_reason = reason[:80]
        t.save()
        n += 1
        from .services2 import post_labour
        post_labour(t)   # v1.105.2 Dr work in progress / Cr labour applied
    totals(job)
    return n


# ------------------------------------------------------------------ parts: Inventory and Purchase
def part_rows(job):
    """the line table of Issue parts: needed (approved), issued, to issue, in stock"""
    st = settings()
    out = []
    for ln in job.lines.filter(kind='part', status__in=('approved', 'done')).select_related('product'):
        stock = None
        if active('inventory', 'ZeoInventory') and ln.product_id and ln.product.track_stock:
            stock = (call('ZeoInventory', 'on_hand', product_id=ln.product_id, warehouse_id=parts_store(job, st)) or {}).get('on_hand')
        left = max(D0, Decimal(ln.qty) - Decimal(ln.issued))
        out.append({'line': ln.pk, 'item': ln.description, 'ordered': ln.qty, 'done': ln.issued, 'left': left, 'qty': min(left, Decimal(str(stock))) if stock is not None else left,
                    'stock': stock})
    return out


@transaction.atomic
def issue_parts(job, qtys=None, user=None, back=False):
    """parts to the job (or back to the store): an Inventory consumption (or return) for the chosen quantities; the cost goes on the job"""
    st = settings()
    must(job.status in ('approved', 'in_progress', 'parts', 'hold', 'qc'), 'Parts are issued to an approved job.')
    picked = []
    for ln in job.lines.filter(kind='part', status__in=('approved', 'done')).select_related('product'):
        left = Decimal(ln.issued) if back else Decimal(ln.qty) - Decimal(ln.issued)
        q = Decimal(str((qtys or {}).get(str(ln.pk)) or 0)) if qtys else left
        if q <= 0:
            continue
        if ln.core_charge and not back and not ln.core_status:   # v1.105.2 the old part goes back to the supplier for the core charge
            ln.core_status = 'due'
            ln.save(update_fields=['core_status'])
        must(q <= left, f'{ln.description}: only {qn(left)} can be {"returned" if back else "issued"} – {qn(q)} is more.')
        picked.append((ln, q))
    must(picked, 'Enter the quantity on at least one part.' if qtys else ('Nothing issued to return.' if back else 'Every approved part is issued already.'))
    stock = [(ln, q) for ln, q in picked if ln.product_id and ln.product.track_stock]
    doc = None
    if stock and active('inventory', 'ZeoInventory'):
        wh = parts_store(job, st)   # v1.106.9 (flow test): the branch's warehouse when Garage has no parts store
        must(wh, 'Choose the parts store in Garage › Setup.', 'warehouse')
        from .services2 import wip_reason
        doc = call('ZeoInventory', 'post_doc', kind='return_in' if back else 'consumption', warehouse_id=wh,
                   lines=[dict({'product_id': ln.product_id, 'qty': q}, **({'unit_cost': ln.unit_cost} if back else {})) for ln, q in stock],
                   partner_id=job.customer_id, reference=f'{job.number} {job.vehicle.plate}'[:60], origin_app='garage', origin_ref=job.number, user=user,
                   reason_code=wip_reason())   # v1.105.2 the parts go to work in progress (Dr WIP / Cr Inventory) until the job is invoiced
        if doc:
            job.wip_parts = r2(Decimal(job.wip_parts or 0) + (-1 if back else 1) * Decimal(str(doc.get('value') or 0)))
            job.save(update_fields=['wip_parts'])
        vals = (doc or {}).get('lines') or []
        for k, (ln, q) in enumerate(stock):
            if not back and k < len(vals) and q:
                ln.unit_cost = (Decimal(str(vals[k])) / q).quantize(Decimal('0.0001'))
    for ln, q in picked:
        ln.issued = Decimal(ln.issued) + (-q if back else q)
        ln.save(update_fields=['issued', 'unit_cost'])
    totals(job)
    return doc


@transaction.atomic
def request_parts(job, user=None):
    """parts not in the store → a Purchase request (approved by Purchase, then ordered); the job waits for parts"""
    must(job.status in ('approved', 'in_progress', 'parts', 'hold'), 'Parts are requested for an approved job.')
    must(active('purchase', 'ZeoPurchase'), 'Switch on the Purchase app to request parts – or buy them and receive them in Inventory.')
    lines = []
    for r in part_rows(job):
        short = Decimal(r['left']) - Decimal(str(r['stock'] or 0)) if r['stock'] is not None else Decimal(r['left'])
        if short > 0:
            ln = JobLine.objects.get(pk=r['line'])
            if ln.product_id:
                lines.append({'product': ln.product_id, 'qty': qn(short), 'note': f'{job.number} {job.vehicle.plate} – {ln.description}'[:120]})
    must(lines, 'Every approved part is in the store – issue them.')
    from ZeoPurchase.app import app as pa
    from ZeoPurchase.models import Request
    rq = Request.objects.create(date=timezone.localdate(), needed_by=(job.promised.date() if job.promised else None), requested_by=user,
                                department=f'Garage job {job.number}', warehouse_id=settings().warehouse_id, lines=lines, source='garage', status='draft',
                                note=f'Parts for {job.vehicle} – {job.customer}', number=pa.next_number('request', 'PR'))
    job.parts_request = rq.number
    job.status = 'parts'
    job.save(update_fields=['parts_request', 'status'])
    message(job, 'parts', user)
    return rq


# ------------------------------------------------------------------ quality check, ready, invoice, delivery
@transaction.atomic
def to_qc(job):
    must(job.status in ('in_progress', 'parts', 'hold', 'approved'), 'Only work in progress goes to the quality check.')
    clock_off(job)
    job.status = 'qc'
    job.save(update_fields=['status'])
    return job


@transaction.atomic
def ready(job, user=None):
    must(job.status in ('qc', 'in_progress'), 'The vehicle is ready after the quality check.')
    clock_off(job)
    for ln in job.lines.filter(status='approved'):
        ln.status = 'done'
        ln.save(update_fields=['status'])
    short = [ln.description for ln in job.lines.filter(kind='part', status='done') if ln.product_id and ln.product.track_stock and Decimal(ln.issued) < Decimal(ln.qty)
             and active('inventory', 'ZeoInventory')]
    must(not short, 'Issue the parts first: ' + ', '.join(short[:5]) + '.')
    job.status, job.ready_at = 'ready', now()
    job.save(update_fields=['status', 'ready_at'])
    totals(job)
    message(job, 'ready', user)
    if settings().invoice_at == 'ready' and not job.fleet_monthly:
        invoice(job, user)
    return job


def _doc_lines(lines):
    return [{'product_id': ln.product_id, 'description': ln.description, 'qty': ln.qty, 'price': ln.price, 'discount': ln.discount, 'tax_code': ln.tax_code}
            for ln in lines]


# ------------------------------------------------------------------ v1.93.0 invoices where Sales says (#192) and the customer's credit (#197)
def _sales_on():
    return active('sales', 'ZeoSales')


def can_invoice():
    """ZEO Accounting, or ZEO Sales with "Invoices are made in" ZEO Sales & Purchase / the connected accounting"""
    if active('accounting', 'ZeoLedger'):
        return True
    if _sales_on():
        from ZeoSales.services import made_in
        return made_in() != 'ledger'
    return False


def must_invoicing():
    must(can_invoice(), 'Switch on the Accounting app, or Sales with "Invoices are made in" ZEO Sales & Purchase, to invoice from the garage.')


def make_doc(**kw):
    """the invoice in ZEO Accounting, or a ZEO tax invoice (Sales) whose journal goes to the connected accounting / the export"""
    if _sales_on():
        from ZeoSales import services as SS
        try:
            return SS.make_doc(**kw)
        except SS.SalesError as e:
            raise GarageError(e.message, getattr(e, 'field', None))
    return {**call('ZeoLedger', 'make_doc', **kw), 'made_in': 'ledger'}


def credit_check(job, amount, user=None, manager=False):
    """Sales › credit control on the customer before the invoice: the open balance + this invoice against the credit limit, the credit days,
    a hold or a block. Off → nothing; warn → a message; block → refused unless the workshop manager releases it. Returns the message."""
    if not _sales_on() or not job.customer_id or not amount:
        return ''
    from ZeoSales import credit as CR, services as SS
    st = SS.settings()
    if st.credit_control == 'off':
        return ''
    p = job.customer
    cp, fam = CR._family(p)
    probs, hard = [], []
    if getattr(p, 'status', 'active') == 'blocked':
        hard.append(f'{p} is blocked: {p.blocked_reason or "see the partner"}.')
    for x in dict.fromkeys((p, cp)):
        if getattr(x, 'credit_hold', False):
            hard.append(f'{x} is on credit hold: {x.credit_hold_reason or "see the partner"}.')
    if getattr(st, 'invoices_in', 'ledger') == 'ledger':
        lim = CR.limit_of(cp)
        open_, overdue, oldest = CR._balance(fam, st)
        exposure = open_ + Decimal(amount)
        if lim is not None and exposure > lim:
            probs.append(f'Over the credit limit: {exposure:,.2f} owed with this invoice against {lim:,.2f} (over by {exposure - lim:,.2f}).')
        g = CR.grace_of(cp, st)
        if oldest > g:
            probs.append(f'Beyond the credit days: an invoice is {oldest} days overdue (grace {g} days; {overdue:,.2f} overdue).')
    if hard:
        raise GarageError('Credit control: ' + ' '.join(hard))
    if not probs:
        return ''
    if st.credit_control == 'block' and not manager:
        raise GarageError('Credit control: ' + ' '.join(probs) + ' The workshop manager can invoice it anyway.')
    return 'Credit control: ' + ' '.join(probs)


@transaction.atomic
def _today():
    """v1.101.0 the company's day (zeo.tz), not the server's UTC day"""
    try:
        from zeo.tz import today as _t
        return _t()
    except Exception:   # noqa: BLE001
        return timezone.localdate()


def invoice(job, user=None, manager=False, on=None):
    """the tax invoice(s) in Accounting: the customer's (with the insurance excess) and, for an insurance job, the insurer's"""
    must(job.status in ('ready', 'delivered'), 'The job is invoiced when the vehicle is ready.')
    must(not job.invoice_numbers, f'Invoiced already: {job.invoice_numbers}.')
    must_invoicing()
    done = job.lines.filter(status='done')
    must(done.exists(), 'Nothing done to invoice.')
    nums, total = [], D0
    cust = [ln for ln in done if ln.payer == 'customer']   # v1.105.2 warranty / goodwill lines are not invoiced to the customer (before: they were)
    ins = [ln for ln in done if ln.payer == 'insurer'] if job.is_insurance else []
    if not job.is_insurance:
        cust = [ln for ln in done if ln.payer != 'warranty']
    ref = f'{job.number} {job.vehicle.plate}'[:60]
    excess = Decimal(job.excess or 0) if job.is_insurance and ins else D0
    owed = Decimal(job.customer_share or 0)   # v1.105.2 the customer's part (less insurance and warranty work)
    job._credit_note = credit_check(job, owed, user, manager)   # the customer's part only – the insurer's invoice is not the customer's credit
    if ins:
        must(job.insurer_id, 'Choose the insurance company of the claim.', 'insurer')
        lines = _doc_lines(ins)
        if excess:
            lines.append({'description': f'Less customer excess – claim {job.claim_no}', 'qty': -1, 'price': excess, 'tax_code': 'SR'})
        if Decimal(job.depreciation or 0):   # v1.105.2 the depreciation / betterment the insurer does not pay
            lines.append({'description': f'Less depreciation / betterment – claim {job.claim_no}', 'qty': -1, 'price': job.depreciation, 'tax_code': 'SR'})
        res = make_doc(kind='invoice', partner_id=job.insurer_id, date=on or _today(), reference=(job.claim_no or ref)[:60], branch_id=job.branch_id,
                   source='garage', source_ref=job.number, user=user, lines=lines)
        nums.append(res['number'])
        total += Decimal(str(res['total']))
        job.claim_status = 'invoiced'
    lines = _doc_lines(cust)
    if excess:
        lines.append({'description': f'Insurance excess – claim {job.claim_no}', 'qty': 1, 'price': excess, 'tax_code': 'SR'})
    if ins and Decimal(job.depreciation or 0):   # v1.105.2
        lines.append({'description': f'Depreciation / betterment not paid by the insurer – claim {job.claim_no}', 'qty': 1, 'price': job.depreciation, 'tax_code': 'SR'})
    if lines:
        res = make_doc(kind='invoice', partner_id=job.customer_id, date=on or _today(), reference=ref, branch_id=job.branch_id,
                   source='garage', source_ref=job.number, user=user, lines=lines)
        nums.append(res['number'])
        total += Decimal(str(res['total']))
    job.invoice_numbers = ', '.join(nums)[:120]
    job.invoiced = r2(total)
    job.save(update_fields=['invoice_numbers', 'invoiced', 'claim_status'])
    from . import services2 as S2
    S2.to_cost_of_sales(job, user)   # v1.105.2 work in progress → cost of sales with the revenue
    S2.apply_advances(job, user)     # v1.105.2 the advances set against the customer's invoice
    return nums


def balance(job):
    """what the customer still owes on the job's invoices (Accounting, or a ZEO tax invoice less what was recorded as paid)"""
    if not job.invoice_numbers:
        return None
    nums = [x.strip() for x in job.invoice_numbers.split(',') if x.strip()]
    owed, found = D0, False
    if active('accounting', 'ZeoLedger'):
        from ZeoLedger.models import Document
        for d in Document.objects.filter(number__in=nums, partner_id=job.customer_id):
            owed += Decimal(d.balance); found = True
    if _sales_on():
        from ZeoSales.models import TaxInvoice
        for t in TaxInvoice.objects.filter(number__in=nums, partner_id=job.customer_id, kind='invoice'):
            owed += Decimal(t.total) - Decimal(t.paid); found = True
    if found:   # v1.105.2 an advance not set against the invoice yet (reported online, or taken after the invoice) still counts
        from .models import Advance
        owed -= sum((Decimal(a.amount) - Decimal(a.applied) for a in Advance.objects.filter(job=job, status='received')), D0)
    return owed if found else None


@transaction.atomic
def deliver(job, user=None, odometer=None, handed_to='', manager=False):
    st = settings()
    must(job.status == 'ready', 'Only a vehicle ready for pickup is delivered.')
    km = int(odometer or job.odometer_in or job.vehicle.odometer or 0)
    must(km >= (job.odometer_in or 0), f'The odometer out ({km:,}) is less than at check-in ({job.odometer_in:,}).', 'odometer')
    if not job.fleet_monthly and can_invoice():
        made = not job.invoice_numbers
        if made:
            invoice(job, user, manager)
        bal = balance(job)
        if bal and bal > 0:
            if not (manager and st.release_with_balance):   # the invoice is kept (not rolled back): take the payment, then deliver
                # v1.107.10 (QA 13) "Invoice … made." was said again on every try although the invoice was made before: not delivered yet
                return job, ((f'Invoice {job.invoice_numbers} made. ' if made else f'Not delivered yet: invoice {job.invoice_numbers} is not fully paid. ')
                             + f'The customer still owes {bal:,.2f} – take the payment in Accounting, then deliver'
                             + (' (or the workshop manager releases it).' if st.release_with_balance else '.'))
            job.released_with_balance = True
    v = job.vehicle
    job.status, job.delivered_at, job.odometer_out, job.handed_to = 'delivered', now(), km, (handed_to or str(job.customer))[:80]
    job.next_service_km = km + (st.service_km or 10000)
    job.next_service_date = timezone.localdate() + timedelta(days=30 * (st.service_months or 6))
    job.save(update_fields=['status', 'delivered_at', 'odometer_out', 'handed_to', 'next_service_km', 'next_service_date', 'released_with_balance'])
    v.odometer, v.last_service, v.next_service_km, v.next_service_date = km, timezone.localdate(), job.next_service_km, job.next_service_date
    v.save(update_fields=['odometer', 'last_service', 'next_service_km', 'next_service_date'])
    Reminder.objects.filter(vehicle=v, kind='service', status__in=('due', 'sent', 'booked')).update(status='done')   # v1.105.2 only the service reminder
    Reminder.objects.create(vehicle=v, due_date=job.next_service_date, due_km=job.next_service_km, reason='Next periodic service')
    message(job, 'delivered', user)
    if st.feedback:
        message(job, 'feedback', user)
    return job, ''


@transaction.atomic
def fleet_invoice(customer, upto, user=None):
    """#fleet: one invoice for every delivered, not invoiced job of a fleet customer up to the date – each line shows the job and the plate"""
    must_invoicing()
    jobs = list(Job.objects.filter(customer=customer, fleet_monthly=True, status__in=('ready', 'delivered'), invoice_numbers='', date__lte=upto).order_by('date', 'id'))
    must(jobs, f'{customer} has no delivered job to invoice up to {upto:%d/%m/%Y}.')
    lines = []
    for j in jobs:
        for ln in j.lines.filter(status='done').exclude(payer='warranty'):   # v1.105.2 warranty / goodwill work is not invoiced to the fleet
            lines.append({'product_id': ln.product_id, 'description': f'{j.number} {j.vehicle.plate} – {ln.description}'[:255], 'qty': ln.qty, 'price': ln.price,
                          'discount': ln.discount, 'tax_code': ln.tax_code})
    res = make_doc(kind='invoice', partner_id=customer.pk, date=timezone.localdate(), reference=f'Fleet {upto:%m/%Y}', source='garage',
               source_ref=f'fleet {upto:%Y-%m}', user=user, lines=lines)
    from . import services2 as S2
    for j in jobs:
        j.invoice_numbers, j.invoiced = res['number'], j.customer_share   # v1.105.2 the fleet's part
        j.save(update_fields=['invoice_numbers', 'invoiced'])
        S2.to_cost_of_sales(j, user)   # v1.105.2
        S2.apply_advances(j, user)
    return res, jobs


# ------------------------------------------------------------------ messages (WhatsApp link, SMS)
def phone_of(partner):
    for f in ('mobile', 'phone', 'whatsapp'):
        v = getattr(partner, f, '') or ''
        if v:
            return v
    return ''


def render(text, job=None, vehicle=None):
    v = vehicle or (job.vehicle if job else None)
    st = settings()
    vals = {'customer': str(job.customer if job else v.customer if v else ''), 'vehicle': f'{v.brand or ""} {v.model.name if v and v.model_id else ""}'.strip() if v else '',
            'plate': f'{v.plate_code} {v.plate}'.strip() if v else '', 'job': job.number if job else '', 'total': f'{job.total:,.2f}' if job else '',
            'workshop': app().title, 'date': (v.next_service_date.strftime('%d/%m/%Y') if v and v.next_service_date else ''), 'link': st.review_link or ''}
    try:   # v1.105.2 the customer's links: the estimate to approve, the online payment, the portal
        from . import services2 as S2
        vals.update(S2.link_values(job, v))
    except Exception:   # noqa: BLE001
        log.exception('garage links')
    for k, x in vals.items():
        text = text.replace('{' + k + '}', x)
    return text


DEFAULT_TEXT = {
    'checkin': 'Dear {customer}, your {vehicle} ({plate}) is checked in – job card {job}. We will send the estimate shortly.',
    'estimate': 'Dear {customer}, the estimate for {plate} is {total}. See the work and approve it here: {approve} – or reply YES.',
    'approved': 'Thank you {customer} – work on {plate} has started (job {job}).',
    'parts': 'Dear {customer}, we are waiting for parts for {plate}; we will update you on the delivery time.',
    'ready': 'Good news {customer}: your {vehicle} ({plate}) is ready for pickup. Amount {total}.{pay_text}',
    'delivered': 'Thank you for visiting us, {customer}. Your next service for {plate} is due on {date}.',
    'feedback': 'How did we do on {plate}? Rate us 1–5 – {link}',
    'reminder': 'Dear {customer}, the service of {plate} is due on {date}. Reply to book a slot.',
    'appointment': 'Dear {customer}, your appointment for {plate} is confirmed.',
    'expiry': 'Dear {customer}, {expiry} for {plate}. Book a visit with us: {booking}',   # v1.105.2
    'recall': 'Dear {customer}, {plate} is covered by a free campaign of the manufacturer: {recall}. Reply to book a slot.',
    'payment': 'Dear {customer}, the balance of job {job} is {balance}. Pay online: {pay}',
    'portal': 'Dear {customer}, see your vehicles, jobs and invoices with us here: {portal}',
    'booking': 'Thank you {customer} – we received your booking for {plate}. We will confirm it shortly.',
}


def message(job, event, user=None, vehicle=None, channel=None):
    try:
        t = Template.objects.filter(event=event, is_active=True).first()
        text = render(t.text if t else DEFAULT_TEXT.get(event, ''), job, vehicle)
        if not text:
            return None
        partner = job.customer if job else vehicle.customer
        to = re.sub(r'[^0-9]', '', phone_of(partner))
        link = f'https://wa.me/{to}?text={quote(text)}' if to else ''
        return Message.objects.create(job=job, vehicle=vehicle or (job.vehicle if job else None), event=event, channel=channel or (t.channel if t else 'whatsapp'),
                                      to=to, text=text, link=link[:600], by=user)
    except Exception:   # noqa: BLE001 – a message never stops the work
        log.exception('garage message')
        return None


# ------------------------------------------------------------------ reminders (daily)
def make_reminders():
    st = settings()
    t = timezone.localdate()
    n = 0
    for v in Vehicle.objects.filter(is_active=True, next_service_date__isnull=False, next_service_date__lte=t + timedelta(days=st.remind_days or 7)):
        r = Reminder.objects.filter(vehicle=v, kind='service', status__in=('due', 'sent', 'booked')).first()   # v1.105.2 one service reminder (expiry and recall have their own)
        if r is None:
            r = Reminder.objects.create(vehicle=v, due_date=v.next_service_date, due_km=v.next_service_km)
        if r.status == 'due':
            message(None, 'reminder', vehicle=v)
            r.status, r.sent_at = 'sent', now()
            r.save(update_fields=['status', 'sent_at'])
            n += 1
    return n


def book_reminder(r, date, user=None):
    a = Appointment.objects.create(date=date, customer=r.vehicle.customer, vehicle=r.vehicle, job_type='service', source='reminder', status='confirmed', advisor=user,
                                   concern=r.reason, number=app().next_number('appointment', 'AP'))
    r.status, r.appointment = 'booked', a
    r.save(update_fields=['status', 'appointment'])
    return a


def daily():
    out = {'reminders': 0, 'no_show': 0}
    try:
        out['reminders'] = make_reminders()
    except Exception:   # noqa: BLE001
        log.exception('reminders')
    out['no_show'] = Appointment.objects.filter(status__in=('requested', 'confirmed'), date__lt=timezone.localdate() - timedelta(days=1)).update(status='no_show')
    return out


_daily_v1051 = daily   # v1.105.2 the daily job also sends the expiry alerts (services2.daily)


# ------------------------------------------------------------------ technicians (efficiency, incentives)
def productivity(date_from, date_to):
    """per technician: jobs, sold hours (flat rate of the labour lines done), clocked hours, efficiency, labour sold, incentive"""
    rows = {}
    for t in Technician.objects.select_related('employee'):
        rows[t.pk] = {'tech': t, 'jobs': set(), 'sold': D0, 'clocked': D0, 'labour': D0}
    for tl in TimeLog.objects.filter(status='done', start__date__gte=date_from, start__date__lte=date_to):
        if tl.technician_id in rows:
            rows[tl.technician_id]['clocked'] += tl.hours
            rows[tl.technician_id]['jobs'].add(tl.job_id)
    for ln in JobLine.objects.filter(kind='labour', status='done', job__ready_at__date__gte=date_from, job__ready_at__date__lte=date_to).select_related('job'):
        techs = [ln.technician_id] if ln.technician_id else list(ln.job.technicians.values_list('pk', flat=True))
        if not techs:
            continue
        share = Decimal(1) / len(techs)
        for t in techs:
            if t in rows:
                rows[t]['sold'] += Decimal(ln.qty) * share
                rows[t]['labour'] += ln.net * share
                rows[t]['jobs'].add(ln.job_id)
    out = []
    for r in rows.values():
        t = r['tech']
        eff = (r['sold'] / r['clocked'] * 100) if r['clocked'] else None
        out.append({'technician': str(t), 'jobs': len(r['jobs']), 'sold': r2(r['sold']), 'clocked': r2(r['clocked']), 'efficiency': round(float(eff), 1) if eff is not None else None,
                    'labour': r2(r['labour']), 'incentive': r2(r['labour'] * Decimal(t.incentive or 0) / 100) if eff is None or eff >= t.target_efficiency else D0,
                    'target': float(t.target_efficiency)})
    return out


def parts_store(job, st=None):
    """v1.106.9 (flow test): Garage's parts store, else the one active warehouse of the job's branch (or of the company) – a job could
    not issue its parts ("Choose the parts store in Garage › Setup") although its branch had one warehouse"""
    st = st or settings()
    if st.warehouse_id:
        return st.warehouse_id
    from django.apps import apps as _apps
    try:
        act = _apps.get_model('ZeoInventory', 'Warehouse').objects.filter(is_active=True)
    except LookupError:
        return None
    br = getattr(job, 'branch_id', None)
    mine = list(act.filter(branch_id=br).values_list('pk', flat=True)[:2]) if br else []
    every = list(act.values_list('pk', flat=True)[:2])
    return mine[0] if len(mine) == 1 else (every[0] if len(every) == 1 else None)
