"""v1.105.4 – the HSE demo of each type of business: its sites (in the demo company's own cities), observations, toolbox
talks, incidents with their cause and corrective action, a task risk assessment, a work permit, PPE and an emergency drill.

PROFILE[key] holds the content; OF[(industry, type of business)] (or OF[industry]) names the profile. hse(ind, sub) → the
profile of a company. Every text is invented for the demo.
"""

# observation: (what was seen, kind, category, risk)
# incident: (title, treatment, actual severity, potential severity, cause found, corrective action)
# risk line: (hazard, consequence, likelihood, severity, existing controls, additional controls, residual likelihood, residual severity)


def P(site, obs, tbt, inc, ra, ptw, ppe, drill):
    return dict(site=site, obs=obs, tbt=tbt, inc=inc, ra=ra, ptw=ptw, ppe=ppe, drill=drill)


SHOES = ('SHOE', 'Safety shoes S3', 'foot', 12, '40, 41, 42, 43, 44, 45')
VEST = ('VEST', 'Hi-vis vest', 'hi_vis', 6, 'M, L, XL')
HELMET = ('HLM', 'Safety helmet EN 397', 'head', 36, '')
GLOVE = ('GLV', 'Cut-resistant gloves', 'hand', 3, 'M, L, XL')
GLASS = ('GGL', 'Safety glasses', 'eye', 12, '')
EAR = ('EAR', 'Ear defenders', 'hearing', 24, '')
MASK = ('FFP', 'FFP2 dust mask (box of 20)', 'respiratory', 1, '')
NITRILE = ('NIT', 'Nitrile gloves (box of 100)', 'hand', 1, 'S, M, L')
HARNESS = ('HRN', 'Full-body harness with lanyard', 'fall', 60, '')
COVER = ('COV', 'Cotton coveralls', 'body', 12, 'M, L, XL, XXL')

