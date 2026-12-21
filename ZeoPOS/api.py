"""ZEO POS till API (/zeo-pos/api/pos/…): boot and the offline catalogue, PIN sign-in, shifts, the sale, returns, parked bills, cash,
receipts, customers, gift cards, promotions, the offline upload, the store hub (device key), F&B (floor, kitchen, KDS, split / merge),
QR ordering at the table and the POS reports."""
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum
from django.http import Http404
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from zeo.appkit.engine import AppError, Denied, guard, need, today
from zeo.appkit.views import Base

from . import fnb as F
from . import more as M
from . import services as S
from .app import app
from .models import LABEL_SIZES
from .models import (Cashier, GiftCard, KitchenTicket, LoyaltyMember, POSEvent, Reason, Register, Sale, SaleLine, Shift, Station, Store, Table)

MGR = ('pos_manager',)
SUP = ('pos_manager', 'pos_supervisor')
CASH = ('pos_manager', 'pos_supervisor', 'pos_cashier')
ALL = CASH + ('pos_viewer',)
TITLES = {'simplified': ('Tax Invoice', 'فاتورة ضريبية'), 'full': ('Tax Invoice', 'فاتورة ضريبية'), 'return': ('Tax Credit Note', 'إشعار دائن ضريبي'),
          'gift': ('Gift receipt', 'إيصال هدية'), 'order': ('Order – not a tax invoice', 'طلب – ليس فاتورة ضريبية')}


def _run(fn):
    try:
        return fn()
    except S.POSError as e:
        raise AppError(e.message, e.field, data=e.data)


def _f(v):
    return float(v or 0)


def _offline_at(data):
    """v1.101.0 the time a register that was offline opened / closed the shift (as a sale keeps its own time): only with "offline",
    never in the future; else now"""
    at = data.get('at') if data.get('offline') else None
    if not at or not isinstance(at, str):
        return None
    try:
        t = timezone.datetime.fromisoformat(at.replace('Z', '+00:00'))
    except ValueError:
        raise AppError('The time of the shift is not a date and time.', 'at')
    if timezone.is_naive(t):
        t = timezone.make_aware(t)
    if t > timezone.now():
        raise AppError('The time of the shift is in the future.', 'at')
    return t


def _reg(request, required=True):
    rid = request.query_params.get('register') or (request.data.get('register') if hasattr(request, 'data') and isinstance(request.data, dict) else None)
    r = Register.objects.select_related('store').filter(pk=rid).first() if rid else None
    if required and r is None:
        raise AppError('Choose the register.', 'register')
    return r


def _cashier(request, data=None):
    """the cashier at the till: the one signed in with the PIN (its id is sent with each call), else the user's own cashier record"""
    cid = (data or {}).get('cashier') or request.query_params.get('cashier')
    c = Cashier.objects.filter(pk=cid, is_active=True).first() if cid else None
    if c is None:
        c = Cashier.objects.filter(user=request.user, is_active=True).first()
    if c is None:
        raise AppError('You are not set up as a cashier – POS › Cashiers.', 'cashier')
    return c


def _rm(x):   # v1.106.16 (QA 4/16) the receipt's VAT summary rounded like the documents: half up, in the currency's decimals
    from decimal import Decimal
    from zeo.money import rmoney
    return rmoney(Decimal(str(x)))


def receipt(sale, gift=False):
    """the receipt (and the tax invoice / credit note) as the till prints it, in English and Arabic"""
    st = S.settings()
    co = S.company_info()
    kind = 'gift' if gift else ('return' if sale.kind == 'return' else 'order' if sale.status in ('layaway', 'order', 'parked') else sale.invoice_type)
    t, t_ar = TITLES[kind]
    try:   # v1.107.2 (QA 13) the title of the country: no "Tax Invoice" where the company charges no VAT (Qatar, Kuwait, not registered);
        # a Saudi B2C receipt is a "Simplified Tax Invoice" (ZATCA)
        from ZeoLedger import services as _LS, zatca as _Z
        _vat = bool(getattr(_LS.settings(), 'vat_registered', True))
        if not _vat and kind in ('simplified', 'full', 'return'):
            t, t_ar = {'simplified': ('Receipt', 'إيصال'), 'full': ('Invoice', 'فاتورة'), 'return': ('Credit Note', 'إشعار دائن')}[kind]
        elif kind == 'simplified' and _Z.is_saudi():
            t, t_ar = 'Simplified Tax Invoice', 'فاتورة ضريبية مبسطة'
    except Exception:   # noqa: BLE001
        pass
    lines = []
    for ln in sale.lines.all():
        x = {'name': ln.name, 'name_ar': ln.product.arabic_name if ln.product_id else '', 'qty': float(ln.qty), 'price': _f(ln.price), 'discount': _f(ln.discount),
             'vat_rate': float(ln.tax_rate), 'net': _f(ln.net), 'vat': _f(ln.vat), 'total': _f(ln.total), 'lot': ln.lot, 'serial': ln.serial,
             'mods': [m.get('name') for m in ln.modifiers or [] if isinstance(m, dict)], 'note': ln.note}
        if gift:
            for k in ('price', 'discount', 'net', 'vat', 'total'):
                x[k] = None
        lines.append(x)
    vat_rates = {}
    for ln in sale.lines.all():
        k = float(ln.tax_rate)
        v = vat_rates.setdefault(k, {'rate': k, 'net': 0.0, 'vat': 0.0})
        v['net'] += _f(ln.net)
        v['vat'] += _f(ln.vat)
    store = sale.store
    out = {'id': sale.pk, 'number': sale.number, 'title': t, 'title_ar': t_ar, 'kind': kind, 'at': timezone.localtime(sale.at).strftime('%d/%m/%Y %H:%M'),
           'company': co['name'], 'company_ar': co['name_ar'], 'store': store.name, 'store_ar': store.name_ar, 'address': store.address, 'address_ar': store.address_ar,
           'phone': store.phone, 'trn': store.trn or co['trn'], 'register': str(sale.register.code), 'cashier': str(sale.cashier or ''),
           'lines': lines, 'subtotal': None if gift else _f(sale.subtotal), 'discount': None if gift else _f(sale.discount), 'vat': None if gift else _f(sale.vat),
           'total': None if gift else _f(sale.total), 'service_charge': None if gift else _f(sale.service_charge),
           'vat_rates': [] if gift else [dict(v, net=float(_rm(v['net'])), vat=float(_rm(v['vat']))) for v in vat_rates.values()],
           'payments': [] if gift else [{'method': p.method.name, 'method_ar': p.method.name_ar, 'amount': _f(p.amount), 'ref': p.reference,
                                         'fx': f'{p.foreign_amount} {p.currency}' if p.currency else '', 'tip': _f(p.tip)} for p in sale.payments.select_related('method')],
           'paid': None if gift else _f(sale.paid), 'change': None if gift else _f(sale.change), 'currency': st.currency,
           'language': st.receipt_language, 'footer': st.receipt_footer, 'footer_ar': st.receipt_footer_ar, 'offline': sale.offline,
           'return_days': st.return_days, 'barcode': st.receipt_barcode, 'original': sale.original.number if sale.original_id else '', 'table': sale.table.code if sale.table_id else '',
           'points': sale.loyalty_earned, 'qr': f'{sale.number}|{store.trn or co["trn"]}|{sale.at.isoformat()}|{sale.total}|{sale.vat}'}
    if not gift and kind not in ('order',):
        try:   # v1.107.2 (QA 13) a Saudi receipt is a simplified tax invoice: the ZATCA phase 1 QR code (TLV) instead of the plain text
            from ZeoLedger import zatca as _Z
            if _Z.is_saudi():
                out['qr'] = _Z.phase1_qr(co['name_ar'] or co['name'], store.trn or co['trn'], sale.at, sale.total, sale.vat)
                out['qr_kind'] = 'zatca'
        except Exception:   # noqa: BLE001 – the receipt prints anyway
            pass
    # v1.98.0 order number to call, brand, tags, answers, the QR code to ask for a tax invoice
    out.update({'call_no': sale.call_no, 'brand': str(sale.brand) if sale.brand_id else '', 'tags': sale.tags or [],
                'answers': [a for a in sale.answers or [] if a.get('answer')], 'vat_treatment': sale.get_vat_treatment_display() if sale.vat_treatment else ''})
    from .api6 import receipt_extra
    receipt_extra(sale, out, gift)   # v1.99.0 warranty dates, tickets, next-visit coupon, rounding
    if sale.brand_id and sale.brand.receipt_footer:
        out['footer'] = sale.brand.receipt_footer
    if sale.vat_treatment:
        out['footer'] = (out.get('footer') or '') + (' – Zero-rated export supply' if sale.vat_treatment == 'export' else ' – Outside the scope of UAE VAT (designated zone)')
    if not gift and kind not in ('return', 'order') and sale.kind == 'sale' and sale.invoice_type != 'full' and _features().get('invoice_qr'):
        from .more import invoice_token
        from django.db import connection
        out['invoice_link'] = f'{_public_base()}/pos-invoice/{connection.schema_name}/{invoice_token(sale)}'
    if sale.invoice_type == 'full' or kind == 'return':
        c = sale.customer
        out['customer'] = {'name': sale.customer_name or (c.name if c else ''), 'trn': sale.customer_trn or (c.tax_id if c else ''),
                           'address': ', '.join(x for x in ((c.street, c.city, c.country) if c else ()) if x)}
    return out


