"""v1.105.2 – Property for the UAE: the faults and gaps of the 1.105.1 review (A1–A8, B1–B9, C1–C8, D1–D3).

Accounting and VAT
* Every billing record has a VAT treatment (standard 5 %, zero rated, exempt, out of scope) and an emirate (place of supply), so its
  journal lines carry their VAT 201 box. Residential rent is exempt; commercial, serviced and holiday-home rent is standard rated;
  the first sale of a new residential unit (within three years of completion) is zero rated, a later one exempt; commercial sales 5 %.
* Rent instalments are dated on their due dates (the tax point): an instalment due next quarter is not an invoice of today.
  Rent of the company's own units is credited to "Rent received in advance" and released to rent income month by month on a
  straight line over the lease (rent-free days spread), see RentRecognition.
* Rent of a unit managed for its owner is the owner's money: it goes to "Amounts due to owners", and only the management and leasing
  fees (5 % VAT) are company income. The owner payout clears the owner payable, the owner's bills and books the fee and its VAT.
* With ZEO Accounting (ZEO Ledger) as the books, the Property documents post themselves (Settings › Property › Post to ZEO Accounting),
  through the same journals as Accounting integration, so one customer has one balance and the VAT return is complete.
* Vendor purchase orders have a VAT %; the vendor's invoice books input VAT (box 9).

UAE rules: rental index cap and 90-day notice of new terms (Dubai), eviction notice (12 months), Ejari / Tawtheeq / municipality
registration, DLD transfer fee, Oqood / title deed, developer NOC, mortgage and valuation, construction-linked instalments, owners
association (Mollak) budgets per sq ft with a reserve fund, holiday homes (bookings, DET permit, Tourism Dirham), legal cases,
tenant screening and blacklist, utility accounts and clearance before the deposit refund, shared facilities and their bookings.

With the other apps: when the Purchase app is active a Property purchase order is sent to Purchase (approval, receipt, three-way match,
bill in Accounting); Property invoices are Accounting customers' invoices (one balance); cleared cheques go to the Ledger bank account.
"""
import calendar
import logging
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q, Sum
from django.db.models.signals import post_save, pre_save

from zeo.appkit.engine import REGISTRY, Act, AppError, Reg, add_months, call, d, linked, today

from . import app as A
from . import complete as C
from .app import ALL_STAFF, FIN, LEASING, MGR, PAGE, SALES, VIEW, ZERO, app, charge, cur, money, set_unit, when
from .models import (EMIRATES, Agreement, Bill, Booking, Cheque, Commission, Facility, FacilityBooking, Lease, LegalCase, OwnerStatement, Party,
                     PurchaseOrder, Receipt, Refund, Registration, RentRecognition, SaleContract, Unit, UtilityAccount)

log = logging.getLogger(__name__)
R = app.reg
regs = app.regs
EMIRATE_NAMES = dict(EMIRATES)
TREATMENT_LABEL = {'SR': 'Standard rated', 'ZR': 'Zero rated', 'EX': 'Exempt', 'OS': 'Out of scope'}
REG_KIND = {'DU': 'ejari', 'AZ': 'tawtheeq', 'SH': 'sharjah', 'AJ': 'ajman', 'RK': 'rak'}


def feature_on(key):
    try:
        from zeo.appkit import features as FT
        return bool(FT.on(app, key))
    except Exception:   # noqa: BLE001
        return True


def std_rate():
    """the standard VAT rate of the company (0 when it is not VAT registered: the commercial rent rate of Settings › Property)"""
    return Decimal(app.settings().commercial_vat_percent or 0)


def default_emirate():
    try:
        from ZeoLedger.services import settings as ledger_settings
        return getattr(ledger_settings(), 'emirate', '') or 'DU'
    except Exception:   # noqa: BLE001 – no Ledger
        return 'DU'


def emirate_of(unit):
    if unit is not None and unit.building_id and unit.building.emirate:
        return unit.building.emirate
    return default_emirate()


# ------------------------------------------------------------------ A1 the management agreement of a unit
def agreement_for(unit, on=None):
    """the active management agreement that covers the unit: one of its owner's active agreements that lists the unit, or one that
    lists no units at all (then it covers every unit of the owner). None: the unit is not managed for an owner."""
    if unit is None or not unit.owner_id:
        return None
    on = on or today()
    for ag in Agreement.objects.filter(owner_id=unit.owner_id, status='active').order_by('-start', '-id'):
        if ag.start and ag.start > on:
            continue
        if ag.end and ag.end < on:
            continue
        ids = set(ag.units.values_list('pk', flat=True))
        if not ids or unit.pk in ids:
            return ag
    return None


def managed(unit, on=None):
    return agreement_for(unit, on) is not None


_make_bill = A.make_bill


def make_bill3(**kw):
    """A1: the leasing fee is charged only for a unit the owner's agreement covers (it was charged for every unit of the owner);
    B5: with 5 % VAT when the agreement says so."""
    ch = kw.get('ch')
    if ch is not None and kw.get('owner') is not None and kw.get('source') == 'lease' and (ch.code == 'LEASING_FEE' or str(kw.get('desc') or '').startswith('Leasing fee')):
        ag = agreement_for(kw.get('unit'))
        if ag is None or not ag.leasing_fee:
            return None
        kw['amount'] = ag.leasing_fee
        kw['vat_percent'] = std_rate() if ag.fee_vat else ZERO
    return _make_bill(**kw)


A.make_bill = C.make_bill = make_bill3


def unit_use(u):
    if u is None:
        return 'residential'
    if u.vat_use:
        return u.vat_use
    if u.holiday_home:
        return 'serviced'
    return 'commercial' if (u.unit_type_id and u.unit_type.category == 'commercial') else 'residential'


def is_commercial3(u):
    """commercial, serviced / hotel apartments and holiday homes carry 5 % on the rent (the residential exemption does not apply)"""
    return unit_use(u) in ('commercial', 'serviced')


A.is_commercial = is_commercial3


# ------------------------------------------------------------------ B3, B4 VAT treatment of a billing record
def sale_treatment(sale, unit):
    if sale is not None and sale.vat_treatment:
        return sale.vat_treatment
    use = unit_use(unit)
    if use in ('commercial', 'serviced'):
        return 'SR'
    if use == 'land':
        return 'EX'
    # residential: the first supply within three years of completion is zero rated (off-plan included), a later supply exempt
    earlier = SaleContract.objects.filter(unit=unit, status__in=('signed', 'completed', 'handed_over')).exclude(pk=getattr(sale, 'pk', None))
    if earlier.exists():
        return 'EX'
    on = (sale.signed_on if sale is not None and sale.signed_on else None) or today()
    if unit is not None and unit.completed_on and on > add_months(unit.completed_on, 36):
        return 'EX'
    return 'ZR'


def treatment(b):
    if b.vat_treatment:
        return b.vat_treatment
    ck = b.charge.kind
    if ck in ('deposit', 'government'):
        return 'OS'
    if ck == 'sale':
        return sale_treatment(b.sale, b.unit)
    if b.vat and b.vat > 0:
        return 'SR'
    if ck in ('rent', 'service', 'utility', 'maintenance') and b.unit_id:
        use = unit_use(b.unit)
        return 'EX' if use in ('residential', 'land') else 'OS'
    return 'OS'


def on_bill_save(sender, instance, **kw):
    b = instance
    if b.pk is None:
        if not b.emirate:
            b.emirate = emirate_of(b.unit) if b.unit_id else default_emirate()
        if b.charge_id:
            if b.charge.kind == 'sale' and not b.vat and b.amount and not b.is_credit:   # B4 a commercial sale carries 5 %
                tr = sale_treatment(b.sale, b.unit)
                if tr == 'SR' and std_rate():
                    b.vat = money(b.amount * std_rate() / 100)
                    b.total = b.amount + b.vat
            if not b.vat_treatment:
                b.vat_treatment = treatment(b)
            # B1 a scheduled instalment is a tax invoice of its due date, not of the day the lease was activated
            # v1.107.2 (QA 12/16) "today" of sample data is the business day of its row: a demo lease activated in March 2025 dated its
            # instalments due before the day the data was made on that day (Dec 2026), after the receipts of them – tenant receivable
            # went negative over the demo months. A real activation is unchanged (no business day).
            from zeo.tz import business_day
            ref = business_day() or today()
            if b.source in ('lease', 'sale', 'recurring', 'service') and b.charge.kind not in ('deposit', 'government') and b.due_date \
                    and b.status in ('issued', 'part_paid', 'paid') and b.due_date > ref:
                b.invoice_date = b.due_date


pre_save.connect(on_bill_save, sender=Bill, dispatch_uid='prop_uae_bill')


def bill_tax_info(b):
    """what the tax invoice prints (A7)"""
    tr = b.vat_treatment or treatment(b)
    rate = (b.vat / b.amount * 100) if b.amount and b.vat else Decimal(0)
    who = b.party or b.owner
    trn = ''
    if b.party_id:
        trn = b.party.trn or (b.party.partner.tax_id if b.party.partner_id else '')
    elif b.owner_id:
        trn = b.owner.tax_id or (b.owner.partner.tax_id if b.owner.partner_id else '')
    em = b.emirate or (emirate_of(b.unit) if b.unit_id else '')
    return {'taxable': bool(b.vat) or tr in ('SR', 'ZR'), 'treatment': tr, 'treatment_label': TREATMENT_LABEL.get(tr, tr), 'rate': rate.quantize(Decimal('0.01'), rounding='ROUND_HALF_UP').normalize() if rate else 0,
            'recipient_trn': trn, 'supply_date': b.period_from or b.invoice_date or b.due_date, 'emirate_name': EMIRATE_NAMES.get(em, em), 'currency': cur(),
            'who': who.name if who else ''}


