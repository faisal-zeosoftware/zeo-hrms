"""v1.105.4 – a new company starts simple for its kind of business: the industry type chosen on the new-company form ticks the apps of
that business (BUNDLE_OF) and switches on only the very basic features it cannot work without (STARTER). Everything else stays off
and is switched on later in Settings › Features. Nothing is switched off: a company keeps the basics of every app.

The kind of business IS the industry type: "Trading and distribution" on the form = industry TRD, so Accounting gets the UAE trading
chart, Sales and Purchase their trading pack, and so on.
"""
import logging

log = logging.getLogger(__name__)

# industry type (company master) → the kind of business on the new-company form (ZeoApps.activation.BUNDLES)
BUNDLE_OF = {'TRD': 'trading', 'RET': 'retail', 'FNB': 'restaurant', 'MFG': 'manufacturing', 'CON': 'construction', 'PM': 'property',
             'AUT': 'garage', 'SRV': 'services', 'HC': 'clinic'}
INDUSTRY_OF = {v: k for k, v in BUNDLE_OF.items()}

# industry type → {app: (feature keys)} – the minimum only (the user's rule, 29 Nov: "very basic features only")
STARTER = {
    'TRD': {'accounting': ('pdc',), 'sales': ('returns',), 'purchase': ('returns',), 'inventory': ('uom',)},
    'RET': {},                                    # POS: cash management, store stock and barcode labels (its retail basics)
    'FNB': {'inventory': ('uom',)},               # POS: cash management and the restaurant (its food basics)
    'MFG': {'inventory': ('uom',)},
    'CON': {'jobcosting': ('budget_control', 'retention', 'billing_methods'), 'accounting': ('pdc',)},
    'PM': {'accounting': ('pdc',), 'property': ('registrations',)},
    'AUT': {},                                    # Garage: the digital inspection (its basics)
    'SRV': {'accounting': ('pdc',)},
    'HC': {'inventory': ('lots',)},               # lots and expiry dates of medicines
}
GCC_ONLY = {('accounting', 'pdc'), ('property', 'registrations')}
# v1.106.13 (user request 3 Dec: "by default features basic for all") what an app needs in ANY business: Accounting reconciles its bank
# statements and (in the GCC) holds post-dated cheques – an Accounting-only company of another industry had neither
APP_BASICS = {'accounting': ('bank_rec', 'pdc')}   # UAE / GCC practice: post-dated cheques, Ejari / Tawtheeq


def _gcc():
    try:
        from django.db import connection
        from UserManagement.models import company as C
        t = C.objects.filter(schema_name=connection.schema_name).select_related('country').first()
        cc = (getattr(getattr(t, 'country', None), 'country_code', '') or '').upper()
        name = (getattr(getattr(t, 'country', None), 'country_name', '') or '').lower()
        return cc in ('AE', 'ARE', 'SA', 'SAU', 'BH', 'BHR', 'OM', 'OMN', 'QA', 'QAT', 'KW', 'KWT') or any(
            w in name for w in ('emirates', 'saudi', 'bahrain', 'oman', 'qatar', 'kuwait'))
    except Exception:   # noqa: BLE001
        return True


def starter(industry):
    """{app: [feature keys]} the business starts with"""
    gcc = _gcc()
    return {app: [k for k in keys if gcc or (app, k) not in GCC_ONLY] for app, keys in (STARTER.get(industry or '') or {}).items()}


def apply(industry, keys, user=None):
    """switch on the starter features of the company's business in the apps it activated (inside the company's schema)"""
    from zeo.appkit import features as F
    from .services import KIT_KEYS, kit
    done = {}
    for app_key, feats in starter(industry).items():
        if app_key not in keys or app_key not in KIT_KEYS or not feats:
            continue
        try:
            a = kit(app_key)
            have = {f.key for f in getattr(a, 'features', [])}
            on = {k: True for k in feats if k in have}
            if on:
                F.save(a, on, user)
                done[app_key] = sorted(on)
        except Exception:   # noqa: BLE001 – the company is made anyway; the features can be switched on in Settings › Features
            log.exception('starter features %s', app_key)
    return done


# ------------------------------------------------------------------ v1.105.4 sub-industries (the second choice on the new-company form)
SERVICE_SUBS = [('IT', 'IT and software services'), ('HVAC', 'HVAC and air conditioning'), ('MEP', 'MEP contractors'), ('FIRE', 'Fire and safety'),
                ('CCTV', 'CCTV and security systems'), ('LIFT', 'Elevators and escalators'), ('MEDEQ', 'Medical equipment'), ('INDM', 'Industrial machinery'),
                ('SOLAR', 'Solar energy'), ('FM', 'Facility management'), ('CLEAN', 'Cleaning services'), ('PEST', 'Pest control'),
                ('TEL', 'Telecom and networking'), ('KITCH', 'Commercial kitchen equipment'), ('WATER', 'Water treatment'),
                ('POOL', 'Swimming pool and landscaping'), ('FITOUT', 'Construction fit-out')]
