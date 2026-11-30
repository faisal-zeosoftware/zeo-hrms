"""v1.83.2.3 cash position and forecast (#158): the balance of every bank and cash account at any future date, by day, week or month (13 weeks
by default), from today's book balance plus what is known to come in and go out – post-dated cheques, loan instalments and deposits, customer
invoices and supplier bills when due (moved by how late each partner paid in the last 12 months), VAT and corporate tax, the payroll (the last
run's net pay each month), pension contributions, recurring entries and forecast entries (one-time or repeating, growing by a % a year, done when
the actual posts). Dates move off weekends and public holidays; firm / likely / possible scenarios; alerts below the minimum cash with funding
from the bank facilities; the forecast kept to measure its accuracy; Excel with formulas and a scheduled e-mail."""
import io
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum

from . import services as S
from .models import (CashForecast, Document, EntryLine, FixedDeposit, ForecastEntry, ForecastSnapshot, Journal, Loan, Payment, Recurring)

D0 = Decimal(0)
r2 = S.r2
LEVEL = {'firm': 1, 'likely': 2, 'possible': 3}
SCEN = {'firm': 1, 'likely': 2, 'all': 3}


def bank_journals():
    return list(Journal.objects.filter(kind__in=('bank', 'cash'), is_active=True).exclude(account__isnull=True).exclude(account_kind='gateway')
                .select_related('account').order_by('code'))


# ------------------------------------------------------------------ calendar
def holidays(d0, d1):
    out = set()
    try:
        from calendars.models import holiday
        for h in holiday.objects.filter(start_date__lte=d1, end_date__gte=d0, restricted=False):
            d = h.start_date
            while d <= h.end_date:
                out.add(d)
                d += timedelta(days=1)
    except Exception:   # noqa: BLE001 – the HR calendar is optional
        pass
    return out


def working_day(d, hol):
    """Saturday, Sunday (the UAE weekend since 2022) and public holidays move to the next working day"""
    while d.weekday() >= 5 or d in hol:
        d += timedelta(days=1)
    return d


def add_period(d, rep, k):
    if rep == 'weekly':
        return d + timedelta(weeks=k)
    if rep == 'monthly':
        return S.add_months(d, k)
    if rep == 'quarterly':
        return S.add_months(d, 3 * k)
    if rep == 'yearly':
        return S.add_months(d, 12 * k)
    return d


# ------------------------------------------------------------------ learned payment delays
def delays(sale=True, on=None):
    """per partner: how many days after the due date it paid, weighted by amount, over the last 12 months (0 when on time or early)"""
    on = on or date.today()
    from .models import Allocation
    q = Allocation.objects.filter(payment__status__in=('posted', 'cleared'), payment__date__gte=on - timedelta(days=365), payment__date__lte=on,
                                  doc__kind__in=('invoice',) if sale else ('bill',)).select_related('payment', 'doc')
    tot, wt = defaultdict(lambda: D0), defaultdict(lambda: D0)
    for a in q:
        due = a.doc.due_date or a.doc.date
        late = max(0, ((a.payment.cheque_date if a.payment.method == 'cheque' and a.payment.cheque_date else a.payment.date) - due).days)
        tot[a.doc.partner_id] += Decimal(late) * a.amount
        wt[a.doc.partner_id] += a.amount
    return {k: int((tot[k] / wt[k]).to_integral_value()) for k in wt if wt[k]}


