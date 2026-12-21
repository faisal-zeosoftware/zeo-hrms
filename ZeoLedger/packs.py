"""Accounting packs: the UAE chart of accounts (codes that the other ZEO apps already post to: Inventory 1400 / 2150 / 5000 …, Payroll
accruals, Property VAT output 2210), the UAE VAT codes and the standard journals. IFRS presentation; corporate-tax treatment per account."""


def a(code, name, group, **kw):
    return {'code': code, 'name': name, 'group': group, **kw}


UAE_COA = [
    a('1000', 'Cash in hand', 'cash', control='bank'), a('1010', 'Bank – current account', 'bank', control='bank', reconcile=True),
    a('1015', 'Card and online receipts (clearing)', 'bank', control='bank'),
    a('1200', 'Trade receivables', 'receivable', control='receivable', reconcile=True), a('1210', 'Other receivables', 'current_asset'),
    a('1250', 'Post-dated cheques received', 'current_asset'), a('1300', 'Prepayments', 'prepayment'), a('1310', 'Deposits paid', 'current_asset'),
    a('1320', 'Advances to suppliers', 'current_asset'), a('1330', 'Staff advances and loans', 'current_asset'),
    a('1350', 'VAT recoverable (input)', 'current_asset'),
    a('1400', 'Inventory', 'inventory'), a('1410', 'Stock in transit', 'inventory'), a('1450', 'Work in progress', 'inventory'),
    a('1490', 'Inventory provision', 'inventory'),
    a('1500', 'Property, plant and equipment', 'fixed_asset'), a('1510', 'Furniture and fixtures', 'fixed_asset'), a('1520', 'Vehicles', 'fixed_asset'),
    a('1530', 'Computers and IT equipment', 'fixed_asset'), a('1590', 'Accumulated depreciation', 'accum_depr'),
    a('1600', 'Intangible assets', 'non_current_asset'), a('1700', 'Right-of-use assets (leases)', 'non_current_asset'),
    a('1999', 'Suspense', 'current_asset'),
    a('2100', 'Trade payables', 'payable', control='payable', reconcile=True), a('2150', 'Goods received not invoiced (GRNI)', 'current_liability'),
    a('2155', 'Shipment clearing', 'current_liability'), a('2160', 'Landed cost clearing', 'current_liability'),
    a('2165', 'Landed cost accrual (estimates)', 'current_liability'), a('2170', 'Consignment payable', 'current_liability'),
    a('2190', 'Commissions payable', 'current_liability'), a('2200', 'Accrued expenses', 'current_liability'),
    a('2210', 'VAT output', 'tax'), a('2220', 'VAT payable to the FTA', 'tax'), a('2230', 'Corporate tax payable', 'tax'),
    a('2250', 'Post-dated cheques issued', 'current_liability'), a('2300', 'Salaries payable', 'current_liability'),
    a('2310', 'Leave salary and air ticket provision', 'current_liability'), a('2330', 'Pension contributions payable (GPSSA / ADPF)', 'current_liability'),
    a('2400', 'Customer deposits and advances', 'current_liability'), a('2500', 'Amounts due to owners', 'current_liability'),
    a('2510', 'Brokers payable', 'current_liability'), a('2600', 'Provision for end-of-service benefits (gratuity)', 'non_current_liability'),
    a('2700', 'Bank loans', 'non_current_liability'), a('2750', 'Lease liabilities', 'non_current_liability'),
    a('3000', 'Share capital', 'equity'), a('3100', 'Owners\' current account', 'equity'), a('3150', 'Statutory reserve', 'equity'),
    a('3200', 'Retained earnings', 'retained'), a('3900', 'Opening balance equity', 'equity'),
    a('4000', 'Sales revenue', 'revenue'), a('4050', 'Service revenue', 'revenue'), a('4100', 'Sales returns and allowances', 'revenue'),
    a('4900', 'Other income', 'other_income'), a('4910', 'Exchange gain', 'other_income'), a('4920', 'Dividend income', 'other_income', ct_treatment='exempt_income'),
    a('4930', 'Gain / loss on disposal of fixed assets', 'other_income'),   # v1.106.9 gap 11
    a('5000', 'Cost of goods sold', 'cost_of_sales'), a('5100', 'Purchases', 'cost_of_sales'), a('5110', 'Change in inventory', 'cost_of_sales'),
    a('5810', 'Stock adjustment', 'cost_of_sales'), a('5820', 'Count variance', 'cost_of_sales'), a('5830', 'Scrap and write-off', 'cost_of_sales'),
    a('5840', 'Purchase price variance', 'cost_of_sales'), a('5845', 'Cost variance', 'cost_of_sales'), a('5850', 'Inventory revaluation', 'cost_of_sales'),
    a('5860', 'Inventory write-down (NRV)', 'cost_of_sales'), a('5870', 'Internal consumption', 'cost_of_sales'),
    a('6000', 'Salaries and wages', 'expense'), a('6100', 'Allowances', 'expense'), a('6150', 'End-of-service benefits', 'expense'),
    a('6160', 'Leave salary and air tickets', 'expense'), a('6190', 'Other staff costs', 'expense'), a('6200', 'Rent', 'expense'),
    a('6300', 'Commission', 'expense'), a('6400', 'Repairs and maintenance', 'expense'), a('6500', 'Utilities', 'expense'),
    a('6550', 'Telephone and internet', 'expense'), a('6600', 'Depreciation', 'depreciation'), a('6650', 'Licences and government fees', 'expense'),
    a('6700', 'Bank charges', 'expense'), a('6750', 'Professional fees', 'expense'), a('6800', 'Entertainment', 'expense', ct_treatment='half'),
    a('6850', 'Fines and penalties', 'other_expense', ct_treatment='non_deductible'), a('6860', 'Donations', 'other_expense', ct_treatment='non_deductible'),
    a('6900', 'Finance cost (interest)', 'finance_cost'), a('6910', 'Exchange loss', 'other_expense'), a('6990', 'Rounding difference', 'other_expense'),
    a('7000', 'Other operating expenses', 'expense'), a('8900', 'Corporate tax expense', 'income_tax', ct_treatment='ct_expense'),
]

