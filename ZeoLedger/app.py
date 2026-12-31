"""ZEO Accounting on the app kit (v1.76.0): chart of accounts, journals and entries, customer invoices and credit notes, supplier bills and
debit notes, receipts and payments with allocation and post-dated cheques, bank statements and reconciliation, exchange rates and
revaluation, cost centres, budgets, recurring entries, financial years and periods, VAT 201, corporate tax, e-invoice data, and the
journals of the other ZEO apps (Payroll, Inventory, Property …) posted from the accounting outbox."""
from Translations.i18n import tr   # v1.106.11 (1.106.10 bulk test N3): Accounting home in the user's language
from decimal import Decimal

from django.db.models import Case, DecimalField, F as DbF, Q, Sum, Value, When

from zeo.appkit.engine import Act, App, AppError, Reg, d, in_branches, today

from . import services as S
from .models import (BUDGET_KINDS, ROLES, Allocation, BankLine, BankStatement, Budget, CostCentre, CtReturn, Document, DocumentLine, Entry, EntryLine, FiscalYear, PostingRight, FxRate,
                     GLAccount, Journal, LedgerEvent, LedgerFile, LedgerSequence, LedgerSettings, Payment, Period, Recurring, Tax, VatReturn)
from .packs import PACKS
from . import dims as DM   # v1.83.1
from .models import AccountDimRule, DimCheck, DimensionType, DimensionValue, Hierarchy, HierarchyNode   # v1.83.1

PAGE = '/main-sidebar/zeo-ledger/'

app = App(
    label='ZeoLedger', slug='zeo-ledger', title='Accounting', settings_model=LedgerSettings, sequence_model=LedgerSequence, event_model=LedgerEvent,
    file_model=LedgerFile, roles=ROLES, role_prefix='gl_', manager_role='gl_manager', packs=PACKS,
    pack_labels={k: v['label'] for k, v in PACKS.items()}, pack_descriptions={k: v['description'] for k, v in PACKS.items()},
    industry_from_company={}, pack_models={'account': (GLAccount, 'code'), 'tax': (Tax, 'code'), 'journal': (Journal, 'code')},
    links=(('ZeoInventory', 'Inventory', 'Stock journals use the inventory accounts of this chart (1400, 2150, 5000 …).'),),
    page=PAGE,
)


def suggest_pack(industry):
    """v1.93.1: the chart and VAT codes of the company's country (a UAE retail company was set up with "General (no VAT)")"""
    from django.db import connection
    from UserManagement.models import company as _C
    t = _C.objects.filter(schema_name=connection.schema_name).select_related('country').first()
    cc = (getattr(getattr(t, 'country', None), 'country_code', '') or '').upper()
    name = (getattr(getattr(t, 'country', None), 'country_name', '') or '').lower()
    if cc in ('AE', 'ARE') or 'emirates' in name:
        k = {'CON': 'uae_contracting', 'PM': 'uae_real_estate', 'MFG': 'uae_manufacturing', 'HC': 'uae_healthcare', 'RET': 'uae_trading',
                'IT': 'uae_services', 'FIN': 'uae_services', 'FM': 'uae_services', 'EDU': 'uae_services',
                'TRD': 'uae_trading', 'FNB': 'uae_trading', 'AUT': 'uae_trading', 'SRV': 'uae_services'}.get(industry, 'uae')   # v1.105.4
        return k if k in app.packs else 'uae'   # v1.96.1: an industry without its own UAE chart gets the UAE chart
    if cc in ('SA', 'SAU') or 'saudi' in name:
        return 'gcc_ksa'
    if cc in ('BH', 'BHR') or 'bahrain' in name:
        return 'gcc_bahrain'
    if cc in ('OM', 'OMN') or 'oman' in name:
        return 'gcc_oman'
    if cc in ('IN', 'IND') or name == 'india':   # v1.105.4 the GST chart was built (v1.9x) but never chosen for an Indian company
        return 'india'
    return 'general'


app.suggest_pack = suggest_pack
app.settings_fields = ('currency', 'fy_start_month', 'fy_start_day', 'vat_registered', 'trn', 'vat_period', 'vat_first_month', 'emirate', 'lock_date', 'prior_year_posting', 'ct_trn', 'ct_sbr',
                       'ct_qfzp', 'einvoicing', 'endpoint_id', 'auto_post', 'decimals', 'accounts', 'segment_display', 'segment_separator')

MGR = ('gl_manager',)
ACC = ('gl_manager', 'gl_accountant')
AR = ('gl_manager', 'gl_accountant', 'gl_ar')
AP = ('gl_manager', 'gl_accountant', 'gl_ap')
VIEW = ('gl_accountant', 'gl_ar', 'gl_ap', 'gl_viewer', 'gl_auditor')
ALL = ('gl_manager', 'gl_accountant', 'gl_ar', 'gl_ap', 'gl_viewer', 'gl_auditor')   # v1.83.1.4 auditor


def run(fn):
    try:
        return fn()
    except S.LedgerError as e:
        raise AppError(e.message, e.field)


def when(states, *roles):
    return lambda o, r: o.status in states and app.any(r, *roles)


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols], 'rows': rows}


def money(x):
    return float(x or 0)


# ------------------------------------------------------------------ options
app.option('accounts', lambda: GLAccount.objects.filter(is_active=True, is_heading=False), lambda x: str(x), ('code', 'name', 'name_ar'), GLAccount)
app.option('headings', lambda: GLAccount.objects.filter(is_heading=True), lambda x: str(x), ('code', 'name'))
app.option('taxes', lambda: Tax.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Tax)
app.option('journals', lambda: Journal.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Journal)
app.option('banks', lambda: Journal.objects.filter(is_active=True, kind__in=('bank', 'cash')), lambda x: str(x), ('code', 'name'))
app.option('cost-centres', lambda: CostCentre.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), CostCentre)
app.option('years', lambda: FiscalYear.objects.all(), lambda x: x.name, ('name',), FiscalYear)
app.option('dimensions', lambda: DimensionType.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), DimensionType)   # v1.83.1
app.option('dimension-values', lambda: DimensionValue.objects.filter(is_active=True).select_related('type'), lambda x: f'{x.type.code}: {x.code} {x.name}',
           ('code', 'name', 'type__code'), DimensionValue)
app.option('hierarchies', lambda: Hierarchy.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Hierarchy)
app.option('open-docs', lambda: Document.objects.filter(status__in=('posted', 'part_paid')), lambda x: f'{x.number} {x.partner} – {x.balance:,.{3 if (x.currency or "").upper() in ("BHD", "KWD", "OMR", "JOD") else 2}f} open',   # v1.107.10 (QA 12) money, not "535.500"
           ('number', 'partner__name', 'supplier_ref'), Document)
app.option('entries', lambda: Entry.objects.filter(status='posted'), lambda x: f'{x.number} {d(x.date)} {x.narration[:40]}', ('number', 'narration', 'reference'), Entry)
app.option('statements', lambda: BankStatement.objects.all(), lambda x: str(x), ('number',), BankStatement)
app.option('payments', lambda: Payment.objects.all(), lambda x: f'{x.number} {x.partner or ""}', ('number', 'reference', 'cheque_no'), Payment)
try:
    from ZeoMasters.models import PaymentTerm as _PT, Product as _Product
    app.option('payment-terms', lambda: _PT.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), _PT)
    # v1.107.2 (G14): the item's own code in the label too – the picker filters what it shows, and "ELEC-001" found nothing
    app.option('items', lambda: _Product.objects.filter(is_active=True),
               lambda x: f'{x.number} {x.name}' + (f' · {x.code}' if x.code and x.code != x.number else ''), ('number', 'name', 'code', 'barcode'), _Product)
except Exception:   # noqa: BLE001
    pass
app.provide('accounting.accounts', lambda: GLAccount.objects.filter(is_active=True, is_heading=False), lambda x: str(x), ('code', 'name'))


# ------------------------------------------------------------------ chart of accounts
def acc_check(o, request, old):
    if GLAccount.objects.filter(code=o.code).exclude(pk=o.pk).exists():
        raise AppError('This code is already used.', 'code')
    if old is not None and old.group != o.group and o.lines.exists() and S.GROUP_TYPE.get(old.group) != S.GROUP_TYPE.get(o.group):
        raise AppError('The account has postings – it cannot move to another type (asset, liability, equity, income, expense).', 'group')
    if o.is_heading and o.pk and o.lines.exists():
        raise AppError('The account has postings – it cannot become a heading.', 'is_heading')


