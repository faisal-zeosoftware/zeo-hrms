"""v1.83.1.3 – budgets, fixed assets in the books, inter-company and consolidation:
budget versions by account × dimension × month with control (warn / block) on manual journal entries and purchase orders, the open
purchase orders as commitments, budget against actual against commitment; depreciation runs, disposals, revaluations and new assets from
supplier bills of Asset Management in the books, and the register tied to the GL; inter-company charges posted in both companies;
consolidation of the group's companies on the group chart in the group currency (closing rate for the balance sheet, average rate for
income and expenses, the difference to the translation reserve) with inter-company balances eliminated."""
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.apps import apps as djapps
from django.db import connection, transaction
from django.db.models import Q, Sum
from django_tenants.utils import schema_context

from . import dims as DM
from . import services as S
from .models import (AssetReval, BudgetLine, BudgetVersion, ConsGroup, Document, Entry, EntryLine, FxRate, GLAccount, IcCharge, IcLink,
                     Journal)

D0 = Decimal(0)
must, r2 = S.must, S.r2


def _parse(text):
    from .closing import parse_dims
    return parse_dims(text)


def general_journal():
    from .closing import general_journal as g
    return g()


# ------------------------------------------------------------------ budgets
def line_check(bl):
    """the dimensions of a budget line: known types, known values (a level total is allowed – it covers the values under it)"""
    d = _parse(bl.dims_text)
    for code, val in d.items():
        t = DM.type_of(code)
        must(t is not None, f'"{code}" is not a dimension.', 'dims_text')
        must(DM.find_value(t, val) is not None, f'{code}: "{val}" is not a value of this dimension.', 'dims_text')
    bl.dims = d
    bl.dims_text = ' '.join(f'{k}:{v}' for k, v in d.items())
    am = [r2(Decimal(str(x or 0))) for x in (bl.amounts or [])][:12]
    am += [D0] * (12 - len(am))
    if not any(am) and bl.total:   # a yearly total only: spread equally, the last month takes the rounding
        each = r2(Decimal(bl.total) / 12)
        am = [each] * 11 + [r2(Decimal(bl.total) - each * 11)]
    bl.amounts = [str(x) for x in am]
    bl.total = r2(sum(am, D0))


def month_index(y, on):
    """0-based month of the financial year holding the date"""
    return max(0, min(11, (on.year - y.start.year) * 12 + on.month - y.start.month - (1 if on.day < y.start.day else 0)))


def budget_amount(bl, upto=None):
    am = [Decimal(str(x or 0)) for x in (bl.amounts or [])]
    if upto is None:
        return r2(sum(am, D0))
    return r2(sum(am[:month_index(bl.version.year, upto) + 1], D0))


def _slot_filter(dims):
    """the lines filter of a budget line's dimensions (a level value takes the values under it)"""
    f = {}
    for code, val in (dims or {}).items():
        t = DM.type_of(code)
        v = DM.find_value(t, val) if t else None
        if v is None:
            return None
        f[f'd{t.slot}_id__in'] = DM.leaf_ids(v)
    return f


def actual(bl, date_from, date_to, exclude_entry=None):
    f = _slot_filter(bl.dims)
    if f is None:
        return D0
    qs = S.lines(date_from, date_to).filter(account=bl.account, **f)
    if exclude_entry is not None:
        qs = qs.exclude(entry=exclude_entry)
    a = qs.aggregate(d=Sum('debit'), c=Sum('credit'))
    amt = r2((a['d'] or 0) - (a['c'] or 0))
    return amt if bl.account.type != 'income' else -amt


def po_account(ln):
    """the account a purchase order line is billed to (as the bill will post it)"""
    if getattr(ln, 'account_code', ''):
        a = GLAccount.objects.filter(code=ln.account_code).first()
        if a:
            return a
    if getattr(ln, 'product_id', None):
        try:
            return S._product_account(ln.product, False)
        except Exception:   # noqa: BLE001
            pass
    try:
        return S.account('expense')
    except S.LedgerError:
        return None


def _branch_value(branch_id):
    for t in DM.types():
        if t.source == 'branch' and branch_id:
            v = DM.value_for_source(t, branch_id)
            if v is not None:
                return t, v
    return None, None


def commitments(bl, date_to=None, exclude_po=None):
    """open purchase orders not yet billed, on the budget line's account; only lines whose dimensions a PO can carry (the branch)"""
    try:
        OL = djapps.get_model('ZeoPurchase', 'OrderLine')
    except LookupError:
        return D0
    dims = dict(bl.dims or {})
    br_code = None
    for code in list(dims):
        t = DM.type_of(code)
        if t and t.source == 'branch':
            br_code = (t, dims.pop(code))
    if dims:   # the budget line needs a dimension an order does not have (department, cost centre …): no commitment can be matched
        return D0
    tot = D0
    qs = OL.objects.filter(order__status__in=('approved', 'sent', 'part_received', 'received')).select_related('order', 'product')
    if date_to:
        qs = qs.filter(order__date__lte=date_to)
    y = bl.version.year
    qs = qs.filter(order__date__gte=y.start, order__date__lte=y.end)
    if exclude_po is not None:
        qs = qs.exclude(order_id=exclude_po)
    for ln in qs:
        if po_account(ln) != bl.account:
            continue
        if br_code:
            t, val = br_code
            v = DM.value_for_source(t, ln.order.branch_id) if ln.order.branch_id else None
            if v is None or not DM.under(v, {val}, t):
                continue
        open_qty = max(Decimal(ln.qty) - Decimal(ln.billed_qty), D0)
        tot += _po_line_net(ln, open_qty)
    return r2(tot)


def _po_line_net(ln, qty):
    """the net (before VAT, after the discount) of a quantity of a purchase order line"""
    return r2(Decimal(qty) * Decimal(ln.price) * (1 - Decimal(ln.discount or 0) / 100))


def control_version(on):
    y = S.fiscal_year_of(on, make=False)
    if y is None:
        return None
    return BudgetVersion.objects.filter(year=y, control=True).first()


def matching_lines(version, account, slot_ids):
    """the budget lines of the version on the account whose dimensions the posting falls under"""
    out = []
    for bl in version.lines.filter(account=account).select_related('account', 'version__year'):
        ok = True
        for code, val in (bl.dims or {}).items():
            t = DM.type_of(code)
            v = DM.find_value(t, val) if t else None
            if v is None or slot_ids.get(t.slot) not in set(DM.leaf_ids(v)):
                ok = False
                break
        if ok:
            out.append(bl)
    return out


def check_amount(account, slot_ids, on, amount, exclude_entry=None, exclude_po=None):
    """[(budget line, budget, actual, commitment, available)] that the amount goes over"""
    st = S.settings()
    if st.budget_control == 'off' or amount <= 0:
        return []
    v = control_version(on)
    if v is None:
        return []
    over = []
    y = v.year
    upto = on if st.budget_period == 'ytd' else None
    for bl in matching_lines(v, account, slot_ids):
        b = budget_amount(bl, upto)
        a = actual(bl, y.start, y.end if upto is None else min(S.add_months(date(on.year, on.month, 1), 1) - timedelta(days=1), y.end), exclude_entry)
        c = commitments(bl, None, exclude_po) if st.budget_on_po else D0
        avail = r2(b - a - c)
        if amount > avail:
            over.append((bl, b, a, c, avail))
    return over


def _over_text(account, over, amount):
    bl, b, a, c, avail = over[0]
    where = f' {bl.dims_text}' if bl.dims_text else ''
    return (f'{account.code}{where}: {amount:,.2f} is over budget – budget {b:,.2f}, actual {a:,.2f}, committed {c:,.2f}, '
            f'available {avail:,.2f} ({bl.version.code}).')


