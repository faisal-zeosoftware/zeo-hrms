"""v1.105.2 the garage gaps – the rules.

Costing in the books: parts go to work in progress when issued (an Inventory reason with the WIP role), the technician's clocked cost is
posted Dr WIP / Cr labour applied when a clock stops, the sublet supplier's bill goes to WIP with the job; at the invoice the job's WIP
moves to cost of sales (parts, labour, sublet) – a cancelled job's WIP goes to the rework account. Advances are receipts on account set
against the customer's invoice. Bills, journals and expenses carry the garage job as a ledger dimension (source "Garage job cards") and
their costs count on the job. Insurance supplements are kept as estimate versions with the insurer's approval and depreciation; warranty
work is claimed back from the manufacturer or supplier. The customer's links (estimate approval, portal, payment, booking), the
technician screen PIN, comebacks, expiry alerts, recalls, courtesy cars, tyre storage and cores."""
import hashlib
import logging
import secrets
from datetime import datetime, time as dtime, timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from . import services as S
from .models import (Advance, Appointment, CustomerLink, EstimateVersion, Job, JobLine, LoanCar, LoanOut, Recall, Reminder, Technician, TimeLog, TyreStorage,
                     Vehicle, WarrantyClaim)

log = logging.getLogger(__name__)
D0 = Decimal('0')
must, r2 = S.must, S.r2
REASON = 'GARAGE-WIP'
SRC = 'garage:'


def st():
    return S.settings()


def ledger_on():
    return S.active('accounting', 'ZeoLedger')


def today():
    return S._today()


# ------------------------------------------------------------------ accounts and the job dimension
ACCOUNTS = {'wip_account': ('Work in progress – garage labour and sublet', 'current_asset'),
            'cogs_parts_account': ('Cost of parts sold', 'cost_of_sales'),
            'cogs_labour_account': ('Cost of labour sold – garage', 'cost_of_sales'),
            'cogs_sublet_account': ('Cost of sublet work – garage', 'cost_of_sales'),
            'labour_applied_account': ('Labour applied to garage jobs', 'expense'),
            'rework_account': ('Garage rework and work not billed', 'cost_of_sales'),
            'warranty_income_account': ('Warranty claims recovered', 'other_income')}


def acc(field):
    """the account code of the setting, made in the chart the first time"""
    code = (getattr(st(), field) or '').strip()
    must(code, f'Enter the account "{field}" in Garage › Settings.')
    from ZeoLedger.closing import ensure_account
    name, group = ACCOUNTS[field]
    ensure_account(code, name, group)
    return code


def job_dim_type():
    """the ledger dimension fed by the garage job cards (made on a free slot the first time); None when all six slots are used"""
    if not ledger_on():
        return None
    from ZeoLedger import dims as DM
    from ZeoLedger.models import DimensionType
    t = DimensionType.objects.filter(source='garage_job').first()
    if t is None:
        used = set(DimensionType.objects.values_list('slot', flat=True))
        free = [n for n in range(1, 7) if n not in used]
        if not free:
            return None
        code = 'JOB' if not DimensionType.objects.filter(code='JOB').exists() else 'GJOB'
        t = DimensionType.objects.create(code=code, name='Garage job', source='garage_job', slot=free[0])
        DM.forget()
    return t


def job_dims(job):
    t = job_dim_type()
    if t is None:
        return {}
    from ZeoLedger import dims as DM
    v = DM.value_for_source(t, job.pk)
    return {t.code: v.code} if v else {}


def journal(job, lines, narration, user=None, on=None):
    """a garage entry in Accounting: lines [(account code, debit, credit, description)] – every line carries the job dimension"""
    if not ledger_on():
        return ''
    dims = job_dims(job)
    ls = [{'account_code': a, 'debit': r2(dr), 'credit': r2(cr), 'description': ds[:255], 'dims': dims} for a, dr, cr, ds in lines if r2(dr) or r2(cr)]
    if not ls:
        return ''
    res = S.call('ZeoLedger', 'journal', date=on or today(), lines=ls, narration=narration[:255], reference=job.number, source_ref=f'{SRC}{job.number}',
                 branch_id=job.branch_id, user=user)
    return (res or {}).get('number', '')


def wip_reason():
    """the Inventory reason that sends the garage's parts to work in progress (None without WIP or without Accounting)"""
    if not (st().use_wip and ledger_on() and S.active('inventory', 'ZeoInventory')):
        return ''
    from ZeoInventory.models import Reason
    Reason.objects.get_or_create(code=REASON, defaults={'name': 'Garage job – work in progress', 'kind': 'consumption', 'account_role': 'wip'})
    return REASON


def parts_wip_account(job):
    from ZeoInventory import services as IS
    return IS.account('wip', None, st().warehouse_id) or '1450'


