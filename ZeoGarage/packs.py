"""Garage packs: makes and models sold in the UAE, skills, flat-rate labour operations with their concern words, service packages, bays,
check-in / inspection / quality checklists, common OBD fault codes and the WhatsApp texts (English; Arabic in the text_ar column)."""

MAKES = {
    'Toyota': ('Japan', [('Land Cruiser', 'suv'), ('Prado', 'suv'), ('Camry', 'sedan'), ('Corolla', 'sedan'), ('Hilux', 'pickup'), ('Fortuner', 'suv'),
                         ('RAV4', 'suv'), ('Yaris', 'sedan'), ('Hiace', 'van'), ('Coaster', 'bus')]),
    'Nissan': ('Japan', [('Patrol', 'suv'), ('Sunny', 'sedan'), ('Altima', 'sedan'), ('X-Trail', 'suv'), ('Navara', 'pickup'), ('Urvan', 'van')]),
    'Lexus': ('Japan', [('LX', 'suv'), ('GX', 'suv'), ('ES', 'sedan'), ('RX', 'suv')]),
    'Mitsubishi': ('Japan', [('Pajero', 'suv'), ('L200', 'pickup'), ('ASX', 'suv'), ('Attrage', 'sedan')]),
    'Honda': ('Japan', [('Accord', 'sedan'), ('Civic', 'sedan'), ('CR-V', 'suv'), ('Pilot', 'suv')]),
    'Hyundai': ('Korea', [('Elantra', 'sedan'), ('Tucson', 'suv'), ('Santa Fe', 'suv'), ('Accent', 'sedan'), ('H-1', 'van')]),
    'Kia': ('Korea', [('Sportage', 'suv'), ('Sorento', 'suv'), ('Pegas', 'sedan'), ('K5', 'sedan')]),
    'Ford': ('USA', [('Explorer', 'suv'), ('Expedition', 'suv'), ('F-150', 'pickup'), ('Ranger', 'pickup'), ('Mustang', 'coupe')]),
    'Chevrolet': ('USA', [('Tahoe', 'suv'), ('Silverado', 'pickup'), ('Captiva', 'suv'), ('Malibu', 'sedan')]),
    'GMC': ('USA', [('Yukon', 'suv'), ('Sierra', 'pickup')]),
    'Mercedes-Benz': ('Germany', [('C-Class', 'sedan'), ('E-Class', 'sedan'), ('S-Class', 'sedan'), ('G-Class', 'suv'), ('GLE', 'suv'), ('Sprinter', 'van'), ('Actros', 'truck')]),
    'BMW': ('Germany', [('3 Series', 'sedan'), ('5 Series', 'sedan'), ('X5', 'suv'), ('X7', 'suv')]),
    'Audi': ('Germany', [('A6', 'sedan'), ('Q7', 'suv'), ('Q5', 'suv')]),
    'Volkswagen': ('Germany', [('Teramont', 'suv'), ('Tiguan', 'suv'), ('Passat', 'sedan')]),
    'Porsche': ('Germany', [('Cayenne', 'suv'), ('911', 'coupe'), ('Macan', 'suv')]),
    'Land Rover': ('UK', [('Range Rover', 'suv'), ('Defender', 'suv'), ('Discovery', 'suv')]),
    'Tesla': ('USA', [('Model 3', 'sedan'), ('Model Y', 'suv')]),
    'MG': ('China', [('MG ZS', 'suv'), ('MG5', 'sedan'), ('MG RX5', 'suv')]),
    'Geely': ('China', [('Coolray', 'suv'), ('Emgrand', 'sedan')]),
    'Changan': ('China', [('CS75', 'suv'), ('Alsvin', 'sedan')]),
    'Isuzu': ('Japan', [('D-Max', 'pickup'), ('NPR', 'truck')]),
}

SKILLS = ['Mechanical', 'Electrical and electronics', 'A/C', 'Body and paint', 'Tyres and alignment', 'Transmission', 'Diagnostics', 'EV / high voltage', 'Detailing']

