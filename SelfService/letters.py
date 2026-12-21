# v1.67.9 (screens) item 19: dates shown dd/mm/yyyy (date-times dd/mm/yyyy HH:MM)
from zeo.tz import today as _zt_today   # v1.73.16 the user's / company's day, not the server's UTC day
"""v1.13.0 – HR letters: templates with placeholders, request → HR approval → PDF with reference number and verification code."""
import io
import logging
import os
import re
import secrets
from datetime import date

from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import connection
from django.utils import timezone

from . import profile as P
from .arabic import has_arabic, shape, visual_line
from .models import LETTER_TYPES, LetterRequest, LetterTemplate
from Translations.i18n import tr as _tr  # v1.15.0 language packs: messages in the user's language

log = logging.getLogger(__name__)
M = apps.get_model
TYPE_LABEL = dict(LETTER_TYPES)

PLACEHOLDERS = [
    ('employee_name', 'Employee full name'), ('employee_code', 'Employee code'), ('title', 'Mr / Ms'),
    ('designation', 'Designation'), ('department', 'Department'), ('branch', 'Branch'), ('nationality', 'Nationality'),
    ('joining_date', 'Joining date'), ('passport_no', 'Passport number'), ('emirates_id', 'Emirates ID'),
    ('basic_salary', 'Basic salary'), ('housing_allowance', 'Housing allowance'), ('transport_allowance', 'Transport allowance'),
    ('other_allowances', 'Other allowances'), ('gross_salary', 'Gross monthly salary'), ('net_salary', 'Net monthly salary'),
    ('currency', 'Currency'), ('bank_name', 'Bank (addressee bank)'), ('iban', 'IBAN of the salary account'),
    ('account_number', 'Account number of the salary account'), ('addressee', 'Addressee'), ('purpose', 'Purpose'),
    ('destination', 'Travel destination'), ('travel_from', 'Travel from'), ('travel_to', 'Travel to'),
    ('company_name', 'Company name'), ('today', "Today's date"), ('reference_no', 'Reference number'),
    ('verification_code', 'Verification code'), ('last_working_date', 'Last working date (if left)'),
    # v1.67.26 (item 234) increment letters of a compensation cycle (empty in other letters)
    ('old_basic', 'Basic salary before the increment'), ('new_basic', 'Basic salary after the increment'),
    ('increment_percent', 'Increment %'), ('increment_amount', 'Increment amount a month'), ('new_gross', 'Gross salary after the increment'),
    ('effective_date', 'Effective date of the increment'), ('bonus_amount', 'Bonus'), ('cycle_name', 'Compensation cycle'), ('rating', 'Appraisal rating'),
]