def post_labour(t):
    """the clocked cost of a technician on the job: Dr work in progress / Cr labour applied"""
    if t.entry or t.status not in ('done', 'paused') or not t.end:
        return ''
    cost = r2(Decimal(t.hours or 0) * Decimal(t.technician.cost_rate or 0))
    t.cost = cost
    if not cost or not (st().use_wip and ledger_on()):
        t.save(update_fields=['cost'])
        return ''
    job = t.job
    n = journal(job, [(acc('wip_account'), cost, D0, f'{job.number} labour {t.technician} {t.hours} h'), (acc('labour_applied_account'), D0, cost, f'{job.number} labour applied')],
                f'Garage labour {job.number} – {t.technician}')
    t.entry = n
    t.save(update_fields=['cost', 'entry'])
    job.wip_labour = r2(Decimal(job.wip_labour or 0) + cost)
    job.save(update_fields=['wip_labour'])
    return n


def to_cost_of_sales(job, user=None):
    """at the invoice: the job's work in progress to cost of sales (parts, labour, sublet)"""
    if job.cost_entry or not (st().use_wip and ledger_on()):
        return ''
    p, lab, sub = r2(job.wip_parts), r2(job.wip_labour), r2(job.wip_sublet)
    if not (p or lab or sub):
        return ''
    lines = []
    if job.is_comeback:   # a repeat repair: the workshop's own cost
        rw = acc('rework_account')
        lines += [(rw, p + lab + sub, D0, f'{job.number} comeback – rework cost')]
        if p:
            lines.append((parts_wip_account(job), D0, p, f'{job.number} parts out of work in progress'))
        if lab + sub:
            lines.append((acc('wip_account'), D0, lab + sub, f'{job.number} labour / sublet out of work in progress'))
        job.cost_entry = journal(job, lines, f'Garage comeback {job.number}', user)
        job.save(update_fields=['cost_entry'])
        return job.cost_entry
    if p:
        lines += [(acc('cogs_parts_account'), p, D0, f'{job.number} parts sold'), (parts_wip_account(job), D0, p, f'{job.number} parts out of work in progress')]
    if lab:
        lines += [(acc('cogs_labour_account'), lab, D0, f'{job.number} labour sold'), (acc('wip_account'), D0, lab, f'{job.number} labour out of work in progress')]
    if sub:
        lines += [(acc('cogs_sublet_account'), sub, D0, f'{job.number} sublet work'), (acc('wip_account'), D0, sub, f'{job.number} sublet out of work in progress')]
    job.cost_entry = journal(job, lines, f'Garage cost of sales {job.number}', user)
    job.save(update_fields=['cost_entry'])
    return job.cost_entry


def write_off_wip(job, user=None):
    """a cancelled job: its labour and sublet in work in progress to the rework account (the parts are returned to the store first)"""
    if job.cost_entry or not (st().use_wip and ledger_on()):
        return ''
    lab, sub = r2(job.wip_labour), r2(job.wip_sublet)
    if not (lab or sub):
        return ''
    job.cost_entry = journal(job, [(acc('rework_account'), lab + sub, D0, f'{job.number} cancelled – work not billed'),
                                   (acc('wip_account'), D0, lab + sub, f'{job.number} out of work in progress')], f'Garage job cancelled {job.number}', user)
    job.save(update_fields=['cost_entry'])
    return job.cost_entry


def tagged_cost(job):
    """costs tagged to the job in Accounting (bills, journals, expenses with the garage job dimension) – not the garage's own entries"""
    if not job.pk or not ledger_on():
        return D0
    from ZeoLedger.models import DimensionType, DimensionValue, EntryLine
    t = DimensionType.objects.filter(source='garage_job').first()
    if t is None:
        return D0
    v = DimensionValue.objects.filter(type=t, source_id=job.pk).first()
    if v is None:
        return D0
    qs = EntryLine.objects.filter(**{f'd{t.slot}': v}, posted=True, account__group__in=('cost_of_sales', 'expense', 'other_expense')).exclude(entry__source_ref__startswith=SRC)
    x = qs.aggregate(d=Sum('debit'), c=Sum('credit'))
    return r2((x['d'] or 0) - (x['c'] or 0))


# ------------------------------------------------------------------ sublet (outside work)
@transaction.atomic
def sublet_order(ln, user=None):
    must(ln.kind == 'sublet', 'Only a sublet line is ordered from a supplier.')
    must(ln.supplier_id, 'Choose the sublet supplier on the line.', 'supplier')
    must(ln.status in ('approved', 'done'), 'The customer approves the work first.')
    must(not ln.sublet_order, f'Ordered already: {ln.sublet_order}.')
    ln.sublet_order = S.app().next_number('sublet', 'SB')
    ln.save(update_fields=['sublet_order'])
    return ln.sublet_order