UAE_TAX = [
    {'code': 'SR', 'name': 'Standard rated 5 %', 'use': 'sale', 'treatment': 'SR', 'rate': 5, 'account': '@account:2210'},
    {'code': 'ZR', 'name': 'Zero rated (exports …)', 'use': 'sale', 'treatment': 'ZR', 'rate': 0, 'account': '@account:2210'},
    {'code': 'EX', 'name': 'Exempt', 'use': 'sale', 'treatment': 'EX', 'rate': 0},
    {'code': 'OS', 'name': 'Out of scope', 'use': 'sale', 'treatment': 'OS', 'rate': 0},
    {'code': 'SR-P', 'name': 'Standard rated purchase 5 %', 'use': 'purchase', 'treatment': 'SR', 'rate': 5, 'account': '@account:1350'},
    {'code': 'ZR-P', 'name': 'Zero rated purchase', 'use': 'purchase', 'treatment': 'ZR', 'rate': 0},
    {'code': 'EX-P', 'name': 'Exempt purchase', 'use': 'purchase', 'treatment': 'EX', 'rate': 0},
    {'code': 'RC', 'name': 'Reverse charge – imported services 5 %', 'use': 'purchase', 'treatment': 'RC', 'rate': 5, 'account': '@account:1350',
     'rc_account': '@account:2210'},
    {'code': 'IM', 'name': 'Imported goods (customs) 5 %', 'use': 'purchase', 'treatment': 'IM', 'rate': 5, 'account': '@account:1350', 'rc_account': '@account:2210'},
    {'code': 'BL', 'name': 'Blocked input tax (entertainment, motor vehicles …)', 'use': 'purchase', 'treatment': 'BL', 'rate': 5, 'recoverable': 0},
]

