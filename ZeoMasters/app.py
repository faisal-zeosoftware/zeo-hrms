"""v1.41.0 – ZEO Masters: business partners (individuals and companies), their bank accounts and the possible-duplicates list.

Not an app the user switches on: it sits under every business app (CRM, Property, …, later Accounting). Its pages are opened
from each app's menu (Business partners, Possible duplicates) and keep that app's menu.

Rights
  view    every user with a role in any business app (they pick partners on their own forms), the Masters roles, admins
  edit    Masters manager, the manager of any business app, admins
  merge   Masters manager, admins
"""
from django.db.models import Q
from decimal import Decimal

from zeo.appkit.engine import Act, App, AppError, Reg, ctx, need, now, user_name

from . import partners as PT
from .models import (MASTER_ROLES, UOM, DuplicatePair, MasterEvent, MasterFile, MasterSequence, MasterSettings, Partner, PartnerBank, Product,
                     ProductCategory, TaxCode)
from . import items as ITM
from . import accounting as ACC   # v1.44.0
from . import ledger as LG   # v1.44.0


class MastersApp(App):
    """Roles of the other kit apps count here ('any_app', 'app_manager')."""

    def code(self, role):
        return role

    def activated(self):
        """v1.67.4 (masters) Masters are always on: a company where no Masters page was opened yet (no settings row) answered
        409 "not activated" – the partner suggestions of the typed supplier fields and Stores and locations need it."""
        try:
            return MasterSettings.get().activated_at is not None
        except Exception:
            return False

    def has(self, request, role):
        c = ctx(request)
        if not c:
            return False
        if c.admin:
            return True
        if role == 'any_app':
            return any(code in c.codes for code in _all_codes()) or 'mst_viewer' in c.codes or 'mst_manager' in c.codes
        if role == 'any_app_edit':   # v1.106.9 adding a partner or an item needs a working role – a read-only role (viewer, auditor)
            # of another app only sees them (before, a Sales viewer could add customers and items, on the screen and by bulk upload)
            return any(code in c.codes for code in _all_codes() if not _read_only(code)) or 'mst_manager' in c.codes
        if role == 'app_manager':
            return any(code in c.codes for code in _manager_codes())
        return role in c.codes


def _read_only(code):
    """v1.106.9 a role that only reads (Sales viewer, Accounting auditor, view_customer …)"""
    c = str(code).lower()
    return c.endswith(('viewer', '_auditor', '_reader', '_view', 'readonly', 'read_only')) or c.startswith('view_')


def _apps():
    from zeo.appkit.engine import REGISTRY
    return [a for a in REGISTRY.values() if a.label != 'ZeoMasters']


def _all_codes():
    out = set()
    for a in _apps():
        out.update(k for k, _ in a.roles)
    out.update(_other_app_codes()[0])
    return out


def _manager_codes():
    return {a.manager_role for a in _apps() if a.manager_role} | _other_app_codes()[1]


def _other_app_codes():
    """v1.42.0: apps not built on the kit – HSE roles and the Projects customer rights also see / manage partners."""
    view, manage = {'view_customer', 'add_customer', 'change_customer'}, {'change_customer'}
    try:
        from ZeoHSE.models import ROLES as HSE_ROLES
        view.update(k if k.startswith('hse_') else 'hse_' + k for k, _ in HSE_ROLES)
        manage.add('hse_manager')
    except Exception:
        pass
    return view, manage


app = MastersApp(
    label='ZeoMasters', slug='zeo-masters', title='Masters', settings_model=MasterSettings, sequence_model=MasterSequence,
    event_model=MasterEvent, file_model=MasterFile, roles=MASTER_ROLES, role_prefix='mst_', manager_role='mst_manager',
    packs={'general': {'label': 'General', 'description': 'No pack items'}}, pack_labels={'general': 'General'},
    pack_descriptions={'general': 'No pack items'}, industry_from_company={}, pack_models={},
    page='/main-sidebar/zeo-masters/',
)
app.settings_fields = ('duplicate_check', 'lock_shared', 'credit_control', 'credit_overdue_days', 'print_template', 'print_colour', 'print_bank',
                      'print_words')   # v1.101.3 print templates   # v1.44.0 credit control

EDIT = ('mst_manager', 'app_manager')
VIEW = ('any_app',)


def can_merge(request):
    return app.has(request, 'mst_manager')


# ------------------------------------------------------------------ options (pickers)
def partner_label(x):
    extra = x.mobile or x.email or x.tax_id
    return f'{x.name} ({x.number})' + (f' · {extra}' if extra else '')


def active_partners():
    return Partner.objects.filter(merged_into__isnull=True).exclude(status='archived')


app.option('partners', active_partners, partner_label, ('name', 'number', 'mobile', 'email', 'tax_id', 'id_number', 'search_keys'), Partner)
app.option('companies', lambda: active_partners().filter(kind='company'), partner_label, ('name', 'number', 'tax_id'))
app.provide('masters.partners', active_partners, partner_label, ('name', 'number', 'mobile', 'email', 'tax_id'))


# ------------------------------------------------------------------ checks
CREDIT_FIELDS = ('credit_limit', 'temp_credit_limit', 'temp_limit_until', 'credit_review_date', 'credit_grace_days')


def _credit_fields_guard(o, request, old):
    """v1.89.0 (#197) with Sales › "credit limits are set by an approved request", only a credit controller changes the credit fields here;
    the others ask with Sales › Credit approvals › New credit limit request"""
    try:
        from ZeoSales.models import SalesSettings
        from ZeoSales.app import app as sales_app
        on = SalesSettings.get().credit_limit_approval
    except Exception:   # noqa: BLE001 – Sales not installed
        return
    if not on or sales_app.any(request, 'sal_credit'):
        return
    for f in CREDIT_FIELDS:
        was = getattr(old, f, None) if old is not None else None
        now_ = getattr(o, f, None)
        if (was or None) != (now_ or None):
            raise AppError('Credit limits are set by an approved request: Sales › Credit approvals › New credit limit request.', f)


# v1.106.9 (bulk test gap 25): ISO 4217 currency codes – a partner's currency was free text ("Cur" was accepted and its invoice was refused later)
ISO_CURRENCIES = set('''AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY COP
CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES
KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB
PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH
UGX USD UYU UZS VES VND VUV WST XAF XAG XAU XCD XOF XPF YER ZAR ZMW ZWG'''.split())