def check_entry(e):
    """a manual journal entry: the debits on income / expense accounts per account and dimensions against the control version"""
    st = S.settings()
    if st.budget_control == 'off' or e.source != 'manual':
        return []
    groups = defaultdict(lambda: D0)
    keys = {}
    for ln in e.lines.select_related('account'):
        if ln.account.type != 'expense' or not ln.debit:
            continue
        slots = {i: getattr(ln, f'd{i}_id') for i in range(1, 7)}
        k = (ln.account_id, tuple(sorted(slots.items())))
        groups[k] += ln.debit - ln.credit
        keys[k] = (ln.account, slots)
    msgs = []
    for k, amt in groups.items():
        acc, slots = keys[k]
        over = check_amount(acc, slots, e.date, r2(amt), exclude_entry=e)
        if over:
            msgs.append(_over_text(acc, over, r2(amt)))
    if msgs and st.budget_control == 'block':
        raise S.LedgerError(' '.join(msgs))
    return msgs


def check_po(order):
    """a purchase order on submit: each account (with the order's branch) against the control version (other open orders are commitments)"""
    st = S.settings()
    if st.budget_control == 'off' or not st.budget_on_po:
        return []
    groups = defaultdict(lambda: D0)
    accs = {}
    for ln in order.lines.all().select_related('product'):
        a = po_account(ln)
        if a is None or a.type != 'expense':
            continue
        groups[a.pk] += _po_line_net(ln, ln.qty)
        accs[a.pk] = a
    slots = {i: None for i in range(1, 7)}
    t, v = _branch_value(order.branch_id)
    if t:
        slots[t.slot] = v.pk
    msgs = []
    for aid, amt in groups.items():
        over = check_amount(accs[aid], slots, order.date, r2(amt), exclude_po=order.pk)
        if over:
            msgs.append(_over_text(accs[aid], over, r2(amt)))
    if msgs and st.budget_control == 'block':
        raise S.LedgerError(' '.join(msgs))
    return msgs


def copy_version(v, code, name, kind='revised', pct=D0):
    must(not BudgetVersion.objects.filter(code=code).exists(), f'{code} is already a budget version.')
    n = BudgetVersion.objects.create(code=code, name=name, year=v.year, kind=kind, copied_from=v)
    f = 1 + Decimal(str(pct or 0)) / 100
    for bl in v.lines.all():
        am = [str(r2(Decimal(str(x or 0)) * f)) for x in (bl.amounts or [])]
        BudgetLine.objects.create(version=n, account=bl.account, dims_text=bl.dims_text, dims=bl.dims, amounts=am, total=r2(sum((Decimal(x) for x in am), D0)))
    return n


# ------------------------------------------------------------------ fixed assets in the books
def _assets_app():
    try:
        return djapps.get_model('ZeoAssets', 'AssetCard'), djapps.get_model('ZeoAssets', 'Category')
    except LookupError:
        return None, None


def _cat_accounts(cat):
    """v1.105.6 a category whose accounts are empty gets the standard chart's accounts before they are used"""
    if cat is not None and not (cat.gl_asset and cat.gl_accumulated and cat.gl_expense):
        try:
            from ZeoAssets import services as AS
            AS.fill_category_accounts([cat])
        except Exception:   # noqa: BLE001
            pass
    return cat


def _acc_code(code, what):
    a = GLAccount.objects.filter(code=str(code or '').strip()).first()
    must(a is not None, f'{what}: account "{code or "(empty)"}" is not in the chart of accounts – set it on the asset category.')
    return a


def asset_gl_on():
    from zeo.appkit import features as FT
    from .app import app
    try:
        return FT.on(app, 'asset_gl')
    except Exception:   # noqa: BLE001
        return False


@transaction.atomic
def post_depreciation(run, user=None):
    """a posted depreciation run: Dr depreciation expense / Cr accumulated depreciation per account and branch"""
    if Entry.objects.filter(source='assets', source_ref=f'DEP{run.pk}', status='posted').exists():
        return None
    by = defaultdict(lambda: D0)
    for ln in run.lines.select_related('card', 'category'):
        by[(ln.gl_expense, ln.gl_accumulated, ln.card.branch_id)] += ln.amount
    lines_ = []
    for (exp, accd, br), amt in sorted(by.items(), key=lambda x: (x[0][0], x[0][1], x[0][2] or 0)):
        amt = r2(amt)
        if not amt:
            continue
        lines_ += [{'account': _acc_code(exp, 'Depreciation expense'), 'debit': amt, 'branch_id': br, 'description': f'Depreciation {run.number}'},
                   {'account': _acc_code(accd, 'Accumulated depreciation'), 'credit': amt, 'branch_id': br, 'description': f'Depreciation {run.number}'}]
    if not lines_:
        return None
    on = run.posting_date or run.period_to
    return S.make_entry(general_journal(), on, lines_, narration=f'Depreciation {run.number} {run.period_from:%b %Y}–{run.period_to:%b %Y}',
                        reference=run.number, source='assets', source_ref=f'DEP{run.pk}', user=user, manager=True)


@transaction.atomic
def reverse_depreciation(run, user=None):
    e = Entry.objects.filter(source='assets', source_ref=f'DEP{run.pk}', status='posted').first()
    if e is None:
        return None
    return S.reverse_entry(e, e.date, user, f'Reversal of depreciation {run.number}')


def disposal_account():
    from .closing import role_account
    return role_account('asset_disposal', '4930', 'Gain / loss on disposal of fixed assets', 'other_income', 'أرباح / خسائر بيع الأصول الثابتة')


def proceeds_account():
    from .closing import role_account
    return role_account('asset_proceeds', '1596', 'Fixed asset disposal proceeds (clearing)', 'current_asset', 'متحصلات بيع الأصول الثابتة (حساب وسيط)')


@transaction.atomic
def post_disposal(dsp, user=None):
    """an approved disposal: Dr accumulated depreciation, Dr proceeds (clearing – the buyer's invoice is posted to it), Cr asset cost,
    the difference to gain / loss on disposal. v1.105.6 the carrying amount is the card's (cost + revaluations and impairments), the
    revaluation surplus still on the asset is realised, and a sale to a customer gets its invoice (with the VAT of the set-up)"""
    if Entry.objects.filter(source='assets', source_ref=f'DSP{dsp.pk}', status='posted').exists():
        return None
    Card, _ = _assets_app()
    card = Card.objects.select_for_update(of=('self',)).filter(hr_asset_id=dsp.asset_id).select_related('category').first() if Card else None   # v1.107.15 locked, as a revaluation
    if card is None or not card.category.capitalise:
        return None
    cat = _cat_accounts(card.category)
    cost, accd = r2(Decimal(card.purchase_cost) + Decimal(card.value_adjust or 0)), r2(card.accumulated)
    surplus = surplus_left(card)
    value = r2(dsp.value or 0)
    gain = r2(value - (cost - accd))
    br = card.branch_id
    lines_ = [{'account': _acc_code(cat.gl_asset, 'Asset'), 'credit' if cost >= 0 else 'debit': abs(cost), 'branch_id': br,
               'description': f'Disposal {dsp.number} {card.code}'}]
    if accd:
        lines_.append({'account': _acc_code(cat.gl_accumulated, 'Accumulated depreciation'), 'debit': accd, 'branch_id': br,
                       'description': f'Disposal {dsp.number} {card.code}'})
    if value:
        lines_.append({'account': proceeds_account(), 'debit': value, 'branch_id': br, 'description': f'Proceeds {dsp.number} {dsp.buyer or ""}'.strip()})
    if gain:
        acc = GLAccount.objects.filter(code=cat.gl_disposal).first() if cat.gl_disposal else None
        acc = acc or disposal_account()
        lines_.append({'account': acc, 'credit' if gain > 0 else 'debit': abs(gain), 'branch_id': br,
                       'description': ('Gain' if gain > 0 else 'Loss') + f' on disposal {card.code}'})
    if surplus > 0:   # the revaluation surplus of the asset is realised – moved to retained earnings
        lines_ += [{'account': reval_surplus(), 'debit': surplus, 'description': f'Revaluation surplus realised {card.code}'},
                   {'account': S.account('retained'), 'credit': surplus, 'description': f'Revaluation surplus realised {card.code}'}]
    e = S.make_entry(general_journal(), dsp.disposal_date, lines_, narration=f'Disposal {dsp.number} {card.code} {card.name}', reference=dsp.number,
                     source='assets', source_ref=f'DSP{dsp.pk}', user=user, manager=True)
    if value and dsp.method == 'sale' and dsp.buyer_partner_id:
        sale_invoice(dsp.buyer_partner_id, dsp.disposal_date, value, f'{card.code} {card.name}', f'Asset sale {dsp.number}', br, user)
    return e


