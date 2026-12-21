"""v1.101.0 – demo data of the business apps: Inventory, Accounting, Purchase and Sales for every demo company, and the
industry's own app – Manufacturing (manufacturing), Job Costing (construction), POS (retail, food and beverage) and Garage
(automotive).

The rows are API sheets of the demo workbook (demo_data.Book), loaded through the screens' own API like the other apps:
the apps are activated as on Settings › Apps, the masters are added on their screens, and every month the business cycle is
worked as a user would – a purchase order submitted, approved, received and billed, the bill paid; sales orders confirmed,
delivered and invoiced, the invoices paid by the customers – each on its business day, so the reports show a real history.
The last month keeps some bills and invoices open (payables and receivables to follow up).

Every name, number and address is invented.
"""
import datetime
import math

from .demo_data import COUNTRIES, INDUSTRIES, LEVELS, _n, _q, A, MA, managers, unpack
from . import demo_subs as DS

AS = A + ['@skip_if']   # setup rows: skipped when the record is there already (a second run is safe)

D = datetime.date

# the industry's own app (slug, activation body) and its goods: (code suffix, name, unit cost, sale price, kind)
APP_OF = {'MFG': ('zeo-manufacturing', {'industry': 'general', 'pack': 'general'}),
          'CON': ('zeo-job-costing', {'industry': 'general', 'pack': 'general'}),
          'RET': ('zeo-pos', {'industry': 'retail', 'pack': 'retail'}),
          'FNB': ('zeo-pos', {'industry': 'food', 'pack': 'food'}),
          'AUT': ('zeo-garage', {})}
GOODS = {
    'CON': [('CEM', 'Cement OPC 50 kg', 14, 19), ('STL', 'Rebar 16 mm (tonne)', 2300, 2750), ('BLK', 'Concrete block 20 cm', 2.2, 3.1), ('TIL', 'Floor tile 60x60 (m²)', 32, 45)],
    'FM': [('FLT', 'AHU filter G4', 38, 60), ('LMP', 'LED panel 60x60', 55, 85), ('CHM', 'Cleaning chemical 5 l', 22, 35), ('GAS', 'Refrigerant R410A (kg)', 48, 75)],
    'PM': [('PNT', 'Wall paint 18 l', 160, 230), ('LCK', 'Door lock set', 85, 130), ('BLB', 'LED bulb 12 W', 6, 11)],
    'OG': [('VLV', 'Ball valve 2"', 420, 620), ('GSK', 'Spiral wound gasket', 35, 58), ('PPE', 'FR coverall', 140, 210), ('H2S', 'H2S detector', 1450, 1990)],
    'RET': [('DTG', 'Detergent powder 3 kg', 18, 27.5), ('SHM', 'Shampoo 400 ml', 9, 16), ('TWL', 'Bath towel', 14, 29), ('BTL', 'Water bottle 1 l', 6, 15)],   # v1.105.4 general retail (fashion: the type of business)
    'HC': [('GLV', 'Nitrile gloves (box)', 18, 30), ('SYR', 'Syringe 5 ml (box)', 24, 40), ('MSK', 'Surgical mask (box)', 12, 22), ('PCM', 'Paracetamol 500 mg (pack)', 4, 9)],
    'MFG': [('RES', 'PP resin (kg)', 5.5, 0), ('PIG', 'Colour pigment (kg)', 28, 0), ('PAL', 'Wooden pallet', 25, 0), ('CRT', 'Plastic crate 40 l', 0, 32)],
    'FIN': [('PPR', 'A4 paper (box)', 95, 0), ('TNR', 'Toner cartridge', 260, 0)],
    'EDU': [('BKS', 'Text book set', 140, 190), ('UNF', 'School uniform set', 85, 130), ('STA', 'Stationery kit', 25, 40)],
    # v1.106.13 (QA 13) these were rupees, then turned into rupees again (×9): a laptop at 468,000 and the bank of the demo at -40 million
    'IT': [('LAP', 'Laptop 14"', 5800, 6800), ('LIC', 'Office licence (1 year)', 720, 910), ('MON', 'Monitor 27"', 1550, 1950)],
    'FNB': [('CHK', 'Chicken shawarma plate', 9, 28), ('FAL', 'Falafel wrap', 3, 12), ('JCE', 'Fresh orange juice', 2.5, 14), ('KNF', 'Kunafa', 6, 22)],
    'AUT': [('OIL', 'Engine oil 5W-30 (l)', 22, 38), ('OFL', 'Oil filter', 18, 35), ('BRK', 'Brake pads (set)', 120, 220), ('TYR', 'Tyre 225/45 R17', 260, 390)],
    'TRD': [('CBL', 'Electric cable 2.5 mm² (roll)', 85, 115), ('A4P', 'A4 paper (carton)', 75, 98), ('PVC', 'PVC pipe 4" (length)', 22, 31), ('TPE', 'Packing tape (carton)', 48, 66)],
    'SRV': [('PPR', 'A4 paper (box)', 95, 0), ('TNR', 'Toner cartridge', 260, 0)],
}
SERVICE = {'CON': ('Site supervision (day)', 1500), 'FM': ('Maintenance visit', 650), 'PM': ('Property management fee', 2500),
           'OG': ('Well testing (day)', 18000), 'RET': ('Gift wrapping', 15), 'HC': ('Corporate health check', 350), 'MFG': ('Tooling charge', 1200),
           'FIN': ('Advisory fee', 6000), 'EDU': ('Summer camp fee', 1800), 'IT': ('Development (man-day)', 3600), 'FNB': ('Catering service', 1500),
           'AUT': ('Labour (hour)', 180), 'TRD': ('Delivery charge', 150), 'SRV': ('Consulting (man-day)', 3500)}
