"""v1.101.3 Proposal sections and proposal pages: three helpers on the screen of a section (Masters › Proposal designs › Sections)
and of a proposal page of a quotation / estimate.

* Insert a field   – pick a field from a list ({customer}, {project}, {total} …); it is added to the text
* Preview          – this page alone or the whole proposal (a section: with sample data; a quotation's page: with the real data)
* Ask ZEO AI       – write the page, improve it, shorten it, make it more formal or friendlier, correct it or translate it to Arabic.
                     The AI gets the kind of page, its marks and the text – never the customer's name or the prices: it writes the
                     fields ({customer} …) and ZEO fills them in. The old text is kept: "Undo the AI change" brings it back.
"""
import logging
import re

from django.core.cache import cache
from django.http import HttpResponse

log = logging.getLogger(__name__)

# (field, what it prints) – the order of the pick list
FIELDS = (
    ('customer', 'Customer name'),
    ('contact', 'Customer contact person'),
    ('customer_address', 'Customer address'),
    ('customer_trn', 'Customer TRN'),
    ('customer_phone', 'Customer phone'),
    ('customer_mobile', 'Customer mobile'),
    ('customer_email', 'Customer e-mail'),
    ('project', 'Project'),
    ('quote_number', 'Quotation / estimate number'),
    ('reference', 'Reference'),
    ('date', 'Date'),
    ('valid_until', 'Valid until'),
    ('total', 'Grand total (with currency)'),
    ('currency', 'Currency'),
    ('salesperson', 'Salesperson'),
    ('company', 'Your company name'),
    ('company_address', 'Your company address'),
    ('company_phone', 'Your company phone'),
    ('company_email', 'Your company e-mail'),
    ('company_website', 'Your company website'),
)
KNOWN = {k for k, _ in FIELDS}

# what each kind of page is and the marks it understands – shown to the AI so it writes text the page can print
KIND_GUIDE = {
    'cover': 'the cover page. Write ONE or two short sentences only (the subtitle under the title). No marks.',
    'letter': 'the covering letter. Lines starting "To: " are the address block (e.g. "To: {contact}", "To: {customer}", "To: {customer_address}"). '
              'Then the letter paragraphs separated by an empty line, starting with "Dear {contact}," . End with lines "Sign: {salesperson}" and '
              '"Sign: {company}".',
    'text': 'a text page (about us, scope, why us …). Paragraphs separated by an empty line; "> " a lead sentence (one, at the top); "- " bullets; '
            '"* 18 :: years in the UAE" key figures (3 or 4); "## Title :: text" cards (2 to 4).',
    'materials': 'materials and finishes. One intro paragraph; then lines "Name :: short note" for each material; "#2b2622 Espresso" colour swatches.',
    'items': 'the page with the priced lines. Write ONE short intro sentence only – the lines and prices are added by ZEO.',
    'boq': 'the bill of quantities page. Write ONE short intro sentence only – the lines and prices are added by ZEO.',
    'timeline': 'the programme. One intro paragraph; lines "Phase name :: start week :: number of weeks" (e.g. "Design :: 1 :: 2"); '
                'milestones "W4 :: text".',
    'terms': 'terms and conditions. One line per clause: "Title :: text" (e.g. "Payment :: 50% advance with the order, 50% before delivery.").',
    'clients': 'our clients and projects. One intro paragraph; project lines "Project | Client | Scope | Year | Value".',
    'closing': 'the closing page. One or two thank-you paragraphs; next steps "1. Step :: text"; "Accept: …" the acceptance sentence; '
               '"Contact: name | role | phone | e-mail" (use {salesperson} and {company_phone} {company_email}).',
    'upload': 'a page designed elsewhere (a picture). Only overlay lines: "Overlay: text :: x mm :: y mm :: size". Usually leave it empty.',
}

TASKS = (
    ('write', 'Write this page for me'),
    ('improve', 'Improve the text'),
    ('shorter', 'Make it shorter'),
    ('formal', 'Make it more formal'),
    ('friendly', 'Make it warmer and friendlier'),
    ('spelling', 'Correct spelling and grammar'),
    ('arabic', 'Translate to Arabic'),
    ('english', 'Translate to English'),
)
TASK_TEXT = {
    'write': 'Write the text of this page from scratch, using the instructions of the user and the current text if there is one.',
    'improve': 'Improve the current text: clearer, more convincing and professional, the same length or a little longer. Keep the facts.',
    'shorter': 'Make the current text shorter (about half), keeping the main points and every field.',
    'formal': 'Rewrite the current text in a more formal, corporate tone.',
    'friendly': 'Rewrite the current text in a warmer, friendlier tone – still professional.',
    'spelling': 'Only correct the spelling, grammar and punctuation of the current text. Change nothing else.',
    'arabic': 'Translate the current text to Modern Standard Arabic (business Arabic used in the UAE).',
    'english': 'Translate the current text to clear business English.',
}


