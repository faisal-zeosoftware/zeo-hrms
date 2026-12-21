"""v1.106.0 – inter-company sales → purchase (like Odoo's inter-company rules).

A sales order to a customer that stands for another ZEO company of the group (Inventory › Setup › Group companies, or Accounting ›
Inter-company companies) makes, when it is confirmed, the purchase order in that company – the supplier there is the partner that
stands for this company, same item codes, the order's prices. The customer invoice of that order makes the supplier bill there,
against the purchase order (by the invoiced quantities). Each pair is kept in IcDoc (shared schema) and shown in the group view.

Nothing here can stop the sale: a problem is kept on the IcDoc (status "problem") and can be tried again from the group view.
"""
import logging
from decimal import Decimal

from django.apps import apps as djapps
from django.db import connection, transaction
from django_tenants.utils import schema_context

log = logging.getLogger(__name__)
D0 = Decimal(0)


class IcError(Exception):
    pass


def here():
    return connection.schema_name


def company_name(schema):
    from UserManagement.models import company
    with schema_context('public'):
        c = company.objects.filter(schema_name=schema).first()
        return c.name if c else schema


def _model(app, name):
    try:
        return djapps.get_model(app, name)
    except LookupError:
        return None


def other_of(partner_id):
    """the other ZEO company a customer / supplier stands for here (schema), from Inventory or Accounting links"""
    if not partner_id:
        return None
    IC = _model('ZeoInventory', 'InterCompany')
    try:
        if IC is not None:
            x = IC.objects.filter(partner_id=partner_id, is_active=True).first()
            if x is not None:
                return x.other_schema
    except Exception:   # noqa: BLE001 – Inventory tables not in this company
        pass
    L = _model('ZeoLedger', 'IcLink')
    try:
        if L is not None:
            x = L.objects.filter(partner_id=partner_id, is_active=True).first()
            if x is not None:
                return x.schema
    except Exception:   # noqa: BLE001
        pass
    return None


def partner_for(schema_here):
    """in the current company: the partner that stands for the company `schema_here`"""
    IC = _model('ZeoInventory', 'InterCompany')
    try:
        if IC is not None:
            x = IC.objects.filter(other_schema=schema_here, is_active=True).first()
            if x is not None:
                return x.partner
    except Exception:   # noqa: BLE001
        pass
    L = _model('ZeoLedger', 'IcLink')
    try:
        if L is not None:
            x = L.objects.filter(schema=schema_here, is_active=True).exclude(partner__isnull=True).first()
            if x is not None:
                return x.partner
    except Exception:   # noqa: BLE001
        pass
    return None


def _app_on(key):
    try:
        from ZeoApps.services import is_active
        return bool(is_active(key))
    except Exception:   # noqa: BLE001
        return False


def _save(kind, src_schema, src_id, src_number, tgt_schema, **kw):
    from .models import IcDoc
    d, _ = IcDoc.objects.update_or_create(kind=kind, src_schema=src_schema, src_id=src_id, defaults=dict(src_number=src_number, tgt_schema=tgt_schema, **kw))
    return d


# ------------------------------------------------------------------ sales order → purchase order
def make_po(so, user=None):
    """the purchase order in the other company for a confirmed sales order (or the IcDoc that says why not)"""
    me = here()
    other = other_of(so.partner_id)
    if not other or other == me:
        return None
    from .models import IcDoc
    done = IcDoc.objects.filter(kind='order', src_schema=me, src_id=so.pk, status='done').first()
    if done is not None:
        return done
    lines = [{'code': (ln.product.code if ln.product_id else ''), 'name': ln.description, 'qty': Decimal(ln.qty),
              'price': (Decimal(ln.net) / Decimal(ln.qty)) if ln.qty else Decimal(ln.price), 'service': bool(ln.is_service), 'so_line': ln.pk}
             for ln in so.lines.select_related('product').filter(optional=False) if ln.product_id or ln.description]
    cur = (so.currency or '').upper()
    my_name = company_name(me)
    try:
        with transaction.atomic(), schema_context(other):
            if not _app_on('purchase'):
                raise IcError(f'{company_name(other)} does not use the Purchase app.')
            sup = partner_for(me)
            if sup is None:
                raise IcError(f'{company_name(other)} has no customer / supplier standing for {my_name} (Inventory › Setup › Group companies, '
                              f'or Accounting › Inter-company companies).')
            from ZeoMasters.models import Product
            from ZeoPurchase import services as PS
            from ZeoPurchase.models import Order, OrderLine
            codes = {x['code'] for x in lines if x['code']}
            have = {p.code: p for p in Product.objects.filter(code__in=list(codes))}
            missing = sorted(codes - set(have))
            if missing:
                raise IcError(f'These items are not in the item list of {company_name(other)} (same code needed): {", ".join(missing[:20])}. '
                              f'Copy them with Group view › Master data.')
            po = Order.objects.create(supplier=sup, date=so.date, expected_date=so.delivery_date, currency='' if not cur else cur,
                                      supplier_ref=so.number, notes=f'Inter-company order – sales order {so.number} of {my_name}',
                                      warehouse_id=PS.settings().default_warehouse_id if hasattr(PS.settings(), 'default_warehouse_id') else None)
            pairs = {}
            for x in lines:
                p = have.get(x['code'])
                ln = OrderLine(order=po, product=p, description=x['name'] or (p.name if p else ''), qty=x['qty'], price=x['price'].quantize(Decimal('0.000001')))
                if p is None:
                    ln.is_service = True
                PS.price_line(ln)
                ln.save()
                pairs[str(x['so_line'])] = ln.pk
            PS.totals(po)
            PS.submit(po, None)
            po.refresh_from_db()
            res = {'number': po.number, 'id': po.pk, 'status': po.status, 'total': str(po.total)}
        return _save('order', me, so.pk, so.number, other, tgt_id=res['id'], tgt_number=res['number'], status='done',
                     note=f'Purchase order {res["number"]} ({res["status"]})', amount=Decimal(res['total']), meta={'lines': pairs})
    except Exception as ex:   # noqa: BLE001 – the sale goes on; the problem is kept
        msg = getattr(ex, 'message', None) or str(ex)
        log.info('inter-company PO for %s %s: %s', me, so.number, msg)
        return _save('order', me, so.pk, so.number, other, status='problem', note=str(msg)[:500])


