"""v1.80.3 (#214) – Ask ZEO's vocabulary, offline (no AI connection).

Before a question is read:
1. the company's own words are applied (Ask ZEO › Vocabulary): "hra" means "housing", "staff" means "employees", a spelling the
   company uses ("accomodation" → "accommodation");
2. misspelt English words are corrected against the words Ask ZEO knows – its own question words, the company's departments,
   branches, salary components, leave types and employee names (so a name is never "corrected" into another word).
understand(question) → (the question to read, [{'from', 'to'}]) – the corrections are shown with the answer ("Read as: …").
formula_words() gives the formula words for the formula writer (PayrollPlus.formula_ask).
QUESTIONS – what can be asked per app without AI (Ask ZEO › What can I ask); each one is answered by the rules (tested).
"""
import difflib
import re
import time

from django.apps import apps
from django.db import connection

M = apps.get_model

# the words of the questions Ask ZEO answers (from its rules and synonyms) – a misspelt word is corrected towards these
BASE = set("""
leave leaves balance balances annual sick unpaid maternity payslip payslips salary salaries net gross pay payroll run runs approve approval approvals
approved pending rejected employee employees staff department departments branch branches designation designations category categories manager managers
document documents passport passports visa visas emirates expire expiring expired expiry renewal labour card contract contracts gratuity settlement
end service overtime attendance absent absence absences late early punch punches loan loans advance advances ticket tickets air report reports
explain show list total totals count number average sum which who whose what when where why how many much month months year years week weeks today
yesterday tomorrow last next this previous current by per for from between with without missing duplicate duplicates quality data check ready readiness
setup live certificate letter request requests template upload import workbook guide steps help open closed overdue due priority status
customer customers lead leads opportunity opportunities deal deals pipeline quotation quotations invoice invoices follow followups enquiries
project projects task tasks milestone milestones timesheet timesheets hours budget cost costs
tenant tenants lease leases rent rents unit units building buildings occupancy vacant cheque cheques
work order orders preventive maintenance plan plans asset assets depreciation location locations warranty
incident incidents permit permits risk risks inspection inspections safety observation observations training trainings
stock item items product products warehouse purchase purchases supplier suppliers sales order receipt receipts payment payments account accounts
journal ledger expense expenses vat
explain breakdown difference changed lower higher increase decrease waiting attention action
new add create make delete remove change update assign transfer joiner joiners leaver leavers resign resignation probation
trial sheet profit loss bank cash position ledger receivable receivables payable payables ageing aging budget actual statement statements
sold selling revenue salesperson delivered deliver invoiced quote quotes conversion purchased received billed bills performance
stock warehouses reorder level moves movement movements lots lot batch expiry abc valuation production produced manufacturing material materials
shortage shortages centre center load variance variances grievance grievances notice warning warnings disciplinary letters
""".split())   # v1.80.4 (#219) + Accounting, Sales, Purchase, Inventory, Manufacturing and People words (never "corrected")
MIN_LEN = 4
_CACHE = {}
_ENGLISH = None


def english():
    """every English word of ZEO's own screens and messages (the term list of the language packs) – a real word is never
    "corrected" (joined, comers …)"""
    global _ENGLISH
    if _ENGLISH is None:
        import json
        import os
        from django.conf import settings
        words = set()
        try:
            with open(os.path.join(settings.BASE_DIR, 'i18n', 'packs', 'ar.json'), encoding='utf-8') as f:
                for k in json.load(f).get('terms', {}):
                    words.update(re.findall(r'[a-z]+', k.lower()))
        except Exception:   # noqa: BLE001
            pass
        _ENGLISH = words
    return _ENGLISH


def _real(lw, known):
    """a word as typed: known, or a known word with an ending (joined → join, comers → come, applying → apply)"""
    if lw in known or lw in english():
        return True
    for end, add in (('ies', 'y'), ('ied', 'y'), ('ing', ''), ('ing', 'e'), ('ers', ''), ('ers', 'e'), ('er', ''), ('er', 'e'), ('ed', ''), ('ed', 'e'),
                     ('es', ''), ('s', ''), ('ly', ''), ('ment', ''), ('ness', ''),
                     # v1.106.13: productive → product, creative → create, productivity → productive, personal → person
                     ('ive', ''), ('ive', 'e'), ('ivity', 'ive'), ('ity', ''), ('ity', 'e'), ('al', ''), ('ful', ''), ('less', ''),
                     ('able', ''), ('able', 'e'), ('ation', 'e'), ('ation', '')):
        if lw.endswith(end) and len(lw) - len(end) >= 3:
            root = lw[:-len(end)] + add
            if root in known or root in english():
                return True
    return False


