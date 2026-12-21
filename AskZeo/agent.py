"""Ask ZEO 1.81.0 (#220, stage 1) – the AI agent: the user types what they want done (or uploads a file) and the agent prepares it
as a DRAFT; the user checks the preview card and confirms; only then is anything booked, posted or paid.

How it works
* The company's own AI (AskZeo/ai.py, Settings › AI settings) reads the prompt and calls the tools below. Without the AI the agent
  is off and Ask ZEO keeps its answers without it.
* Look-up tools (accounts, suppliers, customers, bank and cash, taxes, open documents, an uploaded bill) give the AI the ids it
  may use. A draft tool takes ONLY ids a look-up gave in this prompt – the agent cannot invent an account or a supplier; when a
  look-up is unsure it says so and the agent asks the user.
* A draft tool checks the user's rights (the screen's own roles AND the agent permissions of Settings › Ask ZEO › Agent), then
  stores a preview (changes.preview). Nothing is created in the books until Confirm. Confirm runs the screen's own API steps as the
  user (numbering, VAT, periods, balance check, posting) in one transaction: if one step is refused, nothing stays.
* Money (payments, receipts, journal entries, expenses paid from the bank or cash) above the user's limit goes to approval: a company administrator, or a user whose
  own limit covers the amount, approves it in Settings › Ask ZEO › Agent.
* Every prompt, tool call, draft, confirmation, approval, rejection and undo is in the agent log (AgentLog) with the user, time,
  screen and record.

Stage 1: expenses, journal entries, supplier bills (also from an uploaded PDF), payments to suppliers, receipts from customers.
"""
import json
import logging
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils import timezone

from Translations.i18n import tr

from . import changes
from .models import DEFAULT_MONEY_LIMIT, AgentLog, AgentPermission, Change

log = logging.getLogger(__name__)
MAX_ROUNDS = 10
D0 = Decimal('0')
RIGHT_KEYS = ('use_agent', 'create_drafts', 'confirm', 'money', 'send', 'download', 'uploads')
LEDGER = '/zeo-ledger/api/r/'


# ------------------------------------------------------------------ rights
def is_company_admin(request, c=None):
    from . import scope as S
    c = c or S.ctx(request)
    if c.admin:
        return True
    try:
        from ZeoApps.adminbranches import every_branch
        return bool(every_branch(request.user))
    except Exception:   # noqa: BLE001
        return False


def _user_groups(user):
    try:
        from tenant_users.tenants.models import UserTenantPermissions
        utp = UserTenantPermissions.objects.filter(profile=user).first()
        return list(utp.groups.all()) if utp else []
    except Exception:   # noqa: BLE001
        return []


def rights(request, user=None, c=None):
    """What the agent may do for this user: {use_agent, create_drafts, confirm, money, send, download, uploads, money_limit, source}.
    The user's own row wins; else the rows of the user's roles together (any switch on, the highest limit); else company
    administrators get every switch with the default limit; else nothing."""
    user = user or request.user
    row = AgentPermission.objects.filter(user=user).first()
    if row:
        out = {k: getattr(row, k) for k in RIGHT_KEYS}
        out.update(money_limit=row.money_limit, source='user')
        return out
    gs = _user_groups(user)
    rows = list(AgentPermission.objects.filter(group__in=gs)) if gs else []
    if rows:
        out = {k: any(getattr(r, k) for r in rows) for k in RIGHT_KEYS}
        lims = [r.money_limit for r in rows if r.money]
        out['money_limit'] = None if any(x is None for x in lims) else (max(lims) if lims else Decimal(DEFAULT_MONEY_LIMIT))
        out['source'] = 'role'
        return out
    if user == request.user and is_company_admin(request, c):
        return {**{k: True for k in RIGHT_KEYS}, 'money_limit': Decimal(DEFAULT_MONEY_LIMIT), 'source': 'admin'}
    return {**{k: False for k in RIGHT_KEYS}, 'money_limit': Decimal(0), 'source': 'none'}


def rights_json(r, lang=None):
    lim = r.get('money_limit')
    return {**{k: bool(r.get(k)) for k in RIGHT_KEYS}, 'money_limit': None if lim is None else float(lim), 'source': r.get('source'),
            'source_label': tr({'user': 'Set for this user', 'role': 'From the user\'s role', 'admin': 'Company administrator (default)',
                                'none': 'Not switched on'}.get(r.get('source'), ''), lang=lang)}


# ------------------------------------------------------------------ the log
def note(request, kind, text='', tool='', data=None, change=None, conversation=None, context=None):
    ctx = context or getattr(request, '_zeo_agent_ctx', None) or {}
    if not ctx and change is not None:   # confirm, approve, reject, undo: the screen and record of the prompt that made the draft
        ag = (change.plan or {}).get('agent') or {}
        ctx = {'screen': ag.get('screen', ''), 'record': ag.get('record', '')}
    try:
        return AgentLog.objects.create(user=request.user if getattr(request.user, 'is_authenticated', False) else None, kind=kind, text=str(text)[:4000],
                                       tool=tool[:60], data=_safe(data or {}), change=change, conversation=conversation,
                                       screen=str(ctx.get('screen') or '')[:200], record=str(ctx.get('record') or '')[:80])
    except Exception:   # noqa: BLE001 – the log never stops the work
        log.exception('agent log')
        return None


def _safe(d):
    try:
        return json.loads(json.dumps(d, default=str))
    except Exception:   # noqa: BLE001
        return {}


# ------------------------------------------------------------------ is it a prompt for the agent?
_VERB = (r'(?:please\s+|kindly\s+|can you\s+|could you\s+)?(?:book|post|record|enter|pay|make|receive|register|draft|prepare|raise|create|add|move|'
         r'transfer|reclass(?:ify)?|accrue|settle|quote|confirm|deliver|invoice|download|send|e-?mail|print)\b')   # v1.81.1 Sales and outputs
_NOUN = (r'\b(?:expenses?|journal|entry|bill|bills|supplier|vendor|payment|receipt|petty cash|cash|bank|prepaid|accrual|stationery|rent|fuel|'
         r'utilit(?:y|ies)|invoice from|paid by|paid from|paid in|aed|dhs?|dirhams?|quote|quotation|order|delivery|delivery note|invoice|pdf|it|this|them|'
         r'statement|customer)\b')
_AR_VERB = r'(?:سجل|سجّل|احجز|قيد|قيّد|ادفع|اصرف|سدد|سدّد|استلم|أنشئ|انشئ|اعمل|حول|حوّل|انقل|ارحل|رحّل|أكد|اكد|أكّد|سلم|سلّم|فوتر|نزل|نزّل|حمل|حمّل|أرسل|ارسل|ابعث|اطبع)'
_AR_NOUN = r'(?:مصروف|مصاريف|قيد|يومية|فاتورة|دفعة|سند|قبض|صرف|مورد|المورد|عميل|العميل|نثرية|النثرية|الصندوق|البنك|درهم|إيجار|ايجار|قرطاسية|عرض سعر|عرض السعر|أمر بيع|أمر البيع|أمر شراء|طلب شراء|تسليم|التسليم)'