def check_currency(code, field='currency'):
    """an ISO currency code in capitals ('' stays empty); also one of Accounting's currencies when it lists them"""
    c = (code or '').strip().upper()
    if not c:
        return ''
    if c not in ISO_CURRENCIES:
        raise AppError(f'{code} is not a currency code – use the 3-letter ISO code (AED, USD, EUR …).', field)
    try:
        from django.apps import apps as _apps
        Cur = _apps.get_model('ZeoLedger', 'Currency')
        if Cur.objects.exists() and not Cur.objects.filter(code=c).exists():
            from ZeoLedger import services as _LS
            if c != _LS.base_currency():
                raise AppError(f'{c} is not one of the currencies of Accounting – add it on Accounting › Currencies first.', field)
    except LookupError:
        pass
    return c


def partner_check(o, request, old):
    s = app.settings()
    if o.kind == 'individual':
        if not o.name.strip():
            o.name = ' '.join(x for x in (o.first_name, o.middle_name, o.last_name) if x).strip()
        if not (o.first_name or o.last_name) and o.name:
            f_, m_, l_ = (x[:80] for x in PT.split_name(o.name))
            o.first_name, o.last_name = f_, l_
            o.middle_name = o.middle_name or m_   # v1.106.16 (QA 2/16) a middle name typed on the form is kept (the split of the name replaced it)
    else:
        o.first_name = o.middle_name = o.last_name = ''
        o.gender, o.date_of_birth = '', None
    # v1.106.8 fix (field check): these are form checks – answered as a message on the field (400), not as "no access" (403)
    if not o.name.strip():
        raise AppError('Enter the name.', 'name')
    if o.parent_id:
        if o.parent_id == o.pk:
            raise AppError('A partner cannot be its own company.', 'parent')
        # v1.106.11 (field check): checked when the company is chosen or changed – a partner that became a person later (a tenant of
        # Property) left its contacts that could no longer be saved at all
        was = type(o).objects.filter(pk=o.pk).values_list('parent_id', flat=True).first() if o.pk else None
        if o.parent.kind != 'company' and was != o.parent_id:
            raise AppError('The company of a contact must be a company partner.', 'parent')
    if o.pk and o.kind != 'company' and Partner.objects.filter(parent_id=o.pk).exists():
        # v1.106.13 (QA 2/16) a company with contacts made an individual left its contacts under an individual
        n_ = Partner.objects.filter(parent_id=o.pk).count()
        raise AppError(f'{o.name} has {n_} contact{"s" if n_ != 1 else ""} – it stays a company. Move the contacts to another company first.', 'kind')
    if o.email:
        o.email = o.email.strip().lower()
    codes = PT.role_codes(o)
    bad = [c for c in codes if c not in PT.ROLE_LABELS]
    if bad:
        raise AppError(f'Unknown role: {", ".join(bad)}.', 'roles')
    PT.set_roles(o, codes)
    if o.status == 'blocked' and not o.blocked_reason:
        raise AppError('Say why the partner is blocked.', 'blocked_reason')
    _credit_fields_guard(o, request, old)   # v1.89.0 (#197)
    if old is None or (old.currency or '').strip().upper() != (o.currency or '').strip().upper():   # v1.106.9 (bulk test gap 25): a new or changed currency
        o.currency = check_currency(o.currency, 'currency')
    # v1.44.0 tax number by country, e-invoice defaults
    o.country_code = (o.country_code or '').strip().upper()[:2]
    bad = ACC.clean_tax_id(o)
    # v1.107.2 (QA 5/16): compared as typed-and-tidied on both sides – clean_tax_id takes out spaces and upper-cases, so an old TRN
    # that does not pass the check ("N/A", a name brought from a linked owner / vendor or an import) looked changed on every save:
    # the partner could not be blocked, archived or edited at all until someone retyped it. Only a TRN that is new or changed is checked.
    import re as _re
    _old_t = _re.sub(r'[\s\-]', '', (old.tax_id if old is not None else '') or '').upper()
    if bad and (old is None or _old_t != o.tax_id or (old.country_code or '') != o.country_code):
        raise AppError(bad, 'tax_id')
    if old is not None and _old_t == o.tax_id and (old.country_code or '') == o.country_code:
        o.tax_id = old.tax_id   # unchanged: kept exactly as it was (not rewritten in its tidied form by a save of another field)
    ACC.einvoice_defaults(o)
    force = str(request.data.get('force_duplicate', '')).lower() in ('1', 'true', 'yes')
    keys = PT.keys_of(o)
    if s.duplicate_check and not force and keys and (old is None or PT.keys_of(old) != keys):
        from zeo.appkit.engine import xact_lock   # v1.106.13 (QA 5/16): two users saving the same partner at the same instant
        for k in sorted(keys):
            xact_lock('partner-key', k)
        q = Q()
        for k in keys:
            q |= Q(search_keys__contains=k + ' ')
        dup = Partner.objects.filter(q, merged_into__isnull=True).exclude(pk=o.pk or 0).exclude(status='archived').order_by('pk').first()
        if dup:
            raise AppError(f'{dup.name} ({dup.number}) already has this phone, e-mail, ID or tax number. Open it, or use the button below to keep both '
                           '(it will be listed under Possible duplicates).', 'email',
                           data={'duplicate': {'id': dup.pk, 'number': dup.number, 'name': dup.name}})


def partner_saver(o, request, creating, old):
    if creating and not o.number:
        o.number = PT.next_number()
    PT.save_partner(o)
    if old is not None and old.status != o.status:
        app.event('partner', o.pk, f'Status: {old.get_status_display()} → {o.get_status_display()}' + (f' ({o.blocked_reason})' if o.blocked_reason else ''),
                  request.user)
    return o


def bank_check(o, request, old):
    from EmployeeProfile.validators import clean_iban_any
    if o.iban:
        try:
            o.iban = clean_iban_any(o.iban)
        except ValueError as e:
            raise AppError(str(e), 'iban')
    need(o.iban or o.account_no, 'Enter the IBAN or the account number.')
    if o.is_default:
        PartnerBank.objects.filter(partner_id=o.partner_id).exclude(pk=o.pk or 0).update(is_default=False)


# ------------------------------------------------------------------ actions
def a_block(o, request, f):
    o.status, o.blocked_reason = 'blocked', f.s('reason')
    PT.save_partner(o)
    app.event('partner', o.pk, f'Blocked: {o.blocked_reason}', request.user)
    return o


