"""v1.105.1 – the files of every app in the Documents app (user request 28 Nov 2026: "apps folders centralized in the Documents app").

Before, the Document Center showed the files of employees, projects, business partners, buildings, assets, HSE sites and CRM accounts.
Now every app of the app kit (Accounting, Sales, Purchase, Inventory, Manufacturing, Garage, Job Costing, POS, Maintenance, People,
HR operations, and the other registers of CRM, Property, Asset Management, HSE) has its folder:

    <App> › <register> › <record>      e.g.  Sales › Quotations and orders › SO-00012 – Gulf Trading
                                             Purchase › Supplier bills › BILL-00031 – Al Noor Supplies

with the files attached to that record in its app – never copied (the app's own table is read), seen with the app's own rights
(the register's view roles; its manage roles may upload). Folders are made only for records that have files, so the tree does not
fill with empty folders; a register's folder appears with its first file.

A business partner's folder also shows the files of every app's documents of that partner ("Sales – Quotations and orders",
"Purchase – Supplier bills", "Accounting – Invoices and bills" …): one place for everything about a customer or a supplier.

All of it only while the app is active (and the Documents app is on).
"""
import logging

from django.apps import apps as djapps
from django.db import connection
from django.db.models.signals import post_save

log = logging.getLogger(__name__)
_done = [False]
KIT_FILES = {}   # provider key → (file model, register kind)
ROOT_APP = {}    # an app's top folder name → its app (hidden while the app is off)
SKIP_MODELS = {'ZeoMasters.Partner', 'ZeoProperty.Building', 'ZeoAssets.AssetCard', 'ZeoHSE.Site', 'ZeoCRM.Contact'}   # their own folders already
ROOT_NAME = {'zeo-assets': 'Assets', 'zeo-hr': 'HR'}   # next to the folders those apps already had (asset cards, employees)
PARTNER_FIELDS = ('partner', 'customer', 'supplier', 'vendor', 'tenant', 'owner', 'buyer', 'party', 'client', 'account')


def _pk(app_key, kind):
    """the folder key of an app register (DocFolder.provider holds 30 characters)"""
    k = f'k:{app_key}:{kind}'
    if len(k) > 30:
        import hashlib
        k = 'k:' + hashlib.sha1(k.encode()).hexdigest()[:16]
    return k


def _label(m):
    return f'{m._meta.app_label}.{m.__name__}'


def _partner_fk(model):
    """the first foreign key of the record to a business partner (customer, supplier …)"""
    try:
        from ZeoMasters.models import Partner
    except Exception:   # noqa: BLE001
        return None
    def direct(m):
        fks = [f for f in m._meta.fields if getattr(f, 'related_model', None) is Partner]
        fks.sort(key=lambda f: PARTNER_FIELDS.index(f.name) if f.name in PARTNER_FIELDS else 99)
        return fks[0].name if fks else None
    d = direct(model)
    if d:
        return d
    for f in model._meta.fields:   # one step: a supplier bill → its purchase order → the supplier
        rm = getattr(f, 'related_model', None)
        if f.is_relation and f.many_to_one and rm is not None and rm is not model and rm._meta.app_label == model._meta.app_label:
            d = direct(rm)
            if d:
                return f'{f.name}__{d}'
    return None


def _title(r, o):
    try:
        a = str(getattr(o, r.title, '') or '').strip() if r.title else ''
        if not a or a == 'None':   # v1.105.1 (the Documents full test): a quotation has no order number yet – its quotation number
            for f in o._meta.fields:   # names the folder, not the customer alone (several quotations of one customer)
                if f.attname != r.title and (f.attname.endswith('number') or f.attname in ('code', 'reference')) and not f.is_relation:
                    v = str(getattr(o, f.attname, '') or '').strip()
                    if v and v != 'None':
                        a = v
                        break
        b = str(getattr(o, r.subtitle, '') or '').strip() if r.subtitle else ''
        if hasattr(getattr(o, r.subtitle, None), 'pk'):
            b = str(getattr(o, r.subtitle))
        t = ' – '.join(x for x in (a, b) if x and x != 'None')
        return t or str(o)
    except Exception:   # noqa: BLE001
        return str(getattr(o, 'pk', ''))