# code, name, Arabic, category, hours, fixed price, skill, concern words
SERVICES = [
    ('SRV-MIN', 'Minor service (oil and filter)', 'صيانة صغرى (زيت وفلتر)', 'Service', 0.8, 0, 'Mechanical', 'oil change, service due, minor service'),
    ('SRV-MAJ', 'Major service', 'صيانة كبرى', 'Service', 2.5, 0, 'Mechanical', 'major service, 40000, 60000, 80000'),
    ('BRK-PAD', 'Front brake pads – replace', 'تبديل فحمات الفرامل الأمامية', 'Brakes', 1.0, 0, 'Mechanical', 'brake noise, squeal, grinding, brakes weak, brake pads'),
    ('BRK-DSC', 'Brake discs – skim or replace', 'خرط أو تبديل أقراص الفرامل', 'Brakes', 1.5, 0, 'Mechanical', 'vibration when braking, steering shakes when braking'),
    ('AC-GAS', 'A/C gas recharge and leak test', 'تعبئة غاز المكيف وفحص التسريب', 'A/C', 1.0, 0, 'A/C', 'ac not cold, a/c not cooling, ac warm, no cooling'),
    ('AC-CMP', 'A/C compressor – replace', 'تبديل كمبروسر المكيف', 'A/C', 3.0, 0, 'A/C', 'ac noise, compressor'),
    ('BAT-RPL', 'Battery test and replace', 'فحص وتبديل البطارية', 'Electrical', 0.4, 0, 'Electrical and electronics', 'not starting, battery, won\'t start, slow crank'),
    ('DIAG', 'Computer diagnosis (OBD scan)', 'فحص كمبيوتر', 'Diagnostics', 1.0, 0, 'Diagnostics', 'check engine, engine light, warning light'),
    ('ENG-MNT', 'Engine mounts – replace', 'تبديل كراسي المكينة', 'Engine', 2.0, 0, 'Mechanical', 'engine vibration, knocking at idle'),
    ('IGN-PLG', 'Spark plugs and ignition coils', 'تبديل البواجي والكويلات', 'Engine', 1.2, 0, 'Mechanical', 'misfire, rough idle, jerking, shaking'),
    ('COOL-FL', 'Cooling system flush and thermostat', 'غسيل نظام التبريد والثرموستات', 'Engine', 1.5, 0, 'Mechanical', 'overheating, temperature high, coolant leak'),
    ('SUS-SHK', 'Shock absorbers – replace (pair)', 'تبديل المساعدات (زوج)', 'Suspension', 2.0, 0, 'Mechanical', 'bumpy, suspension noise, knocking over bumps'),
    ('ALIGN', 'Wheel alignment', 'ترصيص الأذرعة', 'Tyres', 0.8, 150, 'Tyres and alignment', 'pulling, pulls to one side, steering not straight'),
    ('BAL', 'Wheel balancing (4)', 'ترصيص الإطارات (4)', 'Tyres', 0.6, 100, 'Tyres and alignment', 'steering vibration, vibration at speed'),
    ('TYR-RPL', 'Tyre replace and fit', 'تبديل وتركيب الإطارات', 'Tyres', 0.4, 0, 'Tyres and alignment', 'tyre, puncture, flat tyre'),
    ('GBX-SRV', 'Gearbox oil service', 'تبديل زيت القير', 'Transmission', 1.5, 0, 'Transmission', 'gear slipping, jerk when shifting, gearbox'),
    ('BDY-PNT', 'Panel repair and paint (per panel)', 'إصلاح وصبغ (لكل قطعة)', 'Body', 4.0, 0, 'Body and paint', 'dent, scratch, accident, paint'),
    ('BDY-PDR', 'Paintless dent removal', 'إزالة الطعجات بدون صبغ', 'Body', 1.0, 250, 'Body and paint', 'small dent, hail'),
    ('DET-FUL', 'Full detailing and polish', 'تلميع وتنظيف كامل', 'Detailing', 3.0, 450, 'Detailing', 'polish, detailing, interior cleaning'),
    ('EV-CHK', 'EV high-voltage battery health check', 'فحص بطارية السيارة الكهربائية', 'EV', 1.0, 0, 'EV / high voltage', 'range low, charging, ev battery'),
    ('PPI', 'Pre-purchase inspection (150 points)', 'فحص ما قبل الشراء', 'Inspection', 1.5, 350, 'Diagnostics', 'buying, pre purchase, used car check'),
    ('RTA-PRE', 'RTA / Tasjeel pre-test check', 'فحص قبل التسجيل', 'Inspection', 0.5, 120, 'Mechanical', 'passing, registration test, tasjeel, shamil'),
]

CHECKIN = [('Exterior', x) for x in ('Front bumper', 'Rear bumper', 'Bonnet', 'Roof', 'Left side doors', 'Right side doors', 'Windscreen', 'Mirrors', 'Lights',
                                       'Wheels and caps')] + \
          [('Interior', x) for x in ('Seats', 'Dashboard warning lights', 'Radio / screen', 'Floor mats', 'Spare tyre and jack', 'First-aid kit and triangle')]