def wants(question, cq, uploads=()):
    """True when the prompt asks the agent to DO something of stage 1 (book an expense, post a journal, record a bill, pay a
    supplier, record a receipt) – questions about data, how-to questions and the requests Ask ZEO already handles are left alone."""
    q = (cq or question or '').strip().lower()
    raw = (question or '').strip()
    if re.match(r'^(?:how|what|where|why|when|which|who|show|list|is|are|can i|do i|does)\b', q) and not re.match(r'^can you\b', q):
        return False
    if uploads and re.search(r'\b(?:bill|invoice|receipt|expense|quote|quotation|po|purchase order|order)\b|فاتورة|مصروف|إيصال|طلب', q + ' ' + raw):
        return True
    if not re.search(r'\b(?:expenses?|journal|bills?|payments?|receipts?|invoices?|quotations?|quotes?|sales orders?|petty cash)\b', q) and wants_screen(q):
        # v1.107.2 (QA 14): a do-sentence naming a screen of another app ("Create a CRM lead … phone 0501234567", "Add a new work
        # order …", "Log an HSE incident … today") went to the questions – the digits, "today" or the verb "create" sent it there
        return True
    if re.search(_HR_STAYS + r'|\bpayslips?\b|\bcertificates?\b|\bnoc\b', q) and not re.search(
            r'\b(?:expenses?|journal|bills?|supplier|vendor|invoices?|quotations?|quotes?|petty cash|sales order|delivery)\b', q):
        return False   # v1.106.9 (Ask ZEO check) "Download my payslip as PDF", "Make a payment request for my advance" are self-service, not accounting
    if re.search(r'\b(?:totals?|sum|count|how many|by customer|by month|(?:this|last) (?:month|week|year|quarter)|today)\b', q) and not re.search(r'\d', q):
        return False   # v1.81.1 "Invoice total this month", "Quotes this week" are questions about the data
    if re.match(_VERB, q) and (re.search(_NOUN, q) or re.search(r'\d', q)):
        if re.match(r'^(?:create|add|make|raise|prepare|draft)\b', q) and not re.search(
                r'\b(?:expense|journal|entry|bill|payment|receipt|quote|quotation|sales order|delivery|invoice)\b', q):
            if not re.search(_AR_NOUN, raw):   # v1.81.1 an Arabic prompt whose verb the vocabulary turned into English
                return False   # "create a leave request", "add an employee" … stay with Ask ZEO
        return True
    if re.search(r'^\s*' + _AR_VERB, raw) and re.search(_AR_NOUN, raw):
        return True
    if re.match(r'^receipt\s+(?:from|of)\b', q):
        return True
    return wants_screen(q)


_VERB3 = (r'^(?:please\s+|kindly\s+|can you\s+|could you\s+)?(?:open|create|add|make|raise|log|register|record|new|assign|approve|reject|start|'
          r'close|finish|complete|cancel|schedule|book|update|change|set|mark|move|send|submit|reopen|hold|put)\b')
_HR_STAYS = r'\b(?:leave|employee|payslip|payroll|salary|attendance|overtime|loan|advance|air ?ticket|document request|letter)\b'


def wants_screen(q):
    """v1.101.2 (#220 stage 3) a prompt to DO something on a screen of another app: a do-verb and the name of one of its screens
    ("open a work order …", "assign WO-00012 to …", "add a lead …") – HR and payroll requests stay with Ask ZEO's own guided steps"""
    if not re.match(_VERB3, q) or re.search(_HR_STAYS, q):
        return False
    if re.match(r'^(?:please\s+)?open\b', q) and not re.match(r'^(?:please\s+)?open\s+(?:a|an|new|one)\b', q):
        return False   # "Open production orders" asks for the open ones – a question, not "open a new one"
    # v1.107.2 (QA 14) everyday words for a screen's name ("purchase requisition" is the screen "Purchase request")
    q = re.sub(r'\brequisitions?\b', 'request', q)
    q = re.sub(r'\b(?:job orders?|service orders?)\b', 'work order', q)
    try:
        from .agent_apps import _active_apps, _other_screens
        for a in _active_apps():
            for r in a.regs.values():
                for w in {str(r.label).lower(), str(r.plural).lower()}:
                    if len(w) > 3 and re.search(r'\b' + re.escape(w) + r'\b', q):
                        return True
        for _k, m, _r in _other_screens():   # v1.107.2 HSE and Projects screens
            for w in {str(m._meta.verbose_name).lower(), str(m._meta.verbose_name_plural).lower()}:
                if len(w) > 3 and re.search(r'\b' + re.escape(w) + r'\b', q):
                    return True
    except Exception:   # noqa: BLE001
        return False
    return bool(re.search(r'\b[A-Z]{2,4}-\d{3,}\b', q.upper()) and re.match(r'^(?:please\s+)?(?:assign|approve|reject|start|close|finish|complete|cancel|reopen|hold|change|update|set|mark|move)\b', q))


# ------------------------------------------------------------------ helpers
def money(x):
    try:
        return Decimal(str(x)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        raise ToolError(tr('“{0}” is not an amount.', x))


def fmt(x):
    return f'{Decimal(x):,.2f}'


class ToolError(Exception):
    pass


def _date(v):
    from datetime import date as _d
    from zeo.tz import today
    if not v:
        return today()
    try:
        return _d.fromisoformat(str(v)[:10])
    except ValueError:
        raise ToolError(tr('“{0}” is not a date (use YYYY-MM-DD).', v))


def _apps_on():
    try:
        from ZeoApps.services import is_active
        if any(is_active(a) for a in ('accounting', 'sales')):   # v1.81.1 stage 2: Sales too
            return True
    except Exception:   # noqa: BLE001
        pass
    try:   # v1.101.2 (#220 stage 3) any other app with screens
        from .agent_apps import _active_apps
        return bool(_active_apps())
    except Exception:   # noqa: BLE001
        return False


def _ledger_role(request, roles):
    from ZeoLedger.app import app
    return app.any(request, *roles)


# ------------------------------------------------------------------ the tools
TOOL_SPECS = [
    {'name': 'find_accounts', 'description': 'Search the chart of accounts. Give words of the account (e.g. "stationery", "rent", "prepaid") or a code. '
     'Returns the accounts the user may post to with their id. status "unsure" = more than one could be meant: ask the user which one.',
     'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}, 'type': {'type': 'string', 'enum': ['asset', 'liability', 'equity', 'income', 'expense']}},
                      'required': ['query']}},
    {'name': 'find_partners', 'description': 'Search customers and suppliers by name, number, TRN, e-mail or phone. role = supplier or customer. '
     'status "unsure" or "none" = ask the user; never pick one yourself.',
     'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}, 'role': {'type': 'string', 'enum': ['supplier', 'customer']}},
                      'required': ['query', 'role']}},
    {'name': 'list_bank_and_cash', 'description': 'The bank and cash accounts (petty cash, cash, banks) money is paid from or received into, with their id.',
     'input_schema': {'type': 'object', 'properties': {}}},
    {'name': 'list_taxes', 'description': 'The VAT codes of the company with their id and rate. use = purchase (expenses, bills, payments) or sale.',
     'input_schema': {'type': 'object', 'properties': {'use': {'type': 'string', 'enum': ['purchase', 'sale']}}, 'required': ['use']}},
    {'name': 'open_documents', 'description': 'The open (unpaid) bills of a supplier or invoices of a customer, oldest first, with their id and open amount.',
     'input_schema': {'type': 'object', 'properties': {'partner_id': {'type': 'integer'}, 'kind': {'type': 'string', 'enum': ['bill', 'invoice']}},
                      'required': ['partner_id', 'kind']}},
    {'name': 'read_uploaded_sheet', 'description': 'Read the rows of an Excel or CSV file the user uploaded (a list of leads, items, '
     'contacts, assets …): the column names and up to 200 rows. Then find the screen with list_screens and make one draft_record per row '
     '– the user confirms each card.',
     'input_schema': {'type': 'object', 'properties': {'upload_id': {'type': 'integer'}}, 'required': ['upload_id']}},
    {'name': 'read_uploaded_bill', 'description': 'Read a supplier bill or receipt the user uploaded (PDF, photo, Word, Excel): the supplier found, its '
     'number and date, the lines and VAT. Then look up the accounts and taxes and make the bill with draft_supplier_bill.',
     'input_schema': {'type': 'object', 'properties': {'upload_id': {'type': 'integer'}}, 'required': ['upload_id']}},
    {'name': 'draft_expense', 'description': 'Prepare an expense paid at once from petty cash, cash or a bank (no supplier bill). amount = what was paid. '
     'amount_includes_vat true (default) when the amount is the total paid with VAT. tax_id = the purchase VAT code; left out, the account\'s '
     'own VAT code is used, as on the screen; no_vat true only when the user says there is no VAT. '
     'Ids only from the look-up tools. The user confirms the draft on the card.',
     'input_schema': {'type': 'object', 'properties': {'description': {'type': 'string'}, 'amount': {'type': 'number'},
                                                       'amount_includes_vat': {'type': 'boolean'}, 'tax_id': {'type': ['integer', 'null']}, 'no_vat': {'type': 'boolean'},
                                                       'expense_account_id': {'type': 'integer'}, 'paid_from_id': {'type': 'integer', 'description': 'id of list_bank_and_cash'},
                                                       'supplier_id': {'type': ['integer', 'null']}, 'date': {'type': 'string'}, 'reference': {'type': 'string'}},
                      'required': ['description', 'amount', 'expense_account_id', 'paid_from_id']}},
    {'name': 'draft_journal_entry', 'description': 'Prepare a journal entry (e.g. "move 2,000 from rent to prepaid": debit prepaid 2,000, credit rent 2,000). '
     'Every line has an account id from find_accounts and either a debit or a credit. The debits must equal the credits.',
     'input_schema': {'type': 'object', 'properties': {'narration': {'type': 'string'}, 'date': {'type': 'string'}, 'reference': {'type': 'string'},
                                                       'lines': {'type': 'array', 'items': {'type': 'object', 'properties': {
                                                           'account_id': {'type': 'integer'}, 'debit': {'type': 'number'}, 'credit': {'type': 'number'},
                                                           'description': {'type': 'string'}, 'partner_id': {'type': ['integer', 'null']}}, 'required': ['account_id']}}},
                      'required': ['narration', 'lines']}},
    {'name': 'draft_supplier_bill', 'description': 'Prepare a supplier bill: supplier id from find_partners (or read_uploaded_bill), its bill number, date and '
     'lines (description, expense account id, qty, price without VAT, purchase tax id).',
     'input_schema': {'type': 'object', 'properties': {'supplier_id': {'type': 'integer'}, 'supplier_ref': {'type': 'string'}, 'date': {'type': 'string'},
                                                       'due_date': {'type': 'string'}, 'upload_id': {'type': ['integer', 'null']},
                                                       'lines': {'type': 'array', 'items': {'type': 'object', 'properties': {
                                                           'description': {'type': 'string'}, 'account_id': {'type': 'integer'}, 'qty': {'type': 'number'},
                                                           'price': {'type': 'number'}, 'tax_id': {'type': ['integer', 'null']}, 'no_vat': {'type': 'boolean'}},
                                                           'required': ['description', 'account_id', 'price']}}},
                      'required': ['supplier_id', 'lines']}},
    {'name': 'draft_payment', 'description': 'Prepare a payment to a supplier from a bank or cash account. bill_ids (optional) = the bills it pays (from '
     'open_documents); without them it settles the oldest open bills.',
     'input_schema': {'type': 'object', 'properties': {'supplier_id': {'type': 'integer'}, 'amount': {'type': 'number'}, 'paid_from_id': {'type': 'integer'},
                                                       'method': {'type': 'string', 'enum': ['transfer', 'cheque', 'cash', 'card']}, 'cheque_no': {'type': 'string'},
                                                       'date': {'type': 'string'}, 'reference': {'type': 'string'}, 'bill_ids': {'type': 'array', 'items': {'type': 'integer'}}},
                      'required': ['supplier_id', 'amount', 'paid_from_id']}},
    {'name': 'draft_receipt', 'description': 'Prepare a receipt from a customer into a bank or cash account. invoice_ids (optional) = the invoices it pays.',
     'input_schema': {'type': 'object', 'properties': {'customer_id': {'type': 'integer'}, 'amount': {'type': 'number'}, 'received_in_id': {'type': 'integer'},
                                                       'method': {'type': 'string', 'enum': ['transfer', 'cheque', 'cash', 'card']}, 'cheque_no': {'type': 'string'},
                                                       'date': {'type': 'string'}, 'reference': {'type': 'string'}, 'invoice_ids': {'type': 'array', 'items': {'type': 'integer'}}},
                      'required': ['customer_id', 'amount', 'received_in_id']}},
]
DRAFT_TOOLS = {'draft_expense', 'draft_journal_entry', 'draft_supplier_bill', 'draft_payment', 'draft_receipt'}
from .agent_sales import SALES_DRAFTS, SALES_SPECS, SalesTools   # noqa: E402  v1.81.1 (#220 stage 2)
from .agent_apps import APPS_DRAFTS, APPS_SPECS, AppsTools   # noqa: E402  v1.101.2 (#220 stage 3) every other app's screens
TOOL_SPECS = TOOL_SPECS + SALES_SPECS + APPS_SPECS
DRAFT_TOOLS = DRAFT_TOOLS | SALES_DRAFTS | APPS_DRAFTS


