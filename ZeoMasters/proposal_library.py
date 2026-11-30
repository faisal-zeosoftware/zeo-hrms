"""v1.101.3 The sample proposal designs: 12 industries × 5 styles, loaded into every company (Masters › Proposal designs).

Each design is made of sections written with the same marks a user types (see ProposalSection.text). The wording is a starting point:
the company changes the figures, the names and the pictures, and keeps the structure."""
from .models import PROPOSAL_INDUSTRIES

ART = 'art:'   # a picture shipped with ZEO (ZeoMasters/proposal_art), until the company attaches its own

# ------------------------------------------------------------------ what each industry says
I = {
    'trading': dict(
        name='Trading and distribution', cover='trading', use='quotation', colours=('#1d3557', '#e07a2e'),
        tagline='Genuine products, competitive prices and fast delivery from our UAE warehouse.',
        lead='{company} supplies businesses across the UAE and the GCC with genuine products, delivered on time from stock.',
        about=['We hold more than 8,000 items in stock in our Dubai warehouse and work directly with the manufacturers we represent, so our prices are '
               'competitive and every product is genuine and under warranty.',
               'Orders received before 2 pm are delivered the same or the next working day within the UAE.'],
        stats=[('8,000+', 'items in stock'), ('24 h', 'delivery in the UAE'), ('1,200', 'business customers'), ('15', 'brands represented')],
        cards=[('Genuine brands', 'Authorised distributor with manufacturer warranty on every item.'),
               ('Stock on hand', 'Large local stock – no waiting for shipments.'), ('Account management', 'A dedicated account manager and credit terms.')],
        scope=['Supply of the items listed in this quotation, new and genuine', 'Delivery to your site or warehouse within the UAE',
               'Manufacturer warranty and after-sales support', 'Test certificates and data sheets on request'],
        terms=[('Prices', 'In UAE dirhams, VAT 5 % extra, valid until {valid_until}.'), ('Delivery', 'From stock within 1–2 working days of the order; '
               'items not in stock as stated in the quotation.'), ('Payment', 'As per your approved credit terms, or advance for new customers.'),
               ('Warranty', 'Manufacturer warranty; claims with the original invoice.'), ('Returns', 'Unused items in original packing within 7 days, '
               'subject to a 10 % restocking charge.'), ('Title', 'Goods remain our property until paid in full.')],
        steps=[('Confirm your order', 'Send us your purchase order or sign the acceptance below.'), ('We reserve the stock', 'Items are reserved for you on '
               'the day of the order.'), ('Delivery', 'Delivered with the tax invoice and delivery note.')]),
    'furniture': dict(
        name='Furniture and interiors', cover='furniture', use='quotation', colours=('#2b2622', '#8c683a'),
        tagline='Furniture made to order in our workshop, in the finishes you choose.',
        lead='{company} designs and builds furniture for homes, hotels and offices across the UAE.',
        about=['Every piece is drawn in our studio, built by hand in our workshop and checked twice before it leaves. We work with certified solid '
               'hardwoods and European fabrics.', 'Our own team delivers, assembles and places every piece.'],
        stats=[('18', 'years in the UAE'), ('2,400+', 'homes furnished'), ('65', 'craftsmen'), ('5 yrs', 'frame warranty')],
        cards=[('Design studio', 'Space planning, 3D views and material boards for every room.'), ('Made to measure', 'Sizes, fabrics and finishes made for '
               'your space.'), ('White-glove delivery', 'Delivered, assembled and placed by our own team.')],
        materials=[('Smoked walnut', 'Solid walnut, oiled, matt', 'material_walnut.jpg'), ('Natural oak', 'Solid oak, white-oiled', 'material_oak.jpg'),
                   ('Belgian linen', 'Stain-resistant finish', 'material_linen.jpg'), ('Sage velvet', 'Performance velvet', 'material_velvet.jpg'),
                   ('Carrara marble', 'Honed and sealed', 'material_marble.jpg'), ('Brushed brass', 'Solid brass, lacquered', 'material_brass.jpg')],
        palette=['#2b2622 Espresso', '#8c683a Walnut', '#707f70 Sage', '#d6cdbc Linen', '#eceae6 Chalk'],
        scope=['Furniture as listed, made to order in the approved finishes', 'Fabric and finish samples for your approval before production',
               'Delivery, assembly and placement; packaging removed', 'Site measurement for fitted items'],
        terms=[('Validity', 'Valid until {valid_until}; prices in UAE dirhams, VAT 5 % extra.'), ('Orders', 'Production starts after the advance and the '
               'written approval of fabrics, finishes and sizes.'), ('Natural materials', 'Wood grain, marble veining and fabric texture vary naturally.'),
               ('Delivery', '6–8 weeks from the advance; access and parking at the site arranged by the customer.'), ('Warranty', 'Five years on frames, two '
               'years on upholstery and mechanisms.'), ('Ownership', 'Goods remain our property until paid in full.')],
        steps=[('Confirm the selection', 'Sign below; we send the pro-forma for the advance.'), ('Samples', 'We bring the final fabric and finish samples.'),
               ('Production and delivery', 'Six to eight weeks later we deliver, assemble and style every room.')]),
    'construction': dict(
        name='Construction and fit-out', cover='fitout', cover2='construction', use='both', colours=('#14324f', '#e08a1e'),
        tagline='Design-and-build fit-out and construction – one team from design to handover.',
        lead='{company} carries out construction and interior fit-out with in-house MEP and joinery – one point of responsibility.',
        about=['We are approved by the major developers and hold ISO 9001, ISO 14001 and ISO 45001 certification. Our own MEP and joinery divisions let us '
               'control quality and the programme from start to finish.', 'Many of our projects are in occupied buildings with strict rules – we plan for it.'],
        stats=[('160+', 'projects delivered'), ('420', 'staff and craftsmen'), ('0', 'lost-time injuries last year'), ('ISO', '9001 · 14001 · 45001')],
        cards=[('Design and approvals', 'Design, MEP design and every authority approval by our team.'), ('In-house MEP', 'HVAC, electrical, fire and low '
               'current by our own engineers.'), ('Own joinery', 'Desks, panelling, doors and cabinetry built in our factory.')],
        scope=['Detailed design, shop drawings, submittals and mock-ups', 'Partitions, ceilings, floors and finishes', 'Joinery, doors and feature walls',
               'HVAC, lighting, power, fire and life safety, data and security', 'Testing, commissioning, authority inspections and handover',
               '12 months defects liability with a dedicated after-care engineer'],
        timeline=[('Mobilisation', 1, 1), ('Design and approvals', 1, 4), ('Procurement', 2, 6), ('First fix and partitions', 3, 4), ('Ceilings and joinery', 6, 5),
                  ('Finishes', 9, 3), ('Testing and inspections', 11, 3), ('Snagging and handover', 13, 2)], weeks=14,
        milestones=[(1, 'Site handover and mobilisation'), (4, 'Authority approvals'), (12, 'Final inspection'), (14, 'Handover')],
        terms=[('Validity', 'Valid until {valid_until} for a start within 30 days of the award.'), ('Exclusions', 'Base-building upgrades, structural works, '
               'active IT and AV equipment.'), ('Variations', 'Priced at the contract rates or agreed before the work.'), ('Payment', '20 % advance against a '
               'guarantee, monthly progress claims, 10 % retention.'), ('Guarantees', 'Performance bond 10 %, advance payment guarantee 20 %.'),
               ('Defects', '12 months defects liability; manufacturer warranties passed on.')],
        steps=[('Clarification meeting', 'We present the proposal and the programme.'), ('Letter of award', 'We submit the guarantees and insurances.'),
               ('Design and approvals', 'Design freeze and authority approvals in week 1.'), ('Handover', 'Practical completion, training and after-care.')]),
    'mep': dict(
        name='MEP and engineering services', cover='mep', use='both', colours=('#0f3b57', '#2a9d8f'),
        tagline='Mechanical, electrical and plumbing works – designed, installed and maintained by engineers.',
        lead='{company} designs, installs and maintains HVAC, electrical, plumbing and fire systems for commercial and residential buildings.',
        about=['Our engineers are licensed by the civil defence and the utilities, and every installation is tested and commissioned before handover.',
               'After handover our maintenance team keeps the systems running under a planned preventive contract.'],
        stats=[('250+', 'buildings served'), ('90', 'engineers and technicians'), ('24/7', 'emergency response'), ('100 %', 'tested and commissioned')],
        cards=[('Design', 'Load calculations, drawings and authority submissions.'), ('Installation', 'Our own technicians, supervised by engineers.'),
               ('Maintenance', 'Planned maintenance and 24/7 call-outs.')],
        scope=['Survey and design check of the existing systems', 'Supply and installation as per the bill of quantities', 'Testing, commissioning and '
               'balancing', 'Civil defence and utility approvals and inspections', 'As-built drawings, O&M manuals and training'],
        timeline=[('Survey and design', 1, 2), ('Approvals', 2, 2), ('Procurement', 2, 4), ('Installation', 4, 5), ('Testing and commissioning', 8, 2),
                  ('Handover', 10, 1)], weeks=10, milestones=[(2, 'Design approved'), (8, 'Installation complete'), (10, 'Handover')],
        terms=[('Validity', 'Valid until {valid_until}.'), ('Scope', 'As per the bill of quantities; additional works priced separately.'), ('Access', 'Clear '
               'access to the site and shutdowns arranged by the client.'), ('Payment', '30 % advance, 60 % on progress, 10 % on handover.'), ('Warranty',
               '12 months on workmanship; equipment as per the manufacturer.'), ('Approvals', 'Authority fees included unless stated.')],
        steps=[('Site survey', 'We confirm the measurements and the existing systems.'), ('Order', 'Sign below or send your order.'), ('Installation',
               'Our team installs, tests and hands over.')]),
    'it': dict(
        name='IT and software services', cover='it', use='quotation', colours=('#1b2a4a', '#3a86ff'),
        tagline='Software, cloud and IT infrastructure – implemented, supported and secured.',
        lead='{company} helps companies choose, implement and support the software and IT infrastructure they run on.',
        about=['Our certified consultants implement ERP, CRM and cloud solutions, and our support desk keeps them running after go-live.',
               'We follow a proven method: understand, design, build, test, train and support.'],
        stats=[('300+', 'implementations'), ('40', 'certified consultants'), ('98 %', 'support tickets in SLA'), ('12', 'years in the region')],
        cards=[('Implementation', 'Analysis, configuration, data migration and go-live.'), ('Training', 'Hands-on training for users and key users.'),
               ('Support', 'Help desk with response times you can rely on.')],
        scope=['Workshops to confirm your processes and requirements', 'Configuration, integrations and reports', 'Data migration from your current system',
               'User training and go-live support', 'Support and maintenance after go-live'],
        timeline=[('Discovery workshops', 1, 2), ('Design and configuration', 2, 4), ('Data migration', 4, 3), ('Testing (UAT)', 6, 2), ('Training', 7, 2),
                  ('Go-live and support', 9, 2)], weeks=10, milestones=[(2, 'Design signed off'), (8, 'User acceptance'), (9, 'Go-live')],
        terms=[('Validity', 'Valid until {valid_until}.'), ('Licences', 'Software licences and subscriptions are billed as per the publisher\'s terms.'),
               ('Services', 'Fixed price for the scope described; changes through a change request.'), ('Payment', '40 % on signing, 40 % at UAT, 20 % at go-live.'),
               ('Support', 'Support starts at go-live as per the chosen plan.'), ('Confidentiality', 'Your data stays confidential and in your systems.')],
        steps=[('Sign-off', 'Sign the acceptance or send the order.'), ('Kick-off', 'Project plan and team within a week.'), ('Go-live', 'Live on the agreed date '
               'with our consultants on site.')]),
    'manufacturing': dict(
        name='Manufacturing', cover='manufacturing', use='quotation', colours=('#263238', '#f28c28'),
        tagline='Manufactured to your drawings and specifications – quality controlled at every step.',
        lead='{company} manufactures to customer drawings and specifications, with quality checks at every stage.',
        about=['Our plant runs modern machinery with trained operators, and every order is inspected before dispatch with full traceability of materials.',
               'We can produce prototypes, small batches and long production runs.'],
        stats=[('20,000 m²', 'production area'), ('ISO 9001', 'certified quality'), ('99.2 %', 'on-time delivery'), ('35', 'export countries')],
        cards=[('Engineering', 'Design for manufacture and sample approval.'), ('Production', 'Planned capacity and lead times you can count on.'),
               ('Quality', 'Inspection reports and material certificates.')],
        scope=['Manufacture to the approved drawings and specification', 'First article / sample for approval', 'Inspection and test certificates',
               'Packing for transport and delivery'],
        terms=[('Validity', 'Valid until {valid_until}; raw-material prices may be reviewed after that.'), ('Lead time', 'From the approval of the sample and the '
               'advance.'), ('Tolerances', 'As per the drawings, otherwise our standard tolerances.'), ('Payment', '30 % advance, balance before dispatch.'),
               ('Warranty', '12 months against manufacturing defects.'), ('Delivery', 'Ex-works unless stated; delivery charges as quoted.')],
        steps=[('Approve the drawings', 'Confirm the drawings and the quantity.'), ('Sample', 'We produce the first article for approval.'), ('Production',
               'Full production and dispatch with the certificates.')]),
    'facility': dict(
        name='Facility management and maintenance', cover='facility', use='quotation', colours=('#204b3a', '#7cb518'),
        tagline='Planned maintenance, cleaning and building services – one contract, one team.',
        lead='{company} keeps buildings safe, clean and running with planned maintenance and 24/7 response.',
        about=['Our technicians, cleaners and supervisors look after offices, towers, villas and communities, with every job tracked in our system.',
               'Monthly reports show you what was done, what was found and what comes next.'],
        stats=[('180', 'buildings maintained'), ('600+', 'staff'), ('2 h', 'emergency response'), ('24/7', 'help desk')],
        cards=[('Planned maintenance', 'HVAC, electrical, plumbing and fire systems.'), ('Soft services', 'Cleaning, pest control and landscaping.'),
               ('Reporting', 'Monthly reports and a portal for your requests.')],
        scope=['Planned preventive maintenance as per the schedule', 'Reactive maintenance with response times by priority', 'Cleaning and soft services as '
               'specified', 'Monthly reports and quarterly review meetings'],
        terms=[('Contract period', '12 months from the start date, renewable.'), ('Response times', 'Emergency 2 hours, urgent 8 hours, routine 48 hours.'),
               ('Materials', 'Consumables included; spare parts above AED 500 approved before replacement.'), ('Payment', 'Monthly in advance.'), ('Exclusions',
               'Major repairs and replacements – quoted separately.'), ('Termination', '60 days written notice by either party.')],
        steps=[('Site survey', 'We inspect the building and confirm the asset list.'), ('Contract', 'Sign the contract and the start date.'), ('Mobilisation',
               'Team, schedule and help desk ready from day one.')]),
    'events': dict(
        name='Events and exhibitions', cover='events', cover2='exhibition', use='quotation', colours=('#2d1e4a', '#f2a33a'),
        tagline='Events, stands and experiences – designed, built and delivered on the day.',
        lead='{company} designs and delivers events, exhibition stands and brand experiences.',
        about=['From concept and 3D design to build, staging, AV and on-site management, one team takes care of your event.',
               'Our own workshop builds stands and sets, so quality and timing stay in our hands.'],
        stats=[('500+', 'events delivered'), ('120', 'stands a year'), ('3D', 'design for every project'), ('24 h', 'on-site support')],
        cards=[('Concept and design', 'Creative concept, 3D views and branding.'), ('Build and AV', 'Stands, staging, lighting and sound.'), ('On the day',
               'Event managers and crew on site.')],
        scope=['Concept, 3D design and graphic layouts', 'Build, transport and installation', 'Lighting, sound, screens and staging', 'On-site event management '
               'and dismantling'],
        timeline=[('Concept and 3D design', 1, 2), ('Approvals', 2, 1), ('Production in workshop', 3, 3), ('Build on site', 6, 1), ('Event', 7, 1),
                  ('Dismantling', 7, 1)], weeks=7, milestones=[(2, 'Design approved'), (6, 'Build complete'), (7, 'Event day')],
        terms=[('Validity', 'Valid until {valid_until}.'), ('Design', 'Two rounds of design changes included.'), ('Venue', 'Venue fees, permits and power as '
               'stated in the quotation.'), ('Payment', '50 % on confirmation, 50 % before the build.'), ('Cancellation', 'Costs incurred up to the date of '
               'cancellation are charged.'), ('Insurance', 'Public liability insurance for our works included.')],
        steps=[('Confirm', 'Sign the acceptance and we book the dates.'), ('Design sign-off', 'Final 3D and graphics approved.'), ('Event', 'We build, run and '
               'dismantle.')]),
    'hospitality': dict(
        name='Hospitality and catering', cover='hospitality', use='quotation', colours=('#3d2b1f', '#c08b5c'),
        tagline='Catering and hospitality for corporate events, weddings and daily dining.',
        lead='{company} creates food and hospitality experiences for events, offices and celebrations.',
        about=['Our chefs prepare every menu fresh in our licensed central kitchen, and our service team takes care of your guests from arrival to farewell.',
               'Menus can be tailored to dietary needs and cultural preferences.'],
        stats=[('1,500', 'events a year'), ('40', 'chefs'), ('5-star', 'food safety rating'), ('100 %', 'halal certified')],
        cards=[('Menus', 'Seasonal menus, tasting before the event.'), ('Service', 'Waiters, live stations and set-up.'), ('Equipment', 'Tables, linen, '
               'crockery and décor.')],
        scope=['Menu as selected, freshly prepared', 'Service staff and supervisors for the event', 'Set-up, equipment, linen and crockery', 'Clearing and '
               'cleaning after the event'],
        terms=[('Guest numbers', 'Final numbers 5 days before the event; charged on the confirmed number.'), ('Menu tasting', 'One tasting for up to 4 people '
               'included.'), ('Payment', '50 % to confirm, balance 3 days before the event.'), ('Venue', 'Power, water and kitchen access at the venue.'),
               ('Cancellation', 'Less than 7 days before the event: 50 % of the total.'), ('Food safety', 'Prepared in our licensed kitchen to municipality '
               'standards.')],
        steps=[('Confirm the date', 'Sign below to reserve the date.'), ('Menu tasting', 'Taste and finalise the menu.'), ('Event day', 'We set up, serve and '
               'clear.')]),
    'healthcare': dict(
        name='Healthcare and medical supplies', cover='healthcare', use='quotation', colours=('#0b4f6c', '#d1495b'),
        tagline='Medical equipment and supplies – registered, installed and supported.',
        lead='{company} supplies registered medical equipment and consumables to hospitals, clinics and laboratories.',
        about=['Every product we supply is registered with the health authorities, and our biomedical engineers install, train and maintain the equipment.',
               'We keep stock locally for fast replenishment of consumables.'],
        stats=[('350+', 'healthcare customers'), ('25', 'biomedical engineers'), ('MOHAP', 'registered products'), ('48 h', 'service response')],
        cards=[('Registered products', 'Authority-registered, from leading manufacturers.'), ('Installation and training', 'By certified biomedical engineers.'),
               ('Service', 'Preventive maintenance and calibration.')],
        scope=['Supply of the equipment and consumables as listed', 'Delivery, installation and commissioning', 'Training of the clinical and technical users',
               'Warranty and preventive maintenance'],
        terms=[('Validity', 'Valid until {valid_until}.'), ('Registration', 'All products are registered with the health authorities.'), ('Delivery', 'Equipment '
               '4–6 weeks; consumables from stock.'), ('Payment', 'As per the agreed terms.'), ('Warranty', 'As stated per item; preventive maintenance '
               'included in the warranty period.'), ('Training', 'Included at installation.')],
        steps=[('Order', 'Send your purchase order or sign below.'), ('Delivery and installation', 'Installed and commissioned by our engineers.'), ('Training',
               'Users trained and certificates issued.')]),
    'logistics': dict(
        name='Logistics and freight', cover='logistics', use='quotation', colours=('#0d3b66', '#ee964b'),
        tagline='Freight, customs and warehousing – door to door across the region.',
        lead='{company} moves goods by sea, air and road, clears them through customs and stores them in our warehouses.',
        about=['Our own fleet and warehouse space in the free zones give you fast, safe and tracked deliveries.',
               'One team handles your booking, documents, customs clearance and the last mile.'],
        stats=[('50,000 m²', 'warehouse space'), ('120', 'trucks'), ('180', 'countries served'), ('24/7', 'shipment tracking')],
        cards=[('Freight', 'Sea, air and road – FCL, LCL and groupage.'), ('Customs', 'Clearance and documents by our brokers.'), ('Warehousing',
               'Storage, picking and distribution.')],
        scope=['Collection from the origin and export clearance', 'Freight to the destination as quoted', 'Import customs clearance and duties paid on your '
               'behalf', 'Delivery to your door with proof of delivery'],
        terms=[('Validity', 'Rates valid until {valid_until}, subject to space and equipment.'), ('Surcharges', 'Fuel and currency surcharges as per the carrier.'),
               ('Duties', 'Customs duties and VAT charged at cost.'), ('Insurance', 'Cargo insurance on request.'), ('Liability', 'As per our standard trading '
               'conditions.'), ('Payment', 'Within 30 days of the invoice for account customers.')],
        steps=[('Booking', 'Confirm the shipment details and the pick-up date.'), ('Documents', 'We prepare the shipping and customs documents.'), ('Delivery',
               'Tracked to your door.')]),
    'consulting': dict(
        name='Professional services and consulting', cover='consulting', use='quotation', colours=('#22313f', '#c9a227'),
        tagline='Advice you can act on – from people who have done it before.',
        lead='{company} helps leadership teams make better decisions and put them into practice.',
        about=['Our consultants combine industry experience with a structured method, and work side by side with your team.',
               'We agree the outcomes at the start and report progress every week.'],
        stats=[('200+', 'engagements'), ('30', 'senior consultants'), ('92 %', 'clients who return'), ('10', 'industries')],
        cards=[('Assessment', 'Where you are today, in facts and figures.'), ('Recommendations', 'Clear options with costs and benefits.'), ('Implementation',
               'Support until the change works.')],
        scope=['Kick-off and interviews with the key people', 'Analysis of the current situation', 'Recommendations and roadmap', 'Presentation to the '
               'management team', 'Implementation support as agreed'],
        timeline=[('Kick-off and interviews', 1, 2), ('Analysis', 2, 3), ('Recommendations', 4, 2), ('Management presentation', 6, 1), ('Implementation support',
                  7, 4)], weeks=10, milestones=[(1, 'Kick-off'), (6, 'Recommendations presented'), (10, 'Close-out')],
        terms=[('Fees', 'Fixed fee for the scope described; expenses at cost.'), ('Payment', '40 % on signing, 40 % on the recommendations, 20 % at close-out.'),
               ('Confidentiality', 'All information is kept strictly confidential.'), ('Changes', 'Additional work agreed in writing before it starts.'),
               ('Deliverables', 'Reports and presentations become your property on payment.'), ('Validity', 'Valid until {valid_until}.')],
        steps=[('Engagement letter', 'Sign the acceptance below.'), ('Kick-off', 'Within one week of signing.'), ('Results', 'Recommendations in week 6.')]),
}

