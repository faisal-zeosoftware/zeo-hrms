"""ZEO POS 1.99.0 – the till's calls of phase 6 (customer display, warranties, repairs, tickets, Scan & Go, drive-through, joined tables,
tips after payment, alerts) and the guest pages (the separate customer screen, Scan & Go on the customer's phone, the shelf label feed)"""
from django.db import transaction
from django.http import Http404, HttpResponse
from rest_framework.response import Response

from zeo.appkit.engine import AppError

from . import phase6 as P6
from . import services as S
from .models import PosAlert, Register, Sale, Store, Table


def _f(x):
    return float(x or 0)


def _run(fn):
    from .api import _run as run
    return run(fn)


def _feat(key):
    from .api import _need
    _need(key)


def register_extra(r):
    """the register's phase 6 settings for the till"""
    out = {'display_mode': r.display_mode, 'display_lang': r.display_lang, 'pole_route': r.pole_route if P6.feature('display') else '',
           'pole_protocol': r.pole_protocol, 'pole_baud': r.pole_baud, 'pole_port': r.pole_port, 'pole_cols': r.pole_cols,
           'cash_machine': P6.cash_machine(r)}
    if r.customer_display and r.display_mode == 'device' and P6.feature('display'):
        out['display_token'] = P6.display_link(r)
    return out


def receipt_extra(sale, out, gift=False):
    """the receipt's phase 6 parts: warranty end dates, tickets, the next-visit coupon, cash rounding, the car"""
    by_line = {ln.pk: ln for ln in sale.lines.all()}
    for x, ln in zip(out['lines'], by_line.values()):
        if ln.warranty_until:
            x['warranty_until'] = ln.warranty_until.strftime('%d/%m/%Y')
    out['rounding'] = None if gift else _f(sale.rounding)
    out['car'] = sale.car
    out['tickets'] = P6.tickets_of(sale)
    out['coupons'] = [] if gift else P6.coupons_of(sale)
    return out


def get(view, request, call):
    q = request.query_params
    from .api import ALL, CASH, MGR, _reg
    if call == 'warranty':
        view._who(request)
        _feat('warranty')
        return Response(_run(lambda: P6.warranty_lookup(q.get('serial'))))
    if call == 'repairs':
        view._who(request)
        _feat('repairs')
        r = _reg(request)
        return Response({'repairs': P6.repairs_open(r.store, (q.get('q') or '').strip())})
    if call == 'gobasket':
        view._who(request)
        _feat('scan_go')
        r = _reg(request)
        return Response(_run(lambda: P6.go_load(q.get('code'), r.store)))
    if call == 'drive':
        view._who(request, ALL)
        _feat('drive')
        r = _reg(request, required=False)
        st = r.store if r else (Store.objects.filter(pk=q.get('store')).first() if str(q.get('store') or '').isdigit() else None)
        if st is None:   # v1.106.9 (bulk test gap 44): the lane opened with a refused call before a store could be picked
            act = list(Store.objects.filter(is_active=True).order_by('code', 'pk')[:50]) if hasattr(Store, 'is_active') else list(Store.objects.order_by('code', 'pk')[:50])
            if len(act) != 1:
                return Response({'cars': [], 'store': '', 'choose': True, 'stores': [{'id': x.pk, 'name': x.name} for x in act]})
            st = act[0]
        return Response({'cars': P6.drive_queue(st), 'store': st.name})
    if call == 'alerts':
        view._who(request, MGR)
        return Response({'alerts': [{'id': a.pk, 'at': a.at.isoformat(timespec='minutes'), 'kind': a.get_kind_display(), 'text': a.text, 'seen': a.seen}
                                    for a in PosAlert.objects.all()[:50]]})
    if call == 'display_link':
        view._who(request, MGR)
        _feat('display')
        r = _reg(request)
        from django.db import connection
        from .api import _public_base
        return Response({'link': f'{_public_base()}/pos-display/{connection.schema_name}/{P6.display_link(r)}'})
    if call == 'display_config':   # the window on the till PC's second monitor
        view._who(request)
        r = _reg(request)
        return Response(P6.display_config(r))
    if call == 'events':
        view._who(request)
        _feat('tickets')
        r = _reg(request)
        return Response({'events': P6.catalogue_extra(r.store, S.settings())['events']})
    return None


