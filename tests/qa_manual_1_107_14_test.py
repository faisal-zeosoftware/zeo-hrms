# v1.107.14 – manual entry test of 1.107.13 (README-UPDATE 264)
# Run: ZEO_TEST_SCHEMA=falcon python manage.py shell < tests/qa_manual_1_107_14_test.py
import os
from decimal import Decimal
from types import SimpleNamespace
from django.db import transaction
from django_tenants.utils import schema_context

SCHEMA = os.environ.get('ZEO_TEST_SCHEMA', 'falcon')
ok = fail = 0


def check(name, cond, extra=''):
    global ok, fail
    if cond:
        ok += 1; print('  ok  ', name)
    else:
        fail += 1; print('  FAIL', name, extra)


class Rollback(Exception):
    pass


with schema_context(SCHEMA):
    # 1: a withdrawn (Cancelled) loan is not running and owes nothing
    from PayrollPlus.loan_desk import loan_stage
    Z = Decimal('0')
    check('withdrawn loan stage is cancelled', loan_stage(SimpleNamespace(status='Cancelled'), Z, Decimal('5000')) == 'cancelled')
    check('approved loan stage unchanged', loan_stage(SimpleNamespace(status='Approved'), Z, Decimal('5000')) == 'approved')
    src = open(__import__('PayrollPlus.loan_desk', fromlist=['x']).__file__, encoding='utf-8').read()
    check('withdrawn loan has nothing left', "not in ('Rejected', 'Cancelled') else ZERO" in src)

    # 2: a rejected expense report keeps the amount claimed; nothing to reimburse
    from ExpenseManagement import services as S
    from ExpenseManagement.models import ExpenseReport, Expense
    r = ExpenseReport.objects.filter(expenses__isnull=False).distinct().first()
    if r is None:
        print('  (no expense report with lines in this company – the report check is skipped)')
    else:
        try:
            with transaction.atomic():
                claimed = sum((e.amount_aed or Z for e in r.expenses.all()), Z)
                r.status = 'rejected'; r.save(update_fields=['status'])
                r.expenses.update(status='rejected')
                S.recalc_report(r); r.refresh_from_db()
                check('rejected report keeps the amount claimed', r.total == S.money(claimed), (r.total, claimed))
                check('rejected report: nothing to reimburse', r.amount_to_reimburse == Z, r.amount_to_reimburse)
                raise Rollback
        except Rollback:
            pass

print(f'\n{ok} ok, {fail} failed')
