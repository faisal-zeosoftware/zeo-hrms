"""ZEO POS on the app kit (v1.94.0 – v1.97.0): the set-up and back-office registers (stores, registers, payment methods, cashiers, reasons,
shifts, receipts, gift cards, requests, commission, F&B and growth set-up), the home dashboard and the till API (api.py)."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone

from zeo.appkit.engine import Act, App, AppError, Reg, d, today
from zeo.appkit.engine import ids_link   # v1.106.16 (QA 12) cards open exactly what they count

from . import services as S
from .models import (ROLES, CashMove, Cashier, Combo, CommissionRun, Driver, Feedback, Floor, GiftCard, KitchenTicket, LoyaltyMember, LoyaltyTier,
                     ModifierGroup, PayMethod, POSEvent, POSFile, POSSequence, POSSettings, Promotion, Provider, Reason, Register, Replenish, Royalty, Sale,
                     SaleLine, SalePayment, Shift, Station, Store, StoreGroup, StoreItem, SyncBatch, Table, Voucher, Wastage,
                     Brand, InvoiceRequest, MenuInfo, MenuSchedule, OrderType, PosCategory, Prompt, QuickKeyPage, Reservation)
from .packs import PACKS

PAGE = '/main-sidebar/zeo-pos/'

app = App(
    label='ZeoPOS', slug='zeo-pos', title='POS', settings_model=POSSettings, sequence_model=POSSequence, event_model=POSEvent, file_model=POSFile,
    roles=ROLES, role_prefix='pos_', manager_role='pos_manager', packs=PACKS,
    pack_labels={k: v['label'] for k, v in PACKS.items()}, pack_descriptions={k: v['description'] for k, v in PACKS.items()},
    industry_from_company={'RET': 'retail', 'TRD': 'retail', 'FNB': 'food', 'HC': 'retail', 'OTH': 'retail'},
    pack_models={'method': (PayMethod, 'code'), 'reason': (Reason, 'code')},
    links=(('ZeoInventory', 'Inventory', 'Each sale takes its items out of the store\'s warehouse (a return puts them back); kits take their components; '
                                         'counts, transfers and goods receipts of the store are done in Inventory.'),
           ('ZeoLedger', 'Accounting', 'The Z report posts one summarised tax invoice and credit note per shift with the takings into each payment method\'s '
                                       'clearing account, cash over / short, paid in and out, safe drops; credit sales get their own invoice.'),
           ('ZeoSales', 'Sales', 'Credit sales follow Sales › credit control (limit, hold, days); customers are the shared business partners.'),
           ('ZeoCRM', 'CRM', 'One customer record with CRM and Sales: purchase history and loyalty at the till.'),
           ('ZeoMfg', 'Manufacturing', 'Phase 3: a menu item\'s default BOM is its recipe – each sale takes the ingredients out of stock.')),
    page=PAGE,
)
app.settings_fields = ('currency', 'walkin_customer', 'prices_include_vat', 'receipt_language', 'receipt_footer', 'receipt_footer_ar', 'full_invoice_above',
                       'return_days', 'receipt_barcode', 'own_barcode_prefix', 'refund_to_original', 'cashier_discount', 'supervisor_discount', 'blind_close', 'over_short_account', 'giftcard_account',
                       'storecredit_account', 'deposit_account', 'tips_account', 'sync_minutes', 'offline_hours', 'offline_stop_hours', 'offline_refund_limit',
                       'offline_giftcard_limit', 'alert_voids', 'alert_refunds', 'alert_discount_pct', 'punch_attendance', 'commission_component', 'staff_discount',
                       'staff_meal_account', 'service_charge_pct', 'service_charge_account', 'tips_to_staff', 'tourist_refund', 'b2c_einvoice',
                       # v1.98.0
                       'quick_cash', 'tip_percents', 'idle_minutes', 'order_tags', 'tag_required', 'discount_needs_customer', 'void_needs_customer',
                       'dinein_needs_table', 'kitchen_after_payment', 'salesperson_required', 'drawer_limit', 'day_starts_at', 'short_numbers', 'kot_language',
                       'kot_sort', 'kot_default_mods', 'eod_count_required', 'eod_print', 'eod_email', 'receipt_logo', 'forecast_days', 'lead_days', 'cover_days',
                       # v1.99.0
                       'display_welcome', 'display_welcome_ar', 'display_thanks', 'display_thanks_ar', 'cash_rounding', 'rounding_all', 'rounding_account',
                       'close_max_diff', 'gs1', 'quick_notes', 'tip_after_payment', 'alert_nosales', 'alert_lines', 'alert_emails', 'report_emails', 'report_freq',
                       'ticket_prefix', 'repair_days', 'repair_item')

MGR = ('pos_manager',)
SUP = ('pos_manager', 'pos_supervisor')
CASH = ('pos_manager', 'pos_supervisor', 'pos_cashier')
VIEW = ('pos_supervisor', 'pos_cashier', 'pos_viewer')
ALL = ('pos_manager', 'pos_supervisor', 'pos_cashier', 'pos_viewer')


def run(fn):
    try:
        return fn()
    except S.POSError as e:
        raise AppError(e.message, e.field, data=e.data)


def tbl(label, cols, rows):
    return {'name': '_' + label.lower().replace(' ', '_')[:30], 'label': label, 'columns': [{'key': k, 'label': lb, 'type': t} for k, lb, t in cols], 'rows': rows}


def money(x):
    return float(x or 0)


try:
    from ZeoInventory.models import Warehouse as _Wh
    app.option('warehouses', lambda: _Wh.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), _Wh)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoMasters.models import PriceBook as _PB, Product as _Product, ProductCategory as _Cat
    app.option('items', lambda: _Product.objects.filter(is_active=True, is_sold=True), lambda x: f'{x.number} {x.name}' + (f' · {x.code}' if x.code and x.code != x.number else ''), ('number', 'name', 'code', 'barcode'), _Product)   # v1.107.2 (G14)
    app.option('price-books', lambda: _PB.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), _PB)
    app.option('categories', lambda: _Cat.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), _Cat)
except Exception:   # noqa: BLE001
    pass
try:
    from ZeoLedger.models import Journal as _J
    app.option('journals', lambda: _J.objects.filter(is_active=True, kind__in=('cash', 'bank')), lambda x: f'{x.code} {x.name}', ('code', 'name'), _J)
except Exception:   # noqa: BLE001
    pass
try:
    from EmpManagement.models import emp_master as _E
    app.option('employees', lambda: _E.objects.filter(is_active=True), lambda x: f'{x.emp_code} {x.emp_first_name} {x.emp_last_name or ""}'.strip(),
               ('emp_code', 'emp_first_name', 'emp_last_name'), _E)
except Exception:   # noqa: BLE001
    pass
try:
    from UserManagement.models import CustomUser as _U
    app.option('users', lambda: _U.objects.filter(is_active=True), lambda x: x.email or x.username, ('email', 'username'), _U)   # v1.101.2 (no first / last name on users – 500)
except Exception:   # noqa: BLE001
    pass
app.option('stores', lambda: Store.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), Store)
app.option('registers', lambda: Register.objects.filter(is_active=True).select_related('store'), lambda x: str(x), ('code', 'name', 'store__code'), Register)
app.option('cashiers', lambda: Cashier.objects.filter(is_active=True), lambda x: x.name, ('name',), Cashier)
app.option('methods', lambda: PayMethod.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), PayMethod)
app.option('reasons', lambda: Reason.objects.filter(is_active=True), lambda x: f'{x.get_kind_display()}: {x.name}', ('code', 'name'), Reason)
app.option('floors', lambda: Floor.objects.filter(is_active=True), lambda x: str(x), ('name',), Floor)
app.option('tiers', lambda: LoyaltyTier.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), LoyaltyTier)
app.option('store-groups', lambda: StoreGroup.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), StoreGroup)
app.option('members', lambda: LoyaltyMember.objects.filter(is_active=True).select_related('customer'), lambda x: str(x), ('card_no', 'customer__name'), LoyaltyMember)
app.provide('pos.stores', lambda: Store.objects.all(), lambda x: str(x), ('code', 'name'))


# ------------------------------------------------------------------ stores and registers
def store_check(o, request, old):
    o.code = (o.code or '').upper().strip()
    if not o.code:
        raise AppError('Enter the store code.', 'code')
    if o.warehouse_id is None:
        raise AppError('Choose the warehouse the store sells from (Inventory).', 'warehouse')
    if old is None and o.branch_id and (o.emirate or 'DU') == 'DU':   # v1.106.9 (bulk test gap 4): a new store takes its branch's emirate
        try:
            from ZeoLedger.services import branch_emirate
            o.emirate = branch_emirate(o.branch_id) or o.emirate or 'DU'
        except Exception:
            pass


def store_extra(o, request):
    t = today()
    sales = Sale.objects.filter(store=o, status='done', business_date=t)
    regs = [{'register': str(r), 'layout': r.get_layout_display(), 'theme': r.get_theme_display(), 'open': bool(r.shifts.filter(status='open').exists()),
             'last_sync': d(r.last_sync), 'waiting': r.waiting, 'blocked': 'Blocked' if r.blocked else ''} for r in o.registers.all()]
    low = S.replenish_lines(o)
    out = {'totals': {'currency': S.settings().currency, 'subtotal': money(sales.aggregate(v=Sum('subtotal'))['v']), 'tax': money(sales.aggregate(v=Sum('vat'))['v']),
                      'total': money(sales.aggregate(v=Sum('total'))['v'])},
           'tables': [tbl('Registers', [('register', 'Register', 'text'), ('layout', 'Layout', 'text'), ('theme', 'Theme', 'text'), ('open', 'Shift open', 'bool'),
                                        ('last_sync', 'Last sync', 'text'), ('waiting', 'Waiting', 'number'), ('blocked', 'Blocked', 'text')], regs)]}
    if low:
        out['tables'].append(tbl('Below the reorder level', [('name', 'Item', 'text'), ('on_hand', 'On hand', 'number'), ('min', 'Reorder level', 'number'),
                                                            ('qty', 'Suggested', 'number')], low))
    out['warnings'] = [f'{len(low)} items below the store\'s reorder level – press "Request stock".'] if low else []
    unposted = Sale.objects.filter(store=o, status='done', stock_ref='', lines__product__track_stock=True).distinct().count()
    if unposted:
        out['warnings'].append(f'{unposted} receipt(s) could not take their stock (not enough stock and the warehouse does not allow negative stock) – '
                               'they stand; see POS › Reports › voids and approvals, receive the stock, then "Post stock again" on the shift. '
                               'Allow negative stock on the store\'s warehouse in Inventory so the tills never wait for it.')
    return out


def a_request_stock(o, request, f):
    lines = S.replenish_lines(o)
    if not lines:
        return {'message': 'Nothing is below the reorder level.'}
    r = Replenish.objects.create(store=o, date=today(), lines=lines, number=app.next_number('replenish', 'RQ', on=today()), created_by=request.user)
    return {'message': f'Request {r.number} with {len(lines)} items made – send it to Inventory.', 'open': f'r/replenish/{r.pk}'}


def a_labels(o, request, f):
    from ZeoMasters.models import Product
    ids = f.ids('items')
    ps = list(Product.objects.filter(pk__in=ids)) if ids else [si.product for si in o.items.select_related('product').filter(markdown_price__isnull=False)]
    if not ps:
        raise AppError('Choose the items (or give items a markdown price first).', 'items')
    rows = S.label_rows(o, ps)
    StoreItem.objects.filter(store=o, product__in=ps).update(label_printed=timezone.now())
    return {'message': f'{len(rows)} shelf labels ready.', 'data': {'labels': rows}, 'open': f'labels?store={o.pk}&items={",".join(str(p.pk) for p in ps)}'}


def reg_defaults(o, request):
    if o.store_id and not o.series:
        o.series = f'{o.store.code}-{o.code}'.upper()
        if len(o.series) > 12:   # v1.101.0 the series holds 12 characters: a store and a register code of 6+ each gave "text too long"
            import re as _re
            sc, rc = _re.sub(r'[^A-Z0-9]', '', o.store.code.upper()), _re.sub(r'[^A-Z0-9]', '', o.code.upper())
            o.series = (sc[:max(3, 11 - len(rc[-6:]))] + '-' + rc[-6:])[:12]


def reg_check(o, request, old):
    o.code = (o.code or '').upper().strip()
    if not o.code:
        raise AppError('Enter the register code.', 'code')
    dup = Register.objects.filter(series=o.series).exclude(pk=o.pk).first() if o.series else None
    if dup:
        raise AppError(f'Receipt series {o.series} is used by {dup}.', 'series')
    if o.printer in ('escpos', 'epos', 'webprnt') and not (o.printer_address or '').strip():
        raise AppError("Enter the printer's IP address on the shop network.", 'printer_address')
    if o.printer == 'escpos' and not (o.store.hub_url if o.store_id else ''):
        raise AppError('Printing through the store hub needs the hub address in the store (POS › Stores).', 'printer')
    if o.label_route == 'escpos' and not (o.label_printer or '').strip():
        raise AppError("Enter the label printer's IP address.", 'label_printer')
    if o.label_route == 'escpos' and not (o.store.hub_url if o.store_id else ''):
        raise AppError('Printing labels through the store hub needs the hub address in the store.', 'label_route')
    # v1.99.0 the pole display and the cash machine
    if o.pole_route == 'hub' and not ((o.pole_port or '').strip() and (o.store.hub_url if o.store_id else '')):
        raise AppError("A pole display on the hub PC needs its serial port (e.g. COM3) and the store's hub address.", 'pole_port')
    if o.pole_route == 'printer' and o.printer not in ('escpos', 'bt', 'epos'):
        raise AppError('A pole through the receipt printer needs a printer that takes ESC/POS (store hub, Bluetooth or Epson).', 'pole_route')
    o.pole_cols = max(16, min(40, o.pole_cols or 20))
    if o.cash_machine and not (o.cash_machine_url or '').startswith(('https://', 'http://')):
        raise AppError("Enter the cash machine's address, e.g. https://192.168.1.50", 'cash_machine_url')
    from .phase6 import keep_secret
    keep_secret(o)


def station_check(o, request, old):
    o.code = (o.code or '').upper().strip()
    if o.printer_route and not (o.printer_address or '').strip():
        raise AppError("Enter the KOT printer's IP address on the shop network.", 'printer_address')
    if o.printer_route == 'escpos' and not (o.store.hub_url if o.store_id else ''):
        raise AppError('A KOT printer through the store hub needs the hub address in the store (POS › Stores).', 'printer_route')
    if not o.printer_route and not o.screen:
        raise AppError('Give the station a KOT printer, a kitchen screen or both.', 'screen')
    o.copies = max(1, min(5, o.copies or 1))


def reg_extra(o, request):
    sh = o.shifts.filter(status='open').first()
    out = {'warnings': []}
    if o.blocked:
        out['warnings'].append(f'Blocked: {o.blocked_reason}. Its sales are refused until a manager unblocks it.')
    if o.last_sync and o.last_sync < timezone.now() - timedelta(hours=S.settings().offline_hours):
        out['warnings'].append(f'Not synced since {timezone.localtime(o.last_sync):%d/%m %H:%M}.')
    if sh:
        out['tables'] = [tbl('Open shift (X report)', [('k', 'Figure', 'text'), ('v', 'Value', 'text')],
                             [{'k': k.replace('_', ' '), 'v': v if not isinstance(v, float) else __import__('zeo.money', fromlist=['fmt']).fmt(v)} for k, v in S.shift_report(sh).items() if not isinstance(v, list)])]
    b = SyncBatch.objects.filter(register=o)[:10]
    if b:
        out.setdefault('tables', []).append(tbl('Uploads', [('at', 'When', 'text'), ('received', 'Received', 'number'), ('saved', 'Saved', 'number'),
                                                            ('dup', 'Already saved', 'number'), ('failed', 'Failed', 'number')],
                                                [{'at': d(x.at), 'received': x.received, 'saved': x.saved, 'dup': x.duplicates, 'failed': x.failed} for x in b]))
    return out


def a_pair(o, request, f):
    """a device key for the offline register (phase 2): shown once, kept as a hash"""
    k = o.new_key()
    o.device_name = f.s('device')[:80]
    o.save(update_fields=['device_key_hash', 'device_name'])
    app.event('register', o.pk, f'Device key made for {o.device_name or "a device"}.', request.user)
    return {'message': f'Device key for {o}: {k} – enter it once in the register app; it is not shown again.'}


def a_block(o, request, f):
    o.blocked, o.blocked_reason = True, f.s('reason')[:200]
    o.device_key_hash = ''
    o.save(update_fields=['blocked', 'blocked_reason', 'device_key_hash'])
    S.audit('block', f'Register {o} blocked: {o.blocked_reason}.', request.user, o.pk)
    return {'message': f'{o} is blocked – its device key no longer works.'}


def a_unblock(o, request, f):
    o.blocked, o.blocked_reason = False, ''
    o.save(update_fields=['blocked', 'blocked_reason'])
    S.audit('block', f'Register {o} unblocked.', request.user, o.pk)
    return {'message': f'{o} is unblocked – pair the device again.'}


# ------------------------------------------------------------------ cashiers
def cashier_check(o, request, old):
    # v1.107.10 (manual QA on 1.107.9): the cashier's login is the employee's own login – "User required." although the employee
    # chosen has one; the user had to find the same person twice
    if not o.user_id and o.employee_id:
        o.user_id = getattr(o.employee, 'users_id', None)
    if not o.user_id:
        raise AppError('Choose the login of the cashier – or an employee who has a login.', 'user')
    if not o.name:
        o.name = (o.user.get_full_name() if o.user_id else '')[:60] or 'Cashier'


def a_badge(o, request, f):
    try:
        S.set_badge(o, f.s('badge'))
    except S.POSError as e:
        raise AppError(str(e), 'badge')
    S.audit('badge', f'Badge of {o.name} set by {request.user}.', request.user, o.pk)
    return {'message': f'Badge of {o.name} set – the cashier can sign in by scanning it.'}


def a_store_links(o, request, f):
    tok = S.store_token(o)
    from django.db import connection
    base = f'/pos-shop/{connection.schema_name}/{tok}'
    return {'message': f'Online ordering: {base} · Pickup screen: /pos-board/{connection.schema_name}/{tok}'
                       + ('' if o.online_orders else ' (switch on "online ordering page" to take orders)'),
            'data': {'shop': base, 'board': f'/pos-board/{connection.schema_name}/{tok}'}}


def a_go_link(o, request, f):
    tok = S.store_token(o)
    from django.db import connection
    url = f'/pos-go/{connection.schema_name}/{tok}'
    return {'message': f'Scan & Go: {url} – print it as a QR code at the entrance (ZEO\'s web address in front).', 'data': {'go': url}}


def a_esl_link(o, request, f):
    from .phase6 import esl_link
    from django.db import connection
    url = f'/zeo-pos/api/public/esl/{esl_link(o)}/?schema={connection.schema_name}'
    return {'message': f'Shelf label feed: {url} (JSON; add &as=csv for a file; &since=<date-time> for the changes only). '
                       'Give it to the label system (Hanshow, SES-imagotag, Pricer …) – it collects the price changes.', 'data': {'esl': url}}


def a_display_link(o, request, f):
    from .phase6 import display_link
    from django.db import connection
    url = f'/pos-display/{connection.schema_name}/{display_link(o)}'
    return {'message': f'Customer screen: open {url} on the tablet or TV facing the customer (ZEO\'s web address in front).', 'data': {'display': url}}


def a_pin(o, request, f):
    pin = f.s('pin')
    if not (pin.isdigit() and 4 <= len(pin) <= 8):
        raise AppError('The PIN is 4 to 8 digits.', 'pin')
    o.set_pin(pin)
    o.failed_pins = 0
    o.save(update_fields=['pin_hash', 'failed_pins'])
    S.audit('pin', f'PIN of {o.name} set by {request.user}.', request.user, o.pk)
    return {'message': f'PIN of {o.name} set.'}


# ------------------------------------------------------------------ shifts
def shift_extra(o, request):
    rep = o.totals if o.status != 'open' and o.totals else S.shift_report(o)
    blind = o.blind and o.status == 'open' and not app.any(request, *SUP)
    rows = [{'k': k.replace('_', ' '), 'v': (f'{v:,.2f}' if isinstance(v, float) else v)} for k, v in rep.items() if not isinstance(v, list)
            and not (blind and k in ('expected_cash', 'over_short'))]
    out = {'tables': [tbl('Z report' if o.status != 'open' else 'X report', [('k', 'Figure', 'text'), ('v', 'Value', 'text')], rows),
                      tbl('Payment methods', [('name', 'Method', 'text'), ('count', 'Payments', 'number'), ('amount', 'Amount', 'number'), ('tips', 'Tips', 'number')],
                          rep.get('methods', [])),
                      tbl('VAT', [('rate', 'Rate', 'text'), ('net', 'Before VAT', 'number'), ('vat', 'VAT', 'number')], rep.get('vat_rates', []))]}
    if o.count:
        out['tables'].append(tbl('Cash count', [('k', 'Note / coin', 'text'), ('n', 'Number', 'number'), ('v', 'Value', 'number')],
                                 [{'k': k, 'n': n, 'v': float(Decimal(k) * n)} for k, n in sorted(o.count.items(), key=lambda kv: -float(kv[0]))]))
    if o.posting:
        out['tables'].append(tbl('Posted to Accounting', [('what', 'What', 'text'), ('number', 'Number', 'text'), ('amount', 'Amount', 'number')], o.posting))
    out['warnings'] = []
    if o.over_short:
        out['warnings'].append(f'Cash {"over" if o.over_short > 0 else "short"} by {abs(o.over_short):,.2f}.')
    if o.status == 'closed':
        out['warnings'].append('Counted – press "Post to Accounting".')
    return out


def a_close(o, request, f):
    count = f.j('count') if f.has('count') else None
    run(lambda: S.close_shift(o, count=count if isinstance(count, dict) else None, counted=f.n('counted', None) if hasattr(f, 'n') else f.s('counted'), user=request.user,
                              note=f.s('note'), manager=app.any(request, *MGR)))
    return {'message': f'Z {o.z_no} closed: counted {o.counted_cash:,.2f}, expected {o.expected_cash:,.2f}' +
                       (f', {"over" if o.over_short > 0 else "short"} {abs(o.over_short):,.2f}.' if o.over_short else ' – no difference.')}


def a_post(o, request, f):
    run(lambda: S.post_shift(o, request.user))
    return {'message': f'Posted: {o.invoice_ref}.'}


def _repost_lock(shift_id):
    from django.db import connection
    return f'zeo:pos:repost:{getattr(connection, "schema_name", "")}:{shift_id}'


def a_retry_stock(o, request, f):
    """v1.107.2 (QA 10/16) long=True: a shift of 894 receipts took 275 s in the request – now in the background (the screen shows the
    progress); one posting of a shift at a time (two clicks no longer post a receipt twice)"""
    from django.core.cache import cache
    if not cache.add(_repost_lock(o.pk), 1, 6 * 3600):
        return {'message': 'The receipts of this shift are already being posted to stock – refresh in a while.'}
    n = 0
    try:
        for s in Sale.objects.filter(shift=o, status='done', stock_ref='').order_by('pk'):
            if S.post_stock(s, request.user):
                n += 1
    finally:
        cache.delete(_repost_lock(o.pk))
    return {'message': f'{n} receipt(s) posted to stock.'}


# ------------------------------------------------------------------ receipts
def sale_extra(o, request):
    lines = [{'item': ln.name, 'qty': float(ln.qty), 'price': money(ln.price), 'discount': money(ln.discount), 'vat_rate': f'{ln.tax_rate.normalize():f}%',
              'net': money(ln.net), 'vat': money(ln.vat), 'total': money(ln.total), 'note': ' '.join(x for x in (ln.lot, ln.serial, ln.note, ln.promo) if x)}
             for ln in o.lines.all()]
    pays = [{'method': p.method.name, 'amount': money(p.amount), 'ref': p.reference, 'fx': f'{p.foreign_amount} {p.currency} @ {p.rate}' if p.currency else '',
             'tip': money(p.tip)} for p in o.payments.select_related('method')]
    out = {'totals': {'currency': S.settings().currency, 'subtotal': money(o.subtotal), 'discount': money(o.discount), 'tax': money(o.vat), 'total': money(o.total)},
           'tables': [tbl('Items', [('item', 'Item', 'text'), ('qty', 'Qty', 'number'), ('price', 'Price', 'number'), ('discount', 'Discount', 'number'),
                                    ('vat_rate', 'VAT %', 'text'), ('net', 'Before VAT', 'number'), ('vat', 'VAT', 'number'), ('total', 'Total', 'number'),
                                    ('note', 'Lot / serial / note', 'text')], lines),
                      tbl('Payments', [('method', 'Method', 'text'), ('amount', 'Amount', 'number'), ('ref', 'Reference', 'text'), ('fx', 'Foreign cash', 'text'),
                                       ('tip', 'Tip', 'number')], pays)]}
    rets = [{'number': r.number, 'date': d(r.at), 'total': money(r.total)} for r in o.returns.all()]
    if rets:
        out['tables'].append(tbl('Returns', [('number', 'Return', 'text'), ('date', 'When', 'text'), ('total', 'Amount', 'number')], rets))
    w = []
    if o.status == 'done' and not o.stock_ref and any(ln.product_id and ln.product.track_stock for ln in o.lines.select_related('product')):
        w.append('Stock not posted yet – see the history; the shift retries it.')
    if o.offline:
        w.append(f'Sold offline, uploaded {d(o.uploaded_at)}.')
    out['warnings'] = w
    return out


def a_ereceipt(o, request, f):
    from .growth import e_receipt_link
    link = e_receipt_link(o)
    if not link:
        raise AppError('The receipt has no customer mobile number.', 'customer_phone')
    return {'message': 'Open the WhatsApp link to send the receipt.', 'data': {'link': link}}


def a_deliver(o, request, f):
    o.delivered = True
    o.save(update_fields=['delivered'])
    if o.status == 'order':
        o.status = 'done'
        o.save(update_fields=['status'])
        S._complete(o, request.user)
    return {'message': f'{o.number} delivered / collected.'}


# ------------------------------------------------------------------ requests, wastage, commission
def a_rq_send(o, request, f):
    st = o.store
    if not st.warehouse_id:
        raise AppError(f'{st} has no warehouse.')
    if not [x for x in (o.lines or []) if x.get('product') and x.get('qty')]:
        raise AppError('Add the items and quantities first.', 'lines')
    try:
        from django.db import transaction
        from django.utils import timezone
        from ZeoInventory.models import Requisition, RequisitionLine
        from ZeoInventory.app import app as inv_app
        with transaction.atomic():   # v1.106.11 (field check): the requisition was made without its date and "for" – it always failed
            rq = Requisition.objects.create(number=inv_app.next_number('requisition', 'MR', on=timezone.localdate()), date=timezone.localdate(), warehouse_id=st.warehouse_id,
                                            charge_to=f'POS replenishment {o.number} – {st}'[:120], requested_by=request.user if request.user.is_authenticated else None,
                                            branch_id=getattr(st, 'branch_id', None) or getattr(st.warehouse, 'branch_id', None),
                                            note=f'POS replenishment {o.number} ({st})')
            for x in o.lines:
                if x.get('product') and x.get('qty'):
                    RequisitionLine.objects.create(requisition=rq, product_id=x['product'], qty=Decimal(str(x['qty'])), note=f'{st.code}')
        o.inventory_ref = rq.number or str(rq.pk)
    except AppError:
        raise
    except Exception as e:   # noqa: BLE001
        raise AppError(f'Inventory did not take the request: {e}')
    o.status = 'sent'
    o.save(update_fields=['status', 'inventory_ref'])
    return {'message': f'Sent to Inventory as requisition {o.inventory_ref}.'}


def a_waste(o, request, f):
    from .fnb import post_wastage
    run(lambda: post_wastage(o, request.user))
    return {'message': f'Wastage posted: {o.stock_ref}.'}


def wastage_defaults(o, request):
    if not o.number:
        o.number = app.next_number('wastage', 'WS', on=o)
    o.date = o.date or today()
    o.created_by = o.created_by or request.user


def cr_defaults(o, request):
    if not o.number:
        o.number = app.next_number('commission', 'CM', on=o)
    if not o.month:
        o.month = (today().replace(day=1) - timedelta(days=1)).replace(day=1)
    o.month = o.month.replace(day=1)


def a_cr_calc(o, request, f):
    o.lines = S.commission_lines(o.month)
    o.total = sum((Decimal(str(x['amount'])) for x in o.lines), Decimal(0))
    o.save(update_fields=['lines', 'total'])
    return {'message': f'{len(o.lines)} salespeople, commission {o.total:,.2f}.'}


def a_cr_approve(o, request, f):
    o.status, o.approved_by = 'approved', request.user
    o.save(update_fields=['status', 'approved_by'])
    return {'message': 'Approved.'}


def a_cr_send(o, request, f):
    run(lambda: S.send_commission(o, request.user))
    return {'message': f'Sent to Payroll › Monthly inputs ({S.settings().commission_component}).'}


def cr_extra(o, request):
    return {'tables': [tbl('Commission', [('name', 'Salesperson', 'text'), ('sales', 'Sales before VAT', 'number'), ('pct', '%', 'number'), ('amount', 'Commission', 'number')],
                           o.lines or [])]}


# ------------------------------------------------------------------ growth: royalty, members
def a_royalty(o, request, f):
    from .growth import royalty
    m = f.dt('month') or (today().replace(day=1) - timedelta(days=1))
    ry = run(lambda: royalty(o, m, request.user))
    return {'message': f'{ry.number}: royalty {ry.royalty:,.2f}, marketing {ry.marketing:,.2f} on net sales {ry.net_sales:,.2f}' +
                       (f' – invoice {ry.invoice_ref}.' if ry.invoice_ref else '.')}


def a_push(o, request, f):
    from ZeoMasters.models import Product
    from .growth import push_prices
    ps = list(Product.objects.filter(pk__in=f.ids('items')))
    if not ps:
        raise AppError('Choose the items.', 'items')
    price = f.n('price')   # v1.104.0 (checklist): a price that is not a number is a message, not a server error
    pct = f.n('pct')
    n = run(lambda: push_prices(list(o.stores.all()), ps, price=price, pct=pct, until=f.dt('until')))
    return {'message': f'{n} store prices set in {o}.'}


def member_defaults(o, request):
    if not o.card_no:
        o.card_no = app.next_number('member', 'LM')


def member_extra(o, request):
    from .growth import history
    mv = [{'at': d(m.at), 'kind': m.get_kind_display(), 'points': m.points, 'note': m.note} for m in o.moves.all()[:20]]
    return {'tables': [tbl('Points', [('at', 'When', 'text'), ('kind', 'What', 'text'), ('points', 'Points', 'number'), ('note', 'Note', 'text')], mv),
                       tbl('Last purchases', [('number', 'Receipt', 'text'), ('date', 'Date', 'text'), ('store', 'Store', 'text'), ('total', 'Total', 'number')],
                           history(o.customer))]}


def table_defaults(o, request):
    from .fnb import qr_token
    if o.pk:
        qr_token(o)


def a_qr(o, request, f):
    from .fnb import qr_token
    t = qr_token(o)
    return {'message': f'QR order link of table {o.code}: {app.page}order/{t}', 'data': {'token': t}}


def provider_check(o, request, old):
    if o.switched_on and not o.confirmed:
        raise AppError(f'{o.name} is switched on only when its interface and the contract are confirmed – tick "confirmed" first.', 'is_active')
    if o.switched_on and not o.settings_ref:
        raise AppError('Name the encrypted settings entry that holds the keys (the keys are never kept here).', 'settings_ref')


R = app.reg
# the till's back office
R(Reg('sale', Sale, 'Receipt', 'Receipts', 'Selling', cols=('number', 'at', 'store', 'register', 'cashier', 'kind', 'customer', 'total', 'status', 'offline'),
      form=(), manage=MGR, view=VIEW, create='none', search=('number', 'customer__name', 'customer_phone', 'client_uuid'),
      filters=('status', 'kind', 'store', 'register', 'cashier', 'offline', 'business_date', 'service'), title='number', subtitle='customer', extra=sale_extra,
      info=('business_date', 'subtotal', 'discount', 'vat', 'total', 'paid', 'change', 'tip', 'invoice_type', 'customer_name', 'customer_phone', 'customer_trn',
            'original', 'order_kind', 'deliver_on', 'deliver_to', 'delivered', 'stock_ref', 'ledger_ref', 'uploaded_at', 'approved_by', 'void_reason', 'note',
            'service', 'table', 'covers', 'service_charge', 'source', 'loyalty_earned', 'loyalty_used'),
      actions=[Act('ereceipt', 'Send e-receipt (WhatsApp)', a_ereceipt, lambda o, r: o.status == 'done' and bool(o.customer_phone)),
               Act('deliver', 'Delivered / collected', a_deliver, lambda o, r: o.order_kind and not o.delivered and app.any(r, *CASH), style='primary')],
      help='Every receipt of every register: items, VAT, payments, returns against it, stock and Accounting references. Sales are changed only by a return.'))
R(Reg('shift', Shift, 'Shift', 'Shifts (X / Z)', 'Selling', cols=('number', 'store', 'register', 'cashier', 'opened_at', 'closed_at', 'z_no', 'over_short', 'status'),
      form=('note',), manage=MGR, view=VIEW, create='none', search=('number', 'cashier__name'), filters=('status', 'store', 'register', 'cashier', 'business_date'),
      title='number', subtitle='register', extra=shift_extra, edit_when=lambda o: o.status == 'open',
      info=('business_date', 'opening_float', 'expected_cash', 'counted_cash', 'over_short', 'invoice_ref', 'posted_at', 'closed_offline', 'blind'),
      children=(('Cash in and out', 'cashmove', 'shift'), ('Receipts', 'sale', 'shift')),
      actions=[Act('close', 'Close (Z) – count the cash', a_close, lambda o, r: o.status == 'open' and app.any(r, *SUP), style='primary',
                   fields=(('counted', 'Cash counted (or count by notes on the till)', 'decimal', False), ('note', 'Note', 'text', False))),
               Act('post', 'Post to Accounting', a_post, lambda o, r: o.status == 'closed' and app.any(r, *MGR), style='primary',
                   confirm='One summarised invoice and credit note of the shift, the takings by payment method, over / short, paid in and out.'),
               Act('stock', 'Post stock again', a_retry_stock, lambda o, r: o.status != 'open' and app.any(r, *SUP), long=True)],
      help='Each cashier shift on a register: float, paid in and out, safe drops, the X report at any time, the Z report and the cash count at the close, then '
           'one posting to Accounting.'))
R(Reg('cashmove', CashMove, 'Cash in / out', 'Cash in and out', 'Selling', cols=('at', 'shift', 'kind', 'amount', 'reason', 'note', 'user'), form=(), manage=MGR,
      view=VIEW, create='none', child_of='shift', search=('note',), filters=('kind', 'reason'), title='kind', files=False))
R(Reg('giftcard', GiftCard, 'Gift card / store credit', 'Gift cards and store credit', 'Selling', cols=('code', 'kind', 'customer', 'initial', 'balance', 'status', 'expires'),
      form=('customer', 'expires', 'status'), manage=MGR, view=VIEW, create='none', search=('code', 'customer__name'), filters=('kind', 'status'), title='code',
      extra=lambda o, r: {'tables': [tbl('Moves', [('at', 'When', 'text'), ('amount', 'Amount', 'number'), ('note', 'Note', 'text')],
                                         [{'at': d(m.at), 'amount': money(m.amount), 'note': m.note} for m in o.moves.all()])]},
      help='Gift cards sold at the till and store credit given on returns: a liability until used (Accounting › the gift card and store credit accounts).'))
R(Reg('replenish', Replenish, 'Stock request', 'Stock requests', 'Store stock', cols=('number', 'store', 'date', 'status', 'inventory_ref'), form=('store', 'date', 'lines', 'note'),
      manage=SUP, view=VIEW, create=SUP, search=('number',), filters=('status', 'store'), title='number',
      tables={'lines': [('product', 'Item', 'opt', 'items'), ('qty', 'Quantity', 'decimal'), ('on_hand', 'On hand', 'decimal')]},
      actions=[Act('send', 'Send to Inventory', a_rq_send, lambda o, r: o.status == 'draft' and app.any(r, *SUP), style='primary')],
      help='Replenishment: the items below the store\'s reorder level, sent to Inventory as a requisition (a transfer from the main warehouse).'))
R(Reg('storeitem', StoreItem, 'Store item', 'Store items (levels, markdowns)', 'Store stock', cols=('store', 'product', 'min_qty', 'max_qty', 'markdown_price', 'markdown_until', 'shelf'),
      form=('store', 'product', 'min_qty', 'max_qty', 'markdown_price', 'markdown_until', 'shelf'), manage=SUP, view=VIEW, create=SUP, search=('product__name', 'product__barcode'),
      filters=('store',), title='product', files=False, deletable=True,
      help='Per store: the reorder level and fill-up quantity, a markdown price until a date, the shelf. Counts, transfers and goods receipts are done in Inventory.'))
R(Reg('wastage', Wastage, 'Wastage', 'Wastage', 'Store stock', cols=('number', 'store', 'date', 'reason', 'status', 'stock_ref'), form=('store', 'date', 'reason', 'lines'),
      manage=SUP, view=VIEW, create=CASH, search=('number',), filters=('status', 'store'), title='number', defaults=wastage_defaults, edit_when=lambda o: o.status == 'draft',
      tables={'lines': [('product', 'Item', 'opt', 'items'), ('qty', 'Quantity', 'decimal'), ('note', 'Note', 'text')]},
      actions=[Act('post', 'Post (write off stock)', a_waste, lambda o, r: o.status == 'draft' and app.any(r, *SUP), style='primary')]))
R(Reg('commission', CommissionRun, 'Commission', 'Commission (Payroll)', 'Staff', cols=('number', 'month', 'total', 'status', 'sent_at'), form=('month',),
      manage=MGR, view=MGR, create=MGR, search=('number',), filters=('status',), title='number', defaults=cr_defaults, extra=cr_extra,
      edit_when=lambda o: o.status == 'draft',
      actions=[Act('calc', 'Work out', a_cr_calc, lambda o, r: o.status == 'draft', style='primary'),
               Act('approve', 'Approve', a_cr_approve, lambda o, r: o.status == 'draft' and o.lines and app.any(r, *MGR)),
               Act('send', 'Send to Payroll', a_cr_send, lambda o, r: o.status == 'approved' and app.any(r, *MGR), style='primary')],
      help='The commission of each salesperson on the month\'s sales before VAT, sent to Payroll › Monthly inputs (component ZCOMM).'))
# set-up
R(Reg('store', Store, 'Store', 'Stores', 'Setup', cols=('code', 'name', 'branch', 'warehouse', 'price_book', 'emirate', 'mode', 'is_active'),
      form=('code', 'name', 'name_ar', 'branch', 'warehouse', 'price_book', 'emirate', 'address', 'address_ar', 'phone', 'trn', 'mode', 'hub_url', 'cash_journal',
            'safe_journal', 'default_customer', 'open_from', 'open_to', 'online_orders', 'delivery_fee', 'min_order', 'scan_go', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('emirate', 'mode', 'is_active'), title='name', check=store_check, extra=store_extra,
      children=(('Registers', 'register', 'store'), ('Store items', 'storeitem', 'store'), ('Floors', 'floor', 'store'), ('Kitchen stations', 'station', 'store')),
      actions=[Act('links', 'Online ordering and pickup screen links', a_store_links, lambda o, r: app.any(r, *MGR)),
               Act('golink', 'Scan & Go link (QR for the entrance)', a_go_link, lambda o, r: o.scan_go and app.any(r, *MGR)),
               Act('esl', 'Shelf label feed (electronic shelf labels)', a_esl_link, lambda o, r: app.any(r, *MGR)),
               Act('request', 'Request stock', a_request_stock, lambda o, r: app.any(r, *SUP)),
               Act('labels', 'Shelf labels', a_labels, lambda o, r: app.any(r, *SUP), fields=(('items', 'Items (empty: the markdowns)', 'opt-multi:items', False),))],
      help='A store sells from one Inventory warehouse at its own price list, in an emirate (VAT return), with its registers, till cash and safe in Accounting.'))
R(Reg('register', Register, 'Register', 'Registers', 'Setup', cols=('store', 'code', 'name', 'layout', 'theme', 'series', 'last_no', 'last_sync', 'blocked', 'is_active'),
      form=('store', 'code', 'name', 'layout', 'theme', 'series', 'price_book', 'price_mode', 'default_tax', 'vat_treatment', 'categories', 'pos_categories', 'start_category', 'methods',
            'order_types', 'receipt_print', 'printer', 'printer_address', 'paper_mm', 'drawer', 'scanner', 'scale', 'scale_prefix', 'scale_link', 'scale_baud',
            'customer_display', 'display_mode', 'display_lang', 'pole_route', 'pole_protocol', 'pole_baud', 'pole_port', 'pole_cols',
            'terminal', 'cash_machine', 'cash_machine_url', 'cash_machine_user', 'cash_machine_secret',
            'label_route', 'label_printer', 'label_lang', 'label_size', 'label_dpi', 'is_backup_hub', 'is_active'),
      manage=MGR, view=ALL, child_of='store', search=('code', 'name'), filters=('store', 'layout', 'theme', 'blocked'), title='name', defaults=reg_defaults,
      check=reg_check, extra=reg_extra, info=('last_no', 'device_name', 'last_seen', 'last_sync', 'waiting', 'blocked_reason'),
      children=(('Shifts', 'shift', 'register'),),
      actions=[Act('pair', 'Pair a device (offline register)', a_pair, lambda o, r: not o.blocked and app.any(r, *MGR), fields=(('device', 'Device name', 'text', False),),
                   confirm='A new key: the old device stops syncing until the new key is entered.'),
               Act('block', 'Block (lost or stolen)', a_block, lambda o, r: not o.blocked and app.any(r, *MGR), style='danger', fields=(('reason', 'Why', 'text', True),)),
               Act('unblock', 'Unblock', a_unblock, lambda o, r: o.blocked and app.any(r, *MGR)),
               Act('display', 'Customer screen link (separate screen)', a_display_link, lambda o, r: o.customer_display and o.display_mode == 'device' and app.any(r, *MGR))],
      help='A till: its layout and theme, its own receipt series (so offline sales never clash), printer, drawer, scanner, scale, customer display and card terminal.'))
R(Reg('method', PayMethod, 'Payment method', 'Payment methods', 'Setup', cols=('code', 'name', 'kind', 'journal', 'currency', 'rate', 'offline_ok', 'is_active'),
      form=('code', 'name', 'name_ar', 'kind', 'journal', 'currency', 'rate', 'opens_drawer', 'gives_change', 'allows_tip', 'needs_reference', 'offline_ok', 'kiosk',
            'stores', 'sequence', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('kind', 'is_active'), title='name', files=False,
      help='Each method posts its takings into its own clearing account in Accounting: the till cash, the card clearing account the card settlement clears, '
           'the gift card and store credit liabilities.'))
R(Reg('cashier', Cashier, 'Cashier', 'Cashiers', 'Setup', cols=('name', 'user', 'employee', 'role', 'discount_limit', 'commission_pct', 'language', 'is_active'),
      form=('user', 'employee', 'name', 'role', 'stores', 'discount_limit', 'layout', 'theme', 'language', 'commission_pct', 'training', 'is_active'),
      manage=MGR, view=SUP, search=('name', 'user__email'), filters=('role', 'is_active'), title='name', check=cashier_check, files=False,
      actions=[Act('pin', 'Set the PIN', a_pin, lambda o, r: app.any(r, *MGR), style='primary', fields=(('pin', 'New PIN (4–8 digits)', 'password', True),)),
               Act('badge', 'Set the badge', a_badge, lambda o, r: app.any(r, *MGR), fields=(('badge', 'Scan or type the badge code', 'text', True),))],
      help='A cashier signs in at the till with the PIN; a supervisor or manager PIN approves discounts above the limit, price changes, voids and refunds.'))
app.regs['cashier'].filled = ('user',)   # v1.107.10 filled from the employee's login
R(Reg('reason', Reason, 'Reason', 'Reasons', 'Setup', cols=('code', 'name', 'kind', 'restock', 'is_active'), form=('code', 'name', 'name_ar', 'kind', 'restock', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('kind', 'is_active'), title='name', files=False, deletable=True))
# phase 3 – F&B set-up
R(Reg('floor', Floor, 'Floor', 'Floors', 'Restaurant', cols=('store', 'name', 'sequence', 'is_active'), form=('store', 'name', 'name_ar', 'sequence', 'is_active'),
      manage=MGR, view=ALL, child_of='store', search=('name',), filters=('store',), title='name', files=False, children=(('Tables', 'table', 'floor'),)))
R(Reg('table', Table, 'Table', 'Tables', 'Restaurant', cols=('floor', 'code', 'seats', 'shape', 'status', 'is_active'), form=('floor', 'code', 'seats', 'shape', 'x', 'y', 'is_active'),
      manage=MGR, view=ALL, child_of='floor', search=('code',), filters=('floor', 'status'), title='code', files=False,
      actions=[Act('qr', 'QR ordering link', a_qr, lambda o, r: app.any(r, *SUP))]))
R(Reg('station', Station, 'Kitchen station', 'Kitchen stations', 'Restaurant',
      cols=('store', 'code', 'name', 'screen', 'printer_route', 'printer_address', 'all_items', 'target_minutes', 'is_active'),
      form=('store', 'code', 'name', 'categories', 'pos_categories', 'all_items', 'screen', 'printer_route', 'printer_address', 'paper_mm', 'copies', 'target_minutes', 'is_active'),
      manage=MGR, view=ALL, child_of='store', search=('code', 'name'), filters=('store', 'printer_route'), title='name', files=False, check=station_check,
      help='Category-wise KOT and kitchen screen: the items of the chosen categories go to this station – its KOT printer, its kitchen screen or both '
           '(e.g. KITCHEN: food, BAR: drinks, PASTRY: desserts); an item in the categories of two stations goes to both. Empty categories: everything '
           'not routed elsewhere. "Every item" makes an expo / pass station that gets the whole order. Items taken off after they were sent print a CANCEL KOT.'))
R(Reg('modifier', ModifierGroup, 'Modifier group', 'Modifiers', 'Restaurant', cols=('name', 'required', 'min_choose', 'max_choose', 'is_active'),
      form=('name', 'name_ar', 'required', 'min_choose', 'max_choose', 'options', 'products', 'is_active'), manage=MGR, view=ALL, search=('name',), filters=('required',),
      title='name', files=False, tables={'options': [('name', 'Option', 'text'), ('name_ar', 'Arabic', 'text'), ('price', 'Extra price', 'decimal'),
                                                       ('product', 'Takes stock of', 'opt', 'items'), ('qty', 'Quantity', 'decimal')]}))
R(Reg('combo', Combo, 'Combo', 'Combos', 'Restaurant', cols=('product', 'is_active'), form=('product', 'groups', 'is_active'), manage=MGR, view=ALL,
      search=('product__name',), filters=(), title='product', files=False,
      tables={'groups': [('name', 'Choice', 'text'), ('choose', 'Choose', 'int'), ('items', 'Items (ids, comma)', 'text'), ('extra', 'Extra price', 'decimal')]}))
R(Reg('driver', Driver, 'Driver', 'Drivers', 'Restaurant', cols=('store', 'name', 'phone', 'is_active'), form=('store', 'name', 'phone', 'employee', 'is_active'),
      manage=MGR, view=ALL, search=('name',), filters=('store',), title='name', files=False))
R(Reg('ticket', KitchenTicket, 'Kitchen ticket', 'Kitchen tickets', 'Restaurant', cols=('sent_at', 'sale', 'station', 'course', 'status', 'ready_at'), form=(), manage=MGR,
      view=ALL, create='none', search=('sale__number',), filters=('status', 'station'), title='sale', files=False))
# phase 4 – growth set-up
R(Reg('promotion', Promotion, 'Promotion', 'Promotions', 'Growth', cols=('code', 'name', 'kind', 'value', 'start', 'end', 'coupon', 'used', 'is_active'),
      form=('code', 'name', 'name_ar', 'kind', 'value', 'buy_qty', 'get_qty', 'get_pct', 'min_amount', 'products', 'categories', 'stores', 'groups', 'start', 'end', 'days',
            'time_from', 'time_to', 'coupon', 'members_only', 'tier', 'priority', 'stackable', 'max_uses', 'next_order', 'next_valid_days', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name', 'coupon'), filters=('kind', 'is_active'), title='name', files=False,
      help='% or amount off, fixed price, buy X get Y, mix and match (N for a price), bundles, % off the bill, happy hour (days and times), coupons, members and tiers.'))
R(Reg('tier', LoyaltyTier, 'Loyalty tier', 'Loyalty tiers', 'Growth', cols=('code', 'name', 'from_spend', 'points_per_aed', 'discount_pct', 'birthday_points', 'is_active'),
      form=('code', 'name', 'name_ar', 'from_spend', 'points_per_aed', 'discount_pct', 'birthday_points', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'),
      filters=(), title='name', files=False, help='Points per AED before VAT; 100 points = 1 AED at the till; points expire after 12 months.'))
R(Reg('member', LoyaltyMember, 'Loyalty member', 'Loyalty members', 'Growth', cols=('card_no', 'customer', 'tier', 'points', 'spend_12m', 'birthday', 'is_active'),
      form=('customer', 'card_no', 'tier', 'birthday', 'consent_messages', 'is_active'), manage=SUP, view=ALL, create=CASH, search=('card_no', 'customer__name', 'customer__mobile'),
      filters=('tier', 'is_active'), title='card_no', subtitle='customer', defaults=member_defaults, extra=member_extra, info=('points', 'spend_12m', 'joined')))
R(Reg('voucher', Voucher, 'Voucher', 'Vouchers', 'Growth', cols=('code', 'member', 'amount', 'percent', 'expires', 'used_sale', 'reason'),
      form=('code', 'member', 'amount', 'percent', 'min_amount', 'expires', 'reason'), manage=MGR, view=ALL, search=('code',), filters=('reason',), title='code', files=False))
R(Reg('group', StoreGroup, 'Store group', 'Store groups and franchises', 'Growth', cols=('code', 'name', 'franchise', 'franchisee', 'royalty_pct', 'is_active'),
      form=('code', 'name', 'stores', 'franchise', 'franchisee', 'royalty_pct', 'marketing_pct', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'),
      filters=('franchise',), title='name', files=False, children=(('Royalties', 'royalty', 'group'),),
      actions=[Act('royalty', 'Royalty invoice of a month', a_royalty, lambda o, r: o.franchise and app.any(r, *MGR), fields=(('month', 'A day of the month', 'date', False),)),
               Act('push', 'Push prices to the stores', a_push, lambda o, r: app.any(r, *MGR),
                   fields=(('items', 'Items', 'opt-multi:items', True), ('price', 'New price', 'decimal', False), ('pct', 'or % change', 'decimal', False),
                           ('until', 'Until', 'date', False)))]))
R(Reg('royalty', Royalty, 'Royalty', 'Royalties', 'Growth', cols=('number', 'group', 'month', 'net_sales', 'royalty', 'marketing', 'status', 'invoice_ref'), form=(),
      manage=MGR, view=MGR, create='none', child_of='group', search=('number',), filters=('status',), title='number', files=False))
R(Reg('feedback', Feedback, 'Feedback', 'Customer feedback', 'Growth', cols=('at', 'sale', 'rating', 'comment'), form=(), manage=MGR, view=ALL, create='none',
      search=('comment',), filters=('rating',), title='sale', files=False))
R(Reg('provider', Provider, 'Provider', 'Providers (integrations)', 'Growth', cols=('kind', 'name', 'confirmed', 'switched_on', 'commission_pct'),
      form=('kind', 'name', 'code', 'stores', 'settings_ref', 'pay_method', 'commission_pct', 'confirmed', 'switched_on', 'note'), manage=MGR, view=MGR,
      search=('name', 'code'), filters=('kind', 'switched_on'), title='name', check=provider_check, files=False,
      help='Card terminals, Tabby and Tamara, delivery apps, Shopify and WooCommerce, tourist VAT refund, WhatsApp: each stays off until its interface and contract are '
           'confirmed; keys live in the encrypted settings.'))
R(Reg('batch', SyncBatch, 'Upload', 'Uploads from registers', 'Setup', cols=('at', 'register', 'store', 'via_hub', 'received', 'saved', 'duplicates', 'failed'), form=(),
      manage=MGR, view=MGR, create='none', search=(), filters=('register', 'via_hub'), title='at', files=False,
      extra=lambda o, r: {'tables': [tbl('Not saved', [('number', 'Receipt', 'text'), ('error', 'Why', 'text')], o.errors or [])]}))


# ------------------------------------------------------------------ home and my work
def dashboard(request):
    t = today()
    cur = S.settings().currency
    sales = Sale.objects.filter(status='done', business_date=t)
    s_ = sales.filter(kind='sale')
    gross = s_.aggregate(v=Sum('total'))['v'] or 0
    n = s_.count()
    month = Sale.objects.filter(status='done', business_date__gte=t.replace(day=1))
    opens = Shift.objects.filter(status='open').select_related('register', 'cashier')
    closed = Shift.objects.filter(status='closed')
    stale = list(S.stale_registers())
    audit = POSEvent.objects.filter(model__startswith='audit.', at__date=t)
    no_vat = SaleLine.objects.filter(sale__in=sales, tax__isnull=True, is_giftcard=False).values('product').distinct().count()
    hours = {}
    for s in s_:
        h = timezone.localtime(s.at).hour
        hours[h] = hours.get(h, 0) + float(s.total)
    warn = []
    if not S.company_info().get('trn') and not Store.objects.exclude(trn='').exists():
        warn.append('The company TRN is missing (Accounting › Setup, or the store) – a receipt without the TRN is not a valid tax invoice.')
    if no_vat:
        warn.append(f'{no_vat} item(s) sold today have no VAT code in Masters – they were sold without VAT.')
    return {'cards': [{'label': f'Sales today ({cur})', 'value': f'{float(gross):,.2f}', 'link': 'r/sale?business_date=' + t.isoformat()},
                      {'label': 'Receipts today', 'value': n},
                      {'label': 'Average bill', 'value': f'{float(gross) / n:,.2f}' if n else '–'},
                      {'label': 'Returns today', 'value': sales.filter(kind='return').count(), 'link': 'r/sale?kind=return'},
                      {'label': 'Open shifts', 'value': opens.count(), 'link': 'r/shift?status=open'},
                      {'label': 'Shifts to post', 'value': closed.count(), 'tone': 'bad' if closed.exists() else 'ok', 'link': 'r/shift?status=closed'},
                      {'label': 'Registers not synced', 'value': len(stale), 'tone': 'bad' if stale else 'ok', 'link': ids_link('register', stale)},
                      {'label': f'Sales this month ({cur})', 'value': f'{float(month.aggregate(v=Sum("total"))["v"] or 0):,.2f}'},
                      {'label': 'Voids and no-sales today', 'value': audit.filter(model__in=('audit.void', 'audit.no_sale', 'audit.void_line')).count(),
                       # v1.107.11 (navigation check) the report of the tills' audit log – 'audit' opened "Page Not Found"
                       'link': '/main-sidebar/report-options/r/pos-exceptions'}],
            'warnings': warn,
            'bars': [{'title': 'Sales by hour today', 'items': [{'label': f'{h:02d}:00', 'value': round(v, 2)} for h, v in sorted(hours.items())]},
                     {'title': 'Payment mix today', 'items': [{'label': x['method'], 'value': x['amount']} for x in S.payment_mix(t, t)]},
                     {'title': 'Sales by store today', 'items': [{'label': r['key'], 'value': r['total']} for r in S.sales_report(t, t, group='store')]}],
            'lists': [{'title': 'Open shifts', 'kind': 'shift', 'rows': [{'id': s.pk, 'title': f'{s.register} – {s.cashier}', 'sub': s.number,
                                                                          'badge': timezone.localtime(s.opened_at).strftime('%H:%M')} for s in opens[:12]]},
                      {'title': 'Top items today', 'kind': 'sale', 'rows': [{'id': 0, 'title': r['key'], 'sub': f'{r["qty"]:g} sold', 'badge': f'{r["total"]:,.2f}'}
                                                                             for r in sorted(S.sales_report(t, t, group='item'), key=lambda r: -r['total'])[:10]]},
                      {'title': 'Alerts', 'kind': 'shift', 'rows': [{'id': e.object_id, 'title': e.text[:90], 'sub': timezone.localtime(e.at).strftime('%H:%M')}
                                                                    for e in POSEvent.objects.filter(model__in=('audit.alert', 'audit.stale', 'audit.sync'))[:10]]}]}


def my_work(request):
    out = []
    c = Cashier.objects.filter(user=request.user).first()
    if c:
        out.append({'title': 'My open shift', 'kind': 'shift', 'rows': [{'id': s.pk, 'title': f'{s.register}', 'sub': s.number} for s in Shift.objects.filter(cashier=c, status='open')]})
    if app.any(request, *MGR):
        out.append({'title': 'Shifts to post', 'kind': 'shift', 'rows': [{'id': s.pk, 'title': f'{s.register} – {s.cashier}', 'sub': s.number,
                                                                          'badge': f'{s.over_short:+,.2f}' if s.over_short else ''} for s in Shift.objects.filter(status='closed')[:30]]})
    return out


def _daily():
    from .growth import birthday_offers, expire_points
    from .phase6 import daily as daily6
    return {'stale': S.daily(), 'expired_points': expire_points(), 'birthdays': birthday_offers(), **daily6()}


app.dashboard, app.my_work, app.daily = dashboard, my_work, _daily


# ------------------------------------------------------------------ v1.98.0 phase 5 registers
def reservation_defaults(o, request):
    if not o.number:
        o.number = app.next_number('reservation', 'RSV', on=o)
    if not o.store_id:
        o.store = Store.objects.filter(is_active=True).first()


R(Reg('poscategory', PosCategory, 'POS category', 'POS categories', 'Setup', cols=('code', 'name', 'parent', 'color', 'sequence', 'is_active'),
      form=('code', 'name', 'name_ar', 'parent', 'color', 'sequence', 'products', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=('parent',),
      title='name', files=True,
      help="How the till, the QR and online menus, the kiosk and the kitchen group items – separate from the item master's categories (accounting and stock "
           "stay with those). An item can be in several POS categories; without POS categories the till shows the item categories."))
R(Reg('ordertype', OrderType, 'Order type', 'Order types', 'Setup', cols=('code', 'name', 'service', 'price_book', 'service_charge', 'slots', 'is_default', 'is_active'),
      form=('code', 'name', 'name_ar', 'service', 'price_book', 'service_charge', 'needs_customer', 'slots', 'slot_minutes', 'stores', 'sequence', 'is_default', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'name'), filters=('service', 'is_active'), title='name', files=False,
      help='Dine-in, takeaway, delivery, members …: each with its own price list (empty: the store\'s), service charge and pickup / delivery times.'))
R(Reg('quickkey', QuickKeyPage, 'Button page', 'Till button pages', 'Setup', cols=('name', 'store', 'sequence', 'is_active'),
      form=('name', 'name_ar', 'store', 'registers', 'sequence', 'keys', 'is_active'), manage=MGR, view=ALL, search=('name',), filters=('store',), title='name', files=False,
      tables={'keys': [('product', 'Item', 'fk:item'), ('label', 'Button text', 'text'), ('label_ar', 'Arabic', 'text'), ('color', 'Colour (#hex)', 'text')]},
      help="The register's own buttons: a page of items the cashier taps (e.g. Bakery, Drinks, Fruit by weight)."))
R(Reg('prompt', Prompt, 'Prompt', 'Prompts (questions at the till)', 'Setup', cols=('code', 'question', 'kind', 'when', 'required', 'is_active'),
      form=('code', 'question', 'question_ar', 'kind', 'choices', 'when', 'categories', 'pos_categories', 'products', 'required', 'min_age', 'sequence', 'is_active'),
      manage=MGR, view=ALL, search=('code', 'question'), filters=('kind', 'when'), title='question', files=False,
      help='Questions the till asks: "How did you hear about us?", a reference, an ID number, an age check for some items. The answers stay on the sale.'))
R(Reg('menuschedule', MenuSchedule, 'Menu time', 'Menus by time of day', 'Restaurant', cols=('name', 'store', 'time_from', 'time_to', 'is_active'),
      form=('name', 'name_ar', 'store', 'days', 'time_from', 'time_to', 'categories', 'pos_categories', 'is_active'), manage=MGR, view=ALL, search=('name',), filters=('store',),
      title='name', files=False, help='Breakfast 07:00–11:30, lunch … The categories here are sold only in these hours; every other category all day.'))
R(Reg('brand', Brand, 'Brand', 'Brands (one kitchen)', 'Restaurant', cols=('code', 'name', 'is_active'),
      form=('code', 'name', 'name_ar', 'categories', 'pos_categories', 'stores', 'receipt_footer', 'is_active'), manage=MGR, view=ALL, search=('code', 'name'), filters=(), title='name',
      files=False, help='Cloud kitchens: each brand its own menu (categories), name on the receipt and sales report; one kitchen cooks for all.'))
R(Reg('reservation', Reservation, 'Reservation', 'Reservations and waitlist', 'Restaurant', cols=('number', 'kind', 'at', 'name', 'phone', 'party', 'table', 'status'),
      form=('store', 'kind', 'name', 'phone', 'party', 'at', 'minutes', 'table', 'status', 'quoted_minutes', 'note', 'customer'), manage=SUP, view=ALL, create=CASH,
      search=('number', 'name', 'phone'), filters=('store', 'kind', 'status'), title='name', subtitle='number', defaults=reservation_defaults, files=False))
R(Reg('menuinfo', MenuInfo, 'Menu details', 'Calories and allergens', 'Restaurant', cols=('product', 'calories', 'allergens', 'vegetarian', 'spicy'),
      form=('product', 'calories', 'allergens', 'description', 'description_ar', 'spicy', 'vegetarian'), manage=MGR, view=ALL, search=('product__name',), filters=(),
      title='product', files=False, help='Shown on the QR and online menus, the kiosk and the receipt. Allergens: gluten, dairy, egg, nuts, peanut, fish, shellfish, soy, '
                                         'sesame, mustard, celery, sulphites, lupin, molluscs.'))
R(Reg('invoicerequest', InvoiceRequest, 'Tax invoice request', 'Tax invoice requests', 'Selling', cols=('created_at', 'sale', 'company', 'trn', 'status', 'doc_ref'),
      form=(), manage=MGR, view=ALL, create='none', search=('company', 'trn', 'sale__number'), filters=('status',), title='company', files=False,
      help='Customers ask from the QR code on the receipt; ZEO makes the tax invoice in Accounting at once – or, when the shift is posted already, Accounting issues it.'))



# ------------------------------------------------------------------ v1.99.0 phase 6 registers
from .models import DisplaySlide, PosAlert, RepairOrder, Ticket, TicketEvent, WarrantyPlan  # noqa: E402


def repair_defaults(o, request):
    if not o.number:
        o.number = app.next_number('repair', 'REP', on=o)
    if not o.store_id:
        o.store = Store.objects.filter(is_active=True).first()
    if not o.promised_on:
        o.promised_on = today() + timedelta(days=S.settings().repair_days)


def event_check(o, request, old):
    if o.ends_at and o.ends_at < o.starts_at:
        raise AppError('The event ends before it starts.', 'ends_at')


def ticket_extra(o, request):
    return {}


R(Reg('displayslide', DisplaySlide, 'Display picture', 'Customer display pictures', 'Setup', cols=('title', 'seconds', 'start', 'end', 'sequence', 'is_active'),
      form=('title', 'title_ar', 'stores', 'seconds', 'start', 'end', 'sequence', 'is_active'), manage=MGR, view=ALL, search=('title',), filters=('is_active',),
      title='title', help='Shown on the customer display while no bill is open: attach the picture (JPG / PNG, landscape 1280 × 720 looks best) in Files.'))
R(Reg('posalert', PosAlert, 'Alert', 'Alerts (unusual activity)', 'Selling', cols=('at', 'kind', 'store', 'register', 'cashier', 'text', 'emailed', 'seen'),
      form=('seen',), manage=MGR, view=MGR, create='none', search=('text',), filters=('kind', 'store', 'seen'), title='text', files=False,
      help='Too many voids, drawer openings without a sale, lines taken off, refunds or discounts in a shift, and closings above the over / short allowed – '
           'the limits are in POS settings; the alerts go to the POS managers and by email.'))
R(Reg('warrantyplan', WarrantyPlan, 'Extended warranty', 'Extended warranties', 'Setup', cols=('product', 'months', 'min_price', 'max_price', 'is_active'),
      form=('product', 'months', 'categories', 'min_price', 'max_price', 'terms', 'is_active'), manage=MGR, view=ALL, search=('product__name',), filters=('is_active',),
      title='product', files=False, help="A service item sold with a serial-numbered item: it adds months to the item's warranty (Sales › warranty periods)."))
R(Reg('repair', RepairOrder, 'Repair', 'Repairs', 'Selling', cols=('number', 'received_at', 'store', 'name', 'phone', 'item', 'serial', 'status', 'under_warranty', 'promised_on'),
      form=('store', 'name', 'phone', 'customer', 'product', 'item', 'serial', 'fault', 'accessories', 'estimate', 'approved', 'charge', 'technician', 'status',
            'promised_on', 'note'), manage=SUP, view=ALL, create=CASH, search=('number', 'name', 'phone', 'serial', 'item'), filters=('store', 'status', 'under_warranty'),
      title='number', subtitle='item', defaults=repair_defaults,
      help='Items left at the counter for repair: received with the fault and what was left with it, checked, the estimate approved, repaired and '
           'collected – the deposit and the charge are paid at the till.'))
R(Reg('ticketevent', TicketEvent, 'Event', 'Events and tickets', 'Selling', cols=('name', 'starts_at', 'store', 'place', 'capacity', 'sold', 'is_active'),
      form=('name', 'name_ar', 'store', 'product', 'starts_at', 'ends_at', 'place', 'capacity', 'is_active'), manage=MGR, view=ALL, search=('name',),
      filters=('store', 'is_active'), title='name', check=event_check, files=False,
      children=(('Tickets', 'eventticket', 'event'),),
      help='Events, classes and attractions sold at the till: the ticket item sets the price; each ticket gets a QR code that is checked once at the door.'))
R(Reg('eventticket', Ticket, 'Ticket', 'Tickets', 'Selling', cols=('code', 'event', 'sale', 'holder', 'status', 'used_at'), form=('holder', 'status'), manage=SUP, view=ALL,
      create='none', child_of='event', search=('code', 'holder'), filters=('event', 'status'), title='code', files=False))


def _activated(user=None):
    """after the pack: the POS accounts in Accounting and the providers (switched off)"""
    from .growth import seed_providers
    seed_providers()
    try:
        if S.linked(app, 'ZeoLedger'):
            S.ensure_accounts()
    except Exception:   # noqa: BLE001
        S.log.exception('POS: accounts not made')


app.hooks.update({'pos_activated': _activated})

from zeo.appkit.features import Feature as _F   # noqa: E402

app.features = [
    # --- the basics (switched on for the industry that needs them)
    _F('cash_mgmt', 'Cash management', 'Cash', 'Float, paid in and out, safe drops, blind close, cash count by notes and coins, the over / short allowed '
       'at closing.', regs=('cashmove',), settings=('close_max_diff',),
       in_use=lambda: CashMove.objects.count()),
    _F('giftcards', 'Gift cards, store credit and wallet', 'Payments', 'Sell gift cards; refunds as store credit; wallet top-up; liabilities until used.',
       regs=('giftcard',), in_use=lambda: GiftCard.objects.count()),
    _F('store_stock', 'Store stock and barcode labels', 'Stock', 'Reorder levels and markdowns per store, stock requests, shelf and barcode labels.',
       regs=('replenish', 'storeitem'), in_use=lambda: StoreItem.objects.count()),
    _F('restaurant', 'Restaurant (F&B)', 'Food and beverage', 'Floors and tables, modifiers, combos, category-wise KOT and kitchen screens, drivers, wastage, QR '
       'ordering at the table, sold out.', regs=('floor', 'table', 'station', 'modifier', 'combo', 'driver', 'ticket', 'wastage'), in_use=lambda: Floor.objects.count()),
    # --- advanced (switched on in Settings › Features)
    _F('commission', 'Sales commission', 'Staff', 'Commission per salesperson through Payroll.', regs=('commission',), in_use=lambda: CommissionRun.objects.count()),
    _F('promotions', 'Promotions', 'Growth', 'Promotions engine: mix and match, buy X get Y, bundles, happy hour, coupons.', regs=('promotion',),
       in_use=lambda: Promotion.objects.count()),
    _F('loyalty', 'Loyalty', 'Growth', 'Tiers, points with expiry, vouchers, birthday offers, feedback.', regs=('tier', 'member', 'voucher', 'feedback'),
       in_use=lambda: LoyaltyMember.objects.count()),
    _F('multistore', 'Several stores and franchise', 'Growth', 'Store groups, price push, combined reports, franchise royalty.', regs=('group', 'royalty'),
       in_use=lambda: StoreGroup.objects.count()),
    _F('providers', 'Integrations', 'Growth', 'Card terminals, BNPL, delivery apps, online shops, payment links, tourist VAT refund, WhatsApp.', regs=('provider',),
       in_use=lambda: Provider.objects.filter(switched_on=True).count()),
    _F('order_types', 'Order types and price lists per register', 'Selling', 'Dine-in, takeaway, delivery, members… with their own price lists and service charge; '
       'price list, prices with / before VAT and default VAT per register.', regs=('ordertype',),
       fields={'register': ('price_book', 'price_mode', 'default_tax', 'order_types')}, in_use=lambda: OrderType.objects.count()),
    _F('till_pages', 'Till button pages and categories per register', 'Selling', "The register's own button pages, the categories it shows, the category it "
       'opens on, the payment methods it takes, the receipt printing choice.', regs=('quickkey',),
       fields={'register': ('categories', 'pos_categories', 'start_category', 'methods', 'receipt_print')}, in_use=lambda: QuickKeyPage.objects.count()),
    _F('prompts', 'Prompts during the sale', 'Selling', 'Questions at the till (survey, reference, ID, age check) and order tags.', regs=('prompt',),
       settings=('order_tags', 'tag_required'), in_use=lambda: Prompt.objects.count()),
    _F('controls', 'Cashier controls', 'Selling', 'Badge sign-in, training mode, idle sign-out, customer required for discounts and voids, salesperson required, '
       'drawer cash limit, quick cash and tip buttons.', fields={'cashier': ('training',)},
       settings=('idle_minutes', 'discount_needs_customer', 'void_needs_customer', 'salesperson_required', 'drawer_limit', 'quick_cash', 'tip_percents', 'tip_after_payment')),
    _F('kiosk', 'Self-checkout kiosk', 'Selling', 'The kiosk layout: customers scan and pay by card; staff help with a PIN.', fields={'method': ('kiosk',)}),
    _F('scale', 'Scale on the counter', 'Selling', 'A scale connected to the PC (USB / serial) weighs the item at the till.', fields={'register': ('scale_link', 'scale_baud')}),
    _F('variants', 'Size and colour grid', 'Selling', 'Variant items (Inventory) chosen from a grid of sizes and colours at the till.'),
    _F('bill_vat', 'Export and designated-zone bills', 'Selling', 'A bill zero-rated for export or outside the scope in a designated zone (supervisor), '
       'or a register that does this by default.', fields={'register': ('vat_treatment',)}),
    _F('sales_link', 'Sales orders and invoices at the till', 'Selling', 'Load a Sales quotation or order and take payment or a deposit; customers pay '
       'their open invoices at the till.', needs=()),
    _F('invoice_qr', 'Tax invoice request from the receipt', 'Selling', 'A QR code on the receipt: the customer asks for a full tax invoice with the company '
       'name and TRN.', regs=('invoicerequest',), in_use=lambda: InvoiceRequest.objects.count()),
    _F('handheld', 'Store handheld', 'Stock', 'Phone or handheld for stock counts, receiving transfers and price checks in the store.'),
    _F('forecast', 'Forecast reorder', 'Stock', 'Suggested orders from the sales rate, days until the goods arrive and the days of cover.',
       settings=('forecast_days', 'lead_days', 'cover_days'), needs=('store_stock',)),
    _F('kitchen_plus', 'Kitchen extras', 'Food and beverage', 'Menus by time of day, hold and fire by course, scheduled orders, quick service (kitchen after '
       'payment), short order numbers, KOT language and order, business day after midnight.', regs=('menuschedule',), needs=('restaurant',),
       settings=('kitchen_after_payment', 'short_numbers', 'kot_language', 'kot_sort', 'kot_default_mods', 'day_starts_at', 'dinein_needs_table', 'quick_notes'),
       in_use=lambda: MenuSchedule.objects.count()),
    _F('reservations', 'Reservations and waitlist', 'Food and beverage', 'Table bookings and the walk-in waitlist on the floor plan.', regs=('reservation',),
       needs=('restaurant',), in_use=lambda: Reservation.objects.count()),
    _F('brands', 'Several brands from one kitchen', 'Food and beverage', 'Cloud kitchens: brands with their own menus, receipts and sales.', regs=('brand',),
       needs=('restaurant',), in_use=lambda: Brand.objects.count()),
    _F('online', 'Online ordering and pickup screen', 'Food and beverage', "The store's own ordering page (pickup / delivery with times), the pickup screen with "
       'order numbers, calories and allergens on the menus, QR order and pay.', regs=('menuinfo',), needs=('restaurant',),
       fields={'store': ('online_orders', 'delivery_fee', 'min_order')}, in_use=lambda: MenuInfo.objects.count()),
    _F('eod', 'End-of-day controls', 'Cash', 'Stock count before the end of day, product mix and Z printed, the report by email.',
       settings=('eod_count_required', 'eod_print', 'eod_email')),
    _F('margin', 'Cost and margin on the till', 'Selling', 'Managers see the cost and margin of the bill at the till.'),
    # --- v1.99.0 phase 6
    _F('display', 'Customer display and pole display', 'Devices', 'A second screen facing the customer (on the same PC or a separate tablet / TV) with '
       'the bill, the change and the pictures of the offers; the pole display on the counter.', regs=('displayslide',),
       fields={'register': ('display_mode', 'display_lang', 'pole_route', 'pole_protocol', 'pole_baud', 'pole_port', 'pole_cols')},
       settings=('display_welcome', 'display_welcome_ar', 'display_thanks', 'display_thanks_ar'), in_use=lambda: DisplaySlide.objects.count()),
    _F('warranty', 'Warranties at the till', 'Selling', 'Serial numbers sold at the till get their warranty (Sales), extended warranties are sold with them, '
       'the warranty is looked up and claims are taken at the till; the end date on the receipt.', regs=('warrantyplan',),
       in_use=lambda: WarrantyPlan.objects.count()),
    _F('repairs', 'Repairs at the counter', 'Selling', 'Items left for repair: the slip, the estimate, the status, the deposit and the collection at the till.',
       regs=('repair',), settings=('repair_days', 'repair_item'), in_use=lambda: RepairOrder.objects.count()),
    _F('tickets', 'Event tickets', 'Selling', 'Tickets of events, classes and attractions sold at the till with a QR code checked once at the door.',
       regs=('ticketevent', 'eventticket'), settings=('ticket_prefix',), in_use=lambda: TicketEvent.objects.count()),
    _F('scan_go', 'Scan & Go', 'Selling', "Customers scan the items with their own phone and pay at a till or the kiosk with the basket's code.",
       fields={'store': ('scan_go',)}),
    _F('drive', 'Drive-through', 'Food and beverage', 'The drive-through order type: the car, the order on the customer screen, the lane screen with the '
       'cars and their times (order, pay window, pickup window) and the speed of service report.', needs=('restaurant',)),
    _F('alerts', 'Alerts and reports by email', 'Cash', 'Unusual activity on the tills the moment it happens (voids, drawer openings, lines taken off, '
       'refunds, discounts, closings above the limit) to the managers and by email; the sales report emailed every day, week or month.',
       regs=('posalert',), settings=('alert_voids', 'alert_refunds', 'alert_discount_pct', 'alert_nosales', 'alert_lines', 'alert_emails', 'report_emails',
                                    'report_freq'), in_use=lambda: PosAlert.objects.count()),
    _F('rounding', 'Cash rounding', 'Cash', 'Cash bills (or every bill) rounded to 0.05, 0.25, 0.50 or 1.00; the difference to its own account.',
       settings=('cash_rounding', 'rounding_all', 'rounding_account')),
    _F('gs1', 'GS1 barcodes', 'Stock', 'One scan of a GS1-128 or GS1 DataMatrix barcode gives the item, its lot, expiry, serial number or weight.',
       settings=('gs1',)),
    _F('esl', 'Electronic shelf labels', 'Stock', "The store's shelf price feed for the label system (Hanshow, SES-imagotag, Pricer …): every price change, "
       'dated – the label system collects them.'),
    _F('cash_machine', 'Cash machine', 'Devices', 'An automatic cash machine (Cashdro) takes the cash and gives the change – to be tried on the machine.',
       fields={'register': ('cash_machine', 'cash_machine_url', 'cash_machine_user', 'cash_machine_secret')}),
]
# v1.98.0 the basics of each industry (a new company starts with these; Settings › Features switches on the rest)
BASICS = {'retail': ('cash_mgmt', 'giftcards', 'store_stock'),
          'food': ('cash_mgmt', 'restaurant'),
          'pharmacy': ('cash_mgmt', 'store_stock'),
          'supermarket': ('cash_mgmt', 'giftcards', 'store_stock', 'scale'),
          'fashion': ('cash_mgmt', 'giftcards', 'store_stock', 'variants'),
          'electronics': ('cash_mgmt', 'giftcards', 'store_stock', 'warranty')}
for _f in app.features:
    _f.standard = _f.key in BASICS['retail']


def _standard_features():
    """the basics of the POS industry (Settings › Apps) – a company that has not chosen its features yet sees only these and what it uses"""
    return set(BASICS.get(app.settings().industry or 'retail', BASICS['retail']))


app.standard_features = _standard_features
app.presets = {'retail': ('Retail store – basics', BASICS['retail']),
               'food': ('Restaurant / café – basics', BASICS['food']),
               'supermarket': ('Supermarket – basics', BASICS['supermarket']),
               'fashion': ('Fashion – basics', BASICS['fashion']),
               'pharmacy': ('Pharmacy – basics', BASICS['pharmacy']),
               'retail_plus': ('Retail – everything for retail', ('cash_mgmt', 'giftcards', 'store_stock', 'commission', 'promotions', 'loyalty', 'order_types',
                                                                  'till_pages', 'prompts', 'controls', 'kiosk', 'scale', 'variants', 'bill_vat', 'sales_link',
                                                                  'invoice_qr', 'handheld', 'forecast', 'eod', 'margin', 'display', 'warranty', 'repairs',
                                                                  'tickets', 'scan_go', 'alerts', 'rounding', 'gs1', 'esl')),
               'food_plus': ('Restaurant – everything for F&B', ('cash_mgmt', 'giftcards', 'store_stock', 'restaurant', 'promotions', 'loyalty', 'order_types',
                                                                 'till_pages', 'prompts', 'controls', 'kitchen_plus', 'reservations', 'brands', 'online',
                                                                 'invoice_qr', 'eod', 'margin', 'display', 'drive', 'alerts', 'rounding')),
               'all': ('Everything', tuple(f.key for f in app.features))}

from ZeoMasters.extensions import attach as _attach_partners  # noqa: E402
_attach_partners(app)


# ------------------------------------------------------------------ v1.101.2 a simple start (keep this block last)
# Gift cards are no longer a basic of a new store (Settings › Features › Gift cards; a store that sold one keeps it).
for _k, _v in list(BASICS.items()):
    BASICS[_k] = tuple(x for x in _v if x != 'giftcards')
for _f in app.features:
    _f.standard = _f.key in BASICS['retail']

# ------------------------------------------------------------------ v1.105.3 guided workflows (the status moved only by typing it in the form)
from zeo.appkit.flows import step as _st, steps as _steps   # noqa: E402
_steps(app, 'giftcard', [
    _st('block', 'Block', 'blocked', ('active',), style='danger'),
    _st('unblock', 'Unblock', 'active', ('blocked',)),
])
_steps(app, 'reservation', [
    _st('wait', 'To the waiting list', 'waiting', ('booked',)),
    _st('notify', 'Table ready – told the guest', 'notified', ('waiting', 'booked')),
    _st('seat', 'Seated', 'seated', ('booked', 'waiting', 'notified'), style='primary', stamp='seated_at'),
    _st('noshow', 'No-show', 'no_show', ('booked', 'notified'), style='danger'),
    _st('cancel', 'Cancel', 'cancelled', ('booked', 'waiting', 'notified'), style='danger'),
])
_steps(app, 'invoicerequest', [
    _st('done', 'Tax invoice issued', 'done', ('new',), style='primary', fields=(('doc_ref', 'Tax invoice no.', 'text', True),)),
    _st('refuse', 'Refuse', 'refused', ('new',), style='danger', fields=(('error', 'Reason (told to the customer)', 'text', True),)),
])
_steps(app, 'repair', [
    _st('check', 'Start checking', 'checking', ('received',), style='primary', fields=(('technician', 'Technician', 'text', False),)),
    _st('wait', 'Waiting for parts / approval', 'waiting', ('received', 'checking'), fields=(('estimate', 'Estimate', 'decimal', False),)),
    _st('ready', 'Ready for collection', 'ready', ('checking', 'waiting'), style='primary', fields=(('charge', 'Charge', 'decimal', False),)),
    _st('collected', 'Collected', 'collected', ('ready',), stamp='collected_at'),
    _st('cancel', 'Cancel', 'cancelled', ('received', 'checking', 'waiting'), style='danger'),
])
_steps(app, 'eventticket', [
    _st('use', 'Check in', 'used', ('valid',), style='primary', stamp='used_at', fields=(('used_by', 'Checked in by / gate', 'text', False),)),
    _st('void', 'Void', 'void', ('valid',), style='danger'),
])


# v1.107.15 (manual test on 1.107.14): a cashier made here whose login has no POS role could not open the till ("No access") – the
# cashier record now says so, with the role to give in Settings › Permission assignment
def _cashier_extra(o, request):
    try:
        u = getattr(o, 'user', None)
        if u is None or not getattr(o, 'is_active', True):
            return {}
        from django.db.models import Q
        from django.apps import apps as _apps
        UTP = _apps.get_model('permissions', 'UserTenantPermissions')
        codes = set(CASH)
        ok = UTP.objects.filter(profile=u).filter(Q(is_superuser=True) | Q(groups__permissions__codename__in=codes)).exists()
        if ok:
            return {}
        from Translations.i18n import tr
        return {'warnings': [tr('{0} has no POS role and cannot open the till – give the login the role "POS – Cashier" (or Supervisor / '
                                'Store manager) in Settings › Permission assignment.', o.name or getattr(u, 'email', ''))]}
    except Exception:   # noqa: BLE001
        return {}


app.regs['cashier'].extra = _cashier_extra