def post(view, request, call):
    data = request.data if isinstance(request.data, dict) else {}
    from .api import MGR, SUP, _cashier, _reg
    if call == 'display':   # the till's bill for the separate customer screen
        view._who(request)
        r = _reg(request)
        return Response({'v': P6.display_push(r, data.get('state') or {})})
    if call == 'warranty_claim':
        view._who(request)
        _feat('warranty')
        return Response(_run(lambda: P6.warranty_claim(data.get('serial'), data.get('fault'), data.get('action') or '')))
    if call == 'repair':
        view._who(request)
        _feat('repairs')
        r = _reg(request)
        with transaction.atomic():
            return Response(_run(lambda: P6.repair_save(data, r.store, _cashier(request, data))))
    if call == 'ticket_check':
        view._who(request)
        _feat('tickets')
        with transaction.atomic():
            return Response(_run(lambda: P6.ticket_check(data.get('code'), str(_cashier(request, data)))))
    if call == 'drive_step':
        view._who(request)
        _feat('drive')
        s = Sale.objects.filter(pk=data.get('sale')).first()
        if s is None:
            raise Http404
        return Response(_run(lambda: P6.drive_step(s, data.get('stage') or None)))
    if call == 'link_tables':
        view._who(request)
        t = Table.objects.filter(pk=data.get('table')).first()
        if t is None:
            raise Http404
        with transaction.atomic():
            return Response(_run(lambda: P6.unlink_tables(t) if data.get('release') else P6.link_tables(t, data.get('others') or [])))
    if call == 'tip':
        view._who(request)
        s = Sale.objects.filter(pk=data.get('sale')).select_related('shift').first()
        if s is None:
            raise Http404
        with transaction.atomic():
            return Response(_run(lambda: P6.tip_after(s, data.get('amount'), _cashier(request, data))))
    if call == 'alert_seen':
        view._who(request, MGR)
        PosAlert.objects.filter(pk=data.get('id')).update(seen=True, seen_by=str(request.user)[:60])
        return Response({'ok': True})
    return None


def public_get(request, kind, token):
    q = request.query_params
    if kind == 'display':
        return Response(P6.display_state(token, q.get('v') or 0))
    if kind == 'go':
        from .api import _features
        if _features().get('scan_go') is False:
            raise Http404
        st = Store.objects.filter(order_token=token, is_active=True).first() if token and len(token) >= 16 else None
        if st is None or not st.scan_go:
            raise Http404
        if q.get('code'):
            return Response(_run(lambda: P6.go_item(st, q.get('code'))))
        from .services import company_info
        return Response({'store': st.name, 'store_ar': st.name_ar, 'company': company_info().get('name'), 'currency': S.settings().currency})
    if kind == 'esl':
        from .api import _features
        if _features().get('esl') is False:
            raise Http404
        feed = P6.esl_feed(token, q.get('since'))
        if q.get('as') == 'csv':   # (DRF keeps ?format= for itself)
            import csv
            import io
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(['barcode', 'sku', 'name', 'name_ar', 'price', 'was', 'currency', 'changed_at'])
            for x in feed['items']:
                w.writerow([x['barcode'], x['sku'], x['name'], x['name_ar'], f"{x['price']:.2f}", f"{x['was']:.2f}" if x['was'] else '', feed['currency'], x['changed_at']])
            return HttpResponse(buf.getvalue(), content_type='text/csv; charset=utf-8')
        return Response(feed)
    return None


def public_post(request, kind, token):
    data = request.data if isinstance(request.data, dict) else {}
    if kind == 'go':
        from .api import _features
        if _features().get('scan_go') is False:
            raise Http404
        st = Store.objects.filter(order_token=token, is_active=True).first() if token and len(token) >= 16 else None
        if st is None or not st.scan_go:
            raise Http404
        return Response(_run(lambda: P6.go_basket(st, data)))
    return None
