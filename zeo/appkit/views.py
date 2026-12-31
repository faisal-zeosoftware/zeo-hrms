"""Kit API views. Each view is made per app with View.as_view(app=the_app)."""
from zeo.paging import qlimit   # v1.107.19
import re
from io import BytesIO

from django.db import models as M, transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import packs as P
from .engine import (DYN, check_stamp, clean_note, dyn_defs, dyn_map, dyn_meta, dyn_raw, dyn_show)  # noqa: E402  v1.67.27
from .engine import SAFE_WHILE_WAITING, need_not_waiting  # noqa: E402  v1.107.2 (QA 8/16)
from .engine import (REGISTRY, AppError, CompanyMember, In, action_ok, locked_again, d, detail, field_of, fmeta, form_defaults, guard, jsonable, link_options,
                     need, other_app, ser, save, tables, user_name)


class Base(APIView):
    app = None
    zeo_access = False   # rights are checked here
    zeo_scope = False
    permission_classes = [CompanyMember]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def zeo_model_for(self, kwargs):
        """v1.22.0: the record panel (notes, activities, files, history, extra fields) finds the register's model."""
        r = self.app.regs.get((kwargs or {}).get('kind')) if self.app is not None else None
        return r.model if r is not None else None



def _with_links(r, qs):
    """v1.106.13 the records linked from the list columns read with the rows (one join / one extra query per column) – the label of
    each link was read row by row: 6 queries a row for the CRM opportunities list; and the record id as the last sort key"""
    from .engine import ftype
    fks, m2ms = [], []
    for n in r.cols:
        if n.startswith(DYN) or n in getattr(r, 'links', {}):
            continue
        try:
            t = ftype(field_of(r.model, n))
        except Exception:   # noqa: BLE001 – a computed column
            continue
        (fks if t == 'fk' else m2ms if t == 'm2m' else []).append(n)
    try:
        if fks:
            qs = qs.select_related(*fks)
        if m2ms:
            qs = qs.prefetch_related(*m2ms)
        # a stable order: rows with the same sort value (two accounts of the same name, no order at all) came back in any order,
        # so a page (offset / limit) could repeat or miss a row – the record id breaks the ties
        order = list(qs.query.order_by) or list(qs.model._meta.ordering or [])
        names = {str(o).lstrip('-') for o in order if isinstance(o, str)}
        if not ({'pk', 'id'} & names):
            qs = qs.order_by(*order, 'pk')
    except Exception:   # noqa: BLE001 – a queryset that cannot take it (values, union …) is read as before
        pass
    return qs

def can_setup(app, request):
    return app.is_admin(request) or app.is_manager(request)


def links_state(app):
    s = app.settings()
    out = []
    for label, title, what in app.links:
        other = REGISTRY.get(label)
        installed = other is not None and other.settings_model._meta.db_table.lower() in tables()
        active = bool(installed and other.activated())
        off = label in (s.links_off or [])
        out.append({'app': label, 'title': title, 'what': clean_note(what), 'installed': installed, 'activated': active, 'off': off,
                    'working': active and not off, 'page': other.page if other else ''})
    return out


def app_info(app, request):
    s = app.settings()
    code, label, sug = P.suggested(app)
    r = app.rights(request)
    return jsonable({
        'app': app.label, 'slug': app.slug, 'title': app.title, 'activated': bool(s.activated_at), 'activated_at': s.activated_at,
        'activated_by': user_name(s.activated_by), 'industry': s.industry, 'industry_label': app.packs.get(s.industry, {}).get('label', s.industry),
        'industry_source': s.industry_source, 'company_industry': code, 'company_industry_label': label, 'suggested': sug,
        'packs_installed': s.packs_installed, 'terms': s.terms or {}, 'require_review': s.require_review,
        'rights': r, 'can_setup': can_setup(app, request), 'links': links_state(app),
        'features_on': (__import__('zeo.appkit.features', fromlist=['state']).state(app) if getattr(app, 'features', None) else {}),
        'settings': {f: _sval(s, f) for f in app.settings_fields if f not in _hidden_settings(app)} | ({'secret_set': bool(getattr(s, 'messaging_secret', ''))} if hasattr(app, 'set_secret') else {}),
        'settings_meta': [_smeta(app, f) for f in app.settings_fields if f not in _hidden_settings(app)],
        'to_review': len(P.to_review(app)) if s.activated_at else 0,
        'roles': [{'code': k, 'label': v} for k, v in app.roles],
    })


def _hidden_settings(app):
    if not getattr(app, 'features', None):
        return set()
    from . import features as FT
    return FT.hidden_settings(app)


class FeaturesView(Base):
    """v1.75.0 Settings › Features of the app: GET the list; PATCH {key: true|false, …}; POST {do: 'all' | 'standard' | 'preset', preset}"""
    needs_activation = False

    @guard
    def get(self, request):
        from . import features as FT
        return Response(FT.listing(self.app) | {'can_change': can_setup(self.app, request)})

    @guard
    def patch(self, request):
        from . import features as FT
        need(can_setup(self.app, request), 'Only the manager of the app or an administrator switches features on or off.')
        FT.save(self.app, {k: v for k, v in dict(request.data).items()}, request.user)
        return Response(FT.listing(self.app) | {'can_change': True})

    @guard
    def post(self, request):
        from . import features as FT
        need(can_setup(self.app, request), 'Only the manager of the app or an administrator switches features on or off.')
        do = str(request.data.get('do') or '')
        feats = getattr(self.app, 'features', [])
        if do == 'all':
            vals = {f.key: True for f in feats}
        elif do == 'standard':   # back to standard: only the features not in use go off
            vals = {f.key: (f.standard or bool(FT.used(f))) for f in feats}
        elif do == 'preset':
            p = (getattr(self.app, 'presets', None) or {}).get(str(request.data.get('preset') or ''))
            need(p is not None, 'Choose a preset.')
            vals = {k: True for k in p[1]}
        else:
            raise AppError('Choose: all, standard or preset.')
        FT.save(self.app, vals, request.user)
        return Response(FT.listing(self.app) | {'can_change': True})


def _sval(s, name):
    v = getattr(s, name)
    return v.pk if hasattr(v, '_meta') else v   # v1.75.0 a link (Inventory: the default account set) is its id


def _smeta(app, name):
    from .engine import ftype, label_of
    f = app.settings_model._meta.get_field(name)
    m = {'name': name, 'label': label_of(f), 'type': ftype(f), 'help': str(f.help_text or '')}
    if ftype(f) == 'fk':   # v1.75.0 a link in the settings: offered as a choice of its records
        qs = f.related_model.objects.all()
        if hasattr(f.related_model, 'parent'):
            qs = qs.filter(parent__isnull=True)
        m['type'] = 'choice'
        m['choices'] = [{'value': o.pk, 'label': str(getattr(o, 'code', '') and f'{o.code} – {o}' or o)} for o in qs[:300]]
        return m
    if f.choices:
        m['choices'] = [{'value': k, 'label': str(v)} for k, v in f.choices]
    elif name.endswith('_journal') and m['type'] == 'int':
        # v1.107.4 a bank account of ZEO Accounting kept by its id (Property: "Bank account for receipts and refunds") is offered as a
        # choice of the bank and cash journals – it was a bare number box, and a user had to know the journal's internal id
        try:
            from ZeoLedger.models import Journal
            m['type'] = 'choice'
            m['choices'] = [{'value': '', 'label': '–'}] + [{'value': j.pk, 'label': f'{j.code} – {j.name}'} for j in Journal.objects.filter(kind__in=('bank', 'cash')).order_by('code')[:300]]
        except Exception:   # noqa: BLE001 – Accounting not installed
            pass
    return m


class AppInfoView(Base):
    needs_activation = False

    @guard
    def get(self, request):
        return Response(app_info(self.app, request))

    @guard
    def patch(self, request):
        """Manager: require_review, terms and the app's own settings."""
        a = self.app
        need(can_setup(a, request), f'Only the {a.title} manager or an administrator can change settings.')
        f = In(request)
        s = a.settings()
        changed = []
        if f.has('require_review'):
            s.require_review = f.b('require_review')
            changed.append('review rule')
        if f.has('terms'):
            t = f.j('terms') or {}
            if not isinstance(t, dict):
                raise AppError('Terms are not valid.', 'terms')
            s.terms = {str(k)[:40]: str(v)[:60] for k, v in t.items() if str(v).strip()}
            changed.append('wording')
        from .engine import ftype
        for n in a.settings_fields:
            if not f.has(n):
                continue
            fld = a.settings_model._meta.get_field(n)
            t = ftype(fld)
            if t == 'bool':
                v = f.b(n)
            elif t == 'decimal':   # v1.73.19 (item 289) an empty optional number is saved empty – it gave a server error ("NOT_PROVIDED")
                v = f.n(n, None)
                v = (None if fld.null else fld.get_default()) if v is None else v
            elif t == 'int':
                v = f.i(n)
                v = (None if fld.null else fld.get_default()) if v is None else v
            elif t == 'json':
                v = f.j(n)
            elif t in ('date', 'datetime', 'time') or isinstance(fld, M.TimeField):   # v1.75.0 an empty date clears it; v1.107.4 an empty time too
                # (the Garage settings could not be saved while "Workshop opens / closes" were empty: '' is not a time)
                v = f.s(n) or None
                if v is None and not fld.null:
                    continue
            elif t == 'fk':   # v1.75.0
                i = f.i(n)
                v = fld.related_model.objects.filter(pk=i).first() if i else None
                if i and v is None:
                    raise AppError(f'{fld.verbose_name}: not found.', n)
            elif t == 'choice':
                # v1.106.9 the blank choice ("Not sent", "None") clears the setting – the field has no default, and
                # NOT_PROVIDED was saved ("A text is longer than its field allows"): a setting once chosen could not be switched off
                dflt = fld.get_default() if fld.has_default() else ('' if '' in dict(fld.choices) or fld.blank else None)
                v = f.choice(n, fld.choices, dflt)
                if v is None and not fld.null:
                    continue
            else:
                v = f.s(n)
            if t in ('decimal', 'int') and v is not None:   # v1.107.2 (QA 4/16) settings were saved without the number check of the screens
                from .engine import _num_ok                   # (a late fee of 500 %, a negative rate …)
                from decimal import Decimal as _Dec
                _num_ok(fld, n, _Dec(str(v)))
            setattr(s, n, v)
            changed.append(str(fld.verbose_name))
        if f.has('secret') and f.s('secret') and hasattr(a, 'set_secret'):   # v1.40.0: a provider key, kept encrypted and never returned (empty = keep)
            a.set_secret(s, f.s('secret'))
            changed.append('provider key')
        if getattr(a, 'settings_check', None):   # v1.75.0 an app may refuse a change (Inventory: the costing level once stock moved)
            a.settings_check(s, request)
        s.save()
        if changed:
            a.event('settings', 0, 'Settings changed: ' + ', '.join(changed), request.user)
        return Response(app_info(a, request))