# ------------------------------------------------------------------ building blocks
def _lines(*parts):
    return '\n'.join(p for p in parts if p is not None)


def sec(kind, title='', eyebrow='', text='', image='', variable=False, **options):
    return {'kind': kind, 'title': title, 'eyebrow': eyebrow, 'text': text, 'image_name': image, 'variable': variable, 'options': options}


def cover(d, eyebrow, alt=False, layout='band'):
    img = d.get('cover2') if alt and d.get('cover2') else d['cover']
    return sec('cover', '{project}', eyebrow, d['tagline'], ART + f'cover_{img}.jpg', layout=layout)


def letter(d, variable=True):
    return sec('letter', 'Dear {contact},', '', _lines(
        'To: {customer}', '',
        'Thank you for the opportunity to submit this proposal for {project}. It sets out what we will deliver, how we will do it and what it will cost.', '',
        d['lead'], '',
        'We would welcome the chance to walk you through it and answer any questions.', '',
        'Sign: {salesperson}', 'Sign: {company}'), variable=variable)


def about(d, image=True, cards=True):
    return sec('text', 'About {company}', 'About us', _lines(
        '> ' + d['lead'], '', *[x + '\n' for x in d['about']],
        *[f'* {a} :: {b}' for a, b in d['stats']], '',
        *([f'## {a} :: {b}' for a, b in d['cards']] if cards else [])), ART + f"feature_{d['cover']}.jpg" if image else '')


