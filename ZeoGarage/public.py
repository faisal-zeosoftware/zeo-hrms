"""v1.105.2 the garage's pages without a sign-in (the link is the key, as the Sales quotation acceptance): the customer's job page
(estimate approval line by line with the inspection photos, status, invoice and payment), the signature pages for the tablet at check-in
and delivery, the customer portal, the online booking page and the technician screen (employee code and PIN).
/zeo-garage/api/p/…/?schema=<company>"""
from datetime import datetime
from decimal import Decimal
from html import escape as e

from django.http import FileResponse, Http404, HttpResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from . import services as S
from . import services2 as S2
from .models import (EMIRATES, JOB_TYPES, OPEN, CustomerLink, GarageFile, Inspection, Job, JobLine, Reminder, Technician, TimeLog, TyreStorage, Vehicle)

CSS = """body{font-family:system-ui,Segoe UI,Arial,sans-serif;background:#f3f4f8;color:#1d2433;margin:0;padding:18px 12px}.c{max-width:820px;margin:auto;background:#fff;
border:1px solid #dfe2ea;border-radius:12px;padding:22px}h2{margin:0 0 6px}h3{margin:20px 0 8px}.m{color:#66708a;font-size:14px}table{width:100%;border-collapse:collapse;margin:10px 0}
td,th{border-bottom:1px solid #eceef4;padding:8px 6px;text-align:left;font-size:14px;vertical-align:top}th{background:#f0f2f8}.n{text-align:right}.msg{padding:12px;border-radius:8px;
background:#eef6ee;border:1px solid #cfe5cf;margin:12px 0}.err{background:#fbeeee;border-color:#efcaca}input,select,textarea{padding:10px;border:1px solid #cdd2dd;border-radius:7px;
width:100%;box-sizing:border-box;font-size:15px;margin:4px 0 10px}button,.b{display:inline-block;padding:12px 18px;border-radius:8px;border:0;margin:8px 8px 0 0;font-size:16px;
cursor:pointer;background:#e9ebf1;color:#1d2433;text-decoration:none}.a{background:#3b4bd8;color:#fff}.g{background:#1f8a4c;color:#fff}.r{background:#c0392b;color:#fff}
.st{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}.st span{padding:5px 9px;border-radius:14px;background:#eceef4;font-size:12px}.st .d{background:#d9f0e1}.st .cu{background:#3b4bd8;color:#fff}
.red{color:#c0392b;font-weight:600}.amber{color:#b9770e;font-weight:600}img.p{max-width:150px;border-radius:6px;margin:4px}canvas{border:1px dashed #9aa3b8;border-radius:8px;width:100%;
height:180px;touch-action:none;background:#fff}.big{font-size:20px;padding:18px 26px}.row{display:flex;gap:10px;flex-wrap:wrap}.row>*{flex:1;min-width:140px}"""
SIGN_JS = """<script>(function(){var c=document.getElementById('sig');if(!c)return;var x=c.getContext('2d'),d=false;function sz(){var r=c.getBoundingClientRect();c.width=r.width;c.height=r.height;
x.lineWidth=2.2;x.lineCap='round';x.strokeStyle='#111'}sz();function p(ev){var r=c.getBoundingClientRect(),t=ev.touches?ev.touches[0]:ev;return[t.clientX-r.left,t.clientY-r.top]}
function s(ev){d=true;var q=p(ev);x.beginPath();x.moveTo(q[0],q[1]);ev.preventDefault()}function m(ev){if(!d)return;var q=p(ev);x.lineTo(q[0],q[1]);x.stroke();ev.preventDefault()}
function u(){if(d){d=false;document.getElementById('sigdata').value=c.toDataURL('image/png')}}c.addEventListener('mousedown',s);c.addEventListener('mousemove',m);
window.addEventListener('mouseup',u);c.addEventListener('touchstart',s);c.addEventListener('touchmove',m);c.addEventListener('touchend',u);
var cl=document.getElementById('sigclear');if(cl)cl.onclick=function(){x.clearRect(0,0,c.width,c.height);document.getElementById('sigdata').value='';return false}})();</script>"""


def page(title, body, js=''):
    return HttpResponse(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        f'<title>{e(title)}</title><style>{CSS}</style></head><body><div class="c">{body}</div>{js}</body></html>')