def a_unblock(o, request, f):
    o.status, o.blocked_reason = 'active', ''
    PT.save_partner(o)
    app.event('partner', o.pk, 'Unblocked' + (f': {f.s("note")}' if f.s('note') else ''), request.user)
    return o


def a_archive(o, request, f):
    o.status = 'archived'
    PT.save_partner(o)
    app.event('partner', o.pk, 'Archived' + (f': {f.s("note")}' if f.s('note') else ''), request.user)
    return o


def a_merge_into(o, request, f):
    """Merge THIS partner into another one (this one is archived)."""
    need(can_merge(request), 'Only a Masters manager or an administrator can merge partners.')
    keep = f.obj('into', Partner, True, 'Keep partner')
    need(keep.pk != o.pk, 'Choose another partner.')
    need(not keep.merged_into_id, f'{keep.number} was itself merged – choose the partner it was merged into.')
    PT.merge(keep, o, request.user)
    app.event('partner', keep.pk, f'{o.number} ({o.name}) merged into this partner by {user_name(request.user)}', request.user)
    app.event('partner', o.pk, f'Merged into {keep.number} ({keep.name})', request.user)
    return keep


def _decide(o, request, keep, drop):
    need(can_merge(request), 'Only a Masters manager or an administrator can merge partners.')
    need(o.status == 'open', 'This pair was already decided.')
    PT.merge(keep, drop, request.user)
    o.status, o.decided_by, o.decided_at = 'merged', request.user, now()
    o.save()
    app.event('duplicate', o.pk, f'Merged: kept {keep.number}, archived {drop.number}', request.user)
    app.event('partner', keep.pk, f'{drop.number} ({drop.name}) merged into this partner (possible duplicate {o.number})', request.user)
    return o


def a_keep_first(o, request, f):
    return _decide(o, request, o.partner, o.other)


def a_keep_second(o, request, f):
    return _decide(o, request, o.other, o.partner)


def a_dismiss(o, request, f):
    need(app.any(request, *EDIT), 'Only a manager can decide on duplicates.')
    o.status, o.decided_by, o.decided_at = 'dismissed', request.user, now()
    o.save()
    app.event('duplicate', o.pk, 'Not a duplicate' + (f': {f.s("note")}' if f.s('note') else ''), request.user)
    return o


def a_rescan(o, request, f):
    n = PT.scan_duplicates(o)
    app.event('partner', o.pk, f'Duplicate check: {n} new possible duplicate(s)', request.user)
    return o


def _trl(text):
    """v1.67.24: "Projects, CRM" / "Customer, Supplier" in the reader's language (the duplicate comparison too)"""
    try:
        from Translations.i18n import tr
        return ', '.join(tr(x.strip()) for x in str(text or '').split(',') if x.strip())
    except Exception:   # noqa: BLE001
        return text


def pair_extra(o, request):
    show_id = app.any(request, *EDIT)   # the ID number is restricted

    def side(p):
        return {'number': p.number, 'name': p.name, 'kind': p.get_kind_display(), 'mobile': p.mobile, 'email': p.email,
                'id_number': p.id_number if show_id else ('(restricted)' if p.id_number else ''),
                'tax_id': p.tax_id, 'roles': _trl(p.roles_text), 'used_in': _trl(p.apps_text), 'created': p.created_at.date().isoformat()}
    return {'compare': [side(o.partner), side(o.other)]}


# ------------------------------------------------------------------ registers
PARTNER_FORM = ('kind', 'name', 'first_name', 'middle_name', 'last_name', 'arabic_name', 'legal_name', 'company_name', 'parent', 'contact_type',
                'job_title', 'gender', 'date_of_birth', 'nationality', 'id_type', 'id_number', 'id_expiry', 'tax_id', 'licence_no', 'licence_expiry',
                'registration_authority', 'mobile', 'phone', 'email', 'other_phones', 'website', 'address', 'city', 'country', 'addresses', 'gln',
                'street', 'building_no', 'additional_no', 'district', 'postal_code', 'state', 'country_code',
                'preferred_language', 'preferred_channel', 'print_layout', 'print_language', 'roles', 'tags', 'payment_term', 'supplier_term', 'price_book', 'currency', 'credit_limit',
                'temp_credit_limit', 'temp_limit_until', 'credit_review_date', 'credit_grace_days', 'employee',
                'einvoice_channel', 'einvoice_id', 'einvoice_scheme', 'buyer_id_type', 'buyer_id',
                'accounting_ref', 'consent', 'consent_on', 'retain_until', 'notes')

FINANCE = ('mst_manager', 'mst_viewer', 'app_manager')   # v1.44.0: who sees balances and statements


def can_finance(request):
    return app.any(request, *FINANCE)


def a_credit_hold(o, request, f):
    need(f.s('reason'), 'Say why.')
    o.credit_hold, o.credit_hold_reason = True, f.s('reason')[:200]
    Partner.objects.filter(pk=o.pk).update(credit_hold=True, credit_hold_reason=o.credit_hold_reason, updated_at=now())
    app.event('partner', o.pk, f'Put on credit hold by {user_name(request.user)}: {o.credit_hold_reason}', request.user)
    return o


def a_credit_release(o, request, f):
    o.credit_hold, o.credit_hold_reason = False, ''
    Partner.objects.filter(pk=o.pk).update(credit_hold=False, credit_hold_reason='', updated_at=now())
    app.event('partner', o.pk, f'Credit hold released by {user_name(request.user)}' + (f': {f.s("note")}' if f.s('note') else ''), request.user)
    return o


def partner_extra(o, request):
    out = {'einvoice': {'country': ACC.country_code_of(o), 'missing': ACC.einvoice_missing(o)}}
    if can_finance(request) and not o.merged_into_id:
        b = LG.balances(o)
        out['balances'] = {k: (float(v) if hasattr(v, 'quantize') else v) for k, v in b.items() if k not in ('partner', 'ageing')}
        out['balances']['ageing'] = {k: float(v) for k, v in b['ageing'].items()}
        out['balances']['company'] = b['partner'].name if b['partner'].pk != o.pk else ''
        out['statement'] = b['partner'].pk
    return out