@transaction.atomic
def sublet_bill(ln, amount=None, supplier_ref='', on=None, user=None):
    """the supplier's bill of the outside work: in Accounting to work in progress with the job; the cost on the job"""
    must(ln.kind == 'sublet' and ln.supplier_id, 'Choose the sublet supplier on the line.', 'supplier')
    must(not ln.sublet_bill, f'Billed already: {ln.sublet_bill}.')
    cost = r2(amount if amount not in (None, '') else ln.cost)
    must(cost > 0, 'Enter the supplier\'s amount (net of VAT).', 'amount')
    job = ln.job
    ln.cost = cost
    if ledger_on():
        account = acc('wip_account') if st().use_wip else acc('cogs_sublet_account')
        res = S.call('ZeoLedger', 'make_doc', kind='bill', partner_id=ln.supplier_id, date=on or today(), reference=f'{job.number} {job.vehicle.plate}'[:60],
                     supplier_ref=(supplier_ref or ln.sublet_order or '')[:60], branch_id=job.branch_id, source='garage', source_ref=job.number, user=user,
                     lines=[{'description': f'{job.number} {job.vehicle.plate} – {ln.description}'[:255], 'qty': 1, 'price': cost, 'tax_code': 'SR',
                             'account_code': account, 'dims': job_dims(job)}])
        ln.sublet_bill = res['number']
        if st().use_wip:
            job.wip_sublet = r2(Decimal(job.wip_sublet or 0) + cost)
            job.save(update_fields=['wip_sublet'])
    else:
        ln.sublet_bill = (supplier_ref or 'recorded')[:30]
    ln.save(update_fields=['cost', 'sublet_bill'])
    S.totals(job)
    return ln.sublet_bill


# ------------------------------------------------------------------ advances and payments
def _ledger():
    from ZeoLedger import services as LS
    from ZeoLedger.models import Document, Journal, Payment
    return LS, Document, Journal, Payment


@transaction.atomic
def take_advance(job, amount, journal_id=None, method='card', reference='', user=None, on=None):
    must(job.status not in ('delivered', 'cancelled'), 'An advance is taken on an open job.')
    amount = r2(amount)
    must(amount > 0, 'Enter the amount.', 'amount')
    a = Advance.objects.create(number=S.app().next_number('advance', 'ADV', on=on or today()), job=job, date=on or today(), amount=amount, method=method or 'card',
                               journal_id=journal_id, reference=(reference or '')[:60], status='received')
    if ledger_on():
        LS, Document, Journal, Payment = _ledger()
        j = Journal.objects.filter(pk=journal_id).first() if journal_id else Journal.objects.filter(kind='cash' if method == 'cash' else 'bank', is_active=True).order_by('id').first()
        must(j is not None and j.kind in ('cash', 'bank'), 'Choose the cash or bank account of the advance.', 'journal')
        p = Payment.objects.create(kind='receipt', partner_id=job.customer_id, date=a.date, journal=j, method=method if method in ('cash', 'card', 'transfer') else 'transfer',
                                   amount=amount, branch_id=job.branch_id, reference=f'Advance {job.number}'[:80], created_by=user)
        LS.post_payment(p, user)
        p.refresh_from_db()
        a.receipt, a.journal_id = p.number, j.pk
        a.save(update_fields=['receipt', 'journal_id'])
    job.advance = r2(Decimal(job.advance or 0) + amount)
    job.save(update_fields=['advance'])
    if job.invoice_numbers:
        apply_advances(job, user)
    return a


def apply_advances(job, user=None):
    """the advances of the job set against the customer's open invoice of the job (Dr receivable on account / Cr receivable on the invoice)"""
    if not ledger_on() or not job.invoice_numbers:
        return D0
    LS, Document, Journal, Payment = _ledger()
    nums = [x.strip() for x in job.invoice_numbers.split(',') if x.strip()]
    doc = Document.objects.filter(number__in=nums, partner_id=job.customer_id, kind='invoice', status__in=('posted', 'part_paid')).first()
    if doc is None:
        return D0
    done = D0
    for a in Advance.objects.filter(job=job, status='received').order_by('id'):
        p = Payment.objects.filter(number=a.receipt, kind='receipt').first()
        left = min(Decimal(a.amount) - Decimal(a.applied), Decimal(p.unallocated) if p else D0, Decimal(doc.balance))
        if left <= 0:
            continue
        ctl = LS.account('receivable')
        gj = Journal.objects.filter(kind='general', is_active=True).order_by('id').first()
        LS.make_entry(gj, today(), [{'account': ctl, 'debit': left, 'credit': D0, 'partner': doc.partner, 'description': f'Advance {a.number} ({a.receipt}) set against {doc.number}'},
                                    {'account': ctl, 'debit': D0, 'credit': left, 'partner': doc.partner, 'doc': doc, 'description': f'{doc.number} – advance {a.number}'}],
                      narration=f'Advance {a.number} against {doc.number}', reference=doc.number, source='payment', source_ref=f'{SRC}{job.number}', partner=doc.partner, user=user)
        doc.balance = r2(doc.balance - left)
        doc.status = 'paid' if doc.balance <= Decimal('0.005') else 'part_paid'
        doc.save(update_fields=['balance', 'status'])
        p.unallocated = r2(p.unallocated - left)
        p.save(update_fields=['unallocated'])
        a.applied = r2(Decimal(a.applied) + left)
        if a.applied >= a.amount:
            a.status = 'applied'
        a.save(update_fields=['applied', 'status'])
        done += left
    return done