def scope(d, variable=True, image=False):
    return sec('text', 'Understanding and scope', 'Your project', _lines(
        '> We understand you need {project}. This is what we will deliver.', '', *[f'- {b}' for b in d['scope']]),
        ART + f"feature_{d.get('cover2', d['cover'])}.jpg" if image else '', variable=variable)


def items(title='Quotation', intro='Prices in UAE dirhams. VAT is shown separately.', banner=False):
    return sec('items', title, 'Pricing', intro, **({'banner': True} if banner else {}))


def terms(d, title='Terms and conditions'):
    return sec('terms', title, 'Terms', '\n'.join(f'{a} :: {b}' for a, b in d['terms']))


def timeline(d):
    if not d.get('timeline'):
        return None
    return sec('timeline', 'Programme', 'Schedule', _lines('How we will deliver {project}, week by week.', '',
                                                         *[f'{a} :: {s} :: {w}' for a, s, w in d['timeline']], '',
                                                         *[f'W{w} :: {t}' for w, t in d.get('milestones', [])]), weeks=d.get('weeks', 12))


def materials(d):
    if not d.get('materials'):
        return None
    return sec('materials', 'Materials and finishes', 'Design concept', _lines('The materials and colours we propose.', '',
                                                                              *[f'{a} :: {b} :: {ART}{c}' for a, b, c in d['materials']], '',
                                                                              *d.get('palette', [])))


