"""Find (and where safe, correct) the data left by the problems fixed in 1.106.16 (QA re-test of 1.106.15).
Lists by default; --apply makes the changes that are safe to make automatically.

    python manage.py zeo_fix_1_107_1_numbering                          # every company: what was found
    python manage.py zeo_fix_1_107_1_numbering --schema acme --apply    # one company, correct it
    python manage.py zeo_fix_1_107_1_numbering --only wrong_year

wrong_year   With "Restart numbering every financial year" on, stock documents, purchase / sales orders, requests, returns,
             manufacturing, POS and garage documents took the year (and the counter) of the day they were entered, not of their
             own date: a goods receipt dated 20 Dec 2025 entered on 4 Jan 2026 became GRN-2026-…. Numbers already given are never
             changed (they are printed and sent) – the documents are listed so they can be explained to the auditor.
reversed_by  Stock reversals (…-R) did not record who posted them ("posted by" empty, the user is in the history). --apply copies
             the user who made the reversal into "posted by".

Safe to run again: what was corrected is not found again.
"""
import re

from django.apps import apps
from django.core.management.base import BaseCommand
from django_tenants.utils import schema_context

PARTS = ('wrong_year', 'reversed_by')
YEAR = re.compile(r'-(\d{4})-\d{3,}$')
DATE_FIELDS = ('document_date', 'date', 'order_date')


def _wrong_year(out):
    from ZeoApps import yearly
    if not yearly.is_on():
        return 0
    n = 0
    for label in sorted(yearly.APPS):
        try:
            models = apps.get_app_config(label).get_models()
        except LookupError:
            continue
        for m in models:
            names = {f.name for f in m._meta.concrete_fields}
            if 'number' not in names:
                continue
            df = next((x for x in DATE_FIELDS if x in names), None)
            if df is None:
                continue
            for pk, num, dt, d2 in m.objects.filter(number__regex=r'-[0-9]{4}-[0-9]{3,}$').values_list(
                    'pk', 'number', df, 'date' if 'date' in names and df != 'date' else df):
                on = dt or d2
                g = YEAR.search(num or '')
                if not on or not g:
                    continue
                if int(g.group(1)) != yearly.year_of(on):
                    n += 1
                    out(f'    {label}.{m.__name__} {num}: dated {on:%d/%m/%Y} (financial year {yearly.year_of(on)}) – number kept')
    return n


def _reversed_by(out, apply):
    StockDoc = apps.get_model('ZeoInventory', 'StockDoc')
    q = StockDoc.objects.filter(reversal_of__isnull=False, status='posted', posted_by__isnull=True, created_by__isnull=False)
    rows = list(q.values_list('pk', 'number', 'created_by_id'))
    for pk, num, uid in rows:
        out(f'    {num}: posted by {"set to the user who reversed it" if apply else "empty"}')
        if apply:
            StockDoc.objects.filter(pk=pk, posted_by__isnull=True).update(posted_by_id=uid)
    return len(rows)


class Command(BaseCommand):
    help = 'v1.106.16 – find / correct data left by the problems fixed in 1.106.16'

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
                        if part == 'wrong_year':
                            n = _wrong_year(self.stdout.write)
                        else:
                            n = _reversed_by(self.stdout.write, o['apply'])
                        self.stdout.write(f'  {part}: {n}')
                    except Exception as e:   # noqa: BLE001 an app not installed in this company
                        self.stdout.write(f'  {part}: skipped ({type(e).__name__}: {e})')
