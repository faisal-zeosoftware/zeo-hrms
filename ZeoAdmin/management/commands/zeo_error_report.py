"""v1.106.16 (QA 16/16 item 12) – the daily error report by hand (the beat job zeoadmin-error-report sends it every morning).

    python manage.py zeo_error_report                      # yesterday, e-mailed to ZEO_ALERT_EMAILS
    python manage.py zeo_error_report --day 2026-12-04 --print   # one day, shown here only
"""
from datetime import date

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'The daily error report: errors with their bug references and slow requests (zeo/monitor.py)'

    def add_arguments(self, p):
        p.add_argument('--day', default='', help='YYYY-MM-DD (default: yesterday)')
        p.add_argument('--print', action='store_true', help='show the report here, do not e-mail it')

    def handle(self, *a, **o):
        from zeo.monitor import daily_report
        r = daily_report(date.fromisoformat(o['day']) if o['day'] else None, send=not o['print'])
        self.stdout.write(r['text'])
        if not o['print']:
            self.stdout.write(f"\nE-mailed to {r['mails']} address(es) (ZEO_ALERT_EMAILS).")
