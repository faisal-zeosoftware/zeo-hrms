"""v1.105.6 console: Settings (approval switch, enquiry e-mail) and Approvals (sign-ups, companies, databases and copies waiting)."""
from django.utils import timezone
from rest_framework.response import Response

from . import approvals as AP
from .views import ConsoleBase, tr


def settings_json(c):
    return {'approval_required': c.approval_required, 'enquiry_email': c.enquiry_email, 'tell_customer': c.tell_customer,
            'copy_trial_days': c.copy_trial_days, 'trial_one_company': c.trial_one_company, 'updated_at': c.updated_at.isoformat() if c.updated_at else None,
            'updated_by': getattr(c.updated_by, 'email', '') if c.updated_by_id else '',
            'fallback_email': ', '.join(AP.enquiry_to(c)) if not c.enquiry_email else '',
            # v1.107.0 trial rules and the alerts to Adept
            'trial_all_apps': c.trial_all_apps, 'trial_databases': c.trial_databases, 'alert_email': c.alert_email,
            'alerts': {k: bool((c.alerts or {}).get(k, True)) for k in _alert_kinds()}, 'alert_kinds': _alert_kinds(),
            'alert_to': ', '.join(_alert_to())}


def _alert_kinds():
    from .alerts import KINDS
    return KINDS


def _alert_to():
    from .alerts import to
    return to()


class ConsoleSettingsView(ConsoleBase):
    def get(self, request):
        return Response(settings_json(AP.conf()))

    def patch(self, request):
        c = AP.conf()
        d = request.data
        if 'approval_required' in d:
            c.approval_required = bool(d['approval_required'])
        if 'trial_one_company' in d:   # v1.105.7
            c.trial_one_company = bool(d['trial_one_company'])
        if 'tell_customer' in d:
            c.tell_customer = bool(d['tell_customer'])
        for k in ('trial_all_apps', 'trial_databases'):   # v1.107.0
            if k in d:
                setattr(c, k, bool(d[k]))
        if 'alert_email' in d:
            raw = str(d.get('alert_email') or '').strip()[:300]
            if [x for x in raw.replace(';', ',').split(',') if x.strip() and '@' not in x]:
                return Response({'detail': tr('Enter valid e-mail addresses, separated by commas.')}, status=400)
            c.alert_email = raw
        if isinstance(d.get('alerts'), dict):
            c.alerts = {k: bool(d['alerts'].get(k, (c.alerts or {}).get(k, True))) for k in _alert_kinds()}
        if 'enquiry_email' in d:
            raw = str(d.get('enquiry_email') or '').strip()[:300]
            bad = [x for x in raw.replace(';', ',').split(',') if x.strip() and '@' not in x]
            if bad:
                return Response({'detail': tr('Enter valid e-mail addresses, separated by commas.')}, status=400)
            c.enquiry_email = raw
        if 'copy_trial_days' in d:
            try:
                n = int(d['copy_trial_days'])
            except (TypeError, ValueError):
                n = 0
            if not 1 <= n <= 90:
                return Response({'detail': tr('Test copies work 1 to 90 days.')}, status=400)
            c.copy_trial_days = n
        if c.approval_required and not AP.enquiry_to(c):   # the address being saved, not the one in the database
            return Response({'detail': tr('Enter the enquiry e-mail address first – the sign-up details are sent there.')}, status=400)
        c.updated_by, c.updated_at = request.user, timezone.now()
        c.save()
        return Response(settings_json(c))


class ConsoleRequestsView(ConsoleBase):
    def get(self, request):
        from .models import CreationRequest
        qs = CreationRequest.objects.select_related('account', 'account__plan', 'requested_by', 'decided_by').order_by('-created_at')
        for r in CreationRequest.objects.filter(status='approved').exclude(job='')[:100]:   # Made / Failed when the job ended
            AP.refresh(r)
        st = request.GET.get('status') or 'pending'
        if st == 'approved':
            qs = qs.filter(status__in=('approved', 'done'))
        elif st != 'all':
            qs = qs.filter(status=st)
        rows = [AP.request_json(r) for r in qs[:300]]
        return Response({'requests': rows, 'pending': CreationRequest.objects.filter(status='pending').count(),
                         'approval_required': AP.approval_on()})


class ConsoleRequestView(ConsoleBase):
    def post(self, request, pk):
        from .models import CreationRequest
        from .services import LimitError
        r = CreationRequest.objects.select_related('account', 'account__plan').filter(pk=pk).first()
        if r is None:
            return Response({'detail': tr('Not found.')}, status=404)
        a = request.data.get('action')
        note = str(request.data.get('note') or '').strip()
        try:
            if a == 'approve':
                AP.approve(r, request.user, note)
            elif a == 'reject':
                AP.reject(r, request.user, note)
            else:
                return Response({'detail': tr('Approve or refuse.')}, status=400)
        except LimitError as e:
            return Response({'detail': str(e)}, status=409)
        except Exception as e:   # noqa: BLE001
            r.status, r.result = 'failed', str(e)[:300]
            r.save(update_fields=['status', 'result'])
            return Response({'detail': tr('It could not be made: {0}', str(e)[:200])}, status=500)
        return Response(AP.request_json(r))