PROFILE = {
    'office': P(('office', 'branch office'),
                [('Trailing cable across the walkway near the printer', 'unsafe_condition', 'housekeeping', 'low'),
                 ('Fire door wedged open on the second floor', 'unsafe_condition', 'other', 'medium'),
                 ('Staff used the step stool to reach the top shelf', 'safe_act', 'height', 'low'),
                 ('Monitor set too low at a hot desk', 'unsafe_condition', 'other', 'low')],
                ['Display screen equipment and posture', 'Fire evacuation routes', 'Driving to client meetings'],
                [('Employee tripped over a trailing cable', 'first_aid', 1, 2, 'Extension lead run across the walkway to a new desk', 'Install a floor box and remove the extension lead'),
                 ('Near miss – box of files fell from a high shelf', 'none', 1, 2, 'Heavy archive boxes stored above shoulder height', 'Move heavy boxes to the lower shelves and label the limit'),
                 ('Paper cut while using the guillotine', 'first_aid', 1, 1, 'Guard of the guillotine left raised', 'Replace the guillotine with a guarded trimmer')],
                ('Office work and display screen equipment', 'Daily office work, filing and use of computers',
                 [('Poor workstation set-up', 'Back and neck strain', 3, 2, 'Adjustable chairs', 'Workstation assessment for every new joiner', 1, 2),
                  ('Trailing cables', 'Trip and fall', 3, 2, 'Cable trays at fixed desks', 'Floor boxes at hot desks', 1, 2),
                  ('Fire in the office', 'Burns, smoke inhalation', 2, 4, 'Smoke detectors, extinguishers', 'Quarterly evacuation drill and fire wardens', 1, 4)]),
                ('Contractor replacing ceiling lights in the meeting room', 'Meeting room 2', 'Step ladder 2 m'),
                [SHOES, ('FAK', 'First-aid kit refill', 'other', 12, '')], ('fire', 'Office fire evacuation', 4)),
    'construction': P(('project site', 'site yard'),
                      [('Missing edge protection on level 7', 'unsafe_condition', 'height', 'high'),
                       ('Scaffold tag out of date at grid C', 'unsafe_condition', 'height', 'medium'),
                       ('Good housekeeping in the rebar yard', 'safe_act', 'housekeeping', 'low'),
                       ('Worker not clipped on in the boom lift', 'unsafe_act', 'height', 'high')],
                      ['Working at height', 'Lifting operations', 'Heat stress in summer'],
                      [('Worker slipped on wet formwork', 'first_aid', 1, 3, 'Release agent spilled on the deck and not cleaned', 'Keep spill kits on each deck and clean before access'),
                       ('Near miss – unsecured load swung from the crane', 'none', 1, 4, 'Tag line not used on a long load', 'Brief riggers and make tag lines mandatory on long loads'),
                       ('Minor cut while cutting rebar', 'first_aid', 1, 2, 'Worker wore damaged gloves', 'Replace gloves on inspection and check at the daily briefing')],
                      ('Concrete pour on the upper floors', 'Formwork, rebar fixing and concrete pour on level 7',
                       [('Fall from the slab edge', 'Fatal injury', 3, 5, 'Edge protection, harnesses', 'Daily edge protection check by the foreman', 1, 4),
                        ('Concrete pump boom contact', 'Crush injury', 2, 4, 'Trained pump operator', 'Exclusion zone under the boom', 1, 4),
                        ('Heat stress during the pour', 'Heat exhaustion', 3, 3, 'Water and shade', 'Pour before 11:00 in summer', 1, 3)]),
                      ('Installing a temporary handrail at the stair core', 'Level 7 stair core', 'Mobile scaffold'),
                      [HELMET, VEST, HARNESS], ('fire', 'Site evacuation – fire in the store', 8)),
    'fitout': P(('fit-out site', 'joinery store'),
                [('Gypsum board stacked against the corridor wall', 'unsafe_condition', 'housekeeping', 'medium'),
                 ('Dust from cutting without extraction', 'unsafe_condition', 'other', 'medium'),
                 ('Painter used a podium step instead of a chair', 'safe_act', 'height', 'low'),
                 ('Live socket left without a cover plate', 'unsafe_condition', 'loto', 'high')],
                ['Mobile scaffolds and podium steps', 'Dust control when cutting', 'Working in an occupied building'],
                [('Carpenter cut his thumb on a circular saw', 'medical', 2, 3, 'Riving knife removed from the saw', 'Check every saw at issue and tag the defective ones'),
                 ('Near miss – ceiling tile dropped from the grid', 'none', 1, 2, 'Tiles stacked on the grid during installation', 'No storage on the ceiling grid; brief the ceiling team'),
                 ('Painter slipped on a dust sheet', 'first_aid', 1, 2, 'Loose dust sheet on a smooth floor', 'Use taped-down floor protection')],
                ('Ceiling and partition works', 'Partitions, ceilings and painting in an occupied office',
                 [('Fall from a podium or ladder', 'Fracture', 3, 3, 'Podium steps with guard rails', 'No work from chairs; daily check of podiums', 1, 3),
                  ('Dust from cutting gypsum', 'Breathing problems', 3, 2, 'Masks issued', 'Vacuum-fitted saws', 1, 2),
                  ('Fire from hot work in an occupied floor', 'Burns, smoke', 2, 4, 'Extinguishers on the floor', 'Hot work permit and fire watch', 1, 4)]),
                ('Fixing ceiling grid above the reception', 'Reception area, level 3', 'Mobile scaffold 4 m'),
                [SHOES, MASK, GLASS], ('fire', 'Evacuation of the fit-out floor', 5)),
    'mep': P(('MEP site', 'prefabrication shop'),
             [('Open riser shaft without a cover', 'unsafe_condition', 'height', 'high'),
              ('Panel worked on without a lock-out tag', 'unsafe_act', 'loto', 'high'),
              ('Cable drums chocked and stored well', 'safe_act', 'housekeeping', 'low'),
              ('Gas cylinder not chained in the brazing area', 'unsafe_condition', 'tools', 'medium')],
             ['Lock-out and tag-out', 'Working in risers and shafts', 'Brazing and hot work'],
             [('Electrician got a minor shock from a temporary board', 'medical', 2, 4, 'Temporary board without an earth leakage breaker', 'Fit RCDs to every temporary board and test weekly'),
              ('Near miss – duct section slipped from the lift', 'none', 1, 3, 'Duct not strapped to the lifting platform', 'Strap loads and brief the duct team'),
              ('Plumber burned his hand while brazing', 'first_aid', 1, 2, 'Wrong gloves for brazing', 'Issue leather brazing gloves')],
             ('Electrical installation in the riser', 'Cable pulling and termination of the main panels',
              [('Contact with live conductors', 'Electrocution', 3, 5, 'Isolation by the authorised person', 'Lock-out with personal locks and test before touch', 1, 4),
               ('Fall into an open riser', 'Fatal injury', 2, 5, 'Riser covers', 'Riser access control and barrier inspection', 1, 4),
               ('Manual handling of cable drums', 'Back injury', 3, 2, 'Drum jacks', 'Two-person lift rule', 1, 2)]),
             ('Termination of the sub-main cables in riser 2', 'Riser 2, level 5', 'Cable pulling winch'),
             [HELMET, GLOVE, GLASS], ('fire', 'Site evacuation – fire in the riser', 7)),
    'facilities': P(('client building', 'maintenance base'),
                    [('Chiller plant room door left open', 'unsafe_condition', 'other', 'low'),
                     ('Technician used the correct ladder footing', 'safe_act', 'height', 'low'),
                     ('Cleaning chemicals stored without labels', 'unsafe_condition', 'other', 'medium'),
                     ('Lone worker in the basement without a radio', 'unsafe_act', 'other', 'medium')],
                    ['Working alone', 'Ladder safety', 'Chemical handling for cleaners'],
                    [('Technician slipped on a wet plant-room floor', 'first_aid', 1, 2, 'Condensate drain blocked', 'Add the drain to the monthly planned maintenance'),
                     ('Near miss – ceiling panel fell during a repair', 'none', 1, 3, 'Panel clip broken and not replaced', 'Replace damaged clips before closing the ceiling'),
                     ('Cleaner splashed with a cleaning chemical', 'first_aid', 1, 2, 'Concentrate decanted without goggles', 'Use dosing dispensers and goggles')],
                    ('Planned maintenance in client buildings', 'Plant-room and ceiling-void maintenance',
                     [('Fall from a ladder', 'Fracture', 3, 3, 'Ladder checks', 'Podium steps for work over 2 m', 1, 3),
                      ('Contact with rotating plant', 'Serious injury', 2, 4, 'Guards in place', 'Isolate and lock out before opening guards', 1, 4),
                      ('Working alone', 'Delayed rescue', 3, 3, 'Mobile phones', 'Check-in calls every two hours', 1, 3)]),
                    ('Replacing the AHU belts on the roof', 'Roof plant, block A', 'AHU-3'),
                    [SHOES, GLOVE, VEST], ('fire', 'Building evacuation drill with the client', 6)),
    'oilgas': P(('rig location', 'compressor station'),
                [('Gas detector not bump-tested', 'unsafe_act', 'tools', 'high'),
                 ('Good permit board display at the control room', 'safe_act', 'permit', 'low'),
                 ('Hose not whip-checked on the manifold', 'unsafe_condition', 'tools', 'high'),
                 ('Driver exceeded the site speed limit', 'unsafe_act', 'driving', 'medium')],
                ['Hydrogen sulphide awareness', 'Permit to work', 'Hand and finger safety'],
                [('Finger pinched while making up a flange', 'first_aid', 1, 3, 'Hands placed at a pinch point', 'Use flange spreaders and brief hand placement'),
                 ('Near miss – small gas release at a valve gland', 'none', 2, 4, 'Valve gland packing worn', 'Replace packing and add to the inspection list'),
                 ('Worker strained his back lifting a pump part', 'medical', 2, 2, 'Lifting aid not used', 'Provide a davit at the pump bay')],
                ('Well testing operations', 'Rig-up of the test separator and flow lines',
                 [('Gas release', 'Fire, explosion, poisoning', 3, 5, 'Fixed gas detection', 'Personal H2S monitors and wind socks', 1, 4),
                  ('High-pressure line failure', 'Serious injury', 2, 5, 'Pressure test', 'Whip checks and exclusion zone', 1, 4),
                  ('Heat stress', 'Heat exhaustion', 3, 3, 'Water and shade', 'Work–rest cycle in summer', 1, 3)]),
                ('Replacing a pressure gauge on the separator', 'Test separator', 'PG-104'),
                [HELMET, COVER, GLASS], ('gas_leak', 'Gas release muster drill', 5)),
    'warehouse': P(('warehouse', 'distribution centre'),
                   [('Racking upright damaged in aisle 4', 'unsafe_condition', 'tools', 'medium'),
                    ('Pedestrian walked through the forklift lane', 'unsafe_act', 'driving', 'medium'),
                    ('Driver did a pre-use check of the forklift', 'safe_act', 'tools', 'low'),
                    ('Shrink-wrap waste left on the floor', 'unsafe_condition', 'housekeeping', 'low')],
                   ['Forklifts and pedestrians', 'Manual handling of cartons', 'Loading-bay safety'],
                   [('Carton fell on a picker\'s foot', 'first_aid', 1, 2, 'Pallet over-stacked above the beam', 'Mark the maximum pallet height on the racking'),
                    ('Near miss – forklift reversed near a picker', 'none', 1, 4, 'No marked walkway at the aisle end', 'Mark the walkway and fit a convex mirror'),
                    ('Helper strained his back lifting a heavy carton', 'medical', 2, 2, 'Heavy cartons lifted by hand', 'Use the pallet truck for cartons over 25 kg')],
                   ('Forklift operations in the warehouse', 'Receiving, put-away and loading of trucks',
                    [('Forklift hits a pedestrian', 'Serious injury', 3, 4, 'Trained drivers, horns', 'Marked walkways and no-go zones', 1, 4),
                     ('Falling goods from racking', 'Head injury', 2, 4, 'Load limits on the racking', 'Monthly racking inspection', 1, 4),
                     ('Truck moves during loading', 'Crush injury', 2, 4, 'Wheel chocks', 'Keys handed in at the gate', 1, 4)]),
                   ('Repair of the damaged racking upright in aisle 4', 'Aisle 4, bay 12', 'Racking upright'),
                   [SHOES, VEST], ('fire', 'Warehouse fire evacuation', 5)),
    'cold_store': P(('cold store', 'distribution centre'),
                    [('Ice build-up at the freezer door', 'unsafe_condition', 'housekeeping', 'medium'),
                     ('Picker wore a freezer suit in the -18 °C room', 'safe_act', 'ppe', 'low'),
                     ('Freezer door release button blocked by pallets', 'unsafe_condition', 'other', 'high'),
                     ('Expired stock not separated', 'unsafe_condition', 'other', 'low')],
                    ['Working in cold rooms', 'Forklifts and pedestrians', 'Food safety and stock rotation'],
                    [('Picker slipped on ice at the freezer door', 'first_aid', 1, 2, 'Door heater strip faulty', 'Repair the heater strip and add it to the daily check'),
                     ('Near miss – worker briefly locked in the chiller', 'none', 1, 4, 'Inside release button blocked by pallets', 'Keep a clear zone at the release and test it weekly'),
                     ('Driver bruised his arm unloading a truck', 'first_aid', 1, 2, 'Rushed unloading at a busy bay', 'Plan delivery slots to avoid queues')],
                    ('Work in the cold store', 'Picking and put-away in the chiller and freezer',
                     [('Cold stress', 'Hypothermia, frostbite', 3, 3, 'Freezer suits', 'Maximum 45 minutes in the freezer, then a warm break', 1, 3),
                      ('Locked inside a cold room', 'Hypothermia', 2, 5, 'Inside release button', 'Weekly test and alarm in the cold room', 1, 4),
                      ('Slips on ice', 'Fracture', 3, 3, 'Anti-slip floor', 'Door heater checks', 1, 3)]),
                    ('Repairing the freezer door seal', 'Freezer room 1', 'Freezer door'),
                    [SHOES, ('FRZ', 'Freezer suit', 'body', 24, 'M, L, XL')], ('fire', 'Cold store evacuation', 4)),
    'medical_store': P(('medical store', 'distribution centre'),
                       [('Cold-chain fridge temperature not logged', 'unsafe_act', 'other', 'medium'),
                        ('Cytotoxic stock stored on a high shelf', 'unsafe_condition', 'other', 'medium'),
                        ('Spill kit checked and complete', 'safe_act', 'other', 'low'),
                        ('Carton cutter left open on the packing table', 'unsafe_condition', 'tools', 'low')],
                       ['Cold chain and temperature logs', 'Spills of medicines', 'Safe use of carton cutters'],
                       [('Packer cut his finger with a carton cutter', 'first_aid', 1, 2, 'Open blade cutter used', 'Issue safety cutters with a retractable blade'),
                        ('Near miss – vaccine fridge alarm not answered', 'none', 1, 3, 'Alarm only sounded in the store', 'Send the fridge alarm to the supervisor\'s phone'),
                        ('Bottle of disinfectant leaked in a carton', 'none', 1, 2, 'Cap not tightened by the supplier', 'Check liquid cartons at receiving')],
                       ('Storage and dispatch of medicines', 'Receiving, cold-chain storage and dispatch',
                        [('Cold-chain failure', 'Product loss, patient harm', 2, 4, 'Fridge alarms', 'Twice-daily temperature log and backup fridge', 1, 4),
                         ('Cuts from cutters', 'Hand injury', 3, 2, 'Gloves', 'Safety cutters only', 1, 2),
                         ('Spill of a hazardous medicine', 'Exposure', 2, 3, 'Spill kit', 'Spill training for store staff', 1, 3)]),
                       ('Service of the cold-room compressor', 'Cold room', 'Compressor CR-1'),
                       [SHOES, NITRILE], ('fire', 'Store evacuation', 4)),
    'yard': P(('building materials yard', 'showroom'),
              [('Cement bags stacked too high', 'unsafe_condition', 'housekeeping', 'medium'),
               ('Rebar bundles stored on bearers', 'safe_act', 'housekeeping', 'low'),
               ('Customer walked into the loading area', 'unsafe_act', 'driving', 'medium'),
               ('Crane lorry outriggers not on pads', 'unsafe_condition', 'tools', 'high')],
              ['Stacking and storing heavy materials', 'Lorry-mounted crane safety', 'Customers in the yard'],
              [('Helper hurt his back lifting cement bags', 'medical', 2, 2, 'Manual loading of 50 kg bags', 'Load cement by pallet with the forklift'),
               ('Near miss – tile pallet tipped during lifting', 'none', 1, 4, 'Pallet damaged and not checked', 'Check pallets before lifting'),
               ('Worker cut his hand on a steel bar', 'first_aid', 1, 2, 'Gloves not worn', 'Gloves mandatory in the steel area')],
              ('Loading lorries in the yard', 'Loading cement, rebar and tiles with the lorry crane and forklift',
               [('Load falls from the crane', 'Crush injury', 2, 5, 'Trained operator', 'Exclusion zone and tag lines', 1, 4),
                ('Lorry overturns', 'Serious injury', 2, 4, 'Outriggers', 'Outrigger pads and firm ground', 1, 4),
                ('Manual handling', 'Back injury', 3, 2, 'Trolleys', 'Pallet loading', 1, 2)]),
              ('Repair of the yard lighting mast', 'Yard, gate 2', 'Lighting mast LM-2'),
              [HELMET, SHOES, GLOVE], ('fire', 'Yard and showroom evacuation', 5)),
    'shop': P(('store', 'branch store'),
              [('Stock boxes blocking the fire exit', 'unsafe_condition', 'housekeeping', 'high'),
               ('Staff used the step ladder to reach the top shelf', 'safe_act', 'height', 'low'),
               ('Wet floor sign missing after mopping', 'unsafe_condition', 'housekeeping', 'medium'),
               ('Display shelf overloaded', 'unsafe_condition', 'other', 'low')],
              ['Slips and trips in the store', 'Safe use of step ladders', 'Dealing with an aggressive customer'],
              [('Customer slipped on a wet floor', 'first_aid', 1, 2, 'Floor mopped in opening hours without a sign', 'Mop before opening; signs at every mop bucket'),
               ('Staff strained her back lifting a stock box', 'first_aid', 1, 2, 'Heavy box lifted from the floor', 'Use the trolley for boxes over 15 kg'),
               ('Near miss – shelf bracket gave way', 'none', 1, 3, 'Bracket overloaded with heavy goods', 'Mark the shelf load limit and check monthly')],
              ('Shop floor and stockroom work', 'Receiving stock, filling shelves and serving customers',
               [('Slips on wet floors', 'Fracture', 3, 3, 'Mopping schedule', 'Mop before opening and signs at the bucket', 1, 3),
                ('Manual handling of stock', 'Back injury', 3, 2, 'Trolleys', 'Weight limit for hand lifting', 1, 2),
                ('Fire in the stockroom', 'Burns, smoke', 2, 4, 'Extinguishers', 'Clear exits checked at opening', 1, 4)]),
              ('Contractor changing the shop sign lights', 'Shop front', 'Step ladder 3 m'),
              [SHOES, ('APR', 'Store apron', 'body', 12, 'M, L')], ('fire', 'Store evacuation with customers', 3)),
    'supermarket': P(('supermarket', 'branch supermarket'),
                     [('Spilled yoghurt in aisle 3 not cleaned', 'unsafe_condition', 'housekeeping', 'medium'),
                      ('Butcher wore the chain-mail glove', 'safe_act', 'ppe', 'low'),
                      ('Pallet jack left in the customer aisle', 'unsafe_condition', 'housekeeping', 'medium'),
                      ('Chiller temperature above 5 °C', 'unsafe_condition', 'other', 'medium')],
                     ['Spills and slips in the aisles', 'Knife safety in the butchery', 'Food temperature control'],
                     [('Butcher cut his hand while deboning', 'medical', 2, 3, 'Chain-mail glove not worn', 'Glove check at the start of each shift'),
                      ('Customer slipped on spilled yoghurt', 'first_aid', 1, 2, 'Spill not reported for 20 minutes', 'Spill patrol every 30 minutes and spill stations'),
                      ('Near miss – pallet of water tipped from the jack', 'none', 1, 3, 'Pallet wrapped badly by the supplier', 'Re-wrap unstable pallets at receiving')],
                     ('Fresh food counters and shelf filling', 'Butchery, bakery and shelf filling in opening hours',
                      [('Knife cuts', 'Deep cut', 3, 3, 'Sharp knives, training', 'Chain-mail gloves at the butchery', 1, 3),
                       ('Slips on spills', 'Fracture', 3, 3, 'Mops', 'Spill patrol', 1, 3),
                       ('Pallet jack hits a customer', 'Injury', 2, 3, 'Trained staff', 'Shelf filling with pallets only before 10:00', 1, 3)]),
                     ('Repair of the bakery oven fan', 'Bakery', 'Oven OV-2'),
                     [SHOES, ('CMG', 'Chain-mail glove', 'hand', 24, 'M, L')], ('fire', 'Supermarket evacuation with customers', 4)),
    'pharmacy': P(('pharmacy', 'branch pharmacy'),
                  [('Controlled drugs cabinet left unlocked', 'unsafe_act', 'other', 'high'),
                   ('Fridge temperature logged twice today', 'safe_act', 'other', 'low'),
                   ('Expired medicines not separated', 'unsafe_condition', 'other', 'medium'),
                   ('Stock boxes on the floor behind the counter', 'unsafe_condition', 'housekeeping', 'low')],
                  ['Handling returned and expired medicines', 'Sharps returned by customers', 'Robbery and cash handling'],
                  [('Pharmacist pricked by a returned needle', 'medical', 2, 3, 'Used needle returned in a plastic bag', 'Give sharps bins to customers and use tongs for returns'),
                   ('Near miss – wrong strength dispensed and caught at the check', 'none', 1, 4, 'Two strengths stored side by side', 'Separate look-alike strengths on the shelf'),
                   ('Assistant tripped over stock boxes', 'first_aid', 1, 2, 'Delivery left behind the counter', 'Put deliveries away within the hour')],
                  ('Dispensing and stock handling', 'Receiving, storing and dispensing medicines',
                   [('Needle-stick from returns', 'Infection', 2, 4, 'Sharps bins', 'Tongs and no hand sorting of returns', 1, 4),
                    ('Dispensing error', 'Patient harm', 2, 4, 'Second check', 'Look-alike drugs separated', 1, 4),
                    ('Robbery', 'Injury, distress', 2, 3, 'CCTV', 'Cash limit in the till and robbery training', 1, 3)]),
                  ('Service of the medicine fridge', 'Dispensary', 'Medicine fridge MF-1'),
                  [NITRILE, ('LAB', 'Pharmacy lab coat', 'body', 12, 'S, M, L')], ('fire', 'Pharmacy evacuation', 3)),
    'clinic': P(('clinic', 'branch clinic'),
                [('Sharps bin over the fill line', 'unsafe_condition', 'other', 'high'),
                 ('Nurse used the hand rub before the patient', 'safe_act', 'other', 'low'),
                 ('Oxygen cylinder not secured', 'unsafe_condition', 'tools', 'medium'),
                 ('Wet floor at the X-ray room', 'unsafe_condition', 'housekeeping', 'medium')],
                ['Needle-stick injuries', 'Infection control and hand hygiene', 'Handling an aggressive patient'],
                [('Nurse had a needle-stick injury', 'medical', 2, 4, 'Needle recapped after an injection', 'No recapping; sharps bin at every treatment room'),
                 ('Near miss – patient almost fell from the couch', 'none', 1, 3, 'Couch brakes not on', 'Couch brake check in the room checklist'),
                 ('Cleaner splashed with disinfectant', 'first_aid', 1, 2, 'Concentrate mixed by hand', 'Use the dosing unit')],
                ('Clinical work in the treatment rooms', 'Injections, dressings and sample collection',
                 [('Needle-stick', 'Blood-borne infection', 3, 4, 'Sharps bins', 'Safety-engineered needles', 1, 4),
                  ('Infection from patients', 'Illness', 3, 3, 'Gloves, hand rub', 'Hand hygiene audit', 1, 3),
                  ('Aggressive patient', 'Assault', 2, 3, 'Reception screen', 'Panic button in each room', 1, 3)]),
                ('Contractor replacing a ceiling AC unit in the waiting area', 'Waiting area', 'FCU-4'),
                [NITRILE, MASK], ('medical', 'Patient collapse – medical emergency drill', 3)),
    'factory': P(('plant', 'warehouse'),
                 [('Machine guard removed on the press', 'unsafe_condition', 'guarding', 'high'),
                  ('Forklift seat belt not used', 'unsafe_act', 'driving', 'medium'),
                  ('Good LOTO before a die change', 'safe_act', 'loto', 'low'),
                  ('Oil leak under the hydraulic unit', 'unsafe_condition', 'housekeeping', 'medium')],
                 ['Machine guarding', 'Lock-out and tag-out', 'Forklift safety'],
                 [('Finger caught in a press guard', 'medical', 2, 4, 'Guard interlock bypassed', 'Repair the interlock and audit all interlocks monthly'),
                  ('Near miss – forklift and pedestrian at the door', 'none', 1, 4, 'Blind corner at the dock door', 'Fit a mirror and a door warning light'),
                  ('Operator slipped on oil', 'first_aid', 1, 2, 'Hydraulic leak not reported', 'Daily leak check on the hydraulic units')],
                 ('Production line work', 'Operating the presses and changing the dies',
                  [('Caught in moving parts', 'Amputation', 3, 5, 'Fixed guards', 'Interlock checks and LOTO for die changes', 1, 4),
                   ('Noise', 'Hearing loss', 3, 3, 'Ear defenders', 'Noise survey and hearing tests', 1, 3),
                   ('Forklift traffic', 'Crush injury', 2, 4, 'Trained drivers', 'Marked walkways', 1, 4)]),
                 ('Changing the die on press 2', 'Press shop', 'Press P-2'),
                 [SHOES, EAR, GLASS], ('fire', 'Plant fire evacuation', 6)),
    'assembly': P(('assembly plant', 'paint shop'),
                  [('Welding screen missing at bay 3', 'unsafe_condition', 'other', 'medium'),
                   ('Operator used the lifting aid for the cabinet door', 'safe_act', 'manual_handling', 'low'),
                   ('Sheet-metal offcuts on the floor', 'unsafe_condition', 'housekeeping', 'medium'),
                   ('Bending brake used without the foot guard', 'unsafe_act', 'guarding', 'high')],
                  ['Sheet metal and sharp edges', 'Welding fumes and screens', 'Safe use of the bending brake'],
                  [('Fitter cut his arm on a sheet edge', 'medical', 2, 3, 'Sheets not deburred before handling', 'Deburr at the cutting station; sleeves for handlers'),
                   ('Near miss – cabinet tipped off the trolley', 'none', 1, 3, 'Trolley wheel brake broken', 'Repair and add trolleys to the weekly check'),
                   ('Welder\'s eye irritated by arc flash', 'first_aid', 1, 2, 'Screen not placed between bays', 'Fixed screens between welding bays')],
                  ('Cabinet fabrication and assembly', 'Cutting, bending, welding and assembly of cabinets',
                   [('Sharp edges', 'Cuts', 3, 2, 'Gloves', 'Deburring and sleeves', 1, 2),
                    ('Bending brake', 'Crushed fingers', 2, 4, 'Light curtain', 'Daily light-curtain test', 1, 4),
                    ('Welding fumes', 'Lung damage', 3, 3, 'Ventilation', 'Fume extraction arms', 1, 3)]),
                  ('Repair of the fume extraction fan', 'Welding bays', 'Extraction fan EF-1'),
                  [SHOES, GLOVE, GLASS], ('fire', 'Plant fire evacuation', 5)),
    'chemical': P(('chemical plant', 'drum store'),
                  [('Drum stored without a bund', 'unsafe_condition', 'other', 'high'),
                   ('Operator wore the face shield at the mixer', 'safe_act', 'ppe', 'low'),
                   ('Eye-wash station blocked', 'unsafe_condition', 'other', 'high'),
                   ('Solvent vapour smell near the filling line', 'unsafe_condition', 'other', 'medium')],
                  ['Chemical spills', 'Flammable solvents and static', 'Using the eye-wash'],
                  [('Operator splashed with solvent on the arm', 'first_aid', 1, 3, 'Valve opened before the hose was secured', 'Hose clamp check in the filling procedure'),
                   ('Near miss – static spark at the drum filling', 'none', 1, 5, 'Earthing clamp not connected', 'Interlock the pump to the earthing clamp'),
                   ('Small solvent spill in the drum store', 'none', 1, 2, 'Drum punctured by the forklift', 'Drum clamps on the forklift')],
                  ('Mixing and filling of coatings', 'Charging the mixer and filling drums',
                   [('Fire from solvent vapour', 'Burns, explosion', 3, 5, 'ATEX equipment', 'Earthing interlock and gas detection', 1, 4),
                    ('Chemical splash', 'Eye and skin burns', 3, 3, 'Goggles', 'Face shield and eye-wash checks', 1, 3),
                    ('Spills to drain', 'Pollution', 2, 3, 'Bunds', 'Spill kits at each line', 1, 3)]),
                  ('Repair of the mixer agitator seal', 'Mixing room', 'Mixer MX-2'),
                  [COVER, GLASS, NITRILE], ('chemical_spill', 'Chemical spill response drill', 6)),
    'food_plant': P(('food plant', 'dry store'),
                    [('Hair net not worn in the production hall', 'unsafe_act', 'ppe', 'medium'),
                     ('Oven area cleaned before the shift', 'safe_act', 'housekeeping', 'low'),
                     ('Flour dust on the cable trays', 'unsafe_condition', 'housekeeping', 'medium'),
                     ('Wet floor at the wash area', 'unsafe_condition', 'housekeeping', 'medium')],
                    ['Hot ovens and burns', 'Food hygiene in production', 'Slips on wet floors'],
                    [('Baker burned his forearm on a tray', 'first_aid', 1, 2, 'Short oven gloves', 'Issue long-cuff oven gloves'),
                     ('Near miss – mixer started during cleaning', 'none', 1, 5, 'Mixer not locked out for cleaning', 'Lock-out for every cleaning of the mixers'),
                     ('Helper slipped at the wash area', 'first_aid', 1, 2, 'Drain blocked with dough', 'Drain screens and hourly checks')],
                    ('Mixing and baking', 'Mixing dough, moulding and baking',
                     [('Caught in the mixer', 'Amputation', 2, 5, 'Interlocked lid', 'Lock-out for cleaning', 1, 4),
                      ('Burns from ovens', 'Burns', 3, 3, 'Oven gloves', 'Long-cuff gloves and tray racks', 1, 3),
                      ('Flour dust', 'Asthma, dust fire', 3, 3, 'Extraction', 'Daily dust cleaning', 1, 3)]),
                    ('Cleaning the flour silo filter', 'Silo area', 'Flour silo S-1'),
                    [SHOES, ('HNT', 'Hair net (box of 100)', 'head', 1, '')], ('fire', 'Food plant evacuation', 5)),
    'cosmetics': P(('perfume plant', 'alcohol store'),
                   [('Alcohol drum open in the filling room', 'unsafe_condition', 'other', 'high'),
                    ('Spill tray used under the dispenser', 'safe_act', 'other', 'low'),
                    ('Glass breakage not cleared', 'unsafe_condition', 'housekeeping', 'medium'),
                    ('Mobile phone used in the alcohol store', 'unsafe_act', 'other', 'medium')],
                   ['Flammable alcohol', 'Handling broken glass', 'Allergens and fragrance oils'],
                   [('Operator cut her finger on a broken bottle', 'first_aid', 1, 2, 'Broken glass picked by hand', 'Dustpan and brush at each line'),
                    ('Near miss – alcohol vapour near a heater', 'none', 1, 5, 'Portable heater brought into the filling room', 'Ban portable heaters; ATEX signs'),
                    ('Skin rash from fragrance oil', 'medical', 2, 2, 'Gloves not worn when blending', 'Nitrile gloves for blending')],
                   ('Blending and filling perfumes', 'Blending fragrance oils with alcohol and filling bottles',
                    [('Fire from alcohol vapour', 'Burns, explosion', 3, 5, 'No ignition sources', 'Closed drums and vapour extraction', 1, 4),
                     ('Skin allergy', 'Dermatitis', 3, 2, 'Gloves', 'Nitrile gloves and skin checks', 1, 2),
                     ('Broken glass', 'Cuts', 3, 2, 'Gloves', 'Glass breakage procedure', 1, 2)]),
                   ('Cleaning the blending tank', 'Blending room', 'Tank T-1'),
                   [NITRILE, GLASS], ('fire', 'Plant evacuation – alcohol fire', 4)),
    'feed_mill': P(('feed mill', 'grain store'),
                   [('Dust build-up on the hammer mill', 'unsafe_condition', 'housekeeping', 'high'),
                    ('Silo entry done with a permit', 'safe_act', 'permit', 'low'),
                    ('Bag stacking too high in the store', 'unsafe_condition', 'housekeeping', 'medium'),
                    ('Conveyor guard missing at the tail pulley', 'unsafe_condition', 'guarding', 'high')],
                   ['Dust explosions and housekeeping', 'Silo and confined spaces', 'Conveyor guarding'],
                   [('Bagger strained his back stacking feed bags', 'medical', 2, 2, 'Bags stacked by hand above shoulder height', 'Palletise bags at the bagging line'),
                    ('Near miss – smouldering dust at the hammer mill', 'none', 1, 5, 'Dust not cleaned at the shift end', 'Shift-end dust cleaning and magnet check'),
                    ('Worker\'s sleeve caught on a conveyor', 'first_aid', 1, 4, 'Tail-pulley guard removed', 'Refit the guard; interlock the cover')],
                   ('Grinding and bagging feed', 'Grinding corn, mixing and bagging feed',
                    [('Dust explosion', 'Fatal injury', 2, 5, 'Magnets, extraction', 'Daily dust cleaning and hot-work control', 1, 4),
                     ('Caught in conveyors', 'Amputation', 2, 5, 'Guards', 'Interlocked covers', 1, 4),
                     ('Manual handling of bags', 'Back injury', 3, 2, 'Rollers', 'Palletising', 1, 2)]),
                   ('Replacing the hammer mill screen', 'Mill floor', 'Hammer mill HM-1'),
                   [MASK, EAR, SHOES], ('fire', 'Mill fire evacuation', 6)),
    'chocolate': P(('chocolate factory', 'cold store'),
                   [('Hair net not worn at the moulding line', 'unsafe_act', 'ppe', 'medium'),
                    ('Conche lid closed during mixing', 'safe_act', 'guarding', 'low'),
                    ('Chocolate spill on the floor at the tempering machine', 'unsafe_condition', 'housekeeping', 'medium'),
                    ('Nut allergen sign missing at line 2', 'unsafe_condition', 'other', 'medium')],
                   ['Hot chocolate and burns', 'Allergen control', 'Slips on chocolate spills'],
                   [('Operator burned her hand at the tempering machine', 'first_aid', 1, 2, 'Short gloves used at 45 °C chocolate', 'Long-cuff heat gloves'),
                    ('Near miss – moulding line started during cleaning', 'none', 1, 5, 'Line not locked out', 'Lock-out for cleaning'),
                    ('Packer slipped on chocolate at the line', 'first_aid', 1, 2, 'Spill not cleaned immediately', 'Spill station at each line')],
                   ('Tempering and moulding', 'Tempering, moulding and wrapping bars',
                    [('Burns from hot chocolate', 'Burns', 3, 3, 'Gloves', 'Long-cuff heat gloves', 1, 3),
                     ('Caught in the moulding line', 'Hand injury', 2, 4, 'Guards', 'Lock-out for cleaning', 1, 4),
                     ('Allergen cross-contact', 'Customer harm', 2, 4, 'Separate lines', 'Clean-down check before changeover', 1, 4)]),
                   ('Service of the conche motor', 'Conching room', 'Conche CN-1'),
                   [SHOES, ('HNT', 'Hair net (box of 100)', 'head', 1, '')], ('fire', 'Factory evacuation', 5)),
    'precast': P(('precast yard', 'batching plant'),
                 [('Lifting anchor not checked before the lift', 'unsafe_act', 'tools', 'high'),
                  ('Mould oil stored in a bund', 'safe_act', 'housekeeping', 'low'),
                  ('Worker under a suspended slab', 'unsafe_act', 'tools', 'high'),
                  ('Rebar ends without caps', 'unsafe_condition', 'other', 'medium')],
                 ['Lifting precast elements', 'Cement and skin burns', 'Working near the gantry crane'],
                 [('Worker\'s foot bruised by a slab', 'first_aid', 1, 4, 'Slab lowered without a tag line', 'Tag lines for every lift'),
                  ('Near miss – lifting anchor pulled out', 'none', 2, 5, 'Anchor cast in weak concrete', 'Strength test before demoulding'),
                  ('Cement burn on a worker\'s leg', 'medical', 2, 2, 'Wet concrete inside the boot', 'Long boots and trousers over the boot')],
                 ('Casting and lifting hollow-core slabs', 'Casting, curing, demoulding and stacking slabs',
                  [('Load falls from the crane', 'Fatal injury', 2, 5, 'Crane inspection', 'Anchor check and exclusion zone', 1, 4),
                   ('Cement contact', 'Skin burns', 3, 2, 'Gloves', 'Long boots and wash stations', 1, 2),
                   ('Stack collapse', 'Crush injury', 2, 4, 'Bearers', 'Stack height limit', 1, 4)]),
                 ('Repair of the gantry crane limit switch', 'Casting bed 2', 'Gantry crane GC-1'),
                 [HELMET, SHOES, GLOVE], ('fire', 'Yard evacuation', 6)),
    'steel': P(('fabrication shop', 'blasting and painting yard'),
               [('Gas cylinders not chained at the cutting bay', 'unsafe_condition', 'tools', 'high'),
                ('Welder used the fume extraction arm', 'safe_act', 'ppe', 'low'),
                ('Grinder used without the guard', 'unsafe_act', 'guarding', 'high'),
                ('Steel offcuts in the walkway', 'unsafe_condition', 'housekeeping', 'medium')],
               ['Hot work and fire watch', 'Grinders and cutting discs', 'Overhead crane lifting'],
               [('Spark burned a welder\'s neck', 'first_aid', 1, 2, 'Collar of the welding jacket open', 'Welding jackets with closed collars'),
                ('Near miss – beam slipped from the crane sling', 'none', 2, 5, 'Sling angle too wide', 'Rigging training and sling angle chart'),
                ('Grinder disc broke and cut a fitter\'s hand', 'medical', 2, 4, 'Wrong disc for the grinder speed', 'Disc speed check and guard always on')],
               ('Welding and lifting steel members', 'Cutting, welding and lifting beams with the overhead crane',
                [('Fire from hot work', 'Burns', 3, 4, 'Extinguishers', 'Hot work permit and fire watch', 1, 4),
                 ('Load falls from the crane', 'Fatal injury', 2, 5, 'Crane inspection', 'Rigging checks and exclusion zone', 1, 4),
                 ('Welding fumes', 'Lung damage', 3, 3, 'Ventilation', 'Extraction arms and masks', 1, 3)]),
               ('Repair of the overhead crane brake', 'Fabrication bay 1', 'Overhead crane OHC-1'),
               [HELMET, ('WJK', 'Welding jacket', 'body', 12, 'L, XL'), GLASS], ('fire', 'Shop evacuation – welding fire', 5)),
    'furniture': P(('joinery workshop', 'finishing shop'),
                   [('Wood dust on the floor around the saw', 'unsafe_condition', 'housekeeping', 'medium'),
                    ('Push stick used on the table saw', 'safe_act', 'guarding', 'low'),
                    ('Spray booth filter clogged', 'unsafe_condition', 'other', 'medium'),
                    ('Riving knife missing on the panel saw', 'unsafe_condition', 'guarding', 'high')],
                   ['Woodworking machines', 'Wood dust', 'Spray painting and solvents'],
                   [('Carpenter cut his finger on the panel saw', 'medical', 2, 4, 'Push stick not used for a narrow strip', 'Push sticks at every saw; supervisor check'),
                    ('Near miss – panel kicked back from the saw', 'none', 1, 4, 'Riving knife removed', 'Riving knife check in the daily machine checklist'),
                    ('Sprayer had eye irritation', 'first_aid', 1, 2, 'Respirator not worn for a small job', 'Respirator for any spraying')],
                   ('Panel cutting and edging', 'Cutting MDF, edging and assembling wardrobes',
                    [('Contact with the saw blade', 'Amputation', 3, 5, 'Blade guards', 'Push sticks and riving knives', 1, 4),
                     ('Wood dust', 'Asthma, fire', 3, 3, 'Extraction', 'Daily dust cleaning', 1, 3),
                     ('Solvent vapour in the booth', 'Dizziness, fire', 2, 3, 'Booth extraction', 'Filter change schedule', 1, 3)]),
                   ('Changing the spray booth filters', 'Spray booth', 'Booth SB-1'),
                   [EAR, MASK, GLASS], ('fire', 'Workshop evacuation', 4)),
    'printing': P(('print works', 'paper store'),
                  [('Guillotine used with the guard raised', 'unsafe_act', 'guarding', 'high'),
                   ('Ink containers labelled and closed', 'safe_act', 'other', 'low'),
                   ('Paper reels stored on their sides', 'unsafe_condition', 'housekeeping', 'medium'),
                   ('Solvent rags in an open bin', 'unsafe_condition', 'other', 'medium')],
                  ['Guillotine safety', 'Inks and cleaning solvents', 'Moving paper reels'],
                  [('Operator caught fingers in the press rollers', 'medical', 2, 4, 'Rollers cleaned while running', 'Inch-mode only with the guard closed'),
                   ('Near miss – paper reel rolled off the stand', 'none', 1, 4, 'Reel not chocked', 'Reel chocks at every stand'),
                   ('Skin irritation from cleaning solvent', 'first_aid', 1, 2, 'Gloves not worn', 'Nitrile gloves for press cleaning')],
                  ('Printing and cutting', 'Running the presses, cleaning rollers and cutting cartons',
                   [('Caught in rollers', 'Hand injury', 3, 4, 'Guards', 'Inch mode only for cleaning', 1, 4),
                    ('Guillotine', 'Amputation', 2, 5, 'Two-hand control', 'Daily guard test', 1, 4),
                    ('Solvent fire', 'Burns', 2, 4, 'Metal bins', 'Closed rag bins emptied daily', 1, 4)]),
                  ('Repair of the guillotine light curtain', 'Finishing area', 'Guillotine G-1'),
                  [EAR, NITRILE], ('fire', 'Print works evacuation', 4)),
    'plastics': P(('plastics plant', 'resin store'),
                  [('Hot mould handled without gloves', 'unsafe_act', 'ppe', 'medium'),
                   ('Resin pellets spilled on the floor', 'unsafe_condition', 'housekeeping', 'medium'),
                   ('Mould change done with LOTO', 'safe_act', 'loto', 'low'),
                   ('Injection machine gate interlock taped', 'unsafe_condition', 'guarding', 'high')],
                  ['Hot surfaces and moulds', 'Slips on resin pellets', 'Injection machine guards'],
                  [('Operator burned his hand on a mould', 'first_aid', 1, 2, 'Heat gloves not worn', 'Heat gloves at every machine'),
                   ('Near miss – machine closed with the gate open', 'none', 1, 5, 'Gate interlock taped over', 'Remove the tape; weekly interlock test'),
                   ('Helper slipped on resin pellets', 'first_aid', 1, 2, 'Pellets spilled at the hopper', 'Hopper loading funnel and sweep each hour')],
                  ('Injection moulding', 'Running the machines and changing the moulds',
                   [('Crushed in the mould area', 'Serious injury', 2, 5, 'Gate interlock', 'Weekly interlock test and LOTO for mould change', 1, 4),
                    ('Burns from hot moulds', 'Burns', 3, 3, 'Gloves', 'Heat gloves at every machine', 1, 3),
                    ('Slips on pellets', 'Fracture', 3, 3, 'Sweeping', 'Loading funnels', 1, 3)]),
                  ('Mould change on machine 4', 'Moulding hall', 'Injection machine IM-4'),
                  [SHOES, ('HTG', 'Heat-resistant gloves', 'hand', 6, 'L, XL')], ('fire', 'Plant evacuation', 5)),
    'garage': P(('workshop', 'service centre'),
                [('Car lifted without the lift arms locked', 'unsafe_act', 'tools', 'high'),
                 ('Used oil drained into the tank', 'safe_act', 'other', 'low'),
                 ('Oil spill under bay 2', 'unsafe_condition', 'housekeeping', 'medium'),
                 ('Battery charged next to a grinder', 'unsafe_condition', 'other', 'medium')],
                ['Vehicle lifts', 'Batteries and charging', 'Used oil and spills'],
                [('Mechanic hit his head on the lifted car', 'first_aid', 1, 2, 'Bump cap not worn under the lift', 'Bump caps for work under lifts'),
                 ('Near miss – car slipped on the lift', 'none', 2, 5, 'Lift arms not locked', 'Lift arm check before raising; lift training'),
                 ('Battery acid splash on a technician\'s hand', 'first_aid', 1, 3, 'Battery handled without gloves', 'Acid gloves and goggles at the battery bench')],
                ('Vehicle repair under the lift', 'Lifting cars and working underneath',
                 [('Car falls from the lift', 'Fatal injury', 2, 5, 'Lift inspection', 'Arm lock check and axle stands', 1, 4),
                  ('Slips on oil', 'Fracture', 3, 3, 'Absorbent', 'Drip trays at every bay', 1, 3),
                  ('Battery explosion', 'Burns', 2, 3, 'Ventilated area', 'Charging away from sparks', 1, 3)]),
                ('Annual service of the two-post lift in bay 3', 'Bay 3', 'Two-post lift L-3'),
                [SHOES, GLOVE, ('BMP', 'Bump cap', 'head', 24, '')], ('fire', 'Workshop evacuation', 4)),
    'bodyshop': P(('body shop', 'paint booth'),
                  [('Spray painter not wearing the air-fed mask', 'unsafe_act', 'ppe', 'high'),
                   ('Filler dust swept up with extraction', 'safe_act', 'housekeeping', 'low'),
                   ('Paint tins open on the mixing bench', 'unsafe_condition', 'other', 'medium'),
                   ('Panel straightened without eye protection', 'unsafe_act', 'ppe', 'medium')],
                  ['Isocyanate paints and the spray booth', 'Sanding dust', 'Welding on cars'],
                  [('Painter had breathing irritation after spraying', 'medical', 2, 4, 'Air-fed mask not worn for a small panel', 'Air-fed mask for any 2K spraying'),
                   ('Near miss – fire at the panel welding', 'none', 1, 4, 'Seat not covered with a fire blanket', 'Fire blankets in the welding kit'),
                   ('Technician cut his hand on a damaged panel', 'first_aid', 1, 2, 'Gloves not worn', 'Cut-resistant gloves for panel work')],
                  ('Spray painting and body repair', 'Sanding, priming and spraying in the booth',
                   [('Isocyanate exposure', 'Asthma', 3, 4, 'Booth extraction', 'Air-fed masks and booth checks', 1, 4),
                    ('Fire in the booth', 'Burns', 2, 4, 'Extinguishers', 'Filter change and no hot work in the booth', 1, 4),
                    ('Sanding dust', 'Lung irritation', 3, 2, 'Extraction', 'Dust masks', 1, 2)]),
                  ('Changing the paint booth filters', 'Paint booth', 'Spray booth PB-1'),
                  [MASK, GLASS, COVER], ('fire', 'Body shop evacuation – booth fire', 4)),
    'restaurant': P(('restaurant', 'central kitchen'),
                    [('Fryer oil changed with the fryer off', 'safe_act', 'other', 'low'),
                     ('Knife left in the sink', 'unsafe_condition', 'tools', 'medium'),
                     ('Grease on the kitchen floor', 'unsafe_condition', 'housekeeping', 'medium'),
                     ('Gas valve left on after closing', 'unsafe_act', 'other', 'high')],
                    ['Knife safety', 'Hot oil and burns', 'Gas safety in the kitchen'],
                    [('Cook burned his arm on the fryer', 'first_aid', 1, 3, 'Fryer overfilled', 'Mark the oil fill line'),
                     ('Kitchen helper cut her hand on a knife in the sink', 'medical', 2, 2, 'Knives left in soapy water', 'Knives washed separately'),
                     ('Near miss – gas smell at opening', 'none', 1, 5, 'Valve left open overnight', 'Closing checklist with gas valve sign-off')],
                    ('Cooking in the kitchen', 'Frying, grilling and cleaning',
                     [('Burns from hot oil', 'Burns', 3, 3, 'Gloves', 'Fill line and oil change procedure', 1, 3),
                      ('Gas leak', 'Fire, explosion', 2, 5, 'Gas detector', 'Closing checklist', 1, 4),
                      ('Slips on grease', 'Fracture', 3, 3, 'Mats', 'Degreasing every shift', 1, 3)]),
                    ('Cleaning the kitchen hood duct', 'Kitchen', 'Hood H-1'),
                    [SHOES, ('APR', 'Chef apron', 'body', 6, 'M, L')], ('fire', 'Kitchen fire – restaurant evacuation', 3)),
    'school': P(('campus', 'sports hall'),
                [('Science lab gas tap left open', 'unsafe_condition', 'other', 'high'),
                 ('Teachers on duty at the school gate', 'safe_act', 'driving', 'low'),
                 ('Wet floor at the canteen', 'unsafe_condition', 'housekeeping', 'medium'),
                 ('Playground swing chain worn', 'unsafe_condition', 'tools', 'medium')],
                ['Laboratory safety', 'School bus and traffic', 'Playground supervision'],
                [('Student fell in the playground', 'first_aid', 1, 2, 'Worn surface under the climbing frame', 'Replace the rubber surface'),
                 ('Near miss – car drove into the bus lane', 'none', 1, 4, 'Bus lane not marked', 'Mark the bus lane and add a marshal'),
                 ('Teacher burned her hand in the lab', 'first_aid', 1, 2, 'Hot beaker handled without tongs', 'Tongs at every lab bench')],
                ('Science lab practicals', 'Practical work with chemicals and heat in the lab',
                 [('Chemical splash', 'Eye injury', 3, 3, 'Goggles', 'Goggles for every practical', 1, 3),
                  ('Fire from the Bunsen burner', 'Burns', 2, 3, 'Fire blanket', 'Gas isolation at the teacher bench', 1, 3),
                  ('Broken glass', 'Cuts', 3, 2, 'Glass bin', 'Plastic ware for younger classes', 1, 2)]),
                ('Contractor repairing the sports hall lights', 'Sports hall', 'Scissor lift'),
                [GLASS, ('LAB', 'Lab coat', 'body', 12, 'S, M, L')], ('fire', 'School evacuation drill', 6)),
    'property': P(('residential tower', 'commercial building'),
                  [('Fire exit on level 12 blocked by furniture', 'unsafe_condition', 'housekeeping', 'high'),
                   ('Pool gate kept closed', 'safe_act', 'other', 'low'),
                   ('Roof access door left unlocked', 'unsafe_condition', 'height', 'high'),
                   ('Car park lighting not working', 'unsafe_condition', 'other', 'medium')],
                  ['Tenant fit-out works', 'Roof access control', 'Fire safety in the building'],
                  [('Tenant slipped at the lobby entrance', 'first_aid', 1, 2, 'No mat at the entrance on a rainy day', 'Entrance mats on rainy days'),
                   ('Near miss – child alone at the pool', 'none', 1, 5, 'Pool gate self-closer broken', 'Repair the self-closer and check daily'),
                   ('Technician cut his hand in the plant room', 'first_aid', 1, 2, 'Sharp duct edge', 'Edge protection on the duct')],
                  ('Building operation', 'Plant rooms, roof access and common areas',
                   [('Fall from the roof', 'Fatal injury', 2, 5, 'Parapet', 'Roof access control and permits', 1, 4),
                    ('Drowning at the pool', 'Fatal injury', 2, 5, 'Pool rules', 'Self-closing gate and lifeguard hours', 1, 4),
                    ('Fire in the building', 'Burns, smoke', 2, 4, 'Fire alarm', 'Monthly fire exit checks', 1, 4)]),
                  ('Contractor servicing the roof water tanks', 'Roof', 'Water tank WT-1'),
                  [SHOES, VEST], ('fire', 'Tower evacuation drill', 10)),
    'hvac': P(('client sites', 'service workshop'),
              [('Refrigerant cylinder not secured in the van', 'unsafe_condition', 'driving', 'medium'),
               ('Technician isolated the AC unit before opening it', 'safe_act', 'loto', 'low'),
               ('Ladder used on a rooftop without tie-off', 'unsafe_act', 'height', 'high'),
               ('Condensate water on the plant-room floor', 'unsafe_condition', 'housekeeping', 'low')],
              ['Refrigerant handling', 'Rooftop work and fall protection', 'Electrical isolation of AC units'],
              [('Technician burned his hand on a compressor line', 'first_aid', 1, 2, 'Line touched right after the unit stopped', 'Wait for cooling and use heat gloves'),
               ('Near miss – fall at a rooftop AC unit', 'none', 1, 5, 'No guard rail near the unit', 'Fall arrest anchor on client roofs before work'),
               ('Frostbite from a refrigerant release', 'medical', 2, 3, 'Hose disconnected under pressure', 'Recover refrigerant first; cryogenic gloves')],
              ('AC maintenance on client roofs', 'Servicing rooftop and split AC units',
               [('Fall from the roof', 'Fatal injury', 2, 5, 'Harness', 'Anchor points and rescue plan', 1, 4),
                ('Electric shock', 'Electrocution', 2, 5, 'Isolation', 'Lock-out and test before touch', 1, 4),
                ('Refrigerant burns', 'Frostbite', 3, 3, 'Gloves', 'Cryogenic gloves and recovery machine', 1, 3)]),
              ('Replacing a compressor on the rooftop package unit', 'Client roof, Tower B', 'Package unit PU-2'),
              [GLOVE, GLASS, HARNESS], ('fire', 'Workshop evacuation', 4)),
    'fire': P(('client sites', 'service workshop'),
              [('Fire pump room door blocked', 'unsafe_condition', 'housekeeping', 'medium'),
               ('Alarm system put on test before work', 'safe_act', 'permit', 'low'),
               ('Extinguisher cylinders stacked loose in the van', 'unsafe_condition', 'driving', 'medium'),
               ('Ladder used at a high ceiling without a spotter', 'unsafe_act', 'height', 'medium')],
              ['Isolating fire systems safely', 'Pressurised cylinders', 'Ladder work at detectors'],
              [('Technician hurt his back lifting an extinguisher crate', 'first_aid', 1, 2, 'Crate lifted by one person', 'Two-person lift or trolley'),
               ('Near miss – sprinkler line drained without notice', 'none', 1, 3, 'Client not told of the isolation', 'Isolation notice to the client before work'),
               ('Cylinder valve hit a technician\'s hand', 'first_aid', 1, 3, 'Cylinder not secured during refill', 'Cylinder rack at the refill station')],
              ('Fire system maintenance', 'Testing alarms, sprinklers and refilling extinguishers',
               [('Building left unprotected', 'Fire spread', 2, 5, 'Fire watch', 'Isolation permit and client notice', 1, 4),
                ('Pressurised cylinder release', 'Injury', 2, 4, 'Valve guards', 'Cylinder racks', 1, 4),
                ('Fall from a ladder', 'Fracture', 3, 3, 'Ladders checked', 'Podium steps for high ceilings', 1, 3)]),
              ('Isolating the sprinkler zone for valve replacement', 'Client building, level 2', 'Zone valve ZV-2'),
              [GLOVE, VEST], ('fire', 'Workshop evacuation', 4)),
    'low_current': P(('client sites', 'office and store'),
                     [('Cable left across the corridor during installation', 'unsafe_condition', 'housekeeping', 'medium'),
                      ('Technician used the podium for ceiling cameras', 'safe_act', 'height', 'low'),
                      ('Server rack door left open', 'unsafe_condition', 'other', 'low'),
                      ('Drilling without checking for hidden cables', 'unsafe_act', 'tools', 'medium')],
                     ['Ladder and podium work', 'Drilling and hidden services', 'Working in occupied buildings'],
                     [('Technician fell from a step ladder', 'medical', 2, 3, 'Ladder used on an uneven floor', 'Podium steps for ceiling work'),
                      ('Near miss – drill hit a live cable', 'none', 1, 5, 'Wall not scanned before drilling', 'Cable detector in every tool kit'),
                      ('Visitor tripped over a cable', 'first_aid', 1, 2, 'Cable not covered', 'Cable covers in occupied areas')],
                     ('Camera and network installation', 'Running cables and fixing cameras in ceilings',
                      [('Fall from height', 'Fracture', 3, 3, 'Ladders', 'Podium steps', 1, 3),
                       ('Drilling into live cables', 'Electric shock', 2, 4, 'Drawings', 'Cable detector', 1, 4),
                       ('Trips for occupants', 'Injury', 3, 2, 'Signs', 'Cable covers', 1, 2)]),
                     ('Installing cameras in the car park ceiling', 'Client car park B1', 'Scissor lift'),
                     [SHOES, GLASS], ('fire', 'Office evacuation', 4)),
    'lift': P(('client buildings', 'service workshop'),
              [('Lift pit entered without the stop switch', 'unsafe_act', 'loto', 'high'),
               ('Barrier placed at the landing door', 'safe_act', 'height', 'low'),
               ('Oil leak in the machine room', 'unsafe_condition', 'housekeeping', 'medium'),
               ('Machine room used as a store', 'unsafe_condition', 'housekeeping', 'medium')],
              ['Lift pit and car-top safety', 'Landing door barriers', 'Lock-out of the lift controller'],
              [('Technician pinched his finger at the car door', 'first_aid', 1, 3, 'Door operated during adjustment', 'Inspection mode for all door work'),
               ('Near miss – lift moved while the technician was on top', 'none', 2, 5, 'Car-top stop switch not used', 'Stop switch check before every car-top entry'),
               ('Slip on oil in the machine room', 'first_aid', 1, 2, 'Gearbox leak', 'Drip tray and leak repair')],
              ('Lift maintenance', 'Car-top, pit and machine-room work',
               [('Lift moves unexpectedly', 'Fatal injury', 2, 5, 'Stop switches', 'Lock-out of the controller', 1, 4),
                ('Fall into the shaft', 'Fatal injury', 2, 5, 'Barriers', 'Landing door barriers', 1, 4),
                ('Caught by doors', 'Hand injury', 3, 2, 'Inspection mode', 'Door work in inspection mode', 1, 2)]),
              ('Replacing the lift door rollers', 'Client tower, lift 2', 'Passenger lift L-2'),
              [HELMET, HARNESS], ('confined_space', 'Rescue from the lift pit drill', 10)),
    'medical_eq': P(('client hospitals', 'service lab'),
                    [('Equipment returned without decontamination tag', 'unsafe_condition', 'other', 'medium'),
                     ('Engineer wore gloves when opening an analyser', 'safe_act', 'ppe', 'low'),
                     ('X-ray room entered while the warning light was on', 'unsafe_act', 'other', 'high'),
                     ('Spare parts on the lab floor', 'unsafe_condition', 'housekeeping', 'low')],
                    ['Decontamination of returned equipment', 'Radiation safety at X-ray rooms', 'Electrical safety testing'],
                    [('Engineer cut his finger on an analyser part', 'first_aid', 1, 2, 'Sharp edge in the sample area', 'Cut-resistant gloves for analyser work'),
                     ('Near miss – infusion pump returned with blood residue', 'none', 1, 4, 'Ward did not decontaminate', 'Decontamination tag required at pick-up'),
                     ('Minor shock during a safety test', 'medical', 2, 4, 'Test lead damaged', 'Test lead check before each test')],
                    ('Servicing medical equipment', 'Repairs at hospitals and in the service lab',
                     [('Infection from contaminated equipment', 'Illness', 2, 4, 'Gloves', 'Decontamination certificate', 1, 4),
                      ('Electric shock', 'Electrocution', 2, 4, 'Isolation', 'Calibrated testers', 1, 4),
                      ('Radiation exposure', 'Radiation dose', 1, 5, 'Warning lights', 'Dosimeter and room access control', 1, 4)]),
                    ('Service of the CT scanner cooling unit', 'Client hospital, radiology', 'CT chiller'),
                    [NITRILE, GLASS], ('fire', 'Service lab evacuation', 3)),
    'machinery': P(('client plants', 'service workshop'),
                   [('Machine opened without lock-out', 'unsafe_act', 'loto', 'high'),
                    ('Lifting gear inspected before use', 'safe_act', 'tools', 'low'),
                    ('Hydraulic hose under pressure disconnected', 'unsafe_act', 'tools', 'high'),
                    ('Oily rags in the van', 'unsafe_condition', 'housekeeping', 'low')],
                   ['Lock-out at client plants', 'Hydraulic pressure', 'Lifting machine parts'],
                   [('Fitter hurt his hand changing a gearbox seal', 'first_aid', 1, 3, 'Shaft rotated during the job', 'Lock-out and shaft lock'),
                    ('Near miss – hydraulic oil jet from a hose', 'none', 1, 4, 'Pressure not released', 'Pressure release step in the job card'),
                    ('Back strain lifting a motor', 'medical', 2, 2, 'Motor lifted without a hoist', 'Chain block in the service van')],
                   ('Machine repair at client plants', 'Repair of gearboxes, hydraulics and motors',
                    [('Unexpected start-up', 'Amputation', 2, 5, 'Client isolation', 'Personal lock on every isolation', 1, 4),
                     ('Hydraulic injection', 'Serious injury', 2, 4, 'Gloves', 'Pressure release and gauge check', 1, 4),
                     ('Lifting parts', 'Back injury', 3, 2, 'Hoists', 'Chain block in every van', 1, 2)]),
                   ('Overhaul of the client conveyor gearbox', 'Client plant, line 2', 'Gearbox GB-2'),
                   [SHOES, GLOVE, GLASS], ('fire', 'Workshop evacuation', 4)),
    'solar': P(('client rooftops', 'warehouse'),
               [('Panels stacked against the parapet', 'unsafe_condition', 'height', 'medium'),
                ('Installer clipped on at the roof edge', 'safe_act', 'height', 'low'),
                ('DC cables left unconnected in the sun', 'unsafe_condition', 'loto', 'medium'),
                ('Work in the afternoon heat without breaks', 'unsafe_act', 'other', 'medium')],
               ['Roof work and fall protection', 'DC electricity from panels', 'Heat stress on roofs'],
               [('Installer had heat exhaustion on a roof', 'medical', 2, 3, 'Work continued in the afternoon heat', 'Roof work before 11:00 in summer'),
                ('Near miss – panel blown by the wind', 'none', 1, 4, 'Panels not tied down', 'Tie down panels on the roof'),
                ('Minor DC shock at a connector', 'first_aid', 1, 4, 'Panel not covered during connection', 'Cover panels before connecting strings')],
               ('Installing panels on a roof', 'Lifting panels, fixing rails and connecting strings',
                [('Fall from the roof', 'Fatal injury', 2, 5, 'Harnesses', 'Edge protection and anchors', 1, 4),
                 ('DC shock or arc', 'Burns', 2, 4, 'Insulated tools', 'Covered panels and isolation', 1, 4),
                 ('Heat stress', 'Heat stroke', 3, 3, 'Water', 'Morning-only roof work in summer', 1, 3)]),
               ('Connecting the inverter on the client roof', 'Client warehouse roof', 'Inverter INV-1'),
               [HELMET, HARNESS, GLOVE], ('fire', 'Warehouse evacuation', 4)),
    'cleaning': P(('client buildings', 'supplies store'),
                  [('Chemical decanted into a water bottle', 'unsafe_act', 'other', 'high'),
                   ('Wet floor signs placed correctly', 'safe_act', 'housekeeping', 'low'),
                   ('Cleaner used a chair to reach a high window', 'unsafe_act', 'height', 'medium'),
                   ('Two chemicals mixed in a bucket', 'unsafe_act', 'other', 'high')],
                  ['Mixing chemicals – never', 'Wet floor signs', 'Safe reaching and ladders'],
                  [('Cleaner\'s eyes irritated by a chemical', 'first_aid', 1, 3, 'Chemical sprayed without goggles', 'Goggles with every spray chemical'),
                   ('Near miss – bleach and acid cleaner mixed', 'none', 1, 4, 'No training on chemical mixing', 'Chemical training and coloured bottles'),
                   ('Cleaner slipped on a wet floor', 'first_aid', 1, 2, 'Sign not placed', 'Sign before mopping, always')],
                  ('Cleaning in client buildings', 'Floor cleaning, washrooms and windows',
                   [('Chemical splash or mixing', 'Burns, fumes', 3, 3, 'Labels', 'Dosing units and training', 1, 3),
                    ('Slips', 'Fracture', 3, 3, 'Signs', 'Cleaning outside busy hours', 1, 3),
                    ('Working at height', 'Fall', 2, 3, 'Step ladders', 'Extension poles for windows', 1, 3)]),
                  ('Façade glass cleaning with the rope team', 'Client tower, east façade', 'Rope access kit'),
                  [NITRILE, GLASS], ('fire', 'Store evacuation', 3)),
    'pest': P(('client premises', 'chemical store'),
              [('Pesticide stored in the van cabin', 'unsafe_condition', 'driving', 'high'),
               ('Technician wore the respirator when fogging', 'safe_act', 'ppe', 'low'),
               ('Bait station left open in a school', 'unsafe_condition', 'other', 'high'),
               ('Mixing done without gloves', 'unsafe_act', 'ppe', 'medium')],
              ['Pesticide handling and storage', 'Fogging and respirators', 'Treating sites with children and food'],
              [('Technician felt dizzy after fogging', 'medical', 2, 3, 'Respirator cartridge expired', 'Cartridge change dates on every mask'),
               ('Near miss – bait reachable by children', 'none', 1, 5, 'Bait station not locked', 'Locked bait stations only'),
               ('Splash of pesticide on the skin', 'first_aid', 1, 2, 'Gloves not worn when mixing', 'Gloves and apron for mixing')],
              ('Pest control treatment', 'Mixing, spraying and fogging at client premises',
               [('Pesticide exposure', 'Poisoning', 3, 4, 'Respirators', 'Cartridge change and mixing station', 1, 4),
                ('Exposure of occupants', 'Poisoning', 2, 4, 'Notices', 'Re-entry times and locked stations', 1, 4),
                ('Spills in the van', 'Exposure, pollution', 2, 3, 'Spill kit', 'Locked chemical box in the van', 1, 3)]),
              ('Fumigation of the client warehouse', 'Client warehouse', 'Fogging machine'),
              [('RSP', 'Half-mask respirator with cartridges', 'respiratory', 6, ''), NITRILE], ('chemical_spill', 'Pesticide spill drill', 5)),
    'telecom': P(('tower sites', 'equipment store'),
                 [('Climber without a second lanyard', 'unsafe_act', 'height', 'high'),
                  ('Rescue kit at the tower base', 'safe_act', 'height', 'low'),
                  ('RF warning sign missing at the antenna', 'unsafe_condition', 'other', 'medium'),
                  ('Generator fuel stored near the shelter', 'unsafe_condition', 'other', 'medium')],
                 ['Tower climbing', 'RF exposure', 'Working alone at remote sites'],
                 [('Rigger dropped a spanner from the tower', 'none', 1, 4, 'Tools not tethered', 'Tool lanyards for all tower work'),
                  ('Climber had heat exhaustion', 'medical', 2, 3, 'Climb in the afternoon heat', 'Climbs before 11:00 in summer'),
                  ('Technician cut his hand on a cabinet door', 'first_aid', 1, 2, 'Sharp cabinet edge', 'Edge guard on the cabinet')],
                 ('Tower climbing and antenna work', 'Climbing the tower and replacing antennas',
                  [('Fall from the tower', 'Fatal injury', 2, 5, 'Twin lanyards', 'Rescue kit and trained rescuer at the base', 1, 4),
                   ('Dropped objects', 'Head injury', 3, 4, 'Exclusion zone', 'Tool lanyards', 1, 4),
                   ('RF exposure', 'Burns', 2, 3, 'RF signs', 'Antenna shut-down with the operator', 1, 3)]),
                 ('Replacing an antenna on tower site 14', 'Tower site 14', 'Antenna sector 2'),
                 [HELMET, HARNESS], ('height_rescue', 'Tower rescue drill', 15)),
    'kitchen_eq': P(('client kitchens', 'service workshop'),
                    [('Gas appliance repaired without closing the valve', 'unsafe_act', 'loto', 'high'),
                     ('Hood filters degreased', 'safe_act', 'housekeeping', 'low'),
                     ('Hot oil in the fryer during service', 'unsafe_condition', 'other', 'medium'),
                     ('Greasy floor behind the cooking line', 'unsafe_condition', 'housekeeping', 'medium')],
                    ['Gas isolation', 'Working in hot kitchens', 'Hood and duct cleaning'],
                    [('Engineer burned his hand on a griddle', 'first_aid', 1, 2, 'Griddle not cooled before work', 'Service only after cool-down'),
                     ('Near miss – gas smell after reconnecting a range', 'none', 1, 5, 'Joint not leak-tested', 'Leak test after every gas reconnection'),
                     ('Slip on grease behind the line', 'first_aid', 1, 2, 'Floor not degreased', 'Ask the kitchen to degrease before work')],
                    ('Servicing kitchen equipment', 'Gas ranges, fryers and hoods in client kitchens',
                     [('Gas leak', 'Fire, explosion', 2, 5, 'Gas detectors', 'Leak test after every job', 1, 4),
                      ('Burns', 'Burns', 3, 3, 'Gloves', 'Cool-down before service', 1, 3),
                      ('Slips on grease', 'Fracture', 3, 3, 'Boots', 'Degreasing before work', 1, 3)]),
                    ('Hood duct cleaning at the client restaurant', 'Client kitchen', 'Exhaust hood duct'),
                    [SHOES, GLOVE], ('fire', 'Workshop evacuation', 4)),
    'water': P(('client plants', 'chemical store'),
               [('Chlorine drum without a spill tray', 'unsafe_condition', 'other', 'high'),
                ('Technician wore goggles at dosing', 'safe_act', 'ppe', 'low'),
                ('Tank hatch left open', 'unsafe_condition', 'height', 'high'),
                ('Pump guard loose', 'unsafe_condition', 'guarding', 'medium')],
               ['Chlorine and dosing chemicals', 'Confined spaces – tanks', 'Electrical safety at pumps'],
               [('Chlorine splash on a technician\'s arm', 'first_aid', 1, 3, 'Dosing line disconnected under pressure', 'Release pressure before disconnecting'),
                ('Near miss – entry to a tank without a gas test', 'none', 1, 5, 'Confined space rules not followed', 'Confined space permit and gas test always'),
                ('Back strain moving a chemical drum', 'medical', 2, 2, 'Drum moved by hand', 'Drum trolley in the store')],
               ('Water treatment service', 'Dosing, filter change and tank cleaning',
                [('Chemical exposure', 'Burns, gassing', 3, 4, 'Goggles, gloves', 'Face shield and pressure release', 1, 4),
                 ('Confined space', 'Asphyxiation', 2, 5, 'Gas test', 'Permit, standby person and rescue kit', 1, 4),
                 ('Electric shock at pumps', 'Electrocution', 2, 4, 'Isolation', 'Lock-out', 1, 4)]),
               ('Filter media change at the client RO plant', 'Client RO plant', 'Multimedia filter F-2'),
               [GLASS, NITRILE], ('chemical_spill', 'Chlorine leak drill', 5)),
    'pool': P(('client villas and pools', 'nursery yard'),
              [('Pool chemicals stored next to fertiliser', 'unsafe_condition', 'other', 'high'),
               ('Gardener wore ear defenders with the blower', 'safe_act', 'ppe', 'low'),
               ('Mower used without the grass box guard', 'unsafe_act', 'guarding', 'medium'),
               ('Work in midday heat without a break', 'unsafe_act', 'other', 'medium')],
              ['Pool chemicals', 'Mowers and hedge trimmers', 'Heat stress outdoors'],
              [('Gardener cut his hand with a hedge trimmer', 'medical', 2, 3, 'Branch cleared with the trimmer running', 'Stop the trimmer before clearing'),
               ('Near miss – pool chemicals mixed in the store', 'none', 1, 5, 'Acid and chlorine stored together', 'Separate cabinets for acid and chlorine'),
               ('Gardener had heat exhaustion', 'first_aid', 1, 3, 'Midday work in summer', 'No outdoor work 12:30–15:00 in summer')],
              ('Pool and garden maintenance', 'Dosing pools, mowing and trimming',
               [('Chemical reaction', 'Toxic gas', 2, 4, 'Labels', 'Separate storage', 1, 4),
                ('Cuts from tools', 'Hand injury', 3, 3, 'Gloves', 'Stop-before-clearing rule', 1, 3),
                ('Heat stress', 'Heat stroke', 3, 3, 'Water', 'Midday break in summer', 1, 3)]),
              ('Repair of the pool pump at the client villa', 'Client villa pool room', 'Pool pump PP-1'),
              [EAR, GLASS, GLOVE], ('chemical_spill', 'Pool chemical spill drill', 5)),
}

