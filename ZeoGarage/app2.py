"""v1.105.2 the garage gaps – screens and actions: work in progress and cost of sales, sublet orders and bills, advances and online
payments, insurance supplements, warranty claims, the customer's links (approval, portal, payment, booking, signatures), the technician
screen PIN, comebacks, courtesy cars, tyre storage, recall campaigns and cores. Imported at the end of app.py."""
from decimal import Decimal

from zeo.appkit.engine import Act, AppError, Reg

from . import services as S
from . import services2 as S2
from .app import ADV, ALL, MGR, PARTS, TECH, VIEW, app, money, run, tbl
from .models import (OPEN, Advance, EstimateVersion, Job, JobLine, LoanCar, LoanOut, Recall, Technician, TyreStorage, WarrantyClaim)

R = app.reg

try:
    from ZeoMasters.models import Partner as _Pa
    app.option('partners', lambda: _Pa.objects.filter(status='active'), lambda x: x.name, ('name', 'number'), _Pa)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoLedger.models import Journal as _J
    app.option('cash-bank', lambda: _J.objects.filter(kind__in=('cash', 'bank'), is_active=True), lambda x: str(x), ('name', 'code'), _J)
except Exception:   # noqa: BLE001
    pass
app.option('loan-cars', lambda: LoanCar.objects.filter(is_active=True, status='free'), lambda x: str(x), ('plate', 'name'), LoanCar)
app.option('version-lines', lambda: JobLine.objects.filter(status='proposed', supplement__gt=0), lambda x: f'{x.description} ({x.net:,.2f})', ('description',))   # v1.106.9 not the default list of job lines (that is the labour lines)

app.settings_fields = tuple(app.settings_fields) + (
    'use_wip', 'wip_account', 'cogs_parts_account', 'cogs_labour_account', 'cogs_sublet_account', 'labour_applied_account', 'rework_account', 'warranty_income_account',
    'payment_link', 'booking_on', 'booking_days', 'portal_on', 'public_url', 'comeback_days', 'comeback_km', 'expiry_days', 'loan_fee')


def w(*statuses, roles=ADV):
    return lambda o, r: o.status in statuses and app.any(r, *roles)


# ------------------------------------------------------------------ job card
def a_advance(o, request, f):
    a = run(lambda: S2.take_advance(o, f.n('amount'), f.i('journal') or None, f.s('method') or 'card', f.s('reference'), request.user, f.dt('date')))
    return {'message': f'Advance {a.number} of {a.amount:,.2f} received' + (f' – receipt {a.receipt}' if a.receipt else '') + '.'}


def a_supplement(o, request, f):
    v = run(lambda: S2.supplement(o, f.s('note')))
    return {'message': f'Supplement {v.no} of {v.total:,.2f} sent to {o.insurer} – record the insurer\'s answer on it.', 'open': f'r/version/{v.pk}'}


def a_claim(o, request, f):
    c = run(lambda: S2.make_claim(o, f.i('claim_from'), request.user))
    return {'message': f'Warranty claim {c.number} of {c.claimed:,.2f} made – submit it to {c.claim_from}.', 'open': f'r/warranty/{c.pk}'}


def a_loan(o, request, f):
    lo = run(lambda: S2.loan_out(o, LoanCar.objects.filter(pk=f.i('car')).first(), f.s('licence'), f.dt('due_back'), f.i('km') or None, f.s('fuel') or 'f', request.user))
    return {'message': f'Courtesy car {lo.car} out to {lo.customer} ({lo.number}).', 'open': f'r/loan/{lo.pk}'}


def a_comeback(o, request, f):
    yes = (f.s('answer') or 'yes') == 'yes'
    if f.i('comeback_of'):
        o.comeback_of_id = f.i('comeback_of')
    run(lambda: S2.mark_comeback(o, yes, f.s('reason')))
    return {'message': f'Comeback of {o.comeback_of} – the repeat work is goodwill (payer warranty).' if yes else 'Not a comeback.'}


def a_links(o, request, f):
    s = S2.st()
    if not s.portal_on:
        raise AppError('Switch on "customer portal and approval links" in Garage › Settings.')
    job = S2.job_link(o, request)
    portal = S2.portal_link(o.customer_id, request)
    return {'message': f'Estimate / job page: {job}  ·  Customer portal: {portal}  ·  Check-in signature: {S2.sign_link(o, "in", request)}  ·  '
                       f'Delivery signature: {S2.sign_link(o, "out", request)}', 'link': job}


