"""v1.106.2 – the filters of the Group dashboard and Group finance (and of their drill-down):
companies, period, branch, department, currency, documents expiring within N days, invoices / bills overdue by more than N days.

Branches and departments are matched by name, so "Dubai head office" picks the branch of that name in every company that has one.
"""
import datetime as dt
import hashlib
import json

from zeo.tz import today as _today

PERIODS = ('this_month', 'last_month', 'this_quarter', 'last_quarter', 'this_year', 'last_year', 'custom')
EXPIRY_DAYS = (7, 30, 60, 90)
OVERDUE_DAYS = (0, 30, 60, 90)


def _date(v):
    try:
        return dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        items = v
    else:
        items = str(v).split('|')    # names may hold commas: the list is separated by |
    return sorted({str(x).strip() for x in items if str(x).strip()})


def period_dates(period, d0=None, d1=None, today=None):
    t = today or _today()
    if period == 'last_month':
        e = t.replace(day=1) - dt.timedelta(days=1)
        return e.replace(day=1), e
    if period in ('this_quarter', 'last_quarter'):
        q0 = dt.date(t.year, 3 * ((t.month - 1) // 3) + 1, 1)
        if period == 'this_quarter':
            return q0, t
        e = q0 - dt.timedelta(days=1)
        return dt.date(e.year, 3 * ((e.month - 1) // 3) + 1, 1), e
    if period == 'this_year':
        return t.replace(month=1, day=1), t
    if period == 'last_year':
        return dt.date(t.year - 1, 1, 1), dt.date(t.year - 1, 12, 31)
    if period == 'custom' and d0 and d1:
        return (d0, d1) if d0 <= d1 else (d1, d0)
    return t.replace(day=1), t     # this month


class Filters:
    def __init__(self, params=None):
        p = params or {}
        get = (lambda k: p.get(k)) if hasattr(p, 'get') else (lambda k: None)
        self.period = get('period') if get('period') in PERIODS else 'this_month'
        self.d0, self.d1 = period_dates(self.period, _date(get('from')), _date(get('to')))
        if self.period == 'custom' and not (_date(get('from')) and _date(get('to'))):
            self.period = 'this_month'
        self.companies = _list(get('companies'))
        self.branches = _list(get('branches'))
        self.departments = _list(get('departments'))
        cur = (get('currency') or '').strip().upper()[:3]
        self.currency = cur if len(cur) == 3 and cur.isalpha() else ''
        try:
            n = int(get('expiry_days') or 30)
        except (TypeError, ValueError):
            n = 30
        self.expiry_days = n if n in EXPIRY_DAYS else 30
        try:
            n = int(get('overdue_days') or 0)
        except (TypeError, ValueError):
            n = 0
        self.overdue_days = n if n in OVERDUE_DAYS else 0
        self.today = _today()

    # ---------------------------------------------------------------- derived
    @property
    def default_period(self):
        return self.period == 'this_month'

    @property
    def as_at(self):
        """balances and 'on leave' are read on the last day of the period (today for a period that is still running)"""
        return min(self.d1, self.today)

    @property
    def year_start(self):
        return self.d1.replace(month=1, day=1)

    @property
    def hr_scoped(self):
        return bool(self.branches or self.departments)

    def key(self):
        """the part of a cache key that changes with the filters (not the companies: each company is cached by itself)"""
        raw = json.dumps([self.d0.isoformat(), self.d1.isoformat(), self.branches, self.departments, self.expiry_days, self.overdue_days,
                          self.today.isoformat()])
        return hashlib.md5(raw.encode()).hexdigest()[:12]

    def as_json(self):
        return {'period': self.period, 'from': self.d0.isoformat(), 'to': self.d1.isoformat(), 'as_at': self.as_at.isoformat(),
                'companies': self.companies, 'branches': self.branches, 'departments': self.departments, 'currency': self.currency,
                'expiry_days': self.expiry_days, 'overdue_days': self.overdue_days}

    # ---------------------------------------------------------------- applying
    def pick(self, group):
        """the group with only the chosen companies (all when none is chosen; unknown ones ignored)"""
        if not self.companies:
            return group
        comps = [c for c in group['companies'] if c.schema_name in self.companies]
        return dict(group, companies=comps or group['companies'])

    def employees(self, qs, prefix=''):
        """an employee queryset (or one related to employees through prefix, e.g. 'employee__') narrowed to the branches / departments"""
        if self.branches:
            qs = qs.filter(**{f'{prefix}emp_branch_id__branch_name__in': self.branches})
        if self.departments:
            qs = qs.filter(**{f'{prefix}emp_dept_id__dept_name__in': self.departments})
        return qs

    def rows(self, rows):
        """report rows (with 'branch' and 'department' columns) narrowed to the branches / departments"""
        if not self.hr_scoped:
            return rows
        b, d = set(self.branches), set(self.departments)
        return [r for r in rows if (not b or (r.get('branch') or '') in b) and (not d or (r.get('department') or '') in d)]

    def expiring(self, rows):
        """documents (rows of the 'documents' report) expired or expiring within expiry_days – the current copy only.
        v1.106.2 fix: the report lists every document whatever the dates, so the dashboard counted valid ones too."""
        out = []
        for r in rows:
            d = r.get('days_left')
            if isinstance(d, (int, float)) and d <= self.expiry_days and (r.get('current') or 'Yes') != 'No':
                out.append(r)
        return out

    @property
    def overdue_before(self):
        """invoices and bills due before this day are overdue (by more than overdue_days)"""
        return self.today - dt.timedelta(days=self.overdue_days)
