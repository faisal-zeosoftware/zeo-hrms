"""v1.107.2 – the data left by the problems fixed in 1.107.2 (QA 3/16 round on 1.107.1). Lists by default; --apply makes the changes.

    python manage.py zeo_fix_1_107_2_processes                          # every company: what was found
    python manage.py zeo_fix_1_107_2_processes --schema acme --apply    # one company, correct it
    python manage.py zeo_fix_1_107_2_processes --only pos_accounts

pos_accounts  POS posted gift cards to 2450, tips to 2470 and staff meals to 6150 – the codes of "Rent received in advance",
              "Government fees collected" (Property) and "Gratuity expense" (Payroll). In a company with Property or Payroll the two
              were mixed in one account (the test: 30,000 of advance rent shown as gift cards). --apply moves POS to 2455, 2475 and
              6165 (made in the chart), moves the gift cards still open from 2450 to 2455 with a journal, gives 2450 / 2470 / 6150 back
              their names, and lists the tips and staff meals already posted for the accountant to reclassify.

asset_gl      With Asset Management and Accounting both on, Accounting's "Fixed assets in the books" stayed off: depreciation runs were
              posted and assets disposed with nothing in the ledger. --apply switches it on and lists the
              asset cards not in the books ("Post to the books" on each) and the depreciation runs posted without a journal (Reverse, then
              Post again).

air_alloc     Air ticket allocations entered by HR started with nothing left, so the employee's request was refused. --apply gives
              each such allocation (never used by a ticket request, not by the end-of-service payout) its full amount.

finance_eos   Finance could not open a final settlement to check it. --apply gives the groups "Payroll journals – manager" and
              "Payroll journals – accountant" the right to see and check settlements (the manager also pays them). The update's
              migrate does the same.

settlement_pay  A paid final settlement made no payment journal: "Final settlement payable" stayed open and the bank did not show the
              payment. --apply makes the missing journal (Dr Final settlement payable / Cr bank, dated the day paid).

expenses      Expense claims journals used the HR chart's codes: refused by ZEO Accounting (account not in the chart), and taxi / fuel claims
              were booked on End-of-service benefits (6150) / Leave salary (6160). Direct reimbursements made no payment journal.
              --apply cancels and builds again the expense journals not posted yet, makes the missing reimbursement journals and lists
              posted journals that used 6150 / 6160 for claims (reclassify those by a journal).

new_hires     Employees made from a recruitment offer without branch / department / designation were left out of the payroll run and of
              branch HR. --apply fills them from the job opening (or its requisition).

Safe to run again: a company already moved is not found again.
"""
from decimal import Decimal

from django.core.management.base import BaseCommand
from django_tenants.utils import get_tenant_model, schema_context

PARTS = ('pos_accounts', 'asset_gl', 'air_alloc', 'finance_eos', 'settlement_pay', 'expenses', 'new_hires')
MOVES = (('giftcard_account', '2450', '2455', 'Gift cards (liability)', 'property', 'Rent received in advance'),
         ('tips_account', '2470', '2475', 'Tips payable', 'property', 'Government fees collected'),
         ('staff_meal_account', '6150', '6165', 'Staff meals', 'payroll', 'Gratuity expense'))