JOURNALS = [
    {'code': 'GJ', 'name': 'General journal', 'kind': 'general'}, {'code': 'SAL', 'name': 'Sales', 'kind': 'sale'},
    {'code': 'PUR', 'name': 'Purchases', 'kind': 'purchase'}, {'code': 'BNK', 'name': 'Bank', 'kind': 'bank', 'account': '@account:1010', 'pdc_account': '@account:1250'},
    {'code': 'CSH', 'name': 'Cash', 'kind': 'cash', 'account': '@account:1000'}, {'code': 'OPN', 'name': 'Opening balances', 'kind': 'opening'},
    {'code': 'FX', 'name': 'Exchange revaluation', 'kind': 'fx'}, {'code': 'YE', 'name': 'Year end', 'kind': 'closing'},
    {'code': 'ZEO', 'name': 'From other ZEO apps (payroll, inventory …)', 'kind': 'outbox'},
]

PACKS = {
    'uae': {'label': 'UAE – IFRS chart, VAT 5 %', 'description': 'A chart of accounts for a UAE company (the codes the other ZEO apps post to), the VAT codes for VAT 201 and the standard journals.',
            'highlights': [f'{len(UAE_COA)} accounts', f'{len(UAE_TAX)} VAT codes', f'{len(JOURNALS)} journals'],
            'rows': {'account': UAE_COA, 'tax': UAE_TAX, 'journal': JOURNALS}},
    'general': {'label': 'General (no VAT)', 'description': 'The same chart of accounts and journals without VAT codes – for a company not registered for VAT.',
                'highlights': [f'{len(UAE_COA)} accounts', f'{len(JOURNALS)} journals'],
                'rows': {'account': UAE_COA, 'journal': JOURNALS}, 'after': lambda app, user: _no_vat(app)},
}


def _no_vat(app):
    """v1.106.9 a company set up with "General (no VAT)" (Qatar, Kuwait, …) was left "VAT registered": its invoices picked any 5 % code,
    and the VAT return and the VAT checks of Accounting applied. Only while it has no active VAT code of another pack."""
    from .models import Tax
    s = app.settings()
    if s.vat_registered and not Tax.objects.filter(is_active=True).exclude(rate=0).exists():
        s.vat_registered = False
        s.save(update_fields=['vat_registered'])
    # v1.106.11 the tax country follows the company's country (Qatar, Kuwait) as the GCC / India packs set theirs: a Qatar company kept
    # "UAE" and was offered the UAE VAT 201 return
    try:
        from .app import _company_cc
        cc = {'QAT': 'QA', 'KWT': 'KW'}.get(_company_cc(), _company_cc())
        if cc in ('QA', 'KW'):
            _tax_country(cc)
    except Exception:   # noqa: BLE001
        pass