def clients(d, quote=True):
    return sec('clients', 'Our clients', 'Experience', _lines(
        'A few of the clients we have worked with. Attach your clients\' logos to this section and list your projects below.', '',
        'Project name | Client | Scope of work | 2026 | AED 0.0 m', 'Project name | Client | Scope of work | 2025 | AED 0.0 m',
        'Project name | Client | Scope of work | 2025 | AED 0.0 m',
        *(['"Write a short recommendation from a happy client here." — Name, position, company'] if quote else [])),
        ART + 'client_logo_*.png')


def closing(d, accept=True, title='Thank you'):
    return sec('closing', title, 'Next steps', _lines(
        'We look forward to working with you. This is how we move forward.', '',
        *[f'{i}. {a} :: {b}' for i, (a, b) in enumerate(d['steps'], 1)], '',
        'Contact: {salesperson} | Your contact | {company_phone} | {company_email}',
        'Office: {company_address}',
        *(['Accept: We accept proposal {quote_number} for {total} including VAT, on the terms above.'] if accept else [])))


# ------------------------------------------------------------------ the five styles
STYLES = {
    'short': ('Short quote', 'One or two pages: the priced lines, the key terms and the acceptance.',
              lambda d: [items('Quotation', 'Thank you for your enquiry. Our prices are below; VAT is shown separately.', banner=True), terms(d, 'Key terms'),
                         closing(d, title='Ready when you are')], 'sans', 'sans', None),
    'classic': ('Classic proposal', 'A covering letter, about us, the quotation, terms and the acceptance page.',
                lambda d: [letter(d), about(d, image=False, cards=False), scope(d), items(), terms(d), closing(d)], 'serif', 'serif', None),
    'visual': ('Visual brochure', 'A picture cover, about us with key figures, materials or pictures, the quotation, clients and a closing page.',
               lambda d: [cover(d, 'Proposal', layout='frame'), about(d), materials(d) or scope(d, image=True), items(), clients(d), closing(d)], 'sans', 'sans', 'bright'),
    'technical': ('Detailed technical', 'For projects: cover, letter, scope, method and programme, the priced lines, terms, experience and acceptance.',
                  lambda d: [cover(d, 'Technical proposal', alt=True, layout='split'), letter(d), scope(d), about(d, image=True),
                             timeline(d) or sec('text', 'Our approach', 'Method', '\n'.join(f'- {b}' for b in d['scope'])), items('Priced proposal'),
                             terms(d, 'Terms, exclusions and assumptions'), clients(d, quote=False), closing(d)], 'sans', 'sans', 'navy'),
    'premium': ('Premium', 'An elegant proposal with a full cover, a personal letter, the story of the company, the quotation, clients and a closing page.',
                lambda d: [cover(d, 'Prepared exclusively for {customer}', layout='full'), letter(d), about(d), materials(d) or scope(d, image=True), items('Your investment'),
                           terms(d), clients(d), closing(d, title='Thank you, {contact}')], 'sans', 'serif', 'dark'),
}


