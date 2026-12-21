"""v1.106.16 QA 16/16 – schema ↔ own database and duplicating a database (ZEO Cloud). Needs ZEO_CLOUD=true and a database user that may
create databases. Moves a spare company into its account's own database, checks every table and row, duplicates that database,
then moves the company back and removes what the test made.

    ZEO_CLOUD=true ZEO_TEST_SCHEMA2=<spare company> python manage.py shell < tests/qa16_cloud_db_test.py
"""
import os
import time
import traceback


B = os.environ.get('ZEO_TEST_SCHEMA2', 'qa2')
R = []


def rec(name, ok, detail=''):
    R.append((name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


def counts(key, schema):
    from ZeoCloud import owndb
    c = owndb.conn(key)
    with c.cursor() as cur:
        cur.execute("select table_name from information_schema.tables where table_schema=%s and table_type='BASE TABLE'", [schema])
        tabs = sorted(r[0] for r in cur.fetchall())
        out = {}
        for t in tabs:
            cur.execute(f'select count(*) from "{schema}"."{t}"')
            out[t] = cur.fetchone()[0]
    return out


try:
    from django.conf import settings
    assert settings.ZEO_CLOUD, 'run with ZEO_CLOUD=true'
    from UserManagement.models import company as Company
    from ZeoCloud import owndb
    from ZeoCloud.models import Account, AccountCompany, DatabaseServer, Plan
    comp = Company.objects.get(schema_name=B)
    plan = Plan.objects.filter(hosting='own').first() or Plan.objects.create(code='qa-premium', name='QA Premium', order=9, included_companies=1,
                                                                            max_companies=None, hosting='own')
    acc = Account.objects.create(name='QA own-database account', owner_email='owner@qa.test', plan=plan, state='active', hosting='own')
    AccountCompany.objects.filter(company=comp).delete()
    link = AccountCompany.objects.create(company=comp, account=acc)
    before = counts('', B)
    rows_before = sum(before.values())
    srv = owndb.create_own_db(acc)
    rec('own database created', srv.state == 'ready', f'{srv.key} {srv.name} {srv.state}')
    job = owndb.start_move(comp, srv.key, settle=0, run_now=True)
    link.refresh_from_db()
    rec('company moved from the shared schema into the own database', job.state == 'done' and link.db_alias == srv.key,
        f'job {job.state} {job.tables} tables {job.rows} rows; {job.error[:150]}')
    there = counts(srv.key, B)
    diff = {t: (before.get(t), there.get(t)) for t in set(before) | set(there) if before.get(t) != there.get(t)}
    rec('every table and row arrived', not diff, f'{len(there)} tables, {sum(there.values())} rows; differences {dict(list(diff.items())[:5])}')
    # duplicate the own database
    jid = owndb.start_duplicate_db(acc, srv.key, 'QA copy', neutralize=True)
    st = {}
    for _ in range(240):
        st = owndb.dup_status(jid) or {}
        if st.get('state') in ('done', 'failed', 'error'):
            break
        time.sleep(2)
    new = DatabaseServer.objects.filter(account=acc).exclude(pk=srv.pk).order_by('-id').first()
    rec('database duplicated (its companies copied into a new own database)', st.get('state') == 'done' and new is not None and new.state == 'ready',
        f"{st.get('state')} {st.get('error') or st.get('detail') or ''} -> {new.key if new else None}")
    copies = list(AccountCompany.objects.filter(account=acc, db_alias=new.key).select_related('company')) if new else []
    if copies:
        c2 = copies[0].company
        cc = counts(new.key, c2.schema_name)
        rec('the copy has the same tables and rows', len(cc) == len(there) and abs(sum(cc.values()) - sum(there.values())) <= max(50, rows_before // 100),
            f'{c2.schema_name}: {len(cc)} tables {sum(cc.values())} rows vs {len(there)} / {sum(there.values())}')
    # move back to the shared database
    back = owndb.start_move(comp, '', settle=0, run_now=True)
    link.refresh_from_db()
    again = counts('', B)
    diff2 = {t: (before.get(t), again.get(t)) for t in set(before) | set(again) if before.get(t) != again.get(t)}
    rec('moved back into the shared database, nothing lost', back.state == 'done' and link.db_alias == '' and not diff2,
        f'job {back.state}; differences {dict(list(diff2.items())[:5])}')
    # clean up what the test made: the copies, the own databases
    for l in AccountCompany.objects.filter(account=acc).exclude(company=comp).select_related('company'):
        try:
            with owndb.conn(l.db_alias).cursor() as cur:
                cur.execute(f'DROP SCHEMA IF EXISTS "{l.company.schema_name}" CASCADE')
        except Exception:   # noqa: BLE001
            pass
        co = l.company
        l.delete()
        # v1.107.2 the company record of the copy too – left behind it made migrate_schemas stop at a schema that no longer exists
        try:
            co.delete(force_drop=False)
        except Exception as ex:   # noqa: BLE001
            print('cleanup company', co.schema_name, ex)
    for s in DatabaseServer.objects.filter(account=acc):
        try:
            owndb.forget_db(s.key)
            with owndb.conn('').cursor() as cur:
                cur.execute(f'DROP DATABASE IF EXISTS "{s.name}" WITH (FORCE)')
        except Exception as ex:   # noqa: BLE001
            print('cleanup', s.name, ex)
except Exception:
    rec('script crashed', False, traceback.format_exc()[-1200:])

for r in R:
    print(' | '.join(r))
print('FAIL:', sum(1 for r in R if r[1] == 'FAIL'), 'of', len(R))
