"""v1.106.5 one tax-invoice number per document across the apps.

Three apps issue tax invoices and credit notes: Accounting (ZeoLedger.Document), Sales when invoices are not made in Accounting
(ZeoSales.TaxInvoice) and Projects billing (ZeoProjects.BillDocument). Each had its own counter, all starting at INV-00001, so a
company using two of them issued two tax invoices with the same number – a UAE tax invoice needs one unique, sequential number.

`taken(number)` tells whether any of them already used a number; `free(next_fn)` takes numbers from an app's counter until one is
free. `duplicates()` lists the numbers used twice (manage.py invoice_number_check).
"""
from django.apps import apps

# (app label, model, number field, filter) – the documents that carry a tax-invoice / credit-note number
SOURCES = (
    ('ZeoLedger', 'Document', 'number', {'kind__in': ('invoice', 'credit')}, 'Accounting'),
    ('ZeoSales', 'TaxInvoice', 'number', {}, 'Sales'),
    ('ZeoProjects', 'BillDocument', 'number', {'kind': 'invoice'}, 'Projects billing'),
)
# a Projects tax invoice made in Accounting (1.106.5) is the same document as its Accounting invoice – not a second one
EXCLUDE = {('ZeoProjects', 'BillDocument'): {'sync_ref__startswith': 'ledger:'}}


def _models():
    for app_label, model, field, flt, label in SOURCES:
        try:
            m = apps.get_model(app_label, model)
        except LookupError:
            continue
        yield m, field, flt, label, EXCLUDE.get((app_label, model), {})


def taken(number, exclude=None):
    """True when a tax invoice / credit note of any app already has this number. exclude=(model, pk): the document itself."""
    number = (number or '').strip()
    if not number:
        return False
    for m, field, flt, _label, exc in _models():
        try:
            q = m.objects.filter(**{field: number}, **flt).exclude(**exc) if exc else m.objects.filter(**{field: number}, **flt)
            if exclude and exclude[0] is m:
                q = q.exclude(pk=exclude[1])
            if q.exists():
                return True
        except Exception:   # noqa: BLE001 – the app is installed but its table is not in this company yet
            continue
    return False


def free(next_fn, limit=10000):
    """the next number of an app's counter that no other app used (the counter moves past the used ones)"""
    n = next_fn()
    for _ in range(limit):
        if not taken(n):
            return n
        n = next_fn()
    return n


def duplicates():
    """[(number, [(app, count)])] – numbers used by more than one tax invoice / credit note"""
    seen = {}
    for m, field, flt, label, exc in _models():
        try:
            qs = m.objects.filter(**flt).exclude(**{field: ''})
            for num in (qs.exclude(**exc) if exc else qs).values_list(field, flat=True):
                seen.setdefault(num, {}).setdefault(label, 0)
                seen[num][label] += 1
        except Exception:   # noqa: BLE001
            continue
    return sorted((n, sorted(c.items())) for n, c in seen.items() if sum(c.values()) > 1)