class POSView(Base):
    """the till API: one view, the second part of the path picks the call"""

    def _who(self, request, roles=CASH):
        need(self.app.any(request, *roles), 'You have no POS role for this – ask the store manager.')

    @guard
    def get(self, request, call):
        q = request.query_params
        from . import api6
        r6 = api6.get(self, request, call)   # v1.99.0 phase 6
        if r6 is not None:
            return r6
        if call == 'boot':
            self._who(request, ALL)
            r = _reg(request, required=False)
            regs = [{'id': x.pk, 'name': str(x), 'store': x.store_id, 'layout': x.layout, 'theme': x.theme, 'blocked': x.blocked}
                    for x in Register.objects.filter(is_active=True).select_related('store')]
            if r is None:
                return Response({'registers': regs})
            if not S.PayMethod.objects.exclude(journal=None).exists():
                app.hooks['pos_activated']()
            cat = S.catalogue(r.store, register=r)
            me = Cashier.objects.filter(user=request.user).first()
            sh = Shift.objects.filter(register=r, status='open').select_related('cashier').first()
            return Response({'registers': regs, 'register': {'id': r.pk, 'name': str(r), 'code': r.code, 'prefix': r.prefix, 'last_no': r.last_no, 'layout': r.layout,
                                                             'theme': r.theme, 'scale_prefix': r.scale_prefix, 'drawer': r.drawer, 'printer': r.printer,
                                                             'printer_address': r.printer_address, 'paper': r.paper_mm, 'label_route': r.label_route,
                                                             'label_printer': r.label_printer, 'label_lang': r.label_lang, 'label_size': r.label_size, 'label_dpi': r.label_dpi,
                                                             'kot_printers': Station.objects.filter(store=r.store, is_active=True).exclude(printer_route='').exists(),
                                                             'categories': list(r.categories.values_list('id', flat=True)), 'start_category': r.start_category_id,
                                                             'pos_categories': list(r.pos_categories.values_list('id', flat=True)),
                                                             'methods': list(r.methods.values_list('id', flat=True)), 'receipt_print': r.receipt_print,
                                                             'order_types': list(r.order_types.values_list('id', flat=True)), 'scale_link': r.scale_link,
                                                             'scale_baud': r.scale_baud, 'quick_pages': M.quick_pages(r),
                                                             'inclusive': S.inclusive(r), 'vat_treatment': r.vat_treatment,
                                                             'default_vat': float(r.default_tax.rate) if r.default_tax_id and r.default_tax.kind in ('vat', 'gst') else None,
                                                             'prices': S.register_prices(r),
                                                             'blocked': r.blocked, 'terminal': r.terminal, 'display': r.customer_display,
                                                             **api6.register_extra(r)},
                             'shift': {'id': sh.pk, 'number': sh.number, 'cashier': sh.cashier_id, 'cashier_name': str(sh.cashier), 'opened': sh.opened_at.isoformat(),
                                       'float': _f(sh.opening_float)} if sh else None,
                             'me': {'id': me.pk, 'name': me.name, 'role': me.role, 'training': me.training} if me else None,
                             'features': _features(),
                             'rights': {'manager': self.app.any(request, *MGR), 'supervisor': self.app.any(request, *SUP)}, **cat})
        if call == 'item':
            self._who(request)
            r = _reg(request)
            x = _run(lambda: S.find_item(q.get('code'), r.store, r))
            if x is None:
                raise AppError(f'No item with the code {q.get("code")}.', 'code')
            p = x['product']
            t, rate = S.tax_for(p, r)
            return Response({'id': p.pk, 'name': p.name, 'name_ar': p.arabic_name, 'price': _f(S.store_price(p, r.store, register=r)), 'vat': float(rate), 'qty': float(x['qty']),
                             'uom': x['uom'].pk if x.get('uom') else None, 'factor': float(x['factor']), 'scale': x.get('scale', ''), 'tracking': S.tracking(p),
                             'on_hand': S.on_hand(p, r.store), 'lot': x.get('lot') or '', 'serial': x.get('serial') or '', 'expiry': x.get('expiry')})
        if call == 'stock':
            self._who(request)
            from ZeoMasters.models import Product
            p = Product.objects.filter(pk=q.get('product')).first()
            if p is None:
                raise Http404
            return Response({'stores': [{'id': s.pk, 'store': str(s), 'on_hand': S.on_hand(p, s)} for s in Store.objects.filter(is_active=True).exclude(warehouse=None)]})
        if call == 'customers':
            self._who(request)
            from ZeoMasters.models import Partner
            t = (q.get('q') or '').strip()
            qs = Partner.objects.filter(status='active')
            if t:
                tail = ''.join(c for c in t if c.isdigit())[-9:]
                qs = qs.filter(Q(name__icontains=t) | Q(arabic_name__icontains=t) | (Q(mobile__endswith=tail) | Q(phone__endswith=tail) if len(tail) >= 6 else Q(pk=0)))
            out = []
            for c in qs.order_by('name', 'pk')[:20]:
                m = LoyaltyMember.objects.filter(customer=c, is_active=True).select_related('tier').first()
                out.append({'id': c.pk, 'name': c.name, 'name_ar': c.arabic_name, 'phone': c.mobile or c.phone, 'trn': c.tax_id, 'credit_limit': _f(c.credit_limit),
                            'member': {'card': m.card_no, 'points': m.points, 'tier': m.tier.name if m.tier_id else ''} if m else None})
            return Response({'customers': out})
        if call == 'history':
            self._who(request)
            from ZeoMasters.models import Partner
            from .growth import history
            c = Partner.objects.filter(pk=q.get('customer')).first()
            return Response({'history': history(c) if c else []})
        if call == 'lookup':
            self._who(request)
            s = Sale.objects.filter(Q(number=q.get('number')) | Q(client_uuid=q.get('number')), kind='sale').first()
            num = str(q.get('number') or '').strip()
            if s is None and num.isdigit() and 0 < len(num) <= 6:   # v1.107.15 (manual test on 1.107.14) "1" was refused: 3 digits were needed
                # v1.107.10 (manual QA on 1.107.9): the cashier types the number printed at the end of the receipt ("000001" or "1") –
                # "Receipt 000001 is not found" unless the whole "QSS-QSS-1-000001" was typed. Found at this register's store when only one matches.
                try:
                    r_ = _reg(request, required=False)   # the till sends no register with the lookup: then every store, still only one match
                    st_ = Sale.objects.filter(kind='sale', number__endswith='-' + num.zfill(6))
                    if r_ is not None:
                        st_ = st_.filter(store=r_.store)
                    st_ = st_.order_by('-at')[:2]
                    s = st_[0] if len(st_) == 1 else None
                except Exception:   # noqa: BLE001
                    s = None
            if s is None:
                raise AppError(f'Receipt {q.get("number")} is not found.', 'number')
            rows = []
            for ln in s.lines.all():
                back = -(SaleLine.objects.filter(original_line=ln, sale__status='done').aggregate(v=Sum('qty'))['v'] or 0)
                rows.append({'line': ln.pk, 'product': ln.product_id, 'name': ln.name, 'qty': float(ln.qty), 'returned': float(back), 'can': float(ln.qty - back),
                             'price': _f(ln.total / ln.qty) if ln.qty else 0, 'lot': ln.lot, 'serial': ln.serial})
            return Response({'sale': {'id': s.pk, 'number': s.number, 'date': s.business_date.isoformat(), 'total': _f(s.total), 'customer': s.customer_id,
                                      'customer_name': s.customer_name, 'methods': [p.method.code for p in s.payments.select_related('method')],
                                      'days': (today() - s.business_date).days}, 'lines': rows})
        if call == 'parked':
            self._who(request)
            r = _reg(request)
            qs = Sale.objects.filter(store=r.store, status__in=('parked', 'layaway', 'order')).order_by('-at', '-pk')[:50]
            return Response({'bills': [{'id': s.pk, 'uuid': s.client_uuid, 'number': s.number, 'status': s.status, 'at': timezone.localtime(s.at).strftime('%d/%m %H:%M'),
                                        'customer': s.customer_name, 'total': _f(s.total), 'paid': _f(s.paid), 'table': s.table.code if s.table_id else '',
                                        'lines': [{'product': ln.product_id, 'name': ln.name, 'qty': float(ln.qty), 'price': _f(ln.price), 'discount': _f(ln.discount),
                                                   'reason': ln.reason_id, 'vat': float(ln.tax_rate), 'modifiers': ln.modifiers, 'note': ln.note, 'course': ln.course,
                                                   'seat': ln.seat, 'line': ln.pk, 'sent': ln.kitchen_status}
                                                  for ln in s.lines.all()]} for s in qs]})
        if call == 'receipt':
            self._who(request, ALL)
            s = Sale.objects.filter(pk=q.get('id')).first() or Sale.objects.filter(number=q.get('number')).first()
            if s is None:
                raise Http404
            s.printed += 1
            s.save(update_fields=['printed'])
            return Response(receipt(s, gift=q.get('gift') == '1'))
        if call == 'x':
            self._who(request)
            sh = Shift.objects.filter(pk=q.get('shift')).first()
            if sh is None:
                raise Http404
            rep = S.shift_report(sh)
            if sh.blind and sh.status == 'open' and not self.app.any(request, *SUP):
                rep.pop('expected_cash', None)
                rep.pop('over_short', None)
            return Response(rep)
        if call == 'giftcard':
            self._who(request)
            c = GiftCard.objects.filter(code=(q.get('code') or '').strip().upper()).first()
            if c is None:
                raise AppError('This card is not known.', 'code')
            return Response({'code': c.code, 'kind': c.kind, 'balance': _f(c.balance), 'status': c.status, 'expires': c.expires.isoformat() if c.expires else None})
        if call == 'floor':
            self._who(request)
            r = _reg(request)
            return Response({'floors': F.floor_plan(r.store)})
        if call == 'kds':
            self._who(request, ALL)
            st = Station.objects.filter(pk=q.get('station')).first()
            if st is None:
                return Response({'stations': [{'id': x.pk, 'name': str(x), 'store': x.store_id, 'hub': x.store.hub_url, 'screen': x.screen, 'printer': x.printer_route}
                                              for x in Station.objects.filter(is_active=True).select_related('store')]})
            return Response({'station': str(st), 'store': st.store_id, 'hub': st.store.hub_url, 'target': st.target_minutes, 'tickets': F.kds(st)})
        if call == 'report':
            self._who(request, ALL)
            start = date.fromisoformat(q.get('start')) if q.get('start') else today() - timedelta(days=6)
            end = date.fromisoformat(q.get('end')) if q.get('end') else today()
            store = Store.objects.filter(pk=q.get('store')).first() if q.get('store') else None
            kind = q.get('kind') or 'day'
            if kind in ('day', 'hour', 'store', 'cashier', 'item', 'category'):
                rows = S.sales_report(start, end, store, kind)
            elif kind == 'payments':
                rows = S.payment_mix(start, end, store)
            elif kind == 'exceptions':
                rows = [{'at': timezone.localtime(e.at).strftime('%d/%m %H:%M'), 'what': e.model.replace('audit.', ''), 'text': e.text}
                        for e in POSEvent.objects.filter(model__startswith='audit.', at__date__gte=start, at__date__lte=end)[:500]]
            elif kind == 'tables':
                rows = F.table_turnover(start, end, store)
            elif kind == 'kitchen':
                rows = F.kitchen_times(start, end, store)
            elif kind == 'menu':
                rows = F.menu_engineering(start, end, store)
            elif kind == 'stores':
                from .growth import combined
                rows = combined(start, end, q.get('group') or None)
            elif kind == 'negative':
                rows = self._negative(store)
            elif kind == 'forecast':   # v1.98.0
                rows = M.forecast(store or Store.objects.filter(is_active=True).first(), q.get('days') or None)
            elif kind == 'brands':
                rows = M.brand_sales(start, end, store)
            elif kind == 'answers':
                rows = M.answers_report(start, end, store)
            else:
                raise AppError('Unknown report.')
            return Response({'kind': kind, 'start': start.isoformat(), 'end': end.isoformat(), 'rows': rows})
        if call == 'soldout':   # v1.98.0 the till and the QR menu refresh it every minute
            self._who(request)
            r = _reg(request)
            cl, pcl = M.closed_sets(r.store)
            return Response({'sold_out': M.sold_out_ids(r.store), 'closed': cl, 'closed_pos': pcl})
        if call == 'prices':   # v1.98.0 the customer's price list (the till re-prices the bill when the customer is chosen)
            self._who(request)
            r = _reg(request)
            from ZeoMasters.models import Partner
            c = Partner.objects.filter(pk=q.get('customer')).first()
            if c is None or not c.price_book_id:
                return Response({'prices': {}})
            from ZeoMasters.models import Product
            ids = [int(x) for x in (q.get('items') or '').split(',') if x.strip().isdigit()][:500]
            out = {}
            for p in Product.objects.filter(pk__in=ids):
                out[str(p.pk)] = _f(S.store_price(p, r.store, customer=c, register=r))
            return Response({'prices': out, 'book': str(c.price_book)})
        if call == 'pricecheck':
            self._who(request)
            r = _reg(request, required=False)
            st = r.store if r is not None else Store.objects.filter(pk=q.get('store')).first() or Store.objects.filter(is_active=True).first()
            x = _run(lambda: S.find_item(q.get('code'), st, r))
            if x is None:
                raise AppError(f'No item with the code {q.get("code")}.', 'code')
            p = x['product']
            t, rate = S.tax_for(p, r)
            oh = S.on_hand(p, st)
            mi = getattr(p, 'pos_menu', None) if hasattr(p, 'pos_menu') else None
            return Response({'id': p.pk, 'name': p.name, 'name_ar': p.arabic_name, 'barcode': p.barcode, 'price': _f(S.store_price(p, st, register=r)), 'vat': float(rate),
                             'on_hand': float(oh) if oh is not None else None, 'sold_out': p.pk in M.sold_out_ids(st),
                             'kcal': mi.calories if mi else None, 'allergens': mi.allergens if mi else []})
        if call == 'reservations':
            self._who(request)
            _need('reservations')
            r = _reg(request)
            return Response({'list': M.reservation_list(r.store, date.fromisoformat(q['day']) if q.get('day') else None), 'soon': M.reserved_soon(r.store)})
        if call == 'orders':
            self._who(request)
            _need('sales_link')
            return Response({'orders': _run(lambda: M.open_orders(q.get('customer') or None, q.get('q') or ''))})
        if call == 'order_lines':
            self._who(request)
            _need('sales_link')
            r = _reg(request)
            return Response(_run(lambda: M.order_lines(int(q.get('id') or 0), r.store, r)))
        if call == 'invoices':
            self._who(request)
            _need('sales_link')
            return Response({'invoices': _run(lambda: M.open_invoices(int(q.get('customer') or 0)))})
        if call == 'handheld':   # v1.98.0 the store handheld: the stores, and the transfers on their way to the store
            self._who(request)
            _need('handheld')
            stores = [{'id': s.pk, 'name': str(s), 'warehouse': s.warehouse_id} for s in Store.objects.filter(is_active=True)]
            st = Store.objects.filter(pk=q.get('store')).first()
            return Response({'stores': stores, 'transfers': _run(lambda: M.incoming(st)) if st else []})
        if call == 'board_link':
            self._who(request, SUP)
            r = _reg(request)
            return Response({'token': S.store_token(r.store)})
        if call == 'labels':
            self._who(request, SUP)
            st = Store.objects.filter(pk=q.get('store')).first() or Store.objects.filter(is_active=True).first()
            rows = _run(lambda: S.labels_for(st, q.get('items'), q.get('doc') or None, q.get('changed') == '1'))
            regs = [{'id': x.pk, 'name': str(x), 'route': x.label_route, 'address': x.label_printer, 'lang': x.label_lang, 'size': x.label_size, 'dpi': x.label_dpi,
                     'hub': st.hub_url if st and st.mode == 'hub' else (st.hub_url if st else '')} for x in Register.objects.filter(store=st, is_active=True)] if st else []
            found = []
            if (q.get('q') or '').strip():
                from ZeoMasters.models import Product
                s = q['q'].strip()
                found = [{'id': p.pk, 'name': p.name, 'barcode': p.barcode, 'number': p.number} for p in Product.objects.filter(is_active=True, is_sold=True).filter(
                    Q(name__icontains=s) | Q(arabic_name__icontains=s) | Q(barcode=s) | Q(number__iexact=s) | Q(code__iexact=s)).order_by('name', 'pk')[:30]]
            return Response({'store': str(st) if st else '', 'store_id': st.pk if st else None, 'currency': S.settings().currency, 'labels': rows, 'registers': regs, 'found': found,
                             'stores': [{'id': x.pk, 'name': str(x)} for x in Store.objects.filter(is_active=True)],
                             'sizes': [list(x) for x in LABEL_SIZES]})
        raise Http404

    def _negative(self, store):
        """items whose store stock went below zero (two registers sold the last unit offline – both sales stand)"""
        from ZeoMasters.models import Product
        out = []
        stores = [store] if store else list(Store.objects.filter(is_active=True).exclude(warehouse=None))
        ids = set(SaleLine.objects.filter(sale__store__in=stores, product__track_stock=True).order_by().values_list('product_id', flat=True).distinct())
        for p in Product.objects.filter(pk__in=ids):
            for s in stores:
                oh = S.on_hand(p, s)
                if oh is not None and oh < 0:
                    out.append({'store': str(s), 'item': p.name, 'on_hand': oh, 'receipts': ''})
        for s in stores:   # receipts whose stock could not be taken (the warehouse does not allow negative stock)
            for x in Sale.objects.filter(store=s, status='done', stock_ref='', lines__product__track_stock=True).distinct()[:200]:
                out.append({'store': str(s), 'item': ', '.join(ln.name for ln in x.lines.all()[:4]), 'on_hand': None, 'receipts': x.number})
        return out

    @guard
    def post(self, request, call):
        data = request.data if isinstance(request.data, dict) else {}
        from . import api6
        r6 = api6.post(self, request, call)   # v1.99.0 phase 6
        if r6 is not None:
            return r6
        if call == 'pin':
            self._who(request)
            r = _reg(request)
            c = Cashier.objects.filter(pk=data.get('cashier')).first()
            if c is None:
                raise AppError('Choose the cashier.', 'cashier')
            _run(lambda: S.check_pin(c, data.get('pin')))
            if c.stores.exists() and not c.stores.filter(pk=r.store_id).exists():
                raise AppError(f'{c} does not work in {r.store}.')
            return Response({'id': c.pk, 'name': c.name, 'role': c.role, 'limit': float(S.limit_of(c)), 'layout': c.layout, 'theme': c.theme, 'language': c.language})
        if call == 'approve':
            self._who(request)
            r = _reg(request)
            a = _run(lambda: S.approver(data.get('pin'), store=r.store))
            return Response({'id': a.pk, 'name': a.name, 'role': a.role, 'limit': float(S.limit_of(a))})
        if call == 'open':
            self._who(request)
            r = _reg(request)
            c = _cashier(request, data)
            sh = _run(lambda: S.open_shift(r, c, data.get('float') or 0, request.user, on=_offline_at(data)))
            return Response({'id': sh.pk, 'number': sh.number, 'cashier': c.pk, 'cashier_name': c.name, 'opened': sh.opened_at.isoformat(), 'float': _f(sh.opening_float)})
        if call == 'move':
            self._who(request)
            sh = Shift.objects.filter(pk=data.get('shift')).first()
            if sh is None:
                raise Http404
            c = _cashier(request, data)
            appr = None
            if data.get('kind') == 'out' and c.role == 'cashier':
                appr = _run(lambda: S.approver(data.get('approval_pin'), store=sh.store))
            m = _run(lambda: S.cash_move(sh, data.get('kind'), data.get('amount'), Reason.objects.filter(pk=data.get('reason')).first(), data.get('note') or '',
                                         request.user, appr, client_uuid=data.get('uuid') or ''))
            return Response({'id': m.pk, 'expected': None if sh.blind and c.role == 'cashier' else _f(S.expected_cash(sh))})
        if call == 'nosale':
            self._who(request)
            sh = Shift.objects.filter(pk=data.get('shift')).first()
            if sh is None:
                raise Http404
            c = _cashier(request, data)
            _run(lambda: S.no_sale(sh, c, Reason.objects.filter(pk=data.get('reason')).first(), request.user))
            return Response({'ok': True})
        if call == 'voidline':
            self._who(request)
            sh = Shift.objects.filter(pk=data.get('shift')).first()
            S.void_line_log(sh, _cashier(request, data), str(data.get('name') or '')[:120], data.get('amount') or 0, request.user)
            return Response({'ok': True})
        if call == 'close':
            self._who(request)
            sh = Shift.objects.filter(pk=data.get('shift')).first()
            if sh is None:
                raise Http404
            c = _cashier(request, data)
            if sh.cashier_id != c.pk and c.role == 'cashier':
                raise Denied('Only the shift\'s cashier or a supervisor closes it.')
            _run(lambda: S.close_shift(sh, count=data.get('count') or None, counted=data.get('counted'), other=data.get('other'), user=request.user,
                                       offline=bool(data.get('offline')), note=data.get('note') or '', pin=data.get('approval_pin'), cashier=c,
                                       at=_offline_at(data)))
            rep = S.shift_report(sh)
            if sh.blind and c.role == 'cashier':
                rep['expected_cash'] = rep['over_short'] = None
            if data.get('post') and self.app.any(request, *MGR):
                try:
                    S.post_shift(sh, request.user)
                    rep['posted'] = sh.invoice_ref
                except S.POSError as e:
                    rep['post_error'] = e.message
            return Response(rep)
        if call == 'sale':
            self._who(request)
            r = _reg(request)
            c = _cashier(request, data)
            s = _run(lambda: S.save_sale(data, r, c, request.user))
            return Response({'id': s.pk, 'number': s.number, 'status': s.status, 'duplicate': getattr(s, '_duplicate', False), 'receipt': receipt(s)})
        if call == 'void':
            self._who(request)
            s = Sale.objects.filter(pk=data.get('sale')).first()
            if s is None:
                raise Http404
            c = _cashier(request, data)
            _run(lambda: S.void_sale(s, Reason.objects.filter(pk=data.get('reason')).first(), c, data.get('approval_pin'), request.user))
            return Response({'ok': True, 'number': s.number})
        if call == 'customer':
            self._who(request)
            p, made = _run(lambda: S.quick_customer(data.get('name') or '', data.get('phone') or '', request.user, data.get('email') or '', data.get('trn') or ''))
            if data.get('member') and not LoyaltyMember.objects.filter(customer=p).exists():
                LoyaltyMember.objects.create(customer=p, card_no=self.app.next_number('member', 'LM'), consent_messages=bool(data.get('consent')),
                                             birthday=data.get('birthday') or None)
            return Response({'id': p.pk, 'name': p.name, 'phone': p.mobile, 'trn': p.tax_id, 'new': made})
        if call == 'price':
            self._who(request)
            from ZeoMasters.models import Partner
            from .growth import apply_promotions, member_of
            r = _reg(request)
            cust = Partner.objects.filter(pk=data.get('customer')).first() if data.get('customer') else None
            from ZeoMasters.models import Product
            cats = dict(Product.objects.filter(pk__in=[x.get('product') for x in data.get('lines') or [] if x.get('product')]).values_list('id', 'category_id'))
            lines = [dict(x, category=cats.get(x.get('product'))) for x in data.get('lines') or []]
            res = apply_promotions(lines, r.store, member=member_of(cust), coupon=data.get('coupon') or '')
            return Response(res)
        if call == 'upload':
            # the light offline queue of a browser register (signed-in user) – phase 2 registers and hubs use the device key (HubView)
            self._who(request)
            r = _reg(request)
            res = S.upload(r, data.get('sales') or [], request.user, moves=data.get('moves') or [])
            r.waiting = int(data.get('waiting') or 0)
            return Response(res)
        if call == 'seen':
            self._who(request)
            r = _reg(request)
            Register.objects.filter(pk=r.pk).update(last_seen=timezone.now(), waiting=int(data.get('waiting') or 0))
            return Response({'ok': True, 'blocked': r.blocked})
        if call == 'hh_count':   # v1.98.0 the handheld's stock count → a posted count in Inventory
            self._who(request, SUP)
            _need('handheld')
            st = Store.objects.filter(pk=data.get('store')).first()
            if st is None:
                raise Http404
            return Response(_run(lambda: M.post_count(st, data.get('lines') or [], request.user)))
        if call == 'hh_receive':
            self._who(request)
            _need('handheld')
            return Response(_run(lambda: M.receive(int(data.get('doc') or 0), data.get('qtys') or {}, request.user)))
        if call == 'badge':   # v1.98.0 sign in by scanning the employee's badge
            self._who(request)
            _need('controls')
            r = _reg(request)
            c = _run(lambda: S.cashier_by_badge(data.get('badge')))
            if c.stores.exists() and not c.stores.filter(pk=r.store_id).exists():
                raise AppError(f'{c} does not work in {r.store}.')
            return Response({'id': c.pk, 'name': c.name, 'role': c.role, 'limit': float(S.limit_of(c)), 'layout': c.layout, 'theme': c.theme, 'language': c.language,
                             'training': c.training})
        if call == 'soldout':
            self._who(request)
            r = _reg(request)
            M.set_sold_out(r.store, data.get('product'), bool(data.get('sold_out')), request.user)
            return Response({'sold_out': M.sold_out_ids(r.store)})
        if call == 'reserve':
            self._who(request)
            _need('reservations')
            r = _reg(request)
            x = _run(lambda: M.book(r.store, data, request.user))
            return Response({'id': x.pk, 'number': x.number})
        if call == 'seat':
            self._who(request)
            _need('reservations')
            from .models import Reservation
            x = Reservation.objects.filter(pk=data.get('id')).first()
            if x is None:
                raise Http404
            tb = Table.objects.filter(pk=data.get('table')).first() if data.get('table') else None
            _run(lambda: M.seat(x, tb, request.user))
            return Response({'ok': True})
        if call == 'reservation':
            self._who(request)
            _need('reservations')
            from .models import Reservation
            x = Reservation.objects.filter(pk=data.get('id')).first()
            if x is None:
                raise Http404
            _run(lambda: M.set_reservation_status(x, data.get('status'), request.user))
            return Response({'ok': True})
        if call == 'collect':
            self._who(request)
            _need('sales_link')
            r = _reg(request)
            sh = Shift.objects.filter(register=r, status='open').first()
            if sh is None:
                raise AppError('Open the shift first.')
            from .models import PayMethod
            m = PayMethod.objects.filter(pk=data.get('method'), is_active=True).first()
            if m is None or m.kind not in ('cash', 'card'):
                raise AppError('Choose cash or card.', 'method')
            c = Cashier.objects.filter(pk=data.get('cashier')).first() or Cashier.objects.filter(user=request.user).first()
            return Response(_run(lambda: M.collect(sh, c, int(data.get('customer') or 0), m, data.get('amount'), data.get('invoices'), request.user)))
        if call == 'margin':   # cost and margin of the bill – managers only
            self._who(request, MGR)
            _need('margin')
            r = _reg(request)
            from ZeoMasters.models import Product
            out, tot_net, tot_cost = [], Decimal(0), Decimal(0)
            for x in data.get('lines') or []:
                p = Product.objects.filter(pk=x.get('product')).first()
                if p is None:
                    continue
                qty = Decimal(str(x.get('qty') or 1))
                net = Decimal(str(x.get('net') or 0))
                cost = S.unit_cost(p, r.store) * qty
                tot_net += net
                tot_cost += cost
                out.append({'product': p.pk, 'cost': _f(cost), 'margin': _f(net - cost), 'pct': float(round((net - cost) / net * 100, 1)) if net else None})
            return Response({'lines': out, 'cost': _f(tot_cost), 'margin': _f(tot_net - tot_cost),
                             'pct': float(round((tot_net - tot_cost) / tot_net * 100, 1)) if tot_net else None})
        if call == 'eod':   # end of day: the checks and the report by email
            self._who(request, SUP)
            _need('eod')
            r = _reg(request)
            return Response(_run(lambda: S.end_of_day(r.store, request.user, bool(data.get('send')))))
        if call == 'kot_claim':   # v1.98.0 the device prints the KOTs of the stations with a printer
            self._who(request)
            st = Store.objects.filter(pk=data.get('store')).first() or (_reg(request).store if _reg(request, required=False) else None)
            if st is None:
                raise Http404
            return Response({'tickets': F.claim_kots(st)})
        if call == 'kot_failed':
            self._who(request)
            return Response({'back': F.unclaim_kots(data.get('ids'))})
        if call == 'labels_done':
            self._who(request, SUP)
            st = Store.objects.filter(pk=data.get('store')).first()
            if st is None:
                raise Http404
            S.labels_printed(st, data.get('products'))
            return Response({'ok': True})
        if call == 'barcodes':
            self._who(request, SUP)
            _need('store_stock')
            made = _run(lambda: S.own_barcodes(data.get('products'), request.user))
            return Response({'made': {str(k): v for k, v in made.items()}})
        if call == 'kitchen':
            self._who(request)
            s = Sale.objects.filter(pk=data.get('sale')).first()
            if s is None:
                raise Http404
            made = F.send_to_kitchen(s, data.get('course'))
            return Response({'tickets': [{'id': t.pk, 'station': str(t.station), 'lines': t.lines} for t in made]})
        if call == 'bump':
            self._who(request, ALL)
            t = KitchenTicket.objects.filter(pk=data.get('ticket')).select_related('station').first()
            if t is None:
                raise Http404
            F.bump(t, str(request.user))
            return Response({'id': t.pk, 'status': t.status})
        if call == 'table':
            self._who(request)
            t = Table.objects.filter(pk=data.get('table')).first()
            if t is None:
                raise Http404
            st = data.get('status')
            if st not in dict(Table._meta.get_field('status').choices):
                raise AppError('Unknown table status.')
            t.status = st
            t.seated_at = timezone.now() if st == 'seated' else (None if st in ('free', 'dirty') else t.seated_at)
            t.save(update_fields=['status', 'seated_at'])
            return Response({'ok': True})
        if call in ('split', 'split_even', 'merge', 'move_table'):
            self._who(request)
            r = _reg(request)
            c = _cashier(request, data)
            s = Sale.objects.filter(pk=data.get('sale')).first()
            if s is None:
                raise Http404
            if call == 'split':
                n = _run(lambda: F.split_bill(s, data.get('lines') or [], r, c))
                return Response({'new': n.pk, 'number': n.number})
            if call == 'split_even':
                bills = _run(lambda: F.split_even(s, data.get('parts'), r, c))
                return Response({'bills': [{'id': b.pk, 'number': b.number, 'total': _f(b.total)} for b in bills]})
            if call == 'merge':
                others = list(Sale.objects.filter(pk__in=data.get('others') or []))
                _run(lambda: F.merge_bills(s, others))
                return Response({'id': s.pk, 'total': _f(s.total)})
            t = Table.objects.filter(pk=data.get('table')).first()
            _run(lambda: F.move_table(s, t))
            return Response({'ok': True})
        if call == 'setup':
            self._who(request, MGR)
            app.hooks['pos_activated'](request.user)
            return Response({'ok': True})
        raise Http404