def a_paylink(o, request, f):
    S2.base_url(request)
    p = S2.pay_link(o)
    if not p:
        raise AppError('Enter the online payment link in Garage › Settings (or nothing is owed).')
    S.message(o, 'payment', request.user)
    return {'message': f'Payment link prepared on WhatsApp: {p}', 'link': p}


def a_cancel2(o, request, f):
    if o.lines.filter(issued__gt=0).exists():
        raise AppError('Return the issued parts to the store first.')
    S.clock_off(o)
    o.status, o.hold_reason = 'cancelled', f.s('reason')[:200]
    o.save(update_fields=['status', 'hold_reason'])
    n = run(lambda: S2.write_off_wip(o, request.user))
    return {'message': 'Job cancelled.' + (f' Work in progress written off ({n}).' if n else '')}


def a_deliver2(o, request, f):
    if f.s('old_parts'):
        o.old_parts = f.s('old_parts')
        o.save(update_fields=['old_parts'])
    from .app import a_deliver
    return a_deliver(o, request, f)


rj = app.regs['job']
rj.form = tuple(rj.form) + ('depreciation', 'comeback_of', 'old_parts')
rj.info = tuple(rj.info) + ('wip_parts', 'wip_labour', 'wip_sublet', 'cost_tagged', 'cost_entry', 'advance', 'is_comeback', 'comeback_reason', 'estimate_sent_at',
                            'signed_in_by', 'signed_out_by')
rj.children = tuple(rj.children) + (('Estimate versions', 'version', 'job'), ('Advances and payments', 'advance', 'job'), ('Warranty claims', 'warranty', 'job'),
                                    ('Courtesy cars', 'loan', 'job'))
_acts = []
for a in rj.actions:
    if a.name == 'cancel':
        a = Act('cancel', 'Cancel', a_cancel2, a.allowed, fields=a.fields, style='danger')
    if a.name == 'deliver':
        a = Act('deliver', a.label, a_deliver2, a.allowed, style='primary',
                fields=tuple(a.fields) + (('old_parts', 'Old parts', 'choice:customer=Returned to the customer|dispose=Disposed|core=Core to the supplier|warranty=Kept for the warranty claim', False),))
    _acts.append(a)
rj.actions = _acts + [
    Act('advance', 'Take an advance', a_advance, w(*OPEN), fields=(('amount', 'Amount', 'decimal', True), ('method', 'How', 'choice:card=Card|cash=Cash|transfer=Bank transfer|online=Online', False),
                                                                    ('journal', 'Into (cash / bank)', 'opt:cash-bank', False), ('reference', 'Reference', 'text', False),
                                                                    ('date', 'Date (empty: today)', 'date', False))),
    Act('supplement', 'Supplement to the insurer', a_supplement, lambda o, r: o.is_insurance and o.status in ('approved', 'in_progress', 'parts', 'hold', 'qc') and app.any(r, *ADV),
        fields=(('note', 'Note to the insurer', 'text', False),), confirm='The new proposed lines go to the insurer as a supplement.'),
    Act('claim', 'Warranty claim', a_claim, lambda o, r: o.status in ('ready', 'delivered', 'qc', 'in_progress') and o.lines.filter(payer='warranty').exists() and app.any(r, *ADV),
        fields=(('claim_from', 'Claim from (manufacturer / supplier)', 'opt:partners', True),)),
    Act('loan', 'Courtesy car', a_loan, w('checkin', 'inspection', 'estimate', 'approval', 'approved', 'in_progress', 'parts', 'hold', 'qc'),
        fields=(('car', 'Car', 'opt:loan-cars', True), ('licence', 'Driving licence no.', 'text', False), ('due_back', 'Due back', 'date', False), ('km', 'Odometer out', 'int', False),
                ('fuel', 'Fuel', 'choice:f=Full|t=3/4|h=1/2|q=1/4|e=Empty', False))),
    Act('comeback', 'Comeback?', a_comeback, lambda o, r: o.status in OPEN and app.any(r, *ADV),
        fields=(('answer', 'Is it a comeback?', 'choice:yes=Yes – the same fault|no=No – new work', True), ('comeback_of', 'Of job (empty: the one found)', 'opt:jobs', False),
                ('reason', 'Why', 'text', False))),
    Act('links', 'Customer links', a_links, lambda o, r: app.any(r, *ADV)),
    Act('paylink', 'Send the payment link', a_paylink, lambda o, r: o.status in ('ready', 'delivered') and app.any(r, *ADV)),
]
_job_extra = rj.extra


