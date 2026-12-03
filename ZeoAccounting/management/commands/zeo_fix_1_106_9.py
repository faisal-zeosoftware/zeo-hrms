"""Correct the data entered before 1.106.9 (bulk test gaps 4, 8, 15, 21). Lists by default; --apply makes the changes.

    python manage.py zeo_fix_1_106_9                         # every company: what would change
    python manage.py zeo_fix_1_106_9 --schema acme --apply   # one company, change it
    python manage.py zeo_fix_1_106_9 --only emirate,payroll  # some parts only (emirate, paid_twice, payroll, items)
    python manage.py zeo_fix_1_106_9 --only emirate --disclosure vd.csv   # + the documents of FILED returns, for a voluntary disclosure

emirate     Invoices and credit notes tagged with the company's emirate although their branch is in another emirate (VAT 201 boxes
            1a–1g). Only documents in no FILED VAT return: a filed return is never changed – correct it with the FTA's voluntary
            disclosure. The document and its VAT lines get the branch's emirate and box.
paid_twice  Invoices / bills settled for more than their total (two receipts posted at the same moment). The later allocation is cut
            down to what was open; the rest of that receipt stays on the partner's account as an advance (to allocate or refund).
            The amounts in the books do not change – only which document the receipt settles.
payroll     Payroll journals entered without branches (ZEO Accounting). One branch journal per run, on the run's journal and date,
            moves each salary account from "no branch" to the branches of the employees (the totals of each account do not change).
            A run whose period is closed is listed and left alone.
items       The sample IT items of the Projects pack (Odoo, Sage 300, Microsoft 365, Cloud hosting, Network) in a company that is not
            in IT services: made inactive when nothing uses them.

Safe to run again: what was corrected is not found again.
"""
from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django_tenants.utils import get_tenant_model, schema_context

D0 = Decimal('0')
PARTS = ('emirate', 'paid_twice', 'payroll', 'items')


class _Rollback(Exception):
    pass