# ------------------------------------------------------------------ B1, B7 rent earned month by month (straight line)
def _since():
    s = app.settings()
    v = (s.ledger_accounts or {}).get('since')
    if not v:
        v = str(today())
        s.ledger_accounts = {**(s.ledger_accounts or {}), 'since': v}
        s.save(update_fields=['ledger_accounts'])
    return date.fromisoformat(v)


def recognises(lease):
    """the rent of this lease goes to rent received in advance and is earned month by month: the company's own unit, the setting on,
    and a lease of this version (older leases were posted straight to rent income)"""
    s = app.settings()
    if not s.recognise_monthly or not lease.unit_id or managed(lease.unit, lease.start):
        return False
    return bool(lease.created_at and lease.created_at.date() >= _since())


def lease_rent(lease):
    qs = lease.bills.filter(charge__kind='rent').exclude(status__in=('void', 'draft'))
    inv = qs.filter(is_credit=False).aggregate(s=Sum('amount'))['s'] or ZERO
    crd = qs.filter(is_credit=True).aggregate(s=Sum('amount'))['s'] or ZERO
    return money(inv - crd)


def run_recognition(on=None):
    """one RentRecognition per lease and finished month: rent of the lease × days of the month in the lease ÷ days of the lease; the
    last month takes what is left (so a voided or credited instalment, or an early end, is corrected there)"""
    on = on or today()
    made = 0
    for lease in Lease.objects.filter(status__in=('active', 'notice', 'ended', 'renewed', 'terminated', 'amended')).select_related('unit'):
        if not recognises(lease):
            continue
        start = lease.start
        end = min(lease.end, lease.move_out_on) if lease.move_out_on else lease.end
        if lease.status == 'amended':
            nxt = Lease.objects.filter(previous=lease, change='amendment').order_by('start').first()
            if nxt:
                end = min(end, nxt.start - timedelta(days=1))
        if not end or end < start:
            continue
        total = lease_rent(lease)
        days = (end - start).days + 1
        m = date(start.year, start.month, 1)
        done = {r.month: r for r in lease.recognitions.all()}
        while m <= end:
            last = calendar.monthrange(m.year, m.month)[1]
            m_end = date(m.year, m.month, last)
            if min(m_end, end) > on:   # the month is not over yet
                break
            if m not in done:
                d0, d1 = max(start, m), min(end, m_end)
                n = (d1 - d0).days + 1
                is_last = d1 == end
                earned = sum((r.amount for r in done.values()), ZERO)
                amt = money(total - earned) if is_last else money(total * n / days)
                if amt:
                    done[m] = RentRecognition.objects.create(lease=lease, month=m, days=n, amount=amt)
                    made += 1
            m = add_months(m, 1)
    return made


# ------------------------------------------------------------------ the documents for Accounting (hook accounting_items)
_items = C.h_accounting_items


def _partner(x):
    return x.partner_id if x is not None else None


def h_accounting_items3(kind, since=None):
    t = since or (today() - timedelta(days=90))
    if kind == 'bills':
        out = []
        qs = Bill.objects.filter(status__in=('issued', 'part_paid', 'paid')).filter(Q(invoice_date__gte=t) | Q(invoice_date__isnull=True, created_at__date__gte=t)) \
            .exclude(invoice_date__gt=today()).select_related('party__partner', 'owner__partner', 'charge', 'unit__building__owner', 'lease', 'unit__unit_type')
        for b in qs:
            mg = b.party_id is not None and b.unit_id is not None and b.charge.kind in ('rent', 'service', 'utility') and managed(b.unit, b.period_from or b.due_date)
            ow = b.unit.owner if (mg and b.unit.owner_id) else None
            out.append({'id': b.pk, 'number': b.number, 'date': b.invoice_date or (b.created_at.date() if b.created_at else b.due_date), 'due': b.due_date,
                        'party': b.party.name if b.party_id else (b.owner.name if b.owner_id else ''), 'party_kind': 'party' if b.party_id else 'owner',
                        'amount': float(b.amount), 'vat': float(b.vat), 'total': float(b.total), 'credit': b.is_credit, 'charge': b.charge.name, 'charge_kind': b.charge.kind,
                        'unit': b.unit.label if b.unit_id else '', 'building': b.unit.building.name if b.unit_id else '', 'branch': b.branch_id, 'external_ref': b.external_ref,
                        'status': b.external_status, 'description': b.description, 'partner_id': _partner(b.party) if b.party_id else _partner(b.owner),
                        'treatment': b.vat_treatment or treatment(b), 'emirate': b.emirate or (emirate_of(b.unit) if b.unit_id else default_emirate()),
                        'managed': mg, 'owner': ow.name if ow else '', 'owner_partner_id': _partner(ow),
                        'advance': (not mg) and b.charge.kind == 'rent' and b.lease_id is not None and recognises(b.lease)})
        return out
    if kind == 'recognitions':
        return [{'key': f'S{r.lease_id}-{r.month:%Y%m}', 'id': r.pk, 'date': date(r.month.year, r.month.month, calendar.monthrange(r.month.year, r.month.month)[1]),
                 'month': r.month, 'lease': r.lease.number, 'party': r.lease.party.name, 'unit': r.lease.unit.label, 'amount': float(r.amount), 'branch': r.lease.branch_id}
                for r in RentRecognition.objects.filter(month__gte=date(t.year, t.month, 1)).select_related('lease__party', 'lease__unit')]
    if kind == 'receipts':
        s = app.settings()
        bank = ledger_bank_code(s)
        out = _items(kind, since)
        for x in out:
            r = Receipt.objects.filter(pk=x['id']).only('owner_id', 'party_id', 'method').first()
            x['owner'] = bool(r and r.owner_id and not r.party_id)
            if bank and x['method'] in ('cheque', 'transfer', 'direct_debit'):
                x['bank_account'] = bank
        return out
    if kind == 'payouts':
        out = []
        for s in OwnerStatement.objects.filter(status__in=('issued', 'paid'), period_to__gte=t).select_related('owner__partner', 'building'):
            out.append({'id': s.pk, 'number': s.number, 'date': s.paid_on or s.period_to, 'owner': s.owner.name, 'net': float(s.net), 'collected': float(s.collected),
                        'fees': float(s.fees), 'fee_vat': float(s.fee_vat or 0), 'owner_bills': float(s.expenses + s.other_fees), 'contributions': float(s.contributions),
                        'expenses': float(s.expenses), 'external_ref': s.external_ref, 'partner_id': _partner(s.owner),
                        'emirate': s.building.emirate if s.building_id and s.building.emirate else default_emirate(), 'paid': s.status == 'paid'})
        return out
    if kind == 'vendor_bills':
        out = []
        for p in PurchaseOrder.objects.filter(status__in=('invoiced', 'paid'), purchase_order_id__isnull=True).select_related('vendor'):
            gross = p.invoice_amount if p.invoice_amount is not None else p.total
            vat = p.invoice_vat if p.invoice_vat is not None else (money(gross * p.vat_percent / (100 + p.vat_percent)) if p.vat_percent else ZERO)
            out.append({'id': p.pk, 'number': p.number, 'date': p.invoice_date or p.ordered_on, 'vendor': p.vendor.name, 'invoice_no': p.invoice_no, 'amount': float(gross),
                        'vat': float(vat), 'external_ref': p.external_ref, 'description': p.description, 'partner_id': p.vendor.partner_id})
        return out
    return _items(kind, since)


_posted = C.h_accounting_posted


def h_accounting_posted3(kind, pk, ref, status='posted', paid=False):
    if kind == 'recognitions':
        RentRecognition.objects.filter(pk=pk).update(entry_number=ref if status != 'not_sent' else '')
        return True
    return _posted(kind, pk, ref, status=status, paid=paid)


C.h_accounting_items, C.h_accounting_posted = h_accounting_items3, h_accounting_posted3
app.hooks.update({'accounting_items': h_accounting_items3, 'accounting_posted': h_accounting_posted3})


# ------------------------------------------------------------------ B8 posting to ZEO Accounting (ZEO Ledger) by itself
def ledger_books():
    """ZEO Accounting keeps this company's books and Property posts to it (Settings › Property › Post to ZEO Accounting)"""
    try:
        from ZeoApps.services import is_active
        return 'ZeoLedger' in REGISTRY and is_active('accounting') and bool(app.settings().ledger_posting)
    except Exception:   # noqa: BLE001
        return False


def ledger_bank_code(s=None):
    s = s or app.settings()
    if not s.ledger_bank_journal:
        return ''
    try:
        from ZeoLedger.models import Journal
        j = Journal.objects.filter(pk=s.ledger_bank_journal).select_related('account').first()
        return j.account.code if j and j.account_id else ''
    except Exception:   # noqa: BLE001
        return ''


GROUP_OF = {'receivable': 'receivable', 'receivable_owner': 'current_asset', 'vat_input': 'current_asset', 'vat_output': 'tax', 'bank': 'bank', 'cash': 'cash',
            'card': 'bank', 'commission_expense': 'expense', 'maintenance_expense': 'expense'}