def surplus_left(card):
    """v1.105.6 the revaluation surplus still held for an asset (from the ledger: its revaluations less what was used or realised)"""
    refs = [f'REV{r.pk}' for r in AssetReval.objects.filter(card_id=card.pk, status='posted')] + \
           [f'PDS{x}' for x in _part_ids(card)]
    if not refs:
        return D0
    a = EntryLine.objects.filter(posted=True, entry__source='assets', entry__source_ref__in=refs, account=reval_surplus()).aggregate(d=Sum('debit'), c=Sum('credit'))
    return r2((a['c'] or D0) - (a['d'] or D0))


def pl_decreases_left(card):
    """v1.105.6 decreases of an asset taken to profit or loss (revaluation losses, impairments) not yet reversed"""
    refs = [f'REV{r.pk}' for r in AssetReval.objects.filter(card_id=card.pk, status='posted')]
    if not refs:
        return D0
    accs = [disposal_account().pk, impairment_account().pk]
    a = EntryLine.objects.filter(posted=True, entry__source='assets', entry__source_ref__in=refs, account_id__in=accs).aggregate(d=Sum('debit'), c=Sum('credit'))
    return r2((a['d'] or D0) - (a['c'] or D0))


def _part_ids(card):
    try:
        PD = djapps.get_model('ZeoAssets', 'PartDisposal')
        return list(PD.objects.filter(card_id=card.pk).values_list('pk', flat=True))
    except LookupError:
        return []


def impairment_account():
    from .closing import role_account
    return role_account('asset_impairment', '6650', 'Impairment loss on fixed assets', 'expense', 'خسائر انخفاض قيمة الأصول الثابتة')


def sale_invoice(partner_id, on, value, what, ref, branch_id, user=None):
    """v1.105.6 the customer invoice of an asset sold: on the proceeds clearing account, with the VAT code of Asset Management's set-up"""
    from .models import Document, DocumentLine, Tax
    try:
        code = (djapps.get_model('ZeoAssets', 'AssetSettings').objects.first().sale_tax or '').strip()
    except Exception:   # noqa: BLE001
        code = 'SR'
    tax = Tax.objects.filter(code=code).first() if code else None
    inv = Document.objects.create(kind='invoice', partner_id=partner_id, date=on, due_date=on, reference=ref[:60], emirate=S.settings().emirate,
                                  branch_id=branch_id, created_by=user)
    DocumentLine.objects.create(doc=inv, description=f'Sale of {what}'[:255], account=proceeds_account(), qty=1, price=value, tax=tax)
    S.calc_doc(inv)
    S.post_doc(inv, user)
    return inv


def reval_surplus():
    from .closing import role_account
    return role_account('reval_surplus', '3300', 'Revaluation surplus', 'equity', 'فائض إعادة التقييم')


@transaction.atomic
def post_revaluation(rv, user=None):
    """a revaluation (fair value) or v1.105.6 an impairment (recoverable amount) of a fixed asset, against its book value.
    Revaluation: an increase first reverses earlier decreases taken to profit or loss, the rest to the revaluation surplus; a decrease
    takes the asset's surplus first, the rest to the loss (IAS 16.39–40). Impairment: the loss takes the asset's surplus first, the rest
    to "Impairment loss" (IAS 36.60–61); a reversal only up to what was impaired before (IAS 36.117). The card's book value follows, and
    depreciation goes on from the new book value over the life left."""
    must(rv.status == 'draft', 'Only a draft is posted.')
    Card, _ = _assets_app()
    must(Card is not None, 'Asset Management is not installed.')
    # v1.107.15 (run 14 on 1.107.14, two users posting at once): the asset is locked while its book value is read and moved. Two
    # revaluations of FIT-0001 (9 June to 9,000, 9 September to 12,000) posted 0.1 s apart both started from the book value before
    # either (357.77): September booked a surplus of 11,642.23 instead of 3,000 and June's change was lost from the card
    card = Card.objects.select_for_update(of=('self',)).filter(pk=rv.card_id).select_related('category').first()
    must(card is not None, 'Choose the asset.')
    must(card.status != 'disposed', f'{card} is disposed.')
    # v1.106.13 (QA 13) as a disposal: the cost must be in the books first – a revaluation of a card whose cost never reached the ledger
    # took Property, plant and equipment below zero
    must(card.in_books or not getattr(card.category, 'capitalise', True),
         f'{card.code or card} is not in the books yet – use "Post to the books" (or "Already in the books") on the asset first.', 'card_id')
    nbv = r2(Decimal(card.purchase_cost) + Decimal(card.value_adjust or 0) - Decimal(card.accumulated))
    diff = r2(Decimal(rv.new_value) - nbv)
    must(diff, f'The {"recoverable amount" if rv.kind == "impairment" else "fair value"} equals the book value ({nbv:,.2f}).', 'new_value')
    cat = _cat_accounts(card.category)
    asset = _acc_code(cat.gl_asset, 'Asset')
    surplus, pl = surplus_left(card), pl_decreases_left(card)
    loss_acc = impairment_account() if rv.kind == 'impairment' else disposal_account()
    if rv.kind == 'impairment' and diff > 0:
        imp = r2(-sum((x.new_value - x.book_value for x in AssetReval.objects.filter(card_id=card.pk, status='posted', kind='impairment')), D0))
        must(diff <= imp, f'An impairment reversal can only bring back what was impaired before ({max(imp, D0):,.2f}): the book value can go up to '
                          f'{nbv + max(imp, D0):,.2f}.', 'new_value')
    lines_ = []
    if diff > 0:
        back = min(diff, max(pl, D0))
        lines_ = [{'account': asset, 'debit': diff, 'branch_id': card.branch_id}]
        if back:
            lines_.append({'account': loss_acc if rv.kind == 'impairment' else disposal_account(), 'credit': r2(back),
                           'description': 'Reversal of an earlier decrease'})
        if diff - back:
            lines_.append({'account': reval_surplus(), 'credit': r2(diff - back)})
    else:
        use = min(-diff, max(surplus, D0))
        lines_ = [{'account': asset, 'credit': -diff, 'branch_id': card.branch_id}]
        if use:
            lines_.append({'account': reval_surplus(), 'debit': r2(use)})
        if -diff - use:
            lines_.append({'account': loss_acc, 'debit': r2(-diff - use), 'description': 'Impairment loss' if rv.kind == 'impairment' else 'Revaluation loss'})
    word = 'Impairment' if rv.kind == 'impairment' else 'Revaluation'
    for ln in lines_:
        ln.setdefault('description', f'{word} {card.code} to {rv.new_value:,.2f}')
    rv.number = rv.number or S.next_number('REV', on=getattr(rv, 'date', None))
    rv.card_label, rv.book_value = str(card)[:150], nbv
    rv.save()
    e = S.make_entry(general_journal(), rv.date, lines_, narration=f'{word} {rv.number} {card}', reference=rv.number, source='assets',
                     source_ref=f'REV{rv.pk}', user=user, manager=True)
    rv.entry, rv.status = e, 'posted'
    rv.save()
    adj = r2(Decimal(card.value_adjust or 0) + diff)
    Card.objects.filter(pk=card.pk).update(value_adjust=adj, book_value=r2(Decimal(card.purchase_cost) + adj - Decimal(card.accumulated)))
    return rv