def _ch(pairs):
    return 'choice:' + '|'.join(f'{k}={v.replace("|", "/").replace("=", "-")}' for k, v in pairs)


def field_choices():
    return _ch((k, f'{label}  –  {{{k}}}') for k, label in FIELDS)


def unknown_fields(text):
    return sorted({m for m in re.findall(r'\{([a-z_]+)\}', text or '') if m not in KNOWN})


# ------------------------------------------------------------------ Insert a field
def insert(text, field, place='end', before=''):
    tok = (before or '') + '{' + field + '}'
    text = text or ''
    if place == 'start':
        return tok + (' ' + text.lstrip() if text.strip() else '')
    if place == 'line':
        return (text.rstrip('\n') + '\n' if text.strip() else '') + tok
    return (text.rstrip() + ' ' if text.strip() else '') + tok


def _insert_run(o, request, f):
    from zeo.appkit.engine import AppError
    field = f.s('field')
    if field not in KNOWN:
        raise AppError('Pick the field to add.', field='field')
    o.text = insert(o.text, field, f.s('place') or 'end', f.d.get('before') or '')
    o.save(update_fields=['text'])
    label = dict(FIELDS)[field]
    return {'message': f'{{{field}}} added to the text – it prints: {label}. Press Preview to see it filled in.'}


# ------------------------------------------------------------------ Preview
def _pdf(data, name):
    r = HttpResponse(data, content_type='application/pdf')
    r['Content-Disposition'] = f'inline; filename="{name}.pdf"'
    return r


def _section_preview(o, request, f):
    from . import proposals as PS
    only = None if f.s('show') == 'all' else o.pk
    page = o.title if o.title and '{' not in o.title else o.get_kind_display()
    return _pdf(PS.sample_pdf(o.design, only), f'{o.design.name} - {page} - preview' if only else f'{o.design.name} - preview')


def _page_preview(use, fk):
    def run(o, request, f):
        from zeo.appkit.engine import AppError
        from . import proposals as PS
        doc = getattr(o, fk)
        design = o.section.design if o.section_id else PS.design_for(doc, use)
        if design is None:
            raise AppError('No proposal design yet – add one in Masters › Proposal designs.')
        only = o.section_id if f.s('show') != 'all' and o.section_id else None
        pages = list(doc.proposal_pages.all())
        no = getattr(doc, 'quote_number', '') or getattr(doc, 'number', '') or doc.pk
        return _pdf(PS.pdf(design, use, doc, request.user, only=only, pages=pages), f'Proposal-{no} - preview')
    return run


# ------------------------------------------------------------------ Ask ZEO AI
def _undo_key(kind, pk):
    from django.db import connection
    return f'proposal-ai-undo:{getattr(connection, "schema_name", "")}:{kind}:{pk}'


def _strip(t):
    t = (t or '').strip()
    t = re.sub(r'^```[a-z]*\s*|\s*```$', '', t).strip()
    return t[:6000]


def ask_ai(request, kind, title, text, task, ask, about=''):
    """the AI's new text for a section – raises AppError when the company's AI is not available"""
    from zeo.appkit.engine import AppError
    try:
        from AskZeo import ai
    except Exception:   # noqa: BLE001
        raise AppError('Ask ZEO AI is not installed on this server.')
    from django.db import connection
    company = getattr(getattr(connection, 'tenant', None), 'name', '') or ''
    fields = ', '.join('{' + k + '} (' + v.lower() + ')' for k, v in FIELDS)
    system = (
        'You are "Ask ZEO AI" in ZEO Books, writing one page of a sales proposal (a quotation printed as a designed proposal). '
        f'Company: {company}. {about}\n'
        f'This page is {KIND_GUIDE.get(kind, KIND_GUIDE["text"])}\n'
        f'Fields: ZEO replaces these with the real values when it prints: {fields}. Use them instead of names, numbers, dates or amounts – '
        'never invent a customer name, a price, a total or a date. Keep every field already in the text exactly as written, in curly brackets.\n'
        'If you need a fact you do not know (years in business, number of projects, a warranty period), write it in [square brackets] so the user '
        'fills it in. No legal promises beyond the user\'s text.\n'
        'Answer with the text of the page only, in the format above – no explanation, no markdown headings, no ``` fences.')
    msg = f'Task: {TASK_TEXT[task]}\nTitle of the page: {title or "-"}\n'
    if ask:
        msg += f'Instructions of the user: {ask}\n'
    msg += f'Current text:\n{text or "(empty)"}'
    meter = ai.Meter('proposal')
    try:
        r = ai.call(request, meter, system, [{'role': 'user', 'content': msg}], max_tokens=1800)
    except ai.Unavailable as e:
        raise AppError(f'Ask ZEO AI is not available: {e} (Settings › AI settings).')
    try:
        meter.save(request.user)
    except Exception:   # noqa: BLE001
        log.exception('Ask ZEO AI usage of a proposal page')
    out = _strip(ai.text_of(r))
    if not out:
        raise AppError('Ask ZEO AI gave no text – try again or tell it more.')
    return out