def job_extra2(o, request):
    out = _job_extra(o, request)
    warn = out.setdefault('warnings', [])
    if o.comeback_of_id and not o.is_comeback and o.status in OPEN:
        # v1.106.8 fix (field check): the earlier job picked on the form may not be delivered yet – its empty delivery date stopped the job
        # card from opening at all (server error)
        prev = o.comeback_of
        when = f' ({prev.delivered_at:%d/%m/%Y})' if getattr(prev, 'delivered_at', None) else ''
        plate = getattr(o.vehicle, 'plate', '') if o.vehicle_id else ''
        warn.insert(0, f'Possible comeback: {plate or "the vehicle"} was {"delivered" if when else "in"} on job {prev.number}{when} – press "Comeback?".')
    if o.is_comeback:
        warn.insert(0, f'Comeback of {o.comeback_of}: {o.comeback_reason or "the same fault"}.')
    ad = [a for a in o.advances.all()]
    if ad:
        out['tables'].append(tbl('Advances and payments', [('number', 'Advance', 'text'), ('date', 'Date', 'text'), ('amount', 'Amount', 'number'), ('applied', 'Set against', 'number'),
                                                           ('status', 'Status', 'text')],
                                 [{'number': a.number, 'date': str(a.date), 'amount': money(a.amount), 'applied': money(a.applied), 'status': a.get_status_display()} for a in ad]))
        if any(a.status == 'reported' for a in ad):
            warn.append('An online payment is waiting for confirmation (Advances and payments).')
    vs = list(o.versions.all())
    if len(vs) > 1 or (vs and o.is_insurance):
        out['tables'].append(tbl('Estimate versions', [('no', 'Version', 'text'), ('date', 'Date', 'text'), ('total', 'Total', 'number'), ('approved', 'Approved', 'number'),
                                                       ('depreciation', 'Depreciation', 'number'), ('status', 'Status', 'text')],
                                 [{'no': 'Estimate' if not v.no else f'Supplement {v.no}', 'date': str(v.date), 'total': money(v.total), 'approved': money(v.approved),
                                   'depreciation': money(v.depreciation), 'status': v.get_status_display()} for v in vs]))
    if S2.st().use_wip and (o.wip_parts or o.wip_labour or o.wip_sublet):
        out['totals']['work in progress'] = money(Decimal(o.wip_parts) + Decimal(o.wip_labour) + Decimal(o.wip_sublet)) if not o.cost_entry else 0.0
    if o.cost_tagged:
        out['totals']['tagged costs'] = money(o.cost_tagged)
    if o.status in ('checkin',) and not o.signature_in:
        warn.append('No check-in signature yet – "Customer links" gives the signing page for the tablet.')
    return out


rj.extra = job_extra2


# job lines: sublet, cores
def a_sublet_order(o, request, f):
    n = run(lambda: S2.sublet_order(o, request.user))
    return {'message': f'Sublet order {n} to {o.supplier}.'}


def a_sublet_bill(o, request, f):
    n = run(lambda: S2.sublet_bill(o, f.n('amount') if f.has('amount') else None, f.s('supplier_ref'), f.dt('date'), request.user))
    return {'message': f'Supplier bill {n} of {o.cost:,.2f} on the job.'}


def a_core(status, msg):
    def fn(o, request, f):
        o.core_status = status
        o.save(update_fields=['core_status'])
        return {'message': msg}
    return fn


rl = app.regs['line']
rl.form = tuple(rl.form) + ('supplier', 'cost', 'core_charge')
rl.cols = tuple(rl.cols) + ('supplier', 'cost', 'core_status')
rl.info = tuple(rl.info) + ('sublet_order', 'sublet_bill', 'core_status', 'supplement')
_line_check = rl.check


def line_check2(o, request, old):
    _line_check(o, request, old)
    if o.kind == 'sublet' and o.cost and o.cost < 0:
        raise AppError('The sublet cost is not negative.', 'cost')
    if old is not None and old.sublet_bill and (o.cost != old.cost or o.supplier_id != old.supplier_id):
        raise AppError(f'The supplier billed it already ({old.sublet_bill}).', 'cost')