preg = app.reg(Reg(
    'partner', Partner, 'Business partner', 'Business partners', 'Partners',
    cols=('number', 'name', 'kind', 'roles_text', 'mobile', 'email', 'tax_id', 'apps_text', 'balance_receivable', 'balance_overdue', 'status'),
    form=PARTNER_FORM, number=None, manage=EDIT, view=VIEW, create=('any_app_edit',),
    restricted=('id_number', 'date_of_birth', 'balance_receivable', 'balance_payable', 'balance_overdue'),
    can_restricted=lambda request, obj=None: app.any(request, *EDIT),
    extra=partner_extra,
    search=('number', 'name', 'arabic_name', 'legal_name', 'mobile', 'phone', 'email', 'tax_id', 'licence_no', 'search_keys', 'used_in'),
    filters=('kind', 'status', 'contact_type', 'nationality', 'country', 'credit_hold', 'einvoice_channel'),
    title='name', subtitle='number', check=partner_check, saver=partner_saver,
    tables={'roles': [('role', 'Role', 'choice', PT.role_choices_active, PT.ROLE_CHOICES)],   # v1.67.8 (fixes) item 7: the active apps' roles
            'other_phones': [('label', 'Label', 'text'), ('number', 'Number', 'text')],
            'addresses': [('label', 'Label', 'text'), ('address', 'Address', 'text'), ('country', 'Country', 'text')],
            'used_in': [('app', 'App', 'text'), ('record', 'Record', 'text'), ('number', 'Number', 'text'), ('name', 'Name', 'text'),
                        ('roles', 'Role', 'text'), ('active', 'Active', 'text')]},
    info=('used_in', 'status', 'blocked_reason', 'credit_hold', 'credit_hold_reason', 'merged_into', 'updated_at'),
    children=(('People and addresses', 'partner', 'parent'), ('Saved addresses', 'partner_address', 'partner'), ('Bank accounts', 'bank', 'partner')),
    actions=[
        Act('block', 'Block', a_block, lambda o, r: o.status == 'active' and app.any(r, *EDIT), style='danger',
            fields=(('reason', 'Why (shown in every app)', 'text', True),)),
        Act('unblock', 'Unblock', a_unblock, lambda o, r: o.status != 'active' and not o.merged_into_id and app.any(r, *EDIT),
            fields=(('note', 'Note', 'text', False),)),
        Act('archive', 'Archive', a_archive, lambda o, r: o.status == 'active' and app.any(r, *EDIT), fields=(('note', 'Note', 'text', False),),
            confirm='Archived partners are hidden from pickers; their records stay.'),
        Act('merge', 'Merge into another partner', a_merge_into, lambda o, r: not o.merged_into_id and can_merge(r), style='danger',
            fields=(('into', 'Keep this partner (the other one is archived)', 'opt:partners', True),),
            confirm='Every lease, contact, invoice and document of this partner moves to the partner you keep. This cannot be undone automatically.'),
        Act('rescan', 'Check for duplicates', a_rescan, lambda o, r: app.any(r, *EDIT)),
        Act('credit_hold', 'Put on credit hold', a_credit_hold, lambda o, r: not o.credit_hold and not o.merged_into_id and app.any(r, *EDIT), style='danger',
            fields=(('reason', 'Why (shown when new business is made)', 'text', True),)),
        Act('credit_release', 'Release credit hold', a_credit_release, lambda o, r: o.credit_hold and app.any(r, *EDIT), fields=(('note', 'Note', 'text', False),)),
    ],
    help='People and companies the business deals with – one record each, used by every app. '
         'Each app keeps its own details (lease, pipeline, SLA…) in its own record.'))

def address_check(o, request, old):
    """v1.89.0 (#196) one default invoice and one default delivery address per partner"""
    if not (o.address or o.street or o.city):
        raise AppError('Enter the address.', 'address')
    o.country = (o.country or 'AE').upper()[:2]


def address_saver(o, request, creating, old):
    o.save()
    from .models import PartnerAddress
    if o.is_default_invoice:
        PartnerAddress.objects.filter(partner_id=o.partner_id, is_default_invoice=True).exclude(pk=o.pk).update(is_default_invoice=False)
    if o.is_default_delivery:
        PartnerAddress.objects.filter(partner_id=o.partner_id, is_default_delivery=True).exclude(pk=o.pk).update(is_default_delivery=False)
    return o


from .models import PartnerAddress   # noqa: E402  v1.89.0 (#196)
app.reg(Reg('partner_address', PartnerAddress, 'Saved address', 'Saved addresses', 'Partners',
            cols=('partner', 'kind', 'label', 'company_name', 'contact_name', 'phone', 'city', 'emirate', 'tax_id', 'is_default_invoice', 'is_default_delivery', 'is_active'),
            form=('partner', 'kind', 'label', 'company_name', 'contact_name', 'phone', 'email', 'street', 'address', 'city', 'emirate', 'country', 'po_box', 'tax_id',
                  'is_default_invoice', 'is_default_delivery', 'is_active'),
            manage=EDIT, view=VIEW, create=('any_app_edit',), child_of='partner', check=address_check, saver=address_saver, deletable=True, files=False,
            search=('label', 'company_name', 'contact_name', 'address', 'city', 'partner__name'), filters=('kind', 'emirate', 'is_active'), title='label', subtitle='partner',
            help='Invoice (Bill to), delivery (Ship to) and site addresses with their contact and TRN. Documents keep a copy of the address they were issued with.'))
app.option('partner-addresses', lambda: PartnerAddress.objects.filter(is_active=True).select_related('partner'), lambda x: f'{x.partner} – {x}',
           ('label', 'city', 'address', 'street', 'partner__name'), PartnerAddress)

app.reg(Reg('bank', PartnerBank, 'Bank account', 'Bank accounts', 'Partners',
            cols=('partner', 'bank', 'account_name', 'iban', 'swift', 'currency', 'is_default'),
            form=('partner', 'bank', 'account_name', 'account_no', 'iban', 'swift', 'currency', 'is_default'),
            manage=EDIT, view=('mst_manager', 'app_manager'), create='manage', child_of='partner', check=bank_check,
            search=('bank', 'iban', 'account_no', 'partner__name', 'partner__number'), filters=('currency',), title='bank', subtitle='partner',
            help='Payouts, refunds and supplier payments. Seen and changed by managers only.'))

