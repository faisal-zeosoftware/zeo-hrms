"""v1.102.0 – API v1 for other software: the documents of every app, and the way back into ZEO.

    GET  /api/v1/erp/                          erp:read   the documents, their states and what can be created
    GET  /api/v1/erp/<doc>/                    erp:read   ?updated_since=YYYY-MM-DD[THH:MM] &status= &number= &after_id= &page= &page_size=
    GET  /api/v1/erp/<doc>/<id>/               erp:read   one document (the same "ZEO document" the connectors send)
    POST /api/v1/erp/<doc>/                    erp:write  create in ZEO: customer / supplier, item, purchase request, purchase order,
                                                          sales quotation, work order – {"external_id": "…"} makes it once only
    POST /api/v1/erp/<doc>/<id>/status/        erp:write  {status, external_id, external_number, note} – the other system says what
                                                          happened (received, billed, paid …); a hand-off document takes it over

<doc> is the document's path, e.g. purchase-order, sales-invoice, inventory-stock (see /api/v1/erp/). Every call: the API key and
?schema=<company>. The key sees the branches of its user."""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.response import Response

from ZeoAdmin.api_v1 import V1

from . import services as S
from . import specs as SP
from .models import Link

STATUSES = [s for s in __import__('ZeoConnect.connectors', fromlist=['ORDER']).ORDER if s]


class Refused(Exception):
    def __init__(self, msg, field=None):
        super().__init__(msg)
        self.msg, self.field = msg, field


def _dec(v, name, low=None, high=None):
    try:
        d = Decimal(str(v if v not in (None, '') else 0))
    except (InvalidOperation, ValueError):
        raise Refused(f'{name} is a number.', name)
    if not d.is_finite():   # v1.106.13 (QA 7/16) "NaN" / "Infinity" reached the database (400 as a bare list)
        raise Refused(f'{name} is a number.', name)
    if low is not None and d < low:   # v1.106.13 negative prices, discounts over 100 % were taken (a PO total of -5.25)
        raise Refused(f'{name} is not below {low}.', name)
    if high is not None and d > high:
        raise Refused(f'{name} is at most {high}.', name)
    return d


def _tax(code, field='tax_code'):
    """v1.106.13 (QA 7/16) a line's tax code ZEO does not have (ZZZ) was kept and charged 0 % VAT without a word. Line codes are the
    tax codes of the books (SR-P, ZR-P …, or the UAE-style code of the same treatment in another country); returns the code to keep"""
    if not code:
        return ''
    code = str(code).strip()
    try:
        from ZeoLedger.models import Tax
        if not Tax.objects.exists():   # books without tax codes: nothing to check against
            return code
        t = Tax.objects.filter(code__iexact=code).first()
        if t is not None:
            return t.code
        from ZeoPurchase.services import tax_of
        if tax_of(code) is not None or tax_of(code, 'sale') is not None:
            return code.upper()
        have = ', '.join(Tax.objects.filter(is_active=True).values_list('code', flat=True)[:20])
    except Refused:
        raise
    except Exception:   # noqa: BLE001 – no Accounting tables: as before
        return code
    raise Refused(f'No tax code {code} in ZEO – use one of: {have}.', field)


def _item_tax(code):
    """the item master's tax code (ZeoMasters.TaxCode: VAT5, VAT0, EXEMPT, OOS …) – v1.106.13 an unknown one is refused"""
    from ZeoMasters.models import TaxCode
    t = TaxCode.objects.filter(code__iexact=str(code).strip()).first()
    if t is None:
        raise Refused(f'No tax code {code} for items in ZEO – use one of: ' + ', '.join(TaxCode.objects.values_list('code', flat=True)[:20]) + '.', 'tax_code')
    return t


class ErpBase(V1):
    def scope_for(self, request):
        return 'erp:read' if request.method == 'GET' else 'erp:write'

    def spec(self, path):
        s = SP.from_path(path)
        if s is None or s.model is None or not SP.app_on(s.app):
            return None
        return s

    def scoped(self, s, qs):
        brs = self.branches()
        if brs is not None and s.branch:
            try:
                s.model._meta.get_field(s.branch)
                qs = qs.filter(Q(**{f'{s.branch}__in': brs}) | Q(**{f'{s.branch}__isnull': True}))
            except Exception:   # noqa: BLE001
                pass
        return s.db_filter(qs)   # v1.106.9 (was a plain .filter() of `where` – a callable test ended in a server error)

    def with_links(self, s, obj, doc):
        doc['integrations'] = [{'connection': x.connection.name if x.connection_id else x.source, 'direction': x.direction, 'state': x.state,
                                'external_id': x.external_id, 'external_number': x.external_number, 'status': x.ext_status}
                               for x in Link.objects.filter(doc=s.key, object_id=obj.pk).select_related('connection')]
        return doc


