"""v1.105.4 – the demo data of each type of business (the second choice of the new-company form, ZeoApps.starter.SUBS).

A demo company of a type of business is the demo company of its industry with the goods, suppliers, customers, projects,
equipment and deals of that business, and the starting packs of its apps (ZeoApps.starter.sub_plan): a pharmacy sells
medicines at a pharmacy POS, a food trader buys and sells rice and oil with the food pack of Inventory, an MEP contractor's
job is an MEP package with the MEP packs of Job Costing and Projects, a chocolate factory makes chocolate bars …

Every name, number and address is invented.

SUB[(industry, type)] = {name, code, goods, suppliers, service, customers, projects, equipment, deals, sites, wc, trades,
                         contract, concerns}   (only what differs from the industry)
ALIAS: a type of business that is a demo industry of its own (Services › IT, Services › facility management).
"""

# goods: (code suffix, name, unit cost, sale price) in AED – 0 cost = not bought (made), 0 price = not sold (a material)
SUB = {
    # ------------------------------------------------------------------ trading
    ('TRD', 'food'): dict(
        name='Golden Grain Foodstuff Trading', code='GG',
        goods=[('RIC', 'Basmati rice 5 kg (bag)', 28, 36), ('OIL', 'Sunflower oil 1.8 l (carton of 6)', 52, 68),
               ('MLK', 'Long-life milk 1 l (carton of 12)', 38, 49), ('SUG', 'Sugar 2 kg (bag)', 7, 9.5)],
        suppliers=['Al Ain Food Importers', 'Emirates Rice Mills Trading', 'Green Valley Dairy Supplies'],
        service=('Delivery to the store', 120),
        customers=['Sunrise Hypermarket', 'Green Basket Groceries', 'Family Fresh Supermarket', 'Corner Mart Groceries'],
        deals=['Monthly supply – Sunrise Hypermarket', 'Ramadan promotion stock', 'New store opening – Family Fresh']),
    ('TRD', 'medical'): dict(
        name='Care Line Medical Supplies', code='CM',
        goods=[('GLV', 'Nitrile gloves (carton)', 160, 210), ('SYR', 'Disposable syringe 5 ml (box of 100)', 22, 32),
               ('BND', 'Elastic bandage 10 cm (box)', 35, 52), ('PCM', 'Paracetamol 500 mg (carton)', 95, 128)],
        suppliers=['MedLine Pharma Importers', 'Gulf Surgical Supplies', 'Cure Well Distributors'],
        service=('Cold-chain delivery', 180),
        customers=['Al Shifa Pharmacy Group', 'Care Plus Clinics', 'Healthway Medical Centre', 'City Polyclinic'],
        deals=['Annual consumables tender – Care Plus', 'Pharmacy chain listing', 'Clinic opening order']),
    ('TRD', 'building'): dict(
        name='Stonebridge Building Materials Trading', code='SM',
        goods=[('CEM', 'Cement OPC 50 kg', 14, 19), ('STL', 'Rebar 16 mm (tonne)', 2300, 2750),
               ('TIL', 'Floor tile 60x60 (m²)', 32, 45), ('GYP', 'Gypsum board 12.5 mm', 18, 26)],
        suppliers=['Gulf Cement Trading', 'Emirates Steel Supply', 'Ceramic World Imports'],
        service=('Site delivery (truck)', 450),
        customers=['Blue Line Contracting', 'Desert Peak Builders', 'Al Wafa Building Contracting', 'Royal Crest Interiors'],
        deals=['Villa project – full supply', 'Tower B – rebar package', 'Showroom tiles order']),
    # ------------------------------------------------------------------ retail
    ('RET', 'supermarket'): dict(
        name='Fresh Basket Supermarket', code='FB',
        goods=[('RIC', 'Basmati rice 5 kg', 26, 34.5), ('MLK', 'Fresh milk 1 l', 3.2, 4.75),
               ('EGG', 'Eggs (tray of 30)', 11, 16.5), ('BRD', 'Arabic bread (pack)', 2.5, 4)],
        suppliers=['Green Valley Dairy Supplies', 'Al Ain Food Importers', 'Daily Bake Bakery'],
        service=('Home delivery', 10),
        customers=['Corporate pantry – Skyline Tower', 'Staff canteen – Desert Hotels', 'Bulk order – City Schools', 'Loyalty partner – Family Club'],
        deals=['Monthly pantry supply', 'Iftar boxes – 500 pieces', 'School canteen order']),
    ('RET', 'fashion'): dict(
        name='Urban Thread Fashion', code='UT',
        goods=[('TSH', 'Cotton T-shirt', 18, 39), ('JNS', 'Denim jeans', 55, 119), ('SNK', 'Sneakers', 95, 199), ('CAP', 'Baseball cap', 12, 29)],
        suppliers=['Textile House Trading', 'Footwear Wholesale Co.', 'Fashion Imports'],
        service=('Alteration', 25)),
    ('RET', 'pharmacy'): dict(
        name='Wellness Corner Pharmacy', code='WR',
        goods=[('PCM', 'Paracetamol 500 mg (pack of 24)', 4, 9), ('VTC', 'Vitamin C 1000 mg (30 tablets)', 18, 35),
               ('SNS', 'Sunscreen SPF 50', 28, 59), ('THR', 'Digital thermometer', 22, 45)],
        suppliers=['MedLine Pharma Importers', 'Cure Well Distributors', 'Beauty Care Distributors'],
        service=('Blood pressure check', 15),
        customers=['Corporate first-aid kits – Skyline Tower', 'Care Plus Clinics', 'City Schools – clinic supplies', 'Gulf Health Insurance'],
        deals=['First-aid kits – 40 offices', 'Insurance network listing', 'School clinic supplies']),
    ('RET', 'electronics'): dict(
        name='Pixel Point Electronics', code='PP',
        goods=[('PHN', 'Smartphone 128 GB', 850, 1099), ('CHG', 'Fast charger 25 W', 22, 59),
               ('EBD', 'Wireless earbuds', 95, 199), ('PWB', 'Power bank 10000 mAh', 40, 89)],
        suppliers=['Digital Hub Distributors', 'Gadget World Trading', 'Mobile Accessories Wholesale'],
        service=('Screen protector fitting', 25),
        customers=['Corporate phones – Gulf Logistics', 'Staff gifts – Desert Hotels', 'Sales team phones – Bright Realty', 'Walk-in customers'],
        deals=['Corporate phones – 60 units', 'Earbuds – staff rewards', 'Annual accessories supply']),
    # ------------------------------------------------------------------ manufacturing: three materials (bought), the product (made and sold)
    ('MFG', 'assembly'): dict(
        bom=(18, 1),
        name='Alloy Craft Assembly', code='AC', wc='Assembly and welding line',
        goods=[('SHT', 'Steel sheet 1.5 mm (kg)', 4.2, 0), ('FST', 'Fastener kit', 1.5, 0), ('BOX', 'Packing carton', 3, 0), ('CAB', 'Electrical cabinet 600x800', 0, 850)],
        suppliers=['Gulf Steel Sheets', 'Fastener House', 'Carton Box Factory'], service=('Custom fabrication charge', 1500)),
    ('MFG', 'process'): dict(
        bom=(18, 0.6),
        name='Coastline Chemicals', code='CL', wc='Mixing and filling line',
        goods=[('SOL', 'Solvent base (l)', 3.8, 0), ('ADD', 'Additive (kg)', 35, 0), ('DRM', 'Steel drum 20 l', 12, 0), ('PNT', 'Industrial coating 20 l', 0, 240)],
        suppliers=['Petro Solvents Trading', 'Chem Additives Co.', 'Drum and Pail Industries'], service=('Colour matching', 300),
        customers=['Blue Line Contracting', 'Marine Coatings Services', 'Gulf Steel Structures', 'Desert Peak Builders']),
    ('MFG', 'food'): dict(
        bom=(0.35, 0.01),
        name='Daily Bake Food Industries', code='DB', wc='Baking line',
        goods=[('FLR', 'Wheat flour (kg)', 1.6, 0), ('YST', 'Yeast (kg)', 18, 0), ('BAG', 'Bread bag', 0.2, 0), ('BRD', 'Sliced bread 600 g', 0, 6.5)],
        suppliers=['Golden Grain Flour Mills', 'Bakers Ingredients Trading', 'Food Pack Industries'], service=('Private-label packing', 800),
        customers=['Sunrise Hypermarket', 'Green Basket Groceries', 'Family Fresh Supermarket', 'Desert Hotels catering']),
    ('MFG', 'cosmetics'): dict(
        bom=(0.08, 0.02),
        name='Amber Mist Perfumes Factory', code='AM', wc='Blending and filling line',
        goods=[('ALC', 'Perfumer alcohol (l)', 9, 0), ('FOL', 'Fragrance oil (kg)', 220, 0), ('BTL', 'Glass bottle 100 ml', 4.5, 0), ('PRF', 'Eau de parfum 100 ml', 0, 145)],
        suppliers=['Aroma Oils Trading', 'Pure Alcohol Supplies', 'Glass Bottle Industries'], service=('Gift box packing', 20),
        customers=['Oud Avenue Perfumes', 'Duty Free Retail Partners', 'Gift House Trading', 'Scent Gallery Stores']),
    ('MFG', 'feed'): dict(
        bom=(30, 15),
        name='Green Pasture Feed Mill', code='GP', wc='Grinding and pelleting line',
        goods=[('CRN', 'Yellow corn (kg)', 1.1, 0), ('SOY', 'Soybean meal (kg)', 2.2, 0), ('SCK', 'Woven sack 50 kg', 1.8, 0), ('FED', 'Poultry feed 50 kg (bag)', 0, 95)],
        suppliers=['Grain Importers Co.', 'Oilseed Trading', 'Sack Industries'], service=('Feed formulation', 1200),
        customers=['Al Wathba Poultry Farm', 'Desert Dairy Farms', 'Oasis Livestock Traders', 'Green Fields Farms']),
    ('MFG', 'chocolate'): dict(
        bom=(0.04, 0.045),
        name='Cocoa Crest Chocolate Factory', code='CK', wc='Conching and moulding line',
        goods=[('COC', 'Cocoa mass (kg)', 24, 0), ('SGR', 'Sugar (kg)', 2.4, 0), ('WRP', 'Foil wrapper', 0.15, 0), ('BAR', 'Milk chocolate bar 100 g', 0, 9.5)],
        suppliers=['Cocoa Trading House', 'Sugar Refinery Trading', 'Foil Pack Industries'], service=('Custom logo moulding', 600),
        customers=['Sunrise Hypermarket', 'Duty Free Retail Partners', 'Desert Hotels', 'Gift House Trading']),
    ('MFG', 'precast'): dict(
        bom=(60, 250),
        name='Solid Form Precast Industries', code='SF', wc='Casting bed',
        goods=[('CEM', 'Cement OPC (kg)', 0.3, 0), ('AGG', 'Aggregate 20 mm (kg)', 0.05, 0), ('RBR', 'Rebar (kg)', 2.6, 0), ('SLB', 'Hollow-core slab (m²)', 0, 165)],
        suppliers=['Gulf Cement Trading', 'Rock Quarry Supplies', 'Emirates Steel Supply'], service=('Crane offloading', 900),
        customers=['Blue Line Contracting', 'Desert Peak Builders', 'Al Wafa Building Contracting', 'Marina Heights Developments']),
    ('MFG', 'steel'): dict(
        bom=(800, 250), scale=0.1,
        name='Iron Bridge Steel Fabrication', code='IB', wc='Cutting and welding bay',
        goods=[('BEM', 'Steel beam (kg)', 3.1, 0), ('PLT', 'Steel plate (kg)', 3.4, 0), ('WLD', 'Welding rod (kg)', 14, 0), ('STR', 'Steel structure (tonne)', 0, 7800)],
        suppliers=['Emirates Steel Supply', 'Gulf Steel Sheets', 'Welding Supplies Co.'], service=('Galvanising charge (tonne)', 650),
        customers=['Blue Line Contracting', 'Gulf Logistics Park', 'Desert Peak Builders', 'Marina Heights Developments']),
    ('MFG', 'furniture'): dict(
        bom=(5, 4), scale=0.2,
        name='Oak Line Furniture and Joinery', code='OL', wc='Joinery workshop',
        goods=[('MDF', 'MDF board 18 mm (m²)', 28, 0), ('VEN', 'Oak veneer (m²)', 45, 0), ('HNG', 'Cabinet hinge', 4, 0), ('WRD', 'Wardrobe 2-door', 0, 1650)],
        suppliers=['Timber World Trading', 'Veneer House', 'Hardware Fittings Co.'], service=('Installation on site', 350),
        customers=['Royal Crest Interiors', 'Desert Hotels', 'Palm Vista Developments', 'Home Style Furniture Stores']),
    ('MFG', 'printing'): dict(
        bom=(0.3, 0.005),
        name='Print Pack Industries', code='PK', wc='Printing and die-cutting line',
        goods=[('KPR', 'Kraft paper (kg)', 3.5, 0), ('INK', 'Printing ink (kg)', 40, 0), ('GLU', 'Glue (kg)', 9, 0), ('CTN', 'Printed carton box', 0, 4.2)],
        suppliers=['Paper Mills Trading', 'Ink Masters', 'Adhesives Trading'], service=('Artwork and plate', 450),
        customers=['Golden Grain Foodstuff Trading', 'Daily Bake Food Industries', 'Cocoa Crest Chocolate', 'Fresh Farms Poultry']),
    ('MFG', 'plastics'): dict(
        bom=(28, 0.3), scale=0.25,
        name='Clear Form Plastics', code='CF', wc='Preform injection line',
        goods=[('PET', 'PET resin (kg)', 5.2, 0), ('MBT', 'Colour masterbatch (kg)', 30, 0), ('CAP', 'Bottle cap', 0.08, 0), ('PRE', 'PET preform 28 g (carton of 1000)', 0, 520)],
        suppliers=['Polymer Trading Co.', 'Masterbatch Industries', 'Closure Systems Trading'], service=('Mould change', 900),
        customers=['Pure Spring Water Co.', 'Desert Juice Factory', 'Gulf Packaging Co.', 'Oasis Beverages']),
    # ------------------------------------------------------------------ construction
    ('CON', 'fitout'): dict(
        name='Interior Edge Fit-out', code='IE', contract=1800000,
        goods=[('GYP', 'Gypsum board 12.5 mm', 18, 26), ('PNT', 'Emulsion paint 18 l', 160, 230), ('CLT', 'Ceiling tile 60x60', 9, 14), ('VNL', 'Vinyl flooring (m²)', 42, 65)],
        suppliers=['Gypsum Systems Trading', 'Colour World Paints', 'Floor Art Trading'],
        service=('Design and drawings (day)', 1800),
        customers=['Skyline Business Tower', 'Pearl Mall Management', 'Care Plus Clinics', 'Gulf Logistics Park'],
        projects=['Office fit-out – Skyline Tower 18th floor', 'Retail showroom fit-out – Pearl Mall', 'Clinic interiors – Care Plus'],
        trades=['partitions', 'ceilings', 'joinery', 'flooring', 'painting', 'MEP second fix'],
        deals=['Head office fit-out', 'Restaurant interiors', 'Showroom refurbishment']),
    ('CON', 'mep'): dict(
        name='Power Flow MEP Contracting', code='PF', contract=3200000,
        goods=[('DCT', 'GI duct (m²)', 38, 55), ('CBL', 'Cable 4 mm² (roll)', 120, 165), ('PPR', 'PPR pipe 25 mm (length)', 9, 14), ('VRF', 'VRF indoor unit', 2200, 2900)],
        suppliers=['Cool Air Spares', 'City Electricals', 'Pipe Line Trading'],
        service=('Testing and commissioning (day)', 2200),
        projects=['Hotel tower – MEP package', 'Hospital extension – HVAC works', 'Mall – fire fighting and plumbing'],
        equipment=['Pipe threading machine', 'Duct folding machine', 'Cable pulling winch', 'Scissor lift 10 m'],
        trades=['ductwork', 'cable pulling', 'pipework', 'fire fighting', 'testing and commissioning', 'BMS'],
        deals=['Villa compound – MEP works', 'Warehouse – HVAC and electrical', 'School – plumbing and drainage']),
    ('CON', 'epc'): dict(
        name='Grand Line Infrastructure', code='GL', contract=9500000,
        goods=[('PIP', 'Carbon steel pipe 12" (m)', 380, 520), ('VLV', 'Gate valve 12"', 4200, 5600), ('HVC', 'HV cable (m)', 95, 130), ('STS', 'Structural steel (tonne)', 3600, 4300)],
        suppliers=['Petro Valve Supply', 'Power Cables Trading', 'Emirates Steel Supply'],
        service=('Engineering services (day)', 4500),
        customers=['Water and Power Authority (demo)', 'Gulf Logistics Park', 'Roads Authority (demo)', 'Industrial City Developer'],
        projects=['Water transmission pipeline – package 2', 'Substation 132 kV', 'Road interchange – phase 1'],
        equipment=['Excavator 30 t', 'Pipe-laying crane', 'Diesel generator 500 kVA', 'Mobile crane 50 t'],
        trades=['earthworks', 'pipe laying', 'civil foundations', 'electrical works', 'structural steel', 'commissioning'],
        deals=['Pumping station EPC', 'Solar plant balance of plant', 'Utility corridor works']),
    ('CON', 'developer'): dict(
        name='Palm Vista Developments', code='PV', contract=12000000,
        service=('Project management fee', 25000),
        customers=['Hamdan Investments', 'Gulf Pearl Holdings', 'Vista Owners Association', 'Crescent Capital'],
        projects=['Palm Vista residences – tower A', 'Creek Gate townhouses – phase 1', 'Vista Mall – podium'],
        deals=['Bulk unit sale – Gulf Pearl Holdings', 'Retail podium lease-up', 'Phase 2 land purchase']),
    ('CON', 'smallworks'): dict(
        name='Quick Fix Technical Services', code='QF', contract=450000,
        goods=[('PNT', 'Emulsion paint 18 l', 160, 230), ('TIL', 'Wall tile (m²)', 28, 40), ('PVC', 'PVC pipe 2" (length)', 12, 18), ('SKT', 'Socket outlet 13 A', 9, 16)],
        suppliers=['Colour World Paints', 'Ceramic World Imports', 'City Electricals'],
        service=('Technician (hour)', 120),
        customers=['Corniche Residences', 'Al Waha Owners Association', 'Skyline Business Tower', 'Walk-in customers'],
        projects=['Villa renovation – Jumeirah', 'Office repainting – Skyline Tower', 'Shop refurbishment – Pearl Mall'],
        trades=['painting', 'plumbing repairs', 'tiling', 'electrical repairs', 'carpentry', 'AC servicing'],
        deals=['Annual maintenance – Corniche Residences', 'Villa bathroom renovation', 'Office touch-up works']),
    # ------------------------------------------------------------------ real estate
    ('PM', 'developer'): dict(
        name='Crescent Bay Developers', code='CB',
        service=('Unit sale commission', 15000),
        customers=['Hamdan Investments', 'Gulf Pearl Holdings', 'Crescent Capital', 'Vista Owners Association'],
        projects=['Crescent Bay tower A – handover', 'Crescent Bay phase 2 – launch'],
        deals=['Off-plan 1-bed – tower A', 'Townhouse – phase 2', 'Penthouse – tower A']),
    # ------------------------------------------------------------------ garage
    ('AUT', 'body'): dict(
        name='Prime Body and Paint Centre', code='BP',
        goods=[('PNT', 'Car paint base coat (l)', 85, 140), ('CLR', 'Clear coat (l)', 70, 120), ('FIL', 'Body filler (kg)', 30, 55), ('BMP', 'Front bumper (OEM)', 650, 950)],
        suppliers=['Auto Paint Supplies', 'Body Parts Trading', 'Refinish Materials Co.'],
        service=('Body and paint labour (hour)', 160),
        customers=['Gulf Motor Insurance', 'Desert Fleet Logistics', 'Gulf Rent a Car', 'Walk-in customers'],
        concerns=('Accident repair – front bumper and paint', 'Scratch repair – door panels'),
        deals=['Insurance panel agreement', 'Fleet accident repairs – annual', 'Rental fleet refurbishment']),
    # ------------------------------------------------------------------ clinic
    ('HC', 'pharmacy'): dict(
        name='Healing Leaf Pharmacy', code='HF',
        goods=[('PCM', 'Paracetamol 500 mg (pack of 24)', 4, 9), ('AMX', 'Amoxicillin 500 mg (pack)', 9, 18),
               ('VTC', 'Vitamin C 1000 mg (30 tablets)', 18, 35), ('GLM', 'Glucose meter', 45, 95)],
        suppliers=['MedLine Pharma Importers', 'Cure Well Distributors', 'Pharma Distributors'],
        service=('Medication counselling', 25),
        customers=['Gulf Health Insurance', 'Care Plus Clinics', 'City Schools – clinic supplies', 'Walk-in customers'],
        deals=['Insurance network listing', 'Home delivery of chronic medicines', 'Corporate wellness pack']),
}