OF = {
    'CON': 'construction', ('CON', 'fitout'): 'fitout', ('CON', 'mep'): 'mep', 'FM': 'facilities', 'PM': 'property', ('PM', 'developer'): 'construction',
    'OG': 'oilgas', 'RET': 'shop', ('RET', 'supermarket'): 'supermarket', ('RET', 'pharmacy'): 'pharmacy', 'HC': 'clinic', ('HC', 'pharmacy'): 'pharmacy',
    'MFG': 'factory', ('MFG', 'assembly'): 'assembly', ('MFG', 'process'): 'chemical', ('MFG', 'food'): 'food_plant', ('MFG', 'cosmetics'): 'cosmetics',
    ('MFG', 'feed'): 'feed_mill', ('MFG', 'chocolate'): 'chocolate', ('MFG', 'precast'): 'precast', ('MFG', 'steel'): 'steel',
    ('MFG', 'furniture'): 'furniture', ('MFG', 'printing'): 'printing', ('MFG', 'plastics'): 'plastics',
    'FIN': 'office', 'EDU': 'school', 'IT': 'office', 'AUT': 'garage', ('AUT', 'body'): 'bodyshop', 'FNB': 'restaurant',
    'TRD': 'warehouse', ('TRD', 'food'): 'cold_store', ('TRD', 'medical'): 'medical_store', ('TRD', 'building'): 'yard',
    'SRV': 'office', ('SRV', 'IT'): 'office', ('SRV', 'FM'): 'facilities', ('SRV', 'HVAC'): 'hvac', ('SRV', 'MEP'): 'mep', ('SRV', 'FIRE'): 'fire',
    ('SRV', 'CCTV'): 'low_current', ('SRV', 'LIFT'): 'lift', ('SRV', 'MEDEQ'): 'medical_eq', ('SRV', 'INDM'): 'machinery', ('SRV', 'SOLAR'): 'solar',
    ('SRV', 'CLEAN'): 'cleaning', ('SRV', 'PEST'): 'pest', ('SRV', 'TEL'): 'telecom', ('SRV', 'KITCH'): 'kitchen_eq', ('SRV', 'WATER'): 'water',
    ('SRV', 'POOL'): 'pool', ('SRV', 'FITOUT'): 'fitout',
}