class ErpIndexView(ErpBase):
    def get(self, request):
        return Response({'documents': [{**c, 'list': f"/api/v1/erp/{c['path']}/", 'one': f"/api/v1/erp/{c['path']}/<id>/",
                                        'status': f"/api/v1/erp/{c['path']}/<id>/status/"} for c in SP.catalogue()],
                         'statuses': STATUSES, 'filters': 'updated_since, status, number, after_id, page, page_size',
                         'webhooks': 'Settings › API keys and webhooks › Webhooks – the ZEO documents are in the record types; each delivery carries "document".'})


class ErpDocsView(ErpBase):
    def get(self, request, path, pk=None):
        s = self.spec(path)
        if s is None:
            return self.bad('Unknown document – see /api/v1/erp/.', 404)
        qs = self.scoped(s, s.model.objects.all())
        if pk is not None:
            obj = qs.filter(pk=pk).first()
            if obj is None:
                return self.bad('Not found.', 404)
            return Response(self.with_links(s, obj, s.build(obj)))
        q = request.query_params
        names = {f.name for f in s.model._meta.get_fields() if getattr(f, 'concrete', False)}
        if q.get('updated_since'):
            t = parse_datetime(q['updated_since']) or parse_date(q['updated_since'])
            if t is None:
                return self.bad('updated_since is YYYY-MM-DD or YYYY-MM-DDTHH:MM.')
            f = next((x for x in ('updated_at', 'created_at', 'at') if x in names), None)
            if f is None:
                return self.bad('This document has no change time – use after_id.')
            if not hasattr(t, 'hour'):
                f += '__date'
            qs = qs.filter(**{f'{f}__gte': t})
        if q.get('status') and s.status:
            qs = qs.filter(**{f'{s.status}__in': q['status'].split(',')})
        if q.get('number') and s.number and s.number.split('.')[0] in names:
            qs = qs.filter(**{s.number.split('.')[0]: q['number']})
        if q.get('after_id'):
            try:
                qs = qs.filter(pk__gt=int(q['after_id']))
            except ValueError:
                return self.bad('after_id is a whole number.')
        return self.page(request, qs.order_by('pk'), lambda o: s.build(o))

    def post(self, request, path, pk=None, action=None):
        s = self.spec(path)
        if s is None:
            return self.bad('Unknown document – see /api/v1/erp/.', 404)
        d = request.data if isinstance(request.data, dict) else {}
        source = f'API key {self.key.name}'[:120]
        if pk is not None:
            if action != 'status':
                return self.bad('POST …/<id>/status/ to send the status.', 404)
            obj = self.scoped(s, s.model.objects.all()).filter(pk=pk).first()
            if obj is None:
                return self.bad('Not found.', 404)
            st = str(d.get('status') or '').strip().lower()
            if st not in STATUSES:
                return self.bad('status is one of ' + ', '.join(STATUSES) + '.')
            link = (Link.objects.filter(direction='out', doc=s.key, object_id=obj.pk).exclude(state='cancelled')
                    .filter(Q(external_id=str(d.get('external_id') or '')) | Q(connection__kind='rest') | Q(connection__isnull=True)).order_by('-id').first())
            if link is None:
                link = Link.objects.create(connection=None, direction='out', doc=s.key, object_id=obj.pk, number=s.number_of(obj)[:60], mode='copy', state='sent',
                                           source=source, ext_detail={'type': s.doc_type(obj)}, sent_at=timezone.now())
            if d.get('external_id') and not link.external_id:
                link.external_id = str(d['external_id'])[:120]
            if d.get('external_number'):
                link.external_number = str(d['external_number'])[:120]
            link.save()
            with transaction.atomic():
                changed = S.set_status(link, st, {'note': str(d.get('note') or '')[:300], 'by': source}, source)
            obj.refresh_from_db()
            return Response({'ok': True, 'changed': changed, 'document': s.build(obj)})
        if s.key not in SP.CREATABLE:
            return self.bad(f'{s.label} cannot be created through the API – ZEO makes it in its own steps.', 405)
        ext = str(d.get('external_id') or '').strip()[:120]
        if ext:
            have = Link.objects.filter(direction='in', doc=s.key, external_id=ext, source=source).first()
            if have:
                obj = s.model.objects.filter(pk=have.object_id).first()
                if obj is not None:
                    return Response({'existing': True, 'document': s.build(obj)})
        try:
            with transaction.atomic():
                if ext:
                    # v1.106.16 (QA 7/16 again) the same external_id sent twice at the same moment (a retry after a time-out) made two
                    # documents – 6 calls made 6 purchase orders. One call at a time per (key, document, external_id); the second
                    # finds the first one's document.
                    from django.db import connection as _c
                    import zlib
                    with _c.cursor() as cur:
                        cur.execute('SELECT pg_advisory_xact_lock(%s, %s)', [zlib.crc32(f'{source}|{s.key}'.encode()) - 2 ** 31,
                                                                            zlib.crc32(ext.encode()) - 2 ** 31])
                    have = Link.objects.filter(direction='in', doc=s.key, external_id=ext, source=source).first()
                    obj = s.model.objects.filter(pk=have.object_id).first() if have else None
                    if obj is not None:
                        return Response({'existing': True, 'document': s.build(obj)})
                obj = CREATE[s.key](d, self.key.user)
                if getattr(obj, '_zeo_existing', False):   # v1.106.16 a partner found by number / tax number / name: not made
                    Link.objects.create(direction='in', doc=s.key, object_id=obj.pk, number=s.number_of(obj)[:60], mode='copy', state='received',
                                        source=source, external_id=ext, external_number=str(d.get('external_number') or '')[:120],
                                        ext_detail={'type': s.type}, created_by=self.key.user,
                                        log=[{'at': timezone.now().isoformat(timespec='seconds'), 'text': f'Matched through API v1 by {source}'}])
                    return Response({'existing': True, 'document': s.build(obj)})
                Link.objects.create(direction='in', doc=s.key, object_id=obj.pk, number=s.number_of(obj)[:60], mode='copy', state='received', source=source,
                                    external_id=ext, external_number=str(d.get('external_number') or '')[:120], ext_detail={'type': s.type}, created_by=self.key.user,
                                    log=[{'at': timezone.now().isoformat(timespec='seconds'), 'text': f'Created through API v1 by {source}'}])
                S.kit_event(type(obj), obj.pk, f'Created through the API by {source}' + (f' (their reference {ext})' if ext else '') + '.')
        except Refused as e:
            return Response({'detail': e.msg, 'field': e.field}, status=400)
        return Response({'existing': False, 'document': s.build(obj)}, status=201)


