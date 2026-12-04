"""
Asset reports for the report centre (DashboardManagement/reports.py conventions, v1.12.0):
`def r_x(run): return columns, rows`; rows are limited to the branches the user may see (asset branch, else
the holder's branch) and carry src(asset) for the drill-down.
"""
from decimal import Decimal

from . import services as S
from .models import AllocationExtra, AssetDamage, AssetDisposal, AssetLoss, AssetProfile, MaintenanceRecord, MaintenanceSchedule, RecoveryInstalment


def _h():
    from DashboardManagement import reports as R
    return R


def _assets(run):
    """[(asset, profile, holder allocation, shared)] the user may see."""
    A = S.Asset()
    assets = list(A.objects.select_related('asset_type').order_by('name', 'id'))
    S.ensure_profiles(assets)
    prof = {p.asset_id: p for p in AssetProfile.objects.all()}
    emp = {a.asset_id: a for a in S.Allocation().objects.filter(returned_date__isnull=True).select_related(
        'employee__emp_branch_id', 'employee__emp_dept_id', 'employee__emp_desgntn_id', 'employee__emp_ctgry_id')}
    from .models import SharedAllocation
    sh = {s.asset_id: s for s in SharedAllocation.objects.filter(returned_date__isnull=True)}
    out = []
    for a in assets:
        p, h, s = prof.get(a.pk), emp.get(a.pk), sh.get(a.pk)
        b = (p.branch_id if p else None) or (h.employee.emp_branch_id_id if h else (s.branch_id if s else None))
        if run.branches is not None and (((b or 0) not in run.branches) if getattr(run, 'branch_strict', False)   # v1.106.9 (F4) picked: an
                                         else (b is not None and b not in run.branches)):                     # asset without a branch under "No branch"
            continue
        out.append((a, p, h, s, b))
    return out


def _branch_names():
    from django.apps import apps
    return dict(apps.get_model('OrganisationManager', 'brnch_mstr').objects.values_list('id', 'branch_name'))


def r_asset_register(run):
    R = _h()
    names = _branch_names()
    # v1.12.0: the report centre fills an open end date with 31-12-2999 for reports without a period – book value is as of today then
    on = run.date_to if run.date_to and run.date_to.year < 2999 else run.today
    rows = []
    cards_ = _cards()
    for a, p, h, s, b in _assets(run):
        st = S.effective_status(a, p)
        cost = S.money(p.purchase_cost)
        bv = Decimal(0) if a.status == 'disposed' else S.book_value(p, a, on)
        cd = cards_.get(a.pk)   # v1.105.6 with Asset Management: its depreciation and revaluations, as the books have them
        acc_ = (S.money(cd.accumulated) - S.money(cd.value_adjust)) if cd is not None else cost - bv
        rows.append({'code': p.asset_code, 'name': a.name, 'type': a.asset_type.name, 'serial': a.serial_number, 'branch': names.get(b, ''),
                     'location': p.location, 'status': S.STATUS_LABEL.get(st, st), 'condition': R.nice(a.condition),
                     'held_by': R.full_name(h.employee) if h else (S.holder_label_shared(s) if s else ''),
                     'purchased': a.purchase_date, 'vendor': p.vendor, 'cost': R.money(cost), 'method': p.get_depreciation_method_display(),
                     'life': str(p.useful_life_months) if p.depreciation_method != 'none' else '', 'accumulated': R.money(acc_ if a.status != 'disposed' else cost),
                     'book_value': R.money(bv), 'warranty_end': p.warranty_end or '', **R.src(a), '_emp': h.employee_id if h else None})
    return [('code', 'Asset code', 'text'), ('name', 'Asset', 'text'), ('type', 'Type', 'text'), ('serial', 'Serial number', 'text'),
            ('branch', 'Branch', 'text'), ('location', 'Location', 'text'), ('status', 'Status', 'text'), ('condition', 'Condition', 'text'),
            ('held_by', 'Held by', 'text'), ('purchased', 'Purchase date', 'date'), ('vendor', 'Vendor', 'text'), ('cost', 'Cost', 'number'),
            ('method', 'Depreciation', 'text'), ('life', 'Life (months)', 'text'),   # v1.12.0: text so the report does not total the lives
            ('accumulated', 'Accumulated depreciation', 'number'),
            ('book_value', 'Book value', 'number'), ('warranty_end', 'Warranty ends', 'date')], rows


