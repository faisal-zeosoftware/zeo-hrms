"""v1.101.2 (#130) pharmaceutical track and trace – UAE (Tatmeen) and Saudi Arabia (SFDA Drug Track and Trace System).

What the regulators publish (checked on the official pages):
* UAE – Ministry of Health and Prevention, Tatmeen (mohap.gov.ae, u.ae): every pack carries a GS1 2-D DataMatrix with its serial
  number; manufacturers affix it, distributors and clinical providers scan it. The interface is given to registered stakeholders
  (contact@tatmeen.ae; serialisation with GS1 UAE).
* Saudi Arabia – SFDA Drug Track and Trace System, integration guide v2.1 (sfda.gov.sa): the DataMatrix carries GTIN (01), serial number
  (21), expiry (17) and batch (10); stakeholders (each with a GLN, user name and password from SFDA) send notifications as SOAP web
  services – Supply / Import, Dispatch, Accept, Pharmacy sale, Consume, Return, Deactivate, Transfer, Export – at serial or batch level;
  the WSDLs are given after registration and every integration is tested on SFDA's test server first.

So ZEO keeps what it can keep for certain: for the items marked "track and trace", every stock movement of a serial number or batch
becomes an event of the regulator's kind with GTIN, serial, batch, expiry, quantity and the other party's GLN – to send. The events are
exported (Excel) for the stakeholder's portal / service provider; sending them to the regulator's web services is switched on only when
the company is registered and the interface confirmed (the same rule as every outside service).
"""
from decimal import Decimal

from django.db import transaction

# stock document kind (and where it came from) → the regulator's event
KINDS = (('supply', 'Supply / import'), ('accept', 'Accept (received)'), ('dispatch', 'Dispatch'), ('sale', 'Pharmacy sale'), ('consume', 'Consume (hospital)'),
         ('return', 'Return'), ('deactivate', 'Deactivate (damaged, expired, recalled)'), ('transfer', 'Transfer'), ('export', 'Export'))
STATUS = (('to_send', 'To send'), ('exported', 'Exported'), ('sent', 'Sent'), ('error', 'Refused'))


def event_kind(doc, qty):
    """the regulator's event of a movement of a tracked item, or None (internal moves are not reported)"""
    k = doc.kind
    if k in ('transfer', 'transfer_in', 'transfer_out', 'count', 'adjustment', 'cost') or getattr(doc, 'ic_link_id', None) and k == 'transfer':
        return None
    if k in ('receipt', 'dropship'):
        return 'accept' if doc.partner_id else 'supply'
    if k == 'opening':
        return 'supply'
    if k == 'return_in':
        return 'accept'
    if k in ('delivery',):
        if getattr(doc, 'origin_app', '') == 'pos':
            return 'sale'
        return 'export' if _foreign(doc) else 'dispatch'
    if k == 'return_out':
        return 'return'
    if k == 'consumption':
        return 'consume'
    if k == 'scrap':
        return 'deactivate'
    return None


COUNTRY_WORDS = {'AE': ('ae', 'uae', 'united arab emirates', 'emirates'), 'SA': ('sa', 'ksa', 'saudi arabia', 'saudi'), 'OM': ('om', 'oman'),
                 'BH': ('bh', 'bahrain'), 'QA': ('qa', 'qatar'), 'KW': ('kw', 'kuwait'), 'IN': ('in', 'india')}


def _foreign(doc):
    """a delivery to a customer whose country is not the regulator's country (the company's) is an export"""
    home = (_settings().track_trace or '').upper()
    c = (doc.partner.country or '').strip().lower() if doc.partner_id else ''
    return bool(home and c and c not in COUNTRY_WORDS.get(home, (home.lower(),)))


def tracked(product):
    from .models import ItemSetting
    return ItemSetting.objects.filter(product=product, track_trace=True).exists()


def gtin_of(product):
    from .models import ItemUnit
    b = (product.barcode or '').strip()
    if b.isdigit() and len(b) in (8, 12, 13, 14):
        return b.zfill(14)
    iu = ItemUnit.objects.filter(product=product, is_active=True).exclude(barcode='').first()
    b = (iu.barcode if iu else '') or ''
    return b.zfill(14) if b.isdigit() and len(b) in (8, 12, 13, 14) else ''


def after_post(doc, moves):
    """the events of a posted document's movements of tracked items (one per serial number, one per batch otherwise)"""
    from .models import TraceEvent
    st = _settings()
    if not st.track_trace:
        return 0
    n = 0
    for m in moves:
        if not (m.lot or m.serial) or not tracked(m.product):
            continue
        k = event_kind(doc, m.qty)
        if k is None:
            continue
        TraceEvent.objects.create(regime=st.track_trace, kind=k, date=m.date, product=m.product, gtin=gtin_of(m.product), serial=m.serial, lot=m.lot,
                                  expiry=m.expiry, qty=abs(Decimal(m.qty)), doc=doc, partner=doc.partner if doc.partner_id else None,
                                  partner_gln=getattr(doc.partner, 'gln', '') if doc.partner_id else '', own_gln=st.gln or '')
        n += 1
    return n


def before_undo(doc):
    """deleting or reopening a posting: its events not sent yet go; an exported or sent event stops it (cancel it with the regulator first)"""
    from .models import TraceEvent
    from .services import InvError
    out = TraceEvent.objects.filter(doc=doc, status__in=('exported', 'sent', 'error'))
    if out.exists():
        raise InvError(f'{out.count()} track and trace event(s) of {doc.number} were {", ".join(sorted({e.get_status_display().lower() for e in out}))} – '
                       'cancel them with the regulator first, then mark them cancelled here.')
    TraceEvent.objects.filter(doc=doc, status='to_send').delete()   # cancelled ones stay as the history


@transaction.atomic
def mark(events, status, ref='', user=None):
    from django.utils import timezone
    n = 0
    for e in events:
        e.status, e.reference, e.done_at = status, (ref or e.reference)[:60], timezone.now()
        e.save(update_fields=['status', 'reference', 'done_at'])
        n += 1
    return n


def _settings():
    from .services import settings
    return settings()