def ensure_ledger_accounts():
    """A6: the accounts Property posts to exist in the Ledger chart (the defaults of the real-estate chart, or the mapped ones)"""
    from ZeoAccounting.services import PROPERTY_ACCOUNTS, PropBuilder
    from ZeoLedger.models import GLAccount
    b = PropBuilder('prop_bill', 0, '', today(), '')
    for key, label, side, default, group in PROPERTY_ACCOUNTS:
        code, _lvl = b.acct(key)
        if not code or '{' in code or GLAccount.objects.filter(code=code).exists():
            continue
        g = GROUP_OF.get(key) or ('revenue' if key.startswith('income_') else ('current_liability' if side == 'credit' else 'current_asset'))
        kw = {'control': 'receivable'} if key == 'receivable' and hasattr(GLAccount, 'control') else {}
        GLAccount.objects.create(code=code[:20], name=label[:150], group=g, **kw)


def _done_ids(source):
    from ZeoAccounting.models import JournalBatch
    return set(JournalBatch.objects.filter(source=source, status__in=('posted', 'exported', 'posting')).values_list('source_id', flat=True))


def _post_one(source, pk, user=None):
    from ZeoAccounting.services import Refused, build_property
    from ZeoLedger import services as LS
    try:
        with transaction.atomic():
            b = build_property(source, pk, user)
            if b.status != 'ready':
                return False
            LS.import_outbox(b, user)
        return True
    except (Refused, LS.LedgerError) as e:
        log.info('Property %s %s not posted: %s', source, pk, getattr(e, 'message', e))
    except Exception:   # noqa: BLE001 – never block the Property work; the journal waits in Accounting integration
        log.exception('Property %s %s not posted', source, pk)
    return False


def post_pending(user=None, kinds=None):
    """post the Property documents of this version that are not in the Ledger yet: invoices and credit notes (on their invoice date),
    receipts, refunds, owner payouts, commissions, vendor bills and the rent earned. Returns {kind: posted}."""
    if not ledger_books():
        return {}
    since = _since()
    try:
        ensure_ledger_accounts()
    except Exception:   # noqa: BLE001
        log.exception('Property accounts in the Ledger')
    out = {}
    kinds = kinds or ('bills', 'receipts', 'refunds', 'payouts', 'commissions', 'vendor_bills', 'recognitions')
    plan = {'bills': ('prop_bill', lambda: Bill.objects.filter(status__in=('issued', 'part_paid', 'paid'), invoice_date__gte=since, invoice_date__lte=today())
                      .exclude(external_status='posted').values_list('pk', flat=True)),
            # v1.106.13 (QA 5/16 – balances): also a receipt dated before posting to the Ledger started when it pays a billing record
            # that IS in the Ledger. Those receipts were never tried – the bills were posted (whatever their date) but the money received
            # on them was not: 10 receipts (27,090) of the demo company were missing, the tenant receivable too high, the bank too low
            'receipts': ('prop_receipt', lambda: Receipt.objects.filter(status='posted', received_on__lte=today()).exclude(method='credit')
                         .filter(Q(received_on__gte=since) | Q(allocations__bill__external_status='posted')).distinct().values_list('pk', flat=True)),
            'refunds': ('prop_receipt', lambda: [f'R{x}' for x in Refund.objects.filter(status='paid', paid_on__gte=since).values_list('pk', flat=True)]),
            'payouts': ('prop_payout', lambda: OwnerStatement.objects.filter(status='paid', paid_on__gte=since).values_list('pk', flat=True)),
            'commissions': ('prop_commission', lambda: Commission.objects.filter(status__in=('approved', 'paid'), created_at__date__gte=since).values_list('pk', flat=True)),
            'vendor_bills': ('prop_vendor', lambda: PurchaseOrder.objects.filter(status__in=('invoiced', 'paid'), purchase_order_id__isnull=True,
                                                                                 invoice_date__gte=since).values_list('pk', flat=True)),
            'recognitions': ('prop_bill', lambda: [f'S{lid}-{m:%Y%m}' for lid, m in RentRecognition.objects.filter(entry_number='').values_list('lease_id', 'month')])}
    for k in kinds:
        source, ids = plan[k]
        done = _done_ids(source)
        n = 0
        for pk in list(ids())[:500]:
            if str(pk) in done:
                continue
            n += _post_one(source, pk, user)
        out[k] = n
    return out


_queued = set()


def queue_post(kind):
    """after the work of the request is saved: post what is waiting of this kind (once per transaction)"""
    if not ledger_books():
        return
    from django.db import connection
    key = (connection.schema_name, kind)
    if key in _queued:
        return
    _queued.add(key)

    def go():
        _queued.discard(key)
        try:
            post_pending(kinds=(kind,))
        except Exception:   # noqa: BLE001
            log.exception('Property posting %s', kind)
    transaction.on_commit(go)


def _watch(model, kind, ok):
    def handler(sender, instance, **kw):
        try:
            if ok(instance):
                queue_post(kind)
        except Exception:   # noqa: BLE001
            log.exception('Property watch %s', kind)
    post_save.connect(handler, sender=model, weak=False, dispatch_uid=f'prop_uae_post_{kind}')


_watch(Bill, 'bills', lambda o: o.status in ('issued', 'part_paid', 'paid') and o.external_status != 'posted' and (o.invoice_date or today()) <= today())
_watch(Receipt, 'receipts', lambda o: o.status == 'posted')
_watch(Refund, 'refunds', lambda o: o.status == 'paid')
_watch(OwnerStatement, 'payouts', lambda o: o.status == 'paid')
_watch(Commission, 'commissions', lambda o: o.status in ('approved', 'paid'))
_watch(PurchaseOrder, 'vendor_bills', lambda o: o.status in ('invoiced', 'paid') and not o.purchase_order_id)


def reverse_posted(source, source_id, user=None):
    """a posted Property document that is cancelled (a voided billing record, a voided receipt): its Ledger entry is reversed"""
    if not ledger_books():
        return None
    from ZeoAccounting.models import JournalBatch
    from ZeoAccounting.services import reverse
    from ZeoLedger import services as LS
    b = JournalBatch.objects.filter(source=source, source_id=str(source_id), status='posted').order_by('-id').first()
    if b is None:
        return None
    r = reverse(b, user, today())
    LS.import_outbox(r, user)
    return r


for a in regs['bill'].actions:
    if a.name == 'void':
        _void = a.run

        def a_bill_void3(o, request, f, _r=_void):
            out = _r(o, request, f)
            try:
                reverse_posted('prop_bill', o.pk, request.user)
            except Exception as e:   # noqa: BLE001
                log.exception('reverse bill %s', o.pk)
                raise AppError(f'Voided, but its entry in Accounting was not reversed: {getattr(e, "message", e)}')
            return out
        a.run = a_bill_void3
for a in regs['receipt'].actions:
    if a.name == 'void':
        _rvoid = a.run

        def a_receipt_void3(o, request, f, _r=_rvoid):
            out = _r(o, request, f)
            try:
                reverse_posted('prop_receipt', o.pk, request.user)
            except Exception:   # noqa: BLE001
                log.exception('reverse receipt %s', o.pk)
            return out
        a.run = a_receipt_void3


# ------------------------------------------------------------------ B2, B5 owner statement: management fee with VAT
_build_statement = C.build_statement2


def build_statement3(o):
    _build_statement(o)
    ag = o.owner.agreements.filter(status='active').order_by('-start').first()
    # B2 only the units the owner's agreement covers are collected for the owner: the rent of another unit of the owner is not booked
    # as the owner's money (it was paid out on the statement although Accounting had it as company income)
    from .models import Allocation
    units = Unit.objects.filter(owner=o.owner)
    if o.building_id:
        units = units.filter(building=o.building)
    out_units = [u for u in units if not managed(u, o.period_to)]
    if out_units:
        labels = {u.label for u in out_units}
        gone = Allocation.objects.filter(receipt__status='posted', receipt__received_on__range=(o.period_from, o.period_to), bill__unit__in=out_units,
                                         bill__charge__kind__in=('rent', 'service', 'utility', 'fee'), bill__is_credit=False).exclude(receipt__method='credit') \
            .aggregate(s=Sum('amount'))['s'] or ZERO
        if gone:
            pct = ag.fee_percent if ag else ZERO
            o.collected = money(o.collected - gone)
            o.fees = money(o.collected * pct / 100)
            o.lines = [x for x in (o.lines or []) if not (x.get('unit') in labels and x.get('amount', 0) > 0)]
            o.lines = [dict(x, amount=-float(o.fees)) if str(x.get('text', '')).startswith('Management fee') else x for x in o.lines]
    fv = money(o.fees * std_rate() / 100) if (ag is not None and ag.fee_vat and o.fees) else ZERO
    o.fee_vat = fv
    if fv:
        o.lines = list(o.lines or []) + [{'date': d(o.period_to), 'unit': '', 'text': f'VAT {std_rate():g}% on the management fee', 'amount': -float(fv)}]
    o.net = o.collected + o.contributions - o.fees - fv - o.expenses - o.other_fees


C.build_statement2 = A.build_statement = build_statement3


