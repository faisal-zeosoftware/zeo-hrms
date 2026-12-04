"""v1.106.13 QA 16/16 licence checks – Enterprise (ZeoLicence) and ZEO Cloud (ZeoCloud) middlewares with real requests; the licence
state is mocked, nothing is written. Run: python manage.py shell < tests/qa16_licence_test.py   (expects: FAIL: 0 of 21)"""
from types import SimpleNamespace as NS
from unittest import mock

from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory

rf = RequestFactory()
R = []


def ok(request):
    return HttpResponse('ok')


def chk(name, resp, want):
    R.append((name, resp.status_code, 'PASS' if resp.status_code == want else 'FAIL'))


# ---------------- Enterprise
from ZeoLicence import licence as L, middleware as LM  # noqa: E402
mw = LM.LicenceMiddleware(ok)
with mock.patch.object(L, 'edition_on', return_value=True), mock.patch.object(L, 'app_allowed', side_effect=lambda a: a not in ('pos', 'documents')), \
        mock.patch.object(L, 'current', return_value={'read_only': False, 'status': 'valid', 'message': ''}):
    chk('Ent: GET unlicensed POS refused', mw(rf.get('/zeo-pos/api/sessions/')), 423)
    chk('Ent: GET unlicensed Documents refused', mw(rf.get('/zeo-apps/dms/inbox/')), 423)
    chk('Ent: POST unlicensed POS refused', mw(rf.post('/zeo-pos/api/sessions/')), 423)
    chk('Ent: GET licensed Accounting allowed', mw(rf.get('/zeo-ledger/api/entries/')), 200)
    chk('Ent: POST licensed Accounting allowed', mw(rf.post('/zeo-ledger/api/entries/')), 200)
    chk('Ent: GET report of unlicensed POS refused', mw(rf.get('/zeo-pos/api/report/sales/')), 423)
with mock.patch.object(L, 'edition_on', return_value=True), mock.patch.object(L, 'app_allowed', side_effect=RuntimeError('db down')):
    chk('Ent: check error, POST refused (fail closed)', mw(rf.post('/zeo-ledger/api/entries/')), 503)
    chk('Ent: check error, GET still works', mw(rf.get('/zeo-ledger/api/entries/')), 200)
with mock.patch.object(L, 'edition_on', return_value=True), mock.patch.object(L, 'app_allowed', return_value=True), \
        mock.patch.object(L, 'current', return_value={'read_only': True, 'status': 'expired', 'message': 'licence ended'}):
    chk('Ent: read-only licence, GET allowed', mw(rf.get('/zeo-ledger/api/entries/')), 200)
    chk('Ent: read-only licence, POST refused', mw(rf.post('/zeo-ledger/api/entries/')), 423)
with mock.patch.object(L, 'edition_on', return_value=False):
    chk('Ent: edition off, all allowed', mw(rf.post('/zeo-pos/api/sessions/')), 200)

# ---------------- ZEO Cloud
import ZeoCloud.approvals as AP  # noqa: E402
from ZeoCloud import middleware as CM, services as CS  # noqa: E402
cm = CM.CloudMiddleware(ok)
link = NS(account=NS(pk=1), moving=False, db_alias='', company=NS(name='QA'))
state = {'pos': 'none', 'documents': 'none', 'sales': 'expired', 'inventory': 'active', 'accounting': 'active'}
old_schema = getattr(connection, 'schema_name', 'public')
connection.schema_name = 'qa_licence_test'
P = [mock.patch.object(CS, 'cloud_on', return_value=True), mock.patch.object(CS, 'link_of_schema', return_value=link),
     mock.patch.object(CS, 'status_of', return_value={'blocked': False, 'read_only': False}),
     mock.patch.object(CS, 'app_licence_state', side_effect=lambda a, app: state.get(app, 'active')),
     mock.patch.object(CS, 'is_platform_admin', return_value=True), mock.patch.object(CM, '_user', return_value=None),
     mock.patch.object(AP, 'test_copy', return_value=None)]
for p in P:
    p.start()
try:
    chk('Cloud: GET POS not in plan refused', cm(rf.get('/zeo-pos/api/sessions/')), 423)
    chk('Cloud: GET Documents not in plan refused', cm(rf.get('/zeo-apps/dms/inbox/')), 423)
    chk('Cloud: other /zeo-apps/ still open', cm(rf.get('/zeo-apps/api/apps/')), 200)
    chk('Cloud: GET Sales with ended licence allowed (read-only)', cm(rf.get('/zeo-sales/api/orders/')), 200)
    chk('Cloud: POST Sales with ended licence refused', cm(rf.post('/zeo-sales/api/orders/')), 423)
    chk('Cloud: POST Inventory with active licence', cm(rf.post('/zeo-inventory/api/docs/')), 200)
    state['inventory'] = 'expired'
    chk('Cloud: POST Inventory with ended licence refused', cm(rf.post('/zeo-inventory/api/docs/')), 423)
    state['accounting'] = 'none'
    chk('Cloud: GET Accounting not in plan refused', cm(rf.get('/zeo-ledger/api/entries/')), 423)
finally:
    for p in P:
        p.stop()
with mock.patch.object(CS, 'cloud_on', return_value=True), mock.patch.object(CS, 'link_of_schema', side_effect=RuntimeError('db down')), \
        mock.patch.object(CM, '_user', return_value=None):
    chk('Cloud: check error refused (fail closed)', cm(rf.get('/zeo-ledger/api/entries/')), 503)
with mock.patch.object(CS, 'cloud_on', return_value=False):
    chk('Cloud: cloud off, allowed', cm(rf.get('/zeo-pos/api/sessions/')), 200)
connection.schema_name = old_schema

for r in R:
    print(' | '.join(map(str, r)))
print('FAIL:', sum(1 for r in R if r[2] == 'FAIL'), 'of', len(R))