def _schema():
    return getattr(connection, 'schema_name', '') or 'public'


def _company():
    """(synonyms {phrase: means}, spellings {phrase: means}, formula {phrase: means}, known words) – read once a minute"""
    key = _schema()
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    syn, spell, fx = {}, {}, {}
    try:
        for w in M('AskZeo', 'CompanyWord').objects.filter(active=True):
            {'synonym': syn, 'spelling': spell, 'formula': fx}.get(w.kind, syn)[w.phrase.strip().lower()] = w.means.strip()
    except Exception:   # noqa: BLE001 – table not there yet
        pass
    known = set(BASE)
    targets = set(BASE)   # what a misspelt word may become: question words, the company's own words and the words of its setup
    for label, fields in (('OrganisationManager.dept_master', ('dept_name',)), ('OrganisationManager.brnch_mstr', ('branch_name',)),
                          ('OrganisationManager.desgntn_master', ('desgntn_job_title',)), ('OrganisationManager.ctgry_master', ('ctgry_title',)),
                          ('PayrollManagement.SalaryComponent', ('name', 'code')), ('calendars.leave_type', ('name',)),
                          ('EmpManagement.emp_master', ('emp_first_name', 'emp_last_name'))):
        try:
            for row in M(*label.split('.')).objects.values_list(*fields)[:20000]:
                for v in row:
                    ws = re.findall(r'[a-z]+', str(v or '').lower())
                    known.update(ws)
                    if not label.startswith('EmpManagement'):   # names are kept as typed, never a target
                        targets.update(w for w in ws if len(w) >= MIN_LEN)
        except Exception:   # noqa: BLE001
            continue
    for d in (syn, spell, fx):
        for k, v in d.items():
            ws = re.findall(r'[a-z]+', f'{k} {v}'.lower())
            known.update(ws); targets.update(ws)
    try:
        from .words import EN
        for k, v in EN.items():
            ws = re.findall(r'[a-z]+', f'{k} {v}')
            known.update(ws); targets.update(ws)
    except Exception:   # noqa: BLE001
        pass
    out = (syn, spell, fx, known, sorted(targets))
    if len(_CACHE) > 300:
        _CACHE.clear()
    _CACHE[key] = (time.time(), out)
    return out


def forget():
    _CACHE.pop(_schema(), None)


def _sub(text, phrase, means):
    return re.sub(r'(?<![\w])' + re.escape(phrase) + r'(?![\w])', means, text, flags=re.I)


def understand(question, spelling=True):
    """(the question with the company's words and spelling corrections, [{'from', 'to', 'kind'}]); spelling=False: the company's own
    words only (v1.106.13 – the text sent to the company's AI: it understands any English; a guess changed "productive" to "product")"""
    syn, spell, _fx, known, vocab = _company()
    q = question or ''
    fixes = []
    for d, kind in ((spell, 'company spelling'), (syn, 'company word')):
        for phrase in sorted(d, key=len, reverse=True):
            if re.search(r'(?<![\w])' + re.escape(phrase) + r'(?![\w])', q, flags=re.I):
                q = _sub(q, phrase, d[phrase])
                fixes.append({'from': phrase, 'to': d[phrase], 'kind': kind})
    def fix(m):
        w = m.group(0)
        lw = w.lower()
        if len(lw) < MIN_LEN or not lw.isalpha() or _real(lw, known):
            return w
        best = difflib.get_close_matches(lw, vocab, n=1, cutoff=0.82 if len(lw) <= 5 else 0.78)
        if not best:
            return w
        fixes.append({'from': lw, 'to': best[0], 'kind': 'spelling'})
        return best[0]
    if spelling:
        q = re.sub(r'[A-Za-z]+', fix, q)
    return q, fixes


def formula_words():
    return dict(_company()[2])


