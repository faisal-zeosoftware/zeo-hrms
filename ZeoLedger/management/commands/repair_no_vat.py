"""v1.106.9 – companies in a country without VAT (Qatar, Kuwait) that Accounting still treats as "VAT registered" (README-UPDATE 247.2).

    python manage.py repair_no_vat            list them
    python manage.py repair_no_vat --apply    untick "VAT registered" and set the tax country to the company's (Accounting › Settings)
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Untick "VAT registered" in companies of a country without VAT (Qatar, Kuwait)'

    def add_arguments(self, p):
        p.add_argument('--apply', action='store_true')
        p.add_argument('--schema', default='')

    def handle(self, *args, **o):
        from django.db import connection
        from django_tenants.utils import schema_context
        from UserManagement.models import company as Company
        from ZeoCloud.services import TEMPLATE
        connection.set_schema_to_public()
        qs = Company.objects.exclude(schema_name__in=('public', TEMPLATE)).order_by('id')
        if o['schema']:
            qs = qs.filter(schema_name=o['schema'])
        found = 0
        for c in qs:
            try:
                with schema_context(c.schema_name):
                    from ZeoLedger import app as L
                    from ZeoLedger.models import LedgerSettings
                    cc = L._company_cc()
                    if cc not in L.NO_VAT_COUNTRIES:
                        continue
                    st = LedgerSettings.objects.order_by('id').first()
                    tc = {'QAT': 'QA', 'KWT': 'KW'}.get(cc, cc)
                    wrong_tc = st is not None and st.tax_country != tc
                    if st is None or not (st.vat_registered or wrong_tc):
                        continue
                    found += 1
                    line = f'{c.name} ({c.schema_name}), {cc}: ' + ' and '.join(
                        x for x in ('"VAT registered" is ticked' if st.vat_registered else '',
                                    f'tax country {st.tax_country}' if wrong_tc else '') if x)
                    if not o['apply']:
                        self.stdout.write(line)
                        continue
                    st.vat_registered = False
                    st.tax_country = tc   # v1.106.11 the returns of the company's own country (a Qatar company was offered UAE VAT 201)
                    st.save(update_fields=['vat_registered', 'tax_country'])
                    self.stdout.write(self.style.SUCCESS(f'{line} → fixed'))
            except Exception as e:   # noqa: BLE001
                self.stdout.write(self.style.ERROR(f'{c.name} ({c.schema_name}): {e}'))
        self.stdout.write(f'{found} compan{"y" if found == 1 else "ies"} ' + ('changed.' if o['apply'] else 'to change – run again with --apply.'))