@transaction.atomic
def report_payment(job, amount, reference):
    """the customer paid online (portal / pay link): recorded to be confirmed by the workshop"""
    must((reference or '').strip(), 'Enter the payment reference of your bank or card.', 'reference')
    amount = r2(amount or S.balance(job) or job.customer_share or job.total)
    must(amount > 0, 'Enter the amount paid.', 'amount')
    a = Advance.objects.create(number=S.app().next_number('advance', 'ADV', on=today()), job=job, date=today(), amount=amount, method='online', reference=reference[:60], status='reported')
    try:
        S.app().tell(S.app().users_with_role('gar_manager'), f'Online payment to confirm: {a.number}', f'{job.customer} paid {amount} for {job.number} – ref. {reference}',
                     'advance', a.pk, a.number, f'/main-sidebar/zeo-garage/r/advance/{a.pk}', summary=f'Confirm {a.number}')
    except Exception:   # noqa: BLE001
        log.exception('tell')
    return a


@transaction.atomic
def confirm_payment(a, journal_id=None, user=None):
    """a payment reported online becomes the receipt in Accounting (set against the invoice when there is one)"""
    must(a.status == 'reported', 'Only a payment reported online is confirmed.')
    job = a.job
    if ledger_on():
        LS, Document, Journal, Payment = _ledger()
        j = Journal.objects.filter(pk=journal_id).first() if journal_id else Journal.objects.filter(kind='bank', is_active=True).order_by('id').first()
        must(j is not None and j.kind in ('cash', 'bank'), 'Choose the bank account the payment arrived in.', 'journal')
        p = Payment.objects.create(kind='receipt', partner_id=job.customer_id, date=today(), journal=j, method='transfer', amount=a.amount, branch_id=job.branch_id,
                                   reference=f'Online {a.reference}'[:80], created_by=user)
        LS.post_payment(p, user)
        p.refresh_from_db()
        a.receipt, a.journal_id = p.number, j.pk
    a.status = 'received'
    a.save(update_fields=['receipt', 'journal_id', 'status'])
    job.advance = r2(Decimal(job.advance or 0) + a.amount)
    job.save(update_fields=['advance'])
    apply_advances(job, user)
    return a


# ------------------------------------------------------------------ insurance supplements and estimate versions
def _snap(lines):
    return [{'id': ln.pk, 'kind': ln.kind, 'item': ln.description, 'qty': float(ln.qty), 'price': float(ln.price), 'net': float(ln.net), 'vat': float(ln.vat),
             'payer': ln.payer, 'status': ln.status} for ln in lines]


def keep_version(job):
    if EstimateVersion.objects.filter(job=job, no=0).exists():
        return None
    job.estimate_sent_at = job.estimate_sent_at or S.now()
    job.save(update_fields=['estimate_sent_at'])
    ls = list(S.billable(job))
    return EstimateVersion.objects.create(job=job, no=0, date=today(), lines=_snap(ls), net=sum((x.net for x in ls), D0), vat=sum((x.vat for x in ls), D0),
                                          total=sum((x.net + x.vat for x in ls), D0))


@transaction.atomic
def supplement(job, note=''):
    """the extra work found during an insurance repair goes to the insurer as a supplement (a new estimate version)"""
    must(job.is_insurance, 'Supplements are for insurance jobs.')
    must(job.status in ('approved', 'in_progress', 'parts', 'hold', 'qc'), 'A supplement is sent during the repair.')
    new = list(job.lines.filter(status='proposed', supplement=0))
    must(new, 'Add the extra work and parts (proposed lines) first.')
    no = (EstimateVersion.objects.filter(job=job).order_by('-no').values_list('no', flat=True).first() or 0) + 1
    for ln in new:
        ln.supplement = no
        if ln.payer == 'customer':
            ln.payer = 'insurer'
        S.price_line(ln)
        ln.save()
    v = EstimateVersion.objects.create(job=job, no=no, date=today(), lines=_snap(new), net=sum((x.net for x in new), D0), vat=sum((x.vat for x in new), D0),
                                       total=sum((x.net + x.vat for x in new), D0), note=note[:200])
    job.claim_status = 'supplement'
    job.save(update_fields=['claim_status'])
    S.totals(job)
    return v


