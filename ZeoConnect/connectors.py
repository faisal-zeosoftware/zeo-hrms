"""v1.102.0 – the connectors of ZEO Connect. Each one turns a neutral ZEO document (specs.py) into the other system's document and
reads its status back.

    push(doc, link, rule) → (external id, external number)   – never makes a second document for the same ZEO document
    status(link)          → (status, detail)                  – status: confirmed, part_received, received, delivered, billed, invoiced,
                                                                 part_paid, paid, done, won, lost, cancelled ('' = nothing new)
    test()                → text                              – "Connected – <company>"

Odoo       JSON-2 API (Odoo 19+, POST /json/2/<model>/<method> with an API key) or XML-RPC (Odoo 14 – 18)
Zoho       Books API v3 / Inventory API v1 with OAuth (client id, client secret, refresh token)
Business Central  API v2.0 with OAuth client credentials (Microsoft Entra app)
Sage 300   Sage 300 Web API (basic sign-in) – partners, items, purchase and sales orders
REST       any software: POST of the ZEO document (JSON, signed with HMAC-SHA256), GET of its status – or the status sent back to ZEO

No key, password or token is written to a log or an error text."""
import base64
import hashlib
import hmac
import json
import time
import xmlrpc.client

import requests
from django.db import connection
from django.utils import timezone

from Chatter.messaging import get_secret, put_secret

TIMEOUT = 60
ORDER = ['', 'open', 'confirmed', 'ordered', 'part_received', 'received', 'part_delivered', 'delivered', 'billed', 'invoiced', 'part_paid', 'paid', 'done', 'won', 'lost', 'cancelled']


class ConnectorError(Exception):
    def __init__(self, message, retry=True):
        super().__init__(message)
        self.message, self.retry = message, retry


def best(*sts):
    """the furthest status of several (paid beats billed beats received …)"""
    sts = [s for s in sts if s]
    return max(sts, key=lambda s: ORDER.index(s) if s in ORDER else 0) if sts else ''


SALES = ('sales_order', 'service_order', 'sales_quotation')
PURCH = ('purchase_order', 'purchase_request')
INVOICES = ('sales_invoice', 'credit_note', 'purchase_bill', 'purchase_debit', 'sales_summary')


class Base:
    label = ''
    supports = ()

    def __init__(self, conn):
        self.c = conn
        self.url = (conn.url or '').rstrip('/')
        self.opt = conn.options or {}

    # -- mappings (the ids of ZEO records in the other system)
    def mapped(self, kind, ref):
        from .models import Mapping
        m = Mapping.objects.filter(connection=self.c, kind=kind, zeo_ref=str(ref)).first()
        return m.external_ref if m else None

    def remember(self, kind, ref, ext, label='', ext_label=''):
        from .models import Mapping
        Mapping.objects.update_or_create(connection=self.c, kind=kind, zeo_ref=str(ref),
                                         defaults={'external_ref': str(ext), 'zeo_label': str(label)[:200], 'external_label': str(ext_label)[:200], 'auto': True})
        return ext

    def secret(self):
        return get_secret(self.c.secret)

    def can(self, t):
        return t in self.supports

    def must(self, t):
        if not self.can(t):
            raise ConnectorError(f'{self.label} does not take this document ({t.replace("_", " ")}) – send it to a REST connection instead.', retry=False)

    def ref(self, doc):
        return f"ZEO {doc['number']}"

    # REST helpers
    def http(self, method, url, auth_headers, **kw):
        from zeo.outbound import url_problem, why   # v1.106.12 fix (QA 15): a connection's address is checked before each call
        p = url_problem(url, f'The address of {self.label}')
        if p:
            raise ConnectorError(p, retry=False)
        kw.pop('allow_redirects', None)   # never followed (passed below)
        try:
            r = requests.request(method, url, headers={'Accept': 'application/json', **auth_headers}, timeout=TIMEOUT, allow_redirects=False, **kw)
        except requests.RequestException as ex:
            raise ConnectorError(f'{self.label} cannot be reached: {why(ex, TIMEOUT)}. ZEO tries again.')   # was "…: ConnectionError" 
        if r.status_code == 429:
            raise ConnectorError(f'{self.label}: too many requests – tried again later.')
        if r.status_code in (401, 403):
            raise ConnectorError(f'{self.label} refused the sign-in ({r.status_code}) – check the key / password of the connection.', retry=False)
        if r.status_code >= 400:
            raise ConnectorError(f'{self.label} {r.status_code}: {_msg(r)}', retry=r.status_code >= 500)
        try:
            return r.json() if r.content else {}
        except ValueError:
            return {'_text': r.text[:500]}


def _msg(r):
    # v1.106.13 (QA 7/16) the other system's errors list and HTML pages in a line (was a Python dict or a whole HTML page)
    from zeo.outbound import answer_text
    return answer_text(r, 300)