SUPPLIERS = {'CON': ['Gulf Cement Trading', 'Emirates Steel Supply', 'Al Noor Building Materials'],
             'FM': ['Cool Air Spares', 'Bright Lighting Trading', 'Clean Pro Chemicals'],
             'PM': ['Colour World Paints', 'Secure Hardware Trading', 'City Electricals'],
             'OG': ['Petro Valve Supply', 'Safety First Equipment', 'Industrial Seal Co.'],
             'RET': ['Textile House Trading', 'Footwear Wholesale Co.', 'Fashion Imports'],
             'HC': ['Medi Supply Trading', 'Pharma Distributors', 'Lab Equipment Co.'],
             'MFG': ['Polymer Trading Co.', 'Pigment Masters', 'Pallet Works'],
             'FIN': ['Office World Stationery', 'Print Supplies Co.'],
             'EDU': ['Book Land Distributors', 'Uniform Factory', 'Stationery Hub'],
             'IT': ['Tech Distributors Pvt Ltd', 'Soft Licence Partners', 'Display World'],
             'FNB': ['Fresh Farms Poultry', 'Fruit Valley Trading', 'Sweet Bakery Supplies'],
             'AUT': ['Lube Oil Trading', 'Auto Parts Hub', 'Tyre World Trading'],
             'TRD': ['Jebel Ali Wholesale Supplies', 'Gulf Industrial Traders', 'Al Qusais General Trading'],
             'SRV': ['Office World Stationery', 'Print Supplies Co.']}


# v1.101.2 Accounting is activated with the country's chart and VAT codes (as the screen suggests) – "general" has no VAT, so the demo
# companies of the VAT countries sold and bought without VAT
LEDGER_PACK = {'AE': 'uae', 'SA': 'gcc_ksa', 'BH': 'gcc_bahrain', 'OM': 'gcc_oman', 'IN': 'india'}   # v1.106.9 India: the GST chart (it got 'general' – no GST)
# v1.105.4 as a real new company (ZeoLedger.app.suggest_pack): a UAE company gets the chart of its industry
UAE_CHART = {'CON': 'uae_contracting', 'PM': 'uae_real_estate', 'MFG': 'uae_manufacturing', 'HC': 'uae_healthcare', 'RET': 'uae_trading',
             'IT': 'uae_services', 'FIN': 'uae_services', 'FM': 'uae_services', 'EDU': 'uae_services', 'TRD': 'uae_trading', 'FNB': 'uae_trading',
             'AUT': 'uae_trading', 'SRV': 'uae_services'}


def ledger_pack(cc, ind):
    k = LEDGER_PACK.get(cc, 'general')
    if cc == 'AE':
        k = UAE_CHART.get(ind, 'uae')
    try:
        from ZeoLedger.app import app as _L
        return k if k in _L.packs else LEDGER_PACK.get(cc, 'general')
    except Exception:   # noqa: BLE001
        return LEDGER_PACK.get(cc, 'general')


SLUG_KEY = {'zeo-manufacturing': 'manufacturing', 'zeo-job-costing': 'jobcosting', 'zeo-garage': 'garage', 'zeo-pos': 'pos'}


_LAST = {}   # v1.106.9 (sweep) (year, month) → the last day of the sample period in that month (today's month: yesterday)


def _d(y, m, day):
    last = (D(y + (m == 12), m % 12 + 1, 1) - datetime.timedelta(days=1)).day
    # v1.106.9 (sweep) never after the sample period: receipts were dated the 5th and 15th of today's month on the 2nd (in the future) –
    # an order reversed or returned today then took the stock of other receipts and the cost went wrong
    last = min(last, _LAST.get((y, m), last))
    return D(y, m, max(1, min(day, last))).isoformat()


def demo_tax_number(cc, code):
    """v1.107.2 an invented tax registration number in the country's form: UAE TRN 100…0003, Saudi VAT 3…3 (15 digits), Bahrain VAT
    15 digits, Oman VAT OM + 10 digits, India GSTIN (Karnataka 29 + PAN + 1Z + check); none in Qatar and Kuwait (no VAT)"""
    import hashlib
    h = ''.join(str(int(c, 16) % 10) for c in hashlib.sha256(f'demo-tax-{code}'.encode()).hexdigest())
    if cc == 'AE':
        return '100' + h[:8] + '0003'
    if cc == 'SA':
        return '3' + h[:13] + '3'
    if cc == 'BH':
        return '2' + h[:14]
    if cc == 'OM':
        return 'OM11' + h[:8]
    if cc == 'IN':
        letters = ''.join(chr(65 + int(x) * 2) for x in h[:5])
        return f'29{letters}{h[5:9]}{chr(65 + int(h[9]))}1Z{h[10]}'
    return ''