rl.check = line_check2
rl.actions = list(rl.actions) + [
    Act('sublet_order', 'Order from the supplier', a_sublet_order, lambda o, r: o.kind == 'sublet' and not o.sublet_order and o.status in ('approved', 'done') and app.any(r, *PARTS)),
    Act('sublet_bill', 'Supplier bill', a_sublet_bill, lambda o, r: o.kind == 'sublet' and not o.sublet_bill and o.status in ('approved', 'done') and app.any(r, *PARTS),
        fields=(('amount', 'Amount (net of VAT; empty: the cost)', 'decimal', False), ('supplier_ref', 'Supplier invoice no.', 'text', False), ('date', 'Date', 'date', False))),
    Act('core_returned', 'Core returned', a_core('returned', 'Core returned to the supplier.'), lambda o, r: o.core_status == 'due' and app.any(r, *PARTS)),
    Act('core_credited', 'Core credited', a_core('credited', 'Core credited by the supplier.'), lambda o, r: o.core_status == 'returned' and app.any(r, *PARTS)),
]


# technicians: the PIN of the technician screen
def a_pin(o, request, f):
    run(lambda: S2.set_pin(o, f.s('pin')))
    return {'message': f'PIN set. The technician screen: {S2.floor_link(request)} (employee code {o.employee.emp_code} and the PIN).', 'link': S2.floor_link(request)}


rt = app.regs['technician']
rt.form = tuple(rt.form) + ('week_hours',)
rt.actions = list(rt.actions or []) + [Act('pin', 'Set the screen PIN', a_pin, lambda o, r: app.any(r, *MGR), fields=(('pin', 'PIN (4–8 digits)', 'password', True),))]

rr = app.regs['reminder']
rr.cols = ('vehicle', 'kind', 'due_date', 'due_km', 'reason', 'status', 'sent_at')
rr.filters = ('status', 'kind')
rr.form = tuple(rr.form) + ('kind',)
rr.info = tuple(rr.info) + ('recall',)


# ------------------------------------------------------------------ estimate versions (insurance supplements)
def a_decision(o, request, f):
    run(lambda: S2.insurer_decision(o, f.n('approved'), f.n('depreciation') or 0, f.ids('declined') if f.has('declined') else (), f.s('note')))
    return {'message': f'Insurer: {o.get_status_display().lower()} – {o.approved:,.2f} approved, depreciation {o.depreciation:,.2f}.'}


R(Reg('version', EstimateVersion, 'Estimate version', 'Estimate versions', 'Workshop', cols=('job', 'no', 'date', 'total', 'approved', 'depreciation', 'status'),
      form=('note',), manage=MGR, view=VIEW, create='none', child_of='job', search=('job__number',), filters=('status',), title='job', files=True,
      info=('net', 'vat', 'total', 'approved', 'depreciation', 'status'),
      tables={'lines': [('item', 'Work / part', 'text'), ('qty', 'Qty', 'decimal'), ('price', 'Price', 'decimal'), ('net', 'Net', 'decimal'), ('payer', 'Paid by', 'text')]},
      actions=[Act('decision', 'Insurer\'s answer', a_decision, lambda o, r: o.status == 'sent' and o.no > 0 and app.any(r, *ADV), style='primary',
                   fields=(('approved', 'Amount approved', 'decimal', True), ('depreciation', 'Depreciation / betterment (customer pays)', 'decimal', False),
                           ('declined', 'Lines the insurer declined', 'opt-multi:version-lines', False), ('note', 'Note', 'text', False)))],
      help='The estimate as sent and every supplement to the insurer, with the amount approved and the depreciation the customer pays.'))


# ------------------------------------------------------------------ warranty claims
def wc_status(status, msg, need=None):
    def fn(o, request, f):
        if status == 'approved':
            amt = f.n('approved')
            if amt is None or amt <= 0:
                raise AppError('Enter the amount approved.', 'approved')
            o.approved, o.reference = amt, (f.s('reference') or o.reference)[:60]
        o.status = status
        o.save()
        return {'message': msg}
    return fn


def a_wc_invoice(o, request, f):
    res = run(lambda: S2.invoice_claim(o, request.user))
    return {'message': f'Warranty claim invoiced to {o.claim_from}: {res["number"]} ({res["total"]:,.2f}).'}