@transaction.atomic
def post_part_disposal(pd, user=None):
    """v1.105.6 part of an asset sold or scrapped: its share of the cost, revaluations and depreciation out, the proceeds, the gain or loss,
    the share of the revaluation surplus realised; a sale to a customer gets its invoice"""
    card = pd.card
    cat = _cat_accounts(card.category)
    br = card.branch_id
    lines_ = [{'account': _acc_code(cat.gl_asset, 'Asset'), 'credit': r2(pd.cost_out + pd.adjust_out), 'branch_id': br,
               'description': f'Part disposal {pd.number} {card.code} ({pd.percent:g} %)'}]
    if pd.acc_out:
        lines_.append({'account': _acc_code(cat.gl_accumulated, 'Accumulated depreciation'), 'debit': r2(pd.acc_out), 'branch_id': br,
                       'description': f'Part disposal {pd.number} {card.code}'})
    if pd.value:
        lines_.append({'account': proceeds_account(), 'debit': r2(pd.value), 'branch_id': br, 'description': f'Proceeds {pd.number}'})
    if pd.gain_loss:
        acc = (GLAccount.objects.filter(code=cat.gl_disposal).first() if cat.gl_disposal else None) or disposal_account()
        lines_.append({'account': acc, 'credit' if pd.gain_loss > 0 else 'debit': abs(r2(pd.gain_loss)), 'branch_id': br,
                       'description': ('Gain' if pd.gain_loss > 0 else 'Loss') + f' on part disposal {card.code}'})
    part = r2(surplus_left(card) * Decimal(pd.percent) / 100)
    if part > 0:
        lines_ += [{'account': reval_surplus(), 'debit': part, 'description': f'Revaluation surplus realised {card.code} ({pd.percent:g} %)'},
                   {'account': S.account('retained'), 'credit': part, 'description': f'Revaluation surplus realised {card.code}'}]
    e = S.make_entry(general_journal(), pd.date, lines_, narration=f'Part disposal {pd.number} {card.code} {card.name}', reference=pd.number,
                     source='assets', source_ref=f'PDS{pd.pk}', user=user, manager=True)
    inv = None
    if pd.value and pd.method == 'sale' and pd.customer_id:
        inv = sale_invoice(pd.customer_id, pd.date, pd.value, f'{pd.percent:g} % of {card.code} {card.name}', f'Asset part sale {pd.number}', br, user)
    return e, inv


@transaction.atomic
def post_branch_move(card, old_branch_id, new_branch_id, on, user=None):
    """v1.105.6 an asset moved to another branch: its cost (with revaluations) and depreciation move with it in the books"""
    cat = _cat_accounts(card.category)
    cost, accd = r2(Decimal(card.purchase_cost) + Decimal(card.value_adjust or 0)), r2(card.accumulated)
    a, acc = _acc_code(cat.gl_asset, 'Asset'), _acc_code(cat.gl_accumulated, 'Accumulated depreciation')
    d_ = f'Branch transfer {card.code}'
    lines_ = [{'account': a, 'debit': cost, 'branch_id': new_branch_id, 'description': d_}, {'account': a, 'credit': cost, 'branch_id': old_branch_id, 'description': d_}]
    if accd:
        lines_ += [{'account': acc, 'debit': accd, 'branch_id': old_branch_id, 'description': d_}, {'account': acc, 'credit': accd, 'branch_id': new_branch_id, 'description': d_}]
    return S.make_entry(general_journal(), on, lines_, narration=f'{d_} {card.name}', reference=card.code, source='assets', source_ref=f'BRM{card.pk}',
                        user=user, manager=True)


def opening_accumulated(card):
    """the accumulated depreciation of an asset that no run of Asset Management posted (its opening balance)"""
    DL = djapps.get_model('ZeoAssets', 'DepreciationLine')
    runs = DL.objects.filter(card_id=card.pk, run__status='posted').aggregate(s=Sum('amount'))['s'] or D0
    return r2(max(Decimal(card.accumulated) - runs, D0))


@transaction.atomic
def post_to_books(card, account_code, on, user=None):
    """v1.105.6 an asset entered by hand or migrated: Dr its cost, Cr its opening accumulated depreciation, Cr the account given
    (opening balances, a clearing or a supplier account) for the rest"""
    cat = _cat_accounts(card.category)
    other = _acc_code(account_code, 'The account to credit')
    cost = r2(card.purchase_cost)
    op = opening_accumulated(card)
    must(cost > 0, f'{card} has no cost.')
    lines_ = [{'account': _acc_code(cat.gl_asset, 'Asset'), 'debit': cost, 'branch_id': card.branch_id, 'description': f'{card.code} {card.name}'}]
    if op:
        lines_.append({'account': _acc_code(cat.gl_accumulated, 'Accumulated depreciation'), 'credit': op, 'branch_id': card.branch_id,
                       'description': f'{card.code} opening depreciation'})
    lines_.append({'account': other, 'credit': r2(cost - op), 'branch_id': card.branch_id, 'description': f'{card.code} {card.name}'})
    return S.make_entry(general_journal(), on, lines_, narration=f'Asset {card.code} {card.name} into the books', reference=card.code, source='assets',
                        source_ref=f'BKS{card.pk}', user=user, manager=True)


@transaction.atomic
def post_addition(card, amount, account_code, on, ref, user=None):
    """v1.105.6 capital costs added to an asset that is in the books: Dr asset, Cr the account they were booked on (CWIP, a clearing)"""
    cat = _cat_accounts(card.category)
    lines_ = [{'account': _acc_code(cat.gl_asset, 'Asset'), 'debit': r2(amount), 'branch_id': card.branch_id, 'description': f'Addition {card.code}'},
              {'account': _acc_code(account_code, 'The account to credit'), 'credit': r2(amount), 'branch_id': card.branch_id, 'description': f'Addition {card.code}'}]
    return S.make_entry(general_journal(), on, lines_, narration=f'Capitalised additions {card.code} {card.name}', reference=ref, source='assets',
                        source_ref=f'ADD{card.pk}', user=user, manager=True)


