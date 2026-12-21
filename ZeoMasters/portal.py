"""v1.96.0 (#241) the customer portal (Sales) and the supplier portal (Purchase): /zeo-masters/api/portal/…

A portal user is a ZEO login linked to a customer / supplier (Partner.portal_user) with no group rights; the portal guard (ZeoProperty middleware)
keeps portal users out of every other API. Customers see their orders, invoices, statement and agreed prices and accept quotations; suppliers
confirm purchase orders (with the delivery date they promise), send shipping notices and invoices, and see their agreements."""
import secrets
import string
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from zeo.appkit.engine import AppError, guard, jsonable, user_name
from zeo.appkit.views import Base

from .app import app
from .models import Partner, PortalUpload
from Translations.i18n import msg as _msg   # v1.106.16 (QA 11) e-mails in English and Arabic



def role_names(p):
    """v1.101.0 the partner's roles as names – they are stored as [{'role': 'customer', …}] (a set of them raised "unhashable")"""
    return {(x.get('role') if isinstance(x, dict) else x) for x in (getattr(p, 'roles', None) or []) if x}

def _password():
    al = string.ascii_letters + string.digits
    while True:
        p = ''.join(secrets.choice(al) for _ in range(10)) + secrets.choice('!@#$%*')
        if any(c.isdigit() for c in p) and any(c.isupper() for c in p) and any(c.islower() for c in p):
            return p


def cache_key(schema, uid):
    return f'ztrade-portal:{schema}:{uid}'


def is_portal_user(schema, uid):
    k = cache_key(schema, uid)
    v = cache.get(k)
    if v is None:
        v = Partner.objects.filter(portal_user_id=uid).exists()
        cache.set(k, v, 300)
    return v


def _apps():
    from zeo.appkit.engine import REGISTRY
    s, p = REGISTRY.get('ZeoSales'), REGISTRY.get('ZeoPurchase')
    return (s is not None and s.activated()), (p is not None and p.activated())


def _portal_url():
    from django.conf import settings
    base = (getattr(settings, 'ZEO_APP_URL', '') or '').rstrip('/')
    return f'{base}/trade-portal/login' if base else 'our ZEO Books web address followed by /trade-portal'


def invite(partner, schema, reset=False):
    """the portal login of a customer / supplier (made or its password reset) – e-mailed; returns (user name, password)"""
    from tenant_users.tenants.models import UserTenantPermissions
    from UserManagement.models import CustomUser, company
    email = (partner.email or '').strip().lower()
    if not email:
        raise AppError('An e-mail address is needed for a portal login.', 'email')
    if getattr(partner, 'status', 'active') != 'active':
        raise AppError(f'{partner} is not active.')
    tenant = company.objects.filter(schema_name=schema).first()
    if tenant is None:
        raise AppError('Company not found.')
    password = _password()
    with transaction.atomic():
        user = partner.portal_user
        if user is None:
            clash = CustomUser.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).first()
            if clash is not None:
                if not is_portal_user(schema, clash.pk):
                    from ZeoProperty.portal import is_portal_user as prop_user
                    if not prop_user(schema, clash.pk):
                        raise AppError('A ZEO login with this e-mail already exists (perhaps an employee). Use another e-mail.', 'email')
                user, password = clash, ''   # one login for a partner that is also a tenant or another partner's contact
            else:
                user = CustomUser.objects.create_user(username=email, email=email, password=password, is_ess=False)
                user.must_change_password = False
                user.save()
                user.tenants.add(tenant)
            partner.portal_user = user
            partner.save(update_fields=['portal_user'])
        else:
            if not reset and user.is_active:
                raise AppError('There is already a portal login. Tick "Reset the password" to send a new one.')
            user.set_password(password)
            user.is_active = True
            user.save()
            if not user.tenants.filter(pk=tenant.pk).exists():
                user.tenants.add(tenant)
        UserTenantPermissions.objects.get_or_create(profile=user, defaults={'is_superuser': False, 'is_staff': False})
    cache.delete(cache_key(schema, user.pk))
    roles = role_names(partner)
    what = ' and '.join(x for x in (('your orders, invoices, statement and prices' if 'customer' in roles else ''),
                                    ('our purchase orders, your shipping notices and invoices' if 'supplier' in roles else '')) if x) or 'your documents with us'
    from zeo.mailguard import essential   # v1.107.14 (QA as a user) a login / code e-mail goes even when the company's e-mails are switched off
    with essential():
        app.send_mail([email], _msg('Your portal login'),   # v1.106.16 (QA 11) in English and Arabic
                      _msg('Dear {0},\n\nYou can now see your documents with us in our portal.\n\nAddress: {1}\nCompany code: {2}\nUser name: {3}\n'
                           'Password: {4}\n\nPlease keep it safe.\n', partner.name, _portal_url(), schema, user.username, password or '-'))
    return user.username, password