# ------------------------------------------------------------------ customer invoice → supplier bill
def make_bill(inv, user=None):
    """the supplier bill in the other company for a customer invoice of an inter-company order"""
    me = here()
    so = inv.order
    other = other_of(so.partner_id)
    if not other or other == me or inv.kind not in ('invoice', 'progress'):
        return None
    from .models import IcDoc
    done = IcDoc.objects.filter(kind='bill', src_schema=me, src_id=inv.pk, status='done').first()
    if done is not None:
        return done
    po_link = IcDoc.objects.filter(kind='order', src_schema=me, src_id=so.pk, status='done').first()
    if po_link is None:
        return _save('bill', me, inv.pk, inv.doc_number, other, status='problem',
                     note=f'Sales order {so.number} has no inter-company purchase order in {company_name(other)} yet.', amount=inv.total)
    qty_by_so = {}
    for x in inv.lines or []:
        qty_by_so[int(x['line'])] = Decimal(str(x['qty']))
    try:
        with transaction.atomic(), schema_context(other):
            from ZeoPurchase import services as PS
            from ZeoPurchase.models import Order
            po = Order.objects.get(pk=po_link.tgt_id)
            if po.status == 'approval':
                raise IcError(f'Purchase order {po.number} in {company_name(other)} waits for approval – the bill is made when it is approved '
                              f'(Group view › Inter-company › Try again).')
            pairs = (po_link.meta or {}).get('lines') or {}
            lines = []
            for so_ln, q in qty_by_so.items():
                pl = pairs.get(str(so_ln))
                if pl and q:
                    po_ln = po.lines.get(pk=pl)
                    lines.append({'line': po_ln.pk, 'qty': str(q), 'price': str(po_ln.price)})
            if not lines:
                raise IcError('Nothing on the invoice matches the purchase order.')
            b = PS.bill(po, inv.doc_number, lines=lines, on=inv.date, user=None, force=True)
            res = {'id': b.pk, 'number': b.doc_number or b.supplier_ref, 'total': str(b.total)}
        return _save('bill', me, inv.pk, inv.doc_number, other, tgt_id=res['id'], tgt_number=res['number'], status='done',
                     note=f'Supplier bill {res["number"]} on purchase order {po_link.tgt_number}', amount=Decimal(res['total']))
    except Exception as ex:   # noqa: BLE001
        msg = getattr(ex, 'message', None) or str(ex)
        log.info('inter-company bill for %s %s: %s', me, inv.doc_number, msg)
        return _save('bill', me, inv.pk, inv.doc_number, other, status='problem', note=str(msg)[:500], amount=inv.total)


# ------------------------------------------------------------------ hooks (ZeoSales.services)
def after_confirm(so, user=None):
    if so.status != 'confirmed' or getattr(so, 'kind', '') == 'blanket':
        return None
    try:
        return make_po(so, user)
    except Exception:   # noqa: BLE001
        log.exception('inter-company order')
        return None


def after_invoices(invs, user=None):
    for inv in invs or []:
        try:
            make_bill(inv, user)
        except Exception:   # noqa: BLE001
            log.exception('inter-company bill')


# ------------------------------------------------------------------ group view
def rows(group, kind=None, status=None):
    from .models import IcDoc
    schemas = [c.schema_name for c in group['companies']]
    qs = IcDoc.objects.filter(src_schema__in=schemas)
    if kind:
        qs = qs.filter(kind=kind)
    if status:
        qs = qs.filter(status=status)
    names = {c.schema_name: c.name for c in group['companies']}
    return [{'id': d.pk, 'kind': d.kind, 'kind_label': d.get_kind_display(), 'from': names.get(d.src_schema, d.src_schema), 'from_schema': d.src_schema,
             'from_doc': d.src_number, 'to': names.get(d.tgt_schema, d.tgt_schema), 'to_schema': d.tgt_schema, 'to_doc': d.tgt_number, 'status': d.status,
             'note': d.note, 'amount': float(d.amount or 0), 'at': d.updated_at.isoformat()} for d in qs.order_by('-updated_at', '-pk')[:500]]


def retry(group, doc_id):
    """make again an inter-company document that had a problem"""
    from .models import IcDoc
    d = IcDoc.objects.filter(pk=doc_id, src_schema__in=[c.schema_name for c in group['companies']]).first()
    if d is None:
        raise ValueError('Not found.')
    with schema_context(d.src_schema):
        if d.kind == 'order':
            from ZeoSales.models import Order
            so = Order.objects.get(pk=d.src_id)
            out = make_po(so)
        else:
            from ZeoSales.models import Invoice
            out = make_bill(Invoice.objects.select_related('order').get(pk=d.src_id))
    return out
