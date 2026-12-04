"""v1.105.0 – demo data of the Document Center (Documents): the company's folders and files, worked the way a company works them.

  * the General and industry category pack (numbering, expiry alerts, retention) and an approval workflow (review → approve)
    on the controlled categories (policies, procedures, contracts);
  * folders under General – Policies and procedures, Contracts, Licences and certificates, Quality and HSE, Finance, Projects –
    and the employees' own record folders (passport and visa copies, from the HR app's provider folders);
  * documents in them as real PDF files, numbered by their category, with effective and expiry dates: a few expire within the
    alert days, one has expired, so the expiry report and the reminders have something to show;
  * the flow: controlled documents submitted, reviewed and approved (most), one returned for correction, one rejected, one still
    waiting; policies published and distributed to every user with an acknowledgement; a second version of some documents;
    a share link; one document locked for editing.

from_row(row) – the workbook job "demo-documents" (row: months back, industry). Run inside the company's schema.
"""
import datetime
import io
import logging
import random

log = logging.getLogger(__name__)

PACK_OF = {'CON': 'construction', 'FM': 'facilities', 'PM': 'office', 'OG': 'oil_gas', 'RET': 'retail', 'HC': 'healthcare', 'MFG': 'manufacturing',
           'FIN': 'office', 'EDU': 'education', 'IT': 'office', 'AUT': 'logistics', 'FNB': 'food'}
FOLDERS = {
    'Policies and procedures': [('Employee handbook', 'policy'), ('Code of conduct', 'policy'), ('Travel and expense policy', 'policy'),
                                ('Information security policy', 'policy'), ('Purchasing procedure', 'procedure')],
    'Contracts': [('Office lease agreement', 'contract'), ('IT support agreement', 'contract'), ('Cleaning services contract', 'contract'),
                  ('Insurance policy – group medical', 'insurance')],
    'Licences and certificates': [('Trade licence', 'licence'), ('VAT registration certificate', 'certificate'), ('Civil defence certificate', 'certificate'),
                                  ('ISO 9001 certificate', 'certificate'), ('Chamber of commerce membership', 'certificate')],
    'Quality and HSE': [('HSE manual', 'manual'), ('Emergency response plan', 'plan'), ('Risk assessment – main site', 'assessment')],
    'Finance': [(f'Audited financial statements {datetime.date.today().year - 1}', 'report'), ('Bank facility letter', 'letter'), ('Corporate tax registration', 'certificate')],
}
CAT_WORDS = {'policy': ('policy', 'policies', 'handbook'), 'procedure': ('procedure', 'sop'), 'contract': ('contract', 'agreement'),
             'insurance': ('insurance',), 'licence': ('licence', 'license', 'trade'), 'certificate': ('certificate', 'registration'),
             'manual': ('manual',), 'plan': ('plan', 'emergency'), 'assessment': ('risk', 'assessment'), 'report': ('report', 'financial', 'statement'),
             'letter': ('letter', 'correspondence')}


def _pdf(title, company, lines):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    c.setFont('Helvetica-Bold', 16)
    c.drawString(50, h - 70, company)
    c.setFont('Helvetica-Bold', 13)
    c.drawString(50, h - 100, title)
    c.setFont('Helvetica', 10)
    y = h - 130
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 15
    c.setFont('Helvetica-Oblique', 8)
    c.drawString(50, 40, 'Demo document – made by the ZEO demo data. Not a real document.')
    c.save()
    return buf.getvalue()


def _upload(name, data):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile(name, data, content_type='application/pdf')


def _cat(kind, cats):
    words = CAT_WORDS.get(kind, (kind,))
    for c in cats:
        n = c.name.lower()
        if any(w in n for w in words):
            return c
    return None


def _backdate(model, pk, when):
    try:
        upd = {f.name: when for f in model._meta.fields if f.name in ('created_at', 'uploaded_at', 'created') and f.get_internal_type() == 'DateTimeField'}
        if upd:
            model.objects.filter(pk=pk).update(**upd)
    except Exception:   # noqa: BLE001
        pass


