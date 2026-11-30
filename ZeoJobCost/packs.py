"""Job Costing industry packs (v1.94.0): the cost types and categories, contract and job types and line layouts a company starts with.
Each pack also pre-ticks its Features (app.presets) – everything can be changed after activation."""

TYPES = [{'code': 'MAT', 'name': 'Material', 'name_ar': 'المواد', 'kind': 'material', 'account': '5110', 'sequence': 10},
         {'code': 'LAB', 'name': 'Labour', 'name_ar': 'العمالة', 'kind': 'labour', 'account': '5120', 'sequence': 20},
         {'code': 'SUB', 'name': 'Subcontract', 'name_ar': 'مقاولو الباطن', 'kind': 'subcontract', 'account': '5130', 'sequence': 30},
         {'code': 'EQP', 'name': 'Equipment', 'name_ar': 'المعدات', 'kind': 'equipment', 'account': '5140', 'sequence': 40},
         {'code': 'OH', 'name': 'Overheads', 'name_ar': 'المصاريف غير المباشرة', 'kind': 'overhead', 'account': '5150', 'sequence': 50}]


def cat(code, t, name, ar, default=False):
    return {'cost_type': f'@costtype:{t}', 'code': code, 'name': name, 'name_ar': ar, 'is_default': default}


COMMON = [cat('MAT-GEN', 'MAT', 'General materials', 'مواد عامة', True), cat('LAB-SITE', 'LAB', 'Site labour', 'عمالة الموقع', True),
          cat('SUB-GEN', 'SUB', 'General subcontract', 'مقاولة باطن عامة', True), cat('EQP-HIRE', 'EQP', 'Equipment hire', 'استئجار المعدات', True),
          cat('OH-SITE', 'OH', 'Site overheads', 'مصاريف الموقع', True), cat('OH-HSE', 'OH', 'HSE (safety)', 'الصحة والسلامة والبيئة'),
          cat('OH-IDLE', 'OH', 'Idle and standby time', 'وقت التوقف والانتظار'), cat('OH-DEF', 'OH', 'Defects and warranty', 'العيوب والضمان'),
          # v1.97.0 labour on site
          cat('OH-CAMP', 'OH', 'Camp and accommodation', 'السكن والمعسكر'), cat('OH-TRN', 'OH', 'Site transport', 'نقل الموقع'),
          cat('LAB-AGY', 'LAB', 'Agency labour', 'عمالة التوريد')]

CONTRACTS = [{'code': 'LS', 'name': 'Lump sum', 'billing': 'progress'}, {'code': 'RM', 'name': 'Re-measured', 'billing': 'unit_price'},
             {'code': 'CP', 'name': 'Cost-plus', 'billing': 'cost_plus'}, {'code': 'TM', 'name': 'Time and materials', 'billing': 'tm'},
             {'code': 'DB', 'name': 'Design and build', 'billing': 'milestone'}]


def part(label, ar, account, category, billing='with the line', charged_as='amount', base=None, pct=None):
    p = {'label': label, 'label_ar': ar, 'charged_as': charged_as, 'revenue_account': account, 'category': category, 'billing': billing, 'printed': True}
    if charged_as == 'pct':
        p.update(base=base, pct=pct)
    return p


LAYOUTS = {
    'ONE': {'code': 'ONE', 'name': 'One rate', 'parts': [], 'info_cols': [], 'measurement': 'none'},
    'MI': {'code': 'MI', 'name': 'Material and installation', 'measurement': 'none', 'info_cols': [],
           'parts': [part('Material', 'المواد', '4110', 'MAT-GEN', 'on delivery'), part('Installation', 'التركيب', '4120', 'LAB-SITE', 'by % installed')]},
    'SIT': {'code': 'SIT', 'name': 'Supply, installation and testing', 'measurement': 'none', 'info_cols': [{'label': 'Brand / model', 'type': 'text', 'printed': True}],
            'parts': [part('Supply', 'التوريد', '4110', 'MAT-GEN', 'on delivery'), part('Installation', 'التركيب', '4120', 'LAB-SITE', 'by % installed'),
                      part('Testing and commissioning', 'الاختبار والتشغيل', '4120', 'SUB-GEN', 'on completion')]},
    'MFI': {'code': 'MFI', 'name': 'Material, fabrication and installation', 'measurement': 'nos_l_kgm',
            'info_cols': [{'label': 'Section size', 'type': 'text', 'printed': True}, {'label': 'Unit weight kg/m', 'type': 'number', 'printed': True},
                          {'label': 'Drawing ref.', 'type': 'text', 'printed': False}],
            'parts': [part('Material', 'المواد', '4110', 'MAT-GEN', 'on delivery'), part('Fabrication', 'التصنيع', '4120', 'LAB-SITE', 'by % fabricated'),
                      part('Painting / galvanising', 'الدهان / الجلفنة', '4120', 'SUB-GEN', 'with fabrication', 'pct', 1, 12),
                      part('Installation', 'التركيب', '4130', 'SUB-GEN', 'by % erected')]},
}


def jt(code, name, billing, layout, ret=0):
    return {'code': code, 'name': name, 'billing': billing, 'layout': f'@layout:{layout}', 'retention_pct': ret}


def pack(label, desc, cats, jobtypes, layouts, highlights):
    return {'label': label, 'description': desc, 'highlights': highlights,
            'rows': {'costtype': TYPES, 'category': COMMON + cats, 'contracttype': CONTRACTS, 'layout': [LAYOUTS[x] for x in layouts], 'jobtype': jobtypes}}