# ------------------------------------------------------------------ A2, A3 move-out: on or after the date; the deposit applied
def held_deposit(lease):
    """the security deposit still held for the lease (renewals keep the deposit of the first lease): paid − applied − refunded"""
    chain, x = [], lease
    while x is not None and len(chain) < 20:
        chain.append(x.pk)
        x = x.previous
    paid = Bill.objects.filter(lease_id__in=chain, charge__kind='deposit', is_credit=False).exclude(status='void').aggregate(s=Sum('paid'))['s'] or ZERO
    applied = Receipt.objects.filter(method='deposit', status='posted', allocations__bill__lease_id__in=chain).distinct().aggregate(s=Sum('amount'))['s'] or ZERO
    refunded = Refund.objects.filter(lease_id__in=chain, kind='deposit').exclude(status__in=('rejected', 'cancelled')).aggregate(s=Sum('amount'))['s'] or ZERO
    return money(paid - applied - refunded)


def a_mo_settle3(o, request, f):
    lease = o.lease
    s = app.settings()
    if o.status == 'settled':
        raise AppError('This move-out is settled already.')
    if o.move_out_on and o.move_out_on > today():
        raise AppError(f'The tenant moves out on {d(o.move_out_on)}. The deposit is settled on or after that day; for an earlier end, change the '
                       'move-out date first (early termination).', 'move_out_on')
    if o.approval == 'needed':
        raise AppError('The deductions need the manager\'s approval first.')
    if s.utility_clearance:
        open_ = UtilityAccount.objects.filter(Q(lease=lease) | Q(unit=lease.unit, party=lease.party), holder='tenant').exclude(status='closed')
        if open_.exists() and not f.b('force'):
            raise AppError('The tenant\'s utility accounts are not cleared: ' + ', '.join(f'{u.get_provider_display()} {u.account_no}' for u in open_[:5]) +
                           '. Record the final bill and clearance on the utility account, or tick "Settle without the utility clearance".', 'force')
    held = held_deposit(lease)
    o.keys_returned = f.b('keys_returned') or o.keys_returned
    # bills after the move-out are void (unpaid ones); deductions are always billed
    for b in lease.bills.filter(status='issued', paid=0, period_from__gt=o.move_out_on):
        b.status = 'void'
        b.save(update_fields=['status'])
        try:
            reverse_posted('prop_bill', b.pk, request.user)
        except Exception:   # noqa: BLE001
            log.exception('reverse bill %s', b.pk)
    if o.deductions and o.deductions > 0:
        make_bill3(party=lease.party, unit=lease.unit, lease=lease, ch=charge('fee', 'MOVEOUT_DEDUCTION'), amount=o.deductions, due=today(),
                   desc=f'Move-out deductions {o.number}', source='moveout', vat_percent=ZERO)
    due = list(lease.bills.filter(party=lease.party, owner__isnull=True, status__in=('issued', 'part_paid'), due_date__lte=max(o.move_out_on, today()),
                                  charge__kind__in=('rent', 'service', 'utility', 'maintenance', 'fee')).order_by('due_date', 'id'))
    owed = money(sum((b.balance for b in due), ZERO))
    unpaid = money(owed - (o.deductions or ZERO)) if o.deductions else owed
    apply = min(held, owed)
    if apply > 0:
        r = Receipt.objects.create(number=app.next_number('receipt', 'PRC'), party=lease.party, received_on=today(), amount=apply, method='deposit',
                                   reference=f'Security deposit applied – move-out {o.number}')
        A.post_receipt(r, request.user, [b.pk for b in due])
    o.unpaid = max(ZERO, unpaid)
    o.refund = money(held - apply)
    o.status, o.settled_on = 'settled', today()
    o.save()
    lease.status, lease.move_out_on = 'ended', o.move_out_on
    lease.save(update_fields=['status', 'move_out_on'])
    for c in lease.cheques.filter(status='received', cheque_date__gt=o.move_out_on):
        c.status = 'returned'
        c.save(update_fields=['status'])
    for g in lease.registrations.filter(status__in=('registered', 'submitted', 'draft')):   # C2 the Ejari / Tawtheeq is cancelled at move-out
        g.status, g.cancelled_on = 'cancelled', o.move_out_on
        g.save(update_fields=['status', 'cancelled_on'])
        app.event('registration', g.pk, f'Cancelled – move-out {o.number}', request.user)
    if linked(app, 'ZeoMaintenance'):
        set_unit(lease.unit, 'maintenance', f'move-out {o.number}: unit-ready works', request.user)
        call(app, 'ZeoMaintenance', 'inspection', kind='unit_ready', unit_id=lease.unit_id, lease_id=None, date=today(), ref=f'Move-out {o.number}',
             note='Make the unit ready for the next tenant')
    else:
        set_unit(lease.unit, 'available', f'move-out {o.number}', request.user)
    if o.refund > 0:
        C.make_refund(lease.party, 'deposit', o.refund, f'Deposit refund – move-out {o.number}', request.user, lease=lease, moveout=o)
    Unit.objects.filter(pk=lease.unit_id).update(next_available=None)
    left = money(owed - apply)
    app.event('moveout', o.pk, f'Settled – deposit held {cur()} {held}, applied {apply}, refund {o.refund}, still owed {left}', request.user)
    C.tell_party(lease.party, 'moveout', f'Move-out {o.number} settled', f'Dear {lease.party.name},\n\nYour deposit settlement: deposit {cur()} {held}, deductions {o.deductions}, '
                 f'unpaid bills {o.unpaid}, applied from the deposit {apply}, refund {o.refund}' + (f', still to pay {left}' if left > 0 else '') + '. The deposit statement is in the portal.\n',
                 {'amount': str(o.refund), 'number': o.number}, 'moveout', o.pk, o.number, PAGE + f'r/moveout/{o.pk}')
    return {'message': f'Deposit settled: {cur()} {apply} applied to the bills, refund {cur()} {o.refund}' + (f', the tenant still owes {cur()} {left}.' if left > 0 else '.')}


for a in regs['moveout'].actions:
    if a.name == 'settle':
        a.run = a_mo_settle3
        a.fields = tuple(a.fields or ()) + (('force', 'Settle without the utility clearance', 'bool', False),)


# ------------------------------------------------------------------ A4 a post-dated cheque is not banked before its date
def _cheque_date_check(o, on, what):
    if o.cheque_date and on < o.cheque_date:
        raise AppError(f'Cheque {o.cheque_no} is dated {d(o.cheque_date)} – it cannot be {what} on {d(on)}, before its date.', 'cheque_date')


for a in regs['cheque'].actions:
    if a.name in ('deposit', 'clear'):
        _cr = a.run

        def a_cheque3(o, request, f, _r=_cr, _n=a.name):
            on = f.dt('deposited_on' if _n == 'deposit' else 'cleared_on') or today()
            _cheque_date_check(o, on, 'deposited' if _n == 'deposit' else 'cleared')
            if _n == 'clear' and o.deposited_on and on < o.deposited_on:
                raise AppError(f'The cheque was deposited on {d(o.deposited_on)} – it clears on or after that day.', 'cleared_on')
            return _r(o, request, f)
        a.run = a_cheque3
for a in regs['slip'].actions:
    if a.name == 'add':
        _sa = a.run

        def a_slip_add3(o, request, f, _r=_sa):
            on = o.deposited_on or today()
            early = list(Cheque.objects.filter(pk__in=f.ids('cheques'), status='received', cheque_date__gt=on))
            if early:
                raise AppError('Not yet due on the slip date ' + d(on) + ': ' + ', '.join(f'{c.cheque_no} ({d(c.cheque_date)})' for c in early[:8]) + '.', 'cheques')
            return _r(o, request, f)
        a.run = a_slip_add3


# ------------------------------------------------------------------ C1 rent increase (Dubai rental index) and notices; C6 blacklist
INDEX_STEPS = ((Decimal(10), Decimal(0)), (Decimal(20), Decimal(5)), (Decimal(30), Decimal(10)), (Decimal(40), Decimal(15)))


def allowed_increase(current, index_rent):
    """Decree 43 of 2013 (Dubai): up to 10 % below the average rent of the index → no increase; 11–20 % → 5 %; 21–30 % → 10 %;
    31–40 % → 15 %; more than 40 % → 20 %"""
    if not index_rent or not current or current >= index_rent:
        return Decimal(0)
    gap = (index_rent - current) / index_rent * 100
    for top, pct in INDEX_STEPS:
        if gap <= top:
            return pct
    return Decimal(20)


def renewal_check(o, new_rent, notice_on, request=None):
    s = app.settings()
    if C.country() != 'AE':
        return
    if new_rent and o.annual_rent and new_rent != o.annual_rent:
        days = s.terms_notice_days or 90
        sent = notice_on or o.terms_notice_on
        if not sent or (o.end - sent).days < days:
            raise AppError(f'The rent changes from {cur()} {o.annual_rent} to {new_rent}: the tenant must be told of new terms at least {days} days before the lease '
                           f'ends (Law 26 of 2007, Art. 14) – on or before {d(o.end - timedelta(days=days))}. Enter the date the notice was sent.', 'terms_notice_on')
    if s.rent_cap_rule == 'dubai' and new_rent and o.annual_rent and new_rent > o.annual_rent:
        idx = o.index_rent
        if not idx:
            raise AppError('Enter the average rent of the RERA rental index for this unit (index rent) – the increase is capped by it.', 'index_rent')
        pct = allowed_increase(o.annual_rent, idx)
        cap = money(o.annual_rent * (1 + pct / 100))
        if new_rent > cap:
            raise AppError(f'The rental index allows {pct:g} % at most (rent {cur()} {o.annual_rent}, index {idx}): the new rent can be up to {cap}.', 'annual_rent')
        o.allowed_increase = pct
        o.save(update_fields=['allowed_increase'])


