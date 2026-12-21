"""v1.107.2 (QA 10/16 – cloud) a company schema copied with pg_dump | psql instead of django_tenants' clone_schema.

clone_schema (a PL/pgSQL function) looks up every one of the ~1,500 tables through information_schema, which spans every company of
the database: each company on the server made the next copy slower. Measured on the test server: 37 s for the 1st cloud company, 161 s
for the 19th (26 schemas), and growing about 4–5 s per company – a new ZEO Cloud customer would wait 8 minutes at 100 companies and
25 at 300. pg_dump of one schema reads that schema only: the same copy takes about 30 s however many companies the server has, and
gives the same tables, indexes, constraints, sequences and rows (checked table by table).

The dump is streamed (never held in memory); the schema name is changed in the definitions only – the rows of COPY blocks are never
touched – and psql loads it in ONE transaction (-1): a failure leaves nothing behind. Without the PostgreSQL tools (or ZEO_SCHEMA_COPY=
clone) clone_schema is used as before.
"""
import os
import re
import shutil
import subprocess
import threading

from django.conf import settings


class CopyFailed(Exception):
    pass


def _tool(name):
    for d in (getattr(settings, 'ZEO_PG_BIN', ''), '/usr/lib/postgresql/16/bin', '/usr/lib/postgresql/17/bin', '/usr/lib/postgresql/15/bin',
              '/usr/bin', '/usr/local/bin'):
        if d and os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return shutil.which(name)


def available():
    if (os.environ.get('ZEO_SCHEMA_COPY', '') or '').lower() == 'clone':
        return False
    return bool(_tool('pg_dump') and _tool('psql'))


def _conn_args(db):
    p = db.settings_dict
    a, env = [], dict(os.environ)
    if p.get('HOST'):
        a += ['-h', str(p['HOST'])]
    if p.get('PORT'):
        a += ['-p', str(p['PORT'])]
    if p.get('USER'):
        a += ['-U', str(p['USER'])]
    if p.get('PASSWORD'):
        env['PGPASSWORD'] = str(p['PASSWORD'])
    return a, env, p['NAME']


SAFE = re.compile(r'^[a-z_][a-z0-9_]{0,62}$')


def copy_schema(source, dest, db=None, tables=None, progress=None):
    """source → dest in the database of `db` (default connection). tables: the number of tables (for progress(fraction))."""
    from django.db import connection
    db = db or connection
    if not (SAFE.match(source or '') and SAFE.match(dest or '')):
        raise CopyFailed('unusual schema name')
    args, env, name = _conn_args(db)
    word = re.compile(r'\b' + re.escape(source) + r'\b')
    dump = subprocess.Popen([_tool('pg_dump'), *args, '-d', name, '-n', source, '-Fp', '--no-owner', '--no-privileges'],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    load = subprocess.Popen([_tool('psql'), *args, '-d', name, '-q', '-1', '-v', 'ON_ERROR_STOP=1', '-X'],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
    errs = {}

    def drain(p, k):
        errs[k] = p.stderr.read().decode('utf-8', 'replace')
    t1 = threading.Thread(target=drain, args=(dump, 'dump'), daemon=True)
    t2 = threading.Thread(target=drain, args=(load, 'load'), daemon=True)
    t1.start(); t2.start()
    in_copy, done = False, 0
    try:
        for raw in dump.stdout:
            if in_copy:
                load.stdin.write(raw)
                if raw == b'\\.\n':
                    in_copy = False
                continue
            line = raw.decode('utf-8')
            if line.startswith('COPY '):
                in_copy = True
                done += 1
                if progress and tables:
                    progress(min(0.99, done / tables))
            if source in line:
                line = word.sub(dest, line)
            load.stdin.write(line.encode('utf-8'))
        load.stdin.close()
    except BrokenPipeError:
        pass
    rd, rl = dump.wait(), load.wait()
    t1.join(5); t2.join(5)
    if rd != 0 or rl != 0:
        raise CopyFailed(f'pg_dump {rd} / psql {rl}: {(errs.get("load") or errs.get("dump") or "").strip()[:600]}')
    return done


def clone(source, dest):
    """the fast copy when the PostgreSQL tools are there, else django_tenants' clone_schema (as before)"""
    if available():
        return copy_schema(source, dest)
    from django_tenants.clone import CloneSchema
    return CloneSchema().clone_schema(source, dest, clone_mode='DATA')