def invite_action(o, request, f):
    username, password = invite(o, connection.schema_name, f.b('reset'))
    app.event('partner', o.pk, f'Portal login sent to {username} by {user_name(request.user)}', request.user)
    return {'message': f'Portal login sent to {username}.', 'username': username, 'password': password}


def revoke_action(o, request, f):
    u = o.portal_user
    o.portal_user = None
    o.save(update_fields=['portal_user'])
    if u is not None:
        cache.delete(cache_key(connection.schema_name, u.pk))
        if not Partner.objects.filter(portal_user=u).exists():
            try:
                from ZeoProperty.portal import is_portal_user as prop_user
                still = prop_user(connection.schema_name, u.pk)
            except Exception:   # noqa: BLE001
                still = False
            if not still:
                u.is_active = False
                u.save(update_fields=['is_active'])
    app.event('partner', o.pk, f'Portal login closed by {user_name(request.user)}', request.user)
    return {'message': 'The portal login is closed.'}


class TradeMember(BasePermission):
    message = 'This page is for portal users.'

    def has_permission(self, request, view):
        u = request.user
        if not u or not u.is_authenticated:
            self.message = 'Please log in.'
            return False
        sch = connection.schema_name
        if not sch or sch == 'public' or not u.tenants.filter(schema_name=sch).exists():
            self.message = 'You do not have access to this portal.'
            return False
        p = Partner.objects.filter(portal_user=u).exclude(status__in=('blocked', 'archived')).first()
        if p is None:
            self.message = 'Your portal login is not active.'
            return False
        request.tp_partner = p
        roles = role_names(p)
        sales_on, pur_on = _apps()
        request.tp_customer = 'customer' in roles and sales_on
        request.tp_supplier = 'supplier' in roles and pur_on
        if not (request.tp_customer or request.tp_supplier):
            self.message = 'The portal is not open yet.'
            return False
        return True


class TradeBase(Base):
    permission_classes = [TradeMember]
    needs_activation = False
    app = app


def _company_name():
    from .docout import _company
    return _company()


def _d(x):
    return x.strftime('%d/%m/%Y') if x else ''


def _need(ok, msg='This part of the portal is not for you.'):
    if not ok:
        raise AppError(msg, status=403)


class MeView(TradeBase):
    @guard
    def get(self, request):
        p = request.tp_partner
        return Response({'name': p.name, 'number': p.number, 'email': p.email, 'company': _company_name(),
                         'customer': request.tp_customer, 'supplier': request.tp_supplier, 'user': request.user.username})


# ------------------------------------------------------------------ customers
def _order_row(o):
    return {'id': o.pk, 'number': o.number or o.quote_number, 'quote': o.status in ('quote', 'sent'), 'date': _d(o.date), 'valid_until': _d(o.valid_until),
            'reference': o.reference, 'status': o.get_status_display(), 'status_code': o.status, 'total': float(o.total), 'currency': o.currency or '',
            'delivery': _d(o.delivery_date), 'accepted_by': o.accepted_by or ''}


class OrdersView(TradeBase):
    """the customer's quotations and orders (not drafts made inside the company)"""
    @guard
    def get(self, request):
        _need(request.tp_customer)
        from ZeoSales.models import Order
        qs = Order.objects.filter(partner=request.tp_partner).exclude(status__in=('quote', 'approval', 'hold', 'cancelled')).order_by('-date', '-id')[:200]
        return Response([_order_row(o) for o in qs])


class AcceptView(TradeBase):
    """POST {order, accept, name} – the customer accepts or declines a quotation sent to it"""
    @guard
    def post(self, request):
        _need(request.tp_customer)
        from ZeoSales import services as SS
        from ZeoSales.models import Order
        o = Order.objects.filter(pk=int(request.data.get('order') or 0), partner=request.tp_partner, status='sent').first()
        if o is None:
            raise AppError('This quotation is not open for you to answer.', 'order', status=404)
        try:
            SS.accept_online(o, str(request.data.get('name') or request.user.username), bool(request.data.get('accept', True)))
        except SS.SalesError as e:
            raise AppError(e.message, e.field)
        o.refresh_from_db()
        from ZeoSales.app import app as sapp
        sapp.event('order', o.pk, f'{"Accepted" if o.status != "lost" else "Declined"} in the customer portal by {o.accepted_by}', request.user)
        return Response(_order_row(o))