for a in regs['lease'].actions:
    if a.name == 'renew':
        _rn = a.run

        def a_lease_renew3(o, request, f, _r=_rn):
            if f.dt('terms_notice_on'):
                o.terms_notice_on = f.dt('terms_notice_on')
                o.save(update_fields=['terms_notice_on'])
            if f.n('index_rent'):
                o.index_rent = f.n('index_rent')
                o.save(update_fields=['index_rent'])
            new = f.n('annual_rent') or (money(o.annual_rent * (1 + o.escalation_percent / 100)) if o.escalation_percent else o.annual_rent)
            renewal_check(o, new, o.terms_notice_on, request)
            return _r(o, request, f)
        a.run = a_lease_renew3
        a.fields = tuple(a.fields or ()) + (('terms_notice_on', 'Notice of the new terms sent on', 'date', False),
                                            ('index_rent', 'Average rent of the rental index', 'decimal', False))
    if a.name == 'activate':
        _act = a.run

        def a_lease_activate3(o, request, f, _r=_act):
            s = app.settings()
            if s.block_blacklisted and o.party.blacklisted:
                raise AppError(f'{o.party.name} is blacklisted ({o.party.blacklist_reason or "no reason given"}) – no new lease.', 'party')
            out = _r(o, request, f)
            o.refresh_from_db()
            if C.country() == 'AE' and o.status == 'active' and feature_on('registrations') and not o.registrations.exclude(status='cancelled').exists():
                em = emirate_of(o.unit)
                g = Registration.objects.create(number=app.next_number('registration', 'REG'), lease=o, branch_id=o.branch_id, kind=REG_KIND.get(em, 'other'),
                                                expires_on=o.end, reg_no=o.registration_ref or '', status='registered' if o.registration_ref else 'draft',
                                                registered_on=today() if o.registration_ref else None)
                app.event('registration', g.pk, f'Made for lease {o.number}', request.user)
            return out
        a.run = a_lease_activate3


def a_lease_eviction(o, request, f):
    s = app.settings()
    on = f.dt('on') or today()
    o.eviction_notice_on, o.eviction_reason = on, f.s('reason')
    o.save(update_fields=['eviction_notice_on', 'eviction_reason'])
    ends = add_months(on, s.eviction_notice_months or 12)
    if not feature_on('legal'):
        app.event('lease', o.pk, f'Eviction notice served {d(on)} ({o.eviction_reason}); it ends {d(ends)}', request.user)
        return {'message': f'Eviction notice recorded: it ends on {d(ends)} ({s.eviction_notice_months or 12} months).'}
    case = LegalCase.objects.create(number=app.next_number('legal_case', 'LGL'), kind='eviction', party=o.party, lease=o, branch_id=o.branch_id, reason=o.eviction_reason,
                                    notice_served_on=on, notice_effective_on=ends, status='notice', authority=f.s('authority') or 'Notary public / registered mail')
    app.event('lease', o.pk, f'Eviction notice served {d(on)} ({o.eviction_reason}); it ends {d(ends)} – case {case.number}', request.user)
    return {'message': f'Eviction notice recorded: it ends on {d(ends)} ({s.eviction_notice_months or 12} months). Case {case.number}.'}


regs['lease'].actions.append(Act('eviction', 'Eviction notice', a_lease_eviction, when(('active', 'notice'), *MGR), style='danger',
                                 fields=(('on', 'Served on (notarised / registered mail)', 'date', True),
                                         ('reason', 'Reason (sale, own use, demolition, renovation …)', 'text', True), ('authority', 'Served through', 'text', False))))
regs['lease'].form = tuple(regs['lease'].form) + tuple(x for x in ('index_rent', 'terms_notice_on') if x not in regs['lease'].form)
regs['lease'].info = tuple(regs['lease'].info or ()) + ('allowed_increase', 'eviction_notice_on', 'eviction_reason')
regs['lease'].children = tuple(regs['lease'].children or ()) + (('Registrations', 'registration', 'lease'), ('Rent earned', 'rent_earned', 'lease'),
                                                                ('Utility accounts', 'utility_account', 'lease'), ('Legal cases', 'legal_case', 'lease'))
_lease_check = regs['lease'].check


def lease_check3(o, request, old):
    if app.settings().block_blacklisted and o.party_id and o.party.blacklisted and (old is None or old.party_id != o.party_id):
        raise AppError(f'{o.party.name} is blacklisted – no new lease ({o.party.blacklist_reason or "no reason given"}).', 'party')
    return _lease_check(o, request, old) if _lease_check else None


regs['lease'].check = lease_check3
_sale_check = regs['sale'].check


def sale_check3(o, request, old):
    if app.settings().block_blacklisted and o.party_id and o.party.blacklisted and (old is None or old.party_id != o.party_id):
        raise AppError(f'{o.party.name} is blacklisted – no new sale ({o.party.blacklist_reason or "no reason given"}).', 'party')
    if o.dld_fee_percent is None:
        o.dld_fee_percent = app.settings().dld_fee_percent
    return _sale_check(o, request, old) if _sale_check else None


regs['sale'].check = sale_check3


# ------------------------------------------------------------------ C3 sales and off-plan: DLD fee, Oqood, NOC, mortgage, construction-linked instalments
def gov_charge(code, name):
    from .models import ChargeType
    ch = ChargeType.objects.filter(code=code).first()
    if ch is None:
        # v1.107.2 (50-user test): two leases registered at the same moment – the second stopped with 'Code "RAK_FEE" exists already'
        from django.db import IntegrityError, transaction
        try:
            with transaction.atomic():
                ch = ChargeType.objects.create(code=code, name=name, kind='government', vat_percent=0, review_status='reviewed')
        except IntegrityError:
            ch = ChargeType._base_manager.filter(code=code).first()
            if ch is None:
                raise
    return ch


def a_sale_dld(o, request, f):
    if o.status not in ('signed', 'completed', 'handed_over'):
        raise AppError('Bill the transfer fee once the sale is signed.')
    if Bill.objects.filter(sale=o, charge__code='DLD_FEE').exclude(status='void').exists():
        raise AppError('The DLD transfer fee is billed already.')
    if o.dld_fee_by == 'none':
        raise AppError('This sale has no transfer fee (paid by: not applicable).')
    fee = money(o.price * (o.dld_fee_percent or 0) / 100)
    if o.dld_fee_by == 'split':
        fee = money(fee / 2)
    out = []
    ch = gov_charge('DLD_FEE', 'DLD transfer fee')
    if o.dld_fee_by in ('buyer', 'split'):
        out.append(make_bill3(party=o.party, unit=o.unit, sale=o, ch=ch, amount=fee, due=f.dt('due') or today(), desc=f'DLD transfer fee {o.dld_fee_percent:g}% – {o.unit.label}',
                              source='sale', vat_percent=ZERO))
    app.event('sale', o.pk, f'DLD transfer fee {cur()} {fee} billed' + (' (half – the other half is ours)' if o.dld_fee_by == 'split' else '') if out else
              f'DLD transfer fee {cur()} {fee} paid by us', request.user)
    return {'message': f'DLD transfer fee: {cur()} {fee}' + (f' billed ({out[0].number}).' if out else ' – paid by the company (enter its bill in Accounting).')}


def a_sale_progress(o, request, f):
    """construction-linked instalments: the instalments of the plan with "construction %" are issued once the building reaches it"""
    pct = f.n('construction_percent')
    if pct is None or pct < 0 or pct > 100:
        raise AppError('Enter the construction completed, 0–100 %.', 'construction_percent')
    o.construction_percent = pct
    o.save(update_fields=['construction_percent'])
    n = 0
    for b in Bill.objects.filter(sale=o, status='draft', milestone_percent__isnull=False, milestone_percent__lte=pct):
        b.status, b.due_date = 'issued', max(b.due_date, today()) if b.due_date else today()
        b.save()
        n += 1
    app.event('sale', o.pk, f'Construction {pct:g}% – {n} instalment(s) due', request.user)
    return {'message': f'Construction at {pct:g}%: {n} instalment(s) issued.'}


for a in regs['sale'].actions:
    if a.name == 'sign':
        _sign = a.run

        def a_sale_sign3(o, request, f, _r=_sign):
            if app.settings().block_blacklisted and o.party.blacklisted:
                raise AppError(f'{o.party.name} is blacklisted – no new sale.', 'party')
            out = _r(o, request, f)
            o.refresh_from_db()
            for i, p in enumerate(o.plan or []):
                ms = p.get('construction') or p.get('construction_percent')
                if ms in (None, ''):
                    continue
                ms = Decimal(str(ms))
                label = f'{p.get("label") or "Instalment " + str(i + 1)} – {o.unit.label}'
                for b in Bill.objects.filter(sale=o, description=label[:200], status='issued', paid=0):
                    b.milestone_percent = ms
                    if ms > (o.construction_percent or 0):
                        b.status = 'draft'
                    b.save()
            return out
        a.run = a_sale_sign3