class HubView(Base):
    """phase 2: the offline register app and the store hub sign in with the register's device key (X-POS-Key), not a user session.
    GET pull – the catalogue of the store; POST push – sales, cash moves and offline Z closes of the store's registers (each sale saved once)."""
    permission_classes = [AllowAny]
    needs_activation = True

    def _dev(self, request):
        rid = request.headers.get('X-POS-Register') or request.query_params.get('register')
        r = Register.objects.select_related('store').filter(pk=rid).first() if rid else None
        if r is None or not r.key_ok(request.headers.get('X-POS-Key') or ''):
            raise Denied('This device is not paired with the register (or its key was replaced).')
        if r.blocked:
            raise Denied(f'Register {r} is blocked.')
        Register.objects.filter(pk=r.pk).update(last_seen=timezone.now())
        return r

    @guard
    def get(self, request, call):
        r = self._dev(request)
        if call == 'pull':
            cat = S.catalogue(r.store, register=r)
            cat['registers'] = [{'id': x.pk, 'code': x.code, 'prefix': x.prefix, 'last_no': x.last_no, 'layout': x.layout, 'theme': x.theme,
                                 'backup_hub': x.is_backup_hub} for x in r.store.registers.filter(is_active=True)]
            cat['open_bills'] = [{'uuid': s.client_uuid, 'number': s.number, 'table': s.table_id, 'total': _f(s.total)}
                                 for s in Sale.objects.filter(store=r.store, status='parked')]
            return Response(cat)
        if call == 'status':
            return Response({'register': str(r), 'store_mode': r.store.mode, 'blocked': r.blocked, 'server_time': timezone.now().isoformat()})
        raise Http404

    @guard
    def post(self, request, call):
        r = self._dev(request)
        data = request.data if isinstance(request.data, dict) else {}
        if call == 'push':
            hub = bool(data.get('hub'))
            res = S.upload(r, data.get('sales') or [], None, via_hub=hub, moves=data.get('moves') or [])
            closes = []
            for z in data.get('closes') or []:
                sh = Shift.objects.filter(register_id=z.get('register') or r.pk, status='open').first()
                if sh:
                    try:
                        S.close_shift(sh, count=z.get('count'), counted=z.get('counted'), offline=True, note='Closed offline – matched on sync')
                        closes.append({'shift': sh.number, 'z': sh.z_no, 'over_short': _f(sh.over_short),
                                       'matched': abs(_f(sh.counted_cash) - float(z.get('counted') or sh.counted_cash or 0)) < 0.01})
                    except S.POSError as e:
                        closes.append({'shift': sh.number, 'error': e.message})
            res['closes'] = closes
            Register.objects.filter(pk=r.pk).update(waiting=int(data.get('waiting') or 0))
            return Response(res)
        if call == 'open':
            c = Cashier.objects.filter(pk=data.get('cashier')).first()
            if c is None:
                raise AppError('Choose the cashier.')
            sh = Shift.objects.filter(register=r, status='open').first() or _run(lambda: S.open_shift(r, c, data.get('float') or 0))
            return Response({'id': sh.pk, 'number': sh.number})
        raise Http404