PACKS = {
    'general': pack('General Contracting', 'Civil and building works: progress % billing with 10 % retention.',
                    [cat('MAT-CIV', 'MAT', 'Civil materials', 'مواد مدنية'), cat('MAT-FIN', 'MAT', 'Finishing materials', 'مواد التشطيب'),
                     cat('SUB-CIV', 'SUB', 'Civil subcontract', 'مقاولة باطن مدنية'), cat('SUB-MEP', 'SUB', 'MEP subcontract', 'مقاولة باطن كهروميكانيكية')],
                    [jt('BLD', 'Building works', 'progress', 'ONE', 10), jt('CIV', 'Civil works', 'progress', 'ONE', 10)], ['ONE'],
                    ['Progress billing', '10 % retention', 'Civil and MEP categories']),
    'fitout': pack('Fit-out & Interiors', 'Lump-sum milestones, joinery packages, material and installation priced apart.',
                   [cat('MAT-JNR', 'MAT', 'Joinery', 'النجارة'), cat('SUB-FIT', 'SUB', 'Fit-out subcontract', 'مقاولة باطن التشطيبات الداخلية')],
                   [jt('FIT', 'Fit-out', 'milestone', 'MI', 5)], ['ONE', 'MI'], ['Milestone billing', 'Material · Installation']),
    'mep': pack('MEP & Specialist Trades', 'Re-measured BOQ, unit-price billing; supply, installation and testing on each line (fire and safety, HVAC, electrical).',
                [cat('MAT-MEP', 'MAT', 'MEP materials', 'مواد كهروميكانيكية'), cat('MAT-FLS', 'MAT', 'Fire and life safety equipment', 'معدات السلامة من الحريق'),
                 cat('SUB-TC', 'SUB', 'Testing and commissioning', 'الاختبار والتشغيل')],
                [jt('MEP', 'MEP package', 'unit_price', 'SIT', 10), jt('FLS', 'Fire and life safety', 'unit_price', 'SIT', 10)], ['ONE', 'SIT'],
                ['Unit-price billing', 'Supply · Installation · Testing', 'Line columns']),
    'epc': pack('Infrastructure & EPC', 'Roads, utilities, oil and gas: re-measured or cost-plus, measurement on the lines, foreign currency.',
                [cat('MAT-AGG', 'MAT', 'Aggregates and asphalt', 'الركام والأسفلت'), cat('EQP-OWN', 'EQP', 'Own plant', 'المعدات المملوكة'),
                 cat('SUB-ENG', 'SUB', 'Engineering', 'الهندسة')],
                [jt('INF', 'Infrastructure', 'unit_price', 'ONE', 10), jt('EPC', 'EPC contract', 'progress', 'ONE', 5)], ['ONE'],
                ['Payment certificates', 'Earned value', 'Bank guarantees']),
    'mto': pack('Manufacturing-to-Order', 'Joinery, kitchens, steel: production orders for the job, material, fabrication and installation priced apart.',
                [cat('MAT-STR', 'MAT', 'Structural steel', 'الحديد الإنشائي'), cat('LAB-FAB', 'LAB', 'Fabrication', 'التصنيع'),
                 cat('SUB-PNT', 'SUB', 'Painting and galvanising', 'الدهان والجلفنة'), cat('SUB-ERC', 'SUB', 'Erection', 'التركيب')],
                [jt('STL', 'Steel – supply, fabricate, paint, erect', 'milestone', 'MFI', 5)], ['ONE', 'MFI'],
                ['Make lines to production', 'Material · Fabrication · Installation', 'Measurement']),
    'developer': pack('Developer', 'Cost-plus contractors, budgets by plot, job cost to units.',
                      [cat('OH-LAND', 'OH', 'Land and authority fees', 'الأرض ورسوم الجهات'), cat('OH-DSN', 'OH', 'Design and consultants', 'التصميم والاستشاريون')],
                      [jt('DEV', 'Development', 'cost_plus', 'ONE', 0)], ['ONE'], ['Budget control: Block', 'Contracts above jobs', 'Cost to units']),
    'smallworks': pack('Small Works & Maintenance', 'Renovation and small jobs: time and materials.',
                       [cat('MAT-SPR', 'MAT', 'Spare parts', 'قطع الغيار')], [jt('SW', 'Small works', 'tm', 'ONE', 0)], ['ONE'],
                       ['Time and materials', 'Quick jobs']),
}

PRESETS = {
    'general': ('General Contracting', ('budget_control', 'budget_transfers', 'contracts', 'retention', 'billing_methods', 'poc_revenue', 'variations', 'certificates',
                                        'subcontracts', 'guarantees', 'task_progress', 'hse_links')),
    'fitout': ('Fit-out & Interiors', ('budget_control', 'line_columns', 'retention', 'billing_methods', 'variations')),
    'mep': ('MEP & Specialist Trades', ('budget_control', 'line_columns', 'retention', 'billing_methods', 'variations', 'certificates', 'subcontracts', 'site_tickets')),
    'epc': ('Infrastructure & EPC', ('budget_control', 'budget_transfers', 'measurement', 'contracts', 'billing_methods', 'poc_revenue', 'certificates', 'subcontracts',
                                     'forecast', 'earned_value', 'guarantees', 'price_adjustment', 'foreign_currency', 'hse_links')),
    'mto': ('Manufacturing-to-Order', ('budget_control', 'line_columns', 'measurement', 'billing_methods', 'made_to_order')),
    'developer': ('Developer', ('budget_control', 'contracts', 'forecast', 'unit_costing', 'property_links')),
    'smallworks': ('Small Works & Maintenance', ('billing_methods', 'retainers')),
}
