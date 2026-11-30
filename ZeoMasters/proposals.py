"""v1.101.3 Proposals: a quotation or a Job Costing estimate printed in a proposal design (cover, letter, about us, the priced lines …).

pdf(design, doc_kind, obj, user=None)   doc_kind 'quotation' (ZeoSales Order) or 'estimate' (ZeoJobCost Estimate)
prepare_pages(design, obj, model)       copies the "typed on each quotation" sections of the design to the document, to change there
design_for(obj, use)                    the document's design, else the default one"""
import os
import re
from datetime import timedelta
from decimal import Decimal

from zeo.appkit import proposal as PR

from .models import ProposalDesign

ART_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'proposal_art')
D0 = Decimal('0')


# ------------------------------------------------------------------ pictures
def _files(kind, pk):
    from .models import MasterFile
    out = []
    for f in MasterFile.objects.filter(model=kind, object_id=pk).order_by('id'):
        try:
            if f.file and os.path.exists(f.file.path) and os.path.splitext(f.name)[1].lower() in ('.png', '.jpg', '.jpeg'):
                out.append((f.name, f.file.path))
        except Exception:   # noqa: BLE001
            continue
    return out


def picture(name, files):
    """a sample picture ("art:cover_it.jpg"), an attached file by its name, or the first attached picture"""
    name = (name or '').strip()
    if name.startswith('art:'):
        p = os.path.join(ART_DIR, os.path.basename(name[4:]))
        return p if os.path.exists(p) else None
    for n, p in files:
        if name and n == name:
            return p
    return files[0][1] if files and not name else None


def pictures(names, files):
    """the client logos: every attached picture, else the samples named"""
    if files:
        return [p for _, p in files]
    out = []
    for n in (names or '').split(';'):
        n = n.strip()
        if n.startswith('art:') and '*' in n:
            import glob
            out += sorted(glob.glob(os.path.join(ART_DIR, os.path.basename(n[4:]))))[:9]
        elif picture(n, []):
            out.append(picture(n, []))
    return out


def product_picture(product_id):
    if not product_id:
        return None
    fs = _files('item', product_id)
    return fs[0][1] if fs else None


# ------------------------------------------------------------------ the marks of a section's text
def _paras(lines):
    out, cur = [], []
    for ln in lines + ['']:
        if ln.strip():
            cur.append(ln.strip())
        elif cur:
            out.append(' '.join(cur))
            cur = []
    return out