regs['sale'].actions += [
    Act('dld', 'Bill the DLD transfer fee', a_sale_dld, lambda o, r: o.status in ('signed', 'completed', 'handed_over') and app.any(r, *SALES + FIN), fields=(('due', 'Due on', 'date', False),)),
    Act('progress', 'Construction progress', a_sale_progress, lambda o, r: o.status in ('signed',) and app.any(r, *SALES + FIN), style='primary',
        fields=(('construction_percent', 'Construction completed %', 'decimal', True),)),
]
regs['sale'].form = tuple(regs['sale'].form) + ('vat_treatment', 'dld_fee_percent', 'dld_fee_by', 'oqood_no', 'title_deed_no', 'noc_on', 'mortgage_bank', 'mortgage_amount', 'valuation')
regs['sale'].info = tuple(regs['sale'].info or ()) + ('construction_percent',)
regs['bill'].info = tuple(regs['bill'].info) + ('invoice_date', 'vat_treatment', 'emirate', 'milestone_percent')
regs['bill'].form = tuple(regs['bill'].form) + ('vat_treatment',)


# ------------------------------------------------------------------ portfolio fields (B3 emirate and VAT use; C3 title deed / Oqood; C5 holiday home; C6 screening)
regs['building'].form = tuple(regs['building'].form) + ('emirate', 'community', 'rera_project_no', 'oa_name', 'mollak_ref')
regs['unit'].form = tuple(regs['unit'].form) + ('vat_use', 'completed_on', 'title_deed_no', 'oqood_no', 'premise_no', 'holiday_home', 'permit_no', 'permit_expiry')
regs['party'].form = tuple(regs['party'].form) + ('trn', 'screening', 'screening_ref', 'screened_on', 'blacklisted', 'blacklist_reason')
regs['party'].filters = tuple(regs['party'].filters) + ('blacklisted', 'screening')
regs['agreement'].form = tuple(regs['agreement'].form) + ('fee_vat',)
regs['statement'].info = tuple(regs['statement'].info or ()) + ('fee_vat',)
regs['budget'].form = tuple(regs['budget'].form) + ('kind', 'rate_sqft', 'sinking_fund_percent', 'approved_ref')
regs['purchase_order'].form = tuple(regs['purchase_order'].form) + ('vat_percent',)
regs['purchase_order'].info = tuple(regs['purchase_order'].info) + ('vat', 'invoice_vat', 'purchase_order_id')
regs['purchase_order'].cols = tuple(regs['purchase_order'].cols)
regs['unit'].children = tuple(regs['unit'].children or ()) + (('Utility accounts', 'utility_account', 'unit'), ('Bookings', 'booking', 'unit'))
regs['building'].children = tuple(regs['building'].children or ()) + (('Facilities', 'facility', 'building'),)
regs['party'].children = tuple(regs['party'].children or ()) + (('Legal cases', 'legal_case', 'party'),)

app.settings_fields = app.settings_fields + ('rent_cap_rule', 'terms_notice_days', 'eviction_notice_months', 'dld_fee_percent', 'tourism_fee', 'block_blacklisted',
                                             'utility_clearance', 'ledger_posting', 'ledger_bank_journal', 'recognise_monthly')


def a_party_blacklist(o, request, f):
    o.blacklisted, o.blacklist_reason = True, f.s('reason')
    o.save(update_fields=['blacklisted', 'blacklist_reason'])
    app.event('party', o.pk, f'Blacklisted – {o.blacklist_reason}', request.user)
    return o


def a_party_unblacklist(o, request, f):
    o.blacklisted = False
    o.save(update_fields=['blacklisted'])
    app.event('party', o.pk, f'Taken off the blacklist – {f.s("note")}'.strip(' –'), request.user)
    return o


def a_party_screen(o, request, f):
    o.screening, o.screening_ref, o.screened_on = f.choice('result', Party._meta.get_field('screening').choices, 'clear'), f.s('ref'), f.dt('on') or today()
    o.save(update_fields=['screening', 'screening_ref', 'screened_on'])
    app.event('party', o.pk, f'Screened – {o.get_screening_display()} {o.screening_ref}'.strip(), request.user)
    return o


regs['party'].actions += [
    Act('screen', 'Screening result', a_party_screen, lambda o, r: app.any(r, *LEASING + SALES + MGR),
        fields=(('result', 'Result', 'choice:clear=Clear|flagged=Flagged|pending=Pending', True), ('ref', 'Report / reference', 'text', False), ('on', 'Date', 'date', False))),
    Act('blacklist', 'Blacklist', a_party_blacklist, lambda o, r: not o.blacklisted and app.any(r, *MGR), style='danger', fields=(('reason', 'Reason', 'text', True),)),
    Act('unblacklist', 'Take off the blacklist', a_party_unblacklist, lambda o, r: o.blacklisted and app.any(r, *MGR), fields=(('note', 'Note', 'text', False),)),
]


# ------------------------------------------------------------------ C2 registrations (Ejari, Tawtheeq, municipality)
def a_reg_submit(o, request, f):
    o.status, o.submitted_on = 'submitted', f.dt('on') or today()
    o.save(update_fields=['status', 'submitted_on'])
    app.event('registration', o.pk, 'Submitted', request.user)
    return o


def a_reg_done(o, request, f):
    o.reg_no, o.registered_on = f.s('reg_no'), f.dt('on') or today()
    o.expires_on = f.dt('expires_on') or o.expires_on or o.lease.end
    o.fee = f.n('fee') if f.n('fee') is not None else o.fee
    o.status = 'registered'
    if o.fee and o.fee_paid_by == 'tenant' and not o.fee_bill_id:
        o.fee_bill = make_bill3(party=o.lease.party, unit=o.lease.unit, lease=o.lease, ch=gov_charge(f'{o.kind.upper()}_FEE'[:20], f'{o.get_kind_display()} fee'),
                                amount=o.fee, due=today(), desc=f'{o.get_kind_display()} registration {o.reg_no}', source='manual', vat_percent=ZERO)
    o.save()
    lease = o.lease
    lease.registration_ref = o.reg_no
    lease.save(update_fields=['registration_ref'])
    app.event('registration', o.pk, f'Registered {o.reg_no} until {d(o.expires_on)}', request.user)
    return o


def a_reg_cancel(o, request, f):
    o.status, o.cancelled_on = 'cancelled', f.dt('on') or today()
    o.save(update_fields=['status', 'cancelled_on'])
    app.event('registration', o.pk, f'Cancelled {f.s("note")}'.strip(), request.user)
    return o


R(Reg('registration', Registration, 'Lease registration', 'Lease registrations', 'Deals', cols=('number', 'lease', 'kind', 'reg_no', 'status', 'registered_on', 'expires_on', 'fee'),
      form=('lease', 'kind', 'reg_no', 'fee', 'fee_paid_by', 'note'), number=('registration', 'REG'), manage=LEASING + MGR, view=ALL_STAFF, search=('number', 'reg_no', 'lease__number'),
      filters=('status', 'kind'), subtitle='lease', info=('submitted_on', 'registered_on', 'expires_on', 'cancelled_on', 'fee_bill'), edit_when=lambda o: o.status in ('draft', 'submitted'),
      actions=[Act('submit', 'Submitted', a_reg_submit, when(('draft',), *LEASING + MGR), fields=(('on', 'Submitted on', 'date', False),)),
               Act('registered', 'Registered', a_reg_done, when(('draft', 'submitted'), *LEASING + MGR), style='primary',
                   fields=(('reg_no', 'Registration / certificate no.', 'text', True), ('on', 'Registered on', 'date', False), ('expires_on', 'Valid until', 'date', False),
                           ('fee', 'Fee', 'decimal', False))),
               Act('cancel', 'Cancelled', a_reg_cancel, when(('registered', 'submitted', 'draft'), *LEASING + MGR), style='danger', fields=(('on', 'Cancelled on', 'date', False), ('note', 'Note', 'text', False)))],
      help='Ejari (Dubai), Tawtheeq (Abu Dhabi) and the municipality attestation (Sharjah, Ajman, Ras Al Khaimah): number, dates, fee (billed to the tenant when the tenant pays), '
           'certificate in the files; made when a lease is activated, cancelled at move-out.'))


# ------------------------------------------------------------------ B1 rent earned (read only)
R(Reg('rent_earned', RentRecognition, 'Rent earned', 'Rent earned (month by month)', 'Finance', cols=('lease', 'month', 'days', 'amount', 'entry_number'),
      form=('lease', 'month', 'days', 'amount'), manage=(), view=FIN + VIEW + MGR, search=('lease__number',), filters=('lease',), title='lease', subtitle='month', create='none',
      readonly=('lease', 'month', 'days', 'amount'), files=False,
      help='Rent of the company\'s own units released from "rent received in advance" to rent income, month by month on a straight line over the lease (rent-free days spread).'))


# ------------------------------------------------------------------ C6 legal cases
R(Reg('legal_case', LegalCase, 'Legal case', 'Legal cases', 'Customers', cols=('number', 'kind', 'party', 'lease', 'authority', 'case_no', 'next_hearing', 'amount_claimed', 'status'),
      form=('kind', 'party', 'lease', 'cheque', 'authority', 'case_no', 'reason', 'notice_served_on', 'notice_effective_on', 'filed_on', 'next_hearing', 'amount_claimed',
            'amount_awarded', 'costs', 'lawyer', 'status', 'outcome'), number=('legal_case', 'LGL'), manage=MGR + FIN + LEASING, view=MGR + FIN + VIEW,
      search=('number', 'case_no', 'party__name'), filters=('status', 'kind'), subtitle='party',
      help='Rent disputes (RDC / rental committee), bounced-cheque cases, eviction notices and recovery of dues: hearings, amounts and outcome.'))