def assets_from_bill(doc, category_code, user=None, serials=''):
    """an asset card for each line of a posted supplier bill on the category's asset account (once per line). v1.105.6 a line of
    several units makes one card per unit (its cost shared, the last card taking the rounding), and the serial numbers can be given
    (one per card, in order) – they are needed for a category that requires them"""
    Card, Cat = _assets_app()
    must(Card is not None, 'Asset Management is not installed.')
    must(doc.kind == 'bill' and doc.status in ('posted', 'part_paid', 'paid'), 'Choose a posted supplier bill.')
    cat = _cat_accounts(Cat.objects.filter(code=category_code).first())
    must(cat is not None, f'"{category_code}" is not an asset category.', 'category')
    acc = _acc_code(cat.gl_asset, 'Asset')
    from zeo.appkit.engine import REGISTRY
    hook = REGISTRY['ZeoAssets'].hooks.get('card_from_bill') if 'ZeoAssets' in REGISTRY else None
    must(hook is not None, 'Asset Management cannot make asset cards from bills.')
    rate = Decimal(doc.rate) if doc.rate else Decimal(1)
    todo = []
    for ln in doc.lines.select_related('account', 'product'):
        if ln.account_id != acc.pk:
            continue
        q = Decimal(ln.qty or 1)
        n = int(q) if q == q.to_integral_value() and 1 <= q <= 500 else 1
        total = r2(Decimal(ln.net) * rate)
        each = r2(total / n)
        name = (ln.description or str(ln.product or ''))[:90] or doc.number
        for k in range(1, n + 1):
            tag = f'From bill {doc.number} line {ln.pk} unit {k} of {n}.'
            old = f'From bill {doc.number} line {ln.pk}'   # cards made before 1.105.6 (one per line)
            if Card.objects.filter(notes__contains=tag).exists() or (n == 1 and Card.objects.filter(notes__endswith=old).exists()):
                continue
            todo.append({'name': name if n == 1 else f'{name} {k}/{n}', 'cost': each if k < n else r2(total - each * (n - 1)), 'tag': tag})
    must(todo or Card.objects.filter(notes__contains=f'From bill {doc.number} ').exists(), f'{doc.number} has no line on {acc} – the asset account of {cat}.')
    if not todo:
        return []
    sn = [x.strip() for x in re.split(r'[\n,;]+', serials or '') if x.strip()]
    if cat.requires_serial:
        must(len(sn) == len(todo), f'{cat} needs a serial number for each asset: enter {len(todo)} serial number(s), one per line'
                                   f' ({len(sn)} given).', 'serials')
    made = []
    for i, t in enumerate(todo):
        made.append(hook(category_id=cat.pk, name=t['name'], cost=t['cost'], on=doc.date, supplier_id=doc.partner_id, invoice_no=doc.supplier_ref or doc.number,
                         branch_id=doc.branch_id, note=t['tag'], user=user, serial=sn[i] if i < len(sn) else ''))
    return made


def register_tie(on):
    """per asset account: the register (cost + revaluations of the assets not disposed) against the GL; the same for accumulated depreciation"""
    Card, Cat = _assets_app()
    if Card is None:
        return []
    reg = defaultdict(lambda: {'cost': D0, 'acc': D0})
    rv = defaultdict(lambda: D0)
    for r in AssetReval.objects.filter(status='posted', date__lte=on):
        rv[r.card_id] += r.new_value - r.book_value
    # the register as it stood on the date: disposed later still counts; depreciation of runs up to the date (and any opening balance)
    gone = {}
    try:
        Dsp = djapps.get_model('AssetPlus', 'AssetDisposal')
        gone = {d.asset_id: d.disposal_date for d in Dsp.objects.filter(status='approved')}
    except LookupError:
        pass
    pds_after = defaultdict(lambda: {'cost': D0, 'adj': D0, 'acc': D0})   # v1.105.6 part disposals after the date: still in the register then
    pds_all_acc = defaultdict(lambda: D0)
    pds_to_adj = defaultdict(lambda: D0)
    try:
        for x in djapps.get_model('ZeoAssets', 'PartDisposal').objects.all():
            pds_all_acc[x.card_id] += x.acc_out
            if x.date > on:
                pds_after[x.card_id]['cost'] += x.cost_out
                pds_after[x.card_id]['acc'] += x.acc_out
            else:
                pds_to_adj[x.card_id] += x.adjust_out
    except LookupError:
        pass
    DL = djapps.get_model('ZeoAssets', 'DepreciationLine')
    runs_all = defaultdict(lambda: D0)
    runs_to = defaultdict(lambda: D0)
    for ln in DL.objects.filter(run__status='posted').values('card_id', 'amount', 'run__period_to'):
        runs_all[ln['card_id']] += ln['amount']
        if ln['run__period_to'] <= on:
            runs_to[ln['card_id']] += ln['amount']
    # v1.106.9 (test 11, F8): the register is read with the fixed-asset schedule's own movements (purchase, additions, revaluations,
    # impairments, part disposals, disposal, opening depreciation and runs) – before, impairments were left out of the cost and the tie
    # disagreed with the schedule by the impairments
    try:
        from AssetPlus.reports import _events
    except Exception:   # noqa: BLE001
        _events = None
    for c in Card.objects.exclude(status='cwip').filter(purchase_date__lte=on).select_related('category'):
        if not c.category.capitalise:
            continue
        if _events is not None:
            ev = [e for e in _events(c, gone) if e[0] <= on]
            reg[(c.category.gl_asset, c.category.gl_accumulated)]['cost'] += sum((e[2] + e[3] for e in ev), D0)
            reg[(c.category.gl_asset, c.category.gl_accumulated)]['acc'] += sum((e[4] for e in ev), D0)
            continue
        if c.status == 'disposed' and gone.get(c.hr_asset_id) and gone[c.hr_asset_id] <= on:
            continue
        opening = Decimal(c.accumulated) + pds_all_acc[c.pk] - runs_all[c.pk] if c.status != 'disposed' else D0
        reg[(c.category.gl_asset, c.category.gl_accumulated)]['cost'] += Decimal(c.purchase_cost) + pds_after[c.pk]['cost'] + rv[c.pk] - pds_to_adj[c.pk]
        reg[(c.category.gl_asset, c.category.gl_accumulated)]['acc'] += max(opening, D0) + runs_to[c.pk] - (pds_all_acc[c.pk] - pds_after[c.pk]['acc'])
    for cat in Cat.objects.filter(capitalise=True).exclude(gl_asset=''):   # every category's accounts, even with nothing in the register
        reg.setdefault((cat.gl_asset, cat.gl_accumulated), {'cost': D0, 'acc': D0})
    out = []
    by_asset = defaultdict(lambda: D0)
    by_acc = defaultdict(lambda: D0)
    for (ga, gacc), v in reg.items():
        by_asset[ga] += v['cost']
        by_acc[gacc] += v['acc']
    for code, amt in sorted(by_asset.items()):
        a = GLAccount.objects.filter(code=code).first()
        gl = S.balance(a, on) if a else D0
        out.append({'account': code, 'what': 'Cost and revaluations', 'register': r2(amt), 'gl': r2(gl), 'difference': r2(gl - amt)})
    for code, amt in sorted(by_acc.items()):
        a = GLAccount.objects.filter(code=code).first()
        gl = -S.balance(a, on) if a else D0
        out.append({'account': code, 'what': 'Accumulated depreciation', 'register': r2(amt), 'gl': r2(gl), 'difference': r2(gl - amt)})
    return out


# ------------------------------------------------------------------ inter-company
def my_schema():
    return connection.schema_name


def company_name(schema):
    C = djapps.get_model('UserManagement', 'company')
    with schema_context('public'):
        c = C.objects.filter(schema_name=schema).first()
        return c.name if c else schema


def user_in(user, schema):
    """the user may work in the other company (a member of it)"""
    if user is None:
        return True
    C = djapps.get_model('UserManagement', 'company')
    with schema_context('public'):
        c = C.objects.filter(schema_name=schema).first()
        return bool(c and (getattr(user, 'is_superuser', False) or user.tenants.filter(pk=c.pk).exists()))