class AgentTools(AppsTools, SalesTools):
    def __init__(self, request, c, conv, r, lang, uploads=()):
        self.request, self.c, self.conv, self.r, self.lang = request, c, conv, r, lang
        self.seen = {'account': set(), 'partner': set(), 'journal': set(), 'tax': set(), 'doc': set(), 'upload': {u.pk for u in uploads}}
        self.drafts, self.refused, self.used = [], [], []
        self.outputs = []   # v1.81.1 download cards

    @staticmethod
    def _date(v):
        return _date(v)

    ToolError = ToolError

    def schemas(self):
        return TOOL_SPECS

    def run(self, name, args):
        self.used.append(name)
        fn = getattr(self, 't_' + str(name), None)
        if fn is None:
            return {'error': tr('There is no tool "{0}".', name, lang=self.lang)}
        try:
            out = fn(**(args or {}))
            note(self.request, 'tool', tool=name, text=json.dumps(args, default=str, ensure_ascii=False)[:1500],
                 data={'result': _short(out)}, conversation=self.conv)
            return out
        except (ToolError, changes.Refused) as e:
            msg = str(e)
            kind = 'refused' if name in DRAFT_TOOLS else 'tool'
            if name in DRAFT_TOOLS:
                self.refused.append(msg)
            note(self.request, kind, tool=name, text=msg, data={'args': args}, conversation=self.conv)
            return {'error': msg}
        except TypeError as e:
            return {'error': tr('The tool was called with the wrong fields: {0}', str(e)[:200], lang=self.lang)}

    # ---- checks
    def _need(self, *keys):
        for k in keys:
            if not self.r.get(k):
                label = {'create_drafts': 'Create drafts', 'money': 'Money', 'confirm': 'Confirm / move forward', 'uploads': 'From uploads'}.get(k, k)
                raise ToolError(tr('You do not have the agent permission “{0}”. A company administrator gives it in Settings › Ask ZEO › Agent.',
                                   tr(label, lang=self.lang), lang=self.lang))

    def _screen(self, roles, what):
        if not _ledger_role(self.request, roles):
            raise ToolError(tr('You may not {0} on the Accounting screens, so the agent may not do it for you either.', tr(what, lang=self.lang), lang=self.lang))

    def _id(self, kind, v, label):
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise ToolError(tr('Give the {0} as an id from the look-up.', tr(label, lang=self.lang), lang=self.lang))
        if v not in self.seen.get(kind, ()):   # v1.90.0 fix: an order / item not looked up in this prompt was a crash (KeyError)
            raise ToolError(tr('The {0} {1} was not found by a look-up in this prompt – look it up first (never guess an id).', tr(label, lang=self.lang), v,
                               lang=self.lang))
        return v

    # ---- look-ups
    def t_find_accounts(self, query, type=None):
        from django.db.models import Q
        from ZeoLedger.models import GLAccount
        q = str(query or '').strip()
        qs = GLAccount.objects.filter(is_active=True, is_heading=False)
        if type:
            qs = qs.filter(type=type)
        ws = [w for w in re.findall(r'[\w؀-ۿ]+', q.lower()) if len(w) > 2 and w not in ('the', 'and', 'account', 'expense', 'expenses', 'paid')] or [q.lower()]
        ws += [w[:5] for w in ws if len(w) >= 7 and w[:5] not in ws]   # "prepaid" finds "Prepayments", "stationery" "Stationary"
        exact = list(qs.filter(code__iexact=q)[:1])
        found = exact or list(qs.filter(Q(*[Q(name__icontains=w) | Q(name_ar__icontains=w) | Q(code__istartswith=w) for w in ws], _connector=Q.OR))[:40])
        def score(a):
            n = a.name.lower()
            return sum(1 for w in ws if w in n) + (2 if q.lower() == n else 0)
        found.sort(key=lambda a: (-score(a), a.code))
        found = found[:8]
        for a in found:
            self.seen['account'].add(a.pk)
        top = [a for a in found if score(a) == score(found[0])] if found else []
        status = 'found' if exact or (found and (len(top) == 1)) else ('unsure' if found else 'none')
        return {'status': status, 'accounts': [{'id': a.pk, 'code': a.code, 'name': a.name, 'type': a.type, 'group': a.get_group_display(),
                                                'default_tax_id': a.tax_id} for a in found],
                'hint': '' if status == 'found' else tr('Ask the user which account is meant.', lang=self.lang)}

    def t_find_partners(self, query, role='supplier'):
        from django.db.models import Q
        from ZeoMasters.models import Partner
        from DocCapture.matcher import sim
        q = str(query or '').strip()
        if not q:
            raise ToolError(tr('Give a name to look for.', lang=self.lang))
        qs = Partner.objects.all()
        if hasattr(Partner, 'status'):
            qs = qs.exclude(status='archived')
        ws = [w for w in re.findall(r'[\w؀-ۿ]+', q) if len(w) > 1 and w.lower() not in ('llc', 'l.l.c', 'fze', 'fzco', 'co', 'est', 'the', 'and')]
        cond = Q(number__iexact=q) | Q(tax_id__icontains=q) | Q(email__iexact=q) | Q(name__icontains=q) | Q(legal_name__icontains=q) | Q(arabic_name__icontains=q)
        for w in ws[:4]:
            cond |= Q(name__icontains=w) | Q(legal_name__icontains=w)
        qw = [w.lower() for w in ws] or [q.lower()]

        def score(p):
            base = max(sim(q, p.name), sim(q, p.legal_name or ''), 1.0 if p.number and p.number.lower() == q.lower() else 0)
            nm = f'{p.name} {p.legal_name or ""}'.lower()
            if all(re.search(r'(?<![\w])' + re.escape(w) + r'(?![\w])', nm) for w in qw):   # every word of the query is in the name
                base = max(base, 0.95 + 0.04 * base)
            return min(base, 1.0)
        cands = sorted(((score(p), p) for p in qs.filter(cond)[:200]), key=lambda x: -x[0])[:6]
        from ZeoLedger.models import Document
        rows = []
        for s, p in cands:
            self.seen['partner'].add(p.pk)
            docs = Document.objects.filter(partner=p).order_by().values_list('kind', flat=True).distinct()
            roles_ = set(getattr(p, 'roles', None) or [])
            is_sup = 'supplier' in roles_ or any(k in ('bill', 'debit') for k in docs)
            is_cus = 'customer' in roles_ or any(k in ('invoice', 'credit') for k in docs)
            rows.append({'id': p.pk, 'name': p.name, 'number': p.number, 'trn': getattr(p, 'tax_id', ''), 'score': round(s, 2),
                         'is_supplier': is_sup, 'is_customer': is_cus})
        status = 'none'
        if rows:
            close = [x for x in rows if x['score'] >= rows[0]['score'] - 0.05]
            status = 'found' if rows[0]['score'] >= 0.9 and len(close) == 1 else 'unsure'
        return {'status': status, 'partners': rows,
                'hint': '' if status == 'found' else tr('Ask the user which {0} is meant (or whether to add a new one on the Contacts screen).',
                                                         tr(role, lang=self.lang), lang=self.lang)}

    def t_list_bank_and_cash(self):
        from ZeoLedger.models import Journal
        js = list(Journal.objects.filter(kind__in=('bank', 'cash'), is_active=True).select_related('account'))
        for j in js:
            self.seen['journal'].add(j.pk)
        return {'accounts': [{'id': j.pk, 'code': j.code, 'name': j.name, 'kind': j.kind, 'gl_account': str(j.account) if j.account_id else ''} for j in js]}

    def t_list_taxes(self, use='purchase'):
        from ZeoLedger.models import Tax
        ts = list(Tax.objects.filter(is_active=True, use=use))
        for t in ts:
            self.seen['tax'].add(t.pk)
        return {'taxes': [{'id': t.pk, 'code': t.code, 'name': t.name, 'rate': float(t.rate), 'treatment': t.get_treatment_display()} for t in ts]}

    def t_open_documents(self, partner_id, kind='bill'):
        from ZeoLedger import services as LS
        from ZeoMasters.models import Partner
        pid = self._id('partner', partner_id, 'customer or supplier')
        docs = list(LS.open_docs(Partner.objects.get(pk=pid), sale=(kind == 'invoice'))[:50])
        for d in docs:
            self.seen['doc'].add(d.pk)
        return {'documents': [{'id': d.pk, 'number': d.number, 'date': str(d.date), 'due': str(d.due_date or ''), 'total': float(d.total),
                               'open': float(d.balance)} for d in docs]}

    def t_read_uploaded_sheet(self, upload_id):
        """v1.107.2 (QA 14) the rows of an uploaded sheet, for drafts of records of another app (a preview card each)"""
        self._need('uploads')
        uid = self._id('upload', upload_id, 'uploaded file')
        from .models import Upload
        from .aiwork import _read_table, _shield
        u = Upload.objects.get(pk=uid, user=self.request.user)
        if u.kind != 'spreadsheet':
            raise ToolError(tr('{0} is not an Excel or CSV file.', u.name, lang=self.lang))
        hdr, data = _read_table(u)
        if not hdr or not data:
            raise ToolError(tr('{0} has no rows.', u.name, lang=self.lang))
        sh = _shield(self.c)
        rows = [{h: sh.protect(v, h) for h, v in zip(hdr, r)} for r in data[:200]]
        return {'file': u.name, 'columns': hdr, 'rows': rows, 'rows_in_file': len(data),
                **({'note': tr('Only the first 200 rows are read – load the rest with Settings › Data workbook.', lang=self.lang)} if len(data) > 200 else {})}

    def t_read_uploaded_bill(self, upload_id):
        self._need('uploads')
        uid = self._id('upload', upload_id, 'uploaded file')
        from .models import Upload
        from DocCapture import reader
        from DocCapture.matcher import match_partner
        u = Upload.objects.get(pk=uid, user=self.request.user)
        with u.file.open('rb') as fh:
            data = fh.read()
        text, ex, used, why = reader.read(self.request, 'supplier_bill', u.name, data=data)
        p = match_partner(ex.get('partner') or {}, 'supplier')
        if p.get('id'):
            self.seen['partner'].add(p['id'])
        for o in p.get('options') or []:
            if o.get('id'):
                self.seen['partner'].add(o['id'])
        lines = [{'description': ln.get('description') or ln.get('name') or '', 'qty': ln.get('qty'), 'price': ln.get('price'),
                  'vat': ln.get('vat') or ln.get('tax'), 'total': ln.get('total') or ln.get('amount')} for ln in (ex.get('lines') or [])][:60]
        tot = _totals_in(text)
        return {'supplier': {'status': p.get('status'), 'id': p.get('id'), 'name': p.get('label') or (ex.get('partner') or {}).get('name'),
                             'found_by': p.get('by'), 'options': p.get('options') or []},
                'bill_number': ex.get('reference') or '', 'date': ex.get('date') or '', 'currency': ex.get('currency') or '', 'lines': lines,
                'totals_on_the_bill': tot, 'read_by': used, 'note': why,
                'hint': tr('Match each line to an expense account (find_accounts) and the VAT code (list_taxes); ask the user what is unclear.', lang=self.lang)}

    # ---- drafts
    def _limit(self, amount):
        lim = self.r.get('money_limit')
        return lim is not None and Decimal(amount) > Decimal(lim)

    def _make(self, kind, title, summary, steps, amount=None, money_action=False, posts=True, undo_note='', undoable=True, mail=None):
        over = money_action and amount is not None and self._limit(amount)
        plan = {'api': steps, 'atomic': True, **({'mail': mail} if mail else {}),
                'agent': {'stage': 1, 'kind': kind, 'amount': str(amount) if amount is not None else None, 'money': money_action,
                          'limit': None if self.r.get('money_limit') is None else str(self.r.get('money_limit')), 'over_limit': bool(over),
                          'posts': posts, 'screen': (getattr(self.request, '_zeo_agent_ctx', {}) or {}).get('screen', ''),
                          'record': (getattr(self.request, '_zeo_agent_ctx', {}) or {}).get('record', ''), 'undo_note': undo_note}}
        ch = changes.preview(self.request, self.conv, 'agent_' + kind, title, plan, summary=summary, group='work', undoable=undoable)
        self.drafts.append(ch)
        note(self.request, 'draft', tool='draft_' + kind, text=title, change=ch, conversation=self.conv,
             data={'amount': str(amount) if amount is not None else None, 'over_limit': bool(over)})
        out = {'draft': ch.pk, 'status': 'waiting for the user to confirm on the card', 'title': title}
        if over:
            out['note'] = tr('Above the user\'s limit of {0} AED – on Confirm it goes to approval.', fmt(self.r['money_limit']), lang=self.lang)
        return out

    def t_draft_expense(self, description, amount, expense_account_id, paid_from_id, amount_includes_vat=True, tax_id=None, supplier_id=None,
                        date=None, reference='', no_vat=False):
        from ZeoLedger.models import GLAccount, Journal, Tax
        from ZeoLedger import services as LS
        self._need('create_drafts')
        self._screen(('gl_manager', 'gl_accountant'), 'book an expense')
        acc = GLAccount.objects.get(pk=self._id('account', expense_account_id, 'expense account'))
        if acc.type != 'expense':
            raise ToolError(tr('{0} is not an expense account – choose an expense account.', str(acc), lang=self.lang))
        j = Journal.objects.select_related('account').get(pk=self._id('journal', paid_from_id, 'bank or cash account'))
        if not j.account_id:
            raise ToolError(tr('{0} has no account in the set-up – choose another bank or cash account.', str(j), lang=self.lang))
        amt = money(amount)
        if amt <= 0:
            raise ToolError(tr('The amount must be more than zero.', lang=self.lang))
        t = Tax.objects.get(pk=self._id('tax', tax_id, 'VAT code')) if tax_id else None
        if t is None and not no_vat and acc.tax_id and acc.tax.use == 'purchase' and acc.tax.is_active:
            t = acc.tax   # as on the screen: a line takes the account's own VAT code
        if t and t.use != 'purchase':
            raise ToolError(tr('{0} is a sales VAT code – choose a purchase VAT code.', str(t), lang=self.lang))
        rate = (t.rate if t else D0) / 100
        if t and (amount_includes_vat is None or amount_includes_vat):
            net = (amt / (1 + rate)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            vat, total = amt - net, amt
        else:
            net, vat = amt, (amt * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            total = net + vat
        rec = (t.recoverable if t else Decimal(100)) / 100
        vat_rec = (vat * rec).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        d = _date(date)
        sid = self._id('partner', supplier_id, 'supplier') if supplier_id else None
        narr = description[:200]
        steps = [{'method': 'post', 'path': LEDGER + 'entry/', 'label': tr('Expense entry in {0}', str(j), lang=self.lang),
                  'data': {'journal': j.pk, 'date': str(d), 'reference': (reference or '')[:80], 'narration': narr, **({'partner': sid} if sid else {})},
                  'show': f'{d} · {narr}', 'undo': {'method': 'delete', 'path': LEDGER + 'entry/{id0}/'}}]
        lines = [(acc, net + (vat - vat_rec), D0, narr, t, net, '9' if t else '')]
        if vat_rec:
            va = t.account or LS.account('vat_in')
            lines.append((va, vat_rec, D0, f'VAT {t.rate:g} %', t, None, '9'))
        lines.append((j.account, D0, total, narr, None, None, ''))
        for a, dr, cr, desc, tx, base, box in lines:
            data = {'entry': '{id0}', 'account': a.pk, 'description': desc[:255], 'debit': str(dr), 'credit': str(cr)}
            if tx:
                data.update(tax=tx.pk, vat_box=box)
            if base is not None:
                data['tax_base'] = str(base)
            steps.append({'method': 'post', 'path': LEDGER + 'eline/', 'label': str(a), 'data': data,
                          'show': (tr('debit {0}', fmt(dr), lang=self.lang) if dr else tr('credit {0}', fmt(cr), lang=self.lang))})
        posts = bool(self.r.get('confirm'))
        if posts:
            steps.append({'method': 'post', 'path': LEDGER + 'entry/{id0}/do/post/', 'label': tr('Post the entry', lang=self.lang), 'data': {},
                          'show': tr('numbered and booked', lang=self.lang),
                          'undo': {'method': 'post', 'path': LEDGER + 'entry/{id0}/do/reverse/', 'data': {'note': 'Undone via Ask ZEO'}}})
            steps[0].pop('undo')
        title = tr('Expense: {0} – {1} AED paid from {2}', narr, fmt(total), j.name, lang=self.lang)
        summary = tr('{0}: net {1}, VAT {2} ({3}), total {4}. Debit {5}; credit {6}.', narr, fmt(net), fmt(vat), t.code if t else tr('no VAT', lang=self.lang),
                     fmt(total), str(acc), str(j.account), lang=self.lang)
        if not posts:
            summary += ' ' + tr('Saved as a draft entry for an accountant to post (you do not have the agent permission to post).', lang=self.lang)
        # v1.106.13 (QA 14): an expense paid at once from the bank or cash is a payment – money: above the user's limit it goes to approval
        # (a 7,500 AED expense was booked on Confirm with the agent limit at 5,000)
        return self._make('expense', title, summary, steps, amount=total, money_action=True, posts=posts)

    def t_draft_journal_entry(self, narration, lines, date=None, reference=''):
        from ZeoLedger.models import GLAccount, Journal
        self._need('create_drafts', 'money')
        self._screen(('gl_manager', 'gl_accountant'), 'post a journal entry')
        if not isinstance(lines, list) or len(lines) < 2:
            raise ToolError(tr('A journal entry needs at least two lines.', lang=self.lang))
        rows, dr_t, cr_t = [], D0, D0
        for ln in lines:
            a = GLAccount.objects.get(pk=self._id('account', ln.get('account_id'), 'account'))
            dr, cr = money(ln.get('debit') or 0), money(ln.get('credit') or 0)
            if dr and cr:
                raise ToolError(tr('A line is either a debit or a credit ({0}).', str(a), lang=self.lang))
            if dr < 0 or cr < 0:
                raise ToolError(tr('Amounts are positive – use the other column ({0}).', str(a), lang=self.lang))
            if not dr and not cr:
                raise ToolError(tr('The line of {0} has no amount.', str(a), lang=self.lang))
            pid = self._id('partner', ln.get('partner_id'), 'customer or supplier') if ln.get('partner_id') else None
            if a.control in ('receivable', 'payable') and not pid:
                raise ToolError(tr('{0} is a control account – the line needs the customer or supplier.', str(a), lang=self.lang))
            rows.append((a, dr, cr, (ln.get('description') or narration)[:255], pid))
            dr_t += dr
            cr_t += cr
        if dr_t != cr_t:
            raise ToolError(tr('The entry does not balance: debit {0}, credit {1} (difference {2}). Nothing was prepared.', fmt(dr_t), fmt(cr_t),
                               fmt(dr_t - cr_t), lang=self.lang))
        j = Journal.objects.filter(kind='general', is_active=True).order_by('id').first()
        if j is None:
            raise ToolError(tr('There is no general journal – add one in Accounting › Setup › Journals.', lang=self.lang))
        d = _date(date)
        steps = [{'method': 'post', 'path': LEDGER + 'entry/', 'label': tr('Journal entry in {0}', str(j), lang=self.lang),
                  'data': {'journal': j.pk, 'date': str(d), 'reference': (reference or '')[:80], 'narration': narration[:255]}, 'show': f'{d} · {narration[:120]}'}]
        for a, dr, cr, desc, pid in rows:
            steps.append({'method': 'post', 'path': LEDGER + 'eline/', 'label': str(a),
                          'data': {'entry': '{id0}', 'account': a.pk, 'debit': str(dr), 'credit': str(cr), 'description': desc, **({'partner': pid} if pid else {})},
                          'show': tr('debit {0}', fmt(dr), lang=self.lang) if dr else tr('credit {0}', fmt(cr), lang=self.lang)})
        steps.append({'method': 'post', 'path': LEDGER + 'entry/{id0}/do/post/', 'label': tr('Post the entry', lang=self.lang), 'data': {},
                      'show': tr('numbered and booked', lang=self.lang),
                      'undo': {'method': 'post', 'path': LEDGER + 'entry/{id0}/do/reverse/', 'data': {'note': 'Undone via Ask ZEO'}}})
        title = tr('Journal entry: {0} – {1} AED', narration[:120], fmt(dr_t), lang=self.lang)
        summary = tr('{0} lines, debit {1} = credit {2}.', len(rows), fmt(dr_t), fmt(cr_t), lang=self.lang)
        return self._make('journal', title, summary, steps, amount=dr_t, money_action=True)

    def t_draft_supplier_bill(self, supplier_id, lines, supplier_ref='', date=None, due_date=None, upload_id=None):
        from ZeoLedger.models import Document, GLAccount, Tax
        from ZeoMasters.models import Partner
        self._need('create_drafts')
        if upload_id:
            self._need('uploads')
            self._id('upload', upload_id, 'uploaded file')
        self._screen(('gl_manager', 'gl_accountant', 'gl_ap'), 'enter a supplier bill')
        p = Partner.objects.get(pk=self._id('partner', supplier_id, 'supplier'))
        if supplier_ref and Document.objects.filter(kind='bill', partner=p, supplier_ref=supplier_ref).exclude(status='cancelled').exists():
            raise ToolError(tr('Bill {0} of {1} is already entered.', supplier_ref, p.name, lang=self.lang))
        if not isinstance(lines, list) or not lines:
            raise ToolError(tr('A bill needs at least one line.', lang=self.lang))
        d = _date(date)
        head = {'kind': 'bill', 'partner': p.pk, 'date': str(d), 'supplier_ref': (supplier_ref or '')[:60]}
        if due_date:
            head['due_date'] = str(_date(due_date))
        steps = [{'method': 'post', 'path': LEDGER + 'doc/', 'label': tr('Supplier bill of {0}', p.name, lang=self.lang), 'data': head,
                  'show': f'{d} · {supplier_ref or ""}', 'undo': {'method': 'delete', 'path': LEDGER + 'doc/{id0}/'}}]
        net_t, vat_t = D0, D0
        for ln in lines:
            a = GLAccount.objects.get(pk=self._id('account', ln.get('account_id'), 'account'))
            t = Tax.objects.get(pk=self._id('tax', ln.get('tax_id'), 'VAT code')) if ln.get('tax_id') else None
            if t is None and not ln.get('no_vat') and a.tax_id and a.tax.use == 'purchase' and a.tax.is_active:
                t = a.tax   # the account's own VAT code, as on the screen
            if t and t.use != 'purchase':
                raise ToolError(tr('{0} is a sales VAT code – choose a purchase VAT code.', str(t), lang=self.lang))
            qty = Decimal(str(ln.get('qty') or 1))
            price = Decimal(str(ln.get('price') or 0))
            if price <= 0 or qty <= 0:
                raise ToolError(tr('Each line needs a quantity and a price above zero.', lang=self.lang))
            net = (qty * price).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            vat = (net * (t.rate if t else D0) / 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            net_t, vat_t = net_t + net, vat_t + vat
            steps.append({'method': 'post', 'path': LEDGER + 'dline/', 'label': (ln.get('description') or str(a))[:120],
                          'data': {'doc': '{id0}', 'description': (ln.get('description') or '')[:255], 'account': a.pk, 'qty': str(qty), 'price': str(price),
                                   **({'tax': t.pk} if t else {})},
                          'show': f'{qty.normalize():f} × {price:,.2f} · {a.code} · {t.code if t else tr("no VAT", lang=self.lang)}'})
        posts = bool(self.r.get('confirm'))
        if posts:
            steps.append({'method': 'post', 'path': LEDGER + 'doc/{id0}/do/post/', 'label': tr('Post the bill', lang=self.lang), 'data': {},
                          'show': tr('numbered and booked', lang=self.lang),
                          'undo': {'method': 'post', 'path': LEDGER + 'doc/{id0}/do/cancel/', 'data': {'note': 'Undone via Ask ZEO'}}})
            steps[0].pop('undo')
        title = tr('Supplier bill: {0} {1} – {2} AED', p.name, supplier_ref or '', fmt(net_t + vat_t), lang=self.lang)
        summary = tr('{0} lines, net {1}, VAT {2}, total {3}.', len(lines), fmt(net_t), fmt(vat_t), fmt(net_t + vat_t), lang=self.lang)
        if upload_id:
            summary += ' ' + tr('From the uploaded file.', lang=self.lang)
        if not posts:
            summary += ' ' + tr('Saved as a draft bill for an accountant to post (you do not have the agent permission to post).', lang=self.lang)
        return self._make('bill', title, summary, steps, amount=net_t + vat_t, money_action=False, posts=posts)

    def _pay(self, kind, partner_id, amount, journal_id, method, cheque_no, date, reference, doc_ids):
        from ZeoLedger.models import Document, Journal
        from ZeoMasters.models import Partner
        self._need('money')
        sale = kind == 'receipt'
        self._screen(('gl_manager', 'gl_accountant', 'gl_ar' if sale else 'gl_ap'), 'record a receipt' if sale else 'pay a supplier')
        p = Partner.objects.get(pk=self._id('partner', partner_id, 'customer' if sale else 'supplier'))
        j = Journal.objects.get(pk=self._id('journal', journal_id, 'bank or cash account'))
        if j.kind not in ('bank', 'cash'):
            raise ToolError(tr('{0} is not a bank or cash account.', str(j), lang=self.lang))
        amt = money(amount)
        if amt <= 0:
            raise ToolError(tr('The amount must be more than zero.', lang=self.lang))
        method = method or ('cash' if j.kind == 'cash' else 'transfer')
        if method == 'cheque' and not cheque_no:
            raise ToolError(tr('Give the cheque number.', lang=self.lang))
        d = _date(date)
        head = {'kind': kind, 'partner': p.pk, 'date': str(d), 'journal': j.pk, 'method': method, 'amount': str(amt), 'reference': (reference or '')[:80]}
        if cheque_no:
            head['cheque_no'] = str(cheque_no)[:30]
        steps = [{'method': 'post', 'path': LEDGER + 'payment/', 'label': tr('Receipt from {0}', p.name, lang=self.lang) if sale else tr('Payment to {0}', p.name, lang=self.lang),
                  'data': head, 'show': f'{d} · {fmt(amt)} · {j.name}'}]
        left = amt
        for did in (doc_ids or []):
            doc = Document.objects.get(pk=self._id('doc', did, 'document'))
            if doc.partner_id != p.pk and not _branch_of(doc.partner, p):
                raise ToolError(tr('{0} is not a document of {1}.', doc.number, p.name, lang=self.lang))
            part = min(left, doc.balance)
            if part <= 0:
                continue
            steps.append({'method': 'post', 'path': LEDGER + 'alloc/', 'label': tr('Settles {0}', doc.number, lang=self.lang),
                          'data': {'payment': '{id0}', 'doc': doc.pk, 'amount': str(part)}, 'show': fmt(part)})
            left -= part
        if not doc_ids:
            steps.append({'method': 'post', 'path': LEDGER + 'payment/{id0}/do/auto/', 'label': tr('Settle the oldest open documents', lang=self.lang), 'data': {},
                          'show': ''})
        steps.append({'method': 'post', 'path': LEDGER + 'payment/{id0}/do/post/', 'label': tr('Post', lang=self.lang), 'data': {},
                      'show': tr('numbered and booked', lang=self.lang),
                      'undo': {'method': 'post', 'path': LEDGER + 'payment/{id0}/do/reverse/', 'data': {}}})
        if sale:
            title = tr('Receipt from {0} – {1} AED into {2}', p.name, fmt(amt), j.name, lang=self.lang)
        else:
            title = tr('Payment to {0} – {1} AED from {2}', p.name, fmt(amt), j.name, lang=self.lang)
        summary = tr('{0} on {1}, {2}.', tr({'transfer': 'Bank transfer', 'cheque': 'Cheque', 'cash': 'Cash', 'card': 'Card'}.get(method, method), lang=self.lang),
                     str(d), tr('settles the documents chosen', lang=self.lang) if doc_ids else tr('settles the oldest open documents', lang=self.lang), lang=self.lang)
        return self._make(kind, title, summary, steps, amount=amt, money_action=True)

    def t_draft_payment(self, supplier_id, amount, paid_from_id, method=None, cheque_no='', date=None, reference='', bill_ids=None):
        return self._pay('payment', supplier_id, amount, paid_from_id, method, cheque_no, date, reference, bill_ids)

    def t_draft_receipt(self, customer_id, amount, received_in_id, method=None, cheque_no='', date=None, reference='', invoice_ids=None):
        return self._pay('receipt', customer_id, amount, received_in_id, method, cheque_no, date, reference, invoice_ids)


def _branch_of(child, head):
    return getattr(child, 'parent_id', None) == head.pk


def _short(out):
    if isinstance(out, dict):
        return {k: (v if not isinstance(v, list) else f'{len(v)} rows') for k, v in list(out.items())[:10]}
    return {}


def _totals_in(text):
    out = {}
    for key, pat in (('net', r'(?i)(?:sub\s*total|net amount|total excl\w*(?: vat)?|taxable amount)\s*[:\-]?\s*(?:AED|Dhs?\.?)?\s*([\d,]+\.\d{2})'),
                     ('vat', r'(?i)(?:vat|tax)\s*(?:@?\s*5\s*%)?\s*(?:amount)?\s*[:\-]?\s*(?:AED|Dhs?\.?)?\s*([\d,]+\.\d{2})'),
                     ('total', r'(?i)(?:grand total|total (?:incl\w*(?: vat)?|amount due|payable)|amount due|total)\s*[:\-]?\s*(?:AED|Dhs?\.?)?\s*([\d,]+\.\d{2})')):
        m = re.findall(pat, text or '')
        if m:
            out[key] = m[-1].replace(',', '')
    return out


# ------------------------------------------------------------------ the agent's turn
def system_prompt(request, c, lang, context):
    from zeo.tz import today
    scr = context.get('screen') or ''
    rec = context.get('record') or ''
    return (
        "You are the AI agent of ZEO, the business software of this company. You PREPARE what the user asks as drafts with the tools; the user "
        "checks each draft on its card and confirms it – you never post, pay or send anything yourself.\n"
        f"Today is {today().isoformat()}. Amounts are in AED unless the user says otherwise. The user is on the screen \"{scr}\""
        + (f" with the record \"{rec}\" open – \"this\" / \"it\" means that record" if rec else '') + ".\n"
        "Rules:\n"
        "- Look up every account, supplier, customer, bank / cash account and VAT code with the look-up tools and use only the ids they return.\n"
        "- When a look-up says unsure or none, or the prompt does not say something you need (which account, which supplier, the amount, which "
        "bank), ASK the user in one short question and list the options – never guess.\n"
        "- An expense paid at once (petty cash, cash, card, bank) is draft_expense; a bill to pay later is draft_supplier_bill; paying a supplier is "
        "draft_payment; money from a customer is draft_receipt; moving amounts between accounts is draft_journal_entry.\n"
        "- VAT: in the UAE most expenses carry 5 % VAT; an amount 'paid' is the total with VAT unless the user says 'plus VAT'. Use the purchase "
        "VAT code the account suggests (default_tax_id) or the standard-rated purchase code; no VAT for salaries, rent of residential property, fines, "
        "or when the user says no VAT.\n"
        "- Sales (when switched on): a quotation is draft_quotation (items from find_items, the customer from find_partners role customer); 'confirm this "
        "quote', 'make the delivery', 'invoice it' are order_action on the order (current_record when the user says this / it, else find_orders); "
        "'download the invoice' is download_pdf; 'send it to the customer' is draft_email – the user sees the whole e-mail and confirms.\n"
        "- Other apps (CRM, Property, Maintenance, Asset Management, Inventory, Purchase, Manufacturing, POS, Garage, Job Costing …): find the screen with "
        "list_screens, the records with find_records, the choices of a link field with find_options; then draft_record (a new record), update_record "
        "(fields of a record) or record_action (assign, approve, start, close … – only an action the record lists). Use only their fields and ids.\n"
        "- Other apps (CRM, Property, Maintenance, Asset Management, Inventory, Purchase, Manufacturing, POS, Garage, Job Costing …): find the screen with "
        "list_screens, the records with find_records, the choices of a link field with find_options; then draft_record (a new record), update_record "
        "(fields of a record) or record_action (assign, approve, start, close … – only an action the record lists). Use only their fields and ids.\n"
        "- If a tool refuses (no permission, does not balance, already entered, credit hold), tell the user the reason plainly and do not try around it.\n"
        "- After the drafts are made, say in one or two sentences what is waiting on the card(s) for Confirm. Do not repeat the card.\n"
        "- Call the AI 'AI'. Answer in " + ('Arabic' if lang == 'ar' else 'English') + '.')


def unavailable(request, c, lang):
    """v1.106.9 why the agent cannot work for this user now ('' = it can): Accounting off, the agent not switched on for the user, no AI."""
    from . import ai
    if not _apps_on():
        return tr('The agent prepares accounting work, but Accounting is not switched on in this company.', lang=lang)
    if not rights(request, c=c).get('use_agent'):
        return tr('The AI agent is not switched on for you. A company administrator can switch it on in Settings › Ask ZEO › Agent.', lang=lang)
    if not ai.ready(request):
        return tr("The AI agent needs the company's AI. A company administrator connects it in Settings › AI settings (with the company's own key). "
                  'Until then Ask ZEO answers questions without it, and the work is done on the screens.', lang=lang)
    return ''


def unavailable_links(request, c, lang):
    if not rights(request, c=c).get('use_agent'):
        return [{'label': tr('Settings › Ask ZEO', lang=lang), 'url': '/main-sidebar/settings/ask-zeo'}] if is_company_admin(request, c) else []
    return [{'label': tr('Settings › AI settings', lang=lang), 'url': '/main-sidebar/settings/ai-settings'}] if is_company_admin(request, c) else []


def handle(request, c, conv, question, uploads, lang, context=None):
    """The agent's answer to one prompt."""
    from . import ai
    from .privacy import Shield
    context = {k: str(v)[:200] for k, v in (context or {}).items() if k in ('screen', 'record') and v}
    request._zeo_agent_ctx = context
    r = rights(request, c=c)
    note(request, 'prompt', text=question, conversation=conv, data={'uploads': [u.pk for u in uploads], 'rights': rights_json(r)})
    base = {'intent': 'agent', 'source': 'check'}
    if not _apps_on():
        msg = tr('The agent prepares accounting work, but Accounting is not switched on in this company.', lang=lang)
        note(request, 'refused', text=msg, conversation=conv)
        return {**base, 'text': msg}
    if not r.get('use_agent'):
        msg = tr('The AI agent is not switched on for you. A company administrator can switch it on in Settings › Ask ZEO › Agent.', lang=lang)
        note(request, 'refused', text=msg, conversation=conv)
        return {**base, 'text': msg, 'links': [{'label': tr('Settings › Ask ZEO', lang=lang), 'url': '/main-sidebar/settings/ask-zeo'}]}
    if not ai.ready(request):
        msg = tr("The AI agent needs the company's AI. A company administrator connects it in Settings › AI settings (with the company's own key). "
                 'Until then Ask ZEO answers questions without it, and the work is done on the screens.', lang=lang)
        note(request, 'refused', text=msg, conversation=conv)
        return {**base, 'text': msg, 'links': [{'label': tr('Settings › AI settings', lang=lang), 'url': '/main-sidebar/settings/ai-settings'}]}
    # the agent's tools return accounting amounts (VAT rates, open amounts), never salaries: those must reach the AI to do the work;
    # identity numbers (IBAN, Emirates ID …) and secrets are still hidden, as everywhere in Ask ZEO
    shield = Shield(False, False, None)
    tools = AgentTools(request, c, conv, r, lang, uploads)
    meter = ai.Meter('agent')
    system = system_prompt(request, c, lang, context)
    # v1.106.9 (Ask ZEO check): earlier answers of the conversation (a payslip explained without the AI) keep their salary amounts from the AI
    # when the company keeps salaries from the AI – the agent's own tools only give accounting amounts
    from .models import AskSettings
    keep_pay = AskSettings.get().hide_salary
    msgs = [{'role': m.role, 'content': shield.money_text(shield.text(m.text), force=keep_pay) if m.role == 'assistant' else shield.text(m.text)}
            for m in (conv.messages.order_by('-created_at')[1:7] if conv else []) if m.text][::-1]
    while msgs and msgs[0]['role'] != 'user':
        msgs.pop(0)
    up = ''.join(f'\n[uploaded file id {u.pk}: {u.name}]' for u in uploads)
    msgs.append({'role': 'user', 'content': shield.text(question) + up})
    text = ''
    try:
        for _ in range(MAX_ROUNDS):
            resp = ai.call(request, meter, system, msgs, tools.schemas(), max_tokens=1500, feature='ask')
            blocks = resp.get('content') or []
            uses = [b for b in blocks if b.get('type') == 'tool_use']
            if resp.get('stop_reason') != 'tool_use' or not uses:
                text = ai.text_of(resp)
                break
            msgs.append({'role': 'assistant', 'content': blocks})
            results = []
            for u in uses:
                res = shield.protect(tools.run(u.get('name'), u.get('input') or {}))
                results.append({'type': 'tool_result', 'tool_use_id': u['id'], 'content': json.dumps(res, default=str, ensure_ascii=False)[:40000],
                                **({'is_error': True} if isinstance(res, dict) and res.get('error') else {})})
            msgs.append({'role': 'user', 'content': results})
        else:
            text = tr('This needed too many steps. Ask for one thing at a time.', lang=lang)
    except ai.Unavailable as e:
        meter.save(request.user)
        msg = tr("The company's AI could not be used ({0}). Nothing was prepared.", str(e), lang=lang)
        note(request, 'failed', text=msg, conversation=conv)
        return {**base, 'text': msg, 'mode': 'ai', 'usage_logged': True}
    meter.save(request.user)
    text = shield.restore(text) if hasattr(shield, 'restore') else text
    cards = [dict(changes.card(ch, lang), agent=agent_card(ch, lang)) for ch in tools.drafts] + tools.outputs
    if tools.refused and not tools.drafts and not tools.outputs:   # v1.106.9 the AI must not seem to say a draft is ready when ZEO refused it
        text = ((text + '\n\n') if text else '') + '_' + tr('Nothing was prepared: {0}', ' '.join(dict.fromkeys(tools.refused)), lang=lang) + '_'
    if not tools.drafts and not tools.outputs:
        note(request, 'asked' if ('?' in text or '؟' in text) else 'answer', text=text, conversation=conv)
    out = {**base, 'text': text or (tr('The draft is ready – check it and press Confirm.', lang=lang) if tools.drafts else
                                    tr('The PDF is ready – download it on the card.', lang=lang) if tools.outputs else ''), 'cards': cards,
           'mode': 'ai', 'usage_logged': True}
    return out


def agent_card(ch, lang=None):
    """The agent's part of a change card: approval, posting and undo notes."""
    ag = (ch.plan or {}).get('agent') or {}
    out = {'kind': ag.get('kind'), 'amount': ag.get('amount'), 'over_limit': ag.get('over_limit'), 'limit': ag.get('limit'), 'posts': ag.get('posts', True)}
    notes = []
    if ag.get('over_limit'):
        notes.append(tr('Above your limit of {0} AED: on Confirm it goes to approval – nothing is booked until it is approved.', fmt(ag.get('limit') or 0), lang=lang))
    if ag.get('posts', True) and ag.get('kind') in ('expense', 'journal', 'bill', 'payment', 'receipt'):
        notes.append(tr('On Confirm it is numbered and booked. Undo reverses it with a new entry dated the same day.', lang=lang))
    if ag.get('kind') == 'quotation' and ch.state != 'applied':
        notes.append(tr('On Confirm the quotation is made with its number; Undo deletes it while it is still a quotation.', lang=lang))
    if ag.get('undo_note') and not ch.undoable and ag['undo_note'] != (getattr(ch, 'summary', '') or ''):   # v1.81.1 not twice on the card
        notes.append(ag['undo_note'])
    if ch.state == 'approval':
        notes.append(tr('Waiting for approval by a company administrator or a user whose limit covers it (Settings › Ask ZEO › Agent).', lang=lang))
    if ch.state == 'applied':   # v1.81.1 what the screen answered (a credit hold, a delivery number, the invoice number …)
        for d_ in (ch.result or {}).get('done') or []:
            msg = ((d_ or {}).get('answer') or {}).get('message')
            if msg:
                out['screen_said'] = msg
                notes.append(tr('ZEO: {0}', msg, lang=lang))
        if ag.get('kind') == 'quotation':   # v1.81.1 the quotation's number from the screen
            num_ = next((((d_ or {}).get('answer') or {}).get('quote_number') for d_ in (ch.result or {}).get('done') or []
                         if ((d_ or {}).get('answer') or {}).get('quote_number')), '')
            if num_:
                out['screen_said'] = num_
                notes.append(tr('ZEO: quotation {0} is made.', num_, lang=lang))
        if str(ag.get('kind') or '').startswith('order_'):   # v1.81.1 where the order stands now (a credit hold, an approval …)
            import json as _j
            m_ = re.search(r'/zeo-sales/api/r/order/(\d+)/do/', _j.dumps(ch.plan or {}))
            if m_:
                try:
                    from ZeoSales.models import Order
                    o_ = Order.objects.filter(pk=int(m_.group(1))).first()
                except Exception:   # noqa: BLE001
                    o_ = None
                if o_ is not None:
                    st_ = tr(o_.get_status_display(), lang=lang)
                    out['screen_said'] = st_
                    notes.append(tr('ZEO: {0} is now {1}.', o_.number or o_.quote_number, st_.lower(), lang=lang)
                                 + (' ' + o_.hold_reason if o_.status == 'hold' and o_.hold_reason else ''))
        if (ch.result or {}).get('sent_to'):
            notes.append(tr('Sent to {0} with {1}.', ch.result['sent_to'], ch.result.get('attachment', ''), lang=lang))
    out['notes'] = notes
    out['approval'] = ch.state == 'approval'
    return out


# ------------------------------------------------------------------ confirm, approval, reject, undo (called from changes.py)
def can_approve(request, ch):
    if ch.user_id == request.user.pk:
        return False
    if is_company_admin(request):
        return True
    r = rights(request)
    amt = Decimal(((ch.plan or {}).get('agent') or {}).get('amount') or 0)
    return bool(r.get('use_agent') and r.get('money') and (r.get('money_limit') is None or Decimal(r['money_limit']) >= amt))


def before_confirm(request, ch):
    """Rights are checked again at Confirm (they may have changed since the draft). Returns 'approval' when the change went to
    approval instead of being made, 'approve' when an approver is confirming a change waiting for approval, else ''."""
    ag = (ch.plan or {}).get('agent') or {}
    if ch.state == 'approval':
        if not can_approve(request, ch):
            raise changes.Refused(tr('This change waits for approval by a company administrator or a user whose limit covers {0} AED.',
                                     fmt(ag.get('amount') or 0)), 403)
        return 'approve'
    if ch.user_id != request.user.pk:
        raise changes.Refused(tr('This change was proposed to another user.'), 403)
    r = rights(request)
    if not r.get('use_agent'):
        raise changes.Refused(tr('The AI agent is no longer switched on for you.'), 403)
    if ag.get('money') and not r.get('money'):
        raise changes.Refused(tr('You do not have the agent permission “{0}”. A company administrator gives it in Settings › Ask ZEO › Agent.', tr('Money')), 403)
    if not ag.get('money') and not r.get('create_drafts'):
        raise changes.Refused(tr('You do not have the agent permission “{0}”. A company administrator gives it in Settings › Ask ZEO › Agent.', tr('Create drafts')), 403)
    lim = r.get('money_limit')
    if ag.get('money') and lim is not None and Decimal(ag.get('amount') or 0) > Decimal(lim):
        ch.plan = dict(ch.plan, agent=dict(ag, over_limit=True, requested_at=timezone.now().isoformat(), requested_by=request.user.username))
        ch.state = 'approval'
        ch.save(update_fields=['plan', 'state'])
        note(request, 'approval', text=ch.title, change=ch, data={'amount': ag.get('amount'), 'limit': str(lim)})
        return 'approval'
    return ''


def after_confirm(request, ch, how):
    if how == 'approve':
        ag = (ch.plan or {}).get('agent') or {}
        ch.plan = dict(ch.plan, agent=dict(ag, approved_by=request.user.username, approved_at=timezone.now().isoformat()))
        ch.save(update_fields=['plan'])
    note(request, 'approved' if how == 'approve' else 'confirmed', text=ch.title, change=ch, data={'result': _short(ch.result)})


def after_fail(request, ch, err):
    note(request, 'failed', text=f'{ch.title}: {err}', change=ch)


def waiting_for(request):
    """Changes waiting for approval that this user may approve."""
    return [ch for ch in Change.objects.filter(state='approval').order_by('created_at', 'pk')[:200] if can_approve(request, ch)]