EN = {
    'salary_certificate': ('Salary certificate',
        'This is to certify that {title} {employee_name} (employee code {employee_code}), holder of passport number {passport_no}, '
        'is employed with {company_name} as {designation} since {joining_date}, with a total monthly salary of {currency} {gross_salary} '
        '(the salary details are shown below).\n\n'   # F35: the amounts were listed here AND in the Salary details table
        'This certificate is issued at the request of the employee for {purpose}, without any liability on the company.', True),
    'salary_transfer': ('Salary transfer letter',
        'We confirm that {title} {employee_name} (employee code {employee_code}), holder of passport number {passport_no}, '
        'is employed with us as {designation} since {joining_date} with a total monthly salary of {currency} {gross_salary}.\n\n'
        'We undertake to transfer the monthly salary and end-of-service benefits of the employee to the account held with {bank_name} '
        '(IBAN {iban}) and not to change this arrangement without a clearance letter from your bank.\n\n'
        'This letter is issued at the request of the employee for {purpose}.', True),
    'noc_travel': ('No objection certificate – travel',
        'This is to certify that {title} {employee_name} (employee code {employee_code}), holder of passport number {passport_no}, '
        'is employed with {company_name} as {designation} since {joining_date}.\n\n'
        'The company has no objection to the employee travelling to {destination} from {travel_from} to {travel_to}. '
        'The employee will resume duty after the approved leave.\n\nPurpose: {purpose}', False),
    'noc_visa': ('No objection certificate – visa',
        'This is to certify that {title} {employee_name} (employee code {employee_code}), holder of passport number {passport_no}, '
        'is employed with {company_name} as {designation} since {joining_date}.\n\n'
        'The company has no objection to the employee applying for a visa to {destination}. '
        'All expenses of the trip will be borne by the employee.\n\nPurpose: {purpose}', False),
    'noc_other': ('No objection certificate',
        'This is to certify that {title} {employee_name} (employee code {employee_code}) is employed with {company_name} '
        'as {designation} since {joining_date}.\n\nThe company has no objection to {purpose}.', False),
    'experience': ('Experience certificate',
        'This is to certify that {title} {employee_name} (employee code {employee_code}) worked with {company_name} '
        'as {designation} in the {department} department from {joining_date} to {last_working_date}.\n\n'
        'During this period we found the employee sincere and hard working. We wish them every success.', False),
    'employment': ('Employment certificate',
        'This is to certify that {title} {employee_name} (employee code {employee_code}), {nationality} national, holder of passport '
        'number {passport_no}, is employed with {company_name} as {designation} in the {department} department since {joining_date}.\n\n'
        'This certificate is issued at the request of the employee for {purpose}.', False),
    'embassy': ('Letter to the embassy',
        'This is to certify that {title} {employee_name}, {nationality} national, holder of passport number {passport_no}, '
        'is employed with {company_name} as {designation} since {joining_date} with a total monthly salary of {currency} {gross_salary}.\n\n'
        'The employee wishes to travel to {destination} from {travel_from} to {travel_to}. We kindly request you to grant the visa. '
        'The employee will return to resume duty after the trip.', True),
    'increment': ('Salary increment',
        'Dear {title} {employee_name},\n\nWe are pleased to inform you that, in recognition of your contribution, your basic salary is revised '
        'from {currency} {old_basic} to {currency} {new_basic} a month ({increment_percent}%) with effect from {effective_date}. '
        'Your total monthly salary from that date is {currency} {new_gross}.\n\nAll other terms of your employment remain unchanged. '
        'We thank you for your work and look forward to your continued success with {company_name}.', True),
    'general': ('Letter',
        'Dear {title} {employee_name},\n\n{purpose}', False),
    'bank_account': ('Bank account opening letter',
        'This is to certify that {title} {employee_name} (employee code {employee_code}), holder of passport number {passport_no}, '
        'is employed with {company_name} as {designation} since {joining_date} with a total monthly salary of {currency} {gross_salary}.\n\n'
        'We have no objection to the employee opening an account with {bank_name}.', True),
}
AR_INTRO = 'نشهد بأن {employee_name}، الرقم الوظيفي {employee_code}، ويحمل جواز سفر رقم {passport_no}، يعمل لدى {company_name} بوظيفة {designation} منذ {joining_date}.'
AR = {
    'salary_certificate': ('شهادة راتب', AR_INTRO + '\n\nويتقاضى راتباً شهرياً إجمالياً قدره {gross_salary} {currency}، منها الراتب الأساسي {basic_salary} {currency}.\n\nأعطيت هذه الشهادة بناءً على طلبه لغرض {purpose} دون أدنى مسؤولية على الشركة.', True),
    'salary_transfer': ('رسالة تحويل راتب', AR_INTRO + '\n\nونتعهد بتحويل راتبه الشهري البالغ {gross_salary} {currency} ومستحقات نهاية الخدمة إلى حسابه لدى {bank_name} رقم الآيبان {iban}، وعدم تغيير ذلك إلا بموجب براءة ذمة من البنك.', True),
    'noc_travel': ('شهادة عدم ممانعة للسفر', AR_INTRO + '\n\nولا مانع لدى الشركة من سفره إلى {destination} خلال الفترة من {travel_from} إلى {travel_to}.', False),
    'noc_visa': ('شهادة عدم ممانعة للتأشيرة', AR_INTRO + '\n\nولا مانع لدى الشركة من تقدمه بطلب تأشيرة إلى {destination}.', False),
    'noc_other': ('شهادة عدم ممانعة', AR_INTRO + '\n\nولا مانع لدى الشركة من {purpose}.', False),
    'experience': ('شهادة خبرة', 'نشهد بأن {employee_name}، الرقم الوظيفي {employee_code}، عمل لدى {company_name} بوظيفة {designation} من {joining_date} إلى {last_working_date}.\n\nوقد كان مثالاً للجد والإخلاص، ونتمنى له التوفيق.', False),
    'employment': ('شهادة عمل', AR_INTRO + '\n\nأعطيت هذه الشهادة بناءً على طلبه لغرض {purpose}.', False),
    'embassy': ('رسالة إلى السفارة', AR_INTRO + '\n\nويتقاضى راتباً شهرياً قدره {gross_salary} {currency}، ويرغب في السفر إلى {destination} من {travel_from} إلى {travel_to}. نرجو التكرم بمنحه التأشيرة.', True),
    'increment': ('زيادة الراتب', 'عزيزنا {employee_name}،\n\nيسعدنا إبلاغك بتعديل راتبك الأساسي من {old_basic} {currency} إلى {new_basic} {currency} شهرياً '
                  '(بنسبة {increment_percent}%) اعتباراً من {effective_date}، ليصبح إجمالي راتبك الشهري {new_gross} {currency}.\n\nوتبقى شروط عملك الأخرى دون تغيير. '
                  'نشكرك على جهودك ونتمنى لك دوام التوفيق مع {company_name}.', True),
    'general': ('رسالة', 'عزيزنا {employee_name}،\n\n{purpose}', False),
    'bank_account': ('رسالة فتح حساب بنكي', AR_INTRO + '\n\nويتقاضى راتباً شهرياً قدره {gross_salary} {currency}، ولا مانع لدينا من فتح حساب له لدى {bank_name}.', True),
}
NEEDS = {
    'salary_transfer': ('bank_name',), 'bank_account': ('bank_name',), 'noc_travel': ('destination', 'travel_from', 'travel_to'),
    'noc_visa': ('destination',), 'embassy': ('destination', 'travel_from', 'travel_to'),
}