R(Reg('warranty', WarrantyClaim, 'Warranty claim', 'Warranty claims', 'Workshop', cols=('number', 'date', 'job', 'claim_from', 'claimed', 'approved', 'status', 'invoice_number'),
      form=('claim_from', 'date', 'reference', 'labour', 'parts', 'claimed', 'note'), manage=MGR, view=VIEW, create='none', search=('number', 'job__number', 'reference'),
      filters=('status', 'claim_from'), title='number', subtitle='job', edit_when=lambda o: o.status == 'draft', info=('approved', 'invoice_number'),
      tables={'lines': [('item', 'Work / part', 'text'), ('qty', 'Qty', 'decimal'), ('net', 'Net', 'decimal')]},
      actions=[Act('submit', 'Submit', wc_status('submitted', 'Claim submitted.'), lambda o, r: o.status == 'draft' and app.any(r, *ADV), style='primary'),
               Act('approve', 'Approved', wc_status('approved', 'Claim approved.'), lambda o, r: o.status == 'submitted' and app.any(r, *ADV), style='primary',
                   fields=(('approved', 'Amount approved', 'decimal', True), ('reference', 'Their claim reference', 'text', False))),
               Act('reject', 'Rejected', wc_status('rejected', 'Claim rejected – the work stays goodwill.'), lambda o, r: o.status == 'submitted' and app.any(r, *ADV), style='danger'),
               Act('invoice', 'Invoice the claim', a_wc_invoice, lambda o, r: o.status == 'approved' and app.any(r, *MGR), style='primary'),
               Act('paid', 'Paid', wc_status('paid', 'Claim paid.'), lambda o, r: o.status == 'invoiced' and app.any(r, *MGR))],
      help='Warranty work claimed back from the manufacturer or the parts supplier: submitted, approved, invoiced, paid.'))


# ------------------------------------------------------------------ advances
def a_adv_confirm(o, request, f):
    run(lambda: S2.confirm_payment(o, f.i('journal') or None, request.user))
    return {'message': f'Payment {o.number} confirmed' + (f' – receipt {o.receipt}' if o.receipt else '') + '.'}


R(Reg('advance', Advance, 'Advance / payment', 'Advances and payments', 'Workshop', cols=('number', 'date', 'job', 'amount', 'method', 'reference', 'receipt', 'applied', 'status'),
      form=(), manage=MGR, view=VIEW, create='none', child_of='job', search=('number', 'job__number', 'reference', 'receipt'), filters=('status', 'method'), title='number',
      subtitle='job', files=True, info=('receipt', 'applied', 'journal_id'),
      actions=[Act('confirm', 'Confirm the payment', a_adv_confirm, lambda o, r: o.status == 'reported' and app.any(r, *MGR), style='primary',
                   fields=(('journal', 'Arrived in (bank)', 'opt:cash-bank', False),))],
      help='Advances taken on the job and payments the customer reported online – a receipt on account in Accounting, set against the invoice.'))


# ------------------------------------------------------------------ courtesy cars, tyre storage, recalls
def a_loan_back(o, request, f):
    run(lambda: S2.loan_back(o, f.i('km'), f.s('fuel') or 'f', f.s('damage'), f.n('fines') or 0))
    return {'message': f'{o.car} back after {o.days} day(s)' + (f' – fee {o.fee:,.2f} on the job' if o.fee else '') + (f', fines {o.fines:,.2f}' if o.fines else '') + '.'}


R(Reg('loancar', LoanCar, 'Courtesy car', 'Courtesy cars', 'Setup', cols=('plate', 'name', 'odometer', 'status', 'is_active'), form=('plate', 'name', 'odometer', 'status', 'is_active'),
      manage=MGR, view=ALL, search=('plate', 'name'), filters=('status', 'is_active'), title='plate', children=(('Loans', 'loan', 'car'),)))
R(Reg('loan', LoanOut, 'Courtesy car loan', 'Courtesy car loans', 'Workshop', cols=('number', 'car', 'customer', 'job', 'out_at', 'due_back', 'back_at', 'days', 'fee', 'status'),
      form=('licence', 'due_back'), manage=MGR, view=VIEW, create='none', search=('number', 'car__plate', 'customer__name', 'job__number'), filters=('status', 'car'), title='number',
      subtitle='car', info=('km_out', 'fuel_out', 'km_back', 'fuel_back', 'damage', 'fines', 'days', 'fee'),
      actions=[Act('back', 'Car returned', a_loan_back, lambda o, r: o.status == 'out' and app.any(r, *ADV), style='primary',
                   fields=(('km', 'Odometer back', 'int', True), ('fuel', 'Fuel', 'choice:f=Full|t=3/4|h=1/2|q=1/4|e=Empty', False), ('damage', 'New damage', 'text', False),
                           ('fines', 'Traffic fines / Salik', 'decimal', False)))],
      help='The courtesy car out with a customer: licence, odometer and fuel out and back, fines; the fee goes on the job.'))