@transaction.atomic
def post_charge(ch, user=None):
    must(ch.status == 'draft', 'Only a draft is posted.')
    must(ch.amount and ch.amount > 0, 'Enter the amount.', 'amount')
    link = ch.link
    must(link.is_active, f'{link} is not active.')
    me = my_schema()
    must(link.schema != me, 'Choose another company of the group.')
    must(user_in(user, link.schema), f'You do not work in {link.name} – the charge cannot be posted there.')
    ch.number = ch.number or S.next_number('ICC', on=getattr(ch, 'date', None))
    here_cur = S.base_currency()
    with schema_context(link.schema):
        back = IcLink.objects.filter(schema=me, is_active=True).first()
        must(back is not None, f'{link.name} has no inter-company link back to this company (Accounting › Inter-company companies).')
        their_acc = GLAccount.objects.filter(code=ch.their_account.strip()).first()
        must(their_acc is not None and their_acc.type == 'expense', f'{ch.their_account} is not an expense account of {link.name}.', 'their_account')
        their_cur = S.base_currency()
        rate = S.fx(here_cur, ch.date) if here_cur != their_cur else Decimal(1)
        their_amt = r2(Decimal(ch.amount) * rate)
        cur_kw = {} if here_cur == their_cur else {'currency': here_cur, 'amount_currency': ch.amount}
        te = S.make_entry(general_journal(), ch.date, [
            {'account': their_acc, 'debit': their_amt, 'description': f'{ch.description} ({ch.number} from {company_name(me)})', **cur_kw},
            {'account': back.due_to, 'credit': their_amt, 'partner': back.partner, 'description': f'Due to {company_name(me)} {ch.number}', **cur_kw}],
            narration=f'Inter-company charge {ch.number} from {company_name(me)}', reference=ch.number, source='ic', source_ref=f'{me}:{ch.pk}',
            partner=back.partner, user=None, manager=True)
        their_no = te.number
    e = S.make_entry(general_journal(), ch.date, [
        {'account': link.due_from, 'debit': ch.amount, 'partner': link.partner, 'description': f'Due from {link.name} {ch.number}', 'dims': dict(ch.dims or {})},
        {'account': ch.income_account, 'credit': ch.amount, 'description': ch.description, 'dims': dict(ch.dims or {})}],
        narration=f'Inter-company charge {ch.number} to {link.name}', reference=ch.number, source='ic', source_ref=f'{link.schema}:{ch.pk}',
        partner=link.partner, user=user, manager=True, branch=ch.branch)   # v1.105.3 the branch that charges
    ch.entry, ch.their_entry, ch.their_amount, ch.status = e, their_no, their_amt, 'posted'
    ch.save()
    return ch


@transaction.atomic
def reverse_charge(ch, user=None, on=None):
    must(ch.status == 'posted', 'Only a posted charge is reversed.')
    me = my_schema()
    on = on or ch.date
    with schema_context(ch.link.schema):
        te = Entry.objects.filter(source='ic', reference=ch.number, source_ref=f'{me}:{ch.pk}', status='posted').first()
        if te is not None:
            S.reverse_entry(te, on, None, f'Reversal of inter-company charge {ch.number}')
    S.reverse_entry(ch.entry, on, user, f'Reversal of inter-company charge {ch.number}')
    ch.status = 'reversed'
    ch.save(update_fields=['status'])
    return ch


def ic_balances(on, user=None):
    """per linked company: what it owes us and we owe it here, and the same seen from there (their currency and ours).
    user (v1.105.1): the side of a linked company the user is not a user of is not read – a note says so."""
    me = my_schema()
    here_cur = S.base_currency()
    out = []
    for link in IcLink.objects.filter(is_active=True):
        due_from = S.balance(link.due_from, on)
        due_to = -S.balance(link.due_to, on)
        net_here = r2(due_from - due_to)
        row = {'company': link.name, 'schema': link.schema, 'due_from': due_from, 'due_to': due_to, 'net_here': net_here}
        if not user_in(user, link.schema):   # as posting a charge and consolidating
            row['problem'] = 'Its books are shown only to users of that company.'
            out.append(row)
            continue
        try:
            from django.db import transaction as _tx
            with _tx.atomic(), schema_context(link.schema):
                back = IcLink.objects.filter(schema=me, is_active=True).first()
                their_cur = S.base_currency()
                if back is not None:
                    t_from = S.balance(back.due_from, on)
                    t_to = -S.balance(back.due_to, on)
                    net_there = r2(t_to - t_from)   # what they owe us as they see it, in their currency
                    rate = S.fx(here_cur, on) if their_cur != here_cur else Decimal(1)
                    row.update({'their_currency': their_cur, 'net_there': net_there, 'net_there_ours': r2(net_there / rate) if rate else D0})
                    row['difference'] = r2(net_here - row['net_there_ours'])
        except S.LedgerError as ex:
            row['problem'] = ex.message
        except Exception:   # noqa: BLE001  v1.105.1 a link to a company that is not on this server (deleted, mistyped): say so, not a crash
            row['problem'] = 'The linked company is not on this server.'
        out.append(row)
    return out


# ------------------------------------------------------------------ consolidation
PEGS = {'USD': Decimal('1'), 'AED': Decimal('3.6725'), 'SAR': Decimal('3.75'), 'QAR': Decimal('3.64'), 'OMR': Decimal('0.3845'),
        'BHD': Decimal('0.376'), 'JOD': Decimal('0.709')}   # v1.106.1 units per US dollar (central bank pegs)


def _fx_base(cur, on, rt='spot'):
    """v1.106.1 1 unit of cur in this company's currency on a date: the entered rate, else the US dollar pegs of the Gulf currencies
    (v1.106.4 of the rate type asked: spot, closing or average, as 1.105.5)"""
    base = S.base_currency()
    if cur == base:
        return Decimal(1)
    try:
        return S.fx(cur, on, rt)
    except S.LedgerError:
        if cur in PEGS and base in PEGS:
            return PEGS[base] / PEGS[cur]
        raise


def rate_between(cur, group_cur, on, rt='spot'):
    """v1.106.1 1 unit of cur in the group currency on a date, from the exchange rates of this (the parent) company"""
    if cur == group_cur:
        return Decimal(1)
    return _fx_base(cur, on, rt) / _fx_base(group_cur, on, rt)


def _rates(group_cur, cur, d0, d1):
    """(closing, average) – 1 unit of cur in the group currency, from the exchange rates of this (the parent) company"""
    if cur == group_cur:
        return Decimal(1), Decimal(1)

    def rate_on(on, rt='spot'):
        # v1.106.4 cur → group through this company's rates (1.106.1: any group currency, the Gulf pegs) of the rate type (1.105.5)
        return rate_between(cur, group_cur, on, rt)
    # v1.105.5 the month-end (closing) rate entered for the last month, as the revaluation uses it (else the daily rate)
    closing = rate_on(d1, 'closing')
    # the average: per month, the month-average rate entered, else the mean of that month's daily rates; then the mean of the months
    months, m = [], date(d0.year, d0.month, 1)
    while m <= d1:
        nxt = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
        months.append((max(m, d0), min(nxt - timedelta(days=1), d1)))
        m = nxt
    vals = []
    for a, b in months:
        if FxRate.objects.filter(currency=cur.upper(), rate_type='average', date__gte=date(b.year, b.month, 1), date__lte=b).exists():
            vals.append(rate_on(b, 'average'))
            continue
        pts = list(FxRate.objects.filter(currency=cur.upper(), rate_type='spot', date__gte=a, date__lte=b).values_list('date', flat=True))
        if pts:
            vals.append(sum((rate_on(x) for x in pts), D0) / len(pts))
    avg = (sum(vals, D0) / len(vals)) if vals else rate_on(d1)
    return closing, avg


def group_partner_ids(others):
    """v1.106.16 (QA 16/16) the customers / suppliers of this company that stand for the other companies of the group (`others`, schemas):
    Accounting › Inter-company companies and Inventory › Setup › Group companies"""
    ids = set()
    others = [o for o in others if o]
    if not others:
        return ids
    ids |= set(IcLink.objects.filter(schema__in=others, partner__isnull=False).values_list('partner_id', flat=True))
    IC = djapps.get_model('ZeoInventory', 'InterCompany') if djapps.is_installed('ZeoInventory') else None
    if IC is not None:
        try:
            with transaction.atomic():
                ids |= set(IC.objects.filter(other_schema__in=others).values_list('partner_id', flat=True))
        except Exception:   # noqa: BLE001 – Inventory tables not in this company
            pass
    return ids


