"""Manufacturing packs: work centres to start from (rates are set by the company)."""
PACKS = {
    'general': {'label': 'General', 'description': 'One work centre – add the operations when you need them.', 'highlights': ['1 work centre'],
                'rows': {'workcentre': [{'code': 'WC-MAIN', 'name': 'Main workshop', 'hours_per_day': 8}]}},
    'assembly': {'label': 'Assembly and fabrication', 'description': 'Cutting, assembly, and quality check work centres.', 'highlights': ['3 work centres'],
                 'rows': {'workcentre': [{'code': 'WC-CUT', 'name': 'Cutting', 'hours_per_day': 8}, {'code': 'WC-ASM', 'name': 'Assembly', 'hours_per_day': 8},
                                         {'code': 'WC-QC', 'name': 'Quality check', 'hours_per_day': 8}]}},
    'process': {'label': 'Process (food, chemicals, cosmetics)', 'description': 'Mixing, filling and packing work centres.', 'highlights': ['3 work centres'],
                'rows': {'workcentre': [{'code': 'WC-MIX', 'name': 'Mixing', 'hours_per_day': 16}, {'code': 'WC-FILL', 'name': 'Filling', 'hours_per_day': 16},
                                        {'code': 'WC-PACK', 'name': 'Packing', 'hours_per_day': 8}]}},
}


# v1.96.0 (#257) industry packs: work centres, scrap reasons, process losses and inspection plans of each industry
INDUSTRY = {
    'food': {'label': 'Food and beverage (halal, batches, expiry, allergens, HACCP)', 'reasons': [('CONTAM', 'Contamination', 'material'), ('TEMP', 'Temperature out of range', 'method')],
             'losses': [('EVAP', 'Evaporation', 2), ('SPILL', 'Spillage', 0.5)],
             'plans': [('HACCP-CCP', 'HACCP critical control points', 'process', [{'name': 'Core temperature', 'kind': 'number', 'min': 72, 'unit': '°C'},
                                                                                   {'name': 'Metal detector', 'kind': 'check'}, {'name': 'Allergen label', 'kind': 'check'},
                                                                                   {'name': 'Halal sign-off', 'kind': 'check'}])]},
    'cosmetics': {'label': 'Perfume and cosmetics (formula by %, alcohol content, filling)', 'reasons': [('LEAK', 'Leaking bottle', 'material'), ('FILL', 'Under / over fill', 'machine')],
                  'losses': [('MACER', 'Maceration loss', 1), ('FILLLOSS', 'Filling loss', 0.5)],
                  'plans': [('FILL-CHK', 'Filling check', 'final', [{'name': 'Fill volume', 'kind': 'number', 'min': 99, 'max': 102, 'unit': 'ml'},
                                                                   {'name': 'Alcohol content', 'kind': 'number', 'min': 70, 'max': 90, 'unit': '%'}, {'name': 'Cap and label', 'kind': 'check'}])]},
    'feed': {'label': 'Feed and flour mills (silos as bins, moisture)', 'reasons': [('MOIST', 'Moisture out of range', 'material'), ('DUST', 'Dust / fines', 'machine')],
             'losses': [('MILL', 'Milling loss', 1.5), ('MOIST', 'Moisture loss', 2)],
             'plans': [('MILL-QC', 'Mill output', 'final', [{'name': 'Moisture', 'kind': 'number', 'max': 14, 'unit': '%'}, {'name': 'Protein', 'kind': 'number', 'min': 11, 'unit': '%'}])]},
    'chocolate': {'label': 'Chocolate and confectionery (tempering, moulding)', 'reasons': [('BLOOM', 'Fat bloom', 'method'), ('BROKEN', 'Broken pieces', 'machine')],
                  'losses': [('TEMPER', 'Tempering loss', 1)],
                  'plans': [('TEMPER', 'Tempering', 'process', [{'name': 'Temper temperature', 'kind': 'number', 'min': 30, 'max': 32, 'unit': '°C'}, {'name': 'Gloss', 'kind': 'check'}])]},
    'precast': {'label': 'Building materials and precast (cubes, curing)', 'reasons': [('CRACK', 'Cracks', 'method'), ('HONEY', 'Honeycombing', 'method')],
                'losses': [('WASTE', 'Concrete waste', 3)],
                'plans': [('CUBE', 'Cube test (28 days)', 'final', [{'name': 'Compressive strength', 'kind': 'number', 'min': 40, 'unit': 'MPa'}, {'name': 'Dimensions', 'kind': 'check'}])]},
    'steel': {'label': 'Steel fabrication (cut lists, welding)', 'reasons': [('WELD', 'Welding defect', 'man'), ('CUT', 'Wrong cut length', 'method')],
              'losses': [('OFFCUT', 'Off-cuts', 4)],
              'plans': [('WELD-QC', 'Weld inspection', 'final', [{'name': 'Visual weld', 'kind': 'check'}, {'name': 'Dimension tolerance', 'kind': 'number', 'min': -2, 'max': 2, 'unit': 'mm'}])]},
    'furniture': {'label': 'Furniture and joinery', 'reasons': [('FINISH', 'Finish defect', 'method'), ('WOOD', 'Wood defect', 'material')],
                  'losses': [('SAW', 'Saw dust and off-cuts', 8)],
                  'plans': [('FURN-QC', 'Final inspection', 'final', [{'name': 'Finish', 'kind': 'check'}, {'name': 'Moisture of the wood', 'kind': 'number', 'max': 12, 'unit': '%'}])]},
    'printing': {'label': 'Printing and packaging', 'reasons': [('REG', 'Registration out', 'machine'), ('COLOUR', 'Colour off', 'method')],
                 'losses': [('MAKEREADY', 'Make-ready sheets', 3)],
                 'plans': [('PRINT-QC', 'Print check', 'process', [{'name': 'Colour (Delta E)', 'kind': 'number', 'max': 3}, {'name': 'Registration', 'kind': 'check'}])]},
    'plastics': {'label': 'Plastics (moulds, regrind)', 'reasons': [('SHORT', 'Short shot', 'machine'), ('FLASH', 'Flash', 'machine')],
                 'losses': [('RUNNER', 'Runners and sprues (regrind)', 5)],
                 'plans': [('MOULD-QC', 'Moulding check', 'process', [{'name': 'Part weight', 'kind': 'number', 'unit': 'g'}, {'name': 'Visual', 'kind': 'check'}])]},
}