class ActivateView(Base):
    needs_activation = False

    @guard
    def get(self, request):
        a = self.app
        out = app_info(a, request)
        out['packs'] = [P.summary(a, c) for c in a.packs]
        out['can_activate'] = can_setup(a, request)
        return Response(out)

    @guard
    def post(self, request):
        a = self.app
        need(can_setup(a, request), f'Only the {a.title} manager or an administrator can activate {a.title}.')
        f = In(request)
        added = P.activate(a, f.s('industry') or 'general', request.user)
        r = self.get(request)
        r.data['added'] = added
        return r


class PackView(Base):
    @guard
    def get(self, request):
        a = self.app
        s = a.settings()
        code, label, sug = P.suggested(a)
        return Response({'industry': s.industry, 'industry_source': s.industry_source, 'company_industry_label': label, 'suggested': sug,
                         'installed': s.packs_installed, 'packs': [P.summary(a, c) for c in a.packs], 'to_review': P.to_review(a),
                         'can_setup': can_setup(a, request)})

    @guard
    def post(self, request):
        """{code, primary}: add a pack (only adds); primary also makes it this app's industry."""
        a = self.app
        need(can_setup(a, request), 'Only a manager or an administrator can install packs.')
        f = In(request)
        code = f.s('code')
        if f.b('primary'):   # v1.67.6 (setup) item 8: an app with records keeps its industry
            from ZeoApps.industrylock import refusal
            from ZeoApps.numbering import LABEL_KEY
            msg = refusal(LABEL_KEY.get(a.label, ''), code)
            if msg:
                return Response({'detail': msg, 'locked': True}, status=409)
        added = a.install(code, request.user, primary=f.b('primary'))   # v1.33.0: through the app (CRM also seeds the masters)
        if f.b('primary'):
            s = a.settings()
            _, _, sug = P.suggested(a)
            s.industry_source = 'company' if code == sug else 'chosen'
            s.save()
        r = self.get(request)
        r.data['added'] = added
        return r


class ReviewView(Base):
    @guard
    def post(self, request):
        """{items: [{key, id}], action: reviewed|off}: confirm pack rows or switch them off."""
        a = self.app
        need(can_setup(a, request), 'Only a manager or an administrator can review pack items.')
        f = In(request)
        items = f.j('items') or []
        act = f.s('action') or 'reviewed'
        n = 0
        for it in items:
            key = str(it.get('key', ''))
            if key not in a.pack_models:
                continue
            model, _ = a.pack_models[key]
            x = model.objects.filter(pk=it.get('id')).first()
            if x is None:
                continue
            x.review_status = 'reviewed'
            if act == 'off':
                x.is_active = False
            x.save()
            n += 1
        a.event('settings', 0, f'{n} pack item(s) {"reviewed" if act != "off" else "switched off"} by {user_name(request.user)}', request.user)
        return Response({'done': n, 'to_review': P.to_review(a)})


class LinksView(Base):
    @guard
    def get(self, request):
        return Response(links_state(self.app))

    @guard
    def post(self, request):
        """{app, on}: switch the link to another app on or off (in this app)."""
        a = self.app
        need(can_setup(a, request), 'Only a manager or an administrator can change links.')
        f = In(request)
        label = f.s('app')
        if label not in [x[0] for x in a.links]:
            raise AppError('Unknown app.')
        s = a.settings()
        off = [x for x in (s.links_off or []) if x != label]
        if not f.b('on'):
            off.append(label)
        s.links_off = off
        s.save()
        a.event('settings', 0, f'Link to {label} switched {"on" if f.b("on") else "off"} by {user_name(request.user)}', request.user)
        return Response(links_state(a))


class DashboardView(Base):
    @guard
    def get(self, request):
        # v1.106.17 (QA 7/16 – every endpoint as a self-service employee): any member of the company read an app's home figures through
        # the API (Accounting: cash and bank, customers owe, profit, VAT; Purchase, Sales …) although they could open none of its
        # registers. The dashboard is for those who can open at least one register of the app (or set it up).
        if not (any(r.can_open(request) for r in self.app.regs.values()) or can_setup(self.app, request)):
            return Response({'detail': 'You have no access to this app.'}, status=403)
        # v1.22.0: the period (?from=&to=) and the Branch picked on the dashboard
        b = request.query_params.get('branch')
        if b and str(b).isdigit():
            from .engine import branch_ids
            allowed = branch_ids(request)
            request._zeo_dash_branch = int(b) if allowed is None or int(b) in allowed else -1
        from .engine import dash_period
        frm, to = dash_period(request)
        from .engine import branch_ids, install_branch_scope, scoped   # v1.105.1 the dashboard keeps to the user's branches
        install_branch_scope(self.app.label)
        pick = getattr(request, '_zeo_dash_branch', None)
        if pick:   # v1.106.9 (test 11, F3/F4) a branch picked on the dashboard: every figure of that branch only
            out = scoped(self.app.dashboard, lambda r: [pick], lambda r: True)(request) if self.app.dashboard else {}
        else:   # v1.106.9 an administrator's top-bar branches are a filter (strict); a branch user keeps the shared records
            from .engine import branch_narrowed
            narrowed = branch_narrowed(request)
            out = scoped(self.app.dashboard, branch_ids, lambda r: narrowed)(request) if self.app.dashboard else {}
            if narrowed and isinstance(out, dict):   # the lists the cards open count the same records (no record without a branch)
                for c_ in out.get('cards') or []:
                    lk = c_.get('link') if isinstance(c_, dict) else None
                    if isinstance(lk, str) and lk.startswith('r/'):
                        c_['link'] = lk + ('&' if '?' in lk else '?') + 'branch_only=1'
        if isinstance(out, dict):
            hidden = set()
            try:   # v1.106.16 (QA 12) a card of a switched-off feature opened "… the feature is switched off" (Lots, Reorder, Landed costs,
                # Purchase requests on a new company): the card is left out with its feature
                from . import features as FT
                hidden = set(FT.hidden_regs(self.app)) if getattr(self.app, 'features', None) else set()
            except Exception:   # noqa: BLE001
                hidden = set()
            cards = []
            for c_ in out.get('cards') or []:
                lk = c_.get('link') if isinstance(c_, dict) else None
                if isinstance(lk, str) and lk.startswith('r/') and lk[2:].split('?')[0].split('/')[0] in hidden:
                    continue
                if pick and pick > 0 and isinstance(lk, str):
                    # v1.106.16 (QA 12) the card of one branch opens that branch's records / report – it opened the whole company
                    if lk.startswith('r/') and 'branch=' not in lk:
                        c_['link'] = lk + ('&' if '?' in lk else '?') + f'branch={pick}'
                    elif '/report-options/r/' in lk and 'branch=' not in lk:
                        c_['link'] = lk + ('&' if '?' in lk else '?') + f'branch={pick}'
                cards.append(c_)
            if 'cards' in out:
                out['cards'] = cards
            try:   # v1.106.16 (QA 12) the company's currency in the captions, as on the reports and the CEO dashboard – a Kuwait company's
                # dashboards said "Cash and bank (AED)", "Profit this year (AED)" while its reports said KWD
                from CountryPack.services import swap_currency
                for grp in ('cards', 'bars', 'lists'):
                    for it in out.get(grp) or []:
                        if isinstance(it, dict):
                            for k_ in ('label', 'hint', 'title'):
                                if isinstance(it.get(k_), str):
                                    it[k_] = swap_currency(it[k_])
            except Exception:   # noqa: BLE001 – a caption is never worth a failed dashboard
                pass
        out['period'] = {'from': frm, 'to': to}
        return Response(jsonable(out))