# ------------------------------------------------------------------ creating in ZEO
def _partner(v, role, create=True):
    from ZeoMasters.models import Partner
    if v in (None, ''):
        raise Refused(f'Give the {role}.', 'partner')
    if isinstance(v, (int, str)) and str(v).isdigit():
        p = Partner.objects.filter(pk=int(v)).first()
        if p:
            return p
    v = v if isinstance(v, dict) else {'number': str(v), 'name': str(v)}
    qs = Partner.objects.exclude(status='archived')
    for k, f in (('id', 'pk'), ('number', 'number'), ('tax_id', 'tax_id'), ('email', 'email'), ('name', 'name__iexact')):
        if v.get(k):
            p = qs.filter(**{f: v[k]}).first()
            if p:
                return p
    if not v.get('name'):
        raise Refused(f'No ZEO {role} {v.get("number") or ""} – send its name to create it.', 'partner')
    if not create:   # v1.106.9 the message said "send its name" although the name was sent: a new partner needs create_partner
        raise Refused(f'No ZEO {role} {v.get("name")} – add "create_partner": true to create it, or send the number of an existing {role}.', 'partner')
    from ZeoMasters.partners import next_number
    return Partner.objects.create(number=next_number(), name=str(v['name'])[:200], kind='company' if v.get('is_company', True) else 'individual',
                                  tax_id=str(v.get('tax_id') or '')[:30], email=str(v.get('email') or '')[:254], mobile=str(v.get('phone') or '')[:30],
                                  address=str(v.get('address') or ''), city=str(v.get('city') or '')[:80], roles=[role], roles_text=role)


def _item(v):
    from ZeoMasters.models import Product
    if v in (None, ''):
        return None
    if isinstance(v, (int, str)) and str(v).isdigit():
        p = Product.objects.filter(pk=int(v)).first() or Product.objects.filter(number=str(v)).first()
        if p:
            return p
    v = v if isinstance(v, dict) else {'number': str(v)}
    for k, fs in (('id', ('pk',)), ('number', ('number', 'code')), ('code', ('code', 'number')), ('sku', ('number', 'code')), ('barcode', ('barcode',))):
        for f in fs:
            if v.get(k):
                p = Product.objects.filter(**{f: v[k]}).first()
                if p:
                    return p
    raise Refused(f'No ZEO item {v.get("number") or v.get("code") or v.get("barcode") or v.get("name") or ""}.', 'lines')