def _about_section(o):
    d = o.design
    return f'Industry: {d.get_industry_display()}. Proposal design: {d.name}.'


def _about_page(fk):
    def about(o):
        doc = getattr(o, fk)
        names = []
        try:
            for ln in list(getattr(doc, 'lines').all()[:15]):
                n = str(getattr(ln, 'product', '') or getattr(ln, 'description', '') or '').strip()
                if n:
                    names.append(n[:80])
        except Exception:   # noqa: BLE001
            pass
        return 'What is quoted: ' + '; '.join(dict.fromkeys(names)) + '.' if names else ''
    return about


def _ai_run(reg_kind, page_kind_of, about_of):
    def run(o, request, f):
        from zeo.appkit.engine import AppError
        task = f.s('task') or 'improve'
        if task not in TASK_TEXT:
            raise AppError('Pick what Ask ZEO AI should do.', field='task')
        if task != 'write' and not (o.text or '').strip():
            raise AppError('The text is empty – choose "Write this page for me" and tell Ask ZEO AI what the page is about.', field='task')
        new = ask_ai(request, page_kind_of(o), o.title, o.text, task, (f.d.get('ask') or '').strip()[:1500], about_of(o))
        cache.set(_undo_key(reg_kind, o.pk), o.text or '', 7 * 24 * 3600)
        o.text = (o.text.rstrip() + '\n\n' + new) if f.s('mode') == 'below' and (o.text or '').strip() else new
        o.save(update_fields=['text'])
        msg = 'Ask ZEO AI changed the text – press Preview to see the page. "Undo the AI change" brings the old text back.'
        if '[' in new:
            msg += ' Fill in the parts in [square brackets].'
        bad = unknown_fields(new)
        if bad:
            msg += ' Not a ZEO field (printed as typed): ' + ', '.join('{' + b + '}' for b in bad) + '.'
        return {'message': msg}
    return run


def _undo_run(reg_kind):
    def run(o, request, f):
        old = cache.get(_undo_key(reg_kind, o.pk))
        if old is None:
            return {'message': 'There is no AI change to undo (an undo is kept for 7 days).'}
        o.text = old
        o.save(update_fields=['text'])
        cache.delete(_undo_key(reg_kind, o.pk))
        return {'message': 'The text from before the AI change is back.'}
    return run


def _ai_fields():
    return (('task', 'What should Ask ZEO AI do?', _ch(TASKS), True),
            ('ask', 'Tell Ask ZEO AI more (optional) – e.g. "luxury villa furniture, Italian brands, 6 weeks delivery, 2 years warranty"', 'textarea', False),
            ('mode', 'Result', _ch((('replace', 'Replace the text (you can undo it)'), ('below', 'Add below the current text'))), False))


# ------------------------------------------------------------------ on the registers
def attach(reg, can_edit, preview_run, page_kind_of, about_of):
    """the four actions on a section / proposal page register"""
    from zeo.appkit.engine import Act
    rk = reg.kind
    reg.actions = list(reg.actions) + [
        Act('insert_field', 'Insert a field', _insert_run, can_edit,
            fields=(('field', 'Field', field_choices(), True),
                    ('place', 'Where', _ch((('end', 'At the end of the text'), ('line', 'On a new line at the end'), ('start', 'At the start of the text'))), False),
                    ('before', 'Words before it (optional) – e.g. "Dear " or "TRN: "', 'text', False))),
        Act('preview', 'Preview', preview_run, lambda o, r: True, style='primary',
            fields=(('show', 'Show', _ch((('page', 'This page only'), ('all', 'The whole proposal'))), False),)),
        Act('ask_ai', 'Ask ZEO AI', _ai_run(rk, page_kind_of, about_of), can_edit, fields=_ai_fields()),
        Act('ai_undo', 'Undo the AI change', _undo_run(rk), lambda o, r: can_edit(o, r) and cache.get(_undo_key(rk, o.pk)) is not None),
    ]


def attach_section(app, edit_roles):
    can = lambda o, r: app.is_admin(r) or app.any(r, *edit_roles)   # noqa: E731
    attach(app.regs['psection'], can, _section_preview, lambda o: o.kind, _about_section)


def attach_page(app, page_kind, fk, use, edit_roles):
    can = lambda o, r: app.is_admin(r) or app.any(r, *edit_roles)   # noqa: E731
    attach(app.regs[page_kind], can, _page_preview(use, fk), lambda o: o.section.kind if o.section_id else 'text', _about_page(fk))