def _palette(base, mode):
    primary, accent = base
    if mode == 'dark':
        return '#231f1c', '#b08d57', '#f2ede6'
    if mode == 'navy':
        return '#14243a', accent, '#eef2f6'
    if mode == 'bright':
        return primary, accent, '#f5f3ef'
    return primary, accent, '#f4f1ec'


def designs():
    out = []
    for key, d in I.items():
        for skey, (sname, sdesc, build, font, hfont, mode) in STYLES.items():
            primary, accent, paper = _palette(d['colours'], mode)
            out.append({'key': f'{key}-{skey}', 'name': f"{d['name']} – {sname}", 'industry': key, 'style': skey,
                        'use_for': 'estimate' if (d['use'] == 'both' and skey == 'technical') else d['use'] if d['use'] != 'both' else 'both',
                        'description': sdesc, 'primary': primary, 'accent': accent, 'paper': paper, 'font': font, 'heading_font': hfont,
                        'sections': [s for s in build(d) if s]})
    return out


DEFAULT_STYLE = 'classic'
INDUSTRY_OF_COMPANY = {'IT': 'it', 'TEL': 'it', 'CCTV': 'it', 'HC': 'healthcare', 'MEDEQ': 'healthcare', 'MFG': 'manufacturing', 'INDM': 'manufacturing',
                       'CON': 'construction', 'FITOUT': 'construction', 'OG': 'construction', 'MEP': 'mep', 'HVAC': 'mep', 'FIRE': 'mep', 'LIFT': 'mep',
                       'SOLAR': 'mep', 'WATER': 'mep', 'POOL': 'mep', 'FM': 'facility', 'CLEAN': 'facility', 'PEST': 'facility', 'PM': 'facility',
                       'RET': 'trading', 'KITCH': 'hospitality', 'FIN': 'consulting', 'EDU': 'consulting', 'OTH': 'trading'}


