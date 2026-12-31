"""v1.107.2 (QA 10/16 – backup and recovery) one company back to a backup, without touching the other companies of the server.

    python manage.py restore_company acme --from-backup /srv/zeo-backups/backup-20261205-013000 --check   # what would happen
    python manage.py restore_company acme --from-backup /srv/zeo-backups/backup-20261205-013000          # do it
    python manage.py restore_company --kept                                                             # the copies kept aside
    python manage.py restore_company acme --back zrs_20261205_1012_acme                                  # undo: the kept copy back

Before 1.107.2 a backup (zeo_backup) could only be restored as a whole – every company of the server went back to the night
before. A cloud customer who deleted a month of invoices by mistake meant everybody losing a day. Now:

1. the backup is checked (manifest; decrypted with ZEO_BACKUP_KEY into a private temporary folder when encrypted);
2. the company is closed – its users see "being moved – try again shortly" (ZEO Cloud), on premise stop ZEO first (the command says so);
3. its current data is kept aside under zrs_<date>_<schema> (for --back, dropped with --drop-kept after you have checked);
4. its schema – and only its schema – is restored from the database dump of the backup (pg_restore -n): the nightly whole-server
   backup and a company backup (zeo_backup --schema) both work;
5. its uploaded files come back from the backup (the files the registry gives for the company, its logo, media/<schema>/);
6. the company is opened again, its cached settings are forgotten.

A failure at 4 puts the kept data back – the company is never left without its data.
"""
import json
import os
import shutil
import subprocess
import tarfile
import tempfile

from django.conf import settings
from django.core.cache import cache
from django.db import connections
from django.utils import timezone

from . import owndb


class RestoreError(Exception):
    pass


def _db_of(schema):
    """the database key the company lives in ('' = main) and its connection parameters"""
    key = owndb.where_is(schema)
    return key, owndb._params(key)


def _dump_in(folder, key):
    """the dump file of the backup for that database (plain or .enc)"""
    m = json.load(open(os.path.join(folder, 'manifest.json')))
    names = [f['name'] for f in m.get('files', [])]
    want = f'db-{key or "default"}.dump'
    for n in (want, want + '.enc'):
        if n in names:
            return n, m
    dumps = [n for n in names if n.startswith('db-') and '.dump' in n]
    if len(dumps) == 1 and not key:   # a company backup of the main database
        return dumps[0], m
    raise RestoreError(f'The backup has no dump of the database the company is in ({want}). It has: {", ".join(dumps) or "none"}.')


def _plain(folder, name, tmp):
    """path of the plain file (decrypted into tmp when the backup is encrypted, checked against the manifest)"""
    if not name.endswith('.enc'):
        return os.path.join(folder, name)
    key = os.environ.get('ZEO_BACKUP_KEY') or getattr(settings, 'ZEO_BACKUP_KEY', '')
    if not key:
        raise RestoreError('The backup is encrypted – ZEO_BACKUP_KEY (the key it was made with) is needed.')
    from ZeoAdmin.backupcrypt import decrypt_stream
    m = json.load(open(os.path.join(folder, 'manifest.json')))
    meta = next(f for f in m['files'] if f['name'] == name)
    target = os.path.join(tmp, name[:-4])
    with open(target, 'wb') as fo:
        h = decrypt_stream(os.path.join(folder, name), key, fo)
    if h != meta.get('plain_sha256'):
        raise RestoreError(f'{name}: the decrypted file does not match the manifest – wrong key or a damaged backup.')
    return target


def _toc(dump, schema):
    """the entries of the dump for the schema (pg_restore --list)"""
    r = subprocess.run([owndb._tool('pg_restore'), '--list', dump], capture_output=True, text=True)
    if r.returncode != 0:
        raise RestoreError(f'pg_restore cannot read the dump: {r.stderr.strip()[:300]}')
    rows = [ln for ln in r.stdout.splitlines() if ln and not ln.startswith(';') and f' {schema} ' in ln]
    if not any(' SCHEMA - ' in ln and ln.rstrip().endswith(f' {schema}') or f'SCHEMA - {schema} ' in ln for ln in rows):
        raise RestoreError(f'The backup does not contain the company {schema}.')
    return rows


def _company_paths(schema):
    """the media paths of the company (relative to MEDIA_ROOT): the registry, its logo, media/<schema>/"""
    from ZeoCloud.models import MediaFile
    from UserManagement.models import company as Company
    paths = set(MediaFile.objects.filter(schema=schema).values_list('path', flat=True))
    c = Company.objects.filter(schema_name=schema).first()
    if c is not None and getattr(c, 'logo', None):
        paths.add(c.logo.name)
    return paths