def _lines(d, need_price=False):
    rows = d.get('lines') or []
    if not isinstance(rows, list) or not rows:
        raise Refused('Add the lines.', 'lines')
    out = []
    for i, x in enumerate(rows, 1):
        if not isinstance(x, dict):
            raise Refused(f'Line {i} is an object.', 'lines')
        p = _item(x.get('item') or x.get('item_id') or x.get('product'))
        q = _dec(x.get('qty') or x.get('quantity'), f'lines[{i}].qty')
        if q <= 0:
            raise Refused(f'Line {i}: the quantity is more than 0.', 'lines')
        out.append({'product': p, 'qty': q, 'price': None if x.get('price') in (None, '') else _dec(x.get('price'), f'lines[{i}].price', low=0),
                    'discount': _dec(x.get('discount'), f'lines[{i}].discount', low=0, high=100),
                    'description': str(x.get('description') or (p.name if p else ''))[:250],
                    'tax_code': _tax(x.get('tax_code'), f'lines[{i}].tax_code')[:12], 'note': str(x.get('note') or '')[:200]})
    return out


def _date(v, name='date'):
    if v in (None, ''):
        return timezone.localdate()
    d = parse_date(str(v)[:10])
    if d is None:
        raise Refused(f'{name} is YYYY-MM-DD.', name)
    return d


def _warehouse(v):
    if not v:
        return None
    from ZeoInventory.models import Warehouse
    w = Warehouse.objects.filter(Q(code=str(v)) | Q(pk=int(v) if str(v).isdigit() else 0)).first()
    if w is None:
        raise Refused(f'No warehouse {v}.', 'warehouse')
    return w


def c_partner(d, user):
    role = 'supplier' if str(d.get('role') or '').lower() in ('supplier', 'vendor') else 'customer'
    p = d.get('partner') if isinstance(d.get('partner'), dict) else d
    if not p.get('name'):
        raise Refused('Give the name.', 'name')
    from ZeoMasters.models import Partner
    have = None
    for k, f in (('number', 'number'), ('tax_id', 'tax_id')):
        if p.get(k) and not have:
            have = Partner.objects.filter(**{f: p[k]}).first()
    if have:
        return _add_role(have, role)
    last = Partner.objects.order_by('-pk').values_list('pk', flat=True).first() or 0
    got = _partner(dict(p, number=''), role)
    # v1.106.13 (QA 7/16) found by its name / e-mail (a customer "Acme" sent as a supplier): it was returned without the new role
    if got.pk <= last:   # not made now
        return _add_role(got, role)
    return got


def _add_role(partner, role):
    """v1.106.16 (QA 7/16 again) an existing partner: the role added (also to roles_text, which the lists and searches show) and the
    answer says "existing" – it said existing: false and 201 "created", so an integration thought it made a new partner"""
    from ZeoMasters.models import Partner
    roles = sorted(set(list(partner.roles or []) + [role]))
    text = ', '.join(sorted({x.strip() for x in (partner.roles_text or '').split(',') if x.strip()} | {role}))[:200]
    Partner.objects.filter(pk=partner.pk).update(roles=roles, roles_text=text)
    partner.refresh_from_db()
    partner._zeo_existing = True
    return partner


def c_item(d, user):
    from ZeoMasters.app import app as mapp
    from ZeoMasters.models import Product, TaxCode
    it = d.get('item') if isinstance(d.get('item'), dict) else d
    if not it.get('name'):
        raise Refused('Give the name.', 'name')
    code = str(it.get('code') or it.get('sku') or '')[:40]
    if code and Product.objects.filter(Q(code=code) | Q(number=code)).exists():
        raise Refused(f'Item {code} is in ZEO already.', 'code')
    tax = _item_tax(it.get('tax_code')) if it.get('tax_code') else TaxCode.objects.filter(is_default=True).first()
    kind = it.get('kind') if it.get('kind') in ('goods', 'service', 'consumable', 'spare_part', 'fee') else ('service' if it.get('service') else 'goods')
    return Product.objects.create(number=mapp.next_number('item', 'ITM'), code=code, name=str(it['name'])[:200], kind=kind, barcode=str(it.get('barcode') or '')[:60],
                                  sale_price=_dec(it.get('sale_price'), 'sale_price', low=0), purchase_price=_dec(it.get('cost_price') or it.get('purchase_price'), 'cost_price', low=0),
                                  tax=tax, is_sold=True, is_purchased=True, track_stock=kind == 'goods' and bool(it.get('track_stock', True)))