def bounce_case(cheque, user=None):
    if LegalCase.objects.filter(cheque=cheque).exists():
        return None
    return LegalCase.objects.create(number=app.next_number('legal_case', 'LGL'), kind='cheque', party=cheque.party, lease=cheque.lease, cheque=cheque,
                                    amount_claimed=cheque.amount, reason=f'Cheque {cheque.cheque_no} ({cheque.bank}) returned unpaid', status='draft')


regs['cheque'].actions.append(Act('case', 'Open a legal case', lambda o, r, f: bounce_case(o, r.user) or o,
                                  lambda o, r: o.status == 'bounced' and feature_on('legal') and app.any(r, *MGR + FIN)))


# ------------------------------------------------------------------ C7 utility accounts
def a_ua_final(o, request, f):
    o.status, o.closed_on = 'closing', f.dt('on') or today()
    o.save(update_fields=['status', 'closed_on'])
    app.event('utility_account', o.pk, 'Final bill asked', request.user)
    return o


def a_ua_cleared(o, request, f):
    o.status, o.final_bill_cleared, o.clearance_ref = 'closed', True, f.s('ref')
    o.closed_on = o.closed_on or today()
    o.save(update_fields=['status', 'final_bill_cleared', 'clearance_ref', 'closed_on'])
    app.event('utility_account', o.pk, f'Cleared – certificate {o.clearance_ref}', request.user)
    return o


R(Reg('utility_account', UtilityAccount, 'Utility account', 'Utility accounts', 'Portfolio', cols=('unit', 'provider', 'account_no', 'holder', 'party', 'opened_on', 'status'),
      form=('unit', 'provider', 'account_no', 'premise_no', 'holder', 'party', 'lease', 'opened_on', 'deposit', 'note') if hasattr(UtilityAccount, 'note') else
      ('unit', 'provider', 'account_no', 'premise_no', 'holder', 'party', 'lease', 'opened_on', 'deposit'),
      manage=LEASING + MGR + FIN, view=ALL_STAFF, search=('account_no', 'premise_no', 'unit__unit_no'), filters=('status', 'provider', 'holder'), title='account_no', subtitle='unit',
      info=('closed_on', 'final_bill_cleared', 'clearance_ref'), deletable=True,
      actions=[Act('final', 'Final bill asked', a_ua_final, when(('active',), *LEASING + MGR + FIN), fields=(('on', 'Date', 'date', False),)),
               Act('cleared', 'Cleared', a_ua_cleared, when(('active', 'closing'), *LEASING + MGR + FIN), style='primary', fields=(('ref', 'Clearance certificate no.', 'text', True),))],
      help='DEWA, SEWA, ADDC, FEWA, Empower and other accounts of a unit: who holds them; the final bill and clearance at move-out (the deposit is refunded after it).'))


# ------------------------------------------------------------------ C5 holiday homes
def booking_saver(o, request, creating, old):
    if not o.unit.holiday_home:
        raise AppError(f'{o.unit.label} is not a holiday home (tick it on the unit).', 'unit')
    if o.check_out <= o.check_in:
        raise AppError('The check-out is after the check-in.', 'check_out')
    if o.unit.permit_expiry and o.unit.permit_expiry < o.check_out:
        raise AppError(f'The holiday home permit of {o.unit.label} expires on {d(o.unit.permit_expiry)}.', 'unit')
    clash = Booking.objects.filter(unit=o.unit, check_in__lt=o.check_out, check_out__gt=o.check_in).exclude(status='cancelled').exclude(pk=o.pk)
    if clash.exists():
        raise AppError(f'{o.unit.label} is booked in these nights ({clash.first().number}).', 'check_in')
    if Lease.objects.filter(unit=o.unit, status__in=('active', 'notice'), start__lte=o.check_out, end__gte=o.check_in).exists():
        raise AppError(f'{o.unit.label} is let on a lease in these nights.', 'unit')
    o.nights = (o.check_out - o.check_in).days
    o.tourism_fee = money((app.settings().tourism_fee or 0) * o.nights * max(1, o.rooms))
    o.total = money(o.nightly_rate * o.nights + o.cleaning_fee)
    if not o.number:
        o.number = app.next_number('booking', 'BKG')
    o.save()
    return o


def a_booking_checkin(o, request, f):
    o.status = 'checked_in'
    if not o.bill_id:
        rate = std_rate()
        o.bill = make_bill3(party=o.party, unit=o.unit, ch=charge('rent'), amount=o.total, due=o.check_in, desc=f'Stay {o.number}: {o.nights} night(s) {d(o.check_in)} – {d(o.check_out)}',
                            pfrom=o.check_in, pto=o.check_out - timedelta(days=1), source='manual', vat_percent=rate)
        if o.tourism_fee:
            make_bill3(party=o.party, unit=o.unit, ch=gov_charge('TOURISM_DIRHAM', 'Tourism Dirham'), amount=o.tourism_fee, due=o.check_in,
                       desc=f'Tourism Dirham {o.number}', source='manual', vat_percent=ZERO)
    o.save()
    app.event('booking', o.pk, 'Checked in – billed', request.user)
    return o


R(Reg('booking', Booking, 'Holiday home booking', 'Holiday home bookings', 'Deals', cols=('number', 'unit', 'party', 'channel', 'check_in', 'check_out', 'nights', 'total', 'status'),
      form=('unit', 'party', 'channel', 'channel_ref', 'check_in', 'check_out', 'guests', 'rooms', 'nightly_rate', 'cleaning_fee', 'channel_commission', 'note'), number=('booking', 'BKG'),
      manage=LEASING + MGR, view=ALL_STAFF, search=('number', 'channel_ref', 'party__name'), filters=('status', 'channel', 'unit'), subtitle='party', saver=booking_saver,
      info=('nights', 'tourism_fee', 'total', 'bill'), edit_when=lambda o: o.status == 'booked',
      actions=[Act('checkin', 'Checked in', a_booking_checkin, when(('booked',), *LEASING + MGR), style='primary'),
               Act('checkout', 'Checked out', lambda o, r, f: (setattr(o, 'status', 'checked_out'), o.save(update_fields=['status']), o)[-1], when(('checked_in',), *LEASING + MGR)),
               Act('cancel', 'Cancel', lambda o, r, f: (setattr(o, 'status', 'cancelled'), o.save(update_fields=['status']), o)[-1], when(('booked',), *LEASING + MGR), style='danger')],
      help='Short stays in holiday homes (DET permit on the unit): nights, nightly rate, cleaning, Tourism Dirham per night and bedroom, 5 % VAT; billed at check-in.'))


# ------------------------------------------------------------------ C8 facilities and their bookings
def fb_saver(o, request, creating, old):
    f = o.facility
    if o.time_to <= o.time_from:
        raise AppError('The booking must end after it starts.', 'time_to')
    if (f.opens and o.time_from < f.opens) or (f.closes and o.time_to > f.closes):
        raise AppError(f'{f.name} is open {f.opens or ""} – {f.closes or ""}.', 'time_from')
    taken = FacilityBooking.objects.filter(facility=f, date=o.date, time_from__lt=o.time_to, time_to__gt=o.time_from).exclude(status='cancelled').exclude(pk=o.pk)
    if (taken.aggregate(s=Sum('people'))['s'] or 0) + o.people > f.capacity:
        raise AppError(f'{f.name} is full at that time (capacity {f.capacity}).', 'time_from')
    if not o.number:
        o.number = app.next_number('facility_booking', 'FBK')
    o.fee = o.fee or f.fee
    if creating:
        o.status = 'requested' if f.needs_approval else 'confirmed'
    o.save()
    if o.status == 'confirmed' and o.fee and not o.bill_id:
        o.bill = make_bill3(party=o.party, unit=o.unit, ch=charge('fee', 'FACILITY_FEE'), amount=o.fee, due=o.date, desc=f'{f.name} {d(o.date)} {o.time_from:%H:%M}–{o.time_to:%H:%M}',
                            source='manual', vat_percent=std_rate())
        o.save(update_fields=['bill'])
    return o


R(Reg('facility', Facility, 'Facility', 'Facilities', 'Portfolio', cols=('name', 'building', 'kind', 'capacity', 'opens', 'closes', 'fee', 'is_active'),
      form=('building', 'name', 'kind', 'capacity', 'opens', 'closes', 'fee', 'needs_approval', 'rules', 'is_active'), manage=MGR + LEASING, view=ALL_STAFF, search=('name',),
      filters=('building', 'kind', 'is_active'), title='name', subtitle='building', deletable=True,
      children=(('Bookings', 'facility_booking', 'facility'),), help='Gym, pool, party hall, BBQ area, courts and meeting rooms of a building or community that residents book.'))