def add(B, spec, level, today, ctx, rows, months, br, br_of, customers):
    _LAST.clear(); _LAST.update({(y_, m_): l_ for (y_, m_, l_) in months})   # v1.106.9 (sweep)
    key, cc, ind, name, code, cities, sub = unpack(spec)
    from .demo_data import CONTENT_OF
    ind = CONTENT_OF.get(ind, ind)   # v1.107.2 General / other: the goods, suppliers and flow of Services
    # v1.106.9 (test 11, F14): no document after the demo's last day (the current month stops at yesterday) – invoices dated up to the
    # 26th of the current month made the dashboards' "today" figures differ from the reports
    _last = {(y_, m_): l_ for y_, m_, l_ in months}
    _d_any = globals()['_d']

    def _d(y, m, day):   # noqa: F811
        return _d_any(y, m, min(day, _last.get((y, m), day)))
    # v1.106.9 (F14) the sample warehouse, store, orders and production belong to the first city's branch (before: no branch, so a
    # branch's reports and dashboards showed nothing of Accounting, Sales, Purchase or Inventory)
    try:
        from .demo_data import branch as _branch_ref
        main_br = _branch_ref(br_of[cities[0]])
    except Exception:   # noqa: BLE001
        main_br = None
    C = COUNTRIES[cc]
    SD = DS.data(ind, sub)                  # v1.105.4 the type of business: its goods, suppliers, service …
    sub_packs, pos_type = DS.packs(ind, sub)   # … and the starting packs of its apps (as a real company of that type)
    big = LEVELS[level]['size'] == 'full'
    fx = C['fx']
    sel = set(ctx.get('only') or ()) or None   # v1.105.0 "Only these apps" (None: every app)

    def want(k):
        return sel is None or k in sel
    inv, acc = want('inventory'), want('accounting')
    slug_key = {'zeo-inventory': 'inventory', 'zeo-ledger': 'accounting', 'zeo-purchase': 'purchase', 'zeo-sales': 'sales',
                'zeo-manufacturing': 'manufacturing', 'zeo-job-costing': 'jobcosting', 'zeo-pos': 'pos', 'zeo-garage': 'garage'}

    def money(v):
        v = v * fx
        return round(v, 2) if v < 100 else int(round(v))

    mgr_logins = [c for c in managers(rows)]
    # ------------------------------------------------------------------ activation (Settings › Apps), as the administrator
    inv_p = sub_packs.get('inventory') or 'general'
    trade_p = 'trading' if ind == 'TRD' else 'general'   # v1.105.4 a trading company's Sales and Purchase packs
    led_p = ledger_pack(cc, ind)
    act = [{'@endpoint': f'/{slug}/api/activate/', '@body': body} for slug, body in
           (('zeo-inventory', {'industry': inv_p, 'pack': inv_p}), ('zeo-ledger', {'industry': led_p, 'pack': led_p}),
            ('zeo-purchase', {'industry': trade_p, 'pack': trade_p}), ('zeo-sales', {'industry': trade_p, 'pack': trade_p}))]
    own = APP_OF.get(ind) or (('zeo-pos', {'industry': 'retail', 'pack': 'retail'}) if pos_type else None)   # a clinic's pharmacy: POS
    if own:
        body = dict(own[1])
        sp_ = sub_packs.get(SLUG_KEY.get(own[0], ''))
        if sp_:
            body = {'industry': sp_, 'pack': sp_}
        act.append({'@endpoint': f'/{own[0]}/api/activate/', '@body': body})
    if ctx.get('all_apps'):   # v1.105.0 every app on (the help workbooks: every screen of the product)
        for k_, (slug_, body_) in APP_OF.items():
            if not any(a['@endpoint'] == f'/{slug_}/api/activate/' for a in act):
                act.append({'@endpoint': f'/{slug_}/api/activate/', '@body': body_})
    act = [a for a in act if want(slug_key.get(a['@endpoint'].split('/')[1], ''))]   # v1.105.0 "Only these apps"
    # Settings › Features of the app: what the demo uses beyond the standard features
    # v1.106.9 in a sheet of its own: "ERP – apps" is skipped by sample data (the apps are chosen on Create company), and with it went
    # these features – Manufacturing's work centres stayed hidden ("You have no access to work centres")
    feat = []
    for slug, keys in (('zeo-manufacturing', ['routing']) if ind == 'MFG' else ('zeo-job-costing', ['billing_methods']) if ind == 'CON' else (None, [])),:
        if slug and want(slug_key[slug]):
            feat.append({'@method': 'PATCH', '@endpoint': f'/{slug}/api/features/', '@body': {k: True for k in keys}})
    # v1.101.0 Settings › Setup guide › Approvals: a new company approves requests as they are made (since 1.88.0); the demo's line
    # managers approve leave and late-in / early-out requests – the hierarchy on, the reporting manager chosen for both
    B.nsheet('Approvals – setup', 'action', '', 'setup', A,
             [{'@endpoint': '/zeo-admin/api/setup-guide/approvals/', '@body': {'action': 'standard_chains', 'values': {}}},
              {'@endpoint': '/zeo-admin/api/setup-guide/approvals/', '@body': {'action': 'standard_chains',
                                                                              'values': {'chain_0': 'reporting_manager', 'chain_1': 'reporting_manager'}}}],
             'Setup guide › Approvals: the reporting manager approves leave', 'Approvals', 'HRMS')
    # v1.107.2 (QA 13) the company's tax registration number (Accounting › Setup) – the demo companies were VAT registered without one:
    # their tax invoices printed no TRN / VAT number and a Saudi invoice's ZATCA QR code had an empty VAT number; an Indian company had
    # no GSTIN and no GST state (its invoices could not give an e-invoice JSON). Invented numbers in each country's form.
    tax_no = demo_tax_number(cc, code)
    if tax_no and acc:
        act.append({'@method': 'PATCH', '@endpoint': '/zeo-ledger/api/app/', '@body': dict({'trn': tax_no}, **({'gst_state': tax_no[:2]} if cc == 'IN' else {})),
                    '@note': 'Accounting › Setup: the tax registration number'})
    B.nsheet('ERP – apps', 'action', '', 'setup', A, act, 'Settings › Apps: Inventory, Accounting, Purchase, Sales and the industry app activated', 'Apps', 'Apps')
    B.nsheet('ERP – features', 'action', '', 'setup', A, feat, 'Settings › Features of the app: what the demo uses beyond the standard features',
             'Features', 'Apps')

    # ------------------------------------------------------------------ masters: warehouse, customers, suppliers, items
    wh = f'{code}-WH1'
    mst = [] if not inv else [{'@ref': 'WH1', '@skip_if': _q('ZeoInventory.Warehouse', code=wh), '@endpoint': '/zeo-inventory/api/r/warehouse/', '@body': {'code': wh, 'name': f'{cities[0]} main store', 'address': C['cities'][cities[0]], **({'branch': main_br} if main_br else {})}}]
    for k, cu in enumerate(customers):
        mst.append({'@ref': f'CUS{k}', '@skip_if': _q('ZeoMasters.Partner', name=cu), '@endpoint': '/zeo-masters/api/r/partner/', '@body': {
            'kind': 'company', 'name': cu, 'roles': ['customer'], 'city': cities[k % len(cities)], 'country': C['country'],
            'phone': C['phone'] + _n(cu + 'erp', 7), 'email': f'accounts@{_n(cu, 5)}.example', 'credit_limit': money(250000)}})
    sups = SD.get('suppliers') or SUPPLIERS.get(ind) or SUPPLIERS['CON']
    for k, su in enumerate(sups):
        mst.append({'@ref': f'SUP{k}', '@skip_if': _q('ZeoMasters.Partner', name=su), '@endpoint': '/zeo-masters/api/r/partner/', '@body': {
            'kind': 'company', 'name': su, 'roles': ['supplier'], 'city': cities[0], 'country': C['country'],
            'phone': C['phone'] + _n(su + 'sup', 7), 'email': f'sales@{_n(su, 5)}.example'}})
    goods = SD.get('goods') or GOODS.get(ind) or GOODS['CON']
    for k, (sfx, nm, cost, price) in enumerate(goods):
        body = {'kind': 'goods', 'code': f'{code}-{sfx}', 'name': nm, 'track_stock': True, 'is_purchased': bool(cost), 'is_sold': bool(price),
                'purchase_price': money(cost) if cost else None, 'cost_price': money(cost) if cost else None, 'sale_price': money(price) if price else None,
                'preferred_supplier': '{ref:SUP' + str(k % len(sups)) + '}' if cost else None}
        mst.append({'@ref': f'ITM{k}', '@skip_if': _q('ZeoMasters.Product', code=f'{code}-{sfx}'), '@endpoint': '/zeo-masters/api/r/item/', '@body': {k_: v for k_, v in body.items() if v is not None}})
    snm, sp = SD.get('service') or SERVICE.get(ind, ('Service', 500))
    mst.append({'@ref': 'SRV', '@skip_if': _q('ZeoMasters.Product', code=f'{code}-SRV'), '@endpoint': '/zeo-masters/api/r/item/', '@body': {'kind': 'service', 'code': f'{code}-SRV', 'name': snm, 'is_sold': True,
                                                                                 'is_purchased': False, 'sale_price': money(sp)}})
    B.nsheet('ERP – masters', 'action', '', 'setup', AS, mst, 'Inventory › Warehouses, Masters › Customers, suppliers and items', 'Masters', 'Masters')
    # v1.106.13 (QA 13) a demo company started with an empty bank: six months of supplier payments and salaries took the bank to
    # -385,368 while the customers' money came in later – it opens with a bank balance (Accounting › Opening balances). The sample data
    # of a new company too (its bank was -84,774.90 after 6 months): the batch says it is sample data, to delete with the sample records
    sample = str(key).startswith('sample_')
    if acc:
        mo0 = f'{months[0][0]}-{months[0][1]:02d}'
        d0 = f'{mo0}-01'
        cap = money(2500000 if big else 600000)
        if sample:   # a new company has Opening balances switched off (a feature): a journal entry of the general journal instead
            note = 'Sample data: the bank balance of the sample records – delete it with them before entering your own opening balances'
            B.nsheet('ERP – opening balances', 'action', '', 'monthly', MA, [
                {'@month': mo0, '@ref': 'OPN1', '@date': d0, '@endpoint': '/zeo-ledger/api/r/entry/',
                 '@body': {'journal': _q('ZeoLedger.Journal', kind='general'), 'date': d0, 'reference': 'SAMPLE-OPENING', 'narration': note}},
                {'@month': mo0, '@date': d0, '@endpoint': '/zeo-ledger/api/r/eline/',
                 '@body': {'entry': '{ref:OPN1}', 'account': _q('ZeoLedger.GLAccount', code='1010'), 'description': note[:120], 'debit': cap}},
                {'@month': mo0, '@date': d0, '@endpoint': '/zeo-ledger/api/r/eline/',
                 '@body': {'entry': '{ref:OPN1}', 'account': _q('ZeoLedger.GLAccount', code='3900'), 'description': note[:120], 'credit': cap}},
                {'@month': mo0, '@date': d0, '@endpoint': '/zeo-ledger/api/r/entry/{ref:OPN1}/do/post/', '@body': {}}],
                'Accounting › Journal entries: the bank balance of the sample records on the first day', 'Accounting', 'Accounting')
    if acc and not sample:
        mo0 = f'{months[0][0]}-{months[0][1]:02d}'
        d0 = f'{mo0}-01'
        cap = money(2500000 if big else 600000)
        B.nsheet('ERP – opening balances', 'action', '', 'monthly', MA, [
            {'@month': mo0, '@ref': 'OPN1', '@date': d0, '@endpoint': '/zeo-ledger/api/r/opening/',
             '@body': {'date': d0, 'notes': 'Demo: the bank balance the company starts with',
                       'rows': [{'code': '1010', 'name': 'Bank – current account', 'debit': cap},
                                {'code': '3900', 'name': 'Opening balance equity', 'credit': cap}]}},
            {'@month': mo0, '@date': d0, '@endpoint': '/zeo-ledger/api/r/opening/{ref:OPN1}/do/post/', '@body': {}}],
            'Accounting › Opening balances: the bank balance on the first day', 'Accounting', 'Accounting')

    bought = [k for k, g in enumerate(goods) if g[2]]
    BOM = SD.get('bom') or (1.8, 0.02)          # per finished unit: the first and second material
    scale = SD.get('scale') or 1                # big finished units (a tonne of steel, a wardrobe) are made in fewer numbers
    mo_max = round(200 * scale)

    def buy_qty(ik):   # bought each month (per purchase order): many of the cheap things, a few of the dear ones
        c = goods[ik][2]
        return 600 if ind == 'MFG' and c < 10 else 120 if c < 50 else 40 if c < 500 else 8

    n_po = 2 if big else 1
    n_so = 3 if big else 2
    sold = [k for k, g in enumerate(goods) if g[3]]
    # v1.106.6 what the purchases bring in: the first three bought items and every item sold that is bought too (an item sold but not among
    # the first three – the cable of a Trading company – was never bought: "Not enough … 0 available", its invoice and payment refused)
    buy_list = bought[:3] + [k for k in sold[:2] if k in bought and k not in bought[:3]]
    last_mon = (months[-1][0], months[-1][1])
    bank = _q('ZeoLedger.Journal', code='BNK')

    # ------------------------------------------------------------------ purchase: order → submit → approve → receive → bill → pay
    pur = []
    for k, (y, m, last) in enumerate(months):
        mo = f'{y}-{m:02d}'
        for t in range(2 if big else 1):
            ref = f'PO{k}{t}'
            s = (k + t) % len(sups)
            d0 = 2 + t * 10
            sref = f'{code}-SI-{y % 100}{m:02d}{t}'
            pur.append({'@month': mo, '@ref': ref, '@date': _d(y, m, d0), '@endpoint': '/zeo-purchase/api/r/order/',
                        '@body': {'supplier': '{ref:SUP' + str(s) + '}', 'date': _d(y, m, d0), 'expected_date': _d(y, m, d0 + 3), 'warehouse': '{ref:WH1}',
                                  'supplier_ref': f'Q-{_n(sref, 5)}', **({'branch': main_br} if main_br else {})}})
            if not inv:   # v1.105.0 Purchase without Inventory: no warehouse, nothing received into stock
                pur[-1]['@body'].pop('warehouse')
                # v1.105.2 (merge test, Only these apps without Inventory): nothing is received, so the bill was refused ("Nothing to bill –
                # receive first"); the demo orders are billed by what was ordered
                pur[-1]['@body']['bill_policy'] = 'ordered'
            for j, ik in enumerate(buy_list if ind != 'MFG' else bought):
                qty = buy_qty(ik) if not (ind == 'MFG' and goods[ik][2] >= 10) else 200
                if ind == 'MFG' and ik in (0, 1):   # the two materials of the bill: enough for the month's largest order, a little over
                    qty = max(1, math.ceil(BOM[ik] * mo_max * 1.05))
                pur.append({'@month': mo, '@date': _d(y, m, d0), '@endpoint': '/zeo-purchase/api/r/line/',
                            '@body': {'order': '{ref:' + ref + '}', 'product': '{ref:ITM' + str(ik) + '}', 'qty': qty, 'price': money(goods[ik][2])}})
            for act_, body, plus in (('submit', {}, 0),   # approved on submit (no approval rule in a new company)
                                     ('receive', {'date': _d(y, m, d0 + 3), 'delivery_note': f'DN-{_n(sref, 4)}'}, 3),
                                     ('bill', {'supplier_ref': sref, 'date': _d(y, m, d0 + 4)}, 4)):
                if (act_ == 'receive' and not inv) or (act_ == 'bill' and not acc):
                    continue
                pur.append({'@month': mo, '@date': _d(y, m, d0 + plus), '@endpoint': '/zeo-purchase/api/r/order/{ref:' + ref + '}/do/' + act_ + '/', '@body': body})
            if acc and ((y, m) != last_mon or t == 0):
                pur.append({'@month': mo, '@date': _d(y, m, 26), '@endpoint': '/zeo-ledger/api/r/doc/{q:ZeoLedger.Document?kind=bill&supplier_ref=' + sref + '}/do/pay/',
                            '@body': {'date': _d(y, m, 26), 'journal': bank, 'method': 'transfer', 'reference': f'TRF-{_n(sref, 6)}'}})
    B.nsheet('ERP – purchases', 'action', '', 'monthly', MA, pur, 'Purchase › Orders approved, received and billed; Accounting › the bills paid', 'Purchase', 'Purchase')

    # ------------------------------------------------------------------ manufacturing: work centre, bill of materials, orders
    if ind == 'MFG':
        fin_k = next(k for k, g in enumerate(goods) if g[3])
        mf = [{'@ref': 'WC1', '@skip_if': _q('ZeoMfg.WorkCentre', code=f'{code}-INJ'), '@endpoint': '/zeo-manufacturing/api/r/workcentre/', '@body': {'code': f'{code}-INJ', 'name': SD.get('wc') or 'Injection moulding line', 'hours_per_day': 16,
                                                                                            'labour_rate': money(45), 'machine_rate': money(60)}},
              {'@ref': 'BOM1', '@skip_if': '{q:ZeoMfg.Bom?product={ref:ITM' + str(fin_k) + '}}', '@endpoint': '/zeo-manufacturing/api/r/bom/', '@body': {'product': '{ref:ITM' + str(fin_k) + '}', 'qty': 1, 'is_default': True}},
              {'@endpoint': '/zeo-manufacturing/api/r/bomline/', '@body': {'bom': '{ref:BOM1}', 'component': '{ref:ITM0}', 'qty': BOM[0]}},
              {'@endpoint': '/zeo-manufacturing/api/r/bomline/', '@body': {'bom': '{ref:BOM1}', 'component': '{ref:ITM1}', 'qty': BOM[1]}}]
        B.nsheet('Manufacturing – setup', 'action', '', 'setup', AS, mf, 'Manufacturing › Work centres and the bill of materials', 'Manufacturing', 'Manufacturing')
        mo_rows = []
        for k, (y, m, last) in enumerate(months):
            mo = f'{y}-{m:02d}'
            for t in range(2 if big else 1):
                ref = f'MO{k}{t}'
                d0 = 6 + t * 9
                qty = round((150 + 25 * ((k + t) % 3)) * scale)
                mo_rows.append({'@month': mo, '@ref': ref, '@date': _d(y, m, d0), '@endpoint': '/zeo-manufacturing/api/r/order/',
                                '@body': {'product': '{ref:ITM' + str(fin_k) + '}', 'bom': '{ref:BOM1}', 'qty': qty, 'warehouse': '{ref:WH1}', **({'branch': main_br} if main_br else {}),
                                          'start_date': _d(y, m, d0), 'due_date': _d(y, m, d0 + 3)}})
                for act_, body, plus in (('release', {}, 0), ('produce', {'qty': qty, 'date': _d(y, m, d0 + 2)}, 2),
                                         ('close', {'date': _d(y, m, d0 + 3)}, 3)):
                    mo_rows.append({'@month': mo, '@date': _d(y, m, d0 + plus), '@endpoint': '/zeo-manufacturing/api/r/order/{ref:' + ref + '}/do/' + act_ + '/', '@body': body})
        B.nsheet('Manufacturing – orders', 'action', '', 'monthly', MA, mo_rows, 'Manufacturing › Production orders released, issued, produced and closed',
                 'Manufacturing', 'Manufacturing')

    # ------------------------------------------------------------------ sales: order → confirm → deliver → invoice → paid
    sal = []
    n_cust = len(customers)
    for k, (y, m, last) in enumerate(months):
        mo = f'{y}-{m:02d}'
        for t in range(3 if big else 2):
            ref = f'SO{k}{t}'
            cu = (k + t) % n_cust
            d0 = 9 + t * 6
            sal.append({'@month': mo, '@ref': ref, '@date': _d(y, m, d0), '@endpoint': '/zeo-sales/api/r/order/',
                        '@body': {'partner': '{ref:CUS' + str(cu) + '}', 'date': _d(y, m, d0), 'warehouse': '{ref:WH1}', 'reference': f'PO-{_n(ref + code + mo, 5)}',
                                  **({'branch': main_br} if main_br else {})}})
            if not inv:
                sal[-1]['@body'].pop('warehouse')
                # v1.105.2 (merge test, Only these apps: Accounting + Sales): nothing is delivered without Inventory, so the invoice of an
                # order of goods was refused ("Nothing to invoice – deliver first") and its payment found no invoice; invoiced by what was ordered
                sal[-1]['@body']['invoice_policy'] = 'ordered'
            for j, ik in enumerate(sold[:2]):
                g = goods[ik]
                if ind == 'MFG':
                    qty = max(1, round((60 + 10 * ((k + t) % 3)) * scale))   # of the month's production (150–200 a month)
                else:   # at most what the month's purchases brought in: shared by the orders of the month, a little left in stock
                    per = max(1, buy_qty(ik) * n_po // (n_so * 2 if ik in buy_list else n_so * 4))
                    qty = max(1, per - (k + t + j) % max(1, per // 4 or 1)) if ik in buy_list else max(1, per // 2)
                sal.append({'@month': mo, '@date': _d(y, m, d0), '@endpoint': '/zeo-sales/api/r/line/',
                            '@body': {'order': '{ref:' + ref + '}', 'product': '{ref:ITM' + str(ik) + '}', 'qty': qty, 'price': money(g[3])}})
            if t == 0 or not sold:   # an industry that sells no goods (finance) sells its service on every order
                sal.append({'@month': mo, '@date': _d(y, m, d0), '@endpoint': '/zeo-sales/api/r/line/',
                            '@body': {'order': '{ref:' + ref + '}', 'product': '{ref:SRV}', 'qty': 1, 'price': money(sp)}})
            for act_, body, plus in (('confirm', {}, 0), ('deliver', {'date': _d(y, m, d0 + 1)}, 1), ('invoice', {'date': _d(y, m, d0 + 2)}, 2)):
                if (act_ == 'deliver' and not inv) or (act_ == 'invoice' and not acc):
                    continue
                sal.append({'@month': mo, '@date': _d(y, m, d0 + plus), '@endpoint': '/zeo-sales/api/r/order/{ref:' + ref + '}/do/' + act_ + '/', '@body': body})
            if acc and (y, m) != last_mon and t != 2:   # the customers pay within the month; the last month's invoices are still open
                sal.append({'@month': mo, '@date': _d(y, m, d0 + 12), '@endpoint': '/zeo-ledger/api/r/doc/{q:ZeoLedger.Document?kind=invoice&partner={ref:CUS' + str(cu) + '}}/do/pay/',
                            '@body': {'date': _d(y, m, d0 + 12), 'journal': bank, 'method': 'transfer' if t else 'cheque', 'reference': f'RCPT-{_n(ref + mo, 6)}'}})
    B.nsheet('ERP – sales', 'action', '', 'monthly', MA, sal, 'Sales › Orders confirmed, delivered and invoiced; Accounting › the customers\' payments', 'Sales', 'Sales')

    # ------------------------------------------------------------------ job costing (construction): the job of the first project, progress claims
    if ind == 'CON':
        from .demo_apps import content
        job_title = content(ind, sub)['projects'][0]   # v1.105.4 the first project of the type of business (an MEP package, a fit-out …)
        jc = [{'@ref': 'JOB1', '@endpoint': '/zeo-job-costing/api/r/job/', '@body': {
            'title': job_title, 'project_id': '{ref:PRJ0}', 'partner': '{ref:CUS0}', 'contract_value': money(SD.get('contract') or 4200000),
            'retention_pct': 10, 'billing': 'cost_plus', 'start_date': _d(months[0][0], months[0][1], 5), 'status': 'active'}}]
        B.nsheet('Job Costing – job', 'action', '', 'setup', AS, [dict(jc[0], **{'@skip_if': _q('ZeoJobCost.JobProfile', title=job_title)})],
                 f'Job Costing › The job of the {job_title} contract', 'Job Costing', 'Job Costing')
        cl = []
        trades = SD.get('trades') or ['formwork and shuttering', 'rebar fixing', 'concrete pouring', 'blockwork', 'MEP first fix', 'waterproofing']
        for k, (y, m, last) in enumerate(months):
            mo = f'{y}-{m:02d}'
            if last < (D(y + (m == 12), m % 12 + 1, 1) - datetime.timedelta(days=1)).day:
                # v1.106.9 this month so far: the month's subcontract work and its claim come at the month end – not yet (the order of
                # the 3rd was after today, the claim of the month end then pointed to it: "unknown reference SUBPO6")
                continue
            sref = f'{code}-SUB-{y % 100}{m:02d}'
            po = f'SUBPO{k}'
            # the subcontractor's work of the month on the job's project: ordered, received (work done), billed and paid
            cl.append({'@month': mo, '@ref': po, '@date': _d(y, m, 3), '@endpoint': '/zeo-purchase/api/r/order/',
                       '@body': {'supplier': '{ref:SUP' + str(k % len(sups)) + '}', 'date': _d(y, m, 3), 'warehouse': '{ref:WH1}', 'project': '{ref:PRJ0}', 'kind': 'service'}})
            cl.append({'@month': mo, '@date': _d(y, m, 3), '@endpoint': '/zeo-purchase/api/r/line/',
                       '@body': {'order': '{ref:' + po + '}', 'description': f'Subcontract – {trades[k % len(trades)]}, {D(y, m, 1):%B %Y}', 'qty': 1,
                                 'price': money((180000 + 25000 * (k % 3)) * min(1, (SD.get('contract') or 4200000) / 4200000) or 20000), 'is_service': True, 'project': '{ref:PRJ0}'}})
            for act_, body, day in (('submit', {}, 3), ('receive', {'date': _d(y, m, last - 3)}, last - 3), ('bill', {'supplier_ref': sref, 'date': _d(y, m, last - 2)}, last - 2)):
                cl.append({'@month': mo, '@date': _d(y, m, day), '@endpoint': '/zeo-purchase/api/r/order/{ref:' + po + '}/do/' + act_ + '/', '@body': body})
            if (y, m) != last_mon:
                cl.append({'@month': mo, '@date': _d(y, m, last), '@endpoint': '/zeo-ledger/api/r/doc/{q:ZeoLedger.Document?kind=bill&supplier_ref=' + sref + '}/do/pay/',
                           '@body': {'date': _d(y, m, last), 'journal': bank, 'method': 'transfer', 'reference': f'TRF-{_n(sref, 6)}'}})
            # the job's cost ledger, then the month's claim: the cost plus 15 %, less 10 % retention, certified and invoiced at the month end
            cl.append({'@month': mo, '@date': _d(y, m, last), '@endpoint': '/zeo-job-costing/api/r/job/{ref:JOB1}/do/rebuild/', '@body': {}})
            ref = f'CLM{k}'
            cl.append({'@month': mo, '@ref': ref, '@date': _d(y, m, last), '@endpoint': '/zeo-job-costing/api/r/claim/',
                       '@body': {'job': '{ref:JOB1}', 'period_to': _d(y, m, last), 'method': 'cost_plus', 'markup_pct': 15, 'note': f'Progress claim {k + 1} (demo)'}})
            for act_, body in (('prepare', {}), ('submit', {}), ('certify', {'certified_by': 'Consultant – Gulf Engineering (demo)'}), ('invoice', {'date': _d(y, m, last)})):
                cl.append({'@month': mo, '@date': _d(y, m, last), '@endpoint': '/zeo-job-costing/api/r/claim/{ref:' + ref + '}/do/' + act_ + '/', '@body': body})
        B.nsheet('Job Costing – claims', 'action', '', 'monthly', MA, cl, 'Job Costing › Subcontract work billed to the job; monthly claims (cost plus), certified and invoiced',
                 'Job Costing', 'Job Costing')

    # ------------------------------------------------------------------ POS (retail, food and beverage): store, register, cashier, shifts
    if ind in ('RET', 'FNB') or pos_type:   # v1.105.4 a clinic's pharmacy sells at the POS too
        cash_login = mgr_logins[1] if len(mgr_logins) > 1 else mgr_logins[0]
        # v1.106.9 sample data in the company itself makes no logins: the cashier is the administrator who loads it (the cashier was refused –
        # user not found – and so were all the POS shifts and sales of a Retail or Restaurant company)
        cash_user = '{me}' if ctx.get('no_logins') else '{user:' + cash_login + '}'
        ps = [{'@ref': 'STORE1', '@skip_if': _q('ZeoPOS.Store', code=f'{code}-S1'), '@endpoint': '/zeo-pos/api/r/store/', '@body': {'code': f'{code}-S1', 'name': f'{cities[0]} store', 'warehouse': '{ref:WH1}', **({'branch': main_br} if main_br else {}),
                                                                                'address': C['cities'][cities[0]], 'cash_journal': _q('ZeoLedger.Journal', kind='cash')}},
              {'@ref': 'REG1', '@skip_if': _q('ZeoPOS.Register', code=f'{code}-R1'), '@endpoint': '/zeo-pos/api/r/register/', '@body': {'store': '{ref:STORE1}', 'code': f'{code}-R1', 'name': 'Counter 1'}},
              {'@ref': 'CSH1', '@skip_if': '{q:ZeoPOS.Cashier?user=' + cash_user + '}', '@endpoint': '/zeo-pos/api/r/cashier/', '@body': {'user': cash_user, 'name': 'Counter cashier',
                                                                                 'role': 'supervisor'}},
              {'@endpoint': '/zeo-pos/api/r/cashier/{ref:CSH1}/do/pin/', '@body': {'pin': '4826'}}]
        if ind == 'FNB':   # v1.107.2 (QA 13) the restaurant's orders go to the kitchen: a kitchen station (printer) and quick service – the
            # demo restaurant had sales and closed shifts but no kitchen ticket at all (POS → kitchen → closing)
            ps += [{'@method': 'PATCH', '@endpoint': '/zeo-pos/api/features/', '@body': {'kitchen_plus': True}},
                   {'@method': 'PATCH', '@endpoint': '/zeo-pos/api/app/', '@body': {'kitchen_after_payment': True}},
                   {'@ref': 'STN1', '@skip_if': _q('ZeoPOS.Station', code=f'{code}-K1'), '@endpoint': '/zeo-pos/api/r/station/',
                    '@body': {'store': '{ref:STORE1}', 'code': f'{code}-K1', 'name': 'Hot kitchen', 'all_items': True, 'screen': False, 'printer_route': 'epos', 'printer_address': '192.168.1.50', 'target_minutes': 12}}]
        B.nsheet('POS – setup', 'action', '', 'setup', AS, ps, 'POS › Store, register and the cashier (PIN)', 'POS', 'POS')
        tl = []
        tz = {'AE': '+04:00', 'OM': '+04:00', 'IN': '+05:30'}.get(cc, '+03:00')   # the store's local time
        for k, (y, m, last) in enumerate(months):
            mo = f'{y}-{m:02d}'
            for day in ((5, 14, 23) if big else (12,)):
                dd = _d(y, m, day)
                if str(dd) > today.isoformat():   # v1.106.9 no till shift in the future; v1.106.11 the company's day (the server's UTC day is behind in the Gulf)
                    continue
                ref = f'SH{k}{day}'
                tl.append({'@month': mo, '@ref': ref, '@date': dd, '@time': '09:00', '@endpoint': '/zeo-pos/api/pos/open/',
                           '@body': {'register': '{ref:REG1}', 'cashier': '{ref:CSH1}', 'float': money(500), 'offline': True, 'at': f'{dd}T09:00:00{tz}'}})
                cash = 0.0
                for s in range(4):
                    lines = [{'product': '{ref:ITM' + str(sold[(s + j) % len(sold)]) + '}', 'qty': 1 + (s + j) % 3,
                              'price': money(goods[sold[(s + j) % len(sold)]][3])} for j in range(2)]
                    tot = round(sum(x['qty'] * x['price'] for x in lines), 2)   # shelf prices include VAT at the till
                    cash += tot if s % 2 == 0 else 0
                    tl.append({'@month': mo, '@date': dd, '@time': f'{10 + 2 * s}:15', '@endpoint': '/zeo-pos/api/pos/sale/',
                               '@body': {'register': '{ref:REG1}', 'cashier': '{ref:CSH1}', 'shift': '{ref:' + ref + '}', 'uuid': f'demo-{code}-{ref}-{s}',
                                         'at': f'{dd}T{10 + 2 * s:02d}:15:00{tz}', 'lines': lines,
                                         'payments': [{'method': _q('ZeoPOS.PayMethod', code='CASH' if s % 2 == 0 else 'CARD'), 'amount': tot,
                                                       **({} if s % 2 == 0 else {'reference': f'AUTH{_n(ref + str(s), 6)}'})}]}})
                tl.append({'@month': mo, '@date': dd, '@time': '22:00', '@endpoint': '/zeo-pos/api/pos/close/',
                           '@body': {'register': '{ref:REG1}', 'cashier': '{ref:CSH1}', 'shift': '{ref:' + ref + '}', 'post': True, 'note': 'Day closed (demo).',
                                     # v1.106.13 (QA 13) the drawer counted: the float and the cash sales (without a count the whole
                                     # drawer was booked as cash short – Cash in hand below zero)
                                     'counted': money(500 + cash),
                                     'offline': True, 'at': f'{dd}T22:00:00{tz}'}})
        B.nsheet('POS – shifts', 'action', '', 'monthly', MA, tl, 'POS › Shifts opened, sales at the till, the shift closed and posted', 'POS', 'POS')

    # ------------------------------------------------------------------ Garage (automotive): vehicles and job cards
    if ind == 'AUT':
        from .demo_data import emp
        gv = [{'@method': 'PATCH', '@endpoint': '/zeo-garage/api/app/', '@body': {'warehouse': '{ref:WH1}'}}] if inv else []   # Garage › Setup: the parts store
        techs = [r['code'] for r in rows if 'technician' in r['desig'].lower()] or [rows[-1]['code']]
        for k, c in enumerate(techs[:4]):
            gv.append({'@ref': f'TEC{k}', '@skip_if': '{q:ZeoGarage.Technician?employee=' + emp(c) + '}', '@endpoint': '/zeo-garage/api/r/technician/',
                       '@body': {'employee': emp(c), 'cost_rate': money(45 if k else 60)}})
        cars = [('Toyota', 'Land Cruiser'), ('Nissan', 'Patrol'), ('Lexus', 'ES 350'), ('Mitsubishi', 'Pajero'), ('Kia', 'Sportage'), ('Hyundai', 'Tucson')]
        for k, (brand, model) in enumerate(cars):
            gv.append({'@ref': f'VEH{k}', '@skip_if': _q('ZeoGarage.Vehicle', plate=_n(code + brand + model, 5)), '@endpoint': '/zeo-garage/api/r/vehicle/', '@body': {
                'plate_emirate': 'DXB' if cc == 'AE' else '', 'plate_code': 'ABCDEF'[k], 'plate': _n(code + brand + model, 5), 'customer': '{ref:CUS' + str(k % n_cust) + '}',
                'year': 2018 + k, 'odometer': 40000 + 9000 * k, 'vin': ('JTM' + _n(brand + model + code, 14))[:17]}})
        B.nsheet('Garage – vehicles', 'action', '', 'setup', AS, gv, 'Garage › Vehicles of the customers', 'Garage', 'Garage')
        gj = []
        for k, (y, m, last) in enumerate(months):
            mo = f'{y}-{m:02d}'
            for t in range(3 if big else 2):
                ref = f'JC{k}{t}'
                v = (k * 3 + t) % len(cars)
                d0 = 4 + t * 8
                gj.append({'@month': mo, '@ref': ref, '@date': _d(y, m, d0), '@time': '08:30', '@endpoint': '/zeo-garage/api/r/job/',
                           '@body': {'vehicle': '{ref:VEH' + str(v) + '}', 'customer': '{ref:CUS' + str(v % n_cust) + '}', 'date': _d(y, m, d0),
                                     'job_type': 'service' if t != 1 else 'repair', 'odometer_in': 41000 + 9000 * v + 1500 * k,
                                     'concern': (SD.get('concerns') or ('Periodic service', 'Squeal when braking'))[0 if t != 1 else 1]}})
                parts = [(0, 5), (1, 1)] if t != 1 else [(2, 1)]
                for ik, q in parts:
                    gj.append({'@month': mo, '@date': _d(y, m, d0), '@endpoint': '/zeo-garage/api/r/line/',
                               '@body': {'job': '{ref:' + ref + '}', 'kind': 'part', 'product': '{ref:ITM' + str(ik) + '}', 'qty': q, 'price': money(goods[ik][3])}})
                gj.append({'@month': mo, '@date': _d(y, m, d0), '@endpoint': '/zeo-garage/api/r/line/',
                           '@body': {'job': '{ref:' + ref + '}', 'kind': 'labour', 'description': snm, 'qty': 1.5 if t != 1 else 2, 'price': money(sp)}})
                tech = {'technician': '{ref:TEC' + str((k + t) % min(4, len(techs))) + '}'}
                for act_, body in (('estimate', {}), ('approve', {'via': 'counter', 'name': 'Customer (demo)'}), ('start', tech), ('issue', {}), ('stop', tech),
                                   ('ready', {}), ('invoice', {'date': _d(y, m, d0 + 1)}), ('pay', {}), ('deliver', {'handed_to': 'Owner (demo)'})):
                    if act_ == 'pay':   # the customer pays at the counter before the car is released
                        gj.append({'@month': mo, '@date': _d(y, m, d0 + 1), '@endpoint': '/zeo-ledger/api/r/doc/{q:ZeoLedger.Document?kind=invoice&source=garage&partner={ref:CUS'
                                   + str(v % n_cust) + '}}/do/pay/', '@body': {'date': _d(y, m, d0 + 1), 'journal': bank, 'method': 'card' if t else 'cash',
                                                                         'reference': f'GAR-{_n(ref + mo, 6)}'}})
                        continue
                    gj.append({'@month': mo, '@date': _d(y, m, d0 + (1 if act_ in ('ready', 'invoice', 'deliver') else 0)),
                               '@endpoint': '/zeo-garage/api/r/job/{ref:' + ref + '}/do/' + act_ + '/', '@body': body})
        B.nsheet('Garage – job cards', 'action', '', 'monthly', MA, gj, 'Garage › Job cards: estimate, approval, work, parts, invoice and delivery', 'Garage', 'Garage')