def _with_group_partner(ids):
    """the lines booked against one of those customers / suppliers (the line's own partner, else the entry's)"""
    return Q(partner_id__in=ids) | Q(partner__isnull=True, entry__partner_id__in=ids)


def member_balances(schema, d0, d1, others=()):
    """{group code: (type, balance-sheet balance at d1 or income/expense movement d0–d1, Dr−Cr, intercompany, group part)} of one company;
    its currency. v1.106.16 (QA 16/16) group part: of an account that is not an inter-company account, what was booked against the
    customer / supplier of another company of the group (`others`) – the receivable / payable of a group sale or purchase and its income
    / expense. It is eliminated on consolidation like an inter-company account. Bank, cash and VAT are never part of it."""
    with schema_context(schema):
        cur = S.base_currency()
        out = defaultdict(lambda: [None, D0, False, D0])
        gp = group_partner_ids(others)
        # v1.106.0 the year-end entries of the period itself (and the reversals of a reopened year) are left out: a closed year is consolidated
        # as before its closing – income and expenses in the profit and loss, not already moved into retained earnings
        ye = Q(entry__journal__kind='closing', date__gte=d0, date__lte=d1)
        bs = S.lines(None, d1).filter(account__type__in=('asset', 'liability', 'equity')).exclude(ye)
        pl = S.lines(d0, d1).filter(account__type__in=('income', 'expense')).exclude(ye)
        # profit of earlier periods not closed into retained earnings: part of equity
        prior = S.lines(None, d0 - timedelta(days=1)).filter(account__type__in=('income', 'expense')).aggregate(d=Sum('debit'), c=Sum('credit'))
        for qs in (bs, pl):
            for r in qs.values('account__code', 'account__group_code', 'account__type', 'account__intercompany').annotate(d=Sum('debit'), c=Sum('credit')):
                code = r['account__group_code'] or r['account__code']
                o = out[code]
                o[0] = r['account__type']
                o[1] += r2((r['d'] or 0) - (r['c'] or 0))
                o[2] = o[2] or r['account__intercompany']
            if gp:   # v1.106.16 the group part: receivable / payable control accounts, income and expenses – not bank, cash, VAT or the rest
                part = (qs.filter(_with_group_partner(gp)).filter(account__intercompany=False)
                        .filter(Q(account__control__in=('receivable', 'payable')) | Q(account__type__in=('income', 'expense')))
                        .exclude(account__group__in=('tax', 'cash', 'bank')))
                for r in part.values('account__code', 'account__group_code').annotate(d=Sum('debit'), c=Sum('credit')):
                    out[r['account__group_code'] or r['account__code']][3] += r2((r['d'] or 0) - (r['c'] or 0))
        pr = r2((prior['d'] or 0) - (prior['c'] or 0))
        if pr:
            ret = S.account('retained')
            code = ret.group_code or ret.code
            out[code][0] = 'equity'
            out[code][1] += pr
        return cur, {k: tuple(v) for k, v in out.items()}


def member_equity_history(schema, d0, d1):
    """v1.106.1 the equity of a company by posting date, for historical rates: {group code: [(date, amount Dr−Cr)]} – the equity
    accounts up to d1 (the period's year-end entries left out, as in member_balances) and the profit of earlier periods not closed,
    which belongs to retained earnings, by the date it was earned"""
    with schema_context(schema):
        ye = Q(entry__journal__kind='closing', date__gte=d0, date__lte=d1)
        out = defaultdict(list)
        for r in (S.lines(None, d1).filter(account__type='equity').exclude(ye)
                  .values('account__code', 'account__group_code', 'date').annotate(d=Sum('debit'), c=Sum('credit'))):
            amt = r2((r['d'] or 0) - (r['c'] or 0))
            if amt:
                out[r['account__group_code'] or r['account__code']].append((r['date'], amt))
        ret = S.account('retained')
        rcode = ret.group_code or ret.code
        for r in (S.lines(None, d0 - timedelta(days=1)).filter(account__type__in=('income', 'expense'))
                  .values('date').annotate(d=Sum('debit'), c=Sum('credit'))):
            amt = r2((r['d'] or 0) - (r['c'] or 0))
            if amt:
                out[rcode].append((r['date'], amt))
        return dict(out)


def consolidate(g, d0, d1, user=None, currency=None, equity=None):
    """v1.106.1 currency: consolidate in another currency than the group's (the run's choice); equity: 'historical' (each equity
    posting at the rate of its date, IAS 21) or 'closing' – empty: the group's setting"""
    gcur = (currency or g.currency or 'AED').upper()[:3]
    eq_mode = equity or getattr(g, 'equity_rates', '') or 'historical'
    return _consolidate(g, d0, d1, user, gcur, eq_mode)


def _inv_code(role, default):
    """a stock account of the current company (Inventory › Setup › Accounts) as its group chart code"""
    code = default
    try:
        from ZeoInventory import services as IS
        a = IS.account(role)
        code = getattr(a, 'code', None) or (str(a) if a else default)
    except Exception:   # noqa: BLE001
        pass
    acc = GLAccount.objects.filter(code=code).first()
    return (acc.group_code or acc.code) if acc else code


def _group_goods(members, d0, d1, data, elim, grp_sales, rates_of, notes):
    """v1.107.2 (G13): a group sale of goods was eliminated only on the seller's revenue; its counterpart went to "Translation reserve and
    inter-company difference", the cost stayed in the cost of sales and the profit stayed in the buyer's stock. Now, for each company that
    delivered goods to another company of the group in the period (Inventory deliveries with a group link, cost on "Inter-company cost of
    sales"): Dr revenue (as before) / Cr cost of sales (the transfer price of what the buyer used or sold on) / Cr the buyer's stock (the
    unrealised profit – the seller's margin on what the buyer still holds at the end of the period)."""
    schemas = [str(m.get('schema') or '').strip() for m in members if str(m.get('schema') or '').strip()]
    SD = djapps.get_model('ZeoInventory', 'StockDoc') if djapps.is_installed('ZeoInventory') else None
    if SD is None:
        return
    for seller in schemas:
        R = grp_sales.get(seller, D0)
        if R <= 0:
            continue
        with schema_context(seller):
            try:
                with transaction.atomic():
                    buyers = set(SD.objects.filter(kind='delivery', status='posted', ic_link__isnull=False, date__range=(d0, d1),
                                                   ic_link__other_schema__in=schemas).values_list('ic_link__other_schema', flat=True))
            except Exception:   # noqa: BLE001 – no inventory in this company
                continue
            if not buyers:
                continue
            cogs = _inv_code('ic_cogs', '5070')
        C = data.get(cogs, {}).get('vals', {}).get(seller, D0)   # translated, debit
        if C <= 0:
            continue
        held, total = D0, D0
        inv = None
        for buyer in buyers:
            with schema_context(buyer):
                inv = inv or _inv_code('inventory', '1400')
                IC = djapps.get_model('ZeoInventory', 'InterCompany')
                from ZeoInventory.services import on_hand
                try:
                    with transaction.atomic():
                        pids = set(IC.objects.filter(other_schema=seller).values_list('partner_id', flat=True))
                        rec = defaultdict(lambda: [D0, D0])   # product: [qty, value]
                        for ln in (djapps.get_model('ZeoInventory', 'StockDocLine').objects
                                   .filter(doc__kind='receipt', doc__status='posted', doc__partner_id__in=pids, doc__date__range=(d0, d1))
                                   .select_related('product')):
                            q = Decimal(ln.base_qty or ln.qty or 0)
                            v = q * Decimal(ln.base_cost or ln.unit_cost or 0)
                            rec[ln.product_id][0] += q
                            rec[ln.product_id][1] += v
                        b_held = b_total = D0
                        for pid, (q, v) in rec.items():
                            if q <= 0:
                                continue
                            left = max(D0, min(q, on_hand(pid, on=d1)))
                            b_held += v * left / q
                            b_total += v
                        pending = SD.objects.filter(kind='receipt', status__in=('draft', 'checking', 'ready'), partner_id__in=pids).exists()
                except Exception:   # noqa: BLE001
                    b_held = b_total = D0
                    pending = True
            if b_total:
                held += b_held
                total += b_total
            elif pending:   # goods on the way (not received yet) are still the group's stock
                held += 1
                total += 1
        share = (held / total) if total else Decimal(1)
        margin = R - C
        urp = r2(margin * share) if margin > 0 else D0
        elim[cogs] -= r2(R - urp)
        data.setdefault(cogs, {'type': 'expense', 'vals': {}})
        if urp:
            elim[inv] -= urp
            data.setdefault(inv, {'type': 'asset', 'vals': {}})
        notes.append(f'{seller}: group sales {R:,.2f} at cost {C:,.2f} – cost of sales eliminated {r2(R - urp):,.2f}, unrealised profit in the '
                     f'buyers\' stock {urp:,.2f} ({share * 100:.0f} % of the goods still held).')