# ------------------------------------------------------------------ v1.83.1.4 Arabic account names, industry charts and GCC tax packs (#146)
AR_NAMES = {
    '1000': 'النقد في الصندوق', '1010': 'البنك – الحساب الجاري', '1015': 'مقبوضات البطاقات والإنترنت (حساب وسيط)', '1200': 'الذمم المدينة التجارية',
    '1210': 'ذمم مدينة أخرى', '1250': 'شيكات مؤجلة مستلمة', '1300': 'مصروفات مدفوعة مقدماً', '1310': 'ودائع مدفوعة', '1320': 'دفعات مقدمة للموردين',
    '1330': 'سلف وقروض الموظفين', '1350': 'ضريبة القيمة المضافة القابلة للاسترداد (المدخلات)', '1400': 'المخزون', '1410': 'بضاعة في الطريق',
    '1450': 'أعمال تحت التنفيذ', '1490': 'مخصص المخزون', '1500': 'الممتلكات والآلات والمعدات', '1510': 'الأثاث والتجهيزات', '1520': 'المركبات',
    '1530': 'أجهزة الحاسوب وتقنية المعلومات', '1590': 'مجمع الإهلاك', '1600': 'الأصول غير الملموسة', '1700': 'أصول حق الاستخدام (عقود الإيجار)',
    '1999': 'حساب معلق', '2100': 'الذمم الدائنة التجارية', '2150': 'بضاعة مستلمة لم تُفوتر', '2155': 'حساب وسيط للشحنات', '2160': 'حساب وسيط لتكاليف الاستيراد',
    '2165': 'تكاليف استيراد مستحقة (تقديرية)', '2170': 'ذمم الأمانات الدائنة', '2190': 'عمولات مستحقة الدفع', '2200': 'مصروفات مستحقة',
    '2210': 'ضريبة القيمة المضافة على المخرجات', '2220': 'ضريبة القيمة المضافة المستحقة للهيئة', '2230': 'ضريبة الشركات المستحقة',
    '2250': 'شيكات مؤجلة صادرة', '2300': 'رواتب مستحقة الدفع', '2310': 'مخصص رواتب الإجازات وتذاكر السفر', '2330': 'اشتراكات التقاعد المستحقة',
    '2400': 'دفعات مقدمة وتأمينات العملاء', '2500': 'مبالغ مستحقة للملاك', '2510': 'وسطاء دائنون', '2600': 'مخصص مكافأة نهاية الخدمة',
    '2700': 'قروض بنكية', '2750': 'التزامات عقود الإيجار', '3000': 'رأس المال', '3100': 'الحساب الجاري للملاك', '3150': 'الاحتياطي القانوني',
    '3200': 'الأرباح المحتجزة', '3900': 'حقوق ملكية الأرصدة الافتتاحية', '4000': 'إيرادات المبيعات', '4050': 'إيرادات الخدمات',
    '4100': 'مردودات ومسموحات المبيعات', '4900': 'إيرادات أخرى', '4910': 'أرباح فروق العملة', '4920': 'إيرادات توزيعات الأرباح', '4930': 'أرباح / خسائر بيع الأصول الثابتة',
    '5000': 'تكلفة البضاعة المباعة', '5100': 'المشتريات', '5110': 'التغير في المخزون', '5810': 'تسوية المخزون', '5820': 'فروق الجرد',
    '5830': 'الهالك والشطب', '5840': 'فروق أسعار الشراء', '5845': 'فروق التكلفة', '5850': 'إعادة تقييم المخزون', '5860': 'تخفيض المخزون (صافي القيمة البيعية)',
    '5870': 'الاستهلاك الداخلي', '6000': 'الرواتب والأجور', '6100': 'البدلات', '6150': 'مكافأة نهاية الخدمة', '6160': 'رواتب الإجازات وتذاكر السفر',
    '6190': 'تكاليف موظفين أخرى', '6200': 'الإيجار', '6300': 'العمولات', '6400': 'الإصلاح والصيانة', '6500': 'المرافق', '6550': 'الهاتف والإنترنت',
    '6600': 'الإهلاك', '6650': 'الرخص والرسوم الحكومية', '6700': 'رسوم بنكية', '6750': 'أتعاب مهنية', '6800': 'الضيافة', '6850': 'الغرامات والمخالفات',
    '6860': 'التبرعات', '6900': 'تكلفة التمويل (الفوائد)', '6910': 'خسائر فروق العملة', '6990': 'فروق التقريب', '7000': 'مصروفات تشغيلية أخرى',
    '8900': 'مصروف ضريبة الشركات',
}
for _a in UAE_COA:
    _a.setdefault('name_ar', AR_NAMES.get(_a['code'], ''))


def ar(code, name, group, name_ar, **kw):
    return {'code': code, 'name': name, 'group': group, 'name_ar': name_ar, **kw}