class Command(BaseCommand):
    help = 'Correct the data entered before 1.106.9 (emirates, invoices paid twice, payroll branches, sample items).'

    def add_arguments(self, parser):
        parser.add_argument('--schema')
        parser.add_argument('--apply', action='store_true', help='make the changes (without it: only list them)')
        parser.add_argument('--only', help='comma-separated parts: ' + ', '.join(PARTS))
        parser.add_argument('--disclosure', help='emirate: also write the documents of FILED VAT returns to this CSV file (for a '
                                                 'voluntary disclosure) – they are never changed')

    def handle(self, *args, **o):
        parts = [p.strip() for p in (o.get('only') or ','.join(PARTS)).split(',') if p.strip()]
        bad = [p for p in parts if p not in PARTS]
        if bad:
            self.stderr.write(f'Unknown part(s): {", ".join(bad)} – use {", ".join(PARTS)}')
            return
        self.apply = bool(o.get('apply'))
        self.disclosure = o.get('disclosure')
        self.vd_rows = []
        schemas = [o['schema']] if o.get('schema') else list(
            get_tenant_model().objects.exclude(schema_name='public').values_list('schema_name', flat=True))
        for sch in schemas:
            with schema_context(sch):
                self.sch = sch
                for p in parts:
                    try:
                        getattr(self, f'_{p}')()
                    except ImportError as ex:
                        self.out(f'{p}: skipped ({ex})')
                    except Exception as ex:   # noqa: BLE001 – one part never stops the others
                        self.out(f'{p}: FAILED – {ex}')
        if self.disclosure:
            import csv
            with open(self.disclosure, 'w', newline='', encoding='utf-8') as fh:
                w = csv.writer(fh)
                w.writerow(['company', 'vat_return', 'number', 'date', 'kind', 'emirate_filed', 'emirate_branch', 'box_filed', 'box_branch',
                            'taxable_aed', 'vat_aed'])
                w.writerows(self.vd_rows)
            self.stdout.write(f'{len(self.vd_rows)} document(s) of filed VAT returns written to {self.disclosure}')
        if not self.apply:
            self.stdout.write('Nothing was changed (dry run) – add --apply to make the changes.')

    def out(self, msg):
        self.stdout.write(f'{self.sch}: {msg}')

    # -- gap 4 ---------------------------------------------------------------------------------------------------------------
    def _emirate(self):
        from ZeoLedger import services as S
        from ZeoLedger.models import Document, EntryLine, VatReturn
        st = S.settings()
        if not st.vat_registered:
            self.out('emirate: not VAT registered – nothing to do')
            return
        filed = list(VatReturn.objects.filter(status='filed').values_list('start', 'end'))
        boxes = set(S.EMIRATE_BOX.values())
        n = 0
        vd = defaultdict(lambda: [D0, D0])
        for d in Document.objects.filter(kind__in=('invoice', 'credit'), status__in=('posted', 'part_paid', 'paid'),
                                          emirate=st.emirate, branch__isnull=False).order_by('date', 'pk'):
            em = S.branch_emirate(d.branch_id)
            if not em or em == d.emirate:
                continue
            per = next(((a, b) for a, b in filed if a <= d.date <= b), None)
            if per:   # a filed return is never changed – listed for a voluntary disclosure
                sign = Decimal('-1') if d.kind == 'credit' else Decimal('1')
                rate = d.rate or Decimal('1')
                tx, vt = S.r2((d.net or D0) * rate * sign), S.r2((d.vat or D0) * rate * sign)
                key = (f'{per[0]:%d/%m/%Y}–{per[1]:%d/%m/%Y}', S.EMIRATE_BOX.get(d.emirate, ''), S.EMIRATE_BOX[em])
                vd[key][0] += tx
                vd[key][1] += vt
                self.vd_rows.append([self.sch, key[0], d.number, f'{d.date:%d/%m/%Y}', d.kind, d.emirate, em, key[1], key[2], tx, vt])
                continue
            n += 1
            self.out(f'emirate: {d.number} {d.date:%d/%m/%Y} {d.emirate} → {em}')
            if self.apply:
                with transaction.atomic():
                    d.emirate = em
                    d.save(update_fields=['emirate'])
                    if d.entry_id:
                        for ln in EntryLine.objects.filter(entry_id=d.entry_id, vat_box__in=boxes):
                            ln.vat_box, ln.emirate = S.EMIRATE_BOX[em], em
                            ln.save(update_fields=['vat_box', 'emirate'])
        self.out(f'emirate: {n} document(s)' + (' corrected' if self.apply and n else ''))
        for (per, b_from, b_to), (tx, vt) in sorted(vd.items()):
            self.out(f'emirate: filed return {per}: box {b_from} → {b_to}: taxable {tx}, VAT {vt} (not changed – voluntary disclosure)')

    # -- gap 8 ---------------------------------------------------------------------------------------------------------------
    def _paid_twice(self):
        from django.db.models import Sum
        from ZeoLedger import services as S
        from ZeoLedger.models import Allocation, Document
        n = 0
        docs = Document.objects.annotate(s=Sum('allocations__doc_amount')).filter(s__gt=0).exclude(status__in=('draft', 'cancelled'))
        for d in docs.order_by('pk'):
            settled = Allocation.objects.filter(doc=d).aggregate(s=Sum('doc_amount'), dc=Sum('discount'))
            excess = S.r2((settled['s'] or D0) + (settled['dc'] or D0) - (d.total or D0))
            if excess <= Decimal('0.005'):
                continue
            n += 1
            self.out(f'paid_twice: {d.number} total {d.total} settled {S.r2(settled["s"] or D0)} – {excess} too much')
            if not self.apply:
                continue
            with transaction.atomic():
                left = excess
                for a in Allocation.objects.select_for_update().filter(doc=d).select_related('payment').order_by('-id'):
                    if left <= 0:
                        break
                    da = a.doc_amount or a.amount
                    cut = min(left, da)
                    ratio = (a.amount / da) if da else Decimal('1')
                    cut_pay = S.r2(cut * ratio)
                    p = a.payment
                    if cut >= da:
                        a.delete()
                    else:
                        a.doc_amount, a.amount = S.r2(da - cut), S.r2(a.amount - cut_pay)
                        a.save(update_fields=['doc_amount', 'amount'])
                    p.unallocated = S.r2((p.unallocated or D0) + cut_pay)
                    p.save(update_fields=['unallocated'])
                    self.out(f'paid_twice:   {p.number}: {cut_pay} back on account')
                    left = S.r2(left - cut)
                d.balance, d.status = D0, 'paid'
                d.save(update_fields=['balance', 'status'])
        self.out(f'paid_twice: {n} document(s)' + (' corrected' if self.apply and n else ''))

    # -- gap 15 --------------------------------------------------------------------------------------------------------------
    def _payroll(self):
        from ZeoAccounting import services as AS
        from ZeoAccounting.models import JournalBatch
        from ZeoLedger import services as S
        from ZeoLedger.models import Entry, EntryLine, GLAccount
        if not AS.zeo_books() or AS.settings().connector in ('odoo', 'zoho'):
            self.out('payroll: skipped (journals not in ZEO Accounting)')
            return
        n = 0
        for b in JournalBatch.objects.filter(source='payroll', status='posted').exclude(external_id='').order_by('pk'):
            if not str(b.external_id).isdigit():
                continue
            e = Entry.objects.filter(pk=int(b.external_id)).select_related('journal').first()
            if e is None or Entry.objects.filter(source='allocation', source_ref=f'payroll-branch-{b.pk}').exists():
                continue
            old = defaultdict(lambda: D0)
            for code, dr, cr in EntryLine.objects.filter(entry=e, branch__isnull=True).values_list('account__code', 'debit', 'credit'):
                old[code] += (dr or D0) - (cr or D0)
            if not old or not EntryLine.objects.filter(entry=e, branch__isnull=True, account__code__startswith='6').exists():
                continue
            new = defaultdict(lambda: defaultdict(lambda: D0))
            try:   # the journal as 1.106.9 builds it, read and rolled back
                with transaction.atomic():
                    JournalBatch.objects.filter(pk=b.pk).update(status='cancelled')
                    nb = AS.build_payroll(int(b.source_id))
                    for ln in nb.lines.all():
                        if ln.branch_id:
                            new[ln.account][ln.branch_id] += (ln.debit or D0) - (ln.credit or D0)
                    raise _Rollback()
            except _Rollback:
                pass
            lines = []
            for code, by in new.items():
                total = S.r2(sum(by.values(), D0))
                if code not in old or abs(total - S.r2(old[code])) > Decimal('0.05'):
                    continue   # this account does not carry the same amount: left as it is
                acc = GLAccount.objects.filter(code=code).first()
                if acc is None:
                    continue
                lines.append({'account': acc, 'debit': -total if total < 0 else D0, 'credit': total if total > 0 else D0,
                              'description': f'{b.reference} – from no branch'})
                for br, amt in by.items():
                    amt = S.r2(amt)
                    lines.append({'account': acc, 'debit': amt if amt > 0 else D0, 'credit': -amt if amt < 0 else D0, 'branch_id': br,
                                  'description': f'{b.reference} – to its branch'})
            if not lines:
                continue
            n += 1
            self.out(f'payroll: {b.reference} ({e.date:%d/%m/%Y}): {len([x for x in lines if x.get("branch_id")])} branch line(s)')
            if self.apply:
                try:
                    with transaction.atomic():
                        S.make_entry(e.journal, e.date, lines, narration=f'{b.reference} – salaries by branch (1.106.9)', source='allocation',
                                     source_ref=f'payroll-branch-{b.pk}', reference=f'payroll-branch-{b.pk}')
                except Exception as ex:   # noqa: BLE001 – a closed period
                    self.out(f'payroll:   {b.reference} left alone – {ex}')
        self.out(f'payroll: {n} run(s)' + (' given branches' if self.apply and n else ''))

    # -- gap 21 --------------------------------------------------------------------------------------------------------------
    def _items(self):
        from ZeoApps.services import company_industry
        from ZeoMasters.models import Product
        from ZeoProjects.management.commands.zeoprojects_setup import PRODUCTS
        ind = (company_industry() or ('', ''))[0]
        if ind in ('', 'IT'):
            self.out('items: IT company (or none chosen) – kept')
            return
        n = 0
        for p in Product.objects.filter(name__in=[x for x, _c in PRODUCTS], is_active=True):
            used = []
            for rel in p._meta.related_objects:
                if not (rel.one_to_many or rel.one_to_one) or rel.related_model._meta.app_label == 'ZeoProjects':
                    continue
                try:
                    if rel.related_model._base_manager.filter(**{rel.field.name: p}).exists():
                        used.append(rel.related_model.__name__)
                except Exception:   # noqa: BLE001
                    used.append(rel.related_model.__name__)
            if used:
                self.out(f'items: {p.name} kept – used in {", ".join(sorted(set(used))[:4])}')
                continue
            n += 1
            self.out(f'items: {p.name} – unused, made inactive' if self.apply else f'items: {p.name} – unused, would be made inactive')
            if self.apply:
                p.is_active = False
                p.save(update_fields=['is_active'])
        self.out(f'items: {n} item(s)')