app.reg(Reg('duplicate', DuplicatePair, 'Possible duplicate', 'Possible duplicates', 'Partners',
            cols=('number', 'partner', 'other', 'reason', 'score', 'status'),
            form=(), readonly=('partner', 'other', 'reason', 'score'), manage=EDIT, view=VIEW, create='none',
            search=('number', 'partner__name', 'other__name', 'partner__number', 'other__number', 'reason'), filters=('status', 'reason'),
            title='number', subtitle='reason', extra=pair_extra, edit_when=lambda o: False, info=('partner', 'other', 'reason', 'score', 'status', 'decided_by', 'decided_at'),
            actions=[
                Act('keep_first', 'Merge – keep the first', a_keep_first, lambda o, r: o.status == 'open' and can_merge(r), style='primary',
                    confirm='The second partner is archived and all its records move to the first. This cannot be undone automatically.'),
                Act('keep_second', 'Merge – keep the second', a_keep_second, lambda o, r: o.status == 'open' and can_merge(r),
                    confirm='The first partner is archived and all its records move to the second. This cannot be undone automatically.'),
                Act('dismiss', 'Not a duplicate', a_dismiss, lambda o, r: o.status == 'open' and app.any(r, *EDIT), fields=(('note', 'Why', 'text', False),)),
            ],
            help='Partners that share a phone, e-mail, ID or tax number. A person decides – nothing is merged on a guess.'))


# ------------------------------------------------------------------ v1.43.0 items (the item master)
def item_label(x):
    return f'{x.name} ({x.code or x.number})' + (f' · {x.get_kind_display()}' if x.kind not in ('goods',) else '')


app.option('items', lambda: Product.objects.filter(is_active=True), item_label, ('name', 'code', 'number', 'barcode', 'manufacturer_no'), Product)
app.option('uoms', lambda: UOM.objects.filter(is_active=True), lambda x: f'{x.name} ({x.code})', ('code', 'name'), UOM)
app.option('item-categories', lambda: ProductCategory.objects.filter(is_active=True), lambda x: x.name, ('code', 'name'), ProductCategory)
app.option('tax-codes', lambda: TaxCode.objects.filter(is_active=True), str, ('code', 'name'), TaxCode)
# v1.107.2 (test finding 1): the partner's payment terms and price book had no list ("No Match") – the Masters app had no option for them
from .models import PaymentTerm as _PTerm, PriceBook as _PBook   # noqa: E402
app.option('payment-terms', lambda: _PTerm.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), _PTerm)
app.option('payment-terms-sale', lambda: _PTerm.objects.filter(is_active=True, use__in=('both', 'sale')), lambda x: str(x), ('code', 'name'))
app.option('payment-terms-purchase', lambda: _PTerm.objects.filter(is_active=True, use__in=('both', 'purchase')), lambda x: str(x), ('code', 'name'))
app.option('price-books', lambda: _PBook.objects.filter(is_active=True), lambda x: str(x), ('code', 'name'), _PBook)
preg.field_options = {'payment_term': 'payment-terms-sale', 'supplier_term': 'payment-terms-purchase', 'price_book': 'price-books'}


COST_LOCK = ('cost_price', 'standard_cost', 'valuation', 'stock_value')
COST_LOCK_MSG = ('The cost of a stock item comes from Inventory while it is on – change it with a stock adjustment (cost increase / decrease) '
                 'in Inventory › Stock documents, or a new standard cost in Inventory › Standard costs.')


def _inv_on():
    try:
        from ZeoApps import services as AS
        return AS.is_active('inventory')
    except Exception:   # noqa: BLE001
        return False


class _CostLock(tuple):
    """v1.75.0 (as Sage 300): read-only on the item form while Inventory is on – the cost comes from the Inventory ledger"""
    def __contains__(self, n):
        return n in COST_LOCK and _inv_on()


STOCK_KINDS = ('goods', 'spare_part', 'consumable')   # v1.106.6 the kinds of item that are stock by default


def item_check(o, request, old):
    if old is not None and old.track_stock and _inv_on():   # v1.75.0 a direct change (screen, API, import) is refused
        data = getattr(request, 'data', None) or {}
        for f in COST_LOCK:
            if hasattr(data, 'get') and f in data and data.get(f) not in (None, ''):
                try:
                    same = Decimal(str(data.get(f))) == Decimal(str(getattr(old, f) or 0)) if f != 'valuation' else data.get(f) == old.valuation
                except Exception:   # noqa: BLE001
                    same = False
                if not same:
                    raise AppError(COST_LOCK_MSG, f)
    if old is None and _inv_on():
        # v1.101.2 a new item has no stock yet: its costing method and standard cost are taken (the read-only lock dropped them
        # without a word – an item created as FIFO or standard was costed at the moving average)
        data = getattr(request, 'data', None) or {}
        if hasattr(data, 'get'):
            if data.get('valuation') in ('average', 'fifo', 'standard'):
                o.valuation = data.get('valuation')
            if data.get('standard_cost') not in (None, ''):
                try:
                    o.standard_cost = Decimal(str(data.get('standard_cost')))
                except Exception:   # noqa: BLE001
                    raise AppError('The standard cost is a number.', 'standard_cost')
    force = str(request.data.get('force_duplicate', '')).lower() in ('1', 'true', 'yes')
    if not force:
        for f, label in (('code', 'code'), ('barcode', 'barcode')):
            v = (getattr(o, f) or '').strip()
            if v and (old is None or getattr(old, f) != v):
                from zeo.appkit.engine import xact_lock   # v1.106.13 (QA 5/16): two users saving the same code / barcode at once
                xact_lock('item-' + f, v.upper())
                dup = Product.objects.filter(**{f + '__iexact': v}).exclude(pk=o.pk or 0).first()
                if dup:
                    raise AppError(f'{dup.name} ({dup.number or dup.code}) already has this {label}. Open it, or use the button below to keep both.', f,
                                   data={'duplicate': {'id': dup.pk, 'number': dup.number or dup.code, 'name': dup.name}})
    if o.kind == 'service':
        o.track_stock = False
    elif old is None and o.kind in STOCK_KINDS and _inv_on():
        # v1.106.6 a new goods item tracks its stock while Inventory is on (before: off unless ticked – Purchase and Sales then took it as a
        # service and received / delivered nothing, while Inventory took it as stock); an explicit "no" on the form or import stays
        data = getattr(request, 'data', None) or {}
        if not (hasattr(data, 'get') and 'track_stock' in data and str(data.get('track_stock')).lower() in ('false', '0', 'no', '')):
            o.track_stock = True