INDUSTRY_ACCOUNTS = {
    'trading': [ar('1420', 'Goods in bonded / free-zone warehouse', 'inventory', 'بضاعة في مستودع جمركي / منطقة حرة'),
                ar('4010', 'Export sales', 'revenue', 'مبيعات التصدير'), ar('5200', 'Freight and customs on purchases', 'cost_of_sales', 'الشحن والجمارك على المشتريات'),
                ar('6350', 'Distribution and delivery', 'expense', 'التوزيع والتوصيل')],
    'contracting': [ar('1240', 'Retention receivable', 'receivable', 'محتجزات مدينة', control='receivable'),
                    ar('1260', 'Contract assets (unbilled work)', 'current_asset', 'أصول العقود (أعمال غير مفوترة)'),
                    ar('2120', 'Retention payable to subcontractors', 'current_liability', 'محتجزات مقاولي الباطن الدائنة'),
                    ar('2410', 'Contract liabilities (billed in advance)', 'current_liability', 'التزامات العقود (مفوتر مقدماً)'),
                    ar('2420', 'Provision for contract losses', 'current_liability', 'مخصص خسائر العقود'),
                    ar('4200', 'Contract revenue', 'revenue', 'إيرادات العقود'), ar('5300', 'Subcontractor costs', 'cost_of_sales', 'تكاليف مقاولي الباطن'),
                    ar('5310', 'Site materials', 'cost_of_sales', 'مواد الموقع'), ar('5320', 'Site labour', 'cost_of_sales', 'عمالة الموقع'),
                    ar('5330', 'Plant and equipment hire', 'cost_of_sales', 'استئجار المعدات')],
    'services': [ar('1270', 'Unbilled revenue', 'current_asset', 'إيرادات غير مفوترة'), ar('2430', 'Deferred revenue', 'current_liability', 'إيرادات مؤجلة'),
                 ar('4060', 'Subscription revenue', 'revenue', 'إيرادات الاشتراكات'), ar('5400', 'Cost of services', 'cost_of_sales', 'تكلفة الخدمات'),
                 ar('6360', 'Subcontracted services', 'expense', 'خدمات من الباطن')],
    'real_estate': [ar('1550', 'Investment property', 'non_current_asset', 'عقارات استثمارية'), ar('1560', 'Property under development', 'non_current_asset', 'عقارات قيد التطوير'),
                    ar('1280', 'Rent receivable', 'receivable', 'إيجارات مدينة', control='receivable'),
                    ar('2440', 'Security deposits from tenants', 'current_liability', 'تأمينات المستأجرين'),
                    ar('2450', 'Rent received in advance', 'current_liability', 'إيجارات مقبوضة مقدماً'), ar('2460', 'Escrow – off-plan sales', 'current_liability', 'حساب الضمان – مبيعات على الخارطة'),
                    ar('4300', 'Rental income', 'revenue', 'إيرادات الإيجار'), ar('4310', 'Service charges', 'revenue', 'رسوم الخدمات'),
                    ar('4320', 'Property sales', 'revenue', 'مبيعات العقارات'), ar('5500', 'Property operating costs', 'cost_of_sales', 'تكاليف تشغيل العقارات'),
                    # v1.105.2 the rest of the accounts the Property app posts to
                    ar('2470', 'Government fees collected (passed on)', 'current_liability', 'رسوم حكومية محصلة (لصالح الجهات)'),
                    ar('4315', 'Utility recharge income', 'revenue', 'إيرادات إعادة تحميل المرافق'), ar('4330', 'Property fees income', 'revenue', 'إيرادات رسوم العقارات'),
                    ar('4335', 'Maintenance recharge income', 'revenue', 'إيرادات إعادة تحميل الصيانة'), ar('4340', 'Management fee income', 'revenue', 'إيرادات رسوم الإدارة'),
                    ar('4390', 'Other property income', 'revenue', 'إيرادات عقارية أخرى'),
                    ar('5510', 'Cost of properties sold', 'cost_of_sales', 'تكلفة العقارات المباعة')],
    'manufacturing': [ar('1401', 'Raw materials', 'inventory', 'المواد الخام'), ar('1402', 'Packing materials', 'inventory', 'مواد التعبئة'),
                      ar('1460', 'Finished goods', 'inventory', 'البضاعة التامة الصنع'), ar('5600', 'Direct materials consumed', 'cost_of_sales', 'المواد المباشرة المستهلكة'),
                      ar('5610', 'Direct labour', 'cost_of_sales', 'العمالة المباشرة'), ar('5620', 'Factory overheads', 'cost_of_sales', 'المصروفات الصناعية غير المباشرة'),
                      ar('5630', 'Labour absorbed', 'cost_of_sales', 'العمالة المحمّلة'), ar('5640', 'Overheads absorbed', 'cost_of_sales', 'المصروفات غير المباشرة المحمّلة'),
                      ar('5650', 'Production variances', 'cost_of_sales', 'فروق الإنتاج'), ar('5660', 'Scrap and waste', 'cost_of_sales', 'الهالك والفاقد')],
    'healthcare': [ar('1290', 'Insurance receivables', 'receivable', 'ذمم شركات التأمين', control='receivable'),
                   ar('1291', 'Claims rejected (to resubmit)', 'current_asset', 'مطالبات مرفوضة (لإعادة التقديم)'),
                   ar('1405', 'Medical supplies and pharmacy stock', 'inventory', 'المستلزمات الطبية ومخزون الصيدلية'),
                   ar('4400', 'Patient revenue – cash', 'revenue', 'إيرادات المرضى – نقداً'), ar('4410', 'Patient revenue – insurance', 'revenue', 'إيرادات المرضى – تأمين'),
                   ar('4420', 'Insurance rejections and discounts', 'revenue', 'رفض ومطالبات وخصومات التأمين'),
                   ar('5700', 'Medical supplies consumed', 'cost_of_sales', 'المستلزمات الطبية المستهلكة'), ar('5710', 'Doctors\' fees', 'cost_of_sales', 'أتعاب الأطباء'),
                   ar('6370', 'Medical licences and accreditation', 'expense', 'التراخيص والاعتمادات الطبية')],
}
INDUSTRY_LABELS = {
    'trading': ('Trading', 'التجارة', 'Bonded stock, export sales, freight and customs on purchases. Inventory posts to 1400 / 2150 / 5000.'),
    'contracting': ('Contracting', 'المقاولات', 'Retentions both ways, contract assets and liabilities, contract revenue and site costs. Projects and Manufacturing post their WIP to 1450.'),
    'services': ('Services', 'الخدمات', 'Unbilled and deferred revenue, subscriptions, cost of services.'),
    'real_estate': ('Real estate', 'العقارات', 'Investment property, tenant deposits, rent in advance, escrow, rental and service-charge income. The Property app posts its invoices and receipts here.'),
    'manufacturing': ('Manufacturing', 'التصنيع', 'Raw materials, packing, finished goods, direct costs, absorbed labour and overheads, variances. Manufacturing posts WIP to 1450.'),
    'healthcare': ('Healthcare', 'الرعاية الصحية', 'Insurance receivables and rejections, pharmacy stock, patient revenue cash and insurance, doctors\' fees.'),
}
for _k, (_l, _la, _d) in INDUSTRY_LABELS.items():
    PACKS[f'uae_{_k}'] = {'label': f'UAE – {_l} (IFRS chart, VAT 5 %)', 'description': f'The UAE chart of accounts with Arabic names, the VAT codes and journals, '
                          f'plus the {_l.lower()} accounts: {_d}',
                          'highlights': [f'{len(UAE_COA) + len(INDUSTRY_ACCOUNTS[_k])} accounts', f'{len(UAE_TAX) + 1} VAT codes', f'{len(JOURNALS)} journals'],
                          'rows': {'account': UAE_COA + INDUSTRY_ACCOUNTS[_k], 'tax': UAE_TAX, 'journal': JOURNALS}}