class OrderView(Base):
    """phase 3: QR self-ordering at the table – the guest sees the menu and sends an order; it lands as an open bill on the table for the waiter"""
    permission_classes = [AllowAny]

    def _table(self, token):
        t = Table.objects.select_related('floor__store').filter(qr_token=token, is_active=True).first() if token else None
        if t is None:
            raise Http404
        from zeo.appkit import features as FT
        if 'table' in FT.hidden_regs(app):
            raise Http404
        return t

    @guard
    def get(self, request, token):
        t = self._table(token)
        return Response({'table': t.code, **public_menu(t.floor.store)})

    @guard
    def post(self, request, token):
        import uuid
        t = self._table(token)
        data = request.data if isinstance(request.data, dict) else {}
        lines = [{'product': int(x['product']), 'qty': min(20, max(1, int(x.get('qty') or 1))), 'note': str(x.get('note') or '')[:100]}
                 for x in data.get('lines') or [] if str(x.get('product') or '').isdigit()][:40]
        if not lines:
            raise AppError('Choose what you would like.')
        reg = t.floor.store.registers.filter(is_active=True, blocked=False).order_by('-is_backup_hub', 'code').first()
        cash = Cashier.objects.filter(is_active=True, role__in=('supervisor', 'manager')).first() or Cashier.objects.filter(is_active=True).first()
        if reg is None or cash is None:
            raise AppError('Ordering is not available now – please ask the waiter.')
        return _run(lambda: self._order(t, lines, reg, cash))

    def _order(self, t, lines, reg, cash):
        import uuid
        bill = t.bills.filter(status='parked').first()
        from ZeoMasters.models import Product
        from .more import item_available
        for x in lines:   # v1.98.0 sold out / not on the menu now
            ok, why = item_available(t.floor.store, Product.objects.filter(pk=x['product']).first())
            if not ok:
                raise AppError(why)
        if bill:
            st = S.settings()
            for x in lines:
                ln = S._line(bill, x, bill.store, cash, st)
                ln.save()
            S._totals(bill, list(bill.lines.all()))
            bill.save()
        else:
            bill = S.save_sale({'uuid': f'qr-{uuid.uuid4()}', 'status': 'parked', 'service': 'dine_in', 'table': t.pk, 'source': 'qr', 'lines': lines}, reg, cash)
        t.status = 'ordered'
        t.save(update_fields=['status'])
        F.send_to_kitchen(bill)
        return Response({'ok': True, 'bill': bill.number, 'total': _f(bill.total)})