@transaction.atomic
def insurer_decision(v, approved, depreciation=D0, declined=(), note=''):
    """the insurer's answer to a supplement: the lines approved (or declined), the amount approved, the depreciation the customer pays"""
    must(v.status == 'sent', 'The insurer answered already.')
    must(v.no > 0, 'The first estimate is approved on the job card (Customer approved, via Insurance approval).')
    job = v.job
    declined = {int(x) for x in declined or []}
    for ln in job.lines.filter(supplement=v.no, status='proposed'):
        ln.status = 'declined' if ln.pk in declined else 'approved'
        ln.save(update_fields=['status'])
    ok = job.lines.filter(supplement=v.no, status='approved').exists()
    v.approved, v.depreciation = r2(approved or 0), r2(depreciation or 0)
    v.status = 'rejected' if not ok else ('partial' if declined else 'approved')
    v.note = (note or v.note)[:200]
    v.save(update_fields=['approved', 'depreciation', 'status', 'note'])
    job.approved_amount = r2(Decimal(job.approved_amount or 0) + v.approved)
    job.depreciation = r2(Decimal(job.depreciation or 0) + v.depreciation)
    job.claim_status = 'approved' if ok else job.claim_status
    job.save(update_fields=['approved_amount', 'depreciation', 'claim_status'])
    S.totals(job)
    return v


# ------------------------------------------------------------------ warranty claims back
@transaction.atomic
def make_claim(job, claim_from, user=None):
    lines = list(job.lines.filter(payer='warranty').exclude(status='declined'))
    must(lines, 'Mark the warranty work and parts with payer "Warranty" first.')
    must(claim_from, 'Choose the manufacturer or supplier to claim from.', 'claim_from')
    lab = sum((ln.net for ln in lines if ln.kind == 'labour'), D0)
    par = sum((ln.net for ln in lines if ln.kind != 'labour'), D0)
    return WarrantyClaim.objects.create(number=S.app().next_number('warranty', 'WC', on=today()), job=job, claim_from_id=claim_from, date=today(), lines=_snap(lines),
                                        labour=r2(lab), parts=r2(par), claimed=r2(lab + par))


@transaction.atomic
def invoice_claim(c, user=None):
    """the approved warranty claim invoiced to the manufacturer / supplier (warranty recovery income)"""
    must(c.status == 'approved', 'Invoice an approved claim.')
    must(c.approved > 0, 'Enter the amount approved.', 'approved')
    S.must_invoicing()
    res = S.make_doc(kind='invoice', partner_id=c.claim_from_id, date=today(), reference=f'{c.number} {c.reference}'[:60], branch_id=c.job.branch_id, source='garage',
                     source_ref=c.number, user=user, lines=[{'description': f'Warranty claim {c.number} – job {c.job.number} {c.job.vehicle.plate} ({c.job.vehicle.vin})'[:255],
                                                             'qty': 1, 'price': c.approved, 'tax_code': 'SR', 'account_code': acc('warranty_income_account') if ledger_on() else None}])
    c.invoice_number, c.status = res['number'], 'invoiced'
    c.save(update_fields=['invoice_number', 'status'])
    return res


# ------------------------------------------------------------------ the customer's links
def base_url(request=None):
    s = st()
    if request is not None:
        b = request.build_absolute_uri('/').rstrip('/')
        if b and not s.public_url:
            s.public_url = b
            s.save(update_fields=['public_url'])
        return b
    return (s.public_url or '').rstrip('/')


def _q():
    return f'?schema={connection.schema_name}'


def job_token(job):
    if not job.public_token:
        job.public_token = secrets.token_urlsafe(24)
        job.save(update_fields=['public_token'])
    return job.public_token


def job_link(job, request=None):
    return f'{base_url(request)}/zeo-garage/api/p/job/{job_token(job)}/{_q()}'


def sign_link(job, stage, request=None):
    return f'{base_url(request)}/zeo-garage/api/p/sign/{job_token(job)}/{stage}/{_q()}'


def customer_token(partner_id):
    c = CustomerLink.objects.filter(customer_id=partner_id).first()
    if c is None:
        c = CustomerLink.objects.create(customer_id=partner_id, token=secrets.token_urlsafe(24))
    return c.token


def portal_link(partner_id, request=None):
    return f'{base_url(request)}/zeo-garage/api/p/my/{customer_token(partner_id)}/{_q()}'


def booking_link(request=None):
    return f'{base_url(request)}/zeo-garage/api/p/book/{_q()}'


def floor_link(request=None):
    return f'{base_url(request)}/zeo-garage/api/p/floor/{_q()}'


def pay_link(job):
    s = st()
    bal = S.balance(job)
    amount = bal if bal is not None else (job.customer_share if job.is_insurance else job.total)
    if not s.payment_link or not amount or amount <= 0:
        return ''
    from urllib.parse import quote
    return s.payment_link.replace('{amount}', f'{float(amount):.2f}').replace('{ref}', quote(job.number)).replace('{name}', quote(str(job.customer)))