# designated zones (Article 51 of the VAT Executive Regulation, Cabinet Decision 52 of 2017 as amended by Cabinet Decision 88 of 2021):
# goods supplied within / between designated zones that are not consumed in the State are outside the scope of UAE VAT
DZ_TAX = {'code': 'DZ', 'name': 'Designated zone – goods outside the scope (Art. 51 Executive Regulation)', 'use': 'sale', 'treatment': 'OS', 'rate': 0}
UAE_TAX.append(DZ_TAX)
for _p in ('uae',):
    PACKS[_p]['highlights'] = [f'{len(UAE_COA)} accounts', f'{len(UAE_TAX)} VAT codes', f'{len(JOURNALS)} journals']


def _tax_country(cc):
    """v1.101.2 the country of the returns and e-invoices follows the VAT pack installed (a Saudi company kept "UAE" and its VAT return
    and ZATCA buttons stayed hidden) – only while it is still the default and no return was filed"""
    from .models import LedgerSettings
    s = LedgerSettings.objects.first()
    if s is not None and s.tax_country in ('AE', '') and s.tax_country != cc:
        try:
            from .models import VatReturn
            if VatReturn.objects.exists():
                return
        except Exception:   # noqa: BLE001
            pass
        LedgerSettings.objects.filter(pk=s.pk).update(tax_country=cc)
    # v1.107.2 (QA 13) the India pack: the statutory financial year 1 April – 31 March while the year is still the default and nothing was
    # posted (an Indian company whose Accounting was activated after the company was made kept January – December)
    s = LedgerSettings.objects.first()
    if s is not None and cc == 'IN' and (s.fy_start_month or 1) == 1 and (s.fy_start_day or 1) == 1:
        try:
            from .models import Entry
            if Entry.objects.exists():
                return
        except Exception:   # noqa: BLE001
            return
        LedgerSettings.objects.filter(pk=s.pk).update(fy_start_month=4, fy_start_day=1)