WCS = {'food': [('WC-PREP', 'Preparation', 16), ('WC-COOK', 'Cooking', 16), ('WC-PACK', 'Packing', 16)],
       'cosmetics': [('WC-MIX', 'Compounding', 8), ('WC-MAC', 'Maceration', 24), ('WC-FILL', 'Filling', 8)],
       'feed': [('WC-MILL', 'Milling', 24), ('WC-PELL', 'Pelleting', 24), ('WC-BAG', 'Bagging', 16)],
       'chocolate': [('WC-TEMP', 'Tempering', 16), ('WC-MOULD', 'Moulding', 16), ('WC-WRAP', 'Wrapping', 16)],
       'precast': [('WC-BATCH', 'Batching plant', 10), ('WC-CAST', 'Casting', 10), ('WC-CURE', 'Curing yard', 24)],
       'steel': [('WC-CUT', 'Cutting', 10), ('WC-WELD', 'Welding', 10), ('WC-PAINT', 'Painting', 10)],
       'furniture': [('WC-SAW', 'Sawing', 8), ('WC-JOIN', 'Joinery', 8), ('WC-FIN', 'Finishing', 8)],
       'printing': [('WC-PREPRESS', 'Pre-press', 8), ('WC-PRESS', 'Printing press', 16), ('WC-FINISH', 'Cutting and folding', 16)],
       'plastics': [('WC-MOULD', 'Injection moulding', 24), ('WC-REGRIND', 'Regrind', 8), ('WC-PACK', 'Packing', 16)]}

for _k, _p in INDUSTRY.items():
    PACKS[_k] = {'label': _p['label'], 'description': 'Work centres, scrap reasons, process losses and inspection plans of the industry.',
                 'highlights': [f'{len(WCS[_k])} work centres', f'{len(_p["reasons"])} scrap reasons', f'{len(_p["plans"])} inspection plan(s)'],
                 'rows': {'workcentre': [{'code': c, 'name': n, 'hours_per_day': h} for c, n, h in WCS[_k]],
                          'scrapreason': [{'code': c, 'name': n, 'category': g} for c, n, g in _p['reasons']],
                          'losscat': [{'code': c, 'name': n, 'expected_pct': x} for c, n, x in _p['losses']],
                          'qplan': [{'code': c, 'name': n, 'stage': st, 'characteristics': ch, 'sampling': 'fixed', 'sample': 3} for c, n, st, ch in _p['plans']]}}