def ensure_templates():
    """Create the default templates once (HR edits them in Self-service settings → Letter templates)."""
    # v1.67.26: a letter type added later (increment, general) gets its default template too – a type HR already has is left alone
    # v1.106.16 (QA 8/16): the defaults were made only while the company had no letter template at all – a company whose HR made
    # one salary certificate first never got the NOC, experience, salary transfer … templates ("no template" for those letters).
    # Each default is now made once (CompanyOption 'letter_templates_seeded'); one HR deletes is not made again.
    have = set(LetterTemplate.objects.values_list('letter_type', 'language'))
    try:
        from ZeoApps.models import CompanyOption
        opt = CompanyOption.objects.filter(key='letter_templates_seeded').first()
        seeded = set((opt.value or {}).get('pairs') or []) if opt else set()
    except Exception:   # noqa: BLE001
        CompanyOption, seeded = None, set()
    made = []
    for lang, src, sig in (('en', EN, 'Human Resources'), ('ar', AR, 'الموارد البشرية')):
        for t, (title, body, sal) in src.items():
            k = f'{t}:{lang}'
            if (t, lang) not in have and k not in seeded:
                LetterTemplate.objects.create(letter_type=t, language=lang, branch_id=None, title=title, body=body, show_salary=sal, signatory_title=sig)
                made.append(k)
            elif (t, lang) in have and k not in seeded:
                made.append(k)
    if made and CompanyOption is not None:
        try:
            CompanyOption.objects.update_or_create(key='letter_templates_seeded', defaults={'value': {'pairs': sorted(seeded | set(made))}})
        except Exception:   # noqa: BLE001
            pass


