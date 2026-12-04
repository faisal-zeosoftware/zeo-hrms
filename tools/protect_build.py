"""v1.106.12 (QA 15 – source-code protection on client servers): a copy of zeo-hrms without the Python source.

    python tools/protect_build.py /tmp/zeo-hrms-protected            # from the zeo-hrms folder, with the Python the server runs

Every .py file is compiled to .pyc next to it (the "legacy" layout that Python imports without the source) and the .py is left
out of the copy. Kept as source: manage.py (four lines, starts the program), the migrations folders (Django reads them as files)
and nothing else. Left out: tests/, tools/ (this script, the developer tools), .env, media/, staticfiles/, __pycache__, .git.

Notes
* Build with the SAME Python version as the client server (3.12 → 3.12): a .pyc runs only on the version that made it.
  The script writes PYTHON-VERSION into the copy; on another version Python stops with "bad magic number".
* .pyc stops casual reading and copying of the code; it is not encryption – a determined person can decompile it. For stronger
  protection use a commercial obfuscator (e.g. PyArmor) on top, and keep the licence check (ZeoLicence) on.
* Updates: build the protected copy of each new version and replace the folder (keep .env and media/).
"""
import compileall
import os
import shutil
import sys

SKIP_DIRS = {'tests', 'tools', 'media', 'staticfiles', '__pycache__', '.git', 'node_modules', '.pytest_cache', 'print_cache'}
SKIP_FILES = {'.env', 'dump.rdb', 'celerybeat-schedule'}
KEEP_SOURCE = {'manage.py'}


def build(src, dst):
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    if os.path.exists(dst):
        sys.exit(f'{dst} exists – give a new folder.')
    n_py = n_kept = 0
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (rel == '.' and d.startswith('.'))]
        out = os.path.join(dst, rel) if rel != '.' else dst
        os.makedirs(out, exist_ok=True)
        in_migrations = os.sep + 'migrations' in os.sep + rel or rel.endswith('migrations')
        for f in files:
            if f in SKIP_FILES or f.endswith(('.pyc', '.pyo')):
                continue
            s = os.path.join(root, f)
            if f.endswith('.py') and not in_migrations and not (rel == '.' and f in KEEP_SOURCE):
                d = os.path.join(out, f + 'c')
                ok = compileall.compile_file(s, quiet=1, legacy=True, force=True, optimize=0)
                if not ok:
                    sys.exit(f'Could not compile {s}')
                shutil.move(s + 'c', d)
                n_py += 1
            else:
                shutil.copy2(s, os.path.join(out, f))
                n_kept += 1
    with open(os.path.join(dst, 'PYTHON-VERSION'), 'w') as fh:
        fh.write(f'{sys.version_info[0]}.{sys.version_info[1]}\n')
    print(f'{n_py} Python files compiled (no source), {n_kept} other files copied → {dst}')
    print(f'Runs only on Python {sys.version_info[0]}.{sys.version_info[1]}. Copy .env and media/ from the old folder.')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    build(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), sys.argv[1])
