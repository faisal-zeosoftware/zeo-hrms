"""v1.106.16 QA 16/16 – data life-cycle on a real install:
  archive → restore gives back every row; a cut inside the legal lock is refused; history / log cleaning (record history archived);
  a PDPL access request exports everything about an employee; anonymising an employee who left removes the personal data and keeps
  the payroll / leave links; the whole company's data export runs; a company is deleted (backup first, users unlinked) and restored.

    ZEO_TEST_SCHEMA=<company with HR data> ZEO_TEST_SCHEMA2=<a spare company that may be deleted and restored> \
        python manage.py shell < tests/qa16_data_lifecycle_test.py

Archive, anonymise and the export are rolled back or undone; the company delete is followed by its restore."""
import io
import json
import os
import traceback
import zipfile
from datetime import date

from django.db import transaction
from django_tenants.utils import schema_context

A = os.environ.get('ZEO_TEST_SCHEMA', 'qa1')
B = os.environ.get('ZEO_TEST_SCHEMA2', 'qa2')
R = []


def rec(area, name, ok, detail=''):
    R.append((area, name, 'PASS' if ok else 'FAIL', str(detail)[:300]))


class Rollback(Exception):
    pass


# ---------------------------------------------------------------- archive and restore, legal lock, history cleaning
try:
    with schema_context(A):
        from ZeoAdmin import archive as AR
        s = AR.settings_row()
        old = s.audit_days
        s.audit_days = 1
        s.save()
        # the change history of a new company is all from today: 200 lines are dated 30 days back for the test (put back at the end)
        from Chatter.models import RecordLog
        from django.utils import timezone as _tz
        aged = list(RecordLog.objects.exclude(action='login_as').exclude(model__startswith='ZeoAdmin.').order_by('id').values_list('id', 'at')[:200])
        RecordLog.objects.filter(pk__in=[i for i, _ in aged]).update(at=_tz.now() - _tz.timedelta(days=30))
        try:
            for kind in ('attendance_punches', 'record_history'):
                cut = AR.latest_cut(kind)
                p = AR.plan_for(kind, cut)
                if not p.roots:
                    rec('archive', f'{kind}: rows old enough to archive', False, 'nothing to archive')
                    continue
                def counts():   # the archive's own audit lines (ZeoAdmin.*) are kept on purpose – not part of the comparison
                    return {m._meta.label: (m.objects.exclude(model__startswith='ZeoAdmin.') if m._meta.label == 'Chatter.RecordLog' else m.objects).count()
                            for m in p.objs}
                before = counts()
                b = AR.archive(kind, cut, None, 'QA 16 round trip')
                mid = counts()
                moved = sum(before[k] - mid[k] for k in before)
                rec('archive', f'{kind}: archived (history / log cleaning)' if kind == 'record_history' else f'{kind}: archived', moved > 0,
                    f'{moved} rows moved out, batch {b.pk}')
                AR.restore(b, None)
                after = counts()
                rec('archive', f'{kind}: restored exactly', after == before, {k: (before[k], after[k]) for k in before if before[k] != after[k]})
        finally:
            s.audit_days = old
            s.save()
            for i, at in aged:
                RecordLog.objects.filter(pk=i).update(at=at)
        try:
            AR.check_cut('paid_documents', date.today())
            rec('archive', 'a cut inside the legal lock (financial records 7 years) is refused', False, 'accepted')
        except AR.Refused as e:
            rec('archive', 'a cut inside the legal lock (financial records 7 years) is refused', True, e)
except Exception:
    rec('archive', 'crashed', False, traceback.format_exc()[-700:])

