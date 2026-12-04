"""Find (and where safe, correct) the data left by the problems fixed in 1.106.13 (QA 5/16 – data and transactions).
Lists by default; --apply makes the changes that are safe to make automatically.

    python manage.py zeo_fix_1_106_13                          # every company: what was found
    python manage.py zeo_fix_1_106_13 --schema acme --apply    # one company, correct it
    python manage.py zeo_fix_1_106_13 --only void_bills

void_bills     Property billing records voided by cancelling a sale, amending or terminating a lease or settling a move-out, whose
               entry in Accounting was never reversed. --apply reverses each entry (dated today), as the Void button does.
receipts       Property receipts dated before "post to ZEO Accounting" was switched on that pay billing records which ARE in the Ledger:
               they were never posted (the tenant receivable stayed too high, the bank too low). --apply posts them, on their own dates.
posted_twice   Stock documents and invoices / bills posted twice by two users pressing Post at the same moment (two sets of stock
               movements, two journal entries). Listed only – reverse the extra posting by hand after checking it.
std_cost       Standard-cost revaluations of items that are not costed at standard (moving average / FIFO). Listed only – the stock
               value of those items is off by the amount shown; correct it with a cost adjustment.
approved_again Approval levels decided more than once (a double click). Listed only.

v1.106.14 merge: the business-process test (QA 3/16) made a command of the same name – its parts are here too:

quotes     a Sales quotation made from a Job Costing estimate got its quotation number (SQ-…) as its order number too, so the
           confirmed order kept SQ-… instead of SO-…. A quotation still open loses the order number (it gets SO-… when it is
           confirmed); a confirmed order with nothing delivered or invoiced yet gets the next SO number. An order already
           delivered or invoiced keeps its number (it is printed on those documents) and is only listed.
services   a purchase or sales order line typed without an item (a subcontract, labour, a fee) was taken as goods: "Nothing to
           bill – receive first" / "Nothing to invoice – deliver first". Such lines are marked as services (billed / invoiced as ordered).
prefixes   Property receipts, credit notes and purchase orders were numbered RCT-, CN- and PO-, as Accounting's receipts and credit notes
           and Purchase's orders: two documents had the same number in the books. Their series (Settings › Document numbering) become
           PRC-, PCN- and PPO- where the old prefix is still the default; the counters go on. Numbers already given stay.
stock      goods items made while Inventory was off stayed "not stock" when Inventory was switched on later: Sales deliveries and
           Purchase receipts moved nothing. Goods, spare parts and consumables that never moved in Inventory track their stock.
payments   Record payment on a ZEO tax invoice or a supplier bill kept in Purchase (no Accounting app) made no journal: when Accounting
           was switched on and the waiting journals were posted, paid invoices stayed owed in the books. The missing payment journals are
           made (Accounting integration › Journals / Accounting › Journals › From other apps) – post them as the others.
balances   the business partners' receivable / payable / overdue (partner list, partner card, credit available) counted only
           Property and Projects documents. They are worked out again with the Accounting app's invoices, bills and payments.

Safe to run again: what was corrected is not found again.
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count, Sum
from django_tenants.utils import get_tenant_model, schema_context

OPEN = ('quote', 'sent', 'approval', 'credit', 'hold')
PARTS = ('void_bills', 'receipts', 'posted_twice', 'std_cost', 'approved_again',
         'quotes', 'services', 'prefixes', 'stock', 'payments', 'balances')   # the last six: QA 3/16
WITH_SCHEMA = ('quotes', 'services', 'prefixes', 'stock', 'payments', 'balances')


class Command(BaseCommand):
    help = 'Find / correct the data left by the problems fixed in 1.106.13 (voided Property bills, double postings, standard costs, quotation numbers, partner balances …).'

    def add_arguments(self, parser):
        parser.add_argument('--schema', default=None)
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--only', default='')
        parser.add_argument('--part', action='append', default=[])   # QA 3/16's option (same as --only)

    def handle(self, *args, **o):
        parts = [p.strip() for p in ((o['only'] or '').split(',') + list(o.get('part') or [])) if p.strip()] or list(PARTS)
        T = get_tenant_model()
        qs = T.objects.exclude(schema_name__in=('public', 'zeo_template'))
        if o['schema']:
            qs = qs.filter(schema_name=o['schema'])
        for t in qs.order_by('schema_name'):
            with schema_context(t.schema_name):
                self.stdout.write(f'== {t.schema_name}')
                for p in parts:
                    try:
                        getattr(self, p)(*((t.schema_name, o['apply']) if p in WITH_SCHEMA else (o['apply'],)))
                    except LookupError:
                        pass
                    except Exception as e:   # noqa: BLE001
                        self.stdout.write(f'   {p}: skipped – {e}')

    def void_bills(self, apply):
        from django.apps import apps
        Bill = apps.get_model('ZeoProperty', 'Bill')
        JB = apps.get_model('ZeoAccounting', 'JournalBatch')
        found = [b for b in Bill.objects.filter(status='void').order_by('pk')
                 if JB.objects.filter(source='prop_bill', source_id=str(b.pk), status='posted').exists()]
        self.stdout.write(f'   void_bills: {len(found)} voided billing record(s) still in Accounting'
                          + (f": {', '.join(f'{b.number} {b.total}' for b in found[:20])}" if found else ''))
        if apply and found:
            from ZeoProperty.uae import reverse_posted
            n = 0
            for b in found:
                with transaction.atomic():
                    if reverse_posted('prop_bill', b.pk, None):
                        n += 1
            self.stdout.write(f'   void_bills: {n} reversed')

    def receipts(self, apply):
        from django.apps import apps
        Receipt = apps.get_model('ZeoProperty', 'Receipt')
        JB = apps.get_model('ZeoAccounting', 'JournalBatch')
        from ZeoProperty import uae as U
        if not U.ledger_books():
            self.stdout.write('   receipts: Property does not post to ZEO Accounting here')
            return
        done = set(JB.objects.filter(source='prop_receipt', status__in=('posted', 'ready')).values_list('source_id', flat=True))
        found = [r for r in Receipt.objects.filter(status='posted', received_on__lt=U._since(), allocations__bill__external_status='posted')
                 .exclude(method='credit').distinct() if str(r.pk) not in done]
        from ZeoProperty.app import app as papp
        errs = (papp.settings().ledger_accounts or {}).get('errors') or {}
        told = [r for r in found if f'prop_receipt:{r.pk}' in errs]
        new = [r for r in found if r not in told]
        self.stdout.write(f'   receipts: {len(new)} receipt(s) paying posted bills not in Accounting: {sum(r.amount for r in new):,.2f}'
                          + (f" ({', '.join(r.number for r in new[:15])})" if new else ''))
        if told:
            self.stdout.write(f'   receipts: {len(told)} refused by Accounting (the reason is on each receipt, finance was told): '
                              + '; '.join(f'{r.number}: {errs[f"prop_receipt:{r.pk}"][:90]}' for r in told[:10]))
        if apply and new:
            out = U.post_pending(kinds=('receipts',))
            self.stdout.write(f'   receipts: {out.get("receipts", 0)} posted')

    def posted_twice(self, apply):
        from django.apps import apps
        try:
            SM = apps.get_model('ZeoInventory', 'StockMove')
            dup = (SM.objects.filter(line__isnull=False, source_move__isnull=True).exclude(kind__in=('transfer_in',))
                   .values('line_id', 'kind').annotate(n=Count('id')).filter(n__gt=1))
            lines = {d['line_id'] for d in dup}
            Line = apps.get_model('ZeoInventory', 'StockDocLine')
            docs = sorted({ln.doc.number for ln in Line.objects.filter(pk__in=lines).select_related('doc')})
            self.stdout.write(f'   posted_twice: stock documents with a line moved twice: {len(docs)} {docs[:20]}')
        except LookupError:
            pass
        try:
            EL = apps.get_model('ZeoLedger', 'EntryLine')
            Doc = apps.get_model('ZeoLedger', 'Document')
            twice = []
            for d in Doc.objects.exclude(status__in=('draft', 'cancelled')).only('pk', 'number', 'entry_id'):
                ents = set(EL.objects.filter(doc=d, entry__source='invoice', entry__status='posted', entry__reversal_of__isnull=True)
                           .values_list('entry_id', flat=True))
                if len(ents) > 1:
                    twice.append(d.number)
            self.stdout.write(f'   posted_twice: invoices / bills with more than one journal entry: {len(twice)} {twice[:20]}')
        except LookupError:
            pass

    def std_cost(self, apply):
        from django.apps import apps
        SV = apps.get_model('ZeoInventory', 'StockValue')
        from ZeoInventory import services as IS
        rows = defaultdict(lambda: 0)
        for v in SV.objects.filter(kind='revaluation', note__startswith='Standard cost').select_related('product'):
            if IS.method_of(v.product) != 'standard':
                rows[f'{v.product.code} {v.product}'] += v.amount
        self.stdout.write(f'   std_cost: items not at standard with standard-cost revaluations: {len(rows)}'
                          + ''.join(f'\n      {k}: {a:,.2f}' for k, a in list(rows.items())[:20]))

    def approved_again(self, apply):
        from django.apps import apps
        RL = apps.get_model('Chatter', 'RecordLog')
        out = []
        for m in ('calendars.leaveapproval', 'calendars.lateinearlyoutapproval', 'EmpManagement.approval', 'EmpManagement.documentapproval',
                  'EmpManagement.resignationapproval', 'PayrollManagement.loanapproval', 'PayrollManagement.advancesalaryapproval',
                  'PayrollManagement.airticketapproval', 'PayrollManagement.payslipapproval', 'OrganisationManager.assetapproval'):
            c = defaultdict(int)
            for l in RL.objects.filter(model=m, action='updated').only('object_id', 'changes'):
                st = (l.changes or {}).get('status') or {}
                if str(st.get('old', '')).lower() == 'pending' and str(st.get('new', '')).lower() in ('approved', 'rejected'):
                    c[l.object_id] += 1
            twice = [k for k, n in c.items() if n > 1]
            if twice:
                out.append(f'{m}: {len(twice)} (ids {twice[:10]})')
        self.stdout.write('   approved_again: ' + ('; '.join(out) if out else 'none'))

    def quotes(self, sch, apply):
        from django.apps import apps
        from django.db.models import F
        try:
            Order = apps.get_model('ZeoSales', 'Order')
        except LookupError:
            return
        qs = Order.objects.exclude(number='').filter(number=F('quote_number'))
        if not qs.exists():
            self.stdout.write(f'{sch}: quotes – none')
            return
        from ZeoSales.app import app as SA
        for o in qs:
            used = o.lines.filter(delivered__gt=0).exists() or o.lines.filter(invoiced_qty__gt=0).exists()
            if o.status in OPEN and o.confirmed_at is None:
                what = f'{o.quote_number}: open quotation – order number cleared'
                if apply:
                    Order.objects.filter(pk=o.pk).update(number='')
            elif not used:
                new = SA.next_number('order', 'SO') if apply else 'SO-…'
                what = f'{o.quote_number}: confirmed, nothing delivered or invoiced – order number {new}'
                if apply:
                    Order.objects.filter(pk=o.pk).update(number=new)
            else:
                what = f'{o.quote_number}: delivered or invoiced already – kept (printed on its documents)'
            self.stdout.write(f'{sch}: quotes – {what}')

    def services(self, sch, apply):
        from django.apps import apps
        for label, what in (('ZeoPurchase.OrderLine', 'purchase'), ('ZeoSales.OrderLine', 'sales')):
            try:
                Line = apps.get_model(label)
            except LookupError:
                continue
            qs = Line.objects.filter(product__isnull=True, is_service=False).exclude(description='')
            if hasattr(Line, 'row_type'):
                qs = qs.filter(row_type='item')
            if hasattr(Line, 'customer_code'):
                qs = qs.filter(customer_code='')
            n = qs.count()
            if apply and n:
                qs.update(is_service=True)
            self.stdout.write(f'{sch}: services – {n} {what} line(s) without an item' + (' marked as services' if apply and n else ''))

    PREFIXES = {'prop_receipt': ('RCT', 'PRC'), 'prop_credit': ('CN', 'PCN'), 'prop_purchase_order': ('PO', 'PPO')}

    def prefixes(self, sch, apply):
        from django.apps import apps
        try:
            DN = apps.get_model('OrganisationManager', 'DocumentNumbering')
        except LookupError:
            return
        for t, (old, new) in self.PREFIXES.items():
            for r in DN.objects.filter(type=t):
                if (r.prefix or '').rstrip('-/') != old:
                    continue
                if apply:
                    DN.objects.filter(pk=r.pk).update(prefix=(r.prefix or '').replace(old, new, 1))
                self.stdout.write(f'{sch}: prefixes – {t} {old} → {new} (next number {r.current_number + 1})')

    def stock(self, sch, apply):
        from ZeoApps.services import is_active
        if not is_active('inventory'):
            self.stdout.write(f'{sch}: stock – Inventory is off')
            return
        from ZeoInventory.models import StockMove
        from ZeoMasters.app import STOCK_KINDS
        from ZeoMasters.models import Product
        moved = StockMove.objects.values('product_id')
        qs = Product.objects.filter(kind__in=STOCK_KINDS, track_stock=False).exclude(pk__in=moved)
        names = list(qs.values_list('name', flat=True)[:10])
        n = qs.count()
        if apply and n:
            qs.update(track_stock=True)
        self.stdout.write(f'{sch}: stock – {n} goods item(s) not tracked' + (f': {", ".join(names)}' if n else '') + (' – now tracked' if apply and n else ''))

    def payments(self, sch, apply):
        from django.apps import apps
        from ZeoAccounting.models import JournalBatch
        from ZeoAccounting.trade_billing import payment_journal
        for label, kind, qs_fn in (('ZeoSales.TaxInvoice', 'sal_payment', lambda M: M.objects.filter(made_in='export', kind='invoice', paid__gt=0).exclude(status='cancelled')),
                                   ('ZeoPurchase.Bill', 'pur_payment', lambda M: M.objects.filter(made_in='export', kind='bill', paid__gt=0))):
            try:
                Mdl = apps.get_model(label)
            except LookupError:
                continue
            for d in qs_fn(Mdl):
                if JournalBatch.objects.filter(source=kind, source_id__startswith=f'{d.pk}-').exists():
                    continue
                ref = getattr(d, 'number', '') or getattr(d, 'supplier_ref', '') or d.pk
                if apply:
                    payment_journal(kind, d, d.paid, d.paid_on or d.date)
                self.stdout.write(f'{sch}: payments – {ref}: journal of {d.paid:,.2f} paid' + (' made' if apply else ' to make'))

    def balances(self, sch, apply):
        try:
            from ZeoMasters import ledger as LG
        except ImportError:
            return
        if apply:
            n = LG.refresh_all()
            self.stdout.write(f'{sch}: balances – worked out again ({n})')
        else:
            self.stdout.write(f'{sch}: balances – would be worked out again with the Accounting documents')
