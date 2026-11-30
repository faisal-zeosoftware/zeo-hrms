"""v1.105.0 – the help workbooks of the demo data (DataTools/demo_export.py):

    ZEO_DEMO_RECORD=/tmp/rec python manage.py make_demo_data --level simple --industry CON --country AE --all-apps
    python manage.py demo_help_workbooks --schema <demo company schema> --record /tmp/rec --out <folder> --level simple [--guide] [--transactions]
"""
import os

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'The upload, step-by-step and transactions workbooks of a demo company made with ZEO_DEMO_RECORD.'

    def add_arguments(self, p):
        p.add_argument('--schema', required=True)
        p.add_argument('--record', required=True, help='the ZEO_DEMO_RECORD folder of the demo company')
        p.add_argument('--out', required=True)
        p.add_argument('--level', choices=['simple', 'heavy'], default='simple')
        p.add_argument('--upload-name', default='')
        p.add_argument('--guide', default='', help='file name of the step-by-step guide (made when given)')
        p.add_argument('--transactions', default='', help='file name of the transactions workbook (made when given)')

    def handle(self, *a, **o):
        from DataTools import demo_export as X
        os.makedirs(o['out'], exist_ok=True)
        name = o['upload_name'] or f'ZEO demo data – {o["level"]} – upload.xlsx'
        r = X.upload(o['schema'], o['record'], os.path.join(o['out'], name), o['level'])
        self.stdout.write(f'upload: {name} {r}')
        if o['transactions']:
            r = X.transactions(o['schema'], o['record'], os.path.join(o['out'], o['transactions']), 'ZEO Books – transactions of every screen (demo data)')
            self.stdout.write(f'transactions: {r["screens"]} screens, {r["transactions"]} transactions, under 10: {len(r["under_10"])}')
            for x in r['under_10']:
                self.stdout.write(f'  < 10: {x}')
        if o['guide']:
            r = X.guide(o['schema'], o['record'], os.path.join(o['out'], o['guide']), 'ZEO Books – manual setup, step by step')
            self.stdout.write(f'guide: {r}')