def template_for(letter_type, language, branch_id):
    ensure_templates()
    qs = LetterTemplate.objects.filter(letter_type=letter_type, language=language, is_active=True)
    return qs.filter(branch_id=branch_id).first() or qs.filter(branch_id__isnull=True).first()


def _money(v):
    return f'{v:,.2f}'


def values(emp, lr):
    fig = P.salary_figures(emp)
    ident = P.employee_identity(emp)
    # v1.106.10 (ESS check): the account the salary is paid into, as payroll takes it (PayrollPlus.paysplit) – the one marked primary,
    # else the first; the newest was taken, so a second account (e.g. a savings account) went into the salary transfer letter
    _acc = list(M('EmpManagement', 'EmployeeBankDetail').objects.filter(employee=emp, is_active=True).order_by('pk'))
    try:
        _prim = set(M('EmployeeProfile', 'BankExtra').objects.filter(employee_id=emp.pk, is_primary=True).values_list('bank_detail_id', flat=True))
    except Exception:   # noqa: BLE001
        _prim = set()
    bank = next((b for b in _acc if b.pk in _prim), _acc[0] if _acc else None)
    try:
        co = company()
        cur = (getattr(co.currency, 'currency_code', None) or 'AED') if getattr(co, 'currency_id', None) else 'AED'
    except Exception:
        cur = 'AED'
    passport = getattr(ident, 'passport_no', '') if ident is not None else ''
    if not passport:
        doc = M('EmpManagement', 'Emp_Documents').objects.filter(emp_id=emp, document_type__type_name__icontains='passport').order_by('-emp_doc_expiry_date').first()
        passport = doc.emp_doc_number if doc else ''
    g = (emp.emp_gender or '').lower()
    info = P.employment(emp)
    leave = info.get('date_of_leaving')
    v = {
        'employee_name': ' '.join(x for x in [emp.emp_first_name, emp.emp_middle_name, emp.emp_last_name] if x),
        'employee_code': emp.emp_code, 'title': 'Mr.' if g.startswith('m') else ('Ms.' if g.startswith('f') else ''),
        'designation': getattr(emp.emp_desgntn_id, 'desgntn_job_title', '') if emp.emp_desgntn_id_id else '',
        'department': getattr(emp.emp_dept_id, 'dept_name', '') if emp.emp_dept_id_id else '',
        'branch': getattr(emp.emp_branch_id, 'branch_name', '') if emp.emp_branch_id_id else '',
        'nationality': getattr(emp.emp_nationality, 'N_name', '') if emp.emp_nationality_id else '',
        'joining_date': emp.emp_joined_date.strftime('%d/%m/%Y') if emp.emp_joined_date else '',
        'passport_no': passport or '', 'emirates_id': getattr(ident, 'emirates_id', '') if ident is not None else '',
        'basic_salary': _money(fig['basic']), 'housing_allowance': _money(fig['housing']), 'transport_allowance': _money(fig['transport']),
        'other_allowances': _money(fig['other']), 'gross_salary': _money(fig['gross']), 'net_salary': _money(fig['net']), 'currency': cur,
        'bank_name': lr.bank_name or (bank.bank_name if bank else '') or '', 'iban': (bank.iban_number if bank else '') or '',
        'account_number': (bank.account_number if bank else '') or '', 'addressee': lr.addressee or 'To whom it may concern',
        'purpose': lr.purpose or 'personal use', 'destination': lr.destination or '',
        'travel_from': lr.travel_from.strftime('%d/%m/%Y') if lr.travel_from else '', 'travel_to': lr.travel_to.strftime('%d/%m/%Y') if lr.travel_to else '',
        'company_name': company_name(), 'today': _zt_today().strftime('%d/%m/%Y'),
        'reference_no': lr.reference_no or '', 'verification_code': lr.verification_code or '',
        'last_working_date': leave.strftime('%d/%m/%Y') if leave else ('تاريخه' if getattr(lr, 'language', 'en') == 'ar' else 'date'),   # v1.106.10: "… إلى date" in the Arabic letter
    }
    if lr.language == 'ar' and not lr.addressee:
        v['addressee'] = 'إلى من يهمه الأمر'
        v['purpose'] = lr.purpose or 'الاستخدام الشخصي'
    if lr.language != 'en':  # v1.15.0: department, designation, branch and nationality in the letter's language
        try:
            from Translations.services import translated
            for key, fk, attr in (('designation', 'emp_desgntn_id', 'desgntn_job_title'), ('department', 'emp_dept_id', 'dept_name'),
                                  ('branch', 'emp_branch_id', 'branch_name'), ('nationality', 'emp_nationality', 'N_name')):
                if getattr(emp, fk + '_id', None):
                    t = translated(getattr(emp, fk), attr, lr.language)
                    if not t or t == v[key]:   # v1.73.19 (item 8): no own translation – the language pack's term (the table showed "المدير", the text "Manager")
                        try:
                            from Translations.i18n import for_lang
                            t = for_lang(v[key], lr.language) if v[key] else t
                        except Exception:   # noqa: BLE001
                            pass
                    v[key] = t or v[key]
        except Exception:
            log.debug('translated names for the letter skipped', exc_info=True)
    # v1.67.26: the text HR typed (purpose – the whole body of a general / mail-merge letter) may use the placeholders too
    # ("Dear {employee_name}, …", "{designation}") – filled once with the employee's values (a placeholder never fills itself)
    if '{' in (v.get('purpose') or ''):
        v['purpose'] = re.sub(r'\{(\w+)\}', lambda m: str(v.get(m.group(1), m.group(0))) if m.group(1) != 'purpose' else m.group(0), v['purpose'])
    return v