def r_maintenance_due(run):
    R = _h()
    vis = {a.pk: (a, p) for a, p, h, s, b in _assets(run)}
    rows = []
    for sc in MaintenanceSchedule.objects.filter(active=True, asset_id__in=vis.keys()):
        a, p = vis[sc.asset_id]
        due = S.schedule_due(sc, p, run.today)
        if run.date_to and sc.next_due_date and sc.next_due_date > run.date_to and not due:
            continue
        rows.append({'code': p.asset_code, 'asset': a.name, 'plan': sc.title, 'every': f'{sc.interval_value} {sc.get_interval_type_display().lower()}',
                     'last_done': sc.last_done_date or '', 'next_due': sc.next_due_date or '',
                     'next_reading': float(sc.next_due_reading) if sc.next_due_reading is not None else '',
                     'reading_now': float(p.meter_reading) if p.meter_reading is not None else '',
                     'state': {'overdue': 'Overdue', 'due': 'Due soon'}.get(due, 'Planned'), 'vendor': sc.vendor,
                     'estimate': R.money(sc.estimated_cost), **R.src(a)})
    for m in MaintenanceRecord.objects.filter(status='open', asset_id__in=vis.keys()):
        a, p = vis[m.asset_id]
        rows.append({'code': p.asset_code, 'asset': a.name, 'plan': f'{m.number} – {m.description[:60]}', 'every': '', 'last_done': '',
                     'next_due': m.start_date, 'next_reading': '', 'reading_now': '', 'state': 'In maintenance', 'vendor': m.vendor,
                     'estimate': R.money(m.cost), **R.src(a)})
    order = {'Overdue': 0, 'In maintenance': 1, 'Due soon': 2, 'Planned': 3}
    rows.sort(key=lambda r: (order.get(r['state'], 9), str(r['next_due'])))
    return [('code', 'Asset code', 'text'), ('asset', 'Asset', 'text'), ('plan', 'Plan / work', 'text'), ('every', 'Every', 'text'),
            ('last_done', 'Last done', 'date'), ('next_due', 'Next due', 'date'), ('next_reading', 'Due at reading', 'number'),
            ('reading_now', 'Reading now', 'number'), ('state', 'State', 'text'), ('vendor', 'Vendor', 'text'), ('estimate', 'Estimated cost', 'number')], rows


def r_assets_by_employee(run):
    R = _h()
    rows = []
    qs = S.Allocation().objects.filter(run.emp_q(), returned_date__isnull=True).select_related(
        'asset__asset_type', 'employee__emp_branch_id', 'employee__emp_dept_id', 'employee__emp_desgntn_id', 'employee__emp_ctgry_id')
    extras = {x.allocation_id: x for x in AllocationExtra.objects.filter(allocation_id__in=qs.values('id'))}
    prof = {p.asset_id: p for p in AssetProfile.objects.filter(asset_id__in=qs.values('asset_id'))}
    for a in qs:
        x, p = extras.get(a.pk), prof.get(a.asset_id)
        overdue = bool(x and x.expected_return_date and x.expected_return_date < run.today)
        rows.append({**R.emp_cols(a.employee), 'code': p.asset_code if p else '', 'asset': a.asset.name, 'type': a.asset.asset_type.name,
                     'serial': a.asset.serial_number, 'since': a.assigned_date, 'expected': x.expected_return_date if x and x.expected_return_date else '',
                     'overdue': 'Yes' if overdue else 'No', 'ack': x.get_ack_status_display() if x else 'Not required',
                     'book_value': R.money(S.book_value(p, a.asset)) if p else 0, **R.src(a), '_cell': {'asset': R.src(a.asset)}})
    rows.sort(key=lambda r: (r['employee'], r['asset']))
    return R.EMP_COLS + [('code', 'Asset code', 'text'), ('asset', 'Asset', 'text'), ('type', 'Type', 'text'), ('serial', 'Serial number', 'text'),
                         ('since', 'Since', 'date'), ('expected', 'Expected back', 'date'), ('overdue', 'Overdue', 'text'),
                         ('ack', 'Receipt confirmed', 'text'), ('book_value', 'Book value', 'number')], rows