def parse(kind, text, title='', eyebrow=''):
    s = {'title': title, 'eyebrow': eyebrow}
    plain, bullets, stats, cards, clauses, swatches, palette, phases, mile, projects, steps = [], [], [], [], [], [], [], [], [], [], []
    to, sign, overlay = [], [], []
    for raw in (text or '').splitlines():
        ln = raw.rstrip()
        t = ln.strip()
        if t.startswith('- '):
            bullets.append(t[2:])
        elif t.startswith('> '):
            s['lead'] = t[2:]
        elif t.startswith('* ') and '::' in t:
            a, b = t[2:].split('::', 1)
            stats.append((a.strip(), b.strip()))
        elif t.startswith('## ') and '::' in t:
            a, b = t[3:].split('::', 1)
            cards.append((a.strip(), b.strip()))
        elif re.match(r'^#[0-9a-fA-F]{6}\b', t):
            palette.append((t[:7], t[7:].strip()))
        elif re.match(r'^W\d+\s*::', t):
            w, b = t.split('::', 1)
            mile.append((int(w.strip()[1:]), b.strip()))
        elif re.match(r'^\d+\.\s', t) and '::' in t:
            a, b = re.sub(r'^\d+\.\s*', '', t).split('::', 1)
            steps.append((a.strip(), b.strip()))
        elif t.lower().startswith(('to:', 'sign:', 'contact:', 'office:', 'accept:', 'overlay:')):
            key, val = t.split(':', 1)
            key, val = key.lower(), val.strip()
            if key == 'to':
                to.append(val)
            elif key == 'sign':
                sign.append(val)
            elif key == 'contact':
                p = [x.strip() for x in val.split('|')] + ['', '', '', '']
                s['contact'] = {'name': p[0], 'role': p[1], 'phone': p[2], 'email': p[3]}
            elif key == 'office':
                s['office'] = val.replace(' / ', '\n')
            elif key == 'accept':
                s['accept'] = val
            else:
                p = [x.strip() for x in val.split('::')] + ['10', '10', '10', '#ffffff']
                try:
                    overlay.append((p[0], float(p[1]), float(p[2]), float(p[3]), p[4] or '#ffffff'))
                except ValueError:
                    pass
        elif t.count('|') >= 4:
            projects.append(tuple(x.strip() for x in t.split('|')[:5]))
        elif t.startswith('"') and '—' in t:
            q, who = t.rsplit('—', 1)
            s['quote'] = (q.strip().strip('"“”'), who.strip())
        elif '::' in t:
            parts = [x.strip() for x in t.split('::')]
            if kind == 'timeline' and len(parts) >= 3:
                try:
                    phases.append((parts[0], max(1, int(parts[1])), max(1, int(parts[2]))))
                except ValueError:
                    plain.append(t)
            elif kind == 'materials':
                swatches.append(parts + [''] * (3 - len(parts)))
            else:
                clauses.append((parts[0], ' '.join(parts[1:])))
        else:
            plain.append(ln)
    paras = _paras(plain)
    if kind == 'cover':
        s['subtitle'] = ' '.join(paras)
    elif kind == 'letter':
        s.update(to=to, body=paras, sign=sign)
    elif kind == 'text':
        s.update(paragraphs=paras, bullets=bullets, stats=stats, cards=cards)
    elif kind == 'materials':
        s.update(intro=' '.join(paras), swatch_names=swatches, palette=palette)
    elif kind == 'timeline':
        s.update(intro=' '.join(paras), phases=phases, milestones=mile)
    elif kind == 'terms':
        s.update(clauses=clauses or [(p[:40], p) for p in paras])
    elif kind == 'clients':
        s.update(intro=' '.join(paras), projects=projects)
    elif kind == 'closing':
        s.update(paragraphs=paras, steps=steps)
    elif kind == 'items':
        s.update(intro=' '.join(paras))
    elif kind == 'upload':
        s.update(overlay=overlay)
    return s


# ------------------------------------------------------------------ the document's data
def _company():
    from zeo.appkit.proprint import _company as c
    comp, prof, logo, _sig = c()
    return comp, prof, logo


def _ctx_common(prof, comp):
    name = getattr(prof, 'legal_name', '') or getattr(comp, 'name', '') or ''
    return {'company': name, 'company_phone': getattr(prof, 'phone', '') or '', 'company_email': getattr(prof, 'email', '') or '',
            'company_website': getattr(prof, 'website', '') or '',
            'company_address': ' · '.join(x for x in (getattr(prof, 'letterhead_header', ''), getattr(prof, 'po_box', '') and f'P.O. Box {prof.po_box}') if x)}


def _day(d):
    return d.strftime('%d %B %Y').lstrip('0') if d else ''


def _person(who):
    """the name of a salesperson / user: an employee by name, not by code"""
    if who is None:
        return ''
    if type(who).__name__ == 'emp_master':
        from zeo.appkit.engine import emp_name
        return emp_name(who)
    full = getattr(who, 'get_full_name', None)
    return (full() if full else '') or str(who)


def _customer(p):
    """the customer's own details for the fields {customer_address}, {customer_trn} …"""
    if p is None:
        return {k: '' for k in ('customer_address', 'customer_trn', 'customer_phone', 'customer_mobile', 'customer_email')}
    addr = ', '.join(x for x in (getattr(p, 'address', '') or '', getattr(p, 'city', '') or '', getattr(p, 'country', '') or '') if x.strip())
    return {'customer_address': addr.replace('\n', ', '), 'customer_trn': getattr(p, 'tax_id', '') or '', 'customer_phone': getattr(p, 'phone', '') or '',
            'customer_mobile': getattr(p, 'mobile', '') or '', 'customer_email': getattr(p, 'email', '') or ''}