def item_defaults(o, request):
    if not o.tax_id:
        o.tax = TaxCode.objects.filter(is_default=True, is_active=True).first()
    if not o.uom_id and o.kind in ('goods', 'spare_part', 'consumable', 'asset_model'):
        o.uom = UOM.objects.filter(code__iexact='pcs').first() or UOM.objects.filter(base__isnull=True).first()


def item_saver(o, request, creating, old):
    if creating and not o.number:
        o.number = app.next_number('item', 'ITM')
    ITM.save_item(o)
    return o


def a_item_merge(o, request, f):
    need(app.any(request, *EDIT), 'Only a manager can merge items.')
    keep = f.obj('into', Product, True, 'Keep item')
    need(keep.pk != o.pk, 'Choose another item.')
    ITM.merge(keep, o)
    app.event('item', keep.pk, f'{o.number or o.code} ({o.name}) merged into this item by {user_name(request.user)}', request.user)
    app.event('item', o.pk, f'Merged into {keep.number or keep.code} ({keep.name})', request.user)
    return keep


ITEM_FORM = ('kind', 'code', 'name', 'arabic_name', 'category', 'uom', 'barcode', 'is_sold', 'is_purchased', 'sale_price', 'min_price', 'tax',
             'cost_price', 'purchase_price', 'preferred_supplier', 'supplier_code', 'lead_time_days', 'manufacturer', 'manufacturer_no',
             'track_stock', 'min_qty', 'reorder_qty', 'valuation', 'standard_cost', 'hs_code', 'country_of_origin', 'weight_kg',
             'income_account', 'expense_account', 'stock_account', 'tax_category', 'exemption_reason', 'tags', 'description', 'is_active')

ireg = app.reg(Reg('item', Product, 'Item', 'Items', 'Items',
            cols=('number', 'code', 'name', 'kind', 'category', 'uom', 'sale_price', 'preferred_supplier', 'apps_text', 'is_active'),
            form=ITEM_FORM, manage=EDIT, view=VIEW, create=('any_app_edit',), restricted=('cost_price', 'purchase_price', 'standard_cost', 'stock_value'),
            readonly=_CostLock(),
            can_restricted=lambda request, obj=None: app.any(request, *EDIT),
            search=('number', 'code', 'name', 'arabic_name', 'barcode', 'manufacturer_no', 'supplier_code'),
            filters=('kind', 'category', 'is_sold', 'is_purchased', 'track_stock', 'is_active'),
            title='name', subtitle='code', check=item_check, defaults=item_defaults, saver=item_saver,
            tables={'used_in': [('app', 'App', 'text'), ('record', 'Record', 'text'), ('number', 'Number', 'text'), ('name', 'Name', 'text')]},
            info=('used_in', 'stock_qty', 'stock_value', 'updated_at'),
            actions=[Act('merge', 'Merge into another item', a_item_merge, lambda o, r: o.is_active and app.any(r, *EDIT), style='danger',
                         fields=(('into', 'Keep this item (this one is deactivated)', 'opt:items', True),),
                         confirm='Every spare part, charge type, quotation line and price of this item moves to the item you keep.')],
            help='Goods, services, spare parts, consumables, asset models, charges and fees – one list for every app (Odoo: products). '
                 'Stock stays in the apps that keep stores; costs are restricted to managers.'))
app.regs['item'].form_defaults = lambda request: {'track_stock': True} if _inv_on() else {}   # v1.106.6
app.reg(Reg('uom', UOM, 'Unit of measure', 'Units of measure', 'Items', cols=('code', 'name', 'category', 'base', 'factor', 'unece_code', 'is_active'),
            form=('code', 'name', 'category', 'base', 'factor', 'unece_code', 'is_active'), manage=EDIT, view=VIEW, search=('code', 'name'),
            filters=('category', 'is_active'), title='name', subtitle='code', files=False))
app.reg(Reg('item_category', ProductCategory, 'Item category', 'Item categories', 'Items', cols=('code', 'name', 'parent', 'is_active'),
            form=('code', 'name', 'parent', 'is_active'), manage=EDIT, view=VIEW, search=('code', 'name'), filters=('is_active',), title='name', files=False))
app.reg(Reg('tax_code', TaxCode, 'Tax code', 'Tax codes', 'Items', cols=('code', 'name', 'kind', 'rate', 'inclusive', 'is_default', 'is_active'),
            form=('code', 'name', 'kind', 'rate', 'inclusive', 'is_default', 'is_active'), manage=EDIT, view=VIEW, search=('code', 'name'),
            filters=('kind', 'is_active'), title='name', subtitle='code', files=False))


# ------------------------------------------------------------------ v1.67.4 (masters) shared stores and locations
from .models import Location as SharedLocation   # noqa: E402
from . import locations as LOC   # noqa: E402

app.option('locations', lambda: SharedLocation.objects.filter(is_active=True), lambda x: x.path() + (f' ({x.code or x.number})'), ('number', 'code', 'name'),
           SharedLocation)
app.option('stores', lambda: SharedLocation.objects.filter(is_active=True, kind='store'), lambda x: x.path() + (f' ({x.code or x.number})'), ('number', 'code', 'name'))
app.provide('masters.locations', lambda: SharedLocation.objects.filter(is_active=True), lambda x: x.path(), ('number', 'code', 'name'))
app.provide('masters.stores', lambda: SharedLocation.objects.filter(is_active=True, kind='store'), lambda x: x.path(), ('number', 'code', 'name'))


def location_check(o, request, old):
    need(o.name.strip(), 'Enter the name.')
    x, guard = o.parent, 0
    while x is not None and guard < 12:
        need(not o.pk or x.pk != o.pk, 'A place cannot be inside itself.')
        x, guard = x.parent, guard + 1


def location_saver(o, request, creating, old):
    LOC.save_shared(o)
    LOC.refresh_used_in(o)
    return o


lreg = app.reg(Reg('location', SharedLocation, 'Store / location', 'Stores and locations', 'Places',
            cols=('number', 'code', 'name', 'kind', 'parent', 'branch', 'apps_text', 'is_active'),
            form=('name', 'code', 'kind', 'parent', 'branch', 'address', 'is_active'), manage=EDIT, view=VIEW, create='manage',
            search=('number', 'code', 'name', 'address'), filters=('kind', 'is_active', 'branch'), title='name', subtitle='number',
            check=location_check, saver=location_saver, files=False,
            tables={'used_in': [('app', 'App', 'text'), ('record', 'Record', 'text'), ('number', 'Number', 'text'), ('name', 'Name', 'text')]},
            info=('used_in', 'updated_at'),
            help='Sites, buildings, rooms and stores of the company – one list for every app. Asset Management and Maintenance keep '
                 'their own location records linked here; the Inventory app will keep its stock per store on these records.'))