# ------------------------------------------------------------------ what comes in and goes out
def items(on, end, scenario='likely', learn=True):
    """[{date, amount (+ in, − out), category, source, certainty, journal (id or None), ref}] after `on` up to `end` (overdue items: the next day)"""
    out = []
    lvl = SCEN.get(scenario, 2)

    def add(d, amt, cat, src, cert, j=None, ref=''):
        if LEVEL[cert] > lvl or not amt:
            return
        out.append({'date': max(d, on + timedelta(days=1)), 'amount': r2(amt), 'category': cat, 'source': src, 'certainty': cert, 'journal': j, 'ref': ref,
                    'overdue': d <= on})
    # post-dated cheques held
    for p in Payment.objects.filter(status='pdc', cheque_date__lte=end).select_related('partner'):
        sign = 1 if p.kind == 'receipt' else -1
        add(p.cheque_date, sign * r2(p.amount * (p.rate or 1)), 'Post-dated cheques', f'{p.number} {p.partner} – cheque {p.cheque_no}', 'firm', p.journal_id, p.number)
    # loans: instalments not yet posted; fixed deposits maturing
    for ln in Loan.objects.filter(status='active'):
        sign = -1 if ln.direction == 'taken' else 1
        for x in ln.schedule:
            d = date.fromisoformat(x['date'])
            if not x.get('entry') and d <= end:
                add(d, sign * Decimal(x['payment']), 'Loans', f'{ln.number} {ln.name} – instalment {x["no"]}', 'firm', ln.journal_id, ln.number)
    from . import treasury as TR
    for fd in FixedDeposit.objects.filter(status='placed', maturity__lte=end):
        add(fd.maturity, fd.principal + TR.fd_interest(fd, fd.start, fd.maturity), 'Deposits', f'{fd.number} {fd.reference} matures', 'firm', fd.journal_id, fd.number)
    # customer invoices and supplier bills (open balance, in the company currency), moved by the partner's usual delay
    dl_in, dl_out = (delays(True, on), delays(False, on)) if learn else ({}, {})
    for doc in Document.objects.filter(status__in=('posted', 'part_paid'), balance__gt=0).select_related('partner'):
        due = doc.due_date or doc.date
        sign = S.doc_sign(doc)   # an invoice comes in, a credit note goes back; a bill goes out, a debit note comes back
        amt = r2(doc.balance * (doc.rate or 1))
        if doc.kind in ('invoice', 'credit'):
            d = due + timedelta(days=dl_in.get(doc.partner_id, 0))
            add(d, sign * amt, 'Customers', f'{doc.number} {doc.partner}', 'likely', None, doc.number)
        else:
            d = due + timedelta(days=dl_out.get(doc.partner_id, 0))
            add(d, -sign * amt, 'Suppliers', f'{doc.number} {doc.partner}', 'likely', None, doc.number)
    # VAT: what is owed now is paid 28 days after the end of the current return period; corporate tax 9 months after the year end
    try:
        vs, ve = S.vat_period(on)
        vat = -(S.balance(S.account('vat_out'), on) + S.balance(S.account('vat_in'), on) + S.balance(S.account('vat_settle'), on))
        if vat > 0:
            add(ve + timedelta(days=28), -vat, 'VAT', f'VAT {vs:%d/%m/%Y}–{ve:%d/%m/%Y}', 'likely')
    except S.LedgerError:
        pass
    try:
        ct = -S.balance(S.account('ct_payable'), on)
        if ct > 0:
            y = S.fiscal_year_of(on, make=False)
            if y:
                add(S.add_months(y.end, 9), -ct, 'Corporate tax', 'Corporate tax payable', 'likely')
    except S.LedgerError:
        pass
    # payroll: the net pay of the last payroll journal, each month on the same day; pension contributions the month after
    sal = EntryLine.objects.filter(posted=True, account__code=(S.settings().accounts or {}).get('salaries_payable', '2300'), credit__gt=0,
                                   entry__source__in=('outbox', 'manual')).order_by('-date').first()
    if sal:
        tot = r2(EntryLine.objects.filter(entry=sal.entry, account=sal.account).aggregate(s=Sum('credit'))['s'] or D0)
        k, d = 1, S.add_months(sal.date, 1)
        while d <= end:
            if d > on:
                add(d, -tot, 'Payroll and WPS', f'Salaries (as {sal.entry.number})', 'firm')
            k += 1
            d = S.add_months(sal.date, k)
    pen = EntryLine.objects.filter(account__code='2330', posted=True)
    if pen.exists():
        pb = -S.balance(pen.first().account, on)
        if pb > 0:
            add(date(on.year, on.month, 15) if on.day < 15 else S.add_months(date(on.year, on.month, 15), 1), -pb, 'Payroll and WPS', 'Pension contributions payable', 'firm')
    # recurring entries that touch a bank or cash account
    bank_accs = {j.account_id: j.pk for j in bank_journals()}
    for rc in Recurring.objects.filter(is_active=True):
        net, jid = D0, None
        from .models import GLAccount
        for ln in rc.lines or []:
            a = GLAccount.objects.filter(code=str(ln.get('account') or '')).first()
            if a and a.pk in bank_accs:
                net += Decimal(str(ln.get('debit') or 0)) - Decimal(str(ln.get('credit') or 0))
                jid = bank_accs[a.pk]
        if net:
            d, k = rc.next_date, 0
            step = {'month': 'monthly', 'quarter': 'quarterly', 'year': 'yearly'}.get(rc.every, 'monthly')
            while d <= end and (not rc.end_date or d <= rc.end_date):
                add(d, net, 'Recurring entries', rc.name, 'firm', jid, rc.name)
                k += 1
                d = add_period(rc.next_date, step, k)
    # forecast entries
    for fe in ForecastEntry.objects.filter(is_active=True, first_date__lte=end):
        sign = 1 if fe.direction == 'in' else -1
        k, d = 0, fe.first_date
        while d <= end and (not fe.until or d <= fe.until):
            years = Decimal((d - fe.first_date).days) / 365
            amt = r2(fe.amount * (1 + Decimal(fe.growth_pct) / 100) ** int(years))
            if not _done(fe, d, amt, on):
                add(d, sign * amt, fe.get_category_display(), fe.name, fe.certainty, fe.journal_id, f'FE{fe.pk}')
            if fe.repeat == 'once':
                break
            k += 1
            d = add_period(fe.first_date, fe.repeat, k)
    return out


