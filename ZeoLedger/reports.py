"""v1.76.0 Accounting reports in the report centre (v1.79.3: customer / supplier ledger and statement) (ZeoApps/reports.py KIT_EXTRA['accounting']): trial balance, general ledger,
profit and loss, balance sheet, cash flow, customer and supplier ageing, partner statement, VAT 201, VAT audit file, corporate tax,
budget against actual, journal register, bank reconciliation, integrity check."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import F, Sum


def ledger_reports(a, page):
    from . import services as S
    from .models import Budget, Document, EntryLine, GLAccount, Journal
    from .models import Entry as Entry_
    codes = [a.code(r) for r, _ in a.roles]
    mgr = [a.code('gl_manager'), a.code('gl_accountant'), a.code('gl_auditor')]   # v1.106.9 (gap 39) the Auditor reads the tax and bank reports too

    def f(x):
        return float(x or 0)

    def whole_company(fn):
        def run_(run):
            if getattr(run, 'branches', None) is not None:
                msg = ('This report is of the whole company – it is shown when every branch is chosen (the top bar), '
                       'by a user who sees every branch.')
                return [('note', 'Note', 'text')], [{'note': msg}], {'notes': [msg]}
            return fn(run)
        return run_

    def br(run):
        # v1.105.3 the branches chosen (or that the user may see): one id, a list of ids, or None for every branch. Before, two or more
        # branches gave None – every branch, also the branches a user may not see
        b = getattr(run, 'branches', None)
        if b is None:
            return None
        return b[0] if len(b) == 1 else list(b)

    def _gl_cells(run, keys):
        """v1.107.15 {account id → the cells that open the general ledger of that account for the report's period}"""
        from DashboardManagement.reports import drill
        full = {a.pk: str(a) for a in GLAccount.objects.all()}

        def cells(i):
            if not i or i not in full:
                return {}
            d = drill('gl-general-ledger', {'account': full[i]}, **{'from': run.date_from, 'to': run.date_to})
            return {'_cell': {k: d for k in keys}}
        return cells

    def tb_list(run):
        # v1.107.14 (QA 12) a figure of the trial balance opens the general ledger of that account for the same period (the postings that
        # make it up); the code or the name still opens the account. Before, every click opened the account page with its last postings of
        # all periods – a November debit of 52,184.00 could not be traced.
        from DashboardManagement.reports import drill
        full = {a.pk: str(a) for a in GLAccount.objects.all()}
        per = {'from': run.date_from, 'to': run.date_to}

        def cells(i):
            if not i or i not in full:
                return {}
            d = drill('gl-general-ledger', {'account': full[i]}, **per)
            return {'_cell': {k: d for k in ('opening', 'debit', 'credit', 'closing')}}
        rows = [{'code': r['code'], 'account': r['name'], 'type': r['type'], 'opening': f(r['opening']), 'debit': f(r['debit']), 'credit': f(r['credit']),
                 'closing': f(r['closing']), '_url': f'{page}r/account/{r["id"]}' if r['id'] else '', **cells(r['id'])}
                for r in S.trial_balance(run.date_from, run.date_to, branch=br(run))]
        return ([('code', 'Code', 'text'), ('account', 'Account', 'text'), ('type', 'Type', 'text'), ('opening', 'Opening', 'number'), ('debit', 'Debit', 'number'),
                 ('credit', 'Credit', 'number'), ('closing', 'Closing', 'number')], rows,
                {'notes': ['Debit balances positive, credit balances negative. The closing column totals zero when the books balance.'], 'filters': ['type']})

    def _segments():
        """v1.83.1 fn(account code, slot value ids) → '6100-DXB-SAL' when Settings › segment display is on, else None"""
        st = S.settings()
        if not getattr(st, 'segment_display', False):
            return None
        from . import dims as DM_
        from .models import DimensionValue
        order = [t.slot - 1 for t in sorted([t for t in DM_.types() if t.in_display], key=lambda t: (t.seq, t.slot))]
        codes = dict(DimensionValue.objects.values_list('pk', 'code'))
        sep = st.segment_separator or '-'
        return lambda code, slots: sep.join([code] + [codes[slots[i]] for i in order if slots[i] in codes])

    def names():
        """v1.79.3 the names of accounts, partners, cost centres once (a million lines: no object per line)"""
        from ZeoMasters.models import Partner
        from .models import CostCentre
        return ({a.pk: str(a) for a in GLAccount.objects.all()}, dict(Partner.objects.values_list('pk', 'name')),
                {c.pk: str(c) for c in CostCentre.objects.all()})

    def gl(run):
        """v1.79.3 every posting (before: the first 20,000 only – a year of a busy company has a million): read as values, a chunk at a
        time; the opening of every account in one query"""
        rows = []
        accs, parts, ccs = names()
        acc_codes = dict(GLAccount.objects.values_list('pk', 'code'))
        qs = S.lines(run.date_from, run.date_to, branch=br(run))
        q = getattr(getattr(run, 'request', None), 'query_params', {}) or {}
        only = [int(x) for x in str(q.get('accounts') or '').split(',') if x.strip().isdigit()]   # v1.79.4 drill down from a designed statement line
        if only:
            qs = qs.filter(account_id__in=only)
        qs = qs.order_by('account__code', 'date', 'id').values_list(
            'account_id', 'date', 'entry__number', 'description', 'partner_id', 'cost_centre_id', 'debit', 'credit', 'entry_id',
            'd1_id', 'd2_id', 'd3_id', 'd4_id', 'd5_id', 'd6_id')
        seg = _segments()   # v1.83.1 (#146) the account with its dimensions: 6100-DXB-SAL
        op = {}
        if run.date_from:
            # v1.79.4 the opening as the trial balance has it: balance-sheet accounts from the beginning, income and expense accounts from the
            # start of the financial year (before: all earlier years too – the running balance of an income account ended above the trial balance)
            before = date.fromordinal(run.date_from.toordinal() - 1)
            y = S.fiscal_year_seen(run.date_from)   # v1.107.10 nothing saved
            oq = S.lines(None, before, branch=br(run)).exclude(account__type__in=('income', 'expense'))
            pq = S.lines(y.start, before, branch=br(run)).filter(account__type__in=('income', 'expense')) if y else S.lines(None, before, branch=br(run)).filter(account__type__in=('income', 'expense'))
            for q_ in (oq, pq):
                if only:
                    q_ = q_.filter(account_id__in=only)
                for r in q_.values('account_id').annotate(d=Sum('debit'), c=Sum('credit')):
                    op[r['account_id']] = (r['d'] or 0) - (r['c'] or 0)
        bal = {}
        for k, dt, num, desc, pid, cid, dr, cr, eid, *slots in qs.iterator(chunk_size=20000):
            acc = accs.get(k, '')
            if k not in bal:
                bal[k] = Decimal(op.get(k) or 0)
                rows.append({'account': acc, 'date': None, 'entry': '', 'description': 'Opening balance', 'partner': '', 'debit': None, 'credit': None, 'balance': f(bal[k])})
            bal[k] += dr - cr
            rows.append({'account': acc, 'date': dt, 'entry': num, 'description': desc, 'partner': parts.get(pid, ''), 'cost_centre': ccs.get(cid, ''),
                         'debit': f(dr), 'credit': f(cr), 'balance': f(bal[k]), '_url': f'{page}r/entry/{eid}',
                         **({'combination': seg(acc_codes.get(k, ''), slots)} if seg else {})})
        return ([('account', 'Account', 'text')] + ([('combination', 'Account and dimensions', 'text')] if seg else []) +
                [('date', 'Date', 'date'), ('entry', 'Entry', 'text'), ('description', 'Description', 'text'), ('partner', 'Partner', 'text'),
                 ('cost_centre', 'Cost centre', 'text'), ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number'), ('balance', 'Balance', 'number')], rows,
                {'no_totals': ('balance',), 'filters': ['account', 'partner', 'cost_centre'],
                 **({'notes': [f'Only the {len(only)} account(s) of the statement line you clicked.']} if only else {})})

    def pl_list(run):
        p = S.profit_and_loss(run.date_from, run.date_to, branch=br(run))
        labels = dict(__import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS)
        gl = _gl_cells(run, ('amount',))   # v1.107.15 (QA 12) the amount opens the ledger of the account for the period, as the trial balance
        rows = [{'section': labels.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'], 'amount': f(r['amount']), '_url': f'{page}r/account/{r["id"]}',
                 **gl(r.get('id'))} for r in p['rows']]
        for k, lbl in (('revenue', 'Revenue'), ('gross', 'Gross profit'), ('operating', 'Operating profit'), ('before_tax', 'Profit before tax'), ('net', 'Net profit')):
            rows.append({'section': 'Total', 'code': '', 'account': lbl, 'amount': f(p[k])})
        notes = ['Income positive, expenses positive in their own sections; the totals at the end.']
        notes += _waiting_note(run)
        return ([('section', 'Section', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'), ('amount', 'Amount', 'number')], rows,
                {'no_totals': ('amount',), 'notes': notes})

    def _waiting_note(run):
        """v1.106.9 (test 11, F5): approved payroll and other apps' journals wait until the run is paid (or someone posts them) – the
        statement says what it leaves out, so a profit without the month's salaries is not read as the result"""
        try:
            from django.apps import apps as _ap
            JB = _ap.get_model('ZeoAccounting', 'JournalBatch')
            qs = JB.objects.filter(status='ready', date__gte=run.date_from, date__lte=run.date_to)
            n = qs.count()
            if not n:
                return []
            tot = sum((sum((ln.debit for ln in b.lines.all()), Decimal(0)) for b in qs[:500]), Decimal(0))
            kinds = ', '.join(sorted({b.get_source_display() for b in qs[:500]}))
            return [f'{n} journal(s) of other apps in this period ({kinds}, {tot:,.2f} debit) are not posted yet and are not in these figures – '
                    'they are posted when the payroll run is paid, or under Accounting › Journals from other apps.']
        except Exception:   # noqa: BLE001
            return []

    def bs_list(run):
        b = S.balance_sheet(run.date_to, branch=br(run))
        labels = dict(__import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS)
        gl = _gl_cells(run, ('amount',))   # v1.107.15 (QA 12) an amount opens the account's ledger (its last balance is the amount); the name the account
        rows = [{'side': r['type'].title(), 'section': labels.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'], 'amount': f(r['amount']),
                 **({'_url': f'{page}r/account/{r["id"]}'} if r.get('id') else {}), **gl(r.get('id'))} for r in b['rows']]
        rows += [{'side': 'Total', 'section': '', 'code': '', 'account': k.title(), 'amount': f(b[k])} for k in ('assets', 'liabilities', 'equity')]
        return ([('side', 'Side', 'text'), ('section', 'Section', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'), ('amount', 'Amount', 'number')], rows,
                {'no_totals': ('amount',), 'notes': [f'Assets − liabilities − equity = {b["difference"]:,.2f} (0 when the books balance).']})

    # ---------------------------------------------------------------- v1.79.3 T format (two sides: Dr | Cr, liabilities | assets)
    LAYOUT = {'key': 'layout', 'label': 'Layout', 'choices': [{'value': 'list', 'label': 'Statement'}, {'value': 't', 'label': 'T format'}]}

    def layout(run):
        q = getattr(getattr(run, 'request', None), 'query_params', {}) or {}
        return 't' if (q.get('layout') or '').lower() == 't' else 'list'

    def with_layout(fn_list, fn_t):
        def fn(run):
            lay = layout(run)
            res = fn_t(run) if lay == 't' else fn_list(run)
            extra = dict(res[2]) if len(res) > 2 else {}
            extra['options'] = [dict(LAYOUT, value=lay)] + list(extra.get('options') or [])
            return res[0], res[1], extra
        return fn

    def acc_url(i):
        return f'{page}r/account/{i}' if i else ''

    def side(lines_):
        """[(kind, label, amount, account id)] – kind 'head' (a group: its total in the outer column), 'acc' (an account), 'line' (a total
        line such as Gross profit c/d)"""
        out = []
        for kind, label, amt, aid in lines_:
            if kind == 'pad':
                out.append({'p': '', 'a': None, 't': None, 'b': False, 'u': ''})
            elif kind == 'head':
                out.append({'p': label, 'a': None, 't': f(amt), 'b': True, 'u': ''})
            elif kind == 'acc':
                out.append({'p': '    ' + label, 'a': f(amt), 't': None, 'b': False, 'u': acc_url(aid)})
            else:
                out.append({'p': label, 'a': None, 't': f(amt), 'b': True, 'u': ''})
        return out

    def t_table(left, right, lhead, rhead, ltotal, rtotal, notes, filler=True):
        L, R = side(left), side(right)
        rows = []
        for i in range(max(len(L), len(R))):
            l = L[i] if i < len(L) else {}
            r = R[i] if i < len(R) else {}
            row = {'l_p': l.get('p', ''), 'l_a': l.get('a'), 'l_t': l.get('t'), 'r_p': r.get('p', ''), 'r_a': r.get('a'), 'r_t': r.get('t'),
                   '_lb': l.get('b', False), '_rb': r.get('b', False)}   # bold lines (groups, totals) for the printed T format
            cell = {k: v for k, v in (('l_p', l.get('u')), ('r_p', r.get('u'))) if v}
            if cell:
                row['_cell'] = cell
            rows.append(row)
        rows.append({'l_p': 'Total', 'l_t': f(ltotal), 'r_p': 'Total', 'r_t': f(rtotal), '_lb': True, '_rb': True, '_tot': True})
        cur = S.base_currency()
        cols = [('l_p', lhead, 'text'), ('l_a', f'Amount ({cur})', 'number'), ('l_t', f'Total ({cur})', 'number'),
                ('r_p', rhead, 'text'), ('r_a', f'Amount ({cur})', 'number'), ('r_t', f'Total ({cur})', 'number')]
        return cols, rows, {'no_totals': ('l_a', 'l_t', 'r_a', 'r_t'), 'notes': notes, 't_format': True}

    def labels():
        return dict(__import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS)

    def grouped(rows_, groups, sign=1):
        """per group in the order given: ('head', group label, group total) then its accounts"""
        lab = labels()
        out, tot = [], Decimal(0)
        for g in groups:
            acc = [r for r in rows_ if r['group'] == g and r['amount']]
            if not acc:
                continue
            gt = sum((r['amount'] * sign for r in acc), Decimal(0))
            tot += gt
            out.append(('head', lab.get(g, g), gt, None))
            out += [('acc', f"{r['code']} {r['name']}".strip(), r['amount'] * sign, r.get('id')) for r in acc]
        return out, tot

    def tb_t(run):
        dr, cr = [], []
        tdr = tcr = Decimal(0)
        for r in S.trial_balance(run.date_from, run.date_to, branch=br(run)):
            c = r['closing']
            if not c:
                continue
            if c > 0:
                dr.append(('acc', f"{r['code']} {r['name']}".strip(), c, r['id']))
                tdr += c
            else:
                cr.append(('acc', f"{r['code']} {r['name']}".strip(), -c, r['id']))
                tcr += -c
        return t_table(dr, cr, 'Debit balances', 'Credit balances', tdr, tcr,
                       [f'Closing balances at {run.date_to:%d/%m/%Y}: debit balances on the left, credit balances on the right – the two totals are equal when the books balance '
                        f'(difference {tdr - tcr:,.2f}). Click an account to open it.'])

    def pl_t(run):
        p = S.profit_and_loss(run.date_from, run.date_to, branch=br(run))
        rows_ = p['rows']
        lab = labels()

        def accs(g):
            return [('acc', f"{r['code']} {r['name']}".strip(), r['amount'], r['id']) for r in rows_ if r['group'] == g and r['amount']]
        # Trading account: cost of sales | revenue – gross profit / loss carried down
        left, right = [], []
        if p['cost_of_sales']:
            left += [('head', lab['cost_of_sales'], p['cost_of_sales'], None)] + accs('cost_of_sales')
        if p['revenue']:
            right += [('head', lab['revenue'], p['revenue'], None)] + accs('revenue')
        gross = p['gross']
        if gross >= 0:
            left.append(('line', 'Gross profit c/d', gross, None))
        else:
            right.append(('line', 'Gross loss c/d', -gross, None))
        trade_total = p['cost_of_sales'] + max(gross, 0)
        # balance the two sides of the trading part, then the profit and loss part below it
        n = max(len(left), len(right))
        left += [('pad', '', None, None)] * (n - len(left))
        right += [('pad', '', None, None)] * (n - len(right))
        left.append(('line', 'Total (trading)', trade_total, None))
        right.append(('line', 'Total (trading)', trade_total, None))
        if gross >= 0:
            right.append(('line', 'Gross profit b/d', gross, None))
        else:
            left.append(('line', 'Gross loss b/d', -gross, None))
        for g in ('expense', 'depreciation', 'finance_cost', 'other_expense', 'income_tax'):
            a = accs(g)
            if a:
                left += [('head', lab[g], sum((x[2] for x in a), Decimal(0)), None)] + a
        if p['other_income']:
            right += [('head', lab['other_income'], p['other_income'], None)] + accs('other_income')
        net = p['net']
        if net >= 0:
            left.append(('line', 'Net profit', net, None))
        else:
            right.append(('line', 'Net loss', -net, None))
        exp_total = p['operating_expenses'] + p['finance_cost'] + p['other_expense'] + p['income_tax'] + max(-gross, 0) + max(net, 0)
        inc_total = max(gross, 0) + p['other_income'] + max(-net, 0)
        cols, rows, extra = t_table([x for x in left], [x for x in right], 'Expenses (Dr)', 'Income (Cr)', exp_total, inc_total,
                                    [f'Trading and profit and loss account {run.date_from:%d/%m/%Y} – {run.date_to:%d/%m/%Y}. Top: cost of sales against revenue, the gross profit '
                                     f'carried down. Below: the gross profit brought down and other income against the expenses; the net profit balances the two sides '
                                     f'(net profit {net:,.2f}). Click an account to open it.'])
        return cols, rows, extra

    def bs_t(run):
        b = S.balance_sheet(run.date_to, branch=br(run))
        rows_ = b['rows']
        liab, tl = grouped([r for r in rows_ if r['type'] == 'equity'], ('equity', 'retained'))
        l2, t2 = grouped([r for r in rows_ if r['type'] == 'liability'], ('non_current_liability', 'payable', 'current_liability', 'tax'))
        assets, ta = grouped([r for r in rows_ if r['type'] == 'asset'],
                             ('fixed_asset', 'accum_depr', 'non_current_asset', 'inventory', 'receivable', 'prepayment', 'current_asset', 'bank', 'cash'))
        return t_table(liab + l2, assets, 'Capital and liabilities', 'Assets', tl + t2, ta,
                       [f'Balance sheet at {run.date_to:%d/%m/%Y} in T format: capital and liabilities on the left, assets on the right '
                        f'(difference {ta - tl - t2:,.2f}; 0 when the books balance). Click an account to open it.'])

    tb = with_layout(tb_list, tb_t)
    pl = with_layout(pl_list, pl_t)
    bs = with_layout(bs_list, bs_t)

    def cf(run):
        c = S.cash_flow(run.date_from, run.date_to, branch=br(run))
        rows = [{'line': lbl, 'amount': f(c[k])} for k, lbl in (('profit', 'Net profit'), ('depreciation', 'Add back depreciation'), ('working_capital', 'Change in working capital'),
                                                                 ('operating', 'Cash from operating activities'), ('investing', 'Cash from investing activities'),
                                                                 ('financing', 'Cash from financing activities'), ('net_change', 'Net change in cash and bank'))]
        return [('line', 'Line', 'text'), ('amount', 'Amount', 'number')], rows, {'no_totals': ('amount',)}

    def age(sale):
        def fn(run):
            heads, rows = S.ageing(run.date_to, sale, branch=br(run))
            hm = ho_mode(run)   # v1.79.6 head office and branches
            ho = S.head_office_map()
            from ZeoMasters.models import Partner
            names = dict(Partner.objects.filter(pk__in=set(ho.values())).values_list('pk', 'name'))
            out = []
            for r in rows:
                hid = ho.get(r['partner_id'])
                out.append({'head_office': names.get(hid, r['partner']) if hid else r['partner'], 'partner': r['partner'], '_hid': hid or r['partner_id'],
                            **{h: f(r[h]) for h in heads}, 'total': f(r['total'])})
            if hm == 'consolidated':   # one line per head office: its own balance and its branches'
                agg = {}
                for r in out:
                    a = agg.setdefault(r['_hid'], {'head_office': r['head_office'], 'partner': r['head_office'], 'branches': 0, **{h: 0.0 for h in heads}, 'total': 0.0})
                    a['branches'] += 1
                    for h in heads + ['total']:
                        a[h] = round(a[h] + r[h], 2)
                out = sorted(agg.values(), key=lambda r: str(r['head_office']).lower())
            elif hm == 'branch_wise':
                out.sort(key=lambda r: (str(r['head_office']).lower(), r['partner'] != r['head_office'], str(r['partner']).lower()))
            for r in out:
                r.pop('_hid', None)
            who = 'Customer' if sale else 'Supplier'
            cols = ([('head_office', 'Head office', 'text')] if hm != 'each' or any(ho.get(r['partner_id']) for r in rows) else []) + \
                   ([('partner', who, 'text')] if hm != 'consolidated' else [('branches', 'Accounts', 'number')]) + \
                   [(h, h.title() if not h[0].isdigit() else f'{h} days', 'number') for h in heads] + [('total', 'Total', 'number')]
            extra = {'options': [ho_option(hm, sale)], 'notes': [ho_note(hm, sale)], 'filters': ['head_office']}
            if hm == 'branch_wise':
                extra['tree'] = ['head_office']
            return cols, out, extra
        return fn

    # ---- v1.97.0 GCC and India tax package (#232 – #235)
    def gcc_vat(form):
        def fn(run):
            from . import gcc as G
            rows, net = G.vat_return(form, run.date_from, run.date_to)
            cur = {'SA': 'SAR', 'BH': 'BHD', 'OM': 'OMR'}[form]
            return ([('box', 'Box', 'text'), ('label', 'Description', 'text'), ('amount', f'Amount ({cur})', 'number'), ('vat', f'VAT ({cur})', 'number'),
                     ('adjustment', 'Adjustment', 'number')], [{**r, 'amount': f(r['amount']), 'vat': f(r['vat']), 'adjustment': f(r['adjustment'])} for r in rows],
                    {'no_totals': ('amount', 'vat', 'adjustment'), 'notes': [f'Net VAT {"payable" if net >= 0 else "refundable"}: {abs(net):,.2f} {cur}. '
                                                                             f'File by {G.due_date(form, run.date_to):%d/%m/%Y}.']})
        return fn

    def zakat_rep(run):
        from . import gcc as G
        from .services import LedgerError
        try:
            z = G.zakat(run.date_from, run.date_to)
        except (LedgerError, Exception) as e:   # the accounts of the zakat base are not named yet
            return ([('item', 'Item', 'text'), ('amount', 'Amount', 'number')], [], {'notes': [getattr(e, 'message', str(e))]})
        rows = ([{'item': 'Added: ' + x['account'], 'amount': f(x['amount'])} for x in z['additions']]
                + [{'item': 'Book net profit of the year', 'amount': f(z['book_profit'])}, {'item': 'Adjusted net profit', 'amount': f(z['adjusted_profit'])},
                   {'item': 'Total additions', 'amount': f(z['additions_total'])}]
                + [{'item': 'Deducted: ' + x['account'], 'amount': f(-x['amount'])} for x in z['deductions']]
                + [{'item': 'Total deductions', 'amount': f(-z['deductions_total'])}, {'item': 'Zakat base' + (' (the adjusted net profit – the minimum)' if z['floor_used'] else ''),
                                                                                    'amount': f(z['base'])},
                   {'item': f'Zakat at {z["rate"]} %', 'amount': f(z['zakat'])}])
        return ([('item', 'Item', 'text'), ('amount', 'Amount', 'number')], rows, {'no_totals': ('amount',),
                'notes': [f'2.5 % for a Hijri year, {z["rate"]} % for these {(run.date_to - run.date_from).days + 1} days. Return and payment by {z["file_by"]:%d/%m/%Y} (120 days).']})

    def gstr1_rep(run):
        from . import india as IN
        g = IN.gstr1(run.date_from, run.date_to)
        rows = []
        for sec, label in (('b2b', '4A B2B'), ('b2cl', '5 B2C large'), ('exp', '6A Exports'), ('cdnr', '9B Credit / debit notes (registered)')):
            for r in g[sec]:
                rows.append({'table': label, 'gstin': r['gstin'], 'party': r['party'], 'number': r['number'], 'date': r['date'], 'pos': r['pos'], 'taxable': r['taxable'],
                             'igst': r['igst'], 'cgst': r['cgst'], 'sgst': r['sgst']})
        for r in g['b2cs']:
            rows.append({'table': '7 B2C small', 'gstin': '', 'party': f'Rate {r["rate"]:g} %', 'number': '', 'date': '', 'pos': r['pos'], 'taxable': r['taxable'],
                         'igst': r['igst'], 'cgst': r['cgst'], 'sgst': r['sgst']})
        for r in g['hsn']:
            rows.append({'table': '12 HSN summary', 'gstin': '', 'party': f'HSN {r["hsn"] or "–"} at {r["rate"]:g} %', 'number': '', 'date': '', 'pos': '',
                         'taxable': r['taxable'], 'igst': None, 'cgst': None, 'sgst': None})
        return ([('table', 'Table', 'text'), ('gstin', 'GSTIN', 'text'), ('party', 'Customer / group', 'text'), ('number', 'Invoice', 'text'), ('date', 'Date', 'date'),
                 ('pos', 'Place of supply', 'text'), ('taxable', 'Taxable value', 'number'), ('igst', 'IGST', 'number'), ('cgst', 'CGST', 'number'), ('sgst', 'SGST', 'number')],
                rows, {'no_totals': ('taxable', 'igst', 'cgst', 'sgst'), 'notes': ['Outward supplies of the period; file by the 11th of the next month (13th quarterly – QRMP).']})

    def gstr3b_rep(run):
        from . import india as IN
        t, pay = IN.gstr3b(run.date_from, run.date_to)
        lab = {'3.1a': '3.1 (a) Outward taxable supplies', '3.1b': '3.1 (b) Zero rated (exports)', '3.1c': '3.1 (c) Nil rated / exempt', '3.1d': '3.1 (d) Inward supplies (reverse charge)',
               '4A3': '4 (A)(3) ITC – inward supplies under reverse charge', '4A5': '4 (A)(5) ITC – all other', '4D': '4 (D) ITC not available (blocked)', '4C': '4 (C) Net ITC available'}
        rows = [{'table': lab[k], 'taxable': f(v['taxable']), 'igst': f(v['igst']), 'cgst': f(v['cgst']), 'sgst': f(v['sgst'])} for k, v in t.items()]
        rows.append({'table': 'Tax payable (3.1 a + d − 4 C)', 'taxable': None, 'igst': f(pay['igst']), 'cgst': f(pay['cgst']), 'sgst': f(pay['sgst'])})
        return ([('table', 'Table', 'text'), ('taxable', 'Taxable value', 'number'), ('igst', 'IGST', 'number'), ('cgst', 'CGST', 'number'), ('sgst', 'SGST', 'number')], rows,
                {'no_totals': ('taxable', 'igst', 'cgst', 'sgst'), 'notes': ['Payable in cash after the input tax credit (IGST credit first against IGST, then CGST and SGST).']})

    def tds_rep(run):
        from . import india as IN
        return ([('date', 'Date', 'date'), ('bill', 'Bill', 'text'), ('supplier', 'Supplier', 'text'), ('pan', 'PAN', 'text'), ('section', 'Section', 'text'),
                 ('amount', 'Amount', 'number'), ('rate', 'Rate %', 'number'), ('tds', 'TDS', 'number')], IN.tds_register(run.date_from, run.date_to),
                {'no_totals': ('rate',), 'notes': ['TDS deducted on suppliers\' bills under section 393 of the Income-tax Act 2025 – deposit by the 7th of the next month.']})

    def vat(run):
        from Translations.i18n import tr as _tr
        rows, due = S.vat201(run.date_from, run.date_to, branch=br(run))
        return ([('box', 'Box', 'text'), ('label', 'Description', 'text'), ('amount', 'Amount (AED)', 'number'), ('vat', 'VAT (AED)', 'number'), ('adjustment', 'Adjustment', 'number')],
                # v1.106.11 (1.106.10 bulk test N3): the box descriptions in the user's language (they stayed English in Arabic)
                [{**r, 'label': _tr(r['label']), 'amount': f(r['amount']), 'vat': f(r['vat']), 'adjustment': f(r['adjustment'])} for r in rows],
                {'no_totals': ('amount', 'vat', 'adjustment'), 'notes': [_tr('Payable tax for the period: {0} (box 14). The return and payment are due 28 days after the period end.', f'{due:,.2f}')]
                 + (['Branches chosen: the boxes of their postings only – the return itself is filed for the whole company.'] if br(run) is not None else [])})

    INPUT_BOXES = ('9', '10', '11')

    def vat_audit(run):
        """v1.79.3 read as values (hundreds of thousands of VAT lines)"""
        from ZeoMasters.models import Partner
        from .models import Tax
        trn = dict(Partner.objects.values_list('pk', 'tax_id'))
        pn = dict(Partner.objects.values_list('pk', 'name'))
        tx = dict(Tax.objects.values_list('pk', 'code'))
        rows = []
        qs = S.lines(run.date_from, run.date_to, branch=br(run)).exclude(vat_box='').order_by('date', 'id').values_list(
            'date', 'entry__number', 'partner_id', 'entry__partner_id', 'vat_box', 'emirate', 'tax_id', 'tax_base', 'debit', 'credit', 'entry_id')
        # v1.107.14 (manual test on 1.107.13): one row per entry, box, tax, partner and emirate with the taxable amount AND its VAT – the
        # amount and the VAT were two rows, and recoverable (input) VAT showed as a minus next to a plus amount. VAT now has the sign of
        # its amount in every box (a credit or debit note is negative), as in the VAT return.
        agg = {}
        for dt, num, pid, epid, box, em, tid, base, dr, cr, eid in qs.iterator(chunk_size=20000):
            p = pid or epid
            k = (eid, box, tid, p, em)
            r = agg.get(k)
            if r is None:
                r = agg[k] = {'date': dt, 'entry': num, 'partner': pn.get(p, ''), 'trn': trn.get(p, '') or '', 'box': box, 'emirate': em, 'tax': tx.get(tid, ''),
                              'taxable': Decimal(0), 'vat': Decimal(0), '_url': f'{page}r/entry/{eid}'}
            if base is not None:
                r['taxable'] += base
            else:
                r['vat'] += (dr - cr) if str(box) in INPUT_BOXES else (cr - dr)
        for r in agg.values():
            r['taxable'] = f(r['taxable']); r['vat'] = f(r['vat'])
            rows.append(r)
        return ([('date', 'Date', 'date'), ('entry', 'Entry', 'text'), ('partner', 'Partner', 'text'), ('trn', 'TRN', 'text'), ('box', 'Box', 'text'), ('emirate', 'Emirate', 'text'),
                 ('tax', 'Tax', 'text'), ('taxable', 'Taxable amount', 'number'), ('vat', 'VAT', 'number')], rows,
                {'filters': ['box', 'tax', 'emirate'],
                 'notes': ['Boxes 1 – 8 are sales (VAT due), boxes 9 – 11 purchases (VAT recoverable). Filter by box for the totals of a box: '
                           'without a filter the totals add sales and purchases together.']})

    def ct(run):
        from .models import FiscalYear
        y = S.fiscal_year_seen(run.date_to)   # v1.107.10 nothing saved
        c = S.corporate_tax(y)
        rows = [{'line': 'Revenue', 'amount': f(c['revenue'])}, {'line': 'Accounting profit before tax', 'amount': f(c['profit'])}]
        rows += [{'line': x['label'], 'amount': f(x['amount'])} for x in c['adjustments']]
        rows += [{'line': 'Taxable income', 'amount': f(c['taxable'])}, {'line': 'Corporate tax', 'amount': f(c['tax'])}]
        return [('line', 'Line', 'text'), ('amount', 'AED', 'number')], rows, {'no_totals': ('amount',), 'notes': [c['note']]}

    def budget(run):
        rows = []
        for b in Budget.objects.select_related('account', 'cost_centre', 'year').order_by('year', 'account__code', 'pk'):
            if not (b.year.start <= run.date_to and b.year.end >= run.date_from):
                continue
            if not _budget_in_branch(b, br(run)):   # v1.79.3: a branch is chosen – the budgets of its cost centres
                continue
            months = [Decimal(str(x or 0)) for x in (b.amounts or [])] + [Decimal(0)] * 12
            plan = Decimal(0)
            for i, p in enumerate(b.year.periods.all()):
                if p.start >= run.date_from and p.end <= run.date_to:
                    plan += months[i]
            actual = S.lines(run.date_from, run.date_to, cost_centre=b.cost_centre_id).filter(account=b.account).aggregate(d=Sum('debit'), c=Sum('credit'))
            act = (actual['d'] or 0) - (actual['c'] or 0)
            if b.account.type == 'income':
                act = -act
            rows.append({'account': str(b.account), 'cost_centre': str(b.cost_centre or ''), 'budget': f(plan), 'actual': f(act), 'variance': f(Decimal(act) - plan),
                         'used': round(float(act) / float(plan) * 100, 1) if plan else None})
        return ([('account', 'Account', 'text'), ('cost_centre', 'Cost centre', 'text'), ('budget', 'Budget', 'number'), ('actual', 'Actual', 'number'),
                 ('variance', 'Variance', 'number'), ('used', '% used', 'number')], rows, {'no_totals': ('used',)})

    def bank(run):
        rows = []
        for j in Journal.objects.filter(kind__in=('bank', 'cash'), is_active=True).exclude(account__isnull=True):
            if not bank_ok(run, j):
                continue
            r = S.reconciliation(j, run.date_to)
            rows.append({'bank': str(j), 'book': f(r['book']), 'statement': f(r['statement']) if r['statement'] is not None else None, 'not_on_statement_in': f(r['outstanding_in']),
                         'not_on_statement_out': f(r['outstanding_out']), 'not_in_books': f(r['unmatched_statement'])})
        return ([('bank', 'Bank / cash', 'text'), ('book', 'Book balance', 'number'), ('statement', 'Last statement', 'number'), ('not_on_statement_in', 'Receipts not on the statement', 'number'),
                 ('not_on_statement_out', 'Payments not on the statement', 'number'), ('not_in_books', 'Statement lines not in the books', 'number')], rows)

    def journals(run):
        """v1.79.3 every line (before: the first 20,000 only)"""
        accs = {a.pk: str(a) for a in GLAccount.objects.all()}
        jn = dict(Journal.objects.values_list('pk', 'code'))
        rows = []
        qs = S.lines(run.date_from, run.date_to, branch=br(run)).order_by('date', 'entry_id', 'id').values_list(
            'date', 'entry__journal_id', 'entry__number', 'entry__narration', 'account_id', 'debit', 'credit', 'entry_id')
        for dt, jid, num, nar, aid, dr, cr, eid in qs.iterator(chunk_size=20000):
            rows.append({'date': dt, 'journal': jn.get(jid, ''), 'entry': num, 'narration': nar, 'account': accs.get(aid, ''),
                         'debit': f(dr), 'credit': f(cr), '_url': f'{page}r/entry/{eid}'})
        return ([('date', 'Date', 'date'), ('journal', 'Journal', 'text'), ('entry', 'Entry', 'text'), ('narration', 'Narration', 'text'), ('account', 'Account', 'text'),
                 ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number')], rows, {'filters': ['journal']})

    def integrity(run):
        r = S.integrity()
        rows = [{'check': 'Ledger debits = credits', 'result': 'OK' if r['ledger_balanced'] else 'Different', 'detail': f'{r["debit"]:,.2f} / {r["credit"]:,.2f}'},
                {'check': 'Every posted entry balances', 'result': 'OK' if not r['entries_out_of_balance'] else 'Different', 'detail': '; '.join(r['entries_out_of_balance'][:10])}]
        b = S.balance_sheet(run.date_to)
        rows.append({'check': 'Balance sheet balances', 'result': 'OK' if not b['difference'] else 'Different', 'detail': f'{b["difference"]:,.2f}'})
        for role, kinds in (('receivable', ('invoice', 'credit')), ('payable', ('bill', 'debit'))):
            try:
                acc = S.account(role)
            except S.LedgerError:
                continue
            gl = S.balance(acc, run.date_to)
            # v1.107.10 (QA 12) a past day: the documents and receipts / payments as they stood that day (the ageing's rule) – before, today's
            # open amounts were set against the account at the day and a day before the last receipt always showed a difference
            _hd, _rows = S.ageing(run.date_to, role == 'receivable')
            docs = sum((r['total'] - r['on account'] for r in _rows), Decimal(0))
            onacc = -sum((r['on account'] for r in _rows), Decimal(0))
            sub = docs - onacc if role == 'receivable' else -(docs - onacc)
            rows.append({'check': f'{acc} = open {"invoices" if role == "receivable" else "bills"}', 'result': 'OK' if abs(gl - S.r2(sub)) < Decimal('0.05') else 'Different',
                         'detail': f'GL {gl:,.2f} – documents {S.r2(sub):,.2f} (other postings to the control account show as a difference)'})
        return [('check', 'Check', 'text'), ('result', 'Result', 'text'), ('detail', 'Detail', 'text')], rows

    def pname(p):
        return f'{p.name} ({p.number})' if p is not None and getattr(p, 'number', '') else str(p or '')

    def opts(run):   # v1.79.3 report options (buttons on the report page): post-dated cheques and foreign currency
        q = getattr(getattr(run, 'request', None), 'query_params', {}) or {}
        pdc = (q.get('pdc') or 'yes').lower() != 'no'
        fc = (q.get('fc') or 'no').lower()
        fc = fc if fc in ('no', 'show', 'only') else 'no'
        return pdc, fc

    def ho_mode(run):   # v1.79.6 head office and branches: each partner / consolidated / branch-wise
        q = getattr(getattr(run, 'request', None), 'query_params', {}) or {}
        m = (q.get('ho') or 'each').lower()
        return m if m in S.HO_MODES else 'each'

    def ho_option(m, sale):
        w = 'customer' if sale else 'supplier'
        return {'key': 'ho', 'label': 'Head office and branches', 'value': m,
                'choices': [{'value': 'each', 'label': f'Each {w} / branch'}, {'value': 'consolidated', 'label': 'Head office – consolidated'},
                            {'value': 'branch_wise', 'label': 'Head office – branch-wise'}]}

    def ho_note(m, sale):
        w = 'customer' if sale else 'supplier'
        return {'each': f'Head office and branches: each {w} and each branch on its own.',
                'consolidated': f'Head office and branches: consolidated – a head office with every branch in one statement (column Branch); '
                                f'a {w} without branches as usual.',
                'branch_wise': f'Head office and branches: branch-wise – a head office with a section and subtotal for each branch, then the total; '
                               f'a {w} without branches as usual.'}[m] + (f' A branch is a {w} whose company is another company (its head office).' if m != 'each' else '')

    def options(pdc, fc, sale):
        return [{'key': 'pdc', 'label': 'Post-dated cheques', 'value': 'yes' if pdc else 'no',
                 'choices': [{'value': 'yes', 'label': 'Include PDC'}, {'value': 'no', 'label': 'Without PDC'}]},
                {'key': 'fc', 'label': 'Foreign currency', 'value': fc,
                 'choices': [{'value': 'no', 'label': f'{S.base_currency()} only'}, {'value': 'show', 'label': 'Show foreign currency'},
                             {'value': 'only', 'label': 'In the transaction currency'}]}]

    def opt_note(pdc, fc, sale):
        word = 'received' if sale else 'issued'
        p = (f'Post-dated cheques: included (a cheque {word} and still held is shown).' if pdc else
             f'Post-dated cheques: left out – the cheques {word} and still held at the end date are not shown and not deducted (balance before the cheques).')
        c = {'no': f'Amounts in {S.base_currency()}.', 'show': f'Amounts in {S.base_currency()}, with the transaction currency and its amount.',
             'only': 'Amounts in the transaction currency: one section per customer and currency, every amount and the balance in that currency.'}[fc]
        return f'Options – {p} {c}'

    def pname(p, cur=None):
        n = f'{p.name} ({p.number})' if p is not None and getattr(p, 'number', '') else str(p or '')
        return f'{n} – {cur}' if cur else n

    def tag(rows, start, g):   # the rows of one partner carry its id and currency (hidden – for the printed statement)
        for r in rows[start:]:
            r['_pid'], r['_cur'] = g['partner_id'], g['currency']

    def party_ledger(sale):   # v1.79.3 every transaction of every customer / supplier with the running balance
        def fn(run):
            pdc, fc = opts(run)
            only = fc == 'only'
            rows = []
            hm = ho_mode(run)
            groups = S.ledger_by_head_office(S.partner_ledger(run.date_from, run.date_to, sale, branch=br(run), include_pdc=pdc, in_currency=only), hm)
            for g in groups:
                start = len(rows)
                who, trn = pname(g['partner'], g['currency'] if only else None), getattr(g['partner'], 'tax_id', '') or ''
                for r in g['rows']:
                    if r['kind'] == 'opening':
                        rows.append({'partner': who, 'trn': trn, 'date': r['date'], 'type': 'Opening balance', 'description': 'Balance brought forward',
                                     'currency': g['currency'], 'balance': f(r['balance'])})
                        continue
                    if r['kind'] == 'branch_opening':   # v1.79.6 branch-wise
                        rows.append({'partner': who, 'trn': trn, 'branch': r['branch'], 'date': r['date'], 'type': 'Branch opening balance',
                                     'description': r['branch'], 'currency': g['currency'], 'balance': f(r['balance'])})
                        continue
                    if r['kind'] == 'branch_closing':
                        rows.append({'partner': who, 'trn': trn, 'branch': r['branch'], 'date': run.date_to, 'type': 'Branch closing balance', 'currency': g['currency'],
                                     'description': f'{r["branch"]} – debit {r["debit"]:,.2f} · credit {r["credit"]:,.2f}', 'balance': f(r['balance'])})
                        continue
                    rows.append({'partner': who, 'trn': trn, 'branch': r.get('branch', ''), 'date': r['date'], 'type': r['type'], 'number': r['number'],
                                 'reference': r['reference'], 'description': r['description'], 'due': r['due'], 'currency': r['currency'],
                                 'amount_currency': f(r['amount_currency']), 'debit': f(r['debit']), 'credit': f(r['credit']), 'balance': f(r['balance']),
                                 '_url': page + r['url']})
                rows.append({'partner': who, 'trn': trn, 'date': run.date_to, 'type': 'Closing balance', 'currency': g['currency'],
                             'description': f'Debit {g["debit"]:,.2f} · credit {g["credit"]:,.2f}' + (f' · {g["branches"]} branches' if g.get('branches', 1) > 1 else ''),
                             'balance': f(g['closing'])})
                tag(rows, start, g)
            cur = 'currency' if only else S.base_currency()
            cols = [('partner', 'Customer' if sale else 'Supplier', 'text'), ('trn', 'TRN', 'text')] + ([('branch', 'Branch', 'text')] if hm != 'each' else []) + [
                    ('date', 'Date', 'date'), ('type', 'Transaction', 'text'),
                    ('number', 'Number', 'text'), ('reference', 'Reference', 'text'), ('description', 'Description', 'text'), ('due', 'Due date', 'date')]
            if fc in ('show', 'only'):
                cols.append(('currency', 'Currency', 'text'))
            if fc == 'show':
                cols.append(('amount_currency', 'Amount in currency', 'number'))
            cols += [('debit', f'Debit ({cur})', 'number'), ('credit', f'Credit ({cur})', 'number'), ('balance', f'Balance ({cur})', 'number')]
            return (cols, rows,
                    {'no_totals': ('amount_currency', 'balance') + (('debit', 'credit') if only else ()),
                     'filters': ['partner'] + (['branch'] if hm != 'each' else []) + ['type', 'currency'],
                     'options': options(pdc, fc, sale) + [ho_option(hm, sale)],
                     'notes': [opt_note(pdc, fc, sale), ho_note(hm, sale),
                               f'Every posting on the {"customer" if sale else "supplier"} control account{"s" if len(S.control_accounts(sale)) > 1 else ""} from '
                               f'{run.date_from:%d/%m/%Y} to {run.date_to:%d/%m/%Y}: invoices, notes, receipts and payments, journals, '
                               f'exchange differences and returned cheques. Balance: + {"the customer owes us" if sale else "we owe the supplier"}. '
                               f'Click a line to open the document. Choose one {"customer" if sale else "supplier"} in the filter for a ledger to print.']})
        return fn

    def due_list(sale):   # v1.89.0 (#198) every open instalment due up to the date, with the early-payment discount still to take
        def fn(run):
            on = run.date_to
            kinds = ('invoice', 'debit') if sale else ('bill', 'credit')
            rows = []
            qs = Document.objects.filter(kind__in=kinds, status__in=('posted', 'part_paid')).select_related('partner', 'payment_term').order_by('due_date', 'date', 'pk')   # v1.106.18 a fixed order
            b = S.branch_ids(br(run))
            if b is not None:
                qs = qs.filter(S.branch_in(b))
            for d in qs:
                ins_all = S.open_instalments(d)
                for ins in ins_all:
                    if ins['due'] > on:
                        continue
                    disc = d.discount_amount if (d.discount_until and d.discount_until >= run.date_from and d.balance >= d.total - Decimal('0.005')) else Decimal(0)
                    rate = d.rate or Decimal(1)
                    rows.append({'partner': str(d.partner), 'number': d.number, 'instalment': f"{ins.get('seq', 1)}/{len(d.schedule) or 1}" + (f" {ins.get('label')}" if ins.get('label') else ''),
                                 'term': str(d.payment_term or ''), 'date': d.date, 'due': ins['due'], 'days': max((on - ins['due']).days, 0) or None,
                                 'currency': (d.currency or S.base_currency()).upper(), 'open': f(ins['open']), 'open_base': f(S.r2(ins['open'] * rate)),
                                 'discount': f(disc) or None, 'pay_by': d.discount_until if disc else None, '_url': f'{page}r/doc/{d.pk}'})
            cols = [('partner', 'Customer' if sale else 'Supplier', 'text'), ('number', 'Number', 'text'), ('instalment', 'Instalment', 'text'), ('term', 'Payment term', 'text'),
                    ('date', 'Date', 'date'), ('due', 'Due date', 'date'), ('days', 'Overdue (days)', 'number'), ('currency', 'Currency', 'text'),
                    ('open', 'Open', 'number'), ('open_base', f'Open ({S.base_currency()})', 'number'), ('discount', 'Early-payment discount', 'number'), ('pay_by', 'Pay by', 'date')]
            return (cols, rows, {'no_totals': ('days', 'open'), 'filters': ['partner', 'currency'],
                                 'notes': [f'The instalments of the payment terms due up to {on:%d/%m/%Y} (from {run.date_from:%d/%m/%Y} the early-payment discounts still to take). '
                                           + ('Use it as the payment run: pay what is due and take the discounts by their date.' if not sale else
                                              'Use it to collect: what each customer owes by its due date.')]})
        return fn

    def party_statement(sale):   # v1.79.3 open items only, with the post-dated cheques held under them
        def fn(run):
            pdc, fc = opts(run)
            only = fc == 'only'
            rows = []
            on = run.date_to
            pdc_word = 'PDC received' if sale else 'PDC issued'
            hm = ho_mode(run)
            groups = S.open_items_by_head_office(S.open_items(on, sale, branch=br(run), include_pdc=pdc, in_currency=only), hm)
            for g in groups:
                start = len(rows)
                gc = g['currency']
                who, trn = pname(g['partner'], gc if only else None), getattr(g['partner'], 'tax_id', '') or ''

                def item(r):
                    rows.append({'partner': who, 'trn': trn, 'branch': r.get('branch', ''), 'section': 'Open items', 'type': r['type'], 'number': r['number'],
                                 'date': r['date'], 'due': r['due'], 'days': r['days'] or None, 'reference': r['reference'], 'currency': r['currency'],
                                 'amount_currency': f(r['open_currency']), 'outstanding': f(r['open_currency'] if only else r['open']), '_url': page + r['url']})

                def cheque(r):
                    rows.append({'partner': who, 'trn': trn, 'branch': r.get('branch', ''), 'section': pdc_word, 'type': f'Cheque {r["cheque_no"]}'.strip(),
                                 'number': r['number'], 'date': r['date'], 'due': r['cheque_date'],
                                 'reference': ' · '.join(x for x in (r['bank'], f'against {r["against"]}', r.get('paid_by') and f'paid by {r["paid_by"]}') if x),
                                 '_bank': r['bank'] or '', '_against': r['against'] + (f' – paid by {r["paid_by"]}' if r.get('paid_by') else ''),
                                 'currency': r['currency'], 'amount_currency': f(r['amount_currency']), 'pdc': f(r['amount_currency'] if only else r['amount']),
                                 '_url': page + r['url']})
                if hm == 'branch_wise' and g.get('branches'):   # v1.79.6 a section per branch with its subtotal
                    for b in g['branches']:
                        for r in b['items']:
                            item(r)
                        for r in b['pdc']:
                            cheque(r)
                        rows.append({'partner': who, 'trn': trn, 'branch': b['branch'], 'section': 'Branch total', 'type': 'Branch total', 'date': on,
                                     '_out': f(b['outstanding']), '_pdct': f(b['pdc_total']),
                                     'reference': f'{b["branch"]}: outstanding {b["outstanding"]:,.2f}' + (f' − {pdc_word} {b["pdc_total"]:,.2f}' if b['pdc'] else ''),
                                     'currency': gc, 'net': f(b['net'])})
                else:
                    for r in g['items']:
                        item(r)
                    for r in g['pdc']:
                        cheque(r)
                rows.append({'partner': who, 'trn': trn, 'section': 'Balance', 'type': 'Net balance after PDC' if g['pdc'] else 'Balance due', 'date': on,
                             'reference': (f'Outstanding {g["outstanding"]:,.2f} − {pdc_word} {g["pdc_total"]:,.2f} = {g["net"]:,.2f}' if g['pdc']
                                           else f'Outstanding {g["outstanding"]:,.2f}') + (f' {gc}' if only else ''),
                             'currency': gc, 'net': f(g['net'])})
                tag(rows, start, g)
            cur = 'currency' if only else S.base_currency()
            cols = [('partner', 'Customer' if sale else 'Supplier', 'text'), ('trn', 'TRN', 'text')] + ([('branch', 'Branch', 'text')] if hm != 'each' else []) + [
                    ('section', 'Section', 'text'), ('type', 'Document', 'text'),
                    ('number', 'Number', 'text'), ('date', 'Date', 'date'), ('due', 'Due / cheque date' if pdc else 'Due date', 'date'),
                    ('days', 'Overdue (days)', 'number'), ('reference', 'Reference', 'text')]
            if fc in ('show', 'only'):
                cols.append(('currency', 'Currency', 'text'))
            if fc == 'show':
                cols.append(('amount_currency', 'Open in currency', 'number'))
            cols.append(('outstanding', f'Outstanding ({cur})', 'number'))
            if pdc:
                cols.append(('pdc', f'{pdc_word} ({cur})', 'number'))
            cols.append(('net', f'Net balance ({cur})', 'number'))
            return (cols, rows,
                    {'no_totals': ('days', 'amount_currency') + (('outstanding', 'pdc', 'net') if only else ()) + (('net',) if hm == 'branch_wise' else ()),
                     'filters': ['partner'] + (['branch'] if hm != 'each' else []) + ['section', 'currency'],
                     'options': options(pdc, fc, sale) + [ho_option(hm, sale)],
                     'notes': [opt_note(pdc, fc, sale), ho_note(hm, sale),
                               f'Statement of account at {on:%d/%m/%Y} (the end date of the period): only what is still open – '
                               f'{"invoices and credit notes" if sale else "bills and debit notes"} not yet settled and '
                               f'{"receipts" if sale else "payments"} on account.' + (
                                   f' Outstanding is before the post-dated cheques: a cheque held on the date is listed under "{pdc_word}" with its number, '
                                   f'date, bank and the documents it pays; the last line of each {"customer" if sale else "supplier"} is the net balance after the cheques.'
                                   if pdc else '') + ' Click a line to open the document.']})
        return fn

    # ---------------------------------------------------------------- v1.79.3 period-wise, comparative, budget by month, ratios
    group_label = dict(__import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS)
    PL_TOTALS = (('revenue', 'Revenue'), ('gross', 'Gross profit'), ('operating', 'Operating profit'), ('before_tax', 'Profit before tax'), ('net', 'Net profit'))

    def start_of(run):
        """from date of a period report – the start of the year of the to date when the period has no start"""
        return run.date_from if run.date_from and run.date_from.year > 1900 else run.date_to.replace(month=1, day=1)

    def pl_monthly(run):
        d0, d1 = start_of(run), run.date_to
        months = _months(d0, d1)
        accts, tots = {}, {k: {} for k, _ in PL_TOTALS}
        for ms, me in months:
            p = S.profit_and_loss(ms, me, branch=br(run))
            key = _mkey(ms)
            for r in p['rows']:
                a = accts.setdefault(r['id'], {'section': group_label.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'], 'total': 0.0,
                                               '_url': f'{page}r/account/{r["id"]}', '_order': (r['type'] != 'income', r['code'])})
                a[key] = f(r['amount'])
                a['total'] += f(r['amount'])
            for k, _ in PL_TOTALS:
                tots[k][key] = f(p[k])
        rows = sorted(accts.values(), key=lambda a: a.pop('_order'))
        for k, lbl in PL_TOTALS:
            rows.append({'section': 'Total', 'code': '', 'account': lbl, **tots[k], 'total': round(sum(tots[k].values()), 2)})
        for r in rows:
            r['total'] = round(r['total'], 2)
        cols = [(_mkey(ms), ms.strftime('%b %Y'), 'number') for ms, _ in months]
        notes = [f'{len(months)} month(s), {months[0][0]:%d/%m/%Y} – {months[-1][1]:%d/%m/%Y}. The Total column equals Profit and loss for the same period.']
        if _months(d0, d1, cap=None) != months:
            notes.append(f'Only the first {len(months)} months are shown – choose a shorter period for the rest.')
        return ([('section', 'Section', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text')] + cols + [('total', 'Total', 'number')], rows,
                {'no_totals': tuple(c[0] for c in cols) + ('total',), 'notes': notes, 'filters': ['section']})

    def pl_compare(run):
        d0, d1 = start_of(run), run.date_to
        p0, p1 = _year_back(d0), _year_back(d1)
        cur, prev = S.profit_and_loss(d0, d1, branch=br(run)), S.profit_and_loss(p0, p1, branch=br(run))
        accts = {}
        for which, p in (('current', cur), ('previous', prev)):
            for r in p['rows']:
                a = accts.setdefault(r['id'], {'section': group_label.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'], 'current': 0.0,
                                               'previous': 0.0, '_url': f'{page}r/account/{r["id"]}', '_order': (r['type'] != 'income', r['code'])})
                a[which] = f(r['amount'])
        rows = sorted(accts.values(), key=lambda a: a.pop('_order'))
        rows += [{'section': 'Total', 'code': '', 'account': lbl, 'current': f(cur[k]), 'previous': f(prev[k])} for k, lbl in PL_TOTALS]
        for r in rows:
            _change(r)
        return ([('section', 'Section', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'),
                 ('current', f'{d0:%d/%m/%Y} – {d1:%d/%m/%Y}', 'number'), ('previous', f'{p0:%d/%m/%Y} – {p1:%d/%m/%Y}', 'number'),
                 ('change', 'Change', 'number'), ('change_pct', 'Change %', 'number')], rows,
                {'no_totals': ('current', 'previous', 'change', 'change_pct'), 'filters': ['section'],
                 'notes': ['The same period one year earlier. Change % is against last year (blank when last year was zero).']})

    # ---------------------------------------------------------------- v1.79.5 dimensions and account groups
    def dim_names(field):
        """labels of a dimension's values: cost centre 'code name', branch name; None = lines without it"""
        if field == 'cost_centre_id':
            from .models import CostCentre
            return {c.pk: (c.code, f'{c.code} {c.name}') for c in CostCentre.objects.all()}, 'No cost centre'
        from django.apps import apps
        B = apps.get_model('OrganisationManager', 'brnch_mstr')
        return {b.pk: (str(b.branch_name or b.pk), str(b.branch_name or b.pk)) for b in B.objects.all()}, 'No branch'

    def split_scope(run, field):
        """(kw for the ledger lines, the dimension values allowed or None = all incl. lines without it)"""
        if field == 'cost_centre_id':
            return {'branch': br(run)}, None
        b = getattr(run, 'branches', None)
        # v1.105.3 an empty list: no branch (not every branch); v1.106.13 (QA 12, B12-10) "No branch" (0) is the lines without a branch (None) –
        # before, P&L against last year by branch was empty under "No branch" and the branches did not add up to the company
        return {}, ({None if x == 0 else x for x in b} if b is not None else None)

    def pl_variance_table(run, field=None):
        """this year against last year: a column for each month, quarter and half year of the financial year and the year;
        four lines per account and profit line – per value of a dimension (cost centre / branch) when field is given"""
        d0, d1 = start_of(run), run.date_to
        months = _months(d0, d1, cap=12)
        mk = [_mkey(ms) for ms, _ in months]
        from .models import FiscalYear
        fy = FiscalYear.objects.filter(start__lte=d0, end__gte=d0).first()
        anchor = fy.start if fy else d0.replace(month=1, day=1)   # quarters and halves of the financial year
        idx = [((ms.year - anchor.year) * 12 + ms.month - anchor.month) % 12 for ms, _ in months]
        buckets = []
        for size, pre in ((3, 'q'), (6, 'h')):
            seen = {}
            for k, i in zip(mk, idx):
                seen.setdefault(f'{pre}{i // size + 1}', []).append(k)
            buckets += list(seen.items())
        buckets.append(('year', mk))
        if field:
            kw, allowed = split_scope(run, field)
            names, none_label = dim_names(field)
        lines = {}   # (dimension, key) → {'section', 'code', 'account', '_url', '_order', 'current': {col: v}, 'previous': {col: v}}
        for col, (ms, me) in zip(mk, months):
            for which, (a, b) in (('current', (ms, me)), ('previous', (_year_back(ms), _year_back(me)))):
                parts = _pl_split(S, a, b, field, **kw) if field else {None: S.profit_and_loss(a, b, branch=br(run))}
                for g, p in parts.items():
                    if field and allowed is not None and g not in allowed:
                        continue
                    go = (1, '') if g is None else (0, names.get(g, (str(g),))[0])
                    for r in p['rows']:
                        x = lines.setdefault((g, r['id']), {'section': group_label.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'], 'dim': g,
                                                            '_url': f'{page}r/account/{r["id"]}', '_order': (go, 0, r['type'] != 'income', r['code']),
                                                            'current': {}, 'previous': {}})
                        x[which][col] = f(r['amount'])
                    for i, (k, lbl) in enumerate(PL_TOTALS):
                        x = lines.setdefault((g, k), {'section': 'Total', 'code': '', 'account': lbl, 'dim': g, '_order': (go, 1, i, ''), 'current': {}, 'previous': {}})
                        x[which][col] = f(p[k])
        rows = []
        allcols = mk + [b for b, _ in buckets]
        for x in sorted(lines.values(), key=lambda x: x['_order']):
            cur, prev = x['current'], x['previous']
            for b, cols in buckets:
                cur[b] = round(sum(cur.get(c, 0) for c in cols), 2)
                prev[b] = round(sum(prev.get(c, 0) for c in cols), 2)
            base = {'section': x['section'], 'code': x['code'], 'account': x['account'], **({'_url': x['_url']} if '_url' in x else {})}
            if field:
                base = {'dimension': none_label if x['dim'] is None else names.get(x['dim'], (0, str(x['dim'])))[1], **base}
            var = {c: round(cur.get(c, 0) - prev.get(c, 0), 2) for c in allcols}
            pct = {c: (round(var[c] / abs(prev.get(c, 0)) * 100, 1) if prev.get(c) else None) for c in allcols}
            rows += [{**base, 'measure': 'This year', **{c: cur.get(c, 0) for c in allcols}},
                     {**base, 'measure': 'Last year', **{c: prev.get(c, 0) for c in allcols}},
                     {**base, 'measure': 'Variance', **var},
                     {**base, 'measure': 'Variance %', **pct}]
        def span(cols):
            a, b = months[mk.index(cols[0])][0], months[mk.index(cols[-1])][1]
            return f'{a:%b}' if cols[0] == cols[-1] else f'{a:%b}–{b:%b}'
        qcols = [(b, f'{b.upper()} {span(c)}', 'number') for b, c in buckets if b != 'year']
        dim_col = [('dimension', 'Cost centre' if field == 'cost_centre_id' else 'Branch', 'text')] if field else []
        cols = (dim_col + [('section', 'Section', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'), ('measure', 'Line', 'text')]
                + [(k, f'{ms:%b %Y}', 'number') for k, (ms, _) in zip(mk, months)] + qcols + [('year', 'Year' if len(mk) == 12 else 'Period total', 'number')])
        notes = [f'This year {months[0][0]:%d/%m/%Y} – {months[-1][1]:%d/%m/%Y} against the same days one year earlier. '
                 'Four lines per account: this year, last year, variance (this year − last year) and variance % (against last year; blank when last year was zero).',
                 f'Quarters and halves of the financial year (starting {anchor:%d %B}); a quarter or half only partly in the period holds its months in the period. '
                 'Filter Line to Variance to see only the variances.']
        if field:
            notes.append(f'One block per {"cost centre" if field == "cost_centre_id" else "branch"} of the posting lines; "{none_label}" holds the lines without one. '
                         'The blocks add up to the company figures.')
        if _months(d0, d1, cap=None) != months:
            notes.append('Only the first 12 months of the period are shown – choose one year.')
        if field == 'branch_id' and allowed is not None:
            notes.append('Only the branches chosen (or that you may see) are shown.')
        elif br(run):
            notes.append('A branch is chosen: the postings of that branch.')
        filters = (['dimension'] if field else []) + ['measure', 'section', 'account']
        return (cols, rows, {'no_totals': tuple(c[0] for c in cols if c[2] == 'number'), 'notes': notes, 'filters': filters})

    def pl_variance(run):
        return pl_variance_table(run)

    def pl_variance_cc(run):
        return pl_variance_table(run, 'cost_centre_id')

    def pl_variance_branch(run):
        return pl_variance_table(run, 'branch_id')

    def pl_by(field):
        def report(run):
            """Profit and loss with a column for each cost centre / branch, the lines without one and the total"""
            d0, d1 = start_of(run), run.date_to
            kw, allowed = split_scope(run, field)
            names, none_label = dim_names(field)
            parts = {g: p for g, p in _pl_split(S, d0, d1, field, **kw).items() if allowed is None or g in allowed}
            order = sorted(parts, key=lambda g: (1, '') if g is None else (0, names.get(g, (str(g),))[0]))
            key = lambda g: 'd_none' if g is None else f'd_{g}'
            accts, tots = {}, {k: {} for k, _ in PL_TOTALS}
            for g in order:
                p = parts[g]
                for r in p['rows']:
                    x = accts.setdefault(r['id'], {'section': group_label.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'],
                                                   '_url': f'{page}r/account/{r["id"]}', '_order': (r['type'] != 'income', r['code'])})
                    x[key(g)] = f(r['amount'])
                for k, _ in PL_TOTALS:
                    tots[k][key(g)] = f(p[k])
            rows = sorted(accts.values(), key=lambda x: x.pop('_order'))
            rows += [{'section': 'Total', 'code': '', 'account': lbl, **tots[k]} for k, lbl in PL_TOTALS]
            for r in rows:
                for g in order:
                    r.setdefault(key(g), 0.0)
                r['total'] = round(sum(r[key(g)] for g in order), 2)
            cols = [(key(g), none_label if g is None else names.get(g, (0, str(g)))[1], 'number') for g in order]
            what = 'cost centre' if field == 'cost_centre_id' else 'branch'
            notes = [f'{d0:%d/%m/%Y} – {d1:%d/%m/%Y}: a column for each {what} of the posting lines, "{none_label}" for the lines without one, and the total. '
                     + ('The total equals Profit and loss.' if allowed is None else 'Only the branches chosen (or that you may see) are shown; the total is theirs.')]
            if field == 'cost_centre_id' and br(run):
                notes.append('A branch is chosen: the postings of that branch, by cost centre.')
            return ([('section', 'Section', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text')] + cols + [('total', 'Total', 'number')], rows,
                    {'no_totals': tuple(c[0] for c in cols) + ('total',), 'notes': notes, 'filters': ['section']})
        return report

    def tb_group(run):
        rows = []
        order = {g: i for i, (g, _) in enumerate(__import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS)}
        for r in S.trial_balance(run.date_from, run.date_to, branch=br(run)):
            rows.append({'type': r['type'].title(), 'group': group_label.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'],
                         'opening': f(r['opening']), 'debit': f(r['debit']), 'credit': f(r['credit']), 'closing': f(r['closing']),
                         '_order': (order.get(r['group'], 99), r['code'] or 'zz'), **({'_url': f'{page}r/account/{r["id"]}'} if r['id'] else {})})
        rows.sort(key=lambda x: x.pop('_order'))
        return ([('type', 'Type', 'text'), ('group', 'Account group', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'), ('opening', 'Opening', 'number'),
                 ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number'), ('closing', 'Closing', 'number')], rows,
                {'filters': ['type', 'group'], 'tree': ['type', 'group'],
                 'notes': ['A tree: Type › Account group › account, with the count and subtotals on each level – open a group to see its accounts. Debit balances '
                           'positive, credit balances negative; the closing column totals zero when the books balance.']})

    def pl_tree(run):
        """v1.79.6 Profit and loss as a tree: Income / Expenses › account group › account"""
        p = S.profit_and_loss(run.date_from, run.date_to, branch=br(run))
        order = {g: i for i, (g, _) in enumerate(__import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS)}
        rows = []
        for r in sorted(p['rows'], key=lambda r: (r['type'] != 'income', order.get(r['group'], 99), r['code'])):
            amt = f(r['amount'])
            rows.append({'part': 'Income' if r['type'] == 'income' else 'Expenses', 'group': group_label.get(r['group'], r['group']), 'code': r['code'],
                         'account': r['name'], 'amount': amt, 'effect': amt if r['type'] == 'income' else -amt, '_url': f'{page}r/account/{r["id"]}'})
        return ([('part', 'Part', 'text'), ('group', 'Account group', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'),
                 ('amount', 'Amount', 'number'), ('effect', 'Effect on profit', 'number')], rows,
                {'no_totals': ('amount',), 'tree': ['part', 'group'], 'filters': ['part', 'group'],
                 'notes': [f'A tree: Income / Expenses › account group › account with subtotals – open a group to see its accounts. Effect on profit: income +, '
                           f'expenses −; its total is the net profit ({f(p["net"]):,.2f}), as in Profit and loss. Gross profit {f(p["gross"]):,.2f}, '
                           f'operating profit {f(p["operating"]):,.2f}.'] + ([BRANCH_NOTE] if br(run) else [])})

    def bs_tree(run):
        """v1.79.6 Balance sheet as a tree: Assets / Liabilities / Equity › account group › account"""
        b = S.balance_sheet(run.date_to, branch=br(run))
        order = {g: i for i, (g, _) in enumerate(__import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS)}
        side = {'asset': (0, 'Assets'), 'liability': (1, 'Liabilities'), 'equity': (2, 'Equity')}
        rows = []
        for r in sorted(b['rows'], key=lambda r: (side[r['type']][0], order.get(r['group'], 99), r['code'] or 'zz')):
            rows.append({'side': side[r['type']][1], 'group': group_label.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'],
                         'amount': f(r['amount']), **({'_url': f'{page}r/account/{r["id"]}'} if r['id'] else {})})
        return ([('side', 'Side', 'text'), ('group', 'Account group', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'),
                 ('amount', f'{run.date_to:%d/%m/%Y}', 'number')], rows,
                {'no_totals': ('amount',), 'tree': ['side', 'group'], 'filters': ['side', 'group'],
                 'notes': [f'A tree at {run.date_to:%d/%m/%Y}: Assets / Liabilities / Equity › account group › account with subtotals – open a group to see its accounts. '
                           f'Assets {f(b["assets"]):,.2f}; liabilities {f(b["liabilities"]):,.2f}; equity {f(b["equity"]):,.2f}; '
                           f'assets − liabilities − equity {f(b["difference"]):,.2f} (0 when the books balance).'] + ([BRANCH_NOTE] if br(run) else [])})

    def tb_group_summary(run):
        groups = __import__('ZeoLedger.models', fromlist=['GROUPS']).GROUPS
        agg = {}
        for r in S.trial_balance(run.date_from, run.date_to, branch=br(run)):
            x = agg.setdefault(r['group'], {'type': r['type'].title(), 'group': group_label.get(r['group'], r['group']), 'accounts': 0,
                                            'opening': Decimal(0), 'debit': Decimal(0), 'credit': Decimal(0), 'closing': Decimal(0)})
            x['accounts'] += 1
            for k in ('opening', 'debit', 'credit', 'closing'):
                x[k] += r[k]
        rows = [{**agg[g], **{k: f(agg[g][k]) for k in ('opening', 'debit', 'credit', 'closing')}} for g, _ in groups if g in agg]
        return ([('type', 'Type', 'text'), ('group', 'Account group', 'text'), ('accounts', 'Accounts', 'number'), ('opening', 'Opening', 'number'),
                 ('debit', 'Debit', 'number'), ('credit', 'Credit', 'number'), ('closing', 'Closing', 'number')], rows,
                {'filters': ['type'], 'notes': ['One line per account group: the sum of its accounts in the trial balance. The closing column totals zero when the books balance.']})

    def bs_compare(run):
        d1 = run.date_to
        p1 = _year_back(d1)
        cur, prev = S.balance_sheet(d1, branch=br(run)), S.balance_sheet(p1, branch=br(run))
        accts = {}
        for which, b in (('current', cur), ('previous', prev)):
            for r in b['rows']:
                k = r['id'] or ('unclosed', r['name'])
                a = accts.setdefault(k, {'side': r['type'].title(), 'section': group_label.get(r['group'], r['group']), 'code': r['code'], 'account': r['name'],
                                         'current': 0.0, 'previous': 0.0, '_order': ({'asset': 0, 'liability': 1, 'equity': 2}[r['type']], r['code'] or 'zz')})
                if r['id']:
                    a['_url'] = f'{page}r/account/{r["id"]}'
                a[which] = f(r['amount'])
        rows = sorted(accts.values(), key=lambda a: a.pop('_order'))
        rows += [{'side': 'Total', 'section': '', 'code': '', 'account': k.title(), 'current': f(cur[k]), 'previous': f(prev[k])} for k in ('assets', 'liabilities', 'equity')]
        for r in rows:
            _change(r)
        return ([('side', 'Side', 'text'), ('section', 'Section', 'text'), ('code', 'Code', 'text'), ('account', 'Account', 'text'),
                 ('current', f'{d1:%d/%m/%Y}', 'number'), ('previous', f'{p1:%d/%m/%Y}', 'number'), ('change', 'Change', 'number'), ('change_pct', 'Change %', 'number')], rows,
                {'no_totals': ('current', 'previous', 'change', 'change_pct'), 'filters': ['side', 'section'],
                 'notes': [f'At {d1:%d/%m/%Y} and one year earlier. Assets − liabilities − equity: {cur["difference"]:,.2f} and {prev["difference"]:,.2f} (0 when the books balance).']
                 + ([BRANCH_NOTE] if br(run) else [])})

    def budget_monthly(run):
        d0, d1 = start_of(run), run.date_to
        branch = br(run)
        rows = []
        for b in Budget.objects.select_related('account', 'cost_centre', 'cost_centre__branch', 'year').prefetch_related('year__periods'):
            if not (b.year.start <= d1 and b.year.end >= d0) or not _budget_in_branch(b, branch):
                continue
            months = [Decimal(str(x or 0)) for x in (b.amounts or [])] + [Decimal(0)] * 12
            for i, p in enumerate(sorted(b.year.periods.all(), key=lambda x: x.number)):
                if p.end < d0 or p.start > d1:
                    continue
                plan = months[i]
                a = S.lines(p.start, p.end, cost_centre=b.cost_centre_id).filter(account=b.account).aggregate(d=Sum('debit'), c=Sum('credit'))
                act = Decimal((a['d'] or 0) - (a['c'] or 0))
                if b.account.type == 'income':
                    act = -act
                rows.append({'month': p.start.strftime('%Y-%m'), 'account': str(b.account), 'cost_centre': str(b.cost_centre or ''),
                             'branch': str(getattr(b.cost_centre, 'branch', '') or ''), 'budget': f(plan), 'actual': f(act), 'variance': f(act - plan),
                             'used': round(float(act) / float(plan) * 100, 1) if plan else None, '_url': f'{page}r/account/{b.account_id}'})
        rows.sort(key=lambda r: (r['account'], r['cost_centre'], r['month']))
        notes = ['One row per budget line and month: budget, actual from the posted books, variance and % used. Filter by month, account, cost centre or branch.']
        if branch:
            notes.append('A branch is chosen: the budgets of the cost centres of that branch (company-wide budgets without a cost centre are left out).')
        return ([('month', 'Month', 'text'), ('account', 'Account', 'text'), ('cost_centre', 'Cost centre', 'text'), ('branch', 'Branch', 'text'),
                 ('budget', 'Budget', 'number'), ('actual', 'Actual', 'number'), ('variance', 'Variance', 'number'), ('used', '% used', 'number')], rows,
                {'no_totals': ('used',), 'filters': ['month', 'account', 'cost_centre', 'branch'], 'notes': notes})

    def ratios(run):
        d0, d1 = start_of(run), run.date_to
        cur = _ratio_values(S, d0, d1, br(run))
        prev = _ratio_values(S, _year_back(d0), _year_back(d1), br(run))
        rows = [{'category': cat, 'ratio': name, 'current': cur[key], 'previous': prev[key], 'unit': unit, 'formula': formula}
                for cat, key, name, unit, formula in RATIOS]
        return ([('category', 'Group', 'text'), ('ratio', 'Ratio', 'text'), ('current', f'{d0:%d/%m/%Y} – {d1:%d/%m/%Y}', 'number'),
                 ('previous', 'Same period last year', 'number'), ('unit', 'Unit', 'text'), ('formula', 'How it is worked out', 'text')], rows,
                {'no_totals': ('current', 'previous'), 'filters': ['category'],
                 'notes': [f'Profit and loss figures for the period ({cur["days"]} days); balance sheet figures at the end of the period, averages of the start and the end '
                           'for returns, turnover and days. Blank when a figure needed is zero.'] + ([BRANCH_NOTE] if br(run) else [])})

    # ---------------------------------------------------------------- v1.83.1 (#148, #149) reports by hierarchy and by dimension
    from . import dims as DM
    from .models import DimensionType, Hierarchy

    def qp(run):
        return getattr(getattr(run, 'request', None), 'query_params', {}) or {}

    def dim_options(q, with_by=True):
        tps = DM.types()
        opts = []
        if with_by:
            opts.append({'key': 'by', 'label': 'Columns by', 'value': q.get('by') or '',
                         'choices': [{'value': '', 'label': 'No columns (total only)'}] + [{'value': t.code, 'label': t.name} for t in tps]})
            bt = DM.type_of(q.get('by')) if q.get('by') else None
            if bt is not None:
                names = DM.level_names(bt)
                opts.append({'key': 'by_level', 'label': 'At level', 'value': str(q.get('by_level') or 1),
                             'choices': [{'value': str(i + 1), 'label': n} for i, n in enumerate(names)]})
        opts.append({'key': 'dim', 'label': 'Only lines of', 'value': q.get('dim') or '',
                     'choices': [{'value': '', 'label': 'All'}] + [{'value': f'{v.type.code}:{v.code}', 'label': f'{v.type.name}: {v.code} {v.name}'}
                                                                  for v in __import__('ZeoLedger.models', fromlist=['DimensionValue']).DimensionValue.objects
                                                                  .filter(type__is_active=True).select_related('type').order_by('type__slot', 'code')]})
        return opts

    def parse_dim(q):
        by = DM.type_of(q.get('by')) if q.get('by') else None
        lvl = int(q.get('by_level') or 1) if str(q.get('by_level') or '1').isdigit() else 1
        where = {}
        if q.get('dim') and ':' in str(q.get('dim')):
            tc, vc = str(q.get('dim')).split(':', 1)
            t = DM.type_of(tc)
            v = DM.find_value(t, vc) if t else None
            if v is not None:
                where[t] = v
        cols, of = DM.column_values(by, lvl) if by else ([], {})
        return by, lvl, where, cols, of

    def colkey(v):
        return f'c_{v.pk}'

    def hierarchy_report(run):
        q = qp(run)
        hs = list(Hierarchy.objects.filter(is_active=True))
        if not hs:
            return [('line', 'Line', 'text')], [], {'notes': ['Make a reporting hierarchy first: Accounting › Setup › Reporting hierarchies.']}
        h = next((x for x in hs if x.code == q.get('hierarchy')), hs[0])
        kind = q.get('statement') if q.get('statement') in ('pl', 'bs', 'tb') else 'pl'
        nodes, kids, depth = DM.tree(h)
        maxd = max(depth.values() or [1])
        level = int(q.get('level')) if str(q.get('level') or '').isdigit() else maxd
        show_acc = str(q.get('accounts') or '') in ('1', 'yes', 'true')
        by, lvl, where, cols, of = parse_dim(q)
        figs = DM.figures(run.date_from, run.date_to, kind, by=by, where=where, branch=br(run))
        m, twice = DM.mapping(h)
        accs = {a.pk: a for a in GLAccount.objects.all()}
        # raw Dr − Cr per node (all descendants) and per column
        raw = defaultdict(lambda: defaultdict(lambda: Decimal(0)))
        acc_raw = defaultdict(lambda: defaultdict(lambda: Decimal(0)))
        parent = {n.pk: n.parent_id for n in nodes}
        unm = defaultdict(lambda: Decimal(0))
        for (aid, vid), amt in figs.items():
            if not amt:
                continue
            ck = of.get(vid) if by else None
            leaf = m.get(aid)
            if leaf is None:
                unm[ck] += amt
                unm['_t'] += amt
                continue
            acc_raw[aid][ck] += amt
            acc_raw[aid]['_t'] += amt
            k = leaf.pk
            while k is not None:
                raw[k][ck] += amt
                raw[k]['_t'] += amt
                k = parent.get(k)
        ccols = [(colkey(v), f'{v.code} {v.name}', 'number') for v in cols]

        def row_of(label, lv, rawd, sign, url=''):
            r = {'line': label, 'level': lv}
            for v in cols:
                r[colkey(v)] = f(sign * rawd.get(v.pk, 0))
            r['total'] = f(sign * rawd.get('_t', 0))
            if url:
                r['_url'] = url
            return r
        rows = []

        def walk(n):
            dpt = depth.get(n.pk, 1)
            if dpt > level:
                return
            sign = -1 if n.reverse_sign else 1
            rows.append(row_of(('    ' * (dpt - 1)) + f'{n.code} {n.name}', dpt, raw.get(n.pk, {}), sign))
            if show_acc and (not kids[n.pk]) and dpt <= level:
                for aid in sorted([a for a, nd in m.items() if nd.pk == n.pk and acc_raw.get(a)], key=lambda a: accs[a].code):
                    rows.append(row_of(('    ' * dpt) + str(accs[aid]), dpt + 1, acc_raw[aid], sign, f'{page}r/account/{aid}'))
            for c in kids[n.pk]:
                walk(c)
        for r_ in kids[None]:
            walk(r_)
        notes = [f'{h} – {dict((("pl", "profit and loss: movement of the period"), ("bs", "balance sheet: balances at the end date"), ("tb", "trial balance: closing balances")))[kind]}. '
                 'Every line is the sum of the accounts under it (a line marked "credit positive" shows credit balances as positive).']
        if unm.get('_t'):
            rows.append(row_of('Not in the hierarchy', 1, unm, 1))
            notes.append(f'Accounts with figures that are in no line of the hierarchy: {f(unm["_t"]):,.2f} – see "Check the mapping" on the hierarchy.')
        if twice:
            notes.append(f'{len(twice)} account(s) are in two lines; counted in the first only.')
        if where:
            notes.append('Only the lines of ' + ', '.join(f'{t.name} {v}' for t, v in where.items()) + ' (and the values under it).')
        opts = [{'key': 'hierarchy', 'label': 'Hierarchy', 'value': h.code, 'choices': [{'value': x.code, 'label': str(x)} for x in hs]},
                {'key': 'statement', 'label': 'Figures', 'value': kind, 'choices': [{'value': 'pl', 'label': 'Profit and loss (period)'},
                                                                                     {'value': 'bs', 'label': 'Balance sheet (at the end date)'},
                                                                                     {'value': 'tb', 'label': 'Trial balance (closing)'}]},
                {'key': 'level', 'label': 'Down to level', 'value': str(level), 'choices': [{'value': str(i), 'label': f'Level {i}'} for i in range(1, maxd + 1)]},
                {'key': 'accounts', 'label': 'Accounts', 'value': 'yes' if show_acc else 'no', 'choices': [{'value': 'no', 'label': 'Lines only'}, {'value': 'yes', 'label': 'With the accounts'}]}]
        opts += dim_options(q)
        return ([('line', 'Line', 'text'), ('level', 'Level', 'number')] + ccols + [('total', 'Total', 'number')], rows,
                {'no_totals': tuple(['level', 'total'] + [c[0] for c in ccols]), 'options': opts, 'notes': notes})

    def pl_by_dimension(run):
        q = qp(run)
        by, lvl, where, cols, of = parse_dim(q)
        figs = DM.figures(run.date_from, run.date_to, 'pl', by=by, where=where, branch=br(run))
        accs = {a.pk: a for a in GLAccount.objects.filter(type__in=('income', 'expense'))}
        per = defaultdict(lambda: defaultdict(lambda: Decimal(0)))
        tot = {'income': defaultdict(lambda: Decimal(0)), 'expense': defaultdict(lambda: Decimal(0))}
        for (aid, vid), amt in figs.items():
            a = accs.get(aid)
            if a is None or not amt:
                continue
            ck = of.get(vid) if by else None
            sign = -1 if a.type == 'income' else 1
            per[aid][ck] += sign * amt
            per[aid]['_t'] += sign * amt
            tot[a.type][ck] += sign * amt
            tot[a.type]['_t'] += sign * amt
        ccols = [(colkey(v), f'{v.code} {v.name}', 'number') for v in cols]
        none_col = bool(by) and any(per[a].get(None) for a in per)
        if none_col:
            ccols.append(('c_none', f'No {by.name.lower()}', 'number'))

        def row(section, label, d_, url=''):
            r = {'section': section, 'account': label}
            for v in cols:
                r[colkey(v)] = f(d_.get(v.pk, 0))
            if none_col:
                r['c_none'] = f(d_.get(None, 0))
            r['total'] = f(d_.get('_t', 0))
            if url:
                r['_url'] = url
            return r
        rows = []
        for typ, sec in (('income', 'Income'), ('expense', 'Expenses')):
            for aid in sorted([a for a in per if accs[a].type == typ], key=lambda a: accs[a].code):
                rows.append(row(sec, str(accs[aid]), per[aid], f'{page}r/account/{aid}'))
            rows.append(row(sec, f'Total {sec.lower()}', tot[typ]))
        net = defaultdict(lambda: Decimal(0))
        for k in set(tot['income']) | set(tot['expense']):
            net[k] = tot['income'][k] - tot['expense'][k]
        rows.append(row('Result', 'Net profit', net))
        notes = ['Income and expenses of the period' + (f' by {by.name} at level "{DM.level_names(by)[lvl - 1] if lvl - 1 < len(DM.level_names(by)) else lvl}"' if by else '') +
                 '. A column adds up the values under it; the total column is the sum of the columns.']
        if where:
            notes.append('Only the lines of ' + ', '.join(f'{t.name} {v}' for t, v in where.items()) + ' (and the values under it).')
        return ([('section', 'Section', 'text'), ('account', 'Account', 'text')] + ccols + [('total', 'Total', 'number')], rows,
                {'no_totals': tuple(['total'] + [c[0] for c in ccols]), 'options': dim_options(q), 'notes': notes, 'filters': ['section']})

    def tb_audit(run):
        """v1.83.1 part 2 the trial balance at the year end before and after the audit adjustments of period 13"""
        from django.db.models import Sum as _Sum
        b = br(run)
        on = run.date_to
        qs = S.lines(None, on, branch=b)
        y = S.fiscal_year_seen(on)   # v1.107.10 nothing saved
        pre = {r['account']: r for r in qs.filter(entry__audit_period=False).values('account').annotate(d=_Sum('debit'), c=_Sum('credit'))}
        adj = {r['account']: r for r in qs.filter(entry__audit_period=True).values('account').annotate(d=_Sum('debit'), c=_Sum('credit'))}
        rows = []
        for acc in GLAccount.objects.filter(is_heading=False).order_by('code'):
            p_, a_ = pre.get(acc.pk) or {}, adj.get(acc.pk) or {}
            before = S.r2((p_.get('d') or 0) - (p_.get('c') or 0))
            if acc.type in ('income', 'expense') and y:   # income and expenses: this year only
                o = qs.filter(account=acc, date__lt=y.start).aggregate(d=_Sum('debit'), c=_Sum('credit'))
                before = S.r2(before - ((o['d'] or 0) - (o['c'] or 0)))
            ad, ac = S.r2(a_.get('d') or 0), S.r2(a_.get('c') or 0)
            if before or ad or ac:
                rows.append({'code': acc.code, 'account': acc.name, 'type': acc.type, 'before': f(before), 'adj_debit': f(ad), 'adj_credit': f(ac),
                             'after': f(before + ad - ac), '_url': f'{page}r/account/{acc.pk}'})
        n = Entry_.objects.filter(audit_period=True, status='posted', date__lte=on).count()
        return ([('code', 'Code', 'text'), ('account', 'Account', 'text'), ('type', 'Type', 'text'), ('before', 'Before audit adjustments', 'number'),
                 ('adj_debit', 'Audit adjustments – debit', 'number'), ('adj_credit', 'Audit adjustments – credit', 'number'), ('after', 'After audit adjustments', 'number')],
                rows, {'notes': [f'Balances at {on:%d/%m/%Y}: before and after the {n} audit adjustment(s) of period 13. Both columns total zero when the books balance.'],
                       'filters': ['type']})

    def equity(run):
        """v1.83.1 part 2 statement of changes in equity"""
        from . import closing as CL
        cols, rows = CL.changes_in_equity(run.date_from, run.date_to, br(run))
        out = []
        for label, per, pl in rows:
            r = {'line': label}
            tot = Decimal(0)
            for a in cols:
                r[f'c_{a.pk}'] = f(per.get(a.pk))
                tot += per.get(a.pk) or 0
            r['pl'] = f(pl)
            r['total'] = f(tot + pl)
            out.append(r)
        bs = S.balance_sheet(run.date_to, branch=br(run))
        cur = S.base_currency()   # the currency in the heading: an account such as "Share capital" is money, not a %
        return ([('line', 'Line', 'text')] + [(f'c_{a.pk}', f'{a.code} {a.name} ({cur})', 'number') for a in cols] +
                [('pl', f'Profit not yet closed ({cur})', 'number'), ('total', f'Total equity ({cur})', 'number')], out,
                {'no_totals': tuple(['total', 'pl'] + [f'c_{a.pk}' for a in cols]),
                 'notes': [f'Equity from {run.date_from:%d/%m/%Y} to {run.date_to:%d/%m/%Y}. The closing total equals the equity of the balance sheet '
                           f'({bs["equity"]:,.2f}).']})

    def budget_control(run):
        """v1.83.1.3 budget against actual against commitments, per budget line of a version (another version to compare)"""
        from . import group as G
        from .models import BudgetVersion
        q = qp(run)
        vs = list(BudgetVersion.objects.select_related('year'))
        if not vs:
            return [('account', 'Account', 'text')], [], {'notes': ['Make a budget version first: Accounting › Setup › Budget versions.']}
        v = next((x for x in vs if x.code == q.get('version')), None) or next((x for x in vs if x.control), vs[0])
        cmp_ = next((x for x in vs if x.code == q.get('compare') and x.pk != v.pk), None)
        y = v.year
        d0, d1 = max(run.date_from, y.start), min(run.date_to, y.end)
        months = range(G.month_index(y, d0), G.month_index(y, d1) + 1) if d0 <= d1 else range(0)
        cur = S.base_currency()

        def part(bl):
            am = [Decimal(str(x or 0)) for x in (bl.amounts or [])]
            return S.r2(sum((am[i] for i in months if i < len(am)), Decimal(0)))   # v1.105.1 a line without every month's amount
        other = {}
        if cmp_:
            for bl in cmp_.lines.select_related('account'):
                other[(bl.account_id, bl.dims_text)] = part(bl)
        rows = []
        for bl in v.lines.select_related('account', 'version__year'):
            b = part(bl)
            a = G.actual(bl, d0, d1)
            c = G.commitments(bl, d1)
            avail = S.r2(b - a - c)
            r = {'account': f'{bl.account.code} {bl.account.name}', 'dims': bl.dims_text, 'budget': f(b), 'actual': f(a), 'committed': f(c),
                 'available': f(avail), 'used': f(S.r2((a + c) / b * 100)) if b else 0.0}
            if cmp_:
                r['compare'] = f(other.get((bl.account_id, bl.dims_text), Decimal(0)))
            rows.append(r)
        cols = [('account', 'Account', 'text'), ('dims', 'Dimensions', 'text'), ('budget', f'Budget {v.code} ({cur})', 'number')]
        if cmp_:
            cols.append(('compare', f'Budget {cmp_.code} ({cur})', 'number'))
        cols += [('actual', f'Actual ({cur})', 'number'), ('committed', f'Committed – open purchase orders ({cur})', 'number'),
                 ('available', f'Available ({cur})', 'number'), ('used', 'Used %', 'number')]
        opts = [{'key': 'version', 'label': 'Version', 'choices': [{'value': x.code, 'label': str(x)} for x in vs], 'value': v.code},
                {'key': 'compare', 'label': 'Compare with', 'choices': [{'value': '', 'label': '–'}] + [{'value': x.code, 'label': str(x)} for x in vs if x.pk != v.pk],
                 'value': cmp_.code if cmp_ else ''}]
        return cols, rows, {'options': opts, 'no_totals': ('used',),
                            'notes': [f'{v} for {d0:%d/%m/%Y}–{d1:%d/%m/%Y}: the budget of those months, the posted actual (a level total takes the values under it) '
                                      f'and the open purchase orders not yet billed. Available = budget − actual − committed.']}

    def asset_tie(run):
        """v1.83.1.3 the fixed asset register against the general ledger"""
        from . import group as G
        rows = [{'account': r['account'], 'what': r['what'], 'register': f(r['register']), 'gl': f(r['gl']), 'difference': f(r['difference'])}
                for r in G.register_tie(run.date_to)]
        bad = [r for r in rows if abs(r['difference']) >= 0.005]
        cur = S.base_currency()
        return ([('account', 'Account', 'text'), ('what', 'What', 'text'), ('register', f'Asset register ({cur})', 'number'), ('gl', f'General ledger ({cur})', 'number'),
                 ('difference', f'Difference ({cur})', 'number')], rows,
                {'no_totals': ('register', 'gl'),
                 'notes': [f'At {run.date_to:%d/%m/%Y}: ' + ('the register equals the general ledger.' if not bad else f'{len(bad)} account(s) differ – '
                           'look for assets or journals posted outside Asset Management.')]})

    def ic_bal(run):
        """v1.83.1.3 inter-company balances seen from both companies"""
        from . import group as G
        cur = S.base_currency()
        rows = []
        fo = lambda v: None if v is None else f(v)   # v1.105.1 their side not read (not their user / not on the server): blank, not 0
        for r in G.ic_balances(run.date_to, user=getattr(getattr(run, 'request', None), 'user', None)):   # v1.105.1 the other side: its users only
            rows.append({'company': r['company'], 'due_from': f(r['due_from']), 'due_to': f(r['due_to']), 'net_here': f(r['net_here']),
                         'their_currency': r.get('their_currency', ''), 'net_there': fo(r.get('net_there')), 'net_there_ours': fo(r.get('net_there_ours')),
                         'difference': fo(r.get('difference')), 'problem': r.get('problem', '')})
        return ([('company', 'Company', 'text'), ('due_from', f'Due from it ({cur})', 'number'), ('due_to', f'Due to it ({cur})', 'number'),
                 ('net_here', f'Net here ({cur})', 'number'), ('their_currency', 'Their currency', 'text'), ('net_there', 'Net in their books', 'number'),
                 ('net_there_ours', f'Net in their books ({cur})', 'number'), ('difference', f'Difference ({cur})', 'number'), ('problem', 'Problem', 'text')],
                rows, {'no_totals': ('net_there', 'net_there_ours', 'difference'),
                       'notes': [f'At {run.date_to:%d/%m/%Y}. A difference is a charge posted on one side only, or the rounding of the exchange rate.']})

    def consolidation(run):
        """v1.83.1.3 consolidated trial balance of a group"""
        from . import group as G
        from .models import ConsGroup
        q = qp(run)
        gs = list(ConsGroup.objects.filter(is_active=True))
        if not gs:
            return [('code', 'Code', 'text')], [], {'notes': ['Make a consolidation group first: Accounting › Setup › Consolidation groups.']}
        g = next((x for x in gs if x.code == q.get('group')), gs[0])
        # v1.106.1 the currency of this run (empty: the group's) and how equity is translated
        gc = str(q.get('currency') or g.currency or 'AED').upper()[:3]
        eqm = q.get('equity') if q.get('equity') in ('historical', 'closing') else (getattr(g, 'equity_rates', '') or 'historical')
        try:
            cols, rows, notes, cta, icd = G.consolidate(g, run.date_from, run.date_to, getattr(getattr(run, 'request', None), 'user', None), currency=gc, equity=eqm)
        except S.LedgerError as ex:
            return [('code', 'Code', 'text')], [], {'notes': [ex.message]}
        out = []
        for r in rows:
            x = {'code': r['code'], 'name': r['name'], 'type': r['type'], 'total': f(r['total']), 'elim': f(r['elim']), 'cons': f(r['cons'])}
            for sc, *_ in cols:
                x['c_' + sc] = f(r['vals'].get(sc))
            out.append(x)
        ccols = [('c_' + sc, f'{label} ({gc})', 'number') for sc, label, *_ in cols]
        curs = []
        for c_ in [g.currency, gc, S.base_currency()] + [x[2] for x in cols] + ['AED', 'USD', 'EUR', 'GBP', 'SAR', 'QAR', 'OMR', 'KWD', 'BHD', 'INR']:
            if c_ and c_ not in curs:
                curs.append(c_)
        return ([('code', 'Group account', 'text'), ('name', 'Name', 'text'), ('type', 'Type', 'text')] + ccols +
                [('total', f'Total ({gc})', 'number'), ('elim', f'Eliminations ({gc})', 'number'), ('cons', f'Consolidated ({gc})', 'number')], out,
                {'options': [{'key': 'group', 'label': 'Group', 'choices': [{'value': x.code, 'label': str(x)} for x in gs], 'value': g.code},
                             {'key': 'currency', 'label': 'Consolidate in', 'value': gc,   # v1.106.1
                              'choices': [{'value': c_, 'label': c_ + (' (group currency)' if c_ == g.currency else '')} for c_ in curs]},
                             {'key': 'equity', 'label': 'Equity at', 'value': eqm,
                              'choices': [{'value': 'historical', 'label': 'Historical rates'}, {'value': 'closing', 'label': 'Closing rate'}]}],
                 'notes': [f'{g} in {gc}: balance sheet at {run.date_to:%d/%m/%Y}, income and expenses {run.date_from:%d/%m/%Y}–{run.date_to:%d/%m/%Y}, '
                           f'debit positive. Translation reserve {cta:,.2f}; inter-company difference {icd:,.2f}. Every column totals 0.'] + notes,
                 'filters': ['type']})

    def tb_book(run):
        """v1.83.1.4 the trial balance of the IFRS book and of the local book side by side"""
        from . import ifrs as IF
        a, b = IF.book_tb(run.date_to, 'ifrs'), IF.book_tb(run.date_to, 'local')
        rows = []
        for code in sorted(set(a) | set(b)):
            nm, typ = (a.get(code) or b.get(code))[:2]
            x, y = (a.get(code) or (0, 0, Decimal(0)))[2], (b.get(code) or (0, 0, Decimal(0)))[2]
            rows.append({'code': code, 'account': nm, 'type': typ, 'ifrs': f(x), 'local': f(y), 'difference': f(x - y)})
        cur = S.base_currency()
        n = Entry_.objects.filter(status='posted').exclude(book='').count()
        return ([('code', 'Code', 'text'), ('account', 'Account', 'text'), ('type', 'Type', 'text'), ('ifrs', f'IFRS book ({cur})', 'number'),
                 ('local', f'Local book ({cur})', 'number'), ('difference', f'Difference ({cur})', 'number')], rows,
                {'notes': [f'Balances at {run.date_to:%d/%m/%Y}. Entries for every book are in both; entries for one book only ({n}) make the difference. '
                           'Each book totals 0.'], 'filters': ['type']})

    def confirmations(run):
        """v1.83.1.4 balance confirmations for the auditors"""
        from . import ifrs as IF
        q = qp(run)
        sale = str(q.get('side') or 'customers') != 'suppliers'
        rows = [{'partner': str(x['partner']), 'currency': x['currency'], 'balance': f(x['balance']), 'items': x['items'], 'text': x['text'], 'text_ar': x['text_ar']}
                for x in IF.confirmations(run.date_to, sale, branch=br(run))]
        return ([('partner', 'Partner', 'text'), ('currency', 'Currency', 'text'), ('balance', 'Balance', 'number'), ('items', 'Open items', 'number'),
                 ('text', 'Confirmation (English)', 'text'), ('text_ar', 'Confirmation (Arabic)', 'text')], rows,
                {'options': [{'key': 'side', 'label': 'Partners', 'value': 'customers' if sale else 'suppliers',
                              'choices': [{'value': 'customers', 'label': 'Customers'}, {'value': 'suppliers', 'label': 'Suppliers'}]}],
                 'no_totals': ('items',),
                 'notes': [f'Balances at {run.date_to:%d/%m/%Y} from the open items (equal to the control account). Export or e-mail the letters to the partners.']})

    def statements_pack(run):
        """v1.83.1.4 the statements on a reporting hierarchy with note numbers, this year and last year"""
        from .models import Hierarchy
        hs = list(Hierarchy.objects.filter(is_active=True))
        if not hs:
            return [('line', 'Line', 'text')], [], {'notes': ['Make a reporting hierarchy first: Accounting › Setup › Reporting hierarchies.']}
        q = qp(run)
        h = next((x for x in hs if x.code == q.get('hierarchy')), hs[0])
        nodes, kids, depth = DM.tree(h)
        mp, _twice = DM.mapping(h)
        d1 = run.date_to
        y = S.fiscal_year_of(d1, make=False)
        d0 = y.start if y else run.date_from
        p0, p1 = _year_back(d0), _year_back(d1)
        rows = []
        for stmt, kind in (('Statement of profit or loss', 'pl'), ('Statement of financial position', 'bs')):
            cur_f = DM.figures(d0, d1, kind)
            pri_f = DM.figures(p0, p1, kind)
            raw_c, raw_p = defaultdict(lambda: Decimal(0)), defaultdict(lambda: Decimal(0))
            for (aid, _), amt in cur_f.items():
                if aid in mp:
                    raw_c[mp[aid].pk] += amt
            for (aid, _), amt in pri_f.items():
                if aid in mp:
                    raw_p[mp[aid].pk] += amt

            def tot(n, raw):
                return raw.get(n.pk, Decimal(0)) + sum((tot(k, raw) for k in kids.get(n.pk, [])), Decimal(0))
            got = False
            for n in nodes:
                c, pr = tot(n, raw_c), tot(n, raw_p)
                if not c and not pr:
                    continue
                if not got:
                    rows.append({'statement': stmt, 'line': stmt, 'note': '', 'this_year': None, 'last_year': None})
                    got = True
                sign = -1 if n.reverse_sign else 1
                rows.append({'statement': stmt, 'line': '    ' * (depth[n.pk] - 1) + n.name, 'note': n.note or '', 'this_year': f(c * sign), 'last_year': f(pr * sign)})
        cur = S.base_currency()
        return ([('statement', 'Financial statement', 'text'), ('line', 'Line', 'text'), ('note', 'Note', 'text'), ('this_year', f'{d1:%d/%m/%Y} ({cur})', 'number'),
                 ('last_year', f'{p1:%d/%m/%Y} ({cur})', 'number')], rows,
                {'no_totals': ('this_year', 'last_year'),
                 'options': [{'key': 'hierarchy', 'label': 'Hierarchy', 'value': h.code, 'choices': [{'value': x.code, 'label': str(x)} for x in hs]}],
                 'notes': [f'{h}: profit or loss for {d0:%d/%m/%Y}–{d1:%d/%m/%Y} and the financial position at {d1:%d/%m/%Y}, with last year. '
                           'Note numbers come from the hierarchy lines.'], 'filters': ['statement']})

    def lease_maturity(run):
        """v1.83.1.4 lease liabilities: current and non-current, and the undiscounted payments by year (maturity analysis)"""
        from . import ifrs as IF
        from .models import Lease
        rows = []
        for l in Lease.objects.exclude(status='draft'):
            sp = IF.lease_split(l, run.date_to)
            sch = [r for r in IF.lease_schedule(l) if r['month'] > run.date_to]
            y1 = sum((r['payment'] for r in sch if r['month'] <= S.add_months(run.date_to, 12)), Decimal(0))
            y5 = sum((r['payment'] for r in sch if S.add_months(run.date_to, 12) < r['month'] <= S.add_months(run.date_to, 60)), Decimal(0))
            later = sum((r['payment'] for r in sch if r['month'] > S.add_months(run.date_to, 60)), Decimal(0))
            rows.append({'lease': f'{l.number} {l.name}', 'liability': f(sp['liability']), 'current': f(sp['current']), 'non_current': f(sp['non_current']),
                         'y1': f(y1), 'y5': f(y5), 'later': f(later)})
        cur = S.base_currency()
        return ([('lease', 'Lease', 'text'), ('liability', f'Liability ({cur})', 'number'), ('current', f'Current ({cur})', 'number'),
                 ('non_current', f'Non-current ({cur})', 'number'), ('y1', f'Payments within 1 year ({cur})', 'number'),
                 ('y5', f'Payments 1–5 years ({cur})', 'number'), ('later', f'Payments after 5 years ({cur})', 'number')], rows,
                {'notes': [f'At {run.date_to:%d/%m/%Y}. Current = the principal of the payments of the next 12 months; the payments are undiscounted.']})

    # ------------------------------------------------------------------ v1.83.2.1 bank and cash
    def bank_ok(run, j):
        """v1.105.3 a bank / cash account of the branches chosen (or that the user may see), or one without a branch (shared)"""
        ids = S.branch_ids(br(run))
        if ids is not None and getattr(run, 'branch_strict', False):   # v1.106.9 (F4) branches picked: the accounts of those branches
            return (j.branch_id or 0) in ids                            # (an account without a branch under "No branch")
        return ids is None or not j.branch_id or j.branch_id in ids

    def _bank_opt(q, run=None):
        from .models import Journal as J_
        js = [x for x in J_.objects.filter(kind__in=('bank', 'cash'), is_active=True).exclude(account__isnull=True).order_by('code') if run is None or bank_ok(run, x)]
        j = next((x for x in js if x.code == q.get('bank')), js[0] if js else None)
        return j, js, [{'key': 'bank', 'label': 'Bank / cash account', 'value': j.code if j else '', 'choices': [{'value': x.code, 'label': str(x)} for x in js]}]

    def banking_home(run):
        from . import banking as BK
        from .models import BankLine as BL_, BankStatement as BS_
        cur = S.base_currency()
        rows = []
        for x in BK.position(run.date_to):
            j = x['journal']
            if not bank_ok(run, j):
                continue
            last = BS_.objects.filter(journal=j).order_by('-date', '-id').first()
            rec = BK.reconcile_at(j, run.date_to)
            rows.append({'account': str(j), 'kind': j.get_account_kind_display() if j.account_kind else j.get_kind_display(), 'book': f(x['balance']),
                         'statement': d_(last.date) if last else '', 'bank': f(rec['bank']) if rec['bank'] is not None else None,
                         'difference': f(rec['difference']) if rec['difference'] is not None else None,
                         'to_sort': str(BL_.objects.filter(statement__journal=j, matched=False).count()), 'locked': d_(j.recon_locked),
                         '_url': f'{page}r/journal/{j.pk}'})
        return ([('account', 'Bank / cash account', 'text'), ('kind', 'Kind', 'text'), ('book', f'Book balance ({cur})', 'number'), ('statement', 'Last statement', 'text'),
                 ('bank', 'Bank balance', 'number'), ('difference', 'Difference', 'number'), ('to_sort', 'Lines to sort', 'text'), ('locked', 'Reconciled up to', 'text')], rows,
                {'notes': [f'At {run.date_to:%d/%m/%Y}. Bank balance from the statements read; the difference must be 0 when every line is sorted.'],
                 'no_totals': ('bank', 'difference')})

    def d_(x):
        return x.strftime('%d/%m/%Y') if x else ''

    def bank_book(run):
        from .models import EntryLine as EL_
        j, js, opts = _bank_opt(qp(run), run)
        if j is None:
            return [('date', 'Date', 'text')], [], {'notes': ['Add a bank or cash account first.']}
        bal = S.balance(j.account, run.date_from - timedelta(days=1))
        rows = [{'date': d_(run.date_from), 'entry': '', 'description': 'Opening balance', 'partner': '', 'money_in': None, 'money_out': None, 'balance': f(bal), 'bank': ''}]
        for ln in EL_.objects.filter(posted=True, account=j.account, date__gte=run.date_from, date__lte=run.date_to).select_related('entry', 'partner', 'bank_line').order_by('date', 'id'):
            bal += ln.debit - ln.credit
            rows.append({'date': d_(ln.date), 'entry': ln.entry.number, 'description': ln.description or ln.entry.narration, 'partner': str(ln.partner) if ln.partner_id else '',
                         'money_in': f(ln.debit) or None, 'money_out': f(ln.credit) or None, 'balance': f(bal),
                         'bank': d_(ln.bank_line.date) if ln.bank_line_id else '', '_url': f'{page}r/entry/{ln.entry_id}'})
        return ([('date', 'Date', 'text'), ('entry', 'Entry', 'text'), ('description', 'Description', 'text'), ('partner', 'Partner', 'text'), ('money_in', 'Money in', 'number'),
                 ('money_out', 'Money out', 'number'), ('balance', 'Balance', 'number'), ('bank', 'On the bank statement', 'text')], rows,
                {'options': opts, 'no_totals': ('balance',), 'notes': [f'{j}: every movement of the account with the running balance.']})

    def bank_rec(run):
        from . import banking as BK
        j, js, opts = _bank_opt(qp(run), run)
        if j is None:
            return [('line', 'Line', 'text')], [], {'notes': ['Add a bank account first.']}
        r = BK.reconcile_at(j, run.date_to)
        if r['bank'] is None:
            return [('line', 'Line', 'text')], [], {'options': opts, 'notes': [f'{j} has no bank statement yet.']}
        rows = [{'line': 'Balance in the books', 'detail': '', 'amount': f(r['book'])}]
        for ln in r['outstanding_lines']:
            if ln.debit:
                rows.append({'line': 'Less: received, not yet on the bank', 'detail': f'{d_(ln.date)} {ln.entry.number} {ln.description}', 'amount': -f(ln.debit)})
        for ln in r['outstanding_lines']:
            if ln.credit:
                rows.append({'line': 'Add: paid, not yet on the bank (unpresented)', 'detail': f'{d_(ln.date)} {ln.entry.number} {ln.description}', 'amount': f(ln.credit)})
        for bl in r['unentered_lines']:
            rows.append({'line': 'Add: on the bank, not yet in the books', 'detail': f'{d_(bl.date)} {bl.description}', 'amount': f(bl.amount)})
        if r['opening_gap']:
            rows.append({'line': 'Less: book balance before the first statement not equal to its opening', 'detail': '', 'amount': -f(r['opening_gap'])})
        rows += [{'line': 'Balance on the bank statement', 'detail': '', 'amount': f(r['bank'])}, {'line': 'Difference', 'detail': '', 'amount': f(r['difference'])}]
        return ([('line', 'Line', 'text'), ('detail', 'Detail', 'text'), ('amount', 'Amount', 'number')], rows,
                {'options': opts, 'no_totals': ('amount',), 'notes': [f'{j} at {run.date_to:%d/%m/%Y}. The difference must be 0.']})

    def cheque_register(run):
        from .models import ChequeBook as CB_, Payment as P_
        rows = []
        for b in CB_.objects.select_related('journal').order_by('journal__code', 'first_no'):
            pays = {p.cheque_no: p for p in P_.objects.filter(cheque_book=b).select_related('partner')}
            for n in range(b.first_no, min(b.last_no, (b.next_no or b.first_no) - 1) + 1):
                no = str(n).zfill(b.digits)
                p = pays.get(no)
                if p and not (run.date_from <= (p.cheque_date or p.date) <= run.date_to):
                    continue
                st = 'Cancelled' if no in (b.voided or []) else (p.get_status_display() if p else 'Not used')
                rows.append({'bank': b.journal.code, 'cheque': no, 'date': d_(p.cheque_date or p.date) if p else '', 'payee': str(p.partner or p.reference) if p else '',
                             'amount': f(p.amount) if p else None, 'status': st, 'printed': 'Yes' if p and p.printed_at else '',
                             '_url': f'{page}r/payment/{p.pk}' if p else ''})
        return ([('bank', 'Bank', 'text'), ('cheque', 'Cheque', 'text'), ('date', 'Cheque date', 'text'), ('payee', 'Payee', 'text'), ('amount', 'Amount', 'number'),
                 ('status', 'Status', 'text'), ('printed', 'Printed', 'text')], rows,
                {'filters': ['bank', 'status'], 'notes': ['Every leaf of the cheque books used so far: paid, held as a post-dated cheque, cleared, returned or cancelled.']})

    def pdc_register(run):
        from .models import Payment as P_
        q = qp(run)
        side = q.get('side') or 'received'
        qs = P_.objects.filter(method='cheque', kind='receipt' if side == 'received' else 'payment', cheque_date__gt=F('date'),
                               cheque_date__gte=run.date_from, cheque_date__lte=run.date_to).select_related('partner', 'journal', 'deposit').order_by('cheque_date')
        rows = [{'cheque_date': d_(p.cheque_date), 'partner': str(p.partner), 'cheque': p.cheque_no, 'drawn_on': p.cheque_bank, 'bank': p.journal.code, 'receipt': p.number,
                 'amount': f(p.amount), 'status': p.get_status_display(), 'slip': p.deposit.number if p.deposit_id else '', '_url': f'{page}r/payment/{p.pk}'} for p in qs]
        return ([('cheque_date', 'Cheque date', 'text'), ('partner', 'Customer' if side == 'received' else 'Supplier', 'text'), ('cheque', 'Cheque', 'text'),
                 ('drawn_on', 'Drawn on', 'text'), ('bank', 'Bank account', 'text'), ('receipt', 'Voucher', 'text'), ('amount', 'Amount', 'number'), ('status', 'Status', 'text'),
                 ('slip', 'Deposit slip', 'text')], rows,
                {'options': [{'key': 'side', 'label': 'Cheques', 'value': side, 'choices': [{'value': 'received', 'label': 'Received'}, {'value': 'issued', 'label': 'Issued'}]}],
                 'filters': ['status', 'bank'], 'notes': [f'Post-dated cheques dated {run.date_from:%d/%m/%Y}–{run.date_to:%d/%m/%Y} by maturity.']})

    def bounced(run):
        from .models import Payment as P_
        qs = P_.objects.filter(status='bounced', date__lte=run.date_to).select_related('partner', 'replaced_by').order_by('-cheque_date')
        rows = [{'partner': str(p.partner), 'cheque': p.cheque_no, 'cheque_date': d_(p.cheque_date), 'amount': f(p.amount), 'charges': f(p.bounce_charges),
                 'replaced': (p.replaced_by.cheque_no + ' ' + p.replaced_by.get_status_display()) if p.replaced_by_id else 'Not yet', '_url': f'{page}r/payment/{p.pk}'} for p in qs]
        return ([('partner', 'Partner', 'text'), ('cheque', 'Cheque', 'text'), ('cheque_date', 'Cheque date', 'text'), ('amount', 'Amount', 'number'),
                 ('charges', 'Charges', 'number'), ('replaced', 'Replacement', 'text')], rows, {'notes': ['Returned cheques with their charges and replacements.']})

    def cash_position(run):
        from . import banking as BK
        cur = S.base_currency()
        rows = [{'account': str(x['journal']), 'balance': f(x['balance']), 'overdraft': f(x['overdraft']), 'available': f(x['available']), 'pdc_in': f(x['pdc_in']),
                 'pdc_out': f(x['pdc_out']), 'after': f(x['after'])} for x in BK.position(run.date_to) if bank_ok(run, x['journal'])]
        return ([('account', 'Bank / cash account', 'text'), ('balance', f'Balance ({cur})', 'number'), ('overdraft', 'Overdraft limit', 'number'),
                 ('available', 'Available', 'number'), ('pdc_in', 'Cheques received due in 7 days', 'number'), ('pdc_out', 'Cheques issued due in 7 days', 'number'),
                 ('after', 'Balance after 7 days', 'number')], rows, {'notes': [f'Daily cash position at {run.date_to:%d/%m/%Y}.']})

    # ------------------------------------------------------------------ v1.83.2.2 treasury
    def loan_maturity(run):
        from . import treasury as TR
        from .models import Loan as Ln_
        cur = S.base_currency()
        on = run.date_to
        rows = []
        for ln in Ln_.objects.exclude(status='draft').select_related('partner'):
            fut = [x for x in ln.schedule if date.fromisoformat(x['date']) > on]
            b = lambda a, z: sum((Decimal(x['principal']) for x in fut if S.add_months(on, a) < date.fromisoformat(x['date']) <= S.add_months(on, z)), Decimal(0))   # noqa: E731
            i = lambda a, z: sum((Decimal(x['interest']) for x in fut if S.add_months(on, a) < date.fromisoformat(x['date']) <= S.add_months(on, z)), Decimal(0))   # noqa: E731
            sp = TR.split(ln, on)
            rows.append({'loan': f'{ln.number} {ln.name}', 'direction': ln.get_direction_display(), 'outstanding': f(sp['outstanding']), 'current': f(sp['current']),
                         'non_current': f(sp['non_current']), 'y1': f(b(0, 12)), 'y5': f(b(12, 60)), 'later': f(b(60, 1200)), 'interest': f(i(0, 1200)),
                         '_url': f'{page}r/loan/{ln.pk}'})
        return ([('loan', 'Loan', 'text'), ('direction', 'Kind', 'text'), ('outstanding', f'Outstanding ({cur})', 'number'), ('current', 'Current', 'number'),
                 ('non_current', 'Non-current', 'number'), ('y1', 'Principal within 1 year', 'number'), ('y5', 'Principal 1–5 years', 'number'),
                 ('later', 'Principal after 5 years', 'number'), ('interest', 'Interest still to pay', 'number')], rows,
                {'notes': [f'At {on:%d/%m/%Y}: the principal by when it is due (undiscounted) and the interest of the schedules.']})

    def loan_tie(run):
        from . import treasury as TR
        rows = [{'account': str(x['account']), 'schedules': f(x['schedules']), 'gl': f(x['gl']), 'difference': f(x['difference'])} for x in TR.gl_tie(run.date_to)]
        return ([('account', 'Loan account', 'text'), ('schedules', 'Outstanding by the schedules', 'number'), ('gl', 'General ledger', 'number'),
                 ('difference', 'Difference', 'number')], rows,
                {'notes': [f'At {run.date_to:%d/%m/%Y} (loans taken negative, as in the ledger). The difference is 0 when every instalment due is posted.']})

    def deposits_rep(run):
        from . import treasury as TR
        from .models import FixedDeposit as FD_
        rows = [{'deposit': f'{x.number} {x.reference}', 'bank': str(x.journal), 'principal': f(x.principal), 'rate': float(x.rate), 'start': d_(x.start),
                 'maturity': d_(x.maturity), 'interest': f(TR.fd_interest(x, x.start, x.maturity)), 'accrued': f(x.accrued), 'status': x.get_status_display(),
                 '_url': f'{page}r/deposit_fd/{x.pk}'} for x in FD_.objects.exclude(status='draft').select_related('journal')]
        return ([('deposit', 'Deposit', 'text'), ('bank', 'Bank', 'text'), ('principal', 'Principal', 'number'), ('rate', 'Rate %', 'number'), ('start', 'Start', 'text'),
                 ('maturity', 'Maturity', 'text'), ('interest', 'Interest at maturity', 'number'), ('accrued', 'Accrued', 'number'), ('status', 'Status', 'text')], rows,
                {'no_totals': ('rate',), 'notes': ['Fixed deposits with the interest at maturity and accrued so far.']})

    def facilities_rep(run):
        from . import treasury as TR
        from .models import Facility as F_
        rows = []
        for x in F_.objects.filter(is_active=True).select_related('bank'):
            u = TR.facility_use(x, run.date_to)
            rows.append({'facility': str(x), 'bank': str(x.bank or ''), 'limit': f(x.limit), 'loans': f(u['loans']), 'lclg': f(u['lclg']), 'overdraft': f(u['overdraft']),
                         'available': f(u['available']), 'expiry': d_(x.expiry), '_url': f'{page}r/facility/{x.pk}'})
        return ([('facility', 'Facility', 'text'), ('bank', 'Bank', 'text'), ('limit', 'Limit', 'number'), ('loans', 'Loans', 'number'), ('lclg', 'LC and LG', 'number'),
                 ('overdraft', 'Overdraft used', 'number'), ('available', 'Available', 'number'), ('expiry', 'Renewal', 'text')], rows,
                {'notes': [f'Bank limits used at {run.date_to:%d/%m/%Y}.']})

    def lclg_rep(run):
        from .models import LcLg as X_
        rows = [{'number': x.number, 'kind': x.get_kind_display(), 'purpose': x.get_purpose_display() if x.purpose else '', 'beneficiary': str(x.partner or ''),
                 'amount': f(x.amount), 'currency': x.currency or S.base_currency(), 'issued': d_(x.issued), 'expiry': d_(x.expiry), 'status': x.get_status_display(),
                 '_url': f'{page}r/lclg/{x.pk}'} for x in X_.objects.exclude(status='draft').select_related('partner')]
        return ([('number', 'Number', 'text'), ('kind', 'Kind', 'text'), ('purpose', 'Purpose', 'text'), ('beneficiary', 'Beneficiary', 'text'), ('amount', 'Amount', 'number'),
                 ('currency', 'Currency', 'text'), ('issued', 'Issued', 'text'), ('expiry', 'Expiry', 'text'), ('status', 'Status', 'text')], rows,
                {'filters': ['kind', 'status'], 'notes': ['Letters of credit and guarantee by expiry.']})

    # ------------------------------------------------------------------ v1.94.0 (#227) escrow statement, (#228) card spend, (#229) late fees
    def escrow_rep(run):
        from . import escrow as ES
        rows = []
        for j in ES.escrow_accounts():
            x = ES.statement(j, run.date_from, run.date_to)
            rows.append({'account': str(j), 'kind': j.get_account_kind_display(), 'escrow_ref': x['escrow_ref'], 'project': x['project'], 'opening': f(x['opening']),
                         'collected': f(x['collected']), 'deposited': f(x['deposited']), 'released': f(x['released']), 'other_out': f(x['other_out']),
                         'closing': f(x['closing']), 'not_deposited': f(x['not_deposited']), '_url': f'{page}r/journal/{j.pk}'})
        return ([('account', 'Escrow / trust account', 'text'), ('kind', 'Kind', 'text'), ('escrow_ref', 'Escrow number', 'text'), ('project', 'Property project', 'text'),
                 ('opening', 'Opening', 'number'), ('collected', 'Collected from buyers (Property)', 'number'), ('deposited', 'Paid in', 'number'),
                 ('released', 'Released (milestones)', 'number'), ('other_out', 'Other money out', 'number'), ('closing', 'Closing', 'number'),
                 ('not_deposited', 'Collected, not yet in escrow', 'number')], rows,
                {'notes': ['Escrow and trust accounts: what buyers of the linked ZEO Property project paid, what reached the escrow account, and the milestone '
                           'releases. "Other money out" should be 0 – escrow money leaves only by an approved release. "Collected, not yet in escrow" '
                           'counts from the start.']})

    def card_spend_rep(run):
        from . import escrow as ES
        rows = [{'card': x['card'], 'month': x['month'], 'account': x['account'], 'holder': x['holder'], 'amount': f(x['amount']),
                 '_url': f'{page}r/journal/{x["journal_id"]}'} for x in ES.card_spend(run.date_from, run.date_to)]
        return ([('card', 'Card', 'text'), ('month', 'Month', 'text'), ('holder', 'Card holder / employee', 'text'), ('account', 'Spent on (account)', 'text'),
                 ('amount', 'Amount (without VAT)', 'number')], rows,
                {'filters': ['card', 'holder', 'month'], 'notes': ['Company card spending by card, month, account and person: the employee dimension of the line, '
                                                                  'else the holder of the card.']})

    def late_fees_rep(run):
        from . import latefees as LF
        st = S.settings()
        rows = [{'invoice': x['doc'].number, 'customer': str(x['doc'].partner), 'due': x['doc'].due_date.strftime('%d/%m/%Y'), 'overdue_days': x['overdue_days'],
                 'balance': f(x['doc'].balance), 'last': x['last'].strftime('%d/%m/%Y') if x['last'] else '', 'days': x['days'], 'fee': f(x['fee']),
                 '_url': f'{page}r/doc/{x["doc"].pk}'} for x in LF.overdue(run.date_to)]
        return ([('invoice', 'Invoice', 'text'), ('customer', 'Customer', 'text'), ('due', 'Due', 'text'), ('overdue_days', 'Days overdue', 'number'),
                 ('balance', 'Open', 'number'), ('last', 'Last charged', 'text'), ('days', 'Days to charge', 'number'), ('fee', 'Late fee', 'number')], rows,
                {'no_totals': ('overdue_days', 'days'),
                 'notes': [f'Late fees at {run.date_to:%d/%m/%Y}: {st.late_fee_rate}% a month from {st.late_fee_grace} days after the due date'
                           + (f', at least {st.late_fee_min:,.2f}' if st.late_fee_min else '') + '. Select the invoices and use "Charge late fees".'
                           if st.late_fee_rate else 'Set the late fee rate in the Accounting set-up first.']})

    # ------------------------------------------------------------------ v1.83.2.3 cash forecast
    def cash_forecast(run):
        from . import forecast as FC
        q = qp(run)
        gran = q.get('granularity') if q.get('granularity') in ('day', 'week', 'month') else 'week'
        scen = q.get('scenario') if q.get('scenario') in ('firm', 'likely', 'all') else 'likely'
        n = int(q.get('periods')) if str(q.get('periods') or '').isdigit() else (13 if gran == 'week' else 14 if gran == 'day' else 6)
        by = q.get('by') == 'account'
        res = FC.run(run.date_to, gran, min(n, 60), scen)
        cur = S.base_currency()
        src = res['accounts'] if by else res['periods']
        rows = [{'period': f'{t["start"]:%d/%m}–{t["end"]:%d/%m/%Y}', 'account': t.get('account', ''), 'opening': f(t['opening']), 'receipts': f(t['receipts']),
                 'payments': f(t['payments']), 'closing': f(t['closing'])} for t in src]
        cols = [('period', 'Period', 'text')] + ([('account', 'Bank / cash account', 'text')] if by else []) + [
            ('opening', f'Opening ({cur})', 'number'), ('receipts', 'Receipts', 'number'), ('payments', 'Payments', 'number'), ('closing', f'Closing ({cur})', 'number')]
        return (cols, rows, {'no_totals': ('opening', 'closing'),
                             'options': [{'key': 'granularity', 'label': 'Periods', 'value': gran, 'choices': [{'value': 'day', 'label': 'Days'}, {'value': 'week', 'label': 'Weeks'},
                                                                                                                {'value': 'month', 'label': 'Months'}]},
                                         {'key': 'scenario', 'label': 'Scenario', 'value': scen, 'choices': [{'value': 'firm', 'label': 'Firm only'},
                                                                                                           {'value': 'likely', 'label': 'Firm and likely'},
                                                                                                           {'value': 'all', 'label': 'Everything (also possible)'}]},
                                         {'key': 'by', 'label': 'Show', 'value': 'account' if by else 'total', 'choices': [{'value': 'total', 'label': 'All accounts together'},
                                                                                                                        {'value': 'account', 'label': 'Each bank / cash account'}]}],
                             'filters': ['account'] if by else [],
                             'notes': [f'From the book balance at {run.date_to:%d/%m/%Y}: closing = opening + receipts − payments in each period. '
                                       'Dates on weekends and public holidays move to the next working day.']})

    def cash_forecast_items(run):
        from . import forecast as FC
        q = qp(run)
        scen = q.get('scenario') if q.get('scenario') in ('firm', 'likely', 'all') else 'likely'
        res = FC.run(run.date_to, 'week', 13, scen)
        rows = [{'date': d_(x['date']), 'category': x['category'], 'source': x['source'], 'certainty': x['certainty'].capitalize(), 'money_in': f(x['amount']) if x['amount'] > 0 else None,
                 'money_out': f(-x['amount']) if x['amount'] < 0 else None, 'overdue': 'Overdue' if x['overdue'] else ''} for x in res['items']]
        return ([('date', 'Date', 'text'), ('category', 'From', 'text'), ('source', 'Item', 'text'), ('certainty', 'Certainty', 'text'), ('money_in', 'Money in', 'number'),
                 ('money_out', 'Money out', 'number'), ('overdue', 'Overdue', 'text')], rows,
                {'filters': ['category', 'certainty'], 'options': [{'key': 'scenario', 'label': 'Scenario', 'value': scen, 'choices': [{'value': 'firm', 'label': 'Firm only'},
                 {'value': 'likely', 'label': 'Firm and likely'}, {'value': 'all', 'label': 'Everything (also possible)'}]}],
                 'notes': ['What the forecast is made of for the next 13 weeks.']})

    # ------------------------------------------------------------------ v1.83.2.4 multi-currency
    def revaluation_rep(run):
        from . import currency as CU
        cur = S.base_currency()
        try:
            lines = CU.revalue_lines(run.date_to)
        except S.LedgerError as e:   # v1.105.8 a currency without a rate at the date: say which (it answered a server error)
            msg = str(getattr(e, 'message', e))
            return [('note', 'Note', 'text')], [{'note': msg}], {'notes': [msg]}
        rows = [{'what': x['what'], 'ref': x['ref'], 'partner': str(x['partner'] or ''), 'currency': x['currency'], 'amount_currency': f(x['amount_currency']),
                 'fx_rate': f'{Decimal(x["rate"]).normalize():f}', 'booked': f(x['booked']), 'revalued': f(x['revalued']), 'difference': f(x['difference'])} for x in lines]
        return ([('what', 'Item', 'text'), ('ref', 'Number / account', 'text'), ('partner', 'Partner', 'text'), ('currency', 'Currency', 'text'),
                 ('amount_currency', 'Amount in the currency', 'number'), ('fx_rate', 'Exchange rate', 'text'), ('booked', f'In the books ({cur})', 'number'),
                 ('revalued', f'At the rate ({cur})', 'number'), ('difference', 'Gain (+) / loss (−)', 'number')], rows,
                {'no_totals': ('amount_currency',), 'filters': ['currency', 'what'],   # v1.105.4 the rate shows as an exchange rate (it showed "4%")
                 'notes': [f'What the month-end revaluation at {run.date_to:%d/%m/%Y} posts (the month-end rate when there is one, else the daily rate) – '
                           'Accounting › Financial years › a period › Exchange revaluation posts it and reverses it the next day.']})

    def ageing_fx_rep(run):
        from . import currency as CU
        q = qp(run)
        sale = q.get('side') != 'suppliers'
        rows, tie = CU.ageing_fx(run.date_to, sale, branch=br(run))
        cur = S.base_currency()
        out = [{'partner': str(x['partner']), 'currency': x['currency'], 'open_currency': f(x['open_currency']), 'b0': f(x['0-30']), 'b1': f(x['31-60']),
                'b2': f(x['61-90']), 'b3': f(x['90+']), 'booked': f(x['booked']), 'fx_rate': f'{Decimal(x["rate"]).normalize():f}', 'today': f(x['today']), 'unrealised': f(x['unrealised'])}
               for x in rows]
        return ([('partner', 'Customer' if sale else 'Supplier', 'text'), ('currency', 'Currency', 'text'), ('open_currency', 'Open in the currency', 'number'),
                 ('b0', '0–30 days', 'number'), ('b1', '31–60 days', 'number'), ('b2', '61–90 days', 'number'), ('b3', 'Over 90 days', 'number'),
                 ('booked', f'As booked ({cur})', 'number'), ('fx_rate', 'Exchange rate today', 'text'), ('today', f'At today\'s rate ({cur})', 'number'),
                 ('unrealised', 'Unrealised gain (+) / loss (−)', 'number')], out,
                {'no_totals': ('open_currency', 'b0', 'b1', 'b2', 'b3'), 'filters': ['currency'],
                 'options': [{'key': 'side', 'label': 'Partners', 'value': 'customers' if sale else 'suppliers',
                              'choices': [{'value': 'customers', 'label': 'Customers'}, {'value': 'suppliers', 'label': 'Suppliers'}]}],
                 'notes': [f'At {run.date_to:%d/%m/%Y}, after the post-dated cheques held. As booked {tie["booked"]:,.2f} + revaluation {tie["revaluation"]:,.2f} '
                           f'+ journals to partners {tie["journals"]:,.2f} = control account {tie["gl"]:,.2f}; difference {tie["difference"]:,.2f}.']})

    def tb_reporting_rep(run):
        from . import currency as CU
        try:
            rc, rows = CU.tb_reporting(run.date_to)
        except S.LedgerError as e:
            return [('code', 'Code', 'text')], [], {'notes': [e.message]}
        cur = S.base_currency()
        out = [{'code': x['code'], 'account': x['name'], 'type': x['type'], 'base': f(x['base']), 'reporting': f(x['reporting']), 'today': f(x['at_today'])} for x in rows]
        return ([('code', 'Code', 'text'), ('account', 'Account', 'text'), ('type', 'Type', 'text'), ('base', f'Balance ({cur})', 'number'),
                 ('reporting', f'Balance ({rc}, at the rates of the entries)', 'number'), ('today', f'Balance ({rc}, at the rate of the date)', 'number')], out,
                {'filters': ['type'], 'notes': [f'At {run.date_to:%d/%m/%Y}. Each line was taken into {rc} at its entry\'s rate, so the {rc} column balances.']})

    _reps = {'gl-revaluation': ('Exchange revaluation', 'Accounting', 'What the month-end revaluation posts: open invoices and bills, foreign bank accounts and other foreign-currency accounts.', revaluation_rep, 'month', codes),
            'gl-ageing-fx': ('Ageing in both currencies', 'Accounting', 'Open items in their currency and in the company currency as booked and at today\'s rate, tied to the control account.', ageing_fx_rep, 'month', codes),
            'gl-tb-reporting': ('Trial balance in the reporting currency', 'Accounting', 'Each account in the company currency and in the reporting currency.', tb_reporting_rep, 'month', codes),
            'gl-cash-forecast': ('Cash forecast', 'Accounting', 'Bank and cash by day, week or month: opening, receipts, payments and closing – all accounts or each account.', cash_forecast, 'month', codes),
            'gl-cash-forecast-items': ('Cash forecast items', 'Accounting', 'What the cash forecast is made of: cheques, loans, customers, suppliers, VAT, payroll, forecast entries.', cash_forecast_items, 'month', codes),
            'gl-loan-maturity': ('Loan maturity', 'Accounting', 'Loans outstanding: current and non-current, the principal by when it is due and the interest still to pay.', loan_maturity, 'month', codes),
            'gl-loan-tie': ('Loans against the ledger', 'Accounting', 'The outstanding principal of the schedules against the loan accounts – difference 0.', loan_tie, 'month', codes),
            'gl-escrow': ('Escrow and trust accounts', 'Accounting', 'Each escrow / trust account with its property project: collected from buyers, paid in, '
                          'released against milestones and the balance.', escrow_rep, 'month', codes),
            'gl-card-spend': ('Company card spending', 'Accounting', 'What was spent on each company card by month, account and card holder.', card_spend_rep, 'month', codes),
            'gl-late-fees': ('Late fees due', 'Accounting', 'Overdue customer invoices and the late fee due on them today.', late_fees_rep, 'month', codes),
            'gl-deposits': ('Fixed deposits', 'Accounting', 'Fixed deposits with the interest at maturity and accrued so far.', deposits_rep, 'month', codes),
            'gl-facilities': ('Bank facilities', 'Accounting', 'Bank limits: loans, LC and LG, overdraft used and available.', facilities_rep, 'month', codes),
            'gl-lclg': ('Letters of credit and guarantee', 'Accounting', 'Letters of credit and guarantee by expiry with their status.', lclg_rep, 'month', codes),
            'gl-banking': ('Banking home', 'Accounting', 'Each bank and cash account: book balance, last statement, bank balance, difference and lines to sort.', banking_home, 'month', codes),
            'gl-bank-book': ('Bank and cash book', 'Accounting', 'Every movement of a bank or cash account with the running balance.', bank_book, 'month', codes),
            'gl-bank-rec-at': ('Bank reconciliation statement', 'Accounting', 'Book balance to bank balance at any date; the difference must be 0.', bank_rec, 'month', codes),
            'gl-cheque-register': ('Cheque register', 'Accounting', 'Every cheque leaf used: paid, held, cleared, returned or cancelled.', cheque_register, 'month', codes),
            'gl-pdc-register': ('Post-dated cheques register', 'Accounting', 'Post-dated cheques received or issued by maturity with their status and deposit slip.', pdc_register, 'month', codes),
            'gl-bounced': ('Returned cheques', 'Accounting', 'Returned cheques with their charges and replacements.', bounced, 'month', codes),
            'gl-cash-position': ('Daily cash position', 'Accounting', 'Each bank and cash account: balance, overdraft, available and the cheques due in 7 days.', cash_position, 'month', codes),
            'gl-trial-balance': ('Trial balance', 'Accounting', 'Opening, debit, credit and closing balance of every account.', tb, 'month', codes),
            'gl-tb-book': ('Trial balance by book', 'Accounting', 'The IFRS book and the local book side by side and their difference.', tb_book, 'month', codes),
            'gl-confirmations': ('Balance confirmations', 'Accounting', 'Customer or supplier balances with the confirmation letter in English and Arabic.',
                                 confirmations, 'month', codes),
            'gl-statements-pack': ('Financial statements pack', 'Accounting', 'Profit or loss and financial position on a reporting hierarchy, with note '
                                   'numbers, this year and last year.', statements_pack, 'year', codes),
            'gl-lease-maturity': ('Lease liabilities', 'Accounting', 'Current and non-current lease liabilities and the maturity of the payments (IFRS 16).',
                                  lease_maturity, 'month', codes),
            'gl-budget-control': ('Budget against actual and commitments', 'Accounting', 'Budget, actual, open purchase orders and what is available per account '
                                  'and dimension – any version, compared with another.', budget_control, 'year', codes),
            'gl-asset-tie': ('Fixed asset register against the ledger', 'Accounting', 'Cost and accumulated depreciation of the asset register against the '
                             'general ledger accounts.', asset_tie, 'month', codes),
            'gl-ic-balances': ('Inter-company balances', 'Accounting', 'What each group company owes and is owed, here and in its own books.', ic_bal, 'month', codes),
            'gl-consolidation': ('Consolidated trial balance', 'Accounting', 'The group\'s companies on the group chart in the group currency: translated, '
                                 'inter-company eliminated, the translation reserve.', consolidation, 'year', codes),
            'gl-tb-audit': ('Trial balance with audit adjustments', 'Accounting', 'The year-end trial balance before and after the audit adjustments of period 13.',
                            tb_audit, 'year', codes),
            'gl-equity': ('Statement of changes in equity', 'Accounting', 'Opening equity, profit for the period, contributions, drawings and dividends, '
                          'the year-end transfer and closing equity – by equity account.', equity, 'year', codes),
            'gl-hierarchy': ('Report by hierarchy', 'Accounting', 'Profit and loss, balance sheet or trial balance on a reporting hierarchy (IFRS, management, Arabic …): '
                             'any level with subtotals, by any dimension.', hierarchy_report, 'year', codes),
            'gl-pl-dimension': ('Profit and loss by dimension', 'Accounting', 'Income and expenses with a column for each value of a dimension at any level '
                                '(branch, region, department, division, project …).', pl_by_dimension, 'year', codes),
            'gl-pl-monthly': ('Profit and loss by month', 'Accounting', 'Every income and expense account with a column for each month and the total.', pl_monthly, 'year', codes),
            'gl-pl-compare': ('Profit and loss – compared with last year', 'Accounting', 'The period against the same period last year: change and change %.', pl_compare, 'year', codes),
            'gl-pl-variance': ('Profit and loss – this year against last year by month, quarter and half year', 'Accounting',
                               'Each month, quarter, half year and the year: this year, last year, variance and variance % for every account and the profit lines.',
                               pl_variance, 'year', codes),
            'gl-pl-variance-cc': ('Profit and loss – this year against last year by cost centre', 'Accounting',
                                  'The month, quarter and half-year comparison with variance for each cost centre.', pl_variance_cc, 'year', codes),
            'gl-pl-variance-branch': ('Profit and loss – this year against last year by branch', 'Accounting',
                                      'The month, quarter and half-year comparison with variance for each branch.', pl_variance_branch, 'year', codes),
            'gl-pl-cost-centre': ('Profit and loss by cost centre', 'Accounting', 'Every income and expense account with a column for each cost centre and the total.',
                                  pl_by('cost_centre_id'), 'year', codes),
            'gl-pl-branch': ('Profit and loss by branch', 'Accounting', 'Every income and expense account with a column for each branch and the total.',
                             pl_by('branch_id'), 'year', codes),
            'gl-tb-group': ('Trial balance by account group', 'Accounting', 'A tree: type › account group › account, with opening, debit, credit and closing.', tb_group, 'month', codes),
            'gl-pl-tree': ('Profit and loss – account group tree', 'Accounting', 'Income and expenses as a tree: account group › account, with subtotals.', pl_tree, 'year', codes),
            'gl-bs-tree': ('Balance sheet – account group tree', 'Accounting', 'Assets, liabilities and equity as a tree: account group › account, with subtotals.',
                           bs_tree, 'month', codes),
            'gl-tb-group-summary': ('Trial balance – account group summary', 'Accounting', 'One line per account group: opening, debit, credit and closing.',
                                    tb_group_summary, 'month', codes),
            'gl-bs-compare': ('Balance sheet – compared with last year', 'Accounting', 'Assets, liabilities and equity at a date and one year earlier.', bs_compare, 'month', codes),
            'gl-budget-monthly': ('Budget against actual by month', 'Accounting', 'Budget, actual and variance per account, cost centre and month; by branch through the cost centres.',
                                  budget_monthly, 'year', codes),
            'gl-ratios': ('Financial ratios', 'Accounting', 'Liquidity, profitability, leverage and efficiency ratios against the same period last year.', ratios, 'year', codes),
            'gl-general-ledger': ('General ledger', 'Accounting', 'Every posting of every account with the running balance.', gl, 'month', codes),
            'gl-profit-loss': ('Profit and loss', 'Accounting', 'Revenue, cost of sales, gross profit, expenses, operating profit, profit before and after tax.', pl, 'year', codes),
            'gl-balance-sheet': ('Balance sheet', 'Accounting', 'Assets, liabilities and equity at a date (IFRS presentation).', bs, 'month', codes),
            'gl-cash-flow': ('Cash flow', 'Accounting', 'Operating, investing and financing cash flows (indirect method).', cf, 'year', codes),
            'gl-ar-ageing': ('Customer ageing', 'Accounting', 'What every customer owes by age, with payments on account.', age(True), 'month', codes),
            'gl-ap-ageing': ('Supplier ageing', 'Accounting', 'What we owe every supplier by age.', age(False), 'month', codes),
            'gl-vat201': ('VAT 201', 'Accounting', 'The VAT return boxes from the posted books: supplies by emirate, reverse charge, zero rated, exempt, imports, expenses.', vat, 'quarter', mgr),
            'gl-vat-sa': ('VAT return – Saudi Arabia', 'Accounting', 'The ZATCA VAT return boxes 1 – 16 from the posted books.', gcc_vat('SA'), 'quarter', mgr),
            'gl-vat-bh': ('VAT return – Bahrain', 'Accounting', 'The NBR VAT return boxes 1 – 17 from the posted books.', gcc_vat('BH'), 'quarter', mgr),
            'gl-vat-om': ('VAT return – Oman', 'Accounting', 'The Oman Tax Authority VAT return boxes 1(a) – 7(c) from the posted books.', gcc_vat('OM'), 'quarter', mgr),
            'gl-zakat': ('Zakat computation', 'Accounting', 'The zakat base (additions, deductions, adjusted net profit) and the zakat of the year.', zakat_rep, 'year', mgr),
            'gl-gstr1': ('GSTR-1 (India)', 'Accounting', 'Outward supplies: B2B, B2C large and small, exports, credit notes and the HSN summary.', gstr1_rep, 'month', mgr),
            'gl-gstr3b': ('GSTR-3B (India)', 'Accounting', 'Outward supplies, reverse charge and input tax credit by IGST / CGST / SGST, and the tax payable.', gstr3b_rep, 'month', mgr),
            'gl-tds': ('TDS register (India)', 'Accounting', 'TDS deducted on suppliers\' bills by section of the Income-tax Act 2025.', tds_rep, 'month', mgr),
            'gl-vat-audit': ('VAT audit file', 'Accounting', 'Every line in the VAT return with partner, TRN, box and emirate.', vat_audit, 'quarter', mgr),
            'gl-corporate-tax': ('Corporate tax computation', 'Accounting', 'Accounting profit, the adjustments of each account, taxable income and the tax.', ct, 'year', mgr),
            'gl-budget': ('Budget against actual', 'Accounting', 'Budget, actual and variance per account and cost centre.', budget, 'year', codes),
            'gl-bank-rec': ('Bank reconciliation', 'Accounting', 'Book balance against the last statement with the items not yet matched.', bank, 'month', mgr),
            'gl-journals': ('Journal register', 'Accounting', 'Every posted entry line by date and journal.', journals, 'month', codes),
            'gl-integrity': ('Books integrity check', 'Accounting', 'Debits = credits, the balance sheet balances, customers and suppliers tie to the control accounts.', integrity, 'month', mgr),
            # v1.79.3 customer / supplier ledger (every transaction) and statement of account (open items, post-dated cheques under them)
            'gl-customer-ledger': ('Customer ledger', 'Accounting', 'Every transaction of every customer with the running balance, in the company currency and the transaction currency.',
                                   party_ledger(True), 'month', codes),
            'gl-supplier-ledger': ('Supplier ledger', 'Accounting', 'Every transaction of every supplier with the running balance, in the company currency and the transaction currency.',
                                   party_ledger(False), 'month', codes),
            'gl-customer-statement': ('Customer statement', 'Accounting', 'Statement of account: the open invoices and credit notes of every customer, the post-dated cheques received under them and the net balance.',
                                      party_statement(True), 'month', codes),
            'gl-bills-due': ('Bills due (payment run)', 'Accounting', 'The supplier bill instalments due up to a date with the early-payment discounts to take – the payment run by due date.',
                             due_list(False), 'month', codes),   # v1.89.0 (#198)
            'gl-invoices-due': ('Invoices due', 'Accounting', 'The customer invoice instalments due up to a date, with the early-payment discounts offered.',
                                due_list(True), 'month', codes),
            'gl-supplier-statement': ('Supplier statement', 'Accounting', 'Statement of account: the open bills and debit notes of every supplier, the post-dated cheques issued under them and the net balance.',
                                      party_statement(False), 'month', codes)}
    # v1.105.3 (multi-branch test) reports of the whole company only (tax returns of the company, corporate tax, the books integrity, the cash
    # forecast, the two books): with some branches chosen – or for a user allowed some branches – they showed the whole company. They now say
    # so and show nothing until every branch is chosen
    # v1.106.9 (test 11, F4) the bank and cash reports are of whole accounts: an account belongs to its branch (or to "No branch") and shows
    # its whole balance – before, with a branch chosen, an account without a branch showed only the lines that carried that branch
    from zeo.appkit.engine import unscoped as _unscoped
    for _k in ('gl-banking', 'gl-bank-book', 'gl-cash-position', 'gl-bank-rec'):
        if _k in _reps:
            t = list(_reps[_k])
            _inner = t[3]
            t[3] = (lambda fn: lambda run: _unscoped(fn)(run))(_inner)
            _reps[_k] = tuple(t)
    for _k in ('gl-cash-forecast', 'gl-cash-forecast-items', 'gl-tb-book', 'gl-vat-sa', 'gl-vat-bh', 'gl-vat-om', 'gl-gstr1', 'gl-gstr3b',
               'gl-corporate-tax', 'gl-integrity',
               'gl-loan-tie'):   # v1.106.13 (QA 12, B12-15) loans against their whole accounts: under a branch it showed differences of 1,904.22 that are not there
        if _k in _reps:
            t = list(_reps[_k])
            t[3] = whole_company(t[3])
            _reps[_k] = tuple(t)
    return _reps


# ---------------------------------------------------------------- v1.79.3 helpers of the period-wise, comparative and ratio reports
def _months(d0, d1, cap=24):
    """the calendar months of a period, clipped to it: [(start, end), …] – at most `cap` months"""
    from calendar import monthrange
    out, m = [], d0.replace(day=1)
    while m <= d1 and (cap is None or len(out) < cap):
        end = m.replace(day=monthrange(m.year, m.month)[1])
        out.append((max(m, d0), min(end, d1)))
        m = end + __import__('datetime').timedelta(days=1)
    return out


def _mkey(d):
    return f'm_{d:%Y_%m}'


def _year_back(d):
    """the same date one year earlier (29 February → 28 February)"""
    try:
        return d.replace(year=d.year - 1)
    except ValueError:
        return d.replace(year=d.year - 1, day=28)


def _change(r):
    r['change'] = round((r.get('current') or 0) - (r.get('previous') or 0), 2)
    p = r.get('previous') or 0
    r['change_pct'] = round(r['change'] / abs(p) * 100, 1) if p else None


def _pl_split(S, d0, d1, field, **kw):
    """v1.79.5 Profit and loss split by a dimension of the posting lines (cost_centre_id / branch_id) in one query:
    {value or None: {'rows', 'revenue', 'gross', 'operating', 'before_tax', 'net', …}} – worked out as services.profit_and_loss"""
    out = {}
    qs = (S.lines(d0, d1, **kw).filter(account__type__in=('income', 'expense'))
          .values(field, 'account_id', 'account__code', 'account__name', 'account__group', 'account__type')
          .annotate(d=Sum('debit'), c=Sum('credit')).order_by('account__code'))
    for r in qs:
        p = out.setdefault(r[field], {'rows': [], 'sec': defaultdict(Decimal)})
        amt = S.r2((r['c'] or 0) - (r['d'] or 0)) if r['account__type'] == 'income' else S.r2((r['d'] or 0) - (r['c'] or 0))
        p['sec'][r['account__group']] += amt
        p['rows'].append({'id': r['account_id'], 'code': r['account__code'], 'name': r['account__name'], 'group': r['account__group'],
                          'type': r['account__type'], 'amount': amt})
    for p in out.values():
        sec = p.pop('sec')
        p['revenue'] = sec['revenue']
        p['gross'] = sec['revenue'] - sec['cost_of_sales']
        p['operating'] = p['gross'] + sec['other_income'] - sec['expense'] - sec['depreciation']
        p['before_tax'] = p['operating'] - sec['finance_cost'] - sec['other_expense']
        p['net'] = p['before_tax'] - sec['income_tax']
    return out


def _budget_in_branch(b, branch):
    """no branch chosen: every budget; a branch chosen: the budgets whose cost centre belongs to that branch"""
    if branch is None or branch == '':
        return True
    from .services import branch_ids
    cc = b.cost_centre
    return bool(cc and cc.branch_id in branch_ids(branch))


RATIOS = (
    ('Liquidity', 'current_ratio', 'Current ratio', 'times', 'Current assets ÷ current liabilities'),
    ('Liquidity', 'quick_ratio', 'Quick ratio (acid test)', 'times', '(Current assets − inventory − prepayments) ÷ current liabilities'),
    ('Liquidity', 'cash_ratio', 'Cash ratio', 'times', '(Cash + bank) ÷ current liabilities'),
    ('Liquidity', 'working_capital', 'Working capital', 'AED', 'Current assets − current liabilities'),
    ('Profitability', 'gross_margin', 'Gross margin', '%', 'Gross profit ÷ revenue'),
    ('Profitability', 'ebitda_margin', 'EBITDA margin', '%', '(Operating profit + depreciation) ÷ revenue'),
    ('Profitability', 'operating_margin', 'Operating margin', '%', 'Operating profit ÷ revenue'),
    ('Profitability', 'net_margin', 'Net margin', '%', 'Net profit ÷ revenue'),
    ('Profitability', 'roa', 'Return on assets', '%', 'Net profit ÷ average total assets'),
    ('Profitability', 'roe', 'Return on equity', '%', 'Net profit ÷ average equity'),
    ('Leverage', 'debt_equity', 'Debt to equity', 'times', 'Total liabilities ÷ equity'),
    ('Leverage', 'debt_ratio', 'Debt ratio', '%', 'Total liabilities ÷ total assets'),
    ('Leverage', 'equity_ratio', 'Equity ratio', '%', 'Equity ÷ total assets'),
    ('Leverage', 'interest_cover', 'Interest cover', 'times', 'Operating profit ÷ finance cost'),
    ('Efficiency', 'asset_turnover', 'Asset turnover', 'times', 'Revenue ÷ average total assets'),
    ('Efficiency', 'receivable_days', 'Receivable days (DSO)', 'days', 'Average receivables ÷ revenue × days in the period'),
    ('Efficiency', 'inventory_days', 'Inventory days', 'days', 'Average inventory ÷ cost of sales × days in the period'),
    ('Efficiency', 'payable_days', 'Payable days (DPO)', 'days', 'Average payables ÷ cost of sales × days in the period'),
    ('Efficiency', 'cash_cycle', 'Cash conversion cycle', 'days', 'Receivable days + inventory days − payable days'),
)
BRANCH_NOTE = ('A branch is chosen: only entry lines posted to this branch count. Balance-sheet items posted without a branch (often bank, payables, '
               'inventory, loans) are left out, so some ratios can be blank or not comparable with the company figures.')
CURRENT_ASSETS = ('cash', 'bank', 'receivable', 'current_asset', 'inventory', 'prepayment')
CURRENT_LIABILITIES = ('payable', 'current_liability', 'tax')


def _bs_groups(b):
    g = defaultdict(Decimal)
    for r in b['rows']:
        g[r['group']] += r['amount']
    g['_assets'], g['_liabilities'], g['_equity'] = b['assets'], b['liabilities'], b['equity']
    return g


def _ratio_values(S, d0, d1, branch=None):
    from datetime import timedelta
    pl = S.profit_and_loss(d0, d1, branch=branch)
    dep = sum((r['amount'] for r in pl['rows'] if r['group'] == 'depreciation'), Decimal(0))
    close = _bs_groups(S.balance_sheet(d1, branch=branch))
    opening = _bs_groups(S.balance_sheet(d0 - timedelta(days=1), branch=branch))
    days = (d1 - d0).days + 1

    def q(a, b, mul=1):
        return round(float(a) / float(b) * mul, 2) if b else None

    def avg(k):
        return (close[k] + opening[k]) / 2

    ca = sum((close[k] for k in CURRENT_ASSETS), Decimal(0))
    cl = sum((close[k] for k in CURRENT_LIABILITIES), Decimal(0))
    rev, cos = pl['revenue'], pl['cost_of_sales']
    v = {'days': days,
         'current_ratio': q(ca, cl), 'quick_ratio': q(ca - close['inventory'] - close['prepayment'], cl), 'cash_ratio': q(close['cash'] + close['bank'], cl),
         'working_capital': round(float(ca - cl), 2),
         'gross_margin': q(pl['gross'], rev, 100), 'ebitda_margin': q(pl['operating'] + dep, rev, 100), 'operating_margin': q(pl['operating'], rev, 100),
         'net_margin': q(pl['net'], rev, 100), 'roa': q(pl['net'], avg('_assets'), 100), 'roe': q(pl['net'], avg('_equity'), 100),
         'debt_equity': q(close['_liabilities'], close['_equity']), 'debt_ratio': q(close['_liabilities'], close['_assets'], 100),
         'equity_ratio': q(close['_equity'], close['_assets'], 100), 'interest_cover': q(pl['operating'], pl['finance_cost']),
         'asset_turnover': q(rev, avg('_assets')), 'receivable_days': q(avg('receivable'), rev, days),
         'inventory_days': q(avg('inventory'), cos, days), 'payable_days': q(avg('payable'), cos, days)}
    parts = (v['receivable_days'], v['inventory_days'], v['payable_days'])
    v['cash_cycle'] = round((parts[0] or 0) + (parts[1] or 0) - (parts[2] or 0), 2) if parts[0] is not None and parts[2] is not None else None
    return v
