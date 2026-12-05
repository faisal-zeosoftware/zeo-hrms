"""v1.101.0 Manufacturing printed documents (the "PDF" button of the records – it answered "not found" before):

  production order  – the job traveller: item, quantity, dates, lot, the components to issue (planned / issued), the operations with their work
                      centre, minutes and the steps the operator does, the quality checks, signatures (planner, production, quality)
  bill of materials – the components per batch with scrap, the operations, co- and by-products, the rolled-up cost
  inspection        – the inspection report / certificate of analysis: the characteristics with their limits and the results, pass or fail
  non-conformance   – the NCR with the disposition, root cause and the corrective and preventive actions
  quality alert     – the alert with its stage, team and actions

Same letterhead, fonts and colours as the other printed documents of ZEO (company profile: logo, address, TRN, signatory and stamp)."""
import io
from decimal import Decimal

from django.http import Http404, HttpResponse

from zeo.appkit.engine import guard
from zeo.appkit.views import Base, get_reg


def _n(x, d=2):
    try:
        v = Decimal(x or 0)
    except Exception:   # noqa: BLE001
        return str(x or '')
    s = f'{v:,.{d}f}'
    return s.rstrip('0').rstrip('.') if '.' in s and d > 2 else s


def _q(x):
    v = Decimal(x or 0)
    return f'{v.normalize():f}' if v == v.to_integral_value() else f'{v:,.3f}'.rstrip('0').rstrip('.')


def _d(x):
    return x.strftime('%d/%m/%Y') if x else ''


def _title(P, text):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    from ZeoProperty.pdf import BLUE
    from ZeoProperty.pdf import _bi   # v1.106.16 (QA 11) with its Arabic in an Arabic or bilingual print
    return [Spacer(1, 3 * mm), P(_bi(text), 10.5, True, BLUE), Spacer(1, 1.5 * mm)]


def _box(P, text, tone='#fff7e6', border='#e9c46a'):
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Table, TableStyle
    t = Table([[P(text, 9)]], colWidths=[178 * mm])
    t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(tone)), ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor(border)),
                           ('LEFTPADDING', (0, 0), (-1, -1), 6), ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]))
    return t


