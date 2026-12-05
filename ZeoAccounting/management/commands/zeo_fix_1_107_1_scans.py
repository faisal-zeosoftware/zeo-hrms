"""v1.106.17 – the data left by the problems fixed in 1.106.17 (QA 3/16 – document scan → Document Center → transaction → approval).
Lists by default; --apply makes the changes.

    python manage.py zeo_fix_1_107_1_scans                          # every company: what was found
    python manage.py zeo_fix_1_107_1_scans --schema acme --apply    # one company, correct it
    python manage.py zeo_fix_1_107_1_scans --only scans

scans      documents read with Document Capture before 1.106.17 kept the scanned file in Document Capture only: the quotation, order,
           request or supplier bill it made had no file, so the scan was not in the record's folder of the Document Center (nor the
           partner's) and could not be copied there for approval. --apply attaches each scan to the record it made.
sales_vat  Sales lines typed without an item (labour, a fee, a service) had no VAT code: 0 VAT. --apply gives the lines not invoiced yet
           the standard rate (SR) and works out their order's totals again. Lines already invoiced are listed only – issue a VAT
           debit note for them where the supply was standard-rated.

Safe to run again: what was corrected is not found again.
"""
from django.core.management.base import BaseCommand
from django_tenants.utils import get_tenant_model, schema_context

PARTS = ('scans', 'sales_vat')


class Command(BaseCommand):
    help = 'Correct the data of the problems fixed in 1.106.17.'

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

    def scans(self, apply):
        from DocCapture.models import CaptureJob
        from DocCapture.views import attach_scan
        n = done = 0
        for j in CaptureJob.objects.filter(status='created').exclude(file='').exclude(file__isnull=True).order_by('pk'):
            res = {'link': j.target_link, 'id': j.target_id}
            if j.target == 'purchase.bill':
                from ZeoPurchase.models import Bill
                b = Bill.objects.filter(order_id=j.target_id, supplier_ref=j.target_number).order_by('-pk').first()
                if b is None:
                    continue
                res['bill_id'] = b.pk
            n += 1
            self.stdout.write(f'   job {j.pk}: {j.source_name} → {j.target_number or j.target}')
            if apply and attach_scan(j.created_by, j, res):
                done += 1
        self.stdout.write(f'   scans: {n} found' + (f', {done} attached (or attached already)' if apply else ''))

    def sales_vat(self, apply):
        from ZeoSales import services as S
        from ZeoSales.models import OrderLine
        qs = OrderLine.objects.filter(product__isnull=True, tax_code='').exclude(row_type__in=('section', 'note', 'text')).exclude(net=0)
        fix, listed, orders = 0, 0, set()
        for ln in qs.select_related('order').order_by('order_id', 'pk'):
            o = ln.order
            no = o.number or getattr(o, 'quote_number', '') or o.pk
            if ln.invoiced_qty:
                listed += 1
                self.stdout.write(f'   {no}: "{ln.description[:50]}" net {ln.net} – invoiced already without VAT (listed only)')
                continue
            fix += 1
            self.stdout.write(f'   {no}: "{ln.description[:50]}" net {ln.net} – no VAT code')
            if apply:
                ln.tax_code = 'SR'
                S.price_line(ln)
                ln.save()
                orders.add(o.pk)
        if apply:
            from ZeoSales.models import Order
            for o in Order.objects.filter(pk__in=orders):
                S.totals(o)
        self.stdout.write(f'   sales_vat: {fix} line(s) not invoiced' + (' – given SR' if apply else '') + f', {listed} invoiced (listed only)')