def ensure():
    """add the providers and file sources of the kit apps (once per process; the apps' registers are loaded with the URLs)"""
    if _done[0]:
        return
    try:
        from django.urls import get_resolver
        get_resolver().url_patterns   # loads every app's app.py (the registers)
        from zeo.appkit.engine import REGISTRY
        from ZeoApps.services import APP_OF_LABEL
    except Exception:   # noqa: BLE001
        log.exception('documents: app folders')
        return
    from . import linked as L
    from . import services as S
    have_models = {p[1] for p in S.PROVIDERS.values()}
    for label, app in sorted({id(a): (l, a) for l, a in REGISTRY.items()}.values(), key=lambda x: x[1].slug):
        key = APP_OF_LABEL.get(app.label) or APP_OF_LABEL.get(label)
        if not key or app.file_model is None:
            continue
        title = ROOT_NAME.get(app.slug) or (app.title if isinstance(app.title, str) else str(app.label))
        fm = _label(app.file_model)
        if app.slug not in ROOT_NAME:
            ROOT_APP[title] = key
        for r in app.regs.values():
            if r.child_of or r.model is None:   # every register (a folder appears only when a record has files)
                continue
            ml = _label(r.model)
            if ml in SKIP_MODELS or ml in have_models:
                continue
            view = tuple(dict.fromkeys(app.code(x) for x in list(r.view or ()) + list(r.manage or ())))
            write = tuple(dict.fromkeys(app.code(x) for x in (r.manage or ())))
            pk = _pk(key, r.kind)
            br = 'branch_id' if any(f.attname == 'branch_id' for f in r.model._meta.fields) else None
            S.PROVIDERS[pk] = (key, ml, [title, str(r.plural)], (lambda o, _r=r: _title(_r, o)), br, view or ('__admin__',), write or ('__admin__',))
            KIT_FILES[pk] = (app.file_model, r.kind)
            L.SOURCES[f'kitfile:{app.slug}:{r.kind}'] = L.Source(
                f'kitfile:{app.slug}:{r.kind}', pk, 'Files', fm, codes=view or ('__admin__',), label=L._s('note'), **L._kit(r.kind))
            fk = _partner_fk(r.model)
            if fk:   # the partner's folder: every app's documents of that partner
                M_ = r.model

                def of(FM, rid, _k=r.kind, _M=M_, _fk=fk):
                    return FM.objects.filter(model=_k, object_id__in=_M.objects.filter(**{_fk: rid}).values('pk'))

                def base(FM, _k=r.kind, _M=M_, _fk=fk):
                    return FM.objects.filter(model=_k, object_id__in=_M.objects.filter(**{f'{_fk}__isnull': False}).values('pk'))

                def rec(row, _M=M_, _fk=fk):
                    return _M.objects.filter(pk=row.object_id).values_list(_fk if '__' in _fk else f'{_fk}_id', flat=True).first()

                def frm(row, _M=M_, _r=r):
                    o = _M.objects.filter(pk=row.object_id).first()
                    return _title(_r, o) if o is not None else ''
                L.SOURCES[f'kitpartner:{app.slug}:{r.kind}'] = L.Source(
                    f'kitpartner:{app.slug}:{r.kind}', 'partner', f'{title} – {r.plural}', fm, of, rec, base=base, codes=view or ('__admin__',), label=frm)
                from Translations.i18n import tr as _tr
                L.SOURCES[f'kitpartner:{app.slug}:{r.kind}'].group_tr = (lambda _t=title, _p=str(r.plural): f'{_tr(_t)} – {_tr(_p)}')
        try:   # a file added in the app makes its record's folder (when the app's folder is there)
            post_save.connect(_on_file, sender=app.file_model, weak=False, dispatch_uid=f'zeodocs-kitfile-{app.slug}')
        except Exception:   # noqa: BLE001
            pass
    _done[0] = True


def _on_file(sender, instance, created=False, raw=False, **kw):
    if raw or not created or getattr(connection, 'schema_name', 'public') == 'public':
        return
    try:
        from . import services as S
        for pk, (fm, kind) in KIT_FILES.items():
            if fm is sender and kind == instance.model:
                if not S.provider_active(pk):
                    return
                M = djapps.get_model(S.PROVIDERS[pk][1])
                o = M.objects.filter(pk=instance.object_id).first()
                if o is not None and S.provider_root(pk):
                    S.record_folder(pk, o, create=True)
                return
    except Exception:   # noqa: BLE001
        log.debug('documents: folder of a new file', exc_info=True)


def has_files(pk):
    """the register has at least one file (its folder is shown)"""
    fm, kind = KIT_FILES.get(pk, (None, None))
    if fm is None:
        return True
    try:
        return fm.objects.filter(model=kind).exists()
    except Exception:   # noqa: BLE001
        return False


def with_files(pk, qs):
    """the records of the register that have files (their folders only)"""
    fm, kind = KIT_FILES.get(pk, (None, None))
    if fm is None:
        return qs
    return qs.filter(pk__in=fm.objects.filter(model=kind).values('object_id'))
