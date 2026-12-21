"""1.107.2 – unit checks of the QA 1/16 fixes on 1.107.1 (nothing is kept: the records made are rolled back):

    ZEO_TEST_SCHEMA=<company with Accounting and Inventory> python manage.py shell < tests/release_1_107_2_qa01_test.py

B107-01 Duplicate: a code too short for "-COPY" (a currency's ISO code) is not copied – it became "OPY", a currency nobody knows;
        a value chosen from a list keeps a valid choice ("accessory" became "cessory-COPY"); a long code keeps its start.
B107-02 No migration depends on "the latest" migration of another app (an update stopped with InconsistentMigrationHistory as soon as
        that app had one more migration, e.g. made on the server by makemigrations).
B107-03 `manage.py check` has no warning; `check --deploy` has no OAuth 2.0 (RFC 9700) warning.
B107-04 The new texts have Arabic.
"""
import glob
import io
import json
import os

from django.core.management import call_command
from django.db import transaction
from django_tenants.utils import schema_context

S = os.environ.get('ZEO_TEST_SCHEMA') or 'falconridgecontractingllcdemo'
R = []


def check(name, ok, info=''):
    R.append((name, bool(ok), str(info)[:300]))
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'  -> {str(info)[:300]}'))


class Rollback(Exception):
    pass


# ---------------------------------------------------------------- B107-01 Duplicate
from django.db import models as M   # noqa: E402
from zeo.appkit.views import copy_text_ok, copy_text, dup_possible, copy_values   # noqa: E402
from zeo.appkit.engine import REGISTRY   # noqa: E402

three = M.CharField(max_length=3, unique=True)
check('B107-01a a 3-character code has no room for -COPY', not copy_text_ok(three))
listed = M.CharField(max_length=20, choices=[('accessory', 'Accessory')])
check('B107-01b a value chosen from a list never takes -COPY', not copy_text_ok(listed))
fifty = M.CharField(max_length=50, unique=True)
v = copy_text('X' * 48, fifty)
check('B107-01c a long code keeps its start and the mark fits', v == 'X' * 45 + '-COPY' and len(v) == 50, v)
check('B107-01d the second copy is -COPY2', copy_text('AB-12', fifty, 2) == 'AB-12-COPY2', copy_text('AB-12', fifty, 2))

with schema_context(S):
    try:
        with transaction.atomic():
            led = next((a for a in REGISTRY.values() if a.slug == 'zeo-ledger'), None)
            if led and 'currency' in led.regs:
                check('B107-01e Duplicate is not offered for a currency (its code is the 3-letter ISO code)', not dup_possible(led.regs['currency']))
            bad = []
            for app in REGISTRY.values():
                for kind, r in app.regs.items():
                    if not dup_possible(r):
                        continue
                    obj = r.model._default_manager.order_by('pk').first()
                    if obj is None:
                        continue
                    try:
                        d = copy_values(r, obj)
                    except Exception as e:   # noqa: BLE001
                        bad.append((app.slug, kind, repr(e)[:80]))
                        continue
                    for k, val in d.items():
                        try:
                            f = r.model._meta.get_field(k)
                        except Exception:   # noqa: BLE001
                            continue
                        if isinstance(f, (M.CharField, M.SlugField)) and isinstance(val, str) and val:
                            if f.choices and val not in {c[0] for c in f.flatchoices}:
                                bad.append((app.slug, kind, k, val, 'not a choice'))
                            if f.max_length and len(val) > f.max_length:
                                bad.append((app.slug, kind, k, val, 'too long'))
                            if f.unique and str(getattr(obj, k) or '') and not val.startswith(str(getattr(obj, k))[:3]):
                                bad.append((app.slug, kind, k, val, 'start of the code lost'))
            check('B107-01f every register with Duplicate: the copy has valid choices, fits, and keeps the start of its codes', not bad, bad[:5])
            raise Rollback()
    except Rollback:
        pass

# ---------------------------------------------------------------- B107-02 migrations
here = os.getcwd()
latest = [p for p in glob.glob(os.path.join(here, '*', 'migrations', '*.py')) if "'__latest__'" in open(p, encoding='utf-8').read()
          or '"__latest__"' in open(p, encoding='utf-8').read()]
check('B107-02 no migration depends on "the latest" migration of another app', not latest, latest)

# ---------------------------------------------------------------- B107-03 system check
out = io.StringIO()
try:
    call_command('check', fail_level='WARNING', stdout=out, stderr=out)
    check('B107-03a manage.py check: no warning', True)
except Exception as e:   # noqa: BLE001
    check('B107-03a manage.py check: no warning', False, str(e)[:300])
from django.core import checks as _ck   # noqa: E402
msgs = [m.id for m in _ck.run_checks(include_deployment_checks=True) if (m.id or '').startswith('oauth2_provider.')]
check('B107-03b check --deploy: no OAuth 2.0 (RFC 9700) warning', not msgs, msgs)

# ---------------------------------------------------------------- B107-04 Arabic, provider names
from Chatter.nav import RELEASES   # noqa: E402
ar = json.load(open(os.path.join(here, 'i18n', 'packs', 'ar.json'), encoding='utf-8'))['terms']
rel = next((x for x in RELEASES if x['version'] == '1.107.2'), None)
texts = ([rel['title']] + [t for _, a, b in rel['items'] for t in (a, b)]) if rel else []
check("B107-04a What's new 1.107.2 is there and every text has Arabic", rel and all(ar.get(t) for t in texts), [t for t in texts if not ar.get(t)])
for t in ('Uninstall', 'Partner of record', 'Average answer time', '{0} GB', 'Referral reward'):
    check(f'B107-04b Arabic for "{t}"', bool(ar.get(t)))
fails = [r for r in R if not r[1]]
print(f'{len(R) - len(fails)} / {len(R)} checks passed')