def _gcc_tax(country, rate, p, account_out='@account:2210', account_in='@account:1350'):
    return [{'code': f'{p}-SR', 'name': f'{country} standard rated {rate} %', 'use': 'sale', 'treatment': 'SR', 'rate': rate, 'account': account_out},
            {'code': f'{p}-ZR', 'name': f'{country} zero rated', 'use': 'sale', 'treatment': 'ZR', 'rate': 0, 'account': account_out},
            {'code': f'{p}-EXP', 'name': f'{country} exports (zero rated)', 'use': 'sale', 'treatment': 'ZR', 'rate': 0, 'account': account_out, 'export': True},   # v1.97.0
            {'code': f'{p}-EX', 'name': f'{country} exempt', 'use': 'sale', 'treatment': 'EX', 'rate': 0},
            {'code': f'{p}-OS', 'name': f'{country} out of scope', 'use': 'sale', 'treatment': 'OS', 'rate': 0},
            {'code': f'{p}-SRP', 'name': f'{country} standard rated purchase {rate} %', 'use': 'purchase', 'treatment': 'SR', 'rate': rate, 'account': account_in},
            {'code': f'{p}-RC', 'name': f'{country} reverse charge – imported services {rate} %', 'use': 'purchase', 'treatment': 'RC', 'rate': rate,
             'account': account_in, 'rc_account': account_out},
            {'code': f'{p}-IM', 'name': f'{country} imported goods {rate} %', 'use': 'purchase', 'treatment': 'IM', 'rate': rate, 'account': account_in,
             'rc_account': account_out}]


# standard rates checked against the official sources (ZATCA, NBR Bahrain, Oman Tax Authority) as summarised by PwC's GCC indirect tax roundup Q3 2026:
# Saudi Arabia 15 %, Bahrain 10 %, Oman 5 % – the VAT returns of those countries are not part of these packs (the codes, rates and accounts only)
for _key, _pfx, _country, _rate, _ar in (('ksa', 'KSA', 'Saudi Arabia', 15, 'السعودية'), ('bahrain', 'BH', 'Bahrain', 10, 'البحرين'), ('oman', 'OM', 'Oman', 5, 'عُمان')):
    PACKS[f'gcc_{_key}'] = {'label': f'{_country} – VAT {_rate} %', 'description': f'The same chart of accounts and journals with the {_country} VAT codes '
                            f'({_rate} % standard, zero rated, exempt, out of scope, reverse charge, imports). The {_country} VAT return is in Accounting › Reports.',
                            'highlights': [f'{len(UAE_COA)} accounts', '8 VAT codes', f'{len(JOURNALS)} journals'],
                            'rows': {'account': UAE_COA, 'tax': _gcc_tax(_country, _rate, _pfx), 'journal': JOURNALS},
                            'after': (lambda cc: (lambda app, user: _tax_country(cc)))({'KSA': 'SA', 'BH': 'BH', 'OM': 'OM'}[_pfx])}