def link_values(job, vehicle):
    s = st()
    out = {'approve': '', 'pay': '', 'pay_text': '', 'portal': '', 'booking': booking_link() if s.booking_on and s.public_url else '', 'balance': ''}
    if job is not None and s.portal_on and s.public_url:
        out['approve'] = job_link(job)
        out['portal'] = portal_link(job.customer_id)
    elif vehicle is not None and s.portal_on and s.public_url:
        out['portal'] = portal_link(vehicle.customer_id)
    if job is not None:
        p = pay_link(job)
        out['pay'], out['pay_text'] = p, (f' Pay online: {p}' if p else '')
        b = S.balance(job)
        out['balance'] = f'{(b if b is not None else job.total):,.2f}'
    if not out['approve'] and job is not None:
        out['approve'] = '(reply YES)'
    return out


def message_x(job, event, user=None, vehicle=None, **extra):
    """a message with extra words ({expiry}, {recall} …)"""
    m = S.message(job, event, user, vehicle=vehicle)
    if m is not None and extra:
        from urllib.parse import quote
        for k, x in extra.items():
            m.text = m.text.replace('{' + k + '}', str(x))
        m.link = f'https://wa.me/{m.to}?text={quote(m.text)}'[:600] if m.to else ''
        m.save(update_fields=['text', 'link'])
    return m


# ------------------------------------------------------------------ signatures
def save_signature(job, stage, data, name):
    must((data or '').startswith('data:image/'), 'Sign in the box first.', 'signature')
    must(len(data) < 400000, 'The signature is too large.', 'signature')
    must((name or '').strip(), 'Enter the name of the person signing.', 'name')
    # v1.107.19 (QA P1 r5): the public link signed again over a signature already given (check-in / hand-over) – the first one stays
    must(not (stage == 'in' and job.signature_in) and not (stage == 'out' and job.signature_out),
         'This is already signed – ask the garage if something needs to change.', 'signature')
    if stage == 'in':
        job.signature_in, job.signed_in_by = data, name[:80]
        job.save(update_fields=['signature_in', 'signed_in_by'])
    elif stage == 'out':
        job.signature_out, job.signed_out_by = data, name[:80]
        if not job.handed_to:
            job.handed_to = name[:80]
        job.save(update_fields=['signature_out', 'signed_out_by', 'handed_to'])
    else:
        job.signature_approval = data
        job.save(update_fields=['signature_approval'])
    return job


# ------------------------------------------------------------------ the technician screen (PIN)
def _pin_hash(tech_id, pin):
    return hashlib.sha256(f'{connection.schema_name}:{tech_id}:{pin}'.encode()).hexdigest()


def set_pin(tech, pin):
    pin = str(pin or '').strip()
    must(pin.isdigit() and 4 <= len(pin) <= 8, 'The PIN is 4 to 8 digits.', 'pin')
    tech.pin_hash = _pin_hash(tech.pk, pin)
    tech.save(update_fields=['pin_hash'])
    return tech


def floor_sign_in(code, pin):
    from django.core import signing
    t = Technician.objects.filter(employee__emp_code__iexact=(code or '').strip(), is_active=True).select_related('employee').first()
    must(t is not None and t.pin_hash and t.pin_hash == _pin_hash(t.pk, str(pin or '').strip()), 'The employee code or the PIN is wrong.')
    return signing.dumps({'s': connection.schema_name, 't': t.pk}, salt='zeo-garage-floor'), t


def floor_tech(key):
    from django.core import signing
    try:
        x = signing.loads(key or '', salt='zeo-garage-floor', max_age=14 * 3600)
    except signing.BadSignature:
        return None
    if x.get('s') != connection.schema_name:
        return None
    return Technician.objects.filter(pk=x.get('t'), is_active=True).select_related('employee').first()


# ------------------------------------------------------------------ comebacks
def after_open(job):
    """a vehicle back within the comeback days / km of its last delivered job: linked as a possible comeback (the advisor confirms it);
    a recall booking adds the campaign work (payer warranty)"""
    s = st()
    last = Job.objects.filter(vehicle=job.vehicle, status='delivered').exclude(pk=job.pk).order_by('-delivered_at').first()
    if last is not None and last.delivered_at:
        days = (S.now() - last.delivered_at).days
        km = (job.odometer_in or 0) - (last.odometer_out or last.odometer_in or 0)
        if days <= (s.comeback_days or 30) or (0 <= km <= (s.comeback_km or 1000)):
            job.comeback_of = last
            job.save(update_fields=['comeback_of'])
    if job.appointment_id:
        r = Reminder.objects.filter(appointment_id=job.appointment_id, kind='recall').select_related('recall').first()
        if r is not None and r.recall_id and r.recall.service_id:
            ln = JobLine(job=job, kind='labour', service=r.recall.service, description=f'Recall {r.recall.code}: {r.recall.title}'[:255], payer='warranty', status='proposed')
            S.price_line(ln)
            ln.save()