def acc_extra(o, request):
    rows = [{'date': d(x.date), 'number': x.entry.number, 'description': x.description, 'partner': str(x.partner or ''), 'debit': money(x.debit),
             'credit': money(x.credit)} for x in o.lines.filter(posted=True).select_related('entry', 'partner').order_by('-date', '-id')[:100]]
    return {'balance': money(S.balance(o)), 'tables': [tbl('Last postings', [('date', 'Date', 'text'), ('number', 'Entry', 'text'), ('description', 'Description', 'text'),
                                                                                 ('partner', 'Partner', 'text'), ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number')], rows)]}


# ------------------------------------------------------------------ entries
def entry_defaults(o, request):
    if not o.date:
        o.date = today()
    if not o.journal_id:
        o.journal = Journal.objects.filter(kind='general').order_by('id').first()
    o.created_by = o.created_by or request.user


def entry_check(o, request, old):
    if o.status != 'draft':
        raise AppError('A posted entry is not changed – reverse it.')


def entry_extra(o, request):
    ls = list(o.lines.select_related('account', 'partner', 'cost_centre'))
    dr = sum((x.debit for x in ls), Decimal(0))
    cr = sum((x.credit for x in ls), Decimal(0))
    out = {'totals': {'debit': money(dr), 'credit': money(cr), 'difference': money(dr - cr)},
           'warnings': [f'Not balanced: debit {dr:,.2f}, credit {cr:,.2f}.'] if dr != cr and o.status == 'draft' else []}
    tps = DM.types()
    if tps:   # v1.83.1 the dimensions of each line (after posting: as resolved; before: as chosen)
        cols = [('account', 'Account', 'text')] + [(t.code, t.name, 'text') for t in tps] + [('debit', 'Debit', 'number'), ('credit', 'Credit', 'number')]
        rows = []
        for x in ls:
            r = {'account': DM.display(x.account, x) if o.status != 'draft' else x.account.code, 'debit': money(x.debit), 'credit': money(x.credit)}
            for t in tps:
                v = getattr(x, f'd{t.slot}', None)
                r[t.code] = str(v) if v is not None else ((x.dims or {}).get(t.code) or '')
            rows.append(r)
        out['tables'] = [tbl('Lines with dimensions', cols, rows)]
    return out


def a_post_entry(o, request, f):
    run(lambda: S.post_entry(o, request.user, manager=app.any(request, *MGR), prior_year=app.any(request, *MGR)))
    app.event('entry', o.pk, f'Posted as {o.number}', request.user)
    try:   # v1.83.1.3 budget control "warn": posted, and told
        from . import group as G
        warn = G.check_entry(o)
    except S.LedgerError:
        warn = []
    return {'message': f'Posted as {o.number}.' + (' Warning – ' + ' '.join(warn) if warn else '')}


def a_reverse_entry(o, request, f):
    r = run(lambda: S.reverse_entry(o, f.dt('date') or o.date, request.user, f.s('note'), prior_year=app.any(request, *MGR)))
    app.event('entry', o.pk, f'Reversed by {r.number}', request.user)
    return {'message': f'Reversed by {r.number}.', 'open': f'r/entry/{r.pk}'}


def a_copy_entry(o, request, f):
    n = Entry.objects.create(journal=o.journal, date=today(), narration=o.narration, reference=o.reference, currency=o.currency, rate=o.rate, branch=o.branch,
                             created_by=request.user)
    for ln in o.lines.all():
        EntryLine.objects.create(entry=n, account=ln.account, partner=ln.partner, cost_centre=ln.cost_centre, branch=ln.branch, description=ln.description,
                                 debit=ln.debit, credit=ln.credit, currency=ln.currency, amount_currency=ln.amount_currency, tax=ln.tax)
    return {'message': 'Copied as a draft.', 'open': f'r/entry/{n.pk}'}


def eline_defaults(o, request):
    if o.entry_id and not o.description:
        o.description = o.entry.narration
    if o.account_id and not o.tax_id and o.account.tax_id:
        o.tax = o.account.tax


def eline_check(o, request, old):
    if o.entry.status != 'draft':
        raise AppError('A posted entry is not changed – reverse it.')
    if (o.debit or 0) and (o.credit or 0):
        raise AppError('A line is either a debit or a credit.', 'credit')
    # v1.107.18 (Priority 1 retest): a negative debit or credit was kept on the line and refused only at posting
    if (o.debit or 0) < 0:
        raise AppError('Amounts are positive – use the other column.', 'debit')
    if (o.credit or 0) < 0:
        raise AppError('Amounts are positive – use the other column.', 'credit')
    if o.account.is_heading:
        raise AppError(f'{o.account} is a heading – choose an account under it.', 'account')
    # v1.107.14 (QA 4/16 by hand): debit and credit are in the company currency – a journal of 1,234.567 in an AED company (2 decimals)
    # was posted as typed, a third of a fils the books, the bank and the VAT return cannot hold
    from zeo.money import places, rmoney
    n = places()
    for f in ('debit', 'credit'):
        v = Decimal(str(getattr(o, f) or 0))
        if v and v != rmoney(v):
            raise AppError(tr('The company currency has {0} decimals – type {1}.', n, f'{rmoney(v):,}'), f)
def doc_defaults(o, request):
    if not o.date:
        o.date = today()
    if not o.kind:
        o.kind = 'invoice'
    st = S.settings()
    if not o.emirate and o.kind in ('invoice', 'credit'):
        o.emirate = S.place_of_supply('', o.branch_id)   # v1.106.9 gap 4: the branch's emirate before the company's
    if o.partner_id and not o.payment_term_id:   # v1.89.0 (#198) the customer term on invoices, the supplier term on bills
        from ZeoMasters import terms as _T
        t_ = _T.term_for(o.partner, sale=o.kind in ('invoice', 'credit'))
        o.payment_term_id = getattr(t_, 'pk', None)
    o.created_by = o.created_by or request.user


def doc_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('A posted document is not changed – cancel it or issue a credit / debit note.')
    if o.kind in ('invoice', 'credit') and o.partner_id and (old is None or old.partner_id != o.partner_id or not o.bill_to_name):
        from ZeoMasters.addresses import default_address, snapshot   # v1.89.0 (#196) the recipient as issued (FTA: name, address, TRN)
        sn = snapshot(o.partner, default_address(o.partner, 'invoice'))
        o.bill_to_name, o.bill_to_address, o.bill_to_trn = sn['name'][:200], sn['address'], sn['trn'][:40]
    # v1.89.0 (#198 fix): the due date follows the whole term (end of month, advance, cheques, split lines) – before only its days.
    # A due date typed on the document stays when the term did not change.
    auto = not o.due_date or old is None or old.payment_term_id != o.payment_term_id or old.date != o.date or old.due_date == o.due_date
    if auto and o.date:
        from ZeoMasters import terms as _T
        rows = _T.schedule(o.payment_term if o.payment_term_id else None, o.date, o.total or 0, delivery=o.supply_date)
        o.due_date = rows[0]['due'] if rows else o.date
    if o.kind in ('bill', 'debit') and o.supplier_ref:
        # v1.106.13 (QA 5/16): one user at a time per supplier and number (two users entering the same bill at the same instant both
        # passed the check: the bill was entered twice); the number compared without case and outer spaces (INV-7 = inv-7 )
        from zeo.appkit.engine import xact_lock
        o.supplier_ref = o.supplier_ref.strip()
        xact_lock('ledger-supplier-ref', o.kind, o.partner_id, o.supplier_ref.upper())
        dup = Document.objects.filter(kind=o.kind, partner_id=o.partner_id, supplier_ref__iexact=o.supplier_ref).exclude(pk=o.pk).exclude(status='cancelled')
        if dup.exists():
            raise AppError(f'Bill {o.supplier_ref} of this supplier is already entered ({dup.first().number or "draft"}).', 'supplier_ref')
    if o.currency and o.currency.upper() == S.base_currency():
        o.currency = ''
    if o.currency and not o.rate:
        try:
            o.rate = S.fx(o.currency, o.date)
        except S.LedgerError as e:
            raise AppError(e.message, 'rate')


def doc_saver(o, request, creating, old):
    o.save()
    S.calc_doc(o)
    return o


def doc_extra(o, request):
    # v1.107.3 also the keys the Totals card shows (subtotal, tax, currency): an invoice or bill showed "Subtotal –" and "Tax –"
    out = {'totals': {'subtotal': money(o.net), 'tax': money(o.vat), 'currency': o.currency or S.base_currency(),
                      'net': money(o.net), 'vat': money(o.vat), 'total': money(o.total), 'to_pay': money(o.balance)}}
    pays = [{'number': a.payment.number, 'date': d(a.payment.date), 'amount': money(a.amount), 'status': a.payment.get_status_display()}
            for a in o.allocations.select_related('payment')]
    notes = [{'number': n.number or 'draft', 'date': d(n.date), 'total': money(n.total), 'status': n.get_status_display()} for n in o.adjust_notes.all()]
    out['tables'] = [tbl('Payments', [('number', 'Number', 'text'), ('date', 'Date', 'text'), ('amount', 'Amount', 'number'), ('status', 'Status', 'text')], pays)]
    if notes:
        out['tables'].append(tbl('Credit / debit notes', [('number', 'Number', 'text'), ('date', 'Date', 'text'), ('total', 'Total', 'number'), ('status', 'Status', 'text')], notes))
    if o.entry_id:
        out['tables'].append(tbl('Journal entry', [('account', 'Account', 'text'), ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number')],
                                 [{'account': str(x.account), 'debit': money(x.debit), 'credit': money(x.credit)} for x in o.entry.lines.select_related('account')]))
    if S.settings().einvoicing and o.sale and o.status != 'draft':
        out['einvoice'] = {'status': o.get_einv_status_display(), 'problems': S.einvoice_problems(o), 'uuid': o.einv_uuid}
    return out


def a_post_doc(o, request, f):
    run(lambda: S.post_doc(o, request.user))
    app.event('doc', o.pk, f'Posted as {o.number}', request.user)
    return {'message': f'{o.get_kind_display()} {o.number} posted: {o.total:,.2f}.'}


def a_cancel_doc(o, request, f):
    run(lambda: S.cancel_doc(o, request.user, f.dt('date')))
    app.event('doc', o.pk, 'Cancelled' + (f': {f.s("note")}' if f.s('note') else ''), request.user)
    return {'message': f'{o.number} cancelled (its entry reversed).'}


def a_note(o, request, f):
    kind = 'credit' if o.kind == 'invoice' else 'debit'
    n = Document.objects.create(kind=kind, partner=o.partner, date=today(), original=o, currency=o.currency, rate=o.rate, emirate=o.emirate, branch=o.branch,
                                reference=o.number, created_by=request.user)
    for ln in o.lines.all():
        DocumentLine.objects.create(doc=n, product=ln.product, description=ln.description, account=ln.account, qty=ln.qty, price=ln.price, discount=ln.discount,
                                    tax=ln.tax, cost_centre=ln.cost_centre)
    S.calc_doc(n)
    return {'message': f'{n.get_kind_display()} drafted from {o.number} – change the lines and post it.', 'open': f'r/doc/{n.pk}'}


def a_pay(o, request, f):
    sale = o.sale
    j = f.i('journal') and Journal.objects.filter(pk=f.i('journal')).first() or Journal.objects.filter(kind='bank', is_active=True).first()
    if j is None:
        raise AppError('Add a bank or cash journal first.')
    amt = Decimal(str(f.s('amount') or o.balance))
    if amt <= 0:   # v1.107.10 typed by hand: refuse nonsense, and an amount over the open one unless it is meant (on account)
        raise AppError('Enter an amount above zero.', 'amount')
    if amt > o.balance and not f.b('extra'):
        raise AppError(f'{amt:,.2f} is more than the open amount of {o.number} ({o.balance:,.2f}). Correct the amount, or tick '
                       '"Keep the rest on the partner\'s account".', 'amount')
    # v1.107.10 (manual QA on 1.107.9) a credit note is refunded to the customer (a payment), a supplier's debit note refunded to us (a receipt)
    money_in = sale if o.kind in ('invoice', 'bill') else not sale
    p = Payment.objects.create(kind='receipt' if money_in else 'payment', partner=o.partner, date=f.dt('date') or today(), journal=j, amount=amt,
                               currency=o.currency, method=f.s('method') or 'transfer', reference=f.s('reference') or o.number, branch=o.branch, created_by=request.user)
    Allocation.objects.create(payment=p, doc=o, amount=min(amt, o.balance))
    run(lambda: S.post_payment(p, request.user))
    return {'message': f'{p.get_kind_display()} {p.number} of {amt:,.2f} posted against {o.number}.'}


def a_einvoice(o, request, f):
    probs = S.einvoice_problems(o)
    if probs:
        raise AppError(' '.join(probs))
    import base64
    xml = S.einvoice_xml(o)
    o.einv_status = 'ready'
    o.save(update_fields=['einv_status'])
    return {'message': 'The PINT AE invoice file is ready – your accredited service provider sends it.',
            'download': {'name': f'{o.number}.xml', 'mime': 'application/xml', 'data': base64.b64encode(xml.encode()).decode()}}


def dline_defaults(o, request):
    if o.product_id:
        p = o.product
        if not o.description:
            o.description = p.name
        if not o.price:
            o.price = getattr(p, 'sale_price' if o.doc.sale else 'cost', 0) or getattr(p, 'price', 0) or 0
    if not o.tax_id and not o.product_id and o.account_id:
        # v1.107.2 (G3): a line to an account with its own default tax takes it; a line to an equity account (opening balance
        # equity of migrated invoices and bills) is out of scope – it added 5 % VAT to every opening balance
        acc = o.account
        if acc.tax_id:
            o.tax = acc.tax
        elif acc.type == 'equity':
            o.tax = Tax.objects.filter(treatment='OS', is_active=True).order_by('id').first()
    if not o.tax_id:
        st = S.settings()
        if st.vat_registered:
            o.tax = Tax.objects.filter(use='sale' if o.doc.sale else 'purchase', treatment='SR', is_active=True).order_by('id').first()
            if not o.doc.sale and o.doc.partner_id:   # v1.106.9 (bulk test gap 16): a supplier outside the UAE – imported goods IM, services RC
                try:
                    from ZeoMasters.accounting import country_code_of
                    cc = country_code_of(o.doc.partner)
                except Exception:   # noqa: BLE001
                    cc = ''
                if cc and cc != 'AE':
                    svc = not o.product_id or getattr(o.product, 'kind', '') in ('service', 'non_stock') or not getattr(o.product, 'track_stock', True)
                    if not o.product_id and o.account_id and (o.account.group in ('cost_of_sales', 'inventory') or o.account.type == 'inventory'):
                        svc = False   # v1.107.10 a described line to Purchases / cost of sales / stock is goods: IM, not reverse-charge services
                    o.tax = Tax.objects.filter(code='RC' if svc else 'IM', is_active=True).first() or o.tax
    if not o.account_id and o.product_id:
        o.account = S._product_account(o.product, o.doc.sale)


def dline_check(o, request, old):
    if o.doc.status != 'draft':
        raise AppError('A posted document is not changed.')
    # v1.107.10 a sales document takes a sales tax code, a purchase document a purchase one: the tax list offers both, and typing
    # "Standard" picked "SR-P Standard rated purchase 5 %" on a customer invoice – its VAT went to the purchase boxes of VAT 201
    if o.tax_id and o.tax.use in ('sale', 'purchase') and o.tax.use != ('sale' if o.doc.sale else 'purchase'):
        right = Tax.objects.filter(use='sale' if o.doc.sale else 'purchase', treatment=o.tax.treatment, is_active=True).order_by('id').first()
        raise AppError(f'{o.tax.code} is a {"purchase" if o.tax.use == "purchase" else "sales"} tax code; a '
                       f'{"customer invoice or credit note" if o.doc.sale else "supplier bill or debit note"} takes a '
                       f'{"sales" if o.doc.sale else "purchase"} code' + (f' – {right.code} {right.name}.' if right else '.'), 'tax')
    if not o.account_id and not o.product_id:
        try:
            o.account = S.account('revenue' if o.doc.sale else 'expense')
        except S.LedgerError as e:
            raise AppError(e.message, 'account')


def dline_saver(o, request, creating, old):
    o.save()
    S.calc_doc(o.doc)
    return o


# ------------------------------------------------------------------ payments
def pay_defaults(o, request):
    if not o.date:
        o.date = today()
    if not o.journal_id:
        o.journal = Journal.objects.filter(kind='bank', is_active=True).order_by('id').first()
    o.created_by = o.created_by or request.user


def pay_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('A posted receipt / payment is not changed – reverse it.')
    if o.method == 'cheque' and not o.cheque_no:
        raise AppError('Enter the cheque number.', 'cheque_no')
    if o.currency and o.currency.upper() == S.base_currency():
        o.currency = ''


def pay_extra(o, request):
    rows = [{'doc': a.doc.number, 'date': d(a.doc.date), 'total': money(a.doc.total), 'amount': money(a.amount), 'fx': money(a.fx_diff)}
            for a in o.allocations.select_related('doc')]
    open_ = []
    if o.status == 'draft' and o.partner_id and o.kind != 'transfer':
        open_ = [{'doc': x.number, 'branch': str(x.partner) if x.partner_id != o.partner_id else '', 'date': d(x.date), 'due': d(x.due_date), 'open': money(x.balance)}
                 for x in S.open_docs(o.partner, o.kind == 'receipt')[:100]]
    if rows and any(a.doc.partner_id != o.partner_id for a in o.allocations.all()):   # v1.79.6 documents of the branches
        for r, a in zip(rows, o.allocations.select_related('doc__partner')):
            r['branch'] = str(a.doc.partner) if a.doc.partner_id != o.partner_id else ''
    bcol = [('branch', 'Branch', 'text')] if any(r.get('branch') for r in rows + open_) else []
    t = [tbl('Allocated', [('doc', 'Document', 'text')] + bcol + [('date', 'Date', 'text'), ('total', 'Total', 'number'), ('amount', 'Allocated', 'number'), ('fx', 'Exchange difference', 'number')], rows)]
    if open_:
        t.append(tbl('Open documents of the partner' + (' and its branches' if bcol else ''),
                     [('doc', 'Document', 'text')] + bcol + [('date', 'Date', 'text'), ('due', 'Due', 'text'), ('open', 'Open', 'number')], open_))
    alloc = sum((a.amount for a in o.allocations.all()), Decimal(0))
    out = {'tables': t, 'allocated': money(alloc)}
    if o.status == 'draft' and o.kind != 'transfer':   # v1.107.10 (1.107.9 manual test, finding 5): a draft showed "Unallocated 0.00" – the
        out['unallocated'] = money(max((o.amount or Decimal(0)) - alloc, Decimal(0)))   # field is only set when it is posted
    return out


def a_auto(o, request, f):
    S.auto_allocate(o)
    return {'message': 'Allocated to the oldest open documents.'}


def a_post_pay(o, request, f):
    run(lambda: S.post_payment(o, request.user))
    app.event('payment', o.pk, f'Posted as {o.number}', request.user)
    return {'message': f'{o.number} posted' + (' – held as a post-dated cheque until its date.' if o.status == 'pdc' else '.')}


def a_clear(o, request, f):
    # v1.107.15 (manual retest of 1.107.14): a post-dated cheque of 15/01/2027 was "cleared" on 20/12/2026 with a cleared date of
    # 25/12/2026 – before its date and in the future – and the bank showed money not yet in it. A cheque clears on or after its own
    # date and not on a day still to come (until then it waits; the daily run clears it on its date).
    on = f.dt('date') or o.cheque_date or today()
    if o.cheque_date and on < o.cheque_date:
        raise AppError(tr('Cheque {0} is dated {1}: it cannot be cleared before that date.', o.cheque_no, f'{o.cheque_date:%d/%m/%Y}'), 'date')
    if on > today():
        raise AppError(tr('{0} is still to come – enter the day the bank cleared cheque {1}. A post-dated cheque not cleared by hand '
                          'clears by itself on its date.', f'{on:%d/%m/%Y}', o.cheque_no), 'date')
    run(lambda: S.clear_pdc(o, on, request.user))
    return {'message': f'Cheque {o.cheque_no} cleared.'}


def a_bounce(o, request, f):
    run(lambda: S.bounce(o, f.dt('date'), request.user))
    app.event('payment', o.pk, f'Cheque returned: {f.s("note")}', request.user)
    return {'message': f'Cheque {o.cheque_no} returned – the invoices are open again.'}


def a_reverse_pay(o, request, f):
    run(lambda: S.reverse_payment(o, f.dt('date'), request.user))
    return {'message': f'{o.number} reversed.'}


def _late_alloc(o):
    """v1.107.2 (G9): an allocation added to a posted receipt / payment that still has an amount on account"""
    return o.payment.status in ('posted', 'pdc', 'cleared') and (o.payment.unallocated or 0) > 0


def alloc_check(o, request, old):
    if o.payment.status != 'draft' and not (old is None and _late_alloc(o)):
        raise AppError('The payment is posted and has nothing left on account.' if o.payment.status != 'draft' else 'The payment is posted.')
    if o.payment.status != 'draft':
        # v1.107.2 (G9): the amount still on account of a posted payment settles open documents of the same currency – migrated
        # receipts and payments were all refused "The payment is posted." and every paid invoice stayed open
        pcur = (o.payment.currency or S.base_currency()).upper()
        dcur = (o.doc.currency or S.base_currency()).upper()
        if pcur != dcur:
            raise AppError(f'The payment is in {pcur} and {o.doc.number or "the document"} in {dcur} – settle it on a new payment.', 'doc')
        if o.discount:
            raise AppError('An early-payment discount is given only when the payment is entered.', 'discount')
        if (o.amount or 0) > o.payment.unallocated + Decimal('0.005'):
            raise AppError(f'At most {o.payment.unallocated:,.2f} of {o.payment.number} is still on account.', 'amount')
    if not o.payment.partner_id:   # v1.101.2 was a server error
        raise AppError('This payment has no customer or supplier – choose the partner on the payment first (a transfer settles no documents).', 'payment')
    if o.doc.partner_id not in S.payable_for(o.payment.partner):   # v1.79.6 a head office may settle its branches' documents
        raise AppError('Choose a document of the same partner' + (' (a branch settles only its own documents; its head office settles those of all its branches).'
                                                                  if o.payment.partner.parent_id else ' or of one of its branches.'), 'doc')
    if not o.doc.number or getattr(o.doc, 'status', '') == 'draft':   # v1.106.8 fix (field check): a draft read "At most 0.00 AED is open on ."
        raise AppError('Post the invoice or bill first – a draft has nothing open to settle.', 'doc')
    try:
        d_amt = S.to_doc_currency(o.payment, o.doc, o.amount or 0)
    except S.LedgerError as e:
        raise AppError(e.message, 'amount')
    if o.amount <= 0 or d_amt > o.doc.balance + Decimal('0.005'):
        pcur, dcur = S.pay_currency(o.payment), (o.doc.currency or S.base_currency()).upper()
        if pcur != dcur and o.amount > 0:
            # v1.107.21 (QA P2): a payment in AED against an invoice in INR read "At most 63.00 INR is open" after 63 was entered – the
            # amount is in the payment's currency, so the open balance is given in it too
            try:
                open_p = S.r2(o.doc.balance * S.fx(dcur, o.payment.date) / (Decimal(o.payment.rate) if o.payment.rate else S.fx(pcur, o.payment.date)))
            except Exception:   # noqa: BLE001 – no rate: the document's currency only
                open_p = None
            raise AppError(tr('The payment is in {0} and {1} in {2}: {3} {0} is {4} {2}, more than the {5} {2} open ({6} {0}).',
                              pcur, o.doc.number, dcur, f'{o.amount:,.2f}', f'{d_amt:,.2f}', f'{o.doc.balance:,.2f}',
                              f'{open_p:,.2f}' if open_p is not None else '?'), 'amount')
        raise AppError(f'At most {o.doc.balance:,.2f} {(o.doc.currency or S.base_currency()).upper()} is open on {o.doc.number}.', 'amount')


def alloc_save(o, request, creating, old):
    """v1.107.2 (G9): an allocation on a posted payment settles the document at once (the amount was already on the partner's account –
    the ledger does not change, the open items do)"""
    from django.db import transaction
    with transaction.atomic():
        if not (creating and o.payment.status != 'draft'):
            o.save()
            return o
        p = Payment.objects.select_for_update().get(pk=o.payment_id)
        doc = Document.objects.select_for_update().get(pk=o.doc_id)
        amt = S.r2(o.amount)
        if amt > p.unallocated + Decimal('0.005'):
            raise AppError(f'At most {p.unallocated:,.2f} of {p.number} is still on account.', 'amount')
        if amt > doc.balance + Decimal('0.005'):
            raise AppError(f'At most {doc.balance:,.2f} is open on {doc.number}.', 'amount')
        o.doc_amount, o.fx_diff = amt, Decimal(0)
        o.save()
        doc.balance = S.r2(doc.balance - amt)
        doc.status = 'paid' if doc.balance <= Decimal('0.005') else 'part_paid'
        S.refresh_due(doc)
        doc.save(update_fields=['balance', 'status', 'due_date'])
        p.unallocated = S.r2(p.unallocated - amt)
        p.save(update_fields=['unallocated'])
    return o


# ------------------------------------------------------------------ bank
def a_match(o, request, f):
    n = run(lambda: S.reconcile(o))
    left = o.lines.filter(matched=False).count()
    return {'message': f'{n} statement line(s) matched; {left} left to match.'}


def a_done(o, request, f):
    if o.lines.filter(matched=False).exists():
        raise AppError('Match every statement line first (or book the bank charges and interest with a journal).')
    o.status = 'done'
    o.save(update_fields=['status'])
    return {'message': 'Statement reconciled.'}


def a_book(o, request, f):
    """an unmatched statement line booked to an account (bank charges, interest) and matched"""
    bl = o.lines.filter(pk=f.i('line', True)).first()
    if bl is None or bl.matched:
        raise AppError('Choose an unmatched line.', 'line')
    acc = GLAccount.objects.filter(pk=f.i('account', True)).first()
    j = o.journal
    amt = abs(bl.amount)
    e = run(lambda: S.make_entry(j, bl.date, [{'account': j.account, 'debit': amt if bl.amount > 0 else 0, 'credit': amt if bl.amount < 0 else 0, 'description': bl.description},
                                              {'account': acc, 'debit': amt if bl.amount < 0 else 0, 'credit': amt if bl.amount > 0 else 0, 'description': bl.description}],
                                 narration=bl.description or 'Bank', reference=bl.reference, source='bank', user=request.user))
    ln = e.lines.filter(account=j.account).first()
    S.reconcile(o, [(bl, ln)])
    return {'message': f'Booked as {e.number} and matched.'}


def stmt_extra(o, request):
    rows = [{'date': d(x.date), 'description': x.description, 'reference': x.reference, 'amount': money(x.amount), 'matched': 'Yes' if x.matched else ''}
            for x in o.lines.all()]
    rec = S.reconciliation(o.journal, o.date) if o.journal.account_id else None
    out = {'tables': [tbl('Statement lines', [('date', 'Date', 'text'), ('description', 'Description', 'text'), ('reference', 'Reference', 'text'),
                                              ('amount', 'Amount', 'number'), ('matched', 'Matched', 'text')], rows)]}
    if rec:
        out['reconciliation'] = {'book': money(rec['book']), 'statement': money(o.closing), 'outstanding_in': money(rec['outstanding_in']),
                                 'outstanding_out': money(rec['outstanding_out']), 'unmatched_statement': money(rec['unmatched_statement'])}
    return out


# ------------------------------------------------------------------ years, VAT, corporate tax
def a_close_year(o, request, f):
    e = run(lambda: S.close_year(o, request.user))
    return {'message': f'{o.name} closed' + (f' – result to retained earnings by {e.number}.' if e else '.')}


def year_check(o, request, old):   # v1.79.3 years with their own start and end (Sage 200 Evolution)
    if o.end <= o.start:
        raise AppError('The year ends before it starts.', 'end')
    if (o.end - o.start).days > 550:
        raise AppError('A financial year is at most 18 months.', 'end')
    clash = FiscalYear.objects.filter(start__lte=o.end, end__gte=o.start).exclude(pk=o.pk).first()
    if clash:
        raise AppError(f'The dates overlap {clash.name} ({clash.start:%d/%m/%Y} – {clash.end:%d/%m/%Y}).', 'start')
    if old is not None and (old.start != o.start or old.end != o.end):
        if old.status != 'open':
            raise AppError('A closed year keeps its dates.')
        if EntryLine.objects.filter(posted=True, date__gte=min(old.start, o.start), date__lte=max(old.end, o.end)).exclude(
                date__gte=max(old.start, o.start), date__lte=min(old.end, o.end)).exists():
            raise AppError('There are postings in the days that would leave or join the year.')


def year_saver(o, request, creating, old):
    o.save()
    if old is not None and (old.start != o.start or old.end != o.end):
        o.periods.all().delete()
    S.build_periods(o)
    return o


def period_check(o, request, old):
    if old is not None and o.end != old.end:
        run(lambda: S.change_period_end(old, o.end))


def postright_check(o, request, old):
    if PostingRight.objects.filter(user_id=o.user_id).exclude(pk=o.pk).exists():
        raise AppError(f'{o.user} has a line already – open it and change it.', 'user')
    if o.date_from and o.date_to and o.date_to < o.date_from:
        raise AppError('"Up to" is before "from".', 'date_to')


def a_lock_modules(o, request, f):   # v1.79.3
    mods = [m for m, _ in S.MODULES if f.b(m)]
    lock = not f.b('unlock')
    if not mods:
        raise AppError('Tick at least one module.')
    n = S.lock_modules(o, f.dt('upto'), mods, lock)
    names = ', '.join(S.MODULE_LABEL[m].split(' (')[0].lower() for m in mods)
    upto = f.dt('upto') or o.end
    app.event('year', o.pk, f'{"Locked" if lock else "Unlocked"} {names} in {n} period(s) up to {upto:%d/%m/%Y}', request.user)
    return {'message': f'{"Locked" if lock else "Unlocked"} {names} in {n} period(s) up to {upto:%d/%m/%Y}.'}


def a_reopen_year(o, request, f):   # v1.79.3
    n = run(lambda: S.reopen_year(o, request.user))
    app.event('year', o.pk, f'Reopened – {n} year-end entr{"y" if n == 1 else "ies"} reversed. {f.s("note")}'.strip(), request.user)
    return {'message': f'{o.name} reopened – {n} year-end entr{"y" if n == 1 else "ies"} reversed. Close the year again when the adjustments are in.'}


def a_revalue(o, request, f):
    res = run(lambda: S.revalue(f.dt('date', True), request.user))
    return {'message': 'Nothing in foreign currency to revalue.' if not res else f'Revaluation {res[0].number} posted, reversed the next day by {res[1].number}.'}


def a_outbox(o, request, f):
    n, errs = 0, []
    for b in S.outbox_waiting():
        try:
            S.import_outbox(b, request.user, make_missing=f.b('make_missing'))
            n += 1
        except S.LedgerError as e:
            errs.append(f'{b.number or b.pk}: {e.message}')
    return {'message': f'{n} journal(s) of the other apps posted.' + (' Not posted: ' + '; '.join(errs[:5]) if errs else '')}


def vat_defaults(o, request):
    if not o.start or not o.end:
        o.start, o.end = S.vat_period(today())


def vat_extra(o, request):
    rows, due = S.vat201(o.start, o.end, o.adjustments)
    return {'due': money(due), 'tables': [tbl('VAT 201', [('box', 'Box', 'text'), ('label', 'Description', 'text'), ('amount', 'Amount (AED)', 'number'),
                                                          ('vat', 'VAT (AED)', 'number'), ('adjustment', 'Adjustment (AED)', 'number')],
                                               [{**r, 'amount': money(r['amount']), 'vat': money(r['vat']), 'adjustment': money(r['adjustment'])} for r in rows])]}


def a_file_vat(o, request, f):
    run(lambda: S.file_vat(o, request.user, f.s('reference')))
    return {'message': f'Filed: {o.due:,.2f} {"payable" if o.due >= 0 else "refundable"}; the VAT accounts are cleared to "VAT payable to the FTA".'}


def ct_extra(o, request):
    c = S.corporate_tax(o.year)
    rows = [{'line': 'Revenue', 'amount': money(c['revenue'])}, {'line': 'Accounting profit before tax', 'amount': money(c['profit'])}]
    rows += [{'line': a['label'], 'amount': money(a['amount'])} for a in c['adjustments']]
    rows += [{'line': 'Taxable income', 'amount': money(c['taxable'])}, {'line': 'Corporate tax', 'amount': money(c['tax'])}]
    return {'note': c['note'], 'tables': [tbl('Corporate tax computation', [('line', 'Line', 'text'), ('amount', 'AED', 'number')], rows)]}


def a_ct_calc(o, request, f):
    c = S.corporate_tax(o.year)
    o.revenue, o.profit, o.adjustments, o.taxable, o.tax, o.sbr = c['revenue'], c['profit'], [{'label': a['label'], 'amount': str(a['amount'])} for a in c['adjustments']], c['taxable'], c['tax'], c['sbr']
    o.save()
    return {'message': f'Taxable income {c["taxable"]:,.2f}; corporate tax {c["tax"]:,.2f}.'}


def a_ct_book(o, request, f):
    if o.entry_id:
        raise AppError('The tax is booked already.')
    if not o.tax:
        raise AppError('No corporate tax to book.')
    from .treasury import _company_today
    if o.year.end > _company_today():   # v1.106.9 the entry is dated the year end: booked once the year has ended, not a day still to come
        raise AppError(f'The tax year {o.year} ends on {o.year.end:%d/%m/%Y}: book its corporate tax after the year end.')
    j = Journal.objects.filter(kind='general').order_by('id').first()
    e = run(lambda: S.make_entry(j, o.year.end, [{'account': S.account('ct_expense'), 'debit': o.tax, 'description': f'Corporate tax {o.year}'},
                                                 {'account': S.account('ct_payable'), 'credit': o.tax, 'description': f'Corporate tax {o.year}'}],
                                 narration=f'Corporate tax {o.year}', source='closing', user=request.user, manager=True, prior_year=app.any(request, *MGR)))
    o.entry = e
    o.save(update_fields=['entry'])
    return {'message': f'Booked by {e.number}.'}


# ------------------------------------------------------------------ registers
R = app.reg
R(Reg('account', GLAccount, 'Account', 'Chart of accounts', 'Setup',
      cols=('code', 'name', 'group', 'type', 'parent', 'control', 'currency', 'tax', 'ct_treatment', 'is_heading', 'is_active'),
      form=('code', 'name', 'name_ar', 'group', 'parent', 'is_heading', 'control', 'currency', 'reconcile', 'tax', 'ct_treatment', 'cost_centre_required', 'branch',
            'posting', 'group_code', 'local_code', 'is_active', 'notes'),
      manage=MGR, view=ALL, search=('code', 'name', 'name_ar'), filters=('group', 'type', 'control', 'ct_treatment', 'is_heading', 'is_active'), title='code', subtitle='name',
      check=acc_check, extra=acc_extra, info=('type',), ordering=('code',), children=(('Dimensions', 'accdim', 'account'),),
      help='The accounts of the books, grouped for the balance sheet and the profit and loss. Corporate tax: how each account counts in the computation.'))
app.regs['account'].local_cols = {'name': 'name_ar'}   # v1.83.1.4: Arabic readers see the Arabic account names
R(Reg('tax', Tax, 'Tax', 'Taxes (VAT)', 'Setup', cols=('code', 'name', 'use', 'treatment', 'rate', 'recoverable', 'account', 'is_active'),
      form=('code', 'name', 'use', 'treatment', 'rate', 'recoverable', 'account', 'rc_account', 'split_account', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'),
      filters=('use', 'treatment', 'is_active'), title='code', subtitle='name',
      help='VAT codes: standard rated, zero rated, exempt, out of scope, reverse charge, imported goods, blocked input tax. Each line of an invoice or bill takes one; the VAT 201 boxes follow.'))
R(Reg('journal', Journal, 'Journal', 'Journals and bank accounts', 'Setup', cols=('code', 'name', 'kind', 'account', 'currency', 'iban', 'is_active'),
      form=('code', 'name', 'kind', 'account', 'pdc_account', 'currency', 'iban', 'branch', 'is_active'), manage=MGR, view=ALL, search=('code', 'name', 'iban'),
      filters=('kind', 'is_active'), title='code', subtitle='name',
      actions=[Act('outbox', 'Post the journals of the other apps', a_outbox, lambda o, r: o.kind == 'outbox' and app.any(r, *ACC), style='primary',
                   fields=(('make_missing', 'Add accounts that are not in the chart yet', 'bool', False),), long=True)],
      help='Sales, purchases, bank, cash and general journals. A bank or cash journal is the bank account (its GL account, IBAN, currency, post-dated cheques account).'))
# v1.101.2 (#231) bank connections: host-to-host (SFTP) and the Open Finance provider slot
from .models import BankChannel, BankExchange   # noqa: E402
from . import h2h as H2H   # noqa: E402


def h2h_run(fn):
    try:
        return fn()
    except H2H.H2HError as e:
        raise AppError(e.message, e.field)


def channel_check(o, request, old=None):
    if o.protocol == 'openfin' and o.enabled:
        raise AppError('Open Finance stays off until the company has a contract with a provider licensed by the Central Bank and its interface is confirmed '
                       '(CBUAE Open Finance Regulation) – use host-to-host with your bank meanwhile.', 'enabled')
    if o.protocol == 'sftp' and o.enabled and not (o.host and o.username and o.host_key):
        raise AppError("Enter the bank's server, the user name and the bank's host key fingerprint before switching it on.", 'enabled')
    if o.journal_id and o.journal.kind != 'bank':
        raise AppError('Choose a bank account (a bank journal).', 'journal')


def a_ch_secret(o, request, f):
    sec = f.s('secret')
    if not sec:
        raise AppError('Enter the password or paste the private key.', 'secret')
    o.secret = H2H.seal(sec)
    o.key_passphrase = H2H.seal(f.s('passphrase')) if f.s('passphrase') else ''
    o.save(update_fields=['secret', 'key_passphrase'])
    app.event('channel', o.pk, 'Sign-in secret saved (encrypted)', request.user)
    return {'message': 'Saved encrypted – it is never shown again.'}


def a_ch_test(o, request, f):
    res = h2h_run(lambda: H2H.test(o))
    app.event('channel', o.pk, f'Connection tested: {res}', request.user)
    return {'message': "Connected to the bank's server; folders: " + (', '.join(f'{k} {v} file(s)' for k, v in res.items()) or 'none set') + '.'}


def a_ch_fetch(o, request, f):
    res = h2h_run(lambda: H2H.fetch(o, request.user))
    app.event('channel', o.pk, f'Fetched: {res}', request.user)
    return {'message': f"{res['statements']} statement(s) and {res['status']} status file(s) taken in; {res['skipped']} taken before"
                       + (f"; not read: {'; '.join(res['errors'][:3])}" if res['errors'] else '') + '.'}


R(Reg('channel', BankChannel, 'Bank connection', 'Bank connections', 'Setup',
      cols=('journal', 'protocol', 'host', 'username', 'enabled', 'last_fetch'),
      form=('journal', 'protocol', 'host', 'port', 'username', 'auth', 'host_key', 'out_dir', 'in_dir', 'status_dir', 'statement_format', 'payment_layout',
            'provider', 'enabled', 'note', 'is_active'),
      manage=MGR, view=ALL, search=('host', 'username', 'journal__name'), filters=('protocol', 'enabled'), title='journal', subtitle='protocol', files=False,
      check=channel_check, info=('last_fetch',), children=(('Files exchanged', 'exchange', 'channel'),),
      actions=[Act('secret', 'Password / key', a_ch_secret, lambda o, r: o.protocol == 'sftp' and app.any(r, *MGR),
                   fields=(('secret', 'Password, or the private key (OpenSSH / PEM)', 'textarea', True), ('passphrase', 'Key passphrase (if any)', 'text', False))),
               Act('test', 'Test the connection', a_ch_test, lambda o, r: o.protocol == 'sftp' and bool(o.secret) and app.any(r, *MGR)),
               Act('fetch', 'Fetch statements now', a_ch_fetch, lambda o, r: o.protocol == 'sftp' and o.enabled and app.any(r, *ACC), style='primary')],
      help="Host-to-host with your bank: payment files of the supplier payment runs go to the bank's folder, statements and payment status files come "
           "back every hour (and on Fetch). The password or key is kept encrypted; the bank's host key is checked on each connection. Open Finance (UAE) "
           "is only through a provider licensed by the Central Bank – it stays off until such a provider is contracted."))
R(Reg('exchange', BankExchange, 'File exchanged', 'Files exchanged', 'Setup', cols=('at', 'kind', 'file_name', 'size', 'ok', 'text'), form=(),
      manage=MGR, view=ALL, create='none', child_of='channel', search=('file_name', 'text'), filters=('kind', 'ok'), title='file_name', files=False,
      edit_when=lambda o: False))
# v1.105.4 (wizard check): no model here – tied to Journal it became the list of EVERY journal field of Accounting (journal entries, invoices,
# bills, payments …): a journal entry offered only the bank journal, never the general journal. The bank connection checks the kind itself.
app.option('bank-journals', lambda: Journal.objects.filter(kind='bank', is_active=True), lambda x: f'{x.code} {x.name}', ('code', 'name', 'iban'))
R(Reg('costcentre', CostCentre, 'Cost centre', 'Cost centres', 'Setup', cols=('code', 'name', 'parent', 'branch', 'is_active'),
      form=('code', 'name', 'parent', 'branch', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active',), title='code', subtitle='name',
      help='Departments, projects or activities the income and costs are analysed by.'))
R(Reg('year', FiscalYear, 'Financial year', 'Financial years', 'Setup', cols=('name', 'start', 'end', 'status'), form=('name', 'start', 'end'),
      manage=MGR, view=ALL, search=('name',), filters=('status',), title='name', children=(('Periods', 'period', 'year'),),
      check=year_check, saver=year_saver,
      actions=[Act('revalue', 'Exchange revaluation', a_revalue, lambda o, r: o.status == 'open' and app.any(r, *MGR), fields=(('date', 'At', 'date', True),)),
               Act('close', 'Close the year', a_close_year, when(('open',), *MGR), style='danger',
                   confirm='Income and expenses go to retained earnings and the periods close. Check the trial balance first.'),
               Act('locks', 'Lock or unlock modules', a_lock_modules, lambda o, r: app.any(r, *MGR),
                   fields=(('upto', 'In periods ending on or before (empty: whole year)', 'date', False),
                           ('gl', 'General ledger', 'bool', False), ('ar', 'Customers', 'bool', False), ('ap', 'Suppliers', 'bool', False),
                           ('bank', 'Bank and cash', 'bool', False), ('apps', 'Other ZEO apps', 'bool', False), ('unlock', 'Unlock instead of lock', 'bool', False))),
               Act('reopen', 'Reopen the year', a_reopen_year, when(('closed',), *MGR), style='danger', fields=(('note', 'Reason', 'text', True),),
                   confirm='The year-end entry and the retained-earnings adjustments are reversed and the periods open again. Only the latest closed year can be reopened.')],
      help='The financial years and their twelve periods; the year end closes the profit and loss into retained earnings. With "Allow posting to closed years" '
           'on (Accounting setup) the finance manager may post a journal entry into a closed year – its profit or loss goes to retained earnings at once. '
           'The latest closed year can also be reopened.'))
R(Reg('period', Period, 'Period', 'Periods', 'Setup', cols=('year', 'number', 'start', 'end', 'status', 'lock_gl', 'lock_ar', 'lock_ap', 'lock_bank', 'lock_apps'),
      form=('end', 'status', 'lock_gl', 'lock_ar', 'lock_ap', 'lock_bank', 'lock_apps'), manage=MGR, view=ALL,
      create='none',   # v1.106.8 fix (field check): periods are made by the financial year – "New period" saved nothing ("A required value is missing")
      child_of='year', search=(), filters=('status',), title='start', files=False, check=period_check,
      help='Open: everyone posts. Closed: only the finance manager. Locked: nobody. A locked module (general ledger, customers, suppliers, bank and cash, '
           'other ZEO apps) takes no postings in the period. Users with "may post in locked periods" in Posting rights are not stopped. '
           'Changing a period end moves the start of the next period.'))
R(Reg('postright', PostingRight, 'Posting right', 'Posting rights by user', 'Setup',
      cols=('user', 'allow_locked', 'periods_back', 'periods_ahead', 'date_from', 'date_to', 'is_active'),
      form=('user', 'allow_locked', 'periods_back', 'periods_ahead', 'date_from', 'date_to', 'lock_gl', 'lock_ar', 'lock_ap', 'lock_bank', 'lock_apps', 'is_active', 'notes'),
      manage=MGR, view=ACC, search=('user__username', 'user__email'), filters=('is_active',), title='user', files=False, deletable=True, check=postright_check,
      help='Per user, like Sage 200 Evolution agents: post in locked periods and modules or not, how many periods back and ahead, a date range, '
           'and modules the user may not post in. Users without a line follow the period and module locks only.'))
R(Reg('fxrate', FxRate, 'Exchange rate', 'Exchange rates', 'Setup', cols=('currency', 'date', 'rate'), form=('currency', 'date', 'rate'), manage=ACC, view=ALL,
      search=('currency',), filters=('currency',), title='currency', subtitle='date', files=False,
      help='1 unit of the currency in the company currency, from a date.'))
R(Reg('budget', Budget, 'Budget', 'Budgets', 'Setup', cols=('name', 'year', 'account', 'cost_centre', 'total'), form=('name', 'year', 'account', 'cost_centre', 'amounts', 'total'),
      manage=MGR, view=ALL, search=('name', 'account__code', 'account__name'), filters=('year', 'cost_centre'), title='name',
      help='Budget per account (and cost centre) and month; Reports › Budget against actual.'))
# v1.79.4 financial report designer: statements laid out to the customer's requirement (ZeoLedger/designer.py)
from . import designer as FR   # noqa: E402
from .models import FinReport   # noqa: E402


def fr_defaults(o, request):
    if not o.lines and not o.columns:   # a new design starts from the template of its basis
        lines, cols = FR.TEMPLATES['board_bs' if o.basis == 'position' else 'mgmt_pl'][2:]
        o.lines, o.columns = [dict(x) for x in lines], [dict(x) for x in cols]


def fr_check(o, request, old):
    for ln in o.lines or []:
        if isinstance(ln, dict) and ln.get('ref'):
            ln['ref'] = str(ln['ref']).strip().upper()
    errs = FR.check(o.lines, o.columns)
    if errs:
        raise AppError(' '.join(errs[:6]))


def fr_extra(o, request):
    """the report link and a preview of this year to date"""
    out = {'open_report': f'/main-sidebar/report-options/r/gl-fr-{o.pk}', 'open_report_label': 'Open the report'}
    try:
        t = today()
        y = S.fiscal_year_of(t, make=False)
        f = y.start if (y and o.basis == 'period') else (y.start if y else t.replace(month=1, day=1))
        cols, rows, extra = FR.compute(o, f, t, page='/main-sidebar/zeo-ledger/')
        out['preview'] = {'columns': [{'key': c[0], 'label': c[1], 'type': c[2]} for c in cols], 'rows': rows[:80],
                          'note': f'Preview {f:%d/%m/%Y} – {t:%d/%m/%Y}' if o.basis == 'period' else f'Preview as at {t:%d/%m/%Y}'}
    except Exception as exc:   # noqa: BLE001 – the design is still being written
        out['preview'] = {'columns': [], 'rows': [], 'note': f'No preview: {str(exc)[:160]}'}
    return out


def a_fr_template(o, request, f):
    k = f.s('template') or ''   # v1.105.3 (multi-branch test): f.get – "Start from a template" was a server error
    if k not in FR.TEMPLATES:
        raise AppError('Pick a template.')
    title, basis, lines, cols = FR.TEMPLATES[k]
    o.basis, o.lines, o.columns = basis, [dict(x) for x in lines], [dict(x) for x in cols]
    o.save(update_fields=['basis', 'lines', 'columns'])
    return {'message': f'Lines and columns replaced by "{title}". Change them to the customer\'s layout.'}


R(Reg('finreport', FinReport, 'Financial report design', 'Financial report designer', 'Setup',
      cols=('name', 'basis', 'section', 'scale', 'is_active'),
      form=('name', 'name_ar', 'basis', 'section', 'subtitle', 'scale', 'show_codes', 'hide_zero', 'lines', 'columns', 'notes', 'is_active'),
      manage=MGR, view=ALL, search=('name', 'section'), filters=('basis', 'is_active'), title='name', subtitle='subtitle',
      defaults=fr_defaults, check=fr_check, extra=fr_extra, deletable=True, files=False,
      tables={'lines': FR.LINE_COLS, 'columns': FR.COLUMN_COLS},
      actions=[Act('template', 'Start from a template', a_fr_template, lambda o, r: app.any(r, *MGR),
                   fields=(('template', 'Template (replaces the lines and columns)', 'choice:' + FR.template_choices(), True),),
                   confirm='The lines and columns of this design are replaced.')],
      help='Lay out a profit and loss, balance sheet or any statement the way the customer wants it. Lines from top to bottom: Accounts = '
           '4000-4999, 61* (codes starting 61), group:revenue, type:expense, !4500 (leave out), profit (the profit not yet closed, for a '
           'balance sheet); Formula = the refs of lines above, e.g. REV - COS or GP / REV * 100. Sign: natural shows income, liabilities and '
           'equity positive. Columns: this period, last year, previous period, year to date, budget, variance (column a − b), variance %, '
           '% of a line. Each design is a report under Reports with drill down, Excel and PDF on the letterhead.'))
R(Reg('recurring', Recurring, 'Recurring entry', 'Recurring entries', 'Setup', cols=('name', 'journal', 'every', 'next_date', 'end_date', 'auto_post', 'is_active'),
      form=('name', 'journal', 'every', 'next_date', 'end_date', 'currency', 'lines', 'auto_post', 'is_active'), manage=ACC, view=ALL, search=('name',),
      filters=('every', 'is_active'), title='name',
      tables={'lines': [('account', 'Account code', 'text'), ('debit', 'Debit', 'decimal'), ('credit', 'Credit', 'decimal'), ('description', 'Description', 'text'),
                        ('cost_centre', 'Cost centre code', 'text')]},
      help='Rent, depreciation, accruals made every month, quarter or year on their date (drafts, or posted).'))

# ------------------------------------------------------------------ v1.83.1 dimensions (#149) and reporting hierarchies (#148)
def dimtype_check(o, request, old):
    o.code = (o.code or '').strip().upper()
    if not o.code:
        raise AppError('Give the dimension a code (DEPT, CC, PRJ …).', 'code')
    if not 1 <= int(o.slot or 0) <= 6:
        raise AppError('The slot is 1 to 6.', 'slot')
    if DimensionType.objects.filter(slot=o.slot).exclude(pk=o.pk).exists():
        raise AppError(f'Slot {o.slot} is taken by {DimensionType.objects.filter(slot=o.slot).exclude(pk=o.pk).first()}.', 'slot')
    if DimensionType.objects.filter(code=o.code).exclude(pk=o.pk).exists():
        raise AppError('This code is already used.', 'code')
    if old is not None and old.slot != o.slot and EntryLine.objects.filter(**{f'd{old.slot}__isnull': False}).exists():
        raise AppError('Lines are posted with this dimension – its slot cannot change.', 'slot')
    if o.levels and not isinstance(o.levels, list):
        raise AppError('Levels are a list of names from the bottom, e.g. Branch, Region.', 'levels')
    DM.forget()


def dimtype_saver(o, request, creating, old):
    o.save()
    DM.forget()
    if o.source != 'own':
        DM.sync(o)
    return o


def dimtype_extra(o, request):
    vals = list(o.values.all().select_related('parent'))
    kids = {}
    for v in vals:
        kids.setdefault(v.parent_id, []).append(v)
    rows = []
    names = DM.level_names(o)

    def height(v):
        return 0 if not kids.get(v.pk) else 1 + max(height(c) for c in kids[v.pk])

    def walk(v, depth):
        h = height(v)
        rows.append({'value': ('    ' * depth) + f'{v.code} {v.name}', 'level': names[h] if h < len(names) else f'Level {h + 1}',
                     'kind': 'level total' if kids.get(v.pk) else 'posting value', 'source': 'automatic' if v.source_id else 'own',
                     'lines': str(EntryLine.objects.filter(posted=True, **{f'd{o.slot}': v}).count()) if not kids.get(v.pk) else ''})
        for c in sorted(kids.get(v.pk, []), key=lambda x: x.code):
            walk(c, depth + 1)
    for r in sorted(kids.get(None, []), key=lambda x: x.code):
        walk(r, 0)
    return {'tables': [tbl('Values', [('value', 'Value (levels indented)', 'text'), ('level', 'Level', 'text'), ('kind', 'Kind', 'text'), ('source', 'From', 'text'), ('lines', 'Posted lines', 'text')], rows)]}


def a_dim_sync(o, request, f):
    n = DM.sync(o)
    return {'message': f'{n} new value(s) from {o.get_source_display()}.' if o.source != 'own' else 'This dimension has its own list – nothing to bring in.'}


def a_dim_backfill(o, request, f):
    n = DM.backfill(o)
    return {'message': f'{n} earlier line(s) now carry {o.name} (from their {"branch" if o.source == "branch" else "cost centre"}).'}


def dimval_check(o, request, old):
    o.code = (o.code or '').strip().upper()
    if not o.code:
        raise AppError('Give the value a code.', 'code')
    if DimensionValue.objects.filter(type=o.type_id, code=o.code).exclude(pk=o.pk).exists():
        raise AppError('This code is already used in this dimension.', 'code')
    if o.parent_id:
        if o.parent.type_id != o.type_id:
            raise AppError('The value it rolls up to must be of the same dimension.', 'parent')
        if o.pk and any(a.pk == o.pk for a in DM.ancestors(o.parent)):
            raise AppError('That would make a loop.', 'parent')
        if EntryLine.objects.filter(posted=True, **{f'd{o.parent.type.slot}': o.parent}).exists():
            raise AppError(f'{o.parent} has posted lines – a value with postings cannot become a level total.', 'parent')
    if old is not None and old.code != o.code and o.source_id:
        raise AppError('The code of a value fed from another list is kept.', 'code')


def accdim_check(o, request, old):
    if o.default_id and o.default.type_id != o.type_id:
        raise AppError('The default value must be a value of this dimension.', 'default')
    if o.default_id and DM.is_level(o.default):
        raise AppError('The default must be a value at the bottom, not a level total.', 'default')
    if o.rule == 'blocked' and o.default_id:
        raise AppError('A blocked dimension takes no default.', 'default')
    if AccountDimRule.objects.filter(account=o.account_id, type=o.type_id).exclude(pk=o.pk).exists():
        raise AppError('This account already has a rule for this dimension.', 'type')


def dimcheck_check(o, request, old):
    if o.when_value_id and o.when_value.type_id != o.when_type_id:
        raise AppError('The value must be a value of the "when" dimension.', 'when_value')
    if o.then_rule in ('only', 'not'):
        if not o.then_values:
            raise AppError('List the values (codes).', 'then_values')
        vals = [str(x.get('code') if isinstance(x, dict) else x).strip() for x in o.then_values]
        known = set(DimensionValue.objects.filter(type=o.then_type_id).values_list('code', flat=True))
        bad = [v for v in vals if v and v not in known]
        if bad:
            raise AppError(f'Not values of {o.then_type}: {", ".join(bad)}.', 'then_values')
        o.then_values = [{'code': v} for v in vals if v]   # kept as table rows (the screen edits them as a table)


def hier_extra(o, request):
    nodes, kids, depth = DM.tree(o)
    m, twice = DM.mapping(o)
    count = {}
    for _, n in m.items():
        count[n.pk] = count.get(n.pk, 0) + 1
    rows = []

    def walk(n):
        rows.append({'line': ('    ' * (depth.get(n.pk, 1) - 1)) + f'{n.code} {n.name}', 'level': str(depth.get(n.pk, 1)), 'accounts': n.accounts,
                     'mapped': str(count.get(n.pk) or 0) if not kids[n.pk] else ''})
        for c in kids[n.pk]:
            walk(c)
    for r in kids[None]:
        walk(r)
    missing, _ = DM.unmapped(o)
    probs = DM.check_hierarchy(o) + [f'{a} is in {len(h)} lines: {", ".join(x.code for x in h)}' for a, h in twice]
    return {'tables': [tbl('Lines', [('line', 'Line (levels indented)', 'text'), ('level', 'Level', 'text'), ('accounts', 'Accounts', 'text'),
                                     ('mapped', 'Accounts mapped', 'text')], rows),
                       tbl('Accounts in no line', [('code', 'Code', 'text'), ('account', 'Account', 'text')], [{'code': a.code, 'account': a.name} for a in missing]),
                       tbl('Problems', [('problem', 'Problem', 'text')], [{'problem': p} for p in probs])]}


def a_hier_check(o, request, f):
    missing, twice = DM.unmapped(o)
    probs = DM.check_hierarchy(o)
    if not missing and not twice and not probs:
        return {'message': 'Every account is in exactly one line – the hierarchy is complete.'}
    parts = []
    if missing:
        parts.append(f'{len(missing)} account(s) in no line: ' + ', '.join(a.code for a in missing[:15]) + (' …' if len(missing) > 15 else ''))
    if twice:
        parts.append(f'{len(twice)} account(s) in two lines: ' + ', '.join(a.code for a, _ in twice[:10]))
    parts += probs
    return {'message': ' · '.join(parts)}


def a_hier_from_groups(o, request, f):
    """a starter: one line per account type and group with the accounts of the group (the IFRS presentation of the chart)"""
    if o.nodes.exists():
        raise AppError('The hierarchy already has lines.')
    from .models import GROUPS, TYPES
    glabel = dict(GROUPS)
    seq = 10
    for tcode, tname in TYPES:
        top = HierarchyNode.objects.create(hierarchy=o, code=tcode.upper()[:30], name=tname, seq=seq, reverse_sign=tcode in ('liability', 'equity', 'income'))
        seq += 10
        for g in GLAccount.objects.filter(type=tcode, is_heading=False).values_list('group', flat=True).distinct().order_by('group'):
            codes = list(GLAccount.objects.filter(group=g, is_heading=False).values_list('code', flat=True).order_by('code'))
            HierarchyNode.objects.create(hierarchy=o, parent=top, code=f'{tcode[:3].upper()}-{g}'[:30], name=glabel.get(g, g), seq=seq,
                                         accounts=', '.join(codes)[:500], reverse_sign=top.reverse_sign)
            seq += 10
    return {'message': 'Lines made from the account groups – rename, regroup and add levels as you need.'}


def hnode_check(o, request, old):
    if o.parent_id and o.parent.hierarchy_id != o.hierarchy_id:
        raise AppError('The line above must be in the same hierarchy.', 'parent')
    if o.parent_id and o.pk:
        p_ = o.parent
        while p_ is not None:
            if p_.pk == o.pk:
                raise AppError('That would make a loop.', 'parent')
            p_ = p_.parent
    if HierarchyNode.objects.filter(hierarchy=o.hierarchy_id, code=o.code).exclude(pk=o.pk).exists():
        raise AppError('This code is already used in this hierarchy.', 'code')
    for a, b in DM.parse_accounts(o.accounts):
        if a > b:
            raise AppError(f'The range {a}-{b} runs backwards.', 'accounts')


DIMS_HELP = ('Analyse every ledger line by branch, department, cost centre, project, employee or your own list instead of making a new account for '
             'each combination. Values from another ZEO list come in automatically; give values a "rolls up to" for levels (Branch → Region).')
R(Reg('dimtype', DimensionType, 'Dimension', 'Dimensions', 'Setup', cols=('slot', 'code', 'name', 'source', 'in_display', 'seq', 'is_active'),
      form=('code', 'name', 'name_ar', 'source', 'slot', 'levels', 'in_display', 'seq', 'is_active', 'notes'), manage=MGR, view=ALL, search=('code', 'name'),
      filters=('source', 'is_active'), title='name', subtitle='code', check=dimtype_check, saver=dimtype_saver, extra=dimtype_extra,
      children=(('Values', 'dimvalue', 'type'),), ordering=('slot',), tables={'levels': [('name', 'Level name (from the bottom)', 'text')]},
      actions=[Act('sync', 'Bring in the values', a_dim_sync, lambda o, r: o.source != 'own' and app.any(r, *MGR)),
               Act('backfill', 'Fill earlier lines', a_dim_backfill, lambda o, r: o.source in ('branch', 'cost_centre') and app.any(r, *MGR),
                   confirm='Lines posted before this dimension existed get its value from their branch / cost centre. Nothing else changes.')],
      help=DIMS_HELP))
R(Reg('dimvalue', DimensionValue, 'Dimension value', 'Dimension values', 'Setup', cols=('type', 'code', 'name', 'parent', 'is_active'),
      form=('type', 'code', 'name', 'name_ar', 'parent', 'is_active'), manage=MGR, view=ALL, search=('code', 'name', 'name_ar'), filters=('type', 'is_active'),
      title='code', subtitle='name', check=dimval_check, info=('source_id',), child_of='dimtype',
      help='A value with values rolling up to it is a level total (a region, a division): lines take the values at the bottom.'))
R(Reg('accdim', AccountDimRule, 'Account dimension rule', 'Account dimension rules', 'Setup', cols=('account', 'type', 'rule', 'default'),
      form=('account', 'type', 'rule', 'default'), manage=MGR, view=ALL, search=('account__code', 'account__name'), filters=('type', 'rule'), title='account',
      check=accdim_check, child_of='account',
      help='Per account: a dimension required (a line without it is refused), optional or blocked, and the value taken when the line has none.'))
R(Reg('dimcheck', DimCheck, 'Cross-validation rule', 'Cross-validation rules', 'Setup',
      cols=('name', 'account_from', 'account_to', 'when_type', 'when_value', 'then_type', 'then_rule', 'is_active'),
      form=('name', 'account_from', 'account_to', 'when_type', 'when_value', 'then_type', 'then_rule', 'then_values', 'message', 'is_active'),
      manage=MGR, view=ALL, search=('name',), filters=('then_rule', 'is_active'), title='name', check=dimcheck_check,
      tables={'then_values': [('code', 'Value code', 'text')]},
      help='Checked on every line when it is posted. Example: accounts 6000–6999 with branch under REGION-UAE must have a department under COMMERCIAL or SUPPORT.'))
R(Reg('hierarchy', Hierarchy, 'Reporting hierarchy', 'Reporting hierarchies', 'Setup', cols=('code', 'name', 'kind', 'is_active'),
      form=('code', 'name', 'name_ar', 'kind', 'is_active', 'notes'), manage=MGR, view=ALL, search=('code', 'name'), filters=('kind', 'is_active'),
      title='code', subtitle='name', extra=hier_extra, children=(('Lines', 'hnode', 'hierarchy'),),
      actions=[Act('check', 'Check the mapping', a_hier_check, lambda o, r: app.any(r, *ALL)),
               Act('from_groups', 'Start from the account groups', a_hier_from_groups, lambda o, r: not o.nodes.exists() and app.any(r, *MGR))],
      help='Several trees over the same accounts – IFRS, management, Arabic, VAT, corporate tax, group. Lines at any depth; the bottom lines name '
           'their accounts (codes and ranges). Reports › "Report by hierarchy" shows any level with subtotals. Lines can be imported from Excel.'))
R(Reg('hnode', HierarchyNode, 'Hierarchy line', 'Hierarchy lines', 'Setup', cols=('hierarchy', 'code', 'name', 'parent', 'seq', 'accounts'),
      form=('hierarchy', 'parent', 'code', 'name', 'name_ar', 'seq', 'accounts', 'reverse_sign'), manage=MGR, view=ALL, search=('code', 'name', 'accounts'),
      filters=('hierarchy',), title='code', subtitle='name', check=hnode_check, child_of='hierarchy', ordering=('hierarchy', 'seq', 'code'),
      help='Accounts: codes and ranges, e.g. "4100-4199, 4300". Only the bottom lines take accounts; a line adds up the lines under it.'))

R(Reg('entry', Entry, 'Journal entry', 'Journal entries', 'Books',
      cols=('number', 'date', 'journal', 'reference', 'narration', 'partner', 'total', 'source', 'status'),
      form=('journal', 'date', 'reference', 'narration', 'partner', 'currency', 'rate', 'branch', 'auto_reverse'),
      manage=ACC, view=VIEW, search=('number', 'reference', 'narration'), filters=('journal', 'status', 'source', 'partner', 'branch'), title='number', subtitle='narration',
      defaults=entry_defaults, check=entry_check, edit_when=lambda o: o.status == 'draft', extra=entry_extra, deletable=True,
      info=('total', 'source', 'source_ref', 'reversal_of', 'posted_at', 'posted_by'), children=(('Lines', 'eline', 'entry'), ('Reversals', 'entry', 'reversal_of')),
      actions=[Act('post', 'Post', a_post_entry, when(('draft',), *ACC), style='primary', confirm='A posted entry is never changed – it is corrected by reversing it.'),
               Act('reverse', 'Reverse', a_reverse_entry, lambda o, r: o.status == 'posted' and app.any(r, *ACC), style='danger',
                   fields=(('date', 'Reversal date (empty: the entry date)', 'date', False), ('note', 'Why', 'text', True))),
               Act('copy', 'Copy', a_copy_entry, lambda o, r: app.any(r, *ACC))],
      help='Every entry of the books. Post to put it in the ledger; reverse to correct.'))
R(Reg('eline', EntryLine, 'Line', 'Lines', 'Books', cols=('account', 'partner', 'cost_centre', 'description', 'debit', 'credit', 'tax', 'vat_box'),
      form=('entry', 'account', 'partner', 'cost_centre', 'branch', 'description', 'debit', 'credit', 'currency', 'amount_currency', 'tax', 'tax_base', 'vat_box', 'emirate', 'due_date'),
      manage=ACC, view=VIEW, child_of='entry', search=('description', 'account__code', 'account__name'), filters=(), title='account',
      defaults=eline_defaults, check=eline_check, edit_when=lambda o: o.entry.status == 'draft', files=False, deletable=True))

R(Reg('doc', Document, 'Invoice / bill', 'Invoices and bills', 'Sales and purchases',
      cols=('number', 'kind', 'date', 'partner', 'supplier_ref', 'due_date', 'currency', 'net', 'vat', 'total', 'balance', 'status'),
      form=('kind', 'partner', 'date', 'supply_date', 'payment_term', 'due_date', 'supplier_ref', 'reference', 'original', 'currency', 'rate', 'emirate', 'journal',
            'branch', 'notes'),
      manage=ACC, view=VIEW, create=('gl_ar', 'gl_ap'), search=('number', 'supplier_ref', 'reference', 'partner__name'),
      filters=('kind', 'status', 'partner', 'emirate', 'currency', 'einv_status', 'branch'), title='number', subtitle='partner',
      defaults=doc_defaults, check=doc_check, saver=doc_saver, edit_when=lambda o: o.status == 'draft', extra=doc_extra, deletable=True, pdf='Tax invoice',
      info=('bill_to_name', 'bill_to_address', 'bill_to_trn', 'ship_to_address', 'sold_to_name',   # v1.89.0 (#196)
            'net', 'vat', 'total', 'balance', 'total_base', 'entry', 'einv_type', 'einv_uuid', 'einv_status', 'source', 'source_ref'),
      children=(('Lines', 'dline', 'doc'), ('Credit / debit notes', 'doc', 'original')),
      actions=[Act('post', 'Post', a_post_doc, lambda o, r: o.status == 'draft' and app.any(r, *(AR if o.sale else AP)), style='primary',
                   confirm='Posting books the document; it is then corrected by a credit / debit note or by cancelling it.'),
               Act('pay', 'Register payment', a_pay, lambda o, r: o.status in ('posted', 'part_paid') and o.kind in ('invoice', 'bill', 'credit', 'debit') and app.any(r, *(AR if o.sale else AP)),
                   fields=(('amount', 'Amount (empty: all open)', 'decimal', False), ('date', 'Date', 'date', False), ('journal', 'Bank / cash', 'opt:banks', False),
                           ('method', 'Method', 'choice:transfer=Bank transfer|cheque=Cheque|cash=Cash|card=Card', False), ('reference', 'Reference', 'text', False),
                           ('extra', 'Keep the rest on the partner\'s account (more than the open amount)', 'bool', False))),
               Act('note', 'Credit / debit note', a_note, lambda o, r: o.status in ('posted', 'part_paid', 'paid') and o.kind in ('invoice', 'bill') and app.any(r, *ACC)),
               Act('einvoice', 'E-invoice file (PINT AE)', a_einvoice, lambda o, r: o.sale and o.status != 'draft' and S.settings().einvoicing and app.any(r, *AR)),
               Act('cancel', 'Cancel', a_cancel_doc, lambda o, r: (o.status == 'posted' or (o.kind in ('credit', 'debit') and o.original_id and o.status in ('part_paid', 'paid')))
                   and app.any(r, *ACC), style='danger',   # v1.105.3 a note that settled its original can be cancelled
                   fields=(('date', 'Reversal date (empty: the document date)', 'date', False), ('note', 'Why', 'text', True)))],
      help='Customer invoices and credit notes, supplier bills and debit notes, with VAT by line and the place of supply for VAT 201.'))
R(Reg('dline', DocumentLine, 'Line', 'Lines', 'Sales and purchases', cols=('product', 'description', 'account', 'qty', 'uom', 'price', 'discount', 'tax', 'net', 'vat', 'cost_centre'),
      form=('doc', 'row_type', 'product', 'description', 'account', 'qty', 'uom', 'price', 'discount', 'tax', 'cost_centre'), manage=ACC, view=VIEW, create=('gl_ar', 'gl_ap'), child_of='doc',
      search=('description', 'product__name'), filters=(), title='description', defaults=dline_defaults, check=dline_check, saver=dline_saver,
      edit_when=lambda o: o.doc.status == 'draft', files=False, deletable=True, info=('net', 'vat')))
R(Reg('payment', Payment, 'Receipt / payment', 'Receipts and payments', 'Bank and cash',
      cols=('number', 'kind', 'date', 'partner', 'journal', 'method', 'amount', 'currency', 'cheque_no', 'cheque_date', 'unallocated', 'status'),
      form=('kind', 'partner', 'date', 'journal', 'to_journal', 'to_amount', 'method', 'amount', 'currency', 'rate', 'cheque_no', 'cheque_date', 'cheque_bank', 'reference', 'branch', 'notes'),
      manage=ACC, view=VIEW, create=('gl_ar', 'gl_ap'), search=('number', 'reference', 'cheque_no', 'partner__name'),
      filters=('kind', 'status', 'method', 'journal', 'partner', 'branch'), title='number', subtitle='partner',
      defaults=pay_defaults, check=pay_check, edit_when=lambda o: o.status == 'draft', extra=pay_extra, deletable=True, pdf='Receipt voucher',
      info=('unallocated', 'entry', 'clear_entry'), children=(('Allocations', 'alloc', 'payment'),),
      actions=[Act('auto', 'Allocate to the oldest', a_auto, lambda o, r: o.status == 'draft' and o.kind != 'transfer' and o.partner_id and app.any(r, *ALL[:4])),
               Act('post', 'Post', a_post_pay, lambda o, r: o.status == 'draft' and app.any(r, *ALL[:4]), style='primary',
                   confirm='A cheque dated later is held as a post-dated cheque and goes to the bank on its date.'),
               Act('clear', 'Cheque cleared', a_clear, lambda o, r: o.status == 'pdc' and app.any(r, *ACC), fields=(('date', 'Cleared on (empty: the cheque date)', 'date', False),)),
               Act('bounce', 'Cheque returned', a_bounce, lambda o, r: o.method == 'cheque' and o.status in ('pdc', 'posted', 'cleared') and app.any(r, *ACC), style='danger',
                   fields=(('date', 'Returned on', 'date', False), ('note', 'Reason', 'text', True))),
               Act('reverse', 'Reverse', a_reverse_pay, lambda o, r: o.status in ('posted', 'pdc', 'cleared') and app.any(r, *ACC), style='danger',
                   fields=(('date', 'Reversal date', 'date', False),))],
      help='Money received from customers and paid to suppliers, allocated to their invoices and bills; post-dated cheques held until their date; transfers between bank accounts.'))
R(Reg('alloc', Allocation, 'Allocation', 'Allocations', 'Bank and cash', cols=('doc', 'amount', 'discount', 'fx_diff'), form=('payment', 'doc', 'amount', 'discount'), manage=ACC,
      view=VIEW, create=('gl_ar', 'gl_ap'), child_of='payment', search=('doc__number',), filters=(), title='doc', check=alloc_check, saver=alloc_save,
      files=False, deletable=True, info=('fx_diff',),
      # v1.107.15 a NEW allocation under a posted receipt / payment with money still on account is open (1.107.2 G9, the late
      # allocation): the 1.107.10 rule "no + Add under a locked parent" (engine._child_open) read the draft-only rule and hid "+ Add",
      # so a receipt posted before its invoice could never be applied – the invoice stayed open and the money sat on account
      edit_when=lambda o: o.payment.status == 'draft' or (o.pk is None and _late_alloc(o))))
R(Reg('statement', BankStatement, 'Bank statement', 'Bank statements', 'Bank and cash', cols=('journal', 'number', 'date', 'opening', 'closing', 'status'),
      form=('journal', 'number', 'date', 'opening', 'closing'), manage=ACC, view=VIEW, search=('number',), filters=('journal', 'status'), title='number',
      extra=stmt_extra, children=(('Lines', 'bline', 'statement'),),
      actions=[Act('match', 'Match automatically', a_match, when(('open',), *ACC), style='primary'),
               Act('book', 'Book a line (charges, interest)', a_book, when(('open',), *ACC), fields=(('line', 'Statement line id', 'int', True), ('account', 'Account', 'opt:accounts', True))),
               Act('done', 'Reconciled', a_done, when(('open',), *ACC))],
      help='The bank statement lines matched with the book: by amount and date (and reference), charges and interest booked from the line.'))
R(Reg('bline', BankLine, 'Statement line', 'Statement lines', 'Bank and cash', cols=('date', 'description', 'reference', 'amount', 'matched'),
      form=('statement', 'date', 'description', 'reference', 'amount'), manage=ACC, view=VIEW, child_of='statement', search=('description', 'reference'), filters=('matched',),
      title='description', files=False, deletable=True, info=('matched',)))
R(Reg('vat', VatReturn, 'VAT return', 'VAT returns', 'Tax', cols=('start', 'end', 'due', 'status', 'filed_at', 'reference'), form=('start', 'end', 'adjustments'),
      manage=MGR, view=ACC, search=('reference',), filters=('status',), title='start', subtitle='end', defaults=vat_defaults, extra=vat_extra,
      edit_when=lambda o: o.status == 'draft', info=('due', 'entry'),
      actions=[Act('file', 'Filed with the FTA', a_file_vat, when(('draft',), *MGR), style='primary', fields=(('reference', 'FTA reference', 'text', False),),
                   confirm='The VAT accounts are cleared into "VAT payable to the FTA" at the end of the period.')],
      help='VAT 201 from the posted invoices, bills and journals: standard-rated supplies by emirate, reverse charge, zero rated, exempt, imports, expenses. Due 28 days after the period.'))
R(Reg('ct', CtReturn, 'Corporate tax', 'Corporate tax', 'Tax', cols=('year', 'revenue', 'profit', 'taxable', 'tax', 'sbr', 'status'), form=('year',),
      manage=MGR, view=ACC, search=(), filters=('status',), title='year', extra=ct_extra, info=('revenue', 'profit', 'taxable', 'tax', 'sbr', 'entry'),
      actions=[Act('calc', 'Calculate', a_ct_calc, when(('draft',), *MGR), style='primary'), Act('book', 'Book the tax', a_ct_book, when(('draft',), *MGR))],
      help='Accounting profit adjusted by each account\'s corporate-tax treatment; 0 % up to AED 375,000 of taxable income, 9 % above; small business relief when elected.'))


# ------------------------------------------------------------------ dashboard, my work, daily
def dashboard(request):
    # v1.105.3 (multi-branch test): the Accounting home showed the whole company to a user allowed some branches (cash, customers owe,
    # profit, VAT, drafts …) – now the branches the user may see (or ticked in the top bar), as the lists and reports
    # v1.106.9 (test 11): F1 customers owe / we owe suppliers include the open credit / debit notes (they tie to the receivable / payable
    # accounts and the ageing); F2 the cards open lists that add up to them; F3 the Branch picked on the dashboard drives every figure
    # (cash, profit, VAT, the ratios); F7 cash and balances as of today (postings dated later are left out)
    from zeo.appkit.engine import branch_ids as _bids
    pick = getattr(request, '_zeo_dash_branch', None)
    bids = [pick] if pick else _bids(request)
    ib = lambda qs: in_branches(qs, request)   # noqa: E731
    st = S.settings()
    t = today()
    y = S.fiscal_year_seen(t)   # v1.107.10 (QA 12) opening the dashboard saves nothing
    pl = S.profit_and_loss(y.start, t, branch=bids) if y else None
    # the bank and cash accounts of the branch (an account without a branch: of the whole company), each with its whole balance today –
    # the same as Daily cash position / Banking home for that branch
    jset = list(Journal.objects.filter(kind__in=('bank', 'cash'), is_active=True).exclude(account__isnull=True))
    from zeo.appkit.engine import branch_narrowed
    if pick:
        jset = [j for j in jset if j.branch_id == pick]
    elif bids is not None and branch_narrowed(request):   # an administrator's top-bar branches: their own accounts only
        jset = [j for j in jset if j.branch_id in bids]
    elif bids is not None:
        jset = [j for j in jset if not j.branch_id or j.branch_id in bids]
    from zeo.appkit.engine import unscoped as _unscoped
    banks = [{'label': str(j), 'value': round(float(_unscoped(S.balance)(j.account, date_to=t)), 2)} for j in jset]
    cash = sum((Decimal(str(x['value'])) for x in banks), Decimal(0))
    sign = Case(When(kind__in=('credit', 'debit'), then=Value(-1)), default=Value(1), output_field=DecimalField())
    openq = dict(status__in=('posted', 'part_paid'), date__lte=t)
    ar = ib(Document.objects.filter(kind__in=('invoice', 'credit'), **openq)).aggregate(s=Sum(DbF('balance') * sign))['s'] or 0
    ap = ib(Document.objects.filter(kind__in=('bill', 'debit'), **openq)).aggregate(s=Sum(DbF('balance') * sign))['s'] or 0
    overdue = ib(Document.objects.filter(kind='invoice', status__in=('posted', 'part_paid'), due_date__lt=t))
    pdc = ib(Payment.objects.filter(status='pdc'))
    vs, ve = S.vat_period(t)
    _, due = S.vat201(vs, ve, branch=bids)
    d_entries, d_docs = ib(Entry.objects.filter(status='draft')).count(), ib(Document.objects.filter(status='draft')).count()
    drafts = d_entries + d_docs
    cur = st.currency
    waiting = len(S.outbox_waiting())
    profit = {'label': tr('Profit this year ({0})', cur), 'value': f'{pl["net"]:,.2f}' if pl else '–', 'link': f'/main-sidebar/report-options/r/gl-profit-loss?from={y.start}&to={t}' if y else None}
    if waiting:   # v1.106.9 (F5) journals of Payroll / other apps not posted yet are not in the profit – say so on the card
        profit['hint'] = tr('{0} journal(s) from other apps not posted yet – not included', waiting)
        profit['tone'] = 'warn'
    # v1.106.13 (user request 3 Dec: "very user friendly") a card of a switched-off feature or of an app the company does not have is left out:
    # post-dated cheques only with the PDC feature (or cheques held), journals from other apps only when another app posts into Accounting
    try:
        from zeo.appkit import features as _feat
        pdc_on = _feat.on(app, 'pdc') or pdc.exists()
    except Exception:   # noqa: BLE001
        pdc_on = True
    try:
        from ZeoApps.services import active_keys as _ak
        others = bool(set(_ak()) - {'accounting', 'documents'}) or bool(waiting)
    except Exception:   # noqa: BLE001
        others = True
    out = {'cards': [{'label': tr('Cash and bank ({0})', cur), 'value': f'{cash:,.2f}', 'link': f'/main-sidebar/report-options/r/gl-cash-position?from={t}&to={t}'},
                      {'label': tr('Customers owe ({0})', cur), 'value': f'{ar:,.2f}', 'hint': tr('open invoices less open credit notes') + (tr(' – in credit: we owe customers') if ar < 0 else ''),
                       'link': f'r/doc?kind=invoice,credit&status=posted,part_paid&date_field=date&to={t}'},
                      {'label': tr('Overdue invoices'), 'value': overdue.count(), 'tone': 'bad' if overdue.exists() else 'ok',
                       'link': f'r/doc?kind=invoice&status=posted,part_paid&overdue=1'},
                      {'label': tr('We owe suppliers ({0})', cur), 'value': f'{ap:,.2f}', 'hint': tr('open bills less open debit notes') + (tr(' – in debit: suppliers owe us') if ap < 0 else ''),
                       'link': f'r/doc?kind=bill,debit&status=posted,part_paid&date_field=date&to={t}'},
                      {'label': tr('Post-dated cheques held'), 'value': pdc.count(), 'link': 'r/payment?status=pdc'},
                      profit,
                      {'label': tr('VAT this period ({0} – {1})', f'{vs:%d/%m}', f'{ve:%d/%m}'), 'value': f'{due:,.2f}', 'link': 'r/vat'},
                      # v1.106.16 (QA 12) the card counted draft entries and draft invoices / bills but opened the entries only (4 on
                      # the card, an empty list): each kind on its own card, opening what it counts
                      {'label': tr('Draft entries to post'), 'value': d_entries, 'link': 'r/entry?status=draft'},
                      {'label': tr('Draft invoices and bills to post'), 'value': d_docs, 'link': 'r/doc?status=draft'},
                      # v1.106.16 (QA 12) company-wide (the outbox has no branch): a branch picked on the dashboard does not empty its list
                      # v1.107.10 (manual test) straight to the outbox journal, whose "Post the journals of the other apps" posts them –
                      # the list of journals left the user looking for where to post
                      {'label': tr('Journals from other apps waiting'), 'value': waiting,
                       'link': (lambda j: f'r/journal/{j.pk}' if j else 'r/journal?kind=outbox&branch=')(Journal.objects.filter(kind='outbox', is_active=True).order_by('id').first())}],
            'bars': [{'title': tr('Cash and bank'), 'items': banks, 'money': True}],   # v1.105.3 amounts with two decimals
            'lists': [{'title': tr('Overdue invoices'), 'kind': 'doc', 'rows': [{'id': x.pk, 'title': f'{x.number} {x.partner}', 'sub': f'due {d(x.due_date)}', 'badge': f'{x.balance:,.2f}'}
                                                                         for x in overdue.select_related('partner').order_by('due_date', 'pk')[:10]]},
                      {'title': tr('Cheques to clear this week'), 'kind': 'payment', 'rows': [{'id': x.pk, 'title': f'{x.cheque_no} {x.partner}', 'sub': d(x.cheque_date), 'badge': f'{x.amount:,.2f}'}
                                                                                         for x in pdc.filter(cheque_date__lte=t + __import__('datetime').timedelta(days=7)).select_related('partner')[:10]]}]}
    if not pdc_on:
        out['cards'] = [c for c in out['cards'] if c['label'] != tr('Post-dated cheques held')]
        out['lists'] = [x for x in out['lists'] if x['title'] != tr('Cheques to clear this week')]
    if not others:
        out['cards'] = [c for c in out['cards'] if c['label'] != tr('Journals from other apps waiting')]
    return out


def my_work(request):
    out = []
    if app.any(request, *ACC):
        out.append({'title': 'Entries to post', 'kind': 'entry', 'rows': [{'id': x.pk, 'title': x.narration or 'Draft', 'badge': d(x.date)}
                                                                          for x in in_branches(Entry.objects.filter(status='draft'), request)[:30]]})   # v1.105.3 their branches
    if app.any(request, *AR) or app.any(request, *AP):
        out.append({'title': 'Invoices and bills to post', 'kind': 'doc', 'rows': [{'id': x.pk, 'title': f'{x.get_kind_display()} {x.partner}', 'badge': f'{x.total:,.2f}'}
                                                                                  for x in in_branches(Document.objects.filter(status='draft'), request).select_related('partner')[:30]]})
    return out




# ------------------------------------------------------------------ v1.83.1 part 2: journals, close and settlements (ZeoLedger/closing.py)
from . import closing as CL   # noqa: E402
from .models import AllocRule, CloseTask, JournalTemplate, Netting, Schedule, StatAccount, StatValue, WriteOff   # noqa: E402

app.settings_fields = tuple(app.settings_fields) + ('je_approval_above', 'je_approval_flow', 'writeoff_above')
app.option('stat-accounts', lambda: StatAccount.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), StatAccount)


def _preview_table(res):
    rows = [{'account': x['account'], 'name': x['name'], 'partner': x['partner'], 'dims': x['dims'], 'description': x['description'],
             'debit': money(x['debit']), 'credit': money(x['credit'])} for x in res['lines']]
    return tbl('Posting preview', (('account', 'Account', 'text'), ('name', 'Name', 'text'), ('partner', 'Partner', 'text'), ('dims', 'Dimensions', 'text'),
                                   ('description', 'Description', 'text'), ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number')), rows)


def _preview_reply(res, what):
    if res['problem']:
        return {'message': f'{what} would be refused: {res["problem"]}', 'tables': [_preview_table(res)] if res['lines'] else []}
    dr = sum((x['debit'] for x in res['lines']), Decimal(0))
    cr = sum((x['credit'] for x in res['lines']), Decimal(0))
    return {'message': f'Posting preview – nothing was posted. {len(res["lines"])} line(s), debit {dr:,.2f}, credit {cr:,.2f}.',
            'tables': [_preview_table(res)]}


def a_preview_entry(o, request, f):
    return _preview_reply(CL.preview(lambda: S.post_entry(Entry.objects.get(pk=o.pk), request.user, manager=app.any(request, *MGR),
                                                          prior_year=app.any(request, *MGR))), 'Posting')


def a_preview_doc(o, request, f):
    return _preview_reply(CL.preview(lambda: S.post_doc(Document.objects.get(pk=o.pk), request.user)), 'Posting')


def a_preview_pay(o, request, f):
    return _preview_reply(CL.preview(lambda: S.post_payment(Payment.objects.get(pk=o.pk), request.user)), 'Posting')


def a_submit_entry(o, request, f):
    how = run(lambda: CL.submit_entry(o, request.user, f.s('note')))
    app.event('entry', o.pk, 'Sent for approval', request.user)
    return {'message': 'Sent for approval in ZEO Flow – the approvers see it in My approvals.' if how == 'flow' else
            'Sent for approval – a finance manager other than you approves it under Accounting › Journal entries.'}


def a_decide_entry(approve):
    def fn(o, request, f):
        run(lambda: CL.decide_entry(o, request.user, approve, f.s('note')))
        app.event('entry', o.pk, ('Approved' if approve else 'Rejected') + (f' – {f.s("note")}' if f.s('note') else ''), request.user)
        return {'message': 'Approved – it can be posted now.' if approve else 'Rejected – the entry goes back to its maker.'}
    return fn


def _not_maker(o, r):
    u = getattr(r, 'user', None)
    return not (u is not None and o.created_by_id and o.created_by_id == u.pk)


_er = app.regs['entry']
_er.dup_children = (('eline', 'entry'),)   # v1.107.2 (test finding 6a): Duplicate copies the lines too
_er.form = tuple(_er.form) + ('audit_period',)
_er.info = tuple(_er.info) + ('approval', 'approved_by', 'approved_at')
_er.actions += [
    Act('preview', 'Posting preview', a_preview_entry, lambda o, r: o.status == 'draft' and app.any(r, *ALL)),
    Act('submit', 'Send for approval', a_submit_entry, lambda o, r: o.status == 'draft' and o.approval in ('', 'rejected') and CL.needs_approval(o)
        and app.any(r, *ACC), fields=(('note', 'Note for the approver', 'text', False),),
        confirm='A finance manager other than the person who made the entry approves it.'),   # v1.107.10
    # v1.107.10 (1.107.9 manual test, finding 3): not offered to the person who made the entry – pressing it only said
    # "The person who made the entry cannot approve it."
    Act('approve', 'Approve', a_decide_entry(True), lambda o, r: o.status == 'draft' and o.approval == 'pending' and app.any(r, *MGR)
        and _not_maker(o, r), style='primary',
        fields=(('note', 'Note', 'text', False),)),
    Act('reject', 'Reject', a_decide_entry(False), lambda o, r: o.status == 'draft' and o.approval == 'pending' and app.any(r, *MGR)
        and _not_maker(o, r), style='danger',
        fields=(('note', 'Why', 'text', True),)),
]
app.regs['doc'].actions.append(Act('preview', 'Posting preview', a_preview_doc, lambda o, r: o.status == 'draft' and app.any(r, *ALL)))
app.regs['payment'].actions.append(Act('preview', 'Posting preview', a_preview_pay, lambda o, r: o.status == 'draft' and app.any(r, *ALL)))


# ---- audit period 13 and the month-end checklist
def a_period13(o, request, f):
    p = CL.period13(o, make=True)
    app.event('year', o.pk, 'Audit period 13 added', request.user)
    return p   # opens the period


app.regs['year'].actions.append(Act('p13', 'Add audit period 13', a_period13, lambda o, r: o.status == 'open' and not o.periods.filter(number=13).exists()
                                    and app.any(r, *MGR)))


def period_extra(o, request):
    ts = list(o.close_tasks.all())
    if not ts:
        return {}
    rows = [{'step': t.name, 'kind': 'ZEO checks' if t.auto else 'Tick', 'status': t.get_status_display(), 'result': t.result or t.note,
             'by': str(t.done_by or ''), '_url': f'r/closetask/{t.pk}'} for t in ts]
    left = [t for t in ts if t.status in ('open', 'problem')]
    return {'tables': [tbl('Month-end checklist', (('step', 'Step', 'text'), ('kind', 'How', 'text'), ('status', 'Status', 'text'), ('result', 'Result', 'text'),
                                                   ('by', 'By', 'text')), rows)],
            'warnings': [f'{len(left)} step(s) of the checklist still to do.'] if left and o.status == 'open' else []}


def a_checklist(o, request, f):
    ts = run(lambda: CL.checklist(o, request.user))
    bad = [t for t in ts if t.status == 'problem']
    todo = [t for t in ts if t.status == 'open']
    return {'message': f'Checklist of {o}: {len(ts) - len(bad) - len(todo)} done, {len(bad)} problem(s), {len(todo)} to tick.'}


def a_close_period(o, request, f):
    run(lambda: CL.close_period(o, request.user))
    app.event('period', o.pk, 'Closed after the month-end checklist', request.user)
    return {'message': f'{o} closed – only the finance manager posts in it now.'}


_pr = app.regs['period']
_pr.extra = period_extra
_pr.children = tuple(_pr.children or ()) + (('Month-end checklist', 'closetask', 'period'),)
_pr.actions += [Act('checklist', 'Month-end checklist', a_checklist, lambda o, r: o.status == 'open' and o.number != 13 and app.any(r, *ACC), style='primary'),
                Act('close', 'Close the period', a_close_period, lambda o, r: o.status == 'open' and app.any(r, *MGR), style='danger',
                    confirm='Every step of the checklist must be passed, done or waived. After closing, only the finance manager posts in the period.')]


def a_tick(status):
    def fn(o, request, f):
        run(lambda: CL.tick(o, request.user, status, f.s('note')))
        return {'message': {'done': 'Done.', 'waived': 'Waived.', 'open': 'Back to do.'}[status]}
    return fn


R(Reg('closetask', CloseTask, 'Checklist step', 'Month-end checklist', 'Setup', cols=('period', 'seq', 'name', 'auto', 'status', 'result', 'done_by'),
      form=('note',), manage=ACC, view=ALL, child_of='period', search=('name',), filters=('status', 'auto'), title='name', files=False, create='none',
      ordering=('period', 'seq'), info=('status', 'result', 'done_by', 'done_at'),
      actions=[Act('done', 'Done', a_tick('done'), lambda o, r: not o.auto and o.status != 'done' and o.period.status == 'open' and app.any(r, *ACC), style='primary',
                   fields=(('note', 'Note', 'text', False),)),
               Act('waive', 'Waive', a_tick('waived'), lambda o, r: o.status in ('open', 'problem') and o.period.status == 'open' and app.any(r, *MGR),
                   fields=(('note', 'Why', 'text', True),)),
               Act('reopen', 'Back to do', a_tick('open'), lambda o, r: o.status in ('done', 'waived') and o.period.status == 'open' and app.any(r, *MGR))],
      help='ZEO checks the books (drafts, other apps\' journals, customers and suppliers equal their control accounts, bank reconciliations at 0, '
           'recurring entries, schedules, revaluation, balance); the other steps are ticked by a person. A finance manager may waive a step with a reason.'))


# ---- statistical accounts and allocations
def statval_check(o, request, old):
    if o.dims:
        bad = [k for k in o.dims if DM.type_of(k) is None]
        if bad:
            raise AppError(f'Not a dimension: {", ".join(bad)}.')


R(Reg('statacc', StatAccount, 'Statistical account', 'Statistical accounts', 'Setup', cols=('code', 'name', 'unit', 'is_active'),
      form=('code', 'name', 'name_ar', 'unit', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active',), title='code', subtitle='name',
      files=False, children=(('Quantities', 'statval', 'account'),),
      help='Quantities, not money – head count, square metres, machine hours. They are the basis of allocations and are never in the trial balance.'))
R(Reg('statval', StatValue, 'Quantity', 'Quantities', 'Setup', cols=('account', 'date', 'value', 'for_values', 'note'), form=('account', 'date', 'value', 'note'),
      manage=ACC, view=ALL, child_of='account', search=('note',), filters=('account',), title='account', subtitle='date', files=False, deletable=True,
      check=statval_check, help='A quantity on a date for a dimension value (e.g. head count 12 for department SAL).'))
app.regs['statval'].dyn, app.regs['statval'].dyn_store = DM.dyn_fields, 'dims'


def allocrule_check(o, request, old):
    try:
        DM.parse_accounts(o.accounts)
    except Exception as ex:   # noqa: BLE001
        raise AppError(str(ex), 'accounts')
    if o.basis == 'stat' and not o.stat_account_id:
        raise AppError('Choose the statistical account.', 'stat_account')
    if o.to_account and not GLAccount.objects.filter(code=o.to_account.strip()).exists():
        raise AppError(f'{o.to_account} is not in the chart of accounts.', 'to_account')
    o.source = ' '.join(f'{k}:{v}' for k, v in CL.parse_dims(o.source).items())
    if o.basis == 'percent' and o.targets:
        tot = sum((Decimal(str(x.get('percent') or 0)) for x in o.targets if str(x.get('value') or '').strip()), Decimal(0))
        if tot != 100:
            raise AppError(f'The percentages add up to {tot} – they must add up to 100.', 'targets')


def allocrule_extra(o, request):
    try:
        on = o.last_run or today()   # the month of the last run (else this month)
        y = S.fiscal_year_of(on, make=False)   # v1.107.10 opening the rule saves nothing
        p = y.periods.filter(start__lte=on, end__gte=on).first() if y else None
        shares = CL.alloc_shares(o, p.start, p.end) if p else []
    except S.LedgerError as ex:
        return {'warnings': [ex.message]}
    return {'tables': [tbl('Shares this month' if not o.last_run else f'Shares in {p.start:%b %Y}', (('value', 'Value', 'text'), ('share', 'Share %', 'number')),
                           [{'value': c, 'share': float(round(sh * 100, 4))} for c, sh in shares])]}


def a_run_alloc(o, request, f):
    e = run(lambda: CL.run_allocation(o, f.dt('date_from', True), f.dt('date_to', True), request.user))
    app.event('allocrule', o.pk, f'Run {f.dt("date_from"):%d/%m/%Y}–{f.dt("date_to"):%d/%m/%Y}: {e.number or "draft"}', request.user)
    return e   # opens the entry


R(Reg('allocrule', AllocRule, 'Allocation rule', 'Allocations', 'Books', cols=('code', 'name', 'accounts', 'dimension', 'basis', 'last_run', 'is_active'),
      form=('code', 'name', 'name_ar', 'journal', 'accounts', 'source', 'dimension', 'basis', 'stat_account', 'targets', 'to_account', 'post', 'is_active', 'notes'),
      manage=MGR, view=ALL, search=('code', 'name', 'accounts'), filters=('basis', 'is_active'), title='code', subtitle='name', check=allocrule_check,
      extra=allocrule_extra, info=('last_run',),
      tables={'targets': [('value', 'Value code', 'text'), ('percent', '% (fixed percentages)', 'decimal')]},
      actions=[Act('run', 'Run for a period', a_run_alloc, lambda o, r: o.is_active and app.any(r, *MGR), style='primary',
                   fields=(('date_from', 'From', 'date', True), ('date_to', 'To (the entry date)', 'date', True)))],
      help='Moves the balance of accounts (e.g. 6200-6299 rent, only the lines of BR:HO) to the values of a dimension, by fixed percentages or in '
           'proportion to a statistical account (head count, area). The entry takes the balance off where it is and spreads it; the last value takes the rounding.'))


# ---- journal templates
def a_from_template(o, request, f):
    e = run(lambda: CL.entry_from_template(o, f.dt('date') or today(), f.n('amount'), request.user, f.s('narration')))
    return e   # opens the draft entry


def jtpl_check(o, request, old):
    for x in o.lines or []:
        c = str(x.get('account') or '').strip()
        if c and not GLAccount.objects.filter(code=c).exists():
            raise AppError(f'{c} is not in the chart of accounts.', 'lines')
        if c and str(x.get('side') or '').strip().lower() not in ('dr', 'cr', 'debit', 'credit', 'd', 'c'):
            raise AppError(f'{c}: the side is Dr or Cr.', 'lines')


R(Reg('jtemplate', JournalTemplate, 'Journal template', 'Journal templates', 'Books', cols=('code', 'name', 'journal', 'is_active'),
      form=('code', 'name', 'name_ar', 'journal', 'narration', 'lines', 'is_active'), manage=ACC, view=ALL, search=('code', 'name'), filters=('is_active',),
      title='code', subtitle='name', check=jtpl_check, files=False,
      tables={'lines': [('account', 'Account code', 'text'), ('side', 'Dr or Cr', 'text'), ('percent', '% of the amount', 'decimal'),
                        ('amount', 'Fixed amount', 'decimal'), ('description', 'Description', 'text'), ('dims', 'Dimensions (BR:DXB DEPT:SAL)', 'text')]},
      actions=[Act('make', 'Make an entry', a_from_template, lambda o, r: o.is_active and app.any(r, *ACC), style='primary',
                   fields=(('date', 'Date', 'date', False), ('amount', 'Amount (for the % lines)', 'decimal', False), ('narration', 'Narration', 'text', False)))],
      help='Entries made often: the lines with fixed amounts or a % of the amount you give, with their dimensions. "Make an entry" gives a draft to check and post.'))


# ---- prepayment, accrual and deferred-revenue schedules
def sched_defaults(o, request):
    o.created_by = o.created_by or request.user
    if not o.start:
        o.start = today()


def sched_check(o, request, old):
    if old is not None and old.posted and (o.amount != old.amount or o.start != old.start or o.months != old.months or o.method != old.method):
        raise AppError('Months are posted – the amount, start, months and method cannot change. Stop it and make a new schedule for the rest.')
    run(lambda: CL.schedule_check(o))
    for f, lbl in (('pl_account', 'income / expense account'), ('bs_account', 'balance-sheet account')):   # v1.106.13 (B12-04)
        run(lambda f=f, lbl=lbl: S.must_plain_account(getattr(o, f, None), f, lbl, getattr(old, f + '_id', None) if old is not None else None))


def sched_extra(o, request):
    try:
        plan = CL.schedule_plan(o)
    except S.LedgerError as ex:
        return {'warnings': [ex.message]}
    done = {x['month']: x for x in (o.posted or [])}
    rows = [{'month': f'{me:%b %Y}', 'amount': money(a), 'entry': (done.get(me.isoformat()) or {}).get('entry', ''),
             'status': 'Posted' if me.isoformat() in done else 'To post'} for me, a in plan]
    return {'tables': [tbl('Months', (('month', 'Month', 'text'), ('amount', 'Amount', 'number'), ('status', 'Status', 'text'), ('entry', 'Entry', 'text')), rows)],
            'totals': {'amount': money(o.amount), 'posted': money(o.amount - CL.schedule_remaining(o)), 'remaining': money(CL.schedule_remaining(o))}}


def a_post_sched(o, request, f):
    made = run(lambda: CL.post_schedule(o, f.dt('date') or today(), request.user))
    return {'message': f'{len(made)} month(s) posted.' if made else 'Nothing due up to that date.'}


def a_stop_sched(o, request, f):
    o.status = 'stopped'
    o.save(update_fields=['status'])
    app.event('schedule', o.pk, f'Stopped – {f.s("note")}', request.user)
    return {'message': f'Stopped. {CL.schedule_remaining(o):,.2f} is left on {o.bs_account}.'}


R(Reg('schedule', Schedule, 'Schedule', 'Prepayments and accruals', 'Books', cols=('number', 'kind', 'name', 'partner', 'amount', 'start', 'months', 'status'),
      form=('kind', 'name', 'partner', 'doc', 'amount', 'start', 'months', 'method', 'pl_account', 'bs_account', 'journal', 'branch', 'auto_post', 'notes'),
      manage=ACC, view=ALL, search=('number', 'name'), filters=('kind', 'status', 'partner'), title='number', subtitle='name', defaults=sched_defaults,
      check=sched_check, extra=sched_extra, info=('status',), edit_when=lambda o: o.status == 'active',
      actions=[Act('post', 'Post the months due', a_post_sched, lambda o, r: o.status == 'active' and app.any(r, *ACC), style='primary',
                   fields=(('date', 'Up to (empty: today)', 'date', False),)),
               Act('stop', 'Stop', a_stop_sched, lambda o, r: o.status == 'active' and app.any(r, *ACC), style='danger', fields=(('note', 'Why', 'text', True),))],
      help='Insurance or rent paid for a year (prepayment), an expense building up before its bill (accrual), or a service invoiced in advance '
           '(deferred revenue) – spread month by month, equally or by days. The months that have ended are posted every night when "post each month by itself" is on.'))
app.regs['schedule'].dyn, app.regs['schedule'].dyn_store = DM.dyn_fields, 'dims'


# ---- netting and write-offs
def net_defaults(o, request):
    o.created_by = o.created_by or request.user
    if not o.date:
        o.date = today()


def net_extra(o, request):
    if not (o.customer_id and o.supplier_id):
        return {}
    on = o.date or today()
    return {'totals': {'customer_owes': money(CL.partner_open(o.customer, True, on)), 'supplier_is_owed': money(CL.partner_open(o.supplier, False, on))}}


def a_post_net(o, request, f):
    run(lambda: CL.post_netting(o, request.user))
    app.event('netting', o.pk, f'Posted as {o.number}', request.user)
    return {'message': f'{o.number}: {o.amount:,.2f} set off – receipt {o.receipt.number} and payment {o.payment.number} through the netting clearing account.'}


def a_reverse_net(o, request, f):
    run(lambda: CL.reverse_netting(o, request.user, f.dt('date')))
    app.event('netting', o.pk, f'Reversed – {f.s("note")}', request.user)
    return {'message': 'Reversed – the invoices and bills are open again.'}


R(Reg('netting', Netting, 'Netting', 'Netting', 'Sales and purchases', cols=('number', 'date', 'customer', 'supplier', 'amount', 'status'),
      form=('date', 'customer', 'supplier', 'amount', 'notes'), manage=ACC, view=ALL, search=('number',), filters=('status', 'customer', 'supplier'),
      defaults=net_defaults, extra=net_extra, edit_when=lambda o: o.status == 'draft', info=('receipt', 'payment'), deletable=True,
      actions=[Act('post', 'Post', a_post_net, when(('draft',), *ACC), style='primary',
                   confirm='The customer\'s oldest invoices and the supplier\'s oldest bills are settled by the amount.'),
               Act('reverse', 'Reverse', a_reverse_net, when(('posted',), *ACC), style='danger', fields=(('date', 'Date', 'date', False), ('note', 'Why', 'text', True)))],
      help='A company that is both a customer and a supplier (or two companies of a group, by agreement): what it owes is set off against what it is owed. '
           'Posted as a receipt and a payment through the netting clearing account, so the statements, ageing and control accounts stay equal.'))


def wo_defaults(o, request):
    o.requested_by = o.requested_by or request.user
    if not o.date:
        o.date = today()
    if o.doc_id and not o.amount:
        o.amount = o.doc.balance


def wo_check(o, request, old):
    run(lambda: CL.writeoff_check(o))


def wo_extra(o, request):
    w = []
    if o.status in ('draft', 'rejected') and CL.writeoff_needs_approval(o):
        w.append(f'Above {S.settings().writeoff_above:,.2f}: a finance manager other than you approves it.')
    return {'warnings': w}


def a_submit_wo(o, request, f):
    run(lambda: CL.submit_writeoff(o, request.user))
    return {'message': 'Sent for approval.' if o.status == 'approval' else f'Written off as {o.number}.'}


def a_approve_wo(o, request, f):
    run(lambda: CL.post_writeoff(o, request.user, approver=request.user))
    app.event('writeoff', o.pk, f'Approved and posted as {o.number}', request.user)
    return {'message': f'Approved and written off as {o.number}.'}


def a_reject_wo(o, request, f):
    run(lambda: CL.reject_writeoff(o, request.user, f.s('note')))
    app.event('writeoff', o.pk, f'Rejected – {f.s("note")}', request.user)
    return {'message': 'Rejected.'}


R(Reg('writeoff', WriteOff, 'Write-off', 'Write-offs', 'Sales and purchases', cols=('number', 'date', 'doc', 'amount', 'account', 'reason', 'status'),
      form=('date', 'doc', 'amount', 'account', 'reason'), manage=ACC, view=ALL, search=('number', 'reason'), filters=('status',),
      defaults=wo_defaults, check=wo_check, extra=wo_extra, edit_when=lambda o: o.status in ('draft', 'rejected'), info=('requested_by', 'approved_by', 'payment'),
      deletable=True,
      actions=[Act('submit', 'Write off', a_submit_wo, lambda o, r: o.status in ('draft', 'rejected') and app.any(r, *ACC), style='primary'),
               Act('approve', 'Approve', a_approve_wo, lambda o, r: o.status == 'approval' and app.any(r, *MGR), style='primary'),
               Act('reject', 'Reject', a_reject_wo, lambda o, r: o.status == 'approval' and app.any(r, *MGR), style='danger', fields=(('note', 'Why', 'text', True),))],
      help='The rest of an invoice (bad debt) or of a bill (small difference) written off – to "Bad debts written off" or "Small supplier balances written back" '
           'unless you choose another account. Above the amount in the set-up, a finance manager other than the requester approves it.'))


# ------------------------------------------------------------------ v1.83.1.3 budgets, fixed assets in the books, inter-company, consolidation (ZeoLedger/group.py)
from . import group as G   # noqa: E402
from .models import AssetReval, BudgetLine, BudgetVersion, ConsGroup, IcCharge, IcLink   # noqa: E402

app.settings_fields = tuple(app.settings_fields) + ('budget_control', 'budget_period', 'budget_on_po')
app.regs['account'].form = tuple(app.regs['account'].form) + ('intercompany',)
app.option('budget-versions', lambda: BudgetVersion.objects.all(), lambda x: str(x), ('code', 'name'), BudgetVersion)
app.option('group-companies', lambda: IcLink.objects.filter(is_active=True), lambda x: str(x), ('name', 'schema'), IcLink)
app.option('cons-groups', lambda: ConsGroup.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), ConsGroup)


def bv_check(o, request, old):
    if o.control and BudgetVersion.objects.filter(year=o.year, control=True).exclude(pk=o.pk).exists():
        raise AppError(f'Another version of {o.year} is the control version – switch it off there first.', 'control')
    if o.control and o.status != 'approved':
        raise AppError('Only an approved version controls the spending – approve it first.', 'control')


def bv_extra(o, request):
    tot = o.lines.aggregate(s=Sum('total'))['s'] or 0
    return {'totals': {'lines': o.lines.count(), 'total': money(tot)}}


def a_bv_approve(o, request, f):
    o.status = 'approved'
    o.save(update_fields=['status'])
    app.event('budgetv', o.pk, 'Approved', request.user)
    return {'message': 'Approved.'}


def a_bv_control(o, request, f):
    BudgetVersion.objects.filter(year=o.year, control=True).exclude(pk=o.pk).update(control=False)
    o.control = True
    o.save(update_fields=['control'])
    app.event('budgetv', o.pk, 'Made the control version', request.user)
    return {'message': f'{o.code} is the version budget control checks for {o.year}.'}


from .models import BUDGET_KINDS   # noqa: E402  v1.106.9


def a_bv_copy(o, request, f):
    code, kind = f.s('code').strip(), f.s('kind') or 'revised'
    if not code or len(code) > 20:   # v1.106.9 (sweep) "A text is longer than its field allows"; v1.106.10 an empty code too
        raise AppError('The code is at most 20 characters.', 'code')
    if kind not in dict(BUDGET_KINDS):
        raise AppError('Choose the kind: original, revised or forecast.', 'kind')
    return run(lambda: G.copy_version(o, code, (f.s('name').strip() or o.name)[:BudgetVersion._meta.get_field('name').max_length or 120], kind, f.n('pct', 0)))


R(Reg('budgetv', BudgetVersion, 'Budget version', 'Budget versions', 'Setup', cols=('code', 'name', 'year', 'kind', 'status', 'control'),
      form=('code', 'name', 'name_ar', 'year', 'kind', 'notes'), manage=MGR, view=ALL, search=('code', 'name'), filters=('year', 'kind', 'status'),
      title='code', subtitle='name', check=bv_check, extra=bv_extra, info=('status', 'control', 'copied_from'), children=(('Lines', 'budgetline', 'version'),),
      edit_when=lambda o: o.status == 'draft',
      actions=[Act('approve', 'Approve', a_bv_approve, lambda o, r: o.status == 'draft' and app.any(r, *MGR), style='primary'),
               Act('control', 'Use for budget control', a_bv_control, lambda o, r: o.status == 'approved' and not o.control and app.any(r, *MGR)),
               Act('copy', 'Copy as a new version', a_bv_copy, lambda o, r: app.any(r, *MGR),
                   fields=(('code', 'Code', 'text', True), ('name', 'Name', 'text', False), ('kind', 'Kind', BUDGET_KINDS, False),   # v1.106.8 fix: a pick list (free text broke the copy)
                           ('pct', 'Change every amount by %', 'decimal', False)))],
      help='Original, revised and forecast budgets of a year, by account and dimensions (BR:DXB DEPT:COM – a level total covers the values under it) and month. '
           'Approve a version and use it for budget control: manual journal entries and purchase orders that take an account over its budget are warned or '
           'blocked (Accounting setup). Reports › Budget against actual and commitments.'))


def bl_check(o, request, old):
    if o.version.status != 'draft':
        raise AppError('The version is approved – copy it as a new version to change it.')
    run(lambda: G.line_check(o))


R(Reg('budgetline', BudgetLine, 'Budget line', 'Budget lines', 'Setup', cols=('version', 'account', 'dims_text', 'total'),
      form=('version', 'account', 'dims_text', 'amounts', 'total'), manage=MGR, view=ALL, child_of='version', search=('account__code', 'dims_text'),
      filters=('version',), title='account', subtitle='dims_text', check=bl_check, files=False, deletable=True,
      help='The 12 monthly amounts (from the first month of the year), or only the year total – spread equally.'))


# ---- fixed assets in the books
def a_assets_from_bill(o, request, f):
    made = run(lambda: G.assets_from_bill(o, f.s('category').strip(), request.user, serials=f.s('serials')))
    return {'message': f'{len(made)} asset card(s) made: ' + ', '.join(x['code'] for x in made) if made else 'The asset cards of this bill are made already.'}


app.regs['doc'].actions.append(Act('assets', 'Make asset cards', a_assets_from_bill,
                                   lambda o, r: o.kind == 'bill' and o.status in ('posted', 'part_paid', 'paid') and G.asset_gl_on() and app.any(r, *ACC),
                                   fields=(('category', 'Asset category code', 'text', True),
                                           ('serials', 'Serial numbers, one per asset (a line of 3 makes 3 assets)', 'textarea', False))))


def reval_check(o, request, old):
    Card, _ = G._assets_app()
    c = Card.objects.filter(pk=o.card_id).first() if Card else None
    if c is None:
        raise AppError('Choose the asset (its number in Asset Management).', 'card_id')
    o.card_label = str(c)[:150]


def a_post_reval(o, request, f):
    run(lambda: G.post_revaluation(o, request.user))
    app.event('assetreval', o.pk, f'Posted as {o.entry.number}', request.user)
    return {'message': f'{o.number}: {o.new_value - o.book_value:,.2f} posted ({o.entry.number}).'}


R(Reg('assetreval', AssetReval, 'Asset revaluation', 'Asset revaluations', 'Books', cols=('number', 'date', 'card_label', 'book_value', 'new_value', 'status'),
      form=('kind', 'date', 'card_id', 'new_value', 'note'), manage=MGR, view=ALL, search=('number', 'card_label'), filters=('status', 'kind'), check=reval_check,
      edit_when=lambda o: o.status == 'draft', info=('card_label', 'book_value', 'entry'), deletable=True,
      actions=[Act('post', 'Post', a_post_reval, when(('draft',), *MGR), style='primary',
                   confirm='The difference to the book value goes to the asset account and the revaluation surplus (a decrease: first the surplus, then the loss).')],
      help='A fixed asset carried at fair value: the increase over the book value goes to the revaluation surplus. On disposal the surplus is moved to retained earnings.'))


# ---- inter-company
def iclink_check(o, request, old):
    from django.db import connection as _c
    if o.schema.strip() == _c.schema_name:
        raise AppError('Choose another company of the group.', 'schema')
    if not G.user_in(request.user, o.schema.strip()):
        raise AppError(f'"{o.schema}" is not a company you work in.', 'schema')
    o.schema = o.schema.strip()
    if not o.name:
        o.name = G.company_name(o.schema)


R(Reg('iclink', IcLink, 'Group company', 'Inter-company companies', 'Setup', cols=('name', 'schema', 'partner', 'due_from', 'due_to', 'is_active'),
      form=('schema', 'name', 'partner', 'due_from', 'due_to', 'is_active'), manage=MGR, view=ALL, search=('name', 'schema'), filters=('is_active',),
      title='name', subtitle='schema', check=iclink_check, files=False,
      help='Each company of the group this company deals with: its due-from and due-to accounts (mark them "inter-company" in the chart so the '
           'consolidation eliminates them). The other company makes the same link back to this one.'))


def ic_defaults(o, request):
    o.created_by = o.created_by or request.user
    if not o.date:
        o.date = today()


def a_post_ic(o, request, f):
    run(lambda: G.post_charge(o, request.user))
    app.event('iccharge', o.pk, f'Posted here as {o.entry.number} and in {o.link.name} as {o.their_entry}', request.user)
    return {'message': f'{o.number} posted here ({o.entry.number}) and in {o.link.name} ({o.their_entry}, {o.their_amount:,.2f}).'}


def a_reverse_ic(o, request, f):
    run(lambda: G.reverse_charge(o, request.user, f.dt('date')))
    app.event('iccharge', o.pk, f'Reversed in both companies – {f.s("note")}', request.user)
    return {'message': 'Reversed in both companies.'}


R(Reg('iccharge', IcCharge, 'Inter-company charge', 'Inter-company charges', 'Books', cols=('number', 'date', 'link', 'description', 'amount', 'their_amount', 'status'),
      form=('date', 'link', 'branch', 'description', 'amount', 'income_account', 'their_account'), manage=ACC, view=ALL, search=('number', 'description'),
      filters=('status', 'link', 'branch'), defaults=ic_defaults, edit_when=lambda o: o.status == 'draft', info=('entry', 'their_entry', 'their_amount'), deletable=True,
      actions=[Act('post', 'Post in both companies', a_post_ic, when(('draft',), *ACC), style='primary',
                   confirm='Here: due from the company / our income. There: their expense / due to this company, in their currency.'),
               Act('reverse', 'Reverse', a_reverse_ic, when(('posted',), *ACC), style='danger', fields=(('date', 'Date', 'date', False), ('note', 'Why', 'text', True)))],
      help='Management fees, shared costs or services charged to a group company: one document, posted in both companies at once.'))
app.regs['iccharge'].dyn, app.regs['iccharge'].dyn_store = DM.dyn_fields, 'dims'


def cons_check(o, request, old):
    o.currency = (o.currency or 'AED').upper()
    for m in o.members or []:
        sc = str(m.get('schema') or '').strip()
        if sc and not G.user_in(request.user, sc):
            raise AppError(f'"{sc}" is not a company you work in.', 'members')


R(Reg('consgroup', ConsGroup, 'Consolidation group', 'Consolidation groups', 'Setup', cols=('code', 'name', 'currency', 'is_active'),
      form=('code', 'name', 'name_ar', 'currency', 'equity_rates', 'members', 'cta_code', 'is_active', 'notes'), manage=MGR, view=ALL, search=('code', 'name'),
      filters=('is_active',), title='code', subtitle='name', check=cons_check, files=False,
      tables={'members': [('schema', 'Company (schema)', 'text'), ('name', 'Name', 'text')]},
      help='The companies consolidated in the group currency: each account is added up on its group chart code, the balance sheet at the closing rate and '
           'income and expenses at the average rate of this company\'s exchange rates; the difference goes to the translation reserve; accounts marked '
           '"inter-company" are eliminated. Reports › Consolidated trial balance.'))


# ------------------------------------------------------------------ v1.83.1.4 opening balances, leases, expected credit loss, parallel books (ZeoLedger/ifrs.py)
from . import ifrs as IF   # noqa: E402
from .models import EclMatrix, Lease, OpeningBatch   # noqa: E402

app.regs['entry'].form = tuple(app.regs['entry'].form) + ('book',)
app.regs['hnode'].form = tuple(app.regs['hnode'].form) + ('note',)


def ob_extra(o, request):
    lines_, problems = IF.opening_lines(o)
    rows = [{'row': x['row'], 'old': x['old'], 'account': f'{x["account"].code} {x["account"].name}', 'dims': ' '.join(f'{k}:{v}' for k, v in x['dims'].items()),
             'debit': money(x['debit']), 'credit': money(x['credit']), 'currency': x.get('currency', ''),   # v1.105.4
             'amount_currency': money(x['amount_currency']) if x.get('currency') else ''} for x in lines_]
    dr = sum((x['debit'] for x in lines_), Decimal(0))
    cr = sum((x['credit'] for x in lines_), Decimal(0))
    w = list(problems[:20])
    if dr != cr:
        w.append(f'The old trial balance does not balance (debit {dr:,.2f}, credit {cr:,.2f}): the difference {dr - cr:,.2f} goes to opening balance equity.')
    return {'tables': [tbl('How the rows are read', (('row', 'Row', 'text'), ('old', 'Old code', 'text'), ('account', 'Account', 'text'),
                                                       ('dims', 'Dimensions', 'text'), ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number'),
                                                       ('currency', 'Currency (foreign accounts)', 'text'), ('amount_currency', 'Balance in that currency', 'number')), rows)],
            'warnings': w, 'totals': {'debit': money(dr), 'credit': money(cr)}}


def a_post_ob(o, request, f):
    run(lambda: IF.post_opening(o, request.user))
    app.event('opening', o.pk, f'Posted as {o.entry.number}', request.user)
    return {'message': f'Opening balances posted as {o.entry.number}.'}


R(Reg('opening', OpeningBatch, 'Opening balances', 'Opening balances', 'Setup', cols=('number', 'date', 'source', 'segments', 'status'),
      form=('date', 'source', 'separator', 'segments', 'account_map', 'rows', 'notes'), manage=MGR, view=ALL, search=('number', 'source'), filters=('status',),
      extra=ob_extra, edit_when=lambda o: o.status == 'draft', info=('entry',), deletable=True,
      tables={'rows': [('code', 'Old code (e.g. 6100-DXB-SAL)', 'text'), ('name', 'Name', 'text'), ('debit', 'Debit', 'decimal'), ('credit', 'Credit', 'decimal'),
                       ('currency', 'Currency (foreign accounts)', 'text'), ('amount_currency', 'Balance in that currency', 'decimal')],   # v1.105.4
              'account_map': [('old', 'Old account', 'text'), ('new', 'ZEO account', 'text')]},
      actions=[Act('post', 'Post the opening balances', a_post_ob, when(('draft',), *MGR), style='primary',
                   confirm='One opening entry: each old code becomes the ZEO account and its dimensions.')],
      help='The trial balance of the old system (paste the rows or import them from Excel). An old segmented code such as 6100-DXB-SAL is split by the '
           'segments (ACCOUNT BR DEPT): the natural account and its dimension values – one account instead of one per combination. Old account numbers '
           'that changed are mapped to the ZEO accounts. Customers and suppliers come in as opening invoices and bills, so their ageing is right.'))


def lease_check_(o, request, old):
    run(lambda: IF.lease_check(o))
    for f, lbl in (('rou_account', 'right-of-use asset'), ('acc_account', 'accumulated depreciation'), ('liability_account', 'lease liability'),
                   ('interest_account', 'interest'), ('depreciation_account', 'depreciation')):   # v1.106.13 (B12-04)
        run(lambda f=f, lbl=lbl: S.must_plain_account(getattr(o, f), f, lbl, getattr(old, f + '_id', None) if old is not None else None))
    if old is not None and old.status != 'draft':
        raise AppError('The lease is started – it is not changed.')


def lease_extra(o, request):
    try:
        sch = IF.lease_schedule(o)
    except Exception:   # noqa: BLE001
        return {}
    done = {x['month'] for x in (o.posted or [])}
    rows = [{'month': f'{r["month"]:%b %Y}', 'opening': money(r['opening']), 'interest': money(r['interest']), 'payment': money(r['payment']),
             'closing': money(r['closing']), 'depreciation': money(r['depreciation']), 'status': 'Posted' if r['month'].isoformat() in done else ''} for r in sch]
    sp = IF.lease_split(o, today()) if o.status != 'draft' else None
    out = {'tables': [tbl('Schedule', (('month', 'Month', 'text'), ('opening', 'Liability at the start', 'number'), ('interest', 'Interest', 'number'),
                                        ('payment', 'Payment', 'number'), ('closing', 'Liability at the end', 'number'),
                                        ('depreciation', 'Depreciation of the right of use', 'number'), ('status', 'Status', 'text')), rows)],
           'totals': {'liability_at_start': money(o.liability or IF.present_value(o))}}
    if sp:
        out['totals'].update({'liability_today': money(sp['liability']), 'current': money(sp['current']), 'non_current': money(sp['non_current'])})
    return out


def a_start_lease(o, request, f):
    run(lambda: IF.start_lease(o, request.user))
    app.event('lease', o.pk, f'Started: liability {o.liability:,.2f} ({o.start_entry.number})', request.user)
    return {'message': f'Right of use and lease liability {o.liability:,.2f} posted ({o.start_entry.number}).'}


def a_post_lease(o, request, f):
    made = run(lambda: IF.post_lease(o, f.dt('date') or today(), request.user))
    return {'message': f'{len(made)} month(s) posted.' if made else 'Nothing due up to that date.'}


R(Reg('lease', Lease, 'Lease', 'Leases (IFRS 16)', 'Books', cols=('number', 'name', 'lessor', 'start', 'months', 'payment', 'liability', 'status'),
      form=('name', 'lessor', 'start', 'months', 'payment', 'timing', 'rate', 'direct_costs', 'rou_account', 'acc_account', 'liability_account',
            'interest_account', 'depreciation_account', 'clearing_account', 'branch', 'notes'),
      manage=ACC, view=ALL, search=('number', 'name'), filters=('status', 'lessor'), title='number', subtitle='name', check=lease_check_, extra=lease_extra,
      edit_when=lambda o: o.status == 'draft', info=('liability', 'start_entry', 'status'),
      actions=[Act('start', 'Start the lease', a_start_lease, when(('draft',), *ACC), style='primary',
                   confirm='The right-of-use asset and the lease liability (the present value of the payments) are posted at the commencement date.'),
               Act('post', 'Post the months due', a_post_lease, when(('active',), *ACC), fields=(('date', 'Up to (empty: today)', 'date', False),))],
      help='A lease as lessee (IFRS 16): the liability is the present value of the payments at the borrowing rate; the right of use is the liability plus '
           'the initial direct costs, depreciated over the term. Each month: interest on the liability and depreciation; the payment comes with the '
           'lessor\'s bill posted to the liability (or from the account chosen). The schedule shows the current and non-current parts.'))
app.regs['lease'].dyn, app.regs['lease'].dyn_store = DM.dyn_fields, 'dims'


def ecl_check(o, request, old):
    keys = {b for b, *_ in IF.BANDS}
    for x in o.rates or []:
        if str(x.get('band')) not in keys:
            raise AppError(f'Band "{x.get("band")}" – use: ' + ', '.join(sorted(keys)), 'rates')
        r = Decimal(str(x.get('rate') or 0))
        if r < 0 or r > 100:
            raise AppError('A loss rate is 0 to 100 %.', 'rates')
    # v1.106.13 (QA 13) any account was taken: with Vehicles as the allowance, its balance was read as the allowance and "Adjust the
    # loss allowance" credited the vehicles (the balance sheet showed assets below zero)
    a = o.allowance_account if o.allowance_account_id else None
    if a is not None and (a.type != 'asset' or a.group not in ('receivable', 'current_asset')):
        raise AppError('Loss allowance: choose a receivables account (a current asset that holds the allowance, e.g. "Loss allowance on receivables") – '
                       'not a fixed asset, cash, bank, stock or a liability.', 'allowance_account')
    x = o.expense_account if o.expense_account_id else None
    if x is not None and x.type != 'expense':
        raise AppError('Impairment expense: choose an expense account.', 'expense_account')


def ecl_defaults(o, request):
    if not o.rates:
        o.rates = [{'band': b, 'rate': r} for (b, *_), r in zip(IF.BANDS, (0.5, 1.5, 3, 7, 15, 50))]


def ecl_extra(o, request):
    if not (o.allowance_account_id and o.expense_account_id):
        return {}
    rows, total, allowance, adj = IF.ecl_calc(o, today())
    return {'tables': [tbl('Provision matrix today', (('label', 'Band', 'text'), ('open', 'Open receivables', 'number'), ('rate', 'Loss rate %', 'number'),
                                                      ('loss', 'Expected loss', 'number')),
                           [{'label': r['label'], 'open': money(r['open']), 'rate': float(r['rate']), 'loss': money(r['loss'])} for r in rows])],
            'totals': {'expected_loss': money(total), 'allowance_now': money(allowance), 'to_post': money(adj)}}


def a_ecl_post(o, request, f):
    e = run(lambda: IF.ecl_post(o, f.dt('date') or today(), request.user))
    app.event('ecl', o.pk, f'Posted {e.number}', request.user)
    return {'message': f'Loss allowance adjusted ({e.number}).'}


R(Reg('ecl', EclMatrix, 'Expected credit loss', 'Expected credit loss (IFRS 9)', 'Books', cols=('code', 'name', 'allowance_account', 'expense_account', 'last_run', 'is_active'),
      form=('code', 'name', 'name_ar', 'rates', 'allowance_account', 'expense_account', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'),
      filters=('is_active',), title='code', subtitle='name', check=ecl_check, defaults=ecl_defaults, extra=ecl_extra, info=('last_run',), files=False,
      tables={'rates': [('band', 'Band (current, 1-30, 31-60, 61-90, 91-120, 120+)', 'text'), ('rate', 'Loss rate %', 'decimal')]},
      actions=[Act('post', 'Adjust the loss allowance', a_ecl_post, lambda o, r: o.is_active and app.any(r, *MGR), style='primary',
                   fields=(('date', 'At (empty: today)', 'date', False),), long=True)],
      help='The simplified approach of IFRS 9 for trade receivables: the open receivables by age band times the loss rate of the band (from history, '
           'adjusted for the outlook). "Adjust the loss allowance" posts the difference to the allowance already in the books.'))

def dashboard_kpi(request):
    """v1.83.1.4 the CFO view (also on the phone): the dashboard with the key ratios of the year to date
    v1.106.9 (test 11, F3/F10): the ratios of the branch picked on the dashboard; DSO shown only when customers owe money"""
    out = dashboard(request)
    try:
        from zeo.appkit.engine import branch_ids as _bids
        pick = getattr(request, '_zeo_dash_branch', None)
        bids = [pick] if pick else _bids(request)
        t = today()
        y = S.fiscal_year_seen(t)   # v1.107.10 (QA 12) opening the dashboard saves nothing
        pl = S.profit_and_loss(y.start, t, branch=bids)
        bs = S.balance_sheet(t, branch=bids)
        ca = sum((r['amount'] for r in bs['rows'] if r['group'] in ('cash', 'bank', 'receivable', 'current_asset', 'inventory', 'prepayment')), Decimal(0))
        cl = sum((r['amount'] for r in bs['rows'] if r['group'] in ('payable', 'current_liability', 'tax')), Decimal(0))
        ar = sum((r['amount'] for r in bs['rows'] if r['group'] == 'receivable'), Decimal(0))
        days = max((t - y.start).days + 1, 1)
        out['cards'] += [
            {'label': tr('Gross margin (year to date)'), 'value': f'{pl["gross"] / pl["revenue"] * 100:,.1f} %' if pl['revenue'] else '–'},
            {'label': tr('Net margin (year to date)'), 'value': f'{pl["net"] / pl["revenue"] * 100:,.1f} %' if pl['revenue'] else '–'},
            {'label': tr('Current ratio'), 'value': f'{ca / cl:,.2f}' if cl > 0 else '–', 'tone': 'bad' if cl > 0 and ca / cl < 1 else 'ok'},
            {'label': tr('Days sales outstanding'), 'value': f'{ar / pl["revenue"] * days:,.0f}' if pl['revenue'] > 0 and ar > 0 else '–',
             'hint': '' if ar > 0 else tr('customers owe nothing net (open credit notes)')}]
        # v1.106.13 a ratio without figures yet (a new company: no revenue, no liabilities) is left out instead of showing "–"
        out['cards'] = [c for c in out['cards'] if c.get('value') != '–']
    except Exception:   # noqa: BLE001 – the ratios never stop the dashboard
        pass
    return out


app.dashboard, app.my_work, app.daily = dashboard_kpi, my_work, S.daily

for _k in ('eline', 'dline'):   # v1.83.1 a pick list per dimension on journal and invoice / bill lines (stored in the line's dims)
    _r = app.regs.get(_k)
    if _r is not None:
        _r.dyn = DM.dyn_fields
        _r.dyn_store = 'dims'

for _k in ('eline', 'dline'):   # v1.83.1 a pick list per dimension on journal and invoice / bill lines (stored in the line's dims)
    _r = app.regs.get(_k)
    if _r is not None:
        _r.dyn = DM.dyn_fields
        _r.dyn_store = 'dims'

from ZeoMasters.extensions import attach as _attach_partners  # noqa: E402
_attach_partners(app)


# ------------------------------------------------------------------ Settings › Features: standard on, the rest when switched on
from zeo.appkit.features import Feature as _F   # noqa: E402


def _n(model, **kw):
    return lambda: model.objects.filter(**kw).count()


app.features = [
    _F('multi_currency', 'Foreign currencies', 'Currencies', 'Invoices, bills, payments and bank accounts in USD, EUR …; exchange rates; realised and unrealised exchange differences.',
       regs=('fxrate',), fields={'doc': ('currency', 'rate'), 'payment': ('currency', 'rate'), 'entry': ('currency', 'rate'), 'journal': ('currency',)},
       in_use=lambda: Document.objects.exclude(currency='').count() + FxRate.objects.count()),
    _F('pdc', 'Post-dated cheques', 'Bank', 'Cheques dated later held in "PDC received / issued" and moved to the bank on their date; returned cheques.',
       fields={'payment': ('cheque_date', 'cheque_bank'), 'journal': ('pdc_account',)}, in_use=_n(Payment, status__in=('pdc', 'cleared', 'bounced'))),
    _F('bank_rec', 'Bank statements and reconciliation', 'Bank', 'Statement lines matched with the books; charges and interest booked from the statement.',
       regs=('statement', 'bline'), in_use=_n(BankStatement)),
    _F('cost_centres', 'Cost centres', 'Analysis', 'Income and costs by department, project or activity.', regs=('costcentre',),
       fields={'eline': ('cost_centre',), 'dline': ('cost_centre',), 'account': ('cost_centre_required',)}, in_use=_n(CostCentre)),
    _F('budgets', 'Budgets', 'Analysis', 'Budget per account and month; budget against actual.', regs=('budget',), in_use=_n(Budget)),
    _F('recurring', 'Recurring entries', 'Books', 'Rent, accruals and other entries made every month, quarter or year.', regs=('recurring',), in_use=_n(Recurring)),
    _F('corporate_tax', 'Corporate tax', 'Tax', 'The corporate tax computation and the tax entry; small business relief and free-zone settings.', regs=('ct',),
       fields={'account': ('ct_treatment',)}, settings=('ct_trn', 'ct_sbr', 'ct_qfzp'), in_use=_n(CtReturn)),
    _F('einvoicing', 'E-invoicing (PINT AE)', 'Tax', 'Invoice data for the accredited service provider: invoice type, UUID, buyer TRN; the UBL file.',
       settings=('einvoicing', 'endpoint_id'), in_use=lambda: Document.objects.exclude(einv_status='').count()),
    # v1.83.1 (#146, #148, #149)
    _F('dimensions', 'Dimensions', 'Analysis', 'Branch, department, cost centre, project, employee or own lists on every ledger line, with levels (Branch → Region, '
       'Department → Division), required / blocked per account, defaults, cross-validation rules and the account display 6100-DXB-SAL. '
       'Used by: Profit and loss by dimension, Report by hierarchy, the general ledger.',
       regs=('dimtype', 'dimvalue', 'accdim', 'dimcheck'), settings=('segment_display', 'segment_separator'), in_use=_n(DimensionType)),
    _F('hierarchies', 'Reporting hierarchies', 'Reports', 'Several trees over the same accounts (IFRS, management, Arabic, VAT, corporate tax, group) with '
       'unlimited levels and the unmapped-account check. Used by: Report by hierarchy.', regs=('hierarchy', 'hnode'), in_use=_n(Hierarchy)),
    _F('chart_levels', 'Group and local charts', 'Chart', 'Each account names its account in the group chart and in the local (statutory) chart – '
       'for group reporting and consolidation.', fields={'account': ('group_code', 'local_code')},
       in_use=lambda: GLAccount.objects.exclude(group_code='', local_code='').count()),
    _F('branch_books', 'Branches in the books', 'Analysis', 'Branch on every line; reports per branch.', fields={'eline': ('branch',), 'doc': ('branch',), 'payment': ('branch',),
                                                                                                                'journal': ('branch',), 'account': ('branch',), 'entry': ('branch',)}),
]
# v1.83.1 part 2
app.features += [
    _F('allocations', 'Allocations and statistical accounts', 'Analysis', 'Rent, IT or head-office costs moved to branches, departments or projects by fixed '
       'percentages or by a statistical account (head count, area, machine hours).', regs=('allocrule', 'statacc', 'statval'), needs=('dimensions',),
       in_use=_n(AllocRule)),
    _F('journal_templates', 'Journal templates', 'Books', 'Entries made often, with fixed amounts or a % of the amount you give and their dimensions.',
       regs=('jtemplate',), in_use=_n(JournalTemplate)),
    _F('schedules', 'Prepayments, accruals and deferred revenue', 'Books', 'Insurance or rent paid for a year, expenses building up before the bill, services '
       'invoiced in advance – spread month by month and posted every night.', regs=('schedule',), in_use=_n(Schedule)),
    _F('je_approval', 'Approval of journal entries', 'Books', 'Journal entries above an amount are approved before posting – by a finance manager other '
       'than the maker, or through a ZEO Flow approval flow.', settings=('je_approval_above', 'je_approval_flow'),
       in_use=lambda: Entry.objects.exclude(approval='').count()),
    _F('audit_period', 'Audit period 13', 'Books', 'Audit adjustments dated the last day of the year in a 13th period, kept apart from December; '
       'Reports › Trial balance with audit adjustments.', fields={'entry': ('audit_period',)}, in_use=_n(Entry, audit_period=True)),
    _F('close_checklist', 'Month-end checklist', 'Books', 'Before a period is closed ZEO checks drafts, the other apps\' journals, customer and '
       'supplier balances against their control accounts, bank reconciliations, recurring entries, schedules and revaluation; the rest is ticked.',
       regs=('closetask',), in_use=_n(CloseTask)),
    _F('netting', 'Netting customers against suppliers', 'Customers and suppliers', 'What a partner owes set off against what it is owed.',
       regs=('netting',), in_use=_n(Netting)),
    _F('writeoffs', 'Write-offs with approval', 'Customers and suppliers', 'Small balances and bad debts written off; above an amount a finance manager '
       'approves.', regs=('writeoff',), settings=('writeoff_above',), in_use=_n(WriteOff)),
]
# v1.83.1.3
app.features += [
    _F('budget_versions', 'Budget versions and control', 'Analysis', 'Original, revised and forecast budgets by account, dimension and month; manual journal '
       'entries and purchase orders over budget warned or blocked, open purchase orders as commitments.', regs=('budgetv', 'budgetline'),
       settings=('budget_control', 'budget_period', 'budget_on_po'), in_use=_n(BudgetVersion)),
    _F('asset_gl', 'Fixed assets in the books', 'Books', 'Depreciation runs, disposals and revaluations of Asset Management posted here; new asset cards from '
       'supplier bills; the register tied to the general ledger.', regs=('assetreval',), in_use=lambda: Entry.objects.filter(source='assets').count()),
    _F('intercompany', 'Inter-company', 'Group', 'Charges to group companies posted in both companies; due-from / due-to balances compared.',
       regs=('iclink', 'iccharge'), fields={'account': ('intercompany',)}, in_use=_n(IcLink)),
    _F('consolidation', 'Consolidation', 'Group', 'The group\'s companies added up on the group chart in the group currency, translated and with '
       'inter-company balances eliminated.', regs=('consgroup',), needs=('chart_levels',), in_use=_n(ConsGroup)),
]
# v1.83.1.4
app.features += [
    _F('opening_import', 'Opening balances from an old system', 'Chart', 'The old trial balance with segmented codes (6100-DXB-SAL) read into the account and '
       'its dimensions, old accounts mapped to the ZEO chart.', regs=('opening',), in_use=_n(OpeningBatch)),
    _F('leases', 'Leases (IFRS 16)', 'Books', 'Right-of-use assets and lease liabilities at present value, monthly interest and depreciation, current and '
       'non-current parts.', regs=('lease',), in_use=_n(Lease)),
    _F('ecl', 'Expected credit loss (IFRS 9)', 'Customers and suppliers', 'A provision matrix on the receivables ageing; the loss allowance adjusted.',
       regs=('ecl',), in_use=_n(EclMatrix)),
    _F('parallel_books', 'Parallel books (IFRS and local)', 'Books', 'An entry for every book or only for the IFRS or the local book; Reports › Trial '
       'balance by book.', fields={'entry': ('book',)}, in_use=lambda: Entry.objects.exclude(book='').count()),
    _F('statement_notes', 'Statements pack with notes', 'Reports', 'Note numbers on the lines of a reporting hierarchy; Reports › Financial statements pack.',
       fields={'hnode': ('note',)}, needs=('hierarchies',), in_use=lambda: HierarchyNode.objects.exclude(note='').count()),
]
app.presets = {
    'trading': ('Trading company', ('multi_currency', 'pdc', 'bank_rec', 'corporate_tax')),
    'services': ('Services company', ('pdc', 'bank_rec', 'cost_centres', 'corporate_tax', 'recurring')),
    'group': ('Group with branches', ('multi_currency', 'pdc', 'bank_rec', 'cost_centres', 'budgets', 'branch_books', 'corporate_tax', 'recurring',
                                      'dimensions', 'hierarchies', 'chart_levels', 'allocations', 'journal_templates', 'schedules', 'je_approval',
                                      'audit_period', 'close_checklist', 'netting', 'writeoffs', 'budget_versions', 'asset_gl', 'intercompany',
                                      'consolidation', 'opening_import', 'leases', 'ecl', 'parallel_books', 'statement_notes')),
    'all': ('Everything', tuple(f.key for f in app.features)),
}


# ------------------------------------------------------------------ hooks for the other kit apps (Sales 1.77, Purchase 1.78 …)
NO_VAT_COUNTRIES = ('QA', 'KW', 'QAT', 'KWT')   # v1.106.9 GCC states without VAT


def _company_cc():
    """v1.106.9 the company's own country (ISO code) – the tax country of Accounting stays 'AE' in a company without a VAT pack"""
    from django.db import connection
    from UserManagement.models import company as _C
    t = _C.objects.filter(schema_name=connection.schema_name).select_related('country').first()
    cc = (getattr(getattr(t, 'country', None), 'country_code', '') or '').upper()
    name = (getattr(getattr(t, 'country', None), 'country_name', '') or '').lower()
    return cc or ('QA' if 'qatar' in name else 'KW' if 'kuwait' in name else '')


def h_make_doc(*, kind, partner_id, date=None, lines=(), currency='', reference='', supplier_ref='', emirate='', branch_id=None, source='', source_ref='',
               original_id=None, post=True, user=None, payment_term_id=None, delivery_date=None, addresses=None):
    """v1.89.0 (#198): payment_term_id – the order's term (else the partner's); delivery_date – the base of "on delivery" instalments.
    another app makes an invoice / credit note / bill / debit note: lines [{product_id, description, qty, price, discount, tax_code, account_code, vat}]
    (vat: v1.107.3 the VAT already charged on this amount – kept instead of worked out again)
    → {id, number, total, status}"""
    doc = Document.objects.create(kind=kind, partner_id=partner_id, date=date or today(), currency=currency or '', reference=reference[:60],
                                  supplier_ref=supplier_ref[:60], emirate=emirate or (S.place_of_supply('', branch_id) if kind in ('invoice', 'credit') else ''),   # v1.106.9 gap 4
                                  branch_id=branch_id, source=source[:30], source_ref=str(source_ref)[:60], original_id=original_id, created_by=user)
    if doc.currency and doc.currency.upper() == S.base_currency():
        doc.currency = ''
    if doc.currency:
        doc.rate = S.fx(doc.currency, doc.date)
    from ZeoMasters import terms as _T   # v1.89.0 (#198): the customer term on invoices, the supplier term on bills; the whole term
    from ZeoMasters.models import PaymentTerm as _PTm
    pt = (_PTm.objects.filter(pk=payment_term_id).first() if payment_term_id else None) or _T.term_for(doc.partner, sale=kind in ('invoice', 'credit'))
    doc.payment_term = pt
    if delivery_date and not doc.supply_date:
        doc.supply_date = delivery_date
    rows = _T.schedule(pt, doc.date, 0)
    doc.due_date = rows[0]['due'] if rows else doc.date
    # v1.89.0 (#196) the addresses as issued: given by the app, else copied from the original invoice (a credit note), else the partner's
    ad = dict(addresses or {})
    if not ad and doc.original_id:
        o_ = doc.original
        ad = {k: getattr(o_, k) for k in ('sold_to_name', 'bill_to_name', 'bill_to_address', 'bill_to_trn', 'ship_to_address')}
    if not ad and kind in ('invoice', 'credit'):
        from ZeoMasters.addresses import default_address, snapshot
        sn = snapshot(doc.partner, default_address(doc.partner, 'invoice'))
        ad = {'bill_to_name': sn['name'], 'bill_to_address': sn['address'], 'bill_to_trn': sn['trn']}
    for k in ('sold_to_name', 'bill_to_name', 'bill_to_address', 'bill_to_trn', 'ship_to_address'):
        if ad.get(k) is not None:
            setattr(doc, k, str(ad[k])[:200] if k in ('sold_to_name', 'bill_to_name') else str(ad[k])[:40] if k == 'bill_to_trn' else str(ad[k]))
    doc.save()
    use = 'sale' if kind in ('invoice', 'credit') else 'purchase'
    for x in lines:
        # v1.81.1 fix: Sales sends the VAT treatment (SR, ZR, EX) and Accounting's codes are SR-S / SR-P – the invoice of a sales
        # order was made without VAT. A code that is not a tax code is taken as the treatment of a tax of this use.
        # v1.106.9 a UAE-style code (SR-P, ZR-P, EX-P) in a company of another country: the company's code of that treatment
        # v1.107.21 (P2 round 1): a code of the other use is not taken when this use has the treatment – a bill with a retention held
        # (sent as "OS") found the sales code OS and was refused ("OS, a sales tax – choose a purchase tax")
        t = (Tax.objects.filter(code=x['tax_code'], use=use).first() or Tax.objects.filter(use=use, treatment=x['tax_code'], is_active=True).order_by('id').first()
             or Tax.objects.filter(code=x['tax_code']).first()
             or (Tax.objects.filter(use=use, treatment=str(x['tax_code']).upper().split('-')[0], is_active=True).order_by('id').first()
                 if str(x['tax_code']).upper().split('-')[0] in ('SR', 'ZR', 'EX', 'OS') else None)) \
            if x.get('tax_code') else \
            Tax.objects.filter(use=use, treatment='SR', is_active=True).order_by('id').first() if S.settings().vat_registered else None
        if t is not None and t.use != use and t.treatment == 'OS':
            t = None   # v1.107.21 out of the scope of VAT, and this side has no such code: the line carries no VAT code (in no box of the return)
        # v1.106.5 a VAT-registered company asked for standard-rated VAT with no such code: refuse (before, the line went out without VAT)
        std = not x.get('tax_code') or str(x['tax_code']).upper() in ('SR', 'S') or str(x['tax_code']).upper().startswith('SR')
        # v1.106.9 only where VAT exists: Qatar and Kuwait levy none, so a company there (VAT-registered by default) invoices without VAT
        no_vat_country = _company_cc() in NO_VAT_COUNTRIES
        S.must(t is not None or not std or not S.settings().vat_registered or no_vat_country,
               f'There is no active standard-rated VAT code for {"sales" if use == "sale" else "purchases"} in Accounting, so this '
               f'{"invoice" if use == "sale" else "bill"} would go out without VAT. Add one on Accounting › Tax codes (or load the country tax pack).', 'tax')
        acc = GLAccount.objects.filter(code=x['account_code']).first() if x.get('account_code') else None
        DocumentLine.objects.create(doc=doc, product_id=x.get('product_id'), description=(x.get('description') or '')[:255], account=acc,
                                    uom_id=x.get('uom_id'),   # v1.107.10 the unit of the order line
                                    qty=Decimal(str(x.get('qty') or 1)), price=Decimal(str(x.get('price') or 0)), discount=Decimal(str(x.get('discount') or 0)), tax=t,
                                    dims=x.get('dims') or {},   # v1.93.0 (#165) the project dimension of a Sales / Purchase line
                                    fixed_vat=Decimal(str(x['vat'])) if x.get('vat') is not None else None)   # v1.107.3 the VAT as charged
    for ln in doc.lines.filter(account__isnull=True).select_related('product'):
        ln.account = (ln.product and S._product_account(ln.product, use == 'sale')) or S.account('revenue' if use == 'sale' else 'expense')
        ln.save(update_fields=['account'])
    S.calc_doc(doc)
    if post:
        run(lambda: S.post_doc(doc, user))
    doc.refresh_from_db()
    return {'id': doc.pk, 'number': doc.number, 'total': float(doc.total), 'status': doc.status,
            'net': float(doc.net), 'vat': float(doc.vat)}   # v1.101.2 the calling app keeps the net and VAT of the document too


def h_doc_status(*, doc_id):
    d_ = Document.objects.filter(pk=doc_id).first()
    if d_ is None:
        return None
    last = d_.allocations.filter(payment__status__in=('posted', 'pdc', 'cleared')).order_by('-payment__date').values_list('payment__date', flat=True).first()
    return {'status': d_.status, 'balance': float(d_.balance), 'number': d_.number, 'paid_on': last}   # v1.89.0 (#199) when it was paid


def h_partner_balance(*, partner_id, sale=True, on=None):
    """what the partner owes (sale) / is owed – open documents less payments on account, in the company currency; overdue part.
    v1.107.10 `on` (a past date): the balance and the overdue days as they stood that day – a back-dated order is judged on its
    own date, not on today (an invoice paid later, or not yet due then, is not overdue for it)."""
    kinds = ('invoice', 'credit') if sale else ('bill', 'debit')
    t = today()
    past = None
    if on:
        on = d(on) if isinstance(on, str) else on
        if on < t:
            past, t = on, on
    pay_ok = ('posted', 'pdc', 'cleared')
    open_ = overdue = Decimal(0)
    oldest = None
    docs = Document.objects.filter(partner_id=partner_id, kind__in=kinds, status__in=('posted', 'part_paid') if past is None else ('posted', 'part_paid', 'paid'))
    if past is not None:
        docs = docs.filter(date__lte=past)
    for x in docs:
        bal = x.balance
        if past is not None:   # add back what was paid after that day
            later = x.allocations.filter(payment__status__in=pay_ok, payment__date__gt=past).aggregate(
                s=Sum('doc_amount'), a=Sum('amount'))
            bal += (later['s'] or later['a'] or 0)
            if bal == 0:
                continue
        amt = bal * (x.rate or 1) * S.doc_sign(x)
        open_ += amt
        if x.due_date and x.due_date < t and amt > 0:
            overdue += amt
            if x.kind == kinds[0] and (oldest is None or x.due_date < oldest):
                oldest = x.due_date
    pays = Payment.objects.filter(partner_id=partner_id, kind='receipt' if sale else 'payment', status__in=pay_ok)
    if past is None:
        onacc = pays.filter(unallocated__gt=0).aggregate(s=Sum('unallocated'))['s'] or 0
    else:   # received by that day and not (yet) allocated to a document of that day or before
        onacc = Decimal(0)
        for pm in pays.filter(date__lte=past):
            used = pm.allocations.filter(doc__date__lte=past).aggregate(s=Sum('amount'))['s'] or 0
            onacc += max(Decimal(pm.amount) - Decimal(used), Decimal(0))
    # v1.89.0 (#197) post-dated cheques in hand (received, not cleared): they already reduce `open`; credit control may add them back
    pdc = Payment.objects.filter(partner_id=partner_id, kind='receipt' if sale else 'payment', status='pdc').aggregate(s=Sum('amount'))['s'] or 0
    return {'open': float(open_ - onacc), 'overdue': float(overdue), 'oldest_overdue_days': (t - oldest).days if oldest else 0, 'pdc': float(pdc)}


app.hooks.update({'make_doc': h_make_doc, 'doc_status': h_doc_status, 'partner_balance': h_partner_balance})

app.doc_pdf = True   # v1.86.0 (#222) the printed documents (quotation, purchase order, tax invoice …) – api/r/<kind>/<id>/pdf/


# ------------------------------------------------------------------ v1.83.2.1 bank and cash (#150) – ZeoLedger/banking.py
from django.http import HttpResponse   # noqa: E402

from zeo.appkit import features as FT   # noqa: E402

from . import banking as BK   # noqa: E402
from .closing import parse_dims as _pd   # noqa: E402
from .models import (Bank, BankRule, CashCount, ChequeBook, DepositSlip, GatewaySettlement, IbanChange, PaymentLine, PettyTopUp, Signatory,   # noqa: E402
                     UAE_COINS, UAE_NOTES)

app.settings_fields = tuple(app.settings_fields) + ('dual_release_above', 'pdc_alert_days')
app.option('bank-list', lambda: Bank.objects.filter(is_active=True), lambda x: str(x), ('code', 'name', 'swift'), Bank)


def _partners():
    from django.apps import apps as dj
    return dj.get_model('ZeoMasters', 'Partner').objects.filter(is_active=True) if hasattr(dj.get_model('ZeoMasters', 'Partner'), 'is_active') \
        else dj.get_model('ZeoMasters', 'Partner').objects.all()


app.option('partners', _partners, lambda x: str(x), ('name',))

R(Reg('bank', Bank, 'Bank', 'Banks', 'Setup', cols=('code', 'name', 'swift', 'routing', 'is_active'), form=('code', 'name', 'name_ar', 'swift', 'routing', 'country', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name', 'swift'), filters=('is_active',), title='code', subtitle='name', files=False,
      help='The banks the company works with: SWIFT / BIC and the UAE routing code. Each bank account (Journals and bank accounts) names its bank.'))
app.regs['bank'].local_cols = {'name': 'name_ar'}

# the bank account: its bank, kind, number, overdraft, petty cash custodian and float, gateway fees; the IBAN changed only through an approved request
_j = app.regs['journal']
_j.form = tuple(_j.form) + ('bank', 'bank_branch', 'account_kind', 'account_no', 'overdraft_limit', 'custodian', 'float_amount', 'fee_account')
_j.info = tuple(_j.info) + ('recon_locked',)
_j.children = tuple(_j.children) + (('Signatories', 'signatory', 'journal'), ('Cheque books', 'chequebook', 'journal'))
_j_old_check = _j.check


def _auto_posted_codes():
    """v1.106.13 (B12-12) the accounts the other apps post to by themselves: the payroll / settlement / expense accounts of Accounting
    settings (as ZEO's chart reads them), the salary components' accounts and the pension account – a journal reconciled on one of them
    would refuse those postings"""
    out = set()
    try:
        from ZeoAccounting import services as AS
        from ZeoAccounting.models import AccountMap
        bs = AS.book_settings()
        for f in AS.settings()._meta.concrete_fields:
            if f.name.endswith('_account'):
                out.add(str(getattr(bs, f.name, '') or ''))
        for k in AS.ZEO_BOOK_DEFAULTS:
            v = getattr(bs, k, None)
            if v:
                out.add(str(v))
        out.add(AS.ZEO_PENSION)
        for d_, c_ in AccountMap.objects.values_list('debit_account', 'credit_account'):
            out |= {d_, c_}
    except Exception:   # noqa: BLE001 – no Accounting settings (HR-only company)
        pass
    return {x for x in out if x}


def journal_check2(o, request, old):
    if _j_old_check:
        _j_old_check(o, request, old)
    # v1.105.3 (multi-branch test): a bank journal took an account of the group "Operating expense" as its bank account, so the bank
    # balance showed in the profit and loss and not on the balance sheet
    if o.kind in ('bank', 'cash') and o.account_id and (old is None or old.account_id != o.account_id or old.kind != o.kind) \
            and S.GROUP_TYPE.get(o.account.group) != 'asset':
        raise AppError('The account of a bank or cash journal must be an asset account – a Bank or Cash account (Chart of accounts › Group).', 'account')
    # v1.106.13 (QA 12, B12-12): the account of any journal (a card, an escrow, a general journal with an account) is a balance-sheet account
    # outside the customer, supplier, VAT and stock ledgers. A demo journal had Cost of goods sold as its "bank account"; reconciling it locked
    # COGS up to 24/11/2026, so 27 stock journals (4,970.14) stayed in the outbox and the GL fell short of the stock valuation
    if o.account_id and (old is None or old.account_id != o.account_id):
        if o.account.type not in ('asset', 'liability'):
            raise AppError(tr("{0} is not a balance-sheet account – a journal's account is a bank, cash, card or escrow account.", str(o.account)), 'account')
        run(lambda: S.must_plain_account(o.account, 'account', 'account'))
        if o.account.code in _auto_posted_codes():   # v1.106.13 (B12-12) the payroll accounts (a demo card on Salaries payable, reconciled, stopped payroll)
            raise AppError(tr('{0} is posted by the other apps (payroll, settlements, expenses) – choose another account.', str(o.account)), 'account')
    o.iban = BK.clean_iban(o.iban)
    if o.iban:
        pb = BK.iban_problem(o.iban)
        if pb:
            raise AppError(pb, 'iban')
    if old is not None and old.iban and o.iban != old.iban and FT.on(app, 'bank_accounts'):
        raise AppError('The IBAN of a bank account is changed only through "Change the IBAN" (approved by another finance manager).', 'iban')
    if old is not None and old.recon_locked != o.recon_locked:
        o.recon_locked = old.recon_locked


_j.check = journal_check2


def a_import(o, request, f):
    up = f.files.get('file') if f.files else None
    content = up.read() if up else f.s('text')
    if not content:
        raise AppError('Choose the bank\'s file or paste the statement.', 'file')
    st, skipped, auto = run(lambda: BK.import_statement(o, content, f.s('format'), getattr(up, 'name', '') or 'Pasted', request.user))
    sug = st.lines.exclude(suggestion={}).count()
    app.event('journal', o.pk, f'Statement {st} read: {st.lines.count()} lines', request.user)
    return st if not (skipped or auto) else {'message': f'Statement {st}: {st.lines.count()} lines read, {sug} with a suggestion, {auto} entered by the rules'
                                             + (f'; {skipped} read before and left out' if skipped else '') + '.'}


def a_iban(o, request, f):
    ch = run(lambda: BK.request_iban(o, f.s('iban'), f.s('reason'), request.user))
    app.event('journal', o.pk, f'IBAN change requested: {ch.new_iban}', request.user)
    return {'message': 'The change is waiting for approval by another finance manager (Bank and cash › IBAN changes).'}


def a_unlock(o, request, f):
    if not o.recon_locked:
        raise AppError('The account is not locked.')
    old = o.recon_locked
    o.recon_locked = f.dt('date') if f.dt('date') and f.dt('date') < old else None
    Journal.objects.filter(pk=o.pk).update(recon_locked=o.recon_locked)
    app.event('journal', o.pk, f'Reconciliation unlocked (was up to {old:%d/%m/%Y}): {f.s("reason")}', request.user)
    return {'message': 'Unlocked' + (f' – still locked up to {o.recon_locked:%d/%m/%Y}.' if o.recon_locked else '.')}


def a_topup_req(o, request, f):
    src = Journal.objects.filter(pk=f.i('from', True)).first()
    t = run(lambda: BK.request_topup(o, src, request.user, f.dt('date')))
    return t


def journal_extra2(o, request):
    if o.kind not in ('bank', 'cash') or not o.account_id:
        return {}
    t = today()
    out = {'totals': {'book_balance': money(S.balance(o.account, t))}}
    rec = BK.reconcile_at(o, t)
    if rec['bank'] is not None:
        out['totals'].update({'bank_balance': money(rec['bank']), 'difference': money(rec['difference'])})
        out['totals']['lines_to_sort'] = BankLine.objects.filter(statement__journal=o, matched=False).count()
    if o.float_amount:
        out['totals']['petty_cash_float'] = money(o.float_amount)
        out['totals']['top_up_needed'] = money(max(Decimal(0), o.float_amount - S.balance(o.account, t)))
    return out


_j.extra = journal_extra2
_j.actions += [
    Act('import', 'Import a statement', a_import, lambda o, r: o.kind in ('bank', 'cash') and app.any(r, *ACC), style='primary',
        fields=(('file', 'Statement file (Excel, CSV, PDF, MT940, CAMT.053)', 'file', False), ('text', 'Or paste the statement', 'textarea', False),
                ('format', 'Format', 'choice:=Find out|csv=CSV|xlsx=Excel|pdf=PDF statement|mt940=MT940|camt053=CAMT.053', False))),
    Act('iban', 'Change the IBAN', a_iban, lambda o, r: o.kind == 'bank' and app.any(r, *ACC),
        fields=(('iban', 'New IBAN', 'text', True), ('reason', 'Reason (the bank\'s letter)', 'text', True))),
    Act('unlock', 'Unlock the reconciliation', a_unlock, lambda o, r: bool(o.recon_locked) and app.any(r, *MGR), style='danger',
        fields=(('date', 'Keep locked up to (empty: unlock all)', 'date', False), ('reason', 'Reason', 'text', True))),
    Act('topup', 'Ask for a petty cash top-up', a_topup_req, lambda o, r: bool(o.float_amount) and app.any(r, *ALL[:4]),
        fields=(('from', 'Paid from', 'opt:banks', True), ('date', 'Date (empty: today)', 'date', False))),
]


def sig_check(o, request, old):
    if o.journal.kind not in ('bank', 'cash'):
        raise AppError('Signatories belong to a bank account.', 'journal')


R(Reg('signatory', Signatory, 'Signatory', 'Signatories', 'Bank and cash', cols=('user', 'group', 'limit', 'is_active'), form=('journal', 'user', 'group', 'limit', 'is_active'),
      manage=MGR, view=ALL, child_of='journal', search=(), filters=('is_active',), title='user', check=sig_check, files=False, deletable=True,
      help='Who signs for the bank account and up to which amount; with groups A and B a payment needs one signature of each group.'))


def book_check(o, request, old):
    if o.last_no < o.first_no:
        raise AppError('The last number is before the first.', 'last_no')
    clash = ChequeBook.objects.filter(journal=o.journal, first_no__lte=o.last_no, last_no__gte=o.first_no).exclude(pk=o.pk).first()
    if clash:
        raise AppError(f'The numbers overlap the cheque book {clash}.', 'first_no')
    if not o.next_no:
        o.next_no = o.first_no


def book_extra(o, request):
    used = sorted(BK.used_numbers(o))
    return {'totals': {'used': len(used), 'cancelled': len(o.voided or []), 'left': max(0, o.last_no - (o.next_no or o.first_no) + 1)}}


def a_void(o, request, f):
    n = run(lambda: BK.void_cheque(o, f.s('number'), f.s('reason')))
    app.event('chequebook', o.pk, f'Cheque {n} cancelled: {f.s("reason")}', request.user)
    return {'message': f'Cheque {n} cancelled.'}


R(Reg('chequebook', ChequeBook, 'Cheque book', 'Cheque books', 'Bank and cash', cols=('journal', 'first_no', 'last_no', 'next_no', 'layout', 'status'),
      form=('journal', 'first_no', 'last_no', 'next_no', 'digits', 'layout', 'positions', 'words_lang', 'status'), manage=ACC, view=ALL, child_of='journal',
      search=(), filters=('status',), title='first_no', check=book_check, extra=book_extra, files=False, info=('voided',),
      actions=[Act('void', 'Cancel a cheque number', a_void, lambda o, r: app.any(r, *ACC), style='danger',
                   fields=(('number', 'Cheque number', 'text', True), ('reason', 'Reason (spoiled, lost …)', 'text', True)))],
      help='The cheque leaves of a bank account: cheque payments take the next number; cancelled leaves are kept in the cheque register. The UAE layout '
           'prints the date, the payee, the amount in words (English, Arabic or both) and in figures with "A/C Payee Only".'))


def rule_check(o, request, old):
    if not (o.contains or '').strip():
        raise AppError('Enter the words to look for in the statement line.', 'contains')
    if o.account.control in ('receivable', 'payable'):
        raise AppError('A rule enters an expense, income or other account – customers and suppliers are sorted on the line.', 'account')
    o.dims = _pd(o.dims) if isinstance(o.dims, str) else (o.dims or {})

R(Reg('bankrule', BankRule, 'Bank rule', 'Bank rules', 'Bank and cash', cols=('seq', 'name', 'journal', 'contains', 'direction', 'account', 'tax', 'auto_post', 'is_active'),
      form=('name', 'journal', 'contains', 'direction', 'amount_from', 'amount_to', 'account', 'tax', 'auto_post', 'seq', 'is_active'), manage=ACC, view=ALL,
      search=('name', 'contains'), filters=('journal', 'is_active'), title='name', check=rule_check, files=False, deletable=True,
      help='Statement lines whose text contains the words (e.g. "DEWA", "ETISALAT", "CHARGES") get this account and VAT as their suggestion when the '
           'statement is read; with "enter in ZEO on import" they are entered straight away.'))
app.regs['bankrule'].dyn, app.regs['bankrule'].dyn_store = DM.dyn_fields, 'dims'

# receipts and payments: charges, cheque book, voucher lines against the general ledger, release by signatories, the cheque print, returned cheques
_p = app.regs['payment']
_p.form = tuple(_p.form) + ('charges', 'charges_account', 'cheque_book')
# v1.107.10 (QA 12) "Bank / cash" and "To bank / cash" of a receipt or payment list only the journals with a bank or cash account – they listed
# every journal (Sales, Purchases, Year end, Exchange revaluation, From other ZEO apps …), and the voucher was refused only when posted
app.option('pay-journals', lambda: Journal.objects.filter(is_active=True).filter(Q(kind__in=('bank', 'cash')) | Q(account__isnull=False)),
           lambda x: str(x), ('code', 'name'))
_p.field_options = {**(getattr(_p, 'field_options', None) or {}), 'journal': 'pay-journals', 'to_journal': 'pay-journals'}
_p.info = tuple(_p.info) + ('approvals', 'printed_at', 'deposit', 'bounce_charges', 'replaced_by')
_p.children = tuple(_p.children) + (('Against the general ledger', 'pline', 'payment'),)


def pay_check2(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('A posted receipt / payment is not changed – reverse it.')
    if o.method == 'cheque' and not o.cheque_no and not (o.kind == 'payment' and (o.cheque_book_id or BK.cheque_book_for(o.journal))):
        raise AppError('Enter the cheque number.', 'cheque_no')
    if o.currency and o.currency.upper() == S.base_currency():
        o.currency = ''
    if not o.currency and o.amount:   # v1.107.14 (QA 4/16 by hand) a receipt of 100.555 in an AED company was saved as typed
        from zeo.money import places, rmoney
        v = Decimal(str(o.amount))
        if v != rmoney(v):
            raise AppError(tr('The company currency has {0} decimals – type {1}.', places(), f'{rmoney(v):,}'), 'amount')
    if old is not None and old.status == 'draft' and old.approvals and (o.amount != old.amount or o.journal_id != old.journal_id):
        o.approvals = []   # a released payment that is changed is released again


_p.check = pay_check2
_p_old_extra = _p.extra


def pay_extra2(o, request):
    out = _p_old_extra(o, request) if _p_old_extra else {}
    if BK.release_needed(o):
        out.setdefault('totals', {})['signatures'] = f'{len(o.approvals or [])} of 2'
    if o.method == 'cheque' and o.kind == 'payment' and o.amount:
        t = BK.cheque_text(o)
        out.setdefault('totals', {}).update({'amount_in_words': t['words_en'], 'amount_in_words_arabic': t['words_ar']})
    if o.status == 'draft' and o.kind != 'transfer':
        # v1.107.10 (QA 12) a draft showed "Unallocated 0.00" before anything was allocated – the stored figure is set when it is posted;
        # until then the screen shows what is left of the amount after the allocations made so far
        left = S.r2((o.amount or 0) - sum((a.amount or 0 for a in o.allocations.all()), Decimal(0)))
        out['unallocated'] = f'{left:.2f}'
    return out


_p.extra = pay_extra2


def a_release(o, request, f):
    n = run(lambda: BK.approve_payment(o, request.user))
    app.event('payment', o.pk, f'Released by {request.user} ({n} of 2)', request.user)
    return {'message': f'Released ({n} of 2).' + (' It can be posted now.' if n >= 2 else ' A second signatory releases it too.')}


def a_print_cheque(o, request, f):
    pdf = run(lambda: BK.cheque_pdf(o))
    app.event('payment', o.pk, f'Cheque {o.cheque_no} printed', request.user)
    r = HttpResponse(pdf, content_type='application/pdf')
    r['Content-Disposition'] = f'inline; filename="cheque-{o.cheque_no}.pdf"'
    return r


def a_bounce2(o, request, f):
    run(lambda: BK.bounce_with_charges(o, f.dt('date'), request.user, f.n('charges') or 0, f.b('recharge'), f.s('note')))
    app.event('payment', o.pk, f'Cheque returned: {f.s("note")}', request.user)
    return {'message': f'Cheque {o.cheque_no} returned – the invoices are open again' + (f'; charges {o.bounce_charges:,.2f} booked.' if o.bounce_charges else '.')}


def a_replace(o, request, f):
    n = run(lambda: BK.replace_cheque(o, f.s('cheque_no'), f.dt('cheque_date', True), request.user))
    app.event('payment', o.pk, f'Replaced by a new cheque {n.cheque_no}', request.user)
    return n


_p.actions = [a for a in _p.actions if a.name != 'bounce'] + [
    Act('release', 'Release (signatory)', a_release, lambda o, r: o.status == 'draft' and o.kind != 'receipt' and BK.release_needed(o), style='primary'),
    Act('cheque', 'Print the cheque', a_print_cheque, lambda o, r: o.method == 'cheque' and o.kind == 'payment' and o.status in ('posted', 'pdc', 'cleared')
        and app.any(r, *ACC)),
    Act('bounce', 'Cheque returned', a_bounce2, lambda o, r: o.method == 'cheque' and o.status in ('pdc', 'posted', 'cleared') and app.any(r, *ACC), style='danger',
        fields=(('date', 'Returned on', 'date', False), ('note', 'Reason', 'text', True), ('charges', 'Bank charges', 'money', False),
                ('recharge', 'Charge them to the customer', 'bool', False))),
    Act('replace', 'Replacement cheque', a_replace, lambda o, r: o.status == 'bounced' and not o.replaced_by_id and app.any(r, *ACC), style='primary',
        fields=(('cheque_no', 'New cheque number', 'text', True), ('cheque_date', 'Cheque date', 'date', True))),
]


def pline_check(o, request, old):
    if o.payment.status != 'draft':
        raise AppError('The voucher is posted.')
    if not o.payment.currency and o.amount:   # v1.107.14 the company currency's decimals, as on the voucher itself
        from zeo.money import places, rmoney
        v = Decimal(str(o.amount))
        if v != rmoney(v):
            raise AppError(tr('The company currency has {0} decimals – type {1}.', places(), f'{rmoney(v):,}'), 'amount')
    if o.tax_id and not o.vat:
        o.vat = S.r2(o.amount * o.tax.rate / 100)
    if not o.tax_id:
        o.vat = 0


R(Reg('pline', PaymentLine, 'Voucher line', 'Against the general ledger', 'Bank and cash', cols=('account', 'description', 'amount', 'tax', 'vat'),
      form=('payment', 'account', 'description', 'amount', 'tax', 'vat'), manage=ACC, view=VIEW, create=('gl_ar', 'gl_ap'), child_of='payment', search=('description',),
      filters=(), title='account', check=pline_check, files=False, deletable=True, edit_when=lambda o: o.payment.status == 'draft',
      help='A receipt or payment without a customer or supplier: the accounts it goes to, before VAT, with the VAT and the dimensions.'))
app.regs['pline'].dyn, app.regs['pline'].dyn_store = DM.dyn_fields, 'dims'

# statements: suggestions with confidence, sorting a line (match or enter in ZEO), reconciled at a difference of 0
_s = app.regs['statement']
_s.form = tuple(_s.form)
_s.info = ('source', 'file_name')


def a_match2(o, request, f):
    run(lambda: BK.suggest(o))
    n = run(lambda: BK.auto_match(o, int(f.n('minimum') or 70), request.user))
    left = o.lines.filter(matched=False).count()
    return {'message': f'{n} line(s) matched (confidence {int(f.n("minimum") or 70)} % or more); {left} left to sort.'}


def a_done2(o, request, f):
    run(lambda: BK.finish_statement(o, request.user))
    app.event('statement', o.pk, 'Reconciled – the bank account is locked up to the statement date', request.user)
    return {'message': f'Reconciled. {o.journal} is locked up to {o.date:%d/%m/%Y}.'}


def stmt_extra2(o, request):
    rows = []
    for x in o.lines.all():
        sg = x.suggestion or {}
        what = ''
        if x.matched:
            what = f'Entered as {x.entry.number}' if x.entry_id else 'Matched'
        elif sg.get('kind') == 'match':
            nums = list(EntryLine.objects.filter(pk__in=sg.get('lines') or []).values_list('entry__number', flat=True))
            what = 'Match ' + ', '.join(n or '' for n in nums)
        elif sg.get('kind') == 'rule':
            what = f'Rule: {sg.get("account")}' + (f' with {sg.get("tax")}' if sg.get('tax') else '')
        rows.append({'id': x.pk, 'date': d(x.date), 'description': x.description, 'reference': x.reference, 'amount': money(x.amount),
                     'status': 'Sorted' if x.matched else 'To sort', 'suggestion': what, 'confidence': x.confidence if not x.matched and sg else None})
    out = {'tables': [tbl('Statement lines', [('date', 'Date', 'text'), ('description', 'Description', 'text'), ('reference', 'Reference', 'text'),
                                              ('amount', 'Amount', 'number'), ('status', 'Status', 'text'), ('suggestion', 'Suggestion', 'text'),
                                              ('confidence', 'Confidence %', 'number')], rows)]}
    if o.journal.account_id:
        rec = BK.reconcile_at(o.journal, o.date)
        if rec['bank'] is not None:
            out['totals'] = {'book_balance': money(rec['book']), 'receipts_not_on_the_bank': money(rec['outstanding_in']),
                             'payments_not_on_the_bank': money(rec['outstanding_out']), 'bank_lines_not_in_the_books': money(rec['unentered']),
                             'bank_balance': money(rec['bank']), 'difference': money(rec['difference'])}
    return out


_s.extra = stmt_extra2
_s.actions = [Act('match', 'Suggest and match', a_match2, when(('open',), *ACC), style='primary',
                  fields=(('minimum', 'Match the suggestions of at least (confidence %, empty: 70 – the same amount up to 2 days apart)', 'number', False),)),
              Act('done', 'Reconciled', a_done2, when(('open',), *ACC),
                  confirm='Every line is sorted and the difference is 0: the bank account is locked up to the statement date.')]
_s.help = ('The bank\'s statement read from its file (or typed): each line is matched with the books (one line or several adding up to it – shown with '
           'a confidence) or entered in ZEO from the line (an expense with VAT and dimensions, a transfer, a customer receipt, a supplier payment). '
           'Reconciled when every line is sorted and the difference is 0; the account is then locked up to the statement date.')

_b = app.regs['bline']
_b.info = ('matched', 'confidence', 'counterparty', 'entry')
# v1.107.14 a reconciled statement could still be edited (its closing balance changed to anything while it stayed "Reconciled"), and a
# matched line's amount or date changed under its match: both are locked – Undo the match first, a reconciled statement stays as it is
_s.edit_when = lambda o: o.status == 'open'
_b.edit_when = lambda o: o.statement.status == 'open' and not o.matched


def a_bl_match(o, request, f):
    nums = [x.strip() for x in f.s('entries').replace(';', ',').split(',') if x.strip()]
    if nums:
        ids = list(EntryLine.objects.filter(entry__number__in=nums, posted=True, account=o.statement.journal.account, bank_line__isnull=True)
                   .values_list('pk', flat=True))
    else:
        sg = o.suggestion or {}
        if sg.get('kind') != 'match':
            raise AppError('There is no suggested match – give the entry numbers.', 'entries')
        ids = sg['lines']
    run(lambda: BK.match(o, ids, request.user))
    return {'message': 'Matched.'}


def a_bl_enter(o, request, f):
    how = f.s('how') or ('account' if (o.suggestion or {}).get('kind') == 'rule' else '')
    acc = GLAccount.objects.filter(pk=f.i('account')).first() if f.i('account') else None
    tax = Tax.objects.filter(pk=f.i('tax')).first() if f.i('tax') else None
    if how == 'account' and acc is None and o.rule_id:
        acc, tax = o.rule.account, tax or o.rule.tax
    to_j = Journal.objects.filter(pk=f.i('to_journal')).first() if f.i('to_journal') else None
    from django.apps import apps as dj
    partner = dj.get_model('ZeoMasters', 'Partner').objects.filter(pk=f.i('partner')).first() if f.i('partner') else None
    dims = _pd(f.s('dims')) if f.s('dims') else ((o.rule.dims or {}) if o.rule_id else {})
    e = run(lambda: BK.enter_line(o, how, request.user, account=acc, tax=tax, dims=dims, to_journal=to_j, partner=partner, description=f.s('description')))
    return {'message': f'Entered as {e.number} and matched.'}


def a_bl_undo(o, request, f):
    run(lambda: BK.unmatch(o, request.user))
    return {'message': 'The line is to sort again' + (' (its entry is reversed).' if o.entry_id else '.')}


_b.actions = [
    Act('match', 'Match', a_bl_match, lambda o, r: not o.matched and o.statement.status == 'open' and app.any(r, *ACC), style='primary',
        fields=(('entries', 'Entry numbers (empty: the suggestion)', 'text', False),)),
    Act('enter', 'Enter in ZEO', a_bl_enter, lambda o, r: not o.matched and o.statement.status == 'open' and app.any(r, *ACC),
        fields=(('how', 'As', 'choice:account=Expense, income, charge, interest or drawing|transfer=Transfer to / from another account|receipt=Customer receipt|'
                 'payment=Supplier payment', True), ('account', 'Account', 'opt:accounts', False), ('tax', 'VAT (included in the amount)', 'opt:taxes', False),
                ('dims', 'Dimensions (BR:DXB DEPT:SAL)', 'text', False), ('to_journal', 'Other bank / cash account', 'opt:banks', False),
                ('partner', 'Customer / supplier', 'opt:partners', False), ('description', 'Description', 'text', False))),
    Act('undo', 'Undo', a_bl_undo, lambda o, r: o.matched and o.statement.status == 'open' and app.any(r, *ACC), style='danger'),
]


# PDC deposit slips
def a_slip_fill(o, request, f):
    n = run(lambda: BK.fill_slip(o, f.dt('upto') or o.date))
    return {'message': f'{n} cheque(s) added – total {o.total:,.2f}.'}


def a_slip_dep(o, request, f):
    run(lambda: BK.deposit_slip(o))
    return {'message': 'Deposited.'}


def a_slip_clear(o, request, f):
    n = run(lambda: BK.clear_slip(o, f.dt('date'), request.user))
    return {'message': f'{n} cheque(s) cleared to {o.journal}.'}


def slip_extra(o, request):
    rows = [{'number': p.number, 'partner': str(p.partner), 'cheque_no': p.cheque_no, 'cheque_date': d(p.cheque_date), 'bank': p.cheque_bank,
             'amount': money(p.amount), 'status': p.get_status_display()} for p in o.payments.select_related('partner')]
    return {'tables': [tbl('Cheques', (('number', 'Receipt', 'text'), ('partner', 'Customer', 'text'), ('cheque_no', 'Cheque', 'text'), ('cheque_date', 'Cheque date', 'text'),
                                       ('bank', 'Drawn on', 'text'), ('amount', 'Amount', 'number'), ('status', 'Status', 'text')), rows)]}


R(Reg('deposit', DepositSlip, 'Deposit slip', 'PDC deposit slips', 'Bank and cash', cols=('number', 'journal', 'date', 'total', 'status'), form=('journal', 'date', 'notes'),
      manage=ACC, view=VIEW, search=('number',), filters=('journal', 'status'), title='number', extra=slip_extra, info=('total',), edit_when=lambda o: o.status == 'draft',
      actions=[Act('fill', 'Add the cheques due', a_slip_fill, when(('draft',), *ACC), style='primary', fields=(('upto', 'Cheques dated up to (empty: the slip date)', 'date', False),)),
               Act('deposit', 'Deposited at the bank', a_slip_dep, when(('draft',), *ACC)),
               Act('clear', 'Cleared', a_slip_clear, when(('deposited',), *ACC), style='primary', fields=(('date', 'Cleared on (empty: each cheque date)', 'date', False),))],
      help='Post-dated cheques received taken to the bank together: the slip lists the cheques due; when the bank clears them each moves from "PDC received" to the bank.'))


# petty cash
def a_tu_approve(o, request, f):
    run(lambda: BK.approve_topup(o, request.user))
    return {'message': 'Approved.'}


def a_tu_reject(o, request, f):
    o.status = 'rejected'
    o.save(update_fields=['status'])
    return {'message': 'Rejected.'}


def a_tu_pay(o, request, f):
    run(lambda: BK.pay_topup(o, request.user))
    return {'message': f'Paid ({o.payment.number}).'}


R(Reg('topup', PettyTopUp, 'Petty cash top-up', 'Petty cash top-ups', 'Bank and cash', cols=('number', 'journal', 'date', 'amount', 'status'),
      form=('journal', 'from_journal', 'date', 'amount', 'notes'), manage=ACC, view=VIEW, create=ALL[:4], search=('number',), filters=('journal', 'status'), title='number',   # v1.106.9: viewers / auditors only read (as the journal's top-up action)
      info=('requested_by', 'approved_by', 'payment'), edit_when=lambda o: o.status == 'draft',
      actions=[Act('approve', 'Approve', a_tu_approve, when(('draft',), *MGR), style='primary'),
               Act('reject', 'Reject', a_tu_reject, when(('draft',), *MGR), style='danger'),
               Act('pay', 'Pay', a_tu_pay, when(('approved',), *ACC), style='primary')],
      help='The custodian asks for the petty cash to be brought back to its float; a finance manager (not the custodian) approves; the transfer is posted.'))


def cc_defaults(o, request):
    if not o.counts:
        o.counts = [{'denomination': n, 'qty': 0} for n in UAE_NOTES] + [{'denomination': c, 'qty': 0} for c in UAE_COINS]


def cc_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('The count is done.')
    # v1.106.13 (QA 13) a count of the bank journal (4,799.60 counted against 257,500.00 in the bank) wrote the bank off to cash short;
    # closing, exchange and sales journals were counted too: only cash is counted – a bank is matched with its statement
    j = o.journal if o.journal_id else None
    if j is not None and not (j.kind == 'cash' or (j.kind == 'bank' and (j.account_kind or '') in ('cash', 'petty'))):
        raise AppError(f'{j} is not a cash journal – count the cash of a till, safe or petty cash; a bank account is matched with its '
                       f'statement (Bank reconciliation).', 'journal')
    BK.refresh_count(o)


def a_cc_done(o, request, f):
    run(lambda: BK.finish_count(o, request.user))
    return {'message': 'Count saved' + (f' – difference {o.difference:,.2f} posted to cash over and short ({o.entry.number}).' if o.entry_id else ' – no difference.')}


R(Reg('cashcount', CashCount, 'Cash count', 'Cash counts', 'Bank and cash', cols=('journal', 'date', 'counted', 'book', 'difference', 'status'),
      form=('journal', 'date', 'counts'), manage=ACC, view=VIEW,
      create=ACC + ('gl_ar', 'gl_ap', 'gl_vouchers'),   # v1.106.9 was every user of the company – a login with no rights could count a till
      search=(), filters=('journal', 'status'), title='date', defaults=cc_defaults, check=cc_check,
      info=('counted', 'book', 'difference', 'entry'), edit_when=lambda o: o.status == 'draft', files=False,
      tables={'counts': [('denomination', 'Note / coin (AED)', 'decimal'), ('qty', 'How many', 'decimal')]},
      actions=[Act('done', 'Finish the count', a_cc_done, when(('draft',), *ACC), style='primary', confirm='A difference to the book is posted to cash over and short.')],
      help='The cash counted by notes and coins against the book balance; the difference is posted to cash over and short.'))


# card and gateway settlements
def stl_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('The settlement is posted.')
    o.net = S.r2((o.gross or 0) - (o.fees or 0) - (o.vat or 0))


def a_stl_post(o, request, f):
    run(lambda: BK.post_settlement(o, request.user))
    return {'message': f'Posted ({o.entry.number}): {o.net:,.2f} into {o.bank}.'}


R(Reg('settlement', GatewaySettlement, 'Card settlement', 'Card and gateway settlements', 'Bank and cash', cols=('number', 'journal', 'bank', 'date', 'gross', 'fees', 'vat', 'net', 'status'),
      form=('journal', 'bank', 'date', 'reference', 'gross', 'fees', 'vat'), manage=ACC, view=VIEW, search=('number', 'reference'), filters=('journal', 'status'), title='number',
      check=stl_check, info=('net', 'entry'), edit_when=lambda o: o.status == 'draft',
      actions=[Act('post', 'Post', a_stl_post, when(('draft',), *ACC), style='primary')],
      help='The card acquirer or payment gateway pays the card sales net of its fees: the bank gets the net, the fees and their VAT are booked, the clearing account is emptied.'))


# IBAN changes
def a_iban_ok(o, request, f):
    run(lambda: BK.decide_iban(o, request.user, True))
    app.event('journal', o.journal_id, f'IBAN changed to {o.new_iban} (approved by {request.user})', request.user)
    return {'message': 'Approved – the IBAN is changed.'}


def a_iban_no(o, request, f):
    run(lambda: BK.decide_iban(o, request.user, False))
    return {'message': 'Rejected.'}


R(Reg('ibanchange', IbanChange, 'IBAN change', 'IBAN changes', 'Bank and cash', cols=('journal', 'old_iban', 'new_iban', 'status', 'requested_by', 'created_at'),
      form=('journal', 'new_iban', 'reason'), manage=MGR, view=ACC, create='none', search=('new_iban',), filters=('status',), title='new_iban',
      info=('old_iban', 'requested_by', 'decided_by', 'decided_at'),
      actions=[Act('approve', 'Approve', a_iban_ok, when(('waiting',), *MGR), style='primary'), Act('reject', 'Reject', a_iban_no, when(('waiting',), *MGR), style='danger')],
      help='A bank account\'s IBAN is changed only when another finance manager approves the request – against payment fraud.'))

app.features += [
    _F('bank_accounts', 'Bank accounts, signatories and cheque books', 'Bank', 'Banks, account kinds (current, call, deposit, escrow, card, gateway, petty '
       'cash), IBAN checks and approved IBAN changes, overdraft limits, signatories with limits, cheque books and the UAE cheque print.',
       regs=('bank', 'signatory', 'chequebook', 'ibanchange'),
       fields={'journal': ('bank', 'bank_branch', 'account_kind', 'account_no', 'overdraft_limit'), 'payment': ('cheque_book',)}, in_use=_n(Bank)),
    _F('bank_import', 'Bank statement import and rules', 'Bank', 'Statements read from CSV / Excel, PDF, MT940 and CAMT.053 and checked; suggestions with a '
       'confidence, one-to-many matches, bank rules; lines entered in ZEO from the statement; reconciled periods locked.', regs=('bankrule',),
       needs=('bank_rec',), in_use=lambda: BankStatement.objects.exclude(source='manual').count()),
    _F('dual_release', 'Payments released by two signatories', 'Bank', 'Payments above an amount are released by two signatories of the bank '
       'account, each within the signing limit, never the maker.', settings=('dual_release_above',), needs=('bank_accounts',),
       in_use=lambda: Payment.objects.exclude(approvals=[]).count()),
    _F('gl_vouchers', 'Vouchers against the general ledger', 'Bank', 'Receipts and payments without a customer or supplier: the accounts with VAT and '
       'dimensions; bank charges on the voucher.', regs=('pline',), fields={'payment': ('charges', 'charges_account')},
       in_use=_n(PaymentLine)),
    _F('pdc_slips', 'PDC deposit slips', 'Bank', 'Post-dated cheques due taken to the bank on a slip and cleared together; returned cheques with charges '
       'and replacements.', regs=('deposit',), needs=('pdc',), settings=('pdc_alert_days',), in_use=_n(DepositSlip)),
    _F('petty_cash', 'Petty cash and cash counts', 'Bank', 'A float per custodian, top-ups approved by a finance manager, cash counted by notes and coins.',
       regs=('topup', 'cashcount'), fields={'journal': ('custodian', 'float_amount')}, in_use=_n(PettyTopUp)),
    _F('card_settlements', 'Card and gateway settlements', 'Bank', 'Card sales paid by the acquirer or gateway net of fees and VAT.', regs=('settlement',),
       fields={'journal': ('fee_account',)}, in_use=_n(GatewaySettlement)),
    _F('bank_channels', 'Bank connections (host-to-host)', 'Bank', 'Payment files sent to the bank\'s server and statements and payment status '
       'files fetched every hour, over the bank\'s SFTP channel (#231, 1.101.2); Open Finance only through a provider licensed by the Central Bank.',
       regs=('channel', 'exchange'), needs=('bank_rec',), in_use=lambda: BankChannel.objects.count()),   # v1.101.3 a feature (a new company starts simple)
]
app.presets['group'] = (app.presets['group'][0], tuple(app.presets['group'][1]) + ('bank_accounts', 'bank_import', 'dual_release', 'gl_vouchers', 'pdc_slips',
                                                                                    'petty_cash', 'card_settlements', 'bank_channels'))
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


def my_work2(request):
    """v1.83.2.1 also: post-dated cheques due in the next days, payments waiting for my release, statement lines to sort, top-ups to approve"""
    out = my_work(request)
    if app.any(request, *ACC):
        due = BK.pdcs_due()
        if due.exists():
            out.append({'title': 'Post-dated cheques due', 'kind': 'payment', 'rows': [{'id': p.pk, 'title': f'{p.get_kind_display()} {p.partner} – cheque {p.cheque_no}',
                                                                                   'badge': f'{d(p.cheque_date)} {p.amount:,.2f}'} for p in due[:30]]})
        st = BankStatement.objects.filter(status='open', lines__matched=False).distinct()
        if st.exists():
            out.append({'title': 'Statement lines to sort', 'kind': 'statement', 'rows': [{'id': x.pk, 'title': f'{x.journal} {x}', 'badge': str(x.lines.filter(matched=False).count())}
                                                                                         for x in st[:20]]})
    mine = Signatory.objects.filter(user=request.user, is_active=True).values_list('journal_id', flat=True)
    if mine:
        rows = [{'id': p.pk, 'title': f'{p.partner or p.reference} – {p.amount:,.2f}', 'badge': f'{len(p.approvals or [])} of 2'}
                for p in Payment.objects.filter(status='draft', journal_id__in=list(mine)).exclude(kind='receipt')[:50]
                if BK.release_needed(p) and all(a.get('user') != request.user.pk for a in (p.approvals or [])) and p.created_by_id != request.user.pk]
        if rows:
            out.append({'title': 'Payments to release', 'kind': 'payment', 'rows': rows})
    if app.any(request, *MGR):
        t = PettyTopUp.objects.filter(status='draft').exclude(requested_by=request.user)
        if t.exists():
            out.append({'title': 'Petty cash top-ups to approve', 'kind': 'topup', 'rows': [{'id': x.pk, 'title': f'{x.journal}', 'badge': f'{x.amount:,.2f}'} for x in t[:20]]})
    return out


app.my_work = my_work2


def a_print_voucher(o, request, f):
    pdf = run(lambda: BK.voucher_pdf(o))
    r = HttpResponse(pdf, content_type='application/pdf')
    r['Content-Disposition'] = f'inline; filename="voucher-{o.number}.pdf"'
    return r


app.regs['payment'].actions.append(Act('voucher', 'Print the voucher (English / Arabic)', a_print_voucher, lambda o, r: o.status != 'draft' and app.any(r, *ALL)))


# ------------------------------------------------------------------ v1.83.2.2 treasury: loans with EMI, fixed deposits, facilities, LC / LG (ZeoLedger/treasury.py)
from . import treasury as TR   # noqa: E402
from .models import Facility, FixedDeposit, LcLg, Loan   # noqa: E402


def loan_defaults(o, request):
    for k, v in TR.default_accounts(o.direction or 'taken').items():
        if not getattr(o, k + '_id', None):
            setattr(o, k, v)


def loan_check(o, request, old):
    if old is not None and old.status != 'draft':
        raise AppError('A running loan is changed with its actions (prepayment, rate change, restructuring, settlement).')
    if o.rate_type == 'floating' and not o.benchmark:
        raise AppError('Choose the benchmark of a floating rate.', 'benchmark')
    if o.method == 'custom':
        o.months = len(o.custom or [])
    run(lambda: TR.build(o))


def loan_extra(o, request):
    try:
        rows = o.schedule if o.status != 'draft' else TR.build(o)
    except Exception:   # noqa: BLE001
        return {}
    t = [{'no': x['no'], 'date': d(__import__('datetime').date.fromisoformat(x['date'])), 'opening': money(x['opening']), 'principal': money(x['principal']),
          'interest': money(x['interest']), 'fee': money(x.get('fee') or 0), 'payment': money(x['payment']), 'closing': money(x['closing']), 'rate': float(x['rate']),
          'status': ('Prepayment ' if x.get('kind') == 'prepayment' else '') + ('Posted ' + x['entry'] if x.get('entry') else '')} for x in rows]
    out = {'tables': [tbl('Schedule', (('no', 'No.', 'number'), ('date', 'Due', 'text'), ('opening', 'Opening', 'number'), ('principal', 'Principal', 'number'),
                                        ('interest', 'Interest', 'number'), ('fee', 'Fee spread', 'number'), ('payment', 'Instalment', 'number'),
                                        ('closing', 'Closing', 'number'), ('rate', 'Rate %', 'number'), ('status', 'Status', 'text')), t)]}
    tot = {'total_interest': money(sum((Decimal(x['interest']) for x in rows), Decimal(0))), 'instalments': len(rows)}
    if o.status != 'draft':
        sp = TR.split(o, today())
        tot.update({'outstanding_today': money(sp['outstanding']), 'current': money(sp['current']), 'non_current': money(sp['non_current'])})
        if o.eir:
            tot['effective_rate'] = float(o.eir)
    out['totals'] = tot
    return out


def a_loan_start(o, request, f):
    e = run(lambda: TR.start_loan(o, request.user, manager=app.any(request, *MGR)))
    app.event('loan', o.pk, f'Drawdown posted ({e.number})', request.user)
    return {'message': f'Drawdown posted ({e.number}); {len(o.schedule)} instalments.'}


def a_loan_post(o, request, f):
    made = run(lambda: TR.post_due(o, f.dt('date') or today(), request.user, manager=app.any(request, *MGR)))
    return {'message': f'{len(made)} instalment(s) posted.' if made else 'Nothing due up to that date.'}


def a_loan_accrue(o, request, f):
    e, amt = run(lambda: TR.accrue(o, f.dt('date', True), request.user, manager=app.any(request, *MGR)))
    return {'message': f'Interest {amt:,.2f} accrued ({e.number}), reversed the next day.'}


def a_loan_prepay(o, request, f):
    e = run(lambda: TR.prepay(o, f.dt('date', True), f.n('amount') or 0, f.s('mode') or 'tenor', f.n('penalty') or 0, request.user, manager=app.any(request, *MGR)))
    return {'message': f'Prepayment posted ({e.number}); the schedule is worked out again.'}


def a_loan_rate(o, request, f):
    r = run(lambda: TR.change_rate(o, f.dt('date', True), f.n('rate'), request.user))
    return {'message': f'Rate {r:g} % from {f.dt("date"):%d/%m/%Y}; the instalments after it are worked out again.'}


def a_loan_restructure(o, request, f):
    run(lambda: TR.restructure(o, f.dt('date', True), int(f.n('months') or 0), f.n('rate'), request.user))
    return {'message': 'Restructured – the rest of the loan is spread over the new instalments.'}


def a_loan_settle(o, request, f):
    e = run(lambda: TR.settle(o, f.dt('date', True), f.n('penalty') or 0, request.user, manager=app.any(request, *MGR)))
    return {'message': f'Loan settled ({e.number}).'}


R(Reg('loan', Loan, 'Loan', 'Loans', 'Treasury', cols=('number', 'name', 'direction', 'partner', 'principal', 'start', 'months', 'method', 'status'),
      form=('name', 'direction', 'partner', 'facility', 'principal', 'start', 'first_due', 'months', 'grace_months', 'method', 'rate_type', 'rate', 'benchmark', 'margin',
            'day_count', 'step_pct', 'custom', 'fee', 'fee_method', 'journal', 'loan_account', 'interest_account', 'accrued_account', 'fee_account', 'branch', 'notes'),
      manage=ACC, view=ALL, search=('number', 'name'), filters=('direction', 'status', 'method'), title='number', subtitle='name', defaults=loan_defaults, check=loan_check,
      extra=loan_extra, edit_when=lambda o: o.status == 'draft', info=('eir', 'rates', 'events', 'status'),
      tables={'custom': [('date', 'Due date', 'date'), ('principal', 'Principal', 'decimal')]},
      actions=[Act('start', 'Drawdown', a_loan_start, when(('draft',), *ACC), style='primary', confirm='The loan is posted and its schedule fixed.'),
               Act('post', 'Post the instalments due', a_loan_post, when(('active',), *ACC), fields=(('date', 'Up to (empty: today)', 'date', False),)),
               Act('accrue', 'Accrue the interest', a_loan_accrue, when(('active',), *ACC), fields=(('date', 'Month end', 'date', True),)),
               Act('prepay', 'Prepayment', a_loan_prepay, when(('active',), *ACC),
                   fields=(('date', 'Date', 'date', True), ('amount', 'Principal repaid', 'money', True),
                           ('mode', 'Then', 'choice:tenor=Same instalment, fewer months|emi=Lower instalment, same months', True), ('penalty', 'Prepayment fee', 'money', False))),
               Act('rate', 'Rate change', a_loan_rate, when(('active',), *ACC), fields=(('date', 'From', 'date', True), ('rate', 'New rate % (the benchmark for a floating loan)', 'number', True))),
               Act('restructure', 'Restructure', a_loan_restructure, when(('active',), *MGR),
                   fields=(('date', 'From', 'date', True), ('months', 'Instalments left', 'number', True), ('rate', 'New rate % (empty: unchanged)', 'number', False))),
               Act('settle', 'Settle the loan', a_loan_settle, when(('active',), *ACC), style='danger', fields=(('date', 'Date', 'date', True), ('penalty', 'Settlement fee', 'money', False)))],
      help='Loans taken from banks (or given): the EMI schedule – equal instalments, equal principal, flat rate, interest only, step-up / down or the bank\'s own '
           'schedule – with fixed or floating rates, day counts and grace months. The arrangement fee is spread by the effective interest method. Prepayments, rate '
           'changes and restructuring work the schedule out again; employee loans stay in Payroll.'))


def fd_defaults(o, request):
    if not o.deposit_account_id:
        o.deposit_account = TR._role('fixed_deposits', '1120', 'Fixed deposits', 'current_asset', 'ودائع ثابتة')
    if not o.accrued_account_id:
        o.accrued_account = TR._role('interest_receivable', '1360', 'Interest receivable', 'current_asset', 'فوائد مستحقة القبض')
    if not o.income_account_id:
        o.income_account = TR._role('interest_income', '4940', 'Interest income', 'other_income', 'إيرادات الفوائد')


def fd_extra(o, request):
    if not (o.start and o.maturity and o.principal and o.rate):
        return {}
    return {'totals': {'interest_at_maturity': money(TR.fd_interest(o, o.start, o.maturity)), 'accrued_so_far': money(o.accrued),
                       'days': (o.maturity - o.start).days}}


def a_fd_place(o, request, f):
    e = run(lambda: TR.place_deposit(o, request.user, manager=app.any(request, *MGR)))
    return {'message': f'Placed ({e.number}).'}


def a_fd_accrue(o, request, f):
    amt = run(lambda: TR.accrue_deposit(o, f.dt('date', True), request.user, manager=app.any(request, *MGR)))
    return {'message': f'Interest {amt:,.2f} accrued.'}


def a_fd_mature(o, request, f):
    tot = run(lambda: TR.mature_deposit(o, request.user, manager=app.any(request, *MGR)))
    return {'message': f'Matured – principal and interest {tot:,.2f} back in {o.journal}.'}


def fd_check(o, request, old):
    """v1.106.13 (QA 13) the interest of a fixed deposit was accrued into Computers and IT equipment (any account was kept): the deposit and
    the interest receivable are current or non-current assets (not fixed assets, stock, cash or a control account), the income an income
    account, the money placed from a bank or cash journal."""
    if o.journal_id and o.journal.kind not in ('bank', 'cash'):
        raise AppError('Placed from: choose a bank or cash journal.', 'journal')
    for f_, lab in (('deposit_account', 'Deposit account'), ('accrued_account', 'Interest receivable')):
        a = getattr(o, f_, None) if getattr(o, f_ + '_id', None) else None
        if a is not None and (a.type != 'asset' or a.group in ('fixed_asset', 'accum_depr', 'inventory', 'cash') or (a.control or '').strip()):
            raise AppError(f'{lab}: {a} is not an account for a deposit – choose a current or non-current asset (e.g. "Fixed deposits", '
                           f'"Interest receivable").', f_)
    if o.income_account_id and o.income_account.type != 'income':
        raise AppError(f'Interest income: {o.income_account} is not an income account.', 'income_account')


R(Reg('deposit_fd', FixedDeposit, 'Fixed deposit', 'Fixed deposits', 'Treasury', cols=('number', 'journal', 'reference', 'principal', 'rate', 'start', 'maturity', 'status'),
      form=('journal', 'reference', 'principal', 'rate', 'start', 'maturity', 'day_count', 'deposit_account', 'accrued_account', 'income_account'), manage=ACC, view=ALL,
      search=('number', 'reference'), filters=('status', 'journal'), title='number', defaults=fd_defaults, extra=fd_extra, edit_when=lambda o: o.status == 'draft', check=fd_check,
      info=('accrued', 'accrued_to', 'entries'),
      actions=[Act('place', 'Place', a_fd_place, when(('draft',), *ACC), style='primary'),
               Act('accrue', 'Accrue the interest', a_fd_accrue, when(('placed',), *ACC), fields=(('date', 'To (month end)', 'date', True),)),
               Act('mature', 'Matured', a_fd_mature, when(('placed',), *ACC), style='primary')],
      help='Money placed with a bank for a term: the interest is accrued each month end and the principal with the interest comes back at maturity.'))


def fac_extra(o, request):
    u = TR.facility_use(o, today())
    return {'totals': {'limit': money(o.limit), 'loans': money(u['loans']), 'lc_and_lg': money(u['lclg']), 'overdraft_used': money(u['overdraft']),
                       'used': money(u['used']), 'available': money(u['available'])}}


R(Reg('facility', Facility, 'Bank facility', 'Bank facilities', 'Treasury', cols=('code', 'name', 'bank', 'kind', 'limit', 'expiry', 'is_active'),
      form=('code', 'name', 'bank', 'kind', 'limit', 'rate', 'expiry', 'journal', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('bank', 'kind', 'is_active'),
      title='code', subtitle='name', extra=fac_extra, children=(('Loans', 'loan', 'facility'), ('LC and LG', 'lclg', 'facility')),
      help='The limits the banks have given: overdraft, term loans, trust receipts, letters of credit and guarantee – with what is used and available.'))


def a_lc_issue(o, request, f):
    run(lambda: TR.issue_lclg(o, request.user, manager=app.any(request, *MGR)))
    return {'message': 'Issued' + (f' – margin and commission posted ({o.entries[0]}).' if o.entries else '.')}


def a_lc_close(o, request, f):
    run(lambda: TR.release_lclg(o, f.dt('date', True), f.s('how') or 'released', request.user, manager=app.any(request, *MGR)))
    return {'message': f'{o.get_status_display()} – the margin is back in {o.journal}.'}


def lclg_check(o, request, old):
    """v1.106.13 (QA 13) the margin was blocked from a cash or sales journal into an expense account (the demo's LC took 3.7 million
    out of Cash in hand into Other operating expenses): the bank account is a bank journal, the margin account a current asset, the
    margin 0 – 100 %."""
    if o.journal_id and o.journal.kind != 'bank':
        raise AppError('Bank account: choose a bank journal – the margin and the commission are taken from the bank.', 'journal')
    if o.margin_account_id and (o.margin_account.type != 'asset' or o.margin_account.group in ('fixed_asset', 'accum_depr', 'inventory', 'cash', 'bank')):
        raise AppError('Margin deposit account: choose a current asset that holds the blocked margin (e.g. "Margin deposits (LC / LG)"), or leave it '
                       'empty for the standard one.', 'margin_account')
    if o.margin_pct is not None and not (0 <= o.margin_pct <= 100):
        raise AppError('Cash margin % is 0 to 100.', 'margin_pct')


R(Reg('lclg', LcLg, 'LC / LG', 'Letters of credit and guarantee', 'Treasury', cols=('number', 'kind', 'purpose', 'partner', 'amount', 'currency', 'issued', 'expiry', 'status'),
      form=('number', 'kind', 'purpose', 'facility', 'partner', 'journal', 'amount', 'currency', 'issued', 'expiry', 'margin_pct', 'margin_account', 'commission', 'notes'),
      manage=ACC, view=ALL, search=('number', 'partner__name'), filters=('kind', 'status', 'facility'), title='number', edit_when=lambda o: o.status == 'draft', info=('entries',),
      check=lclg_check,
      actions=[Act('issue', 'Issued by the bank', a_lc_issue, when(('draft',), *ACC), style='primary'),
               Act('close', 'Close', a_lc_close, when(('open',), *ACC),
                   fields=(('date', 'Date', 'date', True), ('how', 'How', 'choice:used=Used / paid|released=Released|expired=Expired', True)))],
      help='Letters of credit for imports and guarantees (performance, bid, advance payment, retention): the cash margin blocked and the commission charged on issue, '
           'the margin back when it is used, released or expires; the facility\'s use.'))

app.features += [
    _F('loans', 'Loans with EMI', 'Treasury', 'Bank loans taken (and loans given) with their instalment schedule, interest, fees, prepayments, rate changes and '
       'restructuring; current and non-current parts; Reports › Loan maturity and Loans against the ledger.', regs=('loan',), in_use=_n(Loan)),
    _F('fixed_deposits', 'Fixed deposits', 'Treasury', 'Deposits placed for a term with the interest accrued each month end.', regs=('deposit_fd',), in_use=_n(FixedDeposit)),
    _F('facilities', 'Bank facilities, LC and LG', 'Treasury', 'Bank limits with their use; letters of credit and guarantee with cash margin and commission.',
       regs=('facility', 'lclg'), in_use=_n(Facility)),
]
app.presets['group'] = (app.presets['group'][0], tuple(app.presets['group'][1]) + ('loans', 'fixed_deposits', 'facilities'))
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))



# ------------------------------------------------------------------ v1.83.2.3 cash position and forecast (ZeoLedger/forecast.py)
from . import forecast as FC   # noqa: E402
from .models import CashForecast, ForecastEntry   # noqa: E402

R(Reg('fcentry', ForecastEntry, 'Forecast entry', 'Forecast entries', 'Treasury', cols=('name', 'direction', 'category', 'amount', 'first_date', 'repeat', 'certainty', 'is_active'),
      form=('name', 'direction', 'category', 'amount', 'first_date', 'repeat', 'until', 'growth_pct', 'certainty', 'journal', 'match_text', 'is_active', 'notes'),
      manage=ACC, view=ALL, search=('name',), filters=('direction', 'category', 'repeat', 'certainty', 'is_active'), title='name', files=False, deletable=True,
      help='What the books do not know yet: an owner\'s drawing, a capital purchase, rent that will rise, a dividend from a group company – once or repeating, '
           'growing by a % a year, firm / likely / possible. An occurrence is done when a bank line with the text is posted.'))


def fc_extra(o, request):
    res = FC.run_for(o)
    rows = [{'period': f'{t["start"]:%d/%m}–{t["end"]:%d/%m/%Y}', 'opening': money(t['opening']), 'receipts': money(t['receipts']), 'payments': money(t['payments']),
             'closing': money(t['closing']), 'alert': 'Below the minimum' if o.buffer and t['closing'] < o.buffer else ''} for t in res['periods']]
    t = [tbl('Forecast', (('period', 'Period', 'text'), ('opening', 'Opening', 'number'), ('receipts', 'Receipts', 'number'), ('payments', 'Payments', 'number'),
                          ('closing', 'Closing', 'number'), ('alert', 'Alert', 'text')), rows)]
    if res['alerts']:
        t.append(tbl('Funding', (('period', 'Period', 'text'), ('short', 'Short by', 'number'), ('suggestion', 'Suggestion', 'text')),
                     [{'period': f'{a["start"]:%d/%m}–{a["end"]:%d/%m/%Y}', 'short': money(a['short']), 'suggestion': a['suggestion']} for a in res['alerts']]))
    snap = o.snapshots.first()
    if snap:
        acc = FC.accuracy(snap, today())
        if acc:
            t.append(tbl('Accuracy of the forecast made ' + d(snap.made_on), (('period', 'Period', 'text'), ('fin', 'Forecast in', 'number'), ('ain', 'Actual in', 'number'),
                                                                               ('fout', 'Forecast out', 'number'), ('aout', 'Actual out', 'number'), ('acc', 'Accuracy %', 'number')),
                         [{'period': f'{a["start"]:%d/%m}–{a["end"]:%d/%m/%Y}', 'fin': money(a['forecast_in']), 'ain': money(a['actual_in']), 'fout': money(a['forecast_out']),
                           'aout': money(a['actual_out']), 'acc': money(a['accuracy'])} for a in acc]))
    return {'tables': t}


def a_fc_excel(o, request, f):
    data = FC.excel(FC.run_for(o), o.name)
    r = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    r['Content-Disposition'] = f'attachment; filename="cash-forecast-{today():%Y%m%d}.xlsx"'
    return r


def a_fc_keep(o, request, f):
    sn = FC.snapshot(o)
    return {'message': f'The forecast of {d(sn.made_on)} is kept; its accuracy shows as its periods end.'}


def a_fc_send(o, request, f):
    n = run(lambda: FC.send(o))
    return {'message': f'Sent to {n} recipient(s).'}


def fc_check(o, request, old):
    # v1.106.16 (QA 2/16) 0 periods stopped the screen with a server error; 1 to 120 (120 weeks, months or days)
    if not o.periods or o.periods < 1 or o.periods > 120:
        raise AppError('Number of periods: from 1 to 120.', 'periods')


R(Reg('cashforecast', CashForecast, 'Cash forecast', 'Cash forecasts', 'Treasury', cols=('name', 'granularity', 'periods', 'scenario', 'buffer', 'email_every', 'is_active'),
      form=('name', 'granularity', 'periods', 'scenario', 'buffer', 'learn_delays', 'shift_holidays', 'email_to', 'email_every', 'is_active'), manage=ACC, view=ALL,
      search=('name',), filters=('is_active',), title='name', extra=fc_extra, info=('last_sent',), files=False, check=fc_check,
      actions=[Act('excel', 'Download Excel', a_fc_excel, lambda o, r: app.any(r, *ALL)),
               Act('keep', 'Keep for accuracy', a_fc_keep, lambda o, r: app.any(r, *ACC)),
               Act('send', 'E-mail now', a_fc_send, lambda o, r: bool(o.email_to) and app.any(r, *ACC))],
      help='The cash of every bank and cash account, period by period: today\'s balance plus post-dated cheques, loan instalments, deposits, customers and '
           'suppliers (as late as they usually pay), VAT, corporate tax, payroll, recurring and forecast entries. Below the minimum cash, the funding from the bank '
           'facilities is suggested. Kept each Monday to measure its accuracy; e-mailed with the Excel file.'))

_old_daily = app.daily


def daily2(*a, **kw):
    out = _old_daily(*a, **kw) if _old_daily else None
    try:
        FC.daily()
    except Exception:   # noqa: BLE001
        pass
    return out


app.daily = daily2
app.features += [
    _F('cash_forecast', 'Cash position and forecast', 'Treasury', 'Bank and cash by day, week or month from what the books and the other apps know, '
       'forecast entries, scenarios, minimum cash alerts with funding, accuracy, Excel and a scheduled e-mail.', regs=('fcentry', 'cashforecast'),
       in_use=_n(CashForecast)),
]
app.presets['group'] = (app.presets['group'][0], tuple(app.presets['group'][1]) + ('cash_forecast',))
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# ------------------------------------------------------------------ v1.83.2.4 multi-currency (ZeoLedger/currency.py)
from . import currency as CU   # noqa: E402
from .models import Currency, PartnerCurrency   # noqa: E402

app.settings_fields = tuple(app.settings_fields) + ('reporting_currency', 'rate_rights', 'reval_rate_type')
app.option('currencies', lambda: Currency.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Currency)

R(Reg('currency', Currency, 'Currency', 'Currencies', 'Setup', cols=('code', 'name', 'symbol', 'decimals', 'is_active'), form=('code', 'name', 'name_ar', 'symbol', 'decimals', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('is_active',), title='code', subtitle='name', files=False,
      help='The currencies the company deals in, with their Arabic names and decimals (the dinars of Oman, Bahrain, Kuwait and Jordan have 3).'))
app.regs['currency'].local_cols = {'name': 'name_ar'}
_fx = app.regs['fxrate']
_fx.cols, _fx.form, _fx.filters = ('currency', 'date', 'rate_type', 'rate'), ('currency', 'date', 'rate_type', 'rate'), ('currency', 'rate_type')
_fx.help = ('1 unit of the currency in the company currency, from a date. Daily rates are the UAE Central Bank\'s (VAT uses them, all decimals); month '
            'average, month end (the revaluation uses it), budget and customs rates are kept apart.')


def fx_check(o, request, old):
    """v1.106.13 (QA 4/16) a rate of 0 (every amount in that currency became 0 in the company currency) and a currency code that does not
    exist ("XYZ") were saved"""
    o.currency = (o.currency or '').strip().upper()
    if not Currency.objects.filter(code=o.currency).exists():
        raise AppError(f'{o.currency or "The currency"} is not in Accounting › Currencies – add it there first.', 'currency')
    if o.rate is None or o.rate <= 0:
        raise AppError('The rate must be more than 0.', 'rate')


_fx.check = fx_check


def pc_check(o, request, old):
    o.currency = (o.currency or '').upper()
    o.allowed = ', '.join(x.strip().upper() for x in (o.allowed or '').replace(';', ',').split(',') if x.strip())
    if not Currency.objects.filter(code=o.currency).exists():
        raise AppError(f'{o.currency} is not in Currencies.', 'currency')


R(Reg('partnercur', PartnerCurrency, 'Partner currency', 'Customers\' and suppliers\' currencies', 'Setup', cols=('partner', 'currency', 'allowed', 'fixed'),
      form=('partner', 'currency', 'allowed', 'fixed'), manage=ACC, view=ALL, search=('partner__name',), filters=('currency', 'fixed'), title='partner', check=pc_check,
      files=False, deletable=True,
      help='A customer\'s or supplier\'s default currency (Sales, Purchase and Accounting start their documents in it), the other currencies allowed, and '
           '"currency fixed" when no other currency may be used.'))


def _is_mgr(request):
    return app.any(request, *MGR)


_d_old_defaults, _d_old_check, _d_old_extra = app.regs['doc'].defaults, app.regs['doc'].check, app.regs['doc'].extra


def doc_defaults2(o, request):
    _d_old_defaults(o, request)
    if o.partner_id and not o.currency:
        rule = CU.partner_rule(o.partner_id)
        if rule and rule['currency'] != S.base_currency():
            o.currency = rule['currency']
        elif rule is None and o.pk is None:
            # v1.107.10 no currency rule: a new document takes the currency on the partner's own record (Partner › Currency) –
            # an invoice to a customer kept in USD came out in AED. Only on creation: AED chosen later on purpose is kept.
            # v1.107.14 only while Foreign currencies is on (Accounting › Setup › Features): with it off there is no exchange-rate
            # screen, and the invoice to a USD partner stopped at "Enter the exchange rate of USD" with no way to enter one
            pc = (getattr(o.partner, 'currency', '') or '').strip().upper()
            if pc and pc != S.base_currency() and FT.on(app, 'multi_currency'):
                o.currency = pc


FX_OFF = 'Foreign currencies is switched off – switch it on in Accounting › Setup › Features to keep exchange rates, then choose {0}.'


def doc_check2(o, request, old):
    # v1.107.15 (manual test) with Foreign currencies off a document could still be put in USD (its Currency field or "Change the
    # Currency"), and posting then asked for an exchange rate on a screen that is hidden while the feature is off
    cur = (o.currency or '').strip().upper()
    if cur and cur != S.base_currency() and (old is None or (old.currency or '').strip().upper() != cur) and not FT.on(app, 'multi_currency'):
        raise AppError(tr(FX_OFF, cur), 'currency')
    if o.partner_id:   # the partner's currencies first (before the rate of a currency it may not use is asked for)
        pb = CU.currency_problem(o.partner_id, o.currency if (o.currency or '').upper() != S.base_currency() else '')
        if pb:
            raise AppError(pb, 'currency')
    _d_old_check(o, request, old)
    if o.currency and o.rate:
        try:
            pb = CU.rate_problem(o.rate, o.currency, o.date, _is_mgr(request))
        except S.LedgerError as e:
            pb = e.message
        if pb:
            raise AppError(pb, 'rate')


def doc_extra2(o, request):
    out = _d_old_extra(o, request)
    if o.currency and o.currency.upper() != S.base_currency():   # the VAT of a foreign-currency document in AED with the rate (Executive Regulation Art. 59(1)(k))
        try:
            rate = Decimal(o.rate) if o.rate else S.fx(o.currency, o.date)
            out.setdefault('totals', {}).update({'exchange_rate': f'1 {o.currency.upper()} = {rate} {S.base_currency()}',
                                                 'vat_in_aed': money(S.r2(o.vat * rate)), 'total_in_aed': money(S.r2(o.total * rate))})
        except S.LedgerError:
            pass
    return out


app.regs['doc'].defaults, app.regs['doc'].check, app.regs['doc'].extra = doc_defaults2, doc_check2, doc_extra2
_p2_old_check = app.regs['payment'].check


def pay_check3(o, request, old):
    _p2_old_check(o, request, old)
    if o.partner_id and o.kind != 'transfer':
        pc = (o.currency or o.journal.currency or '').upper()
        # v1.105.4 a payment in the company currency is always allowed – the partner's currencies rule its invoices and bills (before: a
        # customer fixed to EUR could not pay an EUR invoice in AED, nor a GBP supplier be paid from the AED bank)
        pb = CU.currency_problem(o.partner_id, pc) if pc and pc != S.base_currency() else ''
        if pb:
            raise AppError(pb, 'currency')
    cur = o.currency or (o.journal.currency if o.journal_id else '')
    if cur and o.rate:
        try:
            pb = CU.rate_problem(o.rate, cur, o.date, _is_mgr(request))
        except S.LedgerError as e:
            pb = e.message
        if pb:
            raise AppError(pb, 'rate')


app.regs['payment'].check = pay_check3


def a_doc_currency(o, request, f):
    nc = (f.s('currency') or '').strip().upper()
    if nc and nc != S.base_currency() and not FT.on(app, 'multi_currency'):
        raise AppError(tr(FX_OFF, nc), 'currency')   # v1.107.15 see doc_check2
    run(lambda: CU.change_currency(o, f.s('currency'), f.s('how') or 'convert'))
    return {'message': f'Now in {o.currency or S.base_currency()} – total {o.total:,.2f}.'}


app.regs['doc'].actions.append(Act('currency', 'Change the currency', a_doc_currency, lambda o, r: o.status == 'draft' and app.any(r, *ALL[:4]),
                                   fields=(('currency', 'New currency', 'text', True),
                                           ('how', 'Prices', 'choice:convert=Convert at the rates of the date|keep=Keep the numbers (re-price)', True))))


def a_fill_reporting(o, request, f):
    n = run(lambda: CU.fill_reporting())
    return {'message': f'{n} entries now carry the reporting-currency amounts.'}


def h_partner_currency(*, partner_id):
    """Sales and Purchase: the partner's default and allowed currencies (None when no rule)"""
    return CU.partner_rule(partner_id)


def h_currency_check(*, partner_id, currency=''):
    """Sales and Purchase: '' when the partner may deal in the currency, else the reason"""
    return CU.currency_problem(partner_id, currency)


app.hooks.update({'partner_currency': h_partner_currency, 'currency_check': h_currency_check})
app.regs['year'].actions.append(Act('reporting', 'Fill the reporting currency', a_fill_reporting, lambda o, r: bool(S.settings().reporting_currency) and app.any(r, *MGR)))
app.features += [
    _F('currencies', 'Currencies, rate types and the reporting currency', 'Currencies', 'Currency list with Arabic names; daily, month-average, month-end, '
       'budget and customs rates; a reporting currency on every ledger line; the revaluation at the month-end rate; customers\' and suppliers\' currencies; '
       'documents settled in another currency; Reports › Ageing in both currencies, Exchange revaluation, Trial balance in the reporting currency.',
       regs=('currency', 'partnercur'), needs=('multi_currency',), settings=('reporting_currency', 'rate_rights', 'reval_rate_type'), in_use=_n(PartnerCurrency)),
]
# ------------------------------------------------------------------ v1.105.5 exchange rate imports: the UAE Central Bank's daily rates, Excel / CSV
from . import fximport as FI   # noqa: E402
from .models import FxImport   # noqa: E402


def fxi_defaults(o, request):
    o.date = o.date or today()


def fxi_check(o, request, old):
    if o.date and o.date > today() and o.source == 'cbuae':
        raise AppError('The Central Bank publishes a day\'s rates on that day at 18:00 – choose today or an earlier day.', 'date')


def a_fxi_fetch(o, request, f):
    run(lambda: FI.fill_cbuae(o))
    app.event('fximport', o.pk, f'Central Bank rates of {o.date:%d/%m/%Y} read: {len(o.rows)}', request.user)
    return {'message': f'{len(o.rows)} rate(s) read from the Central Bank – check them and Import the rates.' + (f' {o.message}' if o.message else '')}


def a_fxi_read(o, request, f):
    up = f.files.get('file') if f.files else None
    if not up:
        raise AppError('Choose the Excel or CSV file of rates.', 'file')
    rows = run(lambda: FI.file_rows(up.name, up.read(), o.date, o.rate_type))
    o.rows, o.source, o.message = rows, 'file', ''
    o.save()
    app.event('fximport', o.pk, f'File {up.name} read: {len(rows)} rate(s)', request.user)
    return {'message': f'{len(rows)} rate(s) read from {up.name} – check them and Import the rates.'}


def a_fxi_import(o, request, f):
    run(lambda: FI.apply(o, request.user))
    app.event('fximport', o.pk, f'Imported: {o.message}', request.user)
    return {'message': o.message}


R(Reg('fximport', FxImport, 'Exchange rate import', 'Exchange rate imports', 'Setup', cols=('date', 'source', 'rate_type', 'status', 'imported', 'auto'),
      form=('source', 'date', 'rate_type', 'replace', 'rows'), manage=ACC, view=ALL, search=('message',), filters=('source', 'status', 'auto'), title='date',
      subtitle='source', defaults=fxi_defaults, check=fxi_check, edit_when=lambda o: o.status != 'done', info=('message', 'imported'), files=False,
      tables={'rows': [('currency', 'Currency', 'text'), ('date', 'Date', 'date'), ('rate_type', 'Rate type (spot, average, closing, budget, customs)', 'text'),
                       ('rate', '1 unit = … company currency', 'decimal'), ('result', 'Result', 'text')]},
      actions=[Act('fetch', 'Fetch the Central Bank rates', a_fxi_fetch, lambda o, r: o.status != 'done' and app.any(r, *ACC), style='primary'),
               Act('read', 'Read an Excel / CSV file', a_fxi_read, lambda o, r: o.status != 'done' and app.any(r, *ACC),
                   fields=(('file', 'File (columns Currency, Date, Rate type, Rate)', 'file', True),)),
               Act('import', 'Import the rates', a_fxi_import, lambda o, r: o.status != 'done' and bool(o.rows) and app.any(r, *ACC), style='primary',
                   confirm='The rates are saved on Accounting › Exchange rates; posted documents keep their own rate.')],
      help='The UAE Central Bank\'s daily rates (mid rates of 18:00, Monday to Friday) read from its public page, or a file of month-end, month-average, '
           'budget, customs or daily rates. With "import the Central Bank rates every working day" in the set-up this runs by itself every evening.'))
app.settings_fields = tuple(app.settings_fields) + ('cbuae_auto', 'cbuae_currencies')
_cur_f = next(x for x in app.features if x.key == 'currencies')
_cur_f.regs = tuple(_cur_f.regs) + ('fximport',)
_cur_f.settings = tuple(_cur_f.settings) + ('cbuae_auto', 'cbuae_currencies')
_daily3_old = app.daily


def daily3(*a, **kw):
    out = _daily3_old(*a, **kw) if _daily3_old else None
    try:   # the Central Bank rates of the working days still missing (the evening job does today's)
        FI.run_daily()
    except Exception:   # noqa: BLE001
        pass
    return out


app.daily = daily3


def _cur_known(cur):
    """v1.105.5 a currency typed on a document is one of Currencies (when the list is kept)"""
    c = (cur or '').upper()
    if c and c != S.base_currency() and Currency.objects.exists() and not Currency.objects.filter(code=c).exists():
        raise AppError(f'{c} is not in Currencies (Accounting › Currencies) – add it there first.', 'currency')


_d3_old_check = app.regs['doc'].check


def doc_check3(o, request, old):
    _cur_known(o.currency)
    _d3_old_check(o, request, old)


app.regs['doc'].check = doc_check3
_p4_old_check = app.regs['payment'].check


def pay_check4(o, request, old):
    _cur_known(o.currency)
    # v1.107.10 (QA 12) a journal without a bank / cash account is refused when the voucher is saved, not only when it is posted
    if o.journal_id and not o.journal.account_id and not o.contra_account_id:
        raise AppError(f'{o.journal} is not a bank or cash account – choose the bank or cash the money goes through.', 'journal')
    if o.kind == 'transfer' and o.to_journal_id and not o.to_journal.account_id:
        raise AppError(f'{o.to_journal} is not a bank or cash account.', 'to_journal')
    _p4_old_check(o, request, old)


app.regs['payment'].check = pay_check4


def rec_check(o, request, old):
    o.currency = (o.currency or '').upper()
    if o.currency == S.base_currency():
        o.currency = ''
    _cur_known(o.currency)
    # v1.106.12 fix (QA 15): the lines were kept as typed – a line with a debit and a credit, unequal totals or a wrong account
    # were only found by the nightly job, which then failed every night
    p = S.recurring_lines_problem(o.lines)
    if p:
        raise AppError(p, 'lines')
    if o.end_date and o.next_date and o.end_date < o.next_date:
        raise AppError('The end date is before the next date.', 'end_date')


_rec_old_check = app.regs['recurring'].check


def rec_check2(o, request, old):
    if _rec_old_check:
        _rec_old_check(o, request, old)
    rec_check(o, request, old)


app.regs['recurring'].check = rec_check2
_j_old_extra3 = app.regs['journal'].extra


def journal_extra3(o, request):
    out = _j_old_extra3(o, request) if _j_old_extra3 else {}
    fc = BK._fcur(o) if o.kind in ('bank', 'cash') and o.account_id else ''
    if fc and isinstance(out, dict) and 'totals' in out:   # v1.105.5 a bank in a foreign currency: its balances in that currency
        t = today()
        out['totals']['book_balance'] = money(BK.book_balance(o, t))
        out['totals']['book_balance_currency'] = fc
        out['totals']['book_value_in_company_currency'] = money(S.balance(o.account, t))
    return out


app.regs['journal'].extra = journal_extra3
app.presets['group'] = (app.presets['group'][0], tuple(app.presets['group'][1]) + ('currencies',))
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))

# ------------------------------------------------------------------ v1.83.3.2 a receipt from another app (Sales counter sales)
def h_receive(*, partner_id, doc_id, journal_id, amount, date=None, method='cash', user=None):
    """a receipt into a cash or bank journal allocated to the invoice, posted → {id, number}"""
    doc = Document.objects.get(pk=doc_id)
    j = Journal.objects.get(pk=journal_id)
    if j.kind not in ('cash', 'bank'):
        raise AppError('Choose a cash or bank account.', 'journal')
    p = Payment.objects.create(kind='receipt', partner_id=partner_id, date=date or today(), journal=j, method=method if method in ('cash', 'card', 'transfer') else 'cash',
                               amount=Decimal(str(amount)), currency=doc.currency, branch_id=doc.branch_id, reference=doc.number, created_by=user)
    Allocation.objects.create(payment=p, doc=doc, amount=Decimal(str(amount)))
    run(lambda: S.post_payment(p, user))
    p.refresh_from_db()
    return {'id': p.pk, 'number': p.number}


app.hooks.update({'receive': h_receive})


def h_journal(*, date, lines, narration='', reference='', source_ref='', branch_id=None, user=None, bank_journal_id=None):
    """v1.83.3.4 another app posts a journal entry: lines [{account_code | bank: True, debit, credit, description}] → {id, number}"""
    j = Journal.objects.filter(kind='general', is_active=True).order_by('id').first()
    ls = []
    for x in lines:
        if x.get('bank'):
            bj = Journal.objects.get(pk=bank_journal_id)
            acc = bj.account
        else:
            acc = GLAccount.objects.filter(code=x['account_code']).first()
            if acc is None:
                raise AppError(f'Account {x["account_code"]} is not in the chart of accounts.')
        ls.append({'account': acc, 'debit': Decimal(str(x.get('debit') or 0)), 'credit': Decimal(str(x.get('credit') or 0)), 'description': (x.get('description') or '')[:255],
                   'dims': x.get('dims') or {}, 'partner': x.get('partner')})   # v1.105.2 the dimensions (a garage job) and the partner of the line
    from OrganisationManager.models import brnch_mstr
    br = brnch_mstr.objects.filter(pk=branch_id).first() if branch_id else None
    e = run(lambda: S.make_entry(j, date, ls, narration=narration, reference=reference, source='outbox', source_ref=source_ref, branch=br, user=user))
    return {'id': e.pk, 'number': e.number}


app.hooks.update({'journal': h_journal})


def h_pay(*, partner_id, docs, journal_id, date=None, method='transfer', reference='', user=None):
    """v1.83.3.6 a supplier payment from a bank or cash journal allocated to its bills (a payment run): docs [{doc_id, amount}] → {id, number}"""
    j = Journal.objects.get(pk=journal_id)
    if j.kind not in ('cash', 'bank'):
        raise AppError('Choose a cash or bank account.', 'journal')
    tot = sum((Decimal(str(x['amount'])) for x in docs), Decimal(0))
    first = Document.objects.get(pk=docs[0]['doc_id'])
    p = Payment.objects.create(kind='payment', partner_id=partner_id, date=date or today(), journal=j, method=method, amount=tot, currency=first.currency,
                               branch_id=first.branch_id, reference=reference[:80], created_by=user)
    for x in docs:
        Allocation.objects.create(payment=p, doc_id=x['doc_id'], amount=Decimal(str(x['amount'])))
    run(lambda: S.post_payment(p, user))
    p.refresh_from_db()
    return {'id': p.pk, 'number': p.number}


app.hooks.update({'pay': h_pay})


# ------------------------------------------------------------------ v1.94.0 accounting gaps: (#227) escrow, (#228) company cards, (#229) late fees, (#230) minority interest
from . import escrow as ES   # noqa: E402
from . import latefees as LF   # noqa: E402
from .models import EscrowRelease   # noqa: E402

_j = app.regs['journal']
_j.form = tuple(_j.form) + ('escrow_project', 'escrow_ref', 'release_to', 'card_holder')
_j.children = tuple(_j.children) + (('Escrow releases', 'escrowrel', 'journal'),)
_j.choices_fn = dict(getattr(_j, 'choices_fn', None) or {}, escrow_project=ES.projects)

_cg = app.regs['consgroup']
_cg.form = tuple(x for x in _cg.form if x != 'is_active') + ('nci_code', 'is_active')
_cg.tables = dict(_cg.tables, members=[('schema', 'Company (schema)', 'text'), ('name', 'Name', 'text'), ('share', 'Ownership % (empty: 100)', 'number')])
_cg.help += ' A company owned less than 100 % gives the outside shareholders\' part of its equity and profit to the non-controlling interest account.'


def er_defaults(o, request):
    o.created_by = o.created_by or request.user
    if not o.date:
        o.date = today()
    if o.journal_id and not o.to_journal_id:
        o.to_journal = o.journal.release_to


def er_check(o, request, old):
    run(lambda: ES.check(o))


def a_er_submit(o, request, f):
    run(lambda: ES.submit(o, request.user))
    return {'message': 'Sent for approval to another finance manager.'}


def a_er_ok(o, request, f):
    run(lambda: ES.decide(o, request.user, True))
    app.event('escrowrel', o.pk, f'Approved by {request.user}', request.user)
    return {'message': 'Approved – post it to move the money.'}


def a_er_no(o, request, f):
    run(lambda: ES.decide(o, request.user, False))
    app.event('escrowrel', o.pk, f'Rejected – {f.s("note")}' if f.s('note') else 'Rejected', request.user)
    return {'message': 'Rejected.'}


def a_er_post(o, request, f):
    run(lambda: ES.post(o, request.user))
    return {'message': f'Posted: {o.amount:,.2f} moved from {o.journal} to {o.to_journal}.'}


def er_extra(o, request):
    if not o.journal_id:
        return {}
    x = ES.statement(o.journal, o.date.replace(day=1) if o.date else today().replace(day=1), o.date or today())
    return {'totals': {'escrow_balance': money(x['closing']), 'released_before': money(ES.released(o.journal, None, o.date) - (o.amount if o.status == 'posted' else 0))}}


R(Reg('escrowrel', EscrowRelease, 'Escrow release', 'Escrow releases', 'Bank and cash',
      cols=('number', 'journal', 'date', 'amount', 'milestone_pct', 'certificate_ref', 'to_journal', 'status'),
      form=('journal', 'date', 'amount', 'milestone_pct', 'certificate_ref', 'to_journal', 'reason'), number=('ESR', 'ESR'), manage=ACC, view=VIEW, create=ACC,
      search=('number', 'certificate_ref'), filters=('journal', 'status'), title='number', subtitle='journal', defaults=er_defaults, check=er_check, extra=er_extra,
      edit_when=lambda o: o.status in ('draft', 'rejected'), info=('created_by', 'approved_by', 'approved_at', 'payment'), deletable=True,
      actions=[Act('submit', 'Send for approval', a_er_submit, when(('draft', 'rejected'), *ACC), style='primary'),
               Act('approve', 'Approve', a_er_ok, when(('waiting',), *MGR), style='primary'),
               Act('reject', 'Reject', a_er_no, when(('waiting',), *MGR), style='danger', fields=(('note', 'Why', 'text', False),)),
               Act('post', 'Post the transfer', a_er_post, when(('approved',), *ACC), style='primary',
                   confirm='The money is moved from the escrow account to the operating account.')],
      help='Money released from an escrow or trust account against a construction milestone and the engineer\'s or regulator\'s certificate. '
           'Another finance manager approves; posting moves it to the operating account. Reports › Escrow and trust accounts.'))


def a_late_fees(objs, request, f):
    on = f.dt('date') or today()
    made = run(lambda: LF.charge([o for o in objs if o.kind == 'invoice'], on, request.user))
    if not made:
        return {'message': 'No late fee is due on the selected invoices on that date.'}
    return {'message': f'{len(made)} late-fee invoice(s) made: ' + ', '.join(m['number'] or str(m['id']) for m in made) + '.'}


app.regs['doc'].actions.append(Act('late_fee', 'Charge late fees', a_late_fees, lambda o, r: o.kind == 'invoice' and app.any(r, *AR), many=True,
                                   shown=lambda r: bool(S.settings().late_fee_rate), fields=(('date', 'Charge up to (empty: today)', 'date', False),),
                                   confirm='A late-fee invoice is made and posted for each selected overdue invoice.'))
app.settings_fields = tuple(app.settings_fields) + ('late_fee_rate', 'late_fee_grace', 'late_fee_min', 'late_fee_tax')

app.features += [
    _F('escrow', 'Escrow and trust accounts', 'Bank', 'Escrow / trust accounts linked to a ZEO Property project; money released only against a milestone '
       'certificate approved by a second finance manager; the escrow statement against what buyers paid.', regs=('escrowrel',),
       fields={'journal': ('escrow_project', 'escrow_ref', 'release_to')}, needs=('bank_accounts',), in_use=_n(EscrowRelease)),
    _F('company_cards', 'Company card holders', 'Bank', 'A holder for each company credit card; card spending by month, account and person '
       '(Reports › Company card spending).', fields={'journal': ('card_holder',)}, needs=('bank_accounts',),
       in_use=lambda: Journal.objects.filter(card_holder__isnull=False).count()),
    _F('late_fees', 'Late fees on overdue invoices', 'Customers and suppliers', 'Interest or a late fee per month on what customers owe after the due date and a grace '
       'period; charged on a late-fee invoice, never twice for the same days (Reports › Late fees due).', settings=('late_fee_rate', 'late_fee_grace', 'late_fee_min',
                                                                                                              'late_fee_tax'),
       in_use=lambda: Document.objects.filter(source='late_fee').count()),
]
app.presets['group'] = (app.presets['group'][0], tuple(app.presets['group'][1]) + ('escrow', 'company_cards', 'late_fees'))
app.presets['all'] = ('Everything', tuple(f.key for f in app.features))


# ------------------------------------------------------------------ v1.83.2.1 figures of a record (keep this block last)
# The record page shows only subtotal, discount, tax and total of "totals"; the other figures an Accounting record works out (the lease liability
# today, the expected loss, the reconciliation difference, the amount in words …) are shown as a "Figures" table in the reader's language.
_TOTALS_SHOWN = {'subtotal', 'discount', 'tax', 'total', 'currency'}
_FIG_LABELS = {'amount_in_words_arabic': 'Amount in words (Arabic)', 'lc_and_lg': 'LC and LG', 'effective_rate': 'Effective rate %', 'vat': 'VAT',
               'vat_in_aed': 'VAT in AED', 'total_in_aed': 'Total in AED'}


def _figures(fn):
    def wrapped(o, request):
        out = fn(o, request) or {}
        if any(t.get('name') == '_figures' for t in out.get('tables') or []):   # v1.107.10 an extra wrapped twice (doc_extra2): one "Figures" table
            return out
        extra = [(k, v) for k, v in (out.get('totals') or {}).items() if k not in _TOTALS_SHOWN]
        if extra:
            try:
                from LanguagePack.services import t as _tr
            except Exception:   # noqa: BLE001
                def _tr(x):
                    return x
            rows = [{'item': _tr(_FIG_LABELS.get(k) or k.replace('_', ' ').capitalize()), 'value': f'{v:,.2f}' if isinstance(v, float) else str(v)} for k, v in extra]
            out['tables'] = [tbl('Figures', (('item', 'Item', 'text'), ('value', 'Value', 'text')), rows)] + list(out.get('tables') or [])
        return out
    wrapped._figures = True
    return wrapped


def apply_figures():
    for r in app.regs.values():
        if r.extra and not getattr(r.extra, '_figures', False):
            r.extra = _figures(r.extra)


apply_figures()


# ------------------------------------------------------------------ v1.97.0 GCC and India tax package (#232 – #235)
from . import gcc as GCC, india as IND, zatca as ZT   # noqa: E402

app.settings_fields = tuple(app.settings_fields) + ('tax_country', 'zatca_env', 'zatca_unit', 'zakat_accounts', 'gst_state', 'irp_user', 'tds_accounts')
_rt = app.regs['tax']
_rt.form = tuple(_rt.form) + ('export', 'gst', 'sgst_account', 'igst_account', 'hsn')
_rt.filters = tuple(_rt.filters) + ('gst',)
_rd = app.regs['doc']
_rd.form = tuple(_rd.form) + ('place_of_supply', 'tds_section', 'tcs_rate')
_rd.info = tuple(_rd.info) + ('tds_amount', 'tcs_amount', 'zatca_icv', 'zatca_hash', 'irn', 'einv_message')
_rv = app.regs['vat']
_rv.form = ('form',) + tuple(_rv.form)
_rv.cols = tuple(_rv.cols) + ('form',)
_rv.help = ('VAT returns from the posted invoices, bills and journals: UAE VAT 201, Saudi Arabia (ZATCA), Bahrain (NBR), Oman (Tax Authority) and India GSTR-3B. '
            'Filing clears the VAT accounts into the tax payable account.')
_vd0 = _rv.defaults


def vat_defaults2(o, request):
    _vd0(o, request)
    if not o.pk and (not o.form or o.form == 'AE'):
        c = S.settings().tax_country
        o.form = c if c in ('SA', 'BH', 'OM', 'IN') else 'AE'
    # v1.107.10 (QA 13) a second return of the same period was made without a word (two drafts of November): one return a period
    if not o.pk and o.start and o.end:
        if o.end < o.start:
            raise AppError('The end of the period is before its start.', 'end')
        same = VatReturn.objects.filter(start__lte=o.end, end__gte=o.start, form=o.form or 'AE').order_by('start').first()
        if same is not None:
            raise AppError(f'A return of {same.start:%d/%m/%Y} – {same.end:%d/%m/%Y} ({same.get_status_display().lower()}) covers this period already – '
                           f'open it instead.', 'start')


def vat_extra2(o, request):
    rows, due = S.return_rows(o)
    title = dict(VatReturn._meta.get_field('form').choices).get(o.form, 'VAT return')
    out = {'due': money(due), 'tables': [tbl(title, [('box', 'Box', 'text'), ('label', 'Description', 'text'), ('amount', 'Amount', 'number'),
                                                    ('vat', 'VAT', 'number'), ('adjustment', 'Adjustment', 'number')],
                                             [{**r, 'amount': money(r['amount']), 'vat': money(r['vat']), 'adjustment': money(r['adjustment'])} for r in rows])]}
    if o.form in ('SA', 'BH', 'OM'):
        out.setdefault('warnings', []).append(f'File by {GCC.due_date(o.form, o.end):%d/%m/%Y}.')
    return out


_rv.defaults, _rv.extra = vat_defaults2, vat_extra2


def _vat_form_default():
    """v1.107.10 (QA 13) a new VAT return opens on the company's own return and the last tax period"""
    c = S.settings().tax_country
    cur_start, _e = S.vat_period(today())
    start, end = S.vat_period(cur_start - __import__('datetime').timedelta(days=1))   # the period just ended – the one to file
    return {'form': c if c in ('SA', 'BH', 'OM', 'IN') else 'AE', 'start': start.isoformat(), 'end': end.isoformat()}


_rv.form_defaults = lambda request: _vat_form_default()   # the existing hook of a new form's defaults (views.reg_meta)


def _zrun(fn):
    try:
        return fn()
    except ZT.ZatcaError as e:
        raise AppError(e.message, e.field)


def a_zatca_stamp(o, request, f):
    from django.db import transaction as _tx
    with _tx.atomic():
        if not S.settings().zatca_key:
            raise AppError('Make the ZATCA key first (Accounting › Setup › ZATCA key and CSR).')
        _zrun(lambda: ZT.stamp(o))
        o.save()
    return {'message': f'E-invoice stamped: counter {o.zatca_icv}, hash {o.zatca_hash[:12]}…; the QR code is on the invoice.'}


def a_zatca_send(o, request, f):
    ok, kind, msg = _zrun(lambda: ZT.submit(o))
    return {'message': f'{"Cleared" if kind == "clearance" else "Reported"} by ZATCA. {msg}' if ok else f'ZATCA did not accept it: {msg}'}


def a_irp_json(o, request, f):
    probs = IND.einvoice_problems(o)
    if probs:
        raise AppError(' '.join(probs))
    import json as _json
    js = IND.einvoice_json(o)
    o.irn = o.irn or IND.irn_of(S.settings().trn, IND.fy_of(o.date), js['DocDtls']['Typ'], o.number)
    o.save(update_fields=['irn'])
    return {'message': f'E-invoice JSON (INV-01 v1.1) ready for the IRP – expected IRN {o.irn[:16]}…', 'download': {'name': f'{o.number}-einvoice.json', 'mime': 'application/json',
            'data': base64.b64encode(_json.dumps(js, ensure_ascii=False, indent=1).encode()).decode()}}


def _sa(o, r):
    return o.sale and o.status not in ('draft', 'cancelled') and S.settings().tax_country == 'SA' and app.any(r, *AR)


_rd.actions = list(_rd.actions) + [
    Act('zatca_stamp', 'Stamp e-invoice (ZATCA)', a_zatca_stamp, lambda o, r: _sa(o, r) and not o.zatca_icv),
    Act('zatca_send', 'Send to ZATCA', a_zatca_send, lambda o, r: _sa(o, r) and bool(o.zatca_icv) and o.einv_status != 'accepted', style='primary'),
    Act('irp', 'E-invoice JSON (IRP)', a_irp_json, lambda o, r: o.sale and o.status not in ('draft', 'cancelled') and S.settings().tax_country == 'IN' and app.any(r, *AR))]
_de0 = _rd.extra


def doc_extra2(o, request):
    out = (_de0(o, request) if _de0 else None) or {}
    if o.zatca_qr:
        out.setdefault('totals', {})['zatca_counter'] = o.zatca_icv
        out['qr'] = o.zatca_qr
    if o.tds_amount:
        out.setdefault('totals', {})['tds_deducted'] = float(o.tds_amount)
    if o.tcs_amount:
        out.setdefault('totals', {})['tcs_collected'] = float(o.tcs_amount)
    return out


_rd.extra = doc_extra2


def a_zatca_keys(o, request, f):
    csr = _zrun(lambda: ZT.ensure_keys(f.s('name') or 'ZEO Books', f.s('unit') or None, request.user))
    return {'message': 'The signing key and the CSR are made. Get the one-time password on the FATOORA portal and use "ZATCA onboarding".',
            'download': {'name': 'zatca.csr', 'mime': 'application/pkcs10', 'data': csr}}


def a_zatca_onboard(o, request, f):
    rid = _zrun(lambda: ZT.onboard(f.s('otp'), production=f.s('stage') == 'production'))
    return {'message': f'ZATCA certificate received (request {rid}).'}


def a_gcc_codes(o, request, f):
    n = run(lambda: GCC.ensure_codes(f.s('country')))
    return {'message': f'{n} VAT code(s) added (exports and the rest of the {f.s("country")} codes).'}


def a_india_pack(o, request, f):
    n = IND.ensure_pack()
    return {'message': f'{n} GST code(s) added with the CGST / SGST / IGST accounts and the TDS / TCS payable accounts.'}


def a_zakat_book(o, request, f):
    z, e = run(lambda: GCC.post_zakat(f.dt('from', True, 'From'), f.dt('to', True, 'To'), request.user, adjusted_profit=f.s('profit') or None))
    return {'message': f'Zakat {z["zakat"]:,.2f} booked ({e.number}); file and pay by {z["file_by"]:%d/%m/%Y}.'}


def a_top_up(o, request, f):
    r = GCC.top_up(f.i('year', True, 'Year'), f.s('income'), f.s('taxes'), f.s('payroll') or 0, f.s('tangible') or 0, f.s('revenue') or 0)
    if not r['in_scope']:
        return {'message': 'Group revenue below EUR 750 million: the minimum top-up tax does not apply.'}
    return {'message': f'ETR {r["etr"]} % → top-up {r["top_up_pct"]} % on the excess profit {r["excess"]:,.2f} (substance exclusion {r["sbie"]:,.2f} at '
                       f'{r["payroll_pct"]} % payroll / {r["tangible_pct"]} % tangible assets) = top-up tax {r["top_up"]:,.2f}.'}


import base64   # noqa: E402

_rv.actions = list(_rv.actions) + [
    Act('zatca_keys', 'ZATCA key and CSR', a_zatca_keys, lambda o, r: app.any(r, *MGR) and S.settings().tax_country == 'SA',
        fields=(('name', 'Company name on the certificate', 'text', False), ('unit', 'Unit (1-ZEO|2-Books|3-serial)', 'text', False))),
    Act('zatca_onboard', 'ZATCA onboarding', a_zatca_onboard, lambda o, r: app.any(r, *MGR) and S.settings().tax_country == 'SA',
        fields=(('otp', 'One-time password (compliance) / request id (production)', 'text', True), ('stage', 'Stage', 'choice:compliance=Compliance CSID|production=Production CSID', True))),
    Act('gcc_codes', 'Add the GCC VAT codes', a_gcc_codes, lambda o, r: app.any(r, *MGR), fields=(('country', 'Country', 'choice:SA=Saudi Arabia|BH=Bahrain|OM=Oman', True),)),
    Act('india_pack', 'Add the India GST codes', a_india_pack, lambda o, r: app.any(r, *MGR) and S.settings().tax_country == 'IN'),
    Act('zakat', 'Book the zakat', a_zakat_book, lambda o, r: app.any(r, *MGR) and S.settings().tax_country == 'SA',
        fields=(('from', 'Year from', 'date', True), ('to', 'Year to', 'date', True), ('profit', 'Adjusted net profit (empty: the book profit)', 'decimal', False))),
    Act('top_up', 'Minimum top-up tax (Pillar Two)', a_top_up, lambda o, r: app.any(r, *MGR),
        fields=(('year', 'Year', 'int', True), ('income', 'GloBE income of the country', 'decimal', True), ('taxes', 'Covered taxes', 'decimal', True),
                ('payroll', 'Eligible payroll', 'decimal', False), ('tangible', 'Tangible assets (carrying value)', 'decimal', False),
                ('revenue', 'Group revenue (EUR)', 'decimal', True)))]
apply_figures()


# ------------------------------------------------------------------ v1.101.2 a simple start (keep this block last)
# A new company sees the basics: chart of accounts, VAT codes, bank and cash, journal entries, invoices and bills, payments, the VAT return
# and the year with its months. Module locks and posting rights by user, the report designer and the foreign-currency columns of a journal
# line are features (Settings › Features) – a company that already uses one keeps it. The tax fields of other countries (India GST and
# TDS, Saudi ZATCA and zakat) are shown only to a company whose tax country is that country.
from zeo.appkit.features import counts as _counts   # noqa: E402

for _f in app.features:
    if _f.key == 'multi_currency':
        _f.fields.setdefault('eline', ())
        _f.fields['eline'] = tuple(_f.fields['eline']) + ('currency', 'amount_currency')
        _f.fields['account'] = tuple(_f.fields.get('account', ())) + ('currency',)
app.features += [
    _F('period_locks', 'Module locks and posting rights', 'Books', 'Lock a month for customers, suppliers, bank or the other apps only (Sage 200 style), '
       'and per user: post in locked months or not, how many months back and ahead, a date range. Off: a month is open, closed or locked.',
       regs=('postright',), fields={'period': ('lock_gl', 'lock_ar', 'lock_ap', 'lock_bank', 'lock_apps')}, settings=('prior_year_posting',),
       in_use=_counts(PostingRight, lambda: Period.objects.filter(Q(lock_gl=True) | Q(lock_ar=True) | Q(lock_ap=True) | Q(lock_bank=True) | Q(lock_apps=True)).count(),
                      lambda: int(bool(S.settings().prior_year_posting)))),
    _F('report_designer', 'Own financial statements', 'Reports', 'Design your own profit and loss, balance sheet or management report: sections, '
       'lines, columns, scale. The standard statements are always there.', regs=('finreport',), in_use=_counts(FinReport)),
]

_INDIA = {'tax': ('gst', 'sgst_account', 'igst_account', 'hsn'), 'doc': ('place_of_supply', 'tds_section', 'tcs_rate')}
_INDIA_SET = ('gst_state', 'irp_user', 'tds_accounts')
_KSA_SET = ('zatca_env', 'zatca_unit', 'zakat_accounts')


def context_hidden(what, kind=None):
    c = S.settings().tax_country or 'AE'
    if what == 'fields':
        return () if c == 'IN' else _INDIA.get(kind, ())
    if what == 'settings':
        return (() if c == 'IN' else _INDIA_SET) + (() if c == 'SA' else _KSA_SET)
    return ()


app.context_hidden = context_hidden


# v1.105.3 (multi-branch test): the lists of the parts of a document, a payment or a statement – invoice lines, allocations, voucher lines,
# bank statements and their lines – have no branch of their own, so a user allowed some branches saw those of every branch. They follow
# the branch of their document / payment / bank account now (and the shared ones without a branch, as every list).
def _branch_scope(path):
    def fn(qs, request):
        return in_branches(qs, request, path)
    return fn


for _k, _p in (('dline', 'doc__branch'), ('alloc', 'payment__branch'), ('pline', 'payment__branch'), ('statement', 'journal__branch'),
               ('bline', 'statement__journal__branch')):
    _r = app.regs.get(_k)
    if _r is not None and _r.scope_fn is None:
        _r.scope_fn = _branch_scope(_p)


# v1.105.4 an invoice / credit note sent by WhatsApp: the link to its page (PDF, balance and the online payment)
from ZeoMasters import doclinks as _DL   # noqa: E402
_DL.add_whatsapp(app, 'doc', 'ledger.doc', ('gl_manager', 'gl_accountant', 'gl_ar'),
                 when=lambda o, r: o.kind in ('invoice', 'credit') and o.status not in ('draft', 'cancelled'))