class StatementView(TradeBase):
    """the partner's statement (customer side, or supplier side for a supplier only) over a period; open items"""
    @guard
    def get(self, request):
        from . import ledger as LG
        q = request.query_params
        side = 'receivable' if request.tp_customer else 'payable'
        if q.get('side') in ('receivable', 'payable'):
            _need(request.tp_customer if q['side'] == 'receivable' else request.tp_supplier)
            side = q['side']
        today = timezone.localdate()
        try:
            d0 = timezone.datetime.fromisoformat(q['from']).date() if q.get('from') else today - timedelta(days=365)
            d1 = timezone.datetime.fromisoformat(q['to']).date() if q.get('to') else today
        except ValueError:
            raise AppError('Dates as YYYY-MM-DD.', 'from')
        return Response(jsonable(LG.statement(request.tp_partner, d0, d1, side)))


class InvoicesView(TradeBase):
    """the customer's tax invoices and credit notes (ZEO Sales) with what is still due"""
    @guard
    def get(self, request):
        _need(request.tp_customer)
        from ZeoSales.models import TaxInvoice
        rows = [{'id': x.pk, 'number': x.number, 'kind': x.get_kind_display(), 'date': _d(x.date), 'due': _d(x.due_date), 'total': float(x.total),
                 'paid': float(getattr(x, 'paid', 0) or 0), 'open': float(x.total - (getattr(x, 'paid', 0) or 0)) if x.kind == 'invoice' else 0, 'currency': x.currency or ''}
                for x in TaxInvoice.objects.filter(partner=request.tp_partner).exclude(status='cancelled').order_by('-date', '-id')[:300]]
        try:
            from ZeoLedger.models import Document
            for x in Document.objects.filter(partner=request.tp_partner, kind__in=('invoice', 'credit')).exclude(status__in=('draft', 'cancelled')).order_by('-date', '-pk')[:300]:
                rows.append({'id': -x.pk, 'number': x.number, 'kind': x.get_kind_display(), 'date': _d(x.date), 'due': _d(x.due_date), 'total': float(x.total),
                             'paid': float(x.total - x.balance), 'open': float(x.balance), 'currency': x.currency or ''})
        except Exception:   # noqa: BLE001
            pass
        return Response(rows)


class PricesView(TradeBase):
    """the prices agreed with the customer (Sales price agreements) or the supplier (Purchase agreements and supplier prices)"""
    @guard
    def get(self, request):
        today = timezone.localdate()
        out = {'customer': [], 'supplier': []}
        if request.tp_customer:
            from ZeoSales.models import PriceAgreement
            for a in PriceAgreement.objects.filter(partner=request.tp_partner, status='active').filter(Q(date_to__isnull=True) | Q(date_to__gte=today)):
                for ln in a.lines.select_related('product', 'category'):
                    out['customer'].append({'agreement': a.number or a.name, 'until': _d(a.date_to), 'item': str(ln.product or ln.category or ''),
                                            'method': ln.get_method_display(), 'value': float(ln.value), 'from_qty': float(ln.min_qty), 'currency': a.currency or ''})
        if request.tp_supplier:
            from ZeoPurchase.models import SupplierAgreement, SupplierPrice
            for a in SupplierAgreement.objects.filter(supplier=request.tp_partner, status='active'):
                for sp in a.prices.select_related('product'):
                    out['supplier'].append({'agreement': a.number or a.name, 'until': _d(a.date_to), 'item': str(sp.product), 'price': float(sp.price),
                                            'from_qty': float(getattr(sp, 'min_qty', 0) or 0), 'currency': getattr(sp, 'currency', '') or ''})
            for sp in SupplierPrice.objects.filter(supplier=request.tp_partner, agreement__isnull=True).select_related('product')[:500]:
                out['supplier'].append({'agreement': '', 'until': _d(sp.date_to), 'item': str(sp.product), 'price': float(sp.price),
                                        'from_qty': float(getattr(sp, 'min_qty', 0) or 0), 'currency': getattr(sp, 'currency', '') or ''})
        return Response(out)


# ------------------------------------------------------------------ suppliers
def _po_row(o):
    return {'id': o.pk, 'number': o.number, 'date': _d(o.date), 'expected': _d(o.expected_date), 'status': o.get_status_display(), 'status_code': o.status,
            'total': float(o.total), 'currency': o.currency or '', 'confirmed': _d(o.supplier_ack.date()) if o.supplier_ack else '', 'promised': _d(o.supplier_promise),
            'note': o.supplier_note, 'lines': [{'id': ln.pk, 'item': ln.description, 'qty': float(ln.qty), 'received': float(ln.received), 'price': float(ln.price)}
                                               for ln in o.lines.all()],
            'asns': [{'number': a.number, 'eta': _d(a.eta), 'status': a.get_status_display()} for a in o.asns.all()]}