def mark_comeback(job, yes, reason=''):
    must(job.comeback_of_id or not yes, 'There is no earlier job of this vehicle to link – choose it first.', 'comeback_of')
    job.is_comeback = bool(yes)
    job.comeback_reason = (reason or '')[:200]
    if not yes:
        job.comeback_of = None
    job.save(update_fields=['is_comeback', 'comeback_reason', 'comeback_of'])
    if yes:   # the repeat repair is the workshop's: the work is goodwill unless the advisor changes it
        job.lines.filter(status='proposed', payer='customer').update(payer='warranty')
        S.totals(job)
    return job


# ------------------------------------------------------------------ expiry alerts and recalls (daily)
def expiry_alerts():
    s = st()
    t = today()
    upto = t + timedelta(days=s.expiry_days or 30)
    n = 0
    for v in Vehicle.objects.filter(is_active=True).filter(Q(registration_expiry__lte=upto) | Q(insurance_expiry__lte=upto) | Q(warranty_until__lte=upto)):
        for kind, d, label in (('mulkiya', v.registration_expiry, 'the Mulkiya (registration)'), ('insurance', v.insurance_expiry, 'the insurance'),
                               ('warranty', v.warranty_until, 'the warranty')):
            if not d or d > upto or d < t - timedelta(days=60):
                continue
            if Reminder.objects.filter(vehicle=v, kind=kind, due_date=d).exists():
                continue
            Reminder.objects.create(vehicle=v, kind=kind, due_date=d, reason=f'{label[4:].capitalize()} expires {d:%d/%m/%Y}'[:120], status='sent', sent_at=S.now())
            message_x(None, 'expiry', vehicle=v, expiry=f'{label} {"expired" if d < t else "expires"} on {d:%d/%m/%Y}')
            n += 1
    return n


def recall_vehicles(rc):
    qs = Vehicle.objects.filter(is_active=True)
    if rc.brand_id:
        qs = qs.filter(brand_id=rc.brand_id)
    if rc.model_id:
        qs = qs.filter(model_id=rc.model_id)
    if rc.year_from:
        qs = qs.filter(year__gte=rc.year_from)
    if rc.year_to:
        qs = qs.filter(year__lte=rc.year_to)
    if rc.vin_prefix:
        qs = qs.filter(vin__istartswith=rc.vin_prefix)
    return qs


def run_recall(rc):
    must(rc.is_active, 'The campaign is switched off.')
    must(rc.brand_id or rc.model_id or rc.vin_prefix, 'Choose the make, the model or the VIN start of the campaign.', 'brand')
    n = 0
    for v in recall_vehicles(rc):
        if Reminder.objects.filter(vehicle=v, recall=rc).exists():
            continue
        Reminder.objects.create(vehicle=v, kind='recall', recall=rc, due_date=today(), reason=f'Recall {rc.code}: {rc.title}'[:120], status='sent', sent_at=S.now())
        message_x(None, 'recall', vehicle=v, recall=rc.title)
        n += 1
    return n


def daily():
    out = S._daily_v1051()
    try:
        out['expiry'] = expiry_alerts()
    except Exception:   # noqa: BLE001
        log.exception('expiry')
    return out


# ------------------------------------------------------------------ courtesy cars and tyre storage
@transaction.atomic
def loan_out(job, car, licence='', due_back=None, km=None, fuel='f', user=None):
    must(car is not None and car.is_active, 'Choose the courtesy car.', 'car')
    must(car.status == 'free', f'{car} is not available ({car.get_status_display().lower()}).', 'car')
    must(not LoanOut.objects.filter(job=job, status='out').exists(), 'This job has a courtesy car out already.')
    lo = LoanOut.objects.create(number=S.app().next_number('loan', 'LC'), car=car, job=job, customer=job.customer, licence=(licence or '')[:40], out_at=S.now(),
                                due_back=due_back, km_out=km or car.odometer, fuel_out=fuel or 'f')
    car.status = 'out'
    car.save(update_fields=['status'])
    return lo


@transaction.atomic
def loan_back(lo, km, fuel='f', damage='', fines=D0):
    must(lo.status == 'out', 'The car is back already.')
    km = int(km or lo.km_out)
    must(km >= lo.km_out, f'The odometer back ({km:,}) is less than out ({lo.km_out:,}).', 'km')
    lo.back_at, lo.km_back, lo.fuel_back, lo.damage, lo.fines, lo.status = S.now(), km, fuel or 'f', (damage or '')[:200], r2(fines or 0), 'back'
    lo.days = max(1, (lo.back_at.date() - lo.out_at.date()).days)
    lo.fee = r2(Decimal(st().loan_fee or 0) * lo.days)
    lo.save()
    car = lo.car
    car.status, car.odometer = 'free', km
    car.save(update_fields=['status', 'odometer'])
    job = lo.job
    if job is not None and job.status not in ('ready', 'delivered', 'cancelled'):
        for amt, what in ((lo.fee, f'Courtesy car {car.plate} – {lo.days} day(s)'), (lo.fines, f'Traffic fines / Salik on courtesy car {car.plate}')):
            if amt:
                ln = JobLine(job=job, kind='other', description=what, qty=1, price=amt, payer='customer', status='approved', tax_code='SR' if what.startswith('Courtesy') else 'OS')
                S.price_line(ln)
                ln.save()
        S.totals(job)
    return lo


