"""v1.89.0 (#196) – Sold to / Bill to / Ship to.

A partner's saved addresses (PartnerAddress: invoice, delivery, site) with their contact and TRN; the defaults come from the partner, else
from its company (a contact / branch under a company uses the company's). A document keeps a COPY of the addresses it was issued with
(snapshot): editing the partner later never changes an issued invoice.
"""
from .models import EMIRATES, Partner, PartnerAddress

EM = dict(EMIRATES)


def _chain(p):
    """the partner, then its company"""
    out = [p]
    if p is not None and p.parent_id:
        out.append(p.parent)
    return [x for x in out if x is not None]


def default_address(p, kind):
    """the default invoice / delivery address of the partner (or of its company), else the first of that kind, else None"""
    flag = 'is_default_invoice' if kind == 'invoice' else 'is_default_delivery'
    for x in _chain(p):
        qs = PartnerAddress.objects.filter(partner=x, is_active=True)
        a = qs.filter(**{flag: True}).first() or qs.filter(kind=kind).first()
        if a is not None:
            return a
    return None


def bill_to_default(p):
    """who is billed by default: the company of a contact / branch, else the partner"""
    return p.commercial_partner if p is not None else None


def partner_lines(p):
    em = EM.get(getattr(p, 'state', '') or '', getattr(p, 'state', '') or '')
    out = [getattr(p, 'street', ''), getattr(p, 'building_no', ''), p.address, ', '.join(x for x in (p.city, em) if x),
           ('P.O. Box ' + p.postal_code) if getattr(p, 'postal_code', '') else '', p.country if p.country not in ('', 'AE', 'United Arab Emirates') else '']
    return [x.strip() for x in out if x and str(x).strip()]


def snapshot(p, a=None):
    """{name, address (text), trn, city, emirate} of a partner at one of its addresses (or its main address)"""
    if p is None:
        return {'name': '', 'address': '', 'trn': '', 'city': '', 'emirate': ''}
    if a is not None:
        who = a.company_name or p.name
        lines = a.lines()
        if a.contact_name or a.phone:
            lines.append(' '.join(x for x in ('Attn: ' + a.contact_name if a.contact_name else '', a.phone) if x))
        return {'name': who, 'address': '\n'.join(lines), 'trn': a.tax_id or p.commercial_partner.tax_id or '', 'city': a.city, 'emirate': a.emirate}
    em = getattr(p, 'state', '') or ''
    return {'name': p.name, 'address': '\n'.join(partner_lines(p)), 'trn': p.commercial_partner.tax_id or '', 'city': p.city or '',
            'emirate': em if em in EM else ''}


def save_one_off(p, text, kind='delivery', label=''):
    """a one-off address the user ticked "save": a new saved address of the partner"""
    first = (text or '').strip().splitlines()
    return PartnerAddress.objects.create(partner=p, kind=kind, label=(label or (first[0] if first else 'Address'))[:80], address=(text or '').strip())


def convert_old(apps=None):
    """the "other addresses" list and the invoice / delivery contacts of a company → saved addresses (once; the migration)"""
    PM = apps.get_model('ZeoMasters', 'Partner') if apps else Partner
    AM = apps.get_model('ZeoMasters', 'PartnerAddress') if apps else PartnerAddress
    n = 0
    for p in PM.objects.exclude(addresses=[]).exclude(addresses__isnull=True):
        for x in p.addresses or []:
            if not isinstance(x, dict) or not (x.get('address') or '').strip():
                continue
            if AM.objects.filter(partner=p, address=x['address'].strip()).exists():
                continue
            AM.objects.create(partner=p, kind='other', label=(x.get('label') or 'Address')[:80], address=x['address'].strip(),
                              country=(x.get('country') or 'AE')[:2])
            n += 1
    for c in PM.objects.filter(contact_type__in=('invoice', 'delivery'), parent__isnull=False):
        text = (c.address or '').strip()
        if AM.objects.filter(partner_id=c.parent_id, label=c.name[:80], kind=c.contact_type).exists():
            continue
        AM.objects.create(partner_id=c.parent_id, kind=c.contact_type, label=c.name[:80], contact_name=c.name[:120], phone=c.mobile or c.phone or '',
                          email=c.email or '', address=text, city=c.city or '', tax_id=c.tax_id or '')
        n += 1
    return n
