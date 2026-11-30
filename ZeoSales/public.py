"""v1.83.3.3 the customer's online acceptance of a quotation: /zeo-sales/api/accept/<token>/?schema=<company> – the quotation and two buttons,
no sign-in (the link is the key)."""
from html import escape

from django.http import HttpResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from . import services as S
from .models import Order

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{font-family:system-ui,Segoe UI,Arial,sans-serif;background:#f4f5f9;color:#1d2433;margin:0;padding:24px 16px}}.c{{max-width:760px;margin:auto;background:#fff;border:1px solid #dfe2ea;border-radius:10px;padding:24px}}
table{{width:100%;border-collapse:collapse;margin:14px 0}}td,th{{border-bottom:1px solid #eceef4;padding:7px;text-align:left;font-size:14px}}th{{background:#f0f2f8}}.n{{text-align:right}}
.msg{{padding:12px;border-radius:8px;background:#eef6ee;border:1px solid #cfe5cf;margin:12px 0}}.err{{background:#fbeeee;border-color:#efcaca}}input{{padding:9px;border:1px solid #cdd2dd;border-radius:6px;width:100%;box-sizing:border-box}}
button{{padding:10px 18px;border-radius:6px;border:0;margin:10px 8px 0 0;font-size:15px;cursor:pointer}}.a{{background:#3b4bd8;color:#fff}}.d{{background:#e9ebf1}}</style></head>
<body><div class="c">{body}</div></body></html>"""


def _page(o, note='', error=''):
    rows = ''.join(f'<tr><td>{escape(ln.description)}</td><td class="n">{S.num(ln.qty)}</td><td class="n">{ln.price:,.2f}</td><td class="n">{ln.net:,.2f}</td></tr>'
                   for ln in o.lines.filter(optional=False))
    cur = o.currency or S.settings().currency
    body = (f'<h2>Quotation {escape(o.quote_number or o.number)}</h2><p>{escape(str(o.partner))} · {o.date:%d/%m/%Y}'
            + (f' · valid until {o.valid_until:%d/%m/%Y}' if o.valid_until else '') + '</p>'
            f'<table><tr><th>Description</th><th class="n">Qty</th><th class="n">Price</th><th class="n">Net ({cur})</th></tr>{rows}'
            f'<tr><td>VAT</td><td></td><td></td><td class="n">{o.vat:,.2f}</td></tr><tr><th>Total</th><th></th><th></th><th class="n">{o.total:,.2f}</th></tr></table>'
            + (f'<div class="msg">{escape(note)}</div>' if note else '') + (f'<div class="msg err">{escape(error)}</div>' if error else ''))
    if o.status in ('quote', 'sent') and not note:
        body += ('<form method="post"><label>Your name<br><input name="name" required maxlength="120"></label>'
                 '<button class="a" name="do" value="accept">Accept the quotation</button><button class="d" name="do" value="decline">Decline</button></form>')
    return HttpResponse(PAGE.format(title=f'Quotation {escape(o.quote_number or o.number)}', body=body))


@method_decorator(csrf_exempt, name='dispatch')
class AcceptView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    zeo_access = False
    zeo_scope = False

    def get(self, request, token):
        o = Order.objects.filter(accept_token=token).first() if token else None
        if o is None:
            return HttpResponse('This link is not valid.', status=404)
        if o.accepted_by:
            return _page(o, note=f'{"Accepted" if o.status != "lost" else "Declined"} by {o.accepted_by} on {o.accepted_at:%d/%m/%Y}. Thank you.')
        return _page(o)

    def post(self, request, token):
        o = Order.objects.filter(accept_token=token).first() if token else None
        if o is None:
            return HttpResponse('This link is not valid.', status=404)
        data = request.data if hasattr(request, 'data') else request.POST
        acc = (data.get('do') or 'accept') != 'decline'
        try:
            S.accept_online(o, data.get('name') or '', acc)
        except S.SalesError as e:
            return _page(o, error=e.message)
        o.refresh_from_db()
        return _page(o, note=('Thank you – the quotation is accepted.' if acc else 'The quotation is declined. Thank you for letting us know.'))