class Command(BaseCommand):
    help = 'Correct the data of the problems fixed in 1.107.2.'

    def add_arguments(self, parser):
        parser.add_argument('--schema', default=None)
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--only', default='')

    def handle(self, *args, **o):
        T = get_tenant_model()
        qs = T.objects.exclude(schema_name__in=('public', 'zeo_template'))
        if o['schema']:
            qs = qs.filter(schema_name=o['schema'])
        parts = [p for p in PARTS if not o['only'] or p in o['only'].split(',')]
        for t in qs.order_by('schema_name'):
            with schema_context(t.schema_name):
                self.stdout.write(f'== {t.schema_name}')
                for p in parts:
                    try:
                        getattr(self, p)(o['apply'])
                    except Exception as e:   # noqa: BLE001 – a company without the app
                        self.stdout.write(f'   {p}: skipped ({str(e)[:150]})')

    def pos_accounts(self, apply):
        from django.db import transaction
        from ZeoApps.services import is_active
        from ZeoPOS.models import POSSettings, GiftCard
        from ZeoLedger.models import GLAccount, EntryLine, Journal
        from ZeoLedger import services as LS
        from ZeoPOS import services as PS
        if not is_active('pos'):
            self.stdout.write('   pos_accounts: POS not used')
            return
        st = POSSettings.get()
        found = 0
        for field, old, new, pos_name, other_app, other_name in MOVES:
            if getattr(st, field) != old or not is_active(other_app):
                continue
            found += 1
            posted = EntryLine.objects.filter(account__code=old, entry__reference__startswith='POS')   # the shift's invoice POSI- / credit note POSC-
            amt = sum(((x.credit or 0) - (x.debit or 0)) for x in posted.only('debit', 'credit'))
            self.stdout.write(f'   {field}: {old} is also "{other_name}" ({other_app}) – POS moves to {new}; POS postings on {old}: {amt:.2f}')
            if not apply:
                continue
            with transaction.atomic():
                PS._acc(new, pos_name, 'expense' if field == 'staff_meal_account' else 'liability')
                setattr(st, field, new)
                st.save(update_fields=[field])
                if field == 'giftcard_account':   # the cards still open are the liability: move it
                    open_ = sum((g.balance for g in GiftCard.objects.filter(status='active')), Decimal('0'))
                    if open_:
                        j = Journal.objects.filter(kind='general', is_active=True).order_by('id').first()
                        LS.make_entry(j, __import__('datetime').date.today(), [
                            {'account': GLAccount.objects.get(code=old), 'debit': open_, 'credit': 0, 'description': 'Gift cards moved to their own account'},
                            {'account': GLAccount.objects.get(code=new), 'debit': 0, 'credit': open_, 'description': 'Gift cards still open'}],
                            narration=f'v1.107.2: POS gift cards from {old} to {new}', reference='zeo_fix_1_107_2_processes', source='manual')
                        self.stdout.write(f'      moved {open_:.2f} of open gift cards to {new}')
                a = GLAccount.objects.filter(code=old).first()
                if a is not None and a.name.strip().lower() == pos_name.lower():
                    a.name = other_name
                    a.save(update_fields=['name'])
                    self.stdout.write(f'      {old} named "{other_name}" again')
                if field != 'giftcard_account' and amt:
                    self.stdout.write(f'      reclassify {amt:.2f} of POS postings from {old} to {new} by a journal (Accounting › Journal entries)')
        self.stdout.write(f'   pos_accounts: {found} account(s) shared with another app' + (' – moved' if apply and found else ''))

    def asset_gl(self, apply):
        from ZeoApps.services import is_active, assets_in_books
        from zeo.appkit.engine import REGISTRY
        from zeo.appkit import features as FT
        if not (is_active('assets') and is_active('accounting')):
            self.stdout.write('   asset_gl: Asset Management and Accounting are not both used')
            return
        ledger = next(a for a in REGISTRY.values() if a.slug == 'zeo-ledger')
        on = FT.on(ledger, 'asset_gl')
        self.stdout.write(f'   asset_gl: "Fixed assets in the books" is {"on" if on else "off"}')
        if not on and apply and assets_in_books():
            self.stdout.write('      switched on')
        from ZeoAssets.models import AssetCard
        cards = AssetCard.objects.filter(in_books=False).exclude(status__in=('disposed', 'cwip')).exclude(purchase_cost=0)
        for c in cards[:50]:
            self.stdout.write(f'      not in the books: {c.code} {c.name} {c.purchase_cost}')
        try:
            from ZeoAssets.models import DepreciationRun as DepRun
            from ZeoLedger.models import Entry
            for r in DepRun.objects.filter(status='posted'):
                if not Entry.objects.filter(source='assets', source_ref=f'DEP{r.pk}', status='posted').exists():
                    self.stdout.write(f'      depreciation run {r.number} ({r.period_from} – {r.period_to}) has no journal – reverse it and post it again')
        except Exception as e:   # noqa: BLE001
            self.stdout.write(f'      depreciation runs: not checked ({str(e)[:80]})')

    def air_alloc(self, apply):
        from PayrollManagement.models import AirTicketAllocation, AirTicketRequest
        used = set(AirTicketRequest.objects.values_list('allocation_id', flat=True))
        rows = [a for a in AirTicketAllocation.objects.filter(remaining_amount=0, amount__gt=0, is_active=True).exclude(status='REJECTED')
                if a.pk not in used]
        self.stdout.write(f'   air_alloc: {len(rows)} allocation(s) with nothing left and never used')
        for a in rows[:50]:
            self.stdout.write(f'      {a.employee} {a.policy} {a.amount}')
        if apply:
            for a in rows:
                AirTicketAllocation.objects.filter(pk=a.pk).update(remaining_amount=a.amount)

    def finance_eos(self, apply):
        from django.contrib.auth.models import Group
        for name, codes in __import__('ZeoAccounting.services', fromlist=['FINANCE_EOS']).FINANCE_EOS.items():
            g = Group.objects.filter(name=name).first()
            have = set(g.permissions.filter(codename__in=codes).values_list('codename', flat=True)) if g else set()
            self.stdout.write(f'   finance_eos: {name}: {len(have)}/{len(codes)} settlement rights')
        if apply:
            from ZeoAccounting.services import make_roles
            make_roles()

    def settlement_pay(self, apply):
        from django.apps import apps as _apps
        from ZeoAccounting.models import JournalBatch
        S = _apps.get_model('PayrollPlus', 'ExitSettlement')
        done = set(JournalBatch.objects.filter(source='settlement_pay').exclude(status__in=('cancelled', 'reversed')).values_list('source_id', flat=True))
        rows = [s for s in S.objects.filter(status='paid', net__gt=0) if str(s.pk) not in done]
        self.stdout.write(f'   settlement_pay: {len(rows)} paid settlement(s) without a payment journal')
        for s in rows[:50]:
            self.stdout.write(f'      {s.number} {s.net} paid {s.paid_on} ref {s.payment_ref}')
        if apply:
            from PayrollPlus.pay_journal import on_settlement_paid
            from django.db import transaction
            for s in rows:
                with transaction.atomic():
                    on_settlement_paid(s)

    def expenses(self, apply):
        from ZeoAccounting.models import JournalBatch
        from ZeoAccounting import services as AS
        if not AS.zeo_books():
            self.stdout.write('   expenses: ZEO Accounting does not keep the books – nothing to do')
            return
        open_b = list(JournalBatch.objects.filter(source='expense', status__in=('ready', 'failed', 'draft')))
        self.stdout.write(f'   expenses: {len(open_b)} expense claims journal(s) not posted')
        posted = JournalBatch.objects.filter(source='expense', status='posted')
        for b in posted:
            bad = sorted({l.account for l in b.lines.all() if str(l.account) in ('6150', '6160') and (l.debit or 0)})
            if bad:
                self.stdout.write(f'      posted {b.number}: claims on {", ".join(bad)} – reclassify')
        if apply:
            from django.db import transaction
            for b in open_b:
                with transaction.atomic():
                    b.status = 'cancelled'
                    b.save(update_fields=['status'])
                    try:
                        nb = AS._rebuild_expenses(b, None)
                        self.stdout.write(f'      {b.number} built again as {nb.number}')
                        if nb.status == 'ready':
                            transaction.on_commit(lambda pk=nb.pk: AS._ledger_quiet(pk))
                    except AS.Refused as ex:
                        self.stdout.write(f'      {b.number}: {ex.message}')
        from django.apps import apps as _apps
        Rep = _apps.get_model('ExpenseManagement', 'ExpenseReport')
        n = 0
        for r in Rep.objects.filter(status='reimbursed', reimburse_via='direct', payroll_run_id__isnull=True):
            if apply:
                from django.db import transaction
                with transaction.atomic():
                    if AS.expense_paid(r):
                        n += 1
        if apply:
            self.stdout.write(f'      {n} reimbursement journal(s) made')

    def new_hires(self, apply):
        from django.apps import apps as _apps
        try:
            Offer = _apps.get_model('RecruitmentManagement', 'Offer')
        except LookupError:
            return
        rows = []
        for o in Offer.objects.filter(employee__isnull=False).select_related('employee', 'application__job__requisition'):
            e = o.employee
            job = o.application.job if o.application_id else None
            req = getattr(job, 'requisition', None)
            fill = {}
            for ef, f in (('emp_branch_id', 'branch'), ('emp_dept_id', 'department'), ('emp_desgntn_id', 'designation')):
                if getattr(e, ef + '_id', None) is None:
                    v = getattr(o, f, None) or getattr(job, f, None) or getattr(req, f, None)
                    if v is not None:
                        fill[ef] = v
            if fill:
                rows.append((e, fill))
        self.stdout.write(f'   new_hires: {len(rows)} employee(s) from offers without branch / department / designation')
        for e, fill in rows[:50]:
            self.stdout.write(f'      {e.emp_code}: ' + ', '.join(f'{k} → {v}' for k, v in fill.items()))
        if apply:
            for e, fill in rows:
                for k, v in fill.items():
                    setattr(e, k, v)
                if 'emp_branch_id' in fill and not getattr(e, 'work_location_id', None):
                    e.work_location = fill['emp_branch_id']
                e.save()