class MyWorkView(Base):
    @guard
    def get(self, request):
        from .engine import branch_ids, install_branch_scope, scoped   # v1.105.1
        install_branch_scope(self.app.label)
        return Response(jsonable(scoped(self.app.my_work, branch_ids)(request) if self.app.my_work else []))


# ------------------------------------------------------------------ registers
def get_reg(app, kind, request):
    r = app.regs.get(kind)
    if r is None:
        raise Http404
    if not r.can_open(request):
        # v1.106.9 a screen of a feature that is switched off said "You have no access" – to an administrator too
        try:
            from . import features as FT
            if getattr(app, 'features', None) and kind in FT.hidden_regs(app):
                f = next((x for x in app.features if kind in getattr(x, 'regs', ())), None)
                if f is not None:
                    raise AppError(f'{r.plural} – the feature "{f.label}" is switched off. '
                                   f'Switch it on in {app.title} › Setup › Features.', status=409)
        except AppError:
            raise
        except Exception:   # noqa: BLE001
            pass
        need(False, f'You have no access to {r.plural.lower()}.')
    return r


def reg_meta(r, request):
    m = _reg_meta_plain(r, request)
    fd = getattr(r, 'form_defaults', None)   # v1.106.6 a new form's defaults that depend on the company (an item tracks stock while Inventory is on)
    if fd:
        try:
            d_ = fd(request) or {}
            m['form'] = [dict(x, default=d_[x['name']]) if x['name'] in d_ else x for x in m['form']]
        except Exception:   # noqa: BLE001
            pass
    try:   # v1.105.2 Settings › Field access: hidden fields left out, read-only ones not on the form
        from .engine import fa_sets
        fh, fr = fa_sets(r, request)
        if r.restricted and not r.show_restricted(request):   # v1.107.15 the register's restricted fields too (store staff saw "NaN" for prices)
            fh = set(fh) | set(r.restricted)
        if fh or fr:
            m['cols'] = [x for x in m['cols'] if x['name'] not in fh]
            m['filters'] = [x for x in m['filters'] if x['name'] not in fh]
            m['form'] = [dict(x, readonly=True) if x['name'] in fr else x for x in m['form'] if x['name'] not in fh]
            m['field_access'] = {'hidden': sorted(fh), 'read_only': sorted(fr)}
    except Exception:   # noqa: BLE001
        pass
    return m


def _reg_meta_plain(r, request):
    return {'kind': r.kind, 'label': r.label, 'plural': r.plural, 'group': r.group, 'help': clean_note(r.help), 'child_of': r.child_of,
            'cols': [fmeta(r, c) for c in r.cols if not r.link_off(c)], 'form': form_defaults(r, [fmeta(r, c) for c in r.form if not r.link_off(c)]),   # v1.106.13 the only branch / warehouse filled in
            'filters': [fmeta(r, c) for c in r.filters if not r.link_off(c)], 'can_create': r.can_create(request) and r.create != 'none',
            'manages': r.manages(request), 'files': r.files, 'review': r.review,
            # v1.45.0 mass actions and Duplicate: the workflow actions (run on many rows), deletable, can duplicate
            'actions': [{'name': a.name, 'label': a.label, 'style': a.style, 'confirm': a.confirm, 'many': bool(getattr(a, 'many', False)),   # v1.82.0
                         'fields': [{'name': n, 'label': l, 'type': t, 'required': bool(q)} for n, l, t, q in a.fields
                                    if t != 'qtylines' and n not in getattr(a, 'tables', {})]}   # v1.106.6 a line table needs the record
                        for a in r.actions if a.offered(request)],
            'deletable': r.can_delete(request) or bool(getattr(r, 'deletable', False) and r.child_of and r.create != 'none' and r.can_create(request)),   # v1.107.21 lines of a parent the user may change (checked per record)
            'can_duplicate': r.can_create(request) and r.create != 'none' and not r.child_of and dup_possible(r),
            'print_doc': _print_doc(r, request)}   # v1.67.7 (admin): the Print row action (company design)


def reg_meta_dyn(r, request):
    """v1.67.27: the register's metadata with its dynamic fields (CRM industry fields): on the form (each with its "when" and
    section), as list columns when marked "show in list", as list filters when marked "filter"."""
    m = _reg_meta(r, request)
    for n in (getattr(r, 'choices_fn', None) or {}):   # a pick list worked out per company: no column / filter with one choice, no field without any
        k = len(next((x.get('choices') or [] for x in m['form'] + m['cols'] + m['filters'] if x['name'] == n), []))
        m['cols'] = [x for x in m['cols'] if x['name'] != n or k > 1]
        m['filters'] = [x for x in m['filters'] if x['name'] != n or k > 1]
        m['form'] = [x for x in m['form'] if x['name'] != n or k > 0]
    defs = dyn_defs(r, request)
    if defs:
        m['form'] = m['form'] + [dyn_meta(x) for x in defs]
        m['cols'] = m['cols'] + [dyn_meta(x) for x in defs if x.get('list')]
        m['filters'] = m['filters'] + [dyn_meta(x) for x in defs if x.get('filter') and x.get('type') in ('choice', 'yesno')]
    return m


_reg_meta, reg_meta = reg_meta, reg_meta_dyn


def _print_doc(r, request):
    try:
        from PrintTemplates.appdocs import print_doc_for
        return print_doc_for(r.model, request)
    except Exception:
        return None


class RegistersView(Base):
    @guard
    def get(self, request):
        return Response([reg_meta(r, request) for r in self.app.regs.values() if r.can_open(request)])


def filtered(r, request):
    q = request.query_params
    qs = r.scope(request)
    from .engine import fa_sets as _fas
    _fh = _fas(r, request)[0]   # v1.105.2 Settings › Field access: no search or filter on a hidden field (it would tell its value)
    if q.get('q'):
        cond = Q()
        for s_ in r.search:
            if s_.split('__')[0] in _fh:
                continue
            cond |= Q(**{s_ + '__icontains': q['q']})
        qs = qs.filter(cond)
    for flt in r.filters:
        if flt in _fh:
            continue
        if q.get(flt) not in (None, ''):
            fld = field_of(r.model, flt)
            v = q[flt]
            if isinstance(fld, M.BooleanField):
                v = v in ('1', 'true', 'yes')
                qs = qs.filter(**{flt: v})
            elif ',' in str(v):   # v1.106.9 (test 11, F2) several values: ?status=posted,part_paid (a dashboard card opens all it counts)
                qs = qs.filter(**{f'{flt}__in': [x for x in str(v).split(',') if x]})
            elif isinstance(fld, (M.ForeignKey, M.IntegerField, M.AutoField)) and not str(v).lstrip('-').isdigit():
                # v1.106.9 (sweep): a link of a row without a value (…&stage=None) – the rows without one; any other word – none
                qs = qs.filter(**{f'{flt}__isnull': True}) if str(v).lower() in ('none', 'null') and fld.null else qs.none()
            else:
                qs = qs.filter(**{flt: v})
    if getattr(r, 'dyn', None):   # v1.67.27 dynamic fields as filters (?x_<code>=value)
        for name, df in dyn_map(r, request).items():
            v = q.get(name)
            if v in (None, ''):
                continue
            key = f'{r.dyn_store}__{df["code"]}'
            if df.get('type') == 'yesno':
                qs = qs.filter(**{key: v in ('1', 'true', 'yes')})
            elif df.get('type') in ('number', 'money'):
                try:
                    qs = qs.filter(**{key: float(v)})
                except ValueError:
                    pass
            else:
                qs = qs.filter(**{key: v})
    if q.get('parent'):
        fk, _, pid = q['parent'].partition(':')
        if fk in [n.name for n in r.model._meta.fields] and pid.isdigit():
            qs = qs.filter(**{fk: pid})
    if str(q.get('branch') or '').isdigit():   # v1.106.9 (F2/F3) a dashboard card of one branch opens that branch's records only
        from .engine import branch_link
        bp = branch_link(r.model)
        if bp:
            qs = qs.filter(**{f'{bp}_id' if bp == 'branch' else f'{bp}__id': int(q['branch'])})
    if q.get('branch_only') == '1':   # v1.106.9 (F4) a card of an administrator's top-bar branches: no record without a branch
        from .engine import branch_link
        bp = branch_link(r.model)
        if bp:
            qs = qs.filter(**{f'{bp}__isnull': False})
    if q.get('overdue') == '1' and 'due_date' in {f.name for f in r.model._meta.fields}:   # v1.106.9 (F2) Overdue invoices card
        from django.utils import timezone as _tz
        qs = qs.filter(due_date__lt=_tz.localdate())
    if q.get('ids'):   # v1.106.16 (QA 12) a dashboard figure worked out in code (below the reorder point …) opens exactly its records
        _ids = [int(x) for x in str(q['ids']).split(',') if x.strip().isdigit()][:1000]
        qs = qs.filter(pk__in=_ids)
    if q.get('late'):   # v1.106.16 (QA 12) a dashboard card of late records opens exactly those: ?late=<date field> (before now / today)
        _flds = {f.name: f for f in r.model._meta.fields}
        from django.utils import timezone as _tz

        def _past(name):
            f = _flds.get(name)
            if f is None or not isinstance(f, (M.DateField, M.DateTimeField)):
                return None
            return Q(**{f'{name}__lt': _tz.now() if isinstance(f, M.DateTimeField) else _tz.localdate()})
        lt = q['late']
        if lt == 'first_contact' and _past('first_contact_due') is not None and 'first_contacted_at' in _flds:
            qs = qs.filter(_past('first_contact_due'), first_contacted_at__isnull=True)
        elif lt == 'ticket' and _past('resolve_due') is not None and _past('response_due') is not None and 'first_response_at' in _flds:
            qs = qs.filter(_past('resolve_due') | (Q(first_response_at__isnull=True) & _past('response_due')))
        elif lt == 'response_due' and _past('response_due') is not None and 'response_received' in _flds:
            qs = qs.filter(_past('response_due'), response_received__isnull=True)
        elif _past(lt) is not None:
            qs = qs.filter(_past(lt))
    if q.get('open') == '1' and hasattr(r.model, 'status'):
        qs = qs.exclude(status__in=('closed', 'cancelled', 'archived', 'lost', 'expired', 'terminated', 'completed', 'rejected', 'paid', 'void'))
    if q.get('review') and hasattr(r.model, 'review_status'):
        qs = qs.filter(review_status=q['review'])
    df = q.get('date_field')   # v1.22.0: dashboard figures open their records for the same period
    if df and df in {f.name for f in r.model._meta.fields}:
        from .engine import safe_date   # v1.106.11 a day that does not exist (?from=2026-02-31) is left out, not a server error
        fld = r.model._meta.get_field(df)
        suffix = '__date' if isinstance(fld, M.DateTimeField) else ''
        if safe_date(q.get('from')):
            qs = qs.filter(**{f'{df}{suffix}__gte': safe_date(q['from'])})
        if safe_date(q.get('to')):
            qs = qs.filter(**{f'{df}{suffix}__lte': safe_date(q['to'])})
    return qs


