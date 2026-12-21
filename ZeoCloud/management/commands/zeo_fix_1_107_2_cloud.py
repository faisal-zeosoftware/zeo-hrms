"""v1.107.2 (QA 11/16) – once after updating to 1.107.2.

    python manage.py zeo_fix_1_107_2_cloud            # dry run: what it would change in each company
    python manage.py zeo_fix_1_107_2_cloud --apply

1. The password of each company's mail server (Settings › E-mail configuration) was kept as plain text in the database; it is now
   kept encrypted (key from ZEO_SECRET_KEY). New and edited passwords are encrypted already; this encrypts the ones saved before.
   Keep ZEO_SECRET_KEY: a server with another key cannot read them (the password must then be typed again).
2. ZEO Cloud: accounts cancelled before 1.107.2 have no cancellation date, so the daily job never deletes their data. They are
   only listed – set the date in the console (Cancel again) when their data should follow the stated days.
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = '1.107.2: encrypt the saved mail server passwords; list cancelled cloud accounts without a cancellation date'

    def add_arguments(self, p):
        p.add_argument('--apply', action='store_true')

    def handle(self, *a, **o):
        from django.db import connection
        from django_tenants.utils import schema_context
        from UserManagement.models import company
        from EmpManagement.models import EmailConfiguration, SecretCharField
        n_rows = n_cos = 0
        for c in company.objects.exclude(schema_name='public').order_by('id'):
            try:
                with schema_context(c.schema_name):
                    with connection.cursor() as cur:
                        cur.execute('SELECT id FROM "EmpManagement_emailconfiguration" WHERE coalesce(email_host_password, \'\') <> \'\' '
                                    'AND email_host_password NOT LIKE %s', [SecretCharField.PREFIX + '%'])
                        ids = [r[0] for r in cur.fetchall()]
                    if not ids:
                        continue
                    n_cos += 1
                    n_rows += len(ids)
                    self.stdout.write(f'{c.schema_name}: {len(ids)} mail server password(s) to encrypt')
                    if o['apply']:
                        for x in EmailConfiguration.objects.filter(pk__in=ids):
                            EmailConfiguration.objects.filter(pk=x.pk).update(email_host_password=x.email_host_password)
            except Exception as e:   # noqa: BLE001 – a company without the table (being made) is skipped
                self.stdout.write(f'{c.schema_name}: skipped ({str(e)[:120]})')
        self.stdout.write(f'Mail server passwords: {n_rows} in {n_cos} companies ' + ('encrypted.' if o['apply'] else 'to encrypt (dry run – add --apply).'))
        try:
            from ZeoCloud.models import Account
            old = [x for x in Account.objects.filter(state='cancelled') if not (x.console_flags or {}).get('cancelled_on')]
            for x in old:
                self.stdout.write(f'Cancelled account without a cancellation date (its data is not deleted automatically): {x.pk} {x.name}')
        except Exception:   # noqa: BLE001 – not a ZEO Cloud server
            pass
