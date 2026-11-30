"""v1.101.2 – the country's standard tax codes, units and payment terms for companies that use the ERP apps.

Until 1.101.2 they were loaded only with a CRM industry pack, so a company that switched on Accounting, Sales, Purchase, Inventory, POS,
Garage, Manufacturing or Job Costing without CRM had no tax codes and its items sold without VAT. From 1.101.2 they are loaded when one of
those apps is activated; this command does it once for the companies that have them already. It only ADDS what is missing.

    python manage.py seed_masters                 # every company with an ERP app switched on (dry run: lists what it would add)
    python manage.py seed_masters --apply
    python manage.py seed_masters --schema <schema> --apply --items-without-tax
          --items-without-tax also gives the default tax code to the items that are sold and have none (the company decides – it changes
          the VAT of their next sales and purchases; documents already posted stay as they are)
"""
from django.core.management.base import BaseCommand
from django_tenants.utils import get_tenant_model, schema_context

ERP = ('ZeoLedger', 'ZeoSales', 'ZeoPurchase', 'ZeoInventory', 'ZeoPOS', 'ZeoGarage', 'ZeoMfg', 'ZeoJobCost')


class Command(BaseCommand):
    help = 'Load the missing standard tax codes, units and payment terms in companies that use the ERP apps (dry run unless --apply).'

    def add_arguments(self, p):
        p.add_argument('--schema', default='')
        p.add_argument('--apply', action='store_true')
        p.add_argument('--items-without-tax', action='store_true')

    def handle(self, *a, **o):
        from django.db import transaction
        from zeo.appkit.engine import REGISTRY
        T = get_tenant_model()
        qs = T.objects.exclude(schema_name='public')
        if o['schema']:
            qs = qs.filter(schema_name=o['schema'])
        for t in qs.order_by('schema_name'):
            with schema_context(t.schema_name):
                try:
                    on = [lb for lb in ERP if lb in REGISTRY and REGISTRY[lb].settings_model.objects.filter(activated_at__isnull=False).exists()]
                except Exception:   # noqa: BLE001 – a company whose tables are not there yet
                    continue
                if not on:
                    continue
                from ZeoMasters.models import Product, TaxCode
                from ZeoMasters.seed import country_code, seed
                had = TaxCode.objects.count()
                cc = country_code()
                with transaction.atomic():
                    res = seed(cc)
                    n_items = 0
                    if o['items_without_tax']:
                        d = TaxCode.objects.filter(is_default=True, is_active=True).first()
                        if d is not None:
                            n_items = Product.objects.filter(is_active=True, is_sold=True, tax__isnull=True).update(tax=d)
                    if not o['apply']:
                        transaction.set_rollback(True)
                self.stdout.write(f'{t.schema_name} ({cc}; {", ".join(on)}): tax codes before {had}; '
                                  f'{"added" if o["apply"] else "would add"} {len(res["added"])}'
                                  + (f'; items given the default tax: {n_items}' if o['items_without_tax'] else ''))
