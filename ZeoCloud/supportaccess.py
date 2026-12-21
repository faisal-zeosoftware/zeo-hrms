"""v1.107.2 (QA 11/16) – Adept support opens a customer's company only with the customer's consent.

* A company administrator grants access on Help & support › Support access: for 1 – 72 hours, view only (default) or view
  and change, with a reason. They can end it at any time; it ends by itself at the time given.
* Without an active grant, Adept staff (console users) are refused in a ZEO Cloud customer company, as any other login
  that is not a user of the company. Companies that are not linked to a cloud account (Adept's own, the template) are not touched.
* Every change Adept makes, and every page it reads (once per page per 10 minutes), is logged; the customer sees the grants and
  the visits on the same page, the console sees the open grants (Console › Support).
"""
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

MAX_HOURS = 72
CK = 'zeo:cloud:sa:{}'


def active(schema):
    """The active SupportAccess of a company (cached 30 s), or None."""
    from .models import SupportAccess
    k = CK.format(schema)
    hit = cache.get(k)
    if hit == 0:
        return None
    now = timezone.now()
    if hit:
        a = SupportAccess.objects.filter(pk=hit, ended_at__isnull=True, until__gt=now).first()
        if a:
            return a
    a = (SupportAccess.objects.filter(company__schema_name=schema, ended_at__isnull=True, until__gt=now)
         .order_by('-until').first())
    cache.set(k, a.pk if a else 0, 30)
    return a


def forget(schema):
    cache.delete(CK.format(schema))


def grant(comp, user, hours, reason='', read_only=True):
    from .models import SupportAccess
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        hours = 0
    if hours < 1 or hours > MAX_HOURS:
        raise ValueError('Hours: enter 1 to 72.')
    now = timezone.now()
    SupportAccess.objects.filter(company=comp, ended_at__isnull=True, until__gt=now).update(ended_at=now, ended_by=user)
    a = SupportAccess.objects.create(company=comp, granted_by=user, reason=str(reason or '')[:300], read_only=bool(read_only),
                                     until=now + timedelta(hours=hours))
    forget(comp.schema_name)
    _event(comp, f'Support access granted to Adept until {timezone.localtime(a.until):%d/%m/%Y %H:%M} '
                 f'({"view only" if a.read_only else "view and change"}){": " + a.reason if a.reason else ""}', user)
    return a


def end(comp, user):
    from .models import SupportAccess
    now = timezone.now()
    n = SupportAccess.objects.filter(company=comp, ended_at__isnull=True, until__gt=now).update(ended_at=now, ended_by=user)
    forget(comp.schema_name)
    if n:
        _event(comp, 'Support access ended by the customer', user)
    return n


def _event(comp, text, user):
    try:
        from .services import link_of_schema, event
        link = link_of_schema(comp.schema_name)
        if link:
            event(link.account, 'support_access', f'{comp.name}: {text}', user)
    except Exception:   # noqa: BLE001 – the grant stands
        pass


def visit(access, user, request, status):
    """Log one request of Adept staff under a grant: every change; a read once per page per 10 minutes."""
    from .models import SupportVisit
    path = request.path[:300]
    if request.method in ('GET', 'HEAD'):
        k = f'zeo:cloud:sav:{access.pk}:{user.pk}:{path}'
        if cache.get(k):
            return
        cache.set(k, 1, 600)
    try:
        SupportVisit.objects.create(access=access, user=user, email=(getattr(user, 'email', '') or '')[:254], method=request.method[:8],
                                    path=path, status=status or 0)
    except Exception:   # noqa: BLE001
        pass


def as_json(a, visits=True):
    loc = timezone.localtime
    out = {'id': a.id, 'company': a.company.name if a.company_id else '', 'schema': a.company.schema_name if a.company_id else '',
           'granted_by': (a.granted_by.get_full_name() or a.granted_by.email) if a.granted_by_id else '',
           'reason': a.reason, 'read_only': a.read_only, 'starts_at': loc(a.starts_at).isoformat(), 'until': loc(a.until).isoformat(),
           'ended_at': loc(a.ended_at).isoformat() if a.ended_at else None,
           'ended_by': (a.ended_by.get_full_name() or a.ended_by.email) if a.ended_by_id else '',
           'active': a.ended_at is None and a.until > timezone.now()}
    if visits:
        out['visits'] = [{'at': loc(v.at).isoformat(), 'who': v.email, 'method': v.method, 'path': v.path, 'status': v.status}
                         for v in a.visits.all()[:200]]
    return out
