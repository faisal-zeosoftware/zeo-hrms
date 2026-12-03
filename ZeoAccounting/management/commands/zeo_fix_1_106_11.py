"""One-time corrections for companies made before 1.106.11 (1.106.10 bulk test).

    python manage.py zeo_fix_1_106_11                       # every company, dry run: lists what would change
    python manage.py zeo_fix_1_106_11 --schema acme --apply

codes      a company copied from the ready company template (fast_install, cloud sign-up) kept the template's code suffix on
           its departments, designations, categories and leave types (SAL-ZEO, AL-ZEO). They get the company's own suffix
           (SAL-ADE for "adeptbulktest"), as a company made with the migrations always had. A code whose new form is taken
           already is left as it is. Import files that use the old codes need the new ones afterwards.
customers  the Projects customer list of a company with business partners but no Projects customer yet (the copy stopped at the
           first partner whose e-mail Projects refused) is filled from the partners with the customer role.
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django_tenants.utils import get_tenant_model, schema_context

TEMPLATE_SUFFIX = 'ZEO'


class Command(BaseCommand):
    help = 'One-time corrections of 1.106.11: template code suffix, Projects customers.'

    def add_arguments(self, parser):
        parser.add_argument('--schema')
        parser.add_argument('--part', choices=('codes', 'customers'), action='append')
        parser.add_argument('--apply', action='store_true', help='make the changes (without it: only list them)')

    def handle(self, *args, **o):
        parts = o.get('part') or ['codes', 'customers']
        schemas = [o['schema']] if o.get('schema') else list(
            get_tenant_model().objects.exclude(schema_name='public').exclude(schema_name__startswith='zeo_template')
            .values_list('schema_name', flat=True))
        for sch in schemas:
            with schema_context(sch):
                if 'codes' in parts:
                    self.codes(sch, o.get('apply'))
                if 'customers' in parts:
                    self.customers(sch, o.get('apply'))
        if not o.get('apply'):
            self.stdout.write('Dry run – add --apply to make the changes.')

    def codes(self, sch, apply):
        from django.apps import apps
        from OrganisationManager.defaults import RETAG, _suffix, retag_codes
        new = _suffix(sch)
        if new == TEMPLATE_SUFFIX:
            self.stdout.write(f'{sch}: codes – the company suffix is {new} itself, nothing to change')
            return
        found = {}
        for label, field in RETAG:
            try:
                n = apps.get_model(label).objects.filter(**{f'{field}__endswith': f'-{TEMPLATE_SUFFIX}'}).count()
            except LookupError:
                continue
            if n:
                found[label] = n
        if not found:
            self.stdout.write(f'{sch}: codes – none end in -{TEMPLATE_SUFFIX}')
            return
        if apply:
            done = retag_codes('zeo_template', sch)
            self.stdout.write(f'{sch}: codes -{TEMPLATE_SUFFIX} → -{new}: {done}')
        else:
            self.stdout.write(f'{sch}: codes ending in -{TEMPLATE_SUFFIX} (would become -{new}): {found}')

    def customers(self, sch, apply):
        try:
            from ZeoProjects.models import Customer
            from ZeoProjects.views import customers_from_partners
        except Exception as ex:   # noqa: BLE001 – Projects not installed
            self.stdout.write(f'{sch}: customers – skipped ({ex})')
            return
        if Customer.objects.exists():
            self.stdout.write(f'{sch}: customers – the Projects list has customers already')
            return
        if not apply:   # v1.106.12 the count (it said "--apply fills it" also when no partner has the customer role)
            try:
                from ZeoMasters.models import Partner
                from ZeoMasters.partners import role_codes
                n = sum(1 for p in Partner.objects.filter(status__in=('active', 'approved', '')).exclude(merged_into__isnull=False)[:2000]
                        if 'customer' in role_codes(p))
            except Exception:   # noqa: BLE001
                n = None
            self.stdout.write(f'{sch}: customers – the Projects list is empty; ' + (
                'no business partner has the customer role – nothing to fill' if n == 0 else
                f'--apply fills it from the business partners ({n} with the customer role)' if n else '--apply fills it from the business partners'))
            return
        with transaction.atomic():
            n = customers_from_partners()
        self.stdout.write(f'{sch}: customers – {n} made from the business partners')