def r_asset_recovery(run):
    R = _h()
    E = S.Emp()
    vis = set(run.all_employees.values_list('id', flat=True))
    names = dict(S.Asset().objects.values_list('id', 'name'))
    rows = []
    for model, kind in ((AssetDamage, 'Damage'), (AssetLoss, 'Loss')):
        date_f = 'damage_date' if model is AssetDamage else 'loss_date'
        for o in model.objects.exclude(status='rejected').filter(run.in_period(date_f)):
            if o.employee_id and o.employee_id not in vis:
                continue
            if not o.employee_id and run.branches is not None:
                continue
            e = E.objects.filter(pk=o.employee_id).select_related('emp_branch_id', 'emp_dept_id', 'emp_desgntn_id', 'emp_ctgry_id').first()
            inst = RecoveryInstalment.objects.filter(source_type=kind.lower(), source_id=o.pk)
            pending = sum((i.amount for i in inst if i.status == 'pending'), Decimal(0))
            rows.append({**R.emp_cols(e), 'number': o.number, 'kind': kind, 'asset': names.get(o.asset_id, ''), 'date': getattr(o, date_f),
                         'cost': R.money(o.repair_cost if model is AssetDamage else o.book_value), 'responsibility': o.get_responsibility_display(),
                         'method': o.get_recovery_method_display(), 'to_recover': R.money(o.recovery_amount), 'recovered': R.money(o.recovered_amount),
                         'outstanding': R.money(pending), 'instalments_left': sum(1 for i in inst if i.status == 'pending'),
                         'status': o.get_status_display(), '_cell': {'asset': {'_m': 'OrganisationManager.Asset', '_id': o.asset_id}}})
    rows.sort(key=lambda r: str(r['date']))
    return R.EMP_COLS + [('number', 'Record', 'text'), ('kind', 'Type', 'text'), ('asset', 'Asset', 'text'), ('date', 'Date', 'date'),
                         ('cost', 'Repair cost / book value', 'number'), ('responsibility', 'Responsibility', 'text'), ('method', 'Recovery', 'text'),
                         ('to_recover', 'To recover', 'number'), ('recovered', 'Recovered', 'number'), ('outstanding', 'Outstanding', 'number'),
                         ('instalments_left', 'Instalments left', 'number'), ('status', 'Status', 'text')], rows


def r_asset_disposals(run):
    R = _h()
    vis = {a.pk: (a, p) for a, p, h, s, b in _assets(run)}
    rows = []
    for d in AssetDisposal.objects.filter(asset_id__in=vis.keys()).exclude(status='cancelled').filter(run.in_period('disposal_date')):
        a, p = vis[d.asset_id]
        rows.append({'number': d.number, 'code': p.asset_code, 'asset': a.name, 'type': a.asset_type.name, 'method': d.get_method_display(),
                     'date': d.disposal_date, 'buyer': d.buyer, 'cost': R.money(p.purchase_cost), 'book_value': R.money(d.book_value),
                     'value': R.money(d.value), 'gain_loss': R.money(d.gain_loss),
                     'result': 'Gain' if d.gain_loss > 0 else ('Loss' if d.gain_loss < 0 else '–'), 'status': d.get_status_display(), **R.src(a)})
    return [('number', 'Disposal', 'text'), ('code', 'Asset code', 'text'), ('asset', 'Asset', 'text'), ('type', 'Type', 'text'),
            ('method', 'Method', 'text'), ('date', 'Date', 'date'), ('buyer', 'Buyer', 'text'), ('cost', 'Cost', 'number'),
            ('book_value', 'Book value', 'number'), ('value', 'Sale / scrap value', 'number'), ('gain_loss', 'Gain / loss', 'number'),
            ('result', 'Result', 'text'), ('status', 'Status', 'text')], rows


