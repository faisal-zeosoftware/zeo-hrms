"""v1.95.0 documents going out: (#238) printed in the customer's / supplier's layout and language, (#239) e-mailed with a template.

print_options(obj) – the layout and language of a document: chosen when printing, else the partner's, else standard in the reader's language.
send(reg, obj, doc_type, user, template=None, to='', lang='') – the document e-mailed with its template (placeholders filled), the PDF attached.
PrintAct / MailAct – the "Print as…" and "E-mail" actions of a document; their choices are read when the form opens (the company's templates)."""
from decimal import Decimal

from django.utils import timezone

from zeo.appkit.engine import Act, AppError

from .models import MAIL_DOCS, PRINT_LANGS, PRINT_LAYOUTS, MailTemplate


def partner_of(obj):
    return getattr(obj, 'partner', None) if getattr(obj, 'partner_id', None) else (getattr(obj, 'supplier', None) if getattr(obj, 'supplier_id', None) else None)


def print_options(obj, layout='', lang=''):
    p = partner_of(obj)
    lay = layout or getattr(p, 'print_layout', '') or 'standard'   # the previous layouts (build_pdf); the templates go through zeo.appkit.printing
    lg = lang or getattr(p, 'print_language', '') or ''
    if lay == 'formal' and not lg:
        lg = 'both'
    if not lg and getattr(obj, 'zatca_qr', ''):   # v1.97.0 (#232) a Saudi tax invoice is in Arabic (with English) – VAT Implementing Regulations Art. 53
        lg = 'both'
    return (lay if lay in dict(PRINT_LAYOUTS) else 'standard'), (lg if lg in dict(PRINT_LANGS) else '')


def _company():
    """the company's name (the tenant row in the public schema)"""
    try:
        from django.apps import apps
        from django.db import connection
        from django_tenants.utils import schema_context
        sch = connection.schema_name
        with schema_context('public'):
            c = apps.get_model('UserManagement', 'company').objects.filter(schema_name=sch).first()
        return (getattr(c, 'name', '') or sch) if c else sch
    except Exception:   # noqa: BLE001
        return ''


def fill(text, obj, user=None):
    p = partner_of(obj)
    vals = {'number': getattr(obj, 'number', '') or getattr(obj, 'quote_number', '') or '', 'date': obj.date.strftime('%d/%m/%Y') if getattr(obj, 'date', None) else '',
            'partner': str(p or ''), 'contact': getattr(p, 'contact_name', '') or str(p or ''), 'currency': getattr(obj, 'currency', '') or '',
            'total': f'{Decimal(getattr(obj, "total", 0) or 0):,.2f}', 'due_date': obj.due_date.strftime('%d/%m/%Y') if getattr(obj, 'due_date', None) else '',
            'reference': getattr(obj, 'reference', '') or getattr(obj, 'supplier_ref', '') or '', 'company': _company(), 'user': str(user or '')}

    class _D(dict):
        def __missing__(self, k):
            return '{' + k + '}'
    try:
        return str(text or '').format_map(_D(vals))
    except (ValueError, IndexError):
        return str(text or '')


def template_for(doc_type, lang='en', pk=None):
    if pk:
        t = MailTemplate.objects.filter(pk=pk, is_active=True).first()
        if t is not None:
            return t
    qs = MailTemplate.objects.filter(doc_type=doc_type, is_active=True)
    return (qs.filter(language=lang, is_default=True).first() or qs.filter(language=lang).first() or qs.filter(is_default=True).first() or qs.first())


DEFAULT_TEXT = {'en': ('{doc} {number} – {company}', 'Dear {contact},\n\nPlease find attached our {doc} {number} dated {date} for {currency} {total}.\n\nKind regards,\n{user}\n{company}'),
                'ar': ('{doc} {number} – {company}', 'السادة {contact} المحترمين،\n\nمرفق {doc} رقم {number} بتاريخ {date} بمبلغ {total} {currency}.\n\nمع التحية،\n{user}\n{company}')}


