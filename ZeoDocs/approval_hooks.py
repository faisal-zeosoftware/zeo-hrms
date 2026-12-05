"""v1.106.17 – other apps follow the approval of a Document Center document kept in one of their record folders (a supplier invoice
in the folder of its bill). An app registers a handler for its folder key ('k:purchase:bill'); the handler gets the record id, the
event (submitted, approved, returned, rejected) and the document. A handler never stops the approval: its errors are logged."""
import logging

log = logging.getLogger(__name__)
_H = {}


def on_approval(provider, fn):
    _H.setdefault(provider, [])
    if fn not in _H[provider]:
        _H[provider].append(fn)


def fire(doc, event, note=''):
    try:
        f = doc.folder
        if f is None or f.kind != 'record' or not f.record_id:
            return
        for fn in _H.get(f.provider, ()):
            try:
                fn(f.record_id, event, doc, note)
            except Exception:   # noqa: BLE001
                log.exception('document approval hook %s', f.provider)
    except Exception:   # noqa: BLE001
        log.exception('document approval hook')