def quotation_data(o, user=None):
    from zeo.appkit.docrows import layout, rows_child, rows_of
    from zeo.appkit.engine import REGISTRY
    reg = REGISTRY['ZeoSales'].regs['order']
    found = rows_child(reg)
    rows = rows_of(reg.app.regs[found[1]].model, o) if found else []
    groups, cur = [], None
    for r in rows:
        if r.row_type == 'section':
            cur = {'title': r.description, 'items': []}
            groups.append(cur)
            continue
        if r.row_type != 'item' or getattr(r, 'optional', False):
            continue
        if cur is None:
            cur = {'title': 'Items', 'items': []}
            groups.append(cur)
        pr = r.product if getattr(r, 'product_id', None) else None
        name = pr.name if pr is not None else (r.description or '')
        unit = r.uom.code if getattr(r, 'uom_id', None) else (getattr(getattr(pr, 'uom', None), 'code', '') if pr is not None and getattr(pr, 'uom_id', None) else '')
        cur['items'].append({'name': name, 'code': getattr(pr, 'number', '') if pr is not None else '',
                             'desc': r.description if r.description and r.description != name else '', 'qty': float(r.qty or 0), 'rate': float(r.price or 0),
                             'disc': float(getattr(r, 'discount', 0) or 0), 'unit': unit or 'pc', 'image': product_picture(getattr(r, 'product_id', None))})
    groups = [g for g in groups if g['items']]
    net, vat, total = Decimal(str(o.net or 0)), Decimal(str(o.vat or 0)), Decimal(str(o.total or 0))
    items_total = sum(Decimal(str(i['qty'] * i['rate'] * (1 - i['disc'] / 100))) for g in groups for i in g['items'])
    who = getattr(o, 'salesperson', None) if getattr(o, 'salesperson_id', None) else (o.created_by if getattr(o, 'created_by_id', None) else user)
    p = o.partner if o.partner_id else None
    ctx = {'customer': getattr(o, 'bill_to_name', '') or str(p or ''), 'contact': getattr(p, 'contact_name', '') or getattr(o, 'bill_to_name', '') or str(p or ''),
           'project': str(o.project) if getattr(o, 'project_id', None) else (o.reference or 'your requirement'),
           'quote_number': o.quote_number or o.number or f'Draft {o.pk}', 'date': _day(o.date), 'valid_until': _day(o.valid_until),
           'salesperson': _person(who), 'currency': (getattr(o, 'currency', '') or 'AED').upper(), 'reference': getattr(o, 'reference', '') or '',
           **_customer(p)}
    priced = {'kind': 'items', 'groups': groups, 'vat_pct': float(vat / net * 100) if net else 5,
              'amounts': {'items': float(items_total), 'net': float(net), 'vat': float(vat), 'total': float(total)},
              'discount_pct': 0, 'extras': [] if abs(float(net) - float(items_total)) < 0.01 else [('Other charges and adjustments', float(net - items_total))]}
    return ctx, priced, [('Notes', o.notes), ('Terms', o.terms)]