def _done(fe, d, amt, on):
    """a forecast occurrence is done when the actual is posted: a bank / cash line within 7 days containing the text, within 10 % of the amount;
    a past occurrence of a repeating entry is over (a one-time entry not yet done stays, as overdue)"""
    if fe.match_text and d <= on + timedelta(days=7) and _posted(fe, d, amt):
        return True
    return d <= on and fe.repeat != 'once'


def _posted(fe, d, amt):
    q = EntryLine.objects.filter(posted=True, account_id__in=[j.account_id for j in bank_journals()], date__gte=d - timedelta(days=7), date__lte=d + timedelta(days=7))
    q = q.filter(Q(description__icontains=fe.match_text) | Q(entry__narration__icontains=fe.match_text) | Q(entry__reference__icontains=fe.match_text))
    for ln in q:
        a = ln.debit if fe.direction == 'in' else ln.credit
        if a and abs(a - amt) <= amt / 10:
            return True
    return False


# ------------------------------------------------------------------ periods
def periods(on, granularity='week', n=13):
    """[(start, end)] after today: days, weeks (Monday to Sunday – the first one from tomorrow) or calendar months"""
    out = []
    s = on + timedelta(days=1)
    for _ in range(int(n)):
        if granularity == 'day':
            e = s
        elif granularity == 'month':
            e = S.add_months(date(s.year, s.month, 1), 1) - timedelta(days=1)
        else:
            e = s + timedelta(days=6 - s.weekday())
        out.append((s, e))
        s = e + timedelta(days=1)
    return out


def run(on=None, granularity='week', n=13, scenario='likely', learn=True, shift=True, buffer=D0):
    """the forecast: per period and account opening, receipts, payments and closing (closing = opening + receipts − payments), the items,
    the alerts below the minimum cash and the funding suggested from the bank facilities"""
    on = on or date.today()
    ps = periods(on, granularity, n)
    end = ps[-1][1]
    its = items(on, end, scenario, learn)
    hol = holidays(on, end + timedelta(days=15)) if shift else set()
    for x in its:
        if shift:
            x['date'] = working_day(x['date'], hol)
    js = bank_journals()
    accounts = [(j.pk, str(j)) for j in js] + [(None, 'Not yet assigned to an account')]
    opening = {j.pk: S.balance(j.account, on) for j in js}
    opening[None] = D0
    table, totals = [], []
    for s, e in ps:
        per = [x for x in its if s <= x['date'] <= e]
        t_open = sum(opening.values(), D0)
        t_in = t_out = D0
        for jid, name in accounts:
            rin = r2(sum((x['amount'] for x in per if x['journal'] == jid and x['amount'] > 0), D0))
            rout = r2(-sum((x['amount'] for x in per if x['journal'] == jid and x['amount'] < 0), D0))
            close = r2(opening[jid] + rin - rout)
            if jid is not None or rin or rout or opening[jid]:
                table.append({'start': s, 'end': e, 'account': name, 'journal': jid, 'opening': opening[jid], 'receipts': rin, 'payments': rout, 'closing': close})
            t_in += rin
            t_out += rout
            opening[jid] = close
        totals.append({'start': s, 'end': e, 'opening': r2(t_open), 'receipts': r2(t_in), 'payments': r2(t_out), 'closing': r2(t_open + t_in - t_out)})
    alerts = []
    if buffer:
        from .models import Facility
        from . import treasury as TR
        for t in totals:
            if t['closing'] < buffer:
                need = r2(buffer - t['closing'])
                fac = sorted(((f, TR.facility_use(f, on)['available']) for f in Facility.objects.filter(is_active=True)), key=lambda x: -x[1])
                sug = next((f'draw {need:,.2f} from {f} ({av:,.2f} available)' for f, av in fac if av >= need), 'no facility has enough available – arrange funding')
                alerts.append({'start': t['start'], 'end': t['end'], 'closing': t['closing'], 'short': need, 'suggestion': sug})
    return {'on': on, 'periods': totals, 'accounts': table, 'items': sorted(its, key=lambda x: (x['date'], -x['amount'])), 'alerts': alerts}


def run_for(fc, on=None):
    return run(on, fc.granularity, fc.periods, fc.scenario, fc.learn_delays, fc.shift_holidays, fc.buffer)


# ------------------------------------------------------------------ accuracy
def snapshot(fc, on=None):
    res = run_for(fc, on)
    rows = [{'start': t['start'].isoformat(), 'end': t['end'].isoformat(), 'receipts': str(t['receipts']), 'payments': str(t['payments']), 'closing': str(t['closing'])}
            for t in res['periods']]
    return ForecastSnapshot.objects.create(forecast=fc, made_on=res['on'], rows=rows)