def key_of(ind, sub=''):
    return OF.get((ind, sub)) or OF.get(ind) or 'office'


def hse(ind, sub=''):
    return PROFILE[key_of(ind, sub)]


def sites(ind, sub, cities, projects=None):
    """The HSE sites (also the Maintenance locations): a contractor's projects, else the type of place in the company's own cities.
    The first project becomes the Job Costing job, which makes its own linked HSE site – so the contractor's sites are the other two."""
    if ind == 'CON' and projects and len(projects) >= 3:
        return list(projects[1:3])
    w = hse(ind, sub)['site']
    cs = list(cities or [])[:2] or ['Head office']
    out = [f'{cs[0]} {w[0]}']
    if len(cs) > 1:
        out.append(f'{cs[1]} {w[1]}')
    return out


# ---------------------------------------------------------------------------------------------- the demo rows
def _form(code):
    """questions of a form of the general HSE pack (every company has it): the workplace inspection, the general permit checklist"""
    from ZeoHSE.packs import _form_def
    return (_form_def(code) or {}).get('questions') or []


def add(B, ind, sub, code, T, rows, heads, gm, mon, big, br, today, with_logins=True):
    """HSE sheets of a demo company. Past months are complete (observations closed, incidents investigated, actioned, verified
    and closed, inspection findings fixed); the current month stays open, as in a real company. The work permit is for today:
    a permit can only be issued while it is valid, so it is the one record not back-dated."""
    import datetime
    from .demo_data import _q, emp, branch, managers, A, MA
    H = hse(ind, sub)
    WORKER = 'Field and site staff'

    def d(y, m, day, last=28):
        return datetime.date(y, m, min(day, last, 28)).isoformat()

    def month(y, m):
        return f'{y}-{m:02d}'

    hse_off = next((r['code'] for r in rows if 'HSE' in r['dept'] or 'QHSE' in r['dept']), heads[0] if heads else gm)
    boss = next((h for h in heads if h not in (gm, hse_off)), gm)          # site / area manager: owns the actions
    crew = [r['code'] for r in rows if r.get('cat') == WORKER and r['code'] not in (gm, hse_off)] or \
           [r['code'] for r in rows if r['code'] not in (gm, hse_off)] or [gm]
    receiver = crew[0]
    sites = T['sites']
    y0, m0, l0 = mon[0]
    first = d(y0, m0, 1)
    ind_ = _q('ZeoHSE.CompetencyType', code='IND')
    cur = month(*mon[-1][:2])

    # ---- setup: sites, assembly point, inductions, PPE stock (dated on the first day of the demo)
    st = []
    for k, s in enumerate(sites):
        st.append({'@ref': f'SITE{k}', '@endpoint': '/zeo-hse/api/masters/sites/',
                   '@body': {'code': f'{code}-S{k + 1}', 'name': s, 'branch': branch(list(br)[k % len(br)]), 'manager': emp(boss),
                             'risk_class': 'high' if ind in ('OG', 'CON') or key_of(ind, sub) in ('steel', 'precast', 'chemical', 'feed_mill', 'telecom', 'lift') else 'medium'}})
    st.append({'@ref': 'AP0', '@endpoint': '/zeo-hse/api/r/assembly-points/',
               '@body': {'site': '{ref:SITE0}', 'name': 'Assembly point A – main gate', 'location': 'Outside the main entrance, by the car park',
                         'capacity': 60, 'warden': emp(hse_off), 'is_active': True}})
    for c in dict.fromkeys([receiver] + crew[:3] + [boss]):
        st.append({'@endpoint': '/zeo-hse/api/r/competencies/', '@body': {
            'employee': emp(c), 'ctype': ind_, 'issued_on': first, 'expires_on': d(y0 + 2, m0, 1), 'provider': 'In-house HSE induction',
            'certificate_no': f'IND-{c}', 'assessed_competent': True}})
    for k, (sfx, nm, cat, life, sizes) in enumerate(H['ppe']):
        st.append({'@ref': f'PPE{k}', '@endpoint': '/zeo-hse/api/r/ppe-items/', '@body': {
            'code': f'{code}-{sfx}', 'name': nm, 'category': cat, 'sizes': sizes, 'life_months': life, 'reusable': False,
            'stock': 150, 'min_stock': 20, 'supplier': 'Safety Supplies Trading', 'is_active': True}})
    B.nsheet('HSE – setup', 'action', '', 'setup', A, st, 'HSE › Sites, assembly point, inductions and PPE stock', 'HSE', 'HSE')

    # ---- first month: the task risk assessment (approved), the emergency plan (in force), PPE issued and acknowledged
    title, activity, lines = H['ra']
    plan = [{'@month': month(y0, m0), '@ref': 'RA1', '@date': d(y0, m0, 3), '@endpoint': '/zeo-hse/api/risks/', '@body': {
                'title': title, 'kind': 'tra', 'site': '{ref:SITE0}', 'activity': activity, 'team': 'HSE officer, supervisor and two workers',
                'owner': emp(boss),
                'lines': [{'step': activity.split(',')[0], 'hazard': h, 'consequence': c, 'likelihood': l, 'severity': sv, 'existing_controls': ec,
                           'additional_controls': ac, 'residual_likelihood': rl, 'residual_severity': rs, 'action_owner': emp(boss)}
                          for (h, c, l, sv, ec, ac, rl, rs) in lines]}},
            {'@month': month(y0, m0), '@date': d(y0, m0, 3), '@endpoint': '/zeo-hse/api/risks/{ref:RA1}/submit/', '@body': {}},
            {'@month': month(y0, m0), '@date': d(y0, m0, 4), '@endpoint': '/zeo-hse/api/risks/{ref:RA1}/approve/', '@body': {'note': 'Controls agreed (demo).'}}]
    scen, dtitle, target = H['drill']
    plan += [{'@month': month(y0, m0), '@ref': 'EP1', '@date': d(y0, m0, 5), '@endpoint': '/zeo-hse/api/r/emergency-plans/', '@body': {
                 'title': f'{dtitle.split(" –")[0]} plan', 'scenario': scen, 'site': '{ref:SITE0}', 'alarm': 'Break-glass call points and the fire alarm bells',
                 'procedure': '1. Raise the alarm and call the emergency number.\n2. Stop work and make machines and processes safe.\n'
                              '3. Leave by the nearest exit – do not use lifts.\n4. Go to the assembly point; wardens take the head count.\n'
                              '5. Meet the emergency services and give them the head count.',
                 'assembly_points': ['{ref:AP0}'], 'external_contacts': 'Civil defence 997, ambulance 998, police 999', 'owner': emp(hse_off)}},
             {'@month': month(y0, m0), '@date': d(y0, m0, 6), '@endpoint': '/zeo-hse/api/r/emergency-plans/{ref:EP1}/do/approve/', '@body': {}}]
    cities = list(br.values())

    def site_of(c):   # the site of the employee's own branch (HSE records are seen by branch), else none (seen by every branch)
        b = next((r.get('branch') for r in rows if r['code'] == c), None)
        k = cities.index(b) if b in cities else -1
        return {'site': '{ref:SITE' + str(k) + '}'} if 0 <= k < len(sites) else {}

    logins = set(managers(rows)) if with_logins else set()   # only employees with a login acknowledge in Self service; the others' stay open (v1.106.9 sample data makes no logins)
    for j, c in enumerate(list(dict.fromkeys(crew[:3] + [boss]))):
        for k in range(len(H['ppe'])):
            ref = f'PI{j}{k}'
            plan.append({'@month': month(y0, m0), '@ref': ref, '@date': d(y0, m0, 2), '@endpoint': '/zeo-hse/api/r/ppe-issues/', '@body': {
                'item': '{ref:PPE' + str(k) + '}', 'employee': emp(c), **site_of(c), 'size': (H['ppe'][k][4].split(', ') or [''])[min(1, len(H['ppe'][k][4].split(', ')) - 1)],
                'qty': 1, 'issued_on': d(y0, m0, 2)}})
            if c in logins:
                plan.append({'@month': month(y0, m0), '@date': d(y0, m0, 2), '@as': c, '@endpoint': '/zeo-hse/api/r/ppe-issues/{ref:' + ref + '}/do/ack/', '@body': {}})
    B.nsheet('HSE – risk, plan and PPE', 'action', '', 'monthly', MA, plan, 'HSE › Risk assessment approved, emergency plan in force, PPE issued',
             'HSE', 'HSE')

    # ---- every month: observations, a toolbox talk, the workplace inspection, incidents with their investigation
    ins_q = _form('INS-WORKPLACE')
    ob, tb, ins, inc = [], [], [], []
    n_ob = 2 if big else 1
    n_inc = 0
    for k, (y, m, last) in enumerate(mon):
        mo, past = month(y, m), month(y, m) != cur
        for t in range(n_ob):
            txt, kind, cat, risk = H['obs'][(k * n_ob + t) % len(H['obs'])]
            ref = f'OB{k}{t}'
            ob.append({'@month': mo, '@ref': ref, '@date': d(y, m, 4 + t * 10, last), '@as': hse_off, '@endpoint': '/zeo-hse/api/observations/', '@body': {
                'description': txt, 'kind': kind, 'category': cat, 'observed_risk': risk, 'site': '{ref:SITE' + str(t % len(sites)) + '}',
                'immediate_action': '' if kind == 'safe_act' else 'Stopped the work and told the supervisor.'}})
            if past:
                ob.append({'@month': mo, '@date': d(y, m, 6 + t * 10, last), '@method': 'PATCH', '@endpoint': '/zeo-hse/api/observations/{ref:' + ref + '}/',
                           '@body': {'status': 'closed'}})
        tb.append({'@month': mo, '@date': d(y, m, 2, last), '@as': hse_off, '@endpoint': '/zeo-hse/api/toolbox/', '@body': {
            'topic': H['tbt'][k % len(H['tbt'])], 'site': '{ref:SITE0}', 'date': d(y, m, 2, last), 'attendee_count': 8 + 4 * (k % 3),
            'key_points': 'Talk given to the morning shift; questions answered (demo).'}})
        # the workplace inspection: every other month one item is not compliant → an action, fixed and verified in a past month
        ref = f'INS{k}'
        bad = ins_q[(k * 3) % len(ins_q)]['key'] if (ins_q and k % 2 == 1) else None
        ins.append({'@month': mo, '@ref': ref, '@date': d(y, m, 8, last), '@endpoint': '/zeo-hse/api/inspections/', '@body': {
            'template': _q('ZeoHSE.FormTemplate', code='INS-WORKPLACE'), 'site': '{ref:SITE0}', 'subject': f'Monthly inspection – {sites[0]}',
            'inspector': emp(hse_off), 'date': d(y, m, 8, last)}})
        ins.append({'@month': mo, '@date': d(y, m, 8, last), '@method': 'PATCH', '@endpoint': '/zeo-hse/api/inspections/{ref:' + ref + '}/', '@body': {
            'answers': {q['key']: {'value': 'no' if q['key'] == bad else 'yes', 'note': 'Found during the round (demo).' if q['key'] == bad else ''}
                        for q in ins_q}, 'complete': True}})
        if bad and past:
            act = '{q:ZeoHSE.Action?source=inspection&source_id={ref:' + ref + '}}'
            ins += [{'@month': mo, '@date': d(y, m, 9, last), '@endpoint': '/zeo-hse/api/actions/' + act + '/start/', '@body': {}},
                    {'@month': mo, '@date': d(y, m, 11, last), '@endpoint': '/zeo-hse/api/actions/' + act + '/done/', '@body': {'evidence': 'Put right and photographed (demo).'}},
                    {'@month': mo, '@date': d(y, m, 12, last), '@endpoint': '/zeo-hse/api/actions/' + act + '/verify/', '@body': {'effective': True, 'note': 'Checked on site.'}}]
        # incidents: reported, classified, investigated, a corrective action done and verified, closure approved (this month's stay open)
        if k % 2 == 0 or big:
            ttl, treat, sev, pot, cause, fix = H['inc'][n_inc % len(H['inc'])]
            n_inc += 1
            ref, day = f'INC{k}', 15
            occ = f'{d(y, m, day, last)}T10:30:00'
            who = crew[(k + 1) % len(crew)]
            inc.append({'@month': mo, '@ref': ref, '@date': d(y, m, day, last), '@endpoint': '/zeo-hse/api/incidents/', '@body': {
                'title': ttl, 'description': f'{ttl}. Area made safe and the supervisor informed (demo).', 'occurred_at': occ, 'site': '{ref:SITE0}',
                'treatment': treat, 'potential_severity': pot, 'actual_severity': sev,
                **({} if treat == 'none' else {'injured_employee': emp(who)})}})
            inc.append({'@month': mo, '@date': d(y, m, day, last), '@endpoint': '/zeo-hse/api/incidents/{ref:' + ref + '}/classify/', '@body': {
                'actual_severity': sev, 'potential_severity': pot, 'treatment': treat, 'investigator': emp(hse_off)}})
            inc.append({'@month': mo, '@date': d(y, m, day + 1, last), '@method': 'PATCH', '@endpoint': '/zeo-hse/api/incidents/{ref:' + ref + '}/', '@body': {
                'immediate_actions': 'Area made safe; first aid given where needed.', 'findings': cause,
                'root_cause': {'whys': [cause, 'The check was not part of the routine'], 'underlying': cause},
                'lessons_learned': fix}})
            aref = f'IA{k}'
            inc.append({'@month': mo, '@ref': aref, '@date': d(y, m, day + 1, last), '@endpoint': '/zeo-hse/api/actions/', '@body': {
                'source': 'incident', 'source_id': '{ref:' + ref + '}', 'title': fix[:200], 'description': f'Corrective action for: {ttl}',
                'owner': emp(boss), 'due_date': d(y, m, day + 10, last), 'priority': 'high' if pot >= 4 else 'medium', 'site': '{ref:SITE0}'}})
            if past:
                inc += [{'@month': mo, '@date': d(y, m, day + 2, last), '@endpoint': '/zeo-hse/api/actions/{ref:' + aref + '}/start/', '@body': {}},
                        {'@month': mo, '@date': d(y, m, day + 6, last), '@endpoint': '/zeo-hse/api/actions/{ref:' + aref + '}/done/',
                         '@body': {'evidence': f'{fix} – done and recorded (demo).'}},
                        {'@month': mo, '@date': d(y, m, day + 7, last), '@endpoint': '/zeo-hse/api/actions/{ref:' + aref + '}/verify/',
                         '@body': {'effective': True, 'note': 'Checked on site – effective.'}},
                        {'@month': mo, '@date': d(y, m, day + 8, last), '@endpoint': '/zeo-hse/api/incidents/{ref:' + ref + '}/close/', '@body': {}}]
                for j in range(1 if max(sev, pot) <= 2 else 2):   # the closure approval of the general pack: 1 step up to severity 2, then 2
                    inc.append({'@month': mo, '@date': d(y, m, day + 9, last), '@endpoint': '/zeo-hse/api/incidents/{ref:' + ref + '}/approve/',
                                '@body': {'note': 'Investigation and actions accepted.'}})
    B.nsheet('HSE – observations', 'action', '', 'monthly', MA, ob, 'HSE › Observations (past months closed)', 'HSE', 'HSE')
    B.nsheet('HSE – toolbox talks', 'action', '', 'monthly', MA, tb, 'HSE › Toolbox talks', 'HSE', 'HSE')
    # v1.106.9 the HSE manager reviews the industry-pack checklist first (a company that asks for the review refused every inspection)
    if ins:
        ins.insert(0, {'@month': ins[0]['@month'], '@date': ins[0]['@date'], '@endpoint': '/zeo-hse/api/pack/review/',
                       '@body': {'kind': 'forms', 'ids': [_q('ZeoHSE.FormTemplate', code='INS-WORKPLACE')], 'status': 'reviewed'}})
    B.nsheet('HSE – inspections', 'action', '', 'monthly', MA, ins, 'HSE › Workplace inspections and their actions', 'HSE', 'HSE')
    B.nsheet('HSE – incidents', 'action', '', 'monthly', MA, inc, 'HSE › Incidents investigated, actioned and closed', 'HSE', 'HSE')

    # ---- the emergency drill: planned, held and closed in the month before this one
    yd, md, ld = mon[-2] if len(mon) > 1 else mon[0]
    dr = [{'@month': month(yd, md), '@ref': 'DR1', '@date': d(yd, md, 18, ld), '@endpoint': '/zeo-hse/api/r/drills/', '@body': {
              'plan': '{ref:EP1}', 'site': '{ref:SITE0}', 'scenario': scen, 'planned_on': d(yd, md, 20, ld), 'coordinator': emp(hse_off),
              'target_minutes': target}},
          {'@month': month(yd, md), '@date': d(yd, md, 20, ld), '@endpoint': '/zeo-hse/api/r/drills/{ref:DR1}/do/record/', '@body': {
              'conducted_on': d(yd, md, 20, ld), 'participants': max(8, len(rows)), 'evacuation_minutes': max(1, target - 1), 'head_count_ok': True,
              'observations': f'{dtitle}: everyone at the assembly point within the target; wardens did the head count (demo).', 'rating': 'good'}},
          {'@month': month(yd, md), '@date': d(yd, md, 21, ld), '@endpoint': '/zeo-hse/api/r/drills/{ref:DR1}/do/close/', '@body': {}}]
    B.nsheet('HSE – emergency drill', 'action', '', 'monthly', MA, dr, 'HSE › Emergency drill held and closed', 'HSE', 'HSE')

    # ---- today: the general work permit – requested, checklist and briefing done, approved (supervisor, permit issuer), issued, handed back
    from django.utils import timezone
    live = abs((today - timezone.localdate()).days) <= 1 if hasattr(today, 'year') else True
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    if not live:   # a demo of a past period: the permit is for that day and stops at approved (it can be issued only while valid)
        y1, m1, l1 = mon[-1]
        now = datetime.datetime(y1, m1, min(l1, 20), 9, 0, tzinfo=datetime.timezone.utc)
    desc, loc, equip = H['ptw']
    chk = _form('GEN-PTW')
    td = now.date().isoformat()
    pw = [{'@month': cur, '@date': td, '@endpoint': '/zeo-hse/api/pack/review/',   # v1.106.9 the pack permit type reviewed first
           '@body': {'kind': 'permit_types', 'ids': [_q('ZeoHSE.PermitType', code='GEN')], 'status': 'reviewed'}},
          {'@month': cur, '@ref': 'PTW1', '@date': td, '@endpoint': '/zeo-hse/api/permits/', '@body': {
              'permit_type': _q('ZeoHSE.PermitType', code='GEN'), 'site': '{ref:SITE0}', 'location': loc, 'description': desc, 'equipment': equip,
              'receiver': emp(receiver), 'crew_size': 3, 'valid_from': (now - datetime.timedelta(hours=1)).isoformat(),
              'valid_to': (now + datetime.timedelta(hours=7)).isoformat(), 'risk_assessment': '{ref:RA1}',
              'method_statement': 'Isolate and barricade the area, do the work with the tools on the permit, clean up and hand back.',
              'precautions': 'Barricade, PPE as per the risk assessment, supervisor present.'}},
          {'@month': cur, '@date': td, '@method': 'PATCH', '@endpoint': '/zeo-hse/api/permits/{ref:PTW1}/', '@body': {
              'checklist_answers': {q['key']: {'value': 'yes', 'note': ''} for q in chk}, 'team_briefed': True}},
          {'@month': cur, '@date': td, '@endpoint': '/zeo-hse/api/permits/{ref:PTW1}/submit/', '@body': {}},
          {'@month': cur, '@date': td, '@endpoint': '/zeo-hse/api/permits/{ref:PTW1}/approve/', '@body': {'note': 'Supervisor – OK.'}},
          {'@month': cur, '@date': td, '@endpoint': '/zeo-hse/api/permits/{ref:PTW1}/approve/', '@body': {'note': 'Permit issuer – OK.'}},
          ] + ([{'@month': cur, '@date': td, '@endpoint': '/zeo-hse/api/permits/{ref:PTW1}/issue/', '@body': {}},
                {'@month': cur, '@date': td, '@endpoint': '/zeo-hse/api/permits/{ref:PTW1}/close/', '@body': {
                    'note': 'Work finished; area handed back clean.', 'checks': {'people_out': True, 'tools_removed': True, 'area_safe': True}}}] if live else [])
    B.nsheet('HSE – work permit', 'action', '', 'monthly', MA, pw, 'HSE › Work permit requested, approved, issued and handed back', 'HSE', 'HSE')