def estimate_data(e, user=None):
    lines = list(e.lines.all().order_by('sequence', 'id'))
    packs, extra = {}, []
    for ln in lines:
        row = {'ref': '', 'desc': ln.description, 'qty': float(ln.qty or 0), 'unit': ln.unit, 'rate': float(ln.unit_price or 0), 'amount': float(ln.amount or 0)}
        if ln.line_kind in ('provisional', 'optional'):
            extra.append(row)
            continue
        packs.setdefault(ln.package or 'GEN', []).append(row)
    names = {}
    try:
        from ZeoJobCost.models import WorkPackage
        names = dict(WorkPackage.objects.filter(code__in=list(packs)).values_list('code', 'name'))
    except Exception:   # noqa: BLE001
        pass
    packages = []
    for i, (code, rows) in enumerate(packs.items()):
        for k, r in enumerate(rows, 1):
            r['ref'] = f'{code}.{k:02d}'
        packages.append({'code': code if code != 'GEN' else chr(65 + i),
                         'title': names.get(code) or ('General' if code == 'GEN' else code if len(code) > 3 else f'Work package {code}'), 'lines': rows})
    if extra:
        for k, r in enumerate(extra, 1):
            r['ref'] = f'PS.{k:02d}'
        packages.append({'code': 'PS', 'title': 'Provisional and optional items (not in the total)', 'lines': extra, 'excluded': True})
    net, vat = Decimal(str(e.price_total or 0)), Decimal(str(e.vat_total or 0))
    p = e.partner if e.partner_id else None
    ctx = {'customer': str(p or ''), 'contact': getattr(p, 'contact_name', '') or str(p or ''), 'project': e.title, 'quote_number': e.number or f'Draft {e.pk}',
           'date': _day(e.date), 'valid_until': _day(e.date + timedelta(days=30)) if e.date else '', 'salesperson': _person(user), 'currency': 'AED',
           'reference': getattr(e, 'reference', '') or e.title or '', **_customer(p)}
    priced = {'kind': 'boq', 'packages': packages, 'markups': [], 'vat_pct': float(e.vat_pct or 5),
              'amounts': {'net': float(net), 'vat': float(vat), 'total': float(net + vat)}}
    return ctx, priced, [('Notes', e.note)]


# ------------------------------------------------------------------ design + document → the proposal
def design_for(obj, use):
    d = getattr(obj, 'proposal_design', None) if getattr(obj, 'proposal_design_id', None) else None
    if d is not None and d.is_active:
        return d
    qs = ProposalDesign.objects.filter(is_active=True, use_for__in=(use, 'both'))
    return qs.filter(is_default=True).first() or qs.first()


def build(design, data, pages=None, only=None):
    """only = a section id: that page alone (the Preview of a section / proposal page)"""
    ctx, priced, doc_notes = data
    comp, prof, logo = _company()
    ctx = {**_ctx_common(prof, comp), **ctx}
    page_text = {}
    for pg in pages or []:
        if pg.section_id:
            page_text[pg.section_id] = (pg.title, pg.text)
    secs = []
    for s in design.sections.all().order_by('sequence', 'id'):
        if only and s.pk != only:
            continue
        title, text = (s.title, s.text)
        if s.variable and s.pk in page_text:
            title, text = page_text[s.pk][0] or s.title, page_text[s.pk][1]
        files = _files('psection', s.pk)
        d = parse(s.kind, text, title, s.eyebrow)
        d['kind'] = s.kind
        d.update({k: v for k, v in (s.options or {}).items() if k not in d or not d[k]})
        if s.kind in ('cover', 'upload', 'text'):
            img = picture(s.image_name, files)
            if img:
                d['image'] = img
        if s.kind == 'cover':
            d.setdefault('facts', [('Prepared for', '{customer}'), ('Reference', '{quote_number}'), ('Date', '{date}'), ('Valid until', '{valid_until}')])
        if s.kind == 'materials':
            d['swatches'] = [(picture(pic, files) or picture('', files), name, note) for name, note, pic in d.pop('swatch_names', [])]
        if s.kind == 'clients':
            d['logos'] = pictures(s.image_name, files)
        if s.kind == 'closing':
            d.setdefault('sign_boxes', ['For the customer – {customer}', 'For {company}'])
        if s.kind == 'items':
            d = {**priced, **(s.options or {}), 'title': d.get('title') or 'Quotation', 'eyebrow': d.get('eyebrow') or 'Pricing', 'intro': d.get('intro', '')}
            d['kind'] = priced['kind']
            if priced['kind'] == 'items':
                d['delivery'] = []
            secs.append(d)
            continue
        secs.append(d)
    if only and 'total' not in ctx:   # one page alone: {total} still from the priced lines
        ctx['total'] = PR.money(PR.totals({**priced}) [2], ctx.get('currency', 'AED'))
    if not only and not any(x['kind'] in ('items', 'boq') for x in secs):   # a design without the priced lines still shows them
        secs.insert(min(1, len(secs)), {**priced, 'title': 'Quotation', 'eyebrow': 'Pricing'})
    return {'name': design.name, 'font': design.font, 'heading_font': design.heading_font, 'logo': logo,
            'colours': {'primary': design.primary_colour, 'accent': design.accent_colour, 'paper': design.paper_colour},
            'company': {'name': ctx['company'], 'address': ctx['company_address'], 'phone': ctx['company_phone'], 'email': ctx['company_email'],
                        'web': ctx['company_website']},
            'sections': secs}, ctx