class RegisterListView(Base):
    @guard
    def get(self, request, kind):
        r = get_reg(self.app, kind, request)
        q = request.query_params
        qs = filtered(r, request)
        limit = max(1, min(1000, int(q.get('limit') or 200)))
        offset = max(0, int(q.get('offset') or 0))
        return Response({'count': qs.count(), 'results': jsonable([ser(r, x, request) for x in _with_links(r, qs)[offset:offset + limit]])})

    @guard
    def post(self, request, kind):
        a = self.app
        r = get_reg(a, kind, request)
        f = In(request)
        allowed = r.can_create(request) and r.create != 'none'
        if not allowed and r.child_of and f.has(r.child_of):
            pf = field_of(r.model, r.child_of)
            p = pf.related_model.objects.filter(pk=f.i(r.child_of)).first()
            pr = next((x for x in a.regs.values() if x.model is pf.related_model), None)
            allowed = bool(p and pr and pr.can_edit(p, request))
        need(allowed, f'You cannot add {r.plural.lower()}.')
        obj = save(r, r.model(), f, request, True)
        return Response(detail(r, r.model.objects.get(pk=obj.pk), request), status=status.HTTP_201_CREATED)


class _PreviewDone(Exception):
    pass


class RegisterPreviewView(Base):
    """v1.106.9 (bulk test gap 26): the record as it would be saved – the item's price, unit and VAT code of an order line – without saving
    it (the same checks and defaults inside a transaction that is rolled back). Picking an item left price, unit and VAT empty until saved."""
    @guard
    def post(self, request, kind):
        a = self.app
        r = get_reg(a, kind, request)
        f = In(request)
        allowed = r.can_create(request) and r.create != 'none'
        if not allowed and r.child_of and f.has(r.child_of):
            pf = field_of(r.model, r.child_of)
            p = pf.related_model.objects.filter(pk=f.i(r.child_of)).first()
            pr = next((x for x in a.regs.values() if x.model is pf.related_model), None)
            allowed = bool(p and pr and pr.can_edit(p, request))
        need(allowed, f'You cannot add {r.plural.lower()}.')
        out = {}
        try:
            with transaction.atomic():
                obj = save(r, r.model(), f, request, True)
                out = detail(r, r.model.objects.get(pk=obj.pk), request)
                raise _PreviewDone()
        except _PreviewDone:
            pass
        except AppError as ex:   # not complete yet: nothing to fill in
            return Response({'preview': False, 'detail': str(getattr(ex, 'message', '') or ex)})
        out = dict(out) if isinstance(out, dict) else {}
        out.pop('id', None)
        out['preview'] = True
        return Response(out)