# ------------------------------------------------------------------ services: the 17 service trades (the company's industry type is the trade)
_SRV = {
    'HVAC': ('Cool Breeze HVAC Services', 'CZ', [('GAS', 'Refrigerant R410A (kg)', 48, 75), ('FLT', 'AC filter', 25, 45), ('CMP', 'Compressor 2 TR', 1450, 1950)],
             ('AC maintenance visit', 250), ['Cool Air Spares', 'Compressor World', 'Filter House'], ['Chiller CH-01', 'Split AC – villa', 'AHU level 4'],
             ['Villa compound – annual AC maintenance', 'Office tower – chiller overhaul']),
    'MEP': ('Unity MEP Services', 'UM', [('CBL', 'Cable 4 mm² (roll)', 120, 165), ('PPR', 'PPR pipe 25 mm (length)', 9, 14), ('DCB', 'Distribution board 12-way', 280, 420)],
            ('MEP maintenance visit', 450), ['City Electricals', 'Pipe Line Trading', 'Cool Air Spares'], ['Main LV panel', 'Booster pump set', 'AHU level 2'],
            ['Mall – MEP maintenance contract', 'Warehouse – electrical upgrade']),
    'FIRE': ('Safe Guard Fire Systems', 'SG', [('EXT', 'Fire extinguisher 6 kg', 85, 140), ('DET', 'Smoke detector', 45, 80), ('SPR', 'Sprinkler head', 18, 32)],
             ('Fire system inspection', 600), ['Fire Equipment Trading', 'Safety First Equipment', 'Alarm Systems Co.'], ['Fire alarm panel', 'Fire pump set', 'Sprinkler riser'],
             ['Tower – annual fire maintenance', 'Civil defence approval – warehouse']),
    'CCTV': ('Eagle Eye Security Systems', 'EE', [('CAM', 'IP camera 4 MP', 260, 420), ('NVR', 'NVR 16 channel', 900, 1400), ('HDD', 'Surveillance HDD 4 TB', 380, 520)],
             ('CCTV maintenance visit', 300), ['Security Tech Distributors', 'Network Gear Trading', 'Storage World'], ['NVR main', 'Camera – gate 1', 'Access control panel'],
             ['School – CCTV upgrade', 'Mall – access control']),
    'LIFT': ('Skyrise Elevators', 'SR', [('ROP', 'Hoist rope (m)', 45, 70), ('DRS', 'Door operator', 2600, 3600), ('BTN', 'Car push button', 60, 110)],
             ('Lift maintenance visit', 750), ['Lift Parts Trading', 'Elevator Components Co.', 'Electro Mech Supplies'], ['Lift L-01', 'Lift L-02', 'Escalator E-1'],
             ['Tower – lift modernisation', 'Mall – escalator maintenance']),
    'MEDEQ': ('Vital Medical Equipment', 'VM', [('PRB', 'Ultrasound probe', 6500, 8900), ('SPO', 'Pulse oximeter sensor', 180, 290), ('BAT', 'Monitor battery', 420, 650)],
              ('Biomedical service visit', 900), ['Medi Tech Distributors', 'Lab Equipment Co.', 'Bio Parts Trading'], ['Ultrasound machine', 'Patient monitor', 'X-ray unit'],
              ['Hospital – biomedical maintenance', 'Clinic – equipment supply']),
    'INDM': ('Torque Industrial Machinery', 'TQ', [('BRG', 'Bearing 6205', 28, 48), ('BLT', 'V-belt B52', 35, 60), ('GBX', 'Gearbox 5 kW', 3800, 5200)],
             ('Machinery service visit', 1100), ['Bearing House', 'Power Transmission Trading', 'Industrial Spares Co.'], ['Compressor 75 kW', 'Conveyor line', 'Gearbox GB-3'],
             ['Factory – annual machinery service', 'Plant – gearbox overhaul']),
    'SOLAR': ('Sun Harvest Solar Energy', 'SH', [('PNL', 'Solar panel 550 W', 420, 610), ('INV', 'Inverter 10 kW', 3900, 5400), ('MNT', 'Mounting structure (kW)', 180, 260)],
              ('Solar panel cleaning visit', 400), ['Solar Panels Trading', 'Inverter Distributors', 'Mounting Systems Co.'], ['Rooftop array A', 'Inverter INV-1', 'Weather station'],
              ['Villa rooftop – 15 kW', 'Warehouse rooftop – 250 kW']),
    'CLEAN': ('Sparkle Cleaning Services', 'SC', [('CHM', 'Cleaning chemical 5 l', 22, 35), ('MOP', 'Microfibre mop', 12, 22), ('BIN', 'Garbage bags (roll)', 8, 14)],
              ('Deep cleaning (hour)', 45), ['Clean Pro Chemicals', 'Hygiene Supplies Co.', 'Janitorial World'], ['Floor scrubber', 'Pressure washer', 'Carpet extractor'],
              ['Office tower – daily cleaning', 'Hotel – deep cleaning']),
    'PEST': ('Shield Pest Control', 'SP', [('GEL', 'Cockroach gel bait', 35, 60), ('SPR', 'Insecticide 1 l', 55, 95), ('TRP', 'Rodent bait station', 18, 35)],
             ('Pest control visit', 250), ['Pest Chem Trading', 'Hygiene Supplies Co.', 'Agro Chemicals Co.'], ['Fogging machine', 'Sprayer 16 l', 'Bait stations – kitchen'],
             ['Restaurant chain – monthly pest control', 'Villa compound – quarterly treatment']),
    'TEL': ('Signal Net Telecom', 'SN', [('FBR', 'Fibre cable (m)', 2.5, 4.5), ('SWT', 'Network switch 24 port', 950, 1400), ('RCK', 'Network rack 42U', 1600, 2300)],
            ('Network support visit', 500), ['Network Gear Trading', 'Fibre Optics Co.', 'Data Rack Industries'], ['Core switch', 'Server rack 1', 'Wi-Fi controller'],
            ['Campus – structured cabling', 'Office – Wi-Fi upgrade']),
    'KITCH': ('Chef Pro Kitchen Equipment', 'KX', [('BRN', 'Gas burner', 220, 360), ('THR', 'Thermostat', 85, 140), ('GSK', 'Fridge door gasket', 65, 110)],
              ('Kitchen equipment service visit', 350), ['Kitchen Parts Trading', 'Gas Equipment Co.', 'Cold Room Supplies'], ['Combi oven', 'Walk-in chiller', 'Dishwasher'],
              ['Hotel kitchen – annual service', 'Restaurant chain – equipment supply']),
    'WATER': ('Pure Stream Water Treatment', 'PS', [('MEM', 'RO membrane 8"', 1200, 1750), ('SED', 'Sediment filter', 18, 35), ('CHL', 'Chlorine tablets (kg)', 22, 40)],
              ('Water treatment service visit', 450), ['Membrane Distributors', 'Filter House', 'Water Chemicals Co.'], ['RO plant 20 m³/day', 'Softener unit', 'Dosing pump'],
              ['Hotel – RO plant maintenance', 'Factory – water softener']),
    'POOL': ('Blue Lagoon Pools and Landscaping', 'BG', [('CHL', 'Pool chlorine (kg)', 22, 40), ('PMP', 'Pool pump 1.5 HP', 1350, 1900), ('PLT', 'Palm tree (each)', 280, 450)],
             ('Pool maintenance visit', 300), ['Pool Equipment Trading', 'Garden Centre Supplies', 'Water Chemicals Co.'], ['Pool pump P-1', 'Irrigation controller', 'Lawn mower'],
             ['Villa compound – pool and garden contract', 'Hotel – landscaping upgrade']),
    'FITOUT': ('Space Craft Fit-out Services', 'SX', [('GYP', 'Gypsum board 12.5 mm', 18, 26), ('PNT', 'Emulsion paint 18 l', 160, 230), ('CLT', 'Ceiling tile 60x60', 9, 14)],
               ('Fit-out works (day)', 1600), ['Gypsum Systems Trading', 'Colour World Paints', 'Floor Art Trading'], ['Scissor lift 8 m', 'Panel saw', 'Dust extractor'],
               ['Office fit-out – 2,000 sq ft', 'Retail shop refurbishment']),
}
for _k, (_nm, _cd, _goods, _svc, _sups, _eq, _deals) in _SRV.items():
    SUB[('SRV', _k)] = dict(name=_nm, code=_cd, goods=_goods, service=_svc, suppliers=_sups, equipment=_eq, deals=_deals,
                            projects=[f'{_deals[0]}', f'{_deals[1]}', f'Annual contract – {_eq[0]}'])