def company():
    t = getattr(connection, 'tenant', None)
    if getattr(t, 'name', None) and getattr(t, 'schema_name', None) == connection.schema_name:
        return t
    try:
        from django_tenants.utils import get_tenant_model
        return get_tenant_model().objects.filter(schema_name=connection.schema_name).first()  # shared table, visible from the tenant
    except Exception:
        return None


def company_name():
    return getattr(company(), 'name', '') or ''


def fill(text, vals):
    # v1.106.9 {{name}} (the usual mail-merge way – also in the sample letter template) as well as {name}: before, {{employee_name}}
    # became "{Heba Abdelrahman}"
    # v1.106.16 (QA 8/16): a merge field of the list with no value here (the increment figures outside a compensation cycle) prints
    # as nothing, not as "{old_basic}"; a name that is not a merge field stays as typed (templates with one cannot be saved)
    known = {k for k, _ in PLACEHOLDERS}
    # v1.107.14 (manual QA): an empty value left a hole in the sentence – "holder of passport number , is employed" (HR chose "Issue
    # anyway" with the passport missing). An empty known value prints "–", as the table of the same letter does.
    def _val(m):
        k = m.group(1) or m.group(2)
        if k not in vals:
            return '' if k in known else m.group(0)
        s = str(vals.get(k) if vals.get(k) is not None else '')
        return s if (s.strip() or k == 'title') else '–'   # Mr. / Ms. simply left out when the gender is not known
    return re.sub(r'\{\{\s*(\w+)\s*\}\}|\{(\w+)\}', _val, text or '')


# ------------------------------------------------------------------------------------------------ PDF
_FONT = None


def _font():
    global _FONT
    if _FONT is not None:
        return _FONT
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for path, bold in (('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'),):
        if os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont('EssSans', path))
                pdfmetrics.registerFont(TTFont('EssSans-Bold', bold if os.path.exists(bold) else path))
                _FONT = ('EssSans', 'EssSans-Bold')
                return _FONT
            except Exception:
                log.debug('font registration failed', exc_info=True)
    _FONT = ('Helvetica', 'Helvetica-Bold')
    return _FONT