def r_asset_verification(run):
    """v1.18.0: periodic physical verification – overdue / due in the period, and the result of the last check."""
    R = _h()
    days = S.M('AssetPlus', 'AssetPlusSettings').get().verification_days
    bn = _branch_names()
    rows = []
    for a, p, h, s, b in _assets(run):
        nxt = S.verification_next_due(p, a) if days else None
        if run.date_to and nxt and nxt > run.date_to and p.last_verified_result not in ('not_found', 'damaged'):
            continue
        state = 'Not scheduled' if not nxt else ('Overdue' if nxt < run.today else 'Due')
        if p.last_verified_result in ('not_found', 'damaged'):
            state = 'Exception'
        rows.append({'code': p.asset_code, 'asset': a.name, 'branch': bn.get(b, ''), 'location': p.location,
                     'held_by': S.person(h.employee) if h else (S.holder_label_shared(s) if s else 'In store'),
                     'last_verified': p.last_verified_on or '', 'result': S.VERIFY_RESULTS.get(p.last_verified_result, 'Never verified'),
                     'by': S.user_label(p.last_verified_by_id) if p.last_verified_by_id else '', 'next_due': nxt or '', 'state': state, **R.src(a)})
    order = {'Exception': 0, 'Overdue': 1, 'Due': 2}
    rows.sort(key=lambda r: (order.get(r['state'], 9), str(r['next_due'])))
    return [('code', 'Asset code', 'text'), ('asset', 'Asset', 'text'), ('branch', 'Branch', 'text'), ('location', 'Location', 'text'),
            ('held_by', 'Held by', 'text'), ('last_verified', 'Last verified', 'date'), ('result', 'Result', 'text'), ('by', 'Verified by', 'text'),
            ('next_due', 'Next verification', 'date'), ('state', 'State', 'text')], rows


# ------------------------------------------------------------------ v1.105.6 fixed-asset schedule and depreciation forecast (Asset Management)
def _cards():
    """v1.106.13 (QA 12, B12-07): every card – the assets are chosen by _assets (the asset's branch, else the holder's); the card, its
    additions, depreciation and disposals then follow the asset. Before, they were filtered again by the card's own branch, so under a
    branch the schedule's opening cost was 51,400.00 for the three branches against 145,600.00 for the company"""
    from zeo.appkit.engine import SCOPE_BRANCHES as _SB
    tok = _SB.set(None)
    try:
        return _cards_()
    finally:
        _SB.reset(tok)


def _cards_():
    try:
        from django.apps import apps
        Card = apps.get_model('ZeoAssets', 'AssetCard')
    except LookupError:
        return {}
    return {c.hr_asset_id: c for c in Card.objects.select_related('category')}


def _events(card, disposals):
    from zeo.appkit.engine import SCOPE_BRANCHES as _SB
    tok = _SB.set(None)   # v1.106.13 (B12-07) the asset's movements follow the asset (see _cards)
    try:
        return _events_(card, disposals)
    finally:
        _SB.reset(tok)


def _events_(card, disposals):
    """(date, kind, cost, adjust, accumulated) of one asset: purchase, additions, opening depreciation, runs, revaluations / impairments,
    part disposals and the disposal – the movements of the schedule"""
    from django.apps import apps
    D0 = Decimal(0)
    CC = apps.get_model('ZeoAssets', 'CapitalCost')
    DL = apps.get_model('ZeoAssets', 'DepreciationLine')
    PD = apps.get_model('ZeoAssets', 'PartDisposal')
    adds = list(CC.objects.filter(card=card, capitalised=True).values_list('date', 'amount'))
    parts = list(PD.objects.filter(card=card))
    runs = list(DL.objects.filter(card=card, run__status='posted').values_list('run__period_to', 'amount'))
    try:
        RV = apps.get_model('ZeoLedger', 'AssetReval')
        revs = [(r.date, r.kind, r.new_value - r.book_value) for r in RV.objects.filter(card_id=card.pk, status='posted')]
    except LookupError:
        revs = []
    start = card.capitalised_on or card.purchase_date
    original = S.money(card.purchase_cost) - sum((S.money(x[1]) for x in adds), D0) + sum((S.money(x.cost_out) for x in parts), D0)
    ev = [(start, 'add', original, D0, D0)]
    ev += [(dt, 'add', S.money(a), D0, D0) for dt, a in adds]
    opening_acc = S.money(card.accumulated) + sum((S.money(x.acc_out) for x in parts), D0) - sum((S.money(x[1]) for x in runs), D0)
    if opening_acc:
        ev.append((card.depreciated_to and min(card.depreciated_to, start) or start, 'opening', D0, D0, opening_acc))
    ev += [(dt, 'dep', D0, D0, S.money(a)) for dt, a in runs]
    ev += [(dt, 'impair' if k == 'impairment' else 'reval', D0, S.money(x), D0) for dt, k, x in revs]
    other = S.money(card.value_adjust) + sum((S.money(x.adjust_out) for x in parts), D0) - sum((S.money(x[2]) for x in revs), D0)
    if other:   # an impairment entered without the books: dated when the card last changed
        ev.append((card.updated_at.date(), 'impair', D0, other, D0))
    ev += [(x.date, 'out', -S.money(x.cost_out), -S.money(x.adjust_out), -S.money(x.acc_out)) for x in parts]
    ev.sort(key=lambda e: (e[0], e[1] == 'out'))
    dsp = disposals.get(card.hr_asset_id)
    if dsp is not None:
        c = sum((e[2] for e in ev if e[0] <= dsp), D0)
        a = sum((e[3] for e in ev if e[0] <= dsp), D0)
        acc = sum((e[4] for e in ev if e[0] <= dsp), D0)
        ev = [e for e in ev if e[0] <= dsp] + [(dsp, 'out', -c, -a, -acc)]
    return ev


