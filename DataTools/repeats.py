"""v1.107.2 (N1): a row already imported from a file is not imported again.

Importing the same file twice saved every row twice (family members, qualifications, leave, requests, invoices, orders …). Each row
saved by an import is now kept as a fingerprint (its values, ignoring case, spaces and empty columns) with the record it made. The
check and the import refuse a row whose fingerprint was imported before into this list and whose record still exists:
"Imported before on 05/12/2026 (row 4) – leave it out, or choose Import again". The window can send "allow_repeats": true for a
file that really holds the same rows again (two identical sales on one day …)."""
import hashlib
import json
import logging

log = logging.getLogger(__name__)
SKIP = ('row_offset', 'prior_rows', 'batch')


def _norm(v):
    if v is None:
        return ''
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip().lower()
    if s.startswith('data:'):   # a file column: its content counts, not its data URI header
        return hashlib.sha1(s.encode()).hexdigest()
    return ' '.join(s.split())


def fingerprint(row):
    if not isinstance(row, dict):
        return ''
    clean = {str(k).strip().lower(): _norm(v) for k, v in row.items() if k not in SKIP and _norm(v) not in ('', [])}
    if not clean:
        return ''
    return hashlib.sha1(json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _exists(model_label, record_id):
    if not model_label or not record_id:
        return True
    try:
        from django.apps import apps
        m = apps.get_model(model_label)
        return m._default_manager.filter(pk=record_id).exists()
    except Exception:   # noqa: BLE001
        return True


def earlier(endpoint, rows, allow=False):
    """{index in rows: message} for the rows imported before (record still there)"""
    if allow:
        return {}
    try:
        from .models import ImportedRow
    except Exception:   # noqa: BLE001
        return {}
    fps = {i: fingerprint(r) for i, r in enumerate(rows)}
    want = {f for f in fps.values() if f}
    if not want:
        return {}
    hits = {}
    for x in ImportedRow.objects.filter(endpoint=endpoint, fingerprint__in=want).order_by('at'):
        if x.fingerprint not in hits and _exists(x.model, x.record_id):
            hits[x.fingerprint] = x
    out = {}
    from Translations.i18n import tr
    for i, f in fps.items():
        x = hits.get(f)
        if x is not None:
            out[i] = tr('Imported before on {0} (row {1} of that file) – leave this row out, or choose “Import again” to add it a second time.',
                        x.at.strftime('%d/%m/%Y'), x.row)
    return out


def keep(endpoint, model_label, rows, results, batch_id=None):
    """after a committed import: the fingerprints of the rows saved"""
    try:
        from .models import ImportedRow
        objs = []
        for r, res in zip(rows, results):
            if not res.get('ok'):
                continue
            f = fingerprint(r)
            if f:
                objs.append(ImportedRow(endpoint=endpoint, fingerprint=f, model=model_label or '', record_id=str(res.get('id') or ''),
                                        batch_id=batch_id, row=int(res.get('row') or 0)))
        if objs:
            ImportedRow.objects.bulk_create(objs, batch_size=500)
    except Exception:   # noqa: BLE001 – never fails the import
        log.exception('imported rows')