class PurchaseOrdersView(TradeBase):
    """the purchase orders sent to the supplier (approved and later)"""
    @guard
    def get(self, request):
        _need(request.tp_supplier)
        from ZeoPurchase.models import Order
        qs = Order.objects.filter(supplier=request.tp_partner, status__in=('approved', 'sent', 'part_received', 'received', 'billed')).order_by('-date', '-id')[:200]
        return Response([_po_row(o) for o in qs])


def _supplier_po(request, pk):
    from ZeoPurchase.models import Order
    o = Order.objects.filter(pk=int(pk or 0), supplier=request.tp_partner, status__in=('approved', 'sent', 'part_received')).first()
    if o is None:
        raise AppError('This purchase order is not open for you.', 'order', status=404)
    return o


class ConfirmPoView(TradeBase):
    """POST {order, promised, note} – the supplier confirms the order and the delivery date it promises"""
    @guard
    def post(self, request):
        _need(request.tp_supplier)
        o = _supplier_po(request, request.data.get('order'))
        pr = request.data.get('promised')
        try:
            o.supplier_promise = timezone.datetime.fromisoformat(str(pr)).date() if pr else o.expected_date
        except ValueError:
            raise AppError('The date as YYYY-MM-DD.', 'promised')
        o.supplier_ack, o.supplier_note = timezone.now(), str(request.data.get('note') or '')[:255]
        if o.status == 'approved':
            o.status = 'sent'
        o.save(update_fields=['supplier_ack', 'supplier_promise', 'supplier_note', 'status'])
        from ZeoPurchase.app import app as papp
        late = o.expected_date and o.supplier_promise and o.supplier_promise > o.expected_date
        papp.event('order', o.pk, f'Confirmed by the supplier in the portal – delivery on {_d(o.supplier_promise)}' + (' (later than asked)' if late else ''), request.user)
        return Response(_po_row(o))


class AsnView(TradeBase):
    """POST {order, number, ship_date, eta, carrier, tracking, lines: [{line, qty}]} – the supplier's advance shipping notice"""
    @guard
    def post(self, request):
        _need(request.tp_supplier)
        from ZeoPurchase.models import Asn
        o = _supplier_po(request, request.data.get('order'))
        num = str(request.data.get('number') or '').strip()[:60]
        if not num:
            raise AppError('Enter your shipping notice / delivery note number.', 'number')
        lines = []
        for x in request.data.get('lines') or []:
            ln = o.lines.filter(pk=int(x.get('line') or 0)).first()
            try:
                q = Decimal(str(x.get('qty') or 0))
            except Exception:   # noqa: BLE001
                q = Decimal(0)
            if ln is None or q <= 0:
                continue
            if q > Decimal(ln.qty) - ln.received:
                raise AppError(f'{ln.description}: at most {Decimal(ln.qty) - ln.received:g} is still to deliver.', 'lines')
            lines.append({'line': ln.pk, 'qty': str(q)})
        if not lines:
            raise AppError('Enter what is shipped on each line.', 'lines')

        def dd(k):
            v = request.data.get(k)
            try:
                return timezone.datetime.fromisoformat(str(v)).date() if v else None
            except ValueError:
                raise AppError('Dates as YYYY-MM-DD.', k)
        a = Asn.objects.create(order=o, number=num, ship_date=dd('ship_date'), eta=dd('eta'), carrier=str(request.data.get('carrier') or '')[:80],
                               tracking=str(request.data.get('tracking') or '')[:80], lines=lines)
        from ZeoPurchase.app import app as papp
        papp.event('order', o.pk, f'Shipping notice {num} from the supplier portal (arrives {_d(a.eta)})', request.user)
        return Response({'id': a.pk, 'number': a.number, 'eta': _d(a.eta)})