def send(reg, obj, doc_type, user=None, template=None, to='', lang=''):
    """the document e-mailed to the partner (or the address typed) with the template; the PDF attached in the partner's layout and language"""
    from django.core.mail import EmailMessage
    p = partner_of(obj)
    to = (to or getattr(p, 'email', '') or '').strip()
    if not to:
        raise AppError(f'{p or "The partner"} has no e-mail address – type one.', 'to')
    lay, lg = print_options(obj)
    mlang = lang or ('ar' if lg == 'ar' else 'en')
    t = template if isinstance(template, MailTemplate) else template_for(doc_type, mlang, template)
    docname = dict(MAIL_DOCS).get(doc_type, reg.label)
    if t is not None:
        subject, body, attach, cc = t.subject, t.body, t.attach_pdf, [x.strip() for x in (t.cc or '').split(',') if x.strip()]
    else:
        subject, body = DEFAULT_TEXT['ar' if mlang == 'ar' else 'en']
        subject, body, attach, cc = subject.replace('{doc}', docname), body.replace('{doc}', docname), True, []
    m = EmailMessage(fill(subject, obj, user)[:200], fill(body, obj, user), to=[to], cc=cc or None)
    name = ''
    if attach and reg.pdf:
        from zeo.appkit import printing   # v1.101.3 e-mailed in the customer's / company's print template
        name = f'{getattr(obj, "number", "") or getattr(obj, "quote_number", "") or reg.kind}.pdf'
        m.attach(name, printing.pdf_bytes(reg, obj, '', lg), 'application/pdf')
    m.send()
    try:
        reg.app.event(reg.kind, obj.pk, f'E-mailed to {to}' + (f' (template {t.name})' if t is not None else '') + (f' with {name}' if name else ''), user)
    except Exception:   # noqa: BLE001
        pass
    return {'to': to, 'template': str(t) if t is not None else '', 'attached': name, 'at': timezone.now().isoformat()}


def _templates(doc_type):
    types = list(doc_type) if isinstance(doc_type, (list, tuple)) else [doc_type]
    rows = MailTemplate.objects.filter(doc_type__in=types, is_active=True)
    return '|'.join(f'{t.pk}={str(t).replace("|", "/").replace("=", "-")}' for t in rows)


class MailAct(Act):
    """the "E-mail" action of a document: the template (the company's, read when the form opens) and the address"""
    def __init__(self, name, label, run, allowed, doc_type, **kw):
        self.doc_type = doc_type
        super().__init__(name, label, run, allowed, **kw)

    @property
    def fields(self):
        ch = _templates(self.doc_type)
        return ((('template', 'E-mail template', f'choice:=The default template|{ch}', False),) if ch else ()) + (
            ('to', 'To (empty: the partner\'s e-mail)', 'text', False),)

    @fields.setter
    def fields(self, v):
        pass


class PrintAct(Act):
    """"Print as…": another layout or language than the partner's"""
    @property
    def fields(self):
        lays = '|'.join(f'{k}={v}' for k, v in PRINT_LAYOUTS if k) + '|design=The company design (Settings › Print templates)|builtin=The built-in layout'   # v1.103.0
        langs = '|'.join(f'{k}={v}' for k, v in PRINT_LANGS)
        return (('layout', 'Template', f'choice:=The customer\'s / company\'s template|{lays}', False),
                ('lang', 'Language (previous layouts)', f'choice:{langs}', False))   # v1.101.3 the print templates

    @fields.setter
    def fields(self, v):
        pass


def print_response(reg, obj, layout='', lang=''):
    from zeo.appkit import printing   # v1.101.3 the print templates; v1.104.0 the company's own design (Settings › Print templates) first – see printing.pdf_bytes
    return printing.response(reg, obj, layout, lang)


def add_actions(app, kind, doc_type, roles, when=None, pick=None):
    """Print as… and E-mail on a document register of an app; one document type, or several with pick(obj) choosing"""
    r = app.regs[kind]
    ok = when or (lambda o, rq: True)
    pick = pick or (lambda o: doc_type if isinstance(doc_type, str) else doc_type[0])

    def a_print(o, request, f):
        return print_response(r, o, f.s('layout'), f.s('lang'))

    def a_mail(o, request, f):
        tid = f.s('template')
        out = send(r, o, pick(o), request.user, int(tid) if str(tid or '').isdigit() else None, f.s('to'))
        return {'message': f"E-mailed to {out['to']}" + (f" with {out['attached']}" if out['attached'] else '') + '.'}
    r.actions = list(r.actions) + [PrintAct('print_as', 'Print as…', a_print, lambda o, rq: ok(o, rq)),
                                   MailAct('email', 'E-mail', a_mail, lambda o, rq: ok(o, rq) and app.any(rq, *roles), doc_type)]