def ts_defaults(o, request):
    if not o.number:
        o.number = app.next_number('tyres', 'TS', on=getattr(o, 'date', None))
    if not o.date_in:
        from zeo.appkit.engine import today
        o.date_in = today()


def a_tyres_out(o, request, f):
    run(lambda: S2.tyres_out(o))
    return {'message': 'Tyres handed back' + (f' – storage fee {o.fee:,.2f} on the open job' if o.fee else '') + '.'}


R(Reg('tyres', TyreStorage, 'Tyre storage', 'Tyre storage', 'Workshop', cols=('number', 'vehicle', 'tyres', 'location', 'date_in', 'date_out', 'fee', 'status'),
      form=('vehicle', 'tyres', 'location', 'tread', 'date_in', 'fee', 'job'), manage=MGR, view=VIEW, create=ADV, search=('number', 'vehicle__plate', 'location'),
      filters=('status',), title='number', subtitle='vehicle', defaults=ts_defaults, edit_when=lambda o: o.status == 'stored',
      actions=[Act('out', 'Hand back', a_tyres_out, lambda o, r: o.status == 'stored' and app.any(r, *ADV), style='primary')],
      help='Customers\' tyres kept by the workshop (seasonal or spare sets) with the rack and the fee.'))


def a_recall(o, request, f):
    n = run(lambda: S2.run_recall(o))
    return {'message': f'{n} vehicles found – each has a recall reminder and a WhatsApp message.' if n else 'No new vehicle for this campaign.'}


R(Reg('recall', Recall, 'Recall campaign', 'Recall campaigns', 'Workshop', cols=('code', 'title', 'brand', 'model', 'year_from', 'year_to', 'valid_to', 'is_active'),
      form=('code', 'title', 'brand', 'model', 'year_from', 'year_to', 'vin_prefix', 'service', 'claim_from', 'valid_to', 'is_active'), manage=MGR, view=VIEW, create=ADV,
      search=('code', 'title', 'vin_prefix'), filters=('brand', 'is_active'), title='code', children=(('Vehicles reminded', 'reminder', 'recall'),),
      actions=[Act('run', 'Find the vehicles', a_recall, lambda o, r: o.is_active and app.any(r, *ADV), style='primary')],
      help='A manufacturer recall or free service campaign: the vehicles it covers get a reminder; the booking brings the campaign work (claimed from the manufacturer).'))


# ------------------------------------------------------------------ features of the new screens and the daily job
from zeo.appkit.features import Feature as _F   # noqa: E402

app.features = list(app.features) + [
    _F('advances', 'Advances and online payments', 'Billing', 'Advances on the job and payments reported online, set against the invoice.', regs=('advance',),
       in_use=lambda: Advance.objects.count()),
    _F('warranty_claims', 'Warranty claims', 'Billing', 'Warranty work claimed back from the manufacturer or the supplier.', regs=('warranty',), in_use=lambda: WarrantyClaim.objects.count()),
    _F('courtesy', 'Courtesy cars', 'Customers', 'Loan cars with the licence, km, fuel, fines and the fee.', regs=('loancar', 'loan'), in_use=lambda: LoanCar.objects.count()),
    _F('tyre_storage', 'Tyre storage', 'Workshop', 'The customers\' tyres kept by the workshop.', regs=('tyres',), in_use=lambda: TyreStorage.objects.count()),
    _F('recalls', 'Recall campaigns', 'Customers', 'Manufacturer recalls: the vehicles covered get a reminder.', regs=('recall',), in_use=lambda: Recall.objects.count()),
]
for _f in app.features[-5:]:
    _f.standard = _f.key == 'advances'
app.presets = {'workshop': ('Workshop – everything for a garage', tuple(f.key for f in app.features)), 'all': ('Everything', tuple(f.key for f in app.features))}
app.daily = S2.daily
for _f in app.features:
    if _f.key == 'insurance':
        _f.regs = tuple(_f.regs) + ('version',)
        _f.fields['job'] = tuple(_f.fields.get('job', ())) + ('depreciation',)