def r_asset_schedule(run):
    """Fixed-asset schedule (IAS 16.73(e)) per category for the period: cost – opening, additions, revaluations, impairments, disposals,
    closing; accumulated depreciation – opening, charge, disposals, closing; net book value at both ends"""
    R = _h()
    D0 = Decimal(0)
    cards = _cards()
    if not cards:
        return [('category', 'Category', 'text')], []
    d0 = run.date_from or run.today.replace(month=1, day=1)
    d1 = run.date_to if run.date_to and run.date_to.year < 2999 else run.today
    disposals = dict(AssetDisposal.objects.filter(status='approved').values_list('asset_id', 'disposal_date'))
    vis = {a.pk for a, p, h, s, b in _assets(run)}
    keys = ('cost_open', 'additions', 'revaluations', 'impairments', 'disposals', 'cost_close', 'acc_open', 'charge', 'acc_out', 'acc_close')
    by = {}
    for hid, c in cards.items():
        if hid not in vis or not c.category.capitalise:
            continue
        r = by.setdefault(c.category_id, dict({k: D0 for k in keys}, category=f'{c.category.name} ({c.category.code})'))
        for dt, kind, dc, da, dacc in _events(c, disposals):
            if dt < d0:
                r['cost_open'] += dc + da
                r['acc_open'] += dacc
            elif dt <= d1:
                if kind == 'add':
                    r['additions'] += dc
                elif kind == 'reval':
                    r['revaluations'] += da
                elif kind == 'impair':
                    r['impairments'] += da
                elif kind == 'out':
                    r['disposals'] += dc + da
                    r['acc_out'] += dacc
                else:
                    r['charge'] += dacc
    rows = []
    for r in sorted(by.values(), key=lambda x: x['category']):
        r['cost_close'] = r['cost_open'] + r['additions'] + r['revaluations'] + r['impairments'] + r['disposals']
        r['acc_close'] = r['acc_open'] + r['charge'] + r['acc_out']
        out = {'category': r['category']}
        out.update({k: R.money(r[k]) for k in keys})
        out['nbv_open'] = R.money(r['cost_open'] - r['acc_open'])
        out['nbv_close'] = R.money(r['cost_close'] - r['acc_close'])
        rows.append(out)
    return [('category', 'Category', 'text'), ('cost_open', 'Cost – opening', 'number'), ('additions', 'Additions', 'number'),
            ('revaluations', 'Revaluations', 'number'), ('impairments', 'Impairments', 'number'), ('disposals', 'Disposals', 'number'),
            ('cost_close', 'Cost – closing', 'number'), ('acc_open', 'Depreciation – opening', 'number'), ('charge', 'Charge for the period', 'number'),
            ('acc_out', 'On disposals', 'number'), ('acc_close', 'Depreciation – closing', 'number'), ('nbv_open', 'Book value – opening', 'number'),
            ('nbv_close', 'Book value – closing', 'number')], rows