def _public_base():
    """the web address guests open (the receipt's QR code): ZEO_APP_URL of the settings"""
    from django.conf import settings as dj
    return (getattr(dj, 'ZEO_APP_URL', '') or '').rstrip('/')


def _need(key):
    """v1.98.0 a call of a feature that is switched off (POS › Setup › Features) is refused"""
    if _features().get(key) is False:
        raise AppError('This feature is switched off – POS › Setup › Features.')


def _features():
    from zeo.appkit import features as FT
    try:
        return FT.state(app)
    except Exception:   # noqa: BLE001
        return {}


def public_menu(store):
    """v1.98.0 the menu for guests (QR at the table, the online ordering page, the kiosk): what is on now, not sold out, with calories,
    allergens, descriptions and pictures"""
    from .models import MenuInfo, OrderType
    from .more import sold_out_ids
    from .more import closed_sets
    cat = S.catalogue(store)
    menu = F.menu_filter(store)   # the categories routed to a kitchen station (None: everything)
    cl, pcl = closed_sets(store)
    closed, pclosed, out = set(cl), set(pcl), set(sold_out_ids(store))
    info = {m.product_id: m for m in MenuInfo.objects.all()}
    items = []
    for x in cat['items']:
        pc = set(x.get('pos_cats') or [])
        if menu is not None and x['category'] not in menu[0] and not (pc & menu[1]):
            continue
        if x['category'] in closed or (pc & pclosed) or x['id'] in out:
            continue
        m = info.get(x['id'])
        items.append({**{k: x.get(k) for k in ('id', 'name', 'name_ar', 'price', 'category', 'img', 'pos_cats')},
                      **({'kcal': m.calories, 'allergens': m.allergens, 'desc': m.description, 'desc_ar': m.description_ar, 'spicy': m.spicy, 'veg': m.vegetarian}
                         if m else {})})
    cats = {x['category'] for x in items}
    pcs = {c for x in items for c in x.get('pos_cats') or []}
    types = [{'id': o.pk, 'name': o.name, 'name_ar': o.name_ar, 'service': o.service, 'slots': o.slots, 'slot_minutes': o.slot_minutes}
             for o in OrderType.objects.filter(is_active=True, service__in=('takeaway', 'delivery')).filter(Q(stores=store) | Q(stores__isnull=True)).distinct()]
    return {'store': cat['store'], 'items': items, 'categories': [c for c in cat['categories'] if c['id'] in cats],
            'pos_categories': [c for c in cat.get('pos_categories') or [] if c['id'] in pcs], 'order_types': types,
            'currency': S.settings().currency, 'delivery_fee': _f(store.delivery_fee), 'min_order': _f(store.min_order),
            'open_from': store.open_from.strftime('%H:%M') if store.open_from else '', 'open_to': store.open_to.strftime('%H:%M') if store.open_to else ''}


