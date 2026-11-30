"""Ask ZEO 1.81.1 (#220, stage 2) – the AI agent for Sales, and the outputs of any document.

Sales: a quotation with lines (prices, discounts and VAT by the Sales screen itself), "confirm this quote" (the credit check and the
sales manager's approval of the screen still apply – a credit hold stops the order), "make the delivery", "invoice it" – each a
draft or an action that waits on the card for Confirm and then runs the order's own action. A quotation from an uploaded customer PO:
the customer and the items are matched by DocCapture; what is unsure is asked.

Outputs: "download the invoice as PDF" gives the document's own printed PDF (Download and print permission); "send it to the
customer" drafts an e-mail with the PDF attached and shows it in full – to, subject, text, attachment – and sends it only on Confirm,
from the company's e-mail settings (Settings › E-mail configuration) and with the Send permission. A sent e-mail cannot be undone:
the card says so before Confirm.
"""
import re
from decimal import ROUND_HALF_UP, Decimal

from Translations.i18n import tr

SALES = '/zeo-sales/api/r/'
USERS = ('sal_manager', 'sal_user')
BILL = ('sal_manager', 'sal_billing')
VIEW = ('sal_manager', 'sal_user', 'sal_billing', 'sal_viewer')

# kinds of documents the outputs work on: (app module, register, label, roles that may open it)
DOCS = {'order': ('ZeoSales', 'order', 'Quotation / sales order'), 'invoice': ('ZeoLedger', 'doc', 'Invoice / bill'),
        'payment': ('ZeoLedger', 'payment', 'Receipt / payment')}
API_BASE = {'ZeoSales': '/zeo-sales/api/r/', 'ZeoLedger': '/zeo-ledger/api/r/', 'ZeoPurchase': '/zeo-purchase/api/r/'}

