"""v1.107.15 yearly leave grants (sick leave 90 days …) that 1.107.14 dated in the month of go-live.

1.107.14 grants the yearly entitlements as soon as a company goes live (grant_yearly_now). The grant was dated the 1st of the month of
go-live, not the first month of the leave year in which the employee was eligible: a sick leave on an earlier day of the year was
refused ("Not enough Sick Leave: balance 0 days") and the accrual of an earlier month found the year's grant made and gave nothing.

    python manage.py zeo_fix_1_107_15_yearly_grants            list them in every company
    python manage.py zeo_fix_1_107_15_yearly_grants --apply    move each grant to the date 1.107.15 gives it

Only the date of the ledger line moves; the balance stays the same. A grant made by the month-end accrual is already in its month and
is left alone. Running it twice changes nothing.
"""
from django.core.management.base import BaseCommand
from django.db import transaction


class Command(BaseCommand):
    help = 'Yearly leave grants dated in the month of go-live by 1.107.14: list, or --apply to move them to the right date.'

    def add_arguments(self, p):
        p.add_argument('--apply', action='store_true')
        p.add_argument('--schema', default='')

    def handle(self, *a, **o):
        from django_tenants.utils import get_tenant_model, schema_context
        schemas = [o['schema']] if o['schema'] else [s for s in get_tenant_model().objects.exclude(schema_name='public')
                                                       .values_list('schema_name', flat=True) if 'template' not in s]
        found = moved = 0
        for sch in schemas:
            with schema_context(sch):
                try:
                    from LeavePolicy import engine as E
                    from LeavePolicy.models import LeaveLedger
                    from EmpManagement.models import emp_master
                except Exception as e:   # noqa: BLE001
                    self.stdout.write(f'{sch}: skipped ({e})')
                    continue
                qs = LeaveLedger.objects.filter(kind='accrual', note__contains='for the leave year')
                for row in qs.order_by('id'):
                    ca = row.created_at.date() if row.created_at else None
                    if not ca or (ca.year, ca.month) != (row.date.year, row.date.month) or row.date.day != 1:
                        continue   # made by a month-end accrual (after its month): in its place
                    emp = emp_master.objects.filter(pk=row.employee_id).first()
                    p = emp and E.policy_for(emp)
                    if not p:
                        continue
                    line = next((ln for ln in E.emp_lines(emp, p) if ln.leave_type_id == row.leave_type_id and ln.accrual == 'yearly'), None)
                    if line is None:
                        continue
                    y0, y1 = E.leave_year(p, row.date, emp)
                    new = E.yearly_grant_date(emp, line, y0, row.date)
                    if new >= row.date:
                        continue
                    found += 1
                    self.stdout.write(f'{sch}: {emp.emp_code} leave type {row.leave_type_id}: {row.days:g} days dated '
                                      f'{row.date:%d/%m/%Y} → {new:%d/%m/%Y}')
                    if o['apply']:
                        with transaction.atomic():
                            row.date = new
                            row.note = (row.note + ' · dated from the start of eligibility (1.107.15)')[:255]
                            row.save(update_fields=['date', 'note'])
                        moved += 1
        self.stdout.write(f'{found} grant(s) found, {moved} moved.' + ('' if o['apply'] else ' Run with --apply to move them.'))