# ====================================================================== Odoo
class Odoo(Base):
    label = 'Odoo'
    supports = ('partner', 'item', 'purchase_request', 'purchase_order', 'sales_quotation', 'sales_order', 'service_order', 'sales_summary', 'sales_invoice',
                'credit_note', 'purchase_bill', 'purchase_debit', 'journal', 'production_order', 'work_order', 'project', 'ticket', 'employee', 'opportunity')

    def __init__(self, conn):
        super().__init__(conn)
        self.key = self.secret()
        self.db = conn.database
        self.mode = self.opt.get('api') or 'json2'
        self._uid, self._fields = None, {}
        if not self.url or not self.key:
            raise ConnectorError('Odoo: fill in the address and the API key of the connection.', retry=False)

    def call(self, model, method, ids=None, **kw):
        cid = self.c.company_ref
        if self.mode == 'json2':
            body = dict(kw)
            if ids is not None:
                body['ids'] = ids
            if cid and str(cid).isdigit():
                body.setdefault('context', {})['allowed_company_ids'] = [int(cid)]
            h = {'Authorization': f'bearer {self.key}', 'Content-Type': 'application/json'}
            if self.db:
                h['X-Odoo-Database'] = self.db
            return self.http('POST', f'{self.url}/json/2/{model}/{method}', h, data=json.dumps(body, default=str))
        from zeo.outbound import check_url, why   # v1.106.13 (QA 7/16)
        bad = check_url(self.url)
        if bad:
            raise ConnectorError(f'Odoo: {bad}', retry=False)
        try:
            if self._uid is None:
                self._uid = xmlrpc.client.ServerProxy(f'{self.url}/xmlrpc/2/common', allow_none=True).authenticate(self.db, self.c.username, self.key, {})
                if not self._uid:
                    raise ConnectorError('Odoo refused the login / API key.', retry=False)
            args = [ids] if ids is not None else []
            if method == 'create' and 'vals_list' in kw:
                args = [kw.pop('vals_list')] + args
            if cid and str(cid).isdigit():
                kw.setdefault('context', {})['allowed_company_ids'] = [int(cid)]
            return xmlrpc.client.ServerProxy(f'{self.url}/xmlrpc/2/object', allow_none=True).execute_kw(self.db, self._uid, self.key, model, method, args, kw)
        except xmlrpc.client.Fault as ex:
            raise ConnectorError(f'Odoo: {ex.faultString[:400]}', retry=False)
        except (OSError, xmlrpc.client.ProtocolError) as ex:
            raise ConnectorError(f'Odoo cannot be reached: {why(ex)}. ZEO tries again.')

    def fields(self, model):
        if model not in self._fields:
            try:
                self._fields[model] = set(self.call(model, 'fields_get', attributes=['type']).keys())
            except ConnectorError:
                self._fields[model] = set()
        return self._fields[model]

    def pick(self, model, *names):
        f = self.fields(model)
        for n in names:
            if n in f:
                return n
        return names[0]

    def one(self, model, domain, fields=('id',)):
        r = self.call(model, 'search_read', domain=domain, fields=list(fields), limit=1)
        return r[0] if r else None

    def create(self, model, vals):
        r = self.call(model, 'create', vals_list=[vals])
        return r[0] if isinstance(r, list) else r

    def test(self):
        c = self.call('res.company', 'search_read', domain=[], fields=['name', 'currency_id'], limit=5)
        return 'Connected – ' + ', '.join(x['name'] for x in c or []) if c else 'Connected'

    # -- masters
    def partner(self, p, role):
        if not p:
            name = self.opt.get('walkin_partner') or 'Walk-in customer'
            p = {'ref': 'walkin', 'name': name, 'number': ''}
        ext = self.mapped('partner', p['ref'])
        if ext:
            return int(ext)
        found = None
        if p.get('number'):
            found = self.one('res.partner', [('ref', '=', p['number'])])
        if not found and p.get('tax_id'):
            found = self.one('res.partner', [('vat', '=', p['tax_id'])])
        if not found:
            found = self.one('res.partner', [('name', '=', p['name'])])
        if found:
            return int(self.remember('partner', p['ref'], found['id'], p['name']))
        vals = {'name': p['name'], 'ref': p.get('number') or False, 'email': p.get('email') or False, 'phone': p.get('phone') or False,
                'street': p.get('address') or False, 'city': p.get('city') or False, 'is_company': bool(p.get('is_company', True))}
        if p.get('tax_id'):
            vals['vat'] = p['tax_id']
        rank = 'supplier_rank' if role == 'supplier' else 'customer_rank'
        if rank in self.fields('res.partner'):
            vals[rank] = 1
        return int(self.remember('partner', p['ref'], self.create('res.partner', vals), p['name']))

    def product(self, it, desc=''):
        if not it:
            ext = self.mapped('item', 'misc')
            if ext:
                return int(ext)
            name = self.opt.get('misc_item') or 'Other charges'
            f = self.one('product.product', [('name', '=', name)])
            return int(self.remember('item', 'misc', f['id'] if f else self.create('product.product', {'name': name, 'type': 'service'}), name))
        ext = self.mapped('item', it['ref'])
        if ext:
            return int(ext)
        f = None
        for code in (it.get('number'), it.get('code')):
            if code and not f:
                f = self.one('product.product', [('default_code', '=', code)])
        if not f and it.get('barcode'):
            f = self.one('product.product', [('barcode', '=', it['barcode'])])
        if f:
            return int(self.remember('item', it['ref'], f['id'], it['name']))
        vals = {'name': it['name'], 'default_code': it.get('number') or it.get('code') or False, 'type': 'service' if it.get('service') else 'consu',
                'list_price': it.get('sale_price') or 0, 'standard_price': it.get('cost_price') or 0}
        if it.get('barcode'):
            vals['barcode'] = it['barcode']
        return int(self.remember('item', it['ref'], self.create('product.product', vals), it['name']))

    def tax(self, code, rate, use):
        if not code and not rate:
            return []
        key = f'{code or rate}:{use}'
        ext = self.mapped('tax', key)
        if ext:
            return [int(ext)] if ext != '-' else []
        f = self.one('account.tax', [('amount', '=', float(rate or 0)), ('type_tax_use', '=', use), ('amount_type', '=', 'percent')], ('id', 'name'))
        if not f:
            if not rate:
                return []
            raise ConnectorError(f'Odoo has no {use} tax of {rate} % – add it in Odoo or map tax {code} in Integrations › Mapping.', retry=False)
        self.remember('tax', key, f['id'], code, f.get('name', ''))
        return [f['id']]

    def lines_for(self, doc, model, qty_f, price_f, tax_f, use):
        out = []
        for ln in doc.get('lines') or []:
            v = {'product_id': self.product(ln.get('item')), 'name': ln.get('description') or (ln.get('item') or {}).get('name') or '/',
                 qty_f: ln.get('qty') or 0, price_f: ln.get('price') or 0}
            if ln.get('discount') and 'discount' in self.fields(model):
                v['discount'] = ln['discount']
            tx = self.tax(ln.get('tax_code'), ln.get('tax_rate'), use) if tax_f else []
            if tax_f and tx:
                v[tax_f] = [[6, 0, tx]]
            out.append([0, 0, v])
        return out

    # -- documents
    def push(self, doc, link, rule):
        t = doc['type']
        self.must(t)
        ref, p = self.ref(doc), doc.get('partner')
        if t == 'partner':
            return str(self.partner(p, 'partner')), p['name']
        if t == 'item':
            it = doc['fields']['item']
            return str(self.product(it)), it['name']
        if t in PURCH:
            have = self.one('purchase.order', [('origin', '=', ref)], ('id', 'name'))
            if have:
                return str(have['id']), have['name']
            if not p:
                p = {'ref': 'request-vendor', 'name': self.opt.get('request_vendor') or 'To be chosen', 'number': ''}
            ln = 'purchase.order.line'
            vals = {'partner_id': self.partner(p, 'supplier'), 'origin': ref, 'partner_ref': (doc['fields'].get('supplier_ref') or doc['number'])[:60],
                    'order_line': self.lines_for(doc, ln, 'product_qty', 'price_unit', self.pick(ln, 'tax_ids', 'taxes_id'), 'purchase')}
            if doc.get('date'):
                vals['date_order'] = doc['date'][:10] + ' 08:00:00'
            pid = self.create('purchase.order', vals)
            if rule and rule.confirm and t == 'purchase_order':
                self.call('purchase.order', 'button_confirm', ids=[pid])
            r = self.call('purchase.order', 'read', ids=[pid], fields=['name'])
            return str(pid), (r[0]['name'] if r else '')
        if t in SALES:
            have = self.one('sale.order', [('origin', '=', ref)], ('id', 'name'))
            if have:
                return str(have['id']), have['name']
            ln = 'sale.order.line'
            vals = {'partner_id': self.partner(p, 'customer'), 'origin': ref, 'client_order_ref': doc['number'],
                    'order_line': self.lines_for(doc, ln, 'product_uom_qty', 'price_unit', self.pick(ln, 'tax_ids', 'tax_id'), 'sale')}
            sid = self.create('sale.order', vals)
            if rule and rule.confirm and t != 'sales_quotation':
                self.call('sale.order', 'action_confirm', ids=[sid])
            r = self.call('sale.order', 'read', ids=[sid], fields=['name'])
            return str(sid), (r[0]['name'] if r else '')
        if t in INVOICES:
            mt = {'sales_invoice': 'out_invoice', 'sales_summary': 'out_invoice', 'credit_note': 'out_refund', 'purchase_bill': 'in_invoice', 'purchase_debit': 'in_refund'}[t]
            have = self.one('account.move', [('invoice_origin', '=', ref), ('move_type', '=', mt)], ('id', 'name'))
            if have:
                return str(have['id']), have['name']
            use = 'purchase' if mt.startswith('in_') else 'sale'
            vals = {'move_type': mt, 'partner_id': self.partner(p, 'supplier' if use == 'purchase' else 'customer'), 'invoice_origin': ref, 'ref': doc['number'],
                    'invoice_line_ids': self.lines_for(doc, 'account.move.line', 'quantity', 'price_unit', 'tax_ids', use)}
            if doc.get('date'):
                vals['invoice_date'] = doc['date'][:10]
            if doc['fields'].get('due_date'):
                vals['invoice_date_due'] = str(doc['fields']['due_date'])[:10]
            mid = self.create('account.move', vals)
            if rule and rule.confirm:
                self.call('account.move', 'action_post', ids=[mid])
            r = self.call('account.move', 'read', ids=[mid], fields=['name'])
            return str(mid), (r[0]['name'] if r else '')
        if t == 'journal':
            have = self.one('account.move', [('ref', '=', ref), ('move_type', '=', 'entry')], ('id', 'name'))
            if have:
                return str(have['id']), have['name']
            jcode = doc['fields'].get('journal') or ''
            jid = self.mapped('journal', jcode) or (self.one('account.journal', [('code', '=', self.opt.get('journal') or jcode or 'MISC')]) or {}).get('id')
            if not jid:
                raise ConnectorError('Odoo: no journal for ZEO entries – set the journal code of the connection or map the journal.', retry=False)
            lines = []
            for x in doc['fields'].get('lines') or []:
                acc = self.mapped('account', x['account']) or (self.one('account.account', [('code', '=', x['account'])]) or {}).get('id')
                if not acc:
                    raise ConnectorError(f"Odoo has no account {x['account']} – map it in Integrations › Mapping.", retry=False)
                v = {'account_id': int(acc), 'name': x.get('description') or doc['number'], 'debit': x['debit'], 'credit': x['credit']}
                if x.get('partner'):
                    v['partner_id'] = self.partner(x['partner'], 'partner')
                lines.append([0, 0, v])
            mid = self.create('account.move', {'move_type': 'entry', 'ref': ref, 'date': (doc.get('date') or '')[:10] or str(timezone.localdate()),
                                               'journal_id': int(jid), 'line_ids': lines})
            if rule and rule.confirm:
                self.call('account.move', 'action_post', ids=[mid])
            return str(mid), ref
        f = doc['fields']
        simple = {
            'production_order': ('mrp.production', [('origin', '=', ref)], lambda: {'product_id': self.product(f['product']), 'product_qty': f.get('qty') or 1, 'origin': ref}, 'action_confirm'),
            'work_order': ('maintenance.request', [('name', '=', f"{doc['number']} {f.get('title') or ''}".strip())],
                           lambda: {'name': f"{doc['number']} {f.get('title') or ''}".strip(), 'description': f.get('description') or ''}, None),
            'project': ('project.project', [('name', '=', f"{doc['number']} {f.get('title') or ''}".strip())],
                        lambda: {'name': f"{doc['number']} {f.get('title') or ''}".strip(), **({'partner_id': self.partner(p, 'customer')} if p else {})}, None),
            'ticket': ('project.task', [('name', '=', f"{doc['number']} {f.get('subject') or ''}".strip())],
                       lambda: {'name': f"{doc['number']} {f.get('subject') or ''}".strip(), 'description': f.get('description') or '',
                                **({'project_id': int(self.opt['ticket_project'])} if str(self.opt.get('ticket_project') or '').isdigit() else {})}, None),
            'employee': ('hr.employee', [('barcode', '=', doc['number'])] if doc['number'] else [('name', '=', f"{f.get('first_name')} {f.get('last_name') or ''}".strip())],
                         lambda: {'name': f"{f.get('first_name') or ''} {f.get('last_name') or ''}".strip(), 'work_email': f.get('email') or False,
                                  'mobile_phone': f.get('mobile') or False, 'barcode': doc['number'] or False}, None),
            'opportunity': ('crm.lead', [('name', '=', f"{doc['number']} {f.get('title') or ''}".strip())],
                            lambda: {'name': f"{doc['number']} {f.get('title') or ''}".strip(), 'type': 'opportunity', 'expected_revenue': doc.get('total') or 0,
                                     **({'partner_id': self.partner(p, 'customer')} if p else {})}, None),
        }
        model, dom, vals, confirm = simple[t]
        have = self.one(model, dom, ('id',))
        if have:
            return str(have['id']), doc['number']
        rid = self.create(model, vals())
        if confirm and rule and rule.confirm:
            self.call(model, confirm, ids=[rid])
        return str(rid), doc['number']

    def _paid(self, move_ids):
        if not move_ids:
            return ''
        ms = self.call('account.move', 'read', ids=list(move_ids), fields=['payment_state', 'state'])
        ms = [m for m in ms or [] if m.get('state') != 'cancel']
        if ms and all(m.get('payment_state') in ('paid', 'in_payment', 'reversed') for m in ms):
            return 'paid'
        if any(m.get('payment_state') == 'partial' for m in ms):
            return 'part_paid'
        return ''

    def status(self, link):
        t, i = link.ext_detail.get('type') or '', int(link.external_id)
        if t in PURCH:
            fs = [x for x in ('state', 'receipt_status', 'invoice_status', 'invoice_ids', 'name') if x in self.fields('purchase.order') or x in ('state', 'name')]
            r = (self.call('purchase.order', 'read', ids=[i], fields=fs) or [{}])[0]
            if r.get('state') == 'cancel':
                return 'cancelled', r
            s = 'confirmed' if r.get('state') in ('purchase', 'done') else ''
            s = best(s, {'full': 'received', 'partial': 'part_received'}.get(r.get('receipt_status'), ''))
            if r.get('invoice_status') == 'invoiced':
                s = best(s, 'billed', self._paid(r.get('invoice_ids')))
            return s, {k: r.get(k) for k in ('name', 'state', 'receipt_status', 'invoice_status')}
        if t in SALES:
            fs = [x for x in ('state', 'delivery_status', 'invoice_status', 'invoice_ids', 'name') if x in self.fields('sale.order') or x in ('state', 'name')]
            r = (self.call('sale.order', 'read', ids=[i], fields=fs) or [{}])[0]
            if r.get('state') == 'cancel':
                return 'cancelled', r
            s = 'confirmed' if r.get('state') in ('sale', 'done') else ''
            s = best(s, {'full': 'delivered', 'partial': 'part_delivered'}.get(r.get('delivery_status'), ''))
            if r.get('invoice_status') == 'invoiced':
                s = best(s, 'invoiced', self._paid(r.get('invoice_ids')))
            return s, {k: r.get(k) for k in ('name', 'state', 'delivery_status', 'invoice_status')}
        if t in INVOICES:
            r = (self.call('account.move', 'read', ids=[i], fields=['state', 'payment_state', 'name']) or [{}])[0]
            if r.get('state') == 'cancel':
                return 'cancelled', r
            return best('confirmed' if r.get('state') == 'posted' else '', self._paid([i])), r
        if t == 'production_order':
            r = (self.call('mrp.production', 'read', ids=[i], fields=['state', 'name']) or [{}])[0]
            return {'done': 'done', 'cancel': 'cancelled', 'confirmed': 'confirmed', 'progress': 'confirmed'}.get(r.get('state'), ''), r
        if t == 'work_order':
            r = (self.call('maintenance.request', 'read', ids=[i], fields=['stage_id']) or [{}])[0]
            st = r.get('stage_id')
            if st:
                stg = (self.call('maintenance.stage', 'read', ids=[st[0] if isinstance(st, list) else st], fields=['done', 'name']) or [{}])[0]
                return ('done' if stg.get('done') else ''), {'stage': stg.get('name')}
            return '', r
        if t == 'opportunity':
            r = (self.call('crm.lead', 'read', ids=[i], fields=['probability', 'active', 'stage_id']) or [{}])[0]
            return ('won' if (r.get('probability') or 0) >= 100 else ('lost' if r.get('active') is False else '')), {'probability': r.get('probability')}
        return '', {}