def _wrap(text, font, size, width, rtl):
    from reportlab.pdfbase.pdfmetrics import stringWidth
    lines = []
    for para in text.split('\n'):
        if not para.strip():
            lines.append('')
            continue
        words, cur = para.split(' '), ''
        for w in words:
            t = (cur + ' ' + w).strip()
            meas = visual_line(t) if rtl else t
            if stringWidth(meas, font, size) <= width or not cur:
                cur = t
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines


def _logo_path(emp):
    for obj, attr in ((emp.emp_branch_id if emp.emp_branch_id_id else None, 'branch_logo'), (company(), 'logo')):
        f = getattr(obj, attr, None) if obj is not None else None
        try:
            if f and f.name and os.path.exists(f.path):
                return f.path
        except Exception:
            continue
    return None


def render_pdf(emp, lr, tpl, vals):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas
    font, bold = _font()
    rtl = lr.language == 'ar'
    shaper = visual_line
    if rtl:  # v1.15.0: embedded Noto Naskh Arabic + arabic-reshaper / python-bidi (Translations.pdf); English letters unchanged
        try:
            from Translations.pdf import fonts as _ar_fonts, shape as _ar_shape
            font, bold = _ar_fonts()
            shaper = _ar_shape
        except Exception:
            log.debug('Arabic letter font not available', exc_info=True)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    left, right = 20 * mm, W - 20 * mm
    c.setTitle(f'{TYPE_LABEL.get(lr.letter_type, "Letter")} {lr.reference_no}')

    def txt(x, y, s, f=font, size=10.5, align='left'):
        s = shaper(s) if (rtl or has_arabic(s)) else s
        c.setFont(f, size)
        if align == 'right':
            c.drawRightString(x, y, s)
        elif align == 'center':
            c.drawCentredString(x, y, s)
        else:
            c.drawString(x, y, s)

    # letterhead
    y = H - 22 * mm
    logo = _logo_path(emp)
    if logo:
        try:
            c.drawImage(logo, left, y - 10 * mm, width=28 * mm, height=16 * mm, preserveAspectRatio=True, mask='auto')
        except Exception:
            logo = None
    br = emp.emp_branch_id if emp.emp_branch_id_id else None
    txt(right, y, vals['company_name'] or 'Company', bold, 15, 'right')
    lines = [x for x in [getattr(br, 'branch_name', ''), (getattr(br, 'branch_address', '') or '').replace('\n', ', '),
                         ' · '.join(x for x in [getattr(br, 'br_branch_nmbr_1', ''), getattr(br, 'br_branch_mail', '')] if x)] if x]
    yy = y - 5 * mm
    for ln in lines:
        txt(right, yy, ln[:110], font, 8.5, 'right')
        yy -= 4 * mm
    c.setStrokeColorRGB(0.12, 0.35, 0.6)
    c.setLineWidth(1.2)
    c.line(left, yy - 1 * mm, right, yy - 1 * mm)
    y = yy - 9 * mm
    # reference and date
    ref = f'Ref: {lr.reference_no}' if not rtl else f'المرجع: {lr.reference_no}'
    dt = f'Date: {_zt_today():%d/%m/%Y}' if not rtl else f'التاريخ: {_zt_today():%d/%m/%Y}'
    if rtl:
        txt(right, y, ref, font, 9.5, 'right')
        txt(left, y, dt, font, 9.5)
    else:
        txt(left, y, ref, font, 9.5)
        txt(right, y, dt, font, 9.5, 'right')
    y -= 12 * mm
    # addressee and title
    to = vals['addressee']
    if rtl:
        txt(right, y, f'إلى: {to}' if not to.startswith('إلى') else to, bold, 11, 'right')
    else:
        txt(left, y, f'To: {to}', bold, 11)
    y -= 12 * mm
    txt(W / 2, y, fill(tpl.title, vals), bold, 14, 'center')
    y -= 12 * mm
    body = fill(tpl.body, vals)
    for ln in _wrap(body, font, 10.5, right - left, rtl):
        if y < 45 * mm:
            c.showPage()
            y = H - 25 * mm
        if ln:
            txt(right if rtl else left, y, ln, font, 10.5, 'right' if rtl else 'left')
        y -= 6 * mm
    # signature
    y -= 10 * mm
    sx, al = (right, 'right') if rtl else (left, 'left')
    txt(sx, y, 'مع التحية،' if rtl else 'Yours faithfully,', font, 10.5, al)
    y -= 16 * mm
    if tpl.signatory_name:
        txt(sx, y, tpl.signatory_name, bold, 10.5, al)
        y -= 5 * mm
    txt(sx, y, tpl.signatory_title or ('الموارد البشرية' if rtl else 'Human Resources'), font, 10, al)
    txt(sx, y - 5 * mm, vals['company_name'], font, 10, al)
    # footer: verification
    c.setStrokeColorRGB(0.8, 0.8, 0.8)
    c.setLineWidth(0.6)
    c.line(left, 22 * mm, right, 22 * mm)
    foot = f'Verification code: {lr.verification_code}  ·  Reference: {lr.reference_no}  ·  Verify with HR or in ZEO Books → Self service → Verify a letter.'
    if rtl:  # v1.15.0: the verification line in the letter's language
        try:
            from Translations.i18n import tr
            foot = tr('Verification code: {0}  ·  Reference: {1}  ·  Verify with HR or in ZEO Books → Self service → Verify a letter.',
                      lr.verification_code, lr.reference_no, lang=lr.language)
        except Exception:
            pass
        txt(right, 17 * mm, foot, font, 7.5, 'right')
    else:
        c.setFont(font, 7.5)
        c.drawString(left, 17 * mm, foot)
    if tpl.footer:
        txt(left, 13 * mm, fill(tpl.footer, vals)[:150], font, 7.5)
    c.showPage()
    c.save()
    return buf.getvalue()


