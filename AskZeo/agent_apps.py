"""Ask ZEO 1.101.2 (#220, stage 3) – the AI agent on the screens of every other app.

The apps built on the app kit (CRM, Property, Maintenance, Asset Management, Inventory, Purchase, Manufacturing, POS, Garage, Job Costing,
HSE, People, Projects' ERP side, …) describe their own screens: the registers, their form fields (type, required, choices, the option
list of a link), and the actions allowed on a record for this user. The agent reads that description AS THE USER – so it sees only the
screens, records and actions the user has – and prepares:
* a new record of a screen ("open a work order for the leaking AC in villa 12", "add a lead for Gulf Steel"),
* a change of fields of a record,
* an action on a record ("assign WO-00012 to Ravi", "approve the purchase requisition", "close the job card").
Each is a DRAFT on the preview card; nothing is changed until the user confirms; then the screen's own API runs as the user (its numbering,
checks, approvals and history). Every id used must come from a look-up in the same prompt (find_records, find_options, list_screens).
Accounting and Sales have their own tools (stage 1 and 2) – the agent uses those for money and sales documents.
"""
import re

from Translations.i18n import tr

APPS_DRAFTS = {'draft_record', 'update_record', 'record_action'}
SKIP = {'zeo-ledger'}   # money documents go through the stage 1 tools (limits, approvals)