# ------------------------------------------------------------------ what can be asked per app (no AI)
QUESTIONS = [
    ('HR', 'hrms', ['How many employees are there by department?', 'Who joined this month?', 'Whose documents expire in the next 30 days?',
                    'Which passports expire this month?', 'Show employees on probation', 'Check data quality', 'Am I ready to go live?',
                    'How do I add a new employee?', 'I need a salary certificate', 'What is waiting for me?']),
    ('Leave and attendance', 'hrms', ['What is my leave balance?', 'Explain my leave balance', 'Pending leave requests', 'Who is on leave today?',
                                      'Late comers this month', 'Absent days this month by department', 'How do I apply for leave?']),
    ('Payroll', 'payroll', ['Explain my last payslip', 'Total net pay by department for last month', 'Check the payroll before approval', 'Run payroll',
                            'Which employees have no basic salary?', 'Show the payroll categories', 'Explain the gratuity of E0002',
                            'Overtime hours by department this month', 'Loans outstanding', 'How do I create the WPS file?']),
    ('CRM', 'crm', ['Is CRM ready?', 'My leads', 'Open opportunities by stage', 'My follow-ups']),
    ('Projects and support', 'projects', ['Which tickets are open, by priority?', 'My tickets', 'Overdue tasks', 'Is the projects app ready?']),
    ('Property', 'property', ['Occupancy by building', 'Leases expiring next month', 'Is property ready?']),
    ('Maintenance', 'maintenance', ['Open work orders', 'My work orders', 'Is maintenance ready?']),
    ('Assets', 'assets', ['Assets by location', 'Is asset management ready?']),
    ('Health and safety', 'hse', ['Open incidents', 'Is HSE ready?']),
    # v1.80.4 (#219) the ERP apps and People – each answered from its report or setup check (tested)
    ('Accounting', 'accounting', ['Trial balance', 'Profit and loss this month', 'Profit and loss by month', 'Profit and loss against last year', 'Balance sheet',
                                  'Bank balance', 'Receivables over 90 days', 'Supplier ageing', 'VAT payable this quarter', 'Budget against actual',
                                  'Customer statement', 'Is accounting ready?']),
    ('Sales', 'sales', ['Sales this month by customer', 'Sales by item this year', 'Sales by salesperson this month', 'Sales by month', 'Unpaid invoices',
                        'Sales orders to deliver', 'Delivered, not invoiced', 'Quotation conversion', 'Is sales ready?']),
    ('Purchase', 'purchase', ['Purchases this month by supplier', 'Purchases by item this year', 'Open purchase orders to receive', 'Received, not billed',
                              'Bills due this week', 'Supplier performance', 'Is purchase ready?']),
    ('Inventory', 'inventory', ['Stock value by warehouse', 'Items below reorder level', 'Stock moves this month', 'Stock ageing', 'ABC analysis of items',
                                'Lots and expiry', 'Is inventory ready?']),
    ('Manufacturing', 'manufacturing', ['Production this month', 'Open production orders', 'Material shortages', 'Work centre load', 'Production variances',
                                        'Quality alerts this month', 'Component allocation', 'Machine reliability', 'Planned against attendance',
                                        'Is manufacturing ready?']),
    # v1.101.0 Garage, POS and Job Costing
    ('Garage', 'garage', ['Job queue', 'Job profitability', 'Technician productivity', 'Service reminders due', 'Is garage ready?']),
    ('POS', 'pos', ['POS sales by day', 'POS sales by cashier', 'POS payment mix', 'POS Z reports and cash', 'POS voids, no-sales and approvals', 'Is POS ready?']),
    ('Job Costing', 'jobcosting', ['Job cost and profit', 'Budget against actual by job', 'Work package profitability', 'Estimated against actual',
                                   'Is job costing ready?']),
    ('People', 'people', ['Open grievances', 'Pending HR letters', 'Who is on notice?', 'How many warnings issued this year?', 'How do I issue a warning letter?',
                          'Benefits cost by plan']),
]


def catalogue(active=None):
    """[{app, key, questions:[…]}] of the apps switched on (all when active is None)"""
    return [{'app': a, 'key': k, 'questions': qs} for a, k, qs in QUESTIONS if active is None or active(k)]