# ------------------------------------------------------------------ dashboard / my work / daily
def dashboard(request):
    qs = active_partners()
    return {'cards': [
        {'label': 'Business partners', 'value': qs.count()},
        {'label': 'Companies', 'value': qs.filter(kind='company').count()},
        {'label': 'Individuals', 'value': qs.filter(kind='individual').count()},
        {'label': 'Blocked', 'value': qs.filter(status='blocked').count()},
        {'label': 'Possible duplicates', 'value': DuplicatePair.objects.filter(status='open').count()},
    ]}


def my_work(request):
    if not app.any(request, *EDIT):
        return []
    rows = [{'title': f'{x.partner.name} ↔ {x.other.name}', 'sub': x.reason, 'kind': 'duplicate', 'id': x.pk}
            for x in DuplicatePair.objects.filter(status='open').select_related('partner', 'other')[:20]]
    return [{'title': 'Possible duplicates to review', 'rows': rows}] if rows else []


def daily():
    n = PT.link_all()
    m = ITM.link_all()   # v1.43.0
    b = LG.refresh_all()   # v1.44.0 balances
    v = ACC.valuation()    # v1.44.0 stock value of items
    return {'linked': n, 'items_linked': m, 'balances': b, 'stock_value': float(v['total'])}


app.dashboard, app.my_work, app.daily = dashboard, my_work, daily


# v1.67.8 (fixes) item 14: the "Used in" rows and the apps / roles columns are stored in English – shown in the reader's language
for _r in (preg, ireg, lreg):
    _r.translate_tables = {'used_in': ('app', 'record', 'roles', 'active', 'name')}
    _r.translate_cols = ('apps_text', 'roles_text')


# ------------------------------------------------------------------ v1.95.0 (#239) e-mail templates of the documents (Sales and Purchase)
from .models import MailTemplate   # noqa: E402


def mt_check(o, request, old):
    if o.is_default:
        MailTemplate.objects.filter(doc_type=o.doc_type, language=o.language, is_default=True).exclude(pk=o.pk or 0).update(is_default=False)
    from .docout import fill
    for f_ in ('subject', 'body'):
        try:
            str(getattr(o, f_) or '').format_map({k: '' for k in ('number', 'date', 'partner', 'contact', 'total', 'currency', 'due_date', 'reference', 'company', 'user')})
        except KeyError as ex:
            raise AppError(f'{{{ex.args[0]}}} is not a placeholder – use {{number}} {{date}} {{partner}} {{contact}} {{total}} {{currency}} {{due_date}} {{reference}} {{company}} {{user}}.', f_)
        except (ValueError, IndexError):
            raise AppError('A { or } without its pair – write placeholders as {number}.', f_)


app.reg(Reg('mailtpl', MailTemplate, 'E-mail template', 'E-mail templates', 'Setup', cols=('doc_type', 'name', 'language', 'subject', 'attach_pdf', 'is_default', 'is_active'),
      form=('doc_type', 'name', 'language', 'subject', 'body', 'attach_pdf', 'cc', 'is_default', 'is_active'), manage=EDIT, view=VIEW, search=('name', 'subject'),
      filters=('doc_type', 'language', 'is_active'), title='name', subtitle='doc_type', check=mt_check, files=False,
      help='The e-mail a quotation, order, invoice, credit note, request for quotation or purchase order goes out with: the subject and the text with '
           'placeholders ({number}, {partner}, {total} …) in English or Arabic, the document attached as a PDF in the customer\'s / supplier\'s layout. '
           'Used by "E-mail" on the document; the default of its language unless another is chosen.'))


# ------------------------------------------------------------------ v1.96.0 (#241) the customer / supplier portal login
from . import portal as _TP   # noqa: E402
preg.actions = list(preg.actions) + [
    Act('portal', 'Portal login', lambda o, r, f: _TP.invite_action(o, r, f), lambda o, r: bool(o.email) and app.any(r, *EDIT) and bool(_TP.role_names(o) & {'customer', 'supplier'}),
        fields=(('reset', 'Reset the password (a login exists)', 'bool', False),), confirm='The customer / supplier gets a login to the portal by e-mail.'),
    Act('portal_off', 'Close the portal login', lambda o, r, f: _TP.revoke_action(o, r, f), lambda o, r: bool(o.portal_user_id) and app.any(r, *EDIT), style='danger')]
preg.info = tuple(getattr(preg, 'info', ()) or ()) + ('portal_user',)
# v1.106.11 (field check): a contact's company is chosen from the company partners only (the list of every partner let a person be
# chosen, and the contact then could not be saved: "The company of a contact must be a company partner")
preg.field_options = {**(getattr(preg, 'field_options', None) or {}), 'parent': 'companies'}


# ------------------------------------------------------------------ v1.101.3 proposal designs (quotations and estimates printed as proposals)
from zeo.appkit.engine import Act as _Act   # noqa: E402
from . import proposals as _PS   # noqa: E402
from .models import ProposalDesign, ProposalSection   # noqa: E402


def _pd_scope(qs, request):
    _PS.ensure_library()
    return qs


def _pd_saver(o, request, creating, old=None):
    o.save()
    if o.is_default:   # one default design for quotations, one for estimates
        uses = {'quotation': ('quotation', 'both'), 'estimate': ('estimate', 'both'), 'both': ('quotation', 'estimate', 'both')}[o.use_for]
        ProposalDesign.objects.exclude(pk=o.pk).filter(is_default=True, use_for__in=uses).update(is_default=False)


def _pd_preview(o, request, f):
    from django.http import HttpResponse
    r = HttpResponse(_PS.sample_pdf(o), content_type='application/pdf')
    r['Content-Disposition'] = f'inline; filename="{o.name} – preview.pdf"'
    return r


def _pd_copy(o, request, f):
    from .models import MasterFile
    secs = list(o.sections.all())
    files = list(MasterFile.objects.filter(model='psection', object_id__in=[s.pk for s in secs]))
    c = ProposalDesign.objects.get(pk=o.pk)
    c.pk = None
    c.name, c.library_key, c.is_default = f'{o.name} (copy)'[:120], '', False
    c.save()
    for s in secs:
        old = s.pk
        s.pk, s.design = None, c
        s.save()
        for x in [x for x in files if x.object_id == old]:
            x.pk, x.object_id = None, s.pk
            x.save()
    return {'message': f'Copied as "{c.name}" – change it there; the sample stays as it was.'}