def c_request(d, user):
    from ZeoPurchase.app import app as papp
    from ZeoPurchase.models import Request
    from zeo.appkit import features as FT
    if not FT.on(papp, 'requests'):
        raise Refused('Purchase requests are switched off in this company (Purchase › Setup › Features).')
    lines = _lines(d)
    if any(x['product'] is None for x in lines):
        raise Refused('Every line of a purchase request has an item.', 'lines')
    st = 'submitted' if d.get('submit') else 'draft'
    return Request.objects.create(number=papp.next_number('request', 'PR'), date=_date(d.get('date')), needed_by=_date(d.get('needed_by'), 'needed_by') if d.get('needed_by') else None,
                                  requested_by=user, department=str(d.get('department') or '')[:80], warehouse=_warehouse(d.get('warehouse')), status=st, source='api',
                                  note=str(d.get('note') or '')[:500], lines=[{'product': x['product'].pk, 'qty': str(x['qty']), 'note': x['note']} for x in lines])


def c_order(d, user):
    from ZeoPurchase import services as PS
    from ZeoPurchase.app import app as papp
    from ZeoPurchase.models import Order, OrderLine
    sup = _partner(d.get('supplier') or d.get('partner'), 'supplier', create=bool(d.get('create_partner')))
    o = Order.objects.create(number=papp.next_number('order', 'PO'), supplier=sup, date=_date(d.get('date')), expected_date=_date(d.get('expected_date'), 'expected_date') if d.get('expected_date') else None,
                             warehouse=_warehouse(d.get('warehouse')) or PS.settings().default_warehouse, supplier_ref=str(d.get('supplier_ref') or d.get('external_number') or '')[:60],
                             notes=str(d.get('notes') or ''), buyer=user, created_by=user, status='draft')
    lines = _lines(d)
    for x in lines:
        ln = OrderLine(order=o, product=x['product'], qty=x['qty'], description=x['description'], discount=x['discount'])
        if x['tax_code']:
            ln.tax_code = x['tax_code']
        if x['price'] is not None:   # the other system's price is kept (price_line fills only what is empty)
            ln.price = x['price']
        PS.price_line(ln)
        ln.save()
    PS.totals(o)
    o.refresh_from_db()
    return o


def c_quotation(d, user):
    from ZeoSales import services as SS
    from ZeoSales.app import app as sapp
    from ZeoSales.models import Order, OrderLine
    cust = _partner(d.get('customer') or d.get('partner'), 'customer', create=bool(d.get('create_partner')))
    o = Order.objects.create(quote_number=sapp.next_number('quote', 'SQ'), partner=cust, date=_date(d.get('date')), valid_until=_date(d.get('valid_until'), 'valid_until') if d.get('valid_until') else None,
                             warehouse=_warehouse(d.get('warehouse')), reference=str(d.get('reference') or d.get('external_number') or '')[:60], notes=str(d.get('notes') or ''),
                             status='quote', created_by=user)
    lines = _lines(d)
    for x in lines:
        ln = OrderLine(order=o, product=x['product'], qty=x['qty'], description=x['description'], discount=x['discount'])
        if x['tax_code']:
            ln.tax_code = x['tax_code']
        if x['price'] is not None:
            ln.price = x['price']
        SS.price_line(ln)
        ln.save()
    SS.totals(o)
    o.refresh_from_db()
    return o


def c_workorder(d, user):
    from ZeoMaintenance.app import app as mapp
    from ZeoMaintenance.models import WorkOrder
    if not d.get('title'):
        raise Refused('Give the title.', 'title')
    pr = d.get('priority') if d.get('priority') in [c[0] for c in WorkOrder._meta.get_field('priority').choices] else WorkOrder._meta.get_field('priority').default
    return WorkOrder.objects.create(number=mapp.next_number('work_order', 'WO'), title=str(d['title'])[:200], description=str(d.get('description') or ''), priority=pr,
                                    requester=str(d.get('requester') or '')[:120], requester_email=str(d.get('requester_email') or '')[:254],
                                    requester_phone=str(d.get('requester_phone') or '')[:30])


CREATE = {'core.partner': c_partner, 'core.item': c_item, 'purchase.request': c_request, 'purchase.order': c_order, 'sales.quotation': c_quotation,
          'maintenance.workorder': c_workorder}