# v1.100.0 India – GST (checked against CBIC: IGST Act s.12(3)(a) – works on immovable property are supplied where the property is; CGST Act s.51 –
# TDS under GST by government deductors). A supply within the state carries CGST + SGST (half each, the split account); between states IGST.
# The GST returns (GSTR-1 / 3B), HSN / SAC summaries and the IRN e-invoice are not part of this pack (codes, rates and accounts only).
IN_ACCOUNTS = [a('1351', 'CGST input credit', 'current_asset'), a('1352', 'SGST / UTGST input credit', 'current_asset'), a('1353', 'IGST input credit', 'current_asset'),
               a('1361', 'Income-tax TDS receivable (deducted by customers)', 'current_asset'), a('1362', 'GST TDS receivable (deducted by customers)', 'current_asset'),
               a('2211', 'CGST output', 'tax'), a('2212', 'SGST / UTGST output', 'tax'), a('2213', 'IGST output', 'tax'),
               a('2340', 'Income-tax TDS payable', 'current_liability'), a('2341', 'GST TDS payable', 'current_liability')]


def _in_tax():
    # v1.106.13 (QA 11) every code is a GST code ("gst": the CGST + SGST / IGST split by the place of supply, the GST head on each line, out
    # of the UAE VAT boxes). Without it an Indian company's invoices posted CGST / SGST without their head – GSTR-3B showed no tax – and in
    # the UAE VAT 201 box 1b.
    S_ = {'gst': True, 'account': '@account:2211', 'sgst_account': '@account:2212', 'igst_account': '@account:2213'}
    P_ = {'gst': True, 'account': '@account:1351', 'sgst_account': '@account:1352', 'igst_account': '@account:1353'}
    out = []
    for r in (18, 5, 40):   # v1.101.2 GST 2.0 from 22 September 2025 (#224): 5 %, 18 % and 40 %; the 12 % and 28 % slabs removed
        out += [{'code': f'IN-GST{r}', 'name': f'GST {r} % within the state (CGST {r / 2:g} % + SGST {r / 2:g} %)', 'use': 'sale', 'treatment': 'SR', 'rate': r, **S_},
                {'code': f'IN-IGST{r}', 'name': f'IGST {r} % between states', 'use': 'sale', 'treatment': 'SR', 'rate': r, **S_},
                {'code': f'IN-GST{r}-P', 'name': f'GST {r} % purchase within the state (CGST + SGST)', 'use': 'purchase', 'treatment': 'SR', 'rate': r, **P_},
                {'code': f'IN-IGST{r}-P', 'name': f'IGST {r} % purchase between states', 'use': 'purchase', 'treatment': 'SR', 'rate': r, **P_}]
    out += [{'code': 'IN-ZR', 'name': 'Zero rated (exports, SEZ)', 'use': 'sale', 'treatment': 'ZR', 'rate': 0, 'export': True, **S_},
            {'code': 'IN-EX', 'name': 'Exempt / nil rated', 'use': 'sale', 'treatment': 'EX', 'rate': 0, 'gst': True},
            {'code': 'IN-OS', 'name': 'Non-GST supply (outside GST)', 'use': 'sale', 'treatment': 'OS', 'rate': 0, 'gst': True},
            {'code': 'IN-RC', 'name': 'Reverse charge (IGST 18 %)', 'use': 'purchase', 'treatment': 'RC', 'rate': 18, **P_, 'account': '@account:1353',
             'rc_account': '@account:2213'}]
    return out


IN_TAX = _in_tax()
PACKS['india'] = {'label': 'India – GST (CGST + SGST / IGST)', 'description': 'The chart of accounts and journals with the GST accounts and codes: 5, 18 and 40 % (GST 2.0) '
                  'within the state (CGST + SGST) and between states (IGST), zero rated, exempt, non-GST, reverse charge; TDS payable and receivable. '
                  'The GST returns and the IRN e-invoice are not included.',
                  'highlights': [f'{len(UAE_COA) + len(IN_ACCOUNTS)} accounts', f'{len(IN_TAX)} GST codes', f'{len(JOURNALS)} journals'],
                  'rows': {'account': UAE_COA + IN_ACCOUNTS, 'tax': IN_TAX, 'journal': JOURNALS}, 'after': lambda app, user: _tax_country('IN')}