def _files(folder, m, tmp, schema, check):
    """restore the company's files from files.tar.gz (company backup) or media.tar.gz (whole backup)"""
    names = [f['name'] for f in m.get('files', [])]
    arch = next((n for n in ('files.tar.gz', 'files.tar.gz.enc', 'media.tar.gz', 'media.tar.gz.enc') if n in names), None)
    if not arch:
        return 0, 'the backup has no uploaded files (a one-company backup takes them only with --company-files; a whole backup not with --no-media)'   # v1.107.23 (P3) it always said "made with --no-media"
    root = os.path.realpath(str(settings.MEDIA_ROOT))
    want = _company_paths(schema)
    path = _plain(folder, arch, tmp)
    n = 0
    with tarfile.open(path, 'r:gz') as t:
        for mem in t.getmembers():
            if not mem.isfile():
                continue
            rel = mem.name.split('/', 1)[1] if mem.name.startswith('media/') else mem.name
            if not (rel in want or rel.startswith(f'{schema}/') or arch.startswith('files.')):
                continue
            dst = os.path.realpath(os.path.join(root, rel))
            if not dst.startswith(root + os.sep):
                continue   # never outside the media folder
            n += 1
            if check:
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with t.extractfile(mem) as src, open(dst + '.zrs', 'wb') as fo:
                shutil.copyfileobj(src, fo)
            os.replace(dst + '.zrs', dst)
    return n, arch


def _forget(schema):
    from . import services as S
    try:
        S.forget(schema)
    except Exception:   # noqa: BLE001
        pass
    try:
        cache.delete_pattern(f'*{schema}*')
    except Exception:   # noqa: BLE001 – not Redis: the cached entries expire by themselves
        pass



def still_running(key):
    """v1.107.15 (QA 10/16 retest on 1.107.14): with --stopped ZEO must really be stopped. A restore while gunicorn / Celery still ran
    stopped half-way with "pg_restore failed … could not create unique index Chatter_recordlog_pkey … is duplicated" (a running ZEO
    wrote into the company being loaded); with another table it could have mixed a live write into the restored data. '' when no other
    program is connected to the database, else what is connected."""
    try:
        mine = []   # the connections of this command itself (Django may hold more than one)
        for c in connections.all():
            if getattr(c, 'connection', None) is not None:
                try:
                    with c.cursor() as cur:
                        cur.execute('select pg_backend_pid()')
                        mine.append(cur.fetchone()[0])
                except Exception:   # noqa: BLE001
                    pass
        with owndb.conn(key).cursor() as cur:
            cur.execute("select count(*), string_agg(distinct coalesce(nullif(application_name, ''), host(client_addr), 'local socket'), ', ') "
                        "from pg_stat_activity where datname = current_database() and pid <> pg_backend_pid() and backend_type = 'client backend' "
                        "and not (pid = any(%s))", [mine or [0]])
            n, who = cur.fetchone()
    except Exception:   # noqa: BLE001 – cannot tell: as before
        return ''
    return f'{n} other connection(s) to the database ({who})' if n else ''


def _must_be_stopped(key):
    busy = still_running(key)
    if busy:
        raise RestoreError(f'ZEO still seems to be running: {busy}. Stop gunicorn, the Celery worker and Celery beat (and close other '
                           'database sessions), then run again with --stopped. Nothing was changed.')