R(Reg('facility_booking', FacilityBooking, 'Facility booking', 'Facility bookings', 'Customers', cols=('number', 'facility', 'party', 'date', 'time_from', 'time_to', 'people', 'fee', 'status'),
      form=('facility', 'party', 'unit', 'date', 'time_from', 'time_to', 'people', 'note'), number=('facility_booking', 'FBK'), manage=MGR + LEASING, view=ALL_STAFF,
      search=('number', 'party__name'), filters=('status', 'facility'), subtitle='facility', saver=fb_saver, info=('fee', 'bill'), edit_when=lambda o: o.status == 'requested',
      actions=[Act('confirm', 'Confirm', lambda o, r, f: (setattr(o, 'status', 'confirmed'), fb_saver(o, r, False, o))[-1], when(('requested',), *MGR + LEASING), style='primary'),
               Act('cancel', 'Cancel', lambda o, r, f: (setattr(o, 'status', 'cancelled'), o.save(update_fields=['status']), o)[-1], when(('requested', 'confirmed'), *MGR + LEASING), style='danger')],
      help='Residents\' bookings of the facilities: capacity and opening hours checked; the fee billed when confirmed.'))


# ------------------------------------------------------------------ C4 owners association service charges (per sq ft, reserve fund)
def a_budget_oa(o, request, f):
    """bill the owners of the building their share: approved rate per sq ft × the unit's area (+ the reserve fund %)"""
    if o.kind != 'oa':
        raise AppError('This budget is not an owners association budget (kind).', 'kind')
    if not o.rate_sqft:
        raise AppError('Enter the approved rate per sq ft.', 'rate_sqft')
    due = f.dt('due') or today()
    n, tot = 0, ZERO
    ch = charge('service')
    for u in Unit.objects.filter(building=o.building, owner__isnull=False).select_related('owner'):
        area = Decimal(u.area or u.built_up_area or 0) if hasattr(u, 'built_up_area') else Decimal(u.area or 0)
        if not area:
            continue
        amt = money(area * o.rate_sqft * (1 + (o.sinking_fund_percent or 0) / 100))
        if Bill.objects.filter(owner=u.owner, unit=u, charge=ch, source='service', description__startswith=f'OA service charge {o.year}').exclude(status='void').exists():
            continue
        make_bill3(owner=u.owner, unit=u, ch=ch, amount=amt, due=due, desc=f'OA service charge {o.year} – {u.label} ({area:g} sq ft × {o.rate_sqft:g}'
                   + (f' + reserve fund {o.sinking_fund_percent:g}%' if o.sinking_fund_percent else '') + ')', source='service', vat_percent=std_rate())
        n += 1
        tot += amt
    app.event('budget', o.pk, f'Owners billed: {n} unit(s), {cur()} {tot}', request.user)
    return {'message': f'{n} owner bill(s), {cur()} {tot} before VAT.'}


regs['budget'].actions.append(Act('bill_owners', 'Bill the owners (OA)', a_budget_oa, lambda o, r: o.kind == 'oa' and app.any(r, *FIN + MGR), style='primary',
                                  fields=(('due', 'Due on', 'date', False),)))


# ------------------------------------------------------------------ B6, D1 purchase orders: VAT, and the Purchase app when it is active
_po_saver = C.po_saver


def po_saver3(o, request, creating, old):
    net = money(sum(Decimal(str(x.get('qty') or 0)) * Decimal(str(x.get('price') or 0)) for x in (o.lines or [])))
    if o.vendor.status == 'blocked':
        raise AppError(f'{o.vendor.name} is blocked.', 'vendor')
    if o.unit_id and not o.building_id:
        o.building = o.unit.building
    o.vat = money(net * (o.vat_percent or 0) / 100)
    o.total = net + o.vat
    o.save()
    return o


C.po_saver = regs['purchase_order'].saver = po_saver3


def purchase_on():
    try:
        from ZeoApps.services import is_active
        return 'ZeoPurchase' in REGISTRY and is_active('purchase')
    except Exception:   # noqa: BLE001
        return False


def to_purchase(o, user=None):
    """D1 the Property purchase order becomes a Purchase order (its approvals, receipt, three-way match and the bill in Accounting)"""
    from ZeoPurchase import services as PS
    from ZeoPurchase.models import Order, OrderLine
    if not o.vendor.partner_id:
        raise AppError(f'{o.vendor.name} has no business partner – choose or make it on the vendor first (the Purchase app orders from business partners).', 'vendor')
    po = Order.objects.create(supplier_id=o.vendor.partner_id, date=o.ordered_on or today(), expected_date=o.needed_by, branch_id=o.branch_id,
                              supplier_ref=o.number, department=(o.building.name if o.building_id else '')[:120], created_by=user if getattr(user, 'pk', None) else None,
                              notes=f'Property {o.number}: {o.description}' + (f' – {o.unit.label}' if o.unit_id else ''), kind='service')
    code = 'SR-P' if o.vat_percent else 'EX-P'
    for x in (o.lines or [{'item': o.description, 'qty': 1, 'price': float(o.total - o.vat)}]):
        ln = OrderLine(order=po, description=str(x.get('item') or o.description)[:255], qty=Decimal(str(x.get('qty') or 1)), price=Decimal(str(x.get('price') or 0)),
                       tax_code=code, is_service=True, account_code='6400')
        PS.price_line(ln)
        ln.save()
    PS.totals(po)
    PS.submit(po, user)
    o.purchase_order_id = po.pk
    o.status = 'approved' if po.status in ('approved', 'sent') else 'approval'
    o.save(update_fields=['purchase_order_id', 'status'])
    app.event('purchase_order', o.pk, f'Sent to Purchase – order {po.number} ({po.get_status_display()})', user)
    return po


PO_FOLLOW = {'approval': 'approval', 'approved': 'approved', 'sent': 'approved', 'part_received': 'approved', 'received': 'received', 'billed': 'invoiced',
             'closed': 'invoiced', 'cancelled': 'cancelled'}


def follow_purchase():
    """the Property orders sent to Purchase follow its status (approved → received → billed)"""
    if not purchase_on():
        return 0
    from ZeoPurchase.models import Order
    n = 0
    for o in PurchaseOrder.objects.filter(purchase_order_id__isnull=False).exclude(status__in=('paid', 'cancelled')):
        po = Order.objects.filter(pk=o.purchase_order_id).first()
        if po is None:
            continue
        st = PO_FOLLOW.get(po.status)
        if st and st != o.status:
            o.status = st
            if st == 'invoiced':
                o.invoice_amount, o.invoice_vat = po.total, po.vat
            o.save()
            n += 1
    return n


def a_po_submit3(o, request, f):
    if purchase_on():
        po = to_purchase(o, request.user)
        return {'message': f'Sent to the Purchase app: purchase order {po.number} ({po.get_status_display().lower()}). Its approval, receipt and the vendor\'s bill '
                           'are done there.'}
    return C.a_po_submit(o, request, f)


for a in regs['purchase_order'].actions:
    if a.name == 'submit':
        a.run = a_po_submit3
    if a.name in ('approve', 'receive', 'invoice', 'paid'):
        _al = a.allowed
        a.allowed = (lambda o, r, _a=_al: not o.purchase_order_id and (_a(o, r) if _a else True))
    if a.name == 'invoice':
        _inv = a.run

        def a_po_invoice3(o, request, f, _r=_inv):
            out = _r(o, request, f)
            v = f.n('invoice_vat')
            o.invoice_vat = v if v is not None else (money(o.invoice_amount * o.vat_percent / (100 + o.vat_percent)) if o.vat_percent else ZERO)
            o.save(update_fields=['invoice_vat'])
            return out
        a.run = a_po_invoice3
        a.fields = tuple(a.fields) + (('invoice_vat', "VAT on the vendor's invoice (empty: from the order's VAT %)", 'decimal', False),)


# ------------------------------------------------------------------ the daily job
_daily = app.daily


def daily3():
    out = _daily()
    t = today()
    try:
        out['rent_earned'] = run_recognition(t)
    except Exception:   # noqa: BLE001
        log.exception('rent recognition')
    try:
        out['purchase_followed'] = follow_purchase()
    except Exception:   # noqa: BLE001
        log.exception('purchase follow')
    for g in Registration.objects.filter(status='registered', expires_on__lt=t):
        g.status = 'expired'
        g.save(update_fields=['status'])
    soon = t + timedelta(days=30)
    for u in Unit.objects.filter(holiday_home=True, permit_expiry__range=(t, soon)):
        app.tell(app.users_with_role('prop_manager'), f'Holiday home permit expiring: {u.label}', f'The permit {u.permit_no} expires on {d(u.permit_expiry)}.',
                 'unit', u.pk, u.label, PAGE + f'r/unit/{u.pk}', summary=f'Renew the holiday home permit of {u.label}')
    try:   # B9 an instalment dated today goes to e-invoicing today (it was not sent when it was made ahead of its date)
        from ZeoConnect.services import on_saved
        n = 0
        for b in Bill.objects.filter(invoice_date__range=(t - timedelta(days=7), t), status__in=('issued', 'part_paid', 'paid'), vat_treatment__in=('SR', 'ZR', 'EX'),
                                     created_at__date__lt=F('invoice_date')):
            on_saved(b)
            n += 1
        out['einvoice_checked'] = n
    except Exception:   # noqa: BLE001 – no e-invoicing connection
        log.exception('Property e-invoices')
    try:
        out['posted'] = post_pending()
    except Exception:   # noqa: BLE001
        log.exception('Property posting')
    return out


app.daily = daily3