class SupplierInvoiceView(TradeBase):
    """GET – the invoices sent through the portal and their status; POST (form) {order, reference, date, amount, file, note} – a new invoice"""
    @guard
    def get(self, request):
        _need(request.tp_supplier)
        return Response([{'id': u.pk, 'order': u.order_number, 'reference': u.reference, 'date': _d(u.date), 'amount': float(u.amount), 'status': u.get_status_display(),
                          'answer': u.answer} for u in PortalUpload.objects.filter(partner=request.tp_partner)[:200]])

    @guard
    def post(self, request):
        _need(request.tp_supplier)
        from ZeoPurchase.models import Order
        o = Order.objects.filter(pk=int(request.data.get('order') or 0), supplier=request.tp_partner).exclude(status__in=('draft', 'approval', 'cancelled')).first()
        if o is None:
            raise AppError('Choose the purchase order the invoice is for.', 'order')
        ref = str(request.data.get('reference') or '').strip()[:60]
        if not ref:
            raise AppError('Enter your invoice number.', 'reference')
        if PortalUpload.objects.filter(partner=request.tp_partner, reference__iexact=ref).exclude(status='rejected').exists():
            raise AppError(f'Invoice {ref} was sent already.', 'reference')
        try:
            dt = timezone.datetime.fromisoformat(str(request.data.get('date'))).date()
        except (TypeError, ValueError):
            raise AppError('Enter the invoice date.', 'date')
        try:
            amt = Decimal(str(request.data.get('amount') or 0))
        except Exception:   # noqa: BLE001
            raise AppError('Enter the total of the invoice.', 'amount')
        f = request.FILES.get('file')
        if f is None:
            raise AppError('Attach the invoice (PDF or a photo).', 'file')
        if f.size > 10 * 1024 * 1024:
            raise AppError('The file is bigger than 10 MB.', 'file')
        if not f.name.lower().endswith(('.pdf', '.png', '.jpg', '.jpeg')):
            raise AppError('Send a PDF or a photo (PNG / JPG).', 'file')
        u = PortalUpload.objects.create(partner=request.tp_partner, order_number=o.number, reference=ref, date=dt, amount=amt, file=f,
                                        note=str(request.data.get('note') or '')[:255])
        from ZeoPurchase.app import app as papp
        papp.event('order', o.pk, f'Invoice {ref} ({amt:,.2f}) sent through the supplier portal', request.user)
        return Response({'id': u.pk, 'status': u.get_status_display()})


class PdfView(TradeBase):
    """GET order/<id> | po/<id> – the printed document in the partner's layout"""
    @guard
    def get(self, request, kind, pk):
        from zeo.appkit.docrows import build_pdf
        if kind == 'order':
            _need(request.tp_customer)
            from ZeoSales.app import app as a
            from ZeoSales.models import Order
            obj = Order.objects.filter(pk=pk, partner=request.tp_partner).exclude(status__in=('quote', 'approval', 'hold')).first()
            reg = a.regs['order']
        elif kind == 'po':
            _need(request.tp_supplier)
            from ZeoPurchase.app import app as a
            from ZeoPurchase.models import Order
            obj = Order.objects.filter(pk=pk, supplier=request.tp_partner).exclude(status__in=('draft', 'approval')).first()
            reg = a.regs['order']
        else:
            obj = None
        if obj is None:
            raise AppError('Not found.', status=404)
        r = HttpResponse(build_pdf(reg, obj, None), content_type='application/pdf')
        r['Content-Disposition'] = f'attachment; filename="{obj.number or getattr(obj, "quote_number", "")}.pdf"'
        return r


class VmiView(TradeBase):
    """v1.96.0 (#247) vendor-managed inventory: GET – the stock of the supplier's items in our warehouses with min / max and what to send;
    POST {agreement, qtys: {product id: qty}} – the supplier's replenishment becomes a purchase order"""
    @guard
    def get(self, request):
        _need(request.tp_supplier)
        from ZeoPurchase.models import VmiAgreement
        from ZeoPurchase import intl as PI
        out = []
        for ag in VmiAgreement.objects.filter(supplier=request.tp_partner, is_active=True).select_related('warehouse'):
            out.append({'agreement': ag.pk, 'warehouse': str(ag.warehouse), 'items': [{'product': r['product'].pk, 'item': r['item'], 'on_hand': float(r['on_hand']),
                                                                                      'on_order': float(r['on_order']), 'min': float(r['min']), 'max': float(r['max']),
                                                                                      'to_send': float(r['to_send'])} for r in PI.vmi_view(ag)]})
        return Response(out)

    @guard
    def post(self, request):
        _need(request.tp_supplier)
        from ZeoPurchase.models import VmiAgreement
        from ZeoPurchase import intl as PI
        ag = VmiAgreement.objects.filter(pk=int(request.data.get('agreement') or 0), supplier=request.tp_partner, is_active=True).first()
        if ag is None:
            raise AppError('No such agreement for you.', 'agreement', status=404)
        try:
            o = PI.vmi_propose(ag, None, {str(k): v for k, v in (request.data.get('qtys') or {}).items()} or None)
        except PI.PurIntlError as e:
            raise AppError(e.message, e.field)
        return Response({'order': o.pk, 'status': o.status, 'lines': o.lines.count()})
