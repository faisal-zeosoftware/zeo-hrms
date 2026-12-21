# v1.107.10 – manual entry test of 1.107.9 (README-UPDATE 260)
# Run: ZEO_TEST_SCHEMA=falcon python manage.py shell < tests/qa_manual_1_107_10_test.py
import os
from django_tenants.utils import schema_context
from rest_framework.test import APIRequestFactory, force_authenticate

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA', 'falcon')
ok = fail = 0


def check(name, cond, extra=''):
    global ok, fail
    if cond:
        ok += 1; print('  ok  ', name)
    else:
        fail += 1; print('  FAIL', name, extra)


with schema_context(SCHEMA):
    from django.contrib.auth import get_user_model
    from rest_framework.permissions import IsAuthenticated
    from calendars.views import LvRejectionViewset, LeaveTypeviewset
    U = get_user_model()
    plain = U.objects.filter(is_superuser=False, is_active=True).first()
    f = APIRequestFactory()

    # 1, 2: reasons and leave types are readable by any signed-in user; writing keeps its own right
    for vs, name in ((LvRejectionViewset, 'rejection reasons'), (LeaveTypeviewset, 'leave types')):
        v = vs(); v.request = f.get('/'); v.format_kwarg = None
        check(f'{name}: reading needs only a sign-in', [type(p) for p in v.get_permissions()] == [IsAuthenticated])
        v.request = f.post('/')
        check(f'{name}: adding keeps its own permission', IsAuthenticated not in [type(p) for p in v.get_permissions()])
    if plain:
        req = f.get('/'); force_authenticate(req, user=plain)
        r = LeaveTypeviewset.as_view({'get': 'list'})(req)
        check('leave types list for a plain user answers 200', r.status_code == 200, r.status_code)

    # 3: asset counts – auditors see theirs, other employees an empty list (no 403)
    from ZeoAssets import app as AM
    reg = AM.app.regs['audit']
    check('asset counts can be opened by any employee', reg.public is not None)

    # 4: payslip shows hours for a leave counted in hours
    src = open(__import__('PrintTemplates.contexts', fromlist=['x']).__file__, encoding='utf-8').read()
    check('payslip leave rows know hour-based leave', "unit', 'days') == 'hours'" in src)

print(f'\n{ok} ok, {fail} failed')