SALES_SPECS = [
    {'name': 'find_items', 'description': 'Search the items (products and services) by name, code or barcode. Returns the id, sale price and the stock on hand. '
     'status "unsure" or "none" = ask the user which item.',
     'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}},
    {'name': 'find_orders', 'description': 'Search the sales quotations and orders by number, the customer\'s PO or the customer\'s name. Returns the id, numbers, '
     'customer, status and total.', 'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}},
    {'name': 'current_record', 'description': 'The record open on the user\'s screen (a sales order, an invoice, a receipt …) – what "this", "it", "this order" '
     'mean.', 'input_schema': {'type': 'object', 'properties': {}}},
    {'name': 'draft_quotation', 'description': 'Prepare a sales quotation: customer id (find_partners role customer), lines with item id (find_items) and qty; '
     'price only when the user gives one (else the Sales price of the item and the price rules apply); discount_percent for every line when the user gives '
     'one discount; reference = the customer\'s PO or enquiry number.',
     'input_schema': {'type': 'object', 'properties': {'customer_id': {'type': 'integer'}, 'reference': {'type': 'string'}, 'valid_until': {'type': 'string'},
                                                       'discount_percent': {'type': 'number'}, 'upload_id': {'type': ['integer', 'null']},
                                                       'lines': {'type': 'array', 'items': {'type': 'object', 'properties': {
                                                           'item_id': {'type': 'integer'}, 'qty': {'type': 'number'}, 'price': {'type': ['number', 'null']},
                                                           'discount_percent': {'type': ['number', 'null']}, 'description': {'type': 'string'}},
                                                           'required': ['item_id', 'qty']}}},
                      'required': ['customer_id', 'lines']}},
    {'name': 'order_action', 'description': 'Move a sales quotation / order forward: confirm (the quotation becomes the order – credit check and approvals of '
     'the screen apply), deliver (everything left to deliver), invoice (the invoice in Accounting). The user confirms it on the card first.',
     'input_schema': {'type': 'object', 'properties': {'order_id': {'type': 'integer'}, 'action': {'type': 'string', 'enum': ['confirm', 'deliver', 'invoice']}},
                      'required': ['order_id', 'action']}},
    {'name': 'download_pdf', 'description': 'The printed PDF of a document: kind order (quotation / sales order), invoice (an invoice or bill of Accounting – '
     'for a sales order give the order id and kind invoice to get its invoice), payment (receipt / payment voucher).',
     'input_schema': {'type': 'object', 'properties': {'kind': {'type': 'string', 'enum': ['order', 'invoice', 'payment']}, 'id': {'type': 'integer'},
                                                       'from_order': {'type': 'boolean', 'description': 'true: id is a sales order and its latest invoice is meant'}},
                      'required': ['kind', 'id']}},
    {'name': 'draft_email', 'description': 'Prepare an e-mail of a document with its PDF attached – to the customer or supplier of the document unless the user '
     'gives an address. It is shown to the user in full and sent only when they confirm.',
     'input_schema': {'type': 'object', 'properties': {'kind': {'type': 'string', 'enum': ['order', 'invoice', 'payment']}, 'id': {'type': 'integer'},
                                                       'from_order': {'type': 'boolean'}, 'to': {'type': 'string'}, 'subject': {'type': 'string'},
                                                       'text': {'type': 'string'}},
                      'required': ['kind', 'id']}},
    {'name': 'read_uploaded_order', 'description': 'Read a customer\'s purchase order or enquiry the user uploaded: the customer found, the PO number and the '
     'lines with the items matched. Then make the quotation with draft_quotation (ask about what is unsure).',
     'input_schema': {'type': 'object', 'properties': {'upload_id': {'type': 'integer'}}, 'required': ['upload_id']}},
]
SALES_DRAFTS = {'draft_quotation', 'order_action', 'draft_email'}


def _q2(x):
    return Decimal(str(x)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


class SalesTools:
    """Mixed into agent.AgentTools (self.request, self.r, self.lang, self.seen, self._make, self._need, self._id, ToolError)."""

    def _sales_on(self):
        from ZeoApps.services import is_active
        if not is_active('sales'):
            raise self.ToolError(tr('Sales is not switched on in this company.', lang=self.lang))

    def _sal_role(self, roles, what):
        from ZeoSales.app import app
        if not app.any(self.request, *roles):
            raise self.ToolError(tr('You may not {0} on the Sales screens, so the agent may not do it for you either.', tr(what, lang=self.lang), lang=self.lang))

    # ---- look-ups
    def t_find_items(self, query):
        from django.db.models import Q
        from ZeoMasters.models import Product
        from DocCapture.matcher import sim
        q = str(query or '').strip()
        qs = Product.objects.filter(is_active=True, is_sold=True)
        ws = [w for w in re.findall(r'[\w؀-ۿ]+', q) if len(w) > 1] or [q]
        cond = Q(code__iexact=q) | Q(number__iexact=q) | Q(barcode__iexact=q) | Q(name__icontains=q)
        for w in ws[:4]:
            cond |= Q(name__icontains=w) | Q(arabic_name__icontains=w)
        rows = sorted(((1.0 if q.lower() in ((p.code or '').lower(), (p.number or '').lower(), (p.barcode or '').lower()) or p.name.lower() == q.lower()
                        else sim(q, p.name), p) for p in qs.filter(cond)[:200]), key=lambda x: -x[0])[:6]
        try:
            from ZeoInventory import services as IS
            stock = lambda p: float(IS.on_hand(p)) if p.track_stock else None  # noqa: E731
        except Exception:   # noqa: BLE001
            stock = lambda p: None  # noqa: E731
        out = []
        for s, p in rows:
            self.seen.setdefault('item', set()).add(p.pk)
            out.append({'id': p.pk, 'code': p.code, 'name': p.name, 'sale_price': float(p.sale_price or 0), 'on_hand': stock(p), 'score': round(s, 2)})
        status = 'none'
        if out:
            exact = [p for s, p in rows if q.lower() in ((p.code or '').lower(), (p.number or '').lower(), (p.barcode or '').lower(), p.name.lower())]
            close = [x for x in out if x['score'] >= out[0]['score'] - 0.05]
            status = 'found' if len(exact) == 1 or (out[0]['score'] >= 0.9 and len(close) == 1) else 'unsure'
            if len(exact) == 1 and out[0]['id'] != exact[0].pk:   # the exact one first
                out.sort(key=lambda x: x['id'] != exact[0].pk)
        return {'status': status, 'items': out, 'hint': '' if status == 'found' else tr('Ask the user which item is meant.', lang=self.lang)}

    def t_find_orders(self, query):
        from django.db.models import Q
        from ZeoSales.models import Order
        self._sales_on()
        q = str(query or '').strip()
        qs = Order.objects.filter(Q(number__iexact=q) | Q(quote_number__iexact=q) | Q(reference__iexact=q) | Q(partner__name__icontains=q)).select_related('partner')
        rows = list(qs.order_by('-date', '-id')[:8])
        for o in rows:
            self.seen.setdefault('order', set()).add(o.pk)
        return {'orders': [{'id': o.pk, 'number': o.number, 'quote_number': o.quote_number, 'customer': o.partner.name, 'date': str(o.date),
                            'status': o.get_status_display(), 'total': float(o.total)} for o in rows]}

    def t_current_record(self):
        ctx = getattr(self.request, '_zeo_agent_ctx', {}) or {}
        rec, screen = ctx.get('record') or '', ctx.get('screen') or ''
        m = re.match(r'(\w+)\s+(\d+)$', rec)
        if not m:
            return {'record': None, 'screen': screen, 'hint': tr('No record is open – ask the user which one.', lang=self.lang)}
        kind, pk = m.group(1), int(m.group(2))
        if 'zeo-sales' in screen and kind == 'order':
            from ZeoSales.models import Order
            o = Order.objects.filter(pk=pk).select_related('partner').first()
            if o:
                self.seen.setdefault('order', set()).add(o.pk)
                return {'record': {'kind': 'order', 'id': o.pk, 'number': o.number or o.quote_number, 'customer': o.partner.name, 'status': o.get_status_display(),
                                   'total': float(o.total)}}
        if 'zeo-ledger' in screen and kind in ('doc', 'payment'):
            from ZeoLedger.models import Document, Payment
            o = (Document if kind == 'doc' else Payment).objects.filter(pk=pk).select_related('partner').first()
            if o:
                self.seen.setdefault('invoice' if kind == 'doc' else 'payment', set()).add(o.pk)
                return {'record': {'kind': 'invoice' if kind == 'doc' else 'payment', 'id': o.pk, 'number': o.number, 'partner': o.partner.name if o.partner_id else '',
                                   'total': float(getattr(o, 'total', None) or getattr(o, 'amount', 0))}}
        return {'record': None, 'screen': screen, 'hint': tr('The open record is not a sales or accounting document – ask the user which one.', lang=self.lang)}

    def t_read_uploaded_order(self, upload_id):
        self._need('uploads')
        uid = self._id('upload', upload_id, 'uploaded file')
        from .models import Upload
        from DocCapture import reader
        from DocCapture.matcher import match_item, match_partner
        u = Upload.objects.get(pk=uid, user=self.request.user)
        with u.file.open('rb') as fh:
            data = fh.read()
        text, ex, used, why = reader.read(self.request, 'sales_order', u.name, data=data)
        p = match_partner(ex.get('partner') or {}, 'customer')
        for x in [p] + list(p.get('options') or []):
            if x.get('id'):
                self.seen['partner'].add(x['id'])
        lines = []
        for ln in (ex.get('lines') or [])[:60]:
            mi = match_item(ln, p.get('id'), 'sales_order')
            for x in [mi] + list(mi.get('options') or []):
                if x.get('id'):
                    self.seen.setdefault('item', set()).add(x['id'])
            lines.append({'text': ln.get('description') or ln.get('code'), 'qty': ln.get('qty'), 'price_on_po': ln.get('price'),
                          'item': {'status': mi.get('status'), 'id': mi.get('id'), 'name': mi.get('label'), 'options': [{'id': o.get('id'), 'name': o.get('label')} for o in mi.get('options') or []]}})
        return {'customer': {'status': p.get('status'), 'id': p.get('id'), 'name': p.get('label') or (ex.get('partner') or {}).get('name'), 'options': p.get('options') or []},
                'po_number': ex.get('reference') or '', 'date': ex.get('date') or '', 'lines': lines, 'read_by': used, 'note': why,
                'hint': tr('Use the matched items; ask the user about every line or customer that is not "matched".', lang=self.lang)}

    # ---- drafts and actions
    def t_draft_quotation(self, customer_id, lines, reference='', valid_until=None, discount_percent=None, upload_id=None):
        from ZeoMasters.models import Partner, Product
        self._sales_on()
        self._need('create_drafts')
        if upload_id:
            self._need('uploads')
        self._sal_role(USERS, 'make a quotation')
        cust = Partner.objects.get(pk=self._id('partner', customer_id, 'customer'))
        if not isinstance(lines, list) or not lines:
            raise self.ToolError(tr('A quotation needs at least one line.', lang=self.lang))
        from zeo.tz import today
        head = {'partner': cust.pk, 'date': str(today()), 'reference': (reference or '')[:60]}
        if valid_until:
            head['valid_until'] = str(self._date(valid_until))
        steps = [{'method': 'post', 'path': SALES + 'order/', 'label': tr('Quotation for {0}', cust.name, lang=self.lang), 'data': head,
                  'show': (reference or ''), 'undo': {'method': 'delete', 'path': SALES + 'order/{id0}/'}}]
        est = Decimal(0)
        for ln in lines:
            p = Product.objects.get(pk=self._id('item', ln.get('item_id'), 'item'))
            qty = Decimal(str(ln.get('qty') or 0))
            if qty <= 0:
                raise self.ToolError(tr('Each line needs a quantity above zero ({0}).', p.name, lang=self.lang))
            disc = ln.get('discount_percent') if ln.get('discount_percent') is not None else discount_percent
            data = {'order': '{id0}', 'product': p.pk, 'qty': str(qty)}
            if ln.get('description'):
                data['description'] = str(ln['description'])[:255]
            price = ln.get('price')
            if price is not None:
                data['price'] = str(price)
            if disc:
                data['discount'] = str(disc)
            shown_price = Decimal(str(price)) if price is not None else Decimal(p.sale_price or 0)
            est += qty * shown_price * (1 - Decimal(str(disc or 0)) / 100)
            steps.append({'method': 'post', 'path': SALES + 'line/', 'label': p.name, 'data': data,
                          'show': f'{qty.normalize():f} × {shown_price:,.2f}' + (f' − {Decimal(str(disc)).normalize():f} %' if disc else '')
                          + ('' if price is not None else ' ' + tr('(the Sales price)', lang=self.lang))})
        title = tr('Quotation for {0} – {1} lines, about {2} AED before VAT', cust.name, len(lines), f'{_q2(est):,.2f}', lang=self.lang)
        summary = tr('Prices, discounts and VAT are worked out by the Sales screen when the quotation is made; it gets its number then.', lang=self.lang)
        return self._make('quotation', title, summary, steps, amount=_q2(est), money_action=False)

    def t_order_action(self, order_id, action):
        from ZeoSales.models import Order
        self._sales_on()
        self._need('confirm')
        o = Order.objects.select_related('partner').get(pk=self._id('order', order_id, 'sales order'))
        label = {'confirm': 'confirm a quotation', 'deliver': 'deliver an order', 'invoice': 'invoice an order'}[action]
        self._sal_role(USERS if action == 'confirm' else BILL, label)
        ok = {'confirm': ('quote', 'sent'), 'deliver': ('confirmed', 'part_delivered'), 'invoice': ('confirmed', 'part_delivered', 'delivered')}[action]
        if o.status not in ok:
            raise self.ToolError(tr('{0} is {1} – it cannot be {2} now.', o.number or o.quote_number, o.get_status_display().lower(),
                                    tr({'confirm': 'confirmed', 'deliver': 'delivered', 'invoice': 'invoiced'}[action], lang=self.lang), lang=self.lang))
        if action == 'invoice':
            from ZeoApps.services import is_active
            if not is_active('accounting'):
                raise self.ToolError(tr('Accounting is not switched on – the invoice is made there.', lang=self.lang))
        num = o.number or o.quote_number or str(o.pk)
        what = {'confirm': tr('Confirm {0} as a sales order', num, lang=self.lang), 'deliver': tr('Deliver {0} (everything left)', num, lang=self.lang),
                'invoice': tr('Invoice {0}', num, lang=self.lang)}[action]
        steps = [{'method': 'post', 'path': SALES + f'order/{o.pk}/do/{action}/', 'label': what, 'data': {},
                  'show': {'confirm': tr('the credit check and approvals of the Sales screen apply', lang=self.lang),
                           'deliver': tr('a delivery in Inventory from the order\'s warehouse', lang=self.lang),
                           'invoice': tr('the invoice in Accounting, numbered and posted', lang=self.lang)}[action]}]
        title = f'{what} – {o.partner.name} ({o.total:,.2f} AED)'
        note_ = tr('This cannot be undone from Ask ZEO – it is corrected on the order\'s screen (cancel, return, credit note).', lang=self.lang)
        return self._make('order_' + action, title, note_, steps, amount=None, money_action=False, posts=False, undoable=False, undo_note=note_)

    def _doc_for(self, kind, id_, from_order=False):
        """(module, register, object) of a document the user may open"""
        if kind == 'invoice' and from_order:
            from ZeoSales.models import Order
            o = Order.objects.get(pk=self._id('order', id_, 'sales order'))
            inv = o.invoices.exclude(doc_id=None).order_by('-id').first()
            if inv is None:
                raise self.ToolError(tr('{0} has no invoice yet.', o.number or o.quote_number, lang=self.lang))
            id_, from_order = inv.doc_id, False
            self.seen.setdefault('invoice', set()).add(id_)
        mod, reg, label = DOCS[kind]
        key = {'order': 'order', 'invoice': 'invoice', 'payment': 'payment'}[kind]
        pk = int(id_) if kind == 'invoice' and int(id_) in self.seen.get('invoice', set()) else self._id(key, id_, label.lower())
        import importlib
        app = importlib.import_module(f'{mod}.app').app
        r = app.regs[reg]
        if not r.can_open(self.request):
            raise self.ToolError(tr('You may not open {0}, so the agent may not either.', tr(r.plural, lang=self.lang).lower(), lang=self.lang))
        obj = r.scope(self.request).filter(pk=pk).first()
        if obj is None:
            raise self.ToolError(tr('That document is not one you may open.', lang=self.lang))
        return mod, reg, obj

    def t_download_pdf(self, kind, id, from_order=False):
        self._need('download')
        mod, reg, obj = self._doc_for(kind, id, from_order)
        num = getattr(obj, 'number', '') or getattr(obj, 'quote_number', '') or str(obj.pk)
        card = {'type': 'download', 'title': tr('{0} {1} – PDF', tr(DOCS[kind][2], lang=self.lang), num, lang=self.lang),
                'url': f'{API_BASE[mod]}{reg}/{obj.pk}/pdf/', 'name': f'{num}.pdf'}
        self.outputs.append(card)
        from .agent import note
        note(self.request, 'tool', tool='download_pdf', text=card['title'], conversation=self.conv, data={'url': card['url']})
        return {'download': card['name'], 'status': tr('The PDF is ready on the card – the user downloads it there.', lang=self.lang)}

    def t_draft_email(self, kind, id, from_order=False, to='', subject='', text=''):
        self._need('send')
        from EmpManagement.models import EmailConfiguration
        cfg = EmailConfiguration.objects.filter(is_active=True).exclude(email_host_user='').exclude(email_host_user=None).first()
        if cfg is None:
            raise self.ToolError(tr('The company has no e-mail set up – an administrator sets it in Settings › E-mail configuration. Nothing was prepared.', lang=self.lang))
        why = mail_blocked(self.lang)
        if why:
            raise self.ToolError(why + ' ' + tr('Nothing was prepared.', lang=self.lang))
        mod, reg, obj = self._doc_for(kind, id, from_order)
        partner = getattr(obj, 'partner', None)
        addr = (to or '').strip() or (getattr(partner, 'email', '') or '')
        if not re.fullmatch(r'[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+', addr):
            raise self.ToolError(tr('{0} has no e-mail address – ask the user where to send it.', getattr(partner, 'name', ''), lang=self.lang))
        num = getattr(obj, 'number', '') or getattr(obj, 'quote_number', '') or str(obj.pk)
        doc_label = tr(DOCS[kind][2], lang=self.lang)
        if kind == 'order':
            doc_label = tr('Quotation', lang=self.lang) if obj.status in ('quote', 'sent') else tr('Sales order', lang=self.lang)
        elif kind == 'invoice':
            doc_label = tr({'invoice': 'Tax invoice', 'credit': 'Tax credit note', 'bill': 'Supplier bill', 'debit': 'Debit note'}.get(obj.kind, 'Invoice'), lang=self.lang)
        from ZeoCRM.pdf import _company, _profile
        comp = getattr(_profile(), 'legal_name', '') or getattr(_company(), 'name', '') or ''
        subject = (subject or f'{doc_label} {num} – {comp}').strip()[:200]
        text = (text or tr('Dear {0},\n\nPlease find attached {1} {2}.\n\nKind regards,\n{3}\n{4}', getattr(partner, 'name', ''), doc_label.lower(), num,
                           self.request.user.get_full_name() or self.request.user.username, comp, lang=self.lang)).strip()[:5000]
        mail = {'to': addr, 'from': cfg.email_host_user, 'subject': subject, 'text': text, 'attach': {'module': mod, 'reg': reg, 'kind': reg, 'id': obj.pk, 'name': f'{num}.pdf'}}
        title = tr('E-mail {0} {1} to {2}', doc_label, num, addr, lang=self.lang)
        summary = tr('From {0}. Nothing is sent until you confirm. A sent e-mail cannot be undone.', cfg.email_host_user, lang=self.lang)
        return self._make('email', title, summary, [], amount=None, money_action=False, posts=False, undoable=False, mail=mail,
                          undo_note=tr('A sent e-mail cannot be undone.', lang=self.lang))


def mail_blocked(lang=None):
    """Why the company may not send e-mail now, or ''. The mail guard holds back the e-mail of a test copy and of a company that
    switched e-mail off but reports it as sent – the agent says so instead of telling the user it was sent."""
    from zeo import mailguard
    if mailguard.is_neutralized():
        return tr('This company is a test copy: its e-mails are held back, so nothing is sent.', lang=lang)
    if mailguard.is_mail_off():
        return tr('E-mail is switched off for this company (Settings › E-mail configuration › Send e-mails from this company).', lang=lang)
    return ''


def mail_rows(mail, lang=None):
    """the e-mail shown in full on the card"""
    return [{'record': tr('To', lang=lang), 'field': '', 'before': '', 'after': mail['to']}, {'record': tr('From', lang=lang), 'field': '', 'before': '', 'after': mail['from']},
            {'record': tr('Subject', lang=lang), 'field': '', 'before': '', 'after': mail['subject']}, {'record': tr('Text', lang=lang), 'field': '', 'before': '', 'after': mail['text']},
            {'record': tr('Attachment', lang=lang), 'field': '', 'before': '', 'after': mail['attach']['name']}]


def send_mail(request, ch):
    """Confirm of an e-mail draft: the PDF made now (as the user), sent from the company's e-mail settings."""
    from django.core.mail import EmailMessage, get_connection
    from EmpManagement.models import EmailConfiguration
    from . import agent as AG
    from . import changes
    r = AG.rights(request)
    if not r.get('send'):
        raise changes.Refused(tr('You do not have the agent permission “{0}”. A company administrator gives it in Settings › Ask ZEO › Agent.', tr('Send')), 403)
    m = ch.plan['mail']
    why = mail_blocked()
    if why:
        raise changes.Refused(why)
    cfg = EmailConfiguration.objects.filter(is_active=True).exclude(email_host_user='').exclude(email_host_user=None).first()
    if cfg is None:
        raise changes.Refused(tr('The company has no e-mail set up – an administrator sets it in Settings › E-mail configuration.'))
    import importlib
    from zeo.appkit.docrows import build_pdf   # v1.90.0: the same printed document as the record's Print (v1.86.0)
    a = m['attach']
    app = importlib.import_module(f"{a['module']}.app").app
    reg = app.regs[a['reg']]
    obj = reg.scope(request).filter(pk=a['id']).first()
    if obj is None:
        raise changes.Refused(tr('That document is not one you may open.'), 403)
    pdf = build_pdf(reg, obj, request)
    conn = get_connection(host=cfg.email_host, port=cfg.email_port, username=cfg.email_host_user, password=cfg.email_host_password, use_tls=cfg.email_use_tls,
                          fail_silently=False)
    msg = EmailMessage(subject=m['subject'], body=m['text'], from_email=cfg.email_host_user, to=[m['to']], connection=conn)
    msg.attach(a['name'], pdf, 'application/pdf')
    try:
        n = msg.send(fail_silently=False)
    except Exception as e:   # noqa: BLE001
        raise changes.Refused(tr('The e-mail could not be sent: {0}', (str(e).strip().splitlines() or [type(e).__name__])[0][:160]))
    if not n:
        raise changes.Refused(tr('E-mail is switched off for this company – nothing was sent.'))
    AG.note(request, 'sent', text=f"{m['subject']} → {m['to']}", change=ch, data={'to': m['to'], 'attachment': a['name'], 'bytes': len(pdf)})
    return {'sent_to': m['to'], 'attachment': a['name']}