INSPECTION = [('Under the bonnet', x) for x in ('Engine oil level and condition', 'Coolant level', 'Brake fluid', 'Power steering fluid', 'Battery and terminals',
                                                'Drive belts', 'Air filter', 'Cabin filter', 'Leaks (oil / coolant)')] + \
             [('Under the vehicle', x) for x in ('Front brake pads', 'Rear brake pads', 'Brake discs', 'Shock absorbers', 'Suspension bushes', 'Steering joints',
                                                 'Exhaust', 'CV boots', 'Gearbox leaks')] + \
             [('Electrical and A/C', x) for x in ('Headlights', 'Indicators and brake lights', 'Wipers', 'Horn', 'A/C vent temperature', 'Warning lights / OBD')] + \
             [('Road test', x) for x in ('Engine noise', 'Gear shifting', 'Braking', 'Steering pull', 'Vibration')]
QC = [('Quality check', x) for x in ('All approved work done', 'No warning lights', 'Road tested', 'Fluids topped up', 'Wheel nuts torqued', 'Old parts in the boot (if asked)',
                                      'Vehicle cleaned', 'Seat and mirror covers removed')]

FAULTS = [('P0300', 'Random / multiple cylinder misfire', 'Engine', ['IGN-PLG', 'DIAG']), ('P0171', 'System too lean (bank 1)', 'Fuel', ['DIAG']),
          ('P0420', 'Catalyst efficiency below threshold', 'Exhaust', ['DIAG']), ('P0128', 'Coolant thermostat below regulating temperature', 'Cooling', ['COOL-FL']),
          ('P0500', 'Vehicle speed sensor', 'Transmission', ['DIAG']), ('P0700', 'Transmission control system malfunction', 'Transmission', ['GBX-SRV', 'DIAG']),
          ('C0035', 'Left front wheel speed sensor', 'ABS', ['DIAG']), ('P0562', 'System voltage low', 'Electrical', ['BAT-RPL']),
          ('B1000', 'ECU internal fault', 'Body', ['DIAG']), ('P0A80', 'Replace hybrid battery pack', 'Hybrid / EV', ['EV-CHK'])]

TEXTS = [
    ('checkin', 'Dear {customer}, your {vehicle} ({plate}) is checked in – job card {job}. We will send you the estimate shortly.',
     'عزيزي {customer}، تم استلام سيارتك {vehicle} ({plate}) – بطاقة العمل {job}. سنرسل لك التقدير قريبًا.'),
    ('estimate', 'Dear {customer}, the estimate for {plate} is {total}. Reply YES to approve, or call us to discuss.',
     'عزيزي {customer}، تقدير التكلفة للسيارة {plate} هو {total}. أرسل "نعم" للموافقة أو اتصل بنا.'),
    ('approved', 'Thank you {customer} – work on {plate} has started (job {job}).', 'شكرًا {customer} – بدأ العمل على {plate} (بطاقة {job}).'),
    ('parts', 'Dear {customer}, we are waiting for parts for {plate}. We will update you on the delivery time.',
     'عزيزي {customer}، ننتظر وصول قطع الغيار للسيارة {plate} وسنبلغك بموعد التسليم.'),
    ('ready', 'Good news {customer}: your {vehicle} ({plate}) is ready for pickup. Amount due {total}.',
     'خبر سار {customer}: سيارتك {vehicle} ({plate}) جاهزة للاستلام. المبلغ المستحق {total}.'),
    ('delivered', 'Thank you for choosing us, {customer}. The next service of {plate} is due on {date}.',
     'شكرًا لاختيارك لنا {customer}. موعد الصيانة القادمة للسيارة {plate} هو {date}.'),
    ('feedback', 'How did we do with {plate}? Rate us 1 to 5 – {link}', 'كيف كانت خدمتنا لسيارتك {plate}؟ قيّمنا من 1 إلى 5 – {link}'),
    ('reminder', 'Dear {customer}, the service of {plate} is due on {date}. Reply to book your slot.',
     'عزيزي {customer}، موعد صيانة {plate} في {date}. أرسل لنا لحجز موعدك.'),
    ('appointment', 'Dear {customer}, your appointment for {plate} is confirmed. See you soon.', 'عزيزي {customer}، تم تأكيد موعدك للسيارة {plate}.'),
]