# ====================================================================== Zoho Books / Inventory
class Zoho(Base):
    label = 'Zoho Books'
    base = '/books/v3'
    supports = ('partner', 'item', 'purchase_request', 'purchase_order', 'sales_quotation', 'sales_order', 'service_order', 'sales_summary', 'sales_invoice',
                'credit_note', 'purchase_bill', 'purchase_debit', 'journal')
    PATHS = {'purchase_order': ('purchaseorders', 'purchaseorder', 'vendor'), 'purchase_request': ('purchaseorders', 'purchaseorder', 'vendor'),
             'sales_order': ('salesorders', 'salesorder', 'customer'), 'service_order': ('salesorders', 'salesorder', 'customer'),
             'sales_quotation': ('estimates', 'estimate', 'customer'), 'sales_invoice': ('invoices', 'invoice', 'customer'),
             'sales_summary': ('invoices', 'invoice', 'customer'), 'credit_note': ('creditnotes', 'creditnote', 'customer'),
             'purchase_bill': ('bills', 'bill', 'vendor'), 'purchase_debit': ('vendorcredits', 'vendor_credit', 'vendor')}
    # v1.106.9 a Zoho sales order is confirmed with POST /salesorders/<id>/status/open (there is no status/confirmed: the call failed quietly
    # and the order stayed a draft in Zoho)
    CONFIRM = {'purchaseorders': 'open', 'salesorders': 'open', 'invoices': 'sent', 'estimates': 'sent', 'bills': 'open', 'creditnotes': 'open', 'vendorcredits': 'open'}
    LISTKEY = {'vendorcredits': 'vendor_credits'}   # v1.106.9 the list key Zoho answers with (the duplicate check read 'vendorcredits')

    def __init__(self, conn):
        super().__init__(conn)
        self.api = (self.url or 'https://www.zohoapis.com').rstrip('/')
        self.accounts = (self.opt.get('accounts_url') or 'https://accounts.zoho.com').rstrip('/')
        if not (conn.company_ref and conn.username and get_secret(conn.secret2)):
            raise ConnectorError(f'{self.label}: the organisation id, client id, client secret and refresh token are needed.', retry=False)

    def token(self, fresh=False):
        tok = get_secret(self.c.token)
        if tok and not fresh:
            t, _, exp = tok.partition('|')
            if exp and float(exp) > time.time() + 60:
                return t
        try:
            r = requests.post(f'{self.accounts}/oauth/v2/token', data={'refresh_token': get_secret(self.c.secret2), 'client_id': self.c.username,
                                                                     'client_secret': self.secret(), 'grant_type': 'refresh_token'}, timeout=30)
            d = r.json() if r.content else {}
        except (requests.RequestException, ValueError) as ex:
            raise ConnectorError(f'Zoho accounts cannot be reached: {type(ex).__name__}')
        if r.status_code >= 400 or 'access_token' not in d:
            raise ConnectorError(f"Zoho refused the refresh token: {d.get('error') or r.status_code}", retry=False)
        from .models import Connection
        enc = put_secret(f"{d['access_token']}|{time.time() + int(d.get('expires_in', 3600))}")
        Connection.objects.filter(pk=self.c.pk).update(token=enc)
        self.c.token = enc
        return d['access_token']

    def req(self, method, path, body=None, params=None, again=True):
        p = {'organization_id': self.c.company_ref, **(params or {})}
        try:
            r = requests.request(method, f'{self.api}{self.base}{path}', params=p, json=body, headers={'Authorization': f'Zoho-oauthtoken {self.token()}'}, timeout=TIMEOUT)
        except requests.RequestException as ex:
            raise ConnectorError(f'{self.label} cannot be reached: {type(ex).__name__}')
        if r.status_code == 401 and again:
            self.token(fresh=True)
            return self.req(method, path, body, params, again=False)
        if r.status_code == 429:
            raise ConnectorError(f'{self.label}: too many requests – tried again later.')
        d = r.json() if r.content else {}
        if r.status_code >= 400 or d.get('code', 0) not in (0, None):
            raise ConnectorError(f"{self.label} {r.status_code}: {str(d.get('message') or r.text)[:300]}", retry=r.status_code >= 500)
        return d

    def test(self):
        d = self.req('GET', f'/organizations/{self.c.company_ref}')
        o = d.get('organization') or {}
        return f"Connected – {o.get('name', self.c.company_ref)} ({o.get('currency_code', '')})"

    def contact(self, p, kind):
        if not p:
            p = {'ref': 'walkin', 'name': self.opt.get('walkin_partner') or 'Walk-in customer'}
        ext = self.mapped('partner', f"{p['ref']}:{kind}")
        if ext:
            return ext
        d = self.req('GET', '/contacts', params={'contact_name': p['name'], 'contact_type': kind})
        for x in d.get('contacts') or []:
            if x.get('contact_name') == p['name']:
                return self.remember('partner', f"{p['ref']}:{kind}", x['contact_id'], p['name'])
        body = {'contact_name': p['name'], 'contact_type': kind, 'company_name': p['name'] if p.get('is_company') else ''}
        if p.get('email') or p.get('phone'):
            body['contact_persons'] = [{'first_name': p['name'][:100], 'email': p.get('email') or '', 'phone': p.get('phone') or '', 'is_primary_contact': True}]
        if p.get('tax_id'):
            body['tax_reg_no'] = p['tax_id']
        d = self.req('POST', '/contacts', body)
        return self.remember('partner', f"{p['ref']}:{kind}", d['contact']['contact_id'], p['name'])

    def zitem(self, it, desc=''):
        if not it:
            return None
        ext = self.mapped('item', it['ref'])
        if ext:
            return ext
        sku = it.get('number') or it.get('code')
        if sku:
            for x in self.req('GET', '/items', params={'sku': sku}).get('items') or []:
                if x.get('sku') == sku:
                    return self.remember('item', it['ref'], x['item_id'], it['name'])
        body = {'name': it['name'], 'sku': sku or '', 'rate': it.get('sale_price') or 0, 'purchase_rate': it.get('cost_price') or 0,
                'product_type': 'service' if it.get('service') else 'goods'}
        d = self.req('POST', '/items', body)
        return self.remember('item', it['ref'], d['item']['item_id'], it['name'])

    def ztax(self, code, rate):
        if not rate:
            return None
        ext = self.mapped('tax', code or rate)
        if ext:
            return ext if ext != '-' else None
        for x in self.req('GET', '/settings/taxes').get('taxes') or []:
            if float(x.get('tax_percentage') or 0) == float(rate):
                return self.remember('tax', code or rate, x['tax_id'], code, x.get('tax_name', ''))
        raise ConnectorError(f'{self.label} has no tax of {rate} % – add it or map tax {code} in Integrations › Mapping.', retry=False)

    def zlines(self, doc):
        out = []
        for ln in doc.get('lines') or []:
            x = {'name': (ln.get('item') or {}).get('name') or ln.get('description') or '/', 'description': ln.get('description') or '', 'quantity': ln.get('qty') or 0,
                 'rate': ln.get('price') or 0}
            iid = self.zitem(ln.get('item'))
            if iid:
                x['item_id'] = iid
            if ln.get('discount'):
                x['discount'] = f"{ln['discount']}%"
            tid = self.ztax(ln.get('tax_code'), ln.get('tax_rate'))
            if tid:
                x['tax_id'] = tid
            out.append(x)
        return out

    def push(self, doc, link, rule):
        t = doc['type']
        self.must(t)
        if t == 'partner':
            kind = 'vendor' if 'supplier' in (doc['fields'].get('roles') or []) else 'customer'
            return self.contact(doc['partner'], kind), doc['partner']['name']
        if t == 'item':
            return self.zitem(doc['fields']['item']), doc['fields']['item']['name']
        if t == 'journal':
            have = self.req('GET', '/journals', params={'reference_number': self.ref(doc)}).get('journals') or []
            if have:
                return have[0]['journal_id'], have[0].get('entry_number', '')
            lines = []
            for x in doc['fields'].get('lines') or []:
                acc = self.mapped('account', x['account'])
                if not acc:
                    for a in self.req('GET', '/chartofaccounts').get('chartofaccounts') or []:
                        if a.get('account_code') == x['account']:
                            acc = self.remember('account', x['account'], a['account_id'], x.get('account_name', ''), a.get('account_name', ''))
                            break
                if not acc:
                    raise ConnectorError(f"{self.label} has no account {x['account']} – map it in Integrations › Mapping.", retry=False)
                lines.append({'account_id': acc, 'debit_or_credit': 'debit' if x['debit'] else 'credit', 'amount': x['debit'] or x['credit'], 'description': x.get('description') or ''})
            d = self.req('POST', '/journals', {'journal_date': (doc.get('date') or '')[:10], 'reference_number': self.ref(doc), 'notes': doc['fields'].get('narration') or '', 'line_items': lines})
            j = d.get('journal') or {}
            return j.get('journal_id'), j.get('entry_number', '')
        coll, one, who = self.PATHS[t]
        have = self.req('GET', f'/{coll}', params={'reference_number': self.ref(doc)}).get(self.LISTKEY.get(coll, coll)) or []
        if have:
            return have[0].get(f'{one}_id'), have[0].get(f'{one}_number') or have[0].get('bill_number') or ''
        p = doc.get('partner')
        if not p and t == 'purchase_request':
            p = {'ref': 'request-vendor', 'name': self.opt.get('request_vendor') or 'To be chosen'}
        body = {f'{who}_id': self.contact(p, who), 'reference_number': self.ref(doc), 'line_items': self.zlines(doc)}
        if doc.get('date'):
            body['date'] = doc['date'][:10]
        if t == 'purchase_bill':
            body['bill_number'] = doc['number']
        d = self.req('POST', f'/{coll}', body, params={'ignore_auto_number_generation': 'false'})
        rec = d.get(one) or {}
        rid = rec.get(f'{one}_id') or rec.get('vendor_credit_id')
        if rule and rule.confirm and t != 'purchase_request' and coll in self.CONFIRM:
            try:
                self.req('POST', f'/{coll}/{rid}/status/{self.CONFIRM[coll]}')
            except ConnectorError:
                pass   # some editions / states do not allow it: the document stays in draft there
        return rid, rec.get(f'{one}_number') or rec.get('bill_number') or ''

    def status(self, link):
        t = link.ext_detail.get('type') or ''
        if t not in self.PATHS:
            return '', {}
        coll, one, _who = self.PATHS[t]
        r = self.req('GET', f'/{coll}/{link.external_id}').get(one) or {}
        st = (r.get('status') or '').lower()
        if st in ('void', 'cancelled'):
            return 'cancelled', {'status': st}
        if coll == 'purchaseorders':
            s = 'confirmed' if st in ('open', 'issued') else ''
            s = best(s, {'received': 'received', 'partially_received': 'part_received'}.get((r.get('received_status') or '').lower(), ''))
            if st in ('billed', 'closed') or (r.get('billed_status') or '').lower() == 'billed':
                bills = r.get('bills') or []
                s = best(s, 'billed', 'paid' if bills and all((b.get('status') or '').lower() == 'paid' for b in bills) else '')
            elif st == 'partially_billed':
                s = best(s, 'part_received' if not s else s)
            return s, {'status': st, 'received_status': r.get('received_status'), 'billed_status': r.get('billed_status')}
        if coll == 'salesorders':
            s = 'confirmed' if st in ('confirmed', 'open') else ''
            s = best(s, {'shipped': 'delivered', 'fulfilled': 'delivered', 'delivered': 'delivered', 'partially_shipped': 'part_delivered'}.get((r.get('shipped_status') or '').lower(), ''))
            if (r.get('invoiced_status') or '').lower() == 'invoiced':
                s = best(s, 'invoiced', 'paid' if (r.get('paid_status') or '').lower() == 'paid' else '')
            return s, {'status': st, 'shipped_status': r.get('shipped_status'), 'invoiced_status': r.get('invoiced_status'), 'paid_status': r.get('paid_status')}
        return {'paid': 'paid', 'partially_paid': 'part_paid', 'sent': 'confirmed', 'open': 'confirmed', 'overdue': 'confirmed', 'accepted': 'confirmed',
                'invoiced': 'invoiced', 'closed': 'paid'}.get(st, ''), {'status': st}