def new_reference():
    year = timezone.now().year
    base = f'HRL-{year}-'
    # v1.106.9 (ESS check): the last reference was taken by the newest request (-id), not the highest number – letters approved
    # out of order (request 3, then 2, then 1) gave request 1 the same reference as request 2 (HRL-2026-00002 twice)
    n = 0
    for ref in LetterRequest.objects.filter(reference_no__startswith=base).values_list('reference_no', flat=True):
        try:
            n = max(n, int(ref.rsplit('-', 1)[1]))
        except (ValueError, IndexError):
            continue
    n += 1
    while LetterRequest.objects.filter(reference_no=f'{base}{n:05d}').exists():
        n += 1
    return f'{base}{n:05d}'


def new_code():
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return ''.join(secrets.choice(alphabet) for _ in range(10))


def validate_request(data):
    t = data.get('letter_type')
    if t not in TYPE_LABEL:
        raise ValidationError({'letter_type': _tr('Choose the type of letter.')})
    lang = data.get('language') or 'en'
    if lang not in ('en', 'ar'):
        raise ValidationError({'language': _tr('Choose English or Arabic.')})
    missing = [k for k in NEEDS.get(t, ()) if not data.get(k)]
    if missing:
        labels = {'bank_name': 'the bank', 'destination': 'the destination', 'travel_from': 'the travel start date', 'travel_to': 'the return date'}
        raise ValidationError({k: f'Enter {labels.get(k, k)} for this letter.' for k in missing})
    if data.get('travel_from') and data.get('travel_to') and str(data['travel_to']) < str(data['travel_from']):
        raise ValidationError({'travel_to': _tr('The return date cannot be before the travel date.')})
    return t, lang


MUST_HAVE = {   # v1.106.9 (ESS check) details a letter is not issued without unless HR says "Issue anyway"
    'passport_no': 'passport number', 'designation': 'designation', 'joining_date': 'joining date', 'nationality': 'nationality',
    'department': 'department', 'emirates_id': 'Emirates ID', 'iban': 'IBAN of the salary account', 'account_number': 'salary account number',
}