def pdf(design, doc_kind, obj, user=None, only=None, pages=None):
    data = quotation_data(obj, user) if doc_kind == 'quotation' else estimate_data(obj, user)
    if pages is None:
        pages = list(obj.proposal_pages.all()) if hasattr(obj, 'proposal_pages') else []
    spec, ctx = build(design, data, pages, only)
    return PR.render(spec, ctx)


def prepare_pages(design, obj, page_model, fk):
    """the "typed on each quotation" sections of the design, copied to the document to change there (the ones already there are kept)"""
    have = set(page_model.objects.filter(**{fk: obj}).values_list('section_id', flat=True))
    made = 0
    for s in design.sections.filter(variable=True).order_by('sequence', 'id'):
        if s.pk in have:
            continue
        page_model.objects.create(**{fk: obj}, section=s, sequence=s.sequence, title=s.title, text=s.text)
        made += 1
    return made


SAMPLE = {'customer': 'Sample Customer LLC', 'contact': 'Mr. Sample', 'project': 'Sample project', 'quote_number': 'QT-SAMPLE', 'date': 'today',
          'valid_until': 'in 30 days', 'salesperson': 'Your salesperson', 'currency': 'AED', 'reference': 'Your reference',
          'customer_address': 'Office 101, Sample Tower, Dubai, United Arab Emirates', 'customer_trn': '100000000000003',
          'customer_phone': '+971 4 000 0000', 'customer_mobile': '+971 50 000 0000', 'customer_email': 'info@sample-customer.ae'}


def sample_pdf(design, only=None):
    from datetime import date
    from zeo.tz import today
    d = today() if callable(today) else date.today()
    """the design with sample data – the preview on the design itself"""
    groups = [{'title': 'Group one', 'items': [{'name': 'Sample item', 'code': 'ITM-001', 'desc': 'Description of the item', 'qty': 2, 'rate': 1250, 'unit': 'pc'},
                                               {'name': 'Second item', 'code': 'ITM-002', 'qty': 1, 'rate': 3400, 'unit': 'pc', 'disc': 5}]},
              {'title': 'Group two', 'items': [{'name': 'Service', 'code': 'SRV-001', 'desc': 'Installation and commissioning', 'qty': 3, 'rate': 950,
                                                'unit': 'day'}]}]
    priced = {'kind': 'items', 'groups': groups, 'vat_pct': 5, 'discount_pct': 0, 'extras': []}
    if design.use_for == 'estimate':
        priced = {'kind': 'boq', 'vat_pct': 5, 'markups': [], 'packages': [
            {'code': 'A', 'title': 'Preliminaries', 'lines': [{'ref': 'A.01', 'desc': 'Mobilisation and site set-up', 'qty': 1, 'unit': 'item', 'rate': 12000}]},
            {'code': 'B', 'title': 'Main works', 'lines': [{'ref': 'B.01', 'desc': 'Main works as per drawings', 'qty': 420, 'unit': 'm²', 'rate': 185},
                                                         {'ref': 'B.02', 'desc': 'Finishes', 'qty': 420, 'unit': 'm²', 'rate': 95}]}]}
    spec, ctx2 = build(design, ({**SAMPLE, 'date': _day(d), 'valid_until': _day(d + timedelta(days=30))}, priced, []), None, only)
    return PR.render(spec, ctx2)


# ------------------------------------------------------------------ the actions
def design_choices(use):
    return '|'.join(f'{d.pk}={d.name.replace("|", "/").replace("=", "-")}'
                    for d in ProposalDesign.objects.filter(is_active=True, use_for__in=(use, 'both')).order_by('industry', 'style', 'name'))


