"""v1.107.10 (QA 1 by hand) encashment requests that Go live made for leave years before ZEO.

A company that went live with "How leave balances start: Calculate from the joining date" on 1.107.2 – 1.107.9 had its leave years
before ZEO closed at Go live with the policy's "encash the days above the carry-forward limit": real encashment requests (status
"Pending approval", remarks "Leave year end 31/12/2024: above the carry-forward limit") for years that the old system had already
settled. Approved, they are paid with the next payroll.

    python manage.py zeo_fix_1_107_10_leave            list them in every company
    python manage.py zeo_fix_1_107_10_leave --apply    cancel the ones still waiting; the balance then keeps only the carry-forward
                                                       of the last leave year before ZEO (the rest leaves it, dated that year end,
                                                       with the note 1.107.10 writes: "Leave year before ZEO …")

Requests already approved or paid are only listed: HR decides (the money may have been paid). Running it twice changes nothing.
"""
import re
from datetime import datetime

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction

PAT = re.compile(r'^Leave year end (\d{2}/\d{2}/\d{4}): above the carry-forward limit')


class Command(BaseCommand):
    help = 'Encashment requests made at Go live for leave years before ZEO: list, or --apply to cancel the waiting ones.'

    def add_arguments(self, p):
        p.add_argument('--apply', action='store_true')
        p.add_argument('--schema', default='')

    def handle(self, *a, **o):
        from django_tenants.utils import get_tenant_model, schema_context
        schemas = [o['schema']] if o['schema'] else [s for s in get_tenant_model().objects.exclude(schema_name='public')
                                                       .values_list('schema_name', flat=True) if 'template' not in s]
        found = done = 0
        for sch in schemas:
            with schema_context(sch):
                try:
                    from LeavePolicy import engine
                    LE = apps.get_model('PayrollManagement', 'LeaveEncashment')
                except Exception:   # noqa: BLE001 – HR not installed in this company
                    continue
                live = engine.zeo_live_date()
                if not live:
                    continue
                touched = set()
                for e in LE.objects.filter(remarks__startswith='Leave year end').select_related('employee').order_by('pk'):
                    m = PAT.match(e.remarks or '')
                    if not m:
                        continue
                    ye = datetime.strptime(m.group(1), '%d/%m/%Y').date()
                    if ye >= live:
                        continue
                    if e.status == 'cancelled':
                        continue   # done before (this command or by hand)
                    found += 1
                    who = f'{e.employee.emp_code} {e.employee.emp_first_name}'
                    if e.status not in ('draft', 'pending'):
                        self.stdout.write(f'{sch}: #{e.pk} {who} {float(e.encashment_days or 0):g} days, year end {ye:%d/%m/%Y}: {e.status} – check by hand')
                        continue
                    if not o['apply']:
                        self.stdout.write(f'{sch}: #{e.pk} {who} {float(e.encashment_days or 0):g} days (AED {e.encashment_amount}), year end {ye:%d/%m/%Y}: '
                                          f'waiting – would be cancelled')
                        continue
                    with transaction.atomic():
                        e.status = 'cancelled'
                        e.remarks = (e.remarks or '') + ' · cancelled by 1.107.10: leave year before ZEO (zeo_fix_1_107_10_leave)'
                        e.save(update_fields=['status', 'remarks'])
                    touched.add((e.employee_id, e.leave_type_id))
                    done += 1
                    self.stdout.write(f'{sch}: #{e.pk} {who} {float(e.encashment_days or 0):g} days, year end {ye:%d/%m/%Y}: cancelled')
                # the balance keeps the carry-forward of the last leave year before ZEO; the days kept for the cancelled requests leave it
                L = apps.get_model('LeavePolicy', 'LeaveLedger')
                for emp_id, lt_id in sorted(touched):
                    last = L.objects.filter(employee_id=emp_id, leave_type_id=lt_id, kind='carry_forward', date__lt=live).order_by('-date').first()
                    if last is None:
                        continue
                    carried = engine._carried(emp_id, lt_id, last.date)
                    if carried is None:
                        continue
                    bal = engine.balance_on(emp_id, lt_id, last.date)
                    extra = round(bal - carried, 2)
                    if extra > 0:
                        with transaction.atomic():
                            engine.post(emp_id, lt_id, last.date, 'lapsed', -extra, move_balance=True,
                                        note=f'Leave year before ZEO (live from {live:%d/%m/%Y}): above the carry-forward limit – '
                                             f'any encashment was made outside ZEO')
                        self.stdout.write(f'{sch}: employee #{emp_id}: {extra:g} days above the {carried:g} carried at {last.date:%d/%m/%Y} taken off the balance')
        self.stdout.write(f'{found} request(s) for leave years before ZEO' + (f', {done} cancelled.' if o['apply'] else ' – run again with --apply'))