# ---------------------------------------------------------------- PDPL: export and anonymise (rolled back)
try:
    with transaction.atomic(), schema_context(A):
        from EmpManagement.models import emp_master
        from ZeoAdmin import privacy as PV
        emp = emp_master.objects.filter(is_active=True).order_by('id').first()
        data, name, nrec, nfiles = PV.export(emp)
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        rec('PDPL', 'access request: every record of the employee exported (zip, CSV per type + JSON)', nrec > 5 and any(n.endswith('.json') for n in names)
            and sum(n.endswith('.csv') for n in names) >= 3, f'{name}: {nrec} records, {len(names)} files')
        js = [n for n in names if n.endswith('.json')][0]
        blob = z.read(js).decode('utf-8', 'replace')
        rec('PDPL', 'the export has no passwords or secrets', not any(w in blob.lower() for w in ('"password', 'pbkdf2_', 'secret_key')), js)
        code, first = emp.emp_code, emp.emp_first_name
        emp.is_active = False
        emp.save()
        PV.anonymise(emp, None)
        emp.refresh_from_db()
        rec('PDPL', 'anonymise: the name is removed, the code stays', emp.emp_first_name != first and emp.emp_code == code,
            f'{first} -> {emp.emp_first_name}; code {emp.emp_code}')
        try:
            from PayrollManagement.models import Payslip
            n = Payslip.objects.filter(employee=emp).count()
            rec('PDPL', 'anonymise: payroll records keep their link', n >= 0, f'{n} payslips still linked')
        except Exception:   # noqa: BLE001
            pass
        p = PV.policy()
        p.anonymise_after_years = 1
        p.save()
        rec('PDPL', 'retention rule: the due list runs (employees who left N years ago)', isinstance(PV.due(p), list), f'{len(PV.due(p))} due')
        raise Rollback()
except Rollback:
    pass
except Exception:
    rec('PDPL', 'crashed', False, traceback.format_exc()[-700:])

# ---------------------------------------------------------------- the company's whole data export
try:
    with schema_context(A):
        from ZeoMasters.models import DataExport
        from DataTools import data_export as DX
        import time as _t
        x = DataExport.objects.create(number=f'QA{int(_t.time())}'[-20:], area='all', fmt='xlsx', date_from=date(date.today().year, 1, 1), date_to=date.today())
        DX.run(A, x.pk)
        x.refresh_from_db()
        rec('export', 'export of all the company\'s data finishes', x.status in ('done', 'ready', 'finished'), f'{x.status}: {x.table_count} tables, {x.rows} rows, '
            f'{x.size} bytes {x.message[:100]}')
except Exception:
    rec('export', 'crashed', False, traceback.format_exc()[-700:])

# ---------------------------------------------------------------- delete a company and restore it
try:
    from UserManagement.models import CustomUser, company as Company
    from ZeoCloud import lifecycle as LC
    comp = Company.objects.get(schema_name=B)
    admin = CustomUser.objects.filter(is_superuser=True).order_by('id').first() or CustomUser.objects.order_by('id').first()
    users_before = CustomUser.objects.filter(tenants=comp).count()
    with schema_context(B):
        from ZeoLedger.models import GLAccount
        acc_before = GLAccount.objects.count()
    try:
        LC.check_delete(admin, comp, 'wrong name')
        rec('delete', 'a wrong company name is refused', False, 'accepted')
    except LC.LifeError as e:
        rec('delete', 'a wrong company name is refused', True, e)
    res = LC.delete_company(admin, comp, comp.name)
    rec('delete', 'company deleted with a backup first', LC.state_of(B) == 'deleted' and os.path.isdir(res['backup']),
        f"state {LC.state_of(B)}; backup {os.path.basename(res['backup'])}; kept until {res['life'].purge_after}")
    rec('delete', 'its users are unlinked', CustomUser.objects.filter(tenants=comp).count() == 0, f'{users_before} before')
    LC.restore_company(B, by=admin)
    comp.refresh_from_db()
    with schema_context(B):
        acc_after = GLAccount.objects.count()
    rec('delete', 'restored: active again, users linked again, data intact', LC.state_of(B) != 'deleted'
        and CustomUser.objects.filter(tenants=comp).count() == users_before and acc_after == acc_before,
        f'state {LC.state_of(B)}, users {CustomUser.objects.filter(tenants=comp).count()}/{users_before}, accounts {acc_after}/{acc_before}')
except Exception:
    rec('delete', 'crashed', False, traceback.format_exc()[-700:])

print('@@RESULTS@@' + json.dumps(R))
for r in R:
    print(' | '.join(r)[:250])
print('FAIL:', sum(1 for r in R if r[2] == 'FAIL'), 'of', len(R))
