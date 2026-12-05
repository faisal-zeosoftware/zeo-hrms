"""One-time correction for companies made before 1.106.16 (QA 11: country rules).

    python manage.py zeo_fix_1_107_1_country                       # every company and the company template, dry run: lists what would change
    python manage.py zeo_fix_1_107_1_country --schema acme --apply

kuwait  the standard Kuwait rule set (KW-LL6-2010) paid a resignation in full and nothing for less than a year of service. It gets
        the shares of art. 53 (nothing under 3 years, 1/2 for 3 – 5, 2/3 for 5 – 10, all after) – an end by the employer then pays for any
        service, pro rata (art. 51). A rule set that already has resignation shares (changed by the company) is left as it is.
currency a company outside the UAE (Saudi Arabia, Qatar, Oman, Kuwait, India …) had AED as the currency of Accounting, Sales, Purchase,
        Inventory, POS and the other apps. They get the company currency (its own, else its country's). Not changed – listed to check by
        hand – when Accounting already has entries in the company currency as a foreign currency (with an exchange rate to AED).
india   the GST codes of the India accounting pack (IN-GST18, IN-IGST18-P …) were not marked as GST: the invoices posted CGST / SGST without
        their GST head (GSTR-3B showed no tax) and in the UAE VAT 201 boxes. The codes are marked (with their SGST / IGST accounts) and the
        lines already posted get their head (by the CGST / SGST / IGST account) and leave the UAE boxes.
"""
from django.core.management.base import BaseCommand
from django_tenants.utils import get_tenant_model, schema_context


class Command(BaseCommand):
    help = 'One-time correction of 1.106.16: Kuwait end-of-service indemnity on resignation.'

    def add_arguments(self, parser):
        parser.add_argument('--schema')
        parser.add_argument('--part', choices=('kuwait', 'currency', 'india'), action='append')
        parser.add_argument('--apply', action='store_true', help='make the changes (without it: only list them)')

    def handle(self, *args, **o):
        schemas = [o['schema']] if o.get('schema') else list(
            get_tenant_model().objects.exclude(schema_name='public').values_list('schema_name', flat=True))
        from django.db import connection
        with connection.cursor() as c:   # the company template too: the companies copied from it get the rule set as it is there
            c.execute("select nspname from pg_namespace where nspname like 'zeo_template%%'")
            schemas += [r[0] for r in c.fetchall() if r[0] not in schemas and not o.get('schema')]
        n = 0
        for sch in schemas:
            try:
                with schema_context(sch):
                    parts = o.get('part') or ['kuwait', 'currency', 'india']
                    if 'kuwait' in parts:
                        n += self.kuwait(sch, o.get('apply'))
                    if 'currency' in parts and not sch.startswith('zeo_template'):
                        n += self.currency(sch, o.get('apply'))
                    if 'india' in parts:
                        n += self.india(sch, o.get('apply'))
            except Exception as e:   # noqa: BLE001 – a company not migrated yet
                self.stdout.write(f'{sch}: skipped ({str(e)[:80]})')
        self.stdout.write(f'{n} change(s) ' + ('corrected.' if o.get('apply') else 'to correct. Dry run – add --apply to make the changes.'))

    def kuwait(self, sch, apply):
        from OrgStructure.models import CountryPolicy
        from OrgStructure.seed import KW_RESIGNATION_SHARE, STANDARD
        std = next(d for d in STANDARD if d['code'] == 'KW-LL6-2010')['gratuity']
        n = 0
        for p in CountryPolicy.objects.filter(code='KW-LL6-2010'):
            g = dict(p.gratuity or {})
            if g.get('resignation_share'):
                continue
            n += 1
            if apply:
                g['resignation_share'] = KW_RESIGNATION_SHARE
                g.setdefault('note', std['note'])
                p.gratuity = g
                p.save(update_fields=['gratuity'])
            self.stdout.write(f'{sch}: Kuwait rule set – resignation shares of art. 53 ' + ('added' if apply else 'to add'))
        if n:
            from CountryPack.services import clear_cache
            clear_cache(sch)
        return n

    def currency(self, sch, apply):
        from CountryPack.services import CURRENCY_SETTINGS, settings_in_aed
        # the apps' settings only – an expense policy in AED may be meant (travel to the UAE): new companies get theirs at set-up
        cur, rows = settings_in_aed(sch, labels=[x for x in CURRENCY_SETTINGS if x != 'ExpenseManagement.ExpensePolicy'])
        if not rows:
            return 0
        names = ', '.join(sorted({l.split('.')[1] for l, _ in rows}))
        try:
            from ZeoLedger.models import EntryLine
            foreign = EntryLine.objects.filter(currency=cur).exists()
        except Exception:   # noqa: BLE001 – no Accounting in this company
            foreign = False
        if foreign:
            self.stdout.write(f'{sch}: currency – NOT changed: Accounting has entries in {cur} as a foreign currency; settings in AED: {names}. Check with the accountant.')
            return 0
        if apply:
            for _label, row in rows:
                row.currency = cur
                row.save(update_fields=['currency'])
        self.stdout.write(f'{sch}: currency AED → {cur} ' + ('set' if apply else 'to set') + f' in {names}')
        return len(rows)

    def india(self, sch, apply):
        try:
            from ZeoLedger.models import EntryLine, GLAccount, Tax
            taxes = list(Tax.objects.filter(code__startswith='IN-', gst=False))
        except Exception:   # noqa: BLE001 – no Accounting in this company
            return 0
        if not taxes:
            return 0
        acc = {a.code: a for a in GLAccount.objects.filter(code__in=('1351', '1352', '1353', '2211', '2212', '2213'))}
        head = {'2211': 'CGST', '1351': 'CGST', '2212': 'SGST', '1352': 'SGST', '2213': 'IGST', '1353': 'IGST'}
        lines = EntryLine.objects.filter(tax__in=taxes)
        n_lines = lines.count()
        if apply:
            from django.db import transaction
            with transaction.atomic():
                for t in taxes:
                    t.gst = True
                    sale = t.use != 'purchase'
                    t.sgst_account = t.sgst_account or acc.get('2212' if sale else '1352')
                    t.igst_account = t.igst_account or acc.get('2213' if sale else '1353')
                    t.save(update_fields=['gst', 'sgst_account', 'igst_account'])
                lines.exclude(vat_box='').update(vat_box='')
                for code, h in head.items():
                    if code in acc:
                        lines.filter(tax_base__isnull=True, gst_head='', account=acc[code]).update(gst_head=h)
        self.stdout.write(f'{sch}: India – {len(taxes)} GST code(s) ' + ('marked' if apply else 'to mark') + f', {n_lines} posted line(s) ' +
                          ('given their GST head' if apply else 'to give their GST head'))
        return len(taxes)