class ZohoInventory(Zoho):
    label = 'Zoho Inventory'
    base = '/inventory/v1'
    supports = tuple(x for x in Zoho.supports if x not in ('journal', 'sales_quotation'))


# ====================================================================== Business Central
class BusinessCentral(Base):
    label = 'Business Central'
    supports = ('partner', 'item', 'purchase_request', 'purchase_order', 'sales_quotation', 'sales_order', 'service_order', 'sales_summary', 'sales_invoice',
                'credit_note', 'purchase_bill', 'journal', 'employee', 'project')
    PATHS = {'purchase_order': ('purchaseOrders', 'purchaseOrderLines', 'vendor', 'directUnitCost'), 'purchase_request': ('purchaseOrders', 'purchaseOrderLines', 'vendor', 'directUnitCost'),
             'sales_order': ('salesOrders', 'salesOrderLines', 'customer', 'unitPrice'), 'service_order': ('salesOrders', 'salesOrderLines', 'customer', 'unitPrice'),
             'sales_quotation': ('salesQuotes', 'salesQuoteLines', 'customer', 'unitPrice'), 'sales_invoice': ('salesInvoices', 'salesInvoiceLines', 'customer', 'unitPrice'),
             'sales_summary': ('salesInvoices', 'salesInvoiceLines', 'customer', 'unitPrice'), 'credit_note': ('salesCreditMemos', 'salesCreditMemoLines', 'customer', 'unitPrice'),
             'purchase_bill': ('purchaseInvoices', 'purchaseInvoiceLines', 'vendor', 'directUnitCost')}

    def __init__(self, conn):
        super().__init__(conn)
        if not (self.url and conn.company_ref and conn.username and conn.secret):
            raise ConnectorError('Business Central: the API address, company id, client id and client secret are needed.', retry=False)
        self.co = f"{self.url}/companies({conn.company_ref})"

    def token(self):
        tok = get_secret(self.c.token)
        if tok:
            t, _, exp = tok.partition('|')
            if exp and float(exp) > time.time() + 60:
                return t
        tenant = self.opt.get('tenant') or self.c.database or 'common'
        url = self.opt.get('token_url') or f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
        try:
            r = requests.post(url, data={'grant_type': 'client_credentials', 'client_id': self.c.username, 'client_secret': self.secret(),
                                         'scope': self.opt.get('scope') or 'https://api.businesscentral.dynamics.com/.default'}, timeout=30)
            d = r.json() if r.content else {}
        except (requests.RequestException, ValueError) as ex:
            raise ConnectorError(f'Microsoft sign-in cannot be reached: {type(ex).__name__}')
        if r.status_code >= 400 or 'access_token' not in d:
            raise ConnectorError(f"Microsoft refused the client id / secret: {d.get('error') or r.status_code}", retry=False)
        from .models import Connection
        enc = put_secret(f"{d['access_token']}|{time.time() + int(d.get('expires_in', 3600))}")
        Connection.objects.filter(pk=self.c.pk).update(token=enc)
        self.c.token = enc
        return d['access_token']

    def req(self, method, path, body=None, params=None):
        return self.http(method, f'{self.co}/{path}', {'Authorization': f'Bearer {self.token()}', 'Content-Type': 'application/json'},
                         params=params, data=json.dumps(body) if body is not None else None)

    def find(self, coll, flt):
        v = self.req('GET', coll, params={'$filter': flt, '$top': 1}).get('value') or []
        return v[0] if v else None

    def test(self):
        r = self.http('GET', f'{self.url}/companies', {'Authorization': f'Bearer {self.token()}'})
        names = [x.get('displayName') or x.get('name') for x in r.get('value') or [] if str(x.get('id')) == str(self.c.company_ref)]
        return f"Connected – {names[0] if names else self.c.company_ref}"

    @staticmethod
    def q(v):
        return str(v).replace("'", "''")

    def party(self, p, kind):
        coll = 'vendors' if kind == 'vendor' else 'customers'
        if not p:
            p = {'ref': 'walkin', 'name': self.opt.get('walkin_partner') or 'Walk-in customer', 'number': ''}
        ext = self.mapped('partner', f"{p['ref']}:{kind}")
        if ext:
            return ext
        f = (self.find(coll, f"number eq '{self.q(p['number'])}'") if p.get('number') else None) or self.find(coll, f"displayName eq '{self.q(p['name'])}'")
        if not f:
            body = {'displayName': p['name'][:100], 'email': p.get('email') or '', 'phoneNumber': p.get('phone') or '', 'addressLine1': (p.get('address') or '')[:100],
                    'city': (p.get('city') or '')[:30], 'taxRegistrationNumber': p.get('tax_id') or ''}
            f = self.req('POST', coll, body)
        return self.remember('partner', f"{p['ref']}:{kind}", f['number'], p['name'], f.get('displayName', ''))

    def bitem(self, it):
        if not it:
            ext = self.mapped('item', 'misc')
            if ext:
                return ext
            raise ConnectorError('Business Central: a line without an item – map "misc" to a Business Central item number in Integrations › Mapping.', retry=False)
        ext = self.mapped('item', it['ref'])
        if ext:
            return ext
        f = self.find('items', f"number eq '{self.q(it.get('number') or it.get('code'))}'") if (it.get('number') or it.get('code')) else None
        if not f:
            f = self.req('POST', 'items', {'number': (it.get('number') or it.get('code') or '')[:20], 'displayName': it['name'][:100],
                                           'type': 'Service' if it.get('service') else 'Inventory', 'unitPrice': it.get('sale_price') or 0, 'unitCost': it.get('cost_price') or 0})
        return self.remember('item', it['ref'], f['number'], it['name'], f.get('displayName', ''))

    def push(self, doc, link, rule):
        t = doc['type']
        self.must(t)
        p = doc.get('partner')
        if t == 'partner':
            kind = 'vendor' if 'supplier' in (doc['fields'].get('roles') or []) else 'customer'
            return self.party(p, kind), p['name']
        if t == 'item':
            return self.bitem(doc['fields']['item']), doc['fields']['item']['name']
        if t == 'employee':
            f = doc['fields']
            r = self.find('employees', f"number eq '{self.q(doc['number'])}'") or self.req('POST', 'employees', {
                'number': doc['number'][:20], 'givenName': (f.get('first_name') or '')[:30], 'surname': (f.get('last_name') or '')[:30], 'email': f.get('email') or ''})
            return r['id'], r.get('number', '')
        if t == 'project':
            r = self.find('projects', f"number eq '{self.q(doc['number'])}'") or self.req('POST', 'projects', {'number': doc['number'][:20], 'displayName': (doc['fields'].get('title') or '')[:100]})
            return r['id'], r.get('number', '')
        if t == 'journal':
            code = self.opt.get('journal') or 'GENERAL'
            j = self.find('journals', f"code eq '{self.q(code)}'")
            if not j:
                raise ConnectorError(f'Business Central has no journal {code} – set the journal code of the connection.', retry=False)
            if self.find(f"journals({j['id']})/journalLines", f"documentNumber eq '{self.q(doc['number'][:20])}'"):
                return j['id'], doc['number']
            for x in doc['fields'].get('lines') or []:
                acc = self.mapped('account', x['account']) or x['account']
                self.req('POST', f"journals({j['id']})/journalLines", {'accountType': 'G/L Account', 'accountNumber': acc, 'postingDate': (doc.get('date') or '')[:10],
                                                                         'documentNumber': doc['number'][:20], 'amount': round(x['debit'] - x['credit'], 2),
                                                                         'description': (x.get('description') or '')[:100]})
            return j['id'], doc['number']
        coll, lines_nav, who, price = self.PATHS[t]
        refk = 'vendorInvoiceNumber' if coll == 'purchaseInvoices' else ('externalDocumentNumber' if who == 'customer' else None)
        if refk:
            have = self.find(coll, f"{refk} eq '{self.q(doc['number'][:35])}'")
            if have:
                return have['id'], have.get('number', '')
        elif link is not None and link.external_id:   # v1.106.9 purchase orders have no reference field in API v2.0: sent again, the
            try:                                       # order made the first time is found by its id (before, a second order was made)
                have = self.req('GET', f'{coll}({link.external_id})')
                if have and have.get('id'):
                    return have['id'], have.get('number', '')
            except ConnectorError as e:
                if '404' not in e.message:
                    raise
        if not p and t == 'purchase_request':
            p = {'ref': 'request-vendor', 'name': self.opt.get('request_vendor') or 'To be chosen', 'number': ''}
        body = {f'{who}Number': self.party(p, who)}
        if refk:
            body[refk] = doc['number'][:35]
        dk = {'purchaseOrders': 'orderDate', 'salesOrders': 'orderDate', 'salesQuotes': 'documentDate'}.get(coll, 'invoiceDate')
        if coll == 'salesCreditMemos':
            dk = 'creditMemoDate'
        if doc.get('date'):
            body[dk] = doc['date'][:10]
        body[lines_nav] = []
        for ln in doc.get('lines') or []:
            x = {'lineType': 'Item', 'lineObjectNumber': self.bitem(ln.get('item')), 'quantity': ln.get('qty') or 0, price: ln.get('price') or 0,
                 'description': (ln.get('description') or '')[:100]}
            if ln.get('discount'):
                x['discountPercent'] = ln['discount']
            body[lines_nav].append(x)
        r = self.req('POST', coll, body)
        if rule and rule.confirm and coll in ('salesInvoices', 'purchaseInvoices', 'salesCreditMemos'):
            try:
                self.req('POST', f"{coll}({r['id']})/Microsoft.NAV.post")
            except ConnectorError:
                pass
        return r['id'], r.get('number', '')

    def status(self, link):
        t = link.ext_detail.get('type') or ''
        if t not in self.PATHS:
            return '', {}
        coll = self.PATHS[t][0]
        try:
            r = self.req('GET', f'{coll}({link.external_id})')
        except ConnectorError as e:
            if '404' not in e.message:
                raise
            r = None
        num = link.external_number
        if coll == 'purchaseOrders':
            if r is None:   # Business Central deletes an order once it is received and invoiced in full
                inv = self.find('purchaseInvoices', f"orderNumber eq '{self.q(num)}'") if num else None
                return (best('received', 'billed', 'paid' if inv and inv.get('status') == 'Paid' else '') if inv else 'received'), {'deleted': True}
            s = best('confirmed' if r.get('status') in ('Open', 'Released') else '', 'received' if r.get('fullyReceived') else '')
            inv = self.find('purchaseInvoices', f"orderNumber eq '{self.q(num)}'") if num else None
            if inv:
                s = best(s, 'billed', 'paid' if inv.get('status') == 'Paid' else '')
            return s, {'status': r.get('status'), 'fullyReceived': r.get('fullyReceived')}
        if coll == 'salesOrders':
            if r is None:
                inv = self.find('salesInvoices', f"orderNumber eq '{self.q(num)}'") if num else None
                return (best('delivered', 'invoiced', 'paid' if inv and inv.get('status') == 'Paid' else '') if inv else 'delivered'), {'deleted': True}
            s = best('confirmed' if r.get('status') in ('Open', 'Released') else '', 'delivered' if r.get('fullyShipped') else '')
            inv = self.find('salesInvoices', f"orderNumber eq '{self.q(num)}'") if num else None
            if inv:
                s = best(s, 'invoiced', 'paid' if inv.get('status') == 'Paid' else '')
            return s, {'status': r.get('status'), 'fullyShipped': r.get('fullyShipped')}
        if r is None:
            return '', {}
        return {'Paid': 'paid', 'Open': 'confirmed', 'Canceled': 'cancelled', 'Accepted': 'confirmed'}.get(r.get('status'), ''), {'status': r.get('status')}