def _consolidate(g, d0, d1, user, gcur, eq_mode):
    """rows {code, name, type, per company translated, eliminations, consolidated}; the translation reserve balances the group"""
    members = [m for m in (g.members or []) if str(m.get('schema') or '').strip()]
    must(members, 'Add the companies of the group.')
    cols, data, notes = [], {}, []
    names = {}
    elim = defaultdict(lambda: D0)
    cta = D0
    cta_by = {}
    nci_elim, nci_eq, nci_pl = defaultdict(lambda: D0), D0, D0
    grp_sales, rates_of = defaultdict(lambda: D0), {}   # v1.107.2 (G13)
    for m in members:
        sc = m['schema'].strip()
        must(user_in(user, sc), f'You do not work in {m.get("name") or sc} – it cannot be consolidated by you.')
        cur, bal = member_balances(sc, d0, d1, others=[str(x.get('schema') or '').strip() for x in members if str(x.get('schema') or '').strip() != sc])
        closing, avg = _rates(gcur, cur, d0, d1)
        label = m.get('name') or company_name(sc)
        cols.append((sc, label, cur, closing, avg))
        hist = {}
        if eq_mode == 'historical' and cur != gcur:   # v1.106.1 equity at the rate of each posting date
            cache_ = {}

            def rate_at(on):
                if on not in cache_:
                    try:
                        cache_[on] = rate_between(cur, gcur, on)
                    except S.LedgerError:
                        cache_[on] = None
                return cache_[on]
            missing = set()
            for code, rows_ in member_equity_history(sc, d0, d1).items():
                t = D0
                for on, amt in rows_:
                    rt = rate_at(on)
                    if rt is None:
                        missing.add(on)
                        rt = closing
                    t += amt * rt
                hist[code] = r2(t)
            if missing:
                notes.append(f'{label}: no {cur} rate on or before {min(missing):%d/%m/%Y} – those equity postings at the closing rate.')
        tr_total = D0
        for code, (typ, amt, ic, grp) in bal.items():
            if not amt:
                continue
            rate = avg if typ in ('income', 'expense') else closing
            t = hist[code] if (typ == 'equity' and code in hist) else r2(amt * rate)
            data.setdefault(code, {'type': typ, 'vals': {}})['vals'][sc] = data.get(code, {}).get('vals', {}).get(sc, D0) + t
            tr_total += t
            if ic:
                elim[code] -= t
            elif grp:   # v1.106.16 (QA 16/16) a group sale / purchase on an ordinary account: its group part is eliminated too
                elim[code] -= r2(grp * rate)
                if typ == 'income':   # v1.107.2 (G13) the group sales of this company, for the cost and the unrealised profit below
                    grp_sales[sc] += -r2(grp * rate)
        rates_of[sc] = (closing, avg)
        cta -= tr_total   # translation difference of this company: the translated trial balance no longer adds up to 0
        cta_by[sc] = -r2(tr_total)
        # v1.94.0 (#230) a company owned less than 100 %: the outside shareholders' part of its equity and profit is the non-controlling interest
        try:
            share = Decimal(str(m.get('share') if m.get('share') not in (None, '') else 100))
        except Exception:   # noqa: BLE001
            share = Decimal(100)
        must(Decimal(0) < share <= Decimal(100), f'The ownership of {label} is between 0 and 100 %.')
        if share < 100:
            k = (Decimal(100) - share) / 100
            eq_ = D0
            pl_ = D0
            for code, vals in data.items():
                t = vals['vals'].get(sc, D0)
                if vals['type'] == 'equity':
                    nci_elim[code] -= r2(t * k)
                    eq_ += t
                elif vals['type'] in ('income', 'expense'):
                    pl_ += t
            nci_eq += r2(eq_ * k)
            nci_pl += r2(pl_ * k)
            notes.append(f'{label}: {share}% owned – {100 - share}% of its equity and profit is the non-controlling interest.')
        if cur != gcur:
            notes.append(f'{label}: {cur} → {gcur} at {closing:.6f} (closing, assets and liabilities) and {avg:.6f} (average, income and expenses); '
                         + ('equity at the rate of each posting date (historical).' if eq_mode == 'historical' else 'equity at the closing rate.'))
    try:   # v1.107.2 (G13) goods sold inside the group: their cost and the profit still in the buyer's stock
        _group_goods(members, d0, d1, data, elim, grp_sales, rates_of, notes)
    except Exception:   # noqa: BLE001 – the consolidation is shown; what is left stays in the inter-company difference
        import logging
        logging.getLogger(__name__).exception('group goods elimination')
    with schema_context(members[0]['schema'].strip()):
        for a in GLAccount.objects.all():
            names.setdefault(a.group_code or a.code, a.name)
    for a in GLAccount.objects.all():
        names[a.group_code or a.code] = names.get(a.group_code or a.code) or a.name
    ic_diff = r2(sum(elim.values(), D0))
    rows = []
    for code in sorted(data):
        d = data[code]
        tot = r2(sum(d['vals'].values(), D0))
        e = r2(elim.get(code, D0) + nci_elim.get(code, D0))
        rows.append({'code': code, 'name': names.get(code, code), 'type': d['type'], 'vals': d['vals'], 'total': tot, 'elim': e, 'cons': r2(tot + e)})
    if nci_eq or nci_pl:   # v1.94.0 (#230) Cr non-controlling interest; Dr the subsidiaries' equity (above) and the profit attributable to it
        nci_code = getattr(g, 'nci_code', '') or '3950'
        rows.append({'code': nci_code, 'name': 'Non-controlling interest', 'type': 'equity', 'vals': {}, 'total': D0, 'elim': r2(nci_eq + nci_pl),
                     'cons': r2(nci_eq + nci_pl), 'nci': True})
        if nci_pl:
            rows.append({'code': nci_code + 'P', 'name': 'Profit for the period attributable to the non-controlling interest', 'type': 'equity', 'vals': {},
                         'total': D0, 'elim': -nci_pl, 'cons': -nci_pl, 'nci': True})
    if r2(cta) or ic_diff:   # each company's translation difference in its column; what the eliminations leave in the eliminations column
        vals = {k: v for k, v in cta_by.items() if v}
        rows.append({'code': g.cta_code, 'name': 'Translation reserve and inter-company difference', 'type': 'equity', 'vals': vals,
                     'total': r2(sum(vals.values(), D0)), 'elim': -ic_diff, 'cons': r2(cta - ic_diff), 'cta': r2(cta), 'ic_diff': -ic_diff})
    return cols, rows, notes, r2(cta), -ic_diff