def make_design_act(Act):
    class DesignAct(Act):
        """an action asking for the proposal design (the active ones for quotations / estimates, read when the form opens)"""
        def __init__(self, name, label, run, allowed, use, **kw):
            self.use = use
            super().__init__(name, label, run, allowed, **kw)

        @property
        def fields(self):
            ensure_library()
            return (('design', 'Proposal design', f"choice:=The document's / the default design|{design_choices(self.use)}", False),)

        @fields.setter
        def fields(self, v):
            pass
    return DesignAct


def chosen(f, obj, use):
    pk = f.s('design')
    d = ProposalDesign.objects.filter(pk=int(pk)).first() if str(pk or '').isdigit() else None
    return d or design_for(obj, use)


def pdf_response(design, use, obj, user=None):
    from django.http import HttpResponse
    from zeo.appkit.engine import AppError
    if design is None:
        raise AppError('No proposal design yet – add one in Masters › Proposal designs.')
    r = HttpResponse(pdf(design, use, obj, user), content_type='application/pdf')
    no = getattr(obj, 'quote_number', '') or getattr(obj, 'number', '') or obj.pk
    r['Content-Disposition'] = f'inline; filename="Proposal-{no}.pdf"'
    return r


def ensure_library():
    """the sample designs, made the first time a company opens or uses the proposals"""
    try:
        if not ProposalDesign.objects.exclude(library_key='').exists():
            from .proposal_library import load
            load()
    except Exception:   # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('The sample proposal designs could not be loaded')


def add_to_document(app, kind, page_model, fk, use, roles_edit):
    """on a quotation / estimate register: the design field, the proposal pages, "Prepare proposal pages" and "Print proposal" """
    from zeo.appkit.engine import Act, Reg
    DesignAct = make_design_act(Act)
    r = app.regs[kind]
    app.option('proposal-designs', lambda: ProposalDesign.objects.filter(is_active=True, use_for__in=(use, 'both')), str, ('name',), ProposalDesign)
    if 'proposal_design' not in r.form:
        r.form = tuple(r.form) + ('proposal_design',)
    pk_kind = 'qpage' if use == 'quotation' else 'epage'
    app.reg(Reg(pk_kind, page_model, 'Proposal page', 'Proposal pages', r.group, cols=('sequence', 'title', 'text'),
                form=(fk, 'sequence', 'title', 'text'), manage=r.manage, view=r.view, create=roles_edit, child_of=kind, search=('title', 'text'),
                filters=(), title='title', files=False, deletable=True,
                help='The pages of the proposal typed for this document (made by "Prepare proposal pages" from the design; change the text here). '
                     '"Insert a field" adds {customer}, {project}, {total} … from a list; "Preview" shows the page with this document\'s data; '
                     '"Ask ZEO AI" writes or improves the text.'))
    r.children = tuple(r.children) + (('Proposal pages', pk_kind, fk),)
    from .proposal_tools import attach_page
    attach_page(app, pk_kind, fk, use, roles_edit)

    def a_print(o, request, f):
        return pdf_response(chosen(f, o, use), use, o, request.user)

    def a_prepare(o, request, f):
        d = chosen(f, o, use)
        if d is None:
            return {'message': 'No proposal design yet – add one in Masters › Proposal designs.'}
        if f.s('design'):
            o.proposal_design = d
            o.save(update_fields=['proposal_design'])
        n = prepare_pages(d, o, page_model, fk)
        return {'message': f'{d.name}: {n} page(s) to type for this document added under Proposal pages.' if n else
                f'{d.name}: the pages typed for this document are already there (Proposal pages).'}
    r.actions = list(r.actions) + [
        DesignAct('proposal', 'Print proposal', a_print, lambda o, rq: True, use, style='primary'),
        DesignAct('proposal_pages', 'Prepare proposal pages', a_prepare, lambda o, rq: app.is_admin(rq) or app.any(rq, *roles_edit), use)]