@transaction.atomic
def tyres_out(ts, job=None):
    must(ts.status == 'stored', 'Handed back already.')
    ts.status, ts.date_out = 'out', today()
    ts.save(update_fields=['status', 'date_out'])
    job = job or Job.objects.filter(vehicle=ts.vehicle, status__in=S.OPEN).first()
    if job is not None and ts.fee and job.status not in ('ready', 'delivered', 'cancelled'):
        ln = JobLine(job=job, kind='other', description=f'Tyre storage {ts.number} ({ts.tyres})'[:255], qty=1, price=ts.fee, payer='customer', status='approved')
        S.price_line(ln)
        ln.save()
        S.totals(job)
    return ts


# ------------------------------------------------------------------ online booking
def free_slots(day):
    """the appointment times of a day: from opening to closing in slots, while fewer bookings than bays are in the slot"""
    s = st()
    o, c = s.open_from or dtime(8, 0), s.open_to or dtime(18, 0)
    step = timedelta(minutes=s.slot_minutes or 30)
    from .models import Bay
    cap = max(1, Bay.objects.filter(is_active=True).count())
    taken = {}
    for a in Appointment.objects.filter(date=day, status__in=('requested', 'confirmed')).exclude(time=None):
        taken[a.time.strftime('%H:%M')] = taken.get(a.time.strftime('%H:%M'), 0) + 1
    out = []
    t = datetime.combine(day, o)
    end = datetime.combine(day, c)
    now_ = timezone.localtime()
    while t + step <= end:
        k = t.strftime('%H:%M')
        if taken.get(k, 0) < cap and (day > now_.date() or t.time() > now_.time()):
            out.append(k)
        t += step
    return out


@transaction.atomic
def book_online(name, phone, plate, emirate, code, car, job_type, day, slot, concern, email=''):
    from ZeoMasters.models import Partner
    s = st()
    must(s.booking_on, 'Online booking is switched off.')
    must((name or '').strip(), 'Enter your name.', 'name')
    digits = ''.join(ch for ch in (phone or '') if ch.isdigit())
    must(len(digits) >= 9, 'Enter your mobile number.', 'phone')
    must((plate or '').strip(), 'Enter the plate number.', 'plate')
    must(day is not None, 'Choose the day.', 'date')
    must(today() <= day <= today() + timedelta(days=s.booking_days or 30), f'Choose a day in the next {s.booking_days or 30} days.', 'date')
    must(slot in free_slots(day), 'That time is taken – choose another.', 'time')
    plate_n = plate.upper().replace(' ', '')
    v = Vehicle.objects.filter(plate=plate_n, plate_code=(code or '').upper()[:6], plate_emirate=emirate or 'DXB').first()
    p = v.customer if v else None
    if p is None:
        p = next((x for x in Partner.objects.filter(Q(mobile__icontains=digits[-9:]) | Q(phone__icontains=digits[-9:]))[:5]), None)
    if p is None:
        p = Partner.objects.create(name=name.strip()[:150], mobile=phone.strip()[:30], email=(email or '').strip()[:120], roles=['customer'])
    if v is None:
        v = Vehicle.objects.create(plate=plate_n, plate_code=(code or '').upper()[:6], plate_emirate=emirate or 'DXB', customer=p, notes=(car or '')[:200],
                                   number=S.app().next_number('vehicle', 'VH'))
    a = Appointment.objects.create(number=S.app().next_number('appointment', 'AP', on=day), date=day, time=datetime.strptime(slot, '%H:%M').time(), customer=p,
                                   phone=phone.strip()[:30], vehicle=v, vehicle_text=(car or '')[:120], job_type=job_type or 'service', concern=(concern or '')[:2000],
                                   source='online', status='requested')
    message_x(None, 'booking', vehicle=v)
    try:
        S.app().tell(S.app().users_with_role('gar_advisor') + S.app().users_with_role('gar_manager'), f'Online booking {a.number}',
                     f'{p} – {v.plate} on {day:%d/%m/%Y} {slot}', 'appointment', a.pk, a.number, f'/main-sidebar/zeo-garage/r/appointment/{a.pk}', summary=f'Confirm {a.number}')
    except Exception:   # noqa: BLE001
        log.exception('tell')
    return a