def actual(d0, d1):
    """what actually came in and went out of the bank and cash accounts (transfers between them left out)"""
    accs = {j.account_id for j in bank_journals()}
    rin = rout = D0
    lines = EntryLine.objects.filter(posted=True, account_id__in=accs, date__gte=d0, date__lte=d1).select_related('entry')
    by_entry = defaultdict(list)
    for ln in lines:
        by_entry[ln.entry_id].append(ln)
    for eid, ls in by_entry.items():
        others = EntryLine.objects.filter(entry_id=eid).exclude(account_id__in=accs).exists()
        if not others:
            continue   # a transfer between the company's own accounts
        net = sum((x.debit - x.credit for x in ls), D0)
        if net > 0:
            rin += net
        else:
            rout -= net
    return r2(rin), r2(rout)


def accuracy(snap, upto):
    """each period of the snapshot that has ended: forecast against actual receipts and payments, and the accuracy % (100 − error %)"""
    out = []
    for r in snap.rows:
        s, e = date.fromisoformat(r['start']), date.fromisoformat(r['end'])
        if e > upto:
            continue
        ai, ao = actual(s, e)
        fi, fo = Decimal(r['receipts']), Decimal(r['payments'])
        err = abs(fi - ai) + abs(fo - ao)
        base = max(ai + ao, Decimal(1))
        out.append({'start': s, 'end': e, 'forecast_in': fi, 'actual_in': ai, 'forecast_out': fo, 'actual_out': ao,
                    'accuracy': r2(max(D0, 100 - err * 100 / base))})
    return out


# ------------------------------------------------------------------ Excel with formulas, e-mail
def excel(res, title='Cash forecast'):
    """the forecast in Excel: each period's closing is a formula (opening + receipts − payments) and each opening the closing before it"""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = 'Forecast'
    ws.append([title, f'at {res["on"]:%d/%m/%Y}'])
    ws.append(['From', 'To', 'Opening', 'Receipts', 'Payments', 'Closing'])
    for c in ws[2]:
        c.font = Font(bold=True)
    for i, t in enumerate(res['periods']):
        r = i + 3
        ws.append([t['start'], t['end'], float(t['opening']) if i == 0 else f'=F{r - 1}', float(t['receipts']), float(t['payments']), f'=C{r}+D{r}-E{r}'])
        for col in 'AB':
            ws[f'{col}{r}'].number_format = 'dd/mm/yyyy'
        for col in 'CDEF':
            ws[f'{col}{r}'].number_format = '#,##0.00'
    ws2 = wb.create_sheet('Accounts')
    ws2.append(['From', 'To', 'Account', 'Opening', 'Receipts', 'Payments', 'Closing'])
    for i, t in enumerate(res['accounts']):
        r = i + 2
        ws2.append([t['start'], t['end'], t['account'], float(t['opening']), float(t['receipts']), float(t['payments']), f'=D{r}+E{r}-F{r}'])
    ws3 = wb.create_sheet('Items')
    ws3.append(['Date', 'Amount', 'Category', 'Source', 'Certainty'])
    for x in res['items']:
        ws3.append([x['date'], float(x['amount']), x['category'], x['source'], x['certainty']])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def send(fc, on=None):
    """the forecast e-mailed with the Excel file (the company's mail settings)"""
    from django.core.mail import EmailMessage
    to = [x.strip() for x in (fc.email_to or '').split(',') if x.strip()]
    S.must(to, 'Enter who receives the forecast.', 'email_to')
    res = run_for(fc, on)
    low = min((t['closing'] for t in res['periods']), default=D0)
    body = (f'{fc.name} at {res["on"]:%d/%m/%Y}: lowest balance {low:,.2f}' + (f'; {len(res["alerts"])} period(s) below the minimum cash.' if res['alerts'] else '.'))
    m = EmailMessage(f'Cash forecast – {fc.name}', body, to=to)
    m.attach(f'cash-forecast-{res["on"]:%Y%m%d}.xlsx', excel(res, fc.name), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    m.send(fail_silently=False)
    fc.last_sent = res['on']
    fc.save(update_fields=['last_sent'])
    return len(to)


def daily(on=None):
    """nightly: the forecasts kept for accuracy each Monday, and e-mailed when asked"""
    on = on or date.today()
    n = 0
    for fc in CashForecast.objects.filter(is_active=True):
        if on.weekday() == 0 and not fc.snapshots.filter(made_on=on).exists():
            snapshot(fc, on)
        if fc.email_every and fc.email_to and fc.last_sent != on and (fc.email_every == 'daily' or on.weekday() == 0):
            try:
                send(fc, on)
                n += 1
            except Exception:   # noqa: BLE001 – a mail server problem does not stop the night jobs
                continue
    return n
