"""Enter the salary payments of paid payroll runs that have none in the books (v1.106.9, bulk test gap 6).

    python manage.py post_salary_payments                    # every company, dry run: lists what would be entered
    python manage.py post_salary_payments --schema acme --apply

From 1.106.7 to 1.106.8 a paid payroll run entered only the payroll journal in ZEO Accounting: salaries payable grew every month
and the bank never showed the salaries. For each paid run, every payslip part not journaled yet gets its payment journal
(Dr salaries payable / Cr bank or cash, dated the run's payment date) and it is posted. Parts already journaled are skipped, so the
command can run again at any time. Only with "build the journals" on (Accounting set-up) and ZEO Accounting as the books.
"""
from django.core.management.base import BaseCommand
from django_tenants.utils import get_tenant_model, schema_context


class Command(BaseCommand):
    help = 'Enter the missing salary payment journals of paid payroll runs.'

    def add_arguments(self, parser):
        parser.add_argument('--schema')
        parser.add_argument('--apply', action='store_true', help='enter them (without it: only list the runs)')

    def handle(self, *args, **o):
        schemas = [o['schema']] if o.get('schema') else list(get_tenant_model().objects.exclude(schema_name='public').values_list('schema_name', flat=True))
        for sch in schemas:
            with schema_context(sch):
                try:
                    from PayrollManagement.models import PayrollRun
                    from PayrollPlus.pay_journal import _journaled, enabled
                    from ZeoAccounting import services as AS
                except Exception as ex:   # noqa: BLE001 – an app not installed in this company
                    self.stdout.write(f'{sch}: skipped ({ex})')
                    continue
                if not enabled() or not AS.zeo_books() or AS.settings().connector in ('odoo', 'zoho'):
                    self.stdout.write(f'{sch}: skipped (journals not built into ZEO Accounting)')
                    continue
                runs = [r for r in PayrollRun.objects.filter(status='paid').order_by('year', 'month', 'pk') if not _journaled(r.pk)]
                for r in runs:
                    self.stdout.write(f'{sch}: run {r.pk} {r.year}-{r.month:02d} – ' + ('entering' if o.get('apply') else 'no salary payment journal'))
                    if o.get('apply'):
                        AS._pay_journal_quiet(r)
                self.stdout.write(f'{sch}: {len(runs)} paid run(s) without salary payments' + ('' if o.get('apply') else ' (dry run – add --apply)'))