class PublicView(Base):
    """v1.98.0 pages for guests, without signing in: the store's online ordering page (pickup / delivery), the pickup screen with the
    order numbers, and the tax invoice asked for from the receipt's QR code"""
    permission_classes = [AllowAny]

    def _store(self, token):
        st = Store.objects.filter(order_token=token, is_active=True).first() if token and len(token) >= 16 else None
        if st is None:
            raise Http404
        return st

    @guard
    def get(self, request, kind, token):
        from . import api6
        r6 = api6.public_get(request, kind, token)   # v1.99.0 the separate customer screen, Scan & Go, the shelf label feed
        if r6 is not None:
            return r6
        if kind in ('shop', 'board') and _features().get('online') is False:
            raise Http404
        if kind == 'invoice' and _features().get('invoice_qr') is False:
            raise Http404
        if kind == 'shop':
            st = self._store(token)
            if not st.online_orders:
                raise AppError('Online ordering is closed.')
            return Response(public_menu(st))
        if kind == 'board':
            return Response(F.board(self._store(token)))
        if kind == 'invoice':
            from .more import sale_of_token
            s = _run(lambda: sale_of_token(token))
            r = s.invoice_requests.first()
            return Response({'number': s.number, 'date': s.business_date.isoformat(), 'total': _f(s.total), 'store': str(s.store), 'currency': S.settings().currency,
                             'requested': {'company': r.company, 'status': r.status, 'doc': r.doc_ref, 'note': r.error} if r else None})
        raise Http404

    @guard
    def post(self, request, kind, token):
        from . import api6
        r6 = api6.public_post(request, kind, token)
        if r6 is not None:
            return r6
        data = request.data if isinstance(request.data, dict) else {}
        if (kind == 'shop' and _features().get('online') is False) or (kind == 'invoice' and _features().get('invoice_qr') is False):
            raise Http404
        if kind == 'shop':
            st = self._store(token)
            if not st.online_orders:
                raise AppError('Online ordering is closed.')
            return _run(lambda: self._shop(st, data))
        if kind == 'invoice':
            from .more import request_invoice, sale_of_token
            s = _run(lambda: sale_of_token(token))
            if s.invoice_requests.filter(status='done').exists():
                raise AppError('The tax invoice of this receipt was made already.')
            r = _run(lambda: request_invoice(s, data))
            return Response({'status': r.status, 'doc': r.doc_ref, 'note': r.error})
        raise Http404

    def _shop(self, st, data):
        import uuid
        from ZeoMasters.models import Product
        from .models import OrderType
        from .more import item_available
        lines = [{'product': int(x['product']), 'qty': min(20, max(1, int(x.get('qty') or 1))), 'note': str(x.get('note') or '')[:100]}
                 for x in data.get('lines') or [] if str(x.get('product') or '').isdigit()][:40]
        if not lines:
            raise AppError('Choose what you would like.')
        for x in lines:
            ok, why = item_available(st, Product.objects.filter(pk=x['product']).first())
            if not ok:
                raise AppError(why)
        name, phone = (data.get('name') or '').strip(), (data.get('phone') or '').strip()
        if not name or len(''.join(c for c in phone if c.isdigit())) < 7:
            raise AppError('Enter your name and mobile number.', 'phone')
        ot = OrderType.objects.filter(pk=data.get('order_type'), is_active=True).first()
        if ot is None or ot.service not in ('takeaway', 'delivery'):
            raise AppError('Choose pickup or delivery.', 'order_type')
        if ot.service == 'delivery' and not (data.get('address') or '').strip():
            raise AppError('Enter the delivery address.', 'address')
        when = None
        if data.get('time'):
            when = timezone.datetime.fromisoformat(str(data['time']).replace('Z', '+00:00'))
            when = timezone.make_aware(when) if timezone.is_naive(when) else when
            if when < timezone.now() - timedelta(minutes=5) or when > timezone.now() + timedelta(days=2):
                raise AppError('Choose a time today or tomorrow.', 'time')
        if st.min_order:
            est = sum((S.store_price(Product.objects.get(pk=x['product']), st, x['qty'], book=ot.price_book) * x['qty'] for x in lines), Decimal(0))
            if est < st.min_order:
                raise AppError(f'The minimum order is {st.min_order:,.2f}.')
        reg = st.registers.filter(is_active=True, blocked=False).order_by('-is_backup_hub', 'code').first()
        cash = Cashier.objects.filter(is_active=True, role__in=('supervisor', 'manager')).first() or Cashier.objects.filter(is_active=True).first()
        if reg is None or cash is None:
            raise AppError('Ordering is not available now – please call the store.')
        cust, _new = S.quick_customer(name, phone)
        bill = S.save_sale({'uuid': f'web-{uuid.uuid4()}', 'status': 'parked', 'service': ot.service, 'order_type': ot.pk, 'source': 'web', 'lines': lines,
                            'customer': cust.pk, 'customer_name': name, 'customer_phone': phone, 'deliver_to': (data.get('address') or '')[:250],
                            'note': (data.get('note') or '')[:250], 'scheduled_at': when.isoformat() if when else None}, reg, cash)
        if ot.service == 'delivery' and st.delivery_fee:
            bill.note = (f'Delivery charge {st.delivery_fee:,.2f}. ' + bill.note)[:250]
            bill.save(update_fields=['note'])
        F.send_to_kitchen(bill)
        return Response({'ok': True, 'bill': bill.number, 'call_no': bill.call_no, 'total': _f(bill.total), 'time': when.isoformat() if when else ''})