def fill(industry='', months=2, seed=11, first=None):
    from django.contrib.auth import get_user_model
    from django.db import connection
    from django.utils import timezone
    from ZeoDocs import models as Mo, packs as P, services as S
    rnd = random.Random(seed)
    schema = connection.schema_name
    U = get_user_model()
    admin = U.objects.filter(username=f'{schema}_admin').first() or U.objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
    who = S.Who(user=admin)
    stats = {'folders': 0, 'documents': 0, 'versions': 0, 'approved': 0, 'returned': 0, 'rejected': 0, 'waiting': 0, 'published': 0, 'links': 0,
             'employee_docs': 0, 'errors': []}
    today = timezone.localdate()
    start = today - datetime.timedelta(days=30 * months)
    if first and first <= today:   # v1.106.13 (QA 13) from the demo period's first day: 30 days a month reached back into the month before it
        start = first

    def when(k):
        d = start + datetime.timedelta(days=(k * 5) % max(1, (today - start).days))
        return timezone.make_aware(datetime.datetime.combine(d, datetime.time(9 + k % 8, (k * 11) % 60)))

    roots = S.ensure_roots()
    try:
        P.install(who, PACK_OF.get(industry, 'general'))
    except Exception as e:   # noqa: BLE001
        stats['errors'].append(f'pack: {e}')
    cats = list(Mo.DocCategory.objects.filter(active=True))
    wf, _ = Mo.DocWorkflow.objects.get_or_create(name='Controlled documents – review and approval', defaults={'stages': [
        {'name': 'Review', 'kind': 'review', 'users': [admin.pk], 'groups': [], 'role': '', 'mode': 'any', 'due_days': 3},
        {'name': 'Approval', 'kind': 'approve', 'users': [admin.pk], 'groups': [], 'role': '', 'mode': 'any', 'due_days': 5}]})
    for kind in ('policy', 'procedure', 'contract', 'manual'):
        c = _cat(kind, cats)
        if c is not None and not c.workflow_id:
            Mo.DocCategory.objects.filter(pk=c.pk).update(workflow=wf)
    cats = list(Mo.DocCategory.objects.filter(active=True))
    company = ''
    try:
        from UserManagement.models import company as Co
        company = (Co.objects.filter(schema_name=schema).values_list('name', flat=True).first() or '')
    except Exception:   # noqa: BLE001
        pass
    company = company or 'Demo company'
    k = 0
    made = []
    for fname, docs in FOLDERS.items():
        f = Mo.DocFolder.objects.filter(name=fname, parent=roots['general'], deleted_at__isnull=True).first()
        if f is None:
            f = S.create_folder(who, roots['general'], fname)
            stats['folders'] += 1
        for title, kind in docs:
            k += 1
            if Mo.Document.objects.filter(title=title, folder=f, deleted_at__isnull=True).exists():
                continue
            cat = _cat(kind, cats)
            eff = min(today, start + datetime.timedelta(days=k * 3 % 40))   # v1.106.13 (QA 13) never after today
            exp = None
            if kind in ('licence', 'certificate', 'insurance', 'contract'):
                exp = [today + datetime.timedelta(days=12), today + datetime.timedelta(days=25), today - datetime.timedelta(days=6),
                       today + datetime.timedelta(days=200), today + datetime.timedelta(days=340)][k % 5]
            elif cat is not None and cat.expiry_required:
                exp = today + datetime.timedelta(days=365)
            body = [f'Effective {eff:%d %b %Y}' + (f' – valid until {exp:%d %b %Y}' if exp else ''), '',
                    'Purpose and scope of this document.', 'Responsibilities.', 'Procedure / terms.', 'Records kept.', 'Review: yearly.']
            data = {'title': title, 'category': cat.pk if cat else None, 'effective_date': eff.isoformat(),
                    'expiry_date': exp.isoformat() if exp else None, 'confidentiality': 'internal' if kind != 'report' else 'confidential',
                    'tags': [kind, 'demo'], 'remarks': f'{title} of {company}.'}
            try:
                doc, _dup = S.register(who, f, _upload(f'{title}.pdf'.replace('/', '-'), _pdf(title, company, body)), data)
            except Exception as e:   # noqa: BLE001
                # a category field the pack makes mandatory: try again without the category
                try:
                    data.pop('category', None)
                    doc, _dup = S.register(who, f, _upload(f'{title}.pdf'.replace('/', '-'), _pdf(title, company, body)), data)
                except Exception as e2:   # noqa: BLE001
                    stats['errors'].append(f'{title}: {e} / {e2}')
                    continue
            stats['documents'] += 1
            _backdate(Mo.Document, doc.pk, when(k))
            made.append((doc, kind, k))
    # a second version of some documents
    for doc, kind, k_ in made[::4]:
        try:
            S.new_revision(who, doc, _upload(f'{doc.title} v2.pdf', _pdf(doc.title + ' (revision 2)', company, ['Revised clauses 3 and 5.'])),
                           note='Revised after the yearly review', major=False)
            stats['versions'] += 1
        except Exception as e:   # noqa: BLE001
            stats['errors'].append(f'revision {doc.title}: {e}')
    # the approval flow of the controlled documents
    n = 0
    for doc, kind, k_ in made:
        doc.refresh_from_db()
        if not doc.controlled:
            continue
        n += 1
        try:
            S.submit(who, doc, note='Please review')
        except Exception as e:   # noqa: BLE001
            stats['errors'].append(f'submit {doc.title}: {e}')
            continue
        if n % 6 == 0:
            stats['waiting'] += 1
            continue
        for _stage in range(3):
            ap = Mo.Approval.objects.filter(version__document=doc, decision='pending').order_by('stage').first()
            if ap is None:
                break
            try:
                if n % 6 == 4:
                    S.decide(who, ap, 'returned', 'Please add the section on responsibilities.')
                    stats['returned'] += 1
                    break
                if n % 6 == 5:
                    S.decide(who, ap, 'rejected', 'Replaced by the group policy.')
                    stats['rejected'] += 1
                    break
                S.decide(who, ap, 'approved', 'OK')
            except Exception as e:   # noqa: BLE001
                stats['errors'].append(f'decide {doc.title}: {e}')
                break
        doc.refresh_from_db()
        if doc.status in ('approved', 'effective') or (n % 6) in (1, 2, 3):
            stats['approved'] += 1 if (n % 6) in (1, 2, 3) else 0
            if kind == 'policy':
                try:
                    S.publish(who, doc)
                    users = list(U.objects.filter(is_active=True).values_list('pk', flat=True)[:40])
                    S.distribute(who, doc, users=users, require_ack=True)
                    stats['published'] += 1
                except Exception as e:   # noqa: BLE001
                    stats['errors'].append(f'publish {doc.title}: {e}')
    # a share link and a locked document
    for doc, kind, k_ in made[:2]:
        try:
            S.make_link(who, doc, days=7, recipient='auditor@demo-auditors.example')
            stats['links'] += 1
        except Exception as e:   # noqa: BLE001
            stats['errors'].append(f'link {doc.title}: {e}')
    if len(made) > 3:
        try:
            S.lock(who, made[3][0], True)
        except Exception:   # noqa: BLE001
            pass
    # the employees' own folders (the HR app's provider folders): passport and visa copies
    try:
        from EmpManagement.models import emp_master
        pas = _cat('passport', cats) or next((c for c in cats if 'passport' in c.name.lower()), None)
        visa = next((c for c in cats if 'visa' in c.name.lower() or 'residence' in c.name.lower()), None)
        for j, e in enumerate(emp_master.objects.order_by('pk')[:6]):
            rf = S.record_folder('employee', e)
            if rf is None:
                break
            for cat, label in ((pas, 'Passport copy'), (visa, 'Residence visa copy')):
                title = f'{label} – {getattr(e, "emp_first_name", "") or e}'.strip()
                if Mo.Document.objects.filter(title=title, folder=rf).exists():
                    continue
                exp = today + datetime.timedelta(days=[20, 400, 900, 45, 700, 1200][j % 6])
                try:
                    doc, _ = S.register(who, rf, _upload(f'{label}.pdf', _pdf(title, company, ['Copy of the original kept by HR.'])),
                                        {'title': title, 'category': cat.pk if cat else None, 'expiry_date': exp.isoformat(), 'confidentiality': 'confidential'})
                    stats['employee_docs'] += 1
                except Exception as ex:   # noqa: BLE001
                    try:
                        doc, _ = S.register(who, rf, _upload(f'{label}.pdf', _pdf(title, company, ['Copy of the original kept by HR.'])),
                                            {'title': title, 'expiry_date': exp.isoformat(), 'confidentiality': 'confidential'})
                        stats['employee_docs'] += 1
                    except Exception as ex2:   # noqa: BLE001
                        stats['errors'].append(f'{title}: {ex} / {ex2}')
    except Exception as e:   # noqa: BLE001
        stats['errors'].append(f'employee folders: {e}')
    return stats


def from_row(row):
    first = None
    try:
        first = datetime.date.fromisoformat(str(row.get('start'))[:10]) if row.get('start') else None
    except ValueError:
        first = None
    st = fill(str(row.get('industry') or ''), int(row.get('months') or 2), int(row.get('seed') or 11), first=first)
    if st['errors']:
        log.info('demo documents: %s', st['errors'][:10])
    return {'preventive_jobs': 1, **{k: v for k, v in st.items() if k != 'errors'}}