# ====================================================================== Sage 300
class Sage300(Base):
    label = 'Sage 300'
    supports = ('partner', 'item', 'purchase_request', 'purchase_order', 'sales_order', 'service_order', 'sales_quotation')

    def __init__(self, conn):
        super().__init__(conn)
        if not (self.url and conn.database and conn.username and conn.secret):
            raise ConnectorError('Sage 300: the Web API address, company, user and password are needed.', retry=False)
        self.base = f"{self.url}/Sage300WebApi/v1.0/-/{conn.database}"
        self.auth = {'Authorization': 'Basic ' + base64.b64encode(f'{conn.username}:{self.secret()}'.encode()).decode(), 'Content-Type': 'application/json'}

    def req(self, method, path, body=None, params=None):
        return self.http(method, f'{self.base}/{path}', self.auth, params=params, data=json.dumps(body) if body is not None else None)

    def test(self):
        self.req('GET', 'AP/APVendors', params={'$top': 1})
        return f'Connected – company {self.c.database}'

    def party(self, p, kind):
        if not p:
            p = {'ref': 'walkin', 'name': 'Walk-in', 'number': self.opt.get('walkin_number') or 'WALKIN'}
        ext = self.mapped('partner', f"{p['ref']}:{kind}")
        if ext:
            return ext
        coll, key, name = ('AP/APVendors', 'VendorNumber', 'VendorName') if kind == 'vendor' else ('AR/ARCustomers', 'CustomerNumber', 'CustomerName')
        num = (p.get('number') or str(p.get('id') or ''))[:12].upper()
        try:
            self.req('GET', f"{coll}('{num}')")
        except ConnectorError as e:
            if '404' not in e.message:
                raise
            body = {key: num, name: p['name'][:60], 'GroupCode': self.opt.get('vendor_group' if kind == 'vendor' else 'customer_group') or ''}
            self.req('POST', coll, body)
        return self.remember('partner', f"{p['ref']}:{kind}", num, p['name'])

    def sitem(self, it):
        ext = self.mapped('item', it['ref']) if it else self.mapped('item', 'misc')
        if ext:
            return ext
        if not it:
            raise ConnectorError('Sage 300: a line without an item – map "misc" to a Sage 300 item in Integrations › Mapping.', retry=False)
        num = it.get('number') or it.get('code')
        try:
            self.req('GET', f"IC/ICItems('{num}')")
        except ConnectorError as e:
            if '404' not in e.message:
                raise
            if not self.opt.get('create_items'):
                raise ConnectorError(f"Sage 300 has no item {num} – add it in Sage 300, map it in Integrations › Mapping, or turn on "
                                     f"\"Create missing items\" for this connection.", retry=False)
            self.make_item(it, num)
        return self.remember('item', it['ref'], num, it['name'])

    def make_item(self, it, num):
        """v1.106.9 option create_items: a ZEO item that Sage 300 does not have is added to IC Items (category, account set, unit and
        structure from the connection's options – Sage 300 refuses an item without them)"""
        need = [k for k in ('item_category', 'item_account_set') if not self.opt.get(k)]
        if need:
            raise ConnectorError('Sage 300: to create items, set the item category and account set of this connection '
                                 '(Settings › Integrations › the connection).', retry=False)
        unit = (self.opt.get('item_unit') or it.get('unit') or 'EA')[:10]
        body = {'ItemNumber': num[:24], 'Description': (it.get('name') or num)[:60], 'Category': self.opt['item_category'],
                'AccountSetCode': self.opt['item_account_set'], 'StockingUnitOfMeasure': unit, 'DefaultPriceListCode': self.opt.get('item_price_list') or '',
                'UnitsOfMeasure': [{'UnitOfMeasure': unit, 'ConversionFactor': 1}]}
        if self.opt.get('item_structure'):
            body['StructureCode'] = self.opt['item_structure']
        body = {k: v for k, v in body.items() if v != ''}
        self.req('POST', 'IC/ICItems', body)

    def push(self, doc, link, rule):
        t = doc['type']
        self.must(t)
        p = doc.get('partner')
        if t == 'partner':
            kind = 'vendor' if 'supplier' in (doc['fields'].get('roles') or []) else 'customer'
            return self.party(p, kind), p['name']
        if t == 'item':
            return self.sitem(doc['fields']['item']), doc['fields']['item']['name']
        if t in PURCH:
            have = self.req('GET', 'PO/POPurchaseOrders', params={'$filter': f"Reference eq '{doc['number'][:60]}'", '$top': 1}).get('value') or []
            if have:
                return str(have[0].get('PurchaseOrderSequenceKey')), have[0].get('PurchaseOrderNumber', '')
            if not p:
                p = {'ref': 'request-vendor', 'name': 'To be chosen', 'number': self.opt.get('request_vendor') or 'TBC'}
            body = {'VendorNumber': self.party(p, 'vendor'), 'Reference': doc['number'][:60], 'Description': f"ZEO {doc['number']}"[:60],
                    'PurchaseOrderLines': [{'ItemNumber': self.sitem(ln.get('item')), 'QuantityOrdered': ln.get('qty') or 0, 'UnitCost': ln.get('price') or 0}
                                           for ln in doc.get('lines') or []]}
            r = self.req('POST', 'PO/POPurchaseOrders', body)
            return str(r.get('PurchaseOrderSequenceKey')), r.get('PurchaseOrderNumber', '')
        have = self.req('GET', 'OE/OEOrders', params={'$filter': f"PurchaseOrderNumber eq '{doc['number'][:22]}'", '$top': 1}).get('value') or []
        if have:
            return str(have[0].get('OrderUniquifier')), have[0].get('OrderNumber', '')
        body = {'CustomerNumber': self.party(p, 'customer'), 'PurchaseOrderNumber': doc['number'][:22], 'OrderType': 'Quote' if t == 'sales_quotation' else 'Active',
                'OrderDetails': [{'Item': self.sitem(ln.get('item')), 'QuantityOrdered': ln.get('qty') or 0, 'PricingUnitPrice': ln.get('price') or 0}
                                 for ln in doc.get('lines') or []]}
        r = self.req('POST', 'OE/OEOrders', body)
        return str(r.get('OrderUniquifier')), r.get('OrderNumber', '')

    def status(self, link):
        t = link.ext_detail.get('type') or ''
        if t in PURCH:
            r = self.req('GET', f'PO/POPurchaseOrders({link.external_id})')
            return ('received' if r.get('Completed') or r.get('IsComplete') else 'confirmed'), {'Completed': r.get('Completed')}
        if t in SALES:
            r = self.req('GET', f'OE/OEOrders({link.external_id})')
            return ('invoiced' if r.get('OrderCompleted') or r.get('Completed') else 'confirmed'), {'Completed': r.get('OrderCompleted')}
        return '', {}