SUBS = {   # main industry → [(sub code, label)]; the first is the default
    'TRD': [('general', 'General trading'), ('food', 'Food and FMCG trading'), ('medical', 'Medical and pharmaceutical trading'),
            ('building', 'Building materials trading')],
    'RET': [('retail', 'General retail'), ('supermarket', 'Supermarket and grocery'), ('fashion', 'Fashion and footwear'), ('pharmacy', 'Pharmacy'),
            ('electronics', 'Electronics and mobiles')],
    'MFG': [('general', 'General manufacturing'), ('assembly', 'Assembly and fabrication'), ('process', 'Process (chemicals)'), ('food', 'Food and beverage'),
            ('cosmetics', 'Perfume and cosmetics'), ('feed', 'Feed and flour mills'), ('chocolate', 'Chocolate and confectionery'),
            ('precast', 'Building materials and precast'), ('steel', 'Steel fabrication'), ('furniture', 'Furniture and joinery'),
            ('printing', 'Printing and packaging'), ('plastics', 'Plastics')],
    'CON': [('general', 'General contracting'), ('fitout', 'Fit-out and interiors'), ('mep', 'MEP and specialist trades'), ('epc', 'Infrastructure and EPC'),
            ('developer', 'Developer'), ('smallworks', 'Small works and maintenance')],
    'PM': [('leasing', 'Leasing and property management'), ('developer', 'Developer (unit sales)')],
    'AUT': [('general', 'Car service and repair'), ('body', 'Body and paint (accident repair)')],
    'SRV': [('general', 'General services and consulting')] + SERVICE_SUBS,
    'HC': [('clinic', 'Clinic'), ('pharmacy', 'Pharmacy')],
}
SERVICE_CODES = {c for c, _ in SERVICE_SUBS}
FOODLIKE = ('food', 'chocolate', 'feed', 'cosmetics', 'process')


def sub_plan(main, sub):
    """(packs {app: pack}, features {app: keys} added to the business's starter, pos industry) of a sub-industry"""
    packs, feats, pos = {}, {}, ''
    if main == 'TRD' and sub in ('food', 'medical'):
        packs['inventory'] = 'food'
        feats['inventory'] = ('lots',)                     # batches and expiry dates are the basics of food and medicine
    elif main == 'RET':
        pos = sub if sub in ('supermarket', 'fashion', 'pharmacy', 'electronics') else ''
        if sub == 'pharmacy':
            packs['inventory'] = 'food'
            feats['inventory'] = ('lots',)
    elif main == 'MFG' and sub and sub != 'general':
        packs['manufacturing'] = sub
        if sub in FOODLIKE:
            packs['inventory'] = 'food'
            feats['inventory'] = ('lots',)
    elif main == 'CON' and sub:
        packs['jobcosting'] = sub
        if sub in ('fitout', 'mep'):
            packs['projects'] = sub
    elif main == 'PM' and sub == 'developer':
        feats['property'] = ('sales',)                     # unit sales and reservations
    elif main == 'AUT' and sub == 'body':
        packs['garage'] = 'body'
    elif main == 'HC' and sub == 'pharmacy':
        pos = 'pharmacy'
    return packs, feats, pos


REPLACE = {('CON', 'developer'): {'jobcosting': ('budget_control', 'unit_costing')},   # a developer costs its units, it does not bill claims
           ('CON', 'smallworks'): {'jobcosting': ('billing_methods',)}}               # small jobs: no budget control or retention


def starter_for(main, sub=''):
    """the basic features of the business and its sub-industry"""
    out = {a: list(k) for a, k in starter(main).items()}
    for a, ks in (REPLACE.get((main, sub)) or {}).items():
        out[a] = list(ks)
    for a, ks in sub_plan(main, sub)[1].items():
        out[a] = sorted(set(out.get(a, [])) | set(ks))
    gcc = _gcc()
    for a, ks in APP_BASICS.items():   # v1.106.13 the basics of the app whatever the business
        out[a] = sorted(set(out.get(a, [])) | {k for k in ks if gcc or (a, k) not in GCC_ONLY})
    return out


def apply_sub(main, sub, keys, user=None):
    """the features of the business and its sub-industry, and the POS type (supermarket, fashion, pharmacy …)"""
    from zeo.appkit import features as F
    from .services import KIT_KEYS, kit
    done = {}
    pos = sub_plan(main, sub)[2]
    if pos and 'pos' in keys:
        try:
            st = kit('pos').settings()
            st.industry = pos
            st.save(update_fields=['industry'])
            F.forget()
        except Exception:   # noqa: BLE001
            log.exception('POS type %s', pos)
    plan = starter_for(main, sub)
    for app_key in keys:
        if app_key not in KIT_KEYS:
            continue
        try:   # the new company's features are exactly the app's basics + the business's starter (a pack's pre-ticked set is undone)
            a = kit(app_key)
            feats = getattr(a, 'features', None) or []
            if not feats:
                continue
            std = None
            if callable(getattr(a, 'standard_features', None)):
                try:
                    std = set(a.standard_features())
                except Exception:   # noqa: BLE001
                    std = None
            want = {f.key for f in feats if (f.key in std if std is not None else f.standard)} | set(plan.get(app_key, ()))
            vals = {f.key: (f.key in want) for f in feats if f.key in want or not F.used(f)}
            F.save(a, vals, user)
            F.forget()
            done[app_key] = sorted(k for k, v in F.state(a).items() if v)
        except Exception:   # noqa: BLE001
            log.exception('starter features %s', app_key)
    return done