APPS_SPECS = [
    {'name': 'list_screens', 'description': 'Find the screens (registers) of the apps that match words of the request (e.g. "work order", "lead", "lease", '
     '"asset", "purchase requisition", "job card"). Returns per screen: app (its address), kind, label, whether the user may create on it, the form '
     'fields (name, type, required, choices, the option list of a link field) and the actions of its records. Use it first for anything outside '
     'Accounting and Sales.',
     'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}},
    {'name': 'find_records', 'description': 'Search the records of a screen (app and kind from list_screens) by words, number or name. Returns their ids, '
     'title and status. Use the id for update_record / record_action.',
     'input_schema': {'type': 'object', 'properties': {'app': {'type': 'string'}, 'kind': {'type': 'string'}, 'search': {'type': 'string'}},
                      'required': ['app', 'kind']}},
    {'name': 'find_options', 'description': 'The choices of a link field (its "options" from list_screens – employees, customers, locations, categories …) '
     'matching words. Returns ids and labels; a link field takes ONLY an id returned here.',
     'input_schema': {'type': 'object', 'properties': {'app': {'type': 'string'}, 'options': {'type': 'string'}, 'search': {'type': 'string'}},
                      'required': ['app', 'options']}},
    {'name': 'draft_record', 'description': 'Prepare a new record of a screen: app, kind and values {field: value} – only the form fields of the screen; '
     'link fields take ids from find_options; choice fields one of their values; dates YYYY-MM-DD. Nothing is saved until the user confirms.',
     'input_schema': {'type': 'object', 'properties': {'app': {'type': 'string'}, 'kind': {'type': 'string'}, 'values': {'type': 'object'}},
                      'required': ['app', 'kind', 'values']}},
    {'name': 'update_record', 'description': 'Prepare a change of fields of a record (id from find_records): values {field: new value}. Only fields the '
     'screen lets the user edit. Nothing is changed until the user confirms.',
     'input_schema': {'type': 'object', 'properties': {'app': {'type': 'string'}, 'kind': {'type': 'string'}, 'id': {'type': 'integer'},
                                                       'values': {'type': 'object'}}, 'required': ['app', 'kind', 'id', 'values']}},
    {'name': 'record_action', 'description': 'Prepare an action on a record (id from find_records): the action name from the record\'s actions (assign, '
     'approve, start, close …) with its fields. Runs on Confirm with the screen\'s own checks.',
     'input_schema': {'type': 'object', 'properties': {'app': {'type': 'string'}, 'kind': {'type': 'string'}, 'id': {'type': 'integer'},
                                                       'action': {'type': 'string'}, 'values': {'type': 'object'}},
                      'required': ['app', 'kind', 'id', 'action']}},
]


def _active_apps():
    from zeo.appkit.engine import REGISTRY
    out = []
    for lb, a in REGISTRY.items():
        if a.slug in SKIP:
            continue
        try:
            if a.settings_model.objects.filter(activated_at__isnull=False).exists():
                out.append(a)
        except Exception:   # noqa: BLE001
            continue
    return out


def _words(q):
    stop = {'the', 'a', 'an', 'for', 'of', 'to', 'and', 'new', 'make', 'add', 'create', 'open', 'please', 'record'}
    return [w for w in re.findall(r'[\w؀-ۿ]+', str(q or '').lower()) if len(w) > 2 and w not in stop]


# v1.107.2 (QA 14): apps whose screens are not built on the app kit (HSE, the Projects & support desk) – the agent finds their screens
# through the ZEO Developer record registry and works through the same screen API as the user, with the screen's own rights
OTHER_APPS = ('ZeoHSE', 'ZeoProjects')
AUTO_FIELDS = ('id', 'number', 'status', 'created_at', 'updated_at', 'created_by', 'updated_by', 'reported_by', 'reported_at', 'owner')


def _other_screens():
    try:
        from ZeoDeveloper.appdata import routes, known
        from ZeoApps.services import active_keys
        on = set(active_keys())
    except Exception:   # noqa: BLE001
        return []
    out = []
    for key, r in routes().items():
        lbl = key.split('.')[0]
        if lbl not in OTHER_APPS or not r.get('list'):
            continue
        if {'ZeoHSE': 'hse', 'ZeoProjects': 'projects'}[lbl] not in on:
            continue
        m = known(key)
        if m is not None:
            out.append((key, m, r))
    return out


def _other_fields(key, m):
    from ZeoDeveloper.appdata import registry, visible_fields
    vis = {f.name for f in visible_fields(m)}
    req = {f.name for f in m._meta.concrete_fields if not f.null and not f.blank and not f.has_default()}
    out = []
    for d in registry().fields_of(key, with_related=False):
        if d['key'] not in vis or d['key'] in AUTO_FIELDS or d.get('many'):
            continue
        f = {'name': d['key'], 'label': d.get('label'), 'type': d.get('type'), 'required': d['key'] in req}
        if d.get('choices'):
            f['choices'] = [c['value'] for c in d['choices']]
        if d.get('link'):
            f['link'] = d['link']
        out.append(f)
    return out


class AppsTools:
    """Mixed into agent.AgentTools (self.request, self.r, self.lang, self.seen, self._make, self._need, ToolError)."""

    def _api(self, method, path, data=None, query=None):
        from . import apicall
        try:
            return apicall.call(self.request, method, path, data, query=query)
        except apicall.ApiError as e:
            raise self.ToolError(e.detail)

    def _meta(self, app, kind=None):
        from zeo.appkit.engine import REGISTRY
        a = next((x for x in REGISTRY.values() if x.slug == str(app or '').strip('/')), None)
        if a is None or a.slug in SKIP or a not in _active_apps():
            raise self.ToolError(tr('There is no active app "{0}" for the agent – look it up with list_screens.', app, lang=self.lang))
        regs = self._api('get', f'/{a.slug}/api/registers/')
        if kind is None:
            return a, regs
        r = next((x for x in regs if x.get('kind') == kind), None)
        if r is None:
            raise self.ToolError(tr('{0} has no screen "{1}" you may open.', tr(a.title, lang=self.lang), kind, lang=self.lang))
        return a, r

    def t_list_screens(self, query):
        ws = _words(query)
        hits = []
        for a in _active_apps():
            app_words = f'{a.title} {a.slug}'.lower()
            try:
                regs = self._api('get', f'/{a.slug}/api/registers/')
            except self.ToolError:
                continue
            for r in regs:
                text = f'{app_words} {r.get("label", "")} {r.get("plural", "")} {r.get("group", "")} {r.get("help", "")}'.lower()
                score = sum(2 if w in (r.get('label', '') + ' ' + r.get('plural', '')).lower() else 1 for w in ws if w in text)
                if score:
                    hits.append((score, a, r))
        others = []
        for key, m, rt in _other_screens():   # v1.107.2 HSE and Projects screens
            lab, plu = str(m._meta.verbose_name).lower(), str(m._meta.verbose_name_plural).lower()
            text = f'{key.lower()} {lab} {plu} {"hse safety" if key.startswith("ZeoHSE") else "projects support"}'
            score = sum(2 if w in f'{lab} {plu}' else 1 for w in ws if w in text)
            if score:
                others.append((score, key, m))
        hits.sort(key=lambda x: -x[0])
        others.sort(key=lambda x: -x[0])
        out = []
        for _, key, m in others[:3]:
            self.seen.setdefault('screen', set()).add((key, 'record'))
            out.append({'app': key, 'app_title': key.split('.')[0].replace('Zeo', ''), 'kind': 'record', 'label': str(m._meta.verbose_name).capitalize(),
                        'can_create': True, 'fields': _other_fields(key, m), 'actions': []})
        for _, a, r in hits[:6]:
            self.seen.setdefault('screen', set()).add((a.slug, r['kind']))
            out.append({'app': a.slug, 'app_title': a.title, 'kind': r['kind'], 'label': r['label'], 'can_create': bool(r.get('can_create')),
                        'fields': [{k: f.get(k) for k in ('name', 'label', 'type', 'required', 'options') if f.get(k) not in (None, '', False)}
                                   | ({'choices': [c['value'] for c in f['choices']]} if f.get('choices') else {})
                                   for f in r.get('form') or [] if not f.get('readonly')],
                        'actions': [{'name': x['name'], 'label': x['label'], 'fields': [{'name': y['name'], 'type': y['type'], 'required': y.get('required')}
                                                                                       for y in x.get('fields') or []]} for x in r.get('actions') or []
                                    if not x.get('many')]})
        return {'status': 'found' if out else 'none', 'screens': out}

    def t_find_records(self, app, kind, search=''):
        a, r = self._meta(app, kind)
        data = self._api('get', f'/{a.slug}/api/r/{kind}/', query={'search': search or '', 'page_size': 10})
        rows = data.get('results', []) if isinstance(data, dict) else []
        for x in rows:
            self.seen.setdefault('record', set()).add((a.slug, kind, x['id']))
        return {'status': 'found' if len(rows) == 1 else ('unsure' if rows else 'none'),
                'records': [{'id': x['id'], 'title': x.get('_title') or x.get('number') or x.get('name'), 'subtitle': x.get('_subtitle', ''),
                             'status': x.get('status_label') or x.get('status', '')} for x in rows]}

    def t_find_options(self, app, options, search=''):
        a, _ = self._meta(app)
        data = self._api('get', f'/{a.slug}/api/options/{options}/', query={'q': search or ''})
        rows = data if isinstance(data, list) else (data.get('results') or data.get('options') or [])
        rows = rows[:12]
        for x in rows:
            self.seen.setdefault('option', set()).add((a.slug, options, x.get('id') if isinstance(x, dict) else x))
        ws = _words(search)
        best = [x for x in rows if ws and all(w in str(x.get('label', '')).lower() for w in ws)]
        return {'status': 'found' if len(rows) == 1 or len(best) == 1 else ('unsure' if rows else 'none'),
                'options': [{'id': x.get('id'), 'label': x.get('label')} for x in rows]}

    def _values(self, a, fields, values):
        """checks the values against the screen's own fields: known, editable, link ids from a look-up, choices allowed"""
        by = {f['name']: f for f in fields}
        clean = {}
        for k, v in (values or {}).items():
            f = by.get(k)
            if f is None or f.get('readonly'):
                raise self.ToolError(tr('"{0}" is not a field of this screen the user can fill.', k, lang=self.lang))
            t = f.get('type', '')
            if t == 'fk' or str(t).startswith('opt:'):
                opt = f.get('options') or str(t)[4:]
                if v not in (None, ''):
                    try:
                        v = int(v)
                    except (TypeError, ValueError):
                        raise self.ToolError(tr('{0} takes an id from find_options ({1}).', f.get('label') or k, opt, lang=self.lang))
                    if (a.slug, opt, v) not in self.seen.get('option', set()):
                        raise self.ToolError(tr('The {0} {1} was not found by find_options in this prompt – look it up first (never guess an id).',
                                                f.get('label') or k, v, lang=self.lang))
            if f.get('choices') and v not in (None, '') and v not in [c['value'] for c in f['choices']]:
                raise self.ToolError(tr('{0} must be one of: {1}.', f.get('label') or k, ', '.join(c['value'] for c in f['choices']), lang=self.lang))
            if str(t).startswith('choice:') and v not in (None, ''):
                ok = [p.split('=')[0] for p in str(t)[7:].split('|')]
                if v not in ok:
                    raise self.ToolError(tr('{0} must be one of: {1}.', f.get('label') or k, ', '.join(ok), lang=self.lang))
            clean[k] = v
        return clean

    def _rec(self, a, kind, id_):
        try:
            id_ = int(id_)
        except (TypeError, ValueError):
            raise self.ToolError(tr('Give the record as an id from find_records.', lang=self.lang))
        if (a.slug, kind, id_) not in self.seen.get('record', set()):
            raise self.ToolError(tr('The record {0} was not found by find_records in this prompt – look it up first (never guess an id).', id_, lang=self.lang))
        return self._api('get', f'/{a.slug}/api/r/{kind}/{id_}/'), id_

    def _other(self, app):
        key = str(app or '')
        hit = next(((k, m, r) for k, m, r in _other_screens() if k.lower() == key.lower()), None)
        if hit is None:
            raise self.ToolError(tr('There is no active app "{0}" for the agent – look it up with list_screens.', app, lang=self.lang))
        return hit

    def _other_values(self, key, m, values):
        flds = {f['name']: f for f in _other_fields(key, m)}
        clean = {}
        for k, v in (values or {}).items():
            f = flds.get(k)
            if f is None:
                raise self.ToolError(tr('{0} has no field "{1}" you may fill in.', str(m._meta.verbose_name), k, lang=self.lang))
            if f.get('choices') and v not in (None, '') and v not in f['choices']:
                raise self.ToolError(tr('{0} must be one of: {1}.', f.get('label') or k, ', '.join(f['choices']), lang=self.lang))
            clean[k] = v
        return clean, flds

    def _draft_other(self, app, values):
        key, m, rt = self._other(app)
        clean, flds = self._other_values(key, m, values)
        miss = [f['label'] or n for n, f in flds.items() if f.get('required') and clean.get(n) in (None, '')]
        if miss:
            raise self.ToolError(tr('Still needed: {0} – ask the user.', ', '.join(miss), lang=self.lang))
        name = next((str(clean[k]) for k in ('title', 'name', 'subject', 'description') if clean.get(k)), '')[:60]
        label = str(m._meta.verbose_name)
        title = tr('New {0}', tr(label, lang=self.lang).lower(), lang=self.lang) + (f' – {name}' if name else '')
        steps = [{'method': 'post', 'path': rt['list'], 'label': title, 'data': clean, 'show': ', '.join(f'{k}: {v}' for k, v in clean.items())[:500]}]
        if rt.get('detail'):
            steps[0]['undo'] = {'method': 'delete', 'path': rt['detail'].replace('{pk}', '{id0}')}
        note_ = tr('Made on Confirm with the screen\'s own number and checks; Undo deletes it again while its screen allows that.', lang=self.lang)
        return self._make('record', title, note_, steps, posts=False, undoable=bool(rt.get('detail')), undo_note=note_)

    def t_draft_record(self, app, kind, values):
        self._need('create_drafts')
        if '.' in str(app or ''):   # v1.107.2 HSE / Projects screens (list_screens gives "ZeoHSE.observation")
            return self._draft_other(app, values)
        a, r = self._meta(app, kind)
        if not r.get('can_create'):
            raise self.ToolError(tr('You may not add {0}, so the agent may not either.', tr(r.get('plural') or kind, lang=self.lang).lower(), lang=self.lang))
        clean = self._values(a, r.get('form') or [], values)
        miss = [f.get('label') or f['name'] for f in r.get('form') or [] if f.get('required') and clean.get(f['name']) in (None, '') and f.get('default') is None]
        if miss:
            raise self.ToolError(tr('Still needed: {0} – ask the user.', ', '.join(miss), lang=self.lang))
        name = next((str(clean[k]) for k in ('title', 'name', 'subject', 'description') if clean.get(k)), '')
        title = tr('New {0}', tr(r['label'], lang=self.lang).lower(), lang=self.lang) + (f' – {name}' if name else '') + f' ({tr(a.title, lang=self.lang)})'
        # v1.107.2 (QA 14) Undo deletes the new record through its screen (the screen's own rule decides whether it may still go)
        steps = [{'method': 'post', 'path': f'/{a.slug}/api/r/{kind}/', 'label': title, 'data': clean,
                  'show': ', '.join(f'{k}: {v}' for k, v in clean.items())[:500],
                  'undo': {'method': 'delete', 'path': f'/{a.slug}/api/r/{kind}/{{id0}}/'}}]
        note_ = tr('Made on Confirm with the screen\'s own number and checks; Undo deletes it again while its screen allows that.', lang=self.lang)
        return self._make('record', title, note_, steps, posts=False, undoable=True, undo_note=note_)

    def t_update_record(self, app, kind, id, values):
        self._need('create_drafts')
        a, r = self._meta(app, kind)
        rec, pk = self._rec(a, kind, id)
        if not rec.get('can_edit'):
            raise self.ToolError(tr('{0} cannot be changed by you now.', rec.get('_title') or pk, lang=self.lang))
        clean = self._values(a, r.get('form') or [], values)
        if not clean:
            raise self.ToolError(tr('Say what to change.', lang=self.lang))
        title = tr('Change {0} {1}', tr(r['label'], lang=self.lang).lower(), rec.get('_title') or pk, lang=self.lang)
        show = '; '.join(f'{k}: {rec.get(k + "_label") or rec.get(k)} → {v}' for k, v in clean.items())[:500]
        old = {k: rec.get(k) for k in clean}   # v1.107.2 (QA 14) Undo puts these values back through the screen
        steps = [{'method': 'patch', 'path': f'/{a.slug}/api/r/{kind}/{pk}/', 'label': title, 'data': clean, 'show': show,
                  'undo': {'method': 'patch', 'path': f'/{a.slug}/api/r/{kind}/{pk}/', 'data': old}}]
        return self._make('record_change', title, show, steps, posts=False, undoable=True,
                          undo_note=tr('Undo puts the old values back; the record\'s history keeps both.', lang=self.lang))

    def t_record_action(self, app, kind, id, action, values=None):
        self._need('confirm')
        a, r = self._meta(app, kind)
        rec, pk = self._rec(a, kind, id)
        act = next((x for x in rec.get('actions') or [] if x.get('name') == action), None)
        if act is None:
            names = ', '.join(x['name'] for x in rec.get('actions') or []) or tr('none', lang=self.lang)
            raise self.ToolError(tr('"{0}" is not possible on {1} now (for you: {2}).', action, rec.get('_title') or pk, names, lang=self.lang))
        flds = [{'name': f['name'], 'label': f.get('label'), 'type': f.get('type', ''), 'required': f.get('required'),
                 **({'options': f['type'][4:]} if str(f.get('type', '')).startswith('opt:') else {})} for f in act.get('fields') or []]
        clean = self._values(a, flds, values or {})
        miss = [f['label'] or f['name'] for f in flds if f.get('required') and clean.get(f['name']) in (None, '')]
        if miss:
            raise self.ToolError(tr('Still needed: {0} – ask the user.', ', '.join(miss), lang=self.lang))
        title = f'{tr(act["label"], lang=self.lang)} – {rec.get("_title") or pk} ({tr(a.title, lang=self.lang)})'
        steps = [{'method': 'post', 'path': f'/{a.slug}/api/r/{kind}/{pk}/do/{action}/', 'label': title, 'data': clean,
                  'show': (act.get('confirm') or '') + (' ' + ', '.join(f'{k}: {v}' for k, v in clean.items()) if clean else '')}]
        note_ = tr('Runs on Confirm with the screen\'s own checks and approvals; undone on the record\'s screen if the app allows it.', lang=self.lang)
        return self._make('record_action', title, note_, steps, posts=False, undoable=False, undo_note=note_)