def _pd_default(o, request, f):
    o.is_default = True
    _pd_saver(o, request, False)
    return {'message': f'{o.name} is now the default design for {o.get_use_for_display().lower()}.'}


app.reg(Reg('pdesign', ProposalDesign, 'Proposal design', 'Proposal designs', 'Print',
            cols=('name', 'industry', 'style', 'use_for', 'is_default', 'is_active'),
            form=('name', 'industry', 'style', 'use_for', 'description', 'primary_colour', 'accent_colour', 'paper_colour', 'font', 'heading_font',
                  'is_default', 'is_active'),
            manage=EDIT, view=VIEW, search=('name', 'description'), filters=('industry', 'style', 'use_for', 'is_active'), title='name', subtitle='description',
            scope_fn=_pd_scope, saver=_pd_saver, deletable=True, children=(('Sections', 'psection', 'design'),), info=('library_key',),
            actions=[_Act('preview', 'Preview', _pd_preview, lambda o, r: True, style='primary'),
                     _Act('copy', 'Make a copy to change', _pd_copy, lambda o, r: app.is_admin(r) or app.any(r, *EDIT)),
                     _Act('default', 'Use as the default', _pd_default, lambda o, r: not o.is_default and (app.is_admin(r) or app.any(r, *EDIT)))],
            help='Quotations and Job Costing estimates printed as proposals: cover, letter, about us, the priced lines, terms, clients and a closing '
                 'page. Five sample designs for each industry are ready – make a copy, change the texts and attach your own pictures.'))
app.reg(Reg('psection', ProposalSection, 'Proposal section', 'Proposal sections', 'Print',
            cols=('sequence', 'kind', 'title', 'variable'),
            form=('design', 'sequence', 'kind', 'variable', 'title', 'eyebrow', 'text', 'image_name'), manage=EDIT, view=VIEW, child_of='pdesign',
            search=('title', 'text'), filters=('kind',), title='title', subtitle='kind', deletable=True,
            help='One page or part of the proposal. Attach pictures to it (the cover picture, a page designed elsewhere, client logos, materials). '
                 '"Insert a field" adds {customer}, {project}, {total} … from a list; "Preview" shows the page; "Ask ZEO AI" writes or improves the text.'))
from . import proposal_tools as _PT   # noqa: E402  v1.101.3 Insert a field · Preview · Ask ZEO AI
_PT.attach_section(app, EDIT)


# ------------------------------------------------------------------ v1.105.4 Export data (the company's history for a period, to files)
from .models import DataExport   # noqa: E402


def _dx_check(o, request=None, *a):
    from django.utils import timezone as _tz
    if o.date_to and o.date_from and o.date_to < o.date_from:
        raise AppError('"To" is before "From".', 'date_to')
    if o.date_from and o.date_from > _tz.localdate():
        raise AppError('"From" is in the future.', 'date_from')
    if not (o.import_sheets or o.all_data or o.files):
        raise AppError('Choose at least one of: import-ready accounting sheets, all records, attached files.', 'all_data')


def _dx_can_make(o, r):
    from DataTools.data_export import stale
    return app.is_admin(r) and (o.status in ('draft', 'done', 'failed') or stale(o))


def _dx_make(o, request, f):
    from django.db import connection as _c, transaction as _t
    from django.utils import timezone as _tz
    from DataTools.data_export import dispatch
    DataExport.objects.filter(pk=o.pk).update(status='queued', progress='Waiting to start…', message='', made_by=request.user, beat=_tz.now())
    schema, pk = _c.schema_name, o.pk
    _t.on_commit(lambda: dispatch(schema, pk))
    return {'message': 'The export is being made in the background. This page shows the progress; you get a notice when the file is ready under Files.'}


def _dx_extra(o, request):
    """the tables in the file, with their rows (from the manifest)"""
    t = (o.manifest or {}).get('tables') or []
    if not t:
        return {}
    rows = [{'file': x.get('file', ''), 'table': x.get('table', ''), 'rows': x.get('rows', 0), 'filter': x.get('filter', '')} for x in t[:2000]]
    return {'tables': [{'name': '_tables_in_the_file', 'label': 'Tables in the file', 'rows': rows,
                        'columns': [{'key': 'file', 'label': 'Folder / workbook', 'type': 'text'}, {'key': 'table', 'label': 'Table', 'type': 'text'},
                                    {'key': 'rows', 'label': 'Rows', 'type': 'number'}, {'key': 'filter', 'label': 'Records', 'type': 'text'}]}]}


app.reg(Reg('data_export', DataExport, 'Data export', 'Data exports', 'Setup', number=('data_export', 'DX'),
            cols=('number', 'title', 'date_from', 'date_to', 'area', 'fmt', 'status', 'rows', 'created_at'),
            form=('title', 'date_from', 'date_to', 'area', 'fmt', 'import_sheets', 'all_data', 'audit_logs', 'files'),
            manage=(), view=(), create='manage', search=('number', 'title'), filters=('status', 'area', 'fmt'), title='number', subtitle='title',
            check=_dx_check, edit_when=lambda o: o.status in ('draft', 'done', 'failed'),
            info=('status', 'progress', 'message', 'table_count', 'rows', 'size', 'made_by', 'started_at', 'ended_at'), extra=_dx_extra,
            actions=[Act('make', 'Make the export file', _dx_make, lambda o, r: _dx_can_make(o, r), style='primary',
                         confirm='The file holds the company\'s data for the period (salaries and personal details too, when the area includes them). '
                                 'It is made in the background and kept on this record for admins.')],
            help='Export the company\'s history from a date to a date as files another software can import – like "Export data" in Zoho. '
                 'Masters (accounts, customers, suppliers, items, employees) come in full; transactions and their lines in the period. '
                 'The .zip has import-ready accounting sheets (chart of accounts, contacts, items, opening balances, journals, invoices, bills, payments) '
                 'and every table of the chosen area, as Excel workbooks or CSV files. Passwords, keys and tokens are never exported. Company admins only.'))

# v1.106.13 (QA 2/16) the Company of a contact: only company partners are offered (every partner was, and saving refused an individual)
app.regs['partner'].field_options = {**(getattr(app.regs['partner'], 'field_options', None) or {}), 'parent': 'companies'}