def load(update=False):
    """create the sample designs that are not there yet (update=True: rewrite the samples that were not changed by the company)"""
    from .models import ProposalDesign, ProposalSection
    try:
        from zeo.appkit.engine import company_industry
        own = INDUSTRY_OF_COMPANY.get(company_industry()[0] or '', 'trading')
    except Exception:   # noqa: BLE001
        own = 'trading'
    have = set(ProposalDesign.objects.exclude(library_key='').values_list('library_key', flat=True))
    made = 0
    any_default = ProposalDesign.objects.filter(is_default=True).exists()
    for d in designs():
        if d['key'] in have and not update:
            continue
        pd, created = ProposalDesign.objects.get_or_create(library_key=d['key'], defaults={'name': d['name']})
        if not created and not update:
            continue
        pd.name, pd.industry, pd.style, pd.use_for, pd.description = d['name'], d['industry'], d['style'], d['use_for'], d['description']
        pd.primary_colour, pd.accent_colour, pd.paper_colour, pd.font, pd.heading_font = d['primary'], d['accent'], d['paper'], d['font'], d['heading_font']
        if not any_default and d['industry'] == own and d['style'] == DEFAULT_STYLE:
            pd.is_default = True
        pd.save()
        pd.sections.all().delete()
        for i, s in enumerate(d['sections'], 1):
            ProposalSection.objects.create(design=pd, sequence=i * 10, kind=s['kind'], title=s['title'], eyebrow=s['eyebrow'], text=s['text'],
                                           image_name=s['image_name'], variable=s['variable'], options=s['options'])
        made += 1
    return made


assert all(k in dict(PROPOSAL_INDUSTRIES) for k in I)
