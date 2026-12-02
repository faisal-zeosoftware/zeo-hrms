"""v1.106.5 tax-invoice / credit-note numbers used by more than one document (Accounting, Sales, Projects billing) in each company.

    python manage.py invoice_number_check                 # every company
    python manage.py invoice_number_check --schema <co>   # one company

Before 1.106.5 each app had its own counter, so a company using two of them may have issued two tax invoices with one number. ZEO does
not renumber issued invoices: correct them with your tax adviser (a credit note and a new invoice under a new number)."""
from django.core.management.base import BaseCommand
from django_tenants.utils import schema_context


class Command(BaseCommand):
    help = 'List tax-invoice numbers used by more than one document (Accounting, Sales, Projects billing).'

    def add_arguments(self, p):
        p.add_argument('--schema', default='')

    def handle(self, *a, **o):
        from UserManagement.models import company
        from ZeoMasters.docnumbers import duplicates
        qs = company.objects.exclude(schema_name='public')
        if o['schema']:
            qs = qs.filter(schema_name=o['schema'])
        found = 0
        for co in qs:
            with schema_context(co.schema_name):
                rows = duplicates()
            for number, where in rows:
                found += 1
                self.stdout.write(f'{co.schema_name}: {number} – ' + ', '.join(f'{app} ×{n}' for app, n in where))
        self.stdout.write(self.style.SUCCESS('No number is used twice.') if not found else self.style.WARNING(f'{found} number(s) used twice.'))
