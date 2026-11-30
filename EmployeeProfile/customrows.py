"""v1.105.2 the fields of Settings › Form designer for the employee page's lists (family, qualifications, job history, document files):
their definitions, each row's values, and the check and save of the values sent with a row.

Before, the fields could be designed (and filled by import and self service) but the employee page's lists had no column and no
form for them. The values are kept where they always were (Fam_ / Qualification_ / JobHistory_ / Doc_CustomFieldValue)."""
import re

from rest_framework import serializers

# employee page list → form designer form key (DataTools.forms.PAIRS)
LISTS = {'family': 'family', 'qualifications': 'qualification', 'experience': 'job_history', 'files': 'documents'}
# the group the employee page saves a row with → its list
GROUP_LIST = {'family': 'family', 'qualifications': 'qualifications', 'experience': 'experience', 'documents': 'files'}
TRUE = ('yes', 'true', '1', 'y', 'on')


def _models(key):
    from DataTools.forms import models_for
    return models_for(key)


def field_defs(key, ess=False):
    """the designer's fields of one form, as the employee page shows them"""
    from DataTools.forms import field_meta
    from DataTools.fieldrules import visible_on
    D, V, fk = _models(key)
    if D is None:
        return []
    meta = field_meta(key)
    out = []
    for c in D.objects.all():
        if not (c.emp_custom_field or '').strip():
            continue   # a definition without a name (old data): nothing to show
        m = meta.get(c.emp_custom_field, {})
        rules = dict(m.get('rules') or {})
        if m.get('alias_of') or (ess and not visible_on(rules, 'ess')):
            continue
        t = c.data_type or 'text'
        opts = [] if t == 'checkbox' else list(c.dropdown_values or c.radio_values or (c.checkbox_values if t == 'multiselect' else None) or [])
        if t in ('dropdown', 'radio', 'multiselect') and not opts:
            t = 'text'
        out.append({'name': c.emp_custom_field, 'label': c.emp_custom_field, 'field_type': t, 'options': opts,
                    'required': bool(m.get('mandatory')), 'section': m.get('section') or '', 'order': m.get('order', c.pk * 10),
                    'help_text': m.get('help_text') or '', 'placeholder': m.get('placeholder') or '', 'default': rules.get('default') or '',
                    'rules': rules, 'show_in_list': visible_on(rules, 'list'), 'read_only': bool(ess and rules.get('ess_read_only'))})
    out.sort(key=lambda f: (f['order'] or 0, f['label']))
    return out


def shown(t, x):
    """a stored text value as the form takes it back (lists, ticks, ISO dates)"""
    if x in (None, ''):
        return None
    if t == 'multiselect':
        return [i.strip() for i in str(x).split(',') if i.strip()]
    if t == 'checkbox':
        return str(x).strip().lower() in TRUE
    if t == 'date' and re.match(r'^\d{2}-\d{2}-\d{4}$', str(x)):
        d, m, y = str(x).split('-')
        return f'{y}-{m}-{d}'
    return x


def row_values(key, parent_ids, defs):
    """{row id: {field: value}} of the rows of one list"""
    D, V, fk = _models(key)
    if V is None or not parent_ids or not defs:
        return {}
    types = {d['name']: d['field_type'] for d in defs}
    out = {}
    for pid, name, val in V.objects.filter(**{f'{fk}_id__in': list(parent_ids)}, emp_custom_field__in=list(types)) \
            .values_list(f'{fk}_id', 'emp_custom_field', 'field_value'):
        v = shown(types[name], val)
        if v is not None:
            out.setdefault(pid, {})[name] = v
    return out


def add_to_record(out, ess=False):
    """the employee page's record: 'custom_fields' per list and each row's 'custom' values"""
    defs = {}
    for lst, key in LISTS.items():
        try:
            d = field_defs(key, ess)
        except Exception:   # noqa: BLE001 – never stop the employee page
            d = []
        defs[lst] = d
        rows = out.get(lst) or []
        vals = row_values(key, [r['id'] for r in rows], d) if d else {}
        for r in rows:
            r['custom'] = vals.get(r['id'], {})
    out['custom_fields'] = defs
    return out


def _text(v):
    if isinstance(v, list):
        return ', '.join(str(i) for i in v)
    if isinstance(v, bool):
        return 'Yes' if v else 'No'
    return v


def check(group, values, parent_id=None, request=None):
    """check the values sent with a row (every field of the form is sent): {field: stored text}; raises ValidationError
    {'custom:<field>': [message]}"""
    from DataTools.forms import check_row, is_empty
    lst = GROUP_LIST.get(group)
    if not lst or not isinstance(values, dict):
        return {}
    D, V, fk = _models(LISTS[lst])
    if V is None:
        return {}
    known = {d['name'] for d in field_defs(LISTS[lst])}
    current = {k: _text(v) for k, v in values.items() if k in known}
    clean, errors = {}, {}
    for name in known:
        if name not in values:
            continue
        try:
            n, val = check_row(V, name, current.get(name), parent=parent_id, request=request, current=current)
            clean[n] = val
        except serializers.ValidationError as e:
            det = e.detail if isinstance(e.detail, dict) else {'field_value': e.detail}
            msgs = [str(x) for v in det.values() for x in (v if isinstance(v, list) else [v])]
            errors[f'custom:{name}'] = msgs
    if errors:
        # 'detail' is the message shown at the top; each field shows its own
        raise serializers.ValidationError({'detail': ' '.join(m for ms in errors.values() for m in ms), **errors})
    return {k: (None if is_empty(v) else v) for k, v in clean.items()}


def save(group, parent_id, clean):
    """store the checked values of one row"""
    lst = GROUP_LIST.get(group)
    if not lst or not clean:
        return
    D, V, fk = _models(LISTS[lst])
    for name, val in clean.items():
        q = V.objects.filter(**{f'{fk}_id': parent_id, 'emp_custom_field': name})
        if q.exists():
            q.update(field_value=val)   # checked above (check_row): not checked a second time
        elif val not in (None, ''):
            V.objects.bulk_create([V(**{f'{fk}_id': parent_id, 'emp_custom_field': name, 'field_value': val})])