# a type of business that has a demo industry of its own
ALIAS = {('SRV', 'IT'): 'IT', ('SRV', 'FM'): 'FM'}


def subs_of(ind):
    """[(type code, label)] of an industry (the first is the industry's own demo, without a type)"""
    from ZeoApps.starter import SUBS
    return list(SUBS.get(ind) or [])


def label(ind, sub):
    return dict(subs_of(ind)).get(sub, sub)


def resolve(ind, sub):
    """(demo industry, type of business) – the first type of an industry, and an unknown type, are the industry itself"""
    ind, sub = str(ind or '').upper(), str(sub or '')
    if ind == 'SRV':
        sub = sub.upper()
    else:
        sub = sub.lower()
    subs = [c for c, _ in subs_of(ind)]
    if not sub or not subs or sub == subs[0] or sub not in subs:
        return ind, ''
    if (ind, sub) in ALIAS:
        return ALIAS[(ind, sub)], ''
    return ind, sub


def data(ind, sub):
    return SUB.get((ind, sub)) or {}


def packs(ind, sub):
    """(the starting packs {app key: pack} and the POS type) of the type of business – as a real company of that type"""
    if not sub:
        return {}, ''
    from ZeoApps.starter import sub_plan
    p, _feats, pos = sub_plan(ind, sub.lower() if ind != 'SRV' else sub)
    return dict(p), pos


def choices():
    """the demo industries for the form: each industry, then its types of business"""
    from .demo_data import INDUSTRIES
    out = []
    for k, v in INDUSTRIES.items():
        out.append((k, v['title']))
        for code, lab in subs_of(k)[1:]:
            if (k, code) in SUB:
                out.append((f'{k}:{code}', f'{v["title"]} – {lab}'))
    return out
