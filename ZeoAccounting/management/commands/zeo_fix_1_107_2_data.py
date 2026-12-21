"""Find (and where safe, correct) the data left by the problems fixed in 1.107.2 (QA 5/16 – data and transactions, on 1.107.1).
Lists by default; --apply makes the changes that are safe to make automatically.

    python manage.py zeo_fix_1_107_2_data                          # every company: what was found
    python manage.py zeo_fix_1_107_2_data --schema acme --apply    # one company, correct it
    python manage.py zeo_fix_1_107_2_data --only trn

svo_counter  Customer (VO) and subcontract (SVO) variations shared one counter, so each series has gaps. --apply starts the SVO
             counter of its own after the highest SVO number given (1.107.2 also does this by itself on the first new SVO).
             Numbers already given are kept.
trn          Business partners (and Property owners / vendors) whose TRN does not pass the check of their country ("N/A", a name
             brought from a linked record or an import). Since 1.107.2 such a partner can be saved, blocked and archived again (only a
             new or changed TRN is checked); the list is for correcting them – the right TRN has to be typed by a person.

Safe to run again.
"""
import re

from django.apps import apps
from django.core.management.base import BaseCommand
from django_tenants.utils import schema_context

PARTS = ('svo_counter', 'trn')


def _svo(out, apply):
    try:
        Variation = apps.get_model('ZeoJobCost', 'Variation')
        from ZeoJobCost.app import app
    except (LookupError, ImportError):
        return 0
    Seq = app.sequence_model
    nums = [int(m.group(1)) for n in Variation.objects.filter(number__startswith='SVO-').values_list('number', flat=True)
            for m in [re.search(r'(\d+)$', n or '')] if m]
    if not nums:
        return 0
    top = max(nums)
    row = Seq.objects.filter(kind='variation_sub').first()
    if row is not None and row.last >= top:
        return 0
    out(f'    SVO counter: {"set to" if apply else "would start after"} {top} (highest SVO number given)')
    if apply:
        Seq.objects.update_or_create(kind='variation_sub', defaults={'last': top})
    return 1


def _trn(out):
    from ZeoMasters.accounting import TAX_RULES, clean_tax_id
    try:
        from ZeoMasters.seed import country_code
        cc = (country_code() or 'AE').upper()
    except Exception:   # noqa: BLE001
        cc = 'AE'
    n = 0
    Partner = apps.get_model('ZeoMasters', 'Partner')
    for p in Partner.objects.exclude(tax_id='').only('pk', 'name', 'number', 'tax_id', 'country', 'country_code'):
        t = p.tax_id
        if clean_tax_id(p):
            n += 1
            out(f'    partner {p.number or p.pk} {p.name}: TRN "{t}"')
    rule = TAX_RULES.get(cc)
    for label, model in (('ZeoProperty', 'Owner'), ('ZeoProperty', 'Vendor')):
        try:
            M = apps.get_model(label, model)
        except LookupError:
            continue
        for pk, name, t in M.objects.exclude(tax_id='').values_list('pk', 'name', 'tax_id'):
            v = re.sub(r'[\s\-]', '', t or '').upper()
            if rule and v and not rule[0].match(v):
                n += 1
                out(f'    {model.lower()} {pk} {name}: TRN "{t}"')
    return n


class Command(BaseCommand):
    help = 'v1.107.2 – find / correct data left by the problems fixed in 1.107.2'

    def add_arguments(self, p):
        p.add_argument('--schema')
        p.add_argument('--apply', action='store_true')
        p.add_argument('--only', choices=PARTS)

    def handle(self, *a, **o):
        Company = apps.get_model('UserManagement', 'Company')
        qs = Company.objects.exclude(schema_name__in=('public', 'zeo_template'))
        if o.get('schema'):
            qs = qs.filter(schema_name=o['schema'])
        parts = (o['only'],) if o.get('only') else PARTS
        for c in qs.order_by('schema_name'):
            self.stdout.write(f'== {c.schema_name}')
            with schema_context(c.schema_name):
                for part in parts:
                    try:
                        n = _svo(self.stdout.write, o['apply']) if part == 'svo_counter' else _trn(self.stdout.write)
                        self.stdout.write(f'  {part}: {n}')
                    except Exception as e:   # noqa: BLE001 an app not installed in this company
                        self.stdout.write(f'  {part}: skipped ({type(e).__name__}: {e})')