def _common(bays):
    return {
        'brand': [{'name': k, 'country': v[0]} for k, v in MAKES.items()],
        'carmodel': [{'brand': f'@brand:{k}', 'name': m, 'body': b} for k, v in MAKES.items() for m, b in v[1]],
        'skill': [{'name': s} for s in SKILLS],
        'service': [{'code': c, 'name': n, 'name_ar': ar, 'category': cat, 'hours': h, 'price': p, 'skill': f'@skill:{sk}', 'keywords': kw}
                    for c, n, ar, cat, h, p, sk, kw in SERVICES],
        'package': [{'name': 'Minor service package', 'interval_km': 10000, 'interval_months': 6, 'price': 349,
                     'lines': [{'kind': 'labour', 'service': 'Minor service (oil and filter)', 'description': 'Minor service labour', 'qty': 0.8},
                               {'kind': 'other', 'description': 'Engine oil 5W-30 (5 L) and oil filter', 'qty': 1, 'price': 180},
                               {'kind': 'labour', 'description': '40-point inspection', 'qty': 0.3}]},
                    {'name': 'Major service package', 'interval_km': 40000, 'interval_months': 24, 'price': 1199,
                     'lines': [{'kind': 'labour', 'service': 'Major service', 'description': 'Major service labour', 'qty': 2.5},
                               {'kind': 'other', 'description': 'Oil, oil / air / cabin / fuel filters, spark plugs, brake fluid', 'qty': 1, 'price': 650}]},
                    {'name': 'A/C service package', 'interval_months': 12, 'price': 299,
                     'lines': [{'kind': 'labour', 'service': 'A/C gas recharge and leak test', 'description': 'A/C gas recharge and leak test', 'qty': 1},
                               {'kind': 'other', 'description': 'A/C gas R134a and dye', 'qty': 1, 'price': 90}]}],
        'bay': bays,
        'checklist': [{'name': 'Check-in walk-around', 'kind': 'checkin', 'items': [{'group': g, 'item': i} for g, i in CHECKIN]},
                      {'name': '40-point inspection', 'kind': 'inspection', 'items': [{'group': g, 'item': i} for g, i in INSPECTION]},
                      {'name': 'Quality check before delivery', 'kind': 'qc', 'items': [{'group': g, 'item': i} for g, i in QC]}],
        'fault': [{'code': c, 'name': n, 'system': s_, 'services': [f'@service:{x}' for x in sv]} for c, n, s_, sv in FAULTS],
        'template': [{'event': e, 'channel': 'whatsapp', 'text': t, 'text_ar': ar} for e, t, ar in TEXTS],
    }


GENERAL_BAYS = [{'code': 'B1', 'name': 'Express service 1', 'kind': 'service'}, {'code': 'B2', 'name': 'Express service 2', 'kind': 'service'},
                {'code': 'B3', 'name': 'Lift 1 – mechanical', 'kind': 'lift'}, {'code': 'B4', 'name': 'Lift 2 – mechanical', 'kind': 'lift'},
                {'code': 'B5', 'name': 'Diagnosis and electrical', 'kind': 'diag'}, {'code': 'B6', 'name': 'Alignment', 'kind': 'alignment'},
                {'code': 'B7', 'name': 'Wash and detailing', 'kind': 'wash'}]
BODY_BAYS = [{'code': 'P1', 'name': 'Body repair 1', 'kind': 'body'}, {'code': 'P2', 'name': 'Body repair 2', 'kind': 'body'}, {'code': 'PB', 'name': 'Paint booth', 'kind': 'paint'},
             {'code': 'B7', 'name': 'Wash and detailing', 'kind': 'wash'}]


PACKS = {
    'general': {'label': 'Car service and repair', 'description': 'Makes and models of the UAE market, 22 flat-rate operations with their concern words, minor / major / A/C '
                'packages, 7 bays, check-in, 40-point inspection and quality checklists, fault codes and WhatsApp texts in English and Arabic.',
                'highlights': ['21 makes, 90+ models', '22 labour operations', '3 packages', '7 bays', '3 checklists', '10 fault codes', '9 message texts'],
                'rows': _common(GENERAL_BAYS)},
    'body': {'label': 'Body and paint (accident repair)', 'description': 'Everything of the car service pack with body repair bays and a paint booth – for insurance work.',
             'highlights': ['Body bays and paint booth', 'Insurance jobs'], 'rows': _common(BODY_BAYS)},
}