def note(msg, err=False):
    return f'<div class="msg{" err" if err else ""}">{e(msg)}</div>' if msg else ''


def ws():
    return e(S.app().title or 'Garage')


def _data(request):
    return request.data if hasattr(request, 'data') else request.POST


class Public(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    zeo_access = False
    zeo_scope = False

    def ok(self):
        if not S.app().activated():
            raise Http404


def stages(job):
    from .app import STEPS
    lbl = dict(Job._meta.get_field('status').choices)
    cur = STEPS.index(job.status) if job.status in STEPS else (5 if job.status in ('parts', 'hold') else -1)
    return '<div class="st">' + ''.join(f'<span class="{"d" if i < cur else "cu" if i == cur else ""}">{e(lbl[s_])}</span>' for i, s_ in enumerate(STEPS)) + '</div>'


def _photos(job):
    ids = [job.pk]
    ins = list(job.inspections.values_list('pk', flat=True))
    fs = list(GarageFile.objects.filter(model='job', object_id=job.pk)) + list(GarageFile.objects.filter(model='inspection', object_id__in=ins))
    return [f for f in fs if (f.name or '').lower().rsplit('.', 1)[-1] in ('jpg', 'jpeg', 'png', 'webp', 'gif')]


def job_body(job, msg='', err=''):
    s = S2.st()
    cur = s.currency
    v = job.vehicle
    head = (f'<h2>{ws()} – job card {e(job.number)}</h2><p class="m">{e(str(job.customer))} · {e(str(v))} · {job.date:%d/%m/%Y}</p>' + stages(job) +
            (f'<p><b>{e(job.get_status_display())}</b>' + (f' – {e(job.hold_reason)}' if job.hold_reason else '') + '</p>'))
    body = head + note(msg) + note(err, True)
    asking = job.status in ('estimate', 'approval') or (job.status == 'checkin' and job.lines.filter(status='proposed').exists() and S.needs_approval(job))
    ins = job.inspections.filter(done=True).first()
    if ins:
        bad = [r for r in ins.results or [] if r.get('status') in ('red', 'amber')]
        if bad:
            body += '<h3>What we found</h3><table>' + ''.join(f'<tr><td class="{r["status"]}">{"Needs work now" if r["status"] == "red" else "Soon"}</td><td>{e(r.get("item", ""))}</td>'
                                                             f'<td>{e(r.get("note", ""))}</td></tr>' for r in bad) + '</table>'
    ph = _photos(job)
    if ph:
        body += '<div>' + ''.join(f'<a href="../../file/{e(job.public_token)}/{f.pk}/{S2._q()}"><img class="p" src="../../file/{e(job.public_token)}/{f.pk}/{S2._q()}" alt="photo"></a>'
                                  for f in ph[:12]) + '</div>'
    rows = ''
    for ln in job.lines.exclude(status='declined' if not asking else '__').order_by('id'):
        box = (f'<input type="checkbox" name="ok" value="{ln.pk}" style="width:auto" checked>' if asking and ln.status == 'proposed' else
               ('✓' if ln.status in ('approved', 'done') else '✗' if ln.status == 'declined' else ''))
        who = '' if ln.payer == 'customer' else f' <span class="m">({e(ln.get_payer_display())})</span>'
        rows += (f'<tr><td>{box}</td><td>{e(ln.description)}{who}</td><td class="n">{S.qn(ln.qty)}</td><td class="n">{ln.net + ln.vat:,.2f}</td></tr>')
    body += (f'<h3>{"Estimate – tick the work you approve" if asking else "Work"}</h3><table><tr><th></th><th>Work / part</th><th class="n">Qty</th><th class="n">Amount ({cur}, with VAT)</th></tr>'
             f'{rows}<tr><th></th><th>Total</th><th></th><th class="n">{job.total:,.2f}</th></tr>' +
             (f'<tr><td></td><td>You pay (the insurer pays {job.insurer_share:,.2f})</td><td></td><td class="n">{job.customer_share:,.2f}</td></tr>' if job.is_insurance else '') + '</table>')
    if asking:
        body += ('<form method="post"><input type="hidden" name="do" value="approve"><label>Your name<input name="name" required maxlength="80"></label>'
                 '<label>Your signature</label><canvas id="sig" role="img" aria-label="Signature box – sign with your finger or the mouse"></canvas><input type="hidden" id="sigdata" name="signature"><a href="#" id="sigclear" class="b">Clear</a>'
                 '<br><button class="a">Approve the ticked work</button><button class="r" name="do" value="decline_all">Decline all</button></form>')
    if job.invoice_numbers:
        bal = S.balance(job)
        body += f'<h3>Invoice</h3><p>{e(job.invoice_numbers)} – ' + (f'balance due <b>{cur} {bal:,.2f}</b>' if bal and bal > 0 else 'paid, thank you') + '</p>'
        p = S2.pay_link(job)
        if p and bal and bal > 0:
            body += (f'<a class="b g" href="{e(p)}">Pay online {cur} {bal:,.2f}</a><form method="post"><input type="hidden" name="do" value="paid">'
                     f'<label>Paid already? Your payment reference<input name="reference" maxlength="60"></label><input type="hidden" name="amount" value="{bal:.2f}">'
                     '<button>I have paid</button></form>')
    if job.status == 'ready' and not job.invoice_numbers and S2.pay_link(job):
        body += f'<a class="b g" href="{e(S2.pay_link(job))}">Pay online {cur} {(job.customer_share if job.is_insurance else job.total):,.2f}</a>'
    if s.whatsapp_number:
        body += f'<p class="m">Questions? WhatsApp {e(s.whatsapp_number)}</p>'
    return body


@method_decorator(csrf_exempt, name='dispatch')
class JobPage(Public):
    def get(self, request, token):
        self.ok()
        job = Job.objects.filter(public_token=token).first() if token else None
        if job is None:
            return HttpResponse('This link is not valid.', status=404)
        return page(f'Job {job.number}', job_body(job), SIGN_JS)

    def post(self, request, token):
        self.ok()
        job = Job.objects.filter(public_token=token).first() if token else None
        if job is None:
            return HttpResponse('This link is not valid.', status=404)
        d = _data(request)
        do = d.get('do') or 'approve'
        try:
            if do in ('approve', 'decline_all'):
                ok = {int(x) for x in (d.getlist('ok') if hasattr(d, 'getlist') else d.get('ok') or [])}
                proposed = list(job.lines.filter(status='proposed').values_list('pk', flat=True))
                if do == 'decline_all':
                    for ln in job.lines.filter(status='proposed'):
                        ln.status = 'declined'
                        ln.save(update_fields=['status'])
                    S.totals(job)
                    job.hold_reason = 'The customer declined the estimate online.'
                    job.save(update_fields=['hold_reason'])
                    return page(f'Job {job.number}', job_body(job, 'The estimate is declined. Thank you for letting us know – we will call you.'))
                if d.get('signature'):
                    S2.save_signature(job, 'approval', d.get('signature'), d.get('name') or '')
                S.approve(job, None, name=(d.get('name') or '')[:80], via='link', declined=[p for p in proposed if p not in ok])
                job.refresh_from_db()
                return page(f'Job {job.number}', job_body(job, f'Thank you – the work is approved ({job.total:,.2f}). We start now.'))
            if do == 'paid':
                a = S2.report_payment(job, d.get('amount'), d.get('reference') or '')
                return page(f'Job {job.number}', job_body(job, f'Thank you – payment {a.number} recorded; it shows as paid once we confirm it.'))
        except S.GarageError as ex:
            return page(f'Job {job.number}', job_body(job, err=ex.message), SIGN_JS)
        raise Http404


class FilePage(Public):
    def get(self, request, token, pk):
        self.ok()
        job = Job.objects.filter(public_token=token).first() if token else None
        if job is None:
            raise Http404
        f = next((x for x in _photos(job) if x.pk == int(pk)), None)
        if f is None:
            raise Http404
        return FileResponse(f.file.open('rb'), filename=f.name)


@method_decorator(csrf_exempt, name='dispatch')
class SignPage(Public):
    """the customer signs on the advisor's tablet: at check-in (the condition, belongings, the estimate rules) or at delivery"""
    def _body(self, job, stage, msg='', err=''):
        what = 'check-in – I hand over the vehicle as described and agree to the workshop terms' if stage == 'in' else 'delivery – I received the vehicle and the work'
        done = job.signature_in if stage == 'in' else job.signature_out
        b = (f'<h2>{ws()} – {e(job.number)} {e(job.vehicle.plate)}</h2><p class="m">{e(str(job.customer))}</p>' + note(msg) + note(err, True) +
             f'<p>Signature at {e(what)}.</p><p class="m">Odometer {job.odometer_in:,} km · fuel {e(job.get_fuel_in_display())} · keys {"yes" if job.keys else "no"}'
             + (f' · belongings: {e(job.belongings)}' if job.belongings else '') + (f'<br>Existing damage: {e(job.damage)}' if job.damage else '') + '</p>')
        if done:
            return b + f'<p>Signed by {e(job.signed_in_by if stage == "in" else job.signed_out_by)}.</p><img src="{done}" style="max-width:320px">'
        return b + ('<form method="post"><label>Name<input name="name" required maxlength="80"></label><canvas id="sig" role="img" aria-label="Signature box – sign with your finger or the mouse"></canvas>'
                    '<input type="hidden" id="sigdata" name="signature"><a href="#" id="sigclear" class="b">Clear</a><br><button class="a big">Sign</button></form>')

    def get(self, request, token, stage):
        self.ok()
        job = Job.objects.filter(public_token=token).first() if token else None
        if job is None or stage not in ('in', 'out'):
            return HttpResponse('This link is not valid.', status=404)
        return page('Signature', self._body(job, stage), SIGN_JS)

    def post(self, request, token, stage):
        self.ok()
        job = Job.objects.filter(public_token=token).first() if token else None
        if job is None or stage not in ('in', 'out'):
            return HttpResponse('This link is not valid.', status=404)
        d = _data(request)
        try:
            S2.save_signature(job, stage, d.get('signature') or '', d.get('name') or '')
        except S.GarageError as ex:
            return page('Signature', self._body(job, stage, err=ex.message), SIGN_JS)
        return page('Signature', self._body(job, stage, 'Thank you – signed.'))


class PortalPage(Public):
    """the customer's vehicles, open jobs, invoices, history, reminders and tyres in storage"""
    def get(self, request, token):
        self.ok()
        if not S2.st().portal_on:
            raise Http404
        c = CustomerLink.objects.filter(token=token).select_related('customer').first() if token else None
        if c is None:
            return HttpResponse('This link is not valid.', status=404)
        from django.utils import timezone
        c.last_seen = timezone.now()
        c.save(update_fields=['last_seen'])
        p = c.customer
        cur = S2.st().currency
        b = f'<h2>{ws()}</h2><p class="m">Welcome, {e(str(p))}</p>'
        jobs = Job.objects.filter(customer=p).exclude(status='cancelled').select_related('vehicle').order_by('-date', '-id')
        open_ = [j for j in jobs if j.status in OPEN]
        if open_:
            b += '<h3>In the workshop</h3><table>' + ''.join(
                f'<tr><td>{e(j.vehicle.plate)}</td><td>{e(j.number)}</td><td>{e(j.get_status_display())}</td><td class="n">{j.total:,.2f}</td>'
                f'<td><a class="b{" a" if j.status == "approval" else ""}" href="../../job/{S2.job_token(j)}/{S2._q()}">{"Approve" if j.status == "approval" else "Open"}</a></td></tr>'
                for j in open_) + '</table>'
        inv = [j for j in jobs if j.invoice_numbers]
        if inv:
            rows = ''
            for j in inv[:30]:
                bal = S.balance(j)
                pay = S2.pay_link(j) if bal and bal > 0 else ''
                rows += (f'<tr><td>{j.date:%d/%m/%Y}</td><td>{e(j.invoice_numbers)}</td><td>{e(j.vehicle.plate)}</td><td class="n">{j.invoiced:,.2f}</td>'
                         f'<td class="n">{(bal or 0):,.2f}</td><td>' + (f'<a class="b g" href="{e(pay)}">Pay</a>' if pay else '') + '</td></tr>')
            b += f'<h3>Invoices</h3><table><tr><th>Date</th><th>Invoice</th><th>Vehicle</th><th class="n">Amount ({cur})</th><th class="n">Due</th><th></th></tr>{rows}</table>'
        for v in Vehicle.objects.filter(customer=p, is_active=True):
            hist = [j for j in jobs if j.vehicle_id == v.pk and j.status == 'delivered'][:8]
            b += (f'<h3>{e(str(v))}</h3><p class="m">' + (f'Next service {v.next_service_date:%d/%m/%Y}' if v.next_service_date else 'No service due')
                  + (f' or {v.next_service_km:,} km' if v.next_service_km else '') + (f' · Mulkiya until {v.registration_expiry:%d/%m/%Y}' if v.registration_expiry else '')
                  + (f' · insurance until {v.insurance_expiry:%d/%m/%Y}' if v.insurance_expiry else '') + '</p>')
            if hist:
                b += '<table>' + ''.join(f'<tr><td>{j.date:%d/%m/%Y}</td><td>{e(j.number)}</td><td>{j.odometer_in:,} km</td><td>'
                                         + e(', '.join(ln.description for ln in j.lines.filter(kind='labour', status='done')[:4])) + f'</td><td class="n">{j.total:,.2f}</td></tr>'
                                         for j in hist) + '</table>'
            for t in TyreStorage.objects.filter(vehicle=v, status='stored'):
                b += f'<p class="m">Tyres in storage: {e(t.tyres)} ({e(t.number)}, since {t.date_in:%d/%m/%Y})</p>'
        rem = Reminder.objects.filter(vehicle__customer=p, status__in=('due', 'sent'))
        if rem:
            b += '<h3>Reminders</h3><ul>' + ''.join(f'<li>{e(r.vehicle.plate)}: {e(r.reason)}' + (f' – {r.due_date:%d/%m/%Y}' if r.due_date else '') + '</li>' for r in rem) + '</ul>'
        if S2.st().booking_on:
            b += f'<a class="b a" href="../../book/{S2._q()}">Book a service</a>'
        return page(f'{S.app().title} – my vehicles', b)


@method_decorator(csrf_exempt, name='dispatch')
class BookPage(Public):
    def _form(self, request, msg='', err='', day=None):
        s = S2.st()
        from zeo.appkit.engine import today
        day = day or today()
        q = request.GET if request.method == 'GET' else _data(request)
        slots = S2.free_slots(day)
        em = ''.join(f'<option value="{k}"{" selected" if k == (q.get("emirate") or "DXB") else ""}>{e(n)}</option>' for k, n in EMIRATES)
        jt = ''.join(f'<option value="{k}">{e(n)}</option>' for k, n in JOB_TYPES if k != 'warranty')
        sl = ''.join(f'<option>{t}</option>' for t in slots) or '<option value="">No free time – choose another day</option>'
        return (f'<h2>{ws()} – book a visit</h2>' + note(msg) + note(err, True) +
                f'<form method="get"><label>Day<input type="date" name="date" value="{day:%Y-%m-%d}" onchange="this.form.submit()"></label>'
                f'<input type="hidden" name="schema" value="{e(request.GET.get("schema", ""))}"></form>'
                f'<form method="post"><input type="hidden" name="date" value="{day:%Y-%m-%d}"><label>Time<select name="time" required>{sl}</select></label>'
                '<div class="row"><label>Your name<input name="name" required maxlength="120"></label><label>Mobile<input name="phone" required maxlength="30" placeholder="05x xxx xxxx"></label></div>'
                f'<div class="row"><label>Emirate<select name="emirate">{em}</select></label><label>Plate code<input name="code" maxlength="6"></label>'
                '<label>Plate number<input name="plate" required maxlength="20"></label></div>'
                f'<label>Car (make, model, year)<input name="car" maxlength="120"></label><label>What do you need?<select name="job_type">{jt}</select></label>'
                '<label>Tell us more<textarea name="concern" rows="3" maxlength="2000"></textarea></label><label>E-mail (optional)<input name="email" type="email" maxlength="120"></label>'
                '<button class="a big">Book</button></form>')

    def get(self, request):
        self.ok()
        if not S2.st().booking_on:
            raise Http404
        try:
            day = datetime.strptime(request.GET.get('date'), '%Y-%m-%d').date() if request.GET.get('date') else None
        except ValueError:
            day = None
        return page('Book a visit', self._form(request, day=day))

    def post(self, request):
        self.ok()
        d = _data(request)
        try:
            day = datetime.strptime(d.get('date') or '', '%Y-%m-%d').date()
        except ValueError:
            day = None
        try:
            a = S2.book_online(d.get('name'), d.get('phone'), d.get('plate'), d.get('emirate'), d.get('code'), d.get('car'), d.get('job_type'), day, d.get('time'),
                               d.get('concern'), d.get('email'))
        except S.GarageError as ex:
            return page('Book a visit', self._form(request, err=ex.message, day=day))
        return page('Booked', f'<h2>Thank you</h2>' + note(f'Your booking {a.number} on {a.date:%d/%m/%Y} at {a.time:%H:%M} is received – we will confirm it shortly.'))


@method_decorator(csrf_exempt, name='dispatch')
class FloorPage(Public):
    """the technician screen for the workshop tablet: sign in with the employee code and PIN, my jobs, the clock, inspection results,
    photos and parts needed"""
    def _signin(self, err=''):
        return page('Technician', f'<h2>{ws()} – technician</h2>' + note(err, True) +
                    '<form method="post"><input type="hidden" name="do" value="signin"><label>Employee code<input name="code" required></label>'
                    '<label>PIN<input name="pin" type="password" inputmode="numeric" required></label><button class="a big">Sign in</button></form>')

    def _home(self, t, key, msg='', err='', job=None):
        h = (f'<h2>{e(str(t))}</h2>' + note(msg) + note(err, True))
        k = f'<input type="hidden" name="k" value="{e(key)}">'
        running = TimeLog.objects.filter(technician=t, status='running').select_related('job__vehicle').first()
        if running:
            h += f'<p>On the clock: <b>{e(running.job.number)} {e(running.job.vehicle.plate)}</b> since {running.start:%H:%M}</p>'
        work = ('checkin', 'inspection', 'approved', 'in_progress', 'parts', 'hold', 'qc')   # the inspection is the technician's too
        mine = Job.objects.filter(status__in=work, technicians=t)
        if t.bay_id:
            mine = mine | Job.objects.filter(status__in=work, bay=t.bay_id)
        jobs = list(mine.distinct().select_related('vehicle').order_by('promised', 'id')[:30]) or list(Job.objects.filter(status__in=work)
                                                                                                   .select_related('vehicle').order_by('promised', 'id')[:30])
        if job is None:
            h += '<h3>Jobs</h3><table>' + ''.join(f'<tr><td><b>{e(j.vehicle.plate)}</b><br><span class="m">{e(j.number)} · {e(j.get_status_display())}</span></td>'
                                                  f'<td><form method="post">{k}<input type="hidden" name="job" value="{j.pk}"><button name="do" value="open" class="a">Open</button></form></td></tr>'
                                                  for j in jobs) + '</table>'
            h += f'<form method="post">{k}<button name="do" value="signout">Sign out</button></form>'
            return page('Technician', h)
        h += (f'<h3>{e(job.number)} – {e(str(job.vehicle))}</h3><p class="m">{e(job.concern)}</p>'
              + ''.join(f'<p>• {e(ln.description)} <span class="m">({S.qn(ln.qty)} {"h" if ln.kind == "labour" else ""})</span></p>'
                        for ln in job.lines.filter(status__in=('approved', 'done')).order_by('id')))
        mine = TimeLog.objects.filter(technician=t, job=job, status='running').exists()
        h += (f'<form method="post">{k}<input type="hidden" name="job" value="{job.pk}"><div class="row">'
              + ('<button class="r big" name="do" value="pause">Pause</button><button class="big" name="do" value="stop">Stop</button>' if mine else
                 '<button class="g big" name="do" value="start">Start</button>') + '<button name="do" value="qc">Done – quality check</button></div></form>')
        ins = job.inspections.filter(done=False).first()
        if ins:
            opts = lambda cur: ''.join(f'<option value="{v}"{" selected" if v == cur else ""}>{n}</option>' for v, n in (('na', '–'), ('green', 'OK'), ('amber', 'Soon'), ('red', 'Now')))
            h += (f'<h3>Inspection</h3><form method="post">{k}<input type="hidden" name="job" value="{job.pk}"><input type="hidden" name="ins" value="{ins.pk}"><table>'
                  + ''.join(f'<tr><td>{e(r.get("item", ""))}</td><td><select name="s{i}">{opts(r.get("status") or "na")}</select></td>'
                            f'<td><input name="n{i}" value="{e(r.get("note", ""))}"></td></tr>' for i, r in enumerate(ins.results or []))
                  + '</table><button name="do" value="inspect" class="a">Save the inspection</button><button name="do" value="inspect_done">Inspection done</button></form>')
        h += (f'<h3>Photo</h3><form method="post" enctype="multipart/form-data">{k}<input type="hidden" name="job" value="{job.pk}"><input type="file" name="photo" accept="image/*" capture="environment">'
              '<input name="note" placeholder="What it shows"><button name="do" value="photo">Upload</button></form>'
              f'<h3>Extra work or part needed</h3><form method="post">{k}<input type="hidden" name="job" value="{job.pk}"><input name="what" placeholder="e.g. front brake pads worn 2 mm" required>'
              '<div class="row"><select name="kind"><option value="part">Part</option><option value="labour">Labour</option></select><input name="qty" value="1"></div>'
              '<button name="do" value="need">Ask the advisor</button></form>'
              f'<form method="post">{k}<button name="do" value="home">All jobs</button></form>')
        return page('Technician', h)

    def get(self, request):
        self.ok()
        return self._signin()

    def post(self, request):
        self.ok()
        d = _data(request)
        do = d.get('do') or ''
        if do == 'signin':
            try:
                key, t = S2.floor_sign_in(d.get('code'), d.get('pin'))
            except S.GarageError as ex:
                return self._signin(ex.message)
            return self._home(t, key)
        key = d.get('k') or ''
        t = S2.floor_tech(key)
        if t is None or do == 'signout':
            return self._signin('' if do == 'signout' else 'Sign in again.')
        job = Job.objects.filter(pk=d.get('job')).select_related('vehicle').first() if d.get('job') else None
        try:
            if do == 'start':
                S.clock_on(job, t)
                return self._home(t, key, f'Clocked on {job.number}.', job=job)
            if do in ('pause', 'stop'):
                S.clock_off(job, t, reason='paused' if do == 'pause' else '', done=do == 'stop')
                return self._home(t, key, 'Paused.' if do == 'pause' else 'Clock stopped.', job=job)
            if do == 'qc':
                S.to_qc(job)
                return self._home(t, key, f'{job.number} sent to the quality check.')
            if do in ('inspect', 'inspect_done'):
                ins = Inspection.objects.get(pk=d.get('ins'), job=job)
                res = list(ins.results or [])
                for i, r in enumerate(res):
                    r['status'] = d.get(f's{i}') or r.get('status') or 'na'
                    r['note'] = (d.get(f'n{i}') or '')[:200]
                ins.results, ins.inspector = res, ins.inspector or t
                ins.save(update_fields=['results', 'inspector'])
                if do == 'inspect_done':
                    n = S.finish_inspection(ins)
                    return self._home(t, key, f'Inspection done: {n} findings to the estimate.', job=job)
                return self._home(t, key, 'Inspection saved.', job=job)
            if do == 'photo':
                f = request.FILES.get('photo')
                S.must(f is not None, 'Choose the photo.')
                S.must(f.size <= 12 * 1024 * 1024, 'The photo is too large (12 MB at most).')
                ins = job.inspections.order_by('-id').first()
                GarageFile.objects.create(model='inspection' if ins else 'job', object_id=ins.pk if ins else job.pk, file=f, name=f.name[:255], size=f.size,
                                          note=(d.get('note') or f'Photo by {t}')[:255])
                return self._home(t, key, 'Photo added.', job=job)
            if do == 'need':
                S.must((d.get('what') or '').strip(), 'Describe the work or the part.')
                try:
                    q = Decimal(str(d.get('qty') or 1))
                except Exception:   # noqa: BLE001
                    q = Decimal(1)
                ln = JobLine(job=job, kind='part' if d.get('kind') == 'part' else 'labour', description=f'{d.get("what")[:230]} (asked by {t})', qty=q, status='proposed',
                             technician=t, from_inspection=True)
                S.price_line(ln)
                ln.save()
                S.totals(job)
                try:
                    S.app().tell([job.advisor] if job.advisor_id else S.app().users_with_role('gar_advisor'), f'{job.number}: extra work asked',
                                 f'{t}: {ln.description}', 'job', job.pk, job.number, f'/main-sidebar/zeo-garage/r/job/{job.pk}', summary='Extra work to price and send')
                except Exception:   # noqa: BLE001
                    pass
                return self._home(t, key, 'Sent to the advisor – it goes to the customer for approval.', job=job)
            if do == 'open' and job is not None:
                return self._home(t, key, job=job)
        except S.GarageError as ex:
            return self._home(t, key, err=ex.message, job=job)
        return self._home(t, key)