def missing_values(emp, lr, tpl=None):
    """The details used by the letter's text that are empty for this employee (a salary certificate printed
    "holder of passport number , is employed …" when no passport was recorded)."""
    tpl = tpl or template_for(lr.letter_type, lr.language, lr.branch_id or emp.emp_branch_id_id)
    if tpl is None:
        return []
    used = set(re.findall(r'\{(\w+)\}', (tpl.title or '') + (tpl.body or '')))
    vals = values(emp, lr)
    out = [_tr(label) for k, label in MUST_HAVE.items() if k in used and not str(vals.get(k) or '').strip()]
    if used & {'basic_salary', 'gross_salary', 'net_salary'} and not P.salary_figures(emp)['gross']:
        out.append(_tr('salary (no salary structure – the letter would show 0.00)'))
    return out


def issue(lr, user, note='', force=True):
    """Generate the PDF and mark the letter issued. force=False: refused (code missing_values) while a detail the text uses is empty."""
    emp = M('EmpManagement', 'emp_master').objects.select_related('emp_branch_id', 'emp_desgntn_id', 'emp_dept_id', 'emp_nationality').get(pk=lr.employee_id)
    tpl = template_for(lr.letter_type, lr.language, lr.branch_id)
    if tpl is None:
        raise ValidationError({'template': _tr('There is no active template for this letter type and language – add one in Letter templates.')})
    if not force:
        miss = missing_values(emp, lr, tpl)
        if miss:
            raise ValidationError({'missing_values': _tr('Not recorded for {0}: {1}. The letter would print these blank – add them to the '
                                                         'employee\'s profile first, or choose "Issue anyway".', P.person(emp), ', '.join(miss))})
    if not lr.reference_no:
        # v1.107.10 (G6): the letter keeps the number it had while waiting (HL-DXB-2026-00001) – one number for one letter;
        # a letter without one (issued before numbering, or the numbering switched off) gets the HRL-… reference as before
        lr.reference_no = (getattr(lr, 'number', '') or '').strip() or new_reference()
    if not lr.verification_code:
        lr.verification_code = new_code()
    vals = values(emp, lr)
    vals.update({k: v for k, v in (getattr(lr, '_extra', None) or {}).items()})   # v1.67.26 mail merge / increment values
    pdf = None
    try:   # v1.62.0 print – the layout of the company's default print template; the wording of the letter template fills the body
        from PrintTemplates.hooks import letter_pdf
        pdf = letter_pdf(emp, lr, tpl, vals)
    except ImportError:
        pass
    pdf = pdf or render_pdf(emp, lr, tpl, vals)
    lr.body_snapshot = fill(tpl.body, vals)
    lr.template_id, lr.template_version = tpl.pk, snapshot(tpl).version   # v1.61.0 which wording was used
    lr.pdf.save(f'{lr.reference_no}-{lr.verification_code}.pdf', ContentFile(pdf), save=False)
    lr.status, lr.decided_by_id, lr.decided_at, lr.decision_note = 'issued', getattr(user, 'pk', None), timezone.now(), (note or '')[:500]
    lr.save()
    return lr


# ------------------------------------------------------------------ v1.61.0 template versions
def snapshot(tpl, user_id=None, note=''):
    """The version row of the template's current wording – a new version when the wording changed since the last one."""
    from .models import LetterTemplateVersion, TEMPLATE_VERSIONED
    last = tpl.versions.order_by('-version').first()
    if last is not None and all(getattr(last, f) == getattr(tpl, f) for f in TEMPLATE_VERSIONED):
        return last
    n = (last.version if last else 0) + 1
    v = LetterTemplateVersion.objects.create(template=tpl, version=n, saved_by_id=user_id or tpl.updated_by_id, note=(note or '')[:300],
                                             **{f: getattr(tpl, f) for f in TEMPLATE_VERSIONED})
    type(tpl).objects.filter(pk=tpl.pk).update(version=n)
    tpl.version = n
    return v