def restore(schema, folder, check=False, files=True, out=print, stopped=False):
    if not owndb.SAFE.match(schema or ''):
        raise RestoreError('Unusual company (schema) name.')
    if not os.path.isfile(os.path.join(folder, 'manifest.json')):
        raise RestoreError(f'{folder} is not a backup folder (no manifest.json).')
    key, p = _db_of(schema)
    if not owndb.schema_exists(key, schema):
        raise RestoreError(f'There is no company {schema} on this server – a deleted one comes back with restore_company {schema}, '
                           'a company of another server with cloud_import_company.')
    from ZeoCloud.models import AccountCompany
    link = AccountCompany.objects.filter(company__schema_name=schema).first()
    if link is None and not (check or stopped):
        raise RestoreError('This company is not on a ZEO Cloud account, so it cannot be closed for its users: stop ZEO (gunicorn, Celery) '
                           'first and run again with --stopped.')
    if link is None and stopped and not check:
        _must_be_stopped(key)
    tmp = tempfile.mkdtemp(prefix='zeo-restore-')
    os.chmod(tmp, 0o700)
    try:
        name, m = _dump_in(folder, key)
        dump = _plain(folder, name, tmp)
        toc = _toc(dump, schema)
        tables = sum(1 for ln in toc if ' TABLE DATA ' in ln)
        out(f'Backup {os.path.basename(folder.rstrip("/"))} (ZEO {m.get("zeo_version") or m.get("version", "?")}, {(m.get("made_at") or m.get("time") or "")[:19]} UTC): company {schema} '
            f'with {tables} tables in {name}.')
        if check:
            nf, arch = _files(folder, m, tmp, schema, True) if files else (0, 'not asked')
            out(f'Would restore: {tables} tables, {nf} uploaded files ({arch}). Nothing changed.')
            return {'tables': tables, 'files': nf, 'checked': True}
        kept = f'zrs_{timezone.now():%Y%m%d_%H%M}_{schema}'[:63]
        c = owndb.conn(key)
        if link is not None:
            out('Closing the company (its users see "being moved – try again shortly")')
            link.moving = True
            link.save(update_fields=['moving'])
            _forget(schema)
            import time
            time.sleep(int(os.environ.get('ZEO_RESTORE_SETTLE', '5') or 5))   # every server process sees it closed
        try:
            with c.cursor() as cur:
                cur.execute(f'ALTER SCHEMA "{schema}" RENAME TO "{kept}"')
                cur.execute(f'CREATE SCHEMA "{schema}"')   # pg_restore -n restores what is IN the schema, not the schema itself
            out(f'Current data kept aside as {kept}')
            r = subprocess.run([owndb._tool('pg_restore'), *owndb._pg_args(p), '-d', p['NAME'], '-n', schema, '--no-owner', '--no-privileges',
                                '--exit-on-error', dump], env=owndb._pg_env(p), capture_output=True, text=True, timeout=6 * 3600)
            if r.returncode != 0:
                with c.cursor() as cur:
                    cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
                    cur.execute(f'ALTER SCHEMA "{kept}" RENAME TO "{schema}"')
                raise RestoreError(f'pg_restore failed – the company keeps its current data: {(r.stderr or r.stdout).strip()[:600]}')
            out(f'Restored {tables} tables of {schema} from the backup')
            nf, arch = _files(folder, m, tmp, schema, False) if files else (0, 'not asked')
            out(f'Uploaded files restored: {nf} ({arch})')
        finally:
            _forget(schema)
            if link is not None:
                link.moving = False
                link.save(update_fields=['moving'])
                out('Company open again')
        for alias in list(connections):   # the other connections of this process see the restored schema afresh
            try:
                connections[alias].close()
            except Exception:   # noqa: BLE001
                pass
        return {'tables': tables, 'files': nf, 'kept': kept}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)   # the plain copy of the company's data


def kept_copies():
    out = []
    for key in [''] + [d.key for d in __import__('ZeoCloud.models', fromlist=['DatabaseServer']).DatabaseServer.objects.filter(state='ready')]:
        try:
            with owndb.conn(key).cursor() as cur:
                cur.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'zrs\\_%' ORDER BY 1")
                out += [(key, r[0]) for r in cur.fetchall()]
        except Exception:   # noqa: BLE001
            pass
    return out


def back(schema, kept, out=print, stopped=False):
    """undo a restore: the kept copy becomes the company again (the restored data is dropped)"""
    if not (owndb.SAFE.match(schema or '') and owndb.SAFE.match(kept or '') and kept.startswith('zrs_') and kept.endswith(schema)):
        raise RestoreError('Give the company and one of its kept copies (restore_company --kept).')
    key, _p = _db_of(schema)
    if not owndb.schema_exists(key, kept):
        raise RestoreError(f'There is no kept copy {kept}.')
    from ZeoCloud.models import AccountCompany
    link = AccountCompany.objects.filter(company__schema_name=schema).first()
    if link is None and not stopped:
        raise RestoreError('Stop ZEO first and run again with --stopped (the company is not on a ZEO Cloud account).')
    if link is None:
        _must_be_stopped(key)
    if link is not None:
        link.moving = True
        link.save(update_fields=['moving'])
        _forget(schema)
    try:
        with owndb.conn(key).cursor() as cur:
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            cur.execute(f'ALTER SCHEMA "{kept}" RENAME TO "{schema}"')
    finally:
        _forget(schema)
        if link is not None:
            link.moving = False
            link.save(update_fields=['moving'])
    out(f'{schema} is back to the data kept as {kept}.')


def drop_kept(kept, out=print):
    if not (owndb.SAFE.match(kept or '') and kept.startswith('zrs_')):
        raise RestoreError('Only a kept copy (zrs_…) can be dropped this way.')
    for key, name in kept_copies():
        if name == kept:
            with owndb.conn(key).cursor() as cur:
                cur.execute(f'DROP SCHEMA "{kept}" CASCADE')
            out(f'{kept} dropped.')
            return
    raise RestoreError(f'There is no kept copy {kept}.')