class RegisterDetailView(Base):
    @guard
    def get(self, request, kind, pk):
        r = get_reg(self.app, kind, request)
        obj = r.scope(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        return Response(detail(r, obj, request))

    @guard
    def patch(self, request, kind, pk):
        r = get_reg(self.app, kind, request)
        obj = r.scope(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        from .engine import need_not_waiting
        need_not_waiting(obj, 'changed')   # v1.107.2 (QA 8/16)
        if not r.can_edit(obj, request):
            raise AppError('This record can no longer be changed here – use its actions.' if r.manages(request) else 'You cannot change this record.', status=403)
        check_stamp(r, obj, request)   # v1.106.16 (QA 2/16) changed in another tab since the form was opened: 409, not saved over
        obj = save(r, obj, In(request), request, False)
        return Response(detail(r, r.model.objects.get(pk=obj.pk), request))

    put = patch

    @guard
    def delete(self, request, kind, pk):
        """Only set-up records that nothing uses yet (pack rows, categories…) may be deleted; documents are cancelled instead."""
        r = get_reg(self.app, kind, request)
        obj = r.scope(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        from .engine import need_not_waiting
        need_not_waiting(obj, 'deleted')   # v1.107.2 (QA 8/16)
        if not getattr(r, 'deletable', False):
            # v1.106.16 (QA 5/16 – deleting a master record used in transactions): say WHY – see _not_deleted()
            n_, msg_, extra_ = _not_deleted(r, obj)
            if n_:
                return Response({'detail': msg_, **extra_}, status=status.HTTP_409_CONFLICT)
            # v1.107.10 (QA 14): Ask ZEO's Undo of a record its own change just created (a lead, an item …) – registers that never
            # delete refused it, so the change could not be undone. Only Ask ZEO's in-process undo call carries this mark, and only a
            # record nothing uses yet; every other delete keeps the rule.
            need(getattr(request, 'askzeo_undo', False), msg_)
        need(r.can_delete(request, obj) or getattr(request, 'askzeo_undo', False), 'You cannot delete these records.')   # v1.107.10 undo of own change
        # v1.67.9 (screens) item 17: the same "in use" answer as every other screen (409, where it is used, Make inactive)
        from DataTools.usage import active_field, usage, used_message
        # v1.105.3 (accounting test): a draft invoice, entry, payment or statement with its own lines was refused as "in use – it is used in
        # document lines" – its own lines go with it (only while it can still be edited; a posted record keeps every check)
        own = ()
        ew = getattr(r, 'edit_when', None)
        if getattr(r, 'children', None) and (ew is None or ew(obj)):
            own = tuple(self.app.regs[ck].model for _l, ck, _fk in r.children if ck in self.app.regs and self.app.regs[ck].model is not r.model)
        n, kinds = usage(obj, own)
        if n:
            return Response({'detail': used_message(obj, n, kinds), 'used': n, 'kinds': kinds, 'active_field': active_field(r.model),
                             'code': 'used'}, status=status.HTTP_409_CONFLICT)
        refused = _depends_refusal(self.app, r, obj)   # v1.107.2 (QA 5/16) the records of the business apps that depend on it
        if refused is not None:
            return refused
        from django.db.models.deletion import ProtectedError
        try:
            obj.delete()
        except ProtectedError as e:
            # v1.73.1 (1.73 screen rules): the same 409 "in use" answer as the check above – what uses it, and the active flag
            # so the list offers "Make inactive" (before: a plain 400 "Switch it off instead")
            from DataTools.usage import used_counts_answer
            counts = {}
            for o in list(getattr(e, 'protected_objects', None) or []):
                k = str(o._meta.verbose_name_plural)
                counts[k] = counts.get(k, 0) + 1
            ans = used_counts_answer(str(obj), counts or {str(r.model._meta.verbose_name_plural): 0}, bool(active_field(r.model)))
            ans.data['active_field'] = active_field(r.model)
            return ans
        self.app.event(r.kind, pk, f'Deleted by {user_name(request.user)}', request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


def created_ref(res):
    for a in REGISTRY.values():
        for r in a.regs.values():
            if r.model is res.__class__:
                return {'app': a.slug, 'kind': r.kind, 'id': res.pk, 'number': getattr(res, 'number', '')}
    return None


def as_download(res, request):
    """v1.101.3 an action answering with a file (a PDF preview, Print as…, Print proposal): the screen's action dialog asks for JSON,
    so the file goes back in the record's answer as result.download {name, mime, data (base64)} – the screen saves / opens it.
    A caller asking for the file itself (no JSON in Accept, e.g. a script) gets the plain file as before."""
    import base64
    import re as _re
    accept = request.META.get('HTTP_ACCEPT', '') or ''
    mime = (res.get('Content-Type') or '').split(';')[0].strip()
    if 'application/json' not in accept or mime in ('application/json', 'text/html', '') or getattr(res, 'streaming', False):
        return None
    cd = res.get('Content-Disposition') or ''
    if '=?' in cd:   # Django MIME-encodes a header with a name that is not plain ASCII
        from email.header import decode_header
        cd = ''.join(t.decode(c or 'utf-8', 'replace') if isinstance(t, bytes) else t for t, c in decode_header(cd))
    m = _re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd)
    from urllib.parse import unquote
    name = unquote(m.group(1)) if m else ('document.pdf' if mime == 'application/pdf' else 'download')
    return {'name': name, 'mime': mime, 'data': base64.b64encode(res.content).decode('ascii')}


class RegisterActionView(Base):
    @guard
    def post(self, request, kind, pk, action):
        r = get_reg(self.app, kind, request)
        obj = r.scope(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        a = next((x for x in r.actions if x.name == action), None)
        if a is None or getattr(a, 'many', False) or not a.offered(request):   # v1.82.0 a group action runs from the list (bulk)
            raise Http404
        if a.name not in SAFE_WHILE_WAITING:
            need_not_waiting(obj, f'moved on ("{a.label}")')   # v1.107.2 (QA 8/16) say why, not "not possible now"
        from .engine import priced_doc_refused
        if priced_doc_refused(r, a, obj, request):   # v1.107.15 the printed / sent document with the prices hidden from the user
            raise AppError('You cannot print this document.', status=403)
        if not action_ok(r, a, obj, request):
            if not (r.manages(request) or r.can_create(request) or r.can_edit(obj, request)):   # v1.56.1 a viewer: refused as a right, not a state
                raise AppError(f'You can only view {r.plural.lower()}.', status=403)
            from .engine import refused_for_rights
            if refused_for_rights(a, obj, request):   # v1.106.9 gap 37
                raise AppError(f'You have no right to "{a.label}" – ask a user whose role includes it (Settings › Assign permissions).', status=403)
            raise AppError(f'"{a.label}" is not possible now.', status=400)
        f = In(request)
        for n, l, t, req in a.fields:
            if req and t not in ('bool', 'file', 'files') and f.d.get(n) in (None, ''):
                raise AppError(f'{l} is required.', n)
        if getattr(a, 'long', False) and not request.META.get('HTTP_X_ZEO_JOB') and not request.FILES:
            # v1.107.2 (QA 10/16) a long action in the background – checked above (rights, state, required fields) before it is handed over
            from DataTools.request_jobs import post_in_background
            bg = post_in_background(request, f'{a.label} – {obj}'[:80])
            if bg is not None:
                return bg
        with transaction.atomic():
            # v1.106.13 (QA 5/16 – two users at once): the record is locked and read again, and the action checked again on it.
            # Two users pressing Post on the same draft at the same instant both passed the check above (made before either had
            # posted): the delivery was posted twice – two stock movements. Now the second waits for the first and is refused.
            obj = locked_again(r, obj, a, request)
            res = a.run(obj, request, f)
        if isinstance(res, HttpResponse):
            dl = as_download(res, request)
            if dl is None:
                return res
            body = detail(r, r.model.objects.get(pk=obj.pk), request)
            body['result'] = {'message': f'{a.label}: {dl["name"]} is ready (downloaded).', 'download': dl}
            return Response(body)
        body = detail(r, r.model.objects.get(pk=obj.pk), request)
        if isinstance(res, dict):
            body['result'] = jsonable(res)
            if res.get('tables'):   # v1.83.1 an action may show tables of its own on the record (a posting preview)
                body['tables'] = list(body.get('tables') or []) + list(body['result']['tables'])
        elif res is not None and hasattr(res, '_meta') and (res.__class__ is not obj.__class__ or res.pk != obj.pk):
            body['created'] = created_ref(res)
        return Response(body)


class RegisterFileView(Base):
    @guard
    def post(self, request, kind, pk):
        a = self.app
        r = get_reg(a, kind, request)
        obj = r.scope(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        need(r.manages(request) or r.is_own(obj, request) or r.can_edit(obj, request), 'You cannot attach files here.')
        f = In(request)
        xs = f.filelist()
        if not xs:
            raise AppError('Choose a file.', 'files')
        for x in xs:
            # v1.107.2 (N15): the same limit per kind of file as the upload check of the server (PDF 30 MB, images 15 MB …) – a 25 MB
            # PDF read "larger than 20 MB" here and a 35 MB one "larger than 30 MB" there
            try:
                from zeo.uploadguard import FAMILY, limit_mb
                _ext = (x.name or '').rsplit('.', 1)[-1].lower() if '.' in (x.name or '') else ''
                _lim = limit_mb(FAMILY.get(_ext, 'pdf'))
            except Exception:   # noqa: BLE001
                _lim = 30
            if (x.size or 0) > _lim * 1024 * 1024:
                raise AppError(f'{x.name} is larger than {_lim} MB.', 'files')
            a.file_model.objects.create(model=r.kind, object_id=obj.pk, file=x, name=x.name[:255], size=x.size or 0, note=f.s('note')[:255],
                                        portal=f.b('portal'), uploaded_by=request.user)
        a.event(r.kind, obj.pk, f'{len(xs)} file(s) added: ' + ', '.join(x.name for x in xs), request.user)
        return Response(detail(r, obj, request), status=status.HTTP_201_CREATED)


class FileView(Base):
    @guard
    def get(self, request, pk):
        a = self.app
        x = a.file_model.objects.filter(pk=pk).first()
        if x is None:
            raise Http404
        r = a.regs.get(x.model)
        need(r is not None and r.can_open(request) and r.scope(request).filter(pk=x.object_id).exists(), 'You cannot open this file.')
        try:
            fh = x.file.open('rb')
        except (FileNotFoundError, OSError):   # v1.107.10 (QA 6/16) the file is gone from the disk: 404, not a server error
            raise Http404
        return FileResponse(fh, as_attachment=True, filename=x.name)


class OptionsView(Base):
    @guard
    def get(self, request, name):
        q = request.query_params
        ids = [int(x) for x in (q.get('ids') or '').split(',') if x.strip().isdigit()]
        limit = qlimit(q.get('limit'), 500, 2000)   # v1.107.19
        if name.startswith('link:'):
            return Response(link_options(name[5:], q.get('q') or '', ids or None, limit, request))
        if name == 'branches':   # v1.22.0: the user's branches
            from OrganisationManager.models import brnch_mstr
            from .engine import branch_ids
            qs = brnch_mstr.objects.all().order_by('branch_name')
            b = branch_ids(request)
            if b is not None:
                qs = qs.filter(pk__in=b)
            if ids:
                qs = brnch_mstr.objects.filter(pk__in=ids)
            return Response([{'id': x.pk, 'label': x.branch_name} for x in qs[:limit]])
        if name == 'employees':
            from EmpManagement.models import emp_master
            from .engine import emp_name
            qs = emp_master.objects.filter(is_active=True) if hasattr(emp_master, 'is_active') else emp_master.objects.all()
            from .engine import branch_ids
            b = branch_ids(request)
            if b is not None:   # v1.22.0: employees of the user's branches
                qs = qs.filter(emp_branch_id__in=b)
            if ids:
                qs = emp_master.objects.filter(pk__in=ids)
            elif q.get('q'):
                qs = qs.filter(Q(emp_first_name__icontains=q['q']) | Q(emp_last_name__icontains=q['q']) | Q(emp_code__icontains=q['q']))
            return Response([{'id': e.pk, 'label': f'{emp_name(e)} ({e.emp_code})'} for e in qs.order_by('emp_first_name', 'pk')[:limit]])
        if name == 'users':
            from tenant_users.tenants.models import UserTenantPermissions
            xs = [u.profile for u in _company_perms().select_related('profile') if u.profile and u.profile.is_active]
            if ids:
                xs = [u for u in xs if u.pk in ids]
            return Response([{'id': u.pk, 'label': user_name(u)} for u in xs[:limit]])
        if name not in self.app.options:
            # v1.93.1: a link to a record of a register without its own option list (hierarchy line parent, the cheque book of a
            # payment, the facility of a loan …) asked for options/<register>/ and got "not found" – the picker stayed empty.
            # The register's own records (what the user may see) are offered then.
            r = self.app.regs.get(name)
            if r is None or not r.can_open(request):
                raise Http404
            qs, lbl, search = r.scope(request), (lambda x: str(x)), tuple(r.search or ())
            qs = _only_active(qs, q)
            if q.get('parent'):
                fk, _, pid = q['parent'].partition(':')
                if pid.isdigit() and fk in {f.name for f in qs.model._meta.fields}:
                    qs = qs.filter(**{fk: pid})
            if q.get('q') and search:
                cond = Q()
                for s_ in search:
                    cond |= Q(**{s_ + '__icontains': q['q']})
                qs = qs.filter(cond)
            if ids:
                qs = qs.filter(pk__in=ids)
            return Response([{'id': x.pk, 'label': lbl(x)} for x in qs[:limit]])
        qs_fn, lbl, search = self.app.options[name]
        from .engine import in_branches
        qs = _only_active(in_branches(qs_fn(), request), q)   # v1.22.0; v1.106.16 active records only
        if q.get('parent'):   # e.g. quotes of one work order: parent=work_order:12
            fk, _, pid = q['parent'].partition(':')
            if pid.isdigit() and fk in {f.name for f in qs.model._meta.fields}:
                qs = qs.filter(**{fk: pid})
        if q.get('q'):
            cond = Q()
            for s_ in search:
                cond |= Q(**{s_ + '__icontains': q['q']})
            qs = qs.filter(cond)
        if ids:
            qs = qs.model.objects.filter(pk__in=ids)
        return Response([{'id': x.pk, 'label': lbl(x)} for x in qs[:limit]])


def _only_active(qs, q):
    """v1.106.16 (QA 2/16) a drop-down offers active records only: Inventory offered inactive item categories and locations. The
    values a form already holds are still named (?ids=…, read directly); ?all=1 lists every record (e.g. a filter of old records)."""
    if str(q.get('all') or '') in ('1', 'true'):
        return qs
    try:
        names = {f.name for f in qs.model._meta.fields}
        if 'is_active' in names:
            return qs.filter(is_active=True)
    except Exception:   # noqa: BLE001
        pass
    return qs


class RegisterExportView(Base):
    """Excel export of what the user can see (same filters as the list). v1.79.3 every row (before: the first 20,000, without saying so):
    a long list is written in the background (the screen downloads the file when it is ready; a notice downloads it later), in sheets
    of a million rows (the Excel limit), the linked records read with the list."""
    INLINE = 5000

    @guard
    def get(self, request, kind):
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.styles import Font, PatternFill
        from DataTools import import_jobs as IJ
        r = get_reg(self.app, kind, request)
        qs = filtered(r, request)
        n = qs.count()
        if n > self.INLINE:
            # v1.106.17 (QA 10/16): waits 3 s (was 15) – a longer export goes to the background at once instead of holding one of the
            # server's web workers; the screen downloads the file when it is ready, as before
            from DataTools.request_jobs import get_in_background
            bg = get_in_background(request, str(r.plural), wait=0 if n > 50000 else 3, page=f'{self.app.page}r/{r.kind}',
                                   detail='The list is long – the Excel file is written in the background.')
            if bg is not None:
                return bg
        IJ.set_total(n)
        from .engine import fa_sets as _fas
        _fh = _fas(r, request)[0]   # v1.105.2 Settings › Field access: a hidden field is not exported
        cols = [fmeta(r, c) for c in tuple(dict.fromkeys(r.cols + getattr(r, 'export_extra', ()))) if not r.link_off(c) and c not in _fh]
        dm = dyn_map(r, request)   # v1.67.27: every dynamic field of the register in the export
        cols += [dyn_meta(x) for x in dm.values()]
        fks = []
        for c in cols:
            try:
                f = r.model._meta.get_field(c['name'])
            except Exception:   # noqa: BLE001
                continue
            if getattr(f, 'many_to_one', False) or getattr(f, 'one_to_one', False):
                fks.append(c['name'])
        # v1.107.2 (N17): the lines of a document (journal lines, invoice lines …) carry their document's number and date – 20,500
        # exported journal lines could not be traced back to their entries
        pcols = []
        pk_ = getattr(r, 'child_of', None)
        if pk_ and pk_ not in [c['name'] for c in cols]:
            try:
                pm = r.model._meta.get_field(pk_).related_model
                pnames = {f.name for f in pm._meta.fields}
                pv = str(pm._meta.verbose_name).capitalize()
                pcols.append((pv, lambda o, k=pk_: str(getattr(o, k, '') or '')))
                if 'date' in pnames:
                    pcols.append((f'{pv} date', lambda o, k=pk_: getattr(getattr(o, k, None), 'date', None)))
                qs = qs.select_related(pk_)
            except Exception:   # noqa: BLE001
                pcols = []
        if fks:
            qs = qs.select_related(*fks)
        if str(request.query_params.get('file') or '').lower() == 'csv':   # ?file=csv (?format= is taken by the API's own format choice)
            # v1.107.2 (N5, N17): every row as CSV for other systems – plain numbers (no thousands separators), dates as YYYY-MM-DD;
            # the browser's CSV had only the 1,000 rows loaded and wrote "3,423.25"
            import csv as _csv
            from io import StringIO
            sio = StringIO()
            w = _csv.writer(sio)
            w.writerow([lb for lb, _ in pcols] + [_xl_label(c['label']) for c in cols])
            for x in qs.iterator(chunk_size=2000):
                row = ser(r, x, request, [c['name'] for c in cols])
                out = []
                for c in cols:
                    v = row.get(c['name'])
                    if isinstance(v, list):
                        v = row.get(c['name'] + '_label', '')
                    elif c['name'] in dm and dm[c['name']].get('type') == 'yesno':
                        v = dyn_show(dm[c['name']], v)
                    elif str(c.get('type') or '') not in ('date', 'datetime', 'int', 'decimal', 'money', 'number'):
                        v = row.get(c['name'] + '_label', v)
                    out.append('' if v is None else v)
                w.writerow([('' if fn(x) is None else (fn(x).isoformat() if hasattr(fn(x), 'isoformat') else fn(x))) for _, fn in pcols] + out)
                IJ.row_done(True)
            resp = HttpResponse(('\ufeff' + sio.getvalue()).encode('utf-8'), content_type='text/csv; charset=utf-8')
            resp['Content-Disposition'] = f'attachment; filename="{self.app.slug}-{r.kind}.csv"'
            return resp
        wb = Workbook(write_only=True)
        head_font, head_fill = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='334155')

        def sheet(no):
            title = re.sub(r'[\[\]:*?/\\]+', '-', str(r.plural)).strip(" '-")[:26] or 'Sheet'   # v1.101.0 Excel refuses [ ] : * ? / \\ in a sheet name
            ws = wb.create_sheet(title + (f' {no}' if no > 1 else ''))
            for i, c in enumerate(cols, 1):
                ws.column_dimensions[_col_letter(i)].width = max(12, min(40, len(c['label']) + 4))
            hd = []
            for lb, _ in pcols:
                x = WriteOnlyCell(ws, value=lb)
                x.font, x.fill = head_font, head_fill
                hd.append(x)
            for c in cols:
                x = WriteOnlyCell(ws, value=_xl_label(c['label']))   # v1.107.2 (G23) "Vat" → "VAT"
                x.font, x.fill = head_font, head_fill
                hd.append(x)
            ws.append(hd)
            return ws
        ws, k, no = sheet(1), 0, 1
        # v1.107.2 (QA 10/16) one object per linked record for the whole export: a register's name shows its store, read again for
        # each of 128,000 receipts (128,000 queries, the export ran on for minutes after the user left); now once per register
        memo = {}
        for x in qs.iterator(chunk_size=2000):
            if k and k % 1_000_000 == 0:   # an Excel sheet holds 1,048,576 rows
                no += 1
                ws = sheet(no)
            for fk in fks:
                o = getattr(x, fk, None)
                if o is not None and getattr(o, 'pk', None) is not None:
                    key = (fk, o.pk)
                    if key in memo:
                        setattr(x, fk, memo[key])
                    elif len(memo) < 50000:
                        memo[key] = o
            row = ser(r, x, request, [c['name'] for c in cols])
            vals = [(dyn_show(dm[c['name']], row.get(c['name'])) if c['name'] in dm and dm[c['name']].get('type') in ('yesno', 'date') else
                     row.get(c['name'] + '_label', row.get(c['name']))) if not isinstance(row.get(c['name']), list)
                    else row.get(c['name'] + '_label', '') for c in cols]
            pv = []
            for _lb, fn in pcols:
                v = fn(x)
                if hasattr(v, 'isoformat') and not isinstance(v, str):
                    cell = WriteOnlyCell(ws, value=v)
                    cell.number_format = 'dd/mm/yyyy'
                    v = cell
                pv.append(v)
            ws.append(pv + [_xl_cell(ws, c, v, WriteOnlyCell) for c, v in zip(cols, vals)])   # v1.107.2 (G16) dates as Excel dates
            k += 1
            IJ.row_done(True)
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        resp = HttpResponse(buf.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="{self.app.slug}-{r.kind}.xlsx"'
        return resp


_XL_WORDS = {'Vat': 'VAT', 'vat': 'VAT', 'Trn': 'TRN', 'trn': 'TRN', 'Wps': 'WPS', 'Iban': 'IBAN', 'Lpo': 'LPO', 'Grn': 'GRN', 'Uom': 'UoM'}


def _xl_label(label):
    """v1.107.2 (G23): the column title as people write it – "Vat" was written for VAT"""
    return ' '.join(_XL_WORDS.get(w, w) for w in str(label or '').split(' '))


def _xl_cell(ws, c, v, cell_cls):
    """v1.107.2 (G16): a date column is written as an Excel date (it sorts and filters as a date); text stays text"""
    t = str(c.get('type') or '')
    if t in ('date', 'datetime') and isinstance(v, str) and len(v) >= 10:
        from datetime import date as _d, datetime as _dt
        try:
            if t == 'datetime' and len(v) > 10:
                val = _dt.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=None)
                fmt = 'dd/mm/yyyy hh:mm'
            else:
                val, fmt = _d.fromisoformat(v[:10]), 'dd/mm/yyyy'
        except ValueError:
            return v
        x = cell_cls(ws, value=val)
        x.number_format = fmt
        return x
    return v


def _col_letter(i):
    from openpyxl.utils import get_column_letter
    return get_column_letter(i)


def _company_perms():   # v1.22.0: only the users of the open company (see AccessControl.access.company_perms)
    from AccessControl.access import company_perms
    return company_perms()


# ------------------------------------------------------------------ v1.45.0 Duplicate and mass actions
class _Data:
    """A request-like holder for In(): the values of a record as the form would send them."""
    def __init__(self, d):
        from django.utils.datastructures import MultiValueDict
        self.data, self.FILES = d, MultiValueDict()


def form_values(r, obj):
    import datetime as _dt
    from decimal import Decimal as _D
    out = {}
    for n in r.form:
        fld = field_of(r.model, n)
        if isinstance(fld, M.ManyToManyField):
            out[n] = list(getattr(obj, n).values_list('pk', flat=True))
            continue
        v = getattr(obj, fld.attname)
        if isinstance(v, (_dt.date, _dt.datetime)):
            v = v.isoformat()
        elif isinstance(v, _D):
            v = str(v)
        elif hasattr(v, 'name') and isinstance(fld, M.FileField):
            continue
        out[n] = v
    if getattr(r, 'dyn', None):   # v1.67.27 the dynamic fields are copied too
        for k, v in dyn_raw(r, obj).items():
            out[DYN + k] = v
    return out


def _optional(r, name):
    try:
        f = field_of(r.model, name)
        return bool(getattr(f, 'blank', False) or getattr(f, 'null', False))
    except Exception:   # noqa: BLE001
        return False


COPY_MARK = '-COPY'


def copy_text_ok(fld):
    """v1.107.2 (QA 1) a text value that can carry "-COPY": no list of choices (an "accessory" kind became "cessory-COPY", refused as
    not a valid kind) and room for at least 3 characters of its own value and the mark (a currency code of 3 became "OPY": a
    currency nobody knows, made by Duplicate)."""
    return isinstance(fld, (M.CharField, M.SlugField)) and not getattr(fld, 'choices', None) and (fld.max_length or 50) >= len(COPY_MARK) + 3


def copy_text(base, fld, i=1):
    """The value of a copy: the start of the old value, cut so that "-COPY" (-COPY2 …) fits – never the end of it."""
    mark = COPY_MARK + ('' if i == 1 else str(i))
    return str(base)[:(fld.max_length or 50) - len(mark)] + mark


def dup_possible(r):
    """v1.106.9 (sweep) a copy can be saved only when what makes the record unique can change by itself: an item's unit, a lot, the cost
    category of an item, a rate of the day … are unique by their item / unit / date – Duplicate always ended in "already exists" (or
    "a required value is missing"), so it is not offered there"""
    try:
        from django.db.models import UniqueConstraint
        fs = {f.name: f for f in r.model._meta.concrete_fields}
        for f in fs.values():
            if f.unique and not f.primary_key and f.name != 'number' and not isinstance(f, (M.CharField, M.SlugField)) and f.name in r.form:
                return False
            # v1.107.2 (QA 1) a unique code too short for "-COPY" (a currency's ISO code): no copy, + New with its own code
            if f.unique and not f.primary_key and f.name != 'number' and isinstance(f, (M.CharField, M.SlugField)) and not copy_text_ok(f) \
                    and f.name in r.form and not f.blank:
                return False
        sets = [tuple(x) for x in (r.model._meta.unique_together or ())]
        sets += [tuple(c.fields) for c in r.model._meta.constraints if isinstance(c, UniqueConstraint) and c.fields and c.condition is None]
        for st in sets:
            if st and all(n in fs for n in st) and not any(copy_text_ok(fs[n]) for n in st):   # v1.107.2 a text part that can take "-COPY"
                return False
    except Exception:   # noqa: BLE001
        return True
    return True


def copy_values(r, obj):
    """The values of a copy: unique codes get -COPY (-COPY2…), the title gets "(copy)"; numbers and statuses start again."""
    d = form_values(r, obj)
    for n in ('partner', 'item', 'model_item'):   # links to the shared masters: the copy gets its own (or the user picks one)
        # v1.106.13 (QA 2/16) only when the link is the record's own master (one to one): a copied invoice, sales order or reward
        # lost its customer / item and Duplicate always ended in "Partner is required"
        if n in d and n != getattr(r, 'child_of', None) and getattr(field_of(r.model, n), 'unique', False):
            d.pop(n)
    for n in ('supplier_ref', 'barcode', 'rfid_tag'):   # v1.106.13 (QA 2/16) the supplier's own bill number belongs to one bill – a copied bill said "already entered"; an asset's barcode to one asset
        if n in d:
            d[n] = ''
    for n in list(d):
        if n.startswith(DYN):   # v1.67.27 dynamic field: copied as it is
            continue
        fld = field_of(r.model, n)
        if n == 'number' and r.number:
            d.pop(n)
            continue
        if getattr(fld, 'unique', False) and isinstance(fld, (M.CharField, M.SlugField)) and d[n]:
            if not copy_text_ok(fld):   # v1.107.2 (QA 1) no room for "-COPY" (dup_possible refuses it when it is required)
                d[n] = None if fld.null else ''
                continue
            base, i = str(d[n]), 1
            while True:
                cand = copy_text(base, fld, i)   # v1.107.2 the start of the code kept (was its end: "AED-COPY" → "OPY")
                if not r.model._default_manager.filter(**{n: cand}).exists():
                    d[n] = cand
                    break
                i += 1
        elif getattr(fld, 'unique', False):
            d.pop(n)
    try:   # v1.106.9 (sweep) unique together (item + lot + serial, period + code …): its text part gets -COPY, so the copy can be saved
        from django.db.models import UniqueConstraint
        sets = [tuple(x) for x in (r.model._meta.unique_together or ())]
        sets += [tuple(c.fields) for c in r.model._meta.constraints if isinstance(c, UniqueConstraint) and c.fields and c.condition is None]
        for st in sets:
            # v1.107.2 (QA 1) a text part without choices and with room for the mark ("accessory" → "cessory-COPY" was refused)
            txt = next((n for n in st if n in d and d[n] and copy_text_ok(field_of(r.model, n))), None)
            if txt and not str(d[txt]).endswith(COPY_MARK):
                d[txt] = copy_text(d[txt], field_of(r.model, txt))
    except Exception:   # noqa: BLE001
        pass
    t = r.title if isinstance(r.title, str) else None
    if t and t in d and isinstance(d[t], str) and not getattr(field_of(r.model, t), 'unique', False) \
            and not getattr(field_of(r.model, t), 'choices', None):   # v1.106.13 a title that is a choice ("checkin") stays a valid choice
        d[t] = (d[t] + ' (copy)')[:getattr(field_of(r.model, t), 'max_length', None) or 255]
    return d


class RegisterDuplicateView(Base):
    """POST: a copy of the record with a new number (Odoo: Duplicate). Files, history and workflow state are not copied."""
    @guard
    def post(self, request, kind, pk):
        r = get_reg(self.app, kind, request)
        obj = r.scope(request).filter(pk=pk).first()
        if obj is None:
            raise Http404
        need(r.can_create(request) and r.create != 'none' and not r.child_of, f'You cannot add {r.plural.lower()}.')
        need(dup_possible(r), f'A copy of this record would be the same {r.label.lower()} – use + New instead.')   # v1.106.9 (sweep)
        d = copy_values(r, obj)
        try:   # the user asked for a copy: the "same e-mail / phone / code" warnings do not stop it (the possible duplicate is still listed)
            request.data['force_duplicate'] = True
        except Exception:
            pass
        # v1.106.13 (QA 2/16) a value that must be unique per record but is not a database key (an asset's barcode, RFID tag, serial
        # number …) made every copy fail: such a field – when it is not required – is left empty on the copy and the copy is saved
        for _try in range(6):
            try:
                with transaction.atomic():
                    new = save(r, r.model(), In(_Data(d)), request, True)
                break
            except AppError as e_:
                f_ = getattr(e_, 'field', None)
                if _try == 5 or not f_ or f_ not in d or d[f_] in (None, '', []) or not _optional(r, f_):
                    raise
                d[f_] = None if getattr(field_of(r.model, f_), 'null', False) else ''
        # v1.107.2 (test finding 6a): the lines of a document kept in a child register (a journal entry's lines) are copied too –
        # Duplicate gave an empty entry. A register lists them as dup_children = ((child kind, link field), …).
        with transaction.atomic():
            # v1.107.10 (manual test): Duplicate of an invoice / bill (and any document whose lines are its "Lines" or "Items" child)
            # copied the header with no lines – registers without their own dup_children take those children; allocations, returns
            # and credit notes are never copied
            dc = getattr(r, 'dup_children', None)
            if dc is None:
                dc = tuple((c[1], c[2]) for c in (getattr(r, 'children', ()) or ()) if len(c) >= 3 and c[0] in ('Lines', 'Items'))
            for ck, fk in dc:
                cr = self.app.regs.get(ck)
                if cr is None:
                    continue
                for c in cr.model._default_manager.filter(**{fk: obj}).order_by('pk'):
                    cd = copy_values(cr, c)
                    cd[fk] = new.pk
                    save(cr, cr.model(), In(_Data(cd)), request, True)
        self.app.event(r.kind, new.pk, f'Duplicated from {getattr(obj, "number", "") or obj.pk} by {user_name(request.user)}', request.user)
        return Response(detail(r, r.model.objects.get(pk=new.pk), request), status=status.HTTP_201_CREATED)


class RegisterBulkView(Base):
    """POST {ids, action: 'do:<workflow action>' | 'set' | 'delete', field, value, + the action's fields} – the selected rows of a list.
    Every row goes through the same checks as one by one; the answer says which rows were done and why the others were not."""
    @guard
    def post(self, request, kind):
        r = get_reg(self.app, kind, request)
        d = dict(request.data)
        ids = [int(i) for i in (d.get('ids') or []) if str(i).isdigit()][:500]
        need(ids, 'Select rows first.')
        act = str(d.get('action') or '')
        done, failed = [], []
        objs = {o.pk: o for o in r.scope(request).filter(pk__in=ids)}
        a = None
        if act.startswith('do:'):
            a = next((x for x in r.actions if x.name == act[3:]), None)
            need(a is not None and a.offered(request), 'Unknown action.')
            for n, l, t, req in a.fields:
                if req and t not in ('bool', 'file', 'files') and d.get(n) in (None, ''):
                    raise AppError(f'{l} is required.', n)
            if getattr(a, 'many', False):   # v1.82.0 one run with all the selected rows (merge, deliver together, one invoice)
                for i in ids:
                    obj = objs.get(i)
                    if obj is None:
                        failed.append({'id': i, 'error': 'Not found or not yours.'})
                    elif not action_ok(r, a, obj, request):
                        failed.append({'id': i, 'error': f'"{a.label}" is not possible for this record now.'})
                if failed:
                    return Response({'done': [], 'failed': failed, 'message': 'Nothing was done – take these rows out of the selection.'})
                with transaction.atomic():
                    # v1.106.13 two users at once: the records are locked (in id order) and checked again
                    fresh = {o.pk: o for o in r.model.objects.select_for_update().filter(pk__in=ids).order_by('pk')}
                    gone = [i for i in ids if i not in fresh or not action_ok(r, a, fresh[i], request)]
                    if gone:
                        raise AppError(f'"{a.label}" is not possible any more for {len(gone)} of the selected records – someone else changed them. '
                                       f'Refresh the list.', status=409)
                    res = a.run([fresh[i] for i in ids], request, In(_Data(d)))
                res = res if isinstance(res, dict) else {}
                return Response({'done': ids, 'failed': [], **jsonable(res)})
        elif act == 'set':
            fld_name = str(d.get('field') or '')
            need(fld_name in r.form or fld_name in dyn_map(r, request), 'Choose a field of the form.')   # v1.67.27 dynamic fields too
        elif act != 'delete':
            raise AppError('Unknown action.')
        for i in ids:
            obj = objs.get(i)
            if obj is None:
                failed.append({'id': i, 'error': 'Not found or not yours.'})
                continue
            try:
                with transaction.atomic():
                    if a is None or a.name not in SAFE_WHILE_WAITING:
                        need_not_waiting(obj, 'changed')   # v1.107.2 (QA 8/16) the selected rows too
                    if a is not None:
                        if not action_ok(r, a, obj, request):
                            raise AppError(f'"{a.label}" is not possible for this record now.')
                        obj = locked_again(r, obj, a, request)   # v1.106.13 two users at once
                        a.run(obj, request, In(_Data(d)))
                    elif act == 'set':
                        if not r.can_edit(obj, request):
                            raise AppError('This record cannot be changed.')
                        save(r, obj, In(_Data({fld_name: d.get('value')})), request, False)
                    else:
                        if not getattr(r, 'deletable', False):   # v1.106.16 the same reason as one by one
                            raise AppError(_not_deleted(r, obj)[1], status=409)
                        if not r.can_delete(request, obj):
                            raise AppError('You cannot delete these records.')
                        from DataTools.usage import usage, used_message   # v1.67.9 (screens) item 17
                        n_, k_ = usage(obj)
                        if n_:
                            raise AppError(used_message(obj, n_, k_))
                        refused = _depends_refusal(self.app, r, obj)   # v1.107.2 the same rule as one by one
                        if refused is not None:
                            raise AppError(refused.data.get('detail') or 'In use – cannot be deleted.', status=409)
                        from django.db.models.deletion import ProtectedError
                        try:
                            obj.delete()
                        except ProtectedError:
                            raise AppError('In use – cannot be deleted.')
                        self.app.event(r.kind, i, f'Deleted by {user_name(request.user)} (mass action)', request.user)
                done.append(i)
            except AppError as e:
                failed.append({'id': i, 'error': e.message})
            except Exception as e:   # noqa: BLE001 – one row never stops the others
                failed.append({'id': i, 'error': str(e)[:200]})
        return Response({'done': done, 'failed': failed})


def _plural(word):
    """v1.106.16 'signatorys' → 'signatories' (Django's default plural of a model name)."""
    w = str(word)
    return w[:-2] + 'ies' if len(w) > 3 and w.endswith('ys') and w[-3] not in 'aeiou' else w


def _not_deleted(r, obj):
    """v1.106.16 (QA 5/16 – deleting a master record used in transactions): why a record of a register that never deletes
    stays. Returns (times used, message, extra answer fields): a customer, item, account or warehouse used in transactions gets
    "in use – it is used in … (n)" (409), one nothing uses is told to be made inactive (before: one generic "cancel or archive it
    instead" for everything, without the reason)."""
    from DataTools.usage import active_field as _af, usage_counts as _uc, used_counts_answer as _answer
    counts = {}
    try:
        counts = {_plural(k): v for k, v in dict(_uc(obj)).items()}
    except Exception:   # noqa: BLE001
        pass
    for rel in obj._meta.related_objects:   # the transactions of the business apps (journal lines, orders, stock moves …)
        rm = rel.related_model
        if rel.field is None or rm is type(obj) or rm._meta.auto_created:
            continue
        try:
            c = rm._base_manager.filter(**{rel.field.name: obj}).count()
        except Exception:   # noqa: BLE001
            continue
        if c:
            k = _plural(rm._meta.verbose_name_plural)
            counts[k] = max(counts.get(k, 0), c)
    af = _af(r.model)
    st = next((f for f in r.model._meta.concrete_fields if f.name == 'status'), None)
    blocks = bool(st and {c for c, _ in (st.choices or ())} & {'blocked', 'inactive', 'archived'})
    if counts:
        ans = _answer(str(obj), counts, bool(af) or blocks)
        data = dict(ans.data)
        data['active_field'] = af
        return sum(counts.values()), data.pop('detail'), data
    what = str(r.model._meta.verbose_name_plural or 'These records')
    what = _plural(what[:1].upper() + what[1:])
    if af or blocks:
        return 0, (f'{what} are not deleted – make “{obj}” inactive{" (Blocked)" if blocks and not af else ""} instead '
                   f'(it stays in the history).'), {}
    return 0, 'This record cannot be deleted – cancel or archive it instead.', {}


def _own_models(app, r, obj):
    """The models that are the record's own parts (its lines and child registers): they go with it while it can still be edited."""
    ew = getattr(r, 'edit_when', None)
    if ew is not None and not ew(obj):
        return ()
    own = set()
    for _l, ck, _fk in (getattr(r, 'children', None) or ()):
        if ck in app.regs and app.regs[ck].model is not r.model:
            own.add(app.regs[ck].model)
    for ck, cr in app.regs.items():
        if getattr(cr, 'child_of', None) == r.kind and cr.model is not r.model:
            own.add(cr.model)
    return tuple(own)


def _depends_refusal(app, r, obj):
    """v1.107.2 (QA 5/16 – deleting is refused where records depend on it). A record that can no longer be edited (posted, released,
    in progress) is not deleted – it is cancelled / closed; and a record other records point to – a production order with its
    stock movements and time logs, a floor with its units, a salesperson on orders, a checklist on inspections, a purchase request
    an RFQ came from – is not deleted either. Before, only the HR "transactions" were looked at: those deletes went through and took
    the movements with them (CASCADE) or silently emptied the link on the orders (SET_NULL). Returns the 409 answer, or None."""
    from DataTools.usage import active_field as _af, used_counts_answer as _answer
    ew = getattr(r, 'edit_when', None)
    if ew is not None and not ew(obj):
        st = getattr(obj, 'get_status_display', None)
        return Response({'detail': f'“{obj}” is {st().lower() if callable(st) else "no longer a draft"} – it cannot be deleted. Cancel or close it '
                                   'instead (it stays in the history).', 'code': 'not_draft'}, status=status.HTTP_409_CONFLICT)
    own = set(_own_models(app, r, obj))
    regs_of = {cr.model: cr for cr in app.regs.values()}
    from django.db.models import CASCADE
    counts = {}
    for rel in obj._meta.related_objects:
        rm = rel.related_model
        if rel.field is None or rm is type(obj) or rm._meta.auto_created:
            continue
        try:
            qs = rm._base_manager.filter(**{rel.field.name: obj})
        except Exception:   # noqa: BLE001
            continue
        if rm in own and rel.on_delete is CASCADE:
            # its own parts go with it – unless a part has moved on itself (a funding draw made, a line posted)
            cr = regs_of.get(rm)
            cew = getattr(cr, 'edit_when', None) if cr is not None else None
            if cew is None:
                continue
            c = sum(1 for x in qs[:500] if not cew(x))
        else:
            # a record shown under it but not part of it (the units of a floor: SET_NULL) still depends on it
            try:
                c = qs.count()
            except Exception:   # noqa: BLE001
                continue
        if c:
            k = _plural(rm._meta.verbose_name_plural)
            counts[k] = counts.get(k, 0) + c
    if not counts:
        return None
    ans = _answer(str(obj), counts, bool(_af(r.model)))
    ans.data['active_field'] = _af(r.model)
    return ans
