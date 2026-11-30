"""v1.105.4 – the chart of accounts of a new company: the full standard chart of its country and industry (default), or only the accounts
the settings need – the company renames and adds the rest itself (user request 29 Nov: "Do you want COA as per UAE standard to be load or
blank with only settings COA … you will rename and add by yourself").

"Only what the settings need" keeps
  * the accounts of the Accounting set-up roles (receivable, payable, VAT, PDC, retained earnings, opening equity, exchange, rounding,
    suspense, corporate tax, default sales and purchase accounts …) and the mapped ones of Settings › Accounting › Accounts,
  * the accounts of the journals (cash, bank, card) and of the VAT / GST codes,
  * the accounts the apps ticked for the company post to by default (Inventory stock and cost of sales, GRNI, the payroll accounts …),
  * the headings above them;
and removes the others. The country's VAT codes, journals and settings stay as they are.
"""
import logging
import os
import re

log = logging.getLogger(__name__)

APP_DIRS = {'accounting': ('ZeoLedger', 'ZeoAccounting'), 'sales': ('ZeoSales',), 'purchase': ('ZeoPurchase',), 'inventory': ('ZeoInventory',),
            'pos': ('ZeoPOS',), 'manufacturing': ('ZeoMfg',), 'jobcosting': ('ZeoJobCost',), 'garage': ('ZeoGarage',), 'assets': ('ZeoAssets',),
            'property': ('ZeoProperty',), 'hrms': ('ZeoPayroll', 'ZeoHR'), 'payroll': ('ZeoPayroll',)}
_CODE = re.compile(r"""['"](\d{4,6})['"]""")


def _codes_in(dirs):
    from django.conf import settings
    base = str(getattr(settings, 'BASE_DIR', '') or os.getcwd())
    out = set()
    for d in dirs:
        root = os.path.join(base, d)
        for r, _, fs in os.walk(root):
            if 'migrations' in r or '__pycache__' in r:
                continue
            for f in fs:
                if f.endswith('.py') and not f.startswith(('packs', 'pack_', 'chart', 'demo', 'test')):   # not the charts themselves
                    try:
                        out |= set(_CODE.findall(open(os.path.join(r, f), encoding='utf-8', errors='ignore').read()))
                    except OSError:
                        pass
    return out


def needed(keys):
    """the account codes the settings and the chosen apps need"""
    from ZeoLedger import services as LS
    from ZeoLedger.models import GLAccount, Journal, Tax
    keep = set(LS.ROLE_CODES.values()) | {str(v) for v in (LS.settings().accounts or {}).values() if v} | {'3000'}   # + share capital
    for m in (Journal, Tax):
        for f in m._meta.concrete_fields:
            if getattr(f, 'related_model', None) is GLAccount:
                keep |= set(m.objects.exclude(**{f.attname: None}).values_list(f'{f.name}__code', flat=True))
    dirs = set()
    for k in list(keys or []) + ['accounting']:
        dirs |= set(APP_DIRS.get(k, ()))
    keep |= _codes_in(sorted(dirs))
    keep.discard(None)
    return keep


def make_minimal(keys):
    """remove the accounts not needed (a new company: nothing has been posted). Returns (kept, removed)."""
    from django.db.models import ProtectedError
    from ZeoLedger.models import GLAccount
    keep = needed(keys)
    have = {a.code: a for a in GLAccount.objects.all()}
    # the headings above a kept account stay
    for code in list(keep):
        a = have.get(code)
        while a is not None and a.parent_id:
            a = a.parent
            keep.add(a.code)
    removed = 0
    for a in sorted(have.values(), key=lambda x: (-len(x.code), x.code)):   # children before their headings
        if a.code in keep:
            continue
        try:
            a.delete()
            removed += 1
        except ProtectedError:   # used by a set-up record: kept
            keep.add(a.code)
    return len([c for c in have if c in keep]), removed