def r_asset_forecast(run):
    """Depreciation forecast: each asset's depreciation month by month for the period (from the next month not yet depreciated), on the
    rules the run uses – book value over the life left"""
    import copy
    from datetime import date as _d, timedelta
    R = _h()
    D0 = Decimal(0)
    try:
        from ZeoAssets import services as AS
        from ZeoAssets.app import app as aapp
    except Exception:   # noqa: BLE001
        return [('code', 'Asset code', 'text')], []
    st = aapp.settings()
    d0 = run.date_from or run.today
    d1 = run.date_to if run.date_to and run.date_to.year < 2999 else _d(d0.year + 1, d0.month, 1) - timedelta(days=1)
    months = []
    m = _d(d0.year, d0.month, 1)
    while m <= d1 and len(months) < 24:
        months.append(m)
        m = _d(m.year + (m.month == 12), m.month % 12 + 1, 1)
    vis = {a.pk for a, p, h, s, b in _assets(run)}
    rows = []
    for hid, c in _cards().items():
        if hid not in vis or c.status in ('disposed', 'cwip') or c.method in ('none', 'units') or not c.category.capitalise:
            continue
        x = copy.copy(c)
        row = {'code': c.code, 'name': c.name, 'category': c.category.code, 'book_value': R.money(AS.nbv(c))}
        total = D0
        for mo in months:
            end = AS.month_end(mo)
            if x.depreciated_to and x.depreciated_to >= end:
                row[f'm{mo:%Y%m}'] = R.money(D0)
                continue
            _, _, amt, _ = AS.depreciation_for(x, mo, end, st)
            x.accumulated = AS.money(x.accumulated) + amt
            x.depreciated_to = end
            row[f'm{mo:%Y%m}'] = R.money(amt)
            total += amt
        row['total'] = R.money(total)
        row['book_value_end'] = R.money(AS.nbv(x))
        rows.append(row)
    cols = [('code', 'Asset code', 'text'), ('name', 'Asset', 'text'), ('category', 'Category', 'text'), ('book_value', 'Book value now', 'number')]
    cols += [(f'm{mo:%Y%m}', f'{mo:%b %Y}', 'number') for mo in months]
    cols += [('total', 'Total', 'number'), ('book_value_end', 'Book value at the end', 'number')]
    return cols, rows


# key: (title, section, description, function, default period, rights) – same shape as DashboardManagement.reports.REPORTS
REPORTS = {
    'asset-register': ('Asset register (book value)', 'Requests & exits', 'Every asset with code, branch, status, holder, cost, accumulated depreciation and book value on the period end date.',
                       r_asset_register, None, ['view_asset', 'view_assetreport']),
    'asset-maintenance-due': ('Maintenance due', 'Requests & exits', 'Maintenance plans overdue, due soon or planned in the period, and assets now in maintenance.',
                              r_maintenance_due, 'next90', ['view_asset', 'view_maintenancerecord']),
    'assets-by-employee': ('Assets by employee', 'Requests & exits', 'Assets each employee holds now, with expected return date, overdue flag and receipt confirmation.',
                           r_assets_by_employee, None, ['view_assetallocation']),
    'asset-recovery': ('Damage and loss recovery', 'Requests & exits', 'Damage and loss records with responsibility, amount to recover, recovered by payroll and outstanding.',
                       r_asset_recovery, 'year', ['view_assetdamage', 'view_assetloss', 'view_asset']),
    'asset-verification': ('Asset verification due', 'Requests & exits', 'Periodic physical verification: assets overdue or due in the period, exceptions (not found / damaged) and the last check.',
                           r_asset_verification, 'next90', ['view_asset', 'verify_asset']),
    'asset-schedule': ('Fixed-asset schedule', 'Requests & exits', 'Per category for the period: cost (opening, additions, revaluations, impairments, disposals, closing), '
                       'accumulated depreciation (opening, charge, disposals, closing) and book value – the note to the financial statements (IAS 16).',
                       r_asset_schedule, 'year', ['view_asset']),
    'asset-forecast': ('Depreciation forecast', 'Requests & exits', 'Each asset\'s depreciation month by month for the period ahead, on the rules of the runs '
                       '(book value over the life left), with the book value at the end.', r_asset_forecast, 'year', ['view_asset']),
    'asset-disposals': ('Disposals – gain / loss', 'Requests & exits', 'Assets sold, scrapped, donated or written off with book value, value received and gain or loss.',
                        r_asset_disposals, 'year', ['view_asset', 'view_assetdisposal']),
}
REPORT_MODELS = {
    'asset-register': {'OrganisationManager.Asset'}, 'asset-maintenance-due': {'OrganisationManager.Asset'},
    'assets-by-employee': {'OrganisationManager.AssetAllocation', 'OrganisationManager.Asset', 'EmpManagement.emp_master'},
    'asset-recovery': {'OrganisationManager.Asset', 'EmpManagement.emp_master'}, 'asset-disposals': {'OrganisationManager.Asset'},
    'asset-verification': {'OrganisationManager.Asset'}, 'asset-schedule': {'OrganisationManager.Asset'}, 'asset-forecast': {'OrganisationManager.Asset'},
}