def _sign_row(P, labels):
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer, Table, TableStyle
    w = 178 / len(labels)
    from ZeoProperty.pdf import _bi   # v1.106.16 (QA 11)
    t = Table([[[P(_bi(x), 8.5, True), Spacer(1, 12 * mm), P(_bi('Name / signature / date', ' / '), 7.5, color='#5b6170')] for x in labels]], colWidths=[w * mm] * len(labels))
    t.setStyle(TableStyle([('LINEABOVE', (0, 0), (-1, 0), 0.4, colors.HexColor('#c9cfdd')), ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    return [Spacer(1, 8 * mm), t]


_SYM = []


def _sym_font():
    """v1.101.0 an embedded font for µ ° ± (Helvetica is not embedded, so some viewers drew a blank)"""
    if not _SYM:
        name = 'Helvetica'
        try:
            import os
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from django.conf import settings
            for path in (os.path.join(settings.BASE_DIR, 'Translations', 'fonts', 'DejaVuSans.ttf'), '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'):
                if os.path.exists(path):
                    pdfmetrics.registerFont(TTFont('ZeoSymbols', path))
                    name = 'ZeoSymbols'
                    break
        except Exception:   # noqa: BLE001
            name = 'Helvetica'
        _SYM.append(name)
    return _SYM[0]


_GLYPHS = ('µ', '°', '±')


def _safe_style():
    """the print font (Noto Naskh Arabic) has no µ, ° or ±: those are drawn in Helvetica"""
    from ZeoProperty.pdf import _style
    P0 = _style()

    def P(t, *a, **k):
        t = str(t if t is not None else '')
        if any(c in t for c in _GLYPHS):
            t = t.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            f = _sym_font()
            for c in _GLYPHS:
                t = t.replace(c, f'<font name="{f}">{c}</font>')
        return P0(t, *a, **k)
    return P


def _doc(title, number):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate
    from ZeoProperty.pdf import letterhead
    P = _safe_style()
    buf = io.BytesIO()
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=16 * mm, title=f'{title} {number}')
    story, cname, prof = letterhead(P, title, number)
    return P, buf, pdf, story, cname, prof


def _footer(cname):
    def draw(canvas, doc):
        from reportlab.lib.units import mm
        canvas.saveState()
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillGray(0.45)
        canvas.drawString(16 * mm, 9 * mm, cname)
        canvas.drawRightString(194 * mm, 9 * mm, f'Page {doc.page}')
        canvas.restoreState()
    return draw


def production_order(o):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    from ZeoProperty.pdf import grid, kv
    from . import floor as FL
    P, buf, pdf, story, cname, prof = _doc('Production order', o.number or f'Draft {o.pk}')
    story += [kv(P, [('Item to make', str(o.product)), ('Quantity', f'{_q(o.qty)} {getattr(getattr(o.product, "uom", None), "code", "") or ""}'.strip()),
                     ('Bill of materials', str(o.bom or '')), ('Status', o.get_status_display()),
                     ('Start', _d(o.start_date)), ('Due', _d(o.due_date)), ('Warehouse', str(o.warehouse or '')), ('For', o.source_ref),
                     ('Project', str(o.project) if o.project_id else ''), ('Lot', o.lot), ('Made', _q(o.done_qty) if o.done_qty else ''),
                     ('Scrapped', _q(o.scrap_qty) if o.scrap_qty else '')]), Spacer(1, 2 * mm)]
    mats = list(o.materials.select_related('component', 'component__uom'))
    if mats:
        story += _title(P, 'Components to issue')
        story.append(grid(P, ['#', 'Component', 'Unit', 'Planned', 'Issued', 'Lot', 'Issued by'],
                          [[str(i), str(m.component), getattr(m.component.uom, 'code', '') if m.component.uom_id else '', _q(m.planned), _q(m.issued) if m.issued else '',
                            m.lot or '', ''] for i, m in enumerate(mats, 1)], [8, 70, 14, 20, 20, 24, 22], right=(3, 4)))
    ops = list(o.operations.select_related('work_centre', 'machine'))
    if ops:
        story += _title(P, 'Operations')
        rows = []
        for op in ops:
            steps = FL.steps_of(op) if o.bom_id else []
            b = FL.bom_op(op) if o.bom_id else None
            what = op.name + (f'\n{b.instructions}' if b is not None and b.instructions else '')
            if steps:
                what += '\n' + '\n'.join(f'[  ] {s.title}' + (f' ({_q(s.min_value) if s.min_value is not None else "–"} – {_q(s.max_value) if s.max_value is not None else "–"} {s.unit})'
                                                         if s.kind == 'measure' else '') for s in steps)
            rows.append([str(op.seq), what, str(op.work_centre.code), str(op.machine or ''), _n(op.planned_min, 0), _n(op.actual_min, 0) if op.actual_min else '',
                         'Done' if op.done else ''])
        story.append(grid(P, ['Step', 'Operation and what to do', 'Work centre', 'Machine', 'Planned min', 'Actual min', 'Done'], rows,
                          [11, 74, 22, 22, 17, 17, 15], right=(4, 5)))
    ins = list(o.inspections.select_related('plan', 'operation'))
    if ins:
        story += _title(P, 'Quality checks')
        story.append(grid(P, ['Inspection', 'Plan', 'At', 'Result', 'Stops the work'],
                          [[x.number, str(x.plan), f'{x.operation.seq} {x.operation.name}' if x.operation_id else 'Output', x.get_result_display(),
                            'Yes' if x.blocking else ''] for x in ins], [28, 62, 44, 22, 22]))
    if o.note:
        story += _title(P, 'Notes') + [P(o.note, 9)]
    story += _sign_row(P, ['Planned by', 'Production', 'Quality'])
    pdf.build(story, onFirstPage=_footer(cname), onLaterPages=_footer(cname))
    return buf.getvalue()


def bill_of_materials(b):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    from ZeoProperty.pdf import grid, kv
    from . import services as S
    P, buf, pdf, story, cname, prof = _doc('Bill of materials', b.code or str(b.pk))
    story += [kv(P, [('Item', str(b.product)), ('Makes', f'{_q(b.qty)} per batch'), ('Version', b.version), ('Status', b.get_status_display()),
                     ('Type', b.get_kind_display()), ('Expected yield', f'{_n(b.yield_pct)} %'), ('Valid from', _d(b.valid_from)), ('Valid to', _d(b.valid_to)),
                     ('Cost per unit', _n(b.unit_cost, 3))]), Spacer(1, 2 * mm)]
    if b.secret:
        story.append(_box(P, 'Secret formula – the components are printed for the people named on the bill only.'))
    lines = list(b.lines.select_related('component', 'component__uom'))
    story += _title(P, 'Components')
    story.append(grid(P, ['#', 'Component', 'Unit', 'Quantity per batch', 'Scrap %', 'Unit cost', 'Cost'],
                      [[str(i), str(ln.component), getattr(ln.component.uom, 'code', '') if ln.component.uom_id else '', _q(ln.qty), _n(ln.scrap) if ln.scrap else '',
                        _n(S.unit_cost(ln.component), 3), _n(Decimal(ln.qty) * (1 + Decimal(ln.scrap or 0) / 100) * S.unit_cost(ln.component))]
                       for i, ln in enumerate(lines, 1)], [8, 70, 14, 26, 16, 22, 22], right=(3, 4, 5, 6)))
    from .services import bom_ops
    ops = list(bom_ops(b).select_related('work_centre'))
    if ops:
        story += _title(P, 'Operations')
        story.append(grid(P, ['Step', 'Operation', 'Work centre', 'Set-up min', 'Run min / unit', 'Yield %'],
                          [[str(op.seq), op.name + (f'\n{op.instructions}' if op.instructions else ''), str(op.work_centre), _n(op.setup_min, 0), _n(op.run_min, 3),
                            _n(op.yield_pct)] for op in ops], [12, 70, 38, 20, 22, 16], right=(3, 4, 5)))
    outs = list(b.outputs.select_related('product'))
    if outs:
        story += _title(P, 'Co-products, by-products and waste')
        story.append(grid(P, ['Kind', 'Item', 'Quantity per batch', 'Share %'], [[x.get_kind_display(), str(x.product or x.name), _q(x.qty), _n(x.share) if x.share else '']
                                                                                 for x in outs], [30, 96, 30, 22], right=(2, 3)))
    if b.note:
        story += _title(P, 'Notes') + [P(b.note, 9)]
    story += _sign_row(P, ['Prepared by', 'Approved by'])
    pdf.build(story, onFirstPage=_footer(cname), onLaterPages=_footer(cname))
    return buf.getvalue()


def inspection(x):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    from ZeoProperty.pdf import grid, kv
    title = 'Certificate of analysis' if x.plan.stage == 'final' and x.result == 'pass' else 'Inspection report'
    P, buf, pdf, story, cname, prof = _doc(title, x.number or str(x.pk))
    story += [kv(P, [('Item', str(x.product)), ('Lot', x.lot), ('Plan', str(x.plan)), ('Stage', x.plan.get_stage_display()), ('Date', _d(x.date)),
                     ('Quantity of the lot', _q(x.qty)), ('Sampled', _q(x.sample)), ('Order', x.order.number if x.order_id else ''),
                     ('Reference', x.reference), ('Inspector', str(x.inspector or ''))]), Spacer(1, 2 * mm)]
    res = {r.get('name'): r for r in (x.results or [])}
    rows = []
    for c in x.plan.characteristics or []:
        r = res.get(c.get('name'), {})
        lim = 'Pass / fail' if c.get('kind') == 'check' else ' – '.join(str(c.get(k)) for k in ('min', 'max') if c.get(k) not in (None, ''))
        val = ('Pass' if r.get('ok') else 'Fail') if c.get('kind') == 'check' and r else (str(r.get('value', '')) if r else '')
        rows.append([c.get('name', ''), lim, c.get('unit', ''), val, ('Within' if r.get('ok') else 'Out') if r else ''])
    story += _title(P, 'Characteristics')
    story.append(grid(P, ['Characteristic', 'Limits', 'Unit', 'Result', 'Within limits'], rows, [60, 40, 18, 32, 28], right=(3,)))
    tone = {'pass': ('#e8f6ee', '#9bd3b0'), 'fail': ('#fdeceb', '#f0a8a2')}.get(x.result, ('#fff7e6', '#e9c46a'))
    story += [Spacer(1, 4 * mm), _box(P, f'Result: {x.get_result_display()}' + (f' – {x.note}' if x.note else ''), *tone)]
    story += _sign_row(P, ['Inspected by', 'Released by (quality)'])
    pdf.build(story, onFirstPage=_footer(cname), onLaterPages=_footer(cname))
    return buf.getvalue()


def nonconformance(x):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    from ZeoProperty.pdf import grid, kv
    P, buf, pdf, story, cname, prof = _doc('Non-conformance report', x.number or str(x.pk))
    story += [kv(P, [('Date', _d(x.date)), ('Source', x.get_source_display()), ('Severity', x.get_severity_display()), ('Status', x.get_status_display()),
                     ('Item', str(x.product or '')), ('Lot', x.lot), ('Order', x.order.number if x.order_id else ''),
                     ('Inspection', x.inspection.number if x.inspection_id else ''), ('Disposition', x.get_disposition_display() if x.disposition else ''),
                     ('HSE record', x.hse_ref)]), Spacer(1, 2 * mm)]
    story += _title(P, 'Description') + [P(x.description or '', 9)]
    if x.root_cause:
        story += _title(P, 'Root cause') + [P(x.root_cause, 9)]
    acts = [a for a in (x.actions or []) if isinstance(a, dict)]
    if acts:
        story += _title(P, 'Corrective and preventive actions')
        story.append(grid(P, ['Action', 'Kind', 'Owner', 'Due', 'Done'], [[a.get('action', ''), a.get('kind', ''), str(a.get('owner', '')), str(a.get('due', '')),
                                                                           'Yes' if a.get('done') else ''] for a in acts], [80, 26, 30, 24, 18]))
    story += _sign_row(P, ['Raised by', 'Quality manager', 'Closed by'])
    pdf.build(story, onFirstPage=_footer(cname), onLaterPages=_footer(cname))
    return buf.getvalue()


def quality_alert(x):
    from reportlab.lib.units import mm
    from reportlab.platypus import Spacer
    from ZeoProperty.pdf import kv
    P, buf, pdf, story, cname, prof = _doc('Quality alert', x.number or str(x.pk))
    story += [P(x.title, 12, True), Spacer(1, 2 * mm),
              kv(P, [('Date', _d(x.date)), ('Stage', x.get_stage_display()), ('Priority', x.get_priority_display()), ('Team', str(x.team or '')),
                     ('Responsible', str(x.responsible or '')), ('Raised by', x.raised_by), ('Item', str(x.product or '')), ('Lot', x.lot),
                     ('Order', x.order.number if x.order_id else ''), ('Operation', f'{x.operation.seq} {x.operation.name}' if x.operation_id else ''),
                     ('Work centre', str(x.work_centre or '')), ('Closed on', _d(x.closed_on))]), Spacer(1, 2 * mm)]
    for head, val in (('Description', x.description), ('Root cause', x.root_cause), ('Corrective action', x.corrective), ('Preventive action', x.preventive)):
        if val:
            story += _title(P, head) + [P(val, 9)]
    story += _sign_row(P, ['Raised by', 'Team leader', 'Closed by'])
    pdf.build(story, onFirstPage=_footer(cname), onLaterPages=_footer(cname))
    return buf.getvalue()


BUILDERS = {'order': production_order, 'bom': bill_of_materials, 'inspection': inspection, 'ncr': nonconformance, 'qalert': quality_alert}


def build(kind, obj):
    fn = BUILDERS.get(kind)
    if fn is None:
        raise Http404
    return fn(obj)


class MfgPdfView(Base):
    """GET /zeo-manufacturing/api/r/<kind>/<pk>/pdf/ – the printed document of a record the user may open"""

    @guard
    def get(self, request, kind, pk):
        r = get_reg(self.app, kind, request)
        if not r.pdf:
            raise Http404
        obj = r.scope(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        if kind == 'bom':
            from . import gaps as G
            if obj.secret and not G.can_see(obj, request.user):
                raise Http404
            G.log_view(obj, request.user, 'printed')
        if kind not in BUILDERS or kind == 'order':   # v1.101.3 the production order and every other transaction in the print templates
            from zeo.appkit import printing
            return printing.response(r, obj, request.GET.get('layout', ''), request.GET.get('lang', ''), request=request)   # v1.106.16 the language
        from ZeoProperty import pdf as _PPDF   # v1.106.16 (QA 11) the language chosen when printing (the shared letterhead, tables and labels)
        lg = request.GET.get('lang', '') or ''
        tok = _PPDF._LANG.set(lg if lg in ('ar', 'both') else '')
        try:
            data = build(kind, obj)
        finally:
            _PPDF._LANG.reset(tok)
        resp = HttpResponse(data, content_type='application/pdf')
        resp['Content-Disposition'] = f'inline; filename="{getattr(obj, "number", "") or getattr(obj, "code", "") or kind}.pdf"'
        return resp
