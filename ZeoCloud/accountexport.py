"""v1.107.2 (QA 11/16) – Account › Export all data: every company of a ZEO Cloud account as an export file (.zeoc).

The file is the same as `zeo_export_company` makes: every table and row of the company, its uploaded files, its users (without
passwords), roles and settings. It can be kept as the customer's copy, or installed on the customer's own server
(`python manage.py zeo_import_company <file>`, the on-premise import) – the way from ZEO Cloud to on-premise.
Made in the background (one company after another); the owner downloads each file for 7 days (Adept staff too).
Offered before an unpaid or cancelled account's data is deleted, and at any time on the account page.
"""
import logging
import os
import threading
import time
from datetime import datetime, timezone as dt_timezone

from django.core import signing
from django.core.cache import cache
from django.utils import timezone

log = logging.getLogger(__name__)
SALT = 'zeo.cloud.account-export'
KEEP_DAYS = 7


def root():
    from .lifecycle import backup_root
    return os.path.join(os.path.dirname(backup_root()), 'exports')


def folder(acc):
    return os.path.join(root(), f'account-{acc.pk}')


def _state_key(acc):
    return f'zeo:cloud:export:{acc.pk}'


def state(acc):
    st = cache.get(_state_key(acc)) or {}
    files = []
    f = folder(acc)
    if os.path.isdir(f):
        for n in sorted(os.listdir(f)):
            p = os.path.join(f, n)
            if n.endswith('.zeoc') and os.path.isfile(p):
                made = os.path.getmtime(p)
                if made < time.time() - KEEP_DAYS * 86400:
                    continue
                files.append({'name': n, 'size': os.path.getsize(p), 'made': datetime.fromtimestamp(made, tz=dt_timezone.utc).isoformat(),
                              'token': signing.dumps({'a': acc.pk, 'n': n}, salt=SALT)})
    return {'running': bool(st.get('running')), 'step': st.get('step', ''), 'errors': st.get('errors', []), 'files': files,
            'started': st.get('started'), 'keep_days': KEEP_DAYS}


def start(acc, by=None):
    """Export every live company of the account in a background thread. False when one is already running."""
    k = _state_key(acc)
    if (cache.get(k) or {}).get('running'):
        return False
    cache.set(k, {'running': True, 'step': '', 'errors': [], 'started': timezone.now().isoformat()}, 6 * 3600)
    t = threading.Thread(target=_run, args=(acc.pk, getattr(by, 'pk', None)), daemon=True)
    t.start()
    return True


def _run(acc_id, by_id):
    from django.db import connection
    from .lifecycle import state_of
    from .models import Account, AccountCompany
    from .services import event
    acc = Account.objects.get(pk=acc_id)
    k = _state_key(acc)
    errors = []
    f = folder(acc)
    os.makedirs(f, exist_ok=True)
    os.chmod(f, 0o700)
    for n in os.listdir(f):   # older files are replaced by this export
        if n.endswith('.zeoc') or n.endswith('.part'):
            try:
                os.remove(os.path.join(f, n))
            except OSError:
                pass
    done = []
    try:
        for l in AccountCompany.objects.filter(account=acc).select_related('company'):
            comp = l.company
            if state_of(comp.schema_name) == 'deleted':
                continue
            cache.set(k, {'running': True, 'step': comp.name, 'errors': errors, 'started': (cache.get(k) or {}).get('started')}, 6 * 3600)
            out = os.path.join(f, f'{comp.schema_name}-{timezone.localtime():%Y%m%d-%H%M}.zeoc')
            try:
                _export_one(comp.schema_name, l.db_alias or '', out + '.part')
                os.replace(out + '.part', out)
                done.append(comp.name)
            except Exception as e:   # noqa: BLE001 – the next company still goes
                log.exception('account export %s', comp.schema_name)
                errors.append(f'{comp.name}: {str(e)[:200]}')
                try:
                    os.remove(out + '.part')
                except OSError:
                    pass
            finally:
                connection.set_schema_to_public()
        event(acc, 'export', f'Export of all data – {len(done)} companies' + (f'; not exported: {"; ".join(errors)}' if errors else ''), None)
    finally:
        cache.set(k, {'running': False, 'step': '', 'errors': errors, 'started': (cache.get(k) or {}).get('started')}, 7 * 86400)
        connection.close()


def _export_one(schema, db_key, out):
    from ZeoAdmin.management.commands.zeo_export_company import export_company
    if db_key:   # a company in the account's own database: the export reads that database
        from django.conf import settings
        from . import dbrouting
        params = dbrouting.params_of(db_key, settings.DATABASES['default'])
        with dbrouting.pin(db_key):
            export_company(schema, out, passwords=False, files=True, db_params=params)
    else:
        export_company(schema, out, passwords=False, files=True)


def file_of(token):
    """(path, name) of a download token, or (None, None)."""
    try:
        d = signing.loads(token, salt=SALT, max_age=KEEP_DAYS * 86400)
    except signing.BadSignature:
        return None, None, None
    from .models import Account
    acc = Account.objects.filter(pk=d.get('a')).first()
    if acc is None:
        return None, None, None
    name = os.path.basename(str(d.get('n') or ''))
    p = os.path.join(folder(acc), name)
    return (p if os.path.isfile(p) else None), name, acc