# ====================================================================== any software: REST
class Rest(Base):
    label = 'REST'
    supports = None   # every document

    def can(self, t):
        return True

    def headers(self, body):
        h = {'Content-Type': 'application/json', 'User-Agent': 'ZEO-Connect/1.102', 'X-ZEO-Company': getattr(connection, 'schema_name', '')}
        key = self.secret()
        if key:
            h[self.opt.get('auth_header') or 'Authorization'] = (self.opt.get('auth_prefix', 'Bearer') + ' ' + key).strip()
        sig = get_secret(self.c.secret2)
        if sig and body is not None:
            h['X-ZEO-Signature'] = 'sha256=' + hmac.new(sig.encode(), body, hashlib.sha256).hexdigest()
        return h

    def path(self, t):
        paths = self.opt.get('paths') or {}
        return '/' + str(paths.get(t) or self.opt.get('path') or 'documents').strip('/')

    def test(self):
        r = self.http('GET', self.url + (self.opt.get('test_path') or '/'), self.headers(None))
        return 'Connected' + (f" – {r.get('name')}" if isinstance(r, dict) and r.get('name') else '')

    def push(self, doc, link, rule):
        body = json.dumps({'event': 'zeo.document', 'mode': rule.mode if rule else 'copy', 'document': doc}, default=str, separators=(',', ':')).encode()
        h = self.headers(body)
        h['Idempotency-Key'] = f"{doc['zeo']['company']}:{doc['zeo']['doc']}:{doc['zeo']['id']}"
        r = self.http('POST', self.url + self.path(doc['type']), h, data=body)
        rid = r.get('id') or r.get('external_id') or (r.get('data') or {}).get('id') if isinstance(r, dict) else None
        if not rid:
            raise ConnectorError('REST: the answer has no "id" of the document made.', retry=False)
        return str(rid), str(r.get('number') or r.get('name') or '')

    def status(self, link):
        if self.opt.get('no_poll'):
            return '', {}
        r = self.http('GET', f"{self.url}{self.path(link.ext_detail.get('type') or '')}/{link.external_id}", self.headers(None))
        st = str((r or {}).get('status') or '').lower().replace(' ', '_').replace('-', '_')
        return (st if st in ORDER else ''), {'status': (r or {}).get('status')}


CLASSES = {'odoo': Odoo, 'zoho_books': Zoho, 'zoho_inventory': ZohoInventory, 'bc': BusinessCentral, 'sage300': Sage300, 'rest': Rest}


def _late():   # v1.104.0 UAE e-invoicing through the Adept ASP Connector (its own module; it imports Base from here)
    from .adept_asp import AdeptAsp
    CLASSES['adept_asp'] = AdeptAsp


_late()


def of(conn):
    return CLASSES[conn.kind](conn)


def supported(kind, t):
    cls = CLASSES.get(kind)
    return cls is not None and (cls.supports is None or t in cls.supports)
