"""v1.107.2 (QA 17, L-06) – Adept remote support on this server, from the command line (the same as Settings → Licence → Adept
remote support). Only the client's server administrator runs it: it is their consent.

  python manage.py zeo_support_access grant --hours 4 --reason "Ticket T-1234: payroll export"   prints a one-time password
  python manage.py zeo_support_access end                                                          ends it now
  python manage.py zeo_support_access list                                                         grants, sign-ins and ends
"""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Adept remote support on this server: grant (for a limited time), end, list – every grant and sign-in is written down.'

    def add_arguments(self, p):
        p.add_argument('what', choices=['grant', 'end', 'list'])
        p.add_argument('--hours', type=int, default=4)
        p.add_argument('--reason', default='')

    def handle(self, *a, **o):
        from ZeoLicence import support_access as SA
        from ZeoLicence.models import SupportAccess
        if o['what'] == 'grant':
            try:
                acc, pw = SA.grant(None, o['hours'], o['reason'])
            except SA.SupportAccessError as e:
                raise CommandError(str(e))
            self.stdout.write(self.style.SUCCESS(f'Adept support access granted until {acc.until:%Y-%m-%d %H:%M} UTC.'))
            self.stdout.write(f'Sign-in: {SA.USERNAME} ({SA.email()})   one-time password: {pw}')
            self.stdout.write('Give these to Adept. End it any time: python manage.py zeo_support_access end')
            return
        if o['what'] == 'end':
            n = SA.end(None)
            self.stdout.write(self.style.SUCCESS('Adept support access ended.' if n else 'There was no open access – the sign-in is off.'))
            return
        SA.expire_due()
        for x in SupportAccess.objects.all()[:50]:
            self.stdout.write(f'#{x.pk} {x.state:8} granted {x.granted_at:%Y-%m-%d %H:%M} by {x.granted_by_name} until {x.until:%Y-%m-%d %H:%M} – {x.reason}')
            for row in x.log or []:
                self.stdout.write(f'      {row.get("at")}  {row.get("what")}  {row.get("ip", "")}')
